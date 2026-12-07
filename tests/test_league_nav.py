# ABOUTME: The main navigation lists Standings, Leaders, and Schedule for a signed-in manager.
# ABOUTME: The labels are plain links to the existing league pages, on the desktop bar and in the phone menu.

from django.contrib.auth.models import User
from django.test import TestCase

from ulmg import models


class LeagueNavTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("manager", email="manager@example.com")
        self.assertFalse(self.user.is_staff)
        self.team = models.Team.objects.create(
            city="Test",
            abbreviation="TST",
            nickname="Testers",
            division="Test Division",
        )
        owner = models.Owner.objects.create(user=self.user, name="Manager", email=self.user.email)
        self.team.owner_obj = owner
        self.team.save()
        self.client.force_login(self.user)

    def test_standings_leaders_and_schedule_are_in_the_main_nav(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        nav = response.content.decode().split("<nav", 1)[1].split("</nav>", 1)[0]
        self.assertIn('href="/standings/" class="underline hidden sm:inline">Standings</a>', nav)
        self.assertIn('href="/leaders/" class="underline hidden sm:inline">Leaders</a>', nav)
        self.assertIn('href="/schedule/" class="underline hidden sm:inline">Schedule</a>', nav)
        self.assertLess(nav.index(">Standings</a>"), nav.index(">Leaders</a>"))
        self.assertLess(nav.index(">Leaders</a>"), nav.index(">Schedule</a>"))
        self.assertNotIn("Utilities", nav)

        menu = response.content.decode().split('id="mobile-menu"', 1)[1].split("<script>", 1)[0]
        self.assertIn('href="/standings/" class="underline block">Standings</a>', menu)
        self.assertIn('href="/leaders/" class="underline block">Leaders</a>', menu)
        self.assertIn('href="/schedule/" class="underline block">Schedule</a>', menu)
        self.assertLess(menu.index(">Standings</a>"), menu.index(">Leaders</a>"))
        self.assertLess(menu.index(">Leaders</a>"), menu.index(">Schedule</a>"))
