"""Visit cursors record the warehouse reconcile's progress (connect_labs/warehouse/reconcile.py)."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("pulse", "0032_service_override")]

    operations = [
        migrations.AddField("pulsecursor", "reconciled_at", models.DateTimeField(blank=True, null=True)),
        migrations.AddField("pulsecursor", "reconcile_started_at", models.DateTimeField(blank=True, null=True)),
        migrations.AddField("pulsecursor", "reconcile_from_id", models.BigIntegerField(blank=True, null=True)),
        migrations.AddField("pulsecursor", "reconcile_held_max", models.BigIntegerField(blank=True, null=True)),
    ]
