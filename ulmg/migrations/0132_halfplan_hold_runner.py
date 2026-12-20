# ABOUTME: Adds the half plan's hold on a runner at first: auto, hold, hold tight or play behind.
# ABOUTME: Every plan starts at auto, the computer's read of each runner.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("ulmg", "0131_sutter_health_park"),
    ]

    operations = [
        migrations.AddField(
            model_name="halfplan",
            name="hold_runner",
            field=models.CharField(
                choices=[
                    ("auto", "By the runner"),
                    ("hold", "Hold"),
                    ("tight", "Hold tight"),
                    ("behind", "Play behind"),
                ],
                default="auto",
                max_length=6,
            ),
        ),
    ]
