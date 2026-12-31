"""``labsdata/loads.py``: a call that loads missing data answers within its budget, and what it
did not wait for carries on.

The calls that ran for 65, 116 and 598 seconds (December 2026) were each held by ONE slow
opportunity, so every test here has work that outlasts the call's budget.

THIS REPOSITORY IS PUBLIC. Every name and value here is invented.
"""

from __future__ import annotations

import json
import time
from types import SimpleNamespace
from unittest import mock

import pytest
from django.core.cache import cache as django_cache
from django.test import Client

from connect_labs.labsdata import loads, service, spaces, tasks

from .test_kept_tables import HOLDS, O1, O2, O3, _caller, _visit, cache, connect, people  # noqa: F401

pytestmark = pytest.mark.django_db

O2_AND_O3 = [O2.id, O3.id]


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    django_cache.clear()
    monkeypatch.setattr(loads, "BUDGET_SECONDS", 0.2)
    monkeypatch.setattr(loads, "POLL_SECONDS", 0.02)
    yield
    django_cache.clear()


@pytest.fixture
def queue(monkeypatch):
    """The jobs queued, as the worker would receive them. None runs until a test runs it."""
    sent = []
    monkeypatch.setattr(tasks.load_missing, "delay", lambda *args: sent.append(args))
    return sent


@pytest.fixture
def connect_visits(monkeypatch):
    """Connect's visits, stored as the real loader stores them. ``slow`` runs before each one."""
    state = SimpleNamespace(asked=[], slow=lambda oid: None, fail=set())

    def fetch(*, opportunity_id, **_):
        state.asked.append(opportunity_id)
        state.slow(opportunity_id)
        if opportunity_id in state.fail:
            raise RuntimeError("export failed")
        rows = [_visit(opportunity_id, i, gen=3) for i in range(3)]
        type(rows[0]).objects.bulk_create(rows)
        return rows

    analysis = mock.MagicMock()
    analysis.backend.fetch_raw_visits.side_effect = fetch
    monkeypatch.setattr("connect_labs.labs.analysis.pipeline.AnalysisPipeline", lambda **_: analysis)
    return state


def _space(people, who="alice", opps=O2_AND_O3):  # noqa: F811
    return spaces.from_request(_caller(people[who]), opportunity_ids=opps)


def _load(people, who="alice", opps=O2_AND_O3):  # noqa: F811
    return loads.load_missing(_caller(people[who]), _space(people, who, opps))


def test_a_call_answers_at_its_budget_and_the_next_one_collects_the_rest(
    people, queue, connect_visits, monkeypatch  # noqa: F811
):
    started = time.monotonic()
    loaded, rebuilt = _load(people)
    assert 0.2 <= time.monotonic() - started < 2
    assert loaded == [{"opportunity_id": O2.id, "pending": True}, {"opportunity_id": O3.id, "pending": True}]
    assert rebuilt is None and len(queue) == 1

    # A call while the slow opportunity is being read says which is done, and joins the job.
    during = []
    connect_visits.slow = lambda oid: oid == O3.id and during.append(_load(people))
    loads.run(*queue[0])
    assert during == [([{"opportunity_id": O3.id, "pending": True}], None)] and len(queue) == 1
    assert connect_visits.asked == O2_AND_O3
    assert service.missing_visits(_space(people).selection.opportunities) == []
    assert _load(people) == ([], None) and len(queue) == 1


def test_a_page_waits_seconds_not_the_agents_budget(people, queue, monkeypatch):  # noqa: F811
    """Each page call holds a web thread, and the page calls until the load is done: at the
    agent's 25 s that was one thread held for the whole load, and a latency page (2026-12-31)."""
    assert loads.PAGE_WAIT_SECONDS <= 5  # well under the 10 s the latency alarm counts
    monkeypatch.setattr(loads, "BUDGET_SECONDS", 15)
    monkeypatch.setattr(loads, "PAGE_WAIT_SECONDS", 0.1)
    client = Client()
    client.force_login(people["alice"])
    body = json.dumps({"opportunity_ids": O2_AND_O3, "load_missing": True})
    started = time.monotonic()
    with mock.patch("connect_labs.labsdata.views._caller", lambda request: _caller(people["alice"])):
        response = client.post("/labs/data/api/describe/", body, content_type="application/json")
    assert time.monotonic() - started < 10
    assert response.status_code == 200, response.content
    assert [v.get("pending") for v in response.json()["loaded"]] == [True, True] and len(queue) == 1


def test_work_that_finishes_in_time_is_in_the_same_answer(people, connect_visits, monkeypatch):  # noqa: F811
    monkeypatch.setattr(tasks.load_missing, "delay", lambda *args: loads.run(*args))
    connect_visits.fail = {O3.id}
    loaded, _ = _load(people)
    assert loaded == [
        {"opportunity_id": O2.id, "loaded_visits": 3},
        {"opportunity_id": O3.id, "error": "export failed"},
    ]


def test_a_failure_nobody_waited_for_is_reported_once_then_tried_again(
    people, queue, connect_visits, monkeypatch  # noqa: F811
):
    monkeypatch.setattr(loads, "COLLECTED_SECONDS", 0)  # expires as it is collected
    connect_visits.fail = {O2.id, O3.id}
    _load(people)
    loads.run(*queue[0])
    loaded, _ = _load(people)
    assert [v["error"] for v in loaded] == ["export failed"] * 2 and len(queue) == 1
    _load(people)
    assert len(queue) == 2


def test_pipelines_left_over_are_pending_then_collected(people, queue, cache, monkeypatch):  # noqa: F811
    space = _space(people, opps=[O1.id, O2.id])
    monkeypatch.setattr(service, "stale_pipeline_opportunities", lambda selection: [O1.id, O2.id])
    monkeypatch.setattr(spaces, "from_request", lambda caller, **ref: space)
    ran, during = [], []

    def run_pipeline(oid, pid):
        ran.append(oid)
        if oid == O2.id:  # the slow one: ask while it runs
            during.append(loads.load_missing(_caller(people["alice"]), space)[1])
        return {"metadata": {"error": "bad column"}} if oid == O2.id else {}

    space.selection.relations.append(SimpleNamespace(pipeline_id=77))
    object.__setattr__(space.selection, "workflow", {"id": 3, "scope": {}})
    monkeypatch.setattr(
        service.pipelines,
        "read_workflow",
        lambda *a, **k: (SimpleNamespace(pipeline_sources=[], data={}), "tok", {}, []),
    )
    monkeypatch.setattr(
        "connect_labs.workflow.visit_cache._default_slot", lambda *a: (None, lambda o, p: 0, run_pipeline)
    )
    _, rebuilt = loads.load_missing(_caller(people["alice"]), space)
    assert rebuilt == {"rebuilt": [], "failed": [], "pending": [O1.id, O2.id], "refresh_queued": True}
    loads.run(*queue[0])
    assert during == [{"rebuilt": [O1.id], "failed": [], "pending": [O2.id], "refresh_queued": True}]
    _, rebuilt = loads.load_missing(_caller(people["alice"]), space)
    assert rebuilt["rebuilt"] == [O1.id] and rebuilt["pending"] == [] and "refresh_queued" not in rebuilt
    assert [f["opportunity_id"] for f in rebuilt["failed"]] == [O2.id] and "bad column" in rebuilt["failed"][0][
        "error"
    ]
    assert ran == [O1.id, O2.id] and len(queue) == 1


def test_the_worker_loads_nothing_for_someone_who_lost_a_source(
    people, queue, connect_visits, monkeypatch  # noqa: F811
):
    _load(people)
    monkeypatch.setitem(HOLDS, "alice", {O2.id})
    loads.run(*queue[0])
    assert connect_visits.asked == []
    monkeypatch.setitem(HOLDS, "alice", {O1.id, O2.id, O3.id})
    loaded, _ = _load(people)
    assert {v["opportunity_id"] for v in loaded if v.get("error")} == set(O2_AND_O3)


def test_the_queue_carries_no_token_and_people_do_not_share_a_job(people, queue, monkeypatch):  # noqa: F811
    _load(people, "alice", [O2.id])
    assert "tok" not in repr(queue[0])
    monkeypatch.setitem(HOLDS, "bob", {O2.id})
    _load(people, "bob", [O2.id])
    assert [args[2] for args in queue] == [people["alice"].pk, people["bob"].pk]


def test_a_job_a_deploy_interrupted_goes_on_where_it_stopped(people, queue, connect_visits):  # noqa: F811
    _load(people)

    def killed(oid):
        if oid == O3.id:
            raise SystemExit

    connect_visits.slow = killed
    with pytest.raises(SystemExit):
        loads.run(*queue[0])
    connect_visits.slow = lambda oid: None
    loads.run(*queue[0])  # the broker delivers it again
    assert connect_visits.asked == [O2.id, O3.id, O3.id]


def test_a_dead_job_is_replaced_and_its_late_copy_does_nothing(people, queue, connect_visits):  # noqa: F811
    _load(people)
    django_cache.clear()  # its heartbeat stopped: the entry lapsed
    _load(people)
    assert len(queue) == 2
    assert loads.run(*queue[0]) == {"skipped": "superseded"} and connect_visits.asked == []
    assert loads.run(*queue[1])["visits"] == 2


def test_a_job_out_of_time_leaves_the_rest_to_the_next_call(people, queue, connect_visits, monkeypatch):  # noqa: F811
    monkeypatch.setattr(loads, "JOB_SECONDS", -1)  # the first opportunity uses it all up
    _load(people)
    loads.run(*queue[0])
    assert connect_visits.asked == [O2.id]
    loaded, _ = _load(people)
    assert loaded == [{"opportunity_id": O3.id, "pending": True}]
    assert len(queue) == 2 and queue[1][4] == [O3.id]


def test_a_queue_that_is_down_is_reported(people, monkeypatch):  # noqa: F811
    monkeypatch.setattr(tasks.load_missing, "delay", mock.Mock(side_effect=OSError("no broker")))
    loaded, _ = _load(people)
    assert ["could not be started" in v["error"] for v in loaded] == [True, True]


def test_one_opportunity_may_outlast_the_lease(people, queue, connect_visits, monkeypatch):  # noqa: F811
    """The 598 s call waited ten minutes on one opportunity: the job must not look dead meanwhile."""
    monkeypatch.setattr(loads, "LEASE_SECONDS", 0.5)
    monkeypatch.setattr(loads, "HEARTBEAT_SECONDS", 0.05)
    _load(people)
    connect_visits.slow = lambda oid: oid == O3.id and (time.sleep(1), _load(people))
    loads.run(*queue[0])
    assert len(queue) == 1 and connect_visits.asked == O2_AND_O3
