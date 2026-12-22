# ABOUTME: The away game page can file the posted lineup for remaining away games against that starter's hand.
# ABOUTME: Home games keep the filed half cards. A change without the checkbox still lasts for this game only.

from django.test import TestCase, override_settings

from tests import game_fixtures as gf
from ulmg import models, plans, schedule, sim_game

AWAY = sim_game.AWAY


def later_road_games(team, current):
    return [
        game
        for game in schedule.team_games(team, gf.SEASON)
        if game.series.road_team_id == team.id
        and game.series.slot.half == 1
        and game.day != current.day
        and not plans.is_locked(game)
    ]


@override_settings(CURRENT_SEASON=gf.SEASON, CURRENT_SEASON_TYPE="midseason", TEAM_SEASON_HALF="1h")
class AwayLineupGamePageTestCase(gf.EngineMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        gf.create_game_season(cls)

    def setUp(self):
        self.next_seed = gf.seeds()
        self.url = f"/games/{self.game.id}/"

    def _lineup_post(self, prefix, entries):
        data = {}
        for entry in entries:
            data[f"{prefix}player-{entry['order']}"] = entry["player"].id
            data[f"{prefix}position-{entry['order']}"] = entry["position"]
        return data

    def test_the_away_page_offers_to_use_the_lineup_for_remaining_away_games(self):
        self.client.force_login(self.manager)
        page = self.client.get(self.url)
        self.assertContains(page, 'name="remaining_away"')
        self.assertContains(page, "Use this lineup for remaining away games")
        self.assertContains(page, "Home games keep the filed lineups")

    def test_checking_remaining_away_files_that_hand_for_later_road_games(self):
        bench = self.road.bench[1]
        entries = self.road.lineup()
        entries[3] = {"order": 4, "player": bench, "position": "3B"}
        self.client.force_login(self.manager)
        response = self.client.post(
            f"{self.url}open/",
            {"seats": "away", "remaining_away": "1", **self._lineup_post("away-", entries)},
            follow=True,
        )
        self.assertContains(response, "Play the next plate appearance")
        plan = plans.find_plan(self.road.team, gf.SEASON, 1)
        vs = plans.game_sheet(self.game)["road"]["vs"]
        stored = plan.away_lineup_vs_lhp if vs == "L" else plan.away_lineup_vs_rhp
        self.assertIn(bench.id, [entry["player"] for entry in stored])
        self.assertNotIn(bench.id, [entry["player"] for entry in plan.lineup_vs_rhp])
        later = later_road_games(self.road.team, self.game)
        self.assertTrue(later)
        matching = [
            game
            for game in later
            if plans.game_sheet(game)["road"]["vs"] == vs
        ]
        self.assertTrue(matching)
        side = plans.game_sheet(matching[0])["road"]
        self.assertIn(bench, [player for player, _ in side["lineup"]])
        home = next(
            game
            for game in schedule.team_games(self.road.team, gf.SEASON)
            if game.series.home_team_id == self.road.team.id and game.series.slot.half == 1
        )
        home_side = plans.game_sheet(home)["home"]
        self.assertNotIn(bench, [player for player, _ in home_side["lineup"]])

    def test_an_edited_lineup_without_the_checkbox_still_lasts_for_this_game_only(self):
        bench = self.road.bench[1]
        entries = self.road.lineup()
        entries[3] = {"order": 4, "player": bench, "position": "3B"}
        self.client.force_login(self.manager)
        self.client.post(
            f"{self.url}open/",
            {"seats": "away", **self._lineup_post("away-", entries)},
            follow=True,
        )
        plan = plans.find_plan(self.road.team, gf.SEASON, 1)
        self.assertEqual(plan.away_lineup_vs_lhp, [])
        self.assertEqual(plan.away_lineup_vs_rhp, [])
        later = later_road_games(self.road.team, self.game)[0]
        side = plans.game_sheet(later)["road"]
        self.assertNotIn(bench, [player for player, _ in side["lineup"]])
