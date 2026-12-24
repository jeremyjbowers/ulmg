# ABOUTME: Shared ULMG helpers for seasons, players, FanGraphs HTTP, and S3 data.
# ABOUTME: Includes fg_get which uses the FanGraphs mobile okhttp User-Agent.
import csv
import pickle
import os.path
import platform
import sys
from decimal import Decimal
from datetime import datetime
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup
from dateutil.parser import parse
from django.apps import apps
from django.db import connection
from django.db.models import Avg, Sum, Count, Q
from django.contrib.postgres.search import TrigramSimilarity
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.conf import settings
from googleapiclient.discovery import build
from google.oauth2 import service_account
import requests
import ujson as json
import time

from ulmg import league, models

import boto3
from botocore.exceptions import ClientError, NoCredentialsError
import os
import logging

logger = logging.getLogger(__name__)

# FanGraphs Cloudflare challenges unrecognized clients; the mobile app UA is exempt.
FG_USER_AGENT = "okhttp/4.12.0"


def fg_user_agent():
    """Return the User-Agent FanGraphs accepts without a Cloudflare challenge."""
    return FG_USER_AGENT


def fg_get(url, **kwargs):
    """
    GET a FanGraphs URL with the mobile-app User-Agent.

    FanGraphs serves a Cloudflare JS challenge (HTTP 403) to unrecognized
    clients. Their mobile app uses okhttp, which is exempted, so we send that
    User-Agent on every FanGraphs API request.
    """
    headers = dict(kwargs.pop("headers", None) or {})
    headers["User-Agent"] = fg_user_agent()
    return requests.get(url, headers=headers, **kwargs)


def fg_post(url, **kwargs):
    """POST to a FanGraphs URL (the splits tool takes a JSON body) with the same User-Agent as fg_get."""
    headers = dict(kwargs.pop("headers", None) or {})
    headers["User-Agent"] = fg_user_agent()
    return requests.post(url, headers=headers, **kwargs)


def get_level_order(level):
    """
    figure out how to sort stats from various levels against each other
    """
    level = level.lower()
    if level == "mlb":
        return 99
    
    if level == "aaa":
        return 98

    if level == "aa":
        return 50

    if level == 'a+':
        return 45

    if level == "a":
        return 40

    if level == "cpx":
        return 35

    if level == "dsl":
        return 30

    if level == "ncaa":
        return 25

    if level in ['npb', 'kbo']:
        return 98
    
    return 0


def get_fg_birthdate(player):
    if player.fg_id:
        player_url = f"https://www.fangraphs.com/statss.aspx?playerid={player.fg_id}"
        r = requests.get(player_url)
        soup = BeautifulSoup(r.content)
        
        try:
            date_cell = soup.select('tr.player-info__bio-birthdate td')[0].text
            player.birthdate = parse(date_cell.split('(')[0].strip())
            player.birthdate_qa = True
            player.save()
            print(player.name, player_url)

        except Exception:
            print(player.name, "birthdate not found", player_url)

        time.sleep(1.5)


# The league's year turns the day after the MLB season, not on January 1.
LEAGUE_ZONE = ZoneInfo("America/New_York")
SEASON_OPENS = (11, 1)


def get_ulmg_season(date):
    """The ULMG year of a date. November 1 opens the next year."""
    if (date.month, date.day) >= SEASON_OPENS:
        return int(date.year) + 1
    return int(date.year)


def league_season(when=None):
    """The ULMG season a page uses when the URL does not name one."""
    if when is None:
        when = datetime.now(LEAGUE_ZONE).date()
    return get_ulmg_season(when)


def get_current_season():
    season = league.current_season()
    if league.current_season_type() == "offseason":
        season = season - 1
    return season


def fangraphs_id(value):
    """A FanGraphs or MLBAM id as stored on Player: digits only, with a trailing .0 removed."""
    if value is None or value == "" or isinstance(value, bool):
        return None
    if isinstance(value, float):
        if not value.is_integer():
            return None
        value = int(value)
    text = str(value).strip()
    if text.endswith(".0") and text[:-2].isdigit():
        text = text[:-2]
    return text or None


def _numeric_fg_id(player):
    return bool(player.fg_id) and str(player.fg_id).isdigit()


def _as_date(value):
    """A calendar date from a FanGraphs cell, or None when the cell is not one."""
    if value is None or value is False or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    year = getattr(value, "year", None)
    month = getattr(value, "month", None)
    day = getattr(value, "day", None)
    if (
        isinstance(year, int)
        and isinstance(month, int)
        and isinstance(day, int)
        and not isinstance(value, (int, float, str))
    ):
        try:
            return datetime(year, month, day).date()
        except ValueError:
            return None
    text = str(value).strip()
    if len(text) >= 10 and text[4:5] == "-" and text[7:8] == "-":
        try:
            return datetime.strptime(text[:10], "%Y-%m-%d").date()
        except ValueError:
            return None
    return None


def _text_id(value):
    if value is None or value is False or isinstance(value, bool):
        return None
    text = str(value).strip()
    if text.endswith(".0") and text[:-2].isdigit():
        text = text[:-2]
    return text or None


def fangraphs_row_birthdate(row):
    """Birthdate cell on a FanGraphs row, when the file has one."""
    if not isinstance(row, dict):
        return None
    for key in ("birthdate", "birthDate", "BirthDate", "born"):
        if row.get(key) not in (None, ""):
            return row.get(key)
    return None


def fangraphs_row_bref_id(row):
    """Baseball-reference id cell on a FanGraphs row, when the file has one."""
    if not isinstance(row, dict):
        return None
    for key in ("bref_id", "bbrefid", "bbref_id", "bbrefId", "key_bbref"):
        if row.get(key) not in (None, ""):
            return row.get(key)
    return None


def players_for_fangraphs_row(fg_id, mlbam_id, name=None, birthdate=None, bref_id=None):
    """
    Player rows a FanGraphs leaderboard row belongs to.

    A FanGraphs id, an MLBAM id, or a baseball-reference id matches on its own.
    When none of those match, the row matches a player only with his name and
    birthdate. A name with no birthdate matches only when one player has it,
    so two people who share a name are left alone. A minor-league FanGraphs id
    (sa3010329) still matches that one player by name.
    """
    from ulmg import models

    fg_id = fangraphs_id(fg_id)
    mlbam_id = fangraphs_id(mlbam_id)
    bref_id = _text_id(bref_id)
    found = []
    seen = set()

    def add(players):
        for player in players:
            if player.pk not in seen:
                seen.add(player.pk)
                found.append(player)

    if fg_id:
        add(models.Player.objects.filter(fg_id=fg_id))
    if mlbam_id:
        add(models.Player.objects.filter(mlbam_id=mlbam_id))
    if bref_id:
        add(models.Player.objects.filter(bref_id=bref_id))
    if found:
        return found

    if not name or not str(name).strip():
        return found
    named = list(models.Player.objects.filter(name__iexact=str(name).strip()))
    born = _as_date(birthdate)
    if born:
        add(player for player in named if player.birthdate == born)
        return found
    if len(named) == 1:
        add(named)
    return found


def remember_fangraphs_ids(player, fg_id, mlbam_id):
    """Fill a missing MLBAM id, and replace a non-numeric FanGraphs id with the major-league one."""
    fg_id = fangraphs_id(fg_id)
    mlbam_id = fangraphs_id(mlbam_id)
    changed = False
    if fg_id and player.fg_id != fg_id and not _numeric_fg_id(player):
        player.fg_id = fg_id
        changed = True
    if mlbam_id and not player.mlbam_id:
        player.mlbam_id = mlbam_id
        changed = True
    if changed:
        player.save()
    return player


def mlb_appearances_q(prefix=""):
    """Return a Q object matching PlayerStatSeason rows with MLB hitting or pitching appearances."""
    field = f"{prefix}__" if prefix else ""
    hit_stats = f"{field}hit_stats"
    pitch_stats = f"{field}pitch_stats"
    return (
        Q(**{f"{hit_stats}__pa__gt": 0})
        | Q(**{f"{pitch_stats}__ip__gt": 0})
        | Q(**{f"{hit_stats}__g__gt": 0})
        | Q(**{f"{pitch_stats}__g__gt": 0})
    )


def get_stats_display_season_cap():
    """
    Latest calendar year used when choosing PlayerStatSeason rows for display (see Player.get_best_stat_season).
    Defaults to get_current_season(). When the league stat-season cap is set (e.g. 2025), display never uses a
    later year than that value or than get_current_season(), whichever is lower.
    """
    natural = get_current_season()
    cap = league.stats_display_season_cap()
    if cap is None:
        return natural
    try:
        cap_int = int(cap)
    except (TypeError, ValueError):
        return natural
    return min(cap_int, natural)


STAT_CLASSIFICATION_CHOICES = (
    "1-mlb",
    "2-milb",
    "3-npb",
    "4-kbo",
    "5-college",
)

# Team roster filters also offer the sim line and the two projection systems.
TEAM_ROSTER_CLASSIFICATION_CHOICES = STAT_CLASSIFICATION_CHOICES + (
    "6-ulmg",
    "7-steamer",
    "8-oopsy",
)


def get_stat_season_year_choices():
    """Years offered in the team-page stat-season picker.

    Includes the next year, so a projection season can be selected, and every
    season that has a stored ULMG sim line.
    """
    current = get_current_season()
    years = [current + 1, current]
    if current >= 2026:
        years.append(2025)
    years.extend([2024, 2023, 2022, 2021, 2020])
    sim_years = (
        models.PlayerStatSeason.objects.filter(
            classification=models.PlayerStatSeason.ULMG,
            is_career=False,
            season__isnull=False,
        )
        .values_list("season", flat=True)
        .distinct()
    )
    years.extend(sim_years)
    seen = set()
    ordered = []
    for year in years:
        if year not in seen:
            seen.add(year)
            ordered.append(year)
    ordered.sort(reverse=True)
    return ordered


def parse_team_roster_stat_filters(request):
    """
    Parse team roster stat display filters from GET params.

    When season is omitted, uses get_current_season() (exact match, no prior-year fallback).
    When classification is omitted, callers should prefer higher stat levels (1-mlb first).
    """
    season_param = request.GET.get("season", "").strip()
    allowed_years = set(get_stat_season_year_choices())
    current = get_current_season()
    allowed_years.add(current)

    if season_param:
        try:
            stat_season = int(season_param)
            if stat_season not in allowed_years:
                stat_season = current
        except ValueError:
            stat_season = current
    else:
        stat_season = current

    classification = request.GET.get("classification", "").strip()
    if classification not in TEAM_ROSTER_CLASSIFICATION_CHOICES:
        classification = None

    return stat_season, classification


def get_midseason_open_carded_season(draft_year=None):
    """Prior MLB season whose card qualifies a player for the midseason Open draft."""
    if draft_year is None:
        draft_year = league.current_season()
    return int(draft_year) - 1


def get_draft_prep_season_type():
    """Season type used by team-page draft prep links (Open and AA)."""
    return league.draft_prep_season_type() or league.current_season_type()


def get_draft_prep_year_season(draft_type, list_type=None):
    """
    Return (year, season) for manager draft prep pages.

    draft_type: "open" or "aa"
    list_type: "offseason" or "midseason"; when omitted, uses the league's season type.
    During midseason, explicit offseason prep targets the next calendar year.
    """
    season = list_type or league.current_season_type()
    draft_year = league.current_season()
    if season == "offseason" and league.current_season_type() == "midseason":
        draft_year = league.current_season() + 1
    return draft_year, season


def get_draft_prep_player_filters(draft_type, list_type=None):
    """
    Player-field filters for manager draft-prep wishlists.

    AA: unowned B-level players.
    Offseason open: unowned V and A players (B ranking lives on the AA board).
    Midseason open: unowned players with a card from the prior MLB season.
    """
    season = list_type or league.current_season_type()
    filters = {"team__isnull": True}
    if draft_type == "aa":
        filters["level"] = "B"
        return filters
    if draft_type == "open" and season == "offseason":
        filters["level__in"] = ["V", "A"]
        return filters
    if draft_type == "open" and season == "midseason":
        filters["carded_seasons__contains"] = [get_midseason_open_carded_season()]
    return filters


def get_strat_season():
    today = datetime.today()
    return get_ulmg_season(today) - 1


def to_int(might_int, default=None):
    if type(might_int) is int:
        return might_int

    if type(might_int) is str:
        try:
            return int(might_int.strip().replace("\xa0", ""))
        except:
            pass

    try:
        return int(might_int)
    except:
        pass

    if default:
        return default

    return None


def to_float(might_float, default=None):
    try:
        return float(might_float)
    except:
        pass

    return default


def reset_player_stats(id_type=None, player_ids=None):
    """Reset player stats by deleting PlayerStatSeason objects."""
    if id_type and player_ids:
        lookup = f"player__{id_type}__in"
        models.PlayerStatSeason.objects.filter(**{lookup: player_ids}).delete()
    else:
        models.PlayerStatSeason.objects.all().delete()


def get_scriptname():
    return " ".join(sys.argv)


def get_hostname():
    return platform.node()


def generate_timestamp():
    return int(datetime.now().timestamp())


def send_email(from_email=None, to_emails=[], text=None, subject=None):
    if from_email and len(to_emails) > 0:
        return requests.post(
            "https://api.mailgun.net/v3/mail.theulmg.com/messages",
            auth=("api", settings.MAILGUN_API_KEY),
            data={
                "from": from_email,
                "to": to_emails,
                "subject": subject,
                "text": text,
            },
        )
    return None


def fuzzy_find_prospectrating(
    name_fragment, score=0.7, position=None, mlb_org=None
):

    output = []

    players = models.Player.objects

    if position:
        players = players.filter(position=position)

    if mlb_org:
        players = players.filter(mlb_org=mlb_org)

    players = players.annotate(similarity=TrigramSimilarity("name", name_fragment))
    players = players.filter(similarity__gt=score)
    players = players.order_by("-similarity")

    for p in players:
        try:
            obj = models.ProspectRating.objects.get(player=p)
            output.append(obj)
        except models.ProspectRating.DoesNotExist:
            pass

    return output


def strat_find_player(
    first_initial, last_name, hitter=True, mlb_org=None, ulmg_id=None
):
    if ulmg_id:
        return models.Player.objects.filter(id=ulmg_id)[0]

    players = models.Player.objects.filter(is_carded=True)

    if hitter:
        players = players.exclude(position="P")

    else:
        players = players.filter(position="P")

    players = players.filter(first_name__startswith=first_initial)

    players = players.annotate(similarity=TrigramSimilarity("last_name", last_name))
    players = players.filter(similarity__gt=0.5)
    players = players.order_by("-similarity")

    if len(players) > 1:
        if mlb_org:
            players = players.filter(mlb_org=mlb_org)

    if len(players) == 0:
        return None

    return players[0]


def fuzzy_find_player(name_fragment, score=0.7, position=None, mlb_org=None):

    players = models.Player.objects

    if position:
        players = players.filter(position=position)

    if mlb_org:
        players = players.filter(mlb_org=mlb_org)

    players = players.annotate(similarity=TrigramSimilarity("name", name_fragment))
    players = players.filter(similarity__gt=score)
    players = players.order_by("-similarity")

    return players


def update_wishlist(playerid, wishlist, rank, tier, remove=False):
    p = models.Player.objects.get(id=playerid)
    w, created = models.WishlistPlayer.objects.get_or_create(
        player=p, wishlist=wishlist
    )

    if remove:
        player_name = str(w.player.name)
        w.delete()
        return player_name

    else:
        if tier:
            w.tier = tier

        if rank:
            w.rank = rank

        if tier or rank:
            w.save()

        return w.player.name


def parse_fg_fv(raw_fv_str):
    if raw_fv_str == "":
        return None

    if "+" in raw_fv_str:
        return Decimal(f"{raw_fv_str.split('+')[0]}.5")

    try:
        return Decimal(f"{raw_fv_str}")

    except:
        return None


def get_owner_for_user(user):
    """Return the Owner linked to a Django user, or None."""
    if not user.is_authenticated:
        return None
    return models.Owner.objects.filter(user=user).first()


SIM_TESTERS_GROUP = "Sim testers"


def is_sim_tester(user):
    """A superuser, or a member of the Sim testers group. Testers can play any game from either seat."""
    if user is None or not user.is_authenticated:
        return False
    return user.is_superuser or user.groups.filter(name=SIM_TESTERS_GROUP).exists()


def get_team_for_owner(owner):
    """Return the Team managed by an Owner, or None."""
    if owner is None:
        return None
    return models.Team.objects.filter(owner_obj=owner).first()


def build_context(request):
    context = {}

    # Season for stat display (honors the league stat-season cap when set)
    context["stats_season"] = get_stats_display_season_cap()
    context["projection_years"] = [
        context["stats_season"] + 1,
        context["stats_season"],
        context["stats_season"] - 1,
    ]

    # to build the nav. Imported here so this module can load before models finishes.
    from ulmg import drafts

    context["teamnav"] = models.Team.objects.all().order_by("division", "abbreviation")
    context["draftnav"] = drafts.nav_boards()
    context["mlb_roster_size"] = league.mlb_roster_size()
    # Staff see the roster controls on every team page while rosters are staff-only.
    user = request.user
    staff = user.is_authenticated and user.is_staff
    roster_tab = league.roster_tab()
    if roster_tab and league.roster_staff_only():
        roster_tab = staff
        context["show_roster_tools"] = staff
    else:
        context["show_roster_tools"] = False
    context["roster_tab"] = roster_tab
    context["protect_tab"] = league.protect_tab()
    context["live_tab"] = league.live_tab()
    context["wishlist_tab"] = league.wishlist_tab()
    context["season_half"] = league.season_half()
    context["league_season"] = league_season()
    
    # Add previous season for roster eligibility checks
    context["previous_season"] = league.current_season() - 1
    context["fg_qualified_positions"] = FG_QUALIFIED_POSITIONS

    # for search
    queries_without_page = dict(request.GET)
    if queries_without_page.get("page", None):
        del queries_without_page["page"]
    context["q_string"] = "&".join(
        ["%s=%s" % (k, v[-1]) for k, v in queries_without_page.items()]
    )

    context["owner"] = get_owner_for_user(request.user)
    context["my_team"] = get_team_for_owner(context["owner"])

    return context


def write_csv(path, payload):
    with open(path, "w") as csvfile:
        fieldnames = list(payload[0].keys())
        writer = csv.DictWriter(csvfile, fieldnames=fieldnames)
        writer.writeheader()
        for p in payload:
            writer.writerow(p)


FG_PITCHER_POSITIONS = {"SP", "RP", "P"}
FG_QUALIFIED_POSITIONS = ["C", "1B", "2B", "3B", "SS", "LF", "CF", "RF", "DH"]
FG_POSITION_SORT_ORDER = {
    "C": 1,
    "1B": 2,
    "2B": 3,
    "3B": 4,
    "SS": 5,
    "LF": 6,
    "CF": 7,
    "RF": 8,
    "DH": 9,
}


def parse_fg_position1(position1):
    """
    Parse FanGraphs roster position1 into hitter position tokens.
    Returns an empty list for pitcher-only profiles.
    """
    if not position1:
        return []

    positions = []
    seen = set()
    for part in str(position1).strip().split("/"):
        pos = part.strip().upper()
        if not pos or pos in FG_PITCHER_POSITIONS or pos == "TWP" or pos in seen:
            continue
        positions.append(pos)
        seen.add(pos)
    return positions


def format_fg_positions_display(positions):
    """Format parsed FanGraphs positions for display."""
    if not positions:
        return None
    sorted_positions = sorted(
        positions,
        key=lambda pos: (FG_POSITION_SORT_ORDER.get(pos, 99), pos),
    )
    return ", ".join(sorted_positions)


def fg_position1_from_roster(player_data):
    """Extract position1 from a FanGraphs roster resource row."""
    return player_data.get("position1") or player_data.get("position") or ""


def normalize_hand(value):
    """Normalize a roster handedness token to L, R, S, or None."""
    if value is None:
        return None
    token = str(value).strip().upper()
    if not token:
        return None
    if token in ("L", "R", "S"):
        return token
    if token.startswith("L"):
        return "L"
    if token.startswith("R"):
        return "R"
    if token.startswith("S"):
        return "S"
    return None


def hands_from_fg_roster(player_data):
    """
    Extract bats and throws from a FanGraphs roster resource row.
    Pitchers may only have ``handed``; that value maps to throws when throws is absent.
    """
    bats = normalize_hand(player_data.get("bats"))
    throws = normalize_hand(player_data.get("throws")) or normalize_hand(
        player_data.get("handed")
    )
    return {"bats": bats, "throws": throws}


# A pitcher who also has a hitter's season. A handful of plate appearances is still a pitcher.
TWO_WAY_PLATE_APPEARANCES = 100

_IF_TOKENS = {"1B", "2B", "3B", "SS", "IF", "C", "INFIELD", "SHORTSTOP"}
_OF_TOKENS = {"LF", "CF", "RF", "OF", "OUTFIELD"}
_DH_TOKENS = {"DH", "TWP"}
_OF_PRIMARIES = {"LF", "CF", "RF", "OF"}
_IF_PRIMARIES = {"1B", "2B", "3B", "SS", "C", "IF"}


def _position_tokens(upper):
    text = upper.replace("-", "/").replace(",", "/")
    tokens = []
    for part in text.split("/"):
        tokens.extend(part.split())
    return tokens


def two_way_position(primary, plate_appearances):
    """OF-P, IF-P, or DH-P for a pitcher with a hitter's season. None when the batting line is too short."""
    try:
        appearances = int(plate_appearances)
    except (TypeError, ValueError):
        return None
    if appearances < TWO_WAY_PLATE_APPEARANCES:
        return None
    raw = (primary or "").upper()
    if raw in _OF_PRIMARIES:
        return "OF-P"
    if raw in _IF_PRIMARIES:
        return "IF-P"
    return "DH-P"


def promote_two_way_pitchers(player_model=None, card_model=None):
    """
    A pitcher whose latest card has a real batting season hits and pitches.
    An older two-way card does not reclassify a current pitcher.
    """
    player_model = player_model or models.Player
    card_model = card_model or models.Card
    seen = set()
    updated = 0
    cards = card_model.objects.filter(player__position="P").order_by("player_id", "-season")
    for card in cards:
        if card.player_id in seen:
            continue
        seen.add(card.player_id)
        if not card.hitter_rates or not card.pitcher_rates:
            continue
        code = two_way_position(card.primary_position, card.plate_appearances)
        if not code:
            continue
        updated += player_model.objects.filter(pk=card.player_id, position="P").update(position=code)
    return updated


# covered
def normalize_pos(pos):
    """
    Normalize positions to P, C, IF, OF, IF-OF, OF-P, IF-P, or DH-P.
    """
    # Handle None or empty positions
    if not pos or pos is None:
        return "DH"  # Default for unknown positions
    
    # Convert to string and strip whitespace
    pos = str(pos).strip()
    if not pos:
        return "DH"

    upper = pos.upper().strip()

    if upper in ["OF", "OUTFIELD"]:
        return "OF"

    if upper in ['IF', "INFIELD", "SHORTSTOP", "SECOND BASE", "FIRST BASE", "THIRD BASE"]:
        return "IF"

    # A hitter who also pitches keeps both. A pitcher with no hitting side stays a pitcher.
    tokens = _position_tokens(upper)
    if_side = any(token in _IF_TOKENS for token in tokens)
    of_side = any(token in _OF_TOKENS for token in tokens)
    dh_side = any(token in _DH_TOKENS for token in tokens)
    pitcher_side = any(
        "P" in token and token not in _IF_TOKENS and token not in _OF_TOKENS and token != "DH"
        for token in tokens
    )
    if pitcher_side and (if_side or of_side or dh_side):
        if of_side and not if_side:
            return "OF-P"
        if if_side:
            return "IF-P"
        return "DH-P"

    if "P" in upper:
        return "P"

    # Catcher-only.
    if pos.upper() == "C":
        return "C"

    # One of the IF positions.
    if pos.upper() in ["1B", "2B", "3B", "SS"]:
        return "IF"

    # One of the OF positions.
    if pos.upper() in ["RF", "CF", "LF"]:
        return "OF"

    # Catch folks who are more than one OF and maybe some IF.
    if "OF" in pos.upper():
        if "B" in pos.upper() or "SS" in pos.upper():
            return "IF-OF"
        return "OF"

    # If you're left, you're a mix of IF.
    if "B" in pos.upper() or "SS" in pos.upper():
        return "IF"

    # Die if we cannot get a position.
    # This will likely fail to save, as positions are required?
    return "DH"


# covered
def str_to_bool(possible_bool):
    if isinstance(possible_bool, str):
        if possible_bool.lower() in ["y", "yes", "t", "true"]:
            return True
        if possible_bool.lower() in ["n", "no", "f", "false"]:
            return False
    return None


def int_or_none(possible_int):
    if isinstance(possible_int, int):
        return possible_int
    try:
        return to_int(possible_int)
    except:
        pass
    return None


def is_even(possible_int):
    possible_int = int_or_none(possible_int)
    if possible_int:
        if possible_int == 0:
            return True
        if possible_int % 2 == 0:
            return True
    return False


def get_sheet(sheet_id, sheet_range):
    SCOPES = ["https://www.googleapis.com/auth/spreadsheets.readonly"]

    creds = service_account.Credentials.from_service_account_file(
        "credentials.json", scopes=SCOPES
    )
    service = build("sheets", "v4", credentials=creds)
    sheet = service.spreadsheets()

    result = sheet.values().get(spreadsheetId=sheet_id, range=sheet_range).execute()
    values = result.get("values", None)

    if values:
        return [dict(zip(values[0], r)) for r in values[1:]]
    return []


class S3DataManager:
    """
    Utility class for managing FanGraphs data in S3-compatible storage (DigitalOcean Spaces).
    Provides upload/download functionality with local fallback.
    """
    
    def __init__(self):
        self.s3_client = None
        self.bucket_name = getattr(settings, 'AWS_STORAGE_BUCKET_NAME', None)
        self.data_prefix = 'fg-stats/'  # Prefix for all FanGraphs data in bucket
        
        # Initialize S3 client if credentials are available
        try:
            self.s3_client = boto3.client(
                's3',
                endpoint_url=getattr(settings, 'AWS_S3_ENDPOINT_URL', None),
                aws_access_key_id=getattr(settings, 'AWS_ACCESS_KEY_ID', None),
                aws_secret_access_key=getattr(settings, 'AWS_SECRET_ACCESS_KEY', None),
                region_name=getattr(settings, 'AWS_S3_REGION_NAME', 'us-east-1')
            )
            # Test connection
            if self.bucket_name:
                self.s3_client.head_bucket(Bucket=self.bucket_name)
                logger.info(f"S3 connection established to bucket: {self.bucket_name}")
        except (ClientError, NoCredentialsError, Exception) as e:
            logger.warning(f"S3 connection failed: {e}. Will use local files only.")
            self.s3_client = None
    
    def _get_s3_key(self, local_path):
        """Convert local file path to S3 key."""
        # Remove leading 'data/' and prepend our prefix
        if local_path.startswith('data/'):
            local_path = local_path[5:]
        return f"{self.data_prefix}{local_path}"
    
    def upload_file(self, local_path, s3_key=None):
        """
        Upload a local file to S3 with public read access.
        
        Args:
            local_path: Path to local file (e.g., 'data/2025/fg_mlb_bat.json')
            s3_key: Optional custom S3 key, otherwise derived from local_path
        
        Returns:
            bool: True if successful, False otherwise
        """
        if not self.s3_client or not self.bucket_name:
            logger.debug("S3 not configured, skipping upload")
            return False
        
        if s3_key is None:
            s3_key = self._get_s3_key(local_path)
        
        try:
            self.s3_client.upload_file(
                local_path, 
                self.bucket_name, 
                s3_key,
                ExtraArgs={'ACL': 'public-read'}
            )
            logger.info(f"Uploaded {local_path} to s3://{self.bucket_name}/{s3_key} (public read)")
            return True
        except Exception as e:
            logger.error(f"Failed to upload {local_path} to S3: {e}")
            return False
    
    def download_file(self, s3_key, local_path):
        """
        Download a file from S3 to local path.
        
        Args:
            s3_key: S3 object key
            local_path: Where to save the file locally
        
        Returns:
            bool: True if successful, False otherwise
        """
        if not self.s3_client or not self.bucket_name:
            logger.debug("S3 not configured, cannot download")
            return False
        
        try:
            # Ensure local directory exists
            os.makedirs(os.path.dirname(local_path), exist_ok=True)
            
            self.s3_client.download_file(self.bucket_name, s3_key, local_path)
            logger.info(f"Downloaded s3://{self.bucket_name}/{s3_key} to {local_path}")
            return True
        except Exception as e:
            logger.error(f"Failed to download {s3_key} from S3: {e}")
            return False
    
    def file_exists_in_s3(self, s3_key):
        """Check if a file exists in S3."""
        if not self.s3_client or not self.bucket_name:
            return False
        
        try:
            self.s3_client.head_object(Bucket=self.bucket_name, Key=s3_key)
            return True
        except:
            return False
    
    def get_file_content(self, local_path):
        """
        Get file content, trying local file first, then S3.
        
        Args:
            local_path: Path to local file (e.g., 'data/2025/fg_mlb_bat.json')
        
        Returns:
            dict: Parsed JSON content or None if not found
        """
        # Try local file first
        if os.path.exists(local_path):
            try:
                with open(local_path, 'r') as f:
                    return json.load(f)
            except Exception as e:
                logger.error(f"Failed to read local file {local_path}: {e}")
        
        # Try S3 if local file doesn't exist or failed to read
        if self.s3_client and self.bucket_name:
            s3_key = self._get_s3_key(local_path)
            if self.download_file(s3_key, local_path):
                try:
                    with open(local_path, 'r') as f:
                        return json.load(f)
                except Exception as e:
                    logger.error(f"Failed to read downloaded file {local_path}: {e}")
        
        logger.warning(f"Could not find or read file: {local_path}")
        return None
    
    def save_and_upload_json(self, data, local_path):
        """
        Save JSON data to local file and upload to S3.
        
        Args:
            data: Data to save (will be JSON serialized)
            local_path: Local file path to save to
        
        Returns:
            bool: True if local save succeeded (S3 upload is best-effort)
        """
        try:
            # Ensure local directory exists
            os.makedirs(os.path.dirname(local_path), exist_ok=True)
            
            # Save locally
            with open(local_path, 'w') as f:
                json.dump(data, f, indent=2)
            
            logger.info(f"Saved data to {local_path}")
            
            # Upload to S3 (best effort)
            self.upload_file(local_path)
            
            return True
        except Exception as e:
            logger.error(f"Failed to save data to {local_path}: {e}")
            return False


# Global instance for easy access
s3_manager = S3DataManager()