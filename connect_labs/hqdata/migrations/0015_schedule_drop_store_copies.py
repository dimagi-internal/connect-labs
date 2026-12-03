"""Run ``drop_store_copies`` every 10 minutes. It deletes this row itself when it has finished."""

from django.db import migrations

NAME = "hqdata-drop-store-copies"


def add(apps, schema_editor):
    from django_celery_beat.models import IntervalSchedule, PeriodicTask

    every, _ = IntervalSchedule.objects.get_or_create(every=10, period=IntervalSchedule.MINUTES)
    PeriodicTask.objects.update_or_create(
        name=NAME, defaults={"task": "connect_labs.hqdata.tasks.drop_store_copies", "interval": every}
    )


def remove(apps, schema_editor):
    from django_celery_beat.models import PeriodicTask

    PeriodicTask.objects.filter(name=NAME).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("hqdata", "0014_live_storage_label"),
        ("django_celery_beat", "0019_alter_periodictasks_options"),
    ]

    operations = [migrations.RunPython(add, remove, hints={"run_on_secondary": False})]
