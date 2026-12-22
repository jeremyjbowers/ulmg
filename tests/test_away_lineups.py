# ABOUTME: Tests for remaining away lineup cards: road games use them, home games keep the filed half cards.
# ABOUTME: Also covers call-ups on away cards, a send-down leaving the away plan only, and a hitter on neither roster.

from django.test import TestCase, override_settings

from ulmg import models, plans, roster_moves, schedule, usage
from tests.plan_fixtures import SEASON, Roster, create_hitter, create_season


def team(abbreviation):
    return models.Team.objects.get(abbreviation=abbreviation)


def road_games(team_obj, half=1):
    return [
        g
        for g in schedule.team_games(team_obj, SEASON)
        if g.series.road_team_id == team_obj.id and g.series.slot.half == half
    ]


def home_games(team_obj, half=1):
    return [
        g
        for g in schedule.team_games(team_obj, SEASON)
        if g.series.home_team_id == team_obj.id and g.series.slot.half == half
    ]


def lineup_ids(side):
    return [player.id for player, _ in side["lineup"]]


@override_settings(CURRENT_SEASON=SEASON, CURRENT_SEASON_TYPE="midseason", TEAM_SEASON_HALF="1h")
class AwayLineupTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        create_season()
        cls.atl = team("ATL")
        cls.roster = Roster(cls.atl)

    def setUp(self):
        self.plan = self.roster.file()

    def away_lineup(self, replacement=None, spot=5):
        lineup = self.roster.lineup()
        if replacement is not None:
            lineup[spot] = {"order": spot + 1, "player": replacement, "position": lineup[spot]["position"]}
        return lineup

    def test_unfiled_away_cards_leave_road_games_on_the_half_cards(self):
        road = plans.game_sheet(road_games(self.atl)[0])["road"]
        home = plans.game_sheet(home_games(self.atl)[0])["home"]
        self.assertEqual(lineup_ids(road), [entry["player"].id for entry in self.roster.lineup()])
        self.assertEqual(lineup_ids(home), [entry["player"].id for entry in self.roster.lineup()])

    def test_filed_away_cards_play_on_remaining_road_games_and_leave_home_alone(self):
        bench = self.roster.bench[1]
        away = self.away_lineup(bench)
        plans.save_away_lineups(self.plan, lineup_vs_lhp=away, lineup_vs_rhp=away)

        self.plan.refresh_from_db()
        self.assertEqual(self.plan.lineup_vs_rhp[-1]["player"], self.roster.hitters[-1].id)
        for game in road_games(self.atl):
            if plans.is_locked(game):
                continue
            side = plans.game_sheet(game)["road"]
            self.assertIn(bench, [player for player, _ in side["lineup"]])
            self.assertNotIn(self.roster.hitters[5], [player for player, _ in side["lineup"]])
        home = plans.game_sheet(home_games(self.atl)[0])["home"]
        self.assertNotIn(bench, [player for player, _ in home["lineup"]])
        self.assertIn(self.roster.hitters[5], [player for player, _ in home["lineup"]])

    def test_a_day_lineup_still_overrides_the_away_cards(self):
        away = self.away_lineup(self.roster.bench[1])
        plans.save_away_lineups(self.plan, lineup_vs_lhp=away, lineup_vs_rhp=away)
        day = road_games(self.atl)[1]
        custom = self.away_lineup(self.roster.bench[0])
        plans.save_day(self.plan, day.day, lineup=custom)
        side = plans.game_sheet(day)["road"]
        self.assertTrue(side["lineup_manual"])
        self.assertIn(self.roster.bench[0], [player for player, _ in side["lineup"]])
        self.assertNotIn(self.roster.bench[1], [player for player, _ in side["lineup"]])

    def test_a_call_up_can_be_filed_on_the_away_cards(self):
        hitter_up = create_hitter(self.atl, "ATL Called Hitter", defense={"LF": 1.0}, roster=False)
        hitter_up.is_ulmg_aaa_roster = True
        hitter_up.save()
        sent = self.roster.hitters[5]
        roster_moves.make_move(self.atl, hitter_up, sent, season=SEASON, half=1)
        away = self.away_lineup(hitter_up)
        plans.save_away_lineups(self.plan, lineup_vs_lhp=away, lineup_vs_rhp=away)

        road = plans.game_sheet(road_games(self.atl)[0])["road"]
        home = plans.game_sheet(home_games(self.atl)[0])["home"]
        self.assertIn(hitter_up, [player for player, _ in road["lineup"]])
        self.assertNotIn(hitter_up, [player for player, _ in home["lineup"]])
        self.assertIn(sent, [player for player, _ in home["lineup"]])
        with self.assertRaisesMessage(plans.PlanError, "call-up and can be planned into road games only"):
            self.roster.file(lineup_vs_rhp=away, bench=[self.roster.bench[0]])

    def test_a_send_down_is_rejected_from_the_away_cards_and_stays_on_the_home_cards(self):
        sent = self.roster.hitters[5]
        call_up = create_hitter(self.atl, "ATL Called Hitter", defense={"LF": 1.0}, roster=False)
        call_up.is_ulmg_aaa_roster = True
        call_up.save()
        roster_moves.make_move(self.atl, call_up, sent, season=SEASON, half=1)
        away = self.away_lineup(sent)
        with self.assertRaisesMessage(plans.PlanError, "sent down and can be planned into home games only"):
            plans.save_away_lineups(self.plan, lineup_vs_lhp=away, lineup_vs_rhp=away)

        self.plan.refresh_from_db()
        self.assertIn(sent.id, [entry["player"] for entry in self.plan.lineup_vs_rhp])
        home = plans.game_sheet(home_games(self.atl)[0])["home"]
        self.assertIn(sent, [player for player, _ in home["lineup"]])

    def test_a_send_down_leaves_filed_away_cards_and_stays_on_the_home_cards(self):
        sent = self.roster.hitters[5]
        away = self.roster.lineup()
        plans.save_away_lineups(self.plan, lineup_vs_lhp=away, lineup_vs_rhp=away)
        call_up = create_hitter(self.atl, "ATL Called Hitter", defense={"LF": 1.0}, roster=False)
        call_up.is_ulmg_aaa_roster = True
        call_up.save()
        roster_moves.make_move(self.atl, call_up, sent, season=SEASON, half=1)

        self.plan.refresh_from_db()
        self.assertIn(sent.id, [entry["player"] for entry in self.plan.lineup_vs_rhp])
        self.assertEqual(len(self.plan.lineup_vs_rhp), 9)
        self.assertNotIn(sent.id, [entry["player"] for entry in self.plan.away_lineup_vs_rhp])
        home = plans.game_sheet(home_games(self.atl)[0])["home"]
        road = plans.game_sheet(road_games(self.atl)[0])["road"]
        self.assertIn(sent, [player for player, _ in home["lineup"]])
        self.assertNotIn(sent, [player for player, _ in road["lineup"]])

    def test_a_hitter_on_neither_roster_with_plate_appearances_left_can_stay_on_the_away_cards(self):
        # Spending part of a cap is not a send-down. He is on neither roster, and both sides keep him.
        hitter = self.roster.hitters[4]
        plans.open_game(road_games(self.atl)[0])
        counter = usage.counter_for(hitter, SEASON)
        counter.plate_appearances = 17
        counter.plate_appearances_cap = 454
        counter.save()
        hitter.is_ulmg_mlb_roster = False
        hitter.is_ulmg_aaa_roster = False
        hitter.save()

        away = self.roster.lineup()
        plans.save_away_lineups(self.plan, lineup_vs_lhp=away, lineup_vs_rhp=away)
        self.plan.refresh_from_db()
        self.assertIn(hitter.id, [entry["player"] for entry in self.plan.away_lineup_vs_rhp])
        self.assertIn(hitter.id, [entry["player"] for entry in self.plan.lineup_vs_rhp])
        self.assertIn(hitter.id, roster_moves.HalfRosters(self.atl, SEASON, 1).road)
        self.assertIn(hitter.id, roster_moves.HalfRosters(self.atl, SEASON, 1).home)

        roster_moves.place_on_aaa_roster(hitter, season=SEASON)
        self.plan.refresh_from_db()
        self.assertIn(hitter.id, [entry["player"] for entry in self.plan.lineup_vs_rhp])
        self.assertNotIn(hitter.id, [entry["player"] for entry in self.plan.away_lineup_vs_rhp])
        home = plans.game_sheet(home_games(self.atl)[0])["home"]
        road = plans.game_sheet(road_games(self.atl)[1])["road"]
        self.assertIn(hitter, [player for player, _ in home["lineup"]])
        self.assertNotIn(hitter, [player for player, _ in road["lineup"]])

    def test_saving_one_away_hand_leaves_the_other_and_the_home_cards(self):
        bench = self.roster.bench[1]
        away = self.away_lineup(bench)
        home_rhp = list(self.plan.lineup_vs_rhp)
        plans.save_away_lineups(self.plan, lineup_vs_rhp=away)
        self.plan.refresh_from_db()
        self.assertEqual(self.plan.lineup_vs_rhp, home_rhp)
        self.assertEqual(self.plan.away_lineup_vs_lhp, [])
        self.assertIn(bench.id, [entry["player"] for entry in self.plan.away_lineup_vs_rhp])
