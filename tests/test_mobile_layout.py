# ABOUTME: The site frame on phones and TVs: the versioned stylesheet, a compact phone header, wide tables that scroll in place and a TV scale.
# ABOUTME: Renders real pages for a signed-in manager and checks the markup each phone and TV rule depends on.

import re

from django.contrib.auth.models import User
from django.contrib.staticfiles import finders
from django.test import Client, TestCase, override_settings

from ulmg import models


def _table_is_wrapped(html, table_class):
    """True when the table with this class sits directly inside an overflow-x-auto box."""
    pattern = r'<div class="[^"]*overflow-x-auto[^"]*">\s*<table class="' + re.escape(table_class)
    return re.search(pattern, html) is not None


class ThemeStylesheetTests(TestCase):
    def test_the_theme_stylesheet_ships_with_the_app(self):
        path = finders.find("css/theme.css")
        self.assertIsNotNone(path, "ulmg/static/css/theme.css must be in the repo so collectstatic publishes it")
        css = open(path).read()
        self.assertIn(".nav-dropdown-content", css)
        self.assertIn(".fixed-header", css)

    def test_phones_get_a_header_that_scrolls_away(self):
        css = open(finders.find("css/theme.css")).read()
        phone = css[css.index("@media (max-width: 639px)"):]
        self.assertRegex(phone, r"\.fixed-header\s*\{[^}]*position:\s*static")

    def test_a_phone_on_its_side_gets_the_same_header(self):
        css = open(finders.find("css/theme.css")).read()
        landscape = css[css.index("@media (max-height: 500px)"):]
        self.assertRegex(landscape, r"\.fixed-header\s*\{[^}]*position:\s*static")

    def test_touch_screens_get_bigger_controls_and_no_zoom_on_focus(self):
        css = open(finders.find("css/theme.css")).read()
        touch = css[css.index("@media (pointer: coarse)"):]
        self.assertRegex(touch, r"min-height:\s*36px")
        self.assertRegex(touch, r"font-size:\s*16px")

    def test_scrolled_tables_pin_the_first_column_on_phones(self):
        css = open(finders.find("css/theme.css")).read()
        phone = css[css.index("@media (max-width: 639px)"):]
        self.assertIn(":first-child", phone)
        self.assertIn("position: sticky", phone)

    def test_tv_mode_scales_the_page_and_shows_focus(self):
        css = open(finders.find("css/theme.css")).read()
        self.assertIn("html.tv", css)
        self.assertIn(":focus-visible", css)


@override_settings(CURRENT_SEASON=2026, CURRENT_SEASON_TYPE="offseason", DRAFT_PREP_SEASON_TYPE="offseason")
class PhoneFramePageTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.user = User.objects.create_user(username="mgr", password="secret")
        self.owner = models.Owner.objects.create(user=self.user, name="Manager")
        self.team = models.Team.objects.create(city="Test City", abbreviation="TST", nickname="Testers", owner_obj=self.owner)
        self.wishlist = models.Wishlist.objects.create(owner=self.owner)
        player = models.Player.objects.create(name="Watched Veteran", position="OF", level="V")
        models.WishlistPlayer.objects.create(wishlist=self.wishlist, player=player, rank=1)
        self.client.login(username="mgr", password="secret")

    def test_search_lives_in_the_phone_menu_not_its_own_row(self):
        html = self.client.get("/trades/").content.decode()
        self.assertNotIn('id="mobile-search-toggle"', html)
        menu = html[html.index('id="mobile-menu"'):]
        self.assertIn('action="/search/name/"', menu[: menu.index("</form>")])

    def test_phone_header_row_keeps_only_my_team_beside_the_menu(self):
        html = self.client.get("/trades/").content.decode()
        self.assertRegex(html, r'href="/my/api-keys/" class="underline hidden sm:inline"')
        self.assertRegex(html, r'href="/accounts/logout/" class="underline hidden sm:inline"')

    def test_filter_players_moves_into_the_phone_menu(self):
        html = self.client.get("/trades/").content.decode()
        self.assertIn('id="filter-toggle-bar" class="hidden sm:block', html)
        self.assertIn('id="mobile-filter-open"', html)

    def test_the_header_offset_is_zero_when_the_header_is_not_fixed(self):
        html = self.client.get("/trades/").content.decode()
        self.assertIn("getComputedStyle(fixedHeader).position === 'fixed'", html)

    def test_pages_load_the_tv_switch(self):
        html = self.client.get("/trades/").content.decode()
        self.assertIn("ulmg-tv", html)
        self.assertIn("SmartTV", html)

    def test_draft_tiers_stack_on_phones(self):
        html = self.client.get("/my/offseason/draft/").content.decode()
        self.assertIn('id="tier-board" class="grid grid-cols-1 md:grid-cols-5', html)

    def test_draft_board_drags_wait_for_a_press_on_touch(self):
        html = self.client.get("/my/offseason/draft/").content.decode()
        self.assertIn("delayOnTouchOnly: true", html)


class WideTableTemplateTests(TestCase):
    """Tables wider than a phone scroll inside their own box instead of pushing the page sideways."""

    def _template(self, name):
        return open(f"ulmg/templates/{name}").read()

    def test_usage_tables_scroll_in_place(self):
        self.assertTrue(_table_is_wrapped(self._template("usage.html"), "usage-table"))
        self.assertTrue(_table_is_wrapped(self._template("team_usage.html"), "usage-table"))

    def test_team_stat_tables_scroll_in_place(self):
        html = self._template("team_stats.html")
        self.assertTrue(_table_is_wrapped(html, "team-batting"))
        self.assertTrue(_table_is_wrapped(html, "team-pitching"))
