"""Drop the beat entry of the removed daily journey canary.

The DatabaseScheduler adds entries from ``CELERY_BEAT_SCHEDULE`` but never removes one, so the
old row would keep enqueuing a task name the worker no longer has, which crashes its consumer
(config/celery_app.py). The 6-hourly ``connect-web-journey-check`` entry is untouched.
"""

from django.db import migrations

OLD_NAME = "connect-web-journey-canary"


def drop(apps, schema_editor):
    PeriodicTask = apps.get_model("django_celery_beat", "PeriodicTask")
    PeriodicTask.objects.filter(name=OLD_NAME).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("connect_web", "0004_messaging"),
        ("django_celery_beat", "0019_alter_periodictasks_options"),
    ]

    operations = [
        migrations.RunPython(drop, migrations.RunPython.noop, hints={"run_on_secondary": False}),
    ]
