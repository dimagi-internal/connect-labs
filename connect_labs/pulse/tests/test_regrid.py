"""Full regrid (pulse/regrid.py): requested, then run at night; never destroys history."""

from __future__ import annotations

import datetime as dt

import pytest
from django.utils import timezone

from connect_labs.pulse import regrid, tasks
from connect_labs.pulse.models import PulseEvent, PulseGridCell, PulseScalar

pytestmark = pytest.mark.django_db


def _visit(vid, days_ago, lat=10.2, folded=True, status="approved"):
    now = timezone.now()
    return PulseEvent.objects.create(
        connect_visit_id=vid,
        opportunity_id=1,
        program_id=7,
        org_slug="a",
        field_ts=now - dt.timedelta(days=days_ago),
        sync_ts=now,
        lat=lat,
        lon=10.2,
        country="NG",
        service_slug="chc",
        status=status,
        folded_at=now if folded else None,
    )


@pytest.fixture
def indefinite(settings):
    settings.PULSE_EVENT_RETENTION_DAYS = 0


@pytest.fixture
def no_walk(monkeypatch):
    calls = []

    def fake(**kw):
        calls.append(kw)
        return {"stored": 0, "opportunities_remaining": 0}

    monkeypatch.setattr(tasks, "backfill_visits", fake)
    return calls


def test_nothing_happens_unless_requested(indefinite, no_walk):
    assert regrid.run() == {"skipped": "not requested"}
    assert no_walk == []


def test_a_request_is_idempotent_and_holds_the_fold_back(indefinite):
    regrid.request(by="wvink@dimagi.com")
    first = regrid.status()["requested_at"]
    assert regrid.request()["requested_at"] == first
    assert regrid.in_progress()
    assert tasks.fold_events_to_grid() == {"skipped": "full regrid in progress"}
    assert tasks.backfill_visits(days=30) == {"skipped": "full regrid in progress"}


def test_refuses_while_visits_are_still_pruned(settings, no_walk):
    settings.PULSE_EVENT_RETENTION_DAYS = 30
    regrid.request()
    assert regrid.run()["state"] == "refused"
    assert no_walk == []


def test_history_no_visit_explains_is_kept_as_unattributed(indefinite, no_walk):
    now = timezone.now()
    PulseGridCell.objects.create(
        lat_q=1020,
        lon_q=1020,
        country="NG",
        service_slug="chc",
        program_id=7,
        n=100,
        first_ts=now - dt.timedelta(days=400),
        last_ts=now - dt.timedelta(days=100),
    )
    _visit(1, 300)  # 1 of the cell's 100 services has a visit behind it
    regrid.request()
    state = regrid.run()
    assert state["state"] == "done", state
    assert state["coverage"]["uncovered"] == 99
    assert state["rebuild"]["kept_unattributed"] == 99
    cell = PulseGridCell.objects.get()
    assert cell.n == 100, "the visit plus the 99 kept: nothing the map showed is lost"


def test_a_relabelled_visit_still_covers_its_cell(indefinite, no_walk):
    # Cells folded before they carried a program, and service slugs re-synced later:
    # the visit is the same visit, so it explains the old cell's service.
    now = timezone.now()
    PulseGridCell.objects.create(
        lat_q=1020,
        lon_q=1020,
        country="NG",
        service_slug="old-slug",
        program_id=None,
        n=1,
        first_ts=now - dt.timedelta(days=400),
        last_ts=now - dt.timedelta(days=100),
    )
    _visit(1, 300)  # service chc, program 7
    assert regrid.coverage()["uncovered"] == 0
    regrid.request()
    state = regrid.run()
    assert state["rebuild"]["kept_unattributed"] == 0
    assert list(PulseGridCell.objects.values_list("service_slug", "program_id", "n")) == [("chc", 7, 1)]


def test_rebuild_now_waits_for_the_walk_then_rebuilds(indefinite):
    from connect_labs.pulse import ingest
    from connect_labs.pulse.models import PulseCursor

    cursor = PulseCursor.objects.create(opportunity_id=1, endpoint=ingest.VISITS_ENDPOINT, backfill_complete=False)
    _visit(1, 30, folded=False)
    assert regrid.rebuild_now()["state"] == "refused"
    cursor.backfill_complete = True
    cursor.save()
    state = regrid.rebuild_now()
    assert state["state"] == "done"
    assert PulseGridCell.objects.get().n == 1
    assert not regrid.in_progress()


def test_rebuilds_the_grid_from_every_visit_atomically(indefinite, no_walk):
    now = timezone.now()
    PulseGridCell.objects.create(
        lat_q=1020,
        lon_q=1020,
        country="NG",
        service_slug="chc",
        program_id=7,
        n=3,
        first_ts=now - dt.timedelta(days=400),
        last_ts=now - dt.timedelta(days=100),
    )
    for vid, days in ((1, 300), (2, 250), (3, 150)):
        _visit(vid, days, folded=False)  # re-fetched, not folded yet
    _visit(4, 1, folded=False, status="pending")  # a new visit
    regrid.request()
    state = regrid.run()
    assert state["state"] == "done", state
    cell = PulseGridCell.objects.get()
    assert (cell.n, cell.approved_n) == (4, 3)
    assert not PulseEvent.objects.filter(folded_at=None).exists()
    assert PulseScalar.objects.get(key=regrid.BACKUP_KEY).value["cells"][0]["n"] == 3
    assert not regrid.in_progress()


def test_an_unfinished_walk_stays_requested_for_the_next_night(indefinite, monkeypatch):
    monkeypatch.setattr(tasks, "backfill_visits", lambda **kw: {"stored": 10, "opportunities_remaining": 4})
    regrid.request()
    state = regrid.run()
    assert state["state"] == "walking"
    assert regrid.in_progress()


def test_cancel_releases_the_fold(indefinite):
    regrid.request()
    assert regrid.in_progress()
    state = regrid.cancel(by="jjackson@dimagi.com")
    assert state["state"] == "cancelled"
    assert not regrid.in_progress()
    assert tasks.fold_events_to_grid() != {"skipped": "full regrid in progress"}
