# ABOUTME: Tests for setup_sim_season and its test-setup plan defaults in ulmg.sim_setup.
# ABOUTME: Uses the real league teams, real rosters and cards, the real schedule draw and the plan rules.

from io import StringIO

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings

from ulmg import cards, league, models, plans, roster_moves, schedule, sim_setup
from tests.plan_fixtures import CARD_SEASON, RELIEVER_STATS, SEASON, Roster, create_hitter, create_pitcher
from tests.schedule_fixtures import create_league_teams


def team(abbreviation):
    return models.Team.objects.get(abbreviation=abbreviation)


def set_wrc_plus(player, value):
    models.Card.objects.filter(player=player, season=CARD_SEASON).update(wrc_plus=value)


def set_pitch_stats(player, **stats):
    row = models.PlayerStatSeason.objects.get(player=player, season=CARD_SEASON, classification="1-mlb")
    row.pitch_stats.update(stats)
    row.save()


def run_setup(*args):
    out = StringIO()
    call_command("setup_sim_season", "--season", str(SEASON), "--seed", "21", *args, stdout=out)
    return out.getvalue()


def lineup_positions(entries):
    return {entry["player"]: entry["position"] for entry in entries}


def spectrum_hitter(team_obj, name, innings, wrc_plus, throws="R"):
    """
    A 30-man hitter. innings is {position: innings} for the card season, stored
    as FanGraphs fielding. His card defense is the defensive spectrum of those
    innings, so the card rates him at positions this window does not qualify.
    """
    raw = {position: {"inn": value, "frp": 1} for position, value in innings.items()}
    fielding = cards.fielding_from_stats(raw)
    primary = cards.primary_position(fielding)
    player = create_hitter(
        team_obj,
        name,
        position=primary or "DH",
        defense=cards.defense_ratings(fielding),
        primary=primary,
    )
    if throws != "R":
        player.throws = throws
        player.save(update_fields=["throws"])
    row = models.PlayerStatSeason.objects.get(player=player, season=CARD_SEASON, classification="1-mlb")
    row.fielding_stats = raw
    row.save(update_fields=["fielding_stats"])
    set_wrc_plus(player, wrc_plus)
    return player


def give_card_season_rotation(team_obj):
    """Five starters, so a lineup test is not also a short rotation."""
    for number in range(1, 6):
        create_pitcher(team_obj, f"{team_obj.abbreviation} Starter {number}")


def grant_rated_innings(player):
    """
    Card-season fielding innings at every position the card rates.
    The roster fixtures name a position with a rating and no fielding row;
    qualification reads the innings.
    """
    card = models.Card.objects.filter(player=player, season=CARD_SEASON).first()
    if card is None:
        return
    positions = [position for position, runs in (card.defense or {}).items() if runs is not None]
    if not positions:
        return
    row = models.PlayerStatSeason.objects.get(
        player=player, season=CARD_SEASON, classification="1-mlb", is_career=False
    )
    row.fielding_stats = {position: {"inn": 300.0, "frp": 0} for position in positions}
    row.save(update_fields=["fielding_stats"])


def qualify_roster(roster):
    for player in roster.hitters + roster.bench:
        grant_rated_innings(player)


def refusal(player, position):
    """Why the card rule refuses this slot, or None. The same call the plan uses."""
    card = models.Card.objects.get(player=player, season=CARD_SEASON)
    return cards.cannot_play(
        player,
        position,
        card.defense,
        cards.playing_primary(card, player),
        SEASON,
    )


class DefaultPlanTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        create_league_teams()
        cls.atl = team("ATL")
        cls.roster = Roster(cls.atl)
        qualify_roster(cls.roster)

    def test_rotation_is_the_five_with_the_most_card_season_starts(self):
        sixth = create_pitcher(self.atl, "ATL Sixth", stats={"g": 30, "gs": 20, "ip": "120.0"})
        set_pitch_stats(self.roster.starters[2], gs=33)
        fields, problems = sim_setup.default_plan(self.atl, SEASON)
        s = self.roster.starters
        self.assertEqual(fields["rotation"], [s[2], s[0], s[1], s[3], s[4]])
        self.assertIn(sixth, fields["sirp"] + fields["mirp"])
        self.assertEqual(problems, [])

    def test_fill_season_plans_leaves_the_starter_mirp_empty(self):
        pure = create_pitcher(self.atl, "ATL Pure", stats={"g": 28, "gs": 28, "ip": "160.0", "start_minusip": "160.0"})
        plan = plans.plan_for(self.atl, SEASON, 1)
        plan.starter_mirp = pure
        plan.save(update_fields=["starter_mirp"])
        sim_setup.fill_season_plans(SEASON, [1])
        self.assertFalse(models.HalfPlan.objects.filter(season=SEASON, starter_mirp__isnull=False).exists())
        fields, _ = sim_setup.default_plan(self.atl, SEASON)
        pen = [fields["closer"], *fields["sirp"], *fields["mirp"]]
        self.assertNotIn(pure, pen)
        self.assertNotIn("starter_mirp", fields)

    def test_a_starter_who_has_not_relieved_is_left_out_of_the_bullpen(self):
        pure = create_pitcher(self.atl, "ATL Pure", stats={"g": 28, "gs": 28, "ip": "160.0", "start_minusip": "160.0"})
        fields, problems = sim_setup.default_plan(self.atl, SEASON)
        pen = [fields["closer"], *fields["sirp"], *fields["mirp"]]
        self.assertNotIn(pure, fields["rotation"])
        self.assertNotIn(pure, pen)
        self.assertIn(
            "ATL Pure has not pitched in relief in the last 3 years, so he cannot be in the bullpen.",
            problems,
        )

    def test_with_the_rule_off_a_starter_stays_in_the_bullpen(self):
        row = league.load()
        row.starter_relief_rule = False
        row.save()
        pure = create_pitcher(self.atl, "ATL Pure", stats={"g": 28, "gs": 28, "ip": "160.0", "start_minusip": "160.0"})
        fields, problems = sim_setup.default_plan(self.atl, SEASON)
        self.assertIn(pure, [fields["closer"], *fields["sirp"], *fields["mirp"]])
        self.assertEqual(problems, [])

    def test_closer_by_saves_then_single_inning_by_holds_and_the_rest_multi_inning(self):
        third = create_pitcher(self.atl, "ATL Reliever 3", stats=RELIEVER_STATS)
        first, second = self.roster.relievers
        set_pitch_stats(second, sv=30, hld=2)
        set_pitch_stats(first, sv=1, hld=25)
        set_pitch_stats(self.roster.swingman, hld=5)
        fields, _ = sim_setup.default_plan(self.atl, SEASON)
        self.assertEqual(fields["closer"], second)
        self.assertEqual(fields["sirp"], [first, self.roster.swingman])
        self.assertEqual(fields["mirp"], [third])

    def test_lineup_is_the_best_bats_at_positions_they_can_play_with_the_best_remaining_at_dh(self):
        utility = create_hitter(self.atl, "ATL Utility", position="IF", defense={"2B": 1.0, "SS": 1.0})
        grant_rated_innings(utility)
        shortstop = next(p for p in self.roster.fielders if p.name.endswith("SS"))
        second_base = next(p for p in self.roster.fielders if p.name.endswith("2B"))
        bench_bat = self.roster.bench[0]
        for player in self.roster.hitters + self.roster.bench:
            set_wrc_plus(player, 100)
        set_wrc_plus(utility, 150)
        set_wrc_plus(shortstop, 140)
        set_wrc_plus(bench_bat, 130)
        set_wrc_plus(second_base, 60)
        set_wrc_plus(self.roster.hitters[-1], 50)

        fields, problems = sim_setup.default_plan(self.atl, SEASON)
        lineup = fields["lineup_vs_rhp"]
        positions = lineup_positions(lineup)
        self.assertEqual(problems, [])
        self.assertEqual(len(lineup), 9)
        # The utility man moves to 2B so the shortstop can play short.
        self.assertEqual(positions[utility], "2B")
        self.assertEqual(positions[shortstop], "SS")
        # A bat with no glove is the DH; the weaker second baseman sits.
        self.assertEqual(positions[bench_bat], "DH")
        self.assertNotIn(second_base, positions)
        self.assertEqual([e["order"] for e in lineup], list(range(1, 10)))
        self.assertEqual([e["player"] for e in lineup][:3], [utility, shortstop, bench_bat])
        self.assertEqual(fields["lineup_vs_lhp"], lineup)
        # The bench is everyone left, best bat first.
        self.assertEqual(fields["bench"], [self.roster.bench[1], second_base, self.roster.hitters[-1]])

    def test_a_player_without_a_card_is_reported_and_left_out(self):
        reliever = self.roster.relievers[0]
        models.Card.objects.filter(player=reliever).delete()
        fields, problems = sim_setup.default_plan(self.atl, SEASON)
        self.assertEqual(problems, ["No card for ATL Reliever 1; left out of the plan."])
        self.assertNotEqual(fields["closer"], reliever)
        self.assertNotIn(reliever, fields["sirp"] + fields["mirp"])

    def test_a_missing_catcher_card_leaves_nobody_to_catch(self):
        models.Card.objects.filter(player=self.roster.catcher).delete()
        fields, problems = sim_setup.default_plan(self.atl, SEASON)
        self.assertEqual(
            problems,
            ["No card for ATL Catcher; left out of the plan.", "No hitter with a card can play C."],
        )
        self.assertEqual(len(fields["lineup_vs_rhp"]), 8)

    def test_lineup_slots_only_positions_qualified_by_the_last_three_seasons(self):
        # The card rates each of these men across the defensive spectrum.
        # Innings in the qualifying window are the only way into a slot.
        abq = team("ABQ")
        give_card_season_rotation(abq)
        tucker = spectrum_hitter(abq, "Kyle Tucker", {"RF": 1200}, 170)
        witt = spectrum_hitter(abq, "Bobby Witt Jr.", {"SS": 1400}, 160)
        caminero = spectrum_hitter(abq, "Junior Caminero", {"3B": 1100}, 150)
        acuna = spectrum_hitter(abq, "Ronald Acuna Jr.", {"CF": 1000}, 140)
        catcher = spectrum_hitter(abq, "ABQ Catcher", {"C": 900}, 130)
        olson = spectrum_hitter(abq, "Matt Olson", {"1B": 1000}, 120)
        lowe = spectrum_hitter(abq, "Brandon Lowe", {"2B": 1000}, 110)
        happ = spectrum_hitter(abq, "Ian Happ", {"LF": 800}, 100)
        dh_bat = create_hitter(abq, "ABQ DH")
        set_wrc_plus(dh_bat, 90)
        seager = spectrum_hitter(abq, "Corey Seager", {"SS": 1200}, 80)
        # Shortstop innings this window, zero in center, and a center-field line
        # from the season before the window. None of that is center field.
        diaz = spectrum_hitter(abq, "Yandy Diaz", {"SS": 400, "CF": 0}, 70)
        models.PlayerStatSeason.objects.create(
            player=diaz,
            season=CARD_SEASON - cards.QUALIFYING_YEARS,
            classification="1-mlb",
            fielding_stats={"CF": {"inn": 500, "frp": 8}},
        )

        tucker_card = models.Card.objects.get(player=tucker, season=CARD_SEASON)
        witt_card = models.Card.objects.get(player=witt, season=CARD_SEASON)
        self.assertIsNotNone(tucker_card.defense.get("1B"))
        self.assertIsNotNone(witt_card.defense.get("2B"))
        self.assertIsNotNone(witt_card.defense.get("CF"))
        self.assertIsNotNone(refusal(witt, "CF"))
        self.assertIsNotNone(refusal(tucker, "1B"))
        self.assertIsNotNone(refusal(diaz, "CF"))

        fields, problems = sim_setup.default_plan(abq, SEASON)
        self.assertEqual(problems, [])
        positions = lineup_positions(fields["lineup_vs_rhp"])
        self.assertEqual(positions[witt], "SS")
        self.assertEqual(positions[tucker], "RF")
        self.assertEqual(positions[caminero], "3B")
        self.assertEqual(positions[acuna], "CF")
        self.assertEqual(positions[catcher], "C")
        self.assertEqual(positions[olson], "1B")
        self.assertEqual(positions[lowe], "2B")
        self.assertEqual(positions[happ], "LF")
        self.assertEqual(positions[dh_bat], "DH")
        self.assertNotIn(seager, positions)
        self.assertNotIn(diaz, positions)
        self.assertEqual(fields["bench"], [seager, diaz])
        for label in ("lineup_vs_lhp", "lineup_vs_rhp"):
            entries = fields[label]
            self.assertEqual([entry["player"] for entry in entries][:3], [tucker, witt, caminero])
            for entry in entries:
                reason = refusal(entry["player"], entry["position"])
                self.assertIsNone(reason, msg=f"{label}: {entry['player'].name} {entry['position']}: {reason}")

    def test_center_field_innings_fill_a_corner_the_card_does_not_rate(self):
        # Two center fielders and nobody with left-field innings. The corner
        # rating is taken off the card, so LF is open only because CF qualifies it.
        chi = team("CHI")
        give_card_season_rotation(chi)
        catcher = spectrum_hitter(chi, "CHI Catcher", {"C": 900}, 100)
        first = spectrum_hitter(chi, "CHI First", {"1B": 900}, 100)
        second = spectrum_hitter(chi, "CHI Second", {"2B": 900}, 100)
        third = spectrum_hitter(chi, "CHI Third", {"3B": 900}, 100)
        short = spectrum_hitter(chi, "CHI Short", {"SS": 900}, 100)
        right = spectrum_hitter(chi, "CHI Right", {"RF": 900}, 100)
        first_cf = spectrum_hitter(chi, "CHI Center A", {"CF": 1000}, 150)
        second_cf = spectrum_hitter(chi, "CHI Center B", {"CF": 800}, 140)
        for player in (first_cf, second_cf):
            card = models.Card.objects.get(player=player, season=CARD_SEASON)
            card.defense["LF"] = None
            card.defense["RF"] = None
            card.save(update_fields=["defense"])
            self.assertIsNone(refusal(player, "LF"))
            self.assertIsNotNone(card.defense.get("CF"))
        dh_bat = create_hitter(chi, "CHI DH")
        set_wrc_plus(dh_bat, 40)

        fields, problems = sim_setup.default_plan(chi, SEASON)
        positions = lineup_positions(fields["lineup_vs_rhp"])
        self.assertEqual(problems, [])
        self.assertEqual(positions[right], "RF")
        self.assertEqual(positions[first], "1B")
        self.assertEqual(positions[second], "2B")
        self.assertEqual(positions[third], "3B")
        self.assertEqual(positions[short], "SS")
        self.assertEqual(positions[catcher], "C")
        self.assertEqual(positions[dh_bat], "DH")
        self.assertCountEqual([positions[first_cf], positions[second_cf]], ["LF", "CF"])
        for entry in fields["lineup_vs_rhp"]:
            self.assertIsNone(refusal(entry["player"], entry["position"]))

    def test_a_spectrum_rating_at_an_unplayed_spot_is_left_open(self):
        # Nobody has caught. Tucker's card still carries a catcher rating, and
        # he is a left-handed thrower who has shortstop innings. Neither number
        # is a slot. Catcher is reported; he plays right field.
        car = team("CAR")
        give_card_season_rotation(car)
        tucker = spectrum_hitter(car, "Kyle Tucker", {"RF": 1200, "SS": 40}, 170, throws="L")
        card = models.Card.objects.get(player=tucker, season=CARD_SEASON)
        card.defense["C"] = 4.0
        card.save(update_fields=["defense"])
        self.assertIsNotNone(card.defense.get("SS"))
        self.assertIn("throws left", refusal(tucker, "SS"))
        self.assertIn("throws left", refusal(tucker, "C"))
        spectrum_hitter(car, "CAR First", {"1B": 900}, 120)
        spectrum_hitter(car, "CAR Second", {"2B": 900}, 110)
        spectrum_hitter(car, "CAR Third", {"3B": 900}, 100)
        spectrum_hitter(car, "CAR Short", {"SS": 900}, 90)
        spectrum_hitter(car, "CAR Left", {"LF": 900}, 80)
        spectrum_hitter(car, "CAR Center", {"CF": 900}, 70)
        dh_bat = create_hitter(car, "CAR DH")
        set_wrc_plus(dh_bat, 60)

        fields, problems = sim_setup.default_plan(car, SEASON)
        positions = lineup_positions(fields["lineup_vs_rhp"])
        self.assertEqual(problems, ["No hitter with a card can play C."])
        self.assertNotIn("C", positions.values())
        self.assertEqual(positions[tucker], "RF")
        self.assertEqual(positions[dh_bat], "DH")
        self.assertEqual(len(fields["lineup_vs_lhp"]), 8)
        for entry in fields["lineup_vs_rhp"]:
            self.assertIsNone(refusal(entry["player"], entry["position"]))


@override_settings(CURRENT_SEASON=SEASON, CURRENT_SEASON_TYPE="midseason", TEAM_SEASON_HALF="1h")
class SetupSimSeasonCommandTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.rosters = {t.abbreviation: Roster(t) for t in create_league_teams()}
        for roster in cls.rosters.values():
            qualify_roster(roster)

    def assert_complete_plan(self, team_obj, half):
        plan = plans.find_plan(team_obj, SEASON, half)
        self.assertIsNotNone(plan, msg=f"{team_obj.abbreviation} half {half}")
        self.assertEqual(len(plan.rotation), 5)
        self.assertIsNotNone(plan.closer_id)
        self.assertEqual(len(plan.sirp), 2)
        self.assertEqual(len(plan.bench), 2)
        self.assertEqual(len(plan.lineup_vs_lhp), 9)
        self.assertEqual(len(plan.lineup_vs_rhp), 9)
        self.assertEqual(plans.plan_errors(team_obj, SEASON, half, **plans._stored_fields(plan)), [])
        days = range(1, 82) if half == 1 else range(82, 163)
        starters = plans.starters(plan)
        self.assertEqual(sorted(starters), list(days))
        self.assertTrue(all(starters.values()), msg=f"{team_obj.abbreviation} half {half}")
        # Every day's starter is on that game's roster under the roster-move rules.
        rosters = roster_moves.HalfRosters(team_obj, SEASON, half)
        for day, game in plans.half_games(team_obj, SEASON, half).items():
            self.assertIsNone(rosters.problem(starters[day], game), msg=f"{team_obj.abbreviation} day {day}")

    def test_full_setup_gives_every_team_162_games_and_a_complete_first_half_plan(self):
        output = run_setup()
        for team_obj in models.Team.objects.all():
            self.assertEqual(len(schedule.team_games(team_obj, SEASON)), 162)
            self.assert_complete_plan(team_obj, 1)
        self.assertFalse(models.HalfPlan.objects.filter(half=2).exists())
        self.assertIn("Seed: 21", output)
        self.assertIn("Games created: 1296 (162 per team)", output)
        self.assertIn("Plans filled: 16 for half 1 (16 complete)", output)
        self.assertIn("Teams with problems: none", output)

    def test_both_halves_fills_the_second_half_too(self):
        output = run_setup("--both-halves")
        for team_obj in models.Team.objects.all():
            self.assert_complete_plan(team_obj, 1)
            self.assert_complete_plan(team_obj, 2)
        self.assertIn("Plans filled: 32 for halves 1 and 2 (32 complete)", output)
        # The second half stays locked on the normal editing path.
        self.assertFalse(plans.is_open(2))
        with self.assertRaises(plans.PlanError):
            self.rosters["ATL"].file(half=2)

    def test_a_team_with_a_missing_card_is_reported_and_the_others_still_fill(self):
        car_reliever = self.rosters["CAR"].relievers[0]
        models.Card.objects.filter(player=car_reliever).delete()
        models.Card.objects.filter(player=self.rosters["DET"].catcher).delete()
        output = run_setup()

        self.assertIn("Teams with problems: 2", output)
        self.assertIn("CAR: No card for CAR Reliever 1; left out of the plan.", output)
        self.assertIn("DET: No card for DET Catcher; left out of the plan.", output)
        self.assertIn("DET: No hitter with a card can play C.", output)
        self.assertIn("Plans filled: 16 for half 1 (14 complete)", output)
        for team_obj in models.Team.objects.exclude(abbreviation__in=["CAR", "DET"]):
            self.assert_complete_plan(team_obj, 1)

        car = plans.find_plan(team("CAR"), SEASON, 1)
        self.assertNotIn(car_reliever.id, car.sirp + car.mirp + [car.closer_id])
        self.assertTrue(all(plans.starters(car).values()))
        self.assertEqual(len(car.lineup_vs_rhp), 9)

        det = plans.find_plan(team("DET"), SEASON, 1)
        self.assertEqual(len(det.rotation), 5)
        self.assertTrue(all(plans.starters(det).values()))
        self.assertEqual(det.lineup_vs_lhp, [])
        self.assertEqual(det.lineup_vs_rhp, [])

    def snapshot(self):
        return {
            "slots": list(models.ScheduleSlot.objects.order_by("id").values_list("id", "first_day")),
            "series": list(
                models.ScheduleSeries.objects.order_by("id").values_list("id", "home_team", "road_team")
            ),
            "games": models.ScheduleGame.objects.count(),
            "plans": list(models.HalfPlan.objects.order_by("id").values()),
            "days": list(models.HalfPlanDay.objects.order_by("id").values()),
            "counters": list(models.UsageCounter.objects.order_by("id").values()),
        }

    def test_the_dry_run_changes_nothing(self):
        empty = self.snapshot()
        output = run_setup("--dry-run", "--both-halves")
        self.assertEqual(self.snapshot(), empty)
        self.assertEqual(models.ScheduleGame.objects.count(), 0)
        self.assertIn("Games created: 1296 (162 per team)", output)
        self.assertIn("Dry run: nothing saved", output)

        run_setup()
        before = self.snapshot()
        out = StringIO()
        call_command(
            "setup_sim_season", "--season", str(SEASON), "--seed", "99", "--dry-run", "--both-halves",
            stdout=out,
        )
        self.assertEqual(self.snapshot(), before)
        self.assertIn("Dry run: nothing saved", out.getvalue())

    def test_setup_refuses_once_games_are_played_and_succeeds_again_after_a_reset(self):
        run_setup()
        game = schedule.season_games(SEASON).first()
        game.home_score, game.road_score = 3, 2
        game.save()
        before = self.snapshot()
        with self.assertRaises(CommandError) as raised:
            run_setup()
        message = str(raised.exception)
        self.assertIn(f"{SEASON} has played games", message)
        self.assertIn(f"reset_sim_season --season {SEASON}", message)
        self.assertEqual(self.snapshot(), before)

        call_command(
            "reset_sim_season", "--season", str(SEASON), "--confirm", str(SEASON), "--include-schedule",
            stdout=StringIO(),
        )
        self.assertFalse(models.ScheduleGame.objects.exists())
        self.assertFalse(models.HalfPlan.objects.exists())

        output = run_setup()
        self.assertIn("Games created: 1296 (162 per team)", output)
        self.assertIn("Teams with problems: none", output)
        for team_obj in models.Team.objects.all():
            self.assertEqual(len(schedule.team_games(team_obj, SEASON)), 162)
            self.assert_complete_plan(team_obj, 1)
