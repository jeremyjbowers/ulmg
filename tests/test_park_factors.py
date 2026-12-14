# ABOUTME: Tests the Baseball Savant park-factor loader: the page parser, the venue columns, and a live load.
# ABOUTME: The page fixture is a real leaderboard row. The live test reads the current Savant page.

import json
import tempfile
from io import StringIO
from pathlib import Path

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase

from ulmg import models
from ulmg.park_factors import parks_from_html, venue_defaults

# Coors Field, 2025, from the Statcast park-factor leaderboard.
COORS = {
    "venue_id": "19",
    "venue_name": "Coors Field",
    "name_display_club": "Rockies",
    "index_woba": "115",
    "index_wobacon": "115",
    "index_xwobacon": "102",
    "index_runs": "132",
    "index_obp": "113",
    "index_hits": "120",
    "index_1b": "118",
    "index_2b": "126",
    "index_3b": "200",
    "index_hr": "110",
    "index_bb": "99",
    "index_so": "89",
    "year_range": "2025",
    "n_pa": "17969",
}


def _page(rows):
    return "<html><script>var data = " + json.dumps(rows) + ";</script></html>"


class ParkFactorParseTest(SimpleTestCase):
    def test_the_leaderboard_script_is_the_park_table(self):
        parks = parks_from_html(_page([COORS, {**COORS, "venue_id": "2", "venue_name": "Petco Park"}]))
        self.assertEqual([park["venue_name"] for park in parks], ["Coors Field", "Petco Park"])

    def test_a_page_without_the_table_is_refused(self):
        with self.assertRaises(ValueError):
            parks_from_html("<html><script>var other = 1;</script></html>")

    def test_indexes_become_the_venue_columns(self):
        defaults = venue_defaults(COORS)
        self.assertEqual(defaults["name"], "Coors Field")
        self.assertEqual(defaults["mlb_team"], "Rockies")
        self.assertEqual(defaults["park_factor"], 115)
        self.assertEqual(defaults["pf_wobacon"], 115)
        self.assertEqual(defaults["pf_runs"], 132)
        self.assertEqual(defaults["pf_1b"], 118)
        self.assertEqual(defaults["pf_2b"], 126)
        self.assertEqual(defaults["pf_3b"], 200)
        self.assertEqual(defaults["pf_hr"], 110)
        self.assertEqual(defaults["pf_bb"], 99)
        self.assertEqual(defaults["pf_so"], 89)
        self.assertEqual(defaults["pf_pa"], 17969)
        self.assertEqual(defaults["pf_years"], "2025")
        self.assertIn("venueId=19", defaults["mlb_venue_url"])

    def test_a_missing_index_stays_unscored(self):
        row = {**COORS, "index_3b": None, "index_hr": ""}
        defaults = venue_defaults(row)
        self.assertIsNone(defaults["pf_3b"])
        self.assertIsNone(defaults["pf_hr"])


class ParkFactorLoadTest(TestCase):
    def test_a_saved_page_updates_the_venue_and_leaves_the_rest(self):
        team = models.Team.objects.create(city="Denver", abbreviation="COL", nickname="Bears")
        venue = models.Venue.objects.create(
            name="Coors Field",
            mlb_team="Rockies",
            mlb_venue_id="19",
            mlb_venue_url="https://example.test/old",
            team=team,
            rules={"roof": "open"},
            sprites={"plate_svg": "<g></g>"},
            park_factor=100,
        )
        page = self._page("update", _page([{**COORS, "index_runs": "125", "year_range": "2023-2025"}]))

        out = StringIO()
        call_command("load_park_factors", file=str(page), rolling=1, year=2025, stdout=out)
        self.assertIn("Stored 1 park for 2023-2025.", out.getvalue())

        venue.refresh_from_db()
        self.assertEqual(models.Venue.objects.filter(mlb_venue_id="19").count(), 1)
        self.assertEqual(venue.park_factor, 115)
        self.assertEqual(venue.pf_runs, 125)
        self.assertEqual(venue.pf_years, "2023-2025")
        self.assertEqual(venue.team_id, team.id)
        self.assertEqual(venue.rules, {"roof": "open"})
        self.assertEqual(venue.sprites, {"plate_svg": "<g></g>"})

    def test_a_dry_run_writes_nothing(self):
        page = self._page("dry", _page([COORS]))
        out = StringIO()
        call_command("load_park_factors", file=str(page), dry_run=True, stdout=out)
        self.assertIn("Would store 1 park for 2025.", out.getvalue())
        self.assertEqual(models.Venue.objects.count(), 0)

    def test_a_file_without_the_table_is_an_error(self):
        page = self._page("empty", "<html></html>")
        with self.assertRaises(CommandError):
            call_command("load_park_factors", file=str(page))

    def _page(self, name, html):
        folder = Path(tempfile.mkdtemp())
        path = folder / f"{name}.html"
        path.write_text(html)
        self.addCleanup(lambda: path.unlink(missing_ok=True))
        return path


class SutterHealthParkTest(TestCase):
    def test_the_highlanders_play_at_sutter_health_park(self):
        import importlib

        from django.apps import apps

        migration = importlib.import_module("ulmg.migrations.0131_sutter_health_park")
        from ulmg.park_factors import SUTTER_HEALTH_PARK, venue_defaults

        # The page also lists xwOBAcon, xBACON and HardHit. Venue has no columns for those.
        defaults = venue_defaults(SUTTER_HEALTH_PARK)
        self.assertEqual(defaults["pf_years"], "2025-2026")
        self.assertEqual(defaults["pf_wobacon"], 111)
        self.assertEqual(defaults["pf_bacon"], 109)
        self.assertEqual(SUTTER_HEALTH_PARK["index_xwobacon"], "101")
        self.assertEqual(SUTTER_HEALTH_PARK["index_xbacon"], "101")
        self.assertEqual(SUTTER_HEALTH_PARK["index_hardhit"], "97")
        self.assertNotIn("pf_xwobacon", defaults)
        self.assertNotIn("pf_hardhit", defaults)

        nyh = models.Team.objects.create(city="New York", abbreviation="NYH", nickname="Highlanders")
        other = models.Team.objects.create(city="Boston", abbreviation="BOS", nickname="Beans")
        previous = models.Venue.objects.create(
            name="Yankee Stadium",
            mlb_team="Yankees",
            mlb_venue_id="3313",
            mlb_venue_url="https://example.test/3313",
            park_factor=102,
            pf_hr=108,
            team=nyh,
        )
        nyh.home_field = previous
        nyh.save()
        fenway = models.Venue.objects.create(
            name="Fenway Park",
            mlb_team="Red Sox",
            mlb_venue_id="3",
            mlb_venue_url="https://example.test/3",
            park_factor=103,
            pf_hr=97,
            team=other,
        )
        other.home_field = fenway
        other.save()
        sutter = models.Venue.objects.create(
            name="Sutter Health Park",
            mlb_team="Athletics",
            mlb_venue_id="2529",
            mlb_venue_url="https://example.test/old",
            park_factor=100,
            rules={"roof": "open"},
            sprites={"plate_svg": "<g></g>"},
        )
        highlander_colors = ["#003087", "#E4002C", "#0C2340", "#C4CED3", "#FFFFFF"]
        other_colors = ["#0C2340", "#BD3039"]
        for team, codes in ((nyh, highlander_colors), (other, other_colors)):
            for slot, code in enumerate(codes, start=1):
                models.TeamColor.objects.create(team=team, name=f"Slot {slot}", hex=code, sort_order=slot)

        migration.give_nyh_sutter_health_park(apps, None)
        migration.give_nyh_sutter_health_park(apps, None)

        sutter.refresh_from_db()
        nyh.refresh_from_db()
        other.refresh_from_db()
        previous.refresh_from_db()
        fenway.refresh_from_db()

        self.assertEqual(models.Venue.objects.filter(mlb_venue_id="2529").count(), 1)
        self.assertEqual(sutter.name, "Sutter Health Park")
        self.assertEqual(sutter.mlb_team, "Athletics")
        self.assertEqual(sutter.park_factor, 111)
        self.assertEqual(sutter.pf_wobacon, 111)
        self.assertEqual(sutter.pf_bacon, 109)
        self.assertEqual(sutter.pf_runs, 123)
        self.assertEqual(sutter.pf_obp, 109)
        self.assertEqual(sutter.pf_h, 110)
        self.assertEqual(sutter.pf_1b, 105)
        self.assertEqual(sutter.pf_2b, 120)
        self.assertEqual(sutter.pf_3b, 76)
        self.assertEqual(sutter.pf_hr, 124)
        self.assertEqual(sutter.pf_bb, 107)
        self.assertEqual(sutter.pf_so, 94)
        self.assertEqual(sutter.pf_pa, 36371)
        self.assertEqual(sutter.pf_years, "2025-2026")
        self.assertIn("venueId=2529", sutter.mlb_venue_url)
        self.assertEqual(sutter.rules, {"roof": "open"})
        self.assertEqual(sutter.sprites, {"plate_svg": "<g></g>"})
        self.assertEqual(nyh.home_field_id, sutter.id)
        self.assertEqual(sutter.team_id, nyh.id)
        self.assertEqual(previous.park_factor, 102)
        self.assertEqual(previous.pf_hr, 108)
        self.assertEqual(other.home_field_id, fenway.id)
        self.assertEqual(fenway.park_factor, 103)
        self.assertEqual(fenway.pf_hr, 97)
        self.assertEqual(fenway.team_id, other.id)
        self.assertEqual(
            list(models.TeamColor.objects.filter(team=nyh).order_by("sort_order").values_list("hex", flat=True)),
            highlander_colors,
        )
        self.assertEqual(
            list(models.TeamColor.objects.filter(team=other).order_by("sort_order").values_list("hex", flat=True)),
            other_colors,
        )
        self.assertEqual(
            migration.Migration.dependencies,
            [("ulmg", "0130_halfplan_starter_mirp")],
        )

    def test_a_league_without_the_highlanders_is_left_alone(self):
        import importlib

        from django.apps import apps

        migration = importlib.import_module("ulmg.migrations.0131_sutter_health_park")

        kept = models.Venue.objects.create(
            name="Fenway Park",
            mlb_team="Red Sox",
            mlb_venue_id="3",
            mlb_venue_url="https://example.test/3",
            park_factor=103,
        )
        migration.give_nyh_sutter_health_park(apps, None)
        kept.refresh_from_db()
        self.assertEqual(kept.park_factor, 103)
        self.assertEqual(models.Venue.objects.filter(mlb_venue_id="2529").count(), 0)
        self.assertEqual(models.Team.objects.count(), 0)


class ParkFactorLiveTest(TestCase):
    def test_the_savant_leaderboard_loads_coors(self):
        out = StringIO()
        call_command("load_park_factors", year=2025, rolling=3, stdout=out)
        self.assertIn("2023-2025", out.getvalue())
        coors = models.Venue.objects.get(mlb_venue_id="19")
        self.assertEqual(coors.name, "Coors Field")
        self.assertGreater(coors.pf_runs, 110)
        self.assertGreater(coors.pf_hr, 100)
        self.assertEqual(coors.pf_years, "2023-2025")
        self.assertGreater(models.Venue.objects.count(), 20)
