# ABOUTME: Tests for fill-ins on the lineup cards: each spot's plate appearances, the starter's share of his cap, and the fill-ins who cover the rest.
# ABOUTME: The math runs on plain ids; saving, budgets and targets use a real generated schedule and rosters.

from django.test import SimpleTestCase, TestCase

from tests.plan_fixtures import CARD_SEASON, SEASON, Roster, create_pitcher, create_season
from ulmg import depth, lineup_depth, models, plans

LHP, RHP = lineup_depth.VS_LHP, lineup_depth.VS_RHP


def card(*pairs):
    """A lineup card as stored entries: (player, position) in batting order."""
    return [{"player": player, "position": position} for player, position in pairs]


NINE = [("c", "C"), ("1b", "1B"), ("2b", "2B"), ("3b", "3B"), ("ss", "SS"), ("lf", "LF"), ("cf", "CF"), ("rf", "RF"), ("dh", "DH")]


def spot(coverage, hand, position):
    return next(item for item in coverage.spots[hand] if item.position == position)


class CoverTest(SimpleTestCase):
    def test_an_unlimited_starter_covers_his_spot(self):
        coverage = lineup_depth.cover({LHP: card(*NINE), RHP: card(*NINE)}, {}, {LHP: 188, RHP: 489}, {})
        catcher = spot(coverage, RHP, "C")
        self.assertTrue(catcher.unlimited)
        self.assertEqual((catcher.starter_pa, catcher.covered, catcher.percent, catcher.short), (489, 489, 100, 0))

    def test_a_capped_starter_covers_his_cap_and_leaves_the_rest_short(self):
        coverage = lineup_depth.cover({RHP: card(*NINE)}, {}, {RHP: 489}, {"c": 368})
        catcher = spot(coverage, RHP, "C")
        self.assertFalse(catcher.unlimited)
        self.assertEqual((catcher.starter_pa, catcher.percent, catcher.short), (368, 75, 121))
        self.assertEqual(coverage.left["c"], 0)

    def test_a_starter_on_both_cards_spreads_his_cap_over_both_spots(self):
        coverage = lineup_depth.cover(
            {LHP: card(*NINE), RHP: card(*NINE)}, {}, {LHP: 188, RHP: 489}, {"1b": 535}
        )
        # 535 of 677 asked: 79% of each card.
        self.assertEqual(spot(coverage, LHP, "1B").percent, 79)
        self.assertEqual(spot(coverage, RHP, "1B").percent, 79)
        self.assertEqual(spot(coverage, LHP, "1B").starter_pa + spot(coverage, RHP, "1B").starter_pa, 535)
        self.assertEqual(coverage.left["1b"], 0)

    def test_a_fill_in_gives_what_he_has_left_after_his_own_starts(self):
        lhp = card(*[("lang", "C") if position == "C" else (player, position) for player, position in NINE])
        coverage = lineup_depth.cover(
            {LHP: lhp, RHP: card(*NINE)},
            {RHP: {"C": ["lang"]}},
            {LHP: 188, RHP: 489},
            {"c": 368, "lang": 467},
        )
        catcher = spot(coverage, RHP, "C")
        self.assertEqual(catcher.fills, [("lang", 121)])
        self.assertEqual((catcher.covered, catcher.percent, catcher.short), (489, 100, 0))
        # Langeliers starts 188 against lefties and gives 121 against righties.
        self.assertEqual(coverage.left["lang"], 467 - 188 - 121)

    def test_fill_ins_give_in_order_until_the_spot_is_covered(self):
        coverage = lineup_depth.cover(
            {RHP: card(*NINE)}, {RHP: {"C": ["a", "b", "c2"]}}, {RHP: 489}, {"c": 300, "a": 100, "b": 500, "c2": 200}
        )
        catcher = spot(coverage, RHP, "C")
        self.assertEqual(catcher.fills, [("a", 100), ("b", 89), ("c2", 0)])
        self.assertEqual(catcher.percent, 100)
        self.assertEqual(coverage.left["b"], 411)

    def test_an_unlimited_fill_in_covers_whatever_is_left(self):
        coverage = lineup_depth.cover({RHP: card(*NINE)}, {RHP: {"SS": ["util"]}}, {RHP: 489}, {"ss": 436})
        self.assertEqual(spot(coverage, RHP, "SS").fills, [("util", 53)])
        self.assertEqual(spot(coverage, RHP, "SS").percent, 100)

    def test_a_fill_in_who_starts_on_the_same_card_gives_nothing(self):
        coverage = lineup_depth.cover({RHP: card(*NINE)}, {RHP: {"C": ["dh"]}}, {RHP: 489}, {"c": 300, "dh": 600})
        self.assertEqual(spot(coverage, RHP, "C").fills, [("dh", 0)])

    def test_an_empty_spot_has_nothing_covered(self):
        coverage = lineup_depth.cover({RHP: card(*NINE[:8])}, {}, {RHP: 489}, {})
        self.assertEqual([item.position for item in coverage.spots[RHP]], [position for _, position in NINE[:8]])

    def test_allotments_split_a_filled_spot_by_plate_appearances(self):
        coverage = lineup_depth.cover(
            {RHP: card(*NINE)}, {RHP: {"C": ["lang"]}}, {RHP: 489}, {"c": 368, "lang": 467}
        )
        allotments = coverage.allotments(RHP)
        self.assertEqual(set(allotments), {"C"})
        self.assertEqual(allotments["C"].shares, {"c": 368, "lang": 121})
        self.assertEqual(allotments["C"].rest, 0)


class TargetsTest(SimpleTestCase):
    def test_a_position_splits_its_season_by_hand_and_by_half(self):
        # 677 plate appearances a position, 81 of 162 games, 27% against lefties.
        self.assertEqual(lineup_depth.targets(81, 162, 0.27), {LHP: 91, RHP: 247})
        self.assertEqual(depth.position_plate_appearances(), 677)

    def test_a_half_budget_is_the_halfs_share_of_the_cap_in_the_first_half(self):
        self.assertEqual(lineup_depth.half_budget(368, 0, 1, 81, 162), 184)
        self.assertIsNone(lineup_depth.half_budget(None, 0, 1, 81, 162))

    def test_a_first_half_budget_never_passes_what_is_left_of_the_cap(self):
        self.assertEqual(lineup_depth.half_budget(368, 300, 1, 81, 162), 68)
        self.assertEqual(lineup_depth.half_budget(100, 100, 1, 81, 162), 0)

    def test_a_second_half_budget_is_what_is_left_of_the_cap(self):
        self.assertEqual(lineup_depth.half_budget(368, 200, 2, 81, 162), 168)
        self.assertEqual(lineup_depth.half_budget(368, 400, 2, 81, 162), 0)


class LeftShareTest(TestCase):
    def test_the_share_of_games_against_a_lefty_comes_from_the_card_seasons_starts(self):
        create_pitcher(None, "Lefty One", throws="L", stats={"g": 30, "gs": 30, "ip": "170.0"}, roster=False)
        create_pitcher(None, "Righty One", throws="R", stats={"g": 30, "gs": 30, "ip": "170.0"}, roster=False)
        create_pitcher(None, "Righty Two", throws="R", stats={"g": 30, "gs": 30, "ip": "170.0"}, roster=False)
        create_pitcher(None, "Righty Three", throws="R", stats={"g": 30, "gs": 30, "ip": "170.0"}, roster=False)
        self.assertEqual(lineup_depth.left_share(SEASON), 0.25)

    def test_with_no_starts_on_file_it_uses_the_league_share(self):
        self.assertEqual(lineup_depth.left_share(SEASON), lineup_depth.LEFT_SHARE)


class PlanFillTest(TestCase):
    """Fill-ins saved with the lineup cards, checked against the roster and the position."""

    @classmethod
    def setUpTestData(cls):
        create_season()
        cls.atl = models.Team.objects.get(abbreviation="ATL")
        cls.roster = Roster(cls.atl)

    def save(self, fills):
        plan = self.roster.file()
        plans.save_lineups(
            plan, lineup_vs_lhp=self.roster.lineup(), lineup_vs_rhp=self.roster.lineup(), lineup_fills=fills
        )
        plan.refresh_from_db()
        return plan

    def test_fill_ins_are_saved_by_card_and_position(self):
        utility = self.roster.bench[0]
        plan = self.save({RHP: {"2B": [utility]}})
        self.assertEqual(plan.lineup_fills, {RHP: {"2B": [utility.id]}})

    def test_a_fill_in_who_starts_on_that_card_is_refused(self):
        shortstop = self.roster.fielders[plans.LINEUP_POSITIONS.index("SS") - 1]
        with self.assertRaises(plans.PlanError) as raised:
            self.save({RHP: {"2B": [shortstop]}})
        self.assertIn(f"Fill-ins vs RHP: {shortstop.name} starts on this card, so he can't fill in at 2B.", raised.exception.errors)

    def test_a_pitcher_cannot_fill_in(self):
        with self.assertRaises(plans.PlanError) as raised:
            self.save({LHP: {"DH": [self.roster.starters[0]]}})
        self.assertIn(
            f"Fill-ins vs LHP: {self.roster.starters[0].name} is a pitcher; pitchers do not hit.", raised.exception.errors
        )

    def test_a_fill_in_has_to_be_able_to_play_the_position(self):
        utility = self.roster.bench[0]
        with self.assertRaises(plans.PlanError) as raised:
            self.save({RHP: {"C": [utility]}})
        self.assertTrue(any(error.startswith("Fill-ins vs RHP: ") and "C" in error for error in raised.exception.errors))

    def test_the_same_fill_in_twice_at_one_spot_is_refused(self):
        utility = self.roster.bench[0]
        with self.assertRaises(plans.PlanError) as raised:
            self.save({RHP: {"DH": [utility, utility]}})
        self.assertIn(f"Fill-ins vs RHP: {utility.name} is down twice at DH.", raised.exception.errors)

    def test_saving_lineups_without_fill_ins_keeps_the_ones_filed(self):
        utility = self.roster.bench[0]
        plan = self.save({RHP: {"DH": [utility]}})
        plans.save_lineups(plan, lineup_vs_lhp=self.roster.lineup(), lineup_vs_rhp=self.roster.lineup())
        plan.refresh_from_db()
        self.assertEqual(plan.lineup_fills, {RHP: {"DH": [utility.id]}})

    def test_the_plans_coverage_uses_the_half_and_the_caps(self):
        utility = self.roster.bench[0]
        designated = self.roster.hitters[-1]
        models.UsageCounter.objects.create(player=designated, season=SEASON, plate_appearances_cap=300)
        models.UsageCounter.objects.create(player=utility, season=SEASON, plate_appearances_cap=400)
        plan = self.save({RHP: {"DH": [utility]}})
        coverage = lineup_depth.describe(plan)
        games = len(plans.half_games(self.atl, SEASON, 1))
        season_games = games + len(plans.half_games(self.atl, SEASON, 2))
        expected = lineup_depth.targets(games, season_games, lineup_depth.left_share(SEASON))
        self.assertEqual(coverage.targets, expected)
        self.assertEqual(coverage.budgets[designated.id], lineup_depth.half_budget(300, 0, 1, games, season_games))
        rhp_designated = spot(coverage, RHP, "DH")
        self.assertEqual(rhp_designated.fills[0][0], utility.id)
        self.assertGreater(rhp_designated.fills[0][1], 0)
        self.assertEqual(CARD_SEASON, SEASON - 1)
