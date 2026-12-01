# ABOUTME: Downloads MLB player bios to data/rosters and refreshes Player rows.
# ABOUTME: Restarts from the checkpoint and Player.last_modified instead of starting over.
import time
from pathlib import Path

import requests
from django.core.management.base import BaseCommand

from ulmg import utils
from ulmg.mlb_bio import preserve_bios


class Command(BaseCommand):
    help = (
        "Save MLB id, name, team, position, height, weight, and the other bio "
        "fields already on Player. Resumes after a crash. Skips a bad player "
        "after retries and keeps the rows already written."
    )

    def add_arguments(self, parser):
        parser.add_argument("--season", type=int, default=2026)
        parser.add_argument(
            "--output-dir",
            default="data/rosters/mlb_bio_preserve",
            help="Local dump directory. Raw roster files already in it are reused.",
        )

    def handle(self, *args, **options):
        output_dir = Path(options["output_dir"])
        season = options["season"]

        def get(url):
            return requests.get(
                url,
                timeout=30,
                headers={"User-Agent": "ulmg-preserve/1.0"},
            )

        self.stdout.write(f"Preserving MLB bios for {season} into {output_dir}")
        counts = preserve_bios(get, output_dir, season=season, sleep=time.sleep)
        uploaded = self._upload(output_dir)
        self.stdout.write(self.style.SUCCESS(
            "saved={saved} updated={updated} missing={missing} total={total} "
            "errors={errors} s3_uploads={uploaded}".format(uploaded=uploaded, **counts)
        ))

    def _upload(self, output_dir):
        if not getattr(utils.s3_manager, "s3_client", None):
            self.stdout.write("S3 is not configured. The dump stays on local disk.")
            return 0
        uploaded = 0
        for path in sorted(output_dir.rglob("*")):
            if not path.is_file():
                continue
            if utils.s3_manager.upload_file(str(path)):
                uploaded += 1
        return uploaded
