"""Remove the ``refresh_computed_sources`` schedule, whose task is gone.

The DatabaseScheduler adds entries from ``CELERY_BEAT_SCHEDULE`` but never removes one, so the row would
keep sending a task no worker knows.
"""

from django.db import migrations

NAME = "hqdata-refresh-computed-sources"


def remove(apps, schema_editor):
    from django_celery_beat.models import PeriodicTask

    PeriodicTask.objects.filter(name=NAME).delete()


class Migration(migrations.Migration):
    dependencies = [("hqdata", "0016_unschedule_drop_store_copies")]

    operations = [migrations.RunPython(remove, migrations.RunPython.noop, hints={"run_on_secondary": False})]
