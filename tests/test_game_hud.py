# ABOUTME: Tests the game HUD page against the real engine: the scoreboard, cards, field, calls, last play and substitution panel.
# ABOUTME: Each test opens a real game from the shared fixtures and reads the rendered page the way a manager would.

import json
import re

from django.contrib.auth.models import Group
from django.db import transaction
from django.test import TestCase

from tests import game_fixtures as gf
from ulmg import cards, dice_card, engine_client, game_field, game_hud, models, sim_game, utils

Event = models.GameEvent
AWAY, HOME = sim_game.AWAY, sim_game.HOME


def steal_line(who, chance, bases, outs, to):
    """The steal line the HUD prints: who and where, the chance, and the break-even from the engine's run expectancy."""
    stakes = cards.steal_stakes(bases, outs, to)
    words = {0: "nobody out", 1: "1 out"}.get(outs, f"{outs} outs")
    return (
        f"{who}: {game_hud.percent(chance)} success \u2022 "
        f"break even: {game_hud.percent(stakes.break_even)} with {words}."
    )
SINGLE = {"k": 0.0, "bb": 0.0, "hbp": 0.0, "single": 1.0, "double": 0.0, "triple": 0.0, "hr": 0.0, "bip_out": 0.0}


class GameHudTestCase(gf.EngineMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        gf.create_game_season(cls)

    def setUp(self):
        self.next_seed = gf.seeds()
        self.url = f"/games/{self.game.id}/"

    def post(self, action, user=None, **data):
        self.client.force_login(user or self.tester)
        return self.client.post(f"{self.url}{action}/", data, follow=True)

    def log(self):
        return models.GameLog.objects.get(game=self.game)

    def expected(self):
        return sim_game.Play(self.log()).sequence

    def page(self, user=None):
        self.client.force_login(user or self.tester)
        return self.client.get(self.url).content.decode()

    def section(self, html, start, end):
        return html.split(start, 1)[1].split(end, 1)[0]

    def group(self, html, name):
        # The class can carry an extra token, so the match stops before the closing quote.
        return self.section(html, f'class="hud-group hud-{name}', "</div>")

    def drawer(self, html, tab):
        return self.section(html, f'id="sub-{tab}"', "</aside>")

    def order(self, html, during=False):
        marker = 'id="hud-during-order"' if during else 'id="hud-order"'
        return self.section(html, marker, "</ol>")

    def order_row(self, hitter, position, number, mark, tone, wrc="100"):
        last = game_field.last_name(hitter)
        bats = hitter.bats if hitter.bats in ("L", "R", "S") else "—"
        title = f"{hitter.name}, {position}, bats {bats}, {wrc} wRC+"
        if mark:
            title += f", {mark}"
        attrs = f' class="{tone}"' if tone else ""
        if tone in ("now", "due"):
            attrs += ' aria-current="true"'
        hidden = f'<span class="visually-hidden">{mark}</span>' if mark else ""
        return (
            f"<li{attrs}><span class=\"slot\">{number}</span>"
            f'<a href="/players/{hitter.id}/" title="{title}">{last}</a>'
            f"{hidden}<span class=\"hand\">{bats}</span><span class=\"wrc\">{wrc}</span></li>"
        )

    def last_play(self, html):
        blob = self.section(html, 'id="hud-last-play"', "</script>").split(">", 1)[1]
        return json.loads(blob)


class ScoreboardTest(GameHudTestCase):
    def test_the_line_score_lights_the_inning_and_shows_runs_hits_errors_and_outs(self):
        self.post("open", seats="away,home")
        gf.set_rates([self.road.hitters[0]], gf.HOME_RUN_RATES)
        html = self.post("step", expected=self.expected()).content.decode()
        board = self.section(html, 'class="hud-board"', "</section>")
        self.assertIn('<th scope="col" class="now">1</th>', board)
        road = self.section(board, 'id="line-away"', "</tr>")
        self.assertIn(f'{self.road.team.abbreviation}</td>', road)
        self.assertIn(f'<td class="team"><img src="{self.road.team.logo_url}" alt="" class="hud-logo">', road)
        self.assertIn('<td class="now" data-inning="1">1</td>', road)
        self.assertIn('<td class="tot runs" data-total="r">1</td><td>1</td><td>0</td>', road)
        home = self.section(board, 'id="line-home"', "</tr>")
        self.assertIn('data-inning="1">·</td>', home)
        self.assertIn("▲ Top 1st", board)
        self.assertIn("0 outs", board)
        self.assertEqual(board.count('class="out-light"'), 3)
        during = self.section(html, 'id="hud-during-line"', "</table>")
        away_before = self.section(during, 'data-side="away"', "</tr>")
        self.assertIn('data-r="0"', away_before)
        self.assertIn('data-h="0"', away_before)
        self.assertRegex(away_before, r'data-inning="1"[^>]*>0<')
        held = self.section(html, 'id="hud-during"', 'classList.add("hud-held")')
        self.assertIn("hud-during-line", held)
        animate = self.section(html, "async function animate", "async function playOut")
        self.assertLess(animate.find("restore()"), animate.find("flashRuns(play)"))
        self.assertNotIn("flashRuns", self.section(html, "async function playOut", "async function rollDice"))
        button = self.section(html, 'id="hud-play"', "</button>")
        self.assertIn(f'class="play-during">{game_field.last_name(self.road.hitters[0])} swings away', button)
        self.assertIn(f'class="play-end">{game_field.last_name(self.road.hitters[1])} swings away', button)
        self.assertIn("html.hud-held .hud-btn.play small.play-end", html)
        self.assertLess(html.find('classList.add("hud-held")'), html.find('id="hud-play"'))
        self.assertLess(html.find('class="hud-board"'), html.find('id="hud-field"'))
        self.assertLess(html.find('id="hud-field"'), html.find('id="hud-play"'))
        self.assertLess(html.find('id="hud-play"'), html.find("Play-by-play"))


class CardTest(GameHudTestCase):
    def test_the_batter_card_shows_his_slot_platoon_lines_speed_steals_and_who_follows(self):
        leadoff = self.road.hitters[0]
        models.Card.objects.filter(player=leadoff).update(
            spd=6.1, steal_success=0.78, hitter_rates_vs_lhp=dict(gf.HITTER_RATES, single=0.24, bip_out=gf.HITTER_RATES["bip_out"] - 0.1)
        )
        self.post("open", seats="away,home")
        card = self.section(self.page(), 'class="hud-card hud-batter"', "</ul>")
        self.assertIn(f"At bat · {self.road.team.abbreviation} · 1st", card)
        self.assertIn(leadoff.name, card)
        self.assertIn("C · bats right · first time up today", card)
        self.assertIn('<tr class="hot"><td>vs RHP</td><td>.241</td><td>.309</td><td>.398</td><td>3.0</td></tr>', card)
        self.assertIn('<tr class=""><td>vs LHP</td><td>.351</td>', card, "the split he does not face today, not highlighted")
        self.assertIn("Speed <b>6.1</b> · steals <b>78%</b> · bunt <b>B</b> · hit-and-run <b>C</b> · PA left: unlimited", card)
        self.assertIn(f"On deck: <b>{self.road.hitters[1].name}</b>", card)
        self.assertIn(f"In the hole: <b>{self.road.hitters[2].name}</b>", card)

    def test_the_pitcher_card_shows_his_role_and_batters_faced(self):
        self.post("open", seats="away,home")
        self.post("step", expected=self.expected())
        card = self.section(self.page(), 'class="hud-card hud-pitcher"', 'class="hud-controls"')
        starter = self.home.starters[0]
        fatigue = self.log().state[HOME]["fatigue"][str(starter.id)]
        self.assertIn(starter.name, card)
        self.assertIn("Starter · throws right", card)
        self.assertEqual(fatigue["batters"], 1)
        self.assertLess(fatigue["ceiling"], 50, "the line is batters faced, not a pitch count")
        self.assertIn(f"<b>1</b> batters · tires near <b>{round(fatigue['ceiling'])}</b> batters", card)
        self.assertNotIn("pitches", card)
        self.assertNotIn("IP left this outing", card)
        self.assertNotIn("Gassed", card)

    def test_the_pitch_event_does_not_count_pitches(self):
        gf.set_rates([self.road.hitters[0]], SINGLE)
        self.post("open", seats="away,home")
        html = self.post("step", expected=self.expected()).content.decode()
        event = gf.events(self.log(), Event.PLATE_APPEARANCE)[-1]
        play = self.last_play(html)
        book = self.section(html, 'class="game-play-by-play', "</ol>")
        recent = self.section(html, 'class="hud-recent"', "</ol>")
        pitch_count = re.compile(r"\d+ pitches?")
        self.assertIsNone(pitch_count.search(event.text), event.text)
        self.assertIsNone(pitch_count.search(play["text"]), play["text"])
        self.assertIsNone(pitch_count.search(book), book)
        self.assertNotIn("pitches", recent)
        self.assertIn(f"{self.road.hitters[0].name} singled.", play["text"])

    def test_the_plate_appearance_odds_sit_with_the_batter_when_the_manager_is_hitting(self):
        self.post("open", seats="away,home")
        self.post("step", expected=self.expected())
        strikeout = f'<span class="pct">{dict(sim_game.matchup(sim_game.Play(self.log())))["Strikeout"]:.1f}%</span>'
        mine = self.page()
        batter = self.section(mine, 'class="hud-card hud-batter"', 'id="hud-field"')
        pitcher = self.section(mine, 'id="hud-pitcher"', 'class="hud-controls"')
        self.assertIn("This plate appearance", batter)
        self.assertIn(strikeout, batter)
        self.assertNotIn("This plate appearance", pitcher)
        watching = self.page(self.manager)
        self.assertIn(strikeout, self.section(watching, 'id="hud-pitcher"', 'class="hud-controls"'))
        self.assertNotIn("This plate appearance", self.section(watching, 'class="hud-card hud-batter"', 'id="hud-field"'))

    def test_the_plate_appearance_odds_stay_with_the_pitcher_on_defense(self):
        self.post("open", seats="home")
        self.post("step", expected=self.expected())
        strikeout = f'<span class="pct">{dict(sim_game.matchup(sim_game.Play(self.log())))["Strikeout"]:.1f}%</span>'
        html = self.page()
        self.assertIn(strikeout, self.section(html, 'id="hud-pitcher"', 'class="hud-controls"'))
        self.assertNotIn("This plate appearance", self.section(html, 'class="hud-card hud-batter"', 'id="hud-field"'))

    def test_the_cards_color_the_platoon_edge_of_this_matchup(self):
        leadoff = self.road.hitters[0]
        vs_rhp = dict(gf.HITTER_RATES, single=0.24, bip_out=gf.HITTER_RATES["bip_out"] - 0.1)
        models.Card.objects.filter(player=leadoff).update(hitter_rates_vs_rhp=vs_rhp)
        starter = self.home.starters[0]
        vs_rhh = {"k": 0.25, "bb": 0.05, "hbp": 0.01, "h": 0.12, "hr": 0.02}
        models.Card.objects.filter(player=starter).update(pitcher_rates_vs_rhh=vs_rhh)
        self.post("open", seats="away,home")
        html = self.page()
        from ulmg import game_hud

        hitter_card = models.Card.objects.get(player=leadoff)
        pitcher_card = models.Card.objects.get(player=starter)
        hitter = game_hud.hitter_edge(hitter_card, "R")
        pitcher = game_hud.pitcher_edge(pitcher_card, leadoff.bats)
        self.assertGreater(hitter, 0)
        self.assertLess(pitcher, 0)
        batter = self.section(html, 'class="hud-card hud-batter"', "</ul>")
        self.assertIn(f'class="matchup-edge edge-good">vs RHP {game_hud.edge_text(hitter)} OPS', batter)
        mound = self.section(html, 'class="hud-card hud-pitcher"', "</ul>")
        self.assertIn(f'class="matchup-edge edge-good">vs RHH {game_hud.edge_text(pitcher)} OBP', mound)


# Batting-order slots the fixture files: catcher, the seven fielders, then the DH.
ORDER_POSITIONS = ["C", "1B", "2B", "3B", "SS", "LF", "CF", "RF", "DH"]


class OpponentLineupTest(GameHudTestCase):
    def test_a_pitching_manager_sees_his_opponents_whole_lineup(self):
        self.post("open", seats="home")
        models.Card.objects.filter(player=self.road.hitters[0]).update(wrc_plus=156)
        models.Card.objects.filter(player=self.road.hitters[1]).update(wrc_plus=None)
        order = self.order(self.page())
        self.assertIn(f"Opponent · {self.road.team.abbreviation} · vs RHP", order)
        self.assertNotIn(self.home.hitters[0].name, order)
        self.assertNotIn('class="slash"', order)
        self.assertNotIn('class="pos"', order)
        self.assertNotIn(f"{self.road.hitters[0].name}</a>", order)
        for number, (hitter, position) in enumerate(zip(self.road.hitters, ORDER_POSITIONS), start=1):
            mark, tone = {1: ("Now", "now"), 2: ("On deck", "deck"), 3: ("In the hole", "hole")}.get(number, ("", ""))
            wrc = {1: "156", 2: "—"}.get(number, "100")
            self.assertIn(self.order_row(hitter, position, number, mark, tone, wrc), order)

    def test_a_batting_manager_sees_who_his_opponent_has_due_up(self):
        self.post("open", seats="away")
        order = self.order(self.page())
        self.assertIn(f"Opponent · {self.home.team.abbreviation} · vs RHP", order)
        self.assertNotIn(">Now</span>", order)
        for number, (hitter, position) in enumerate(zip(self.home.hitters, ORDER_POSITIONS), start=1):
            mark, tone = {1: ("Due up", "due"), 2: ("On deck", "deck"), 3: ("In the hole", "hole")}.get(number, ("", ""))
            self.assertIn(self.order_row(hitter, position, number, mark, tone), order)
        watching = self.order(self.page(self.other_manager))
        self.assertIn(f"Batting order · {self.road.team.abbreviation}", watching)
        self.assertIn(self.order_row(self.road.hitters[0], "C", 1, "Now", "now"), watching)

    def test_the_highlight_follows_the_order_and_the_play_keeps_the_man_who_just_hit(self):
        gf.set_rates([self.road.hitters[0]], gf.STRIKEOUT_RATES)
        self.post("open", seats="home")
        html = self.post("step", expected=self.expected()).content.decode()
        live = self.order(html)
        prior = self.order(html, during=True)
        self.assertIn(self.order_row(self.road.hitters[1], "1B", 2, "Now", "now"), live)
        self.assertIn(self.order_row(self.road.hitters[2], "2B", 3, "On deck", "deck"), live)
        self.assertIn(self.order_row(self.road.hitters[0], "C", 1, "Now", "now"), prior)
        self.assertIn(self.order_row(self.road.hitters[1], "1B", 2, "On deck", "deck"), prior)

    def test_the_narrow_order_stylesheet_fills_each_column_before_the_next(self):
        css = open("ulmg/templates/includes/game_style.html").read()
        rule = css.split("@media (max-width: 980px) {\n  .hud-board", 1)[1].split(".hud-order ol {", 1)[1].split("}", 1)[0]
        self.assertIn("grid-template-columns: repeat(3, minmax(0, 1fr))", rule)
        self.assertIn("grid-template-rows: repeat(3, auto)", rule)
        self.assertIn("grid-auto-flow: column", rule)

    def test_the_game_page_ships_column_flow_and_keeps_slots_one_through_nine(self):
        self.post("open", seats="home")
        html = self.page()
        self.assertIn("grid-template-rows: repeat(3, auto)", html)
        self.assertIn("grid-auto-flow: column", html)
        slots = re.findall(r'<span class="slot">(\d)</span>', self.order(html))
        self.assertEqual(slots, [str(n) for n in range(1, 10)])


class FieldTest(GameHudTestCase):
    def test_fielders_are_tagged_with_their_slotted_rating_in_runs(self):
        models.Card.objects.filter(player=self.home.fielders[3]).update(defense={"SS": -2.0})
        self.post("open", seats="away,home")
        field = self.section(self.page(), 'id="hud-fielders"', '<g id="hud-runners">')
        self.assertIn(">C +4.0<", field)
        self.assertIn(">1B +1.5<", field)
        self.assertIn('class="tag low"', field)
        self.assertIn(">SS −2.0<", field)
        self.assertIn(">P<", field)
        self.assertIn(">Catcher<", field, "the name sits beside the tag")

    def test_runners_are_drawn_on_their_base_with_their_speed(self):
        leadoff = self.road.hitters[0]
        models.Card.objects.filter(player=leadoff).update(spd=7.4)
        gf.set_rates([leadoff], SINGLE)
        self.post("open", seats="away,home")
        html = self.post("step", expected=self.expected()).content.decode()
        runners = self.section(html, 'id="hud-runners"', "</g>\n        </g>")
        self.assertIn('data-base="first"', runners)
        self.assertIn(">Speed 7.4<", runners)
        text = self.section(html, 'id="hud-field-text"', "</p>")
        self.assertIn(f"{leadoff.name} on first (speed 7.4)", text)
        self.assertIn(f"{self.home.team.abbreviation} in the field: P {self.home.starters[0].name}", text)
        self.assertIn("transform 700ms linear", html, "a runner still going past this base keeps his speed")
        self.assertIn(f"C {self.home.catcher.name} +4.0", text)

    def test_the_home_park_is_drawn_from_its_dimensions_with_its_scores(self):
        venue = models.Venue.objects.create(
            name="Fenway Park", mlb_team="Red Sox", mlb_venue_id="3", mlb_venue_url="u", pf_hr=97, pf_2b=122,
            rules={"distances_ft": {"lf_line": 310, "rf_line": 302}, "wall_ft": {"lf_line": 37, "left_center": 37}},
        )
        self.home.team.home_field = venue
        self.home.team.save()
        self.post("open", seats="away,home")
        field = self.section(self.page(), 'id="hud-field"', "</svg>")
        self.assertIn("<span>Fenway Park</span><small>HR 97 · 2B 122 · grass</small>", field)
        self.assertIn(">310 · 37′ wall<", field)
        self.assertIn(">302<", field)
        self.assertIn('class="tall-wall"', field)
        self.assertGreaterEqual(field.count('class="outfield-section"'), 2, "Fenway seating comes from the dimension file when the venue row has none")
        self.assertNotIn('clip-path="url(#bleacher-clip)"', field)

    def test_the_outfield_is_striped_the_infield_crosshatched_the_foul_ground_mottled_and_the_mound_drawn(self):
        self.post("open", seats="away,home")
        field = self.section(self.page(), 'id="hud-field"', "</svg>")
        self.assertIn('id="grass-mow"', field)
        self.assertIn('id="foul-mottle"', field)
        self.assertIn('id="infield-cross"', field)
        self.assertIn('class="stands"', field)
        self.assertIn('class="wall-shadow"', field)
        self.assertIn('class="mound"', field)
        self.assertIn('class="rubber"', field)
        self.assertIn(game_field.GRASS_COLORS["mow"], field)
        self.assertNotIn('r="11"', field)


class ControlsTest(GameHudTestCase):
    def test_a_side_the_computer_holds_is_labelled_and_its_buttons_are_off(self):
        self.post("open", user=self.manager, seats="away")
        html = self.page(self.manager)
        offense = self.group(html, "offense")
        defense = self.group(html, "defense")
        self.assertIn(f"<b>{self.road.team.abbreviation} (you)</b>", offense)
        self.assertIn(f"<b>{self.home.team.abbreviation} computer</b>", defense)
        self.assertIn('href="?confirm=bunt"', offense)
        self.assertNotIn('href="?confirm=intentional_walk"', defense)
        self.assertIn('class="hud-btn" disabled data-key="I">Intentional walk', defense)
        self.assertIn('class="hud-group hud-defense computer"', html)
        self.assertNotIn('class="hud-group hud-offense computer"', html)
        self.assertNotIn("makes these calls itself", html)
        self.assertIn("Play the next plate appearance", html)

    def test_pace_controls_are_buttons_and_the_play_button_can_show_it_is_working(self):
        self.post("open", seats="away,home")
        html = self.page()
        self.assertIn(
            '<button type="button" class="hud-btn small hud-pace" hidden id="hud-fast" aria-pressed="false" title="No animation">Fast</button>',
            html,
        )
        self.assertIn(
            '<button type="button" class="hud-btn small hud-pace" hidden id="hud-skip-dice" aria-pressed="false" title="Field only">Skip the dice</button>',
            html,
        )
        self.assertNotIn('<input type="checkbox" id="hud-fast"', html)
        self.assertNotIn('<input type="checkbox" id="hud-skip-dice"', html)
        self.assertNotIn('id="hud-dice"', html)
        self.assertIn(".hud-btn.play:hover:not(:disabled):not(.is-playing)", html)
        self.assertIn(".hud-btn.play.is-playing", html)
        self.assertIn("html.hud-holding .hud-btn.play", html)
        self.assertIn("html.hud-held .hud-btn.play", html)
        self.assertIn("playButton.disabled = true", html)
        self.assertIn("Playing\\u2026", html)
        self.assertIn("top: var(--header-offset, 0px)", html)
        self.assertIn('querySelector(".fixed-header")', html)
        self.assertLess(html.find('querySelector(".fixed-header")'), html.find('class="hud-controls"'))

    def test_the_field_shows_the_pitcher_stamina_and_the_phone_dock_holds_the_offense_calls(self):
        self.post("open", seats="away,home")
        html = self.page()
        field = self.section(html, 'id="hud-field"', 'id="hud-banner"')
        starter = self.home.starters[0]
        self.assertIn('id="hud-field-stamina"', field)
        self.assertIn(starter.name, field)
        self.assertIn('aria-label="Fatigue"', field)
        dock = self.section(html, 'class="hud-playdock"', 'class="hud-group hud-offense"')
        self.assertIn("hud-dock-calls", dock)
        self.assertIn("Bunt", dock)
        self.assertIn("Steal", dock)
        self.assertIn("Hit &amp; run", dock)
        self.assertIn(".hud-playdock .hud-dock-calls { display: none; }", html)
        self.assertIn(".hud-field-stamina { display: none; }", html)
        self.assertIn("@media (max-width: 620px)", html)

    def test_short_desktop_windows_put_the_calls_in_the_side_columns(self):
        self.post("open", seats="away,home")
        html = self.page()
        wide = self.section(html, "@media (min-width: 981px) and (max-width: 1099px) and (max-height: 815px),", "@media (max-width: 980px)")
        self.assertIn("(min-width: 1280px) and (max-height: 1020px) {", wide)
        self.assertIn(".hud-mid, .hud-controls { display: contents; }", wide)
        self.assertIn(".hud-controls .hud-offense { grid-column: 1;", wide)
        self.assertIn(".hud-controls .hud-defense { grid-column: 3;", wide)
        self.assertIn(".hud:has(.hud-pitcher .hud-odds) .hud-controls .hud-play { grid-column: 1;", wide)
        self.assertIn(".hud-controls .hud-play { grid-column: 3;", wide)
        self.assertIn(".hud-mid .hud-field, .hud-mid .hud-field.turf { background: var(--panel); }", wide)
        self.assertNotIn("@media (min-width: 981px) {", html)

    def test_steal_and_hit_and_run_stay_visible_disabled_with_the_reason(self):
        self.post("open", seats="away,home")
        offense = self.group(self.page(), "offense")
        self.assertIn('class="hud-btn" disabled data-key="S">Steal', offense)
        self.assertIn('class="hud-btn" disabled data-key="H">Hit &amp; run', offense)
        self.assertIn("Steal needs a runner on base.", offense)
        self.assertNotIn("next base open", offense)
        self.assertIn("Hit &amp; run needs a runner on first.", offense)

    def test_a_runner_on_first_lights_steal_and_the_call_still_posts(self):
        gf.set_rates([self.road.hitters[0]], SINGLE)
        self.post("open", seats="away,home")
        self.post("step", expected=self.expected())
        offense = self.group(self.page(), "offense")
        self.assertIn('href="?confirm=steal" class="hud-btn live"', offense)
        self.assertNotIn("Steal needs a runner", offense)
        self.assertIn('<a class="hud-btn" href="#sub-pr" data-open="pr">Pinch run</a>', offense)
        response = self.post("step", expected=self.expected(), call="steal")
        self.assertEqual(gf.events(self.log(), Event.CALL)[-1].payload["call"], "steal")
        self.assertContains(response, "calls steal")

    def test_batting_calls_wait_for_the_manager_who_is_batting(self):
        self.post("open", seats="home")
        html = self.page()
        self.assertIn("Play the next plate appearance", html)
        self.assertNotIn('confirm=bunt', html)
        self.assertNotIn('confirm=steal', html)
        self.assertIn('href="?confirm=intentional_walk"', html)

    def test_a_call_asks_before_it_is_sent_and_a_steal_names_the_runner(self):
        leadoff = self.road.hitters[0]
        models.Card.objects.filter(player=leadoff).update(steal_success=0.62)
        gf.set_rates([leadoff], SINGLE)
        self.post("open", seats="away,home")
        quiet = self.page()
        self.assertNotIn('href="?confirm=steal"', quiet)
        asked = self.client.get(self.url + "?confirm=bunt").content.decode()
        dialog = self.section(asked, 'class="hud-confirm"', "</form>")
        self.assertIn(leadoff.name, dialog)
        self.assertIn('name="call" value="bunt"', dialog)
        self.assertNotIn('class="hud-confirm"', self.client.get(self.url + "?confirm=steal").content.decode())
        self.post("step", expected=self.expected())
        html = self.client.get(self.url + "?confirm=steal").content.decode()
        dialog = self.section(html, 'class="hud-confirm"', "</div>")
        # No club games yet: the MLB line, so the card rate, then the pickoff.
        self.assertIn(
            steal_line(f"{leadoff.name} (1B)", 0.96 * 0.62, {"first": 1}, 0, cards.SECOND),
            dialog,
        )
        self.assertIn(f"{leadoff.name} (1B): 60% success \u2022 break even: 73% with nobody out.", dialog)
        self.assertIn('title="Card 62% · picked off 4%"', dialog)
        self.assertNotIn("Send him?", dialog)
        self.assertIn('name="steal_targets" value="second"', dialog)
        self.assertIn('name="call" value="steal"', dialog)
        self.assertIn('name="steal_set"', dialog)
        # One runner: no per-runner button, the dialog's own button sends him.
        self.assertNotIn(">Send<", dialog)
        self.assertIn(">Send him<", dialog)
        self.assertIn(">Never mind<", dialog)
        self.assertNotIn("checkbox", dialog)
        self.assertNotIn('id="hud-play" disabled', html)

    def test_a_steal_with_no_success_rate_shows_the_engine_default(self):
        leadoff = self.road.hitters[0]
        self.assertIsNone(models.Card.objects.get(player=leadoff).steal_success)
        gf.set_rates([leadoff], SINGLE)
        self.post("open", seats="away,home")
        self.post("step", expected=self.expected())
        html = self.client.get(self.url + "?confirm=steal").content.decode()
        dialog = self.section(html, 'class="hud-confirm"', "</form>")
        self.assertIn(f"{leadoff.name} (1B): 72% success", dialog)
        self.assertIn('title="Card 75% · picked off 4%"', dialog)
        self.assertNotIn("Send him?", dialog)

    def test_bunt_and_hit_and_run_confirms_name_the_grade(self):
        leadoff = self.road.hitters[0]
        on_deck = self.road.hitters[1]
        contact = dict(gf.HITTER_RATES)
        contact["bip_out"] = contact["bip_out"] + contact["k"] - 0.126
        contact["k"] = 0.126
        models.Card.objects.filter(player__in=[leadoff, on_deck]).update(spd=8.0, hitter_rates=contact)
        self.post("open", seats="away,home")
        bunt = self.section(self.client.get(self.url + "?confirm=bunt").content.decode(), 'class="hud-confirm"', "</form>")
        self.assertIn(f"{leadoff.name} is an A bunter. Send it in?", bunt)
        card = self.section(self.page(), 'class="hud-card hud-batter"', "</ul>")
        self.assertIn("bunt <b>A</b> · hit-and-run <b>A</b>", card)
        gf.set_rates([leadoff], SINGLE)
        self.post("step", expected=self.expected())
        hit_and_run = self.section(self.client.get(self.url + "?confirm=hit_and_run").content.decode(), 'class="hud-confirm"', "</form>")
        self.assertIn(f"{on_deck.name} is an A hit-and-run man, and {leadoff.name} goes. Send it in?", hit_and_run)

    def test_a_bunt_with_no_grade_says_so(self):
        leadoff = self.road.hitters[0]
        self.assertIsNone(models.Card.objects.get(player=leadoff).spd)
        self.post("open", seats="away,home")
        dialog = self.section(self.client.get(self.url + "?confirm=bunt").content.decode(), 'class="hud-confirm"', "</form>")
        self.assertIn(f"{leadoff.name} bunts. No bunt grade on the card. Send it in?", dialog)
        card = self.section(self.page(), 'class="hud-card hud-batter"', "</ul>")
        self.assertIn("bunt <b>—</b> · hit-and-run <b>—</b>", card)


class GamePageChromeTest(GameHudTestCase):
    def test_an_unopened_game_still_names_the_day(self):
        html = self.page()
        self.assertIn(f'<h1 class="text-lg font-bold mb-1">Day {self.game.day}:', html)
        self.assertIn(f"/teams/{self.road.team.abbreviation.lower()}/schedule/", html)

    def test_a_started_game_drops_the_day_line_the_seats_and_the_roster_move(self):
        self.post("open", seats="away,home")
        html = self.page()
        self.assertNotIn('<h1 class="text-lg font-bold mb-1">Day', html)
        self.assertNotIn(" schedule</a>", html)
        self.assertNotIn("Leave seat", html)
        self.assertNotIn("Take seat", html)
        self.assertNotIn("Make roster move", html)
        self.assertNotIn('name="player_up"', html)
        self.assertNotIn('class="game-seats', html)
        self.assertIn("Play-by-play", html)
        self.assertIn('id="hud"', html)


class PitchingCoachHudTest(GameHudTestCase):
    def test_a_forced_pitching_change_has_the_coach_say_why(self):
        from django.utils.html import escape

        from ulmg import pitching_coach

        self.post("open", seats="away,home")
        self.assertNotIn("Pitching coach", self.page())
        starter = self.home.starters[0]
        gf.counter(starter, innings_cap_outs=0, outs=0)
        html = self.page()
        need = sim_game.Play(self.log()).need()
        self.assertEqual(need.kind, sim_game.PITCHER_NEED)
        self.assertEqual(need.player, starter)
        said = escape(pitching_coach.saying(self.game.id, starter.id, need.reason))
        alert = self.section(html, 'class="hud-alert game-need"', "</div>")
        self.assertIn("Pitching coach", alert)
        self.assertIn(said, alert)
        self.assertIn(escape(need.reason), alert)
        self.assertIn(said, self.drawer(html, "pit"))
        self.assertIn('<aside id="sub-pit" class="hud-drawer open"', html)

    def test_the_other_manager_hears_the_reason_and_not_the_speech(self):
        self.post("open", user=self.manager, seats="away")
        gf.counter(self.home.starters[0], innings_cap_outs=0, outs=0)
        html = self.page(self.manager)
        self.assertIn("must come out", html)
        self.assertNotIn("Pitching coach", html)


class LastPlayTest(GameHudTestCase):
    def test_a_step_leaves_the_play_to_animate_from_its_before_state(self):
        gf.set_rates([self.road.hitters[0]], SINGLE)
        self.post("open", seats="away,home")
        html = self.page()
        self.assertNotIn('id="hud-last-play"', html, "nothing to animate before the first pitch")
        html = self.post("step", expected=self.expected()).content.decode()
        play = self.last_play(html)
        event = gf.events(self.log(), Event.PLATE_APPEARANCE)[-1]
        self.assertEqual(play["sequence"], event.sequence)
        self.assertEqual(play["banner"], "SINGLE")
        self.assertTrue(event.text.endswith(play["text"]))
        self.assertNotIn("Top 1,", play["text"], "the half inning and count are on the scoreboard, not the banner")
        self.assertEqual(len(play["ball"]), 3, "mound, plate and where it was hit")
        self.assertEqual(play["ball"][1], list(game_field.HOME), "the hit leaves home plate")
        self.assertEqual([(r["name"], r["end"]) for r in play["runners"]], [("Catcher", "first")])
        self.assertEqual(play["runners"][0]["from"], [300.0, 492.0])
        self.assertEqual(play["runners"][0]["path"][0], play["runners"][0]["from"])
        self.assertEqual(play["runners"][0]["path"][-1], play["runners"][0]["to"])
        self.assertEqual(len(play["runners"][0]["path"]), 2, "first base is one base away")

    def test_the_field_keeps_the_defense_until_the_play_has_been_shown(self):
        gf.set_rates(self.road.hitters[:3], gf.STRIKEOUT_RATES)
        self.post("open", seats="away,home")
        for _ in range(2):
            self.post("step", expected=self.expected())
        html = self.post("step", expected=self.expected()).content.decode()
        live = self.section(html, 'id="hud-fielders"', '<g id="hud-runners">')
        during = self.section(html, 'id="hud-during-fielders"', 'id="hud-during-batter"')
        self.assertIn(f'data-player="{self.road.catcher.id}"', live, "the end state is the new half's defense")
        self.assertIn(f'data-player="{self.road.starters[0].id}"', live)
        self.assertIn(f'data-player="{self.home.catcher.id}"', during, "the play is shown with the defense that was on the field")
        self.assertIn(f'data-player="{self.home.starters[0].id}"', during)
        self.assertNotIn(f'data-player="{self.home.catcher.id}"', live)
        batter = self.section(html, 'id="hud-during-batter"', 'id="hud-during-pitcher"')
        self.assertIn(self.road.hitters[2].name, batter)
        live_batter = self.section(html, 'id="hud-batter"', 'id="hud-field"')
        self.assertIn(self.home.hitters[0].name, live_batter, "the end state has the next half's batter")
        self.assertNotIn(self.road.hitters[2].name, live_batter)
        self.assertIn(self.home.starters[0].name, self.section(html, 'id="hud-during-pitcher"', "</div>"))
        self.assertIn(self.road.starters[0].name, self.section(html, 'id="hud-pitcher"', 'id="hud-during'))
        play = self.last_play(html)
        self.assertEqual(play["situation"]["outs"], 2)
        self.assertIn("Top", play["situation"]["inning"])
        self.assertIn("Bottom", self.section(html, 'id="hud-inning"', "</p>"))
        during_line = self.section(html, 'id="hud-during-line"', "</table>")
        home_before = self.section(during_line, 'data-side="home"', "</tr>")
        self.assertRegex(home_before, r'data-inning="1"[^>]*>·<', "the next half's zero waits until the out has been shown")
        self.assertRegex(self.section(html, 'id="line-home"', "</tr>"), r'data-inning="1"[^>]*>0<')
        self.assertIn(f'data-last-play="{play["sequence"]}"', html)
        during = self.section(html, 'id="hud-during"', ">")
        self.assertIn("data-inning=", during)
        self.assertIn('data-outs="2"', during)
        self.assertIn("data-outs-text=", during)
        self.assertLess(html.find('id="hud-during"'), html.find('classList.add("hud-held")'))
        self.assertLess(html.find('classList.add("hud-held")'), html.find('class="hud-controls"'))
        self.assertIn("classList.contains('hud-held')", html)
        self.assertIn("html.hud-held .hud-drawer.open", html)
        self.assertIn("html.hud-held .game-need", html)

    def test_a_home_run_scores_the_batter_and_flashes_the_run(self):
        gf.set_rates([self.road.hitters[0]], gf.HOME_RUN_RATES)
        self.post("open", seats="away,home")
        play = self.last_play(self.post("step", expected=self.expected()).content.decode())
        self.assertEqual(play["runs"], 1)
        self.assertEqual(play["side"], AWAY)
        self.assertEqual(play["inning"], 1)
        self.assertEqual(play["runners"][0]["end"], "home")
        self.assertEqual(len(play["runners"][0]["path"]), 5, "a home run touches every base")
        self.assertEqual(play["runners"][0]["path"][0], play["runners"][0]["path"][-1])

    def test_a_change_made_after_the_play_leaves_nothing_to_animate(self):
        self.post("open", seats="away,home")
        self.post("step", expected=self.expected())
        self.post("pitcher", expected=self.expected(), side=HOME, player=self.home.relievers[0].id)
        self.assertNotIn('id="hud-last-play"', self.page())

    def test_the_last_plays_list_holds_four_newest_first(self):
        self.post("open", seats="away,home")
        for _ in range(5):
            self.post("step", expected=self.expected())
        recent = self.section(self.page(), 'class="hud-recent"', "</section>")
        texts = [e.text.split(": ", 1)[1] for e in reversed(gf.events(self.log(), Event.PLATE_APPEARANCE))][:4]
        self.assertEqual(recent.count('<span class="when">'), 4)
        self.assertRegex(recent, r'<span class="when">(Top|Bot) \d · \d-\d</span>')
        self.assertLess(recent.find(texts[0]), recent.find(texts[1]))


class DiceCardTest(GameHudTestCase):
    def dice(self, html):
        return self.section(html, 'id="hud-dice"', "</section>")

    def test_a_swing_shows_the_engines_roll_and_lights_the_card_cell_it_reads(self):
        gf.set_rates([self.road.hitters[0]], SINGLE)
        self.post("open", seats="away,home")
        self.assertNotIn('id="hud-dice"', self.page(), "no dice before the first pitch")
        html = self.post("step", expected=self.expected()).content.decode()
        event = gf.events(self.log(), Event.PLATE_APPEARANCE)[-1]
        rolled = event.payload["result"]["dice"]
        self.assertEqual(set(rolled["probabilities"]), {key for key, _ in sim_game.MATCHUP_LABELS})
        self.assertEqual(dice_card.read(rolled["probabilities"], rolled["roll"]), "single")
        faces = dice_card.dice_for(dice_card.slot_of(rolled["roll"]))
        dice = self.dice(html)
        self.assertIn(f'data-sequence="{event.sequence}"', html)
        self.assertIn("<b>SINGLE", dice)
        self.assertIn(f"{self.road.hitters[0].name}</span> <i>vs</i> <span>{self.home.starters[0].name}", dice)
        self.assertEqual(dice.count('<td class="'), 100)
        lit = re.findall(r'<span class="part[^"]* hit[^"]*"[^>]*>(?:<i class="park-mark">◆</i>)?<span class="long">([^<]+)</span>', dice)
        self.assertEqual(lit, ["SINGLE"])
        self.assertIn(f'data-face="{faces["column"]}" data-sides="10"><span class="face">{faces["column"]}<', dice)
        self.assertIn(f'data-face="{faces["row"]}" data-sides="10"><span class="face">{faces["row"]}<', dice)
        self.assertIn(f'data-face="{faces["d20"]}" data-sides="20"', dice)

    def test_the_card_is_the_engines_matchup_for_the_plate_appearance(self):
        self.post("open", seats="away,home")
        play = sim_game.Play(self.log())
        _, _, inputs = sim_game.plate_appearance_inputs(play, None)
        before = engine_client.matchup(sim_game.with_rates(play.state, inputs["hitter_rates"], inputs["pitcher_rates"]))
        self.post("step", expected=self.expected(), call="")
        event = gf.events(self.log(), Event.PLATE_APPEARANCE)[-1]
        for key, _ in sim_game.MATCHUP_LABELS:
            self.assertEqual(event.payload["result"]["dice"]["probabilities"][key], before["probabilities"][key], key)

    def test_the_card_names_the_ballpark_and_its_factors(self):
        self.post("open", seats="away,home")
        dice = self.dice(self.post("step", expected=self.expected()).content.decode())
        corner = game_hud.park_corner(self.game.series.home_team)
        self.assertIn(f'<span class="park-name">{corner["name"]}</span>', dice)
        self.assertEqual(len(re.findall(r'<span class="factor[^"]*">(1B|2B|3B|HR) ×\d\.\d\d</span>', dice)), 4)

    def test_a_reload_shows_the_same_roll(self):
        self.post("open", seats="away,home")
        first = self.dice(self.post("step", expected=self.expected()).content.decode())
        self.assertEqual(self.dice(self.page()), first)

    def test_a_bunt_reads_no_card(self):
        gf.set_rates([self.road.hitters[0]], SINGLE)
        self.post("open", seats="away,home")
        html = self.post("step", expected=self.expected(), call="bunt").content.decode()
        event = gf.events(self.log(), Event.PLATE_APPEARANCE)[-1]
        self.assertTrue(event.payload["result"]["outcome"].startswith("bunt"))
        self.assertNotIn('id="hud-dice"', html)


class PanelTest(GameHudTestCase):
    def test_the_pinch_hit_table_has_legal_rows_with_reach_odds_and_greyed_illegal_rows(self):
        capped = self.road.bench[0]
        gf.counter(capped, plate_appearances_cap=3, plate_appearances=3)
        self.post("open", seats="away,home")
        self.post("step", expected=self.expected())
        html = self.page()
        drawer = self.drawer(html, "ph")
        self.assertIn(f'action="/games/{self.game.id}/pinch_hit/"', drawer)
        self.assertIn(f'<input type="radio" name="player" value="{capped.id}" id="ph-{capped.id}" disabled>', drawer)
        self.assertIn(f"has used all 3 of his plate appearances", drawer)
        legal = self.road.bench[1]
        self.assertIn(f'<input type="radio" name="player" value="{legal.id}" id="ph-{legal.id}">', drawer)
        row = self.section(drawer, f'value="{legal.id}"', "</tr>")
        self.assertRegex(row, r'class="reach[^"]*">\d+% \([+−±]\d+\)<')
        self.assertIn("Send him up", drawer)

    def test_the_chance_to_reach_base_is_the_engine_matchup_with_his_platoon_rates(self):
        bench = self.road.bench[1]
        models.Card.objects.filter(player=bench).update(
            hitter_rates_vs_rhp={"k": 0.1, "bb": 0.15, "hbp": 0.01, "single": 0.2, "double": 0.06, "triple": 0.01, "hr": 0.05, "bip_out": 0.42}
        )
        self.post("open", seats="away,home")
        self.post("step", expected=self.expected())
        drawer = self.drawer(self.page(), "ph")
        shown = float(re.search(rf'data-compare="[^"]*" data-reach="([0-9.]+)">\s*<td class="pickcell"><input type="radio" name="player" value="{bench.id}"', drawer).group(1))

        play = sim_game.Play(self.log())
        state = play.state
        club = state[AWAY]
        index = club["batter_index"]
        card = play.card(bench)
        club["lineup"][index] = sim_game.batter_card(bench, card, club["lineup"][index]["position"])
        pitcher = play.player(sim_game.current_pitcher_id(state))
        rates = cards.plate_appearance_rates(card, play.card(pitcher), bench.bats, pitcher.throws)
        odds = engine_client.matchup(sim_game.with_rates(state, rates["hitter_rates"], rates["pitcher_rates"]))["probabilities"]
        expected = sum(odds[key] for key in ("bb", "hbp", "single", "double", "triple", "hr"))
        self.assertAlmostEqual(shown, expected, places=6)
        self.assertIn(f"chance to reach base", drawer)

    def test_the_pinch_run_table_is_sorted_by_speed_with_steal_success(self):
        models.Card.objects.filter(player=self.road.bench[0]).update(spd=3.0, steal_success=0.5)
        models.Card.objects.filter(player=self.road.bench[1]).update(spd=8.0, steal_success=0.9)
        gf.set_rates([self.road.hitters[0]], SINGLE)
        self.post("open", seats="away,home")
        self.post("step", expected=self.expected())
        drawer = self.drawer(self.page(), "pr")
        self.assertIn(f'action="/games/{self.game.id}/pinch_run/"', drawer)
        self.assertIn('name="base" value="first" checked', drawer)
        self.assertLess(drawer.find(self.road.bench[1].name), drawer.find(self.road.bench[0].name))
        self.assertIn("<td>8.0</td><td>90%</td>", drawer)

    def test_the_pitcher_table_shows_role_rates_rest_and_innings_he_can_go(self):
        tired = self.home.relievers[1]
        gf.counter(tired, innings_cap_outs=3, outs=3)
        self.post("open", seats="away,home")
        self.post("step", expected=self.expected())
        drawer = self.drawer(self.page(), "pit")
        self.assertIn(f'action="/games/{self.game.id}/pitcher/"', drawer)
        closer = self.section(drawer, f'value="{self.home.relievers[0].id}"', "</tr>")
        self.assertIn('<td class="wide">Closer</td>', closer)
        self.assertIn("<td>25%</td><td>7%</td>", closer)
        self.assertIn('<td class="wide">rested</td>', closer)
        self.assertRegex(closer, r"<td class=\"wide\">rested</td><td>\d+\.\d</td>\s*$")
        self.assertIn(f'value="{tired.id}" id="pit-{tired.id}" disabled', drawer)
        self.assertIn("no innings left this season", drawer)
        for starter in self.home.starters:
            self.assertNotIn(f'value="{starter.id}"', drawer)
        self.assertIn(f'value="{self.home.swingman.id}"', drawer)

    def test_the_defense_tab_lists_slots_with_ratings_and_the_bench(self):
        self.post("open", seats="away,home")
        self.post("step", expected=self.expected())
        drawer = self.drawer(self.page(), "def")
        self.assertIn(f'action="/games/{self.game.id}/defense/"', drawer)
        self.assertIn(f'action="/games/{self.game.id}/positions/"', drawer)
        self.assertIn(f"1. {self.home.catcher.name} C +4.0", drawer)
        self.assertIn(f'value="{self.home.bench[0].id}"', drawer)

    def test_a_computer_side_tab_says_so_instead_of_a_table(self):
        self.post("open", user=self.manager, seats="away")
        self.post("step", user=self.manager, expected=self.expected())
        drawer = self.drawer(self.page(self.manager), "pit")
        self.assertIn(f"{self.home.team.abbreviation} is the computer&#x27;s side.", drawer)
        self.assertNotIn("<table", drawer)

    def test_a_forced_replacement_opens_its_tab_by_itself(self):
        second = self.road.hitters[1]
        gf.counter(second, plate_appearances_cap=1)
        gf.set_rates(self.road.hitters + self.home.hitters, gf.STRIKEOUT_RATES)
        self.post("open", seats="away,home")
        for _ in range(40):
            if sim_game.Play(self.log()).need() is not None:
                break
            self.post("step", expected=self.expected())
        html = self.page()
        self.assertIn('<aside id="sub-ph" class="hud-drawer open"', html)
        drawer = self.drawer(html, "ph")
        self.assertIn(f'action="/games/{self.game.id}/replace/"', drawer)
        self.assertIn(f"Replace {second.name}", drawer)
        self.assertIn('id="hud-play" disabled', html)
        self.assertNotIn("Play the next plate appearance", html)
        self.assertNotIn("Pitching coach", html)


OUT = {"k": 0.0, "bb": 0.0, "hbp": 0.0, "single": 0.0, "double": 0.0, "triple": 0.0, "hr": 0.0, "bip_out": 1.0}
WALK = {"k": 0.0, "bb": 1.0, "hbp": 0.0, "single": 0.0, "double": 0.0, "triple": 0.0, "hr": 0.0, "bip_out": 0.0}


class CallTextTest(GameHudTestCase):
    """A steal or a hit-and-run has to say so in the play the owner reads."""

    def _open_and_single(self):
        self.post("open", seats="away,home")
        gf.set_rates([self.road.hitters[0]], SINGLE)
        self.post("step", expected=self.expected())

    def _play(self, html):
        return self.last_play(html)["text"]

    def _book(self, html):
        return self.section(html, 'class="game-play-by-play', "</ol>")

    def _club_tries(self, team, times_on_first, second, third):
        models.TeamSeasonRecord.objects.update_or_create(
            team=team,
            season=gf.SEASON,
            defaults={"times_on_first": times_on_first, "second_steal_tries": second, "third_steal_tries": third},
        )

    def _until(self, call, predicate):
        """Replay one plate appearance across seeds until predicate(event) holds. A pickoff is skipped."""
        log = self.log()
        for seed in range(80):
            mark = transaction.savepoint()
            sim_game.step(
                gf.refresh(log),
                self.tester,
                sim_game.Play(gf.refresh(log)).sequence,
                call=call,
                seeds=lambda s=seed: s,
            )
            event = gf.events(gf.refresh(log), Event.PLATE_APPEARANCE)[-1]
            if predicate(event):
                return event
            transaction.savepoint_rollback(mark)
        self.fail(f"{call} never produced the plate appearance this test needs")

    def _stole_third(self, event):
        for running in event.payload["result"].get("baserunning") or []:
            body = running.get("StolenBase") or {}
            if body.get("to") == "Third":
                return True
        return False

    def _until_sent(self):
        """Send him until the try for third is a stolen base, not a pickoff."""
        log = self.log()
        for seed in range(80):
            mark = transaction.savepoint()
            sim_game.step(
                gf.refresh(log),
                self.tester,
                sim_game.Play(gf.refresh(log)).sequence,
                call="steal_third",
                seeds=lambda s=seed: s,
            )
            event = gf.events(gf.refresh(log), Event.PLATE_APPEARANCE)[-1]
            if self._stole_third(event):
                return event
            transaction.savepoint_rollback(mark)
        self.fail("sending him never stole third")

    def _plate_appearances(self, player):
        row = models.UsageAppearance.objects.filter(game=self.game, player=player).first()
        return 0 if row is None else row.plate_appearances

    def test_a_successful_steal_of_second_waits_and_the_card_rate_is_unchanged(self):
        runner = self.road.hitters[0]
        batter = self.road.hitters[1]
        models.Card.objects.filter(player=runner).update(steal_success=1.0)
        # Well above the MLB line at third. The draw is haircut; the printed card is unchanged.
        self._club_tries(self.road.team, 100, 40, 40)
        self._open_and_single()
        gf.set_rates([batter], gf.STRIKEOUT_RATES)
        self._until("steal", lambda event: event.payload["result"].get("held_for_second_steal"))
        html = self.page()
        dialog = self.section(html, 'class="hud-confirm"', "</form>")
        # 40 tries at third in 100 times on first: far over MLB's line, so the draw is cut.
        drawn = cards.base_steal_success(1.0, None, cards.THIRD, cards.club_steal_rate(40, 100, cards.THIRD))
        line = steal_line(f"{runner.name} (2B)", 0.96 * drawn, {"second": 1}, 0, cards.THIRD)
        self.assertIn(f"{runner.name} stole second. {line} Send him?", dialog)
        self.assertIn(f"running too often \u2212{round((1.0 - drawn) * 100)}", dialog)
        self.assertEqual(models.Card.objects.get(player=runner).steal_success, 1.0)
        self.assertIn('name="call" value="steal_third"', dialog)
        self.assertIn('name="call" value="hold"', dialog)
        self.assertIn(">Send him<", dialog)
        self.assertIn(">Hold him<", dialog)
        self.assertNotIn("Never mind", dialog)
        self.assertIn('id="hud-play"', html)
        self.assertNotIn('id="hud-play" disabled', html)
        self.assertIn(f"{game_field.last_name(batter)} swings away", html)
        self.assertNotIn(sim_game.SECOND_STEAL_WHY, html)
        self.assertEqual(self.last_play(html)["banner"], "STOLEN BASE")
        self.assertIn(f"{runner.name} stole second.", self._play(html))
        self.assertNotIn("struck out", self._play(html))
        self.assertIn('data-base="second"', html)
        self.assertNotIn('data-base="first"', html)
        self.assertNotIn('data-base="third"', html)
        play = sim_game.Play(self.log())
        self.assertEqual(play.state["bases"]["second"], str(runner.id))
        self.assertEqual(play.state[AWAY]["batter_index"], 1)
        held = gf.events(self.log(), Event.PLATE_APPEARANCE)[-1]
        self.assertAlmostEqual(
            held.payload["inputs"]["third_steal_attempt_rate"], cards.club_steal_rate(40, 100, cards.THIRD)
        )
        self.assertTrue(held.payload["inputs"]["hold_second_steal"])

    def test_holding_him_waits_and_play_then_bats(self):
        runner = self.road.hitters[0]
        batter = self.road.hitters[1]
        models.Card.objects.filter(player=runner).update(steal_success=1.0)
        self._open_and_single()
        gf.set_rates([batter], gf.STRIKEOUT_RATES)
        self._until("steal", lambda event: event.payload["result"].get("held_for_second_steal"))
        html = self.post("step", expected=self.expected(), call="hold").content.decode()
        self.assertIn(f"{self.road.team.abbreviation} holds him at second.", self._book(html))
        self.assertNotIn(f"{batter.name} struck out.", self._book(html))
        self.assertNotIn("Send him?", html)
        self.assertNotIn("stole third", self._book(html))
        state = sim_game.Play(self.log()).state
        self.assertEqual(state["bases"]["second"], str(runner.id))
        self.assertIsNone(state["bases"].get("third"))
        self.assertEqual(state["outs"], 0)
        html = self.post("step", expected=self.expected()).content.decode()
        self.assertIn(f"{batter.name} struck out.", self._play(html))
        self.assertEqual(sim_game.Play(self.log()).state["outs"], 1)

    def test_sending_him_resolves_third_and_the_batter_comes_later(self):
        runner = self.road.hitters[0]
        batter = self.road.hitters[1]
        models.Card.objects.filter(player=runner).update(steal_success=1.0)
        self._open_and_single()
        gf.set_rates([batter], SINGLE)
        self._until("steal", lambda event: event.payload["result"].get("held_for_second_steal"))
        self._until_sent()
        html = self.page()
        book = self._book(html)
        stole = f"{runner.name} stole second."
        third = f"{runner.name} stole third."
        singled = f"{batter.name} singled."
        self.assertIn(stole, book)
        self.assertIn(third, book)
        self.assertNotIn(singled, book)
        self.assertIn(f"{self.road.team.abbreviation} sends him to third.", book)
        self.assertNotIn("Send him?", html)
        sent = gf.events(self.log(), Event.PLATE_APPEARANCE)[-1]
        self.assertTrue(sent.payload["result"].get("baserunning_only"))
        self.assertFalse(sent.payload["result"]["batter_completed"])
        html = self.post("step", expected=self.expected()).content.decode()
        book = self._book(html)
        texts = [event.text for event in gf.events(self.log(), Event.PLATE_APPEARANCE)]
        self.assertLess(
            next(i for i, text in enumerate(texts) if third in text),
            next(i for i, text in enumerate(texts) if singled in text),
        )
        self.assertIn(singled, book)

    def test_a_caught_stealing_does_not_offer_third(self):
        runner = self.road.hitters[0]
        batter = self.road.hitters[1]
        models.Card.objects.filter(player=runner).update(steal_success=0.0)
        self._open_and_single()
        gf.set_rates([batter], gf.STRIKEOUT_RATES)
        self._until("steal", lambda event: "was caught stealing" in event.text)
        html = self.page()
        text = self._play(html)
        self.assertIn(f"{runner.name} was caught stealing.", text)
        self.assertNotIn(f"{batter.name} struck out.", text)
        self.assertNotIn(f"{batter.name} was caught stealing", text)
        self.assertIn(f"{runner.name} was caught stealing.", self._book(html))
        self.assertNotIn("Send him?", html)
        self.assertNotIn('class="hud-confirm"', html)
        self.assertNotIn('id="hud-play" disabled', html)
        html = self.post("step", expected=self.expected()).content.decode()
        self.assertIn(f"{batter.name} struck out.", self._play(html))

    def test_play_holds_him_and_then_bats(self):
        runner = self.road.hitters[0]
        batter = self.road.hitters[1]
        models.Card.objects.filter(player=runner).update(steal_success=1.0)
        self._open_and_single()
        gf.set_rates([batter], gf.STRIKEOUT_RATES)
        self._until("steal", lambda event: event.payload["result"].get("held_for_second_steal"))
        html = self.post("step", expected=self.expected()).content.decode()
        self.assertIn(f"{self.road.team.abbreviation} holds him at second.", self._book(html))
        self.assertIn(f"{batter.name} struck out.", self._play(html))
        self.assertNotIn("Send him?", html)
        self.assertEqual(sim_game.Play(self.log()).state["bases"]["second"], str(runner.id))

    def test_the_other_seat_cannot_send_him(self):
        runner = self.road.hitters[0]
        models.Card.objects.filter(player=runner).update(steal_success=1.0)
        self.post("open", seats="away")
        gf.set_rates([runner], SINGLE)
        self.post("step", expected=self.expected())
        fielder = Group.objects.get(name=utils.SIM_TESTERS_GROUP)
        other = self.other_manager
        other.groups.add(fielder)
        self.post("take", user=other, side="home", expected=self.expected())
        self._until("steal", lambda event: event.payload["result"].get("held_for_second_steal"))
        html = self.post("step", user=other, expected=self.expected(), call="steal_third").content.decode()
        self.assertIn("He stole second. That is the batting manager", html)
        self.assertIn("Send him?", self.page())

    def test_the_fielding_manager_cannot_bat_and_an_intentional_walk_declines_third(self):
        runner = self.road.hitters[0]
        batter = self.road.hitters[1]
        models.Card.objects.filter(player=runner).update(steal_success=1.0)
        self.post("open", seats="away")
        gf.set_rates([runner], SINGLE)
        gf.set_rates([batter], gf.STRIKEOUT_RATES)
        self.post("step", expected=self.expected())
        other = self.other_manager
        other.groups.add(Group.objects.get(name=utils.SIM_TESTERS_GROUP))
        self.post("take", user=other, side="home", expected=self.expected())
        self._until("steal", lambda event: event.payload["result"].get("held_for_second_steal"))
        html = self.post("step", user=other, expected=self.expected()).content.decode()
        self.assertIn("He stole second. That is the batting manager", html)
        self.assertEqual(sim_game.Play(self.log()).state["bases"]["second"], str(runner.id))
        html = self.post("step", user=other, expected=self.expected(), call="intentional_walk").content.decode()
        book = self._book(html)
        self.assertIn(f"{self.road.team.abbreviation} holds him at second.", book)
        self.assertIn(f"{batter.name} was intentionally walked.", self._play(html))
        self.assertNotIn("stole third", book)
        self.assertNotIn("Send him?", html)

    def test_a_steal_of_second_returns_before_the_batter_can_be_lifted(self):
        runner = self.road.hitters[0]
        france = self.road.hitters[1]
        pinch = self.road.bench[0]
        models.Card.objects.filter(player=runner).update(steal_success=1.0)
        self._open_and_single()
        gf.set_rates([france, pinch], gf.STRIKEOUT_RATES)
        self._until("steal", lambda event: event.payload["result"].get("held_for_second_steal"))
        html = self.page()
        self.assertNotIn('id="hud-play" disabled', html)
        self.assertIn(f"{game_field.last_name(france)} swings away", html)
        self.assertEqual(self._plate_appearances(france), 0)
        self.post("pitcher", expected=self.expected(), side="home", player=self.home.relievers[0].id)
        self.assertIn("Send him?", self.page())
        html = self.post("pinch_hit", expected=self.expected(), side="away", player=pinch.id).content.decode()
        self.assertIn("pinch hits for", self._book(html))
        self.assertIn("Send him?", html)
        self.assertIn(runner.name, self.section(html, 'class="hud-confirm"', "</form>"))
        self.assertIn(f"{game_field.last_name(pinch)} swings away", html)
        self.assertEqual(self._plate_appearances(france), 0)
        self.assertEqual(self._plate_appearances(pinch), 0)
        self._until_sent()
        sent = gf.events(self.log(), Event.PLATE_APPEARANCE)[-1]
        self.assertNotIn(pinch.name, sent.text)
        self.assertNotIn(france.name, sent.text)
        self.assertTrue(sent.payload["result"].get("baserunning_only"))
        self.assertEqual(self._plate_appearances(pinch), 0)
        html = self.post("step", expected=self.expected()).content.decode()
        self.assertIn(f"{pinch.name} struck out.", self._play(html))
        self.assertNotIn(f"{france.name} struck out.", self._book(html))
        self.assertEqual(self._plate_appearances(pinch), 1)
        self.assertEqual(self._plate_appearances(france), 0)

    def test_the_phone_confirm_sits_above_the_play_button(self):
        css = open("ulmg/templates/includes/game_style.html").read()
        self.assertIn("body:has(.hud-confirm)", css)
        self.assertIn("bottom: 140px", css)

    def test_the_computer_resolves_third_without_a_prompt(self):
        runner = self.road.hitters[0]
        batter = self.road.hitters[1]
        models.Card.objects.filter(player=runner).update(steal_success=1.0)
        gf.set_rates([runner], SINGLE)
        gf.set_rates([batter], SINGLE)
        self.post("open", seats="home")
        self.post("step", expected=self.expected())
        log = self.log()
        for seed in range(300):
            mark = transaction.savepoint()
            sim_game.step(
                gf.refresh(log),
                self.tester,
                sim_game.Play(gf.refresh(log)).sequence,
                seeds=lambda s=seed: s,
            )
            events = gf.events(gf.refresh(log), Event.PLATE_APPEARANCE)
            decisions = [
                event.payload.get("to")
                for event in gf.events(gf.refresh(log), Event.DECISION)
                if event.payload.get("need") == "steal" and event.payload.get("runner") == runner.id
            ]
            finished = events and events[-1].payload["result"]["batter_completed"]
            bundled = any(
                event.payload["result"]["batter_completed"] and self._stole_third(event)
                for event in events
            )
            if decisions == ["second", "third"] and finished and not bundled:
                break
            transaction.savepoint_rollback(mark)
        else:
            self.fail("the computer should steal second, draw third, and then finish the at-bat")
        html = self.page()
        self.assertNotIn("Send him?", html)
        self.assertNotIn('class="hud-confirm"', html)
        decision = gf.events(self.log(), Event.DECISION)[-1]
        self.assertEqual(decision.payload["need"], "steal")
        self.assertEqual(decision.payload["to"], "third")
        self.assertTrue(decision.computer)
        thirds = [event for event in gf.events(self.log(), Event.DECISION) if event.payload.get("need") == "steal_third"]
        self.assertFalse(thirds)
        self.assertIn(f"{batter.name} singled.", self._book(html))

    def test_the_draw_uses_the_catcher_arm_and_the_batting_clubs_own_rates(self):
        catcher = models.PlayerStatSeason.objects.get(
            player=self.home.catcher, season=gf.CARD_SEASON, classification="1-mlb"
        )
        catcher.fielding_stats = {"C": {"sb": 10, "cs": 40, "inn": 900}}
        catcher.save(update_fields=["fielding_stats"])
        self._club_tries(self.road.team, 800, 152, 40)
        self._club_tries(self.home.team, 800, 0, 0)
        self.post("open", seats="away,home")
        opened = gf.events(self.log(), Event.OPEN)[-1].payload["club_steal_rates"]
        self.assertAlmostEqual(opened[AWAY]["third"], cards.club_steal_rate(40, 800, cards.THIRD))
        self.assertAlmostEqual(opened[HOME]["third"], cards.club_steal_rate(0, 800, cards.THIRD))
        self.post("step", expected=self.expected())
        inputs = gf.events(self.log(), Event.PLATE_APPEARANCE)[-1].payload["inputs"]
        self.assertAlmostEqual(inputs["catcher_cs"], cards.catcher_cs_rate(catcher.fielding_stats))
        self.assertAlmostEqual(inputs["second_steal_attempt_rate"], cards.club_steal_rate(152, 800, cards.SECOND))
        self.assertAlmostEqual(inputs["third_steal_attempt_rate"], cards.club_steal_rate(40, 800, cards.THIRD))
        self.assertNotIn("steal_attempt_rate", inputs)
        self.assertTrue(inputs["hold_second_steal"])

    def test_a_club_with_no_games_runs_at_the_mlb_line(self):
        self.post("open", seats="away,home")
        self.post("step", expected=self.expected())
        inputs = gf.events(self.log(), Event.PLATE_APPEARANCE)[-1].payload["inputs"]
        self.assertIsNone(inputs["catcher_cs"])
        self.assertEqual(inputs["second_steal_attempt_rate"], cards.SELECTIVE_ATTEMPT_RATE_BY_BASE[cards.SECOND])
        self.assertEqual(inputs["third_steal_attempt_rate"], cards.SELECTIVE_ATTEMPT_RATE_BY_BASE[cards.THIRD])

    def test_a_steal_with_the_bases_loaded_says_the_runner_held(self):
        self.post("open", seats="away,home")
        gf.set_rates(self.road.hitters[:4], WALK)
        for _ in range(3):
            self.post("step", expected=self.expected())
        html = self.post("step", expected=self.expected(), call="steal").content.decode()
        text = self._play(html)
        self.assertIn("Steal not attempted (held).", text)
        self.assertIn("walked.", text)
        self.assertLess(text.find("Steal not attempted (held)."), text.find("walked."))
        self.assertIn("Steal not attempted (held).", self._book(html))

    def test_a_hit_and_run_single_says_it_succeeded(self):
        batter = self.road.hitters[1]
        self._open_and_single()
        gf.set_rates([batter], SINGLE)
        html = self.post("step", expected=self.expected(), call="hit_and_run").content.decode()
        text = self._play(html)
        self.assertIn(f"{batter.name} singled.", text)
        self.assertIn("Hit-and-run succeeded.", text)
        self.assertLess(text.find(f"{batter.name} singled."), text.find("Hit-and-run succeeded."))
        self.assertIn("Hit-and-run succeeded.", self._book(html))

    def test_a_hit_and_run_strikeout_says_it_failed(self):
        batter = self.road.hitters[1]
        self._open_and_single()
        gf.set_rates([batter], gf.STRIKEOUT_RATES)
        # A hit-and-run keeps half the strikeouts, so the pure strikeout card is not a certain strikeout.
        log = self.log()
        for seed in range(40):
            mark = transaction.savepoint()
            sim_game.step(
                gf.refresh(log),
                self.tester,
                sim_game.Play(gf.refresh(log)).sequence,
                call="hit_and_run",
                seeds=lambda s=seed: s,
            )
            event = gf.events(gf.refresh(log), Event.PLATE_APPEARANCE)[-1]
            if event.payload["result"]["outcome"] == "strikeout":
                break
            transaction.savepoint_rollback(mark)
        else:
            self.fail("a hit-and-run still strikes out sometimes")
        html = self.page()
        text = self._play(html)
        self.assertIn(f"{batter.name} struck out.", text)
        self.assertIn("Hit-and-run failed.", text)
        self.assertLess(text.find(f"{batter.name} struck out."), text.find("Hit-and-run failed."))
        self.assertIn("Hit-and-run failed.", self._book(html))

    def test_a_hit_and_run_out_says_the_call_was_on(self):
        self._open_and_single()
        gf.set_rates([self.road.hitters[1]], OUT)
        html = self.post("step", expected=self.expected(), call="hit_and_run").content.decode()
        text = self._play(html)
        self.assertIn("Hit-and-run.", text)
        self.assertNotIn("Hit-and-run succeeded", text)
        self.assertNotIn("Hit-and-run failed", text)
        self.assertIn("Hit-and-run.", self._book(html))


TRIPLE = {"k": 0.0, "bb": 0.0, "hbp": 0.0, "single": 0.0, "double": 0.0, "triple": 1.0, "hr": 0.0, "bip_out": 0.0}


class StealModalTest(GameHudTestCase):
    """Steal asks with one modal for every occupied base, then sends that set before the batter."""

    def dialog(self):
        html = self.client.get(self.url + "?confirm=steal").content.decode()
        self.assertIn('class="hud-confirm"', html)
        return html, self.section(html, 'class="hud-confirm"', "</div>")

    def sends(self, dialog):
        """The bases each form in the dialog sends, form by form; [] for a row with no Send of its own."""
        forms = dialog.split("<form")[1:]
        return [
            re.findall(r'name="steal_targets" value="(\w+)"', form) if "<button" in form else []
            for form in forms
        ]

    def _walks(self, count):
        self.post("open", seats="away,home")
        gf.set_rates(self.road.hitters[:count], WALK)
        for _ in range(count):
            self.post("step", expected=self.expected())

    def test_a_runner_on_third_lights_steal_and_quotes_the_home_rate(self):
        third = self.road.hitters[0]
        models.Card.objects.filter(player=third).update(steal_success=0.99)
        self.post("open", seats="away,home")
        gf.set_rates([third], TRIPLE)
        self.post("step", expected=self.expected())
        offense = self.group(self.page(), "offense")
        self.assertIn('href="?confirm=steal" class="hud-btn live"', offense)
        self.assertNotIn("Steal needs a runner", offense)
        html, dialog = self.dialog()
        home = 0.96 * cards.HOME_STEAL_SUCCESS_RATE
        self.assertIn(steal_line(f"{third.name} (3B)", home, {"third": 1}, 0, cards.HOME), dialog)
        self.assertIn("Steals of home 27% · picked off 4%", dialog)
        self.assertNotIn("99%", dialog)
        self.assertNotIn("75%", dialog)
        self.assertNotIn("71%", dialog)
        self.assertEqual(dialog.count("picked off 4%"), 1)
        self.assertNotIn("checkbox", dialog)
        self.assertNotIn(">Send<", dialog)
        self.assertIn(">Send him<", dialog)
        self.assertEqual(re.findall(r'name="steal_targets" value="(\w+)"', dialog), ["home", "home"])
        self.assertNotIn('id="hud-play" disabled', html)
        self.assertIn('href="#sub-ph"', offense)

    def test_a_double_steal_sends_either_runner_alone_or_both(self):
        on_third, on_first = self.road.hitters[0], self.road.hitters[1]
        models.Card.objects.filter(player=on_first).update(steal_success=0.62)
        models.Card.objects.filter(player=on_third).update(steal_success=0.99)
        self.post("open", seats="away,home")
        gf.set_rates([on_third], TRIPLE)
        self.post("step", expected=self.expected())
        gf.set_rates([on_first], WALK)
        self.post("step", expected=self.expected())
        _html, dialog = self.dialog()
        bases = {"first": 1, "third": 1}
        self.assertIn(steal_line(f"{on_first.name} (1B)", 0.96 * 0.62, bases, 0, cards.SECOND), dialog)
        home = 0.96 * cards.HOME_STEAL_SUCCESS_RATE
        self.assertIn(steal_line(f"{on_third.name} (3B)", home, bases, 0, cards.HOME), dialog)
        self.assertIn("Steals of home 27% · picked off 4%", dialog)
        self.assertNotIn("(2B)", dialog)
        self.assertEqual(self.sends(dialog), [["second"], ["home"], ["second", "home"]])
        self.assertEqual(dialog.count(">Send<"), 2)
        # Each runner's Send comes before his line.
        rows = dialog.split("<form")[1:3]
        self.assertTrue(all(row.index(">Send<") < row.index("success") for row in rows))
        self.assertIn(">Send both<", dialog)
        self.assertEqual(dialog.count("picked off 4%"), 2)

    def test_a_trail_runner_goes_only_with_the_runner_ahead(self):
        on_second, on_first = self.road.hitters[0], self.road.hitters[1]
        models.Card.objects.filter(player=on_first).update(steal_success=0.62)
        models.Card.objects.filter(player=on_second).update(steal_success=0.80)
        self._walks(2)
        _html, dialog = self.dialog()
        bases = {"first": 1, "second": 1}
        # The trail runner is weighed as if the man ahead made third.
        self.assertIn(steal_line(f"{on_first.name} (1B)", 0.96 * 0.62, bases, 0, cards.SECOND), dialog)
        self.assertIn(steal_line(f"{on_second.name} (2B)", 0.96 * 0.80, bases, 0, cards.THIRD), dialog)
        # His row has no Send of its own: he can only go with the runner on second.
        self.assertEqual(self.sends(dialog), [[], ["third"], ["second", "third"]])
        self.assertEqual(dialog.count("<button"), 2)
        # The trail runner's line keeps a blank where a Send would be, so the lines stay aligned.
        self.assertIn('class="hud-btn hud-steal-gap" aria-hidden="true"', dialog.split("<form")[1])
        self.assertIn(">Send both<", dialog)
        self.assertNotIn("data-needs", open("ulmg/templates/includes/game_script.html").read())

    def test_the_bases_loaded_sends_home_alone_or_all_three(self):
        on_third, on_second, on_first = self.road.hitters[:3]
        models.Card.objects.filter(player=on_first).update(steal_success=0.62)
        models.Card.objects.filter(player=on_second).update(steal_success=0.80)
        models.Card.objects.filter(player=on_third).update(steal_success=0.99)
        self._walks(3)
        _html, dialog = self.dialog()
        bases = {"first": 1, "second": 1, "third": 1}
        self.assertIn(steal_line(f"{on_first.name} (1B)", 0.96 * 0.62, bases, 0, cards.SECOND), dialog)
        self.assertIn(steal_line(f"{on_second.name} (2B)", 0.96 * 0.80, bases, 0, cards.THIRD), dialog)
        home = 0.96 * cards.HOME_STEAL_SUCCESS_RATE
        self.assertIn(steal_line(f"{on_third.name} (3B)", home, bases, 0, cards.HOME), dialog)
        self.assertNotIn("99%", dialog)
        self.assertEqual(self.sends(dialog), [[], [], ["home"], ["second", "third", "home"]])
        self.assertEqual(dialog.count("picked off 4%"), 3)
        self.assertIn(">Send all three<", dialog)
        self.assertIn(">Never mind<", dialog)

    def test_nobody_checked_plays_nothing_and_writes_no_hold(self):
        self._walks(1)
        before = self.expected()
        calls = len(gf.events(self.log(), Event.CALL))
        html = self.post("step", expected=before, call="steal", steal_set="1").content.decode()
        self.assertEqual(self.expected(), before)
        self.assertEqual(len(gf.events(self.log(), Event.CALL)), calls)
        self.assertEqual(len(gf.events(self.log(), Event.PLATE_APPEARANCE)), 1)
        self.assertNotIn("holds him", html)
        self.assertNotIn("calls steal", self.section(html, 'class="game-play-by-play', "</ol>"))

    def test_a_trail_runner_sent_alone_into_an_occupied_base_is_refused(self):
        self._walks(2)
        before = self.expected()
        bases = sim_game.Play(self.log()).state["bases"]
        html = self.post(
            "step", expected=before, call="steal", steal_set="1", steal_targets=["second"]
        ).content.decode()
        self.assertIn("Second is occupied, and the runner there is not going.", html)
        self.assertEqual(self.expected(), before)
        self.assertEqual(sim_game.Play(self.log()).state["bases"], bases)
        self.assertNotIn("holds him", html)

    def test_sending_them_resolves_the_set_before_the_batter_and_leaves_play_up(self):
        runner = self.road.hitters[0]
        batter = self.road.hitters[1]
        models.Card.objects.filter(player=runner).update(steal_success=1.0)
        self.post("open", seats="away,home")
        gf.set_rates([runner], SINGLE)
        self.post("step", expected=self.expected())
        gf.set_rates([batter], gf.STRIKEOUT_RATES)
        log = self.log()
        for seed in range(40):
            mark = transaction.savepoint()
            sim_game.step(
                gf.refresh(log),
                self.tester,
                sim_game.Play(gf.refresh(log)).sequence,
                call="steal",
                steal_targets=["second"],
                seeds=lambda s=seed: s,
            )
            event = gf.events(gf.refresh(log), Event.PLATE_APPEARANCE)[-1]
            result = event.payload["result"]
            kinds = [next(iter(item)) for item in result.get("baserunning") or []]
            if "StolenBase" in kinds and "PickedOff" not in kinds:
                break
            transaction.savepoint_rollback(mark)
        else:
            self.fail("a certain steal of second was picked off every time")
        html = self.page()
        self.assertTrue(event.payload["result"]["baserunning_only"])
        self.assertFalse(event.payload["result"].get("held_for_second_steal"))
        self.assertEqual(event.payload["result"]["pitches"], [])
        self.assertFalse(event.payload["result"]["batter_completed"])
        self.assertEqual(event.payload["inputs"]["steal_targets"], ["second"])
        self.assertNotIn("Send him?", html)
        self.assertNotIn(">Hold him<", html)
        self.assertNotIn("holds him", html)
        self.assertNotIn(f"{batter.name} struck out.", self.section(html, 'class="game-play-by-play', "</ol>"))
        self.assertNotIn('id="hud-play" disabled', html)
        self.assertIn('href="?confirm=steal"', html)
        self.assertIn('href="#sub-ph"', html)
        self.assertIn('href="#sub-pr"', html)
        self.assertIn(f"{game_field.last_name(batter)} swings away", html)
        state = sim_game.Play(self.log()).state
        self.assertEqual(state["bases"]["second"], str(runner.id))
        self.assertEqual(state[AWAY]["batter_index"], 1)
        replayed = sim_game.replay(list(self.log().events.order_by("sequence")))
        self.assertEqual(replayed["bases"], state["bases"])

    def test_the_page_posts_a_checked_set(self):
        runner = self.road.hitters[0]
        models.Card.objects.filter(player=runner).update(steal_success=1.0)
        self.post("open", seats="away,home")
        gf.set_rates([runner], SINGLE)
        self.post("step", expected=self.expected())
        html = self.post(
            "step", expected=self.expected(), call="steal", steal_set="1", steal_targets=["second"]
        ).content.decode()
        event = gf.events(self.log(), Event.PLATE_APPEARANCE)[-1]
        self.assertEqual(event.payload["inputs"]["steal_targets"], ["second"])
        self.assertTrue(event.payload["result"]["baserunning_only"])
        self.assertFalse(event.payload["result"].get("held_for_second_steal"))
        self.assertNotIn("Send him?", html)
        self.assertNotIn('id="hud-play" disabled', html)
        self.assertIn('href="#sub-ph"', html)
