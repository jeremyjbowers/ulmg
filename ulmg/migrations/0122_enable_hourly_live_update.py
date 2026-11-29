# ABOUTME: Turns on the hourly live_update job.
# ABOUTME: That job is the roster and stat refresh the ulmg-liveup worker used to run.

from django.db import migrations
from django.utils import timezone


def enable_hourly_live_update(apps, schema_editor):
    ScheduledJob = apps.get_model("ulmg", "ScheduledJob")
    jobs = list(
        ScheduledJob.objects.filter(name="Hourly live update", command="live_update")
    )
    if not jobs:
        ScheduledJob.objects.create(
            name="Hourly live update",
            command="live_update",
            args="",
            mode="recurring",
            cron="0 * * * *",
            enabled=True,
            is_running=False,
            max_runtime_minutes=180,
            next_run=timezone.now(),
        )
        return
    for job in jobs:
        job.enabled = True
        if job.next_run is None:
            job.next_run = timezone.now()
        job.save()


def disable_hourly_live_update(apps, schema_editor):
    ScheduledJob = apps.get_model("ulmg", "ScheduledJob")
    ScheduledJob.objects.filter(name="Hourly live update", command="live_update").update(
        enabled=False
    )


class Migration(migrations.Migration):

    dependencies = [
        ("ulmg", "0121_team_logo"),
    ]

    operations = [
        migrations.RunPython(enable_hourly_live_update, disable_hourly_live_update),
    ]
