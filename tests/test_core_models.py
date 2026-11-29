# ABOUTME: League rules on the old models: who owns a player, which roster slot protects him, and which stat line is MLB.
# ABOUTME: Also the draft-pick number and the trade that moves a player or a pick onto the receiving club.

import datetime

from django.db import IntegrityError, transaction
from django.test import TestCase, override_settings

from ulmg import models


def club(abbreviation, city):
    return models.Team.objects.create(
        abbreviation=abbreviation, city=city, nickname=city, division="Rickey"
    )


class PlayerRosterTestCase(TestCase):
    def setUp(self):
        self.bos = club("BOS", "Boston")

    def test_saving_a_player_sets_his_name_level_ownership_and_ids(self):
        veteran = models.Player.objects.create(name="Mookie Betts", position="OF", level="V")
        self.assertEqual((veteran.first_name, veteran.last_name), ("Mookie", "Betts"))
        self.assertEqual(veteran.level_order, 9)

        built = models.Player.objects.create(
            first_name="Freddie", last_name="Freeman", position="1B", level="A", team=self.bos
        )
        self.assertEqual(built.name, "Freddie Freeman")
        self.assertEqual(built.position, "IF")
        self.assertEqual(built.level_order, 5)
        self.assertTrue(built.is_owned)
        self.assertEqual(built.team_display(), "BOS")

        prospect = models.Player.objects.create(
            name="Bonus Prospect", position="SS", level="B", is_owned=True
        )
        self.assertEqual(prospect.level_order, 0)
        self.assertEqual(prospect.position, "IF")
        # A player with no club is not owned, even if the flag was set on the way in.
        self.assertFalse(prospect.is_owned)

        blank = models.Player.objects.create(name="No Position", level="B")
        self.assertEqual(blank.position, "DH")

        listed = models.Player.objects.create(
            name="Aaron Judge",
            position="OF",
            level="V",
            fg_url="https://www.fangraphs.com/players/aaron-judge/15640/stats?playerid=15640&position=OF",
        )
        self.assertEqual(listed.fg_id, "15640")
        self.assertEqual(listed.fg_url, "https://www.fangraphs.com/statss.aspx?playerid=15640")

        listed.defense = ["SS-6-2", "2B-4-3"]
        self.assertEqual(listed.defense_display(), "2B3, SS2")

    def test_a_roster_slot_protects_the_player_and_an_empty_roster_does_not(self):
        slots = [
            "is_ulmg_reserve",
            "is_ulmg_1h_p",
            "is_ulmg_1h_c",
            "is_ulmg_1h_pos",
            "is_ulmg_2h_p",
            "is_ulmg_2h_c",
            "is_ulmg_2h_pos",
            "is_ulmg_mlb_roster",
            "is_ulmg_protected",
        ]
        for slot in slots:
            player = models.Player.objects.create(
                name=slot, position="IF", level="A", team=self.bos, **{slot: True}
            )
            self.assertTrue(player.is_ulmg_protected, slot)

        bare = models.Player.objects.create(
            name="Unprotected", position="OF", level="B", team=self.bos
        )
        self.assertFalse(bare.is_ulmg_protected)
        # AAA is the call-up roster. It does not put the player on the protected list.
        aaa = models.Player.objects.create(
            name="AAA Only", position="IF", level="A", team=self.bos, is_ulmg_aaa_roster=True
        )
        self.assertFalse(aaa.is_ulmg_protected)
        self.assertFalse(aaa.is_ulmg_active_mlb_roster)

        bare.team = None
        bare.save()
        self.assertFalse(bare.is_owned)
        self.assertIsNone(bare.owner())

    @override_settings(CURRENT_SEASON=2026)
    def test_saving_records_the_mlb_seasons_he_played_and_his_current_org(self):
        player = models.Player.objects.create(name="Carded Hitter", position="OF", level="A", team=self.bos)
        models.PlayerStatSeason.objects.create(
            player=player, season=2024, classification="1-mlb", hit_stats={"pa": 50, "g": 20}
        )
        models.PlayerStatSeason.objects.create(
            player=player, season=2025, classification="1-mlb", hit_stats={"pa": 0, "g": 0}
        )
        models.PlayerStatSeason.objects.create(
            player=player,
            season=2026,
            classification="1-mlb",
            hit_stats={"pa": 10, "g": 4},
            mlb_org="NYY",
        )
        models.PlayerStatSeason.objects.create(
            player=player,
            season=2026,
            classification="2-milb",
            hit_stats={"pa": 400, "g": 120},
            mlb_org="SWB",
        )
        player.save()
        player.refresh_from_db()
        # A zero-appearance major-league line is not a card, and a minor-league line is not either.
        self.assertEqual(player.carded_seasons, [2024, 2026])
        self.assertEqual(player.current_mlb_org, "NYY")
        self.assertTrue(player.is_carded())
        self.assertTrue(player.is_carded_for_season(2024))
        self.assertFalse(player.is_carded_for_season(2025))


class PlayerStatSeasonTestCase(TestCase):
    def setUp(self):
        self.player = models.Player.objects.create(name="Season Hitter", position="OF", level="A")

    def test_one_line_per_classification_and_a_major_league_line_is_carded_when_he_played(self):
        mlb = models.PlayerStatSeason.objects.create(
            player=self.player, season=2025, classification="1-mlb", hit_stats={"pa": 4, "g": 2}
        )
        self.assertTrue(mlb.carded)
        self.assertEqual(mlb.clean_classification(), "mlb")

        empty = models.PlayerStatSeason.objects.create(
            player=self.player, season=2024, classification="1-mlb", hit_stats={"pa": 0}
        )
        self.assertFalse(empty.carded)

        pitcher = models.PlayerStatSeason.objects.create(
            player=self.player, season=2023, classification="1-mlb", pitch_stats={"ip": 0.1, "g": 1}
        )
        self.assertTrue(pitcher.carded)

        minors = models.PlayerStatSeason.objects.create(
            player=self.player, season=2025, classification="2-milb", hit_stats={"pa": 200, "g": 80}
        )
        self.assertFalse(minors.carded)
        self.assertEqual(minors.clean_classification(), "milb")

        ulmg = models.PlayerStatSeason.objects.create(
            player=self.player, season=2025, classification="6-ulmg", hit_stats={"pa": 12, "g": 4}
        )
        self.assertEqual(ulmg.clean_classification(), "ulmg")
        self.assertFalse(ulmg.carded)

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                models.PlayerStatSeason.objects.create(
                    player=self.player, season=2025, classification="1-mlb", hit_stats={"pa": 9}
                )

    def test_an_injured_list_role_is_the_il_row_and_a_minor_league_role_is_not(self):
        injured = models.PlayerStatSeason(
            classification="1-mlb", roster_status="IL-60", role_type="MLB"
        )
        self.assertTrue(injured.is_on_il())
        self.assertEqual(injured.role_type_class(), "player-role-il")

        minors = models.PlayerStatSeason(classification="2-milb", role_type="milb-bn")
        self.assertFalse(minors.is_on_il())
        self.assertEqual(minors.role_type_class(), "player-role-milb")

        college = models.PlayerStatSeason(classification="5-college")
        self.assertEqual(college.clean_classification(), "college")
        self.assertEqual(college.role_type_class(), "player-role-blank")


class TeamRosterTestCase(TestCase):
    def test_the_club_lists_its_players_and_its_home_park_points_back_at_the_club(self):
        bos = club("BOS", "Boston")
        nyk = club("NYK", "New York")
        ours = models.Player.objects.create(name="Home Player", position="C", level="V", team=bos)
        models.Player.objects.create(name="Other Player", position="P", level="A", team=nyk)
        self.assertEqual(list(bos.players()), [ours])

        fenway = models.Venue.objects.create(
            name="Fenway Park",
            mlb_team="Red Sox",
            mlb_venue_id="4",
            mlb_venue_url="https://example.test/4",
        )
        bos.home_field = fenway
        bos.save()
        fenway.refresh_from_db()
        self.assertEqual(fenway.team, bos)
        self.assertEqual(str(fenway), "Fenway Park (BOS)")


class DraftPickTestCase(TestCase):
    def setUp(self):
        self.bos = club("BOS", "Boston")
        self.nyk = club("NYK", "New York")

    def test_the_overall_number_counts_sixteen_clubs_and_the_slug_keeps_the_original_club(self):
        second_round = models.DraftPick.objects.create(
            year="2026",
            season="offseason",
            draft_type="open",
            draft_round=2,
            pick_number=1,
            team=self.bos,
        )
        # Round 2, pick 1 is the 17th selection in a 16-club league.
        self.assertEqual(second_round.overall_pick_number, 17)
        self.assertEqual(second_round.slug, "BOS OP2")
        self.assertEqual(second_round.original_team, self.bos)

        second_round.team = self.nyk
        second_round.save()
        self.assertEqual(second_round.team, self.nyk)
        self.assertEqual(second_round.original_team, self.bos)
        self.assertEqual(second_round.slug, "BOS OP2")

        balance = models.DraftPick.objects.create(
            year="2026",
            season="offseason",
            draft_type="balance",
            draft_round=1,
            pick_number=4,
            team=self.bos,
        )
        self.assertEqual(balance.slug, "BOS CB1")
        self.assertEqual(balance.overall_pick_number, 4)

    def test_recording_a_pick_puts_the_player_on_the_club_that_drafted_him(self):
        prospect = models.Player.objects.create(
            name="Bonus Prospect", position="OF", level="B", team=self.nyk
        )
        pick = models.DraftPick.objects.create(
            year="2026",
            season="midseason",
            draft_type="aa",
            draft_round=1,
            pick_number=3,
            team=self.bos,
            player=prospect,
        )
        prospect.refresh_from_db()
        self.assertEqual(prospect.team, self.bos)
        self.assertTrue(prospect.is_owned)
        self.assertEqual(pick.player_name, "Bonus Prospect")
        self.assertEqual(pick.slug, "BOS AA1 (Bonus Prospect)")
        self.assertEqual(pick.overall_pick_number, 3)


class TradeTestCase(TestCase):
    def setUp(self):
        self.bos = club("BOS", "Boston")
        self.nyk = club("NYK", "New York")

    def test_november_opens_the_next_league_year(self):
        during = models.Trade.objects.create(date=datetime.date(2026, 7, 15))
        self.assertEqual(during.season, 2026)
        opened = models.Trade.objects.create(date=datetime.date(2026, 11, 1))
        self.assertEqual(opened.season, 2027)

    def test_a_trade_moves_the_player_and_the_pick_onto_the_club_that_receives_them(self):
        ace = models.Player.objects.create(
            name="Ace Pitcher",
            position="P",
            level="V",
            team=self.bos,
            is_ulmg_mlb_roster=True,
            is_ulmg_1h_p=True,
        )
        star = models.Player.objects.create(
            name="Star Hitter",
            position="OF",
            level="A",
            team=self.nyk,
            is_ulmg_protected=True,
            is_ulmg_reserve=True,
        )
        pick = models.DraftPick.objects.create(
            year="2027",
            season="offseason",
            draft_type="open",
            draft_round=1,
            pick_number=8,
            team=self.bos,
        )

        trade = models.Trade.objects.create(date=datetime.date(2026, 7, 15))
        bos_gets = models.TradeReceipt.objects.create(trade=trade, team=self.bos)
        nyk_gets = models.TradeReceipt.objects.create(trade=trade, team=self.nyk)
        bos_gets.players.add(star)
        nyk_gets.players.add(ace)
        nyk_gets.picks.add(pick)

        ace.refresh_from_db()
        star.refresh_from_db()
        pick.refresh_from_db()
        self.assertEqual(ace.team, self.nyk)
        self.assertTrue(ace.is_owned)
        self.assertFalse(ace.is_ulmg_mlb_roster)
        self.assertFalse(ace.is_ulmg_1h_p)
        self.assertFalse(ace.is_ulmg_protected)
        self.assertEqual(star.team, self.bos)
        self.assertFalse(star.is_ulmg_reserve)
        self.assertFalse(star.is_ulmg_protected)
        self.assertEqual(pick.team, self.nyk)
        self.assertEqual(pick.original_team, self.bos)

        self.assertEqual(
            trade.summary(),
            "2026-07-15: BOS sends P Ace Pitcher, BOS OP1 to NYK for OF Star Hitter",
        )
