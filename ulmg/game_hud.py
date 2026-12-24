# ABOUTME: What the game HUD shows: the scoreboard, the opposing batting order, the batter and pitcher cards with a platoon edge, the calls, the last plays and the substitution panel.
# ABOUTME: Every number comes from the game's log, its cards and the usage ledger; the pinch-hit odds come from the engine's /matchup.

import copy

from ulmg import cards, computer_manager, engine_client, game_field, park as home_park, usage

# ulmg.sim_game builds the page from this module, so functions here import it where they use it.

# Outcomes of the engine's matchup in which the batter reaches base.
REACH_KEYS = ("bb", "hbp", "single", "double", "triple", "hr")
ODDS_GOOD = REACH_KEYS
HANDS = {"R": "right", "L": "left", "S": "both"}
ROLE_NAMES = {
    computer_manager.CLOSER: "Closer",
    computer_manager.SIRP: "Single-inning",
    computer_manager.MIRP: "Multi-inning",
    computer_manager.OTHER: "Other arm",
}
RECENT_PLAYS = 4
TABS = (("ph", "Pinch hit"), ("pr", "Pinch run"), ("pit", "New pitcher"), ("def", "Defense"))


def three(value):
    """A rate the baseball way: .262, 1.000, or a dash when there is none."""
    if value is None:
        return "—"
    text = f"{float(value):.3f}"
    return text[1:] if text.startswith("0.") else text


def percent(value, places=0):
    if value is None:
        return "—"
    return f"{float(value) * 100:.{places}f}%"


def tenths(value):
    return "—" if value is None else f"{float(value):.1f}"


def letter(value):
    """A bunt or hit-and-run grade, or a dash when the card has none."""
    return "—" if not value else value


def _wrc_label(card):
    """The card's wRC+ as a whole number, or a dash when the card has none."""
    value = getattr(card, "wrc_plus", None) if card is not None else None
    if value is None:
        return "—"
    try:
        return str(int(round(float(value))))
    except (TypeError, ValueError):
        return "—"


def ordinal(n):
    if 10 <= n % 100 <= 20:
        return f"{n}th"
    return f"{n}{ {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th') }"


def split_rates(card, throws):
    """The hitter's card rates against a pitcher's hand, or his overall card."""
    split = {"L": card.hitter_rates_vs_lhp, "R": card.hitter_rates_vs_rhp}.get(throws)
    return split or card.hitter_rates


def slash(line):
    if not line:
        return {"avg": "—", "obp": "—", "slg": "—", "hr": "—"}
    return {
        "avg": three(line.get("avg")),
        "obp": three(line.get("obp")),
        "slg": three(line.get("slg")),
        "hr": tenths(None if line.get("hr_pct") is None else line["hr_pct"] * 100),
    }


def slash_text(line):
    return f"{line['avg']}/{line['obp']}/{line['slg']}"


def hitter_line(card, throws):
    if card is None or not card.hitter_rates:
        return slash(None)
    return slash(card._hitter_line_from(split_rates(card, throws)))


def _ops(line):
    if not line or line.get("obp") is None or line.get("slg") is None:
        return None
    return line["obp"] + line["slg"]


def _points(split_value, overall_value):
    if split_value is None or overall_value is None:
        return None
    return round((split_value - overall_value) * 1000)


def edge_text(points):
    """A signed point total. A negative number uses a minus sign, not a hyphen."""
    if points is None:
        return None
    if points > 0:
        return f"+{points}"
    if points < 0:
        return f"−{abs(points)}"
    return "0"


def edge_tone(points, *, higher_is_better):
    """good when the number favors the player on the card, bad when it favors the other one."""
    if not points:
        return "even"
    better = points > 0 if higher_is_better else points < 0
    return "good" if better else "bad"


def hitter_edge(card, throws):
    """
    OPS points versus this pitcher hand, measured against his overall line.
    None when the card has no split for that hand.
    """
    if card is None or throws not in ("L", "R") or not card.hitter_rates:
        return None
    rates = {"L": card.hitter_rates_vs_lhp, "R": card.hitter_rates_vs_rhp}.get(throws)
    if not rates:
        return None
    return _points(_ops(card._hitter_line_from(rates)), _ops(card._hitter_line_from(card.hitter_rates)))


def pitcher_edge(card, bats):
    """
    OBP points allowed versus this batter hand, measured against his overall line.
    Negative means he allows less to that hand. None when the card has no split for it.
    """
    if card is None or bats not in ("L", "R") or not card.pitcher_rates:
        return None
    rates = {"L": card.pitcher_rates_vs_lhh, "R": card.pitcher_rates_vs_rhh}.get(bats)
    if not rates:
        return None
    split = card._pitcher_line_from(rates)
    overall = card._pitcher_line_from(card.pitcher_rates)
    if not split or not overall:
        return None
    return _points(split.get("obp"), overall.get("obp"))


def _edge(points, label, *, higher_is_better):
    if points is None:
        return None
    return {"label": label, "text": edge_text(points), "tone": edge_tone(points, higher_is_better=higher_is_better)}


# The scoreboard


def scoreboard(play, box, teams):
    """The line score with the inning being played lit, R/H/E, the inning with its arrow, and the outs."""
    from ulmg import sim_game

    state = play.state
    inning, half = state["inning"], state["half"]
    batting = sim_game.batting_side(state)
    header = [{"number": n, "now": n == inning, "early": n < inning} for n in box.innings]
    rows = []
    for side in sim_game.SIDES:
        cells = []
        for n, value in zip(box.innings, box.line.get(side, [])):
            unplayed = value in ("-", "X")
            cells.append(
                {
                    "value": "·" if value == "-" else value,
                    "now": n == inning,
                    "dim": unplayed,
                    "early": n < inning,
                    "inning": n,
                }
            )
        totals = box.totals.get(side, {"r": 0, "h": 0, "e": 0})
        rows.append({"side": side, "team": teams[side], "cells": cells, "batting": side == batting, **totals})
    outs = state["outs"]
    arrow = "▲" if half == "top" else "▼"
    return {
        "header": header,
        "rows": rows,
        "inning": f"{arrow} {'Top' if half == 'top' else 'Bottom'} {ordinal(inning)}",
        "short": f"{'Top' if half == 'top' else 'Bot'} {inning}",
        "outs": outs,
        "outs_text": f"{outs} out{'' if outs == 1 else 's'}",
        "lights": [n <= outs for n in (1, 2, 3)],
    }


def pitching_coach_line(play, user, need):
    """What the pitching coach says when a human must pull his pitcher, or when the man on the mound is at his fatigue line."""
    from ulmg import pitching_coach, sim_game

    if (
        need is not None
        and need.kind == sim_game.PITCHER_NEED
        and need.player is not None
        and play.fold.holds(user, need.side)
    ):
        return pitching_coach.saying(play.game.id, need.player.id, need.reason)
    state = play.state
    if state is None:
        return None
    side = sim_game.fielding_side(state)
    if not play.fold.holds(user, side):
        return None
    pitcher_id = sim_game.current_pitcher_id(state)
    if not pitcher_id:
        return None
    fatigue = (state[side].get("fatigue") or {}).get(str(pitcher_id)) or {}
    if not sim_game.pitcher_is_spent(fatigue):
        return None
    return pitching_coach.FATIGUE_WARNING


# The cards


def _batting_today(box, side, player):
    line = next((line for line in box.batting.get(side, []) if line.player.id == player.id), None)
    if line is None or line.pa == 0:
        return "first time up today"
    parts = [f"{line.h}-for-{line.ab}"]
    for count, label in ((line.hr, "HR"), (line.bb, "BB"), (line.rbi, "RBI")):
        if count:
            parts.append(label if count == 1 else f"{count} {label}")
    return "today " + ", ".join(parts)


def _pitching_today(box, side, player):
    line = next((line for line in box.pitching.get(side, []) if line.player.id == player.id), None)
    if line is None or line.bf == 0:
        return "first batter today"
    return f"{line.ip} IP, {line.r} R, {line.so} K today"


def _odds(odds):
    """The plate-appearance probabilities, ready for the bar list. Empty when this card is not the one that shows them."""
    return [
        {"label": label, "pct": pct, "bar": min(100, pct * 2), "good": key in ODDS_GOOD}
        for key, label, pct in odds or []
    ]


def batter_card(play, box, teams, odds=None):
    """The man at bat: slot, position, hands, today's line, both platoon lines, speed, steals, PA left, and who follows."""
    from ulmg import sim_game

    state = play.state
    side = sim_game.batting_side(state)
    club = state[side]
    index = club["batter_index"]
    entry = club["lineup"][index]
    player = play.player(entry["id"])
    card = play.card(player)
    pitcher_id = sim_game.current_pitcher_id(state)
    throws = play.player(pitcher_id).throws if pitcher_id else None
    splits = []
    for hand, label in (("R", "vs RHP"), ("L", "vs LHP")):
        splits.append({"label": label, "hot": hand == throws, **hitter_line(card, hand)})
    summary = usage.usage_summary(player, play.season, reads=play.usage)
    left = summary["plate_appearances_left"]
    due = []
    for step, label in ((1, "On deck"), (2, "In the hole")):
        nxt = club["lineup"][(index + step) % len(club["lineup"])]
        nxt_player = play.player(nxt["id"])
        due.append(
            {
                "label": label,
                "player": nxt_player,
                "position": nxt["position"],
                "avg": hitter_line(play.card(nxt_player), throws)["avg"],
            }
        )
    return {
        "side": side,
        "team": teams[side],
        "slot": ordinal(index + 1),
        "player": player,
        "position": entry["position"],
        "bats": HANDS.get(player.bats, "?"),
        "today": _batting_today(box, side, player),
        "splits": splits,
        "edge": _edge(hitter_edge(card, throws), f"vs {throws}HP" if throws in ("L", "R") else "vs", higher_is_better=True),
        "speed": tenths(getattr(card, "spd", None)),
        "steals": percent(getattr(card, "steal_success", None)),
        "bunt": letter(card.bunt_grade() if card is not None else None),
        "hit_and_run": letter(card.hit_and_run_grade() if card is not None else None),
        "pa_left": "unlimited" if left is None else left,
        "due": due,
        "odds": _odds(odds),
    }


def batting_order(play, user, teams):
    """
    The lineup a manager plans his pen against, all nine of them.

    One seat shows the other club. Both seats, or none, show the club at
    bat. Now is the man at bat; Due up is who leads off when that club is
    in the field. Each row is the slot, the last name, the batting hand
    and his card's wRC+.
    """
    from ulmg import sim_game

    state, fold = play.state, play.fold
    held = fold.user_sides(user)
    if len(held) == 1:
        side, opponent = sim_game.other_side(held[0]), True
    else:
        side, opponent = sim_game.batting_side(state), False
    batting = side == sim_game.batting_side(state)
    club = state[side]
    index = club["batter_index"]
    size = len(club["lineup"]) or 1
    pitcher_id = state[sim_game.other_side(side)].get("pitcher_slot")
    throws = play.player(pitcher_id).throws if pitcher_id else None
    rows = []
    for slot, entry in enumerate(club["lineup"]):
        player = play.player(entry["id"])
        step = (slot - index) % size
        if step == 0 and batting:
            mark, tone = "Now", "now"
        elif step == 0:
            mark, tone = "Due up", "due"
        elif step == 1:
            mark, tone = "On deck", "deck"
        elif step == 2:
            mark, tone = "In the hole", "hole"
        else:
            mark, tone = "", ""
        rows.append(
            {
                "order": slot + 1,
                "player": player,
                "last": game_field.last_name(player),
                "position": entry["position"],
                "bats": player.bats if player.bats in ("L", "R", "S") else "—",
                "wrc": _wrc_label(play.card(player)),
                "mark": mark,
                "tone": tone,
            }
        )
    return {
        "side": side,
        "team": teams[side],
        "opponent": opponent,
        "batting": batting,
        "hand": {"R": "RHP", "L": "LHP"}.get(throws, "—"),
        "rows": rows,
    }


def pitcher_card(play, box, teams, odds):
    """The man on the mound: role, arm, today's line, batters faced against his fatigue line, and the odds."""
    from ulmg import sim_game

    state = play.state
    side = sim_game.fielding_side(state)
    pitcher_id = sim_game.current_pitcher_id(state)
    if not pitcher_id:
        return None
    player = play.player(pitcher_id)
    batter = play.player(sim_game.current_batter_id(state))
    bats = batter.bats if batter is not None else None
    card = play.card(player)
    starter = play.is_starter(side, player)
    fatigue = (state[side].get("fatigue") or {}).get(str(pitcher_id)) or {}
    batters = fatigue.get("batters") or 0
    effort = fatigue.get("effort") or 0
    ceiling = fatigue.get("ceiling") or 0
    share = float(effort) / float(ceiling) if ceiling else 0.0
    return {
        "side": side,
        "team": teams[side],
        "player": player,
        "role": "Starter" if starter else ROLE_NAMES[play.group_of(side, player)],
        "throws": HANDS.get(player.throws, "?"),
        "edge": _edge(
            pitcher_edge(card, bats),
            f"vs {bats}HH" if bats in ("L", "R") else "vs",
            higher_is_better=False,
        ),
        "today": _pitching_today(box, side, player),
        "batters": batters,
        "ceiling": round(float(ceiling)),
        "gassed": sim_game.pitcher_is_spent(fatigue),
        "meter": max(0, min(100, round(share * 100))),
        "tone": "hot" if share > 0.9 else "warm" if share > 0.7 else "ok",
        "odds": _odds(odds),
    }


# The calls


def controls(play, user, need, can_step, teams):
    """The Play button and both sides' calls, each with whether it can be used now and, if not, why."""
    from ulmg import sim_game

    state, fold = play.state, play.fold
    batting, fielding = sim_game.batting_side(state), sim_game.fielding_side(state)
    bases = state["bases"]
    batter = play.player(sim_game.current_batter_id(state))
    steal_ok = any(bases.get(base) for base in sim_game.BASES)
    on_base = any(bases.get(base) for base in sim_game.BASES)
    first_pitch = fold.first_pitch
    blocked = None
    if fold.final:
        blocked = "The game is over."
    elif fold.pause is not None:
        blocked = f"The game is paused. {fold.pause['reason']}"
    elif need is not None:
        blocked = need.reason
    elif sim_game.lineup_pending(fold, user):
        blocked = sim_game.PROCEED
    waiting = sim_game.pending_second_steal(play) is not None

    def button(label, key=None, call=None, tab=None, ok=True, live=False):
        return {"label": label, "key": key, "call": call, "tab": tab, "enabled": ok, "live": live and ok}

    offense_mine = fold.holds(user, batting)
    defense_mine = fold.holds(user, fielding)
    sub_ok = first_pitch and fold.pause is None and not fold.final
    offense = [
        button("Bunt", "B", call="bunt", ok=offense_mine and can_step),
        button("Steal", "S", call="steal", ok=offense_mine and can_step and steal_ok, live=steal_ok),
        button("Hit & run", "H", call="hit_and_run", ok=offense_mine and can_step and bool(bases.get("first")), live=bool(bases.get("first"))),
        button("Pinch hit", tab="ph", ok=offense_mine and sub_ok and need is None),
        button("Pinch run", tab="pr", ok=offense_mine and sub_ok and need is None and on_base),
    ]
    pitcher_need = need is not None and need.kind == sim_game.PITCHER_NEED and need.side == fielding
    position_need = need is not None and need.kind == sim_game.POSITION_NEED and need.side == fielding
    defense = [
        button("Intentional walk", "I", call="intentional_walk", ok=defense_mine and can_step),
        button("Pitch around", "P", call=sim_game.PITCH_AROUND, ok=defense_mine and can_step),
        button("New pitcher", tab="pit", ok=defense_mine and not fold.final and fold.pause is None and (first_pitch and need is None or pitcher_need)),
        button("Defensive sub", tab="def", ok=defense_mine and sub_ok and (need is None or position_need)),
    ]

    def reasons(mine, specific):
        # A side the computer holds is greyed out. It does not need a sentence.
        if not mine:
            return []
        if blocked:
            return [blocked]
        return specific

    offense_why = []
    if not first_pitch:
        offense_why.append("Pinch hitters and runners can go in after the first pitch; change the lineup below until then.")
    if not steal_ok:
        offense_why.append("Steal needs a runner on base.")
    if not bases.get("first"):
        offense_why.append("Hit & run needs a runner on first.")
    if first_pitch and not on_base:
        offense_why.append("Pinch run needs a runner on base.")
    defense_why = []
    if not first_pitch:
        defense_why.append("Pitching changes and defensive subs open after the first pitch.")

    # The batting manager can swing after the steal. The fielding manager cannot bat for him.
    play_enabled = can_step and not (waiting and not offense_mine)
    if play_enabled:
        play_why = None
    elif waiting and defense_mine:
        play_why = sim_game.SECOND_STEAL_THEIRS
    elif blocked:
        play_why = blocked
    else:
        play_why = "You don't hold a seat in this game."
    return {
        "hold": hold_panel(play, defense_mine and can_step),
        "play": {"enabled": play_enabled, "sub": f"{game_field.last_name(batter)} swings away", "why": play_why},
        "offense": {"team": teams[batting], "mine": offense_mine, "buttons": offense, "why": " ".join(reasons(offense_mine, offense_why))},
        "defense": {"team": teams[fielding], "mine": defense_mine, "buttons": defense, "why": " ".join(reasons(defense_mine, defense_why))},
    }


def hold_panel(play, mine):
    """
    How first base plays the runner there, for both managers to read, and
    the three holds the fielding manager can pick from when the call is his.
    None with nobody on first or with second taken.
    """
    from ulmg import sim_game

    current = sim_game.current_hold(play)
    runner = current["runner"]
    if runner is None:
        return None
    sentence = {
        cards.HOLD: f"First base is holding {runner.name} on.",
        cards.HOLD_TIGHT: f"First base is holding {runner.name} tight.",
        cards.PLAY_BEHIND: f"First base is playing behind {runner.name}.",
    }[current["hold"]]
    return {
        "text": sentence,
        "mine": mine,
        "choices": [
            {"value": value, "label": label, "current": value == current["hold"]}
            for value, label in sim_game.HOLD_LABELS.items()
        ],
    }


def confirmation(play, user, call):
    """
    The question asked before a strategic call is sent.

    None when this manager cannot make that call right now. A steal lists every
    occupied base, the rate that runner draws, and a box for each destination.
    A bunt or a hit-and-run names the batter's grade, or says the card has none.
    """
    from ulmg import sim_game

    if not call or call not in sim_game.CALL_LABELS:
        return None
    state, fold = play.state, play.fold
    if state is None or fold.final or fold.pause is not None or play.need() is not None:
        return None
    batting, fielding = sim_game.batting_side(state), sim_game.fielding_side(state)
    if call in sim_game.OFFENSE_CALLS:
        if not fold.holds(user, batting):
            return None
    elif not fold.holds(user, fielding):
        return None
    if not fold.user_sides(user):
        return None
    bases = state["bases"]
    batter = play.player(sim_game.current_batter_id(state))
    if call == "steal":
        return _steal_modal(play, bases)
    if call == "hit_and_run" and not bases.get("first"):
        return None
    if call == "hit_and_run":
        going = play.player(bases["first"])
        phrase = _grade_phrase(_play_grade(play, batter, "hit_and_run"), "hit-and-run man")
        if phrase:
            text = f"{batter.name} is {phrase}, and {going.name} goes. Send it in?"
        else:
            text = f"{batter.name} hits and runs, and {going.name} goes. No hit-and-run grade on the card. Send it in?"
        return _confirm(call, text, "Send it in")
    if call == "bunt":
        phrase = _grade_phrase(_play_grade(play, batter, "bunt"), "bunter")
        if phrase:
            text = f"{batter.name} is {phrase}. Send it in?"
        else:
            text = f"{batter.name} bunts. No bunt grade on the card. Send it in?"
        return _confirm(call, text, "Send it in")
    if call == "intentional_walk":
        return _confirm(call, f"Walk {batter.name} intentionally?", "Walk him")
    return _confirm(call, f"Pitch around {batter.name}?", "Pitch around")


def second_steal_prompt(play, user):
    """The one question after a stolen second: send him to third, or hold him. The chance is the whole try, pickoff included."""
    from ulmg import sim_game

    if sim_game.pending_second_steal(play) is None:
        return None
    state, fold = play.state, play.fold
    if not fold.holds(user, sim_game.batting_side(state)):
        return None
    runner_id = state["bases"].get("second")
    if not runner_id:
        return None
    player = play.player(runner_id)
    text, detail = _steal_lines(play, player, cards.THIRD)
    return {
        "call": sim_game.STEAL_THIRD,
        "label": "Steal",
        "text": f"{player.name} stole second. {text} Send him?",
        "detail": detail,
        "yes": "Send him",
        "no": sim_game.HOLD_RUNNER,
        "no_label": "Hold him",
    }


def _confirm(call, text, yes):
    from ulmg import sim_game

    return {"call": call, "label": sim_game.CALL_LABELS[call], "text": text, "yes": yes}


def _steal_modal(play, bases):
    """
    One line per runner. A lone runner is sent with the dialog's own button. With more than one,
    each runner whose next base is open has his own Send, and the dialog's button sends them all.
    A trail runner whose next base is taken goes only with the runners ahead of him.
    """
    from ulmg import sim_game

    rows = []
    if bases.get("first"):
        player = play.player(bases["first"])
        hold = sim_game.current_hold(play)["hold"]
        rows.append(_steal_row("second", not bases.get("second"), *_steal_lines(play, player, cards.SECOND, hold)))
    if bases.get("second"):
        player = play.player(bases["second"])
        rows.append(_steal_row("third", not bases.get("third"), *_steal_lines(play, player, cards.THIRD)))
    if bases.get("third"):
        player = play.player(bases["third"])
        rows.append(_steal_row("home", True, *_steal_lines(play, player, cards.HOME)))
    if not rows:
        return None
    if len(rows) == 1:
        rows[0]["alone"] = False
    return {
        "call": "steal",
        "label": sim_game.CALL_LABELS["steal"],
        "text": "",
        "yes": _SEND_ALL.get(len(rows), "Send him"),
        "sends": [row["to"] for row in rows],
        "rows": rows,
    }


# The dialog's button when it sends every runner on base.
_SEND_ALL = {2: "Send both", 3: "Send all three"}


def _steal_row(destination, alone, text, detail):
    """One runner's line. `alone` is True when he can be sent by himself: his next base is open."""
    return {"to": destination, "alone": alone, "text": text, "detail": detail}


def _play_grade(play, player, which):
    card = play.card(player) if player is not None else None
    if card is None:
        return None
    if which == "bunt":
        return card.bunt_grade()
    return card.hit_and_run_grade()


def _grade_phrase(grade, noun):
    """'an A bunter', or None when the card has no grade."""
    if not grade:
        return None
    article = "an" if grade == "A" else "a"
    return f"{article} {grade} {noun}"


# The base a runner going to each base starts from.
_ON_BASE = {cards.SECOND: "1B", cards.THIRD: "2B", cards.HOME: "3B"}
# The hold's part in the breakdown line, when first base is not playing the plain hold.
HOLD_PARTS = {cards.HOLD_TIGHT: "tight hold", cards.PLAY_BEHIND: "first base behind"}


def _steal_lines(play, player, to, hold=None):
    """
    The steal line and its breakdown. The line's chance is the whole try: the pickoff, then the
    draw the engine makes. It is set against the break-even for these bases and outs, from the
    engine's own run expectancy.
    """
    chance, detail = _steal_odds(play, player, to, hold)
    stakes = cards.steal_stakes(play.state["bases"], play.state["outs"], to)
    text = (
        f"{player.name} ({_ON_BASE[to]}): {percent(chance)} success \u2022 "
        f"break even: {percent(stakes.break_even)} with {_outs_words(play.state['outs'])}."
    )
    return text, detail


def _outs_words(outs):
    return {0: "nobody out", 1: "1 out"}.get(outs, f"{outs} outs")


def _steal_odds(play, player, to, hold=None):
    """
    (chance he makes it, breakdown line) for a steal toward `to`. Second and third are the card
    rate, moved by the catcher, by the batting club's running against MLB's line at that base,
    and at second by the hold. Home is the historical rate. A game opened before club rates
    shows the league rate it draws.
    """
    from ulmg import sim_game

    pickoff = cards.pickoff_on_steal(hold)
    if to == cards.HOME:
        drawn = cards.HOME_STEAL_SUCCESS_RATE
        return (1.0 - pickoff) * drawn, f"Steals of home {percent(drawn)} · picked off {percent(pickoff)}"
    card = play.card(player)
    rating = getattr(card, "steal_success", None) if card is not None else None
    catcher = sim_game.catcher_throwing(play)
    club = play.club_steal_rates(sim_game.batting_side(play.state))
    on_card = cards.STEAL_SUCCESS_RATE if rating is None else float(rating)
    with_catcher = cards.catcher_steal_success(rating, catcher)
    if club is None:
        drawn = cards.adjusted_steal_success(rating, catcher, play.season_attempt_rate())
    else:
        drawn = cards.base_steal_success(rating, catcher, to, club[to])
    held = cards.held_steal_success(drawn, hold)
    parts = [f"Card {percent(on_card)}"]
    for label, change in (
        ("catcher", with_catcher - on_card),
        ("running too often", drawn - with_catcher),
        (HOLD_PARTS.get(hold), held - drawn),
    ):
        points = round(change * 100)
        if label and points:
            parts.append(f"{label} {points:+d}".replace("-", "\u2212"))
    parts.append(f"picked off {percent(pickoff)}")
    return (1.0 - pickoff) * held, " · ".join(parts)


def recent_plays(events, plate_appearance):
    """The last plate appearances, newest first, with the half inning each came in."""
    plays = []
    for event in reversed(events):
        if event.kind != plate_appearance or not event.text:
            continue
        before = event.payload.get("before") or {}
        half = "Top" if before.get("half") == "top" else "Bot"
        count, text = game_field.split_log_text(event.text)
        when = f"{half} {before.get('inning', '')}" + (f" · {count}" if count else "")
        plays.append({"when": when, "text": text})
        if len(plays) == RECENT_PLAYS:
            break
    return plays


# The field


def park_corner(team):
    """The park's name and the scores the sim plays there, with its surface, roof and tall walls."""
    venue = home_park.home_venue(team)
    rules = home_park.rules(venue)
    run = _index(venue, "park_factor") or _index(venue, "pf_runs") or 100
    facts = [f"HR {_index(venue, 'pf_hr') or run}", f"2B {_index(venue, 'pf_2b') or run}", rules["surface"]]
    if rules["roof"] != "open":
        facts.append(rules["roof"])
    return {
        "name": venue.name if venue is not None else "Generic park",
        "facts": " · ".join(str(fact) for fact in facts),
        "ground_rules": rules["ground_rules"],
        "rules": rules,
    }


def _index(venue, attr):
    value = getattr(venue, attr, None) if venue is not None else None
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return None
    return value


def field(play, teams):
    from ulmg import sim_game

    state = play.state
    fielding = sim_game.fielding_side(state)
    corner = park_corner(sim_game.team_for(play.game, sim_game.HOME))
    defense = game_field.fielders(play, state, fielding, game_field.fence_points(corner["rules"]))
    on_base = game_field.runners(play, state["bases"])
    home, away = (game_field.club_look(teams.get(side)) for side in (sim_game.HOME, sim_game.AWAY))
    return {
        "park": corner,
        "drawing": game_field.park_drawing(corner["rules"], home=home, away=away),
        "fielders": defense,
        "runners": on_base,
        "text": game_field.describe(teams[fielding], defense, on_base),
    }


def during_plate_appearance(play, event, teams, user):
    """
    The field, the batter and the pitcher as they were while this plate
    appearance was being played, before the log settled into the next one.

    The page draws the end state. The script shows this until the ball and
    the runners have finished.
    """
    from ulmg import box_score, sim_game

    state = _state_during(play, event)
    previous = play.state
    play.state = state
    try:
        prior = [logged for logged in play.events if logged.sequence < event.sequence]
        # The line score takes its inning from the log. The held board uses this plate appearance's inning.
        saved_log_state = play.log.state
        play.log.state = state
        try:
            box = box_score.box_score(play.log, prior, season=False)
        finally:
            play.log.state = saved_log_state
        fielding = sim_game.fielding_side(state)
        corner = park_corner(sim_game.team_for(play.game, sim_game.HOME))
        batter = batter_card(play, box, teams)
        return {
            "batter": batter,
            "pitcher": pitcher_card(play, box, teams, []),
            "fielders": game_field.fielders(play, state, fielding, game_field.fence_points(corner["rules"])),
            "fielding_team": teams[fielding],
            "situation": _situation(state),
            "order": batting_order(play, user, teams),
            "scoreboard": scoreboard(play, box, teams),
            "play_sub": f"{game_field.last_name(batter['player'])} swings away",
        }
    finally:
        play.state = previous


def _situation(state):
    """The inning label and the out lights for a state, in the scoreboard's words."""
    half = state["half"]
    outs = state["outs"]
    arrow = "▲" if half == "top" else "▼"
    name = "Top" if half == "top" else "Bottom"
    return {
        "inning": f"{arrow} {name} {ordinal(state['inning'])}",
        "outs": outs,
        "outs_text": f"{outs} out{'' if outs == 1 else 's'}",
    }


def _state_during(play, event):
    """
    The engine state with the roster and the situation of this plate appearance.

    Later substitutions and pitching changes are undone. A position change
    records only the new positions, so it stays.
    """
    from ulmg import sim_game

    state = copy.deepcopy(play.state)
    for change in reversed([logged for logged in play.events if logged.sequence > event.sequence]):
        _undo_roster_change(play, state, change)
    before = event.payload.get("before") or {}
    for key in ("inning", "half", "outs", "score"):
        if key in before:
            state[key] = copy.deepcopy(before[key])
    if "bases" in before:
        state["bases"] = {base: None if runner is None else str(runner) for base, runner in before["bases"].items()}
    batting = event.payload.get("batting")
    batter = event.payload.get("batter")
    if batting and batter is not None:
        wanted = str(batter)
        for index, entry in enumerate(state[batting]["lineup"]):
            if str(entry["id"]) == wanted:
                state[batting]["batter_index"] = index
                break
    pitcher = event.payload.get("pitcher")
    if batting and pitcher is not None:
        state[sim_game.other_side(batting)]["pitcher_slot"] = str(pitcher)
    return state


def _undo_roster_change(play, state, event):
    payload = event.payload or {}
    if event.kind == "substitution":
        entry = state[event.side]["lineup"][payload["index"]]
        _restore_lineup_player(play, entry, payload["replaced"], payload["position"])
    elif event.kind == "pitching_change":
        replaced = payload.get("replaced")
        state[event.side]["pitcher_slot"] = None if replaced is None else str(replaced)


def _restore_lineup_player(play, entry, player_id, position):
    player = play.player(player_id)
    card = play.card(player)
    defense = card.sim_defense_rating(position) if card is not None and position != "DH" else None
    entry["id"] = str(player.id)
    entry["name"] = player.name
    entry["position"] = position
    entry["defense"] = defense or {"rating": 0.0, "measured_at": position}


# The substitution panel


def reach_chance(play, player=None):
    """
    The engine's chance that this plate appearance reaches base, from /matchup:
    with the current batter, or with `player` batting in his slot on his platoon rates.
    """
    from ulmg import sim_game

    state = play.state
    pitcher = play.player(sim_game.current_pitcher_id(state))
    if player is None:
        _, _, inputs = sim_game.plate_appearance_inputs(play, None)
        sent = sim_game.with_rates(state, inputs["hitter_rates"], inputs["pitcher_rates"])
    else:
        state = copy.deepcopy(state)
        club = state[sim_game.batting_side(state)]
        index = club["batter_index"]
        card = play.card(player)
        club["lineup"][index] = sim_game.batter_card(player, card, club["lineup"][index]["position"])
        rates = cards.plate_appearance_rates(card, play.card(pitcher), player.bats, pitcher.throws, play.platoon())
        sent = sim_game.with_rates(state, rates["hitter_rates"], rates["pitcher_rates"])
    probabilities = engine_client.matchup(sent)["probabilities"]
    return sum(probabilities[key] for key in REACH_KEYS)


def _positions(card, player):
    shown = [position for position, _ in card.defense_display()] if card is not None else []
    return "/".join(shown) or (player.position or "—")


def _pa_left(play, player):
    left = usage.usage_summary(player, play.season, reads=play.usage)["plate_appearances_left"]
    return "unlimited" if left is None else left


def _hitter_rows(play, options, throws):
    rows = []
    for option in options:
        player = option.player
        card = play.card(player)
        rows.append(
            {
                "player": player,
                "legal": option.legal,
                "problem": option.problem,
                "bats": player.bats or "?",
                "positions": _positions(card, player),
                "line": hitter_line(card, throws),
                "spd": getattr(card, "spd", None),
                "speed": tenths(getattr(card, "spd", None)),
                "steals": percent(getattr(card, "steal_success", None)),
                "pa_left": _pa_left(play, player),
                "glove": ", ".join(f"{p} {game_field.rating_label(r)}" for p, r in card.defense_display()) if card is not None else "—",
            }
        )
    return rows


def pinch_hit_tab(play, options, batter, side):
    """Bench hitters against this pitcher, each legal one with his chance to reach base here and the change from the batter."""
    from ulmg import sim_game

    state = play.state
    pitcher_id = sim_game.current_pitcher_id(state)
    pitcher = play.player(pitcher_id) if pitcher_id else None
    throws = pitcher.throws if pitcher else None
    rows = _hitter_rows(play, options, throws)
    current = hitter_line(play.card(batter), throws)
    base = reach_chance(play) if pitcher else None
    for row in rows:
        row["reach"] = None
        if row["legal"] and pitcher is not None:
            chance = reach_chance(play, row["player"])
            row["reach_value"] = chance
            row["reach"] = f"{round(chance * 100)}%"
            delta = round(chance * 100) - round(base * 100)
            row["delta"] = f"+{delta}" if delta > 0 else f"−{abs(delta)}" if delta < 0 else "±0"
            row["up"] = delta > 0
            row["down"] = delta < 0
            row["compare"] = (
                f"{batter.name} {slash_text(current)} → {row['player'].name} {slash_text(row['line'])}; "
                f"chance to reach base {round(base * 100)}% → {round(chance * 100)}%"
            )
    hand = {"R": "right-handers", "L": "left-handers"}.get(throws)
    return {
        "side": side,
        "batter": batter,
        "rows": rows,
        "base_reach": None if base is None else f"{round(base * 100)}%",
        "sub": (
            f"Facing {pitcher.name} ({throws}HP). Lines shown are against {hand}."
            if pitcher is not None and hand
            else "Lines shown are each hitter's overall card."
        ),
    }


def pinch_run_tab(play, options, side):
    from ulmg import sim_game

    state = play.state
    on_base = [
        {"base": base, "player": play.player(state["bases"][base])}
        for base in sim_game.BASES
        if state["bases"].get(base)
    ]
    for runner in on_base:
        runner["speed"] = tenths(getattr(play.card(runner["player"]), "spd", None))
    rows = _hitter_rows(play, options, None)
    rows.sort(key=lambda row: (not row["legal"], -(row["spd"] if row["spd"] is not None else -1)))
    for row in rows:
        if row["legal"] and on_base:
            first = on_base[0]
            row["compare"] = f"{row['player'].name} (speed {row['speed']}, steals {row['steals']}) runs for {first['player'].name} (speed {first['speed']})"
    return {"side": side, "runners": on_base, "rows": rows}


def pitcher_tab(play, options, side):
    """The pen: arm, role, xFIP, K%, BB%, OBP allowed by batter hand, rest, and innings he can still go."""
    from ulmg import sim_game

    stats = usage.card_stats_by_player([option.player for option in options], play.season)
    reads = play.usage.for_game(play.game)
    current_id = sim_game.current_pitcher_id(play.state)
    current = play.player(current_id) if current_id else None
    rows = []
    for option in options:
        player = option.player
        card = play.card(player)
        overall = card.pitcher_line() if card is not None else None
        vs_left = card._pitcher_line_from(card.pitcher_rates_vs_lhh or card.pitcher_rates) if card is not None else None
        vs_right = card._pitcher_line_from(card.pitcher_rates_vs_rhh or card.pitcher_rates) if card is not None else None
        check = usage.check_pitcher(player, play.game, starting=False, reads=play.usage)
        pitch = stats.get(player.id, ({}, {}))[1]
        xfip = pitch.get("xfip")
        outings = sorted(
            (a for a in reads.series_appearances(player, play.game) if a.started or a.batters_faced > 0),
            key=lambda a: a.game.game_number,
        )
        if outings:
            last = outings[-1]
            rest = f"pitched game {last.game.game_number} ({last.batters_faced} batters)"
        else:
            rest = "rested"
        role = ROLE_NAMES[play.group_of(side, player)]
        row = {
            "player": player,
            "legal": option.legal,
            "problem": option.problem,
            "throws": player.throws or "?",
            "role": role,
            "xfip": "—" if xfip in (None, "") else f"{float(xfip):.2f}",
            "k": percent(overall and overall["k_pct"]),
            "bb": percent(overall and overall["bb_pct"]),
            "obp_l": three(vs_left and vs_left["obp"]),
            "obp_r": three(vs_right and vs_right["obp"]),
            "rest": rest,
            "ip": usage.outs_to_innings(check.remaining.get("game_outs") or 0) if option.legal else "—",
        }
        if option.legal:
            replaces = f", replacing {current.name}" if current is not None else ""
            row["compare"] = f"{player.name} ({row['throws']}HP, {role.lower()}){replaces}; he can go {row['ip']} innings."
        rows.append(row)
    return {"side": side, "rows": rows}


def defense_tab(play, choices):
    """Positions and defensive replacements: the lineup at its slots with ratings, and the bench with his ratings."""
    defense = choices
    state = play.state
    lineup = state[defense["side"]]["lineup"]
    for row in defense["rows"]:
        rating = (lineup[row["slot"]].get("defense") or {}).get("rating")
        row["rating"] = None if row["position"] == "DH" else game_field.rating_label(game_field.rating_runs(rating))
        card = play.card(row["player"])
        row["glove"] = ", ".join(f"{p} {game_field.rating_label(r)}" for p, r in card.defense_display()) if card is not None else "—"
    defense["bench"] = _hitter_rows(play, defense["options"], None)
    for row in defense["bench"]:
        if row["legal"]:
            row["compare"] = f"{row['player'].name} goes in at the slot you pick. Ratings: {row['glove'] or 'none'}."
    return defense


def panel(play, user, need, choices, pitcher_options, teams):
    """The four tabs of the substitution panel, which one opens by itself for a forced change, and the forms behind them."""
    from ulmg import sim_game

    state, fold = play.state, play.fold
    batting, fielding = sim_game.batting_side(state), sim_game.fielding_side(state)
    tabs = {}
    opened = None
    batter = play.player(sim_game.current_batter_id(state))

    if need is not None and fold.holds(user, need.side) and need.kind == sim_game.BATTER_NEED:
        tabs["ph"] = {
            "action": "replace",
            "title": f"Replace {need.player.name}",
            "confirm": "Put him in",
            **pinch_hit_tab(play, play.options_for(need), need.player, need.side),
        }
        opened = "ph"
    elif "pinch" in choices:
        tabs["ph"] = {
            "action": "pinch_hit",
            "title": f"Pinch hit for {batter.name}",
            "confirm": "Send him up",
            **pinch_hit_tab(play, choices["pinch"]["pinch_options"], batter, batting),
        }
        if choices["pinch"]["runners"]:
            tabs["pr"] = {
                "action": "pinch_run",
                "title": "Pinch run",
                "confirm": "Put him on base",
                "sub": "Sorted by speed. Steal success is from each man's card.",
                **pinch_run_tab(play, choices["pinch"]["options"], batting),
            }
    if pitcher_options:
        pitcher_need = need is not None and need.kind == sim_game.PITCHER_NEED
        if pitcher_need or need is None:
            current_id = sim_game.current_pitcher_id(state)
            current = play.player(current_id) if current_id else None
            upcoming = [play.player(entry["id"]) for entry in _next_hitters(state)]
            tabs["pit"] = {
                "action": "pitcher",
                "title": "Bring in a new pitcher",
                "confirm": "Bring him in",
                "sub": "Next three hitters: "
                + ", ".join(f"{p.name} ({p.bats or '?'})" for p in upcoming)
                + (f". {current.name} has faced {_batters(state, fielding, current)} batters." if current else "."),
                **pitcher_tab(play, pitcher_options, fielding),
            }
            if pitcher_need and fold.holds(user, need.side):
                opened = "pit"
                tabs["pit"]["title"] = need.reason
                tabs["pit"]["coach"] = pitching_coach_line(play, user, need)
    if "defense" in choices:
        tabs["def"] = {
            "action": "defense",
            "title": "Defensive replacement",
            "confirm": "Put him in",
            "sub": "Ratings are slotted card runs, as the engine plays them. Below zero is below average.",
            **defense_tab(play, choices["defense"]),
        }
        if need is not None and need.kind == sim_game.POSITION_NEED and fold.holds(user, need.side):
            opened = "def"
            tabs["def"]["title"] = need.reason

    shown = []
    for key, label in TABS:
        tab = tabs.get(key)
        if tab is None:
            tab = {"title": label, "missing": _missing(key, play, user, need, teams)}
        tab["key"] = key
        tab["label"] = label
        shown.append(tab)
    return {"tabs": shown, "open": opened}


def _missing(key, play, user, need, teams):
    from ulmg import sim_game

    state, fold = play.state, play.fold
    side = sim_game.batting_side(state) if key in ("ph", "pr") else sim_game.fielding_side(state)
    if not fold.holds(user, side):
        return f"{teams[side].abbreviation} is the computer's side."
    if fold.pause is not None:
        return f"The game is paused. {fold.pause['reason']}"
    if not fold.first_pitch:
        return "Substitutions open after the first pitch. Until then, set the lineup below."
    if need is not None:
        return need.reason
    if key == "pr":
        return "Nobody is on base."
    return "Nothing to choose here now."


def _next_hitters(state):
    from ulmg import sim_game

    club = state[sim_game.batting_side(state)]
    index = club["batter_index"]
    return [club["lineup"][(index + step) % len(club["lineup"])] for step in range(3)]


def _batters(state, side, pitcher):
    return ((state[side].get("fatigue") or {}).get(str(pitcher.id)) or {}).get("batters") or 0
