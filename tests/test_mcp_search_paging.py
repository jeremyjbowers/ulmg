# ABOUTME: Tests that search_players reports the full match count and pages with offset.
# ABOUTME: Covers the stats and player-only paths, the 500-row page cap, and the MCP tool.
import json

from django.contrib.auth.models import User
from django.test import Client, SimpleTestCase, TestCase, override_settings

from ulmg import models
from ulmg.mcp_app import services
from ulmg.mcp_app.tools import build_mcp


def _tool_text(result):
    content = result[0] if isinstance(result, tuple) else result
    block = content[0] if isinstance(content, list) else content
    return json.loads(block.text)


def _stat(player, *, classification="1-mlb", pa=200):
    return models.PlayerStatSeason(
        player=player,
        season=2026,
        classification=classification,
        level="MLB",
        hit_stats={"pa": pa},
        is_career=False,
    )


@override_settings(CURRENT_SEASON=2026, CURRENT_SEASON_TYPE="offseason")
class SearchPlayersPagingTestCase(TestCase):
    def setUp(self):
        self.client = Client()
        user = User.objects.create_user(
            username="page_owner", email="page@example.com", password="x"
        )
        owner = models.Owner.objects.create(
            user=user, name="Page Owner", email="page@example.com"
        )
        self.raw, _ = models.OwnerAPIToken.create_token(owner, label="page")
        team = models.Team.objects.create(
            city="Boston", abbreviation="BOS", nickname="Beans", owner_obj=owner
        )
        # Two stat rows for Amy, so a row offset would skip the wrong player.
        self.amy = models.Player.objects.create(
            name="Amy Aardvark", position="IF", level="B"
        )
        self.ned = models.Player.objects.create(
            name="Ned Below", position="IF", level="B"
        )
        self.bob = models.Player.objects.create(
            name="Bob Baker", position="OF", level="B"
        )
        self.zoe = models.Player.objects.create(
            name="Zoe Zebra", position="OF", level="B"
        )
        self.owned = models.Player.objects.create(
            name="Owen Owner", position="IF", level="B", team=team
        )
        models.PlayerStatSeason.objects.bulk_create(
            [
                _stat(self.amy, classification="1-mlb"),
                _stat(self.amy, classification="2-milb", pa=400),
                _stat(self.ned, pa=10),
                _stat(self.bob),
                _stat(self.zoe),
                _stat(self.owned),
            ]
        )

    def _search(self, **kwargs):
        return services.search_players(level="B", owned=False, **kwargs)

    def test_stats_search_count_is_total_and_offset_pages_unique_players(self):
        kwargs = dict(season=2026, pa_cutoff=100)
        first = self._search(limit=1, offset=0, **kwargs)
        second = self._search(limit=1, offset=1, **kwargs)
        third = self._search(limit=1, offset=2, **kwargs)
        rest = self._search(limit=1, offset=3, **kwargs)
        wide = self._search(limit=1000, **kwargs)

        self.assertEqual(first["count"], 3)
        self.assertEqual([p["name"] for p in first["players"]], ["Amy Aardvark"])
        self.assertEqual(second["count"], 3)
        self.assertEqual([p["name"] for p in second["players"]], ["Bob Baker"])
        self.assertEqual(third["count"], 3)
        self.assertEqual([p["name"] for p in third["players"]], ["Zoe Zebra"])
        self.assertEqual(rest["count"], 3)
        self.assertEqual(rest["players"], [])
        self.assertEqual(wide["count"], 3)
        self.assertEqual(
            [p["name"] for p in wide["players"]],
            ["Amy Aardvark", "Bob Baker", "Zoe Zebra"],
        )

    def test_player_search_count_is_total_and_offset_pages(self):
        # No season or stat cutoff: the player-only path, which still includes Ned.
        page = self._search(limit=2, offset=1)
        self.assertEqual(page["count"], 4)
        self.assertEqual(
            [p["name"] for p in page["players"]], ["Ned Below", "Bob Baker"]
        )
        self.assertEqual(page["season"], None)

    def test_http_search_passes_offset_and_reports_total(self):
        resp = self.client.get(
            "/api/mcp/v1/players/search/",
            data={
                "level": "B",
                "owned": "false",
                "season": 2026,
                "pa_cutoff": 100,
                "limit": 1,
                "offset": 1,
            },
            HTTP_AUTHORIZATION=f"Bearer {self.raw}",
        )
        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertEqual(payload["count"], 3)
        self.assertEqual([p["name"] for p in payload["players"]], ["Bob Baker"])

    async def test_local_mcp_tool_pages_with_offset(self):
        mcp = build_mcp(mode="local")
        payload = _tool_text(
            await mcp.call_tool(
                "search_players",
                {
                    "level": "B",
                    "owned": "false",
                    "season": 2026,
                    "pa_cutoff": 100,
                    "limit": 1,
                    "offset": 2,
                },
            )
        )
        self.assertEqual(payload["count"], 3)
        self.assertEqual([p["name"] for p in payload["players"]], ["Zoe Zebra"])


@override_settings(CURRENT_SEASON=2026, CURRENT_SEASON_TYPE="offseason")
class SearchPlayersPageCapTestCase(TestCase):
    """A requested limit above 500 still returns one page. count is everyone."""

    def setUp(self):
        players = [
            models.Player(
                name=f"Cap {i:04d}",
                first_name="Cap",
                last_name=f"{i:04d}",
                position="IF",
                level="B",
                level_order=0,
                is_owned=False,
            )
            for i in range(501)
        ]
        models.Player.objects.bulk_create(players)
        self.players = list(
            models.Player.objects.filter(name__startswith="Cap ").order_by("last_name")
        )
        self.assertEqual(len(self.players), 501)
        rows = [_stat(player) for player in self.players]
        # A second matching row for the first player must not consume a page slot.
        rows.append(_stat(self.players[0], classification="2-milb", pa=400))
        models.PlayerStatSeason.objects.bulk_create(rows)

    def test_stats_page_stays_capped_while_count_and_offset_reach_the_rest(self):
        common = dict(
            level="B", owned=False, season=2026, pa_cutoff=100, name="Cap "
        )
        wide = services.search_players(limit=1000, **common)
        default = services.search_players(**common)
        tail = services.search_players(limit=10, offset=500, **common)

        self.assertEqual(wide["count"], 501)
        self.assertEqual(len(wide["players"]), 500)
        self.assertEqual(wide["players"][0]["name"], "Cap 0000")
        self.assertEqual(wide["players"][-1]["name"], "Cap 0499")
        self.assertEqual(default["count"], 501)
        self.assertEqual(len(default["players"]), 100)
        self.assertEqual(tail["count"], 501)
        self.assertEqual([p["name"] for p in tail["players"]], ["Cap 0500"])

    def test_player_only_page_stays_capped_while_count_and_offset_reach_the_rest(self):
        common = dict(level="B", owned=False, name="Cap ")
        wide = services.search_players(limit=1000, **common)
        tail = services.search_players(limit=10, offset=500, **common)

        self.assertEqual(wide["count"], 501)
        self.assertEqual(len(wide["players"]), 500)
        self.assertEqual(wide["players"][-1]["name"], "Cap 0499")
        self.assertEqual(tail["count"], 501)
        self.assertEqual([p["name"] for p in tail["players"]], ["Cap 0500"])
        self.assertIsNone(tail["season"])


class SearchPlayersToolSchemaTest(SimpleTestCase):
    async def test_local_and_remote_search_accept_offset(self):
        for mode in ("local", "remote"):
            mcp = build_mcp(mode=mode)
            tool = next(
                item for item in await mcp.list_tools() if item.name == "search_players"
            )
            self.assertIn("offset", tool.inputSchema["properties"])
            self.assertIn("offset", tool.description)
            self.assertIn("count", tool.description)
