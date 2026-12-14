# ABOUTME: Tests that a club's home park shows on its card.
# ABOUTME: The home page cards and the team page header name the park, and a club with no park stays as it is.

from django.contrib.auth.models import User
from django.test import TestCase

from ulmg import models


def _park(name, venue_id):
    return models.Venue.objects.create(
        name=name,
        mlb_team="Club",
        mlb_venue_id=venue_id,
        mlb_venue_url=f"https://example.test/{venue_id}",
    )


class TeamStadiumPagesTest(TestCase):
    def setUp(self):
        user = User.objects.create_user(username="mgr", password="secret")
        self.client.force_login(user)
        self.boston = models.Team.objects.create(
            city="Boston", abbreviation="BOS", nickname="Braves", division="East",
        )
        self.boston.home_field = _park("Fenway Park", "4")
        self.boston.save()
        self.chicago = models.Team.objects.create(
            city="Chicago", abbreviation="CHI", nickname="Scofflaws", division="East",
        )

    def _card_header(self, body, abbreviation):
        marker = f'href="/teams/{abbreviation}/" class="hover:text-blue-600"'
        chunk = body.split(marker, 1)[1]
        return chunk.split("</h3>", 1)[1].split("grid grid-cols-2", 1)[0]

    def _team_header(self, body, name):
        return body.split(name, 1)[1].split("ULMG record", 1)[0]

    def test_the_home_page_card_names_the_park(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        header = self._card_header(response.content.decode(), "bos")
        self.assertIn("Fenway Park", header)

    def test_a_home_page_card_with_no_park_stays_plain(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        header = self._card_header(response.content.decode(), "chi")
        self.assertNotIn("<p", header)
        self.assertNotIn("Fenway Park", header)

    def test_the_team_page_names_the_park(self):
        response = self.client.get("/teams/bos/")
        self.assertEqual(response.status_code, 200)
        header = self._team_header(response.content.decode(), "Boston Braves")
        self.assertIn("Fenway Park", header)
        self.assertIn("East division", header)

    def test_a_team_page_with_no_park_stays_plain(self):
        response = self.client.get("/teams/chi/")
        self.assertEqual(response.status_code, 200)
        body = response.content.decode()
        header = self._team_header(body, "Chicago Scofflaws")
        self.assertIn("East division", header)
        self.assertNotIn("Fenway Park", header)
        self.assertNotIn("Park", header)
