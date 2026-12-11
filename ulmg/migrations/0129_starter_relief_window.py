# ABOUTME: The starter relief rule reads the three MLB seasons ending at the card season it names.
# ABOUTME: Help text only. The columns and their defaults stay as they are.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("ulmg", "0128_starter_relief_rule"),
    ]

    operations = [
        migrations.AlterField(
            model_name="leaguesettings",
            name="relief_eligibility_season",
            field=models.PositiveIntegerField(
                default=2026,
                help_text=(
                    "The card season the starter relief rule applies to. "
                    "The rule reads the three MLB seasons ending then, the same window as position qualification."
                ),
                verbose_name="Relief eligibility season",
            ),
        ),
        migrations.AlterField(
            model_name="leaguesettings",
            name="starter_relief_rule",
            field=models.BooleanField(
                default=True,
                help_text=(
                    "On, a starter with no relief appearance in those three seasons can only start "
                    "and is left out of the bullpen. Off, any starter may relieve under the usual innings rules."
                ),
                verbose_name="Starter relief rule",
            ),
        ),
    ]
