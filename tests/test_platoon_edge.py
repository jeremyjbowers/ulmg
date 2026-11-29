# ABOUTME: Tests for the league platoon edge: league lines by handedness, splits regressed toward them, and the edge counted once per matchup.
# ABOUTME: League lines come from the 2025 MLB handedness fixture or constructed split rows; the engine test runs the real binary.
import json
import os
from io import StringIO

from django.core.management import call_command
from django.test import SimpleTestCase, TestCase, override_settings

from tests.engine_process import FIXTURE_PATH, shared_engine
from tests.test_platoon_splits import platoon_cards
from ulmg import cards, engine_client, models

PLATOON_FIXTURE = os.path.join(os.path.dirname(__file__), "..", "engine", "fixtures", "platoon_2025.json")
HITTER_KEYS = ["k", "bb", "hbp", "single", "double", "triple", "hr", "bip_out"]
PITCHER_KEYS = ["k", "bb", "hbp", "hr", "h"]

# The engine's league line (engine/src/sim.rs LEAGUE_K and the rest): a pitcher who equals it hands back the hitter's rates.
ENGINE_LEAGUE_PITCHER = {"k": 0.226, "bb": 0.084, "hbp": 0.011, "hr": 0.031, "h": 0.192}


def fixture_cells():
    """The 2025 handedness cells in the stored shape: PA plus eight hitter rates summing to 1."""
    with open(PLATOON_FIXTURE) as f:
        raw = json.load(f)["cells"]
    stored = {}
    for key, cell in raw.items():
        rates = {name: cell[name] for name in HITTER_KEYS if name != "bip_out"}
        rates["bip_out"] = 1 - sum(rates.values())
        stored[key] = dict(rates, pa=cell["pa"])
    return stored


def counts(pa, so, bb, hbp, singles, doubles, triples, hr):
    """One hitter split row as the split loader stores it."""
    return {"pa": pa, "so": so, "bb": bb, "hbp": hbp, "1b": singles, "2b": doubles, "3b": triples, "hr": hr}


class LeaguePlatoonCellsTestCase(SimpleTestCase):
    def test_counts_each_batter_on_the_side_he_hits_from(self):
        rows = [
            ("L", {"bat_vs_lhp": counts(100, 30, 8, 1, 14, 4, 0, 2), "bat_vs_rhp": counts(400, 80, 40, 4, 60, 20, 2, 14)}),
            ("R", {"bat_vs_lhp": counts(200, 40, 18, 2, 30, 9, 1, 7), "bat_vs_rhp": counts(300, 70, 21, 3, 44, 12, 1, 9)}),
            ("S", {"bat_vs_lhp": counts(150, 30, 12, 1, 22, 6, 1, 4), "bat_vs_rhp": counts(450, 99, 36, 4, 63, 18, 2, 13)}),
        ]
        cells = cards.league_platoon_cells(rows)
        self.assertEqual(sorted(cells), ["LvL", "LvR", "RvL", "RvR"])
        self.assertEqual(cells["LvL"]["pa"], 100)
        self.assertEqual(cells["LvR"]["pa"], 850, "a switch hitter bats left against a right-hander")
        self.assertEqual(cells["RvL"]["pa"], 350, "a switch hitter bats right against a left-hander")
        self.assertEqual(cells["RvR"]["pa"], 300)
        self.assertAlmostEqual(cells["LvR"]["k"], (80 + 99) / 850)
        self.assertAlmostEqual(cells["RvL"]["hr"], (7 + 4) / 350)
        self.assertAlmostEqual(sum(cells["LvR"][key] for key in HITTER_KEYS), 1.0)

    def test_rows_without_a_side_or_splits_count_nowhere(self):
        rows = [
            (None, {"bat_vs_lhp": counts(100, 30, 8, 1, 14, 4, 0, 2)}),
            ("R", None),
            ("R", {"pit_vs_lhh": {"tbf": 300}}),
        ]
        self.assertEqual(cards.league_platoon_cells(rows), {})


class PlatoonBaselinesTestCase(SimpleTestCase):
    def test_overall_is_the_plate_appearance_weighted_line(self):
        cells = fixture_cells()
        baselines = cards.platoon_baselines(cells)
        total = sum(cell["pa"] for cell in cells.values())
        expected_k = sum(cell["pa"] * cell["k"] for cell in cells.values()) / total
        self.assertAlmostEqual(baselines["overall"]["k"], expected_k)
        self.assertAlmostEqual(sum(baselines["overall"].values()), 1.0)
        self.assertEqual(sorted(baselines["cells"]), ["LvL", "LvR", "RvL", "RvR"])
        self.assertNotIn("pa", baselines["cells"]["LvR"])

    def test_a_thin_cell_leaves_the_edge_out(self):
        cells = fixture_cells()
        cells["LvL"]["pa"] = cards.PLATOON_CELL_MIN_PA - 1
        self.assertIsNone(cards.platoon_baselines(cells))

    def test_a_missing_cell_leaves_the_edge_out(self):
        cells = fixture_cells()
        del cells["RvL"]
        self.assertIsNone(cards.platoon_baselines(cells))
        self.assertIsNone(cards.platoon_baselines(None))


class PlatoonShiftTestCase(SimpleTestCase):
    def setUp(self):
        self.baselines = cards.platoon_baselines(fixture_cells())

    def test_a_league_average_hitter_moved_to_a_cell_is_that_cell(self):
        shifted = cards.add_platoon_edge(self.baselines["overall"], self.baselines, "LvR")
        for key in HITTER_KEYS:
            self.assertAlmostEqual(shifted[key], self.baselines["cells"]["LvR"][key])

    def test_a_league_average_pitcher_moved_to_a_cell_is_that_cell(self):
        overall = cards.pitcher_view(self.baselines["overall"])
        shifted = cards.add_platoon_edge(overall, self.baselines, "RvL")
        cell = cards.pitcher_view(self.baselines["cells"]["RvL"])
        self.assertEqual(sorted(shifted), sorted(PITCHER_KEYS))
        for key in PITCHER_KEYS:
            self.assertAlmostEqual(shifted[key], cell[key])

    def test_removing_the_edge_undoes_adding_it(self):
        batter, pitcher = platoon_cards()
        for rates in (batter.hitter_rates, pitcher.pitcher_rates):
            there_and_back = cards.remove_platoon_edge(cards.add_platoon_edge(rates, self.baselines, "LvL"), self.baselines, "LvL")
            for key, value in rates.items():
                self.assertAlmostEqual(there_and_back[key], value)

    def test_shifted_hitter_rates_still_sum_to_one(self):
        batter, _ = platoon_cards()
        shifted = cards.add_platoon_edge(batter.hitter_rates, self.baselines, "LvL")
        self.assertEqual(list(shifted), HITTER_KEYS)
        self.assertAlmostEqual(sum(shifted.values()), 1.0)

    def test_the_edge_moves_rates_the_way_the_league_split_does(self):
        batter, _ = platoon_cards()
        # Left-handed batters strike out more against lefties and homer more against righties.
        self.assertGreater(cards.add_platoon_edge(batter.hitter_rates, self.baselines, "LvL")["k"], batter.hitter_rates["k"])
        self.assertGreater(cards.add_platoon_edge(batter.hitter_rates, self.baselines, "LvR")["hr"], batter.hitter_rates["hr"])


class PlateAppearanceRatesPlatoonTestCase(SimpleTestCase):
    def setUp(self):
        self.batter, self.pitcher = platoon_cards()
        self.baselines = cards.platoon_baselines(fixture_cells())

    def test_the_pitcher_split_gives_back_the_league_edge_the_batter_split_carries(self):
        rates = cards.plate_appearance_rates(self.batter, self.pitcher, "L", "R", self.baselines)
        self.assertEqual(rates["hitter_rates"], self.batter.hitter_rates_vs_rhp)
        expected = cards.remove_platoon_edge(self.pitcher.pitcher_rates_vs_lhh, self.baselines, "LvR")
        self.assertEqual(rates["pitcher_rates"], expected)

    def test_a_switch_hitter_against_a_left_hander_is_the_right_handed_cell(self):
        rates = cards.plate_appearance_rates(self.batter, self.pitcher, "S", "L", self.baselines)
        expected = cards.remove_platoon_edge(self.pitcher.pitcher_rates_vs_rhh, self.baselines, "RvL")
        self.assertEqual(rates["pitcher_rates"], expected)

    def test_without_a_league_line_the_splits_pass_through(self):
        rates = cards.plate_appearance_rates(self.batter, self.pitcher, "L", "R", None)
        self.assertEqual(rates["pitcher_rates"], self.pitcher.pitcher_rates_vs_lhh)

    def test_a_batter_without_a_split_leaves_the_pitcher_split_whole(self):
        batter = models.Card(hitter_rates=self.batter.hitter_rates)
        rates = cards.plate_appearance_rates(batter, self.pitcher, "L", "R", self.baselines)
        self.assertEqual(rates["hitter_rates"], batter.hitter_rates)
        self.assertEqual(rates["pitcher_rates"], self.pitcher.pitcher_rates_vs_lhh)

    def test_a_pitcher_without_a_split_is_his_overall_card(self):
        pitcher = models.Card(pitcher_rates=self.pitcher.pitcher_rates)
        rates = cards.plate_appearance_rates(self.batter, pitcher, "L", "R", self.baselines)
        self.assertEqual(rates["hitter_rates"], self.batter.hitter_rates_vs_rhp)
        self.assertEqual(rates["pitcher_rates"], pitcher.pitcher_rates)

    def test_unknown_hands_use_the_overall_cards(self):
        rates = cards.plate_appearance_rates(self.batter, self.pitcher, None, None, self.baselines)
        self.assertEqual(rates["hitter_rates"], self.batter.hitter_rates)
        self.assertEqual(rates["pitcher_rates"], self.pitcher.pitcher_rates)


class PlatoonEdgeEngineTestCase(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.engine = shared_engine()
        overridden = override_settings(ENGINE_URL=cls.engine.url)
        overridden.enable()
        cls.addClassCleanup(overridden.disable)

    def matchup_with(self, rates):
        with open(FIXTURE_PATH) as f:
            state = engine_client.start(json.load(f), seed=1)
        batting = state["away"]
        batting["lineup"][batting["batter_index"]]["rates"] = rates["hitter_rates"]
        fielding = state["home"]
        for pitcher in fielding["pitchers"]:
            if pitcher["id"] == fielding["pitcher_slot"]:
                pitcher["rates"] = rates["pitcher_rates"]
        return engine_client.matchup(state)["probabilities"]

    def test_a_league_average_pitcher_split_plays_like_an_average_pitcher(self):
        # A league-average right-hander's split against lefties, with no sample of his own, is his
        # card moved by the league edge. Facing it, a lefty's split should play as if he faced an
        # average pitcher: the edge his own split carries, counted once.
        baselines = cards.platoon_baselines(fixture_cells())
        batter, _ = platoon_cards()
        split = cards.pitcher_split_rates({}, cards.add_platoon_edge(ENGINE_LEAGUE_PITCHER, baselines, "LvR"))
        pitcher = models.Card(pitcher_rates=dict(ENGINE_LEAGUE_PITCHER), pitcher_rates_vs_lhh=split)

        counted_once = self.matchup_with(cards.plate_appearance_rates(batter, pitcher, "L", "R", baselines))
        average = self.matchup_with({"hitter_rates": batter.hitter_rates_vs_rhp, "pitcher_rates": ENGINE_LEAGUE_PITCHER})
        counted_twice = self.matchup_with(cards.plate_appearance_rates(batter, pitcher, "L", "R", None))
        for key, value in average.items():
            self.assertAlmostEqual(counted_once[key], value, places=9)
        self.assertGreater(abs(counted_twice["hr"] - average["hr"]), 0.001)


def big_split(pa, k_rate):
    """A split row large enough to carry its own league cell."""
    so = round(pa * k_rate)
    return counts(pa, so, round(pa * 0.08), round(pa * 0.01), round(pa * 0.14), round(pa * 0.045), round(pa * 0.004), round(pa * 0.03))


class GeneratePlatoonCardsTestCase(TestCase):
    SEASON = 2025

    def setUp(self):
        self.lefty = self.hitter("Left Bat", "L", vs_lhp=big_split(1500, 0.27), vs_rhp=big_split(1500, 0.21))
        self.righty = self.hitter("Right Bat", "R", vs_lhp=big_split(1500, 0.20), vs_rhp=big_split(1500, 0.23))
        self.no_splits = self.hitter("No Splits", "L")
        self.pitcher = models.Player.objects.create(name="Right Arm", position="P", fg_id="880010", throws="R")
        models.PlayerStatSeason.objects.create(
            player=self.pitcher,
            season=self.SEASON,
            classification="1-mlb",
            pitch_stats={"tbf": 700, "so": 175, "bb": 56, "hbp": 7, "hr": 21, "h": 154, "fb": 200},
            split_stats={"pit_vs_lhh": {"tbf": 300, "so": 66, "bb": 30, "hbp": 3, "hr": 12, "h": 72}},
        )

    def hitter(self, name, bats, vs_lhp=None, vs_rhp=None):
        player = models.Player.objects.create(name=name, position="OF", fg_id=f"88{len(name):04d}{bats}", bats=bats)
        splits = {}
        if vs_lhp:
            splits["bat_vs_lhp"] = vs_lhp
        if vs_rhp:
            splits["bat_vs_rhp"] = vs_rhp
        models.PlayerStatSeason.objects.create(
            player=player,
            season=self.SEASON,
            classification="1-mlb",
            hit_stats=counts(600, 132, 48, 6, 84, 27, 2, 20),
            split_stats=splits or None,
        )
        return player

    def generate(self, *args):
        out = StringIO()
        call_command("generate_cards", "--season", str(self.SEASON), *args, stdout=out)
        return out.getvalue()

    def baselines(self):
        return cards.platoon_baselines(models.LeaguePlatoonLine.objects.get(season=self.SEASON).cells)

    def test_saves_the_season_league_platoon_line(self):
        self.generate()
        line = models.LeaguePlatoonLine.objects.get(season=self.SEASON)
        self.assertEqual({key: cell["pa"] for key, cell in line.cells.items()}, {"LvL": 1500, "LvR": 1500, "RvL": 1500, "RvR": 1500})
        self.assertAlmostEqual(line.cells["LvL"]["k"], round(1500 * 0.27) / 1500)

    def test_generating_twice_leaves_the_same_line_and_cards(self):
        self.generate()
        first_line = models.LeaguePlatoonLine.objects.get(season=self.SEASON).cells
        first_card = models.Card.objects.get(player=self.lefty, season=self.SEASON).hitter_rates_vs_lhp
        self.generate()
        self.assertEqual(models.LeaguePlatoonLine.objects.filter(season=self.SEASON).count(), 1)
        self.assertEqual(models.LeaguePlatoonLine.objects.get(season=self.SEASON).cells, first_line)
        self.assertEqual(models.Card.objects.filter(player=self.lefty, season=self.SEASON).count(), 1)
        self.assertEqual(models.Card.objects.get(player=self.lefty, season=self.SEASON).hitter_rates_vs_lhp, first_card)

    def test_a_hitter_split_regresses_toward_his_card_plus_the_league_edge(self):
        self.generate()
        card = models.Card.objects.get(player=self.lefty, season=self.SEASON)
        prior = cards.add_platoon_edge(card.hitter_rates, self.baselines(), "LvL")
        expected = cards.regress_split(cards.hitter_rates(big_split(1500, 0.27)), prior, 1500)
        for key in HITTER_KEYS:
            self.assertAlmostEqual(card.hitter_rates_vs_lhp[key], expected[key])

    def test_a_hitter_without_splits_still_carries_the_league_edge(self):
        self.generate()
        card = models.Card.objects.get(player=self.no_splits, season=self.SEASON)
        expected = cards.add_platoon_edge(card.hitter_rates, self.baselines(), "LvL")
        for key in HITTER_KEYS:
            self.assertAlmostEqual(card.hitter_rates_vs_lhp[key], expected[key])
        self.assertEqual(card.plate_appearances_vs_lhp, 0)

    def test_a_pitcher_split_regresses_toward_his_card_plus_the_league_edge(self):
        self.generate()
        card = models.Card.objects.get(player=self.pitcher, season=self.SEASON)
        prior = cards.add_platoon_edge(card.pitcher_rates, self.baselines(), "LvR")
        raw = cards.pitcher_rates({"tbf": 300, "so": 66, "bb": 30, "hbp": 3, "hr": 12, "h": 72})
        expected = cards.regress_split(raw, prior, 300)
        for key in PITCHER_KEYS:
            self.assertAlmostEqual(card.pitcher_rates_vs_lhh[key], expected[key])
        right = cards.add_platoon_edge(card.pitcher_rates, self.baselines(), "RvR")
        for key in PITCHER_KEYS:
            self.assertAlmostEqual(card.pitcher_rates_vs_rhh[key], right[key])

    def test_a_dry_run_saves_no_line(self):
        self.generate("--dry-run")
        self.assertFalse(models.LeaguePlatoonLine.objects.exists())

    def test_only_when_missing_builds_a_season_without_a_line(self):
        output = self.generate("--only-without-platoon-line")
        self.assertTrue(models.LeaguePlatoonLine.objects.filter(season=self.SEASON).exists())
        self.assertTrue(models.Card.objects.filter(player=self.lefty, season=self.SEASON).exists())
        self.assertIn("Generated", output)

    def test_only_when_missing_skips_a_season_that_has_a_line(self):
        self.generate()
        models.Card.objects.filter(player=self.lefty, season=self.SEASON).update(hitter_rates_vs_lhp=None)
        output = self.generate("--only-without-platoon-line")
        self.assertIsNone(models.Card.objects.get(player=self.lefty, season=self.SEASON).hitter_rates_vs_lhp)
        self.assertIn("already has a league platoon line", output)


class ThinSeasonCardsTestCase(TestCase):
    def test_a_season_too_thin_for_the_edge_regresses_toward_the_card(self):
        player = models.Player.objects.create(name="Lone Bat", position="OF", fg_id="880099", bats="L")
        split = counts(150, 40, 10, 1, 20, 6, 1, 3)
        models.PlayerStatSeason.objects.create(
            player=player,
            season=2025,
            classification="1-mlb",
            hit_stats=counts(600, 132, 48, 6, 84, 27, 2, 20),
            split_stats={"bat_vs_lhp": split},
        )
        call_command("generate_cards", "--season", "2025", stdout=StringIO())
        card = models.Card.objects.get(player=player, season=2025)
        expected = cards.regress_split(cards.hitter_rates(split), card.hitter_rates, 150)
        self.assertEqual(card.hitter_rates_vs_lhp, expected)
        self.assertTrue(models.LeaguePlatoonLine.objects.filter(season=2025).exists(), "the thin line is kept so a rerun can skip")
