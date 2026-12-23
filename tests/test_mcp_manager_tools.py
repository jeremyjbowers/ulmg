# ABOUTME: Tests for club-manager MCP tools and the separate ULMG staff debug set.
# ABOUTME: Manager tools are the default. Staff tools stay off that list and do not save.
import json
from unittest.mock import patch

from asgiref.sync import sync_to_async
from django.contrib.auth.models import User
from django.test import Client, SimpleTestCase, TestCase, override_settings
from httpx import ASGITransport, AsyncClient

from tests.plan_fixtures import SEASON, Roster, create_hitter
from ulmg import cards, models, plans
from ulmg.mcp_app import manager as manager_ops
from ulmg.mcp_app import staff as staff_ops
from ulmg.mcp_app.context import (
    reset_current_owner,
    reset_current_token,
    set_current_owner,
    set_current_token,
)
from ulmg.mcp_app.http_app import create_site_asgi_application
from ulmg.mcp_app.tools import build_mcp


MANAGER_TOOLS = {
    "get_lineup",
    "set_lineup",
    "get_rotation",
    "set_rotation",
    "get_bullpen",
    "set_bullpen",
    "get_computer_manager",
    "set_computer_manager",
    "get_roster_moves",
    "make_roster_move",
}
STAFF_TOOLS = {
    "staff_explain_lineup",
    "staff_explain_rotation",
    "staff_explain_bullpen",
    "staff_explain_computer",
    "staff_explain_roster_move",
    "staff_schedule_job",
    "staff_job_status",
    "staff_submit_trade",
    "staff_update_player",
    "staff_update_team",
    "staff_players_missing_birthdate",
    "staff_list_duplicates",
    "staff_merge_players",
    "staff_mark_not_duplicate",
}

_MCP_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
}


def _entries(lineup):
    return [
        {"order": entry["order"], "player_id": entry["player"].id, "position": entry["position"]}
        for entry in lineup
    ]


def _tool_text(result):
    content = result[0] if isinstance(result, tuple) else result
    block = content[0] if isinstance(content, list) else content
    return json.loads(block.text)


async def _call(mcp, owner, token, name, arguments):
    owner_token = set_current_owner(owner)
    api_token = set_current_token(token)
    try:
        return _tool_text(await mcp.call_tool(name, arguments))
    finally:
        reset_current_token(api_token)
        reset_current_owner(owner_token)


async def _not_mcp(scope, receive, send):
    await send({"type": "http.response.start", "status": 404, "headers": []})
    await send({"type": "http.response.body", "body": b""})


def _listed(response):
    return {tool["name"]: tool["description"] for tool in response.json()["result"]["tools"]}


class ToolsetSplitTest(SimpleTestCase):
    """The default server is a club manager. Staff debug tools are a second server."""

    async def test_the_default_tool_set_is_the_club_manager(self):
        mcp = build_mcp()
        tools = {tool.name: tool.description for tool in await mcp.list_tools()}
        self.assertTrue(MANAGER_TOOLS <= set(tools))
        self.assertTrue(STAFF_TOOLS.isdisjoint(tools))
        for name in MANAGER_TOOLS:
            self.assertIn("Club manager tool", tools[name])
            self.assertNotIn("ULMG staff", tools[name])
        self.assertIn("club manager", (mcp.instructions or "").lower())
        self.assertIn("staff", (mcp.instructions or "").lower())

    async def test_the_staff_tool_set_is_not_the_manager_set(self):
        mcp = build_mcp(toolset="staff")
        tools = {tool.name: tool.description for tool in await mcp.list_tools()}
        self.assertTrue(STAFF_TOOLS <= set(tools))
        self.assertTrue(MANAGER_TOOLS.isdisjoint(tools))
        for name in STAFF_TOOLS:
            self.assertIn("ULMG staff", tools[name])
            self.assertIn("not a club-manager tool", tools[name])
        self.assertIn("ULMG staff", mcp.instructions or "")
        self.assertIn("not a club manager", (mcp.instructions or "").lower())

    def test_remote_modes_keep_the_same_split(self):
        import asyncio

        manager = asyncio.run(build_mcp(mode="remote").list_tools())
        staff = asyncio.run(build_mcp(mode="remote", toolset="staff").list_tools())
        manager_names = {tool.name for tool in manager}
        staff_names = {tool.name for tool in staff}
        self.assertTrue(MANAGER_TOOLS <= manager_names)
        self.assertTrue(STAFF_TOOLS.isdisjoint(manager_names))
        self.assertTrue(STAFF_TOOLS <= staff_names)
        self.assertTrue(MANAGER_TOOLS.isdisjoint(staff_names))


def _owner(username, team=None, *, staff=False, commissioner=False):
    user = User.objects.create_user(username, f"{username}@example.com", "password")
    if commissioner:
        user.is_superuser = True
        user.is_staff = True
        user.save()
    elif staff:
        user.is_staff = True
        user.save()
    owner = models.Owner.objects.create(user=user, name=username, email=user.email)
    if team is not None:
        team.owner_obj = owner
        team.save()
    return owner


@override_settings(CURRENT_SEASON=SEASON, CURRENT_SEASON_TYPE="midseason", TEAM_SEASON_HALF="1h")
class ManagerGameToolsTest(TestCase):
    """Inspect and set the Game tab the way those pages already do."""

    @classmethod
    def setUpTestData(cls):
        cls.atl = models.Team.objects.create(
            city="Atlanta", abbreviation="ATL", nickname="Club", division="Rickey"
        )
        cls.car = models.Team.objects.create(
            city="Carolina", abbreviation="CAR", nickname="Other", division="Rickey"
        )
        cls.roster = Roster(cls.atl)
        cls.owner = _owner("atl", cls.atl)
        cls.other = _owner("car", cls.car)
        cls.commissioner = _owner("commish", commissioner=True)
        cls.staff = _owner("staff", staff=True)
        cls.read_raw, cls.read_token = models.OwnerAPIToken.create_token(cls.owner, label="read")
        cls.write_raw, cls.write_token = models.OwnerAPIToken.create_token(
            cls.owner, label="write", scope=models.OwnerAPIToken.SCOPE_READ_WRITE
        )
        cls.other_raw, cls.other_token = models.OwnerAPIToken.create_token(
            cls.other, label="other", scope=models.OwnerAPIToken.SCOPE_READ_WRITE
        )
        cls.commish_raw, cls.commish_token = models.OwnerAPIToken.create_token(
            cls.commissioner, label="commish", scope=models.OwnerAPIToken.SCOPE_READ_WRITE
        )
        cls.staff_raw, cls.staff_token = models.OwnerAPIToken.create_token(cls.staff, label="staff")
        cls.aaa = create_hitter(cls.atl, "ATL Callup", roster=False)
        cls.aaa.is_ulmg_aaa_roster = True
        cls.aaa.save()

    def setUp(self):
        self.client = Client()
        self.mcp = build_mcp()
        self.staff_mcp = build_mcp(toolset="staff")

    def _auth(self, raw):
        return {"HTTP_AUTHORIZATION": f"Bearer {raw}"}

    def _plan(self):
        return models.HalfPlan.objects.get(team=self.atl, season=SEASON, half=1)

    def test_any_key_reads_a_filed_lineup_and_the_page_it_comes_from(self):
        self.roster.file()
        payload = manager_ops.get_lineup(self.other, abbreviation="ATL", season=SEASON, half=1)
        self.assertEqual(payload["page"], f"/teams/atl/plan/1/{SEASON}/")
        self.assertEqual(payload["edit_page"], f"/teams/atl/plan/1/{SEASON}/edit/")
        self.assertEqual(len(payload["lineup_vs_lhp"]), 9)
        self.assertEqual(payload["lineup_vs_lhp"][0]["player"]["name"], "ATL Catcher")
        self.assertEqual(payload["lineup_vs_lhp"][0]["position"], "C")
        self.assertFalse(payload["can_edit"])
        own = manager_ops.get_lineup(self.owner, season=SEASON, half=1)
        self.assertTrue(own["can_edit"])
        self.assertEqual(own["team"]["abbreviation"], "ATL")

    def test_the_manager_saves_the_lineup_the_editor_saves(self):
        lineup = _entries(self.roster.lineup())
        pinch = [self.roster.bench[0].id]
        payload = manager_ops.set_lineup(
            self.owner,
            season=SEASON,
            half=1,
            lineup_vs_lhp=lineup,
            lineup_vs_rhp=lineup,
            starter_hook="quick",
            pinch_vs_rhp=pinch,
            pinch_vs_lhp=[],
            defensive_replacements=[self.roster.bench[1].id],
        )
        plan = self._plan()
        self.assertEqual(plan.lineup_vs_lhp[0]["player"], self.roster.catcher.id)
        self.assertEqual(plan.starter_hook, "quick")
        self.assertEqual(plan.pinch_vs_rhp, pinch)
        self.assertEqual(plan.defensive_replacements, [self.roster.bench[1].id])
        self.assertTrue(payload["saved"])
        self.assertEqual(payload["page"], f"/teams/atl/plan/1/{SEASON}/")

    def test_clearing_one_card_leaves_the_other(self):
        self.roster.file()
        payload = manager_ops.set_lineup(self.owner, season=SEASON, half=1, clear="vs_lhp")
        plan = self._plan()
        self.assertEqual(plan.lineup_vs_lhp, [])
        self.assertEqual(len(plan.lineup_vs_rhp), 9)
        self.assertEqual(payload["lineup_vs_lhp"], [])

    def test_a_short_lineup_is_the_editors_error_and_is_not_saved(self):
        with self.assertRaises(plans.PlanError) as caught:
            plans.save_lineups(
                models.HalfPlan(team=self.atl, season=SEASON, half=1),
                lineup_vs_lhp=[],
                lineup_vs_rhp=self.roster.lineup(),
            )
        with self.assertRaises(manager_ops.ManagerError) as refused:
            manager_ops.set_lineup(
                self.owner,
                season=SEASON,
                half=1,
                lineup_vs_lhp=[],
                lineup_vs_rhp=_entries(self.roster.lineup()),
            )
        self.assertEqual(refused.exception.errors, caught.exception.errors)
        self.assertFalse(models.HalfPlan.objects.filter(team=self.atl).exists())

    def test_another_manager_and_a_read_only_key_cannot_save(self):
        lineup = _entries(self.roster.lineup())
        with self.assertRaises(manager_ops.ManagerError) as refused:
            manager_ops.set_lineup(
                self.other, abbreviation="ATL", season=SEASON, half=1,
                lineup_vs_lhp=lineup, lineup_vs_rhp=lineup,
            )
        self.assertEqual(refused.exception.status, 403)
        self.assertIn("owner and the commissioner", refused.exception.message)

    async def test_the_tool_refuses_a_read_only_key_and_accepts_the_commissioner(self):
        lineup = _entries(self.roster.lineup())
        arguments = {
            "abbreviation": "ATL",
            "season": SEASON,
            "half": 1,
            "lineup_vs_lhp": lineup,
            "lineup_vs_rhp": lineup,
        }
        refused = await _call(self.mcp, self.owner, self.read_token, "set_lineup", arguments)
        self.assertEqual(refused["status"], 403)
        self.assertIn("read-only", refused["detail"])
        saved = await _call(self.mcp, self.commissioner, self.commish_token, "set_lineup", arguments)
        self.assertTrue(saved["saved"])
        plan = await sync_to_async(self._plan)()
        self.assertEqual(len(plan.lineup_vs_rhp), 9)

    def test_rotation_bullpen_and_computer_follow_their_pages(self):
        ids = [pitcher.id for pitcher in self.roster.starters[:2]]
        pushed = manager_ops.set_rotation(
            self.owner, season=SEASON, half=1, rotation=ids,
            starter_hooks={str(ids[0]): "slow"},
        )
        plan = self._plan()
        self.assertEqual(plan.rotation, ids)
        self.assertEqual(plan.starter_hooks[str(ids[0])], "slow")
        self.assertEqual(pushed["page"], f"/teams/atl/plan/1/{SEASON}/rotation/")
        self.assertEqual(pushed["schedule_page"], f"/teams/atl/schedule/{SEASON}/")

        manager_ops.set_computer(
            self.owner, season=SEASON, half=1, bullpen_logic="leverage", steal_rate="much_more",
            hold_runner="behind",
        )
        bullpen = manager_ops.set_bullpen(
            self.owner,
            season=SEASON,
            half=1,
            closer=self.roster.relievers[0].id,
            sirp=[self.roster.relievers[1].id],
            mirp=[self.roster.swingman.id],
        )
        plan.refresh_from_db()
        self.assertEqual(plan.closer_id, self.roster.relievers[0].id)
        self.assertEqual(plan.sirp, [self.roster.relievers[1].id])
        self.assertEqual(plan.mirp, [self.roster.swingman.id])
        self.assertEqual(plan.bullpen_logic, "leverage")
        self.assertEqual(plan.steal_rate, "much_more")
        self.assertEqual(bullpen["page"], f"/teams/atl/plan/1/{SEASON}/bullpen/")
        computer = manager_ops.get_computer(self.other, abbreviation="atl", season=SEASON, half=1)
        self.assertEqual(computer["page"], f"/teams/atl/plan/1/{SEASON}/computer/")
        self.assertEqual(computer["bullpen_logic"], "leverage")
        self.assertEqual(computer["steal_rate"]["value"], "much_more")
        self.assertEqual(plan.hold_runner, "behind")
        self.assertEqual(computer["hold_runner"]["value"], "behind")
        self.assertIn("behind", computer["hold_runner"]["note"])
        self.assertFalse(computer["can_edit"])

        with self.assertRaises(manager_ops.ManagerError) as refused:
            manager_ops.set_rotation(
                self.owner, season=SEASON, half=1, rotation=[self.roster.catcher.id],
            )
        self.assertIn("not a pitcher", refused.exception.message)
        plan.refresh_from_db()
        self.assertEqual(plan.rotation, ids)

    def test_the_rotation_shows_each_starters_platoon_gap_and_reverse_flag(self):
        reverse, normal, uncarded = self.roster.starters[:3]
        league = dict(
            k=0.22, bb=0.08, hbp=0.01, single=0.14, double=0.045, triple=0.004, hr=0.03, bip_out=0.471
        )
        models.LeaguePlatoonLine.objects.create(
            season=SEASON - 1, cells={cell: dict(league, pa=5000) for cell in cards.PLATOON_CELLS}
        )
        card = models.Card.objects.get(player=reverse, season=SEASON - 1)
        tough = dict(card.pitcher_rates, h=0.14, hr=0.015)
        if reverse.throws == "L":
            card.pitcher_rates_vs_lhh, card.pitcher_rates_vs_rhh = dict(card.pitcher_rates), tough
        else:
            card.pitcher_rates_vs_lhh, card.pitcher_rates_vs_rhh = tough, dict(card.pitcher_rates)
        card.save()
        card = models.Card.objects.get(player=normal, season=SEASON - 1)
        card.pitcher_rates_vs_lhh = dict(card.pitcher_rates)
        card.pitcher_rates_vs_rhh = dict(card.pitcher_rates)
        card.save()
        models.Card.objects.filter(player=uncarded).delete()
        manager_ops.set_rotation(self.owner, season=SEASON, half=1, rotation=[reverse.id, normal.id, uncarded.id])

        rotation = manager_ops.get_rotation(self.owner, season=SEASON, half=1)["rotation"]
        shown = {starter["id"]: starter for starter in rotation}
        self.assertTrue(shown[reverse.id]["plays_reverse"])
        self.assertLess(shown[reverse.id]["platoon_gap"], -10)
        self.assertIsInstance(shown[reverse.id]["platoon_gap"], int)
        self.assertFalse(shown[normal.id]["plays_reverse"])
        self.assertEqual(shown[normal.id]["platoon_gap"], 0)
        self.assertFalse(shown[uncarded.id]["plays_reverse"])
        self.assertIsNone(shown[uncarded.id]["platoon_gap"])

    def test_the_bullpen_tools_save_backup_closers_and_read_the_innings(self):
        backup = self.roster.relievers[1]
        manager_ops.set_rotation(self.owner, season=SEASON, half=1, rotation=[p.id for p in self.roster.starters])
        saved = manager_ops.set_bullpen(
            self.owner, season=SEASON, half=1, closer=self.roster.relievers[0].id,
            closer_backups=[backup.id], sirp=[], mirp=[self.roster.swingman.id],
        )
        self.assertEqual([p["id"] for p in saved["closer_backups"]], [backup.id])
        innings = saved["innings"]
        self.assertEqual(innings["usage"], "traditional")
        self.assertEqual([g["group"] for g in innings["groups"]], ["closer", "sirp", "mirp"])
        self.assertEqual([arm["id"] for arm in innings["groups"][0]["arms"]], [self.roster.relievers[0].id, backup.id])
        self.assertIn("short", innings)
        kept = manager_ops.set_bullpen(
            self.owner, season=SEASON, half=1, closer=self.roster.relievers[0].id, sirp=[], mirp=[],
        )
        self.assertEqual([p["id"] for p in kept["closer_backups"]], [backup.id])

    def test_a_roster_move_is_the_roster_tabs_pair(self):
        before = manager_ops.get_roster_moves(self.other, abbreviation="ATL", season=SEASON, half=1)
        self.assertEqual(before["page"], f"/teams/atl/plan/1/{SEASON}/roster/")
        self.assertEqual(before["moves_left"], 10)
        self.assertFalse(before["can_edit"])
        down = next(row for row in before["mlb"] if row["player"]["id"] == self.roster.bench[0].id)
        up = next(row for row in before["aaa"] if row["player"]["id"] == self.aaa.id)
        self.assertIsNone(down["reason"])
        self.assertIsNone(up["reason"])

        made = manager_ops.make_roster_move(
            self.owner, player_up=self.aaa.id, player_down=self.roster.bench[0].id,
        )
        self.aaa.refresh_from_db()
        self.roster.bench[0].refresh_from_db()
        self.assertTrue(self.aaa.is_ulmg_mlb_roster)
        self.assertFalse(self.roster.bench[0].is_ulmg_mlb_roster)
        self.assertEqual(made["moves_left"], 9)
        self.assertEqual(made["move"]["player_up"]["id"], self.aaa.id)

        with self.assertRaises(manager_ops.ManagerError) as refused:
            manager_ops.make_roster_move(
                self.other, abbreviation="ATL",
                player_up=self.roster.bench[1].id, player_down=self.aaa.id,
            )
        self.assertEqual(refused.exception.status, 403)

    def test_json_reads_are_public_to_any_key_and_writes_keep_the_page_rules(self):
        self.roster.file()
        auth = self._auth(self.other_raw)
        with self.assertLogs("django.request", "WARNING"):
            missing = self.client.get("/api/mcp/v1/lineup/", data={"season": SEASON, "half": 1})
        self.assertEqual(missing.status_code, 401)
        read = self.client.get(
            "/api/mcp/v1/lineup/",
            data={"abbreviation": "ATL", "season": SEASON, "half": 1},
            **auth,
        )
        self.assertEqual(read.status_code, 200)
        self.assertEqual(read.json()["lineup_vs_rhp"][0]["position"], "C")

        body = {
            "abbreviation": "ATL",
            "season": SEASON,
            "half": 1,
            "rotation": [pitcher.id for pitcher in self.roster.starters[:1]],
        }
        with self.assertLogs("django.request", "WARNING"):
            forbidden = self.client.post(
                "/api/mcp/v1/rotation/",
                data=json.dumps(body),
                content_type="application/json",
                **self._auth(self.read_raw),
            )
            refused = self.client.post(
                "/api/mcp/v1/rotation/",
                data=json.dumps(body),
                content_type="application/json",
                **auth,
            )
        self.assertEqual(forbidden.status_code, 403)
        self.assertEqual(refused.status_code, 403)
        saved = self.client.post(
            "/api/mcp/v1/rotation/",
            data=json.dumps(body),
            content_type="application/json",
            **self._auth(self.write_raw),
        )
        self.assertEqual(saved.status_code, 200, saved.content)
        self.assertEqual(self._plan().rotation, body["rotation"])

    def test_staff_explains_a_refused_lineup_without_saving_it(self):
        filed = self.roster.lineup()
        self.roster.file(lineup_vs_lhp=filed, lineup_vs_rhp=filed)
        stored = list(self._plan().lineup_vs_lhp)
        explained = staff_ops.explain_lineup(
            self.staff,
            abbreviation="ATL",
            season=SEASON,
            half=1,
            player_id=self.roster.catcher.id,
            lineup_vs_lhp=[],
            lineup_vs_rhp=_entries(filed),
        )
        self.assertEqual(explained["role"], "ulmg_staff")
        self.assertTrue(explained["changes_nothing"])
        self.assertIn("a lineup needs nine batters", " ".join(explained["proposal_problems"]))
        card = models.Card.objects.get(player=self.roster.catcher, season=SEASON - 1)
        reason = cards.cannot_play(
            self.roster.catcher,
            "SS",
            card.defense,
            cards.playing_primary(card, self.roster.catcher),
            SEASON,
        )
        short = next(row for row in explained["player"]["positions"] if row["position"] == "SS")
        self.assertEqual(short["reason"], reason)
        self.assertEqual(list(self._plan().lineup_vs_lhp), stored)

        with self.assertRaises(staff_ops.StaffError) as refused:
            staff_ops.explain_lineup(self.owner, abbreviation="ATL", season=SEASON, half=1)
        self.assertEqual(refused.exception.status, 403)
        self.assertIn("ULMG staff", refused.exception.message)

    async def test_a_manager_key_cannot_call_a_staff_tool(self):
        refused = await _call(
            self.staff_mcp, self.owner, self.write_token, "staff_explain_rotation",
            {"abbreviation": "ATL", "season": SEASON, "half": 1},
        )
        self.assertEqual(refused["status"], 403)
        self.assertIn("ULMG staff", refused["error"])
        explained = await _call(
            self.staff_mcp, self.staff, self.staff_token, "staff_explain_bullpen",
            {"abbreviation": "ATL", "season": SEASON, "half": 1},
        )
        self.assertEqual(explained["role"], "ulmg_staff")
        self.assertIn("No closer", " ".join(explained["gaps"]))

    def test_the_staff_json_api_is_staff_only(self):
        body = {"abbreviation": "ATL", "season": SEASON, "half": 1, "player_up": self.aaa.id}
        with self.assertLogs("django.request", "WARNING"):
            refused = self.client.post(
                "/api/mcp/v1/staff/roster-move/",
                data=json.dumps(body),
                content_type="application/json",
                **self._auth(self.write_raw),
            )
        self.assertEqual(refused.status_code, 403)
        self.assertIn("ULMG staff", refused.json()["error"])
        explained = self.client.post(
            "/api/mcp/v1/staff/roster-move/",
            data=json.dumps({**body, "player_down": self.roster.bench[0].id}),
            content_type="application/json",
            **self._auth(self.staff_raw),
        )
        self.assertEqual(explained.status_code, 200, explained.content)
        self.assertIsNone(explained.json()["proposal_error"])
        self.assertFalse(models.RosterMove.objects.exists())

    def test_an_unexpected_exception_stays_out_of_the_response(self):
        secret = "vault-token-not-for-the-client"
        boom = RuntimeError(secret)
        self.client.raise_request_exception = False

        def refused(response):
            self.assertGreaterEqual(response.status_code, 400)
            self.assertNotEqual(response.status_code, 200)
            body = response.content.decode()
            self.assertNotIn(secret, body)
            self.assertNotIn("RuntimeError", body)
            self.assertNotIn("Traceback", body)
            self.assertEqual(response.json()["error"], "Something went wrong")

        with patch.object(manager_ops, "get_lineup", side_effect=boom):
            with self.assertLogs("ulmg.mcp_app.views", "ERROR") as logged, self.assertLogs(
                "django.request", "ERROR"
            ):
                manager = self.client.get(
                    "/api/mcp/v1/lineup/", **self._auth(self.read_raw)
                )
        refused(manager)
        self.assertIn(secret, "\n".join(logged.output))

        with patch.object(staff_ops, "explain_lineup", side_effect=boom):
            with self.assertLogs("ulmg.mcp_app.views", "ERROR") as logged, self.assertLogs(
                "django.request", "ERROR"
            ):
                staff = self.client.post(
                    "/api/mcp/v1/staff/lineup/",
                    data=json.dumps({"abbreviation": "ATL"}),
                    content_type="application/json",
                    **self._auth(self.staff_raw),
                )
        refused(staff)
        self.assertIn(secret, "\n".join(logged.output))


@override_settings(
    CURRENT_SEASON=SEASON,
    CURRENT_SEASON_TYPE="midseason",
    TEAM_SEASON_HALF="1h",
    ALLOWED_HOSTS=["*"],
)
class ManagerMCPHttpTest(TestCase):
    """The default /mcp list is the manager. /mcp/staff is the other mode."""

    @classmethod
    def setUpTestData(cls):
        cls.atl = models.Team.objects.create(
            city="Atlanta", abbreviation="ATL", nickname="Club", division="Rickey"
        )
        cls.roster = Roster(cls.atl)
        cls.owner = _owner("http-atl", cls.atl)
        cls.staff = _owner("http-staff", staff=True)
        cls.write_raw, _ = models.OwnerAPIToken.create_token(
            cls.owner, label="write", scope=models.OwnerAPIToken.SCOPE_READ_WRITE
        )
        cls.staff_raw, _ = models.OwnerAPIToken.create_token(cls.staff, label="staff")

    def setUp(self):
        self.app = create_site_asgi_application(_not_mcp)

    async def _post(self, client, path, token, payload):
        headers = {**_MCP_HEADERS, "Authorization": f"Bearer {token}"}
        return await client.post(path, headers=headers, json=payload)

    async def test_tools_list_follows_the_connection(self):
        listed = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/list",
            "params": {},
        }
        with self.assertLogs("mcp.server", "INFO"), self.assertLogs("httpx", "INFO"):
            async with self.app.router.lifespan_context(self.app):
                async with AsyncClient(
                    transport=ASGITransport(app=self.app), base_url="http://test"
                ) as client:
                    manager = await self._post(client, "/mcp", self.write_raw, listed)
                    staff = await self._post(client, "/mcp/staff", self.staff_raw, listed)
                    refused = await self._post(client, "/mcp/staff", self.write_raw, listed)
        self.assertEqual(manager.status_code, 200, manager.text)
        manager_names = {tool["name"] for tool in manager.json()["result"]["tools"]}
        self.assertTrue(MANAGER_TOOLS <= manager_names)
        self.assertTrue(STAFF_TOOLS.isdisjoint(manager_names))
        self.assertEqual(staff.status_code, 200, staff.text)
        staff_names = {tool["name"] for tool in staff.json()["result"]["tools"]}
        self.assertTrue(STAFF_TOOLS <= staff_names)
        self.assertTrue(MANAGER_TOOLS.isdisjoint(staff_names))
        self.assertEqual(refused.status_code, 403)
        self.assertIn("ULMG staff", refused.text)

    async def test_https_set_lineup_saves_the_card(self):
        lineup = _entries(self.roster.lineup())
        call = {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "set_lineup",
                "arguments": {
                    "season": SEASON,
                    "half": 1,
                    "lineup_vs_lhp": lineup,
                    "lineup_vs_rhp": lineup,
                },
            },
        }
        with self.assertLogs("mcp.server", "INFO"), self.assertLogs("httpx", "INFO"):
            async with self.app.router.lifespan_context(self.app):
                async with AsyncClient(
                    transport=ASGITransport(app=self.app), base_url="http://test"
                ) as client:
                    response = await self._post(client, "/mcp", self.write_raw, call)
        self.assertEqual(response.status_code, 200, response.text)
        payload = json.loads(response.json()["result"]["content"][0]["text"])
        self.assertTrue(payload["saved"])
        plan = await sync_to_async(
            models.HalfPlan.objects.get
        )(team=self.atl, season=SEASON, half=1)
        self.assertEqual(plan.lineup_vs_lhp[0]["position"], "C")
