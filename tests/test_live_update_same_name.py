# ABOUTME: A live stat or roster update must not give one player's org or stats to a namesake.
# ABOUTME: Same name is not a match. An id is, and a missing id needs the name and birthdate together.
import json
import os
from datetime import date

from django.core.management import call_command
from django.test import TestCase, override_settings

from ulmg import models
from ulmg.management.commands.live_update_stats_from_fg_stats import Command


SEASON = 2026


def _player(name, born, **kwargs):
    kwargs.setdefault("position", "IF")
    return models.Player.objects.create(
        name=name,
        birthdate=born,
        **kwargs,
    )


class SameNameLiveUpdateTests(TestCase):
    def setUp(self):
        self.command = Command()

    def _apply(self, stat, league="mlb", side="bat"):
        classification = "1-mlb" if league == "mlb" else "2-milb"
        self.command.apply_stat(stat, SEASON, league, side, classification)

    def test_a_stat_line_for_one_player_does_not_change_a_namesake(self):
        real = _player("Miguel Vargas", date(1999, 11, 17), level="A", fg_id="19611")
        other = _player("Miguel Vargas", date(2004, 3, 14), level="B", fg_id="sa888001")
        other_season = models.PlayerStatSeason.objects.create(
            player=other,
            season=SEASON,
            classification="2-milb",
            mlb_org=None,
            hit_stats={"pa": 12},
            carded=False,
        )

        self._apply({
            "PlayerName": "Miguel Vargas",
            "playerid": "19611",
            "TeamNameAbb": "CHW",
            "PA": 480,
            "H": 110,
        })

        real_season = models.PlayerStatSeason.objects.get(
            player=real, season=SEASON, classification="1-mlb"
        )
        self.assertEqual(real_season.mlb_org, "CHW")
        self.assertEqual(real_season.hit_stats["pa"], 480)

        other_season.refresh_from_db()
        other.refresh_from_db()
        self.assertIsNone(other_season.mlb_org)
        self.assertEqual(other_season.hit_stats, {"pa": 12})
        self.assertFalse(
            models.PlayerStatSeason.objects.filter(player=other, classification="1-mlb").exists()
        )
        self.assertEqual(other.fg_id, "sa888001")
        self.assertNotEqual(other.current_mlb_org, "CHW")

    def test_a_row_with_no_id_and_no_birthdate_is_not_applied_to_either_namesake(self):
        real = _player("Mason Miller", date(1998, 8, 24), level="A", fg_id="27455")
        other = _player("Mason Miller", date(2002, 3, 30), level="B")

        self._apply({
            "PlayerName": "Mason Miller",
            "TeamNameAbb": "SDP",
            "PA": 40,
        })

        self.assertFalse(models.PlayerStatSeason.objects.filter(player=real).exists())
        self.assertFalse(models.PlayerStatSeason.objects.filter(player=other).exists())
        real.refresh_from_db()
        other.refresh_from_db()
        self.assertEqual(real.fg_id, "27455")
        self.assertIsNone(other.fg_id)
        self.assertIsNone(other.current_mlb_org)

    def test_a_row_with_no_id_matches_the_birthdate_and_not_the_other_name(self):
        real = _player("Miguel Vargas", date(1999, 11, 17), level="A", fg_id="19611")
        other = _player("Miguel Vargas", date(2009, 6, 8), level="B")

        self._apply({
            "PlayerName": "Miguel Vargas",
            "birthDate": "1999-11-17",
            "TeamNameAbb": "CHW",
            "PA": 20,
        })

        real_season = models.PlayerStatSeason.objects.get(player=real, season=SEASON)
        self.assertEqual(real_season.mlb_org, "CHW")
        self.assertEqual(real_season.hit_stats["pa"], 20)
        self.assertFalse(models.PlayerStatSeason.objects.filter(player=other).exists())
        other.refresh_from_db()
        self.assertIsNone(other.fg_id)
        self.assertNotEqual(other.current_mlb_org, "CHW")

    def test_a_baseball_reference_id_matches_one_player(self):
        real = _player(
            "Miguel Vargas", date(1999, 11, 17), level="A", bref_id="vargami01"
        )
        other = _player("Miguel Vargas", date(2008, 1, 31), level="B", fg_id="sa777001")

        self._apply({
            "PlayerName": "Miguel Vargas",
            "bbrefid": "vargami01",
            "TeamNameAbb": "CHW",
            "PA": 15,
        })

        real_season = models.PlayerStatSeason.objects.get(player=real, season=SEASON)
        self.assertEqual(real_season.mlb_org, "CHW")
        self.assertEqual(real_season.hit_stats["pa"], 15)
        self.assertFalse(models.PlayerStatSeason.objects.filter(player=other).exists())
        other.refresh_from_db()
        self.assertEqual(other.fg_id, "sa777001")

    @override_settings(
        ROSTER_TEAM_IDS=[(1, "ZZTEST", "Test Org")],
        CURRENT_SEASON=SEASON,
        CURRENT_SEASON_TYPE="midseason",
    )
    def test_a_roster_row_for_one_player_does_not_change_a_namesake(self):
        real = _player("Mason Miller", date(1998, 8, 24), level="A", fg_id="27455", position="P")
        other = _player("Mason Miller", date(2002, 3, 30), level="B", position="P")
        other_season = models.PlayerStatSeason.objects.create(
            player=other,
            season=SEASON,
            classification="2-milb",
            mlb_org=None,
            hit_stats={"pa": 4},
        )
        path = os.path.join("data", "rosters", "ZZTEST_roster.json")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        try:
            with open(path, "w") as handle:
                json.dump([{
                    "player": "Mason Miller",
                    "position": "P",
                    "oPlayerId": "27455",
                    "mlbamid": "695243",
                    "dbTeam": "SDP",
                    "role": "1",
                    "mlevel": "MLB",
                    "type": "mlb-sl",
                    "roster40": "Y",
                    "birthDate": "1998-08-24",
                }], handle)
            call_command("live_update_status_from_fg_rosters")
        finally:
            if os.path.exists(path):
                os.remove(path)

        real_season = models.PlayerStatSeason.objects.get(
            player=real, season=SEASON, classification="1-mlb"
        )
        self.assertEqual(real_season.mlb_org, "SDP")
        other_season.refresh_from_db()
        other.refresh_from_db()
        self.assertIsNone(other_season.mlb_org)
        self.assertEqual(other_season.hit_stats, {"pa": 4})
        self.assertFalse(
            models.PlayerStatSeason.objects.filter(player=other, classification="1-mlb").exists()
        )
        self.assertIsNone(other.fg_id)
        self.assertIsNone(other.mlbam_id)
        self.assertNotEqual(other.current_mlb_org, "SDP")
