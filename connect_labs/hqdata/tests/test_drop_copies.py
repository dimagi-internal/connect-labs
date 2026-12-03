"""The old copies of form and case contents go; what a pipeline answers does not change. Invented data."""

from datetime import datetime, timezone
from unittest import mock

import pytest
from django.core.cache import cache
from django.db import OperationalError, connection

from connect_labs.hqdata import drop_copies
from connect_labs.hqdata.models import HQForm
from connect_labs.hqdata.pipelines import run_pipeline
from connect_labs.hqdata.stores import LabsStore
from connect_labs.hqdata.tests.test_incremental import (  # noqa: F401 -- fixtures
    a_case,
    alice,
    form_row,
    hold_copies,
    per_case,
    per_visit,
    project,
    stages,
    sync_like,
)
from connect_labs.labs.analysis.backends.sql.incremental import slot_lock
from connect_labs.labs.analysis.backends.sql.models import RawVisitCache

pytestmark = pytest.mark.django_db(transaction=True)

BIG = {"kept_bytes": 1024**3, "toast_bytes": 10 * 1024**3}
SMALL = {"kept_bytes": 1024**3, "toast_bytes": 1024**3}


@pytest.fixture(autouse=True)
def fresh_cache():
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def schedule():
    from django_celery_beat.models import IntervalSchedule, PeriodicTask

    every, _ = IntervalSchedule.objects.get_or_create(every=10, period=IntervalSchedule.MINUTES)
    PeriodicTask.objects.update_or_create(
        name=drop_copies.SCHEDULE, defaults={"task": "connect_labs.hqdata.tasks.drop_store_copies", "interval": every}
    )
    return lambda: PeriodicTask.objects.filter(name=drop_copies.SCHEDULE).exists()


def at(hour):
    return mock.patch.object(
        drop_copies.timezone, "now", return_value=datetime(2026, 12, 4, hour, tzinfo=timezone.utc)
    )


def test_copies_go_and_nothing_recomputes(alice, project, stages):  # noqa: F811
    sync_like(project, *[form_row(project, f"f{i}", "ann", str(i)) for i in range(5)])
    LabsStore().upsert_cases([a_case(project)])
    visits, cases = per_visit(project, alice), per_case(project, alice)
    before = [run_pipeline(alice, project, p)["rows"] for p in (visits, cases)]
    hashes = dict(RawVisitCache.objects.values_list("visit_id", "content_hash"))
    hold_copies(project)

    with mock.patch.object(drop_copies, "BATCH", 2):
        assert drop_copies.clear() == {"seen": 6, "cleared": 6, "finished": True}

    assert all(row.form_json == {} for row in RawVisitCache.objects.all())
    # The same fingerprints a new row gets, so the next sync sees nothing changed.
    assert dict(RawVisitCache.objects.values_list("visit_id", "content_hash")) == hashes
    sync_like(project, *[form_row(project, f"f{i}", "ann", str(i)) for i in range(5)])
    assert [run_pipeline(alice, project, p)["rows"] for p in (visits, cases)] == before
    assert stages[-2]["visits"] == {"mode": "current"}


def test_a_copy_that_is_not_the_stored_row_is_left(alice, project):  # noqa: F811
    sync_like(project, *[form_row(project, f"f{i}", "ann", str(i)) for i in range(3)])
    run_pipeline(alice, project, per_visit(project, alice))
    hold_copies(project)
    RawVisitCache.objects.filter(visit_id="f1").update(form_json={"other": True})
    HQForm.objects.filter(form_id="f2").delete()
    assert drop_copies.clear() == {"seen": 3, "cleared": 1, "finished": True}
    assert RawVisitCache.objects.get(visit_id="f1").form_json == {"other": True}
    assert RawVisitCache.objects.get(visit_id="f2").form_json


def test_other_rows_in_the_table_are_never_touched(alice, project):  # noqa: F811
    sync_like(project, form_row(project, "f1", "ann", "1"))
    run_pipeline(alice, project, per_visit(project, alice))
    hold_copies(project)
    row = RawVisitCache.objects.get(visit_id="f1")
    contents = row.form_json
    row.pk, row.opportunity_id, row.pipeline_id = None, 4242, 0
    row.save()
    drop_copies.clear()
    assert RawVisitCache.objects.get(opportunity_id=4242).form_json == contents


def test_it_stops_on_time_and_carries_on(alice, project):  # noqa: F811
    sync_like(project, form_row(project, "f1", "ann", "1"))
    run_pipeline(alice, project, per_visit(project, alice))
    hold_copies(project)
    assert drop_copies.clear(seconds=0) == {"seen": 0, "cleared": 0, "finished": False}
    assert drop_copies.clear()["cleared"] == 1


def test_it_does_not_wait_for_a_slot_being_caught_up(alice, project):  # noqa: F811
    sync_like(project, form_row(project, "f1", "ann", "1"))
    run_pipeline(alice, project, per_visit(project, alice))
    hold_copies(project)
    slot = RawVisitCache.objects.get().pipeline_id
    other = connection.copy()
    try:
        with mock.patch("connect_labs.labs.analysis.backends.sql.incremental.connection", other):
            with slot_lock(project.scope_id, slot):
                assert drop_copies.clear() == {"seen": 0, "cleared": 0, "finished": False}
    finally:
        other.close()
    assert drop_copies.clear()["cleared"] == 1


def test_the_rewrite_waits_for_the_quiet_hours(schedule):
    with at(12), mock.patch.object(drop_copies, "rewrite") as rewrite:
        assert drop_copies.step()["waiting_for"] == "quiet hours"
    assert not rewrite.called and schedule()


def test_it_rewrites_once_and_removes_its_schedule(schedule):
    with at(4), mock.patch.object(drop_copies, "sizes", side_effect=[BIG, SMALL]):
        assert drop_copies.step()["complete"]  # a real VACUUM FULL
    assert not schedule()


def test_a_rewrite_that_already_happened_is_not_repeated(schedule):
    with at(4), mock.patch.object(drop_copies, "sizes", return_value=SMALL):
        with mock.patch.object(drop_copies, "rewrite") as rewrite:
            assert drop_copies.step()["complete"]
    assert not rewrite.called and not schedule()


def test_it_does_not_rewrite_what_the_disk_may_not_hold(schedule):
    huge = {"kept_bytes": 6 * 1024**3, "toast_bytes": 20 * 1024**3}
    with at(4), mock.patch.object(drop_copies, "sizes", return_value=huge):
        with mock.patch.object(drop_copies, "rewrite") as rewrite:
            assert drop_copies.step()["waiting_for"] == "a person"
    assert not rewrite.called and schedule()


def test_a_busy_table_is_tried_again(schedule):
    with at(4), mock.patch.object(drop_copies, "sizes", return_value=BIG):
        with mock.patch.object(drop_copies, "rewrite", side_effect=OperationalError("lock timeout")):
            assert drop_copies.step()["waiting_for"] == "the table"
    assert schedule()
