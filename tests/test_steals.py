# ABOUTME: Steal draws against the real engine: catcher arm, attempt-rate haircut, and pickoffs.
# ABOUTME: Rates come from real stat lines. The same state is stepped at many seeds; nothing is mocked.

from django.test import TestCase

from tests.game_fixtures import EngineMixin
from tests.test_engine_client import load_fixture
from ulmg import cards, engine_client, models

DRAWS = 160


class SeasonLineTest(TestCase):
    def test_no_ulmg_lines_use_the_default_above_11_percent(self):
        self.assertEqual(sim_rate(2027), cards.DEFAULT_SEASON_STEAL_ATTEMPT_RATE)
        self.assertGreater(cards.DEFAULT_SEASON_STEAL_ATTEMPT_RATE, cards.SELECTIVE_STEAL_ATTEMPT_RATE)

    def test_a_real_line_is_attempts_per_time_reaching_first(self):
        models.PlayerStatSeason.objects.create(
            season=2027,
            classification=models.PlayerStatSeason.ULMG,
            hit_stats={"sb": 40, "cs": 10, "1b": 100, "bb": 20, "hbp": 5},
        )
        self.assertAlmostEqual(sim_rate(2027), 50 / 125)


def sim_rate(season):
    from ulmg import sim_game

    return sim_game.season_steal_attempt_rate(season)


class StealDrawTest(EngineMixin, TestCase):
    def setUp(self):
        state = engine_client.start(load_fixture(), seed=2)
        self.runner = state["away"]["lineup"][8]["id"]
        state["bases"]["first"] = self.runner
        self.state = state
        self.runners = {"first": {"id": self.runner, "steal_success": 0.75, "spd": 7.5}}

    def _count(self, *, call="steal", catcher_cs=None, attempt=None):
        stolen = caught = picked = 0
        for seed in range(DRAWS):
            stepped = engine_client.step(
                self.state,
                seed=seed,
                call=call,
                runners=self.runners,
                catcher_cs=catcher_cs,
                steal_attempt_rate=attempt,
            )
            kinds = [next(iter(event)) for event in stepped["result"]["baserunning"]]
            if "PickedOff" in kinds:
                picked += 1
            elif "StolenBase" in kinds:
                stolen += 1
            elif "CaughtStealing" in kinds:
                caught += 1
        return stolen, caught, picked

    def test_no_catcher_data_matches_the_league_rate(self):
        for seed in range(40):
            plain = engine_client.step(
                self.state, seed=seed, call="steal", runners=self.runners, steal_attempt_rate=0.11
            )
            league = engine_client.step(
                self.state,
                seed=seed,
                call="steal",
                runners=self.runners,
                catcher_cs=cards.LEAGUE_CATCHER_CS_RATE,
                steal_attempt_rate=0.11,
            )
            self.assertEqual(plain["result"]["baserunning"], league["result"]["baserunning"])

    def test_a_high_cs_catcher_throws_out_more_runners(self):
        strong = models.PlayerStatSeason.objects.create(
            season=2026, classification="1-mlb", fielding_stats={"C": {"sb": 20, "cs": 80}}
        )
        weak = models.PlayerStatSeason.objects.create(
            season=2026, classification="1-mlb", fielding_stats={"C": {"sb": 95, "cs": 5}}
        )
        high = cards.catcher_cs_rate(strong.fielding_stats)
        low = cards.catcher_cs_rate(weak.fielding_stats)
        self.assertGreater(high, low)
        high_stolen, high_caught, _high_picked = self._count(catcher_cs=high, attempt=0.11)
        low_stolen, low_caught, _low_picked = self._count(catcher_cs=low, attempt=0.11)
        high_rate = high_stolen / (high_stolen + high_caught)
        low_rate = low_stolen / (low_stolen + low_caught)
        self.assertLess(high_rate, low_rate - 0.15)

    def test_an_attempt_rate_well_above_11_percent_succeeds_less_often(self):
        selective_stolen, selective_caught, _picked = self._count(attempt=0.11)
        wild_stolen, wild_caught, _wild_picked = self._count(attempt=0.40)
        selective = selective_stolen / (selective_stolen + selective_caught)
        wild = wild_stolen / (wild_stolen + wild_caught)
        self.assertLess(wild, selective - 0.08)

    def test_a_steal_try_is_picked_off_more_often_than_a_runner_who_stays(self):
        _stolen, _caught, going = self._count(call="steal", attempt=0.11)
        _stay_stolen, _stay_caught, staying = self._count(call="none", attempt=0.11)
        self.assertGreater(going, staying)
        self.assertEqual(staying, 0)
