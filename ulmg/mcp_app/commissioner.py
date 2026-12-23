# ABOUTME: Commissioner writes for the ULMG staff MCP server: file a trade, edit player and team records,
# ABOUTME: and merge duplicate players. Staff only. Trades and merges preview unless dry_run is false.
import datetime

from django.db import transaction
from django.db.models import CASCADE, Case, IntegerField, When
from django.utils.dateparse import parse_date

from ulmg import duplicate_merge, models
from ulmg.mcp_app.staff import StaffError, require_staff


class CommissionerError(Exception):
    """A commissioner call that should be fixed and retried."""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.message = message
        self.status = status


def _require_staff(owner):
    try:
        require_staff(owner)
    except StaffError as exc:
        raise CommissionerError(exc.message, status=exc.status) from exc


# Player fields a commissioner may set, by kind. Ownership follows team, and
# protection flags follow the roster flags, the way Player.save sets them.
_PLAYER_TEXT = (
    "name", "first_name", "last_name", "strat_name", "position", "school",
    "draft_year", "notes", "fg_id", "mlbam_id", "bref_id", "ba_id", "bp_id",
    "fantrax_id", "baseballcube_id", "perfectgame_id", "mlb_dotcom",
    "fg_url", "ba_url", "bref_url", "mlb_dotcom_url",
)
_PLAYER_BOOL = (
    "birthdate_qa", "is_prospect", "is_ulmg_trade_block", "is_ulmg_reserve",
    "is_ulmg_35man_roster", "is_ulmg_mlb_roster", "is_ulmg_aaa_roster",
    "is_ulmg_protected", "cannot_be_protected",
)
_PLAYER_INT = ("raw_age", "class_year")
_LEVELS = ("V", "A", "B")
_HANDS = {"bats": ("L", "R", "S", "B"), "throws": ("L", "R", "S")}

_TEAM_TEXT = ("city", "nickname", "division", "owner", "owner_email")

# Roster fields a merge carries from an owned stub to an unowned keeper.
_ROSTER_FIELDS = (
    "team", "is_owned", "is_ulmg_reserve", "is_ulmg_1h_p", "is_ulmg_1h_c",
    "is_ulmg_1h_pos", "is_ulmg_2h_p", "is_ulmg_2h_c", "is_ulmg_2h_pos",
    "is_ulmg_2h_draft", "is_ulmg_protected", "is_ulmg_35man_roster",
    "is_ulmg_mlb_roster", "is_ulmg_aaa_roster", "is_ulmg_trade_block",
    "is_ulmg_midseason_unprotected",
)
# Record fields a merge copies to the keeper only where the keeper's is blank.
_FILL_FIELDS = (
    "birthdate", "fg_id", "mlbam_id", "bref_id", "ba_id", "bp_id",
    "fantrax_id", "baseballcube_id", "perfectgame_id", "bats", "throws",
    "school", "draft_year",
)
# What duplicate_merge.merge_delete_stub moves, by model name.
_MERGE_MOVES = (
    "PlayerStatSeason", "DraftPick", "ProspectRating", "Transaction",
    "WishlistPlayer", "TradeReceipt",
)


def _flag(value, default, label="dry_run"):
    if value is None:
        return default
    if not isinstance(value, bool):
        raise CommissionerError(f"{label}: Choose true or false.")
    return value


def _team(abbreviation, label="team"):
    text = (abbreviation or "").strip()
    if not text:
        raise CommissionerError(f"{label}: Name a club by its abbreviation.")
    team = models.Team.objects.filter(abbreviation__iexact=text).first()
    if team is None:
        raise CommissionerError(f"No club with abbreviation {text.upper()}.", status=404)
    return team


def _player(player_id, label="player_id"):
    try:
        pk = int(player_id)
    except (TypeError, ValueError):
        raise CommissionerError(f"{label}: A player id is a number.")
    player = models.Player.objects.filter(pk=pk).first()
    if player is None:
        raise CommissionerError(f"No player with id {pk}.", status=404)
    return player


def _abbr(team):
    return team.abbreviation if team is not None else None


def _player_brief(player):
    return {
        "id": player.id,
        "name": player.name,
        "position": player.position,
        "level": player.level,
        "team": _abbr(player.team),
        "birthdate": player.birthdate.isoformat() if player.birthdate else None,
    }


def _pick_brief(pick):
    return {
        "id": pick.id,
        "year": pick.year,
        "season": pick.season,
        "draft_type": pick.draft_type,
        "round": pick.draft_round,
        "slug": pick.slug,
        "team": _abbr(pick.team),
        "original_team": _abbr(pick.original_team),
    }


def _ids(values, label):
    if values in (None, ""):
        return []
    if not isinstance(values, (list, tuple)):
        values = [values]
    ids = []
    for value in values:
        try:
            ids.append(int(value))
        except (TypeError, ValueError):
            raise CommissionerError(f"{label}: Ids are numbers.")
    if len(set(ids)) != len(ids):
        raise CommissionerError(f"{label}: An id is listed twice.")
    return ids


def _sending_players(team, ids, label):
    found = {p.pk: p for p in models.Player.objects.filter(pk__in=ids).select_related("team")}
    players = []
    for pk in ids:
        player = found.get(pk)
        if player is None:
            raise CommissionerError(f"{label}: No player with id {pk}.", status=404)
        if player.team_id != team.pk:
            raise CommissionerError(
                f"{label}: {player.name} (id {pk}) belongs to {_abbr(player.team) or 'no club'}, "
                f"not {team.abbreviation}."
            )
        players.append(player)
    return players


def _sending_picks(team, ids, label):
    found = {
        p.pk: p
        for p in models.DraftPick.objects.filter(pk__in=ids).select_related("team", "original_team")
    }
    picks = []
    for pk in ids:
        pick = found.get(pk)
        if pick is None:
            raise CommissionerError(f"{label}: No draft pick with id {pk}.", status=404)
        if pick.team_id != team.pk:
            raise CommissionerError(
                f"{label}: Pick {pick.slug or pk} belongs to {_abbr(pick.team) or 'no club'}, "
                f"not {team.abbreviation}."
            )
        if pick.player_id is not None:
            raise CommissionerError(f"{label}: Pick {pick.slug or pk} is already used.")
        picks.append(pick)
    return picks


def submit_trade(
    owner,
    *,
    team_a=None,
    team_b=None,
    team_a_players=None,
    team_a_picks=None,
    team_b_players=None,
    team_b_picks=None,
    date=None,
    dry_run=True,
):
    """File a two-club trade the way the site's trade form does. Each side lists what it sends."""
    _require_staff(owner)
    dry_run = _flag(dry_run, True)
    a = _team(team_a, "team_a")
    b = _team(team_b, "team_b")
    if a.pk == b.pk:
        raise CommissionerError("A trade needs two different clubs.")

    a_players = _sending_players(a, _ids(team_a_players, "team_a_players"), "team_a_players")
    a_picks = _sending_picks(a, _ids(team_a_picks, "team_a_picks"), "team_a_picks")
    b_players = _sending_players(b, _ids(team_b_players, "team_b_players"), "team_b_players")
    b_picks = _sending_picks(b, _ids(team_b_picks, "team_b_picks"), "team_b_picks")
    if not (a_players or a_picks or b_players or b_picks):
        raise CommissionerError("This trade sends nothing. List players or picks for a side.")

    trade_date = _trade_date(date)
    payload = {
        "dry_run": bool(dry_run),
        "trade_id": None,
        "date": trade_date.isoformat(),
        "team_a": {
            "abbreviation": a.abbreviation,
            "sends": {
                "players": [_player_brief(p) for p in a_players],
                "picks": [_pick_brief(p) for p in a_picks],
            },
        },
        "team_b": {
            "abbreviation": b.abbreviation,
            "sends": {
                "players": [_player_brief(p) for p in b_players],
                "picks": [_pick_brief(p) for p in b_picks],
            },
        },
        "note": "Traded players come off their old club's roster and protection lists, as on the site.",
    }
    if dry_run:
        return payload

    with transaction.atomic():
        trade = models.Trade.objects.create(date=trade_date)
        # A receipt holds what its club receives.
        receipt_a = models.TradeReceipt.objects.create(trade=trade, team=a)
        receipt_a.players.add(*b_players)
        receipt_a.picks.add(*b_picks)
        receipt_b = models.TradeReceipt.objects.create(trade=trade, team=b)
        receipt_b.players.add(*a_players)
        receipt_b.picks.add(*a_picks)
        trade.set_trade_summary()
        trade.set_teams()
        trade.save()
    payload["trade_id"] = trade.pk
    payload["summary"] = trade.summary()
    return payload


def _trade_date(value):
    if value in (None, ""):
        return datetime.date.today()
    if isinstance(value, datetime.date):
        return value
    parsed = parse_date(str(value).strip()) if isinstance(value, str) else None
    if parsed is None:
        raise CommissionerError("date: Use YYYY-MM-DD.")
    return parsed


def _clean_player_value(field, value):
    if field == "birthdate":
        if value in (None, ""):
            return None
        try:
            parsed = parse_date(str(value).strip())
        except ValueError:
            parsed = None
        if parsed is None:
            raise CommissionerError("birthdate: Use YYYY-MM-DD, or null to clear it.")
        return parsed
    if field == "level":
        text = str(value or "").strip().upper()
        if text not in _LEVELS:
            raise CommissionerError("level: Choose V, A, or B.")
        return text
    if field in _HANDS:
        if value in (None, ""):
            return None
        text = str(value).strip().upper()
        if text not in _HANDS[field]:
            raise CommissionerError(f"{field}: Choose one of {', '.join(_HANDS[field])}.")
        return text
    if field == "team":
        if value in (None, ""):
            return None
        return _team(value, "team")
    if field in _PLAYER_BOOL:
        if not isinstance(value, bool):
            raise CommissionerError(f"{field}: Choose true or false.")
        return value
    if field in _PLAYER_INT:
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int):
            raise CommissionerError(f"{field}: Enter a whole number.")
        return value
    if field in _PLAYER_TEXT:
        if value is None:
            return None
        text = str(value).strip()
        if field == "name" and not text:
            raise CommissionerError("name: A player needs a name.")
        return text or None
    raise CommissionerError(f"{field}: This field cannot be changed here.")


def _shown(field, value):
    if field == "team":
        return _abbr(value)
    if isinstance(value, datetime.date):
        return value.isoformat()
    return value


def _changes_dict(changes):
    if not isinstance(changes, dict) or not changes:
        raise CommissionerError("Nothing to change. Pass changes as an object of field: value.")
    return changes


def update_player(owner, *, player_id=None, changes=None, dry_run=False):
    """Set fields on one player record and report each field's before and after."""
    _require_staff(owner)
    dry_run = _flag(dry_run, False)
    player = _player(player_id)
    changes = _changes_dict(changes)
    cleaned = {field: _clean_player_value(field, value) for field, value in changes.items()}

    before = {field: _shown(field, getattr(player, field)) for field in cleaned}
    for field, value in cleaned.items():
        setattr(player, field, value)
    if "name" in cleaned and not ({"first_name", "last_name"} & set(cleaned)):
        # Player.save builds name from first and last when both are set, so a
        # new full name clears them and save splits the new name again.
        player.first_name = None
        player.last_name = None

    with transaction.atomic():
        player.save()
        player.refresh_from_db()
        changed = {}
        for field in cleaned:
            after = _shown(field, getattr(player, field))
            if after != before[field]:
                changed[field] = {"before": before[field], "after": after}
        if dry_run:
            transaction.set_rollback(True)
    return {"dry_run": bool(dry_run), "player": _player_brief(player), "changed": changed}


def update_team(owner, *, abbreviation=None, changes=None, dry_run=False):
    """Set fields on one club record and report each field's before and after."""
    _require_staff(owner)
    dry_run = _flag(dry_run, False)
    team = _team(abbreviation, "abbreviation")
    changes = _changes_dict(changes)
    cleaned = {}
    for field, value in changes.items():
        if field == "abbreviation":
            text = str(value or "").strip().upper()
            if len(text) != 3:
                raise CommissionerError("abbreviation: Use three letters.")
            taken = models.Team.objects.filter(abbreviation__iexact=text).exclude(pk=team.pk).first()
            if taken is not None:
                raise CommissionerError(f"abbreviation: {taken.abbreviation} is already a club.")
            cleaned[field] = text
        elif field == "championships":
            if value is None:
                cleaned[field] = None
                continue
            if not isinstance(value, (list, tuple)) or not all(
                str(year).strip().isdigit() and len(str(year).strip()) == 4 for year in value
            ):
                raise CommissionerError("championships: List four-digit years.")
            cleaned[field] = [str(year).strip() for year in value]
        elif field in _TEAM_TEXT:
            text = "" if value is None else str(value).strip()
            if field in ("city", "nickname") and not text:
                raise CommissionerError(f"{field}: A club needs a {field}.")
            cleaned[field] = text or None
        else:
            raise CommissionerError(f"{field}: This field cannot be changed here.")

    changed = {}
    for field, value in cleaned.items():
        old = getattr(team, field)
        if old != value:
            changed[field] = {"before": old, "after": value}
        setattr(team, field, value)
    if not dry_run:
        team.save()
    else:
        team.refresh_from_db()
    return {
        "dry_run": bool(dry_run),
        "team": {
            "abbreviation": cleaned.get("abbreviation", team.abbreviation),
            "city": cleaned.get("city", team.city),
            "nickname": cleaned.get("nickname", team.nickname),
        },
        "changed": changed,
    }


def players_missing_birthdate(owner, *, owned_only=True, limit=200):
    """Players with no birthdate, owned players first, newest records first."""
    _require_staff(owner)
    owned_only = _flag(owned_only, True, "owned_only")
    if limit is None:
        limit = 200
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise CommissionerError("limit: Enter a positive number.")
    queryset = models.Player.objects.filter(birthdate__isnull=True).select_related("team")
    if owned_only:
        queryset = queryset.filter(team__isnull=False)
    queryset = queryset.annotate(
        team_order=Case(When(team__isnull=True, then=1), default=0, output_field=IntegerField())
    ).order_by("team_order", "team__abbreviation", "-created", "id")
    total = queryset.count()
    rows = []
    for player in queryset[:limit]:
        row = _player_brief(player)
        row.update(
            {
                "raw_age": player.raw_age,
                "fg_id": player.fg_id,
                "mlbam_id": player.mlbam_id,
                "school": player.school,
            }
        )
        rows.append(row)
    return {"total": total, "players": rows}


def list_duplicates(owner):
    """Duplicate-player pairs waiting for review, as on the site's duplicates page."""
    _require_staff(owner)
    pending = models.DuplicatePlayerCandidate.objects.filter(
        status=models.DuplicatePlayerCandidate.PENDING
    ).select_related("player1", "player2", "player1__team", "player2__team").order_by("-created")
    return {
        "candidates": [
            {
                "id": candidate.id,
                "match_reason": candidate.match_reason,
                "player1": duplicate_merge.player_info_dict(candidate.player1),
                "player2": duplicate_merge.player_info_dict(candidate.player2),
            }
            for candidate in pending
        ]
    }


def mark_not_duplicate(owner, *, candidate_id=None):
    """Close a pending pair as two different players."""
    _require_staff(owner)
    candidate = _pending_candidate(candidate_id)
    duplicate_merge.mark_not_duplicate(candidate, user=owner.user)
    return {"id": candidate.id, "status": candidate.status}


def _pending_candidate(candidate_id):
    try:
        pk = int(candidate_id)
    except (TypeError, ValueError):
        raise CommissionerError("candidate_id: A candidate id is a number.")
    candidate = models.DuplicatePlayerCandidate.objects.filter(
        pk=pk, status=models.DuplicatePlayerCandidate.PENDING
    ).first()
    if candidate is None:
        raise CommissionerError(f"No pending duplicate pair with id {pk}.", status=404)
    return candidate


def _references(player):
    """Rows pointing at a player, split into what the merge moves and what it leaves."""
    moves, left = {}, {}
    for relation in player._meta.related_objects:
        model = relation.related_model
        name = model.__name__
        if relation.many_to_many:
            count = model.objects.filter(**{relation.field.name: player}).count()
        elif relation.one_to_many or relation.one_to_one:
            count = model.objects.filter(**{relation.field.name: player}).count()
        else:
            continue
        if not count:
            continue
        if name in _MERGE_MOVES:
            moves[name] = moves.get(name, 0) + count
        else:
            effect = "deleted" if relation.on_delete is CASCADE else "unlinked"
            key = f"{name}.{relation.field.name}"
            left[key] = {"rows": count, "on_delete": effect}
    return moves, left


def merge_players(owner, *, keep_id=None, delete_id=None, dry_run=True):
    """Fold a duplicate player into the one to keep, then delete the duplicate.

    The merge on the site's duplicates page moves stat lines, draft picks,
    prospect ratings, transactions, wishlist rows, and trade receipts. Here the
    keeper also takes the duplicate's club and roster flags when only the
    duplicate is owned, and any birthdate or id the keeper is missing.
    """
    _require_staff(owner)
    dry_run = _flag(dry_run, True)
    keep = _player(keep_id, "keep_id")
    stub = _player(delete_id, "delete_id")
    if keep.pk == stub.pk:
        raise CommissionerError("keep_id and delete_id are the same player.")
    if keep.team_id and stub.team_id and keep.team_id != stub.team_id:
        raise CommissionerError(
            f"{keep.name} (id {keep.pk}) belongs to {_abbr(keep.team)} and "
            f"{stub.name} (id {stub.pk}) to {_abbr(stub.team)}. Move one of them first."
        )

    carry_roster = stub.team_id is not None and keep.team_id is None
    fills = {
        field: _shown(field, getattr(stub, field))
        for field in _FILL_FIELDS
        if getattr(keep, field) in (None, "") and getattr(stub, field) not in (None, "")
    }
    moves, left = _references(stub)
    candidate = (
        models.DuplicatePlayerCandidate.objects.filter(
            status=models.DuplicatePlayerCandidate.PENDING,
            player1__in=[keep, stub],
            player2__in=[keep, stub],
        ).first()
    )
    payload = {
        "dry_run": bool(dry_run),
        "keep": _player_brief(keep),
        "delete": _player_brief(stub),
        "moves": moves,
        "left_behind": left,
        "ownership": {"team": _abbr(stub.team)} if carry_roster else None,
        "fills": fills,
        "candidate_id": candidate.pk if candidate else None,
    }
    if dry_run:
        return payload

    with transaction.atomic():
        if carry_roster:
            for field in _ROSTER_FIELDS:
                setattr(keep, field, getattr(stub, field))
        for field in _FILL_FIELDS:
            if field in fills:
                setattr(keep, field, getattr(stub, field))
        keep.save()
        ok, message = duplicate_merge.merge_delete_stub(
            keep, stub, user=owner.user, candidate=candidate
        )
        if not ok:
            raise CommissionerError(message)
        keep.refresh_from_db()
    payload["keep"] = _player_brief(keep)
    payload["message"] = message
    return payload
