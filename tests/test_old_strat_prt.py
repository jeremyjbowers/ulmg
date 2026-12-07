# ABOUTME: The archived Strat box-score command has to be valid Python.
# ABOUTME: Code scanning skips the file when conflict markers leave it unparseable.

import ast
from pathlib import Path
from unittest import TestCase

ROOT = Path(__file__).resolve().parents[1]
COMMAND = (
    ROOT
    / "ulmg"
    / "management"
    / "commands"
    / "old"
    / "read_strat_prt.py"
)


class OldStratPrtParseTest(TestCase):
    def test_read_strat_prt_parses(self):
        source = COMMAND.read_text()
        self.assertNotIn("<<<<<<<", source)
        self.assertNotIn(">>>>>>>", source)
        ast.parse(source, filename=str(COMMAND))
