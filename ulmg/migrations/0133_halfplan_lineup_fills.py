# ABOUTME: Adds the half plan's fill-ins under the lineup cards' capped starters.
# ABOUTME: Every plan starts with none, so its cards play as filed.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("ulmg", "0132_halfplan_hold_runner"),
    ]

    operations = [
        migrations.AddField(
            model_name="halfplan",
            name="lineup_fills",
            field=models.JSONField(blank=True, default=dict),
        ),
    ]
