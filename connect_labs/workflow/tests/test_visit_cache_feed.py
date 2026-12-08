"""The cache fill and the change feed (connect_visits_feed).

A workflow's fill downloads every visit of each opportunity into the shared visits slot before it runs
the pipelines: ten minutes for MBW's 152k visits. A workflow whose Connect visits come only through the
feed reads nothing from that slot, so the download is skipped and each pipeline brings its own slot up
to date. Any workflow that still reads the shared slot fills exactly as before.
"""

from types import SimpleNamespace

import pytest

from connect_labs.labs.analysis.config import CONNECT_FEED_SOURCE, USER_VISITS_SOURCE
from connect_labs.workflow import visit_cache


def _definition(pipeline_ids):
    return SimpleNamespace(
        id=7,
        opportunity_ids=[765],
        pipeline_sources=[{"pipeline_id": p, "alias": f"p{p}"} for p in pipeline_ids],
        data={},
        program_id=60,
        opportunity_id=None,
    )


class _DAO:
    access_token = "connect-token"

    def __init__(self, definition):
        self._definition = definition

    def get_definition(self, definition_id):
        return self._definition


class Slots:
    def __init__(self, types):
        self.types = types
        self.downloads = 0
        self.runs = []
        self.ttl_extended = []

    def factory(self, access_token, owner_scope, sources=None):
        def manager(opp, pid):
            kind = self.types[pid]
            return SimpleNamespace(
                config=None if kind is None else SimpleNamespace(data_source=SimpleNamespace(type=kind)),
                slot_resolved=kind is not None,
                whole_raw_visit_count=lambda: 10,
                get_raw_visit_count=lambda: 10,
                extend_raw_cache_ttl=lambda minutes, pid=pid: self.ttl_extended.append(pid),
                hold_computed_caches=lambda minutes: 0,
            )

        def fetch_raw(opp, pid):
            self.downloads += 1
            return 10

        def run_pipeline(opp, pid):
            self.runs.append(pid)
            return {"rows": [1], "metadata": {}}

        return manager, fetch_raw, run_pipeline

    def fill(self):
        return visit_cache.ensure_visit_cache(
            _DAO(_definition(list(self.types))), 7, program_id=60, slot_factory=self.factory
        )


def test_a_feed_only_workflow_skips_the_whole_download():
    slots = Slots({26664: CONNECT_FEED_SOURCE, 26665: "cchq_forms", 28693: "labs_audits"})
    report = slots.fill()
    assert slots.downloads == 0, "nothing reads the shared slot, so it is not downloaded"
    assert slots.runs == [26664, 26665, 28693], "every pipeline still runs, which catches the feed up"
    assert report["failed"] == []
    raw = {s["pipeline_id"]: s["raw"] for s in report["opportunities"][0]["slots"]}
    assert raw[26664] == "maintained"
    assert 26664 not in slots.ttl_extended, "a maintained slot is not held on the clock"


@pytest.mark.parametrize(
    "types",
    [
        {26664: USER_VISITS_SOURCE, 26665: "cchq_forms"},
        {26664: CONNECT_FEED_SOURCE, 26700: USER_VISITS_SOURCE},
        {26664: CONNECT_FEED_SOURCE, 26665: None},  # a config that could not be resolved reads the shared slot
    ],
)
def test_any_reader_of_the_shared_slot_keeps_the_download(types):
    slots = Slots(types)
    slots.fill()
    assert slots.downloads >= 1


def test_a_failing_feed_pipeline_is_reported_not_raised():
    slots = Slots({26664: CONNECT_FEED_SOURCE})

    def boom(opp, pid):
        raise RuntimeError("Connect export down")

    def factory(access_token, owner_scope, sources=None):
        manager, fetch_raw, _ = Slots.factory(slots, access_token, owner_scope, sources)
        return manager, fetch_raw, boom

    report = visit_cache.ensure_visit_cache(_DAO(_definition([26664])), 7, program_id=60, slot_factory=factory)
    assert report["failed"] == [765]
    assert "Connect export down" in report["opportunities"][0]["error"]


@pytest.mark.django_db
def test_cache_state_counts_the_feed_slot():
    from datetime import UTC, datetime

    from connect_labs.labs.analysis.backends.sql.models import RawVisitCache
    from connect_labs.labs.analysis.config import CONNECT_FEED_RAW_SLOT
    from connect_labs.workflow.snapshot_runtime import cache_state

    assert cache_state([765])["cold_cache"]
    RawVisitCache.objects.create(
        opportunity_id=765,
        pipeline_id=CONNECT_FEED_RAW_SLOT,
        visit_count=1,
        expires_at=datetime(2999, 1, 1, tzinfo=UTC),
        visit_id="1",
        username="u",
    )
    state = cache_state([765])
    assert not state["cold_cache"] and state["opportunities_with_data"] == [765]


@pytest.mark.django_db
def test_cache_state_never_fetches_the_cached_rows():
    """It asks whether a live row EXISTS, once per opportunity. Fetching the rows was every cached
    visit of the opportunity on every poll of a live preview, and paged the ALB latency alarm (#3523)."""
    from datetime import UTC, datetime

    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    from connect_labs.labs.analysis.backends.sql.models import RawVisitCache
    from connect_labs.labs.analysis.config import USER_VISITS_RAW_SLOT
    from connect_labs.workflow.snapshot_runtime import cache_state

    for i in range(5):
        RawVisitCache.objects.create(
            opportunity_id=765,
            pipeline_id=USER_VISITS_RAW_SLOT,
            visit_count=5,
            expires_at=datetime(2999, 1, 1, tzinfo=UTC),
            visit_id=str(i),
            username="u",
        )
    with CaptureQueriesContext(connection) as queries:
        state = cache_state([765, 766])
    assert state["opportunities_with_data"] == [765] and state["opportunities_missing"] == [766]
    assert state["partial_cache"] and not state["cold_cache"]
    assert len(queries) == 2
    assert all("LIMIT 1" in q["sql"] for q in queries), [q["sql"] for q in queries]
