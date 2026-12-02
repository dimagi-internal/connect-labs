# Added bare and nullable, which rewrites nothing: the table is large and read by every pipeline.

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("labs", "0043_incremental_slots"),
    ]

    operations = [
        migrations.AddField(
            model_name="rawvisitcache",
            name="content_hash",
            field=models.CharField(blank=True, max_length=64, null=True),
        ),
    ]
