# ABOUTME: Tests for engine cards: hitter/pitcher rates, running, fatigue, defense, fielding load, generation, display.
# ABOUTME: Stats are FanGraphs-shaped rows run through the real loader key processing; no HTTP is mocked.
import json
import os
import tempfile
from io import StringIO

from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import Client, SimpleTestCase, TestCase, override_settings

from ulmg import cards, decision_cards, models
from ulmg.management.commands.live_update_stats_from_fg_stats import Command as FgStatsCommand

FIXTURE_FLD = os.path.join(os.path.dirname(__file__), "fixtures", "fg_mlb_fld_sample.json")

# FanGraphs major-league batting/pitching rows, using the payload's own column names.
FG_HITTER_ROW = {
    "playerid": 990001,
    "xMLBAMID": 880001,
    "PlayerName": "Utility Infielder",
    "Season": 2025,
    "Age": 28,
    "G": 150,
    "AB": 528,
    "PA": 600,
    "H": 147,
    "1B": 90,
    "2B": 30,
    "3B": 3,
    "HR": 24,
    "BB": 60,
    "IBB": 3,
    "SO": 120,
    "HBP": 6,
    "SF": 4,
    "SH": 2,
    "SB": 20,
    "CS": 5,
    "Spd": 6.2,
    "AVG": 0.278,
    "OBP": 0.355,
    "SLG": 0.481,
    "K%": 0.2,
    "BB%": 0.1,
    "wRC+": 128,
    "TeamNameAbb": "SFG",
}

FG_PITCHER_ROW = {
    "playerid": 990002,
    "xMLBAMID": 880002,
    "PlayerName": "Starting Pitcher",
    "Season": 2025,
    "Age": 30,
    "G": 32,
    "GS": 32,
    "IP": 190.0,
    "TBF": 800,
    "H": 160,
    "HR": 24,
    "BB": 56,
    "IBB": 2,
    "HBP": 8,
    "SO": 200,
    "Pitches": 3040,
    "Start-IP": 190.0,
    "K%": 0.25,
    "TeamNameAbb": "SFG",
}


def processed(row, **overrides):
    """Run a FanGraphs row through the stats loader's key/value processing."""
    raw = dict(row, **overrides)
    command = FgStatsCommand()
    return {command._process_k(k): command._process_v(k, v) for k, v in raw.items()}


class HitterRatesTestCase(SimpleTestCase):
    def setUp(self):
        self.rates = cards.hitter_rates(processed(FG_HITTER_ROW))

    def test_each_rate_is_count_over_plate_appearances(self):
        self.assertAlmostEqual(self.rates["k"], 120 / 600)
        self.assertAlmostEqual(self.rates["bb"], 60 / 600)
        self.assertAlmostEqual(self.rates["hbp"], 6 / 600)
        self.assertAlmostEqual(self.rates["single"], 90 / 600)
        self.assertAlmostEqual(self.rates["double"], 30 / 600)
        self.assertAlmostEqual(self.rates["triple"], 3 / 600)
        self.assertAlmostEqual(self.rates["hr"], 24 / 600)

    def test_bip_out_is_the_remainder(self):
        self.assertAlmostEqual(self.rates["bip_out"], 1 - (120 + 60 + 6 + 90 + 30 + 3 + 24) / 600)

    def test_rates_sum_to_one(self):
        self.assertAlmostEqual(sum(self.rates.values()), 1.0)

    def test_keys_match_engine_hitter_rates(self):
        self.assertEqual(
            list(self.rates.keys()),
            ["k", "bb", "hbp", "single", "double", "triple", "hr", "bip_out"],
        )

    def test_no_plate_appearances_gives_no_rates(self):
        self.assertIsNone(cards.hitter_rates(processed(FG_HITTER_ROW, PA=0)))


class RunnerRatingsTestCase(SimpleTestCase):
    def setUp(self):
        self.stats = processed(FG_HITTER_ROW)

    def test_steal_prior_constants(self):
        self.assertEqual(cards.STEAL_PRIOR_ATTEMPTS, 10)
        self.assertEqual(cards.STEAL_PRIOR_SUCCESS_RATE, 0.72)

    def test_steal_success_is_regressed_toward_the_prior(self):
        self.assertAlmostEqual(cards.steal_success(self.stats), (20 + 10 * 0.72) / (20 + 5 + 10))

    def test_steal_success_with_zero_attempts_is_the_prior(self):
        stats = processed(FG_HITTER_ROW, SB=0, CS=0)
        self.assertAlmostEqual(cards.steal_success(stats), 0.72)

    def test_steal_success_with_a_missing_column_counts_it_as_zero(self):
        stats = processed(FG_HITTER_ROW)
        del stats["cs"]
        self.assertAlmostEqual(cards.steal_success(stats), (20 + 7.2) / 30)

    def test_steal_attempt_rate_is_attempts_per_time_reaching_first(self):
        self.assertAlmostEqual(cards.steal_attempt_rate(self.stats), (20 + 5) / (90 + 60 + 6))

    def test_steal_attempt_rate_without_reaching_first_is_none(self):
        stats = processed(FG_HITTER_ROW, **{"1B": 0, "BB": 0, "HBP": 0})
        self.assertIsNone(cards.steal_attempt_rate(stats))

    def test_the_selective_attempt_rate_is_11_percent_and_the_default_is_higher(self):
        self.assertEqual(cards.SELECTIVE_STEAL_ATTEMPT_RATE, 0.11)
        self.assertEqual(cards.DEFAULT_SEASON_STEAL_ATTEMPT_RATE, 0.25)
        self.assertGreater(cards.DEFAULT_SEASON_STEAL_ATTEMPT_RATE, cards.SELECTIVE_STEAL_ATTEMPT_RATE)

    def test_the_quoted_draw_uses_the_catcher_and_the_attempt_factor(self):
        self.assertEqual(cards.MARGINAL_STEAL_SUCCESS, 0.5)
        self.assertEqual(cards.PICKOFF_ON_STEAL, 0.04)
        self.assertEqual(cards.STEAL_SUCCESS_RATE, 0.75)
        self.assertEqual(cards.attempt_success_factor(None), 1.0)
        self.assertEqual(cards.attempt_success_factor(0.11), 1.0)
        factor = 0.11 / 0.25 + (1 - 0.11 / 0.25) * 0.5
        self.assertAlmostEqual(cards.attempt_success_factor(0.25), factor)
        self.assertAlmostEqual(cards.adjusted_steal_success(0.62, None, 0.25), 0.62 * factor)
        self.assertAlmostEqual(cards.adjusted_steal_success(None, None, 0.25), 0.75 * factor)
        self.assertAlmostEqual(cards.adjusted_steal_success(1.0, None, 0.11), 1.0)
        self.assertLess(
            cards.adjusted_steal_success(0.75, 0.40, 0.11),
            cards.adjusted_steal_success(0.75, None, 0.11),
        )
        self.assertGreater(
            cards.adjusted_steal_success(0.75, 0.05, 0.11),
            cards.adjusted_steal_success(0.75, None, 0.11),
        )

    def test_a_season_with_no_times_on_first_uses_the_default_attempt_rate(self):
        self.assertEqual(cards.season_attempt_rate([]), cards.DEFAULT_SEASON_STEAL_ATTEMPT_RATE)
        self.assertEqual(cards.season_attempt_rate([{"sb": 4, "cs": 1}]), cards.DEFAULT_SEASON_STEAL_ATTEMPT_RATE)

    def test_a_season_attempt_rate_is_attempts_per_time_reaching_first(self):
        rows = [{"sb": 11, "cs": 0, "1b": 80, "bb": 20}, {"sb": 4, "cs": 1, "1b": 0, "bb": 0, "hbp": 0}]
        self.assertAlmostEqual(cards.season_attempt_rate(rows), 16 / 100)

    def test_catcher_cs_rate_shrinks_a_small_sample_toward_the_league(self):
        league = cards.LEAGUE_CATCHER_CS_RATE
        self.assertAlmostEqual(cards.catcher_cs_rate({"C": {"sb": 10, "cs": 40}}), (40 + 10 * league) / 60)

    def test_catcher_cs_rate_without_throwing_numbers_is_none(self):
        self.assertIsNone(cards.catcher_cs_rate(None))
        self.assertIsNone(cards.catcher_cs_rate({}))
        self.assertIsNone(cards.catcher_cs_rate({"C": {"inn": 900}}))
        self.assertIsNone(cards.catcher_cs_rate({"SS": {"sb": 5, "cs": 5}}))

    def test_speed_is_fangraphs_spd_without_a_sprint_speed(self):
        self.assertEqual(cards.speed(self.stats), 6.2)

    def test_sprint_speed_is_feet_per_second_from_an_average_27(self):
        stats = processed(FG_HITTER_ROW, sprint_speed=30.98)
        self.assertEqual(cards.speed(stats), 9.0)
        self.assertEqual(cards.speed(processed(FG_HITTER_ROW, sprint_speed=27)), 5.0)
        self.assertEqual(cards.speed(processed(FG_HITTER_ROW, sprint_speed=24)), 2.0)

    def test_sprint_speed_does_not_need_fangraphs_spd(self):
        self.assertEqual(cards.speed(processed(FG_HITTER_ROW, sprint_speed=29, Spd=None)), 7.0)

    def test_baserunning_nudges_sprint_speed(self):
        # 8 runs in 600 PA, plus 600 PA of zeros: 4 runs per 600, which is one point.
        stats = processed(FG_HITTER_ROW, sprint_speed=28.5, BaseRunning=8)
        self.assertEqual(cards.speed(stats), 7.5)

    def test_baserunning_is_regressed_toward_average(self):
        # Without the 600 PA of zeros, 4 runs in 600 PA would be one full point (6.0).
        self.assertEqual(cards.speed(processed(FG_HITTER_ROW, sprint_speed=27, BaseRunning=4)), 5.5)
        # The same 4 runs spread over 1400 PA shrink further: 1.2 per 600, 0.3 points.
        self.assertEqual(
            cards.speed(processed(FG_HITTER_ROW, PA=1400, sprint_speed=27, BaseRunning=4)),
            5.3,
        )

    def test_the_major_league_baserunning_column_wins_over_wbsr(self):
        both = processed(FG_HITTER_ROW, sprint_speed=27, BaseRunning=8, wBsR=0)
        self.assertEqual(cards.speed(both), 6.0)
        only_weighted = processed(FG_HITTER_ROW, sprint_speed=27, wBsR=8)
        self.assertEqual(cards.speed(only_weighted), 6.0)

    def test_baserunning_without_sprint_speed_keeps_fangraphs_spd(self):
        self.assertEqual(cards.speed(processed(FG_HITTER_ROW, BaseRunning=12)), 6.2)

    def test_baserunning_nudge_is_capped_at_a_point_and_a_half(self):
        self.assertEqual(cards.speed(processed(FG_HITTER_ROW, sprint_speed=27, BaseRunning=40)), 6.5)
        self.assertEqual(cards.speed(processed(FG_HITTER_ROW, sprint_speed=29, BaseRunning=-40)), 5.5)

    def test_baserunning_with_no_plate_appearances_does_not_nudge(self):
        self.assertEqual(cards.speed(processed(FG_HITTER_ROW, PA=0, sprint_speed=28, BaseRunning=8)), 6.0)

    def test_speed_does_not_go_below_zero(self):
        self.assertEqual(cards.speed(processed(FG_HITTER_ROW, sprint_speed=22, BaseRunning=-40)), 0.0)

    def test_a_blank_sprint_speed_falls_back_to_fangraphs_spd(self):
        self.assertEqual(cards.speed(processed(FG_HITTER_ROW, sprint_speed=0)), 6.2)
        self.assertEqual(cards.speed(processed(FG_HITTER_ROW, sprint_speed="")), 6.2)
        stats = processed(FG_HITTER_ROW)
        stats["sprint_speed"] = "fast"
        self.assertEqual(cards.speed(stats), 6.2)

    def test_speed_constants(self):
        self.assertEqual(cards.SPRINT_AVERAGE, 27.0)
        self.assertEqual(cards.BSR_PA, 600)
        self.assertEqual(cards.BSR_RUNS_PER_POINT, 4.0)
        self.assertEqual(cards.BSR_ADJUSTMENT_CAP, 1.5)

    def test_missing_speed_is_none(self):
        stats = processed(FG_HITTER_ROW)
        del stats["spd"]
        self.assertIsNone(cards.speed(stats))
        self.assertIsNone(cards.speed(processed(FG_HITTER_ROW, Spd=None)))

    def test_no_stats_give_no_ratings(self):
        self.assertIsNone(cards.steal_success(None))
        self.assertIsNone(cards.steal_attempt_rate(None))
        self.assertIsNone(cards.speed(None))


class PlayGradeTestCase(SimpleTestCase):
    """Letter grades for a bunt and a hit-and-run, from speed and the strikeout rate."""

    def test_grade_constants_sit_with_the_steal_prior(self):
        self.assertEqual(cards.PLAY_LEAGUE_K, 0.226)
        self.assertEqual(cards.PLAY_SPEED_AVERAGE, 5.0)
        self.assertEqual(cards.CONTACT_STEP, 0.10)
        self.assertEqual(cards.BUNT_SPEED_WEIGHT, 0.60)
        self.assertEqual(cards.HIT_AND_RUN_SPEED_WEIGHT, 0.25)
        self.assertEqual(cards.PLAY_GRADE_CUTS, ((1.5, "A"), (0.5, "B"), (-0.5, "C"), (-1.5, "D")))

    def test_an_average_batter_is_a_c_at_both(self):
        self.assertEqual(cards.bunt_grade(5, 0.226), "C")
        self.assertEqual(cards.hit_and_run_grade(5, 0.226), "C")

    def test_bunt_grade_leans_on_speed_and_contact(self):
        # Speed 8 is 3 steps above 5. A .126 strikeout rate is contact .874, one step above .774.
        # Bunt: 0.60 * 3 + 0.40 * 1 = 2.2, an A. Hit-and-run: 0.25 * 3 + 0.75 * 1 = 1.5, an A.
        self.assertEqual(cards.bunt_grade(8, 0.126), "A")
        self.assertEqual(cards.hit_and_run_grade(8, 0.126), "A")

    def test_hit_and_run_leans_on_contact(self):
        # Same speed, a whiff. A .326 strikeout rate is contact .674, one step below .774.
        # Bunt: 0.60 * 3 + 0.40 * -1 = 1.4, a B. Hit-and-run: 0.25 * 3 + 0.75 * -1 = 0, a C.
        self.assertEqual(cards.bunt_grade(8, 0.326), "B")
        self.assertEqual(cards.hit_and_run_grade(8, 0.326), "C")

    def test_a_slow_whiffer_is_an_e(self):
        # Speed 2 is 3 steps below 5. A .426 strikeout rate is contact .574, two steps below .774.
        # Bunt: 0.60 * -3 + 0.40 * -2 = -2.6. Hit-and-run: 0.25 * -3 + 0.75 * -2 = -2.25.
        self.assertEqual(cards.bunt_grade(2, 0.426), "E")
        self.assertEqual(cards.hit_and_run_grade(2, 0.426), "E")

    def test_bunt_letters_follow_the_cuts_when_contact_is_average(self):
        # Score is 0.60 times the speed steps. The cuts are 1.5, 0.5, -0.5 and -1.5.
        self.assertEqual(cards.bunt_grade(7.5, 0.226), "A")
        self.assertEqual(cards.bunt_grade(7.4, 0.226), "B")
        self.assertEqual(cards.bunt_grade(5 + (0.5 / 0.60), 0.226), "B")
        self.assertEqual(cards.bunt_grade(5 + (0.4 / 0.60), 0.226), "C")
        self.assertEqual(cards.bunt_grade(5 - (0.5 / 0.60), 0.226), "C")
        self.assertEqual(cards.bunt_grade(2.5, 0.226), "D")
        self.assertEqual(cards.bunt_grade(2.0, 0.226), "E")

    def test_grades_are_none_without_speed_or_a_strikeout_rate(self):
        self.assertIsNone(cards.bunt_grade(None, 0.2))
        self.assertIsNone(cards.bunt_grade(5, None))
        self.assertIsNone(cards.hit_and_run_grade(None, None))
        self.assertIsNone(cards.hit_and_run_grade(6, None))


class PitcherRatesTestCase(SimpleTestCase):
    def setUp(self):
        self.rates = cards.pitcher_rates(processed(FG_PITCHER_ROW))

    def test_each_rate_is_count_over_batters_faced(self):
        self.assertAlmostEqual(self.rates["k"], 200 / 800)
        self.assertAlmostEqual(self.rates["bb"], 56 / 800)
        self.assertAlmostEqual(self.rates["hbp"], 8 / 800)
        self.assertAlmostEqual(self.rates["hr"], 24 / 800)

    def test_h_is_non_home_run_hits(self):
        self.assertAlmostEqual(self.rates["h"], (160 - 24) / 800)

    def test_keys_match_engine_pitcher_rates(self):
        self.assertEqual(list(self.rates.keys()), ["k", "bb", "hbp", "hr", "h"])

    def test_no_batters_faced_gives_no_rates(self):
        self.assertIsNone(cards.pitcher_rates(processed(FG_PITCHER_ROW, TBF=0)))


# Statcast expected stats for the hitter row: 528 AB, 147 H, 255 TB actual.
HITTER_EXPECTED = {"xAVG": 0.250, "xSLG": 0.430}


class TrueTalentHitterRatesTestCase(SimpleTestCase):
    def setUp(self):
        self.actual = cards.hitter_rates(processed(FG_HITTER_ROW))
        self.rates = cards.true_talent_hitter_rates(processed(FG_HITTER_ROW, **HITTER_EXPECTED))
        self.weight = cards.HITTER_TRUE_TALENT_WEIGHT

    def test_weight_constant(self):
        self.assertEqual(cards.HITTER_TRUE_TALENT_WEIGHT, 0.5)

    def test_hits_move_toward_expected_average(self):
        expected_hits = 0.250 * 528
        target = 147 + self.weight * (expected_hits - 147)
        hits = (self.rates["single"] + self.rates["double"] + self.rates["triple"] + self.rates["hr"]) * 600
        self.assertAlmostEqual(hits, target)

    def test_total_bases_move_toward_expected_slugging(self):
        expected_bases = 0.430 * 528
        target = 255 + self.weight * (expected_bases - 255)
        bases = (
            self.rates["single"] + 2 * self.rates["double"] + 3 * self.rates["triple"] + 4 * self.rates["hr"]
        ) * 600
        self.assertAlmostEqual(bases, target)

    def test_non_home_run_hits_keep_their_mix(self):
        self.assertAlmostEqual(self.rates["single"] / self.rates["double"], 90 / 30)
        self.assertAlmostEqual(self.rates["double"] / self.rates["triple"], 30 / 3)

    def test_strikeouts_walks_and_hit_by_pitches_stay_actual(self):
        for key in ("k", "bb", "hbp"):
            self.assertAlmostEqual(self.rates[key], self.actual[key])

    def test_rates_sum_to_one_with_engine_keys(self):
        self.assertEqual(list(self.rates.keys()), list(self.actual.keys()))
        self.assertAlmostEqual(sum(self.rates.values()), 1.0)

    def test_without_expected_stats_the_card_is_actual(self):
        self.assertEqual(cards.true_talent_hitter_rates(processed(FG_HITTER_ROW)), self.actual)

    def test_no_plate_appearances_gives_no_rates(self):
        self.assertIsNone(cards.true_talent_hitter_rates(processed(FG_HITTER_ROW, PA=0, **HITTER_EXPECTED)))

    def test_rates_never_go_negative(self):
        rates = cards.true_talent_hitter_rates(processed(FG_HITTER_ROW, xAVG=0.400, xSLG=0.300))
        for key, rate in rates.items():
            self.assertGreaterEqual(rate, 0.0, key)
        self.assertAlmostEqual(sum(rates.values()), 1.0)


class TrueTalentPitcherRatesTestCase(SimpleTestCase):
    def setUp(self):
        self.actual = cards.pitcher_rates(processed(FG_PITCHER_ROW))
        self.rates = cards.true_talent_pitcher_rates(processed(FG_PITCHER_ROW, FB=220))
        self.weight = cards.PITCHER_TRUE_TALENT_WEIGHT

    def expected_home_runs(self):
        return 24 + self.weight * (220 * cards.LEAGUE_HR_PER_FB - 24)

    def test_constants(self):
        self.assertEqual(cards.PITCHER_TRUE_TALENT_WEIGHT, 0.5)
        self.assertEqual(cards.LEAGUE_HR_PER_FB, 0.11)
        self.assertEqual(cards.LEAGUE_BABIP, 0.290)

    def test_home_runs_move_toward_league_rate_on_fly_balls(self):
        self.assertAlmostEqual(self.rates["hr"], self.expected_home_runs() / 800)

    def test_hits_in_play_move_toward_league_babip(self):
        babip = 136 / (800 - 200 - 56 - 8 - 24)
        blended = babip + self.weight * (cards.LEAGUE_BABIP - babip)
        balls_in_play = 800 - 200 - 56 - 8 - self.expected_home_runs()
        self.assertAlmostEqual(self.rates["h"], blended * balls_in_play / 800)

    def test_strikeouts_walks_and_hit_batters_stay_actual(self):
        for key in ("k", "bb", "hbp"):
            self.assertAlmostEqual(self.rates[key], self.actual[key])

    def test_keys_match_engine_pitcher_rates(self):
        self.assertEqual(list(self.rates.keys()), ["k", "bb", "hbp", "hr", "h"])

    def test_without_fly_balls_home_runs_stay_actual(self):
        rates = cards.true_talent_pitcher_rates(processed(FG_PITCHER_ROW))
        self.assertAlmostEqual(rates["hr"], 24 / 800)
        babip = 136 / 512
        self.assertAlmostEqual(rates["h"], (babip + self.weight * (cards.LEAGUE_BABIP - babip)) * 512 / 800)

    def test_no_batters_faced_gives_no_rates(self):
        self.assertIsNone(cards.true_talent_pitcher_rates(processed(FG_PITCHER_ROW, TBF=0, FB=220)))


# FanGraphs batted-ball counts (GB, FB, LD) from the same payload; the values are constructed.
HITTER_BATTED_BALLS = {"GB": 180, "FB": 150, "LD": 90}
PITCHER_BATTED_BALLS = {"GB": 260, "FB": 220, "LD": 120}


class BattedBallRatesTestCase(SimpleTestCase):
    def test_hitter_shares_are_counts_over_batted_balls(self):
        rates = cards.batted_ball_rates(processed(FG_HITTER_ROW, **HITTER_BATTED_BALLS))
        self.assertAlmostEqual(rates["gb"], 180 / 420)
        self.assertAlmostEqual(rates["fb"], 150 / 420)
        self.assertAlmostEqual(rates["ld"], 90 / 420)

    def test_pitcher_shares_are_counts_over_batted_balls(self):
        rates = cards.batted_ball_rates(processed(FG_PITCHER_ROW, **PITCHER_BATTED_BALLS))
        self.assertAlmostEqual(rates["gb"], 260 / 600)
        self.assertAlmostEqual(rates["fb"], 220 / 600)
        self.assertAlmostEqual(rates["ld"], 120 / 600)

    def test_shares_sum_to_one_with_engine_keys(self):
        rates = cards.batted_ball_rates(processed(FG_HITTER_ROW, **HITTER_BATTED_BALLS))
        self.assertEqual(list(rates.keys()), ["gb", "fb", "ld"])
        self.assertAlmostEqual(sum(rates.values()), 1.0)

    def test_no_batted_balls_gives_no_rates(self):
        self.assertIsNone(cards.batted_ball_rates(processed(FG_HITTER_ROW)))
        self.assertIsNone(cards.batted_ball_rates(processed(FG_HITTER_ROW, GB=0, FB=0, LD=0)))
        self.assertIsNone(cards.batted_ball_rates(None))


class FatigueProfileTestCase(SimpleTestCase):
    def test_starter_profile_from_card_season(self):
        fatigue = cards.fatigue_profile(processed(FG_PITCHER_ROW))
        self.assertEqual(
            fatigue,
            {
                "role": "starter",
                "age": 30,
                "starts": 32,
                "relief_appearances": 0,
                "start_batters": 25.0,
                "relief_batters": 12.5,
            },
        )

    def test_reliever_when_games_started_are_under_half_of_games(self):
        row = processed(FG_PITCHER_ROW, G=60, GS=0, IP=60.0, TBF=250, **{"Start-IP": None, "Relief-IP": 60.0})
        fatigue = cards.fatigue_profile(row)
        self.assertEqual(fatigue["role"], "reliever")
        self.assertAlmostEqual(fatigue["relief_batters"], 250 / 60, places=2)
        self.assertEqual(fatigue["start_batters"], cards.LEAGUE_BATTERS_PER_START)
        self.assertEqual(fatigue["relief_appearances"], 60)

    def test_a_swingman_splits_batters_by_innings_so_relief_does_not_drag_his_starts(self):
        # 560 batters over 130 innings: 110 innings in 20 starts, 20 innings in 10 relief outings.
        row = processed(
            FG_PITCHER_ROW, G=30, GS=20, IP=130.0, TBF=560, **{"Start-IP": 110.0, "Relief-IP": 20.0}
        )
        fatigue = cards.fatigue_profile(row)
        self.assertEqual(fatigue["role"], "starter")
        self.assertAlmostEqual(fatigue["start_batters"], 560 * 110 / 130 / 20, places=2)
        self.assertAlmostEqual(fatigue["relief_batters"], 560 * 20 / 130 / 10, places=2)
        self.assertGreater(fatigue["start_batters"], 560 / 30, "a per-appearance average would drag him down")

    def test_a_bulk_reliever_keeps_his_long_relief_line(self):
        # Two times through the order behind an opener: 12 relief outings of about 18 batters.
        row = processed(FG_PITCHER_ROW, G=12, GS=0, IP=51.0, TBF=216, **{"Start-IP": None, "Relief-IP": 51.0})
        fatigue = cards.fatigue_profile(row)
        self.assertAlmostEqual(fatigue["relief_batters"], 18.0, places=2)

    def test_a_thin_sample_leans_on_the_league(self):
        # An opener: four short starts and ten relief outings.
        row = processed(
            FG_PITCHER_ROW, G=14, GS=4, IP=20.0, TBF=88, **{"Start-IP": 6.0, "Relief-IP": 14.0}
        )
        fatigue = cards.fatigue_profile(row)
        own_start = 88 * 6 / 20 / 4
        self.assertAlmostEqual(
            fatigue["start_batters"], 0.6 * cards.LEAGUE_BATTERS_PER_START + 0.4 * own_start, places=2
        )
        self.assertAlmostEqual(fatigue["relief_batters"], 88 * 14 / 20 / 10, places=2)

    def test_fangraphs_innings_thirds_are_read_as_outs(self):
        # 100.2 is 100 and two thirds. All of it in starts, so every batter is a start batter.
        row = processed(FG_PITCHER_ROW, G=20, GS=20, IP=100.2, TBF=440, **{"Start-IP": 100.2})
        self.assertAlmostEqual(cards.fatigue_profile(row)["start_batters"], 22.0, places=2)

    def test_without_innings_by_role_relief_gets_the_league_rate_and_starts_get_the_rest(self):
        row = processed(FG_PITCHER_ROW, G=30, GS=20, IP=130.0, TBF=560, **{"Start-IP": None})
        fatigue = cards.fatigue_profile(row)
        relief = 10 * cards.LEAGUE_BATTERS_PER_RELIEF
        self.assertAlmostEqual(fatigue["relief_batters"], cards.LEAGUE_BATTERS_PER_RELIEF, places=2)
        self.assertAlmostEqual(fatigue["start_batters"], (560 - relief) / 20, places=2)

    def test_a_starter_with_no_relief_outings_is_a_long_man_in_relief(self):
        fatigue = cards.fatigue_profile(processed(FG_PITCHER_ROW))
        self.assertEqual(fatigue["start_batters"], 25.0)
        self.assertEqual(fatigue["relief_batters"], 12.5, "half his start: a long man, not a one-inning arm")

    def test_a_starters_few_relief_outings_lean_toward_the_long_man_line(self):
        # 20 starts of 22 batters, 2 relief outings of 5 batters: relief leans 80% on half his start.
        row = processed(
            FG_PITCHER_ROW, G=22, GS=20, IP=110.0, TBF=450, **{"Start-IP": 107.8, "Relief-IP": 2.2}
        )
        fatigue = cards.fatigue_profile(row)
        own_relief = 450 * (2 + 2 / 3) / 110 / 2
        long_man = cards.STARTER_RELIEF_SHARE * fatigue["start_batters"]
        self.assertAlmostEqual(fatigue["relief_batters"], 0.8 * long_man + 0.2 * own_relief, places=1)

    def test_no_pitching_line_is_no_profile(self):
        self.assertIsNone(cards.fatigue_profile(None))


class PositionRatingTestCase(SimpleTestCase):
    def test_constants(self):
        self.assertEqual(cards.FULL_SEASON_INNINGS, 1300)
        self.assertEqual(cards.DEFENSE_REGRESSION_INNINGS, 600)

    def test_per_inning_formula(self):
        self.assertAlmostEqual(cards.position_rating(-5, 650), -5 * 1300 / (650 + 600))

    def test_full_season_plus_ten_prints_six_point_eight(self):
        ratings = cards.defense_ratings({"SS": (1300, 10)})
        self.assertEqual(ratings["SS"], 6.8)

    def test_hundred_innings_plus_three_prints_five_point_six(self):
        ratings = cards.defense_ratings({"CF": (100, 3)})
        self.assertEqual(ratings["CF"], 5.6)
        # Unregressed, the same 100 innings would scale to a +39 full season.
        self.assertAlmostEqual(3 * cards.FULL_SEASON_INNINGS / 100, 39)

    def test_shortstop_minus_twelve_slots_along_the_spectrum(self):
        # -12 runs over 700 innings regresses to exactly -12.0.
        ratings = cards.defense_ratings({"SS": (700, -12)})
        self.assertEqual(ratings["SS"], -12.0)
        self.assertEqual(ratings["2B"], 0.0)
        self.assertEqual(ratings["3B"], 3.0)
        self.assertEqual(ratings["CF"], 1.0)
        self.assertEqual(ratings["RF"], 4.0)
        self.assertEqual(ratings["LF"], 5.0)
        self.assertEqual(ratings["1B"], 6.0)

    def test_multi_position_player_regresses_toward_the_spectrum(self):
        fielding = {"SS": (900, -3), "2B": (300 + 1 / 3, 2), "3B": (100 + 2 / 3, 0)}
        ratings = cards.defense_ratings(fielding)
        primary = -3 * 1300 / 1500
        self.assertEqual(ratings["SS"], round(primary, 1))
        spectrum_2b = primary + 12
        expected_2b = (2 * 1300 + 600 * spectrum_2b) / (300 + 1 / 3 + 600)
        self.assertEqual(ratings["2B"], round(expected_2b, 1))
        spectrum_3b = primary + 15
        expected_3b = (0 * 1300 + 600 * spectrum_3b) / (100 + 2 / 3 + 600)
        self.assertEqual(ratings["3B"], round(expected_3b, 1))
        # A position he never played is the spectrum value.
        self.assertEqual(ratings["CF"], round(primary + 13, 1))

    def test_primary_position_is_most_innings(self):
        self.assertEqual(cards.primary_position({"SS": (900, -3), "2B": (300, 2)}), "SS")
        self.assertEqual(cards.primary_position({"SS": (200, -3), "2B": (300, 2)}), "2B")


class CatcherDefenseTestCase(SimpleTestCase):
    def test_catcher_rating_uses_per_inning_formula_at_catcher(self):
        ratings = cards.defense_ratings({"C": (1000, 8)})
        self.assertEqual(ratings["C"], round(8 * 1300 / 1600, 1))

    def test_a_catcher_who_only_caught_is_rated_only_at_catcher(self):
        ratings = cards.defense_ratings({"C": (1000, 8)})
        self.assertEqual(ratings["C"], round(8 * 1300 / 1600, 1))
        self.assertIsNone(ratings["1B"])
        self.assertIsNone(ratings["LF"])
        self.assertIsNone(ratings["SS"])
        self.assertEqual(cards.eligible_positions("C", ratings), ["C"])

    def test_a_catcher_who_played_first_is_rated_there_from_those_innings(self):
        ratings = cards.defense_ratings({"C": (900, 5), "1B": (100, 2)})
        self.assertEqual(ratings["C"], round(5 * 1300 / 1500, 1))
        self.assertEqual(ratings["1B"], round(2 * 1300 / 700, 1))
        self.assertIsNone(ratings["LF"])
        self.assertEqual(cards.eligible_positions("C", ratings), ["C", "1B"])

    def test_a_catcher_who_played_third_cascades_from_third(self):
        ratings = cards.defense_ratings({"C": (900, 5), "3B": (400, -8)})
        third = -8 * 1300 / 1000
        self.assertEqual(ratings["C"], round(5 * 1300 / 1500, 1))
        self.assertEqual(ratings["3B"], round(third, 1))
        self.assertEqual(ratings["SS"], round(third - 15, 1))
        self.assertEqual(ratings["1B"], round(third + 3, 1))

    def test_player_without_catcher_innings_cannot_be_slotted_at_catcher(self):
        ratings = cards.defense_ratings({"SS": (700, -12)})
        self.assertIsNone(ratings["C"])

    def test_catcher_is_not_slotted_on_the_spectrum(self):
        ratings = cards.defense_ratings({"SS": (1300, 10), "C": (5, 0)})
        self.assertEqual(ratings["C"], 0.0)
        self.assertEqual(ratings["SS"], 6.8)

    def test_an_infielder_loses_five_runs_when_read_in_the_outfield(self):
        defense = {"SS": -12.0, "CF": 1.0, "1B": 6.0}
        self.assertEqual(cards.slotted_runs(defense, "SS", "SS"), -12.0)
        self.assertEqual(cards.slotted_runs(defense, "SS", "CF"), -4.0)
        self.assertEqual(cards.slotted_runs(defense, "SS", "1B"), 6.0)
        self.assertEqual(cards.slotted_runs(defense, "CF", "CF"), 1.0)
        self.assertIsNone(cards.slotted_runs(defense, "C", "LF"))

    def test_eligible_positions_follow_where_he_plays(self):
        self.assertEqual(cards.eligible_positions("C", {"C": 4.0}), ["C"])
        self.assertEqual(cards.eligible_positions("C", {"C": 4.0, "LF": -1.0, "1B": 2.0}), ["C", "1B", "LF"])
        self.assertEqual(cards.eligible_positions("CF", {"CF": 3.0, "SS": -8.0}), ["1B", "SS", "LF", "CF", "RF"])
        self.assertEqual(
            cards.eligible_positions("SS", {"SS": -12.0}),
            ["1B", "2B", "3B", "SS", "LF", "CF", "RF"],
        )
        self.assertEqual(cards.eligible_positions("SS", {"SS": -12.0, "C": 1.0})[0], "C")

    def test_an_outfielder_lists_infield_spots_that_have_a_rating(self):
        defense = {"CF": 3.0, "1B": 8.0, "2B": -0.9, "3B": -1.0, "SS": -1.1}
        self.assertEqual(
            cards.eligible_positions("CF", defense),
            ["1B", "2B", "3B", "SS", "LF", "CF", "RF"],
        )
        self.assertEqual(
            cards.shown_defense(defense, "CF"),
            [("1B", 8.0), ("2B", -0.9), ("3B", -1.0), ("SS", -1.1), ("CF", 3.0)],
        )
        self.assertEqual(
            cards.eligible_positions("LF", {"LF": 1.0, "3B": 4.0, "SS": 0.0, "2B": -4.0}),
            ["1B", "2B", "3B", "SS", "LF", "CF", "RF"],
        )


class FirstBaseDefenseTestCase(SimpleTestCase):
    def test_scooping_does_not_qualify_him_anywhere_but_first(self):
        # 1,300 innings and +20 runs: a great scooper, and not a third baseman.
        ratings = cards.defense_ratings({"1B": (1300, 20)})
        self.assertEqual(ratings["1B"], round(20 * 1300 / 1900, 1))
        for position in ("2B", "3B", "SS", "LF", "CF", "RF", "C"):
            self.assertIsNone(ratings[position], position)
        self.assertEqual(cards.eligible_positions("1B", ratings), ["1B"])

    def test_third_base_innings_cascade_and_scooping_stays_at_first(self):
        ratings = cards.defense_ratings({"1B": (1300, 20), "3B": (400, -8)})
        third = -8 * 1300 / 1000
        self.assertEqual(ratings["1B"], round(20 * 1300 / 1900, 1))
        self.assertEqual(ratings["3B"], round(third, 1))
        self.assertEqual(ratings["2B"], round(third - 3, 1))
        self.assertEqual(ratings["SS"], round(third - 15, 1))
        self.assertEqual(ratings["LF"], round(third + 2, 1))
        self.assertNotEqual(ratings["2B"], round(20 * 1300 / 1900, 1) - 6)
        self.assertEqual(
            cards.eligible_positions("1B", ratings),
            ["1B", "2B", "3B", "SS", "LF", "CF", "RF"],
        )

    def test_center_field_innings_do_not_make_him_an_infielder(self):
        # He played center, not third. The outfield spectrum would have called him a +2 third baseman.
        ratings = cards.defense_ratings({"1B": (1300, 10), "CF": (700, 0)})
        self.assertEqual(ratings["CF"], 0.0)
        self.assertIsNone(ratings["3B"])
        self.assertIsNone(ratings["2B"])
        self.assertIsNone(ratings["SS"])
        self.assertEqual(ratings["1B"], round(10 * 1300 / 1900, 1))
        self.assertEqual(
            cards.eligible_positions("1B", ratings),
            ["1B", "LF", "CF", "RF"],
        )


class OutfielderInfieldTestCase(SimpleTestCase):
    def test_a_center_fielder_who_never_played_the_infield_is_not_an_infielder(self):
        # Waldschmidt: a good center fielder. The spectrum would call him +5.8 at second and +8.8 at third.
        ratings = cards.defense_ratings({"CF": (1300, 10)})
        center = 10 * 1300 / 1900
        self.assertEqual(ratings["CF"], round(center, 1))
        self.assertIsNone(ratings["2B"])
        self.assertIsNone(ratings["3B"])
        self.assertIsNone(ratings["SS"])
        self.assertEqual(ratings["1B"], round(center + 5, 1))
        self.assertEqual(ratings["LF"], round(center + 4, 1))
        self.assertEqual(ratings["RF"], round(center + 3, 1))
        self.assertEqual(cards.eligible_positions("CF", ratings), ["1B", "LF", "CF", "RF"])

    def test_an_outfielder_who_played_second_is_rated_from_those_innings(self):
        # Betts: most of the season in right, and a real second-base sample.
        ratings = cards.defense_ratings({"RF": (900, 8), "2B": (400, 6)})
        second = 6 * 1300 / 1000
        self.assertEqual(ratings["2B"], round(second, 1))
        self.assertEqual(ratings["3B"], round(second + 3, 1))
        self.assertEqual(ratings["SS"], round(second - 12, 1))
        right = 8 * 1300 / 1500
        self.assertNotEqual(ratings["2B"], round(right + 12 - 16, 1))
        eligible = cards.eligible_positions("RF", ratings)
        self.assertIn("2B", eligible)
        self.assertIn("3B", eligible)
        self.assertIn("SS", eligible)

    def test_an_outfielder_who_played_short_cascades_from_short(self):
        # Tatis: most of the season in right, and a real shortstop sample.
        ratings = cards.defense_ratings({"RF": (800, 4), "SS": (500, 5)})
        short = 5 * 1300 / 1100
        self.assertEqual(ratings["SS"], round(short, 1))
        self.assertEqual(ratings["2B"], round(short + 12, 1))
        self.assertEqual(ratings["3B"], round(short + 15, 1))
        eligible = cards.eligible_positions("RF", ratings)
        self.assertIn("SS", eligible)
        self.assertIn("2B", eligible)
        self.assertIn("3B", eligible)

    def test_a_second_infield_spot_regresses_toward_the_infield_not_the_outfield(self):
        fielding = {"CF": (1000, 10), "SS": (400, -8), "2B": (100, 2)}
        ratings = cards.defense_ratings(fielding)
        short = -8 * 1300 / 1000
        spectrum_2b = short + 12
        expected_2b = (2 * 1300 + 600 * spectrum_2b) / (100 + 600)
        self.assertEqual(ratings["SS"], round(short, 1))
        self.assertEqual(ratings["2B"], round(expected_2b, 1))
        self.assertEqual(ratings["3B"], round(short + 15, 1))


class CenterFieldCornerTestCase(SimpleTestCase):
    """Innings at CF qualify both corners. A corner he has not played stays off without those innings."""

    def test_center_field_innings_qualify_both_corners_at_the_stored_rating(self):
        ratings = cards.defense_ratings({"CF": (1300, 10)})
        # 2B is a real rating and still needs its own innings. 1B does too.
        defense = {"CF": ratings["CF"], "LF": ratings["LF"], "RF": ratings["RF"], "1B": ratings["1B"], "2B": 1.0}
        self.assertEqual(cards.eligible_positions("CF", defense, played={"CF"}), ["LF", "CF", "RF"])
        self.assertEqual(
            cards.shown_defense(defense, "CF", played={"CF"}),
            [("LF", ratings["LF"]), ("CF", ratings["CF"]), ("RF", ratings["RF"])],
        )
        # The spectrum already treats the corners as easier. The move takes nothing else off.
        self.assertGreater(ratings["LF"], ratings["CF"])
        self.assertGreater(ratings["RF"], ratings["CF"])
        self.assertEqual(cards.slotted_runs(defense, "CF", "LF"), ratings["LF"])
        self.assertEqual(cards.slotted_runs(defense, "CF", "RF"), ratings["RF"])

    def test_a_corner_without_center_field_does_not_grant_the_other_corner(self):
        left = cards.defense_ratings({"LF": (900, 4)})
        right = cards.defense_ratings({"RF": (900, 4)})
        self.assertEqual(cards.eligible_positions("LF", left, played={"LF"}), ["LF"])
        self.assertEqual(cards.eligible_positions("RF", right, played={"RF"}), ["RF"])

    def test_an_infielder_without_center_field_innings_stays_off_the_outfield(self):
        ratings = cards.defense_ratings({"SS": (1300, 20), "3B": (80, 2), "2B": (40, 1)})
        self.assertGreater(ratings["CF"], 0)
        self.assertEqual(
            cards.eligible_positions("SS", ratings, played={"SS", "3B", "2B"}),
            ["2B", "3B", "SS"],
        )

    def test_center_field_innings_let_an_infielder_play_the_corners(self):
        ratings = cards.defense_ratings({"SS": (1000, 5), "CF": (200, 2)})
        self.assertEqual(
            cards.eligible_positions("SS", ratings, played={"SS", "CF"}),
            ["SS", "LF", "CF", "RF"],
        )
        # The infielder-to-outfield penalty already on center field, and no further one.
        for position in ("LF", "CF", "RF"):
            self.assertEqual(
                cards.slotted_runs(ratings, "SS", position),
                round(ratings[position] - cards.INF_TO_OF_PENALTY, 1) + 0.0,
            )


class LeftyDefenseTestCase(SimpleTestCase):
    def test_a_lefty_cannot_qualify_at_second_third_short_or_catcher(self):
        defense = {"C": 3.0, "1B": 6.0, "2B": 1.0, "3B": 4.0, "SS": 2.0, "LF": 5.0, "CF": 4.0, "RF": 4.0}
        self.assertEqual(
            cards.eligible_positions("SS", defense, throws="L"),
            ["1B", "LF", "CF", "RF"],
        )
        self.assertEqual(
            cards.shown_defense(defense, "SS", throws="L"),
            [("1B", 6.0), ("LF", 0.0), ("CF", -1.0), ("RF", -1.0)],
        )
        self.assertEqual(
            cards.eligible_positions("CF", {"CF": 3.0, "2B": 1.0, "1B": 6.0}, throws="L"),
            ["1B", "LF", "CF", "RF"],
        )

    def test_cannot_play_names_the_block(self):
        lefty = type("Player", (), {"name": "Lefty", "throws": "L"})()
        righty = type("Player", (), {"name": "Olson", "throws": "R"})()
        self.assertIn("throws left", cards.cannot_play(lefty, "SS", {"SS": 2.0}, "SS", 2026))
        self.assertIn("throws left", cards.cannot_play(lefty, "C", {"C": 3.0}, "C", 2026))
        self.assertIsNone(cards.cannot_play(lefty, "1B", {"1B": 6.0}, "1B", 2026))
        self.assertIsNone(cards.cannot_play(lefty, "LF", {"LF": 1.0}, "LF", 2026))
        self.assertIsNone(cards.cannot_play(lefty, "DH", {"1B": 6.0}, "1B", 2026))
        self.assertIn("cannot play 3B", cards.cannot_play(righty, "3B", {"1B": 13.7}, "1B", 2026))
        self.assertIn("has no catcher rating for 2025", cards.cannot_play(righty, "C", {"SS": 1.0}, "SS", 2026))


class NoFieldingRowTestCase(SimpleTestCase):
    def test_no_fielding_row_is_zero_at_first_base(self):
        ratings = cards.defense_ratings({})
        self.assertEqual(ratings["1B"], 0.0)
        self.assertEqual(ratings["LF"], -1.0)
        self.assertEqual(ratings["SS"], -18.0)
        self.assertIsNone(ratings["C"])

    def test_no_fielding_row_has_no_primary_position(self):
        self.assertIsNone(cards.primary_position({}))

    def test_pitcher_and_dh_rows_are_not_fielding_positions(self):
        fielding = cards.fielding_from_stats({"P": {"inn": 190.0, "frp": 1}, "DH": {"inn": 0, "frp": 0}})
        self.assertEqual(fielding, {})


class SimDefenseTestCase(SimpleTestCase):
    def test_sim_value_is_card_runs_over_ten(self):
        self.assertAlmostEqual(cards.sim_defense(-12.0), -1.2)
        self.assertAlmostEqual(cards.sim_defense(6.8), 0.68)

    def test_fangraphs_innings_thirds(self):
        self.assertAlmostEqual(cards.fg_innings(300.1), 300 + 1 / 3)
        self.assertAlmostEqual(cards.fg_innings(100.2), 100 + 2 / 3)
        self.assertAlmostEqual(cards.fg_innings(900.0), 900.0)
        self.assertAlmostEqual(cards.fg_innings(None), 0.0)

    def test_fielding_from_stored_rows(self):
        fielding = cards.fielding_from_stats({"2B": {"inn": 300.1, "frp": 2, "defense": 2.5}})
        self.assertEqual(list(fielding.keys()), ["2B"])
        innings, runs = fielding["2B"]
        self.assertAlmostEqual(innings, 300 + 1 / 3)
        self.assertEqual(runs, 2)

    def test_middle_infield_and_third_blend_fielding_runs_with_drs(self):
        fielding = cards.fielding_from_stats({
            "2B": {"inn": 500.0, "frp": -3, "drs": 16},
            "3B": {"inn": 400.0, "frp": 6, "drs": 0},
            "SS": {"inn": 1200.0, "frp": -2, "drs": 21},
        })
        self.assertAlmostEqual(fielding["2B"][1], 6.5)
        self.assertAlmostEqual(fielding["3B"][1], 3.0)
        self.assertAlmostEqual(fielding["SS"][1], 9.5)

    def test_infield_row_without_drs_keeps_fielding_runs(self):
        fielding = cards.fielding_from_stats({
            "SS": {"inn": 800.0, "frp": 4},
            "2B": {"inn": 300.0, "frp": -1, "drs": None},
        })
        self.assertEqual(fielding["SS"][1], 4)
        self.assertEqual(fielding["2B"][1], -1)

    def test_first_base_outfield_and_catcher_ignore_drs(self):
        fielding = cards.fielding_from_stats({
            "C": {"inn": 900.0, "frp": 16, "drs": 15},
            "1B": {"inn": 700.0, "frp": 0, "drs": -6},
            "LF": {"inn": 300.0, "frp": 2, "drs": 8},
            "CF": {"inn": 1100.0, "frp": 17, "drs": 4},
            "RF": {"inn": 600.0, "frp": -2, "drs": -1},
        })
        self.assertEqual({position: runs for position, (_innings, runs) in fielding.items()},
                         {"C": 16, "1B": 0, "LF": 2, "CF": 17, "RF": -2})


class LoadFieldingTestCase(TestCase):
    def setUp(self):
        self.fielder = models.Player.objects.create(name="Utility Infielder", position="IF", fg_id="990001")
        self.pitcher = models.Player.objects.create(name="Starting Pitcher", position="P", mlbam_id="880002")
        self.fielder_pss = models.PlayerStatSeason.objects.create(
            player=self.fielder, season=2025, classification="1-mlb", hit_stats=processed(FG_HITTER_ROW)
        )
        self.pitcher_pss = models.PlayerStatSeason.objects.create(
            player=self.pitcher, season=2025, classification="1-mlb", pitch_stats=processed(FG_PITCHER_ROW)
        )

    def run_load(self, *args):
        out = StringIO()
        call_command("live_update_fielding_from_fg_fielding", "--season", "2025", "--file", FIXTURE_FLD, *args, stdout=out)
        return out.getvalue()

    def test_stores_innings_and_fielding_runs_per_position(self):
        self.run_load()
        self.fielder_pss.refresh_from_db()
        stats = self.fielder_pss.fielding_stats
        self.assertEqual(sorted(stats.keys()), ["2B", "3B", "SS"])
        self.assertEqual(stats["2B"]["inn"], 300.1)
        self.assertEqual(stats["2B"]["frp"], 2)
        self.assertEqual(stats["2B"]["defense"], 2.5)
        self.assertEqual(stats["SS"]["frp"], -3)

    def test_keys_use_the_stats_loader_processing(self):
        self.run_load()
        self.fielder_pss.refresh_from_db()
        self.assertIn("uzr_150", self.fielder_pss.fielding_stats["SS"])
        self.assertIn("mlb_org", self.fielder_pss.fielding_stats["SS"])

    def test_matches_on_mlbam_id_when_fg_id_missing(self):
        self.run_load()
        self.pitcher_pss.refresh_from_db()
        self.assertEqual(list(self.pitcher_pss.fielding_stats.keys()), ["P"])

    def test_reload_replaces_fielding(self):
        self.fielder_pss.fielding_stats = {"LF": {"inn": 50.0, "frp": 1}}
        self.fielder_pss.save()
        self.run_load()
        self.fielder_pss.refresh_from_db()
        self.assertNotIn("LF", self.fielder_pss.fielding_stats)

    def test_does_not_create_stat_seasons(self):
        models.Player.objects.create(name="Unmatched", position="IF", fg_id="555")
        before = models.PlayerStatSeason.objects.count()
        output = self.run_load()
        self.assertEqual(models.PlayerStatSeason.objects.count(), before)
        self.assertIn("Updated fielding for 2 players", output)

    def test_dry_run_writes_nothing(self):
        output = self.run_load("--dry-run")
        self.fielder_pss.refresh_from_db()
        self.assertIsNone(self.fielder_pss.fielding_stats)
        self.assertIn("DRY RUN", output)

    def test_warns_when_a_player_repeats_a_position(self):
        with open(FIXTURE_FLD) as f:
            rows = json.load(f)
        path = os.path.join(os.path.dirname(FIXTURE_FLD), "_dup_fld.json")
        try:
            with open(path, "w") as f:
                json.dump(rows + [rows[0]], f)
            out = StringIO()
            call_command("live_update_fielding_from_fg_fielding", "--season", "2025", "--file", path, stdout=out)
        finally:
            os.remove(path)
        self.assertIn("more than one SS row", out.getvalue())

    def _load_rows(self, rows, season, *args):
        out = StringIO()
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as handle:
            json.dump(rows, handle)
            path = handle.name
        try:
            call_command(
                "live_update_fielding_from_fg_fielding",
                "--season", str(season), "--file", path, *args, stdout=out,
            )
        finally:
            os.remove(path)
        return out.getvalue()

    def test_a_minor_league_fg_id_matches_by_name_and_gets_a_catcher_rating(self):
        catcher = models.Player.objects.create(name="Shea Langeliers", position="C", fg_id="sa3010329")
        pss = models.PlayerStatSeason.objects.create(
            player=catcher, season=2026, classification="1-mlb", hit_stats=processed(FG_HITTER_ROW)
        )
        row = {
            "playerid": 25816,
            "xMLBAMID": 669127.0,
            "PlayerName": "Shea Langeliers",
            "Pos": "C",
            "Inn": 634.0,
            "FRP": -5.0,
        }
        self._load_rows([row], 2026, "--dry-run")
        catcher.refresh_from_db()
        self.assertEqual(catcher.fg_id, "sa3010329")

        self._load_rows([row], 2026)
        pss.refresh_from_db()
        catcher.refresh_from_db()
        self.assertEqual(pss.fielding_stats["C"]["inn"], 634.0)
        self.assertEqual(pss.fielding_stats["C"]["frp"], -5.0)
        self.assertEqual(catcher.fg_id, "25816")
        self.assertEqual(catcher.mlbam_id, "669127")

        call_command("generate_cards", "--season", "2026", stdout=StringIO())
        card = models.Card.objects.get(player=catcher, season=2026)
        self.assertEqual(card.primary_position, "C")
        self.assertAlmostEqual(card.defense["C"], -5.3)

    def test_a_shortstop_card_blends_frp_with_drs_and_a_center_fielder_card_does_not(self):
        shortstop = models.Player.objects.create(name="Taylor Walls", position="IF", fg_id="22458")
        center = models.Player.objects.create(name="Pete Crow-Armstrong", position="OF", fg_id="27552")
        for player in (shortstop, center):
            models.PlayerStatSeason.objects.create(
                player=player, season=2026, classification="1-mlb", hit_stats=processed(FG_HITTER_ROW)
            )
        self._load_rows([
            {"playerid": 22458, "PlayerName": "Taylor Walls", "Pos": "SS", "Inn": 1036.2, "FRP": -2.0, "DRS": 21.0},
            {"playerid": 27552, "PlayerName": "Pete Crow-Armstrong", "Pos": "CF", "Inn": 1300.0, "FRP": 20.0, "DRS": 4.0},
        ], 2026)

        call_command("generate_cards", "--season", "2026", stdout=StringIO())
        shortstop_card = models.Card.objects.get(player=shortstop, season=2026)
        center_card = models.Card.objects.get(player=center, season=2026)
        expected_shortstop = cards.defense_ratings({"SS": (cards.fg_innings(1036.2), 9.5)})["SS"]
        expected_center = cards.defense_ratings({"CF": (1300.0, 20.0)})["CF"]
        self.assertAlmostEqual(shortstop_card.defense["SS"], expected_shortstop)
        self.assertGreater(shortstop_card.defense["SS"], 0)
        self.assertAlmostEqual(center_card.defense["CF"], expected_center)

    def test_a_float_mlbam_id_matches_the_stored_id(self):
        catcher = models.Player.objects.create(name="Other Catcher", position="C", mlbam_id="669127")
        pss = models.PlayerStatSeason.objects.create(
            player=catcher, season=2026, classification="1-mlb", hit_stats=processed(FG_HITTER_ROW)
        )
        self._load_rows([{
            "playerid": 25816,
            "xMLBAMID": 669127.0,
            "PlayerName": "Shea Langeliers",
            "Pos": "C",
            "Inn": 634.0,
            "FRP": -5.0,
        }], 2026)
        pss.refresh_from_db()
        catcher.refresh_from_db()
        self.assertIn("C", pss.fielding_stats)
        self.assertEqual(catcher.fg_id, "25816")

    def test_a_shared_name_on_a_stale_id_does_not_take_the_matched_players_fielding(self):
        matched = models.Player.objects.create(name="Shea Langeliers", position="C", fg_id="25816")
        namesake = models.Player.objects.create(name="Shea Langeliers", position="C", fg_id="sa3010329")
        matched_pss = models.PlayerStatSeason.objects.create(
            player=matched, season=2026, classification="1-mlb", hit_stats=processed(FG_HITTER_ROW)
        )
        namesake_pss = models.PlayerStatSeason.objects.create(
            player=namesake, season=2026, classification="1-mlb", hit_stats=processed(FG_HITTER_ROW)
        )
        self._load_rows([{
            "playerid": 25816,
            "PlayerName": "Shea Langeliers",
            "Pos": "C",
            "Inn": 634.0,
            "FRP": -5.0,
        }], 2026)
        matched_pss.refresh_from_db()
        namesake_pss.refresh_from_db()
        namesake.refresh_from_db()
        self.assertIn("C", matched_pss.fielding_stats)
        self.assertIsNone(namesake_pss.fielding_stats)
        self.assertEqual(namesake.fg_id, "sa3010329")

    def test_two_stale_ids_with_the_same_name_are_not_guessed(self):
        players = [
            models.Player.objects.create(name="Shea Langeliers", position="C", fg_id=fg_id)
            for fg_id in ("sa3010329", "sa9999999")
        ]
        for player in players:
            models.PlayerStatSeason.objects.create(
                player=player, season=2026, classification="1-mlb", hit_stats=processed(FG_HITTER_ROW)
            )
        self._load_rows([{
            "playerid": 25816,
            "PlayerName": "Shea Langeliers",
            "Pos": "C",
            "Inn": 634.0,
            "FRP": -5.0,
        }], 2026)
        for player in players:
            player.refresh_from_db()
            pss = player.playerstatseason_set.get(season=2026)
            self.assertIsNone(pss.fielding_stats)
            self.assertNotEqual(player.fg_id, "25816")


@override_settings(CURRENT_SEASON=2026, CURRENT_SEASON_TYPE="midseason")
class GenerateCardsTestCase(TestCase):
    def setUp(self):
        self.hitter = models.Player.objects.create(name="Utility Infielder", position="IF", fg_id="990001")
        self.pitcher = models.Player.objects.create(name="Starting Pitcher", position="P", fg_id="990002")
        self.hitter_pss = models.PlayerStatSeason.objects.create(
            player=self.hitter, season=2025, classification="1-mlb", hit_stats=processed(FG_HITTER_ROW)
        )
        models.PlayerStatSeason.objects.create(
            player=self.pitcher, season=2025, classification="1-mlb", pitch_stats=processed(FG_PITCHER_ROW)
        )
        call_command("live_update_fielding_from_fg_fielding", "--season", "2025", "--file", FIXTURE_FLD, stdout=StringIO())

    def generate(self, *args):
        out = StringIO()
        call_command("generate_cards", *args, stdout=out)
        return out.getvalue()

    def test_hitter_card(self):
        self.generate("--season", "2025")
        card = models.Card.objects.get(player=self.hitter, season=2025)
        self.assertEqual(card.plate_appearances, 600)
        self.assertEqual(card.wrc_plus, 128)
        self.assertAlmostEqual(card.hitter_rates["k"], 0.2)
        self.assertAlmostEqual(sum(card.hitter_rates.values()), 1.0)
        self.assertEqual(card.primary_position, "SS")
        self.assertEqual(card.defense["SS"], -2.6)
        self.assertIsNone(card.defense["C"])
        self.assertIsNone(card.pitcher_rates)

    def test_hitter_card_pulls_toward_expected_stats(self):
        self.hitter_pss.hit_stats = processed(FG_HITTER_ROW, **HITTER_EXPECTED)
        self.hitter_pss.save()
        self.generate("--season", "2025")
        card = models.Card.objects.get(player=self.hitter, season=2025)
        self.assertEqual(card.hitter_rates, cards.true_talent_hitter_rates(processed(FG_HITTER_ROW, **HITTER_EXPECTED)))
        self.assertNotAlmostEqual(card.hitter_rates["single"], 90 / 600)

    def test_hitter_card_running(self):
        self.generate("--season", "2025")
        card = models.Card.objects.get(player=self.hitter, season=2025)
        self.assertAlmostEqual(card.steal_success, 27.2 / 35)
        self.assertAlmostEqual(card.steal_attempt_rate, 25 / 156)
        self.assertEqual(card.spd, 6.2)

    def test_hitter_speed_blends_sprint_speed_and_baserunning(self):
        self.hitter_pss.hit_stats = processed(FG_HITTER_ROW, sprint_speed=28.5, BaseRunning=8)
        self.hitter_pss.save()
        self.generate("--season", "2025")
        card = models.Card.objects.get(player=self.hitter, season=2025)
        self.assertEqual(card.spd, 7.5)

    def test_pitcher_card_has_no_running(self):
        self.generate("--season", "2025")
        card = models.Card.objects.get(player=self.pitcher, season=2025)
        self.assertIsNone(card.steal_success)
        self.assertIsNone(card.steal_attempt_rate)
        self.assertIsNone(card.spd)

    def test_runner_rating_shape(self):
        self.generate("--season", "2025")
        card = models.Card.objects.get(player=self.hitter, season=2025)
        self.assertEqual(
            card.runner_rating("away-9"),
            {"id": "away-9", "steal_success": card.steal_success, "spd": 6.2},
        )

    def test_reports_league_speed(self):
        output = self.generate("--season", "2025")
        self.assertIn("League Spd for 2025: 6.20", output)

    def test_sim_defense_rating_shape(self):
        self.generate("--season", "2025")
        card = models.Card.objects.get(player=self.hitter, season=2025)
        self.assertEqual(card.sim_defense_rating("SS"), {"rating": cards.sim_defense(-2.6), "measured_at": "SS"})
        self.assertIsNone(card.sim_defense_rating("C"))
        # The fixture gives him innings at 2B, 3B, and SS. The spectrum still stores center field.
        self.assertIsNotNone(card.defense.get("CF"))
        self.assertIsNone(card.sim_defense_rating("CF"))
        self.assertIsNotNone(card.sim_defense_rating("2B"))
        self.assertIsNotNone(card.sim_defense_rating("3B"))

    def test_pitcher_card(self):
        self.generate("--season", "2025")
        card = models.Card.objects.get(player=self.pitcher, season=2025)
        self.assertEqual(card.batters_faced, 800)
        self.assertEqual(card.pitcher_rates, cards.true_talent_pitcher_rates(processed(FG_PITCHER_ROW)))
        self.assertNotAlmostEqual(card.pitcher_rates["h"], 136 / 800)
        self.assertEqual(card.fatigue["role"], "starter")
        self.assertIsNone(card.hitter_rates)

    def test_cards_store_batted_ball_rates(self):
        self.hitter_pss.hit_stats = processed(FG_HITTER_ROW, **HITTER_BATTED_BALLS)
        self.hitter_pss.save()
        pitcher_pss = models.PlayerStatSeason.objects.get(player=self.pitcher, season=2025)
        pitcher_pss.pitch_stats = processed(FG_PITCHER_ROW, **PITCHER_BATTED_BALLS)
        pitcher_pss.save()
        self.generate("--season", "2025")

        hitter = models.Card.objects.get(player=self.hitter, season=2025)
        self.assertAlmostEqual(hitter.hitter_batted_balls["gb"], 180 / 420)
        self.assertIsNone(hitter.pitcher_batted_balls)

        pitcher = models.Card.objects.get(player=self.pitcher, season=2025)
        self.assertAlmostEqual(pitcher.pitcher_batted_balls["ld"], 120 / 600)
        self.assertIsNone(pitcher.hitter_batted_balls)

    def test_a_card_without_batted_ball_counts_leaves_them_empty(self):
        self.generate("--season", "2025")
        card = models.Card.objects.get(player=self.hitter, season=2025)
        self.assertIsNone(card.hitter_batted_balls)

    def test_default_season_is_previous_mlb_season(self):
        self.generate()
        self.assertEqual(models.Card.objects.filter(season=2025).count(), 2)

    def test_regenerating_replaces_the_card(self):
        self.generate("--season", "2025")
        self.hitter_pss.hit_stats = processed(FG_HITTER_ROW, SO=60)
        self.hitter_pss.save()
        self.generate("--season", "2025")
        cards_for_player = models.Card.objects.filter(player=self.hitter, season=2025)
        self.assertEqual(cards_for_player.count(), 1)
        self.assertAlmostEqual(cards_for_player.get().hitter_rates["k"], 0.1)

    def test_player_without_mlb_row_gets_no_card(self):
        prospect = models.Player.objects.create(name="Minor Leaguer", position="IF")
        models.PlayerStatSeason.objects.create(
            player=prospect, season=2025, classification="2-milb", hit_stats=processed(FG_HITTER_ROW)
        )
        later = models.Player.objects.create(name="Next Year Debut", position="IF")
        models.PlayerStatSeason.objects.create(
            player=later, season=2026, classification="1-mlb", hit_stats=processed(FG_HITTER_ROW)
        )
        self.generate("--season", "2025")
        self.assertFalse(models.Card.objects.filter(player=prospect).exists())
        self.assertFalse(models.Card.objects.filter(player=later).exists())

    def test_dry_run_saves_nothing(self):
        output = self.generate("--season", "2025", "--dry-run")
        self.assertEqual(models.Card.objects.count(), 0)
        self.assertIn("DRY RUN", output)
        self.assertIn("2 cards", output)

    def test_progress_count(self):
        output = self.generate("--season", "2025")
        self.assertIn("[1/2]", output)
        self.assertIn("[2/2]", output)


@override_settings(CURRENT_SEASON=2026, CURRENT_SEASON_TYPE="midseason")
class LeagueSpeedTestCase(TestCase):
    def card(self, name, season, pa, spd):
        player = models.Player.objects.create(name=name, position="IF")
        return models.Card.objects.create(player=player, season=season, plate_appearances=pa, spd=spd)

    def test_league_speed_is_weighted_by_plate_appearances(self):
        self.card("Burner", 2025, 600, 8.0)
        self.card("Catcher", 2025, 200, 2.0)
        self.assertAlmostEqual(models.Card.league_spd(2025), (600 * 8.0 + 200 * 2.0) / 800)

    def test_cards_without_speed_or_plate_appearances_do_not_count(self):
        self.card("Burner", 2025, 600, 8.0)
        self.card("Unknown", 2025, 400, None)
        self.card("Pitcher", 2025, None, None)
        self.card("Zero", 2025, 0, 3.0)
        self.assertAlmostEqual(models.Card.league_spd(2025), 8.0)

    def test_only_the_card_season_counts(self):
        self.card("Burner", 2025, 600, 8.0)
        self.card("Other Year", 2024, 600, 2.0)
        self.assertAlmostEqual(models.Card.league_spd(2025), 8.0)

    def test_a_season_without_speed_has_no_league_speed(self):
        self.assertIsNone(models.Card.league_spd(2025))


@override_settings(CURRENT_SEASON=2026, CURRENT_SEASON_TYPE="midseason")
class CardDisplayTestCase(TestCase):
    def setUp(self):
        self.client = Client()
        self.user = User.objects.create_user(username="mgr", password="secret")
        owner = models.Owner.objects.create(user=self.user, name="Manager")
        models.Team.objects.create(city="Test City", abbreviation="TST", nickname="Testers", owner_obj=owner)
        self.client.login(username="mgr", password="secret")
        self.hitter = models.Player.objects.create(name="Utility Infielder", position="IF", fg_id="990001")
        self.pitcher = models.Player.objects.create(name="Starting Pitcher", position="P", fg_id="990002")
        models.PlayerStatSeason.objects.create(
            player=self.hitter, season=2025, classification="1-mlb", hit_stats=processed(FG_HITTER_ROW)
        )
        models.PlayerStatSeason.objects.create(
            player=self.pitcher, season=2025, classification="1-mlb", pitch_stats=processed(FG_PITCHER_ROW)
        )
        call_command("live_update_fielding_from_fg_fielding", "--season", "2025", "--file", FIXTURE_FLD, stdout=StringIO())
        call_command("generate_cards", "--season", "2025", stdout=StringIO())

    def test_hitter_card_line(self):
        card = models.Card.objects.get(player=self.hitter)
        line = card.hitter_line()
        self.assertAlmostEqual(line["avg"], 0.245 / 0.89)
        self.assertAlmostEqual(line["obp"], 0.355)
        self.assertAlmostEqual(line["slg"], 0.425 / 0.89)
        self.assertAlmostEqual(line["k_pct"], 0.2)
        self.assertAlmostEqual(line["bb_pct"], 0.1)
        self.assertAlmostEqual(line["hr_pct"], 0.04)

    def test_pitcher_card_line(self):
        card = models.Card.objects.get(player=self.pitcher)
        line = card.pitcher_line()
        # Hits in play sit halfway between his .266 BABIP and the league's .290 (no fly-ball count, so HR stay actual).
        hits = (136 / 512 + cards.PITCHER_TRUE_TALENT_WEIGHT * (cards.LEAGUE_BABIP - 136 / 512)) * 512 / 800 + 0.03
        self.assertAlmostEqual(line["avg"], hits / 0.92)
        self.assertAlmostEqual(line["obp"], hits + 0.08)
        self.assertAlmostEqual(line["k_pct"], 0.25)
        self.assertAlmostEqual(line["bb_pct"], 0.07)
        self.assertAlmostEqual(line["hr_pct"], 0.03)

    def test_player_page_shows_hitter_card(self):
        response = self.client.get(f"/players/{self.hitter.id}/")
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn("2025 Card", content)
        self.assertIn("600 PA", content)
        self.assertIn(".275", content)
        self.assertIn(".355", content)
        self.assertIn(".478", content)
        self.assertIn("SS -2.6", content)
        self.assertIn("2B", content)
        self.assertIn("Steal success 77.7%", content)
        self.assertIn("Attempts 16.0% of times on first", content)
        self.assertIn("Spd 6.2", content)
        # spd 6.2 and a .200 strikeout rate: bunt 0.824 is a B, hit-and-run 0.495 is a C.
        card = models.Card.objects.get(player=self.hitter)
        self.assertEqual(card.bunt_grade(), "B")
        self.assertEqual(card.hit_and_run_grade(), "C")
        self.assertIn("Bunt grade B", content)
        self.assertIn("Hit-and-run grade C", content)

    def test_player_page_shows_a_card_generated_without_running(self):
        models.Card.objects.filter(player=self.hitter).update(steal_success=None, steal_attempt_rate=None, spd=None)
        response = self.client.get(f"/players/{self.hitter.id}/")
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn("Steal success -", content)
        self.assertIn("Attempts - of times on first", content)
        self.assertIn("Spd -", content)
        self.assertIn("Bunt grade -", content)
        self.assertIn("Hit-and-run grade -", content)

    def test_player_page_shows_pitcher_card(self):
        response = self.client.get(f"/players/{self.pitcher.id}/")
        content = response.content.decode()
        self.assertIn("2025 Card", content)
        self.assertIn("800 BF", content)
        self.assertIn("stamina 25.0 BF a start, 12.5 in relief", content)
        self.assertIn(".226", content)
        self.assertIn(".288", content)
        self.assertNotIn("Steal success", content)
        self.assertNotIn("Bunt grade", content)
        self.assertNotIn("Hit-and-run grade", content)

    def test_player_without_card_shows_no_card(self):
        other = models.Player.objects.create(name="No Card Guy", position="IF")
        response = self.client.get(f"/players/{other.id}/")
        self.assertNotIn("2025 Card", response.content.decode())


# A short card line so the player page renders the defense paragraph.
_SHOWN_HITTER_RATES = {
    "k": 0.2,
    "bb": 0.1,
    "hbp": 0.01,
    "single": 0.15,
    "double": 0.05,
    "triple": 0.005,
    "hr": 0.04,
    "bip_out": 0.445,
}


def _fielding_row(player, season, positions):
    models.PlayerStatSeason.objects.create(
        player=player,
        season=season,
        classification="1-mlb",
        fielding_stats=positions,
    )


def _card_for(player, fielding_stats):
    fielding = cards.fielding_from_stats(fielding_stats)
    return models.Card.objects.create(
        player=player,
        season=2025,
        primary_position=cards.primary_position(fielding),
        defense=cards.defense_ratings(fielding, cards.played_positions(player, 2025)),
        plate_appearances=500,
        hitter_rates=_SHOWN_HITTER_RATES,
    )


@override_settings(CURRENT_SEASON=2026, CURRENT_SEASON_TYPE="midseason")
class PlayedPositionQualificationTestCase(TestCase):
    """A player qualifies at a position only with innings there in the last three years."""

    def setUp(self):
        self.client = Client()
        user = User.objects.create_user(username="mgr", password="secret")
        owner = models.Owner.objects.create(user=user, name="Manager")
        models.Team.objects.create(city="Test City", abbreviation="TST", nickname="Testers", owner_obj=owner)
        self.client.login(username="mgr", password="secret")

        # Gold-glove innings at short, third, and second. Zero innings on the grass
        # in the card season, and center-field innings only four years back.
        self.ortiz = models.Player.objects.create(name="Joey Ortiz", position="IF", throws="R")
        self.ortiz_fielding = {
            "SS": {"inn": 1300.0, "frp": 20},
            "3B": {"inn": 80.0, "frp": 2},
            "2B": {"inn": 40.0, "frp": 1},
            "LF": {"inn": 0, "frp": 15},
            "CF": {"inn": 0.0, "frp": 15},
            "RF": {"inn": "", "frp": 15},
        }
        _fielding_row(self.ortiz, 2025, self.ortiz_fielding)
        _fielding_row(self.ortiz, 2024, {"SS": {"inn": 900.0, "frp": 12}})
        _fielding_row(self.ortiz, 2023, {"3B": {"inn": 200.0, "frp": 4}})
        _fielding_row(self.ortiz, 2022, {"CF": {"inn": 400.0, "frp": 8}})
        self.ortiz_card = _card_for(self.ortiz, self.ortiz_fielding)

        # Played right field inside the three-year window, shortstop in the card season.
        self.grass = models.Player.objects.create(name="Grass Guy", position="IF", throws="R")
        self.grass_fielding = {"SS": {"inn": 1000.0, "frp": 5}}
        _fielding_row(self.grass, 2025, self.grass_fielding)
        _fielding_row(self.grass, 2023, {"RF": {"inn": 220.0, "frp": 3}})
        self.grass_card = _card_for(self.grass, self.grass_fielding)

        # One out in left field is playing left field. It does not qualify the other corner.
        self.one_out = models.Player.objects.create(name="One Out", position="OF", throws="R")
        self.one_out_fielding = {"LF": {"inn": 0.1, "frp": 0}}
        _fielding_row(self.one_out, 2025, self.one_out_fielding)
        self.one_out_card = _card_for(self.one_out, self.one_out_fielding)

        # Center-field innings at the start of the window. Zero innings in either corner.
        self.center = models.Player.objects.create(name="Center Only", position="CF", throws="R")
        self.center_fielding = {
            "CF": {"inn": 1100.0, "frp": 10},
            "LF": {"inn": 0, "frp": 30},
            "RF": {"inn": 0.0, "frp": 30},
        }
        _fielding_row(self.center, 2023, self.center_fielding)
        self.center_card = _card_for(self.center, self.center_fielding)

        # One out in center field is playing center field, and both corners come with it.
        self.one_out_cf = models.Player.objects.create(name="One Out Center", position="CF", throws="R")
        self.one_out_cf_fielding = {"CF": {"inn": 0.1, "frp": 0}}
        _fielding_row(self.one_out_cf, 2025, self.one_out_cf_fielding)
        self.one_out_cf_card = _card_for(self.one_out_cf, self.one_out_cf_fielding)

        # A shortstop who also played center. The corners come from the center-field innings.
        self.short_center = models.Player.objects.create(name="Short Center", position="SS", throws="R")
        self.short_center_fielding = {
            "SS": {"inn": 1000.0, "frp": 5},
            "CF": {"inn": 80.0, "frp": 1},
            "LF": {"inn": 0, "frp": 20},
            "RF": {"inn": "", "frp": 20},
        }
        _fielding_row(self.short_center, 2025, self.short_center_fielding)
        self.short_center_card = _card_for(self.short_center, self.short_center_fielding)

    def test_zero_outfield_innings_do_not_qualify_a_gold_glove_infielder(self):
        # The spectrum still rates the outfield. Qualification does not use that number.
        self.assertGreater(self.ortiz_card.defense["CF"], 10)
        shown = [position for position, _runs in self.ortiz_card.defense_display()]
        self.assertEqual(shown, ["2B", "3B", "SS"])
        self.assertIsNone(self.ortiz_card.sim_defense_rating("CF"))
        self.assertIsNone(self.ortiz_card.sim_defense_rating("LF"))
        self.assertIsNone(self.ortiz_card.sim_defense_rating("RF"))
        self.assertIsNotNone(self.ortiz_card.sim_defense_rating("SS"))
        self.assertIsNotNone(self.ortiz_card.sim_defense_rating("2B"))
        self.assertIsNotNone(self.ortiz_card.sim_defense_rating("3B"))

        reason = cards.cannot_play(self.ortiz, "CF", self.ortiz_card.defense, "SS", 2026)
        self.assertIn("has not played CF in the last 3 years", reason)
        self.assertIsNone(cards.cannot_play(self.ortiz, "SS", self.ortiz_card.defense, "SS", 2026))
        self.assertIsNone(cards.cannot_play(self.ortiz, "DH", self.ortiz_card.defense, "SS", 2026))

        shown_card = decision_cards.hitter_card(self.ortiz, {"pa": 500}, self.ortiz_card)
        self.assertEqual(shown_card["positions"], ["2B", "3B", "SS", "DH"])
        self.assertNotIn("CF", shown_card["defense_label"])
        self.assertNotIn("LF", shown_card["defense_label"])
        self.assertNotIn("RF", shown_card["defense_label"])
        self.assertIn("SS", shown_card["defense_label"])

        page = self.client.get(f"/players/{self.ortiz.id}/").content.decode()
        self.assertIn("Defense runs (SS):", page)
        self.assertNotIn("CF ", page)
        self.assertNotIn("LF ", page)
        self.assertNotIn("RF ", page)
        self.assertIn("SS ", page)
        self.assertIn("2B ", page)
        self.assertIn("3B ", page)
        roster_def = self.ortiz.roster_defense_display()
        self.assertNotIn("LF", roster_def)
        self.assertNotIn("CF", roster_def)
        self.assertNotIn("RF", roster_def)
        self.assertIn("SS", roster_def)

    def test_innings_inside_the_last_three_years_qualify_him_there(self):
        shown = [position for position, _runs in self.grass_card.defense_display()]
        self.assertIn("RF", shown)
        self.assertIn("SS", shown)
        self.assertNotIn("LF", shown)
        self.assertNotIn("CF", shown)
        self.assertIsNotNone(self.grass_card.sim_defense_rating("RF"))
        self.assertIsNone(cards.cannot_play(self.grass, "RF", self.grass_card.defense, "SS", 2026))
        self.assertIn(
            "has not played LF in the last 3 years",
            cards.cannot_play(self.grass, "LF", self.grass_card.defense, "SS", 2026),
        )

        shown_card = decision_cards.hitter_card(self.grass, {"pa": 500}, self.grass_card)
        self.assertIn("RF", shown_card["positions"])
        self.assertNotIn("LF", shown_card["positions"])
        self.assertIn("DH", shown_card["positions"])

    def test_one_out_counts_as_playing_the_position(self):
        self.assertIn("LF", [position for position, _runs in self.one_out_card.defense_display()])
        self.assertNotIn("RF", [position for position, _runs in self.one_out_card.defense_display()])
        self.assertIsNone(cards.cannot_play(self.one_out, "LF", self.one_out_card.defense, "LF", 2026))
        self.assertIn(
            "has not played CF in the last 3 years",
            cards.cannot_play(self.one_out, "CF", self.one_out_card.defense, "LF", 2026),
        )
        self.assertIn(
            "has not played RF in the last 3 years",
            cards.cannot_play(self.one_out, "RF", self.one_out_card.defense, "LF", 2026),
        )

    def test_innings_from_four_years_ago_do_not_qualify_him(self):
        self.assertIsNone(self.ortiz_card.sim_defense_rating("CF"))
        self.assertIn(
            "has not played CF in the last 3 years",
            cards.cannot_play(self.ortiz, "CF", self.ortiz_card.defense, "SS", 2026),
        )

    def test_center_field_innings_in_the_window_offer_both_corners(self):
        shown = [(position, runs) for position, runs in self.center_card.defense_display()]
        self.assertEqual([position for position, _runs in shown], ["LF", "CF", "RF"])
        for position, runs in shown:
            self.assertEqual(runs, self.center_card.defense[position])
        self.assertGreater(self.center_card.defense["LF"], self.center_card.defense["CF"])
        self.assertGreater(self.center_card.defense["RF"], self.center_card.defense["CF"])
        for position in ("LF", "RF"):
            self.assertEqual(
                self.center_card.sim_defense_rating(position),
                {"rating": cards.sim_defense(self.center_card.defense[position]), "measured_at": position},
            )
            self.assertIsNone(cards.cannot_play(self.center, position, self.center_card.defense, "CF", 2026))
        self.assertIsNone(self.center_card.sim_defense_rating("1B"))
        self.assertIn(
            "has not played 1B in the last 3 years",
            cards.cannot_play(self.center, "1B", self.center_card.defense, "CF", 2026),
        )

        shown_card = decision_cards.hitter_card(self.center, {"pa": 500}, self.center_card)
        self.assertEqual(shown_card["positions"], ["LF", "CF", "RF", "DH"])
        self.assertIn("LF", shown_card["defense_label"])
        self.assertIn("RF", shown_card["defense_label"])
        self.assertNotIn("1B", shown_card["defense_label"])

        roster_def = self.center.roster_defense_display()
        self.assertIn("LF ", roster_def)
        self.assertIn("CF ", roster_def)
        self.assertIn("RF ", roster_def)
        self.assertNotIn("1B", roster_def)

        page = self.client.get(f"/players/{self.center.id}/").content.decode()
        self.assertIn("Defense runs (CF):", page)
        self.assertIn("LF ", page)
        self.assertIn("RF ", page)

    def test_one_out_at_center_field_qualifies_both_corners(self):
        shown = [position for position, _runs in self.one_out_cf_card.defense_display()]
        self.assertEqual(shown, ["LF", "CF", "RF"])
        self.assertIsNotNone(self.one_out_cf_card.sim_defense_rating("LF"))
        self.assertIsNotNone(self.one_out_cf_card.sim_defense_rating("RF"))
        buttons = decision_cards.hitter_card(self.one_out_cf, {"pa": 100}, self.one_out_cf_card)
        self.assertEqual(buttons["positions"], ["LF", "CF", "RF", "DH"])

    def test_an_infielder_who_played_center_field_can_play_the_corners(self):
        shown = [position for position, _runs in self.short_center_card.defense_display()]
        self.assertEqual(shown, ["SS", "LF", "CF", "RF"])
        for position in ("LF", "CF", "RF"):
            self.assertEqual(
                cards.slotted_runs(self.short_center_card.defense, "SS", position),
                round(self.short_center_card.defense[position] - cards.INF_TO_OF_PENALTY, 1) + 0.0,
            )
            self.assertEqual(
                self.short_center_card.sim_defense_rating(position)["measured_at"],
                position,
            )
        self.assertIsNone(self.short_center_card.sim_defense_rating("2B"))
        self.assertIsNone(self.short_center_card.sim_defense_rating("3B"))
        self.assertIsNone(self.short_center_card.sim_defense_rating("1B"))
        buttons = decision_cards.hitter_card(self.short_center, {"pa": 500}, self.short_center_card)
        self.assertEqual(buttons["positions"], ["SS", "LF", "CF", "RF", "DH"])
        self.assertNotIn("2B", buttons["defense_label"])
        roster_def = self.short_center.roster_defense_display()
        self.assertIn("LF ", roster_def)
        self.assertIn("RF ", roster_def)
        self.assertNotIn("2B", roster_def)
        self.assertNotIn("1B", roster_def)


@override_settings(CURRENT_SEASON=2027, CURRENT_SEASON_TYPE="offseason")
class WindowPlayedRatingTestCase(TestCase):
    """Innings in the three-year window qualify him, and the card stores the card-season score."""

    def setUp(self):
        self.hit_stats = processed(FG_HITTER_ROW)

        # Rafaela: center field only in the 2026 card season, second base in 2024 and 2025.
        self.rafaela = models.Player.objects.create(name="Ceddanne Rafaela", position="OF", throws="R")
        self.rafaela_fielding = {"CF": {"inn": 1174.1, "frp": 16}}
        models.PlayerStatSeason.objects.create(
            player=self.rafaela,
            season=2026,
            classification="1-mlb",
            fielding_stats=self.rafaela_fielding,
            hit_stats=self.hit_stats,
        )
        _fielding_row(self.rafaela, 2025, {"2B": {"inn": 80.0, "frp": 2}, "CF": {"inn": 900.0, "frp": 10}})
        _fielding_row(self.rafaela, 2024, {"2B": {"inn": 40.0, "frp": 1}})

        # A third baseman who played right field in 2024 and third in the card season.
        self.third = models.Player.objects.create(name="Third Grass", position="3B", throws="R")
        self.third_fielding = {"3B": {"inn": 1100.0, "frp": 8}}
        models.PlayerStatSeason.objects.create(
            player=self.third,
            season=2026,
            classification="1-mlb",
            fielding_stats=self.third_fielding,
            hit_stats=self.hit_stats,
        )
        _fielding_row(self.third, 2024, {"RF": {"inn": 220.0, "frp": 3}})

        # Center field only, and no second-base innings in 2024, 2025, or 2026.
        self.center = models.Player.objects.create(name="Pure Center Window", position="CF", throws="R")
        models.PlayerStatSeason.objects.create(
            player=self.center,
            season=2026,
            classification="1-mlb",
            fielding_stats={"CF": {"inn": 1174.1, "frp": 16}},
            hit_stats=self.hit_stats,
        )

        call_command("generate_cards", "--season", "2026", stdout=StringIO())
        self.rafaela_card = models.Card.objects.get(player=self.rafaela, season=2026)
        self.third_card = models.Card.objects.get(player=self.third, season=2026)
        self.center_card = models.Card.objects.get(player=self.center, season=2026)

    def test_an_outfielder_with_earlier_second_base_innings_qualifies_at_second(self):
        fielding = cards.fielding_from_stats(self.rafaela_fielding)
        center = 16 * 1300 / (1174.1 + 600)
        expected_2b = round(center + cards.SPECTRUM_GAINS["2B"] - cards.SPECTRUM_GAINS["CF"], 1)
        self.assertEqual(self.rafaela_card.primary_position, "CF")
        self.assertIsNone(cards.defense_ratings(fielding)["2B"])
        self.assertEqual(self.rafaela_card.defense["2B"], expected_2b)
        self.assertIsNotNone(self.rafaela_card.sim_defense_rating("2B"))
        self.assertIsNone(cards.cannot_play(self.rafaela, "2B", self.rafaela_card.defense, "CF", 2027))
        self.assertIn("2B", [position for position, _runs in self.rafaela_card.defense_display()])
        self.assertIn(
            "has not played 3B in the last 3 years",
            cards.cannot_play(self.rafaela, "3B", self.rafaela_card.defense, "CF", 2027),
        )
        self.assertIn(
            "has not played SS in the last 3 years",
            cards.cannot_play(self.rafaela, "SS", self.rafaela_card.defense, "CF", 2027),
        )

    def test_a_third_baseman_with_earlier_right_field_innings_qualifies_at_right(self):
        self.assertEqual(self.third_card.primary_position, "3B")
        self.assertIsNotNone(self.third_card.defense["RF"])
        self.assertEqual(
            self.third_card.sim_defense_rating("RF"),
            {
                "rating": cards.sim_defense(
                    round(self.third_card.defense["RF"] - cards.INF_TO_OF_PENALTY, 1) + 0.0
                ),
                "measured_at": "RF",
            },
        )
        self.assertIsNone(cards.cannot_play(self.third, "RF", self.third_card.defense, "3B", 2027))
        self.assertIn("RF", [position for position, _runs in self.third_card.defense_display()])
        self.assertIn(
            "has not played LF in the last 3 years",
            cards.cannot_play(self.third, "LF", self.third_card.defense, "3B", 2027),
        )

    def test_an_outfielder_who_did_not_play_second_in_the_window_does_not_qualify(self):
        self.assertIsNone(self.center_card.defense.get("2B"))
        self.assertIsNone(self.center_card.sim_defense_rating("2B"))
        self.assertIn(
            "has not played 2B in the last 3 years",
            cards.cannot_play(self.center, "2B", self.center_card.defense, "CF", 2027),
        )

    def test_a_window_infield_rating_of_minus_one_still_qualifies(self):
        # The window stores the card-season score. A qualified outfielder
        # uses the same rating rules as other players, including a -1.
        poor = models.Player.objects.create(name="Poor Second", position="OF", throws="R")
        fielding = {"CF": {"inn": 1300.0, "frp": -20}}
        models.PlayerStatSeason.objects.create(
            player=poor,
            season=2026,
            classification="1-mlb",
            fielding_stats=fielding,
            hit_stats=self.hit_stats,
        )
        _fielding_row(poor, 2024, {"2B": {"inn": 50.0, "frp": -4}})
        call_command("generate_cards", "--season", "2026", stdout=StringIO())
        card = models.Card.objects.get(player=poor, season=2026)
        self.assertIsNotNone(card.defense["2B"])
        self.assertLessEqual(card.defense["2B"], -1)
        self.assertIsNone(cards.cannot_play(poor, "2B", card.defense, "CF", 2027))
        self.assertIsNotNone(card.sim_defense_rating("2B"))
        shown = decision_cards.hitter_card(poor, {"pa": 500}, card)
        self.assertIn("2B", shown["positions"])
        self.assertIn("2B", shown["emergency_positions"])
        self.assertEqual(
            cards.eligible_positions("CF", {"CF": 3.0, "SS": -8.0}),
            ["1B", "SS", "LF", "CF", "RF"],
        )
        self.assertEqual(
            cards.eligible_positions("CF", {"CF": 3.0, "2B": -1.0}, played={"CF", "2B"}),
            ["2B", "LF", "CF", "RF"],
        )
        self.assertEqual(
            cards.eligible_positions("CF", {"CF": 3.0, "2B": 4.0}, played={"CF"}),
            ["LF", "CF", "RF"],
        )
