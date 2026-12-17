# ABOUTME: Tests MCP scheduling of one-off and recurring jobs on the existing scheduler.
# ABOUTME: Covers validation, saved jobs, running and finished status, and the JSON and tool calls.

import json
from datetime import timedelta

from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from ulmg import models
from ulmg.mcp_app import jobs
from ulmg.mcp_app import staff as staff_ops
from ulmg.mcp_app.context import (
    reset_current_owner,
    reset_current_token,
    set_current_owner,
    set_current_token,
)
from ulmg.mcp_app.tools import build_mcp
from ulmg.scheduler import run_due_jobs


def unsaved_owner(*, staff):
    user = User(username="unit-owner", is_staff=staff)
    return models.Owner(user=user, name="Unit", email="unit@example.com")


def make_owner(username, *, staff=False):
    user = User.objects.create_user(username, f"{username}@example.com", "password")
    if staff:
        user.is_staff = True
        user.save(update_fields=["is_staff"])
    return models.Owner.objects.create(user=user, name=username, email=user.email)


def hold_seeded_jobs():
    """Seeded jobs include an hourly live_update that is already due."""
    models.ScheduledJob.objects.update(
        enabled=False,
        next_run=timezone.now() + timedelta(days=30),
    )


def _tool_text(result):
    content = result[0] if isinstance(result, tuple) else result
    block = content[0] if isinstance(content, list) else content
    return json.loads(block.text)


async def _call(mcp, owner, token, name, arguments):
    owner_token = set_current_owner(owner)
    api_token = set_current_token(token)
    try:
        return _tool_text(await mcp.call_tool(name, arguments))
    finally:
        reset_current_token(api_token)
        reset_current_owner(owner_token)


class ScheduledJobMcpUnitTests(SimpleTestCase):
    """The schedule rules, before a row is saved and before the worker runs."""

    def setUp(self):
        self.staff = unsaved_owner(staff=True)
        self.manager = unsaved_owner(staff=False)

    def test_a_one_off_is_due_at_run_at_and_is_not_saved_here(self):
        when = (timezone.now() + timedelta(hours=3)).replace(microsecond=0)
        job = jobs.build_job(
            self.staff,
            name="Once",
            command="shell",
            mode=models.ScheduledJob.ONCE,
            args='-c "print(1)"',
            run_at=when.isoformat(),
        )
        self.assertIsNone(job.pk)
        self.assertEqual(job.mode, models.ScheduledJob.ONCE)
        self.assertEqual(job.cron, "")
        self.assertEqual(job.run_at, when)
        self.assertEqual(job.next_run, when)
        self.assertTrue(job.enabled)
        self.assertFalse(job.is_running)

    def test_a_recurring_job_takes_its_next_run_from_the_cron_rule(self):
        job = jobs.build_job(
            self.staff,
            name="Nightly",
            command="shell",
            mode="recurring",
            cron="30 4 * * *",
        )
        self.assertIsNone(job.pk)
        self.assertEqual(job.mode, models.ScheduledJob.RECURRING)
        self.assertEqual(job.cron, "30 4 * * *")
        local = timezone.localtime(job.next_run)
        self.assertEqual(local.tzinfo.key, "America/New_York")
        self.assertEqual((local.hour, local.minute), (4, 30))
        self.assertGreater(job.next_run, timezone.now() - timedelta(minutes=1))

    def test_a_naive_run_at_is_read_in_eastern_time(self):
        job = jobs.build_job(
            self.staff,
            name="Naive",
            command="shell",
            mode="once",
            run_at="2026-06-15T10:00:00",
        )
        local = timezone.localtime(job.run_at)
        self.assertEqual(local.tzinfo.key, "America/New_York")
        self.assertEqual((local.year, local.month, local.day, local.hour, local.minute), (2026, 6, 15, 10, 0))
        self.assertEqual(job.next_run, job.run_at)

    def test_a_one_off_without_a_time_is_rejected(self):
        with self.assertRaises(jobs.JobError) as caught:
            jobs.build_job(self.staff, name="Loose", command="shell", mode="once")
        self.assertEqual(caught.exception.status, 400)
        self.assertIn("run_at", caught.exception.message)

    def test_a_bad_cron_rule_is_rejected(self):
        with self.assertRaises(jobs.JobError) as caught:
            jobs.build_job(
                self.staff,
                name="Broken",
                command="shell",
                mode="recurring",
                cron="nope",
            )
        self.assertEqual(caught.exception.status, 400)
        self.assertIn("cron", caught.exception.message)

    def test_an_unknown_command_and_the_scheduler_itself_are_rejected(self):
        for command in ("not_a_real_command", "run_scheduled_jobs"):
            with self.subTest(command=command):
                with self.assertRaises(jobs.JobError) as caught:
                    jobs.build_job(
                        self.staff,
                        name="Nope",
                        command=command,
                        mode="recurring",
                        cron="0 * * * *",
                    )
                self.assertEqual(caught.exception.status, 400)
                self.assertIn("command", caught.exception.message)

    def test_a_club_manager_cannot_build_a_job(self):
        with self.assertRaises(staff_ops.StaffError) as caught:
            jobs.build_job(
                self.manager,
                name="Nope",
                command="shell",
                mode="once",
                run_at=timezone.now().isoformat(),
            )
        self.assertEqual(caught.exception.status, 403)
        self.assertIn("ULMG staff", caught.exception.message)


class ScheduledJobMcpIntegrationTests(TestCase):
    """Saved jobs and the status of runs the worker has recorded."""

    def setUp(self):
        hold_seeded_jobs()
        self.staff = make_owner("mcp-staff", staff=True)
        self.manager = make_owner("mcp-manager")

    def test_scheduling_a_one_off_saves_it_for_the_existing_worker(self):
        when = (timezone.now() - timedelta(minutes=5)).replace(microsecond=0)
        payload = jobs.schedule_job(
            self.staff,
            name="Saved once",
            command="shell",
            mode="once",
            args='-c "print(1)"',
            run_at=when,
        )
        job = models.ScheduledJob.objects.get(pk=payload["id"])
        self.assertEqual(job.name, "Saved once")
        self.assertEqual(job.mode, models.ScheduledJob.ONCE)
        self.assertEqual(job.next_run, when)
        self.assertTrue(job.enabled)
        self.assertFalse(job.is_running)
        self.assertEqual(job.runs.count(), 0)
        self.assertEqual(payload["mode"], "once")
        self.assertFalse(payload["is_running"])
        self.assertEqual(payload["runs"], [])

    def test_scheduling_a_recurring_job_saves_the_cron_rule(self):
        payload = jobs.schedule_job(
            self.staff,
            name="Saved nightly",
            command="deduplicate_playerstatseason",
            mode="recurring",
            cron="15 5 * * *",
            args="--dry-run",
        )
        job = models.ScheduledJob.objects.get(pk=payload["id"])
        self.assertEqual(job.mode, models.ScheduledJob.RECURRING)
        self.assertEqual(job.cron, "15 5 * * *")
        self.assertEqual(job.args, "--dry-run")
        self.assertEqual(job.command, "deduplicate_playerstatseason")
        local = timezone.localtime(job.next_run)
        self.assertEqual((local.hour, local.minute), (5, 15))
        self.assertEqual(job.runs.count(), 0)
        self.assertEqual(payload["cron"], "15 5 * * *")

    def test_status_reports_a_running_job_and_a_finished_job(self):
        now = timezone.now().replace(microsecond=0)
        running = models.ScheduledJob.objects.create(
            name="In flight",
            command="shell",
            mode=models.ScheduledJob.ONCE,
            run_at=now,
            next_run=now,
            enabled=True,
            is_running=True,
            last_status=models.JobRun.RUNNING,
            last_started=now,
        )
        models.JobRun.objects.create(
            job=running,
            status=models.JobRun.RUNNING,
            started_at=now,
        )
        finished_at = now - timedelta(minutes=10)
        finished = models.ScheduledJob.objects.create(
            name="All done",
            command="shell",
            mode=models.ScheduledJob.ONCE,
            run_at=finished_at,
            next_run=finished_at,
            enabled=False,
            is_running=False,
            last_status=models.JobRun.SUCCESS,
            last_started=finished_at,
            last_finished=now,
        )
        models.JobRun.objects.create(
            job=finished,
            status=models.JobRun.SUCCESS,
            started_at=finished_at,
            finished_at=now,
        )
        failed = models.ScheduledJob.objects.create(
            name="It failed",
            command="shell",
            mode=models.ScheduledJob.RECURRING,
            cron="0 * * * *",
            next_run=now + timedelta(hours=1),
            enabled=True,
            is_running=False,
            last_status=models.JobRun.FAILED,
            last_error="boom",
            last_started=finished_at,
            last_finished=now,
        )
        models.JobRun.objects.create(
            job=failed,
            status=models.JobRun.FAILED,
            started_at=finished_at,
            finished_at=now,
            error="boom",
        )

        payload = jobs.job_status(self.staff)
        by_name = {row["name"]: row for row in payload["jobs"]}

        self.assertTrue(by_name["In flight"]["is_running"])
        self.assertEqual(by_name["In flight"]["last_status"], "running")
        self.assertEqual(by_name["In flight"]["runs"][0]["status"], "running")
        self.assertIsNone(by_name["In flight"]["runs"][0]["finished_at"])

        self.assertFalse(by_name["All done"]["is_running"])
        self.assertEqual(by_name["All done"]["last_status"], "success")
        self.assertEqual(by_name["All done"]["runs"][0]["status"], "success")
        self.assertIsNotNone(by_name["All done"]["runs"][0]["finished_at"])

        self.assertEqual(by_name["It failed"]["last_status"], "failed")
        self.assertEqual(by_name["It failed"]["last_error"], "The job failed.")
        self.assertEqual(by_name["It failed"]["runs"][0]["status"], "failed")
        self.assertEqual(by_name["It failed"]["runs"][0]["error"], "The job failed.")
        self.assertNotIn("boom", json.dumps(payload))

        one = jobs.job_status(self.staff, job_id=running.pk)
        self.assertEqual([row["id"] for row in one["jobs"]], [running.pk])

    def test_a_stored_traceback_is_not_sent_to_the_client(self):
        now = timezone.now().replace(microsecond=0)
        traceback_text = (
            "Traceback (most recent call last):\n"
            '  File "/app/ulmg/scheduler.py", line 147, in run_job\n'
            "    call_command(job.command)\n"
            "RuntimeError: secret-internal-detail\n"
        )
        job = models.ScheduledJob.objects.create(
            name="Traced",
            command="shell",
            mode=models.ScheduledJob.ONCE,
            enabled=False,
            is_running=False,
            last_status=models.JobRun.FAILED,
            last_error=traceback_text,
            last_started=now,
            last_finished=now,
            next_run=now,
            run_at=now,
        )
        models.JobRun.objects.create(
            job=job,
            status=models.JobRun.FAILED,
            started_at=now,
            finished_at=now,
            error=traceback_text,
        )

        payload = jobs.job_status(self.staff, job_id=job.pk)
        rendered = json.dumps(payload)
        self.assertNotIn("Traceback", rendered)
        self.assertNotIn("/app/ulmg/scheduler.py", rendered)
        self.assertNotIn("secret-internal-detail", rendered)
        self.assertNotIn("call_command", rendered)
        row = payload["jobs"][0]
        self.assertEqual(row["last_error"], "The job failed.")
        self.assertEqual(row["runs"][0]["error"], "The job failed.")
        self.assertEqual(models.JobRun.objects.get(job=job).error, traceback_text)

    def test_a_missing_job_is_a_404_and_a_manager_cannot_read_status(self):
        with self.assertRaises(jobs.JobError) as missing:
            jobs.job_status(self.staff, job_id=999999)
        self.assertEqual(missing.exception.status, 404)

        with self.assertRaises(staff_ops.StaffError) as refused:
            jobs.job_status(self.manager)
        self.assertEqual(refused.exception.status, 403)

        with self.assertRaises(staff_ops.StaffError):
            jobs.schedule_job(
                self.manager,
                name="Nope",
                command="shell",
                mode="once",
                run_at=timezone.now(),
            )


class ScheduledJobMcpE2ETests(TestCase):
    """The JSON API, the staff MCP tools, and a tick of the existing worker."""

    def setUp(self):
        hold_seeded_jobs()
        self.staff = make_owner("e2e-staff", staff=True)
        self.manager = make_owner("e2e-manager")
        self.write_raw, self.write_token = models.OwnerAPIToken.create_token(
            self.staff, label="write", scope=models.OwnerAPIToken.SCOPE_READ_WRITE
        )
        self.read_raw, self.read_token = models.OwnerAPIToken.create_token(
            self.staff, label="read"
        )
        self.manager_raw, self.manager_token = models.OwnerAPIToken.create_token(
            self.manager, label="manager", scope=models.OwnerAPIToken.SCOPE_READ_WRITE
        )

    def _post(self, path, raw, body):
        kwargs = {"content_type": "application/json"}
        if raw is not None:
            kwargs["HTTP_AUTHORIZATION"] = f"Bearer {raw}"
        return self.client.post(path, data=json.dumps(body), **kwargs)

    def test_the_json_api_schedules_a_one_off_and_a_recurring_job(self):
        when = (timezone.now() + timedelta(hours=4)).replace(microsecond=0)
        denied = self._post("/api/mcp/v1/staff/jobs/", None, {"name": "Nope"})
        self.assertEqual(denied.status_code, 401)

        manager = self._post(
            "/api/mcp/v1/staff/jobs/",
            self.manager_raw,
            {
                "name": "Manager",
                "command": "shell",
                "mode": "once",
                "run_at": when.isoformat(),
            },
        )
        self.assertEqual(manager.status_code, 403)
        self.assertIn("ULMG staff", manager.json()["error"])

        readonly = self._post(
            "/api/mcp/v1/staff/jobs/",
            self.read_raw,
            {
                "name": "Read only",
                "command": "shell",
                "mode": "once",
                "run_at": when.isoformat(),
            },
        )
        self.assertEqual(readonly.status_code, 403)
        self.assertIn("read-only", readonly.json()["detail"])

        once = self._post(
            "/api/mcp/v1/staff/jobs/",
            self.write_raw,
            {
                "name": "HTTP once",
                "command": "shell",
                "mode": "once",
                "args": '-c "print(1)"',
                "run_at": when.isoformat(),
            },
        )
        self.assertEqual(once.status_code, 200, once.content)
        self.assertEqual(once.json()["mode"], "once")
        self.assertFalse(once.json()["is_running"])

        nightly = self._post(
            "/api/mcp/v1/staff/jobs/",
            self.write_raw,
            {
                "name": "HTTP nightly",
                "command": "shell",
                "mode": "recurring",
                "cron": "45 6 * * *",
            },
        )
        self.assertEqual(nightly.status_code, 200, nightly.content)
        self.assertEqual(nightly.json()["cron"], "45 6 * * *")
        saved = models.ScheduledJob.objects.get(name="HTTP nightly")
        local = timezone.localtime(saved.next_run)
        self.assertEqual((local.hour, local.minute), (6, 45))
        self.assertEqual(models.JobRun.objects.count(), 0)

        broken = self._post(
            "/api/mcp/v1/staff/jobs/",
            self.write_raw,
            {"name": "Broken", "command": "shell", "mode": "recurring", "cron": "nope"},
        )
        self.assertEqual(broken.status_code, 400)
        self.assertIn("cron", broken.json()["error"])

    def test_the_json_api_reads_running_and_finished_status(self):
        now = timezone.now().replace(microsecond=0)
        running = models.ScheduledJob.objects.create(
            name="HTTP running",
            command="shell",
            mode=models.ScheduledJob.ONCE,
            enabled=True,
            is_running=True,
            last_status=models.JobRun.RUNNING,
            last_started=now,
            next_run=now,
            run_at=now,
        )
        models.JobRun.objects.create(job=running, status=models.JobRun.RUNNING, started_at=now)
        done = models.ScheduledJob.objects.create(
            name="HTTP finished",
            command="shell",
            mode=models.ScheduledJob.ONCE,
            enabled=False,
            is_running=False,
            last_status=models.JobRun.SUCCESS,
            last_started=now - timedelta(minutes=2),
            last_finished=now,
            next_run=now,
            run_at=now,
        )
        models.JobRun.objects.create(
            job=done,
            status=models.JobRun.SUCCESS,
            started_at=now - timedelta(minutes=2),
            finished_at=now,
        )

        missing = self._post("/api/mcp/v1/staff/job-status/", None, {})
        self.assertEqual(missing.status_code, 401)

        manager = self._post("/api/mcp/v1/staff/job-status/", self.manager_raw, {})
        self.assertEqual(manager.status_code, 403)

        listed = self._post("/api/mcp/v1/staff/job-status/", self.read_raw, {})
        self.assertEqual(listed.status_code, 200, listed.content)
        by_name = {row["name"]: row for row in listed.json()["jobs"]}
        self.assertEqual(by_name["HTTP running"]["runs"][0]["status"], "running")
        self.assertTrue(by_name["HTTP running"]["is_running"])
        self.assertEqual(by_name["HTTP finished"]["runs"][0]["status"], "success")
        self.assertIsNotNone(by_name["HTTP finished"]["runs"][0]["finished_at"])
        self.assertFalse(by_name["HTTP finished"]["is_running"])

        one = self._post(
            "/api/mcp/v1/staff/job-status/",
            self.read_raw,
            {"job_id": done.pk},
        )
        self.assertEqual(one.status_code, 200, one.content)
        self.assertEqual([row["name"] for row in one.json()["jobs"]], ["HTTP finished"])

    async def test_staff_mcp_tools_schedule_and_read_status(self):
        mcp = build_mcp(toolset="staff")
        manager = build_mcp()
        staff_names = {tool.name for tool in await mcp.list_tools()}
        manager_names = {tool.name for tool in await manager.list_tools()}
        self.assertIn("staff_schedule_job", staff_names)
        self.assertIn("staff_job_status", staff_names)
        self.assertNotIn("staff_schedule_job", manager_names)
        self.assertNotIn("staff_job_status", manager_names)

        when = (timezone.now() + timedelta(days=1)).replace(microsecond=0)
        refused = await _call(
            mcp,
            self.manager,
            self.manager_token,
            "staff_schedule_job",
            {
                "name": "From a manager",
                "command": "shell",
                "mode": "once",
                "run_at": when.isoformat(),
            },
        )
        self.assertEqual(refused["status"], 403)
        self.assertIn("ULMG staff", refused["error"])

        readonly = await _call(
            mcp,
            self.staff,
            self.read_token,
            "staff_schedule_job",
            {
                "name": "From a read key",
                "command": "shell",
                "mode": "once",
                "run_at": when.isoformat(),
            },
        )
        self.assertEqual(readonly["status"], 403)
        self.assertIn("read-only", readonly["detail"])

        once = await _call(
            mcp,
            self.staff,
            self.write_token,
            "staff_schedule_job",
            {
                "name": "Tool once",
                "command": "shell",
                "mode": "once",
                "run_at": when.isoformat(),
            },
        )
        self.assertEqual(once["name"], "Tool once")
        self.assertEqual(once["mode"], "once")
        self.assertFalse(once["is_running"])

        nightly = await _call(
            mcp,
            self.staff,
            self.write_token,
            "staff_schedule_job",
            {
                "name": "Tool nightly",
                "command": "shell",
                "mode": "recurring",
                "cron": "5 7 * * *",
            },
        )
        self.assertEqual(nightly["mode"], "recurring")
        self.assertEqual(nightly["cron"], "5 7 * * *")

        now = timezone.now().replace(microsecond=0)
        running = await sync_create_running(now)
        status = await _call(mcp, self.staff, self.read_token, "staff_job_status", {})
        by_name = {row["name"]: row for row in status["jobs"]}
        self.assertEqual(by_name["Tool once"]["runs"], [])
        self.assertEqual(by_name[running]["runs"][0]["status"], "running")
        self.assertTrue(by_name[running]["is_running"])
        self.assertIn("Tool nightly", by_name)

        one = await _call(
            mcp,
            self.staff,
            self.read_token,
            "staff_job_status",
            {"job_id": by_name["Tool once"]["id"]},
        )
        self.assertEqual([row["name"] for row in one["jobs"]], ["Tool once"])

    def test_the_existing_worker_runs_a_scheduled_one_off(self):
        when = (timezone.now() - timedelta(minutes=1)).replace(microsecond=0)
        created = self._post(
            "/api/mcp/v1/staff/jobs/",
            self.write_raw,
            {
                "name": "MCP shell",
                "command": "shell",
                "mode": "once",
                "args": '-c "print(\'MCP-OK\')"',
                "run_at": when.isoformat(),
            },
        )
        self.assertEqual(created.status_code, 200, created.content)
        self.assertEqual(models.JobRun.objects.count(), 0)

        run_due_jobs()

        job = models.ScheduledJob.objects.get(name="MCP shell")
        self.assertEqual(job.runs.count(), 1)
        self.assertEqual(job.runs.get().status, models.JobRun.SUCCESS)
        self.assertIn("MCP-OK", job.runs.get().stdout)
        self.assertFalse(job.is_running)
        self.assertFalse(job.enabled)
        self.assertEqual(
            models.JobRun.objects.exclude(job__name="MCP shell").count(),
            0,
        )

        status = self._post(
            "/api/mcp/v1/staff/job-status/",
            self.read_raw,
            {"job_id": job.pk},
        )
        self.assertEqual(status.status_code, 200, status.content)
        row = status.json()["jobs"][0]
        self.assertEqual(row["last_status"], "success")
        self.assertFalse(row["is_running"])
        self.assertEqual(row["runs"][0]["status"], "success")
        self.assertIsNotNone(row["runs"][0]["finished_at"])


def sync_create_running(now):
    """An open run, so the tool test can read a job that is still running."""
    from asgiref.sync import sync_to_async

    def create():
        job = models.ScheduledJob.objects.create(
            name="Tool running",
            command="shell",
            mode=models.ScheduledJob.ONCE,
            enabled=True,
            is_running=True,
            last_status=models.JobRun.RUNNING,
            last_started=now,
            next_run=now,
            run_at=now,
        )
        models.JobRun.objects.create(job=job, status=models.JobRun.RUNNING, started_at=now)
        return job.name

    return sync_to_async(create)()
