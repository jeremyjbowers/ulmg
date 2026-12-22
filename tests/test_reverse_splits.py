# ABOUTME: Tests which starters' engine cards play reverse, and which lineup card a team files against them.
# ABOUTME: Builds real Card and LeaguePlatoonLine rows; a reverse starter faces the other arm's lineup.

from django.test import TestCase

from ulmg import cards, models, plans, reverse_splits

CARD_SEASON = 2026

# A league-average hitter line in the engine's keys.
LEAGUE_RATES = {
    "k": 0.22, "bb": 0.08, "hbp": 0.01, "single": 0.14,
    "double": 0.045, "triple": 0.004, "hr": 0.03, "bip_out": 0.471,
}

# Opposite-side hitters get more singles, the league's platoon edge.
EDGED_RATES = dict(LEAGUE_RATES, single=0.16, bip_out=0.451)

# The engine's log5 baseline (engine/src/sim.rs). A pitcher who matches it hands the hitter's rates back.
ENGINE_LINE = {"k": 0.226, "bb": 0.084, "hbp": 0.011, "hr": 0.031, "h": 0.192}


def league_line():
    """A league line where opposite-side hitters carry the edge and every cell has the same PA."""
    cells = {
        "LvL": dict(LEAGUE_RATES, pa=5000),
        "LvR": dict(EDGED_RATES, pa=5000),
        "RvL": dict(EDGED_RATES, pa=5000),
        "RvR": dict(LEAGUE_RATES, pa=5000),
    }
    models.LeaguePlatoonLine.objects.create(season=CARD_SEASON, cells=cells)
    return cards.platoon_baselines(cells)


def pitcher(name, throws, versus_left, versus_right):
    player = models.Player.objects.create(name=name, position="P", level="V", throws=throws)
    card = models.Card.objects.create(
        player=player,
        season=CARD_SEASON,
        pitcher_rates=dict(ENGINE_LINE),
        pitcher_rates_vs_lhh=dict(versus_left) if versus_left else None,
        pitcher_rates_vs_rhh=dict(versus_right) if versus_right else None,
    )
    return player, card


def stored(baselines, line, side, throws):
    """The split generate_cards stores: a plate-appearance line with the league's edge for that cell."""
    return cards.add_platoon_edge(line, baselines, cards.platoon_cell(side, throws))


class PlatoonGapTestCase(TestCase):
    def test_an_average_arm_shows_the_league_edge(self):
        baselines = league_line()
        player, card = pitcher(
            "Average righty", "R",
            stored(baselines, ENGINE_LINE, "L", "R"),
            stored(baselines, ENGINE_LINE, "R", "R"),
        )
        edge = reverse_splits.woba(EDGED_RATES) - reverse_splits.woba(LEAGUE_RATES)
        self.assertGreater(edge, 0)
        self.assertAlmostEqual(reverse_splits.platoon_gap(card, "R"), edge)
        self.assertFalse(reverse_splits.plays_reverse(card, "R"))

    def test_a_righty_much_tougher_on_lefties_plays_reverse(self):
        baselines = league_line()
        tough = dict(ENGINE_LINE, h=0.15, hr=0.015)
        player, card = pitcher(
            "Changeup righty", "R",
            stored(baselines, tough, "L", "R"),
            stored(baselines, ENGINE_LINE, "R", "R"),
        )
        self.assertLess(reverse_splits.platoon_gap(card, "R"), -reverse_splits.REVERSE_MARGIN)
        self.assertTrue(reverse_splits.plays_reverse(card, "R"))

    def test_a_lefty_much_tougher_on_righties_plays_reverse(self):
        baselines = league_line()
        tough = dict(ENGINE_LINE, h=0.15, hr=0.015)
        player, card = pitcher(
            "Reverse lefty", "L",
            stored(baselines, ENGINE_LINE, "L", "L"),
            stored(baselines, tough, "R", "L"),
        )
        self.assertTrue(reverse_splits.plays_reverse(card, "L"))
        # The same card read as a right-hander's is a normal, if extreme, split.
        self.assertFalse(reverse_splits.plays_reverse(card, "R"))

    def test_a_slight_reverse_inside_the_margin_keeps_his_arm(self):
        baselines = league_line()
        # Lefties do a little worse than righties against him: past even, short of the margin.
        slightly = dict(ENGINE_LINE, h=0.170)
        player, card = pitcher(
            "Slight reverse", "R",
            stored(baselines, slightly, "L", "R"),
            stored(baselines, ENGINE_LINE, "R", "R"),
        )
        gap = reverse_splits.platoon_gap(card, "R")
        self.assertLess(gap, 0)
        self.assertGreater(gap, -reverse_splits.REVERSE_MARGIN)
        self.assertFalse(reverse_splits.plays_reverse(card, "R"))

    def test_no_gap_without_both_splits_a_league_line_or_a_known_arm(self):
        player, unlined = pitcher("Unlined", "R", ENGINE_LINE, ENGINE_LINE)
        self.assertIsNone(reverse_splits.platoon_gap(unlined, "R"))
        league_line()
        player, one_side = pitcher("One side", "R", ENGINE_LINE, None)
        self.assertIsNone(reverse_splits.platoon_gap(one_side, "R"))
        player, card = pitcher("No arm", "", ENGINE_LINE, ENGINE_LINE)
        self.assertIsNone(reverse_splits.platoon_gap(card, ""))
        self.assertIsNone(reverse_splits.platoon_gap(None, "R"))
        self.assertFalse(reverse_splits.plays_reverse(None, "R"))

    def test_a_thin_league_line_gives_no_gap(self):
        cells = {cell: dict(LEAGUE_RATES, pa=10) for cell in cards.PLATOON_CELLS}
        models.LeaguePlatoonLine.objects.create(season=CARD_SEASON, cells=cells)
        player, card = pitcher("Thin season", "R", dict(ENGINE_LINE, h=0.1), ENGINE_LINE)
        self.assertIsNone(reverse_splits.platoon_gap(card, "R"))


class LineupHandTestCase(TestCase):
    def test_a_normal_starter_gets_the_lineup_for_his_arm(self):
        baselines = league_line()
        lefty, card = pitcher(
            "Normal lefty", "L",
            stored(baselines, ENGINE_LINE, "L", "L"),
            stored(baselines, ENGINE_LINE, "R", "L"),
        )
        self.assertEqual(plans.lineup_hand(lefty, card), plans.LEFT)
        righty, card = pitcher(
            "Normal righty", "R",
            stored(baselines, ENGINE_LINE, "L", "R"),
            stored(baselines, ENGINE_LINE, "R", "R"),
        )
        self.assertEqual(plans.lineup_hand(righty, card), plans.RIGHT)

    def test_a_reverse_starter_gets_the_other_arms_lineup(self):
        baselines = league_line()
        tough = dict(ENGINE_LINE, h=0.15, hr=0.015)
        righty, card = pitcher(
            "Reverse righty", "R",
            stored(baselines, tough, "L", "R"),
            stored(baselines, ENGINE_LINE, "R", "R"),
        )
        self.assertEqual(plans.lineup_hand(righty, card), plans.LEFT)
        lefty, card = pitcher(
            "Reverse lefty", "L",
            stored(baselines, ENGINE_LINE, "L", "L"),
            stored(baselines, tough, "R", "L"),
        )
        self.assertEqual(plans.lineup_hand(lefty, card), plans.RIGHT)

    def test_no_starter_or_no_card_plays_by_the_arm_and_defaults_to_righties(self):
        self.assertEqual(plans.lineup_hand(None, None), plans.RIGHT)
        lefty = models.Player.objects.create(name="Carded nowhere", position="P", level="V", throws="L")
        self.assertEqual(plans.lineup_hand(lefty, None), plans.LEFT)
