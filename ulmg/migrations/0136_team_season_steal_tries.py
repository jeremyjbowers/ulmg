# ABOUTME: Adds a club's times on first and steal tries at second and at third to its season record.
# ABOUTME: The site turns them into the club's own steal rates, which the engine measures against MLB's at each base.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("ulmg", "0135_halfplan_away_lineups"),
    ]

    operations = [
        migrations.AddField(
            model_name="teamseasonrecord",
            name="second_steal_tries",
            field=models.IntegerField(default=0),
        ),
        migrations.AddField(
            model_name="teamseasonrecord",
            name="third_steal_tries",
            field=models.IntegerField(default=0),
        ),
        migrations.AddField(
            model_name="teamseasonrecord",
            name="times_on_first",
            field=models.IntegerField(default=0),
        ),
    ]
