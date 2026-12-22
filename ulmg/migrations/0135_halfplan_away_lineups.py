# ABOUTME: Adds remaining-away lineup cards to a half plan, vs left-handed and vs right-handed pitching.
# ABOUTME: Empty cards leave road games on the half lineups, which home games keep playing.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("ulmg", "0134_halfplan_closer_backups"),
    ]

    operations = [
        migrations.AddField(
            model_name="halfplan",
            name="away_lineup_vs_lhp",
            field=models.JSONField(blank=True, default=list),
        ),
        migrations.AddField(
            model_name="halfplan",
            name="away_lineup_vs_rhp",
            field=models.JSONField(blank=True, default=list),
        ),
    ]
