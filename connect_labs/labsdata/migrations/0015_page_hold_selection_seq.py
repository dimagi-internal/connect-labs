from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("labsdata", "0014_saved_tables_expire")]

    operations = [
        migrations.AddField(
            model_name="pagehold",
            name="selection_seq",
            # db_default: the code still running while this deploys inserts without the column.
            field=models.BigIntegerField(db_default=0, default=0),
        ),
    ]
