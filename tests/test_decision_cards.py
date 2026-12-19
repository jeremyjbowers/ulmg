# ABOUTME: Tests the cards a manager reads while setting lineups and starters.
# ABOUTME: Plate appearances, the reliever innings table, speed, and the pale good-to-bad wash.

import re

from django.template.loader import render_to_string
from django.test import TestCase

from ulmg import cards, decision_cards, models, usage


def _greenness(color):
    red, green, _blue = [int(color[i:i + 2], 16) for i in (1, 3, 5)]
    return green - red


# A league-average hitter line in the engine's keys.
LEAGUE_RATES = {
    "k": 0.22, "bb": 0.08, "hbp": 0.01, "single": 0.14,
    "double": 0.045, "triple": 0.004, "hr": 0.03, "bip_out": 0.471,
}

# The engine's log5 baseline (engine/src/sim.rs). A pitcher who matches it
# hands the hitter's rates back. h is hits that are not home runs.
ENGINE_LINE = {"k": 0.226, "bb": 0.084, "hbp": 0.011, "hr": 0.031, "h": 0.192}


# Classes and declarations that take the vsR slash off the card. `truncate` is
# overflow:hidden, text-overflow:ellipsis, and white-space:nowrap. Edge on
# Windows drops the glyphs when that meets text-align:right, and leaves the wash.
_CLIPPED_CLASSES = frozenset({
    "truncate",
    "overflow-hidden",
    "overflow-x-hidden",
    "overflow-y-hidden",
    "hidden",
    "invisible",
    "sr-only",
    "w-0",
    "max-w-0",
    "h-0",
    "opacity-0",
})
_CLIPPED_STYLE = (
    r"display\s*:\s*none|visibility\s*:\s*hidden|overflow\s*:\s*hidden|"
    r"width\s*:\s*0|height\s*:\s*0|text-indent\s*:\s*-|left\s*:\s*-|clip\s*:"
)


def platoon_line(html, label):
    """The tag that directly holds one platoon label, and the slash after it."""
    match = re.search(
        rf"<(\w+)\b([^>]*)>\s*{label}\s+([^<]*)</\1>",
        html,
    )
    if match is None:
        return None
    attrs = match.group(2)
    class_match = re.search(r'class="([^"]*)"', attrs)
    style_match = re.search(r'style="([^"]*)"', attrs)
    return {
        "tag": match.group(1),
        "classes": set(class_match.group(1).split()) if class_match else set(),
        "style": style_match.group(1) if style_match else "",
        "slash": match.group(3).strip(),
    }


def assert_vs_r_is_on_the_card(test, html, slash):
    """vsR is in the lineup markup, right-aligned, and not clipped or parked off the card."""
    line = platoon_line(html, "vsR")
    test.assertIsNotNone(line, html)
    test.assertEqual(line["slash"], slash)
    test.assertIn("text-right", line["classes"])
    test.assertFalse(line["classes"] & _CLIPPED_CLASSES, line["classes"])
    test.assertNotRegex(line["style"], _CLIPPED_STYLE)
    left = platoon_line(html, "vsL")
    test.assertIsNotNone(left)
    test.assertNotIn("text-right", left["classes"])
    test.assertLess(html.index(">vsL "), html.index(">vsR "))


class DecisionCardTestCase(TestCase):
    def player(self, name, position="OF"):
        return models.Player.objects.create(name=name, position=position, level="V", bats="L", throws="R")

    def test_a_hitter_past_550_plate_appearances_is_unlimited(self):
        player = self.player("Slugger")
        card = models.Card.objects.create(
            player=player,
            season=2026,
            plate_appearances=600,
            wrc_plus=140,
            spd=6.4,
            hitter_rates={
                "k": 0.2, "bb": 0.1, "hbp": 0.01, "single": 0.15,
                "double": 0.05, "triple": 0.005, "hr": 0.04,
            },
            defense={"CF": 3.5, "LF": -1.2},
        )
        shown = decision_cards.hitter_card(player, {"pa": 600, "ab": 520, "war": 4.2}, card)
        self.assertEqual(shown["pa_label"], "unlimited")
        self.assertEqual(shown["war_label"], "4.2")
        self.assertEqual(shown["rate_label"], "4.2")
        self.assertEqual(shown["wrc_label"], "140")
        # No league line for the card season, so the card has nothing to wash against.
        self.assertIsNone(shown["shade"])
        self.assertIn("/", shown["slash"])
        self.assertIn("CF +3.5", shown["defense_label"])
        self.assertIn("LF -1.2", shown["defense_label"])
        self.assertEqual(shown["speed_label"], "+1.4")
        self.assertEqual(shown["positions"], ["1B", "LF", "CF", "RF", "DH"])

    def test_a_hitter_under_the_cap_shows_his_plate_appearances(self):
        player = self.player("Part time")
        shown = decision_cards.hitter_card(player, {"pa": 400, "ab": 360}, None)
        self.assertEqual(shown["pa_label"], "400")
        self.assertEqual(shown["speed_label"], "-")
        self.assertIsNone(shown["rate_label"])
        self.assertIsNone(shown["shade"])

    def test_speed_is_tenths_from_an_average_five(self):
        self.assertEqual(decision_cards.speed_label(1.5), "-3.5")
        self.assertEqual(decision_cards.speed_label(4), "-1.0")
        self.assertEqual(decision_cards.speed_label(5), "0.0")
        self.assertEqual(decision_cards.speed_label(6), "+1.0")
        self.assertEqual(decision_cards.speed_label(6.4), "+1.4")
        self.assertEqual(decision_cards.speed_label(8), "+3.0")
        self.assertEqual(decision_cards.speed_label(None), "-")

    def test_eligibility_follows_the_primary_position(self):
        infielder = self.player("Shortstop", position="SS")
        card = models.Card.objects.create(
            player=infielder, season=2026, primary_position="SS",
            defense={"SS": -12.0, "CF": 1.0, "C": 2.0},
        )
        shown = decision_cards.hitter_card(infielder, {}, card)
        self.assertIn("SS -12.0", shown["defense_label"])
        self.assertIn("CF -4.0", shown["defense_label"])
        self.assertIn("C +2.0", shown["defense_label"])
        self.assertEqual(shown["positions"], ["C", "1B", "2B", "3B", "SS", "LF", "CF", "RF", "DH"])

        outfielder = self.player("Center", position="CF")
        card = models.Card.objects.create(
            player=outfielder, season=2026, primary_position="CF",
            defense={"CF": 3.0, "SS": -8.0, "1B": 6.0},
        )
        shown = decision_cards.hitter_card(outfielder, {}, card)
        self.assertIn("CF +3.0", shown["defense_label"])
        self.assertIn("1B +6.0", shown["defense_label"])
        self.assertIn("SS -8.0", shown["defense_label"])
        self.assertEqual(shown["positions"], ["1B", "SS", "LF", "CF", "RF", "DH"])

        utility = self.player("Corner", position="LF")
        card = models.Card.objects.create(
            player=utility, season=2026, primary_position="LF",
            defense={"LF": 2.0, "1B": 6.0, "2B": -0.9, "3B": -1.0, "SS": -8.0},
        )
        shown = decision_cards.hitter_card(utility, {}, card)
        self.assertIn("2B -0.9", shown["defense_label"])
        self.assertIn("3B -1.0", shown["defense_label"])
        self.assertIn("SS -8.0", shown["defense_label"])
        self.assertEqual(shown["positions"], ["1B", "2B", "3B", "SS", "LF", "CF", "RF", "DH"])

        catcher = self.player("Backstop", position="C")
        card = models.Card.objects.create(
            player=catcher, season=2026, primary_position="C",
            defense={"C": 4.0},
        )
        shown = decision_cards.hitter_card(catcher, {}, card)
        self.assertEqual(shown["defense_label"], "C +4.0")
        self.assertEqual(shown["positions"], ["C", "DH"])

        first = self.player("Scooper", position="1B")
        card = models.Card.objects.create(
            player=first, season=2026, primary_position="1B",
            defense={"1B": 13.7},
        )
        shown = decision_cards.hitter_card(first, {}, card)
        self.assertEqual(shown["defense_label"], "1B +13.7")
        self.assertEqual(shown["positions"], ["1B", "DH"])

        lefty = self.player("Lefty", position="SS")
        lefty.throws = "L"
        lefty.save()
        card = models.Card.objects.create(
            player=lefty, season=2026, primary_position="SS",
            defense={"SS": 2.0, "2B": 4.0, "1B": 8.0, "LF": 5.0},
        )
        shown = decision_cards.hitter_card(lefty, {}, card)
        self.assertNotIn("SS", shown["defense_label"])
        self.assertNotIn("2B", shown["defense_label"])
        self.assertEqual(shown["positions"], ["1B", "LF", "CF", "RF", "DH"])

    def test_a_reliever_shows_the_innings_max_from_the_rules(self):
        player = self.player("Reliever", position="P")
        above_60 = {"g": 60, "gs": 0, "ip": "65.0", "relief_minusip": "65.0", "xfip": 3.21, "war": 1.25, "k_9": 9.4, "bb_9": 2.2}
        shown = decision_cards.pitcher_card(player, above_60, None)
        cap = usage.outs_to_innings(usage.reliever_innings_cap(usage.innings_to_outs("65.0")))
        self.assertEqual(shown["starts_label"], "0 starts")
        self.assertEqual(shown["innings_label"], f"65.0 IP (max {cap})")
        self.assertEqual(cap, "81.0")
        self.assertEqual(shown["xfip_label"], "3.21")
        self.assertEqual(shown["k9_label"], "9.4")
        self.assertEqual(shown["bb9_label"], "2.2")
        # No engine card, so the xFIP does not wash the card.
        self.assertIsNone(shown["shade"])
        self.assertEqual(shown["designation"], usage.BULLPEN)

        above_70 = {"g": 70, "gs": 0, "ip": "80.0", "relief_minusip": "80.0"}
        shown = decision_cards.pitcher_card(player, above_70, None)
        cap = usage.outs_to_innings(usage.reliever_innings_cap(usage.innings_to_outs("80.0")))
        self.assertEqual(shown["innings_label"], f"80.0 IP (max {cap})")
        self.assertEqual(cap, "120.0")

    def test_a_starter_shows_his_start_max_and_not_a_relief_innings_max(self):
        player = self.player("Starter", position="P")
        shown = decision_cards.pitcher_card(
            player, {"g": 32, "gs": 32, "ip": "190.0", "start_minusip": "190.0", "war": 3}, None
        )
        self.assertEqual(shown["starts_label"], "34 starts")
        self.assertEqual(shown["innings_label"], "190.0 IP")
        self.assertEqual(shown["designation"], usage.ROTATION)

    def test_the_summary_line_shows_war_per_600_plate_appearances(self):
        # FanGraphs WAR already counts the glove. Per 600 PA, 2 is average.
        self.assertEqual(decision_cards.war_per_600({"war": 2, "pa": 600}), 2)
        self.assertEqual(decision_cards.war_per_600({"war": 1, "pa": 150}), 4)
        self.assertEqual(decision_cards.war_per_600({"war": 0, "pa": 200}), 0)
        self.assertEqual(decision_cards.war_per_600({"war": -0.5, "pa": 300}), -1)
        self.assertIsNone(decision_cards.war_per_600({"war": 3}))
        self.assertIsNone(decision_cards.war_per_600({"pa": 400}))
        self.assertIsNone(decision_cards.war_per_600({"war": 1, "pa": 0}))

        player = self.player("Glove")
        shown = decision_cards.hitter_card(player, {"pa": 200, "war": 1.2, "wrc_plus": 80}, None)
        self.assertEqual(shown["war_label"], "1.2")
        self.assertEqual(shown["wrc_label"], "80")
        self.assertEqual(shown["rate_label"], "3.6")

    def league_line(self, season=2026):
        # Every cell hits like the league; left-handed batters see a left-hander in 25 of 100 PA.
        cells = {}
        for cell, pa in (("LvL", 2500), ("LvR", 7500), ("RvL", 3000), ("RvR", 7000)):
            cells[cell] = dict(LEAGUE_RATES, pa=pa)
        return models.LeaguePlatoonLine.objects.create(season=season, cells=cells)

    def test_each_half_is_that_split_against_the_league_in_a_neutral_park(self):
        self.league_line()
        player = self.player("Platoon bat")
        better = dict(LEAGUE_RATES, single=LEAGUE_RATES["single"] + 0.03, bip_out=LEAGUE_RATES["bip_out"] - 0.03)
        worse = dict(LEAGUE_RATES, hr=LEAGUE_RATES["hr"] - 0.01, bip_out=LEAGUE_RATES["bip_out"] + 0.01)
        card = models.Card.objects.create(
            player=player, season=2026, hitter_rates=dict(LEAGUE_RATES),
            hitter_rates_vs_lhp=worse, hitter_rates_vs_rhp=better,
        )
        left, right = decision_cards.split_woba_above_average(card)
        self.assertAlmostEqual(left, -0.01 * decision_cards.WOBA_WEIGHTS["hr"])
        self.assertAlmostEqual(right, 0.03 * decision_cards.WOBA_WEIGHTS["single"])
        shown = decision_cards.hitter_card(player, {"pa": 489, "war": 1.2, "wrc_plus": 60}, card)
        self.assertEqual(shown["shade_vs_l"], decision_cards.hitter_shade(left))
        self.assertEqual(shown["shade_vs_r"], decision_cards.hitter_shade(right))
        self.assertLess(_greenness(shown["shade_vs_l"]), 0)
        self.assertGreater(_greenness(shown["shade_vs_r"]), 0)

    def test_a_hitter_card_has_no_whole_card_wash(self):
        self.league_line()
        player = self.player("Halves only")
        better = dict(LEAGUE_RATES, single=LEAGUE_RATES["single"] + 0.03, bip_out=LEAGUE_RATES["bip_out"] - 0.03)
        card = models.Card.objects.create(
            player=player, season=2026, hitter_rates=better, hitter_rates_vs_lhp=better, hitter_rates_vs_rhp=better,
        )
        shown = decision_cards.hitter_card(player, {"pa": 600, "war": 6, "wrc_plus": 160}, card)
        self.assertIsNone(shown["shade"])
        self.assertIsNotNone(shown["halves"])

    def test_the_halves_meet_at_a_divider_down_the_middle(self):
        halves = decision_cards.card_halves("#fad6dc", "#c6e4d0")
        self.assertEqual(
            halves,
            "linear-gradient(to right, #fad6dc 0 calc(50% - 0.5px), "
            f"{decision_cards.DIVIDER} calc(50% - 0.5px) calc(50% + 0.5px), #c6e4d0 calc(50% + 0.5px) 100%)",
        )
        # An average side stays white, and a card with neither side washed has no background.
        self.assertIn("#ffffff 0 calc(50% - 0.5px)", decision_cards.card_halves(None, "#c6e4d0"))
        self.assertIsNone(decision_cards.card_halves(None, None))

    def test_a_card_without_a_split_uses_its_overall_line_on_that_side(self):
        self.league_line()
        player = self.player("No splits")
        better = dict(LEAGUE_RATES, single=LEAGUE_RATES["single"] + 0.03, bip_out=LEAGUE_RATES["bip_out"] - 0.03)
        card = models.Card.objects.create(player=player, season=2026, hitter_rates=better)
        left, right = decision_cards.split_woba_above_average(card)
        self.assertAlmostEqual(left, 0.03 * decision_cards.WOBA_WEIGHTS["single"])
        self.assertAlmostEqual(right, left)

    def test_no_card_or_no_league_line_is_no_wash(self):
        player = self.player("Unlined")
        card = models.Card.objects.create(player=player, season=2026, hitter_rates=dict(LEAGUE_RATES))
        self.assertEqual(decision_cards.split_woba_above_average(card), (None, None))
        shown = decision_cards.hitter_card(player, {"pa": 600, "wrc_plus": 140}, card)
        self.assertIsNone(shown["halves"])
        self.assertIsNone(decision_cards.hitter_card(player, {"pa": 600, "wrc_plus": 140}, None)["halves"])

    def test_load_reads_the_league_line_once_for_every_card(self):
        self.league_line(2025)
        first = self.player("First")
        second = self.player("Second")
        for player in (first, second):
            models.Card.objects.create(
                player=player, season=2025, hitter_rates=dict(LEAGUE_RATES),
                pitcher_rates=dict(ENGINE_LINE),
                pitcher_rates_vs_lhh=dict(ENGINE_LINE),
                pitcher_rates_vs_rhh=dict(ENGINE_LINE),
            )
        _stats, stored = decision_cards.load([first, second], 2026)
        with self.assertNumQueries(0):
            for player in (first, second):
                decision_cards.split_woba_above_average(stored[player.id])
                decision_cards.pitcher_woba_above_average(stored[player.id], player.throws)

    def test_the_hitter_wash_is_centered_on_a_league_average_card(self):
        self.assertEqual(decision_cards.WOBA_SPAN, 0.040)
        self.assertIsNone(decision_cards.hitter_shade(0))
        self.assertEqual(decision_cards.hitter_shade(0.040), decision_cards.shade_color(1))
        self.assertEqual(decision_cards.hitter_shade(-0.040), decision_cards.shade_color(-1))
        self.assertEqual(decision_cards.hitter_shade(0.020), decision_cards.shade_color(0.5))

    def test_the_wash_runs_from_a_pale_green_to_a_light_pink(self):
        self.assertIsNone(decision_cards.hitter_shade(0))
        self.assertIsNone(decision_cards.pitcher_shade(0))
        self.assertIsNone(decision_cards.hitter_shade(None))
        self.assertIsNone(decision_cards.pitcher_shade(None))
        green = decision_cards.hitter_shade(0.040)
        pink = decision_cards.hitter_shade(-0.040)
        self.assertEqual(green, decision_cards.shade_color(1))
        self.assertEqual(pink, decision_cards.shade_color(-1))
        # The same forty points of wOBA, and the same white point, as a hitter.
        self.assertEqual(decision_cards.pitcher_shade(0.040), green)
        self.assertEqual(decision_cards.pitcher_shade(-0.040), pink)
        for color in (green, pink):
            channels = [int(color[i:i + 2], 16) for i in (1, 3, 5)]
            self.assertTrue(all(channel >= 190 for channel in channels), color)
        modest = decision_cards.hitter_shade(0.016)
        red, green_channel, _ = [int(modest[i:i + 2], 16) for i in (1, 3, 5)]
        self.assertIsNotNone(modest)
        self.assertNotEqual(modest, green)
        self.assertGreater(green_channel, red)
        self.assertEqual(decision_cards.pitcher_shade(0.016), modest)

    def _pitcher(self, name, throws, overall, versus_left=None, versus_right=None, season=2026):
        player = self.player(name, position="P")
        if throws != "R":
            player.throws = throws
            player.save()
        card = models.Card.objects.create(
            player=player, season=season, pitcher_rates=dict(overall),
            pitcher_rates_vs_lhh=dict(versus_left) if versus_left else None,
            pitcher_rates_vs_rhh=dict(versus_right) if versus_right else None,
        )
        return player, card

    def test_an_average_engine_card_is_white_on_the_hitters_line(self):
        self.assertEqual(decision_cards.ENGINE_LEAGUE_PITCHER, ENGINE_LINE)
        self.league_line()
        player, card = self._pitcher("Average arm", "R", ENGINE_LINE, ENGINE_LINE, ENGINE_LINE)
        self.assertAlmostEqual(decision_cards.pitcher_woba_above_average(card, "R"), 0)
        shown = decision_cards.pitcher_card(player, {"xfip": 2.40, "g": 30, "gs": 30, "ip": "180.0"}, card)
        self.assertIsNone(shown["shade"])
        self.assertEqual(shown["xfip_label"], "2.40")
        # The engine returns the hitter's own rates, including how the hits split.
        allowed = decision_cards.allowed_line(LEAGUE_RATES, ENGINE_LINE)
        self.assertAlmostEqual(allowed["hr"], LEAGUE_RATES["hr"])
        self.assertAlmostEqual(allowed["single"], LEAGUE_RATES["single"])
        self.assertAlmostEqual(allowed["double"], LEAGUE_RATES["double"])
        self.assertAlmostEqual(allowed["hbp"], LEAGUE_RATES["hbp"])

    def test_a_pitcher_who_hits_nobody_allows_no_hit_batters(self):
        # The engine's log5 sends a zero rate to zero. It does not leave the hitter's rate.
        nobody = dict(ENGINE_LINE, hbp=0)
        self.assertEqual(decision_cards.allowed_line(LEAGUE_RATES, nobody)["hbp"], 0)

    def test_events_that_pass_one_are_scaled_back_to_a_plate_appearance(self):
        huge = {key: 0.9 for key in ENGINE_LINE}
        line = decision_cards.allowed_line(LEAGUE_RATES, huge)
        total = sum(line[key] for key in ("k", "bb", "hbp", "single", "double", "triple", "hr"))
        self.assertLessEqual(total, 1)

    def test_a_better_engine_card_washes_green_and_a_worse_one_pink(self):
        self.league_line()
        better = dict(ENGINE_LINE, hr=0.01, h=0.15)
        worse = dict(ENGINE_LINE, hr=0.08, h=0.25)
        good_player, good = self._pitcher("Good arm", "R", better, better, better)
        _bad_player, bad = self._pitcher("Bad arm", "R", worse, worse, worse)
        good_score = decision_cards.pitcher_woba_above_average(good, "R")
        bad_score = decision_cards.pitcher_woba_above_average(bad, "R")
        self.assertGreater(good_score, 0)
        self.assertLess(bad_score, 0)
        shown = decision_cards.pitcher_card(good_player, {"xfip": 6.40, "g": 30, "gs": 30, "ip": "180.0"}, good)
        self.assertEqual(shown["shade"], decision_cards.pitcher_shade(good_score))
        self.assertGreater(_greenness(shown["shade"]), 0)
        self.assertLess(_greenness(decision_cards.pitcher_shade(bad_score)), 0)

    def test_both_hands_mix_by_how_often_his_arm_faces_a_lefty(self):
        # A right-hander faces a lefty in 1 of 5 PA. A left-hander faces one in 4 of 5.
        cells = {}
        for cell, pa in (("LvL", 4000), ("RvL", 1000), ("LvR", 1000), ("RvR", 4000)):
            cells[cell] = dict(LEAGUE_RATES, pa=pa)
        models.LeaguePlatoonLine.objects.create(season=2026, cells=cells)
        worse = dict(ENGINE_LINE, hr=0.08)
        _same_player, same = self._pitcher("Same arm", "R", worse, worse, worse)
        worse_only = decision_cards.pitcher_woba_above_average(same, "R")
        self.assertLess(worse_only, 0)
        _righty, right = self._pitcher("Right arm", "R", ENGINE_LINE, worse, ENGINE_LINE)
        _lefty, left = self._pitcher("Left arm", "L", ENGINE_LINE, worse, ENGINE_LINE)
        self.assertAlmostEqual(decision_cards.pitcher_woba_above_average(right, "R"), 0.2 * worse_only)
        self.assertAlmostEqual(decision_cards.pitcher_woba_above_average(left, "L"), 0.8 * worse_only)

    def test_a_pitcher_without_both_splits_uses_his_overall_card(self):
        self.league_line()
        worse = dict(ENGINE_LINE, hr=0.08)
        _one, one_side = self._pitcher("One side", "R", worse, versus_left=ENGINE_LINE)
        _both, both = self._pitcher("Both sides", "R", worse, worse, worse)
        self.assertAlmostEqual(
            decision_cards.pitcher_woba_above_average(one_side, "R"),
            decision_cards.pitcher_woba_above_average(both, "R"),
        )

    def test_the_platoon_edge_comes_off_before_the_wash(self):
        # Lefties hit right-handers harder. An average arm's stored split carries that edge.
        hot = dict(LEAGUE_RATES, single=LEAGUE_RATES["single"] + 0.05, bip_out=LEAGUE_RATES["bip_out"] - 0.05)
        cells = {
            "LvL": dict(LEAGUE_RATES, pa=2500),
            "LvR": dict(hot, pa=2500),
            "RvL": dict(LEAGUE_RATES, pa=2500),
            "RvR": dict(LEAGUE_RATES, pa=2500),
        }
        models.LeaguePlatoonLine.objects.create(season=2026, cells=cells)
        baselines = cards.platoon_baselines(cells)
        versus_left = cards.add_platoon_edge(ENGINE_LINE, baselines, "LvR")
        versus_right = cards.add_platoon_edge(ENGINE_LINE, baselines, "RvR")
        self.assertNotAlmostEqual(versus_left["h"], ENGINE_LINE["h"])
        _player, card = self._pitcher("Edged", "R", ENGINE_LINE, versus_left, versus_right)
        self.assertAlmostEqual(decision_cards.pitcher_woba_above_average(card, "R"), 0)

    def test_no_engine_card_or_league_line_leaves_a_pitcher_unwashed(self):
        player = self.player("Bare", position="P")
        shown = decision_cards.pitcher_card(player, {"xfip": 2.10, "g": 10, "gs": 10, "ip": "60.0"}, None)
        self.assertIsNone(shown["shade"])
        self.assertEqual(shown["xfip_label"], "2.10")
        _player, card = self._pitcher("Unlined", "R", ENGINE_LINE, ENGINE_LINE, ENGINE_LINE)
        self.assertIsNone(decision_cards.pitcher_woba_above_average(card, "R"))
        shown = decision_cards.pitcher_card(player, {"xfip": 6.50}, card)
        self.assertIsNone(shown["shade"])

    def test_the_starter_or_reliever_button_follows_the_stored_designation(self):
        self.assertEqual(decision_cards.shown_designation({"g": 60, "gs": 0}, None), usage.BULLPEN)
        self.assertEqual(decision_cards.shown_designation({"g": 32, "gs": 32}, None), usage.ROTATION)
        self.assertEqual(decision_cards.shown_designation({"g": 40, "gs": 8}, None), usage.ROTATION)
        self.assertEqual(decision_cards.shown_designation({"g": 60, "gs": 0}, False), usage.BULLPEN)
        self.assertEqual(decision_cards.shown_designation({"g": 32, "gs": 32}, True), usage.BULLPEN)
        self.assertEqual(decision_cards.shown_designation({}, None), usage.ROTATION)
        player = self.player("Named", position="P")
        shown = decision_cards.pitcher_card(player, {"g": 60, "gs": 0}, None, designation=usage.ROTATION)
        self.assertEqual(shown["designation"], usage.ROTATION)

    def test_a_hitter_shows_the_vs_l_and_vs_r_slash_lines(self):
        player = self.player("Platoon")
        card = models.Card.objects.create(
            player=player,
            season=2026,
            hitter_rates_vs_rhp={"k": 0, "bb": 0, "hbp": 0, "single": 0.2, "double": 0, "triple": 0, "hr": 0.1},
            hitter_rates_vs_lhp={"k": 0, "bb": 0.1, "hbp": 0, "single": 0.1, "double": 0, "triple": 0, "hr": 0},
            plate_appearances_vs_rhp=400,
            plate_appearances_vs_lhp=200,
        )
        shown = decision_cards.hitter_card(player, {"pa": 600}, card)
        self.assertEqual(shown["slash_vs_l"], ".111/.200/.111")
        self.assertEqual(shown["slash_vs_r"], ".300/.300/.600")
        self.assertEqual(shown["slash_vs_l"], ".111/.200/.111")

    def test_a_lineup_column_prints_vs_r_and_does_not_clip_it(self):
        # Edge on Windows hides a right-aligned line that also has overflow
        # hidden. The slash has to stay in the markup, on the right, unclipped.
        player = self.player("Cody Bellinger")
        card = models.Card.objects.create(
            player=player,
            season=2026,
            primary_position="LF",
            defense={"LF": 6.5, "CF": 2.1, "RF": 5.3, "1B": 7.3},
            hitter_rates_vs_rhp={"k": 0, "bb": 0, "hbp": 0, "single": 0.2, "double": 0, "triple": 0, "hr": 0.1},
            hitter_rates_vs_lhp={"k": 0, "bb": 0.1, "hbp": 0, "single": 0.1, "double": 0, "triple": 0, "hr": 0},
        )
        shown = decision_cards.hitter_card(player, {"pa": 600, "war": 3.5}, card)
        html = render_to_string(
            "includes/lineup_column.html",
            {
                "prefix": "vs_lhp",
                "label": "vs Lefty",
                "editable": False,
                "slots": [{
                    "order": 1,
                    "player_id": player.id,
                    "position": "LF",
                    "card": shown,
                    "choices": shown["positions"],
                    "emergency": shown["emergency_positions"],
                }],
            },
        )
        assert_vs_r_is_on_the_card(self, html, shown["slash_vs_r"])
        self.assertIn("LF +6.5", html)
        # The column stylesheet sizes the well and hides the remove button on an
        # empty slot. It does not clip the card, and it does not restyle vsR.
        style = re.search(r"<style>(.*?)</style>", html, re.S).group(1)
        self.assertNotIn("text-right", style)
        self.assertNotIn("truncate", style)
        card_rule = re.search(
            r"\.slot-well \.decision-card\s*\{([^}]*)\}",
            style,
        ).group(1)
        self.assertNotRegex(card_rule, _CLIPPED_STYLE)

    def test_the_card_splits_down_the_middle_with_vs_l_left_and_vs_r_right(self):
        # A .200 OBP line against lefties is pink, on the left half; the slugging line
        # against righties is green, on the right. The slash lines carry no wash of their own.
        self.league_line()
        player = self.player("Glove first")
        card = models.Card.objects.create(
            player=player,
            season=2026,
            hitter_rates_vs_lhp={"k": 0, "bb": 0.1, "hbp": 0, "single": 0.1, "double": 0, "triple": 0, "hr": 0},
            hitter_rates_vs_rhp={"k": 0, "bb": 0, "hbp": 0, "single": 0.2, "double": 0, "triple": 0, "hr": 0.1},
        )
        shown = decision_cards.hitter_card(player, {"pa": 600, "war": 4.4, "wrc_plus": 140}, card)
        self.assertLess(_greenness(shown["shade_vs_l"]), 0)
        self.assertGreater(_greenness(shown["shade_vs_r"]), 0)
        self.assertEqual(shown["halves"], decision_cards.card_halves(shown["shade_vs_l"], shown["shade_vs_r"]))
        html = render_to_string("includes/decision_card.html", {"card": shown})
        open_tag = html.split(">", 1)[0]
        self.assertIn(f"background: {shown['halves']}", open_tag)
        self.assertNotIn("background-color", html)
        self.assertLess(html.index("vsL"), html.index("vsR"))

    def test_a_missing_split_uses_the_overall_slash_on_both_sides(self):
        player = self.player("Overall")
        overall = {"k": 0, "bb": 0, "hbp": 0, "single": 0.2, "double": 0, "triple": 0, "hr": 0.1}
        card = models.Card.objects.create(player=player, season=2026, hitter_rates=dict(overall))
        shown = decision_cards.hitter_card(player, {"pa": 600}, card)
        self.assertEqual(shown["slash_vs_l"], ".300/.300/.600")
        self.assertEqual(shown["slash_vs_r"], ".300/.300/.600")

    def test_a_glove_of_minus_ten_or_worse_is_emergency_only(self):
        player = self.player("Shortstop", position="SS")
        card = models.Card.objects.create(
            player=player, season=2026, primary_position="SS",
            defense={"SS": -12.0, "3B": -10.0, "2B": -9.9, "1B": 6.0},
        )
        shown = decision_cards.hitter_card(player, {}, card)
        self.assertIn("SS", shown["emergency_positions"])
        self.assertIn("3B", shown["emergency_positions"])
        self.assertNotIn("2B", shown["emergency_positions"])
        self.assertNotIn("1B", shown["emergency_positions"])
        self.assertNotIn("DH", shown["emergency_positions"])

    def test_normal_shows_the_baseball_card_line_and_leaves_the_wash_off(self):
        self.league_line()
        player = self.player("Slugger")
        card = models.Card.objects.create(
            player=player,
            season=2026,
            hitter_rates={"k": 0, "bb": 0, "hbp": 0, "single": 0.2, "double": 0, "triple": 0, "hr": 0.1},
            hitter_rates_vs_lhp={"k": 0, "bb": 0.1, "hbp": 0, "single": 0.1, "double": 0, "triple": 0, "hr": 0},
            hitter_rates_vs_rhp={"k": 0, "bb": 0, "hbp": 0, "single": 0.2, "double": 0, "triple": 0, "hr": 0.1},
        )
        shown = decision_cards.hitter_card(player, {"pa": 600, "hr": 28, "sb": 12, "war": 4.4, "wrc_plus": 140}, card)
        self.assertEqual(shown["hr_label"], "28")
        self.assertEqual(shown["sb_label"], "12")
        html = render_to_string("includes/decision_card.html", {"card": shown, "stats_view": "normal"})
        self.assertNotIn("background-color", html)
        self.assertNotIn("WAR", html)
        self.assertIn("28 HR", html)
        self.assertIn("12 SB", html)
        self.assertIn(shown["slash"], html)
        self.assertIn("vsL", html)
        advanced = render_to_string("includes/decision_card.html", {"card": shown, "stats_view": "advanced"})
        self.assertIn(f"background: {shown['halves']}", advanced)
        self.assertIn("WAR", advanced)
        self.assertNotIn("28 HR", advanced)

        arm = self.player("Ace", position="P")
        # The printed xFIP is 3.21. The wash follows the engine card, which allows more than the league line.
        worse = dict(ENGINE_LINE, hr=0.08)
        engine = models.Card.objects.create(
            player=arm, season=2026, pitcher_rates=worse,
            pitcher_rates_vs_lhh=dict(worse), pitcher_rates_vs_rhh=dict(worse),
        )
        pitching = decision_cards.pitcher_card(
            arm, {"g": 32, "gs": 32, "ip": "190.0", "era": 3.14, "w": 15, "whip": 1.05, "xfip": 3.21, "war": 4.2, "k_9": 9.4, "bb_9": 2.2}, engine
        )
        self.assertLess(_greenness(pitching["shade"]), 0)
        self.assertEqual(pitching["shade"], decision_cards.pitcher_shade(decision_cards.pitcher_woba_above_average(engine, arm.throws)))
        self.assertEqual(pitching["era_label"], "3.14")
        self.assertEqual(pitching["wins_label"], "15")
        self.assertEqual(pitching["whip_label"], "1.05")
        quiet = render_to_string("includes/decision_card.html", {"card": pitching, "stats_view": "normal"})
        self.assertNotIn("background-color", quiet)
        self.assertNotIn("xFIP", quiet)
        self.assertNotIn("K/9", quiet)
        self.assertIn("3.14 ERA", quiet)
        self.assertIn("15 W", quiet)
        self.assertIn("1.05 WHIP", quiet)
        self.assertIn("34 starts", quiet)
        loud = render_to_string("includes/decision_card.html", {"card": pitching, "stats_view": "advanced"})
        self.assertIn("xFIP", loud)
        self.assertIn("K/9", loud)
        self.assertIn(f"background-color: {pitching['shade']}", loud)
