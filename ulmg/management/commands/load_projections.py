# ABOUTME: Management command for Steamer and OOPSY projection CSV files.
# ABOUTME: Writes them onto PlayerStatSeason rows that real-stat queries skip.
from django.core.management.base import BaseCommand, CommandError

from ulmg.projections import load_projections


class Command(BaseCommand):
    help = (
        "Load Steamer and OOPSY projections onto player stat seasons. "
        "The directory holds files named YYYY_steamer_hit.csv, YYYY_steamer_pit.csv, "
        "YYYY_oopsy_hit.csv, and YYYY_oopsy_pit.csv. Optional: --dry-run."
    )

    def add_arguments(self, parser):
        parser.add_argument("directory", help="Directory of YYYY_<steamer|oopsy>_<hit|pit>.csv files")
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Count matches without writing stat seasons",
        )

    def handle(self, *args, **options):
        try:
            summary = load_projections(options["directory"], dry_run=options["dry_run"])
        except FileNotFoundError as exc:
            raise CommandError(str(exc)) from exc
        if summary["files"] == 0:
            raise CommandError("No projection CSVs in that directory.")
        verb = "Would load" if options["dry_run"] else "Loaded"
        self.stdout.write(
            f"{verb} {summary['files']} file(s): "
            f"{summary['matched']} matched, {summary['skipped']} not in the league, "
            f"{summary['created']} created, {summary['updated']} updated."
        )
