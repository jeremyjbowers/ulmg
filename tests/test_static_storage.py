# ABOUTME: App Platform static files: collectstatic must upload to the Spaces bucket the CDN serves from.
# ABOUTME: Loads the App Platform settings in a child process and checks which storage collectstatic would write to.

import json
import os
import subprocess
import sys
from pathlib import Path

from django.test import SimpleTestCase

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
        self.assertEqual(found["backend"], "storages.backends.s3.S3Storage")
        self.assertEqual(found["bucket"], "static-theulmg")
        self.assertEqual(found["location"], "static")

    def test_static_urls_point_at_the_cdn(self):
        found = self._probe()
        self.assertEqual(found["url"], "https://static-theulmg.nyc3.cdn.digitaloceanspaces.com/static/css/theme.css")

    def test_uploaded_files_stay_on_the_default_storage(self):
        found = self._probe()
        self.assertEqual(found["default"], "django.core.files.storage.FileSystemStorage")
