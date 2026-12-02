# ABOUTME: Tests that Steamer and OOPSY projections load as their own stat seasons.
# ABOUTME: Real stats, sim lines, search, and the player page keep those rows separate.
import csv
import os
import tempfile
from pathlib import Path

from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import Client, TestCase, override_settings
from django.utils import timezone

from ulmg import models
from ulmg.mcp_app import services
from ulmg.projections import _projection_files, load_projections


HIT = [
    ["Name", "Team", "PA", "HR", "BB%", "K%", "wRC+", "WAR", "PlayerId", "MLBAMID"],
    ["Pete Crow-Armstrong", "CHC", "650.4", "33.2", "0.089", "0.244", "127", "6.4", "27769", "691718"],
    ["Nobody New", "NYY", "400", "10", "0.1", "0.2", "100", "1.0", "99999", "999999"],
]
PIT = [
    ["Name", "Team", "IP", "ERA", "K/9", "WAR", "PlayerId", "MLBAMID"],
    ["Pete Crow-Armstrong", "CHC", "2.0", "3.50", "9.0", "0.1", "27769", "691718"],
    ["Tarik Skubal", "NYM", "191.9", "2.79", "10.7", "5.5", "22267", "669373"],
]
OOPSY_HIT = [
    ["Name", "Team", "PA", "WAR", "PlayerId", "MLBAMID"],
    ["Pete Crow-Armstrong", "CHC", "679", "6.8", "27769", "691718"],
]


def _write(directory, name, rows):
    path = Path(directory) / name
    with path.open("w", newline="") as handle:
        csv.writer(handle).writerows(rows)
    return path


@override_settings(CURRENT_SEASON=2027, CURRENT_SEASON_TYPE="midseason")
class LoadProjectionsTestCase(TestCase):
    def setUp(self):
        self.hitter = models.Player.objects.create(
            name="Pete Crow-Armstrong",
            position="OF",
            level="V",
            fg_id="27769",
            mlbam_id="691718",
        )
        self.pitcher = models.Player.objects.create(
            name="Tarik Skubal",
            position="P",
            level="V",
            fg_id="22267",
            mlbam_id="669373",
        )
        models.PlayerStatSeason.objects.create(
            player=self.hitter,
            season=2026,
            classification="1-mlb",
            is_career=False,
            hit_stats={"pa": 600, "hr": 30, "war": 5.0, "k_pct": 0.2, "bb_pct": 0.08},
        )
        self.client = Client()
        user = User.objects.create_user(username="proj", email="proj@example.com", password="x")
        self.client.force_login(user)

    def _load(self, directory, *, dry_run=False):
        return load_projections(directory, dry_run=dry_run)

    def test_loader_stores_each_system_apart_from_real_stats(self):
        with tempfile.TemporaryDirectory() as directory:
            _write(directory, "2027_steamer_hit.csv", HIT)
            _write(directory, "2027_steamer_pit.csv", PIT)
            _write(directory, "2027_oopsy_hit.csv", OOPSY_HIT)
            summary = self._load(directory)

        self.assertEqual(summary["skipped"], 1)
        steamer = models.PlayerStatSeason.objects.get(
            player=self.hitter, season=2027, classification=models.PlayerStatSeason.STEAMER
        )
        self.assertFalse(steamer.is_career)
        self.assertFalse(steamer.carded)
        self.assertEqual(steamer.hit_stats["pa"], 650.4)
        self.assertEqual(steamer.hit_stats["hr"], 33.2)
        self.assertEqual(steamer.hit_stats["wrc_plus"], 127.0)
        self.assertEqual(steamer.hit_stats["k_pct"], 0.244)
        self.assertEqual(steamer.hit_stats["war"], 6.4)
        self.assertEqual(steamer.hit_stats["team"], "CHC")
        self.assertEqual(steamer.pitch_stats["ip"], 2.0)
        self.assertEqual(steamer.pitch_stats["k_9"], 9.0)
        self.assertEqual(
            models.PlayerStatSeason.objects.get(
                player=self.pitcher, season=2027, classification=models.PlayerStatSeason.STEAMER
            ).pitch_stats["era"],
            2.79,
        )
        oopsy = models.PlayerStatSeason.objects.get(
            player=self.hitter, season=2027, classification=models.PlayerStatSeason.OOPSY
        )
        self.assertEqual(oopsy.hit_stats["war"], 6.8)
        self.assertIsNone(oopsy.pitch_stats)
        self.assertEqual(self.hitter.get_best_stat_season().classification, "1-mlb")
        self.assertEqual(self.hitter.get_best_stat_season().season, 2026)

    def test_reload_updates_the_same_row(self):
        with tempfile.TemporaryDirectory() as directory:
            _write(directory, "2027_steamer_hit.csv", HIT)
            self._load(directory)
            revised = [row[:] for row in HIT]
            revised[1][7] = "7.1"
            _write(directory, "2027_steamer_hit.csv", revised)
            self._load(directory)

        rows = models.PlayerStatSeason.objects.filter(
            player=self.hitter, season=2027, classification=models.PlayerStatSeason.STEAMER
        )
        self.assertEqual(rows.count(), 1)
        self.assertEqual(rows.get().hit_stats["war"], 7.1)

    def test_dry_run_writes_nothing(self):
        with tempfile.TemporaryDirectory() as directory:
            _write(directory, "2027_steamer_hit.csv", HIT)
            summary = self._load(directory, dry_run=True)
        self.assertGreater(summary["matched"], 0)
        self.assertFalse(
            models.PlayerStatSeason.objects.filter(classification=models.PlayerStatSeason.STEAMER).exists()
        )

    def test_command_loads_a_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            _write(directory, "2027_steamer_hit.csv", HIT)
            call_command("load_projections", directory)
        self.assertTrue(
            models.PlayerStatSeason.objects.filter(
                player=self.hitter, classification=models.PlayerStatSeason.STEAMER
            ).exists()
        )

    def test_player_page_shows_projections_apart_from_real_stats(self):
        with tempfile.TemporaryDirectory() as directory:
            _write(directory, "2027_steamer_hit.csv", HIT)
            _write(directory, "2027_oopsy_hit.csv", OOPSY_HIT)
            self._load(directory)
        response = self.client.get(f"/players/{self.hitter.id}/")
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn("2027 Steamer", content)
        self.assertIn("2027 OOPSY", content)
        hitting = content[content.index("Hitting Stats"):]
        self.assertNotIn("Steamer", hitting)
        self.assertNotIn("OOPSY", hitting)
        self.assertIn("2026", hitting)

    def test_search_keeps_projections_out_until_asked(self):
        with tempfile.TemporaryDirectory() as directory:
            _write(directory, "2027_steamer_hit.csv", HIT)
            _write(directory, "2027_oopsy_hit.csv", OOPSY_HIT)
            self._load(directory)

        real = services.search_players(season=2027, name="Crow")
        self.assertEqual(real["count"], 0)

        steamer = services.search_players(season=2027, projection="steamer", name="Crow")
        self.assertEqual(steamer["count"], 1)
        self.assertEqual(steamer["players"][0]["name"], "Pete Crow-Armstrong")
        self.assertEqual(steamer["players"][0]["stats"]["classification"], models.PlayerStatSeason.STEAMER)
        self.assertEqual(steamer["players"][0]["stats"]["hit"]["war"], 6.4)

        page = self.client.get(
            "/search/filter/",
            {"season": "2027", "classification": models.PlayerStatSeason.STEAMER, "pa_cutoff": "600"},
        )
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Pete Crow-Armstrong")
        missed = self.client.get(
            "/search/filter/",
            {"season": "2027", "classification": models.PlayerStatSeason.STEAMER, "pa_cutoff": "700"},
        )
        self.assertNotContains(missed, "Pete Crow-Armstrong")

        refused = services.search_players(season=2027, projection="zips")
        self.assertIn("error", refused)

    def test_mcp_player_query_includes_projections_beside_real_stats(self):
        with tempfile.TemporaryDirectory() as directory:
            _write(directory, "2027_steamer_hit.csv", HIT)
            _write(directory, "2027_oopsy_hit.csv", OOPSY_HIT)
            self._load(directory)

        found = services.search_players(name="Crow")
        self.assertEqual(found["count"], 1)
        player = found["players"][0]
        self.assertEqual(player["stats"]["classification"], "1-mlb")
        self.assertEqual(player["stats"]["season"], 2026)
        by_system = {row["system"]: row for row in player["projections"]}
        self.assertEqual(set(by_system), {"Steamer", "OOPSY"})
        self.assertEqual(by_system["Steamer"]["season"], 2027)
        self.assertEqual(by_system["Steamer"]["classification"], models.PlayerStatSeason.STEAMER)
        self.assertEqual(by_system["Steamer"]["hit"]["war"], 6.4)
        self.assertEqual(by_system["OOPSY"]["hit"]["war"], 6.8)

        real = services.search_players(name="Crow", season=2026)
        self.assertEqual(real["count"], 1)
        real_player = real["players"][0]
        self.assertEqual(real_player["stats"]["classification"], "1-mlb")
        self.assertEqual(
            {row["system"] for row in real_player["projections"]},
            {"Steamer", "OOPSY"},
        )


class ProjectionLoadJobTests(TestCase):
    def test_the_projection_csvs_live_in_the_data_directory(self):
        folder = Path(__file__).resolve().parents[1] / "data" / "projections"
        names = sorted(path.name for path in folder.glob("*.csv"))
        self.assertEqual(
            names,
            [
                "2027_oopsy_hit.csv",
                "2027_oopsy_pit.csv",
                "2027_steamer_hit.csv",
                "2027_steamer_pit.csv",
            ],
        )

    def test_a_one_off_job_is_queued_to_load_them(self):
        job = models.ScheduledJob.objects.get(name="Load 2027 projections")
        self.assertEqual(job.command, "load_projections")
        self.assertEqual(job.args, "data/projections")
        self.assertEqual(job.mode, models.ScheduledJob.ONCE)
        self.assertTrue(job.enabled)
        self.assertIsNotNone(job.run_at)
        self.assertEqual(job.next_run, job.run_at)
        self.assertLessEqual(job.next_run, timezone.now())

    def test_the_loader_finds_that_directory_from_another_cwd(self):
        with tempfile.TemporaryDirectory() as elsewhere:
            previous = os.getcwd()
            os.chdir(elsewhere)
            try:
                found = _projection_files("data/projections")
            finally:
                os.chdir(previous)
        self.assertEqual(
            sorted(path.name for path, _match in found),
            [
                "2027_oopsy_hit.csv",
                "2027_oopsy_pit.csv",
                "2027_steamer_hit.csv",
                "2027_steamer_pit.csv",
            ],
        )
