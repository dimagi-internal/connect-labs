from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("supply_chain", "0077_receipt_received_by"),
    ]

    operations = [
        migrations.AddField(
            model_name="consignment",
            name="received_by",
            field=models.CharField(blank=True, db_default="", default="", max_length=120),
        ),
        migrations.AddField(
            model_name="consignment",
            name="shortfall_reason",
            field=models.CharField(blank=True, db_default="", default="", max_length=255),
        ),
    ]
