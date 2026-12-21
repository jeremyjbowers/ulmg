# ABOUTME: Bullpen innings coverage: what the pen owes in a half, each group's share under the club's usage, and the arms who cover it.
# ABOUTME: Arms in a group give their half's relief innings in list order. Whatever a full group does not need is spare.

from dataclasses import dataclass, field

from ulmg import computer_manager, depth, lineup_depth, models, plans, usage

CLOSER = computer_manager.CLOSER
SIRP = computer_manager.SIRP
MIRP = computer_manager.MIRP
GROUPS = (CLOSER, SIRP, MIRP)
LABELS = {CLOSER: "Closer", SIRP: "SIRP", MIRP: "MIRP"}

# Outs one team pitches in a game, from depth's Baseball-Reference innings per team-game.
GAME_OUTS = 3 * sum(depth.INNINGS_THOUSANDTHS) / len(depth.INNINGS_THOUSANDTHS) / 1000
# A starter's length when the rotation has no starts on file: depth's league-average starter.
LEAGUE_START_OUTS = 3 * depth.STARTER_INNINGS_TENTHS / 10

# Each usage's split of relief innings among the closer, single-inning relief
# and multi-inning relief. Counted from 40,000 simulated games run through
# computer_manager.bullpen_role, the rule the computer uses: starters faced
# about 24.5 batters, relievers left at their fatigue line, single-inning
# relief at 1.2 innings, and every arm was rested. quick and slow are the
# earlier names a plan may still hold.
SHARES = {
    "traditional": {CLOSER: 0.080, SIRP: 0.474, MIRP: 0.446},
    "leverage": {CLOSER: 0.204, SIRP: 0.097, MIRP: 0.699},
    "fireman": {CLOSER: 0.332, SIRP: 0.021, MIRP: 0.647},
    "protect": {CLOSER: 0.080, SIRP: 0.083, MIRP: 0.837},
    "save": {CLOSER: 0.055, SIRP: 0.021, MIRP: 0.924},
    "quick": {CLOSER: 0.149, SIRP: 0.128, MIRP: 0.723},
    "slow": {CLOSER: 0.080, SIRP: 0.038, MIRP: 0.882},
}
SHARES["normal"] = SHARES["traditional"]
# Closer appearances per 81 games in the same games, before rest rules.
CLOSER_OUTINGS = {
    "traditional": 27, "leverage": 69, "fireman": 97, "protect": 27, "save": 19, "quick": 47, "slow": 27,
}
CLOSER_OUTINGS["normal"] = CLOSER_OUTINGS["traditional"]
# The usages a manager picks from, in the Computer page's order.
SHORTCUTS = tuple(value for value, _ in models.HalfPlan.BULLPEN_LOGIC_CHOICES if value != models.HalfPlan.ADVANCED_PEN)
# Advanced rules read as the shortcut whose closer comes in the same way.
ADVANCED_NEAREST = {"save": "traditional", "traffic": "leverage", "fireman": "fireman", "lead": "protect"}
# A reliever cannot pitch three straight games of a series, so one arm makes about two of every three.
ONE_ARM_SHARE = 2 / 3


def shares_for(logic, rules=None):
    """
    {group: share of relief innings} for a usage. Advanced rules use the
    shortcut whose closer comes in the same way. When they hand the
    high-leverage innings to multi-inning relief, the two groups trade shares.
    """
    shares = dict(SHARES[_table_logic(logic, rules)])
    if logic == models.HalfPlan.ADVANCED_PEN:
        cleaned, errors = computer_manager.interpret_rules(rules)
        if not errors and cleaned["hold_role"] == MIRP:
            shares[SIRP], shares[MIRP] = shares[MIRP], shares[SIRP]
    return shares


def _table_logic(logic, rules=None):
    if logic == models.HalfPlan.ADVANCED_PEN:
        cleaned, errors = computer_manager.interpret_rules(rules)
        if errors:
            return "traditional"
        return ADVANCED_NEAREST.get(cleaned["closer"], "traditional")
    return logic if logic in SHARES else "traditional"


def pen_need(games, start_outs):
    """Outs the bullpen owes over games when each start goes start_outs."""
    return round(games * max(0, GAME_OUTS - start_outs))


def innings(outs):
    """Outs as whole innings, rounded."""
    return int(outs / 3 + 0.5)


@dataclass
class Arm:
    """One reliever in a group: what he can give this half, what the group takes, and the rest."""

    player: object
    budget: int
    give: int

    @property
    def spare(self):
        return self.budget - self.give


@dataclass
class Group:
    name: str
    target: int
    arms: list = field(default_factory=list)

    @property
    def label(self):
        return LABELS[self.name]

    @property
    def covered(self):
        return sum(arm.give for arm in self.arms)

    @property
    def percent(self):
        if self.target <= 0:
            return 100
        return min(100, round(100 * self.covered / self.target))

    @property
    def short(self):
        return max(0, self.target - self.covered)


@dataclass
class PenCoverage:
    """Every group's target and arms. Outs throughout."""

    need: int
    groups: dict
    logic: str = "traditional"
    games: int = 0
    start_outs: float = LEAGUE_START_OUTS
    budgets: dict = field(default_factory=dict)

    @property
    def covered(self):
        return sum(group.covered for group in self.groups.values())

    @property
    def spare(self):
        return sum(arm.spare for group in self.groups.values() for arm in group.arms)

    @property
    def supply(self):
        return self.covered + self.spare

    @property
    def short(self):
        """Outs the pen is short even after spare arms pitch out of their group."""
        return max(0, self.need - self.supply)

    @property
    def closer_outings(self):
        return round(CLOSER_OUTINGS[_table_logic(self.logic)] * self.games / 81) if self.games else 0

    @property
    def one_arm_outings(self):
        return int(self.games * ONE_ARM_SHARE)


def cover(groups, budgets, need, shares):
    """
    How much of each group is covered. groups are {group: [player ids]} in
    plan order, budgets {player id: outs he can give}, need the outs the pen
    owes and shares {group: share of them}. Arms give in order until their
    group's target is met; what is left of each is spare.
    """
    result = {}
    for name in GROUPS:
        group = Group(name, round(need * shares[name]))
        for player in groups.get(name) or []:
            budget = budgets.get(player) or 0
            group.arms.append(Arm(player, budget, max(0, min(budget, group.target - group.covered))))
        result[name] = group
    return PenCoverage(need=need, groups=result, budgets=dict(budgets))


def outs_per_start(starters, season):
    """The rotation's average start, in outs, from each starter's card-season starts."""
    stats = usage.card_stats_by_player(starters, season)
    lengths = []
    for player in starters:
        pitch = stats.get(player.id, ({}, {}))[1]
        starts = usage._count(pitch, "gs")
        if starts:
            lengths.append(usage.innings_to_outs(pitch.get("start_minusip")) / starts)
    if not lengths:
        return LEAGUE_START_OUTS
    return sum(lengths) / len(lengths)


def relief_budgets(players, team, season, half, half_count, season_count, reads=None):
    """
    {player id: relief outs this half} for each player: the half's share of
    his season innings cap, or of his planned bullpen innings when those are
    fewer. A pitcher with no innings cap counts his card season's innings.
    """
    reads = reads or usage.LedgerReads(season)
    reads.preload(players)
    planned = depth.limits(team, season, depth.BULLPEN)
    stats = usage.card_stats_by_player(players, season)
    budgets = {}
    for player in players:
        counter = reads.counter(player)
        cap = usage.season_innings_cap(counter)
        if cap is None:
            cap = usage.innings_to_outs(stats.get(player.id, ({}, {}))[1].get("ip"))
        if player.id in planned:
            cap = min(cap, planned[player.id] * 3)
        budgets[player.id] = lineup_depth.half_budget(cap, counter.outs, half, half_count, season_count)
    return budgets


def plan_groups(plan):
    """{group: [player ids]} from a plan: the closer and his backups, single-inning relief, multi-inning relief."""
    return {
        CLOSER: ([plan.closer_id] if plan.closer_id else []) + list(plan.closer_backups or []),
        SIRP: list(plan.sirp or []),
        MIRP: list(plan.mirp or []),
    }


@dataclass
class Inputs:
    """What every usage's coverage shares: the arms, what each gives, and what the pen owes."""

    groups: dict
    budgets: dict
    need: int
    games: int
    start_outs: float


def inputs(plan, groups=None, rotation=None, reads=None, others=()):
    """
    The plan's arms, their half budgets and the pen's need. groups and
    rotation default to the plan's. others are more player ids to budget,
    such as arms a manager could still drag in.
    """
    groups = plan_groups(plan) if groups is None else groups
    half_count, season_count = lineup_depth.season_counts(plan.team, plan.season, plan.half)
    rotation_ids = list(plan.rotation or []) if rotation is None else list(rotation)
    found = models.Player.objects.in_bulk(rotation_ids)
    starters = [found[i] for i in rotation_ids if i in found]
    start_outs = outs_per_start(starters, plan.season)
    ids = {player for players in groups.values() for player in players} | set(others)
    players = list(models.Player.objects.filter(id__in=ids))
    budgets = relief_budgets(players, plan.team, plan.season, plan.half, half_count, season_count, reads)
    return Inputs(groups, budgets, pen_need(half_count, start_outs), half_count, start_outs)


def _covered(found, logic, rules=None):
    coverage = cover(found.groups, found.budgets, found.need, shares_for(logic, rules))
    coverage.logic = logic
    coverage.games = found.games
    coverage.start_outs = found.start_outs
    return coverage


def describe(plan, groups=None, reads=None):
    """The PenCoverage of a plan's bullpen under its own usage."""
    return describe_inputs(inputs(plan, groups, reads=reads), plan.bullpen_logic, plan.bullpen_rules)


def describe_inputs(found, logic, rules=None):
    """The PenCoverage of already-read inputs under a usage. No usage reads as traditional."""
    return _covered(found, logic or models.HalfPlan.TRADITIONAL_PEN, rules)


@dataclass
class Comparison:
    logic: str
    label: str
    coverage: PenCoverage


def compare(plan, groups=None, found=None):
    """The same arms covered under each usage shortcut, in the Computer page's order."""
    found = found or inputs(plan, groups)
    labels = dict(models.HalfPlan.BULLPEN_LOGIC_CHOICES)
    return [Comparison(logic, labels[logic], _covered(found, logic)) for logic in SHORTCUTS]
