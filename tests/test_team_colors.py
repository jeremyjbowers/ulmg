# ABOUTME: Tests for a team's palette: two to five colors, edited on the team admin.
# ABOUTME: Seeds those colors from MLB club colors, or from the home stadium's club.

from django.apps import apps
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.test import Client, TestCase

from ulmg import models
from ulmg.admin import TeamAdmin, TeamColorInline
from ulmg.team_colors import palette_for, seed_team_colors


# Hex lists from teamcolorcodes.com, in that site's order, including white.
# The club key is the match: a clear ULMG club, or the MLB team at its park.
EXPECTED = {
    "ATL": ["#CE1141", "#13274F", "#EAAA00", "#FFFFFF"],
    "DCM": ["#AB0003", "#14225A", "#FFFFFF"],
    "PIT": ["#27251F", "#FDB827", "#FFFFFF"],
    "CIN": ["#C6011F", "#000000", "#FFFFFF"],
    "CLE": ["#00385D", "#E50022", "#FFFFFF"],
    "DET": ["#0C2340", "#FA4616", "#FFFFFF"],
    "KCB": ["#004687", "#BD9B60", "#FFFFFF"],
    "NYH": ["#003087", "#E4002C", "#0C2340", "#C4CED3", "#FFFFFF"],
    "CAR": ["#12284B", "#FFC52F", "#FFFFFF"],
    "LOU": ["#005A9C", "#EF3E42", "#A5ACAF", "#FFFFFF"],
    "CHI": ["#2F241D", "#FFC425", "#FFFFFF"],
    "ABQ": ["#A71930", "#E3D4AD", "#000000", "#30CED8", "#FFFFFF"],
    "DEL": ["#E81828", "#002D72", "#FFFFFF"],
    "HCH": ["#0E3386", "#CC3433", "#FFFFFF"],
    "LNG": ["#002D72", "#FF5910", "#FFFFFF"],
    "PEN": ["#003087", "#E4002C", "#0C2340", "#C4CED3", "#FFFFFF"],
}

CLUBS = {
    "ATL": ("Atlanta", "Crackers"),
    "DCM": ("DC", "Metropolitans"),
    "PIT": ("Pittsburgh", "Pirates"),
    "CIN": ("Cincinnati", "Reds"),
    "CLE": ("Cleveland", "Clementes"),
    "DET": ("Detroit", "Voyageurs"),
    "KCB": ("Kansas City", "Beefsteaks"),
    "NYH": ("New York", "Highlanders"),
    "CAR": ("Carolina", "Coyotes"),
    "LOU": ("Louisville", "Sluggers"),
    "CHI": ("Chicago", "Scofflaws"),
    "ABQ": ("Albuquerque", "Redbirds"),
    "DEL": ("Delaware River", "Mud Beavers"),
    "HCH": ("Hub City", "Hawks"),
    "LNG": ("Long Island", "Ducks"),
    "PEN": ("Peninsula", "Pressmen"),
}


def _colors(abbreviation):
    return list(
        models.TeamColor.objects.filter(team__abbreviation=abbreviation)
        .order_by("sort_order")
        .values_list("hex", flat=True)
    )


class PaletteTest(TestCase):
    def test_a_clear_club_uses_that_clubs_colors(self):
        self.assertEqual(
            [code for _name, code in palette_for(abbreviation="ATL", city="Atlanta", nickname="Crackers")],
            EXPECTED["ATL"],
        )
        self.assertEqual(
            [code for _name, code in palette_for(abbreviation="DCM", city="DC", nickname="Metropolitans")],
            EXPECTED["DCM"],
        )

    def test_an_unclear_club_uses_the_park_team(self):
        padres = [code for _name, code in palette_for(mlb_team="San Diego")]
        self.assertEqual(padres, EXPECTED["CHI"])
        self.assertEqual(
            [code for _name, code in palette_for(mlb_team="D-backs")],
            EXPECTED["ABQ"],
        )
        self.assertIsNone(palette_for(abbreviation="ZZZ", city="Chicago", nickname="Scofflaws", mlb_team="Chicago"))
        self.assertIsNone(palette_for(abbreviation="ZZZ", city="Somewhere", nickname="Wanderers"))

    def test_every_palette_is_two_to_five_hex_colors(self):
        for abbreviation, codes in EXPECTED.items():
            city, nickname = CLUBS[abbreviation]
            palette = palette_for(abbreviation=abbreviation, city=city, nickname=nickname)
            self.assertGreaterEqual(len(palette), 2, abbreviation)
            self.assertLessEqual(len(palette), 5, abbreviation)
            self.assertEqual([code for _name, code in palette], codes)


class TeamColorModelTest(TestCase):
    def setUp(self):
        self.team = models.Team.objects.create(abbreviation="ATL", city="Atlanta", nickname="Crackers")

    def test_the_color_row_points_at_the_team(self):
        field = models.TeamColor._meta.get_field("team")
        self.assertEqual(field.related_model, models.Team)
        self.assertFalse(field.many_to_many)

    def test_a_sixth_slot_and_a_bad_hex_are_rejected(self):
        row = models.TeamColor(team=self.team, name="Scarlet", hex="#CE1141", sort_order=6)
        with self.assertRaises(ValidationError):
            row.full_clean()
        row = models.TeamColor(team=self.team, name="Scarlet", hex="scarlet", sort_order=1)
        with self.assertRaises(ValidationError):
            row.full_clean()

    def test_two_colors_cannot_share_a_slot(self):
        models.TeamColor.objects.create(team=self.team, name="Scarlet", hex="#CE1141", sort_order=1)
        duplicate = models.TeamColor(team=self.team, name="Navy", hex="#13274F", sort_order=1)
        with self.assertRaises(ValidationError):
            duplicate.full_clean()


class TeamColorAdminTest(TestCase):
    def setUp(self):
        self.team = models.Team.objects.create(abbreviation="ATL", city="Atlanta", nickname="Crackers")
        user = User.objects.create_superuser("commish", "commish@example.com", "password")
        self.client = Client()
        self.client.force_login(user)

    def test_colors_are_an_inline_of_two_to_five(self):
        self.assertIn(TeamColorInline, TeamAdmin.inlines)
        self.assertEqual(TeamColorInline.model, models.TeamColor)
        self.assertEqual(TeamColorInline.min_num, 2)
        self.assertEqual(TeamColorInline.max_num, 5)
        self.assertTrue(TeamColorInline.validate_min)
        self.assertTrue(TeamColorInline.validate_max)

    def test_saving_fewer_than_two_colors_is_rejected(self):
        url = f"/admin/ulmg/team/{self.team.pk}/change/"
        data = _form(self.client.get(url))
        data["colors-TOTAL_FORMS"] = "1"
        data["colors-0-name"] = "Scarlet"
        data["colors-0-hex"] = "#CE1141"
        data["colors-0-sort_order"] = "1"
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.team.colors.count(), 0)
        self.assertIn("at least", response.content.decode().lower())

    def test_saving_two_colors_keeps_them(self):
        url = f"/admin/ulmg/team/{self.team.pk}/change/"
        data = _form(self.client.get(url))
        data["colors-TOTAL_FORMS"] = "2"
        data["colors-0-name"] = "Scarlet"
        data["colors-0-hex"] = "#CE1141"
        data["colors-0-sort_order"] = "1"
        data["colors-1-name"] = "Navy Blue"
        data["colors-1-hex"] = "#13274F"
        data["colors-1-sort_order"] = "2"
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, 302, response.content.decode()[:500])
        self.assertEqual(_colors("ATL"), ["#CE1141", "#13274F"])


class SeedTeamColorsTest(TestCase):
    def test_seed_paints_every_club_and_does_not_clobber_an_edit(self):
        for abbreviation, (city, nickname) in CLUBS.items():
            models.Team.objects.create(abbreviation=abbreviation, city=city, nickname=nickname)
        seed_team_colors(apps)
        for abbreviation, codes in EXPECTED.items():
            self.assertEqual(_colors(abbreviation), codes, abbreviation)
        edited = models.TeamColor.objects.get(team__abbreviation="ATL", sort_order=1)
        edited.hex = "#010203"
        edited.save()
        seed_team_colors(apps)
        self.assertEqual(_colors("ATL")[0], "#010203")
        self.assertEqual(models.TeamColor.objects.filter(team__abbreviation="ATL").count(), len(EXPECTED["ATL"]))

    def test_an_unlisted_club_takes_its_home_stadium_team(self):
        venue = models.Venue.objects.create(
            name="Petco Park", mlb_team="Padres", mlb_venue_id="2680", mlb_venue_url="https://example.test/petco",
        )
        models.Team.objects.create(abbreviation="ZZZ", city="Chicago", nickname="Scofflaws", home_field=venue)
        seed_team_colors(apps)
        self.assertEqual(_colors("ZZZ"), EXPECTED["CHI"])

    def test_an_unlisted_club_with_no_park_is_left_alone(self):
        models.Team.objects.create(abbreviation="ZZZ", city="Chicago", nickname="Scofflaws")
        seed_team_colors(apps)
        self.assertEqual(_colors("ZZZ"), [])


def _form(response):
    """Posted fields from an admin change page, including empty inline rows."""
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(response.content, "html.parser")
    form = soup.select_one("#team_form") or soup.select_one("form")
    data = {}
    for field in form.select("input, select, textarea"):
        name = field.get("name")
        if not name:
            continue
        if field.name == "input" and field.get("type") in ("submit", "button"):
            continue
        if field.name == "input" and field.get("type") == "checkbox":
            if field.has_attr("checked"):
                data[name] = field.get("value") or "on"
            continue
        if field.name == "select":
            chosen = field.select_one("option[selected]")
            data[name] = chosen.get("value") if chosen and chosen.get("value") is not None else ""
            continue
        data[name] = field.get("value") or ""
    return data
