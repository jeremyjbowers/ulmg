# ABOUTME: Club-manager reads and writes for the Game tab.
# ABOUTME: Lineups, rotation, bullpen, the computer manager, and roster moves call the page's own functions.
from ulmg import bullpen_depth, computer_manager, league, models, plans, reverse_splits, roster_moves, utils
from ulmg.mcp_app import serializers


class ManagerError(Exception):
    """A game-tab change the caller can correct, with an HTTP status."""

    def __init__(self, message, status=400, errors=None):
        super().__init__(message)
        self.message = message
        self.status = status
        self.errors = list(errors) if errors is not None else [message]


_LINEUP_DENIED = "Only this team's owner and the commissioner can edit its lineups."
_ROTATION_DENIED = "Only this team's owner and the commissioner can set the rotation."
_BULLPEN_DENIED = "Only this team's owner and the commissioner can set the bullpen."
_COMPUTER_DENIED = "Only this team's owner and the commissioner can set the computer manager."
_MOVE_DENIED = "Only this team's owner and the commissioner can make its roster moves."


def _whole(value, name):
    if value in (None, ""):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ManagerError(f"{name} must be a whole number") from None


def _season(season):
    parsed = _whole(season, "season")
    return utils.league_season() if parsed is None else parsed


def _half(half):
    parsed = _whole(half, "half")
    if parsed is None:
        return plans.current_half()
    if parsed not in plans.HALVES:
        raise ManagerError("A season has two halves.", status=404)
    return parsed


def _team(abbreviation, owner):
    if abbreviation:
        team = models.Team.objects.filter(abbreviation__iexact=str(abbreviation).strip()).first()
        if team is None:
            raise ManagerError(f"No team {abbreviation}", status=404)
        return team
    team = owner.team() if owner is not None else None
    if team is None:
        raise ManagerError("No team given and this owner has no team", status=404)
    return team


def _scope(owner, abbreviation, season, half):
    return _team(abbreviation, owner), _season(season), _half(half)


def _editor(owner, team, message):
    user = owner.user if owner is not None else None
    if user is None or not plans.can_edit(user, team):
        raise ManagerError(message, status=403)


def _plan(team, season, half):
    found = plans.find_plan(team, season, half)
    if found is not None:
        return found
    return models.HalfPlan(team=team, season=season, half=half)


def _can_edit(owner, team):
    user = owner.user if owner is not None else None
    return bool(user is not None and plans.can_edit(user, team))


def _pages(team, season, half):
    abbr = team.abbreviation.lower()
    base = f"/teams/{abbr}/plan/{half}/{season}"
    return {
        "lineups": f"{base}/",
        "lineups_edit": f"{base}/edit/",
        "rotation": f"{base}/rotation/",
        "bullpen": f"{base}/bullpen/",
        "computer": f"{base}/computer/",
        "roster": f"{base}/roster/",
        "schedule": f"/teams/{abbr}/schedule/{season}/",
    }


def _player(player):
    if player is None:
        return None
    return {
        "id": player.id,
        "name": player.name,
        "position": player.position,
        "bats": player.bats,
        "throws": player.throws,
        "team": player.team.abbreviation if player.team_id else None,
        "on_mlb_30man": bool(player.is_ulmg_mlb_roster),
        "on_aaa": bool(player.is_ulmg_aaa_roster),
    }


def _by_name(players):
    def key(player):
        return ((player.last_name or "").casefold(), (player.first_name or "").casefold(), player.pk or 0)

    return sorted(players, key=key)


def _ids(values, name):
    """A list of player ids, or None when the caller left the list out."""
    if values is None:
        return None
    if isinstance(values, (str, int)) or not isinstance(values, (list, tuple)):
        raise ManagerError(f"{name} must be a list of player ids")
    ids = []
    for value in values:
        parsed = _whole(value, name)
        if parsed is None:
            raise ManagerError(f"{name} must be a list of player ids")
        ids.append(parsed)
    return ids


def _one_id(value, name):
    if value in (None, ""):
        return None
    parsed = _whole(value, name)
    if parsed is None:
        raise ManagerError(f"{name} must be a player id")
    return parsed


def _players(ids):
    return models.Player.objects.in_bulk([pk for pk in ids if pk is not None])


def _raise_plan(error):
    raise ManagerError(" ".join(error.errors), errors=error.errors) from error


def _stored_cards(stored):
    players = _players(entry.get("player") for entry in stored or [])
    rows = []
    for order, entry in enumerate(stored or [], start=1):
        player = players.get(entry.get("player"))
        rows.append({
            "order": order,
            "player": _player(player) or {"id": entry.get("player"), "name": None},
            "position": entry.get("position"),
        })
    return rows


def _listed(ids):
    players = _players(ids or [])
    return [_player(players[pk]) for pk in (ids or []) if pk in players]


def lineup_entries(rows, label):
    """
    Editor rows as the dicts save_lineups expects.

    A row without a player is skipped, the same as the lineup form. An unknown
    player or a missing batting order is the form's error and stops the save.
    """
    if rows is None:
        return None, []
    if not isinstance(rows, (list, tuple)):
        return [], [f"{label}: each batter needs a player and a batting order."]
    pending = []
    errors = []
    for row in rows:
        if not isinstance(row, dict):
            errors.append(f"{label}: each batter needs a player and a batting order.")
            continue
        player_id = row.get("player_id", row.get("player"))
        if isinstance(player_id, dict):
            player_id = player_id.get("id")
        if player_id in (None, ""):
            continue
        player_id = _whole(player_id, "player_id")
        order = _whole(row.get("order"), "order")
        position = row.get("position") or ""
        if player_id is None or order is None:
            errors.append(f"{label}: each batter needs a player and a batting order.")
            continue
        pending.append((order, player_id, position))
    players = _players(player_id for _, player_id, _ in pending)
    entries = []
    for order, player_id, position in pending:
        player = players.get(player_id)
        if player is None:
            errors.append(f"{label}: each batter needs a player and a batting order.")
            continue
        entries.append({"order": order, "player": player, "position": position})
    return entries, errors


def _order(ids, label):
    """Players for a pinch or defensive-replacement list. None keeps the plan's list."""
    parsed = _ids(ids, label)
    if parsed is None:
        return None, []
    players = _players(parsed)
    found = []
    errors = []
    for player_id in parsed:
        player = players.get(player_id)
        if player is None:
            errors.append(f"{label}: that player is not a player.")
            continue
        found.append(player)
    return found, errors


def _common(owner, team, season, half):
    pages = _pages(team, season, half)
    return {
        "team": serializers.team_brief(team),
        "season": season,
        "half": half,
        "is_open": plans.is_open(half),
        "can_edit": _can_edit(owner, team),
        "pages": pages,
    }


def get_lineup(owner, abbreviation=None, season=None, half=None):
    """The lineup cards, hook, and pinch and defensive lists the Lineups page shows."""
    team, season, half = _scope(owner, abbreviation, season, half)
    plan = plans.find_plan(team, season, half)
    pages = _pages(team, season, half)
    stored = plan if plan is not None else models.HalfPlan()
    return {
        **_common(owner, team, season, half),
        "page": pages["lineups"],
        "edit_page": pages["lineups_edit"],
        "starter_hook": stored.starter_hook or models.HalfPlan.NORMAL_HOOK,
        "lineup_vs_lhp": _stored_cards(stored.lineup_vs_lhp),
        "lineup_vs_rhp": _stored_cards(stored.lineup_vs_rhp),
        "pinch_vs_rhp": _listed(stored.pinch_vs_rhp),
        "pinch_vs_lhp": _listed(stored.pinch_vs_lhp),
        "defensive_replacements": _listed(stored.defensive_replacements),
    }


def set_lineup(
    owner, *, abbreviation=None, season=None, half=None, lineup_vs_lhp=None, lineup_vs_rhp=None,
    starter_hook=None, pinch_vs_rhp=None, pinch_vs_lhp=None, defensive_replacements=None, clear=None,
):
    """Save both lineup cards, or clear one of them, the way the lineup editor does."""
    team, season, half = _scope(owner, abbreviation, season, half)
    _editor(owner, team, _LINEUP_DENIED)
    plan = _plan(team, season, half)
    if clear:
        try:
            plans.clear_lineup(plan, clear)
        except plans.PlanError as error:
            _raise_plan(error)
        payload = get_lineup(owner, abbreviation=team.abbreviation, season=season, half=half)
        payload["saved"] = True
        return payload
    if lineup_vs_lhp is None or lineup_vs_rhp is None:
        raise ManagerError("lineup_vs_lhp and lineup_vs_rhp are required")

    left, left_errors = lineup_entries(lineup_vs_lhp, "Lineup vs LHP")
    right, right_errors = lineup_entries(lineup_vs_rhp, "Lineup vs RHP")
    pinch_right, pinch_right_errors = _order(pinch_vs_rhp, "Pinch vs RHP")
    pinch_left, pinch_left_errors = _order(pinch_vs_lhp, "Pinch vs LHP")
    defense, defense_errors = _order(defensive_replacements, "Defensive replacements")
    errors = left_errors + right_errors + pinch_right_errors + pinch_left_errors + defense_errors
    if errors:
        raise ManagerError(" ".join(errors), errors=errors)
    try:
        plans.save_lineups(
            plan,
            lineup_vs_lhp=left or [],
            lineup_vs_rhp=right or [],
            starter_hook=starter_hook,
            pinch_vs_rhp=pinch_right,
            pinch_vs_lhp=pinch_left,
            defensive_replacements=defense,
        )
    except plans.PlanError as error:
        _raise_plan(error)
    payload = get_lineup(owner, abbreviation=team.abbreviation, season=season, half=half)
    payload["saved"] = True
    return payload


def get_rotation(owner, abbreviation=None, season=None, half=None):
    """The rotation and each starter's hook, as the Rotation page shows them."""
    team, season, half = _scope(owner, abbreviation, season, half)
    plan = plans.find_plan(team, season, half)
    pages = _pages(team, season, half)
    ids = list(plan.rotation) if plan is not None else []
    players = _players(ids)
    hooks = dict(plan.starter_hooks or {}) if plan is not None else {}
    return {
        **_common(owner, team, season, half),
        "page": pages["rotation"],
        "schedule_page": pages["schedule"],
        "starter_hook": (plan.starter_hook if plan is not None else None) or models.HalfPlan.NORMAL_HOOK,
        "rotation": [_starter(players[pk], season) for pk in ids if pk in players],
        "starter_hooks": {str(key): value for key, value in hooks.items()},
    }


def _starter(player, season):
    """
    A rotation entry: the player, plus his engine card's platoon gap (wOBA points
    an opposite-side hitter gains over a same-side one; negative is reverse) and
    whether it plays reverse, so opponents face their other lineup card.
    """
    card = plans.card_for(player, season)
    gap = reverse_splits.platoon_gap(card, player.throws)
    return {
        **_player(player),
        "platoon_gap": round(gap * 1000) if gap is not None else None,
        "plays_reverse": reverse_splits.plays_reverse(card, player.throws),
    }


def set_rotation(owner, *, abbreviation=None, season=None, half=None, rotation=None, starter_hooks=None):
    """Push a rotation onto the schedule, the way the Rotation page does."""
    team, season, half = _scope(owner, abbreviation, season, half)
    _editor(owner, team, _ROTATION_DENIED)
    ids = _ids(rotation, "rotation") or []
    players = _players(ids)
    if any(player_id not in players for player_id in ids):
        raise ManagerError("That starter is not a player.")
    plan = _plan(team, season, half)
    try:
        warnings = plans.push_rotation(
            plan, [players[player_id] for player_id in ids], starter_hooks=starter_hooks,
        )
    except plans.PlanError as error:
        _raise_plan(error)
    payload = get_rotation(owner, abbreviation=team.abbreviation, season=season, half=half)
    payload["saved"] = True
    payload["warnings"] = list(warnings or [])
    return payload


def _arms(closer_id, sirp_ids, mirp_ids):
    """Players for the three bullpen roles. An unknown id is the page's error."""
    closer_id = _one_id(closer_id, "closer")
    sirp_ids = _ids(sirp_ids, "sirp") or []
    mirp_ids = _ids(mirp_ids, "mirp") or []
    players = _players([closer_id, *sirp_ids, *mirp_ids])
    if any(player_id not in players for player_id in [closer_id, *sirp_ids, *mirp_ids] if player_id):
        raise ManagerError("That pitcher is not a player.")
    return (
        players.get(closer_id),
        [players[player_id] for player_id in sirp_ids],
        [players[player_id] for player_id in mirp_ids],
    )


def get_bullpen(owner, abbreviation=None, season=None, half=None):
    """Closer, single-inning relief, and multi-inning relief, as the Bullpen page shows them."""
    team, season, half = _scope(owner, abbreviation, season, half)
    plan = plans.find_plan(team, season, half)
    pages = _pages(team, season, half)
    closer = plan.closer if plan is not None else None
    return {
        **_common(owner, team, season, half),
        "page": pages["bullpen"],
        "closer": _player(closer),
        "closer_backups": _listed(plan.closer_backups if plan is not None else []),
        "sirp": _listed(plan.sirp if plan is not None else []),
        "mirp": _listed(plan.mirp if plan is not None else []),
        "reliever_hooks": {
            str(key): value for key, value in ((plan.reliever_hooks or {}) if plan is not None else {}).items()
        },
        "innings": _bullpen_innings(plan),
    }


def _bullpen_innings(plan):
    """The Bullpen page's innings coverage: what the pen owes this half and each group's share, in innings."""
    if plan is None or plan.pk is None:
        return None
    coverage = bullpen_depth.describe(plan)
    return {
        "usage": coverage.logic,
        "pen_needs": bullpen_depth.innings(coverage.need),
        "covered_in_group": bullpen_depth.innings(coverage.covered),
        "spare": bullpen_depth.innings(coverage.spare),
        "short": bullpen_depth.innings(coverage.short),
        "groups": [
            {
                "group": group.name,
                "target": bullpen_depth.innings(group.target),
                "covered": bullpen_depth.innings(group.covered),
                "percent": group.percent,
                "arms": [
                    {
                        "id": arm.player,
                        "innings": bullpen_depth.innings(arm.give),
                        "spare": bullpen_depth.innings(arm.spare),
                    }
                    for arm in group.arms
                ],
            }
            for group in coverage.groups.values()
        ],
    }


def set_bullpen(
    owner, *, abbreviation=None, season=None, half=None, closer=None, sirp=None, mirp=None, reliever_hooks=None,
    closer_backups=None,
):
    """
    Save the three bullpen roles and each reliever's hook. Usage stays on the
    computer manager. closer_backups left out keeps the backups filed.
    """
    team, season, half = _scope(owner, abbreviation, season, half)
    _editor(owner, team, _BULLPEN_DENIED)
    closer_player, sirp_players, mirp_players = _arms(closer, sirp, mirp)
    backups = None
    backup_ids = _ids(closer_backups, "closer_backups")
    if backup_ids is not None:
        found = _players(backup_ids)
        if any(player_id not in found for player_id in backup_ids):
            raise ManagerError("That pitcher is not a player.")
        backups = [found[player_id] for player_id in backup_ids]
    plan = _plan(team, season, half)
    try:
        warnings = plans.save_bullpen(
            plan,
            closer=closer_player,
            sirp=sirp_players,
            mirp=mirp_players,
            reliever_hooks=reliever_hooks,
            closer_backups=backups,
        )
    except plans.PlanError as error:
        _raise_plan(error)
    payload = get_bullpen(owner, abbreviation=team.abbreviation, season=season, half=half)
    payload["saved"] = True
    payload["warnings"] = list(warnings or [])
    return payload


def _rate(kind, value):
    selected = value or models.HalfPlan.AVERAGE
    return {
        "value": selected,
        "label": dict(models.HalfPlan.TENDENCY_CHOICES).get(selected, selected),
        "note": computer_manager.describe_tendency(kind, selected),
    }


def _hold(value):
    selected = value or models.HalfPlan.HOLD_AUTO
    return {
        "value": selected,
        "label": dict(models.HalfPlan.HOLD_RUNNER_CHOICES).get(selected, selected),
        "note": computer_manager.describe_hold(selected),
    }


def get_computer(owner, abbreviation=None, season=None, half=None):
    """Bullpen usage, the four rates and the hold on first, as the Computer page shows them."""
    team, season, half = _scope(owner, abbreviation, season, half)
    plan = plans.find_plan(team, season, half)
    pages = _pages(team, season, half)
    logic = (plan.bullpen_logic if plan is not None else None) or models.HalfPlan.TRADITIONAL_PEN
    rules = (plan.bullpen_rules or {}) if plan is not None else {}
    labels = dict(models.HalfPlan.BULLPEN_LOGIC_CHOICES)
    return {
        **_common(owner, team, season, half),
        "page": pages["computer"],
        "bullpen_logic": logic,
        "bullpen_logic_label": labels.get(logic, logic),
        "bullpen_logic_note": computer_manager.describe_bullpen_logic(logic, rules),
        "bullpen_rules": rules,
        "pinch_rate": _rate("pinch_rate", plan.pinch_rate if plan is not None else None),
        "defense_rate": _rate("defense_rate", plan.defense_rate if plan is not None else None),
        "steal_rate": _rate("steal_rate", plan.steal_rate if plan is not None else None),
        "extra_base_rate": _rate("extra_base_rate", plan.extra_base_rate if plan is not None else None),
        "hold_runner": _hold(plan.hold_runner if plan is not None else None),
    }


def set_computer(
    owner, *, abbreviation=None, season=None, half=None, bullpen_logic=None, bullpen_rules=None,
    pinch_rate=None, defense_rate=None, steal_rate=None, extra_base_rate=None, form=None,
    hold_runner=None,
):
    """
    Save bullpen usage, the four rates and the hold on first, the way the Computer page does.

    A rate, a hold or a logic of None keeps the plan's. Advanced usage takes
    bullpen_rules, the stored shape, or form, the adv_* fields the page posts.
    """
    team, season, half = _scope(owner, abbreviation, season, half)
    _editor(owner, team, _COMPUTER_DENIED)
    logic = bullpen_logic
    if logic is None and form is not None:
        logic = form.get("bullpen_logic") or None
    rules = bullpen_rules
    if logic == models.HalfPlan.ADVANCED_PEN and rules is None and form is not None:
        rules, rule_errors = computer_manager.rules_from_post(form)
        if rule_errors:
            raise ManagerError(" ".join(rule_errors), errors=rule_errors)
    plan = _plan(team, season, half)
    try:
        plans.save_manager(
            plan,
            bullpen_logic=logic,
            bullpen_rules=rules,
            pinch_rate=pinch_rate,
            defense_rate=defense_rate,
            steal_rate=steal_rate,
            extra_base_rate=extra_base_rate,
            hold_runner=hold_runner,
        )
    except plans.PlanError as error:
        _raise_plan(error)
    payload = get_computer(owner, abbreviation=team.abbreviation, season=season, half=half)
    payload["saved"] = True
    return payload


def _move_brief(move, games_left):
    return {
        "id": move.id,
        "season": move.season,
        "half": move.half,
        "made_at": move.made_at,
        "stay_games": move.stay_games,
        "games_left": games_left,
        "player_up": _player(move.player_up),
        "player_down": _player(move.player_down),
    }


def _roster_column(team, players, reason, season):
    return [
        {"player": _player(player), "reason": reason(team, player, season)}
        for player in _by_name(players)
    ]


def get_roster_moves(owner, abbreviation=None, season=None, half=None):
    """The Roster tab: who can move, why someone cannot, how many moves are left, and the log."""
    team, season, half = _scope(owner, abbreviation, season, half)
    pages = _pages(team, season, half)
    mlb = list(models.Player.objects.filter(team=team, is_ulmg_mlb_roster=True))
    aaa = list(models.Player.objects.filter(
        team=team, is_ulmg_aaa_roster=True, is_ulmg_mlb_roster=False,
    ))
    return {
        **_common(owner, team, season, half),
        "page": pages["roster"],
        "half_started": roster_moves.half_has_started(season, half),
        "moves_per_half": roster_moves.MOVES_PER_HALF,
        "moves_left": roster_moves.moves_left(team, season, half),
        "mlb_count": len(mlb),
        "mlb_roster_size": league.mlb_roster_size(),
        "mlb": _roster_column(team, mlb, roster_moves.send_down_error, season),
        "aaa": _roster_column(team, aaa, roster_moves.call_up_error, season),
        "active_stays": [
            {
                "player": _player(stay["player"]),
                "games_left": stay["games_left"],
                "move_id": stay["move"].id,
            }
            for stay in roster_moves.active_stays(team, season)
        ],
        "moves": [
            _move_brief(row["move"], row["games_left"])
            for row in roster_moves.move_log(team, season)
        ],
    }


def make_roster_move(owner, *, player_up, player_down, abbreviation=None):
    """Call one player up and send one down, for the half the Roster tab posts to."""
    team = _team(abbreviation, owner)
    _editor(owner, team, _MOVE_DENIED)
    season, half = utils.league_season(), plans.current_half()
    up = models.Player.objects.filter(pk=_one_id(player_up, "player_up") or 0).first()
    down = models.Player.objects.filter(pk=_one_id(player_down, "player_down") or 0).first()
    if up is None or down is None:
        raise ManagerError("Pick a player to call up and a player to send down.")
    try:
        move = roster_moves.make_move(
            team, up, down, season=season, half=half,
            user=owner.user if owner is not None else None,
        )
    except roster_moves.MoveError as error:
        raise ManagerError(str(error)) from error
    payload = get_roster_moves(owner, abbreviation=team.abbreviation, season=season, half=half)
    payload["saved"] = True
    payload["move"] = _move_brief(move, roster_moves.stay_games_left(move))
    return payload
