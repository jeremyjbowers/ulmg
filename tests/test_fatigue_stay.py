# ABOUTME: Tests the fatigue stay-in penalty: the coach's warning, the per-batter ramp past the line, and a clean pitching change.
# ABOUTME: Plays a real game on the real engine. A pitcher past his line stays in, and nobody is injured or forced out.

from django.test import TestCase
from django.utils.html import escape

from tests import game_fixtures as gf
from ulmg import models, sim_game

Event = models.GameEvent
AWAY, HOME = sim_game.AWAY, sim_game.HOME
WARNING = "he's got nothing left, I'd pull him."
LEAGUE_PITCHER = {"k": 0.226, "bb": 0.084, "hbp": 0.011, "hr": 0.031, "h": 0.192}
TWO_HUNDRED = {
    "k": 0.2,
    "bb": 0.0,
    "hbp": 0.0,
    "single": 0.2,
    "double": 0.0,
    "triple": 0.0,
    "hr": 0.0,
    "bip_out": 0.6,
}


class FatigueStayTest(gf.EngineMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        gf.create_game_season(cls)

    def setUp(self):
        self.next_seed = gf.seeds()
        self.url = f"/games/{self.game.id}/"

    def post(self, action, user=None, **data):
        self.client.force_login(user or self.tester)
        return self.client.post(f"{self.url}{action}/", data, follow=True)

    def page(self, user=None):
        self.client.force_login(user or self.tester)
        return self.client.get(self.url).content.decode()

    def log(self):
        return models.GameLog.objects.get(game=self.game)

    def open(self, seats="away,home"):
        self.post("open", seats=seats)
        return self.log()

    def play(self, log=None):
        return sim_game.Play(gf.refresh(log or self.log()))

    def step(self, log=None):
        log = gf.refresh(log or self.log())
        sim_game.step(log, self.tester, sim_game.Play(log).sequence, seeds=self.next_seed)
        return gf.refresh(log)

    def odds(self, log=None):
        return {label: pct for _key, label, pct in sim_game.matchup_odds(self.play(log))}

    def prepare(self, log, side):
        """A neutral park, no gloves, a league pitcher and a .200 hitter, so the matchup is the card."""
        log = gf.refresh(log)
        state = log.state
        batting = sim_game.other_side(side)
        roster = self.road if batting == AWAY else self.home
        gf.set_rates(roster.hitters + roster.bench, TWO_HUNDRED)
        pitching = self.home if side == HOME else self.road
        for pitcher in pitching.starters + pitching.relievers + [pitching.swingman]:
            models.Card.objects.filter(player=pitcher).update(pitcher_rates=dict(LEAGUE_PITCHER))
        for park in state["parks"]:
            park["run_factor"] = 1.0
            for key in ("single_factor", "double_factor", "triple_factor", "hr_factor"):
                park.pop(key, None)
        for club in (AWAY, HOME):
            for entry in state[club]["lineup"]:
                entry["rates"] = dict(TWO_HUNDRED)
                if entry.get("defense"):
                    entry["defense"]["rating"] = 0.0
            for card in state[club]["pitchers"]:
                card["rates"] = dict(LEAGUE_PITCHER)
                if card.get("defense"):
                    card["defense"]["rating"] = 0.0
        log.state = state
        log.save(update_fields=["state"])
        return gf.refresh(log)

    def spend(self, log, side):
        log = gf.refresh(log)
        state = log.state
        pitcher_id = state[side]["pitcher_slot"]
        fatigue = state[side]["fatigue"][str(pitcher_id)]
        fatigue["effort"] = fatigue["ceiling"]
        log.state = state
        log.save(update_fields=["state"])
        return gf.refresh(log)

    def assert_rate(self, odds, label, percent):
        self.assertAlmostEqual(odds[label], percent, places=4)

    def assert_tired(self, before, after):
        """Past the line, the next batter gets more hits off him and strikes out less than the one before."""
        self.assertGreater(after["Single"], before["Single"])
        self.assertLess(after["Strikeout"], before["Strikeout"])
        self.assertLess(after["Out in play"], before["Out in play"])

    def test_leaving_him_in_warns_and_each_batter_past_the_line_hits_harder(self):
        log = self.prepare(self.open(), HOME)
        fresh = self.odds(log)
        self.assert_rate(fresh, "Single", 20.0)
        self.assertNotIn("Pitching coach", self.page())

        log = self.spend(log, HOME)
        html = self.page()
        said = escape(WARNING)
        self.assertIn("Pitching coach", html)
        self.assertIn(said, html)
        self.assertIn("<b>Gassed</b>", html)
        self.assertIn('id="hud-play"', html)
        self.assertNotIn('id="hud-play" disabled', html)
        self.assertNotIn("must come out", html)
        first = self.odds(log)
        self.assert_tired(fresh, first)

        starter = self.home.starters[0]
        log = self.step(log)
        state = log.state
        self.assertEqual(state[HOME]["pitcher_slot"], str(starter.id))
        self.assertNotIn(str(starter.id), state[HOME]["unavailable"])
        self.assertFalse(models.PlayerStatSeason.objects.filter(player=starter, is_injured=True).exists())
        self.assertIsNone(self.play(log).need())
        second = self.odds(log)
        self.assert_tired(first, second)
        self.assertIn(said, self.page())

        play = self.play(log)
        sim_game.change_pitcher(
            log, self.tester, HOME, self.home.relievers[0], play.sequence, seeds=self.next_seed
        )
        log = gf.refresh(log)
        self.assertEqual(log.state[HOME]["pitcher_slot"], str(self.home.relievers[0].id))
        cleared = self.odds(log)
        self.assert_rate(cleared, "Single", 20.0)
        self.assertNotIn(WARNING, self.page())

        log = self.spend(log, HOME)
        relief = self.odds(log)
        self.assertEqual(relief, first, "a reliever past his own line starts the same ramp")
        self.assertIn(escape(WARNING), self.page())
        self.assertEqual(log.state[HOME]["pitcher_slot"], str(self.home.relievers[0].id))
        self.assertFalse(
            models.PlayerStatSeason.objects.filter(player=self.home.relievers[0], is_injured=True).exists()
        )

    def test_the_other_manager_does_not_hear_the_warning(self):
        log = self.prepare(self.open(seats="home"), HOME)
        log = self.spend(log, HOME)
        html = self.page(self.manager)
        self.assertNotIn("Pitching coach", html)
        self.assertNotIn(escape(WARNING), html)

    def test_the_computer_pulls_at_the_fatigue_line_when_his_hook_leaves_him(self):
        self.home.file(
            half=1,
            starter_hooks={
                str(pitcher.id): {"within": 0, "runs": 9, "fatigue": 99} for pitcher in self.home.starters
            },
        )
        log = self.prepare(self.open(seats="away"), HOME)
        state = log.state
        state["score"]["home"] = 8
        log.state = state
        log.save(update_fields=["state"])
        log = self.spend(log, HOME)
        starter_id = log.state[HOME]["pitcher_slot"]
        log = self.step(log)
        self.assertNotEqual(log.state[HOME]["pitcher_slot"], starter_id)
        self.assertFalse(models.PlayerStatSeason.objects.filter(player_id=starter_id, is_injured=True).exists())

    def test_the_computer_still_pulls_and_a_pen_with_nobody_left_stays(self):
        log = self.prepare(self.open(seats="away"), HOME)
        log = self.spend(log, HOME)
        starter = self.home.starters[0]
        log = self.step(log)
        self.assertNotEqual(log.state[HOME]["pitcher_slot"], str(starter.id))
        self.assertFalse(models.PlayerStatSeason.objects.filter(player=starter, is_injured=True).exists())

    def test_a_computer_with_no_reliever_stays_and_takes_the_bump(self):
        for pitcher in self.home.relievers + self.home.starters[1:] + [self.home.swingman]:
            gf.spend_season(pitcher)
        log = self.prepare(self.open(seats="away"), HOME)
        log = self.spend(log, HOME)
        starter = self.home.starters[0]
        first = self.odds(log)
        log = self.step(log)
        self.assertEqual(log.state[HOME]["pitcher_slot"], str(starter.id))
        self.assertNotIn(str(starter.id), state_unavailable(log))
        self.assertFalse(models.PlayerStatSeason.objects.filter(player=starter, is_injured=True).exists())
        self.assertIsNone(self.play(log).need())
        self.assert_tired(first, self.odds(log))


def state_unavailable(log):
    return log.state[HOME]["unavailable"]
