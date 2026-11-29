# ABOUTME: Tests which order file draft_generate_order reads.
# ABOUTME: Omitting the path uses data/ulmg/{year}-{season}-{draft_type}-order.txt. A given path wins.

import os
import tempfile
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

from django.core.management import call_command
from django.test import TestCase

from ulmg import models


ROOT = Path(__file__).resolve().parents[1]
YEAR = "2026"
SEASON = "midseason"
DRAFT_TYPE = "aa"
DEFAULT_PATH = ROOT / "data" / "ulmg" / f"{YEAR}-{SEASON}-{DRAFT_TYPE}-order.txt"


def _lines(path):
    return [line for line in Path(path).read_text().split("\n") if line != ""]


def _abbreviation(line):
    return line.split("|", 1)[0]


class DraftGenerateOrderTest(TestCase):
    def setUp(self):
        previous = os.getcwd()
        os.chdir(ROOT)
        self.addCleanup(lambda: os.chdir(previous))

    def _picks_for(self, lines):
        for line in lines:
            abbreviation = _abbreviation(line)
            team = models.Team.objects.create(
                abbreviation=abbreviation,
                city=abbreviation,
                nickname="Order",
            )
            models.DraftPick.objects.create(
                year=YEAR,
                season=SEASON,
                draft_type=DRAFT_TYPE,
                draft_round=1,
                original_team=team,
                team=team,
            )

    def _assert_round_one(self, lines):
        for index, line in enumerate(lines, start=1):
            pick = models.DraftPick.objects.get(
                year=YEAR,
                season=SEASON,
                draft_type=DRAFT_TYPE,
                draft_round=1,
                original_team__abbreviation=_abbreviation(line),
            )
            self.assertEqual(pick.pick_number, index, line)

    def test_an_omitted_path_reads_the_default_order_file(self):
        lines = _lines(DEFAULT_PATH)
        self._picks_for(lines)
        with redirect_stdout(StringIO()):
            call_command("draft_generate_order", YEAR, SEASON, DRAFT_TYPE)
        self._assert_round_one(lines)

    def test_an_explicit_path_overrides_the_default_order_file(self):
        lines = list(reversed(_lines(DEFAULT_PATH)))
        self._picks_for(lines)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "custom-order.txt"
            path.write_text("\n".join(lines) + "\n")
            with redirect_stdout(StringIO()):
                call_command(
                    "draft_generate_order",
                    YEAR,
                    SEASON,
                    DRAFT_TYPE,
                    str(path),
                )
        self._assert_round_one(lines)
