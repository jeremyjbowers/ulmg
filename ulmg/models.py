import datetime
import hashlib
import os
import secrets
import logging
from functools import cached_property

from dateutil.relativedelta import *
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator, RegexValidator
from django.db import models
from django.db.models import Count, Q
from django.contrib.postgres.fields import JSONField, ArrayField
from django.db.models.signals import post_save, m2m_changed
from django.dispatch import receiver
from django.utils import timezone
from nameparser import HumanName

logger = logging.getLogger(__name__)

from ulmg import cards, league, utils
from ulmg.team_logo import logo_upload_to, team_logo_storage, team_logo_url, validate_team_logo
from ulmg.constants import HITTING_STATS, PITCHING_STATS, STAT_THRESHOLDS


def _injured_list(value):
    """True when a status names the injured list. The letters inside MiLB do not count."""
    if not value:
        return False
    text = str(value).upper().replace("-", " ").replace("_", " ")
    for part in text.split():
        if part == "IL" or (part.startswith("IL") and part[2:].isdigit()):
            return True
    return False


class BaseModel(models.Model):
    active = models.BooleanField(default=True)
    created = models.DateTimeField(auto_now_add=True, blank=True, null=True)
    last_modified = models.DateTimeField(auto_now=True, blank=True, null=True)

    class Meta:
        abstract = True

    def __str__(self):
        return self.__unicode__()


class LeagueSettingsQuerySet(models.QuerySet):
    def delete(self):
        raise ValueError("League settings cannot be deleted.")


class LeagueSettings(BaseModel):
    """The one row for the season, the roster windows, and the starter relief rule."""

    OFFSEASON = "offseason"
    MIDSEASON = "midseason"
    SEASON_TYPES = [
        (OFFSEASON, "Offseason"),
        (MIDSEASON, "Midseason"),
    ]
    FIRST_HALF = "1h"
    SECOND_HALF = "2h"
    HALVES = [
        (FIRST_HALF, "1H"),
        (SECOND_HALF, "2H"),
    ]

    objects = LeagueSettingsQuerySet.as_manager()

    current_season = models.PositiveIntegerField(
        default=2027,
        verbose_name="Current season",
        help_text=(
            "ULMG year. MLB and AAA rosters take a card from the previous MLB season, "
            "so 2027 uses 2026 cards."
        ),
    )
    current_season_type = models.CharField(
        max_length=16,
        choices=SEASON_TYPES,
        default=OFFSEASON,
        verbose_name="Season type",
        help_text=(
            "Offseason keeps stat pages on the card year while owners set rosters. "
            "Midseason uses the ULMG year itself."
        ),
    )
    draft_prep_season_type = models.CharField(
        max_length=16,
        choices=SEASON_TYPES,
        blank=True,
        default=OFFSEASON,
        verbose_name="Draft prep",
        help_text="Team-page Open and AA draft prep. Blank follows the season type.",
    )
    season_half = models.CharField(
        max_length=2,
        choices=HALVES,
        default=FIRST_HALF,
        verbose_name="Half",
        help_text="The second half of the schedule opens when this is 2H.",
    )
    stats_display_season_cap = models.PositiveIntegerField(
        null=True,
        blank=True,
        verbose_name="Stat season cap",
        help_text=(
            "Latest calendar year shown on stat pages. Blank uses the stat season "
            "(the ULMG year, or the year before it in the offseason)."
        ),
    )
    protect_tab = models.BooleanField(
        default=False,
        verbose_name="Set protections",
        help_text="Owners set 40-man protections from their team page.",
    )
    roster_tab = models.BooleanField(
        default=True,
        verbose_name="Set rosters",
        help_text="Owners set MLB and AAA rosters from the buttons on their team page.",
    )
    roster_staff_only = models.BooleanField(
        default=True,
        verbose_name="Rosters are staff-only",
        help_text="While this is on, those roster controls are shown to staff only.",
    )
    live_tab = models.BooleanField(
        default=False,
        verbose_name="Live tab",
        help_text="Show the live scoring tab on team pages.",
    )
    wishlist_tab = models.BooleanField(
        default=False,
        verbose_name="Wishlist tab",
        help_text="Show the wishlist tab on team pages.",
    )
    mlb_roster_size = models.PositiveSmallIntegerField(
        default=30,
        verbose_name="MLB roster size",
        help_text="Active MLB roster limit.",
    )
    protect_roster_size = models.PositiveSmallIntegerField(
        default=40,
        verbose_name="Protected roster size",
        help_text="Size of the protected roster (the 40-man).",
    )
    relief_eligibility_season = models.PositiveIntegerField(
        default=2026,
        verbose_name="Relief eligibility season",
        help_text=(
            "The card season the starter relief rule applies to. "
            "The rule reads the three MLB seasons ending then, the same window as position qualification."
        ),
    )
    starter_relief_rule = models.BooleanField(
        default=True,
        verbose_name="Starter relief rule",
        help_text=(
            "On, a starter with no relief appearance in those three seasons can only start "
            "and is left out of the bullpen. Off, any starter may relieve under the usual innings rules."
        ),
    )

    class Meta:
        verbose_name = "league settings"
        verbose_name_plural = "league settings"

    def __unicode__(self):
        half = "2H" if self.season_half == self.SECOND_HALF else "1H"
        return f"{self.current_season} {self.current_season_type}, {half}"

    def save(self, *args, **kwargs):
        self.pk = 1
        updating = type(self).objects.filter(pk=1).exists()
        if updating:
            self._state.adding = False
            kwargs.pop("force_insert", None)
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("League settings cannot be deleted.")

    @classmethod
    def load(cls):
        row, _created = cls.objects.get_or_create(pk=1)
        return row


class Owner(BaseModel):
    name = models.CharField(max_length=255, null=True, blank=True)
    email = models.CharField(max_length=255, null=True, blank=True)
    user = models.OneToOneField(User, on_delete=models.CASCADE, primary_key=True)
    wins = models.IntegerField(blank=True, null=True)
    losses = models.IntegerField(blank=True, null=True)
    # Blank until this manager chooses. Staff otherwise see advanced; everyone else sees normal.
    stats_view = models.CharField(max_length=16, blank=True, default="")

    def __unicode__(self):
        return f"{self.name}, {self.email}"

    def team(self):
        return Team.objects.filter(owner_obj=self).first()


class MagicLinkToken(BaseModel):
    """
    Stores magic link tokens for passwordless authentication.
    Tokens are valid for 6 months.
    """
    user = models.ForeignKey(User, on_delete=models.CASCADE)
    token = models.CharField(max_length=255, unique=True)
    expires_at = models.DateTimeField()
    used = models.BooleanField(default=False)
    
    def __unicode__(self):
        return f"Magic link for {self.user.email} (expires {self.expires_at})"
    
    @classmethod
    def create_for_user(cls, user):
        """Create a new magic link token for a user"""
        # Deactivate any existing unused tokens for this user
        cls.objects.filter(user=user, used=False).update(active=False)
        
        # Create new token
        token = secrets.token_urlsafe(32)
        expires_at = timezone.now() + datetime.timedelta(days=180)
        
        return cls.objects.create(
            user=user,
            token=token,
            expires_at=expires_at
        )
    
    @classmethod
    def authenticate(cls, token):
        """Authenticate a user with a magic link token"""
        try:
            magic_link = cls.objects.get(
                token=token,
                active=True,
                expires_at__gt=timezone.now()
            )
            
            # For mobile compatibility, allow recently used tokens (within 5 minutes)
            if magic_link.used:
                if magic_link.last_modified and (timezone.now() - magic_link.last_modified).total_seconds() < 300:
                    # Token was used recently, allow it for mobile compatibility
                    logger.info(f"Magic link reuse allowed for mobile compatibility - User: {magic_link.user.username}, Token: {token[:10]}...")
                    return magic_link.user
                else:
                    # Token was used too long ago, reject it
                    logger.info(f"Magic link reuse rejected (too old) - User: {magic_link.user.username}, Token: {token[:10]}...")
                    return None
            
            # First use - mark as used
            magic_link.used = True
            magic_link.save()
            logger.info(f"Magic link first use - User: {magic_link.user.username}, Token: {token[:10]}...")
            return magic_link.user
        except cls.DoesNotExist:
            return None
    
    def is_valid(self):
        """Check if token is still valid"""
        return (
            self.active and 
            not self.used and 
            self.expires_at > timezone.now()
        )


class Team(BaseModel):
    """
    Canonical representation of a ULMG team.
    """

    city = models.CharField(max_length=255)
    abbreviation = models.CharField(max_length=3)
    nickname = models.CharField(max_length=255)
    logo = models.FileField(
        upload_to=logo_upload_to,
        blank=True,
        storage=team_logo_storage,
        validators=[validate_team_logo],
        help_text="SVG logo. Empty means the site's built-in lettering for this club.",
    )
    division = models.CharField(max_length=255, null=True, blank=True)
    owner_obj = models.ForeignKey(
        Owner, on_delete=models.SET_NULL, null=True, blank=True
    )
    owner = models.CharField(max_length=255, null=True, blank=True)
    owner_email = models.CharField(max_length=255, null=True, blank=True)
    championships = ArrayField(models.CharField(max_length=4), blank=True, null=True)
    home_field = models.OneToOneField(
        "Venue",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="home_club",
        help_text="The park this club plays in. Scores, dimensions and the field plate live on that park.",
    )

    # LIVE STATS!
    ls_hits = models.IntegerField(blank=True, null=True)
    ls_2b = models.IntegerField(blank=True, null=True)
    ls_3b = models.IntegerField(blank=True, null=True)
    ls_hr = models.IntegerField(blank=True, null=True)
    ls_sb = models.IntegerField(blank=True, null=True)
    ls_runs = models.IntegerField(blank=True, null=True)
    ls_rbi = models.IntegerField(blank=True, null=True)
    ls_k = models.IntegerField(blank=True, null=True)
    ls_bb = models.IntegerField(blank=True, null=True)
    ls_plate_appearances = models.IntegerField(blank=True, null=True)
    ls_ab = models.IntegerField(blank=True, null=True)
    ls_avg = models.DecimalField(max_digits=4, decimal_places=3, blank=True, null=True)
    ls_obp = models.DecimalField(max_digits=4, decimal_places=3, blank=True, null=True)
    ls_slg = models.DecimalField(max_digits=4, decimal_places=3, blank=True, null=True)
    ls_iso = models.DecimalField(max_digits=4, decimal_places=3, blank=True, null=True)
    ls_k_pct = models.DecimalField(
        max_digits=4, decimal_places=1, blank=True, null=True
    )
    ls_bb_pct = models.DecimalField(
        max_digits=4, decimal_places=1, blank=True, null=True
    )

    ls_g = models.IntegerField(blank=True, null=True)
    ls_gs = models.IntegerField(blank=True, null=True)
    ls_ip = models.DecimalField(max_digits=5, decimal_places=1, blank=True, null=True)
    ls_pk = models.IntegerField(blank=True, null=True)
    ls_pbb = models.IntegerField(blank=True, null=True)
    ls_ha = models.IntegerField(blank=True, null=True)
    ls_hra = models.IntegerField(blank=True, null=True)
    ls_er = models.IntegerField(blank=True, null=True)
    ls_k_9 = models.DecimalField(max_digits=4, decimal_places=2, blank=True, null=True)
    ls_hits_9 = models.DecimalField(
        max_digits=4, decimal_places=2, blank=True, null=True
    )
    ls_bb_9 = models.DecimalField(max_digits=4, decimal_places=2, blank=True, null=True)
    ls_hr_9 = models.DecimalField(max_digits=4, decimal_places=2, blank=True, null=True)
    ls_era = models.DecimalField(max_digits=5, decimal_places=2, blank=True, null=True)
    ls_whip = models.DecimalField(max_digits=5, decimal_places=2, blank=True, null=True)

    class Meta:
        ordering = ["abbreviation"]

    def __unicode__(self):
        return self.abbreviation

    @property
    def logo_url(self):
        """The uploaded logo, or the built-in lettering, or an empty string."""
        return team_logo_url(self)

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        if self.home_field_id:
            Venue.objects.filter(pk=self.home_field_id).exclude(team_id=self.id).update(team_id=self.id)

    def to_api_obj(self):
        payload = {
            "city": self.city,
            "abbreviation": self.abbreviation,
            "nickname": self.nickname,
            "division": self.division,
            "owner": self.owner,
            "owner_email": self.owner_email,
        }
        return payload

    def players(self):
        """
        List of Player models associated with this team.
        """
        return Player.objects.filter(team=self)


class TeamColor(BaseModel):
    """
    One color in a club's palette. The row points at the team.
    A club keeps two to five of these. Slot 1 is the first color.
    """

    team = models.ForeignKey(Team, on_delete=models.CASCADE, related_name="colors")
    name = models.CharField(max_length=64)
    hex = models.CharField(
        max_length=7,
        validators=[RegexValidator(r"^#[0-9A-Fa-f]{6}$", "Use a hex color like #CE1141.")],
        help_text="A hex color, like #CE1141.",
    )
    sort_order = models.PositiveSmallIntegerField(
        validators=[MinValueValidator(1), MaxValueValidator(5)],
        help_text="1 is the first color. A club has slots 1 through 5.",
    )

    class Meta:
        ordering = ["sort_order", "id"]
        constraints = [
            models.UniqueConstraint(fields=["team", "sort_order"], name="unique_team_color_slot"),
            models.CheckConstraint(
                condition=models.Q(sort_order__gte=1, sort_order__lte=5),
                name="team_color_slot_between_1_and_5",
            ),
        ]

    def __unicode__(self):
        return f"{self.name} {self.hex}"


class Venue(BaseModel):
    team = models.ForeignKey(Team, on_delete=models.SET_NULL, null=True, blank=True)
    name = models.CharField(max_length=255)
    mlb_team = models.CharField(max_length=255)

    first_year = models.IntegerField(null=True, blank=True)
    stadium_blurb = models.TextField(null=True, blank=True)
    clem_venue_img = models.CharField(max_length=255, null=True, blank=True)
    clem_venue_slug = models.CharField(max_length=255, null=True, blank=True)
    clem_venue_url = models.CharField(max_length=255, null=True, blank=True)

    mlb_venue_id = models.CharField(max_length=255)
    mlb_venue_url = models.CharField(max_length=255)
    park_factor = models.IntegerField(null=True, blank=True)
    pf_wobacon = models.IntegerField(null=True, blank=True)
    pf_bacon = models.IntegerField(null=True, blank=True)
    pf_runs = models.IntegerField(null=True, blank=True)
    pf_obp = models.IntegerField(null=True, blank=True)
    pf_h = models.IntegerField(null=True, blank=True)
    pf_1b = models.IntegerField(null=True, blank=True)
    pf_2b = models.IntegerField(null=True, blank=True)
    pf_3b = models.IntegerField(null=True, blank=True)
    pf_hr = models.IntegerField(null=True, blank=True)
    pf_bb = models.IntegerField(null=True, blank=True)
    pf_so = models.IntegerField(null=True, blank=True)
    pf_years = models.CharField(max_length=255, null=True, blank=True)
    pf_pa = models.IntegerField(null=True, blank=True)
    rules = models.JSONField(
        default=dict,
        blank=True,
        help_text=(
            "Dimensions and ground rules the field-art builder reads. "
            "distances_ft and wall_ft use lf_line, left_center, center, right_center and rf_line, in feet. "
            "Also foul_ft, surface (grass or turf), roof (open, retractable or dome) and ground_rules. "
            "Missing keys use a 330/380/400 park."
        ),
    )
    sprites = models.JSONField(
        default=dict,
        blank=True,
        help_text=(
            "Art the field builder writes. version is an integer. "
            "plate_svg is the inner SVG of the 320 by 180 field plate, with no player sprites. "
            "Leave plate_svg empty and the game draws the generic plate."
        ),
    )

    def __unicode__(self):
        if self.team:
            return f"{self.name} ({self.team.abbreviation})"
        return self.name

    def similar_parks(self):
        upper_bound = self.park_factor + 2
        lower_bound = self.park_factor - 2

        return Venue.objects.filter(
            park_factor__lte=upper_bound, park_factor__gte=lower_bound
        ).order_by("park_factor")

    def park_type(self):

        if self.park_factor < 95:
            return "extreme pitcher's"

        if self.park_factor > 105:
            return "extreme hitter's"

        if self.park_factor < 97:
            return "slight pitcher's"

        if self.park_factor > 103:
            return "slight hitter's"

        return "neutral"

    class Meta:
        ordering = ["name"]


class Player(BaseModel):
    """
    Canonical representation of a baseball player.
    """

    VETERAN = "V"
    A_LEVEL = "A"
    B_LEVEL = "B"
    PLAYER_LEVEL_CHOICES = (
        (VETERAN, "V"),
        (A_LEVEL, "A"),
        (B_LEVEL, "B"),
    )

    PITCHER = "P"
    CATCHER = "C"
    INFIELD = "IF"
    OUTFIELD = "OF"
    INFIELD_OUTFIELD = "IF-OF"
    PITCHER_OF = "OF-P"
    PITCHER_IF = "IF-P"
    PITCHER_DH = "DH-P"
    PLAYER_POSITION_CHOICES = (
        (PITCHER, "Pitcher"),
        (CATCHER, "Catcher"),
        (INFIELD, "Infield"),
        (OUTFIELD, "Outfield"),
        (INFIELD_OUTFIELD, "Infield/Outfield"),
        (PITCHER_OF, "Pitcher/Outfield"),
        (PITCHER_IF, "Pitcher/Infield"),
        (PITCHER_DH, "Pitcher/DH"),
    )

    JAPAN = "JPN"
    KOREA = "KOR"
    J2 = "J2"
    TAIWAN = "TAI"
    MEXICO = "MEX"
    NCAA = "NCAA"
    USHS = "US HS"
    OTHER = "OTH"
    OTHER_PRO_LEAGUES = (
        (NCAA, "NCAA"),
        (USHS, "US HS"),
        (JAPAN, "JPN"),
        (KOREA, "KOR"),
        (J2, "J2"),
        (TAIWAN, "TAI"),
        (MEXICO, "MEX"),
        (OTHER, "OTH"),
    )

    # STUFF ABOUT THE PLAYER
    level = models.CharField(max_length=255, null=True, choices=PLAYER_LEVEL_CHOICES)
    level_order = models.IntegerField(null=True, blank=True)
    name = models.CharField(max_length=255)
    last_name = models.CharField(max_length=255, null=True)
    first_name = models.CharField(max_length=255, null=True)
    strat_name = models.CharField(max_length=255, blank=True, null=True, help_text="Name as it appears in Strat-O-Matic files for matching")
    position = models.CharField(
        max_length=255, null=True, choices=PLAYER_POSITION_CHOICES
    )
    birthdate = models.DateField(blank=True, null=True)
    birthdate_qa = models.BooleanField(default=False)
    raw_age = models.IntegerField(default=None, blank=True, null=True)

    # PROSPECT STUFF
    is_prospect = models.BooleanField(default=False)
    prospect_rating_avg = models.DecimalField(
        max_digits=4, decimal_places=1, blank=True, null=True
    )
    fg_fv = models.DecimalField(max_digits=3, decimal_places=1, blank=True, null=True)
    fg_eta = models.CharField(max_length=255, blank=True, null=True)
    fg_org_rank = models.IntegerField(blank=True, null=True)
    class_year = models.IntegerField(blank=True, null=True)

    # IDENTIFIERS
    ba_id = models.CharField(max_length=255, blank=True, null=True)
    mlbam_id = models.CharField(max_length=255, blank=True, null=True)
    mlb_dotcom = models.CharField(max_length=255, blank=True, null=True)
    bp_id = models.CharField(max_length=255, blank=True, null=True)
    bref_id = models.CharField(max_length=255, blank=True, null=True)
    fg_id = models.CharField(max_length=255, blank=True, null=True)
    fantrax_id = models.CharField(max_length=255, blank=True, null=True)
    baseballcube_id = models.CharField(max_length=255, blank=True, null=True)
    perfectgame_id = models.CharField(max_length=255, blank=True, null=True)
    current_mlb_org = models.CharField(max_length=255, blank=True, null=True)
    bats = models.CharField(max_length=1, blank=True, null=True)
    throws = models.CharField(max_length=1, blank=True, null=True)
    mlbam_checked = models.BooleanField(default=False)
    school = models.CharField(max_length=255, blank=True, null=True)
    draft_year = models.CharField(max_length=255, blank=True, null=True)

    # LINKS TO THE WEB
    ba_url = models.CharField(max_length=255, blank=True, null=True)
    bref_url = models.CharField(max_length=255, blank=True, null=True)
    bref_img = models.CharField(max_length=255, blank=True, null=True)
    fg_url = models.CharField(max_length=255, blank=True, null=True)
    mlb_dotcom_url = models.CharField(max_length=255, blank=True, null=True)
    fantrax_url = models.CharField(max_length=255, blank=True, null=True)

    # ULMG-SPECIFIC
    team = models.ForeignKey(Team, on_delete=models.SET_NULL, blank=True, null=True)
    notes = models.TextField(blank=True, null=True)

    # STATUS AND SUCH

    
    # SEASON-SPECIFIC FIELDS - MOVED TO PlayerStatSeason
    league = models.CharField(
        max_length=255, blank=True, null=True, choices=OTHER_PRO_LEAGUES
    )

    # ULMG STATUS
    is_owned = models.BooleanField(default=False)  # ULMG ownership stays on Player
    is_ulmg_reserve = models.BooleanField(default=False)
    is_ulmg_1h_p = models.BooleanField(default=False)
    is_ulmg_1h_c = models.BooleanField(default=False)
    is_ulmg_1h_pos = models.BooleanField(default=False)
    is_ulmg_2h_p = models.BooleanField(default=False)
    is_ulmg_2h_c = models.BooleanField(default=False)
    is_ulmg_2h_pos = models.BooleanField(default=False)
    is_ulmg_2h_draft = models.BooleanField(default=False)
    is_ulmg_protected = models.BooleanField(default=False)
    is_ulmg_35man_roster = models.BooleanField(default=False)
    is_ulmg_mlb_roster = models.BooleanField(default=False)
    is_ulmg_aaa_roster = models.BooleanField(default=False)
    is_ulmg_trade_block = models.BooleanField(default=False)
    is_ulmg_midseason_unprotected = models.BooleanField(default=False)

    # CAREER STATS (for level)
    cs_pa = models.IntegerField(blank=True, null=True)
    cs_gp = models.IntegerField(blank=True, null=True)
    cs_st = models.IntegerField(blank=True, null=True)
    cs_ip = models.DecimalField(max_digits=4, decimal_places=1, blank=True, null=True)

    # DEFENSE
    defense = ArrayField(models.CharField(max_length=10), blank=True, null=True)

    # Track seasons a player has been carded for as an array of integers.
    carded_seasons = ArrayField(models.IntegerField(), blank=True, null=True)
    amateur_seasons = ArrayField(models.IntegerField(), blank=True, null=True)

    class Meta:
        ordering = ["last_name", "first_name", "level", "position"]
        indexes = [
            # Team filtering (heavily used in team detail views)
            models.Index(fields=['team']),
            # Name search optimization (used in search views and autocomplete)
            models.Index(fields=['name']),
            models.Index(fields=['last_name', 'first_name']),
            # Level and position filtering (used in search and filtering)
            models.Index(fields=['level', 'position']),
            models.Index(fields=['position', 'level']),
            # Ownership filtering combined with other common filters
            models.Index(fields=['team', 'level']),
            models.Index(fields=['team', 'position']),
            # Player ID crosswalks for data import/sync
            models.Index(fields=['mlbam_id']),
            models.Index(fields=['fg_id']),
            models.Index(fields=['fantrax_id']),
            # Ownership status
            models.Index(fields=['is_owned']),
            models.Index(fields=['is_owned', 'team']),
            models.Index(fields=['is_owned', 'level']),
            
            # READ-HEAVY OPTIMIZATIONS (perfect for low-write workloads)
            # Covering indexes - include frequently accessed columns to avoid table lookups
            models.Index(fields=['team'], include=['name', 'position', 'level'], name='idx_player_team_cov'),
            models.Index(fields=['name'], include=['team', 'position', 'level'], name='idx_player_name_cov'),
            models.Index(fields=['last_name', 'first_name'], include=['team', 'position', 'level'], name='idx_player_fname_cov'),
            
            # Partial indexes for frequently filtered subsets
            models.Index(fields=['team', 'position'], condition=models.Q(level__in=['V', 'A', 'B']), name='idx_upper_level_play'),
            models.Index(fields=['name'], condition=models.Q(level='V'), name='idx_vet_players_name'),
            models.Index(fields=['position'], condition=models.Q(level='V'), name='idx_vet_players_pos'),
            
            # Protection status optimizations (used in draft prep)
            models.Index(fields=['team'], condition=models.Q(cannot_be_protected=True), name='idx_unprotectable_play'),
            models.Index(fields=['team'], condition=models.Q(covid_protected=True), name='idx_covid_protected_play'),
            
            # Trade block optimization (if used frequently)
            models.Index(fields=['is_ulmg_trade_block'], condition=models.Q(is_ulmg_trade_block=True), name='idx_trade_block_play'),
            models.Index(fields=['team', 'is_ulmg_trade_block']),
        ]

    def __unicode__(self):
        if self.get_team():
            return "%s (%s)" % (self.name, self.get_team().abbreviation)
        return self.name

    def latest_hit_stats(self):
        stats = PlayerStatSeason.objects.filter(player=self, is_career=False).exclude(classification__in=PlayerStatSeason.NOT_REAL).first()
        if stats:
            return stats.hit_stats
        return None

    def latest_pit_stats(self):
        stats = PlayerStatSeason.objects.filter(player=self, is_career=False).exclude(classification__in=PlayerStatSeason.NOT_REAL).first()
        if stats:
            return stats.pitch_stats
        return None

    @property
    def mlb_image_url(self):
        if self.mlbam_id:
            return f"https://img.mlbstatic.com/mlb-photos/image/upload/w_213,d_people:generic:headshot:silo:current.png,q_auto:best,f_auto/v1/people/{self.mlbam_id}/headshot/silo/current"
        return None

    @property
    def mlb_url(self):
        if self.mlbam_id:
            return f"https://www.mlb.com/player/{self.mlbam_id}/"
        return None

    @property
    def mlb_api_url(self):
        if self.mlbam_id:
            return f"https://statsapi.mlb.com/api/v1/people/{self.mlbam_id }"
        return None

    @property
    def latest_rating(self):
        ratings = ProspectRating.objects.filter(player=self).order_by("-year")
        if len(ratings) > 0:
            return ratings[0]
        return None

    def set_fg_url(self):
        if self.fg_id:
            self.fg_url = (
                "https://www.fangraphs.com/statss.aspx?playerid=%s" % self.fg_id
            )

    def to_api_obj(self):
        # Get current season status for season-specific fields
        current_status = self.current_season_status()
        
        payload = {
            "level": self.level,
            "name": self.name,
            "position": self.position,
            "strat_defense": self.defense_display(),
            "age": self.age,
            "bref_img": self.bref_img,
            "ids": {
                "mlbam_id": self.mlbam_id,
                "fg_id": self.fg_id,
                "fg_url": self.fg_url,
                "mlb_dotcom_url": self.mlb_dotcom_url,
            },
            "notes": self.notes,
            "is_owned": self.is_owned,
            "is_carded": self.is_carded(),
            "is_amateur": current_status.is_amateur if current_status else False,
            "is_ulmg_mlb_roster": current_status.is_ulmg_mlb_roster if current_status else False,
            "is_aaa_roster": current_status.is_ulmg_aaa_roster if current_status else False,
            "is_35man_roster": current_status.is_ulmg35man_roster if current_status else False,
            "is_ulmg_reserve": self.is_ulmg_reserve,
            "is_ulmg_1h_p": self.is_ulmg_1h_p,
            "is_ulmg_1h_c": self.is_ulmg_1h_c,
            "is_ulmg_1h_pos": self.is_ulmg_1h_pos,
            "is_ulmg_2h_p": self.is_ulmg_2h_p,
            "is_ulmg_2h_c": self.is_ulmg_2h_c,
            "is_ulmg_2h_pos": self.is_ulmg_2h_pos,
            "is_ulmg_2h_draft": self.is_ulmg_2h_draft,
            "is_ulmg_protected": self.is_ulmg_protected,
            "is_ulmg_mlb_roster": self.is_ulmg_mlb_roster,
            "is_ulmg_aaa_roster": self.is_ulmg_aaa_roster,
            "team": None,
        }

        if self.team:
            payload["team"] = self.team.to_api_obj()

        return payload

    def to_dict(self):
        return self.to_api_obj()

    def defense_display(self):
        if self.defense:
            sortdef = [
                {
                    "display": f"{d.split('-')[0]}{d.split('-')[2]}",
                    "sort": f"{d.split('-')[1]}{d.split('-')[2]}",
                }
                for d in self.defense
            ]
            return ", ".join(
                [x["display"] for x in sorted(sortdef, key=lambda x: x["sort"])]
            )
        return None

    def roster_defense_display(self):
        """
        Carded defense for the roster Def column.
        Each position he qualifies at, with its runs, in the column's display order.
        None when this card season has no carded glove.
        """
        if hasattr(self, "roster_cards"):
            card = self.roster_cards[0] if self.roster_cards else None
        elif self.pk:
            card = self.cards.filter(season=cards.card_season()).first()
        else:
            card = None
        if card is None:
            return None
        return cards.format_defense_display(card.defense_display())

    @property
    def age(self):
        if self.birthdate:
            now = timezone.now().date()
            return relativedelta(now, self.birthdate).years
        elif self.raw_age:
            return self.raw_age
        return None

    def get_team(self):
        """
        Defaults to the denormalized team attribute, if it exists.
        """
        if self.team:
            return self.team
        return None

    def owner(self):
        """
        Determine who owns this player.
        """
        if self.get_team():
            return self.get_team()
        return None

    def set_name(self):
        """
        Turn first / last into a name or
        """
        if self.first_name and self.last_name:
            name_string = "%s" % self.first_name
            name_string += " %s" % self.last_name
            self.name = name_string

        if self.name:
            if not self.first_name and not self.last_name:
                n = HumanName(self.name)
                self.first_name = n.first
                if n.middle:
                    self.first_name = n.first + " " + n.middle
                self.last_name = n.last
                if n.suffix:
                    self.last_name = n.last + " " + n.suffix

    def set_ids(self):
        if self.fg_url and not self.fg_id:
            if self.fg_url:
                if "?playerid=" in self.fg_url:
                    self.fg_id = self.fg_url.split("?playerid=")[1].split("&")[0]

    def set_level_order(self):
        if self.level:
            if self.level == "V":
                self.level_order = 9
            if self.level == "A":
                self.level_order = 5
            if self.level == "B":
                self.level_order = 0

    def set_owned(self):
        if self.team == None:
            self.is_owned = False
        else:
            self.is_owned = True

    def set_protected(self):
        # Set protections
        if (
            self.is_ulmg_reserve
            or self.is_ulmg_1h_p
            or self.is_ulmg_1h_c
            or self.is_ulmg_1h_pos
            or self.is_ulmg_2h_p
            or self.is_ulmg_2h_c
            or self.is_ulmg_2h_pos
            or self.is_ulmg_mlb_roster
            or self.is_ulmg_protected
        ):
            self.is_ulmg_protected = True
        else:
            self.is_ulmg_protected = False

    @property
    def is_ulmg_active_mlb_roster(self):
        """True when the player counts toward the league MLB (30-man) roster in ULMG."""
        return (
            self.is_ulmg_mlb_roster
            and not self.is_ulmg_aaa_roster
            and not self.is_ulmg_reserve
        )

    @cached_property
    def stat_season_display_row(self):
        """
        Primary PlayerStatSeason row for the stats display year (see get_stats_display_season_cap):
        same ordering as the team roster prefetch (classification ascending, e.g. 1-mlb before 2-milb).
        """
        if hasattr(self, "current_season_stats"):
            rows = self.current_season_stats
            return rows[0] if rows else None
        stats_season = utils.get_stats_display_season_cap()
        return PlayerStatSeason.objects.filter(
            player=self,
            season=stats_season,
            is_career=False,
        ).exclude(classification__in=PlayerStatSeason.NOT_REAL).order_by("classification").first()

    @property
    def stat_season_level(self):
        """League / org level from the display-season stat row (e.g. MLB, AAA); falls back to ULMG V/A/B."""
        row = self.stat_season_display_row
        if not row:
            return None
        if row.level:
            return row.level
        return self.level

    @property
    def bats_throws_display(self):
        """Bats/throws for hitters, e.g. L/R or S/L."""
        if self.position == self.PITCHER:
            return None
        if self.bats and self.throws:
            return f"{self.bats}/{self.throws}"
        return self.bats or self.throws

    @property
    def throwing_arm_display(self):
        """Throwing hand for pitchers."""
        if self.position != self.PITCHER:
            return None
        return self.throws

    @property
    def stat_season_roster_resource_status(self):
        """
        Roster-resource style line: FanGraphs ``role`` when present (bench, rotation, IL, etc.),
        else MLB depth-chart style ``current_mlb_roster_status``, else ``roster_status``,
        else short labels from roster flags.
        """
        row = self.stat_season_display_row
        if not row:
            return None
        if row.role and row.role.strip():
            return row.role.strip()
        if row.current_mlb_roster_status and row.current_mlb_roster_status.strip():
            return row.current_mlb_roster_status.strip()
        if row.roster_status and row.roster_status.strip():
            return row.roster_status.strip()
        if row.is_injured:
            return "Injured"
        if row.is_starter:
            return "Starter"
        if row.is_bench:
            return "Bench"
        if row.is_bullpen:
            return "Bullpen"
        return None

    def get_best_stat_season(self):
        """
        Get the best PlayerStatSeason for this player, sorted by newest season
        and highest classification (1-mlb is highest, 5-college is lowest).
        Caps at utils.get_stats_display_season_cap() (the league stat-season cap).
        Returns None if no stat seasons exist.

        If prefetched data is available (via 'current_season_stats' or 'all_stat_seasons'),
        uses that instead of querying the database.
        """
        if hasattr(self, "current_season_stats"):
            rows = self.current_season_stats
            return rows[0] if rows else None

        stats_season = utils.get_stats_display_season_cap()

        # Check if prefetched stat seasons are available (from prefetch_related)
        if hasattr(self, 'all_stat_seasons') and self.all_stat_seasons:
            # Filter out career stats and cap at stats_season
            non_career = [
                s for s in self.all_stat_seasons
                if not s.is_career and (s.season or 0) <= stats_season and s.classification not in PlayerStatSeason.NOT_REAL
            ]
            if non_career:
                # Sort by season desc, then classification (1-mlb is highest)
                return sorted(non_career, key=lambda x: (-x.season or 0, x.classification or ''))[0]
            return None

        # Fall back to database query if no prefetched data
        return PlayerStatSeason.objects.filter(
            player=self,
            is_career=False,
            season__lte=stats_season,
        ).exclude(classification__in=PlayerStatSeason.NOT_REAL).order_by('-season', 'classification').first()

    def set_current_mlb_org(self):
        """
        Get the current season's MLB organization for this player.
        Returns None if no current season data exists.
        """
        try:
            current_season = league.current_season()
            current_status = PlayerStatSeason.objects.filter(
                player=self, 
                season=current_season,
                is_career=False,
            ).exclude(classification__in=PlayerStatSeason.NOT_REAL).first()
            current_mlb_org = current_status.mlb_org if current_status else None
            self.current_mlb_org = current_mlb_org
        except ValueError:
            pass

    def current_season_status(self):
        """
        Get the current season's PlayerStatSeason for this player.
        Returns None if no current season data exists.
        """
        try:
            current_season = league.current_season()
            return PlayerStatSeason.objects.filter(
                player=self, 
                season=current_season,
                is_career=False,
            ).exclude(classification__in=PlayerStatSeason.NOT_REAL).first()
        except ValueError:
            pass

    def is_carded(self):
        """
        Check if player is carded in the current season.
        Carded means an MLB appearance (PA, IP, or G) in the current season.
        """
        current_status = self.current_season_status()
        if not current_status or current_status.classification != "1-mlb":
            return False
        return current_status.has_mlb_appearances()

    def is_carded_for_season(self, season):
        """True when the player had a card (MLB experience) in the given season."""
        if season in (self.carded_seasons or []):
            return True
        stat_rows = PlayerStatSeason.objects.filter(
            player=self,
            season=season,
            is_career=False,
        )
        if stat_rows.filter(carded=True).exists():
            return True
        return stat_rows.filter(classification="1-mlb").filter(
            utils.mlb_appearances_q()
        ).exists()

    @property
    def is_carded_for_previous_season(self):
        return self.is_carded_for_season(league.current_season() - 1)

    def team_display(self):
        if self.team:
            return self.team.abbreviation
        return None

    def set_position(self):
        if self.position:
            self.position = utils.normalize_pos(self.position)
        else:
            self.position = "DH"  # Default for unknown positions

    def set_carded_seasons(self):
        seasons = []
        try:
            for season in PlayerStatSeason.objects.filter(
                player=self,
                is_career=False,
                classification="1-mlb",
            ).filter(utils.mlb_appearances_q()).values_list("season", flat=True).distinct():
                if season and season not in seasons:
                    seasons.append(season)
            self.carded_seasons = sorted(seasons) if seasons else []
        except (ValueError, TypeError):
            self.carded_seasons = self.carded_seasons or []

    def save(self, *args, **kwargs):
        """
        Some light housekeeping.
        """
        self.set_name()
        self.set_position()
        self.set_ids()
        self.set_fg_url()
        self.set_level_order()
        self.set_owned()
        self.set_protected()
        self.set_carded_seasons()
        self.set_current_mlb_org()

        super().save(*args, **kwargs)


class PlayerStatSeason(BaseModel):
    player = models.ForeignKey(Player, on_delete=models.SET_NULL, blank=True, null=True)
    season = models.IntegerField(blank=True, null=True)
    # When True, this row represents an aggregated "career" season for the player
    is_career = models.BooleanField(default=False)
    # A ULMG sim season's line, the sum of its final games' box scores
    # (ulmg.season_record). Steamer and OOPSY are projection systems for a
    # season that has not been played. Every other classification is real stats.
    ULMG = "6-ulmg"
    STEAMER = "7-steamer"
    OOPSY = "8-oopsy"
    NOT_REAL = (ULMG, STEAMER, OOPSY)
    PROJECTIONS = (STEAMER, OOPSY)
    CLASSIFICATION_CHOICES = (
        ("1-mlb", "1-mlb"),
        ("2-milb", "2-milb"),
        ("3-npb", "3-npb"),
        ("4-kbo", "4-kbo"),
        ("5-college", "5-college"),
        (ULMG, ULMG),
        (STEAMER, STEAMER),
        (OOPSY, OOPSY),
    )
    classification = models.CharField(max_length=255, choices=CLASSIFICATION_CHOICES, null=True)
    level = models.CharField(max_length=255, blank=True, null=True)
    hit_stats = models.JSONField(null=True, blank=True)
    pitch_stats = models.JSONField(null=True, blank=True)
    minors = models.BooleanField(default=False)
    carded = models.BooleanField(default=False)
    previous_carded = models.BooleanField(default=False)
    owned = models.BooleanField(default=False)
    
    # DEFENSE (season-specific defensive ratings)
    defense = ArrayField(models.CharField(max_length=10), blank=True, null=True)
    fg_positions = ArrayField(
        models.CharField(max_length=10),
        blank=True,
        null=True,
        help_text="FanGraphs roster position1 tokens when Strat defense is unavailable",
    )
    fielding_stats = models.JSONField(
        null=True,
        blank=True,
        help_text="FanGraphs fielding leaderboard rows keyed by position (Pos), with innings (inn) and fielding runs (frp)",
    )
    split_stats = models.JSONField(
        null=True,
        blank=True,
        help_text="FanGraphs splits-tool rows keyed by split: bat_vs_lhp, bat_vs_rhp, pit_vs_lhh, pit_vs_rhh",
    )

    # SEASON-SPECIFIC ROSTER STATUS (moved from Player model)
    is_starter = models.BooleanField(default=False)
    is_bench = models.BooleanField(default=False)
    is_player_pool = models.BooleanField(default=False)
    is_injured = models.BooleanField(default=False)
    injury_description = models.CharField(max_length=255, null=True, blank=True)
    role = models.CharField(max_length=255, null=True, blank=True)
    role_type = models.CharField(max_length=255, null=True, blank=True)
    roster_status = models.CharField(max_length=255, null=True, blank=True)
    current_mlb_roster_status = models.CharField(max_length=255, null=True, blank=True)
    mlb_org = models.CharField(max_length=255, null=True, blank=True)
    is_mlb40man = models.BooleanField(default=False)
    is_bullpen = models.BooleanField(default=False)
    is_mlb = models.BooleanField(default=False)
    is_amateur = models.BooleanField(default=False)
    is_ulmg_mlb_roster = models.BooleanField(default=False)
    is_ulmg_aaa_roster = models.BooleanField(default=False)
    is_ulmg35man_roster = models.BooleanField(default=False)

    def __unicode__(self):
        label = "career" if self.is_career else self.season
        return f"{self.player} @ {label} @ {self.classification}"

    def save(self, *args, **kwargs):
        if self.classification == "1-mlb" and not self.is_career:
            self.carded = self.has_mlb_appearances()
        self.set_previous_carded()
        super().save(*args, **kwargs)

    def has_mlb_appearances(self):
        """True when this row reflects actual MLB hitting or pitching appearances."""
        if self.hit_stats:
            pa = self.hit_stats.get("pa") or self.hit_stats.get("plate_appearances") or 0
            games = self.hit_stats.get("g") or 0
            try:
                if int(pa) > 0 or int(games) > 0:
                    return True
            except (TypeError, ValueError):
                pass

        if self.pitch_stats:
            ip = self.pitch_stats.get("ip") or 0
            games = self.pitch_stats.get("g") or 0
            try:
                if float(ip) > 0 or int(games) > 0:
                    return True
            except (TypeError, ValueError):
                pass

        return False

    def set_previous_carded(self):
        try:
            obj = PlayerStatSeason.objects.get(classification="1-mlb", season=self.season-1)
            self.previous_carded = True

        except:
            pass

    def clean_classification(self):
        try:
            return self.classification.split('-')[1]
        except:
            pass
        return None

    @property
    def projection_label(self):
        """Display name for a projection classification, or None for a played line."""
        if self.classification == self.STEAMER:
            return "Steamer"
        if self.classification == self.OOPSY:
            return "OOPSY"
        return None

    def player_level_class(self):
        """
        Determine the player's level classification for CSS styling:
        - 'mlb': Has MLB stats (classification="1-mlb" with actual stats)
        - 'milb': Has MiLB stats (classification="2-milb") or MLB organization but no MLB stats
        - 'amateur': Foreign leagues (NPB, KBO, NCAA), no stats, or no professional organization
        """
        if self.classification in (self.STEAMER, self.OOPSY):
            return "amateur"

        # Check for MLB stats (classification="1-mlb" with actual stats)
        if (self.classification == "1-mlb" and 
            ((self.hit_stats and self.hit_stats.get('plate_appearances', 0) > 0) or
             (self.pitch_stats and self.pitch_stats.get('ip', 0) > 0))):
            return 'mlb'
        
        # Check for minor league stats (classification="2-milb") or MLB organization
        if (self.classification == "2-milb" or 
            (self.mlb_org and self.classification not in ["3-npb", "4-kbo", "5-college"])):
            return 'milb'
        
        # Foreign leagues (NPB, KBO, NCAA) and amateurs should be 'amateur'
        if self.classification in ["3-npb", "4-kbo", "5-college"]:
            return 'amateur'
        
        # Default to amateur if no pro stats or organization
        return 'amateur'

    def is_on_il(self):
        """
        Check if player is on any injured list (IL) based on any role or status field.
        Checks roster_status, role, and role_type for an IL token, not the letters inside MiLB.
        """
        return any(_injured_list(field) for field in (self.roster_status, self.role, self.role_type))

    def role_type_class(self):
        """Determine CSS class based on role_type for background colors."""
        # Highest priority: an injured-list token in roster_status, role, or role_type.
        for field in [self.roster_status, self.role, self.role_type]:
            if _injured_list(field):
                return 'player-role-il'

        if self.role_type:
            role_type_upper = self.role_type.upper()
            # Check for MiLB
            if 'MILB' in role_type_upper:
                return 'player-role-milb'
            else:
                # Has role_type but not IL or MiLB
                return 'player-role-default'
        else:
            # Blank/empty role_type
            return 'player-role-blank'

    # Stat field access methods using constants
    def get_hitting_stat(self, stat_name):
        """Get hitting stat value using constant name (e.g., 'PLATE_APPEARANCES')"""
        if not self.hit_stats:
            return None
        field_name = HITTING_STATS.get(stat_name)
        if not field_name:
            return None
        return self.hit_stats.get(field_name)
    
    def get_pitching_stat(self, stat_name):
        """Get pitching stat value using constant name (e.g., 'GAMES')"""
        if not self.pitch_stats:
            return None
        field_name = PITCHING_STATS.get(stat_name)
        if not field_name:
            return None
        return self.pitch_stats.get(field_name)
    
    def has_hitting_stats(self):
        """Check if player has meaningful hitting stats"""
        pa = self.get_hitting_stat('PLATE_APPEARANCES')
        return pa is not None and pa >= STAT_THRESHOLDS['MIN_PLATE_APPEARANCES']
    
    def has_pitching_stats(self):
        """Check if player has meaningful pitching stats"""
        games = self.get_pitching_stat('GAMES')
        return games is not None and games >= STAT_THRESHOLDS['MIN_GAMES_PITCHED']
    
    def has_starting_pitching_stats(self):
        """Check if player has games started as a pitcher"""
        gs = self.get_pitching_stat('GAMES_STARTED')
        return gs is not None and gs >= STAT_THRESHOLDS['MIN_GAMES_STARTED']
    
    def has_substantial_pitching_stats(self):
        """Check if player has substantial innings pitched"""
        ip = self.get_pitching_stat('INNINGS_PITCHED')
        return ip is not None and ip >= STAT_THRESHOLDS['MIN_INNINGS_PITCHED']

    def defense_display(self):
        """Display defense ratings in a formatted string, same format as Player.defense_display()"""
        if self.defense:
            sortdef = [
                {
                    "display": f"{d.split('-')[0]}{d.split('-')[2]}",
                    "sort": f"{d.split('-')[1]}{d.split('-')[2]}",
                }
                for d in self.defense
            ]
            return ", ".join(
                [x["display"] for x in sorted(sortdef, key=lambda x: x["sort"])]
            )
        return None

    def fg_positions_display(self):
        """Display FanGraphs roster position1 tokens for hitters."""
        return utils.format_fg_positions_display(self.fg_positions)

    def position_display(self):
        """
        Primary position display for a stat season: Strat defense when loaded,
        otherwise FanGraphs position1 tokens for position players.
        """
        strat = self.defense_display()
        if strat:
            return strat
        if self.player and self.player.position == "P":
            return None
        return self.fg_positions_display()

    class Meta:
        ordering = ['season', 'classification']
        # Prevent duplicate records for the same player/season/classification combination,
        # and allow a single distinct career row per player/classification.
        unique_together = [
            ['player', 'season', 'classification'],
        ]
        indexes = [
            # Single field indexes for common filters
            models.Index(fields=['season']),  # Most common filter
            models.Index(fields=['minors']),  # mlb vs minors filtering
            models.Index(fields=['owned']),   # Ownership filtering
            models.Index(fields=['carded']),  # Carded status filtering
            
            # Composite indexes for common combinations
            models.Index(fields=['season', 'minors']),  # Season + league level
            models.Index(fields=['season', 'owned']),   # Season + ownership
            models.Index(fields=['season', 'minors', 'owned']),  # Three-way common combo
            models.Index(fields=['player', 'season']),  # Player's seasons lookup
            
            # Search optimization indexes
            models.Index(fields=['minors', 'owned', 'carded']),  # Filter combinations
            models.Index(fields=['season', 'classification']),   # Already in ordering, but explicit
            models.Index(fields=['is_career', 'classification']),
            models.Index(fields=['player', 'is_career']),
            models.Index(fields=['classification']),  # Individual classification filtering
            models.Index(fields=['level']),  # Individual level filtering (AAA, AA, etc.)
            
            # Index page optimization - unowned MLB players with stats
            models.Index(fields=['season', 'classification', 'owned']),  # Index page base filter
            
            # Additional optimizations for popular query patterns
            models.Index(fields=['season', 'classification', 'owned', 'player']),  # Index + player lookup
            models.Index(fields=['season', 'owned', 'classification']),  # Alternative ordering for search
            models.Index(fields=['owned', 'season', 'classification']),  # Ownership-first filtering
            models.Index(fields=['classification', 'season', 'owned']),  # Classification-first filtering
            
            # Team-based filtering (for team detail pages accessing PlayerStatSeason)
            models.Index(fields=['season', 'player']),  # Season + player lookup (already exists but ensuring)
            
            # Protection and roster status queries
            models.Index(fields=['season', 'is_ulmg35man_roster']),
            models.Index(fields=['season', 'is_ulmg_mlb_roster']),
            models.Index(fields=['season', 'owned', 'is_ulmg35man_roster']),
            
            # READ-HEAVY OPTIMIZATIONS (perfect for low-write workloads)
            # Covering indexes - include frequently accessed columns to avoid table lookups
            models.Index(fields=['season', 'classification', 'owned'], include=['player', 'carded', 'minors'], name='idx_pss_main_covering'),
            models.Index(fields=['player', 'season'], include=['classification', 'owned', 'carded'], name='idx_pss_player_covering'),
            
            # Partial indexes for boolean filters (much smaller, faster for read-heavy workloads)
            models.Index(fields=['season', 'classification'], condition=models.Q(owned=False), name='idx_unowned_players'),
            models.Index(fields=['season', 'classification'], condition=models.Q(carded=True), name='idx_carded_players'),
            models.Index(fields=['season'], condition=models.Q(classification='1-mlb', owned=False), name='idx_unowned_mlb'),
            
            # JSON field optimizations for stats queries (GIN indexes for complex JSON operations)
            models.Index(fields=['season', 'classification'], condition=models.Q(hit_stats__isnull=False), name='idx_hitters_with_stats'),
            models.Index(fields=['season', 'classification'], condition=models.Q(pitch_stats__isnull=False), name='idx_pitchers_with_stats'),
            
            # Roster status optimizations (frequently queried in team views)
            models.Index(fields=['season', 'is_ulmg_mlb_roster', 'is_ulmg_aaa_roster']),
            models.Index(fields=['season', 'roster_status']),
            models.Index(fields=['season', 'mlb_org']),
            
            # Injury list optimization
            models.Index(fields=['season'], condition=models.Q(roster_status__startswith='IL-'), name='idx_injured_players'),
        ]
        constraints = [
            # Enforce at most one career row per player+classification
            models.UniqueConstraint(
                fields=['player', 'classification'],
                condition=models.Q(is_career=True),
                name='unique_career_pss_per_player_classification',
            ),
        ]


class LeaguePlatoonLine(BaseModel):
    """
    The league's line in each handedness cell for one card season, written by generate_cards.
    cells is {"LvR": {"pa": n, and the eight hitter rates}, ...}, batter side then pitcher hand,
    built by cards.league_platoon_cells from that season's 1-mlb hitter splits.
    """
    season = models.IntegerField(unique=True)
    cells = models.JSONField(default=dict)

    class Meta:
        ordering = ["-season"]

    def __unicode__(self):
        return f"{self.season} league platoon line"

    @classmethod
    def baselines(cls, season):
        """cards.platoon_baselines for the season, or None without a line thick enough to use."""
        line = cls.objects.filter(season=season).first()
        return cards.platoon_baselines(line.cells) if line else None


class Card(BaseModel):
    """
    Engine card for one player and one card season, generated from that season's 1-mlb PlayerStatSeason.
    Rate dicts use the engine's HitterRates / PitcherRates / FatigueProfile keys.
    Batted-ball dicts use the engine's BattedBallRates keys (gb, fb, ld); None means league rates.
    Defense holds slotted runs per position to one decimal; the engine takes runs / 10.
    The _vs_ rate dicts are platoon splits regressed toward the overall rates; the
    counts beside them are the split's own PA or BF (0 when the split is the overall card).
    Running (hitters only): regressed steal success, steal attempts per time on first, and speed.
    Speed is Statcast sprint speed on a 0-to-10 scale, nudged by FanGraphs BsR. FanGraphs Spd fills in when sprint speed is missing.
    Bunt and hit-and-run grades are letters computed from speed and the strikeout rate. They are not stored.
    """
    player = models.ForeignKey(Player, on_delete=models.CASCADE, related_name="cards")
    season = models.IntegerField()

    plate_appearances = models.IntegerField(blank=True, null=True)
    wrc_plus = models.FloatField(blank=True, null=True)
    hitter_rates = models.JSONField(blank=True, null=True)
    plate_appearances_vs_lhp = models.IntegerField(blank=True, null=True)
    hitter_rates_vs_lhp = models.JSONField(blank=True, null=True)
    plate_appearances_vs_rhp = models.IntegerField(blank=True, null=True)
    hitter_rates_vs_rhp = models.JSONField(blank=True, null=True)
    hitter_batted_balls = models.JSONField(blank=True, null=True)
    primary_position = models.CharField(max_length=2, blank=True, null=True)
    defense = models.JSONField(blank=True, null=True)
    steal_success = models.FloatField(blank=True, null=True)
    steal_attempt_rate = models.FloatField(blank=True, null=True)
    spd = models.FloatField(blank=True, null=True)

    batters_faced = models.IntegerField(blank=True, null=True)
    pitcher_rates = models.JSONField(blank=True, null=True)
    batters_faced_vs_lhh = models.IntegerField(blank=True, null=True)
    pitcher_rates_vs_lhh = models.JSONField(blank=True, null=True)
    batters_faced_vs_rhh = models.IntegerField(blank=True, null=True)
    pitcher_rates_vs_rhh = models.JSONField(blank=True, null=True)
    pitcher_batted_balls = models.JSONField(blank=True, null=True)
    fatigue = models.JSONField(blank=True, null=True)

    class Meta:
        unique_together = [["player", "season"]]
        ordering = ["-season"]

    def __unicode__(self):
        return f"{self.player} @ {self.season} card"

    def _defense_view(self):
        """The primary position and throwing hand that decide where his glove is listed."""
        player = self.player if self.player_id else None
        primary_player = None if self.primary_position else player
        throws = player.throws if player is not None else None
        return cards.playing_primary(self, primary_player), throws

    def _played_positions(self):
        """Positions with innings in the qualifying window, or None when no fielding is loaded."""
        player = self.player if self.player_id else None
        return cards.played_positions(player, self.season)

    def sim_defense_rating(self, position):
        """The engine's DefenseRating at a position, or None where he cannot be slotted."""
        primary, throws = self._defense_view()
        if position not in cards.eligible_positions(primary, self.defense, throws, self._played_positions()):
            return None
        runs = cards.slotted_runs(self.defense, primary, position)
        if runs is None:
            return None
        return {"rating": cards.sim_defense(runs), "measured_at": position}

    @classmethod
    def league_spd(cls, season):
        """
        League Spd for a card season: the plate-appearance-weighted mean of card Spd.
        Cards without Spd or plate appearances do not count. None when no card counts.
        This is the engine's `league_spd` step input.
        """
        totals = cls.objects.filter(season=season, spd__isnull=False, plate_appearances__gt=0).aggregate(
            weighted=models.Sum(models.F("spd") * models.F("plate_appearances"), output_field=models.FloatField()),
            plate_appearances=models.Sum("plate_appearances"),
        )
        if not totals["plate_appearances"]:
            return None
        return totals["weighted"] / totals["plate_appearances"]

    def runner_rating(self, runner_id):
        """The engine's RunnerRating for this card, under the id the engine knows him by."""
        return {"id": runner_id, "steal_success": self.steal_success, "spd": self.spd}

    def _strikeout_rate(self):
        rates = self.hitter_rates or {}
        return rates.get("k")

    def bunt_grade(self):
        """A–E bunt read from speed and the strikeout rate. None when either is missing."""
        return cards.bunt_grade(self.spd, self._strikeout_rate())

    def hit_and_run_grade(self):
        """A–E hit-and-run read from speed and the strikeout rate. None when either is missing."""
        return cards.hit_and_run_grade(self.spd, self._strikeout_rate())

    def defense_display(self):
        primary, throws = self._defense_view()
        return cards.shown_defense(self.defense, primary, throws, self._played_positions())

    @staticmethod
    def _slash_line(hits, total_bases, bb, hbp, k, hr):
        at_bats = 1 - bb - hbp
        return {
            "avg": hits / at_bats if at_bats > 0 else None,
            "obp": hits + bb + hbp,
            "slg": total_bases / at_bats if at_bats > 0 and total_bases is not None else None,
            "k_pct": k,
            "bb_pct": bb,
            "hr_pct": hr,
        }

    @classmethod
    def _hitter_line_from(cls, r):
        if not r:
            return None
        hits = r["single"] + r["double"] + r["triple"] + r["hr"]
        total_bases = r["single"] + 2 * r["double"] + 3 * r["triple"] + 4 * r["hr"]
        return cls._slash_line(hits, total_bases, r["bb"], r["hbp"], r["k"], r["hr"])

    @classmethod
    def _pitcher_line_from(cls, r):
        if not r:
            return None
        return cls._slash_line(r["h"] + r["hr"], None, r["bb"], r["hbp"], r["k"], r["hr"])

    def hitter_line(self):
        """AVG/OBP/SLG and K%/BB%/HR% computed from the card rates, per plate appearance."""
        return self._hitter_line_from(self.hitter_rates)

    def pitcher_line(self):
        """The same line allowed, per batter faced. The pitcher card has no extra-base split, so no SLG."""
        return self._pitcher_line_from(self.pitcher_rates)

    def hitter_lines(self):
        """(label, PA, line) for the overall card, then versus left- and right-handed pitchers."""
        rows = [
            ("Overall", self.plate_appearances, self.hitter_rates),
            ("vs LHP", self.plate_appearances_vs_lhp, self.hitter_rates_vs_lhp),
            ("vs RHP", self.plate_appearances_vs_rhp, self.hitter_rates_vs_rhp),
        ]
        return [(label, count, self._hitter_line_from(rates)) for label, count, rates in rows if rates]

    def pitcher_lines(self):
        """(label, BF, line) for the overall card, then versus left- and right-handed batters."""
        rows = [
            ("Overall", self.batters_faced, self.pitcher_rates),
            ("vs LHH", self.batters_faced_vs_lhh, self.pitcher_rates_vs_lhh),
            ("vs RHH", self.batters_faced_vs_rhh, self.pitcher_rates_vs_rhh),
        ]
        return [(label, count, self._pitcher_line_from(rates)) for label, count, rates in rows if rates]


class DraftPick(BaseModel):
    AA_TYPE = "aa"
    OPEN_TYPE = "open"
    BALANCE_TYPE = "balance"
    DRAFT_TYPE_CHOICES = (
        (AA_TYPE, "aa"),
        (OPEN_TYPE, "open"),
        (BALANCE_TYPE, "balance"),
    )
    draft_type = models.CharField(max_length=255, choices=DRAFT_TYPE_CHOICES, null=True)
    draft_round = models.IntegerField(null=True)
    year = models.CharField(max_length=4)
    pick_number = models.IntegerField(null=True, blank=True)
    overall_pick_number = models.IntegerField(null=True, blank=True)
    OFFSEASON = "offseason"
    MIDSEASON = "midseason"
    SEASON_CHOICES = (
        (OFFSEASON, "offseason"),
        (MIDSEASON, "midseason"),
    )
    season = models.CharField(max_length=255, choices=SEASON_CHOICES)
    slug = models.CharField(max_length=255, null=True, blank=True)
    team = models.ForeignKey(
        Team, on_delete=models.SET_NULL, blank=True, null=True, related_name="team"
    )
    team_name = models.CharField(max_length=255, blank=True, null=True)
    player = models.ForeignKey(Player, on_delete=models.SET_NULL, blank=True, null=True)
    player_name = models.CharField(max_length=255, blank=True, null=True)
    pick_notes = models.TextField(blank=True, null=True)
    original_team = models.ForeignKey(
        Team,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="original_team",
    )
    skipped = models.BooleanField(default=False)

    class Meta:
        ordering = ["-year", "-season", "draft_type", "draft_round", "pick_number"]
        indexes = [
            # Team-based queries (heavily used in team detail views)
            models.Index(fields=['team']),
            models.Index(fields=['year', 'team']),
            models.Index(fields=['year', 'season', 'team']),
            # Draft admin queries
            models.Index(fields=['year', 'season', 'draft_type']),
            # Player lookup optimization
            models.Index(fields=['player']),
            # Overall pick number for ordering
            models.Index(fields=['overall_pick_number']),
            # Common filter combinations
            models.Index(fields=['year', 'season']),
            models.Index(fields=['season', 'draft_type']),
        ]

    def __unicode__(self):
        return "%s %s %s (%s)" % (self.year, self.season, self.slug, self.team)

    def to_api_obj(self):
        payload = {}
        payload['draft_type'] = self.draft_type
        payload['draft_round'] = self.draft_round
        payload['year'] = self.year
        payload['pick_number'] = self.pick_number
        payload['overall_pick_number'] = self.overall_pick_number
        payload['season'] = self.season
        payload['slug'] = self.slug
        payload['team_name'] = self.team_name
        payload['player_name'] = self.player_name
        payload['skipped'] = self.skipped
        payload['original_team'] = None
        payload['team'] = None
        payload['player'] = None

        if self.original_team:
            payload['original_team'] = self.original_team.to_api_obj()

        if self.team:
            payload['team'] = self.team.to_api_obj()

        if self.player:
            payload['player'] = self.player.to_api_obj()

        return payload

    def slugify(self):
        dt = (self.draft_type or "").upper()

        if self.draft_type == "aa":
            dt = "AA"

        if self.draft_type == "open":
            dt = "OP"

        if self.draft_type == "balance":
            dt = "CB"

        self.slug = f"{self.original_team} {dt}{self.draft_round}"
        if self.player:
            self.slug = (
                f"{self.original_team} {dt}{self.draft_round} ({self.player.name})"
            )

    def set_overall_pick_number(self):
        if self.pick_number:
            rnd = self.draft_round - 1
            self.overall_pick_number = self.pick_number + (rnd * 16)

    def set_original_team(self):
        if not self.original_team and self.team:
            self.original_team = self.team

    def set_player_name(self):
        if self.player:
            self.player_name = self.player.name

    def save(self, *args, **kwargs):
        ## Need to comment this part out if saving archived draft picks
        ## that have a player name only but not a player object
        ## so that players are not swapped to a different team.
        if self.player and self.team:
            if not self.player.team:
                self.player.team = self.team
                self.player.save()

            if self.player.team and self.player.team != self.team:
                self.player.team = self.team
                self.player.save()

        self.set_original_team()
        self.set_overall_pick_number()
        self.slugify()
        self.set_player_name()

        super().save(*args, **kwargs)


class Trade(BaseModel):
    """
    On the frontend, there will just be two slots for teams
    and then slots for players and picks that can be selected from.
    On save, the view will create the Trade object and then two
    related TradeReceipt objects containing the players and picks.
    """

    date = models.DateField()
    season = models.IntegerField(blank=True, null=True)
    trade_summary = models.TextField(blank=True, null=True)
    trade_cache = models.JSONField(blank=True, null=True)
    teams = models.ManyToManyField(Team, blank=True)

    def __unicode__(self):
        return self.summary()

    def set_season(self):
        self.season = utils.get_ulmg_season(self.date)

    def set_teams(self):
        if self.reciepts():
            for r in self.reciepts():
                self.teams.add(r.team)

    def set_trade_summary(self):
        if self.reciepts():
            cache = {}

            t1 = self.reciepts()[0]
            t2 = self.reciepts()[1]

            cache[t1.team.abbreviation.lower()] = t1
            cache[t2.team.abbreviation.lower()] = t2

            self.trade_cache = self.summary_dict()

    def save(self, *args, **kwargs):
        self.set_season()
        super().save(*args, **kwargs)

    def reciepts(self):
        return TradeReceipt.objects.filter(trade=self)

    def summary_html(self):
        t1 = self.reciepts()[0]
        t2 = self.reciepts()[1]

        return "<td>%s</td><td style='text-align: left;'>%s</td><td>%s</td><td style='text-align: left;'>%s</td><td>%s</td>" % (
            self.date,
            "<a href='/teams/%s/'>%s</a>"
            % (t1.team.abbreviation.lower(), t1.team.abbreviation),
            ", ".join(
                [
                    "%s <a href='/players/%s/'>%s</a>" % (p.position, p.id, p.name)
                    for p in t2.players.all()
                ]
                + [f"{p.year} {p.season } {p.slug}" for p in t2.picks.all()]
            ),
            "<a href='/teams/%s/'>%s</a>"
            % (t2.team.abbreviation.lower(), t2.team.abbreviation),
            ", ".join(
                [
                    "%s <a href='/players/%s/'>%s</a>" % (p.position, p.id, p.name)
                    for p in t1.players.all()
                ]
                + [f"{p.year} {p.season } {p.slug}" for p in t1.picks.all()]
            ),
        )

    def summary_dict(self):
        t1 = self.reciepts()[0]
        t2 = self.reciepts()[1]

        def format_pick_for_cache(pick):
            """Format pick with full details for cache"""
            pick_data = {
                'id': pick.id,
                'team_abbr': pick.original_team.abbreviation if pick.original_team else '',
                'year': pick.year,
                'season': pick.season,
                'draft_type': pick.draft_type,
                'round': pick.draft_round,
                'slug': pick.slug or '',
                'player': None
            }
            
            if pick.player:
                pick_data['player'] = {
                    'id': pick.player.id,
                    'name': pick.player.name,
                    'position': pick.player.position
                }
            
            return pick_data

        return {
            "date": f"{self.date.year}-{self.date.month}-{self.date.day}",
            "t1_abbr": t1.team.abbreviation,
            "t1_players": [
                {"pos": p.position, "name": p.name, "id": p.id}
                for p in t2.players.all()
            ],
            "t1_picks": [format_pick_for_cache(p) for p in t2.picks.all()],
            "t2_abbr": t2.team.abbreviation,
            "t2_players": [
                {"pos": p.position, "name": p.name, "id": p.id}
                for p in t1.players.all()
            ],
            "t2_picks": [format_pick_for_cache(p) for p in t1.picks.all()],
        }

    def summary(self):
        t1 = self.reciepts()[0]
        t2 = self.reciepts()[1]

        return "%s: %s sends %s to %s for %s" % (
            self.date,
            t1.team.abbreviation,
            ", ".join(
                ["%s %s" % (p.position, p.name) for p in t2.players.all()]
                + [f"{p.slug}" for p in t2.picks.all()]
            ),
            t2.team.abbreviation,
            ", ".join(
                ["%s %s" % (p.position, p.name) for p in t1.players.all()]
                + [f"{p.year} {p.season } {p.slug}" for p in t1.picks.all()]
            ),
        )


class TradeReceipt(BaseModel):
    trade = models.ForeignKey(Trade, on_delete=models.SET_NULL, null=True)
    team = models.ForeignKey(Team, on_delete=models.SET_NULL, null=True)
    players = models.ManyToManyField(Player, related_name="players", blank=True)
    picks = models.ManyToManyField(DraftPick, related_name="picks", blank=True)

    def __unicode__(self):
        if self.trade:
            return "Trade %s: %s" % (self.trade.id, self.team)
        return self.team.abbreviation

    def summary(self):
        return ", ".join(
            ["%s %s" % (p.position, p.name) for p in self.players.all()]
            + [f"{p.slug}" for p in self.picks.all()]
        )

    def summary_html(self):
        return ", ".join(
            [
                "<a class='has-text-weight-semibold' href='/players/%s/'>%s %s</a>"
                % (p.id, p.position, p.name)
                for p in self.players.all()
            ]
            + [f"{p.slug}" for p in self.picks.all()]
        )

    @staticmethod
    def set_team(sender, instance, action, reverse, model, pk_set, **kwargs):
        team = instance.team
        trade = instance.trade
        trade.teams.add(team)
        trade.save()

    @staticmethod
    def trade_pick(sender, instance, action, reverse, model, pk_set, **kwargs):

        # when loading fixtures, do not try to update the team reference for a pick
        if not os.environ.get("ULMG_FIXTURES", None):
            if action == "post_add":
                team = instance.team
                for p in pk_set:
                    obj = DraftPick.objects.get(id=p)
                    obj.team = instance.team
                    obj.save()

    @staticmethod
    def trade_player(sender, instance, action, reverse, model, pk_set, **kwargs):

        # when loading fixtures, do not try to update the team reference for a player
        if not os.environ.get("ULMG_FIXTURES", None):
            if action == "post_add":
                team = instance.team
                for p in pk_set:
                    obj = Player.objects.get(id=p)
                    obj.is_ulmg_reserve = False
                    obj.is_ulmg_1h_c = False
                    obj.is_ulmg_1h_p = False
                    obj.is_ulmg_1h_pos = False
                    obj.is_ulmg_2h_c = False
                    obj.is_ulmg_2h_p = False
                    obj.is_ulmg_2h_pos = False
                    obj.is_ulmg_35man_roster = False
                    obj.is_ulmg_mlb_roster = False
                    obj.is_ulmg_aaa_roster = False
                    obj.is_ulmg_protected = False
                    obj.is_owned = True
                    obj.team = instance.team
                    obj.save()


m2m_changed.connect(
    receiver=TradeReceipt.trade_player, sender=TradeReceipt.players.through
)
m2m_changed.connect(receiver=TradeReceipt.trade_pick, sender=TradeReceipt.picks.through)


class TradeSummary(BaseModel):
    season = models.CharField(max_length=255, blank=True, null=True)
    summary = models.TextField(blank=True, null=True)
    PLAYERS = "players only"
    PICKS = "players and picks"
    TRADE_TYPE_CHOICES = (
        (PLAYERS, "players only"),
        (PICKS, "players and picks"),
    )
    trade_type = models.CharField(max_length=255, choices=TRADE_TYPE_CHOICES)

    def __unicode__(self):
        return "%s: %s (%s)" % (self.season, self.trade_type, self.pk)

    class Meta:
        ordering = ["-season", "trade_type"]


class Transaction(BaseModel):
    TRANSACTION_TYPE_CHOICES = (
        ("drafted", "drafted"),
        ("dropped", "dropped"),
        ("traded", "traded"),
    )
    transaction_type = models.CharField(
        max_length=255, choices=TRANSACTION_TYPE_CHOICES
    )
    player = models.ForeignKey(Player, on_delete=models.SET_NULL, null=True, blank=True)
    player_name = models.CharField(max_length=255, blank=True, null=True)
    season = models.IntegerField()
    date = models.DateField(auto_now=True)
    origination_team = models.ForeignKey(
        Team,
        on_delete=models.SET_NULL,
        null=True,
        related_name="origination_team",
        blank=True,
    )
    destination_team = models.ForeignKey(
        Team,
        on_delete=models.SET_NULL,
        null=True,
        related_name="destination_team",
        blank=True,
    )

    def set_player_name(self):
        if self.player:
            self.player_name = self.player.name

    def set_season(self):
        self.season = utils.get_ulmg_season(self.date)

    def save(self, *args, **kwargs):
        self.set_season()
        self.set_player_name()

        super().save(*args, **kwargs)


class ProspectRating(BaseModel):
    year = models.CharField(max_length=4)
    player = models.ForeignKey(Player, on_delete=models.SET_NULL, null=True)
    player_name = models.CharField(max_length=255, null=True, blank=True)

    skew = models.DecimalField(max_digits=4, decimal_places=1, blank=True, null=True)
    med = models.DecimalField(max_digits=4, decimal_places=1, blank=True, null=True)
    avg = models.DecimalField(max_digits=4, decimal_places=1, blank=True, null=True)

    law = models.IntegerField(blank=True, null=True)
    ba = models.IntegerField(blank=True, null=True)
    bp = models.IntegerField(blank=True, null=True)
    mlb = models.IntegerField(blank=True, null=True)
    fg = models.IntegerField(blank=True, null=True)
    p365 = models.IntegerField(blank=True, null=True)
    plive = models.IntegerField(blank=True, null=True)
    p1500 = models.IntegerField(blank=True, null=True)
    ftrax = models.IntegerField(blank=True, null=True)
    cbs = models.IntegerField(blank=True, null=True)
    espn = models.IntegerField(blank=True, null=True)

    rank_type = models.CharField(max_length=255, null=True, blank=True)

    def __unicode__(self):
        return f"{self.year}: Prospect ratings for {self.player}"


class Wishlist(BaseModel):
    owner = models.ForeignKey(Owner, on_delete=models.CASCADE)

    def __unicode__(self):
        return f"{self.owner.name}"


class WishlistPlayer(BaseModel):
    """
    Denormalized player record for wishlists
    """
    COL_LVL = "COL"
    HS_LVL = "HS"
    MLB_LVL = "MLB"
    MINOR_LVL = "MINORS"
    NPB_LVL = "NPB"
    KBO_LVL = "KBO"
    INTAM_LVL = "INT-AM"
    PLAYER_LEVEL_CHOICES = (
        (COL_LVL, "col"),
        (HS_LVL, "hs"),
        (MLB_LVL, "mlb"),
        (MINOR_LVL, "minors"),
        (NPB_LVL, "npb"),
        (KBO_LVL, "kbo"),
        (INTAM_LVL, "int-am"),
    )

    PRO_TYPE = "PRO"
    AM_TYPE = "AM"
    INT_TYPE = "INT"
    PLAYER_TYPE_CHOICES = (
        (PRO_TYPE, "pro"),
        (AM_TYPE, "am"),
        (INT_TYPE, "int"),
    )

    player = models.ForeignKey(Player, on_delete=models.CASCADE)
    wishlist = models.ForeignKey(Wishlist, on_delete=models.CASCADE)
    rank = models.IntegerField(blank=True, null=True)
    tier = models.IntegerField(blank=True, null=True)
    future_value = models.IntegerField(blank=True, null=True)
    note = models.TextField(blank=True, null=True)
    tags = ArrayField(models.CharField(max_length=255), blank=True, null=True)
    player_type = models.CharField(max_length=255, choices=PLAYER_TYPE_CHOICES, blank=True, null=True)
    player_school = models.CharField(max_length=255, blank=True, null=True)
    player_level = models.CharField(max_length=255, choices=PLAYER_LEVEL_CHOICES, blank=True, null=True)
    player_year = models.IntegerField(blank=True, null=True)
    player_fv = models.IntegerField(blank=True, null=True)

    # stats = models.JSONField(null=True, blank=True)  # Removed - use PlayerStatSeason

    def __unicode__(self):
        return f"{self.player} [{self.rank}][{self.tier}]"

    def pit_stats(self):
        payload = []
        
        # Get pitching stats from PlayerStatSeason for this player
        stat_seasons = PlayerStatSeason.objects.filter(
            player=self.player,
            pitch_stats__isnull=False,
            is_career=False,
        ).exclude(classification__in=PlayerStatSeason.NOT_REAL).order_by('-season', 'classification')
        
        for stat_season in stat_seasons:
            if stat_season.pitch_stats and stat_season.pitch_stats.get('g', 0) >= 1:
                payload.append(stat_season.pitch_stats)
        
        return payload

    def hit_stats(self):
        payload = []
        
        # Get hitting stats from PlayerStatSeason for this player
        stat_seasons = PlayerStatSeason.objects.filter(
            player=self.player,
            hit_stats__isnull=False,
            is_career=False,
        ).exclude(classification__in=PlayerStatSeason.NOT_REAL).order_by('-season', 'classification')
        
        for stat_season in stat_seasons:
            if stat_season.hit_stats and stat_season.hit_stats.get('pa', 0) >= 1:
                payload.append(stat_season.hit_stats)
        
        return payload

    def latest_hit_stats(self):
        hit_stats = self.hit_stats()
        if len(hit_stats) > 0:
            return hit_stats[0]
        return None

    def latest_pit_stats(self):
        pit_stats = self.pit_stats()
        if len(pit_stats) > 0:
            return pit_stats[0]
        return None

    @property
    def owner_name(self):
        return self.wishlist.owner.name

    def save(self, *args, **kwargs):
        # Note: stats field will be populated from PlayerStatSeason when needed
        super().save(*args, **kwargs)
    
    class Meta:
        indexes = [
            # Wishlist-based queries (heavily used in draft prep views)
            models.Index(fields=['wishlist']),
            models.Index(fields=['wishlist', 'rank']),
            # Player ownership filtering (used in draft prep)
            models.Index(fields=['wishlist', 'player']),
            # Level filtering for draft prep
            models.Index(fields=['wishlist', 'player', 'rank']),
            # Player lookup optimization
            models.Index(fields=['player']),
            # Rank ordering optimization
            models.Index(fields=['rank']),
        ]


class Event(BaseModel):
    title = models.CharField(max_length=255)
    description = models.TextField(null=True, blank=True)

    def __unicode__(self):
        return self.title


class Occurrence(BaseModel):
    event = models.ForeignKey(Event, on_delete=models.CASCADE)
    title = models.CharField(max_length=255, blank=True, null=True)
    season = models.IntegerField()
    date = models.DateField()
    time = models.TimeField(blank=True, null=True)
    chat_link = models.CharField(max_length=255, null=True, blank=True)
    description = models.TextField(null=True, blank=True)

    def __unicode__(self):
        return f"{self.date} — {self.event.title}"

    def set_season(self):
        self.season = utils.get_ulmg_season(self.date)

    def save(self, *args, **kwargs):
        self.set_season()

        super().save(*args, **kwargs)


class DuplicatePlayerCandidate(BaseModel):
    """
    Tracks pairs of players that may be duplicates for admin review.
    Used for hand-added stubs vs FG/MLB entries, or name matches needing disambiguation.
    """
    PENDING = "pending"
    MERGED_DELETED_STUB = "merged_deleted_stub"
    NOT_DUPLICATE = "not_duplicate"

    STATUS_CHOICES = (
        (PENDING, "Pending review"),
        (MERGED_DELETED_STUB, "Merged (stub deleted)"),
        (NOT_DUPLICATE, "Not duplicate (disambiguated)"),
    )

    player1 = models.ForeignKey(
        Player, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="duplicate_candidates_as_player1"
    )
    player2 = models.ForeignKey(
        Player, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="duplicate_candidates_as_player2"
    )
    status = models.CharField(
        max_length=32, choices=STATUS_CHOICES, default=PENDING
    )
    match_reason = models.CharField(max_length=255, blank=True, null=True)
    resolved_at = models.DateTimeField(blank=True, null=True)
    resolved_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="resolved_duplicates"
    )

    class Meta:
        unique_together = [["player1", "player2"]]
        ordering = ["-created"]

    def __unicode__(self):
        return f"{self.player1.name} / {self.player2.name} ({self.status})"


class OwnerAPIToken(BaseModel):
    """
    Long-lived API token for MCP / agent access, scoped to one Owner.
    The secret is stored so that owner can read it on their API keys page.
    Authentication uses the SHA-256 hash. Other owners cannot see the secret.
    """

    SCOPE_READ = "read"
    SCOPE_READ_WRITE = "read_write"
    SCOPE_CHOICES = (
        (SCOPE_READ, "Read"),
        (SCOPE_READ_WRITE, "Read and write"),
    )

    owner = models.ForeignKey(
        Owner, on_delete=models.CASCADE, related_name="api_tokens"
    )
    label = models.CharField(max_length=255, blank=True, default="")
    scope = models.CharField(
        max_length=16, choices=SCOPE_CHOICES, default=SCOPE_READ
    )
    token_prefix = models.CharField(max_length=16, db_index=True)
    token_hash = models.CharField(max_length=64, unique=True)
    token_secret = models.CharField(max_length=128, blank=True, default="")
    last_used_at = models.DateTimeField(blank=True, null=True)
    revoked_at = models.DateTimeField(blank=True, null=True)

    def __unicode__(self):
        return f"{self.owner} [{self.label or self.token_prefix}]"

    @staticmethod
    def _hash(raw_token):
        return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()

    @classmethod
    def create_token(cls, owner, label="", scope=None):
        if scope is None:
            scope = cls.SCOPE_READ
        valid_scopes = {choice for choice, _label in cls.SCOPE_CHOICES}
        if scope not in valid_scopes:
            raise ValueError(f"Unknown API token scope: {scope}")
        raw = f"ulmg_{secrets.token_urlsafe(32)}"
        token = cls.objects.create(
            owner=owner,
            label=(label or "")[:255],
            scope=scope,
            token_prefix=raw[:12],
            token_hash=cls._hash(raw),
            token_secret=raw,
        )
        return raw, token

    @property
    def allows_write(self):
        return (
            self.scope == self.SCOPE_READ_WRITE
            and self.active
            and self.revoked_at is None
        )

    @classmethod
    def authenticate(cls, raw_token):
        if not raw_token or not isinstance(raw_token, str):
            return None
        if not raw_token.startswith("ulmg_"):
            return None
        token_hash = cls._hash(raw_token)
        try:
            token = cls.objects.select_related("owner", "owner__user").get(
                token_hash=token_hash,
                revoked_at__isnull=True,
                active=True,
            )
        except cls.DoesNotExist:
            return None
        token.last_used_at = timezone.now()
        token.save(update_fields=["last_used_at", "last_modified"])
        return token

    def revoke(self):
        self.revoked_at = timezone.now()
        self.active = False
        self.save(update_fields=["revoked_at", "active", "last_modified"])


class ScheduleSlot(BaseModel):
    """
    One slot of a season's schedule. Every team plays one series of the
    slot's length, so a slot's days are every team's game numbers.
    """

    OTHER_CONFERENCE = "other_conference"
    OTHER_DIVISION = "other_division"
    DIVISION = "division"
    EXHIBITION = "exhibition"
    SLOT_TYPE_CHOICES = (
        (OTHER_CONFERENCE, "Other conference"),
        (OTHER_DIVISION, "Other division"),
        (DIVISION, "Division"),
        (EXHIBITION, "Exhibition"),
    )

    season = models.IntegerField()
    half = models.IntegerField()
    number = models.IntegerField()
    slot_type = models.CharField(max_length=32, choices=SLOT_TYPE_CHOICES)
    length = models.IntegerField()
    first_day = models.IntegerField()

    class Meta:
        ordering = ["season", "number"]
        constraints = [
            models.UniqueConstraint(
                fields=["season", "number"], name="unique_schedule_slot_number"
            ),
        ]

    def __unicode__(self):
        return f"{self.season} slot {self.number}"

    @property
    def last_day(self):
        return self.first_day + self.length - 1


class ScheduleSeries(BaseModel):
    """
    One series in a schedule slot: the road team visits the home team.
    """

    slot = models.ForeignKey(
        ScheduleSlot, on_delete=models.CASCADE, related_name="series"
    )
    home_team = models.ForeignKey(
        Team, on_delete=models.CASCADE, related_name="home_series"
    )
    road_team = models.ForeignKey(
        Team, on_delete=models.CASCADE, related_name="road_series"
    )

    class Meta:
        ordering = ["slot__season", "slot__number", "home_team__abbreviation"]
        constraints = [
            models.UniqueConstraint(
                fields=["slot", "home_team"], name="unique_schedule_series_home"
            ),
            models.UniqueConstraint(
                fields=["slot", "road_team"], name="unique_schedule_series_road"
            ),
        ]

    def __unicode__(self):
        return f"{self.slot}: {self.road_team.abbreviation} at {self.home_team.abbreviation}"


class ScheduleGame(BaseModel):
    """
    One game of a series. Its day is both teams' game number, 1 through 162.
    A game is played once it has a score. An exhibition is not a season
    game: standings, stats, usage and the schedule skip it.
    """

    series = models.ForeignKey(
        ScheduleSeries, on_delete=models.CASCADE, related_name="games"
    )
    day = models.IntegerField()
    home_score = models.IntegerField(null=True, blank=True)
    road_score = models.IntegerField(null=True, blank=True)
    # Set by ulmg.plans.open_game: both teams' starters, lineups, bench and
    # bullpen as their half plans had them when the game opened.
    opened_at = models.DateTimeField(null=True, blank=True)
    opening_sheet = models.JSONField(null=True, blank=True)
    exhibition = models.BooleanField(default=False)

    class Meta:
        ordering = ["day", "series__home_team__abbreviation"]
        constraints = [
            models.UniqueConstraint(
                fields=["series", "day"], name="unique_schedule_game_day"
            ),
        ]

    def __unicode__(self):
        return f"Day {self.day}: {self.series.road_team.abbreviation} at {self.series.home_team.abbreviation}"

    @property
    def is_played(self):
        return self.home_score is not None and self.road_score is not None

    @property
    def game_number(self):
        """This game's number inside its series, 1 through the slot's length."""
        return self.day - self.series.slot.first_day + 1


class UsageCounter(BaseModel):
    """
    One player's usage for one ULMG season, with the caps from his card
    season's 1-mlb stats. Outs are innings in thirds. A null cap is unlimited.
    The ledger in ulmg.usage locks this row for every update.
    """

    player = models.ForeignKey(Player, on_delete=models.CASCADE, related_name="usage_counters")
    season = models.IntegerField()

    starts = models.IntegerField(default=0)
    outs = models.IntegerField(default=0)
    at_bats = models.IntegerField(default=0)
    plate_appearances = models.IntegerField(default=0)

    starts_cap = models.IntegerField(default=0)
    innings_cap_outs = models.IntegerField(null=True, blank=True)
    # A swingman's cap while the half plan confines him to relief.
    confined_innings_cap_outs = models.IntegerField(null=True, blank=True)
    plate_appearances_cap = models.IntegerField(null=True, blank=True)
    start_limit_outs = models.IntegerField(default=0)
    relief_limit_outs = models.IntegerField(default=0)

    # Set by the half plan (#162) through ulmg.usage.set_swingman_designation.
    confined_to_relief = models.BooleanField(default=False)

    class Meta:
        ordering = ["season", "player__name"]
        constraints = [
            models.UniqueConstraint(
                fields=["player", "season"], name="unique_usage_counter_player_season"
            ),
        ]

    def __unicode__(self):
        return f"{self.player} usage {self.season}"


class UsageAppearance(BaseModel):
    """
    One player's usage in one scheduled game, as the game log is written.
    Rest and per-game limits read these rows.
    """

    player = models.ForeignKey(Player, on_delete=models.CASCADE, related_name="usage_appearances")
    game = models.ForeignKey(ScheduleGame, on_delete=models.CASCADE, related_name="usage_appearances")
    started = models.BooleanField(default=False)
    outs = models.IntegerField(default=0)
    pitches = models.IntegerField(default=0)
    batters_faced = models.IntegerField(default=0)
    # Outs past a cap or per-game limit from the one play that started with an out left.
    allowance_outs = models.IntegerField(default=0)
    at_bats = models.IntegerField(default=0)
    plate_appearances = models.IntegerField(default=0)

    class Meta:
        ordering = ["game__day", "player__name"]
        constraints = [
            models.UniqueConstraint(
                fields=["player", "game"], name="unique_usage_appearance_player_game"
            ),
        ]

    def __unicode__(self):
        return f"{self.player} in {self.game}"


class UsageOverride(BaseModel):
    """
    The commissioner's approval for one player, in one game, past one cap or
    per-game limit. An owner's request has no approver until it is granted.
    """

    STARTS = "starts"
    SEASON_INNINGS = "season_innings"
    GAME_INNINGS = "game_innings"
    PLATE_APPEARANCES = "plate_appearances"
    REST = "rest"
    CAP_CHOICES = (
        (STARTS, "Season starts"),
        (SEASON_INNINGS, "Season innings"),
        (GAME_INNINGS, "Innings in this outing"),
        (PLATE_APPEARANCES, "Season plate appearances"),
        (REST, "Series rest"),
    )

    player = models.ForeignKey(Player, on_delete=models.CASCADE, related_name="usage_overrides")
    game = models.ForeignKey(ScheduleGame, on_delete=models.CASCADE, related_name="usage_overrides")
    cap = models.CharField(max_length=32, choices=CAP_CHOICES)
    request_reason = models.TextField(blank=True)
    reason = models.TextField(blank=True)
    requested_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="usage_override_requests"
    )
    approved_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="usage_override_approvals"
    )
    approved_at = models.DateTimeField(null=True, blank=True)

    # Usage recorded only because of this override.
    starts_used = models.IntegerField(default=0)
    outs_used = models.IntegerField(default=0)
    plate_appearances_used = models.IntegerField(default=0)

    class Meta:
        ordering = ["-created"]
        constraints = [
            models.UniqueConstraint(
                fields=["player", "game", "cap"], name="unique_usage_override_player_game_cap"
            ),
        ]

    def __unicode__(self):
        return f"{self.player} past {self.get_cap_display()} in {self.game}"

    @property
    def is_approved(self):
        return self.approved_by_id is not None


class UsagePause(BaseModel):
    """
    A game paused because one side has no legal pitcher. It stays open for
    the commissioner until a roster move or an override gives the side one.
    """

    game = models.ForeignKey(ScheduleGame, on_delete=models.CASCADE, related_name="usage_pauses")
    team = models.ForeignKey(Team, on_delete=models.CASCADE, related_name="usage_pauses")
    reason = models.TextField(blank=True)
    resolved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created"]

    def __unicode__(self):
        return f"{self.team.abbreviation} paused in {self.game}"

    @property
    def is_open(self):
        return self.resolved_at is None


class HalfPlan(BaseModel):
    """
    One team's plan for one half of a season: the rotation, the two lineup
    cards, the bench order, the pinch-hitter lists, the defensive
    replacements and the bullpen roles. Ordered lists hold Player ids.
    pinch_vs_rhp and pinch_vs_lhp are the computer's pinch hitters, in
    order, against a right-handed starter (or an unknown hand) and a
    left-handed starter. defensive_replacements is who it uses, in order,
    for a defensive replacement. An empty list means the bench order. A
    lineup card is a list of {"player": id, "position": code} in batting
    order. ulmg.plans validates and saves it. starter_hooks maps
    a rotation pitcher's id, as a string, to that starter's own quick,
    normal or slow hook, or to an advanced hook: within, runs and fatigue.
    Advanced is off until a pitcher has one. reliever_hooks is the same map
    for the bullpen. A pitcher with no hook of his own uses a normal hook.
    starter_hook defaults to normal.
    The bullpen is a closer,
    single-inning relief (sirp) and multi-inning relief (mirp), and
    bullpen_logic is which usage the computer follows (ulmg.computer_manager).
    starter_mirp is one starter who has not pitched in relief in the last
    three seasons. He may relieve in that half, and he can still start.
    The same player is not the MIRP in both halves.
    Advanced usage stores its own rules in bullpen_rules: when the closer
    comes in, which group pitches the high-leverage innings he doesn't, and
    how close the game has to be. A shortcut leaves bullpen_rules empty.
    pinch_rate, defense_rate, steal_rate and extra_base_rate are how often
    the computer pinch-hits, makes a defensive replacement, attempts a steal
    and takes an extra base. Average is the league rate. The other notches
    are more or less often than that.
    hold_runner is how the club plays a runner on first while second is
    open: held, held tight, played behind, or auto, the computer's read of
    how often that runner goes. A manager in the seat can change it for the
    runner in front of him.
    """

    QUICK_HOOK = "quick"
    NORMAL_HOOK = "normal"
    SLOW_HOOK = "slow"
    STARTER_HOOK_CHOICES = ((QUICK_HOOK, "Quick"), (NORMAL_HOOK, "Normal"), (SLOW_HOOK, "Slow"))

    TRADITIONAL_PEN = "traditional"
    LEVERAGE_PEN = "leverage"
    FIREMAN_PEN = "fireman"
    PROTECT_PEN = "protect"
    SAVE_PEN = "save"
    ADVANCED_PEN = "advanced"
    # Earlier choices. A game opened before these names still stores one of them.
    QUICK_PEN = "quick"
    NORMAL_PEN = "normal"
    SLOW_PEN = "slow"
    BULLPEN_LOGIC_CHOICES = (
        (TRADITIONAL_PEN, "Traditional closer"),
        (LEVERAGE_PEN, "Highest leverage"),
        (FIREMAN_PEN, "Fireman"),
        (PROTECT_PEN, "Protect the lead"),
        (SAVE_PEN, "Save the pen"),
        (ADVANCED_PEN, "Advanced"),
    )

    # How often, against the league rate. Three notches each side of average.
    MUCH_LESS = "much_less"
    LESS = "less"
    BIT_LESS = "bit_less"
    AVERAGE = "average"
    BIT_MORE = "bit_more"
    MORE = "more"
    MUCH_MORE = "much_more"
    TENDENCY_CHOICES = (
        (MUCH_LESS, "Much less"),
        (LESS, "Less"),
        (BIT_LESS, "A bit less"),
        (AVERAGE, "Average"),
        (BIT_MORE, "A bit more"),
        (MORE, "More"),
        (MUCH_MORE, "Much more"),
    )

    # How the club plays a runner on first. The engine's names, and auto for the computer's read.
    HOLD_AUTO = "auto"
    HOLD = "hold"
    HOLD_TIGHT = "tight"
    PLAY_BEHIND = "behind"
    HOLD_RUNNER_CHOICES = (
        (HOLD_AUTO, "By the runner"),
        (HOLD, "Hold"),
        (HOLD_TIGHT, "Hold tight"),
        (PLAY_BEHIND, "Play behind"),
    )

    team = models.ForeignKey(Team, on_delete=models.CASCADE, related_name="half_plans")
    season = models.IntegerField()
    half = models.IntegerField()

    rotation = ArrayField(models.IntegerField(), default=list, blank=True)
    closer = models.ForeignKey(
        Player, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    # Backup closers, in order. The computer goes to them when the closer has no innings or rest left.
    closer_backups = ArrayField(models.IntegerField(), default=list, blank=True)
    sirp = ArrayField(models.IntegerField(), default=list, blank=True)
    mirp = ArrayField(models.IntegerField(), default=list, blank=True)
    starter_mirp = models.ForeignKey(
        Player,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="Starter MIRP",
        help_text=(
            "One starter who has not pitched in relief in the last three seasons. "
            "He may relieve this half. A player can be the MIRP for one half only."
        ),
    )
    bench = ArrayField(models.IntegerField(), default=list, blank=True)
    pinch_vs_rhp = ArrayField(models.IntegerField(), default=list, blank=True)
    pinch_vs_lhp = ArrayField(models.IntegerField(), default=list, blank=True)
    defensive_replacements = ArrayField(models.IntegerField(), default=list, blank=True)
    lineup_vs_lhp = models.JSONField(default=list, blank=True)
    lineup_vs_rhp = models.JSONField(default=list, blank=True)
    # Remaining road games use these when they are filed. Empty means the half cards.
    # Home games always play lineup_vs_lhp and lineup_vs_rhp.
    away_lineup_vs_lhp = models.JSONField(default=list, blank=True)
    away_lineup_vs_rhp = models.JSONField(default=list, blank=True)
    # Fill-ins under the lineup cards' capped starters: {"vs_lhp" or "vs_rhp": {position: [Player ids]}}.
    # They share the spot's plate appearances with its starter. ulmg.lineup_depth reads them.
    lineup_fills = models.JSONField(default=dict, blank=True)
    starter_hook = models.CharField(max_length=6, choices=STARTER_HOOK_CHOICES, default=NORMAL_HOOK)
    starter_hooks = models.JSONField(default=dict, blank=True)
    reliever_hooks = models.JSONField(default=dict, blank=True)
    bullpen_logic = models.CharField(
        max_length=12, choices=BULLPEN_LOGIC_CHOICES, default=TRADITIONAL_PEN
    )
    bullpen_rules = models.JSONField(default=dict, blank=True)
    pinch_rate = models.CharField(max_length=12, choices=TENDENCY_CHOICES, default=AVERAGE)
    defense_rate = models.CharField(max_length=12, choices=TENDENCY_CHOICES, default=AVERAGE)
    steal_rate = models.CharField(max_length=12, choices=TENDENCY_CHOICES, default=AVERAGE)
    extra_base_rate = models.CharField(max_length=12, choices=TENDENCY_CHOICES, default=AVERAGE)
    hold_runner = models.CharField(max_length=6, choices=HOLD_RUNNER_CHOICES, default=HOLD_AUTO)

    class Meta:
        ordering = ["season", "half", "team__abbreviation"]
        constraints = [
            models.UniqueConstraint(
                fields=["team", "season", "half"], name="unique_half_plan_team_season_half"
            ),
        ]

    def __unicode__(self):
        return f"{self.team.abbreviation} {self.season} half {self.half} plan"


class HalfPlanDay(BaseModel):
    """
    One day of a half plan. auto_starter is what rotation auto-fill chose.
    manual_starter and manual_lineup are the manager's overrides, kept apart
    so that a re-fill never touches them. A null override follows auto-fill.
    blank_starter means the manager cleared the starter, and a re-fill leaves
    the day empty until the rotation is pushed again.
    """

    plan = models.ForeignKey(HalfPlan, on_delete=models.CASCADE, related_name="days")
    day = models.IntegerField()
    auto_starter = models.ForeignKey(
        Player, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    manual_starter = models.ForeignKey(
        Player, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    manual_lineup = models.JSONField(null=True, blank=True)
    blank_starter = models.BooleanField(default=False)

    class Meta:
        ordering = ["plan", "day"]
        constraints = [
            models.UniqueConstraint(fields=["plan", "day"], name="unique_half_plan_day"),
        ]

    def __unicode__(self):
        return f"{self.plan} day {self.day}"

    @property
    def starter(self):
        return self.manual_starter or self.auto_starter


class RosterMove(BaseModel):
    """
    One non-injury roster move: a call-up and a send-down made together, so
    the 30-man count holds. It changes the team's roster for its own road
    games only. stay_games is how many road games the call-up's stay held
    when the move was made, and stay_last_day is the day of its last one;
    the stay ends when that game is final, and ends with the half at the
    latest. game is the team's road game in progress when the move was made.
    ulmg.roster_moves makes and checks moves.
    """

    season = models.IntegerField()
    half = models.IntegerField()
    team = models.ForeignKey(Team, on_delete=models.CASCADE, related_name="roster_moves")
    player_up = models.ForeignKey(Player, on_delete=models.CASCADE, related_name="moves_up")
    player_down = models.ForeignKey(Player, on_delete=models.CASCADE, related_name="moves_down")
    made_at = models.DateTimeField(default=timezone.now)
    made_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    stay_games = models.IntegerField()
    stay_last_day = models.IntegerField(null=True, blank=True)
    game = models.ForeignKey(
        ScheduleGame, on_delete=models.SET_NULL, null=True, blank=True, related_name="roster_moves"
    )

    class Meta:
        ordering = ["season", "half", "team__abbreviation", "made_at", "id"]
        indexes = [models.Index(fields=["team", "season", "half"])]

    def __unicode__(self):
        return f"{self.team.abbreviation} {self.season} half {self.half}: up {self.player_up}, down {self.player_down}"


class HalfRosterSnapshot(BaseModel):
    """
    Every rostered player's roster flags at the start of one season half:
    who was on each team's 30-man and AAA. It is taken by ulmg.roster_moves
    when the half's first game opens or its first move is made, and retaken
    until then. A sim reset puts the flags back to the season's earliest one.
    """

    season = models.IntegerField()
    half = models.IntegerField()
    taken_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["season", "half"]
        constraints = [
            models.UniqueConstraint(fields=["season", "half"], name="unique_half_roster_snapshot"),
        ]

    def __unicode__(self):
        return f"{self.season} half {self.half} roster snapshot"


class HalfRosterSnapshotPlayer(BaseModel):
    """One player's team and roster flags in a half roster snapshot."""

    snapshot = models.ForeignKey(HalfRosterSnapshot, on_delete=models.CASCADE, related_name="players")
    player = models.ForeignKey(Player, on_delete=models.CASCADE, related_name="+")
    team = models.ForeignKey(Team, on_delete=models.CASCADE, related_name="+")
    is_ulmg_mlb_roster = models.BooleanField(default=False)
    is_ulmg_aaa_roster = models.BooleanField(default=False)

    class Meta:
        ordering = ["snapshot", "team__abbreviation", "player__name"]
        constraints = [
            models.UniqueConstraint(
                fields=["snapshot", "player"], name="unique_half_roster_snapshot_player"
            ),
        ]

    def __unicode__(self):
        return f"{self.player} in {self.snapshot}"


class GameLog(BaseModel):
    """
    The play log of one scheduled game. Its events are the record of the
    game; state is the engine's game state after event state_sequence, a
    cache of their fold that ulmg.sim_game rebuilds by replaying the events
    whenever it is missing or behind.
    """

    game = models.OneToOneField(ScheduleGame, on_delete=models.CASCADE, related_name="game_log")
    state = models.JSONField(null=True, blank=True)
    state_sequence = models.IntegerField(default=0)

    class Meta:
        ordering = ["game__day"]

    def __unicode__(self):
        return f"Log of {self.game}"


class GameEvent(BaseModel):
    """
    One event in a game log, appended and never rewritten. sequence rises by
    one per event within a log. A seat event names the user who holds a
    side, or no one, when the computer plays it. Engine events carry the
    seed and every input they were played with, so replaying the log gives
    the same game. computer marks a decision the computer manager made.
    """

    OPEN = "open"
    SEAT = "seat"
    DECISION = "decision"
    START = "start"
    LINEUP = "lineup"
    LINEUP_OK = "lineup_ok"
    CALL = "call"
    PLATE_APPEARANCE = "plate_appearance"
    PITCHING_CHANGE = "pitching_change"
    SUBSTITUTION = "substitution"
    POSITION_CHANGE = "position_change"
    ROSTER_MOVE = "roster_move"
    PAUSE = "pause"
    RESUME = "resume"
    FINAL = "final"
    KIND_CHOICES = (
        (OPEN, "Game opened"),
        (SEAT, "Seat change"),
        (DECISION, "Computer decision"),
        (START, "Lineups set"),
        (LINEUP, "Lineup change"),
        (LINEUP_OK, "Lineup accepted"),
        (CALL, "Call"),
        (PLATE_APPEARANCE, "Plate appearance"),
        (PITCHING_CHANGE, "Pitching change"),
        (SUBSTITUTION, "Substitution"),
        (POSITION_CHANGE, "Position change"),
        (ROSTER_MOVE, "Roster move"),
        (PAUSE, "Paused"),
        (RESUME, "Resumed"),
        (FINAL, "Final"),
    )

    AWAY = "away"
    HOME = "home"
    SIDE_CHOICES = ((AWAY, "Away"), (HOME, "Home"))

    log = models.ForeignKey(GameLog, on_delete=models.CASCADE, related_name="events")
    sequence = models.IntegerField()
    kind = models.CharField(max_length=32, choices=KIND_CHOICES)
    side = models.CharField(max_length=4, choices=SIDE_CHOICES, null=True, blank=True)
    user = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    computer = models.BooleanField(default=False)
    seed = models.BigIntegerField(null=True, blank=True)
    payload = models.JSONField(default=dict, blank=True)
    text = models.TextField(blank=True)

    class Meta:
        ordering = ["log", "sequence"]
        constraints = [
            models.UniqueConstraint(fields=["log", "sequence"], name="unique_game_event_sequence"),
        ]

    def __unicode__(self):
        return f"{self.log.game} #{self.sequence} {self.kind}"

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValueError("A game event is never rewritten; append a new one.")
        super().save(*args, **kwargs)


class TeamSeasonRecord(BaseModel):
    """
    One club's ULMG season record, built from its final game logs by
    ulmg.season_record and rebuilt from them whenever asked. It is the sim
    league's standings line; Team.ls_* stays the MLB rollup.
    """

    team = models.ForeignKey(Team, on_delete=models.CASCADE, related_name="season_records")
    season = models.IntegerField()
    wins = models.IntegerField(default=0)
    losses = models.IntegerField(default=0)
    runs_scored = models.IntegerField(default=0)
    runs_allowed = models.IntegerField(default=0)
    # Singles, walks and hit batsmen, and steal tries (steals plus caught stealings) at second and
    # at third: the club's own steal rates, which the engine measures against MLB's at each base.
    times_on_first = models.IntegerField(default=0)
    second_steal_tries = models.IntegerField(default=0)
    third_steal_tries = models.IntegerField(default=0)

    class Meta:
        ordering = ["season", "team__abbreviation"]
        constraints = [
            models.UniqueConstraint(fields=["team", "season"], name="unique_team_season_record"),
        ]

    def __unicode__(self):
        return f"{self.team.abbreviation} {self.season}: {self.wins}-{self.losses}"

    @property
    def games(self):
        return self.wins + self.losses

    @property
    def pct(self):
        """Winning percentage; .000 before a game is played."""
        return self.wins / self.games if self.games else 0.0

    @property
    def pct_display(self):
        return self.format_pct(self.wins, self.losses)

    @staticmethod
    def format_pct(wins, losses):
        """A winning percentage as standings print it: .833, 1.000, .000."""
        games = wins + losses
        text = f"{wins / games if games else 0.0:.3f}"
        return text[1:] if text.startswith("0") else text


class DepthChart(BaseModel):
    """
    One team's playing-time plan for a season. The lineup cards name who
    starts. This names how the plate appearances, the 162 starts and the
    bullpen innings are split. ulmg.depth checks and reads it.
    """

    team = models.ForeignKey(Team, on_delete=models.CASCADE, related_name="depth_charts")
    season = models.IntegerField()

    class Meta:
        ordering = ["season", "team__abbreviation"]
        constraints = [
            models.UniqueConstraint(fields=["team", "season"], name="unique_depth_chart_team_season"),
        ]

    def __unicode__(self):
        return f"{self.team.abbreviation} {self.season} depth chart"


class DepthAssignment(BaseModel):
    """
    One player's share of one depth-chart spot. The spot is a lineup
    position, SP for a start, or RP for a bullpen inning. unlimited means
    he fills whatever that spot is still short; his amount is not added
    into the spot's total.
    """

    chart = models.ForeignKey(DepthChart, on_delete=models.CASCADE, related_name="assignments")
    player = models.ForeignKey(Player, on_delete=models.CASCADE, related_name="depth_assignments")
    bucket = models.CharField(max_length=8)
    amount = models.IntegerField(default=0)
    unlimited = models.BooleanField(default=False)

    class Meta:
        ordering = ["player__last_name", "player__first_name", "bucket"]
        constraints = [
            models.UniqueConstraint(
                fields=["chart", "player", "bucket"],
                name="unique_depth_assignment_chart_player_bucket",
            ),
        ]

    def __unicode__(self):
        return f"{self.player} {self.bucket} on {self.chart}"


RUN_RUNNING = "running"
RUN_SUCCESS = "success"
RUN_FAILED = "failed"
RUN_STATUS_CHOICES = [
    (RUN_RUNNING, "Running"),
    (RUN_SUCCESS, "Succeeded"),
    (RUN_FAILED, "Failed"),
]


class ScheduledJob(BaseModel):
    """
    A management command the commissioner runs from the admin.
    Recurring jobs follow a cron rule. A one-off runs at `run_at` and then turns off.
    """

    RECURRING = "recurring"
    ONCE = "once"
    MODE_CHOICES = [
        (RECURRING, "Recurring"),
        (ONCE, "One-off"),
    ]

    name = models.CharField(max_length=200)
    command = models.CharField(
        max_length=128,
        help_text="Management command to run. The list is every command Django can see, except this scheduler.",
    )
    args = models.TextField(
        blank=True,
        default="",
        help_text="Flags and arguments, written as on the command line. Example: --season 2025 --dry-run",
    )
    mode = models.CharField(
        max_length=16,
        choices=MODE_CHOICES,
        default=RECURRING,
        help_text="Recurring jobs repeat on the cron rule. A one-off runs once, then turns itself off.",
    )
    cron = models.CharField(
        max_length=100,
        blank=True,
        default="",
        help_text="Five-field cron rule, in the site timezone. Example: 0 * * * * runs at the start of every hour.",
    )
    run_at = models.DateTimeField(
        blank=True,
        null=True,
        help_text="When a one-off job should run.",
    )
    enabled = models.BooleanField(
        default=True,
        help_text="While this is off, the scheduler skips the job.",
    )
    is_running = models.BooleanField(default=False)
    max_runtime_minutes = models.PositiveIntegerField(
        default=180,
        validators=[MinValueValidator(1)],
        help_text="If a run is still marked running after this many minutes, the next tick treats it as failed.",
    )
    next_run = models.DateTimeField(blank=True, null=True)
    last_started = models.DateTimeField(blank=True, null=True)
    last_finished = models.DateTimeField(blank=True, null=True)
    last_status = models.CharField(max_length=16, blank=True, default="", choices=RUN_STATUS_CHOICES)
    last_error = models.TextField(blank=True, default="")

    class Meta:
        ordering = ["name"]
        verbose_name = "scheduled job"
        verbose_name_plural = "scheduled jobs"
        indexes = [
            models.Index(fields=["enabled", "is_running", "next_run"]),
        ]

    def __unicode__(self):
        return self.name

    def clean(self):
        super().clean()
        from ulmg.scheduler import available_commands, following_run, split_args

        errors = {}
        if self.command not in set(available_commands()):
            errors["command"] = "Pick a management command the scheduler can run."
        if self.args:
            try:
                split_args(self.args)
            except ValueError as exc:
                errors["args"] = f"Could not read these flags: {exc}"
        if self.mode == self.ONCE:
            if not self.run_at:
                errors["run_at"] = "A one-off job needs a time to run."
        elif self.mode == self.RECURRING:
            if not (self.cron or "").strip():
                errors["cron"] = "A recurring job needs a cron rule."
            else:
                try:
                    following_run(self.cron)
                except ValueError as exc:
                    errors["cron"] = str(exc)
        else:
            errors["mode"] = "Choose recurring or one-off."
        if errors:
            raise ValidationError(errors)


class JobRun(BaseModel):
    """One execution of a scheduled job, with the output kept for less than a week."""

    RUNNING = RUN_RUNNING
    SUCCESS = RUN_SUCCESS
    FAILED = RUN_FAILED

    job = models.ForeignKey(ScheduledJob, on_delete=models.CASCADE, related_name="runs")
    status = models.CharField(max_length=16, choices=RUN_STATUS_CHOICES, default=RUNNING)
    started_at = models.DateTimeField()
    finished_at = models.DateTimeField(blank=True, null=True)
    stdout = models.TextField(blank=True, default="")
    stderr = models.TextField(blank=True, default="")
    error = models.TextField(blank=True, default="")

    class Meta:
        ordering = ["-started_at"]
        verbose_name = "job log"
        verbose_name_plural = "job logs"
        indexes = [
            models.Index(fields=["started_at"]),
            models.Index(fields=["job", "started_at"]),
        ]

    def __unicode__(self):
        return f"{self.job.name} ({self.get_status_display()})"
