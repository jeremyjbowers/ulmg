# ABOUTME: Tests for the resumable MLB bio crawl.
# ABOUTME: Covers retries, permanent 404s, malformed rows, and checkpoint resume.
import datetime
import json
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone

from ulmg import models
from ulmg.mlb_bio import (
    PermanentMiss,
    TransientFailure,
    already_updated,
    fetch_json,
    preserve_bios,
)


class _Response:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


def _person(mlbam_id, name="Ada Player", team_id=111, position="SS"):
    return {
        "id": mlbam_id,
        "fullName": name,
        "firstName": name.split()[0],
        "lastName": name.split()[-1],
        "birthDate": "1994-06-09",
        "height": "5' 10\"",
        "weight": 170,
        "batSide": {"code": "L"},
        "pitchHand": {"code": "R"},
        "primaryPosition": {"abbreviation": position},
        "currentTeam": {"id": team_id},
        "draftYear": 2016,
        "birthCity": "Boston",
        "birthStateProvince": "MA",
        "birthCountry": "USA",
        "mlbDebutDate": "2018-04-01",
        "active": True,
    }


class FetchJsonTests(TestCase):
    def test_retries_timeout_then_returns_json(self):
        calls = {"n": 0}

        def get(url):
            calls["n"] += 1
            if calls["n"] == 1:
                raise TimeoutError("timed out")
            return _Response(200, {"ok": True})

        slept = []
        payload = fetch_json(get, "https://statsapi.mlb.com/player", sleep=slept.append)
        self.assertEqual(payload, {"ok": True})
        self.assertEqual(calls["n"], 2)
        self.assertEqual(slept, [0.5])

    def test_retries_server_error_then_returns_json(self):
        calls = {"n": 0}

        def get(url):
            calls["n"] += 1
            if calls["n"] == 1:
                return _Response(503, {})
            return _Response(200, {"people": []})

        payload = fetch_json(get, "https://statsapi.mlb.com/player", sleep=lambda _s: None)
        self.assertEqual(payload, {"people": []})
        self.assertEqual(calls["n"], 2)

    def test_does_not_retry_404(self):
        calls = {"n": 0}

        def get(url):
            calls["n"] += 1
            return _Response(404, {})

        with self.assertRaises(PermanentMiss):
            fetch_json(get, "https://statsapi.mlb.com/missing", sleep=lambda _s: None)
        self.assertEqual(calls["n"], 1)

    def test_gives_up_on_repeated_timeouts(self):
        calls = {"n": 0}

        def get(url):
            calls["n"] += 1
            raise TimeoutError("timed out")

        with self.assertRaises(TransientFailure):
            fetch_json(get, "https://statsapi.mlb.com/slow", sleep=lambda _s: None, attempts=4)
        self.assertEqual(calls["n"], 4)

    def test_retries_malformed_json_then_succeeds(self):
        calls = {"n": 0}

        def get(url):
            calls["n"] += 1
            if calls["n"] == 1:
                return _Response(200, json.JSONDecodeError("bad", "doc", 0))
            return _Response(200, {"id": 1})

        payload = fetch_json(get, "https://statsapi.mlb.com/person", sleep=lambda _s: None)
        self.assertEqual(payload["id"], 1)
        self.assertEqual(calls["n"], 2)


class PreserveBiosTests(TestCase):
    def _get(self, pages):
        calls = []

        def get(url):
            calls.append(url)
            if url not in pages:
                return _Response(404, {})
            page = pages[url]
            if isinstance(page, Exception):
                raise page
            return _Response(page[0], page[1])

        get.calls = calls
        return get

    def test_skips_malformed_player_and_keeps_the_rest(self):
        good = _person(10, "Good Player")
        pages = {
            "https://statsapi.mlb.com/api/v1/sports/1/players?season=2026": (
                200,
                {"people": [{"fullName": "No Id"}, good]},
            ),
            "https://statsapi.mlb.com/api/v1/teams/": (
                200,
                {"teams": []},
            ),
        }
        get = self._get(pages)
        with patch("ulmg.mlb_bio.time.sleep"):
            result = preserve_bios(get, self._outdir(), season=2026)

        self.assertEqual(result["saved"], 1)
        self.assertEqual(result["errors"], 1)
        rows = _read_jsonl(self.output / "mlb_player_bios.jsonl")
        self.assertEqual(rows[0]["mlbam_id"], "10")
        self.assertEqual(rows[0]["height"], "5' 10\"")
        self.assertEqual(rows[0]["weight"], 170)
        self.assertEqual(rows[0]["bats"], "L")
        self.assertEqual(rows[0]["throws"], "R")
        self.assertEqual(rows[0]["mlb_org"], "BOS")
        errors = (self.output / "errors.jsonl").read_text()
        self.assertIn("missing mlbam id", errors)
        checkpoint = json.loads((self.output / "checkpoint.json").read_text())
        self.assertIn("10", checkpoint["saved_ids"])

    def test_resume_skips_saved_ids_and_uses_last_modified(self):
        player = models.Player.objects.create(
            name="Existing Player",
            mlbam_id="20",
            position="DH",
            bats="R",
        )
        models.Player.objects.filter(pk=player.pk).update(
            last_modified=timezone.now() - datetime.timedelta(days=2)
        )
        fresh = models.Player.objects.create(
            name="Fresh Player",
            mlbam_id="21",
            position="OF",
            bats="R",
        )
        outdir = self._outdir()
        started = (timezone.now() - datetime.timedelta(hours=1)).isoformat()
        (outdir / "checkpoint.json").write_text(json.dumps({
            "started_at": started,
            "saved_ids": ["10"],
            "permanent_misses": [],
            "completed_pages": [],
        }))
        (outdir / "mlb_player_bios.jsonl").write_text(json.dumps({
            "mlbam_id": "10",
            "name": "Already Saved",
            "bats": "L",
            "throws": "R",
            "position": "IF",
            "mlb_org": "NYY",
            "birth_date": "1990-01-01",
            "height": "6' 0\"",
            "weight": 200,
        }) + "\n")
        pages = {
            "https://statsapi.mlb.com/api/v1/sports/1/players?season=2026": (
                200,
                {"people": [
                    _person(10, "Already Saved"),
                    _person(20, "Existing Player", team_id=147, position="CF"),
                    _person(21, "Fresh Player", team_id=147, position="CF"),
                    _person(30, "Brand New", team_id=147, position="P"),
                ]},
            ),
            "https://statsapi.mlb.com/api/v1/teams/": (200, {"teams": []}),
        }
        get = self._get(pages)
        preserve_bios(get, outdir, season=2026)

        player.refresh_from_db()
        fresh.refresh_from_db()
        self.assertEqual(player.bats, "L")
        self.assertEqual(player.throws, "R")
        self.assertEqual(player.position, "OF")
        self.assertEqual(player.birthdate, datetime.date(1994, 6, 9))
        self.assertEqual(player.current_mlb_org, "NYY")
        self.assertEqual(fresh.bats, "R")
        self.assertEqual(fresh.position, "OF")
        self.assertFalse(models.Player.objects.filter(mlbam_id="30").exists())
        missing = (outdir / "mlb_player_bios_missing.csv").read_text()
        self.assertIn("30", missing)
        self.assertNotIn("\n20,", missing)
        saved_ids = {row["mlbam_id"] for row in _read_jsonl(outdir / "mlb_player_bios.jsonl")}
        self.assertEqual(saved_ids, {"10", "20", "21", "30"})

        calls_after_first = len(get.calls)
        preserve_bios(get, outdir, season=2026)
        self.assertEqual(len(get.calls), calls_after_first)
        fresh.refresh_from_db()
        self.assertEqual(fresh.bats, "R")

    def test_roster_404_does_not_abort_and_is_not_retried_next_run(self):
        pages = {
            "https://statsapi.mlb.com/api/v1/sports/1/players?season=2026": (
                200,
                {"people": []},
            ),
            "https://statsapi.mlb.com/api/v1/teams/": (
                200,
                {"teams": [
                    {"id": 111, "name": "Boston Red Sox", "abbreviation": "BOS", "sport": {"id": 1}},
                    {"id": 147, "name": "New York Yankees", "abbreviation": "NYY", "sport": {"id": 1}},
                ]},
            ),
            "https://statsapi.mlb.com/api/v1/teams/147/roster?rosterType=40Man&season=2026&hydrate=person": (
                200,
                {"roster": [{
                    "person": _person(40, "Roster Player", team_id=147, position="P"),
                    "status": {"description": "Active"},
                }]},
            ),
        }
        get = self._get(pages)
        outdir = self._outdir()
        result = preserve_bios(get, outdir, season=2026, roster_types=("40Man",))
        self.assertGreaterEqual(result["saved"], 1)
        errors = (outdir / "errors.jsonl").read_text()
        self.assertIn("111_40Man", errors)
        rows = _read_jsonl(outdir / "mlb_player_bios.jsonl")
        self.assertEqual(rows[0]["mlbam_id"], "40")
        calls = len(get.calls)
        preserve_bios(get, outdir, season=2026, roster_types=("40Man",))
        self.assertEqual(get.calls[calls:], [])

    def test_later_roster_fills_blank_status_without_a_second_row(self):
        person = _person(60, "Status Player", team_id=147, position="RF")
        roster_url = (
            "https://statsapi.mlb.com/api/v1/teams/147/roster"
            "?rosterType=40Man&season=2026&hydrate=person"
        )
        pages = {
            "https://statsapi.mlb.com/api/v1/sports/1/players?season=2026": (200, {"people": [person]}),
            "https://statsapi.mlb.com/api/v1/teams/": (
                200,
                {"teams": [{"id": 147, "name": "New York Yankees", "abbreviation": "NYY", "sport": {"id": 1}}]},
            ),
            roster_url: (200, {"roster": [{"person": person, "status": {"description": "Active"}}]}),
        }
        outdir = self._outdir()
        result = preserve_bios(self._get(pages), outdir, season=2026, roster_types=("40Man",))
        rows = _read_jsonl(outdir / "mlb_player_bios.jsonl")
        self.assertEqual(result["saved"], 1)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["mlbam_id"], "60")
        self.assertEqual(rows[0]["roster_status"], "MLB")
        self.assertEqual(rows[0]["height"], "5' 10\"")

    def test_org_full_roster_does_not_label_a_player_mlb(self):
        person = _person(70, "Farm Player", team_id=158, position="P")
        full_url = (
            "https://statsapi.mlb.com/api/v1/teams/158/roster"
            "?rosterType=fullRoster&season=2026&hydrate=person"
        )
        pages = {
            "https://statsapi.mlb.com/api/v1/sports/1/players?season=2026": (200, {"people": []}),
            "https://statsapi.mlb.com/api/v1/teams/": (
                200,
                {"teams": [{
                    "id": 158,
                    "name": "Milwaukee Brewers",
                    "abbreviation": "MIL",
                    "sport": {"id": 1},
                }]},
            ),
            full_url: (200, {"roster": [{"person": person, "status": {"description": "Active"}}]}),
        }
        outdir = self._outdir()
        preserve_bios(self._get(pages), outdir, season=2026, roster_types=("fullRoster",))
        rows = _read_jsonl(outdir / "mlb_player_bios.jsonl")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["mlb_org"], "MIL")
        self.assertEqual(rows[0]["roster_status"], "")

    def test_roster_503_is_retried_and_then_saved(self):
        url = "https://statsapi.mlb.com/api/v1/teams/111/roster?rosterType=40Man&season=2026&hydrate=person"
        state = {"n": 0}

        def get(requested):
            if requested == url:
                state["n"] += 1
                if state["n"] < 3:
                    return _Response(503, {})
            pages = {
                "https://statsapi.mlb.com/api/v1/sports/1/players?season=2026": (200, {"people": []}),
                "https://statsapi.mlb.com/api/v1/teams/": (
                    200,
                    {"teams": [{"id": 111, "abbreviation": "BOS", "sport": {"id": 1}, "name": "Boston"}]},
                ),
                url: (200, {"roster": [{"person": _person(50), "status": {"description": "Active"}}]}),
            }
            status, payload = pages[requested]
            return _Response(status, payload)

        result = preserve_bios(get, self._outdir(), season=2026, roster_types=("40Man",))
        self.assertEqual(state["n"], 3)
        self.assertEqual(result["saved"], 1)

    def _outdir(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.output = Path(self._tmp.name)
        return self.output


def _read_jsonl(path):
    rows = []
    for line in Path(path).read_text().splitlines():
        if line.strip():
            rows.append(json.loads(line))
    return rows


class AlreadyUpdatedTests(TestCase):
    def test_last_modified_after_start_counts_as_updated(self):
        player = models.Player.objects.create(name="Touched", mlbam_id="77")
        started = timezone.now() - datetime.timedelta(minutes=5)
        self.assertTrue(already_updated(player, started, saved_ids=set()))

    def test_old_last_modified_still_needs_an_update(self):
        player = models.Player.objects.create(name="Stale", mlbam_id="78")
        models.Player.objects.filter(pk=player.pk).update(
            last_modified=timezone.now() - datetime.timedelta(days=3)
        )
        player.refresh_from_db()
        started = timezone.now() - datetime.timedelta(hours=1)
        self.assertFalse(already_updated(player, started, saved_ids=set()))

    def test_checkpoint_id_counts_as_saved_without_a_player(self):
        self.assertTrue(already_updated(None, timezone.now(), saved_ids={"9"} , mlbam_id="9"))
        self.assertFalse(already_updated(None, timezone.now(), saved_ids=set(), mlbam_id="9"))
