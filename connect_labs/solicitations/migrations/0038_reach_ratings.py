from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("solicitations", "0037_backfill_targeting_from_service_areas")]

    operations = [
        migrations.AddField(
            model_name="orgserviceareas",
            name="reach",
            field=models.JSONField(blank=True, default=list),
        ),
        migrations.AddField(
            model_name="targetingsubmission",
            name="reach",
            field=models.JSONField(blank=True, default=list),
        ),
        migrations.AddField(
            model_name="solicitationresponse",
            name="service_area_reach",
            field=models.JSONField(blank=True, default=list),
        ),
    ]
