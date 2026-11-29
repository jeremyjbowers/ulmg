# ABOUTME: MLB color palettes, and which ULMG club gets which palette.
# ABOUTME: A clear club uses its MLB colors. Anyone else uses the team at its home park.

# Hex codes are the HEX table at https://teamcolorcodes.com/mlb-color-codes/
# Names and order follow that table. White is included where the table lists it.
# A palette is two to five colors. Road grey is included when that table lists a grey.
PALETTES = {
    "Diamondbacks": [
        ("Sedona Red", "#A71930"),
        ("Sonoran Sand", "#E3D4AD"),
        ("Black", "#000000"),
        ("Teal", "#30CED8"),
        ("White", "#FFFFFF"),
    ],
    "Braves": [
        ("Scarlet", "#CE1141"),
        ("Navy Blue", "#13274F"),
        ("Yellow", "#EAAA00"),
        ("White", "#FFFFFF"),
    ],
    "Orioles": [
        ("Orange", "#DF4601"),
        ("Black", "#000000"),
        ("White", "#FFFFFF"),
    ],
    "Red Sox": [
        ("Red", "#BD3039"),
        ("Blue", "#0C2340"),
        ("White", "#FFFFFF"),
    ],
    "Cubs": [
        ("Blue", "#0E3386"),
        ("Red", "#CC3433"),
        ("White", "#FFFFFF"),
    ],
    "White Sox": [
        ("Black", "#27251F"),
        ("Silver", "#C4CED4"),
        ("White", "#FFFFFF"),
    ],
    "Reds": [
        ("Red", "#C6011F"),
        ("Black", "#000000"),
        ("White", "#FFFFFF"),
    ],
    "Guardians": [
        ("Navy Blue", "#00385D"),
        ("Red", "#E50022"),
        ("White", "#FFFFFF"),
    ],
    "Rockies": [
        ("Rockies Purple", "#333366"),
        ("Silver", "#C4CED4"),
        ("Black", "#131413"),
        ("White", "#FFFFFF"),
    ],
    "Tigers": [
        ("Navy Blue", "#0C2340"),
        ("Orange", "#FA4616"),
        ("White", "#FFFFFF"),
    ],
    "Astros": [
        ("Navy Blue", "#002D62"),
        ("Orange", "#EB6E1F"),
        ("Light Orange", "#F4911E"),
        ("White", "#FFFFFF"),
    ],
    "Royals": [
        ("Royal Blue", "#004687"),
        ("Gold", "#BD9B60"),
        ("White", "#FFFFFF"),
    ],
    "Angels": [
        ("Blue", "#003263"),
        ("Red", "#BA0021"),
        ("Maroon", "#862633"),
        ("Silver", "#C4CED4"),
        ("White", "#FFFFFF"),
    ],
    "Dodgers": [
        ("Dodger Blue", "#005A9C"),
        ("Red", "#EF3E42"),
        ("Silver", "#A5ACAF"),
        ("White", "#FFFFFF"),
    ],
    "Marlins": [
        ("Miami Blue", "#00A3E0"),
        ("Caliente Red", "#EF3340"),
        ("Slate Gray", "#41748D"),
        ("Midnight Black", "#000000"),
        ("White", "#FFFFFF"),
    ],
    "Brewers": [
        ("Navy Blue", "#12284B"),
        ("Yellow", "#FFC52F"),
        ("White", "#FFFFFF"),
    ],
    "Twins": [
        ("Twins Navy Blue", "#002B5C"),
        ("Scarlet Red", "#D31145"),
        ("Kasota Gold", "#B9975B"),
        ("White", "#FFFFFF"),
    ],
    "Mets": [
        ("Blue", "#002D72"),
        ("Orange", "#FF5910"),
        ("White", "#FFFFFF"),
    ],
    "Yankees": [
        ("Blue", "#003087"),
        ("Red", "#E4002C"),
        ("Navy Blue", "#0C2340"),
        ("Gray", "#C4CED3"),
        ("White", "#FFFFFF"),
    ],
    "Athletics": [
        ("Green", "#003831"),
        ("Gold", "#EFB21E"),
        ("Gray", "#A2AAAD"),
        ("White", "#FFFFFF"),
    ],
    "Phillies": [
        ("Red", "#E81828"),
        ("Blue", "#002D72"),
        ("White", "#FFFFFF"),
    ],
    "Pirates": [
        ("Black", "#27251F"),
        ("Yellow", "#FDB827"),
        ("White", "#FFFFFF"),
    ],
    "Padres": [
        ("Brown", "#2F241D"),
        ("Gold", "#FFC425"),
        ("White", "#FFFFFF"),
    ],
    "Giants": [
        ("Orange", "#FD5A1E"),
        ("Black", "#27251F"),
        ("Beige", "#EFD19F"),
        ("Gold", "#AE8F6F"),
        ("White", "#FFFFFF"),
    ],
    "Mariners": [
        ("Navy Blue", "#0C2C56"),
        ("Northwest Green", "#005C5C"),
        ("Silver", "#C4CED4"),
        ("Red", "#D50032"),
        ("White", "#FFFFFF"),
    ],
    "Cardinals": [
        ("Red", "#C41E3A"),
        ("Navy Blue", "#0C2340"),
        ("Yellow", "#FEDB00"),
        ("White", "#FFFFFF"),
    ],
    "Rays": [
        ("Navy Blue", "#092C5C"),
        ("Columbia Blue", "#8FBCE6"),
        ("Yellow", "#F5D130"),
        ("White", "#FFFFFF"),
    ],
    "Rangers": [
        ("Blue", "#003278"),
        ("Red", "#C0111F"),
        ("White", "#FFFFFF"),
    ],
    "Blue Jays": [
        ("Blue", "#134A8E"),
        ("Navy Blue", "#1D2D5C"),
        ("Red", "#E8291C"),
        ("White", "#FFFFFF"),
    ],
    "Nationals": [
        ("Red", "#AB0003"),
        ("Navy Blue", "#14225A"),
        ("White", "#FFFFFF"),
    ],
}

# The sixteen clubs. A clear MLB identity uses that club.
# Where the constitution names a different home park, that park's club is used.
# NYH is the Highlanders, the Yankees' old name. The constitution leaves their park TBD.
ABBREVIATION_CLUB = {
    "ATL": "Braves",
    "DCM": "Nationals",
    "PIT": "Pirates",
    "CIN": "Reds",
    "CLE": "Guardians",
    "DET": "Tigers",
    "KCB": "Royals",
    "NYH": "Yankees",
    "CAR": "Brewers",
    "LOU": "Dodgers",
    "CHI": "Padres",
    "ABQ": "Diamondbacks",
    "DEL": "Phillies",
    "HCH": "Cubs",
    "LNG": "Mets",
    "PEN": "Yankees",
}

# Longer phrases first. A bare "Chicago" or "New York" is two clubs, so it is not here.
_STADIUM_PHRASES = (
    ("los angeles-nl", "Dodgers"),
    ("los angeles nl", "Dodgers"),
    ("chicago-nl", "Cubs"),
    ("chicago nl", "Cubs"),
    ("new york-nl", "Mets"),
    ("new york nl", "Mets"),
    ("new york-al", "Yankees"),
    ("new york al", "Yankees"),
    ("los angeles-al", "Angels"),
    ("chicago-al", "White Sox"),
    ("white sox", "White Sox"),
    ("red sox", "Red Sox"),
    ("blue jays", "Blue Jays"),
    ("d-backs", "Diamondbacks"),
    ("diamondbacks", "Diamondbacks"),
    ("nationals", "Nationals"),
    ("guardians", "Guardians"),
    ("brewers", "Brewers"),
    ("dodgers", "Dodgers"),
    ("padres", "Padres"),
    ("phillies", "Phillies"),
    ("yankees", "Yankees"),
    ("braves", "Braves"),
    ("pirates", "Pirates"),
    ("orioles", "Orioles"),
    ("rockies", "Rockies"),
    ("astros", "Astros"),
    ("angels", "Angels"),
    ("marlins", "Marlins"),
    ("twins", "Twins"),
    ("athletics", "Athletics"),
    ("giants", "Giants"),
    ("mariners", "Mariners"),
    ("cardinals", "Cardinals"),
    ("rangers", "Rangers"),
    ("cubs", "Cubs"),
    ("mets", "Mets"),
    ("rays", "Rays"),
    ("reds", "Reds"),
    ("tigers", "Tigers"),
    ("royals", "Royals"),
    ("washington", "Nationals"),
    ("milwaukee", "Brewers"),
    ("san diego", "Padres"),
    ("arizona", "Diamondbacks"),
    ("philadelphia", "Phillies"),
    ("cleveland", "Guardians"),
    ("atlanta", "Braves"),
    ("pittsburgh", "Pirates"),
    ("cincinnati", "Reds"),
    ("detroit", "Tigers"),
    ("kansas city", "Royals"),
    ("boston", "Red Sox"),
    ("baltimore", "Orioles"),
    ("houston", "Astros"),
    ("colorado", "Rockies"),
    ("miami", "Marlins"),
    ("minnesota", "Twins"),
    ("oakland", "Athletics"),
    ("san francisco", "Giants"),
    ("seattle", "Mariners"),
    ("st. louis", "Cardinals"),
    ("st louis", "Cardinals"),
    ("tampa bay", "Rays"),
    ("texas", "Rangers"),
    ("toronto", "Blue Jays"),
)


def _key(value):
    return " ".join((value or "").strip().lower().split())


def _phrase_in(text, phrase):
    return f" {phrase} " in f" {text} "


def _named_club(city, nickname):
    """A city or nickname that is one MLB club, used when the abbreviation is unknown."""
    city_key = _key(city)
    nick_key = _key(nickname)
    if nick_key == "highlanders":
        return "Yankees"
    if nick_key == "pirates" or city_key == "pittsburgh":
        return "Pirates"
    if nick_key == "reds" or city_key == "cincinnati":
        return "Reds"
    if city_key == "atlanta":
        return "Braves"
    if city_key in ("dc", "d.c.", "washington"):
        return "Nationals"
    if city_key == "cleveland":
        return "Guardians"
    if city_key == "detroit":
        return "Tigers"
    if city_key == "kansas city":
        return "Royals"
    return None


def _stadium_club(mlb_team):
    text = _key(mlb_team)
    if not text:
        return None
    for phrase, club in _STADIUM_PHRASES:
        if _phrase_in(text, phrase):
            return club
    for club in PALETTES:
        if _key(club) == text:
            return club
    return None


def palette_for(abbreviation="", city="", nickname="", mlb_team=""):
    """The (name, hex) colors for one club, or None when we cannot tell."""
    abbr = (abbreviation or "").strip().upper()
    club = ABBREVIATION_CLUB.get(abbr)
    if club is None:
        club = _named_club(city, nickname)
    if club is None:
        club = _stadium_club(mlb_team)
    if club is None:
        return None
    return list(PALETTES[club])


def seed_team_colors(apps):
    """Give each club with no colors yet its palette. An edited palette is left alone."""
    Team = apps.get_model("ulmg", "Team")
    TeamColor = apps.get_model("ulmg", "TeamColor")
    Venue = apps.get_model("ulmg", "Venue")
    for team in Team.objects.all():
        if TeamColor.objects.filter(team_id=team.pk).exists():
            continue
        mlb_team = ""
        home_id = getattr(team, "home_field_id", None)
        if home_id:
            venue = Venue.objects.filter(pk=home_id).first()
            if venue is not None and venue.mlb_team:
                mlb_team = venue.mlb_team
        colors = palette_for(team.abbreviation, team.city, team.nickname, mlb_team)
        if not colors:
            continue
        for index, (name, hex_code) in enumerate(colors, start=1):
            TeamColor.objects.create(
                team_id=team.pk,
                name=name,
                hex=hex_code,
                sort_order=index,
            )
