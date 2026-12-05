from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("microplans", "0010_followup_visit"),
    ]

    operations = [
        migrations.AddField(
            model_name="followupvisit",
            name="enumerator",
            field=models.CharField(blank=True, default="", max_length=200),
        ),
    ]
