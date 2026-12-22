import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("supply_chain", "0075_quality_test"),
    ]

    operations = [
        migrations.AddField(
            model_name="document",
            name="consignment",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="documents",
                to="supply_chain.consignment",
            ),
        ),
    ]
