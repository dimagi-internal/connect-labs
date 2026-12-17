from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("solicitations", "0034_screen_decision")]

    operations = [
        migrations.AddField(
            model_name="solicitation",
            name="followup_sent",
            field=models.JSONField(blank=True, default=dict),
        ),
    ]
