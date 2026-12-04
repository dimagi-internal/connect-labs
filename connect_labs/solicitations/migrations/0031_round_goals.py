from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("solicitations", "0030_geography_links"),
    ]

    operations = [
        migrations.AddField(
            model_name="solicitation",
            name="goals",
            field=models.JSONField(blank=True, default=dict),
        ),
    ]
