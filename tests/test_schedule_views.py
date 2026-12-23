# ABOUTME: End-to-end tests for the public league and team schedule pages.
# ABOUTME: Fetches pages over the test client, logged out and as a manager, after generating a real schedule.

import re
from io import StringIO

from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import Client, TestCase, override_settings

from ulmg import models, schedule, utils
from tests.schedule_fixtures import create_league_teams


@override_settings(TEAM_SEASON_HALF="2h")
class ScheduleViewsTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.teams = create_league_teams()
        call_command("generate_schedule", "--season", "2027", "--seed", "21", stdout=StringIO())
        cls.team = models.Team.objects.get(abbreviation="ATL")

    def setUp(self):
        self.client = Client()

    def test_league_schedule_is_public(self):
        response = self.client.get("/schedule/2027/")
        self.assertEqual(response.status_code, 200)
        body = response.content.decode()
        self.assertIn("2027 schedule", body)
        self.assertIn("Days 1-4", body)
        last = models.ScheduleSlot.objects.get(season=2027, number=46)
        self.assertEqual(last.last_day, 162)
        self.assertEqual(last.length, 1)
        self.assertIn("Day 162", body)
        self.assertEqual(body.count('class="schedule-slot"'), 46)
        self.assertEqual(body.count('class="schedule-series"'), 368)

    def test_league_schedule_lists_every_series_in_a_slot(self):
        body = self.client.get("/schedule/2027/").content.decode()
        slot = models.ScheduleSlot.objects.get(season=2027, number=1)
        for series in slot.series.all():
            self.assertIn(
                f"{series.road_team.abbreviation}</a> at <a href=\"/teams/{series.home_team.abbreviation.lower()}/schedule/2027/\"",
                body,
            )

    def test_a_missing_year_and_a_season_query_use_the_path(self):
        self.assertRedirects(self.client.get("/schedule/"), f"/schedule/{utils.league_season()}/")
        self.assertRedirects(self.client.get("/schedule/?season=2027"), "/schedule/2027/")
        self.assertRedirects(self.client.get("/teams/atl/schedule/?season=2027"), "/teams/atl/schedule/2027/")

    def test_league_schedule_without_a_schedule(self):
        response = self.client.get("/schedule/2031/")
        self.assertEqual(response.status_code, 200)
        self.assertIn("No schedule has been generated for 2031", response.content.decode())

    def test_team_schedule_is_public_and_lists_162_games(self):
        response = self.client.get("/teams/atl/schedule/2027/")
        self.assertEqual(response.status_code, 200)
        body = response.content.decode()
        self.assertEqual(body.count('class="schedule-game"'), 162)
        self.assertNotIn("unplayed", body)
        self.assertNotIn("schedule-play", body)
        self.assertNotIn("Played by", body)
        self.assertNotIn("day-lineup", body)
        self.assertIn('id="day-1"', body)
        self.assertNotIn("You play", body)
        days = [int(d) for d in re.findall(r'data-day="(\d+)"', body)]
        self.assertEqual(days, list(range(1, 163)))

    def test_team_schedule_shows_opponent_and_park(self):
        body = self.client.get("/teams/atl/schedule/2027/").content.decode()
        for game in schedule.team_games(self.team, 2027)[:10]:
            if game.series.home_team_id == self.team.id:
                text = f"vs (?:<img[^>]*>)?<a[^>]*>{game.series.road_team.abbreviation}</a>"
            else:
                text = f"at (?:<img[^>]*>)?<a[^>]*>{game.series.home_team.abbreviation}</a>"
            self.assertRegex(body, rf'data-day="{game.day}"[^>]*>\s*<td[^>]*>Game {game.day}</td>\s*<td[^>]*>{text}')

    def test_team_schedule_shows_results(self):
        game = schedule.team_games(self.team, 2027)[0]
        game.home_score = 7
        game.road_score = 3
        game.save()
        body = self.client.get("/teams/atl/schedule/2027/").content.decode()
        self.assertNotIn("unplayed", body)
        if game.series.home_team_id == self.team.id:
            self.assertIn("W 7-3", body)
        else:
            self.assertIn("L 3-7", body)

    def test_manager_sees_his_road_games_marked(self):
        user = User.objects.create_user(username="atl", email="atl@example.com")
        owner = models.Owner.objects.create(user=user, name="ATL Owner", email="atl@example.com")
        self.team.owner_obj = owner
        self.team.save()
        self.client.force_login(user)
        body = self.client.get("/teams/atl/schedule/2027/").content.decode()
        self.assertEqual(body.count("schedule-away"), 81)
        self.assertEqual(body.count("#fff8e4"), 81)
        self.assertNotIn("#fff3c4", body)
        self.assertEqual(body.count("play-next"), 1)
        game = schedule.next_unplayed_road_game(self.team, 2027)
        self.assertIn(f"Play next: Game {game.day} at {game.series.home_team.abbreviation}", body)
        self.assertIn('id="play-bar"', body)
        self.assertNotIn("schedule-play", body)
        self.assertNotIn("You play", body)
        self.assertNotIn("Played by", body)
        self.assertNotIn("unplayed", body)
        other = self.client.get("/teams/pit/schedule/2027/").content.decode()
        self.assertNotIn("schedule-away", other)
        self.assertNotIn("You play", other)
        self.assertIn(f'href="/games/{game.id}/" class="play-next', other)
        self.assertIn('id="play-bar"', other)

    def test_the_schedule_shows_home_and_away_before_the_header(self):
        games = schedule.team_games(self.team, 2027)
        home = next(game for game in games if game.series.home_team_id == self.team.id)
        away = next(game for game in games if game.series.road_team_id == self.team.id)
        home.home_score, home.road_score = 2, 6
        home.save()
        away.home_score, away.road_score = 1, 4
        away.save()
        body = self.client.get("/teams/atl/schedule/2027/").content.decode()
        self.assertLess(body.index(">Bullpen<"), body.index('id="schedule-sides"'))
        self.assertLess(body.index('id="schedule-sides"'), body.index("2027 schedule"))
        sides = body.split('id="schedule-sides"', 1)[1].split("</aside>", 1)[0]
        self.assertIn("Home ", sides)
        self.assertIn("0-1", sides)
        self.assertIn("2 scored, 6 allowed", sides)
        self.assertIn("Away ", sides)
        self.assertIn("1-0", sides)
        self.assertIn("4 scored, 1 allowed", sides)
        self.assertNotIn("Home 0% complete", sides)
        self.assertNotIn("Away 0% complete", sides)
        self.assertNotIn('id="play-bar"', body)
        self.assertNotIn("play-next", body)

    def test_the_game_tab_opens_the_schedule(self):
        self.client.force_login(User.objects.create_user(username="reader"))
        year = utils.league_season()
        roster = self.client.get("/teams/atl/").content.decode()
        self.assertIn(f'href="/teams/atl/schedule/{year}/"', roster)
        self.assertLess(roster.index("Roster"), roster.index(">Game</"))
        self.assertLess(roster.index(">Game</"), roster.index("Trades & picks"))
        other = self.client.get("/teams/atl/other/").content.decode()
        self.assertIn(f'href="/teams/atl/schedule/{year}/"', other)
        schedule_page = self.client.get(f"/teams/atl/schedule/{year}/").content.decode()
        self.assertIn(">Schedule</span>", schedule_page)
        self.assertLess(schedule_page.index(">Schedule<"), schedule_page.index(">Lineups<"))
        self.assertLess(schedule_page.index(">Lineups<"), schedule_page.index(">Rotation<"))
        self.assertLess(schedule_page.index(">Rotation<"), schedule_page.index(">Bullpen<"))
        self.assertLess(schedule_page.index(">Bullpen</a>"), schedule_page.index(">Computer</a>"))
        self.assertNotIn(">Up next<", schedule_page)
        self.assertNotIn(">Results<", schedule_page)

    def test_the_second_half_stays_off_the_schedule_until_it_is_enabled(self):
        with self.settings(TEAM_SEASON_HALF="1h"):
            league = self.client.get("/schedule/2027/").content.decode()
            self.assertNotIn("Day 162", league)
            self.assertIn("Games 82", league)
            team = self.client.get("/teams/atl/schedule/2027/").content.decode()
            self.assertNotIn('data-day="162"', team)
            self.assertIn('data-day="81"', team)
            self.assertEqual(team.count('class="schedule-game"'), 81)

    def test_navigation_links_schedule_standings_and_leaders(self):
        self.client.force_login(User.objects.create_user(username="reader"))
        body = self.client.get("/trades/").content.decode()
        self.assertIn('href="/schedule/" class="underline hidden sm:inline">Schedule</a>', body)
        self.assertIn('href="/standings/" class="underline hidden sm:inline">Standings</a>', body)
        self.assertIn('href="/leaders/" class="underline hidden sm:inline">Leaders</a>', body)
        self.assertEqual(self.client.get("/schedule/2027/").status_code, 200)
        self.assertEqual(self.client.get("/standings/2027/").status_code, 200)
        self.assertEqual(self.client.get("/leaders/2027/").status_code, 200)

    def test_the_rest_of_the_site_still_requires_login(self):
        response = self.client.get("/teams/atl/")
        self.assertEqual(response.status_code, 302)
