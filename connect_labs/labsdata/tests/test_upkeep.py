"""Held spaces (``labsdata/upkeep.py``): reading a saved data space keeps it ready for the
working day -- visits loaded, pipeline output (``p_*``) held and rebuilt when the visits
move, kept tables rebuilt -- in the background, as the person who read it.

What is pinned: a read marks the space held as its reader, at most once an hour, and only a
saved space; the upkeep runs as that person and stops when they can no longer open the space;
visits that moved rebuild the pipelines on those opportunities first and carry what the budget
did not reach to the next run, and never hold rows built from visits that have since moved;
a kept table whose visits moved is rebuilt, and the tables reading it follow it rather than
racing it.

THIS REPOSITORY IS PUBLIC. Every name and value here is invented.
"""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace

import pytest
from django.core.cache import cache as django_cache
from django.utils import timezone

from connect_labs.labs.analysis.backends.sql.models import RawVisitCache
from connect_labs.labsdata import kept, loads, pipelines, service, spaces, stored_indicators, tasks, upkeep
from connect_labs.labsdata.models import DataSpace, KeptTable

from .test_kept_tables import HOLDS, O1, O2, _caller, _keep, _q, _space, _visit, cache, connect, people  # noqa: F401

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def clean_cache():
    django_cache.clear()
    yield
    django_cache.clear()


def _held(space_id):
    return DataSpace.objects.values_list("held_until", "held_by__username").get(pk=space_id)


def test_a_read_holds_the_space_for_the_day_as_its_reader_at_most_once_an_hour(people, cache):  # noqa: F811
    opened = _space(people)
    assert _held(opened.id) == (None, None)
    _q(opened, people["bob"], "SELECT COUNT(*) FROM visits")
    until, who = _held(opened.id)
    assert who == "kept-bob" and until > timezone.now() + timedelta(hours=11)
    # Another read within the hour writes nothing (not even who read it).
    _q(opened, people["alice"], "SELECT COUNT(*) FROM visits")
    assert _held(opened.id) == (until, "kept-bob")
    # An hour on, the next read moves it and takes the reader.
    DataSpace.objects.filter(pk=opened.id).update(held_until=until - timedelta(hours=2))
    _q(opened, people["alice"], "SELECT COUNT(*) FROM visits")
    assert _held(opened.id)[1] == "kept-alice"
    assert spaces.held_space_ids() == [opened.id]


def test_only_a_saved_space_is_held(people, cache):  # noqa: F811
    generated = spaces.from_request(_caller(people["alice"]), opportunity_ids=[O1.id])
    service.query(_caller(people["alice"]), generated, "SELECT COUNT(*) FROM visits")
    assert spaces.held_space_ids() == []


def test_upkeep_stops_when_its_holder_can_no_longer_open_the_space(people, cache, monkeypatch):  # noqa: F811
    opened = _space(people)
    spaces.mark_held(opened, people["bob"])
    monkeypatch.setitem(HOLDS, "bob", {O1.id})  # bob lost O2
    loads = []
    monkeypatch.setattr(upkeep, "_load_visits", lambda caller, opps: loads.append(opps) or [])
    assert upkeep.run(opened.id)["skipped"] == "cannot_open"
    assert loads == []
    # A space nobody holds is not kept up.
    DataSpace.objects.filter(pk=opened.id).update(held_until=timezone.now() - timedelta(minutes=1))
    assert upkeep.run(opened.id)["skipped"] == "not_held"


def test_a_queued_check_is_skipped_once_its_space_no_longer_opens(people, cache, monkeypatch):  # noqa: F811
    opened = _space(people)
    ref = loads._reference(opened)
    checked = []
    monkeypatch.setattr(stored_indicators, "run_check", lambda selection: checked.append(selection) or {"kept": 0})
    assert tasks.check_stored_indicators(people["bob"].pk, ref) == {"kept": 0}
    with monkeypatch.context() as lost:
        lost.setitem(HOLDS, "bob", {O1.id})  # bob lost O2
        assert tasks.check_stored_indicators(people["bob"].pk, ref) == {"skipped": "cannot_open"}
    DataSpace.objects.filter(pk=opened.id).update(archived_at=timezone.now())
    assert tasks.check_stored_indicators(people["bob"].pk, ref) == {"skipped": "cannot_open"}
    assert len(checked) == 1


def test_a_table_whose_visits_moved_is_rebuilt_and_what_reads_it_follows(people, cache, monkeypatch):  # noqa: F811
    opened = _space(people)
    _keep(opened, people["alice"], "t_base", "SELECT visit_id, username FROM visits")
    _keep(opened, people["alice"], "t_workers", "SELECT DISTINCT username FROM t_base")
    spaces.mark_held(opened, people["bob"])

    def load(caller, opps):
        # The upkeep's refresh from Connect writes a new generation of O2's visits.
        RawVisitCache.objects.bulk_create([_visit(O2.id, i, gen=11) for i in range(5)])
        return [{"opportunity_id": O1.id}, {"opportunity_id": O2.id, "moved": True}]

    monkeypatch.setattr(upkeep, "_load_visits", load)
    built = []
    monkeypatch.setattr(kept, "_enqueue", built.append)
    report = upkeep.run(opened.id)
    base = KeptTable.objects.get(space_id=opened.id, name="t_base")
    workers = KeptTable.objects.get(space_id=opened.id, name="t_workers")
    # Only the base: the table reading it is rebuilt after it, never from its old rows.
    assert report["tables"] == [base.pk] and built == [base.pk]
    assert base.status == KeptTable.QUEUED and base.requested_by == people["bob"]
    kept.run_build(base.pk)
    assert KeptTable.objects.get(pk=workers.pk).status == KeptTable.QUEUED
    kept.run_build(workers.pk)
    out = _q(opened, people["alice"], "SELECT COUNT(*) FROM t_base")
    assert "stale_tables" not in out and out["rows"] == [[14]]


class _Rel:
    def __init__(self, pid):
        self.pipeline_id, self.name = pid, f"p_{pid}"


def test_pipelines_rebuild_moved_first_carry_the_rest_hold_only_current(people, cache, monkeypatch):  # noqa: F811
    opened = _space(people)
    spaces.mark_held(opened, people["alice"])
    opps = [SimpleNamespace(id=i) for i in (1, 2, 3, 4, 5)]
    selection = SimpleNamespace(opportunities=opps, relations=[_Rel(77)], workflow={"id": 3})
    fake = SimpleNamespace(id=opened.id, selection=selection, saved=True)
    monkeypatch.setattr(spaces, "open", lambda caller, space_id: fake)
    monkeypatch.setattr(spaces, "kept_tables", lambda o: KeptTable.objects.none())
    # Visits moved on 2 and 3; opportunity 5 has no p_ rows at all.
    monkeypatch.setattr(
        upkeep,
        "_load_visits",
        lambda caller, o: [{"opportunity_id": 2, "moved": True}, {"opportunity_id": 3, "moved": True}],
    )
    monkeypatch.setattr(upkeep.engine, "pipeline_status", lambda o, r: {"p_77": {1: 9, 2: 9, 3: 9, 4: 9, 5: 0}})
    asked = []

    def refill(caller, sel, todo, budget_seconds):
        asked.append(list(todo))
        assert caller.user == people["alice"] and budget_seconds <= upkeep.BUDGET_SECONDS
        # The budget reaches 2 only; 3 and 5 are left.
        return {"rebuilt": [todo[0]], "failed": [], "pending": todo[1:]}

    monkeypatch.setattr(pipelines, "refill", refill)
    holds = []
    monkeypatch.setattr(upkeep, "_hold_pipelines", lambda ids, rels, minutes: holds.append(sorted(ids)) or 0)
    report = upkeep.run(opened.id)
    assert asked == [[2, 3, 5]]
    assert report["pipelines"]["pending"] == [3, 5]
    # 3 moved and was not rebuilt: its old rows are not held (they expire; the query says so).
    assert holds == [[1, 2, 4]]
    # The next run starts with what was left, even though nothing moved since.
    monkeypatch.setattr(upkeep, "_load_visits", lambda caller, o: [])
    upkeep.run(opened.id)
    assert asked[1][:2] == [3, 5]


def test_rows_of_visits_that_moved_are_not_held_until_they_are_rebuilt(people, cache, monkeypatch):  # noqa: F811
    opened = _space(people)
    spaces.mark_held(opened, people["alice"])
    opps = [SimpleNamespace(id=i) for i in (1, 2, 3)]
    selection = SimpleNamespace(opportunities=opps, relations=[_Rel(77)], workflow={"id": 3})
    fake = SimpleNamespace(id=opened.id, selection=selection, saved=True)
    monkeypatch.setattr(spaces, "open", lambda caller, space_id: fake)
    monkeypatch.setattr(spaces, "kept_tables", lambda o: KeptTable.objects.none())
    monkeypatch.setattr(upkeep.engine, "pipeline_status", lambda o, r: {"p_77": {1: 9, 2: 9, 3: 9}})
    asked, holds = [], []
    monkeypatch.setattr(upkeep, "_hold_pipelines", lambda ids, rels, minutes: holds.append(sorted(ids)) or 0)

    def upkeep_run(*, moved=(), failed=(), pending=()):
        def refill(caller, sel, todo, budget_seconds):
            asked.append(list(todo))
            return {
                "rebuilt": [o for o in todo if o not in failed and o not in pending],
                "failed": [{"opportunity_id": o, "error": "x"} for o in failed],
                "pending": list(pending),
            }

        monkeypatch.setattr(pipelines, "refill", refill)
        monkeypatch.setattr(upkeep, "_load_visits", lambda c, o: [{"opportunity_id": i, "moved": True} for i in moved])
        upkeep.run(opened.id)

    # The visits of 2 and 3 move once. 2 fails to rebuild, then fails again; 3 waits, then fails.
    upkeep_run(moved=[2, 3], failed=[2], pending=[3])
    upkeep_run(failed=[3, 2])
    upkeep_run()
    # What waited goes before what failed, so a rebuild that keeps failing holds up nothing else.
    assert asked == [[2, 3], [3, 2], [3, 2]]
    assert holds == [[1], [1], [1, 2, 3]]


def test_beat_queues_one_upkeep_per_held_space(people, monkeypatch):  # noqa: F811
    from connect_labs.labsdata import tasks

    a = _space(people)
    _space(people)  # never read: not kept up
    spaces.mark_held(a, people["alice"])
    sent = []
    monkeypatch.setattr(tasks.upkeep_space, "delay", sent.append)
    assert tasks.space_upkeep() == 1 and sent == [a.id]
