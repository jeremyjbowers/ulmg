# ABOUTME: A half plan names one starter as its MIRP.
# ABOUTME: The same player is not the MIRP in both halves.

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("ulmg", "0129_starter_relief_window"),
    ]

    operations = [
        migrations.AddField(
            model_name="halfplan",
            name="starter_mirp",
            field=models.ForeignKey(
                blank=True,
                help_text=(
                    "One starter who has not pitched in relief in the last three seasons. "
                    "He may relieve this half. A player can be the MIRP for one half only."
                ),
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="+",
                to="ulmg.player",
                verbose_name="Starter MIRP",
            ),
        ),
    ]
