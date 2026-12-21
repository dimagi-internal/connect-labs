"""Weekly area usage (``ops/area_usage.py``): its shape, what it counts, and what it never says."""

import json
import uuid
from datetime import UTC, date, datetime, timedelta
from unittest.mock import patch

import pytest
from django.core.cache import cache

from connect_labs.audit_trail.models import AuditEvent
from connect_labs.mcp.models import MCPAuditLog
from connect_labs.mcp.testing import call_tool, mint_token
from connect_labs.ops import area_usage
from connect_labs.users.models import User

WEEK = date(2026, 11, 16)  # a Monday, long complete
T = datetime(2026, 11, 18, 10, 0, tzinfo=UTC)

TOP_KEYS = {"product", "week_start", "generated_at", "source", "areas", "unmapped"}
METRIC_KEYS = {"requests", "actions", "people", "sessions", "errors", "error_classes", "p95_ms", "views"}

#: Things that must never appear anywhere in the document.
IDENTIFYING = [
    "area-usage-alice",
    "alice@partner.org",
    "area-usage-bob",
    "bob@dimagi.com",
    "812345",
    "acme-health",
    "198.51.100.7",
    "Mozilla/5.0 (secret-agent)",
    "username=",
    "a patient name",
    "Connection refused by",
]


@pytest.fixture(autouse=True)
def _fresh_cache():
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def alice(db):
    return User.objects.create(username="area-usage-alice", email="alice@partner.org")


@pytest.fixture
def bob(db):
    return User.objects.create(username="area-usage-bob", email="bob@dimagi.com")


def _web(user, path, action="page_view", *, at=T, request_id=None, **kw):
    kw.setdefault("source", "web")
    return AuditEvent.objects.create(
        occurred_at=at,
        user=user,
        username=getattr(user, "username", ""),
        user_email=getattr(user, "email", ""),
        action=action,
        path=path,
        request_id=request_id or uuid.uuid4().hex,
        ip_address="198.51.100.7",
        user_agent=kw.pop("user_agent", "Mozilla/5.0 (secret-agent)"),
        query_string="username=area-usage-alice&q=%5Bredacted%5D",
        opportunity_id=812345,
        **kw,
    )


def _mcp(user, tool, *, success=True, is_write=False, error_code="", duration_ms=None, at=T):
    row = MCPAuditLog.objects.create(
        user=user,
        tool_name=tool,
        success=success,
        is_write=is_write,
        error_code=error_code,
        duration_ms=duration_ms,
        organization_slug="acme-health",
        opportunity_ids=[812345],
    )
    MCPAuditLog.objects.filter(pk=row.pk).update(created_at=at)
    return row


def _area(doc, key):
    return next(a for a in doc["areas"] if a["key"] == key)["metrics"]


@pytest.fixture
def week_of_use(alice, bob):
    # Workflows: two people, three requests, one change, one failure with a class name.
    shared = uuid.uuid4().hex
    _web(alice, "/labs/workflow/12/run/", metadata={"duration_ms": 100, "organization_slug": "acme-health"})
    _web(alice, "/labs/workflow/api/12/rows/", "read", request_id=shared)
    _web(alice, "/labs/workflow/api/12/rows/", "update", request_id=shared)
    _web(
        bob,
        "/labs/workflow/api/12/rows/",
        "read",
        outcome="failure",
        status_code=502,
        metadata={"error": "ReadTimeout"},
    )
    # A failure whose `error` is a message, not a class: counted by its status code instead.
    _web(
        bob,
        "/labs/data/api/query/",
        "list",
        outcome="failure",
        status_code=502,
        metadata={"error": "Connection refused by host"},
    )
    # A submission to an app with its own tables, and a server error carrying a class name.
    _web(alice, "/supply/items/new/", "submit", status_code=200, metadata={"method": "POST", "duration_ms": 300})
    _web(
        alice,
        "/supply/items/9/",
        "error",
        outcome="failure",
        status_code=500,
        metadata={"error_class": "KeyError", "duration_ms": 900},
    )
    # A path no area claims, with an identifier in it.
    _web(alice, "/labs/brand-new-thing/42/", metadata={"duration_ms": 5})
    _web(alice, "/someone.name@example.org/page/")
    # Not usage: background work, no one signed in, a crawler, a health check, outside the week.
    _web(None, "/labs/workflow/12/run/", source="celery")
    _web(None, "/labs/workflow/12/run/")
    _web(alice, "/labs/workflow/12/run/", user_agent="ExampleBot/2.1 (crawler)")
    _web(alice, "/health/")
    _web(alice, "/labs/workflow/12/run/", at=T - timedelta(days=30))
    # The same person, again through an agent: one person, not two.
    _mcp(alice, "workflow_get", duration_ms=40)
    _mcp(bob, "workflow_update_definition", is_write=True, duration_ms=60)
    _mcp(bob, "data_query", success=False, error_code="UPSTREAM_ERROR", duration_ms=15000)
    _mcp(bob, "mystery_tool")
    # MCP data touches also land in the audit trail; they are counted once, from MCPAuditLog.
    _web(bob, "mcp:data_query", "read", source="mcp")


def test_the_document_has_the_contract_shape(week_of_use):
    doc = area_usage.weekly_usage(WEEK)

    assert set(doc) == TOP_KEYS
    assert doc["product"] == "connect-labs"
    assert doc["week_start"] == "2026-11-16"
    assert doc["generated_at"].endswith("Z")
    assert doc["source"] == ["audit_trail", "mcp_audit_log"]
    assert [a["key"] for a in doc["areas"]] == [a.key for a in area_usage.load_manifest().areas]
    for area in doc["areas"]:
        assert set(area) == {"key", "metrics"}
        metrics = area["metrics"]
        assert set(metrics) <= METRIC_KEYS
        assert "sessions" not in metrics, "labs keeps no session id: the metric is left out, not sent as 0"
        assert "views" not in metrics, "Umami is not configured here, so views are not measured"
        for name, value in metrics.items():
            if name == "error_classes":
                assert all(isinstance(k, str) and isinstance(v, int) for k, v in value.items())
            else:
                assert isinstance(value, int), (area["key"], name)
    assert set(doc["unmapped"]) == {"requests", "top_prefixes"}


def test_it_counts_people_requests_actions_and_errors_per_area(week_of_use):
    doc = area_usage.weekly_usage(WEEK)

    workflows = _area(doc, "workflows")
    # Web: 3 requests (one carrying a read and an update) + MCP: 2 calls.
    assert workflows["requests"] == 5
    assert workflows["actions"] == 2  # the update, and the write tool call
    assert workflows["people"] == 2  # alice on the web and through MCP counts once
    assert workflows["errors"] == 1
    assert workflows["error_classes"] == {"ReadTimeout": 1}
    assert workflows["p95_ms"] == 100

    data = _area(doc, "data-workspace")
    assert (data["requests"], data["errors"]) == (2, 2)
    assert data["error_classes"] == {"HTTP502": 1, "UPSTREAM_ERROR": 1}
    assert data["p95_ms"] == 15000

    supply = _area(doc, "supply-chain")
    assert (supply["requests"], supply["actions"], supply["errors"]) == (2, 1, 1)
    assert supply["error_classes"] == {"KeyError": 1}
    assert supply["p95_ms"] == 900

    quiet = _area(doc, "benchmarks")
    assert quiet == {"requests": 0, "actions": 0, "people": 0, "errors": 0, "error_classes": {}}


def test_unmapped_shows_what_no_area_claims_without_identifiers(week_of_use):
    unmapped = area_usage.weekly_usage(WEEK)["unmapped"]

    prefixes = {p["prefix"]: p["requests"] for p in unmapped["top_prefixes"]}
    assert prefixes == {"/labs/brand-new-thing/": 1, "/{id}/": 1, "mcp:mystery_tool": 1}
    assert unmapped["requests"] == 3


def test_nothing_identifying_can_appear(week_of_use):
    text = json.dumps(area_usage.weekly_usage(WEEK))
    for value in IDENTIFYING:
        assert value not in text, value
    for field in ("user_id", "username", "email", "ip_address", "user_agent", "opportunity", "organization", "query"):
        assert f'"{field}' not in text, field


def test_umami_page_views_are_added_by_route_template(week_of_use):
    rows = [
        {"x": "/labs/workflow/{id}/run/", "y": 30},
        {"x": "/supply/", "y": 4},
        {"x": "/static/css/site.css", "y": 99},
        {"x": "/nowhere/", "y": 7},
    ]
    with (
        patch("connect_labs.utils.umami_api.is_configured", return_value=True),
        patch("connect_labs.utils.umami_api.metrics", return_value=rows) as metrics,
    ):
        doc = area_usage.weekly_usage(WEEK)

    assert metrics.call_args.args[0] == "path"
    assert doc["source"] == ["audit_trail", "mcp_audit_log", "umami"]
    assert _area(doc, "workflows")["views"] == 30
    assert _area(doc, "supply-chain")["views"] == 4
    assert _area(doc, "benchmarks")["views"] == 0


def test_an_unreachable_umami_leaves_views_out(week_of_use):
    from connect_labs.utils.umami_api import UmamiAPIError

    with (
        patch("connect_labs.utils.umami_api.is_configured", return_value=True),
        patch("connect_labs.utils.umami_api.metrics", side_effect=UmamiAPIError("down")),
    ):
        doc = area_usage.weekly_usage(WEEK)

    assert "umami" not in doc["source"]
    assert all("views" not in a["metrics"] for a in doc["areas"])


def test_the_week_is_a_monday_utc_defaulting_to_the_last_complete_one():
    now = datetime(2026, 12, 21, 10, 0, tzinfo=UTC)  # a Monday
    assert area_usage.parse_week(None, now) == date(2026, 12, 14)
    assert area_usage.parse_week("", datetime(2026, 12, 20, 23, 0, tzinfo=UTC)) == date(2026, 12, 7)
    assert area_usage.parse_week("2026-12-14", now) == date(2026, 12, 14)
    for bad in ("2026-12-15", "next week", "2026-12-28"):
        with pytest.raises(ValueError):
            area_usage.parse_week(bad, now)


@pytest.mark.parametrize(
    ("path", "prefix"),
    [
        ("/labs/brand-new/7/", "/labs/brand-new/"),
        ("/labs/p/user/someone/home/", "/labs/p/"),
        ("/api/v9/thing/", "/api/{id}/"),
        ("/u/someone@example.org/", "/u/"),
        ("/someone@example.org/", "/{id}/"),
        ("/", "/"),
    ],
)
def test_path_prefix_never_keeps_an_identifier(path, prefix):
    assert area_usage.path_prefix(path) == prefix


# --- The endpoint and the tool: Labs Admin only --------------------------------------------


URL = "/api/analytics/area-usage"


def test_anonymous_is_refused(client, db):
    assert client.get(URL).status_code == 401


def test_a_non_dimagi_token_is_refused(client, alice):
    _, raw = mint_token(alice, name="t")
    response = client.get(URL, HTTP_AUTHORIZATION=f"Bearer {raw}")
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "PERMISSION_DENIED"


def test_a_bad_token_is_refused(client, db):
    assert client.get(URL, HTTP_AUTHORIZATION="Bearer nope").status_code == 401


def test_staff_read_it_with_a_token(client, bob, week_of_use):
    _, raw = mint_token(bob, name="t")
    response = client.get(URL, {"week": "2026-11-16"}, HTTP_AUTHORIZATION=f"Bearer {raw}")

    assert response.status_code == 200, response.content
    doc = response.json()
    assert set(doc) == TOP_KEYS
    assert _area(doc, "workflows")["people"] == 2
    asked = AuditEvent.objects.get(resource_type="ops:area_usage")
    assert asked.metadata["asked"] == {"week": "2026-11-16"}


def test_staff_read_it_signed_in(client, bob):
    client.force_login(bob)
    response = client.get(URL, {"week": "2026-11-16"})
    assert response.status_code == 200
    assert response.json()["week_start"] == "2026-11-16"


def test_a_bad_week_is_a_400(client, bob):
    client.force_login(bob)
    response = client.get(URL, {"week": "2026-11-17"})
    assert response.status_code == 400
    assert "Monday" in response.json()["error"]["message"]


def test_the_tool_returns_the_same_document(bob, week_of_use):
    _, raw = mint_token(bob, name="t")
    envelope = call_tool(raw, "ops_area_usage", {"week": "2026-11-16"})
    result = envelope["result"]
    assert not result.get("isError"), envelope
    assert result["structuredContent"] == area_usage.weekly_usage(WEEK)


def test_the_tool_refuses_a_bad_week(bob):
    _, raw = mint_token(bob, name="t")
    result = call_tool(raw, "ops_area_usage", {"week": "tuesday"})["result"]
    assert result["isError"]
    assert result["structuredContent"]["error"]["code"] == "INVALID_ARGUMENT"
