# ABOUTME: ULMG staff debug reads for a lineup, rotation, bullpen, computer manager, or roster move.
# ABOUTME: They explain what a manager is seeing. They call the page's checks and they do not save.
from django.db import transaction

from ulmg import cards, computer_manager, models, plans, roster_moves
from ulmg.mcp_app import manager as manager_ops


class StaffError(Exception):
    """A staff debug call made by someone who is not ULMG staff."""

    def __init__(self, message, status=403):
        super().__init__(message)
        self.message = message
        self.status = status


class _RolledBack(Exception):
    """Raised inside a savepoint so a dry run of a page save keeps nothing."""

    def __init__(self, errors):
        super().__init__("rolled back")
        self.errors = errors


def require_staff(owner):
    """ULMG staff or the commissioner. A club manager is refused."""
    user = owner.user if owner is not None else None
    if user is None or not (user.is_staff or user.is_superuser):
        raise StaffError(
            "ULMG staff only. A club manager uses the manager tools, not these."
        )


def _base(owner, abbreviation, season, half, kind):
    require_staff(owner)
    team, season, half = manager_ops._scope(owner, abbreviation, season, half)
    pages = manager_ops._pages(team, season, half)
    gaps = [
        gap["text"]
        for gap in plans.plan_gaps(team, season, half)
        if gap["kind"] == kind
    ]
    return team, season, half, {
        "role": "ulmg_staff",
        "changes_nothing": True,
        "team": manager_ops._common(owner, team, season, half)["team"],
        "season": season,
        "half": half,
        "page": pages[{"lineups": "lineups", "rotation": "rotation", "bullpen": "bullpen", "computer": "computer", "roster": "roster"}[kind]],
        "gaps": gaps,
    }


def _dry_plan(fn):
    """The errors a page save would raise. A legal save is rolled back."""
    try:
        with transaction.atomic():
            fn()
            raise _RolledBack([])
    except _RolledBack as marker:
        return list(marker.errors)
    except plans.PlanError as error:
        return list(error.errors)


def _position_reasons(player, season):
    card = models.Card.objects.filter(player=player, season=season - 1).order_by("-id").first()
    defense = card.defense if card is not None else None
    primary = cards.playing_primary(card, player)
    return [
        {
            "position": position,
            "reason": cards.cannot_play(player, position, defense, primary, season),
        }
        for position in plans.LINEUP_POSITIONS
    ]


def explain_lineup(
    owner, *, abbreviation=None, season=None, half=None, player_id=None,
    lineup_vs_lhp=None, lineup_vs_rhp=None,
):
    """Why the Lineups page shows this card, and why a proposed card would be refused."""
    team, season, half, payload = _base(owner, abbreviation, season, half, "lineups")
    plan = plans.find_plan(team, season, half)
    if plan is not None and (plan.lineup_vs_lhp or plan.lineup_vs_rhp):
        stored_left = plans.lineup_entries(plan.lineup_vs_lhp)
        stored_right = plans.lineup_entries(plan.lineup_vs_rhp)
        payload["stored_problems"] = _dry_plan(
            lambda: plans.save_lineups(plan, lineup_vs_lhp=stored_left, lineup_vs_rhp=stored_right)
        )
    else:
        payload["stored_problems"] = []
    payload["lineup"] = manager_ops.get_lineup(
        owner, abbreviation=team.abbreviation, season=season, half=half,
    )

    if player_id not in (None, ""):
        pk = manager_ops._whole(player_id, "player_id")
        player = models.Player.objects.filter(pk=pk or 0).first()
        if player is None:
            raise StaffError(f"No player with id {player_id}", status=404)
        rosters = roster_moves.HalfRosters(team, season, half)
        payload["player"] = {
            "id": player.id,
            "name": player.name,
            "roster": plans._roster_error(player, team, rosters.all),
            "positions": _position_reasons(player, season),
        }

    if lineup_vs_lhp is not None or lineup_vs_rhp is not None:
        left, left_errors = manager_ops.lineup_entries(lineup_vs_lhp, "Lineup vs LHP")
        right, right_errors = manager_ops.lineup_entries(lineup_vs_rhp, "Lineup vs RHP")
        errors = left_errors + right_errors
        if errors:
            payload["proposal_problems"] = errors
        else:
            target = plans.find_plan(team, season, half) or models.HalfPlan(
                team=team, season=season, half=half,
            )
            payload["proposal_problems"] = _dry_plan(
                lambda: plans.save_lineups(
                    target, lineup_vs_lhp=left or [], lineup_vs_rhp=right or [],
                )
            )
    return payload


def explain_rotation(
    owner, *, abbreviation=None, season=None, half=None, rotation=None, starter_hooks=None,
):
    """Why the Rotation page shows this order, and why a proposed order would be refused."""
    team, season, half, payload = _base(owner, abbreviation, season, half, "rotation")
    payload["rotation"] = manager_ops.get_rotation(
        owner, abbreviation=team.abbreviation, season=season, half=half,
    )
    if rotation is None:
        return payload
    ids = manager_ops._ids(rotation, "rotation") or []
    players = manager_ops._players(ids)
    if any(player_id not in players for player_id in ids):
        payload["proposal_problems"] = ["That starter is not a player."]
        return payload
    plan = plans.find_plan(team, season, half) or models.HalfPlan(team=team, season=season, half=half)
    payload["proposal_problems"] = _dry_plan(
        lambda: plans.push_rotation(
            plan, [players[player_id] for player_id in ids], starter_hooks=starter_hooks,
        )
    )
    return payload


def explain_bullpen(
    owner, *, abbreviation=None, season=None, half=None, closer=None, sirp=None, mirp=None, reliever_hooks=None,
):
    """Why the Bullpen page shows these roles, and why a proposed pen would be refused."""
    team, season, half, payload = _base(owner, abbreviation, season, half, "bullpen")
    payload["bullpen"] = manager_ops.get_bullpen(
        owner, abbreviation=team.abbreviation, season=season, half=half,
    )
    if closer is None and sirp is None and mirp is None and reliever_hooks is None:
        return payload
    try:
        closer_player, sirp_players, mirp_players = manager_ops._arms(closer, sirp, mirp)
    except manager_ops.ManagerError as error:
        payload["proposal_problems"] = error.errors
        return payload
    plan = plans.find_plan(team, season, half) or models.HalfPlan(team=team, season=season, half=half)
    payload["proposal_problems"] = _dry_plan(
        lambda: plans.save_bullpen(
            plan,
            closer=closer_player,
            sirp=sirp_players,
            mirp=mirp_players,
            reliever_hooks=reliever_hooks,
        )
    )
    return payload


def explain_computer(
    owner, *, abbreviation=None, season=None, half=None, bullpen_logic=None, bullpen_rules=None,
    pinch_rate=None, defense_rate=None, steal_rate=None, extra_base_rate=None, form=None,
    hold_runner=None,
):
    """Why the Computer page shows this usage, these rates and this hold, and why a proposal would be refused."""
    team, season, half, payload = _base(owner, abbreviation, season, half, "computer")
    payload["computer"] = manager_ops.get_computer(
        owner, abbreviation=team.abbreviation, season=season, half=half,
    )
    if all(value is None for value in (
        bullpen_logic, bullpen_rules, pinch_rate, defense_rate, steal_rate, extra_base_rate, form,
        hold_runner,
    )):
        rules = payload["computer"]["bullpen_rules"]
        if payload["computer"]["bullpen_logic"] == models.HalfPlan.ADVANCED_PEN:
            _cleaned, errors = computer_manager.interpret_rules(rules)
            payload["stored_problems"] = errors
        else:
            payload["stored_problems"] = []
        return payload
    logic = bullpen_logic
    rules = bullpen_rules
    if logic == models.HalfPlan.ADVANCED_PEN and rules is None and form is not None:
        rules, rule_errors = computer_manager.rules_from_post(form)
        if rule_errors:
            payload["proposal_problems"] = rule_errors
            return payload
    plan = plans.find_plan(team, season, half) or models.HalfPlan(team=team, season=season, half=half)
    payload["proposal_problems"] = _dry_plan(
        lambda: plans.save_manager(
            plan,
            bullpen_logic=logic,
            bullpen_rules=rules,
            pinch_rate=pinch_rate,
            defense_rate=defense_rate,
            steal_rate=steal_rate,
            extra_base_rate=extra_base_rate,
            hold_runner=hold_runner,
        )
    )
    return payload


def explain_roster_move(
    owner, *, abbreviation=None, season=None, half=None, player_up=None, player_down=None,
    player_id=None, direction=None,
):
    """Why the Roster tab allows or refuses a move. The move is not made."""
    team, season, half, payload = _base(owner, abbreviation, season, half, "roster")
    payload["roster"] = manager_ops.get_roster_moves(
        owner, abbreviation=team.abbreviation, season=season, half=half,
    )
    payload["proposal_error"] = None
    if player_id not in (None, "") and direction:
        pk = manager_ops._one_id(player_id, "player_id")
        player = models.Player.objects.filter(pk=pk or 0).first()
        if player is None:
            payload["proposal_error"] = "Start a move from a player on the roster tab."
        else:
            choices = roster_moves.move_choices(team, player, direction, season, half)
            payload["choices"] = {
                "player": manager_ops._player(player),
                "direction": direction,
                "error": choices.error,
                "legal": [manager_ops._player(candidate) for candidate in choices.legal],
                "refused": [
                    {"player": manager_ops._player(candidate), "reason": reason}
                    for candidate, reason in choices.refused
                ],
            }
            if choices.error:
                payload["proposal_error"] = choices.error
    if player_up in (None, "") and player_down in (None, ""):
        return payload
    up = models.Player.objects.filter(pk=manager_ops._one_id(player_up, "player_up") or 0).first()
    down = models.Player.objects.filter(pk=manager_ops._one_id(player_down, "player_down") or 0).first()
    if up is None or down is None:
        payload["proposal_error"] = "Pick a player to call up and a player to send down."
        return payload
    try:
        with transaction.atomic():
            roster_moves.make_move(team, up, down, season=season, half=half, user=None)
            raise _RolledBack([])
    except _RolledBack:
        payload["proposal_error"] = None
    except roster_moves.MoveError as error:
        payload["proposal_error"] = str(error)
    return payload
