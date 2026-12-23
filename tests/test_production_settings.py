# ABOUTME: Production settings: DEBUG off, a named host list, errors on the console, and the 404/500 pages.
# ABOUTME: Settings load in a child process; the end-to-end test serves the App Platform ASGI app with uvicorn.

import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from django.contrib.auth.models import User
from django.db import connection
from django.test import RequestFactory, SimpleTestCase, TestCase, TransactionTestCase
from django.views.defaults import server_error

REPO_ROOT = Path(__file__).resolve().parent.parent

_SETTINGS_PROBE = """
import json, importlib, sys
s = importlib.import_module(sys.argv[1])
print(json.dumps({
    "DEBUG": s.DEBUG,
    "ALLOWED_HOSTS": list(s.ALLOWED_HOSTS),
    "LOGGING": getattr(s, "LOGGING", None),
}))
"""


def _load_settings(module, extra_env=None):
    """Import a settings module in a clean child process and return what it set."""
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in ("DEBUG", "DJANGO_ALLOWED_HOSTS", "DJANGO_SETTINGS_MODULE")
    }
    env["DATABASE_URL"] = "postgres://ulmg:ulmg@127.0.0.1:5432/ulmg"
    env.update(extra_env or {})
    result = subprocess.run(
        [sys.executable, "-c", _SETTINGS_PROBE, module],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    if result.returncode != 0:
        raise AssertionError(result.stderr)
    return json.loads(result.stdout)


class AppPlatformSettingsTests(SimpleTestCase):
    module = "config.do_app_platform.settings"

    def test_debug_is_off(self):
        self.assertIs(_load_settings(self.module)["DEBUG"], False)

    def test_debug_stays_off_when_the_environment_says_true(self):
        loaded = _load_settings(self.module, {"DEBUG": "True"})
        self.assertIs(loaded["DEBUG"], False)

    def test_hosts_are_named(self):
        hosts = _load_settings(self.module)["ALLOWED_HOSTS"]
        self.assertNotIn("*", hosts)
        self.assertIn("theulmg.com", hosts)
        self.assertIn("www.theulmg.com", hosts)
        self.assertIn(".ondigitalocean.app", hosts)

    def test_hosts_come_from_the_environment_when_set(self):
        loaded = _load_settings(
            self.module, {"DJANGO_ALLOWED_HOSTS": "theulmg.com, example.org ,"}
        )
        self.assertEqual(loaded["ALLOWED_HOSTS"], ["theulmg.com", "example.org"])

    def test_errors_go_to_the_console(self):
        logging = _load_settings(self.module)["LOGGING"]
        self.assertIsNotNone(logging)
        console = logging["handlers"]["console"]
        self.assertEqual(console["class"], "logging.StreamHandler")
        self.assertNotIn("filters", console)
        self.assertIn("console", logging["root"]["handlers"])


class PrdSettingsTests(SimpleTestCase):
    def test_debug_is_off(self):
        self.assertIs(_load_settings("config.prd.settings")["DEBUG"], False)


class ErrorPageTests(TestCase):
    """The test client runs with DEBUG off, the way production does."""

    def setUp(self):
        self.user = User.objects.create_user(username="manager", email="m@example.com")
        self.client.force_login(self.user)

    def test_missing_page_uses_the_site_404(self):
        response = self.client.get("/no-such-page/")
        self.assertEqual(response.status_code, 404)
        self.assertTemplateUsed(response, "404.html")
        self.assertContains(response, "Page not found", status_code=404)
        self.assertNotContains(response, "URLconf", status_code=404)

    def test_server_error_page_renders_on_its_own(self):
        request = RequestFactory().get("/")
        response = server_error(request)
        self.assertEqual(response.status_code, 500)
        body = response.content.decode()
        self.assertIn("Something went wrong", body)
        self.assertNotIn("Traceback", body)


def _free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _get(url, host):
    request = urllib.request.Request(url, headers={"Host": host})
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, response.read().decode()
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode()


class AppPlatformServerTests(TransactionTestCase):
    """Serve config.do_app_platform.asgi with uvicorn against the test database."""

    def setUp(self):
        db = connection.settings_dict
        self.port = _free_port()
        env = {
            key: value
            for key, value in os.environ.items()
            if key not in ("DEBUG", "DJANGO_ALLOWED_HOSTS")
        }
        env["DJANGO_SETTINGS_MODULE"] = "config.do_app_platform.settings"
        env["DATABASE_URL"] = (
            f"postgres://{db['USER']}:{db['PASSWORD']}@{db['HOST'] or '127.0.0.1'}"
            f":{db['PORT'] or 5432}/{db['NAME']}"
        )
        self.log_path = Path(self.id().replace(".", "_") + ".log")
        self.log_path = Path("/tmp") / self.log_path
        self.log = open(self.log_path, "w")
        self.server = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "config.do_app_platform.asgi:application",
                "--host",
                "127.0.0.1",
                "--port",
                str(self.port),
                "--no-access-log",
            ],
            cwd=REPO_ROOT,
            env=env,
            stdout=self.log,
            stderr=subprocess.STDOUT,
        )
        self.addCleanup(self._stop)
        deadline = time.time() + 60
        while time.time() < deadline:
            if self.server.poll() is not None:
                self.fail(self.log_path.read_text())
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=1):
                    return
            except OSError:
                time.sleep(0.2)
        self.fail("uvicorn did not start:\n" + self.log_path.read_text())

    def _stop(self):
        self.server.terminate()
        self.server.wait(timeout=10)
        self.log.close()
        self.log_path.unlink(missing_ok=True)

    def test_missing_page_is_the_site_404(self):
        status, body = _get(f"http://127.0.0.1:{self.port}/static/no-such-file.css", "theulmg.com")
        self.assertEqual(status, 404)
        self.assertIn("Page not found", body)
        self.assertFalse("URLconf" in body, "Django's debug 404 page was served")

    def test_unknown_host_is_refused_and_logged(self):
        status, _ = _get(f"http://127.0.0.1:{self.port}/static/no-such-file.css", "example.invalid")
        self.assertEqual(status, 400)
        self._stop_and_keep_log()
        self.assertIn("Invalid HTTP_HOST header", self.log_text)

    def _stop_and_keep_log(self):
        self.server.terminate()
        self.server.wait(timeout=10)
        self.log.flush()
        self.log_text = self.log_path.read_text()
