# ABOUTME: Half plans: each team's rotation, lineup cards, bench, pinch hitters, defensive replacements and bullpen for one season half.
# ABOUTME: Auto-fills starters through the usage ledger, keeps manual edits apart, and freezes a game's sheet when it opens.

from collections import defaultdict

from django.db import transaction
from django.utils import timezone

from ulmg import cards, computer_manager, depth_pacing, league, models, reverse_splits, roster_moves, schedule, usage, utils

LINEUP_POSITIONS = ["C", "1B", "2B", "3B", "SS", "LF", "CF", "RF", "DH"]
LINEUP_SIZE = len(LINEUP_POSITIONS)
CATCHER = "C"

# A lineup card is chosen by the throwing hand of the opposing starter, or by
# the other hand when his engine card plays reverse (ulmg/reverse_splits.py).
LEFT = "L"
RIGHT = "R"
LINEUP_LABELS = {LEFT: "vs LHP", RIGHT: "vs RHP"}

SECOND_HALF_OPENS = "2h"
HALVES = (1, 2)


# save_bullpen keeps the starter MIRP when the caller does not pass one.
KEEP = object()


class PlanError(Exception):
    """A plan or day edit that breaks a rule. errors are messages; days are the days without a legal starter."""

    def __init__(self, errors, days=None):
        self.errors = list(errors)
        self.days = list(days or [])
        super().__init__(" ".join(self.errors))


# The half and who may edit


def is_open(half):
    """The first-half plan is open from the start of the season; the second opens at the trade break."""
    return half == 1 or league.season_half() == SECOND_HALF_OPENS


def current_half():
    return 2 if league.season_half() == SECOND_HALF_OPENS else 1


def visible_halves():
    """The halves on the schedule. The second stays off it until it is enabled."""
    if is_open(2):
        return (1, 2)
    return (1,)


def closed_message(half):
    return f"The half {half} plan opens after the trade break."


def can_edit(user, team):
    """The team's owner and the commissioner can edit a plan. Everyone can read one."""
    if not user.is_authenticated:
        return False
    if user.is_superuser:
        return True
    return utils.get_team_for_owner(utils.get_owner_for_user(user)) == team


# Lookups


def plan_for(team, season, half):
    """The team's plan for a half, created empty if it doesn't exist."""
    plan, _ = models.HalfPlan.objects.get_or_create(team=team, season=season, half=half)
    return plan


def find_plan(team, season, half):
    return models.HalfPlan.objects.filter(team=team, season=season, half=half).first()


def thirty_man(team):
    return models.Player.objects.filter(team=team, is_ulmg_mlb_roster=True).order_by("name")


def is_pitcher(player):
    """A pure pitcher. Pitchers do not hit."""
    return player.position == models.Player.PITCHER


def lineup_hitters(ids, season=None):
    """
    Hitters a lineup list offers, in name order. ids are already the roster
    for the list: the current 30-man, the home roster the half opened with,
    or one game's roster. A send-down who is still on the home roster is in
    those ids and stays available for home. A hitter on neither MLB nor AAA
    who has used some plate appearances and has some left stays in. A hitter
    on neither roster with nothing left stays out.
    """
    season = league.current_season() if season is None else season
    players = list(
        models.Player.objects.filter(id__in=ids).exclude(position=models.Player.PITCHER).order_by("name")
    )
    off_both = [
        player.id
        for player in players
        if not player.is_ulmg_mlb_roster and not player.is_ulmg_aaa_roster
    ]
    still_playing = usage.ids_with_plate_appearances_left(off_both, season) if off_both else set()
    return [
        player
        for player in players
        if player.is_ulmg_mlb_roster or player.is_ulmg_aaa_roster or player.id in still_playing
    ]


def can_pitch(player):
    """A pitcher or a two-way player."""
    return models.Player.PITCHER in (player.position or "").split("-")


def half_games(team, season, half):
    """The team's games in a half, home and road, as {day: game}."""
    return {
        game.day: game
        for game in schedule.team_games(team, season)
        if game.series.slot.half == half
    }


def is_locked(game):
    """A game that has opened or been played. Its plan day can no longer change."""
    return game.opened_at is not None or game.is_played


def card_for(player, season):
    """The engine card a ULMG season plays with: the previous MLB season's."""
    return models.Card.objects.filter(player=player, season=season - 1).first()


def lineup_hand(starter, card):
    """
    The lineup card a team plays against this opposing starter: the one for his
    arm, or the other arm's when his engine card plays reverse. No starter, or
    an arm that isn't L, gets the vs RHP card.
    """
    if starter is None:
        return RIGHT
    arm = LEFT if starter.throws == LEFT else RIGHT
    if reverse_splits.plays_reverse(card, starter.throws):
        return RIGHT if arm == LEFT else LEFT
    return arm


def _players_by_id(ids):
    ids = {i for i in ids if i is not None}
    return models.Player.objects.in_bulk(ids)


def _ordered_players(ids):
    players = _players_by_id(ids)
    return [players[i] for i in ids if i in players]


# Validation


def _unique_errors(errors):
    return list(dict.fromkeys(errors))


def _roster_error(player, team, roster_ids):
    if player.id not in roster_ids:
        return f"{player.name} is not on {team.abbreviation}'s 30-man."
    return None


def lineup_errors(team, season, entries, label, roster_problem):
    """
    Rule errors for one lineup. entries are dicts of order (1-9), player (a
    Player) and position. Nine batters, each order and each position once,
    no pitchers, only the 30-man, a lefty kept off 2B, 3B, SS and C, and a
    player filed only where his card qualifies him.
    roster_problem(player) says why a player isn't on the roster the lineup
    is for, or returns None.
    """
    errors = []
    if len(entries) != LINEUP_SIZE:
        errors.append(f"{label}: a lineup needs nine batters; this one has {len(entries)}.")

    orders = [entry["order"] for entry in entries]
    for order in sorted(set(orders)):
        if order not in range(1, LINEUP_SIZE + 1):
            errors.append(f"{label}: batting order {order} is not 1 through 9.")
        elif orders.count(order) > 1:
            errors.append(f"{label}: Batting order {order} is used twice.")

    positions = [entry["position"] for entry in entries]
    for position in sorted(set(positions)):
        if position not in LINEUP_POSITIONS:
            errors.append(f"{label}: {position} is not a lineup position.")
        elif positions.count(position) > 1:
            errors.append(f"{label}: {position} is filed twice.")
    if len(entries) == LINEUP_SIZE:
        for position in LINEUP_POSITIONS:
            if position not in positions:
                errors.append(f"{label}: nobody is filed at {position}.")

    player_ids = [entry["player"].id for entry in entries]
    cards_by_player = {}
    if player_ids:
        cards_by_player = {
            card.player_id: card
            for card in models.Card.objects.filter(player_id__in=player_ids, season=season - 1)
        }
    cards.load_played_positions([entry["player"] for entry in entries], season - 1)

    seen = set()
    for entry in entries:
        player = entry["player"]
        if player.id in seen:
            errors.append(f"{label}: {player.name} is in the lineup twice.")
        seen.add(player.id)
        roster = roster_problem(player)
        if roster:
            errors.append(f"{label}: {roster}")
        if is_pitcher(player):
            errors.append(f"{label}: {player.name} is a pitcher; pitchers do not hit.")
        card = cards_by_player.get(player.id)
        reason = cards.cannot_play(
            player,
            entry["position"],
            card.defense if card is not None else None,
            cards.playing_primary(card, player),
            season,
        )
        if reason:
            errors.append(f"{label}: {reason}")
    return errors


# The keys of a plan's fill-ins, one for each lineup card.
FILL_VS_LHP = "vs_lhp"
FILL_VS_RHP = "vs_rhp"
FILL_LABELS = {FILL_VS_LHP: "Fill-ins vs LHP", FILL_VS_RHP: "Fill-ins vs RHP"}


def fill_errors(team, season, fills, cards_by_hand, roster_problem):
    """
    Rule errors for the fill-ins under the lineup cards. fills are
    {"vs_lhp" or "vs_rhp": {position: [Player]}} and cards_by_hand the
    lineup entries for each card. A fill-in is a hitter on the roster who
    can play the position and does not start on that card. He is down
    once at a spot.
    """
    errors = []
    for hand, by_position in (fills or {}).items():
        label = FILL_LABELS.get(hand)
        if label is None:
            errors.append(f"{hand} is not a lineup card.")
            continue
        starting = {entry["player"].id for entry in cards_by_hand.get(hand) or []}
        players = [player for group in by_position.values() for player in group]
        card_rows = {
            card.player_id: card
            for card in models.Card.objects.filter(player__in=players, season=season - 1)
        }
        cards.load_played_positions(players, season - 1)
        for position, group in by_position.items():
            if position not in LINEUP_POSITIONS:
                errors.append(f"{label}: {position} is not a lineup position.")
                continue
            seen = set()
            for player in group:
                if player.id in seen:
                    errors.append(f"{label}: {player.name} is down twice at {position}.")
                    continue
                seen.add(player.id)
                roster = roster_problem(player)
                if roster:
                    errors.append(f"{label}: {roster}")
                if is_pitcher(player):
                    errors.append(f"{label}: {player.name} is a pitcher; pitchers do not hit.")
                    continue
                if player.id in starting:
                    errors.append(f"{label}: {player.name} starts on this card, so he can't fill in at {position}.")
                    continue
                card = card_rows.get(player.id)
                reason = cards.cannot_play(
                    player,
                    position,
                    card.defense if card is not None else None,
                    cards.playing_primary(card, player),
                    season,
                )
                if reason:
                    errors.append(f"{label}: {reason}")
    return errors


def stored_fills(fills, dropped=()):
    """Fill-ins as stored: {hand: {position: [player ids]}}, leaving out dropped players and empty spots."""
    stored = {}
    for hand, by_position in (fills or {}).items():
        kept = {}
        for position, group in by_position.items():
            ids = [player.id for player in group if player.id not in dropped]
            if ids:
                kept[position] = ids
        if kept:
            stored[hand] = kept
    return stored


def stored_lineup(entries):
    """Lineup entries as stored: [{"player": id, "position": code}] in batting order."""
    return [
        {"player": entry["player"].id, "position": entry["position"]}
        for entry in sorted(entries, key=lambda e: e["order"])
    ]


def lineup_entries(stored):
    """A stored lineup back as entries with Player objects, for validation and forms."""
    players = _players_by_id(e["player"] for e in stored)
    return [
        {"order": i + 1, "player": players[e["player"]], "position": e["position"]}
        for i, e in enumerate(stored)
        if e["player"] in players
    ]


def _call_up_card_errors(team, season, half, rosters, cards):
    """
    A call-up can be planned into road games only, and the lineup cards
    cover every home day that hasn't opened, so a call-up can't be on a card
    while one is left. He goes on one road day's lineup, from the schedule.
    """
    call_ups = rosters.road - rosters.home
    carded = [(label, entry["player"]) for label, entries in cards for entry in entries]
    if not any(player.id in call_ups for _, player in carded):
        return []
    home_left = any(
        game.series.home_team_id == team.id and not is_locked(game)
        for game in half_games(team, season, half).values()
    )
    if not home_left:
        return []
    return [
        f"{label}: {player.name} is a call-up and can be planned into road games only; "
        "the lineup cards also cover home days. Set remaining away lineups, or open that road day on the schedule."
        for label, player in carded
        if player.id in call_ups
    ]


def rotation_errors(team, rotation, roster_ids):
    """Rule errors for a rotation: at least one starter, each a 30-man pitcher, each once."""
    errors = []
    if not rotation:
        errors.append("The rotation needs at least one starter.")
    for player in rotation:
        errors.append(_roster_error(player, team, roster_ids))
        if not can_pitch(player):
            errors.append(f"{player.name} is not a pitcher and cannot be in the rotation.")
        if rotation.count(player) > 1:
            errors.append(f"{player.name} is in the rotation twice.")
    return _unique_errors([e for e in errors if e])


def _other_half(half):
    return 2 if half == 1 else 1


def other_half_mirp_reason(player):
    """Why he cannot be named: he is already the other half's MIRP."""
    return (
        f"{player.name} is already the MIRP in the other half, "
        "so he cannot be this half's MIRP."
    )


def starter_mirp_errors(plan, player, roster_ids):
    """
    Rule errors for naming one pure starter as this half's MIRP.
    None clears the slot. A second man is refused until the current one is cleared.
    The same player cannot be the MIRP in the other half, on any team.
    """
    if player is None:
        return []
    errors = [_roster_error(player, plan.team, roster_ids)]
    if not can_pitch(player):
        errors.append(f"{player.name} is not a pitcher and cannot be the MIRP.")
    current = plan.starter_mirp if plan.pk and plan.starter_mirp_id else None
    if current is not None and current.id != player.id:
        errors.append(f"{current.name} is already the MIRP. Clear him before naming another.")
    reason = usage.pure_starter_reason(player, plan.season - 1)
    if reason:
        errors.append(reason)
    other = _other_half(plan.half)
    if models.HalfPlan.objects.filter(
        season=plan.season, half=other, starter_mirp_id=player.id
    ).exists():
        errors.append(other_half_mirp_reason(player))
    return _unique_errors([error for error in errors if error])


def starter_mirp_choices(season, half, pitchers, selected_id):
    """
    Pure starters the bullpen page can name, and the sentences for pure starters
    it cannot name because they are already the other half's MIRP.
    """
    pure = usage.pure_starter_ids(pitchers, season - 1)
    taken = usage.starter_mirp_ids(season, _other_half(half))
    choices = []
    notes = []
    for player in pitchers:
        if player.id in pure and player.id in taken and player.id != selected_id:
            notes.append(other_half_mirp_reason(player))
            continue
        if player.id in pure or player.id == selected_id:
            choices.append(player)
    return choices, notes


def relief_blocked_ids(pitchers, season, half=None, starter_mirp=None):
    """
    Ids of the pitchers the starter relief rule keeps out of the bullpen:
    starters with no relief appearance in the qualifying window, except
    the half's starter MIRP.
    """
    blocked = usage.starts_only_ids(pitchers, season - 1)
    if blocked and half is not None:
        blocked -= usage.starter_mirp_ids(season, half)
    if starter_mirp is not None:
        blocked.discard(starter_mirp.id)
    return blocked


def bullpen_errors(team, closer, sirp, mirp, roster_ids, *, season, half=None, starter_mirp=None):
    """
    Rule errors for the bullpen roles: 30-man pitchers, each in one role once.
    While the starter relief rule is on, a starter with no relief appearance
    in the qualifying window cannot be listed. The half's starter MIRP can.
    """
    errors = []
    bullpen = ([closer] if closer else []) + list(sirp) + list(mirp)
    blocked = relief_blocked_ids(bullpen, season, half, starter_mirp)
    for player in bullpen:
        errors.append(_roster_error(player, team, roster_ids))
        if not can_pitch(player):
            errors.append(f"{player.name} is not a pitcher and cannot be in the bullpen.")
        elif player.id in blocked:
            errors.append(
                f"{player.name} has not pitched in relief in the last {usage.QUALIFYING_YEARS} years, "
                "so he cannot be in the bullpen."
            )
        if bullpen.count(player) > 1:
            errors.append(f"{player.name} is in the bullpen twice.")
    return _unique_errors([e for e in errors if e])


# Ordered lists of hitters the computer uses before the bench. The label is the one in a rule error.
DESIGNATION_LISTS = (
    ("pinch_vs_rhp", "pinch-hitter list vs RHP"),
    ("pinch_vs_lhp", "pinch-hitter list vs LHP"),
    ("defensive_replacements", "defensive-replacement list"),
)


def _listed_errors(team, players, roster_ids, label):
    """Rule errors for an ordered list of 30-man non-pitchers, each once."""
    errors = []
    for player in players:
        errors.append(_roster_error(player, team, roster_ids))
        if is_pitcher(player):
            errors.append(f"The {label} is for non-pitchers; {player.name} is a pitcher.")
        if players.count(player) > 1:
            errors.append(f"{player.name} is on the {label} twice.")
    return _unique_errors([e for e in errors if e])


def bench_errors(team, bench, roster_ids):
    """Rule errors for the bench order: 30-man non-pitchers, each once."""
    return _listed_errors(team, bench, roster_ids, "bench")


def designation_errors(team, roster_ids, pinch_vs_rhp, pinch_vs_lhp, defensive_replacements):
    """Rule errors for the pinch-hitter lists and the defensive-replacement list."""
    lists = {
        "pinch_vs_rhp": pinch_vs_rhp,
        "pinch_vs_lhp": pinch_vs_lhp,
        "defensive_replacements": defensive_replacements,
    }
    errors = []
    for key, label in DESIGNATION_LISTS:
        errors += _listed_errors(team, lists[key], roster_ids, label)
    return _unique_errors(errors)


def plan_errors(
    team, season, half, *, rotation, closer, sirp, mirp, bench,
    pinch_vs_rhp, pinch_vs_lhp, defensive_replacements, lineup_vs_lhp, lineup_vs_rhp,
):
    """
    Every rule error in a plan's rotation, bullpen, bench, pinch-hitter
    lists, defensive replacements and lineup cards. They are checked against
    everyone the team can play in some game of the half; each game's own
    roster is applied day by day.
    """
    rosters = roster_moves.HalfRosters(team, season, half)
    roster_ids = rosters.all
    errors = []
    errors += rotation_errors(team, rotation, roster_ids)
    errors += bullpen_errors(team, closer, sirp, mirp, roster_ids, season=season, half=half)
    errors += bench_errors(team, bench, roster_ids)
    errors += designation_errors(
        team, roster_ids, pinch_vs_rhp, pinch_vs_lhp, defensive_replacements
    )

    def roster_problem(player):
        return _roster_error(player, team, roster_ids)

    errors += lineup_errors(team, season, lineup_vs_lhp, "Lineup vs LHP", roster_problem)
    errors += lineup_errors(team, season, lineup_vs_rhp, "Lineup vs RHP", roster_problem)
    errors += _call_up_card_errors(
        team, season, half, rosters, [("Lineup vs LHP", lineup_vs_lhp), ("Lineup vs RHP", lineup_vs_rhp)]
    )
    return _unique_errors([e for e in errors if e])


def _stored_fields(plan):
    """
    A saved plan's fields as Player objects, for re-checking it. A bullpen
    arm the starter relief rule now blocks is left out: the sim never
    brings him in, so he does not make the rest of the plan illegal.
    """
    closer = plan.closer
    sirp = _ordered_players(plan.sirp)
    mirp = _ordered_players(plan.mirp)
    blocked = relief_blocked_ids(([closer] if closer else []) + sirp + mirp, plan.season, plan.half)
    if closer is not None and closer.id in blocked:
        closer = None
    return {
        "rotation": _ordered_players(plan.rotation),
        "closer": closer,
        "sirp": [player for player in sirp if player.id not in blocked],
        "mirp": [player for player in mirp if player.id not in blocked],
        "bench": _ordered_players(plan.bench),
        "pinch_vs_rhp": _ordered_players(plan.pinch_vs_rhp),
        "pinch_vs_lhp": _ordered_players(plan.pinch_vs_lhp),
        "defensive_replacements": _ordered_players(plan.defensive_replacements),
        "lineup_vs_lhp": lineup_entries(plan.lineup_vs_lhp),
        "lineup_vs_rhp": lineup_entries(plan.lineup_vs_rhp),
    }


# Starters


def _day_rows(plan, games):
    """The plan's day rows for every game in its half, created where missing."""
    rows = {
        row.day: row
        for row in plan.days.select_related("auto_starter", "manual_starter")
    }
    missing = [models.HalfPlanDay(plan=plan, day=day) for day in games if day not in rows]
    if missing:
        models.HalfPlanDay.objects.bulk_create(missing)
        return _day_rows(plan, games)
    return rows


def _other_half_starts(plan):
    """Unplayed starts the team's other-half plan has, as {player id: [games]}."""
    starts = defaultdict(list)
    other = find_plan(plan.team, plan.season, 3 - plan.half)
    if other is None:
        return starts
    games = half_games(plan.team, plan.season, other.half)
    for row in other.days.select_related("auto_starter", "manual_starter"):
        game = games.get(row.day)
        if game is not None and row.starter is not None and not game.is_played:
            starts[row.starter.id].append(game)
    return starts


def _planned_starts(plan, games, rows, include):
    """Unplayed planned starts this season by pitcher id, from the other half and the rows include() picks."""
    starts = _other_half_starts(plan)
    for day, row in rows.items():
        game = games[day]
        if row.starter is not None and not game.is_played and include(game, row):
            starts[row.starter.id].append(game)
    return starts


def _out_of_starts(player, planned_games, reads):
    """True when starts made plus these unplayed planned starts already use his cap."""
    counter = reads.counter(player)
    return counter.starts + len(planned_games) >= counter.starts_cap


def _out_of_planned_starts(player, planned_games, reads, limits):
    """True when he has made, or is down for, every start the depth chart gives him."""
    limit = limits.get(player.id)
    if limit is None:
        return False
    return reads.counter(player).starts + len(planned_games) >= limit


def _home_game(team, game):
    """True when this team is at home. Other managers play those games, so they need a pitcher."""
    return game.series.home_team_id == team.id


def _auto_fill(plan, games, rows, rosters, reads):
    """
    Fill every unopened day without a manual starter from the rotation. The
    k-th game of the half goes to slot ((k - 1) mod N) + 1. A home day needs
    a pitcher, so a slot whose pitcher is out of starts tries the next legal
    arm. A road day whose pitcher is out of starts stays blank: he takes the
    first road days he is eligible for, and the rest of his road slots are
    left empty for a later call-up. A pitcher who has every start the depth
    chart gives him passes his turn to the next legal pitcher, home or road,
    since the manager meant those starts for someone else. A slot whose
    pitcher isn't rested inside
    the series, or isn't on that game's roster (a call-up at home, a
    sent-down pitcher on the road), goes to the next legal pitcher in order,
    and the cycle continues from him. A day the manager cleared
    (blank_starter) stays empty and still consumes its turn in the cycle.
    Returns the home days no one could start. A road day may stay empty.
    reads are the ledger reads for this refill; filling days writes nothing
    to the ledger.
    """
    rotation = _ordered_players(plan.rotation)
    reads.preload(rotation)
    rotation_ids = [p.id for p in rotation]
    limits = depth_pacing.start_limits(plan.team, plan.season)
    planned = _planned_starts(
        plan, games, rows, lambda game, row: is_locked(game) or row.manual_starter_id
    )

    unfilled = []
    pointer = 0
    for day in sorted(games):
        game, row = games[day], rows[day]
        if is_locked(game):
            if row.manual_starter_id is None and row.auto_starter_id in rotation_ids:
                pointer = rotation_ids.index(row.auto_starter_id) + 1
            else:
                pointer += 1
            continue
        if row.manual_starter_id:
            pointer += 1
            continue
        if row.blank_starter:
            pointer += 1
            if row.auto_starter_id is not None:
                row.auto_starter = None
                row.save(update_fields=["auto_starter", "last_modified"])
            continue

        chosen = None
        blank_for_cap = False
        home = _home_game(plan.team, game)
        for step in range(len(rotation)):
            index = (pointer + step) % len(rotation)
            candidate = rotation[index]
            if candidate.id not in rosters.for_game(game):
                continue
            if _out_of_planned_starts(candidate, planned[candidate.id], reads, limits):
                continue
            if _out_of_starts(candidate, planned[candidate.id], reads):
                # A road slot stays empty once his starts are used up. A home
                # game still needs an arm, so the next legal pitcher takes it.
                if step == 0 and not home:
                    blank_for_cap = True
                    break
                continue
            if usage.check_planned_start(candidate, game, planned[candidate.id], reads=reads).legal:
                chosen = candidate
                pointer = index + 1
                break
        if chosen is None:
            pointer += 1
            if home and not blank_for_cap:
                unfilled.append(day)
        else:
            planned[chosen.id].append(game)

        if row.auto_starter_id != (chosen.id if chosen else None):
            row.auto_starter = chosen
            row.save(update_fields=["auto_starter", "last_modified"])
    return unfilled


def _manual_start_problems(plan, games, rows, rosters, reads=None):
    """Rule errors for the unopened days' manual starters, against every other planned start."""
    planned = _planned_starts(plan, games, rows, lambda game, row: True)
    problems = []
    for day in sorted(rows):
        row, game = rows[day], games[day]
        starter = row.manual_starter
        if starter is None or is_locked(game):
            continue
        problem = _start_problem(starter, game, planned[starter.id], rosters, reads)
        if problem:
            problems.append(f"Day {day}: {problem}")
    return problems


def _start_problem(starter, game, planned_games, rosters, reads=None):
    roster = rosters.problem(starter, game)
    if roster:
        return roster
    if not can_pitch(starter):
        return f"{starter.name} is not a pitcher."
    others = [g for g in planned_games if g.id != game.id]
    check = usage.check_planned_start(starter, game, others, reads=reads)
    return None if check.legal else check.reason


def _refill_problems(plan, rosters):
    """Re-run auto-fill and check every day. Returns the errors and the days without a legal starter."""
    games = half_games(plan.team, plan.season, plan.half)
    rows = _day_rows(plan, games)
    # Nothing here writes to the usage ledger, so one read of it serves every day.
    reads = usage.LedgerReads(plan.season)
    # An empty rotation is a schedule nobody has pushed yet, not a hole in one.
    unfilled = _auto_fill(plan, games, rows, rosters, reads) if plan.rotation else []
    errors = _manual_start_problems(plan, games, rows, rosters, reads)
    if unfilled:
        days = ", ".join(str(d) for d in unfilled)
        errors.insert(
            0,
            f"No legal starter for home days {days}. Spot-start those days or make a roster move.",
        )
    return errors, unfilled


def _refill(plan, rosters):
    """Re-run auto-fill and check every day. Raises PlanError listing the days without a legal starter."""
    errors, unfilled = _refill_problems(plan, rosters)
    if errors:
        raise PlanError(errors, unfilled)


def _release_blanks(plan):
    """Let the next auto-fill put starters back on days the manager cleared."""
    games = half_games(plan.team, plan.season, plan.half)
    open_days = [day for day, game in games.items() if not is_locked(game)]
    if open_days:
        plan.days.filter(day__in=open_days, blank_starter=True).update(blank_starter=False)


def _resolved_ids(ids):
    """Players for these ids, in order. An id with no player is left out."""
    found = models.Player.objects.in_bulk(list(ids))
    return [found[player_id] for player_id in ids if player_id in found]


def _bullpen_ids(plan):
    """Player ids named in any bullpen role, including the starter MIRP."""
    ids = set(plan.sirp or []) | set(plan.mirp or []) | set(plan.closer_backups or [])
    if plan.closer_id:
        ids.add(plan.closer_id)
    if plan.starter_mirp_id:
        ids.add(plan.starter_mirp_id)
    return ids


def _designate(plan, previous_bullpen=()):
    """
    Set each plan pitcher's swingman designation for the current half: in
    the rotation or with a planned spot start, he starts and relieves; only
    in the bullpen, he is confined to relief. The starter MIRP counts as
    bullpen, so until he starts he is on the reliever table. A pitcher who
    left the bullpen and is not starting goes back to the rotation.
    previous_bullpen is the ids the plan held before this save. Returns
    warnings for any bullpen-only swingman whose spot start ends that confinement.
    """
    if plan.half != current_half():
        return []
    games = half_games(plan.team, plan.season, plan.half)
    spot_ids = {
        row.manual_starter_id
        for row in plan.days.filter(manual_starter__isnull=False)
        if row.day in games and not is_locked(games[row.day])
    }
    rotation_ids = set(plan.rotation)
    starting_ids = rotation_ids | spot_ids
    bullpen_ids = _bullpen_ids(plan)

    warnings = []
    for player in _players_by_id(starting_ids | bullpen_ids).values():
        if not can_pitch(player):
            continue
        designation = usage.ROTATION if player.id in starting_ids else usage.BULLPEN
        counter = usage.counter_for(player, plan.season)
        if (
            designation == usage.ROTATION
            and player.id not in rotation_ids
            and counter.confined_to_relief
            and counter.confined_innings_cap_outs is not None
        ):
            warnings.append(
                f"Planning a start for {player.name} ends his relief-only designation for {plan.season}."
            )
        usage.set_swingman_designation(player, plan.season, designation)
    left = set(previous_bullpen) - starting_ids - bullpen_ids
    if left:
        for player in _players_by_id(left).values():
            if can_pitch(player):
                usage.set_swingman_designation(player, plan.season, usage.ROTATION)
    return warnings


def reapply_designations(season):
    """
    Set every kept plan's swingman designations again, for a season whose
    usage counters were just reset. Returns the number of plans applied.
    """
    applied = 0
    for plan in models.HalfPlan.objects.filter(season=season).select_related("team"):
        _designate(plan)
        applied += 1
    return applied


# Saving


def _choice_errors(value, choices, label):
    allowed = [choice for choice, _ in choices]
    if value is not None and value not in allowed:
        return [f"The {label} must be {', '.join(allowed[:-1])} or {allowed[-1]}."]
    return []


def starter_hook_errors(starter_hook):
    return _choice_errors(starter_hook, models.HalfPlan.STARTER_HOOK_CHOICES, "starter hook")


def _player_id_key(key):
    """A player id as a string, or None when key is not a player id."""
    if isinstance(key, bool) or key is None:
        return None
    if isinstance(key, int):
        return str(key)
    if isinstance(key, str) and key.strip().isdigit():
        return str(int(key.strip()))
    return None


def _own_hook(value):
    """A pitcher's own hook. Blank, default and normal are a normal hook, which is not stored. A dict is advanced."""
    if isinstance(value, dict):
        return value
    if value in ("", None, "default", models.HalfPlan.NORMAL_HOOK):
        return None
    return value


def _hook_map_errors(hooks, pitcher_ids, kind):
    """
    Rule errors for one pitcher's hook map. None keeps the plan's map.
    kind is starter or reliever, which only changes the words in an error.
    A blank value, default, or normal is a normal hook. Every named pitcher
    has to be in pitcher_ids.
    """
    if hooks is None:
        return []
    if not isinstance(hooks, dict):
        return [f"{kind.capitalize()} hooks must name a hook for each {kind}."]
    place = "rotation" if kind == "starter" else "bullpen"
    allowed = {choice for choice, _ in models.HalfPlan.STARTER_HOOK_CHOICES}
    present = {str(player_id) for player_id in pitcher_ids}
    errors = []
    for key, value in hooks.items():
        value = _own_hook(value)
        if value is None:
            continue
        player_id = _player_id_key(key)
        if player_id is None or player_id not in present:
            errors.append(f"A {kind} hook must name a pitcher in the {place}.")
        if isinstance(value, dict):
            if computer_manager.advanced_settings(value) is None:
                errors.append(computer_manager.ADVANCED_HOOK_ERROR)
        elif value not in allowed:
            errors.append(f"The {kind} hook must be quick, normal or slow.")
    return _unique_errors(errors)


def starter_hooks_errors(starter_hooks, rotation_ids):
    """Rule errors for individual starter hooks. See _hook_map_errors."""
    return _hook_map_errors(starter_hooks, rotation_ids, "starter")


def reliever_hooks_errors(reliever_hooks, bullpen_ids):
    """Rule errors for individual reliever hooks. See _hook_map_errors."""
    return _hook_map_errors(reliever_hooks, bullpen_ids, "reliever")


def _kept_hook_map(current, pitcher_ids, posted):
    """
    Hooks to store for these pitchers. None keeps the current map and drops
    anyone no longer listed. A map replaces it. Normal is not stored. An
    advanced hook is stored as its three numbers.
    """
    allowed = {str(player_id) for player_id in pitcher_ids}
    if posted is None:
        return {str(key): value for key, value in (current or {}).items() if str(key) in allowed}
    kept = {}
    for key, value in posted.items():
        value = _own_hook(value)
        if value is None:
            continue
        player_id = _player_id_key(key)
        if player_id is None or player_id not in allowed:
            continue
        if isinstance(value, dict):
            cleaned = computer_manager.advanced_settings(value)
            if cleaned:
                kept[player_id] = cleaned
            continue
        kept[player_id] = value
    return kept


def _kept_starter_hooks(plan, rotation_ids, starter_hooks):
    """Individual starter hooks to store. See _kept_hook_map."""
    return _kept_hook_map(plan.starter_hooks, rotation_ids, starter_hooks)


def _kept_reliever_hooks(plan, bullpen_ids, reliever_hooks):
    """Individual reliever hooks to store. See _kept_hook_map."""
    return _kept_hook_map(getattr(plan, "reliever_hooks", None), bullpen_ids, reliever_hooks)


def _bullpen_hook_ids(closer, sirp, mirp):
    """Player ids in the bullpen, closer included."""
    ids = [player.id for player in list(sirp) + list(mirp) if player is not None]
    if closer is not None:
        ids.append(closer.id)
    return ids


def reliever_hooks_for(plan, pitcher_ids):
    """The filed reliever hooks for these pitchers. A pitcher with none uses a normal hook."""
    if plan is None:
        return {}
    allowed = {str(player_id) for player_id in pitcher_ids}
    choices = {choice for choice, _ in models.HalfPlan.STARTER_HOOK_CHOICES}
    kept = {}
    for key, value in (getattr(plan, "reliever_hooks", None) or {}).items():
        if str(key) not in allowed:
            continue
        cleaned = computer_manager.advanced_settings(value)
        if cleaned:
            kept[str(key)] = cleaned
        elif value in choices:
            kept[str(key)] = value
    return kept


def resolved_starter_hook(plan, starter):
    """The hook for the pitcher who starts. His own hook, or normal when he has none. An advanced hook is its three numbers."""
    if plan is None or starter is None:
        return models.HalfPlan.NORMAL_HOOK
    return computer_manager.hook_choice((plan.starter_hooks or {}).get(str(starter.id)))


def bullpen_logic_errors(bullpen_logic):
    return _choice_errors(bullpen_logic, models.HalfPlan.BULLPEN_LOGIC_CHOICES, "bullpen logic")


# The computer page's four rates, and the words an error uses for each.
MANAGER_RATES = (
    ("pinch_rate", "pinch-hitting rate"),
    ("defense_rate", "defensive-substitution rate"),
    ("steal_rate", "steal rate"),
    ("extra_base_rate", "extra-base rate"),
)


def tendency_errors(name, value):
    """An unknown notch is refused. None keeps the plan's rate."""
    labels = dict(MANAGER_RATES)
    if name not in labels:
        return []
    return _choice_errors(value, models.HalfPlan.TENDENCY_CHOICES, labels[name])


def hold_runner_errors(hold_runner):
    return _choice_errors(hold_runner, models.HalfPlan.HOLD_RUNNER_CHOICES, "hold on first")


def _assign_tendencies(plan, rates):
    """Write the notches that were sent. None keeps the plan's."""
    for name, _label in MANAGER_RATES:
        value = rates.get(name)
        if value is not None:
            setattr(plan, name, value)


def bullpen_rules_errors(bullpen_logic, bullpen_rules):
    """Advanced usage has to name rules the computer can follow. A shortcut ignores them."""
    if bullpen_logic != models.HalfPlan.ADVANCED_PEN:
        return []
    _cleaned, errors = computer_manager.interpret_rules(bullpen_rules)
    return errors


def _assign_bullpen_logic(plan, bullpen_logic, bullpen_rules):
    """Write a usage onto the plan. A shortcut clears any advanced rules. None keeps the plan's."""
    if bullpen_logic is None:
        return
    plan.bullpen_logic = bullpen_logic
    if bullpen_logic == models.HalfPlan.ADVANCED_PEN:
        plan.bullpen_rules, _errors = computer_manager.interpret_rules(bullpen_rules)
    else:
        plan.bullpen_rules = {}


def _sent_down_ids(players):
    """
    Ids of players on AAA and off the MLB roster. Flags are read from the
    database, so a stale in-memory player is not treated as sent down, and
    a hitter who is only missing both flags is left in the plan.
    """
    ids = [player.id for player in players if player is not None]
    if not ids:
        return set()
    return set(
        models.Player.objects.filter(
            pk__in=ids, is_ulmg_aaa_roster=True, is_ulmg_mlb_roster=False
        ).values_list("pk", flat=True)
    )


def _away_sent_down_ids(players, team, season, half):
    """
    Sent-down players to take off a plan that is being saved.

    Someone the home roster still names stays filed. Home games play that
    roster, and the away sheet skips anyone who is not on the road roster.
    A call-up sent back down, and a player sent down before the half starts,
    is not on the home roster and comes off.
    """
    sent = _sent_down_ids(players)
    if not sent:
        return set()
    home = roster_moves.HalfRosters(team, season, half).home
    return {player_id for player_id in sent if player_id not in home}


def _without_sent_down(players, sent=None):
    sent = _sent_down_ids(players) if sent is None else sent
    return [player for player in players if player.id not in sent]


def _without_sent_down_entries(entries, sent=None):
    sent = _sent_down_ids(entry["player"] for entry in entries) if sent is None else sent
    return [entry for entry in entries if entry["player"].id not in sent]


def _clear_unopened_assignments(plan, player_ids):
    """
    Drop these players from unopened days: the starter and any lineup spot.
    An opened game keeps the sheet it opened with. Returns whether a day changed.
    """
    if not player_ids:
        return False
    games = half_games(plan.team, plan.season, plan.half)
    if not games:
        return False
    rows = _day_rows(plan, games)
    changed = False
    for day, game in games.items():
        if is_locked(game):
            continue
        row = rows[day]
        updates = []
        if row.manual_starter_id in player_ids:
            row.manual_starter = None
            updates.append("manual_starter")
        if row.auto_starter_id in player_ids:
            row.auto_starter = None
            updates.append("auto_starter")
        if row.manual_lineup:
            kept = [entry for entry in row.manual_lineup if entry.get("player") not in player_ids]
            if len(kept) != len(row.manual_lineup):
                row.manual_lineup = kept or None
                updates.append("manual_lineup")
        if updates:
            row.save(update_fields=updates + ["last_modified"])
            changed = True
    return changed


def _clear_road_assignments(plan, player_id):
    """
    Take this player off unopened road days: the starter and any lineup spot.
    Home days keep the roster that was filed. An opened game keeps its sheet.
    Returns whether a road day changed.
    """
    games = half_games(plan.team, plan.season, plan.half)
    if not games:
        return False
    rows = _day_rows(plan, games)
    changed = False
    for day, game in games.items():
        if is_locked(game) or _home_game(plan.team, game):
            continue
        row = rows[day]
        updates = []
        if row.manual_starter_id == player_id:
            row.manual_starter = None
            updates.append("manual_starter")
        if row.auto_starter_id == player_id:
            row.auto_starter = None
            updates.append("auto_starter")
        if row.manual_lineup:
            kept = [entry for entry in row.manual_lineup if entry.get("player") != player_id]
            if len(kept) != len(row.manual_lineup):
                row.manual_lineup = kept or None
                updates.append("manual_lineup")
        if updates:
            row.save(update_fields=updates + ["last_modified"])
            changed = True
    return changed


def _fill_vacant_starts(plan, rosters):
    """
    Give a starter to unopened days that have none, from the rotation.
    A day that already has a starter stays, home or road, so a move does
    not rewrite the filed home schedule. A day the manager cleared stays
    empty. The rotation cycle keeps its place from the starters those
    days already hold. A home day takes a pitcher on the home roster.
    """
    rotation = _ordered_players(plan.rotation)
    if not rotation:
        return
    games = half_games(plan.team, plan.season, plan.half)
    rows = _day_rows(plan, games)
    reads = usage.LedgerReads(plan.season)
    reads.preload(rotation)
    limits = depth_pacing.start_limits(plan.team, plan.season)
    planned = _planned_starts(plan, games, rows, lambda game, row: row.starter is not None)
    rotation_ids = [player.id for player in rotation]
    pointer = 0
    for day in sorted(games):
        game, row = games[day], rows[day]
        held = row.starter
        if is_locked(game) or row.blank_starter or held is not None:
            if held is not None and row.manual_starter_id is None and held.id in rotation_ids:
                pointer = rotation_ids.index(held.id) + 1
            else:
                pointer += 1
            continue
        chosen = None
        for step in range(len(rotation)):
            index = (pointer + step) % len(rotation)
            candidate = rotation[index]
            if candidate.id not in rosters.for_game(game):
                continue
            if _out_of_planned_starts(candidate, planned[candidate.id], reads, limits):
                continue
            if _out_of_starts(candidate, planned[candidate.id], reads):
                if step == 0:
                    break
                continue
            if usage.check_planned_start(candidate, game, planned[candidate.id], reads=reads).legal:
                chosen = candidate
                pointer = index + 1
                break
        if chosen is None:
            pointer += 1
            continue
        planned[chosen.id].append(game)
        row.auto_starter = chosen
        row.save(update_fields=["auto_starter", "last_modified"])


def pull_from_plans(player, season):
    """
    Take a player sent to AAA out of the plans he no longer plays.

    The home roster is the one the half opened with, and a move does not
    change it. While he is still on that roster he stays in the lineup
    cards, the rotation and the bullpen, and on home days. Unopened road
    days lose him, and a road start he held is filled from the rotation.
    A player the home roster never held, including a call-up sent back
    down and anyone sent down before the half starts, comes off the plan.
    An opened game keeps the sheet it opened with.
    """
    if player.team_id is None:
        return
    plans = models.HalfPlan.objects.filter(team_id=player.team_id, season=season).select_related("team")
    for plan in plans:
        _pull_player(plan, player.id)


def _pull_player(plan, player_id):
    rosters = roster_moves.HalfRosters(plan.team, plan.season, plan.half)
    if player_id in rosters.home:
        away = _drop_from_away_cards(plan, player_id)
        if away:
            plan.save()
        if _clear_road_assignments(plan, player_id):
            _fill_vacant_starts(plan, rosters)
        return
    previous = _bullpen_ids(plan)
    changed = False
    rotation = [i for i in (plan.rotation or []) if i != player_id]
    if rotation != list(plan.rotation or []):
        plan.rotation = rotation
        changed = True
    if plan.closer_id == player_id:
        plan.closer = None
        changed = True
    for name in ("closer_backups", "sirp", "mirp"):
        kept = [i for i in (getattr(plan, name) or []) if i != player_id]
        if kept != list(getattr(plan, name) or []):
            setattr(plan, name, kept)
            changed = True
    for name in ("lineup_vs_lhp", "lineup_vs_rhp", "away_lineup_vs_lhp", "away_lineup_vs_rhp"):
        kept = [entry for entry in (getattr(plan, name) or []) if entry.get("player") != player_id]
        if kept != list(getattr(plan, name) or []):
            setattr(plan, name, kept)
            changed = True
    hooks = {
        key: value
        for key, value in (plan.starter_hooks or {}).items()
        if str(key) != str(player_id)
    }
    if hooks != (plan.starter_hooks or {}):
        plan.starter_hooks = hooks
        changed = True
    relief = {
        key: value
        for key, value in (plan.reliever_hooks or {}).items()
        if str(key) != str(player_id)
    }
    if relief != (plan.reliever_hooks or {}):
        plan.reliever_hooks = relief
        changed = True
    if changed:
        plan.save()
    cleared = _clear_unopened_assignments(plan, {player_id})
    if changed or cleared:
        _fill_vacant_starts(plan, rosters)
        if plan.half == current_half():
            _designate(plan, previous)


def save_lineups(
    plan, *, lineup_vs_lhp, lineup_vs_rhp, starter_hook=None,
    pinch_vs_rhp=None, pinch_vs_lhp=None, defensive_replacements=None,
    lineup_fills=None,
):
    """
    Save the two lineup cards, the starter hook, and the pinch-hitter and
    defensive-replacement lists. A list of None keeps the plan's. Lineups
    stay until the next save. A player sent to AAA who is not on the home
    roster is left off the cards. Someone the home roster still names stays.
    lineup_fills, {"vs_lhp" or "vs_rhp": {position: [Player]}}, are the
    fill-ins under each card's spots. None keeps the plan's.
    This does not touch the rotation or the schedule's starters.
    """
    if not is_open(plan.half):
        raise PlanError([closed_message(plan.half)])
    rosters = roster_moves.HalfRosters(plan.team, plan.season, plan.half)

    def roster_problem(player):
        return _roster_error(player, plan.team, rosters.all)

    errors = []
    errors += lineup_errors(plan.team, plan.season, lineup_vs_lhp, "Lineup vs LHP", roster_problem)
    errors += lineup_errors(plan.team, plan.season, lineup_vs_rhp, "Lineup vs RHP", roster_problem)
    errors += _call_up_card_errors(
        plan.team,
        plan.season,
        plan.half,
        rosters,
        [("Lineup vs LHP", lineup_vs_lhp), ("Lineup vs RHP", lineup_vs_rhp)],
    )
    if lineup_fills is not None:
        errors += fill_errors(
            plan.team,
            plan.season,
            lineup_fills,
            {FILL_VS_LHP: lineup_vs_lhp, FILL_VS_RHP: lineup_vs_rhp},
            roster_problem,
        )
    errors += starter_hook_errors(starter_hook)
    orders = {
        "pinch_vs_rhp": pinch_vs_rhp,
        "pinch_vs_lhp": pinch_vs_lhp,
        "defensive_replacements": defensive_replacements,
    }
    errors += designation_errors(
        plan.team,
        rosters.all,
        pinch_vs_rhp or [],
        pinch_vs_lhp or [],
        defensive_replacements or [],
    )
    if errors:
        raise PlanError(_unique_errors(errors))

    filled = [
        player
        for by_position in (lineup_fills or {}).values()
        for players in by_position.values()
        for player in players
    ]
    dropped = _away_sent_down_ids(
        [entry["player"] for entry in lineup_vs_lhp + lineup_vs_rhp] + filled,
        plan.team,
        plan.season,
        plan.half,
    )
    with transaction.atomic():
        plan.lineup_vs_lhp = stored_lineup(_without_sent_down_entries(lineup_vs_lhp, dropped))
        plan.lineup_vs_rhp = stored_lineup(_without_sent_down_entries(lineup_vs_rhp, dropped))
        if lineup_fills is not None:
            plan.lineup_fills = stored_fills(lineup_fills, dropped)
        if starter_hook is not None:
            plan.starter_hook = starter_hook
        for key, players in orders.items():
            if players is not None:
                setattr(plan, key, [player.id for player in players])
        plan.save()
    return []


def _drop_from_away_cards(plan, player_id):
    """Take this player off the remaining-away cards. Home cards stay as filed."""
    changed = False
    for name in ("away_lineup_vs_lhp", "away_lineup_vs_rhp"):
        kept = [entry for entry in (getattr(plan, name) or []) if entry.get("player") != player_id]
        if kept != list(getattr(plan, name) or []):
            setattr(plan, name, kept)
            changed = True
    return changed


def _road_roster_problem(player, team, rosters):
    """Why a player can't be on a remaining-away lineup, or None."""
    if player.id in rosters.road:
        return None
    if player.id in rosters.home:
        return f"{player.name} was sent down and can be planned into home games only."
    return _roster_error(player, team, rosters.road)


def save_away_lineups(plan, *, lineup_vs_lhp=None, lineup_vs_rhp=None):
    """
    Save the remaining-away lineup cards. A card of None keeps the plan's.
    Road games without a day lineup use these cards. Home games keep the
    half cards. A call-up may be filed here. A send-down may not. A hitter
    on neither roster who still has plate appearances left may.
    """
    if not is_open(plan.half):
        raise PlanError([closed_message(plan.half)])
    rosters = roster_moves.HalfRosters(plan.team, plan.season, plan.half)

    def roster_problem(player):
        return _road_roster_problem(player, plan.team, rosters)

    errors = []
    cards = []
    if lineup_vs_lhp is not None:
        cards.append(("Away lineup vs LHP", lineup_vs_lhp, "away_lineup_vs_lhp"))
    if lineup_vs_rhp is not None:
        cards.append(("Away lineup vs RHP", lineup_vs_rhp, "away_lineup_vs_rhp"))
    if not cards:
        raise PlanError(["Choose an away lineup vs LHP or vs RHP."])
    for label, entries, _field in cards:
        errors += lineup_errors(plan.team, plan.season, entries, label, roster_problem)
    if errors:
        raise PlanError(_unique_errors(errors))

    with transaction.atomic():
        for _label, entries, field in cards:
            setattr(plan, field, stored_lineup(entries))
        plan.save()
    return []


def clear_away_lineup(plan, which):
    """
    Unfile one remaining-away lineup card. which is vs_lhp or vs_rhp.
    Road games for that hand go back to the half card. Home games stay.
    """
    field = {"vs_lhp": "away_lineup_vs_lhp", "vs_rhp": "away_lineup_vs_rhp"}.get(which)
    if field is None:
        raise PlanError(["Choose the lineup vs LHP or the lineup vs RHP."])
    if not is_open(plan.half):
        raise PlanError([closed_message(plan.half)])
    if not plan.pk:
        return
    setattr(plan, field, [])
    plan.save(update_fields=[field, "last_modified"])


def clear_lineup(plan, which):
    """
    Unfile one lineup card. which is vs_lhp or vs_rhp. The other card, the
    starter hook, the rotation and the schedule's starters stay as they are.
    """
    field = {"vs_lhp": "lineup_vs_lhp", "vs_rhp": "lineup_vs_rhp"}.get(which)
    if field is None:
        raise PlanError(["Choose the lineup vs LHP or the lineup vs RHP."])
    if not is_open(plan.half):
        raise PlanError([closed_message(plan.half)])
    if not plan.pk:
        return
    setattr(plan, field, [])
    plan.save(update_fields=[field, "last_modified"])


def push_rotation(plan, rotation, starter_hooks=None):
    """
    Write a rotation of one to six starters and fill the half's open days
    from it, including days the manager cleared. Days with a manual starter
    stay as they are. The rotation is a way to fill the schedule, not a
    lineup that keeps applying itself. starter_hooks of None keeps each
    remaining starter's hook; a map replaces them. A player sent to AAA who
    is not on the home roster is left out of the rotation and off unopened
    starts. Someone the home roster still names stays, and road days skip
    him because he is not on that game's roster.
    """
    if not is_open(plan.half):
        raise PlanError([closed_message(plan.half)])
    rosters = roster_moves.HalfRosters(plan.team, plan.season, plan.half)
    errors = rotation_errors(plan.team, rotation, rosters.all)
    errors += starter_hooks_errors(starter_hooks, [player.id for player in rotation])
    if errors:
        raise PlanError(errors)
    if len(rotation) > 6:
        raise PlanError(["A rotation is one to six starters."])
    sent_down = _away_sent_down_ids(rotation, plan.team, plan.season, plan.half)
    rotation = _without_sent_down(list(rotation), sent_down)

    with transaction.atomic():
        plan.rotation = [player.id for player in rotation]
        plan.starter_hooks = _kept_starter_hooks(plan, plan.rotation, starter_hooks)
        plan.save()
        _clear_unopened_assignments(plan, sent_down)
        _release_blanks(plan)
        _refill(plan, rosters)
        return _designate(plan)


def assign_starters(plan, assignments):
    """
    Set or clear manual starters. assignments maps a day to a Player or to
    None, and None returns that day to the rotation. A day the manager
    cleared stays empty until the rotation is pushed. Locked days and
    illegal starts are refused and nothing is saved.
    """
    if not is_open(plan.half):
        raise PlanError([closed_message(plan.half)])
    games = half_games(plan.team, plan.season, plan.half)
    rosters = roster_moves.HalfRosters(plan.team, plan.season, plan.half)
    errors = []
    for day in sorted(assignments):
        game = games.get(day)
        if game is None:
            errors.append(f"Day {day} is not in half {plan.half}.")
        elif is_locked(game):
            errors.append(f"Day {day} has opened; its plan can no longer change.")
    if errors:
        raise PlanError(errors)

    with transaction.atomic():
        rows = _day_rows(plan, games)
        for day, starter in assignments.items():
            rows[day].manual_starter = starter
            if starter is not None:
                rows[day].blank_starter = False
        errors = _manual_start_problems(plan, games, rows, rosters)
        if errors:
            raise PlanError(errors)
        for day in assignments:
            rows[day].save(update_fields=["manual_starter", "blank_starter", "last_modified"])
        _refill(plan, rosters)
        return _designate(plan)


def clear_starters(plan):
    """
    Blank every unopened road day's starter. Home days keep a pitcher,
    because other managers play those games. The rotation list stays, so
    pushing it fills the road days again. An opened day and any one-day
    lineup stay.
    """
    if not is_open(plan.half):
        raise PlanError([closed_message(plan.half)])
    games = half_games(plan.team, plan.season, plan.half)
    with transaction.atomic():
        rows = _day_rows(plan, games)
        for day, game in games.items():
            if is_locked(game) or _home_game(plan.team, game):
                continue
            row = rows[day]
            row.manual_starter = None
            row.auto_starter = None
            row.blank_starter = True
            row.save(update_fields=["manual_starter", "auto_starter", "blank_starter", "last_modified"])
        return _designate(plan)


def save_bullpen(
    plan, *, closer, sirp, mirp, bullpen_logic=None, bullpen_rules=None, reliever_hooks=None,
    starter_mirp=KEEP, closer_backups=None,
):
    """
    Save the closer, his backups, single-inning relief, multi-inning relief,
    the one starter MIRP and the bullpen usage. closer_backups of None keeps
    the plan's backups. Lineups, the rotation and the
    schedule's starters stay as they are. A player sent to AAA who is not
    on the home roster is left out of every bullpen role. Someone the home
    roster still names stays filed for home games, and road games skip him.
    A bullpen_logic of None keeps the plan's usage and its advanced rules.
    starter_mirp of KEEP leaves the named starter as he is. None clears him.
    A shortcut clears advanced rules. Returns warnings to show.
    """
    if not is_open(plan.half):
        raise PlanError([closed_message(plan.half)])
    if starter_mirp is KEEP:
        chosen = plan.starter_mirp if plan.pk else None
        naming = False
    else:
        chosen = starter_mirp
        naming = True
    if closer_backups is None:
        closer_backups = _resolved_ids(plan.closer_backups if plan.pk else [])
    closer_backups = list(closer_backups)
    rosters = roster_moves.HalfRosters(plan.team, plan.season, plan.half)
    errors = bullpen_errors(
        plan.team, closer, list(closer_backups) + list(sirp), mirp, rosters.all,
        season=plan.season, half=plan.half, starter_mirp=chosen,
    )
    if closer_backups and closer is None:
        errors.append("Name a closer before his backups.")
    if naming:
        errors += starter_mirp_errors(plan, chosen, rosters.all)
    errors += bullpen_logic_errors(bullpen_logic)
    errors += bullpen_rules_errors(bullpen_logic, bullpen_rules)
    errors += reliever_hooks_errors(reliever_hooks, _bullpen_hook_ids(closer, closer_backups + list(sirp), mirp))
    if errors:
        raise PlanError(_unique_errors(errors))

    sent_down = _away_sent_down_ids(
        ([closer] if closer else []) + closer_backups + list(sirp) + list(mirp),
        plan.team,
        plan.season,
        plan.half,
    )
    if closer is not None and closer.id in sent_down:
        closer = None
    closer_backups = _without_sent_down(closer_backups, sent_down)
    sirp = _without_sent_down(list(sirp), sent_down)
    mirp = _without_sent_down(list(mirp), sent_down)
    previous = _bullpen_ids(plan) if plan.pk else set()
    previous_mirp = plan.starter_mirp if plan.pk else None
    with transaction.atomic():
        plan.closer = closer
        plan.closer_backups = [p.id for p in closer_backups] if closer is not None else []
        plan.sirp = [p.id for p in sirp]
        plan.mirp = [p.id for p in mirp]
        if naming:
            plan.starter_mirp = chosen
        plan.reliever_hooks = _kept_reliever_hooks(
            plan, _bullpen_hook_ids(closer, closer_backups + list(sirp), mirp), reliever_hooks
        )
        _assign_bullpen_logic(plan, bullpen_logic, bullpen_rules)
        plan.save()
        if naming and (previous_mirp is None or chosen is None or previous_mirp.id != chosen.id):
            if previous_mirp is not None:
                usage.refresh_caps(previous_mirp, plan.season)
            if chosen is not None:
                usage.refresh_caps(chosen, plan.season)
        return _designate(plan, previous)


def save_plan(
    plan, *, rotation, closer, sirp, mirp, bench, lineup_vs_lhp, lineup_vs_rhp,
    pinch_vs_rhp, pinch_vs_lhp, defensive_replacements,
    starter_hook=None, bullpen_logic=None, starter_hooks=None, bullpen_rules=None, reliever_hooks=None,
    pinch_rate=None, defense_rate=None, steal_rate=None, extra_base_rate=None, hold_runner=None,
):
    """
    Save a half plan's rotation, bullpen, bench, pinch-hitter lists,
    defensive replacements, lineup cards, starter hook, bullpen usage and
    the computer manager's rates, re-run auto-fill and set swingman
    designations. A starter_hook, starter_hooks, bullpen_logic or rate of
    None keeps the plan's. A shortcut clears advanced rules. A starter who
    leaves the rotation loses his own hook. A player sent to AAA who is not
    on the home roster is left out of the rotation, the bullpen and the
    lineup cards, and off unopened starts. Someone the home roster still
    names stays filed for home games. Nothing is saved when a rule is
    broken or a day has no legal starter. Returns warnings to show.
    """
    if not is_open(plan.half):
        raise PlanError([closed_message(plan.half)])
    fields = {
        "rotation": list(rotation),
        "closer": closer,
        "sirp": list(sirp),
        "mirp": list(mirp),
        "bench": list(bench),
        "pinch_vs_rhp": list(pinch_vs_rhp),
        "pinch_vs_lhp": list(pinch_vs_lhp),
        "defensive_replacements": list(defensive_replacements),
        "lineup_vs_lhp": list(lineup_vs_lhp),
        "lineup_vs_rhp": list(lineup_vs_rhp),
    }
    errors = (
        plan_errors(plan.team, plan.season, plan.half, **fields)
        + starter_hook_errors(starter_hook)
        + starter_hooks_errors(starter_hooks, [p.id for p in fields["rotation"]])
        + reliever_hooks_errors(reliever_hooks, _bullpen_hook_ids(fields["closer"], fields["sirp"], fields["mirp"]))
        + bullpen_logic_errors(bullpen_logic)
        + bullpen_rules_errors(bullpen_logic, bullpen_rules)
        + tendency_errors("pinch_rate", pinch_rate)
        + tendency_errors("defense_rate", defense_rate)
        + tendency_errors("steal_rate", steal_rate)
        + tendency_errors("extra_base_rate", extra_base_rate)
        + hold_runner_errors(hold_runner)
    )
    if errors:
        raise PlanError(errors)

    sent_down = _away_sent_down_ids(
        fields["rotation"] + fields["sirp"] + fields["mirp"]
        + ([fields["closer"]] if fields["closer"] else [])
        + [entry["player"] for entry in fields["lineup_vs_lhp"] + fields["lineup_vs_rhp"]],
        plan.team,
        plan.season,
        plan.half,
    )
    if sent_down:
        fields["rotation"] = _without_sent_down(fields["rotation"], sent_down)
        fields["sirp"] = _without_sent_down(fields["sirp"], sent_down)
        fields["mirp"] = _without_sent_down(fields["mirp"], sent_down)
        fields["lineup_vs_lhp"] = _without_sent_down_entries(fields["lineup_vs_lhp"], sent_down)
        fields["lineup_vs_rhp"] = _without_sent_down_entries(fields["lineup_vs_rhp"], sent_down)
        if fields["closer"] is not None and fields["closer"].id in sent_down:
            fields["closer"] = None

    previous = _bullpen_ids(plan) if plan.pk else set()
    rosters = roster_moves.HalfRosters(plan.team, plan.season, plan.half)
    with transaction.atomic():
        plan.rotation = [p.id for p in fields["rotation"]]
        plan.closer = fields["closer"]
        plan.sirp = [p.id for p in fields["sirp"]]
        plan.mirp = [p.id for p in fields["mirp"]]
        plan.bench = [p.id for p in fields["bench"]]
        plan.pinch_vs_rhp = [p.id for p in fields["pinch_vs_rhp"]]
        plan.pinch_vs_lhp = [p.id for p in fields["pinch_vs_lhp"]]
        plan.defensive_replacements = [p.id for p in fields["defensive_replacements"]]
        plan.lineup_vs_lhp = stored_lineup(fields["lineup_vs_lhp"])
        plan.lineup_vs_rhp = stored_lineup(fields["lineup_vs_rhp"])
        if starter_hook is not None:
            plan.starter_hook = starter_hook
        plan.starter_hooks = _kept_starter_hooks(plan, plan.rotation, starter_hooks)
        plan.reliever_hooks = _kept_reliever_hooks(
            plan, _bullpen_hook_ids(fields["closer"], fields["sirp"], fields["mirp"]), reliever_hooks
        )
        _assign_bullpen_logic(plan, bullpen_logic, bullpen_rules)
        _assign_tendencies(plan, {
            "pinch_rate": pinch_rate,
            "defense_rate": defense_rate,
            "steal_rate": steal_rate,
            "extra_base_rate": extra_base_rate,
        })
        if hold_runner is not None:
            plan.hold_runner = hold_runner
        plan.save()
        _clear_unopened_assignments(plan, sent_down)
        _release_blanks(plan)
        _refill(plan, rosters)
        return _designate(plan, previous)


def save_manager(
    plan, *, bullpen_logic, bullpen_rules=None,
    pinch_rate=None, defense_rate=None, steal_rate=None, extra_base_rate=None, hold_runner=None,
):
    """
    Save the computer manager's bullpen usage, its four rates and its hold
    on first. The bullpen's roles, the lineups and the rotation stay as they
    are. A rate or hold of None keeps the plan's. A shortcut clears advanced rules.
    """
    if not is_open(plan.half):
        raise PlanError([closed_message(plan.half)])
    rates = {
        "pinch_rate": pinch_rate,
        "defense_rate": defense_rate,
        "steal_rate": steal_rate,
        "extra_base_rate": extra_base_rate,
    }
    errors = (
        bullpen_logic_errors(bullpen_logic)
        + bullpen_rules_errors(bullpen_logic, bullpen_rules)
    )
    for name, _label in MANAGER_RATES:
        errors += tendency_errors(name, rates[name])
    errors += hold_runner_errors(hold_runner)
    if errors:
        raise PlanError(errors)
    with transaction.atomic():
        _assign_bullpen_logic(plan, bullpen_logic, bullpen_rules)
        _assign_tendencies(plan, rates)
        if hold_runner is not None:
            plan.hold_runner = hold_runner
        plan.save()
    return []


def fill_plan(
    plan, *, rotation, closer, sirp, mirp, bench, lineup_vs_lhp, lineup_vs_rhp,
    pinch_vs_rhp=None, pinch_vs_lhp=None, defensive_replacements=None, ignore_half_lock=False,
):
    """
    Save as much of a half plan as is legal, for building a test season
    (setup_sim_season). Unlike save_plan it never rejects the whole plan: a
    rotation, bullpen, bench or lineup card that breaks a rule is saved
    empty, auto-fill fills every day it can, and swingman designations are
    set as save_plan sets them. Returns the problems as messages.

    ignore_half_lock fills a second-half plan before the trade break. Only
    test setup passes it; the plan pages always go through save_plan and
    is_open.
    """
    if not ignore_half_lock and not is_open(plan.half):
        raise PlanError([closed_message(plan.half)])
    team = plan.team
    rosters = roster_moves.HalfRosters(team, plan.season, plan.half)
    roster_ids = rosters.all
    rotation, sirp, mirp, bench = list(rotation), list(sirp), list(mirp), list(bench)
    pinch_vs_rhp = list(pinch_vs_rhp or [])
    pinch_vs_lhp = list(pinch_vs_lhp or [])
    defensive_replacements = list(defensive_replacements or [])
    lineup_vs_lhp, lineup_vs_rhp = list(lineup_vs_lhp), list(lineup_vs_rhp)

    problems = []
    errors = rotation_errors(plan.team, rotation, roster_ids)
    if errors:
        problems += errors
        rotation = []
    errors = bullpen_errors(
        plan.team, closer, sirp, mirp, roster_ids, season=plan.season, half=plan.half, starter_mirp=plan.starter_mirp
    )
    if errors:
        problems += errors
        closer, sirp, mirp = None, [], []
    errors = bench_errors(plan.team, bench, roster_ids)
    if errors:
        problems += errors
        bench = []
    listed = {
        "pinch_vs_rhp": pinch_vs_rhp,
        "pinch_vs_lhp": pinch_vs_lhp,
        "defensive_replacements": defensive_replacements,
    }
    for key, label in DESIGNATION_LISTS:
        errors = _listed_errors(plan.team, listed[key], roster_ids, label)
        if errors:
            problems += errors
            listed[key] = []
    pinch_vs_rhp = listed["pinch_vs_rhp"]
    pinch_vs_lhp = listed["pinch_vs_lhp"]
    defensive_replacements = listed["defensive_replacements"]

    def roster_problem(player):
        return _roster_error(player, team, roster_ids)

    def card_errors(entries, label):
        return lineup_errors(team, plan.season, entries, label, roster_problem) + _call_up_card_errors(
            team, plan.season, plan.half, rosters, [(label, entries)]
        )

    errors = card_errors(lineup_vs_lhp, "Lineup vs LHP")
    if errors:
        problems += errors
        lineup_vs_lhp = []
    errors = card_errors(lineup_vs_rhp, "Lineup vs RHP")
    if errors:
        problems += errors
        lineup_vs_rhp = []

    previous = _bullpen_ids(plan) if plan.pk else set()
    with transaction.atomic():
        plan.rotation = [p.id for p in rotation]
        plan.starter_hooks = _kept_starter_hooks(plan, plan.rotation, None)
        plan.closer = closer
        plan.sirp = [p.id for p in sirp]
        plan.mirp = [p.id for p in mirp]
        plan.reliever_hooks = _kept_reliever_hooks(plan, _bullpen_hook_ids(closer, sirp, mirp), None)
        plan.bench = [p.id for p in bench]
        plan.pinch_vs_rhp = [p.id for p in pinch_vs_rhp]
        plan.pinch_vs_lhp = [p.id for p in pinch_vs_lhp]
        plan.defensive_replacements = [p.id for p in defensive_replacements]
        plan.lineup_vs_lhp = stored_lineup(lineup_vs_lhp)
        plan.lineup_vs_rhp = stored_lineup(lineup_vs_rhp)
        plan.save()
        _release_blanks(plan)
        errors, _ = _refill_problems(plan, rosters)
        _designate(plan, previous)
    return problems + errors


def save_day(plan, day, *, starter=None, lineup=None):
    """
    Set or clear one unopened day's manual starter and manual lineup. None
    returns that part of the day to auto-fill. A spot starter must be a
    30-man pitcher, rested inside the series and under his start cap,
    counting his starts made and every other start in the plan. Returns
    warnings to show.
    """
    if not is_open(plan.half):
        raise PlanError([closed_message(plan.half)])
    games = half_games(plan.team, plan.season, plan.half)
    game = games.get(day)
    if game is None:
        raise PlanError([f"Day {day} is not in half {plan.half}."])
    if is_locked(game):
        raise PlanError([f"Day {day} has opened; its plan can no longer change."])

    errors = plan_errors(plan.team, plan.season, plan.half, **_stored_fields(plan))
    if errors:
        raise PlanError(["Save the plan first: " + errors[0]] + errors[1:])

    rosters = roster_moves.HalfRosters(plan.team, plan.season, plan.half)
    if lineup is not None:
        errors += lineup_errors(
            plan.team, plan.season, lineup, f"Day {day} lineup", lambda p: rosters.problem(p, game)
        )

    rows = _day_rows(plan, games)
    if starter is not None:
        planned = _planned_starts(plan, games, rows, lambda g, row: g.day != day)
        problem = _start_problem(starter, game, planned[starter.id], rosters)
        if problem:
            errors.append(f"Day {day}: {problem}")
    if errors:
        raise PlanError(errors)

    with transaction.atomic():
        row = rows[day]
        row.manual_starter = starter
        if starter is not None:
            row.blank_starter = False
        row.manual_lineup = stored_lineup(lineup) if lineup is not None else None
        row.save()
        _refill(plan, rosters)
        return _designate(plan)


# Reading


def start_usage(team, season, players):
    """
    ULMG starts for each pitcher. cap is the calculated starts limit, not
    his real starts. made is starts he has actually made. scheduled is
    unplayed starts either half's plan has him down for. remaining is the
    cap minus starts made and starts scheduled. days lists the scheduled days.
    """
    players = list(players)
    ids = [player.id for player in players]
    counters = {
        counter.player_id: counter
        for counter in models.UsageCounter.objects.filter(player_id__in=ids, season=season)
    }
    missing = [player for player in players if player.id not in counters]
    stats = usage.card_stats_by_player(missing, season) if missing else {}
    scheduled_days = {player_id: [] for player_id in ids}
    for half in HALVES:
        plan = find_plan(team, season, half)
        if plan is None:
            continue
        games = half_games(team, season, half)
        for row in plan.days.select_related("auto_starter", "manual_starter"):
            game = games.get(row.day)
            starter = row.starter
            if game is None or game.is_played or starter is None or starter.id not in scheduled_days:
                continue
            scheduled_days[starter.id].append(row.day)
    rows = {}
    for player in players:
        counter = counters.get(player.id)
        if counter is not None:
            cap = counter.starts_cap
            made = counter.starts
        else:
            hit, pitch = stats.get(player.id, ({}, {}))
            cap = usage.caps_from_stats(hit, pitch, card_season=season - 1)["starts_cap"]
            made = 0
        days = scheduled_days[player.id]
        rows[player.id] = {
            "cap": cap,
            "made": made,
            "scheduled": len(days),
            "remaining": max(cap - made - len(days), 0),
            "days": days,
        }
    return rows


def starters(plan):
    """The plan's starter for each day of its half, manual or auto-filled."""
    return {
        row.day: row.starter
        for row in plan.days.select_related("auto_starter", "manual_starter")
    }


def plan_gaps(team, season, half):
    """
    What a half still needs filed: lineups, the rotation, and each bullpen
    role. A filed rotation with an open home day and no starter is its own
    note. A road day may wait for a call-up.
    """
    plan = find_plan(team, season, half)
    gaps = []
    lineup = _lineup_gap(plan)
    if lineup:
        gaps.append({"kind": "lineups", "text": lineup})
    rotation = _rotation_gap(plan, team, season, half)
    if rotation:
        gaps.append({"kind": "rotation", "text": rotation})
    gaps.extend(_bullpen_gaps(plan))
    return gaps


def _lineup_gap(plan):
    if plan is None or (len(plan.lineup_vs_lhp) != LINEUP_SIZE and len(plan.lineup_vs_rhp) != LINEUP_SIZE):
        return "Lineups are not filed."
    if len(plan.lineup_vs_lhp) != LINEUP_SIZE:
        return "The lineup vs LHP is not filed."
    if len(plan.lineup_vs_rhp) != LINEUP_SIZE:
        return "The lineup vs RHP is not filed."
    return None


def _rotation_gap(plan, team, season, half):
    if plan is None or not plan.rotation:
        return "The rotation has not been pushed to the schedule."
    covered = {
        row.day
        for row in plan.days.select_related("auto_starter", "manual_starter")
        if row.starter is not None
    }
    missing = [
        day
        for day, game in half_games(team, season, half).items()
        if not is_locked(game) and day not in covered and _home_game(team, game)
    ]
    count = len(missing)
    if count == 0:
        return None
    if count == 1:
        return "1 open home day has no starter."
    return f"{count} open home days have no starter."


def _bullpen_gaps(plan):
    empty = {
        "closer": plan is None or plan.closer_id is None,
        "sirp": plan is None or not plan.sirp,
        "mirp": plan is None or not plan.mirp,
    }
    notes = (
        ("closer", "No closer is named."),
        ("sirp", "No one is in single-inning relief."),
        ("mirp", "No one is in multi-inning relief."),
    )
    return [{"kind": "bullpen", "text": text} for key, text in notes if empty[key]]


def season_starters(season):
    """Every plan's starter for the season as {(team id, day): Player}."""
    rows = models.HalfPlanDay.objects.filter(plan__season=season).select_related(
        "plan", "auto_starter", "manual_starter"
    )
    return {(row.plan.team_id, row.day): row.starter for row in rows if row.starter}


class PlanBook:
    """The saved plans of one season half, loaded once to read game sheets from."""

    def __init__(self, season, half, teams=None):
        self.season = season
        self.half = half
        plans = models.HalfPlan.objects.filter(season=season, half=half).select_related("closer")
        if teams is not None:
            plans = plans.filter(team__in=teams)
        self.plans = {plan.team_id: plan for plan in plans}
        self.rows = {}
        for row in models.HalfPlanDay.objects.filter(plan__in=self.plans.values()).select_related(
            "auto_starter", "manual_starter"
        ):
            self.rows[(row.plan_id, row.day)] = row
        ids = set()
        for plan in self.plans.values():
            ids |= set(plan.bench) | set(plan.sirp) | set(plan.mirp)
            ids |= set(plan.pinch_vs_rhp) | set(plan.pinch_vs_lhp) | set(plan.defensive_replacements)
            ids |= {e["player"] for e in plan.lineup_vs_lhp + plan.lineup_vs_rhp}
            ids |= {e["player"] for e in (plan.away_lineup_vs_lhp or []) + (plan.away_lineup_vs_rhp or [])}
        for row in self.rows.values():
            ids |= {e["player"] for e in row.manual_lineup or []}
        self.players = _players_by_id(ids)
        self.rosters = {}
        self.pacers = {}
        self.paced_games = set()
        self.capped = {}

    def _rosters(self, team):
        if team.id not in self.rosters:
            self.rosters[team.id] = roster_moves.HalfRosters(team, self.season, self.half)
        return self.rosters[team.id]

    def _row(self, team, day):
        plan = self.plans.get(team.id)
        return plan, self.rows.get((plan.id, day)) if plan else None

    def _resolve(self, ids):
        missing = {i for i in ids if i is not None and i not in self.players}
        if missing:
            self.players.update(_players_by_id(missing))
        return [self.players.get(i) for i in ids]

    def _pacer(self, team, vs):
        hand = FILL_VS_LHP if vs == LEFT else FILL_VS_RHP
        if (team.id, hand) not in self.pacers:
            self.pacers[(team.id, hand)] = depth_pacing.lineup_pacer(team, self.season, self.half, hand)
        return self.pacers[(team.id, hand)]

    def _is_capped(self, player_id):
        if player_id not in self.capped:
            player = self._resolve([player_id])[0]
            self.capped[player_id] = player is None or is_capped_batter(player, self.season)
        return self.capped[player_id]

    def _paced(self, game, team, stored, eligible, vs):
        """
        The card's lineup with the fill-ins' starts for the day. vs is the
        opposing starter's hand. Days read in order count each paced lineup
        toward the next one, so a plan page shows the split as it would play out.
        """
        pacer = self._pacer(team, vs)
        if not pacer:
            return list(stored)

        def available(player_id, position):
            player = self._resolve([player_id])[0]
            if player is None or player_id not in eligible or is_pitcher(player):
                return False
            if player.throws == LEFT and position in cards.LEFTY_BLOCKED_POSITIONS:
                return False
            return not self._is_capped(player_id)

        lineup = pacer.choose(stored, available)
        lineup = self._fill_open_spots(game, team, stored, lineup, pacer, eligible)
        if (team.id, game.id) not in self.paced_games:
            self.paced_games.add((team.id, game.id))
            pacer.record(lineup)
        return lineup

    def _load_cards(self, ids):
        if not hasattr(self, "_cards"):
            self._cards = {}
        missing = [player_id for player_id in ids if player_id not in self._cards]
        if not missing:
            return
        found = {
            row.player_id: row
            for row in models.Card.objects.filter(player_id__in=missing, season=self.season - 1)
        }
        for player_id in missing:
            self._cards[player_id] = found.get(player_id)

    def _fill_open_spots(self, game, team, stored, lineup, pacer, eligible):
        """
        A spot the depth chart left empty is filled from that chart, then
        from the bench and the rest of the roster. A position with no chart
        takes the best glove. A player already in the lineup is not seated again.
        """
        card = {entry["position"]: entry["player"] for entry in stored}
        plan, _ = self._row(team, game.day)
        resolved = [
            player
            for player in self._resolve(list(eligible))
            if player is not None and not is_pitcher(player)
        ]
        on_roster = {player.id: player for player in resolved}
        cards.load_played_positions(list(on_roster.values()), self.season - 1)
        bench_ids = [player_id for player_id in (plan.bench if plan else []) if player_id in on_roster]
        benched = set(bench_ids)
        others = [
            player.id
            for player in sorted(
                (player for player in resolved if player.id not in benched),
                key=lambda player: player.name,
            )
        ]
        candidates = bench_ids + others
        self._load_cards(candidates)

        def can_fill(player_id, position):
            player = on_roster.get(player_id)
            if player is None or self._is_capped(player_id):
                return False
            if player.throws == LEFT and position in cards.LEFTY_BLOCKED_POSITIONS:
                return False
            card_row = self._cards.get(player_id)
            if card_row is None or not card_row.hitter_rates:
                return False
            return cards.cannot_play(
                player,
                position,
                card_row.defense,
                cards.playing_primary(card_row, player),
                self.season,
            ) is None

        def defense_at(player_id, position):
            player = on_roster.get(player_id)
            card_row = self._cards.get(player_id)
            if player is None or card_row is None:
                return None
            return cards.slotted_runs(card_row.defense, cards.playing_primary(card_row, player), position)

        used = set()
        for entry in lineup:
            player_id = entry["player"]
            if player_id is not None and player_id not in used:
                used.add(player_id)
        filled = []
        claimed = set()
        for entry in lineup:
            player_id, position = entry["player"], entry["position"]
            if player_id is not None and player_id not in claimed:
                claimed.add(player_id)
                filled.append(entry)
                continue
            pick = depth_pacing.pick_replacement(
                position,
                chart=depth_pacing.chart_priority(pacer, card, position),
                candidates=candidates,
                used=used,
                available=can_fill,
                defense=defense_at,
            )
            if pick is None:
                fallback = card.get(position)
                if fallback is not None and fallback not in used:
                    pick = fallback
            if pick is not None:
                used.add(pick)
                claimed.add(pick)
            filled.append({"player": pick, "position": position})
        return filled

    def _card_for(self, plan, game, team, vs):
        """
        The lineup card this game plays. Home games use the half cards.
        A road game uses the remaining-away card for this hand when that
        card is filed, and the half card otherwise.
        """
        if not self._rosters(team).is_home(game):
            away = plan.away_lineup_vs_lhp if vs == LEFT else plan.away_lineup_vs_rhp
            if away:
                return away
        return plan.lineup_vs_lhp if vs == LEFT else plan.lineup_vs_rhp

    def _lineup(self, stored):
        players = self._resolve([e["player"] for e in stored])
        return [(p, e["position"]) for p, e in zip(players, stored) if p is not None]

    def _without_ineligible(self, game, team, stored, eligible, vs):
        """
        A lineup spot whose batter is not on this game's roster is open.
        Home games keep a player the half opened with. Road games drop a
        send-down. The open spot is filled from the bench and the rest of
        that game's roster when someone there can play it.
        """
        if not stored or all(entry.get("player") in eligible for entry in stored):
            return list(stored)
        opened = [
            entry if entry.get("player") in eligible else {"player": None, "position": entry["position"]}
            for entry in stored
        ]
        return self._fill_open_spots(game, team, list(stored), opened, self._pacer(team, vs), eligible)

    def live_side(self, game, team, opponent):
        """
        A team's sheet for a game from the plans as they stand now. The bench,
        pinch-hitter lists, defensive replacements and bullpen hold only
        that game's roster. unavailable holds the starter and batters who
        aren't on it. Home games play the filed lineup, rotation and bullpen.
        A road game drops a send-down, and an open spot is filled from that
        game's roster. The bench replaces a batter the card still names when
        the game opens (#164).
        """
        eligible = self._rosters(team).for_game(game)

        def on_roster(players):
            return [p for p in players if p is not None and p.id in eligible]

        plan, row = self._row(team, game.day)
        _, opponent_row = self._row(opponent, game.day)
        starter = row.starter if row else None
        opponent_starter = opponent_row.starter if opponent_row else None
        opponent_card = None
        if opponent_starter is not None:
            self._load_cards([opponent_starter.id])
            opponent_card = self._cards[opponent_starter.id]
        vs = lineup_hand(opponent_starter, opponent_card)
        manual = row.manual_lineup if row else None
        paced = False
        card = []
        if manual:
            stored = manual
        elif plan:
            card = self._card_for(plan, game, team, vs)
            stored = self._paced(game, team, card, eligible, vs)
        else:
            stored = []
        stored = self._without_ineligible(game, team, stored, eligible, vs)
        if plan and not manual:
            paced = stored != list(card)
        lineup = self._lineup(stored)
        closer = plan.closer if plan else None
        return {
            "team": team,
            "plan": plan,
            "starter": starter,
            "starter_manual": bool(row and row.manual_starter_id),
            "opponent_starter": opponent_starter,
            "vs": vs,
            "lineup_stored": list(stored),
            "lineup": lineup,
            "lineup_manual": bool(manual),
            "lineup_paced": paced,
            "unavailable": {p.id for p, _ in lineup if p.id not in eligible}
            | ({starter.id} if starter is not None and starter.id not in eligible else set()),
            "bench": on_roster(self._resolve(plan.bench)) if plan else [],
            "pinch_vs_rhp": on_roster(self._resolve(plan.pinch_vs_rhp)) if plan else [],
            "pinch_vs_lhp": on_roster(self._resolve(plan.pinch_vs_lhp)) if plan else [],
            "defensive_replacements": on_roster(self._resolve(plan.defensive_replacements)) if plan else [],
            "closer": closer if closer is not None and closer.id in eligible else None,
            "closer_backups": on_roster(self._resolve(plan.closer_backups)) if plan else [],
            "sirp": on_roster(self._resolve(plan.sirp)) if plan else [],
            "mirp": on_roster(self._resolve(plan.mirp)) if plan else [],
            "starter_hook": resolved_starter_hook(plan, starter),
            "reliever_hooks": reliever_hooks_for(plan, [
                pitcher.id
                for pitcher in (
                    ([closer] if closer is not None and closer.id in eligible else [])
                    + (on_roster(self._resolve(plan.closer_backups)) if plan else [])
                    + (on_roster(self._resolve(plan.sirp)) if plan else [])
                    + (on_roster(self._resolve(plan.mirp)) if plan else [])
                )
                if pitcher is not None
            ]),
            "bullpen_logic": plan.bullpen_logic if plan else models.HalfPlan.TRADITIONAL_PEN,
            "bullpen_rules": (plan.bullpen_rules or {}) if plan else {},
            "pinch_rate": plan.pinch_rate if plan else models.HalfPlan.AVERAGE,
            "defense_rate": plan.defense_rate if plan else models.HalfPlan.AVERAGE,
            "steal_rate": plan.steal_rate if plan else models.HalfPlan.AVERAGE,
            "extra_base_rate": plan.extra_base_rate if plan else models.HalfPlan.AVERAGE,
            "hold_runner": plan.hold_runner if plan else models.HalfPlan.HOLD_AUTO,
        }

    def opened_side(self, sheet, opponent_sheet, team):
        """A team's sheet for an opened game, read from the game's frozen copy."""
        starter, opponent_starter, closer = self._resolve(
            [sheet["starter"], opponent_sheet["starter"], sheet["closer"]]
        )
        sirp_ids, mirp_ids = sheet_relief_ids(sheet)
        return {
            "team": team,
            "plan": self.plans.get(team.id),
            "starter": starter,
            "starter_manual": sheet["starter_manual"],
            "opponent_starter": opponent_starter,
            "vs": sheet["vs"],
            "lineup_stored": sheet["lineup"],
            "lineup": self._lineup(sheet["lineup"]),
            "lineup_manual": sheet["lineup_manual"],
            "lineup_paced": sheet.get("lineup_paced", False),
            "unavailable": set(),
            "bench": self._resolve(sheet["bench"]),
            "pinch_vs_rhp": self._resolve(sheet.get("pinch_vs_rhp") or []),
            "pinch_vs_lhp": self._resolve(sheet.get("pinch_vs_lhp") or []),
            "defensive_replacements": self._resolve(sheet.get("defensive_replacements") or []),
            "closer": closer,
            "closer_backups": self._resolve(sheet.get("closer_backups") or []),
            "sirp": self._resolve(sirp_ids),
            "mirp": self._resolve(mirp_ids),
            "starter_hook": sheet.get("starter_hook", models.HalfPlan.NORMAL_HOOK),
            "reliever_hooks": sheet.get("reliever_hooks") or {},
            "bullpen_logic": sheet.get("bullpen_logic", models.HalfPlan.TRADITIONAL_PEN),
            "bullpen_rules": sheet.get("bullpen_rules") or {},
            "pinch_rate": sheet.get("pinch_rate", models.HalfPlan.AVERAGE),
            "defense_rate": sheet.get("defense_rate", models.HalfPlan.AVERAGE),
            "steal_rate": sheet.get("steal_rate", models.HalfPlan.AVERAGE),
            "extra_base_rate": sheet.get("extra_base_rate", models.HalfPlan.AVERAGE),
            "hold_runner": sheet.get("hold_runner", models.HalfPlan.HOLD_AUTO),
        }

    def sheet(self, game):
        """Both teams' sheets for a game: {"home": side, "road": side}."""
        home, road = game.series.home_team, game.series.road_team
        if game.opening_sheet:
            frozen = game.opening_sheet
            return {
                "home": self.opened_side(frozen["home"], frozen["road"], home),
                "road": self.opened_side(frozen["road"], frozen["home"], road),
            }
        return {
            "home": self.live_side(game, home, road),
            "road": self.live_side(game, road, home),
        }


def game_sheet(game):
    """Both teams' starters, lineups, bench, pinch hitters, defensive replacements, bullpen and computer-manager rates, frozen once the game opens."""
    slot = game.series.slot
    book = PlanBook(slot.season, slot.half, teams=[game.series.home_team, game.series.road_team])
    return book.sheet(game)


def _frozen_side(side):
    return {
        "team": side["team"].abbreviation,
        "starter": side["starter"].id if side["starter"] else None,
        "starter_manual": side["starter_manual"],
        "vs": side["vs"],
        "lineup": side["lineup_stored"],
        "lineup_manual": side["lineup_manual"],
        "lineup_paced": side.get("lineup_paced", False),
        "bench": [p.id for p in side["bench"] if p],
        "pinch_vs_rhp": [p.id for p in side["pinch_vs_rhp"] if p],
        "pinch_vs_lhp": [p.id for p in side["pinch_vs_lhp"] if p],
        "defensive_replacements": [p.id for p in side["defensive_replacements"] if p],
        "closer": side["closer"].id if side["closer"] else None,
        "closer_backups": [p.id for p in side.get("closer_backups") or [] if p],
        "sirp": [p.id for p in side["sirp"] if p],
        "mirp": [p.id for p in side["mirp"] if p],
        "starter_hook": side["starter_hook"],
        "reliever_hooks": side.get("reliever_hooks") or {},
        "bullpen_logic": side["bullpen_logic"],
        "bullpen_rules": side.get("bullpen_rules") or {},
        "pinch_rate": side.get("pinch_rate", models.HalfPlan.AVERAGE),
        "defense_rate": side.get("defense_rate", models.HalfPlan.AVERAGE),
        "steal_rate": side.get("steal_rate", models.HalfPlan.AVERAGE),
        "extra_base_rate": side.get("extra_base_rate", models.HalfPlan.AVERAGE),
        "hold_runner": side.get("hold_runner", models.HalfPlan.HOLD_AUTO),
    }


def sheet_relief_ids(sheet):
    """
    (single-inning ids, multi-inning ids) from a frozen sheet. A sheet filed
    with setup, middle and long relief keeps setup and middle as single-inning
    relief, in that order, and long relief as multi-inning. A sheet from when
    middle and long were one group keeps those arms as multi-inning relief.
    """
    if sheet is None:
        return [], []
    if "sirp" in sheet or "mirp" in sheet:
        return list(sheet.get("sirp") or []), list(sheet.get("mirp") or [])
    if "setup" in sheet or "middle" in sheet or "long_relief" in sheet:
        sirp = list(sheet.get("setup") or [])
        sirp += [player_id for player_id in (sheet.get("middle") or []) if player_id not in sirp]
        return sirp, list(sheet.get("long_relief") or [])
    return [], list(sheet.get("middle_long") or [])


def open_game(game):
    """
    Copy both teams' plans for the game's day onto the game, once. The road
    game (#164) calls this when it opens and copies the result into its log.
    Later plan edits never change an opened game. Returns the frozen sheet,
    which holds Player ids.
    """
    with transaction.atomic():
        game = (
            models.ScheduleGame.objects.select_for_update()
            .select_related("series__slot", "series__home_team", "series__road_team")
            .get(pk=game.pk)
        )
        if game.opened_at is not None:
            return game.opening_sheet
        # The half's first game to open fixes the rosters it started with.
        # An exhibition is not that game.
        if not game.exhibition:
            roster_moves.ensure_snapshot(game.series.slot.season, game.series.slot.half)
        sheet = game_sheet(game)
        game.opening_sheet = {key: _frozen_side(side) for key, side in sheet.items()}
        game.opened_at = timezone.now()
        game.save(update_fields=["opening_sheet", "opened_at", "last_modified"])
        return game.opening_sheet


def plan_rows(plan):
    """
    One row per game in the plan's half for the plan page: the day, the
    opponent, the team's sheet and whether the day can still be edited.
    """
    games = half_games(plan.team, plan.season, plan.half)
    opponents = {
        g.series.road_team if g.series.home_team_id == plan.team_id else g.series.home_team
        for g in games.values()
    }
    book = PlanBook(plan.season, plan.half, teams=[plan.team, *opponents])
    rows = []
    for day in sorted(games):
        game = games[day]
        is_home = game.series.home_team_id == plan.team_id
        sheet = book.sheet(game)
        rows.append(
            {
                "day": day,
                "game": game,
                "is_home": is_home,
                "opponent": game.series.road_team if is_home else game.series.home_team,
                "side": sheet["home"] if is_home else sheet["road"],
                "locked": is_locked(game),
            }
        )
    return rows


def player_line(player, season, position=None):
    """
    What the plan screen shows beside a name: the card's overall line, the
    defense number at the slotted position, and remaining usage. A missing
    card leaves the line empty.
    """
    card = card_for(player, season)
    line = None
    defense = None
    if card is not None:
        line = card.pitcher_line() if is_pitcher(player) else card.hitter_line()
        if position and position in (card.defense or {}):
            defense = card.defense[position]
    summary = usage.usage_summary(player, season)
    return {
        "player": player,
        "position": position,
        "card": card,
        "line": line,
        "defense": defense,
        "usage": summary,
        "capped": not is_pitcher(player) and summary["plate_appearances_left"] == 0,
    }


def is_capped_batter(player, season):
    """A batter with no plate appearances left. The plan flags him; the bench replaces him when the game opens."""
    return usage.usage_summary(player, season)["plate_appearances_left"] == 0
