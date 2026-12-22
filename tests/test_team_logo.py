# ABOUTME: Tests for a club's logo: the optional uploaded SVG and the built-in lettering behind it.
# ABOUTME: An upload wins, every league club has built-in art served from this site, and pages show the logo.

from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase

from tests import plan_fixtures
from ulmg import models, team_logo
from ulmg.admin import TeamAdmin

# The sixteen clubs the league site listed in December 2026.
LEAGUE_CLUBS = (
    "ABQ", "ATL", "BEL", "CAR", "CHI", "CIN", "CLE", "DCM",
    "DEL", "HCH", "KCB", "LNG", "LOU", "PEN", "PIT", "STL",
)

SVG = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><circle cx="5" cy="5" r="4"/></svg>'


def _svg(name="crackers.svg"):
    return SimpleUploadedFile(name, SVG, content_type="image/svg+xml")


class TeamLogoFieldTest(TestCase):
    def setUp(self):
        self.team = models.Team.objects.create(abbreviation="ATL", city="Atlanta", nickname="Crackers")

    def test_a_team_can_have_no_logo(self):
        self.team.full_clean()
        self.assertFalse(self.team.logo)

    def test_an_svg_is_stored_on_the_team(self):
        self.team.logo = _svg()
        self.team.full_clean()
        self.team.save()
        self.team.refresh_from_db()
        self.assertTrue(self.team.logo.name.endswith(".svg"))
        self.assertIn(b"<svg", self.team.logo.read())

    def test_a_file_that_is_not_an_svg_is_rejected(self):
        self.team.logo = SimpleUploadedFile("notes.txt", b"hello", content_type="text/plain")
        with self.assertRaises(ValidationError):
            self.team.full_clean()
        self.team.logo = SimpleUploadedFile("crackers.svg", b"not a picture", content_type="image/svg+xml")
        with self.assertRaises(ValidationError):
            self.team.full_clean()

    def test_the_logo_is_on_the_team_admin(self):
        fields = [name for _title, opts in TeamAdmin.fieldsets for name in opts["fields"]]
        self.assertIn("logo", fields)


class TeamLogoPageTest(TestCase):
    def setUp(self):
        self.team = models.Team.objects.create(
            abbreviation="ATL", city="Atlanta", nickname="Crackers", division="Rickey",
        )
        self.client = Client()

    def test_the_team_header_shows_the_built_in_logo_until_one_is_uploaded(self):
        body = self.client.get("/teams/atl/schedule/2027/").content.decode()
        self.assertIn("Atlanta Crackers", body)
        self.assertIn('class="team-logo', body)
        self.assertIn('src="/team-logos/atl.svg"', body)

    def test_a_club_with_no_art_at_all_has_no_header_logo(self):
        models.Team.objects.create(abbreviation="WCH", city="Wichita", nickname="Wings", division="Rickey")
        body = self.client.get("/teams/wch/schedule/2027/").content.decode()
        self.assertIn("Wichita Wings", body)
        self.assertNotIn("team-logo", body)

    def test_the_team_header_shows_the_uploaded_logo(self):
        self.team.logo = _svg("atl.svg")
        self.team.save()
        body = self.client.get("/teams/atl/schedule/2027/").content.decode()
        self.assertIn('class="team-logo', body)
        self.assertIn(self.team.logo.url, body)
        self.assertIn("Atlanta Crackers logo", body)


class BuiltInLogoTest(TestCase):
    def test_every_league_club_has_built_in_art(self):
        for abbreviation in LEAGUE_CLUBS:
            with self.subTest(abbreviation):
                self.assertEqual(team_logo.built_in_logo_url(abbreviation), f"/team-logos/{abbreviation.lower()}.svg")
                path = team_logo.BUILT_IN_DIR / f"{abbreviation.lower()}.svg"
                upload = SimpleUploadedFile(path.name, path.read_bytes(), content_type="image/svg+xml")
                team_logo.validate_team_logo(upload)

    def test_a_club_without_art_has_no_built_in_logo(self):
        self.assertEqual(team_logo.built_in_logo_url("WCH"), "")
        self.assertEqual(team_logo.built_in_logo_url(""), "")
        self.assertEqual(team_logo.built_in_logo_url(None), "")

    def test_the_uploaded_logo_wins_over_the_built_in_one(self):
        team = models.Team.objects.create(abbreviation="ATL", city="Atlanta", nickname="Crackers")
        self.assertEqual(team.logo_url, "/team-logos/atl.svg")
        team.logo = _svg("atl.svg")
        team.save()
        self.assertEqual(team.logo_url, team.logo.url)
        self.assertNotEqual(team.logo_url, "/team-logos/atl.svg")


class BuiltInLogoServingTest(TestCase):
    def test_anyone_can_load_a_built_in_logo_from_this_site(self):
        response = self.client.get("/team-logos/atl.svg")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "image/svg+xml")
        self.assertIn("max-age", response["Cache-Control"])
        self.assertIn(b"<svg", response.content)

    def test_a_club_without_art_is_not_found(self):
        self.assertEqual(self.client.get("/team-logos/wch.svg").status_code, 404)
        self.assertEqual(self.client.get("/team-logos/ATL.svg").status_code, 404)


class TeamMarkOnPagesTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        plan_fixtures.create_season()

    def test_the_schedule_sets_each_opponents_logo_beside_its_letters(self):
        body = self.client.get(f"/teams/atl/schedule/{plan_fixtures.SEASON}/").content.decode()
        self.assertIn('class="team-mark"', body)
        self.assertIn('src="/team-logos/pit.svg"', body)

    def test_the_standings_set_each_clubs_logo_beside_its_letters(self):
        body = self.client.get(f"/standings/{plan_fixtures.SEASON}/").content.decode()
        for abbreviation in ("atl", "cle", "chi", "pen"):
            self.assertIn(f'<img src="/team-logos/{abbreviation}.svg" alt="" class="team-mark"', body)

    def test_a_club_without_art_shows_just_its_letters(self):
        body = self.client.get(f"/standings/{plan_fixtures.SEASON}/").content.decode()
        self.assertIn("ADK", body)
        self.assertNotIn("/team-logos/adk.svg", body)
