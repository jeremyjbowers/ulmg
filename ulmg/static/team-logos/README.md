# Built-in club logos

One SVG per league club, named for its abbreviation in lowercase (`atl.svg`).
The site serves them at `/team-logos/<abbr>.svg`, without a login, and uses one
only when the club has no uploaded logo. An SVG uploaded on the team in the
admin (the Logo field) always wins, so replacing a club's art never means
editing these files.

The style is a felt cap letter: the club's letters in its first color, a white
outline, and a drop shadow in a second club color. Every glyph is an outline
path, so no font loads with the page. The letters come from these SIL Open
Font License fonts: Graduate (ATL, KCB), Alfa Slab One (PIT, LNG, HCH),
Bevan (CAR, DEL), Abril Fatface (CIN, CHI), UnifrakturMaguntia (CLE, PEN),
Yellowtail (LOU), Lobster (BEL), Playfair Display Black Italic (DCM, STL),
and Rye (ABQ).

A club with a new abbreviation gets no built-in logo until a file with that
name is added here; until then its pages show its letters alone.
