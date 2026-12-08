# ABOUTME: An exhibition is one game between a manager's club and another club, played from their filed plans.
# ABOUTME: It keeps a box score and is marked so the season's standings, stats, usage and schedule skip it.

from dataclasses import dataclass

from django.db import transaction
from django.db.models import Max, Q

from ulmg import autoplay, engine_client, models, plans, schedule, sim_game, utils


class ExhibitionRefused(Exception):
    """The exhibition was not played. reasons are messages for the page."""

    def __init__(self, reasons):
        if isinstance(reasons, str):
            reasons = [reasons]
        self.reasons = list(reasons)
        super().__init__(" ".join(self.reasons))


def plan_day(season, half):
    """The schedule day whose filed starter an exhibition uses. The next unplayed day, or the first day."""
    games = schedule.season_games(season).filter(series__slot__half=half)
    upcoming = games.filter(Q(home_score__isnull=True) | Q(road_score__isnull=True)).order_by("day").first()
    if upcoming is not None:
        return upcoming.day
    first = games.order_by("day").first()
    return first.day if first is not None else 1


def blockers(team, season, half, day=None):
    """
    Why this club cannot play an exhibition, or none.

    Both lineup cards have to be nine, the same check the plan pages use,
    and the club has to be able to start: a starter is filed for the day,
    and the players the sheet would send out have cards the game can read.
    """
    if day is None:
        day = plan_day(season, half)
    plan = plans.find_plan(team, season, half)
    gap = plans._lineup_gap(plan)
    if gap:
        return [gap]
    return _card_reasons(plan, day)


def _card_reasons(plan, day):
    row = (
        models.HalfPlanDay.objects.filter(plan=plan, day=day)
        .select_related("auto_starter", "manual_starter")
        .first()
    )
    starter = row.starter if row is not None else None
    if starter is None:
        return ["No starter is filed."]

    pitcher_ids = [starter.id]
    if plan.closer_id:
        pitcher_ids.append(plan.closer_id)
    pitcher_ids.extend(plan.sirp or [])
    pitcher_ids.extend(plan.mirp or [])
    hitter_ids = [entry["player"] for entry in list(plan.lineup_vs_lhp) + list(plan.lineup_vs_rhp)]
    hitter_ids.extend(plan.bench or [])
    ids = {pid for pid in pitcher_ids + hitter_ids if pid is not None}
    players = models.Player.objects.in_bulk(ids)
    cards = {
        card.player_id: card
        for card in models.Card.objects.filter(player_id__in=ids, season=plan.season - 1)
    }

    reasons = []
    seen = set()
    for pid in pitcher_ids:
        if pid is None or pid in seen or pid not in players:
            continue
        seen.add(pid)
        problem = sim_game.pitcher_card_problem(players[pid], cards.get(pid))
        if problem:
            reasons.append(problem)
    seen = set()
    for pid in hitter_ids:
        if pid is None or pid in seen or pid not in players:
            continue
        seen.add(pid)
        problem = sim_game.hitter_card_problem(players[pid], cards.get(pid))
        if problem:
            reasons.append(problem)
    return reasons


@dataclass
class Club:
    team: object
    ready: bool
    reasons: list

    @property
    def label(self):
        if self.ready:
            return f"{self.team.abbreviation} — full lineup"
        return f"{self.team.abbreviation} — {' '.join(self.reasons)}"


def clubs(team, season, half):
    """The other clubs, each marked ready when it can play."""
    day = plan_day(season, half)
    rows = []
    for other in models.Team.objects.exclude(pk=team.pk).order_by("abbreviation"):
        reasons = blockers(other, season, half, day=day)
        rows.append(Club(other, not reasons, reasons))
    return rows


def _club(opponent):
    if isinstance(opponent, models.Team):
        return opponent
    if opponent is None or opponent == "":
        return None
    if isinstance(opponent, str) and not str(opponent).isdigit():
        return None
    return models.Team.objects.filter(pk=int(opponent)).first()


def _create_game(home, road, season, half, day):
    """A one-game slot off the season schedule. Its number starts at 1000 so a regeneration can keep 1–46."""
    current = models.ScheduleSlot.objects.filter(season=season).aggregate(highest=Max("number"))["highest"] or 0
    slot = models.ScheduleSlot.objects.create(
        season=season,
        half=half,
        number=max(current + 1, 1000),
        slot_type=models.ScheduleSlot.EXHIBITION,
        length=1,
        first_day=day,
    )
    series = models.ScheduleSeries.objects.create(slot=slot, home_team=home, road_team=road)
    return models.ScheduleGame.objects.create(series=series, day=day, exhibition=True)


def _usage_snapshot(player_ids, season):
    counters = {
        row.player_id: (row.starts, row.outs, row.at_bats, row.plate_appearances)
        for row in models.UsageCounter.objects.filter(player_id__in=player_ids, season=season)
    }
    overrides = {
        row.pk: (row.starts_used, row.outs_used, row.plate_appearances_used)
        for row in models.UsageOverride.objects.filter(player_id__in=player_ids)
    }
    return counters, overrides


def _restore_usage(game, player_ids, season, counters, overrides):
    """Drop this game's ledger rows and put the season counters back. The game itself stays."""
    models.UsageAppearance.objects.filter(game=game).delete()
    models.UsagePause.objects.filter(game=game).delete()
    models.UsageOverride.objects.filter(game=game).delete()
    for row in models.UsageCounter.objects.filter(player_id__in=player_ids, season=season):
        kept = counters.get(row.player_id)
        if kept is None:
            row.delete()
            continue
        if (row.starts, row.outs, row.at_bats, row.plate_appearances) != kept:
            row.starts, row.outs, row.at_bats, row.plate_appearances = kept
            row.save(update_fields=["starts", "outs", "at_bats", "plate_appearances", "last_modified"])
    for row in models.UsageOverride.objects.filter(pk__in=list(overrides)):
        kept = overrides[row.pk]
        if (row.starts_used, row.outs_used, row.plate_appearances_used) != kept:
            row.starts_used, row.outs_used, row.plate_appearances_used = kept
            row.save(update_fields=["starts_used", "outs_used", "plate_appearances_used", "last_modified"])


def play(user, opponent, seeds=None):
    """
    Play one exhibition and return autoplay's result.

    The manager's club is at home. Raises ExhibitionRefused, with nothing
    saved, when either club cannot start or the game does not finish.
    Usage recorded while the game was played is put back before the commit.
    """
    if seeds is None:
        seeds = engine_client.new_seed
    team = utils.get_team_for_owner(utils.get_owner_for_user(user))
    if team is None:
        raise ExhibitionRefused("You don't have a club.")
    season = utils.league_season()
    half = plans.current_half()
    own = blockers(team, season, half)
    if own:
        raise ExhibitionRefused(own)
    other = _club(opponent)
    if other is None:
        raise ExhibitionRefused("Pick a club.")
    if other.id == team.id:
        raise ExhibitionRefused("Pick another club.")
    their = blockers(other, season, half)
    if their:
        raise ExhibitionRefused(their)

    day = plan_day(season, half)
    with transaction.atomic():
        game = _create_game(team, other, season, half, day)
        player_ids = list(models.Player.objects.filter(team__in=[team, other]).values_list("id", flat=True))
        counters, overrides = _usage_snapshot(player_ids, season)
        try:
            result = autoplay.autoplay_game(game, user, seeds=seeds)
        except sim_game.GameRefused as refused:
            raise ExhibitionRefused(refused.reasons)
        if not result.final:
            reason = result.paused["reason"] if result.paused else "The game did not finish."
            raise ExhibitionRefused(reason)
        _restore_usage(game, player_ids, season, counters, overrides)
    return result
