# ABOUTME: Builds engine card numbers (hitter/pitcher rates, platoon splits, running, fatigue, slotted defense) from FanGraphs stats.
# ABOUTME: Rate keys match the engine, which computes nothing from them. Bunt and hit-and-run grades are a manager's read.
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP

from ulmg import league

# Steal success is regressed toward a league-average base stealer with this many attempts at this rate.
STEAL_PRIOR_ATTEMPTS = 10
STEAL_PRIOR_SUCCESS_RATE = 0.72

# MLB managers attempt a steal on about this share of times reaching first.
# At or under it, the engine keeps the card's steal success. Above it, the extra
# attempts are worth half the card rate. The same 11% is SELECTIVE_STEAL_ATTEMPT_RATE in the engine.
SELECTIVE_STEAL_ATTEMPT_RATE = 0.11

# Used only when this season's 6-ulmg lines have no times reaching first.
# It sits above SELECTIVE_STEAL_ATTEMPT_RATE, so a game sent the league rate haircuts steal success until a sample exists.
DEFAULT_SEASON_STEAL_ATTEMPT_RATE = 0.25

# The bases a club's own steal rate is kept for. Home always draws HOME_STEAL_SUCCESS_RATE.
SECOND = "second"
THIRD = "third"
HOME = "home"

# 2024 MLB tries at each base per time reaching first (25,902 singles + 14,929 walks + 2,020 HBP).
# Third is about 497 of the 4,578 tries (FanGraphs' 2024 pace); second is the rest, home included.
# A club at or under a base's line keeps the card rate there. The same rates as
# SELECTIVE_SECOND_STEAL_ATTEMPT_RATE and SELECTIVE_THIRD_STEAL_ATTEMPT_RATE in the engine.
SELECTIVE_ATTEMPT_RATE_BY_BASE = {SECOND: 4081 / 42851, THIRD: 497 / 42851}

# A club's own tries per time reaching first are regressed toward the MLB line with this many
# times on first, about 20 games, so a hot week does not swing its odds.
CLUB_STEAL_PRIOR_TIMES_ON_FIRST = 200

# How much of the card rate an attempt above the selective rate is worth.
# The same weight as MARGINAL_STEAL_SUCCESS in the engine.
MARGINAL_STEAL_SUCCESS = 0.5

# Chance a runner who is going is picked off, before the steal is decided.
# The same chance as PICKOFF_ON_STEAL in the engine. The question quotes it. The draw stays in the engine.
PICKOFF_ON_STEAL = 0.04

# How the fielding club plays the runner on first, and what each does to a runner who goes from there.
# The same numbers as HOLD_TIGHT_CAUGHT_ODDS, PLAY_BEHIND_CAUGHT_ODDS, HOLD_TIGHT_PICKOFF and
# PLAY_BEHIND_PICKOFF in the engine. The question quotes them. The draw stays in the engine.
HOLD = "hold"
HOLD_TIGHT = "tight"
PLAY_BEHIND = "behind"
HOLD_CAUGHT_ODDS = {HOLD_TIGHT: 1.35, PLAY_BEHIND: 0.7}
HOLD_PICKOFF = {HOLD_TIGHT: 0.06, PLAY_BEHIND: 0.02}

# Steal success when the card has no rate. The same constant as STEAL_SUCCESS_RATE in the engine.
STEAL_SUCCESS_RATE = 0.75

# Steal of home: 864 safe and 2,364 caught. The same fraction as HOME_STEAL_SUCCESS_RATE in the engine.
# It is not the 0.72 prior and it is not the card. The draw stays in the engine.
HOME_STEAL_SUCCESS_RATE = 864 / 3228

# Caught stealing against a league catcher, 2024 MLB: 961 / (3,617 + 961).
# The same totals as computer_manager's league steal rate, and LEAGUE_CATCHER_CS_RATE in the engine.
LEAGUE_CATCHER_CS_RATE = 961 / (3617 + 961)

# Bunt and hit-and-run letters are a manager's read of who is built for the play.
# The engine does not use them. Every bunt is the same roll (BUNT_HIT_RATE and
# BUNT_SAC_RATE in engine/src/sim.rs), and a hit-and-run only keeps half the
# strikeouts (HIT_AND_RUN_K_KEEP) and gives the rest to balls in play.
# Contact is one minus the strikeout rate. League contact is one minus the
# engine's league strikeout rate, PLAY_LEAGUE_K. One step of contact is
# CONTACT_STEP (ten points of strikeout rate) off that league rate.
# Speed is the card's 0-to-10 scale. PLAY_SPEED_AVERAGE is zero steps.
# A bunt leans on speed. A hit-and-run leans on contact, because a miss is
# the failure the engine names. The blend is steps above average, then a letter.
# Below the last cut the letter is E.
PLAY_LEAGUE_K = 0.226
PLAY_SPEED_AVERAGE = 5.0
CONTACT_STEP = 0.10
BUNT_SPEED_WEIGHT = 0.60
HIT_AND_RUN_SPEED_WEIGHT = 0.25
PLAY_GRADE_CUTS = (
    (1.5, "A"),
    (0.5, "B"),
    (-0.5, "C"),
    (-1.5, "D"),
)

# Statcast sprint speed, feet per second. 27 is an average runner.
# One foot per second is one point, so 5 matches an average FanGraphs Spd.
SPRINT_AVERAGE = 27.0

# FanGraphs BsR is a season total. This many plate appearances of league-average (0) baserunning
# are mixed in, and the result is read per the same number of plate appearances.
# Four of those runs are one point of speed. The nudge stops at a point and a half:
# BsR counts stolen bases, which the card already rates on their own.
BSR_PA = 600
BSR_RUNS_PER_POINT = 4.0
BSR_ADJUSTMENT_CAP = 1.5

FULL_SEASON_INNINGS = 1300
DEFENSE_REGRESSION_INNINGS = 600

# Plate appearances (hitters) or batters faced (pitchers) of overall card mixed into each platoon split.
PLATOON_REGRESSION_PA = 400

# League handedness cells, batter side then pitcher hand. Each split is regressed toward the card
# moved by its cell's league edge, so every split carries that edge once; the matchup takes it
# back out of the pitcher's split, so a plate appearance counts it once, not twice.
PLATOON_CELLS = ("LvL", "LvR", "RvL", "RvR")
# Below this many plate appearances in any cell, the season's league edge is left out.
PLATOON_CELL_MIN_PA = 1000
PLATOON_COUNT_STATS = ("pa", "so", "bb", "hbp", "1b", "2b", "3b", "hr")
HITTER_RATE_KEYS = ("k", "bb", "hbp", "single", "double", "triple", "hr", "bip_out")

# Share of the way a card moves from actual results toward true talent.
# Hitters move toward Statcast xAVG and xSLG; pitchers toward league HR/FB and league BABIP.
HITTER_TRUE_TALENT_WEIGHT = 0.5
PITCHER_TRUE_TALENT_WEIGHT = 0.5

# League home runs per fly ball (the xFIP baseline) and batting average on balls in play.
LEAGUE_HR_PER_FB = 0.11
LEAGUE_BABIP = 0.290

# Player.bats for a switch hitter, as utils.normalize_hand stores it from the FanGraphs roster.
SWITCH_HITTER = "S"

# Runs added to a shortstop's rating when he is slotted at each position.
SPECTRUM_GAINS = {
    "SS": 0,
    "2B": 12,
    "CF": 13,
    "3B": 15,
    "RF": 16,
    "LF": 17,
    "1B": 18,
}

CATCHER = "C"
FIRST_BASE = "1B"
INFIELD_POSITIONS = ("1B", "2B", "3B", "SS")
OUTFIELD_POSITIONS = ("LF", "CF", "RF")
# A player qualified at CF can play either corner. The rating stored for that
# corner is what he is offered. Qualifying at a corner does not grant the other.
CORNER_OUTFIELD = ("LF", "RF")

# Range at these positions can anchor the spectrum. Scooping and catching cannot:
# a 1B or C rating qualifies him only at that position unless he also played one of these.
# An outfield anchor fills the outfield and first base. It fills 2B, 3B, and SS
# only when he played one of those in the card season or in the qualifying window.
SPECTRUM_POSITIONS = ("2B", "3B", "SS", "LF", "CF", "RF")

# The infield spots an outfielder is rated at only when he played one of them.
INFIELD_RANGE_POSITIONS = ("2B", "3B", "SS")

# A left-handed thrower can play first base and the outfield.
LEFTY_BLOCKED_POSITIONS = ("2B", "3B", "SS", "C")

# The spectrum already treats the outfield as easier than the infield.
# An infielder gives back this many runs on top of that when he is read out there.
INF_TO_OF_PENALTY = 5

# Qualification looks at this many MLB seasons, ending at the card season.
# A position counts when those seasons record innings there. Zero innings does not.
# Innings at CF in that window also qualify LF and RF. Every other position,
# including CF itself, still needs its own innings there.
# When none of the seasons have a fielding row, there is nothing to judge, and the
# rating list is left as it is.
QUALIFYING_YEARS = 3

# Display and tie-break order for card defense.
DEFENSE_POSITIONS = ["C", "1B", "2B", "3B", "SS", "LF", "CF", "RF"]

# At these positions a card's fielding runs are the average of FanGraphs FRP and DRS.
# Every other position uses FRP alone. A row with no DRS uses FRP alone.
DRS_BLEND_POSITIONS = ("2B", "3B", "SS")


def card_season():
    """Cards are generated from the previous MLB season."""
    return league.current_season() - 1


def _number(stats, key):
    try:
        return float(stats.get(key) or 0)
    except (TypeError, ValueError):
        return 0.0


def hitter_rates(hit_stats):
    """Eight outcome rates per plate appearance, summing to 1. None without plate appearances."""
    if not hit_stats:
        return None
    pa = _number(hit_stats, "pa")
    if pa <= 0:
        return None

    rates = {
        "k": _number(hit_stats, "so") / pa,
        "bb": _number(hit_stats, "bb") / pa,
        "hbp": _number(hit_stats, "hbp") / pa,
        "single": _number(hit_stats, "1b") / pa,
        "double": _number(hit_stats, "2b") / pa,
        "triple": _number(hit_stats, "3b") / pa,
        "hr": _number(hit_stats, "hr") / pa,
    }
    rates["bip_out"] = 1 - sum(rates.values())
    return rates


def steal_success(hit_stats):
    """(SB + prior attempts * prior rate) / (SB + CS + prior attempts). The prior alone with zero attempts."""
    if not hit_stats:
        return None
    sb = _number(hit_stats, "sb")
    cs = _number(hit_stats, "cs")
    return (sb + STEAL_PRIOR_ATTEMPTS * STEAL_PRIOR_SUCCESS_RATE) / (sb + cs + STEAL_PRIOR_ATTEMPTS)


def _play_steps(spd, strikeout_rate):
    """Speed steps and contact steps. None when either input is missing or not a number."""
    if spd is None or strikeout_rate is None:
        return None
    try:
        speed = float(spd)
        strikeouts = float(strikeout_rate)
    except (TypeError, ValueError):
        return None
    speed_steps = speed - PLAY_SPEED_AVERAGE
    contact_steps = (PLAY_LEAGUE_K - strikeouts) / CONTACT_STEP
    return speed_steps, contact_steps


def _play_letter(steps):
    # A hair under a cut still counts, so an exact cut survives float math.
    for cut, letter in PLAY_GRADE_CUTS:
        if steps + 1e-9 >= cut:
            return letter
    return "E"


def _play_grade(spd, strikeout_rate, speed_weight):
    parts = _play_steps(spd, strikeout_rate)
    if parts is None:
        return None
    speed_steps, contact_steps = parts
    score = speed_weight * speed_steps + (1.0 - speed_weight) * contact_steps
    return _play_letter(score)


def bunt_grade(spd, strikeout_rate):
    """A–E. Speed weighs BUNT_SPEED_WEIGHT and contact the rest. None without both inputs."""
    return _play_grade(spd, strikeout_rate, BUNT_SPEED_WEIGHT)


def hit_and_run_grade(spd, strikeout_rate):
    """A–E. Contact weighs more than speed. None without both inputs."""
    return _play_grade(spd, strikeout_rate, HIT_AND_RUN_SPEED_WEIGHT)


def steal_attempt_rate(hit_stats):
    """Steal attempts per time reaching first: (SB + CS) / (1B + BB + HBP). None if he never reached first."""
    if not hit_stats:
        return None
    times_on_first = _number(hit_stats, "1b") + _number(hit_stats, "bb") + _number(hit_stats, "hbp")
    if times_on_first <= 0:
        return None
    return (_number(hit_stats, "sb") + _number(hit_stats, "cs")) / times_on_first


def attempt_success_factor(attempt_rate):
    """1 at or under the selective rate. Above it, the extra attempts are worth MARGINAL_STEAL_SUCCESS."""
    if attempt_rate is None:
        return 1.0
    try:
        rate = float(attempt_rate)
    except (TypeError, ValueError):
        return 1.0
    if rate != rate or rate <= SELECTIVE_STEAL_ATTEMPT_RATE:
        return 1.0
    selective = SELECTIVE_STEAL_ATTEMPT_RATE / rate
    return selective + (1.0 - selective) * MARGINAL_STEAL_SUCCESS


def adjusted_steal_success(rating, catcher_cs, attempt_rate):
    """
    The rate the engine draws: the card, moved by the catcher's caught-stealing rate, then by the attempt factor.
    No card rate is STEAL_SUCCESS_RATE. No catcher rate is the league rate, which leaves the card rate.
    """
    base = STEAL_SUCCESS_RATE if rating is None else float(rating)
    cs = LEAGUE_CATCHER_CS_RATE if catcher_cs is None else float(catcher_cs)
    outs = (1.0 - base) * (cs / LEAGUE_CATCHER_CS_RATE)
    outs = min(1.0, max(0.0, outs))
    success = (1.0 - outs) * attempt_success_factor(attempt_rate)
    return min(1.0, max(0.0, success))


def club_steal_rate(tries, times_on_first, base):
    """A club's tries at `base` per time reaching first, regressed toward that base's MLB line."""
    prior = CLUB_STEAL_PRIOR_TIMES_ON_FIRST
    return (tries + prior * SELECTIVE_ATTEMPT_RATE_BY_BASE[base]) / (times_on_first + prior)


def club_steal_rates(record):
    """{second, third} rates for a club's season record. No record yet is the MLB line at both bases."""
    times = record.times_on_first if record is not None else 0
    return {
        SECOND: club_steal_rate(record.second_steal_tries if record is not None else 0, times, SECOND),
        THIRD: club_steal_rate(record.third_steal_tries if record is not None else 0, times, THIRD),
    }


def selective_success_factor(attempt_rate, selective):
    """1 at or under `selective`. Above it, the share of tries past it is worth MARGINAL_STEAL_SUCCESS."""
    if attempt_rate is None or attempt_rate <= selective:
        return 1.0
    share = selective / attempt_rate
    return share + (1.0 - share) * MARGINAL_STEAL_SUCCESS


def catcher_steal_success(rating, catcher_cs):
    """The card rate moved by the catcher's caught-stealing rate alone."""
    base = STEAL_SUCCESS_RATE if rating is None else float(rating)
    cs = LEAGUE_CATCHER_CS_RATE if catcher_cs is None else float(catcher_cs)
    outs = min(1.0, max(0.0, (1.0 - base) * (cs / LEAGUE_CATCHER_CS_RATE)))
    return 1.0 - outs


def base_steal_success(rating, catcher_cs, base, club_rate):
    """
    The rate the engine draws toward second or third for a club sending its own rate: the card,
    moved by the catcher, then measured against that base's MLB line. The hold comes after.
    """
    factor = selective_success_factor(club_rate, SELECTIVE_ATTEMPT_RATE_BY_BASE[base])
    return min(1.0, max(0.0, catcher_steal_success(rating, catcher_cs) * factor))


# The engine's runs from each base-out state to the end of the half inning, in league-average games
# where runners go from first at the 2024 rate: engine/tests/run_expectancy.rs, 100,000 games.
# Key: (first, second, third) occupied. Value: 0, 1 and 2 outs.
RUN_EXPECTANCY = {
    (False, False, False): (0.496, 0.273, 0.105),
    (True, False, False): (0.866, 0.522, 0.221),
    (False, True, False): (1.089, 0.706, 0.352),
    (True, True, False): (1.459, 0.949, 0.475),
    (False, False, True): (1.280, 0.870, 0.358),
    (True, False, True): (1.658, 1.071, 0.479),
    (False, True, True): (1.859, 1.314, 0.610),
    (True, True, True): (2.322, 1.595, 0.792),
}

_BASE_ORDER = ("first", "second", "third")
# Where a runner going to each base starts.
_FROM = {SECOND: "first", THIRD: "second", HOME: "third"}


def run_expectancy(bases, outs):
    """Runs to the end of the half inning from these bases ({"first": id, ...}) and outs. Three outs is none."""
    if outs >= 3:
        return 0.0
    return RUN_EXPECTANCY[tuple(bool(bases.get(base)) for base in _BASE_ORDER)][outs]


@dataclass
class StealStakes:
    """What a steal of one base is worth in runs: `gain` when he makes it, `loss` when he is out."""

    gain: float
    loss: float

    @property
    def break_even(self):
        """The chance of making it at which going and staying are worth the same."""
        return self.loss / (self.gain + self.loss)


def steal_stakes(bases, outs, to):
    """
    The stakes of one runner going to `to` (second, third or home). The runners behind him stay put.
    A trail runner, whose base is taken, is weighed as if the runners ahead of him made theirs.
    """
    start = _FROM[to]
    runner = bases.get(start)
    order = list(_BASE_ORDER)
    if to != HOME and bases.get(to):
        ahead = {base: bases.get(base) for base in order[order.index(to):]}
        bases = dict(bases, **{base: None for base in ahead})
        for base, mover in ahead.items():
            if mover and base != "third":
                bases[order[order.index(base) + 1]] = mover
    now = run_expectancy(bases, outs)
    left = dict(bases, **{start: None})
    safe = dict(left) if to == HOME else dict(left, **{to: runner})
    scored = 1.0 if to == HOME else 0.0
    return StealStakes(
        gain=scored + run_expectancy(safe, outs) - now,
        loss=now - run_expectancy(left, outs + 1),
    )


def held_steal_success(success, hold):
    """A steal of second's success under the fielding club's hold. Hold leaves it; the others scale the odds he is caught."""
    factor = HOLD_CAUGHT_ODDS.get(hold)
    if factor is None or success <= 0.0 or success >= 1.0:
        return success
    caught_odds = (1.0 - success) / success * factor
    return 1.0 - caught_odds / (1.0 + caught_odds)


def pickoff_on_steal(hold):
    """Chance a runner going from first is picked off under the fielding club's hold."""
    return HOLD_PICKOFF.get(hold, PICKOFF_ON_STEAL)


def season_attempt_rate(hit_rows):
    """
    Steal attempts per time reaching first across a season's lines.
    DEFAULT_SEASON_STEAL_ATTEMPT_RATE when those lines never put a runner on first.
    """
    stolen = caught = singles = walks = hit_by_pitch = 0.0
    for stats in hit_rows:
        if not stats:
            continue
        stolen += _number(stats, "sb")
        caught += _number(stats, "cs")
        singles += _number(stats, "1b")
        walks += _number(stats, "bb")
        hit_by_pitch += _number(stats, "hbp")
    chances = singles + walks + hit_by_pitch
    if chances <= 0:
        return DEFAULT_SEASON_STEAL_ATTEMPT_RATE
    return (stolen + caught) / chances


def catcher_cs_rate(fielding_stats):
    """
    Shrunk caught-stealing rate against this catcher: (CS + prior * league rate) / (SB + CS + prior).
    None when there is no catcher row, or the row has neither sb nor cs. The engine treats None
    as the league rate, which leaves the runner's card steal rate unchanged.
    """
    row = (fielding_stats or {}).get("C")
    if not isinstance(row, dict) or ("sb" not in row and "cs" not in row):
        return None
    stolen = _number(row, "sb")
    caught = _number(row, "cs")
    return (caught + STEAL_PRIOR_ATTEMPTS * LEAGUE_CATCHER_CS_RATE) / (stolen + caught + STEAL_PRIOR_ATTEMPTS)


def _optional_float(stats, key):
    """A stat as a float, or None when the key is missing or not a number."""
    if not stats or key not in stats or stats.get(key) in (None, ""):
        return None
    try:
        return float(stats[key])
    except (TypeError, ValueError):
        return None


def _tenths(value):
    """One decimal, halves away from zero. The card stores speed this way."""
    score = Decimal(str(value)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    return float(score)


def fangraphs_bsr(hit_stats):
    """FanGraphs BsR. BaseRunning is the major-league column; wBsR is the column on the other leaderboards."""
    baserunning = _optional_float(hit_stats, "baserunning")
    if baserunning is not None:
        return baserunning
    return _optional_float(hit_stats, "wbsr")


def speed(hit_stats):
    """
    Speed on a 0-to-10 scale, 5 average, one decimal, never below 0.
    Sprint speed is the base: 27 ft/s is a 5, and each foot per second is one point.
    FanGraphs BsR, shrunk toward 0 with BSR_PA plate appearances, then moves it by
    up to BSR_ADJUSTMENT_CAP. Four baserunning runs per BSR_PA is one point.
    With no sprint speed, FanGraphs Spd is the whole number. None when neither is present.
    """
    sprint = _optional_float(hit_stats, "sprint_speed")
    if sprint is None or sprint <= 0:
        return _optional_float(hit_stats, "spd")

    score = Decimal(5) + (Decimal(str(sprint)) - Decimal(str(SPRINT_AVERAGE)))
    bsr = fangraphs_bsr(hit_stats)
    pa = _number(hit_stats, "pa")
    if bsr is not None and pa > 0:
        per_rate = Decimal(str(bsr)) * Decimal(BSR_PA) / (Decimal(str(pa)) + Decimal(BSR_PA))
        adjust = per_rate / Decimal(str(BSR_RUNS_PER_POINT))
        cap = Decimal(str(BSR_ADJUSTMENT_CAP))
        if adjust > cap:
            adjust = cap
        elif adjust < -cap:
            adjust = -cap
        score += adjust
    if score < 0:
        score = Decimal(0)
    return _tenths(score)


def pitcher_rates(pitch_stats):
    """Outcome rates per batter faced; h is hits that are not home runs. None without batters faced."""
    if not pitch_stats:
        return None
    tbf = _number(pitch_stats, "tbf")
    if tbf <= 0:
        return None

    hr = _number(pitch_stats, "hr")
    return {
        "k": _number(pitch_stats, "so") / tbf,
        "bb": _number(pitch_stats, "bb") / tbf,
        "hbp": _number(pitch_stats, "hbp") / tbf,
        "hr": hr / tbf,
        "h": (_number(pitch_stats, "h") - hr) / tbf,
    }


def home_half(factor):
    """A park factor over a season: half the games at home in that park, half on the road at an average park."""
    return (factor + 1) / 2


def park_neutral_hit_stats(hit_stats, factors):
    """
    The hitter's counts as if his home park were average, for the true-talent blend to read.
    Singles, doubles, triples and home runs each divide by the home_half of their park factor
    (factors from park.neutral_factors), and hits are their sum. Everything else stays actual.
    No factors, or no stats, returns the stats as they are.
    """
    if not hit_stats or not factors:
        return hit_stats
    neutral = dict(hit_stats)
    for key, event in (("1b", "single"), ("2b", "double"), ("3b", "triple"), ("hr", "hr")):
        neutral[key] = _number(hit_stats, key) / home_half(factors[event])
    neutral["h"] = neutral["1b"] + neutral["2b"] + neutral["3b"] + neutral["hr"]
    return neutral


def park_neutral_pitch_stats(pitch_stats, factors):
    """
    The pitcher's counts as if his home park were average, for the true-talent blend to read.
    Home runs divide by the home_half of the home-run factor and the other hits by the
    home_half of the hit factor; hits are their sum. Everything else stays actual.
    No factors, or no stats, returns the stats as they are.
    """
    if not pitch_stats or not factors:
        return pitch_stats
    neutral = dict(pitch_stats)
    hr = _number(pitch_stats, "hr")
    neutral["hr"] = hr / home_half(factors["hr"])
    neutral["h"] = (_number(pitch_stats, "h") - hr) / home_half(factors["hit"]) + neutral["hr"]
    return neutral


def true_talent_hitter_rates(hit_stats):
    """
    The hitter card pulled toward his Statcast expected stats.
    Hits move HITTER_TRUE_TALENT_WEIGHT of the way from actual to xAVG * AB, and total
    bases the same share of the way to xSLG * AB. Home runs and the other hits are each
    scaled to land both targets; singles, doubles and triples keep their mix.
    Strikeouts, walks and hit-by-pitches stay actual. Without xAVG, xSLG and AB,
    or when the targets cannot be met with no negative rates, the card is actual.
    """
    rates = hitter_rates(hit_stats)
    if rates is None:
        return None
    xavg = _optional_float(hit_stats, "xavg")
    xslg = _optional_float(hit_stats, "xslg")
    ab = _number(hit_stats, "ab")
    if xavg is None or xslg is None or ab <= 0:
        return rates

    pa = _number(hit_stats, "pa")
    other = _number(hit_stats, "1b") + _number(hit_stats, "2b") + _number(hit_stats, "3b")
    hr = _number(hit_stats, "hr")
    other_bases = _number(hit_stats, "1b") + 2 * _number(hit_stats, "2b") + 3 * _number(hit_stats, "3b")
    hits = other + hr
    bases = other_bases + 4 * hr
    w = HITTER_TRUE_TALENT_WEIGHT
    target_hits = hits + w * (xavg * ab - hits)
    target_bases = bases + w * (xslg * ab - bases)

    if other > 0 and hr > 0:
        bases_per_other = other_bases / other
        hr_scale = (target_bases - bases_per_other * target_hits) / (hr * (4 - bases_per_other))
        other_scale = (target_hits - hr_scale * hr) / other
    elif hits > 0:
        hr_scale = other_scale = target_hits / hits
    else:
        return rates
    if hr_scale < 0 or other_scale < 0:
        return rates

    blended = dict(rates)
    for key in ("single", "double", "triple"):
        blended[key] = rates[key] * other_scale
    blended["hr"] = rates["hr"] * hr_scale
    blended["bip_out"] = 1 - sum(value for key, value in blended.items() if key != "bip_out")
    if blended["bip_out"] < 0 or pa <= 0:
        return rates
    return blended


def true_talent_pitcher_rates(pitch_stats):
    """
    The pitcher card pulled toward a fielding-independent line.
    Home runs move PITCHER_TRUE_TALENT_WEIGHT of the way to LEAGUE_HR_PER_FB on his
    fly balls (left actual without a fly-ball count). Hits on the remaining balls in play
    move the same share of the way from his BABIP to LEAGUE_BABIP.
    Strikeouts, walks and hit batters stay actual.
    """
    rates = pitcher_rates(pitch_stats)
    if rates is None:
        return None
    tbf = _number(pitch_stats, "tbf")
    so = _number(pitch_stats, "so")
    bb = _number(pitch_stats, "bb")
    hbp = _number(pitch_stats, "hbp")
    hr = _number(pitch_stats, "hr")
    hits = _number(pitch_stats, "h") - hr
    w = PITCHER_TRUE_TALENT_WEIGHT

    fly_balls = _number(pitch_stats, "fb")
    blended_hr = hr + w * (fly_balls * LEAGUE_HR_PER_FB - hr) if fly_balls > 0 else hr

    balls_in_play = tbf - so - bb - hbp - hr
    if balls_in_play <= 0:
        return rates
    babip = hits / balls_in_play
    blended_babip = babip + w * (LEAGUE_BABIP - babip)
    blended_in_play = max(tbf - so - bb - hbp - blended_hr, 0.0)

    blended = dict(rates)
    blended["hr"] = blended_hr / tbf
    blended["h"] = blended_babip * blended_in_play / tbf
    return blended


def regress_split(split_rates, overall_rates, n):
    """
    One platoon split regressed toward the overall card:
    regressed = (n * split + PLATOON_REGRESSION_PA * overall) / (n + PLATOON_REGRESSION_PA),
    then renormalized so the rates sum to 1. n is the split's PA or BF.
    Pitcher rates leave out the outs in play, so that remainder is regressed the same way
    and counts toward the sum. A split with no PA or BF is the overall card.
    """
    if overall_rates is None:
        return None
    if not split_rates or n <= 0:
        return dict(overall_rates)

    r = PLATOON_REGRESSION_PA
    regressed = {key: (n * split_rates[key] + r * overall) / (n + r) for key, overall in overall_rates.items()}
    remainder = (n * (1 - sum(split_rates.values())) + r * (1 - sum(overall_rates.values()))) / (n + r)
    total = sum(regressed.values()) + max(remainder, 0.0)
    return {key: rate / total for key, rate in regressed.items()}


def split_count(split_stats, key):
    """The split's PA or BF, 0 when the split is missing."""
    return int(_number(split_stats or {}, key))


def hitter_split_rates(split_stats, overall_rates):
    """Hitter rates versus one pitcher hand, regressed by the split's plate appearances."""
    return regress_split(hitter_rates(split_stats), overall_rates, split_count(split_stats, "pa"))


def pitcher_split_rates(split_stats, overall_rates):
    """Pitcher rates versus one batter side, regressed by the split's batters faced."""
    return regress_split(pitcher_rates(split_stats), overall_rates, split_count(split_stats, "tbf"))


def platoon_cell(batter_side, pitcher_hand):
    """The league handedness cell for a batter hitting from batter_side against a pitcher throwing pitcher_hand, as LvR."""
    if batter_side not in ("L", "R") or pitcher_hand not in ("L", "R"):
        return None
    return f"{batter_side}v{pitcher_hand}"


def league_platoon_cells(rows):
    """
    The season's league line in each handedness cell, from every hitter's splits.
    rows are (Player.bats, PlayerStatSeason.split_stats). A batter counts on the side he
    hits from, so a switch hitter's line against left-handers is in the right-handed cell.
    Each cell is {"pa": its plate appearances, and the eight hitter rates}; a cell nobody hit in is left out.
    """
    totals = {}
    for bats, split_stats in rows:
        for hand, key in (("L", "bat_vs_lhp"), ("R", "bat_vs_rhp")):
            split = (split_stats or {}).get(key)
            cell = platoon_cell(batting_side(bats, hand), hand)
            if not split or cell is None:
                continue
            summed = totals.setdefault(cell, {})
            for stat in PLATOON_COUNT_STATS:
                summed[stat] = summed.get(stat, 0.0) + _number(split, stat)
    cells = {}
    for cell, summed in sorted(totals.items()):
        rates = hitter_rates(summed)
        if rates is not None:
            cells[cell] = dict(rates, pa=int(summed["pa"]))
    return cells


def platoon_baselines(cells):
    """
    {"overall": the league line, "cells": {cell: its line}} from stored league_platoon_cells,
    with the overall line the PA-weighted mean of the four cells. None unless all four
    cells have PLATOON_CELL_MIN_PA, so a thin season leaves the league edge out.
    """
    if not cells or any((cells.get(cell) or {}).get("pa", 0) < PLATOON_CELL_MIN_PA for cell in PLATOON_CELLS):
        return None
    total = sum(cells[cell]["pa"] for cell in PLATOON_CELLS)
    lines = {cell: {key: cells[cell][key] for key in HITTER_RATE_KEYS} for cell in PLATOON_CELLS}
    overall = {key: sum(cells[cell]["pa"] * lines[cell][key] for cell in PLATOON_CELLS) / total for key in HITTER_RATE_KEYS}
    return {"overall": overall, "cells": lines}


def pitcher_view(hitter_shaped):
    """A hitter-keyed line in the pitcher card's keys: h is the hits that are not home runs."""
    return {
        "k": hitter_shaped["k"],
        "bb": hitter_shaped["bb"],
        "hbp": hitter_shaped["hbp"],
        "hr": hitter_shaped["hr"],
        "h": hitter_shaped["single"] + hitter_shaped["double"] + hitter_shaped["triple"],
    }


def _odds(rate):
    return rate / (1 - rate)


def _from_odds(odds):
    return odds / (1 + odds)


def _shift(rates, toward, away):
    """
    Each rate's odds times odds(toward) / odds(away), the way log5 moves a rate.
    Hitter rates keep bip_out as the remainder; either kind is scaled down if the events pass 1.
    """
    events = [key for key in rates if key != "bip_out"]
    shifted = {}
    for key in events:
        rate = rates[key]
        if rate <= 0 or rate >= 1 or not 0 < toward[key] < 1 or not 0 < away[key] < 1:
            shifted[key] = rate
        else:
            shifted[key] = _from_odds(_odds(rate) * _odds(toward[key]) / _odds(away[key]))
    total = sum(shifted.values())
    if total > 1:
        shifted = {key: rate / total for key, rate in shifted.items()}
        total = 1.0
    if "bip_out" in rates:
        shifted["bip_out"] = 1 - total
    return shifted


def _cell_lines(rates, baselines, cell):
    """The overall and cell lines in the keys `rates` uses."""
    overall, line = baselines["overall"], baselines["cells"][cell]
    if "bip_out" in rates or "single" in rates:
        return overall, line
    return pitcher_view(overall), pitcher_view(line)


def add_platoon_edge(rates, baselines, cell):
    """Rates moved by the league's edge in this handedness cell. Hitter or pitcher rates."""
    overall, line = _cell_lines(rates, baselines, cell)
    return _shift(rates, line, overall)


def remove_platoon_edge(rates, baselines, cell):
    """Rates with the league's edge in this handedness cell taken back out. Undoes add_platoon_edge."""
    overall, line = _cell_lines(rates, baselines, cell)
    return _shift(rates, overall, line)


def batting_side(bats, throws):
    """
    The side a batter hits from against a pitcher who throws `throws`.
    A switch hitter bats from the side opposite the pitcher's arm. None when it cannot be known.
    """
    if bats == SWITCH_HITTER:
        return {"L": "R", "R": "L"}.get(throws)
    if bats in ("L", "R"):
        return bats
    return None


def plate_appearance_rates(batter_card, pitcher_card, bats, throws, platoon=None):
    """
    The rates to send to the engine's /step for one plate appearance:
    {"hitter_rates": the batter's split versus the pitcher's throwing hand,
     "pitcher_rates": the pitcher's split versus the side the batter hits from}.
    `bats` is the batter's Player.bats (L, R, or S for a switch hitter) and `throws` the
    pitcher's Player.throws. When a hand is unknown, or the card has no split, the
    overall card is used. The game puts hitter_rates on the batter's lineup card and
    pitcher_rates on the pitcher's card in the state it sends.
    `platoon` is the card season's platoon_baselines. When both splits are used, each
    carries the league's edge for this handedness cell, and log5 would add the two;
    the pitcher's split gives its copy back so the edge counts once.
    """
    side = batting_side(bats, throws)
    hitter_split = {
        "L": batter_card.hitter_rates_vs_lhp,
        "R": batter_card.hitter_rates_vs_rhp,
    }.get(throws)
    pitcher_split = {
        "L": pitcher_card.pitcher_rates_vs_lhh,
        "R": pitcher_card.pitcher_rates_vs_rhh,
    }.get(side)
    if platoon and hitter_split and pitcher_split:
        pitcher_split = remove_platoon_edge(pitcher_split, platoon, platoon_cell(side, throws))
    return {
        "hitter_rates": hitter_split or batter_card.hitter_rates,
        "pitcher_rates": pitcher_split or pitcher_card.pitcher_rates,
    }


def batted_ball_rates(stats):
    """
    Ground-ball, fly-ball and line-drive shares of batted balls, from FanGraphs GB/FB/LD counts.
    Works on hitting or pitching stats. None when the payload has no batted balls; the engine
    then uses league rates.
    """
    if not stats:
        return None
    counts = {key: _number(stats, key) for key in ("gb", "fb", "ld")}
    total = sum(counts.values())
    if total <= 0:
        return None
    return {key: count / total for key, count in counts.items()}


# 2026 MLB (FanGraphs): the median batters faced per start among the 99 pitchers who only
# started (10 or more starts), and per appearance among the 197 who only relieved (20 or more).
LEAGUE_BATTERS_PER_START = 22.8
LEAGUE_BATTERS_PER_RELIEF = 4.1
# Starts (or relief appearances) it takes for his own rate to stand alone. Fewer lean on the league.
FULL_SAMPLE_OUTINGS = 10
# A starter in the bullpen is the long man. Until he has relief outings of his own, his relief
# line leans on this share of his start line instead of the one-inning league rate. Half a start
# is a little longer than MLB uses its long men, so clubs built for Strat-O-Matic usage have arms.
STARTER_RELIEF_SHARE = 0.5


def _batters_by_role(pitch_stats, starts, relief_appearances):
    """
    His batters faced in starts and in relief. FanGraphs splits innings by role, not
    batters, so batters follow his innings. With no innings split, a pitcher who did
    both gets the league rate for each relief appearance and the rest go to his starts.
    """
    batters = _number(pitch_stats, "tbf")
    start_innings = fg_innings(pitch_stats.get("start_minusip"))
    relief_innings = fg_innings(pitch_stats.get("relief_minusip"))
    if start_innings + relief_innings > 0:
        start_batters = batters * start_innings / (start_innings + relief_innings)
    elif not relief_appearances:
        start_batters = batters
    elif not starts:
        start_batters = 0.0
    else:
        start_batters = max(batters - relief_appearances * LEAGUE_BATTERS_PER_RELIEF, 0.0)
    return start_batters, batters - start_batters


def _stamina(batters, outings, prior):
    """Batters per outing, regressed toward the prior until he has a full sample of outings."""
    if outings <= 0:
        return round(prior, 2)
    weight = min(outings / FULL_SAMPLE_OUTINGS, 1.0)
    return round(prior * (1 - weight) + batters / outings * weight, 2)


def fatigue_profile(pitch_stats):
    """
    The sample the engine draws the fatigue line from, in batters faced.
    start_batters is his batters per start and relief_batters his batters per relief
    appearance, so a swingman's relief outings do not shorten his starts, an opener's
    short starts stay short, and a bulk reliever keeps his long relief outings. A starter
    with few relief outings is a long man in relief: half his start line.
    A pitcher who started at least half his games is shown as a starter.
    """
    if not pitch_stats:
        return None

    games = int(_number(pitch_stats, "g"))
    starts = int(_number(pitch_stats, "gs"))
    relief_appearances = max(games - starts, 0)
    start_batters, relief_batters = _batters_by_role(pitch_stats, starts, relief_appearances)
    start_stamina = _stamina(start_batters, starts, LEAGUE_BATTERS_PER_START)
    relief_prior = LEAGUE_BATTERS_PER_RELIEF
    if starts:
        relief_prior = max(relief_prior, STARTER_RELIEF_SHARE * start_stamina)

    return {
        "role": "starter" if games > 0 and starts * 2 >= games else "reliever",
        "age": int(_number(pitch_stats, "age")),
        "starts": starts,
        "relief_appearances": relief_appearances,
        "start_batters": start_stamina,
        "relief_batters": _stamina(relief_batters, relief_appearances, relief_prior),
    }


def fg_innings(value):
    """FanGraphs writes innings as whole.outs, so 300.1 is 300 and one third."""
    if value in (None, ""):
        return 0.0
    value = float(value)
    whole = int(value)
    outs = round((value - whole) * 10)
    return whole + outs / 3


def fielding_from_stats(fielding_stats):
    """Map stored FanGraphs fielding rows to {position: (innings, fielding runs)} for fielding positions."""
    fielding = {}
    for position, row in (fielding_stats or {}).items():
        if position not in DEFENSE_POSITIONS:
            continue
        innings = fg_innings(row.get("inn"))
        if innings <= 0:
            continue
        fielding[position] = (innings, fielding_runs(position, row))
    return fielding


def fielding_runs(position, row):
    """FRP, averaged with DRS at second, third and short when the row has DRS."""
    frp = _number(row, "frp")
    if position not in DRS_BLEND_POSITIONS or row.get("drs") in (None, ""):
        return frp
    return (frp + _number(row, "drs")) / 2


def positions_from_fielding(*fielding_rows):
    """Positions with defensive innings in any of the stored FanGraphs fielding rows."""
    played = set()
    for row in fielding_rows:
        played.update(fielding_from_stats(row))
    return played


def _remember_played(player, card_season, played):
    try:
        player._played_positions = (card_season, played)
    except (AttributeError, TypeError):
        return False
    return True


def _remember_fielding(player, card_season, fielding_stats):
    try:
        player._card_fielding = (card_season, fielding_stats)
    except (AttributeError, TypeError):
        return False
    return True


def card_fielding(player, card_season):
    """(True, fielding_stats) once load_played_positions has remembered this card season. The stats may be None."""
    cached = getattr(player, "_card_fielding", None)
    if cached is None or cached[0] != card_season:
        return False, None
    return True, cached[1]


def load_played_positions(players, card_season):
    """
    Remember played positions for these players in one query.
    A player with no fielding row in the window is remembered as None.
    """
    if card_season is None:
        return
    pending = []
    for player in players:
        if player is None or not getattr(player, "pk", None):
            continue
        cached = getattr(player, "_played_positions", None)
        if cached is not None and cached[0] == card_season:
            continue
        pending.append(player)
    if not pending:
        return

    from ulmg import models

    start = card_season - QUALIFYING_YEARS + 1
    grouped = {}
    rows = models.PlayerStatSeason.objects.filter(
        player_id__in=[player.pk for player in pending],
        classification="1-mlb",
        is_career=False,
        season__gte=start,
        season__lte=card_season,
    ).values_list("player_id", "season", "fielding_stats")
    for player_id, season, stats in rows:
        grouped.setdefault(player_id, []).append((season, stats))
    for player in pending:
        seasons = grouped.get(player.pk, [])
        loaded = [stats for _season, stats in seasons if stats]
        _remember_played(player, card_season, positions_from_fielding(*loaded) if loaded else None)
        card_row = next((stats for season, stats in seasons if season == card_season), None)
        _remember_fielding(player, card_season, card_row)


def played_positions(player, card_season):
    """
    Positions with innings in the QUALIFYING_YEARS MLB seasons ending at card_season.
    None when those seasons have no fielding row, so a card with nothing loaded
    keeps the rating list.
    """
    if player is None or not getattr(player, "pk", None) or card_season is None:
        return None
    cached = getattr(player, "_played_positions", None)
    if cached is None or cached[0] != card_season:
        load_played_positions([player], card_season)
        cached = getattr(player, "_played_positions", None)
    if cached is None or cached[0] != card_season:
        return None
    return cached[1]


def position_rating(runs, innings):
    """Fielding runs per inning, scaled to a full season and regressed toward average."""
    return runs * FULL_SEASON_INNINGS / (innings + DEFENSE_REGRESSION_INNINGS)


def primary_position(fielding):
    """The position with the most innings, or None for a player with no fielding row."""
    if not fielding:
        return None
    return max(DEFENSE_POSITIONS, key=lambda pos: (fielding.get(pos, (0, 0))[0], -DEFENSE_POSITIONS.index(pos)))


def spectrum_anchor(fielding):
    """The spectrum position he played the most, or None when he only played 1B and/or C."""
    played = [position for position in SPECTRUM_POSITIONS if position in (fielding or {})]
    if not played:
        return None
    return max(played, key=lambda position: (fielding[position][0], -SPECTRUM_POSITIONS.index(position)))


def infield_anchor(fielding):
    """The 2B, 3B, or SS he played the most, or None when he never played them."""
    played = [position for position in INFIELD_RANGE_POSITIONS if position in (fielding or {})]
    if not played:
        return None
    return max(played, key=lambda position: (fielding[position][0], -INFIELD_RANGE_POSITIONS.index(position)))


def _spectrum_ratings(anchor, base_rating, fielding):
    """Slotted runs from one anchor. Catcher is left unset."""
    ratings = {}
    for slot in DEFENSE_POSITIONS:
        if slot == CATCHER:
            continue
        spectrum = base_rating + SPECTRUM_GAINS[slot] - SPECTRUM_GAINS[anchor]
        if slot == anchor:
            rating = base_rating
        elif slot in fielding:
            innings, runs = fielding[slot]
            rating = (runs * FULL_SEASON_INNINGS + DEFENSE_REGRESSION_INNINGS * spectrum) / (
                innings + DEFENSE_REGRESSION_INNINGS
            )
        else:
            rating = spectrum
        ratings[slot] = _one_decimal(rating)
    return ratings


def _infield_ratings_from_play(fielding):
    """2B, 3B, and SS from innings actually played there.

    The most-played of those is rated from its own innings, and the other two
    slide from that rating. All three are None when he never played them.
    An outfield rating is not mixed in.
    """
    blank = {position: None for position in INFIELD_RANGE_POSITIONS}
    anchor = infield_anchor(fielding)
    if anchor is None:
        return blank
    base = position_rating(fielding[anchor][1], fielding[anchor][0])
    rated = _spectrum_ratings(anchor, base, fielding)
    return {position: rated[position] for position in INFIELD_RANGE_POSITIONS}


def defense_ratings(fielding, played=None):
    """
    Slotted defense runs at every position, to one decimal.
    Catcher is rated only from catcher innings and is None for a player who never caught.
    First base and catcher do not anchor the spectrum. A player who only played those
    is rated only there. Innings at 2B, 3B, SS, LF, CF, or RF anchor the spectrum.
    An outfield anchor fills the outfield and first base. 2B, 3B, and SS stay empty
    unless he played one of them in the card season, or played is given and names
    one of them from the qualifying window. Card-season innings at those spots
    rate them from that play; window innings with none in the card season keep
    the card-season spectrum score. The most-played of those then anchors the
    other two. When his most-played position is 1B or C, first-base innings stay his
    scooping rating instead of being blended into the anchor.
    A player with no fielding row is a 0 first baseman.
    """
    if not fielding:
        ratings = _spectrum_ratings(FIRST_BASE, 0.0, {})
        ratings[CATCHER] = None
        return ratings

    ratings = {position: None for position in DEFENSE_POSITIONS}
    if CATCHER in fielding:
        innings, runs = fielding[CATCHER]
        ratings[CATCHER] = _one_decimal(position_rating(runs, innings))

    anchor = spectrum_anchor(fielding)
    primary = primary_position(fielding)
    if anchor is None:
        if FIRST_BASE in fielding:
            innings, runs = fielding[FIRST_BASE]
            ratings[FIRST_BASE] = _one_decimal(position_rating(runs, innings))
        return ratings

    base_rating = position_rating(fielding[anchor][1], fielding[anchor][0])
    ratings.update(_spectrum_ratings(anchor, base_rating, fielding))
    if FIRST_BASE in fielding and primary in (FIRST_BASE, CATCHER):
        innings, runs = fielding[FIRST_BASE]
        ratings[FIRST_BASE] = _one_decimal(position_rating(runs, innings))
    if anchor in OUTFIELD_POSITIONS:
        window_infield = played is not None and set(played) & set(INFIELD_RANGE_POSITIONS)
        # Card-season innings rate the infield from that play. Window innings with
        # none in the card season keep the card-season spectrum score.
        if infield_anchor(fielding) is not None or not window_infield:
            ratings.update(_infield_ratings_from_play(fielding))
    return ratings


def _one_decimal(value):
    # Adding 0.0 turns a rounded -0.0 into 0.0 so the card never prints "-0.0".
    return round(value, 1) + 0.0


def sim_defense(card_runs):
    """The engine sums nine fielders and moves 0.002 of a plate appearance per point, so it takes runs / 10."""
    return card_runs / 10


def playing_primary(card, player=None):
    """The position eligibility follows: the card's primary, else the player's listed position."""
    primary = getattr(card, "primary_position", None) if card is not None else None
    if primary:
        return primary
    raw = ""
    if player is not None and getattr(player, "position", None):
        raw = player.position.upper()
    if raw in ("C", "1B", "2B", "3B", "SS", "LF", "CF", "RF", "DH"):
        return raw
    if raw in ("OF", "OF-P"):
        return "CF"
    if raw in ("IF", "IF-P", "IF-OF"):
        return "SS"
    if raw == "DH-P":
        return "DH"
    return None


def eligible_positions(primary, defense, throws=None, played=None):
    """
    Defensive positions a manager may slot him at. DH is always added by the lineup.
    An outfielder is always listed at first base and the outfield, and at 2B, 3B, or SS
    when he has a rating there.
    A primary first baseman or catcher is listed only where he has a rating, so scooping
    and catching do not qualify him elsewhere. A left-handed thrower is never listed at
    2B, 3B, SS, or C.
    When played is given, only those positions remain. It is the positions with innings
    in the last QUALIFYING_YEARS. A player in that set at CF may also play LF and RF.
    The corner keeps the rating already stored for it, and the move adds no penalty.
    None leaves this list unchanged.
    """
    defense = defense or {}
    if primary in (CATCHER, FIRST_BASE):
        listed = [position for position in DEFENSE_POSITIONS if defense.get(position) is not None]
        if primary == FIRST_BASE and FIRST_BASE not in listed:
            listed = [position for position in DEFENSE_POSITIONS if position == FIRST_BASE or position in listed]
    elif primary in OUTFIELD_POSITIONS:
        listed = []
        for position in DEFENSE_POSITIONS:
            if position in OUTFIELD_POSITIONS or position == FIRST_BASE:
                listed.append(position)
                continue
            if position == CATCHER:
                continue
            runs = slotted_runs(defense, primary, position)
            if runs is not None:
                listed.append(position)
    elif primary in INFIELD_POSITIONS:
        listed = ["1B", "2B", "3B", "SS", "LF", "CF", "RF"]
        if defense.get(CATCHER) is not None:
            listed = [CATCHER, *listed]
    else:
        listed = [position for position in DEFENSE_POSITIONS if defense.get(position) is not None]
        listed = listed or ["1B", "2B", "3B", "SS", "LF", "CF", "RF"]
    if throws == "L":
        listed = [position for position in listed if position not in LEFTY_BLOCKED_POSITIONS]
    if played is not None:
        allowed = set(played)
        if "CF" in allowed:
            allowed.update(CORNER_OUTFIELD)
        listed = [position for position in listed if position in allowed]
    return listed


def cannot_play(player, position, defense, primary, season):
    """
    Why he cannot be filed at position, or None. DH is always allowed.
    A position he has not played in the last QUALIFYING_YEARS is refused when
    his fielding rows for that window are loaded. LF and RF are not refused
    on that basis when he qualified at CF.
    """
    if position in (None, "DH"):
        return None
    name = player.name
    if getattr(player, "throws", None) == "L" and position in LEFTY_BLOCKED_POSITIONS:
        return f"{name} throws left and cannot play {position}."
    if position == CATCHER and (defense or {}).get(CATCHER) is None:
        return f"{name} has no catcher rating for {season - 1} and cannot play {CATCHER}."
    played = played_positions(player, season - 1) if season is not None else None
    if position not in eligible_positions(primary, defense, getattr(player, "throws", None), played):
        if played is not None and position not in played:
            return f"{name} has not played {position} in the last {QUALIFYING_YEARS} years."
        return f"{name} cannot play {position}."
    return None


def slotted_runs(defense, primary, position):
    """Stored spectrum runs at a position, with the infielder-to-outfield penalty applied once."""
    if not defense or defense.get(position) is None:
        return None
    penalty = INF_TO_OF_PENALTY if primary in INFIELD_POSITIONS and position in OUTFIELD_POSITIONS else 0
    return round(defense[position] - penalty, 1) + 0.0


def shown_defense(defense, primary, throws=None, played=None):
    """Eligible positions that have a rating, in display order, after the outfield penalty."""
    rows = []
    for position in eligible_positions(primary, defense, throws, played):
        runs = slotted_runs(defense, primary, position)
        if runs is None:
            continue
        rows.append((position, runs))
    return rows


def format_defense_display(rows):
    """Roster Def text for carded positions: 'C +5.5, RF -0.4'. None with no glove."""
    if not rows:
        return None
    parts = []
    for position, runs in rows:
        sign = "+" if runs > 0 else ""
        parts.append(f"{position} {sign}{runs:.1f}")
    return ", ".join(parts)
