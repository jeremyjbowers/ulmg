# ABOUTME: Tests the computer manager's rules: starter fallback, bullpen roles, the starter hook, steals and bench replacement.
# ABOUTME: Also tests designated pinch hitters and defensive replacements, and utils.is_sim_tester.

from django.contrib.auth.models import AnonymousUser, Group, User
from django.test import TestCase

from ulmg import computer_manager, models, usage, utils


def players(*names):
    return [models.Player.objects.create(name=name, position="P", level="V") for name in names]


class ComputerManagerTestCase(TestCase):
    def test_a_legal_planned_starter_starts(self):
        one, two, three = players("One", "Two", "Three")
        choice = computer_manager.starter(two, [one, two, three], lambda p: None)
        self.assertEqual(choice.player, two)
        self.assertEqual(choice.skipped, [])

    def test_an_illegal_starter_gives_way_to_the_next_in_rotation_order_wrapping_around(self):
        one, two, three = players("One", "Two", "Three")
        illegal = {two.id: "tired", three.id: "capped"}
        choice = computer_manager.starter(two, [one, two, three], lambda p: illegal.get(p.id))
        self.assertEqual(choice.player, one)
        self.assertEqual(choice.skipped, [(two, "tired"), (three, "capped")])

    def test_a_spot_starter_outside_the_rotation_is_followed_by_the_rotation_from_the_top(self):
        spot, one, two = players("Spot", "One", "Two")
        choice = computer_manager.starter(spot, [one, two], lambda p: "no" if p == spot else None)
        self.assertEqual(choice.player, one)

    def test_the_bullpen_lists_closer_then_single_inning_then_multi_inning(self):
        closer, sirp, mirp, other = players("Closer", "SIRP", "MIRP", "Other")
        order = computer_manager.bullpen_order(closer, [sirp], [mirp], [other])
        self.assertEqual(order, [closer, sirp, mirp, other])

    def test_no_legal_player_returns_none_with_every_reason(self):
        a, b = players("A", "B")
        choice = computer_manager.bench_replacement([a, b], lambda p: "capped")
        self.assertIsNone(choice.player)
        self.assertEqual(choice.skipped, [(a, "capped"), (b, "capped")])

    def test_an_empty_designation_uses_the_bench_order(self):
        a, b = players("A", "B")
        choice = computer_manager.designated_then_bench([], [a, b], lambda p: None)
        self.assertEqual(choice.player, a)
        self.assertEqual(choice.skipped, [])

    def test_the_designated_list_comes_before_the_bench(self):
        a, b, c = players("A", "B", "C")
        choice = computer_manager.designated_then_bench([c], [a, b], lambda p: None)
        self.assertEqual(choice.player, c)

    def test_an_illegal_designation_gives_way_to_the_next_name_then_the_bench(self):
        a, b, c = players("A", "B", "C")
        choice = computer_manager.designated_then_bench(
            [c, b], [a], lambda p: "capped" if p == c else None
        )
        self.assertEqual(choice.player, b)
        self.assertEqual(choice.skipped, [(c, "capped")])

    def test_a_player_named_on_the_list_and_the_bench_is_considered_once(self):
        a, b = players("A", "B")
        choice = computer_manager.designated_then_bench(
            [a], [a, b], lambda p: "no" if p == a else None
        )
        self.assertEqual(choice.player, b)
        self.assertEqual(choice.skipped, [(a, "no")])

    def test_a_lefty_uses_the_lhp_list_and_any_other_hand_uses_the_rhp_list(self):
        pinch = computer_manager.pinch_hitters
        self.assertEqual(pinch("L", ["right"], ["left"]), ["left"])
        self.assertEqual(pinch("R", ["right"], ["left"]), ["right"])
        self.assertEqual(pinch(None, ["right"], ["left"]), ["right"])
        self.assertEqual(pinch("", ["right"], ["left"]), ["right"])


class BullpenRoleTestCase(TestCase):
    def test_a_save_situation_follows_rule_9_19(self):
        save = computer_manager.is_save_situation
        self.assertTrue(save(lead=3, runners_on=0, outs=0), "a lead of three with an inning to pitch")
        self.assertTrue(save(lead=1, runners_on=0, outs=2), "the tying run at bat")
        self.assertTrue(save(lead=4, runners_on=2, outs=1), "the tying run on deck")
        self.assertTrue(save(lead=5, runners_on=3, outs=2), "the tying run on deck with the bases loaded")
        self.assertFalse(save(lead=3, runners_on=0, outs=1), "a lead of three and no full inning left")
        self.assertFalse(save(lead=4, runners_on=0, outs=0), "the tying run not yet on deck")
        self.assertFalse(save(lead=6, runners_on=3, outs=0))
        self.assertFalse(save(lead=0, runners_on=2, outs=0), "a tie is not a save situation")
        self.assertFalse(save(lead=-1, runners_on=0, outs=0))

    def test_the_closer_in_the_ninth_or_later_in_a_save_situation(self):
        role = computer_manager.bullpen_role
        self.assertEqual(role(inning=9, lead=3, runners_on=0, outs=0), computer_manager.CLOSER)
        self.assertEqual(role(inning=11, lead=1, runners_on=1, outs=1), computer_manager.CLOSER)
        self.assertEqual(role(inning=8, lead=1, runners_on=0, outs=0), computer_manager.SIRP)
        self.assertEqual(role(inning=9, lead=0, runners_on=0, outs=0), computer_manager.SIRP)
        self.assertEqual(role(inning=9, lead=5, runners_on=0, outs=0), computer_manager.MIRP)

    def test_one_inning_from_the_sixth_on_when_the_game_is_within_three_runs(self):
        role = computer_manager.bullpen_role
        for inning in (6, 7, 8):
            for lead in (-3, -1, 0, 1, 3):
                self.assertEqual(role(inning=inning, lead=lead, runners_on=0, outs=0), computer_manager.SIRP)
            self.assertEqual(role(inning=inning, lead=4, runners_on=0, outs=0), computer_manager.MIRP)
            self.assertEqual(role(inning=inning, lead=-4, runners_on=0, outs=0), computer_manager.MIRP)

    def test_multi_inning_relief_before_the_sixth(self):
        role = computer_manager.bullpen_role
        self.assertEqual(role(inning=2, lead=-6, runners_on=2, outs=0), computer_manager.MIRP)
        self.assertEqual(role(inning=5, lead=1, runners_on=0, outs=2), computer_manager.MIRP)

    def test_a_quick_pen_brings_the_closer_in_an_inning_sooner(self):
        role = computer_manager.bullpen_role
        self.assertEqual(role(inning=8, lead=1, runners_on=0, outs=0, logic="quick"), computer_manager.CLOSER)
        self.assertEqual(role(inning=8, lead=0, runners_on=0, outs=0, logic="quick"), computer_manager.SIRP)
        self.assertEqual(role(inning=6, lead=2, runners_on=0, outs=1, logic="quick"), computer_manager.SIRP)
        self.assertEqual(role(inning=5, lead=-3, runners_on=0, outs=0, logic="quick"), computer_manager.MIRP)
        self.assertIn("8th", computer_manager.describe_bullpen_logic("quick"))

    def test_a_slow_pen_holds_single_inning_relief_until_the_eighth(self):
        role = computer_manager.bullpen_role
        self.assertEqual(role(inning=7, lead=1, runners_on=0, outs=0, logic="slow"), computer_manager.MIRP)
        self.assertEqual(role(inning=8, lead=1, runners_on=0, outs=0, logic="slow"), computer_manager.SIRP)
        self.assertEqual(role(inning=6, lead=-4, runners_on=0, outs=0, logic="slow"), computer_manager.MIRP)
        self.assertEqual(role(inning=9, lead=1, runners_on=0, outs=0, logic="slow"), computer_manager.CLOSER)
        self.assertIn("8th", computer_manager.describe_bullpen_logic("slow"))

    def test_each_bullpen_usage_calls_a_different_arm(self):
        role = computer_manager.bullpen_role
        choices = {value for value, _ in models.HalfPlan.BULLPEN_LOGIC_CHOICES}
        choices.discard(models.HalfPlan.ADVANCED_PEN)
        self.assertEqual(choices, set(computer_manager.BULLPEN_WINDOWS) - {"quick", "normal", "slow"})
        # Highest leverage: the closer in a one-run spot with a runner on, including the seventh.
        self.assertEqual(role(inning=7, lead=-1, runners_on=1, outs=0, logic="leverage"), computer_manager.CLOSER)
        self.assertEqual(role(inning=7, lead=0, runners_on=1, outs=1, logic="leverage"), computer_manager.CLOSER)
        self.assertEqual(role(inning=8, lead=1, runners_on=0, outs=0, logic="leverage"), computer_manager.CLOSER)
        self.assertEqual(role(inning=8, lead=0, runners_on=0, outs=0, logic="leverage"), computer_manager.SIRP)
        self.assertEqual(role(inning=7, lead=3, runners_on=0, outs=0, logic="leverage"), computer_manager.SIRP)
        self.assertEqual(role(inning=9, lead=3, runners_on=0, outs=0, logic="leverage"), computer_manager.CLOSER)
        self.assertEqual(role(inning=4, lead=-3, runners_on=0, outs=0, logic="leverage"), computer_manager.MIRP)
        self.assertIn("runner on", computer_manager.describe_bullpen_logic("leverage"))
        # Fireman: a tie or a one-run lead from the sixth, and he can stay there.
        self.assertEqual(role(inning=6, lead=1, runners_on=0, outs=0, logic="fireman"), computer_manager.CLOSER)
        self.assertEqual(role(inning=6, lead=0, runners_on=0, outs=2, logic="fireman"), computer_manager.CLOSER)
        self.assertEqual(role(inning=7, lead=1, runners_on=0, outs=0, logic="fireman"), computer_manager.CLOSER)
        self.assertEqual(role(inning=7, lead=2, runners_on=0, outs=0, logic="fireman"), computer_manager.SIRP)
        self.assertEqual(role(inning=8, lead=3, runners_on=0, outs=0, logic="fireman"), computer_manager.CLOSER)
        self.assertEqual(role(inning=6, lead=3, runners_on=0, outs=0, logic="fireman"), computer_manager.MIRP)
        self.assertEqual(role(inning=5, lead=1, runners_on=0, outs=0, logic="fireman"), computer_manager.MIRP)
        self.assertIn("multi-inning", computer_manager.describe_bullpen_logic("fireman"))
        # Protect the lead: no leverage arm when tied, and the closer for any one-to-three-run ninth.
        self.assertEqual(role(inning=8, lead=0, runners_on=2, outs=0, logic="protect"), computer_manager.MIRP)
        self.assertEqual(role(inning=8, lead=2, runners_on=0, outs=0, logic="protect"), computer_manager.SIRP)
        self.assertEqual(role(inning=9, lead=3, runners_on=0, outs=2, logic="protect"), computer_manager.CLOSER)
        self.assertEqual(role(inning=9, lead=3, runners_on=0, outs=2, logic="traditional"), computer_manager.SIRP)
        self.assertEqual(role(inning=9, lead=0, runners_on=0, outs=0, logic="protect"), computer_manager.MIRP)
        self.assertEqual(role(inning=6, lead=2, runners_on=0, outs=0, logic="protect"), computer_manager.MIRP)
        self.assertIn("A lead gets the good arms", computer_manager.describe_bullpen_logic("protect"))
        # Save the pen: the closer only for a one- or two-run save, single-inning relief only for a tie or one-run eighth.
        self.assertEqual(role(inning=9, lead=1, runners_on=0, outs=0, logic="save"), computer_manager.CLOSER)
        self.assertEqual(role(inning=9, lead=3, runners_on=0, outs=0, logic="save"), computer_manager.MIRP)
        self.assertEqual(role(inning=8, lead=1, runners_on=0, outs=0, logic="save"), computer_manager.SIRP)
        self.assertEqual(role(inning=8, lead=0, runners_on=0, outs=0, logic="save"), computer_manager.SIRP)
        self.assertEqual(role(inning=8, lead=2, runners_on=0, outs=0, logic="save"), computer_manager.MIRP)
        self.assertEqual(role(inning=7, lead=1, runners_on=0, outs=0, logic="save"), computer_manager.MIRP)
        self.assertEqual(role(inning=6, lead=-4, runners_on=0, outs=0, logic="save"), computer_manager.MIRP)
        self.assertIn("one or two runs", computer_manager.describe_bullpen_logic("save"))

    def test_an_unknown_logic_reads_as_traditional(self):
        role = computer_manager.bullpen_role
        self.assertEqual(role(inning=8, lead=1, runners_on=0, outs=0, logic="wild"), computer_manager.SIRP)
        self.assertEqual(role(inning=2, lead=0, runners_on=0, outs=0, logic=None), computer_manager.MIRP)
        self.assertIn("sixth", computer_manager.describe_bullpen_logic(None))
        self.assertIn("ninth", computer_manager.describe_bullpen_logic("normal"))

    def test_each_shortcut_is_the_advanced_rules_filled_in(self):
        role = computer_manager.bullpen_role
        for name, _label in models.HalfPlan.BULLPEN_LOGIC_CHOICES:
            if name == models.HalfPlan.ADVANCED_PEN:
                continue
            posted = computer_manager.form_values(computer_manager.rules_for(name))
            rules, errors = computer_manager.rules_from_post(posted)
            self.assertEqual(errors, [], name)
            for inning in range(1, 11):
                for lead in (-6, -3, -1, 0, 1, 2, 3, 4, 6):
                    for runners_on in (0, 2):
                        for outs in (0, 2):
                            self.assertEqual(
                                role(inning=inning, lead=lead, runners_on=runners_on, outs=outs, logic=name),
                                role(
                                    inning=inning, lead=lead, runners_on=runners_on, outs=outs,
                                    logic="advanced", rules=rules,
                                ),
                                (name, inning, lead, runners_on, outs),
                            )

    def test_advanced_rules_can_give_the_hold_to_multi_inning_relief(self):
        # Fireman's closer, with the better multi-inning arms in the hold and the single-inning arms mopping up.
        rules = dict(computer_manager.rules_for("fireman"), hold_role=computer_manager.MIRP)
        role = computer_manager.bullpen_role
        self.assertEqual(role(inning=6, lead=1, runners_on=0, outs=0, logic="advanced", rules=rules), computer_manager.CLOSER)
        self.assertEqual(role(inning=8, lead=3, runners_on=0, outs=0, logic="advanced", rules=rules), computer_manager.CLOSER)
        self.assertEqual(role(inning=7, lead=2, runners_on=0, outs=0, logic="advanced", rules=rules), computer_manager.MIRP)
        self.assertEqual(role(inning=6, lead=3, runners_on=0, outs=0, logic="advanced", rules=rules), computer_manager.SIRP)
        self.assertEqual(role(inning=5, lead=1, runners_on=0, outs=0, logic="advanced", rules=rules), computer_manager.SIRP)
        note = computer_manager.describe_bullpen_logic("advanced", rules)
        self.assertIn("multi-inning ace", note)
        self.assertIn("Multi-inning relief pitches the seventh and eighth", note)
        self.assertIn("leading by two or three", note)
        self.assertIn("Single-inning relief works the rest", note)

    def test_a_lead_with_no_cap_brings_the_closer_for_any_lead_that_large(self):
        rules = dict(computer_manager.rules_for("protect"), closer_max_lead=None)
        role = computer_manager.bullpen_role
        self.assertEqual(role(inning=9, lead=8, runners_on=0, outs=2, logic="advanced", rules=rules), computer_manager.CLOSER)
        self.assertEqual(role(inning=9, lead=0, runners_on=0, outs=0, logic="advanced", rules=rules), computer_manager.MIRP)

    def test_unusable_advanced_rules_read_as_traditional(self):
        role = computer_manager.bullpen_role
        traditional = role(inning=8, lead=1, runners_on=0, outs=0)
        self.assertEqual(role(inning=8, lead=1, runners_on=0, outs=0, logic="advanced"), traditional)
        self.assertEqual(
            role(inning=8, lead=1, runners_on=0, outs=0, logic="advanced", rules={"closer": "wild"}),
            traditional,
        )
        self.assertIn("high-leverage", computer_manager.describe_bullpen_logic("advanced"))

    def test_advanced_rules_refuse_a_lead_that_runs_backwards(self):
        posted = computer_manager.form_values(computer_manager.rules_for("fireman"))
        posted["adv_hold_min_lead"] = "3"
        posted["adv_hold_max_lead"] = "0"
        rules, errors = computer_manager.rules_from_post(posted)
        self.assertIsNone(rules)
        self.assertIn("smaller lead to a larger one", " ".join(errors))
        posted["adv_hold_min_lead"] = "2"
        posted["adv_hold_max_lead"] = "3"
        posted["adv_closer"] = "lead"
        posted["adv_closer_min_lead"] = "3"
        posted["adv_closer_max_lead"] = "1"
        _rules, errors = computer_manager.rules_from_post(posted)
        self.assertIn("closer's lead", " ".join(errors))

    def test_an_empty_group_falls_to_multi_inning_then_single_inning_then_the_closer(self):
        cm = computer_manager
        self.assertEqual(cm.group_order(cm.CLOSER), [cm.CLOSER, cm.MIRP, cm.SIRP, cm.OTHER])
        self.assertEqual(cm.group_order(cm.SIRP), [cm.SIRP, cm.MIRP, cm.CLOSER, cm.OTHER])
        self.assertEqual(cm.group_order(cm.MIRP), [cm.MIRP, cm.SIRP, cm.CLOSER, cm.OTHER])

    def test_the_reliever_is_the_first_available_arm_of_the_first_group_with_one(self):
        cm = computer_manager
        closer, first, second, multi, other = players("Closer", "First", "Second", "Multi", "Other")
        groups = {
            cm.CLOSER: [closer],
            cm.SIRP: [first, second],
            cm.MIRP: [multi],
            cm.OTHER: [other],
        }
        choice = cm.reliever(cm.SIRP, groups, lambda p: None)
        self.assertEqual((choice.player, choice.group), (first, cm.SIRP))
        choice = cm.reliever(cm.SIRP, groups, lambda p: "tired" if p == first else None)
        self.assertEqual((choice.player, choice.group, choice.skipped), (second, cm.SIRP, [(first, "tired")]))
        choice = cm.reliever(cm.CLOSER, groups, lambda p: "capped" if p == closer else None)
        self.assertEqual((choice.player, choice.group), (multi, cm.MIRP))
        choice = cm.reliever(cm.MIRP, groups, lambda p: None if p == other else "capped")
        self.assertEqual((choice.player, choice.group), (other, cm.OTHER))
        self.assertEqual([p for p, _ in choice.skipped], [multi, first, second, closer])
        self.assertIsNone(cm.reliever(cm.MIRP, groups, lambda p: "capped").player)

    def test_the_preferred_arm_is_only_from_the_situations_own_group(self):
        cm = computer_manager
        closer, sirp = players("Closer", "SIRP")
        groups = {cm.CLOSER: [closer], cm.SIRP: [sirp], cm.MIRP: [], cm.OTHER: []}
        self.assertEqual(cm.preferred_arm(cm.SIRP, groups, lambda p: None).player, sirp)
        self.assertIsNone(cm.preferred_arm(cm.MIRP, groups, lambda p: None).player)

    def test_a_multi_inning_reliever_finishes_his_outing_through_a_single_inning_window(self):
        stays = computer_manager.reliever_stays
        self.assertTrue(stays(computer_manager.MIRP, computer_manager.SIRP, 3))
        self.assertTrue(stays(computer_manager.MIRP, computer_manager.MIRP, 1))
        self.assertFalse(stays(computer_manager.MIRP, computer_manager.CLOSER, 6), "he yields when the closer is called")
        self.assertFalse(stays(computer_manager.MIRP, computer_manager.SIRP, 0), "no outs left in the outing")
        self.assertFalse(stays(computer_manager.SIRP, computer_manager.MIRP, 6), "a single-inning reliever is not kept")
        self.assertFalse(stays(computer_manager.OTHER, computer_manager.SIRP, 6))


class SirpOutingTestCase(TestCase):
    def test_a_single_inning_reliever_pitches_through_one_and_two_thirds_and_not_two(self):
        pull = computer_manager.sirp_pull_reason
        self.assertEqual(computer_manager.SIRP_MAX_OUTS, usage.SINGLE_INNING_FINISH_OUTS)
        self.assertEqual(usage.SINGLE_INNING_FINISH_OUTS, 5)
        self.assertIsNone(pull(0, inning_unfinished=False))
        self.assertIsNone(pull(3, inning_unfinished=False), "a clean inning does not end the outing")
        self.assertIsNone(pull(4, inning_unfinished=False), "1.1 continues into the next inning")
        self.assertIsNone(pull(4, inning_unfinished=True), "four outs with the inning still open, so he faces another batter")
        self.assertIsNotNone(pull(5, inning_unfinished=True), "five outs is 1.2, and the outing is over")
        self.assertIsNotNone(pull(5, inning_unfinished=False), "1.2 ends the outing even when that half inning has ended")
        self.assertIsNotNone(pull(6, inning_unfinished=True), "two innings is too many")


class StarterHookTestCase(TestCase):
    def fatigue(self, effort=0.0, ceiling=100.0, runs=0):
        return {"effort": effort, "ceiling": ceiling, "pitches": int(effort), "outs_recorded": 0, "runs_allowed": runs}

    def test_the_hook_settings_are_the_plans_choices(self):
        hooks = {value for value, _ in models.HalfPlan.STARTER_HOOK_CHOICES}
        self.assertEqual(hooks, set(computer_manager.HOOK_CEILING_SHARE))
        self.assertEqual(hooks, set(computer_manager.HOOK_RUNS))
        self.assertEqual(models.HalfPlan().starter_hook, models.HalfPlan.NORMAL_HOOK)
        self.assertEqual(models.HalfPlan().bullpen_logic, models.HalfPlan.TRADITIONAL_PEN)
        self.assertEqual(
            {value for value, _ in models.HalfPlan.TENDENCY_CHOICES},
            set(computer_manager.TENDENCY_MULTIPLIERS),
        )
        for name in computer_manager.RATE_FIELDS:
            self.assertEqual(getattr(models.HalfPlan(), name), models.HalfPlan.AVERAGE, name)

    def test_each_hook_pulls_at_its_share_of_the_fatigue_ceiling(self):
        reason = computer_manager.hook_reason
        for hook, share in (("quick", 0.85), ("normal", 0.95), ("slow", 1.00)):
            self.assertEqual(computer_manager.HOOK_CEILING_SHARE[hook], share)
            self.assertIsNone(reason(hook, self.fatigue(effort=share * 100 - 0.5)), hook)
            self.assertIn("fatigue ceiling", reason(hook, self.fatigue(effort=share * 100)), hook)

    def test_each_hook_pulls_at_its_runs_allowed(self):
        reason = computer_manager.hook_reason
        for hook, runs in (("quick", 4), ("normal", 5), ("slow", 6)):
            self.assertEqual(computer_manager.HOOK_RUNS[hook], runs)
            self.assertIsNone(reason(hook, self.fatigue(runs=runs - 1)), hook)
            self.assertIn(f"{runs} runs", reason(hook, self.fatigue(runs=runs)), hook)

    def test_an_unknown_hook_reads_as_normal(self):
        self.assertIsNone(computer_manager.hook_reason(None, self.fatigue(effort=94)))
        self.assertIsNotNone(computer_manager.hook_reason(None, self.fatigue(effort=95)))

    def test_an_advanced_hook_pulls_only_while_the_score_is_close(self):
        # Opt-in. Quick, normal and slow ignore the score, including a blowout.
        reason = computer_manager.hook_reason
        self.assertIsNotNone(reason("quick", self.fatigue(runs=4), lead=8))
        self.assertIsNotNone(reason("slow", self.fatigue(runs=6), lead=-8))
        hook = {"within": 1, "runs": 3, "fatigue": 80}
        self.assertIsNone(reason(hook, self.fatigue(runs=2), lead=0, runners=1), "2 runs and 1 on is 2.5")
        close = reason(hook, self.fatigue(runs=2), lead=-1, runners=2)
        self.assertIn("on base", close)
        self.assertIn("3", close)
        self.assertIsNotNone(reason(hook, self.fatigue(runs=3), lead=1, runners=0))
        self.assertIsNone(reason(hook, self.fatigue(runs=9), lead=2, runners=3), "up 2, he wears it")
        self.assertIsNone(reason(hook, self.fatigue(runs=9), lead=-2, runners=3), "down 2, he wears it")
        self.assertIsNone(reason(hook, self.fatigue(effort=79), lead=0))
        self.assertIn("fatigue ceiling", reason(hook, self.fatigue(effort=80), lead=1))
        self.assertIsNone(
            reason(hook, self.fatigue(effort=100, ceiling=100), lead=6),
            "a blowout does not pull at his fatigue percent, or at the engine line",
        )
        self.assertIsNotNone(reason(hook, self.fatigue(effort=80)), "no score yet is a close game")
        broken = {"within": "nope", "runs": 3, "fatigue": 80}
        self.assertIsNotNone(reason(broken, self.fatigue(runs=5)), "a broken advanced hook reads as normal")
        self.assertIsNone(reason(broken, self.fatigue(runs=4)))


class StealTestCase(TestCase):
    def test_a_steal_situation_is_a_runner_on_first_second_open_and_fewer_than_two_outs(self):
        situation = computer_manager.is_steal_situation
        self.assertTrue(situation({"first": "1", "second": None, "third": None}, outs=0))
        self.assertTrue(situation({"first": "1", "second": None, "third": "3"}, outs=1))
        self.assertFalse(situation({"first": "1", "second": None, "third": None}, outs=2))
        self.assertFalse(situation({"first": "1", "second": "2", "third": None}, outs=0))
        self.assertFalse(situation({"first": None, "second": None, "third": None}, outs=0))

    def test_the_steal_is_called_with_probability_equal_to_the_attempt_rate(self):
        self.assertTrue(computer_manager.calls_steal(0.25, draw=0.2))
        self.assertFalse(computer_manager.calls_steal(0.25, draw=0.25))
        self.assertFalse(computer_manager.calls_steal(None, draw=0.0), "no attempt rate never steals")
        self.assertFalse(computer_manager.calls_steal(0.0, draw=0.0))
        calls = sum(computer_manager.calls_steal(0.3, draw=i / 1000) for i in range(1000))
        self.assertEqual(calls, 300)

    def test_the_notches_run_three_each_side_of_the_league_steal_rate(self):
        league = (3617 + 961) / (25902 + 14929 + 2020)
        self.assertAlmostEqual(computer_manager.LEAGUE_STEAL_ATTEMPT_RATE, league)
        self.assertEqual(
            [value for value, _label in models.HalfPlan.TENDENCY_CHOICES],
            ["much_less", "less", "bit_less", "average", "bit_more", "more", "much_more"],
        )
        self.assertEqual(
            [computer_manager.tendency_multiplier(value) for value, _label in models.HalfPlan.TENDENCY_CHOICES],
            [0.25, 0.5, 0.75, 1.0, 1.25, 1.5, 2.0],
        )
        self.assertAlmostEqual(computer_manager.steal_attempt_rate("average"), league)
        self.assertAlmostEqual(computer_manager.steal_attempt_rate(None), league)
        self.assertAlmostEqual(computer_manager.steal_attempt_rate("wild"), league)
        self.assertAlmostEqual(computer_manager.steal_attempt_rate("much_less"), league * 0.25)
        self.assertAlmostEqual(computer_manager.steal_attempt_rate("much_more"), league * 2)
        self.assertLessEqual(computer_manager.steal_attempt_rate("much_more"), 1)

    def test_a_runner_on_second_is_sent_at_mlbs_share_of_the_club_rate(self):
        # MLB tries third about a fifth as often per chance as second.
        share = (497 / 0.318) / (4081 / 0.502)
        self.assertAlmostEqual(computer_manager.THIRD_STEAL_SHARE, share)
        self.assertAlmostEqual(share, 0.192, places=3)
        for setting in ("average", "much_less", "much_more"):
            self.assertAlmostEqual(
                computer_manager.third_steal_attempt_rate(setting),
                computer_manager.steal_attempt_rate(setting) * share,
            )

    def test_each_rate_has_a_sentence_and_a_missing_sheet_is_average(self):
        steal = computer_manager.describe_tendency("steal_rate", "average")
        self.assertIn("11 percent", steal)
        self.assertIn("a runner on second, with third open, 2 percent", steal)
        self.assertIn("2024 major-league rate", steal)
        self.assertIn("second open", steal)
        self.assertIn("0.25 times", computer_manager.describe_tendency("steal_rate", "much_less"))
        self.assertIn("2 times", computer_manager.describe_tendency("steal_rate", "much_more"))
        for kind, limit in (
            ("pinch_rate", "only when a batter has to come out"),
            ("defense_rate", "only when he has to come out"),
            ("extra_base_rate", "from the runner's speed"),
        ):
            self.assertIn(limit, computer_manager.describe_tendency(kind, "average"))
            self.assertIn("A bit more often", computer_manager.describe_tendency(kind, "bit_more"))
        settings = computer_manager.manager_settings(None)
        self.assertEqual(settings["steal_rate"], "average")
        self.assertEqual(settings["pinch_rate"], "average")
        self.assertEqual(settings["defense_rate"], "average")
        self.assertEqual(settings["extra_base_rate"], "average")
        self.assertAlmostEqual(settings["steal_attempt_rate"], computer_manager.LEAGUE_STEAL_ATTEMPT_RATE)
        filed = computer_manager.manager_settings({"steal_rate": "more", "pinch_rate": "nope"})
        self.assertEqual(filed["steal_rate"], "more")
        self.assertEqual(filed["pinch_rate"], "average")
        self.assertAlmostEqual(filed["steal_attempt_rate"], computer_manager.LEAGUE_STEAL_ATTEMPT_RATE * 1.5)


class SimTesterTestCase(TestCase):
    def test_superusers_and_sim_testers_group_members_are_testers(self):
        superuser = User.objects.create_superuser(username="boss")
        member = User.objects.create_user(username="member")
        member.groups.add(Group.objects.create(name=utils.SIM_TESTERS_GROUP))
        plain = User.objects.create_user(username="plain")
        staff = User.objects.create_user(username="staff", is_staff=True)
        self.assertTrue(utils.is_sim_tester(superuser))
        self.assertTrue(utils.is_sim_tester(member))
        self.assertFalse(utils.is_sim_tester(plain))
        self.assertFalse(utils.is_sim_tester(staff))
        self.assertFalse(utils.is_sim_tester(AnonymousUser()))
