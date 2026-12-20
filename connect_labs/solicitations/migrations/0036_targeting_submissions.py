import django.db.models.deletion
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("solicitations", "0035_round_followup_sent"),
        ("labs", "0023_labsorg"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="geographylink",
            name="targeting",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="geographylink",
            name="programme",
            field=models.CharField(blank=True, default="", max_length=40),
        ),
        migrations.AddConstraint(
            model_name="geographylink",
            constraint=models.CheckConstraint(
                condition=models.Q(("targeting", False)) | models.Q(("kind", "org")),
                name="geography_link_targeting_is_org",
            ),
        ),
        migrations.CreateModel(
            name="TargetingSubmission",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("programme", models.CharField(blank=True, db_index=True, default="", max_length=40)),
                (
                    "source",
                    models.CharField(
                        choices=[
                            ("eoi_response", "An answer to an expression of interest"),
                            ("followup_form", "A follow-up form"),
                            ("call_response", "A response to a call"),
                            ("conversation", "A conversation, entered by the person who had it"),
                            ("geography_link", "A geography link"),
                            ("service_areas", "Where the organisation works (service areas)"),
                        ],
                        max_length=20,
                    ),
                ),
                ("submitted_by_name", models.CharField(blank=True, default="", max_length=200)),
                ("submitted_at", models.DateTimeField(db_index=True, default=django.utils.timezone.now)),
                ("created_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("note", models.TextField(blank=True, default="")),
                ("synthetic", models.BooleanField(default=False)),
                (
                    "entered_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "link",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="targeting_submissions",
                        to="solicitations.geographylink",
                    ),
                ),
                (
                    "org",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="targeting_submissions",
                        to="labs.labsorg",
                    ),
                ),
                (
                    "response",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="targeting_submissions",
                        to="solicitations.solicitationresponse",
                    ),
                ),
                (
                    "solicitation",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="targeting_submissions",
                        to="solicitations.solicitation",
                    ),
                ),
                (
                    "supersedes",
                    models.OneToOneField(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="superseded_by",
                        to="solicitations.targetingsubmission",
                    ),
                ),
            ],
            options={
                "ordering": ["-submitted_at", "-id"],
                "indexes": [models.Index(fields=["org", "programme", "-submitted_at"], name="targeting_org_prog_idx")],
            },
        ),
        migrations.CreateModel(
            name="TargetingArea",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("area", models.JSONField()),
                ("key", models.CharField(db_index=True, max_length=300)),
                ("name", models.CharField(max_length=300)),
                ("level", models.PositiveSmallIntegerField()),
                ("country", models.CharField(db_index=True, max_length=3)),
                ("grade", models.CharField(max_length=40)),
                ("note", models.TextField(blank=True, default="")),
                ("evidence", models.JSONField(blank=True, default=dict)),
                ("carried", models.BooleanField(default=False)),
                (
                    "submission",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="areas",
                        to="solicitations.targetingsubmission",
                    ),
                ),
            ],
            options={
                "ordering": ["id"],
                "constraints": [models.UniqueConstraint(fields=("submission", "key"), name="targeting_area_once")],
            },
        ),
    ]
