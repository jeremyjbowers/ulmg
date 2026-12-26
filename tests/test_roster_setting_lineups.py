# ABOUTME: A 30-man set from the team page after the half starts still belongs on home lineup cards.
# ABOUTME: A paired-move call-up stays road-only, and a refused save does not wipe a lineup that already filed.

from django.contrib.auth.models import User
from django.test import Client, TestCase, override_settings

from ulmg import models, plans, roster_moves
from tests.plan_fixtures import SEASON, Roster, create_hitter, create_season
from tests.test_half_plan_views import EDIT_URL, create_owner, form_data


def team(abbreviation):
    return models.Team.objects.get(abbreviation=abbreviation)


@override_settings(
    CURRENT_SEASON=SEASON,
    CURRENT_SEASON_TYPE="midseason",
    TEAM_SEASON_HALF="1h",
    TEAM_ROSTER_TAB=True,
)
class RosterSettingLineupTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        create_season()
        cls.atl = team("ATL")
        cls.roster = Roster(cls.atl)
        cls.owner = create_owner("atl_roster_setting", cls.atl)
        cls.commissioner = User.objects.create_superuser(
            "commish_roster_setting", "c@example.com", "password"
        )

    def setUp(self):
        self.plan = self.roster.file()
        self.smith = create_hitter(self.atl, "Cam Smith", defense={"LF": 1.0}, roster=False)
        self.smith.is_ulmg_aaa_roster = True
        self.smith.save()
        self.walls = create_hitter(
            self.atl, "Taylor Walls", position="SS", defense={"SS": 1.0}, roster=False
        )
        self.walls.is_ulmg_aaa_roster = True
        self.walls.save()

    def start_half(self):
        roster_moves.make_move(
            self.atl, self._spare_arm(), self.roster.relievers[1], season=SEASON, half=1
        )

    def _spare_arm(self):
        from tests.test_roster_moves import create_aaa_pitcher

        return create_aaa_pitcher(self.atl, "ATL Spare Arm")

    def place_on_mlb(self, player):
        client = Client()
        client.force_login(self.commissioner)
        response = client.get(f"/api/v1/player/{player.id}/to_mlb/")
        self.assertEqual(response.content, b"ok")
        player.refresh_from_db()

    def lineup_with(self, player, spot):
        lineup = self.roster.lineup()
        lineup[spot] = {"order": spot + 1, "player": player, "position": lineup[spot]["position"]}
        return lineup

    def test_a_30_man_set_after_the_half_starts_can_play_home_and_file_lineups(self):
        self.start_half()
        self.place_on_mlb(self.smith)
        self.place_on_mlb(self.walls)

        rosters = roster_moves.HalfRosters(self.atl, SEASON, 1)
        self.assertIn(self.smith.id, rosters.road)
        self.assertIn(self.smith.id, rosters.home)
        self.assertIn(self.walls.id, rosters.home)
        snapshot = models.HalfRosterSnapshotPlayer.objects.get(
            snapshot__season=SEASON, snapshot__half=1, player=self.smith
        )
        self.assertTrue(snapshot.is_ulmg_mlb_roster)
        self.assertFalse(snapshot.is_ulmg_aaa_roster)

        vs_lhp = self.lineup_with(self.smith, 5)
        vs_rhp = self.lineup_with(self.walls, 4)
        plans.save_lineups(self.plan, lineup_vs_lhp=vs_lhp, lineup_vs_rhp=vs_rhp)
        self.plan.refresh_from_db()
        self.assertIn(self.smith.id, [entry["player"] for entry in self.plan.lineup_vs_lhp])
        self.assertIn(self.walls.id, [entry["player"] for entry in self.plan.lineup_vs_rhp])

        home = next(
            game
            for game in plans.half_games(self.atl, SEASON, 1).values()
            if game.series.home_team_id == self.atl.id
        )
        side = plans.game_sheet(home)["home"]
        names = [player.name for player, _ in side["lineup"]]
        self.assertTrue("Cam Smith" in names or "Taylor Walls" in names)

    def test_reloading_the_editor_keeps_a_saved_30_man_lineup(self):
        self.start_half()
        self.place_on_mlb(self.smith)
        vs_lhp = self.lineup_with(self.smith, 5)
        client = Client()
        client.force_login(self.owner)
        posted = form_data(self.roster, vs_lhp=vs_lhp, vs_rhp=vs_lhp)
        saved = client.post(EDIT_URL, posted, follow=True)
        self.assertEqual(saved.status_code, 200)
        self.assertIn("Saved the half 1 lineups", saved.content.decode())

        again = client.get(EDIT_URL)
        self.assertEqual(again.status_code, 200)
        body = again.content.decode()
        self.assertIn(f'name="vs_lhp_player_6" value="{self.smith.id}"', body)
        self.plan.refresh_from_db()
        self.assertEqual(len(self.plan.lineup_vs_lhp), 9)
        self.assertIn(self.smith.id, [entry["player"] for entry in self.plan.lineup_vs_lhp])

    def test_a_paired_move_call_up_stays_off_the_half_lineup_editor(self):
        self.start_half()
        roster_moves.make_move(
            self.atl, self.smith, self.roster.bench[1], season=SEASON, half=1
        )
        client = Client()
        client.force_login(self.owner)
        body = client.get(EDIT_URL).content.decode()
        self.assertIn("A call-up bats on the", body)
        stack = body.split("data-stack", 1)[1].split("<form", 1)[0]
        self.assertNotIn("Cam Smith", stack)
        self.assertIn("ATL Catcher", stack)

        away = client.get(f"/teams/atl/plan/1/{SEASON}/away/").content.decode()
        away_stack = away.split("data-stack", 1)[1].split("<form", 1)[0]
        self.assertIn("Cam Smith", away_stack)

    def test_a_refused_lineup_save_leaves_the_filed_cards_alone(self):
        self.start_half()
        roster_moves.make_move(
            self.atl, self.smith, self.roster.bench[1], season=SEASON, half=1
        )
        filed = list(self.plan.lineup_vs_lhp)
        vs_lhp = self.lineup_with(self.smith, 5)
        client = Client()
        client.force_login(self.owner)
        refused = client.post(EDIT_URL, form_data(self.roster, vs_lhp=vs_lhp, vs_rhp=vs_lhp))
        self.assertEqual(refused.status_code, 400)
        self.assertIn("call-up and can be planned into road games only", refused.content.decode())

        self.plan.refresh_from_db()
        self.assertEqual(self.plan.lineup_vs_lhp, filed)
        reload_page = client.get(EDIT_URL).content.decode()
        self.assertIn(f'name="vs_lhp_player_1" value="{self.roster.catcher.id}"', reload_page)
        self.assertNotIn(f'name="vs_lhp_player_6" value="{self.smith.id}"', reload_page)
