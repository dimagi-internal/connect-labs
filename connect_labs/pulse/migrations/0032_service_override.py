"""Delivery types set by hand where Connect's is wrong for the work (``PulseServiceOverride``).

Seeded with 263, Solina's "Child Health Campaign - Solina August 2024 (New)": a Child Health Campaign in Nigeria, 5,000
children, that Connect records under the "Legacy Real Program" as a non-managed opportunity, so no model valued it
(Jonathan, 2026-12-02). Its sibling 211 has no spend or reach and is left as Connect has it.
"""

from django.db import migrations, models

SEED = [
    (263, "chc", 'A Child Health Campaign (its name, 5,000 children) recorded by Connect as "non-managed-opportunity"')
]


def seed(apps, schema_editor):
    Override = apps.get_model("pulse", "PulseServiceOverride")
    Opp = apps.get_model("pulse", "PulseOpportunity")
    for opp, service, note in SEED:
        Override.objects.update_or_create(
            opportunity_id=opp,
            defaults={"service_slug": service, "note": note, "set_by": "jjackson@dimagi.com (via ACE)"},
        )
        Opp.objects.filter(opportunity_id=opp).update(service_slug=service)


def unseed(apps, schema_editor):
    apps.get_model("pulse", "PulseServiceOverride").objects.filter(opportunity_id__in=[o for o, _, _ in SEED]).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("pulse", "0031_country_override"),
    ]

    operations = [
        migrations.CreateModel(
            name="PulseServiceOverride",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("opportunity_id", models.IntegerField(unique=True)),
                ("service_slug", models.CharField(help_text="e.g. chc, mbw, kmc", max_length=48)),
                ("note", models.CharField(help_text="Why: the evidence for the type", max_length=300)),
                ("set_by", models.CharField(blank=True, max_length=120)),
                ("set_at", models.DateTimeField(auto_now=True)),
            ],
        ),
        migrations.RunPython(seed, unseed, hints={"run_on_secondary": False}),
    ]
