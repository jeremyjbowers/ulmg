# ABOUTME: Test-setup defaults for setup_sim_season: picks each team's rotation, bullpen, lineups and bench from its 30-man.
# ABOUTME: These picks exist only so testers get a playable plan; managers' real plans go through the plan pages.

from ulmg import cards, models, plans, usage

# Everything in this module is for building a test season. None of it is a
# league rule, and nothing outside setup_sim_season should call it.
#
# The defaults, from the 30-man players who have a card for the season:
# - Rotation: the five pitchers with the most card-season starts (gs).
# - Closer: the bullpen arm with the most card-season saves (sv), then holds (hld).
# - SIRP: the next two by holds, then saves. One inning.
# - MIRP: every other bullpen pitcher, in the same order. More than one inning.
# - Lineups: the nine best hitters by card wrc_plus. The best eight who can
#   cover C, 1B, 2B, 3B, SS, LF, CF and RF field those positions, and the best
#   remaining bat is the DH. A position is playable only when he is qualified
#   there by the card rule: FanGraphs fielding innings in the three MLB
#   seasons ending at the card season, and innings at CF also qualify LF and
#   RF. A defensive-spectrum rating does not qualify him. With no innings in
#   that window he stays on the bench, or the open position is reported.
#   Batting order is by wrc_plus. Both lineup cards get the same nine, because
#   a card has one wrc_plus; the vs-LHP / vs-RHP choice on each day is still
#   made by the plan rules.
# - Bench: every other hitter, by wrc_plus.
# Ties go to the player whose name sorts first. A card without wrc_plus ranks
# below every card with one.

ROTATION_SIZE = 5
SIRP_ARMS = 2
FIELD_POSITIONS = [p for p in plans.LINEUP_POSITIONS if p != "DH"]


def _count(stats, key):
    try:
        return int(stats.get(key) or 0)
    except (TypeError, ValueError):
        return 0


def _hitter_rank(player, card):
    wrc_plus = card.wrc_plus if card.wrc_plus is not None else float("-inf")
    return (-wrc_plus, player.name, player.id)


def _allowed(played):
    """Positions the innings qualify, plus both corners when he played center field."""
    allowed = set(played)
    if "CF" in allowed:
        allowed.update(cards.CORNER_OUTFIELD)
    return allowed


def _playable(player, card, season):
    """
    Positions he is qualified to field. The card rule: innings in the three
    MLB seasons ending at the card season, with CF innings also qualifying
    both corners. A spectrum rating is not a position. No innings in that
    window qualifies nothing, so he is not slotted at an open spot.
    """
    played = cards.played_positions(player, season - 1)
    if not played:
        return []
    allowed = _allowed(played)
    primary = cards.playing_primary(card, player)
    defense = card.defense
    return [
        position
        for position in FIELD_POSITIONS
        if position in allowed and not cards.cannot_play(player, position, defense, primary, season)
    ]


def _fielders(hitters, hitter_cards, season):
    """
    The best hitters who can cover the eight field positions, as
    {position: player}. Hitters are taken best first; each one joins when
    the players already chosen can be rearranged to make room for him.
    A hitter stays out of a spot he is not qualified to play.
    """
    assigned = {}

    def place(player, tried):
        for position in _playable(player, hitter_cards[player.id], season):
            if position in tried:
                continue
            tried.add(position)
            holder = assigned.get(position)
            if holder is None or place(holder, tried):
                assigned[position] = player
                return True
        return False

    for player in hitters:
        if len(assigned) == len(FIELD_POSITIONS):
            break
        place(player, set())
    return assigned


def _lineup(hitters, hitter_cards, season):
    """The default lineup entries from hitters ranked best first, and its problems."""
    cards.load_played_positions(hitters, season - 1)
    assigned = _fielders(hitters, hitter_cards, season)
    problems = [
        f"No hitter with a card can play {position}."
        for position in FIELD_POSITIONS
        if position not in assigned
    ]
    position_of = {player.id: position for position, player in assigned.items()}
    designated = next((p for p in hitters if p.id not in position_of), None)
    if designated is None:
        problems.append("Too few hitters with cards for a designated hitter.")
    else:
        position_of[designated.id] = "DH"

    batting = [p for p in hitters if p.id in position_of]
    entries = [
        {"order": i + 1, "player": player, "position": position_of[player.id]}
        for i, player in enumerate(batting)
    ]
    return entries, problems


def default_plan(team, season):
    """
    The test-setup plan fields for a team's 30-man, ready for plans.fill_plan,
    and the problems found picking them: players without a card (left out)
    and positions nobody can fill.
    """
    problems = []
    carded = {}
    for player in plans.thirty_man(team):
        card = plans.card_for(player, season)
        if card is None:
            problems.append(f"No card for {player.name}; left out of the plan.")
        else:
            carded[player.id] = (player, card)

    pitchers = [player for player, _ in carded.values() if plans.can_pitch(player)]
    pitch_stats = {p.id: usage.card_stats(p, season)[1] for p in pitchers}

    starters = sorted(
        (p for p in pitchers if _count(pitch_stats[p.id], "gs") > 0),
        key=lambda p: (-_count(pitch_stats[p.id], "gs"), p.name, p.id),
    )
    rotation = starters[:ROTATION_SIZE]
    if len(rotation) < ROTATION_SIZE:
        problems.append(
            f"Only {len(rotation)} pitchers with card-season starts; the rotation has {len(rotation)}."
        )

    bullpen = [p for p in pitchers if p not in rotation]
    blocked = usage.starts_only_ids(bullpen, season - 1)
    for player in bullpen:
        if player.id in blocked:
            problems.append(
                f"{player.name} has not pitched in relief in the last {usage.QUALIFYING_YEARS} years, "
                "so he cannot be in the bullpen."
            )
    bullpen = [p for p in bullpen if p.id not in blocked]
    by_saves = sorted(
        bullpen,
        key=lambda p: (-_count(pitch_stats[p.id], "sv"), -_count(pitch_stats[p.id], "hld"), p.name, p.id),
    )
    closer = by_saves[0] if by_saves else None
    by_holds = sorted(
        (p for p in bullpen if p != closer),
        key=lambda p: (-_count(pitch_stats[p.id], "hld"), -_count(pitch_stats[p.id], "sv"), p.name, p.id),
    )

    hitter_cards = {pid: card for pid, (player, card) in carded.items() if not plans.is_pitcher(player)}
    hitters = sorted(
        (player for player, _ in carded.values() if player.id in hitter_cards),
        key=lambda p: _hitter_rank(p, hitter_cards[p.id]),
    )
    lineup, lineup_problems = _lineup(hitters, hitter_cards, season)
    problems += lineup_problems
    in_lineup = {entry["player"].id for entry in lineup}

    fields = {
        "rotation": rotation,
        "closer": closer,
        "sirp": by_holds[:SIRP_ARMS],
        "mirp": by_holds[SIRP_ARMS:],
        "bench": [p for p in hitters if p.id not in in_lineup],
        "lineup_vs_lhp": lineup,
        "lineup_vs_rhp": [dict(entry) for entry in lineup],
    }
    return fields, problems


def fill_season_plans(season, halves):
    """
    Replace the season's half plans with the test-setup defaults for every
    team, filling the given halves through plans.fill_plan. The starter MIRP
    slot is left empty, and a starter with no relief appearance stays out of
    the bullpen. The second half is filled whatever half the league settings
    have open. Returns [(team, {half: problems}, setup problems)] in team order.
    """
    models.HalfPlan.objects.filter(season=season).delete()
    results = []
    for team in models.Team.objects.order_by("abbreviation"):
        fields, problems = default_plan(team, season)
        by_half = {}
        for half in halves:
            plan = plans.plan_for(team, season, half)
            by_half[half] = plans.fill_plan(plan, ignore_half_lock=(half == 2), **fields)
        results.append((team, by_half, problems))
    return results
