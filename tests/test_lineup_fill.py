# ABOUTME: Tests for filling lineup cards and the position depth chart from the Computer page.
# ABOUTME: One test per strategy's batting-order rule, using the cards and rate stats the site already stores.

from django.contrib.auth.models import User
from django.test import Client, TestCase, override_settings

from ulmg import depth, lineup_fill, models, plans
from tests.plan_fixtures import CARD_SEASON, SEASON, Roster, create_hitter, create_season

SPOTS = ["C", "1B", "2B", "3B", "SS", "LF", "CF", "RF", "DH"]
FIELD = ["C", "1B", "2B", "3B", "SS", "LF", "CF", "RF"]
COMPUTER_URL = f"/teams/atl/plan/1/{SEASON}/computer/"


def create_owner(username, team):
    user = User.objects.create_user(username, f"{username}@example.com", "password")
    owner = models.Owner.objects.create(user=user, name=f"{username} owner", email=user.email)
    team.owner_obj = owner
    team.save()
    return user


def hitter_rates(bb=0.08, single=0.14, hr=0.02, double=0.04, triple=0.005, hbp=0.01, k=0.20):
    rates = {
        "k": k, "bb": bb, "hbp": hbp, "single": single,
        "double": double, "triple": triple, "hr": hr,
    }
    rates["bip_out"] = round(1 - sum(rates.values()), 6)
    return rates


def _glove(spot, runs):
    """A rating at his own spot and a poor one everywhere else he can legally stand."""
    if spot == "C":
        return {"C": runs}
    if spot == "1B":
        return {"1B": runs}
    ratings = {position: -40.0 for position in FIELD if position != "C"}
    if spot == "DH":
        ratings["C"] = -40.0
        return ratings
    ratings[spot] = runs
    return ratings


def make_hitter(team, spot, *, spd=5, defense=1.0, bb=0.08, single=0.14, hr=0.02, war=1.0):
    player = create_hitter(
        team,
        f"{team.abbreviation} {spot}",
        position=spot,
        defense=_glove(spot, defense),
        primary=spot,
    )
    card = models.Card.objects.get(player=player, season=CARD_SEASON)
    card.spd = spd
    card.hitter_rates = hitter_rates(bb=bb, single=single, hr=hr)
    card.save()
    stats = models.PlayerStatSeason.objects.get(
        player=player, season=CARD_SEASON, classification="1-mlb", is_career=False
    )
    stats.hit_stats = dict(stats.hit_stats or {})
    stats.hit_stats["war"] = war
    stats.save()
    return player


def assert_lineups(test, plan, expected):
    """Both cards follow expected, and each starter is unlimited at his depth-chart spot."""
    plan.refresh_from_db()
    expected_ids = [player.id for player in expected]
    for field in ("lineup_vs_rhp", "lineup_vs_lhp"):
        lineup = getattr(plan, field)
        test.assertEqual([row["player"] for row in lineup], expected_ids, field)
        test.assertEqual(sorted(row["position"] for row in lineup), sorted(plans.LINEUP_POSITIONS), field)
    chart = models.DepthChart.objects.get(team=plan.team, season=plan.season)
    filed = {row.bucket: row for row in chart.assignments.all()}
    for row in plan.lineup_vs_rhp:
        test.assertEqual(filed[row["position"]].player_id, row["player"])
        test.assertTrue(filed[row["position"]].unlimited)
    test.assertFalse(chart.assignments.filter(bucket__in=["SP", "RP"]).exists())


@override_settings(CURRENT_SEASON=SEASON, CURRENT_SEASON_TYPE="midseason", TEAM_SEASON_HALF="1h")
class LineupFillOrderTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        create_season()
        cls.chi = models.Team.objects.get(abbreviation="CHI")

    def fill(self, strategy):
        plan = plans.plan_for(self.chi, SEASON, 1)
        lineup_fill.fill(plan, strategy)
        return plan

    def test_traditional_bats_the_two_best_power_hitters_third_and_fourth(self):
        # The two big bats are the slowest runners. Speed, then the glove, orders everyone else.
        # RF is created before C, so a lower id cannot be what puts the better glove ahead.
        made = {}
        for spot, spd, glove, hr in (
            ("SS", 9, 5, 0.02),
            ("LF", 8, 4, 0.02),
            ("3B", 7, 6, 0.02),
            ("2B", 6, 7, 0.02),
            ("1B", 5, 8, 0.02),
            ("RF", 4, 2, 0.02),
            ("C", 4, 9, 0.02),
            ("CF", 1, 3, 0.07),
            ("DH", 1, 0, 0.10),
        ):
            made[spot] = make_hitter(
                self.chi, spot, spd=spd, defense=glove, hr=hr, single=round(0.16 - hr, 3)
            )
        expected = [made[spot] for spot in ("SS", "LF", "CF", "DH", "3B", "2B", "1B", "C", "RF")]
        assert_lineups(self, self.fill("traditional"), expected)

    def test_offense_heavy_orders_the_lineup_by_on_base_plus_slugging(self):
        # Walk rate stays put, so on-base percentage is tied. Extra bases raise OPS.
        # Players are created in position order, which is not the OPS order.
        hrs = {
            "CF": 0.09, "DH": 0.08, "SS": 0.07, "1B": 0.06, "RF": 0.05,
            "3B": 0.04, "LF": 0.03, "C": 0.02, "2B": 0.01,
        }
        made = {
            spot: make_hitter(self.chi, spot, hr=hr, single=round(0.17 - hr, 3))
            for spot, hr in ((spot, hrs[spot]) for spot in SPOTS)
        }
        expected = [made[spot] for spot in ("CF", "DH", "SS", "1B", "RF", "3B", "LF", "C", "2B")]
        assert_lineups(self, self.fill("offense-heavy"), expected)

    def test_defense_heavy_orders_the_lineup_by_the_glove_and_bats_the_dh_last(self):
        # Created from the bottom of the glove order, so creation order cannot pass this.
        gloves = {"C": 9, "1B": 8, "2B": 7, "3B": 6, "SS": 5, "LF": 4, "CF": 3, "RF": 2, "DH": 0}
        made = {
            spot: make_hitter(self.chi, spot, defense=gloves[spot])
            for spot in ("DH", "RF", "CF", "LF", "SS", "3B", "2B", "1B", "C")
        }
        expected = [made[spot] for spot in ("C", "1B", "2B", "3B", "SS", "LF", "CF", "RF", "DH")]
        assert_lineups(self, self.fill("defense-heavy"), expected)

    def test_sabermetric_orders_the_lineup_by_on_base_percentage(self):
        # A higher walk rate is a higher on-base percentage and a lower OPS, so the two rules disagree.
        # Created from the worst on-base hitter up, which is also best-OPS-first.
        made = {}
        for spot, bb, hr in (
            ("1B", 0.04, 0.09),
            ("3B", 0.06, 0.08),
            ("LF", 0.08, 0.07),
            ("RF", 0.10, 0.06),
            ("DH", 0.12, 0.05),
            ("CF", 0.14, 0.04),
            ("SS", 0.16, 0.03),
            ("2B", 0.18, 0.02),
            ("C", 0.20, 0.01),
        ):
            made[spot] = make_hitter(self.chi, spot, bb=bb, hr=hr, single=0.10)
        expected = [made[spot] for spot in ("C", "2B", "SS", "CF", "DH", "RF", "LF", "3B", "1B")]
        assert_lineups(self, self.fill("sabermetric"), expected)

    def test_optimal_orders_the_lineup_by_wins_above_replacement(self):
        # Created in position order. The batting order follows WAR, not that sequence.
        wars = {
            "LF": 9.0, "3B": 8.0, "DH": 7.0, "RF": 6.0, "1B": 5.0,
            "CF": 4.0, "SS": 3.0, "2B": 2.0, "C": 1.0,
        }
        made = {
            spot: make_hitter(self.chi, spot, war=wars[spot], defense=5)
            for spot in SPOTS
        }
        expected = [made[spot] for spot in ("LF", "3B", "DH", "RF", "1B", "CF", "SS", "2B", "C")]
        assert_lineups(self, self.fill("optimal"), expected)


@override_settings(CURRENT_SEASON=SEASON, CURRENT_SEASON_TYPE="midseason", TEAM_SEASON_HALF="1h")
class LineupFillPageTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        create_season()
        cls.atl = models.Team.objects.get(abbreviation="ATL")
        cls.car = models.Team.objects.get(abbreviation="CAR")
        cls.roster = Roster(cls.atl)
        cls.owner = create_owner("atl_fill", cls.atl)
        cls.other_owner = create_owner("car_fill", cls.car)

    def setUp(self):
        self.client = Client()

    def test_the_owner_fills_lineups_and_the_depth_chart_from_the_computer_page(self):
        plan = self.roster.file(bullpen_logic=models.HalfPlan.SAVE_PEN)
        chart = depth.ensure(self.atl, SEASON)
        depth.add_player(chart, self.roster.starters[0], depth.STARTS, 162, False)
        client = Client()
        client.force_login(self.owner)
        page = client.get(COMPUTER_URL)
        self.assertEqual(page.status_code, 200)
        body = page.content.decode()
        self.assertIn("Fill lineups and depth charts", body)
        self.assertIn('name="fill_lineups"', body)
        self.assertIn('name="lineup_strategy" value="traditional"', body)
        for value in ("traditional", "offense-heavy", "defense-heavy", "sabermetric", "optimal"):
            self.assertIn(f'data-lineup-choice="{value}"', body)
        self.assertIn("The two best power hitters bat third and fourth", body)
        self.assertIn("on-base plus slugging", body)
        self.assertIn("The designated hitter bats last", body)
        self.assertIn("On-base percentage", body)
        self.assertIn("wins above replacement", body)

        response = client.post(
            COMPUTER_URL, {"fill_lineups": "1", "lineup_strategy": "sabermetric"}, follow=True
        )
        self.assertRedirects(response, COMPUTER_URL)
        self.assertIn("Filled the lineups and the depth chart.", response.content.decode())
        plan.refresh_from_db()
        self.assertEqual(len(plan.lineup_vs_rhp), 9)
        self.assertEqual(len(plan.lineup_vs_lhp), 9)
        self.assertEqual(plan.bullpen_logic, models.HalfPlan.SAVE_PEN)
        self.assertEqual(plan.rotation, [player.id for player in self.roster.starters])
        self.assertEqual(plan.closer_id, self.roster.relievers[0].id)
        filed = {row.bucket: row for row in chart.assignments.all()}
        self.assertEqual(filed[depth.STARTS].player_id, self.roster.starters[0].id)
        self.assertEqual(filed[depth.STARTS].amount, 162)
        for row in plan.lineup_vs_rhp:
            self.assertEqual(filed[row["position"]].player_id, row["player"])
            self.assertTrue(filed[row["position"]].unlimited)
        self.assertNotIn(depth.BULLPEN, filed)

        refused = client.post(COMPUTER_URL, {"fill_lineups": "1", "lineup_strategy": "wild"})
        self.assertEqual(refused.status_code, 400)
        self.assertIn("traditional, offense-heavy, defense-heavy, sabermetric or optimal", refused.content.decode())
        plan.refresh_from_db()
        self.assertEqual(len(plan.lineup_vs_rhp), 9)

        other = Client()
        other.force_login(self.other_owner)
        self.assertNotIn("Fill lineups and depth charts", other.get(COMPUTER_URL).content.decode())
        blocked = other.post(COMPUTER_URL, {"fill_lineups": "1", "lineup_strategy": "optimal"})
        self.assertEqual(blocked.status_code, 403)
        plan.refresh_from_db()
        self.assertEqual(plan.bullpen_logic, models.HalfPlan.SAVE_PEN)
