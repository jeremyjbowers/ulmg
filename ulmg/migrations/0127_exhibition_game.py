# ABOUTME: An exhibition game is stored with the schedule but marked so the season skips it.
# ABOUTME: The flag defaults off, so every game already on the schedule still counts.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("ulmg", "0126_halfplan_reliever_hooks"),
    ]

    operations = [
        migrations.AddField(
            model_name="schedulegame",
            name="exhibition",
            field=models.BooleanField(default=False),
        ),
    ]
