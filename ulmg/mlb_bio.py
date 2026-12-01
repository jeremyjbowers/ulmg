# ABOUTME: Resumable MLB bio crawl from the public Stats API.
# ABOUTME: Saves a raw dump and CSV, retries flaky pages, and updates Player rows already on file.
import csv
import datetime
import json
import time
from pathlib import Path

from django.utils import timezone
from django.utils.dateparse import parse_datetime

from ulmg import models, utils
from ulmg.management.commands.archive_mlb_scrape_data import Command as ArchiveScrape
from ulmg.management.commands.load_mlb_rosters import Command as LoadRosters

SPORT_IDS = LoadRosters.SPORT_IDS
ORG_BY_TEAM_ID = LoadRosters.MLB_ORG_LOOKUP
MLB_ROSTER_TYPES = ("40Man", "fullRoster", "active", "nonRosterInvitees")
MINORS_ROSTER_TYPES = ("40Man", "fullRoster")
ATTEMPTS = 4
BACKOFF_SECONDS = 0.5

CSV_FIELDS = [
    "mlbam_id",
    "name",
    "first_name",
    "last_name",
    "team_id",
    "mlb_org",
    "position",
    "mlb_position",
    "roster_status",
    "height",
    "weight",
    "bats",
    "throws",
    "birth_date",
    "birth_city",
    "birth_state_province",
    "birth_country",
    "draft_year",
    "mlb_debut_date",
    "active",
]


class PermanentMiss(Exception):
    """A page that will not succeed on another try, such as a 404."""


class TransientFailure(Exception):
    """A page that failed after retries (timeout, 5xx, or a bad body)."""


class MalformedBio(Exception):
    """One player record that cannot be stored. The rest of the page still counts."""


def sports_url(season):
    return f"https://statsapi.mlb.com/api/v1/sports/1/players?season={season}"


def teams_url():
    return "https://statsapi.mlb.com/api/v1/teams/"


def roster_url(team_id, roster_type, season):
    return (
        f"https://statsapi.mlb.com/api/v1/teams/{team_id}/roster"
        f"?rosterType={roster_type}&season={season}&hydrate=person"
    )


def fetch_json(get, url, sleep=None, attempts=ATTEMPTS, backoff=BACKOFF_SECONDS):
    """GET a JSON page. Retry timeouts, 5xx, 429, and broken bodies. Do not retry 404."""
    if sleep is None:
        sleep = time.sleep
    delay = backoff
    last = "unknown"
    for attempt in range(1, attempts + 1):
        try:
            response = get(url)
        except PermanentMiss:
            raise
        except Exception as exc:
            last = f"{type(exc).__name__}: {exc}"
            status = getattr(exc, "status_code", None)
            if status is not None and _permanent_status(status):
                raise PermanentMiss(f"{url}: HTTP {status}") from exc
            if attempt == attempts:
                raise TransientFailure(f"{url}: {last}") from exc
            sleep(delay)
            delay *= 2
            continue

        status = getattr(response, "status_code", 200)
        if _permanent_status(status):
            raise PermanentMiss(f"{url}: HTTP {status}")
        if status == 429 or status >= 500:
            last = f"HTTP {status}"
            if attempt == attempts:
                raise TransientFailure(f"{url}: {last}")
            sleep(delay)
            delay *= 2
            continue
        try:
            payload = response.json()
        except Exception as exc:
            last = f"parse: {exc}"
            if attempt == attempts:
                raise TransientFailure(f"{url}: {last}") from exc
            sleep(delay)
            delay *= 2
            continue
        return payload
    raise TransientFailure(f"{url}: {last}")


def already_updated(player, started_at, saved_ids, mlbam_id=None):
    """True when this run already stored the id, or the Player row changed after the run started."""
    if mlbam_id is not None and str(mlbam_id) in {str(item) for item in saved_ids}:
        return True
    if player is None or started_at is None or not getattr(player, "last_modified", None):
        return False
    return player.last_modified >= started_at


def preserve_bios(get, output_dir, season=2026, roster_types=None, sleep=None):
    """Crawl MLB bios into output_dir. A second call continues from the checkpoint and jsonl."""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "rosters").mkdir(parents=True, exist_ok=True)
    checkpoint_path = output_dir / "checkpoint.json"
    jsonl_path = output_dir / "mlb_player_bios.jsonl"
    errors_path = output_dir / "errors.jsonl"
    checkpoint = _load_checkpoint(checkpoint_path, jsonl_path)
    if not checkpoint["started_at"]:
        checkpoint["started_at"] = timezone.now().isoformat()
        _write_checkpoint(checkpoint_path, checkpoint)
    started_at = _parse_started(checkpoint["started_at"])
    saved_ids = set(checkpoint["saved_ids"])
    counts = {"saved": 0, "errors": 0, "updated": 0}

    def log_error(key, error):
        with errors_path.open("a") as handle:
            handle.write(json.dumps({"key": key, "error": error}) + "\n")
        counts["errors"] += 1

    def remember(page_key, bucket):
        if page_key not in checkpoint[bucket]:
            checkpoint[bucket].append(page_key)
        _write_checkpoint(checkpoint_path, checkpoint)

    players_by_id = {}
    for player in models.Player.objects.exclude(mlbam_id__isnull=True).exclude(mlbam_id=""):
        players_by_id.setdefault(str(player.mlbam_id), []).append(player)

    stored, order = _load_rows(jsonl_path)
    dirty = {"rows": False}
    # Roster status comes from active and 40-man pages on this run.
    # An organization full roster is not a major-league assignment.
    for row in stored.values():
        if row.get("roster_status"):
            row["roster_status"] = ""
            dirty["rows"] = True

    sports_key = f"sports_1_players_{season}"
    sports_path = output_dir / f"{sports_key}.json"
    payload = _load_page(
        get, sports_url(season), sports_key, sports_path, checkpoint, remember, log_error, sleep,
    )
    abbr_by_id = {}
    if isinstance(payload, dict):
        _consume_people(
            payload.get("people") or [],
            sports_key,
            jsonl_path,
            saved_ids,
            checkpoint,
            checkpoint_path,
            players_by_id,
            started_at,
            abbr_by_id,
            counts,
            log_error,
            fallback_org="",
            roster_status="",
            stored=stored,
            order=order,
            dirty=dirty,
        )

    for extra in sorted(output_dir.glob("sports_1_players_*.json")):
        if extra.name == sports_path.name:
            continue
        extra_key = extra.stem
        extra_payload = _load_page(
            get, None, extra_key, extra, checkpoint, remember, log_error, sleep,
        )
        if isinstance(extra_payload, dict):
            _consume_people(
                extra_payload.get("people") or [],
                extra_key,
                jsonl_path,
                saved_ids,
                checkpoint,
                checkpoint_path,
                players_by_id,
                started_at,
                abbr_by_id,
                counts,
                log_error,
                fallback_org="",
                roster_status="",
                stored=stored,
                order=order,
                dirty=dirty,
            )

    teams_path = output_dir / "teams.json"
    teams_payload = _load_page(
        get, teams_url(), "teams", teams_path, checkpoint, remember, log_error, sleep,
    )
    teams = []
    if isinstance(teams_payload, dict):
        for team in teams_payload.get("teams") or []:
            sport_id = (team.get("sport") or {}).get("id")
            if sport_id not in SPORT_IDS:
                continue
            team_id = team.get("id")
            if team_id is not None:
                abbr_by_id[team_id] = _org_from_team(team)
            teams.append(team)

    roster_cmd = LoadRosters()
    for team in teams:
        sport_id = (team.get("sport") or {}).get("id")
        if roster_types is not None:
            types = roster_types
        elif sport_id == 1:
            types = MLB_ROSTER_TYPES
        else:
            types = MINORS_ROSTER_TYPES
        fallback_org = _org_from_team(team)
        for roster_type in types:
            page_key = f"{team.get('id')}_{roster_type}"
            path = output_dir / "rosters" / f"{page_key}.json"
            url = roster_url(team.get("id"), roster_type, season)
            roster_payload = _load_page(
                get, url, page_key, path, checkpoint, remember, log_error, sleep,
            )
            if not isinstance(roster_payload, dict):
                continue
            people = []
            statuses = []
            for entry in roster_payload.get("roster") or []:
                if not isinstance(entry, dict):
                    log_error(page_key, "malformed roster entry")
                    continue
                person = entry.get("person")
                if not isinstance(person, dict):
                    log_error(page_key, "malformed roster entry")
                    continue
                description = (entry.get("status") or {}).get("description", "")
                people.append(person)
                # fullRoster on an MLB club is the whole organization. Do not
                # call those players MLB; active and 40-man pages still do.
                if roster_type in ("fullRoster", "nonRosterInvitees") and sport_id == 1:
                    statuses.append("")
                else:
                    statuses.append(roster_cmd._roster_status(team, description))
            _consume_people(
                people,
                page_key,
                jsonl_path,
                saved_ids,
                checkpoint,
                checkpoint_path,
                players_by_id,
                started_at,
                abbr_by_id,
                counts,
                log_error,
                fallback_org=fallback_org,
                roster_status=statuses,
                stored=stored,
                order=order,
                dirty=dirty,
            )

    if dirty["rows"]:
        _rewrite_jsonl(jsonl_path, order, stored)
    _write_csvs(output_dir, jsonl_path, players_by_id)
    checkpoint["saved_ids"] = sorted(saved_ids)
    _write_checkpoint(checkpoint_path, checkpoint)
    counts["total"] = len(saved_ids)
    counts["missing"] = _missing_count(jsonl_path, players_by_id)
    return counts


def _permanent_status(status):
    return status is not None and 400 <= status < 500 and status != 429


def _parse_started(value):
    parsed = parse_datetime(value)
    if parsed is None:
        parsed = datetime.datetime.fromisoformat(value)
    if timezone.is_naive(parsed):
        parsed = timezone.make_aware(parsed, datetime.timezone.utc)
    return parsed


def _load_checkpoint(path, jsonl_path):
    checkpoint = {
        "started_at": None,
        "saved_ids": [],
        "permanent_misses": [],
        "completed_pages": [],
    }
    if path.exists():
        try:
            loaded = json.loads(path.read_text())
        except (OSError, json.JSONDecodeError):
            loaded = {}
        if isinstance(loaded, dict):
            checkpoint["started_at"] = loaded.get("started_at") or None
            checkpoint["saved_ids"] = [str(item) for item in loaded.get("saved_ids") or []]
            checkpoint["permanent_misses"] = list(loaded.get("permanent_misses") or [])
            checkpoint["completed_pages"] = list(loaded.get("completed_pages") or [])
    if jsonl_path.exists():
        known = set(checkpoint["saved_ids"])
        for row in _read_jsonl(jsonl_path):
            mlbam_id = str(row.get("mlbam_id") or "")
            if mlbam_id and mlbam_id not in known:
                checkpoint["saved_ids"].append(mlbam_id)
                known.add(mlbam_id)
    return checkpoint


def _write_checkpoint(path, checkpoint):
    path.write_text(json.dumps({
        "started_at": checkpoint["started_at"],
        "saved_ids": sorted(set(checkpoint["saved_ids"])),
        "permanent_misses": list(checkpoint["permanent_misses"]),
        "completed_pages": list(checkpoint["completed_pages"]),
    }))


def _load_page(get, url, page_key, path, checkpoint, remember, log_error, sleep):
    if page_key in checkpoint["permanent_misses"]:
        return None
    if path.exists():
        try:
            return json.loads(path.read_text())
        except (OSError, json.JSONDecodeError) as exc:
            log_error(page_key, f"unreadable raw file: {exc}")
    if url is None or get is None:
        return None
    try:
        payload = fetch_json(get, url, sleep=sleep)
    except PermanentMiss as exc:
        remember(page_key, "permanent_misses")
        log_error(page_key, str(exc))
        return None
    except TransientFailure as exc:
        log_error(page_key, str(exc))
        return None
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload))
    remember(page_key, "completed_pages")
    return payload


def _load_rows(jsonl_path):
    stored = {}
    order = []
    if not jsonl_path.exists():
        return stored, order
    for row in _read_jsonl(jsonl_path):
        mlbam_id = str(row.get("mlbam_id") or "")
        if not mlbam_id or mlbam_id in stored:
            continue
        stored[mlbam_id] = row
        order.append(mlbam_id)
    return stored, order


def _rewrite_jsonl(path, order, stored):
    with path.open("w") as handle:
        for mlbam_id in order:
            # codeql[py/clear-text-storage-of-sensitive-data]: public MLB birth date, already stored on Player.birthdate
            handle.write(json.dumps(stored[mlbam_id]) + "\n")


_STATUS_RANK = {"": 0, "MINORS": 1, "IL-7": 2, "IL-10": 3, "IL-15": 4, "IL-60": 5, "MLB": 6}


def _fill_blanks(old, new):
    """Keep the first real value. A later roster page can still raise roster status."""
    merged = dict(old)
    changed = False
    for key, value in new.items():
        if key == "roster_status":
            if _STATUS_RANK.get(value or "", 0) > _STATUS_RANK.get(merged.get("roster_status") or "", 0):
                merged["roster_status"] = value
                changed = True
            continue
        if value in (None, ""):
            continue
        if merged.get(key) in (None, ""):
            merged[key] = value
            changed = True
    return merged, changed


def _consume_people(
    people, page_key, jsonl_path, saved_ids, checkpoint, checkpoint_path,
    players_by_id, started_at, abbr_by_id, counts, log_error, fallback_org, roster_status,
    stored, order, dirty,
):
    statuses = roster_status if isinstance(roster_status, list) else None
    for index, person in enumerate(people):
        status = statuses[index] if statuses and index < len(statuses) else (roster_status or "")
        if not isinstance(person, dict):
            log_error(page_key, "malformed bio")
            continue
        try:
            row = _row_from_person(person, abbr_by_id, fallback_org=fallback_org, roster_status=status)
        except MalformedBio as exc:
            log_error(page_key, str(exc))
            continue
        mlbam_id = row["mlbam_id"]
        if mlbam_id not in saved_ids:
            with jsonl_path.open("a") as handle:
                # codeql[py/clear-text-storage-of-sensitive-data]: public MLB birth date, already stored on Player.birthdate
                handle.write(json.dumps(row) + "\n")
                handle.flush()
            saved_ids.add(mlbam_id)
            stored[mlbam_id] = row
            order.append(mlbam_id)
            counts["saved"] += 1
            # The jsonl line is the durable id checkpoint. Rewrite the summary
            # every 50 new rows so a crash still resumes, without rewriting it
            # once per player.
            if counts["saved"] % 50 == 0:
                checkpoint["saved_ids"] = sorted(saved_ids)
                _write_checkpoint(checkpoint_path, checkpoint)
        else:
            merged, changed = _fill_blanks(stored.get(mlbam_id) or {}, row)
            if changed:
                stored[mlbam_id] = merged
                if mlbam_id not in order:
                    order.append(mlbam_id)
                dirty["rows"] = True
        for player in players_by_id.get(mlbam_id, []):
            if player.last_modified and started_at and player.last_modified >= started_at:
                continue
            if _apply_bio(player, row):
                counts["updated"] += 1


def _row_from_person(person, abbr_by_id, fallback_org="", roster_status=""):
    mlbam_id = person.get("id")
    if mlbam_id in (None, ""):
        raise MalformedBio("missing mlbam id")
    try:
        position_abbr = ((person.get("primaryPosition") or {}).get("abbreviation")) or ""
        team_id = (person.get("currentTeam") or {}).get("id")
        org = ""
        if team_id is not None:
            org = abbr_by_id.get(team_id) or ORG_BY_TEAM_ID.get(team_id) or ""
        if not org:
            org = fallback_org or ""
        return {
            "mlbam_id": str(mlbam_id),
            "name": person.get("fullName") or "",
            "first_name": person.get("firstName") or "",
            "last_name": person.get("lastName") or "",
            "team_id": team_id if team_id is not None else "",
            "mlb_org": org,
            "position": utils.normalize_pos(position_abbr) if position_abbr else "",
            "mlb_position": position_abbr,
            "roster_status": roster_status or "",
            "height": person.get("height") or "",
            "weight": person.get("weight") if person.get("weight") is not None else "",
            "bats": _hand(person.get("batSide")),
            "throws": _hand(person.get("pitchHand")),
            "birth_date": person.get("birthDate") or "",
            "birth_city": person.get("birthCity") or "",
            "birth_state_province": person.get("birthStateProvince") or "",
            "birth_country": person.get("birthCountry") or "",
            "draft_year": person.get("draftYear") if person.get("draftYear") is not None else "",
            "mlb_debut_date": person.get("mlbDebutDate") or "",
            "active": person.get("active"),
        }
    except MalformedBio:
        raise
    except Exception as exc:
        raise MalformedBio(f"{mlbam_id}: {exc}") from exc


def _hand(side):
    code = ((side or {}).get("code") or "").strip().upper()
    if code in ("L", "R", "S"):
        return code
    return ""


def _org_from_team(team):
    sport_id = (team.get("sport") or {}).get("id")
    if sport_id == 1:
        return team.get("abbreviation") or ORG_BY_TEAM_ID.get(team.get("id")) or ""
    parent = team.get("parentOrgId")
    if parent:
        return ORG_BY_TEAM_ID.get(parent) or ""
    return ORG_BY_TEAM_ID.get(team.get("id")) or ""


def _apply_bio(player, row):
    changed = False
    bats = row.get("bats") or ""
    if bats and player.bats != bats:
        player.bats = bats
        changed = True
    throws = row.get("throws") or ""
    if throws and player.throws != throws:
        player.throws = throws
        changed = True
    position = row.get("position") or ""
    if position and player.position != position:
        player.position = position
        changed = True
    birth = row.get("birth_date") or ""
    if birth and not player.birthdate:
        try:
            player.birthdate = datetime.date.fromisoformat(str(birth)[:10])
            changed = True
        except ValueError:
            pass
    org = row.get("mlb_org") or ""
    if org and player.current_mlb_org != org:
        ArchiveScrape()._set_player_mlb_org(player, org)
        changed = True
    if not changed:
        return False
    player.save()
    return True


def _write_csvs(output_dir, jsonl_path, players_by_id):
    rows = _read_jsonl(jsonl_path) if jsonl_path.exists() else []
    _write_csv(output_dir / "mlb_player_bios.csv", rows)
    known = set(players_by_id)
    missing = [row for row in rows if str(row.get("mlbam_id") or "") not in known]
    _write_csv(output_dir / "mlb_player_bios_missing.csv", missing)


def _missing_count(jsonl_path, players_by_id):
    known = set(players_by_id)
    return sum(
        1 for row in _read_jsonl(jsonl_path)
        if str(row.get("mlbam_id") or "") not in known
    ) if jsonl_path.exists() else 0


def _write_csv(path, rows):
    with path.open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_FIELDS, extrasaction="ignore", lineterminator="\n")
        writer.writeheader()
        for row in rows:
            # codeql[py/clear-text-storage-of-sensitive-data]: public MLB birth date, already stored on Player.birthdate
            writer.writerow({field: row.get(field, "") for field in CSV_FIELDS})


def _read_jsonl(path):
    rows = []
    for line in path.read_text().splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows
