# ABOUTME: Plays a scheduled game in the sim from an append-only log: opening, seats, one plate appearance per step, changes and the final.
# ABOUTME: Every roll happens on the server through the engine client; the game state is a fold of the log and replays exactly.

import copy
import random
from dataclasses import dataclass, field

from django.db import transaction
from django.utils import timezone

from ulmg import box_score, cards, computer_manager, depth_pacing, dice_card, engine_client, game_field, game_hud, lineup_depth, models, park as home_park, plans, roster_moves, schedule, season_record, usage, utils

Event = models.GameEvent

AWAY = Event.AWAY
HOME = Event.HOME
SIDES = (AWAY, HOME)
SHEET_KEYS = {AWAY: "road", HOME: "home"}

# Pitch around raises the walk rate for one plate appearance without an engine change:
# the hitter's bb rate is multiplied by this and the other outcomes scale down to keep the sum at 1.
PITCH_AROUND_BB_MULT = 2.0
PITCH_AROUND = "pitch_around"
OFFENSE_CALLS = ("bunt", "steal", "hit_and_run")
DEFENSE_CALLS = ("intentional_walk", PITCH_AROUND)
CALL_LABELS = {
    "bunt": "Bunt",
    "steal": "Steal",
    "hit_and_run": "Hit and run",
    "intentional_walk": "Intentional walk",
    PITCH_AROUND: "Pitch around",
}
# The engine's call for a plate appearance a human plays with no call.
NO_CALL = "none"

# Outcomes that are not at-bats. A caught stealing or a pickoff that ends a plate appearance has no batter.
NOT_AT_BATS = {"walk", "hit_by_pitch", "intentional_walk", "bunt_sacrifice", "sacrifice_fly", "caught_stealing", "picked_off"}

# The fielding manager's hold on the runner at first, for that runner's stay. The payload names the hold and the runner.
HOLD_CALL = "hold_runner"
HOLD_LABELS = {
    computer_manager.HOLD: "Hold",
    computer_manager.HOLD_TIGHT: "Hold tight",
    computer_manager.PLAY_BEHIND: "Play behind",
}
HOLD_WHY = "Hold, hold tight or play behind."
NO_RUNNER_TO_HOLD = "There is no runner on first to hold."

# The batting manager's answer after a successful steal of second, when third is open.
STEAL_THIRD = "steal_third"
HOLD_RUNNER = "hold"
SECOND_STEAL_WHY = "He stole second. Send him to third, or hold him."
SECOND_STEAL_THEIRS = "He stole second. That is the batting manager's call."

# Pitcher cards have no defense yet (#160); the engine takes 0 at P.
PITCHER_DEFENSE = {"rating": 0.0, "measured_at": "P"}
# wRC+ only feeds the engine's fatigue effort. A card without one is league average.
DEFAULT_WRC_PLUS = 100.0
DH = "DH"
CATCHER = "C"

PITCHER_NEED = "pitcher"
BATTER_NEED = "batter"
POSITION_NEED = "position"

# The engine's substitution roles (#170). A forced replacement sends none.
PINCH_HITTER = "pinch_hitter"
PINCH_RUNNER = "pinch_runner"
DEFENSE = "defense"
BASES = ("first", "second", "third")
FIELD_POSITIONS = [p for p in plans.LINEUP_POSITIONS if p != DH]


class GameRefused(Exception):
    """An action that breaks a rule. Nothing was played or written. reasons are messages for the page."""

    def __init__(self, reasons):
        if isinstance(reasons, str):
            reasons = [reasons]
        self.reasons = list(reasons)
        super().__init__(" ".join(self.reasons))


STALE = (
    "The game has moved on since this page loaded, so nothing was played. "
    "Here is the game as it stands now."
)


# Sides, teams and seats


def other_side(side):
    return HOME if side == AWAY else AWAY


def team_for(game, side):
    return game.series.road_team if side == AWAY else game.series.home_team


def side_label(game, side):
    return team_for(game, side).abbreviation


def season_of(game):
    return game.series.slot.season


def is_owner_of(user, team):
    return utils.get_team_for_owner(utils.get_owner_for_user(user)) == team


def plays_road_game(user, team):
    """Any signed-in manager can play a club's road game from the visiting seat."""
    return bool(getattr(user, "is_authenticated", False)) and team is not None


def open_seat_choices(user, game):
    """
    The seat choices a user may open a game with: a sim tester any unplayed
    game as away, home or both; a signed-in manager the club's next unplayed
    road game, from the visiting seat only. An exhibition is opened by the
    home club's manager, in the home seat, including when he can test other
    games. Empty when he can't open it.
    """
    if not user.is_authenticated or game.is_played or has_log(game):
        return []
    # His club is at home and he holds that seat for the whole game.
    # The other club is the computer.
    if game.exhibition and is_owner_of(user, game.series.home_team):
        return [(HOME,)]
    if utils.is_sim_tester(user):
        return [(AWAY,), (HOME,), (AWAY, HOME)]
    if game.exhibition:
        return []
    road = game.series.road_team
    if plays_road_game(user, road) and schedule.next_unplayed_road_game(road, season_of(game)) == game:
        return [(AWAY,)]
    return []


def seat_refusal(user, game, side):
    """Why a user may not hold a side's seat in a game, or None."""
    if game.exhibition and is_owner_of(user, game.series.home_team):
        if side == HOME:
            return None
        return "You play your club. The other club is played by its computer."
    if utils.is_sim_tester(user):
        return None
    if game.exhibition:
        return "You play your club. The other club is played by its computer."
    if side != AWAY:
        return "Managers play the visiting side of their road games; the home side is the home team's computer."
    if not plays_road_game(user, game.series.road_team):
        return f"Only {game.series.road_team.abbreviation}'s manager can play this game."
    return None


def has_log(game):
    return models.GameLog.objects.filter(game=game).exists()


def can_play(user, game):
    """Whether the schedule should offer this user a Play link for the game."""
    if not user.is_authenticated or game.is_played:
        return False
    if utils.is_sim_tester(user):
        return True
    road = game.series.road_team
    return plays_road_game(user, road) and schedule.next_unplayed_road_game(road, season_of(game)) == game


# Engine cards


def pitcher_is_spent(fatigue):
    """The engine's fatigue line: effort has reached the ceiling drawn for this outing."""
    if not fatigue:
        return False
    try:
        ceiling = float(fatigue.get("ceiling") or 0)
        effort = float(fatigue.get("effort") or 0)
    except (TypeError, ValueError):
        return False
    return ceiling > 0 and effort >= ceiling


def fatigue_problem(fatigue):
    if not fatigue:
        return "no fatigue profile"
    if (
        (fatigue.get("start_batters") or 0) <= 0
        or (fatigue.get("relief_batters") or 0) <= 0
        or not fatigue.get("age")
    ):
        return "an incomplete fatigue profile"
    return None


def hitter_card_problem(player, card):
    if card is None:
        return f"{player.name} has no card."
    if not card.hitter_rates:
        return f"{player.name}'s card has no batting line."
    return None


def pitcher_card_problem(player, card):
    if card is None:
        return f"{player.name} has no card."
    if not card.pitcher_rates:
        return f"{player.name}'s card has no pitching line."
    problem = fatigue_problem(card.fatigue)
    if problem:
        return f"{player.name}'s card has {problem}."
    return None


def batter_card(player, card, position):
    """The engine BatterCard for a player at a position. A position with no rating, or DH, is 0."""
    defense = None if position == DH else card.sim_defense_rating(position)
    data = {
        "id": str(player.id),
        "name": player.name,
        "position": position,
        "defense": defense or {"rating": 0.0, "measured_at": position},
        "wrc_plus": card.wrc_plus if card.wrc_plus is not None else DEFAULT_WRC_PLUS,
        "rates": dict(card.hitter_rates),
    }
    if card.hitter_batted_balls:
        data["batted_balls"] = dict(card.hitter_batted_balls)
    return data


def pitcher_card(player, card):
    data = {
        "id": str(player.id),
        "name": player.name,
        "defense": dict(PITCHER_DEFENSE),
        "rates": dict(card.pitcher_rates),
        "fatigue": dict(card.fatigue),
    }
    if card.pitcher_batted_balls:
        data["batted_balls"] = dict(card.pitcher_batted_balls)
    return data


def park(team):
    """The team's home field for the engine: event scores where they exist, otherwise one run factor, otherwise 1."""
    return home_park.engine_park(team)


def build_fixture(game, starters, lineups, cards_for):
    """The engine fixture: each side's lineup and starter, and the home team's park."""
    parks = [park(game.series.road_team), park(game.series.home_team)]
    fixture = {"postseason": False, "parks": parks, "weather": None}
    for side, team_park in zip(SIDES, parks):
        team = team_for(game, side)
        fixture[side] = {
            "id": team.abbreviation,
            "name": f"{team.city} {team.nickname}",
            "home_park_id": team_park["id"],
            "lineup": [batter_card(p, cards_for(p), position) for p, position in lineups[side]],
            "pitchers": [pitcher_card(starters[side], cards_for(starters[side]))],
        }
    return fixture


def pitch_around(hitter_rates):
    """The hitter's rates with bb multiplied by PITCH_AROUND_BB_MULT and the others scaled to keep the sum at 1."""
    bb = hitter_rates["bb"]
    raised = min(bb * PITCH_AROUND_BB_MULT, 1.0)
    rest = 1.0 - bb
    scale = (1.0 - raised) / rest if rest > 0 else 0.0
    return {key: (raised if key == "bb" else value * scale) for key, value in hitter_rates.items()}


# The engine state


def batting_side(state):
    return AWAY if state["half"] == "top" else HOME


def fielding_side(state):
    return other_side(batting_side(state))


def current_batter_id(state):
    club = state[batting_side(state)]
    return club["lineup"][club["batter_index"]]["id"]


def current_pitcher_id(state):
    return state[fielding_side(state)]["pitcher_slot"]


def is_final(state):
    return state is not None and state["status"] == "final"


def used_ids(state, side):
    """Engine ids of everyone who has been in the game for a side."""
    club = state[side]
    return set(club["in_game"]) | set(club["unavailable"]) | {b["id"] for b in club["lineup"]}


def with_rates(state, hitter_rates, pitcher_rates):
    """A copy of the state with the current batter's and pitcher's rates set for one plate appearance."""
    state = copy.deepcopy(state)
    batting = state[batting_side(state)]
    batting["lineup"][batting["batter_index"]]["rates"] = hitter_rates
    fielding = state[fielding_side(state)]
    for card in fielding["pitchers"]:
        if card["id"] == fielding["pitcher_slot"]:
            card["rates"] = pitcher_rates
    return state


def situation(state):
    return {
        "inning": state["inning"],
        "half": state["half"],
        "outs": state["outs"],
        "bases": dict(state["bases"]),
        "score": dict(state["score"]),
    }


def new_log_text(before, after):
    """The engine's log lines written between two states."""
    start = len(before["log"]) if before else 0
    return " ".join(entry["text"] for entry in after["log"][start:])


def apply_engine_event(state, event):
    """One event's effect on the engine state. Events that don't touch the engine leave it alone."""
    payload = event.payload
    if event.kind == Event.START:
        return engine_client.start(payload["fixture"], event.seed)
    if event.kind == Event.PLATE_APPEARANCE:
        inputs = payload["inputs"]
        return engine_client.step(
            with_rates(state, inputs["hitter_rates"], inputs["pitcher_rates"]),
            event.seed,
            call=inputs["call"],
            runners=inputs["runners"],
            league_spd=inputs["league_spd"],
            manager=inputs.get("manager"),
            catcher_cs=inputs.get("catcher_cs"),
            steal_attempt_rate=inputs.get("steal_attempt_rate"),
            hold_second_steal=bool(inputs.get("hold_second_steal")),
            steal_targets=inputs.get("steal_targets"),
            hold_runner=inputs.get("hold_runner"),
            second_steal_attempt_rate=inputs.get("second_steal_attempt_rate"),
            third_steal_attempt_rate=inputs.get("third_steal_attempt_rate"),
        )["state"]
    if event.kind == Event.PITCHING_CHANGE:
        return engine_client.bring_in_pitcher(state, payload["card"], event.seed)
    if event.kind == Event.SUBSTITUTION:
        return engine_client.substitute(state, event.side, payload["index"], payload["card"], role=payload.get("role"))
    if event.kind == Event.POSITION_CHANGE:
        return engine_client.set_positions(state, event.side, payload["changes"])
    return state


def replay(events):
    """The engine state the events fold to, played again from the first through the engine."""
    state = None
    for event in events:
        state = apply_engine_event(state, event)
    return state


def load_state(log, events):
    """The cached state when it is current, otherwise the state replayed from the log."""
    last = events[-1].sequence if events else 0
    if log.state is not None and log.state_sequence == last:
        return log.state
    return replay(events)


# The Django side of the fold


class Fold:
    """What the log says outside the engine: who holds each seat, the opening sheet, starters, which lineups have been accepted, pauses and the final."""

    def __init__(self, events=()):
        self.seats = {AWAY: None, HOME: None}
        self.sheet = None
        self.league_spd = None
        # Steal attempts per time reaching first, frozen when the game opened. Games opened with
        # club rates leave it None.
        self.steal_attempt_rate = None
        # Each club's own tries at second and third per time reaching first, frozen when the game
        # opened: {"away": {"second": rate, "third": rate}, "home": {...}}. None for games opened before them.
        self.club_steal_rates = None
        # The card season's platoon baselines, frozen when the game opened. Logs opened
        # before games froze them leave platoon_frozen False and the Play reads them instead.
        self.platoon = None
        self.platoon_frozen = False
        self.starters = {}
        self.lineups = {}
        self.lineup_ok = set()
        self.started = False
        self.first_pitch = False
        self.pause = None
        self.final = False
        for event in events:
            self.apply(event)

    def apply(self, event):
        if event.kind == Event.OPEN:
            self.sheet = event.payload["sheet"]
            self.league_spd = event.payload.get("league_spd")
            if "steal_attempt_rate" in event.payload:
                self.steal_attempt_rate = event.payload["steal_attempt_rate"]
            if "club_steal_rates" in event.payload:
                self.club_steal_rates = event.payload["club_steal_rates"]
            if "platoon" in event.payload:
                self.platoon = event.payload["platoon"]
                self.platoon_frozen = True
        elif event.kind == Event.SEAT:
            self.seats[event.side] = event.user_id
        elif event.kind == Event.START:
            self.started = True
            self.starters = {side: pid for side, pid in event.payload["starters"].items()}
            self.lineups = event.payload["lineups"]
        elif event.kind == Event.LINEUP:
            self.lineup_ok.discard(event.side)
        elif event.kind == Event.LINEUP_OK:
            self.lineup_ok.add(event.side)
        elif event.kind == Event.PLATE_APPEARANCE:
            self.first_pitch = True
        elif event.kind == Event.PAUSE:
            self.pause = dict(event.payload, side=event.side)
        elif event.kind == Event.RESUME:
            self.pause = None
        elif event.kind == Event.FINAL:
            self.final = True

    def holds(self, user, side):
        return user is not None and user.is_authenticated and self.seats[side] == user.id

    def user_sides(self, user):
        return [side for side in SIDES if self.holds(user, side)]

    def is_human(self, side):
        return self.seats[side] is not None


@dataclass
class Need:
    """Something that must happen before the next plate appearance."""

    side: str
    kind: str
    reason: str
    slot: int = None
    player: object = None


@dataclass
class Option:
    player: object
    problem: str = None

    @property
    def legal(self):
        return self.problem is None


@dataclass
class Play:
    """One action on a game, inside its transaction: the locked log, its events, the state and the fold."""

    log: object
    seeds: object = engine_client.new_seed
    events: list = field(default_factory=list)
    state: dict = None
    fold: Fold = None

    def __post_init__(self):
        self.game = self.log.game
        self.season = season_of(self.game)
        self.events = list(self.log.events.order_by("sequence"))
        self.state = load_state(self.log, self.events)
        self.fold = Fold(self.events)
        self._players = {}
        self._cards = {}
        self._platoon = None
        self._rosters = {}
        self._roster_players = {}
        # The usage ledger as this action reads it; every appended event reads it again.
        self.usage = usage.LedgerReads(self.season)
        self._relief_plans = {}
        self._rotations = {}
        self._designated_relievers = {}
        self._season_attempt_rate = None

    @property
    def sequence(self):
        return self.events[-1].sequence if self.events else 0

    def append(self, kind, *, side=None, user=None, computer=False, seed=None, payload=None, text=""):
        event = Event.objects.create(
            log=self.log,
            sequence=self.sequence + 1,
            kind=kind,
            side=side,
            user=user if user is not None and user.is_authenticated else None,
            computer=computer,
            seed=seed,
            payload=payload or {},
            text=text,
        )
        self.events.append(event)
        self.fold.apply(event)
        self.usage.forget()
        return event

    def save_state(self):
        self.log.state = self.state
        self.log.state_sequence = self.sequence
        self.log.save(update_fields=["state", "state_sequence", "last_modified"])

    # Lookups

    def player(self, pid):
        pid = int(pid)
        if pid not in self._players:
            # Both game rosters are read together on the first lookup.
            for side in SIDES:
                self.roster_players(side)
        if pid not in self._players:
            self._remember([models.Player.objects.get(pk=pid)])
        return self._players[pid]

    def players(self, ids):
        return [self.player(i) for i in ids if i is not None]

    def _remember(self, players):
        for p in players:
            self._players.setdefault(p.id, p)
        self.usage.preload(self._players[p.id] for p in players)

    def card(self, player):
        """The player's engine card, as plans.card_for; every known player's card is read in one query."""
        if player.id not in self._cards:
            wanted = {pid for pid in self._players if pid not in self._cards} | {player.id}
            found = {
                card.player_id: card
                for card in models.Card.objects.filter(player__in=wanted, season=self.season - 1)
            }
            for pid in wanted:
                self._cards[pid] = found.get(pid)
            cards.load_played_positions(
                [self._players[pid] for pid in wanted if pid in self._players],
                self.season - 1,
            )
        return self._cards[player.id]

    def platoon(self):
        """The card season's platoon baselines for plate_appearance_rates: frozen at the open, or read once for an older log."""
        if self.fold.platoon_frozen:
            return self.fold.platoon
        if self._platoon is None:
            self._platoon = {"baselines": models.LeaguePlatoonLine.baselines(self.season - 1)}
        return self._platoon["baselines"]

    def roster(self, side):
        """Ids of the side's players who can play in this game, read fresh so a mid-game call-up counts."""
        if side not in self._rosters:
            self._rosters[side] = roster_moves.game_roster_ids(team_for(self.game, side), self.game)
        return self._rosters[side]

    def roster_players(self, side):
        """The Players on the side's roster for this game, in the order the database returns them."""
        if side not in self._roster_players:
            players = list(models.Player.objects.filter(pk__in=self.roster(side)))
            self._remember(players)
            self._roster_players[side] = [self._players[p.id] for p in players]
        return self._roster_players[side]

    def forget_rosters(self):
        self._rosters = {}
        self._roster_players = {}

    def sheet_side(self, side):
        return self.fold.sheet[SHEET_KEYS[side]]

    def club_steal_rates(self, side):
        """The side's own {second, third} steal rates frozen at the open, or None for a game opened before them."""
        rates = self.fold.club_steal_rates
        return None if rates is None else rates[side]

    def season_attempt_rate(self):
        """This season's steal attempts per time reaching first, frozen when the game opened."""
        if self._season_attempt_rate is None:
            frozen = self.fold.steal_attempt_rate
            self._season_attempt_rate = season_steal_attempt_rate(self.season) if frozen is None else frozen
        return self._season_attempt_rate

    # Legality

    def batter_problem(self, side, player, position=None):
        team = team_for(self.game, side)
        if player.id not in self.roster(side):
            return f"{player.name} is not on {team.abbreviation}'s roster for this game."
        if plans.is_pitcher(player):
            return f"{player.name} is a pitcher; pitchers do not hit."
        problem = hitter_card_problem(player, self.card(player))
        if problem:
            return problem
        problem = self.position_problem(player, position)
        if problem:
            return problem
        check = usage.check_batter(player, self.game, reads=self.usage)
        return None if check.legal else check.reason

    def position_problem(self, player, position):
        """Why a player can't be slotted at a position, or None."""
        card = self.card(player)
        return cards.cannot_play(
            player,
            position,
            card.defense if card is not None else None,
            cards.playing_primary(card, player),
            self.season,
        )

    def pitcher_problem(self, side, player, starting=False):
        team = team_for(self.game, side)
        if player.id not in self.roster(side):
            return f"{player.name} is not on {team.abbreviation}'s roster for this game."
        if not plans.can_pitch(player):
            return f"{player.name} is not a pitcher."
        problem = pitcher_card_problem(player, self.card(player))
        if problem:
            return problem
        check = usage.check_pitcher(
            player,
            self.game,
            starting=starting,
            reads=self.usage,
            single_inning_finish=not starting and self.single_inning_finish(side, player),
        )
        return None if check.legal else check.reason

    def is_starter(self, side, player):
        return self.fold.starters.get(side) == player.id

    # Options

    def bullpen_groups(self, side):
        """
        The side's pitchers who haven't been in the game, by bullpen role in
        plan order. Other pitchers on the game's roster are OTHER, by name.
        """
        used = used_ids(self.state, side)
        sheet = self.sheet_side(side)
        closer = self.player(sheet["closer"]) if sheet.get("closer") else None
        sirp_ids, mirp_ids = plans.sheet_relief_ids(sheet)
        groups = {
            computer_manager.CLOSER: ([closer] if closer is not None else [])
            + self.players(sheet.get("closer_backups") or []),
            computer_manager.SIRP: self.players(sirp_ids),
            computer_manager.MIRP: self.players(mirp_ids),
        }
        planned = {p.id for players in groups.values() for p in players}
        groups[computer_manager.OTHER] = sorted(
            (p for p in self.roster_players(side) if plans.can_pitch(p) and p.id not in planned),
            key=lambda p: p.name,
        )
        return {group: [p for p in players if str(p.id) not in used] for group, players in groups.items()}

    def relief_plan(self, side):
        """The bullpen innings the side's depth chart gives each reliever."""
        if side not in self._relief_plans:
            self._relief_plans[side] = depth_pacing.ReliefPlan(team_for(self.game, side), self.season)
        return self._relief_plans[side]

    def group_of(self, side, player):
        """The bullpen role the side's plan gives a pitcher, or OTHER."""
        sheet = self.sheet_side(side)
        if sheet.get("closer") == player.id or player.id in (sheet.get("closer_backups") or []):
            return computer_manager.CLOSER
        sirp_ids, mirp_ids = plans.sheet_relief_ids(sheet)
        if player.id in sirp_ids:
            return computer_manager.SIRP
        if player.id in mirp_ids:
            return computer_manager.MIRP
        return computer_manager.OTHER

    def bullpen_role(self):
        """The bullpen role the situation calls for, for the fielding side, as the next batter comes up."""
        state = self.state
        fielding, batting = fielding_side(state), batting_side(state)
        return computer_manager.bullpen_role(
            inning=state["inning"],
            lead=state["score"][fielding] - state["score"][batting],
            runners_on=sum(1 for base in ("first", "second", "third") if state["bases"].get(base)),
            outs=state["outs"],
            logic=self.sheet_side(fielding).get("bullpen_logic", models.HalfPlan.TRADITIONAL_PEN),
            rules=self.sheet_side(fielding).get("bullpen_rules"),
        )

    def at_half_inning_start(self):
        """Whether no plate appearance has been played yet in this half inning."""
        for event in reversed(self.events):
            if event.kind == Event.PLATE_APPEARANCE:
                before = event.payload["before"]
                return (before["inning"], before["half"]) != (self.state["inning"], self.state["half"])
        return True

    def outing_outs(self, player):
        """Outs this pitcher has recorded in this game."""
        appearance = self.usage.appearance(player, self.game)
        return appearance.outs if appearance is not None else 0

    def single_inning_finish(self, side, player):
        """
        Whether he is the single-inning reliever on the mound. The ledger
        then lets a one-inning cap run to 1.2, including the start of the
        next half inning. It is not a second inning, and it is not for a
        multi-inning arm whose own cap is one inning.
        """
        if self.state is None:
            return False
        if str(player.id) != str(current_pitcher_id(self.state)):
            return False
        return self.group_of(side, player) == computer_manager.SIRP

    def pitcher_options(self, side):
        """Every pitcher the side could bring in, in bullpen order then by name, with why not for the illegal."""
        groups = self.bullpen_groups(side)
        closer = groups[computer_manager.CLOSER]
        order = computer_manager.bullpen_order(
            closer[0] if closer else None,
            closer[1:] + groups[computer_manager.SIRP],
            groups[computer_manager.MIRP],
            groups[computer_manager.OTHER],
        )
        return [Option(p, self.pitcher_problem(side, p)) for p in order if p is not None]

    def relief_choices(self, side):
        """
        Pitchers a manager may bring in from the pen. Someone in the active
        rotation is left out unless he is designated a reliever. While the
        starter relief rule is on, a starter with no relief appearance in
        the qualifying window is left out, except the one starter the half
        names as its MIRP.
        """
        pitchers = [player for player in self.roster_players(side) if plans.can_pitch(player)]
        blocked = usage.starts_only_ids(pitchers, self.season - 1)
        if blocked:
            blocked -= self.usage.starter_mirp_ids(self.game.series.slot.half)
        return [
            option
            for option in self.pitcher_options(side)
            if self.may_relieve(side, option.player) and option.player.id not in blocked
        ]

    def may_relieve(self, side, player):
        """Whether a manager may bring him in. A rotation starter may not, unless designated a reliever."""
        if player.id not in self._rotation_ids(side):
            return True
        return player.id in self._reliever_designations(side)

    def _rotation_ids(self, side):
        if side not in self._rotations:
            plan = plans.find_plan(team_for(self.game, side), self.season, self.game.series.slot.half)
            self._rotations[side] = set(plan.rotation or []) if plan is not None else set()
        return self._rotations[side]

    def _reliever_designations(self, side):
        if side not in self._designated_relievers:
            roster_ids = [player.id for player in self.roster_players(side)]
            self._designated_relievers[side] = set(
                models.UsageCounter.objects.filter(
                    player_id__in=roster_ids, season=self.season, confined_to_relief=True
                ).values_list("player_id", flat=True)
            )
        return self._designated_relievers[side]

    def bench_options(self, side, position):
        """Every player who could take a batting-order slot, in bench order then by name, with why not."""
        used = used_ids(self.state, side) if self.state else set()
        bench = self.players(self.sheet_side(side)["bench"])
        others = sorted(
            (
                p
                for p in self.roster_players(side)
                if not plans.is_pitcher(p) and p.id not in {q.id for q in bench}
            ),
            key=lambda p: p.name,
        )
        return [
            Option(p, self.batter_problem(side, p, position))
            for p in bench + others
            if str(p.id) not in used
        ]

    # What the next plate appearance needs

    def need(self):
        """The first thing that must happen before the next plate appearance, or None."""
        if not self.fold.started or is_final(self.state):
            return None
        fielding = fielding_side(self.state)
        pid = current_pitcher_id(self.state)
        if pid is None:
            return Need(fielding, PITCHER_NEED, f"{side_label(self.game, fielding)} needs a pitcher: the mound is empty.")
        pitcher = self.player(pid)
        problem = self.pitcher_problem(fielding, pitcher, starting=self.is_starter(fielding, pitcher))
        if problem:
            return Need(fielding, PITCHER_NEED, f"{pitcher.name} must come out before the next batter. {problem}", player=pitcher)
        pending = self.state[fielding].get("pending") or []
        if pending:
            ids = [entry["id"] for entry in self.state[fielding]["lineup"]]
            player = self.player(pending[0])
            slot = ids.index(pending[0])
            return Need(
                fielding,
                POSITION_NEED,
                f"{player.name}, batting {ordinal(slot + 1)}, needs a fielding position before the next pitch. "
                "Give him one, or put in a defensive replacement for him.",
                slot=slot,
                player=player,
            )
        batting = batting_side(self.state)
        batter = self.player(current_batter_id(self.state))
        problem = self.batter_problem(batting, batter)
        if problem:
            slot = self.state[batting]["batter_index"]
            return Need(
                batting,
                BATTER_NEED,
                f"{batter.name} must be replaced in the {ordinal(slot + 1)} slot before he bats again. {problem}",
                slot=slot,
                player=batter,
            )
        return None

    def options_for(self, need):
        if need.kind == PITCHER_NEED:
            return self.pitcher_options(need.side)
        position = self.state[need.side]["lineup"][need.slot]["position"]
        options = self.bench_options(need.side, position)
        if need.kind == POSITION_NEED:
            # He can stay in at the position he holds, or give way to a defensive replacement.
            options = [Option(need.player, self.position_problem(need.player, position))] + options
        return options


def ordinal(n):
    return {1: "1st", 2: "2nd", 3: "3rd"}.get(n, f"{n}th")


# Changes the engine plays


def entered(game, player):
    """A player who enters the game gets a usage row for it, so roster moves see that he appeared."""
    models.UsageAppearance.objects.get_or_create(player=player, game=game)


def _seat_starting_pitcher(play, side, lineup, starter):
    """
    A pitcher in the order has to be the designated hitter. When the starter
    was filed at a field position, he keeps his batting slot and hits as the
    DH. The player who was the DH plays that position when he can. Otherwise
    the pinch-hitter list, then the bench, fills it and the old DH sits.
    If nobody can play it, the game is refused.
    """
    slot = next(
        (i for i, (player, position) in enumerate(lineup) if player.id == starter.id and position != DH),
        None,
    )
    if slot is None:
        return lineup
    field = lineup[slot][1]
    dh_slot = next(i for i, (_, position) in enumerate(lineup) if position == DH)
    dh_player = lineup[dh_slot][0]
    team = team_for(play.game, side)
    lineup = list(lineup)
    lineup[slot] = (starter, DH)
    if play.position_problem(dh_player, field) is None:
        lineup[dh_slot] = (dh_player, field)
        decision(
            play,
            side,
            f"{team.abbreviation} computer: {starter.name} is starting, so he hits as the designated hitter "
            f"and {dh_player.name} plays {field}.",
            {"need": "two_way", "starter": starter.id, "position": field, "chose": dh_player.id},
        )
        return lineup

    taken = {player.id for player, _ in lineup}
    bench = [p for p in play.players(play.sheet_side(side)["bench"]) if p.id not in taken]
    choice = _designated_choice(
        play, side, bench, lambda p: play.batter_problem(side, p, field), skip_ids=taken,
    )
    if choice.player is None:
        detail = skipped_text(choice.skipped)
        message = (
            f"{team.abbreviation}'s {starter.name} is starting and was filed at {field}. "
            f"He has to hit as the designated hitter, and nobody can play {field}."
        )
        if detail:
            message = f"{message} {detail}"
        raise GameRefused(message)
    lineup[dh_slot] = (choice.player, field)
    skipped = skipped_text(choice.skipped)
    text = (
        f"{team.abbreviation} computer: {starter.name} is starting, so he hits as the designated hitter. "
        f"{dh_player.name} cannot play {field}. {choice.player.name} plays {field}."
    )
    if skipped:
        text = f"{text} {skipped}"
    decision(
        play,
        side,
        text,
        {
            "need": "two_way",
            "starter": starter.id,
            "position": field,
            "replaced": dh_player.id,
            "chose": choice.player.id,
            "skipped": [[p.id, reason] for p, reason in choice.skipped],
        },
    )
    return lineup


def start(play, starters, lineups, user=None):
    """Set both sides' starters and lineups in the engine, before the first pitch."""
    for side in SIDES:
        lineups[side] = _seat_starting_pitcher(play, side, lineups[side], starters[side])
    fixture = build_fixture(play.game, starters, lineups, play.card)
    seed = play.seeds()
    state = engine_client.start(fixture, seed)
    play.append(
        Event.START,
        user=user,
        seed=seed,
        payload={
            "fixture": fixture,
            "starters": {side: starters[side].id for side in SIDES},
            "lineups": {
                side: [{"player": p.id, "position": position} for p, position in lineups[side]]
                for side in SIDES
            },
        },
        text=new_log_text(None, state),
    )
    play.state = state


def bring_in(play, side, player, *, user=None, computer=False):
    card = pitcher_card(player, play.card(player))
    replaced = play.state[side]["pitcher_slot"]
    seed = play.seeds()
    state = engine_client.bring_in_pitcher(play.state, card, seed)
    entered(play.game, player)
    play.append(
        Event.PITCHING_CHANGE,
        side=side,
        user=user,
        computer=computer,
        seed=seed,
        payload={"pitcher": player.id, "replaced": int(replaced) if replaced else None, "card": card},
        text=f"{side_label(play.game, side)}: {new_log_text(play.state, state)}",
    )
    play.state = state


def put_in_lineup(play, side, slot, player, *, role=None, base=None, user=None, computer=False):
    """
    Put a player in a batting-order slot at the position of the player he
    replaces. role is None for a forced replacement, or PINCH_HITTER,
    PINCH_RUNNER (for the runner on base) or DEFENSE.
    """
    replaced = play.state[side]["lineup"][slot]
    position = replaced["position"]
    card = batter_card(player, play.card(player), position)
    state = engine_client.substitute(play.state, side, slot, card, role=role)
    entered(play.game, player)
    payload = {"index": slot, "player": player.id, "replaced": int(replaced["id"]), "position": position, "card": card}
    if role is not None:
        payload["role"] = role
    if base is not None:
        payload["base"] = base
    play.append(
        Event.SUBSTITUTION,
        side=side,
        user=user,
        computer=computer,
        payload=payload,
        text=f"{side_label(play.game, side)}: {new_log_text(play.state, state)}",
    )
    play.state = state


def move_fielders(play, side, positions, *, user=None, computer=False):
    """New positions for the side's fielders: positions maps batting-order slots to positions."""
    lineup = play.state[side]["lineup"]
    changes = []
    for slot, position in sorted(positions.items()):
        player = play.player(lineup[slot]["id"])
        defense = play.card(player).sim_defense_rating(position)
        changes.append(
            {"index": slot, "player": player.id, "position": position, "defense": defense or {"rating": 0.0, "measured_at": position}}
        )
    engine_changes = [{key: c[key] for key in ("index", "position", "defense")} for c in changes]
    state = engine_client.set_positions(play.state, side, engine_changes)
    play.append(
        Event.POSITION_CHANGE,
        side=side,
        user=user,
        computer=computer,
        payload={"changes": engine_changes, "players": [c["player"] for c in changes]},
        text=f"{side_label(play.game, side)}: {new_log_text(play.state, state)}",
    )
    play.state = state


def decision(play, side, text, payload=None):
    play.append(Event.DECISION, side=side, computer=True, payload=payload or {}, text=text)


def skipped_text(skipped):
    return " ".join(f"Passed over {p.name}: {reason}" for p, reason in skipped)


# Settling between plate appearances


def settle(play):
    """
    After any change: the computer makes every move its seats need, the game
    pauses when a side has no legal player, resumes when one appears, and a
    finished game is closed. A need on a human seat waits for him.
    """
    while True:
        if play.fold.final or not play.fold.started:
            return
        if is_final(play.state):
            finish(play)
            return
        need = play.need()
        if play.fold.pause is not None:
            if not resume(play, need):
                return
            continue
        if need is None:
            if computer_pitching_change(play):
                continue
            return
        if need.kind == POSITION_NEED and play.fold.is_human(need.side):
            # A human can also rearrange his whole defense, so this waits for him and never pauses.
            return
        options = play.options_for(need)
        if need.kind == PITCHER_NEED and play.fold.is_human(need.side):
            # A rotation starter is not a choice for the manager, even when the pen is empty.
            options = play.relief_choices(need.side)
        legal = [o.player for o in options if o.legal]
        if not legal:
            pause(play, need, [o.player for o in options])
            return
        if play.fold.is_human(need.side):
            return
        computer_move(play, need, options)


def role_text(role, choice):
    """Why the computer took its reliever from the group it did."""
    wanted = computer_manager.ROLE_LABELS[role]
    situation = "a save situation, so the closer" if role == computer_manager.CLOSER else f"{wanted} relief"
    text = f"The situation calls for {situation}"
    if choice.group != role:
        text += f"; with no {wanted} arm available it goes to {computer_manager.ROLE_LABELS[choice.group]}"
    return text + "."


def bring_in_reliever(play, side, role, choice, text, payload):
    decision(
        play,
        side,
        f"{side_label(play.game, side)} computer: {text} {role_text(role, choice)} "
        f"It brings in {choice.player.name}. " + skipped_text(choice.skipped),
        dict(
            payload,
            role=role,
            group=choice.group,
            chose=choice.player.id,
            skipped=[[p.id, r] for p, r in choice.skipped],
        ),
    )
    bring_in(play, side, choice.player, computer=True)


def _mound_hook(play, side, pitcher):
    """The hook for whoever is on the mound. A reliever with none uses normal."""
    sheet = play.sheet_side(side)
    if play.is_starter(side, pitcher):
        return sheet.get("starter_hook", models.HalfPlan.NORMAL_HOOK)
    return computer_manager.hook_choice((sheet.get("reliever_hooks") or {}).get(str(pitcher.id)))


def _apply_hook(play, side, pitcher, hook, role, groups, problem):
    """
    Pull this pitcher for his hook. None when the hook leaves him in.
    True when a reliever came in. False when the hook wanted him out and nobody was available.
    """
    pid = current_pitcher_id(play.state)
    fatigue = play.state[side].get("fatigue", {}).get(pid, {})
    batting = batting_side(play.state)
    lead = play.state["score"][side] - play.state["score"][batting]
    runners = sum(1 for base in ("first", "second", "third") if play.state["bases"].get(base))
    reason = computer_manager.hook_reason(hook, fatigue, lead=lead, runners=runners)
    if reason is None:
        return None
    name = computer_manager.hook_name(hook)
    payload = {
        "need": "hook",
        "hook": name,
        "pitcher": pitcher.id,
        "fatigue": dict(fatigue),
        "lead": lead,
        "runners": runners,
    }
    if name == computer_manager.ADVANCED_HOOK:
        payload["advanced"] = computer_manager.advanced_settings(hook)
    text = f"Its {name} hook pulls {pitcher.name}: {reason}"
    choice = planned_reliever(play, side, computer_manager.reliever, role, groups, problem)
    if choice.player is None:
        stayed = any(
            e.kind == Event.DECISION and e.payload.get("need") == "hook" and e.payload.get("pitcher") == pitcher.id
            for e in play.events
        )
        if not stayed:
            decision(
                play,
                side,
                f"{side_label(play.game, side)} computer: {text} No reliever is available, so {pitcher.name} "
                f"stays in. {skipped_text(choice.skipped)}",
                dict(payload, role=role, chose=None, skipped=[[p.id, r] for p, r in choice.skipped]),
            )
        return False
    bring_in_reliever(play, side, role, choice, text, payload)
    return True


def _pull_at_fatigue_line(play, side, pitcher, role, groups, problem):
    """
    The engine's fatigue line, for the computer. A reliever comes in when one
    is available. With no one available he stays, and the plate appearances
    past the line carry the stay-in penalty. Returns whether a reliever entered.
    """
    pid = current_pitcher_id(play.state)
    fatigue = play.state[side].get("fatigue", {}).get(str(pid), {})
    if not pitcher_is_spent(fatigue):
        return False
    text = f"{pitcher.name} has reached his fatigue line."
    choice = planned_reliever(play, side, computer_manager.reliever, role, groups, problem)
    payload = {"need": "fatigue", "pitcher": pitcher.id, "fatigue": dict(fatigue)}
    if choice.player is None:
        stayed = any(
            e.kind == Event.DECISION and e.payload.get("need") == "fatigue" and e.payload.get("pitcher") == pitcher.id
            for e in play.events
        )
        if not stayed:
            decision(
                play,
                side,
                f"{side_label(play.game, side)} computer: {text} No reliever is available, so {pitcher.name} "
                f"stays in. {skipped_text(choice.skipped)}",
                dict(payload, role=role, chose=None, skipped=[[p.id, r] for p, r in choice.skipped]),
            )
        return False
    bring_in_reliever(play, side, role, choice, text, payload)
    return True


def computer_pitching_change(play):
    """
    A change the computer makes when nothing forces one: the pitcher's hook,
    the fatigue line, or a reliever giving way. Starters and relievers use the same hooks.
    At the start of a half inning, a reliever whose
    role no longer applies gives way to an available arm of the role that
    does. A multi-inning reliever finishes his own outing instead, until the
    closer is called. A single-inning reliever also comes out when his outing
    is over: 1.2 innings, including the start of the next half inning, and
    not two. Returns whether it made one.
    """
    side = fielding_side(play.state)
    pid = current_pitcher_id(play.state)
    if play.fold.is_human(side) or pid is None:
        return False
    pitcher = play.player(pid)
    role = play.bullpen_role()
    groups = play.bullpen_groups(side)

    def problem(p):
        return play.pitcher_problem(side, p)

    changed = _apply_hook(play, side, pitcher, _mound_hook(play, side, pitcher), role, groups, problem)
    if changed is not None:
        return changed
    if _pull_at_fatigue_line(play, side, pitcher, role, groups, problem):
        return True
    if play.is_starter(side, pitcher):
        return False

    current = play.group_of(side, pitcher)
    inning_unfinished = not play.at_half_inning_start()
    # An outing pull only while his own role still wants him, or mid-inning at 1.2.
    # A role change at the half inning is said as a role change, and a multi-inning arm may stay through it.
    pull = None
    if current == computer_manager.SIRP and (inning_unfinished or current == role):
        pull = computer_manager.sirp_pull_reason(play.outing_outs(pitcher), inning_unfinished)
    if pull is None and (current == role or inning_unfinished):
        return False
    if pull is None:
        outs_left = usage.check_pitcher(pitcher, play.game, reads=play.usage).remaining["game_outs"]
        if computer_manager.reliever_stays(current, role, outs_left):
            return False
        choice = planned_reliever(play, side, computer_manager.preferred_arm, role, groups, problem)
    else:
        choice = planned_reliever(play, side, computer_manager.reliever, role, groups, problem)
    if choice.player is None:
        return False
    if pull:
        text = f"{pitcher.name} comes out: {pull}"
        need = "outing"
    else:
        text = f"A new half inning: {pitcher.name}'s {computer_manager.ROLE_LABELS[current]} role no longer applies."
        need = "role"
    bring_in_reliever(play, side, role, choice, text, {"need": need, "pitcher": pitcher.id})
    return True


def _designation_ids(play, side, defense):
    """Player ids of the computer's pinch-hitter list, or its defensive-replacement list."""
    sheet = play.sheet_side(side)
    if defense:
        return list(sheet.get("defensive_replacements") or [])
    return computer_manager.pinch_hitters(
        sheet.get("vs"), sheet.get("pinch_vs_rhp") or [], sheet.get("pinch_vs_lhp") or []
    )


def _designated_choice(play, side, candidates, problem, *, defense=False, skip_ids=()):
    """The computer's replacement: its designated list, then these candidates. skip_ids are already used."""
    skip = set(skip_ids)
    designated = [
        player for player in play.players(_designation_ids(play, side, defense)) if player.id not in skip
    ]
    return computer_manager.designated_then_bench(designated, candidates, problem)


def planned_reliever(play, side, pick, role, groups, problem):
    """
    The computer's arm from pick (computer_manager.reliever or
    preferred_arm), passing over relievers who have thrown their planned
    bullpen innings while another arm is available.
    """
    plan = play.relief_plan(side)
    if plan.limits:
        choice = pick(role, groups, lambda p: problem(p) or plan.problem(p))
        if choice.player is not None:
            return choice
    return pick(role, groups, problem)


def computer_move(play, need, options):
    settings = computer_manager.manager_settings(play.sheet_side(need.side))
    if need.kind == PITCHER_NEED:
        legal = {o.player.id for o in options}
        groups = {
            group: [p for p in players if p.id in legal]
            for group, players in play.bullpen_groups(need.side).items()
        }
        role = play.bullpen_role()
        choice = planned_reliever(
            play, need.side, computer_manager.reliever, role, groups, lambda p: play.pitcher_problem(need.side, p)
        )
        bring_in_reliever(play, need.side, role, choice, need.reason, {"need": need.kind})
    elif need.kind == POSITION_NEED:
        position = play.state[need.side]["lineup"][need.slot]["position"]

        def problem(p):
            if p == need.player:
                return play.position_problem(p, position)
            return play.batter_problem(need.side, p, position)

        choice = _designated_choice(
            play, need.side, [o.player for o in options], problem,
            defense=True, skip_ids=used_ids(play.state, need.side),
        )
        stays = choice.player == need.player
        decision(
            play,
            need.side,
            f"{side_label(play.game, need.side)} computer: {need.reason} "
            + (f"He stays in at {position}." if stays else f"{choice.player.name} replaces him at {position}.")
            + (" " + skipped_text(choice.skipped) if choice.skipped else ""),
            {
                "need": need.kind,
                "chose": choice.player.id,
                "defense_rate": settings["defense_rate"],
                "skipped": [[p.id, r] for p, r in choice.skipped],
            },
        )
        if stays:
            move_fielders(play, need.side, {need.slot: position}, computer=True)
        else:
            put_in_lineup(play, need.side, need.slot, choice.player, role=DEFENSE, computer=True)
            pending = play.state[need.side].get("pending") or []
            if str(choice.player.id) in pending:
                move_fielders(play, need.side, {need.slot: position}, computer=True)
    else:
        position = play.state[need.side]["lineup"][need.slot]["position"]
        choice = _designated_choice(
            play,
            need.side,
            [o.player for o in options],
            lambda p: play.batter_problem(need.side, p, position),
            skip_ids=used_ids(play.state, need.side),
        )
        decision(
            play,
            need.side,
            f"{side_label(play.game, need.side)} computer: {need.reason} {choice.player.name} takes his place. "
            + skipped_text(choice.skipped),
            {
                "need": need.kind,
                "chose": choice.player.id,
                "pinch_rate": settings["pinch_rate"],
                "skipped": [[p.id, r] for p, r in choice.skipped],
            },
        )
        put_in_lineup(play, need.side, need.slot, choice.player, computer=True)


def pause(play, need, candidates):
    team = team_for(play.game, need.side)
    reason = f"{team.abbreviation} has no legal {'pitcher' if need.kind == PITCHER_NEED else 'replacement'}. {need.reason}"
    paused = None
    if need.kind == PITCHER_NEED:
        paused = usage.pause_if_no_legal_pitcher(play.game, team, candidates)
    if paused is None:
        paused, _ = models.UsagePause.objects.get_or_create(
            game=play.game, team=team, resolved_at=None, defaults={"reason": reason}
        )
    play.append(
        Event.PAUSE,
        side=need.side,
        computer=True,
        payload={"pause": paused.id, "kind": need.kind, "reason": reason},
        text=f"Paused for the commissioner: {reason} A roster move or a usage override resumes it.",
    )


def resume(play, need):
    """Resume a paused game once the side it waits on has a legal player. Returns whether it resumed."""
    paused = models.UsagePause.objects.filter(pk=play.fold.pause["pause"]).first()
    if need is not None:
        legal = [o.player for o in play.options_for(need) if o.legal]
        if not legal:
            return False
    if paused is not None and paused.resolved_at is None:
        paused.resolved_at = timezone.now()
        paused.save(update_fields=["resolved_at", "last_modified"])
    play.append(Event.RESUME, side=play.fold.pause["side"], computer=True, text="Resumed: the side has a legal player again.")
    return True


def finish(play):
    score = play.state["score"]
    game = play.game
    game.road_score = score["away"]
    game.home_score = score["home"]
    game.save(update_fields=["road_score", "home_score", "last_modified"])
    play.append(
        Event.FINAL,
        computer=True,
        payload={"score": dict(score)},
        text=f"Final: {side_label(game, AWAY)} {score['away']}, {side_label(game, HOME)} {score['home']}.",
    )
    # An exhibition keeps its log and its score for the box score. It is not a season game,
    # and the usage rows that limited this game are not part of the season.
    if game.exhibition:
        models.UsageAppearance.objects.filter(game=game).delete()
        models.UsagePause.objects.filter(game=game).delete()
        models.UsageOverride.objects.filter(game=game).delete()
        return
    # The season's 6-ulmg lines and both clubs' records, summed again from the logs.
    season_record.record_final(play.log)


# Actions


def _begin(log, expected, seeds):
    log = models.GameLog.objects.select_for_update().select_related(
        "game__series__slot", "game__series__home_team", "game__series__road_team"
    ).get(pk=log.pk)
    play = Play(log, seeds)
    try:
        position = int(expected)
    except (TypeError, ValueError):
        raise GameRefused(STALE)
    if position != play.sequence:
        raise GameRefused(STALE)
    return play


def _require_seat(play, user, side=None):
    sides = [side] if side else SIDES
    if not any(play.fold.holds(user, s) for s in sides):
        if side:
            raise GameRefused(f"You don't hold the {side_label(play.game, side)} seat in this game.")
        raise GameRefused("You don't hold a seat in this game.")


def _require_in_progress(play):
    if play.fold.final:
        raise GameRefused("The game is final.")
    if not play.fold.started:
        raise GameRefused("The game has not started.")


def _sheet_starter_and_lineup(play, side):
    sheet = play.sheet_side(side)
    starter = play.player(sheet["starter"]) if sheet.get("starter") else None
    lineup = []
    for entry in sheet.get("lineup") or []:
        player_id = entry.get("player")
        lineup.append((play.player(player_id) if player_id is not None else None, entry["position"]))
    return starter, lineup


def _filed_card_problems(play, side):
    sheet = play.sheet_side(side)
    problems = []
    sirp_ids, mirp_ids = plans.sheet_relief_ids(sheet)
    pitchers = play.players(
        [sheet.get("starter"), sheet.get("closer"), *(sheet.get("closer_backups") or []), *sirp_ids, *mirp_ids]
    )
    hitters = play.players([e["player"] for e in sheet.get("lineup") or []] + list(sheet.get("bench", [])))
    for p in pitchers:
        problem = pitcher_card_problem(p, play.card(p))
        if problem:
            problems.append(problem)
    for p in hitters:
        problem = hitter_card_problem(p, play.card(p))
        if problem:
            problems.append(problem)
    return problems


def _opening_starter(play, side, human, planned):
    """The side's starter at the opening, with the computer's replacement for an illegal one."""
    team = team_for(play.game, side)
    problem = play.pitcher_problem(side, planned, starting=True)
    if problem is None:
        return planned, None
    if human:
        if play.game.exhibition:
            return None, f"{planned.name} cannot start. {problem}"
        return None, (
            f"Your planned starter {planned.name} cannot start: {problem} Spot-start another pitcher "
            f"for day {play.game.day} in your plan, then open the game."
        )
    plan = plans.find_plan(team, play.season, play.game.series.slot.half)
    rotation = play.players(plan.rotation if plan else [])
    choice = computer_manager.starter(planned, rotation, lambda p: play.pitcher_problem(side, p, starting=True))
    if choice.player is None:
        return None, f"{team.abbreviation} has no legal starter for day {play.game.day}. {skipped_text(choice.skipped)}"
    decision(
        play,
        side,
        f"{team.abbreviation} computer: {skipped_text(choice.skipped)} {choice.player.name} starts instead, "
        "the next legal pitcher in the rotation.",
        {"need": "starter", "chose": choice.player.id, "skipped": [[p.id, r] for p, r in choice.skipped]},
    )
    return choice.player, None


def _opening_charts(play, side):
    """{position: player ids} for spots with a depth chart, in the order the filed card would start them."""
    team = team_for(play.game, side)
    vs = play.sheet_side(side).get("vs")
    hand = lineup_depth.VS_LHP if vs == plans.LEFT else lineup_depth.VS_RHP
    pacer = depth_pacing.lineup_pacer(team, play.season, play.game.series.slot.half, hand)
    if not pacer:
        return {}
    plan = plans.find_plan(team, play.season, play.game.series.slot.half)
    entries = []
    if plan is not None:
        entries = plan.lineup_vs_lhp if vs == plans.LEFT else plan.lineup_vs_rhp
    card = {entry["position"]: entry["player"] for entry in entries or []}
    return {position: depth_pacing.chart_priority(pacer, card, position) for position in pacer.allotments}


def _opening_replacement(play, side, position, taken, charts):
    """
    The computer's replacement at an open spot. A depth chart is followed when
    one is filed. Otherwise the pinch-hitter list comes first, then the best
    glove on the roster. Someone already in the lineup is not seated again.
    """
    sheet = play.sheet_side(side)
    bench = [
        player
        for player in play.players(sheet.get("bench") or [])
        if player.id not in taken and not plans.is_pitcher(player)
    ]
    benched = {player.id for player in bench}
    others = [
        player
        for player in play.roster_players(side)
        if player.id not in taken and player.id not in benched and not plans.is_pitcher(player)
    ]
    others.sort(key=lambda player: player.name)
    candidates = bench + others
    by_id = {player.id: player for player in candidates}

    def defense(player_id, spot):
        player = by_id.get(player_id)
        if player is None:
            return None
        card = play.card(player)
        if card is None:
            return None
        return cards.slotted_runs(card.defense, cards.playing_primary(card, player), spot)

    chart = charts.get(position)
    order = depth_pacing.replacement_ids(
        position,
        chart=chart,
        candidates=[player.id for player in candidates],
        used=taken,
        defense=defense,
    )
    if chart is None:
        pinch = []
        seen = set()
        for player_id in _designation_ids(play, side, False):
            if player_id in by_id and player_id not in seen:
                pinch.append(player_id)
                seen.add(player_id)
        order = pinch + [player_id for player_id in order if player_id not in seen]
    ordered = [by_id[player_id] for player_id in order if player_id in by_id]
    return computer_manager.designated_then_bench(
        [], ordered, lambda player: play.batter_problem(side, player, position)
    )


def _opening_lineup(play, side, planned, starter):
    """
    The side's lineup at the opening. A planned batter who can't play, or a
    second copy of someone already in the lineup, gives way to the depth chart
    when that position has one, and otherwise to the pinch-hitter list and then
    the best glove on the roster.
    """
    team = team_for(play.game, side)
    lineup = []
    seated = set()
    taken = {player.id for player, _ in planned if player is not None} | {starter.id}
    charts = _opening_charts(play, side)
    problems = []
    for player, position in planned:
        if player is not None and player.id not in seated:
            problem = play.batter_problem(side, player)
            if problem is None:
                lineup.append((player, position))
                seated.add(player.id)
                continue
        elif player is not None:
            problem = f"{player.name} is already in the lineup."
        else:
            problem = "nobody is filed at this spot."
        choice = _opening_replacement(play, side, position, taken, charts)
        if choice.player is None:
            if player is None:
                problems.append(f"{team.abbreviation} has nobody who can play {position}.")
            else:
                problems.append(
                    f"{team.abbreviation}'s {player.name} cannot play ({problem}) "
                    f"and no one on the bench can replace him at {position}."
                )
            continue
        taken.add(choice.player.id)
        seated.add(choice.player.id)
        replaced = player.name if player is not None else "An open spot"
        decision(
            play,
            side,
            f"{team.abbreviation} computer: {replaced} cannot play. {problem} {choice.player.name} "
            f"takes his place at {position}. {skipped_text(choice.skipped)}",
            {
                "need": "lineup",
                "replaced": player.id if player is not None else None,
                "chose": choice.player.id,
                "skipped": [[skipped.id, reason] for skipped, reason in choice.skipped],
            },
        )
        lineup.append((choice.player, position))
    return lineup, problems


def _opening_from_post(play, side, chosen):
    """
    The starter and lineup an exhibition form posted for one side.

    chosen is {"starter": Player or None, "lineup": entries or None}, or
    None when the game opens from the plan. A posted lineup is checked the
    same way a change before the first pitch is. Returns starter, lineup
    pairs, errors, whether a starter was posted, and whether a lineup was.
    """
    planned_starter, planned_lineup = _sheet_starter_and_lineup(play, side)
    if not chosen:
        return planned_starter, planned_lineup, [], False, False
    errors = []
    lineup = planned_lineup
    posted_lineup = bool(chosen.get("lineup"))
    if posted_lineup:
        team = team_for(play.game, side)
        entries = chosen["lineup"]

        def roster_problem(player):
            if player.id not in play.roster(side):
                return f"{player.name} is not on {team.abbreviation}'s roster for this game."
            return None

        errors.extend(plans.lineup_errors(team, play.season, entries, team.abbreviation, roster_problem))
        if not errors:
            for entry in entries:
                problem = play.batter_problem(side, entry["player"], entry["position"])
                if problem:
                    errors.append(problem)
        if not errors:
            lineup = [
                (entry["player"], entry["position"])
                for entry in sorted(entries, key=lambda entry: entry["order"])
            ]
    explicit_starter = chosen.get("starter") is not None
    starter = chosen["starter"] if explicit_starter else planned_starter
    return starter, lineup, plans._unique_errors(errors), explicit_starter, posted_lineup


def open_game(game, user, seats, seeds=engine_client.new_seed, opening=None):
    """
    Open an unplayed game and start its log. seats are the sides the user
    takes; a side nobody holds is played by its team's computer. Both
    teams' plans for the day are frozen and copied into the log. opening,
    when an exhibition posts one, is {side: {"starter", "lineup"}} and
    replaces that side's plan for this game only. Raises GameRefused, with
    nothing saved, when the user may not open it this way, a filed player
    has no card, or a starter or lineup can't be set.
    """
    seats = tuple(side for side in SIDES if side in set(seats))
    if not seats:
        raise GameRefused("Pick a seat to play.")
    with transaction.atomic():
        game = (
            models.ScheduleGame.objects.select_for_update()
            .select_related("series__slot", "series__home_team", "series__road_team")
            .get(pk=game.pk)
        )
        if has_log(game):
            raise GameRefused("This game is already open.")
        if seats not in open_seat_choices(user, game):
            reasons = [r for r in (seat_refusal(user, game, side) for side in seats) if r]
            raise GameRefused(reasons or ["You can open only your team's next unplayed road game."])
        return start_log(game, user, seats, seeds, opening=opening)


def autoplayer_name(user):
    return user.username if user is not None else "the autoplay_season command"


def start_log(game, user, seats, seeds=engine_client.new_seed, autoplay=False, opening=None):
    """
    Start a game's log inside the caller's transaction, with the game row
    locked and the user's right to open it already checked. seats are the
    sides the user takes. With autoplay both seats go to the computer, and
    each seat event names who handed it over. opening is the exhibition
    form's starters and lineups. Raises GameRefused as open_game does.
    """
    frozen = plans.open_game(game)
    game.refresh_from_db()
    log = models.GameLog.objects.create(game=game)
    play = Play(log, seeds)
    play.game = game
    card_season = play.season - 1
    play.append(
        Event.OPEN,
        user=user,
        payload={
            "sheet": frozen,
            "card_season": card_season,
            "league_spd": models.Card.league_spd(card_season),
            "platoon": models.LeaguePlatoonLine.baselines(card_season),
            # Each club's own tries at second and third per time reaching first as the game opens,
            # regressed toward MLB's line at each base. A game played in one sitting keeps them.
            "club_steal_rates": club_steal_rates(game, play.season),
        },
        text=f"{game}: opened.",
    )
    for side in SIDES:
        if autoplay:
            play.append(
                Event.SEAT,
                side=side,
                computer=True,
                payload={"autoplay": True, "by": user.id if user is not None else None, "from": None},
                text=f"{side_label(game, side)} seat: the computer, autoplaying for {autoplayer_name(user)}.",
            )
            continue
        holder = user if side in seats else None
        play.append(
            Event.SEAT,
            side=side,
            user=holder,
            text=f"{side_label(game, side)} seat: {holder.username if holder else 'the computer'}.",
        )

    problems = []
    for side in SIDES:
        team = team_for(game, side)
        sheet = play.sheet_side(side)
        if not sheet.get("starter") or len(sheet.get("lineup") or []) != plans.LINEUP_SIZE:
            problems.append(f"{team.abbreviation} has no planned starter and lineup for day {game.day}.")
            continue
        problems += _filed_card_problems(play, side)
    if problems:
        raise GameRefused(problems)

    starters, lineups = {}, {}
    for side in SIDES:
        planned_starter, planned_lineup, posted_errors, explicit_starter, posted_lineup = _opening_from_post(
            play, side, (opening or {}).get(side)
        )
        if posted_errors:
            problems.extend(posted_errors)
            continue
        starter, problem = _opening_starter(play, side, side in seats or explicit_starter, planned_starter)
        if problem:
            problems.append(problem)
            continue
        starters[side] = starter
        if posted_lineup:
            lineups[side] = planned_lineup
        else:
            lineups[side], lineup_problems = _opening_lineup(play, side, planned_lineup, starter)
            problems += lineup_problems
    if problems:
        raise GameRefused(problems)

    start(play, starters, lineups, user=user)
    settle(play)
    play.save_state()
    return log


def change_lineup(log, user, side, entries, expected, seeds=engine_client.new_seed):
    """
    Before the first pitch, the side's holder may change his lineup for this
    game only, from the players on its roster for this game. entries are
    plans-style dicts of order, player and position.
    """
    with transaction.atomic():
        play = _begin(log, expected, seeds)
        _require_seat(play, user, side)
        _require_in_progress(play)
        if play.fold.first_pitch:
            raise GameRefused("The lineup can change only before the first pitch.")
        team = team_for(play.game, side)
        roster = play.roster(side)

        def roster_problem(player):
            if player.id not in roster:
                return f"{player.name} is not on {team.abbreviation}'s roster for this game."
            return None

        errors = plans.lineup_errors(team, play.season, entries, "Lineup", roster_problem)
        if not errors:
            for entry in entries:
                problem = play.batter_problem(side, entry["player"], entry["position"])
                if problem:
                    errors.append(problem)
        if errors:
            raise GameRefused(plans._unique_errors(errors))

        lineup = [(e["player"], e["position"]) for e in sorted(entries, key=lambda e: e["order"])]
        lineups = {
            s: [(play.player(e["player"]), e["position"]) for e in play.fold.lineups[s]] for s in SIDES
        }
        lineups[side] = lineup
        starters = {s: play.player(play.fold.starters[s]) for s in SIDES}
        play.append(
            Event.LINEUP,
            side=side,
            user=user,
            payload={"lineup": [{"player": p.id, "position": pos} for p, pos in lineup]},
            text=f"{team.abbreviation} changes its lineup: "
            + ", ".join(f"{p.name} {pos}" for p, pos in lineup) + ".",
        )
        start(play, starters, lineups, user=user)
        settle(play)
        _accept_lineup(play, user, side)
        play.save_state()


PROCEED = "Proceed with this lineup before the first pitch."


def lineup_pending(fold, user):
    """True when a seat this user holds has not accepted its lineup, and the first pitch has not been thrown."""
    if not fold.started or fold.first_pitch or fold.final:
        return False
    return any(side not in fold.lineup_ok for side in fold.user_sides(user))


def same_batting_order(current, entries):
    """True when entries are the same players and positions, in order, as current (player id, position) pairs."""
    posted = [(entry["player"].id, entry["position"]) for entry in sorted(entries, key=lambda entry: entry["order"])]
    return list(current) == posted


def _accept_lineup(play, user, side):
    if side in play.fold.lineup_ok:
        return
    team = team_for(play.game, side)
    play.append(
        Event.LINEUP_OK,
        side=side,
        user=user,
        text=f"{team.abbreviation} proceeds with this lineup.",
    )


def confirm_lineup(log, user, side, expected, seeds=engine_client.new_seed):
    """The side's holder accepts the lineup as it stands. The first pitch waits on this."""
    with transaction.atomic():
        play = _begin(log, expected, seeds)
        _require_seat(play, user, side)
        _require_in_progress(play)
        if play.fold.first_pitch:
            raise GameRefused("The lineup can change only before the first pitch.")
        _accept_lineup(play, user, side)
        play.save_state()


def confirm_lineups(log, user):
    """Accept every seat this user holds. Seats already accepted, and a game already under way, are left alone."""
    with transaction.atomic():
        log = models.GameLog.objects.select_for_update().get(pk=log.pk)
        play = Play(log)
        if not play.fold.started or play.fold.first_pitch or play.fold.final:
            return
        changed = False
        for side in play.fold.user_sides(user):
            if side in play.fold.lineup_ok:
                continue
            _accept_lineup(play, user, side)
            changed = True
        if changed:
            play.save_state()


def change_pitcher(log, user, side, player, expected, seeds=engine_client.new_seed):
    """A pitching change by the side's holder while his club is in the field. A removed pitcher can't re-enter."""
    with transaction.atomic():
        play = _begin(log, expected, seeds)
        _require_seat(play, user, side)
        _require_in_progress(play)
        if fielding_side(play.state) != side:
            raise GameRefused("You can change pitchers while your club is in the field.")
        need = play.need()
        if not play.fold.first_pitch and not (need and need.kind == PITCHER_NEED and need.side == side):
            raise GameRefused(
                "Before the first pitch, change starters by spot-starting another pitcher in your plan."
            )
        if str(player.id) in set(play.state[side]["unavailable"]):
            raise GameRefused(f"{player.name} has already come out of this game and cannot re-enter.")
        if str(player.id) == play.state[side]["pitcher_slot"]:
            raise GameRefused(f"{player.name} is already pitching.")
        if str(player.id) in used_ids(play.state, side):
            raise GameRefused(f"{player.name} is already in this game.")
        if not play.may_relieve(side, player):
            raise GameRefused(
                f"{player.name} is in the rotation, so he is not in the bullpen. "
                "Designate him a reliever to bring him in."
            )
        problem = play.pitcher_problem(side, player)
        if problem:
            raise GameRefused(problem)
        bring_in(play, side, player, user=user)
        settle(play)
        play.save_state()


def replace_batter(log, user, side, player, expected, seeds=engine_client.new_seed):
    """The side's holder replaces a batter who can't bat again, in his slot and at his position."""
    with transaction.atomic():
        play = _begin(log, expected, seeds)
        _require_seat(play, user, side)
        _require_in_progress(play)
        need = play.need()
        if need is None or need.kind != BATTER_NEED or need.side != side:
            raise GameRefused(
                "No batter of yours needs replacing. Use a pinch hitter, pinch runner or defensive replacement instead."
            )
        position = play.state[side]["lineup"][need.slot]["position"]
        if str(player.id) in used_ids(play.state, side):
            raise GameRefused(f"{player.name} has already been in this game.")
        problem = play.batter_problem(side, player, position)
        if problem:
            raise GameRefused(problem)
        put_in_lineup(play, side, need.slot, player, user=user)
        settle(play)
        play.save_state()


def _begin_substitution(log, user, side, expected, seeds, *, batting):
    """
    The checks every substitution shares: the side's holder, a game in
    progress and not paused, after the first pitch, with the side batting
    (pinch hitters and runners) or in the field (defense). In the field the
    only open need may be the side's own pending positions.
    """
    play = _begin(log, expected, seeds)
    _require_seat(play, user, side)
    _require_in_progress(play)
    if play.fold.pause is not None:
        raise GameRefused(f"The game is paused. {play.fold.pause['reason']}")
    if not play.fold.first_pitch:
        raise GameRefused("Before the first pitch, change your lineup for this game instead.")
    if batting and batting_side(play.state) != side:
        raise GameRefused("You can pinch hit and pinch run while your club bats.")
    if not batting and fielding_side(play.state) != side:
        raise GameRefused("You can make defensive changes while your club is in the field.")
    need = play.need()
    if need is not None and not (not batting and need.kind == POSITION_NEED and need.side == side):
        raise GameRefused(need.reason)
    return play


def _substitute_problem(play, side, player, position=None):
    """Why a player can't come off the bench into this game, or None."""
    if str(player.id) in set(play.state[side]["unavailable"]):
        return f"{player.name} has already come out of this game and cannot re-enter."
    if str(player.id) in used_ids(play.state, side):
        return f"{player.name} has already been in this game."
    return play.batter_problem(side, player, position)


def _cover_problem(play, players, positions):
    """Why these players cannot fill every field position, or None when an assignment exists."""
    eligible = {
        position: [player for player in players if play.position_problem(player, position) is None]
        for position in positions
    }
    match = {}

    def place(player, seen):
        for position in positions:
            if player not in eligible[position] or position in seen:
                continue
            seen.add(position)
            held = match.get(position)
            if held is None or place(held, seen):
                match[position] = player
                return True
        return False

    for player in players:
        place(player, set())
    if len(match) == len(positions):
        return None
    missing = [position for position in positions if not eligible[position]]
    if len(missing) == 1:
        return f"Nobody left can play {missing[0]}."
    if missing:
        return "Nobody left can play " + ", ".join(missing[:-1]) + f" or {missing[-1]}."
    return "The players left cannot cover every fielding position."


def fielding_hole_after(play, side, slot, incoming):
    """
    Why putting `incoming` in this batting-order slot would leave the club
    unable to field a legal defense, or None. The designated hitter is not
    a fielder. Bench players who can still enter count, because a later
    defensive replacement can fill a hole.
    """
    lineup = play.state[side]["lineup"]
    if lineup[slot]["position"] == DH:
        return None
    fielders = []
    for index, entry in enumerate(lineup):
        if entry["position"] == DH:
            continue
        fielders.append(incoming if index == slot else play.player(entry["id"]))
    bench = [
        option.player
        for option in play.bench_options(side, None)
        if option.legal and option.player.id != incoming.id
    ]
    positions = [entry["position"] for entry in lineup if entry["position"] != DH]
    return _cover_problem(play, fielders + bench, positions)


def pinch_hit_options(play, side):
    """Bench options for a pinch hitter, including a hole he would leave in the field."""
    slot = play.state[side]["batter_index"]
    options = []
    for option in play.bench_options(side, None):
        problem = option.problem or fielding_hole_after(play, side, slot, option.player)
        options.append(Option(option.player, problem))
    return options


def pinch_hit(log, user, side, player, expected, seeds=engine_client.new_seed):
    """The side's holder sends a pinch hitter up for the batter due up. He takes that batting-order slot."""
    with transaction.atomic():
        play = _begin_substitution(log, user, side, expected, seeds, batting=True)
        problem = _substitute_problem(play, side, player)
        if problem:
            raise GameRefused(problem)
        hole = fielding_hole_after(play, side, play.state[side]["batter_index"], player)
        if hole:
            raise GameRefused(hole)
        put_in_lineup(play, side, play.state[side]["batter_index"], player, role=PINCH_HITTER, user=user)
        settle(play)
        play.save_state()


def pinch_run(log, user, side, base, player, expected, seeds=engine_client.new_seed):
    """The side's holder sends a pinch runner in for the runner on base. He takes the runner's batting-order slot."""
    with transaction.atomic():
        play = _begin_substitution(log, user, side, expected, seeds, batting=True)
        runner = play.state["bases"].get(base) if base in BASES else None
        if runner is None:
            raise GameRefused(f"Nobody is on {base}.")
        problem = _substitute_problem(play, side, player)
        if problem:
            raise GameRefused(problem)
        slot = [entry["id"] for entry in play.state[side]["lineup"]].index(runner)
        hole = fielding_hole_after(play, side, slot, player)
        if hole:
            raise GameRefused(hole)
        put_in_lineup(play, side, slot, player, role=PINCH_RUNNER, base=base, user=user)
        settle(play)
        play.save_state()


def defensive_substitution(log, user, side, slot, player, expected, seeds=engine_client.new_seed):
    """While his club is in the field, the side's holder puts a bench player in at a slot and its position."""
    with transaction.atomic():
        play = _begin_substitution(log, user, side, expected, seeds, batting=False)
        if slot not in range(len(play.state[side]["lineup"])):
            raise GameRefused("Pick a batting-order slot.")
        pending = set(play.state[side].get("pending") or [])
        replaced = play.state[side]["lineup"][slot]
        inherited = replaced["position"]
        waiting = replaced["id"] in pending
        # A pending pinch hitter or runner has not been given a position yet, so
        # the replacement need not play the slot he inherited. He stays pending
        # until positions are set, unless he can play that inherited position.
        position = None if waiting else inherited
        problem = _substitute_problem(play, side, player, position)
        if problem:
            raise GameRefused(problem)
        put_in_lineup(play, side, slot, player, role=DEFENSE, user=user)
        if waiting and inherited != DH and play.position_problem(player, inherited) is None:
            move_fielders(play, side, {slot: inherited}, user=user)
        settle(play)
        play.save_state()


def position_errors(play, side, positions):
    """Why a new defensive alignment is illegal: positions maps every changed slot to its new position."""
    lineup = play.state[side]["lineup"]
    current = {slot: entry["position"] for slot, entry in enumerate(lineup)}
    errors = []
    for slot, position in positions.items():
        player = play.player(lineup[slot]["id"])
        if current[slot] == DH:
            errors.append(f"{player.name} is the designated hitter and cannot move into the field.")
        elif position not in FIELD_POSITIONS:
            errors.append(f"{player.name} cannot move to {position}: the designated hitter stays the designated hitter.")
        else:
            problem = play.position_problem(player, position)
            if problem:
                errors.append(problem)
    if errors:
        return errors
    after = {**current, **positions}
    for position in FIELD_POSITIONS:
        count = list(after.values()).count(position)
        if count > 1:
            errors.append(f"{position} is played twice.")
        elif count == 0:
            errors.append(f"Nobody plays {position}.")
    return errors


def set_positions(log, user, side, positions, expected, seeds=engine_client.new_seed):
    """
    While his club is in the field, the side's holder gives his players
    positions: positions maps batting-order slots (0-8) to positions. A slot
    whose position doesn't change is left alone, except a pinch hitter or
    runner waiting for a position, who is given the one he holds.
    """
    with transaction.atomic():
        play = _begin_substitution(log, user, side, expected, seeds, batting=False)
        lineup = play.state[side]["lineup"]
        pending = set(play.state[side].get("pending") or [])
        changes = {
            slot: position
            for slot, position in positions.items()
            if slot in range(len(lineup)) and (position != lineup[slot]["position"] or lineup[slot]["id"] in pending)
        }
        if not changes:
            raise GameRefused("Nothing changed.")
        errors = position_errors(play, side, changes)
        if errors:
            raise GameRefused(errors)
        move_fielders(play, side, changes, user=user)
        settle(play)
        play.save_state()


def make_roster_move(log, user, side, player_up, player_down, expected, seeds=engine_client.new_seed):
    """A #163 roster move during the game by the side's holder, when he may make that team's moves."""
    with transaction.atomic():
        play = _begin(log, expected, seeds)
        _require_seat(play, user, side)
        _require_in_progress(play)
        team = team_for(play.game, side)
        if not plans.can_edit(user, team):
            raise GameRefused(f"Only {team.abbreviation}'s owner and the commissioner can make its roster moves.")
        slot = play.game.series.slot
        try:
            move = roster_moves.make_move(team, player_up, player_down, season=slot.season, half=slot.half, user=user)
        except roster_moves.MoveError as error:
            raise GameRefused(str(error))
        play.forget_rosters()
        play.append(
            Event.ROSTER_MOVE,
            side=side,
            user=user,
            payload={"move": move.id, "up": player_up.id, "down": player_down.id},
            text=f"{team.abbreviation} calls up {player_up.name} and sends down {player_down.name}.",
        )
        settle(play)
        play.save_state()


def take_seat(log, user, side, expected, seeds=engine_client.new_seed):
    with transaction.atomic():
        play = _begin(log, expected, seeds)
        if play.fold.final:
            raise GameRefused("The game is final.")
        refusal = seat_refusal(user, play.game, side)
        if refusal:
            raise GameRefused(refusal)
        holder = play.fold.seats[side]
        if holder is not None:
            if holder == user.id:
                raise GameRefused(f"You already hold the {side_label(play.game, side)} seat.")
            raise GameRefused(f"Someone else holds the {side_label(play.game, side)} seat.")
        play.append(Event.SEAT, side=side, user=user, text=f"{side_label(play.game, side)} seat: {user.username}.")
        settle(play)
        play.save_state()


def leave_seat(log, user, side, expected, seeds=engine_client.new_seed):
    with transaction.atomic():
        play = _begin(log, expected, seeds)
        _require_seat(play, user, side)
        if play.fold.final:
            raise GameRefused("The game is final.")
        play.append(
            Event.SEAT,
            side=side,
            user=None,
            text=f"{side_label(play.game, side)} seat: {user.username} leaves it to the computer.",
        )
        settle(play)
        play.save_state()


def check_pause(log, user, expected, seeds=engine_client.new_seed):
    """Look again at a paused game: it resumes when the side now has a legal player."""
    with transaction.atomic():
        play = _begin(log, expected, seeds)
        _require_seat(play, user)
        settle(play)
        play.save_state()


def runner_ratings(play, state):
    runners = {}
    for base in ("first", "second", "third"):
        runner = state["bases"].get(base)
        if runner is None:
            continue
        card = play.card(play.player(runner))
        if card is not None:
            runners[base] = card.runner_rating(runner)
    return runners


def rolled_for_this_stay(events, runner_id, base):
    """
    Whether the log already holds a steal roll for this runner during his
    stay on `base`. The stay began after the last plate appearance that did
    not start with him there. A decision for him on that base since then is
    this stay's roll. A decision that does not name a base is his stay on first.
    """
    for event in reversed(events):
        if event.kind == Event.DECISION and event.payload.get("need") == "steal":
            decided = event.payload.get("base", "first")
            if str(event.payload.get("runner")) == str(runner_id) and decided == base:
                return True
        elif event.kind == Event.PLATE_APPEARANCE:
            before = (event.payload.get("before") or {}).get("bases") or {}
            if before.get(base) != str(runner_id):
                return False
    return False


def holding_first(bases):
    """True when the first baseman holds the runner: a runner on first and second open."""
    return bool(bases.get("first")) and not bases.get("second")


def live_hold(events, runner_id):
    """
    The hold the fielding manager chose for this runner during his stay on
    first, or None. The stay began after the last plate appearance that did
    not start with him there, as rolled_for_this_stay reads it.
    """
    for event in reversed(events):
        payload = event.payload or {}
        if event.kind == Event.CALL and payload.get("call") == HOLD_CALL:
            if str(payload.get("runner")) == str(runner_id):
                return payload.get("hold")
        elif event.kind == Event.PLATE_APPEARANCE:
            before = (payload.get("before") or {}).get("bases") or {}
            if before.get("first") != str(runner_id):
                return None
    return None


def current_hold(play):
    """
    How the fielding club plays the runner on first right now: the engine's
    hold, the runner, and who chose it, "manager" for a choice made in the
    game and "sheet" for the half plan's setting or the computer's read of
    the runner. With nobody to hold, the hold is the plain one and there is
    no runner.
    """
    bases = play.state["bases"]
    if not holding_first(bases):
        return {"hold": computer_manager.HOLD, "runner": None, "source": None}
    runner = play.player(bases["first"])
    chosen = live_hold(play.events, runner.id)
    if chosen is not None:
        return {"hold": chosen, "runner": runner, "source": "manager"}
    setting = play.sheet_side(fielding_side(play.state)).get("hold_runner")
    card = play.card(runner)
    attempt_rate = getattr(card, "steal_attempt_rate", None) if card is not None else None
    return {
        "hold": computer_manager.hold_for_runner(setting, attempt_rate),
        "runner": runner,
        "source": "sheet",
    }


def set_hold(log, user, hold, expected, seeds=engine_client.new_seed):
    """The fielding manager's hold on the runner at first, kept for the rest of that runner's stay there."""
    with transaction.atomic():
        play = _begin(log, expected, seeds)
        _require_seat(play, user)
        _require_in_progress(play)
        if play.fold.pause is not None:
            raise GameRefused(f"The game is paused. {play.fold.pause['reason']}")
        fielding = fielding_side(play.state)
        if not play.fold.holds(user, fielding):
            raise GameRefused(f"The hold on first is {side_label(play.game, fielding)}'s call to make.")
        if hold not in HOLD_LABELS:
            raise GameRefused(HOLD_WHY)
        if not holding_first(play.state["bases"]):
            raise GameRefused(NO_RUNNER_TO_HOLD)
        runner = play.player(play.state["bases"]["first"])
        label = side_label(play.game, fielding)
        text = {
            computer_manager.HOLD: f"{label} holds the runner on.",
            computer_manager.HOLD_TIGHT: f"{label} holds the runner tight.",
            computer_manager.PLAY_BEHIND: f"{label} plays behind the runner.",
        }[hold]
        play.append(
            Event.CALL,
            side=fielding,
            user=user,
            payload={"call": HOLD_CALL, "hold": hold, "runner": str(runner.id)},
            text=text,
        )
        settle(play)
        play.save_state()


def club_steal_rates(game, season):
    """Both clubs' own {second, third} steal rates from their season records, keyed by side."""
    records = {
        record.team_id: record
        for record in models.TeamSeasonRecord.objects.filter(
            season=season, team_id__in=[game.series.road_team_id, game.series.home_team_id]
        )
    }
    return {
        AWAY: cards.club_steal_rates(records.get(game.series.road_team_id)),
        HOME: cards.club_steal_rates(records.get(game.series.home_team_id)),
    }


def season_steal_attempt_rate(season):
    """
    Steal attempts per time reaching first in this season's 6-ulmg lines.
    When those lines have no times reaching first, cards.DEFAULT_SEASON_STEAL_ATTEMPT_RATE (0.25).
    """
    rows = models.PlayerStatSeason.objects.filter(
        season=season,
        classification=models.PlayerStatSeason.ULMG,
        is_career=False,
    ).values_list("hit_stats", flat=True)
    return cards.season_attempt_rate(rows)


def catcher_throwing(play):
    """The fielding catcher's shrunk caught-stealing rate, or None when his card-season line has no throwing numbers."""
    fielding = fielding_side(play.state)
    catcher_id = next(
        (entry["id"] for entry in play.state[fielding]["lineup"] if entry.get("position") == CATCHER),
        None,
    )
    if catcher_id is None:
        return None
    catcher = play.player(catcher_id)
    play.card(catcher)
    loaded, stats = cards.card_fielding(catcher, play.season - 1)
    if not loaded:
        stats = models.PlayerStatSeason.objects.filter(
            player=catcher,
            season=play.season - 1,
            classification="1-mlb",
            is_career=False,
        ).values_list("fielding_stats", flat=True).first()
    return cards.catcher_cs_rate(stats)


def pending_second_steal(play):
    """The stolen second that is still waiting on whether to try for third. A hold, or any later plate appearance, ends it."""
    for event in reversed(play.events):
        if event.kind == Event.CALL and (event.payload or {}).get("call") == HOLD_RUNNER:
            return None
        if event.kind != Event.PLATE_APPEARANCE:
            continue
        result = event.payload.get("result") or {}
        if not result.get("held_for_second_steal"):
            return None
        bases = (play.state or {}).get("bases") or {}
        if not bases.get("second") or bases.get("third"):
            return None
        return event
    return None


def decline_third(play, user):
    """The runner stays at second. The plate appearance has not started."""
    batting = batting_side(play.state)
    label = side_label(play.game, batting)
    play.append(
        Event.CALL,
        side=batting,
        user=user if play.fold.holds(user, batting) else None,
        payload={"call": HOLD_RUNNER},
        text=f"{label} holds him at second.",
    )


def _runner_only(result):
    return bool(result.get("baserunning_only") or result.get("held_for_second_steal"))


def continue_after_runner_play(play, *, user=None, computer=False):
    """The computer's next decision after a runner play, then the batter. A person is left to decide."""
    event = play.events[-1]
    if event.kind != Event.PLATE_APPEARANCE:
        return
    result = event.payload.get("result") or {}
    if not _runner_only(result):
        return
    batting = event.payload.get("batting") or batting_side(play.state)
    if play.fold.is_human(batting):
        return
    if (play.state or {}).get("status") == "final" or play.fold.pause is not None:
        return
    before = event.payload.get("before") or {}
    added = (result.get("change") or {}).get("outs_added") or 0
    if before.get("outs", 0) + added >= 3:
        return
    # A steal that paused for send-or-hold is still answered here, so that game can finish.
    if result.get("held_for_second_steal") and computer_second_steal(play, batting):
        play_plate_appearance(play, "steal", user=user, computer=computer)
        return
    # The same set, once more, on the bases the first set left. Then the batter.
    if _computer_may_send_later(play, event) and computer_steal(play, batting):
        play_plate_appearance(play, "steal", user=user, computer=computer)
        return
    play_plate_appearance(play, None, user=user, computer=computer)


def _computer_may_send_later(play, event):
    """
    The computer's own checked steal gets one later set. A person's steal is
    not answered here. A steal that paused for send-or-hold is not this path,
    and the later set is not followed by a third.
    """
    result = event.payload.get("result") or {}
    if not result.get("baserunning_only") or result.get("held_for_second_steal"):
        return False
    if not (event.payload.get("inputs") or {}).get("steal_targets"):
        return False
    if not _steal_call_was_computer(play, event):
        return False
    return _trailing_computer_steals(play) == 1


def _steal_call_was_computer(play, appearance):
    """The steal call played by this plate appearance, when the computer made it."""
    for event in reversed(play.events):
        if event.sequence >= appearance.sequence:
            continue
        if event.kind == Event.PLATE_APPEARANCE:
            return False
        if event.kind == Event.CALL and (event.payload or {}).get("call") == "steal":
            return bool(event.computer)
    return False


def _trailing_computer_steals(play):
    """How many computer checked steals sit at the end of the log, with no batter between them."""
    streak = 0
    for event in reversed(play.events):
        if event.kind != Event.PLATE_APPEARANCE:
            continue
        result = event.payload.get("result") or {}
        targets = (event.payload.get("inputs") or {}).get("steal_targets")
        if result.get("baserunning_only") and targets and _steal_call_was_computer(play, event):
            streak += 1
            continue
        break
    return streak


def _draw_runner(play, side, base, destination, rate, setting):
    """
    One draw at `rate`, the club's steal rate toward `destination`, for this runner's stay on `base`.
    Returns whether he is sent. A stay already decided is left alone.
    """
    runner_id = play.state["bases"].get(base)
    if not runner_id or rolled_for_this_stay(play.events, runner_id, base):
        return False
    runner = play.player(runner_id)
    seed = play.seeds()
    draw = random.Random(seed).random()
    called = computer_manager.calls_steal(rate, draw)
    label = side_label(play.game, side)
    play.append(
        Event.DECISION,
        side=side,
        computer=True,
        seed=seed,
        payload={
            "need": "steal",
            "runner": runner.id,
            "base": base,
            "to": destination,
            "rate": rate,
            "setting": setting,
            "draw": draw,
            "called": called,
        },
        text=f"{label} computer: {runner.name}, on {base} with a {rate:.3f} steal attempt rate ({setting}), "
        + ("is sent." if called else "holds."),
    )
    return called


def computer_steal(play, side):
    """
    The computer's steal set before the batter. Fewer than two outs. Each
    runner whose next base is open is drawn once per stay at his club's steal
    rate toward that base: a runner on second goes at THIRD_STEAL_SHARE of the
    rate from first. A trail runner is drawn only when the runner ahead was
    sent. The runner on third is held. Two sends are one call.
    Returns "steal" when anyone is sent.
    """
    state = play.state
    if state["outs"] >= 2:
        return None
    bases = state["bases"]
    settings = computer_manager.manager_settings(play.sheet_side(side))
    rate = settings["steal_attempt_rate"]
    setting = settings["steal_rate"]
    sent = []
    # The lead runner is drawn first. The trail hears whether that man is going.
    lead_sent = False
    if bases.get("second") and not bases.get("third"):
        third_rate = computer_manager.third_steal_attempt_rate(setting)
        lead_sent = _draw_runner(play, side, "second", "third", third_rate, setting)
        if lead_sent:
            sent.append("third")
    if bases.get("first") and (not bases.get("second") or lead_sent):
        if _draw_runner(play, side, "first", "second", rate, setting):
            sent.append("second")
    if not sent:
        return None
    label = side_label(play.game, side)
    play.append(
        Event.CALL,
        side=side,
        computer=True,
        payload={"call": "steal", "steal_targets": sent},
        text=f"{label} calls steal.",
    )
    return "steal"


def pending_steal_targets(play):
    """The bases named on the steal call that has not been played, or None when that call names none."""
    for event in reversed(play.events):
        if event.kind == Event.PLATE_APPEARANCE:
            return None
        if event.kind == Event.CALL and (event.payload or {}).get("call") == "steal":
            targets = event.payload.get("steal_targets")
            return list(targets) if targets else None
    return None


def computer_second_steal(play, side):
    """
    After a stolen second, the computer sends him to third at the club's rate
    toward third. A fresh draw, not the once-per-stay roll.
    Returns True when he is sent.
    """
    state = play.state
    if not state["bases"].get("second") or state["bases"].get("third"):
        return False
    runner = play.player(state["bases"]["second"])
    settings = computer_manager.manager_settings(play.sheet_side(side))
    setting = settings["steal_rate"]
    rate = computer_manager.third_steal_attempt_rate(setting)
    seed = play.seeds()
    draw = random.Random(seed).random()
    called = computer_manager.calls_steal(rate, draw)
    label = side_label(play.game, side)
    play.append(
        Event.DECISION,
        side=side,
        computer=True,
        seed=seed,
        payload={
            "need": "steal_third",
            "runner": runner.id,
            "rate": rate,
            "setting": setting,
            "draw": draw,
            "called": called,
        },
        text=f"{label} computer: {runner.name}, on second with a {rate:.3f} steal attempt rate ({setting}), "
        + ("is sent." if called else "holds."),
    )
    if not called:
        return False
    play.append(Event.CALL, side=side, computer=True, payload={"call": "steal"}, text=f"{label} calls steal.")
    return True


def answer_second_steal(play, user, call):
    """The batting manager's send-or-hold. Returns the call the engine should play. Raises GameRefused otherwise."""
    batting = batting_side(play.state)
    if not play.fold.holds(user, batting):
        raise GameRefused(SECOND_STEAL_THEIRS)
    if call not in (STEAL_THIRD, HOLD_RUNNER):
        raise GameRefused(SECOND_STEAL_WHY)
    label = side_label(play.game, batting)
    if call == STEAL_THIRD:
        play.append(
            Event.CALL,
            side=batting,
            user=user,
            payload={"call": STEAL_THIRD},
            text=f"{label} sends him to third.",
        )
        return "steal"
    play.append(
        Event.CALL,
        side=batting,
        user=user,
        payload={"call": HOLD_RUNNER},
        text=f"{label} holds him at second.",
    )
    return HOLD_RUNNER


def plate_appearance_inputs(play, call, steal_targets=None):
    """The batter, pitcher and everything the engine's step is given for the next plate appearance."""
    state = play.state
    batting, fielding = batting_side(state), fielding_side(state)
    batter = play.player(current_batter_id(state))
    pitcher = play.player(current_pitcher_id(state))
    rates = cards.plate_appearance_rates(
        play.card(batter), play.card(pitcher), batter.bats, pitcher.throws, play.platoon()
    )
    hitter_rates = dict(rates["hitter_rates"])
    if call == PITCH_AROUND:
        hitter_rates = pitch_around(hitter_rates)
    if call in OFFENSE_CALLS or call == "intentional_walk":
        engine_call = call
    elif call == HOLD_RUNNER or play.fold.is_human(batting):
        engine_call = NO_CALL
    else:
        engine_call = None
    inputs = {
        "call": engine_call,
        "pitch_around": call == PITCH_AROUND,
        "hitter_rates": hitter_rates,
        "pitcher_rates": dict(rates["pitcher_rates"]),
        "runners": runner_ratings(play, state),
        "league_spd": play.fold.league_spd,
        # Both clubs' rates. The engine does not read them yet. The steal is already
        # decided above, from the batting club's steal rate. Pinch-hitting, defensive
        # substitutions and extra bases are here for the engine to read next.
        "manager": {
            AWAY: computer_manager.manager_settings(play.sheet_side(AWAY)),
            HOME: computer_manager.manager_settings(play.sheet_side(HOME)),
        },
        # The engine pauses after a tried steal. The flag stays on the stored input.
        # The catcher's arm and the club's own steal rates move the success draw, not the printed card.
        # steal_targets is the computer's set. A bare steal leaves it empty and keeps the single-runner path.
        "hold_second_steal": True,
        "catcher_cs": catcher_throwing(play),
        "steal_targets": pending_steal_targets(play),
        # How the fielding club plays the runner on first. The engine reads it only while second is open.
        "hold_runner": current_hold(play)["hold"],
    }
    # The batting club's own rate at each base. A game opened before club rates sends the league rate.
    club = play.club_steal_rates(batting)
    if club is None:
        inputs["steal_attempt_rate"] = play.season_attempt_rate()
    else:
        inputs["second_steal_attempt_rate"] = club[cards.SECOND]
        inputs["third_steal_attempt_rate"] = club[cards.THIRD]
    if steal_targets:
        inputs["steal_targets"] = list(steal_targets)
    return batter, pitcher, inputs


def checked_steal_targets(bases, targets):
    """The destinations a manager checked. An empty set is never mind. A trail runner into an occupied base is refused."""
    chosen = []
    for target in targets or []:
        if target not in ("second", "third", "home"):
            raise GameRefused(f"{target} is not a base a runner can steal.")
        if target in chosen:
            raise GameRefused(f"{target.capitalize()} is listed twice.")
        chosen.append(target)
    if not chosen:
        return []
    if "home" in chosen and not bases.get("third"):
        raise GameRefused("A steal of home needs a runner on third.")
    if "third" in chosen:
        if not bases.get("second"):
            raise GameRefused("A steal of third needs a runner on second.")
        if bases.get("third") and "home" not in chosen:
            raise GameRefused("Third is occupied, and the runner there is not going.")
    if "second" in chosen:
        if not bases.get("first"):
            raise GameRefused("A steal of second needs a runner on first.")
        if bases.get("second") and "third" not in chosen:
            raise GameRefused("Second is occupied, and the runner there is not going.")
    return chosen


def step(log, user, expected, call=None, seeds=engine_client.new_seed, steal_targets=None):
    """
    Play one plate appearance. expected is the log position the page was
    showing; a duplicate or stale request plays nothing. The usage ledger
    counts the plate appearance in the same transaction as the log append.
    """
    call = call or None
    with transaction.atomic():
        play = _begin(log, expected, seeds)
        _require_seat(play, user)
        _require_in_progress(play)
        if play.fold.pause is not None:
            raise GameRefused(f"The game is paused. {play.fold.pause['reason']}")
        need = play.need()
        if need is not None:
            raise GameRefused(need.reason)
        if lineup_pending(play.fold, user):
            raise GameRefused(PROCEED)
        if pending_second_steal(play) is not None:
            _answer_pending_steal(play, user, call)
            settle(play)
            play.save_state()
            return
        chosen = None
        if steal_targets is not None:
            # Nobody checked is never mind: no engine call and no hold line.
            chosen = checked_steal_targets(play.state["bases"], steal_targets)
            if not chosen:
                return
            call = "steal"
        batting, fielding = batting_side(play.state), fielding_side(play.state)
        if call is not None:
            if call in OFFENSE_CALLS:
                caller = batting
            elif call in DEFENSE_CALLS:
                caller = fielding
            else:
                raise GameRefused(f"{call} is not a call.")
            if not play.fold.holds(user, caller):
                raise GameRefused(f"{CALL_LABELS[call]} is {side_label(play.game, caller)}'s call to make.")
            play.append(
                Event.CALL,
                side=caller,
                user=user,
                payload={"call": call},
                text=f"{side_label(play.game, caller)} calls {CALL_LABELS[call].lower()}.",
            )
        elif not play.fold.is_human(batting):
            call = computer_steal(play, batting)
        play_plate_appearance(play, call, user=user, steal_targets=chosen)
        settle(play)
        play.save_state()


def _answer_pending_steal(play, user, call):
    """Send him, hold him, or let the plate appearance start. The fielding manager cannot bat for this side."""
    batting = batting_side(play.state)
    fielding = fielding_side(play.state)
    if call in (STEAL_THIRD, "steal"):
        answer_second_steal(play, user, STEAL_THIRD)
        play_plate_appearance(play, "steal", user=user)
        return
    if call == HOLD_RUNNER:
        answer_second_steal(play, user, HOLD_RUNNER)
        return
    if call in (None, "bunt", "hit_and_run"):
        if not play.fold.holds(user, batting):
            raise GameRefused(SECOND_STEAL_THEIRS)
        decline_third(play, user)
        play_plate_appearance(play, call, user=user)
        return
    if call in DEFENSE_CALLS:
        if not play.fold.holds(user, fielding):
            raise GameRefused(f"{CALL_LABELS[call]} is {side_label(play.game, fielding)}'s call to make.")
        decline_third(play, user)
        play.append(
            Event.CALL,
            side=fielding,
            user=user,
            payload={"call": call},
            text=f"{side_label(play.game, fielding)} calls {CALL_LABELS[call].lower()}.",
        )
        play_plate_appearance(play, call, user=user)
        return
    if play.fold.holds(user, batting):
        raise GameRefused(SECOND_STEAL_WHY)
    raise GameRefused(SECOND_STEAL_THEIRS)


def play_plate_appearance(play, call, *, user=None, computer=False, steal_targets=None):
    """
    Play the next plate appearance through the engine and append it, with
    the usage ledger counted in the same transaction. The caller has checked
    that nothing is needed first and made any call. computer marks a plate
    appearance played by autoplay.
    """
    batting, fielding = batting_side(play.state), fielding_side(play.state)
    if not play.fold.first_pitch:
        for side in SIDES:
            for entry in play.state[side]["lineup"]:
                entered(play.game, play.player(entry["id"]))
            entered(play.game, play.player(play.state[side]["pitcher_slot"]))

    batter, pitcher, inputs = plate_appearance_inputs(play, call, steal_targets=steal_targets)
    seed = play.seeds()
    before = situation(play.state)
    stepped = engine_client.step(
        with_rates(play.state, inputs["hitter_rates"], inputs["pitcher_rates"]),
        seed,
        call=inputs["call"],
        runners=inputs["runners"],
        league_spd=inputs["league_spd"],
        manager=inputs.get("manager"),
        catcher_cs=inputs.get("catcher_cs"),
        steal_attempt_rate=inputs.get("steal_attempt_rate"),
        hold_second_steal=bool(inputs.get("hold_second_steal")),
        steal_targets=inputs.get("steal_targets"),
        hold_runner=inputs.get("hold_runner"),
        second_steal_attempt_rate=inputs.get("second_steal_attempt_rate"),
        third_steal_attempt_rate=inputs.get("third_steal_attempt_rate"),
    )
    result = stepped["result"]
    completed = result["batter_completed"]
    runner_only = _runner_only(result)
    outs = result["change"]["outs_added"]
    if not (runner_only and outs == 0):
        try:
            usage.record_plate_appearance(
                play.game,
                None if runner_only or not completed else batter,
                pitcher,
                at_bat=(not runner_only) and completed and result["outcome"] not in NOT_AT_BATS,
                outs=outs,
                pitches=len(result["pitches"]),
                pitcher_starting=play.is_starter(fielding, pitcher),
                single_inning_finish=play.single_inning_finish(fielding, pitcher),
            )
        except usage.UsageViolation as violation:
            raise GameRefused(violation.check.reason)
    play.append(
        Event.PLATE_APPEARANCE,
        side=batting,
        user=user,
        computer=computer,
        seed=seed,
        payload={
            "inputs": inputs,
            "batting": batting,
            "batter": batter.id,
            "pitcher": pitcher.id,
            "before": before,
            "result": result,
        },
        text=new_log_text(play.state, stepped["state"]),
    )
    play.state = stepped["state"]
    # The computer's own turn keeps going. A person's steal waits on the next step.
    continue_after_runner_play(play, user=user, computer=computer)


# Reading the game for its page


def dice_for(play, event):
    """The Strat-style card the plate appearance just played was read from, with the dice and who faced whom."""
    if event is None:
        return None
    read = dice_card.for_plate_appearance(event.payload["result"])
    if read is None:
        return None
    read["batter"] = play.player(event.payload["batter"])
    read["pitcher"] = play.player(event.payload["pitcher"])
    read["park"]["name"] = game_hud.park_corner(team_for(play.game, HOME))["name"]
    read["sequence"] = event.sequence
    read["text"] = game_field.split_log_text(event.text)[1]
    return read


MATCHUP_LABELS = [
    ("k", "Strikeout"),
    ("bb", "Walk"),
    ("hbp", "Hit by pitch"),
    ("single", "Single"),
    ("double", "Double"),
    ("triple", "Triple"),
    ("hr", "Home run"),
    ("bip_out", "Out in play"),
]


def matchup_odds(play):
    """(engine key, label, percent) for each outcome of the next normal plate appearance, with the platoon split rates."""
    _, _, inputs = plate_appearance_inputs(play, None)
    odds = engine_client.matchup(with_rates(play.state, inputs["hitter_rates"], inputs["pitcher_rates"]))
    return [(key, label, odds["probabilities"][key] * 100) for key, label in MATCHUP_LABELS]


def matchup(play):
    """The engine's outcome probabilities for the next normal plate appearance, with the platoon split rates."""
    return [(label, percent) for _key, label, percent in matchup_odds(play)]


def substitution_choices(play, user, need):
    """
    The substitution forms the page offers the user: pinch hitting and
    running while his club bats, defensive replacements and positions while
    it is in the field. Only after the first pitch, with no other need open.
    """
    state, fold = play.state, play.fold
    if not fold.first_pitch or fold.pause is not None:
        return {}
    batting, fielding = batting_side(state), fielding_side(state)
    choices = {}
    if need is None and fold.holds(user, batting):
        choices["pinch"] = {
            "side": batting,
            "batter": play.player(current_batter_id(state)),
            "runners": [
                (base, play.player(state["bases"][base])) for base in BASES if state["bases"].get(base)
            ],
            "options": play.bench_options(batting, None),
            "pinch_options": pinch_hit_options(play, batting),
        }
    if fold.holds(user, fielding) and (need is None or (need.kind == POSITION_NEED and need.side == fielding)):
        pending = set(state[fielding].get("pending") or [])
        choices["defense"] = {
            "side": fielding,
            "rows": [
                {
                    "slot": slot,
                    "order": slot + 1,
                    "player": play.player(entry["id"]),
                    "position": entry["position"],
                    "pending": entry["id"] in pending,
                }
                for slot, entry in enumerate(state[fielding]["lineup"])
            ],
            "positions": FIELD_POSITIONS,
            "options": play.bench_options(fielding, None),
        }
    return choices


def plate_appearances_left_label(player, season, reads=None):
    """How many plate appearances he has left this season, for a lineup list. Blank when he has no cap."""
    left = usage.usage_summary(player, season, reads=reads)["plate_appearances_left"]
    if left is None:
        return ""
    if left == 0:
        return "no PA left"
    return f"{left} PA left"


def lineup_form(season, roster_ids, rows, reads=None):
    """The nine-slot lineup editor: hitter choices and the current rows, each with plate appearances left."""
    labels = {}
    hitters = []
    for player in plans.lineup_hitters(roster_ids, season):
        label = plate_appearances_left_label(player, season, reads)
        labels[player.id] = label
        hitters.append({"id": player.id, "name": player.name, "pa_left": label})
    missing = [row["player_id"] for row in rows if row["player_id"] not in labels]
    if missing:
        for player in models.Player.objects.filter(id__in=missing).order_by("name"):
            label = plate_appearances_left_label(player, season, reads)
            labels[player.id] = label
            hitters.append({"id": player.id, "name": player.name, "pa_left": label})
    return {
        "rows": [{**row, "pa_left": labels.get(row["player_id"], "")} for row in rows],
        "hitters": hitters,
        "positions": list(plans.LINEUP_POSITIONS),
    }


def _lineup_rows(play, side):
    """The side's current lineup in batting order, for the pregame lineup form."""
    return [
        {"order": i + 1, "player_id": int(entry["id"]), "position": entry["position"]}
        for i, entry in enumerate(play.state[side]["lineup"])
    ]


def page(log, user, confirm=None):
    """Everything the game page shows: the situation, both cards, the odds, usage, choices and the play-by-play."""
    play = Play(log)
    game, state, fold = play.game, play.state, play.fold
    context = {
        "game": game,
        "log": log,
        "expected": play.sequence,
        "final": fold.final,
        "paused": fold.pause,
        "user_sides": fold.user_sides(user),
        "events": [e for e in reversed(play.events) if e.text],
        "box": box_score.box_score(log, season=False if game.exhibition else None),
    }
    users = models.User.objects.in_bulk([uid for uid in fold.seats.values() if uid])
    context["seats"] = [
        {
            "side": side,
            "team": team_for(game, side),
            "holder": users.get(fold.seats[side]),
            "mine": fold.holds(user, side),
            "can_take": not fold.final
            and fold.seats[side] is None
            and seat_refusal(user, game, side) is None,
        }
        for side in SIDES
    ]
    if state is None:
        return context

    batting, fielding = batting_side(state), fielding_side(state)
    pitcher_id = current_pitcher_id(state)
    pitcher = play.player(pitcher_id) if pitcher_id else None
    need = None if fold.final else play.need()
    teams = {AWAY: team_for(game, AWAY), HOME: team_for(game, HOME)}
    can_step = (
        not fold.final
        and bool(context["user_sides"])
        and need is None
        and fold.pause is None
        and not lineup_pending(fold, user)
    )
    odds = [] if fold.final or need is not None or pitcher is None else matchup_odds(play)
    choices = {} if fold.final else substitution_choices(play, user, need)
    pitcher_options = None
    if not fold.final and fold.holds(user, fielding) and (fold.first_pitch or (need and need.kind == PITCHER_NEED)):
        pitcher_options = play.relief_choices(fielding)
    recent = game_field.recent_plate_appearance(play.events, Event.PLATE_APPEARANCE)
    last_play = game_field.last_play(play, recent) if recent is not None else None
    during = game_hud.during_plate_appearance(play, recent, teams, user) if recent is not None else None
    if last_play is not None and during is not None:
        last_play["situation"] = during["situation"]
    context.update(
        {
            "inning": state["inning"],
            "half": "Top" if state["half"] == "top" else "Bottom",
            "outs": state["outs"],
            "score": state["score"],
            "away_team": teams[AWAY],
            "home_team": teams[HOME],
            "batting_team": teams[batting],
            "fielding_team": teams[fielding],
            "need": need,
            "first_pitch": fold.first_pitch,
            "can_step": can_step,
            "scoreboard": game_hud.scoreboard(play, context["box"], teams),
            "order": game_hud.batting_order(play, user, teams),
            "batter": game_hud.batter_card(play, context["box"], teams, odds if fold.holds(user, batting) else []),
            "pitcher": game_hud.pitcher_card(play, context["box"], teams, [] if fold.holds(user, batting) else odds),
            "controls": game_hud.controls(play, user, need, can_step, teams),
            "confirmation": game_hud.second_steal_prompt(play, user)
            or (game_hud.confirmation(play, user, confirm) if confirm else None),
            "field": game_hud.field(play, teams),
            "recent_plays": game_hud.recent_plays(play.events, Event.PLATE_APPEARANCE),
            "last_play": last_play,
            "dice": dice_for(play, recent),
            "during": during,
            "panel": game_hud.panel(play, user, need, choices, pitcher_options, teams),
            "coach": game_hud.pitching_coach_line(play, user, need),
        }
    )
    if choices.get("defense"):
        context["defense"] = choices["defense"]

    context["pregame"] = []
    if not fold.first_pitch:
        for side in context["user_sides"]:
            form = lineup_form(play.season, play.roster(side), _lineup_rows(play, side), reads=play.usage)
            context["pregame"].append({"side": side, "team": team_for(game, side), **form})

    return context


def seat_label(game, seats):
    """A seat choice named by its club, e.g. "ATL (away)", or "Both"."""
    if len(seats) > 1:
        return "Both"
    side = seats[0]
    return f"{side_label(game, side)} ({'away' if side == AWAY else 'home'})"


def exhibition_starters(team, game, planned):
    """Pitchers who can start an exhibition for this club: the filed starter, then the rotation, then the rest by name."""
    season = season_of(game)
    roster_ids = set(roster_moves.game_roster_ids(team, game))
    players = {
        player.id: player
        for player in models.Player.objects.filter(id__in=roster_ids)
        if plans.can_pitch(player)
    }
    plan = plans.find_plan(team, season, game.series.slot.half)
    ordered_ids = []
    seen = set()
    if planned is not None and planned.id not in seen:
        ordered_ids.append(planned.id)
        seen.add(planned.id)
    for player_id in (plan.rotation or []) if plan is not None else []:
        if player_id not in seen:
            ordered_ids.append(player_id)
            seen.add(player_id)
    for player in sorted((p for pid, p in players.items() if pid not in seen), key=lambda p: p.name):
        ordered_ids.append(player.id)
    cards_by_id = {
        card.player_id: card
        for card in models.Card.objects.filter(player_id__in=list(players), season=season - 1)
    }
    legal = []
    for player_id in ordered_ids:
        player = players.get(player_id)
        if player is None:
            continue
        if pitcher_card_problem(player, cards_by_id.get(player_id)):
            continue
        check = usage.check_pitcher(player, game, starting=True)
        if not check.legal:
            continue
        legal.append(player)
    return legal


def pregame(game, user):
    """The page for a game nobody has opened: both sides' plans for the day, a lineup editor for each seat he may take, and those seats.

    An exhibition is set by the home club's manager: both clubs' starters and lineups, then he plays at home.
    """
    sheet = plans.game_sheet(game)
    season = season_of(game)
    sittable = {side for seats in open_seat_choices(user, game) for side in seats}
    editable = set(sittable)
    if game.exhibition and is_owner_of(user, game.series.home_team):
        editable.update(SIDES)
    sides = []
    for side in SIDES:
        team = team_for(game, side)
        team_sheet = sheet[SHEET_KEYS[side]]
        lineup = team_sheet["lineup"] or []
        editor = None
        starter_choices = None
        if side in editable and len(lineup) == plans.LINEUP_SIZE:
            editor = lineup_form(
                season,
                roster_moves.game_roster_ids(team, game),
                [
                    {"order": i + 1, "player_id": player.id, "position": position}
                    for i, (player, position) in enumerate(lineup)
                ],
            )
            if game.exhibition:
                starter_choices = exhibition_starters(team, game, team_sheet["starter"])
        sides.append(
            {
                "side": side,
                "team": team,
                "starter": team_sheet["starter"],
                "vs": team_sheet["vs"],
                "starter_choices": starter_choices,
                "lineup": lineup,
                "editor": editor,
                "prefix": f"{side}-",
                "plan_day_url": (
                    f"/teams/{team.abbreviation.lower()}/plan/{game.series.slot.half}/"
                    f"{season}/day/{game.day}/"
                ),
                "can_edit_plan": plans.can_edit(user, team) and not game.exhibition,
            }
        )
    return {
        "game": game,
        "log": None,
        "sides": sides,
        "seat_choices": [(",".join(seats), seat_label(game, seats)) for seats in open_seat_choices(user, game)],
    }
