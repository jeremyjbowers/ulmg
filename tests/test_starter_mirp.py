# ABOUTME: Tests for the one starter an owner may name as a half's MIRP.
# ABOUTME: Uses real players, card-season lines, half plans and games. No mocks.

from django.contrib.auth.models import User
from django.test import Client, TestCase, override_settings

from tests.plan_fixtures import (
    CARD_SEASON,
    RELIEVER_STATS,
    SEASON,
    Roster,
    create_hitter,
    create_pitcher,
    create_season,
)
from tests.schedule_fixtures import create_league_teams
from ulmg import league, models, plans, usage


PURE = {"g": 28, "gs": 28, "ip": "80.0", "start_minusip": "80.0"}
BULLPEN_URL = f"/teams/atl/plan/1/{SEASON}/bullpen/"


def strikeout(game, batter, pitcher, **kwargs):
    return usage.record_plate_appearance(game, batter, pitcher, at_bat=True, outs=1, **kwargs)


def team(abbreviation):
    return models.Team.objects.get(abbreviation=abbreviation)


class StarterMirpTestCase(TestCase):
    """One pure starter per half, not the same man in both halves, and he is the exception to the block."""

    @classmethod
    def setUpTestData(cls):
        create_league_teams()
        cls.atl = team("ATL")
        cls.car = team("CAR")
        cls.roster = Roster(cls.atl)

    def setUp(self):
        row = league.load()
        row.relief_eligibility_season = CARD_SEASON
        row.starter_relief_rule = True
        row.save()
        self.hitter = create_hitter(self.atl, "ATL Batter")
        self.games = self.series(self.atl, self.car, half=1, number=1, first_day=1)
        self.second_half = self.series(self.atl, self.car, half=2, number=2, first_day=82)

    def series(self, home, road, *, half, number, first_day):
        slot = models.ScheduleSlot.objects.create(
            season=SEASON,
            half=half,
            number=number,
            slot_type=models.ScheduleSlot.DIVISION,
            length=4,
            first_day=first_day,
        )
        series = models.ScheduleSeries.objects.create(slot=slot, home_team=home, road_team=road)
        return [
            models.ScheduleGame.objects.create(series=series, day=first_day + i) for i in range(4)
        ]

    def pure(self, name, club=None):
        return create_pitcher(club or self.atl, name, stats=dict(PURE))

    def plan(self, club=None, half=1):
        club = club or self.atl
        roster = self.roster if club == self.atl else None
        closer = roster.relievers[0] if roster else create_pitcher(club, f"{club.abbreviation} Closer", stats=RELIEVER_STATS)
        sirp = roster.relievers[1] if roster else create_pitcher(club, f"{club.abbreviation} SIRP", stats=RELIEVER_STATS)
        mirp = roster.swingman if roster else create_pitcher(club, f"{club.abbreviation} MIRP", stats=dict(usage_swingman()))
        rotation = [p.id for p in roster.starters] if roster else []
        return models.HalfPlan.objects.create(
            team=club,
            season=SEASON,
            half=half,
            rotation=rotation,
            closer=closer,
            sirp=[sirp.id],
            mirp=[mirp.id],
        )

    def save(self, plan, **kwargs):
        players = models.Player.objects.in_bulk(list(plan.sirp or []) + list(plan.mirp or []))
        fields = {
            "closer": plan.closer,
            "sirp": [players[i] for i in plan.sirp],
            "mirp": [players[i] for i in plan.mirp],
        }
        fields.update(kwargs)
        return plans.save_bullpen(plan, **fields)

    def test_a_half_keeps_one_starter_mirp_until_he_is_cleared(self):
        first = self.pure("ATL First")
        second = self.pure("ATL Second")
        plan = self.plan()
        self.save(plan, starter_mirp=first)
        plan.refresh_from_db()
        self.assertEqual(plan.starter_mirp_id, first.id)

        with self.assertRaises(plans.PlanError) as raised:
            self.save(plan, starter_mirp=second)
        self.assertIn("Clear him before naming another.", " ".join(raised.exception.errors))
        plan.refresh_from_db()
        self.assertEqual(plan.starter_mirp_id, first.id)

        # Naming him again is the same slot, not a second man.
        self.save(plan, starter_mirp=first)
        # A bullpen save that does not mention the slot leaves him there.
        self.save(plan)
        plan.refresh_from_db()
        self.assertEqual(plan.starter_mirp_id, first.id)

        self.save(plan, starter_mirp=None)
        plan.refresh_from_db()
        self.assertIsNone(plan.starter_mirp_id)
        self.save(plan, starter_mirp=second)
        plan.refresh_from_db()
        self.assertEqual(plan.starter_mirp_id, second.id)

    def test_the_same_player_is_refused_in_the_other_half(self):
        spare = self.pure("ATL Spare")
        self.save(self.plan(half=1), starter_mirp=spare)
        with self.settings(TEAM_SEASON_HALF="2h"):
            with self.assertRaises(plans.PlanError) as raised:
                self.save(self.plan(half=2), starter_mirp=spare)
        self.assertIn("already the MIRP in the other half", " ".join(raised.exception.errors))
        self.assertIsNone(models.HalfPlan.objects.get(team=self.atl, half=2).starter_mirp_id)

    def test_a_player_can_be_named_when_the_other_half_has_no_plan(self):
        spare = self.pure("ATL Spare")
        self.save(self.plan(half=1), starter_mirp=spare)
        self.assertFalse(models.HalfPlan.objects.filter(half=2).exists())
        self.assertEqual(models.HalfPlan.objects.get(half=1).starter_mirp_id, spare.id)

    def test_the_same_player_is_refused_in_the_other_half_after_he_changes_teams(self):
        spare = self.pure("ATL Spare")
        self.save(self.plan(half=1), starter_mirp=spare)
        spare.team = self.car
        spare.save()
        with self.settings(TEAM_SEASON_HALF="2h"):
            with self.assertRaises(plans.PlanError) as raised:
                self.save(self.plan(self.car, half=2), starter_mirp=spare)
        self.assertIn("already the MIRP in the other half", " ".join(raised.exception.errors))
        self.assertIsNone(models.HalfPlan.objects.get(team=self.car, half=2).starter_mirp_id)
        self.assertEqual(models.HalfPlan.objects.get(team=self.atl, half=1).starter_mirp_id, spare.id)

    def test_a_pitcher_who_is_not_a_pure_starter_is_refused(self):
        plan = self.plan()
        with self.assertRaises(plans.PlanError) as raised:
            self.save(plan, starter_mirp=self.roster.relievers[0])
        self.assertIn(
            f"{self.roster.relievers[0].name} did not start, so he cannot be the MIRP.",
            raised.exception.errors,
        )
        with self.assertRaises(plans.PlanError) as raised:
            self.save(plan, starter_mirp=self.roster.swingman)
        self.assertIn(
            f"{self.roster.swingman.name} has pitched in relief in the last 3 years, so he cannot be the MIRP.",
            raised.exception.errors,
        )
        plan.refresh_from_db()
        self.assertIsNone(plan.starter_mirp_id)

    def test_the_designated_starter_can_relieve_and_every_other_pure_starter_cannot(self):
        named = self.pure("ATL Named")
        other = self.pure("ATL Other")
        self.save(self.plan(), starter_mirp=named)

        game = self.games[0]
        self.assertTrue(usage.check_pitcher(named, game).legal)
        self.assertTrue(usage.check_pitcher(named, game, starting=True).legal)
        reads = usage.LedgerReads(SEASON)
        self.assertTrue(usage.check_pitcher(named, game, reads=reads).legal)
        refused = usage.check_pitcher(other, game, reads=reads)
        self.assertFalse(refused.legal)
        self.assertIn("only start", refused.reason)

        strikeout(game, self.hitter, named)
        appearance = models.UsageAppearance.objects.get(player=named, game=game)
        self.assertFalse(appearance.started)
        self.assertEqual(appearance.outs, 1)
        with self.assertRaises(usage.UsageViolation):
            strikeout(self.games[1], self.hitter, other)
        self.assertFalse(models.UsageAppearance.objects.filter(player=other).exists())

        # The exception is this half. The other half still blocks him.
        later = usage.check_pitcher(named, self.second_half[0])
        self.assertFalse(later.legal)
        self.assertIn("only start", later.reason)

    def test_innings_follow_the_existing_starter_and_reliever_caps(self):
        named = self.pure("ATL Named")
        self.save(self.plan(), starter_mirp=named)
        expected = usage.caps_from_stats(
            {},
            dict(PURE),
            card_season=CARD_SEASON,
            relief_rule=True,
            relieved=True,
        )
        counter = usage.counter_for(named, SEASON)
        self.assertEqual(counter.innings_cap_outs, expected["innings_cap_outs"])
        self.assertEqual(counter.confined_innings_cap_outs, expected["confined_innings_cap_outs"])
        self.assertGreater(counter.confined_innings_cap_outs, counter.innings_cap_outs)
        # Only in relief: the reliever table, until he starts.
        self.assertEqual(usage.season_innings_cap(counter), expected["confined_innings_cap_outs"])
        strikeout(self.games[0], self.hitter, named, pitcher_starting=True)
        counter = usage.counter_for(named, SEASON)
        self.assertEqual(counter.starts, 1)
        self.assertEqual(usage.season_innings_cap(counter), expected["innings_cap_outs"])

    def test_he_can_be_saved_in_the_bullpen_and_another_pure_starter_cannot(self):
        named = self.pure("ATL Named")
        other = self.pure("ATL Other")
        plan = self.plan()
        with self.assertRaises(plans.PlanError) as raised:
            self.save(plan, closer=other)
        self.assertTrue(any("cannot be in the bullpen" in error for error in raised.exception.errors))
        self.save(plan, starter_mirp=named, closer=named)
        plan.refresh_from_db()
        self.assertEqual(plan.closer_id, named.id)
        self.assertEqual(plan.starter_mirp_id, named.id)
        with self.assertRaises(plans.PlanError) as raised:
            self.save(plan, closer=other)
        self.assertTrue(any("cannot be in the bullpen" in error for error in raised.exception.errors))
        plan.refresh_from_db()
        self.assertEqual(plan.closer_id, named.id)

    def test_with_the_rule_off_any_starter_may_relieve_and_the_designation_is_kept(self):
        row = league.load()
        row.starter_relief_rule = False
        row.save()
        named = self.pure("ATL Named")
        other = self.pure("ATL Other")
        plan = self.plan()
        self.save(plan, starter_mirp=named, closer=other)
        plan.refresh_from_db()
        self.assertEqual(plan.starter_mirp_id, named.id)
        self.assertEqual(plan.closer_id, other.id)
        self.assertTrue(usage.check_pitcher(named, self.games[0]).legal)
        self.assertTrue(usage.check_pitcher(other, self.games[0]).legal)
        self.assertIsNone(usage.counter_for(named, SEASON).innings_cap_outs)
        self.assertIsNone(usage.card_caps(other, SEASON)["innings_cap_outs"])
        strikeout(self.games[0], self.hitter, other)
        self.assertEqual(models.UsageCounter.objects.get(player=other).outs, 1)

    def test_another_card_year_keeps_the_old_rules_and_the_designation(self):
        row = league.load()
        row.relief_eligibility_season = CARD_SEASON - 1
        row.save()
        named = self.pure("ATL Named")
        other = self.pure("ATL Other")
        self.save(self.plan(), starter_mirp=named)
        self.assertEqual(models.HalfPlan.objects.get(half=1).starter_mirp_id, named.id)
        self.assertTrue(usage.check_pitcher(named, self.games[0]).legal)
        self.assertTrue(usage.check_pitcher(other, self.games[0]).legal)
        self.assertIsNone(usage.card_caps(named, SEASON)["innings_cap_outs"])


def usage_swingman():
    return {"g": 40, "gs": 8, "ip": "90.0", "start_minusip": "45.0", "relief_minusip": "45.0"}


def stack_html(body):
    return body.split("data-stack", 1)[1].split("<form", 1)[0]


def create_owner(username, club):
    user = User.objects.create_user(username, f"{username}@example.com", "password")
    owner = models.Owner.objects.create(user=user, name=f"{username} owner", email=user.email)
    club.owner_obj = owner
    club.save()
    return user


@override_settings(CURRENT_SEASON=SEASON, CURRENT_SEASON_TYPE="midseason", TEAM_SEASON_HALF="1h")
class StarterMirpPageTestCase(TestCase):
    """The bullpen page has one slot: pick a pure starter, or clear it."""

    @classmethod
    def setUpTestData(cls):
        create_season()
        cls.atl = team("ATL")
        cls.car = team("CAR")
        cls.roster = Roster(cls.atl)
        cls.owner = create_owner("atl", cls.atl)

    def setUp(self):
        row = league.load()
        row.relief_eligibility_season = CARD_SEASON
        row.starter_relief_rule = True
        row.save()
        self.client = Client()
        self.client.force_login(self.owner)
        self.roster.file()

    def pure(self, name):
        return create_pitcher(self.atl, name, stats={"g": 28, "gs": 28, "ip": "160.0", "start_minusip": "160.0"})

    def post(self, **extra):
        data = {
            "closer": self.roster.relievers[0].id,
            "sirp": [self.roster.relievers[1].id],
            "mirp": [self.roster.swingman.id],
            "bullpen_logic": "traditional",
        }
        data.update(extra)
        return self.client.post(BULLPEN_URL, data)

    def test_the_owner_names_one_pure_starter_and_the_page_says_why_not(self):
        named = self.pure("ATL Named")
        other = self.pure("ATL Other")
        body = self.client.get(BULLPEN_URL).content.decode()
        select = body.split('name="starter_mirp"', 1)[1].split("</select>", 1)[0]
        self.assertIn(f'value="{named.id}"', select)
        self.assertIn(f'value="{other.id}"', select)
        self.assertNotIn(f'value="{self.roster.relievers[0].id}"', select)
        self.assertNotIn(f'value="{self.roster.swingman.id}"', select)
        self.assertNotIn(f'data-player="{named.id}"', stack_html(body))

        response = self.post(starter_mirp=named.id)
        self.assertEqual(response.status_code, 302)
        plan = models.HalfPlan.objects.get(team=self.atl, season=SEASON, half=1)
        self.assertEqual(plan.starter_mirp_id, named.id)
        # Saving the bullpen again without a new man leaves the slot.
        self.roster.file()
        plan.refresh_from_db()
        self.assertEqual(plan.starter_mirp_id, named.id)

        page = self.client.get(BULLPEN_URL).content.decode()
        self.assertIn(f'data-player="{named.id}"', stack_html(page))
        self.assertNotIn(f'data-player="{other.id}"', stack_html(page))
        saved = self.post(starter_mirp=named.id, closer=named.id)
        self.assertEqual(saved.status_code, 302)
        plan.refresh_from_db()
        self.assertEqual(plan.closer_id, named.id)

        refused = self.post(starter_mirp=other.id)
        self.assertEqual(refused.status_code, 400)
        self.assertIn("Clear him before naming another.", refused.content.decode())
        plan.refresh_from_db()
        self.assertEqual(plan.starter_mirp_id, named.id)

        cleared = self.post(starter_mirp="")
        self.assertEqual(cleared.status_code, 302)
        plan.refresh_from_db()
        self.assertIsNone(plan.starter_mirp_id)

    def test_the_page_refuses_a_man_who_is_not_a_pure_starter_or_is_the_other_halfs_mirp(self):
        named = self.pure("ATL Named")
        models.HalfPlan.objects.create(team=self.car, season=SEASON, half=2, starter_mirp=named)
        body = self.client.get(BULLPEN_URL).content.decode()
        self.assertIn(
            f"{named.name} is already the MIRP in the other half, so he cannot be this half&#x27;s MIRP.",
            body,
        )
        select = body.split('name="starter_mirp"', 1)[1].split("</select>", 1)[0]
        self.assertNotIn(f'value="{named.id}"', select)

        refused = self.post(starter_mirp=self.roster.relievers[0].id)
        self.assertEqual(refused.status_code, 400)
        self.assertIn(
            f"{self.roster.relievers[0].name} did not start, so he cannot be the MIRP.",
            refused.content.decode(),
        )
        swung = self.post(starter_mirp=self.roster.swingman.id)
        self.assertEqual(swung.status_code, 400)
        self.assertIn(
            f"{self.roster.swingman.name} has pitched in relief in the last 3 years, so he cannot be the MIRP.",
            swung.content.decode(),
        )
        self.assertIsNone(models.HalfPlan.objects.get(team=self.atl, half=1).starter_mirp_id)
