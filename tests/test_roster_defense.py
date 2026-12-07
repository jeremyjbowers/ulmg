# ABOUTME: The roster Def column lists each carded position with its runs.
# ABOUTME: A position he does not qualify at stays off the column, and a player with no card keeps positions only.
from django.contrib.auth.models import User
from django.test import Client, TestCase, override_settings

from ulmg import models


@override_settings(CURRENT_SEASON=2027, CURRENT_SEASON_TYPE="offseason")
class RosterDefenseDisplayTestCase(TestCase):
    def setUp(self):
        self.client = Client()
        user = User.objects.create_user(username="mgr", password="secret")
        owner = models.Owner.objects.create(user=user, name="Manager")
        self.team = models.Team.objects.create(
            city="Test City",
            abbreviation="TST",
            nickname="Testers",
            division="Rickey",
            owner_obj=owner,
        )
        self.client.login(username="mgr", password="secret")

        self.two_way_glove = models.Player.objects.create(
            name="Two Spots",
            first_name="Two",
            last_name="Spots",
            position="C",
            level="A",
            team=self.team,
            throws="R",
            bats="R",
        )
        models.PlayerStatSeason.objects.create(
            player=self.two_way_glove,
            season=2026,
            classification="1-mlb",
            fg_positions=["1B", "C", "RF"],
            fielding_stats={
                "C": {"inn": 900.0, "frp": 10},
                "RF": {"inn": 80.0, "frp": -1},
            },
            hit_stats={"pa": 400, "avg": 0.250, "obp": 0.320, "slg": 0.400, "hr": 8, "sb": 1, "k_pct": 0.20, "bb_pct": 0.08, "wrc_plus": 100, "war": 1.5},
            is_career=False,
        )
        models.Card.objects.create(
            player=self.two_way_glove,
            season=2026,
            primary_position="C",
            defense={"RF": -0.4, "1B": 3.0, "C": 5.5},
        )

        self.no_glove = models.Player.objects.create(
            name="Bare Glove",
            first_name="Bare",
            last_name="Glove",
            position="OF",
            level="B",
            team=self.team,
            throws="R",
            bats="L",
        )
        models.PlayerStatSeason.objects.create(
            player=self.no_glove,
            season=2026,
            classification="1-mlb",
            fg_positions=["RF", "C"],
            hit_stats={"pa": 200, "avg": 0.240, "obp": 0.310, "slg": 0.380, "hr": 4, "sb": 2, "k_pct": 0.22, "bb_pct": 0.07, "wrc_plus": 95, "war": 0.8},
            is_career=False,
        )

    def test_two_carded_positions_show_scores_including_a_negative(self):
        self.assertEqual(self.two_way_glove.roster_defense_display(), "C +5.5, RF -0.4")

    def test_a_player_with_no_carded_defense_stays_blank(self):
        self.assertIsNone(self.no_glove.roster_defense_display())

    def _row(self, content, name):
        start = content.find(name)
        self.assertGreaterEqual(start, 0)
        return content[start:start + 700]

    def test_roster_and_print_def_columns_use_the_card(self):
        roster = self.client.get("/teams/tst/").content.decode()
        printed = self.client.get("/teams/tst/print/").content.decode()
        for content in (roster, printed):
            carded = self._row(content, "Two Spots")
            self.assertIn("C +5.5, RF -0.4", carded)
            self.assertNotIn("1B", carded)
            bare = self._row(content, "Bare Glove")
            self.assertIn("C, RF", bare)
            self.assertNotIn("+", bare)
            self.assertNotIn("-0", bare)
