# ABOUTME: Tests for the printer-friendly team roster sheet.
# ABOUTME: The team page links to it, and the sheet lists the same players without site chrome.

from django.contrib.auth.models import User
from django.test import Client, TestCase, override_settings

from ulmg import models


@override_settings(CURRENT_SEASON=2026, CURRENT_SEASON_TYPE="midseason")
class TeamRosterPrintTestCase(TestCase):
    def setUp(self):
        self.client = Client()
        self.user = User.objects.create_user(username="mgr", password="secret")
        self.owner = models.Owner.objects.create(user=self.user, name="Manager")
        self.team = models.Team.objects.create(
            city="Test City",
            abbreviation="TST",
            nickname="Testers",
            division="Rickey",
            owner_obj=self.owner,
        )
        self.hitter = models.Player.objects.create(
            name="Sheet Hitter",
            first_name="Sheet",
            last_name="Hitter",
            position="OF",
            level="A",
            team=self.team,
            raw_age=28,
            bats="L",
            throws="R",
            is_ulmg_mlb_roster=True,
        )
        models.PlayerStatSeason.objects.create(
            player=self.hitter,
            season=2026,
            classification="1-mlb",
            level="MLB",
            hit_stats={
                "pa": 412,
                "avg": 0.312,
                "obp": 0.380,
                "slg": 0.510,
                "hr": 18,
                "sb": 9,
                "k_pct": 0.18,
                "bb_pct": 0.10,
                "wrc_plus": 128,
                "war": 4.2,
            },
            is_career=False,
        )
        models.PlayerStatSeason.objects.create(
            player=self.hitter,
            season=2026,
            classification="2-milb",
            level="AAA",
            hit_stats={
                "pa": 88,
                "avg": 0.250,
                "obp": 0.320,
                "slg": 0.400,
                "hr": 2,
                "sb": 1,
                "k_pct": 0.22,
                "bb_pct": 0.08,
                "wrc_plus": 90,
                "war": 0.4,
            },
            is_career=False,
        )
        models.PlayerStatSeason.objects.create(
            player=self.hitter,
            season=2024,
            classification="1-mlb",
            level="MLB",
            hit_stats={
                "pa": 600,
                "avg": 0.280,
                "obp": 0.350,
                "slg": 0.480,
                "hr": 30,
                "sb": 4,
                "k_pct": 0.20,
                "bb_pct": 0.09,
                "wrc_plus": 110,
                "war": 3.1,
            },
            is_career=False,
        )
        self.pitcher = models.Player.objects.create(
            name="Sheet Pitcher",
            first_name="Sheet",
            last_name="Pitcher",
            position="P",
            level="V",
            team=self.team,
            raw_age=31,
            throws="L",
            is_ulmg_aaa_roster=True,
        )
        models.PlayerStatSeason.objects.create(
            player=self.pitcher,
            season=2026,
            classification="1-mlb",
            pitch_stats={
                "ip": 142.1,
                "gs": 20,
                "era": 3.21,
                "whip": 1.15,
                "k_9": 9.4,
                "xfip": 3.55,
                "war": 2.8,
            },
            is_career=False,
        )
        self.client.login(username="mgr", password="secret")

    def test_print_roster_requires_login(self):
        response = Client().get("/teams/tst/print/")
        self.assertEqual(response.status_code, 302)

    def test_team_page_links_to_the_print_sheet(self):
        response = self.client.get("/teams/tst/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'href="/teams/tst/print/"')
        self.assertContains(response, "Print roster")

    def test_print_link_keeps_the_stat_filters(self):
        response = self.client.get("/teams/tst/?season=2024&classification=1-mlb")
        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            'href="/teams/tst/print/?season=2024&amp;classification=1-mlb"',
        )

    def test_print_sheet_lists_roster_without_site_chrome(self):
        response = self.client.get("/teams/tst/print/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Test City Testers")
        self.assertContains(response, "Rickey division")
        self.assertContains(response, "Manager")
        self.assertContains(response, "2026 stats")
        self.assertContains(response, "Sheet Hitter")
        self.assertContains(response, "L/R")
        self.assertContains(response, "412")
        self.assertContains(response, ".312")
        self.assertContains(response, "128")
        self.assertContains(response, "Sheet Pitcher")
        self.assertContains(response, "142.1")
        self.assertContains(response, "3.21")
        self.assertContains(response, "@page")
        self.assertContains(response, "letter landscape")
        self.assertContains(response, 'class="no-print"')
        self.assertContains(response, 'class="table-wrap"')
        self.assertNotContains(response, "Filter Players")
        self.assertNotContains(response, "THE ULMG")
        self.assertNotContains(response, 'data-action="to_mlb"')
        self.assertNotContains(response, 'name="season"')

        content = response.content.decode()
        hitter_row = content[content.find("Sheet Hitter") : content.find("Sheet Hitter") + 800]
        self.assertIn(">MLB<", hitter_row)
        pitcher_row = content[content.find("Sheet Pitcher") : content.find("Sheet Pitcher") + 800]
        self.assertIn(">AAA<", pitcher_row)

    def test_print_sheet_uses_the_same_stat_filters_as_the_roster(self):
        prior = self.client.get("/teams/tst/print/?season=2024")
        self.assertEqual(prior.status_code, 200)
        self.assertContains(prior, "2024 stats")
        self.assertContains(prior, "600")
        self.assertNotContains(prior, "412")

        minors = self.client.get("/teams/tst/print/?classification=2-milb")
        self.assertEqual(minors.status_code, 200)
        self.assertContains(minors, "88")
        self.assertNotContains(minors, "412")

    def test_opening_the_sheet_from_the_team_page(self):
        team_page = self.client.get("/teams/tst/")
        self.assertContains(team_page, 'href="/teams/tst/print/"')
        sheet = self.client.get("/teams/tst/print/")
        self.assertEqual(sheet.status_code, 200)
        self.assertContains(sheet, "Sheet Hitter")
        self.assertContains(sheet, "Sheet Pitcher")
        self.assertContains(sheet, "window.print()")
