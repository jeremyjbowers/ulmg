# ABOUTME: Tests the command that clears a FanGraphs id copied onto a same-name player.
# ABOUTME: The namesake loses the shared ids, MLB org, and copied MLB line; the keeper keeps them.

import datetime
from io import StringIO

from django.core.management import call_command
from django.test import TestCase

from ulmg import league, models


class ClearCopiedPlayerIdsTests(TestCase):
    def test_namesake_loses_shared_ids_org_and_mlb_line(self):
        team = models.Team.objects.create(
            abbreviation="HCH", city="Test", nickname="Hosts", division="Rickey"
        )
        season = league.current_season()
        # No age on the stat line, so the source birthdate cannot be told.
        # The owned player is the keeper even though the namesake is older.
        keeper = models.Player.objects.create(
            name="Miguel Vargas",
            position="IF",
            level="A",
            birthdate=datetime.date(1999, 11, 17),
            fg_id="19611",
            mlbam_id="666023",
            team=team,
        )
        namesake = models.Player.objects.create(
            name="Miguel Vargas",
            position="IF",
            level="B",
            birthdate=datetime.date(1990, 1, 1),
            fg_id="19611",
            mlbam_id="666023",
        )
        copied = {"pa": 400, "g": 100}
        keeper_line = models.PlayerStatSeason.objects.create(
            player=keeper,
            season=season,
            classification="1-mlb",
            mlb_org="CHW",
            hit_stats=copied,
        )
        models.PlayerStatSeason.objects.create(
            player=namesake,
            season=season,
            classification="1-mlb",
            mlb_org="CHW",
            hit_stats=dict(copied),
        )
        keeper.save()
        namesake.save()

        out = StringIO()
        call_command("clear_copied_player_ids", stdout=out)

        namesake.refresh_from_db()
        keeper.refresh_from_db()
        text = out.getvalue()

        self.assertTrue(models.Player.objects.filter(pk=namesake.pk).exists())
        self.assertFalse(namesake.fg_id)
        self.assertFalse(namesake.mlbam_id)
        self.assertFalse(namesake.current_mlb_org)
        self.assertFalse(
            models.PlayerStatSeason.objects.filter(
                player=namesake, classification="1-mlb"
            ).exists()
        )
        self.assertEqual(keeper.fg_id, "19611")
        self.assertEqual(keeper.mlbam_id, "666023")
        self.assertEqual(keeper.current_mlb_org, "CHW")
        self.assertTrue(
            models.PlayerStatSeason.objects.filter(pk=keeper_line.pk).exists()
        )
        self.assertEqual(keeper.team_id, team.id)
        self.assertIn("KEEP", text)
        self.assertIn("CLEAR", text)
        self.assertIn("1999-11-17", text)
        self.assertIn("1990-01-01", text)

    def test_birthdate_from_the_stat_line_beats_ownership(self):
        team = models.Team.objects.create(
            abbreviation="NYH", city="Test", nickname="Hosts", division="Rickey"
        )
        # FanGraphs age 25 in 2025 is age on June 30, which is 1999-11-17, not 2004-03-14.
        real = models.Player.objects.create(
            name="Mason Miller",
            position="P",
            level="A",
            birthdate=datetime.date(1999, 11, 17),
            fg_id="27464",
            mlbam_id="695243",
        )
        owned_copy = models.Player.objects.create(
            name="Mason Miller",
            position="P",
            level="A",
            birthdate=datetime.date(2004, 3, 14),
            fg_id="27464",
            mlbam_id="695243",
            team=team,
        )
        stats = {"pa": 10, "g": 8, "age": 25, "season": 2025, "playerid": "27464"}
        models.PlayerStatSeason.objects.create(
            player=real,
            season=2025,
            classification="1-mlb",
            mlb_org="SDP",
            hit_stats=stats,
        )
        models.PlayerStatSeason.objects.create(
            player=owned_copy,
            season=2025,
            classification="1-mlb",
            mlb_org="SDP",
            hit_stats=dict(stats),
        )

        call_command("clear_copied_player_ids", stdout=StringIO())

        real.refresh_from_db()
        owned_copy.refresh_from_db()
        self.assertEqual(real.fg_id, "27464")
        self.assertEqual(real.mlbam_id, "695243")
        self.assertFalse(owned_copy.fg_id)
        self.assertFalse(owned_copy.mlbam_id)
        self.assertEqual(owned_copy.team_id, team.id)
        self.assertFalse(
            models.PlayerStatSeason.objects.filter(
                player=owned_copy, classification="1-mlb"
            ).exists()
        )

    def test_oldest_birthdate_is_keeper_when_nobody_is_owned(self):
        older = models.Player.objects.create(
            name="Same Name",
            position="OF",
            level="B",
            birthdate=datetime.date(1988, 4, 2),
            fg_id="555",
            mlbam_id="777",
        )
        younger = models.Player.objects.create(
            name="Same Name",
            position="OF",
            level="B",
            birthdate=datetime.date(2001, 4, 2),
            fg_id="555",
            mlbam_id="777",
        )

        call_command("clear_copied_player_ids", stdout=StringIO())

        older.refresh_from_db()
        younger.refresh_from_db()
        self.assertEqual(older.fg_id, "555")
        self.assertEqual(older.mlbam_id, "777")
        self.assertFalse(younger.fg_id)
        self.assertFalse(younger.mlbam_id)
        self.assertTrue(models.Player.objects.filter(pk=younger.pk).exists())

    def test_dry_run_prints_and_writes_nothing(self):
        keeper = models.Player.objects.create(
            name="Dry Run",
            position="IF",
            level="A",
            birthdate=datetime.date(1995, 5, 5),
            fg_id="42",
            mlbam_id="43",
            team=models.Team.objects.create(
                abbreviation="DRY", city="Test", nickname="Hosts", division="Rickey"
            ),
        )
        namesake = models.Player.objects.create(
            name="Dry Run",
            position="IF",
            level="B",
            birthdate=datetime.date(2002, 2, 2),
            fg_id="42",
            mlbam_id="43",
        )
        models.PlayerStatSeason.objects.create(
            player=namesake,
            season=league.current_season(),
            classification="1-mlb",
            mlb_org="CHW",
            hit_stats={"pa": 1, "g": 1},
        )
        namesake.save()

        out = StringIO()
        call_command("clear_copied_player_ids", "--dry-run", stdout=out)

        namesake.refresh_from_db()
        keeper.refresh_from_db()
        self.assertEqual(namesake.fg_id, "42")
        self.assertEqual(namesake.mlbam_id, "43")
        self.assertTrue(
            models.PlayerStatSeason.objects.filter(
                player=namesake, classification="1-mlb"
            ).exists()
        )
        self.assertEqual(keeper.fg_id, "42")
        text = out.getvalue()
        self.assertIn("DRY RUN", text)
        self.assertIn("KEEP", text)
        self.assertIn("CLEAR", text)

    def test_player_who_does_not_share_an_id_is_left_alone(self):
        solo = models.Player.objects.create(
            name="Only Player",
            position="C",
            level="A",
            birthdate=datetime.date(1992, 8, 8),
            fg_id="100",
            mlbam_id="200",
            current_mlb_org="NYY",
        )
        line = models.PlayerStatSeason.objects.create(
            player=solo,
            season=league.current_season(),
            classification="1-mlb",
            mlb_org="NYY",
            hit_stats={"pa": 20, "g": 15},
        )
        solo.save()

        call_command("clear_copied_player_ids", stdout=StringIO())

        solo.refresh_from_db()
        self.assertEqual(solo.fg_id, "100")
        self.assertEqual(solo.mlbam_id, "200")
        self.assertEqual(solo.current_mlb_org, "NYY")
        self.assertTrue(models.PlayerStatSeason.objects.filter(pk=line.pk).exists())

    def test_namesake_keeps_his_own_lines_and_loses_lines_from_the_shared_id(self):
        team = models.Team.objects.create(
            abbreviation="OWN", city="Test", nickname="Hosts", division="Rickey"
        )
        keeper = models.Player.objects.create(
            name="Two Lines",
            position="OF",
            level="A",
            birthdate=datetime.date(1997, 7, 7),
            fg_id="321",
            mlbam_id="654",
            team=team,
        )
        namesake = models.Player.objects.create(
            name="Two Lines",
            position="OF",
            level="B",
            birthdate=datetime.date(2005, 1, 9),
            fg_id="321",
            mlbam_id="654",
        )
        models.PlayerStatSeason.objects.create(
            player=keeper,
            season=2025,
            classification="2-milb",
            mlb_org="CHW",
            hit_stats={"pa": 300, "playerid": "321"},
        )
        copied_milb = models.PlayerStatSeason.objects.create(
            player=namesake,
            season=2025,
            classification="2-milb",
            mlb_org="CHW",
            hit_stats={"pa": 300, "playerid": "321"},
        )
        own_milb = models.PlayerStatSeason.objects.create(
            player=namesake,
            season=2024,
            classification="2-milb",
            mlb_org="AZ",
            hit_stats={"pa": 40, "g": 12},
        )
        own_sim = models.PlayerStatSeason.objects.create(
            player=namesake,
            season=2026,
            classification="6-ulmg",
            hit_stats={"pa": 9},
        )
        models.PlayerStatSeason.objects.create(
            player=namesake,
            season=league.current_season(),
            classification="1-mlb",
            mlb_org="CHW",
            hit_stats={"pa": 300, "g": 100},
        )

        call_command("clear_copied_player_ids", stdout=StringIO())

        self.assertFalse(models.PlayerStatSeason.objects.filter(pk=copied_milb.pk).exists())
        self.assertTrue(models.PlayerStatSeason.objects.filter(pk=own_milb.pk).exists())
        self.assertTrue(models.PlayerStatSeason.objects.filter(pk=own_sim.pk).exists())
        self.assertFalse(
            models.PlayerStatSeason.objects.filter(
                player=namesake, classification="1-mlb"
            ).exists()
        )
        namesake.refresh_from_db()
        self.assertFalse(namesake.fg_id)
        self.assertFalse(namesake.mlbam_id)
