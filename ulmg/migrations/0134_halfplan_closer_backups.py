# ABOUTME: Adds backup closers to a half plan: arms the computer uses, in order, when the closer has no innings or rest left.
# ABOUTME: Stored as player ids, like single-inning and multi-inning relief.

import django.contrib.postgres.fields
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("ulmg", "0133_halfplan_lineup_fills"),
    ]

    operations = [
        migrations.AddField(
            model_name="halfplan",
            name="closer_backups",
            field=django.contrib.postgres.fields.ArrayField(
                base_field=models.IntegerField(), blank=True, default=list, size=None
            ),
        ),
    ]
