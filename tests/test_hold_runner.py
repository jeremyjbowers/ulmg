# ABOUTME: Tests the fielding club's hold on the runner at first: the computer's read, the sheet default and the live call.
# ABOUTME: Games run against the real engine from the shared fixtures; the HUD is read the way a manager reads it.

from django.test import SimpleTestCase, TestCase

from tests import game_fixtures as gf
from tests.test_engine_client import load_fixture
from tests.test_game_hud import SINGLE, GameHudTestCase
from ulmg import cards, computer_manager, engine_client, models, plans, sim_game

Event = models.GameEvent
DRAWS = 160


class HoldRuleTest(SimpleTestCase):
    def test_the_computer_reads_the_runners_own_attempt_rate(self):
        self.assertEqual(computer_manager.auto_hold(0.30), computer_manager.HOLD_TIGHT)
        self.assertEqual(computer_manager.auto_hold(computer_manager.HOLD_TIGHT_ATTEMPT_RATE), computer_manager.HOLD_TIGHT)
        self.assertEqual(computer_manager.auto_hold(0.08), computer_manager.HOLD)
        self.assertEqual(computer_manager.auto_hold(0.01), computer_manager.PLAY_BEHIND)
        self.assertEqual(computer_manager.auto_hold(computer_manager.PLAY_BEHIND_ATTEMPT_RATE), computer_manager.PLAY_BEHIND)
        self.assertEqual(computer_manager.auto_hold(None), computer_manager.HOLD)

    def test_a_chosen_hold_is_kept_whatever_the_runner(self):
        for setting in (computer_manager.HOLD, computer_manager.HOLD_TIGHT, computer_manager.PLAY_BEHIND):
            self.assertEqual(computer_manager.hold_for_runner(setting, 0.50), setting)
            self.assertEqual(computer_manager.hold_for_runner(setting, 0.0), setting)
        self.assertEqual(computer_manager.hold_for_runner(computer_manager.HOLD_AUTO, 0.50), computer_manager.HOLD_TIGHT)
        self.assertEqual(computer_manager.hold_for_runner("sideways", 0.50), computer_manager.HOLD_TIGHT)
        self.assertEqual(computer_manager.hold_setting("sideways"), computer_manager.HOLD_AUTO)
        self.assertEqual(computer_manager.hold_setting(None), computer_manager.HOLD_AUTO)

    def test_the_site_quotes_the_engines_hold_numbers(self):
        self.assertEqual(cards.held_steal_success(0.79, "hold"), 0.79)
        self.assertAlmostEqual(cards.held_steal_success(0.79, "tight"), 0.736, places=3)
        self.assertAlmostEqual(cards.held_steal_success(0.79, "behind"), 0.843, places=3)
        self.assertEqual(cards.held_steal_success(1.0, "tight"), 1.0)
        self.assertEqual(cards.pickoff_on_steal("hold"), cards.PICKOFF_ON_STEAL)
        self.assertEqual(cards.pickoff_on_steal("tight"), 0.06)
        self.assertEqual(cards.pickoff_on_steal("behind"), 0.02)
        self.assertEqual(cards.pickoff_on_steal(None), cards.PICKOFF_ON_STEAL)


class HoldDrawTest(gf.EngineMixin, TestCase):
    def setUp(self):
        state = engine_client.start(load_fixture(), seed=2)
        self.runner = state["away"]["lineup"][8]["id"]
        state["bases"]["first"] = self.runner
        self.state = state
        self.runners = {"first": {"id": self.runner, "steal_success": 0.79, "spd": 5.0}}

    def _stolen(self, hold):
        stolen = 0
        for seed in range(DRAWS):
            stepped = engine_client.step(
                self.state, seed=seed, call="steal", runners=self.runners, steal_attempt_rate=0.11, hold_runner=hold
            )
            stolen += any("StolenBase" in event for event in stepped["result"]["baserunning"])
        return stolen

    def test_a_tight_hold_throws_out_more_runners_and_playing_behind_fewer(self):
        hold, tight, behind = self._stolen("hold"), self._stolen("tight"), self._stolen("behind")
        self.assertLess(tight, hold)
        self.assertGreater(behind, hold)

    def test_hold_is_what_the_engine_did_before_there_was_a_hold(self):
        for seed in range(40):
            plain = engine_client.step(self.state, seed=seed, call="steal", runners=self.runners)
            held = engine_client.step(self.state, seed=seed, call="steal", runners=self.runners, hold_runner="hold")
            self.assertEqual(plain["result"], held["result"])


class LiveHoldTest(GameHudTestCase):
    """The fielding manager holds the runner on first his way, and the batting manager sees it."""

    def _single(self, hitter=None):
        hitter = hitter or self.road.hitters[0]
        gf.set_rates([hitter], SINGLE)
        self.post("open", seats="away,home")
        self.post("step", expected=self.expected())
        return hitter

    def _last_inputs(self):
        return gf.events(self.log(), Event.PLATE_APPEARANCE)[-1].payload["inputs"]

    def test_the_fielding_manager_holds_him_tight_and_the_next_plate_appearance_sends_it(self):
        runner = self._single()
        defense = self.group(self.page(), "defense")
        self.assertIn(f"First base is holding {runner.name} on.", defense)
        self.assertIn('name="hold" value="tight"', defense)
        self.assertIn('name="hold" value="behind"', defense)
        self.assertIn('aria-pressed="true">Hold<', defense)

        response = self.post("hold", expected=self.expected(), hold="tight")
        self.assertContains(response, "holds the runner tight")
        call = gf.events(self.log(), Event.CALL)[-1]
        self.assertEqual(call.side, sim_game.HOME)
        self.assertEqual(call.payload, {"call": sim_game.HOLD_CALL, "hold": "tight", "runner": str(runner.id)})
        defense = self.group(self.page(), "defense")
        self.assertIn(f"First base is holding {runner.name} tight.", defense)
        self.assertIn('aria-pressed="true">Hold tight<', defense)

        gf.set_rates([self.road.hitters[1]], gf.STRIKEOUT_RATES)
        self.post("step", expected=self.expected())
        self.assertEqual(self._last_inputs()["hold_runner"], "tight")
        play = sim_game.Play(self.log())
        self.assertEqual(sim_game.replay(play.events), play.state)

    def test_the_steal_question_quotes_the_hold(self):
        runner = self._single()
        models.Card.objects.filter(player=runner).update(steal_success=0.79)
        self.post("hold", expected=self.expected(), hold="tight")
        html = self.client.get(self.url + "?confirm=steal").content.decode()
        dialog = self.section(html, 'class="hud-confirm"', "</form>")
        quoted = cards.held_steal_success(
            cards.adjusted_steal_success(0.79, None, cards.DEFAULT_SEASON_STEAL_ATTEMPT_RATE), "tight"
        )
        self.assertIn(f"{runner.name}, on first, steals second {round(quoted * 100)}% of the time.", dialog)
        self.assertIn("First base is holding him tight, and 6% of runners who go from first are picked off.", dialog)

    def test_the_hold_needs_a_runner_on_first_with_second_open(self):
        self.post("open", seats="away,home")
        self.assertNotIn('name="hold"', self.page())
        response = self.post("hold", expected=self.expected(), hold="tight")
        self.assertContains(response, "There is no runner on first to hold.")
        self.assertFalse([e for e in gf.events(self.log(), Event.CALL) if e.payload.get("call") == sim_game.HOLD_CALL])

    def test_an_unknown_hold_is_refused(self):
        self._single()
        response = self.post("hold", expected=self.expected(), hold="sideways")
        self.assertContains(response, "Hold, hold tight or play behind.")

    def test_only_the_fielding_manager_sets_the_hold(self):
        self._single()
        self.post("leave", expected=self.expected(), side=sim_game.HOME)
        response = self.post("hold", expected=self.expected(), hold="tight")
        self.assertContains(response, "The hold on first is")
        self.assertNotIn('name="hold"', self.group(self.page(), "defense"))

    def test_the_computer_holds_a_runner_who_goes_often_tight(self):
        runner = self.road.hitters[0]
        models.Card.objects.filter(player=runner).update(steal_attempt_rate=0.30)
        self._single(runner)
        self.assertIn(f"First base is holding {runner.name} tight.", self.group(self.page(), "defense"))
        gf.set_rates([self.road.hitters[1]], gf.STRIKEOUT_RATES)
        self.post("step", expected=self.expected())
        self.assertEqual(self._last_inputs()["hold_runner"], "tight")

    def test_the_sheet_default_holds_every_runner_the_same_way(self):
        plan = plans.find_plan(self.game.series.home_team, gf.SEASON, 1)
        plan.hold_runner = computer_manager.PLAY_BEHIND
        plan.save(update_fields=["hold_runner"])
        runner = self.road.hitters[0]
        models.Card.objects.filter(player=runner).update(steal_attempt_rate=0.30)
        self._single(runner)
        self.assertIn(f"First base is playing behind {runner.name}.", self.group(self.page(), "defense"))

    def test_a_live_hold_is_for_that_runner_only(self):
        first, second, third = self.road.hitters[:3]
        self._single(first)
        self.post("hold", expected=self.expected(), hold="behind")
        gf.set_rates([second], gf.HOME_RUN_RATES)
        self.post("step", expected=self.expected())
        self.assertEqual(self._last_inputs()["hold_runner"], "behind")
        gf.set_rates([third], SINGLE)
        self.post("step", expected=self.expected())
        self.assertEqual(self._last_inputs()["hold_runner"], "hold")
        self.assertIn(f"First base is holding {third.name} on.", self.group(self.page(), "defense"))

    def test_a_hold_does_not_follow_the_runner_off_first(self):
        first, second = self.road.hitters[:2]
        self._single(first)
        self.post("hold", expected=self.expected(), hold="tight")
        gf.set_rates([second], SINGLE)
        self.post("step", expected=self.expected())
        play = sim_game.Play(self.log())
        self.assertNotEqual(play.state["bases"]["first"], str(first.id))
        if play.state["bases"].get("second"):
            self.assertNotIn('name="hold"', self.group(self.page(), "defense"))
        gf.set_rates([self.road.hitters[2]], gf.STRIKEOUT_RATES)
        self.post("step", expected=self.expected())
        self.assertEqual(self._last_inputs()["hold_runner"], "hold")
