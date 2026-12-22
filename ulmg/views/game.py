# ABOUTME: The sim game pages: the game page with one form per action, each POST playing at most one plate appearance except autoplay.
# ABOUTME: Also the public box score page. Seeds never come from the browser; every action carries the log position it expects.
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from ulmg import autoplay, box_score, engine_client, models, plans, sim_game, utils


def _game(game_id):
    return get_object_or_404(
        models.ScheduleGame.objects.select_related("series__slot", "series__home_team", "series__road_team"),
        pk=game_id,
    )


def game_url(game):
    return f"/games/{game.id}/"


def _posted_player(request, name):
    value = request.POST.get(name, "")
    return models.Player.objects.filter(pk=int(value)).first() if value.isdigit() else None


def _posted_side(request):
    side = request.POST.get("side")
    if side not in sim_game.SIDES:
        raise sim_game.GameRefused("Pick a side.")
    return side


def _posted_lineup(request, prefix=""):
    """Nine batting-order rows from a lineup form: {prefix}player-N and {prefix}position-N for N in 1-9."""
    entries = []
    for order in range(1, 10):
        player = _posted_player(request, f"{prefix}player-{order}")
        if player is None:
            raise sim_game.GameRefused(f"Pick a batter for the {sim_game.ordinal(order)} slot.")
        entries.append(
            {"order": order, "player": player, "position": request.POST.get(f"{prefix}position-{order}", "")}
        )
    return entries


def _optional_lineup(request, prefix):
    """The posted lineup when the form sent one, or None when this side was not on the form."""
    if not request.POST.get(f"{prefix}player-1"):
        return None
    return _posted_lineup(request, prefix)


def _opening_choices(request, game):
    """Posted starters and lineups for an exhibition. A scheduled game opens from the plan, so this is None."""
    if not game.exhibition:
        return None
    choices = {}
    for side in sim_game.SIDES:
        starter = _posted_player(request, f"{side}-starter")
        lineup = _optional_lineup(request, f"{side}-")
        if starter is None and lineup is None:
            continue
        if starter is None:
            raise sim_game.GameRefused(f"Pick a starting pitcher for {sim_game.side_label(game, side)}.")
        choices[side] = {"starter": starter, "lineup": lineup}
    return choices or None


def _save_remaining_away(request, game, user, entries):
    """File this lineup as the remaining-away card for the opposing starter's hand."""
    if not request.POST.get("remaining_away") or game.exhibition or entries is None:
        return
    team = game.series.road_team
    if not plans.can_edit(user, team):
        raise sim_game.GameRefused("Only this team's owner and the commissioner can set remaining away lineups.")
    vs = plans.game_sheet(game)["road"]["vs"]
    plan = plans.plan_for(team, game.series.slot.season, game.series.slot.half)
    try:
        if vs == plans.LEFT:
            plans.save_away_lineups(plan, lineup_vs_lhp=entries)
        else:
            plans.save_away_lineups(plan, lineup_vs_rhp=entries)
    except plans.PlanError as error:
        raise sim_game.GameRefused(error.errors)


def _open(request, game, user):
    """Open the game, use a posted lineup when it differs from the one just seated, and accept the seats he took."""
    seats = [side for side in request.POST.get("seats", "").split(",") if side]
    if sim_game.AWAY in seats:
        _save_remaining_away(request, game, user, _optional_lineup(request, "away-"))
    log = sim_game.open_game(game, user, seats, opening=_opening_choices(request, game))
    for side in seats:
        entries = _optional_lineup(request, f"{side}-")
        if entries is None:
            continue
        log = models.GameLog.objects.get(pk=log.pk)
        play = sim_game.Play(log)
        current = [(int(entry["id"]), entry["position"]) for entry in play.state[side]["lineup"]]
        if not sim_game.same_batting_order(current, entries):
            sim_game.change_lineup(log, user, side, entries, play.sequence)
    sim_game.confirm_lineups(log, user)


def _posted_positions(request):
    """Batting-order slots (0-8) to positions from the positions form's position-N for N in 1-9. A blank is no change."""
    return {
        order - 1: request.POST[f"position-{order}"]
        for order in range(1, 10)
        if request.POST.get(f"position-{order}")
    }


@never_cache
@login_required
def game_page(request, game_id):
    game = _game(game_id)
    log = models.GameLog.objects.filter(game=game).first()
    # A finished autoplay belongs on the box score. The play page's "game is over"
    # button is for a game the manager played out himself.
    if log is not None and autoplay.opens_on_box_score(log):
        return redirect(f"/games/{game.id}/box/")
    context = utils.build_context(request)
    try:
        if log is None:
            context.update(sim_game.pregame(game, request.user))
        else:
            context.update(sim_game.page(log, request.user, confirm=request.GET.get("confirm")))
        context["can_autoplay"] = autoplay.can_autoplay(request.user, game)
    except engine_client.EngineUnavailable:
        context.update({"game": game, "log": log, "engine_down": True})
    return render(request, "game.html", context)


def _act(request, game, action):
    user = request.user
    if action == "open":
        _open(request, game, user)
        return
    if action == "autoplay":
        _autoplay(request, game)
        return
    log = models.GameLog.objects.filter(game=game).first()
    if log is None:
        raise sim_game.GameRefused("This game has not been opened.")
    expected = request.POST.get("expected")
    if action == "step":
        posted_targets = request.POST.getlist("steal_targets") if "steal_set" in request.POST else None
        sim_game.step(log, user, expected, call=request.POST.get("call") or None, steal_targets=posted_targets)
    elif action == "pitcher":
        player = _posted_player(request, "player")
        if player is None:
            raise sim_game.GameRefused("Pick a pitcher.")
        sim_game.change_pitcher(log, user, _posted_side(request), player, expected)
    elif action == "replace":
        player = _posted_player(request, "player")
        if player is None:
            raise sim_game.GameRefused("Pick a replacement.")
        sim_game.replace_batter(log, user, _posted_side(request), player, expected)
    elif action in ("pinch_hit", "pinch_run", "defense"):
        player = _posted_player(request, "player")
        if player is None:
            raise sim_game.GameRefused("Pick a substitute.")
        side = _posted_side(request)
        if action == "pinch_hit":
            sim_game.pinch_hit(log, user, side, player, expected)
        elif action == "pinch_run":
            sim_game.pinch_run(log, user, side, request.POST.get("base", ""), player, expected)
        else:
            slot = request.POST.get("slot", "")
            if not slot.isdigit():
                raise sim_game.GameRefused("Pick the player he replaces.")
            sim_game.defensive_substitution(log, user, side, int(slot) - 1, player, expected)
    elif action == "positions":
        sim_game.set_positions(log, user, _posted_side(request), _posted_positions(request), expected)
    elif action == "lineup":
        sim_game.change_lineup(log, user, _posted_side(request), _posted_lineup(request), expected)
    elif action == "proceed":
        side = _posted_side(request)
        entries = _posted_lineup(request)
        if side == sim_game.AWAY:
            _save_remaining_away(request, game, user, entries)
        play = sim_game.Play(log)
        current = [(int(entry["id"]), entry["position"]) for entry in play.state[side]["lineup"]]
        if sim_game.same_batting_order(current, entries):
            sim_game.confirm_lineup(log, user, side, expected)
        else:
            sim_game.change_lineup(log, user, side, entries, expected)
    elif action == "move":
        up, down = _posted_player(request, "player_up"), _posted_player(request, "player_down")
        if up is None or down is None:
            raise sim_game.GameRefused("Pick a player to call up and a player to send down.")
        sim_game.make_roster_move(log, user, _posted_side(request), up, down, expected)
    elif action == "hold":
        sim_game.set_hold(log, user, request.POST.get("hold"), expected)
    elif action == "take":
        sim_game.take_seat(log, user, _posted_side(request), expected)
    elif action == "leave":
        sim_game.leave_seat(log, user, _posted_side(request), expected)
    elif action == "check":
        sim_game.check_pause(log, user, expected)
    else:
        raise Http404("No such game action.")


def _autoplay(request, game):
    """Autoplay this game, or the rest of its series, and say how each game ended."""
    expected = request.POST.get("expected", "")
    if request.POST.get("scope") == "series":
        results = autoplay.autoplay_series(game, request.user, expected=expected)
    else:
        results = [autoplay.autoplay_game(game, request.user, expected=expected)]
    for result in results:
        played = result.log.game
        if result.final:
            final = result.log.events.filter(kind=models.GameEvent.FINAL).first()
            messages.success(request, f"Autoplayed day {played.day}. {final.text}")
        else:
            messages.error(request, f"Autoplay stopped on day {played.day}: {result.paused['reason']}")
    # A finished game lands on its box score. A game that stopped stays on the play page.
    if results and results[-1].final:
        finished = results[-1].log.game
        request._game_redirect = f"/games/{finished.id}/box/"


@never_cache
@login_required
@require_POST
def game_action(request, game_id, action):
    game = _game(game_id)
    try:
        _act(request, game, action)
    except sim_game.GameRefused as refused:
        for reason in refused.reasons:
            messages.error(request, reason)
    except engine_client.EngineUnavailable:
        messages.error(request, "The game engine is not answering, so nothing was played. Try again in a minute.")
    return redirect(getattr(request, "_game_redirect", None) or game_url(game))


@never_cache
def game_box_score(request, game_id):
    game = _game(game_id)
    context = utils.build_context(request)
    log = get_object_or_404(models.GameLog, game=game)
    # An exhibition's notes count only the game. It is not part of the season.
    tally = False if game.exhibition else None
    context.update({"game": game, "log": log, "box": box_score.box_score(log, season=tally)})
    return render(request, "game_box_score.html", context)
