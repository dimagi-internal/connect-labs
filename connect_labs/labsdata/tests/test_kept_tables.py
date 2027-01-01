"""Kept tables (``labsdata/kept.py``): a query's result kept in a data space as ``t_<name>``,
read by later queries in the space -- on real Postgres, through the reader role and its
row-level security, with holdings faked at ``scopes.holdings`` as ``test_spaces`` does.

What is pinned: a chain of short queries each over the table before it (the analysis that
needed 20k-character queries); a table reads only under the grants of every opportunity it
was built from, enforced by the database; it is built as a person who may open the space now;
a query over one whose sources moved on says STALE; caps fail a build and keep the old rows;
archiving deletes tables and rows.

THIS REPOSITORY IS PUBLIC. Every name and value here is invented.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from canopy_sdk.testing.built_once import built_once
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import Client
from django.utils import timezone

from connect_labs.labs.access import scopes
from connect_labs.labs.analysis.backends.sql.models import RawVisitCache
from connect_labs.labs.analysis.config import USER_VISITS_RAW_SLOT
from connect_labs.labsdata import engine, kept, limits, scope, service, spaces
from connect_labs.labsdata.models import DataSpace, KeptTable
from connect_labs.labsdata.scope import Opportunity

pytestmark = pytest.mark.django_db

O1 = Opportunity(id=9811, name="Opp One", llo="LLO A")
O2 = Opportunity(id=9812, name="Opp Two", llo="LLO B")
O3 = Opportunity(id=9813, name="Opp Three", llo="LLO C")
DIRECTORY = {o.id: o for o in (O1, O2, O3)}
HOLDS = {"alice": {O1.id, O2.id, O3.id}, "bob": {O1.id, O2.id}, "carol": {O1.id}}


@built_once
def people():
    User = get_user_model()
    return {name: User.objects.create_user(username=f"kept-{name}", password="x") for name in HOLDS}


@pytest.fixture(autouse=True)
def connect(monkeypatch):
    def holdings(caller):
        user = caller.user or getattr(caller.request, "user", None)
        opps = HOLDS.get((getattr(user, "username", "") or "").removeprefix("kept-"), set())
        return scopes.Holdings(org_slugs=frozenset(), opportunity_ids=frozenset(opps), program_ids=frozenset())

    monkeypatch.setattr(scopes, "holdings", holdings)
    monkeypatch.setattr(scopes, "_token_for", lambda user: "tok")
    monkeypatch.setattr(scope, "directory", lambda caller: dict(DIRECTORY))


def _visit(opp, n, *, gen=10, lat="1.0"):
    return RawVisitCache(
        opportunity_id=opp,
        pipeline_id=USER_VISITS_RAW_SLOT,
        visit_count=gen,
        expires_at=timezone.now() + timedelta(hours=1),
        visit_id=f"{opp}-{gen}-{n}",
        username=f"flw{n % 3}",
        entity_id=f"case-{opp}-{n % 4}",
        visit_date=date(2026, 9, 1) + timedelta(days=n),
        status="approved",
        form_json={"form": {"gps": {"lat": lat}, "weight": str(1500 + n)}},
    )


@built_once
def cache():
    RawVisitCache.objects.bulk_create(
        [_visit(O1.id, i) for i in range(9)]
        + [_visit(O2.id, i) for i in range(4)]
        + [_visit(O3.id, i) for i in range(5)]
    )


def _caller(user):
    return scopes.Caller(user=user, access_token="tok")


def _space(people, opps=(O1, O2)) -> spaces.OpenSpace:
    space = DataSpace.objects.create(name="KMC", opportunity_ids=[o.id for o in opps], created_by=people["alice"])
    space.managers.add(people["alice"])
    return spaces.open(_caller(people["alice"]), space.pk)


def _keep(opened, user, name, sql) -> KeptTable:
    item = kept.request_save(opened, user, name, sql)
    kept.run_build(item.pk)
    item.refresh_from_db()
    return item


def _q(opened, user, sql):
    return service.query(_caller(user), spaces.open(_caller(user), opened.id), sql)


def test_a_chain_of_short_queries_each_over_the_one_before(people, cache):
    opened = _space(people)
    base = _keep(
        opened,
        people["alice"],
        "t_base",
        "SELECT visit_id, opportunity_id, username, (form_json #>> '{form,weight}')::int AS weight FROM visits",
    )
    assert base.status == KeptTable.READY, base.error
    assert base.row_count == 13 and base.opportunity_ids == [O1.id, O2.id]
    assert [c[0] for c in base.columns] == ["visit_id", "opportunity_id", "username", "weight"]
    per_worker = _keep(
        opened,
        people["alice"],
        "t_per_worker",
        "SELECT username, COUNT(*) AS n, MAX(weight) AS top FROM t_base GROUP BY 1",
    )
    assert per_worker.status == KeptTable.READY, per_worker.error and per_worker.reads == ["t_base"]
    out = _q(opened, people["bob"], "SELECT SUM(n) AS visits, MAX(top) AS heaviest FROM t_per_worker")
    assert out["rows"] == [[13, 1508]]
    assert out["column_types"] == ["numeric", "integer"]
    assert out["kept_tables"]["t_per_worker"]["stale"] is False and "stale_tables" not in out


def test_the_database_shows_a_table_only_to_a_statement_granted_all_its_sources(people, cache):
    opened = _space(people)
    base = _keep(opened, people["alice"], "t_base", "SELECT visit_id FROM visits")
    rel = kept.relations(opened)[0]
    sql = "WITH " + engine.kept_cte(rel)[0] + " SELECT COUNT(*) FROM t_base"
    params = engine.kept_cte(rel)[1]
    full = engine.visit_grants([O1, O2])
    # Granted the table and every source: its rows.
    assert engine._execute(sql, params, full) == (["count"], [[0]])  # no kept grant: nothing
    _cols, _types, rows = engine._execute_typed(sql, params, full, None, [base.pk])
    assert rows == [[13]]
    # The kept grant but only one of its two sources (what a statement over O1 alone holds):
    # the database shows nothing, whatever the app asked for.
    _cols, _types, rows = engine._execute_typed(sql, params, engine.visit_grants([O1]), None, [base.pk])
    assert rows == [[0]]
    # And the engine never grants it to a statement over fewer opportunities.
    assert engine.kept_grants([O1], [rel]) == [] and engine.kept_grants([O1, O2, O3], [rel]) == [base.pk]


def test_only_the_spaces_own_tables_are_relations(people, cache):
    mine = _space(people)
    _keep(mine, people["alice"], "t_base", "SELECT visit_id FROM visits")
    other = _space(people)
    with pytest.raises(engine.QueryError) as e:
        _q(other, people["alice"], "SELECT COUNT(*) FROM t_base")
    assert e.value.code == "table_not_allowed"


def test_a_build_runs_as_a_person_who_may_open_the_space_now(people, cache):
    opened = _space(people)
    item = kept.request_save(opened, people["bob"], "t_base", "SELECT visit_id FROM visits")
    HOLDS["bob"] = {O1.id}  # bob lost O2 before the worker got to it
    try:
        kept.run_build(item.pk)
    finally:
        HOLDS["bob"] = {O1.id, O2.id}
    item.refresh_from_db()
    assert item.status == KeptTable.FAILED and "could not open the space" in item.error and not item.has_rows


def test_a_query_over_a_table_whose_visits_moved_on_says_stale(people, cache):
    opened = _space(people)
    _keep(opened, people["alice"], "t_base", "SELECT visit_id, username FROM visits")
    _keep(opened, people["alice"], "t_workers", "SELECT DISTINCT username FROM t_base")
    # O2's visits are reloaded: a new generation, as a refresh from Connect leaves it.
    RawVisitCache.objects.bulk_create([_visit(O2.id, i, gen=11) for i in range(5)])
    out = _q(opened, people["alice"], "SELECT COUNT(*) FROM t_workers")
    assert out["notes"][0].startswith("STALE: ")
    assert "t_base, which it reads, is itself stale" in out["stale_tables"]["t_workers"]
    direct = _q(opened, people["alice"], "SELECT COUNT(*) FROM t_base")
    assert any(f"[{O2.id}]" in r for r in direct["stale_tables"]["t_base"])
    # Rebuilding the base rebuilds what reads it, and the note goes.
    item = opened.space.kept_tables.get(name="t_base")
    kept.request_rebuild(opened, people["alice"], item)
    kept.run_build(item.pk)
    kept.run_build(opened.space.kept_tables.get(name="t_workers").pk)
    again = _q(opened, people["alice"], "SELECT COUNT(*) FROM t_base")
    assert "stale_tables" not in again and again["rows"] == [[14]]
    assert "stale_tables" not in _q(opened, people["alice"], "SELECT COUNT(*) FROM t_workers")


def test_a_build_past_a_cap_fails_and_keeps_the_rows_it_had(people, cache, monkeypatch):
    opened = _space(people)
    item = _keep(opened, people["alice"], "t_base", "SELECT visit_id FROM visits WHERE opportunity_id = 9812")
    assert item.row_count == 4
    monkeypatch.setattr(limits, "MAX_TABLE_ROWS", 5)
    kept.request_save(opened, people["alice"], "t_base", "SELECT visit_id FROM visits")
    kept.run_build(item.pk)
    item.refresh_from_db()
    assert item.status == KeptTable.FAILED and "more than 5 rows" in item.error
    out = _q(opened, people["alice"], "SELECT COUNT(*) FROM t_base")
    assert out["rows"] == [[4]] and "its last rebuild failed" in out["notes"][0]


def test_names_cycles_and_unbuilt_tables_are_refused_in_words(people, cache):
    opened = _space(people)
    with pytest.raises(kept.KeptError) as e:
        kept.request_save(opened, people["alice"], "p_base", "SELECT 1 AS one")
    assert e.value.code == "bad_name"
    a = _keep(opened, people["alice"], "t_a", "SELECT visit_id FROM visits")
    _keep(opened, people["alice"], "t_b", "SELECT visit_id FROM t_a")
    with pytest.raises(kept.KeptError) as e:
        kept.request_save(opened, people["alice"], "t_a", "SELECT visit_id FROM t_b")
    assert e.value.code == "reads_itself"
    assert a.status == KeptTable.READY
    kept.request_save(opened, people["alice"], "t_later", "SELECT 1 AS one")
    with pytest.raises(engine.QueryError) as e:
        _q(opened, people["alice"], "SELECT * FROM t_later")
    assert e.value.code == "table_not_ready"


def test_a_member_changes_only_their_own_table_and_a_manager_any(people, cache):
    opened = _space(people)
    _keep(opened, people["alice"], "t_base", "SELECT visit_id FROM visits")
    as_bob = spaces.open(_caller(people["bob"]), opened.id)
    with pytest.raises(spaces.NotManager):
        kept.request_save(as_bob, people["bob"], "t_base", "SELECT username FROM visits")
    mine = _keep(as_bob, people["bob"], "t_bobs", "SELECT username FROM visits")
    spaces.delete_kept_table(as_bob, mine)
    assert not KeptTable.objects.filter(pk=mine.pk).exists()


def test_archiving_the_space_deletes_its_tables_and_their_rows(people, cache):
    opened = _space(people)
    item = _keep(opened, people["alice"], "t_base", "SELECT visit_id FROM visits")
    spaces.archive(opened)
    assert not KeptTable.objects.filter(pk=item.pk).exists()
    with connection.cursor() as c:
        c.execute("SELECT COUNT(*) FROM labsdata_kept_row WHERE table_id = %s", [item.pk])
        assert c.fetchone()[0] == 0


def test_a_build_is_audited_with_a_hash_never_the_sql(people, cache):
    from connect_labs.audit_trail.models import AuditEvent

    opened = _space(people)
    item = _keep(opened, people["alice"], "t_base", "SELECT visit_id FROM visits WHERE username = 'flw1'")
    events = AuditEvent.objects.filter(resource_type=kept.RESOURCE_TYPE, resource_id=str(item.pk))
    assert sorted(e.opportunity_id for e in events) == [O1.id, O2.id]
    for e in events:
        assert "flw1" not in str(e.metadata) and e.metadata["sql_sha256"]


def test_data_explain_plans_a_query_over_a_kept_table(people, cache):
    opened = _space(people)
    _keep(opened, people["alice"], "t_base", "SELECT visit_id FROM visits")
    out = service.explain(
        _caller(people["alice"]), spaces.open(_caller(people["alice"]), opened.id), "SELECT COUNT(*) FROM t_base"
    )
    assert out


# --- the page's API and the agent's tool -------------------------------------------------


def _client(user):
    from django.test import Client

    c = Client()
    c.force_login(user)
    return c


def _post(client, url, body=None):
    import json

    return client.post(url, json.dumps(body or {}), content_type="application/json")


def test_the_page_keeps_lists_rebuilds_and_deletes_a_table_as_the_person(people, cache):
    opened = _space(people)
    alice, bob = _client(people["alice"]), _client(people["bob"])
    res = _post(
        bob, f"/labs/data/api/spaces/{opened.id}/tables/", {"name": "t_base", "sql": "SELECT visit_id FROM visits"}
    )
    assert res.status_code == 200, res.content
    table = res.json()["table"]
    assert table["status"] == KeptTable.QUEUED and table["saved_by"] == "kept-bob"
    # A name it refuses says why.
    bad = _post(bob, f"/labs/data/api/spaces/{opened.id}/tables/", {"name": "Base", "sql": "SELECT 1"})
    assert bad.status_code == 400 and bad.json()["error"] == "bad_name"
    kept.run_build(table["id"])
    listed = alice.get(f"/labs/data/api/spaces/{opened.id}/tables/").json()
    assert [t["name"] for t in listed["tables"]] == ["t_base"] and listed["tables"][0]["row_count"] == 13
    assert listed["caps"] == limits.kept_caps()
    assert "rows" not in listed["tables"][0]
    # Anyone in the space may rebuild; only its saver or a manager may delete.
    assert _post(alice, f"/labs/data/api/spaces/{opened.id}/tables/{table['id']}/rebuild/").status_code == 200
    assert KeptTable.objects.get(pk=table["id"]).status == KeptTable.QUEUED
    other = DataSpace.objects.create(name="Two", opportunity_ids=[O1.id], created_by=people["alice"])
    other.managers.add(people["alice"])
    carol_t = kept.request_save(
        spaces.open(_caller(people["alice"]), other.pk), people["alice"], "t_mine", "SELECT 1 AS n"
    )
    assert (
        _post(_client(people["carol"]), f"/labs/data/api/spaces/{other.pk}/tables/{carol_t.pk}/delete/").status_code
        == 403
    )
    assert _post(alice, f"/labs/data/api/spaces/{opened.id}/tables/{table['id']}/delete/").json() == {"deleted": 1}
    assert not KeptTable.objects.filter(pk=table["id"]).exists()


def test_someone_outside_the_space_cannot_reach_its_tables(people, cache):
    opened = _space(people, opps=(O1, O3))
    _keep(opened, people["alice"], "t_base", "SELECT visit_id FROM visits")
    # bob does not hold O3: the space does not open for him, so neither do its tables.
    res = _client(people["bob"]).get(f"/labs/data/api/spaces/{opened.id}/tables/")
    assert res.status_code in (403, 404)


def test_the_agent_reads_a_tables_definition_and_freshness_never_its_rows(people, cache, monkeypatch):
    from connect_labs.mcp.tool_registry import MCPToolError
    from connect_labs.mcp.tools import labsdata as tools

    monkeypatch.setattr(tools, "_caller", _caller)
    opened = _space(people)
    _keep(opened, people["alice"], "t_base", "SELECT visit_id, username FROM visits")
    out = tools.data_table(people["bob"], space_id=opened.id, table="t_base")
    assert out["name"] == "t_base" and out["row_count"] == 13 and out["status"] == KeptTable.READY
    assert [c["name"] for c in out["columns"]] == ["visit_id", "username"]
    assert out["stale"] is False and out["caps"] == limits.kept_caps()
    assert not {"rows", "sample_rows"} & set(out)
    with pytest.raises(MCPToolError):
        tools.data_table(people["bob"], space_id=opened.id, table="t_nope")
    items = tools._space_items(spaces.open(_caller(people["bob"]), opened.id), counts=True)
    assert [t["name"] for t in items["tables"]] == ["t_base"] and items["table_caps"] == limits.kept_caps()
    assert items["tables"][0]["row_count"] == 13


@pytest.mark.parametrize("cleared", [True, False])
def test_an_agent_without_clearance_is_told_no_count_with_a_spaces_tables(people, cache, monkeypatch, cleared):
    from connect_labs.labs import canopy_panel
    from connect_labs.mcp.tools import labsdata as tools

    monkeypatch.setattr(tools, "_caller", _caller)
    monkeypatch.setattr(tools, "_from_canopy", lambda: True)
    monkeypatch.setattr(service, "related_registries", lambda *a: [])
    monkeypatch.setattr(service.indicator_offer, "find", lambda *a: [])
    monkeypatch.setattr("connect_labs.labsdata.worker_names.refresh", lambda *a: None)
    monkeypatch.setattr(
        canopy_panel, "call_sensitive_data_clearance", lambda *a, **k: canopy_panel.Clearance(cleared, "")
    )
    opened = _space(people)
    _keep(opened, people["alice"], "t_base", "SELECT visit_id, username FROM visits")
    out = tools.describe(people["bob"], space_id=opened.id)
    [table] = out["space"]["items"]["tables"]
    assert out["sensitive_data_visible_to_you"] is cleared
    assert table["name"] == "t_base" and ("row_count" in table) is cleared


# --- saved dataspace tables never outlive the source data they were built from ---------------
# (``kept.source_expiry``, ``purge_expired``, ``rebuild_expired``): a build stamps the earliest
# expiry of what it read; past it the rows are not readable and a query says ``table_expired``; the
# purge deletes the rows and keeps the definition; opening the space (describe, query, the page's
# list) rebuilds an expired table as the person opening it, and the tables reading it follow.


def _rows_stored(table_id: int) -> int:
    with connection.cursor() as c:
        c.execute("SELECT COUNT(*) FROM public.labsdata_kept_row WHERE table_id = %s", [table_id])
        return c.fetchone()[0]


def _expire_sources():
    """The visit cache's hour is up (what happens to every source an hour after it loads)."""
    RawVisitCache.objects.update(expires_at=timezone.now() - timedelta(minutes=1))


def _expire(*items):
    """Rows built long enough ago, and past their sources' expiry."""
    KeptTable.objects.filter(pk__in=[i.pk for i in items]).update(
        expires_at=timezone.now() - timedelta(minutes=1), built_at=timezone.now() - timedelta(hours=2)
    )


def test_a_build_expires_with_the_earliest_of_its_sources(people, cache):
    soonest = timezone.now() + timedelta(minutes=20)
    RawVisitCache.objects.filter(opportunity_id=O2.id).update(expires_at=soonest)
    opened = _space(people)
    base = _keep(opened, people["alice"], "t_base", "SELECT visit_id, opportunity_id FROM visits")
    assert base.status == KeptTable.READY, base.error
    assert base.expires_at == soonest
    # A table over another never outlives it.
    KeptTable.objects.filter(pk=base.pk).update(expires_at=timezone.now() + timedelta(minutes=5))
    per_opp = _keep(
        opened, people["alice"], "t_per_opp", "SELECT opportunity_id, COUNT(*) AS n FROM t_base GROUP BY 1"
    )
    base.refresh_from_db()
    assert per_opp.expires_at == base.expires_at
    assert kept.as_dict(opened, per_opp)["expires_at"] == base.expires_at.isoformat()


def test_past_its_expiry_a_table_is_not_read_and_a_query_says_so(people, cache):
    opened = _space(people)
    base = _keep(opened, people["alice"], "t_base", "SELECT visit_id FROM visits")
    _expire(base)
    base.refresh_from_db()
    assert base.expired and not base.has_rows
    assert kept.relations(opened) == []
    with pytest.raises(engine.QueryError) as e:
        # A query does not wait for the rebuild it starts: it is told, in words.
        service.query(_caller(people["bob"]), spaces.open(_caller(people["bob"]), opened.id), "SELECT * FROM t_base")
    assert e.value.code == "table_expired" and "never outlives its sources" in e.value.message


def test_the_purge_deletes_the_rows_and_keeps_the_definition(people, cache):
    opened = _space(people)
    base = _keep(opened, people["alice"], "t_base", "SELECT visit_id FROM visits")
    live = _keep(opened, people["alice"], "t_live", "SELECT COUNT(*) AS n FROM visits")
    assert _rows_stored(base.pk) == 13
    _expire(base)
    assert kept.purge_expired() == [base.pk]
    base.refresh_from_db()
    assert _rows_stored(base.pk) == 0 and base.row_count == 0 and base.size_bytes == 0
    assert base.status == KeptTable.EXPIRED and base.sql == "SELECT visit_id FROM visits"
    # A table still inside its sources' life is untouched.
    assert _rows_stored(live.pk) == 1
    assert kept.purge_expired() == []


def test_a_table_built_before_this_rule_counts_as_expired(people, cache):
    opened = _space(people)
    base = _keep(opened, people["alice"], "t_base", "SELECT visit_id FROM visits")
    KeptTable.objects.filter(pk=base.pk).update(expires_at=None)
    assert kept.purge_expired() == [base.pk] and _rows_stored(base.pk) == 0


def test_opening_the_space_rebuilds_an_expired_table_as_the_person_and_what_reads_it_follows(people, cache):
    opened = _space(people)
    base = _keep(opened, people["alice"], "t_base", "SELECT visit_id, opportunity_id FROM visits")
    per_opp = _keep(
        opened, people["alice"], "t_per_opp", "SELECT opportunity_id, COUNT(*) AS n FROM t_base GROUP BY 1"
    )
    _expire(base, per_opp)
    # bob opens the space (data_describe): the rows go, and the root table is queued as him.
    service.describe(_caller(people["bob"]), spaces.open(_caller(people["bob"]), opened.id), include_fields=False)
    base.refresh_from_db()
    per_opp.refresh_from_db()
    assert _rows_stored(base.pk) == 0 and _rows_stored(per_opp.pk) == 0
    assert base.status == KeptTable.QUEUED and base.requested_by == people["bob"]
    assert per_opp.status == KeptTable.EXPIRED  # waits for the table it reads
    # The visits were loaded again (a fresh hour) and the worker builds it: the table reading it follows.
    RawVisitCache.objects.update(expires_at=timezone.now() + timedelta(hours=1))
    kept.run_build(base.pk)
    per_opp.refresh_from_db()
    assert per_opp.status == KeptTable.QUEUED and per_opp.requested_by == people["bob"]
    kept.run_build(per_opp.pk)
    out = _q(opened, people["bob"], "SELECT SUM(n) AS n FROM t_per_opp")
    assert out["rows"] == [[13]]


def test_opening_does_not_loop_on_a_table_its_sources_were_already_ending_for(people, cache):
    opened = _space(people)
    _expire_sources()
    base = _keep(opened, people["alice"], "t_base", "SELECT visit_id FROM visits")
    assert base.expired  # built from visits already past their hour
    assert kept.rebuild_expired(spaces.open(_caller(people["bob"]), opened.id), people["bob"]) == []


def test_the_page_lists_tables_after_rebuilding_expired_ones(people, cache):
    opened = _space(people)
    base = _keep(opened, people["alice"], "t_base", "SELECT visit_id FROM visits")
    _expire(base)
    client = Client()
    client.force_login(people["alice"])
    resp = client.get(f"/labs/data/api/spaces/{opened.id}/tables/")
    assert resp.status_code == 200, resp.content[:300]
    row = resp.json()["tables"][0]
    assert row["name"] == "t_base" and row["expired"] is True and row["status"] == KeptTable.QUEUED


def test_a_table_over_visits_the_space_no_longer_reads_is_not_an_empty_answer(people, cache):
    alice = people["alice"]
    opened = _space(people)
    item = _keep(opened, alice, "t_base", "SELECT visit_id FROM visits")
    spaces.update_sources(opened, spaces.generate(_caller(alice), [O1.id]))
    with pytest.raises(engine.QueryError) as e:
        _q(opened, alice, "SELECT COUNT(*) FROM t_base")
    assert e.value.code == "table_not_ready" and "Rebuild" in e.value.message
    now = spaces.open(_caller(alice), opened.id)
    assert any(str(O2.id) in r for r in kept.stale_reasons(now, KeptTable.objects.get(pk=item.pk)))
    kept.request_rebuild(now, alice, KeptTable.objects.get(pk=item.pk))
    kept.run_build(item.pk)
    assert _q(opened, alice, "SELECT COUNT(*) FROM t_base")["rows"] == [[9]]
    # And one the space has since grown past says so.
    spaces.update_sources(now, spaces.generate(_caller(alice), [O1.id, O2.id]))
    wider = _q(opened, alice, "SELECT COUNT(*) FROM t_base")
    assert wider["rows"] == [[9]] and any(str(O2.id) in r for r in wider["stale_tables"]["t_base"])


def test_rows_built_from_an_older_definition_say_so(people, cache):
    alice = people["alice"]
    opened = _space(people)
    _keep(opened, alice, "t_base", "SELECT visit_id FROM visits WHERE opportunity_id = 9812")
    item = kept.request_save(opened, alice, "t_base", "SELECT visit_id FROM visits")
    out = _q(opened, alice, "SELECT COUNT(*) FROM t_base")
    assert out["rows"] == [[4]] and "definition" in out["stale_tables"]["t_base"][0]
    kept.run_build(item.pk)
    assert "stale_tables" not in _q(opened, alice, "SELECT COUNT(*) FROM t_base")


def test_a_failing_build_does_not_cancel_the_definition_saved_while_it_ran(people, cache, monkeypatch):
    alice = people["alice"]
    opened = _space(people)
    item = kept.request_save(opened, alice, "t_base", "SELECT visit_id FROM visits")
    real = engine.run_query

    def redefined_meanwhile(*a, **k):
        monkeypatch.setattr(engine, "run_query", real)
        kept.request_save(opened, alice, "t_base", "SELECT visit_id FROM visits LIMIT 2")
        raise engine.QueryError("timeout", "ran too long")

    monkeypatch.setattr(engine, "run_query", redefined_meanwhile)
    kept.run_build(item.pk)
    item.refresh_from_db()
    assert item.status == KeptTable.QUEUED and not item.error
    kept.run_build(item.pk)
    item.refresh_from_db()
    assert item.status == KeptTable.READY and item.row_count == 2


def test_a_build_that_breaks_is_marked_failed_and_still_raises(people, cache, monkeypatch):
    opened = _space(people)
    item = kept.request_save(opened, people["alice"], "t_base", "SELECT visit_id FROM visits")

    def broken(*a, **k):
        raise RuntimeError("secret detail")

    monkeypatch.setattr(spaces, "open", broken)
    with pytest.raises(RuntimeError):
        kept.run_build(item.pk)
    item.refresh_from_db()
    assert item.status == KeptTable.FAILED and "RuntimeError" in item.error and "secret" not in item.error
