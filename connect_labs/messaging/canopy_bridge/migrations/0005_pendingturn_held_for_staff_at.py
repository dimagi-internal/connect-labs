from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("canopy_bridge", "0004_pendingturn_cancelled"),
    ]

    operations = [
        migrations.AddField(
            model_name="pendingturn",
            name="held_for_staff_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
