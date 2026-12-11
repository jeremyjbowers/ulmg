# ABOUTME: The card a manager reads while setting a lineup or a starter.
# ABOUTME: A hitter is three lines: the summary, vsL and vsR slashes, and defense. A glove of -10 runs or worse is emergency only.

import math
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from ulmg import cards, models, usage

# Speed runs about 0 to 10. Zero on the card is an average 5:
# a 27 ft/s sprint, or a FanGraphs Spd of 5 when the line has no sprint speed.
SPD_AVERAGE = 5

# A hitter's card splits down the middle. The left half is washed by what his vsL
# line produces against a league-average left-hander in a neutral park, and the
# right half by his vsR line against a right-hander: each line's wOBA over the
# league line's. The card is already park-neutral and blended, and the glove is
# left out, since the defense line shows each position he can play.
# Forty points of wOBA either side is the full wash, about 30 points of wRC+.
# A pitcher's card is one color: the league line's wOBA minus the wOBA a
# league-average hitter produces against his engine card in a neutral park.
# His vs LHH and vs RHH lines mix by how often pitchers with his arm face a
# left-handed hitter. The same forty points of wOBA is the full wash.
# The summary line still shows FanGraphs WAR per 600 plate appearances.
WOBA_SPAN = 0.040
PA_PER_RATE = 600

# wOBA linear weights per plate appearance (FanGraphs Guts, 2024, rounded). The wash
# compares two lines with the same weights, so a season's drift barely moves it.
WOBA_WEIGHTS = {"bb": 0.69, "hbp": 0.72, "single": 0.88, "double": 1.25, "triple": 1.59, "hr": 2.05}

# The engine's log5 baseline, per plate appearance (engine/src/sim.rs).
# A pitcher who matches it hands the hitter's rates back. h is hits that are not home runs.
ENGINE_LEAGUE_PITCHER = {"k": 0.226, "bb": 0.084, "hbp": 0.011, "hr": 0.031, "h": 0.192}

# The darkest green and the reddest pink a card takes. Both stay light enough to read.
PALE_GREEN = (198, 228, 208)
LIGHT_PINK = (250, 214, 220)

# An average half stays white. The divider between the halves is the card border's gray.
WHITE = "#ffffff"
DIVIDER = "#d1d5db"

# A shown defensive rating of this or worse, in runs, is not a normal button.
# -10 itself is emergency. The button stays available under Emergency only.
EMERGENCY_DEFENSE = -10


def load(players, season):
    """Card-season stats and cards for many players: ({id: (hit, pitch)}, {id: Card})."""
    players = list(players)
    stats = usage.card_stats_by_player(players, season)
    stored = {
        row.player_id: row
        for row in models.Card.objects.filter(
            player_id__in=[player.id for player in players],
            season=season - 1,
        )
    }
    cards.load_played_positions(players, season - 1)
    line = models.LeaguePlatoonLine.objects.filter(season=season - 1).first()
    for card in stored.values():
        card._league_cells = line.cells if line else {}
    return stats, stored


def hitter_card(player, hit, card):
    """Name, hand, the slash, homers and steals, plus PA, speed and WAR. The card is washed in halves: vsL left, vsR right."""
    hit = hit or {}
    versus_left = _platoon_side(card, card.hitter_rates_vs_lhp if card is not None else None)
    versus_right = _platoon_side(card, card.hitter_rates_vs_rhp if card is not None else None)
    left_above, right_above = split_woba_above_average(card)
    shade_vs_l = hitter_shade(left_above)
    shade_vs_r = hitter_shade(right_above)
    played = cards.played_positions(player, card.season) if card is not None else None
    rows = _defense_rows(card, player, played)
    return {
        "player": player,
        "kind": "h",
        "pa_label": _plate_appearances(hit),
        "war_label": _decimal(hit.get("war"), 1),
        "rate_label": _rate_label(hit),
        "wrc_label": _wrc(hit, card),
        "slash": _slash(card),
        "hr_label": _count_label(hit, "hr"),
        "sb_label": _count_label(hit, "sb"),
        "slash_vs_l": versus_left["slash"],
        "slash_vs_r": versus_right["slash"],
        "shade_vs_l": shade_vs_l,
        "shade_vs_r": shade_vs_r,
        "halves": card_halves(shade_vs_l, shade_vs_r),
        "defense_label": _defense(card, player, played),
        "defense_rows": rows,
        "speed_label": speed_label(card.spd if card is not None else None),
        "positions": _lineup_positions(card, player, played),
        "emergency_positions": [row["position"] for row in rows if row["emergency"]],
        "shade": None,
    }


def pitcher_card(player, pitch, card, designation=None, card_season=None, relieved=None):
    """
    What a pitcher's card shows. A reliever's innings max is 1.25x at 60
    innings and 1.5x at 70, the same table the usage ledger enforces.
    designation is rotation or bullpen. With none, the card season's role
    stands in until a counter exists. card_season is the MLB year of pitch.
    relieved says whether the qualifying window has a relief appearance.
    With none, and the starter relief rule on for that year, the window is read.
    """
    pitch = pitch or {}
    if designation not in usage.DESIGNATIONS:
        designation = shown_designation(pitch, None)
    if (
        relieved is None
        and card_season is not None
        and getattr(player, "pk", None)
        and usage._relief_rule_on(card_season)
    ):
        relieved = usage.relieved_in_window(player, card_season)
    caps = usage.caps_from_stats({}, pitch, card_season=card_season, relieved=relieved)
    return {
        "player": player,
        "kind": "p",
        "starts_label": _starts(pitch, caps),
        "innings_label": _innings(pitch, caps),
        "xfip_label": _decimal(pitch.get("xfip"), 2),
        "era_label": _decimal(pitch.get("era"), 2),
        "wins_label": _count_label(pitch, "w"),
        "whip_label": _decimal(pitch.get("whip"), 2),
        "war_label": _decimal(pitch.get("war"), 1),
        "k9_label": _decimal(pitch.get("k_9"), 1),
        "bb9_label": _decimal(pitch.get("bb_9"), 1),
        "shade": pitcher_shade(pitcher_woba_above_average(card, player.throws)),
        "designation": designation,
        "starts": usage._count(pitch, "gs"),
    }


def shown_designation(pitch, confined):
    """
    The Starter or Reliever button.
    A pitcher who never started stays a reliever: he has no starts to give.
    Anyone who did start shows as a starter until a stored bullpen
    designation names him a reliever. That is also how a swingman's cap starts.
    """
    pitch = pitch or {}
    # No starts on the card means no starts to give, so the button stays Reliever.
    if usage._count(pitch, "g") > 0 and usage._count(pitch, "gs") == 0:
        return usage.BULLPEN
    if confined is True:
        return usage.BULLPEN
    return usage.ROTATION


def shade_color(score):
    """A background for a score from -1 (below average) to 1 (above). 0 is no wash."""
    score = max(-1.0, min(1.0, float(score)))
    if score == 0:
        return None
    target = PALE_GREEN if score > 0 else LIGHT_PINK
    amount = abs(score) ** 0.5
    channels = tuple(round(255 + (channel - 255) * amount) for channel in target)
    return "#{:02x}{:02x}{:02x}".format(*channels)


def war_per_600(hit):
    """FanGraphs WAR scaled to 600 plate appearances. None without both WAR and PA."""
    hit = hit or {}
    war = _stat_number(hit.get("war"))
    pa = _stat_number(hit.get("pa"))
    if war is None or pa is None or pa <= 0:
        return None
    return war * PA_PER_RATE / pa


def woba(rates):
    """wOBA per plate appearance for a line in the engine's hitter keys."""
    return sum(weight * (rates.get(key) or 0) for key, weight in WOBA_WEIGHTS.items())


def _log5(batter, pitcher, league):
    """Odds-ratio matchup, as the engine rolls it. A pitcher equal to the league rate returns the batter's rate."""
    league_odds = league / (1.0 - league) if league != 1 else math.inf
    if league_odds == 0:
        return min(1.0, max(0.0, batter))
    batter_odds = batter / (1.0 - batter) if batter != 1 else math.inf
    pitcher_odds = pitcher / (1.0 - pitcher) if pitcher != 1 else math.inf
    combined = batter_odds * pitcher_odds / league_odds
    if not math.isfinite(combined):
        return 1.0
    return combined / (1.0 + combined)


def allowed_line(hitter, pitcher):
    """
    The hitter's line against this pitcher in a neutral park, glove left out.
    Each rate is log5 against the engine's league line. Hits that are not home runs
    keep the hitter's single, double and triple mix. Events that pass one plate
    appearance are scaled back, the way the engine does before the park.
    """
    hitter = hitter or {}
    pitcher = pitcher or {}
    non_hr = (hitter.get("single") or 0) + (hitter.get("double") or 0) + (hitter.get("triple") or 0)
    matched = {
        "k": _log5(hitter.get("k") or 0, pitcher.get("k") or 0, ENGINE_LEAGUE_PITCHER["k"]),
        "bb": _log5(hitter.get("bb") or 0, pitcher.get("bb") or 0, ENGINE_LEAGUE_PITCHER["bb"]),
        "hbp": _log5(hitter.get("hbp") or 0, pitcher.get("hbp") or 0, ENGINE_LEAGUE_PITCHER["hbp"]),
        "hr": _log5(hitter.get("hr") or 0, pitcher.get("hr") or 0, ENGINE_LEAGUE_PITCHER["hr"]),
        "h": _log5(non_hr, pitcher.get("h") or 0, ENGINE_LEAGUE_PITCHER["h"]),
    }
    total = sum(matched.values())
    if total >= 1:
        scale = 1.0 / total
        matched = {key: rate * scale for key, rate in matched.items()}
    hits = matched["h"]
    if non_hr <= 1e-12:
        single, double, triple = hits, 0.0, 0.0
    else:
        single = hits * (hitter.get("single") or 0) / non_hr
        double = hits * (hitter.get("double") or 0) / non_hr
        triple = hits * (hitter.get("triple") or 0) / non_hr
    return {
        "k": matched["k"],
        "bb": matched["bb"],
        "hbp": matched["hbp"],
        "single": single,
        "double": double,
        "triple": triple,
        "hr": matched["hr"],
    }


def _league_cells(card):
    """The card season's league platoon cells, remembered on the card. load() reads them once for every card."""
    cells = getattr(card, "_league_cells", None)
    if cells is None:
        line = models.LeaguePlatoonLine.objects.filter(season=card.season).first()
        cells = line.cells if line else {}
        card._league_cells = cells
    return cells


def _league_hitter(card):
    """
    (cells, rate vector, wOBA) for the card season's league line.
    The rate vector is the plate-appearance-weighted mean of the cells.
    None when the line is missing or empty.
    """
    cells = _league_cells(card)
    total = sum((cell or {}).get("pa", 0) for cell in cells.values())
    if total <= 0:
        return None
    rates = {}
    for key in ("k", "bb", "hbp", "single", "double", "triple", "hr", "bip_out"):
        rates[key] = sum(
            (cell or {}).get("pa", 0) * ((cell or {}).get(key) or 0) for cell in cells.values()
        ) / total
    return cells, rates, woba(rates)


def split_woba_above_average(card):
    """
    (vsL, vsR): each platoon line's wOBA against a league-average pitcher of that hand
    in a neutral park, less the league line's. A missing split uses the overall card.
    (None, None) without a card, a line, or the card season's league platoon line.
    """
    if card is None:
        return (None, None)
    league = _league_hitter(card)
    if league is None:
        return (None, None)
    league_woba = league[2]
    values = []
    for rates in (card.hitter_rates_vs_lhp, card.hitter_rates_vs_rhp):
        line = rates or card.hitter_rates
        values.append(woba(line) - league_woba if line else None)
    return tuple(values)


def _share_versus_lhh(cells, throws):
    """How often pitchers with his arm faced a left-handed hitter. An unknown arm uses every pitcher."""
    arms = (throws,) if throws in ("L", "R") else ("L", "R")
    left = sum((cells.get(f"Lv{arm}") or {}).get("pa", 0) for arm in arms)
    right = sum((cells.get(f"Rv{arm}") or {}).get("pa", 0) for arm in arms)
    if left + right <= 0:
        return None
    return left / (left + right)


def _sent_pitcher_rates(rates, baselines, side, throws):
    """The split a plate appearance sends. The stored line gives its league edge back."""
    cell = cards.platoon_cell(side, throws)
    if baselines and cell:
        return cards.remove_platoon_edge(rates, baselines, cell)
    return rates


def pitcher_woba_above_average(card, throws):
    """
    The league line's wOBA minus the wOBA a league-average hitter produces against
    this pitcher's engine card, in a neutral park. Positive means he allows less.
    With both platoon lines, they mix by how often pitchers with his arm face a
    left-handed hitter; otherwise the overall card stands in. Each split gives
    its platoon edge back before the matchup, the way a plate appearance sends it.
    None without a card, pitcher rates, or the card season's league platoon line.
    """
    if card is None or not (card.pitcher_rates or card.pitcher_rates_vs_lhh or card.pitcher_rates_vs_rhh):
        return None
    league = _league_hitter(card)
    if league is None:
        return None
    cells, league_rates, league_woba = league
    versus_left = card.pitcher_rates_vs_lhh
    versus_right = card.pitcher_rates_vs_rhh
    share = _share_versus_lhh(cells, throws)
    if versus_left and versus_right and share is not None:
        baselines = cards.platoon_baselines(cells)
        left = _sent_pitcher_rates(versus_left, baselines, "L", throws)
        right = _sent_pitcher_rates(versus_right, baselines, "R", throws)
        allowed = (
            share * woba(allowed_line(league_rates, left))
            + (1 - share) * woba(allowed_line(league_rates, right))
        )
    elif card.pitcher_rates:
        allowed = woba(allowed_line(league_rates, card.pitcher_rates))
    else:
        return None
    return league_woba - allowed


def card_halves(left, right):
    """The card background: the vsL color on the left half, vsR on the right, a one-pixel divider between. None when neither side is washed."""
    if left is None and right is None:
        return None
    left = left or WHITE
    right = right or WHITE
    return (
        f"linear-gradient(to right, {left} 0 calc(50% - 0.5px), "
        f"{DIVIDER} calc(50% - 0.5px) calc(50% + 0.5px), {right} calc(50% + 0.5px) 100%)"
    )


def hitter_shade(woba_above_average):
    """Pale green above a league-average card, light pink below. None at average or with no line."""
    value = _stat_number(woba_above_average)
    if value is None:
        return None
    return shade_color(value / WOBA_SPAN)


def pitcher_shade(woba_above_average):
    """Pale green when he allows less than the league line, light pink when he allows more. None at the line or with no card."""
    value = _stat_number(woba_above_average)
    if value is None:
        return None
    return shade_color(value / WOBA_SPAN)


def speed_label(spd):
    """Tenths from an average of 5. 6.4 is +1.4 and 4 is -1.0. "-" when the card has no speed."""
    if spd is None:
        return "-"
    try:
        shifted = Decimal(str(spd)) - Decimal(SPD_AVERAGE)
        score = shifted.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError):
        return "-"
    text = f"{score:.1f}"
    if score > 0:
        return f"+{text}"
    return text


def _plate_appearances(hit):
    """unlimited once the usage rules drop the cap, otherwise the plate appearances."""
    if not hit:
        return "-"
    caps = usage.caps_from_stats(hit, {})
    plate_appearances = usage._count(hit, "pa")
    if caps["plate_appearances_cap"] is None and (
        plate_appearances or usage._count(hit, "ab")
    ):
        return "unlimited"
    if plate_appearances:
        return str(plate_appearances)
    return "-"


def _stat_number(value):
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _wrc_value(hit, card):
    if card is not None and card.wrc_plus is not None:
        return _stat_number(card.wrc_plus)
    return _stat_number((hit or {}).get("wrc_plus"))


def _rate_label(hit):
    rate = war_per_600(hit)
    if rate is None:
        return None
    return _decimal(rate, 1)


def _wrc(hit, card):
    value = _wrc_value(hit, card)
    if value is None:
        return "-"
    return str(int(round(value)))


def _drop_zero(value):
    """Three digits, with a leading zero removed so .900 matches the slash line."""
    text = f"{value:.3f}"
    if text.startswith("0"):
        text = text[1:]
    return text


def _format_slash(line):
    if not line:
        return "-"

    def fmt(value):
        if value is None:
            return "-"
        return _drop_zero(value)

    return f"{fmt(line['avg'])}/{fmt(line['obp'])}/{fmt(line['slg'])}"


def _platoon_side(card, rates):
    """The slash for one side. Missing split rates fall back to the overall card."""
    line = models.Card._hitter_line_from(rates) if rates else None
    if line is None and card is not None:
        line = card.hitter_line()
    return {"slash": _format_slash(line)}


def _slash(card):
    line = card.hitter_line() if card is not None else None
    return _format_slash(line)


def _defense_rows(card, player, played=None):
    """Eligible ratings, with a glove at EMERGENCY_DEFENSE or worse marked emergency."""
    if card is None:
        return []
    rows = []
    for position, runs in cards.shown_defense(
        card.defense, cards.playing_primary(card, player), getattr(player, "throws", None), played
    ):
        sign = "+" if runs > 0 else ""
        rows.append({
            "position": position,
            "text": f"{position} {sign}{runs:.1f}",
            "emergency": runs <= EMERGENCY_DEFENSE,
        })
    return rows


def _defense(card, player, played=None):
    rows = _defense_rows(card, player, played)
    return ", ".join(row["text"] for row in rows) if rows else "-"


def _lineup_positions(card, player, played=None):
    defense = card.defense if card is not None else None
    codes = list(cards.eligible_positions(
        cards.playing_primary(card, player), defense, getattr(player, "throws", None), played
    ))
    if "DH" not in codes:
        codes.append("DH")
    return codes


def _starts(_pitch, caps):
    """The ULMG starts limit. Real starts are not shown: 30 real starts and a 35-start cap shows 35."""
    return f"{caps['starts_cap'] or 0} starts"


def _innings(pitch, caps):
    raw = pitch.get("ip")
    if raw in (None, ""):
        return "-"
    cap = caps["innings_cap_outs"]
    confined = caps["confined_innings_cap_outs"]
    if cap is None and confined is None:
        return f"{raw} IP"
    if cap is not None and confined is not None and confined != cap:
        return (
            f"{raw} IP (max {usage.outs_to_innings(cap)}, "
            f"{usage.outs_to_innings(confined)} if he only relieves)"
        )
    shown = cap if cap is not None else confined
    return f"{raw} IP (max {usage.outs_to_innings(shown)})"


def _count_label(stats, key):
    """A counting stat as a whole number. "-" when the line doesn't have it."""
    value = _stat_number((stats or {}).get(key))
    if value is None:
        return "-"
    return str(int(round(value)))


def _decimal(value, digits):
    if value in (None, ""):
        return "-"
    try:
        return f"{float(value):.{digits}f}"
    except (TypeError, ValueError):
        return "-"
