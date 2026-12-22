# ABOUTME: Tests for half plans in ulmg.plans: starter auto-fill, spot starts, lineups and opened games.
# ABOUTME: Uses a real generated schedule, real rosters and cards, and the usage ledger in the test database.

from django.contrib.auth.models import User
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext

from ulmg import computer_manager, models, plans, schedule, usage
from tests.plan_fixtures import (
    CARD_SEASON,
    SEASON,
    Roster,
    create_hitter,
    create_pitcher,
    create_season,
)


def team(abbreviation):
    return models.Team.objects.get(abbreviation=abbreviation)


def game_on(team_obj, day):
    return next(g for g in schedule.team_games(team_obj, SEASON) if g.day == day)


def opponent_on(team_obj, day):
    game = game_on(team_obj, day)
    if game.series.home_team_id == team_obj.id:
        return game.series.road_team
    return game.series.home_team


def side(game, team_obj):
    sheet = plans.game_sheet(game)
    return sheet["home"] if game.series.home_team_id == team_obj.id else sheet["road"]


def slot_of(day):
    for slot in models.ScheduleSlot.objects.filter(season=SEASON):
        if slot.first_day <= day <= slot.last_day:
            return slot
    raise AssertionError(f"No slot holds day {day}")


@override_settings(CURRENT_SEASON=SEASON, CURRENT_SEASON_TYPE="midseason", TEAM_SEASON_HALF="1h")
class PlanTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        create_season()
        cls.atl = team("ATL")
        cls.roster = Roster(cls.atl)


class RotationAutoFillTestCase(PlanTestCase):
    def test_five_man_rotation_gives_the_first_starter_games_1_6_11(self):
        plan = self.roster.file()
        starters = plans.starters(plan)
        self.assertEqual(sorted(starters), list(range(1, 82)))
        first = self.roster.starters[0]
        self.assertEqual([d for d, p in sorted(starters.items()) if p == first][:3], [1, 6, 11])
        for day, pitcher in starters.items():
            self.assertEqual(pitcher, self.roster.starters[(day - 1) % 5], msg=f"day {day}")

    def test_second_half_days_are_82_through_162(self):
        with self.settings(TEAM_SEASON_HALF="2h"):
            plan = self.roster.file(half=2)
        starters = plans.starters(plan)
        self.assertEqual(sorted(starters), list(range(82, 163)))
        self.assertEqual(starters[82], self.roster.starters[0])
        self.assertEqual(starters[87], self.roster.starters[0])

    def test_auto_fill_leaves_a_capped_starters_later_slots_blank(self):
        # Two card-season starts and ten innings: a starts cap of two.
        capped = create_pitcher(self.atl, "ATL Capped", stats={"g": 2, "gs": 2, "ip": "10.0"})
        rotation = list(self.roster.starters[:4])
        rotation.insert(1, capped)
        plan = self.roster.file(rotation=rotation)
        starters = plans.starters(plan)
        self.assertEqual(starters[2], capped)
        self.assertEqual(starters[7], capped)
        games = plans.half_games(self.atl, SEASON, 1)
        # Day 12 is his third slot, and he is out of starts.
        # A road day stays blank and the next slots keep their own pitchers.
        # A home day takes the next legal arm, and the cycle continues from him.
        if games[12].series.home_team_id == self.atl.id:
            self.assertIsNotNone(starters[12])
            self.assertNotEqual(starters[12], capped)
        else:
            self.assertIsNone(starters[12])
            self.assertIsNone(starters[17])
            self.assertEqual(starters[13], rotation[2])
            self.assertEqual(starters[14], rotation[3])
            self.assertEqual(starters[15], rotation[4])
            self.assertEqual(starters[16], rotation[0])
        self.assertEqual(starters[3], rotation[2])
        self.assertEqual(list(starters.values()).count(capped), 2)

    def test_save_rejected_when_a_day_has_no_legal_starter(self):
        # Three starters cannot cover a four-game series inside series rest.
        with self.assertRaises(plans.PlanError) as raised:
            self.roster.file(rotation=self.roster.starters[:3])
        message = str(raised.exception)
        self.assertIn("No legal starter for home days", message)
        games = plans.half_games(self.atl, SEASON, 1)
        self.assertTrue(raised.exception.days)
        self.assertTrue(
            all(games[day].series.home_team_id == self.atl.id for day in raised.exception.days)
        )
        self.assertFalse(models.HalfPlanDay.objects.filter(auto_starter__isnull=False).exists())

    def test_saving_sets_swingman_designations(self):
        self.roster.file()
        swingman = usage.counter_for(self.roster.swingman, SEASON)
        self.assertTrue(swingman.confined_to_relief)
        starter = usage.counter_for(self.roster.starters[0], SEASON)
        self.assertFalse(starter.confined_to_relief)

        rotation = self.roster.starters[:4] + [self.roster.swingman]
        self.roster.file(rotation=rotation)
        swingman.refresh_from_db()
        self.assertFalse(swingman.confined_to_relief)

    def test_saves_when_a_card_is_missing(self):
        uncarded = create_hitter(self.atl, "ATL Uncarded", card=False)
        hitters = self.roster.hitters[:-1] + [uncarded]
        plan = self.roster.file(lineup_vs_rhp=self.roster.lineup(hitters))
        self.assertEqual(plan.lineup_vs_rhp[-1], {"player": uncarded.id, "position": "DH"})


class SpotStartTestCase(PlanTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.plan = cls.roster.file()
        cls.first = cls.roster.starters[0]

    def test_spot_start_accepted_and_marked(self):
        spot = create_pitcher(self.atl, "ATL Spot Starter")
        plans.save_day(self.plan, 20, starter=spot)
        row = self.plan.days.get(day=20)
        self.assertEqual(row.manual_starter, spot)
        self.assertIsNotNone(row.auto_starter)
        self.assertEqual(plans.starters(self.plan)[20], spot)

    def test_a_pure_reliever_cannot_spot_start(self):
        with self.assertRaises(plans.PlanError) as raised:
            plans.save_day(self.plan, 20, starter=self.roster.relievers[1])
        self.assertIn("cap is 0 starts", str(raised.exception))

    def test_spot_start_rejected_for_in_series_rest(self):
        slot = slot_of(1)
        self.assertGreaterEqual(slot.length, 3)
        with self.assertRaises(plans.PlanError) as raised:
            plans.save_day(self.plan, 3, starter=self.first)
        self.assertIn("rest", str(raised.exception))
        self.assertIsNone(self.plan.days.get(day=3).manual_starter)

    def test_spot_start_allowed_the_day_after_a_series_ends(self):
        last_day = slot_of(1).last_day
        closer_of_series = plans.starters(self.plan)[last_day]
        plans.save_day(self.plan, last_day + 1, starter=closer_of_series)
        starters = plans.starters(self.plan)
        self.assertEqual(starters[last_day], closer_of_series)
        self.assertEqual(starters[last_day + 1], closer_of_series)

    def test_spot_start_rejected_for_the_start_cap(self):
        capped = create_pitcher(self.atl, "ATL Capped", stats={"g": 2, "gs": 2, "ip": "10.0"})
        plans.save_day(self.plan, 20, starter=capped)
        plans.save_day(self.plan, 40, starter=capped)
        with self.assertRaises(plans.PlanError) as raised:
            plans.save_day(self.plan, 60, starter=capped)
        self.assertIn("cap is 2 starts", str(raised.exception))

    def test_spot_start_rejected_for_a_pitcher_off_the_30_man(self):
        minor = create_pitcher(self.atl, "ATL Minor Leaguer", roster=False)
        with self.assertRaises(plans.PlanError) as raised:
            plans.save_day(self.plan, 20, starter=minor)
        self.assertIn("30-man", str(raised.exception))

    def test_spot_start_for_a_bullpen_only_swingman_ends_his_relief_designation(self):
        swingman = self.roster.swingman
        self.assertTrue(usage.counter_for(swingman, SEASON).confined_to_relief)
        warnings = plans.save_day(self.plan, 20, starter=swingman)
        self.assertEqual(len(warnings), 1)
        self.assertIn("ends his relief-only designation", warnings[0])
        self.assertFalse(usage.counter_for(swingman, SEASON).confined_to_relief)

    def test_manual_edits_survive_a_refill(self):
        # starters[3] has no auto start in days 25-28; day 26 is legal for him.
        spot = self.roster.starters[3]
        day = 26
        self.assertEqual(slot_of(day).first_day, 25)
        plans.save_day(self.plan, day, starter=spot)
        reordered = list(reversed(self.roster.starters))
        self.roster.file(rotation=reordered)
        self.plan.refresh_from_db()
        starters = plans.starters(self.plan)
        self.assertEqual(starters[day], spot)
        self.assertTrue(self.plan.days.get(day=day).manual_starter_id)
        # Auto days follow the new order and move around the manual start.
        self.assertEqual(starters[1], reordered[0])
        self.assertEqual(starters[2], reordered[1])
        self.assertEqual(reordered[1], spot)
        self.assertNotEqual(starters[27], spot)

    def test_clearing_a_spot_start_returns_the_day_to_auto_fill(self):
        plans.save_day(self.plan, 20, starter=create_pitcher(self.atl, "ATL Spot Starter"))
        plans.save_day(self.plan, 20, starter=None)
        self.assertEqual(plans.starters(self.plan)[20], self.roster.starters[(20 - 1) % 5])

    def test_clearing_starters_blanks_open_road_days_until_the_rotation_is_pushed(self):
        plan = self.plan
        games = plans.half_games(self.atl, SEASON, 1)
        away = [day for day, game in sorted(games.items()) if game.series.home_team_id != self.atl.id]
        home = [day for day, game in sorted(games.items()) if game.series.home_team_id == self.atl.id]
        lineup = [{"player": self.roster.catcher.id, "position": "C"}]
        plans.open_game(game_on(self.atl, 1))
        kept = plans.starters(plan)[1]
        road_day = away[0] if away[0] != 1 else away[1]
        road = plan.days.get(day=road_day)
        road.manual_lineup = lineup
        road.save(update_fields=["manual_lineup"])

        plans.clear_starters(plan)
        plan.refresh_from_db()
        self.assertEqual(plan.rotation, [p.id for p in self.roster.starters])
        starters = plans.starters(plan)
        self.assertEqual(starters[1], kept)
        for day in away:
            if day == 1:
                continue
            self.assertIsNone(starters[day], day)
        for day in home:
            if day == 1:
                continue
            self.assertIsNotNone(starters[day], day)
            self.assertFalse(plan.days.get(day=day).blank_starter)
        cleared = plan.days.get(day=road_day)
        self.assertTrue(cleared.blank_starter)
        self.assertIsNone(cleared.manual_starter)
        self.assertIsNone(cleared.auto_starter)
        self.assertEqual(cleared.manual_lineup, lineup)
        self.assertFalse(plan.days.get(day=1).blank_starter)

        open_away = [day for day in away if day != 1]
        spot_day, later = open_away[0], open_away[1]
        spot = create_pitcher(self.atl, "ATL Road Spot")
        plans.assign_starters(plan, {spot_day: spot})
        starters = plans.starters(plan)
        self.assertEqual(starters[spot_day], spot)
        self.assertIsNone(starters[later])
        self.assertFalse(plan.days.get(day=spot_day).blank_starter)
        self.assertTrue(plan.days.get(day=later).blank_starter)

        plans.push_rotation(plan, list(self.roster.starters))
        starters = plans.starters(plan)
        self.assertEqual(starters[spot_day], spot)
        self.assertIsNotNone(starters[later])
        self.assertFalse(plan.days.get(day=later).blank_starter)


class LineupTestCase(PlanTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.day = 1
        cls.opponent = opponent_on(cls.atl, cls.day)
        cls.opponent_roster = Roster(cls.opponent, throws=("L", "R", "R", "R", "R"))
        cls.opponent_plan = cls.opponent_roster.file()
        bench = cls.roster.bench[0]
        cls.vs_lhp = cls.roster.lineup(cls.roster.hitters[:-1] + [bench])
        cls.vs_rhp = cls.roster.lineup()
        cls.plan = cls.roster.file(lineup_vs_lhp=cls.vs_lhp, lineup_vs_rhp=cls.vs_rhp)
        cls.game = game_on(cls.atl, cls.day)

    def lineup_ids(self, entries):
        return [(e["player"].id, e["position"]) for e in entries]

    def sheet_ids(self):
        return [(p.id, position) for p, position in side(self.game, self.atl)["lineup"]]

    def test_lineup_follows_the_opponent_starters_hand_and_flips(self):
        self.assertEqual(side(self.game, self.opponent)["starter"].throws, "L")
        self.assertEqual(side(self.game, self.atl)["vs"], "L")
        self.assertEqual(self.sheet_ids(), self.lineup_ids(self.vs_lhp))

        # The opponent re-orders his rotation; day 1 now goes to a right-hander.
        starters = self.opponent_roster.starters
        self.opponent_roster.file(rotation=starters[1:] + starters[:1])
        self.assertEqual(side(self.game, self.opponent)["starter"].throws, "R")
        self.assertEqual(side(self.game, self.atl)["vs"], "R")
        self.assertEqual(self.sheet_ids(), self.lineup_ids(self.vs_rhp))

    def test_a_reverse_starter_gets_the_other_arms_lineup(self):
        # The day-1 left-hander's card is much tougher on right-handed batters.
        lefty = side(self.game, self.opponent)["starter"]
        self.assertEqual(lefty.throws, "L")
        league = dict(
            k=0.22, bb=0.08, hbp=0.01, single=0.14, double=0.045, triple=0.004, hr=0.03, bip_out=0.471
        )
        models.LeaguePlatoonLine.objects.create(
            season=CARD_SEASON, cells={cell: dict(league, pa=5000) for cell in ("LvL", "LvR", "RvL", "RvR")}
        )
        card = models.Card.objects.get(player=lefty, season=CARD_SEASON)
        card.pitcher_rates_vs_lhh = dict(card.pitcher_rates)
        card.pitcher_rates_vs_rhh = dict(card.pitcher_rates, h=0.14, hr=0.015)
        card.save()
        sheet = side(self.game, self.atl)
        self.assertEqual(sheet["opponent_starter"], lefty)
        self.assertEqual(sheet["vs"], "R")
        self.assertEqual(self.sheet_ids(), self.lineup_ids(self.vs_rhp))

        # A lineup filed for the day still plays.
        custom = self.roster.lineup()
        custom[8] = {"order": 9, "player": self.roster.bench[1], "position": "DH"}
        plans.save_day(self.plan, self.day, lineup=custom)
        self.assertEqual(self.sheet_ids(), self.lineup_ids(custom))

    def test_lineup_override_kept_through_a_flip(self):
        custom = self.roster.lineup()
        custom[8] = {"order": 9, "player": self.roster.bench[1], "position": "DH"}
        plans.save_day(self.plan, self.day, lineup=custom)
        self.assertEqual(self.sheet_ids(), self.lineup_ids(custom))
        self.assertTrue(side(self.game, self.atl)["lineup_manual"])

        starters = self.opponent_roster.starters
        self.opponent_roster.file(rotation=starters[1:] + starters[:1])
        self.assertEqual(side(self.game, self.atl)["vs"], "R")
        self.assertEqual(self.sheet_ids(), self.lineup_ids(custom))

    def test_lineup_against_a_team_without_a_plan_uses_the_vs_rhp_card(self):
        other_day = next(
            d for d in range(2, 82) if opponent_on(self.atl, d) != self.opponent
        )
        sheet = side(game_on(self.atl, other_day), self.atl)
        self.assertEqual(sheet["vs"], "R")
        self.assertIsNone(sheet["opponent_starter"])

    def test_clearing_one_lineup_card_leaves_the_other(self):
        rhp = list(self.plan.lineup_vs_rhp)
        plans.clear_lineup(self.plan, "vs_lhp")
        self.plan.refresh_from_db()
        self.assertEqual(self.plan.lineup_vs_lhp, [])
        self.assertEqual(self.plan.lineup_vs_rhp, rhp)
        self.assertEqual(self.plan.starter_hook, models.HalfPlan.NORMAL_HOOK)

    def test_an_unknown_lineup_card_is_refused(self):
        with self.assertRaises(plans.PlanError) as raised:
            plans.clear_lineup(self.plan, "bench")
        self.assertIn("Choose the lineup vs LHP or the lineup vs RHP.", str(raised.exception))
        self.plan.refresh_from_db()
        self.assertEqual(len(self.plan.lineup_vs_lhp), 9)
        self.assertEqual(len(self.plan.lineup_vs_rhp), 9)

    def test_a_closed_half_lineup_cannot_be_cleared(self):
        with self.settings(TEAM_SEASON_HALF="2h"):
            plan = self.roster.file(half=2, lineup_vs_lhp=self.vs_lhp, lineup_vs_rhp=self.vs_rhp)
        with self.assertRaises(plans.PlanError) as raised:
            plans.clear_lineup(plan, "vs_rhp")
        self.assertIn("opens after the trade break", str(raised.exception))
        plan.refresh_from_db()
        self.assertEqual(len(plan.lineup_vs_rhp), 9)


class LineupValidationTestCase(PlanTestCase):
    def assertRejected(self, lineup, text):
        with self.assertRaises(plans.PlanError) as raised:
            self.roster.file(lineup_vs_rhp=lineup)
        self.assertIn(text, str(raised.exception))
        self.assertFalse(models.HalfPlan.objects.filter(team=self.atl).exclude(lineup_vs_rhp=[]).exists())

    def test_duplicate_batting_order_slot_rejected(self):
        lineup = self.roster.lineup()
        lineup[4]["order"] = 3
        self.assertRejected(lineup, "Batting order 3 is used twice")

    def test_pitcher_in_the_order_rejected(self):
        lineup = self.roster.lineup()
        lineup[8]["player"] = self.roster.starters[0]
        self.assertRejected(lineup, "is a pitcher; pitchers do not hit")

    def test_a_two_way_player_can_be_the_dh_and_in_the_rotation(self):
        two_way = self.roster.starters[0]
        two_way.position = models.Player.PITCHER_DH
        two_way.save()
        lineup = self.roster.lineup()
        lineup[8]["player"] = two_way
        plan = self.roster.file(lineup_vs_lhp=lineup, lineup_vs_rhp=lineup)
        self.assertEqual(plan.rotation[0], two_way.id)
        self.assertEqual(plan.lineup_vs_rhp[8]["player"], two_way.id)
        self.assertEqual(plan.lineup_vs_rhp[8]["position"], "DH")

    def test_player_not_on_the_30_man_rejected(self):
        minor = create_hitter(self.atl, "ATL Minor Leaguer", roster=False)
        lineup = self.roster.lineup()
        lineup[8]["player"] = minor
        self.assertRejected(lineup, "ATL Minor Leaguer is not on ATL's 30-man")

    def test_another_teams_player_rejected(self):
        stranger = create_hitter(team("CAR"), "CAR Hitter")
        lineup = self.roster.lineup()
        lineup[8]["player"] = stranger
        self.assertRejected(lineup, "CAR Hitter is not on ATL's 30-man")

    def test_a_lefty_cannot_be_filed_at_short(self):
        shortstop = next(player for player in self.roster.fielders if player.name.endswith("SS"))
        shortstop.throws = "L"
        shortstop.save()
        self.assertRejected(self.roster.lineup(), f"{shortstop.name} throws left and cannot play SS")

    def test_a_first_baseman_cannot_be_filed_where_he_did_not_play(self):
        lineup = self.roster.lineup()
        first = next(player for player in self.roster.fielders if player.name.endswith("1B"))
        third = next(player for player in self.roster.fielders if player.name.endswith("3B"))
        for entry in lineup:
            if entry["player"] == first:
                entry["player"] = third
            elif entry["player"] == third:
                entry["player"] = first
        self.assertRejected(lineup, f"{first.name} cannot play 3B")

    def test_non_catcher_at_c_rejected(self):
        lineup = self.roster.lineup()
        lineup[0]["player"], lineup[1]["player"] = lineup[1]["player"], lineup[0]["player"]
        self.assertRejected(lineup, f"has no catcher rating for {SEASON - 1}")

    def test_duplicate_position_and_short_lineup_rejected(self):
        lineup = self.roster.lineup()
        lineup[8]["position"] = "LF"
        self.assertRejected(lineup, "LF is filed twice")
        self.assertRejected(self.roster.lineup()[:8], "nine batters")

    def test_lineup_override_follows_the_same_rules(self):
        plan = self.roster.file()
        lineup = self.roster.lineup()
        lineup[8]["player"] = self.roster.relievers[0]
        with self.assertRaises(plans.PlanError) as raised:
            plans.save_day(plan, 10, lineup=lineup)
        self.assertIn("pitchers do not hit", str(raised.exception))
        self.assertIsNone(plan.days.get(day=10).manual_lineup)

    def test_bench_and_bullpen_rules(self):
        with self.assertRaises(plans.PlanError) as raised:
            self.roster.file(bench=[self.roster.relievers[0]], sirp=[self.roster.relievers[0]])
        message = str(raised.exception)
        self.assertIn("The bench is for non-pitchers", message)
        self.assertIn("is in the bullpen twice", message)


class SecondHalfTestCase(PlanTestCase):
    def test_second_half_plan_locked_until_2h(self):
        with self.assertRaises(plans.PlanError) as raised:
            self.roster.file(half=2)
        self.assertIn("opens after the trade break", str(raised.exception))
        self.assertFalse(models.HalfPlanDay.objects.exists())
        self.assertFalse(plans.is_open(2))
        with self.settings(TEAM_SEASON_HALF="2h"):
            self.assertTrue(plans.is_open(2))
            self.roster.file(half=2)
        self.assertEqual(models.HalfPlanDay.objects.filter(plan__half=2).count(), 81)


class OpenedGameTestCase(PlanTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.plan = cls.roster.file()
        cls.game = game_on(cls.atl, 1)

    def test_an_opened_game_ignores_later_plan_edits(self):
        opened = plans.open_game(self.game)
        self.game.refresh_from_db()
        self.assertIsNotNone(self.game.opened_at)
        before = side(self.game, self.atl)
        self.assertEqual(before["starter"], self.roster.starters[0])

        reordered = list(reversed(self.roster.starters))
        new_lineup = self.roster.lineup(self.roster.hitters[:-1] + [self.roster.bench[0]])
        self.roster.file(rotation=reordered, lineup_vs_rhp=new_lineup, lineup_vs_lhp=new_lineup)

        after = side(self.game, self.atl)
        self.assertEqual(after["starter"], self.roster.starters[0])
        self.assertEqual(after["lineup"], before["lineup"])
        self.assertEqual(plans.open_game(self.game), opened)
        self.assertEqual(plans.starters(self.plan)[1], self.roster.starters[0])
        # The cycle continues from the opened day.
        self.assertEqual(plans.starters(self.plan)[2], reordered[0])

        with self.assertRaises(plans.PlanError) as raised:
            plans.save_day(self.plan, 1, starter=self.roster.starters[1])
        self.assertIn("has opened", str(raised.exception))

    def test_a_played_game_cannot_be_edited(self):
        self.game.home_score, self.game.road_score = 3, 2
        self.game.save()
        with self.assertRaises(plans.PlanError):
            plans.save_day(self.plan, 1, starter=self.roster.relievers[0])

    def test_the_opened_sheet_carries_starter_lineup_bench_and_bullpen(self):
        opened = plans.open_game(self.game)
        key = "home" if self.game.series.home_team_id == self.atl.id else "road"
        sheet = opened[key]
        self.assertEqual(sheet["team"], "ATL")
        self.assertEqual(sheet["starter"], self.roster.starters[0].id)
        self.assertEqual(len(sheet["lineup"]), 9)
        self.assertEqual(sheet["bench"], [p.id for p in self.roster.bench])
        self.assertEqual(sheet["closer"], self.roster.relievers[0].id)
        self.assertEqual(sheet["sirp"], [self.roster.relievers[1].id])
        self.assertEqual(sheet["mirp"], [self.roster.swingman.id])
        self.assertEqual(sheet["bullpen_logic"], models.HalfPlan.TRADITIONAL_PEN)
        self.assertEqual(sheet["steal_rate"], models.HalfPlan.AVERAGE)
        self.assertEqual(sheet["pinch_rate"], models.HalfPlan.AVERAGE)


class SeasonStartersTestCase(PlanTestCase):
    def test_season_starters_by_team_and_day(self):
        self.roster.file()
        starters = plans.season_starters(SEASON)
        self.assertEqual(starters[(self.atl.id, 1)], self.roster.starters[0])
        self.assertEqual(starters[(self.atl.id, 81)], self.roster.starters[0])
        self.assertNotIn((self.atl.id, 82), starters)


class EditPermissionTestCase(PlanTestCase):
    def test_owner_and_commissioner_can_edit_others_cannot(self):
        owner_user = User.objects.create_user("atl", "atl@example.com", "x")
        owner = models.Owner.objects.create(user=owner_user, name="ATL Owner")
        self.atl.owner_obj = owner
        self.atl.save()
        other_user = User.objects.create_user("car", "car@example.com", "x")
        other = models.Owner.objects.create(user=other_user, name="CAR Owner")
        car = team("CAR")
        car.owner_obj = other
        car.save()
        commissioner = User.objects.create_superuser("commish", "c@example.com", "x")

        self.assertTrue(plans.can_edit(owner_user, self.atl))
        self.assertFalse(plans.can_edit(other_user, self.atl))
        self.assertTrue(plans.can_edit(commissioner, self.atl))


class StarterHookTestCase(PlanTestCase):
    def test_a_plan_files_a_starter_hook_and_defaults_to_normal(self):
        plan = self.roster.file()
        self.assertEqual(plan.starter_hook, models.HalfPlan.NORMAL_HOOK)
        plan = self.roster.file(starter_hook=models.HalfPlan.QUICK_HOOK)
        plan.refresh_from_db()
        self.assertEqual(plan.starter_hook, models.HalfPlan.QUICK_HOOK)
        plan = self.roster.file()
        plan.refresh_from_db()
        self.assertEqual(plan.starter_hook, models.HalfPlan.QUICK_HOOK, "a save that names no hook keeps the filed one")

    def test_an_unknown_hook_is_refused_and_nothing_is_saved(self):
        plan = self.roster.file(starter_hook=models.HalfPlan.SLOW_HOOK)
        with self.assertRaises(plans.PlanError) as raised:
            self.roster.file(starter_hook="lazy")
        self.assertIn("The starter hook must be quick, normal or slow.", raised.exception.errors)
        plan.refresh_from_db()
        self.assertEqual(plan.starter_hook, models.HalfPlan.SLOW_HOOK)

    def test_the_opened_sheet_carries_a_normal_hook_when_the_pitcher_has_none(self):
        self.roster.file(starter_hook=models.HalfPlan.SLOW_HOOK)
        game = game_on(self.atl, 1)
        self.assertEqual(side(game, self.atl)["starter_hook"], models.HalfPlan.NORMAL_HOOK)
        opened = plans.open_game(game)
        key = "home" if game.series.home_team_id == self.atl.id else "road"
        self.assertEqual(opened[key]["starter_hook"], models.HalfPlan.NORMAL_HOOK)
        self.roster.file(starter_hook=models.HalfPlan.QUICK_HOOK)
        game.refresh_from_db()
        self.assertEqual(side(game, self.atl)["starter_hook"], models.HalfPlan.NORMAL_HOOK)

    def test_a_team_without_a_plan_has_a_normal_hook(self):
        game = game_on(self.atl, 1)
        other = opponent_on(self.atl, 1)
        self.assertEqual(side(game, other)["starter_hook"], models.HalfPlan.NORMAL_HOOK)

    def test_a_pitcher_with_no_hook_or_a_stored_default_is_normal(self):
        first, second = self.roster.starters[0], self.roster.starters[1]
        plan = self.roster.file(starter_hook=models.HalfPlan.SLOW_HOOK)
        plan.starter_hooks = {str(second.id): "default"}
        plan.save(update_fields=["starter_hooks"])
        self.assertEqual(plans.resolved_starter_hook(plan, first), models.HalfPlan.NORMAL_HOOK)
        self.assertEqual(plans.resolved_starter_hook(plan, second), models.HalfPlan.NORMAL_HOOK)
        self.assertEqual(side(game_on(self.atl, 1), self.atl)["starter_hook"], models.HalfPlan.NORMAL_HOOK)
        self.assertEqual(side(game_on(self.atl, 2), self.atl)["starter_hook"], models.HalfPlan.NORMAL_HOOK)

    def test_a_starter_files_his_own_hook_and_the_others_are_normal(self):
        first, second = self.roster.starters[0], self.roster.starters[1]
        plan = self.roster.file(
            starter_hook=models.HalfPlan.SLOW_HOOK,
            starter_hooks={first.id: models.HalfPlan.QUICK_HOOK},
        )
        plan.refresh_from_db()
        self.assertEqual(plan.starter_hook, models.HalfPlan.SLOW_HOOK)
        self.assertEqual(plan.starter_hooks, {str(first.id): models.HalfPlan.QUICK_HOOK})
        self.assertEqual(plans.starters(plan)[1], first)
        self.assertEqual(plans.starters(plan)[2], second)
        self.assertEqual(side(game_on(self.atl, 1), self.atl)["starter_hook"], models.HalfPlan.QUICK_HOOK)
        self.assertEqual(side(game_on(self.atl, 2), self.atl)["starter_hook"], models.HalfPlan.NORMAL_HOOK)

    def test_two_starters_in_one_rotation_keep_different_hooks(self):
        first, second = self.roster.starters[0], self.roster.starters[1]
        self.roster.file(
            starter_hooks={
                str(first.id): models.HalfPlan.SLOW_HOOK,
                str(second.id): models.HalfPlan.QUICK_HOOK,
            }
        )
        self.assertEqual(side(game_on(self.atl, 1), self.atl)["starter_hook"], models.HalfPlan.SLOW_HOOK)
        self.assertEqual(side(game_on(self.atl, 2), self.atl)["starter_hook"], models.HalfPlan.QUICK_HOOK)
        self.assertEqual(side(game_on(self.atl, 3), self.atl)["starter_hook"], models.HalfPlan.NORMAL_HOOK)

    def test_the_opened_sheet_freezes_the_starters_own_hook(self):
        first = self.roster.starters[0]
        self.roster.file(starter_hooks={str(first.id): models.HalfPlan.SLOW_HOOK})
        game = game_on(self.atl, 1)
        self.assertEqual(side(game, self.atl)["starter_hook"], models.HalfPlan.SLOW_HOOK)
        opened = plans.open_game(game)
        key = "home" if game.series.home_team_id == self.atl.id else "road"
        self.assertEqual(opened[key]["starter_hook"], models.HalfPlan.SLOW_HOOK)
        self.roster.file(starter_hooks={str(first.id): models.HalfPlan.QUICK_HOOK})
        game.refresh_from_db()
        self.assertEqual(side(game, self.atl)["starter_hook"], models.HalfPlan.SLOW_HOOK)
        self.assertEqual(side(game_on(self.atl, 6), self.atl)["starter_hook"], models.HalfPlan.QUICK_HOOK)

    def test_a_spot_starter_is_normal_unless_he_has_his_own_hook(self):
        own = self.roster.starters[0]
        plan = self.roster.file(
            starter_hook=models.HalfPlan.SLOW_HOOK,
            starter_hooks={str(own.id): models.HalfPlan.QUICK_HOOK},
        )
        spot = create_pitcher(self.atl, "ATL Spot Starter")
        plans.save_day(plan, 20, starter=spot)
        self.assertEqual(plans.starters(plan)[20], spot)
        self.assertEqual(side(game_on(self.atl, 20), self.atl)["starter_hook"], models.HalfPlan.NORMAL_HOOK)

        day = self.day_outside_his_series(plan, own)
        plans.save_day(plan, day, starter=own)
        self.assertEqual(plans.starters(plan)[day], own)
        self.assertNotEqual((day - 1) % 5, 0)
        self.assertEqual(side(game_on(self.atl, day), self.atl)["starter_hook"], models.HalfPlan.QUICK_HOOK)

    def day_outside_his_series(self, plan, pitcher):
        games = plans.half_games(plan.team, plan.season, plan.half)
        starters = plans.starters(plan)
        his_series = {games[day].series_id for day, starter in starters.items() if starter == pitcher}
        for day, game in sorted(games.items()):
            if plans.is_locked(game) or game.series_id in his_series:
                continue
            return day
        self.fail(f"{pitcher.name} has no series he can spot start")

    def test_an_unknown_individual_hook_is_refused_and_nothing_is_saved(self):
        first = self.roster.starters[0]
        plan = self.roster.file(starter_hooks={str(first.id): models.HalfPlan.SLOW_HOOK})
        with self.assertRaises(plans.PlanError) as raised:
            self.roster.file(starter_hooks={str(first.id): "lazy"})
        self.assertIn("The starter hook must be quick, normal or slow.", raised.exception.errors)
        plan.refresh_from_db()
        self.assertEqual(plan.starter_hook, models.HalfPlan.NORMAL_HOOK)
        self.assertEqual(plan.starter_hooks, {str(first.id): models.HalfPlan.SLOW_HOOK})

    def test_a_hook_for_a_pitcher_outside_the_rotation_is_refused(self):
        plan = self.roster.file(starter_hooks={str(self.roster.starters[0].id): models.HalfPlan.SLOW_HOOK})
        with self.assertRaises(plans.PlanError) as raised:
            self.roster.file(starter_hooks={str(self.roster.relievers[0].id): models.HalfPlan.QUICK_HOOK})
        self.assertIn("A starter hook must name a pitcher in the rotation.", raised.exception.errors)
        plan.refresh_from_db()
        self.assertEqual(plan.starter_hooks, {str(self.roster.starters[0].id): models.HalfPlan.SLOW_HOOK})

    def test_a_pitcher_who_leaves_the_rotation_loses_his_hook(self):
        first, second = self.roster.starters[0], self.roster.starters[1]
        plan = self.roster.file(
            starter_hooks={
                str(first.id): models.HalfPlan.SLOW_HOOK,
                str(second.id): models.HalfPlan.QUICK_HOOK,
            }
        )
        rotation = self.roster.starters[1:] + [self.roster.swingman]
        self.roster.file(rotation=rotation)
        plan.refresh_from_db()
        self.assertNotIn(str(first.id), plan.starter_hooks)
        self.assertEqual(plan.starter_hooks[str(second.id)], models.HalfPlan.QUICK_HOOK)
        self.assertEqual(plan.rotation, [p.id for p in rotation])

    def test_a_reliever_files_the_same_hooks_and_an_opened_game_keeps_them(self):
        pen = self.roster.relievers[1]
        advanced = {"within": 1, "runs": 2, "fatigue": 70}
        plan = self.roster.file(reliever_hooks={str(pen.id): advanced})
        plan.refresh_from_db()
        self.assertEqual(plan.reliever_hooks, {str(pen.id): advanced})
        game = game_on(self.atl, 1)
        self.assertEqual(side(game, self.atl)["reliever_hooks"][str(pen.id)], advanced)
        opened = plans.open_game(game)
        key = "home" if game.series.home_team_id == self.atl.id else "road"
        self.assertEqual(opened[key]["reliever_hooks"][str(pen.id)], advanced)
        self.roster.file(reliever_hooks={str(pen.id): models.HalfPlan.QUICK_HOOK})
        game.refresh_from_db()
        self.assertEqual(side(game, self.atl)["reliever_hooks"][str(pen.id)], advanced)
        self.assertEqual(
            side(game_on(self.atl, 6), self.atl)["reliever_hooks"][str(pen.id)],
            models.HalfPlan.QUICK_HOOK,
        )

    def test_a_reliever_on_normal_stores_nothing_and_a_bad_hook_is_refused(self):
        pen = self.roster.relievers[1]
        plan = self.roster.file(reliever_hooks={str(pen.id): models.HalfPlan.NORMAL_HOOK})
        plan.refresh_from_db()
        self.assertEqual(plan.reliever_hooks, {})
        with self.assertRaises(plans.PlanError) as raised:
            self.roster.file(reliever_hooks={str(pen.id): "lazy"})
        self.assertIn("The reliever hook must be quick, normal or slow.", raised.exception.errors)
        with self.assertRaises(plans.PlanError) as raised:
            self.roster.file(reliever_hooks={str(self.roster.starters[0].id): models.HalfPlan.QUICK_HOOK})
        self.assertIn("A reliever hook must name a pitcher in the bullpen.", raised.exception.errors)
        plan = self.roster.file(reliever_hooks={str(pen.id): models.HalfPlan.SLOW_HOOK})
        plan = self.roster.file(sirp=[])
        plan.refresh_from_db()
        self.assertNotIn(str(pen.id), plan.reliever_hooks)


class DesignationListTestCase(PlanTestCase):
    def test_pinch_hitters_and_defensive_replacements_save_in_order(self):
        rhp = [self.roster.bench[1], self.roster.bench[0]]
        lhp = [self.roster.bench[0]]
        defense = [self.roster.hitters[-1], self.roster.bench[1]]
        plan = self.roster.file(
            pinch_vs_rhp=rhp, pinch_vs_lhp=lhp, defensive_replacements=defense
        )
        plan.refresh_from_db()
        self.assertEqual(plan.pinch_vs_rhp, [p.id for p in rhp])
        self.assertEqual(plan.pinch_vs_lhp, [p.id for p in lhp])
        self.assertEqual(plan.defensive_replacements, [p.id for p in defense])
        self.assertEqual(plan.bench, [p.id for p in self.roster.bench])

        same = self.roster.bench[0]
        plan = self.roster.file(
            pinch_vs_rhp=[same], pinch_vs_lhp=[same], defensive_replacements=[same]
        )
        plan.refresh_from_db()
        self.assertEqual(plan.pinch_vs_rhp, [same.id])
        self.assertEqual(plan.pinch_vs_lhp, [same.id])
        self.assertEqual(plan.defensive_replacements, [same.id])

    def test_empty_designation_lists_are_legal(self):
        plan = self.roster.file(
            pinch_vs_rhp=[self.roster.bench[0]],
            pinch_vs_lhp=[self.roster.bench[1]],
            defensive_replacements=[self.roster.bench[0]],
        )
        plan = self.roster.file(pinch_vs_rhp=[], pinch_vs_lhp=[], defensive_replacements=[])
        plan.refresh_from_db()
        self.assertEqual(plan.pinch_vs_rhp, [])
        self.assertEqual(plan.pinch_vs_lhp, [])
        self.assertEqual(plan.defensive_replacements, [])
        self.assertEqual(len(plan.lineup_vs_rhp), 9)

    def test_a_pitcher_or_a_duplicate_on_a_designation_list_is_refused(self):
        plan = self.roster.file(pinch_vs_rhp=[self.roster.bench[0]])
        pitcher = self.roster.relievers[0]
        twin = self.roster.bench[1]
        with self.assertRaises(plans.PlanError) as raised:
            self.roster.file(
                pinch_vs_rhp=[pitcher, twin, twin],
                pinch_vs_lhp=[pitcher],
                defensive_replacements=[pitcher, twin, twin],
            )
        message = str(raised.exception)
        self.assertIn(
            f"The pinch-hitter list vs RHP is for non-pitchers; {pitcher.name} is a pitcher.",
            message,
        )
        self.assertIn(
            f"The pinch-hitter list vs LHP is for non-pitchers; {pitcher.name} is a pitcher.",
            message,
        )
        self.assertIn(
            f"The defensive-replacement list is for non-pitchers; {pitcher.name} is a pitcher.",
            message,
        )
        self.assertIn(f"{twin.name} is on the pinch-hitter list vs RHP twice.", message)
        self.assertIn(f"{twin.name} is on the defensive-replacement list twice.", message)
        plan.refresh_from_db()
        self.assertEqual(plan.pinch_vs_rhp, [self.roster.bench[0].id])
        self.assertEqual(plan.pinch_vs_lhp, [])
        self.assertEqual(plan.defensive_replacements, [])

    def test_a_player_off_the_roster_is_refused_on_a_designation_list(self):
        outsider = create_hitter(self.atl, "ATL Outsider", roster=False)
        with self.assertRaises(plans.PlanError) as raised:
            self.roster.file(pinch_vs_rhp=[outsider], defensive_replacements=[outsider])
        message = str(raised.exception)
        self.assertIn(f"{outsider.name} is not on ATL's 30-man.", message)
        self.assertFalse(
            models.HalfPlan.objects.filter(team=self.atl, pinch_vs_rhp__contains=[outsider.id]).exists()
        )

    def test_the_opened_sheet_freezes_the_designation_lists(self):
        rhp, lhp = self.roster.bench[1], self.roster.bench[0]
        glove = self.roster.hitters[-1]
        self.roster.file(pinch_vs_rhp=[rhp], pinch_vs_lhp=[lhp], defensive_replacements=[glove])
        game = game_on(self.atl, 1)
        before = side(game, self.atl)
        self.assertEqual(before["pinch_vs_rhp"], [rhp])
        self.assertEqual(before["pinch_vs_lhp"], [lhp])
        self.assertEqual(before["defensive_replacements"], [glove])
        other = opponent_on(self.atl, 1)
        self.assertEqual(side(game, other)["pinch_vs_rhp"], [])
        self.assertEqual(side(game, other)["pinch_vs_lhp"], [])
        self.assertEqual(side(game, other)["defensive_replacements"], [])

        opened = plans.open_game(game)
        key = "home" if game.series.home_team_id == self.atl.id else "road"
        self.assertEqual(opened[key]["pinch_vs_rhp"], [rhp.id])
        self.assertEqual(opened[key]["pinch_vs_lhp"], [lhp.id])
        self.assertEqual(opened[key]["defensive_replacements"], [glove.id])

        self.roster.file(pinch_vs_rhp=[lhp], pinch_vs_lhp=[rhp], defensive_replacements=[rhp])
        game.refresh_from_db()
        after = side(game, self.atl)
        self.assertEqual(after["pinch_vs_rhp"], [rhp])
        self.assertEqual(after["pinch_vs_lhp"], [lhp])
        self.assertEqual(after["defensive_replacements"], [glove])
        self.assertEqual(plans.open_game(game)[key]["pinch_vs_rhp"], [rhp.id])


class BullpenSaveTestCase(PlanTestCase):
    def test_saving_the_bullpen_keeps_the_lineups_and_the_rotation(self):
        plan = self.roster.file()
        rotation = list(plan.rotation)
        lineup = list(plan.lineup_vs_rhp)
        before = plans.starters(plan)
        warnings = plans.save_bullpen(
            plan,
            closer=self.roster.relievers[1],
            sirp=[self.roster.relievers[0]],
            mirp=[self.roster.swingman],
            bullpen_logic=models.HalfPlan.LEVERAGE_PEN,
        )
        self.assertEqual(warnings, [])
        plan.refresh_from_db()
        self.assertEqual(plan.closer, self.roster.relievers[1])
        self.assertEqual(plan.sirp, [self.roster.relievers[0].id])
        self.assertEqual(plan.mirp, [self.roster.swingman.id])
        self.assertEqual(plan.bullpen_logic, models.HalfPlan.LEVERAGE_PEN)
        self.assertEqual(plan.rotation, rotation)
        self.assertEqual(plan.lineup_vs_rhp, lineup)
        self.assertTrue(usage.counter_for(self.roster.swingman, SEASON).confined_to_relief)
        self.assertEqual(plans.starters(plan), before)

    def test_taking_a_swingman_out_of_the_bullpen_ends_his_relief_designation(self):
        plan = self.roster.file()
        self.assertTrue(usage.counter_for(self.roster.swingman, SEASON).confined_to_relief)
        plans.save_bullpen(
            plan,
            closer=self.roster.relievers[0],
            sirp=[self.roster.relievers[1]],
            mirp=[],
            bullpen_logic=models.HalfPlan.TRADITIONAL_PEN,
        )
        self.assertFalse(usage.counter_for(self.roster.swingman, SEASON).confined_to_relief)

    def test_an_unknown_bullpen_logic_is_refused_and_nothing_is_saved(self):
        plan = self.roster.file(bullpen_logic=models.HalfPlan.SAVE_PEN)
        with self.assertRaises(plans.PlanError) as raised:
            plans.save_bullpen(
                plan,
                closer=plan.closer,
                sirp=[self.roster.relievers[1]],
                mirp=[self.roster.swingman],
                bullpen_logic="wild",
            )
        self.assertIn(
            "The bullpen logic must be traditional, leverage, fireman, protect, save or advanced.",
            raised.exception.errors,
        )
        plan.refresh_from_db()
        self.assertEqual(plan.bullpen_logic, models.HalfPlan.SAVE_PEN)
        self.assertEqual(plan.mirp, [self.roster.swingman.id])

    def test_a_save_that_names_no_logic_keeps_the_filed_one(self):
        plan = self.roster.file(bullpen_logic=models.HalfPlan.LEVERAGE_PEN)
        plans.save_bullpen(
            plan,
            closer=self.roster.relievers[0],
            sirp=[self.roster.relievers[1]],
            mirp=[self.roster.swingman],
        )
        plan.refresh_from_db()
        self.assertEqual(plan.bullpen_logic, models.HalfPlan.LEVERAGE_PEN)

    def test_the_same_pitcher_cannot_fill_two_roles(self):
        plan = self.roster.file()
        with self.assertRaises(plans.PlanError) as raised:
            plans.save_bullpen(
                plan,
                closer=self.roster.relievers[0],
                sirp=[self.roster.relievers[0]],
                mirp=[],
            )
        self.assertIn("is in the bullpen twice", str(raised.exception))
        plan.refresh_from_db()
        self.assertEqual(plan.closer, self.roster.relievers[0])
        self.assertEqual(plan.sirp, [self.roster.relievers[1].id])

    def test_an_older_sheet_keeps_its_relievers_and_the_usage_it_opened_with(self):
        self.roster.file(
            bullpen_logic=models.HalfPlan.LEVERAGE_PEN,
            sirp=[self.roster.relievers[1]],
            mirp=[self.roster.swingman],
        )
        game = game_on(self.atl, 1)
        key = "home" if game.series.home_team_id == self.atl.id else "road"
        opened = plans.open_game(game)
        self.assertEqual(opened[key]["bullpen_logic"], models.HalfPlan.LEVERAGE_PEN)
        self.assertEqual(opened[key]["sirp"], [self.roster.relievers[1].id])
        self.assertEqual(opened[key]["mirp"], [self.roster.swingman.id])
        self.roster.file(bullpen_logic=models.HalfPlan.SAVE_PEN, sirp=[], mirp=[])
        game.refresh_from_db()
        frozen = side(game, self.atl)
        self.assertEqual(frozen["bullpen_logic"], models.HalfPlan.LEVERAGE_PEN)
        self.assertEqual([p.id for p in frozen["sirp"]], [self.roster.relievers[1].id])

        sheet = dict(game.opening_sheet)
        four = dict(sheet[key])
        four.pop("sirp", None)
        four.pop("mirp", None)
        four["setup"] = [self.roster.relievers[1].id]
        four["middle"] = [self.roster.starters[1].id]
        four["long_relief"] = [self.roster.swingman.id]
        sheet[key] = four
        game.opening_sheet = sheet
        game.save(update_fields=["opening_sheet"])
        read = side(game, self.atl)
        self.assertEqual([p.id for p in read["sirp"]], [self.roster.relievers[1].id, self.roster.starters[1].id])
        self.assertEqual([p.id for p in read["mirp"]], [self.roster.swingman.id])
        self.assertEqual(read["bullpen_logic"], models.HalfPlan.LEVERAGE_PEN)

        older = {k: v for k, v in four.items() if k not in ("setup", "middle", "long_relief")}
        older["middle_long"] = [self.roster.swingman.id]
        sheet[key] = older
        game.opening_sheet = sheet
        game.save(update_fields=["opening_sheet"])
        read = side(game, self.atl)
        self.assertEqual(read["sirp"], [])
        self.assertEqual([p.id for p in read["mirp"]], [self.roster.swingman.id])

    def test_the_computer_manager_rates_save_and_an_opened_game_keeps_them(self):
        plan = self.roster.file(
            steal_rate=models.HalfPlan.MUCH_MORE,
            pinch_rate=models.HalfPlan.LESS,
            defense_rate=models.HalfPlan.BIT_MORE,
            extra_base_rate=models.HalfPlan.MUCH_LESS,
            bullpen_logic=models.HalfPlan.FIREMAN_PEN,
        )
        self.assertEqual(plan.steal_rate, models.HalfPlan.MUCH_MORE)
        self.assertEqual(plan.pinch_rate, models.HalfPlan.LESS)
        self.assertEqual(plan.defense_rate, models.HalfPlan.BIT_MORE)
        self.assertEqual(plan.extra_base_rate, models.HalfPlan.MUCH_LESS)
        self.assertEqual(plan.bullpen_logic, models.HalfPlan.FIREMAN_PEN)

        game = game_on(self.atl, 1)
        key = "home" if game.series.home_team_id == self.atl.id else "road"
        opened = plans.open_game(game)
        self.assertEqual(opened[key]["steal_rate"], models.HalfPlan.MUCH_MORE)
        self.assertEqual(opened[key]["pinch_rate"], models.HalfPlan.LESS)
        self.assertEqual(opened[key]["defense_rate"], models.HalfPlan.BIT_MORE)
        self.assertEqual(opened[key]["extra_base_rate"], models.HalfPlan.MUCH_LESS)

        self.roster.file(steal_rate=models.HalfPlan.MUCH_LESS)
        game.refresh_from_db()
        self.assertEqual(side(game, self.atl)["steal_rate"], models.HalfPlan.MUCH_MORE)

        sheet = dict(game.opening_sheet)
        older = dict(sheet[key])
        for name in ("pinch_rate", "defense_rate", "steal_rate", "extra_base_rate"):
            older.pop(name)
        sheet[key] = older
        game.opening_sheet = sheet
        game.save(update_fields=["opening_sheet"])
        read = side(game, self.atl)
        self.assertEqual(read["steal_rate"], models.HalfPlan.AVERAGE)
        self.assertEqual(read["pinch_rate"], models.HalfPlan.AVERAGE)
        self.assertEqual(read["extra_base_rate"], models.HalfPlan.AVERAGE)

    def test_the_hold_on_first_saves_and_an_opened_game_keeps_it(self):
        plan = self.roster.file()
        self.assertEqual(plan.hold_runner, models.HalfPlan.HOLD_AUTO)
        plans.save_manager(plan, bullpen_logic=None, hold_runner=models.HalfPlan.HOLD_TIGHT)
        plan.refresh_from_db()
        self.assertEqual(plan.hold_runner, models.HalfPlan.HOLD_TIGHT)

        game = game_on(self.atl, 1)
        key = "home" if game.series.home_team_id == self.atl.id else "road"
        self.assertEqual(side(game, self.atl)["hold_runner"], models.HalfPlan.HOLD_TIGHT)
        opened = plans.open_game(game)
        self.assertEqual(opened[key]["hold_runner"], models.HalfPlan.HOLD_TIGHT)

        plans.save_manager(plan, bullpen_logic=None, hold_runner=models.HalfPlan.PLAY_BEHIND)
        game.refresh_from_db()
        self.assertEqual(side(game, self.atl)["hold_runner"], models.HalfPlan.HOLD_TIGHT)

        sheet = dict(game.opening_sheet)
        older = dict(sheet[key])
        older.pop("hold_runner")
        sheet[key] = older
        game.opening_sheet = sheet
        game.save(update_fields=["opening_sheet"])
        self.assertEqual(side(game, self.atl)["hold_runner"], models.HalfPlan.HOLD_AUTO)
        self.assertEqual(side(game, opponent_on(self.atl, 1))["hold_runner"], models.HalfPlan.HOLD_AUTO)

    def test_an_unknown_hold_is_refused_and_nothing_is_saved(self):
        plan = self.roster.file(hold_runner=models.HalfPlan.HOLD)
        with self.assertRaises(plans.PlanError) as raised:
            plans.save_manager(plan, bullpen_logic=None, hold_runner="sideways")
        self.assertIn("The hold on first must be auto, hold, tight or behind.", str(raised.exception))
        plan.refresh_from_db()
        self.assertEqual(plan.hold_runner, models.HalfPlan.HOLD)

    def test_an_unknown_rate_is_refused_and_nothing_is_saved(self):
        plan = self.roster.file(steal_rate=models.HalfPlan.MORE)
        with self.assertRaises(plans.PlanError) as raised:
            plans.save_manager(
                plan,
                bullpen_logic=models.HalfPlan.TRADITIONAL_PEN,
                steal_rate="wild",
                pinch_rate=models.HalfPlan.LESS,
            )
        self.assertIn("steal rate must be", str(raised.exception))
        plan.refresh_from_db()
        self.assertEqual(plan.steal_rate, models.HalfPlan.MORE)
        self.assertEqual(plan.pinch_rate, models.HalfPlan.AVERAGE)

    def test_a_team_without_a_plan_has_an_empty_bullpen(self):
        game = game_on(self.atl, 1)
        other = opponent_on(self.atl, 1)
        self.assertEqual(side(game, other)["bullpen_logic"], models.HalfPlan.TRADITIONAL_PEN)
        self.assertEqual(side(game, other)["bullpen_rules"], {})
        self.assertEqual(side(game, other)["steal_rate"], models.HalfPlan.AVERAGE)
        self.assertEqual(side(game, other)["pinch_rate"], models.HalfPlan.AVERAGE)
        self.assertEqual(side(game, other)["defense_rate"], models.HalfPlan.AVERAGE)
        self.assertEqual(side(game, other)["extra_base_rate"], models.HalfPlan.AVERAGE)
        self.assertIsNone(side(game, other)["closer"])
        self.assertEqual(side(game, other)["sirp"], [])
        self.assertEqual(side(game, other)["mirp"], [])

    def test_advanced_rules_are_saved_and_an_opened_game_keeps_them(self):
        rules = dict(computer_manager.rules_for("fireman"), hold_role=computer_manager.MIRP)
        plan = self.roster.file(bullpen_logic=models.HalfPlan.ADVANCED_PEN, bullpen_rules=rules)
        self.assertEqual(plan.bullpen_logic, models.HalfPlan.ADVANCED_PEN)
        self.assertEqual(plan.bullpen_rules["hold_role"], computer_manager.MIRP)
        self.assertEqual(plan.bullpen_rules["closer"], "fireman")
        self.assertEqual(plan.bullpen_rules["hold_innings"], [7, 8])

        game = game_on(self.atl, 1)
        key = "home" if game.series.home_team_id == self.atl.id else "road"
        opened = plans.open_game(game)
        self.assertEqual(opened[key]["bullpen_logic"], models.HalfPlan.ADVANCED_PEN)
        self.assertEqual(opened[key]["bullpen_rules"]["hold_role"], computer_manager.MIRP)

        self.roster.file(bullpen_logic=models.HalfPlan.TRADITIONAL_PEN)
        game.refresh_from_db()
        frozen = side(game, self.atl)
        self.assertEqual(frozen["bullpen_logic"], models.HalfPlan.ADVANCED_PEN)
        self.assertEqual(frozen["bullpen_rules"]["hold_role"], computer_manager.MIRP)
        plan.refresh_from_db()
        self.assertEqual(plan.bullpen_logic, models.HalfPlan.TRADITIONAL_PEN)
        self.assertEqual(plan.bullpen_rules, {})

    def test_advanced_rules_that_do_not_parse_are_refused(self):
        plan = self.roster.file(bullpen_logic=models.HalfPlan.SAVE_PEN)
        with self.assertRaises(plans.PlanError) as raised:
            plans.save_bullpen(
                plan,
                closer=plan.closer,
                sirp=[self.roster.relievers[1]],
                mirp=[self.roster.swingman],
                bullpen_logic=models.HalfPlan.ADVANCED_PEN,
                bullpen_rules={"hold_role": "closer"},
            )
        self.assertTrue(raised.exception.errors)
        plan.refresh_from_db()
        self.assertEqual(plan.bullpen_logic, models.HalfPlan.SAVE_PEN)
        self.assertEqual(plan.bullpen_rules, {})


class PlanSaveQueryCountTestCase(PlanTestCase):
    # Auto-fill shares one read of the usage ledger across the half's days instead of reading
    # each candidate's counter and starts again for every day: 437 queries to file this plan before, 195 after.
    # The bullpen check reads the starter relief setting and the qualifying window: 215 to file this plan.
    SAVE_QUERY_LIMIT = 230

    def test_filing_a_plan_stays_within_its_query_budget(self):
        with CaptureQueriesContext(connection) as queries:
            plan = self.roster.file()
        self.assertEqual(sorted(plans.starters(plan)), list(range(1, 82)))
        self.assertLessEqual(len(queries), self.SAVE_QUERY_LIMIT, msg="plan save queries")


class FillPlanTestCase(PlanTestCase):
    """plans.fill_plan saves what is legal and reports the rest, for building test seasons."""

    def fields(self, **kwargs):
        fields = {
            "rotation": self.roster.starters,
            "closer": self.roster.relievers[0],
            "sirp": [self.roster.relievers[1]],
            "mirp": [self.roster.swingman],
            "bench": self.roster.bench,
            "lineup_vs_lhp": self.roster.lineup(),
            "lineup_vs_rhp": self.roster.lineup(),
        }
        fields.update(kwargs)
        return fields

    def test_a_legal_plan_fills_like_save_plan(self):
        plan = plans.plan_for(self.atl, SEASON, 1)
        self.assertEqual(plans.fill_plan(plan, **self.fields()), [])
        plan.refresh_from_db()
        self.assertEqual(plan.rotation, [p.id for p in self.roster.starters])
        self.assertEqual(plan.closer, self.roster.relievers[0])
        self.assertEqual(len(plan.lineup_vs_lhp), 9)
        starters = plans.starters(plan)
        self.assertEqual(sorted(starters), list(range(1, 82)))
        self.assertEqual(starters[6], self.roster.starters[0])
        self.assertTrue(usage.counter_for(self.roster.swingman, SEASON).confined_to_relief)

    def test_a_broken_section_is_left_empty_and_the_rest_is_saved(self):
        plan = plans.plan_for(self.atl, SEASON, 1)
        short = self.roster.lineup()[:8]
        problems = plans.fill_plan(
            plan, **self.fields(lineup_vs_lhp=short, bench=[self.roster.starters[0]])
        )
        self.assertIn("Lineup vs LHP: a lineup needs nine batters; this one has 8.", problems)
        self.assertTrue(any("The bench is for non-pitchers" in p for p in problems))
        plan.refresh_from_db()
        self.assertEqual(plan.lineup_vs_lhp, [])
        self.assertEqual(plan.bench, [])
        self.assertEqual(len(plan.lineup_vs_rhp), 9)
        self.assertEqual(plan.rotation, [p.id for p in self.roster.starters])
        self.assertTrue(all(plans.starters(plan).values()))

    def test_days_without_a_legal_starter_are_reported_and_the_others_filled(self):
        # Three starters cannot cover a four-game series inside series rest.
        plan = plans.plan_for(self.atl, SEASON, 1)
        problems = plans.fill_plan(plan, **self.fields(rotation=self.roster.starters[:3]))
        self.assertEqual(len(problems), 1)
        self.assertTrue(problems[0].startswith("No legal starter for home days "))
        starters = plans.starters(plan)
        games = plans.half_games(self.atl, SEASON, 1)
        self.assertEqual(starters[1], self.roster.starters[0])
        self.assertIsNone(starters[4])
        listed = [int(part) for part in problems[0].split("days ", 1)[1].split(".", 1)[0].split(", ")]
        self.assertTrue(listed)
        self.assertTrue(all(games[day].series.home_team_id == self.atl.id for day in listed))

    def test_the_second_half_stays_locked_unless_the_caller_ignores_the_lock(self):
        plan = plans.plan_for(self.atl, SEASON, 2)
        with self.assertRaises(plans.PlanError):
            plans.fill_plan(plan, **self.fields())
        self.assertFalse(models.HalfPlanDay.objects.exists())

        self.assertEqual(plans.fill_plan(plan, ignore_half_lock=True, **self.fields()), [])
        self.assertEqual(sorted(plans.starters(plan)), list(range(82, 163)))
        # The lock itself is unchanged for the normal editing path.
        self.assertFalse(plans.is_open(2))
        with self.assertRaises(plans.PlanError):
            self.roster.file(half=2)
