from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("microplans", "0011_followup_visit_enumerator"),
    ]

    operations = [
        migrations.AddField(
            model_name="followupvisit",
            name="started_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
