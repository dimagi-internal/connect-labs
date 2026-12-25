"""Reconcile: the core's visits match Connect -- added, review changes applied, deletions removed."""

from __future__ import annotations

import time
from datetime import datetime
from datetime import timezone as dt_timezone

import pytest
from canopy_sdk.testing.built_once import built_once

from connect_labs.pulse import ingest
from connect_labs.pulse.models import PulseCursor, PulseEvent, PulseOpportunity, PulseScalar
from connect_labs.warehouse import reconcile

pytestmark = pytest.mark.django_db

OPP = 765


@built_once
def opp():
    return PulseOpportunity.objects.create(opportunity_id=OPP, name="Program", org_slug="pride", country="NG")


@built_once
def cursor(opp):
    return PulseCursor.objects.create(opportunity_id=OPP, endpoint=ingest.VISITS_ENDPOINT, last_id=1)


def _row(vid, status="approved", flagged=False):
    ts = datetime(2026, 7, 1, 12, tzinfo=dt_timezone.utc).isoformat()
    return {
        "id": vid,
        "opportunity_id": OPP,
        "visit_date": ts,
        "date_created": ts,
        "status": status,
        "flagged": flagged,
        "username": "hash1",
        "location": "11.03 7.63 0 5",
    }


def _held(*vids, status="pending"):
    from connect_labs.pulse.normalize import visit_to_event_fields

    opp = PulseOpportunity.objects.get(opportunity_id=OPP)
    for vid in vids:
        PulseEvent.objects.create(**visit_to_event_fields(_row(vid, status=status), opp))


class _Client:
    """Serves the export forward from ``last_id``, in pages."""

    def __init__(self, rows, page_size=2, fail_after=None):
        self.rows = sorted(rows, key=lambda r: r["id"])
        self.page_size = page_size
        self.fail_after = fail_after
        self.calls = []

    def paginate(self, endpoint, params=None, partial_ok=False):
        self.calls.append(dict(params or {}))
        last = (params or {}).get("last_id") or 0
        rest = [r for r in self.rows if r["id"] > last]
        for n, i in enumerate(range(0, len(rest), self.page_size)):
            if self.fail_after is not None and n >= self.fail_after:
                raise RuntimeError("connection reset")
            yield rest[i : i + self.page_size]


def _ids():
    return sorted(PulseEvent.objects.filter(opportunity_id=OPP).values_list("connect_visit_id", flat=True))


def test_applies_review_changes_adds_missing_and_removes_deleted(cursor):
    _held(10, 11, 12, 13, 14)
    # Connect: 11 was approved since, 12 and 14 were deleted, 15 is one the core never got.
    client = _Client([_row(10, "pending"), _row(11, "approved", flagged=True), _row(13, "pending"), _row(15)])
    out = reconcile.reconcile_opportunity(client, cursor)
    assert out == {"added": 1, "updated": 1, "deleted": 2, "read": 4, "finished": True}
    assert _ids() == [10, 11, 13, 15]
    v11 = PulseEvent.objects.get(connect_visit_id=11)
    assert (v11.status, v11.flagged) == ("approved", True)
    cursor.refresh_from_db()
    assert cursor.reconciled_at is not None and cursor.reconcile_started_at is None


def test_deletes_held_rows_above_the_last_page_but_not_ones_the_tail_added_since(cursor):
    _held(10, 11, 12)
    client = _Client([_row(10, "pending")], page_size=5)
    original = client.paginate

    def paginate_then_tail_arrives(endpoint, params=None, partial_ok=False):
        yield from original(endpoint, params, partial_ok)
        _held(20)  # the tail stores a new visit after the export was read

    client.paginate = paginate_then_tail_arrives
    reconcile.reconcile_opportunity(client, cursor)
    assert _ids() == [10, 20]


def test_resumes_from_the_last_settled_page(cursor):
    _held(10, 11, 12, 13)
    rows = [_row(10, "pending"), _row(11, "pending"), _row(12, "approved"), _row(13, "pending")]
    with pytest.raises(RuntimeError):
        reconcile.reconcile_opportunity(_Client(rows, fail_after=1), cursor)
    cursor.refresh_from_db()
    assert cursor.reconcile_from_id == 11 and cursor.reconciled_at is None
    client = _Client(rows)
    out = reconcile.reconcile_opportunity(client, cursor)
    assert client.calls[0]["last_id"] == 11
    assert out["updated"] == 1 and out["finished"]
    assert PulseEvent.objects.get(connect_visit_id=12).status == "approved"


def test_a_deadline_stops_after_a_page_and_keeps_the_place(cursor):
    _held(10, 11, 12, 13)
    rows = [_row(v, "pending") for v in (10, 11, 12, 13)]
    out = reconcile.reconcile_opportunity(_Client(rows), cursor, deadline=time.monotonic() - 1)
    assert not out["finished"]
    cursor.refresh_from_db()
    assert cursor.reconcile_from_id == 11 and cursor.reconcile_started_at is not None


def test_refuses_a_page_that_would_delete_most_of_its_range(cursor, monkeypatch):
    monkeypatch.setattr(reconcile, "MASS_DELETE_FLOOR", 2)
    _held(*range(10, 20))
    client = _Client([_row(10, "pending"), _row(19, "pending")], page_size=5)
    with pytest.raises(reconcile.ReconcileRefused):
        reconcile.reconcile_opportunity(client, cursor)
    assert len(_ids()) == 10, "nothing deleted"


def test_refuses_an_empty_export_against_held_visits(cursor, monkeypatch):
    monkeypatch.setattr(reconcile, "MASS_DELETE_FLOOR", 2)
    _held(10, 11, 12, 13)
    with pytest.raises(reconcile.ReconcileRefused):
        reconcile.reconcile_opportunity(_Client([]), cursor)
    assert len(_ids()) == 4


def test_run_skips_test_opportunities_records_the_result_and_isolates_failures(cursor):
    PulseOpportunity.objects.create(opportunity_id=900, name="Test", org_slug="x", is_test=True)
    PulseCursor.objects.create(opportunity_id=900, endpoint=ingest.VISITS_ENDPOINT, last_id=1)
    PulseOpportunity.objects.create(opportunity_id=901, name="Broken", org_slug="y")
    PulseCursor.objects.create(opportunity_id=901, endpoint=ingest.VISITS_ENDPOINT, last_id=1)
    _held(10, 11)

    class _Routed(_Client):
        def paginate(self, endpoint, params=None, partial_ok=False):
            assert "/900/" not in endpoint, "test opportunities are never walked"
            if "/901/" in endpoint:
                raise RuntimeError("404")
            yield from super().paginate(endpoint, params, partial_ok)

    out = reconcile.run(_Routed([_row(10, "approved")]))
    assert out["deleted"] == 1 and out["updated"] == 1 and out["finished"] == 1
    assert len(out["failed"]) == 1 and "901" in out["failed"][0]
    assert PulseScalar.objects.get(key=reconcile.STATUS_KEY).value["changed_opportunities"] == {
        str(OPP): {"added": 0, "updated": 1, "deleted": 1}
    }


def test_an_approval_gives_the_visit_its_value(cursor):
    PulseOpportunity.objects.filter(opportunity_id=OPP).update(usd_per_service=2)
    _held(10)
    assert PulseEvent.objects.get(connect_visit_id=10).usd_to_worker is None, "pending work pays nothing"
    reconcile.reconcile_opportunity(_Client([_row(10, "approved")]), cursor)
    assert PulseEvent.objects.get(connect_visit_id=10).usd_to_worker == 2


def test_quiet_opportunities_are_reconciled_less_often(cursor):
    from datetime import timedelta

    from django.utils import timezone

    now = timezone.now()
    rows = {
        1: ("hot", 2),  # due: hot is nightly
        2: ("cold", 2),  # not due: cold is weekly
        3: ("cold", 8),  # due
        4: ("dormant", 20),  # not due: dormant is monthly
        5: ("dormant", 31),  # due
    }
    PulseCursor.objects.all().delete()
    for opp_id, (tier, days) in rows.items():
        PulseCursor.objects.create(
            opportunity_id=opp_id,
            endpoint=ingest.VISITS_ENDPOINT,
            last_id=1,
            tier=tier,
            reconciled_at=now - timedelta(days=days),
        )
    PulseCursor.objects.create(opportunity_id=6, endpoint=ingest.VISITS_ENDPOINT, last_id=1, tier="dormant")
    assert sorted(c.opportunity_id for c in reconcile.due_cursors(now)) == [1, 3, 5, 6]
