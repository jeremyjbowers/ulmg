# ABOUTME: End-to-end tests for the remaining-away lineup editor and the game page's remaining-away checkbox.
# ABOUTME: Posts real forms as the owner, another owner, the commissioner and logged out.

from django.contrib.auth.models import User
from django.test import Client, TestCase, override_settings

from ulmg import models, plans, roster_moves, schedule
from tests.plan_fixtures import SEASON, Roster, create_hitter, create_season
from tests.test_half_plan_views import create_owner


PLAN_URL = f"/teams/atl/plan/1/{SEASON}/"
EDIT_URL = f"/teams/atl/plan/1/{SEASON}/edit/"
AWAY_URL = f"/teams/atl/plan/1/{SEASON}/away/"


def away_form(lineup_vs_lhp, lineup_vs_rhp):
    data = {}
    for prefix, lineup in (("vs_lhp", lineup_vs_lhp), ("vs_rhp", lineup_vs_rhp)):
        for entry in lineup:
            data[f"{prefix}_order_{entry['order']}"] = entry["order"]
            data[f"{prefix}_player_{entry['order']}"] = entry["player"].id
            data[f"{prefix}_position_{entry['order']}"] = entry["position"]
    return data


def road_games(team_obj):
    return [
        g
        for g in schedule.team_games(team_obj, SEASON)
        if g.series.road_team_id == team_obj.id and g.series.slot.half == 1
    ]


def home_games(team_obj):
    return [
        g
        for g in schedule.team_games(team_obj, SEASON)
        if g.series.home_team_id == team_obj.id and g.series.slot.half == 1
    ]


@override_settings(CURRENT_SEASON=SEASON, CURRENT_SEASON_TYPE="midseason", TEAM_SEASON_HALF="1h")
class AwayLineupViewsTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        create_season()
        cls.atl = models.Team.objects.get(abbreviation="ATL")
        cls.car = models.Team.objects.get(abbreviation="CAR")
        cls.roster = Roster(cls.atl)
        cls.owner = create_owner("atl-away", cls.atl)
        cls.other_owner = create_owner("car-away", cls.car)
        cls.commissioner = User.objects.create_superuser("commish-away", "commish-away@example.com", "password")

    def setUp(self):
        self.client = Client()
        self.plan = self.roster.file()

    def as_user(self, user):
        self.client.force_login(user)
        return self.client

    def test_the_lineups_page_links_to_remaining_away_lineups_for_the_owner(self):
        owner_body = self.as_user(self.owner).get(PLAN_URL).content.decode()
        self.assertIn(f'href="{AWAY_URL}"', owner_body)
        self.assertIn("Set remaining away lineups", owner_body)
        self.client.logout()
        self.assertNotIn("Set remaining away lineups", self.client.get(PLAN_URL).content.decode())
        edit = self.as_user(self.owner).get(EDIT_URL).content.decode()
        self.assertIn(f'href="{AWAY_URL}"', edit)

    def test_only_the_owner_and_the_commissioner_can_open_the_away_editor(self):
        self.assertEqual(self.as_user(self.owner).get(AWAY_URL).status_code, 200)
        self.assertEqual(self.as_user(self.commissioner).get(AWAY_URL).status_code, 200)
        self.assertEqual(self.as_user(self.other_owner).get(AWAY_URL).status_code, 403)
        self.client.logout()
        logged_out = self.client.get(AWAY_URL)
        self.assertEqual(logged_out.status_code, 302)
        self.assertIn("/accounts/login/", logged_out["Location"])

    def test_the_owner_files_remaining_away_lineups_from_the_editor(self):
        bench = self.roster.bench[1]
        lineup = self.roster.lineup()
        lineup[5] = {"order": 6, "player": bench, "position": lineup[5]["position"]}
        page = self.as_user(self.owner).get(AWAY_URL)
        self.assertContains(page, "Remaining away lineups")
        self.assertContains(page, "Home games keep the filed lineups")
        response = self.as_user(self.owner).post(AWAY_URL, away_form(lineup, lineup), follow=True)
        self.assertEqual(response.status_code, 200)
        self.plan.refresh_from_db()
        self.assertIn(bench.id, [entry["player"] for entry in self.plan.away_lineup_vs_rhp])
        self.assertNotIn(bench.id, [entry["player"] for entry in self.plan.lineup_vs_rhp])
        road = plans.game_sheet(road_games(self.atl)[0])["road"]
        home = plans.game_sheet(home_games(self.atl)[0])["home"]
        self.assertIn(bench, [player for player, _ in road["lineup"]])
        self.assertNotIn(bench, [player for player, _ in home["lineup"]])

    def test_the_away_editor_offers_a_call_up_and_hides_a_send_down(self):
        call_up = create_hitter(self.atl, "ATL Called Hitter", defense={"LF": 1.0}, roster=False)
        call_up.is_ulmg_aaa_roster = True
        call_up.save()
        sent = self.roster.hitters[5]
        roster_moves.make_move(self.atl, call_up, sent, season=SEASON, half=1)
        body = self.as_user(self.owner).get(AWAY_URL).content.decode()
        self.assertIn("ATL Called Hitter", body)
        stack = body.split("data-stack", 1)[1].split("<form", 1)[0]
        self.assertIn("ATL Called Hitter", stack)
        self.assertNotIn(sent.name, stack)

    def test_another_owner_cannot_save_remaining_away_lineups(self):
        lineup = self.roster.lineup()
        refused = self.as_user(self.other_owner).post(AWAY_URL, away_form(lineup, lineup))
        self.assertEqual(refused.status_code, 403)
        self.plan.refresh_from_db()
        self.assertEqual(self.plan.away_lineup_vs_rhp, [])
