from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("workflow", "0009_personal_page"),
    ]

    operations = [
        migrations.CreateModel(
            name="PreviewResult",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("key", models.CharField(max_length=200, unique=True)),
                ("run_id", models.IntegerField(db_index=True)),
                ("user_id", models.IntegerField(blank=True, null=True)),
                ("body_gz", models.BinaryField()),
                ("size_bytes", models.IntegerField(default=0)),
                ("build_seconds", models.FloatField(default=0)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("expires_at", models.DateTimeField(db_index=True)),
            ],
        ),
    ]
