# ABOUTME: Fill-ins on the lineup cards: each spot's share of a position's plate appearances, the starter's share of his cap, and the fill-ins who cover the rest.
# ABOUTME: A capped hitter's plate appearances spread over every spot he starts on both cards; fill-ins give what they have left, card by card, top to bottom.

from dataclasses import dataclass, field

from ulmg import depth, models, plans, usage

# The keys a plan's fill-ins and the lineup editor use for the two cards.
VS_LHP = "vs_lhp"
VS_RHP = "vs_rhp"
HANDS = (VS_LHP, VS_RHP)
LABELS = {VS_LHP: "vs LHP", VS_RHP: "vs RHP"}

# Share of games started by a left-hander when the card season has no starts
# on file. theScore (2025): left-handers have thrown 25-29% of MLB plate
# appearances every season since 2002. https://thescore.com/mlb/news/3296426
LEFT_SHARE = 0.27


@dataclass
class Spot:
    """
    One lineup spot on one card. target is the plate appearances the spot
    bats this half. starter_pa is what his cap gives it. fills are
    (player id, plate appearances) in the order filed.
    """

    position: str
    order: int
    starter: object
    target: int
    starter_pa: int
    unlimited: bool
    fills: list = field(default_factory=list)

    @property
    def covered(self):
        return self.starter_pa + sum(pa for _, pa in self.fills)

    @property
    def percent(self):
        if self.target <= 0:
            return 100
        return min(100, round(100 * self.covered / self.target))

    @property
    def short(self):
        return max(0, self.target - self.covered)


@dataclass
class Coverage:
    """Every spot on both cards, and the plate appearances each capped hitter has left."""

    spots: dict
    left: dict
    targets: dict = field(default_factory=dict)
    budgets: dict = field(default_factory=dict)

    def allotments(self, hand):
        """
        {position: depth.Allotment} for the computer manager: each spot with
        a fill-in who gives plate appearances, split by those plate appearances.
        A spot with no such fill-in plays its starter.
        """
        result = {}
        for item in self.spots.get(hand, []):
            if item.starter is None or not any(pa > 0 for _, pa in item.fills):
                continue
            shares = {item.starter: item.starter_pa}
            for player, pa in item.fills:
                if pa > 0:
                    shares[player] = shares.get(player, 0) + pa
            result[item.position] = depth.Allotment(shares=shares, rest=0)
        return result


def cover(cards, fills, targets, budgets):
    """
    How much of each spot is covered. cards are {hand: stored entries} in
    batting order, fills {hand: {position: [player ids]}}, targets {hand:
    plate appearances a spot bats}, and budgets {player id: plate appearances
    this half}. A player with no budget is unlimited.

    A capped starter's budget is spread over all his spots on both cards in
    proportion to their targets. Fill-ins then give what they have left,
    vs LHP before vs RHP, top of the order down, in the order filed. A fill-in
    who starts on the same card plays every one of its games and gives nothing.
    """
    demand = {}
    for hand in HANDS:
        for entry in cards.get(hand) or []:
            if entry.get("player") is not None:
                demand[entry["player"]] = demand.get(entry["player"], 0) + targets.get(hand, 0)

    used = {}
    spots = {}
    for hand in HANDS:
        if hand not in cards:
            continue
        target = targets.get(hand, 0)
        spots[hand] = []
        for order, entry in enumerate(cards[hand] or [], start=1):
            player = entry.get("player")
            budget = budgets.get(player)
            unlimited = player is not None and budget is None
            if player is None:
                mine = 0
            elif unlimited:
                mine = target
            else:
                mine = round(target * min(1, budget / demand[player])) if demand[player] else 0
                used[player] = used.get(player, 0) + mine
            spots[hand].append(Spot(entry["position"], order, player, target, mine, unlimited))

    for hand in HANDS:
        starting = {item.starter for item in spots.get(hand, [])}
        by_position = (fills or {}).get(hand) or {}
        for item in spots.get(hand, []):
            for player in by_position.get(item.position) or []:
                budget = budgets.get(player)
                if player in starting:
                    give = 0
                elif budget is None:
                    give = item.short
                else:
                    give = max(0, min(item.short, budget - used.get(player, 0)))
                    used[player] = used.get(player, 0) + give
                item.fills.append((player, give))

    left = {player: max(0, budget - used.get(player, 0)) for player, budget in budgets.items() if budget is not None}
    return Coverage(spots=spots, left=left, targets=dict(targets), budgets=dict(budgets))


def targets(half_games, season_games, left):
    """Plate appearances one spot bats this half on each card: a position's season, by games and by hand."""
    share = depth.position_plate_appearances() * half_games / season_games if season_games else 0
    return {VS_LHP: round(share * left), VS_RHP: round(share * (1 - left))}


def half_budget(cap, used, half, half_games, season_games):
    """
    A hitter's plate appearances for this half's cards. None is unlimited.
    The first half gets its games' share of his cap, but never more than he
    has left. The second half gets whatever the season has left of it.
    """
    if cap is None:
        return None
    left = max(0, cap - used)
    if half == 1:
        share = round(cap * half_games / season_games) if season_games else 0
        return min(share, left)
    return left


def left_share(season):
    """Share of games started by a left-hander, from the card season's major-league starts."""
    starts = {plans.LEFT: 0, plans.RIGHT: 0}
    rows = models.PlayerStatSeason.objects.filter(
        season=season - 1,
        classification="1-mlb",
        player__throws__in=list(starts),
        pitch_stats__isnull=False,
    ).values_list("player__throws", "pitch_stats")
    for throws, pitch in rows:
        starts[throws] += usage._count(pitch, "gs")
    total = starts[plans.LEFT] + starts[plans.RIGHT]
    if not total:
        return LEFT_SHARE
    return starts[plans.LEFT] / total


def stored_fills(plan):
    """The plan's fill-ins as {hand: {position: [player ids]}}."""
    saved = plan.lineup_fills or {}
    return {hand: {position: list(ids) for position, ids in (saved.get(hand) or {}).items()} for hand in HANDS}


def describe(plan, reads=None):
    """The Coverage of a plan's two cards, from its half's games and each hitter's cap."""
    season, half = plan.season, plan.half
    half_count, season_count = season_counts(plan.team, season, half)
    cards = {VS_LHP: list(plan.lineup_vs_lhp or []), VS_RHP: list(plan.lineup_vs_rhp or [])}
    fills = stored_fills(plan)
    ids = {entry["player"] for entries in cards.values() for entry in entries}
    ids |= {player for by_position in fills.values() for players in by_position.values() for player in players}
    players = list(models.Player.objects.filter(id__in=ids))
    budgets = budgets_for(players, season, half, half_count, season_count, reads)
    return cover(cards, fills, targets(half_count, season_count, left_share(season)), budgets)


def budgets_for(players, season, half, half_count, season_count, reads=None):
    """{player id: plate appearances this half, or None for unlimited} for each player."""
    reads = reads or usage.LedgerReads(season)
    reads.preload(players)
    budgets = {}
    for player in players:
        counter = reads.counter(player)
        budgets[player.id] = half_budget(
            counter.plate_appearances_cap, counter.plate_appearances, half, half_count, season_count
        )
    return budgets


def season_counts(team, season, half):
    """The team's games this half and this season, as (half games, season games)."""
    half_count = len(plans.half_games(team, season, half))
    return half_count, half_count + len(plans.half_games(team, season, 2 if half == 1 else 1))
