# ABOUTME: Tests for year and stats-level filters on team roster pages.
# ABOUTME: Ensures default view uses current season only and honors explicit filters.

from django.contrib.auth.models import User
from django.test import Client, TestCase, override_settings

from ulmg import models, utils


@override_settings(CURRENT_SEASON=2026, CURRENT_SEASON_TYPE="midseason")
class TeamStatFiltersTestCase(TestCase):
    def setUp(self):
        self.client = Client()
        self.user = User.objects.create_user(username="mgr", password="secret")
        self.owner = models.Owner.objects.create(user=self.user, name="Manager")
        self.team = models.Team.objects.create(
            city="Test City",
            abbreviation="TST",
            nickname="Testers",
            owner_obj=self.owner,
        )
        self.player = models.Player.objects.create(
            name="Stat Filter Guy",
            position="IF",
            level="A",
            team=self.team,
        )
        models.PlayerStatSeason.objects.create(
            player=self.player,
            season=2025,
            classification="1-mlb",
            level="MLB",
            hit_stats={"pa": 500, "avg": 0.300, "k_pct": 0.20, "bb_pct": 0.10},
            is_career=False,
        )
        models.PlayerStatSeason.objects.create(
            player=self.player,
            season=2025,
            classification="2-milb",
            level="AAA",
            hit_stats={"pa": 100, "avg": 0.250, "k_pct": 0.20, "bb_pct": 0.10},
            is_career=False,
        )
        models.PlayerStatSeason.objects.create(
            player=self.player,
            season=2024,
            classification="1-mlb",
            level="MLB",
            hit_stats={"pa": 600, "avg": 0.280, "k_pct": 0.20, "bb_pct": 0.10},
            is_career=False,
        )

    def test_default_shows_current_season_only_not_prior_year(self):
        self.client.login(username="mgr", password="secret")
        response = self.client.get("/teams/tst/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Stat Filter Guy")
        self.assertNotContains(response, 'data-value="500"')
        self.assertNotContains(response, 'data-value="600"')

    def test_explicit_season_shows_that_year_stats(self):
        self.client.login(username="mgr", password="secret")
        response = self.client.get("/teams/tst/?season=2024")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-value="600"')

    def test_no_classification_prefers_higher_level(self):
        self.client.login(username="mgr", password="secret")
        response = self.client.get("/teams/tst/?season=2025")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-value="500"')
        self.assertNotContains(response, 'data-value="100"')

    def test_classification_filter_limits_stats_level(self):
        self.client.login(username="mgr", password="secret")
        response = self.client.get("/teams/tst/?season=2025&classification=2-milb")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-value="100"')
        self.assertNotContains(response, 'data-value="500"')

    def test_team_page_includes_stat_filter_form(self):
        self.client.login(username="mgr", password="secret")
        response = self.client.get("/teams/tst/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'name="season"')
        self.assertContains(response, 'name="classification"')
        self.assertContains(response, "Stats Level")


@override_settings(CURRENT_SEASON=2026, CURRENT_SEASON_TYPE="midseason")
class TeamProjectionAndSimStatFiltersTestCase(TestCase):
    def setUp(self):
        self.client = Client()
        self.user = User.objects.create_user(username="mgr", password="secret")
        self.owner = models.Owner.objects.create(user=self.user, name="Manager")
        self.team = models.Team.objects.create(
            city="Test City",
            abbreviation="TST",
            nickname="Testers",
            owner_obj=self.owner,
        )
        self.player = models.Player.objects.create(
            name="Projection Guy",
            position="IF",
            level="A",
            team=self.team,
        )
        models.PlayerStatSeason.objects.create(
            player=self.player,
            season=2026,
            classification="1-mlb",
            level="MLB",
            hit_stats={"pa": 500, "avg": 0.300, "k_pct": 0.20, "bb_pct": 0.10},
            is_career=False,
        )
        models.PlayerStatSeason.objects.create(
            player=self.player,
            season=2027,
            classification="7-steamer",
            hit_stats={"pa": 610, "avg": 0.280, "k_pct": 0.20, "bb_pct": 0.10},
            is_career=False,
        )
        models.PlayerStatSeason.objects.create(
            player=self.player,
            season=2027,
            classification="8-oopsy",
            hit_stats={"pa": 590, "avg": 0.270, "k_pct": 0.20, "bb_pct": 0.10},
            is_career=False,
        )
        models.PlayerStatSeason.objects.create(
            player=self.player,
            season=2026,
            classification="6-ulmg",
            hit_stats={"pa": 42, "avg": 0.310, "k_pct": 0.20, "bb_pct": 0.10},
            is_career=False,
        )
        models.PlayerStatSeason.objects.create(
            player=self.player,
            season=2019,
            classification="6-ulmg",
            hit_stats={"pa": 77, "avg": 0.250, "k_pct": 0.20, "bb_pct": 0.10},
            is_career=False,
        )
        self.client.login(username="mgr", password="secret")

    def test_team_page_offers_projection_year_and_projection_and_sim_levels(self):
        response = self.client.get("/teams/tst/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'value="2027"')
        self.assertContains(response, 'value="2019"')
        self.assertContains(response, 'value="7-steamer"')
        self.assertContains(response, 'value="8-oopsy"')
        self.assertContains(response, 'value="6-ulmg"')
        self.assertContains(response, ">Steamer<")
        self.assertContains(response, ">OOPSY<")
        self.assertContains(response, ">ULMG<")

    def test_default_roster_still_shows_the_mlb_line(self):
        response = self.client.get("/teams/tst/")
        self.assertContains(response, 'data-value="500"')
        self.assertNotContains(response, 'data-value="42"')
        self.assertNotContains(response, 'data-value="610"')

    def test_selecting_steamer_shows_the_projection(self):
        response = self.client.get("/teams/tst/?season=2027&classification=7-steamer")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-value="610"')
        self.assertNotContains(response, 'data-value="500"')
        self.assertNotContains(response, 'data-value="590"')
        self.assertContains(response, "Steamer")

    def test_selecting_oopsy_shows_the_projection(self):
        response = self.client.get("/teams/tst/?season=2027&classification=8-oopsy")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-value="590"')
        self.assertNotContains(response, 'data-value="610"')

    def test_selecting_ulmg_shows_the_sim_season_line(self):
        response = self.client.get("/teams/tst/?season=2026&classification=6-ulmg")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-value="42"')
        self.assertNotContains(response, 'data-value="500"')
        self.assertContains(response, "ULMG")

    def test_selecting_a_sim_season_we_have_shows_that_year(self):
        response = self.client.get("/teams/tst/?season=2019&classification=6-ulmg")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-value="77"')
        self.assertNotContains(response, 'data-value="42"')

    def test_print_sheet_follows_the_projection_and_sim_filters(self):
        steamer = self.client.get("/teams/tst/print/?season=2027&classification=7-steamer")
        self.assertEqual(steamer.status_code, 200)
        self.assertContains(steamer, "610")
        self.assertContains(steamer, "Steamer")
        self.assertNotContains(steamer, "500")

        sim = self.client.get("/teams/tst/print/?season=2026&classification=6-ulmg")
        self.assertEqual(sim.status_code, 200)
        self.assertContains(sim, "42")
        self.assertContains(sim, "ULMG")
        self.assertNotContains(sim, "500")


class ParseTeamRosterStatFiltersTestCase(TestCase):
    @override_settings(CURRENT_SEASON=2026, CURRENT_SEASON_TYPE="midseason")
    def test_defaults_to_current_season_without_params(self):
        request = type("Req", (), {"GET": {}})()
        season, classification = utils.parse_team_roster_stat_filters(request)
        self.assertEqual(season, 2026)
        self.assertIsNone(classification)

    @override_settings(CURRENT_SEASON=2026, CURRENT_SEASON_TYPE="midseason")
    def test_parses_explicit_season_and_classification(self):
        request = type("Req", (), {"GET": {"season": "2024", "classification": "3-npb"}})()
        season, classification = utils.parse_team_roster_stat_filters(request)
        self.assertEqual(season, 2024)
        self.assertEqual(classification, "3-npb")

    @override_settings(CURRENT_SEASON=2026, CURRENT_SEASON_TYPE="midseason")
    def test_rejects_season_not_in_picker_choices(self):
        request = type("Req", (), {"GET": {"season": "1999"}})()
        season, classification = utils.parse_team_roster_stat_filters(request)
        self.assertEqual(season, 2026)
        self.assertIsNone(classification)

    @override_settings(CURRENT_SEASON=2026, CURRENT_SEASON_TYPE="midseason")
    def test_ignores_invalid_classification(self):
        request = type("Req", (), {"GET": {"classification": "invalid"}})()
        season, classification = utils.parse_team_roster_stat_filters(request)
        self.assertEqual(season, 2026)
        self.assertIsNone(classification)

    @override_settings(CURRENT_SEASON=2026, CURRENT_SEASON_TYPE="midseason")
    def test_accepts_projection_year_and_projection_classifications(self):
        request = type("Req", (), {"GET": {"season": "2027", "classification": "7-steamer"}})()
        season, classification = utils.parse_team_roster_stat_filters(request)
        self.assertEqual(season, 2027)
        self.assertEqual(classification, "7-steamer")

        request = type("Req", (), {"GET": {"season": "2027", "classification": "8-oopsy"}})()
        season, classification = utils.parse_team_roster_stat_filters(request)
        self.assertEqual(season, 2027)
        self.assertEqual(classification, "8-oopsy")

    @override_settings(CURRENT_SEASON=2026, CURRENT_SEASON_TYPE="midseason")
    def test_accepts_sim_classification_and_a_sim_season_we_have(self):
        player = models.Player.objects.create(name="Sim Year Guy", position="OF", level="B")
        models.PlayerStatSeason.objects.create(
            player=player,
            season=2019,
            classification="6-ulmg",
            hit_stats={"pa": 10},
            is_career=False,
        )
        request = type("Req", (), {"GET": {"season": "2019", "classification": "6-ulmg"}})()
        season, classification = utils.parse_team_roster_stat_filters(request)
        self.assertEqual(season, 2019)
        self.assertEqual(classification, "6-ulmg")

    @override_settings(CURRENT_SEASON=2026, CURRENT_SEASON_TYPE="midseason")
    def test_year_choices_include_the_projection_year_and_sim_seasons_we_have(self):
        self.assertIn(2027, utils.get_stat_season_year_choices())
        self.assertNotIn(2019, utils.get_stat_season_year_choices())
        player = models.Player.objects.create(name="Old Sim Guy", position="OF", level="B")
        models.PlayerStatSeason.objects.create(
            player=player,
            season=2019,
            classification="6-ulmg",
            hit_stats={"pa": 10},
            is_career=False,
        )
        self.assertIn(2019, utils.get_stat_season_year_choices())
