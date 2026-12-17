# ABOUTME: Schedules one-off and recurring jobs on the existing ScheduledJob rows.
# ABOUTME: The worker in bin/run_scheduled_jobs.sh runs them. This module does not.
from datetime import datetime

from django.core.exceptions import ValidationError
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from ulmg import models
from ulmg.mcp_app.staff import require_staff
from ulmg.scheduler import following_run


class JobError(Exception):
    """A schedule or status call that the commissioner should fix and retry."""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.message = message
        self.status = status


def build_job(
    owner,
    *,
    name,
    command,
    mode,
    args="",
    cron="",
    run_at=None,
    enabled=True,
    max_runtime_minutes=180,
):
    """An unsaved job that passed the same checks as the admin form."""
    require_staff(owner)
    if mode not in (models.ScheduledJob.ONCE, models.ScheduledJob.RECURRING):
        raise JobError("mode: Choose recurring or one-off.")
    if enabled is None:
        enabled = True
    elif not isinstance(enabled, bool):
        raise JobError("enabled: Choose true or false.")
    if max_runtime_minutes is None:
        max_runtime_minutes = 180
    elif isinstance(max_runtime_minutes, bool) or not isinstance(max_runtime_minutes, int):
        raise JobError("max_runtime_minutes: Enter a positive number of minutes.")

    parsed_run_at = _as_aware(run_at) if mode == models.ScheduledJob.ONCE else None
    job = models.ScheduledJob(
        name=_text(name),
        command=_text(command),
        args=_text(args),
        mode=mode,
        cron="" if mode == models.ScheduledJob.ONCE else _text(cron),
        run_at=parsed_run_at,
        enabled=enabled,
        is_running=False,
        max_runtime_minutes=max_runtime_minutes,
    )
    try:
        job.full_clean()
    except ValidationError as exc:
        raise JobError(_validation_message(exc)) from exc
    if job.mode == models.ScheduledJob.ONCE:
        job.next_run = job.run_at
    else:
        job.next_run = following_run(job.cron)
    return job


def schedule_job(owner, **kwargs):
    """Save a job for the next tick of the existing scheduler."""
    job = build_job(owner, **kwargs)
    job.save()
    return _job_payload(job, runs=[])


def job_status(owner, *, job_id=None):
    """Running and finished jobs, with the latest runs on each."""
    require_staff(owner)
    queryset = models.ScheduledJob.objects.all().order_by("name", "id")
    if job_id not in (None, ""):
        try:
            pk = int(job_id)
        except (TypeError, ValueError):
            raise JobError("job_id: A job id is a number.")
        jobs = list(queryset.filter(pk=pk))
        if not jobs:
            raise JobError(f"No scheduled job with id {pk}.", status=404)
    else:
        jobs = list(queryset)
    runs = _runs_by_job([job.pk for job in jobs])
    return {"jobs": [_job_payload(job, runs=runs.get(job.pk, [])) for job in jobs]}


def _text(value):
    if value is None:
        return ""
    return str(value).strip()


def _as_aware(value):
    if value in (None, ""):
        return None
    if isinstance(value, str):
        parsed = parse_datetime(value.strip())
        if parsed is None:
            raise JobError("run_at: A one-off job needs a time to run.")
        value = parsed
    if not isinstance(value, datetime):
        raise JobError("run_at: A one-off job needs a time to run.")
    if timezone.is_naive(value):
        return timezone.make_aware(value, timezone.get_current_timezone())
    return value


def _validation_message(exc):
    if getattr(exc, "message_dict", None):
        parts = []
        for field, messages in exc.message_dict.items():
            for message in messages:
                parts.append(f"{field}: {message}")
        return " ".join(parts)
    return "; ".join(exc.messages)


def _iso(value):
    if value is None:
        return None
    return value.isoformat()


def _client_error(status):
    """A failed run's stored log can be a traceback. The client gets a fixed sentence."""
    if status == models.JobRun.FAILED:
        return "The job failed."
    return ""


def _run_payload(run):
    return {
        "id": run.pk,
        "status": run.status,
        "started_at": _iso(run.started_at),
        "finished_at": _iso(run.finished_at),
        "error": _client_error(run.status),
    }


def _job_payload(job, *, runs):
    return {
        "id": job.pk,
        "name": job.name,
        "command": job.command,
        "args": job.args,
        "mode": job.mode,
        "cron": job.cron,
        "run_at": _iso(job.run_at),
        "enabled": job.enabled,
        "is_running": job.is_running,
        "max_runtime_minutes": job.max_runtime_minutes,
        "next_run": _iso(job.next_run),
        "last_started": _iso(job.last_started),
        "last_finished": _iso(job.last_finished),
        "last_status": job.last_status,
        "last_error": _client_error(job.last_status),
        "runs": [_run_payload(run) for run in runs],
    }


def _runs_by_job(job_ids):
    grouped = {pk: [] for pk in job_ids}
    if not job_ids:
        return grouped
    rows = models.JobRun.objects.filter(job_id__in=job_ids).order_by("-started_at", "-id")
    for run in rows:
        bucket = grouped[run.job_id]
        if len(bucket) < 20:
            bucket.append(run)
    return grouped
