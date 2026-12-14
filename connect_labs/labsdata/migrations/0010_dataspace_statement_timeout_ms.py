from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("labsdata", "0009_dictionary_scan_on_worker"),
    ]

    operations = [
        migrations.AddField(
            model_name="dataspace",
            name="statement_timeout_ms",
            field=models.PositiveIntegerField(blank=True, null=True),
        ),
    ]
