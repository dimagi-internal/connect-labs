"""labs reporting its own area usage to canopy (``ops/canopy_report.py``): counts only, signed as labs' canopy site."""

import json
import logging
import re
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from io import StringIO
from unittest.mock import patch

import pytest
from canopy_sdk import fetch, products
from canopy_sdk.keys import generate_private_key, private_pem
from celery import current_app
from django.conf import settings as django_settings
from django.core.cache import cache
from django.core.management import call_command
from django.core.management.base import CommandError

from connect_labs.audit_trail.models import AuditEvent
from connect_labs.labs import canopy_settings
from connect_labs.ops import area_usage, canopy_report
from connect_labs.ops.tasks import report_to_canopy

WEEK = date(2026, 11, 16)
WEEKLY_USAGE = area_usage.weekly_usage
SITE_KEY = generate_private_key("EdDSA")
CANOPY = "https://canopy.example"
MANIFEST, USAGE = (products.endpoint_url(CANOPY, call) for call in (products.MANIFEST, products.AREA_USAGE))

pytestmark = pytest.mark.django_db  # labs' site config reads the saved canopy settings

# What canopy takes (its AreaUsageIn schema and vocabulary), restated: one miss refuses the report.
TOP = {
    "product",
    "week_start",
    "generated_at",
    "source",
    "areas",
    "unmapped",
    "definitions",
    "areas_version",
    "complete",
}
SPLIT = {"requests", "actions", "people", "sessions", "errors", "views"}
ADDS_UP = {"requests", "actions", "errors", "views"}
METRICS = {"requests", "actions", "people", "sessions", "errors", "error_classes", "p95_ms", "views", "top_share_pct"}
CLASS = re.compile(r"^(?:[a-z_][a-z0-9_]{0,40}\.){0,5}[A-Z][A-Za-z0-9]{1,63}$")


def _document(week=WEEK, **metrics):
    return {
        "product": "connect-labs",
        "week_start": week.isoformat(),
        "generated_at": "2026-11-23T05:25:00Z",
        "source": ["audit_trail", "mcp_audit_log", "umami"],
        "complete": True,
        "definitions": {
            name: {"version": 1, "means": "What it counts.", "note": "never sent"}
            for name in ("requests", "actions", "people", "errors", "p95_ms")
        },
        "areas_version": "a" * 64,
        "internal_note": "never sent",
        "areas": [
            {
                "key": "workflows",
                "name": "never sent",
                "metrics": {
                    "requests": 9,
                    "actions": 0,
                    "people": 2,
                    "errors": 6,
                    "error_classes": {"UPSTREAM_ERROR": 3, "UpstreamError": 1, "HTTP502": 1, "keyerror": 1},
                    "p95_ms": 120,
                    "user_ids": [1, 2],
                    **metrics,
                },
                "by_actor": {
                    "person": {"requests": 5, "actions": 0, "people": 2, "errors": 2, "user_ids": [1]},
                    "agent": {"requests": 3, "actions": 0, "people": 1, "errors": 4},
                    "somebody": {"requests": 1},
                },
            }
        ],
        "unmapped": {
            "requests": 7,
            "paths": ["never sent"],
            "top_prefixes": [
                {"prefix": "/labs/{id}/", "requests": 4},
                {"prefix": "mcp:mystery_tool", "requests": 2, "tool": "never sent"},
                {"prefix": "/a,b/", "requests": 1},
            ],
        },
    }


def _assert_contract(body):
    assert set(body) == TOP
    for area in body["areas"]:
        assert set(area) == {"key", "metrics", "by_actor"}
        assert set(area["metrics"]) <= METRICS
        parts = area["by_actor"]
        assert set(parts) == {"person", "agent"}
        for name in set().union(*parts.values()):
            assert name in SPLIT
            held = [part[name] for part in parts.values()]
            assert (sum(held) if name in ADDS_UP else max(held)) <= area["metrics"][name], name
        for name in area["metrics"]["error_classes"]:
            assert CLASS.match(name), name
    assert set(body["unmapped"]) == {"requests"}
    sent = {name for area in body["areas"] for name in area["metrics"]}
    assert set(body["definitions"]) == sent - {"error_classes"}
    assert all(set(said) == {"version", "means"} for said in body["definitions"].values())


class _Canopy:
    """canopy's end of the wire: what was posted, checked as canopy checks it, and what it answers."""

    def __init__(self):
        self.posts = []
        self.status = {}
        self.error = None

    def __call__(self, url, body, *, content_type, headers, **_):
        self.posts.append((url, body, headers))
        if self.error:
            raise self.error
        status = self.status.get(url, 200)
        answer = {"detail": "not_linked: canopy's words"} if status >= 400 else {}
        return status, json.dumps(answer).encode(), {}

    def bodies(self, url):
        return [json.loads(body) for to, body, _ in self.posts if to == url]

    def weeks(self):
        return [body["week_start"] for body in self.bodies(USAGE)]


@pytest.fixture
def canopy(settings):
    settings.CANOPY_BASE_URL = CANOPY
    settings.CANOPY_APP_NAME = "connect-labs"
    settings.CANOPY_SIGNING_KEY = private_pem(SITE_KEY)
    fake = _Canopy()
    with (
        patch.object(fetch, "post_bytes", fake),
        patch.object(area_usage, "weekly_usage", side_effect=lambda week: _document(week)),
    ):
        yield fake


def test_the_report_is_counts_and_nothing_else(canopy):
    _run("--week", WEEK.isoformat())

    (body,) = canopy.bodies(USAGE)
    _assert_contract(body)
    assert "never sent" not in json.dumps(body)
    assert body["product"] == "connect-labs" and body["unmapped"] == {"requests": 7}
    metrics = body["areas"][0]["metrics"]
    assert metrics["requests"] == 9 and metrics["actions"] == 0 and metrics["p95_ms"] == 120
    # Two spellings of one class are one count; what is not measured is left out, not sent as 0.
    assert metrics["error_classes"] == {"UpstreamError": 4, "HTTP502": 1, "KeyerrorError": 1}
    assert "sessions" not in metrics and "views" not in metrics
    assert body["areas"][0]["by_actor"] == {
        "person": {"requests": 5, "actions": 0, "people": 2, "errors": 2},
        "agent": {"requests": 3, "actions": 0, "people": 1, "errors": 4},
    }
    # When it was counted, not when it was sent; and with which list of areas.
    assert datetime.fromisoformat(body["generated_at"]) == datetime(2026, 11, 23, 5, 25, tzinfo=UTC)
    assert body["areas_version"] == "a" * 64 and body["complete"] is True


def test_a_real_week_is_the_contract_too(canopy):
    cache.clear()
    with (
        patch.object(area_usage, "weekly_usage", WEEKLY_USAGE),
        patch("connect_labs.utils.umami_api.is_configured", return_value=True),
        patch("connect_labs.utils.umami_api.metrics", return_value=[{"x": "/supply/", "y": 4}]),
    ):
        _run("--week", WEEK.isoformat())
    cache.clear()

    (body,) = canopy.bodies(USAGE)
    _assert_contract(body)
    # Every area goes every time, with its zeros: one left out loses its numbers.
    assert [a["key"] for a in body["areas"]] == [a.key for a in area_usage.load_manifest().areas]
    assert all({"requests", "actions", "people", "errors", "views"} <= set(a["metrics"]) for a in body["areas"])
    # Counted with the very list of areas sent just before it, and partial: this database's logs hold nothing.
    (manifest,) = canopy.bodies(MANIFEST)
    assert body["areas_version"] == products.manifest_version(manifest["manifest"])
    assert body["complete"] is False


def test_a_week_whose_page_views_cannot_be_read_is_not_sent_and_says_so(canopy, caplog):
    last = area_usage.last_complete_week()

    def usage(week):
        document = _document(week)
        return {**document, "source": ["audit_trail", "mcp_audit_log"]} if week == last else document

    with patch.object(area_usage, "weekly_usage", side_effect=usage):
        results = report_to_canopy()
        with pytest.raises(CommandError, match="page views could not be read"):
            _run("--dry-run")

    assert last.isoformat() not in canopy.weeks() and len(canopy.weeks()) == canopy_report.WEEKS_PER_RUN - 1
    assert results[f"area usage {last.isoformat()}"] == "ViewsUnavailable" and "ViewsUnavailable" in caplog.text


def test_every_request_is_signed_as_labs_site_for_its_own_url_and_body(canopy):
    with canopy_settings.bound(replace(canopy_settings.NOTHING, workspace="connect")):
        report_to_canopy()

    assert canopy.posts
    seen = set()
    for url, body, headers in canopy.posts:
        scheme, _, token = headers["Authorization"].partition(" ")
        assert scheme == "Bearer" and not token.startswith("cprk_")
        claims = products.verify_request(
            token, [SITE_KEY.public_key()], audiences=[url], body=body, method="POST", require_bound=True
        )
        assert claims["iss"] == claims["product"] == "connect-labs"
        assert claims["canopy_workspace"] == "connect"
        seen.add(claims["jti"])
        with pytest.raises(products.ProductError):
            products.verify_request(token, [SITE_KEY.public_key()], audiences=[url], body=body + b" ")
    assert len(seen) == len(canopy.posts)


@pytest.mark.parametrize(
    "name, sent",
    [
        ("PermissionDenied", "PermissionDenied"),
        ("requests.Timeout", "requests.Timeout"),
        ("NOT_FOUND", "NotFound"),
        ("CAPACITY", "CAPACITY"),
        ("Oops", "OopsError"),
        ("___", "Error"),
        ("9 lives", "OtherError"),
    ],
)
def test_error_classes_are_spelled_as_canopy_takes_them(name, sent):
    assert canopy_report.contract_error_class(name) == sent


def test_the_weekly_job_sends_the_manifest_then_the_last_complete_weeks(canopy):
    report_to_canopy()

    assert [url for url, _, _ in canopy.posts] == [MANIFEST] + [USAGE] * canopy_report.WEEKS_PER_RUN
    assert canopy.bodies(MANIFEST) == [{"manifest": area_usage.MANIFEST_PATH.read_text()}]
    last = area_usage.last_complete_week()
    assert canopy.weeks() == [(last - timedelta(weeks=i)).isoformat() for i in range(canopy_report.WEEKS_PER_RUN)]


@pytest.mark.parametrize("missing", ["CANOPY_SIGNING_KEY", "CANOPY_BASE_URL"])
def test_where_labs_is_not_a_canopy_site_the_job_says_so_and_sends_nothing(canopy, settings, caplog, missing):
    setattr(settings, missing, "")
    with caplog.at_level(logging.INFO, logger=canopy_report.__name__):
        assert report_to_canopy() == {}

    assert canopy.posts == []
    assert "skipped" in caplog.text


@pytest.mark.parametrize(
    "error, said",
    [
        (None, "403 not_linked"),
        (fetch.FetchError("canopy's words"), "unreachable"),
        (RuntimeError("canopy's words, Bearer"), "RuntimeError"),
    ],
)
def test_a_failure_is_logged_without_the_request_or_canopys_words(canopy, caplog, error, said):
    canopy.error = error
    canopy.status = {MANIFEST: 403, USAGE: 403}
    with caplog.at_level(logging.DEBUG):
        results = report_to_canopy()

    assert set(results.values()) == {said}
    assert said in caplog.text
    for private in ("Bearer", "canopy's words"):
        assert private not in caplog.text and private not in str(results)


def test_a_week_that_cannot_be_counted_does_not_stop_the_others(canopy):
    bad = area_usage.last_complete_week()

    def usage(week):
        if week == bad:
            raise RuntimeError("the database is away")
        return _document(week)

    with patch.object(area_usage, "weekly_usage", side_effect=usage):
        results = report_to_canopy()

    assert results[f"area usage {bad.isoformat()}"] == "RuntimeError"
    assert len(canopy.weeks()) == canopy_report.WEEKS_PER_RUN - 1


def test_the_job_is_scheduled_on_monday_and_registered():
    entry = django_settings.CELERY_BEAT_SCHEDULE["canopy-area-usage"]

    assert entry["schedule"].day_of_week == {1} and entry["schedule"].hour == {5}
    current_app.loader.import_default_modules()
    assert entry["task"] in current_app.tasks


def _run(*args):
    out = StringIO()
    call_command("send_area_usage", *args, stdout=out)
    return out.getvalue()


def test_the_command_sends_chosen_weeks(canopy):
    out = _run("--week", "2026-11-16", "--week", "2026-11-09")

    assert canopy.weeks() == ["2026-11-16", "2026-11-09"]
    assert "area usage 2026-11-16: sent (ok)" in out


def test_the_command_backfills_from_a_week_to_the_last_complete_one(canopy):
    since = area_usage.last_complete_week() - timedelta(weeks=5)
    _run("--since", since.isoformat())

    assert len(canopy.weeks()) == 6 and canopy.weeks()[-1] == since.isoformat()


def test_the_command_fails_loudly(canopy, settings):
    this_week = (area_usage.last_complete_week() + timedelta(weeks=1)).isoformat()
    for bad in (this_week, "2026-11-17", "last week"):
        with pytest.raises(CommandError):
            _run("--week", bad)
    canopy.status = {USAGE: 401}
    with pytest.raises(CommandError, match="1 of 2 sends failed"):
        _run()
    settings.CANOPY_SIGNING_KEY = ""
    with pytest.raises(CommandError, match="not configured"):
        _run()


def test_a_dry_run_shows_the_counts_and_sends_nothing(canopy, settings):
    settings.CANOPY_SIGNING_KEY = ""

    shown = json.loads(_run("--week", "2026-11-16", "--dry-run"))
    assert shown == json.loads(json.dumps(canopy_report.contract_report(_document()), default=str))
    assert canopy.posts == []


def test_the_last_send_is_never_asked_for_as_the_newest_one(django_assert_num_queries):
    """With LIMIT, Postgres walks the whole audit trail back by date when labs never sent: the page timed out."""
    with django_assert_num_queries(1) as asked:
        assert canopy_report.last_run() is None
    assert "LIMIT" not in asked.captured_queries[0]["sql"]


def test_the_last_run_is_the_newest_send_of_several(canopy):
    canopy_report.send_week(canopy_report.client(), WEEK - timedelta(weeks=1))
    canopy_report.send_week(canopy_report.client(), WEEK)
    first = AuditEvent.objects.get(resource_id=(WEEK - timedelta(weeks=1)).isoformat())
    newest = AuditEvent.objects.get(resource_id=WEEK.isoformat())
    assert first.occurred_at < newest.occurred_at
    assert canopy_report.last_run().at == newest.occurred_at
