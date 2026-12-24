# ABOUTME: Steal draws against the real engine: catcher arm, attempt-rate haircut, and pickoffs.
# ABOUTME: Rates come from real stat lines. The same state is stepped at many seeds; nothing is mocked.

import copy

from django.test import SimpleTestCase, TestCase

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


class HomeStealRateTest(TestCase):
    def test_the_home_rate_is_864_safe_out_of_3228_and_under_the_break_even(self):
        self.assertEqual(864 + 2364, 3228)
        self.assertEqual(cards.HOME_STEAL_SUCCESS_RATE, 864 / 3228)
        self.assertLess(cards.HOME_STEAL_SUCCESS_RATE, cards.STEAL_PRIOR_SUCCESS_RATE)
        self.assertLess(cards.HOME_STEAL_SUCCESS_RATE, 0.67)


class CheckedStealTest(EngineMixin, TestCase):
    def setUp(self):
        state = engine_client.start(load_fixture(), seed=2)
        lineup = state["away"]["lineup"]
        self.ids = {
            "first": lineup[6]["id"],
            "second": lineup[7]["id"],
            "third": lineup[8]["id"],
        }
        self.state = state

    def _occupy(self, rates):
        state = copy.deepcopy(self.state)
        state["bases"] = {"first": None, "second": None, "third": None}
        runners = {}
        for base, rate in rates.items():
            state["bases"][base] = self.ids[base]
            runners[base] = {"id": self.ids[base], "steal_success": rate, "spd": 7.5}
        return state, runners

    def _step(self, rates, targets, seed, **kwargs):
        state, runners = self._occupy(rates)
        return engine_client.step(
            state,
            seed=seed,
            call="steal",
            runners=runners,
            steal_targets=targets,
            **kwargs,
        )

    def test_a_steal_of_home_uses_the_historical_rate_not_the_card(self):
        stolen = caught = picked = 0
        for seed in range(DRAWS):
            result = self._step(
                {"third": 0.99},
                ["home"],
                seed,
                catcher_cs=0.05,
                steal_attempt_rate=0.40,
            )["result"]
            self.assertTrue(result["baserunning_only"])
            self.assertFalse(result.get("held_for_second_steal", False))
            self.assertEqual(result["pitches"], [])
            self.assertFalse(result["batter_completed"])
            self.assertLessEqual(result["change"]["outs_added"], 1)
            kinds = [next(iter(event)) for event in result["baserunning"]]
            if "PickedOff" in kinds:
                picked += 1
                self.assertEqual(result["change"]["runs_scored"], 0)
            elif "StolenBase" in kinds:
                stolen += 1
                self.assertEqual(result["change"]["runs_scored"], 1)
                self.assertTrue(any("Scored" in event for event in result["baserunning"]))
            elif "CaughtStealing" in kinds:
                caught += 1
                self.assertEqual(result["change"]["runs_scored"], 0)
            else:
                self.fail(result["baserunning"])
        safe = stolen / (stolen + caught)
        self.assertAlmostEqual(safe, cards.HOME_STEAL_SUCCESS_RATE, delta=0.12)
        self.assertLess(safe, 0.45)
        self.assertGreater(picked, 0)

    def test_when_the_lead_runner_is_caught_the_trail_runner_still_goes(self):
        saw_trail_safe = False
        for seed in range(40):
            result = self._step(
                {"first": 1.0, "second": 0.0},
                ["third", "second"],
                seed,
            )["result"]
            lead_kinds = []
            trail_kinds = []
            for event in result["baserunning"]:
                kind = next(iter(event))
                runner = next(iter(event.values()))["runner"]
                if runner == self.ids["second"]:
                    lead_kinds.append(kind)
                elif runner == self.ids["first"]:
                    trail_kinds.append(kind)
            self.assertTrue(lead_kinds, result["baserunning"])
            self.assertIn(lead_kinds[0], ("CaughtStealing", "PickedOff"))
            self.assertTrue(
                trail_kinds,
                "the trail runner's steal still has to resolve after the lead is out",
            )
            if trail_kinds[0] == "PickedOff":
                self.assertEqual(result["change"]["outs_added"], 2)
                continue
            self.assertEqual(trail_kinds[0], "StolenBase")
            self.assertEqual(result["change"]["outs_added"], 1)
            self.assertEqual(result["change"]["bases"]["second"], self.ids["first"])
            self.assertIsNone(result["change"]["bases"]["first"])
            self.assertIsNone(result["change"]["bases"]["third"])
            saw_trail_safe = True
        self.assertTrue(saw_trail_safe)

    def test_two_certain_runners_both_steal_when_neither_is_picked_off(self):
        clean = False
        for seed in range(40):
            result = self._step(
                {"first": 1.0, "second": 1.0},
                ["second", "third"],
                seed,
            )["result"]
            self.assertTrue(result["baserunning_only"])
            self.assertFalse(result.get("held_for_second_steal", False))
            self.assertEqual(result["pitches"], [])
            kinds = [next(iter(event)) for event in result["baserunning"]]
            if "PickedOff" in kinds or "CaughtStealing" in kinds:
                continue
            self.assertEqual(result["change"]["outs_added"], 0)
            self.assertEqual(result["change"]["bases"]["second"], self.ids["first"])
            self.assertEqual(result["change"]["bases"]["third"], self.ids["second"])
            self.assertIsNone(result["change"]["bases"]["first"])
            clean = True
            break
        self.assertTrue(clean)

    def test_a_steal_into_an_occupied_base_is_refused(self):
        with self.assertRaises(engine_client.EngineError) as caught:
            self._step({"first": 0.8, "second": 0.8}, ["second"], seed=1)
        self.assertEqual(caught.exception.status, 422)
        self.assertIn("occupied", str(caught.exception))


class ClubStealRateTest(SimpleTestCase):
    """A club's own tries at each base, regressed toward MLB's, measured against that base's MLB line."""

    def test_each_base_has_its_own_mlb_line(self):
        self.assertEqual(cards.SELECTIVE_ATTEMPT_RATE_BY_BASE[cards.SECOND], 4081 / 42851)
        self.assertEqual(cards.SELECTIVE_ATTEMPT_RATE_BY_BASE[cards.THIRD], 497 / 42851)

    def test_a_club_with_no_games_runs_at_the_mlb_line(self):
        rates = cards.club_steal_rates(None)
        self.assertEqual(rates[cards.SECOND], cards.SELECTIVE_ATTEMPT_RATE_BY_BASE[cards.SECOND])
        self.assertEqual(rates[cards.THIRD], cards.SELECTIVE_ATTEMPT_RATE_BY_BASE[cards.THIRD])

    def test_a_clubs_rate_is_regressed_toward_mlb_with_200_times_on_first(self):
        prior = cards.CLUB_STEAL_PRIOR_TIMES_ON_FIRST
        self.assertEqual(prior, 200)
        third = cards.SELECTIVE_ATTEMPT_RATE_BY_BASE[cards.THIRD]
        self.assertAlmostEqual(cards.club_steal_rate(40, 800, cards.THIRD), (40 + prior * third) / 1000)

    def test_a_club_at_the_line_keeps_the_card_rate(self):
        for base in (cards.SECOND, cards.THIRD):
            line = cards.SELECTIVE_ATTEMPT_RATE_BY_BASE[base]
            self.assertEqual(cards.base_steal_success(0.8, None, base, line), 0.8)

    def test_a_club_four_times_over_the_line_at_third_pays_only_at_third(self):
        line = cards.SELECTIVE_ATTEMPT_RATE_BY_BASE[cards.THIRD]
        self.assertAlmostEqual(cards.base_steal_success(0.8, None, cards.THIRD, line * 4), 0.8 * 0.625)
        second = cards.SELECTIVE_ATTEMPT_RATE_BY_BASE[cards.SECOND]
        self.assertEqual(cards.base_steal_success(0.8, None, cards.SECOND, second), 0.8)

    def test_the_catcher_moves_a_club_rate_like_the_league_rate(self):
        line = cards.SELECTIVE_ATTEMPT_RATE_BY_BASE[cards.SECOND]
        self.assertAlmostEqual(
            cards.base_steal_success(0.8, 0.30, cards.SECOND, line), cards.adjusted_steal_success(0.8, 0.30, None)
        )


class StealStakesTest(SimpleTestCase):
    """Break-even and run value from the engine's own run expectancy."""

    def test_run_expectancy_is_the_engine_table_and_three_outs_is_zero(self):
        self.assertEqual(cards.run_expectancy({}, 0), 0.496)
        self.assertEqual(cards.run_expectancy({"second": 1}, 1), 0.706)
        self.assertEqual(cards.run_expectancy({"first": 1, "third": 1}, 3), 0.0)

    def test_second_with_one_out(self):
        stakes = cards.steal_stakes({"first": 1}, 1, cards.SECOND)
        gain, loss = 0.706 - 0.522, 0.522 - 0.105
        self.assertAlmostEqual(stakes.break_even, loss / (gain + loss))
        self.assertAlmostEqual(stakes.run_value(0.8), 0.8 * gain - 0.2 * loss)

    def test_third_with_two_outs_almost_never_pays(self):
        self.assertGreater(cards.steal_stakes({"second": 1}, 2, cards.THIRD).break_even, 0.95)

    def test_a_steal_of_home_counts_the_run(self):
        stakes = cards.steal_stakes({"third": 1}, 0, cards.HOME)
        gain, loss = 1 + 0.496 - 1.280, 1.280 - 0.273
        self.assertAlmostEqual(stakes.break_even, loss / (gain + loss))

    def test_the_runners_behind_him_stay_put(self):
        stakes = cards.steal_stakes({"first": 1, "second": 1}, 0, cards.THIRD)
        gain, loss = 1.658 - 1.459, 1.459 - 0.522
        self.assertAlmostEqual(stakes.break_even, loss / (gain + loss))


class ClubSeasonTotalsTest(TestCase):
    """A club's season record keeps its times on first and its tries at second and third."""

    def test_a_game_adds_times_on_first_and_tries_by_base(self):
        from tests import test_box_score as tb
        from ulmg import box_score, season_record

        road, home = tb._team("ATL"), tb._team("CHI")
        soto, tatis, olson, burke, sale = (tb._player(name) for name in ("Soto", "Tatis", "Olson", "Burke", "Sale"))
        events = [
            tb._start([(soto, "RF"), (tatis, "SS")], [(olson, "1B")], sale, burke),
            tb._pa(box_score.AWAY, soto, burke, "single", after={"first": soto.id}),
            tb._pa(
                box_score.AWAY, tatis, burke, "held_steal", completed=False, held=True, runner_only=True,
                bases={"first": soto.id}, after={"second": soto.id},
                baserunning=[{"StolenBase": {"runner": str(soto.id), "to": "Second"}}],
            ),
            tb._pa(
                box_score.AWAY, tatis, burke, "caught_stealing", completed=False, runner_only=True,
                bases={"second": soto.id}, outs_added=1,
                baserunning=[{"CaughtStealing": {"runner": str(soto.id), "at": "Third"}}],
            ),
            tb._pa(box_score.AWAY, tatis, burke, "walk", outs=1, after={"first": tatis.id}),
            tb._pa(box_score.AWAY, soto, burke, "hit_by_pitch", outs=1, bases={"first": tatis.id},
                   after={"first": soto.id, "second": tatis.id}),
        ]
        box = box_score.box_score(tb._log(road, home), events, season=False)
        totals = season_record.Totals()
        totals.add(box)
        record = totals.records[road.id]
        self.assertEqual(
            (record["times_on_first"], record["second_steal_tries"], record["third_steal_tries"]), (3, 1, 1)
        )
        self.assertEqual(totals.records[home.id]["times_on_first"], 0)

    def test_a_trail_runner_is_weighed_as_if_the_runners_ahead_made_it(self):
        self.assertEqual(
            cards.steal_stakes({"first": 1, "second": 2}, 0, cards.SECOND),
            cards.steal_stakes({"first": 1, "third": 2}, 0, cards.SECOND),
        )
        self.assertEqual(
            cards.steal_stakes({"first": 1, "second": 2, "third": 3}, 0, cards.THIRD),
            cards.steal_stakes({"second": 2, "first": 1}, 0, cards.THIRD),
        )
