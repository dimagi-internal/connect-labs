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


def test_refuses_to_erase_history_the_visits_do_not_cover(indefinite, no_walk):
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
    _visit(1, 300)  # only 1 of the cell's 100 services has a visit behind it
    regrid.request()
    state = regrid.run()
    assert state["state"] == "refused"
    assert PulseGridCell.objects.get().n == 100, "the grid is untouched"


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
