import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("solicitations", "0032_area_choice_label"),
    ]

    operations = [
        migrations.AddField(
            model_name="solicitation",
            name="followup_forms",
            field=models.JSONField(blank=True, default=list),
        ),
        migrations.CreateModel(
            name="SolicitationFollowup",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("form_key", models.CharField(max_length=60)),
                ("program", models.CharField(blank=True, default="", max_length=200)),
                ("source_row", models.IntegerField()),
                ("submitted_at", models.DateTimeField(blank=True, null=True)),
                ("org_name", models.CharField(blank=True, default="", max_length=300)),
                ("email", models.CharField(blank=True, default="", max_length=500)),
                ("answers", models.JSONField(blank=True, default=dict)),
                (
                    "match_state",
                    models.CharField(
                        choices=[
                            ("unmatched", "not linked to an applicant"),
                            ("email", "linked by email"),
                            ("organisation", "linked by organisation"),
                        ],
                        default="unmatched",
                        max_length=12,
                    ),
                ),
                ("match_basis", models.CharField(blank=True, default="", max_length=300)),
                ("imported_at", models.DateTimeField(auto_now=True)),
                (
                    "response",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="followups",
                        to="solicitations.solicitationresponse",
                    ),
                ),
                (
                    "solicitation",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="followups",
                        to="solicitations.solicitation",
                    ),
                ),
            ],
            options={"ordering": ["submitted_at", "form_key", "source_row"]},
        ),
        migrations.AddConstraint(
            model_name="solicitationfollowup",
            constraint=models.UniqueConstraint(
                fields=("solicitation", "form_key", "source_row"), name="uniq_followup_per_form_row"
            ),
        ),
    ]
