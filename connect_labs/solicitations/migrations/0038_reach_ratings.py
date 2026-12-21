"""How easy each place an organisation works in is to reach (`solicitations/reach.py`).

``db_default`` as well as ``default``: during a deploy the old revision still inserts
rows without these columns, so the database must fill them itself.
"""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("solicitations", "0037_backfill_targeting_from_service_areas")]

    operations = [
        migrations.AddField(
            model_name="orgserviceareas",
            name="reach",
            field=models.JSONField(blank=True, db_default=[], default=list),
        ),
        migrations.AddField(
            model_name="targetingsubmission",
            name="reach",
            field=models.JSONField(blank=True, db_default=[], default=list),
        ),
        migrations.AddField(
            model_name="solicitationresponse",
            name="service_area_reach",
            field=models.JSONField(blank=True, db_default=[], default=list),
        ),
    ]
