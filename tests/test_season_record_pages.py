# ABOUTME: Tests standings, games behind and games out of the wild card, and the public standings, results and leaders pages.
# ABOUTME: Also checks the team and player pages' ULMG lines, their computed rates, and that real-stat lookups never pick a 6-ulmg row.

from django.contrib.auth.models import User
from django.test import TestCase, override_settings

from tests.schedule_fixtures import create_league_teams
from ulmg import models, roster_moves, season_record

SEASON = 2026
ULMG = models.PlayerStatSeason.ULMG

# (wins, losses) by team. Rickey has a clear leader; CAR is the first wild
# card and DCM and CLE tie for the second. Ringen's lead is tied.
RECORDS = {
    "ATL": (10, 2), "CAR": (8, 4), "DCM": (7, 5), "PIT": (2, 10),
    "CLE": (7, 5), "DET": (9, 3), "KCB": (6, 6), "LOU": (3, 9),
    "ABQ": (6, 6), "ADK": (6, 6), "CHI": (5, 7), "HCH": (4, 8),
    "CIN": (9, 3), "LNG": (7, 5), "NYH": (7, 5), "PEN": (2, 10),
}


def create_records(teams, season=SEASON):
    for team in teams:
        wins, losses = RECORDS[team.abbreviation]
        models.TeamSeasonRecord.objects.create(team=team, season=season, wins=wins, losses=losses)


def by_abbreviation(rows):
    return {row.team.abbreviation: row for row in rows}


def make_ineligible(team, season=SEASON):
    """A player more than 20% over a cap: the club is out of the playoffs."""
    player = models.Player.objects.create(
        name=f"Overused {team.abbreviation}", position="OF", level="V", team=team
    )
    models.UsageCounter.objects.create(
        player=player, season=season, plate_appearances=121, plate_appearances_cap=100
    )


class StandingsTestCase(TestCase):
    def setUp(self):
        self.teams = create_league_teams()
        create_records(self.teams)
        self.standings = {c.name: c for c in season_record.standings(SEASON)}

    def division(self, name):
        for conference in self.standings.values():
            for division in conference.divisions:
                if division.name == name:
                    return division
        raise AssertionError(name)

    def test_conferences_come_from_the_division_map(self):
        self.assertEqual(list(self.standings), ["East", "West"])
        self.assertEqual([d.name for d in self.standings["East"].divisions], ["Rickey", "Fernandez"])
        self.assertEqual([d.name for d in self.standings["West"].divisions], ["Ringen", "Orzol"])

    def test_each_division_is_ordered_with_games_behind(self):
        rickey = self.division("Rickey")
        self.assertEqual([r.team.abbreviation for r in rickey.rows], ["ATL", "CAR", "DCM", "PIT"])
        self.assertEqual([r.games_behind for r in rickey.rows], [0, 2, 3, 8])
        self.assertEqual([r.games_behind_display for r in rickey.rows], ["-", "2", "3", "8"])
        self.assertEqual(rickey.rows[0].pct_display, ".833")
        self.assertFalse(any(r.tied_for_lead for r in rickey.rows))

    def test_half_games_behind(self):
        models.TeamSeasonRecord.objects.filter(team__abbreviation="CAR").update(losses=5)
        rows = by_abbreviation(self.division_rows("Rickey"))
        self.assertEqual(rows["CAR"].games_behind, 2.5)
        self.assertEqual(rows["CAR"].games_behind_display, "2.5")

    def division_rows(self, name):
        for conference in season_record.standings(SEASON):
            for division in conference.divisions:
                if division.name == name:
                    return division.rows
        raise AssertionError(name)

    def conference_rows(self, name):
        for conference in season_record.standings(SEASON):
            if conference.name == name:
                return conference.wild_card
        raise AssertionError(name)

    def teams_by_abbreviation(self):
        return {team.abbreviation: team for team in self.teams}

    def test_a_tied_division_lead_is_shown_as_a_tie(self):
        ringen = by_abbreviation(self.division("Ringen").rows)
        self.assertTrue(ringen["ABQ"].tied_for_lead)
        self.assertTrue(ringen["ADK"].tied_for_lead)
        self.assertFalse(ringen["CHI"].tied_for_lead)
        self.assertEqual((ringen["ABQ"].games_behind, ringen["ADK"].games_behind), (0, 0))

    def test_the_wild_card_race_is_everyone_but_the_division_winners_in_record_order(self):
        east = self.standings["East"].wild_card
        self.assertEqual([r.team.abbreviation for r in east], ["CAR", "CLE", "DCM", "KCB", "LOU", "PIT"])
        statuses = {r.team.abbreviation: r.status for r in east}
        self.assertEqual(statuses["CAR"], season_record.IN)
        self.assertEqual((statuses["CLE"], statuses["DCM"]), (season_record.TIED, season_record.TIED))
        self.assertEqual(statuses["KCB"], season_record.OUT)
        rows = by_abbreviation(east)
        self.assertEqual([rows[a].games_behind_display for a in ("CAR", "CLE", "DCM", "KCB", "PIT")], ["+1", "-", "-", "1", "5"])

    def test_with_two_clear_wild_cards_both_are_in(self):
        models.TeamSeasonRecord.objects.filter(team__abbreviation="CLE").update(wins=6, losses=6)
        east = by_abbreviation(
            next(c for c in season_record.standings(SEASON) if c.name == "East").wild_card
        )
        self.assertEqual((east["CAR"].status, east["DCM"].status), (season_record.IN, season_record.IN))
        self.assertEqual((east["CLE"].status, east["KCB"].status), (season_record.OUT, season_record.OUT))

    def test_a_tied_division_lead_leaves_both_clubs_possibly_eligible(self):
        west = self.standings["West"].wild_card
        self.assertEqual([r.team.abbreviation for r in west], ["LNG", "NYH", "ABQ", "ADK", "CHI", "HCH", "PEN"])
        rows = by_abbreviation(west)
        self.assertTrue(rows["ABQ"].tied_for_division_lead)
        # Two wild cards, not an extra spot for the undecided title. LNG and NYH hold them.
        self.assertEqual((rows["LNG"].status, rows["NYH"].status), (season_record.IN, season_record.IN))
        self.assertEqual((rows["LNG"].games_behind, rows["NYH"].games_behind), (0, 0))
        # One of ABQ and ADK wins Ringen. The other is a game out of the wild card.
        self.assertEqual((rows["ABQ"].status, rows["ADK"].status), (season_record.OUT, season_record.OUT))
        self.assertEqual((rows["ABQ"].games_behind, rows["ADK"].games_behind), (1, 1))
        self.assertEqual((rows["CHI"].status, rows["CHI"].games_behind), (season_record.OUT, 2))

        ringen = by_abbreviation(self.division("Ringen").rows)
        self.assertEqual((ringen["ABQ"].games_out, ringen["ADK"].games_out), (1, 1))
        self.assertFalse(ringen["ABQ"].playoff_division_winner)
        orzol = by_abbreviation(self.division("Orzol").rows)
        self.assertTrue(orzol["CIN"].playoff_division_winner)
        self.assertIsNone(orzol["CIN"].games_out)
        self.assertEqual(orzol["LNG"].games_out, 0)

    def test_division_lines_give_games_out_only_to_clubs_that_could_take_a_wild_card(self):
        rickey = by_abbreviation(self.division("Rickey").rows)
        self.assertTrue(rickey["ATL"].playoff_division_winner)
        self.assertIsNone(rickey["ATL"].games_out)
        self.assertEqual(rickey["ATL"].games_out_display, "Div")
        # CAR is a game up on the last spot. DCM is tied for it. PIT is five out.
        self.assertEqual(rickey["CAR"].games_out, -1)
        self.assertEqual(rickey["CAR"].games_out_display, "+1")
        self.assertEqual(rickey["DCM"].games_out_display, "-")
        self.assertEqual(rickey["PIT"].games_out, 5)
        fernandez = by_abbreviation(self.division("Fernandez").rows)
        self.assertTrue(fernandez["DET"].playoff_division_winner)
        self.assertEqual(fernandez["KCB"].games_out, 1)

    def test_half_a_game_out_of_the_wild_card(self):
        models.TeamSeasonRecord.objects.filter(team__abbreviation="KCB").update(wins=7, losses=6)
        rows = by_abbreviation(self.division_rows("Fernandez"))
        self.assertEqual(rows["KCB"].games_out, 0.5)
        self.assertEqual(rows["KCB"].games_out_display, "0.5")

    def test_a_co_leader_ahead_of_the_field_is_a_wild_card_if_he_misses_the_division(self):
        models.TeamSeasonRecord.objects.filter(team__abbreviation="ABQ").update(wins=10, losses=2)
        models.TeamSeasonRecord.objects.filter(team__abbreviation="ADK").update(wins=10, losses=2)
        models.TeamSeasonRecord.objects.filter(team__abbreviation="NYH").update(wins=6, losses=6)
        west = by_abbreviation(self.conference_rows("West"))
        # One 10-2 club wins Ringen. The other leads the wild card, three up on LNG, who holds the last spot.
        self.assertEqual((west["ABQ"].status, west["ADK"].status), (season_record.IN, season_record.IN))
        self.assertEqual((west["ABQ"].games_behind, west["ADK"].games_behind), (-3, -3))
        self.assertEqual((west["LNG"].status, west["LNG"].games_behind), (season_record.IN, 0))
        self.assertEqual((west["NYH"].status, west["NYH"].games_behind), (season_record.OUT, 1))

    def test_tied_leads_in_both_divisions_still_leave_two_wild_cards(self):
        models.TeamSeasonRecord.objects.filter(team__abbreviation="ABQ").update(wins=9, losses=3)
        models.TeamSeasonRecord.objects.filter(team__abbreviation="ADK").update(wins=9, losses=3)
        models.TeamSeasonRecord.objects.filter(team__abbreviation="CIN").update(wins=8, losses=4)
        models.TeamSeasonRecord.objects.filter(team__abbreviation="LNG").update(wins=8, losses=4)
        west = by_abbreviation(self.conference_rows("West"))
        self.assertEqual((west["ABQ"].status, west["ADK"].status), (season_record.IN, season_record.IN))
        self.assertEqual(west["ABQ"].games_behind, -1)
        self.assertEqual((west["CIN"].status, west["LNG"].status), (season_record.IN, season_record.IN))
        self.assertEqual((west["CIN"].games_behind, west["LNG"].games_behind), (0, 0))
        self.assertEqual((west["NYH"].status, west["NYH"].games_behind), (season_record.OUT, 1))

    def test_a_club_more_than_20_percent_over_does_not_take_a_wild_card_spot(self):
        make_ineligible(self.teams_by_abbreviation()["CAR"])
        east = by_abbreviation(self.conference_rows("East"))
        self.assertNotIn("CAR", east)
        # CLE and DCM were tied for the last spot behind CAR. With CAR out, both hold a spot.
        self.assertEqual((east["CLE"].status, east["DCM"].status), (season_record.IN, season_record.IN))
        self.assertEqual(east["KCB"].games_behind, 1)
        rickey = by_abbreviation(self.division_rows("Rickey"))
        self.assertIsNone(rickey["CAR"].games_out)
        self.assertEqual(rickey["CAR"].games_out_display, "")
        self.assertTrue(rickey["ATL"].playoff_division_winner)

    def test_an_ineligible_leader_does_not_win_the_division(self):
        make_ineligible(self.teams_by_abbreviation()["ATL"])
        east = by_abbreviation(self.conference_rows("East"))
        self.assertNotIn("ATL", east)
        self.assertNotIn("CAR", east)
        rickey = by_abbreviation(self.division_rows("Rickey"))
        self.assertFalse(rickey["ATL"].playoff_division_winner)
        self.assertIsNone(rickey["ATL"].games_out)
        self.assertTrue(rickey["CAR"].playoff_division_winner)
        self.assertEqual(rickey["DCM"].games_out, 0)

    def test_ten_percent_over_still_leaves_the_club_eligible(self):
        team = self.teams_by_abbreviation()["CAR"]
        player = models.Player.objects.create(name="Overused CAR", position="OF", level="V", team=team)
        models.UsageCounter.objects.create(
            player=player, season=SEASON, plate_appearances=111, plate_appearances_cap=100
        )
        east = by_abbreviation(self.conference_rows("East"))
        self.assertEqual(east["CAR"].status, season_record.IN)
        self.assertEqual(east["CAR"].penalty, "10")

    def test_a_team_with_no_games_is_listed_at_0_0(self):
        models.TeamSeasonRecord.objects.filter(team__abbreviation="PIT").delete()
        rows = by_abbreviation(self.division_rows("Rickey"))
        self.assertEqual((rows["PIT"].wins, rows["PIT"].losses), (0, 0))
        self.assertEqual(rows["PIT"].games_behind, 4)

    def test_another_seasons_records_are_ignored(self):
        create_records(self.teams, season=SEASON + 1)
        models.TeamSeasonRecord.objects.filter(season=SEASON + 1, team__abbreviation="PIT").update(wins=50)
        rows = by_abbreviation(self.division_rows("Rickey"))
        self.assertEqual(rows["PIT"].wins, 2)


def final_game(slot, home, road, day, home_score, road_score):
    series, _ = models.ScheduleSeries.objects.get_or_create(slot=slot, home_team=home, road_team=road)
    game = models.ScheduleGame.objects.create(
        series=series, day=day, home_score=home_score, road_score=road_score
    )
    log = models.GameLog.objects.create(game=game, state={"status": "final"})
    models.GameEvent.objects.create(
        log=log, sequence=1, kind=models.GameEvent.FINAL, payload={"score": {"away": road_score, "home": home_score}}
    )
    return game


@override_settings(CURRENT_SEASON=SEASON, CURRENT_SEASON_TYPE="midseason")
class PagesTestCase(TestCase):
    def setUp(self):
        self.teams = {t.abbreviation: t for t in create_league_teams()}
        create_records(self.teams.values())
        self.atl, self.car = self.teams["ATL"], self.teams["CAR"]
        slot = models.ScheduleSlot.objects.create(
            season=SEASON, half=1, number=1, slot_type=models.ScheduleSlot.DIVISION, length=4, first_day=1
        )
        self.won = final_game(slot, self.atl, self.car, 1, 5, 2)
        self.lost = final_game(slot, self.atl, self.car, 2, 1, 4)
        series = self.won.series
        self.unplayed = models.ScheduleGame.objects.create(series=series, day=3)
        self.unlogged = models.ScheduleGame.objects.create(series=series, day=4, home_score=9, road_score=0)

        self.slugger = models.Player.objects.create(name="Ulmg Slugger", position="OF", level="V", team=self.atl)
        models.PlayerStatSeason.objects.create(
            player=self.slugger, season=SEASON, classification="1-mlb", hit_stats={"pa": 300, "hr": 11, "ab": 270, "k_pct": 0.21, "bb_pct": 0.09}
        )
        models.PlayerStatSeason.objects.create(
            player=self.slugger, season=SEASON, classification=ULMG,
            hit_stats={
                "g": 2, "pa": 9, "ab": 8, "h": 4, "2b": 0, "3b": 0, "hr": 3, "rbi": 5, "r": 3, "sb": 0,
                "bb": 1, "so": 2, "hbp": 0, "sf": 0,
                "avg": 0.5, "obp": 0.555, "slg": 1.625, "ops": 2.18, "iso": 1.125,
                "k_pct": 0.222, "bb_pct": 0.111,
            },
        )
        self.other = models.Player.objects.create(name="Ulmg Contact", position="OF", level="A", team=self.car)
        models.PlayerStatSeason.objects.create(
            player=self.other, season=SEASON, classification=ULMG,
            hit_stats={
                "g": 2, "pa": 9, "ab": 9, "h": 5, "hr": 1, "rbi": 1, "r": 1, "sb": 2, "avg": 0.555,
                "k_pct": 0, "bb_pct": 0,
            },
        )
        self.ace = models.Player.objects.create(name="Ulmg Ace", position="P", level="V", team=self.atl)
        models.PlayerStatSeason.objects.create(
            player=self.ace, season=SEASON, classification=ULMG,
            pitch_stats={
                "g": 2, "gs": 2, "w": 2, "l": 0, "sv": 0, "hld": 7, "ip": 14.1, "so": 17,
                "er": 3, "h": 9, "bb": 4,
                "era": 1.88, "whip": 0.91, "k_9": 10.8, "bb_9": 2.5,
            },
        )

    def test_the_standings_page_is_public(self):
        response = self.client.get(f"/standings/{SEASON}/")
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        for name in ("Rickey", "Fernandez", "Ringen", "Orzol", "East wild card", "West wild card"):
            self.assertIn(name, content)
        self.assertLess(content.index(">ATL<"), content.index(">CAR<"))
        self.assertContains(response, "Tied")
        self.assertContains(response, 'title="Games out of the wild card"')
        self.assertContains(response, ">Div<")
        self.assertContains(response, ">+1<")

    def test_the_results_page_lists_final_games_with_box_score_links(self):
        response = self.client.get(f"/teams/atl/results/{SEASON}/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f'href="/games/{self.won.id}/box/"')
        self.assertContains(response, f'href="/games/{self.lost.id}/box/"')
        self.assertContains(response, "W 5-2")
        self.assertContains(response, "L 1-4")
        self.assertNotContains(response, f"/games/{self.unplayed.id}/")
        self.assertNotContains(response, f"/games/{self.unlogged.id}/")
        self.assertContains(response, "10-2")

    def test_the_results_page_shows_players_over_the_usage_penalty_lines_and_overrides(self):
        over_10 = models.Player.objects.create(name="Overused Ten", position="OF", level="V", team=self.atl)
        over_20 = models.Player.objects.create(name="Overused Twenty", position="OF", level="V", team=self.atl)
        within = models.Player.objects.create(name="Within Cap", position="OF", level="V", team=self.atl)
        for player, used in ((over_10, 115), (over_20, 125), (within, 100)):
            models.UsageCounter.objects.create(
                player=player, season=SEASON, plate_appearances=used, plate_appearances_cap=100
            )
        commissioner = User.objects.create_user("commissioner", is_superuser=True)
        models.UsageOverride.objects.create(
            player=over_10, game=self.won, cap=models.UsageOverride.PLATE_APPEARANCES,
            reason="Extra innings", approved_by=commissioner, plate_appearances_used=2,
        )
        response = self.client.get(f"/teams/atl/results/{SEASON}/")
        content = response.content.decode()
        self.assertIn("More than 10% over", content)
        self.assertIn("More than 20% over", content)
        over_10_section = content[content.index("More than 10% over"):content.index("More than 20% over")]
        self.assertIn("Overused Ten", over_10_section)
        self.assertIn("Overused Twenty", over_10_section)
        over_20_section = content[content.index("More than 20% over"):]
        self.assertIn("Overused Twenty", over_20_section.split("Commissioner overrides")[0])
        self.assertNotIn("Overused Ten", over_20_section.split("Commissioner overrides")[0])
        self.assertNotIn("Within Cap", content)
        self.assertIn("115 of 100 plate appearances", content)
        self.assertIn("Extra innings", content)
        self.assertIn("2 PA", content)

    def test_the_standings_page_flags_a_team_with_a_player_over_a_penalty_line(self):
        player = models.Player.objects.create(name="Flagged", position="OF", level="V", team=self.car)
        models.UsageCounter.objects.create(player=player, season=SEASON, plate_appearances=125, plate_appearances_cap=100)
        response = self.client.get(f"/standings/{SEASON}/")
        self.assertContains(response, 'title="A player more than 20% over a usage cap"')

    def test_the_leaders_page_is_public_and_ranks_the_6_ulmg_lines(self):
        response = self.client.get(f"/leaders/{SEASON}/")
        self.assertEqual(response.status_code, 200)
        leaders = season_record.leaders(SEASON)
        home_runs = next(board for board in leaders.batting if board.key == "hr")
        self.assertEqual([row.player for row in home_runs.rows], [self.slugger, self.other])
        hits = next(board for board in leaders.batting if board.key == "h")
        self.assertEqual([row.value for row in hits.rows], [5, 4])
        wins = next(board for board in leaders.pitching if board.key == "w")
        self.assertEqual([row.player for row in wins.rows], [self.ace])
        holds = next(board for board in leaders.pitching if board.key == "hld")
        self.assertEqual([(row.player, row.value) for row in holds.rows], [(self.ace, 7)])
        self.assertContains(response, "Ulmg Slugger")
        self.assertContains(response, 'data-stat="hld"')
        self.assertContains(response, "14.1")
        self.assertNotContains(response, ">11<", msg_prefix="the MLB line is not a ULMG leader")

    def test_the_team_page_shows_the_current_ulmg_record(self):
        self.client.force_login(User.objects.create_user("viewer"))
        response = self.client.get("/teams/atl/")
        self.assertContains(response, "ULMG record")
        self.assertContains(response, "10-2")
        self.assertContains(response, f'href="/teams/atl/results/{SEASON}/"')

    def test_the_team_roster_shows_the_mlb_line_not_the_ulmg_line(self):
        self.client.force_login(User.objects.create_user("viewer"))
        response = self.client.get("/teams/atl/")
        slugger = next(p for p in response.context["hitters"] if p == self.slugger)
        self.assertEqual([row.classification for row in slugger.current_season_stats], ["1-mlb"])

    def test_the_player_page_shows_the_ulmg_line_beside_and_distinct_from_the_mlb_line(self):
        self.client.force_login(User.objects.create_user("viewer"))
        response = self.client.get(f"/players/{self.slugger.id}/")
        self.assertEqual(response.context["ulmg_line"].classification, ULMG)
        self.assertEqual([row.classification for row in response.context["hitter_stats"]], ["1-mlb"])
        content = response.content.decode()
        self.assertIn(f"{SEASON} ULMG season", content)
        ulmg_section = content[content.index(f"{SEASON} ULMG season"):content.index("Hitting Stats")]
        self.assertIn(".500", ulmg_section)
        self.assertIn("1.625", ulmg_section)
        for label in ("OPS", "ISO", "K%", "BB%"):
            self.assertIn(label, ulmg_section)
        self.assertIn("2.181", ulmg_section)
        self.assertIn("1.125", ulmg_section)
        self.assertIn("22.2", ulmg_section)
        self.assertIn("11.1", ulmg_section)

    def test_the_player_page_shows_the_ulmg_pitching_rates_and_holds(self):
        self.client.force_login(User.objects.create_user("pitching"))
        response = self.client.get(f"/players/{self.ace.id}/")
        content = response.content.decode()
        ulmg_section = content[content.index(f"{SEASON} ULMG season"):]
        for label in ("HLD", "ERA", "WHIP", "K/9", "BB/9"):
            self.assertIn(label, ulmg_section)
        self.assertIn("1.88", ulmg_section)
        self.assertIn("0.91", ulmg_section)
        self.assertIn("10.7", ulmg_section)
        self.assertIn("2.5", ulmg_section)
        self.assertIn(">7<", ulmg_section)

    def test_a_zero_rate_is_shown_and_a_line_without_rate_keys_still_renders(self):
        self.client.force_login(User.objects.create_user("partial"))
        response = self.client.get(f"/players/{self.other.id}/")
        content = response.content.decode()
        ulmg_section = content[content.index(f"{SEASON} ULMG season"):]
        self.assertIn("0.0", ulmg_section)
        bare = models.Player.objects.create(name="No Rates", position="OF", level="A", team=self.car)
        models.PlayerStatSeason.objects.create(
            player=bare, season=SEASON, classification=ULMG, hit_stats={"g": 1, "pa": 4, "ab": 4, "h": 1}
        )
        response = self.client.get(f"/players/{bare.id}/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f"{SEASON} ULMG season")

    def test_the_player_page_without_a_ulmg_line_has_no_ulmg_block(self):
        self.client.force_login(User.objects.create_user("viewer"))
        player = models.Player.objects.create(name="Never Played", position="OF", level="V")
        response = self.client.get(f"/players/{player.id}/")
        self.assertIsNone(response.context["ulmg_line"])
        self.assertNotContains(response, "ULMG season")


@override_settings(CURRENT_SEASON=SEASON, CURRENT_SEASON_TYPE="midseason", STATS_DISPLAY_SEASON_CAP=None)
class RealStatLookupsTestCase(TestCase):
    """A 6-ulmg row is a sim line; every lookup of a player's real season line passes over it."""

    def setUp(self):
        self.player = models.Player.objects.create(name="Sim Only", position="OF", level="V")
        models.PlayerStatSeason.objects.create(
            player=self.player, season=SEASON - 1, classification="1-mlb", hit_stats={"pa": 500}
        )
        self.ulmg = models.PlayerStatSeason.objects.create(
            player=self.player, season=SEASON, classification=ULMG, hit_stats={"pa": 40}
        )

    def test_the_best_stat_season_is_never_the_ulmg_line(self):
        self.assertEqual(self.player.get_best_stat_season().classification, "1-mlb")
        self.assertEqual(self.player.latest_hit_stats(), {"pa": 500})
        self.assertIsNone(self.player.stat_season_display_row)
        self.assertIsNone(self.player.current_season_status())

    def test_a_roster_flag_never_lands_on_the_ulmg_line(self):
        roster_moves.update_player_stat_season_roster(self.player, season=SEASON, is_ulmg_mlb_roster=True)
        self.ulmg.refresh_from_db()
        self.assertFalse(self.ulmg.is_ulmg_mlb_roster)
        real = models.PlayerStatSeason.objects.get(player=self.player, season=SEASON, classification="1-mlb")
        self.assertTrue(real.is_ulmg_mlb_roster)

    def test_the_player_search_lists_real_lines_only(self):
        self.client.force_login(User.objects.create_user("viewer"))
        response = self.client.get(f"/search/filter/?season={SEASON}")
        self.assertNotIn(self.ulmg, response.context["hitters"])


class UsageOverridesForTeamTestCase(TestCase):
    def test_only_the_teams_approved_overrides_in_the_season(self):
        teams = {t.abbreviation: t for t in create_league_teams()}
        slot = models.ScheduleSlot.objects.create(
            season=SEASON, half=1, number=1, slot_type=models.ScheduleSlot.DIVISION, length=1, first_day=1
        )
        game = final_game(slot, teams["ATL"], teams["CAR"], 1, 1, 0)
        mine = models.Player.objects.create(name="Mine", position="P", team=teams["ATL"])
        theirs = models.Player.objects.create(name="Theirs", position="P", team=teams["CAR"])
        approver = User.objects.create_user("approver", is_superuser=True)
        approved = models.UsageOverride.objects.create(player=mine, game=game, cap=models.UsageOverride.REST, approved_by=approver)
        models.UsageOverride.objects.create(player=mine, game=game, cap=models.UsageOverride.STARTS)
        models.UsageOverride.objects.create(player=theirs, game=game, cap=models.UsageOverride.REST, approved_by=approver)
        self.assertEqual(list(season_record.team_overrides(teams["ATL"], SEASON)), [approved])


class TeamStatsAndUsageTestCase(TestCase):
    def setUp(self):
        self.teams = {team.abbreviation: team for team in create_league_teams()}
        create_records(self.teams.values())
        self.atl = self.teams["ATL"]
        self.car = self.teams["CAR"]
        self.slugger = models.Player.objects.create(name="Slugger", position="OF", team=self.atl)
        self.mate = models.Player.objects.create(name="Mate", position="1B", team=self.atl)
        self.ace = models.Player.objects.create(name="Ace", position="P", team=self.atl)
        self.other = models.Player.objects.create(name="Other", position="OF", team=self.car)
        models.PlayerStatSeason.objects.create(
            player=self.slugger, season=SEASON, classification=ULMG,
            hit_stats={"g": 2, "pa": 10, "ab": 8, "h": 4, "hr": 1, "rbi": 3, "bb": 1, "so": 2, "hbp": 0, "sf": 0, "2b": 0, "3b": 0},
        )
        models.PlayerStatSeason.objects.create(
            player=self.mate, season=SEASON, classification=ULMG,
            hit_stats={"g": 2, "pa": 5, "ab": 4, "h": 1, "hr": 0, "rbi": 1, "bb": 1, "so": 1, "hbp": 0, "sf": 0, "2b": 0, "3b": 0},
        )
        models.PlayerStatSeason.objects.create(
            player=self.slugger, season=SEASON, classification="1-mlb", hit_stats={"pa": 600, "ab": 500, "h": 150},
        )
        models.PlayerStatSeason.objects.create(
            player=self.ace, season=SEASON, classification=ULMG,
            pitch_stats={"g": 2, "gs": 2, "w": 1, "l": 0, "sv": 0, "ip": 6.2, "er": 3, "so": 7, "bb": 2, "h": 5, "tbf": 28},
        )
        models.UsageCounter.objects.create(
            player=self.slugger, season=SEASON, plate_appearances=40, plate_appearances_cap=100,
            starts=0, starts_cap=0, outs=0, innings_cap_outs=None, start_limit_outs=12, relief_limit_outs=3,
        )
        models.UsageCounter.objects.create(
            player=self.ace, season=SEASON, plate_appearances=2, plate_appearances_cap=20,
            starts=2, starts_cap=30, outs=20, innings_cap_outs=None, start_limit_outs=18, relief_limit_outs=3,
        )
        models.UsageCounter.objects.create(
            player=self.other, season=SEASON, plate_appearances=9, plate_appearances_cap=50,
            starts=0, starts_cap=0, outs=0,
        )

    def test_the_team_page_shows_its_place_and_sums_only_its_ulmg_lines(self):
        response = self.client.get(f"/teams/atl/stats/{SEASON}/")
        self.assertEqual(response.status_code, 200)
        body = response.content.decode()
        self.assertIn('id="team-standing"', body)
        self.assertIn("1st in Rickey", body)
        self.assertIn("10-2", body)
        self.assertIn(">15<", body)
        self.assertIn(">12<", body)
        self.assertIn(">5<", body)
        self.assertIn(".417", body)
        self.assertIn("6.2", body)
        self.assertNotIn(">600<", body)
        self.assertNotIn("Other", body)

    def test_usage_pages_are_public_and_split_by_club(self):
        league = self.client.get(f"/usage/{SEASON}/")
        self.assertEqual(league.status_code, 200)
        league_body = league.content.decode()
        self.assertIn("Slugger", league_body)
        self.assertIn("Other", league_body)
        self.assertIn(">40<", league_body)
        self.assertIn(">100<", league_body)
        team = self.client.get(f"/teams/atl/usage/{SEASON}/")
        self.assertEqual(team.status_code, 200)
        team_body = team.content.decode()
        self.assertIn("Slugger", team_body)
        self.assertIn("Ace", team_body)
        self.assertIn("6.2", team_body)
        self.assertNotIn("Other", team_body)
        self.assertIn(f'href="/usage/{SEASON}/"', team_body)

    def test_the_pages_stay_off_the_navigation(self):
        self.client.force_login(User.objects.create_user(username="reader"))
        menu = self.client.get("/trades/").content.decode()
        self.assertNotIn(f'href="/usage/{SEASON}/"', menu)
        self.assertNotIn(f'href="/teams/atl/stats/{SEASON}/"', menu)
        self.assertNotIn(f'href="/teams/atl/usage/{SEASON}/"', menu)
        self.assertEqual(self.client.get(f"/teams/atl/stats/{SEASON}/").status_code, 200)


def ulmg_section(response):
    content = response.content.decode()
    start = content.index(f"{SEASON} ULMG season")
    return content[start:]


def board_html(content, key):
    start = content.index(f'data-stat="{key}"')
    nxt = content.find('data-stat="', start + len(key))
    return content[start:] if nxt == -1 else content[start:nxt]


@override_settings(CURRENT_SEASON=SEASON, CURRENT_SEASON_TYPE="midseason")
class ComputedRatePagesTestCase(TestCase):
    def setUp(self):
        teams = {team.abbreviation: team for team in create_league_teams()}
        self.atl = teams["ATL"]
        self.hitter = models.Player.objects.create(name="Rate Hitter", position="OF", level="V", team=self.atl)
        models.PlayerStatSeason.objects.create(
            player=self.hitter, season=SEASON, classification=ULMG,
            hit_stats={
                "g": 10, "pa": 40, "ab": 32, "r": 8, "h": 10, "2b": 2, "3b": 1, "hr": 2,
                "rbi": 9, "bb": 5, "so": 8, "sb": 1, "hbp": 2, "sf": 1,
            },
        )
        self.low = models.Player.objects.create(name="Low Average", position="OF", level="A", team=self.atl)
        models.PlayerStatSeason.objects.create(
            player=self.low, season=SEASON, classification=ULMG,
            hit_stats={"g": 2, "pa": 10, "ab": 10, "h": 1, "2b": 0, "3b": 0, "hr": 0, "bb": 0, "hbp": 0, "sf": 0, "so": 4},
        )
        self.hitless = models.Player.objects.create(name="Hitless Hitter", position="OF", level="A", team=self.atl)
        models.PlayerStatSeason.objects.create(
            player=self.hitless, season=SEASON, classification=ULMG,
            hit_stats={"g": 1, "pa": 4, "ab": 4, "h": 0, "2b": 0, "3b": 0, "hr": 0, "bb": 0, "hbp": 0, "sf": 0, "so": 4},
        )
        self.no_ab = models.Player.objects.create(name="No At Bats", position="OF", level="A", team=self.atl)
        models.PlayerStatSeason.objects.create(
            player=self.no_ab, season=SEASON, classification=ULMG,
            hit_stats={"g": 1, "pa": 2, "ab": 0, "h": 0, "2b": 0, "3b": 0, "hr": 0, "bb": 1, "so": 0, "hbp": 1, "sf": 0},
        )
        self.pitcher = models.Player.objects.create(name="Rate Pitcher", position="P", level="V", team=self.atl)
        models.PlayerStatSeason.objects.create(
            player=self.pitcher, season=SEASON, classification=ULMG,
            pitch_stats={"g": 5, "gs": 1, "w": 1, "l": 2, "sv": 0, "hld": 3, "ip": 10.0, "er": 5, "h": 12, "bb": 4, "so": 15, "hr": 1},
        )
        self.shutout = models.Player.objects.create(name="Shutout Arm", position="P", level="V", team=self.atl)
        models.PlayerStatSeason.objects.create(
            player=self.shutout, season=SEASON, classification=ULMG,
            pitch_stats={"g": 1, "gs": 1, "w": 1, "l": 0, "sv": 0, "hld": 0, "ip": 3.0, "er": 0, "h": 1, "bb": 0, "so": 3, "hr": 0},
        )
        self.no_ip = models.Player.objects.create(name="No Innings", position="P", level="A", team=self.atl)
        models.PlayerStatSeason.objects.create(
            player=self.no_ip, season=SEASON, classification=ULMG,
            pitch_stats={"g": 1, "ip": 0, "er": 1, "h": 1, "bb": 1, "so": 1, "w": 0, "l": 0},
        )

    def section(self, player):
        self.client.force_login(User.objects.create_user(f"viewer-{player.id}"))
        response = self.client.get(f"/players/{player.id}/")
        self.assertEqual(response.status_code, 200)
        return response, ulmg_section(response)

    def test_the_player_page_computes_the_slash_and_iso_from_the_counting_stats(self):
        response, section = self.section(self.hitter)
        stats = response.context["ulmg_line"].hit_stats
        self.assertEqual(stats["avg"], 10 / 32)
        self.assertEqual(stats["obp"], 17 / 40)
        self.assertEqual(stats["slg"], 20 / 32)
        self.assertEqual(stats["iso"], stats["slg"] - stats["avg"])
        for text in (".313", ".425", ".625"):
            self.assertIn(text, section)

    def test_no_at_bats_renders_a_dash_instead_of_a_batting_rate(self):
        response, section = self.section(self.no_ab)
        stats = response.context["ulmg_line"].hit_stats
        self.assertEqual((stats["avg"], stats["slg"], stats["iso"]), (None, None, None))
        self.assertEqual(stats["obp"], 1.0)
        self.assertIn("1.000", section)
        self.assertIn(">-</td>\n                <td class=\"text-center py-1\">1.000</td>", section)

    def test_the_player_page_computes_era_whip_and_strikeouts_and_walks_per_nine(self):
        response, section = self.section(self.pitcher)
        stats = response.context["ulmg_line"].pitch_stats
        self.assertEqual((stats["era"], stats["whip"], stats["k_9"], stats["bb_9"]), (4.5, 1.6, 13.5, 3.6))
        for text in ("4.50", "1.60", "13.5", "3.6"):
            self.assertIn(text, section)

    def test_no_innings_renders_a_dash_instead_of_a_pitching_rate(self):
        response, section = self.section(self.no_ip)
        stats = response.context["ulmg_line"].pitch_stats
        self.assertEqual((stats["era"], stats["whip"], stats["k_9"], stats["bb_9"]), (None, None, None, None))
        self.assertIn("ERA", section)
        self.assertIn(">-</td>", section)
        self.assertNotIn("0.00", section)

    def test_the_leaders_page_ranks_the_same_computed_rates(self):
        response = self.client.get(f"/leaders/{SEASON}/")
        self.assertEqual(response.status_code, 200)
        leaders = season_record.leaders(SEASON)
        batting = {board.key: board for board in leaders.batting}
        pitching = {board.key: board for board in leaders.pitching}
        averages = [row.player for row in batting["avg"].rows]
        self.assertLess(averages.index(self.hitter), averages.index(self.low))
        self.assertLess(averages.index(self.low), averages.index(self.hitless))
        self.assertNotIn(self.no_ab, averages)
        self.assertEqual(batting["avg"].rows[averages.index(self.hitter)].value, 10 / 32)
        self.assertEqual(batting["avg"].rows[averages.index(self.hitless)].value, 0.0)
        iso = {row.player: row.value for row in batting["iso"].rows}
        self.assertEqual(iso[self.hitter], (20 / 32) - (10 / 32))
        eras = [row.player for row in pitching["era"].rows]
        self.assertEqual(eras[0], self.shutout)
        self.assertLess(eras.index(self.shutout), eras.index(self.pitcher))
        self.assertNotIn(self.no_ip, eras)
        self.assertEqual(pitching["era"].rows[0].value, 0.0)
        self.assertEqual(pitching["k_9"].rows[0].player, self.pitcher)
        self.assertEqual(pitching["bb_9"].rows[0].player, self.shutout)
        content = response.content.decode()
        average = board_html(content, "avg")
        era = board_html(content, "era")
        self.assertIn(".313", average)
        self.assertIn(".000", average)
        self.assertIn("0.00", era)
        self.assertLess(era.index("Shutout Arm"), era.index("Rate Pitcher"))
        self.assertLess(era.index("0.00"), era.index("4.50"))
