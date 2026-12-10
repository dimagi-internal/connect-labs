"""Saved dataspace tables expire with the source data they were built from.

Adds ``KeptTable.expires_at`` and the ``expired`` status. Tables built before this rule have no
expiry and count as expired: their rows are deleted by the next purge and rebuilt when someone
opens the space.
"""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("labsdata", "0013_held_spaces")]

    operations = [
        migrations.AddField(
            model_name="kepttable",
            name="expires_at",
            field=models.DateTimeField(blank=True, db_index=True, null=True),
        ),
        migrations.AlterField(
            model_name="kepttable",
            name="status",
            field=models.CharField(
                choices=[
                    ("queued", "Queued"),
                    ("building", "Building"),
                    ("ready", "Ready"),
                    ("failed", "Failed"),
                    ("expired", "Expired"),
                ],
                default="queued",
                max_length=10,
            ),
        ),
    ]
