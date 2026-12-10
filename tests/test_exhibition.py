# ABOUTME: Tests an unscheduled exhibition: which clubs can play, that the game does not count, and the page.
# ABOUTME: Starts on the lineups page, then plays a real engine game in the HUD, and checks the season is unchanged.

from django.contrib.auth.models import Group, User
from django.test import TestCase

from tests import game_fixtures as gf
from ulmg import autoplay, depth_pacing, exhibition, models, plans, roster_moves, schedule, sim_game, utils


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


class HomeSeatTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        gf.create_game_season(cls)

    def test_the_owner_opens_in_his_own_clubs_home_seat(self):
        game = exhibition.start(self.manager, self.home.team)
        self.assertEqual(game.series.home_team, self.road.team)
        self.assertEqual(game.series.road_team, self.home.team)
        self.assertEqual(sim_game.open_seat_choices(self.manager, game), [(sim_game.HOME,)])
        self.assertIsNone(sim_game.seat_refusal(self.manager, game, sim_game.HOME))
        self.assertEqual(
            sim_game.seat_refusal(self.manager, game, sim_game.AWAY),
            "You play your club. The other club is played by its computer.",
        )

    def test_a_sim_tester_who_owns_the_club_still_opens_at_home(self):
        group, _ = Group.objects.get_or_create(name=utils.SIM_TESTERS_GROUP)
        self.manager.groups.add(group)
        self.manager.is_superuser = True
        self.manager.save(update_fields=["is_superuser"])
        game = exhibition.start(self.manager, self.home.team)
        self.assertEqual(sim_game.open_seat_choices(self.manager, game), [(sim_game.HOME,)])
        self.assertIsNone(sim_game.seat_refusal(self.manager, game, sim_game.HOME))
        self.assertEqual(
            sim_game.seat_refusal(self.manager, game, sim_game.AWAY),
            "You play your club. The other club is played by its computer.",
        )
        stranger = User.objects.create_superuser("other-tester", "other@example.com", "pw")
        self.assertEqual(
            sim_game.open_seat_choices(stranger, game),
            [(sim_game.AWAY,), (sim_game.HOME,), (sim_game.AWAY, sim_game.HOME)],
        )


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

        game = exhibition.start(self.manager, self.home.team)
        self.assertTrue(game.exhibition)
        self.assertFalse(models.GameLog.objects.filter(game=game).exists())
        self.assertEqual(_usage(), usage_before)

        log = sim_game.open_game(game, self.manager, (sim_game.HOME,), seeds=gf.seeds())
        sim_game.confirm_lineups(log, self.manager)
        opened = sim_game.Play(log)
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

    def _default_seat(self, body):
        start = body.index('id="seats"')
        select = body[start:body.index("</select>", start)]
        marker = 'value="'
        at = select.index(marker) + len(marker)
        return select[at:select.index('"', at)]

    def _call_groups(self, html):
        def group(name):
            return html.split(f'class="hud-group hud-{name}', 1)[1].split("</div>", 1)[0]

        return group("offense"), group("defense")

    def _options(self, body, name):
        marker = f'name="{name}"'
        start = body.index(marker)
        return body[start:body.index("</select>", start)]

    def _lineup_post(self, prefix, entries):
        data = {}
        for entry in entries:
            data[f"{prefix}player-{entry['order']}"] = entry["player"].id
            data[f"{prefix}position-{entry['order']}"] = entry["position"]
        return data

    def _planned_starter(self, roster):
        day = exhibition.plan_day(gf.SEASON, 1)
        row = models.HalfPlanDay.objects.select_related("auto_starter", "manual_starter").get(
            plan__team=roster.team, plan__season=gf.SEASON, plan__half=1, day=day
        )
        return row.starter

    def test_playing_opens_the_lineups_for_both_clubs(self):
        usage_before = _usage()
        response = self.client.post("/exhibition/", {"opponent": self.home.team.id}, follow=True)
        self.assertEqual(response.status_code, 200)
        game = models.ScheduleGame.objects.get(exhibition=True)
        self.assertEqual(response.request["PATH_INFO"], f"/games/{game.id}/")
        self.assertEqual(game.series.home_team, self.road.team)
        self.assertEqual(game.series.road_team, self.home.team)
        body = response.content.decode()
        self.assertIn("Proceed with this lineup", body)
        self.assertIn("This lineup is for this game.", body)
        self.assertIn("Your plan doesn't change.", body)
        self.assertIn("Your plans stay as they are.", body)
        self.assertNotIn("Spot-start or change this day in the plan", body)
        self.assertIn(f'action="/games/{game.id}/open/"', body)
        self.assertIn('name="away-player-1"', body)
        self.assertIn('name="home-player-1"', body)
        self.assertIn('<option value="home">Home</option>', body)
        self.assertNotIn('<option value="away">Away</option>', body)
        home_pitchers = self._options(body, "home-starter")
        away_pitchers = self._options(body, "away-starter")
        home_planned = self._planned_starter(self.road)
        away_planned = self._planned_starter(self.home)
        self.assertIn(f'value="{home_planned.id}" selected', home_pitchers)
        self.assertIn(f'value="{away_planned.id}" selected', away_pitchers)
        self.assertIn(f'value="{self.road.starters[1].id}"', home_pitchers)
        self.assertIn(f'value="{self.home.starters[1].id}"', away_pitchers)
        self.assertIn(f'value="{self.road.bench[1].id}"', self._options(body, "home-player-9"))
        self.assertIn(f'value="{self.home.bench[1].id}"', self._options(body, "away-player-9"))
        self.assertNotIn('id="hud"', body)
        self.assertNotIn("Autoplay this game", body)
        self.assertNotIn("It is not in the standings", body)
        self.assertFalse(models.GameLog.objects.filter(game=game).exists())
        self.assertFalse(game.is_played)
        self.assertFalse(schedule.season_has_played_games(gf.SEASON))
        self.assertEqual(_usage(), usage_before)

    def test_a_tester_who_proceeds_plays_his_club_while_it_fields(self):
        group, _ = Group.objects.get_or_create(name=utils.SIM_TESTERS_GROUP)
        self.manager.groups.add(group)
        started = self.client.post("/exhibition/", {"opponent": self.home.team.id}, follow=True)
        body = started.content.decode()
        self.assertIn('<option value="home">Home</option>', body)
        self.assertNotIn('<option value="away">Away</option>', body)
        self.assertIn('name="away-player-1"', body)
        self.assertIn('name="home-player-1"', body)
        self.assertEqual(self._default_seat(body), sim_game.HOME)
        game = models.ScheduleGame.objects.get(exhibition=True)
        refused = self.client.post(f"/games/{game.id}/open/", {"seats": sim_game.AWAY}, follow=True)
        self.assertContains(refused, "You play your club. The other club is played by its computer.")
        self.assertFalse(models.GameLog.objects.filter(game=game).exists())

        response = self.client.post(
            f"/games/{game.id}/open/",
            {"seats": self._default_seat(body)},
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        offense, defense = self._call_groups(html)
        self.assertIn(f"<b>{self.home.team.abbreviation} computer</b>", offense)
        self.assertIn(f"<b>{self.road.team.abbreviation} (you)</b>", defense)
        self.assertIn(f"{self.road.team.abbreviation} in the field", html)
        play = sim_game.Play(models.GameLog.objects.get(game=game))
        self.assertEqual(play.state["half"], "top")
        self.assertEqual(play.state["inning"], 1)
        self.assertTrue(play.fold.holds(self.manager, sim_game.HOME))
        self.assertIsNone(play.fold.seats[sim_game.AWAY])

    def test_proceeding_uses_both_pitchers_and_lineups_then_the_hud(self):
        usage_before = _usage()
        started = self.client.post("/exhibition/", {"opponent": self.home.team.id}, follow=True)
        game = models.ScheduleGame.objects.get(exhibition=True)
        self.assertEqual(started.request["PATH_INFO"], f"/games/{game.id}/")
        home_planned = self._planned_starter(self.road)
        away_planned = self._planned_starter(self.home)
        home_starter = next(pitcher for pitcher in self.road.starters if pitcher.id != home_planned.id)
        away_starter = next(pitcher for pitcher in self.home.starters if pitcher.id != away_planned.id)
        home_lineup = self.road.lineup()
        away_lineup = self.home.lineup()
        home_lineup[-1] = {"order": 9, "player": self.road.bench[1], "position": "DH"}
        away_lineup[-1] = {"order": 9, "player": self.home.bench[1], "position": "DH"}
        data = {
            "seats": sim_game.HOME,
            "home-starter": home_starter.id,
            "away-starter": away_starter.id,
        }
        data.update(self._lineup_post("home-", home_lineup))
        data.update(self._lineup_post("away-", away_lineup))
        response = self.client.post(f"/games/{game.id}/open/", data, follow=True)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.request["PATH_INFO"], f"/games/{game.id}/")
        self.assertContains(response, 'id="hud"')
        html = response.content.decode()
        offense, defense = self._call_groups(html)
        self.assertIn(f"<b>{self.home.team.abbreviation} computer</b>", offense)
        self.assertIn(f"<b>{self.road.team.abbreviation} (you)</b>", defense)
        self.assertIn(f"{self.road.team.abbreviation} in the field", html)
        self.assertNotIn(f"<b>{self.home.team.abbreviation} (you)</b>", offense)
        self.assertContains(response, 'id="exhibition-badge"')
        self.assertContains(response, "Exhibition, does not count")
        self.assertNotContains(response, "It is not in the standings")
        self.assertNotContains(response, "it does not change stats")
        self.assertNotContains(response, 'id="exhibition-note"')
        self.assertContains(response, "Play the next plate appearance")
        self.assertNotContains(response, "Autoplay this game")
        log = models.GameLog.objects.get(game=game)
        play = sim_game.Play(log)
        self.assertTrue(play.fold.holds(self.manager, sim_game.HOME))
        self.assertIsNone(play.fold.seats[sim_game.AWAY])
        self.assertEqual(play.state[sim_game.HOME]["pitcher_slot"], str(home_starter.id))
        self.assertEqual(play.state[sim_game.AWAY]["pitcher_slot"], str(away_starter.id))
        self.assertEqual(play.state[sim_game.HOME]["lineup"][8]["id"], str(self.road.bench[1].id))
        self.assertEqual(play.state[sim_game.AWAY]["lineup"][8]["id"], str(self.home.bench[1].id))
        self.assertEqual(self._planned_starter(self.road), home_planned)
        self.assertEqual(self._planned_starter(self.home), away_planned)
        home_plan = plans.find_plan(self.road.team, gf.SEASON, 1)
        away_plan = plans.find_plan(self.home.team, gf.SEASON, 1)
        self.assertNotIn(self.road.bench[1].id, [entry["player"] for entry in home_plan.lineup_vs_rhp])
        self.assertNotIn(self.home.bench[1].id, [entry["player"] for entry in away_plan.lineup_vs_rhp])
        self.assertFalse(game.is_played)
        self.assertEqual(_usage(), usage_before)
        self.assertFalse(schedule.season_has_played_games(gf.SEASON))

        stepped = self.client.post(
            f"/games/{game.id}/step/",
            {"expected": play.sequence},
            follow=True,
        )
        self.assertEqual(stepped.status_code, 200)
        self.assertEqual(stepped.request["PATH_INFO"], f"/games/{game.id}/")
        self.assertContains(stepped, 'id="exhibition-badge"')
        self.assertEqual(len(gf.refresh(log).state["results"]), 1)
        game.refresh_from_db()
        self.assertFalse(game.is_played)
        self.assertEqual(_usage(), usage_before)
        self.assertFalse(schedule.season_has_played_games(gf.SEASON))
        self.assertEqual(depth_pacing.position_starts(self.road.team, gf.SEASON), {})
        self.assertEqual(depth_pacing.position_starts(self.home.team, gf.SEASON), {})

        box = self.client.get(f"/games/{game.id}/box/")
        self.assertContains(box, "Exhibition:")
        self.assertContains(box, "does not count")
