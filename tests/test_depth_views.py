# ABOUTME: Playing time on the rotation and bullpen pages: managers plan starts and bullpen innings, and read the gaps.
# ABOUTME: Anyone can read it. Only the owner and the commissioner can save a spot. The depth-chart address opens the lineups, which have no panel.

from django.contrib.auth.models import AnonymousUser, User
from django.template.loader import render_to_string
from django.test import Client, TestCase

from tests.test_depth import SEASON, make_player, make_team
from ulmg import models, plans, utils


def make_owner(username, team):
    user = User.objects.create_user(username, f"{username}@example.com", "password")
    owner = models.Owner.objects.create(user=user, name=username, email=user.email)
    team.owner_obj = owner
    team.save()
    return user


def section(body, code):
    return body.split(f'data-bucket="{code}"', 1)[1].split('data-bucket="', 1)[0]


class PlayingTimePagesTest(TestCase):
    def setUp(self):
        self.atl = make_team("ATL")
        self.car = make_team("CAR")
        self.strider = make_player(self.atl, "Spencer Strider", position="P")
        self.ohtani = make_player(self.atl, "Shohei Ohtani", position="IF-P")
        self.owner = make_owner("atl", self.atl)
        self.other = make_owner("car", self.car)
        self.commissioner = User.objects.create_superuser("commish", "commish@example.com", "password")
        self.client = Client()
        self.lineups = f"/teams/atl/plan/1/{SEASON}/"
        self.edit = f"/teams/atl/plan/1/{SEASON}/edit/"
        self.rotation = f"/teams/atl/plan/1/{SEASON}/rotation/"
        self.bullpen = f"/teams/atl/plan/1/{SEASON}/bullpen/"

    def sign_in(self, user):
        self.client.force_login(user)
        return self.client

    def save(self, url, bucket, rows=(), player=None, amount="", unlimited=False):
        """Post one spot. rows are (assignment, amount, unlimited, remove)."""
        data = {"action": "spot", "bucket": bucket, "assignment": []}
        for row, row_amount, row_unlimited, remove in rows:
            data["assignment"].append(row.id)
            data[f"amount_{row.id}"] = row_amount
            if row_unlimited:
                data[f"unlimited_{row.id}"] = "on"
            if remove:
                data[f"remove_{row.id}"] = "on"
        if player is not None:
            data["player"] = player.id
            data["amount"] = amount
            if unlimited:
                data["unlimited"] = "on"
        return self.client.post(url, data, follow=True)

    def test_the_depth_chart_address_opens_the_lineups_and_the_tab_is_gone(self):
        year = utils.league_season()
        self.assertRedirects(self.client.get("/teams/atl/depth/"), f"/teams/atl/depth/{year}/", fetch_redirect_response=False)
        self.assertRedirects(
            self.client.get(f"/teams/atl/depth/{SEASON}/"),
            f"/teams/atl/plan/{plans.current_half()}/{SEASON}/",
            fetch_redirect_response=False,
        )
        self.assertEqual(self.client.get("/teams/nope/depth/").status_code, 404)
        tabs = render_to_string(
            "includes/game_tabs.html",
            {"team": self.atl, "game_section": "lineups", "schedule_season": SEASON, "season_half": "1h", "user": AnonymousUser()},
        )
        self.assertNotIn("Depth charts", tabs)
        self.assertNotIn("/depth/", tabs)

    def test_the_lineup_pages_have_no_playing_time_panel(self):
        # Fill-ins under the lineup cards split a spot's plate appearances instead.
        body = self.client.get(self.lineups).content.decode()
        self.assertNotIn('id="playing-time"', body)
        self.assertNotIn("Playing time by position", body)
        self.sign_in(self.owner)
        edit = self.client.get(self.edit).content.decode()
        self.assertNotIn('id="playing-time"', edit)
        self.assertNotIn('data-bucket="SS"', edit)

    def test_anyone_reads_the_planned_starts_without_a_form(self):
        body = self.client.get(self.rotation).content.decode()
        self.assertIn('id="playing-time"', body)
        self.assertIn("Planned starts", body)
        self.assertNotIn('name="action"', body)

    def test_one_save_changes_a_number_marks_the_rest_and_drops_a_row(self):
        self.sign_in(self.owner)
        self.save(self.rotation, "SP", player=self.strider, amount="30")
        self.save(self.rotation, "SP", player=self.ohtani, amount="20")
        strider = models.DepthAssignment.objects.get(player=self.strider)
        ohtani = models.DepthAssignment.objects.get(player=self.ohtani)
        page = self.save(self.rotation, "SP", rows=[(strider, "", True, False), (ohtani, "20", False, True)])
        first = section(page.content.decode(), "SP")
        self.assertIn('data-state="covered"', first)
        self.assertEqual(list(models.DepthAssignment.objects.values_list("player__name", "unlimited")), [("Spencer Strider", True)])

    def test_a_bad_row_saves_nothing_in_the_spot(self):
        self.sign_in(self.owner)
        self.save(self.rotation, "SP", player=self.strider, amount="30")
        strider = models.DepthAssignment.objects.get()
        page = self.save(self.rotation, "SP", rows=[(strider, "25", False, False)], player=self.ohtani, amount="lots")
        self.assertEqual(page.status_code, 400)
        self.assertContains(page, "Shohei Ohtani: Starts have to be a whole number.", status_code=400)
        self.assertEqual(models.DepthAssignment.objects.get().amount, 30)

    def test_a_stranger_stays_off_the_team(self):
        self.sign_in(self.owner)
        stranger = make_player(self.car, "Zack Wheeler", position="P")
        refused = self.save(self.rotation, "SP", player=stranger, amount="10")
        self.assertContains(refused, "is not on ATL", status_code=400)
        self.assertEqual(models.DepthAssignment.objects.count(), 0)

    def test_a_pitching_spot_names_the_hand_and_the_card_xfip(self):
        models.PlayerStatSeason.objects.create(
            player=self.strider, season=SEASON - 1, classification="1-mlb", pitch_stats={"xfip": 2.85}
        )
        self.sign_in(self.owner)
        body = self.client.get(self.rotation).content.decode()
        self.assertIn("Spencer Strider · RHP · 2.85 xFIP", section(body, "SP"))
        self.assertIn("Shohei Ohtani · RHP", section(body, "SP"))

    def test_planned_starts_live_on_the_rotation_page(self):
        self.sign_in(self.owner)
        page = self.save(self.rotation, "SP", player=self.strider, amount="30")
        body = page.content.decode()
        self.assertIn("Planned starts", body)
        self.assertIn("132 starts in turn", section(body, "SP"))
        self.assertIn("Rotation starters with no number take the other 132 starts in turn.", section(body, "SP"))
        self.assertNotIn('data-bucket="SS"', body)
        self.assertNotIn('data-bucket="RP"', body)

    def test_planned_innings_live_on_the_bullpen_page(self):
        self.sign_in(self.owner)
        page = self.save(self.bullpen, "RP", player=self.ohtani, amount="100")
        body = page.content.decode()
        self.assertIn("Planned bullpen innings", body)
        self.assertIn("495 IP by role", section(body, "RP"))
        self.assertIn("Relievers with no number pitch the other 495 innings.", section(body, "RP"))
        self.assertNotIn('data-bucket="SP"', body)

    def test_another_owner_and_a_logged_out_visitor_cannot_save(self):
        data = {"action": "spot", "bucket": "SP", "player": self.strider.id, "amount": "10"}
        self.assertEqual(self.client.post(self.rotation, data).status_code, 403)
        self.assertEqual(self.client.post(self.bullpen, dict(data, bucket="RP")).status_code, 403)
        self.sign_in(self.other)
        self.assertEqual(self.client.post(self.rotation, data).status_code, 403)
        self.assertEqual(models.DepthAssignment.objects.count(), 0)

    def test_the_commissioner_can_plan_a_teams_starts(self):
        self.sign_in(self.commissioner)
        page = self.save(self.rotation, "SP", player=self.strider, amount="30")
        self.assertContains(page, "132 starts in turn")
        self.assertEqual(models.DepthAssignment.objects.get().player, self.strider)
