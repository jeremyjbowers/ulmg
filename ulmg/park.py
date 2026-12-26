# ABOUTME: The club's home field: park scores for the sim, and the dimensions the game page draws the park from.
# ABOUTME: A missing score plays at 100. Dimensions come from data/parks/dimensions.json through load_park_dimensions.

"""Home field for one club.

The field is a Venue. Team.home_field is the park that club plays in. A venue
that still points at the team is used when the team has no home field.

Scores are the integer indexes on the venue, and 100 is an average park.
The sim reads singles (pf_1b), doubles (pf_2b), triples (pf_3b) and home runs
(pf_hr). An event with no index uses park_factor, then pf_runs, then 100.
Those event scores are how a game at Coors Field scores more runs than a game
at Tropicana Field. The runs index is not applied on top of the event scores.

Cards come out the other way. generate_cards divides each player's counts by the
half-weighted factors of his real MLB home park (neutral_factors, through
mlb_org_venues), so the sim applies the ULMG home park to a park-neutral card.

`rules` is what the game page draws the park from. Missing keys are filled
from DEFAULT_RULES, the generic park. load_park_dimensions writes them from
data/parks/dimensions.json, keyed by MLB venue id.

    distances_ft and wall_ft: lf_line, left_center, center, right_center, rf_line, in feet
    foul_ft: feet of foul ground outside each foul line, for a park with no traced foul ground
    foul_line_ft: foul ground traced from a stadium diagram, as {"third": [...], "first": [...]}.
        Each side is [feet down the line from home, feet of foul ground out from the line]
        pairs, from home (0) out to the pole. Empty means foul ground is foul_ft wide.
    backstop_ft: feet from home plate straight back to the backstop
    fence_ft: the wall traced from a stadium diagram, as [degrees, feet] pairs
        from the left-field line (-45) to the right-field line (45), in order.
        Empty means the wall is drawn from distances_ft alone. The file's fences
        are traced from Andrew Clem's stadium diagrams (andrewclem.com/Baseball)
        and scaled so they pass through the park's five distances.
    outfield_seating: seating behind the outfield wall, as [length_ft, depth_ft]
        pairs from the left-field line to the right-field line. Length is along
        the wall and depth is out from it, both read from the same diagrams.
        Empty means the page draws one bleacher depth behind the whole wall.
    surface: grass or turf
    roof: open, retractable, or dome
    ground_rules: short text

Venue.sprites is still a column, but nothing reads it.
"""

import copy
import json
from pathlib import Path

from ulmg import models

DISTANCE_KEYS = ("lf_line", "left_center", "center", "right_center", "rf_line")
SURFACES = ("grass", "turf")
ROOFS = ("open", "retractable", "dome")

# A traced fence runs between these angles, in degrees off the line to center (first base side positive).
FENCE_DEGREES = (-45, 45)

DIMENSION_FILE = Path(__file__).resolve().parent.parent / "data" / "parks" / "dimensions.json"

# The generic park: 330 down the lines, 380 in the alleys, 400 to center.
DEFAULT_RULES = {
    "distances_ft": {
        "lf_line": 330,
        "left_center": 380,
        "center": 400,
        "right_center": 380,
        "rf_line": 330,
    },
    "wall_ft": {
        "lf_line": 8,
        "left_center": 8,
        "center": 8,
        "right_center": 8,
        "rf_line": 8,
    },
    "foul_ft": 52,
    "foul_line_ft": {},
    "backstop_ft": 60,
    "fence_ft": [],
    "outfield_seating": [],
    "surface": "grass",
    "roof": "open",
    "ground_rules": "",
}

_SCORE_FIELDS = (
    ("woba", "park_factor"),
    ("runs", "pf_runs"),
    ("single", "pf_1b"),
    ("double", "pf_2b"),
    ("triple", "pf_3b"),
    ("home_run", "pf_hr"),
)
_EVENT_FACTORS = (
    ("single_factor", "pf_1b"),
    ("double_factor", "pf_2b"),
    ("triple_factor", "pf_3b"),
    ("hr_factor", "pf_hr"),
)


# FanGraphs club abbreviations where they differ from the club in the dimension file.
FANGRAPHS_CLUBS = {
    "CHW": "CWS",
    "KCR": "KC",
    "OAK": "ATH",
    "SDP": "SD",
    "SFG": "SF",
    "TBR": "TB",
    "WAS": "WSH",
    "WSN": "WSH",
}


def mlb_org_venues(path=None):
    """Venue rows by MLB club abbreviation, matched through the club and MLB venue id in the dimension file."""
    clubs = {str(venue_id): entry.get("club") for venue_id, entry in dimension_file(path).items() if entry.get("club")}
    venues = models.Venue.objects.filter(mlb_venue_id__in=list(clubs)).order_by("pk")
    found = {}
    for venue in venues:
        found.setdefault(clubs[str(venue.mlb_venue_id)], venue)
    return found


def venue_for_mlb_org(mlb_org, venues):
    """The real MLB park for a FanGraphs club abbreviation. A player on two clubs ("- - -") has none."""
    club = (mlb_org or "").strip().upper()
    return venues.get(FANGRAPHS_CLUBS.get(club, club))


def neutral_factors(venue):
    """
    The park factors a card is neutralized by, 1.0 meaning average: single, double, triple
    and hr as the sim reads them, and hit (all hits) for pitchers. An event with no index
    uses park_factor, then pf_runs, as engine_park does. None when the park has no scores.
    """
    if venue is None:
        return None
    fallback = _index(getattr(venue, "park_factor", None))
    if fallback is None:
        fallback = _index(getattr(venue, "pf_runs", None))
    factors = {}
    for key, attr in (("single", "pf_1b"), ("double", "pf_2b"), ("triple", "pf_3b"), ("hr", "pf_hr"), ("hit", "pf_h")):
        factors[key] = _index(getattr(venue, attr, None))
    if fallback is None and all(value is None for value in factors.values()):
        return None
    return {key: value if value is not None else (fallback if fallback is not None else 1.0) for key, value in factors.items()}


def home_venue(team):
    """The park the club plays in. The team's home field wins over a venue that merely points at the team."""
    if team is None:
        return None
    if getattr(team, "home_field_id", None):
        return team.home_field
    if not getattr(team, "pk", None):
        return None
    return models.Venue.objects.filter(team=team).order_by("pk").first()


def scores(venue):
    """Park indexes for one field, 100 meaning average. Missing indexes are left out."""
    if venue is None:
        return {}
    found = {}
    for key, attr in _SCORE_FIELDS:
        value = getattr(venue, attr, None)
        if _index(value) is None:
            continue
        found[key] = value
    return found


def rules(venue):
    """Dimensions and ground rules, with the generic park filling anything the field has not set."""
    stored = venue.rules if venue is not None and isinstance(getattr(venue, "rules", None), dict) else {}
    merged = clean_rules(stored)
    # A venue loaded before seating was stored still draws the diagram's sections.
    if not merged["outfield_seating"]:
        seating = _file_seating(venue)
        if seating:
            merged["outfield_seating"] = seating
    return merged


def _file_seating(venue):
    """The dimension file's outfield seating for this venue's MLB id, or None."""
    venue_id = getattr(venue, "mlb_venue_id", None) if venue is not None else None
    if not venue_id:
        return None
    try:
        entry = dimension_file().get(str(venue_id)) or {}
    except (OSError, ValueError):
        return None
    return _outfield_seating(entry.get("outfield_seating"))


def clean_rules(stored):
    """Stored rules made whole: each key that is a park rule is kept, and the generic park fills the rest."""
    stored = stored if isinstance(stored, dict) else {}
    merged = copy.deepcopy(DEFAULT_RULES)
    merged["distances_ft"] = _points(stored.get("distances_ft"), merged["distances_ft"])
    merged["wall_ft"] = _points(stored.get("wall_ft"), merged["wall_ft"])
    foul = _positive(stored.get("foul_ft"))
    if foul is not None:
        merged["foul_ft"] = foul
    fence = _fence(stored.get("fence_ft"))
    if fence is not None:
        merged["fence_ft"] = fence
    seating = _outfield_seating(stored.get("outfield_seating"))
    if seating is not None:
        merged["outfield_seating"] = seating
    foul_lines = _foul_lines(stored.get("foul_line_ft"))
    if foul_lines is not None:
        merged["foul_line_ft"] = foul_lines
    backstop = _positive(stored.get("backstop_ft"))
    if backstop is not None:
        merged["backstop_ft"] = backstop
    if stored.get("surface") in SURFACES:
        merged["surface"] = stored["surface"]
    if stored.get("roof") in ROOFS:
        merged["roof"] = stored["roof"]
    if isinstance(stored.get("ground_rules"), str):
        merged["ground_rules"] = stored["ground_rules"]
    return merged


def rule_problems(stored):
    """The rules clean_rules would drop from stored, by name, such as "surface" or "wall_ft.center"."""
    cleaned = clean_rules(stored)
    problems = []
    for key in ("distances_ft", "wall_ft"):
        points = stored.get(key)
        if points is None:
            continue
        if not isinstance(points, dict):
            problems.append(key)
            continue
        for point, value in points.items():
            if cleaned[key].get(point) != value:
                problems.append(f"{key}.{point}")
    for key in ("foul_ft", "foul_line_ft", "backstop_ft", "fence_ft", "outfield_seating", "surface", "roof", "ground_rules"):
        if key in stored and cleaned[key] != stored[key]:
            problems.append(key)
    return problems


def dimension_file(path=None):
    """The parks in the dimension file, keyed by MLB venue id. Raises ValueError when it is not that map."""
    payload = json.loads(Path(path or DIMENSION_FILE).read_text())
    if not isinstance(payload, dict) or not all(isinstance(entry, dict) for entry in payload.values()):
        raise ValueError("The dimension file is not a map of MLB venue ids to parks.")
    return payload


RULE_KEYS = ("distances_ft", "wall_ft", "foul_ft", "foul_line_ft", "backstop_ft", "fence_ft", "outfield_seating", "surface", "roof", "ground_rules")


def load_dimensions(parks, dry_run=False):
    """
    Write each park's dimensions onto the Venue with its MLB venue id, through clean_rules.
    A rule the file does not set keeps what the venue had. Returns (stored venues,
    unmatched (venue id, name) pairs, problems as "Park: rule" text).
    """
    stored, unmatched, problems = [], [], []
    venues = {v.mlb_venue_id: v for v in models.Venue.objects.filter(mlb_venue_id__in=list(parks))}
    for venue_id, entry in parks.items():
        venue = venues.get(str(venue_id))
        name = entry.get("name") or str(venue_id)
        if venue is None:
            unmatched.append((str(venue_id), name))
            continue
        given = {key: entry[key] for key in RULE_KEYS if key in entry}
        problems.extend(f"{name}: {problem}" for problem in rule_problems(given))
        current = venue.rules if isinstance(venue.rules, dict) else {}
        merged = {**current, **given}
        for key in ("distances_ft", "wall_ft"):
            if isinstance(current.get(key), dict) and isinstance(given.get(key), dict):
                merged[key] = {**current[key], **given[key]}
        stored.append(venue)
        if not dry_run:
            venue.rules = clean_rules(merged)
            venue.save(update_fields=["rules", "last_modified"])
    return stored, unmatched, problems


def art(team):
    """The home field as the game page draws it: its name, scores and rules."""
    venue = home_venue(team)
    return {
        "name": venue.name if venue is not None else "",
        "scores": scores(venue),
        "rules": rules(venue),
    }


def engine_park(team):
    """The park block the sim reads. Event factors are omitted when that index has not been scored."""
    venue = home_venue(team)
    run = _index(getattr(venue, "park_factor", None)) if venue is not None else None
    if run is None and venue is not None:
        run = _index(getattr(venue, "pf_runs", None))
    payload = {
        "id": f"park-{team.abbreviation.lower()}",
        "run_factor": run if run is not None else 1.0,
    }
    if venue is None:
        return payload
    for key, attr in _EVENT_FACTORS:
        factor = _index(getattr(venue, attr, None))
        if factor is not None:
            payload[key] = factor
    return payload


def _index(value):
    """An index of 100 is a factor of 1. Zero, blank and non-numbers are unscored."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value <= 0:
        return None
    return value / 100


def _positive(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value <= 0:
        return None
    return value


def _points(stored, default):
    merged = dict(default)
    if not isinstance(stored, dict):
        return merged
    for key, value in stored.items():
        number = _positive(value)
        if number is not None:
            merged[key] = number
    return merged


def _fence(stored):
    """A traced fence as [degrees, feet] pairs, or None when it does not run in order from one foul line to the other."""
    if not isinstance(stored, list) or len(stored) < 2:
        return None
    fence = []
    for pair in stored:
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            return None
        degrees, feet = pair
        if isinstance(degrees, bool) or not isinstance(degrees, (int, float)) or _positive(feet) is None:
            return None
        if fence and degrees <= fence[-1][0]:
            return None
        fence.append([degrees, feet])
    if (fence[0][0], fence[-1][0]) != FENCE_DEGREES:
        return None
    return fence


def _outfield_seating(stored):
    """Seating areas as [length_ft, depth_ft] pairs along the wall, or None when a pair is not that."""
    if not isinstance(stored, list) or len(stored) < 2:
        return None
    seating = []
    for pair in stored:
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            return None
        length, depth = pair
        if isinstance(length, bool) or not isinstance(length, (int, float)) or length <= 0:
            return None
        if isinstance(depth, bool) or not isinstance(depth, (int, float)) or depth < 0:
            return None
        seating.append([length, depth])
    return seating


def _foul_lines(stored):
    """Traced foul ground for both lines, or None unless each side runs out from home in order with no negative widths."""
    if not isinstance(stored, dict) or set(stored) != {"third", "first"}:
        return None
    lines = {}
    for side in ("third", "first"):
        pairs = stored[side]
        if not isinstance(pairs, list) or len(pairs) < 2:
            return None
        cleaned = []
        for pair in pairs:
            if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                return None
            along, out = pair
            if any(isinstance(n, bool) or not isinstance(n, (int, float)) for n in (along, out)) or along < 0 or out < 0:
                return None
            if cleaned and along <= cleaned[-1][0]:
                return None
            cleaned.append([along, out])
        if cleaned[0][0] != 0:
            return None
        lines[side] = cleaned
    return lines
