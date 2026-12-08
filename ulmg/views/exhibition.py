# ABOUTME: The exhibition page: a signed-in manager plays his club against one other club.
# ABOUTME: A club that cannot start is refused, and a finished game opens on its box score.

from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache

from ulmg import engine_client, exhibition, plans, utils


@never_cache
@login_required
def exhibition_page(request):
    context = utils.build_context(request)
    team = utils.get_team_for_owner(utils.get_owner_for_user(request.user))
    season = utils.league_season()
    half = plans.current_half()
    own = exhibition.blockers(team, season, half) if team is not None else []
    can_play = team is not None and not own
    clubs = exhibition.clubs(team, season, half) if team is not None else []
    reasons = list(own)

    if request.method == "POST":
        if team is None:
            reasons = ["You don't have a club."]
        elif not can_play:
            reasons = own
        else:
            try:
                result = exhibition.play(request.user, request.POST.get("opponent"))
            except exhibition.ExhibitionRefused as refused:
                reasons = refused.reasons
            except engine_client.EngineUnavailable:
                reasons = ["The game engine is not answering, so nothing was played. Try again in a minute."]
            else:
                return redirect(f"/games/{result.log.game_id}/box/")

    context.update({"team": team, "clubs": clubs, "reasons": reasons, "can_play": can_play})
    return render(request, "exhibition.html", context)
