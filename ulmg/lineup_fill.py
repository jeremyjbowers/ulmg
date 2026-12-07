# ABOUTME: Fills both lineup cards and the position depth chart from the current roster.
# ABOUTME: A strategy orders the nine batters by a stat the cards and rate lines already store.

from django.db import transaction

from ulmg import cards, depth, models, plans, roster_moves, usage

# What the Computer page offers. The note is the ordering rule, in the words a manager reads.
STRATEGIES = (
    (
        "traditional",
        "Traditional",
        "Speed and defense decide the other seven spots. The two best power hitters bat third and fourth, "
        "and the bigger bat bats cleanup.",
    ),
    (
        "offense-heavy",
        "Offense-heavy",
        "The best bats play, from the highest on-base plus slugging to the lowest.",
    ),
    (
        "defense-heavy",
        "Defense-heavy",
        "The best gloves play, best defender first. The designated hitter bats last.",
    ),
    (
        "sabermetric",
        "Sabermetric",
        "On-base percentage toward the top of the lineup, highest first.",
    ),
    (
        "optimal",
        "Optimal",
        "The most valuable players to the club, by wins above replacement, from the top of the lineup down.",
    ),
)

_STRATEGY_VALUES = {value for value, _label, _note in STRATEGIES}


def strategy_choices():
    """The words a refused strategy names."""
    values = [value for value, _label, _note in STRATEGIES]
    return ", ".join(values[:-1]) + " or " + values[-1]


def fill(plan, strategy):
    """
    Write both lineup cards and the nine position rows of the depth chart.

    The same nine hitters start both cards, at the same positions. Against a
    left-handed starter the batting order uses the vs-left rate line, and
    against a right-handed starter the vs-right line, falling back to the
    overall card. The rotation, the bullpen and any start or bullpen-inning
    rows on the depth chart stay as they are.
    """
    if strategy not in _STRATEGY_VALUES:
        raise plans.PlanError([f"Pick a lineup strategy: {strategy_choices()}."])
    if not plans.is_open(plan.half):
        raise plans.PlanError([plans.closed_message(plan.half)])

    hitters = _roster_hitters(plan)
    if len(hitters) < plans.LINEUP_SIZE:
        raise plans.PlanError([
            f"The current roster has {len(hitters)} hitters who can be on the lineup cards. A lineup needs nine."
        ])
    cards_by_id, wars = _cards_and_wars(hitters, plan.season)

    def score_at(player, position):
        return _score(player, position, strategy, cards_by_id, wars, plan.season)

    assigned = _assign(hitters, score_at)
    if assigned is None:
        raise plans.PlanError([
            "The current roster cannot fill a lineup. It needs nine hitters who can cover every position, including a catcher."
        ])

    vs_rhp = _batting_order(assigned, strategy, "R", cards_by_id, wars)
    vs_lhp = _batting_order(assigned, strategy, "L", cards_by_id, wars)
    with transaction.atomic():
        plans.save_lineups(
            plan,
            lineup_vs_lhp=_entries(vs_lhp),
            lineup_vs_rhp=_entries(vs_rhp),
        )
        try:
            _write_depth(plan.team, plan.season, assigned)
        except depth.DepthError as error:
            raise plans.PlanError(error.errors)
    return plan


def _roster_hitters(plan):
    """
    Hitters who can be written onto the lineup cards today.

    While a home game is still unopened, a call-up cannot be on a card,
    so the fill uses the home roster. Otherwise it uses the roster as it stands.
    """
    rosters = roster_moves.HalfRosters(plan.team, plan.season, plan.half)
    games = plans.half_games(plan.team, plan.season, plan.half)
    home_left = any(
        game.series.home_team_id == plan.team.id and not plans.is_locked(game)
        for game in games.values()
    )
    ids = rosters.home if home_left else rosters.road
    return plans.lineup_hitters(ids, plan.season)


def _cards_and_wars(players, season):
    cards.load_played_positions(players, season - 1)
    cards_by_id = {
        card.player_id: card
        for card in models.Card.objects.filter(
            player_id__in=[player.id for player in players],
            season=season - 1,
        )
    }
    stats = usage.card_stats_by_player(players, season)
    wars = {player.id: _number((stats.get(player.id) or ({}, {}))[0].get("war")) for player in players}
    return cards_by_id, wars


def _assign(players, score_at):
    """
    One player per lineup position, maximizing the strategy's score.

    The score is a tuple of stats the site already stores, highest first.
    Later fields only break a tie. An empty result means the roster cannot cover every position.
    """
    positions = plans.LINEUP_POSITIONS
    # mask -> (score tuple, ((player, position), ...)). The empty mask is the start.
    found = {0: ((), ())}
    for player in sorted(players, key=lambda item: item.id):
        snapshot = list(found.items())
        for mask, (score, assignment) in snapshot:
            for bit, position in enumerate(positions):
                if mask & (1 << bit):
                    continue
                value = score_at(player, position)
                if value is None:
                    continue
                combined = value if not score else tuple(left + right for left, right in zip(score, value))
                chosen = assignment + ((player, position),)
                nxt = mask | (1 << bit)
                old = found.get(nxt)
                if old is None or combined > old[0]:
                    found[nxt] = (combined, chosen)
    full = found.get((1 << len(positions)) - 1)
    if full is None:
        return None
    return list(full[1])


def _score(player, position, strategy, cards_by_id, wars, season):
    """How this strategy values him at one position, or None when he cannot play it."""
    card = cards_by_id.get(player.id)
    if cards.cannot_play(
        player,
        position,
        card.defense if card is not None else None,
        cards.playing_primary(card, player),
        season,
    ):
        return None
    bonus = 1.0 if position == cards.playing_primary(card, player) else 0.0
    if strategy in ("traditional", "defense-heavy"):
        runs = _runs(card, player, position)
        if strategy == "traditional":
            return (runs, _speed(card) or 0.0, bonus)
        return (runs, bonus)
    if strategy == "offense-heavy":
        return (_ops(_line(card, None)) or 0.0, bonus)
    if strategy == "sabermetric":
        return (_obp(_line(card, None)) or 0.0, bonus)
    return (wars.get(player.id) or 0.0, bonus)


def _batting_order(assigned, strategy, hand, cards_by_id, wars):
    """The nine (player, position) pairs in the batting order for one starter's hand."""
    if strategy == "traditional":
        return _traditional_order(assigned, hand, cards_by_id)
    if strategy == "defense-heavy":
        return sorted(assigned, key=lambda item: _glove_key(item, cards_by_id))
    if strategy == "offense-heavy":
        return sorted(assigned, key=lambda item: _rate_key(item, cards_by_id, hand, _ops))
    if strategy == "sabermetric":
        return sorted(assigned, key=lambda item: _rate_key(item, cards_by_id, hand, _obp))
    return sorted(assigned, key=lambda item: _value_key(item, wars))


def _traditional_order(assigned, hand, cards_by_id):
    """The two best power hitters bat fourth and third. Speed, then the glove, orders the rest."""
    ranked = sorted(assigned, key=lambda item: _power_key(item, cards_by_id, hand))
    fourth, third = ranked[0], ranked[1]
    taken = {fourth[0].id, third[0].id}
    rest = sorted(
        (item for item in assigned if item[0].id not in taken),
        key=lambda item: _speed_key(item, cards_by_id),
    )
    return [rest[0], rest[1], third, fourth, *rest[2:]]


def _power_key(item, cards_by_id, hand):
    """Best isolated power first. A faster runner wins a tie, then the lower id."""
    player, _position = item
    card = cards_by_id.get(player.id)
    return _rank(_iso(_line(card, hand))) + _rank(_speed(card)) + (player.id,)


def _speed_key(item, cards_by_id):
    """Fastest first, then the better glove at the position he is playing."""
    player, position = item
    card = cards_by_id.get(player.id)
    runs = None if position == "DH" else _runs(card, player, position)
    return _rank(_speed(card)) + _rank(runs) + (player.id,)


def _rank(value):
    """Missing last, otherwise larger first. The caller appends the player id."""
    if value is None:
        return (1, 0.0)
    return (0, -float(value))


def _glove_key(item, cards_by_id):
    """Best glove first. The designated hitter, who has no glove, bats last."""
    player, position = item
    if position == "DH":
        return (1, 0.0, player.id)
    return (0,) + _higher_first(_runs(cards_by_id.get(player.id), player, position), player.id)


def _rate_key(item, cards_by_id, hand, measure):
    player, _position = item
    return _higher_first(measure(_line(cards_by_id.get(player.id), hand)), player.id)


def _value_key(item, wars):
    player, _position = item
    return _higher_first(wars.get(player.id), player.id)


def _higher_first(value, player_id):
    """A sort key: a missing number last, otherwise larger first, then the lower id."""
    if value is None:
        return (1, 0.0, player_id)
    return (0, -float(value), player_id)


def _entries(order):
    return [
        {"order": index, "player": player, "position": position}
        for index, (player, position) in enumerate(order, start=1)
    ]


def _write_depth(team, season, assigned):
    """The nine starters, each unlimited at his position. Starts and bullpen innings stay."""
    chart = depth.ensure(team, season)
    chart.assignments.filter(bucket__in=plans.LINEUP_POSITIONS).delete()
    for player, position in assigned:
        depth.add_player(chart, player, position, None, True)


def _line(card, hand):
    """The slash line for one starter's hand. No split falls back to the overall card."""
    if card is None:
        return None
    rates = card.hitter_rates
    if hand == "L" and card.hitter_rates_vs_lhp:
        rates = card.hitter_rates_vs_lhp
    elif hand == "R" and card.hitter_rates_vs_rhp:
        rates = card.hitter_rates_vs_rhp
    return models.Card._hitter_line_from(rates)


def _runs(card, player, position):
    """Defensive runs at a position, as the card already rates him. The DH spot has none."""
    if position == "DH":
        return 0.0
    if card is None:
        return 0.0
    runs = cards.slotted_runs(card.defense, cards.playing_primary(card, player), position)
    if runs is None:
        return 0.0
    return float(runs)


def _speed(card):
    if card is None or card.spd is None:
        return None
    return float(card.spd)


def _obp(line):
    if not line:
        return None
    return line.get("obp")


def _ops(line):
    """On-base percentage plus slugging, the same two numbers the card's slash line shows."""
    if not line or line.get("obp") is None or line.get("slg") is None:
        return None
    return line["obp"] + line["slg"]


def _iso(line):
    """Isolated power: slugging minus average, both from the card's slash line."""
    if not line or line.get("slg") is None or line.get("avg") is None:
        return None
    return line["slg"] - line["avg"]


def _number(value):
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None
