"""Remove the ``drop_store_copies`` schedule, whose task is gone.

In production the task deleted this row itself when it finished (5 Dec 2026). A database that ran 0015
since then (a fresh one, a test run) still has it, and beat would send a task no worker knows.
"""

from django.db import migrations

NAME = "hqdata-drop-store-copies"


def remove(apps, schema_editor):
    from django_celery_beat.models import PeriodicTask

    PeriodicTask.objects.filter(name=NAME).delete()


class Migration(migrations.Migration):
    dependencies = [("hqdata", "0015_schedule_drop_store_copies")]

    operations = [migrations.RunPython(remove, migrations.RunPython.noop, hints={"run_on_secondary": False})]
