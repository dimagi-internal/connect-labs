from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("labsdata", "0010_dataspace_statement_timeout_ms"),
    ]

    operations = [
        migrations.CreateModel(
            name="WorkerName",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("opportunity_id", models.IntegerField()),
                ("username", models.CharField(max_length=150)),
                ("name", models.CharField(max_length=255)),
                ("fetched_at", models.DateTimeField()),
            ],
            options={
                "indexes": [models.Index(fields=["opportunity_id", "fetched_at"], name="labsdata_wname_opp_fetched")],
                "constraints": [
                    models.UniqueConstraint(fields=("opportunity_id", "username"), name="uniq_labsdata_worker_name")
                ],
            },
        ),
    ]
