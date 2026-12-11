import json

from django.contrib import admin, messages
from django.contrib.admin import ModelAdmin
from django.contrib.admin.widgets import FilteredSelectMultiple
from django.contrib.auth.models import User
from django.core.exceptions import PermissionDenied
from django import forms
from django.forms import ModelForm, DateField
from django.forms.widgets import SelectDateWidget
from django.db.models import Q
from django.template.response import TemplateResponse
from django.shortcuts import redirect
from django.urls import path
from django.utils import timezone
from django.views.decorators.cache import never_cache
from datetime import datetime

from ulmg.models import (
    Team,
    TeamColor,
    Player,
    DraftPick,
    Trade,
    TradeReceipt,
    Wishlist,
    WishlistPlayer,
    Owner,
    ProspectRating,
    Event,
    Occurrence,
    Venue,
    PlayerStatSeason,
    MagicLinkToken,
    OwnerAPIToken,
    TradeSummary,
    Transaction,
    DuplicatePlayerCandidate,
    LeagueSettings,
    UsageCounter,
    UsageAppearance,
    UsageOverride,
    UsagePause,
    DepthChart,
    DepthAssignment,
    ScheduledJob,
    JobRun,
)
from ulmg import sim_data, usage
from ulmg.scheduler import available_commands, command_help, following_run

# Configure admin site
admin.site.site_title = "The ULMG"
admin.site.site_header = "The ULMG: Admin"
admin.site.index_title = "Administer The ULMG Website"


@admin.register(LeagueSettings)
class LeagueSettingsAdmin(admin.ModelAdmin):
    """The season, the half, and which roster windows are open. There is one row."""

    fieldsets = (
        (
            "Season",
            {
                "fields": (
                    "current_season",
                    "current_season_type",
                    "draft_prep_season_type",
                    "season_half",
                    "stats_display_season_cap",
                ),
            },
        ),
        (
            "Roster windows",
            {
                "fields": (
                    "protect_tab",
                    "roster_tab",
                    "roster_staff_only",
                    "live_tab",
                    "wishlist_tab",
                ),
            },
        ),
        (
            "Roster sizes",
            {"fields": ("mlb_roster_size", "protect_roster_size")},
        ),
        (
            "Usage",
            {"fields": ("relief_eligibility_season", "starter_relief_rule")},
        ),
        ("Record", {"fields": ("last_modified",)}),
    )
    readonly_fields = ("last_modified",)

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def changelist_view(self, request, extra_context=None):
        return redirect("admin:ulmg_leaguesettings_change", LeagueSettings.load().pk)


class CurrentSeasonMLBFilter(admin.SimpleListFilter):
    title = 'MLB Status (Current Season)'
    parameter_name = 'current_mlb'

    def lookups(self, request, model_admin):
        return (
            ('yes', 'MLB'),
            ('no', 'Not MLB'),
        )

    def queryset(self, request, queryset):
        current_season = datetime.now().year
        if self.value() == 'yes':
            return queryset.filter(
                playerstatseason__season=current_season,
                playerstatseason__classification='1-majors'
            ).distinct()
        if self.value() == 'no':
            return queryset.exclude(
                playerstatseason__season=current_season,
                playerstatseason__classification='1-majors'
            ).distinct()


class CurrentSeasonCardedFilter(admin.SimpleListFilter):
    title = 'Carded Status (Current Season)'
    parameter_name = 'current_carded'

    def lookups(self, request, model_admin):
        return (
            ('yes', 'Carded'),
            ('no', 'Not Carded'),
        )

    def queryset(self, request, queryset):
        current_season = datetime.now().year
        if self.value() == 'yes':
            return queryset.filter(
                playerstatseason__season=current_season,
                playerstatseason__carded=True
            ).distinct()
        if self.value() == 'no':
            return queryset.exclude(
                playerstatseason__season=current_season,
                playerstatseason__carded=True
            ).distinct()


class CurrentSeasonInjuredFilter(admin.SimpleListFilter):
    title = 'Injured Status (Current Season)'
    parameter_name = 'current_injured'

    def lookups(self, request, model_admin):
        return (
            ('yes', 'Injured'),
            ('no', 'Not Injured'),
        )

    def queryset(self, request, queryset):
        current_season = datetime.now().year
        if self.value() == 'yes':
            return queryset.filter(
                playerstatseason__season=current_season,
                playerstatseason__is_injured=True
            ).distinct()
        if self.value() == 'no':
            return queryset.exclude(
                playerstatseason__season=current_season,
                playerstatseason__is_injured=True
            ).distinct()


class CurrentSeasonMLBOrgFilter(admin.SimpleListFilter):
    title = 'MLB Organization (Current Season)'
    parameter_name = 'current_mlb_org'

    def lookups(self, request, model_admin):
        # Get unique MLB organizations from current season
        current_season = datetime.now().year
        orgs = PlayerStatSeason.objects.filter(
            season=current_season,
            mlb_org__isnull=False
        ).values_list('mlb_org', flat=True).distinct()
        return [(org, org) for org in sorted(orgs) if org]

    def queryset(self, request, queryset):
        current_season = datetime.now().year
        if self.value():
            return queryset.filter(
                playerstatseason__season=current_season,
                playerstatseason__mlb_org=self.value()
            ).distinct()


class ThirtyFiveManFilter(admin.SimpleListFilter):
    title = '35-man roster'
    parameter_name = 'thirty_five_man'

    def lookups(self, request, model_admin):
        return (
            ('yes', 'On 35-man'),
            ('no', 'Not on 35-man'),
            ('v_no', 'V-level, not on 35-man'),
        )

    def queryset(self, request, queryset):
        if self.value() == 'yes':
            return queryset.filter(is_ulmg_35man_roster=True)
        if self.value() == 'no':
            return queryset.filter(is_ulmg_35man_roster=False)
        if self.value() == 'v_no':
            return queryset.filter(level='V', is_ulmg_35man_roster=False)
        return queryset


@admin.register(PlayerStatSeason)
class PlayerStatSeasonAdmin(admin.ModelAdmin):
    model = PlayerStatSeason
    list_display = [
        "player",
        "season",
        "classification",
        "level",
        "carded",
        "owned",
        "is_ulmg_mlb_roster",
        "is_ulmg_aaa_roster",
        "is_ulmg35man_roster",
        "is_mlb",
        "mlb_org",
    ]
    list_filter = [
        "season",
        "classification",
        "level",
        "carded",
        "owned",
        "is_ulmg_mlb_roster",
        "is_ulmg_aaa_roster",
        "is_ulmg35man_roster",
        "is_mlb",
        "is_injured",
        "mlb_org",
        "is_starter",
        "is_bench",
    ]
    search_fields = ["player__name", "season", "classification", "level", "mlb_org"]
    autocomplete_fields = ["player"]
    readonly_fields = ["created", "last_modified"]
    
    class Media:
        css = {
            'all': ('admin/css/widgets.css',)
        }
    
    def get_readonly_fields(self, request, obj=None):
        if obj:  # editing an existing object
            return self.readonly_fields + ["player", "season", "classification"]
        return self.readonly_fields
    
    fieldsets = (
        (
            "Basic Info",
            {
                "description": "Season-specific player information. These fields track attributes that change by season rather than permanent player characteristics.",
                "fields": (
                    "player",
                    ("season", "classification", "level"),
                    ("minors", "owned", "carded"),
                ),
            },
        ),
        (
            "ULMG Roster Status",
            {
                "description": "Season-specific ULMG roster placement. The web UI mirrors these from Player when managers set MLB/AAA/35-man status.",
                "fields": (
                    ("is_ulmg_mlb_roster", "is_ulmg_aaa_roster", "is_ulmg35man_roster"),
                ),
            },
        ),
        (
            "Roster Position",
            {
                "classes": ("collapse",),
                "description": "Current roster position and role information.",
                "fields": (
                    ("role", "role_type"),
                    "roster_status",
                    "current_mlb_roster_status",
                    "mlb_org",
                    ("is_mlb", "is_mlb40man", "is_amateur"),
                ),
            },
        ),
        (
            "Health",
            {
                "classes": ("collapse",),
                "description": "Injury status and health information.",
                "fields": (
                    "is_injured",
                    "injury_description",
                ),
            },
        ),
        (
            "Stats",
            {
                "classes": ("collapse",),
                "description": "Statistical performance data for this season.",
                "fields": (
                    "hit_stats",
                    "pitch_stats",
                ),
            },
        ),
    )


@admin.register(Venue)
class VenueAdmin(admin.ModelAdmin):
    model = Venue
    exclude = []
    list_display = ["name", "mlb_team", "team", "park_factor"]


class OccurrenceInline(admin.StackedInline):
    model = Occurrence
    exclude = ("active", "season")
    min_num = 1
    extra = 0


@admin.register(Event)
class EventAdmin(admin.ModelAdmin):
    model = Event
    list_display = ["title", "description"]
    search_fields = ["title", "description"]
    inlines = [OccurrenceInline]


@admin.register(ProspectRating)
class ProspectRatingAdmin(admin.ModelAdmin):
    """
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
    """

    model = ProspectRating
    list_display = ["player", "year", "avg"]
    list_filter = ["year"]
    search_fields = ["player", "player_name"]
    autocomplete_fields = ["player"]


@admin.register(Owner)
class OwnerAdmin(admin.ModelAdmin):
    model = Owner
    list_display = ["user", "name", "email"]


@admin.register(Wishlist)
class WishlistAdmin(admin.ModelAdmin):
    model = Wishlist


@admin.register(WishlistPlayer)
class WishlistPlayerAdmin(admin.ModelAdmin):
    model = WishlistPlayer
    autocomplete_fields = ["player"]
    list_display = ["player", "owner_name", "rank", 'player_type', 'player_level', 'player_school', 'player_year', 'player_fv']
    list_filter = [
        "wishlist", 
        'player__level', 
        'tier', 
        'player__is_owned', 
        'player_type', 
        'player_level', 
        'player_year', 
        'player_fv',
        # Note: Season-specific filters like carded, injured, etc. are now in PlayerStatSeason
        # Use the Player admin with custom filters to find players by season-specific criteria
    ]
    list_editable = ['rank', 'player_type', 'player_level', 'player_school', 'player_year', 'player_fv']


class TradeReceiptInline(admin.TabularInline):
    model = TradeReceipt
    exclude = ("active",)
    autocomplete_fields = ["players", "team", "picks"]
    min_num = 2
    max_num = 2
    extra = 2


@admin.register(TradeReceipt)
class TradeReceiptAdmin(admin.ModelAdmin):
    """
    trade = models.ForeignKey(Trade, on_delete=models.SET_NULL, null=True)
    team = models.ForeignKey(Team, on_delete=models.SET_NULL, null=True)
    players = models.ManyToManyField(Player, related_name="players", blank=True)
    picks = models.ManyToManyField(DraftPick, related_name="picks", blank=True)
    """

    model = TradeReceipt
    list_display = ["team", "trade"]
    list_filter = ["team"]
    autocomplete_fields = ["players", "picks", "team"]


@admin.register(Trade)
class TradeAdmin(admin.ModelAdmin):
    model = Trade
    inlines = [TradeReceiptInline]
    exclude = ("active",)


@admin.register(DraftPick)
class DraftPickAdmin(admin.ModelAdmin):
    model = DraftPick
    list_display = ["year", "season", "slug", "overall_pick_number", "team"]
    list_filter = ["team", "year", "season"]
    list_editable = []
    autocomplete_fields = ["player", "team", "original_team"]
    search_fields = [
        "player__name",
        "team__city",
        "team__abbreviation",
        "slug",
        "year",
        "season",
        "draft_type",
    ]
    fieldsets = (
        (
            None,
            {
                "fields": (
                    ("year", "season", "draft_type"),
                    "team",
                    ("player", "player_name"),
                    "skipped",
                    ("draft_round", "overall_pick_number", "pick_number"),
                ),
            },
        ),
    )


class TeamColorInline(admin.TabularInline):
    """Colors for one club. Two are required, and five is the limit, road greys included."""

    model = TeamColor
    extra = 0
    min_num = 2
    max_num = 5
    validate_min = True
    validate_max = True
    fields = ["name", "hex", "sort_order"]
    ordering = ["sort_order"]

    def get_formset(self, request, obj=None, **kwargs):
        # The admin inline does not pass these through on its own.
        kwargs["validate_min"] = self.validate_min
        kwargs["validate_max"] = self.validate_max
        return super().get_formset(request, obj, **kwargs)


@admin.register(Team)
class TeamAdmin(admin.ModelAdmin):
    model = Team
    inlines = [TeamColorInline]
    list_display = ["city", "division", "owner_obj", "home_field"]
    list_filter = ["division"]
    search_fields = ["city", "abbreviation", "owner"]
    readonly_fields = ["active", "division"]
    fieldsets = (
        (
            None,
            {
                "fields": (
                    "city",
                    "abbreviation",
                    "nickname",
                    "logo",
                    "division",
                    "owner_obj",
                    ("owner", "owner_email"),
                    "championships",
                    "home_field",
                ),
            },
        ),
    )


class PlayerStatSeasonInline(admin.TabularInline):
    model = PlayerStatSeason
    extra = 0
    readonly_fields = ["created", "last_modified"]
    fields = [
        "season",
        "classification",
        "level",
        "carded",
        "owned",
        "is_ulmg_mlb_roster",
        "is_ulmg_aaa_roster",
        "is_ulmg35man_roster",
        "is_mlb",
        "is_injured",
        "mlb_org",
    ]
    
    def get_queryset(self, request):
        """Show most recent seasons first"""
        return super().get_queryset(request).order_by('-season', '-classification')


@admin.register(Player)
class PlayerAdmin(admin.ModelAdmin):
    model = Player
    inlines = [PlayerStatSeasonInline]
    
    def current_season_carded(self, obj):
        """Show if player is carded in current season"""
        current_season = datetime.now().year
        stat_season = obj.playerstatseason_set.filter(season=current_season).first()
        return stat_season.carded if stat_season else False
    current_season_carded.boolean = True
    current_season_carded.short_description = 'Carded (Current)'
    
    def current_season_mlb_org(self, obj):
        """Show player's current MLB organization"""
        current_season = datetime.now().year
        stat_season = obj.playerstatseason_set.filter(season=current_season).first()
        return stat_season.mlb_org if stat_season else None
    current_season_mlb_org.short_description = 'MLB Org (Current)'
    
    def current_season_injured(self, obj):
        """Show if player is injured in current season"""
        current_season = datetime.now().year
        stat_season = obj.playerstatseason_set.filter(season=current_season).first()
        return stat_season.is_injured if stat_season else False
    current_season_injured.boolean = True
    current_season_injured.short_description = 'Injured (Current)'
    
    list_display = [
        "last_name",
        "first_name",
        "is_owned",
        "team",
        "level",
        "is_ulmg_mlb_roster",
        "is_ulmg_aaa_roster",
        "is_ulmg_35man_roster",
        "is_ulmg_midseason_unprotected",
        "current_season_carded",
        "current_season_mlb_org",
        "current_season_injured",
        'birthdate'
    ]
    list_filter = [
        "is_owned",
        "team",
        "level",
        "position",
        ThirtyFiveManFilter,
        "is_ulmg_mlb_roster",
        "is_ulmg_aaa_roster",
        "is_ulmg_midseason_unprotected",
        "is_ulmg_protected",
        CurrentSeasonMLBFilter,
        CurrentSeasonCardedFilter,
        CurrentSeasonInjuredFilter,
        CurrentSeasonMLBOrgFilter,
    ]
    list_editable = [
        'birthdate',
        'is_ulmg_midseason_unprotected',
    ]
    readonly_fields = ["name", "age"]
    search_fields = ["name", 'mlbam_id', 'fg_id', 'birthdate']
    autocomplete_fields = ["team"]
    fieldsets = (
        (
            "Biographical",
            {
                "fields": (
                    "name",
                    ("first_name", "last_name"),
                    "strat_name",
                    ("birthdate", "raw_age"),
                    "position",
                    "level",
                    "team",
                ),
            },
        ),
        (
            "ULMG Ownership & Roster",
            {
                "description": "Ownership lives on Player. Roster placement (MLB/AAA/35-man) is also written here by the web UI and mirrored to PlayerStatSeason. Midseason unprotected is Player-only and controls /players/unprotected/ during midseason.",
                "fields": (
                    ("is_owned", "is_ulmg_trade_block"),
                    ("is_ulmg_mlb_roster", "is_ulmg_aaa_roster", "is_ulmg_35man_roster"),
                    ("is_ulmg_protected", "is_ulmg_midseason_unprotected"),
                ),
            },
        ),
        (
            "External IDs",
            {
                "fields": (
                    ("fg_id", "mlbam_id"),
                    ("ba_id", "bp_id", "bref_id"),
                    ("fantrax_id", "baseballcube_id", "perfectgame_id"),
                )
            },
        ),
        (
            "External URLs",
            {
                "classes": ("collapse",),
                "fields": (
                    ("ba_url", "bref_url", "fg_url"),
                    ("mlb_dotcom_url", "fantrax_url"),
                    "bref_img",
                )
            },
        ),
        (
            "ULMG Protection Status",
            {
                "classes": ("collapse",),
                "fields": (
                    ("is_ulmg_reserve",),
                    ("is_ulmg_1h_p", "is_ulmg_1h_c", "is_ulmg_1h_pos"),
                    ("is_ulmg_2h_draft", "is_ulmg_2h_p", "is_ulmg_2h_c", "is_ulmg_2h_pos"),
                ),
            },
        ),
        (
            "Prospect Info",
            {
                "classes": ("collapse",),
                "fields": (
                    ("is_prospect", "league", "draft_year", "school"),
                    "notes",
                ),
            },
        ),
        (
            "Career Stats",
            {
                "classes": ("collapse",),
                "fields": (
                    ("cs_pa", "cs_gp", "cs_st", "cs_ip"),
                ),
            },
        ),
        (
            "Advanced",
            {
                "classes": ("collapse",),
                "fields": (
                    "defense",
                ),
            },
        ),
    )


@admin.register(MagicLinkToken)
class MagicLinkTokenAdmin(admin.ModelAdmin):
    model = MagicLinkToken
    list_display = ["user", "token", "expires_at", "used", "active", "created"]
    list_filter = ["used", "active", "expires_at"]
    readonly_fields = ["token", "created", "last_modified"]
    search_fields = ["user__email", "user__username"]


@admin.register(OwnerAPIToken)
class OwnerAPITokenAdmin(admin.ModelAdmin):
    model = OwnerAPIToken
    list_display = [
        "owner",
        "label",
        "scope",
        "token_prefix",
        "active",
        "last_used_at",
        "revoked_at",
        "created",
    ]
    list_filter = ["active", "scope"]
    exclude = ["token_secret"]
    readonly_fields = [
        "token_prefix",
        "token_hash",
        "last_used_at",
        "revoked_at",
        "created",
        "last_modified",
    ]
    search_fields = ["owner__name", "owner__email", "label", "token_prefix"]
    raw_id_fields = ["owner"]


@admin.register(DuplicatePlayerCandidate)
class DuplicatePlayerCandidateAdmin(admin.ModelAdmin):
    list_display = ["id", "player1", "player2", "status", "match_reason", "created", "resolved_at"]
    list_filter = ["status"]
    readonly_fields = ["created", "last_modified", "resolved_at", "resolved_by"]
    raw_id_fields = ["player1", "player2", "resolved_by"]


class ResetSimSeasonForm(forms.Form):
    season = forms.IntegerField()
    include_schedule = forms.BooleanField(
        required=False, help_text="Also delete the schedule so generate_schedule can run again."
    )
    confirm = forms.IntegerField(required=False, help_text="Type the season number again to reset it.")


class DepthAssignmentInline(admin.TabularInline):
    model = DepthAssignment
    extra = 0
    raw_id_fields = ["player"]


@admin.register(DepthChart)
class DepthChartAdmin(admin.ModelAdmin):
    list_display = ["team", "season"]
    list_filter = ["season"]
    raw_id_fields = ["team"]
    inlines = [DepthAssignmentInline]


@admin.register(UsageCounter)
class UsageCounterAdmin(admin.ModelAdmin):
    change_list_template = "admin/ulmg/usagecounter/change_list.html"
    list_display = [
        "player",
        "season",
        "plate_appearances",
        "plate_appearances_cap",
        "starts",
        "starts_cap",
        "outs",
        "innings_cap_outs",
        "confined_to_relief",
    ]
    list_filter = ["season", "confined_to_relief"]
    search_fields = ["player__name"]
    raw_id_fields = ["player"]

    def get_urls(self):
        reset = path(
            "reset-sim-season/",
            never_cache(self.reset_sim_season_view),
            name="ulmg_usagecounter_reset_sim_season",
        )
        return [reset] + super().get_urls()

    def reset_sim_season_view(self, request):
        """The commissioner's sim reset: a dry-run summary, then a typed confirmation of the season."""
        if not request.user.is_superuser:
            raise PermissionDenied
        form = ResetSimSeasonForm(request.POST if request.method == "POST" else request.GET or None)
        steps, summary, done, error = None, None, False, None
        if form.is_valid():
            season = form.cleaned_data["season"]
            include_schedule = form.cleaned_data["include_schedule"]
            confirm = form.cleaned_data["confirm"]
            if request.method == "POST" and confirm == season:
                try:
                    steps = sim_data.reset_season(season, include_schedule=include_schedule)
                    done = True
                except sim_data.SimResetError as reset_error:
                    error = str(reset_error)
            elif request.method == "POST" and confirm is None:
                error = f"Type {season} in the confirmation to reset it; nothing changed."
            elif request.method == "POST":
                error = f"The confirmation {confirm} does not match season {season}; nothing changed."
            if not done:
                steps = sim_data.plan_reset(season, include_schedule=include_schedule)
            summary = sim_data.summarize(season, steps, include_schedule, done=done)
        context = {
            **self.admin_site.each_context(request),
            "opts": self.model._meta,
            "title": "Reset a season's sim data",
            "form": form,
            "lines": [step.describe(done=done) for step in steps] if steps else [],
            "summary": summary,
            "done": done,
            "error": error,
        }
        return TemplateResponse(request, "admin/reset_sim_season.html", context)


@admin.register(UsageAppearance)
class UsageAppearanceAdmin(admin.ModelAdmin):
    list_display = ["player", "game", "started", "outs", "pitches", "allowance_outs", "plate_appearances"]
    search_fields = ["player__name"]
    raw_id_fields = ["player", "game"]


@admin.register(UsageOverride)
class UsageOverrideAdmin(admin.ModelAdmin):
    list_display = ["player", "game", "cap", "requested_by", "approved_by", "approved_at", "reason"]
    list_filter = ["cap"]
    search_fields = ["player__name"]
    raw_id_fields = ["player", "game"]
    readonly_fields = [
        "requested_by",
        "request_reason",
        "approved_by",
        "approved_at",
        "starts_used",
        "outs_used",
        "plate_appearances_used",
    ]

    def save_model(self, request, obj, form, change):
        """Saving here is the commissioner granting the override, logged with who and why."""
        granted = usage.grant_override(request.user, obj.player, obj.game, obj.cap, obj.reason)
        obj.pk = granted.pk
        obj.refresh_from_db()


@admin.register(UsagePause)
class UsagePauseAdmin(admin.ModelAdmin):
    list_display = ["game", "team", "created", "resolved_at", "reason"]
    list_filter = ["resolved_at"]
    raw_id_fields = ["game", "team"]


class CommandHelpSelect(forms.Select):
    """Dropdown of management commands, with the selected command's help under it."""

    template_name = "ulmg/widgets/command_help_select.html"

    def __init__(self, attrs=None, choices=(), command_helps=None):
        self.command_helps = command_helps or {}
        super().__init__(attrs, choices)

    def get_context(self, name, value, attrs):
        attrs = {} if attrs is None else dict(attrs)
        attrs["data-command-helps"] = json.dumps(self.command_helps)
        context = super().get_context(name, value, attrs)
        selected = value[0] if isinstance(value, (list, tuple)) else value
        if not selected:
            selected = next((choice for choice, _label in self.choices if choice), "")
        context["command_help"] = self.command_helps.get(selected) or ""
        return context


class ScheduledJobForm(forms.ModelForm):
    command = forms.ChoiceField(choices=())

    class Meta:
        model = ScheduledJob
        fields = [
            "name",
            "command",
            "args",
            "mode",
            "cron",
            "run_at",
            "enabled",
            "max_runtime_minutes",
        ]
        widgets = {
            "args": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        names = available_commands()
        helps = {name: command_help(name) for name in names}
        self.fields["command"].widget = CommandHelpSelect(command_helps=helps)
        self.fields["command"].choices = [(name, name) for name in names]
        self.fields["command"].help_text = ScheduledJob._meta.get_field("command").help_text


@admin.register(ScheduledJob)
class ScheduledJobAdmin(admin.ModelAdmin):
    form = ScheduledJobForm
    list_display = [
        "name",
        "command",
        "mode",
        "cron",
        "enabled",
        "is_running",
        "last_status",
        "next_run",
        "last_finished",
    ]
    list_filter = ["mode", "enabled", "is_running", "last_status"]
    search_fields = ["name", "command", "args"]
    readonly_fields = [
        "is_running",
        "next_run",
        "last_started",
        "last_finished",
        "last_status",
        "last_error",
    ]
    fieldsets = (
        (None, {"fields": ("name", "command", "args", "enabled")}),
        ("Schedule", {"fields": ("mode", "cron", "run_at", "max_runtime_minutes", "next_run")}),
        ("Latest run", {"fields": ("is_running", "last_status", "last_error", "last_started", "last_finished")}),
    )
    actions = ["queue_for_next_tick"]

    def save_model(self, request, obj, form, change):
        if obj.mode == ScheduledJob.ONCE:
            obj.cron = ""
            obj.next_run = obj.run_at
        elif (not change) or ("cron" in form.changed_data) or (not obj.next_run):
            obj.next_run = following_run(obj.cron)
        super().save_model(request, obj, form, change)

    @admin.action(description="Run on the next tick")
    def queue_for_next_tick(self, request, queryset):
        running = queryset.filter(is_running=True).count()
        updated = queryset.filter(is_running=False).update(enabled=True, next_run=timezone.now())
        self.message_user(request, f"Queued {updated} job(s) for the next tick.")
        if running:
            self.message_user(request, f"Left {running} running job(s) alone.", level=messages.WARNING)


@admin.register(JobRun)
class JobRunAdmin(admin.ModelAdmin):
    list_display = ["job", "status", "started_at", "finished_at"]
    list_filter = ["status", "job"]
    search_fields = ["job__name", "error", "stdout", "stderr"]
    date_hierarchy = "started_at"
    readonly_fields = [
        "job",
        "status",
        "started_at",
        "finished_at",
        "stdout",
        "stderr",
        "error",
    ]
    fields = readonly_fields

    def has_add_permission(self, request):
        return False
