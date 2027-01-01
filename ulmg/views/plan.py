# ABOUTME: Lineup, pinch hitter, defensive replacement, rotation, bullpen and computer-manager pages for one half, plus the one-day lineup override.
# ABOUTME: Anyone can read them. Only the team's owner and the commissioner can change them. Remaining away lineups are filed on their own page.
from django.contrib import messages
from django.http import (
    Http404,
    HttpResponse,
    HttpResponseBadRequest,
    HttpResponseForbidden,
    HttpResponseNotAllowed,
)
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache

from ulmg import bullpen_depth, computer_manager, decision_cards, depth, lineup_depth, lineup_fill, models, plans, roster_moves, usage, utils
from ulmg.views import depth as depth_views
from ulmg.season_paths import bounce, season_url

# The rotation shortcut offers six slots. Fewer than six is a shorter rotation.
ROTATION_SLOTS = 6
# Empty slots on the bullpen page. A role that already names more arms shows every one of them.
BULLPEN_GROUPS = (
    (
        "closer",
        "Closer",
        2,
        "The 9th or later, in a save. Arms under him are backup closers, used in order "
        "when he has no innings or rest left.",
    ),
    (
        "sirp",
        "SIRP",
        4,
        "One inning from the 6th on, when the game is within three runs. "
        "He may finish a messy inning (1.1 or 1.2), and he can pitch on consecutive days.",
    ),
    (
        "mirp",
        "MIRP",
        4,
        "As soon as the starter is out, before the 6th or when the game is not that close. "
        "He stays up to his outing limit, at most 3 innings, and those innings are relief.",
    ),
)
# vs Lefty is the left column and vs Righty is the right column.
LINEUP_COLUMNS = (("vs_lhp", "vs Lefty"), ("vs_rhp", "vs Righty"))
# Each pinch list and the defensive-replacement list opens with this many slots.
# A list that already names more shows every name. The page can add more slots.
ORDER_SLOTS = 3
# Ordered hitter lists on the lineup page. Empty means the computer uses the bench order.
ORDER_LISTS = (
    (
        "pinch_vs_rhp",
        "Pinch vs RHP",
        "Against a right-handed starter, or when his hand isn't known, in this order. Empty uses the bench order.",
    ),
    (
        "pinch_vs_lhp",
        "Pinch vs LHP",
        "Against a left-handed starter, in this order. Empty uses the bench order.",
    ),
    (
        "defensive_replacements",
        "Defensive replacements",
        "When a fielder has to be replaced, in this order. Empty uses the bench order.",
    ),
)


def _team_and_half(abbreviation, half):
    if half not in plans.HALVES:
        raise Http404("A season has two halves.")
    return get_object_or_404(models.Team, abbreviation__iexact=abbreviation)


def _plan_url(team, half, season, day=None):
    tail = ("day", day) if day else ()
    url = season_url("teams", team.abbreviation.lower(), "plan", half, season=season, tail=tail)
    return f"{url}#day-{day}" if day else url


def _edit_url(team, half, season):
    return season_url(
        "teams", team.abbreviation.lower(), "plan", half, season=season, tail=("edit",)
    )


def _edit_url(team, half, season):
    return season_url(
        "teams", team.abbreviation.lower(), "plan", half, season=season, tail=("edit",)
    )


def _away_url(team, half, season):
    return season_url(
        "teams", team.abbreviation.lower(), "plan", half, season=season, tail=("away",)
    )


def _rotation_url(team, half, season):
    return season_url(
        "teams", team.abbreviation.lower(), "plan", half, season=season, tail=("rotation",)
    )


def _schedule_url(team, season):
    return season_url("teams", team.abbreviation.lower(), "schedule", season=season)


def _bullpen_url(team, half, season):
    return season_url(
        "teams", team.abbreviation.lower(), "plan", half, season=season, tail=("bullpen",)
    )


def _computer_url(team, half, season):
    return season_url(
        "teams", team.abbreviation.lower(), "plan", half, season=season, tail=("computer",)
    )


def _designation_url(team, half, season):
    return season_url(
        "teams", team.abbreviation.lower(), "plan", half, season=season, tail=("designation",)
    )


def by_last_name(players):
    """Card-list order: last name, then first name. A bare name sorts on its last word."""

    def key(player):
        last = (player.last_name or "").strip()
        first = (player.first_name or "").strip()
        if not last and player.name:
            parts = player.name.split()
            last = parts[-1]
            first = " ".join(parts[:-1])
        return (last.casefold(), first.casefold(), (player.name or "").casefold(), player.pk or 0)

    return sorted(players, key=key)


def _lineup_rows(stored):
    """Nine rows of (order, player id, position) from a stored lineup."""
    rows = [(i + 1, entry["player"], entry["position"]) for i, entry in enumerate(stored)]
    while len(rows) < plans.LINEUP_SIZE:
        rows.append((len(rows) + 1, None, plans.LINEUP_POSITIONS[len(rows)]))
    return rows


def _int_or_none(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


class FormState:
    """The lineup editor's selections, from a saved plan or from a posted form."""

    def __init__(self, lineups, starter_hook, orders, fills=None):
        self.lineups = lineups
        self.starter_hook = starter_hook
        self.orders = orders
        # {prefix: {batting order: [player ids]}}: the fill-ins under each spot.
        self.fills = fills or {prefix: {} for prefix, _ in LINEUP_COLUMNS}

    @classmethod
    def from_plan(cls, plan):
        lineups = {
            "vs_lhp": _lineup_rows(plan.lineup_vs_lhp),
            "vs_rhp": _lineup_rows(plan.lineup_vs_rhp),
        }
        saved = lineup_depth.stored_fills(plan)
        fills = {
            prefix: {order: list(saved[prefix].get(position) or []) for order, _, position in rows}
            for prefix, rows in lineups.items()
        }
        return cls(
            lineups,
            plan.starter_hook,
            {name: list(getattr(plan, name) or []) for name, _, _ in ORDER_LISTS},
            fills,
        )

    @classmethod
    def from_away_plan(cls, plan):
        """Away cards when filed; otherwise the half cards remaining road games currently play."""
        lineups = {
            "vs_lhp": _lineup_rows(plan.away_lineup_vs_lhp or plan.lineup_vs_lhp),
            "vs_rhp": _lineup_rows(plan.away_lineup_vs_rhp or plan.lineup_vs_rhp),
        }
        return cls(lineups, plan.starter_hook, {name: [] for name, _, _ in ORDER_LISTS})

    @classmethod
    def from_post(cls, post):
        return cls(
            {prefix: _posted_lineup_rows(post, prefix) for prefix, _ in LINEUP_COLUMNS},
            post.get("starter_hook"),
            {name: _posted_ids(post, name) for name, _, _ in ORDER_LISTS},
            {
                prefix: {order: _posted_ids(post, f"{prefix}_fill_{order}") for order in range(1, plans.LINEUP_SIZE + 1)}
                for prefix, _ in LINEUP_COLUMNS
            },
        )

    def fills_by_position(self):
        """The fill-ins as {prefix: {position: [player ids]}}, each under the position its spot plays."""
        result = {}
        for prefix, rows in self.lineups.items():
            by_position = {}
            for order, _, position in rows:
                ids = self.fills.get(prefix, {}).get(order) or []
                if ids and position:
                    by_position.setdefault(position, []).extend(ids)
            result[prefix] = by_position
        return result


def _posted_lineup_rows(post, prefix):
    return [
        (
            _int_or_none(post.get(f"{prefix}_order_{i}")),
            _int_or_none(post.get(f"{prefix}_player_{i}")),
            post.get(f"{prefix}_position_{i}", ""),
        )
        for i in range(1, plans.LINEUP_SIZE + 1)
    ]


def _entries(rows, players, errors, label):
    """Lineup entries from editor rows. Rows without a player are left out."""
    entries = []
    for order, player_id, position in rows:
        if player_id is None:
            continue
        player = players.get(player_id)
        if player is None or order is None:
            errors.append(f"{label}: each batter needs a player and a batting order.")
            continue
        entries.append({"order": order, "player": player, "position": position})
    return entries


def _same_lineup(entries, stored):
    """True when entries are the stored lineup: the same batters and positions, in order."""
    posted = [
        (entry["player"].id, entry["position"])
        for entry in sorted(entries, key=lambda entry: entry["order"])
    ]
    kept = [(int(entry["player"]), entry["position"]) for entry in stored or []]
    return posted == kept


def _day_lineup(override, had_manual, posted, stored):
    """
    The lineup save_day should store.

    None returns the day to its card. A checked box stores the posted lineup.
    An unchecked box stores it too when that lineup is complete and it is not
    the card, so editing the nine slots is the day's lineup. Unchecking a day
    that already had its own lineup returns it to the card.
    """
    if override:
        return posted
    if had_manual:
        return None
    if len(posted) != plans.LINEUP_SIZE or _same_lineup(posted, stored):
        return None
    return posted


def _lineup_fields(state):
    """Lineup entries and designation lists for save_lineups, plus errors for unknown players."""
    ids = set()
    for rows in state.lineups.values():
        ids |= {player_id for _, player_id, _ in rows if player_id is not None}
    for player_ids in state.orders.values():
        ids |= set(player_ids)
    fills = state.fills_by_position()
    for by_position in fills.values():
        for player_ids in by_position.values():
            ids |= set(player_ids)
    players = models.Player.objects.in_bulk(ids)
    errors = []
    fields = {
        "lineup_vs_lhp": _entries(state.lineups["vs_lhp"], players, errors, "Lineup vs LHP"),
        "lineup_vs_rhp": _entries(state.lineups["vs_rhp"], players, errors, "Lineup vs RHP"),
        "starter_hook": state.starter_hook,
        "lineup_fills": {},
    }
    for prefix, by_position in fills.items():
        for position, player_ids in by_position.items():
            for player_id in player_ids:
                player = players.get(player_id)
                if player is None:
                    errors.append(f"{plans.FILL_LABELS[prefix]}: that player is not a player.")
                    continue
                fields["lineup_fills"].setdefault(prefix, {}).setdefault(position, []).append(player)
    for name, label, _ in ORDER_LISTS:
        found = []
        for player_id in state.orders[name]:
            player = players.get(player_id)
            if player is None:
                errors.append(f"{label}: that player is not a player.")
                continue
            found.append(player)
        fields[name] = found
    return fields, errors


def _roster(team, season, half, game=None):
    """Pitchers from the half's roster, or one game's, and hitters on the MLB roster now.

    Both lists are in last-name order for the card stacks.
    """
    rosters = roster_moves.HalfRosters(team, season, half)
    ids = rosters.for_game(game) if game is not None else rosters.all
    roster = by_last_name(models.Player.objects.filter(id__in=ids))
    return {
        "pitchers": [player for player in roster if plans.can_pitch(player)],
        "hitters": by_last_name(plans.lineup_hitters(ids, season)),
    }


def _designation_flags(players, season):
    """player id → confined_to_relief, only for counters that already exist."""
    return dict(
        models.UsageCounter.objects.filter(
            player_id__in=[player.id for player in players],
            season=season,
        ).values_list("player_id", "confined_to_relief")
    )


def _annotate_start_usage(cards, team, season, on_grid=(), lock_spent=True):
    """Add scheduled, completed and remaining starts onto pitcher cards.

    on_grid is the days this page can still change. lock_spent keeps a pitcher
    with nothing left from being dragged onto another start.
    """
    if not cards:
        return
    on_grid = set(on_grid)
    counted = plans.start_usage(team, season, [card["player"] for card in cards.values()])
    for player_id, card in cards.items():
        row = counted[player_id]
        card["show_start_usage"] = True
        card["starts_cap"] = row["cap"]
        card["starts_made"] = row["made"]
        card["starts_scheduled"] = row["scheduled"]
        card["starts_remaining"] = row["remaining"]
        card["starts_elsewhere"] = sum(1 for day in row["days"] if day not in on_grid)
        card["can_schedule"] = row["remaining"] > 0 if lock_spent else True


def _built_cards(players, season, kind, *, half=None, extra_mirp_id=None):
    stats, cards = decision_cards.load(players, season)
    flags = _designation_flags(players, season) if kind == "p" else {}
    relieved = None
    if kind == "p" and usage._relief_rule_on(season - 1):
        relieved = usage.relieved_by_player(players, season - 1)
    built = {}
    for player in players:
        hit, pitch = stats.get(player.id, ({}, {}))
        card = cards.get(player.id)
        if kind == "p":
            confined = flags[player.id] if player.id in flags else None
            built[player.id] = decision_cards.pitcher_card(
                player,
                pitch,
                card,
                designation=decision_cards.shown_designation(pitch, confined),
                card_season=season - 1,
                relieved=None if relieved is None else relieved.get(player.id, False),
            )
        else:
            built[player.id] = decision_cards.hitter_card(player, hit, card)
    if kind == "p" and half is not None:
        roles = usage.role_badges(
            players,
            season - 1,
            season=season,
            halves=(half,),
            extra_mirp_id=extra_mirp_id,
            extra_half=half,
        )[half]
        for player_id, role in roles.items():
            built[player_id]["role"] = role
    return built


def _with_missing(cards, ids, season, kind, *, half=None, extra_mirp_id=None):
    missing = [player_id for player_id in ids if player_id and player_id not in cards]
    if not missing:
        return cards
    extra = list(models.Player.objects.filter(id__in=missing))
    return {**cards, **_built_cards(extra, season, kind, half=half, extra_mirp_id=extra_mirp_id)}


def _slots(rows, cards, season, kind):
    cards = _with_missing(cards, [player_id for _, player_id, _ in rows], season, kind)
    slots = []
    for order, player_id, position in rows:
        card = cards.get(player_id)
        slots.append(
            {
                "order": order,
                "player_id": player_id or "",
                "position": position,
                "card": card,
                "choices": (card or {}).get("positions") or plans.LINEUP_POSITIONS,
                "emergency": (card or {}).get("emergency_positions") or [],
            }
        )
    return slots


def _padded_slots(ids, cards, season, count, kind="p", *, half=None, extra_mirp_id=None):
    """Slots for an ordered list: at least count of them, and one for every player already named."""
    ids = [player_id for player_id in ids if player_id]
    width = max(count, len(ids))
    ids = ids + [None] * (width - len(ids))
    cards = _with_missing(cards, ids, season, kind, half=half, extra_mirp_id=extra_mirp_id)
    return [{"player_id": player_id or "", "card": cards.get(player_id)} for player_id in ids]


def _shown_hook(value):
    """The hook button a pitcher shows. A missing hook, or default, is normal. A settings dict is advanced."""
    if isinstance(value, dict):
        return computer_manager.ADVANCED_HOOK
    allowed = {hook for hook, _ in models.HalfPlan.STARTER_HOOK_CHOICES}
    if value in allowed:
        return value
    return models.HalfPlan.NORMAL_HOOK


def _hook_numbers(value):
    """The three advanced numbers to show. A simple hook shows the defaults, unused until he turns it on."""
    defaults = computer_manager.ADVANCED_HOOK_DEFAULTS
    if isinstance(value, dict):
        return {
            "within": value.get("within", defaults["within"]),
            "runs": value.get("runs", defaults["runs"]),
            "fatigue": value.get("fatigue", defaults["fatigue"]),
        }
    return dict(defaults)


def _annotate_hooks(slots, hooks, key_for):
    """Put each slot's hook, its three advanced numbers, and the posted field key on the slot."""
    hooks = hooks or {}
    for index, slot in enumerate(slots, start=1):
        player_id = slot["player_id"]
        raw = hooks.get(str(player_id)) if player_id else None
        slot["hook"] = _shown_hook(raw) if player_id else ""
        slot.update(_hook_numbers(raw))
        slot["hook_key"] = key_for(index)
    return slots


def _rotation_slots(ids, cards, season, hooks=None, *, half=None):
    slots = _padded_slots(list(ids)[:ROTATION_SLOTS], cards, season, ROTATION_SLOTS, half=half)
    return _annotate_hooks(slots, hooks, lambda index: index)


def _pitcher_hook_choices():
    return [
        {
            "value": value,
            "label": label,
            "note": computer_manager.hook_blurb(value),
        }
        for value, label in models.HalfPlan.STARTER_HOOK_CHOICES
    ] + [
        {
            "value": computer_manager.ADVANCED_HOOK,
            "label": "Advanced",
            "note": computer_manager.ADVANCED_HOOK_NOTE,
        }
    ]


def _posted_starter_hooks(post):
    """
    Individual hooks posted with the rotation, or None when that form has
    no hook fields. A blank choice is no hook of his own. The number on the
    field is the rotation slot, including empty slots.
    """
    if not any(key.startswith("hook_") for key in post):
        return None
    hooks = {}
    for index, value in enumerate(post.getlist("rotation"), start=1):
        player_id = _int_or_none(value)
        if player_id is None:
            continue
        choice = post.get(f"hook_{index}") or ""
        if choice == computer_manager.ADVANCED_HOOK:
            hooks[str(player_id)] = {
                "within": post.get(f"hook_within_{index}", ""),
                "runs": post.get(f"hook_runs_{index}", ""),
                "fatigue": post.get(f"hook_fatigue_{index}", ""),
            }
        elif choice:
            hooks[str(player_id)] = choice
    return hooks


def _hook_summary(choice):
    """The words after a pitcher's name when his hook is not normal."""
    cleaned = computer_manager.advanced_settings(choice)
    if cleaned:
        return (
            f"Advanced (within {cleaned['within']}, "
            f"{cleaned['runs']} runs, {cleaned['fatigue']}% fatigue)"
        )
    if choice in (models.HalfPlan.QUICK_HOOK, models.HalfPlan.SLOW_HOOK):
        return dict(models.HalfPlan.STARTER_HOOK_CHOICES).get(choice, choice)
    return None


def _named_hooks(plan, player_ids, stored):
    """Pitchers in this order whose hook is not normal."""
    if plan is None:
        return []
    chosen = []
    for player_id in player_ids:
        label = _hook_summary((stored or {}).get(str(player_id)))
        if label:
            chosen.append((player_id, label))
    if not chosen:
        return []
    players = models.Player.objects.in_bulk([player_id for player_id, _ in chosen])
    return [
        {"player": players[player_id], "label": label}
        for player_id, label in chosen
        if player_id in players
    ]


def _own_starter_hooks(plan):
    """Starters whose own hook is not normal, in rotation order."""
    if plan is None:
        return []
    return _named_hooks(plan, plan.rotation or [], plan.starter_hooks)


def _own_reliever_hooks(plan):
    """Relievers whose own hook is not normal: closer, then single-inning, then multi-inning."""
    if plan is None:
        return []
    ids = ([plan.closer_id] if plan.closer_id else []) + list(plan.sirp or []) + list(plan.mirp or [])
    return _named_hooks(plan, ids, plan.reliever_hooks)


def _posted_reliever_hooks(post):
    """
    Reliever hooks posted with the bullpen, or None when that form has no
    hook fields. The field key is the role and the slot, such as sirp_1.
    """
    if not any(key.startswith("hook_") for key in post):
        return None
    hooks = {}
    for name, _, _, _ in BULLPEN_GROUPS:
        for index, value in enumerate(post.getlist(name), start=1):
            player_id = _int_or_none(value)
            if player_id is None:
                continue
            key = f"{name}_{index}"
            choice = post.get(f"hook_{key}") or ""
            if choice == computer_manager.ADVANCED_HOOK:
                hooks[str(player_id)] = {
                    "within": post.get(f"hook_within_{key}", ""),
                    "runs": post.get(f"hook_runs_{key}", ""),
                    "fatigue": post.get(f"hook_fatigue_{key}", ""),
                }
            elif choice:
                hooks[str(player_id)] = choice
    return hooks


def _posted_ids(post, name):
    return [player_id for player_id in (_int_or_none(value) for value in post.getlist(name)) if player_id]


def _posted_starter_mirp(post, errors):
    """The posted starter MIRP. KEEP when the form did not send the field. None clears it."""
    if "starter_mirp" not in post:
        return plans.KEEP
    ids = _posted_ids(post, "starter_mirp")
    if len(ids) > 1:
        errors.append("A half has one MIRP. Clear him before naming another.")
        return plans.KEEP
    if not ids:
        return None
    player = models.Player.objects.filter(pk=ids[0]).first()
    if player is None:
        errors.append("That pitcher is not a player.")
        return plans.KEEP
    return player


def _bullpen_from_plan(plan):
    return {
        "closer": ([plan.closer_id] if plan.closer_id else []) + list(plan.closer_backups or []),
        "sirp": list(plan.sirp or []),
        "mirp": list(plan.mirp or []),
        "bullpen_logic": plan.bullpen_logic or models.HalfPlan.TRADITIONAL_PEN,
        "bullpen_rules": plan.bullpen_rules or {},
    }


def _manager_from_plan(plan):
    return {
        "bullpen_logic": plan.bullpen_logic or models.HalfPlan.TRADITIONAL_PEN,
        "bullpen_rules": plan.bullpen_rules or {},
        "pinch_rate": plan.pinch_rate or models.HalfPlan.AVERAGE,
        "defense_rate": plan.defense_rate or models.HalfPlan.AVERAGE,
        "steal_rate": plan.steal_rate or models.HalfPlan.AVERAGE,
        "extra_base_rate": plan.extra_base_rate or models.HalfPlan.AVERAGE,
        "hold_runner": plan.hold_runner or models.HalfPlan.HOLD_AUTO,
    }


def _manager_from_post(post):
    return {
        "bullpen_logic": post.get("bullpen_logic"),
        "bullpen_rules": {},
        "adv_values": computer_manager.posted_form_values(post),
        "pinch_rate": post.get("pinch_rate"),
        "defense_rate": post.get("defense_rate"),
        "steal_rate": post.get("steal_rate"),
        "extra_base_rate": post.get("extra_base_rate"),
        "hold_runner": post.get("hold_runner"),
    }


def _hold_fields(selected):
    """The hold on first as the tendency include reads it: the choices, the selected one and its sentence."""
    selected = selected or models.HalfPlan.HOLD_AUTO
    return {
        "value": selected,
        "label": dict(models.HalfPlan.HOLD_RUNNER_CHOICES).get(selected, selected),
        "note": computer_manager.describe_hold(selected),
        "choices": [
            {
                "value": value,
                "label": label,
                "note": computer_manager.describe_hold(value),
                "checked": value == selected,
            }
            for value, label in models.HalfPlan.HOLD_RUNNER_CHOICES
        ],
    }


def _tendency_fields(kind, selected):
    selected = selected or models.HalfPlan.AVERAGE
    return {
        "value": selected,
        "label": dict(models.HalfPlan.TENDENCY_CHOICES).get(selected, selected),
        "note": computer_manager.describe_tendency(kind, selected),
        "choices": [
            {
                "value": value,
                "label": label,
                "note": computer_manager.describe_tendency(kind, value),
                "checked": value == selected,
            }
            for value, label in models.HalfPlan.TENDENCY_CHOICES
        ],
    }


def _without_relief_blocked(state, season, half):
    """
    The stored bullpen without the arms the starter relief rule blocks, so
    the page does not show them in a role and the next save drops them.
    """
    ids = [player_id for name, _, _, _ in BULLPEN_GROUPS for player_id in state[name]]
    blocked = plans.relief_blocked_ids(list(models.Player.objects.filter(pk__in=ids)), season, half)
    if not blocked:
        return state
    kept = dict(state)
    for name, _, _, _ in BULLPEN_GROUPS:
        kept[name] = [player_id for player_id in state[name] if player_id not in blocked]
    return kept


def _bullpen_from_post(post):
    return {
        "closer": _posted_ids(post, "closer"),
        "sirp": _posted_ids(post, "sirp"),
        "mirp": _posted_ids(post, "mirp"),
        "bullpen_logic": post.get("bullpen_logic"),
        "bullpen_rules": {},
        "adv_values": computer_manager.posted_form_values(post),
    }


def _half_note(half):
    if half == 1:
        return "First half. Games 82–162 stay off the schedule until the second half is enabled."
    return "Second half."


# Where each page's playing time is: the lineup positions, the rotation's starts or the bullpen's innings.
PLAYING_TIME_NOTES = {
    "rotation": (
        "Give a starter a number of starts and the rotation skips his turn once he has made or is down for "
        "that many; the next starter in order takes it. A starter with no number pitches every turn up to "
        "his starts cap."
    ),
    "bullpen": (
        "Give a reliever a number of bullpen innings and the computer passes him over once he has thrown "
        "them, while another arm is available. A reliever with no number pitches whenever his role calls, "
        "up to his innings cap."
    ),
}


def _playing_time(team, season, section, errors=()):
    """The page's part of the season depth chart: its spots, who they use, and the note on how the computer reads it."""
    chart = depth.describe(team, season)
    if section == "rotation":
        spots = [chart.rotation]
        players = [line for line in chart.players if line.starts]
    else:
        spots = [chart.bullpen]
        players = [line for line in chart.players if line.innings]
    return {
        "section": section,
        "spots": spots,
        "players": players,
        "note": PLAYING_TIME_NOTES[section],
        "estimate_note": chart.estimate_note,
        "errors": list(errors),
    }


def _saved_spot(request, team, season, url):
    """Save a posted playing-time spot. Returns a redirect on success, or the errors to show."""
    errors = depth_views.save_spot(team, season, request.POST)
    if errors:
        return None, errors
    messages.success(request, "Saved the playing time.")
    return redirect(f"{url}#playing-time"), []


# A spot at 100% is green. A spot still short is orange.
COVERED_COLOR = "#15803d"
SHORT_COLOR = "#c2410c"


def _editor_coverage(team, season, half, state, hitters):
    """The Coverage of the editor's two cards as they stand, with a budget for every hitter on the page."""
    cards = {
        prefix: [{"player": player_id, "position": position} for _, player_id, position in rows]
        for prefix, rows in state.lineups.items()
    }
    fills = state.fills_by_position()
    ids = {entry["player"] for entries in cards.values() for entry in entries if entry["player"] is not None}
    ids |= {player_id for by_position in fills.values() for group in by_position.values() for player_id in group}
    ids |= {player.id for player in hitters}
    players = list(models.Player.objects.filter(id__in=ids))
    half_count, season_count = lineup_depth.season_counts(team, season, half)
    budgets = lineup_depth.budgets_for(players, season, half, half_count, season_count)
    targets = lineup_depth.targets(half_count, season_count, lineup_depth.left_share(season))
    return lineup_depth.cover(cards, fills, targets, budgets)


def _cover_slots(slots, spots, cards):
    """Put each spot's share, its percent and its fill-ins' cards on the lineup slots, in batting order."""
    for slot, item in zip(slots, spots):
        empty = item.starter is None
        slot["cover"] = {
            "percent": 0 if empty else item.percent,
            "color": COVERED_COLOR if not empty and item.percent >= 100 else SHORT_COLOR,
            "starter_pa": item.starter_pa,
            "target": item.target,
            "short": item.target if empty else item.short,
            "unlimited": item.unlimited,
            "empty": empty,
        }
        slot["fills"] = [
            {"player_id": player_id, "pa": pa, "card": cards.get(player_id)}
            for player_id, pa in item.fills
        ]
        slot["fill_open"] = bool(slot["fills"]) or (not empty and not item.unlimited)


def _common(request, team, half, season):
    context = utils.build_context(request)
    context.update(
        {
            "team": team,
            "half": half,
            "plan_season": season,
            "is_open": plans.is_open(half),
            "can_edit": plans.can_edit(request.user, team),
            "closed_message": plans.closed_message(half),
            "half_note": _half_note(half),
            "positions": plans.LINEUP_POSITIONS,
            "designation_url": _designation_url(team, half, season),
            "away_url": _away_url(team, half, season),
            "edit_url": _edit_url(team, half, season),
        }
    )
    return context


@never_cache
def team_plan(request, abbreviation, half, season=None):
    team = _team_and_half(abbreviation, half)
    bounced = bounce(request, "teams", team.abbreviation.lower(), "plan", half, season=season)
    if bounced:
        return bounced
    season = int(season)
    context = _common(request, team, half, season)
    plan = plans.find_plan(team, season, half)
    context["plan"] = plan
    context["own_starter_hooks"] = _own_starter_hooks(plan)
    context["own_reliever_hooks"] = _own_reliever_hooks(plan)
    if plan is not None:
        hitters = {
            player_id
            for lineup in (plan.lineup_vs_lhp, plan.lineup_vs_rhp)
            for entry in lineup
            for player_id in (entry["player"],)
        }
        players = list(models.Player.objects.filter(id__in=hitters))
        cards = _built_cards(players, season, "h")
        capped = {player.id for player in players if plans.is_capped_batter(player, season)}
        coverage = lineup_depth.describe(plan)
        filled = {
            player_id
            for spots in coverage.spots.values()
            for item in spots
            for player_id, _ in item.fills
        }
        cards = _with_missing(cards, list(filled), season, "h")
        columns = []
        for prefix, label in LINEUP_COLUMNS:
            stored = plan.lineup_vs_lhp if prefix == "vs_lhp" else plan.lineup_vs_rhp
            slots = _slots(_lineup_rows(stored), cards, season, "h")
            for slot in slots:
                if slot["card"] is not None:
                    slot["card"] = {**slot["card"], "capped": slot["card"]["player"].id in capped}
            _cover_slots(slots, coverage.spots.get(prefix, []), cards)
            columns.append((prefix, label, slots))
        context["lineup_columns"] = columns
        context["lineup_targets"] = coverage.targets
    return render(request, "team_plan.html", context)


def _half_lineup_hitters(team, season, half):
    """
    Hitters the half lineup cards can name. Those cards cover home days, so
    while a home game is still unopened the stack is the home roster. A
    call-up is filed on the remaining-away cards, or on a road day.
    """
    rosters = roster_moves.HalfRosters(team, season, half)
    games = plans.half_games(team, season, half)
    home_left = any(
        game.series.home_team_id == team.id and not plans.is_locked(game)
        for game in games.values()
    )
    ids = rosters.home if home_left else rosters.road
    return by_last_name(plans.lineup_hitters(ids, season))


def _editor_context(request, team, half, season, state, errors):
    context = _common(request, team, half, season)
    roster = _roster(team, season, half)
    roster["hitters"] = _half_lineup_hitters(team, season, half)
    cards = _built_cards(roster["hitters"], season, "h")
    coverage = _editor_coverage(team, season, half, state, roster["hitters"])
    for player_id, card in cards.items():
        budget = coverage.budgets.get(player_id)
        card["budget"] = "unlimited" if budget is None else str(budget)
    filled = [
        player_id
        for by_order in state.fills.values()
        for player_ids in by_order.values()
        for player_id in player_ids
    ]
    slot_cards = _with_missing(cards, filled, season, "h")
    columns = []
    for prefix, label in LINEUP_COLUMNS:
        slots = _slots(state.lineups[prefix], slot_cards, season, "h")
        _cover_slots(slots, coverage.spots.get(prefix, []), slot_cards)
        columns.append((prefix, label, slots))
    context.update(roster)
    context.update(
        {
            "errors": errors,
            "hitter_cards": list(cards.values()),
            "lineup_columns": columns,
            "lineup_targets": coverage.targets,
            "order_lists": [
                {
                    "name": name,
                    "label": label,
                    "note": note,
                    "slots": _padded_slots(state.orders[name], cards, season, ORDER_SLOTS, "h"),
                }
                for name, label, note in ORDER_LISTS
            ],
            "editable": True,
        }
    )
    return context


@never_cache
def team_plan_edit(request, abbreviation, half, season=None):
    team = _team_and_half(abbreviation, half)
    bounced = bounce(
        request, "teams", team.abbreviation.lower(), "plan", half, season=season, tail=("edit",)
    )
    if bounced:
        return bounced
    season = int(season)
    if not plans.can_edit(request.user, team):
        return HttpResponseForbidden("Only this team's owner and the commissioner can edit its lineups.")
    plan = plans.find_plan(team, season, half) or models.HalfPlan(team=team, season=season, half=half)

    errors = []
    if request.method == "POST" and request.POST.get("clear_lineup"):
        which = request.POST.get("clear_lineup")
        try:
            plans.clear_lineup(plan, which)
        except plans.PlanError as error:
            errors = error.errors
            state = FormState.from_plan(plan)
        else:
            messages.success(request, f"Cleared the {dict(LINEUP_COLUMNS)[which]} lineup.")
            return redirect(_edit_url(team, half, season))
    elif request.method == "POST":
        state = FormState.from_post(request.POST)
        fields, errors = _lineup_fields(state)
        if not errors:
            try:
                plans.save_lineups(plan, **fields)
            except plans.PlanError as error:
                errors = error.errors
            else:
                messages.success(request, f"Saved the half {half} lineups.")
                return redirect(_plan_url(team, half, season))
    else:
        state = FormState.from_plan(plan)

    context = _editor_context(request, team, half, season, state, errors)
    return render(request, "team_plan_edit.html", context, status=400 if errors else 200)


def _away_roster(team, season, half):
    """Hitters on the current road roster, including call-ups and a hitter on neither roster with plate appearances left."""
    rosters = roster_moves.HalfRosters(team, season, half)
    ids = rosters.road
    roster = by_last_name(models.Player.objects.filter(id__in=ids))
    return {
        "pitchers": [player for player in roster if plans.can_pitch(player)],
        "hitters": by_last_name(plans.lineup_hitters(ids, season)),
    }


def _away_editor_context(request, team, half, season, state, errors):
    context = _common(request, team, half, season)
    roster = _away_roster(team, season, half)
    cards = _built_cards(roster["hitters"], season, "h")
    columns = []
    for prefix, label in LINEUP_COLUMNS:
        slots = _slots(state.lineups[prefix], cards, season, "h")
        columns.append((prefix, label, slots))
    context.update(roster)
    context.update(
        {
            "errors": errors,
            "hitter_cards": list(cards.values()),
            "lineup_columns": columns,
            "editable": True,
        }
    )
    return context


@never_cache
def team_plan_away(request, abbreviation, half, season=None):
    """File the lineups remaining road games play. Home games keep the half cards."""
    team = _team_and_half(abbreviation, half)
    bounced = bounce(
        request, "teams", team.abbreviation.lower(), "plan", half, season=season, tail=("away",)
    )
    if bounced:
        return bounced
    season = int(season)
    if not plans.can_edit(request.user, team):
        return HttpResponseForbidden("Only this team's owner and the commissioner can edit its lineups.")
    plan = plans.find_plan(team, season, half) or models.HalfPlan(team=team, season=season, half=half)

    errors = []
    if request.method == "POST" and request.POST.get("clear_lineup"):
        which = request.POST.get("clear_lineup")
        try:
            plans.clear_away_lineup(plan, which)
        except plans.PlanError as error:
            errors = error.errors
            state = FormState.from_away_plan(plan)
        else:
            messages.success(request, f"Cleared the remaining away {dict(LINEUP_COLUMNS)[which]} lineup.")
            return redirect(_away_url(team, half, season))
    elif request.method == "POST":
        state = FormState.from_post(request.POST)
        fields, errors = _lineup_fields(state)
        if not errors:
            try:
                plans.save_away_lineups(
                    plan,
                    lineup_vs_lhp=fields["lineup_vs_lhp"],
                    lineup_vs_rhp=fields["lineup_vs_rhp"],
                )
            except plans.PlanError as error:
                errors = error.errors
            else:
                messages.success(request, "Saved the remaining away lineups.")
                return redirect(_away_url(team, half, season))
    else:
        state = FormState.from_away_plan(plan)
        road = roster_moves.HalfRosters(team, season, half).road
        for prefix, rows in state.lineups.items():
            state.lineups[prefix] = [
                (order, player_id if player_id in road else None, position)
                for order, player_id, position in rows
            ]

    context = _away_editor_context(request, team, half, season, state, errors)
    return render(request, "team_plan_away.html", context, status=400 if errors else 200)


@never_cache
def team_plan_rotation(request, abbreviation, half, season=None):
    team = _team_and_half(abbreviation, half)
    bounced = bounce(
        request,
        "teams",
        team.abbreviation.lower(),
        "plan",
        half,
        season=season,
        tail=("rotation",),
    )
    if bounced:
        return bounced
    season = int(season)
    plan = plans.find_plan(team, season, half) or models.HalfPlan(team=team, season=season, half=half)
    ids = list(plan.rotation) if plan.pk else []
    hooks = dict(plan.starter_hooks or {}) if plan.pk else {}

    errors = []
    spot_errors = []
    if depth_views.is_spot_post(request):
        if not plans.can_edit(request.user, team):
            return HttpResponseForbidden("Only this team's owner and the commissioner can set the rotation.")
        done, spot_errors = _saved_spot(request, team, season, _rotation_url(team, half, season))
        if done:
            return done
    elif request.method == "POST":
        if not plans.can_edit(request.user, team):
            return HttpResponseForbidden("Only this team's owner and the commissioner can set the rotation.")
        posted = [_int_or_none(value) for value in request.POST.getlist("rotation")]
        posted = [player_id for player_id in posted if player_id]
        posted_hooks = _posted_starter_hooks(request.POST)
        if posted_hooks is not None:
            hooks = posted_hooks
        players = models.Player.objects.in_bulk(posted)
        unknown = [player_id for player_id in posted if player_id not in players]
        if unknown:
            errors.append("That starter is not a player.")
        if not errors:
            try:
                warnings = plans.push_rotation(
                    plan,
                    [players[player_id] for player_id in posted],
                    starter_hooks=posted_hooks,
                )
            except plans.PlanError as error:
                errors = error.errors
                ids = posted
            else:
                for warning in warnings:
                    messages.warning(request, warning)
                messages.success(request, "Pushed the rotation onto the schedule.")
                return redirect(_schedule_url(team, season))
        else:
            ids = posted

    context = _common(request, team, half, season)
    roster = _roster(team, season, half)
    cards = _built_cards(roster["pitchers"], season, "p", half=half)
    # The rotation is an order, not a place to add starts, so a spent arm stays draggable.
    _annotate_start_usage(cards, team, season, lock_spent=False)
    # The picker offers pitchers who can start. role r did not start.
    # s and sr stay, including this half's MIRP. A slot that already holds an r pitcher still shows him.
    context.update(
        {
            "errors": errors,
            "pitcher_cards": [card for card in cards.values() if card.get("role") != "r"],
            "rotation_slots": _rotation_slots(ids, cards, season, hooks, half=half),
            "starter_hooks": _pitcher_hook_choices(),
            "schedule_url": _schedule_url(team, season),
            "playing_time": _playing_time(team, season, "rotation", spot_errors),
        }
    )
    return render(request, "team_rotation.html", context, status=400 if errors or spot_errors else 200)


def _bullpen_players(state, errors):
    """Players for each role, in the posted order. Unknown ids become an error and stop the save."""
    ids = [player_id for name, _, _, _ in BULLPEN_GROUPS for player_id in state[name]]
    players = models.Player.objects.in_bulk(ids)
    if any(player_id not in players for player_id in ids):
        errors.append("That pitcher is not a player.")
        return None
    return {name: [players[player_id] for player_id in state[name]] for name, _, _, _ in BULLPEN_GROUPS}


def _bullpen_context(
    request, team, half, season, state, errors, rotation_ids=(), spot_errors=(), hooks=None, starter_mirp_id=None,
):
    context = _common(request, team, half, season)
    context["playing_time"] = _playing_time(team, season, "bullpen", spot_errors)
    roster = _roster(team, season, half)
    # Starters already in this half's rotation are not bullpen arms.
    # A starter with no relief appearance in the qualifying window is not listed,
    # except the one starter this half names as its MIRP.
    taken = set(rotation_ids)
    blocked = usage.starts_only_ids(roster["pitchers"], season - 1)
    if blocked:
        blocked -= usage.starter_mirp_ids(season, half)
        if starter_mirp_id:
            blocked.discard(starter_mirp_id)
    available = [player for player in roster["pitchers"] if player.id not in taken and player.id not in blocked]
    cards = _built_cards(available, season, "p", half=half, extra_mirp_id=starter_mirp_id)
    labels = dict(models.HalfPlan.BULLPEN_LOGIC_CHOICES)
    logic = state["bullpen_logic"] or models.HalfPlan.TRADITIONAL_PEN
    if state.get("adv_values"):
        adv_values = state["adv_values"]
    else:
        adv_values = computer_manager.form_values(
            computer_manager.rules_for_display(logic, state.get("bullpen_rules"))
        )
    plan = plans.find_plan(team, season, half) or models.HalfPlan(team=team, season=season, half=half)
    plan.bullpen_logic, plan.bullpen_rules = logic, state.get("bullpen_rules") or {}
    pen = _pen_coverage(plan, state, rotation_ids, cards)
    can_edit = context.get("can_edit")
    context.update(
        {
            "errors": errors,
            "pitcher_cards": list(cards.values()),
            "pen": pen,
            "bullpen_groups": [
                {
                    "name": name,
                    "label": label,
                    "note": note,
                    "cover": pen["groups"][name],
                    "slots": _with_arm_notes(
                        _annotate_hooks(
                            _padded_slots(
                                state[name],
                                cards,
                                season,
                                max(count, len([i for i in state[name] if i]) + 1) if can_edit else count,
                                half=half,
                                extra_mirp_id=starter_mirp_id,
                            ),
                            hooks,
                            lambda index, group=name: f"{group}_{index}",
                        ),
                        pen["groups"][name],
                        pen["budgets"],
                    ),
                }
                for name, label, count, note in BULLPEN_GROUPS
            ],
            "bullpen_logic": logic,
            "bullpen_logic_label": labels.get(logic, logic),
            "bullpen_logic_note": computer_manager.describe_bullpen_logic(logic, state.get("bullpen_rules")),
            "bullpen_logics": [
                {
                    "value": value,
                    "label": label,
                    "note": computer_manager.describe_bullpen_logic(value),
                    "rules_json": computer_manager.shortcut_rules_json(value),
                    "checked": value == logic,
                }
                for value, label in models.HalfPlan.BULLPEN_LOGIC_CHOICES
            ],
            "adv_fields": computer_manager.adv_fields(adv_values),
            "pitcher_hooks": _pitcher_hook_choices(),
        }
    )
    choices, notes = plans.starter_mirp_choices(season, half, roster["pitchers"], starter_mirp_id)
    context["starter_mirp_choices"] = choices
    context["starter_mirp_notes"] = notes
    context["starter_mirp_id"] = starter_mirp_id
    context["starter_mirp"] = next((player for player in choices if player.id == starter_mirp_id), None)
    return context


def _cover_color(percent):
    return COVERED_COLOR if percent >= 100 else SHORT_COLOR


def _group_cover(group):
    """One bullpen group's innings for the page: target, covered, percent, short, and each arm's share."""
    return {
        "target": bullpen_depth.innings(group.target),
        "target_outs": group.target,
        "covered": bullpen_depth.innings(group.covered),
        "percent": group.percent,
        "short": bullpen_depth.innings(group.short),
        "color": _cover_color(group.percent),
        "arms": {
            arm.player: {"give": bullpen_depth.innings(arm.give), "spare": bullpen_depth.innings(arm.spare)}
            for arm in group.arms
        },
    }


def _pen_coverage(plan, state, rotation_ids, cards):
    """
    The bullpen's innings this half as the page shows them, for the arms in
    state and the plan's rotation. Each pitcher card gets the relief outs he
    can give, for the page's script.
    """
    groups = {name: [player_id for player_id in state[name] if player_id] for name, _, _, _ in BULLPEN_GROUPS}
    found = bullpen_depth.inputs(plan, groups=groups, rotation=rotation_ids, others=list(cards))
    coverage = bullpen_depth.describe_inputs(found, plan.bullpen_logic, plan.bullpen_rules)
    for player_id, card in cards.items():
        card["relief_outs"] = found.budgets.get(player_id)
    labels = dict(models.HalfPlan.BULLPEN_LOGIC_CHOICES)
    comparison = [
        {
            "label": row.label,
            "current": row.logic == plan.bullpen_logic,
            "cells": [
                {"percent": group.percent, "color": _cover_color(group.percent)}
                for group in (row.coverage.groups[name] for name in bullpen_depth.GROUPS)
            ],
            "in_group": bullpen_depth.innings(row.coverage.covered),
        }
        for row in bullpen_depth.compare(plan, found=found)
    ]
    short = bullpen_depth.innings(coverage.short)
    return {
        "games": coverage.games,
        "start_innings": round(coverage.start_outs / 3, 1),
        "need": bullpen_depth.innings(coverage.need),
        "need_outs": coverage.need,
        "covered": bullpen_depth.innings(coverage.covered),
        "spare": bullpen_depth.innings(coverage.spare),
        "short": short,
        "short_color": _cover_color(0 if short else 100),
        "usage_label": labels.get(plan.bullpen_logic, labels[models.HalfPlan.TRADITIONAL_PEN]),
        "advanced": plan.bullpen_logic == models.HalfPlan.ADVANCED_PEN,
        "closer_outings": coverage.closer_outings,
        "one_arm_outings": coverage.one_arm_outings,
        "needs_backup": coverage.closer_outings > coverage.one_arm_outings and len(groups["closer"]) < 2,
        "groups": {name: _group_cover(coverage.groups[name]) for name in bullpen_depth.GROUPS},
        "comparison": comparison,
        "budgets": found.budgets,
    }


def _with_arm_notes(slots, cover, budgets):
    """Each filled slot's innings: what his group takes from him and what is left over."""
    for slot in slots:
        slot["arm"] = cover["arms"].get(slot["player_id"]) if slot["player_id"] else None
        if slot["card"] is not None and slot["player_id"]:
            slot["card"]["relief_outs"] = budgets.get(slot["player_id"])
    return slots


@never_cache
def team_plan_bullpen(request, abbreviation, half, season=None):
    team = _team_and_half(abbreviation, half)
    bounced = bounce(
        request,
        "teams",
        team.abbreviation.lower(),
        "plan",
        half,
        season=season,
        tail=("bullpen",),
    )
    if bounced:
        return bounced
    season = int(season)
    plan = plans.find_plan(team, season, half) or models.HalfPlan(team=team, season=season, half=half)
    state = _without_relief_blocked(_bullpen_from_plan(plan), season, half)
    rotation_ids = list(plan.rotation or []) if plan.pk else []

    errors = []
    spot_errors = []
    if depth_views.is_spot_post(request):
        if not plans.can_edit(request.user, team):
            return HttpResponseForbidden("Only this team's owner and the commissioner can set the bullpen.")
        done, spot_errors = _saved_spot(request, team, season, _bullpen_url(team, half, season))
        if done:
            return done
    elif request.method == "POST":
        if not plans.can_edit(request.user, team):
            return HttpResponseForbidden("Only this team's owner and the commissioner can set the bullpen.")
        state = _bullpen_from_post(request.POST)
        if state["bullpen_logic"] == models.HalfPlan.ADVANCED_PEN:
            rules, rule_errors = computer_manager.rules_from_post(request.POST)
            state["bullpen_rules"] = rules or {}
            errors.extend(rule_errors)
        found = _bullpen_players(state, errors)
        named = _posted_starter_mirp(request.POST, errors)
        if found is not None and not errors:
            try:
                save_kwargs = {}
                if named is not plans.KEEP:
                    save_kwargs["starter_mirp"] = named
                warnings = plans.save_bullpen(
                    plan,
                    closer=found["closer"][0] if found["closer"] else None,
                    closer_backups=found["closer"][1:],
                    sirp=found["sirp"],
                    mirp=found["mirp"],
                    bullpen_logic=state["bullpen_logic"],
                    bullpen_rules=state.get("bullpen_rules"),
                    reliever_hooks=_posted_reliever_hooks(request.POST),
                    **save_kwargs,
                )
            except plans.PlanError as error:
                errors = error.errors
            else:
                for warning in warnings:
                    messages.warning(request, warning)
                messages.success(request, "Saved the bullpen.")
                return redirect(_bullpen_url(team, half, season))

    if request.method == "POST" and not depth_views.is_spot_post(request):
        shown_hooks = _posted_reliever_hooks(request.POST) or {}
    else:
        shown_hooks = (plan.reliever_hooks or {}) if plan.pk else {}
    if request.method == "POST" and not depth_views.is_spot_post(request) and "starter_mirp" in request.POST:
        posted_mirp = _posted_ids(request.POST, "starter_mirp")
        starter_mirp_id = posted_mirp[0] if len(posted_mirp) == 1 else None
    else:
        starter_mirp_id = plan.starter_mirp_id if plan.pk else None
    context = _bullpen_context(
        request, team, half, season, state, errors, rotation_ids, spot_errors, shown_hooks, starter_mirp_id,
    )
    return render(request, "team_bullpen.html", context, status=400 if errors or spot_errors else 200)


@never_cache
def team_plan_computer(request, abbreviation, half, season=None):
    """Bullpen usage, the four rates, and filling the lineup cards."""
    team = _team_and_half(abbreviation, half)
    bounced = bounce(
        request,
        "teams",
        team.abbreviation.lower(),
        "plan",
        half,
        season=season,
        tail=("computer",),
    )
    if bounced:
        return bounced
    season = int(season)
    plan = plans.find_plan(team, season, half) or models.HalfPlan(team=team, season=season, half=half)
    state = _manager_from_plan(plan)

    errors = []
    if request.method == "POST":
        if not plans.can_edit(request.user, team):
            return HttpResponseForbidden("Only this team's owner and the commissioner can set the computer manager.")
        if request.POST.get("fill_lineups"):
            try:
                lineup_fill.fill(plan, request.POST.get("lineup_strategy"))
            except plans.PlanError as error:
                errors = error.errors
            else:
                messages.success(request, "Filled the lineups.")
                return redirect(_computer_url(team, half, season))
        else:
            state = _manager_from_post(request.POST)
            if state["bullpen_logic"] == models.HalfPlan.ADVANCED_PEN:
                rules, rule_errors = computer_manager.rules_from_post(request.POST)
                state["bullpen_rules"] = rules or {}
                errors.extend(rule_errors)
            if not errors:
                try:
                    plans.save_manager(
                        plan,
                        bullpen_logic=state["bullpen_logic"],
                        bullpen_rules=state.get("bullpen_rules"),
                        pinch_rate=state["pinch_rate"],
                        defense_rate=state["defense_rate"],
                        steal_rate=state["steal_rate"],
                        extra_base_rate=state["extra_base_rate"],
                        hold_runner=state["hold_runner"],
                    )
                except plans.PlanError as error:
                    errors = error.errors
                else:
                    messages.success(request, "Saved the computer manager.")
                    return redirect(_computer_url(team, half, season))

    context = _common(request, team, half, season)
    labels = dict(models.HalfPlan.BULLPEN_LOGIC_CHOICES)
    logic = state["bullpen_logic"] or models.HalfPlan.TRADITIONAL_PEN
    if state.get("adv_values"):
        adv_values = state["adv_values"]
    else:
        adv_values = computer_manager.form_values(
            computer_manager.rules_for_display(logic, state.get("bullpen_rules"))
        )
    rates = {
        "pinch_rate": _tendency_fields("pinch_rate", state.get("pinch_rate")),
        "defense_rate": _tendency_fields("defense_rate", state.get("defense_rate")),
        "steal_rate": _tendency_fields("steal_rate", state.get("steal_rate")),
        "extra_base_rate": _tendency_fields("extra_base_rate", state.get("extra_base_rate")),
    }
    context.update(
        {
            "errors": errors,
            "bullpen_logic": logic,
            "bullpen_logic_label": labels.get(logic, logic),
            "bullpen_logic_note": computer_manager.describe_bullpen_logic(logic, state.get("bullpen_rules")),
            "bullpen_logics": [
                {
                    "value": value,
                    "label": label,
                    "note": computer_manager.describe_bullpen_logic(value),
                    "rules_json": computer_manager.shortcut_rules_json(value),
                    "checked": value == logic,
                }
                for value, label in models.HalfPlan.BULLPEN_LOGIC_CHOICES
            ],
            "adv_fields": computer_manager.adv_fields(adv_values),
            "lineup_strategies": [
                {"value": value, "label": label, "note": note}
                for value, label, note in lineup_fill.STRATEGIES
            ],
            "rates": [
                {"name": name, "legend": legend, **rates[name]}
                for name, legend in (
                    ("pinch_rate", "Pinch-hitting"),
                    ("defense_rate", "Defensive substitutions"),
                    ("steal_rate", "Steals"),
                    ("extra_base_rate", "Taking extra bases"),
                )
            ],
            "hold": {"name": "hold_runner", "legend": "Holding runners on first", **_hold_fields(state.get("hold_runner"))},
        }
    )
    return render(request, "team_computer.html", context, status=400 if errors else 200)


@never_cache
def team_plan_designation(request, abbreviation, half, season=None):
    """Name one pitcher starter or reliever for this season's usage."""
    team = _team_and_half(abbreviation, half)
    bounced = bounce(
        request,
        "teams",
        team.abbreviation.lower(),
        "plan",
        half,
        season=season,
        tail=("designation",),
    )
    if bounced:
        return bounced
    season = int(season)
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])
    if not plans.can_edit(request.user, team):
        return HttpResponseForbidden(
            "Only this team's owner and the commissioner can set a pitcher's designation."
        )
    if not plans.is_open(half):
        return HttpResponse(
            plans.closed_message(half), status=400, content_type="text/plain"
        )
    designation = request.POST.get("designation")
    if designation not in usage.DESIGNATIONS:
        return HttpResponseBadRequest("Designation must be rotation or bullpen.")
    player_id = _int_or_none(request.POST.get("player"))
    roster = _roster(team, season, half)
    player = next((candidate for candidate in roster["pitchers"] if candidate.id == player_id), None)
    if player is None:
        return HttpResponseBadRequest("That pitcher is not on this half's roster.")
    usage.set_swingman_designation(player, season, designation)
    if request.headers.get("x-requested-with") == "fetch":
        return HttpResponse(status=204)
    return redirect(_rotation_url(team, half, season))


@never_cache
def team_plan_day(request, abbreviation, half, day, season=None):
    team = _team_and_half(abbreviation, half)
    bounced = bounce(
        request,
        "teams",
        team.abbreviation.lower(),
        "plan",
        half,
        season=season,
        tail=("day", day),
    )
    if bounced:
        return bounced
    season = int(season)
    if not plans.can_edit(request.user, team):
        return HttpResponseForbidden("Only this team's owner and the commissioner can edit its plan.")
    # An owner can open a day before the cards are filed. The plan is the place that day is stored.
    plan = plans.plan_for(team, season, half)
    row = next((item for item in plans.plan_rows(plan) if item["day"] == day), None)
    if row is None:
        raise Http404(f"Day {day} is not in half {half}.")

    errors = []
    side = row["side"]
    starter_id = side["starter"].id if side["starter_manual"] else None
    override = side["lineup_manual"]
    lineup_rows = _lineup_rows(side["lineup_stored"])
    if request.method == "POST":
        starter_id = _int_or_none(request.POST.get("starter"))
        override = bool(request.POST.get("override_lineup"))
        lineup_rows = _posted_lineup_rows(request.POST, "day")
        players = models.Player.objects.in_bulk(
            {player_id for _, player_id, _ in lineup_rows if player_id is not None}
            | ({starter_id} if starter_id else set())
        )
        starter = players.get(starter_id)
        if starter_id and starter is None:
            errors.append("That starter is not a player.")
        parse_errors = []
        posted = _entries(lineup_rows, players, parse_errors, f"Day {day} lineup")
        lineup = _day_lineup(override, side["lineup_manual"], posted, side["lineup_stored"])
        if lineup is not None:
            override = True
            errors.extend(parse_errors)
        if not errors:
            try:
                warnings = plans.save_day(plan, day, starter=starter, lineup=lineup)
            except plans.PlanError as error:
                errors = error.errors
            else:
                for warning in warnings:
                    messages.warning(request, warning)
                messages.success(request, f"Saved day {day}.")
                # The day number comes from the URL. Only a local path is a safe redirect.
                target = f"{_schedule_url(team, season)}#day-{int(day)}"
                if url_has_allowed_host_and_scheme(target, allowed_hosts=None):
                    return redirect(target)
                return redirect(_schedule_url(team, season))

    context = _common(request, team, half, season)
    roster = _roster(team, season, half, row["game"])
    pitcher_cards = _built_cards(roster["pitchers"], season, "p")
    hitter_cards = _built_cards(roster["hitters"], season, "h")
    context.update(roster)
    context.update(
        {
            "row": row,
            "side": side,
            "errors": errors,
            "pitcher_cards": list(pitcher_cards.values()),
            "hitter_cards": list(hitter_cards.values()),
            "starter_id": starter_id or "",
            "starter_card": pitcher_cards.get(starter_id),
            "override": override,
            "lineup_rows": _slots(lineup_rows, hitter_cards, season, "h"),
            "editable": True,
            "plan_url": _plan_url(team, half, season),
        }
    )
    return render(request, "team_plan_day.html", context, status=400 if errors else 200)
