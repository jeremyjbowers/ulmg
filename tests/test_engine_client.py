# ABOUTME: Tests the engine client against a real engine process that the tests build and start.
# ABOUTME: Covers start, steps, calls, pitching changes, substitutes, runner ratings, batted balls, replay, matchup, a down engine.
import json
import subprocess
import sys
import time
from pathlib import Path

import requests
from filelock import FileLock
from django.test import SimpleTestCase, override_settings

from tests.engine_process import (
    FIXTURE_PATH,
    EngineProcess,
    EngineToolMissing,
    build_engine,
    build_lock_path,
    find_cargo,
    shared_engine,
    target_dir,
)
from tests.test_cards import (
    FG_HITTER_ROW,
    FG_PITCHER_ROW,
    HITTER_BATTED_BALLS,
    PITCHER_BATTED_BALLS,
    processed,
)
from ulmg import cards, engine_client


def load_fixture():
    with open(FIXTURE_PATH) as handle:
        return json.load(handle)


class CargoRequirementTestCase(SimpleTestCase):
    def test_missing_cargo_fails_with_a_message_naming_cargo(self):
        with self.assertRaises(EngineToolMissing) as caught:
            find_cargo(path="/nonexistent")
        self.assertIn("cargo is not installed", str(caught.exception))


class EngineBuildTestCase(SimpleTestCase):
    def test_a_build_waits_while_another_process_holds_the_build_lock(self):
        binary = build_engine()
        self.assertEqual(build_lock_path().parent, target_dir())
        root = Path(__file__).resolve().parents[1]
        script = "from tests.engine_process import build_engine; print(build_engine())"
        held_for = 2.0
        with FileLock(str(build_lock_path())):
            started = time.monotonic()
            worker = subprocess.Popen(
                [sys.executable, "-c", script], cwd=root, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
            )
            time.sleep(held_for)
            self.assertIsNone(worker.poll(), "the build did not wait for the lock")
        stdout, stderr = worker.communicate(timeout=600)
        self.assertEqual(worker.returncode, 0, stderr)
        self.assertGreaterEqual(time.monotonic() - started, held_for)
        self.assertEqual(stdout.strip(), str(binary))

    def test_a_process_builds_once_and_returns_the_same_binary(self):
        self.assertEqual(build_engine(), build_engine())

    def test_two_processes_building_at_the_same_time_both_get_the_binary(self):
        root = Path(__file__).resolve().parents[1]
        script = "from tests.engine_process import build_engine; print(build_engine())"
        workers = [
            subprocess.Popen(
                [sys.executable, "-c", script], cwd=root, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
            )
            for _ in range(2)
        ]
        results = [worker.communicate(timeout=600) for worker in workers]
        for worker, (_, stderr) in zip(workers, results):
            self.assertEqual(worker.returncode, 0, stderr)
        paths = {stdout.strip() for stdout, _ in results}
        self.assertEqual(paths, {str(build_engine())})


class SharedEngineTestCase(SimpleTestCase):
    def test_one_engine_is_shared_by_every_caller_in_a_process(self):
        first = shared_engine()
        self.assertIs(shared_engine(), first)
        self.assertEqual(requests.get(f"{first.url}/health", timeout=5).status_code, 200)

    def test_a_shared_engine_that_has_exited_is_started_again(self):
        stopped = shared_engine()
        stopped.stop()
        restarted = shared_engine()
        self.assertIsNot(restarted, stopped)
        self.assertEqual(requests.get(f"{restarted.url}/health", timeout=5).status_code, 200)


class EngineClientTestCase(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.binary = build_engine()
        cls.engine = shared_engine()
        overridden = override_settings(ENGINE_URL=cls.engine.url)
        overridden.enable()
        cls.addClassCleanup(overridden.disable)

    def opening_state(self, seed=1):
        return engine_client.start(load_fixture(), seed=seed)

    def test_health(self):
        self.assertEqual(engine_client.health(), {"status": "ok"})

    def test_start_returns_the_opening_state(self):
        state = self.opening_state()
        self.assertEqual(state["inning"], 1)
        self.assertEqual(state["outs"], 0)
        self.assertEqual(state["results"], [])
        self.assertEqual(state["status"], "in_progress")

    def test_a_two_way_starter_can_hit_and_pitch(self):
        fixture = load_fixture()
        for team in ("away", "home"):
            starter = fixture[team]["pitchers"][0]
            dh = next(batter for batter in fixture[team]["lineup"] if batter["position"] == "DH")
            dh["id"] = starter["id"]
            dh["name"] = starter["name"]
        state = engine_client.start(fixture, seed=7)
        home = state["home"]["pitcher_slot"]
        away = state["away"]["pitcher_slot"]
        self.assertEqual(
            next(b for b in state["home"]["lineup"] if b["position"] == "DH")["id"],
            home,
        )
        dh_index = next(i for i, batter in enumerate(state["away"]["lineup"]) if batter["position"] == "DH")
        state["away"]["batter_index"] = dh_index
        stepped = engine_client.step(state, seed=3)
        self.assertEqual(stepped["result"]["batter_id"], away)
        self.assertEqual(stepped["result"]["pitcher_id"], home)

    def test_the_second_step_follows_the_first(self):
        first = engine_client.step(self.opening_state(), seed=11)
        self.assertEqual(len(first["state"]["results"]), 1)
        # The step reports its dice; the game's history keeps the play without them.
        self.assertIn("roll", first["result"]["dice"])
        played = {key: value for key, value in first["result"].items() if key != "dice"}
        self.assertEqual(first["state"]["results"][0], played)

        second = engine_client.step(first["state"], seed=12)
        results = second["state"]["results"]
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0], played, "the first plate appearance changed")
        self.assertEqual(results[1], {key: value for key, value in second["result"].items() if key != "dice"})
        self.assertNotEqual(
            results[1]["batter_id"],
            results[0]["batter_id"],
            "the second step did not advance the batting order",
        )

    def test_a_fresh_engine_process_continues_from_the_returned_state(self):
        first = engine_client.step(self.opening_state(), seed=21)
        here = engine_client.step(first["state"], seed=22)

        fresh = EngineProcess(self.binary).start()
        try:
            with self.settings(ENGINE_URL=fresh.url):
                there = engine_client.step(first["state"], seed=22)
        finally:
            fresh.stop()

        self.assertEqual(there, here)
        self.assertEqual(len(there["state"]["results"]), 2)

    def test_the_same_state_call_and_seed_give_the_same_result(self):
        state = self.opening_state(seed=3)
        for call in [None, "bunt", "intentional_walk", "steal", "hit_and_run", "infield_in"]:
            with self.subTest(call=call):
                one = engine_client.step(state, seed=99, call=call)
                two = engine_client.step(state, seed=99, call=call)
                self.assertEqual(one, two)

    def test_the_seed_reaches_the_draw(self):
        state = self.opening_state(seed=3)
        results = {
            json.dumps(engine_client.step(state, seed=seed)["result"], sort_keys=True)
            for seed in range(20)
        }
        self.assertGreater(len(results), 1)

    def test_an_intentional_walk_call_is_honored(self):
        stepped = engine_client.step(self.opening_state(), seed=4, call="intentional_walk")
        self.assertEqual(stepped["result"]["outcome"], "intentional_walk")

    def test_matchup_reports_probabilities_without_drawing(self):
        state = self.opening_state(seed=8)
        matchup = engine_client.matchup(state)
        self.assertEqual(matchup["batter_id"], state["away"]["lineup"][0]["id"])
        self.assertEqual(matchup["pitcher_id"], state["home"]["pitcher_slot"])
        self.assertAlmostEqual(sum(matchup["probabilities"].values()), 1.0, places=9)
        self.assertEqual(engine_client.matchup(state), matchup)

    def test_bring_in_pitcher_changes_pitchers_and_refuses_a_return(self):
        state = self.opening_state(seed=2)
        starter_id = state["home"]["pitcher_slot"]
        starter = next(card for card in state["home"]["pitchers"] if card["id"] == starter_id)
        reliever = dict(starter, id="h-new", name="New Arm")
        changed = engine_client.bring_in_pitcher(state, reliever, seed=3)
        self.assertEqual(changed["home"]["pitcher_slot"], "h-new")
        self.assertEqual(engine_client.bring_in_pitcher(state, reliever, seed=3), changed)
        with self.assertRaises(engine_client.EngineError) as caught:
            engine_client.bring_in_pitcher(changed, starter, seed=3)
        self.assertEqual(caught.exception.status, 422)
        self.assertIn("cannot re-enter", str(caught.exception))

    def test_substitute_puts_a_batter_in_a_slot(self):
        state = self.opening_state(seed=2)
        replaced = state["away"]["lineup"][2]
        batter = dict(replaced, id="a-sub", name="Sub Stitute")
        changed = engine_client.substitute(state, "away", 2, batter)
        self.assertEqual(changed["away"]["lineup"][2]["id"], "a-sub")
        self.assertIn(replaced["id"], changed["away"]["unavailable"])

    def test_replacing_a_pending_pinch_hitter_leaves_the_new_man_pending(self):
        state = self.opening_state(seed=2)
        slot = next(i for i, batter in enumerate(state["away"]["lineup"]) if batter["position"] != "DH")
        state["away"]["batter_index"] = slot
        state["half"] = "top"
        position = state["away"]["lineup"][slot]["position"]
        pinch = dict(state["away"]["lineup"][slot], id="a-ph", name="Pinch Hitter")
        after_pinch = engine_client.substitute(state, "away", slot, pinch, role="pinch_hitter")
        self.assertEqual(after_pinch["away"]["pending"], ["a-ph"])
        after_pinch["half"] = "bottom"
        glove = dict(pinch, id="a-glove", name="Defensive Replacement")
        changed = engine_client.substitute(after_pinch, "away", slot, glove, role="defense")
        self.assertEqual(changed["away"]["lineup"][slot]["id"], "a-glove")
        self.assertEqual(changed["away"]["lineup"][slot]["position"], position)
        self.assertEqual(changed["away"]["pending"], ["a-glove"])

    def test_a_pinch_runner_takes_the_base_and_needs_a_position(self):
        state = self.runner_on_first()[0]
        replaced = state["away"]["lineup"][8]
        runner = dict(replaced, id="a-pr", name="Pinch Runner")
        changed = engine_client.substitute(state, "away", 8, runner, role="pinch_runner")
        self.assertEqual(changed["bases"]["first"], "a-pr")
        if replaced["position"] != "DH":
            self.assertEqual(changed["away"]["pending"], ["a-pr"])

    def test_set_positions_moves_fielders(self):
        state = self.opening_state(seed=2)
        lineup = state["home"]["lineup"]
        a, b = [i for i, batter in enumerate(lineup) if batter["position"] != "DH"][:2]
        changes = [
            {"index": a, "position": lineup[b]["position"], "defense": {"rating": 0.5, "measured_at": lineup[b]["position"]}},
            {"index": b, "position": lineup[a]["position"], "defense": {"rating": 0.5, "measured_at": lineup[a]["position"]}},
        ]
        changed = engine_client.set_positions(state, "home", changes)
        self.assertEqual(changed["home"]["lineup"][a]["position"], lineup[b]["position"])
        with self.assertRaises(engine_client.EngineError) as caught:
            engine_client.set_positions(state, "home", changes[:1])
        self.assertEqual(caught.exception.status, 422)

    def test_a_none_call_plays_with_no_call(self):
        state = self.opening_state(seed=2)
        self.assertEqual(engine_client.step(state, seed=9, call="none"), engine_client.step(state, seed=9, call="none"))

    def runner_on_first(self):
        state = self.opening_state(seed=2)
        runner = state["away"]["lineup"][8]["id"]
        state["bases"]["first"] = runner
        return state, runner

    def test_a_step_carries_runner_ratings(self):
        state, runner = self.runner_on_first()
        outcomes = [
            (1.0, "StolenBase", {"runner": runner, "to": "Second"}),
            (0.0, "CaughtStealing", {"runner": runner, "at": "Second"}),
        ]
        for steal_success, kind, body in outcomes:
            with self.subTest(steal_success=steal_success):
                found = None
                for seed in range(40):
                    stepped = engine_client.step(
                        state,
                        seed=seed,
                        call="steal",
                        runners={"first": {"id": runner, "steal_success": steal_success, "spd": 7.5}},
                        league_spd=4.5,
                    )
                    events = stepped["result"]["baserunning"]
                    if {kind: body} in events:
                        found = events
                        break
                    self.assertTrue(any("PickedOff" in event for event in events))
                self.assertIsNotNone(found)

    def test_a_step_without_runner_ratings_sends_none(self):
        state, _ = self.runner_on_first()
        self.assertEqual(
            engine_client.step(state, seed=6),
            engine_client.step(state, seed=6, runners={}, league_spd=None),
        )

    def test_a_rating_for_the_wrong_runner_is_refused(self):
        state, _ = self.runner_on_first()
        with self.assertRaises(engine_client.EngineError) as caught:
            engine_client.step(state, seed=4, runners={"first": {"id": "someone-else", "spd": 5.0}})
        self.assertEqual(caught.exception.status, 422)
        self.assertIn("invalid runner ratings", str(caught.exception))

    def test_an_infield_in_call_holds_the_runner_on_third(self):
        state = self.opening_state(seed=2)
        runner = state["away"]["lineup"][8]["id"]
        state["bases"]["third"] = runner
        ground_outs = 0
        for seed in range(200):
            stepped = engine_client.step(state, seed=seed, call="infield_in")
            if stepped["result"]["outcome"] == "ground_out":
                ground_outs += 1
                self.assertEqual(stepped["result"]["change"]["runs_scored"], 0)
                self.assertEqual(stepped["state"]["bases"]["third"], runner)
        self.assertGreater(ground_outs, 0)

    def test_cards_batted_ball_rates_are_accepted_by_the_engine(self):
        fixture = load_fixture()
        hitter_rates = cards.batted_ball_rates(processed(FG_HITTER_ROW, **HITTER_BATTED_BALLS))
        pitcher_rates = cards.batted_ball_rates(processed(FG_PITCHER_ROW, **PITCHER_BATTED_BALLS))
        for team in ("away", "home"):
            for batter in fixture[team]["lineup"]:
                batter["batted_balls"] = hitter_rates
            for pitcher in fixture[team]["pitchers"]:
                pitcher["batted_balls"] = pitcher_rates
        state = engine_client.start(fixture, seed=1)
        self.assertEqual(state["away"]["lineup"][0]["batted_balls"], hitter_rates)
        self.assertEqual(state["home"]["pitchers"][0]["batted_balls"], pitcher_rates)
        stepped = engine_client.step(state, seed=5)
        self.assertEqual(len(stepped["state"]["results"]), 1)

    def test_a_rejected_call_raises_the_engine_message(self):
        with self.assertRaises(engine_client.EngineError) as caught:
            engine_client.step(self.opening_state(), seed=4, call="squeeze")
        self.assertNotIsInstance(caught.exception, engine_client.EngineUnavailable)
        self.assertEqual(caught.exception.status, 400)
        self.assertIn("intentional_walk", str(caught.exception))


class EngineDownTestCase(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.binary = build_engine()

    def test_a_stopped_engine_raises_engine_unavailable(self):
        engine = EngineProcess(self.binary).start()
        with self.settings(ENGINE_URL=engine.url):
            state = engine_client.start(load_fixture(), seed=1)
            engine.stop()
            with self.assertRaises(engine_client.EngineUnavailable) as caught:
                engine_client.step(state, seed=1)
        self.assertIn(engine.url, str(caught.exception))

    def test_an_unset_engine_url_raises_engine_unavailable(self):
        with self.settings(ENGINE_URL=None):
            with self.assertRaises(engine_client.EngineUnavailable) as caught:
                engine_client.health()
        self.assertIn("ENGINE_URL", str(caught.exception))
