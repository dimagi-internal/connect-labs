from django.contrib.postgres.operations import AddIndexConcurrently
from django.db import migrations, models


class Migration(migrations.Migration):
    # CONCURRENTLY cannot run inside a transaction, and builds without blocking
    # the pulse ingest's writes while it runs.
    atomic = False

    dependencies = [
        ("pulse", "0034_drop_retired_beat_rows"),
    ]

    operations = [
        AddIndexConcurrently(
            model_name="pulseevent",
            index=models.Index(
                fields=["worker_hash", "field_ts"],
                include=["sync_ts", "lon", "country", "opportunity_id"],
                name="pulseevent_worker_seq",
            ),
        ),
        AddIndexConcurrently(
            model_name="pulseevent",
            index=models.Index(fields=["org_slug", "sync_ts"], name="pulseevent_org_sync"),
        ),
    ]
