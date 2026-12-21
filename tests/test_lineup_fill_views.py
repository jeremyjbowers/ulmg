# ABOUTME: The lineup pages show each spot's share of its plate appearances and the fill-ins under capped starters.
# ABOUTME: Posts the real lineup form with fill-ins as the owner and reads the public lineups page.

import re

from django.test import override_settings

from tests.plan_fixtures import SEASON
from tests.test_half_plan_views import EDIT_URL, PLAN_URL, PlanViewsTestCase, form_data
from ulmg import lineup_depth, models

GREEN = "#15803d"
ORANGE = "#c2410c"


def spot_html(body, prefix, order):
    """One batting spot of one lineup card, up to the next spot."""
    column = body.split(f'class="lineup-column" data-lineup="{prefix}"', 1)[1].split('class="lineup-column"', 1)[0]
    chunk = column.split(f'data-index="{order}"', 1)[1]
    return chunk.split('data-index="', 1)[0]


@override_settings(CURRENT_SEASON=SEASON, CURRENT_SEASON_TYPE="midseason", TEAM_SEASON_HALF="1h")
class LineupFillViewsTestCase(PlanViewsTestCase):
    def setUp(self):
        super().setUp()
        self.designated = self.roster.hitters[-1]
        self.utility = self.roster.bench[0]
        models.UsageCounter.objects.create(player=self.designated, season=SEASON, plate_appearances_cap=300)
        models.UsageCounter.objects.create(player=self.utility, season=SEASON, plate_appearances_cap=400)

    def with_fill(self, data, prefix="vs_rhp", order=9, player=None):
        data = dict(data)
        data[f"{prefix}_fill_{order}"] = [(player or self.utility).id]
        return data

    def test_a_capped_starter_shows_his_share_and_a_fill_in_box(self):
        self.roster.file()
        body = self.as_user(self.owner).get(EDIT_URL).content.decode()
        designated = spot_html(body, "vs_rhp", 9)
        coverage = lineup_depth.describe(self.saved_plan())
        dh = next(item for item in coverage.spots["vs_rhp"] if item.position == "DH")
        self.assertLess(dh.percent, 100)
        self.assertIn(f">{dh.percent}%<", designated)
        self.assertIn(f"{dh.starter_pa} of {dh.target} PA", designated)
        self.assertIn(ORANGE, designated)
        self.assertRegex(designated, r'data-fill-box(?![^>]*\bhidden\b)')
        self.assertIn(f"Short {dh.short} PA", designated)
        catcher = spot_html(body, "vs_rhp", 1)
        self.assertIn(">100%<", catcher)
        self.assertIn(GREEN, catcher)
        self.assertIn("Unlimited", catcher)
        self.assertRegex(catcher, r"data-fill-box[^>]*\bhidden\b")
        self.assertIn(f'data-target="{coverage.targets["vs_rhp"]}"', body)
        self.assertIn(f'data-player="{self.designated.id}" data-kind="h"', body)
        games, season_games = lineup_depth.season_counts(self.atl, SEASON, 1)
        utility_budget = lineup_depth.half_budget(400, 0, 1, games, season_games)
        self.assertRegex(body, rf'data-player="{self.utility.id}"[^>]*data-budget="{utility_budget}"')
        self.assertRegex(body, rf'data-player="{self.roster.catcher.id}"[^>]*data-budget="unlimited"')

    def test_the_owner_saves_a_fill_in_and_sees_it_under_the_spot(self):
        self.roster.file()
        client = self.as_user(self.owner)
        response = client.post(EDIT_URL, self.with_fill(form_data(self.roster)), follow=True)
        self.assertRedirects(response, PLAN_URL)
        plan = self.saved_plan()
        self.assertEqual(plan.lineup_fills, {"vs_rhp": {"DH": [self.utility.id]}})
        dh = next(item for item in lineup_depth.describe(plan).spots["vs_rhp"] if item.position == "DH")
        self.assertEqual(dh.percent, 100)

        body = client.get(EDIT_URL).content.decode()
        designated = spot_html(body, "vs_rhp", 9)
        self.assertIn(f'name="vs_rhp_fill_9" value="{self.utility.id}"', designated)
        self.assertIn(f'data-player="{self.utility.id}"', designated)
        self.assertIn(f"+{dh.fills[0][1]} PA", designated)
        self.assertIn(">100%<", designated)
        self.assertIn(GREEN, designated)

        public = self.client.get(PLAN_URL).content.decode()
        designated = spot_html(public, "vs_rhp", 9)
        self.assertIn(">100%<", designated)
        self.assertIn(self.utility.name, designated)
        self.assertIn(f"+{dh.fills[0][1]} PA", designated)
        self.assertNotIn("data-fill-box", public)

    def test_a_fill_in_moves_with_the_position_when_the_order_changes(self):
        self.roster.file()
        lineup = self.roster.lineup()
        lineup[0]["order"], lineup[8]["order"] = 9, 1
        data = form_data(self.roster, vs_rhp=sorted(lineup, key=lambda entry: entry["order"]))
        response = self.as_user(self.owner).post(EDIT_URL, self.with_fill(data, order=1), follow=True)
        self.assertRedirects(response, PLAN_URL)
        self.assertEqual(self.saved_plan().lineup_fills, {"vs_rhp": {"DH": [self.utility.id]}})

    def test_a_fill_in_who_starts_on_the_card_is_refused(self):
        self.roster.file()
        starter = self.roster.fielders[0]
        response = self.as_user(self.owner).post(EDIT_URL, self.with_fill(form_data(self.roster), player=starter))
        self.assertEqual(response.status_code, 400)
        self.assertIn(
            f"Fill-ins vs RHP: {starter.name} starts on this card, so he can&#x27;t fill in at DH.",
            response.content.decode(),
        )
        self.assertEqual(self.saved_plan().lineup_fills, {})

    def test_the_editor_explains_the_percent(self):
        body = self.as_user(self.owner).get(EDIT_URL).content.decode()
        self.assertIn("data-fill-script", body)
        self.assertTrue(re.search(r"Each spot bats about \d+ PA vs LHP and \d+ PA vs RHP this half", body))
