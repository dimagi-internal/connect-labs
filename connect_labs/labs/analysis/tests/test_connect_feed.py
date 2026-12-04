"""Connect's visits export kept up to date in place (connect_feed.py, source type connect_visits_feed).

The shared visits slot expires hourly and the next reader downloads every visit again, because that is
the only thing that re-reads a status change. These pin the feed that replaces that for an opted-in
pipeline: one whole download, then only new visits, the recent window again for status changes, a
daily full check that also removes deleted visits, and rows untouched when nothing changed.
"""

from contextlib import contextmanager
from datetime import timedelta
from types import SimpleNamespace

import pytest
from django.utils import timezone

from connect_labs.labs.analysis.backends.sql import connect_feed, incremental
from connect_labs.labs.analysis.backends.sql.models import RawSlotState, RawVisitCache
from connect_labs.labs.analysis.config import (
    CONNECT_FEED_RAW_SLOT,
    CONNECT_FEED_SOURCE,
    USER_VISITS_RAW_SLOT,
    raw_cache_slot,
)

OPP = 765


def visit(i, *, status="pending", days_old=1):
    created = (timezone.now() - timedelta(days=days_old)).isoformat()
    return {
        "id": i,
        "username": f"flw{i % 3}",
        "entity_id": f"m{i}",
        "visit_date": created[:10],
        "status": status,
        "date_created": created,
        "form_json": {"form": {"q": i}},
    }


class FakeExport:
    """Connect's /user_visits/ export: id keyset pages, forward or reverse, `page_size` rows each."""

    def __init__(self, visits):
        self.visits = {v["id"]: dict(v) for v in visits}
        self.calls = []
        self.rows_served = 0

    def paginate(self, endpoint, params=None, *, partial_ok=False):
        params = dict(params or {})
        self.calls.append(params)
        ordered = sorted(self.visits.values(), key=lambda v: v["id"], reverse=params.get("cursor_order") == "reverse")
        if "last_id" in params:
            ordered = [v for v in ordered if v["id"] > int(params["last_id"])]
        size = int(params.get("page_size", 5000))
        for start in range(0, len(ordered), size):
            page = [dict(v) for v in ordered[start : start + size]]
            self.rows_served += len(page)
            yield page


@pytest.fixture
def export(monkeypatch):
    holder = SimpleNamespace(export=FakeExport([visit(i) for i in range(1, 8)]))

    @contextmanager
    def client(**kwargs):
        yield holder.export

    monkeypatch.setattr("connect_labs.labs.integrations.connect.factory.get_export_client", client)
    monkeypatch.setattr(connect_feed, "PAGE_SIZE", 3)
    return holder


def config():
    return SimpleNamespace(data_source=SimpleNamespace(type=CONNECT_FEED_SOURCE), raw_slot_id=CONNECT_FEED_RAW_SLOT)


def catch_up(token="tok"):
    return incremental.maintain_raw(config(), OPP, access_token=token)


def rows():
    return RawVisitCache.objects.filter(opportunity_id=OPP, pipeline_id=CONNECT_FEED_RAW_SLOT)


def cursor():
    return RawSlotState.objects.get(opportunity_id=OPP, slot_id=CONNECT_FEED_RAW_SLOT).source_cursor


def age(**stamps):
    state = RawSlotState.objects.get(opportunity_id=OPP, slot_id=CONNECT_FEED_RAW_SLOT)
    c = dict(state.source_cursor)
    for key, delta in stamps.items():
        c[key] = (timezone.now() - delta).isoformat()
    state.source_cursor = c
    state.save()


def test_the_feed_has_its_own_slot_and_the_shared_one_is_untouched():
    assert raw_cache_slot(26664, CONNECT_FEED_SOURCE) == CONNECT_FEED_RAW_SLOT
    assert raw_cache_slot(26664, "connect_csv") == USER_VISITS_RAW_SLOT
    assert incremental.maintains_in_place(config())
    assert incremental.source_rows_cte(config()) == "", "the slot holds the contents: the table is the source"


@pytest.mark.django_db
def test_the_first_catch_up_is_the_one_whole_download(export):
    assert catch_up() == 7
    assert rows().count() == 7
    assert set(rows().values_list("expires_at", flat=True)) == {incremental.MAINTAINED_EXPIRY}
    assert cursor()["last_id"] == 7


@pytest.mark.django_db
def test_later_catch_ups_read_only_new_visits(export):
    catch_up()
    export.export.visits[8] = visit(8)
    export.export.rows_served = 0
    catch_up()
    assert rows().count() == 8
    assert export.export.calls[-1]["last_id"] == 7
    assert export.export.rows_served == 1, "only the new visit comes down, not the 7 already held"


@pytest.mark.django_db
def test_nothing_new_writes_nothing_but_says_when_it_was_caught_up(export):
    catch_up()
    before = {r.visit_id: r.changed_at for r in rows()}
    stamp_before = RawSlotState.objects.get(opportunity_id=OPP, slot_id=CONNECT_FEED_RAW_SLOT).updated_at
    catch_up()
    assert {r.visit_id: r.changed_at for r in rows()} == before
    state = RawSlotState.objects.get(opportunity_id=OPP, slot_id=CONNECT_FEED_RAW_SLOT)
    assert state.updated_at > stamp_before
    assert "caught_up_at" in state.source_cursor


@pytest.mark.django_db
def test_a_status_change_in_the_window_is_picked_up_and_only_that_row_is_rewritten(export):
    catch_up()
    before = {r.visit_id: r.changed_at for r in rows()}
    export.export.visits[5]["status"] = "approved"
    age(window_checked_at=timedelta(hours=1))
    catch_up()
    after = {r.visit_id: r.changed_at for r in rows()}
    assert rows().get(visit_id="5").status == "approved"
    assert [k for k in after if after[k] != before[k]] == ["5"], "unchanged rows are left alone"
    gen = RawSlotState.objects.get(opportunity_id=OPP, slot_id=CONNECT_FEED_RAW_SLOT).generation
    assert gen >= 1, "a changed row moves the generation (it may leave a group it was counted in)"


@pytest.mark.django_db
def test_the_window_stops_at_visits_older_than_its_days(export):
    export.export = FakeExport([visit(i, days_old=90 - i) for i in range(1, 61)])  # ids 1-60, newest 30 d+
    catch_up()
    age(window_checked_at=timedelta(hours=1))
    export.export.rows_served = 0
    catch_up()
    # Reverse pages of 3 from id 60 (30 days old) down: it stops at the first page reaching past 30 days.
    assert export.export.rows_served <= 6
    assert export.export.calls[-1]["cursor_order"] == "reverse"


@pytest.mark.django_db
def test_the_window_is_not_reread_on_every_catch_up(export):
    catch_up()
    calls = len(export.export.calls)
    catch_up()
    assert [c["cursor_order"] for c in export.export.calls[calls:]] == ["forward"]


@pytest.mark.django_db
def test_the_daily_full_check_catches_old_changes_and_removes_deleted_visits(export):
    catch_up()
    export.export.visits[1]["status"] = "rejected"  # an old visit's late change
    del export.export.visits[2]  # gone from Connect
    age(full_checked_at=timedelta(hours=25))
    catch_up()
    assert rows().get(visit_id="1").status == "rejected"
    assert not rows().filter(visit_id="2").exists()
    assert rows().count() == 6


@pytest.mark.django_db
def test_no_token_leaves_the_slot_as_it_is(export):
    catch_up()
    export.export.visits[9] = visit(9)
    assert catch_up(token=None) == 0
    assert rows().count() == 7


@pytest.mark.django_db
def test_a_stopped_catch_up_resumes_where_it_stopped(export, monkeypatch):
    export.export = FakeExport([visit(i) for i in range(1, 11)])
    pages = []

    def stop_after_two(deadline):
        pages.append(1)
        if len(pages) == 2:
            raise incremental.MaintenanceContinues()

    monkeypatch.setattr(connect_feed, "check_deadline", stop_after_two)
    with pytest.raises(incremental.MaintenanceContinues):
        catch_up()
    assert rows().count() == 6 and cursor()["last_id"] == 6
    monkeypatch.setattr(connect_feed, "check_deadline", lambda d: None)
    export.export.rows_served = 0
    catch_up()
    assert rows().count() == 10
    assert export.export.rows_served == 4, "it carries on from visit 6, not from the start"
