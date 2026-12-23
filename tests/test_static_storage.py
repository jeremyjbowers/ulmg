# ABOUTME: App Platform static files: collectstatic must upload to the Spaces bucket the CDN serves from, every file, every time.
# ABOUTME: Loads the App Platform settings in a child process, and runs collectstatic against a target whose copies look newer.

import json
import os
import subprocess
import sys
import tempfile
import time
from io import StringIO
from pathlib import Path

from django.core.files.storage import FileSystemStorage
from django.core.management import call_command
from django.test import SimpleTestCase, override_settings

from ulmg.static_storage import AlwaysUpload, SpacesStaticStorage

ROOT = Path(__file__).resolve().parent.parent

PROBE = """
import json
import django
django.setup()
from django.conf import settings
from django.contrib.staticfiles.storage import staticfiles_storage
staticfiles_storage.url  # force the lazy storage to build
storage = staticfiles_storage._wrapped
print(json.dumps({
    "backend": type(storage).__module__ + "." + type(storage).__name__,
    "bucket": getattr(storage, "bucket_name", None),
    "location": getattr(storage, "location", None),
    "url": staticfiles_storage.url("css/theme.css"),
    "default": settings.STORAGES["default"]["BACKEND"],
}))
"""


class AppPlatformStaticStorageTests(SimpleTestCase):
    def _probe(self):
        env = dict(os.environ)
        env.update({
            "DJANGO_SETTINGS_MODULE": "config.do_app_platform.settings",
            "DATABASE_URL": "postgres://u:p@127.0.0.1:5432/x",
            "AWS_ACCESS_KEY_ID": "test-key",
            "AWS_SECRET_ACCESS_KEY": "test-secret",
            "PYTHONPATH": str(ROOT),
        })
        out = subprocess.run([sys.executable, "-c", PROBE], cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout.strip().splitlines()[-1])

    def test_collectstatic_writes_to_the_spaces_bucket(self):
        found = self._probe()
        self.assertEqual(found["backend"], "ulmg.static_storage.SpacesStaticStorage")
        self.assertEqual(found["bucket"], "static-theulmg")
        self.assertEqual(found["location"], "static")

    def test_static_urls_point_at_the_cdn(self):
        found = self._probe()
        self.assertEqual(found["url"], "https://static-theulmg.nyc3.cdn.digitaloceanspaces.com/static/css/theme.css")

    def test_uploaded_files_stay_on_the_default_storage(self):
        found = self._probe()
        self.assertEqual(found["default"], "django.core.files.storage.FileSystemStorage")


class CopiedEveryTime(AlwaysUpload, FileSystemStorage):
    """The Spaces rule on a local folder, so collectstatic can run here without a bucket."""


class AlwaysUploadTests(SimpleTestCase):
    def test_spaces_storage_reports_no_modified_time(self):
        storage = SpacesStaticStorage(bucket_name="static-theulmg")
        with self.assertRaises(NotImplementedError):
            storage.get_modified_time("css/theme.css")

    def test_collectstatic_replaces_a_copy_that_looks_newer_than_the_source(self):
        # The App Platform build stamps every repo file with an old time, so each copy
        # already on Spaces looks newer and Django's default would skip it forever.
        with tempfile.TemporaryDirectory() as target:
            theme = Path(target) / "css" / "theme.css"
            theme.parent.mkdir(parents=True)
            theme.write_text("/* the old copy */")
            future = time.time() + 365 * 24 * 3600
            os.utime(theme, (future, future))
            storages = {
                "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
                "staticfiles": {"BACKEND": "tests.test_static_storage.CopiedEveryTime", "OPTIONS": {"location": target}},
            }
            with override_settings(STORAGES=storages, STATIC_ROOT=target):
                out = StringIO()
                call_command("collectstatic", interactive=False, verbosity=1, stdout=out)
            self.assertIn("@media (pointer: coarse)", theme.read_text())
            self.assertNotIn(" unmodified", out.getvalue())
