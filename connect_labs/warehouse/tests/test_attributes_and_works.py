"""Row attributes are set in one place, and works are re-read so later changes arrive."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pytest
from canopy_sdk.testing.built_once import built_once
from django.utils import timezone

from connect_labs.pulse import ingest
from connect_labs.pulse.models import PulseCursor, PulseEvent, PulseOpportunity, PulseWork
from connect_labs.pulse.normalize import work_to_fields
from connect_labs.warehouse import attributes, reconcile

pytestmark = pytest.mark.django_db

WORK = {
    "opportunity_id": 765,
    "username": "85e863299d1540774fed",
    "entity_id": "beneficiary-1",
    "entity_name": "beneficiary-1",
    "payment_unit_id": 994,
    "status": "pending",
    "date_created": "2026-07-28T13:32:52.369975Z",
    "status_modified_date": "2026-07-28T13:32:52.520841Z",
    "payment_date": None,
    "last_modified": "2026-07-28T13:32:52.394066Z",
    "saved_completed_count": 1,
    "saved_approved_count": 0,
    "saved_payment_accrued": 900,
    "saved_payment_accrued_usd": "0.65",
    "saved_org_payment_accrued_usd": "0.00",
    "reason": None,
}


@built_once
def opp():
    return PulseOpportunity.objects.create(
        opportunity_id=765,
        name="Mother Baby Wellness (Nigeria)",
        org_slug="connect-nigeria",
        program_id=42,
        service_slug="mbw",
        country="NG",
        usd_per_service=Decimal("1.5"),
    )


def _event(vid, status="approved", lat=None, country="", usd=None, service="other", program=None):
    now = timezone.now() - dt.timedelta(days=2)
    return PulseEvent.objects.create(
        connect_visit_id=vid,
        opportunity_id=765,
        program_id=program,
        org_slug="",
        field_ts=now,
        sync_ts=now,
        lat=lat,
        lon=7.6 if lat else None,
        country=country,
        status=status,
        service_slug=service,
        usd_to_worker=usd,
    )


def test_visits_take_their_attributes_from_the_opportunity(opp):
    _event(1, status="approved")  # no value yet, old delivery type, no program, no GPS
    _event(2, status="pending", usd=Decimal("1.5"))  # pending work pays nothing
    _event(3, status="approved", lat=11.0, country="CM")  # its own GPS country stands
    out = attributes.apply()
    assert out["visits"] == 3
    v1, v2, v3 = (PulseEvent.objects.get(connect_visit_id=i) for i in (1, 2, 3))
    assert (v1.program_id, v1.org_slug, v1.service_slug, v1.country, v1.usd_to_worker) == (
        42,
        "connect-nigeria",
        "mbw",
        "NG",
        Decimal("1.5"),
    )
    assert v2.usd_to_worker is None
    assert v3.country == "CM"
    assert attributes.apply() == {"visits": 0, "works": 0}, "rows that agree are left alone"


def test_works_take_their_attributes_from_the_opportunity(opp):
    PulseWork.objects.create(**{**work_to_fields(WORK, None), "service_slug": "other", "country": ""})
    assert attributes.apply()["works"] == 1
    w = PulseWork.objects.get()
    assert (w.program_id, w.org_slug, w.service_slug, w.country) == (42, "connect-nigeria", "mbw", "NG")


def test_the_attributes_transform_runs_first():
    from connect_labs.warehouse import transforms

    order = [t.name for t in sorted(transforms.REGISTRY.values(), key=lambda t: (t.order, t.name))]
    assert order[0] == "row_attributes"


def _pages(rows):
    def fake(client, endpoint, params):
        yield rows, None

    return fake


@built_once
def works_cursor(opp):
    return PulseCursor.objects.create(opportunity_id=765, endpoint=ingest.WORKS_ENDPOINT, last_id=1)


def test_a_works_reread_applies_changes_and_removes_deletions(opp, works_cursor, monkeypatch):
    kept = {**WORK, "entity_id": "kept"}
    gone = {**WORK, "entity_id": "gone"}
    ingest._store_works([kept, gone], opp)
    approved = {**kept, "status": "approved", "payment_date": "2026-08-01T00:00:00Z"}
    monkeypatch.setattr(ingest, "_paginate_with_next", _pages([approved]))
    out = reconcile.reconcile_works_opportunity(None, works_cursor)
    assert out == {"read": 1, "deleted": 1}
    w = PulseWork.objects.get()
    assert w.status == "approved" and w.payment_date is not None
    works_cursor.refresh_from_db()
    assert works_cursor.reconciled_at is not None


def test_a_works_reread_keeps_works_added_after_it_started(opp, works_cursor, monkeypatch):
    ingest._store_works([{**WORK, "entity_id": "a"}], opp)

    def fake(client, endpoint, params):
        ingest._store_works([{**WORK, "entity_id": "arrived-meanwhile"}], opp)
        yield [{**WORK, "entity_id": "a"}], None

    monkeypatch.setattr(ingest, "_paginate_with_next", fake)
    reconcile.reconcile_works_opportunity(None, works_cursor)
    assert PulseWork.objects.count() == 2


def test_a_works_reread_refuses_an_empty_export(opp, works_cursor, monkeypatch):
    monkeypatch.setattr(reconcile, "MASS_DELETE_FLOOR", 1)
    ingest._store_works([{**WORK, "entity_id": e} for e in "abc"], opp)
    monkeypatch.setattr(ingest, "_paginate_with_next", _pages([]))
    with pytest.raises(reconcile.ReconcileRefused):
        reconcile.reconcile_works_opportunity(None, works_cursor)
    assert PulseWork.objects.count() == 3


def test_the_nightly_history_catch_up_is_retired_for_the_reconcile():
    from django.conf import settings

    beat = settings.CELERY_BEAT_SCHEDULE
    assert "pulse-backfill-catchup" not in beat
    assert {"warehouse-reconcile", "warehouse-reconcile-works", "warehouse-transforms"} <= set(beat)


def test_retired_beat_rows_are_deleted():
    """The database scheduler never removes a row whose entry left the settings."""
    import importlib

    from django.apps import apps as global_apps
    from django_celery_beat.models import CrontabSchedule, PeriodicTask

    every = CrontabSchedule.objects.create(minute="0", hour="3")
    for name in (
        "pulse-fold-grid",
        "pulse-where-we-work",
        "pulse-full-regrid",
        "pulse-backfill-catchup",
        "pulse-works",
    ):
        PeriodicTask.objects.create(name=name, task=f"connect_labs.pulse.tasks.{name}", crontab=every)
    migration = importlib.import_module("connect_labs.pulse.migrations.0034_drop_retired_beat_rows")
    migration.drop(global_apps, None)
    left = set(PeriodicTask.objects.filter(name__startswith="pulse-").values_list("name", flat=True))
    assert left == {"pulse-works"}


def test_an_opportunity_the_poller_cannot_see_is_listed_apart_not_failed(opp, works_cursor, monkeypatch):
    class _Response:
        status_code = 404

    class _NotFound(Exception):
        response = _Response()

    def fake(client, endpoint, params):
        raise _NotFound("404 Not Found")
        yield  # pragma: no cover

    monkeypatch.setattr(ingest, "_paginate_with_next", fake)
    out = reconcile.run_works(None)
    assert out["no_access"] == [765] and out["failed"] == []
