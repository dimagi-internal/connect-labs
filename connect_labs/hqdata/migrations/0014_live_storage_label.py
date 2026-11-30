from django.db import migrations, models


class Migration(migrations.Migration):
    """Relabel the ``live`` storage choice to what it does. Choices only: no schema change."""

    dependencies = [
        ("hqdata", "0013_drop_campaign_records"),
    ]

    operations = [
        migrations.AlterField(
            model_name="hqproject",
            name="storage_mode",
            field=models.CharField(
                choices=[
                    ("live", "Live: fetched when asked, kept until the project is removed"),
                    ("persistent", "Persistent: kept and refreshed on a schedule"),
                ],
                default="live",
                max_length=16,
            ),
        ),
    ]
