# ABOUTME: League settings name the MLB season for the starter relief rule, and whether it is on.
# ABOUTME: The season defaults to 2026 and the rule defaults on. Existing rows get those defaults.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("ulmg", "0127_exhibition_game"),
    ]

    operations = [
        migrations.AddField(
            model_name="leaguesettings",
            name="relief_eligibility_season",
            field=models.PositiveIntegerField(
                default=2026,
                help_text="MLB season whose starts and relief innings decide whether a starter may relieve.",
                verbose_name="Relief eligibility season",
            ),
        ),
        migrations.AddField(
            model_name="leaguesettings",
            name="starter_relief_rule",
            field=models.BooleanField(
                default=True,
                help_text=(
                    "On, a starter with no relief innings in that season can only start. "
                    "Off, any starter may relieve under the usual innings rules."
                ),
                verbose_name="Starter relief rule",
            ),
        ),
    ]
