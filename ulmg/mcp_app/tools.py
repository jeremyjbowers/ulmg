# ABOUTME: FastMCP tool registration shared by HTTP and stdio transports.
# ABOUTME: Local backend uses Django services; remote backend uses the JSON API.
from __future__ import annotations

import json
import os
from typing import Any, Optional

import httpx
from mcp.server.fastmcp import FastMCP

from ulmg.mcp_app import commissioner as commissioner_ops
from ulmg.mcp_app import games as game_reads
from ulmg.mcp_app import jobs as job_ops
from ulmg.mcp_app import manager as manager_ops
from ulmg.mcp_app import services
from ulmg.mcp_app import staff as staff_ops
from ulmg.mcp_app import wishlist as wishlist_ops
from ulmg.mcp_app.context import (
    current_token_allows_write,
    get_current_owner,
    require_current_owner,
)
from ulmg.mcp_app.db import db_sync
from ulmg.mcp_app.wishlist import WishlistError


INSTRUCTIONS = (
    "ULMG league tools for roster review, draft prep, and trade analysis. "
    "Roster terms: on_mlb_30man = Major League active roster; "
    "on_40man_protect = Open Draft protected V/A list (site field "
    "is_ulmg_35man_roster). Sim results: list_games (scores), get_box_score, "
    "get_standings, get_team_season, list_sim_stats (6-ulmg sim lines), "
    "get_sim_leaders, get_usage (PA, starts and innings against caps), and "
    "get_run_environment (league scoring against the engine's expected). "
    "Their season defaults to the league season, which turns over on "
    "November 1. Wishlist follow, unfollow, tier, and note tools "
    "write the authenticated owner's board and need a read-write API key. "
    "Club-manager game tools read and set your club's lineups, rotation, "
    "bullpen, computer manager, and mid-season roster moves, the same as "
    "the Game tab. You are acting as a club manager. Writes need a "
    "read-write API key, and only that club's manager or the commissioner "
    "can change them. ULMG staff debug tools are not on this server. "
    "There is no trade execution here: the commissioner files trades on "
    "the staff server."
)


STAFF_INSTRUCTIONS = (
    "ULMG staff tools. You are acting as ULMG staff, not a club manager. "
    "Debug tools explain why a manager sees a lineup, rotation, bullpen, "
    "computer-manager, or roster-move problem. They do not change the club. "
    "staff_schedule_job queues a one-off or recurring management command on "
    "the existing scheduler, and staff_job_status reads running and finished "
    "jobs. Scheduling needs a read-write key. "
    "Commissioner tools file a two-club trade (staff_submit_trade), edit a "
    "player or club record (staff_update_player, staff_update_team), list "
    "players with no birthdate, and review and merge duplicate players. "
    "A trade or a merge is a preview until you pass dry_run false. Show the "
    "preview to the commissioner and file only after they agree. These "
    "writes need a read-write key. "
    "Do not use the debug tools to set a lineup, rotation, bullpen, or roster. "
    "A club manager uses the default ULMG server for that."
)


_READ_ONLY = {
    "error": "Forbidden",
    "detail": "This API key is read-only",
    "status": 403,
}


def _dump(data: Any) -> str:
    return json.dumps(data, indent=2, default=str)


def _http_json(
    method: str,
    path: str,
    params: Optional[dict] = None,
    body: Optional[dict] = None,
) -> Any:
    base = (os.environ.get("ULMG_API_URL") or "").rstrip("/")
    token = os.environ.get("ULMG_API_TOKEN") or ""
    if not base or not token:
        raise RuntimeError(
            "Stdio mode requires ULMG_API_URL and ULMG_API_TOKEN"
        )
    headers = {"Authorization": f"Bearer {token}"}
    with httpx.Client(timeout=60.0) as client:
        resp = client.request(
            method,
            f"{base}{path}",
            params=params or {},
            json=body,
            headers=headers,
        )
        if resp.status_code == 401:
            raise RuntimeError("ULMG API token rejected (401)")
        if resp.status_code >= 500:
            resp.raise_for_status()
        payload = resp.json()
        if resp.status_code >= 400 and isinstance(payload, dict):
            payload = {**payload, "status": resp.status_code}
        return payload


def _http_get(path: str, params: Optional[dict] = None) -> Any:
    return _http_json("GET", path, params=params)


def _wishlist_error(exc: WishlistError) -> dict:
    return {"error": exc.message, "status": exc.status}


def _manager_error(exc: manager_ops.ManagerError) -> dict:
    return {"error": exc.message, "errors": exc.errors, "status": exc.status}


def _staff_error(exc: staff_ops.StaffError) -> dict:
    return {"error": exc.message, "status": exc.status}


def _job_error(exc: job_ops.JobError) -> dict:
    return {"error": exc.message, "status": exc.status}


async def _game_read(func, /, **kwargs) -> str:
    """Run a game_reads function; a missing game or team and a bad argument come back as JSON errors."""
    try:
        data = await db_sync(func, **kwargs)
    except game_reads.GameReadError as exc:
        return _dump({"error": exc.message, "status": exc.status})
    return _dump(data)


def _params(**values) -> dict:
    return {k: v for k, v in values.items() if v is not None and v != ""}


def build_mcp(*, mode: str = "local", toolset: str = "manager") -> FastMCP:
    """
    mode=local   — in-process Django ORM (used by HTTPS /mcp on the website)
    mode=remote  — HTTP client to ULMG_API_URL (used by stdio bridge)
    toolset=manager — the default a club manager connects to
    toolset=staff   — ULMG staff debug and commissioner tools, a separate server
    """
    if toolset not in ("manager", "staff"):
        raise ValueError("toolset must be manager or staff")
    if toolset == "staff":
        mcp = FastMCP("ulmg-staff", instructions=STAFF_INSTRUCTIONS)
        if mode == "remote":
            _register_remote_staff_tools(mcp)
            _register_remote_commissioner_tools(mcp)
        else:
            _register_local_staff_tools(mcp)
            _register_local_commissioner_tools(mcp)
        return mcp
    mcp = FastMCP("ulmg", instructions=INSTRUCTIONS)
    if mode == "remote":
        _register_remote_tools(mcp)
    else:
        _register_local_tools(mcp)
    return mcp


def _register_local_tools(mcp: FastMCP) -> None:
    @mcp.tool()
    async def get_season_context() -> str:
        """Current ULMG season, half, roster limits, and the authenticated owner's team."""
        owner = get_current_owner()
        data = await db_sync(services.get_season_context, owner=owner)
        return _dump(data)

    @mcp.tool()
    async def list_teams() -> str:
        """List all ULMG teams (abbreviation, city, nickname, division)."""
        data = await db_sync(services.list_teams)
        return _dump(data)

    @mcp.tool()
    async def get_team_roster(abbreviation: Optional[str] = None) -> str:
        """Full team roster split into mlb (30-man), aaa, and aa. Omitting abbreviation uses your team."""
        owner = get_current_owner()
        data = await db_sync(
            services.get_team_roster,
            abbreviation=abbreviation,
            owner=owner,
        )
        return _dump(data)

    @mcp.tool()
    async def get_roster_compliance(abbreviation: Optional[str] = None) -> str:
        """Counts vs constitutional limits (30-man, 40-man protect, 75/76 org, 20 B-floor)."""
        owner = get_current_owner()
        data = await db_sync(
            services.get_roster_compliance,
            abbreviation=abbreviation,
            owner=owner,
        )
        return _dump(data)

    @mcp.tool()
    async def search_players(
        name: Optional[str] = None,
        level: Optional[str] = None,
        position: Optional[str] = None,
        owned: Optional[str] = None,
        team: Optional[str] = None,
        season: Optional[int] = None,
        classification: Optional[str] = None,
        carded: Optional[str] = None,
        on_40man: Optional[str] = None,
        on_mlb: Optional[str] = None,
        on_aaa: Optional[str] = None,
        pa_cutoff: Optional[int] = None,
        ip_cutoff: Optional[int] = None,
        gs_cutoff: Optional[int] = None,
        qualified_at: Optional[str] = None,
        projection: Optional[str] = None,
        limit: int = 100,
        offset: int = 0,
    ) -> str:
        """Search/filter players (level V/A/B, position, owned, stats cutoffs, roster flags). count is the total number of matches. limit is capped at 500; pass offset to page. Each player includes projections (Steamer, OOPSY) when loaded. projection=steamer|oopsy searches that system's line; omit it to search real stats."""
        data = await db_sync(
            services.search_players,
            name=name,
            level=level,
            position=position,
            owned=owned,
            team=team,
            season=season,
            classification=classification,
            carded=carded,
            on_40man=on_40man,
            on_mlb=on_mlb,
            on_aaa=on_aaa,
            pa_cutoff=pa_cutoff,
            ip_cutoff=ip_cutoff,
            gs_cutoff=gs_cutoff,
            qualified_at=qualified_at,
            projection=projection,
            limit=limit,
            offset=offset,
        )
        return _dump(data)

    @mcp.tool()
    async def list_draft_picks(
        team: Optional[str] = None,
        year: Optional[str] = None,
        season: Optional[str] = None,
        draft_type: Optional[str] = None,
        original_team: Optional[str] = None,
        limit: int = 500,
    ) -> str:
        """List draft picks. season: offseason|midseason. draft_type: open|aa|balance."""
        data = await db_sync(
            services.list_draft_picks,
            team=team,
            year=year,
            season=season,
            draft_type=draft_type,
            original_team=original_team,
            limit=limit,
        )
        return _dump(data)

    @mcp.tool()
    async def list_trades(
        team: Optional[str] = None,
        season: Optional[int] = None,
        limit: int = 200,
    ) -> str:
        """List trades as structured JSON (players and picks each side received)."""
        data = await db_sync(
            services.list_trades, team=team, season=season, limit=limit
        )
        return _dump(data)

    @mcp.tool()
    async def list_draft_pool(pool: str = "unprotected") -> str:
        """Draft pools: unprotected | offseason_available | midseason_available."""
        data = await db_sync(services.list_draft_pool, pool=pool)
        return _dump(data)

    @mcp.tool()
    async def get_my_wishlist() -> str:
        """Authenticated owner's full wishlist with tier, rank, notes, and tags."""
        owner = require_current_owner()
        data = await db_sync(services.get_my_wishlist, owner)
        return _dump(data)

    @mcp.tool()
    async def get_draft_board(
        draft_type: str = "open",
        list_type: Optional[str] = None,
    ) -> str:
        """Your draft-prep board: picks, draft order, tiers 1-5, and watched players. draft_type: open|aa. list_type: offseason|midseason."""
        owner = require_current_owner()
        try:
            data = await db_sync(
                wishlist_ops.get_draft_board,
                owner,
                draft_type=draft_type,
                list_type=list_type,
            )
        except WishlistError as exc:
            return _dump(_wishlist_error(exc))
        return _dump(data)

    @mcp.tool()
    async def follow_player(player_id: int) -> str:
        """Follow a player: add them to your wishlist as watched, with no tier. Leaves an existing tier in place. Needs a read-write API key."""
        if not current_token_allows_write():
            return _dump(_READ_ONLY)
        owner = require_current_owner()
        try:
            data = await db_sync(
                wishlist_ops.follow_player, owner, player_id=player_id
            )
        except WishlistError as exc:
            return _dump(_wishlist_error(exc))
        return _dump(data)

    @mcp.tool()
    async def unfollow_player(player_id: int) -> str:
        """Unfollow a player: remove them from your wishlist. Needs a read-write API key."""
        if not current_token_allows_write():
            return _dump(_READ_ONLY)
        owner = require_current_owner()
        try:
            data = await db_sync(
                wishlist_ops.unfollow_player, owner, player_id=player_id
            )
        except WishlistError as exc:
            return _dump(_wishlist_error(exc))
        return _dump(data)

    @mcp.tool()
    async def set_wishlist_tier(
        player_id: int,
        tier: int,
        rank: Optional[int] = None,
    ) -> str:
        """Set a wishlist tier. tier is 1-5 (max 20 players) or 0 for watched. rank is the slot in that tier; omit it to append. Follows the player when needed. Needs a read-write API key."""
        if not current_token_allows_write():
            return _dump(_READ_ONLY)
        owner = require_current_owner()
        try:
            data = await db_sync(
                wishlist_ops.set_wishlist_tier,
                owner,
                player_id=player_id,
                tier=tier,
                rank=rank,
            )
        except WishlistError as exc:
            return _dump(_wishlist_error(exc))
        return _dump(data)

    @mcp.tool()
    async def set_wishlist_note(player_id: int, note: str) -> str:
        """Set the note on a wishlist player. Follows them first when they are not on the list. Needs a read-write API key."""
        if not current_token_allows_write():
            return _dump(_READ_ONLY)
        owner = require_current_owner()
        try:
            data = await db_sync(
                wishlist_ops.set_wishlist_note,
                owner,
                player_id=player_id,
                note=note,
            )
        except WishlistError as exc:
            return _dump(_wishlist_error(exc))
        return _dump(data)

    @mcp.tool()
    async def list_games(
        season: Optional[int] = None,
        team: Optional[str] = None,
        day_from: Optional[int] = None,
        day_to: Optional[int] = None,
        status: str = "final",
        limit: int = 200,
    ) -> str:
        """Sim game scores in day order. status: final|in_progress|scheduled|all. day is the game number, 1-162. Each game's id feeds get_box_score."""
        return await _game_read(
            game_reads.list_games,
            season=season,
            team=team,
            day_from=day_from,
            day_to=day_to,
            status=status,
            limit=limit,
        )

    @mcp.tool()
    async def get_box_score(game_id: int) -> str:
        """One sim game's box score: line score, batting and pitching lines, W/L/S/holds, and notes (2B, HR, SB, LOB...)."""
        return await _game_read(game_reads.get_box_score, game_id=game_id)

    @mcp.tool()
    async def get_standings(season: Optional[int] = None) -> str:
        """Sim standings by conference and division: W-L, pct, games behind, runs scored and allowed, and the wild-card race."""
        return await _game_read(game_reads.get_standings, season=season)

    @mcp.tool()
    async def get_team_season(
        abbreviation: Optional[str] = None,
        season: Optional[int] = None,
    ) -> str:
        """A club's sim season: record, standing, team batting/pitching totals, and every final game. Omitting abbreviation uses your team."""
        owner = get_current_owner()
        return await _game_read(
            game_reads.get_team_season,
            abbreviation=abbreviation,
            season=season,
            owner=owner,
        )

    @mcp.tool()
    async def list_sim_stats(
        season: Optional[int] = None,
        team: Optional[str] = None,
        player_id: Optional[int] = None,
        kind: Optional[str] = None,
        sort: Optional[str] = None,
        order: str = "desc",
        min_pa: Optional[int] = None,
        min_ip: Optional[float] = None,
        limit: int = 100,
    ) -> str:
        """Players' sim (6-ulmg) season lines. kind: batting|pitching. sort is a stat key such as hr, ops, era, so, gs; order: desc|asc."""
        return await _game_read(
            game_reads.list_sim_stats,
            season=season,
            team=team,
            player_id=player_id,
            kind=kind,
            sort=sort,
            order=order,
            min_pa=min_pa,
            min_ip=min_ip,
            limit=limit,
        )

    @mcp.tool()
    async def get_sim_leaders(season: Optional[int] = None, limit: int = 10) -> str:
        """Sim league leaders in hits, homers, RBI, steals, wins, saves, holds, strikeouts, innings, starts and more."""
        return await _game_read(game_reads.get_sim_leaders, season=season, limit=limit)

    @mcp.tool()
    async def get_usage(season: Optional[int] = None, team: Optional[str] = None) -> str:
        """Sim usage against caps: plate appearances, starts and innings per player, with each cap. Omitting team lists the league."""
        return await _game_read(game_reads.get_usage, season=season, team=team)

    @mcp.tool()
    async def get_run_environment(season: Optional[int] = None) -> str:
        """League run environment from final games: runs, hits, homers, walks, strikeouts and 6+ run games per team against the engine's league-average expected with 2-SE bands, the runs-per-game distribution, each club's runs scored and allowed per game, and steal attempts against the 11% line. Same as the Run Environment page."""
        return await _game_read(game_reads.get_run_environment, season=season)

    _register_local_manager_tools(mcp)


def _register_remote_tools(mcp: FastMCP) -> None:
    @mcp.tool()
    def get_season_context() -> str:
        """Current ULMG season, half, roster limits, and the authenticated owner's team."""
        return _dump(_http_get("/api/mcp/v1/season/"))

    @mcp.tool()
    def list_teams() -> str:
        """List all ULMG teams."""
        return _dump(_http_get("/api/mcp/v1/teams/"))

    @mcp.tool()
    def get_team_roster(abbreviation: Optional[str] = None) -> str:
        """Full team roster. Omitting abbreviation uses your team."""
        if abbreviation:
            return _dump(_http_get(f"/api/mcp/v1/teams/{abbreviation}/roster/"))
        return _dump(_http_get("/api/mcp/v1/roster/"))

    @mcp.tool()
    def get_roster_compliance(abbreviation: Optional[str] = None) -> str:
        """Counts vs constitutional roster limits."""
        if abbreviation:
            return _dump(
                _http_get(f"/api/mcp/v1/teams/{abbreviation}/compliance/")
            )
        return _dump(_http_get("/api/mcp/v1/compliance/"))

    @mcp.tool()
    def search_players(
        name: Optional[str] = None,
        level: Optional[str] = None,
        position: Optional[str] = None,
        owned: Optional[str] = None,
        team: Optional[str] = None,
        season: Optional[int] = None,
        classification: Optional[str] = None,
        carded: Optional[str] = None,
        on_40man: Optional[str] = None,
        on_mlb: Optional[str] = None,
        on_aaa: Optional[str] = None,
        pa_cutoff: Optional[int] = None,
        ip_cutoff: Optional[int] = None,
        gs_cutoff: Optional[int] = None,
        qualified_at: Optional[str] = None,
        projection: Optional[str] = None,
        limit: int = 100,
        offset: int = 0,
    ) -> str:
        """Search/filter players. count is the total number of matches. limit is capped at 500; pass offset to page. Each player includes projections (Steamer, OOPSY) when loaded. projection=steamer|oopsy searches that system's line; omit it to search real stats."""
        params = {
            k: v
            for k, v in {
                "name": name,
                "level": level,
                "position": position,
                "owned": owned,
                "team": team,
                "season": season,
                "classification": classification,
                "carded": carded,
                "on_40man": on_40man,
                "on_mlb": on_mlb,
                "on_aaa": on_aaa,
                "pa_cutoff": pa_cutoff,
                "ip_cutoff": ip_cutoff,
                "gs_cutoff": gs_cutoff,
                "qualified_at": qualified_at,
                "projection": projection,
                "limit": limit,
                "offset": offset,
            }.items()
            if v is not None and v != ""
        }
        return _dump(_http_get("/api/mcp/v1/players/search/", params=params))

    @mcp.tool()
    def list_draft_picks(
        team: Optional[str] = None,
        year: Optional[str] = None,
        season: Optional[str] = None,
        draft_type: Optional[str] = None,
        original_team: Optional[str] = None,
        limit: int = 500,
    ) -> str:
        """List draft picks."""
        params = {
            k: v
            for k, v in {
                "team": team,
                "year": year,
                "season": season,
                "draft_type": draft_type,
                "original_team": original_team,
                "limit": limit,
            }.items()
            if v is not None and v != ""
        }
        return _dump(_http_get("/api/mcp/v1/draft-picks/", params=params))

    @mcp.tool()
    def list_trades(
        team: Optional[str] = None,
        season: Optional[int] = None,
        limit: int = 200,
    ) -> str:
        """List trades as structured JSON."""
        params = {
            k: v
            for k, v in {
                "team": team,
                "season": season,
                "limit": limit,
            }.items()
            if v is not None and v != ""
        }
        return _dump(_http_get("/api/mcp/v1/trades/", params=params))

    @mcp.tool()
    def list_draft_pool(pool: str = "unprotected") -> str:
        """Draft pools: unprotected | offseason_available | midseason_available."""
        return _dump(_http_get("/api/mcp/v1/draft-pool/", params={"pool": pool}))

    @mcp.tool()
    def get_my_wishlist() -> str:
        """Your full wishlist with tiers and notes."""
        return _dump(_http_get("/api/mcp/v1/wishlist/"))

    @mcp.tool()
    def get_draft_board(
        draft_type: str = "open",
        list_type: Optional[str] = None,
    ) -> str:
        """Your draft-prep board: picks, draft order, tiers 1-5, and watched players."""
        params = {"draft_type": draft_type}
        if list_type:
            params["list_type"] = list_type
        return _dump(_http_get("/api/mcp/v1/draft-board/", params=params))

    @mcp.tool()
    def follow_player(player_id: int) -> str:
        """Follow a player on your wishlist as watched. Needs a read-write API key."""
        return _dump(
            _http_json(
                "POST",
                "/api/mcp/v1/wishlist/follow/",
                body={"player_id": player_id},
            )
        )

    @mcp.tool()
    def unfollow_player(player_id: int) -> str:
        """Remove a player from your wishlist. Needs a read-write API key."""
        return _dump(
            _http_json(
                "POST",
                "/api/mcp/v1/wishlist/unfollow/",
                body={"player_id": player_id},
            )
        )

    @mcp.tool()
    def set_wishlist_tier(
        player_id: int,
        tier: int,
        rank: Optional[int] = None,
    ) -> str:
        """Set a wishlist tier (1-5, or 0 for watched). Needs a read-write API key."""
        body = {"player_id": player_id, "tier": tier}
        if rank is not None:
            body["rank"] = rank
        return _dump(
            _http_json("POST", "/api/mcp/v1/wishlist/tier/", body=body)
        )

    @mcp.tool()
    def set_wishlist_note(player_id: int, note: str) -> str:
        """Set the note on a wishlist player. Needs a read-write API key."""
        return _dump(
            _http_json(
                "POST",
                "/api/mcp/v1/wishlist/note/",
                body={"player_id": player_id, "note": note},
            )
        )

    @mcp.tool()
    def list_games(
        season: Optional[int] = None,
        team: Optional[str] = None,
        day_from: Optional[int] = None,
        day_to: Optional[int] = None,
        status: str = "final",
        limit: int = 200,
    ) -> str:
        """Sim game scores in day order. status: final|in_progress|scheduled|all."""
        params = _params(
            season=season,
            team=team,
            day_from=day_from,
            day_to=day_to,
            status=status,
            limit=limit,
        )
        return _dump(_http_get("/api/mcp/v1/games/", params=params))

    @mcp.tool()
    def get_box_score(game_id: int) -> str:
        """One sim game's box score."""
        return _dump(_http_get(f"/api/mcp/v1/games/{game_id}/box-score/"))

    @mcp.tool()
    def get_standings(season: Optional[int] = None) -> str:
        """Sim standings by conference and division, with the wild-card race."""
        return _dump(
            _http_get("/api/mcp/v1/standings/", params=_params(season=season))
        )

    @mcp.tool()
    def get_team_season(
        abbreviation: Optional[str] = None,
        season: Optional[int] = None,
    ) -> str:
        """A club's sim season. Omitting abbreviation uses your team."""
        params = _params(season=season)
        if abbreviation:
            return _dump(
                _http_get(f"/api/mcp/v1/teams/{abbreviation}/season/", params=params)
            )
        return _dump(_http_get("/api/mcp/v1/team-season/", params=params))

    @mcp.tool()
    def list_sim_stats(
        season: Optional[int] = None,
        team: Optional[str] = None,
        player_id: Optional[int] = None,
        kind: Optional[str] = None,
        sort: Optional[str] = None,
        order: str = "desc",
        min_pa: Optional[int] = None,
        min_ip: Optional[float] = None,
        limit: int = 100,
    ) -> str:
        """Players' sim (6-ulmg) season lines."""
        params = _params(
            season=season,
            team=team,
            player_id=player_id,
            kind=kind,
            sort=sort,
            order=order,
            min_pa=min_pa,
            min_ip=min_ip,
            limit=limit,
        )
        return _dump(_http_get("/api/mcp/v1/sim-stats/", params=params))

    @mcp.tool()
    def get_sim_leaders(season: Optional[int] = None, limit: int = 10) -> str:
        """Sim league leaders in each counting stat."""
        params = _params(season=season, limit=limit)
        return _dump(_http_get("/api/mcp/v1/sim-leaders/", params=params))

    @mcp.tool()
    def get_usage(season: Optional[int] = None, team: Optional[str] = None) -> str:
        """Sim usage against caps per player."""
        params = _params(season=season, team=team)
        return _dump(_http_get("/api/mcp/v1/usage/", params=params))

    @mcp.tool()
    def get_run_environment(season: Optional[int] = None) -> str:
        """League run environment from final games against the engine's expected."""
        params = _params(season=season)
        return _dump(_http_get("/api/mcp/v1/run-environment/", params=params))

    _register_remote_manager_tools(mcp)


def _register_local_manager_tools(mcp: FastMCP) -> None:
    @mcp.tool()
    async def get_lineup(
        abbreviation: Optional[str] = None,
        season: Optional[int] = None,
        half: Optional[int] = None,
    ) -> str:
        """Club manager tool. Read a club's lineup cards, starter hook, pinch hitters, and defensive replacements. Same as the Game tab Lineups page. Omit abbreviation for your club. Any key can read; the page is public."""
        owner = get_current_owner()
        try:
            data = await db_sync(
                manager_ops.get_lineup, owner,
                abbreviation=abbreviation, season=season, half=half,
            )
        except manager_ops.ManagerError as exc:
            return _dump(_manager_error(exc))
        return _dump(data)

    @mcp.tool()
    async def set_lineup(
        lineup_vs_lhp: Optional[list] = None,
        lineup_vs_rhp: Optional[list] = None,
        abbreviation: Optional[str] = None,
        season: Optional[int] = None,
        half: Optional[int] = None,
        starter_hook: Optional[str] = None,
        pinch_vs_rhp: Optional[list] = None,
        pinch_vs_lhp: Optional[list] = None,
        defensive_replacements: Optional[list] = None,
        clear: Optional[str] = None,
    ) -> str:
        """Club manager tool. Save both lineup cards, or clear one with clear=vs_lhp or vs_rhp. Same as the Game tab Lineups editor. Needs a read-write key. Only that club's manager or the commissioner can save."""
        if not current_token_allows_write():
            return _dump(_READ_ONLY)
        owner = require_current_owner()
        try:
            data = await db_sync(
                manager_ops.set_lineup, owner,
                abbreviation=abbreviation, season=season, half=half,
                lineup_vs_lhp=lineup_vs_lhp, lineup_vs_rhp=lineup_vs_rhp,
                starter_hook=starter_hook, pinch_vs_rhp=pinch_vs_rhp,
                pinch_vs_lhp=pinch_vs_lhp, defensive_replacements=defensive_replacements,
                clear=clear,
            )
        except manager_ops.ManagerError as exc:
            return _dump(_manager_error(exc))
        return _dump(data)

    @mcp.tool()
    async def get_rotation(
        abbreviation: Optional[str] = None,
        season: Optional[int] = None,
        half: Optional[int] = None,
    ) -> str:
        """Club manager tool. Read a club's rotation and each starter's hook. Same as the Game tab Rotation page. Each starter has platoon_gap, the wOBA points an opposite-side hitter gains over a same-side one against his engine card (negative is reverse), and plays_reverse: opponents play the lineup for his other arm against him. Omit abbreviation for your club. Any key can read; the page is public."""
        owner = get_current_owner()
        try:
            data = await db_sync(
                manager_ops.get_rotation, owner,
                abbreviation=abbreviation, season=season, half=half,
            )
        except manager_ops.ManagerError as exc:
            return _dump(_manager_error(exc))
        return _dump(data)

    @mcp.tool()
    async def set_rotation(
        rotation: list,
        abbreviation: Optional[str] = None,
        season: Optional[int] = None,
        half: Optional[int] = None,
        starter_hooks: Optional[dict] = None,
    ) -> str:
        """Club manager tool. Push the rotation onto the schedule. Same as the Game tab Rotation page. rotation is player ids in order. starter_hooks maps a pitcher id to quick, normal, or slow, or to {within, runs, fatigue} to turn on his advanced hook. Needs a read-write key. Only that club's manager or the commissioner can save."""
        if not current_token_allows_write():
            return _dump(_READ_ONLY)
        owner = require_current_owner()
        try:
            data = await db_sync(
                manager_ops.set_rotation, owner,
                abbreviation=abbreviation, season=season, half=half,
                rotation=rotation, starter_hooks=starter_hooks,
            )
        except manager_ops.ManagerError as exc:
            return _dump(_manager_error(exc))
        return _dump(data)

    @mcp.tool()
    async def get_bullpen(
        abbreviation: Optional[str] = None,
        season: Optional[int] = None,
        half: Optional[int] = None,
    ) -> str:
        """Club manager tool. Read the closer, his backups, SIRP, and MIRP, and the innings each group needs this half under the club's usage and how much its arms cover. Same as the Game tab Bullpen page. Omit abbreviation for your club. Any key can read; the page is public."""
        owner = get_current_owner()
        try:
            data = await db_sync(
                manager_ops.get_bullpen, owner,
                abbreviation=abbreviation, season=season, half=half,
            )
        except manager_ops.ManagerError as exc:
            return _dump(_manager_error(exc))
        return _dump(data)

    @mcp.tool()
    async def set_bullpen(
        abbreviation: Optional[str] = None,
        season: Optional[int] = None,
        half: Optional[int] = None,
        closer: Optional[int] = None,
        sirp: Optional[list] = None,
        mirp: Optional[list] = None,
        reliever_hooks: Optional[dict] = None,
        closer_backups: Optional[list] = None,
    ) -> str:
        """Club manager tool. Save the closer, his backups, SIRP, and MIRP. Same as the Game tab Bullpen page. closer_backups are pitcher ids the computer turns to, in order, when the closer has no innings or rest left; leave it out to keep the ones filed. reliever_hooks maps a pitcher id to quick, normal, or slow, or to {within, runs, fatigue} for his advanced hook. Bullpen usage stays on the Computer page. Needs a read-write key. Only that club's manager or the commissioner can save."""
        if not current_token_allows_write():
            return _dump(_READ_ONLY)
        owner = require_current_owner()
        try:
            data = await db_sync(
                manager_ops.set_bullpen, owner,
                abbreviation=abbreviation, season=season, half=half,
                closer=closer, sirp=sirp, mirp=mirp, reliever_hooks=reliever_hooks,
                closer_backups=closer_backups,
            )
        except manager_ops.ManagerError as exc:
            return _dump(_manager_error(exc))
        return _dump(data)

    @mcp.tool()
    async def get_computer_manager(
        abbreviation: Optional[str] = None,
        season: Optional[int] = None,
        half: Optional[int] = None,
    ) -> str:
        """Club manager tool. Read bullpen usage, pinch-hitting, defensive substitutions, steals, and extra bases. Same as the Game tab Computer page. Omit abbreviation for your club. Any key can read; the page is public."""
        owner = get_current_owner()
        try:
            data = await db_sync(
                manager_ops.get_computer, owner,
                abbreviation=abbreviation, season=season, half=half,
            )
        except manager_ops.ManagerError as exc:
            return _dump(_manager_error(exc))
        return _dump(data)

    @mcp.tool()
    async def set_computer_manager(
        abbreviation: Optional[str] = None,
        season: Optional[int] = None,
        half: Optional[int] = None,
        bullpen_logic: Optional[str] = None,
        bullpen_rules: Optional[dict] = None,
        pinch_rate: Optional[str] = None,
        defense_rate: Optional[str] = None,
        steal_rate: Optional[str] = None,
        extra_base_rate: Optional[str] = None,
        hold_runner: Optional[str] = None,
    ) -> str:
        """Club manager tool. Save bullpen usage, the four rates and hold_runner (auto, hold, tight or behind: how the club plays a runner on first). Same as the Game tab Computer page. A field left out keeps the plan's value. Advanced usage sends bullpen_rules. Needs a read-write key. Only that club's manager or the commissioner can save."""
        if not current_token_allows_write():
            return _dump(_READ_ONLY)
        owner = require_current_owner()
        try:
            data = await db_sync(
                manager_ops.set_computer, owner,
                abbreviation=abbreviation, season=season, half=half,
                bullpen_logic=bullpen_logic, bullpen_rules=bullpen_rules,
                pinch_rate=pinch_rate, defense_rate=defense_rate,
                steal_rate=steal_rate, extra_base_rate=extra_base_rate,
                hold_runner=hold_runner,
            )
        except manager_ops.ManagerError as exc:
            return _dump(_manager_error(exc))
        return _dump(data)

    @mcp.tool()
    async def get_roster_moves(
        abbreviation: Optional[str] = None,
        season: Optional[int] = None,
        half: Optional[int] = None,
    ) -> str:
        """Club manager tool. Read who can be called up or sent down, why someone cannot, moves left, and the move log. Same as the Game tab Roster page. Omit abbreviation for your club. Any key can read; the page is public."""
        owner = get_current_owner()
        try:
            data = await db_sync(
                manager_ops.get_roster_moves, owner,
                abbreviation=abbreviation, season=season, half=half,
            )
        except manager_ops.ManagerError as exc:
            return _dump(_manager_error(exc))
        return _dump(data)

    @mcp.tool()
    async def make_roster_move(
        player_up: int,
        player_down: int,
        abbreviation: Optional[str] = None,
    ) -> str:
        """Club manager tool. Call one player up and send one down. Same as the Game tab Roster page, for the half that page posts to. Needs a read-write key. Only that club's manager or the commissioner can move."""
        if not current_token_allows_write():
            return _dump(_READ_ONLY)
        owner = require_current_owner()
        try:
            data = await db_sync(
                manager_ops.make_roster_move, owner,
                player_up=player_up, player_down=player_down, abbreviation=abbreviation,
            )
        except manager_ops.ManagerError as exc:
            return _dump(_manager_error(exc))
        return _dump(data)


def _register_local_staff_tools(mcp: FastMCP) -> None:
    @mcp.tool()
    async def staff_explain_lineup(
        abbreviation: Optional[str] = None,
        season: Optional[int] = None,
        half: Optional[int] = None,
        player_id: Optional[int] = None,
        lineup_vs_lhp: Optional[list] = None,
        lineup_vs_rhp: Optional[list] = None,
    ) -> str:
        """ULMG staff debug tool, not a club-manager tool. Explain why a manager sees a lineup, including why a player cannot be filed at a position and why a proposed card would be refused. Does not change the lineup. Use only while acting as ULMG staff."""
        owner = require_current_owner()
        try:
            data = await db_sync(
                staff_ops.explain_lineup, owner,
                abbreviation=abbreviation, season=season, half=half, player_id=player_id,
                lineup_vs_lhp=lineup_vs_lhp, lineup_vs_rhp=lineup_vs_rhp,
            )
        except staff_ops.StaffError as exc:
            return _dump(_staff_error(exc))
        except manager_ops.ManagerError as exc:
            return _dump(_manager_error(exc))
        return _dump(data)

    @mcp.tool()
    async def staff_explain_rotation(
        abbreviation: Optional[str] = None,
        season: Optional[int] = None,
        half: Optional[int] = None,
        rotation: Optional[list] = None,
        starter_hooks: Optional[dict] = None,
    ) -> str:
        """ULMG staff debug tool, not a club-manager tool. Explain why a manager sees this rotation, including a gap on the schedule and why a proposed order would be refused. Does not change the rotation. Use only while acting as ULMG staff."""
        owner = require_current_owner()
        try:
            data = await db_sync(
                staff_ops.explain_rotation, owner,
                abbreviation=abbreviation, season=season, half=half,
                rotation=rotation, starter_hooks=starter_hooks,
            )
        except staff_ops.StaffError as exc:
            return _dump(_staff_error(exc))
        except manager_ops.ManagerError as exc:
            return _dump(_manager_error(exc))
        return _dump(data)

    @mcp.tool()
    async def staff_explain_bullpen(
        abbreviation: Optional[str] = None,
        season: Optional[int] = None,
        half: Optional[int] = None,
        closer: Optional[int] = None,
        sirp: Optional[list] = None,
        mirp: Optional[list] = None,
        reliever_hooks: Optional[dict] = None,
    ) -> str:
        """ULMG staff debug tool, not a club-manager tool. Explain why a manager sees this bullpen, including an empty role and why a proposed pen would be refused. Does not change the bullpen. Use only while acting as ULMG staff."""
        owner = require_current_owner()
        try:
            data = await db_sync(
                staff_ops.explain_bullpen, owner,
                abbreviation=abbreviation, season=season, half=half,
                closer=closer, sirp=sirp, mirp=mirp, reliever_hooks=reliever_hooks,
            )
        except staff_ops.StaffError as exc:
            return _dump(_staff_error(exc))
        except manager_ops.ManagerError as exc:
            return _dump(_manager_error(exc))
        return _dump(data)

    @mcp.tool()
    async def staff_explain_computer(
        abbreviation: Optional[str] = None,
        season: Optional[int] = None,
        half: Optional[int] = None,
        bullpen_logic: Optional[str] = None,
        bullpen_rules: Optional[dict] = None,
        pinch_rate: Optional[str] = None,
        defense_rate: Optional[str] = None,
        steal_rate: Optional[str] = None,
        extra_base_rate: Optional[str] = None,
        hold_runner: Optional[str] = None,
    ) -> str:
        """ULMG staff debug tool, not a club-manager tool. Explain why a manager sees these computer settings: bullpen usage, pinch-hitting, defensive substitutions, steals, extra bases, and the hold on first. Does not change them. Use only while acting as ULMG staff."""
        owner = require_current_owner()
        try:
            data = await db_sync(
                staff_ops.explain_computer, owner,
                abbreviation=abbreviation, season=season, half=half,
                bullpen_logic=bullpen_logic, bullpen_rules=bullpen_rules,
                pinch_rate=pinch_rate, defense_rate=defense_rate,
                steal_rate=steal_rate, extra_base_rate=extra_base_rate,
                hold_runner=hold_runner,
            )
        except staff_ops.StaffError as exc:
            return _dump(_staff_error(exc))
        except manager_ops.ManagerError as exc:
            return _dump(_manager_error(exc))
        return _dump(data)

    @mcp.tool()
    async def staff_explain_roster_move(
        abbreviation: Optional[str] = None,
        season: Optional[int] = None,
        half: Optional[int] = None,
        player_up: Optional[int] = None,
        player_down: Optional[int] = None,
        player_id: Optional[int] = None,
        direction: Optional[str] = None,
    ) -> str:
        """ULMG staff debug tool, not a club-manager tool. Explain why a manager can or cannot make a roster move, including the players the Roster page would offer. Does not make the move. Use only while acting as ULMG staff."""
        owner = require_current_owner()
        try:
            data = await db_sync(
                staff_ops.explain_roster_move, owner,
                abbreviation=abbreviation, season=season, half=half,
                player_up=player_up, player_down=player_down,
                player_id=player_id, direction=direction,
            )
        except staff_ops.StaffError as exc:
            return _dump(_staff_error(exc))
        except manager_ops.ManagerError as exc:
            return _dump(_manager_error(exc))
        return _dump(data)

    @mcp.tool()
    async def staff_schedule_job(
        name: str,
        command: str,
        mode: str,
        args: Optional[str] = None,
        cron: Optional[str] = None,
        run_at: Optional[str] = None,
        enabled: Optional[bool] = None,
        max_runtime_minutes: Optional[int] = None,
    ) -> str:
        """ULMG staff tool, not a club-manager tool. Schedule a one-off or recurring management command on the existing scheduler. mode is once or recurring. A one-off needs run_at. A recurring job needs a five-field cron rule in Eastern time. This call does not start the command. Needs a read-write key. Use only while acting as ULMG staff."""
        if not current_token_allows_write():
            return _dump(_READ_ONLY)
        owner = require_current_owner()
        kwargs = {"name": name, "command": command, "mode": mode}
        if args is not None:
            kwargs["args"] = args
        if cron is not None:
            kwargs["cron"] = cron
        if run_at is not None:
            kwargs["run_at"] = run_at
        if enabled is not None:
            kwargs["enabled"] = enabled
        if max_runtime_minutes is not None:
            kwargs["max_runtime_minutes"] = max_runtime_minutes
        try:
            data = await db_sync(job_ops.schedule_job, owner, **kwargs)
        except job_ops.JobError as exc:
            return _dump(_job_error(exc))
        except staff_ops.StaffError as exc:
            return _dump(_staff_error(exc))
        return _dump(data)

    @mcp.tool()
    async def staff_job_status(job_id: Optional[int] = None) -> str:
        """ULMG staff tool, not a club-manager tool. Read scheduled jobs, including which are running and which have finished. Pass job_id for one job. Use only while acting as ULMG staff."""
        owner = require_current_owner()
        kwargs = {}
        if job_id is not None:
            kwargs["job_id"] = job_id
        try:
            data = await db_sync(job_ops.job_status, owner, **kwargs)
        except job_ops.JobError as exc:
            return _dump(_job_error(exc))
        except staff_ops.StaffError as exc:
            return _dump(_staff_error(exc))
        return _dump(data)


def _manager_body(**values) -> dict:
    body = {}
    for key, value in values.items():
        if value is not None:
            body[key] = value
    return body


def _register_remote_manager_tools(mcp: FastMCP) -> None:
    @mcp.tool()
    def get_lineup(
        abbreviation: Optional[str] = None,
        season: Optional[int] = None,
        half: Optional[int] = None,
    ) -> str:
        """Club manager tool. Read a club's lineup cards. Same as the Game tab Lineups page."""
        params = _params(abbreviation=abbreviation, season=season, half=half)
        return _dump(_http_get("/api/mcp/v1/lineup/", params=params))

    @mcp.tool()
    def set_lineup(
        lineup_vs_lhp: Optional[list] = None,
        lineup_vs_rhp: Optional[list] = None,
        abbreviation: Optional[str] = None,
        season: Optional[int] = None,
        half: Optional[int] = None,
        starter_hook: Optional[str] = None,
        pinch_vs_rhp: Optional[list] = None,
        pinch_vs_lhp: Optional[list] = None,
        defensive_replacements: Optional[list] = None,
        clear: Optional[str] = None,
    ) -> str:
        """Club manager tool. Save lineup cards, or clear one. Same as the Game tab Lineups editor. Needs a read-write key."""
        body = _manager_body(
            abbreviation=abbreviation, season=season, half=half,
            lineup_vs_lhp=lineup_vs_lhp, lineup_vs_rhp=lineup_vs_rhp,
            starter_hook=starter_hook, pinch_vs_rhp=pinch_vs_rhp,
            pinch_vs_lhp=pinch_vs_lhp, defensive_replacements=defensive_replacements,
            clear=clear,
        )
        return _dump(_http_json("POST", "/api/mcp/v1/lineup/", body=body))

    @mcp.tool()
    def get_rotation(
        abbreviation: Optional[str] = None,
        season: Optional[int] = None,
        half: Optional[int] = None,
    ) -> str:
        """Club manager tool. Read the rotation. Same as the Game tab Rotation page."""
        return _dump(_http_get("/api/mcp/v1/rotation/", params=_params(
            abbreviation=abbreviation, season=season, half=half,
        )))

    @mcp.tool()
    def set_rotation(
        rotation: list,
        abbreviation: Optional[str] = None,
        season: Optional[int] = None,
        half: Optional[int] = None,
        starter_hooks: Optional[dict] = None,
    ) -> str:
        """Club manager tool. Push the rotation. Same as the Game tab Rotation page. starter_hooks maps a pitcher id to quick, normal, or slow, or to {within, runs, fatigue} for his advanced hook. Needs a read-write key."""
        body = _manager_body(
            abbreviation=abbreviation, season=season, half=half,
            rotation=rotation, starter_hooks=starter_hooks,
        )
        return _dump(_http_json("POST", "/api/mcp/v1/rotation/", body=body))

    @mcp.tool()
    def get_bullpen(
        abbreviation: Optional[str] = None,
        season: Optional[int] = None,
        half: Optional[int] = None,
    ) -> str:
        """Club manager tool. Read the bullpen roles. Same as the Game tab Bullpen page."""
        return _dump(_http_get("/api/mcp/v1/bullpen/", params=_params(
            abbreviation=abbreviation, season=season, half=half,
        )))

    @mcp.tool()
    def set_bullpen(
        abbreviation: Optional[str] = None,
        season: Optional[int] = None,
        half: Optional[int] = None,
        closer: Optional[int] = None,
        sirp: Optional[list] = None,
        mirp: Optional[list] = None,
        reliever_hooks: Optional[dict] = None,
        closer_backups: Optional[list] = None,
    ) -> str:
        """Club manager tool. Save the bullpen roles. Same as the Game tab Bullpen page. closer_backups are pitcher ids used, in order, when the closer has no innings or rest left. reliever_hooks maps a pitcher id to quick, normal, or slow, or to {within, runs, fatigue} for his advanced hook. Needs a read-write key."""
        body = _manager_body(
            abbreviation=abbreviation, season=season, half=half,
            closer=closer, sirp=sirp, mirp=mirp, reliever_hooks=reliever_hooks,
            closer_backups=closer_backups,
        )
        return _dump(_http_json("POST", "/api/mcp/v1/bullpen/", body=body))

    @mcp.tool()
    def get_computer_manager(
        abbreviation: Optional[str] = None,
        season: Optional[int] = None,
        half: Optional[int] = None,
    ) -> str:
        """Club manager tool. Read the computer manager. Same as the Game tab Computer page."""
        return _dump(_http_get("/api/mcp/v1/computer-manager/", params=_params(
            abbreviation=abbreviation, season=season, half=half,
        )))

    @mcp.tool()
    def set_computer_manager(
        abbreviation: Optional[str] = None,
        season: Optional[int] = None,
        half: Optional[int] = None,
        bullpen_logic: Optional[str] = None,
        bullpen_rules: Optional[dict] = None,
        pinch_rate: Optional[str] = None,
        defense_rate: Optional[str] = None,
        steal_rate: Optional[str] = None,
        extra_base_rate: Optional[str] = None,
        hold_runner: Optional[str] = None,
    ) -> str:
        """Club manager tool. Save the computer manager. Same as the Game tab Computer page. Needs a read-write key."""
        body = _manager_body(
            abbreviation=abbreviation, season=season, half=half,
            bullpen_logic=bullpen_logic, bullpen_rules=bullpen_rules,
            pinch_rate=pinch_rate, defense_rate=defense_rate,
            steal_rate=steal_rate, extra_base_rate=extra_base_rate,
            hold_runner=hold_runner,
        )
        return _dump(_http_json("POST", "/api/mcp/v1/computer-manager/", body=body))

    @mcp.tool()
    def get_roster_moves(
        abbreviation: Optional[str] = None,
        season: Optional[int] = None,
        half: Optional[int] = None,
    ) -> str:
        """Club manager tool. Read roster moves. Same as the Game tab Roster page."""
        return _dump(_http_get("/api/mcp/v1/roster-moves/", params=_params(
            abbreviation=abbreviation, season=season, half=half,
        )))

    @mcp.tool()
    def make_roster_move(
        player_up: int,
        player_down: int,
        abbreviation: Optional[str] = None,
    ) -> str:
        """Club manager tool. Make a roster move. Same as the Game tab Roster page. Needs a read-write key."""
        body = _manager_body(
            abbreviation=abbreviation, player_up=player_up, player_down=player_down,
        )
        return _dump(_http_json("POST", "/api/mcp/v1/roster-moves/", body=body))


def _register_remote_staff_tools(mcp: FastMCP) -> None:
    @mcp.tool()
    def staff_explain_lineup(
        abbreviation: Optional[str] = None,
        season: Optional[int] = None,
        half: Optional[int] = None,
        player_id: Optional[int] = None,
        lineup_vs_lhp: Optional[list] = None,
        lineup_vs_rhp: Optional[list] = None,
    ) -> str:
        """ULMG staff debug tool, not a club-manager tool. Explain a lineup the manager is looking at. Does not change it. Use only while acting as ULMG staff."""
        body = _manager_body(
            abbreviation=abbreviation, season=season, half=half, player_id=player_id,
            lineup_vs_lhp=lineup_vs_lhp, lineup_vs_rhp=lineup_vs_rhp,
        )
        return _dump(_http_json("POST", "/api/mcp/v1/staff/lineup/", body=body))

    @mcp.tool()
    def staff_explain_rotation(
        abbreviation: Optional[str] = None,
        season: Optional[int] = None,
        half: Optional[int] = None,
        rotation: Optional[list] = None,
        starter_hooks: Optional[dict] = None,
    ) -> str:
        """ULMG staff debug tool, not a club-manager tool. Explain a rotation the manager is looking at. Does not change it. Use only while acting as ULMG staff."""
        body = _manager_body(
            abbreviation=abbreviation, season=season, half=half,
            rotation=rotation, starter_hooks=starter_hooks,
        )
        return _dump(_http_json("POST", "/api/mcp/v1/staff/rotation/", body=body))

    @mcp.tool()
    def staff_explain_bullpen(
        abbreviation: Optional[str] = None,
        season: Optional[int] = None,
        half: Optional[int] = None,
        closer: Optional[int] = None,
        sirp: Optional[list] = None,
        mirp: Optional[list] = None,
        reliever_hooks: Optional[dict] = None,
    ) -> str:
        """ULMG staff debug tool, not a club-manager tool. Explain a bullpen the manager is looking at. Does not change it. Use only while acting as ULMG staff."""
        body = _manager_body(
            abbreviation=abbreviation, season=season, half=half,
            closer=closer, sirp=sirp, mirp=mirp, reliever_hooks=reliever_hooks,
        )
        return _dump(_http_json("POST", "/api/mcp/v1/staff/bullpen/", body=body))

    @mcp.tool()
    def staff_explain_computer(
        abbreviation: Optional[str] = None,
        season: Optional[int] = None,
        half: Optional[int] = None,
        bullpen_logic: Optional[str] = None,
        bullpen_rules: Optional[dict] = None,
        pinch_rate: Optional[str] = None,
        defense_rate: Optional[str] = None,
        steal_rate: Optional[str] = None,
        extra_base_rate: Optional[str] = None,
        hold_runner: Optional[str] = None,
    ) -> str:
        """ULMG staff debug tool, not a club-manager tool. Explain the computer settings a manager is looking at. Does not change them. Use only while acting as ULMG staff."""
        body = _manager_body(
            abbreviation=abbreviation, season=season, half=half,
            bullpen_logic=bullpen_logic, bullpen_rules=bullpen_rules,
            pinch_rate=pinch_rate, defense_rate=defense_rate,
            steal_rate=steal_rate, extra_base_rate=extra_base_rate,
            hold_runner=hold_runner,
        )
        return _dump(_http_json("POST", "/api/mcp/v1/staff/computer-manager/", body=body))

    @mcp.tool()
    def staff_explain_roster_move(
        abbreviation: Optional[str] = None,
        season: Optional[int] = None,
        half: Optional[int] = None,
        player_up: Optional[int] = None,
        player_down: Optional[int] = None,
        player_id: Optional[int] = None,
        direction: Optional[str] = None,
    ) -> str:
        """ULMG staff debug tool, not a club-manager tool. Explain a roster move a manager is looking at. Does not make it. Use only while acting as ULMG staff."""
        body = _manager_body(
            abbreviation=abbreviation, season=season, half=half,
            player_up=player_up, player_down=player_down,
            player_id=player_id, direction=direction,
        )
        return _dump(_http_json("POST", "/api/mcp/v1/staff/roster-move/", body=body))

    @mcp.tool()
    def staff_schedule_job(
        name: str,
        command: str,
        mode: str,
        args: Optional[str] = None,
        cron: Optional[str] = None,
        run_at: Optional[str] = None,
        enabled: Optional[bool] = None,
        max_runtime_minutes: Optional[int] = None,
    ) -> str:
        """ULMG staff tool, not a club-manager tool. Schedule a one-off or recurring management command on the existing scheduler. mode is once or recurring. A one-off needs run_at. A recurring job needs a five-field cron rule in Eastern time. This call does not start the command. Needs a read-write key. Use only while acting as ULMG staff."""
        body = _manager_body(
            name=name, command=command, mode=mode, args=args, cron=cron,
            run_at=run_at, enabled=enabled, max_runtime_minutes=max_runtime_minutes,
        )
        return _dump(_http_json("POST", "/api/mcp/v1/staff/jobs/", body=body))

    @mcp.tool()
    def staff_job_status(job_id: Optional[int] = None) -> str:
        """ULMG staff tool, not a club-manager tool. Read scheduled jobs, including which are running and which have finished. Pass job_id for one job. Use only while acting as ULMG staff."""
        return _dump(_http_json("POST", "/api/mcp/v1/staff/job-status/", body=_manager_body(job_id=job_id)))


_TRADE_DOC = (
    "ULMG staff tool, not a club-manager tool. File a two-club trade, the same "
    "as the site's trade form. Name each club by abbreviation and list the "
    "player ids and draft pick ids each club SENDS. Every player and pick must "
    "belong to the club sending it, and a pick must be unused. Traded players "
    "come off their old club's roster and protection lists. date is YYYY-MM-DD "
    "and defaults to today. dry_run defaults to true and only previews: show "
    "the preview, then pass dry_run false to file. Needs a read-write key. "
    "Use only while acting as ULMG staff."
)
_UPDATE_PLAYER_DOC = (
    "ULMG staff tool, not a club-manager tool. Edit one player record. changes "
    "is an object of field: value. Fields: name, first_name, last_name, "
    "birthdate (YYYY-MM-DD or null), birthdate_qa, raw_age, level (V/A/B), "
    "position, bats, throws, team (club abbreviation, or null to release "
    "him), school, draft_year, class_year, notes, strat_name, is_prospect, "
    "the roster flags (is_ulmg_reserve, "
    "is_ulmg_35man_roster, is_ulmg_mlb_roster, is_ulmg_aaa_roster, "
    "is_ulmg_protected, cannot_be_protected), and the outside ids and urls "
    "(fg_id, mlbam_id, bref_id, ba_id, bp_id, fantrax_id, baseballcube_id, "
    "perfectgame_id, mlb_dotcom, fg_url, ba_url, bref_url, mlb_dotcom_url). "
    "Setting team does not record a trade. Returns each field's before and "
    "after. dry_run true checks without saving. Needs a read-write key. Use "
    "only while acting as ULMG staff."
)
_UPDATE_TEAM_DOC = (
    "ULMG staff tool, not a club-manager tool. Edit one club record, named by "
    "its abbreviation. changes is an object of field: value. Fields: city, "
    "nickname, abbreviation, division, owner, owner_email, championships (a "
    "list of years). Returns each field's before and after. dry_run true "
    "checks without saving. Needs a read-write key. Use only while acting as "
    "ULMG staff."
)
_MISSING_BIRTHDATE_DOC = (
    "ULMG staff tool, not a club-manager tool. List players with no birthdate, "
    "owned players first, grouped by club. owned_only defaults to true. "
    "Fill one in with staff_update_player. Use only while acting as ULMG staff."
)
_LIST_DUPLICATES_DOC = (
    "ULMG staff tool, not a club-manager tool. List duplicate-player pairs "
    "waiting for review, the same list as the site's duplicates page. Use "
    "only while acting as ULMG staff."
)
_MERGE_DOC = (
    "ULMG staff tool, not a club-manager tool. Merge a duplicate player into "
    "the record to keep, then delete the duplicate. Stat lines, draft picks, "
    "prospect ratings, transactions, wishlist rows, and trade receipts move "
    "to the keeper. If only the duplicate is owned, the keeper takes its club "
    "and roster flags. A birthdate or id the keeper lacks is copied over. "
    "Refused when two different clubs own the pair. The preview lists rows "
    "the merge does not move (left_behind). dry_run defaults to true: show "
    "the preview, then pass dry_run false to merge. Needs a read-write key. "
    "Use only while acting as ULMG staff."
)
_NOT_DUPLICATE_DOC = (
    "ULMG staff tool, not a club-manager tool. Close a pending duplicate pair "
    "as two different players. Needs a read-write key. Use only while acting "
    "as ULMG staff."
)


async def _commissioner_call(fn, /, **kwargs) -> str:
    owner = require_current_owner()
    try:
        data = await db_sync(fn, owner, **kwargs)
    except commissioner_ops.CommissionerError as exc:
        return _dump({"error": exc.message, "status": exc.status})
    return _dump(data)


def _register_local_commissioner_tools(mcp: FastMCP) -> None:
    @mcp.tool(description=_TRADE_DOC)
    async def staff_submit_trade(
        team_a: str,
        team_b: str,
        team_a_players: Optional[list[int]] = None,
        team_a_picks: Optional[list[int]] = None,
        team_b_players: Optional[list[int]] = None,
        team_b_picks: Optional[list[int]] = None,
        date: Optional[str] = None,
        dry_run: bool = True,
    ) -> str:
        if not current_token_allows_write():
            return _dump(_READ_ONLY)
        return await _commissioner_call(
            commissioner_ops.submit_trade,
            team_a=team_a, team_b=team_b,
            team_a_players=team_a_players, team_a_picks=team_a_picks,
            team_b_players=team_b_players, team_b_picks=team_b_picks,
            date=date, dry_run=dry_run,
        )

    @mcp.tool(description=_UPDATE_PLAYER_DOC)
    async def staff_update_player(
        player_id: int, changes: dict[str, Any], dry_run: bool = False
    ) -> str:
        if not current_token_allows_write():
            return _dump(_READ_ONLY)
        return await _commissioner_call(
            commissioner_ops.update_player,
            player_id=player_id, changes=changes, dry_run=dry_run,
        )

    @mcp.tool(description=_UPDATE_TEAM_DOC)
    async def staff_update_team(
        abbreviation: str, changes: dict[str, Any], dry_run: bool = False
    ) -> str:
        if not current_token_allows_write():
            return _dump(_READ_ONLY)
        return await _commissioner_call(
            commissioner_ops.update_team,
            abbreviation=abbreviation, changes=changes, dry_run=dry_run,
        )

    @mcp.tool(description=_MISSING_BIRTHDATE_DOC)
    async def staff_players_missing_birthdate(
        owned_only: bool = True, limit: int = 200
    ) -> str:
        return await _commissioner_call(
            commissioner_ops.players_missing_birthdate,
            owned_only=owned_only, limit=limit,
        )

    @mcp.tool(description=_LIST_DUPLICATES_DOC)
    async def staff_list_duplicates() -> str:
        return await _commissioner_call(commissioner_ops.list_duplicates)

    @mcp.tool(description=_MERGE_DOC)
    async def staff_merge_players(keep_id: int, delete_id: int, dry_run: bool = True) -> str:
        if not current_token_allows_write():
            return _dump(_READ_ONLY)
        return await _commissioner_call(
            commissioner_ops.merge_players,
            keep_id=keep_id, delete_id=delete_id, dry_run=dry_run,
        )

    @mcp.tool(description=_NOT_DUPLICATE_DOC)
    async def staff_mark_not_duplicate(candidate_id: int) -> str:
        if not current_token_allows_write():
            return _dump(_READ_ONLY)
        return await _commissioner_call(
            commissioner_ops.mark_not_duplicate, candidate_id=candidate_id,
        )


def _register_remote_commissioner_tools(mcp: FastMCP) -> None:
    @mcp.tool(description=_TRADE_DOC)
    def staff_submit_trade(
        team_a: str,
        team_b: str,
        team_a_players: Optional[list[int]] = None,
        team_a_picks: Optional[list[int]] = None,
        team_b_players: Optional[list[int]] = None,
        team_b_picks: Optional[list[int]] = None,
        date: Optional[str] = None,
        dry_run: bool = True,
    ) -> str:
        body = _manager_body(
            team_a=team_a, team_b=team_b,
            team_a_players=team_a_players, team_a_picks=team_a_picks,
            team_b_players=team_b_players, team_b_picks=team_b_picks,
            date=date, dry_run=dry_run,
        )
        return _dump(_http_json("POST", "/api/mcp/v1/staff/trades/", body=body))

    @mcp.tool(description=_UPDATE_PLAYER_DOC)
    def staff_update_player(
        player_id: int, changes: dict[str, Any], dry_run: bool = False
    ) -> str:
        body = {"player_id": player_id, "changes": changes, "dry_run": dry_run}
        return _dump(_http_json("POST", "/api/mcp/v1/staff/players/update/", body=body))

    @mcp.tool(description=_UPDATE_TEAM_DOC)
    def staff_update_team(
        abbreviation: str, changes: dict[str, Any], dry_run: bool = False
    ) -> str:
        body = {"abbreviation": abbreviation, "changes": changes, "dry_run": dry_run}
        return _dump(_http_json("POST", "/api/mcp/v1/staff/teams/update/", body=body))

    @mcp.tool(description=_MISSING_BIRTHDATE_DOC)
    def staff_players_missing_birthdate(owned_only: bool = True, limit: int = 200) -> str:
        body = {"owned_only": owned_only, "limit": limit}
        return _dump(_http_json("POST", "/api/mcp/v1/staff/players/missing-birthdates/", body=body))

    @mcp.tool(description=_LIST_DUPLICATES_DOC)
    def staff_list_duplicates() -> str:
        return _dump(_http_json("POST", "/api/mcp/v1/staff/duplicates/", body={}))

    @mcp.tool(description=_MERGE_DOC)
    def staff_merge_players(keep_id: int, delete_id: int, dry_run: bool = True) -> str:
        body = {"keep_id": keep_id, "delete_id": delete_id, "dry_run": dry_run}
        return _dump(_http_json("POST", "/api/mcp/v1/staff/duplicates/merge/", body=body))

    @mcp.tool(description=_NOT_DUPLICATE_DOC)
    def staff_mark_not_duplicate(candidate_id: int) -> str:
        body = {"candidate_id": candidate_id}
        return _dump(_http_json("POST", "/api/mcp/v1/staff/duplicates/not-duplicate/", body=body))
