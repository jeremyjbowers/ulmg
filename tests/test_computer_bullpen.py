# ABOUTME: Tests the computer manager in real sim games: bullpen roles, starter and reliever hooks, and steal calls, home and away.
# ABOUTME: Plays against the real engine with hitters who can only strike out, homer or single, so each situation is certain.

import random

from django.db import transaction

from tests import game_fixtures as gf
from tests.test_sim_game import SimGameTestCase
from tests.plan_fixtures import RELIEVER_STATS, SEASON, create_pitcher
from ulmg import autoplay, computer_manager, models, plans, sim_game, usage

Event = models.GameEvent
AWAY, HOME = sim_game.AWAY, sim_game.HOME

# A fatigue profile so deep that only the hook's runs, or a hand to the pen, can end an outing.
TIRELESS = dict(gf.STARTER_FATIGUE, start_batters=110.0, relief_batters=110.0)
# A reported outing length no test reaches, for tests about the hook's other lines.
NO_LIMIT_OUTS = 60
SINGLE_RATES = dict(gf.STRIKEOUT_RATES, k=0.0, single=1.0)


def appearance_for(log, decision):
    """The plate appearance the decision was made for: the next one in the log."""
    return next(e for e in gf.events(log, Event.PLATE_APPEARANCE) if e.sequence > decision.sequence)


def steal_stays(log, side):
    """
    The side's stays on first that reach a steal situation, worked out from
    the plate appearances alone: a stay is the run of the side's plate
    appearances that begin with the same runner on first.
    """
    stays = []
    runner = None
    for event in gf.events(log, Event.PLATE_APPEARANCE):
        before = event.payload["before"]
        on_first = before["bases"].get("first") if event.payload["batting"] == side else None
        if on_first != runner:
            runner = on_first
            counted = False
        if runner and not counted and computer_manager.is_steal_situation(before["bases"], before["outs"]):
            stays.append((int(runner), before["inning"]))
            counted = True
    return stays


def changes(log, side):
    return [e for e in gf.events(log, Event.PITCHING_CHANGE) if e.side == side]


def decision_before(log, event):
    return [e for e in gf.events(log, Event.DECISION) if e.sequence < event.sequence][-1]


def inning_of(log, event):
    """The inning a pitching change came in: the inning of the next plate appearance, or of the game now."""
    later = [e for e in gf.events(log, Event.PLATE_APPEARANCE) if e.sequence > event.sequence]
    if later:
        return later[0].payload["before"]["inning"]
    return gf.refresh(log).state["inning"]


class ComputerGameTestCase(SimGameTestCase):
    def setUp(self):
        super().setUp()
        everyone = self.road.hitters + self.road.bench + self.home.hitters + self.home.bench
        gf.set_rates(everyone, gf.STRIKEOUT_RATES)

    def tireless(self, *pitchers):
        for pitcher in pitchers:
            models.Card.objects.filter(player=pitcher).update(fatigue=TIRELESS)

    def until_changes(self, log, side, count, user=None):
        """Step until the side has made count pitching changes."""
        self.step_until(log, lambda p: len([e for e in p.events if e.kind == Event.PITCHING_CHANGE and e.side == side]) >= count, user=user)
        return changes(log, side)

    def hand_off(self, log, player, outs, side, user=None):
        """Pitch until he has these outs, then the computer brings in the pen at his fatigue line."""
        self.step_until(log, self.pitched_at_least(player, outs, side), user=user)
        return self.bring_in_the_pen(log, side)


class BullpenRolesTestCase(ComputerGameTestCase):
    def setUp(self):
        super().setUp()
        self.tireless(*self.home.starters, *self.home.relievers, self.home.swingman)
        # The home leadoff man homers in the 1st, 4th and 7th: 3-0 from the 7th on.
        gf.set_rates([self.home.hitters[0]], gf.HOME_RUN_RATES)

    def test_the_closer_comes_in_for_a_save_in_the_ninth(self):
        starter = self.home.starters[0]
        log = self.hand_off(self.open(), starter, 24, HOME)
        change = changes(log, HOME)[0]
        self.assertEqual(change.payload["pitcher"], self.home.relievers[0].id)
        self.assertEqual(inning_of(log, change), 9)
        decision = decision_before(log, change)
        self.assertTrue(decision.computer)
        self.assertEqual(decision.side, HOME)
        self.assertEqual(decision.payload["role"], computer_manager.CLOSER)
        self.assertEqual(decision.payload["group"], computer_manager.CLOSER)
        self.assertIn("save situation", decision.text)

    def test_a_capped_closer_is_skipped_for_a_multi_inning_reliever(self):
        closer = self.home.relievers[0]
        row = gf.counter(closer)
        gf.counter(closer, outs=row.innings_cap_outs)
        log = self.hand_off(self.open(), self.home.starters[0], 24, HOME)
        change = changes(log, HOME)[0]
        self.assertEqual(change.payload["pitcher"], self.home.swingman.id)
        decision = decision_before(log, change)
        self.assertEqual(decision.payload["role"], computer_manager.CLOSER)
        self.assertEqual(decision.payload["group"], computer_manager.MIRP)
        self.assertEqual(decision.payload["skipped"][0][0], closer.id)
        self.assertIn("no innings left", decision.text)

    def test_a_tired_closer_is_skipped(self):
        closer = self.home.relievers[0]
        next_game = models.ScheduleGame.objects.get(series=self.game.series, day=self.game.day + 1)
        models.UsageAppearance.objects.create(player=closer, game=next_game, batters_faced=9, pitches=40, outs=6)
        log = self.hand_off(self.open(), self.home.starters[0], 24, HOME)
        change = changes(log, HOME)[0]
        self.assertEqual(change.payload["pitcher"], self.home.swingman.id)
        decision = decision_before(log, change)
        self.assertEqual(decision.payload["skipped"][0][0], closer.id)
        self.assertIn("faced 9 batters", decision.text)

    def test_a_tired_closer_gives_way_to_his_backup(self):
        closer = self.home.relievers[0]
        backup = create_pitcher(self.home.team, "Home Backup Closer", stats=RELIEVER_STATS)
        self.tireless(backup)
        plan = plans.find_plan(self.home.team, SEASON, 1)
        plans.save_bullpen(
            plan, closer=closer, closer_backups=[backup], sirp=[self.home.relievers[1]], mirp=[self.home.swingman]
        )
        next_game = models.ScheduleGame.objects.get(series=self.game.series, day=self.game.day + 1)
        models.UsageAppearance.objects.create(player=closer, game=next_game, batters_faced=9, pitches=40, outs=6)
        log = self.hand_off(self.open(), self.home.starters[0], 24, HOME)
        change = changes(log, HOME)[0]
        self.assertEqual(change.payload["pitcher"], backup.id)
        decision = decision_before(log, change)
        self.assertEqual(decision.payload["role"], computer_manager.CLOSER)
        self.assertEqual(decision.payload["group"], computer_manager.CLOSER)
        self.assertEqual(decision.payload["skipped"][0][0], closer.id)
        self.assertEqual(plans.game_sheet(self.game)["home"]["closer_backups"], [backup])

    def test_a_single_inning_reliever_stays_for_the_next_inning_through_one_and_two_thirds(self):
        # His reported length would let him pitch three innings. The computer's outing ends at 1.2.
        setup = self.home.relievers[1]
        gf.counter(setup, relief_limit_outs=9)
        log = self.hand_off(self.open(), self.home.starters[0], 18, HOME)
        first = changes(log, HOME)[0]
        self.assertEqual(first.payload["pitcher"], setup.id)
        self.assertEqual(inning_of(log, first), 7)
        self.assertEqual(decision_before(log, first).payload["role"], computer_manager.SIRP)

        def still_pitching(outs_recorded, inning, inning_outs):
            def ready(play):
                if (play.state["inning"], play.state["half"], play.state["outs"]) != (inning, "top", inning_outs):
                    return False
                if play.state[HOME]["pitcher_slot"] != str(setup.id):
                    return False
                appearance = models.UsageAppearance.objects.get(game=self.game, player=setup)
                return appearance.outs == outs_recorded
            return ready

        play = self.step_until(log, still_pitching(3, 8, 0))
        self.assertIsNone(play.need(), "a clean inning does not end the outing")
        second = self.until_changes(log, HOME, 2)[1]
        self.assertEqual(inning_of(log, second), 8)
        self.assertEqual(second.payload["pitcher"], self.home.swingman.id)
        decision = decision_before(log, second)
        self.assertEqual(decision.payload["need"], "outing")
        self.assertEqual(decision.payload["role"], computer_manager.SIRP)
        self.assertEqual(decision.payload["group"], computer_manager.MIRP)
        self.assertIn(setup.name, decision.text)
        self.assertEqual(models.UsageAppearance.objects.get(game=self.game, player=setup).outs, 5)

    def test_a_single_inning_reliever_finishes_a_messy_inning_through_one_and_two_thirds(self):
        # The starter leaves after one out in the 6th. The computer's single-inning outing runs to 1.2.
        setup = self.home.relievers[1]
        gf.counter(setup, relief_limit_outs=usage.RELIEF_LIMIT_MIN_INNINGS * 3)
        log = self.hand_off(self.open(), self.home.starters[0], 16, HOME)
        first = changes(log, HOME)[0]
        self.assertEqual(first.payload["pitcher"], setup.id)
        self.assertEqual(inning_of(log, first), 6)

        def still_pitching(outs_recorded, inning_outs):
            def ready(play):
                if (play.state["inning"], play.state["half"], play.state["outs"]) != (7, "top", inning_outs):
                    return False
                if play.state[HOME]["pitcher_slot"] != str(setup.id):
                    return False
                appearance = models.UsageAppearance.objects.get(game=self.game, player=setup)
                return appearance.outs == outs_recorded
            return ready

        play = self.step_until(log, still_pitching(3, 1))
        self.assertIsNone(play.need(), "three outs recorded and the inning still open, so he faces the next batter")
        play = self.step_until(log, still_pitching(4, 2))
        self.assertIsNone(play.need(), "four outs recorded and the inning still open, so he faces the next batter")
        second = self.until_changes(log, HOME, 2)[1]
        self.assertEqual(inning_of(log, second), 8)
        self.assertNotEqual(second.payload["pitcher"], setup.id)
        appearance = models.UsageAppearance.objects.get(game=self.game, player=setup)
        self.assertEqual(appearance.outs, 5)
        self.assertEqual(appearance.allowance_outs, 0)

    def test_a_multi_inning_reliever_is_not_lifted_after_one_inning(self):
        mirp = self.home.swingman
        gf.counter(mirp, relief_limit_outs=12)
        log = self.hand_off(self.open(), self.home.starters[0], 6, HOME)
        first = changes(log, HOME)[0]
        self.assertEqual(first.payload["pitcher"], mirp.id)
        self.assertEqual(inning_of(log, first), 3)
        play = self.step_until(
            log, lambda p: p.state["inning"] == 6 and p.state["half"] == "top" and p.state["outs"] == 0
        )
        self.assertEqual(play.bullpen_role(), computer_manager.SIRP)
        self.assertEqual(play.state[HOME]["pitcher_slot"], str(mirp.id))
        self.assertEqual(models.UsageAppearance.objects.get(game=self.game, player=mirp).outs, 9)

    def test_a_single_inning_reliever_comes_in_late_in_a_tie(self):
        gf.set_rates([self.home.hitters[0]], gf.STRIKEOUT_RATES)
        log = self.hand_off(self.open(), self.home.starters[0], 21, HOME)
        change = changes(log, HOME)[0]
        self.assertEqual(change.payload["pitcher"], self.home.relievers[1].id)
        self.assertEqual(inning_of(log, change), 8)
        self.assertEqual(self.play(log).state["score"], {"away": 0, "home": 0})

    def test_a_multi_inning_reliever_after_an_early_knockout(self):
        log = self.hand_off(self.open(), self.home.starters[0], 6, HOME)
        change = changes(log, HOME)[0]
        self.assertEqual(change.payload["pitcher"], self.home.swingman.id)
        self.assertEqual(inning_of(log, change), 3)
        self.assertEqual(decision_before(log, change).payload["role"], computer_manager.MIRP)

    def test_a_multi_inning_reliever_who_enters_in_the_third_is_still_pitching_at_the_sixth(self):
        # One out already in the 3rd, so a 3-inning cap still has an out left at the start of the 6th.
        gf.set_rates([self.home.hitters[0]], gf.STRIKEOUT_RATES)
        mirp = self.home.swingman
        gf.counter(mirp, relief_limit_outs=9)
        log = self.hand_off(self.open(), self.home.starters[0], 7, HOME)
        entered = changes(log, HOME)[0]
        self.assertEqual(entered.payload["pitcher"], mirp.id)
        self.assertEqual(inning_of(log, entered), 3)
        self.assertEqual(decision_before(log, entered).payload["role"], computer_manager.MIRP)
        self.assertEqual(self.play(log).state["outs"], 1)

        play = self.step_until(log, lambda p: p.state["inning"] == 6 and p.state["half"] == "top" and p.state["outs"] == 0)
        self.assertEqual(play.state["score"], {"away": 0, "home": 0})
        self.assertEqual(play.bullpen_role(), computer_manager.SIRP)
        self.assertEqual(play.state[HOME]["pitcher_slot"], str(mirp.id))
        appearance = models.UsageAppearance.objects.get(game=self.game, player=mirp)
        self.assertFalse(appearance.started)
        self.assertEqual(appearance.outs, 8)
        counter = usage.counter_for(mirp, gf.SEASON)
        self.assertTrue(counter.confined_to_relief)
        self.assertEqual(counter.starts, 0)

        play = self.step_until(
            log,
            lambda p: (
                sim_game.fielding_side(p.state) == HOME
                and p.state[HOME]["pitcher_slot"] == str(mirp.id)
                and models.UsageAppearance.objects.get(game=self.game, player=mirp).outs >= 9
            ),
        )
        self.assertIsNone(play.need())
        appearance.refresh_from_db()
        self.assertGreaterEqual(appearance.outs, 9)
        self.assertFalse(appearance.started)
        counter.refresh_from_db()
        self.assertTrue(counter.confined_to_relief)
        self.assertEqual(counter.starts, 0)

        counter.outs = counter.innings_cap_outs
        counter.save(update_fields=["outs"])
        later = models.ScheduleGame.objects.get(series=self.game.series, day=self.game.day + 1)
        check = usage.check_pitcher(mirp, later, starting=True)
        self.assertFalse(check.legal)
        self.assertIn("confinement", check.reason)

    def test_a_one_inning_outing_length_does_not_remove_a_multi_inning_reliever(self):
        gf.set_rates([self.home.hitters[0]], gf.STRIKEOUT_RATES)
        mirp = self.home.swingman
        gf.counter(mirp, relief_limit_outs=3)
        log = self.hand_off(self.open(), self.home.starters[0], 6, HOME)
        entered = changes(log, HOME)[0]
        self.assertEqual(entered.payload["pitcher"], mirp.id)
        self.assertEqual(inning_of(log, entered), 3)
        play = self.step_until(
            log,
            lambda p: (
                sim_game.fielding_side(p.state) == HOME
                and p.state[HOME]["pitcher_slot"] == str(mirp.id)
                and models.UsageAppearance.objects.get(game=self.game, player=mirp).outs >= 3
            ),
        )
        self.assertIsNone(play.need())
        appearance = models.UsageAppearance.objects.get(game=self.game, player=mirp)
        self.assertGreaterEqual(appearance.outs, 3)
        self.assertFalse(appearance.started)

    def test_a_multi_inning_reliever_yields_when_the_closer_is_called(self):
        gf.set_rates([self.home.hitters[0]], gf.STRIKEOUT_RATES)
        self.home.file(half=1, bullpen_logic=models.HalfPlan.PROTECT_PEN)
        mirp = self.home.swingman
        gf.counter(mirp, relief_limit_outs=9)
        log = self.hand_off(self.open(), self.home.starters[0], 18, HOME)
        entered = changes(log, HOME)[0]
        self.assertEqual(entered.payload["pitcher"], mirp.id)
        self.assertEqual(inning_of(log, entered), 7)
        self.assertEqual(self.play(log).state["score"], {"away": 0, "home": 0})

        self.step_until(log, lambda p: p.state["inning"] == 8 and p.state["half"] == "bottom" and p.state["outs"] == 0)
        gf.set_rates(self.home.hitters[3:5], gf.HOME_RUN_RATES)
        left = self.until_changes(log, HOME, 2)[1]
        self.assertEqual(inning_of(log, left), 9)
        self.assertEqual(left.payload["pitcher"], self.home.relievers[0].id)
        decision = decision_before(log, left)
        self.assertEqual(decision.payload["need"], "role")
        self.assertEqual(decision.payload["role"], computer_manager.CLOSER)
        appearance = models.UsageAppearance.objects.get(game=self.game, player=mirp)
        self.assertEqual(appearance.outs, 6)
        self.assertFalse(appearance.started)
        self.assertTrue(usage.counter_for(mirp, gf.SEASON).confined_to_relief)

    def test_a_single_inning_reliever_is_not_kept_past_his_own_window(self):
        gf.set_rates([self.home.hitters[0]], gf.STRIKEOUT_RATES)
        self.home.file(half=1, bullpen_logic=models.HalfPlan.SAVE_PEN)
        setup = self.home.relievers[1]
        gf.counter(setup, relief_limit_outs=9)
        log = self.hand_off(self.open(), self.home.starters[0], 21, HOME)
        first = changes(log, HOME)[0]
        second = self.until_changes(log, HOME, 2)[1]
        self.assertEqual(first.payload["pitcher"], setup.id)
        self.assertEqual(inning_of(log, first), 8)
        self.assertEqual(decision_before(log, first).payload["role"], computer_manager.SIRP)
        self.assertEqual(second.payload["pitcher"], self.home.swingman.id)
        self.assertEqual(inning_of(log, second), 9)
        decision = decision_before(log, second)
        self.assertEqual(decision.payload["need"], "role")
        self.assertEqual(decision.payload["role"], computer_manager.MIRP)
        appearance = models.UsageAppearance.objects.get(game=self.game, player=setup)
        self.assertEqual(appearance.outs, 3)
        self.assertFalse(appearance.started)

    def test_a_multi_inning_reliever_with_a_big_lead_in_the_seventh(self):
        gf.set_rates(self.home.hitters[:2], gf.HOME_RUN_RATES)
        log = self.hand_off(self.open(), self.home.starters[0], 18, HOME)
        change = changes(log, HOME)[0]
        self.assertEqual(inning_of(log, change), 7)
        self.assertGreater(self.play(log).state["score"]["home"], 3)
        self.assertEqual(change.payload["pitcher"], self.home.swingman.id)
        decision = decision_before(log, change)
        self.assertEqual(decision.payload["role"], computer_manager.MIRP)
        self.assertEqual(decision.payload["group"], computer_manager.MIRP)

    def test_advanced_rules_use_the_multi_inning_reliever_in_the_fireman_hold(self):
        rules = dict(computer_manager.rules_for("fireman"), hold_role=computer_manager.MIRP)
        self.home.file(half=1, bullpen_logic=models.HalfPlan.ADVANCED_PEN, bullpen_rules=rules)
        log = self.hand_off(self.open(), self.home.starters[0], 18, HOME)
        change = changes(log, HOME)[0]
        self.assertEqual(inning_of(log, change), 7)
        self.assertEqual(change.payload["pitcher"], self.home.swingman.id)
        decision = decision_before(log, change)
        self.assertEqual(decision.payload["role"], computer_manager.MIRP)
        self.assertEqual(decision.payload["group"], computer_manager.MIRP)

    def test_advanced_rules_leave_single_inning_relief_for_a_low_leverage_inning(self):
        rules = dict(computer_manager.rules_for("fireman"), hold_role=computer_manager.MIRP)
        self.home.file(half=1, bullpen_logic=models.HalfPlan.ADVANCED_PEN, bullpen_rules=rules)
        log = self.hand_off(self.open(), self.home.starters[0], 9, HOME)
        change = changes(log, HOME)[0]
        self.assertEqual(inning_of(log, change), 4)
        self.assertEqual(change.payload["pitcher"], self.home.relievers[1].id)
        self.assertEqual(decision_before(log, change).payload["role"], computer_manager.SIRP)

    def test_a_quick_pen_brings_the_closer_in_for_an_eighth_inning_save(self):
        # A game opened under the earlier name still uses that window.
        plan = self.home.file(half=1)
        plan.bullpen_logic = models.HalfPlan.QUICK_PEN
        plan.save(update_fields=["bullpen_logic"])
        log = self.hand_off(self.open(), self.home.starters[0], 21, HOME)
        change = changes(log, HOME)[0]
        self.assertEqual(change.payload["pitcher"], self.home.relievers[0].id)
        self.assertEqual(inning_of(log, change), 8)
        self.assertEqual(decision_before(log, change).payload["role"], computer_manager.CLOSER)

    def test_with_the_multi_inning_reliever_spent_a_single_inning_arm_is_next_and_stays(self):
        row = gf.counter(self.home.swingman)
        gf.counter(self.home.swingman, outs=usage.season_innings_cap(row))
        setup = self.home.relievers[1]
        gf.counter(setup, relief_limit_outs=3)
        log = self.hand_off(self.open(), self.home.starters[0], 6, HOME)
        first = changes(log, HOME)[0]
        self.assertEqual(first.payload["pitcher"], setup.id)
        self.assertEqual(decision_before(log, first).payload["group"], computer_manager.SIRP)
        play = self.step_until(
            log,
            lambda p: (
                sim_game.fielding_side(p.state) == HOME
                and p.state[HOME]["pitcher_slot"] == str(setup.id)
                and models.UsageAppearance.objects.get(game=self.game, player=setup).outs >= 3
            ),
        )
        self.assertIsNone(play.need())
        self.assertEqual(play.state[HOME]["pitcher_slot"], str(setup.id))

    def test_the_visitors_computer_uses_the_visitors_roles(self):
        self.tireless(*self.road.starters, *self.road.relievers, self.road.swingman)
        gf.set_rates([self.home.hitters[0]], gf.STRIKEOUT_RATES)
        log = self.hand_off(self.open(self.tester, seats=(HOME,)), self.road.starters[0], 18, AWAY, user=self.tester)
        change = changes(log, AWAY)[0]
        self.assertEqual(change.payload["pitcher"], self.road.relievers[1].id)
        self.assertTrue(change.computer)
        self.assertEqual(inning_of(log, change), 7)
        self.assertEqual(decision_before(log, change).side, AWAY)


class StarterHookTestCase(ComputerGameTestCase):
    def setUp(self):
        super().setUp()
        self.tireless(*self.home.relievers, self.home.swingman)

    def file_hook(self, hook):
        starter = self.home.starters[0]
        self.home.file(half=1, starter_hooks={str(starter.id): hook})
        gf.counter(starter, start_limit_outs=NO_LIMIT_OUTS)

    def test_each_hook_pulls_the_starter_at_its_runs_allowed(self):
        for hook, runs in computer_manager.HOOK_RUNS.items():
            with self.subTest(hook=hook):
                self.reset_game()
                self.file_hook(hook)
                self.tireless(self.home.starters[0])
                # One more home run hitter than the hook allows: he is pulled before the last.
                gf.set_rates(self.road.hitters, gf.STRIKEOUT_RATES)
                gf.set_rates(self.road.hitters[: runs + 1], gf.HOME_RUN_RATES)
                log = self.open()
                change = self.until_changes(log, HOME, 1)[0]
                self.assertEqual(self.play(log).state["score"]["away"], runs)
                self.assertEqual(inning_of(log, change), 1)
                decision = decision_before(log, change)
                self.assertEqual(decision.payload["need"], "hook")
                self.assertEqual(decision.payload["hook"], hook)
                self.assertIn(f"allowed {runs} runs", decision.text)

    def test_quick_and_normal_hooks_pull_at_their_share_of_the_fatigue_ceiling(self):
        for hook in ("quick", "normal"):
            with self.subTest(hook=hook):
                self.reset_game()
                self.file_hook(hook)
                share = computer_manager.HOOK_CEILING_SHARE[hook]
                starter = str(self.home.starters[0].id)
                log = self.open()
                shares = []

                def pulled(play):
                    if any(e.kind == Event.PITCHING_CHANGE and e.side == HOME for e in play.events):
                        return True
                    fatigue = play.state[HOME]["fatigue"][starter]
                    shares.append(fatigue["effort"] / fatigue["ceiling"])
                    return False

                play = self.step_until(log, pulled)
                fatigue = play.state[HOME]["fatigue"][starter]
                self.assertGreaterEqual(fatigue["effort"] / fatigue["ceiling"], share)
                self.assertLess(fatigue["effort"], fatigue["ceiling"], "pulled before the engine's line")
                self.assertTrue(all(s < share for s in shares), "not pulled any sooner")
                decision = decision_before(log, changes(log, HOME)[0])
                self.assertEqual(decision.payload["need"], "hook")
                self.assertIn("fatigue ceiling", decision.text)

    def test_a_slow_hook_leaves_the_starter_in_to_the_engines_fatigue_line(self):
        self.file_hook("slow")
        log = self.open()
        change = self.until_changes(log, HOME, 1)[0]
        fatigue = self.play(log).state[HOME]["fatigue"][str(self.home.starters[0].id)]
        self.assertGreaterEqual(fatigue["effort"], fatigue["ceiling"])
        decision = decision_before(log, change)
        # The slow hook pulls at the whole ceiling, so he stays on the mound until that line.
        self.assertEqual(decision.payload["need"], "hook")
        self.assertEqual(decision.payload["hook"], "slow")
        self.assertIn("fatigue ceiling", decision.text)

    def test_outing_innings_do_not_pull_the_starter_ahead_of_his_hook(self):
        self.file_hook("slow")
        self.tireless(self.home.starters[0])
        gf.counter(self.home.starters[0], start_limit_outs=12)
        starter = self.home.starters[0]
        log = self.open()
        play = self.step_until(log, self.pitched_at_least(starter, 12, HOME))
        self.assertEqual(play.state[HOME]["pitcher_slot"], str(starter.id))
        self.assertFalse(changes(log, HOME))
        self.assertIsNone(play.need())

    def test_a_hook_with_no_available_arm_leaves_the_starter_in_and_says_so_once(self):
        self.file_hook("quick")
        self.tireless(self.home.starters[0])
        gf.set_rates(self.road.hitters[:6], gf.HOME_RUN_RATES)
        for pitcher in [*self.home.relievers, self.home.swingman, *self.home.starters[1:]]:
            gf.spend_season(pitcher)
        log = self.open()
        self.step_until(log, lambda p: p.state["outs"] == 1)
        self.assertFalse(changes(log, HOME))
        self.assertEqual(self.play(log).state[HOME]["pitcher_slot"], str(self.home.starters[0].id))
        stays = [e for e in gf.events(log, Event.DECISION) if e.payload.get("need") == "hook"]
        self.assertEqual(len(stays), 1)
        self.assertIsNone(stays[0].payload["chose"])
        self.assertIn("stays in", stays[0].text)
        self.assertIsNone(self.play(log).fold.pause)

    def test_a_human_seat_is_never_hooked(self):
        self.file_hook("quick")
        self.tireless(self.home.starters[0])
        gf.set_rates(self.road.hitters[:6], gf.HOME_RUN_RATES)
        log = self.open(self.tester, seats=(AWAY, HOME))
        self.step_until(log, lambda p: p.state["outs"] == 1, user=self.tester)
        self.assertFalse(changes(log, HOME))
        self.assertFalse(gf.events(log, Event.DECISION))

    def test_an_advanced_hook_pulls_at_its_runs_while_the_game_is_close(self):
        self.file_hook({"within": 5, "runs": 2, "fatigue": 100})
        self.tireless(self.home.starters[0])
        gf.set_rates(self.road.hitters, gf.STRIKEOUT_RATES)
        gf.set_rates(self.road.hitters[:3], gf.HOME_RUN_RATES)
        log = self.open()
        change = self.until_changes(log, HOME, 1)[0]
        self.assertEqual(self.play(log).state["score"]["away"], 2)
        decision = decision_before(log, change)
        self.assertEqual(decision.payload["need"], "hook")
        self.assertEqual(decision.payload["hook"], "advanced")
        self.assertEqual(decision.payload["pitcher"], self.home.starters[0].id)
        self.assertIn("within 5", decision.text)

    def test_an_advanced_hook_wears_runs_once_the_game_is_no_longer_tied(self):
        self.file_hook({"within": 0, "runs": 1, "fatigue": 100})
        self.tireless(self.home.starters[0])
        gf.set_rates(self.road.hitters[:4], gf.HOME_RUN_RATES)
        log = self.open()
        self.step_until(log, lambda play: play.state["score"]["away"] >= 4)
        self.assertEqual(self.play(log).state[HOME]["pitcher_slot"], str(self.home.starters[0].id))
        self.assertFalse([event for event in gf.events(log, Event.DECISION) if event.payload.get("need") == "hook"])

    def test_an_advanced_hook_pulls_at_its_fatigue_percent_in_a_close_game(self):
        self.file_hook({"within": 1, "runs": 9, "fatigue": 80})
        starter = str(self.home.starters[0].id)
        log = self.open()
        play = self.step_until(
            log, lambda p: any(e.kind == Event.PITCHING_CHANGE and e.side == HOME for e in p.events)
        )
        fatigue = play.state[HOME]["fatigue"][starter]
        self.assertGreaterEqual(fatigue["effort"] / fatigue["ceiling"], 0.80)
        self.assertLess(fatigue["effort"], fatigue["ceiling"])
        decision = decision_before(log, changes(log, HOME)[0])
        self.assertEqual(decision.payload["hook"], "advanced")
        self.assertIn("fatigue ceiling", decision.text)

    def test_an_advanced_hook_wears_fatigue_in_a_blowout_until_the_engine_line(self):
        self.file_hook({"within": 0, "runs": 1, "fatigue": 50})
        # A short ceiling, so the engine's line arrives during the game even when a blowout makes each pitch cheaper.
        short = dict(gf.STARTER_FATIGUE, start_batters=9.0, relief_batters=12.0)
        models.Card.objects.filter(player=self.home.starters[0]).update(fatigue=short)
        gf.set_rates([self.road.hitters[0]], gf.HOME_RUN_RATES)
        log = self.open()
        change = self.until_changes(log, HOME, 1)[0]
        fatigue = self.play(log).state[HOME]["fatigue"][str(self.home.starters[0].id)]
        self.assertGreaterEqual(fatigue["effort"], fatigue["ceiling"])
        decision = decision_before(log, change)
        # A blowout keeps the advanced hook quiet. The fatigue line brings in a reliever while he can still stay.
        self.assertEqual(decision.payload["need"], "fatigue")
        self.assertIn("fatigue line", decision.text)
        self.assertNotIn("mound is empty", decision.text)

    def reset_game(self):
        models.GameLog.objects.all().delete()
        models.UsageAppearance.objects.all().delete()
        models.UsageCounter.objects.all().delete()
        models.ScheduleGame.objects.filter(pk=self.game.pk).update(opened_at=None, opening_sheet=None)
        self.next_seed = gf.seeds()


class RelieverHookTestCase(ComputerGameTestCase):
    def file_pen(self, hook):
        swingman = self.home.swingman
        self.home.file(half=1, reliever_hooks={str(swingman.id): hook})
        gf.counter(swingman, relief_limit_outs=NO_LIMIT_OUTS)
        self.tireless(self.home.starters[0], swingman, *self.home.relievers)
        gf.set_rates(self.road.hitters[:3], gf.STRIKEOUT_RATES)
        gf.set_rates(self.road.hitters[3:], gf.HOME_RUN_RATES)

    def test_a_quick_hook_pulls_a_reliever_at_four_runs(self):
        self.file_pen("quick")
        log = self.hand_off(self.open(), self.home.starters[0], 3, HOME)
        first = changes(log, HOME)[0]
        self.assertEqual(first.payload["pitcher"], self.home.swingman.id)
        second = self.until_changes(log, HOME, 2)[1]
        decision = decision_before(log, second)
        self.assertEqual(decision.payload["need"], "hook")
        self.assertEqual(decision.payload["hook"], "quick")
        self.assertEqual(decision.payload["pitcher"], self.home.swingman.id)
        self.assertEqual(self.play(log).state["score"]["away"], 4)

    def test_an_advanced_hook_wears_a_lopsided_game(self):
        self.file_pen({"within": 0, "runs": 1, "fatigue": 100})
        log = self.hand_off(self.open(), self.home.starters[0], 3, HOME)
        self.step_until(log, lambda play: play.state["score"]["away"] >= 4)
        self.assertEqual(self.play(log).state[HOME]["pitcher_slot"], str(self.home.swingman.id))
        self.assertFalse(
            [
                event
                for event in gf.events(log, Event.DECISION)
                if event.payload.get("need") == "hook" and event.payload.get("pitcher") == self.home.swingman.id
            ]
        )

    def test_an_advanced_hook_pulls_a_reliever_sooner_in_a_close_game(self):
        self.file_pen({"within": 5, "runs": 2, "fatigue": 100})
        log = self.hand_off(self.open(), self.home.starters[0], 3, HOME)
        second = self.until_changes(log, HOME, 2)[1]
        decision = decision_before(log, second)
        self.assertEqual(decision.payload["need"], "hook")
        self.assertEqual(decision.payload["hook"], "advanced")
        self.assertEqual(decision.payload["pitcher"], self.home.swingman.id)
        self.assertEqual(self.play(log).state["score"]["away"], 2)
        self.assertEqual(decision.payload["advanced"], {"within": 5, "runs": 2, "fatigue": 100})


class StealTestCase(ComputerGameTestCase):
    def setUp(self):
        super().setUp()
        # The home leadoff man singles; the next man up bats with him on first and nobody out.
        gf.set_rates([self.home.hitters[0]], SINGLE_RATES)

    def steal_decisions(self, log):
        return [e for e in gf.events(log, Event.DECISION) if e.payload.get("need") == "steal"]

    def bottom_of_the_first(self, log):
        return self.step_until(log, lambda p: p.state["half"] == "bottom" and p.state["outs"] == 0 and p.state["bases"].get("first"))

    def home_plan(self):
        return models.HalfPlan.objects.get(team=self.home.team, season=gf.SEASON, half=1)

    def test_the_home_computer_uses_the_league_rate_and_ignores_a_low_card_rate(self):
        models.Card.objects.filter(player=self.home.hitters[0]).update(steal_attempt_rate=0.0)
        log = self.open()
        self.bottom_of_the_first(log)
        log = self.step(log)
        decision = self.steal_decisions(log)[0]
        rate = computer_manager.steal_attempt_rate(models.HalfPlan.AVERAGE)
        self.assertTrue(decision.computer)
        self.assertEqual(decision.side, HOME)
        self.assertEqual(decision.payload["runner"], self.home.hitters[0].id)
        self.assertEqual(decision.payload["setting"], models.HalfPlan.AVERAGE)
        self.assertAlmostEqual(decision.payload["rate"], rate)
        self.assertEqual(decision.payload["draw"], random.Random(decision.seed).random())
        self.assertEqual(decision.payload["called"], decision.payload["draw"] < rate)
        self.assertIn("average", decision.text)
        pa = appearance_for(log, decision)
        self.assertEqual(pa.payload["inputs"]["call"], "steal" if decision.payload["called"] else None)
        if decision.payload["called"]:
            self.assertEqual(pa.payload["inputs"]["steal_targets"], ["second"])
        home = pa.payload["inputs"]["manager"]["home"]
        self.assertEqual(home["steal_rate"], models.HalfPlan.AVERAGE)
        self.assertAlmostEqual(home["steal_attempt_rate"], rate)
        self.assertEqual(home["pinch_rate"], models.HalfPlan.AVERAGE)
        self.assertEqual(home["defense_rate"], models.HalfPlan.AVERAGE)
        self.assertEqual(home["extra_base_rate"], models.HalfPlan.AVERAGE)
        self.assertEqual(pa.payload["inputs"]["manager"]["away"]["steal_rate"], models.HalfPlan.AVERAGE)
        self.assertEqual(sim_game.replay(gf.events(log)), gf.refresh(log).state)

    def test_a_more_aggressive_notch_raises_the_rate_the_computer_rolls(self):
        plan = self.home_plan()
        plan.steal_rate = models.HalfPlan.MUCH_MORE
        plan.pinch_rate = models.HalfPlan.MUCH_LESS
        plan.defense_rate = models.HalfPlan.BIT_MORE
        plan.extra_base_rate = models.HalfPlan.LESS
        plan.save(update_fields=["steal_rate", "pinch_rate", "defense_rate", "extra_base_rate"])
        models.Card.objects.filter(player=self.home.hitters[0]).update(steal_attempt_rate=0.0)
        log = self.open()
        self.bottom_of_the_first(log)
        log = self.step(log)
        decision = self.steal_decisions(log)[0]
        rate = computer_manager.steal_attempt_rate(models.HalfPlan.MUCH_MORE)
        self.assertEqual(decision.payload["setting"], models.HalfPlan.MUCH_MORE)
        self.assertAlmostEqual(decision.payload["rate"], rate)
        self.assertGreater(rate, computer_manager.LEAGUE_STEAL_ATTEMPT_RATE)
        self.assertEqual(decision.payload["called"], decision.payload["draw"] < rate)
        home = gf.events(log, Event.PLATE_APPEARANCE)[-1].payload["inputs"]["manager"]["home"]
        self.assertEqual(home["pinch_rate"], models.HalfPlan.MUCH_LESS)
        self.assertEqual(home["defense_rate"], models.HalfPlan.BIT_MORE)
        self.assertEqual(home["extra_base_rate"], models.HalfPlan.LESS)
        self.assertAlmostEqual(home["steal_attempt_rate"], rate)

    def test_the_steal_call_is_a_logged_draw_against_the_league_rate(self):
        models.Card.objects.filter(player=self.home.hitters[0]).update(steal_attempt_rate=0.5)
        gf.set_rates(self.home.hitters[1:], SINGLE_RATES)
        gf.set_rates(self.home.hitters[2:], gf.STRIKEOUT_RATES)
        log = self.open()
        self.bottom_of_the_first(log)
        log = self.step(log)
        decision = self.steal_decisions(log)[0]
        rate = computer_manager.LEAGUE_STEAL_ATTEMPT_RATE
        self.assertAlmostEqual(decision.payload["rate"], rate)
        self.assertNotAlmostEqual(decision.payload["rate"], 0.5)
        self.assertEqual(decision.payload["draw"], random.Random(decision.seed).random())
        self.assertEqual(decision.payload["called"], decision.payload["draw"] < rate)
        pa = appearance_for(log, decision)
        self.assertEqual(pa.payload["inputs"]["call"], "steal" if decision.payload["called"] else None)

    def test_a_runner_who_stays_on_first_is_rolled_for_once_and_again_when_he_reaches_first_later(self):
        # He singles in the 1st and holds while the next two strike out; he singles with two out in
        # the 3rd (no steal situation); he singles with one out in the 6th and holds again.
        leadoff = self.home.hitters[0]
        models.Card.objects.filter(player=leadoff).update(steal_attempt_rate=0.0)
        log = self.open()
        self.step_until(log, lambda p: p.state["inning"] == 2 and p.state["half"] == "top")
        rolls = [e for e in self.steal_decisions(log) if e.payload.get("base", "first") == "first"]
        self.assertEqual([e.payload["runner"] for e in rolls], [leadoff.id])
        self.assertEqual(rolls[0].payload["called"], rolls[0].payload["draw"] < rolls[0].payload["rate"])
        held = [
            e
            for e in gf.events(log, Event.PLATE_APPEARANCE)
            if e.payload["batting"] == HOME and e.payload["before"]["bases"].get("first") == str(leadoff.id)
            and computer_manager.is_steal_situation(e.payload["before"]["bases"], e.payload["before"]["outs"])
        ]
        if not rolls[0].payload["called"]:
            self.assertEqual(len(held), 2, "two plate appearances in a steal situation during one stay on first")

        log = gf.refresh(self.step_until(log, lambda p: p.state["inning"] == 7).log)
        rolls = [e for e in self.steal_decisions(log) if e.payload.get("base", "first") == "first"]
        stays = steal_stays(log, HOME)
        self.assertEqual(len(rolls), len(stays))
        self.assertEqual([e.payload["runner"] for e in rolls], [runner for runner, _inning in stays])
        if not rolls[0].payload["called"]:
            self.assertEqual(stays, [(leadoff.id, 1), (leadoff.id, 6)])
        self.assertEqual(sim_game.replay(gf.events(log)), gf.refresh(log).state)

    def test_the_visitors_computer_steals_too(self):
        gf.set_rates([self.road.hitters[0]], SINGLE_RATES)
        models.Card.objects.filter(player=self.road.hitters[0]).update(steal_attempt_rate=0.0)
        log = self.open(self.tester, seats=(HOME,))
        self.step(log, self.tester)
        log = self.step(log, self.tester)
        decision = self.steal_decisions(log)[0]
        self.assertEqual(decision.side, AWAY)
        self.assertAlmostEqual(decision.payload["rate"], computer_manager.LEAGUE_STEAL_ATTEMPT_RATE)
        self.assertEqual(
            appearance_for(log, decision).payload["inputs"]["call"],
            "steal" if decision.payload["called"] else None,
        )

    def test_a_human_batting_side_is_never_given_a_computer_steal(self):
        gf.set_rates([self.road.hitters[0]], SINGLE_RATES)
        models.Card.objects.filter(player=self.road.hitters[0]).update(steal_attempt_rate=1.0)
        log = self.open()
        self.step(log)
        log = self.step(log)
        self.assertFalse(self.steal_decisions(log))
        self.assertEqual(gf.events(log, Event.PLATE_APPEARANCE)[-1].payload["inputs"]["call"], sim_game.NO_CALL)


class ComputerStealSetTest(ComputerGameTestCase):
    """The computer's set: open bases at the club rate, the trail only when the man ahead goes, and one later set."""

    def _bottom(self):
        log = self.open()
        self.step_until(log, lambda p: p.state["half"] == "bottom")
        return gf.refresh(log)

    def _decide(self, seeds=None, outs=0, exhibition=False, **bases):
        log = self._bottom()
        play = sim_game.Play(log, seeds=seeds or self.next_seed)
        if exhibition:
            play.game.exhibition = True
            play.game.save(update_fields=["exhibition"])
        placed = {"first": None, "second": None, "third": None}
        for base, player in bases.items():
            placed[base] = str(player.id)
        play.state["bases"] = placed
        play.state["outs"] = outs
        play.state["half"] = "bottom"
        play.save_state()
        return play, sim_game.computer_steal(play, HOME)

    def _steal_decisions(self, play):
        return [e for e in play.events if e.kind == Event.DECISION and e.payload.get("need") == "steal"]

    def _seed_for(self, send, start=0):
        # A send is under the lower rate toward third, so it sends from either base. A hold is over the rate from first.
        rate = computer_manager.third_steal_attempt_rate(None) if send else computer_manager.LEAGUE_STEAL_ATTEMPT_RATE
        seed = start
        while (random.Random(seed).random() < rate) != send:
            seed += 1
        return seed

    def _seeds(self, *values):
        pending = iter(values)

        def seeds():
            return next(pending)

        return seeds

    def test_the_runner_on_second_is_drawn_once_at_the_club_rate(self):
        runner = self.home.hitters[1]
        play, call = self._decide(second=runner)
        decisions = self._steal_decisions(play)
        self.assertEqual(len(decisions), 1)
        decision = decisions[0]
        rate = computer_manager.third_steal_attempt_rate(models.HalfPlan.AVERAGE)
        self.assertEqual(decision.payload["runner"], runner.id)
        self.assertEqual(decision.payload["base"], "second")
        self.assertEqual(decision.payload["to"], "third")
        self.assertEqual(decision.payload["setting"], models.HalfPlan.AVERAGE)
        self.assertAlmostEqual(decision.payload["rate"], rate)
        self.assertEqual(decision.payload["draw"], random.Random(decision.seed).random())
        self.assertEqual(decision.payload["called"], decision.payload["draw"] < rate)
        self.assertIn("on second", decision.text)
        self.assertEqual(call, "steal" if decision.payload["called"] else None)
        if decision.payload["called"]:
            sent = [e for e in play.events if e.kind == Event.CALL and e.computer]
            self.assertEqual(sent[0].payload["steal_targets"], ["third"])

    def test_an_exhibition_draws_the_runner_on_second_the_same_way(self):
        runner = self.home.hitters[1]
        play, _call = self._decide(exhibition=True, second=runner)
        decision = self._steal_decisions(play)[0]
        self.assertTrue(play.game.exhibition)
        self.assertEqual(decision.payload["base"], "second")
        self.assertEqual(decision.payload["to"], "third")
        self.assertAlmostEqual(decision.payload["rate"], computer_manager.third_steal_attempt_rate(None))

    def test_a_real_double_is_a_steal_of_third_at_the_club_rate(self):
        leadoff = self.home.hitters[0]
        gf.set_rates([leadoff], dict(gf.STRIKEOUT_RATES, k=0.0, double=1.0))
        log = self.open()
        self.step_until(log, lambda p: p.state["half"] == "bottom")
        log = self.step(log)
        self.assertEqual(self.play(log).state["bases"].get("second"), str(leadoff.id))
        log = self.step(log)
        decisions = [e for e in gf.events(log, Event.DECISION) if e.payload.get("need") == "steal"]
        decision = next(e for e in decisions if e.payload["runner"] == leadoff.id and e.payload.get("base") == "second")
        rate = computer_manager.third_steal_attempt_rate(None)
        self.assertEqual(decision.payload["to"], "third")
        self.assertAlmostEqual(decision.payload["rate"], rate)
        self.assertEqual(decision.payload["called"], decision.payload["draw"] < rate)
        self.assertTrue(all(e.payload.get("to") != "home" for e in decisions))
        if decision.payload["called"]:
            steal = next(e for e in gf.events(log, Event.PLATE_APPEARANCE) if e.payload["inputs"].get("steal_targets"))
            self.assertNotIn("home", steal.payload["inputs"]["steal_targets"])

    def test_the_runner_on_third_is_held(self):
        play, call = self._decide(
            third=self.home.hitters[0],
            second=self.home.hitters[1],
            first=self.home.hitters[2],
        )
        self.assertIsNone(call)
        self.assertFalse(self._steal_decisions(play))
        self.assertFalse(any(e.payload.get("need") == "steal_third" for e in play.events if e.kind == Event.DECISION))

    def test_first_and_third_draws_the_runner_on_first_and_holds_the_runner_on_third(self):
        trail = self.home.hitters[2]
        play, _call = self._decide(first=trail, third=self.home.hitters[0])
        decisions = self._steal_decisions(play)
        self.assertEqual([e.payload["runner"] for e in decisions], [trail.id])
        self.assertEqual(decisions[0].payload["base"], "first")
        self.assertEqual(decisions[0].payload["to"], "second")

    def test_with_two_outs_nobody_is_sent(self):
        play, call = self._decide(outs=2, first=self.home.hitters[1], second=self.home.hitters[2])
        self.assertIsNone(call)
        self.assertFalse(self._steal_decisions(play))

    def test_a_trail_runner_stays_when_the_runner_ahead_holds(self):
        lead = self.home.hitters[1]
        trail = self.home.hitters[2]
        held, held_call = self._decide(
            seeds=self._seeds(self._seed_for(False), self._seed_for(True)),
            second=lead,
            first=trail,
        )
        held_decisions = self._steal_decisions(held)
        self.assertEqual(len(held_decisions), 1)
        self.assertEqual(held_decisions[0].payload["runner"], lead.id)
        self.assertFalse(held_decisions[0].payload["called"])
        self.assertIsNone(held_call)

    def test_a_trail_runner_is_drawn_when_the_runner_ahead_is_sent(self):
        lead = self.home.hitters[1]
        trail = self.home.hitters[2]
        sent, sent_call = self._decide(
            seeds=self._seeds(self._seed_for(True), self._seed_for(True)),
            second=lead,
            first=trail,
        )
        sent_decisions = self._steal_decisions(sent)
        self.assertEqual([e.payload["runner"] for e in sent_decisions], [lead.id, trail.id])
        self.assertEqual(sent_decisions[0].payload["to"], "third")
        self.assertEqual(sent_decisions[1].payload["base"], "first")
        self.assertEqual(sent_decisions[1].payload["to"], "second")
        self.assertTrue(all(e.payload["called"] for e in sent_decisions))
        self.assertEqual(sent_call, "steal")
        calls = [e for e in sent.events if e.kind == Event.CALL and e.computer]
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0].payload["steal_targets"], ["third", "second"])

    def test_two_sent_runners_are_one_engine_step(self):
        lead = self.home.hitters[1]
        trail = self.home.hitters[2]
        log = self._bottom()
        play = sim_game.Play(log, seeds=self.next_seed)
        play.state["bases"] = {"first": str(trail.id), "second": str(lead.id), "third": None}
        play.state["outs"] = 0
        play.save_state()
        low = self._seed_for(True)
        sim_game.step(gf.refresh(log), self.manager, sim_game.Play(gf.refresh(log)).sequence, seeds=lambda: low)
        home = [e for e in gf.events(gf.refresh(log), Event.PLATE_APPEARANCE) if e.payload["batting"] == HOME]
        self.assertEqual(home[0].payload["inputs"]["call"], "steal")
        self.assertEqual(home[0].payload["inputs"]["steal_targets"], ["third", "second"])
        self.assertTrue(home[0].payload["result"]["baserunning_only"])
        self.assertFalse(home[0].payload["result"].get("held_for_second_steal"))
        self.assertNotIn("home", home[0].payload["inputs"]["steal_targets"])

    def test_a_runner_already_decided_on_this_stay_is_not_drawn_again(self):
        runner = self.home.hitters[1]
        play, _call = self._decide(seeds=self._seeds(self._seed_for(False), self._seed_for(True)), second=runner)
        self.assertEqual(len(self._steal_decisions(play)), 1)
        self.assertIsNone(sim_game.computer_steal(play, HOME))
        self.assertEqual(len(self._steal_decisions(play)), 1)

    def test_a_steal_of_second_is_one_later_draw_for_third_and_then_the_batter(self):
        runner = self.home.hitters[1]
        models.Card.objects.filter(player=runner).update(steal_success=1.0)
        log = self._bottom()
        play = sim_game.Play(log, seeds=self.next_seed)
        play.state["bases"] = {"first": str(runner.id), "second": None, "third": None}
        play.state["outs"] = 0
        play.save_state()
        # Under the rate toward third, so the same seed sends him from first and again from second.
        rate = computer_manager.third_steal_attempt_rate(None)
        for seed in range(400):
            if random.Random(seed).random() >= rate:
                continue
            mark = transaction.savepoint()
            sim_game.step(
                gf.refresh(log),
                self.manager,
                sim_game.Play(gf.refresh(log)).sequence,
                seeds=lambda s=seed: s,
            )
            fresh = gf.refresh(log)
            decisions = [e for e in gf.events(fresh, Event.DECISION) if e.payload.get("need") == "steal"]
            his = [e.payload.get("to") for e in decisions if e.payload.get("runner") == runner.id]
            if his == ["second", "third"]:
                break
            transaction.savepoint_rollback(mark)
        else:
            self.fail("the man who stole second should be drawn once for third")
        events = gf.events(fresh, Event.DECISION)
        self.assertFalse(any(e.payload.get("need") == "steal_third" for e in events))
        appearances = [e for e in gf.events(fresh, Event.PLATE_APPEARANCE) if e.payload["batting"] == HOME]
        running = [e for e in appearances if e.payload["result"].get("baserunning_only")]
        self.assertEqual(len(running), 2)
        self.assertEqual(running[0].payload["inputs"]["steal_targets"], ["second"])
        self.assertEqual(running[1].payload["inputs"]["steal_targets"], ["third"])
        for appearance in appearances:
            self.assertNotIn("home", appearance.payload["inputs"].get("steal_targets") or [])
            self.assertFalse(appearance.payload["result"].get("held_for_second_steal"))
        self.assertTrue(appearances[-1].payload["result"]["batter_completed"])
        self.assertFalse(appearances[-1].payload["result"].get("baserunning_only"))
        self.assertEqual(his, ["second", "third"])

    def test_the_computer_does_not_answer_a_human_second_set(self):
        runner = self.road.hitters[0]
        models.Card.objects.filter(player=runner).update(steal_success=1.0)
        gf.set_rates([runner], SINGLE_RATES)
        log = self.open()
        self.step(log)
        for seed in range(80):
            mark = transaction.savepoint()
            sim_game.step(
                gf.refresh(log),
                self.manager,
                sim_game.Play(gf.refresh(log)).sequence,
                call="steal",
                seeds=lambda s=seed: s,
            )
            appearances = gf.events(gf.refresh(log), Event.PLATE_APPEARANCE)
            result = appearances[-1].payload["result"]
            if result.get("baserunning_only") or result.get("held_for_second_steal"):
                computer_calls = [e for e in gf.events(gf.refresh(log), Event.CALL) if e.computer]
                computer_decisions = [
                    e
                    for e in gf.events(gf.refresh(log), Event.DECISION)
                    if e.computer and e.payload.get("need") in ("steal", "steal_third")
                ]
                self.assertFalse(computer_decisions)
                self.assertFalse(computer_calls)
                return
            transaction.savepoint_rollback(mark)
        self.fail("the human's steal should resolve")

    def test_a_game_already_waiting_on_the_old_prompt_uses_computer_second_steal(self):
        runner = self.road.hitters[0]
        models.Card.objects.filter(player=runner).update(steal_success=1.0)
        gf.set_rates([runner], SINGLE_RATES)
        gf.set_rates(self.road.hitters[1:], gf.STRIKEOUT_RATES)
        gf.set_rates(self.home.hitters, gf.STRIKEOUT_RATES)
        log = self.open()
        self.step(log)
        for seed in range(80):
            mark = transaction.savepoint()
            sim_game.step(
                gf.refresh(log),
                self.manager,
                sim_game.Play(gf.refresh(log)).sequence,
                call="steal",
                seeds=lambda s=seed: s,
            )
            appearances = gf.events(gf.refresh(log), Event.PLATE_APPEARANCE)
            if appearances[-1].payload["result"].get("held_for_second_steal"):
                break
            transaction.savepoint_rollback(mark)
        else:
            self.fail("the bare steal should leave the old prompt waiting")
        autoplay.autoplay_game(
            self.game,
            self.manager,
            expected=sim_game.Play(gf.refresh(log)).sequence,
            seeds=self.next_seed,
        )
        thirds = [
            e
            for e in gf.events(gf.refresh(log), Event.DECISION)
            if e.payload.get("need") == "steal_third"
        ]
        self.assertEqual(len(thirds), 1)
        self.assertTrue(thirds[0].computer)
        self.assertEqual(thirds[0].payload["runner"], runner.id)


class NoIntentionalWalkTestCase(ComputerGameTestCase):
    def test_the_computer_never_calls_an_intentional_walk_and_the_game_replays(self):
        everyone = self.road.hitters + self.road.bench + self.home.hitters + self.home.bench
        gf.set_rates(everyone, gf.HITTER_RATES)
        for hitter in everyone:
            models.Card.objects.filter(player=hitter).update(steal_attempt_rate=0.0)
        log = gf.play_out(self.open(), self.manager, self.next_seed)
        self.assertEqual(log.state["status"], "final")
        outcomes = {e.payload["result"]["outcome"] for e in gf.events(log, Event.PLATE_APPEARANCE)}
        self.assertNotIn("intentional_walk", outcomes)
        computer_calls = [e for e in gf.events(log, Event.CALL) if e.computer]
        steals = [e for e in gf.events(log, Event.DECISION) if e.payload.get("need") == "steal"]
        self.assertTrue(all(e.payload["call"] == "steal" for e in computer_calls))
        self.assertTrue(steals, "a game with runners on first rolls the league steal rate")
        self.assertTrue(all(e.payload["setting"] == "average" for e in steals))
        toward = {"second": computer_manager.LEAGUE_STEAL_ATTEMPT_RATE, "third": computer_manager.third_steal_attempt_rate(None)}
        self.assertTrue(all(abs(e.payload["rate"] - toward[e.payload.get("to", "second")]) < 1e-9 for e in steals))
        self.assertEqual(sim_game.replay(gf.events(log)), log.state)

        # One decision for each stay on first with second open. A runner on second, and a trail
        # runner sent with the man ahead of him, are further decisions. Two sends are one call.
        on_first = [
            e
            for e in steals
            if e.payload.get("base", "first") == "first"
            and not appearance_for(log, e).payload["before"]["bases"].get("second")
        ]
        self.assertEqual(
            [e.payload["runner"] for e in on_first],
            [runner for runner, _inning in steal_stays(log, HOME)],
        )
        self.assertTrue(all(e.side == HOME for e in steals))
        self.assertTrue(all(e.payload.get("to") != "home" for e in steals))
        steal_plays = [e for e in gf.events(log, Event.PLATE_APPEARANCE) if e.payload["inputs"].get("call") == "steal"]
        self.assertEqual(len(computer_calls), len(steal_plays))
        self.assertTrue(all("home" not in e.payload["inputs"]["steal_targets"] for e in steal_plays))
