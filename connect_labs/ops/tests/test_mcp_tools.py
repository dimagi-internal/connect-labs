"""The ops_* MCP tools: who may call them, what they return, and what they never return."""

from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from canopy_sdk.testing.built_once import built_once
from django.db import connection
from django.utils import timezone

from connect_labs.audit_trail.models import AuditEvent
from connect_labs.labs import canopy
from connect_labs.mcp import token_scopes
from connect_labs.mcp.testing import call_tool, mint_token
from connect_labs.mcp.tool_registry import _REGISTRY, MCPToolError
from connect_labs.ops import access
from connect_labs.users.models import User

OPS_TOOLS = {
    "ops_audit_events": {},
    "ops_db_connections": {},
    "ops_query_stats": {},
    "ops_cache_stats": {},
    "ops_db_storage": {},
    "ops_store_copies": {"opportunity_id": -1_000_000_001, "slot_id": -5},
    "ops_user_lookup": {"usernames": ["someone"]},
    "ops_ai_review_tally": {"job_id": 1},
    "ops_warehouse_status": {},
    "ops_explain_data_query": {"opportunity_ids": [901], "sql": "SELECT COUNT(*) FROM visits"},
    "ops_area_usage": {},
}

T0 = datetime(2026, 11, 20, 14, 0, tzinfo=UTC)


@built_once
def staff(db):
    user = User.objects.create(username="ops-staff", email="ops-staff@dimagi.com")
    _, raw = mint_token(user, name="ops")
    return user, raw


@built_once
def outsider(db):
    user = User.objects.create(username="ops-outsider", email="someone@partner.org")
    _, raw = mint_token(user, name="ops")
    return user, raw


def _ok(envelope):
    result = envelope.get("result") or {}
    assert not result.get("isError"), envelope
    return result["structuredContent"]


def _error(envelope):
    result = envelope.get("result") or {}
    assert result.get("isError"), envelope
    return result["structuredContent"]["error"]


def _event(minutes, **kw):
    defaults = {"action": "read", "source": "web", "username": "viewer-a", "path": "/labs/x/"}
    defaults.update(kw)
    return AuditEvent.objects.create(occurred_at=T0 + timedelta(minutes=minutes), **defaults)


# --- who may call them ------------------------------------------------------------------


def test_every_ops_tool_is_registered_read_only():
    for name in OPS_TOOLS:
        assert name in _REGISTRY, name
        assert _REGISTRY[name].is_write is False, name


def test_no_restricted_or_delegated_scope_reaches_an_ops_tool():
    """Deny-by-default holds: only a full-access caller can reach them."""
    every_scope_tool = set().union(*canopy.SCOPE_TOOLS.values())
    for name in OPS_TOOLS:
        assert name not in token_scopes.RESTRICTED_TOOLS
        assert name not in token_scopes.COMMCARE_TOOLS
        assert name not in every_scope_tool


@pytest.mark.django_db
@pytest.mark.parametrize("tool", sorted(OPS_TOOLS))
def test_a_non_dimagi_user_is_refused(outsider, tool):
    _, raw = outsider
    assert _error(call_tool(raw, tool, OPS_TOOLS[tool]))["code"] == "PERMISSION_DENIED"


@pytest.mark.django_db(transaction=True)
def test_a_no_user_visit_token_cannot_reach_them():
    """Through the real ASGI app: a restricted PAT of a Dimagi user neither lists nor calls them."""
    from config.asgi import build_application
    from connect_labs.mcp.tests.test_delegation import _run_mcp

    user = User.objects.create(username="ops-restricted", email="ops-restricted@dimagi.com")
    _, raw = mint_token(user, name="restricted", scope=token_scopes.NO_USERVISIT_DATA)

    async def work(mcp_client):
        tools = await mcp_client.list_tools()
        called = await mcp_client.call_tool("ops_db_connections", {}, raise_on_error=False)
        return tools, called

    tools, called = _run_mcp(build_application(), {"Authorization": f"Bearer {raw}"}, None, work)
    assert not {t.name for t in tools} & set(OPS_TOOLS)
    assert called.is_error
    assert "scope does not include ops_db_connections" in called.content[0].text


@pytest.mark.django_db
def test_the_ops_budget_runs_out(staff, settings):
    settings.MCP_OPS_RATE_LIMIT = "2/m"
    _, raw = staff
    _ok(call_tool(raw, "ops_db_connections", {}))
    _ok(call_tool(raw, "ops_db_connections", {}))
    assert _error(call_tool(raw, "ops_db_connections", {}))["code"] == "RATE_LIMITED"


# --- the read-only transaction ----------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_read_only_refuses_a_write_and_gives_the_connection_back():
    with connection.cursor() as cur:
        cur.execute("SHOW statement_timeout")
        before = cur.fetchone()[0]
    with pytest.raises(Exception, match="read-only"):
        with access.read_only() as cur:
            cur.execute("INSERT INTO labs_audit_event (event_uuid) VALUES (gen_random_uuid())")
    with access.read_only() as cur:
        cur.execute("SHOW statement_timeout")
        assert cur.fetchone()[0] == "15s"
    with connection.cursor() as cur:
        cur.execute("SHOW statement_timeout")
        assert cur.fetchone()[0] == before
    # And the connection writes again afterwards: the read-only mode did not leak.
    User.objects.create(username="after-read-only")


@pytest.mark.django_db
def test_read_only_inside_an_open_transaction_does_not_leak():
    with access.read_only() as cur:
        cur.execute("SELECT 1")
    User.objects.create(username="still-writable")


def test_safe_metadata_drops_credentials_and_bounds_strings():
    out = access.safe_metadata(
        {"endpoint": "/export/x/user_visits/", "access_token": "abc", "nested": {"API_KEY": "k", "n": 3}}
        | {"long": "x" * 1000}
    )
    assert out["endpoint"] == "/export/x/user_visits/"
    assert "access_token" not in out
    assert out["nested"] == {"n": 3}
    assert len(out["long"]) <= access.METADATA_STRING_CHARS + 1


def test_require_ops_refuses_anonymous():
    with pytest.raises(MCPToolError):
        access.require_ops(None)


# --- ops_audit_events -------------------------------------------------------------------


@pytest.mark.django_db
def test_audit_events_lists_the_window_oldest_first_without_personal_fields(staff):
    _, raw = staff
    _event(1, ip_address="10.1.2.3", user_agent="UA/1", user_email="viewer@x.org", metadata={"token": "t", "n": 1})
    _event(2, source="mcp", path="mcp:pipeline_preview", record_count=55_000, request_id="req-1")
    _event(90)  # outside the window
    out = _ok(call_tool(raw, "ops_audit_events", {"start": "2026-11-20T14:00:00Z", "end": "2026-11-20T15:00:00Z"}))
    assert [e["path"] for e in out["events"]] == ["/labs/x/", "mcp:pipeline_preview"]
    first = out["events"][0]
    for personal in ("ip_address", "user_agent", "user_email"):
        assert personal not in first
    assert first["metadata"] == {"n": 1}
    assert first["occurred_at"] == "2026-11-20T14:01:00Z"
    assert out["truncated"] is False


@pytest.mark.django_db
def test_audit_events_filters_by_request_id_and_reads_naive_times_as_utc(staff):
    _, raw = staff
    _event(2, request_id="req-1")
    _event(3, request_id="req-2")
    out = _ok(
        call_tool(
            raw, "ops_audit_events", {"start": "2026-11-20 14:00", "request_id": "req-2", "end": "2026-11-20T15:00"}
        )
    )
    assert out["window"]["start"] == "2026-11-20T14:00:00Z"
    assert [e["request_id"] for e in out["events"]] == ["req-2"]


@pytest.mark.django_db
def test_audit_events_groups_by_minute_and_source(staff):
    _, raw = staff
    _event(1)
    _event(1, record_count=10)
    _event(1, source="celery")
    _event(2)
    out = _ok(
        call_tool(
            raw,
            "ops_audit_events",
            {"start": "2026-11-20T14:00:00Z", "end": "2026-11-20T14:10:00Z", "group_by": ["minute", "source"]},
        )
    )
    groups = {(g["minute"], g["source"]): (g["events"], g["records"]) for g in out["groups"]}
    assert groups[("2026-11-20T14:01:00Z", "web")] == (2, 10)
    assert groups[("2026-11-20T14:01:00Z", "celery")] == (1, None)
    assert groups[("2026-11-20T14:02:00Z", "web")] == (1, None)


@pytest.mark.django_db
def test_audit_events_caps_the_window(staff):
    _, raw = staff
    error = _error(
        call_tool(raw, "ops_audit_events", {"start": "2026-11-01T00:00:00Z", "end": "2026-11-03T00:00:00Z"})
    )
    assert error["code"] == "INVALID_SCHEMA"
    # ...but a grouped count may cover a week.
    _ok(
        call_tool(
            raw,
            "ops_audit_events",
            {"start": "2026-11-01T00:00:00Z", "end": "2026-11-03T00:00:00Z", "group_by": ["hour"]},
        )
    )


@pytest.mark.django_db
def test_audit_events_records_who_asked(staff):
    user, raw = staff
    _ok(
        call_tool(
            raw,
            "ops_audit_events",
            {"username": "viewer-a", "start": "2026-11-20T14:00:00Z", "end": "2026-11-20T15:00:00Z"},
        )
    )
    row = AuditEvent.objects.filter(resource_type="ops:ops_audit_events").latest("occurred_at")
    assert row.username == user.username
    assert row.metadata["asked"]["username"] == "viewer-a"


# --- ops_db_connections / ops_query_stats -----------------------------------------------


@pytest.mark.django_db
def test_db_connections_reports_counts_never_addresses(staff):
    _, raw = staff
    out = _ok(call_tool(raw, "ops_db_connections", {"top": 3}))
    assert isinstance(out["max_connections"], int)
    assert out["total"] == sum(db["total"] for db in out["databases"].values())
    for db in out["databases"].values():
        for state in db["states"].values():
            assert isinstance(state["clients"], int)


@pytest.mark.django_db
def test_query_stats_reads_pg_stat_statements_or_says_it_is_missing(staff):
    _, raw = staff
    envelope = call_tool(raw, "ops_query_stats", {"order_by": "calls", "limit": 5})
    if envelope["result"].get("isError"):
        assert _error(envelope)["code"] == "NOT_FOUND"
        return
    out = envelope["result"]["structuredContent"]
    assert out["order_by"] == "calls"
    assert len(out["statements"]) <= 5
    for s in out["statements"]:
        assert "'" not in s["query"]


@pytest.mark.django_db
def test_query_stats_order_by_is_a_fixed_list(staff):
    _, raw = staff
    envelope = call_tool(raw, "ops_query_stats", {"order_by": "calls; DROP TABLE x"})
    assert envelope["result"]["isError"]


# --- ops_cache_stats --------------------------------------------------------------------


@pytest.mark.django_db
def test_cache_stats_reports_an_opportunitys_slots(staff):
    from connect_labs.labs.analysis.backends.sql.models import RawVisitCache

    _, raw = staff
    expires = timezone.now() + timedelta(hours=1)
    for i in range(3):
        RawVisitCache.objects.create(
            opportunity_id=4242, pipeline_id=-1, visit_count=3, expires_at=expires, visit_id=str(i), username="w"
        )
    RawVisitCache.objects.create(
        opportunity_id=4242, pipeline_id=7, visit_count=-5, expires_at=expires, visit_id="s", username="w"
    )
    fake_info = {"used_memory": 10, "keyspace_hits": 3, "keyspace_misses": 1, "db0": {"keys": 9, "expires": 2}}
    with patch("django_redis.get_redis_connection") as conn:
        conn.return_value.info.return_value = fake_info | {"some_key_name": "never-returned"}
        out = _ok(call_tool(raw, "ops_cache_stats", {"opportunity_id": 4242}))
    assert out["redis"]["hit_rate"] == 0.75
    assert out["redis"]["keyspace"] == {"db0": {"keys": 9, "expires": 2}}
    assert "some_key_name" not in out["redis"]
    slots = {s["pipeline_id"]: s for s in out["opportunity"]["raw_slots"]}
    assert slots[-1]["rows"] == 3 and slots[-1]["sentinel_rows"] == 0
    assert slots[7]["sentinel_rows"] == 1 and slots[7]["min_visit_count"] == -5
    assert "labs_raw_visit_cache" in {t["table"] for t in out["tables"]}


@pytest.mark.django_db
def test_cache_stats_keeps_the_rest_when_counting_the_slots_times_out(staff):
    from connect_labs.ops import mcp_tools

    def slow(opportunity_id):
        with connection.cursor() as cur:
            cur.execute("SET LOCAL statement_timeout = 50")
            cur.execute("SELECT pg_sleep(5)")

    _, raw = staff
    with patch.object(mcp_tools, "_raw_slots", slow):
        out = _ok(call_tool(raw, "ops_cache_stats", {"opportunity_id": 4242}))
    assert out["opportunity"]["raw_slots"] is None
    assert "took too long" in out["opportunity"]["raw_slots_unavailable"]
    assert out["opportunity"]["slot_states"] == []
    assert "labs_raw_visit_cache" in {t["table"] for t in out["tables"]}


@pytest.mark.django_db
def test_cache_stats_without_redis_still_answers(staff):
    _, raw = staff
    out = _ok(call_tool(raw, "ops_cache_stats", {}))
    assert out["redis"]["available"] is False
    assert "opportunity" not in out


# --- ops_db_storage ---------------------------------------------------------------------


@pytest.mark.django_db
def test_db_storage_sizes_the_databases_and_the_largest_tables(staff):
    _, raw = staff
    out = _ok(call_tool(raw, "ops_db_storage", {"top": 5}))
    current = [d for d in out["databases"] if d["current"]]
    assert len(current) == 1 and current[0]["database"] == out["database"]
    assert current[0]["total_bytes"] > 0
    assert out["instance_bytes_readable"] >= current[0]["total_bytes"]
    assert 0 < len(out["tables"]) <= 5
    sizes = [t["total_bytes"] for t in out["tables"]]
    assert sizes == sorted(sizes, reverse=True)
    first = out["tables"][0]
    assert first["total_bytes"] >= first["heap_bytes"]
    assert set(first) >= {
        "table",
        "schema",
        "index_bytes",
        "toast_bytes",
        "live_tuples",
        "dead_tuples",
        "last_autovacuum",
    }
    assert not any(t["schema"].startswith("pg_") for t in out["tables"])


@pytest.mark.django_db
def test_db_storage_records_who_asked(staff):
    user, raw = staff
    _ok(call_tool(raw, "ops_db_storage", {}))
    event = AuditEvent.objects.filter(resource_type="ops:ops_db_storage").latest("occurred_at")
    assert event.username == user.username
    assert event.metadata["asked"]["top"] == 15


# --- ops_user_lookup --------------------------------------------------------------------


@pytest.mark.django_db
def test_user_lookup_resolves_usernames_and_emails_and_nothing_else(staff, settings):
    settings.LABS_AGENT_ACCOUNT_EMAILS = ["agent@dimagi-ai.com"]
    _, raw = staff
    User.objects.create(username="flw-viewer", email="viewer@partner.org", name="V", phone_number="+1555")
    User.objects.create(username="the-agent", email="Agent@dimagi-ai.com")
    out = _ok(
        call_tool(
            raw,
            "ops_user_lookup",
            {"usernames": ["flw-viewer", "nobody"], "emails": ["agent@dimagi-ai.com", "gone@x.org"]},
        )
    )
    users = {u["username"]: u for u in out["users"]}
    assert users["flw-viewer"]["email"] == "viewer@partner.org"
    assert set(users["flw-viewer"]) == {
        "username",
        "email",
        "name",
        "is_active",
        "date_joined",
        "last_login",
        "is_dimagi",
        "is_agent_account",
    }
    assert users["the-agent"]["is_agent_account"] is True and users["the-agent"]["is_dimagi"] is True
    assert out["not_found"] == {"usernames": ["nobody"], "emails": ["gone@x.org"]}
    asked = AuditEvent.objects.filter(resource_type="ops:ops_user_lookup").latest("occurred_at")
    assert "flw-viewer" in asked.resource_id


@pytest.mark.django_db
def test_user_lookup_needs_something_to_look_up(staff):
    _, raw = staff
    assert _error(call_tool(raw, "ops_user_lookup", {}))["code"] == "INVALID_SCHEMA"


# --- ops_ai_review_tally ----------------------------------------------------------------


@pytest.mark.django_db
def test_ai_review_tally_returns_only_the_tally(staff):
    from connect_labs.labs.synthetic.models import LabsLocalRecord

    _, raw = staff
    job = LabsLocalRecord.objects.create(
        experiment="audit",
        type="AuditCreationJob",
        opportunity_id=10_123,
        username="viewer-a",
        data={
            "status": "completed",
            "result": {
                "sessions": [{"visits": 3}],
                "ai_review": {
                    "agent_id": "scale_validation",
                    "total_reviewed": 47,
                    "skip_reasons": {"image_download_failed": 47},
                    "something_else": "not returned",
                },
            },
        },
    )
    out = _ok(call_tool(raw, "ops_ai_review_tally", {"job_id": job.id}))
    assert out["status"] == "completed"
    assert out["ai_review"] == {
        "agent_id": "scale_validation",
        "total_reviewed": 47,
        "skip_reasons": {"image_download_failed": 47},
    }
    assert "sessions" not in out


@pytest.mark.django_db
def test_ai_review_tally_of_an_unknown_job(staff):
    _, raw = staff
    assert _error(call_tool(raw, "ops_ai_review_tally", {"job_id": 987654}))["code"] == "NOT_FOUND"


# --- ops_warehouse_status ---------------------------------------------------------------


@pytest.mark.django_db
def test_warehouse_status_names_failures_and_staleness(staff):
    from connect_labs.pulse.models import PulseScalar

    _, raw = staff
    now = timezone.now()
    PulseScalar.objects.create(
        key="warehouse_reconcile",
        value={
            "at": now.isoformat(),
            "read": 10,
            "failed": [],
            "refused": [],
            "no_access": [292],
            "changed_opportunities": {"1": {}},
        },
    )
    PulseScalar.objects.create(
        key="warehouse_reconcile_works",
        value={"at": (now - timedelta(days=3)).isoformat(), "failed": ["opp 9: boom"], "refused": []},
    )
    PulseScalar.objects.create(
        key="warehouse_transforms",
        value={"grid": {"ok": True, "started_at": now.isoformat(), "seconds": 2.0}},
    )
    out = _ok(call_tool(raw, "ops_warehouse_status", {}))
    assert out["visit_reconcile"]["no_access_count"] == 1
    assert "changed_opportunities" not in out["visit_reconcile"]
    problems = " | ".join(out["problems"])
    assert "works reconcile: 1 failed" in problems and "works reconcile: last run" in problems
    assert "transform rollups: never built" in problems
    assert "visit reconcile" not in problems, "a missing grant (no_access) is not a failure"
    assert out["transforms"]["grid"]["ok"] is True


# --- ops_explain_data_query ---------------------------------------------------------------


def _relations(node):
    yield node.get("Relation Name") or node.get("Function Name")
    for child in node.get("Plans") or []:
        yield from _relations(child)


def _cached_visits(opp, n):
    from connect_labs.labs.analysis.backends.sql.models import RawVisitCache
    from connect_labs.labs.analysis.config import USER_VISITS_RAW_SLOT

    RawVisitCache.objects.bulk_create(
        RawVisitCache(
            opportunity_id=opp,
            pipeline_id=USER_VISITS_RAW_SLOT,
            visit_count=n,
            expires_at=timezone.now() + timedelta(hours=1),
            visit_id=f"{opp}-{i}",
            username="flw",
            status="approved",
            form_json={"form": {"x": i}},
        )
        for i in range(n)
    )


def test_explain_data_query_plans_the_data_query_statement_as_the_reader(staff):
    """The plan is of data_query's own statement, made as labs_data_reader: its row-level policy
    (its call to labsdata_granted()) is in the plan, and no row of the cache comes back."""
    _, raw = staff
    _cached_visits(901, 5)
    out = _ok(
        call_tool(
            raw,
            "ops_explain_data_query",
            {"opportunity_ids": [901], "sql": "SELECT username, COUNT(*) FROM visits GROUP BY 1"},
        )
    )
    assert out["analyze"] is False
    relations = set(_relations(out["plan"][0]["Plan"]))
    assert "labs_raw_visit_cache" in relations
    assert "labsdata_granted" in relations, "planned as the reader role, under its row-level policy"
    summary = out["summary"]
    assert summary["total_cost"] > 0 and summary["cache_reads"]
    assert all(r["Relation Name"] == "labs_raw_visit_cache" for r in summary["cache_reads"])
    assert "flw" not in str(out), "no row content: the statement is planned, never executed"
    assert out["cache_statistics"]["among_most_common_opportunities"].keys() == {"901"}


def test_explain_data_query_without_the_plan(staff):
    _, raw = staff
    out = _ok(
        call_tool(
            raw,
            "ops_explain_data_query",
            {"opportunity_ids": [901, 902], "sql": "SELECT COUNT(*) FROM visits", "include_plan": False},
        )
    )
    assert "plan" not in out and out["summary"]["cache_reads"]
    assert out["opportunity_ids"] == [901, 902]


def test_explain_data_query_refuses_what_data_query_refuses(staff):
    _, raw = staff
    err = _error(
        call_tool(raw, "ops_explain_data_query", {"opportunity_ids": [901], "sql": "SELECT * FROM auth_user"})
    )
    assert err["code"] == "INVALID_SCHEMA"
    err = _error(call_tool(raw, "ops_explain_data_query", {"opportunity_ids": [901], "sql": "DELETE FROM visits"}))
    assert err["code"] == "INVALID_SCHEMA"


def test_explain_data_query_audits_the_hash_never_the_sql(staff):
    import hashlib

    _, raw = staff
    sql = "SELECT COUNT(*) FROM visits WHERE username = 'someone-named'"
    _ok(call_tool(raw, "ops_explain_data_query", {"opportunity_ids": [901], "sql": sql}))
    event = AuditEvent.objects.get(resource_type="ops:ops_explain_data_query")
    asked = event.metadata["asked"]
    assert asked["sql_sha256"] == hashlib.sha256(sql.encode("utf-8")).hexdigest()
    assert asked["sql_length"] == len(sql) and asked["opportunity_ids"] == [901]
    assert "someone-named" not in str(event.metadata)


def test_the_summary_names_a_cache_read_inside_a_nested_loop():
    """The 2026-12-02 shape: the cache re-read on the inner side of a nested loop, once per outer row."""
    from connect_labs.ops.mcp_tools import _summarise_plan

    cache = {"Node Type": "Seq Scan", "Relation Name": "labs_raw_visit_cache", "Plan Rows": 1, "Total Cost": 250_000}
    plan = [
        {
            "Plan": {
                "Node Type": "Aggregate",
                "Total Cost": 10.0,
                "Plan Rows": 1,
                "Plans": [
                    {
                        "Node Type": "Nested Loop",
                        "Parent Relationship": "Outer",
                        "Plans": [
                            {"Node Type": "Index Scan", "Parent Relationship": "Outer", "Relation Name": "other"},
                            {
                                "Node Type": "Materialize",
                                "Parent Relationship": "Inner",
                                "Plans": [{**cache, "Parent Relationship": "Outer"}],
                            },
                        ],
                    }
                ],
            }
        }
    ]
    summary = _summarise_plan(plan)
    assert summary["total_cost"] == 10.0
    assert len(summary["cache_reads"]) == 1 and len(summary["cache_seq_scans"]) == 1
    assert summary["cache_reads_inside_nested_loop"][0]["loop"]["Node Type"] == "Nested Loop"
    assert _summarise_plan([]) == {}
