from django.contrib.postgres.operations import AddIndexConcurrently
from django.db import migrations, models


class Migration(migrations.Migration):
    # CONCURRENTLY cannot run inside a transaction, and builds without blocking
    # writes to labs_raw_visit_cache (13 GB) while it runs.
    atomic = False

    dependencies = [
        ("labs", "0045_drop_retired_schedules"),
    ]

    operations = [
        AddIndexConcurrently(
            model_name="rawvisitcache",
            index=models.Index(
                condition=models.Q(images_fetched=True),
                fields=["opportunity_id", "pipeline_id", "visit_count"],
                name="raw_visit_images_fetched",
            ),
        ),
    ]
