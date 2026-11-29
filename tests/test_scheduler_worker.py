# ABOUTME: The App Platform worker that runs the admin scheduler.
# ABOUTME: It is a sibling of the web service, the engine, and the post-install job.

from pathlib import Path
from unittest import TestCase

from config.do_app_platform.scheduled_jobs_worker import (
    SCHEDULED_JOBS_WORKER,
    workers_for_spec,
)


ROOT = Path(__file__).resolve().parents[1]


class SchedulerWorkerUnitTests(TestCase):
    def test_the_worker_matches_the_python_components(self):
        self.assertEqual(
            SCHEDULED_JOBS_WORKER,
            {
                "name": "ulmg-scheduled-jobs",
                "github": {
                    "repo": "jeremyjbowers/ulmg",
                    "branch": "main",
                    "deploy_on_push": True,
                },
                "run_command": 'sh -c "./bin/run_scheduled_jobs.sh"',
                "source_dir": "/",
                "environment_slug": "python",
                "instance_size_slug": "apps-d-1vcpu-1gb",
                "instance_count": 1,
            },
        )

    def test_the_run_command_is_the_scheduler_script(self):
        command = SCHEDULED_JOBS_WORKER["run_command"]
        self.assertIn("./bin/run_scheduled_jobs.sh", command)
        self.assertNotIn("liveup", command)
        script = (ROOT / "bin" / "run_scheduled_jobs.sh").read_text()
        self.assertIn("django-admin run_scheduled_jobs", script)
        self.assertIn("sleep 60", script)


class SchedulerWorkerIntegrationTests(TestCase):
    def test_a_liveup_worker_is_removed_and_the_scheduler_is_kept(self):
        workers = workers_for_spec(
            [
                {"name": "ulmg-liveup", "run_command": "./bin/liveup.sh"},
                {"name": "other-worker", "run_command": "django-admin check"},
            ]
        )
        names = [worker["name"] for worker in workers]
        self.assertEqual(names, ["other-worker", "ulmg-scheduled-jobs"])
        self.assertTrue(all("liveup" not in (worker.get("run_command") or "") for worker in workers))
        self.assertEqual(workers[-1]["run_command"], SCHEDULED_JOBS_WORKER["run_command"])

    def test_the_liveup_script_does_not_run_the_refresh(self):
        script = (ROOT / "bin" / "liveup.sh").read_text()
        self.assertNotIn("while", script)
        self.assertNotIn("sleep", script)
        self.assertNotIn("django-admin live_update", script)


class SchedulerWorkerE2ETests(TestCase):
    def test_the_scheduler_script_is_executable(self):
        script = ROOT / "bin" / "run_scheduled_jobs.sh"
        self.assertTrue(script.is_file())
        self.assertTrue(script.stat().st_mode & 0o111)
