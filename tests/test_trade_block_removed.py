# ABOUTME: Tests that the league trade block is turned off everywhere a manager could reach it.
# ABOUTME: The Player field stays in the database; its pages, API route, MCP tool and labels are gone.
import asyncio

from django.contrib.auth.models import User
from django.test import Client, TestCase, override_settings
from django.urls import Resolver404, resolve

from ulmg import models
from ulmg.mcp_app import commissioner, serializers, services
from ulmg.mcp_app.tools import build_mcp
from ulmg.trade_builder import trade_builder_assets


@override_settings(CURRENT_SEASON=2026, CURRENT_SEASON_TYPE="offseason")
class TradeBlockRemovedTestCase(TestCase):
    def setUp(self):
        self.client = Client()
        self.user = User.objects.create_user(username="owner", password="x")
        self.client.force_login(self.user)
        self.owner = models.Owner.objects.create(user=self.user, name="Owner")
        self.team = models.Team.objects.create(
            city="Boston", abbreviation="BOS", nickname="Beans", owner_obj=self.owner
        )
        self.player = models.Player.objects.create(
            name="Block Guy",
            position="IF",
            level="V",
            team=self.team,
            is_owned=True,
            is_ulmg_trade_block=True,
        )

    def test_site_page_is_gone(self):
        with self.assertRaises(Resolver404):
            resolve("/players/trade-block/")

    def test_api_route_is_gone(self):
        with self.assertRaises(Resolver404):
            resolve("/api/mcp/v1/trade-block/")

    def test_mcp_tool_is_gone_in_both_modes(self):
        for mode in ("local", "remote"):
            tools = {tool.name for tool in asyncio.run(build_mcp(mode=mode).list_tools())}
            self.assertNotIn("list_trade_block", tools, mode)
            self.assertIn("list_trades", tools, mode)

    def test_search_players_has_no_trade_block_filter(self):
        tools = {tool.name: tool for tool in asyncio.run(build_mcp().list_tools())}
        self.assertNotIn("trade_block", tools["search_players"].inputSchema["properties"])
        with self.assertRaises(TypeError):
            services.search_players(trade_block="true")

    def test_player_payload_has_no_trade_block_flag(self):
        self.assertNotIn("is_trade_block", serializers.player_brief(self.player))

    def test_trade_builder_label_has_no_block_marker(self):
        labels = [
            asset["label"]
            for asset in trade_builder_assets()["rosters"]["bos"]["hitters"]
        ]
        self.assertEqual(labels, ["IF Block Guy · V"])

    def test_player_page_has_no_trade_block_badge(self):
        resp = self.client.get(f"/players/{self.player.id}/")
        self.assertEqual(resp.status_code, 200)
        self.assertNotContains(resp, "Trade Block")

    def test_staff_cannot_set_the_trade_block_flag(self):
        staff_user = User.objects.create_user(username="staff", password="x", is_staff=True)
        staff = models.Owner.objects.create(user=staff_user, name="Staff")
        with self.assertRaises(commissioner.CommissionerError) as caught:
            commissioner.update_player(
                staff, player_id=self.player.id, changes={"is_ulmg_trade_block": False}
            )
        self.assertIn("is_ulmg_trade_block", caught.exception.message)
