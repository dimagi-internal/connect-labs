"""The removed ``refresh_computed_sources`` job leaves no schedule behind: beat would keep sending a missing task."""

import importlib

import pytest

pytestmark = pytest.mark.django_db


def test_the_removed_refresh_schedule_is_dropped_and_the_sync_schedule_stays():
    from django.apps import apps
    from django_celery_beat.models import IntervalSchedule, PeriodicTask

    migration = importlib.import_module("connect_labs.hqdata.migrations.0017_unschedule_refresh_computed_sources")
    often = IntervalSchedule.objects.create(every=10, period="minutes")
    PeriodicTask.objects.create(name=migration.NAME, task="gone", interval=often)
    PeriodicTask.objects.get_or_create(
        name="hqdata-sync-due-projects",
        defaults={"task": "connect_labs.hqdata.tasks.sync_due_projects", "interval": often},
    )
    migration.remove(apps, None)
    names = set(PeriodicTask.objects.filter(name__startswith="hqdata-").values_list("name", flat=True))
    assert migration.NAME not in names
    assert "hqdata-sync-due-projects" in names
