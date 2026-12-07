# ABOUTME: Tests park-neutral cards: a player's real MLB home park comes out of his counts before the true-talent blend.
# ABOUTME: Covers the half-weighted factors, the MLB org to Venue lookup, and generate_cards end to end on real venue rows.
from io import StringIO
from types import SimpleNamespace

from django.core.management import call_command
from django.test import SimpleTestCase, TestCase

from ulmg import cards, models, park
from tests.test_cards import FG_HITTER_ROW, FG_PITCHER_ROW, HITTER_EXPECTED, processed

# A hitter's park: home runs and triples carry, singles are average, doubles play down.
HITTERS_PARK = {"single": 1.0, "double": 0.9, "triple": 1.3, "hr": 1.2, "hit": 1.1}


def _venue(**kwargs):
    blank = {
        "park_factor": None,
        "pf_runs": None,
        "pf_h": None,
        "pf_1b": None,
        "pf_2b": None,
        "pf_3b": None,
        "pf_hr": None,
    }
    blank.update(kwargs)
    return SimpleNamespace(**blank)


class HomeHalfTestCase(SimpleTestCase):
    def test_half_the_games_are_at_home(self):
        self.assertAlmostEqual(cards.home_half(1.2), 1.1)
        self.assertAlmostEqual(cards.home_half(0.9), 0.95)
        self.assertAlmostEqual(cards.home_half(1.0), 1.0)


class ParkNeutralHitStatsTestCase(SimpleTestCase):
    def setUp(self):
        self.raw = processed(FG_HITTER_ROW)
        self.neutral = cards.park_neutral_hit_stats(self.raw, HITTERS_PARK)

    def test_each_hit_type_divides_by_its_half_weighted_factor(self):
        self.assertAlmostEqual(self.neutral["1b"], 90 / 1.0)
        self.assertAlmostEqual(self.neutral["2b"], 30 / 0.95)
        self.assertAlmostEqual(self.neutral["3b"], 3 / 1.15)
        self.assertAlmostEqual(self.neutral["hr"], 24 / 1.1)

    def test_hits_are_the_sum_of_the_neutral_hit_types(self):
        self.assertAlmostEqual(self.neutral["h"], 90 + 30 / 0.95 + 3 / 1.15 + 24 / 1.1)

    def test_plate_appearances_at_bats_and_walks_stay_actual(self):
        for key in ("pa", "ab", "so", "bb", "hbp", "xavg", "xslg"):
            self.assertEqual(self.neutral.get(key), self.raw.get(key), key)

    def test_the_raw_stats_are_not_changed(self):
        self.assertEqual(self.raw["hr"], 24)

    def test_no_park_leaves_the_stats_as_they_are(self):
        self.assertIs(cards.park_neutral_hit_stats(self.raw, None), self.raw)
        self.assertIsNone(cards.park_neutral_hit_stats(None, HITTERS_PARK))

    def test_the_blend_reads_the_neutral_counts(self):
        raw = processed(FG_HITTER_ROW, **HITTER_EXPECTED)
        in_park = cards.true_talent_hitter_rates(raw)
        neutral = cards.true_talent_hitter_rates(cards.park_neutral_hit_stats(raw, HITTERS_PARK))
        self.assertLess(neutral["hr"], in_park["hr"])
        self.assertGreater(neutral["bip_out"], in_park["bip_out"])
        self.assertAlmostEqual(sum(neutral.values()), 1.0)
        for key in ("k", "bb", "hbp"):
            self.assertAlmostEqual(neutral[key], in_park[key])


class ParkNeutralPitchStatsTestCase(SimpleTestCase):
    def setUp(self):
        self.raw = processed(FG_PITCHER_ROW)
        self.neutral = cards.park_neutral_pitch_stats(self.raw, HITTERS_PARK)

    def test_home_runs_divide_by_the_half_weighted_home_run_factor(self):
        self.assertAlmostEqual(self.neutral["hr"], 24 / 1.1)

    def test_other_hits_divide_by_the_half_weighted_hit_factor(self):
        self.assertAlmostEqual(self.neutral["h"] - self.neutral["hr"], (160 - 24) / 1.05)

    def test_batters_faced_strikeouts_and_walks_stay_actual(self):
        for key in ("tbf", "so", "bb", "hbp", "ip"):
            self.assertEqual(self.neutral.get(key), self.raw.get(key), key)

    def test_a_pitcher_in_a_hitters_park_gets_a_better_card(self):
        in_park = cards.true_talent_pitcher_rates(self.raw)
        neutral = cards.true_talent_pitcher_rates(self.neutral)
        self.assertLess(neutral["hr"], in_park["hr"])
        self.assertLess(neutral["h"], in_park["h"])

    def test_no_park_leaves_the_stats_as_they_are(self):
        self.assertIs(cards.park_neutral_pitch_stats(self.raw, None), self.raw)
        self.assertIsNone(cards.park_neutral_pitch_stats(None, HITTERS_PARK))


class NeutralFactorsTestCase(SimpleTestCase):
    def test_each_event_reads_its_own_index(self):
        factors = park.neutral_factors(_venue(pf_1b=101, pf_2b=90, pf_3b=130, pf_hr=120, pf_h=104, park_factor=105))
        self.assertEqual(factors, {"single": 1.01, "double": 0.9, "triple": 1.3, "hr": 1.2, "hit": 1.04})

    def test_an_event_with_no_index_uses_the_park_factor_like_the_sim(self):
        factors = park.neutral_factors(_venue(pf_hr=120, park_factor=105))
        self.assertEqual(factors["single"], 1.05)
        self.assertEqual(factors["hit"], 1.05)
        self.assertEqual(factors["hr"], 1.2)

    def test_then_the_runs_index(self):
        self.assertEqual(park.neutral_factors(_venue(pf_runs=97))["double"], 0.97)

    def test_a_park_with_no_scores_is_not_a_park(self):
        self.assertIsNone(park.neutral_factors(_venue()))
        self.assertIsNone(park.neutral_factors(None))


class MlbOrgVenueTestCase(TestCase):
    def setUp(self):
        self.seattle = models.Venue.objects.create(
            name="T-Mobile Park", mlb_team="Mariners", mlb_venue_id="680", mlb_venue_url="u", pf_hr=91
        )
        self.giants = models.Venue.objects.create(
            name="Oracle Park", mlb_team="Giants", mlb_venue_id="2395", mlb_venue_url="u", pf_hr=82
        )

    def test_fangraphs_abbreviations_find_the_club_park(self):
        venues = park.mlb_org_venues()
        self.assertEqual(park.venue_for_mlb_org("SEA", venues), self.seattle)
        self.assertEqual(park.venue_for_mlb_org("SFG", venues), self.giants)

    def test_a_player_on_two_teams_has_no_single_park(self):
        venues = park.mlb_org_venues()
        self.assertIsNone(park.venue_for_mlb_org("- - -", venues))
        self.assertIsNone(park.venue_for_mlb_org("", venues))
        self.assertIsNone(park.venue_for_mlb_org(None, venues))

    def test_a_club_with_no_venue_row_has_no_park(self):
        self.assertIsNone(park.venue_for_mlb_org("COL", park.mlb_org_venues()))


class GenerateParkNeutralCardsTestCase(TestCase):
    def setUp(self):
        self.coors = models.Venue.objects.create(
            name="Coors Field", mlb_team="Rockies", mlb_venue_id="19", mlb_venue_url="u",
            park_factor=113, pf_1b=110, pf_2b=112, pf_3b=180, pf_hr=110, pf_h=111,
        )
        self.hitter = models.Player.objects.create(name="Mountain Hitter", position="IF", fg_id="990001", bats="R")
        self.pitcher = models.Player.objects.create(name="Mountain Arm", position="P", fg_id="990002", throws="R")
        self.split = processed(FG_HITTER_ROW, PA=200, AB=176, **{"1B": 30, "2B": 10, "3B": 1, "HR": 8, "SO": 40, "BB": 20, "HBP": 2})
        self.hitter_pss = models.PlayerStatSeason.objects.create(
            player=self.hitter, season=2025, classification="1-mlb", mlb_org="SEA",
            hit_stats=processed(FG_HITTER_ROW, TeamNameAbb="COL", **HITTER_EXPECTED), split_stats={"bat_vs_rhp": self.split},
        )
        self.pitcher_pss = models.PlayerStatSeason.objects.create(
            player=self.pitcher, season=2025, classification="1-mlb",
            pitch_stats=processed(FG_PITCHER_ROW, TeamNameAbb="COL", FB=220),
        )

    def generate(self):
        out = StringIO()
        call_command("generate_cards", "--season", "2025", stdout=out)
        return out.getvalue()

    def factors(self):
        return park.neutral_factors(self.coors)

    def test_the_hitter_card_comes_from_park_neutral_counts(self):
        self.generate()
        card = models.Card.objects.get(player=self.hitter, season=2025)
        expected = cards.true_talent_hitter_rates(cards.park_neutral_hit_stats(self.hitter_pss.hit_stats, self.factors()))
        self.assertEqual(card.hitter_rates, expected)
        self.assertLess(card.hitter_rates["hr"], cards.true_talent_hitter_rates(self.hitter_pss.hit_stats)["hr"])

    def test_the_split_comes_from_park_neutral_counts(self):
        self.generate()
        card = models.Card.objects.get(player=self.hitter, season=2025)
        overall = cards.true_talent_hitter_rates(cards.park_neutral_hit_stats(self.hitter_pss.hit_stats, self.factors()))
        expected = cards.hitter_split_rates(cards.park_neutral_hit_stats(self.split, self.factors()), overall)
        for key, rate in expected.items():
            self.assertAlmostEqual(card.hitter_rates_vs_rhp[key], rate, msg=key)

    def test_the_pitcher_card_comes_from_park_neutral_counts(self):
        self.generate()
        card = models.Card.objects.get(player=self.pitcher, season=2025)
        expected = cards.true_talent_pitcher_rates(cards.park_neutral_pitch_stats(self.pitcher_pss.pitch_stats, self.factors()))
        self.assertEqual(card.pitcher_rates, expected)
        self.assertLess(card.pitcher_rates["hr"], cards.true_talent_pitcher_rates(self.pitcher_pss.pitch_stats)["hr"])

    def test_the_stored_stats_stay_actual(self):
        self.generate()
        self.hitter_pss.refresh_from_db()
        self.assertEqual(self.hitter_pss.hit_stats["hr"], 24)

    def test_the_progress_line_names_the_park(self):
        output = self.generate()
        self.assertIn("Mountain Hitter (park-neutral: Coors Field)", output)

    def test_the_club_on_his_stat_line_wins_over_the_roster_club(self):
        self.hitter_pss.mlb_org = "COL"
        self.hitter_pss.hit_stats = dict(self.hitter_pss.hit_stats, mlb_org="SEA")
        self.hitter_pss.save()
        output = self.generate()
        self.assertNotIn("Mountain Hitter (park-neutral", output)

    def test_the_roster_club_is_used_when_the_stat_line_has_none(self):
        stats = dict(self.hitter_pss.hit_stats)
        stats.pop("mlb_org")
        self.hitter_pss.hit_stats = stats
        self.hitter_pss.mlb_org = "COL"
        self.hitter_pss.save()
        self.assertIn("Mountain Hitter (park-neutral: Coors Field)", self.generate())

    def test_a_player_with_no_single_park_keeps_his_counts_and_is_reported(self):
        self.hitter_pss.hit_stats = dict(self.hitter_pss.hit_stats, mlb_org="- - -")
        self.hitter_pss.mlb_org = "COL"
        self.hitter_pss.save()
        output = self.generate()
        card = models.Card.objects.get(player=self.hitter, season=2025)
        self.assertEqual(card.hitter_rates, cards.true_talent_hitter_rates(self.hitter_pss.hit_stats))
        self.assertIn("1 cards kept their counts as played (no single scored home park)", output)
