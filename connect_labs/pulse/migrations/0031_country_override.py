"""Countries set by hand for opportunities whose visits carry no GPS (``PulseCountryOverride``).

Seeded with the two the cost-effectiveness ranking was missing (2026-12-02): 732, Girl Nurture's Child Health Campaign
in the "Founders Pledge CHC Program | Zambia" programme, and 675, Global Health Innovations' Kangaroo Care in "ECF KMC
Kenya [Roll-Out]". Both hold thousands of stored visits and not one GPS point.
"""

from django.db import migrations, models

SEED = [
    (732, "ZM", 'No GPS on any of its 3,008 visits; its programme is "Founders Pledge CHC Program | Zambia"'),
    (675, "KE", 'No GPS on any of its 505 visits; its programme is "ECF KMC Kenya [Roll-Out]"'),
]


def seed(apps, schema_editor):
    Override = apps.get_model("pulse", "PulseCountryOverride")
    for opp, country, note in SEED:
        Override.objects.update_or_create(
            opportunity_id=opp, defaults={"country": country, "note": note, "set_by": "jjackson@dimagi.com (via ACE)"}
        )


def unseed(apps, schema_editor):
    apps.get_model("pulse", "PulseCountryOverride").objects.filter(opportunity_id__in=[o for o, _, _ in SEED]).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("pulse", "0030_forget_deleted_ledger_sheet"),
    ]

    operations = [
        migrations.CreateModel(
            name="PulseCountryOverride",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("opportunity_id", models.IntegerField(unique=True)),
                ("country", models.CharField(help_text="ISO alpha-2, e.g. ZM", max_length=2)),
                ("note", models.CharField(help_text="Why: the evidence for the country", max_length=300)),
                ("set_by", models.CharField(blank=True, max_length=120)),
                ("set_at", models.DateTimeField(auto_now=True)),
            ],
        ),
        migrations.RunPython(seed, unseed, hints={"run_on_secondary": False}),
    ]
