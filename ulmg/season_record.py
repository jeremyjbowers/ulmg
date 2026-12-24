# ABOUTME: The ULMG season record: 6-ulmg PlayerStatSeason lines and TeamSeasonRecord rows, summed from final game logs.
# ABOUTME: Also answers standings with games behind, games out of the wild card, a team's results, its overrides and the leaders.

from dataclasses import dataclass, field

from django.db import transaction
from django.db.models import Q
from django.template.defaultfilters import floatformat

from ulmg import box_score, models, usage
from ulmg.constants import CONFERENCE_BY_DIVISION

ULMG = models.PlayerStatSeason.ULMG
Event = models.GameEvent

# Constitution, from 2026: each conference sends its two division winners and
# the next two best records.
WILD_CARDS = 2

# Wild-card race places.
IN = "in"
TIED = "tied"
OUT = "out"

# Logs are read this many at a time so a full season never sits in memory at once.
LOG_BATCH = 25

# Counting stats summed from the box score lines, as (stat key, line attribute).
# The keys are the ones live_update_stats_from_fg_stats writes for 1-mlb rows.
BATTING_COUNTS = (
    ("pa", "pa"), ("ab", "ab"), ("r", "r"), ("h", "h"), ("2b", "doubles"), ("3b", "triples"), ("hr", "hr"),
    ("rbi", "rbi"), ("bb", "bb"), ("so", "so"), ("sb", "sb"), ("cs", "cs"), ("gdp", "gidp"), ("sf", "sf"),
    ("hbp", "hbp"), ("sh", "sh"),
)
PITCHING_COUNTS = (
    ("tbf", "bf"), ("h", "h"), ("r", "r"), ("er", "er"), ("bb", "bb"), ("so", "so"), ("hr", "hr"),
)

# Leader boards: the counting stats the site shows for MLB lines and teams.
BATTING_LEADERS = (
    ("h", "Hits"), ("2b", "Doubles"), ("3b", "Triples"), ("hr", "Home runs"), ("r", "Runs"), ("rbi", "RBI"),
    ("sb", "Stolen bases"), ("bb", "Walks"), ("so", "Strikeouts"),
)
PITCHING_LEADERS = (
    ("w", "Wins"), ("sv", "Saves"), ("hld", "Holds"), ("so", "Strikeouts"), ("ip", "Innings"),
    ("g", "Games"), ("gs", "Starts"),
)
# Rate boards computed from the counting stats. The third item is true when a lower number ranks first.
BATTING_RATE_LEADERS = (
    ("avg", "Batting average", False),
    ("obp", "On-base percentage", False),
    ("slg", "Slugging percentage", False),
    ("iso", "Isolated power", False),
)
PITCHING_RATE_LEADERS = (
    ("era", "ERA", True),
    ("whip", "WHIP", True),
    ("k_9", "K/9", False),
    ("bb_9", "BB/9", True),
)
RATE_KIND = {
    "avg": "slash", "obp": "slash", "slg": "slash", "iso": "slash",
    "era": "era", "whip": "era", "k_9": "nine", "bb_9": "nine",
}
LEADERS_SHOWN = 10


# Final games


def final_logs(season):
    """The season's game logs that reached a final, in day order."""
    return (
        models.GameLog.objects.filter(
            game__series__slot__season=season, game__exhibition=False, events__kind=Event.FINAL
        )
        .select_related("game__series__slot", "game__series__home_team", "game__series__road_team")
        .distinct()
        .order_by("game__day", "game_id")
    )


def boxes(logs):
    """(log, box score) for each log, reading each batch's events in one query."""
    logs = list(logs)
    for start in range(0, len(logs), LOG_BATCH):
        batch = logs[start:start + LOG_BATCH]
        events = {log.id: [] for log in batch}
        for event in Event.objects.filter(log__in=batch).order_by("log_id", "sequence"):
            events[event.log_id].append(event)
        for log in batch:
            yield log, box_score.box_score(log, events[log.id], season=False)


# Totals


@dataclass
class Totals:
    batting: dict = field(default_factory=dict)
    pitching: dict = field(default_factory=dict)
    records: dict = field(default_factory=dict)
    games: int = 0

    def add(self, box):
        """Add one final game's box score."""
        self.games += 1
        for side in box_score.SIDES:
            for line in box.batting[side]:
                row = self.batting.setdefault(line.player.id, dict.fromkeys(["g"] + [k for k, _ in BATTING_COUNTS], 0))
                row["g"] += 1
                for key, name in BATTING_COUNTS:
                    row[key] += getattr(line, name)
            for index, line in enumerate(box.pitching[side]):
                row = self.pitching.setdefault(
                    line.player.id,
                    dict.fromkeys(["g", "gs", "w", "l", "sv", "hld", "outs"] + [k for k, _ in PITCHING_COUNTS], 0),
                )
                row["g"] += 1
                if index == 0:
                    row["gs"] += 1
                row["outs"] += line.outs
                for key, name in PITCHING_COUNTS:
                    row[key] += getattr(line, name)
        for key, player in (("w", box.win), ("l", box.loss), ("sv", box.save)):
            if player is not None:
                self.pitching[player.id][key] += 1
        for player in box.holds:
            self.pitching[player.id]["hld"] += 1

        runs = {side: box.totals[side]["r"] for side in box_score.SIDES}
        for side in box_score.SIDES:
            team = box.teams[side]
            record = self.records.setdefault(
                team.id,
                dict(
                    wins=0, losses=0, runs_scored=0, runs_allowed=0,
                    times_on_first=0, second_steal_tries=0, third_steal_tries=0,
                ),
            )
            scored, allowed = runs[side], runs[box_score.other(side)]
            record["runs_scored"] += scored
            record["runs_allowed"] += allowed
            record["times_on_first"] += times_on_first(box.batting[side])
            tries = box.steal_tries.get(side, {})
            record["second_steal_tries"] += tries.get("second", 0)
            record["third_steal_tries"] += tries.get("third", 0)
            if scored > allowed:
                record["wins"] += 1
            elif scored < allowed:
                record["losses"] += 1


def times_on_first(lines):
    """Singles, walks (intentional ones too) and hit batsmen in a club's batting lines: the steal rates' denominator."""
    return sum(
        line.h - line.doubles - line.triples - line.hr + line.bb + line.ibb + line.hbp for line in lines
    )


# A rebuild reports its progress every this many games.
PROGRESS_EVERY = 100


def season_totals(logs, progress=None):
    """The summed lines and records of the logs' final games. progress, if given, gets a line now and then."""
    logs = list(logs)
    totals = Totals()
    for index, (_, box) in enumerate(boxes(logs), start=1):
        if box.final:
            totals.add(box)
        if progress is not None and (index % PROGRESS_EVERY == 0 or index == len(logs)):
            progress(f"{index}/{len(logs)} game logs read")
    return totals


def _ratio(numerator, denominator):
    return numerator / denominator if denominator else None


def hit_stats(row):
    """A hitter's 6-ulmg hit_stats: the summed counts and the site's rate keys."""
    stats = dict(row)
    singles = row["h"] - row["2b"] - row["3b"] - row["hr"]
    total_bases = singles + 2 * row["2b"] + 3 * row["3b"] + 4 * row["hr"]
    stats["1b"] = singles
    stats["avg"] = _ratio(row["h"], row["ab"])
    stats["obp"] = _ratio(row["h"] + row["bb"] + row["hbp"], row["ab"] + row["bb"] + row["hbp"] + row["sf"])
    stats["slg"] = _ratio(total_bases, row["ab"])
    stats["ops"] = None if stats["obp"] is None or stats["slg"] is None else stats["obp"] + stats["slg"]
    stats["iso"] = None if stats["avg"] is None else stats["slg"] - stats["avg"]
    stats["k_pct"] = _ratio(row["so"], row["pa"])
    stats["bb_pct"] = _ratio(row["bb"], row["pa"])
    return stats


def innings(outs):
    """Outs as FanGraphs writes innings, 20 as 6.2."""
    return float(f"{outs // 3}.{outs % 3}")


def pitch_stats(row):
    """A pitcher's 6-ulmg pitch_stats: the summed counts and the site's rate keys, ip as FanGraphs writes it."""
    stats = {key: value for key, value in row.items() if key != "outs"}
    outs = row["outs"]
    nine = 27
    stats["ip"] = innings(outs)
    stats["era"] = _ratio(nine * row["er"], outs)
    stats["whip"] = _ratio(3 * (row["bb"] + row["h"]), outs)
    stats["k_9"] = _ratio(nine * row["so"], outs)
    stats["bb_9"] = _ratio(nine * row["bb"], outs)
    stats["hr_9"] = _ratio(nine * row["hr"], outs)
    stats["h_9"] = _ratio(nine * row["h"], outs)
    stats["k_pct"] = _ratio(row["so"], row["tbf"])
    stats["bb_pct"] = _ratio(row["bb"], row["tbf"])
    return stats


# Writing the record


@dataclass
class RebuildResult:
    season: int
    games: int
    lines_written: int
    lines_deleted: int
    records_written: int
    records_deleted: int
    dry_run: bool

    def describe(self):
        if self.dry_run:
            return (
                f"Dry run for {self.season}: {self.games} final games; would write {self.lines_written} player lines "
                f"and {self.records_written} team records, and delete {self.lines_deleted} lines and "
                f"{self.records_deleted} records. Nothing changed."
            )
        return (
            f"Rebuilt {self.season} from {self.games} final games: wrote {self.lines_written} player lines and "
            f"{self.records_written} team records, deleted {self.lines_deleted} lines and {self.records_deleted} records."
        )


def _write(season, totals, player_ids, team_ids, dry_run):
    """
    Make the season's 6-ulmg lines and records for the given players and
    teams (every one of the season's when None) match the totals.
    """
    lines = models.PlayerStatSeason.objects.filter(season=season, classification=ULMG, is_career=False)
    records = models.TeamSeasonRecord.objects.filter(season=season)
    if player_ids is not None:
        lines = lines.filter(player_id__in=player_ids)
    if team_ids is not None:
        records = records.filter(team_id__in=team_ids)

    played = set(totals.batting) | set(totals.pitching)
    if player_ids is not None:
        played &= set(player_ids)
    teams = set(totals.records) if team_ids is None else set(totals.records) & set(team_ids)
    stale_lines = lines.exclude(player_id__in=played)
    stale_records = records.exclude(team_id__in=teams)
    result = dict(
        lines_written=len(played),
        lines_deleted=stale_lines.count(),
        records_written=len(teams),
        records_deleted=stale_records.count(),
    )
    if dry_run:
        return result

    stale_lines.delete()
    stale_records.delete()
    for pid in played:
        batting, pitching = totals.batting.get(pid), totals.pitching.get(pid)
        models.PlayerStatSeason.objects.update_or_create(
            player_id=pid,
            season=season,
            classification=ULMG,
            is_career=False,
            defaults={
                "hit_stats": hit_stats(batting) if batting else None,
                "pitch_stats": pitch_stats(pitching) if pitching else None,
            },
        )
    for team_id in teams:
        models.TeamSeasonRecord.objects.update_or_create(
            team_id=team_id, season=season, defaults=totals.records[team_id]
        )
    return result


@transaction.atomic
def rebuild_season(season, dry_run=False, progress=None):
    """Rebuild every 6-ulmg line and team record of the season from its final game logs."""
    totals = season_totals(final_logs(season), progress)
    result = _write(season, totals, None, None, dry_run)
    return RebuildResult(season=season, games=totals.games, dry_run=dry_run, **result)


def record_final(log):
    """
    Bring the season record up to date for a game that just became final:
    every line of a player in the game and both teams' records are summed
    again from all of their final games' logs.
    """
    game = log.game
    season = game.series.slot.season
    teams = [game.series.home_team_id, game.series.road_team_id]
    box = box_score.box_score(log, season=False)
    players = {line.player.id for side in box_score.SIDES for line in box.batting[side] + box.pitching[side]}
    # The games each of these players appeared in, and every game of both teams.
    games = Q(game__series__home_team_id__in=teams) | Q(game__series__road_team_id__in=teams)
    appeared = models.UsageAppearance.objects.filter(player_id__in=players).values("game_id")
    logs = final_logs(season).filter(games | Q(game_id__in=appeared) | Q(pk=log.pk))
    totals = season_totals(logs)
    _write(season, totals, players, teams, dry_run=False)


# Standings


@dataclass
class StandingRow:
    team: object
    wins: int
    losses: int
    games_behind: float = 0
    tied_for_lead: bool = False
    tied_for_division_lead: bool = False
    status: str = None
    # "20" or "10": the worst usage penalty line one of the club's players is over.
    penalty: str = None
    # Games out of the last wild-card spot. None when the club is not in that race.
    games_out: float = None
    # The club wins its division for the playoffs: the best record still eligible.
    playoff_division_winner: bool = False

    @property
    def pct(self):
        games = self.wins + self.losses
        return self.wins / games if games else 0.0

    @property
    def pct_display(self):
        return models.TeamSeasonRecord.format_pct(self.wins, self.losses)

    @property
    def games_behind_display(self):
        return _gap_display(self.games_behind)

    @property
    def games_out_display(self):
        """Games out of the wild card, Div for a division winner, blank when the club is out of the race."""
        if self.playoff_division_winner:
            return "Div"
        if self.games_out is None:
            return ""
        return _gap_display(self.games_out)

    def same_record(self, other):
        """Tied: the same winning percentage and the same wins minus losses."""
        return self.wins * (other.wins + other.losses) == other.wins * (self.wins + self.losses) and (
            self.wins - self.losses == other.wins - other.losses
        )


def games_behind(leader, row):
    return ((leader.wins - row.wins) + (row.losses - leader.losses)) / 2


def _gap_display(gap):
    """A games-behind figure: - at the mark, +N ahead of it, N behind it."""
    if gap == 0:
        return "-"
    text = f"{abs(gap):g}"
    return f"+{text}" if gap < 0 else text


def _ahead(row, other):
    """True when row's record ranks ahead of other's. A tie is not ahead."""
    if row.same_record(other):
        return False
    return (row.pct, row.wins - row.losses) > (other.pct, other.wins - other.losses)


def _ranked(rows):
    return sorted(rows, key=lambda r: (-r.pct, -(r.wins - r.losses), r.team.abbreviation))


@dataclass
class Division:
    name: str
    rows: list

    @property
    def outright_leader(self):
        """The division's leader, or None when its lead is tied."""
        leaders = [row for row in self.rows if row.tied_for_lead]
        return None if leaders else (self.rows[0] if self.rows else None)


@dataclass
class Conference:
    name: str
    divisions: list
    wild_card: list


def _division(name, rows):
    rows = _ranked(rows)
    if rows:
        leader = rows[0]
        tied = [row for row in rows if row.same_record(leader)]
        for row in rows:
            row.games_behind = games_behind(leader, row)
            row.tied_for_lead = len(tied) > 1 and row in tied
    return Division(name, rows)


def _wild_card(divisions):
    """
    The conference's two wild cards: the next-best records after each
    division winner.

    A club more than 20% over a usage cap is out of the playoffs, so it
    neither wins its division nor takes a wild-card spot. When a division
    lead is tied, every co-leader could miss the title, so each is possibly
    eligible. One of them will win it. They share a record, so the clubs
    left behind are the same whichever one wins. Games out are measured
    against the last of the two wild-card spots.
    """
    shown = []
    field = []
    for division in divisions:
        for row in division.rows:
            row.games_out = None
            row.playoff_division_winner = False
        eligible = [row for row in division.rows if row.penalty != "20"]
        if not eligible:
            continue
        leaders = [row for row in eligible if row.same_record(eligible[0])]
        if len(leaders) == 1:
            leaders[0].playoff_division_winner = True
        for row in eligible:
            if row.playoff_division_winner:
                continue
            shown.append(row)
            # Drop one co-leader, the division winner. An outright winner was already skipped.
            if row is not leaders[0]:
                field.append(row)

    ranked = _ranked(field)
    if not ranked:
        return []
    cutoff = ranked[min(WILD_CARDS, len(ranked)) - 1]
    level_start = next(index for index, row in enumerate(ranked) if row.same_record(cutoff))
    level_count = sum(1 for row in ranked if row.same_record(cutoff))
    holds = level_start + level_count <= WILD_CARDS

    race = []
    for row in shown:
        gap = games_behind(cutoff, row)
        row.games_out = gap
        if _ahead(row, cutoff):
            status = IN
        elif row.same_record(cutoff):
            status = IN if holds else TIED
        else:
            status = OUT
        race.append(
            StandingRow(
                row.team,
                row.wins,
                row.losses,
                games_behind=gap,
                games_out=gap,
                tied_for_division_lead=row.tied_for_lead,
                status=status,
                penalty=row.penalty,
            )
        )
    return _ranked(race)


def standings(season):
    """Each conference's divisions, with games behind and games out of the wild card, and its wild-card race."""
    records = {r.team_id: r for r in models.TeamSeasonRecord.objects.filter(season=season)}
    flags = penalty_flags(season)
    by_division = {}
    for team in models.Team.objects.filter(division__in=CONFERENCE_BY_DIVISION):
        record = records.get(team.id)
        row = StandingRow(
            team, record.wins if record else 0, record.losses if record else 0, penalty=flags.get(team.id)
        )
        by_division.setdefault(team.division, []).append(row)

    conferences = {}
    for division_name, conference_name in CONFERENCE_BY_DIVISION.items():
        division = _division(division_name, by_division.get(division_name, []))
        conferences.setdefault(conference_name, []).append(division)
    return [
        Conference(name, divisions, _wild_card(divisions))
        for name, divisions in sorted(conferences.items())
    ]


# Usage penalties


def penalty_flags(season):
    """{team id: "20" or "10"}: the worst usage penalty line any of a club's players is over."""
    flags = {}
    for team in models.Team.objects.all():
        lines = usage.penalty_lines(team, season)
        if lines.players_over_20:
            flags[team.id] = "20"
        elif lines.players_over_10:
            flags[team.id] = "10"
    return flags


def team_overrides(team, season):
    """The commissioner's approved usage overrides for the club's players this season."""
    return (
        models.UsageOverride.objects.filter(
            player__team=team,
            game__series__slot__season=season,
            game__exhibition=False,
            approved_by__isnull=False,
        )
        .select_related("player", "game__series__home_team", "game__series__road_team")
        .order_by("game__day", "player__name")
    )


# A team's season


def team_record(team, season):
    """The club's stored record, or an unsaved 0-0 one before its first final."""
    record = models.TeamSeasonRecord.objects.filter(team=team, season=season).first()
    return record or models.TeamSeasonRecord(team=team, season=season)


@dataclass
class Result:
    game: object
    is_home: bool
    opponent: object
    scored: int
    allowed: int

    @property
    def outcome(self):
        if self.scored > self.allowed:
            return "W"
        if self.scored < self.allowed:
            return "L"
        return "T"

    @property
    def display(self):
        return f"{self.outcome} {self.scored}-{self.allowed}"


def team_results(team, season):
    """Every final game of the club's season, in day order, with its score."""
    logs = final_logs(season).filter(Q(game__series__home_team=team) | Q(game__series__road_team=team))
    results = []
    for log in logs:
        game = log.game
        is_home = game.series.home_team_id == team.id
        opponent = game.series.road_team if is_home else game.series.home_team
        scored, allowed = (
            (game.home_score, game.road_score) if is_home else (game.road_score, game.home_score)
        )
        results.append(Result(game, is_home, opponent, scored, allowed))
    return results


# Leaders


@dataclass
class LeaderRow:
    player: object
    value: object
    display: object = None

    def __post_init__(self):
        if self.display is None:
            self.display = self.value


@dataclass
class Board:
    key: str
    label: str
    rows: list


@dataclass
class Leaders:
    batting: list
    pitching: list


def _board(lines, attribute, key, label, limit, prepare=None, ascending=False, keep_zero=False):
    rows = []
    for line in lines:
        raw = getattr(line, attribute) or {}
        stats = prepare(raw) if prepare else raw
        if not stats:
            continue
        value = stats.get(key)
        if value is None or (not keep_zero and not value):
            continue
        display = format_sim_rate(value, RATE_KIND[key]) if key in RATE_KIND else None
        rows.append(LeaderRow(line.player, value, display))
    rows.sort(key=lambda r: (r.value if ascending else -r.value, r.player.name or ""))
    return Board(key, label, rows[:limit])


def leaders(season, limit=LEADERS_SHOWN):
    """The season's leaders, from its 6-ulmg lines. Rates are computed from the counting stats."""
    lines = list(
        models.PlayerStatSeason.objects.filter(season=season, classification=ULMG, is_career=False).select_related(
            "player__team"
        )
    )
    return Leaders(
        batting=[_board(lines, "hit_stats", key, label, limit) for key, label in BATTING_LEADERS] + [
            _board(
                lines, "hit_stats", key, label, limit,
                prepare=hit_stats_from_line, ascending=low_first, keep_zero=True,
            )
            for key, label, low_first in BATTING_RATE_LEADERS
        ],
        pitching=[_board(lines, "pitch_stats", key, label, limit) for key, label in PITCHING_LEADERS] + [
            _board(
                lines, "pitch_stats", key, label, limit,
                prepare=pitch_stats_from_line, ascending=low_first, keep_zero=True,
            )
            for key, label, low_first in PITCHING_RATE_LEADERS
        ],
    )


def player_line(player, season):
    """The player's 6-ulmg line for the season, or None."""
    return models.PlayerStatSeason.objects.filter(
        player=player, season=season, classification=ULMG, is_career=False
    ).first()


# Team totals and usage. Counting keys are summed; rates are computed again.


HIT_TOTAL_KEYS = ("g", "pa", "ab", "r", "h", "2b", "3b", "hr", "rbi", "bb", "so", "sb", "cs", "gdp", "sf", "hbp", "sh")
PITCH_TOTAL_KEYS = ("g", "gs", "w", "l", "sv", "hld", "tbf", "h", "r", "er", "bb", "so", "hr")


def _sum_counts(rows, keys):
    total = dict.fromkeys(keys, 0)
    for row in rows:
        for key in keys:
            total[key] += _count(row.get(key))
    return total


def _count(value):
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def hit_stats_from_line(stats):
    """A stored 6-ulmg hitting line with rates computed from its counting stats. Missing counts are zero."""
    if not stats:
        return None
    return hit_stats({key: _count(stats.get(key)) for key in HIT_TOTAL_KEYS})


def pitch_stats_from_line(stats):
    """A stored 6-ulmg pitching line with rates computed from its counting stats. Outs win; otherwise innings."""
    if not stats:
        return None
    row = {key: _count(stats.get(key)) for key in PITCH_TOTAL_KEYS}
    if stats.get("outs") not in (None, ""):
        row["outs"] = _count(stats.get("outs"))
    else:
        row["outs"] = usage.innings_to_outs(stats.get("ip"))
    return pitch_stats(row)


@dataclass
class PresentedLine:
    classification: str
    hit_stats: object
    pitch_stats: object


def presented_line(line):
    """The 6-ulmg line the player page shows, with rates computed from the counting stats."""
    if line is None:
        return None
    return PresentedLine(
        classification=line.classification,
        hit_stats=hit_stats_from_line(line.hit_stats),
        pitch_stats=pitch_stats_from_line(line.pitch_stats),
    )


def format_sim_rate(value, kind):
    """The text the sim leaderboard and the player page share. A dash when the rate was not computed."""
    if value is None or value == "":
        return "-"
    if kind == "slash":
        text = str(floatformat(value, 3))
        if text.startswith("0."):
            return text[1:]
        if text.startswith("-0."):
            return "-" + text[2:]
        return text
    if kind == "era":
        return str(floatformat(value, 2))
    return str(floatformat(value, 1))


def _batting_avg(value):
    if value is None:
        return "-"
    text = f"{value:.3f}"
    return text[1:] if text.startswith("0") else text


def _era(value):
    if value is None:
        return "-"
    return f"{value:.2f}"


def team_totals(team, season):
    """The club's summed 6-ulmg batting and pitching lines. Rates are computed from the sums."""
    rows = models.PlayerStatSeason.objects.filter(
        player__team=team, season=season, classification=ULMG, is_career=False
    )
    batting_rows = [row.hit_stats for row in rows if row.hit_stats]
    pitching_rows = [row.pitch_stats for row in rows if row.pitch_stats]
    batting = hit_stats(_sum_counts(batting_rows, HIT_TOTAL_KEYS))
    pitching = _sum_counts(pitching_rows, PITCH_TOTAL_KEYS)
    pitching["outs"] = sum(usage.innings_to_outs(row.get("ip")) for row in pitching_rows)
    pitching = pitch_stats(pitching)
    return {
        "batting": batting,
        "pitching": pitching,
        "avg": _batting_avg(batting["avg"]),
        "obp": _batting_avg(batting["obp"]),
        "slg": _batting_avg(batting["slg"]),
        "ops": _batting_avg(batting["ops"]),
        "era": _era(pitching["era"]),
        "ip": pitching["ip"],
    }


def _ordinal(number):
    if 10 <= number % 100 <= 20:
        suffix = "th"
    else:
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(number % 10, "th")
    return f"{number}{suffix}"


def team_standing(team, season):
    """Where the club sits in its division: place, record, games behind and games out of the wild card."""
    for conference in standings(season):
        for division in conference.divisions:
            for index, row in enumerate(division.rows, start=1):
                if row.team.id == team.id:
                    return {
                        "conference": conference.name,
                        "division": division.name,
                        "place": _ordinal(index),
                        "wins": row.wins,
                        "losses": row.losses,
                        "pct": row.pct_display,
                        "games_behind": row.games_behind_display,
                        "wild_card": row.games_out_display,
                    }
    return None


def usage_rows(season, team=None):
    """
    One row per usage counter for the season, the whole league or one club.
    The counters are read in one query.
    """
    counters = models.UsageCounter.objects.filter(season=season).select_related("player", "player__team")
    if team is not None:
        counters = counters.filter(player__team=team)
    rows = []
    for counter in counters.order_by("player__team__abbreviation", "player__name"):
        cap = usage.season_innings_cap(counter)
        rows.append({
            "player": counter.player,
            "team": counter.player.team,
            "plate_appearances": counter.plate_appearances,
            "plate_appearances_cap": counter.plate_appearances_cap,
            "starts": counter.starts,
            "starts_cap": counter.starts_cap,
            "innings": usage.outs_to_innings(counter.outs),
            "innings_cap": usage.outs_to_innings(cap),
            "start_limit": usage.outs_to_innings(counter.start_limit_outs),
            "relief_limit": usage.outs_to_innings(counter.relief_limit_outs),
        })
    return rows
