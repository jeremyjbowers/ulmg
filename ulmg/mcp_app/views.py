# ABOUTME: Django JSON views for the MCP API.
# ABOUTME: Reads take any OwnerAPIToken. Wishlist writes require a read-write key.
import json
import logging
import re

from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from ulmg.mcp_app.auth import require_owner_api_token
from ulmg.mcp_app import commissioner as commissioner_ops
from ulmg.mcp_app import games as game_reads
from ulmg.mcp_app import jobs as job_ops
from ulmg.mcp_app import manager as manager_ops
from ulmg.mcp_app import services
from ulmg.mcp_app import staff as staff_ops
from ulmg.mcp_app.wishlist import WishlistError
from ulmg.mcp_app import wishlist as wishlist_ops


logger = logging.getLogger(__name__)


def _unexpected_error():
    """Log the failure. The client gets a generic status, not the exception."""
    logger.exception("MCP request failed")
    return JsonResponse({"error": "Something went wrong"}, status=500)


@require_GET
@require_owner_api_token
def season_context(request):
    return JsonResponse(services.get_season_context(owner=request.mcp_owner))


@require_GET
@require_owner_api_token
def teams_list(request):
    return JsonResponse(services.list_teams())


@require_GET
@require_owner_api_token
def my_roster(request):
    try:
        return JsonResponse(
            services.get_team_roster(owner=request.mcp_owner)
        )
    except Exception:
        return JsonResponse(
            {"error": "No team linked to this owner"}, status=404
        )


@require_GET
@require_owner_api_token
def team_roster(request, abbreviation):
    return JsonResponse(
        services.get_team_roster(
            abbreviation=abbreviation, owner=request.mcp_owner
        )
    )


@require_GET
@require_owner_api_token
def team_compliance(request, abbreviation):
    return JsonResponse(
        services.get_roster_compliance(
            abbreviation=abbreviation, owner=request.mcp_owner
        )
    )


@require_GET
@require_owner_api_token
def my_compliance(request):
    try:
        return JsonResponse(
            services.get_roster_compliance(owner=request.mcp_owner)
        )
    except Exception:
        return JsonResponse(
            {"error": "No team linked to this owner"}, status=404
        )


@require_GET
@require_owner_api_token
def players_search(request):
    params = request.GET
    return JsonResponse(
        services.search_players(
            season=params.get("season"),
            level=params.get("level"),
            position=params.get("position"),
            owned=params.get("owned"),
            classification=params.get("classification"),
            carded=params.get("carded"),
            name=params.get("name"),
            team=params.get("team"),
            on_40man=params.get("on_40man"),
            on_mlb=params.get("on_mlb"),
            on_aaa=params.get("on_aaa"),
            trade_block=params.get("trade_block"),
            pa_cutoff=params.get("pa_cutoff"),
            ip_cutoff=params.get("ip_cutoff"),
            gs_cutoff=params.get("gs_cutoff"),
            qualified_at=params.get("qualified_at"),
            projection=params.get("projection"),
            limit=params.get("limit", 100),
            offset=params.get("offset", 0),
        )
    )


@require_GET
@require_owner_api_token
def draft_picks(request):
    params = request.GET
    return JsonResponse(
        services.list_draft_picks(
            team=params.get("team"),
            year=params.get("year"),
            season=params.get("season"),
            draft_type=params.get("draft_type"),
            original_team=params.get("original_team"),
            limit=params.get("limit", 500),
        )
    )


@require_GET
@require_owner_api_token
def trades_list(request):
    params = request.GET
    return JsonResponse(
        services.list_trades(
            team=params.get("team"),
            season=params.get("season"),
            limit=params.get("limit", 200),
        )
    )


@require_GET
@require_owner_api_token
def trade_block(request):
    return JsonResponse(services.list_trade_block())


@require_GET
@require_owner_api_token
def draft_pool(request):
    return JsonResponse(
        services.list_draft_pool(pool=request.GET.get("pool", "unprotected"))
    )


@require_GET
@require_owner_api_token
def my_wishlist(request):
    return JsonResponse(services.get_my_wishlist(request.mcp_owner))


def _json_body(request):
    raw = request.body.decode("utf-8") if request.body else ""
    if not raw.strip():
        return {}
    try:
        data = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    return data


def _wishlist_response(fn, request, extras=None):
    body = _json_body(request)
    if body is None:
        return JsonResponse({"error": "Body must be a JSON object"}, status=400)
    if "player_id" not in body:
        return JsonResponse({"error": "player_id is required"}, status=400)
    try:
        kwargs = extras(body) if extras else {}
        payload = fn(request.mcp_owner, player_id=body.get("player_id"), **kwargs)
    except WishlistError as exc:
        return JsonResponse(
            {"error": exc.message, "status": exc.status}, status=exc.status
        )
    return JsonResponse(payload)


@require_GET
@require_owner_api_token
def draft_board(request):
    try:
        payload = wishlist_ops.get_draft_board(
            request.mcp_owner,
            draft_type=request.GET.get("draft_type", "open"),
            list_type=request.GET.get("list_type"),
        )
    except WishlistError as exc:
        return JsonResponse(
            {"error": exc.message, "status": exc.status}, status=exc.status
        )
    return JsonResponse(payload)


@csrf_exempt
@require_POST
@require_owner_api_token(write=True)
def wishlist_follow(request):
    return _wishlist_response(wishlist_ops.follow_player, request)


@csrf_exempt
@require_POST
@require_owner_api_token(write=True)
def wishlist_unfollow(request):
    return _wishlist_response(wishlist_ops.unfollow_player, request)


@csrf_exempt
@require_POST
@require_owner_api_token(write=True)
def wishlist_tier(request):
    def extra(body):
        if "tier" not in body:
            raise WishlistError(
                "tier is required (1-5, or 0 to move the player to watched)"
            )
        return {"tier": body.get("tier"), "rank": body.get("rank")}

    return _wishlist_response(wishlist_ops.set_wishlist_tier, request, extras=extra)


@csrf_exempt
@require_POST
@require_owner_api_token(write=True)
def wishlist_note(request):
    def extra(body):
        if "note" not in body:
            raise WishlistError("note is required")
        return {"note": body.get("note")}

    return _wishlist_response(wishlist_ops.set_wishlist_note, request, extras=extra)


def _game_read(func, **kwargs):
    """JSON for a game_reads call: 404 for a missing game or team, 400 for a bad argument."""
    try:
        return JsonResponse(func(**kwargs))
    except game_reads.GameReadError as exc:
        return JsonResponse({"error": exc.message}, status=exc.status)


@require_GET
@require_owner_api_token
def games_list(request):
    params = request.GET
    return _game_read(
        game_reads.list_games,
        season=params.get("season"),
        team=params.get("team"),
        day_from=params.get("day_from"),
        day_to=params.get("day_to"),
        status=params.get("status") or game_reads.FINAL,
        limit=params.get("limit") or 200,
    )


@require_GET
@require_owner_api_token
def game_box_score(request, game_id):
    return _game_read(game_reads.get_box_score, game_id=game_id)


@require_GET
@require_owner_api_token
def standings(request):
    return _game_read(game_reads.get_standings, season=request.GET.get("season"))


@require_GET
@require_owner_api_token
def team_season(request, abbreviation):
    return _game_read(
        game_reads.get_team_season,
        abbreviation=abbreviation,
        season=request.GET.get("season"),
    )


@require_GET
@require_owner_api_token
def my_team_season(request):
    return _game_read(
        game_reads.get_team_season,
        season=request.GET.get("season"),
        owner=request.mcp_owner,
    )


@require_GET
@require_owner_api_token
def sim_stats(request):
    params = request.GET
    return _game_read(
        game_reads.list_sim_stats,
        season=params.get("season"),
        team=params.get("team"),
        player_id=params.get("player_id"),
        kind=params.get("kind"),
        sort=params.get("sort"),
        order=params.get("order") or "desc",
        min_pa=params.get("min_pa"),
        min_ip=params.get("min_ip"),
        limit=params.get("limit") or 100,
    )


@require_GET
@require_owner_api_token
def sim_leaders(request):
    return _game_read(
        game_reads.get_sim_leaders,
        season=request.GET.get("season"),
        limit=request.GET.get("limit") or 10,
    )


@require_GET
@require_owner_api_token
def usage(request):
    return _game_read(
        game_reads.get_usage,
        season=request.GET.get("season"),
        team=request.GET.get("team"),
    )


def _manager_call(fn, request, **kwargs):
    try:
        return JsonResponse(fn(request.mcp_owner, **kwargs))
    except manager_ops.ManagerError as exc:
        return JsonResponse(
            {"error": exc.message, "errors": exc.errors, "status": exc.status},
            status=exc.status,
        )
    except Exception:
        return _unexpected_error()


def _scope_from(source):
    return {
        "abbreviation": source.get("abbreviation"),
        "season": source.get("season"),
        "half": source.get("half"),
    }


def _read_or_write(request, read, write):
    """GET reads. POST writes, and a read-only key is refused."""
    if request.method == "GET":
        return read(request)
    if request.method != "POST":
        return JsonResponse({"error": "Method not allowed"}, status=405)
    if not request.mcp_token.allows_write:
        return JsonResponse(
            {"error": "Forbidden", "detail": "This API key is read-only"},
            status=403,
        )
    body = _json_body(request)
    if body is None:
        return JsonResponse({"error": "Body must be a JSON object"}, status=400)
    return write(request, body)


@csrf_exempt
@require_owner_api_token
def lineup(request):
    def read(request):
        return _manager_call(manager_ops.get_lineup, request, **_scope_from(request.GET))

    def write(request, body):
        return _manager_call(
            manager_ops.set_lineup,
            request,
            **_scope_from(body),
            lineup_vs_lhp=body.get("lineup_vs_lhp"),
            lineup_vs_rhp=body.get("lineup_vs_rhp"),
            starter_hook=body.get("starter_hook"),
            pinch_vs_rhp=body.get("pinch_vs_rhp"),
            pinch_vs_lhp=body.get("pinch_vs_lhp"),
            defensive_replacements=body.get("defensive_replacements"),
            clear=body.get("clear"),
        )

    return _read_or_write(request, read, write)


@csrf_exempt
@require_owner_api_token
def rotation(request):
    def read(request):
        return _manager_call(manager_ops.get_rotation, request, **_scope_from(request.GET))

    def write(request, body):
        if "rotation" not in body:
            return JsonResponse({"error": "rotation is required"}, status=400)
        return _manager_call(
            manager_ops.set_rotation,
            request,
            **_scope_from(body),
            rotation=body.get("rotation"),
            starter_hooks=body.get("starter_hooks"),
        )

    return _read_or_write(request, read, write)


@csrf_exempt
@require_owner_api_token
def bullpen(request):
    def read(request):
        return _manager_call(manager_ops.get_bullpen, request, **_scope_from(request.GET))

    def write(request, body):
        return _manager_call(
            manager_ops.set_bullpen,
            request,
            **_scope_from(body),
            closer=body.get("closer"),
            sirp=body.get("sirp"),
            mirp=body.get("mirp"),
            reliever_hooks=body.get("reliever_hooks"),
            closer_backups=body.get("closer_backups"),
        )

    return _read_or_write(request, read, write)


@csrf_exempt
@require_owner_api_token
def computer_manager(request):
    def read(request):
        return _manager_call(manager_ops.get_computer, request, **_scope_from(request.GET))

    def write(request, body):
        return _manager_call(
            manager_ops.set_computer,
            request,
            **_scope_from(body),
            bullpen_logic=body.get("bullpen_logic"),
            bullpen_rules=body.get("bullpen_rules"),
            pinch_rate=body.get("pinch_rate"),
            defense_rate=body.get("defense_rate"),
            steal_rate=body.get("steal_rate"),
            extra_base_rate=body.get("extra_base_rate"),
            hold_runner=body.get("hold_runner"),
            form=body,
        )

    return _read_or_write(request, read, write)


@csrf_exempt
@require_owner_api_token
def roster_moves(request):
    def read(request):
        return _manager_call(manager_ops.get_roster_moves, request, **_scope_from(request.GET))

    def write(request, body):
        return _manager_call(
            manager_ops.make_roster_move,
            request,
            abbreviation=body.get("abbreviation"),
            player_up=body.get("player_up"),
            player_down=body.get("player_down"),
        )

    return _read_or_write(request, read, write)


_SCHEDULE_FIELDS = (
    "name",
    "command",
    "mode",
    "args",
    "cron",
    "run_at",
    "enabled",
    "max_runtime_minutes",
)


def _job_call(fn, request, **kwargs):
    try:
        return JsonResponse(fn(request.mcp_owner, **kwargs))
    except job_ops.JobError as exc:
        return JsonResponse({"error": exc.message, "status": exc.status}, status=exc.status)
    except staff_ops.StaffError as exc:
        return JsonResponse({"error": exc.message, "status": exc.status}, status=exc.status)
    except Exception:
        return _unexpected_error()


def _staff_call(fn, request, **kwargs):
    try:
        return JsonResponse(fn(request.mcp_owner, **kwargs))
    except staff_ops.StaffError as exc:
        return JsonResponse({"error": exc.message, "status": exc.status}, status=exc.status)
    except manager_ops.ManagerError as exc:
        return JsonResponse(
            {"error": exc.message, "errors": exc.errors, "status": exc.status},
            status=exc.status,
        )
    except Exception:
        return _unexpected_error()


def _staff_post(fn, request, *names):
    body = _json_body(request)
    if body is None:
        return JsonResponse({"error": "Body must be a JSON object"}, status=400)
    kwargs = _scope_from(body)
    for name in names:
        if name in body:
            kwargs[name] = body.get(name)
    return _staff_call(fn, request, **kwargs)


@csrf_exempt
@require_POST
@require_owner_api_token
def staff_lineup(request):
    return _staff_post(
        staff_ops.explain_lineup, request,
        "player_id", "lineup_vs_lhp", "lineup_vs_rhp",
    )


@csrf_exempt
@require_POST
@require_owner_api_token
def staff_rotation(request):
    return _staff_post(staff_ops.explain_rotation, request, "rotation", "starter_hooks")


@csrf_exempt
@require_POST
@require_owner_api_token
def staff_bullpen(request):
    return _staff_post(staff_ops.explain_bullpen, request, "closer", "sirp", "mirp", "reliever_hooks")


@csrf_exempt
@require_POST
@require_owner_api_token
def staff_computer(request):
    body = _json_body(request)
    if body is None:
        return JsonResponse({"error": "Body must be a JSON object"}, status=400)
    return _staff_call(
        staff_ops.explain_computer,
        request,
        **_scope_from(body),
        bullpen_logic=body.get("bullpen_logic"),
        bullpen_rules=body.get("bullpen_rules"),
        pinch_rate=body.get("pinch_rate"),
        defense_rate=body.get("defense_rate"),
        steal_rate=body.get("steal_rate"),
        extra_base_rate=body.get("extra_base_rate"),
        hold_runner=body.get("hold_runner"),
        form=body,
    )


@csrf_exempt
@require_POST
@require_owner_api_token
def staff_roster_move(request):
    return _staff_post(
        staff_ops.explain_roster_move, request,
        "player_up", "player_down", "player_id", "direction",
    )


@csrf_exempt
@require_POST
@require_owner_api_token(write=True)
def staff_schedule_job(request):
    body = _json_body(request)
    if body is None:
        return JsonResponse({"error": "Body must be a JSON object"}, status=400)
    kwargs = {name: body.get(name) for name in _SCHEDULE_FIELDS if name in body}
    return _job_call(job_ops.schedule_job, request, **kwargs)


@csrf_exempt
@require_POST
@require_owner_api_token
def staff_job_status(request):
    body = _json_body(request)
    if body is None:
        return JsonResponse({"error": "Body must be a JSON object"}, status=400)
    kwargs = {}
    if body.get("job_id") not in (None, ""):
        kwargs["job_id"] = body.get("job_id")
    return _job_call(job_ops.job_status, request, **kwargs)


def _commissioner_post(fn, request, *names):
    body = _json_body(request)
    if body is None:
        return JsonResponse({"error": "Body must be a JSON object"}, status=400)
    kwargs = {name: body.get(name) for name in names if name in body}
    try:
        return JsonResponse(fn(request.mcp_owner, **kwargs))
    except commissioner_ops.CommissionerError as exc:
        return JsonResponse({"error": exc.message, "status": exc.status}, status=exc.status)
    except Exception:
        return _unexpected_error()


@csrf_exempt
@require_POST
@require_owner_api_token(write=True)
def staff_submit_trade(request):
    return _commissioner_post(
        commissioner_ops.submit_trade, request,
        "team_a", "team_b", "team_a_players", "team_a_picks",
        "team_b_players", "team_b_picks", "date", "dry_run",
    )


@csrf_exempt
@require_POST
@require_owner_api_token(write=True)
def staff_update_player(request):
    return _commissioner_post(
        commissioner_ops.update_player, request, "player_id", "changes", "dry_run",
    )


@csrf_exempt
@require_POST
@require_owner_api_token(write=True)
def staff_update_team(request):
    return _commissioner_post(
        commissioner_ops.update_team, request, "abbreviation", "changes", "dry_run",
    )


@csrf_exempt
@require_POST
@require_owner_api_token
def staff_players_missing_birthdate(request):
    return _commissioner_post(
        commissioner_ops.players_missing_birthdate, request, "owned_only", "limit",
    )


@csrf_exempt
@require_POST
@require_owner_api_token
def staff_list_duplicates(request):
    return _commissioner_post(commissioner_ops.list_duplicates, request)


@csrf_exempt
@require_POST
@require_owner_api_token(write=True)
def staff_merge_players(request):
    return _commissioner_post(
        commissioner_ops.merge_players, request, "keep_id", "delete_id", "dry_run",
    )


@csrf_exempt
@require_POST
@require_owner_api_token(write=True)
def staff_mark_not_duplicate(request):
    return _commissioner_post(
        commissioner_ops.mark_not_duplicate, request, "candidate_id",
    )


_ROUTE_CONVERTER = re.compile(r"<(?:[^:>]+:)?([^>]+)>")


def _closed_over(fn):
    """Names a decorator closed over, such as request_method_list and write."""
    free = getattr(getattr(fn, "__code__", None), "co_freevars", ())
    cells = fn.__closure__ or ()
    closed = {}
    for name, cell in zip(free, cells):
        try:
            closed[name] = cell.cell_contents
        except ValueError:
            continue
    return closed


def _call_shape(callback):
    """Method list and whether POST needs a read-write key.

    require_GET / require_POST close over request_method_list. The token
    decorator closes over write. A view with neither method decorator is the
    read-or-write split: GET reads, POST needs a read-write key.
    """
    methods = None
    write = False
    fn = callback
    seen = set()
    while fn is not None and id(fn) not in seen:
        seen.add(id(fn))
        closed = _closed_over(fn)
        if "request_method_list" in closed:
            methods = list(closed["request_method_list"])
        if "write" in closed:
            write = bool(closed["write"])
        fn = getattr(fn, "__wrapped__", None)
    if not methods:
        return ["GET", "POST"], False, True
    return [method for method in methods if method != "HEAD"], write, False


def tool_endpoints(*, include_staff=True):
    """JSON addresses an API key can call, taken from the live URL conf."""
    from django.urls import get_resolver

    rows = []
    for pattern in get_resolver().url_patterns:
        route = str(pattern.pattern)
        if not route.startswith("api/mcp/v1/"):
            continue
        if not include_staff and "/staff/" in route:
            continue
        path = "/" + _ROUTE_CONVERTER.sub(r"<\1>", route)
        methods, write, split = _call_shape(pattern.callback)
        staff = "/staff/" in path
        for method in methods:
            if staff:
                access = "ULMG staff"
            elif write or (split and method == "POST"):
                access = "Read and write"
            else:
                access = "Read"
            rows.append({"method": method, "path": path, "access": access})
    return rows
