# ABOUTME: Stores the computer manager's four rates on the half plan.
# ABOUTME: Each one starts at average. Steal attempts use the 2024 major-league rate.

from django.db import migrations, models


TENDENCY = [
    ("much_less", "Much less"),
    ("less", "Less"),
    ("bit_less", "A bit less"),
    ("average", "Average"),
    ("bit_more", "A bit more"),
    ("more", "More"),
    ("much_more", "Much more"),
]


def _rate(name):
    return migrations.AddField(
        model_name="halfplan",
        name=name,
        field=models.CharField(choices=TENDENCY, default="average", max_length=12),
    )


class Migration(migrations.Migration):

    dependencies = [
        ("ulmg", "0122_enable_hourly_live_update"),
    ]

    operations = [
        _rate("pinch_rate"),
        _rate("defense_rate"),
        _rate("steal_rate"),
        _rate("extra_base_rate"),
    ]
