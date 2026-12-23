"""Area answers for a call: a link that answers one, a simulated link, and the call's map of need."""

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("solicitations", "0040_response_separated_state")]

    operations = [
        migrations.AddField(
            model_name="solicitation",
            name="need_map",
            field=models.CharField(blank=True, db_default="", default="", max_length=130),
        ),
        migrations.AddField(
            model_name="geographylink",
            name="answers",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="answer_links",
                to="solicitations.solicitation",
            ),
        ),
        migrations.AddField(
            model_name="geographylink",
            name="synthetic",
            field=models.BooleanField(db_default=False, default=False),
        ),
        migrations.AddConstraint(
            model_name="geographylink",
            constraint=models.CheckConstraint(
                condition=models.Q(("targeting", True))
                | models.Q(("answers__isnull", True), ("synthetic", False)),
                name="geography_link_answers_is_targeting",
            ),
        ),
    ]
