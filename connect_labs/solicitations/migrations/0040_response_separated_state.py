"""`separated`: a person told two organisations of one name apart. Choices only, no column changes."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("solicitations", "0039_credibility_score")]

    operations = [
        migrations.AlterField(
            model_name="solicitationresponse",
            name="match_state",
            field=models.CharField(
                choices=[
                    ("unmatched", "not matched"),
                    ("email", "matched on a contact email"),
                    ("name", "matched on organisation name"),
                    ("human", "attributed by a person"),
                    ("separated", "told apart from an organisation of the same name by a person"),
                    ("not_an_llo", "not an organisation — dismissed by a person"),
                ],
                default="unmatched",
                max_length=12,
            ),
        ),
    ]
