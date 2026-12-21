# ABOUTME: Tests for bullpen innings coverage: what the pen owes in a half, each group's share under a usage, and the arms who cover it.
# ABOUTME: The math runs on plain ids; budgets, starter depth and the plan's coverage use a real generated schedule and rosters.

from django.test import SimpleTestCase, TestCase

from tests.plan_fixtures import (
    RELIEVER_STATS,
    SEASON,
    STARTER_STATS,
    Roster,
    create_pitcher,
    create_season,
)
from ulmg import bullpen_depth, computer_manager, depth, lineup_depth, models, plans

CLOSER, SIRP, MIRP = bullpen_depth.CLOSER, bullpen_depth.SIRP, bullpen_depth.MIRP
EVEN = {CLOSER: 0.2, SIRP: 0.3, MIRP: 0.5}


class SharesTest(SimpleTestCase):
    def test_every_usage_splits_all_of_the_pen(self):
        for logic, shares in bullpen_depth.SHARES.items():
            self.assertAlmostEqual(sum(shares.values()), 1.0, places=3, msg=logic)

    def test_traditional_usage_gives_single_inning_relief_the_most(self):
        shares = bullpen_depth.shares_for("traditional")
        self.assertGreater(shares[SIRP], shares[MIRP])
        self.assertLess(shares[CLOSER], 0.1)

    def test_fireman_usage_gives_the_closer_a_third(self):
        self.assertAlmostEqual(bullpen_depth.shares_for("fireman")[CLOSER], 0.332)

    def test_an_unknown_usage_reads_as_traditional(self):
        self.assertEqual(bullpen_depth.shares_for("nonsense"), bullpen_depth.SHARES["traditional"])

    def test_advanced_rules_use_the_shortcut_with_the_same_closer(self):
        fireman = dict(computer_manager.rules_for("fireman"), closer_first=7)
        self.assertEqual(bullpen_depth.shares_for("advanced", fireman), bullpen_depth.SHARES["fireman"])
        leverage = computer_manager.rules_for("leverage")
        self.assertEqual(bullpen_depth.shares_for("advanced", leverage), bullpen_depth.SHARES["leverage"])

    def test_advanced_rules_that_give_the_leverage_innings_to_mirp_trade_the_two_shares(self):
        rules = dict(computer_manager.rules_for("traditional"), hold_role=MIRP)
        shares = bullpen_depth.shares_for("advanced", rules)
        traditional = bullpen_depth.SHARES["traditional"]
        self.assertEqual((shares[SIRP], shares[MIRP]), (traditional[MIRP], traditional[SIRP]))

    def test_broken_advanced_rules_read_as_traditional(self):
        self.assertEqual(bullpen_depth.shares_for("advanced", {"closer": "nope"}), bullpen_depth.SHARES["traditional"])


class PenNeedTest(SimpleTestCase):
    def test_the_pen_owes_what_the_rotation_does_not_cover(self):
        # 81 games of about 8.95 innings, less 81 starts of 6.0 innings.
        self.assertEqual(bullpen_depth.pen_need(81, 18), round(81 * (bullpen_depth.GAME_OUTS - 18)))

    def test_a_deeper_rotation_leaves_the_pen_less(self):
        self.assertLess(bullpen_depth.pen_need(81, 19), bullpen_depth.pen_need(81, 16))


class CoverTest(SimpleTestCase):
    def test_each_group_target_is_its_share_of_the_need(self):
        coverage = bullpen_depth.cover({CLOSER: [], SIRP: [], MIRP: []}, {}, 600, EVEN)
        self.assertEqual([coverage.groups[name].target for name in (CLOSER, SIRP, MIRP)], [120, 180, 300])
        self.assertEqual(coverage.short, 600)
        self.assertEqual(coverage.groups[MIRP].percent, 0)

    def test_arms_give_in_order_until_the_group_is_covered(self):
        coverage = bullpen_depth.cover({CLOSER: [], SIRP: ["a", "b", "c"], MIRP: []}, {"a": 90, "b": 120, "c": 60}, 600, EVEN)
        sirp = coverage.groups[SIRP]
        self.assertEqual([(arm.player, arm.give, arm.spare) for arm in sirp.arms], [("a", 90, 0), ("b", 90, 30), ("c", 0, 60)])
        self.assertEqual((sirp.covered, sirp.percent, sirp.short), (180, 100, 0))

    def test_spare_innings_count_toward_the_pen_but_not_the_group(self):
        coverage = bullpen_depth.cover({CLOSER: ["k"], SIRP: [], MIRP: ["m"]}, {"k": 200, "m": 250}, 600, EVEN)
        self.assertEqual(coverage.groups[CLOSER].arms[0].spare, 80)
        self.assertEqual(coverage.covered, 120 + 250)
        self.assertEqual(coverage.spare, 80)
        self.assertEqual(coverage.supply, 450)
        self.assertEqual(coverage.short, 150)

    def test_backup_closers_give_after_the_closer(self):
        coverage = bullpen_depth.cover({CLOSER: ["k", "b"], SIRP: [], MIRP: []}, {"k": 90, "b": 60}, 600, EVEN)
        self.assertEqual([(arm.player, arm.give) for arm in coverage.groups[CLOSER].arms], [("k", 90), ("b", 30)])

    def test_an_arm_with_no_budget_gives_nothing(self):
        coverage = bullpen_depth.cover({CLOSER: ["k"], SIRP: [], MIRP: []}, {}, 600, EVEN)
        self.assertEqual(coverage.groups[CLOSER].arms[0].give, 0)

    def test_innings_read_in_whole_innings(self):
        self.assertEqual(bullpen_depth.innings(100), 33)
        self.assertEqual(bullpen_depth.innings(101), 34)


class OutsPerStartTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        create_season()
        cls.atl = models.Team.objects.get(abbreviation="ATL")

    def test_the_rotation_goes_as_deep_as_its_card_season_starts(self):
        deep = create_pitcher(self.atl, "Deep", stats={"g": 30, "gs": 30, "ip": "200.0", "start_minusip": "200.0"})
        short = create_pitcher(self.atl, "Short", stats={"g": 30, "gs": 30, "ip": "150.0", "start_minusip": "150.0"})
        # 600 and 450 outs over 30 starts each: 20 and 15 outs a start.
        self.assertAlmostEqual(bullpen_depth.outs_per_start([deep, short], SEASON), 17.5)

    def test_a_rotation_with_no_starts_on_file_goes_the_league_depth(self):
        reliever = create_pitcher(self.atl, "Only Relief", stats=RELIEVER_STATS)
        self.assertEqual(bullpen_depth.outs_per_start([reliever], SEASON), bullpen_depth.LEAGUE_START_OUTS)
        self.assertEqual(bullpen_depth.outs_per_start([], SEASON), bullpen_depth.LEAGUE_START_OUTS)


class BudgetTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        create_season()
        cls.atl = models.Team.objects.get(abbreviation="ATL")
        cls.games = len(plans.half_games(cls.atl, SEASON, 1))
        cls.season_games = cls.games + len(plans.half_games(cls.atl, SEASON, 2))

    def budgets(self, *players):
        return bullpen_depth.relief_budgets(list(players), self.atl, SEASON, 1, self.games, self.season_games)

    def test_a_reliever_gives_the_halfs_share_of_his_innings_cap(self):
        arm = create_pitcher(self.atl, "Capped", stats=RELIEVER_STATS)
        models.UsageCounter.objects.create(player=arm, season=SEASON, innings_cap_outs=240)
        expected = lineup_depth.half_budget(240, 0, 1, self.games, self.season_games)
        self.assertEqual(self.budgets(arm)[arm.id], expected)

    def test_planned_bullpen_innings_lower_what_he_gives(self):
        arm = create_pitcher(self.atl, "Planned", stats=RELIEVER_STATS)
        models.UsageCounter.objects.create(player=arm, season=SEASON, innings_cap_outs=240)
        chart = depth.ensure(self.atl, SEASON)
        models.DepthAssignment.objects.create(chart=chart, bucket=depth.BULLPEN, player=arm, amount=40)
        expected = lineup_depth.half_budget(120, 0, 1, self.games, self.season_games)
        self.assertEqual(self.budgets(arm)[arm.id], expected)

    def test_a_starter_with_no_innings_cap_gives_his_card_seasons_innings(self):
        starter = create_pitcher(self.atl, "No Cap", stats=STARTER_STATS)
        models.UsageCounter.objects.create(player=starter, season=SEASON, innings_cap_outs=None, starts_cap=32)
        expected = lineup_depth.half_budget(570, 0, 1, self.games, self.season_games)
        self.assertEqual(self.budgets(starter)[starter.id], expected)


class PlanCoverageTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        create_season()
        cls.atl = models.Team.objects.get(abbreviation="ATL")
        cls.roster = Roster(cls.atl)

    def test_the_plans_coverage_uses_its_groups_its_usage_and_its_rotation(self):
        backup = create_pitcher(self.atl, "ATL Backup", stats=RELIEVER_STATS)
        plan = self.roster.file()
        plans.save_bullpen(
            plan,
            closer=self.roster.relievers[0],
            closer_backups=[backup],
            sirp=[self.roster.relievers[1]],
            mirp=[self.roster.swingman],
            bullpen_logic="fireman",
        )
        plan.refresh_from_db()
        coverage = bullpen_depth.describe(plan)
        games = len(plans.half_games(self.atl, SEASON, 1))
        need = bullpen_depth.pen_need(games, bullpen_depth.outs_per_start(self.roster.starters, SEASON))
        self.assertEqual(coverage.need, need)
        self.assertEqual(coverage.logic, "fireman")
        self.assertEqual(coverage.groups[CLOSER].target, round(need * bullpen_depth.SHARES["fireman"][CLOSER]))
        self.assertEqual(
            [arm.player for arm in coverage.groups[CLOSER].arms], [self.roster.relievers[0].id, backup.id]
        )
        self.assertEqual([arm.player for arm in coverage.groups[MIRP].arms], [self.roster.swingman.id])

    def test_compare_covers_the_same_arms_under_each_usage(self):
        plan = self.roster.file()
        rows = bullpen_depth.compare(plan)
        self.assertEqual([row.logic for row in rows], list(bullpen_depth.SHORTCUTS))
        supplies = {row.coverage.supply for row in rows}
        self.assertEqual(len(supplies), 1)


class CloserBackupSaveTest(TestCase):
    """Backup closers saved with the bullpen, checked like every other role."""

    @classmethod
    def setUpTestData(cls):
        create_season()
        cls.atl = models.Team.objects.get(abbreviation="ATL")
        cls.roster = Roster(cls.atl)
        cls.backups = [create_pitcher(cls.atl, f"ATL Backup {i}", stats=RELIEVER_STATS) for i in range(2)]

    def save(self, closer, backups):
        plan = self.roster.file()
        plans.save_bullpen(
            plan, closer=closer, closer_backups=backups, sirp=[self.roster.relievers[1]], mirp=[self.roster.swingman]
        )
        plan.refresh_from_db()
        return plan

    def test_backups_are_saved_in_order(self):
        plan = self.save(self.roster.relievers[0], list(reversed(self.backups)))
        self.assertEqual(plan.closer_backups, [self.backups[1].id, self.backups[0].id])

    def test_saving_without_backups_keeps_the_ones_filed(self):
        plan = self.save(self.roster.relievers[0], self.backups)
        plans.save_bullpen(plan, closer=self.roster.relievers[0], sirp=[self.roster.relievers[1]], mirp=[])
        plan.refresh_from_db()
        self.assertEqual(plan.closer_backups, [b.id for b in self.backups])

    def test_a_backup_who_is_also_in_another_role_is_refused(self):
        with self.assertRaises(plans.PlanError) as raised:
            self.save(self.roster.relievers[0], [self.roster.relievers[1]])
        self.assertIn(f"{self.roster.relievers[1].name} is in the bullpen twice.", raised.exception.errors)

    def test_backups_need_a_closer(self):
        with self.assertRaises(plans.PlanError) as raised:
            self.save(None, self.backups)
        self.assertIn("Name a closer before his backups.", raised.exception.errors)

    def test_a_hitter_cannot_be_a_backup(self):
        with self.assertRaises(plans.PlanError) as raised:
            self.save(self.roster.relievers[0], [self.roster.bench[0]])
        self.assertIn(f"{self.roster.bench[0].name} is not a pitcher and cannot be in the bullpen.", raised.exception.errors)
