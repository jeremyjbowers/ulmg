# ABOUTME: Tests for the SVG logo field on a team.
# ABOUTME: The file is optional, it has to be an SVG, and the team header shows it.

from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase

from ulmg import models
from ulmg.admin import TeamAdmin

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

    def test_the_team_header_omits_the_logo_until_one_is_uploaded(self):
        body = self.client.get("/teams/atl/schedule/2027/").content.decode()
        self.assertIn("Atlanta Crackers", body)
        self.assertNotIn("team-logo", body)

    def test_the_team_header_shows_the_uploaded_logo(self):
        self.team.logo = _svg("atl.svg")
        self.team.save()
        body = self.client.get("/teams/atl/schedule/2027/").content.decode()
        self.assertIn('class="team-logo', body)
        self.assertIn(self.team.logo.url, body)
        self.assertIn("Atlanta Crackers logo", body)
