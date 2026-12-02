# ABOUTME: Queues a one-off job that loads the 2027 projection CSVs.
# ABOUTME: The scheduler runs it once, then turns the job off.

from django.db import migrations
from django.utils import timezone


def queue_projection_load(apps, schema_editor):
    ScheduledJob = apps.get_model("ulmg", "ScheduledJob")
    if ScheduledJob.objects.filter(name="Load 2027 projections").exists():
        return
    now = timezone.now()
    ScheduledJob.objects.create(
        name="Load 2027 projections",
        command="load_projections",
        args="data/projections",
        mode="once",
        cron="",
        run_at=now,
        enabled=True,
        is_running=False,
        max_runtime_minutes=180,
        next_run=now,
    )


def unqueue_projection_load(apps, schema_editor):
    ScheduledJob = apps.get_model("ulmg", "ScheduledJob")
    ScheduledJob.objects.filter(name="Load 2027 projections").delete()


class Migration(migrations.Migration):

    dependencies = [
        ("ulmg", "0124_projection_classifications"),
    ]

    operations = [
        migrations.RunPython(queue_projection_load, unqueue_projection_load),
    ]
