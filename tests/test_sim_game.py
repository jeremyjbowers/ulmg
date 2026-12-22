# ABOUTME: Tests the sim game against the real engine: opening, stepping, the log, replay, usage, the computer manager and the final.
# ABOUTME: Plays real games on a generated schedule with filed half plans; seeds come from a counter so every game is repeatable.

from types import SimpleNamespace

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from tests import game_fixtures as gf
from tests.plan_fixtures import create_hitter, create_pitcher
from ulmg import autoplay, box_score, cards, depth, league, models, plans, roster_moves, sim_game, usage

Event = models.GameEvent
AWAY, HOME = sim_game.AWAY, sim_game.HOME


class SimGameTestCase(gf.EngineMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        gf.create_game_season(cls)

    def setUp(self):
        self.next_seed = gf.seeds()

    def open(self, user=None, seats=(AWAY,)):
        user = user or self.manager
        log = sim_game.open_game(self.game, user, seats, seeds=self.next_seed)
        sim_game.confirm_lineups(log, user)
        return log

    def step(self, log, user=None, call=None):
        log = gf.refresh(log)
        sim_game.step(log, user or self.manager, sim_game.Play(log).sequence, call=call, seeds=self.next_seed)
        return gf.refresh(log)

    def play(self, log):
        return sim_game.Play(gf.refresh(log))

    def step_until(self, log, done, user=None, limit=200):
        """Step as the user, making his forced replacements, until done(play) is true."""
        user = user or self.manager
        for _ in range(limit):
            play = self.play(log)
            if done(play):
                return play
            need = play.need()
            if need is not None and play.fold.holds(user, need.side):
                choice = gf.first_legal(play.options_for(need))
                if need.kind == sim_game.PITCHER_NEED:
                    sim_game.change_pitcher(log, user, need.side, choice, play.sequence, seeds=self.next_seed)
                else:
                    sim_game.replace_batter(log, user, need.side, choice, play.sequence, seeds=self.next_seed)
                continue
            self.step(log, user)
        raise AssertionError("the condition never came")

    def pitched_at_least(self, player, outs, side):
        """True once he is on the mound, his club is in the field, and he has recorded this many outs."""

        def ready(play):
            if sim_game.fielding_side(play.state) != side:
                return False
            if play.state[side].get("pitcher_slot") != str(player.id):
                return False
            appearance = models.UsageAppearance.objects.filter(player=player, game=self.game).first()
            return appearance is not None and appearance.outs >= outs

        return ready

    def bring_in_the_pen(self, log, side):
        """The computer pulls the man on the mound at his fatigue line and brings in a reliever."""
        log = gf.refresh(log)
        play = sim_game.Play(log)
        pid = sim_game.current_pitcher_id(play.state)
        fatigue = play.state[side]["fatigue"][str(pid)]
        fatigue["effort"] = float(fatigue.get("ceiling") or 0)
        self.assertTrue(sim_game.computer_pitching_change(play))
        play.save_state()
        return gf.refresh(log)


def _run_value(odds):
    """A linear-weight reading of one matchup, enough to order two parks."""
    return (
        0.47 * odds["Single"]
        + 0.78 * odds["Double"]
        + 1.03 * odds["Triple"]
        + 1.40 * odds["Home run"]
        + 0.31 * odds["Walk"]
        + 0.33 * odds["Hit by pitch"]
    )


class OpeningTestCase(SimGameTestCase):
    def test_each_side_starts_its_planned_starter_and_lineup(self):
        sheet = plans.game_sheet(self.game)
        log = self.open()
        state = gf.refresh(log).state
        for side, key in ((AWAY, "road"), (HOME, "home")):
            self.assertEqual(state[side]["pitcher_slot"], str(sheet[key]["starter"].id))
            self.assertEqual(
                [b["id"] for b in state[side]["lineup"]],
                [str(p.id) for p, _ in sheet[key]["lineup"]],
            )
            self.assertEqual([b["position"] for b in state[side]["lineup"]], [pos for _, pos in sheet[key]["lineup"]])

    def test_opening_copies_both_plans_into_the_log_and_seats_the_visitor(self):
        log = self.open()
        opening = gf.events(log, Event.OPEN)[0]
        self.assertEqual(opening.payload["sheet"]["road"]["starter"], self.road.starters[0].id)
        self.assertEqual(opening.payload["sheet"]["home"]["starter"], self.home.starters[0].id)
        seats = {e.side: e.user for e in gf.events(log, Event.SEAT)}
        self.assertEqual(seats, {AWAY: self.manager, HOME: None})
        self.assertEqual([e.sequence for e in gf.events(log)], list(range(1, len(gf.events(log)) + 1)))
        self.game.refresh_from_db()
        self.assertIsNotNone(self.game.opened_at)

    def test_an_illegal_planned_home_starter_gives_way_to_the_next_legal_one_in_rotation(self):
        planned = self.home.starters[0]
        gf.counter(planned, starts=30, starts_cap=30)
        log = self.open()
        state = gf.refresh(log).state
        self.assertEqual(state[HOME]["pitcher_slot"], str(self.home.starters[1].id))
        decision = gf.events(log, Event.DECISION)[0]
        self.assertTrue(decision.computer)
        self.assertEqual(decision.side, HOME)
        self.assertIn(planned.name, decision.text)
        self.assertIn("30 of his 30 starts", decision.text)

    def test_an_illegal_planned_visiting_starter_refuses_the_opening(self):
        gf.counter(self.road.starters[0], starts=30, starts_cap=30)
        with self.assertRaises(sim_game.GameRefused) as refused:
            self.open()
        self.assertIn("Spot-start another pitcher", str(refused.exception))
        self.assertFalse(models.GameLog.objects.exists())
        self.game.refresh_from_db()
        self.assertIsNone(self.game.opened_at)

    def test_the_visitor_spot_starts_before_the_first_pitch_through_his_plan(self):
        plan = plans.find_plan(self.road.team, gf.SEASON, 1)
        plans.save_day(plan, self.game.day, starter=self.road.swingman)
        log = self.open()
        self.assertEqual(gf.refresh(log).state[AWAY]["pitcher_slot"], str(self.road.swingman.id))

    def test_a_plan_edit_after_the_game_opened_changes_nothing(self):
        log = self.open()
        before = gf.refresh(log).state
        plan = plans.find_plan(self.home.team, gf.SEASON, 1)
        rotation = list(reversed(self.home.starters))
        lineup = [dict(entry, order=10 - entry["order"]) for entry in self.home.lineup()]
        self.home.file(half=1, rotation=rotation, lineup_vs_lhp=lineup, lineup_vs_rhp=lineup)
        with self.assertRaises(plans.PlanError):
            plans.save_day(plan, self.game.day, starter=self.home.starters[2])
        log = self.step(log)
        state = gf.refresh(log).state
        self.assertEqual(state[HOME]["pitcher_slot"], before[HOME]["pitcher_slot"])
        self.assertEqual([b["id"] for b in state[HOME]["lineup"]], [b["id"] for b in before[HOME]["lineup"]])

    def test_a_filed_player_without_a_card_refuses_the_opening_and_is_named(self):
        models.Card.objects.filter(player=self.road.bench[1]).delete()
        models.Card.objects.filter(player=self.home.relievers[0]).update(fatigue=None)
        with self.assertRaises(sim_game.GameRefused) as refused:
            self.open()
        reasons = refused.exception.reasons
        self.assertIn(f"{self.road.bench[1].name} has no card.", reasons)
        self.assertIn(f"{self.home.relievers[0].name}'s card has no fatigue profile.", reasons)
        self.assertFalse(models.GameLog.objects.exists())

    def test_a_capped_planned_batter_is_replaced_by_the_first_legal_bench_player(self):
        capped = self.road.hitters[3]
        gf.counter(capped, plate_appearances_cap=100, plate_appearances=100)
        gf.counter(self.road.bench[0], plate_appearances_cap=50, plate_appearances=50)
        log = self.open()
        lineup = gf.refresh(log).state[AWAY]["lineup"]
        self.assertEqual(lineup[3]["id"], str(self.road.bench[1].id))
        self.assertEqual(lineup[3]["position"], "3B")
        decision = gf.events(log, Event.DECISION)[0]
        self.assertIn(capped.name, decision.text)
        self.assertIn(self.road.bench[0].name, decision.text)

    def _replace_capped_batter(self):
        capped = self.road.hitters[3]
        gf.counter(capped, plate_appearances_cap=100, plate_appearances=100)
        log = self.open()
        return gf.refresh(log).state[AWAY]["lineup"][3]["id"]

    def test_an_empty_pinch_list_keeps_the_bench_order_at_the_opening(self):
        self.road.file(pinch_vs_rhp=[], pinch_vs_lhp=[], defensive_replacements=[])
        gf.counter(self.road.bench[0], plate_appearances_cap=50, plate_appearances=50)
        self.assertEqual(self._replace_capped_batter(), str(self.road.bench[1].id))

    def test_against_a_right_hander_the_pinch_list_comes_before_the_bench(self):
        self.road.file(
            pinch_vs_rhp=[self.road.bench[1]], pinch_vs_lhp=[self.road.bench[0]]
        )
        self.assertEqual(self._replace_capped_batter(), str(self.road.bench[1].id))

    def test_against_a_left_hander_the_computer_uses_the_lhp_pinch_list(self):
        starter = self.home.starters[0]
        starter.throws = "L"
        starter.save(update_fields=["throws"])
        self.road.file(
            pinch_vs_rhp=[self.road.bench[0]], pinch_vs_lhp=[self.road.bench[1]]
        )
        self.assertEqual(self._replace_capped_batter(), str(self.road.bench[1].id))

    def test_an_unknown_opposing_hand_uses_the_rhp_pinch_list(self):
        starter = self.home.starters[0]
        starter.throws = None
        starter.save(update_fields=["throws"])
        self.road.file(
            pinch_vs_rhp=[self.road.bench[1]], pinch_vs_lhp=[self.road.bench[0]]
        )
        self.assertEqual(self._replace_capped_batter(), str(self.road.bench[1].id))

    def test_an_illegal_pinch_hitter_is_skipped_for_the_next_name_on_that_list(self):
        from tests.plan_fixtures import create_hitter

        spare = create_hitter(self.road.team, "Road Spare Bat", position="IF")
        gf.set_rates([spare], gf.HITTER_RATES)
        gf.counter(spare, plate_appearances_cap=10, plate_appearances=10)
        self.road.file(pinch_vs_rhp=[spare, self.road.bench[1]])
        gf.counter(self.road.hitters[3], plate_appearances_cap=100, plate_appearances=100)
        log = self.open()
        lineup = gf.refresh(log).state[AWAY]["lineup"]
        self.assertEqual(lineup[3]["id"], str(self.road.bench[1].id))
        self.assertIn(spare.name, gf.events(log, Event.DECISION)[0].text)

    def _defense(self, player, defense, throws=None):
        models.Card.objects.filter(player=player, season=gf.CARD_SEASON).update(defense=defense)
        if throws is not None:
            models.Player.objects.filter(pk=player.pk).update(throws=throws)
            player.throws = throws

    def _extra_hitter(self, name, defense):
        player = create_hitter(self.road.team, name, position="3B", defense=defense)
        gf.set_rates([player], gf.HITTER_RATES)
        models.Card.objects.filter(player=player).update(wrc_plus=100.0)
        return player

    def _lefty_bench(self):
        for player in self.road.bench:
            self._defense(player, {}, throws="L")

    def _cap_third(self):
        gf.counter(self.road.hitters[3], plate_appearances_cap=100, plate_appearances=100)

    def test_without_a_depth_chart_the_better_glove_fills_the_open_spot(self):
        self._defense(self.road.bench[1], {"3B": 8.0})
        self._cap_third()
        log = self.open()
        lineup = gf.refresh(log).state[AWAY]["lineup"]
        self.assertEqual(lineup[3]["id"], str(self.road.bench[1].id))
        self.assertEqual(lineup[3]["position"], "3B")
        self.assertEqual([b["id"] for b in lineup].count(str(self.road.bench[1].id)), 1)

    def test_the_pinch_list_beats_a_better_glove_when_that_position_has_no_depth_chart(self):
        spare = self._extra_hitter("Road Spare Bat", {})
        self._defense(self.road.bench[1], {"3B": 9.0})
        self.road.file(pinch_vs_rhp=[spare])
        self._cap_third()
        log = self.open()
        self.assertEqual(gf.refresh(log).state[AWAY]["lineup"][3]["id"], str(spare.id))

    def test_a_roster_player_off_the_bench_fills_a_spot_the_bench_cannot_play(self):
        self._lefty_bench()
        wizard = self._extra_hitter("Road Wizard", {"3B": 6.0})
        self._cap_third()
        result = autoplay.autoplay_game(self.game, self.manager, seeds=self.next_seed)
        self.assertGreater(result.plate_appearances, 0)
        lineup = result.log.state[AWAY]["lineup"]
        self.assertEqual(lineup[3]["id"], str(wizard.id))
        self.assertEqual([b["id"] for b in lineup].count(str(wizard.id)), 1)
        self.assertNotIn(str(self.road.hitters[3].id), [b["id"] for b in lineup])

    def test_a_fill_in_takes_the_spot_instead_of_the_better_glove(self):
        stott, mayo = self.road.hitters[2], self.road.hitters[3]
        self._lefty_bench()
        able = self._extra_hitter("Able Third", {"3B": 1.0})
        zest = self._extra_hitter("Zest Third", {"3B": 12.0})
        plan = plans.find_plan(self.road.team, gf.SEASON, self.game.series.slot.half)
        plan.lineup_fills = {"vs_lhp": {"3B": [able.id]}, "vs_rhp": {"3B": [able.id]}}
        plan.save(update_fields=["lineup_fills"])
        self._cap_third()
        sheet = [p.id for p, _ in plans.game_sheet(self.game)["road"]["lineup"]]
        self.assertEqual(sheet.count(stott.id), 1)
        self.assertNotIn(mayo.id, sheet)
        self.assertIn(able.id, sheet)
        self.assertNotIn(zest.id, sheet)
        log = self.open()
        lineup = gf.refresh(log).state[AWAY]["lineup"]
        ids = [b["id"] for b in lineup]
        self.assertEqual(ids.count(str(stott.id)), 1)
        self.assertEqual(ids.count(str(able.id)), 1)
        self.assertNotIn(str(mayo.id), ids)
        self.assertNotIn(str(zest.id), ids)

    def test_an_open_spot_with_nobody_eligible_still_refuses_to_start(self):
        self._lefty_bench()
        self._cap_third()
        with self.assertRaises(sim_game.GameRefused) as refused:
            self.open()
        message = str(refused.exception)
        self.assertIn("3B", message)
        self.assertIn("no one on the bench can replace him", message)
        self.assertFalse(models.GameLog.objects.exists())

    def test_the_park_is_the_home_teams_venue(self):
        models.Venue.objects.create(
            team=self.home.team, name="Home Park", mlb_team="X", mlb_venue_id="1", mlb_venue_url="u", park_factor=110
        )
        log = self.open()
        state = gf.refresh(log).state
        parks = {p["id"]: p["run_factor"] for p in state["parks"]}
        self.assertEqual(parks[state[HOME]["home_park_id"]], 1.1)
        self.assertEqual(parks[state[AWAY]["home_park_id"]], 1.0, "a team with no venue plays at 1.0")
        neutral = sim_game.matchup(self.play(log))
        models.Venue.objects.filter(team=self.home.team).update(park_factor=100)
        models.GameLog.objects.all().delete()
        models.ScheduleGame.objects.filter(pk=self.game.pk).update(opened_at=None, opening_sheet=None)
        flat = sim_game.matchup(self.play(self.open()))
        self.assertGreater(dict(neutral)["Home run"], dict(flat)["Home run"])

    def test_coors_scores_more_than_the_trop(self):
        coors = self._matchup_at(
            name="Coors Field", park_factor=115, pf_runs=132, pf_1b=110, pf_2b=130, pf_3b=177, pf_hr=119,
        )
        trop = self._matchup_at(
            name="Tropicana Field", park_factor=95, pf_runs=90, pf_1b=98, pf_2b=82, pf_3b=98, pf_hr=95,
        )
        self.assertGreater(coors["Home run"], trop["Home run"])
        self.assertGreater(coors["Double"], trop["Double"])
        self.assertGreater(coors["Single"], trop["Single"])
        self.assertGreater(_run_value(coors), _run_value(trop))

    def _matchup_at(self, **scores):
        name = scores.pop("name")
        venue, _created = models.Venue.objects.update_or_create(
            mlb_venue_id="home-park",
            defaults={
                "team": self.home.team,
                "name": name,
                "mlb_team": "X",
                "mlb_venue_url": "https://example.com/park",
                "pf_1b": None,
                "pf_2b": None,
                "pf_3b": None,
                "pf_hr": None,
                **scores,
            },
        )
        self.home.team.home_field = venue
        self.home.team.save()
        models.GameLog.objects.all().delete()
        models.ScheduleGame.objects.filter(pk=self.game.pk).update(opened_at=None, opening_sheet=None)
        log = self.open()
        state = gf.refresh(log).state
        home_park = next(p for p in state["parks"] if p["id"] == state[HOME]["home_park_id"])
        if scores.get("pf_hr"):
            self.assertEqual(home_park["hr_factor"], scores["pf_hr"] / 100)
        return dict(sim_game.matchup(self.play(log)))


class TwoWaySimTestCase(SimGameTestCase):
    def _file_two_way_at(self, roster, slot, **kwargs):
        """File the club's planned starter into one batting-order slot. slot is the lineup index."""
        two_way = gf.make_two_way(roster.starters[0])
        lineup = roster.lineup()
        displaced = lineup[slot]["player"]
        designated = lineup[8]["player"]
        lineup[slot]["player"] = two_way
        roster.file(lineup_vs_lhp=lineup, lineup_vs_rhp=lineup, **kwargs)
        return two_way, displaced, designated

    def test_a_two_way_starter_hits_and_pitches(self):
        two_way = gf.make_two_way(self.road.starters[0])
        lineup = self.road.lineup()
        lineup[8]["player"] = two_way
        lineup[8]["order"] = 1
        lineup[0]["order"] = 9
        self.road.file(lineup_vs_lhp=lineup, lineup_vs_rhp=lineup)

        log = self.open()
        state = gf.refresh(log).state
        self.assertEqual(state[AWAY]["pitcher_slot"], str(two_way.id))
        self.assertEqual(state[AWAY]["lineup"][0]["id"], str(two_way.id))
        self.assertEqual(state[AWAY]["lineup"][0]["position"], "DH")

        log = self.step(log)
        self.assertEqual(gf.events(log, Event.PLATE_APPEARANCE)[-1].payload["batter"], two_way.id)

        play = self.step_until(
            log,
            lambda p: sim_game.fielding_side(p.state) == AWAY and p.need() is None,
        )
        self.assertEqual(play.state[AWAY]["pitcher_slot"], str(two_way.id))
        log = self.step(log)
        self.assertEqual(gf.events(log, Event.PLATE_APPEARANCE)[-1].payload["pitcher"], two_way.id)

        box = box_score.box_score(gf.refresh(log))
        self.assertTrue(any(line.player == two_way for line in box.batting[AWAY]))
        self.assertTrue(any(line.player == two_way for line in box.pitching[AWAY]))

    def test_a_two_way_player_who_is_not_starting_can_field(self):
        two_way = gf.make_two_way(self.home.starters[1])
        lineup = self.home.lineup()
        lineup[7]["player"] = two_way
        self.home.file(lineup_vs_lhp=lineup, lineup_vs_rhp=lineup)

        log = self.open()
        order = gf.refresh(log).state[HOME]["lineup"]
        self.assertEqual(order[7]["id"], str(two_way.id))
        self.assertEqual(order[7]["position"], "RF")
        self.assertEqual(gf.refresh(log).state[HOME]["pitcher_slot"], str(self.home.starters[0].id))

    def test_a_two_way_starter_filed_in_the_field_hits_as_the_dh(self):
        two_way, _fielder, designated = self._file_two_way_at(self.home, 7)

        log = self.open()
        order = gf.refresh(log).state[HOME]["lineup"]
        self.assertEqual(gf.refresh(log).state[HOME]["pitcher_slot"], str(two_way.id))
        self.assertEqual(order[7]["id"], str(two_way.id))
        self.assertEqual(order[7]["position"], "DH")
        self.assertEqual(order[8]["id"], str(designated.id))
        self.assertEqual(order[8]["position"], "RF")
        decision = next(e for e in gf.events(log, Event.DECISION) if e.payload.get("need") == "two_way")
        self.assertTrue(decision.computer)
        self.assertEqual(decision.side, HOME)
        self.assertIn(two_way.name, decision.text)
        self.assertIn(designated.name, decision.text)
        self.assertIn("RF", decision.text)

    def test_a_two_way_starter_at_a_position_the_dh_cannot_play_brings_in_the_pinch_list(self):
        two_way, _fielder, designated = self._file_two_way_at(
            self.home, 4, pinch_vs_rhp=[self.home.bench[1]], pinch_vs_lhp=[self.home.bench[0]],
        )

        log = self.open()
        order = gf.refresh(log).state[HOME]["lineup"]
        self.assertEqual(order[4]["id"], str(two_way.id))
        self.assertEqual(order[4]["position"], "DH")
        self.assertEqual(order[8]["id"], str(self.home.bench[1].id))
        self.assertEqual(order[8]["position"], "SS")
        decision = next(e for e in gf.events(log, Event.DECISION) if e.payload.get("need") == "two_way")
        self.assertIn(designated.name, decision.text)
        self.assertIn("cannot play SS", decision.text)
        self.assertIn(self.home.bench[1].name, decision.text)
        self.assertNotIn(str(designated.id), [batter["id"] for batter in order])

    def test_a_two_way_starter_with_nobody_for_his_position_refuses_the_opening(self):
        for player in self.home.bench:
            player.throws = "L"
            player.save(update_fields=["throws"])
        two_way, _fielder, _designated = self._file_two_way_at(self.home, 4)

        with self.assertRaises(sim_game.GameRefused) as refused:
            self.open()
        self.assertIn(two_way.name, str(refused.exception))
        self.assertIn("nobody can play SS", str(refused.exception))
        self.assertFalse(models.GameLog.objects.exists())
        self.game.refresh_from_db()
        self.assertIsNone(self.game.opened_at)

    def test_a_pregame_lineup_that_fields_the_starter_moves_him_to_dh(self):
        two_way = gf.make_two_way(self.road.starters[0])
        log = self.open()
        entries = self.road.lineup()
        designated = entries[8]["player"]
        entries[7]["player"] = two_way
        sim_game.change_lineup(log, self.manager, AWAY, entries, self.play(log).sequence, seeds=self.next_seed)

        order = self.play(log).state[AWAY]["lineup"]
        self.assertEqual(self.play(log).state[AWAY]["pitcher_slot"], str(two_way.id))
        self.assertEqual(order[7]["id"], str(two_way.id))
        self.assertEqual(order[7]["position"], "DH")
        self.assertEqual(order[8]["id"], str(designated.id))
        self.assertEqual(order[8]["position"], "RF")


class PlayingTestCase(SimGameTestCase):
    def test_the_first_pitch_waits_until_each_held_lineup_is_accepted(self):
        log = sim_game.open_game(self.game, self.tester, (AWAY, HOME), seeds=self.next_seed)
        with self.assertRaises(sim_game.GameRefused) as refused:
            sim_game.step(log, self.tester, sim_game.Play(log).sequence, seeds=self.next_seed)
        self.assertIn("Proceed with this lineup", str(refused.exception))

        sim_game.confirm_lineup(log, self.tester, AWAY, sim_game.Play(log).sequence)
        with self.assertRaises(sim_game.GameRefused) as refused:
            sim_game.step(gf.refresh(log), self.tester, sim_game.Play(gf.refresh(log)).sequence, seeds=self.next_seed)
        self.assertIn("Proceed with this lineup", str(refused.exception))

        sim_game.confirm_lineup(gf.refresh(log), self.tester, HOME, sim_game.Play(gf.refresh(log)).sequence)
        sim_game.step(gf.refresh(log), self.tester, sim_game.Play(gf.refresh(log)).sequence, seeds=self.next_seed)
        self.assertTrue(sim_game.Play(gf.refresh(log)).fold.first_pitch)

    def test_a_game_plays_to_a_final_with_a_box_score_and_the_schedule_marked(self):
        log = gf.play_out(self.open(), self.manager, self.next_seed)
        self.game.refresh_from_db()
        state = log.state
        self.assertEqual(state["status"], "final")
        self.assertEqual((self.game.road_score, self.game.home_score), (state["score"]["away"], state["score"]["home"]))
        self.assertTrue(self.game.is_played)

        pas = gf.events(log, Event.PLATE_APPEARANCE)
        self.assertEqual(len(pas), len(state["results"]))
        self.assertTrue(all(e.seed is not None for e in pas))
        sequences = [e.sequence for e in gf.events(log)]
        self.assertEqual(sequences, list(range(1, len(sequences) + 1)))
        self.assertEqual(gf.events(log)[-1].kind, Event.FINAL)

        box = box_score.box_score(log)
        self.assertTrue(box.final)
        for side in (AWAY, HOME):
            self.assertEqual(box.totals[side]["r"], state["score"][side])
            self.assertEqual(box.batting_totals[side]["r"], state["score"][side])
            self.assertEqual(sum(line.r for line in box.pitching[sim_game.other_side(side)]), state["score"][side])
            line_runs = sum(r for r in box.line[side] if r not in ("X", "-"))
            self.assertEqual(line_runs, state["score"][side])
            self.assertEqual(box.line[side][: len(state["line_score"][side])], state["line_score"][side][: len(box.line[side])])
            self.assertEqual(box.totals[side]["h"], box.batting_totals[side]["h"])
            outs = sum(line.outs for line in box.pitching[side])
            self.assertGreaterEqual(outs, 24)
        reached = [e for e in pas if e.payload["result"]["outcome"] == "reached_on_error"]
        for event in reached:
            self.assertIn("reached on an error by", event.text)
            self.assertIsNotNone(event.payload["result"]["fielding"]["error"])
        for side in (AWAY, HOME):
            charged = [e for e in reached if box_score.other(e.payload["batting"]) == side]
            self.assertEqual(box.totals[side]["e"], len(charged))
        self.assertIsNotNone(box.win)
        self.assertIsNotNone(box.loss)

    def test_resuming_after_the_state_is_discarded_rebuilds_it_from_the_log(self):
        log = self.open()
        for _ in range(12):
            log = self.step(log)
        kept = log.state
        models.GameLog.objects.filter(pk=log.pk).update(state=None, state_sequence=0)
        log = gf.refresh(log)
        self.assertIsNone(log.state)
        self.assertEqual(self.play(log).state, kept)
        log = self.step(log)
        self.assertEqual(len(log.state["results"]), 13)
        self.assertEqual(log.state["results"][:12], kept["results"])

    def test_replaying_the_log_gives_the_identical_final(self):
        log = gf.play_out(self.open(), self.manager, self.next_seed)
        self.assertEqual(sim_game.replay(gf.events(log)), log.state)

    def test_a_duplicate_step_plays_nothing(self):
        log = self.open()
        position = self.play(log).sequence
        sim_game.step(log, self.manager, position, seeds=self.next_seed)
        count = models.GameEvent.objects.count()
        pa_total = sum(models.UsageCounter.objects.values_list("plate_appearances", flat=True))
        with self.assertRaises(sim_game.GameRefused) as refused:
            sim_game.step(log, self.manager, position, seeds=self.next_seed)
        self.assertIn("moved on", str(refused.exception))
        self.assertEqual(models.GameEvent.objects.count(), count)
        self.assertEqual(sum(models.UsageCounter.objects.values_list("plate_appearances", flat=True)), pa_total)
        self.assertEqual(len(gf.refresh(log).state["results"]), 1)

    def test_every_plate_appearance_is_counted_in_the_usage_ledger(self):
        log = self.open()
        for _ in range(6):
            log = self.step(log)
        pas = gf.events(log, Event.PLATE_APPEARANCE)
        completed = [e for e in pas if e.payload["result"]["batter_completed"]]
        self.assertEqual(
            sum(models.UsageAppearance.objects.filter(game=self.game).values_list("plate_appearances", flat=True)),
            len(completed),
        )
        starter = models.UsageAppearance.objects.get(game=self.game, player=self.home.starters[0])
        self.assertTrue(starter.started)
        self.assertEqual(starter.batters_faced, sum(1 for e in completed if e.payload["batting"] == AWAY))

    def test_a_removed_pitcher_cannot_re_enter(self):
        log = self.open()
        play = self.step_until(log, lambda p: p.fold.first_pitch and sim_game.fielding_side(p.state) == AWAY)
        starter = self.road.starters[0]
        sim_game.change_pitcher(log, self.manager, AWAY, self.road.relievers[0], play.sequence, seeds=self.next_seed)
        play = self.play(log)
        self.assertEqual(play.state[AWAY]["pitcher_slot"], str(self.road.relievers[0].id))
        with self.assertRaises(sim_game.GameRefused) as refused:
            sim_game.change_pitcher(log, self.manager, AWAY, starter, play.sequence, seeds=self.next_seed)
        self.assertIn("cannot re-enter", str(refused.exception))

    def test_a_human_cannot_bring_in_a_capped_pitcher(self):
        capped = self.road.relievers[0]
        row = gf.counter(capped)
        gf.counter(capped, outs=row.innings_cap_outs)
        log = self.open()
        play = self.step_until(log, lambda p: p.fold.first_pitch and sim_game.fielding_side(p.state) == AWAY)
        with self.assertRaises(sim_game.GameRefused) as refused:
            sim_game.change_pitcher(log, self.manager, AWAY, capped, play.sequence, seeds=self.next_seed)
        self.assertIn("no innings left", str(refused.exception))
        self.assertEqual(self.play(log).state[AWAY]["pitcher_slot"], str(self.road.starters[0].id))

    def test_a_rotation_starter_is_not_offered_in_relief(self):
        log = self.open(user=self.tester, seats=(AWAY, HOME))
        offered = {option.player.id for option in self.play(log).relief_choices(HOME)}
        for starter in self.home.starters:
            self.assertNotIn(starter.id, offered)
        self.assertIn(self.home.relievers[0].id, offered)
        self.assertIn(self.home.swingman.id, offered, "a swingman filed only in the pen is a reliever")

    def test_a_starter_left_off_the_rotation_can_relieve_when_he_pitched_in_relief(self):
        spare = self.home.starters[4]
        stats = models.PlayerStatSeason.objects.get(player=spare, season=gf.CARD_SEASON, classification="1-mlb")
        stats.pitch_stats = {**stats.pitch_stats, "relief_minusip": "10.0"}
        stats.save()
        self.home.file(rotation=self.home.starters[:4])
        log = self.open(user=self.tester, seats=(AWAY, HOME))
        offered = {option.player.id: option for option in self.play(log).relief_choices(HOME)}
        self.assertTrue(offered[spare.id].legal)
        for starter in self.home.starters[:4]:
            self.assertNotIn(starter.id, offered)

    def test_a_starter_who_did_not_pitch_in_relief_is_not_listed_in_the_bullpen(self):
        spare = self.home.starters[4]
        self.home.file(rotation=self.home.starters[:4])
        log = self.open(user=self.tester, seats=(AWAY, HOME))
        offered = {option.player.id for option in self.play(log).relief_choices(HOME)}
        self.assertNotIn(spare.id, offered)
        for starter in self.home.starters[:4]:
            self.assertNotIn(starter.id, offered)

    def test_one_relief_appearance_in_the_window_lists_him_in_the_bullpen(self):
        spare = self.home.starters[4]
        models.PlayerStatSeason.objects.create(
            player=spare,
            season=gf.CARD_SEASON - 2,
            classification="1-mlb",
            pitch_stats={"g": 1, "gs": 0, "ip": "0.0", "relief_minusip": 0},
        )
        self.home.file(rotation=self.home.starters[:4])
        log = self.open(user=self.tester, seats=(AWAY, HOME))
        offered = {option.player.id: option for option in self.play(log).relief_choices(HOME)}
        self.assertTrue(offered[spare.id].legal)
        for starter in self.home.starters[:4]:
            self.assertNotIn(starter.id, offered)

    def test_the_designated_starter_mirp_can_relieve_and_other_pure_starters_cannot(self):
        pure = {"g": 28, "gs": 28, "ip": "160.0", "start_minusip": "160.0"}
        named = create_pitcher(self.home.team, "Named Mirp", stats=pure)
        other = create_pitcher(self.home.team, "Other Pure", stats=pure)
        for player in (named, other):
            models.Card.objects.filter(player=player).update(fatigue=gf.STARTER_FATIGUE)
        plan = plans.find_plan(self.home.team, gf.SEASON, 1)
        plans.save_bullpen(
            plan,
            closer=plan.closer,
            sirp=list(models.Player.objects.filter(pk__in=plan.sirp)),
            mirp=list(models.Player.objects.filter(pk__in=plan.mirp)),
            starter_mirp=named,
        )
        log = self.open(user=self.tester, seats=(AWAY, HOME))
        offered = {option.player.id: option for option in self.play(log).relief_choices(HOME)}
        self.assertIn(named.id, offered)
        self.assertTrue(offered[named.id].legal)
        self.assertNotIn(other.id, offered)
        for starter in self.home.starters:
            self.assertNotIn(starter.id, offered)
        play = self.step_until(
            log, lambda p: p.fold.first_pitch and sim_game.fielding_side(p.state) == HOME, user=self.tester
        )
        sim_game.change_pitcher(log, self.tester, HOME, named, play.sequence, seeds=self.next_seed)
        self.assertEqual(self.play(log).state[HOME]["pitcher_slot"], str(named.id))

    def test_with_the_rule_off_a_starter_left_off_the_rotation_can_relieve(self):
        row = league.load()
        row.starter_relief_rule = False
        row.save()
        spare = self.home.starters[4]
        self.home.file(rotation=self.home.starters[:4])
        log = self.open(user=self.tester, seats=(AWAY, HOME))
        offered = {option.player.id: option for option in self.play(log).relief_choices(HOME)}
        self.assertTrue(offered[spare.id].legal)

    def test_a_swingman_in_the_rotation_appears_only_when_designated_a_reliever(self):
        swingman = self.home.swingman
        self.home.file(rotation=self.home.starters + [swingman], mirp=[])
        log = self.open(user=self.tester, seats=(AWAY, HOME))
        self.assertNotIn(swingman.id, {option.player.id for option in self.play(log).relief_choices(HOME)})
        play = self.step_until(
            log, lambda p: p.fold.first_pitch and sim_game.fielding_side(p.state) == HOME, user=self.tester
        )
        with self.assertRaises(sim_game.GameRefused) as refused:
            sim_game.change_pitcher(log, self.tester, HOME, swingman, play.sequence, seeds=self.next_seed)
        self.assertIn("rotation", str(refused.exception))
        usage.set_swingman_designation(swingman, gf.SEASON, usage.BULLPEN)
        self.assertIn(swingman.id, {option.player.id for option in self.play(log).relief_choices(HOME)})
        sim_game.change_pitcher(log, self.tester, HOME, swingman, self.play(log).sequence, seeds=self.next_seed)
        self.assertEqual(self.play(log).state[HOME]["pitcher_slot"], str(swingman.id))

    def test_a_human_whose_pen_is_spent_is_not_handed_a_rotation_starter(self):
        gf.counter(self.home.starters[0], innings_cap_outs=3)
        for pitcher in self.home.relievers + [self.home.swingman] + self.home.starters[1:]:
            gf.spend_season(pitcher)
        log = self.open(user=self.tester, seats=(AWAY, HOME))
        play = self.play(log)
        with self.assertLogs("ulmg.usage", level="WARNING") as logged:
            for _ in range(80):
                if play.fold.pause is not None or play.fold.final or play.need() is not None:
                    break
                self.step(log, user=self.tester)
                play = self.play(log)
        self.assertIn("has no legal pitcher", logged.output[0])
        self.assertIsNotNone(play.fold.pause)
        self.assertEqual(play.fold.pause["side"], HOME)
        self.assertIn("no legal pitcher", play.fold.pause["reason"])
        self.assertEqual(play.state[HOME]["pitcher_slot"], str(self.home.starters[0].id))

    def test_a_human_cannot_put_a_capped_batter_in_his_lineup(self):
        capped = self.road.bench[0]
        gf.counter(capped, plate_appearances_cap=40, plate_appearances=40)
        log = self.open()
        entries = self.road.lineup()
        entries[3] = {"order": 4, "player": capped, "position": "3B"}
        with self.assertRaises(sim_game.GameRefused) as refused:
            sim_game.change_lineup(log, self.manager, AWAY, entries, self.play(log).sequence, seeds=self.next_seed)
        self.assertIn("all 40 of his plate appearances", str(refused.exception))

    def _hitter_off_both_rosters(self, name, *, cap, used):
        """A hitter still on the club, on neither the 30-man nor AAA, with a counter set by hand."""
        player = create_hitter(
            self.road.team, name, position="3B", defense={"3B": 1.0}, roster=False
        )
        gf.set_rates([player], gf.HITTER_RATES)
        models.Card.objects.filter(player=player).update(wrc_plus=100.0)
        gf.counter(player, plate_appearances_cap=cap, plate_appearances=used)
        player.refresh_from_db()
        self.assertFalse(player.is_ulmg_mlb_roster)
        self.assertFalse(player.is_ulmg_aaa_roster)
        return player

    def test_a_hitter_with_plate_appearances_left_can_be_added_and_can_fill_in(self):
        # 454 to spend and 17 used is 437 left. Spending some is not spending all.
        # A hitter who has used his whole cap stays off the roster.
        mayo = self._hitter_off_both_rosters("Coby Mayo", cap=454, used=17)
        spent = self._hitter_off_both_rosters("Spent Bat", cap=17, used=17)
        roster_ids = roster_moves.game_roster_ids(self.road.team, self.game)
        self.assertIn(mayo.id, roster_ids)
        self.assertNotIn(spent.id, roster_ids)
        offered = {player.id: player for player in plans.lineup_hitters(roster_ids)}
        self.assertIn(mayo.id, offered)
        self.assertNotIn(spent.id, offered)
        form = sim_game.lineup_form(gf.SEASON, roster_ids, [])
        labels = {hitter["id"]: hitter["pa_left"] for hitter in form["hitters"]}
        self.assertEqual(labels[mayo.id], "437 PA left")

        log = self.open()
        entries = self.road.lineup()
        entries[3] = {"order": 4, "player": mayo, "position": "3B"}
        sim_game.change_lineup(log, self.manager, AWAY, entries, self.play(log).sequence, seeds=self.next_seed)
        self.assertEqual(self.play(log).state[AWAY]["lineup"][3]["id"], str(mayo.id))

    def test_the_computer_uses_a_hitter_with_plate_appearances_left_as_the_fill(self):
        mayo = self._hitter_off_both_rosters("Coby Mayo", cap=454, used=17)
        for player in self.road.bench:
            gf.counter(player, plate_appearances_cap=40, plate_appearances=40)
        gf.counter(self.road.hitters[3], plate_appearances_cap=100, plate_appearances=100)
        log = self.open()
        self.assertEqual(gf.refresh(log).state[AWAY]["lineup"][3]["id"], str(mayo.id))

    def test_the_visitor_changes_his_lineup_for_this_game_only_before_the_first_pitch(self):
        log = self.open()
        entries = self.road.lineup()
        entries[3] = {"order": 4, "player": self.road.bench[1], "position": "3B"}
        sim_game.change_lineup(log, self.manager, AWAY, entries, self.play(log).sequence, seeds=self.next_seed)
        play = self.play(log)
        self.assertEqual(play.state[AWAY]["lineup"][3]["id"], str(self.road.bench[1].id))
        plan = plans.find_plan(self.road.team, gf.SEASON, 1)
        self.assertNotIn(self.road.bench[1].id, [e["player"] for e in plan.lineup_vs_rhp])
        self.step(log)
        with self.assertRaises(sim_game.GameRefused):
            sim_game.change_lineup(log, self.manager, AWAY, self.road.lineup(), self.play(log).sequence, seeds=self.next_seed)

    def test_a_batter_who_runs_out_mid_game_is_replaced_in_his_slot_before_he_bats_again(self):
        second = self.road.hitters[1]
        gf.counter(second, plate_appearances_cap=1, plate_appearances=0)
        log = self.open()
        self.step_until(log, lambda p: any(e.payload.get("batter") == second.id for e in p.events))
        play = self.step_until(log, lambda p: p.need() is not None and p.need().side == AWAY)
        need = play.need()
        self.assertEqual(need.kind, sim_game.BATTER_NEED)
        self.assertEqual(need.slot, 1)
        self.assertEqual(need.player, second)
        with self.assertRaises(sim_game.GameRefused) as refused:
            sim_game.step(log, self.manager, play.sequence, seeds=self.next_seed)
        self.assertIn(second.name, str(refused.exception))
        replacement = self.road.bench[0]
        sim_game.replace_batter(log, self.manager, AWAY, replacement, play.sequence, seeds=self.next_seed)
        play = self.play(log)
        slot = play.state[AWAY]["lineup"][1]
        self.assertEqual((slot["id"], slot["position"]), (str(replacement.id), "1B"))
        self.assertIn(str(second.id), play.state[AWAY]["unavailable"])
        log = self.step(log)
        self.assertEqual(gf.events(log, Event.PLATE_APPEARANCE)[-1].payload["batter"], replacement.id)

    def test_an_opened_game_keeps_the_pinch_list_it_opened_with(self):
        first, later = self.home.bench[1], self.home.bench[0]
        self.home.file(pinch_vs_rhp=[first])
        leadoff = self.home.hitters[1]
        gf.counter(leadoff, plate_appearances_cap=1, plate_appearances=0)
        log = self.open()
        self.home.file(pinch_vs_rhp=[later])
        self.step_until(log, lambda p: any(e.kind == Event.SUBSTITUTION and e.computer for e in p.events))
        substitution = gf.events(log, Event.SUBSTITUTION)[0]
        self.assertTrue(substitution.computer)
        self.assertEqual(substitution.side, HOME)
        self.assertEqual(substitution.payload["player"], first.id)
        self.assertEqual(substitution.payload["replaced"], leadoff.id)

    def test_the_home_computer_replaces_a_batter_who_runs_out_from_its_bench_order(self):
        leadoff = self.home.hitters[1]
        gf.counter(leadoff, plate_appearances_cap=1, plate_appearances=0)
        gf.counter(self.home.bench[0], plate_appearances_cap=5, plate_appearances=5)
        log = self.open()
        self.step_until(log, lambda p: any(e.kind == Event.SUBSTITUTION for e in p.events))
        substitution = gf.events(log, Event.SUBSTITUTION)[0]
        self.assertTrue(substitution.computer)
        self.assertEqual(substitution.side, HOME)
        self.assertEqual(substitution.payload["player"], self.home.bench[1].id)
        self.assertEqual(substitution.payload["replaced"], leadoff.id)
        self.assertIn(self.home.bench[0].name, gf.events(log, Event.DECISION)[-1].text)

    def test_the_home_computer_passes_over_a_capped_reliever(self):
        middle = self.home.swingman
        row = gf.counter(middle)
        gf.counter(middle, outs=usage.season_innings_cap(row))
        log = self.open()
        self.step_until(log, self.pitched_at_least(self.home.starters[0], 3, HOME))
        log = self.bring_in_the_pen(log, HOME)
        change = gf.events(log, Event.PITCHING_CHANGE)[0]
        self.assertTrue(change.computer)
        self.assertEqual(
            change.payload["pitcher"], self.home.relievers[1].id, "a single-inning arm is next when multi-inning relief is spent"
        )
        decision = gf.events(log, Event.DECISION)[-1]
        self.assertIn(middle.name, decision.text)
        self.assertIn("no innings left", decision.text)

    def test_pitch_around_raises_the_walk_rate_for_that_plate_appearance(self):
        rates = dict(gf.HITTER_RATES)
        raised = sim_game.pitch_around(rates)
        self.assertAlmostEqual(raised["bb"], rates["bb"] * sim_game.PITCH_AROUND_BB_MULT)
        self.assertAlmostEqual(sum(raised.values()), 1.0)
        scale = (1 - raised["bb"]) / (1 - rates["bb"])
        self.assertAlmostEqual(raised["k"], rates["k"] * scale)

        log = self.open()
        play = self.step_until(log, lambda p: p.fold.first_pitch and sim_game.fielding_side(p.state) == AWAY)
        sim_game.step(log, self.manager, play.sequence, call=sim_game.PITCH_AROUND, seeds=self.next_seed)
        pa = gf.events(log, Event.PLATE_APPEARANCE)[-1]
        self.assertTrue(pa.payload["inputs"]["pitch_around"])
        self.assertAlmostEqual(pa.payload["inputs"]["hitter_rates"]["bb"], gf.HITTER_RATES["bb"] * 2)
        self.assertEqual(gf.events(log, Event.CALL)[-1].payload, {"call": sim_game.PITCH_AROUND})

    def test_a_call_belongs_to_the_side_that_makes_it(self):
        log = self.open()
        with self.assertRaises(sim_game.GameRefused) as refused:
            sim_game.step(log, self.manager, self.play(log).sequence, call=sim_game.PITCH_AROUND, seeds=self.next_seed)
        self.assertIn("call to make", str(refused.exception))
        sim_game.step(log, self.manager, self.play(log).sequence, call="bunt", seeds=self.next_seed)
        pa = gf.events(log, Event.PLATE_APPEARANCE)[-1]
        self.assertEqual(pa.payload["inputs"]["call"], "bunt")
        self.assertIn(pa.payload["result"]["outcome"], ("bunt_single", "bunt_sacrifice", "bunt_out"))

    def test_a_side_with_no_legal_pitcher_pauses_until_an_override(self):
        gf.counter(self.home.starters[0], innings_cap_outs=3)
        for pitcher in self.home.starters[1:] + self.home.relievers + [self.home.swingman]:
            gf.spend_season(pitcher)
        log = self.open()
        with self.assertLogs("ulmg.usage", level="WARNING") as logged:
            play = self.step_until(log, lambda p: p.fold.pause is not None)
        self.assertIn("has no legal pitcher", logged.output[0])
        self.assertEqual(play.fold.pause["side"], HOME)
        pause = models.UsagePause.objects.get(game=self.game)
        self.assertTrue(pause.is_open)
        with self.assertRaises(sim_game.GameRefused) as refused:
            sim_game.step(log, self.manager, play.sequence, seeds=self.next_seed)
        self.assertIn("paused", str(refused.exception))

        commissioner = models.User.objects.create_superuser(username="commish")
        usage.grant_override(commissioner, self.home.relievers[0], self.game, models.UsageOverride.SEASON_INNINGS, "test")
        sim_game.check_pause(log, self.manager, play.sequence, seeds=self.next_seed)
        play = self.play(log)
        self.assertIsNone(play.fold.pause)
        self.assertEqual(play.state[HOME]["pitcher_slot"], str(self.home.relievers[0].id))
        pause.refresh_from_db()
        self.assertFalse(pause.is_open)

    def test_a_roster_move_during_the_game_is_logged_and_the_call_up_can_play(self):
        call_up = models.Player.objects.create(
            name="Call Up", position="P", level="V", team=self.road.team, throws="R", is_ulmg_mlb_roster=False,
            carded_seasons=[gf.CARD_SEASON],
        )
        models.PlayerStatSeason.objects.create(
            player=call_up, season=gf.CARD_SEASON, classification="1-mlb", pitch_stats=dict(gf.plan_fixtures.RELIEVER_STATS)
        )
        models.Card.objects.create(
            player=call_up, season=gf.CARD_SEASON, batters_faced=300,
            pitcher_rates={"k": 0.25, "bb": 0.07, "hbp": 0.01, "h": 0.2, "hr": 0.03}, fatigue=gf.RELIEVER_FATIGUE,
        )
        log = self.open()
        play = self.step_until(log, lambda p: p.fold.first_pitch and sim_game.fielding_side(p.state) == AWAY)
        sim_game.make_roster_move(
            log, self.manager, AWAY, call_up, self.road.starters[4], play.sequence, seeds=self.next_seed
        )
        move = gf.events(log, Event.ROSTER_MOVE)[0]
        self.assertEqual(move.payload["up"], call_up.id)
        self.assertEqual(move.user, self.manager)
        play = self.play(log)
        sim_game.change_pitcher(log, self.manager, AWAY, call_up, play.sequence, seeds=self.next_seed)
        self.assertEqual(self.play(log).state[AWAY]["pitcher_slot"], str(call_up.id))

    def test_a_stale_pitching_change_plays_nothing(self):
        log = self.open()
        play = self.step_until(log, lambda p: p.fold.first_pitch and sim_game.fielding_side(p.state) == AWAY)
        with self.assertRaises(sim_game.GameRefused):
            sim_game.change_pitcher(log, self.manager, AWAY, self.road.relievers[0], play.sequence - 1, seeds=self.next_seed)
        self.assertEqual(self.play(log).sequence, play.sequence)


class QueryCountTestCase(SimGameTestCase):
    # Each action reads the ledger, the rosters' players and their cards once instead of once per
    # check: a plate appearance made 55-64 queries before, 44-49 after.
    STEP_QUERY_LIMIT = 50

    def test_a_plate_appearance_stays_within_its_query_budget(self):
        log = self.step(self.open())
        counts = []
        for _ in range(12):
            play = self.play(log)
            with CaptureQueriesContext(connection) as queries:
                sim_game.step(log, self.manager, play.sequence, seeds=self.next_seed)
            counts.append(len(queries))
            log = gf.refresh(log)
        self.assertEqual(len(log.state["results"]), 13)
        self.assertLessEqual(max(counts), self.STEP_QUERY_LIMIT, msg=f"queries per step: {counts}")


class DecisionsTestCase(SimGameTestCase):
    """Games whose runs are certain: every hitter strikes out except the ones given home-run rates."""

    def setUp(self):
        super().setUp()
        gf.set_rates(self.road.hitters + self.road.bench + self.home.hitters + self.home.bench, gf.STRIKEOUT_RATES)

    def test_win_loss_and_save_in_a_save_situation(self):
        # The home leadoff man homers in the 1st, 4th and 7th: 3-0. The computer pulls the starter for the 9th.
        gf.set_rates([self.home.hitters[0]], gf.HOME_RUN_RATES)
        starter = self.home.starters[0]
        models.Card.objects.filter(player=starter).update(
            fatigue=dict(gf.STARTER_FATIGUE, start_batters=110.0, relief_batters=110.0)
        )
        log = self.open()
        self.step_until(
            log,
            lambda p: p.state["inning"] == 9 and p.state["half"] == "top" and p.state[HOME]["pitcher_slot"] == str(starter.id),
        )
        log = self.bring_in_the_pen(log, HOME)
        log = gf.play_out(log, self.manager, self.next_seed)
        self.assertEqual(log.state["score"], {"away": 0, "home": 3})
        box = box_score.box_score(log)
        self.assertGreater(len(box.pitching[HOME]), 1)
        self.assertGreaterEqual(box.pitching[HOME][0].outs, box_score.STARTER_WIN_OUTS)
        self.assertEqual(box.win, self.home.starters[0])
        self.assertEqual(box.loss, self.road.starters[0])
        finisher = box.pitching[HOME][-1]
        self.assertGreaterEqual(finisher.outs, 3)
        self.assertEqual(box.save, finisher.player)
        self.assertEqual((box.pitching[AWAY][0].r, box.pitching[AWAY][0].er), (3, 3))
        self.assertEqual(box.line[HOME][-1], "X", "home leads after the top of the 9th and does not bat")
        leadoff = box.batting[HOME][0]
        self.assertEqual((leadoff.ab, leadoff.h, leadoff.hr, leadoff.r, leadoff.rbi), (3, 3, 3, 3, 3))

    def test_a_starter_short_of_five_innings_gives_the_win_to_the_most_effective_reliever(self):
        gf.set_rates([self.home.hitters[0]], gf.HOME_RUN_RATES)
        starter = self.home.starters[0]
        log = self.open()
        self.step_until(log, self.pitched_at_least(starter, 6, HOME))
        log = self.bring_in_the_pen(log, HOME)
        log = gf.play_out(log, self.manager, self.next_seed)
        box = box_score.box_score(log)
        starter = box.pitching[HOME][0]
        self.assertEqual(starter.outs, 6)
        relievers = box.pitching[HOME][1:]
        lead_outs = {line.player.id: 0 for line in relievers}
        for event in gf.events(log, Event.PLATE_APPEARANCE):
            before = event.payload["before"]["score"]
            pitcher = event.payload["pitcher"]
            if event.payload["batting"] == AWAY and before["home"] > before["away"] and pitcher in lead_outs:
                lead_outs[pitcher] += event.payload["result"]["change"]["outs_added"]
        best = max(lead_outs.values())
        expected = next(line.player for line in relievers if lead_outs[line.player.id] == best)
        self.assertEqual(box.win, expected)
        self.assertNotEqual(box.win, starter.player)

    def test_the_placed_extra_inning_runner_scores_an_unearned_run(self):
        gf.set_rates([self.road.bench[0]], gf.HOME_RUN_RATES)
        models.Card.objects.filter(player=self.road.bench[0]).update(defense={"C": 0.0})
        log = self.open()
        play = self.step_until(log, lambda p: p.state["inning"] == 10)
        self.assertEqual(play.state["half"], "top")
        ghost = int(play.state["bases"]["second"])
        leadoff = models.Player.objects.get(pk=int(sim_game.current_batter_id(play.state)))
        gf.counter(leadoff, plate_appearances_cap=1, plate_appearances=1)
        sim_game.replace_batter(log, self.manager, AWAY, self.road.bench[0], play.sequence, seeds=self.next_seed)
        log = gf.play_out(log, self.manager, self.next_seed)
        self.assertEqual(log.state["score"], {"away": 2, "home": 0})
        box = box_score.box_score(log)
        charged = [line for line in box.pitching[HOME] if line.r]
        self.assertEqual(len(charged), 1)
        self.assertEqual((charged[0].r, charged[0].er), (2, 1))
        self.assertEqual(box.loss, charged[0].player)
        ghost_line = next(line for line in box.batting[AWAY] if line.player.id == ghost)
        self.assertEqual(ghost_line.r, 1)
        completed = sum(
            1
            for e in gf.events(log, Event.PLATE_APPEARANCE)
            if e.payload["batter"] == ghost and e.payload["result"]["batter_completed"]
        )
        recorded = models.UsageAppearance.objects.get(game=self.game, player_id=ghost).plate_appearances
        self.assertEqual(recorded, completed, "being placed on second used no plate appearance")


class SeatsTestCase(SimGameTestCase):
    def test_a_tester_plays_the_home_seat_against_the_visitors_computer(self):
        log = self.open(self.tester, seats=(HOME,))
        seats = {e.side: e.user for e in gf.events(log, Event.SEAT)}
        self.assertEqual(seats, {AWAY: None, HOME: self.tester})
        self.step(log, self.tester)
        pa = gf.events(log, Event.PLATE_APPEARANCE)[0]
        self.assertEqual(pa.user, self.tester)
        self.assertIsNone(pa.payload["inputs"]["call"], "the visitors' computer makes its own offensive call")
        sim_game.step(log, self.tester, self.play(log).sequence, call=sim_game.PITCH_AROUND, seeds=self.next_seed)
        with self.assertRaises(sim_game.GameRefused):
            sim_game.step(log, self.tester, self.play(log).sequence, call="bunt", seeds=self.next_seed)
        sim_game.change_pitcher(log, self.tester, HOME, self.home.relievers[1], self.play(log).sequence, seeds=self.next_seed)
        change = gf.events(log, Event.PITCHING_CHANGE)[-1]
        self.assertEqual((change.user, change.computer, change.side), (self.tester, False, HOME))
        with self.assertRaises(sim_game.GameRefused):
            sim_game.change_pitcher(
                log, self.manager, HOME, self.home.relievers[0], self.play(log).sequence, seeds=self.next_seed
            )

    def test_a_tester_plays_both_seats_through_a_final(self):
        # A short season cap is what makes him change pitchers. Outing innings do not.
        gf.counter(self.home.starters[0], innings_cap_outs=6)
        gf.counter(self.road.starters[0], innings_cap_outs=6)
        log = self.open(self.tester, seats=(AWAY, HOME))
        log = gf.play_out(log, self.tester, self.next_seed)
        self.assertEqual(log.state["status"], "final")
        changes = gf.events(log, Event.PITCHING_CHANGE)
        self.assertTrue(changes)
        self.assertTrue(all(not e.computer and e.user == self.tester for e in changes))
        self.assertFalse(gf.events(log, Event.DECISION), "with both seats held the computer decides nothing")
        self.assertEqual({e.user for e in gf.events(log, Event.PLATE_APPEARANCE)}, {self.tester})
        self.game.refresh_from_db()
        self.assertTrue(self.game.is_played)

    def test_a_manager_is_refused_the_home_seat(self):
        with self.assertRaises(sim_game.GameRefused) as refused:
            self.open(self.manager, seats=(HOME,))
        self.assertIn("visiting side", str(refused.exception))
        with self.assertRaises(sim_game.GameRefused):
            self.open(self.manager, seats=(AWAY, HOME))
        self.assertFalse(models.GameLog.objects.exists())
        log = self.open(self.manager, seats=(AWAY,))
        with self.assertRaises(sim_game.GameRefused) as refused:
            sim_game.take_seat(log, self.manager, HOME, self.play(log).sequence, seeds=self.next_seed)
        self.assertIn("visiting side", str(refused.exception))

    def test_a_manager_who_is_not_staff_opens_another_teams_next_road_game(self):
        self.assertFalse(self.other_manager.is_staff)
        self.assertEqual(sim_game.open_seat_choices(self.other_manager, self.game), [(AWAY,)])
        log = self.open(self.other_manager, seats=(AWAY,))
        self.assertEqual(self.play(log).fold.seats[AWAY], self.other_manager.id)
        self.assertIsNone(self.play(log).fold.seats[HOME])

    def test_a_manager_opens_only_his_next_unplayed_road_game(self):
        later = (
            models.ScheduleGame.objects.filter(series__road_team=self.road.team, series__slot__season=gf.SEASON)
            .exclude(pk=self.game.pk)
            .order_by("day")
            .first()
        )
        self.assertEqual(sim_game.open_seat_choices(self.manager, later), [])
        self.assertEqual(sim_game.open_seat_choices(self.manager, self.game), [(AWAY,)])
        self.assertEqual(len(sim_game.open_seat_choices(self.tester, later)), 3)

    def test_the_log_names_the_user_in_each_seat_as_seats_change(self):
        log = self.open(self.tester, seats=(HOME,))
        sim_game.take_seat(log, self.manager, AWAY, self.play(log).sequence, seeds=self.next_seed)
        sim_game.leave_seat(log, self.tester, HOME, self.play(log).sequence, seeds=self.next_seed)
        sim_game.take_seat(log, self.tester, HOME, self.play(log).sequence, seeds=self.next_seed)
        with self.assertRaises(sim_game.GameRefused) as refused:
            sim_game.take_seat(log, self.tester, AWAY, self.play(log).sequence, seeds=self.next_seed)
        self.assertIn("Someone else holds", str(refused.exception))
        seat_events = [(e.side, e.user) for e in gf.events(log, Event.SEAT)]
        self.assertEqual(
            seat_events,
            [(AWAY, None), (HOME, self.tester), (AWAY, self.manager), (HOME, None), (HOME, self.tester)],
        )
        self.assertEqual(self.play(log).fold.seats, {AWAY: self.manager.id, HOME: self.tester.id})
        self.assertIn(self.manager.username, gf.events(log, Event.SEAT)[2].text)


class ErrorBoxScoreTest(SimGameTestCase):
    def _pa(self, batting, batter, pitcher, outcome, *, outs, before_bases, after_bases, runs, outs_added, baserunning, error=None):
        return SimpleNamespace(
            kind=Event.PLATE_APPEARANCE,
            side=batting,
            payload={
                "batting": batting,
                "batter": batter,
                "pitcher": pitcher,
                "before": {"inning": 1, "half": "top" if batting == AWAY else "bottom", "outs": outs, "bases": before_bases},
                "result": {
                    "outcome": outcome,
                    "batter_completed": True,
                    "change": {"outs_added": outs_added, "runs_scored": runs, "bases": after_bases},
                    "pitches": [],
                    "baserunning": baserunning,
                    "fielding": {"rating": 0, "in_play": True, "error": error},
                },
            },
        )

    def test_a_reached_on_error_is_not_a_hit_and_the_run_he_scores_is_unearned(self):
        log = self.open()
        start = gf.events(log, Event.START)[0]
        batter = start.payload["lineups"][AWAY][0]["player"]
        fielder = next(entry for entry in start.payload["lineups"][HOME] if entry["position"] == "SS")
        pitcher = start.payload["starters"][HOME]
        name = models.Player.objects.get(pk=fielder["player"]).name
        empty = {"first": None, "second": None, "third": None}
        on_first = {"first": str(batter), "second": None, "third": None}
        charged = {"fielder_id": str(fielder["player"]), "fielder_name": name, "position": "SS"}
        error = self._pa(
            AWAY, batter, pitcher, "reached_on_error",
            outs=0, before_bases=empty, after_bases=on_first, runs=0, outs_added=0, baserunning=[], error=charged,
        )
        single = self._pa(
            AWAY, batter, pitcher, "single",
            outs=0, before_bases=on_first, after_bases=empty, runs=1, outs_added=0,
            baserunning=[{"Scored": {"runner": str(batter)}}],
        )
        box = box_score.box_score(log, [start, error, single])
        self.assertEqual(box.totals[HOME]["e"], 1)
        self.assertEqual(box.totals[AWAY]["h"], 1)
        self.assertEqual(box.batting_totals[AWAY]["ab"], 2)
        self.assertEqual(box.batting_totals[AWAY]["h"], 1)
        self.assertEqual(box.error_notes[HOME], name)
        self.assertEqual(box.pitching[HOME][0].r, 1)
        self.assertEqual(box.pitching[HOME][0].er, 0)
        self.assertEqual(box.pitching[HOME][0].h, 1)

    def test_a_two_out_error_makes_the_runs_that_follow_unearned(self):
        log = self.open()
        start = gf.events(log, Event.START)[0]
        lineup = start.payload["lineups"][AWAY]
        batter, follower = lineup[0]["player"], lineup[1]["player"]
        fielder = next(entry for entry in start.payload["lineups"][HOME] if entry["position"] == "SS")
        pitcher = start.payload["starters"][HOME]
        name = models.Player.objects.get(pk=fielder["player"]).name
        empty = {"first": None, "second": None, "third": None}
        on_first = {"first": str(batter), "second": None, "third": None}
        events = [
            start,
            self._pa(AWAY, batter, pitcher, "ground_out", outs=0, before_bases=empty, after_bases=empty, runs=0, outs_added=1, baserunning=[]),
            self._pa(AWAY, batter, pitcher, "fly_out", outs=1, before_bases=empty, after_bases=empty, runs=0, outs_added=1, baserunning=[]),
            self._pa(
                AWAY, batter, pitcher, "reached_on_error",
                outs=2, before_bases=empty, after_bases=on_first, runs=0, outs_added=0, baserunning=[],
                error={"fielder_id": str(fielder["player"]), "fielder_name": name, "position": "SS"},
            ),
            self._pa(
                AWAY, follower, pitcher, "home_run",
                outs=2, before_bases=on_first, after_bases=empty, runs=2, outs_added=0,
                baserunning=[{"Scored": {"runner": str(batter)}}, {"Scored": {"runner": str(follower)}}],
            ),
        ]
        box = box_score.box_score(log, events)
        self.assertEqual(box.totals[HOME]["e"], 1)
        self.assertEqual(box.totals[AWAY]["h"], 1)
        self.assertEqual(box.batting_totals[AWAY]["ab"], 4)
        self.assertEqual(box.pitching[HOME][0].r, 2)
        self.assertEqual(box.pitching[HOME][0].er, 0)
        self.assertEqual(box.error_notes[HOME], name)


class PitcherCardFatigueTestCase(TestCase):
    def test_the_engine_card_carries_the_stored_batters_as_they_are(self):
        player = SimpleNamespace(id=1, name="Ace")
        stored = dict(gf.STARTER_FATIGUE, start_batters=22.1, relief_batters=4.1)
        card = SimpleNamespace(pitcher_rates={"k": 1.0}, fatigue=stored, pitcher_batted_balls=None)
        built = sim_game.pitcher_card(player, card)
        self.assertEqual(built["fatigue"], stored)
        self.assertIsNot(built["fatigue"], stored)

    def test_a_card_from_before_batters_faced_is_flagged(self):
        old = {"role": "starter", "age": 28, "season_pitches_per_appearance": 95.0}
        self.assertEqual(sim_game.fatigue_problem(old), "an incomplete fatigue profile")
        self.assertIsNone(sim_game.fatigue_problem(dict(gf.STARTER_FATIGUE)))


class PlatoonEdgeSimTestCase(SimGameTestCase):
    """Every hitter bats right and every starter throws right, so each plate appearance is in the RvR cell."""

    PITCHER_SPLIT = {"k": 0.27, "bb": 0.07, "hbp": 0.012, "hr": 0.028, "h": 0.17}

    def give_everyone_splits(self):
        models.Card.objects.filter(hitter_rates__isnull=False).update(
            hitter_rates_vs_lhp=gf.HITTER_RATES, hitter_rates_vs_rhp=gf.HITTER_RATES
        )
        models.Card.objects.filter(pitcher_rates__isnull=False).update(
            pitcher_rates_vs_lhh=self.PITCHER_SPLIT, pitcher_rates_vs_rhh=self.PITCHER_SPLIT
        )

    def first_plate_appearance(self):
        log = self.step(self.open())
        return gf.events(log, Event.OPEN)[0], gf.events(log, Event.PLATE_APPEARANCE)[0]

    def test_the_pitcher_split_gives_back_the_league_edge_once(self):
        from tests.test_platoon_edge import fixture_cells

        models.LeaguePlatoonLine.objects.create(season=gf.CARD_SEASON, cells=fixture_cells())
        self.give_everyone_splits()
        opening, pa = self.first_plate_appearance()
        baselines = models.LeaguePlatoonLine.baselines(gf.CARD_SEASON)
        self.assertEqual(opening.payload["platoon"], baselines)
        expected = cards.remove_platoon_edge(self.PITCHER_SPLIT, baselines, "RvR")
        for key, value in expected.items():
            self.assertAlmostEqual(pa.payload["inputs"]["pitcher_rates"][key], value)
        self.assertEqual(pa.payload["inputs"]["hitter_rates"], gf.HITTER_RATES)

    def test_without_a_league_line_the_pitcher_split_plays_whole(self):
        self.give_everyone_splits()
        opening, pa = self.first_plate_appearance()
        self.assertIsNone(opening.payload["platoon"])
        self.assertEqual(pa.payload["inputs"]["pitcher_rates"], self.PITCHER_SPLIT)


class ReverseStarterSimTestCase(SimGameTestCase):
    """The home starter throws right but his engine card is much tougher on left-handed batters."""

    def test_the_visitor_plays_his_vs_lhp_card_against_a_reverse_right_hander(self):
        from tests.test_platoon_edge import fixture_cells

        models.LeaguePlatoonLine.objects.create(season=gf.CARD_SEASON, cells=fixture_cells())
        starter = self.home.starters[0]
        self.assertEqual(starter.throws, "R")
        card = models.Card.objects.get(player=starter, season=gf.CARD_SEASON)
        card.pitcher_rates_vs_lhh = dict(card.pitcher_rates, h=0.12, hr=0.01)
        card.pitcher_rates_vs_rhh = dict(card.pitcher_rates)
        card.save()
        vs_lhp = self.road.lineup(self.road.hitters[:-1] + [self.road.bench[0]])
        self.road.file(half=1, lineup_vs_lhp=vs_lhp, lineup_vs_rhp=self.road.lineup())

        log = self.open()
        opening = gf.events(log, Event.OPEN)[0]
        self.assertEqual(opening.payload["sheet"]["road"]["vs"], "L")
        state = gf.refresh(log).state
        self.assertEqual(state[HOME]["pitcher_slot"], str(starter.id))
        self.assertEqual([b["id"] for b in state[AWAY]["lineup"]], [str(e["player"].id) for e in vs_lhp])
