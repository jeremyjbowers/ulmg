# ABOUTME: Finds starters whose engine card plays reverse: tougher on opposite-side hitters than on same-side ones.
# ABOUTME: A team files lineups for two arms; a reverse starter faces the lineup filed for the other arm.

from ulmg import cards
from ulmg.decision_cards import _league_cells, allowed_line, woba

# How much better a same-side hitter must do against a starter than an
# opposite-side hitter, in wOBA, before his card counts as reverse. A typical
# starter's card goes the other way by about the league's platoon edge, so a
# small reverse inside this margin keeps the lineup for his arm.
REVERSE_MARGIN = 0.010

OTHER_ARM = {"L": "R", "R": "L"}


def platoon_gap(card, throws):
    """
    How much more wOBA a league-average opposite-side hitter produces against this
    pitcher's engine card than a same-side hitter does, in a neutral park. Each
    hitter is his league handedness cell against this arm, and each of the
    pitcher's splits gives its platoon edge back the way a plate appearance
    sends it, so the hitter's cell carries the edge once. A normal pitcher's gap
    is positive; a reverse pitcher's is negative.
    None without an arm of L or R, both splits, or the card season's full league platoon line.
    """
    if card is None or throws not in OTHER_ARM:
        return None
    versus = {"L": card.pitcher_rates_vs_lhh, "R": card.pitcher_rates_vs_rhh}
    if not versus["L"] or not versus["R"]:
        return None
    baselines = cards.platoon_baselines(_league_cells(card))
    if baselines is None:
        return None
    produced = {}
    for side in ("L", "R"):
        cell = cards.platoon_cell(side, throws)
        sent = cards.remove_platoon_edge(versus[side], baselines, cell)
        produced[side] = woba(allowed_line(baselines["cells"][cell], sent))
    return produced[OTHER_ARM[throws]] - produced[throws]


def plays_reverse(card, throws):
    """True when same-side hitters do at least REVERSE_MARGIN better against his card than opposite-side hitters."""
    gap = platoon_gap(card, throws)
    return gap is not None and gap <= -REVERSE_MARGIN
