# ABOUTME: Tests the home field: which park a team plays in, the scores the sim reads, and the rules the page draws from.
# ABOUTME: Uses real venue rows for the team link, and plain objects for the score and rules contract.

from types import SimpleNamespace

from django.test import SimpleTestCase, TestCase

from ulmg import models, park


def _venue(**kwargs):
    blank = {
        "name": "",
        "rules": {},
        "sprites": {},
        "park_factor": None,
        "pf_runs": None,
        "pf_1b": None,
        "pf_2b": None,
        "pf_3b": None,
        "pf_hr": None,
    }
    blank.update(kwargs)
    return SimpleNamespace(**blank)


def _team(abbreviation, venue=None):
    return SimpleNamespace(
        abbreviation=abbreviation,
        pk=None,
        home_field_id=1 if venue is not None else None,
        home_field=venue,
    )


class FieldContractTest(SimpleTestCase):
    def test_a_field_with_no_rules_is_the_generic_park(self):
        drawn = park.rules(_venue())
        self.assertEqual(drawn["distances_ft"]["lf_line"], 330)
        self.assertEqual(drawn["distances_ft"]["left_center"], 380)
        self.assertEqual(drawn["distances_ft"]["center"], 400)
        self.assertEqual(drawn["wall_ft"]["rf_line"], 8)
        self.assertEqual(drawn["foul_ft"], 52)
        self.assertEqual(drawn["surface"], "grass")
        self.assertEqual(drawn["roof"], "open")
        self.assertEqual(drawn["ground_rules"], "")

    def test_stored_dimensions_override_the_generic_park_and_the_rest_stay(self):
        drawn = park.rules(_venue(rules={
            "distances_ft": {"center": 415, "lf_line": 347},
            "wall_ft": {"lf_line": 37},
            "foul_ft": 40,
            "surface": "turf",
            "roof": "dome",
            "ground_rules": "The catwalk is in play.",
        }))
        self.assertEqual(drawn["distances_ft"]["center"], 415)
        self.assertEqual(drawn["distances_ft"]["lf_line"], 347)
        self.assertEqual(drawn["distances_ft"]["rf_line"], 330)
        self.assertEqual(drawn["wall_ft"]["lf_line"], 37)
        self.assertEqual(drawn["wall_ft"]["center"], 8)
        self.assertEqual(drawn["foul_ft"], 40)
        self.assertEqual(drawn["surface"], "turf")
        self.assertEqual(drawn["roof"], "dome")
        self.assertEqual(drawn["ground_rules"], "The catwalk is in play.")

    def test_a_rule_that_is_not_a_park_rule_is_ignored(self):
        drawn = park.rules(_venue(rules={"surface": "ice", "roof": "tent", "foul_ft": 0, "distances_ft": {"center": -5}}))
        self.assertEqual(drawn["surface"], "grass")
        self.assertEqual(drawn["roof"], "open")
        self.assertEqual(drawn["foul_ft"], 52)
        self.assertEqual(drawn["distances_ft"]["center"], 400)

    def test_a_field_has_no_traced_fence_until_one_is_stored(self):
        self.assertEqual(park.rules(_venue())["fence_ft"], [])
        traced = [[-45, 310], [-30, 320], [0, 390], [20, 420], [45, 302]]
        self.assertEqual(park.rules(_venue(rules={"fence_ft": traced}))["fence_ft"], traced)

    def test_a_traced_fence_must_run_from_line_to_line_in_order(self):
        for fence in (
            [[-45, 310], [0, 390]],
            [[-40, 310], [0, 390], [45, 302]],
            [[-45, 310], [10, 390], [0, 400], [45, 302]],
            [[-45, 310], [0, -390], [45, 302]],
            [[-45, 310], [0, "deep"], [45, 302]],
            [[-45, 310], [0, True], [45, 302]],
            [[-45, 310, 4], [0, 390], [45, 302]],
            "a big wall",
        ):
            self.assertEqual(park.rules(_venue(rules={"fence_ft": fence}))["fence_ft"], [], fence)
        self.assertEqual(park.rule_problems({"fence_ft": [[0, 390]]}), ["fence_ft"])

    def test_a_field_has_no_traced_foul_ground_until_one_is_stored(self):
        drawn = park.rules(_venue())
        self.assertEqual(drawn["foul_line_ft"], {})
        self.assertEqual(drawn["backstop_ft"], 60)
        traced = {"third": [[0, 55], [90, 48], [330, 6]], "first": [[0, 55], [120, 40], [325, 4]]}
        drawn = park.rules(_venue(rules={"foul_line_ft": traced, "backstop_ft": 52}))
        self.assertEqual(drawn["foul_line_ft"], traced)
        self.assertEqual(drawn["backstop_ft"], 52)

    def test_traced_foul_ground_runs_out_each_line_from_home(self):
        good = [[0, 55], [90, 48], [330, 6]]
        for side in (
            [[10, 55], [90, 48], [330, 6]],
            [[0, 55], [90, 48], [60, 40], [330, 6]],
            [[0, 55], [90, -4], [330, 6]],
            [[0, 55], [90, "wide"], [330, 6]],
            [[0, 55], [90, True], [330, 6]],
            [[0, 55, 1], [330, 6]],
            [[0, 55]],
            "a lot of grass",
        ):
            stored = {"foul_line_ft": {"third": side, "first": good}}
            self.assertEqual(park.rules(_venue(rules=stored))["foul_line_ft"], {}, side)
        self.assertEqual(park.rules(_venue(rules={"foul_line_ft": {"third": good}}))["foul_line_ft"], {})
        self.assertEqual(park.rule_problems({"foul_line_ft": {"third": good}}), ["foul_line_ft"])
        self.assertEqual(park.rule_problems({"backstop_ft": -3}), ["backstop_ft"])

    def test_a_field_has_no_outfield_seating_until_one_is_stored(self):
        self.assertEqual(park.rules(_venue())["outfield_seating"], [])
        seating = [[180, 14], [220, 48], [200, 32]]
        self.assertEqual(park.rules(_venue(rules={"outfield_seating": seating}))["outfield_seating"], seating)

    def test_a_park_whose_stored_rules_predate_seating_draws_the_dimension_file(self):
        fenway = park.dimension_file()["3"]["outfield_seating"]
        stale = _venue(mlb_venue_id="3", rules={"distances_ft": {"lf_line": 310}, "fence_ft": fenway and park.dimension_file()["3"]["fence_ft"]})
        self.assertEqual(park.rules(stale)["outfield_seating"], fenway)
        kept = [[180, 14], [220, 48]]
        custom = _venue(mlb_venue_id="3", rules={"outfield_seating": kept})
        self.assertEqual(park.rules(custom)["outfield_seating"], kept)

    def test_outfield_seating_is_length_and_depth_along_the_wall(self):
        good = [[180, 14], [220, 48]]
        for seating in (
            [[180, 14]],
            [[0, 14], [220, 48]],
            [[180, -4], [220, 48]],
            [[180, 14], [220, "deep"]],
            [[180, 14], [220, True]],
            [[180, 14, 2], [220, 48]],
            "bleachers",
        ):
            self.assertEqual(park.rules(_venue(rules={"outfield_seating": seating}))["outfield_seating"], [], seating)
        self.assertEqual(park.rules(_venue(rules={"outfield_seating": good}))["outfield_seating"], good)
        self.assertEqual(park.rule_problems({"outfield_seating": [[180, 14]]}), ["outfield_seating"])

    def test_event_scores_become_the_factors_the_sim_reads(self):
        team = _team("COL", _venue(park_factor=115, pf_runs=132, pf_1b=110, pf_2b=130, pf_3b=177, pf_hr=119))
        self.assertEqual(park.engine_park(team), {
            "id": "park-col",
            "run_factor": 115 / 100,
            "single_factor": 110 / 100,
            "double_factor": 130 / 100,
            "triple_factor": 177 / 100,
            "hr_factor": 119 / 100,
        })

    def test_a_runs_index_is_the_fallback_and_a_blank_event_is_omitted(self):
        team = _team("TB", _venue(pf_runs=90, pf_hr=95))
        got = park.engine_park(team)
        self.assertEqual(got["run_factor"], 90 / 100)
        self.assertEqual(got["hr_factor"], 95 / 100)
        self.assertNotIn("single_factor", got)
        self.assertNotIn("double_factor", got)

    def test_a_team_with_no_field_plays_at_average(self):
        self.assertEqual(park.engine_park(_team("HCH")), {"id": "park-hch", "run_factor": 1.0})
        shown = park.art(_team("HCH"))
        self.assertEqual(shown["name"], "")
        self.assertEqual(shown["scores"], {})
        self.assertEqual(shown["rules"]["distances_ft"]["center"], 400)
        self.assertNotIn("sprites", shown)


class HomeFieldTest(TestCase):
    def test_the_home_field_wins_and_a_pointed_venue_is_the_fallback(self):
        club = models.Team.objects.create(abbreviation="COL", city="Denver", nickname="Bears")
        other = models.Venue.objects.create(
            team=club, name="Old Park", mlb_team="X", mlb_venue_id="old", mlb_venue_url="u", park_factor=90,
        )
        home = models.Venue.objects.create(
            name="Coors Field", mlb_team="Rockies", mlb_venue_id="19", mlb_venue_url="u",
            park_factor=115, pf_hr=119,
        )
        self.assertEqual(park.home_venue(club).name, "Old Park")
        self.assertEqual(park.engine_park(club)["run_factor"], 90 / 100)

        club.home_field = home
        club.save()
        home.refresh_from_db()
        club.refresh_from_db()
        self.assertEqual(home.team_id, club.id)
        self.assertEqual(park.home_venue(club).name, "Coors Field")
        self.assertEqual(park.engine_park(club)["hr_factor"], 119 / 100)
        self.assertNotEqual(park.home_venue(club).id, other.id)
