# ABOUTME: Owner guide for connecting any MCP client to ULMG over HTTPS.
# ABOUTME: Primary path is URL + Bearer token; stdio bridge is optional fallback.

# ULMG MCP

Agents look up rosters, draft history, trades, draft pools, and wishlists for you.
A read-write key can also follow and unfollow players, set wishlist tiers and notes,
and set the club's lineups, rotation, bullpen, computer manager, and mid-season
roster moves. Managers cannot file trades. The commissioner files them on the
staff server.

The default server is the club-manager tool set. ULMG staff debug tools are a
separate server and are not in that list.

Works with Claude Desktop / Cowork, OpenAI Codex, GitHub Copilot, Cursor, Windsurf,
and any other client that speaks MCP.

## How it works (HTTPS + API key)

Same idea as a normal web API behind SSL:

1. The ULMG website serves the club-manager MCP at **`https://YOUR-HOST/mcp`**
   (Streamable HTTP). Staff debug tools are at **`https://YOUR-HOST/mcp/staff`**.
2. You authenticate with a long-lived **owner API token** in the
   `Authorization: Bearer ulmg_…` header.
3. Your AI client stores the URL + token once; no magic-link cookies, no OAuth dance.

There is also a JSON REST twin under `/api/mcp/v1/…` (same Bearer auth) if you want
to curl or script against the data without MCP.

## Admin: mint a token

```bash
export DJANGO_SETTINGS_MODULE=config.do_app_platform.settings  # or your prod settings
django-admin create_owner_api_token --list-owners
django-admin create_owner_api_token --email OWNER@EMAIL --label "claude cowork"

# Draft prep and Game-tab writes need a read-write key.
django-admin create_owner_api_token --email OWNER@EMAIL --label "draft agent" --scope read_write
```

Copy the `ulmg_…` value and send it privately (1Password / Signal). Revoke anytime in
Django Admin → **Owner API tokens**.

## Owner setup (preferred — remote HTTPS)

In your MCP client config:

```json
{
  "mcpServers": {
    "ulmg": {
      "url": "https://YOUR-ULMG-HOST/mcp",
      "headers": {
        "Authorization": "Bearer ulmg_YOUR_TOKEN_HERE"
      }
    }
  }
}
```

That’s it. No local install required for most clients.

| Client | Where config usually lives |
|--------|----------------------------|
| Claude Desktop / Cowork | Settings → Developer / MCP connectors |
| OpenAI Codex | Codex MCP remote server settings |
| GitHub Copilot | IDE Copilot MCP / agent tools |
| Cursor | Settings → MCP → `mcp.json` |

Exact menus move; look for **remote MCP URL** + **headers** / Authorization.

### Sanity check

```bash
curl -s -H "Authorization: Bearer ulmg_YOUR_TOKEN" \
  https://YOUR-ULMG-HOST/mcp/health | python -m json.tool

curl -s -H "Authorization: Bearer ulmg_YOUR_TOKEN" \
  https://YOUR-ULMG-HOST/api/mcp/v1/season/ | python -m json.tool
```

## Optional: stdio bridge

Only needed if a client cannot do remote HTTPS MCP. Runs a tiny local process that
calls the same JSON API:

```json
{
  "mcpServers": {
    "ulmg": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/ulmg", "ulmg-mcp"],
      "env": {
        "ULMG_API_URL": "https://YOUR-ULMG-HOST",
        "ULMG_API_TOKEN": "ulmg_YOUR_TOKEN_HERE"
      }
    }
  }
}
```

## Tools

Read tools work with any key. The wishlist write tools need `--scope read_write`
(or a read-write key from `/my/api-keys/`). A read-only key is refused.

| Tool | Purpose |
|------|---------|
| `get_season_context` | Season, half, caps, your team |
| `list_teams` | All teams |
| `get_team_roster` | MLB / AAA / AA split + flags |
| `get_roster_compliance` | 30-man, 40-man protect, 75/76, 20 B-floor |
| `search_players` | Filter (level, pos, owned, stats…). `count` is the total number of matches. `limit` returns at most 500; pass `offset` for the next page. Every player includes `projections` (Steamer, OOPSY) when those lines exist. Omit `projection` to search real stats; `steamer` or `oopsy` searches that system's line for `season` |
| `list_draft_picks` | Picks by year / season / type |
| `list_trades` | Structured trade history |
| `list_draft_pool` | Unprotected / available pools |
| `get_my_wishlist` | Your full wishlist: tiers, ranks, notes |
| `get_draft_board` | Your prep board for `open` or `aa`: your picks, the order, tiers, watched |
| `follow_player` | **Write.** Add a player to your wishlist as watched |
| `unfollow_player` | **Write.** Remove a player from your wishlist |
| `set_wishlist_tier` | **Write.** Tier 1–5 (20 players max) or `0` for watched. Optional `rank` |
| `set_wishlist_note` | **Write.** Set the note. Follows the player if you have not yet |
| `list_games` | Sim scores in day order. `status` is `final` (default), `in_progress`, `scheduled` or `all`; filter by `team`, `day_from`, `day_to` |
| `get_box_score` | One game's box score: line score, batting and pitching lines, W/L/S/holds, notes |
| `get_standings` | Sim standings by division with games behind, runs scored and allowed, and the wild-card race |
| `get_team_season` | A club's record, standing, team totals and every final. Omit `abbreviation` for your team |
| `list_sim_stats` | Players' 6-ulmg sim lines. `kind` is `batting` or `pitching`; `sort` any stat key, `order` `desc` or `asc`; `min_pa`, `min_ip` |
| `get_sim_leaders` | Leaders in each counting stat the leaders page shows |
| `get_usage` | PA, starts and innings against each player's caps, for the league or one `team` |
| `get_run_environment` | League scoring from final games against the engine's expected (2-SE bands): runs, hits, HR, BB, SO and 6+ run games per team, the runs distribution, each club's runs per game, steal attempts. Run Environment page |
| `get_lineup` | **Club manager.** Lineup cards, starter hook, pinch hitters, defensive replacements. Game tab Lineups |
| `set_lineup` | **Write.** Save both cards, or `clear` one (`vs_lhp` or `vs_rhp`). Game tab Lineups editor |
| `get_rotation` | **Club manager.** Rotation and each starter's hook. Game tab Rotation |
| `set_rotation` | **Write.** Push the rotation onto the schedule. `rotation` is player ids in order. Game tab Rotation |
| `get_bullpen` | **Club manager.** Closer, SIRP, MIRP. Game tab Bullpen |
| `set_bullpen` | **Write.** Save those roles. Usage stays on the Computer page. Game tab Bullpen |
| `get_computer_manager` | **Club manager.** Bullpen usage, pinch-hitting, defensive substitutions, steals, extra bases. Game tab Computer |
| `set_computer_manager` | **Write.** Save usage and the four rates. A field left out keeps the plan's value. Game tab Computer |
| `get_roster_moves` | **Club manager.** Who can move, why someone cannot, moves left, the log. Game tab Roster |
| `make_roster_move` | **Write.** Call one player up and send one down, for the half that page posts to. Game tab Roster |

`get_draft_board` uses the same eligibility as the draft-prep pages. AA is unowned
B-level players. Offseason Open is unowned V and A. Midseason Open is unowned
players with a card from the prior season. Pass `list_type` of `offseason` or
`midseason` when you want the other board. Players the site's + button followed
land in tier 6, which this board shows under watched, same as a tier of `0`.

The JSON twin of the write tools is `POST /api/mcp/v1/wishlist/follow/`,
`/unfollow/`, `/tier/`, and `/note/` with a JSON body (`player_id`, and `tier`
/ `rank` / `note` when that call needs them). The board is
`GET /api/mcp/v1/draft-board/?draft_type=open`.

The sim-result tools read the same stored record as the standings, results,
leaders and usage pages. Their `season` defaults to the league season, which
turns over on November 1, so pass `season` to read the year before. The JSON
twins are `GET /api/mcp/v1/games/`, `/games/<id>/box-score/`, `/standings/`,
`/team-season/` (your team) or `/teams/<abbr>/season/`, `/sim-stats/`,
`/sim-leaders/` and `/usage/`, with the same arguments as query parameters.

## Club manager (Game tab)

These tools are on the default server, `/mcp`. Each one calls the same save
the Game tab already uses. Omit `abbreviation` to use your own club. Any key
can read any club, same as the public page. A write needs a read-write key,
and only that club's manager or the commissioner can save.

| Tool | Page | What the call does |
|------|------|--------------------|
| `get_lineup` / `set_lineup` | `/teams/<abbr>/plan/<half>/<season>/` and `…/edit/` | Read the cards, or `plans.save_lineups` / `clear_lineup` |
| `get_rotation` / `set_rotation` | `…/rotation/` | Read the order, or `plans.push_rotation` |
| `get_bullpen` / `set_bullpen` | `…/bullpen/` | Read the roles, or `plans.save_bullpen` (roles only) |
| `get_computer_manager` / `set_computer_manager` | `…/computer/` | Read the settings, or `plans.save_manager` |
| `get_roster_moves` / `make_roster_move` | `…/roster/` | Read the board, or `roster_moves.make_move` for the playing half |

JSON twins, same Bearer auth: `GET` and `POST` `/api/mcp/v1/lineup/`,
`/rotation/`, `/bullpen/`, `/computer-manager/`, and `/roster-moves/`.
`GET` reads. `POST` writes and refuses a read-only key.

## ULMG staff debug

These tools are **not** on `/mcp`. Connect a second server at
**`https://YOUR-HOST/mcp/staff`** when you are acting as ULMG staff and an
agent is figuring out why a manager sees a lineup, rotation, bullpen,
computer, or roster problem. A club-manager token is refused. The account
must be staff or a superuser. A read-only key is enough: none of these save.

Each description says it is a ULMG staff debug tool and not a club-manager
tool, so an agent can tell the two modes apart.

| Tool | What it explains |
|------|------------------|
| `staff_explain_lineup` | Why the stored card fails, why a player cannot be filed at a position, and why a proposed card would be refused |
| `staff_explain_rotation` | Gaps on the rotation, and why a proposed order would be refused |
| `staff_explain_bullpen` | An empty role, and why a proposed pen would be refused |
| `staff_explain_computer` | Why the computer settings would be refused |
| `staff_explain_roster_move` | Who the Roster page would offer, and why a proposed move would be refused |

The stdio bridge serves this set instead of the manager set when
`ULMG_MCP_TOOLSET=staff`. JSON twins are `POST` only:
`/api/mcp/v1/staff/lineup/`, `/staff/rotation/`, `/staff/bullpen/`,
`/staff/computer-manager/`, and `/staff/roster-move/`.

Every player object includes a `stats` block when a `PlayerStatSeason` exists:

- `war`, `position_display`, `defense`, `fg_positions`
- `hit` — PA, AVG/OBP/SLG, HR, SB, K%/BB%, wRC+, WAR, **xAVG / xwOBA / xSLG**, …
- `pitch` — IP, ERA, WHIP, K/9, BB/9, FIP, **xFIP / SIERA**, WAR, …
- `xstats` — expected-stat fields collected in one place
- `hit_stats_raw` / `pitch_stats_raw` — full FanGraphs JSON if agents need anything else

`projections` is the Steamer and OOPSY lines for that player (same stat shape, plus `system`). It is present on search, roster, wishlist, draft-pool, and trade payloads. `stats` stays the real line unless `search_players` was called with `projection`.

Naming for agents:

- `on_mlb_30man` — Major League active roster
- `on_40man_protect` — Open Draft protection list (`is_ulmg_35man_roster` in the DB)

## Scheduled jobs

These tools are on the staff server, `/mcp/staff`, with the debug tools. A
club-manager token is refused. The account must be staff or a superuser.
Scheduling needs a read-write key. Reading status works with a read-only key.

`staff_schedule_job` creates a row the existing scheduler runs. It does not
start the command. `bin/run_scheduled_jobs.sh` still runs due jobs. `mode` is
`once` or `recurring`. A one-off needs `run_at`. A recurring job needs a
five-field `cron` rule in Eastern time, the same rule the admin uses.
`staff_job_status` reads running and finished jobs. Pass `job_id` for one job.
A failed job's error text is `The job failed.` The stored log, including a
traceback, stays in the admin and is not sent.

| Tool | What it does |
|------|----------------|
| `staff_schedule_job` | Queue a one-off or recurring management command |
| `staff_job_status` | Read jobs, including a run that is still going and runs that have finished |

The stdio bridge includes them when `ULMG_MCP_TOOLSET=staff`. JSON twins, same
Bearer auth: `POST /api/mcp/v1/staff/jobs/` to schedule and
`POST /api/mcp/v1/staff/job-status/` to read. A schedule body is `name`,
`command`, `mode`, and `run_at` or `cron`, plus optional `args`, `enabled`,
and `max_runtime_minutes`.

## Commissioner tools

These tools are on the staff server, `/mcp/staff`. A club-manager token is
refused. The account must be staff or a superuser. Every write needs a
read-write key.

A trade and a merge are previews unless `dry_run` is `false`. The preview
lists exactly what moves, so an agent can show it before filing. A record edit
saves unless `dry_run` is `true`, and returns each field's before and after.

| Tool | What it does |
|------|----------------|
| `staff_submit_trade` | File a two-club trade, the same as the trade form. Each side lists the player and pick ids it sends. Players and picks must belong to the sender. A used pick is refused. |
| `staff_update_player` | Edit a player record: birthdate, name, level, position, hands, club, roster flags, outside ids. Setting `team` does not record a trade. |
| `staff_update_team` | Edit a club record: city, nickname, abbreviation, division, owner name and email, championships |
| `staff_players_missing_birthdate` | Players with no birthdate, owned players first |
| `staff_list_duplicates` | Duplicate pairs waiting for review, as on `/special/duplicates/` |
| `staff_merge_players` | Fold the duplicate into the keeper and delete it. The keeper takes the duplicate's club when only the duplicate is owned, and any birthdate or id it lacks. Refused when two clubs own the pair. |
| `staff_mark_not_duplicate` | Close a pending pair as two different players |

JSON twins, `POST` only, same Bearer auth: `/api/mcp/v1/staff/trades/`,
`/staff/players/update/`, `/staff/teams/update/`,
`/staff/players/missing-birthdates/`, `/staff/duplicates/`,
`/staff/duplicates/merge/`, and `/staff/duplicates/not-duplicate/`.

## Deploy note (commissioner)

`/mcp` is ASGI (uvicorn). The JSON API under `/api/mcp/v1/` also works on plain WSGI,
but remote MCP clients need the ASGI app:

```bash
uvicorn config.do_app_platform.asgi:application --host 0.0.0.0 --port 8080
```

Point DigitalOcean App Platform (or your reverse proxy) at that ASGI entry so
`https://YOUR-HOST/mcp` hits the composed Django + MCP application.
