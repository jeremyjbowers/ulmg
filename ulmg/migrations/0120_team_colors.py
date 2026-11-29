# ABOUTME: TeamColor rows, two to five per club, edited as inlines on the team.
# ABOUTME: Seeds each existing club from its MLB colors, or from the park's club.

import django.core.validators
import django.db.models.deletion
from django.db import migrations, models


def seed_colors(apps, schema_editor):
    from ulmg.team_colors import seed_team_colors

    seed_team_colors(apps)


class Migration(migrations.Migration):

    dependencies = [
        ('ulmg', '0119_league_platoon_line'),
    ]

    operations = [
        migrations.CreateModel(
            name='TeamColor',
            fields=[
                ('id', models.AutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('active', models.BooleanField(default=True)),
                ('created', models.DateTimeField(auto_now_add=True, null=True)),
                ('last_modified', models.DateTimeField(auto_now=True, null=True)),
                ('name', models.CharField(max_length=64)),
                ('hex', models.CharField(help_text='A hex color, like #CE1141.', max_length=7, validators=[django.core.validators.RegexValidator('^#[0-9A-Fa-f]{6}$', 'Use a hex color like #CE1141.')])),
                ('sort_order', models.PositiveSmallIntegerField(help_text='1 is the first color. A club has slots 1 through 5.', validators=[django.core.validators.MinValueValidator(1), django.core.validators.MaxValueValidator(5)])),
                ('team', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='colors', to='ulmg.team')),
            ],
            options={
                'ordering': ['sort_order', 'id'],
                'constraints': [models.UniqueConstraint(fields=('team', 'sort_order'), name='unique_team_color_slot'), models.CheckConstraint(condition=models.Q(('sort_order__gte', 1), ('sort_order__lte', 5)), name='team_color_slot_between_1_and_5')],
            },
        ),
        migrations.RunPython(seed_colors, migrations.RunPython.noop),
    ]
