import django.db.models.deletion
import django.utils.timezone
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("solicitations", "0031_round_goals"),
    ]

    operations = [
        migrations.CreateModel(
            name="AreaChoiceLabel",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                (
                    "label",
                    models.CharField(
                        choices=[
                            ("data", "Cites data or evidence"),
                            ("need", "Names a need, no evidence"),
                            ("other", "Other reasons"),
                        ],
                        max_length=8,
                    ),
                ),
                ("reason", models.CharField(blank=True, default="", max_length=500)),
                ("answer_hash", models.CharField(max_length=64)),
                ("model", models.CharField(blank=True, default="", max_length=100)),
                ("labelled_at", models.DateTimeField(default=django.utils.timezone.now)),
                (
                    "response",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="area_choice_label",
                        to="solicitations.solicitationresponse",
                    ),
                ),
            ],
        ),
    ]
