from django.core.management.base import BaseCommand, CommandError
from ulmg import models, utils

DRAFT_MAPS = {"offseason": {"aa": 5, "open": 5}, "midseason": {"open": 3, "aa": 1}}


class Command(BaseCommand):
    """
    django-admin draft_generate_order 2026 midseason aa
    django-admin draft_generate_order 2026 midseason aa data/ulmg/2026-midseason-aa-order.txt
    when no file is given, the command reads data/ulmg/{year}-{season}-{draft_type}-order.txt.
    this relies on picks having been created with the generate_draft_picks management command.
    this command simply adds pick order to existing picks. helps with midseason drafts.
    also lets us assign picks years in advance (helpful for trades).
    """

    help = (
        "Write pick order onto existing picks for one draft. "
        "Arguments, in order: year, season, draft_type (open or aa), then an optional path "
        "(default data/ulmg/{year}-{season}-{draft_type}-order.txt)."
    )

    def add_arguments(self, parser):
        parser.add_argument("year", type=str)
        parser.add_argument("season", type=str)
        parser.add_argument("draft_type", type=str)
        parser.add_argument("draft_order_filepath", type=str, nargs="?")

    def handle(self, *args, **options):
        season = options.get("season", None)
        year = options.get("year", None)
        draft_type = options.get("draft_type", None)
        draft_order_filepath = options.get("draft_order_filepath", None)
        if not draft_order_filepath:
            draft_order_filepath = "data/ulmg/%s-%s-%s-order.txt" % (year, season, draft_type)

        with open(draft_order_filepath, "r") as readfile:
            order = [n for n in readfile.read().split("\n") if n != ""]
            for o, t in enumerate(order):
                flipped = False
                modify = 0

                # detect if this is a flipped order
                if "|" in t:
                    flipped = True

                    # grab the team
                    team = models.Team.objects.get(abbreviation=t.split("|")[0])

                    # apply a modifier to be added to even-numbered rounds
                    if t.split("|")[1] == "+":
                        modify = 1
                    if t.split("|")[1] == "-":
                        modify = -1

                else:
                    # if there's no pipe, just grab a team
                    team = models.Team.objects.get(abbreviation=t)

                for r in range(0, DRAFT_MAPS[season][draft_type]):
                    # fix zero indexing for the draft round
                    draft_round = r + 1

                    # set the pick number for all teams
                    pick_num = o + 1

                    # pick_num in even numbered rounds need to be modified for flips
                    if utils.is_even(draft_round) and flipped:
                        pick_num = pick_num + modify

                    try:
                        obj = models.DraftPick.objects.get(
                            year=year,
                            season=season,
                            draft_type=draft_type,
                            draft_round=draft_round,
                            original_team=team,
                        )
                        obj.pick_number = pick_num
                        obj.save()
                        print("*%s" % obj)

                    except:
                        print(year, season, draft_type, draft_round, team)
