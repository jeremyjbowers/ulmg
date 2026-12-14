# ABOUTME: Stores Sutter Health Park's Statcast factors on its Venue.
# ABOUTME: Points the Highlanders' home field at that park when the club is already in the database.

from django.db import migrations


def give_nyh_sutter_health_park(apps, schema_editor):
    Team = apps.get_model("ulmg", "Team")
    if not Team.objects.filter(abbreviation="NYH").exists():
        return
    from ulmg.park_factors import store_sutter_health_park

    store_sutter_health_park(venue_model=apps.get_model("ulmg", "Venue"), team_model=Team)


def take_sutter_health_park_back(apps, schema_editor):
    Team = apps.get_model("ulmg", "Team")
    Venue = apps.get_model("ulmg", "Venue")
    venue = Venue.objects.filter(mlb_venue_id="2529").order_by("pk").first()
    if venue is None:
        return
    Team.objects.filter(abbreviation="NYH", home_field_id=venue.pk).update(home_field_id=None)
    if Team.objects.filter(home_field_id=venue.pk).exists():
        return
    Venue.objects.filter(pk=venue.pk, team__abbreviation="NYH").update(team_id=None)
    Venue.objects.filter(pk=venue.pk).delete()


class Migration(migrations.Migration):

    dependencies = [
        ("ulmg", "0130_halfplan_starter_mirp"),
    ]

    operations = [
        migrations.RunPython(give_nyh_sutter_health_park, take_sutter_health_park_back),
    ]
