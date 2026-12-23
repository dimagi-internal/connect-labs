"""Delete the schedule row of the monthly delivery reminder, whose task no longer exists.

The database scheduler never removes a row, so beat would keep sending a task the worker
does not know. The row was switched off by hand in production; a fresh database gets it
switched on from 0009.
"""

from django.db import migrations

TASK = "program.tasks.send_monthly_delivery_reminder_email"


def drop(apps, schema_editor):
    PeriodicTask = apps.get_model("django_celery_beat", "PeriodicTask")
    # A row written before the package was renamed still carries the old prefix.
    paths = [f"{package}.{TASK}" for package in ("connect_labs", "commcare_connect")]
    PeriodicTask.objects.filter(task__in=paths).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("program", "0013_alter_program_description"),
        ("django_celery_beat", "0019_alter_periodictasks_options"),
    ]

    operations = [
        migrations.RunPython(drop, migrations.RunPython.noop, hints={"run_on_secondary": False}),
    ]
