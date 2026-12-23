import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


def drop_the_old_try(apps, schema_editor):
    """The schedule row of the example calls `check_ai_calls` replaces: beat never removes one itself."""
    apps.get_model("django_celery_beat", "PeriodicTask").objects.filter(
        task="connect_labs.ai.tasks.try_claude_through_canopy"
    ).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("labs", "0047_claude_api_key"),
        ("django_celery_beat", "0019_alter_periodictasks_options"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="AICallChoice",
            fields=[
                ("use", models.CharField(max_length=50, primary_key=True, serialize=False)),
                ("choice", models.CharField(max_length=100)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "updated_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={"db_table": "labs_ai_call_choice"},
        ),
        migrations.RunPython(drop_the_old_try, migrations.RunPython.noop, hints={"run_on_secondary": False}),
    ]
