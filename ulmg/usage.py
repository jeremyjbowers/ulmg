# ABOUTME: The ULMG usage ledger: season caps, per-game limits and series rest built from the card season.
# ABOUTME: Games call record_plate_appearance inside their log transaction; it locks, checks and counts.

import copy
import logging
import math
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from fractions import Fraction

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.utils import timezone

from ulmg import models
from ulmg.cards import QUALIFYING_YEARS

logger = logging.getLogger(__name__)

CARD_CLASSIFICATION = "1-mlb"

# Starters: (minimum card-season innings, ULMG starts), highest row first.
# Under the last row a starter gets his real starts only.
STARTER_STARTS_TABLE = [(175, 34), (155, 30), (130, 26), (110, 23), (75, 19), (50, 14)]

# Relievers: (minimum card-season innings, share of those innings), highest row first.
RELIEVER_INNINGS_TABLE = [(70, Fraction(3, 2)), (60, Fraction(5, 4)), (0, Fraction(1))]

UNLIMITED_AT_BATS = 500
UNLIMITED_PLATE_APPEARANCES = 550

GAME_LIMIT_MULTIPLIER = Fraction(5, 4)
START_LIMIT_MIN_INNINGS = 4
START_LIMIT_MAX_INNINGS = 9
RELIEF_LIMIT_MIN_INNINGS = 1
RELIEF_LIMIT_MAX_INNINGS = 3
# A one-inning relief cap runs to 1.2 innings, including the start of the next half inning. Not two.
SINGLE_INNING_FINISH_OUTS = 5
CONVERTED_STARTER_MIN_GS = 5

# A pitcher who starts game n cannot start games n - 3 through n + 3 of that series.
STARTER_REST_GAMES = 3
# A reliever cannot pitch three consecutive games of a series.
RELIEVER_CONSECUTIVE_GAMES = 3
# Nor the day before or after an outing of this many pitches in the same series.
RELIEVER_HEAVY_PITCHES = 30

# Penalty lines: share over a cap.
PLAYOFF_PENALTY_SHARE = Fraction(1, 10)
FREE_AGENT_PENALTY_SHARE = Fraction(1, 5)

# Swingman designations the half plan (#162) passes to set_swingman_designation.
ROTATION = "rotation"
BULLPEN = "bullpen"
DESIGNATIONS = (ROTATION, BULLPEN)

# Eligibility, not a cap. check_pitcher reports it, and an override does not waive it.
STARTS_ONLY = "starts_only"


class UsageViolation(Exception):
    """Raised by record_plate_appearance when the action would cross a cap."""

    def __init__(self, check):
        super().__init__(check.reason)
        self.check = check


@dataclass
class UsageCheck:
    """
    Whether an action is legal, why not if it isn't, and what is left.
    remaining holds plate_appearances, starts, season_outs and game_outs as
    they apply; None means unlimited. overrides are the commissioner
    overrides this action needs.
    """

    legal: bool
    reason: str = None
    remaining: dict = field(default_factory=dict)
    overrides: list = field(default_factory=list)

    @property
    def override(self):
        return self.overrides[0] if self.overrides else None


@dataclass
class PlayRecord:
    batter_appearance: object
    pitcher_appearance: object
    allowance_outs: int = 0


# Card-season numbers


def innings_to_outs(value):
    """FanGraphs innings, written 174.2 for 174 and two thirds, as outs."""
    if value in (None, ""):
        return 0
    try:
        innings = Decimal(str(value))
    except InvalidOperation:
        return 0
    whole = int(innings)
    thirds = int(((innings - whole) * 10).to_integral_value())
    return whole * 3 + thirds


def outs_to_innings(outs):
    """Outs written as innings, 524 as 174.2."""
    if outs is None:
        return None
    return f"{outs // 3}.{outs % 3}"


def _count(stats, key):
    try:
        return int(stats.get(key) or 0)
    except (TypeError, ValueError):
        return 0


def card_stats(player, season):
    """The (hit_stats, pitch_stats) of a ULMG season's card: the previous MLB season's 1-mlb row."""
    row = models.PlayerStatSeason.objects.filter(
        player=player,
        season=season - 1,
        classification=CARD_CLASSIFICATION,
        is_career=False,
    ).first()
    if not row:
        return {}, {}
    return row.hit_stats or {}, row.pitch_stats or {}


def starter_starts_cap(outs, real_starts):
    for min_innings, starts in STARTER_STARTS_TABLE:
        if outs >= min_innings * 3:
            return max(real_starts, starts)
    return real_starts


def reliever_innings_cap(outs):
    """A reliever's season cap in outs, rounded down to a whole out."""
    for min_innings, share in RELIEVER_INNINGS_TABLE:
        if outs >= min_innings * 3:
            return math.floor(share * outs)
    return outs


def game_limit_outs(innings_outs, appearances, min_innings, max_innings):
    """ceil(1.25 x innings per appearance), clamped, in outs. No appearances gets the floor."""
    if appearances <= 0:
        return min_innings * 3
    innings = math.ceil(GAME_LIMIT_MULTIPLIER * Fraction(innings_outs, 3) / appearances)
    return max(min_innings, min(max_innings, innings)) * 3


def card_stats_by_player(players, season):
    """card_stats for many players in one query, as {player id: (hit_stats, pitch_stats)}."""
    stats = {player.id: ({}, {}) for player in players}
    rows = models.PlayerStatSeason.objects.filter(
        player__in=[player.id for player in players],
        season=season - 1,
        classification=CARD_CLASSIFICATION,
        is_career=False,
    )
    for row in rows:
        stats[row.player_id] = (row.hit_stats or {}, row.pitch_stats or {})
    return stats


def _relief_rule_on(card_season):
    """The starter relief rule is on, and card_season is the MLB season it names."""
    from ulmg import league

    on, year = league.starter_relief()
    return on and card_season == year


def _relief_appearance(pitch):
    """
    A relief appearance, including one that recorded no outs.
    Relief-IP counts when the games line does not show the appearance on its own.
    """
    pitch = pitch or {}
    starts = _count(pitch, "gs")
    if _count(pitch, "g") > starts:
        return True
    return innings_to_outs(pitch.get("relief_minusip")) > 0


def _window_rows(players, card_season):
    """
    1-mlb season lines in the QUALIFYING_YEARS MLB seasons ending at card_season.
    The same rows hitter position qualification reads. Career totals are not a season.
    """
    ids = []
    for player in players:
        pid = player if isinstance(player, int) else getattr(player, "id", None)
        if pid:
            ids.append(pid)
    if not ids or card_season is None:
        return {}
    start = card_season - QUALIFYING_YEARS + 1
    grouped = {}
    rows = models.PlayerStatSeason.objects.filter(
        player_id__in=ids,
        classification=CARD_CLASSIFICATION,
        is_career=False,
        season__gte=start,
        season__lte=card_season,
    )
    for row in rows:
        grouped.setdefault(row.player_id, []).append(row)
    return grouped


def _relieved(rows):
    return any(_relief_appearance(row.pitch_stats) for row in rows)


def relieved_in_window(player, card_season):
    """Whether he has a relief appearance in the qualifying window ending at card_season."""
    return _relieved(_window_rows([player], card_season).get(player.id, []))


def relieved_by_player(players, card_season):
    """{player id: bool} for a relief appearance in the qualifying window."""
    grouped = _window_rows(players, card_season)
    return {player.id: _relieved(grouped.get(player.id, [])) for player in players if getattr(player, "id", None)}


def _card_line(rows, card_season):
    """The card season's (hit_stats, pitch_stats) from window rows already loaded."""
    for row in rows:
        if row.season == card_season:
            return row.hit_stats or {}, row.pitch_stats or {}
    return {}, {}


def _card_pitch(rows, card_season):
    return _card_line(rows, card_season)[1]


def pure_starter_ids(players, card_season):
    """
    Starters with no relief appearance in the qualifying window.
    The starter relief rule's switch is not consulted. This is the set the
    rule blocks while it is on for card_season.
    """
    grouped = _window_rows(players, card_season)
    found = set()
    for player in players:
        rows = grouped.get(player.id, [])
        if _count(_card_pitch(rows, card_season), "gs") > 0 and not _relieved(rows):
            found.add(player.id)
    return found


def pure_starter_reason(player, card_season):
    """Why he is not a pure starter, or None when he is one."""
    rows = _window_rows([player], card_season).get(player.id, [])
    pitch = _card_pitch(rows, card_season)
    if _count(pitch, "gs") <= 0:
        return f"{player.name} did not start, so he cannot be the MIRP."
    if _relieved(rows):
        return (
            f"{player.name} has pitched in relief in the last {QUALIFYING_YEARS} years, "
            "so he cannot be the MIRP."
        )
    return None


def starts_only_ids(players, card_season):
    """
    Starters with no relief appearance in the qualifying window, while the
    starter relief rule is on for card_season. Anyone else is not in the set.
    """
    if not _relief_rule_on(card_season):
        return set()
    return pure_starter_ids(players, card_season)


def role_badges(players, card_season, *, season, halves, extra_mirp_id=None, extra_half=None):
    """
    half → {player id: s, r, or sr}.

    s may only start. r did not start. sr started and may also relieve.
    The block is the one the bullpen uses: starts_only_ids, except that
    half's starter MIRP. extra_mirp_id is a MIRP the bullpen page is
    showing before the save, and it counts only for extra_half.
    With the rule off, or for another card year, no one is s.
    """
    players = [player for player in players if getattr(player, "id", None)]
    blocked = starts_only_ids(players, card_season)
    grouped = _window_rows(players, card_season)
    starts = {
        player.id: _count(_card_pitch(grouped.get(player.id, []), card_season), "gs")
        for player in players
    }
    badges = {}
    for half in halves:
        excused = set(starter_mirp_ids(season, half)) if blocked else set()
        if blocked and extra_mirp_id and half == extra_half:
            excused.add(extra_mirp_id)
        held = blocked - excused
        half_badges = {}
        for player in players:
            if starts[player.id] <= 0:
                half_badges[player.id] = "r"
            elif player.id in held:
                half_badges[player.id] = "s"
            else:
                half_badges[player.id] = "sr"
        badges[half] = half_badges
    return badges


def starter_mirp_ids(season, half):
    """Player ids named as a half's starter MIRP, on any team's saved plan."""
    if not season or half is None:
        return set()
    return set(
        models.HalfPlan.objects.filter(
            season=season, half=half, starter_mirp__isnull=False
        ).values_list("starter_mirp_id", flat=True)
    )


def _designated_starter_mirp_ids(season, player_ids):
    """Which of these players is some half's starter MIRP in this ULMG season."""
    ids = [player_id for player_id in player_ids if player_id]
    if not ids:
        return set()
    return set(
        models.HalfPlan.objects.filter(
            season=season, starter_mirp_id__in=ids
        ).values_list("starter_mirp_id", flat=True)
    )


def _started_without_relief(counter):
    """He started in the card season and has no relief appearance in the qualifying window."""
    card_season = counter.season - 1
    rows = _window_rows([counter.player], card_season).get(counter.player.id, [])
    return _count(_card_pitch(rows, card_season), "gs") > 0 and not _relieved(rows)


def card_caps(player, season):
    """The UsageCounter cap fields for a player's ULMG season, from his card season."""
    card_season = season - 1
    on = _relief_rule_on(card_season)
    if on:
        # One read of the window. The card season's line is in it, so this
        # stands in for the single-season read the caps used to make.
        # The half's starter MIRP has not relieved. Once he may, his caps are
        # the same as a starter who has: real innings once he starts, and the
        # reliever table while he is used only in relief.
        rows = _window_rows([player], card_season).get(player.id, [])
        hit, pitch = _card_line(rows, card_season)
        relieved = _relieved(rows)
        if (
            not relieved
            and _count(pitch, "gs") > 0
            and player.id in _designated_starter_mirp_ids(season, [player.id])
        ):
            relieved = True
    else:
        hit, pitch = card_stats(player, season)
        relieved = None
    return caps_from_stats(hit, pitch, card_season=card_season, relief_rule=on, relieved=relieved)


def caps_from_stats(hit, pitch, *, card_season=None, relief_rule=None, relieved=None):
    """The UsageCounter cap fields from a card season's (hit_stats, pitch_stats)."""

    outs = innings_to_outs(pitch.get("ip"))
    starts = _count(pitch, "gs")
    relief_appearances = max(_count(pitch, "g") - starts, 0)
    # FanGraphs Relief-IP, stored as relief_minusip. The outing limit uses
    # the outs he recorded in relief. Eligibility counts the appearance
    # even when those outs are zero.
    relief_outs = innings_to_outs(pitch.get("relief_minusip"))

    start_limit = game_limit_outs(
        innings_to_outs(pitch.get("start_minusip")),
        starts,
        START_LIMIT_MIN_INNINGS,
        START_LIMIT_MAX_INNINGS,
    )
    if starts >= CONVERTED_STARTER_MIN_GS:
        relief_limit = start_limit
    else:
        relief_limit = game_limit_outs(
            relief_outs,
            relief_appearances,
            RELIEF_LIMIT_MIN_INNINGS,
            RELIEF_LIMIT_MAX_INNINGS,
        )

    # While the starter relief rule is on for this card season, no relief
    # appearance in the qualifying window means he may only start. A caller
    # that has the player passes relieved from that window; a lone line counts
    # a relief appearance on that line, including one with no outs. Otherwise
    # a starter with no relief appearances has no innings cap and may still
    # relieve. A starter who did both is capped at his combined innings, and
    # at the reliever table while confined to relief before any start. A
    # pitcher who did not start keeps the reliever table.
    confined_cap = None
    if relief_rule is None:
        relief_rule = card_season is not None and _relief_rule_on(card_season)
    if relief_rule:
        if relieved is None:
            relieved = _relief_appearance(pitch)
        no_relief = not relieved
    else:
        no_relief = not relief_appearances
    if starts and no_relief:
        innings_cap = None
    elif starts:
        innings_cap = outs
        confined_cap = reliever_innings_cap(outs)
    else:
        innings_cap = reliever_innings_cap(outs)

    at_bats = _count(hit, "ab")
    if hit.get("pa") is not None:
        plate_appearances = _count(hit, "pa")
    else:
        plate_appearances = at_bats + sum(_count(hit, k) for k in ("bb", "hbp", "sf", "sh"))
    if at_bats >= UNLIMITED_AT_BATS or plate_appearances >= UNLIMITED_PLATE_APPEARANCES:
        plate_appearances_cap = None
    else:
        plate_appearances_cap = plate_appearances

    return {
        "starts_cap": starter_starts_cap(outs, starts) if starts else 0,
        "innings_cap_outs": innings_cap,
        "confined_innings_cap_outs": confined_cap,
        "plate_appearances_cap": plate_appearances_cap,
        "start_limit_outs": start_limit,
        "relief_limit_outs": relief_limit,
    }


# Counters


def counter_for(player, season):
    """The player's counter for a ULMG season, created with his caps if it doesn't exist."""
    counter = models.UsageCounter.objects.filter(player=player, season=season).first()
    if counter:
        return counter
    counter, _ = models.UsageCounter.objects.get_or_create(
        player=player, season=season, defaults=card_caps(player, season)
    )
    return counter


def _locked_counter(player, season):
    counter_for(player, season)
    return models.UsageCounter.objects.select_for_update().get(player=player, season=season)


def _current_counter(player, season):
    """The live counter, or an unsaved one at zero usage, so reads never write."""
    counter = models.UsageCounter.objects.filter(player=player, season=season).first()
    if counter:
        return counter
    return models.UsageCounter(player=player, season=season, **card_caps(player, season))


def refresh_caps(player, season):
    """Recompute a counter's caps from the card season after a data fix. Usage is kept."""
    with transaction.atomic():
        counter = _locked_counter(player, season)
        for name, value in card_caps(player, season).items():
            setattr(counter, name, value)
        counter.save()
    return counter


def season_innings_cap(counter):
    """
    The season innings cap in outs, None when he has no innings cap.
    A swingman gets the reliever bonus only while confined to relief and
    before any start.
    """
    if (
        counter.confined_innings_cap_outs is not None
        and counter.confined_to_relief
        and counter.starts == 0
    ):
        return counter.confined_innings_cap_outs
    return counter.innings_cap_outs


def set_swingman_designation(player, season, designation):
    """
    The half plan (#162) calls this for a swingman: ROTATION when he is
    listed in the half's rotation, BULLPEN when he is listed only in the
    bullpen. A counter starts in the rotation until told otherwise.
    """
    if designation not in DESIGNATIONS:
        raise ValueError(f"Designation must be one of {DESIGNATIONS}, not {designation!r}.")
    with transaction.atomic():
        counter = _locked_counter(player, season)
        counter.confined_to_relief = designation == BULLPEN
        counter.save(update_fields=["confined_to_relief", "last_modified"])
    return counter


def _remaining(cap, used):
    if cap is None:
        return None
    return max(cap - used, 0)


def ids_with_plate_appearances_left(player_ids, season):
    """
    Players in player_ids who have used at least one plate appearance this
    season and still have one left. No counter means he has not played. A
    cap of None is unlimited. Using part of a cap is not using all of it.
    """
    if not player_ids:
        return set()
    kept = set()
    rows = models.UsageCounter.objects.filter(
        player_id__in=list(player_ids),
        season=season,
        plate_appearances__gt=0,
    ).values_list("player_id", "plate_appearances", "plate_appearances_cap")
    for player_id, used, cap in rows:
        if cap is None or used < cap:
            kept.add(player_id)
    return kept


def _season(game):
    return game.series.slot.season


def _approved_overrides(player, game):
    return {
        o.cap: o
        for o in models.UsageOverride.objects.filter(
            player=player, game=game, approved_by__isnull=False
        )
    }


def _series_appearances(player, game):
    """The player's appearances in the other games of this game's series, played in any order."""
    return list(
        models.UsageAppearance.objects.filter(player=player, game__series_id=game.series_id)
        .exclude(game_id=game.id)
        .select_related("game__series__slot")
    )


def _pitched(appearance):
    return appearance.started or appearance.batters_faced > 0


class LedgerReads:
    """
    The ledger rows one game action or plan save reads, loaded once and
    kept until forget(). Players passed to preload() are read together, a
    query per kind of row; anyone else is read on first use. Reads never
    write, and they belong to one action only: the action calls forget()
    after it writes to the ledger, and record_plate_appearance always locks
    and checks fresh rows, so the rules are enforced on the live ledger.
    """

    def __init__(self, season):
        self.season = season
        self._wanted = {}
        self.forget()

    def for_game(self, game):
        """These reads, after checking they are for the game's season."""
        if _season(game) != self.season:
            raise ValueError(f"These ledger reads are for {self.season}, not {_season(game)}.")
        return self

    def forget(self):
        self._counters = {}
        self._made_starts = {}
        self._overrides = {}
        self._appearances = {}
        self._series_appearances = {}
        self._starter_relief_rule = None
        self._starter_mirp_ids = {}

    def starter_relief_rule(self):
        """Whether this season's card year is the one the starter relief rule names, and the rule is on."""
        if self._starter_relief_rule is None:
            self._starter_relief_rule = _relief_rule_on(self.season - 1)
        return self._starter_relief_rule

    def starter_mirp_ids(self, half):
        """Players named as this half's starter MIRP, loaded once for the half."""
        cached = self._starter_mirp_ids.get(half)
        if cached is None:
            cached = starter_mirp_ids(self.season, half)
            self._starter_mirp_ids[half] = cached
        return cached

    def preload(self, players):
        for player in players:
            self._wanted[player.id] = player
        self.starter_relief_rule()

    def _batch(self, player, loaded):
        """The player plus every preloaded player not yet in loaded."""
        batch = {pid: p for pid, p in self._wanted.items() if pid not in loaded}
        batch[player.id] = player
        return batch

    def counter(self, player):
        """As _current_counter: the live counter, or an unsaved one at zero usage with his caps."""
        if player.id not in self._counters:
            batch = self._batch(player, self._counters)
            found = {
                c.player_id: c
                for c in models.UsageCounter.objects.filter(player__in=list(batch), season=self.season)
            }
            missing = [p for pid, p in batch.items() if pid not in found]
            rule_on = self.starter_relief_rule()
            relieved = {}
            if missing and rule_on:
                # The window read also carries the card season's line.
                grouped = _window_rows(missing, self.season - 1)
                stats = {}
                pure_ids = []
                for missing_player in missing:
                    rows = grouped.get(missing_player.id, [])
                    line = _card_line(rows, self.season - 1)
                    stats[missing_player.id] = line
                    relieved[missing_player.id] = _relieved(rows)
                    if not relieved[missing_player.id] and _count(line[1], "gs") > 0:
                        pure_ids.append(missing_player.id)
                for player_id in _designated_starter_mirp_ids(self.season, pure_ids):
                    relieved[player_id] = True
            else:
                stats = card_stats_by_player(missing, self.season) if missing else {}
            for pid, p in batch.items():
                counter = found.get(pid)
                if counter is None:
                    counter = models.UsageCounter(
                        player=p,
                        season=self.season,
                        **caps_from_stats(
                            *stats[pid],
                            card_season=self.season - 1,
                            relief_rule=rule_on,
                            relieved=relieved.get(pid) if rule_on else None,
                        ),
                    )
                else:
                    counter.player = p
                self._counters[pid] = counter
        return self._counters[player.id]

    def made_starts(self, player):
        """The games he has started this season."""
        if player.id not in self._made_starts:
            batch = self._batch(player, self._made_starts)
            for pid in batch:
                self._made_starts[pid] = []
            rows = models.UsageAppearance.objects.filter(
                player__in=list(batch),
                game__series__slot__season=self.season,
                game__exhibition=False,
                started=True,
            ).select_related("game__series__slot")
            for row in rows:
                self._made_starts[row.player_id].append(row.game)
        return self._made_starts[player.id]

    def _game_rows(self, cache, key, player, query):
        rows = cache.setdefault(key, {})
        if player.id not in rows:
            batch = self._batch(player, rows)
            for pid in batch:
                rows[pid] = []
            for row in query(list(batch)):
                rows[row.player_id].append(row)
        return rows[player.id]

    def approved_overrides(self, player, game):
        """As _approved_overrides."""
        rows = self._game_rows(
            self._overrides,
            game.id,
            player,
            lambda ids: models.UsageOverride.objects.filter(player__in=ids, game=game, approved_by__isnull=False),
        )
        return {o.cap: o for o in rows}

    def appearance(self, player, game):
        """As _appearance."""
        rows = self._game_rows(
            self._appearances,
            game.id,
            player,
            lambda ids: models.UsageAppearance.objects.filter(player__in=ids, game=game),
        )
        return rows[0] if rows else None

    def series_appearances(self, player, game):
        """As _series_appearances."""
        return list(
            self._game_rows(
                self._series_appearances,
                game.id,
                player,
                lambda ids: models.UsageAppearance.objects.filter(player__in=ids, game__series_id=game.series_id)
                .exclude(game_id=game.id)
                .select_related("game__series__slot"),
            )
        )


# Rest


def starter_rest_problem(player, game, other_start_games):
    """Why he can't start this game given his starts in other games of the series, or None."""
    n = game.game_number
    for other in sorted(other_start_games, key=lambda g: g.day):
        if other.series_id == game.series_id and abs(other.game_number - n) <= STARTER_REST_GAMES:
            return (
                f"{player.name} has not had rest to start game {n}: "
                f"he starts game {other.game_number} of this series."
            )
    return None


def reliever_rest_problem(player, game, series_appearances):
    """Why he can't pitch in relief in this game given his outings in the series, or None."""
    n = game.game_number
    outings = {a.game.game_number: a for a in series_appearances if _pitched(a)}
    games_pitched = set(outings) | {n}
    for first in range(n - RELIEVER_CONSECUTIVE_GAMES + 1, n + 1):
        run = range(first, first + RELIEVER_CONSECUTIVE_GAMES)
        if all(g in games_pitched for g in run):
            return (
                f"{player.name} cannot pitch game {n}: games {run[0]}-{run[-1]} of this series "
                f"would be {RELIEVER_CONSECUTIVE_GAMES} consecutive games for him."
            )
    for adjacent in (n - 1, n + 1):
        outing = outings.get(adjacent)
        if outing and outing.pitches >= RELIEVER_HEAVY_PITCHES:
            return (
                f"{player.name} cannot pitch game {n}: he threw {outing.pitches} pitches "
                f"in game {adjacent} of this series."
            )
    return None


# Checks


def _batter_check(counter, overrides):
    cap = counter.plate_appearances_cap
    remaining = {"plate_appearances": _remaining(cap, counter.plate_appearances)}
    if cap is not None and counter.plate_appearances >= cap:
        override = overrides.get(models.UsageOverride.PLATE_APPEARANCES)
        if not override:
            return UsageCheck(
                False,
                f"{counter.player.name} has used all {cap} of his plate appearances for {counter.season}.",
                remaining,
            )
        return UsageCheck(True, None, remaining, [override])
    return UsageCheck(True, None, remaining)


def _outing_limit(counter, starting, single_inning_finish):
    """
    Outs he may record in this outing. While the game says this is a
    single-inning reliever's outing, a one-inning cap runs to 1.2, including
    the start of the next half inning, and not a second full inning. A
    longer cap, and any other reliever, is left alone.
    """
    if starting:
        return counter.start_limit_outs
    limit = counter.relief_limit_outs
    if single_inning_finish and limit == RELIEF_LIMIT_MIN_INNINGS * 3:
        return SINGLE_INNING_FINISH_OUTS
    return limit


def _mirp_exempt(player, game, reads):
    """Whether a saved half plan names him as this game's half's starter MIRP."""
    slot = game.series.slot
    if reads is not None:
        return player.id in reads.starter_mirp_ids(slot.half)
    return player.id in starter_mirp_ids(slot.season, slot.half)


def _pitcher_check(
    counter, game, starting, overrides, appearance, series_appearances,
    single_inning_finish=False, starter_relief_rule=None, *, reads=None,
):
    name = counter.player.name
    if appearance is not None and _pitched(appearance):
        starting = appearance.started
    new_start = starting and not (appearance is not None and appearance.started)
    confined = season_innings_cap(counter) != counter.innings_cap_outs

    season_cap = season_innings_cap(counter)
    game_limit = _outing_limit(counter, starting, single_inning_finish)
    game_outs = appearance.outs if appearance else 0
    remaining = {
        "starts": _remaining(counter.starts_cap, counter.starts),
        "season_outs": _remaining(season_cap, counter.outs),
        "game_outs": max(game_limit - game_outs, 0),
    }

    problems = []
    if new_start:
        if counter.starts >= counter.starts_cap:
            problems.append(
                (
                    models.UsageOverride.STARTS,
                    f"{name} has made {counter.starts} of his {counter.starts_cap} starts for {counter.season}.",
                )
            )
        other_starts = [a.game for a in series_appearances if a.started]
        rest = starter_rest_problem(counter.player, game, other_starts)
        if rest:
            problems.append((models.UsageOverride.REST, rest))
        if confined and counter.outs >= counter.innings_cap_outs:
            problems.append(
                (
                    models.UsageOverride.SEASON_INNINGS,
                    f"A start would end {name}'s relief confinement, and he has already pitched "
                    f"{outs_to_innings(counter.outs)} of his {outs_to_innings(counter.innings_cap_outs)} actual innings.",
                )
            )
    elif not starting:
        if starter_relief_rule is None:
            starter_relief_rule = _relief_rule_on(counter.season - 1)
        # The half's one starter MIRP may relieve. Every other starter with no
        # relief appearance in the window may only start.
        if (
            starter_relief_rule
            and _started_without_relief(counter)
            and not _mirp_exempt(counter.player, game, reads)
        ):
            problems.append(
                (
                    STARTS_ONLY,
                    f"{name} has not pitched in relief in the last {QUALIFYING_YEARS} years, so he can only start.",
                )
            )
        rest = reliever_rest_problem(counter.player, game, series_appearances)
        if rest:
            problems.append((models.UsageOverride.REST, rest))

    if season_cap is not None and counter.outs >= season_cap:
        problems.append(
            (
                models.UsageOverride.SEASON_INNINGS,
                f"{name} has no innings left this season: he has pitched "
                f"{outs_to_innings(counter.outs)} of {outs_to_innings(season_cap)}.",
            )
        )
    if game_outs >= game_limit:
        problems.append(
            (
                models.UsageOverride.GAME_INNINGS,
                f"{name} has reached his limit of {outs_to_innings(game_limit)} innings for this outing.",
            )
        )

    unresolved = [reason for cap, reason in problems if cap not in overrides]
    if unresolved:
        return UsageCheck(False, " ".join(unresolved), remaining)
    needed = []
    for cap, _ in problems:
        if overrides[cap] not in needed:
            needed.append(overrides[cap])
    return UsageCheck(True, None, remaining, needed)


def _appearance(player, game):
    return models.UsageAppearance.objects.filter(player=player, game=game).first()


def _with_exhibition(counter, appearance):
    """A copy of the season counter plus this exhibition's appearance. Nothing is saved."""
    shadow = copy.copy(counter)
    if appearance is None:
        return shadow
    shadow.plate_appearances = counter.plate_appearances + appearance.plate_appearances
    shadow.at_bats = counter.at_bats + appearance.at_bats
    shadow.outs = counter.outs + appearance.outs
    shadow.starts = counter.starts + (1 if appearance.started else 0)
    return shadow


def _for_exhibition(counter, game, appearance):
    """The counter a check reads. An exhibition adds this game on top of the season, unsaved."""
    if not game.exhibition:
        return counter
    return _with_exhibition(counter, appearance)


def check_batter(player, game, reads=None):
    """
    Before seating a batter and before each of his plate appearances:
    remaining, legal, and why not. reads, a LedgerReads for this action,
    saves reading the same rows again.
    """
    if reads is not None:
        reads = reads.for_game(game)
        counter = reads.counter(player)
        overrides = reads.approved_overrides(player, game)
        appearance = reads.appearance(player, game)
    else:
        counter = _current_counter(player, _season(game))
        overrides = _approved_overrides(player, game)
        appearance = _appearance(player, game)
    return _batter_check(_for_exhibition(counter, game, appearance), overrides)


def check_pitcher(player, game, starting=False, reads=None, *, single_inning_finish=False):
    """
    Before seating a pitcher and before each batter he faces. starting says
    he would be this game's starting pitcher; once he has pitched in the
    game his appearance decides. Covers starts, season innings, this
    outing's limit and series rest. single_inning_finish is true while a
    single-inning reliever is the man on the mound, so his one-inning cap
    runs to 1.2, including the start of the next half inning. reads, a
    LedgerReads for this action, saves reading the same rows again.
    """
    if reads is not None:
        reads = reads.for_game(game)
        counter = reads.counter(player)
        overrides = reads.approved_overrides(player, game)
        appearance = reads.appearance(player, game)
        series = reads.series_appearances(player, game)
    else:
        counter = _current_counter(player, _season(game))
        overrides = _approved_overrides(player, game)
        appearance = _appearance(player, game)
        series = _series_appearances(player, game)
    return _pitcher_check(
        _for_exhibition(counter, game, appearance),
        game,
        starting,
        overrides,
        appearance,
        series,
        single_inning_finish,
        None if reads is None else reads.starter_relief_rule(),
        reads=reads,
    )


def check_planned_start(player, game, planned_starts, reads=None):
    """
    Check a start the half plan (#162) wants without using it up.
    planned_starts are the plan's unplayed starts for him this season; this
    game is counted once whether or not it is among them. Legal when he is
    rested against his starts made and planned in this game's series, and
    starts made plus starts planned fit his cap. reads, a LedgerReads for
    this plan save, saves reading his counter and starts again for each day.
    """
    if reads is not None:
        reads = reads.for_game(game)
        counter = reads.counter(player)
        made = list(reads.made_starts(player))
    else:
        counter = _current_counter(player, _season(game))
        made = [a.game for a in models.UsageAppearance.objects.filter(
            player=player, game__series__slot__season=counter.season, game__exhibition=False, started=True
        ).select_related("game__series__slot")]
    made_ids = {g.id for g in made}
    planned = {g.id: g for g in planned_starts if g.id not in made_ids}
    planned[game.id] = game

    remaining = {"starts": _remaining(counter.starts_cap, counter.starts)}
    problems = []
    if counter.starts + len(planned) > counter.starts_cap:
        problems.append(
            f"{player.name} has made {counter.starts} starts and has {len(planned)} planned; "
            f"his cap is {counter.starts_cap} starts."
        )
    others = [g for g in made + list(planned.values()) if g.id != game.id]
    rest = starter_rest_problem(player, game, others)
    if rest:
        problems.append(rest)
    if problems:
        return UsageCheck(False, " ".join(problems), remaining)
    return UsageCheck(True, None, remaining)


# Recording


def record_plate_appearance(
    game, batter, pitcher, *, at_bat, outs, pitches=0, pitcher_starting=False, single_inning_finish=False
):
    """
    The one entry point a game calls as it appends to its log, inside the
    log's transaction. Locks both players' counters, checks the batter and
    the pitcher, and counts one plate appearance and the outs it recorded.
    Raises UsageViolation, with nothing counted, when either player is past
    a cap. A play that starts with an out left may record more outs than
    remain; the extra outs are kept as allowance_outs. single_inning_finish
    lets a single-inning reliever record a 4th and 5th out, 1.2 innings,
    including after the half inning he started has ended, and not a 6th.
    An exhibition checks the season counter plus this game, and writes the
    appearance only. The season counter stays as it is.

    Pass batter=None for outs recorded on the bases during a plate
    appearance (a caught stealing): those count for the pitcher with no
    check, since he was legal when the plate appearance began.
    """
    if outs < 0 or outs > 3:
        raise ValueError(f"A play records 0 to 3 outs, not {outs}.")
    if batter is None and at_bat:
        raise ValueError("Outs on the bases have no batter and no at-bat.")
    season = _season(game)

    with transaction.atomic():
        players = sorted([p for p in (batter, pitcher) if p is not None], key=lambda p: p.id)
        # An exhibition never creates or changes a season counter. The check reads a copy.
        counting = not game.exhibition
        stored = {
            p.id: _locked_counter(p, season) if counting else _current_counter(p, season)
            for p in players
        }
        pitcher_stored = stored[pitcher.id]
        pitcher_overrides = _approved_overrides(pitcher, game)
        pitcher_appearance = _appearance(pitcher, game)
        pitcher_counter = _for_exhibition(pitcher_stored, game, pitcher_appearance)

        batter_record = None
        if batter is not None:
            batter_stored = stored[batter.id]
            batter_counter = _for_exhibition(batter_stored, game, _appearance(batter, game))
            batter_check = _batter_check(batter_counter, _approved_overrides(batter, game))
            if not batter_check.legal:
                raise UsageViolation(batter_check)
            pitcher_check = _pitcher_check(
                pitcher_counter,
                game,
                pitcher_starting,
                pitcher_overrides,
                pitcher_appearance,
                _series_appearances(pitcher, game),
                single_inning_finish,
            )
            if not pitcher_check.legal:
                raise UsageViolation(pitcher_check)

            if counting:
                batter_stored.plate_appearances += 1
                batter_stored.at_bats += 1 if at_bat else 0
                batter_stored.save()
            batter_record, _ = models.UsageAppearance.objects.get_or_create(player=batter, game=game)
            batter_record.plate_appearances += 1
            batter_record.at_bats += 1 if at_bat else 0
            batter_record.save()
            if counting:
                for override in batter_check.overrides:
                    override.plate_appearances_used += 1
                    override.save()
            used_overrides = pitcher_check.overrides
        else:
            used_overrides = []

        if pitcher_appearance is None:
            pitcher_appearance = models.UsageAppearance.objects.create(player=pitcher, game=game)
        if pitcher_starting and not _pitched(pitcher_appearance):
            pitcher_appearance.started = True
            if counting:
                pitcher_stored.starts += 1
            else:
                pitcher_counter.starts += 1

        rooms = []
        season_cap = season_innings_cap(pitcher_counter)
        if season_cap is not None and models.UsageOverride.SEASON_INNINGS not in pitcher_overrides:
            rooms.append(season_cap - pitcher_counter.outs)
        game_limit = _outing_limit(pitcher_counter, pitcher_appearance.started, single_inning_finish)
        if models.UsageOverride.GAME_INNINGS not in pitcher_overrides:
            rooms.append(game_limit - pitcher_appearance.outs)
        allowance = max(outs - max(min(rooms), 0), 0) if rooms else 0

        if counting:
            pitcher_stored.outs += outs
            pitcher_stored.save()
        pitcher_appearance.outs += outs
        pitcher_appearance.pitches += pitches
        pitcher_appearance.allowance_outs += allowance
        if batter is not None:
            pitcher_appearance.batters_faced += 1
        pitcher_appearance.save()

        if counting:
            for override in used_overrides:
                if override.cap in (models.UsageOverride.SEASON_INNINGS, models.UsageOverride.GAME_INNINGS):
                    override.outs_used += outs
                if override.cap == models.UsageOverride.STARTS and pitcher_starting:
                    override.starts_used += 1
                override.save()

    return PlayRecord(batter_record, pitcher_appearance, allowance)


# Commissioner overrides and paused games


def _validate_cap(cap):
    if cap not in dict(models.UsageOverride.CAP_CHOICES):
        raise ValueError(f"Unknown usage cap {cap!r}.")


def request_override(user, player, game, cap, reason):
    """An owner asks, from a paused game, for one player past one cap in that game."""
    _validate_cap(cap)
    override, created = models.UsageOverride.objects.get_or_create(
        player=player,
        game=game,
        cap=cap,
        defaults={"requested_by": user, "request_reason": reason},
    )
    return override


def grant_override(user, player, game, cap, reason):
    """
    The commissioner (a superuser) approves one player past one cap or
    per-game limit in one game. Anyone else is refused.
    """
    if not user.is_superuser:
        raise PermissionDenied("Only the commissioner can grant a usage override.")
    _validate_cap(cap)
    with transaction.atomic():
        override, _ = models.UsageOverride.objects.select_for_update().get_or_create(
            player=player, game=game, cap=cap
        )
        override.approved_by = user
        override.approved_at = timezone.now()
        override.reason = reason
        override.save()
    logger.info(
        "Usage override approved by %s: %s past %s in %s. Reason: %s",
        user.username,
        player.name,
        override.get_cap_display(),
        game,
        reason,
    )
    return override


def legal_pitchers(game, pitchers):
    """The pitchers who could face the next batter in this game."""
    return [p for p in pitchers if check_pitcher(p, game).legal]


def pause_if_no_legal_pitcher(game, team, pitchers):
    """
    Pause the game for the commissioner when none of a side's pitchers is
    legal. Returns the open pause, or None when the side has a pitcher.
    """
    if legal_pitchers(game, pitchers):
        return None
    reason = " ".join(check_pitcher(p, game).reason for p in pitchers)
    pause, _ = models.UsagePause.objects.get_or_create(
        game=game, team=team, resolved_at=None, defaults={"reason": reason}
    )
    logger.warning(
        "%s has no legal pitcher in %s; the game is paused for the commissioner. %s",
        team.abbreviation,
        game,
        reason,
    )
    return pause


def resume_if_legal(pause, pitchers):
    """Close the pause once a roster move or an override gives the side a legal pitcher."""
    if not legal_pitchers(pause.game, pitchers):
        return False
    pause.resolved_at = timezone.now()
    pause.save(update_fields=["resolved_at", "last_modified"])
    return True


# Penalties and display


@dataclass
class Overage:
    player: object
    measure: str
    used: int
    cap: int
    share_over: object


@dataclass
class PenaltyLines:
    players_over_10: list
    players_over_20: list

    @property
    def players_playoff_ineligible(self):
        return [o.player for o in self.players_over_10]

    @property
    def free_agents_next_open_draft(self):
        return [o.player for o in self.players_over_20]

    @property
    def loses_first_round_aa_pick(self):
        return len(self.players_over_10) >= 1

    @property
    def loses_both_first_round_picks(self):
        return len(self.players_over_10) >= 2

    @property
    def team_playoff_ineligible(self):
        return bool(self.players_over_20)


def worst_overage(counter):
    """The cap this counter is furthest over, or None when he is within every cap."""
    measures = [
        ("plate appearances", counter.plate_appearances, counter.plate_appearances_cap),
        ("starts", counter.starts, counter.starts_cap),
        ("innings", counter.outs, season_innings_cap(counter)),
    ]
    worst = None
    for measure, used, cap in measures:
        if cap is None or used <= cap:
            continue
        share = Fraction(used - cap, cap) if cap else math.inf
        if worst is None or share > worst.share_over:
            worst = Overage(counter.player, measure, used, cap, share)
    return worst


def penalty_lines(team, season):
    """The constitution's penalty lines for a club's players, from live counters."""
    over_10 = []
    over_20 = []
    counters = models.UsageCounter.objects.filter(player__team=team, season=season).select_related("player")
    for counter in counters:
        overage = worst_overage(counter)
        if overage and overage.share_over > PLAYOFF_PENALTY_SHARE:
            over_10.append(overage)
            if overage.share_over > FREE_AGENT_PENALTY_SHARE:
                over_20.append(overage)
    return PenaltyLines(over_10, over_20)


def usage_summary(player, season, reads=None):
    """
    Live remaining usage for display beside a player's card. Never writes.
    reads, a LedgerReads for this season, saves reading his counter again.
    """
    if reads is not None and reads.season != season:
        raise ValueError(f"These ledger reads are for {reads.season}, not {season}.")
    counter = reads.counter(player) if reads is not None else _current_counter(player, season)
    season_cap = season_innings_cap(counter)
    return {
        "season": season,
        "counter": counter,
        "plate_appearances_left": _remaining(counter.plate_appearances_cap, counter.plate_appearances),
        "starts_left": _remaining(counter.starts_cap, counter.starts),
        "innings_cap": outs_to_innings(season_cap),
        "innings_left": outs_to_innings(_remaining(season_cap, counter.outs)),
        "innings_used": outs_to_innings(counter.outs),
        "start_limit": outs_to_innings(counter.start_limit_outs),
        "relief_limit": outs_to_innings(counter.relief_limit_outs),
    }
