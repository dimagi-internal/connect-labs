"""Warehouse transforms: derived tables are rebuilt from the core, never kept beside it."""

from __future__ import annotations

import datetime as dt

import pytest
from django.utils import timezone

from connect_labs.pulse.models import PulseEvent, PulseGridCell, PulseScalar
from connect_labs.warehouse import core, transforms

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def indefinite(settings):
    settings.PULSE_EVENT_RETENTION_DAYS = 0


def _visit(vid, lat=10.2, status="approved", flagged=False, service="chc", program=7, days_ago=3):
    now = timezone.now()
    return PulseEvent.objects.create(
        connect_visit_id=vid,
        opportunity_id=1,
        program_id=program,
        org_slug="a",
        field_ts=now - dt.timedelta(days=days_ago),
        sync_ts=now,
        lat=lat,
        lon=10.2,
        country="NG",
        service_slug=service,
        status=status,
        flagged=flagged,
    )


def test_the_registry_declares_what_each_transform_reads():
    assert transforms.REGISTRY["grid"].reads == ["visits"]
    assert transforms.REGISTRY["rollups"].reads == ["visits"]
    assert "visits" in transforms.REGISTRY["where_we_work"].reads
    names = [t.name for t in sorted(transforms.REGISTRY.values(), key=lambda t: (t.order, t.name))]
    assert names.index("grid") < names.index("where_we_work")


def test_the_grid_is_exactly_the_visits_and_old_cells_do_not_survive():
    # A cell left over from the old fold, with no visit behind it, must not outlive the rebuild.
    PulseGridCell.objects.create(lat_q=3000, lon_q=3000, country="NG", service_slug="chc", program_id=7, n=99)
    _visit(1)
    _visit(2, status="pending")
    _visit(3, flagged=True)
    _visit(4, service="kmc")
    entry = transforms.run("grid")
    assert entry["ok"] and entry["result"]["services_before"] == 99 and entry["result"]["services_after"] == 4
    cells = {(c.service_slug, c.n, c.approved_n, c.flagged_n) for c in PulseGridCell.objects.all()}
    assert cells == {("chc", 3, 2, 1), ("kmc", 1, 1, 0)}
    # The grid as it stood before the first rebuild is kept once.
    backup = PulseScalar.objects.get(key=transforms.GRID_BACKUP_KEY).value
    assert backup["cells"][0]["n"] == 99


def test_rebuilding_twice_gives_the_same_grid():
    _visit(1)
    _visit(2)
    transforms.run("grid")
    first = sorted(PulseGridCell.objects.values_list("lat_q", "lon_q", "service_slug", "program_id", "n"))
    transforms.run("grid")
    assert sorted(PulseGridCell.objects.values_list("lat_q", "lon_q", "service_slug", "program_id", "n")) == first


def test_the_grid_refuses_while_visit_rows_are_pruned(settings):
    settings.PULSE_EVENT_RETENTION_DAYS = 30
    PulseGridCell.objects.create(lat_q=1, lon_q=1, country="NG", service_slug="chc", program_id=7, n=5)
    with pytest.raises(core.CoreIncomplete):
        transforms.run("grid")
    assert PulseGridCell.objects.get().n == 5, "untouched"
    assert transforms.status()["grid"]["ok"] is False


def test_run_all_records_every_result_and_one_failure_does_not_stop_the_rest(monkeypatch):
    calls = []

    def boom():
        raise RuntimeError("source down")

    monkeypatch.setitem(transforms.REGISTRY, "a_boom", transforms.Transform("a_boom", ["visits"], boom, order=1))
    monkeypatch.setitem(
        transforms.REGISTRY,
        "b_ok",
        transforms.Transform("b_ok", ["visits"], lambda: calls.append(1) or {"n": 1}, order=2),
    )
    monkeypatch.setattr(transforms, "build_grid", lambda: {})
    for name in ("rollups", "grid", "where_we_work"):
        monkeypatch.setitem(
            transforms.REGISTRY, name, transforms.Transform(name, ["visits"], lambda: {"skipped": True}, order=50)
        )
    out = transforms.run_all()
    assert calls == [1]
    assert out["a_boom"]["ok"] is False and "source down" in out["a_boom"]["error"]
    assert transforms.status()["b_ok"]["result"] == {"n": 1}


def _rollups():
    from connect_labs.pulse.models import PulseRollup

    return {(r.opportunity_id, r.status): r.n for r in PulseRollup.objects.all()}


def test_rollups_follow_a_review_and_a_deletion():
    # The upsert this replaced left the pending count behind when a visit was approved,
    # and a deleted visit's count behind for good.
    _visit(1, status="pending")
    _visit(2, status="pending")
    transforms.run("rollups")
    assert _rollups() == {(1, "pending"): 2}
    PulseEvent.objects.filter(connect_visit_id=1).update(status="approved")
    PulseEvent.objects.filter(connect_visit_id=2).delete()
    entry = transforms.run("rollups")
    assert _rollups() == {(1, "approved"): 1}
    assert entry["result"]["visits_before"] == 2 and entry["result"]["visits_after"] == 1


def test_a_window_rebuild_leaves_older_hours_alone():
    from connect_labs.pulse import ingest

    _visit(1, status="pending", days_ago=10)
    _visit(2, status="pending", days_ago=1)
    ingest.rebuild_rollups()
    PulseEvent.objects.update(status="approved")
    ingest.rebuild_rollups(since=timezone.now() - dt.timedelta(days=4))
    from connect_labs.pulse.models import PulseRollup

    statuses = sorted(PulseRollup.objects.order_by("bucket_hour").values_list("status", flat=True))
    assert statuses == ["approved", "pending"], "the recent hour is rebuilt, the old one waits for the nightly"
    assert PulseRollup.objects.count() == 2


def test_the_grid_leaves_out_test_opportunities():
    from connect_labs.pulse.models import PulseOpportunity

    PulseOpportunity.objects.create(opportunity_id=1, name="Real", org_slug="a")
    PulseOpportunity.objects.create(opportunity_id=2, name="Test", org_slug="a", is_test=True)
    _visit(1)
    PulseEvent.objects.create(
        **{
            **{
                f: getattr(PulseEvent.objects.get(connect_visit_id=1), f)
                for f in (
                    "program_id",
                    "org_slug",
                    "lat",
                    "lon",
                    "country",
                    "service_slug",
                    "status",
                    "flagged",
                    "field_ts",
                    "sync_ts",
                )
            },
            "connect_visit_id": 2,
            "opportunity_id": 2,
        }
    )
    transforms.run("grid")
    assert sum(c.n for c in PulseGridCell.objects.all()) == 1


def test_a_rollup_rebuild_for_some_opportunities_leaves_the_others_alone():
    from connect_labs.pulse import ingest
    from connect_labs.pulse.models import PulseRollup

    _visit(1, status="pending")
    ingest.rebuild_rollups()
    PulseRollup.objects.create(bucket_hour=timezone.now(), opportunity_id=99, status="approved", n=7)
    PulseEvent.objects.update(status="approved")
    ingest.rebuild_rollups(since=timezone.now() - dt.timedelta(days=4), opportunity_ids=[1])
    assert _rollups() == {(1, "approved"): 1, (99, "approved"): 7}
