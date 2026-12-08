# ABOUTME: Tests an unscheduled exhibition: which clubs can play, that the game does not count, and the page.
# ABOUTME: Opens a real engine game from the clubs' filed plans, plays it in the HUD, and checks the season is unchanged.

from django.contrib.auth.models import User
from django.test import TestCase

from tests import game_fixtures as gf
from ulmg import autoplay, depth_pacing, exhibition, models, plans, roster_moves, schedule, sim_game


def _usage():
    return list(
        models.UsageCounter.objects.order_by("player_id").values_list(
            "player_id", "starts", "outs", "at_bats", "plate_appearances"
        )
    )


class EligibilityTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        gf.create_game_season(cls)

    def test_a_club_with_both_lineups_and_a_starter_can_play(self):
        self.assertEqual(exhibition.blockers(self.home.team, gf.SEASON, 1), [])
        self.assertEqual(exhibition.blockers(self.road.team, gf.SEASON, 1), [])

    def test_a_short_lineup_against_left_handers_is_named(self):
        plan = plans.find_plan(self.home.team, gf.SEASON, 1)
        plan.lineup_vs_lhp = plan.lineup_vs_lhp[:8]
        plan.save(update_fields=["lineup_vs_lhp"])
        self.assertEqual(
            exhibition.blockers(self.home.team, gf.SEASON, 1),
            ["The lineup vs LHP is not filed."],
        )

    def test_a_short_lineup_against_right_handers_is_named(self):
        plan = plans.find_plan(self.home.team, gf.SEASON, 1)
        plan.lineup_vs_rhp = plan.lineup_vs_rhp[:8]
        plan.save(update_fields=["lineup_vs_rhp"])
        self.assertEqual(
            exhibition.blockers(self.home.team, gf.SEASON, 1),
            ["The lineup vs RHP is not filed."],
        )

    def test_nine_batters_without_a_starter_cannot_start(self):
        models.HalfPlanDay.objects.filter(plan__team=self.home.team, plan__season=gf.SEASON).update(
            auto_starter=None, manual_starter=None
        )
        self.assertEqual(exhibition.blockers(self.home.team, gf.SEASON, 1), ["No starter is filed."])

    def test_nine_batters_whose_starter_has_no_card_cannot_start(self):
        day = exhibition.plan_day(gf.SEASON, 1)
        row = models.HalfPlanDay.objects.select_related("auto_starter", "manual_starter").get(
            plan__team=self.home.team, plan__season=gf.SEASON, plan__half=1, day=day
        )
        models.Card.objects.filter(player=row.starter, season=gf.CARD_SEASON).delete()
        reasons = exhibition.blockers(self.home.team, gf.SEASON, 1)
        self.assertIn(f"{row.starter.name} has no card.", reasons)


class DoesNotCountTest(gf.EngineMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        gf.create_game_season(cls)

    def test_an_exhibition_has_a_box_score_and_leaves_the_season_unplayed(self):
        usage_before = _usage()
        slots_before = models.ScheduleSlot.objects.filter(season=gf.SEASON).count()
        scheduled_before = schedule.season_games(gf.SEASON).count()
        snapshots_before = models.HalfRosterSnapshot.objects.count()
        ulmg_before = models.PlayerStatSeason.objects.filter(
            season=gf.SEASON, classification=models.PlayerStatSeason.ULMG
        ).count()
        records_before = list(
            models.TeamSeasonRecord.objects.filter(season=gf.SEASON).values_list(
                "team_id", "wins", "losses", "runs_scored", "runs_allowed"
            )
        )

        game = exhibition.start(self.manager, self.home.team, seeds=gf.seeds())
        log = models.GameLog.objects.get(game=game)
        opened = sim_game.Play(log)
        self.assertTrue(game.exhibition)
        self.assertFalse(game.is_played)
        self.assertFalse(opened.fold.final)
        self.assertTrue(opened.fold.holds(self.manager, sim_game.HOME))
        self.assertIsNone(opened.fold.seats[sim_game.AWAY])
        self.assertFalse(log.events.filter(kind=models.GameEvent.PLATE_APPEARANCE).exists())
        self.assertFalse(log.events.filter(payload__autoplay=True).exists())
        self.assertEqual(_usage(), usage_before)
        with self.assertRaises(sim_game.GameRefused):
            autoplay.autoplay_game(game, self.manager, seeds=gf.seeds())

        sim_game.step(log, self.manager, sim_game.Play(gf.refresh(log)).sequence, seeds=gf.seeds())
        self.assertEqual(_usage(), usage_before)
        self.assertTrue(models.UsageAppearance.objects.filter(game=game).exists())
        self.assertEqual(depth_pacing.position_starts(self.road.team, gf.SEASON), {})
        self.assertEqual(depth_pacing.position_starts(self.home.team, gf.SEASON), {})

        log = gf.play_out(log, self.manager, gf.seeds())
        game.refresh_from_db()
        self.assertTrue(game.is_played)
        self.assertTrue(log.events.filter(kind=models.GameEvent.FINAL).exists())
        self.assertFalse(schedule.season_has_played_games(gf.SEASON))
        self.assertFalse(schedule.season_games(gf.SEASON).filter(pk=game.pk).exists())
        self.assertEqual(schedule.season_games(gf.SEASON).count(), scheduled_before)
        self.assertEqual(
            models.ScheduleSlot.objects.filter(season=gf.SEASON).exclude(
                slot_type=models.ScheduleSlot.EXHIBITION
            ).count(),
            slots_before,
        )
        self.assertFalse(roster_moves.half_has_started(gf.SEASON, 1))
        self.assertEqual(models.HalfRosterSnapshot.objects.count(), snapshots_before)
        self.assertEqual(
            models.PlayerStatSeason.objects.filter(
                season=gf.SEASON, classification=models.PlayerStatSeason.ULMG
            ).count(),
            ulmg_before,
        )
        self.assertEqual(
            list(
                models.TeamSeasonRecord.objects.filter(season=gf.SEASON).values_list(
                    "team_id", "wins", "losses", "runs_scored", "runs_allowed"
                )
            ),
            records_before,
        )
        self.assertEqual(_usage(), usage_before)
        self.assertFalse(models.UsageAppearance.objects.filter(game=game).exists())
        self.assertFalse(models.UsagePause.objects.filter(game=game).exists())
        self.assertFalse(models.UsageOverride.objects.filter(game=game).exists())
        self.assertEqual(depth_pacing.position_starts(self.road.team, gf.SEASON), {})
        self.assertEqual(depth_pacing.position_starts(self.home.team, gf.SEASON), {})

        page = self.client.get(f"/schedule/{gf.SEASON}/")
        self.assertNotContains(page, f"Slot {game.series.slot.number}")
        box = self.client.get(f"/games/{game.id}/box/")
        self.assertContains(box, "Exhibition:")
        self.assertContains(box, "does not count")


class ExhibitionPageTest(gf.EngineMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        gf.create_game_season(cls)

    def setUp(self):
        self.client.force_login(self.manager)

    def _select(self, response):
        body = response.content.decode()
        start = body.index('id="opponent"')
        return body[start:body.index("</select>", start)]

    def test_a_stranger_is_sent_to_log_in(self):
        self.client.logout()
        response = self.client.get("/exhibition/")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/accounts/login/", response["Location"])
        home = self.client.get("/", follow=True)
        self.assertNotContains(home, 'href="/exhibition/"')

    def test_the_menu_calls_it_an_exhibition(self):
        home = self.client.get("/")
        self.assertEqual(home.content.decode().count('href="/exhibition/"'), 2)
        self.assertContains(home, ">Exhibition<")

    def test_a_signed_in_user_without_a_club_is_told_why(self):
        self.client.force_login(User.objects.create_user("nobody"))
        response = self.client.get("/exhibition/")
        self.assertContains(response, "You don't have a club.")
        self.assertNotContains(response, ">Play the game<")

    def test_the_dropdown_marks_a_full_lineup_and_disables_a_club_without_one(self):
        other = models.Team.objects.exclude(pk__in=[self.road.team.id, self.home.team.id]).order_by("abbreviation").first()
        response = self.client.get("/exhibition/")
        select = self._select(response)
        self.assertNotIn(f'value="{self.road.team.id}"', select)
        self.assertIn(f'value="{self.home.team.id}"', select)
        self.assertIn(f"{self.home.team.abbreviation} — full lineup", select)
        value_at = select.index(f'value="{other.id}"')
        option = select[select.rfind("<option", 0, value_at):select.index(">", value_at)]
        self.assertIn("disabled", option)
        self.assertIn(f"{other.abbreviation} — Lineups are not filed.", select)

    def test_the_managers_own_club_is_refused_when_its_lineup_is_short(self):
        plan = plans.find_plan(self.road.team, gf.SEASON, 1)
        plan.lineup_vs_rhp = plan.lineup_vs_rhp[:8]
        plan.save(update_fields=["lineup_vs_rhp"])
        response = self.client.get("/exhibition/")
        self.assertContains(response, "The lineup vs RHP is not filed.")
        self.assertNotContains(response, ">Play the game<")
        posted = self.client.post("/exhibition/", {"opponent": self.home.team.id})
        self.assertEqual(posted.status_code, 200)
        self.assertFalse(models.ScheduleGame.objects.filter(exhibition=True).exists())

    def test_posting_a_club_that_is_not_full_plays_nothing(self):
        other = models.Team.objects.exclude(pk__in=[self.road.team.id, self.home.team.id]).order_by("abbreviation").first()
        response = self.client.post("/exhibition/", {"opponent": other.id})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Lineups are not filed.")
        self.assertFalse(models.ScheduleGame.objects.filter(exhibition=True).exists())

    def test_posting_your_own_club_plays_nothing(self):
        response = self.client.post("/exhibition/", {"opponent": self.road.team.id})
        self.assertContains(response, "Pick another club.")
        self.assertFalse(models.ScheduleGame.objects.filter(exhibition=True).exists())

    def test_playing_opens_the_game_and_one_plate_appearance_does_not_finish_it(self):
        usage_before = _usage()
        response = self.client.post("/exhibition/", {"opponent": self.home.team.id}, follow=True)
        self.assertEqual(response.status_code, 200)
        game = models.ScheduleGame.objects.get(exhibition=True)
        self.assertEqual(response.request["PATH_INFO"], f"/games/{game.id}/")
        self.assertContains(response, 'id="hud"')
        self.assertContains(response, "Play the next plate appearance")
        self.assertContains(response, "This game does not count")
        self.assertNotContains(response, "Autoplay this game")
        self.assertFalse(game.is_played)
        self.assertFalse(schedule.season_has_played_games(gf.SEASON))
        self.assertEqual(_usage(), usage_before)

        log = models.GameLog.objects.get(game=game)
        stepped = self.client.post(
            f"/games/{game.id}/step/",
            {"expected": sim_game.Play(log).sequence},
            follow=True,
        )
        self.assertEqual(stepped.status_code, 200)
        self.assertEqual(stepped.request["PATH_INFO"], f"/games/{game.id}/")
        self.assertEqual(len(gf.refresh(log).state["results"]), 1)
        game.refresh_from_db()
        self.assertFalse(game.is_played)
        self.assertEqual(_usage(), usage_before)
        self.assertFalse(schedule.season_has_played_games(gf.SEASON))

        box = self.client.get(f"/games/{game.id}/box/")
        self.assertContains(box, "Exhibition:")
        self.assertContains(box, "does not count")
