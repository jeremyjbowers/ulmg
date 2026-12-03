# ABOUTME: Each reliever can keep his own hook on the half plan.
# ABOUTME: An empty map means every reliever uses a normal hook.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("ulmg", "0125_load_2027_projections_job"),
    ]

    operations = [
        migrations.AddField(
            model_name="halfplan",
            name="reliever_hooks",
            field=models.JSONField(blank=True, default=dict),
        ),
    ]
