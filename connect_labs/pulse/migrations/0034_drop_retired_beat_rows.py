"""Delete the beat rows of Pulse schedules retired from ``CELERY_BEAT_SCHEDULE``.

The database scheduler adds rows and never removes one, so these kept firing after their
entries were removed (prod, 2026-12-08):

* ``pulse-fold-grid``, ``pulse-where-we-work``, ``pulse-full-regrid``: their tasks are gone
  (the grid and Where we work are warehouse transforms now), so the worker discarded each
  send as unregistered.
* ``pulse-backfill-catchup``: retired for the warehouse reconcile, which adds missing history.
"""

from django.db import migrations

RETIRED = ("pulse-fold-grid", "pulse-where-we-work", "pulse-full-regrid", "pulse-backfill-catchup")


def drop(apps, schema_editor):
    PeriodicTask = apps.get_model("django_celery_beat", "PeriodicTask")
    PeriodicTask.objects.filter(name__in=RETIRED).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("pulse", "0033_cursor_reconcile"),
        ("django_celery_beat", "0019_alter_periodictasks_options"),
    ]

    operations = [
        migrations.RunPython(drop, migrations.RunPython.noop, hints={"run_on_secondary": False}),
    ]
