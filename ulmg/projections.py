# ABOUTME: Loads Steamer and OOPSY projection CSVs onto PlayerStatSeason rows.
# ABOUTME: Those rows are not played stats; the classification names the system and the year.
import csv
import re
from pathlib import Path

from ulmg import models, utils


_FILE_NAME = re.compile(r"^(?P<season>\d{4})_(?P<system>steamer|oopsy)_(?P<side>hit|pit)\.csv$")

# Name and id columns match a player. The projected team stays on the stat line.
_SKIP = {"name", "nameascii", "playerid", "mlbamid"}


def _stat_key(key):
    """FanGraphs header to the lowercase key real stat lines already use."""
    for old, new in (("-", "_minus"), ("+", "_plus"), ("%", "_pct"), ("/", "_")):
        key = key.replace(old, new)
    return key.lower()


def _stat_value(value):
    if value is None:
        return None
    text = str(value).strip()
    if text == "":
        return None
    try:
        return float(text)
    except ValueError:
        return text


def _row_stats(row):
    stats = {}
    for key, value in row.items():
        if not key:
            continue
        cooked = _stat_key(key.strip())
        if cooked in _SKIP:
            continue
        stats[cooked] = _stat_value(value)
    return stats


def _projection_files(directory):
    folder = Path(directory)
    # Job arguments are relative to the repository, not the process working directory.
    if not folder.is_absolute():
        folder = Path(__file__).resolve().parents[1] / folder
    if not folder.is_dir():
        raise FileNotFoundError(f"{directory} is not a directory")
    found = []
    for path in sorted(folder.iterdir()):
        match = _FILE_NAME.match(path.name)
        if match:
            found.append((path, match))
    return found


def load_projections(directory, *, dry_run=False):
    """
    Upsert one PlayerStatSeason per player, season, and system.

    A hit file and a pit file for the same system share that row. Players
    the league does not have are counted and skipped.
    """
    files = _projection_files(directory)
    summary = {"files": len(files), "matched": 0, "skipped": 0, "created": 0, "updated": 0}
    for path, match in files:
        season = int(match.group("season"))
        classification = {
            "steamer": models.PlayerStatSeason.STEAMER,
            "oopsy": models.PlayerStatSeason.OOPSY,
        }[match.group("system")]
        side = match.group("side")
        with path.open(newline="") as handle:
            for row in csv.DictReader(handle):
                players = utils.players_for_fangraphs_row(
                    row.get("PlayerId") or row.get("playerid"),
                    row.get("MLBAMID") or row.get("xMLBAMID"),
                    row.get("Name") or row.get("PlayerName"),
                    birthdate=utils.fangraphs_row_birthdate(row),
                    bref_id=utils.fangraphs_row_bref_id(row),
                )
                if not players:
                    summary["skipped"] += 1
                    continue
                stats = _row_stats(row)
                for player in players:
                    summary["matched"] += 1
                    if dry_run:
                        continue
                    utils.remember_fangraphs_ids(
                        player,
                        row.get("PlayerId") or row.get("playerid"),
                        row.get("MLBAMID") or row.get("xMLBAMID"),
                    )
                    obj, created = models.PlayerStatSeason.objects.get_or_create(
                        player=player,
                        season=season,
                        classification=classification,
                        defaults={"is_career": False, "carded": False},
                    )
                    if side == "hit":
                        obj.hit_stats = stats
                    else:
                        obj.pitch_stats = stats
                    obj.is_career = False
                    obj.carded = False
                    obj.save()
                    summary["created" if created else "updated"] += 1
    return summary
