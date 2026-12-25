"""Weekly area usage (``ops/area_usage.py``): its shape, what it counts, and what it never says."""

import json
import re
import uuid
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest
from canopy_sdk.products import manifest_version
from canopy_sdk.testing.built_once import built_once
from django.conf import settings
from django.core.cache import cache

from connect_labs.audit_trail.models import AuditEvent
from connect_labs.mcp.models import MCPAuditLog
from connect_labs.mcp.testing import call_tool, mint_token
from connect_labs.ops import area_usage
from connect_labs.users.models import User
from connect_labs.utils.umami_api import UmamiAPIError

WEEK = date(2026, 11, 16)  # a Monday, long complete
T = datetime(2026, 11, 18, 10, 0, tzinfo=UTC)

TOP_KEYS = {
    "product",
    "week_start",
    "generated_at",
    "source",
    "complete",
    "definitions",
    "areas_version",
    "areas",
    "unmapped",
}
SPLIT_KEYS = {"requests", "actions", "people", "errors"}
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


@built_once
def alice(db):
    return User.objects.create(username="area-usage-alice", email="alice@partner.org")


@built_once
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


def _split(doc, key):
    return next(a for a in doc["areas"] if a["key"] == key)["by_actor"]


@contextmanager
def _umami(rows=(), before=({"x": "/", "y": 1},), error=None):
    """Umami answering a week's page views, and one path from before it."""

    def metrics(kind, start_ms, end_ms, limit):
        assert kind == "path"
        if error:
            raise error
        return list(before if start_ms == int(area_usage.LONG_AGO.timestamp() * 1000) else rows)

    with (
        patch("connect_labs.utils.umami_api.is_configured", return_value=True),
        patch("connect_labs.utils.umami_api.metrics", side_effect=metrics) as asked,
    ):
        yield asked


@built_once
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
        assert set(area) == {"key", "metrics", "by_actor"}
        assert set(area["by_actor"]) == {"person", "agent"}, "both sides are always sent, with their zeros"
        for part in area["by_actor"].values():
            assert set(part) == SPLIT_KEYS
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
    with _umami(rows):
        doc = area_usage.weekly_usage(WEEK)

    assert doc["source"] == ["audit_trail", "mcp_audit_log", "umami"]
    assert _area(doc, "workflows")["views"] == 30
    assert _area(doc, "supply-chain")["views"] == 4
    assert _area(doc, "benchmarks")["views"] == 0
    assert "views" not in _split(doc, "workflows")["person"], "Umami keeps no account, so views cannot be split"


def test_an_unreachable_umami_leaves_views_out_and_is_asked_again(week_of_use):
    with _umami(error=UmamiAPIError("down")):
        doc = area_usage.weekly_usage(WEEK)

    assert "umami" not in doc["source"] and "views" not in doc["definitions"]
    assert all("views" not in a["metrics"] for a in doc["areas"])
    with _umami([{"x": "/supply/", "y": 4}]):
        assert _area(area_usage.weekly_usage(WEEK), "supply-chain")["views"] == 4


# --- People and agents ---------------------------------------------------------------------


def test_web_use_is_peoples_and_tool_calls_are_agents(week_of_use):
    doc = area_usage.weekly_usage(WEEK)

    assert _split(doc, "workflows") == {
        "person": {"requests": 3, "actions": 1, "people": 2, "errors": 1},
        "agent": {"requests": 2, "actions": 1, "people": 2, "errors": 0},
    }
    # The same two accounts are on both sides, and are two in the total.
    assert _area(doc, "workflows")["people"] == 2
    zero = dict.fromkeys(SPLIT_KEYS, 0)
    assert _split(doc, "benchmarks") == {"person": zero, "agent": zero}


BROWSER = "Mozilla/5.0 (Windows NT 10.0) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/150.0.0.0 Safari/537.36"


@pytest.mark.parametrize(
    ("user_agent", "side"),
    [
        (BROWSER, "person"),
        ("Mozilla/5.0 (Linux; Android 10; CUBOT NOTE 20) AppleWebKit/537.36 Chrome/120.0 Mobile", "person"),
        ("Opera/9.80 (J2ME/MIDP; Opera Mini/9; U; en) Presto/2.12", "person"),
        (BROWSER.replace("Chrome/", "HeadlessChrome/"), "agent"),
        ("python-requests/2.32", "agent"),
        ("curl/8.5.0", "agent"),
        ("Mozilla/5.0 (compatible; ExampleBot/2.1)", "agent"),
        ("", None),
        ("SomethingElse/1.0", None),
    ],
)
def test_software_that_names_itself_is_an_agent_and_the_unknown_is_on_neither_side(alice, user_agent, side):
    _web(alice, "/labs/workflow/12/run/", user_agent=user_agent)
    doc = area_usage.weekly_usage(WEEK)

    assert _area(doc, "workflows")["requests"] == _area(doc, "workflows")["people"] == 1
    parts = _split(doc, "workflows")
    assert {who for who, part in parts.items() if part["requests"] and part["people"]} == ({side} if side else set())


def test_an_agents_own_account_is_an_agent_on_the_web_too(alice, settings):
    settings.LABS_AGENT_ACCOUNT_EMAILS = ["agent@dimagi-ai.com"]
    agent = User.objects.create(username="the-agent", email="Agent@dimagi-ai.com")
    _web(agent, "/labs/workflow/12/run/", "update", user_agent=BROWSER)
    _web(alice, "/labs/workflow/12/run/", user_agent=BROWSER)

    assert _split(area_usage.weekly_usage(WEEK), "workflows") == {
        "person": {"requests": 1, "actions": 0, "people": 1, "errors": 0},
        "agent": {"requests": 1, "actions": 1, "people": 1, "errors": 0},
    }


def test_labs_fetching_from_connect_is_not_an_action_but_a_download_is(alice):
    _web(alice, "/labs/workflow/12/run/", "export", metadata={"endpoint": "/export/opportunity/7/user_data/"})
    _web(alice, "/labs/data/spaces/1/exports/2/", "export", metadata={"space_id": 1})
    doc = area_usage.weekly_usage(WEEK)

    assert _area(doc, "workflows")["requests"] == 1 and _area(doc, "workflows")["actions"] == 0
    assert _area(doc, "data-workspace")["actions"] == 1


# --- What the numbers mean, and how whole they are -----------------------------------------


def test_every_metric_sent_has_a_definition_canopy_takes(week_of_use):
    with _umami():
        doc = area_usage.weekly_usage(WEEK)

    sent = {name for area in doc["areas"] for name in area["metrics"]}
    # canopy takes no definition of error_classes.
    assert set(doc["definitions"]) == sent - {"error_classes"} == set(area_usage.DEFINITIONS)
    for said in doc["definitions"].values():
        assert set(said) == {"version", "means"} and said["version"] >= 1
        assert re.fullmatch(r"[^@\x00-\x1f]{1,300}", said["means"]), said["means"]


def _logs_began(alice, at):
    _web(alice, "/labs/workflow/12/run/", at=at)
    _web(alice, "/supply/items/new/", "submit", at=at)
    _mcp(alice, "workflow_get", at=at)


def test_a_week_every_log_covered_is_complete(alice):
    _logs_began(alice, T - timedelta(days=7))
    with _umami():
        assert area_usage.weekly_usage(WEEK)["complete"] is True
        assert area_usage.weekly_usage(WEEK + timedelta(days=7), now=T + timedelta(days=8))["complete"] is False


@pytest.mark.parametrize("late", ["web", "submit", "tools", "umami"])
def test_a_week_a_log_started_in_is_not_complete(alice, late):
    began, monday = T - timedelta(days=7), datetime(2026, 11, 16, 9, 0, tzinfo=UTC)
    if late != "web":
        _web(alice, "/labs/workflow/12/run/", at=began)
    _web(alice, "/supply/items/new/", "submit", at=monday if late in ("submit", "web") else began)
    _mcp(alice, "workflow_get", at=monday if late == "tools" else began)
    with _umami(before=() if late == "umami" else ({"x": "/", "y": 1},)):
        assert area_usage.weekly_usage(WEEK)["complete"] is False


def test_the_numbers_time_is_when_they_were_counted_not_when_they_were_read(week_of_use):
    counted = datetime(2026, 11, 23, 5, 25, tzinfo=UTC)
    with _umami():
        first = area_usage.weekly_usage(WEEK, now=counted)
        again = area_usage.weekly_usage(WEEK, now=counted + timedelta(minutes=30))
    assert again == first and again["generated_at"] == "2026-11-23T05:25:00Z"


def test_a_kept_answer_is_not_used_once_the_way_of_counting_changes(week_of_use):
    cache.set(f"ops:area-usage:{WEEK.isoformat()}", {"the shape before the split": 1})
    with _umami():
        kept = area_usage.weekly_usage(WEEK, now=T + timedelta(days=30))
        raised = {**area_usage.DEFINITIONS, "actions": {"version": 2, "means": "Something else."}}
        with patch.object(area_usage, "DEFINITIONS", raised):
            after = area_usage.weekly_usage(WEEK, now=T + timedelta(days=31))
    assert set(kept) == TOP_KEYS and kept["definitions"]["actions"]["version"] == 1
    assert after["definitions"]["actions"]["version"] == 2 and after["generated_at"] != kept["generated_at"]


def test_the_areas_version_is_the_manifests_text():
    text = area_usage.MANIFEST_PATH.read_text()
    assert area_usage.load_manifest().version == manifest_version(text)


def test_the_worker_can_read_umami_as_the_web_app_does():
    """The worker sends the weekly report; without Umami's password it could never send page views."""
    tasks = Path(settings.BASE_DIR) / "deploy" / "task-definitions"
    needs = {}
    for name in ("web", "worker"):
        (container,) = json.loads((tasks / f"{name}.json").read_text())["containerDefinitions"]
        given = {e["name"]: e["value"] for e in container["environment"]}
        given |= {s["name"]: s["valueFrom"] for s in container["secrets"]}
        needs[name] = {k: given.get(k) for k in ("UMAMI_HOST_URL", "UMAMI_WEBSITE_ID", "UMAMI_ADMIN_PASSWORD")}
    assert all(needs["web"].values()) and needs["worker"] == needs["web"]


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
    again = area_usage.weekly_usage(WEEK)
    assert result["structuredContent"] == {**again, "generated_at": result["structuredContent"]["generated_at"]}


def test_the_tool_refuses_a_bad_week(bob):
    _, raw = mint_token(bob, name="t")
    result = call_tool(raw, "ops_area_usage", {"week": "tuesday"})["result"]
    assert result["isError"]
    assert result["structuredContent"]["error"]["code"] == "INVALID_ARGUMENT"
