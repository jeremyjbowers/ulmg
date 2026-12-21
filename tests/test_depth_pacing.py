# ABOUTME: The computer manager following the depth chart: position starts paced to each hitter's PA share, planned starts in the rotation, and planned bullpen innings.
# ABOUTME: Pacing runs on whole seasons of lineups; the plan, rotation and reliever tests use a real generated schedule.

from collections import Counter

from django.test import SimpleTestCase, TestCase

from tests.plan_fixtures import SEASON, Roster, create_pitcher, create_season
from ulmg import computer_manager, depth, depth_pacing, lineup_depth, models, plans, sim_game


def card(**positions):
    """A lineup card as stored entries, in the order given."""
    return [{"player": player, "position": position} for position, player in positions.items()]


def full_card(**changes):
    positions = {position: f"{position}-regular" for position in plans.LINEUP_POSITIONS}
    positions.update(changes)
    return [{"player": positions[position], "position": position} for position in plans.LINEUP_POSITIONS]


def play_season(pacer, cards, available=lambda player, position: True):
    """Set a lineup each day from the day's card, as the computer does. Returns the starts by (player, position)."""
    starts = Counter()
    for stored in cards:
        lineup = pacer.choose(stored, available)
        players = [entry["player"] for entry in lineup]
        assert len(set(players)) == len(players), lineup
        assert [entry["position"] for entry in lineup] == [entry["position"] for entry in stored]
        pacer.record(lineup)
        for entry in lineup:
            starts[(entry["player"], entry["position"])] += 1
    return starts


class LineupPacerTest(SimpleTestCase):
    def test_a_position_split_by_plate_appearances_splits_its_starts_the_same_way(self):
        pacer = depth_pacing.LineupPacer({"SS": depth.Allotment(shares={"seager": 236, "griffin": 441}, rest=0)})
        starts = play_season(pacer, [full_card(SS="griffin")] * 162)
        # 236 of 677 plate appearances is 56.5 of 162 starts.
        self.assertIn(starts[("seager", "SS")], (56, 57))
        self.assertEqual(starts[("seager", "SS")] + starts[("griffin", "SS")], 162)

    def test_seager_splits_his_plate_appearances_between_second_and_short(self):
        pacer = depth_pacing.LineupPacer(
            {
                "2B": depth.Allotment(shares={"seager": 200}, rest=477),
                "SS": depth.Allotment(shares={"seager": 236}, rest=441),
            }
        )
        starts = play_season(pacer, [full_card(**{"2B": "wetherholt", "SS": "griffin"})] * 162)
        # 200 and 236 of 677: 47.9 and 56.5 starts. The cards' starters take the rest.
        self.assertIn(starts[("seager", "2B")], (47, 48, 49))
        self.assertIn(starts[("seager", "SS")], (56, 57))
        self.assertEqual(starts[("wetherholt", "2B")], 162 - starts[("seager", "2B")])
        self.assertEqual(starts[("griffin", "SS")], 162 - starts[("seager", "SS")])

    def test_the_days_lineup_card_decides_which_days_a_platoon_shares(self):
        pacer = depth_pacing.LineupPacer({"LF": depth.Allotment(shares={"lefty": 340, "righty": 337}, rest=0)})
        days = []
        for day in range(162):
            vs_left = day % 3 == 0
            days.append(full_card(LF="righty" if vs_left else "lefty"))
        starts = Counter()
        left_days_for_righty = 0
        for stored in days:
            lineup = pacer.choose(stored, lambda player, position: True)
            pacer.record(lineup)
            left_field = lineup[plans.LINEUP_POSITIONS.index("LF")]["player"]
            starts[left_field] += 1
            if stored[plans.LINEUP_POSITIONS.index("LF")]["player"] == "righty" and left_field == "righty":
                left_days_for_righty += 1
        self.assertIn(starts["lefty"], (80, 81, 82))
        # A left-hander starts 54 days. The right-handed bat gets every one of them.
        self.assertEqual(left_days_for_righty, 54)

    def test_a_player_who_cannot_start_today_gives_way_to_the_next_one_filed(self):
        pacer = depth_pacing.LineupPacer({"SS": depth.Allotment(shares={"seager": 600, "griffin": 77}, rest=0)})
        lineup = pacer.choose(full_card(SS="seager"), lambda player, position: player != "seager")
        self.assertEqual(lineup[plans.LINEUP_POSITIONS.index("SS")]["player"], "griffin")

    def test_a_card_starter_moved_to_another_position_leaves_his_spot_to_the_player_he_displaced(self):
        pacer = depth_pacing.LineupPacer({"SS": depth.Allotment(shares={"seager": 677}, rest=0)})
        lineup = pacer.choose(full_card(SS="griffin", DH="seager"), lambda player, position: True)
        by_position = {entry["position"]: entry["player"] for entry in lineup}
        self.assertEqual(by_position["SS"], "seager")
        self.assertEqual(by_position["DH"], "griffin")

    def test_with_nothing_filed_the_card_plays(self):
        pacer = depth_pacing.LineupPacer({})
        stored = full_card()
        self.assertFalse(pacer)
        self.assertEqual(pacer.choose(stored, lambda player, position: True), stored)

    def test_starts_already_made_count_toward_the_split(self):
        pacer = depth_pacing.LineupPacer(
            {"SS": depth.Allotment(shares={"seager": 338, "griffin": 339}, rest=0)},
            counts={("seager", "SS"): 10},
        )
        lineup = pacer.choose(full_card(SS="seager"), lambda player, position: True)
        self.assertEqual(lineup[plans.LINEUP_POSITIONS.index("SS")]["player"], "griffin")

    def test_a_player_already_starting_is_not_written_into_a_second_spot(self):
        pacer = depth_pacing.LineupPacer(
            {
                "3B": depth.Allotment(shares={"stott": 400, "mayo": 277}, rest=0),
                "2B": depth.Allotment(shares={"stott": 677}, rest=0),
            },
            counts={("mayo", "3B"): 4, ("stott", "2B"): 4},
        )
        lineup = pacer.choose(
            full_card(**{"2B": "stott", "3B": "mayo"}),
            lambda player, position: player != "mayo",
        )
        by_position = {entry["position"]: entry["player"] for entry in lineup}
        players = [entry["player"] for entry in lineup]
        self.assertEqual(by_position["3B"], "stott")
        self.assertEqual(players.count("stott"), 1)
        self.assertIsNone(by_position["2B"])
        self.assertNotIn("mayo", players)

    def test_a_depth_chart_beats_a_better_glove(self):
        chosen = depth_pacing.pick_replacement(
            "3B",
            chart=["charted"],
            candidates=["glove", "charted"],
            used=set(),
            available=lambda player, position: True,
            defense=lambda player, position: 9.0 if player == "glove" else 0.0,
        )
        self.assertEqual(chosen, "charted")

    def test_without_a_depth_chart_the_best_glove_starts(self):
        chosen = depth_pacing.pick_replacement(
            "3B",
            chart=None,
            candidates=["earlier", "glove"],
            used=set(),
            available=lambda player, position: True,
            defense=lambda player, position: None if player == "earlier" else 4.0,
        )
        self.assertEqual(chosen, "glove")

    def test_a_used_up_depth_chart_keeps_candidate_order(self):
        chosen = depth_pacing.pick_replacement(
            "3B",
            chart=["used", "capped"],
            candidates=["earlier", "glove"],
            used={"used"},
            available=lambda player, position: player != "capped",
            defense=lambda player, position: 9.0 if player == "glove" else 0.0,
        )
        self.assertEqual(chosen, "earlier")

    def test_someone_already_in_the_lineup_is_not_the_replacement(self):
        chosen = depth_pacing.pick_replacement(
            "3B",
            chart=None,
            candidates=["stott", "other"],
            used={"stott"},
            available=lambda player, position: True,
            defense=lambda player, position: 8.0 if player == "stott" else 1.0,
        )
        self.assertEqual(chosen, "other")


class PlanPacingTest(TestCase):
    """The plan's game sheets read the cards' fill-ins, and a played game's lineup counts."""

    @classmethod
    def setUpTestData(cls):
        create_season()
        cls.atl = models.Team.objects.get(abbreviation="ATL")
        cls.roster = Roster(cls.atl)

    def test_the_schedule_shows_a_fill_in_starting_his_share_at_short(self):
        plan = self.roster.file()
        shortstop = self.roster.fielders[plans.LINEUP_POSITIONS.index("SS") - 1]
        utility = self.roster.bench[0]
        models.UsageCounter.objects.create(player=shortstop, season=SEASON, plate_appearances_cap=300)
        plans.save_lineups(
            plan,
            lineup_vs_lhp=self.roster.lineup(),
            lineup_vs_rhp=self.roster.lineup(),
            lineup_fills={lineup_depth.VS_RHP: {"SS": [utility]}},
        )
        plan.refresh_from_db()
        shares = lineup_depth.describe(plan).allotments(lineup_depth.VS_RHP)["SS"].shares
        rows = plans.plan_rows(plan)
        at_short = Counter()
        for row in rows:
            for player, position in row["side"]["lineup"]:
                if position == "SS":
                    at_short[player.id] += 1
        games = len(rows)
        # Nobody else has a rotation, so every game is against a right-hander.
        expected = games * shares[utility.id] / (shares[utility.id] + shares[shortstop.id])
        self.assertAlmostEqual(at_short[utility.id], expected, delta=1)
        self.assertEqual(at_short[utility.id] + at_short[shortstop.id], games)
        paced = [row for row in rows if row["side"]["lineup_paced"]]
        self.assertEqual(len(paced), at_short[utility.id])

    def test_without_fill_ins_the_card_plays(self):
        plan = self.roster.file()
        self.assertFalse(depth_pacing.lineup_pacer(self.atl, SEASON, 1, lineup_depth.VS_RHP))
        rows = plans.plan_rows(plan)
        self.assertFalse(any(row["side"]["lineup_paced"] for row in rows))

    def start_event(self, game, side, lineup, opposing_starter):
        log, _ = models.GameLog.objects.get_or_create(game=game)
        other = models.GameEvent.AWAY if side == models.GameEvent.HOME else models.GameEvent.HOME
        models.GameEvent.objects.create(
            log=log,
            sequence=1,
            kind=models.GameEvent.START,
            payload={"lineups": {side: lineup}, "starters": {other: opposing_starter.id}},
        )

    def test_a_played_games_lineup_counts_toward_the_split(self):
        game = plans.half_games(self.atl, SEASON, 1)[1]
        side = models.GameEvent.HOME if game.series.home_team_id == self.atl.id else models.GameEvent.AWAY
        utility = self.roster.bench[0]
        self.start_event(game, side, [{"player": utility.id, "position": "SS"}], self.roster.starters[0])
        self.assertEqual(depth_pacing.position_starts(self.atl, SEASON), Counter({(utility.id, "SS"): 1}))

    def test_starts_count_by_the_opposing_starters_hand_and_the_half(self):
        game = plans.half_games(self.atl, SEASON, 1)[1]
        side = models.GameEvent.HOME if game.series.home_team_id == self.atl.id else models.GameEvent.AWAY
        utility = self.roster.bench[0]
        lefty = create_pitcher(None, "Visiting Lefty", throws="L", roster=False)
        self.start_event(game, side, [{"player": utility.id, "position": "SS"}], lefty)
        counted = Counter({(utility.id, "SS"): 1})
        self.assertEqual(depth_pacing.position_starts(self.atl, SEASON, half=1, hand=lineup_depth.VS_LHP), counted)
        self.assertEqual(depth_pacing.position_starts(self.atl, SEASON, half=1, hand=lineup_depth.VS_RHP), Counter())
        self.assertEqual(depth_pacing.position_starts(self.atl, SEASON, half=2, hand=lineup_depth.VS_LHP), Counter())


class PlannedStartsTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        create_season()
        cls.atl = models.Team.objects.get(abbreviation="ATL")
        cls.roster = Roster(cls.atl)

    def test_a_starter_with_planned_starts_passes_his_turn_once_he_has_them(self):
        ace, fifth = self.roster.starters[0], self.roster.starters[4]
        depth.add_player(depth.ensure(self.atl, SEASON), fifth, depth.STARTS, 3, False)
        plan = self.roster.file()
        starts = Counter(starter.id for starter in plans.starters(plan).values() if starter is not None)
        self.assertEqual(starts[fifth.id], 3)
        self.assertGreater(starts[ace.id], 3)
        games = len(plans.half_games(self.atl, SEASON, 1))
        self.assertEqual(sum(starts.values()), games)


class StubPlay:
    def __init__(self, relief_plan):
        self.plan = relief_plan

    def relief_plan(self, side):
        return self.plan


class PlannedBullpenInningsTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        create_season()
        cls.atl = models.Team.objects.get(abbreviation="ATL")
        cls.roster = Roster(cls.atl)

    def throw(self, pitcher, outs, day=1, started=False):
        game = plans.half_games(self.atl, SEASON, 1)[day]
        models.UsageAppearance.objects.create(player=pitcher, game=game, outs=outs, started=started)

    def test_a_reliever_past_his_planned_innings_is_passed_over_while_another_arm_is_free(self):
        setup, middle = self.roster.relievers
        depth.add_player(depth.ensure(self.atl, SEASON), setup, depth.BULLPEN, 2, False)
        self.throw(setup, 6)
        self.throw(setup, 9, day=2, started=True)
        relief = depth_pacing.ReliefPlan(self.atl, SEASON)
        self.assertEqual(relief.thrown[setup.id], 6)
        self.assertEqual(relief.problem(setup), f"{setup.name} has thrown his 2 planned bullpen innings.")
        self.assertIsNone(relief.problem(middle))

        groups = {computer_manager.SIRP: [setup, middle], computer_manager.MIRP: []}
        choice = sim_game.planned_reliever(
            StubPlay(relief), "home", computer_manager.reliever, computer_manager.SIRP, groups, lambda p: None
        )
        self.assertEqual(choice.player, middle)
        self.assertEqual(choice.skipped, [(setup, relief.problem(setup))])

    def test_with_no_other_arm_he_still_pitches(self):
        setup = self.roster.relievers[0]
        depth.add_player(depth.ensure(self.atl, SEASON), setup, depth.BULLPEN, 1, False)
        self.throw(setup, 3)
        relief = depth_pacing.ReliefPlan(self.atl, SEASON)
        groups = {computer_manager.SIRP: [setup]}
        choice = sim_game.planned_reliever(
            StubPlay(relief), "home", computer_manager.reliever, computer_manager.SIRP, groups, lambda p: None
        )
        self.assertEqual(choice.player, setup)
