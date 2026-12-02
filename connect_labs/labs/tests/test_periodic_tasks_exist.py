"""Every schedule row a migration seeds names a task the worker has.

Beat runs on the database scheduler, which never removes a row: retire a task without a
migration that deletes its row, and beat goes on sending it for the worker to throw away.
(An entry only in ``CELERY_BEAT_SCHEDULE`` is written by beat, not by a migration, so this
cannot see it. Removing one of those needs the same migration.)
"""

import pytest

from config.celery_app import app


@pytest.mark.django_db
def test_every_seeded_schedule_names_a_registered_task():
    from django_celery_beat.models import PeriodicTask

    app.loader.import_default_modules()
    retired = {name: task for name, task in PeriodicTask.objects.values_list("name", "task") if task not in app.tasks}
    assert retired == {}, "delete these rows in a migration (see labs/migrations/0045_drop_retired_schedules.py)"
