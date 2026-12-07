# ABOUTME: Updates roster status from data/rosters/all_mlb_rosters.json. See documents/MLB_DATA_PIPELINE_RECOMMENDATION.md
# ABOUTME: Delegates to the archive command. A missing or empty roster file leaves roster status in place.
from django.core.management import call_command
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = (
        "Update roster status from MLB data (delegates to archive). "
        "Skips a missing or empty all_mlb_rosters.json."
    )

    def handle(self, *args, **options):
        call_command("archive_mlb_update_status_from_depthcharts", *args, **options)
