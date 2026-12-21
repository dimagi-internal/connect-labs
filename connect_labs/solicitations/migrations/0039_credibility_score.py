"""Capability and Quality for a round's follow-up applicants (`marketplace/credibility.py`)."""

import django.db.models.deletion
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("solicitations", "0038_reach_ratings"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="CredibilityScore",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("capability", models.FloatField(blank=True, null=True)),
                ("quality", models.FloatField(blank=True, null=True)),
                ("parts", models.JSONField(blank=True, default=dict)),
                ("notes", models.JSONField(blank=True, default=dict)),
                ("properties", models.JSONField(blank=True, default=list)),
                ("rubric_hash", models.CharField(blank=True, default="", max_length=64)),
                ("model", models.CharField(blank=True, default="", max_length=100)),
                ("scored_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("superseded_at", models.DateTimeField(blank=True, null=True)),
                (
                    "response",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="credibility_scores",
                        to="solicitations.solicitationresponse",
                    ),
                ),
                (
                    "scored_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "solicitation",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="credibility_scores",
                        to="solicitations.solicitation",
                    ),
                ),
            ],
            options={"ordering": ["scored_at", "pk"], "base_manager_name": "all_versions"},
            managers=[("all_versions", models.Manager())],
        ),
        migrations.AddConstraint(
            model_name="credibilityscore",
            constraint=models.UniqueConstraint(
                condition=models.Q(("superseded_at__isnull", True)),
                fields=("response",),
                name="uniq_standing_credibility_score",
            ),
        ),
    ]
