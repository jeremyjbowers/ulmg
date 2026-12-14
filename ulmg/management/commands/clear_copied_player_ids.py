# ABOUTME: Clears FanGraphs and MLBAM ids that were copied onto a different player.
# ABOUTME: One player keeps each shared id. The other rows stay, without the copied stats.
import datetime
import json
from pathlib import Path

from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import Q

from ulmg import models, utils


# Season lines live_update and the projection load write from a FanGraphs id.
COPIED_CLASSIFICATIONS = {
    "1-mlb",
    "2-milb",
    "3-npb",
    "4-kbo",
    "5-college",
    "7-steamer",
    "8-oopsy",
}
ID_KEYS = {
    "playerid",
    "playerids",
    "minormasterid",
    "upid",
    "xmlbamid",
    "mlbamid",
    "oplayerid",
}
# FanGraphs "Age" is the player's age on June 30 of that season.
FG_AGE_MONTH_DAY = (6, 30)
BIO_PATH = Path("data/rosters/mlb_bio_preserve/mlb_player_bios.jsonl")


def _normalized(value):
    return utils.fangraphs_id(value)


def _owned(player):
    return bool(player.team_id) or bool(player.is_owned)


def _age_on(birthdate, on_date):
    years = on_date.year - birthdate.year
    if (on_date.month, on_date.day) < (birthdate.month, birthdate.day):
        years -= 1
    return years


def _matches_fg_age(birthdate, season, age):
    on_date = datetime.date(int(season), FG_AGE_MONTH_DAY[0], FG_AGE_MONTH_DAY[1])
    return _age_on(birthdate, on_date) == int(age)


def _parse_int(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        if not number.is_integer():
            return None
        return int(number)


def _collect_ids(value, found):
    if isinstance(value, dict):
        for key, item in value.items():
            if str(key).lower() in ID_KEYS:
                normalized = _normalized(item)
                if normalized:
                    found.add(normalized)
            else:
                _collect_ids(item, found)
    elif isinstance(value, list):
        for item in value:
            _collect_ids(item, found)


def _blob_ids(blob):
    found = set()
    _collect_ids(blob, found)
    return found


def _row_ids(row):
    found = set()
    for blob in (row.hit_stats, row.pitch_stats, row.fielding_stats, row.split_stats):
        found |= _blob_ids(blob)
    return found


def _same_stat_line(row, other):
    if row.season != other.season or row.classification != other.classification:
        return False
    if bool(row.is_career) != bool(other.is_career):
        return False
    if not row.hit_stats and not row.pitch_stats:
        return False
    return row.hit_stats == other.hit_stats and row.pitch_stats == other.pitch_stats


def _copied_line(row, shared_ids, keeper_rows):
    """A season line written from the shared id, including every copied 1-mlb line."""
    if row.classification == models.PlayerStatSeason.ULMG:
        return False
    ids = _row_ids(row)
    if ids & shared_ids:
        return row.classification in COPIED_CLASSIFICATIONS
    if row.classification == "1-mlb":
        # A 1-mlb line that names some other id belongs to that other id.
        return not ids
    if row.classification not in COPIED_CLASSIFICATIONS:
        return False
    return any(_same_stat_line(row, other) for other in keeper_rows)


def _url_has_playerid(url, fg_id):
    if not url or not fg_id:
        return False
    token = f"playerid={fg_id}"
    start = 0
    while True:
        at = url.find(token, start)
        if at < 0:
            return False
        after = url[at + len(token):]
        if after == "" or not after[0].isdigit():
            return True
        start = at + len(token)


def _load_bio_dates():
    """MLBAM id to birthdate, when a local bio dump is already on disk."""
    dates = {}
    if not BIO_PATH.is_file():
        return dates
    try:
        lines = BIO_PATH.read_text().splitlines()
    except OSError:
        return dates
    for line in lines:
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(row, dict):
            continue
        mlbam_id = _normalized(row.get("mlbam_id"))
        birth = str(row.get("birth_date") or "")[:10]
        if not mlbam_id or len(birth) < 10:
            continue
        try:
            dates[mlbam_id] = datetime.date.fromisoformat(birth)
        except ValueError:
            continue
    return dates


def _duplicate_groups(players):
    by_fg = {}
    by_mlbam = {}
    for player in players:
        fg_id = _normalized(player.fg_id)
        mlbam_id = _normalized(player.mlbam_id)
        if fg_id:
            by_fg.setdefault(fg_id, []).append(player)
        if mlbam_id:
            by_mlbam.setdefault(mlbam_id, []).append(player)

    parent = {}

    def find(pk):
        parent.setdefault(pk, pk)
        while parent[pk] != pk:
            parent[pk] = parent[parent[pk]]
            pk = parent[pk]
        return pk

    def union(left, right):
        left_root = find(left)
        right_root = find(right)
        if left_root != right_root:
            parent[right_root] = left_root

    for group in list(by_fg.values()) + list(by_mlbam.values()):
        if len(group) < 2:
            continue
        head = group[0].pk
        for other in group[1:]:
            union(head, other.pk)

    components = {}
    for player in players:
        if player.pk not in parent:
            continue
        components.setdefault(find(player.pk), []).append(player)
    return [group for group in components.values() if len(group) > 1]


def _shared_ids(group):
    fg_counts = {}
    mlbam_counts = {}
    for player in group:
        fg_id = _normalized(player.fg_id)
        mlbam_id = _normalized(player.mlbam_id)
        if fg_id:
            fg_counts[fg_id] = fg_counts.get(fg_id, 0) + 1
        if mlbam_id:
            mlbam_counts[mlbam_id] = mlbam_counts.get(mlbam_id, 0) + 1
    shared_fg = {fg_id for fg_id, count in fg_counts.items() if count > 1}
    shared_mlbam = {mlbam_id for mlbam_id, count in mlbam_counts.items() if count > 1}
    return shared_fg, shared_mlbam


def _oldest(players):
    dated = [player for player in players if player.birthdate]
    pool = dated or list(players)
    return min(pool, key=lambda player: (player.birthdate or datetime.date.max, player.pk))


def _source_keeper(group, shared_fg, shared_mlbam, lines_by_player, bio_dates):
    """The player whose birthdate is the one the shared id was published with."""
    votes = []
    for mlbam_id in shared_mlbam:
        birthdate = bio_dates.get(mlbam_id)
        if not birthdate:
            continue
        matches = [player for player in group if player.birthdate == birthdate]
        if len(matches) > 1:
            return None
        if len(matches) == 1:
            votes.append(matches[0].pk)

    shared_ids = shared_fg | shared_mlbam
    age_ids = set()
    ambiguous = False
    for player in group:
        for row in lines_by_player.get(player.pk, []):
            for blob in (row.hit_stats, row.pitch_stats):
                if not isinstance(blob, dict):
                    continue
                identifies = bool(_blob_ids(blob) & shared_ids) or row.classification == "1-mlb"
                if not identifies:
                    continue
                age = _parse_int(blob.get("age"))
                if age is None:
                    age = _parse_int(blob.get("Age"))
                season = _parse_int(blob.get("season"))
                if season is None:
                    season = _parse_int(blob.get("Season"))
                if season is None:
                    season = _parse_int(row.season)
                if age is None or season is None:
                    continue
                matches = [
                    candidate
                    for candidate in group
                    if candidate.birthdate and _matches_fg_age(candidate.birthdate, season, age)
                ]
                if len(matches) > 1:
                    ambiguous = True
                elif len(matches) == 1:
                    age_ids.add(matches[0].pk)
    if ambiguous or len(age_ids) > 1:
        return None
    if len(age_ids) == 1:
        votes.append(age_ids.pop())
    if len(set(votes)) != 1:
        return None
    chosen = votes[0]
    return next(player for player in group if player.pk == chosen)


def _choose_keeper(group, shared_fg, shared_mlbam, lines_by_player, bio_dates):
    source = _source_keeper(group, shared_fg, shared_mlbam, lines_by_player, bio_dates)
    if source is not None:
        return source, "birthdate"
    owned = [player for player in group if _owned(player)]
    if len(owned) == 1:
        return owned[0], "owned"
    if len(owned) > 1:
        return _oldest(owned), "owned"
    return _oldest(group), "oldest"


def _sort_key(player):
    return (player.birthdate or datetime.date.max, player.pk)


class Command(BaseCommand):
    help = (
        "Clear a shared FanGraphs id, MLBAM id, MLB org, and the season stat lines "
        "copied from that id. The player row is not deleted. "
        "Optional argument: --dry-run."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Print who would be kept and who would be cleared, and change nothing",
        )

    def handle(self, *args, **options):
        dry_run = options["dry_run"]
        if dry_run:
            self.stdout.write("DRY RUN")

        players = list(
            models.Player.objects.filter(
                (Q(fg_id__isnull=False) & ~Q(fg_id=""))
                | (Q(mlbam_id__isnull=False) & ~Q(mlbam_id=""))
            ).select_related("team")
        )
        groups = _duplicate_groups(players)
        if not groups:
            self.stdout.write("No players share a FanGraphs id or an MLBAM id.")
            return

        group_ids = [player.pk for group in groups for player in group]
        lines_by_player = {}
        for row in models.PlayerStatSeason.objects.filter(player_id__in=group_ids):
            lines_by_player.setdefault(row.player_id, []).append(row)
        bio_dates = _load_bio_dates()

        kept = 0
        cleared = 0
        deleted_lines = 0
        for group in sorted(groups, key=lambda members: (members[0].name or "", min(p.pk for p in members))):
            shared_fg, shared_mlbam = _shared_ids(group)
            shared_ids = shared_fg | shared_mlbam
            keeper, reason = _choose_keeper(
                group, shared_fg, shared_mlbam, lines_by_player, bio_dates
            )
            keeper_rows = lines_by_player.get(keeper.pk, [])
            self.stdout.write(f"KEEP ({reason}) {self._describe(keeper)}")
            kept += 1
            for player in sorted(group, key=_sort_key):
                if player.pk == keeper.pk:
                    continue
                doomed = [
                    row
                    for row in lines_by_player.get(player.pk, [])
                    if _copied_line(row, shared_ids, keeper_rows)
                ]
                self.stdout.write(
                    f"CLEAR {self._describe(player)} stat_lines={len(doomed)}"
                )
                cleared += 1
                deleted_lines += len(doomed)
                if dry_run:
                    continue
                with transaction.atomic():
                    if doomed:
                        models.PlayerStatSeason.objects.filter(
                            pk__in=[row.pk for row in doomed]
                        ).delete()
                    self._clear_ids(player, shared_fg, shared_mlbam)
                    player.save()

        verb = "Would clear" if dry_run else "Cleared"
        self.stdout.write(
            f"{verb} {cleared} player(s). Kept {kept}. Copied stat lines: {deleted_lines}."
        )

    def _describe(self, player):
        born = player.birthdate.isoformat() if player.birthdate else "-"
        team = player.team.abbreviation if player.team_id else "-"
        return (
            f"{player.name} id={player.pk} born {born} level={player.level or '-'} "
            f"fg={player.fg_id or '-'} mlbam={player.mlbam_id or '-'} "
            f"org={player.current_mlb_org or '-'} team={team}"
        )

    def _clear_ids(self, player, shared_fg, shared_mlbam):
        fg_id = _normalized(player.fg_id)
        mlbam_id = _normalized(player.mlbam_id)
        if fg_id in shared_fg:
            player.fg_id = None
            if _url_has_playerid(player.fg_url, fg_id):
                player.fg_url = None
        if mlbam_id in shared_mlbam:
            player.mlbam_id = None
        # Team stays. save() rebuilds current_mlb_org from whatever season lines remain.
