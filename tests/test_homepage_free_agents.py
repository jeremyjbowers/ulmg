# ABOUTME: The front page unowned list is players with no ULMG team.
# ABOUTME: An owned player stays off that list when his 30-man roster flag is still unset.
from django.contrib.auth.models import User
from django.test import TestCase, override_settings

from ulmg import models


HITTER_STATS = {
    "pa": 51,
    "avg": 0.268,
    "obp": 0.350,
    "slg": 0.425,
    "hr": 1,
    "sb": 0,
    "k_pct": 0.078,
    "bb_pct": 0.069,
    "wrc_plus": 69,
    "xavg": 0.196,
    "xwoba": 0.300,
    "xslg": 0.381,
    "obp_plus": 120,
    "slg_plus": 130,
    "war": 0.4,
}
PITCHER_STATS = {
    "g": 45,
    "gs": 12,
    "ip": 80.1,
    "era": 3.25,
    "whip": 1.05,
    "k_9": 9.5,
    "bb_9": 2.1,
    "hr_9": 1.0,
    "fip": 3.10,
    "xfip": 3.20,
    "siera": 3.15,
    "war": 2.4,
}


@override_settings(CURRENT_SEASON=2026, CURRENT_SEASON_TYPE="midseason")
class HomepageFreeAgentsTest(TestCase):
    def setUp(self):
        user = User.objects.create_user(username="mgr", password="secret")
        self.client.force_login(user)
        self.hch = models.Team.objects.create(
            city="Test City", abbreviation="HCH", nickname="Owners"
        )
        self.nyh = models.Team.objects.create(
            city="Other City", abbreviation="NYH", nickname="Hosts"
        )

    def stat_line(self, player, *, hit_stats=None, pitch_stats=None):
        # owned stays false and both roster flags stay false: the 30-man was never assigned.
        return models.PlayerStatSeason.objects.create(
            player=player,
            season=2026,
            classification="1-mlb",
            is_career=False,
            owned=False,
            is_ulmg_mlb_roster=False,
            is_ulmg_aaa_roster=False,
            hit_stats=hit_stats,
            pitch_stats=pitch_stats,
        )

    def test_owned_players_with_no_30_man_stay_off_the_front_page(self):
        vargas = models.Player.objects.create(
            name="Miguel Vargas",
            position="IF",
            level="A",
            team=self.hch,
            is_ulmg_mlb_roster=False,
            is_ulmg_aaa_roster=False,
            is_ulmg_35man_roster=False,
        )
        miller = models.Player.objects.create(
            name="Mason Miller",
            position="P",
            level="V",
            team=self.nyh,
            is_ulmg_mlb_roster=False,
            is_ulmg_aaa_roster=False,
            is_ulmg_35man_roster=False,
        )
        free_hitter = models.Player.objects.create(
            name="Free Agent Hitter", position="OF", level="A"
        )
        free_pitcher = models.Player.objects.create(
            name="Free Agent Pitcher", position="P", level="A"
        )
        self.stat_line(vargas, hit_stats=HITTER_STATS)
        self.stat_line(miller, pitch_stats=PITCHER_STATS)
        self.stat_line(free_hitter, hit_stats=HITTER_STATS)
        self.stat_line(free_pitcher, pitch_stats=PITCHER_STATS)

        self.assertTrue(vargas.is_owned)
        self.assertTrue(miller.is_owned)
        self.assertFalse(vargas.is_ulmg_mlb_roster)
        self.assertFalse(miller.is_ulmg_mlb_roster)

        page = self.client.get("/")
        self.assertEqual(page.status_code, 200)
        body = page.content.decode()
        self.assertNotIn("Miguel Vargas", body)
        self.assertNotIn("Mason Miller", body)
        self.assertIn("Free Agent Hitter", body)
        self.assertIn("Free Agent Pitcher", body)
