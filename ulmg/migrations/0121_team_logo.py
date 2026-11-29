# ABOUTME: An optional SVG logo on each team, uploaded later.
# ABOUTME: Depends on the color migration so the two changes stay one leaf.

import ulmg.team_logo
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('ulmg', '0120_team_colors'),
    ]

    operations = [
        migrations.AddField(
            model_name='team',
            name='logo',
            field=models.FileField(blank=True, help_text='SVG logo. Leave this empty until the art is ready.', storage=ulmg.team_logo.team_logo_storage, upload_to=ulmg.team_logo.logo_upload_to, validators=[ulmg.team_logo.validate_team_logo]),
        ),
    ]
