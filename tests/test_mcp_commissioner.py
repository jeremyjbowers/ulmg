# ABOUTME: Tests the commissioner tools on the ULMG staff MCP server.
# ABOUTME: Covers filing trades, editing player and team records, and merging duplicate players.

import datetime
import json

from django.contrib.auth.models import User
from django.test import TestCase

from ulmg import models
from ulmg.mcp_app import commissioner
from ulmg.mcp_app.context import (
    reset_current_owner,
    reset_current_token,
    set_current_owner,
    set_current_token,
)
from ulmg.mcp_app.tools import build_mcp


def make_owner(username, *, staff=False, team=None):
    user = User.objects.create_user(username, f"{username}@example.com", "password")
    if staff:
        user.is_staff = True
        user.save(update_fields=["is_staff"])
    owner = models.Owner.objects.create(user=user, name=username, email=user.email)
    if team is not None:
        team.owner_obj = owner
        team.save()
    return owner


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


class CommissionerFixture(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.atl = models.Team.objects.create(
            city="Atlanta", abbreviation="ATL", nickname="Crackers", division="Rickey"
        )
        cls.car = models.Team.objects.create(
            city="Carolina", abbreviation="CAR", nickname="Mudcats", division="Rickey"
        )
        cls.staff = make_owner("commish", staff=True)
        cls.manager = make_owner("atl-manager", team=cls.atl)

    def setUp(self):
        self.ace = models.Player.objects.create(
            name="Ace Pitcher", position="P", level="A", team=self.atl,
            is_ulmg_mlb_roster=True, is_ulmg_35man_roster=True,
        )
        self.bat = models.Player.objects.create(
            name="Big Bat", position="1B", level="V", team=self.car,
        )
        self.atl_pick = models.DraftPick.objects.create(
            year="2027", season="offseason", draft_type="aa", draft_round=1,
            slug="ATL AA #1", team=self.atl, original_team=self.atl,
        )
        self.used_pick = models.DraftPick.objects.create(
            year="2027", season="offseason", draft_type="open", draft_round=1,
            slug="CAR Open #1", team=self.car, original_team=self.car,
            player=self.bat,
        )


class TradeTests(CommissionerFixture):
    def test_a_preview_names_the_trade_and_saves_nothing(self):
        data = commissioner.submit_trade(
            self.staff, team_a="atl", team_b="CAR",
            team_a_players=[self.ace.id], team_a_picks=[self.atl_pick.id],
            team_b_players=[self.bat.id],
        )
        self.assertTrue(data["dry_run"])
        self.assertIsNone(data["trade_id"])
        self.assertEqual(data["team_a"]["abbreviation"], "ATL")
        self.assertEqual([p["id"] for p in data["team_a"]["sends"]["players"]], [self.ace.id])
        self.assertEqual([p["id"] for p in data["team_a"]["sends"]["picks"]], [self.atl_pick.id])
        self.assertEqual([p["id"] for p in data["team_b"]["sends"]["players"]], [self.bat.id])
        self.assertEqual(models.Trade.objects.count(), 0)
        self.ace.refresh_from_db()
        self.assertEqual(self.ace.team, self.atl)

    def test_filing_moves_the_players_and_picks_like_the_trade_form(self):
        data = commissioner.submit_trade(
            self.staff, team_a="ATL", team_b="CAR",
            team_a_players=[self.ace.id], team_a_picks=[self.atl_pick.id],
            team_b_players=[self.bat.id], dry_run=False,
        )
        self.assertFalse(data["dry_run"])
        trade = models.Trade.objects.get(pk=data["trade_id"])
        self.assertEqual(set(trade.teams.values_list("abbreviation", flat=True)), {"ATL", "CAR"})
        receipts = {r.team.abbreviation: r for r in trade.reciepts()}
        self.assertEqual(list(receipts["CAR"].players.all()), [self.ace])
        self.assertEqual(list(receipts["CAR"].picks.all()), [self.atl_pick])
        self.assertEqual(list(receipts["ATL"].players.all()), [self.bat])
        self.assertIsNotNone(trade.trade_cache)
        self.assertIn("ATL", data["summary"])

        self.ace.refresh_from_db()
        self.bat.refresh_from_db()
        self.atl_pick.refresh_from_db()
        self.assertEqual(self.ace.team, self.car)
        self.assertFalse(self.ace.is_ulmg_mlb_roster)
        self.assertFalse(self.ace.is_ulmg_35man_roster)
        self.assertEqual(self.bat.team, self.atl)
        self.assertEqual(self.atl_pick.team, self.car)

    def test_a_player_the_club_does_not_own_is_refused(self):
        with self.assertRaises(commissioner.CommissionerError) as caught:
            commissioner.submit_trade(
                self.staff, team_a="ATL", team_b="CAR",
                team_a_players=[self.bat.id], dry_run=False,
            )
        self.assertIn("Big Bat", caught.exception.message)
        self.assertIn("CAR", caught.exception.message)
        self.assertEqual(models.Trade.objects.count(), 0)

    def test_a_used_pick_an_unknown_id_and_an_empty_trade_are_refused(self):
        with self.assertRaises(commissioner.CommissionerError) as used:
            commissioner.submit_trade(
                self.staff, team_a="CAR", team_b="ATL", team_a_picks=[self.used_pick.id],
            )
        self.assertIn("already used", used.exception.message)

        with self.assertRaises(commissioner.CommissionerError) as missing:
            commissioner.submit_trade(
                self.staff, team_a="ATL", team_b="CAR", team_a_players=[999999],
            )
        self.assertEqual(missing.exception.status, 404)

        with self.assertRaises(commissioner.CommissionerError) as empty:
            commissioner.submit_trade(self.staff, team_a="ATL", team_b="CAR")
        self.assertIn("nothing", empty.exception.message)

        with self.assertRaises(commissioner.CommissionerError) as same:
            commissioner.submit_trade(
                self.staff, team_a="ATL", team_b="atl", team_a_players=[self.ace.id],
            )
        self.assertIn("two different clubs", same.exception.message)

    def test_a_club_manager_cannot_file_a_trade(self):
        with self.assertRaises(commissioner.CommissionerError) as caught:
            commissioner.submit_trade(
                self.manager, team_a="ATL", team_b="CAR",
                team_a_players=[self.ace.id], dry_run=False,
            )
        self.assertEqual(caught.exception.status, 403)
        self.assertEqual(models.Trade.objects.count(), 0)


class PlayerRecordTests(CommissionerFixture):
    def test_a_missing_birthdate_is_filled_in(self):
        prospect = models.Player.objects.create(name="Young Kid", position="SS", level="B")
        data = commissioner.update_player(
            self.staff, player_id=prospect.id, changes={"birthdate": "2011-04-02"},
        )
        self.assertEqual(data["changed"], {"birthdate": {"before": None, "after": "2011-04-02"}})
        prospect.refresh_from_db()
        self.assertEqual(prospect.birthdate, datetime.date(2011, 4, 2))

    def test_a_dry_run_reports_the_change_and_saves_nothing(self):
        data = commissioner.update_player(
            self.staff, player_id=self.ace.id, changes={"level": "V"}, dry_run=True,
        )
        self.assertTrue(data["dry_run"])
        self.assertEqual(data["changed"]["level"], {"before": "A", "after": "V"})
        self.ace.refresh_from_db()
        self.assertEqual(self.ace.level, "A")

    def test_a_bad_value_and_an_unknown_field_are_refused(self):
        for changes, word in (
            ({"birthdate": "April 2"}, "birthdate"),
            ({"level": "Z"}, "level"),
            ({"is_owned": True}, "is_owned"),
            ({"team": "XYZ"}, "XYZ"),
            ({}, "Nothing"),
        ):
            with self.assertRaises(commissioner.CommissionerError) as caught:
                commissioner.update_player(self.staff, player_id=self.ace.id, changes=changes)
            self.assertIn(word, caught.exception.message)

    def test_moving_a_player_off_a_club_clears_ownership(self):
        data = commissioner.update_player(
            self.staff, player_id=self.ace.id, changes={"team": None},
        )
        self.assertEqual(data["changed"]["team"], {"before": "ATL", "after": None})
        self.ace.refresh_from_db()
        self.assertIsNone(self.ace.team)
        self.assertFalse(self.ace.is_owned)

    def test_a_new_name_replaces_the_first_and_last_names(self):
        commissioner.update_player(
            self.staff, player_id=self.ace.id, changes={"name": "Ace Q. Hurler"},
        )
        self.ace.refresh_from_db()
        self.assertEqual(self.ace.name, "Ace Q. Hurler")
        self.assertEqual(self.ace.last_name, "Hurler")

    def test_a_club_manager_cannot_edit_a_player(self):
        with self.assertRaises(commissioner.CommissionerError):
            commissioner.update_player(
                self.manager, player_id=self.ace.id, changes={"level": "V"},
            )

    def test_players_missing_birthdates_list_owned_players_first(self):
        models.Player.objects.create(name="Free Agent", position="P", level="B")
        owned = models.Player.objects.create(name="Owned Kid", position="P", level="B", team=self.atl)
        data = commissioner.players_missing_birthdate(self.staff)
        self.assertEqual(data["players"][0]["id"], owned.id)
        self.assertEqual(data["players"][0]["team"], "ATL")
        names = [row["name"] for row in data["players"]]
        self.assertNotIn("Free Agent", names)
        everyone = commissioner.players_missing_birthdate(self.staff, owned_only=False)
        self.assertIn("Free Agent", [row["name"] for row in everyone["players"]])


class TeamRecordTests(CommissionerFixture):
    def test_a_team_record_is_updated(self):
        data = commissioner.update_team(
            self.staff, abbreviation="car",
            changes={"nickname": "Hurricanes", "division": "Fernandez"},
        )
        self.assertEqual(data["changed"]["nickname"], {"before": "Mudcats", "after": "Hurricanes"})
        self.car.refresh_from_db()
        self.assertEqual(self.car.nickname, "Hurricanes")
        self.assertEqual(self.car.division, "Fernandez")

    def test_a_taken_abbreviation_and_an_unknown_field_are_refused(self):
        with self.assertRaises(commissioner.CommissionerError) as taken:
            commissioner.update_team(self.staff, abbreviation="CAR", changes={"abbreviation": "atl"})
        self.assertIn("ATL", taken.exception.message)
        with self.assertRaises(commissioner.CommissionerError) as unknown:
            commissioner.update_team(self.staff, abbreviation="CAR", changes={"ls_hits": 4})
        self.assertIn("ls_hits", unknown.exception.message)


class MergeTests(CommissionerFixture):
    def setUp(self):
        super().setUp()
        self.real = models.Player.objects.create(
            name="Kid Prospect", position="SS", level="B", fg_id="sa123", birthdate=datetime.date(2010, 5, 1),
        )
        self.stub = models.Player.objects.create(
            name="Kid Prospect", position="SS", level="B", team=self.atl,
            is_ulmg_aaa_roster=True,
        )
        models.PlayerStatSeason.objects.create(
            player=self.stub, season=2026, classification="2-milb",
        )
        self.candidate = models.DuplicatePlayerCandidate.objects.create(
            player1=self.real, player2=self.stub, match_reason="name",
        )

    def test_a_preview_names_what_moves_and_saves_nothing(self):
        data = commissioner.merge_players(self.staff, keep_id=self.real.id, delete_id=self.stub.id)
        self.assertTrue(data["dry_run"])
        self.assertEqual(data["moves"]["PlayerStatSeason"], 1)
        self.assertEqual(data["ownership"]["team"], "ATL")
        self.assertTrue(models.Player.objects.filter(pk=self.stub.id).exists())

    def test_merging_keeps_the_stubs_club_and_deletes_the_stub(self):
        data = commissioner.merge_players(
            self.staff, keep_id=self.real.id, delete_id=self.stub.id, dry_run=False,
        )
        self.assertFalse(data["dry_run"])
        self.assertFalse(models.Player.objects.filter(pk=self.stub.id).exists())
        self.real.refresh_from_db()
        self.assertEqual(self.real.team, self.atl)
        self.assertTrue(self.real.is_owned)
        self.assertTrue(self.real.is_ulmg_aaa_roster)
        self.assertEqual(self.real.birthdate, datetime.date(2010, 5, 1))
        self.assertEqual(models.PlayerStatSeason.objects.filter(player=self.real).count(), 1)
        self.candidate.refresh_from_db()
        self.assertEqual(self.candidate.status, models.DuplicatePlayerCandidate.MERGED_DELETED_STUB)

    def test_two_clubs_cannot_both_own_the_pair(self):
        self.real.team = self.car
        self.real.save()
        with self.assertRaises(commissioner.CommissionerError) as caught:
            commissioner.merge_players(
                self.staff, keep_id=self.real.id, delete_id=self.stub.id, dry_run=False,
            )
        self.assertIn("CAR", caught.exception.message)
        self.assertTrue(models.Player.objects.filter(pk=self.stub.id).exists())

    def test_pending_duplicates_are_listed_and_can_be_marked_not_duplicate(self):
        listed = commissioner.list_duplicates(self.staff)
        self.assertEqual(listed["candidates"][0]["id"], self.candidate.id)
        self.assertEqual(
            {listed["candidates"][0]["player1"]["id"], listed["candidates"][0]["player2"]["id"]},
            {self.real.id, self.stub.id},
        )
        commissioner.mark_not_duplicate(self.staff, candidate_id=self.candidate.id)
        self.candidate.refresh_from_db()
        self.assertEqual(self.candidate.status, models.DuplicatePlayerCandidate.NOT_DUPLICATE)
        self.assertEqual(commissioner.list_duplicates(self.staff)["candidates"], [])


class CommissionerToolAndJsonTests(CommissionerFixture):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.write_raw, cls.write_token = models.OwnerAPIToken.create_token(
            cls.staff, label="write", scope=models.OwnerAPIToken.SCOPE_READ_WRITE
        )
        cls.read_raw, cls.read_token = models.OwnerAPIToken.create_token(cls.staff, label="read")
        cls.manager_raw, cls.manager_token = models.OwnerAPIToken.create_token(
            cls.manager, label="manager", scope=models.OwnerAPIToken.SCOPE_READ_WRITE
        )

    def _post(self, path, raw, body):
        return self.client.post(
            path, data=json.dumps(body), content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {raw}",
        )

    def test_the_json_api_files_a_trade_for_staff_only(self):
        body = {"team_a": "ATL", "team_b": "CAR", "team_a_players": [self.ace.id], "dry_run": False}
        self.assertEqual(self._post("/api/mcp/v1/staff/trades/", self.read_raw, body).status_code, 403)
        manager = self._post("/api/mcp/v1/staff/trades/", self.manager_raw, body)
        self.assertEqual(manager.status_code, 403)
        self.assertIn("ULMG staff", manager.json()["error"])
        filed = self._post("/api/mcp/v1/staff/trades/", self.write_raw, body)
        self.assertEqual(filed.status_code, 200, filed.content)
        self.assertIsNotNone(filed.json()["trade_id"])
        self.ace.refresh_from_db()
        self.assertEqual(self.ace.team, self.car)

    def test_the_json_api_edits_a_player_and_reports_a_bad_value(self):
        ok = self._post(
            "/api/mcp/v1/staff/players/update/", self.write_raw,
            {"player_id": self.ace.id, "changes": {"birthdate": "2001-02-03"}},
        )
        self.assertEqual(ok.status_code, 200, ok.content)
        bad = self._post(
            "/api/mcp/v1/staff/players/update/", self.write_raw,
            {"player_id": self.ace.id, "changes": {"birthdate": "soon"}},
        )
        self.assertEqual(bad.status_code, 400)
        self.assertIn("birthdate", bad.json()["error"])

    async def test_the_staff_tools_refuse_a_read_only_key_and_file_with_a_write_key(self):
        mcp = build_mcp(toolset="staff")
        refused = await _call(
            mcp, self.staff, self.read_token, "staff_submit_trade",
            {"team_a": "ATL", "team_b": "CAR", "team_a_players": [self.ace.id], "dry_run": False},
        )
        self.assertEqual(refused["status"], 403)
        filed = await _call(
            mcp, self.staff, self.write_token, "staff_submit_trade",
            {"team_a": "ATL", "team_b": "CAR", "team_a_players": [self.ace.id], "dry_run": False},
        )
        self.assertIsNotNone(filed["trade_id"])
        updated = await _call(
            mcp, self.staff, self.write_token, "staff_update_player",
            {"player_id": self.bat.id, "changes": {"bats": "L"}},
        )
        self.assertEqual(updated["changed"]["bats"]["after"], "L")
        manager = await _call(
            mcp, self.manager, self.manager_token, "staff_update_team",
            {"abbreviation": "ATL", "changes": {"nickname": "Nope"}},
        )
        self.assertEqual(manager["status"], 403)
