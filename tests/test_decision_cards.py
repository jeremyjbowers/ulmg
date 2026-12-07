# ABOUTME: Tests the cards a manager reads while setting lineups and starters.
# ABOUTME: Plate appearances, the reliever innings table, speed, and the pale good-to-bad wash.

import re

from django.template.loader import render_to_string
from django.test import TestCase

from ulmg import decision_cards, models, usage


def _greenness(color):
    red, green, _blue = [int(color[i:i + 2], 16) for i in (1, 3, 5)]
    return green - red


# A league-average hitter line in the engine's keys.
LEAGUE_RATES = {
    "k": 0.22, "bb": 0.08, "hbp": 0.01, "single": 0.14,
    "double": 0.045, "triple": 0.004, "hr": 0.03, "bip_out": 0.471,
}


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
        self.assertNotIn("SS", shown["defense_label"])
        self.assertEqual(shown["positions"], ["1B", "LF", "CF", "RF", "DH"])

        utility = self.player("Corner", position="LF")
        card = models.Card.objects.create(
            player=utility, season=2026, primary_position="LF",
            defense={"LF": 2.0, "1B": 6.0, "2B": -0.9, "3B": -1.0, "SS": -8.0},
        )
        shown = decision_cards.hitter_card(utility, {}, card)
        self.assertIn("2B -0.9", shown["defense_label"])
        self.assertNotIn("3B", shown["defense_label"])
        self.assertNotIn("SS", shown["defense_label"])
        self.assertEqual(shown["positions"], ["1B", "2B", "LF", "CF", "RF", "DH"])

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
        self.assertEqual(shown["shade"], decision_cards.pitcher_shade(3.21))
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

    def test_the_hitter_wash_is_the_card_against_the_league_in_a_neutral_park(self):
        self.league_line()
        player = self.player("Neutral")
        better = dict(LEAGUE_RATES, single=LEAGUE_RATES["single"] + 0.03, bip_out=LEAGUE_RATES["bip_out"] - 0.03)
        card = models.Card.objects.create(
            player=player, season=2026, hitter_rates=better,
            hitter_rates_vs_lhp=dict(LEAGUE_RATES), hitter_rates_vs_rhp=better,
        )
        shown = decision_cards.hitter_card(player, {"pa": 489, "war": 1.2, "wrc_plus": 60}, card)
        # A lefty sees right-handers in 75 of 100 PA, so three quarters of the single edge counts.
        above = 0.75 * 0.03 * decision_cards.WOBA_WEIGHTS["single"]
        self.assertAlmostEqual(decision_cards.neutral_woba_above_average(card, "L"), above)
        self.assertEqual(shown["shade"], decision_cards.hitter_shade(above))
        self.assertGreater(_greenness(shown["shade"]), 0)

    def test_a_right_handed_batter_uses_the_right_handed_mix(self):
        self.league_line()
        player = models.Player.objects.create(name="Righty", position="OF", level="V", bats="R", throws="R")
        better = dict(LEAGUE_RATES, hr=LEAGUE_RATES["hr"] + 0.01, bip_out=LEAGUE_RATES["bip_out"] - 0.01)
        card = models.Card.objects.create(
            player=player, season=2026, hitter_rates=better,
            hitter_rates_vs_lhp=better, hitter_rates_vs_rhp=dict(LEAGUE_RATES),
        )
        self.assertAlmostEqual(
            decision_cards.neutral_woba_above_average(card, "R"), 0.3 * 0.01 * decision_cards.WOBA_WEIGHTS["hr"]
        )

    def test_a_card_without_splits_uses_its_overall_line(self):
        self.league_line()
        player = self.player("No splits")
        card = models.Card.objects.create(player=player, season=2026, hitter_rates=dict(LEAGUE_RATES))
        self.assertAlmostEqual(decision_cards.neutral_woba_above_average(card, "L"), 0.0)
        self.assertIsNone(decision_cards.hitter_card(player, {"pa": 600, "wrc_plus": 140}, card)["shade"])

    def test_no_card_or_no_league_line_is_no_wash(self):
        player = self.player("Unlined")
        card = models.Card.objects.create(player=player, season=2026, hitter_rates=dict(LEAGUE_RATES))
        self.assertIsNone(decision_cards.neutral_woba_above_average(card, "L"))
        self.assertIsNone(decision_cards.hitter_card(player, {"pa": 600, "wrc_plus": 140}, card)["shade"])
        self.assertIsNone(decision_cards.hitter_card(player, {"pa": 600, "wrc_plus": 140}, None)["shade"])

    def test_load_reads_the_league_line_once_for_every_card(self):
        self.league_line(2025)
        first = self.player("First")
        second = self.player("Second")
        for player in (first, second):
            models.Card.objects.create(player=player, season=2025, hitter_rates=dict(LEAGUE_RATES))
        _stats, stored = decision_cards.load([first, second], 2026)
        with self.assertNumQueries(0):
            for player in (first, second):
                decision_cards.neutral_woba_above_average(stored[player.id], "L")

    def test_the_hitter_wash_is_centered_on_a_league_average_card(self):
        self.assertEqual(decision_cards.WOBA_SPAN, 0.040)
        self.assertIsNone(decision_cards.hitter_shade(0))
        self.assertEqual(decision_cards.hitter_shade(0.040), decision_cards.shade_color(1))
        self.assertEqual(decision_cards.hitter_shade(-0.040), decision_cards.shade_color(-1))
        self.assertEqual(decision_cards.hitter_shade(0.020), decision_cards.shade_color(0.5))

    def test_the_wash_runs_from_a_pale_green_to_a_light_pink(self):
        self.assertIsNone(decision_cards.hitter_shade(0))
        self.assertIsNone(decision_cards.pitcher_shade(4.10))
        self.assertIsNone(decision_cards.hitter_shade(None))
        self.assertIsNone(decision_cards.pitcher_shade(""))
        green = decision_cards.hitter_shade(0.040)
        pink = decision_cards.hitter_shade(-0.040)
        self.assertEqual(green, decision_cards.shade_color(1))
        self.assertEqual(pink, decision_cards.shade_color(-1))
        self.assertEqual(decision_cards.pitcher_shade(2.5), green)
        self.assertEqual(decision_cards.pitcher_shade(6.0), pink)
        for color in (green, pink):
            channels = [int(color[i:i + 2], 16) for i in (1, 3, 5)]
            self.assertTrue(all(channel >= 190 for channel in channels), color)
        modest = decision_cards.hitter_shade(0.016)
        red, green_channel, _ = [int(modest[i:i + 2], 16) for i in (1, 3, 5)]
        self.assertIsNotNone(modest)
        self.assertNotEqual(modest, green)
        self.assertGreater(green_channel, red)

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
        self.assertNotEqual(shown["shade_vs_l"], shown["shade_vs_r"])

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

    def test_the_card_wash_is_the_bat_and_each_split_keeps_its_own(self):
        # Mixed 25/75 by hand, this card is over the league, so green. A .311 OPS vs LHP is pink, and it
        # belongs on that line: the name and the WAR stay on the player wash.
        self.league_line()
        player = self.player("Glove first")
        card = models.Card.objects.create(
            player=player,
            season=2026,
            hitter_rates_vs_lhp={"k": 0, "bb": 0.1, "hbp": 0, "single": 0.1, "double": 0, "triple": 0, "hr": 0},
            hitter_rates_vs_rhp={"k": 0, "bb": 0, "hbp": 0, "single": 0.2, "double": 0, "triple": 0, "hr": 0.1},
        )
        shown = decision_cards.hitter_card(player, {"pa": 600, "war": 4.4, "wrc_plus": 140}, card)
        self.assertEqual(shown["shade"], decision_cards.hitter_shade(decision_cards.neutral_woba_above_average(card, "L")))
        self.assertGreater(_greenness(shown["shade"]), 0)
        self.assertNotEqual(shown["shade_vs_l"], shown["shade"])
        html = render_to_string("includes/decision_card.html", {"card": shown})
        open_tag = html.split(">", 1)[0]
        self.assertIn(f"background-color: {shown['shade']}", open_tag)
        self.assertNotIn(shown["shade_vs_l"], open_tag)
        self.assertNotIn("linear-gradient", html)
        self.assertLess(html.index(f"background-color: {shown['shade_vs_l']}"), html.index("vsL"))
        self.assertLess(html.index("vsL"), html.index(f"background-color: {shown['shade_vs_r']}"))
        self.assertLess(html.index(f"background-color: {shown['shade_vs_r']}"), html.index("vsR"))

    def test_a_couple_points_of_ops_do_not_wash_like_a_soft_line(self):
        # .348 + .370 = .718, two points under the .720 center, so no wash.
        # .329 + .356 = .685 is pink. .311 + .440 = .751 is green.
        self.assertIsNone(decision_cards.ops_shade(0.348 + 0.370))
        self.assertIsNotNone(decision_cards.ops_shade(0.329 + 0.356))
        self.assertIsNotNone(decision_cards.ops_shade(0.311 + 0.440))
        # Forty and twenty points of wOBA over the league are both green, forty at the full green.
        self.assertGreaterEqual(
            _greenness(decision_cards.hitter_shade(0.040)),
            _greenness(decision_cards.hitter_shade(0.020)),
        )
        self.assertGreater(_greenness(decision_cards.hitter_shade(0.020)), 0)

    def test_an_ordinary_line_against_righties_does_not_paint_over_the_card_wash(self):
        self.league_line()
        player = self.player("Ordinary vs righties")
        card = models.Card.objects.create(
            player=player,
            season=2026,
            hitter_rates_vs_lhp={
                "k": 0.2, "bb": 0.05, "hbp": 0.01, "single": 0.16,
                "double": 0.05, "triple": 0, "hr": 0.04,
            },
            hitter_rates_vs_rhp={
                "k": 0.2, "bb": 0.05, "hbp": 0, "single": 0.25,
                "double": 0.05, "triple": 0, "hr": 0,
            },
        )
        shown = decision_cards.hitter_card(player, {"pa": 600, "war": 4.4, "wrc_plus": 140}, card)
        self.assertIsNone(shown["shade_vs_r"])
        self.assertIsNotNone(shown["shade_vs_l"])
        html = render_to_string("includes/decision_card.html", {"card": shown})
        open_tag = html.split(">", 1)[0]
        self.assertIn(f"background-color: {shown['shade']}", open_tag)
        self.assertIn(f"background-color: {shown['shade_vs_l']}", html)
        self.assertNotIn('text-right" style=', html)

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
        self.assertIn(f"background-color: {shown['shade']}", advanced)
        self.assertIn("WAR", advanced)
        self.assertNotIn("28 HR", advanced)

        arm = self.player("Ace", position="P")
        pitching = decision_cards.pitcher_card(
            arm, {"g": 32, "gs": 32, "ip": "190.0", "era": 3.14, "w": 15, "whip": 1.05, "xfip": 3.21, "war": 4.2, "k_9": 9.4, "bb_9": 2.2}, None
        )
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
