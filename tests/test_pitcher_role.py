# ABOUTME: The s, r, and sr badge on pitcher cards, from the bullpen's relief eligibility.
# ABOUTME: Uses real players, card-season lines, half plans, and the bullpen, rotation, and schedule pages.

import re

from django.test import Client, TestCase, override_settings

from tests.plan_fixtures import CARD_SEASON, SEASON, Roster, create_pitcher, create_season
from tests.schedule_fixtures import create_league_teams
from tests.test_half_plan_views import articles, create_owner, slot_html, stack_html
from ulmg import league, models, plans, usage


PURE = {"g": 28, "gs": 28, "ip": "160.0", "start_minusip": "160.0"}
ONE_RELIEF = {"g": 29, "gs": 28, "ip": "160.0", "start_minusip": "160.0", "relief_minusip": "0.0"}
RELIEF_OUTS = {"g": 28, "gs": 28, "ip": "160.1", "start_minusip": "160.0", "relief_minusip": "0.1"}
ROTATION_URL = f"/teams/atl/plan/1/{SEASON}/rotation/"
BULLPEN_URL = f"/teams/atl/plan/1/{SEASON}/bullpen/"
SCHEDULE_URL = f"/teams/atl/schedule/{SEASON}/"


def enable_rule(on=True, year=CARD_SEASON):
    row = league.load()
    row.starter_relief_rule = on
    row.relief_eligibility_season = year
    row.save()


def team(abbreviation="ATL"):
    return models.Team.objects.get(abbreviation=abbreviation)


def badges_for(players, half=1, **kwargs):
    found = usage.role_badges(
        players, CARD_SEASON, season=SEASON, halves=(half,), extra_half=half, **kwargs
    )
    return found[half]


def role_mark(article):
    """The letter inside the badge, which is a mark rather than parentheses."""
    found = re.search(r'class="role-badge\b[^"]*"[^>]*>([^<]*)</span>', article)
    return found.group(1) if found else None


class RoleBadgeTestCase(TestCase):
    """s, r, and sr follow the same block the bullpen uses."""

    @classmethod
    def setUpTestData(cls):
        create_league_teams()
        cls.atl = team()

    def setUp(self):
        enable_rule()

    def test_a_pure_starter_is_s_a_reliever_is_r_and_a_starter_who_has_relieved_is_sr(self):
        pure = create_pitcher(self.atl, "ATL Pure", stats=dict(PURE))
        reliever = create_pitcher(self.atl, "ATL Pen", stats={"g": 60, "gs": 0, "ip": "65.0", "relief_minusip": "65.0"})
        appeared = create_pitcher(self.atl, "ATL Appearance", stats=dict(ONE_RELIEF))
        outs = create_pitcher(self.atl, "ATL Outs", stats=dict(RELIEF_OUTS))

        badges = badges_for([pure, reliever, appeared, outs])

        self.assertEqual(badges[pure.id], "s")
        self.assertEqual(badges[reliever.id], "r")
        self.assertEqual(badges[appeared.id], "sr")
        self.assertEqual(badges[outs.id], "sr")
        self.assertEqual(set(badges.values()), {"s", "r", "sr"})

    def test_the_mirp_is_sr_and_every_other_pure_starter_stays_s(self):
        named = create_pitcher(self.atl, "ATL Named", stats=dict(PURE))
        other = create_pitcher(self.atl, "ATL Other", stats=dict(PURE))
        models.HalfPlan.objects.create(team=self.atl, season=SEASON, half=1, starter_mirp=named)

        badges = badges_for([named, other])

        self.assertEqual(badges[named.id], "sr")
        self.assertEqual(badges[other.id], "s")

    def test_a_mirp_named_on_the_form_before_the_save_is_sr(self):
        named = create_pitcher(self.atl, "ATL Posted", stats=dict(PURE))
        badges = badges_for([named], extra_mirp_id=named.id)
        self.assertEqual(badges[named.id], "sr")

    def test_the_other_halfs_mirp_stays_s_in_this_half(self):
        named = create_pitcher(self.atl, "ATL Other Half", stats=dict(PURE))
        models.HalfPlan.objects.create(team=self.atl, season=SEASON, half=2, starter_mirp=named)
        halves = usage.role_badges([named], CARD_SEASON, season=SEASON, halves=(1, 2))
        self.assertEqual(halves[1][named.id], "s")
        self.assertEqual(halves[2][named.id], "sr")

    def test_with_the_rule_off_starters_are_sr_and_there_is_no_s(self):
        enable_rule(on=False)
        pure = create_pitcher(self.atl, "ATL Pure Off", stats=dict(PURE))
        reliever = create_pitcher(self.atl, "ATL Pen Off", stats={"g": 40, "gs": 0, "ip": "40.0"})
        badges = badges_for([pure, reliever])
        self.assertEqual(badges[pure.id], "sr")
        self.assertEqual(badges[reliever.id], "r")
        self.assertNotIn("s", badges.values())

    def test_another_card_year_has_no_s(self):
        enable_rule(year=CARD_SEASON - 1)
        pure = create_pitcher(self.atl, "ATL Other Year", stats=dict(PURE))
        reliever = create_pitcher(self.atl, "ATL Pen Year", stats={"g": 40, "gs": 0, "ip": "40.0"})
        badges = badges_for([pure, reliever])
        self.assertEqual(badges[pure.id], "sr")
        self.assertEqual(badges[reliever.id], "r")
        self.assertNotIn("s", badges.values())


@override_settings(CURRENT_SEASON=SEASON, CURRENT_SEASON_TYPE="midseason", TEAM_SEASON_HALF="1h")
class RoleBadgePagesTestCase(TestCase):
    """The bullpen, the rotation, and the schedule print the badge next to the name."""

    @classmethod
    def setUpTestData(cls):
        create_season()
        cls.atl = team()
        cls.roster = Roster(cls.atl)
        cls.owner = create_owner("atl-role", cls.atl)

    def setUp(self):
        enable_rule()
        self.client = Client()
        self.client.force_login(self.owner)

    def assert_badge(self, article, role, name):
        self.assertIsNotNone(article, name)
        self.assertRegex(article, rf"{re.escape(name)}</a>\s*<span class=\"role-badge")
        self.assertIn("bg-gray-800", article[article.index("role-badge"):article.index("role-badge") + 180])
        self.assertIn("text-white", article[article.index("role-badge"):article.index("role-badge") + 180])
        self.assertEqual(role_mark(article), role)
        self.assertNotIn(f"({role})", article)

    def cards(self, body, player):
        return articles(body, player.id)

    def test_the_three_pages_show_s_r_and_sr_next_to_the_name(self):
        plan = self.roster.file()
        mirp = self.roster.starters[0]
        starter = self.roster.starters[1]
        plan.starter_mirp = mirp
        plan.save(update_fields=["starter_mirp"])
        spare = create_pitcher(self.atl, "ATL Spare", stats=dict(PURE))
        # The day he already starts. Making it manual shows his card in the grid.
        day = plan.days.filter(auto_starter=starter).order_by("day").first().day
        plans.assign_starters(plan, {day: starter})

        rotation = self.client.get(ROTATION_URL).content.decode()
        bullpen = self.client.get(BULLPEN_URL).content.decode()
        schedule = self.client.get(SCHEDULE_URL).content.decode()

        self.assert_badge(self.cards(rotation, starter)[0], "s", starter.name)
        self.assertNotIn(f'data-player="{self.roster.relievers[0].id}"', stack_html(rotation))
        self.assert_badge(self.cards(rotation, self.roster.swingman)[0], "sr", self.roster.swingman.name)
        self.assert_badge(self.cards(rotation, mirp)[0], "sr", mirp.name)
        self.assert_badge(self.cards(rotation, spare)[0], "s", spare.name)

        pen_stack = stack_html(bullpen)
        self.assert_badge(self.cards(pen_stack, self.roster.relievers[0])[0], "r", self.roster.relievers[0].name)
        self.assert_badge(self.cards(pen_stack, self.roster.swingman)[0], "sr", self.roster.swingman.name)
        self.assertNotIn(f'data-player="{starter.id}"', pen_stack)
        self.assertNotIn(f'data-player="{spare.id}"', pen_stack)
        self.assertIsNone(role_mark_exact_s(pen_stack))

        schedule_stack = stack_html(schedule)
        self.assert_badge(self.cards(schedule_stack, starter)[0], "s", starter.name)
        self.assert_badge(self.cards(schedule_stack, mirp)[0], "sr", mirp.name)
        grid = schedule.split(f'id="day-{day}"', 1)[1].split('id="day-', 1)[0]
        self.assert_badge(self.cards(grid, starter)[0], "s", starter.name)

    def test_a_reliever_is_absent_from_the_rotation_picker(self):
        plan = self.roster.file()
        mirp = self.roster.starters[0]
        starter = self.roster.starters[1]
        plan.starter_mirp = mirp
        plan.save(update_fields=["starter_mirp"])
        reliever = self.roster.relievers[0]
        swingman = self.roster.swingman

        page = self.client.get(ROTATION_URL).content.decode()
        picker = stack_html(page)

        self.assertNotIn(f'data-player="{reliever.id}"', picker)
        self.assert_badge(self.cards(picker, starter)[0], "s", starter.name)
        self.assert_badge(self.cards(picker, swingman)[0], "sr", swingman.name)
        self.assert_badge(self.cards(picker, mirp)[0], "sr", mirp.name)

        pen = stack_html(self.client.get(BULLPEN_URL).content.decode())
        self.assertIn(f'data-player="{reliever.id}"', pen)

        plan.rotation = [reliever.id, *plan.rotation]
        plan.save(update_fields=["rotation"])
        filed = self.client.get(ROTATION_URL).content.decode()
        self.assertNotIn(f'data-player="{reliever.id}"', stack_html(filed))
        self.assertIn(f'data-player="{reliever.id}"', slot_html(filed, 1))

    def test_with_the_rule_off_the_rotation_has_no_s(self):
        enable_rule(on=False)
        self.roster.file()
        body = self.client.get(ROTATION_URL).content.decode()
        starter = self.roster.starters[0]
        self.assert_badge(self.cards(body, starter)[0], "sr", starter.name)
        self.assertNotIn(f'data-player="{self.roster.relievers[0].id}"', stack_html(body))
        self.assertIsNone(role_mark_exact_s(body))


def role_mark_exact_s(body):
    """An s badge, which sr does not match."""
    return re.search(r'class="role-badge\b[^"]*"[^>]*>s</span>', body)
