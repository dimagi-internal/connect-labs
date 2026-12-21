"""labs reporting its own area usage to canopy (``ops/canopy_report.py``): exactly the contract, and never the key."""

import json
import logging
import re
from datetime import date, timedelta
from io import StringIO
from unittest.mock import patch

import httpx
import pytest
from celery import current_app
from django.conf import settings as django_settings
from django.core.cache import cache
from django.core.management import call_command
from django.core.management.base import CommandError

from connect_labs.ops import area_usage, canopy_report
from connect_labs.ops.tasks import report_to_canopy

WEEK = date(2026, 11, 16)
KEY = "cprk_test-only-not-a-key"
URL = "https://canopy.example/api/product/v1"

# The contract as canopy checks it (its AreaUsageIn schema and vocabulary), restated: one miss refuses the report.
TOP = {"product", "week_start", "generated_at", "source", "areas", "unmapped"}
METRICS = {"requests", "actions", "people", "sessions", "errors", "error_classes", "p95_ms", "views", "top_share_pct"}
PREFIX = re.compile(r"^/[A-Za-z0-9_./:{}*\-]*$")
CLASS = re.compile(r"^(?:[a-z_][a-z0-9_]{0,40}\.){0,5}[A-Z][A-Za-z0-9]{1,63}$")


def _document(week=WEEK, **metrics):
    return {
        "product": "connect-labs",
        "week_start": week.isoformat(),
        "generated_at": "2026-11-23T05:25:00Z",
        "source": ["audit_trail", "mcp_audit_log"],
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
        assert set(area) == {"key", "metrics"}
        assert set(area["metrics"]) <= METRICS
        for name in area["metrics"]["error_classes"]:
            assert CLASS.match(name), name
    assert set(body["unmapped"]) == {"requests", "top_prefixes"}
    for row in body["unmapped"]["top_prefixes"]:
        assert set(row) == {"prefix", "requests"}
        assert PREFIX.match(row["prefix"]) and len(row["prefix"]) <= 200, row["prefix"]


class _Canopy:
    """What was posted, and what canopy answers."""

    def __init__(self):
        self.posts = []
        self.status = {}
        self.error = None

    def __call__(self, url, *, json, headers, timeout):
        self.posts.append((url, json, headers))
        if self.error:
            raise self.error
        return httpx.Response(self.status.get(url.removeprefix(URL), 200), text="canopy's words")

    def weeks(self):
        return [body["week_start"] for url, body, _ in self.posts if url.endswith("/area-usage")]


@pytest.fixture
def canopy(settings):
    settings.CANOPY_PRODUCT_API_URL = URL
    settings.CANOPY_PRODUCT_KEY = KEY
    fake = _Canopy()
    with (
        patch.object(canopy_report.httpx, "post", fake),
        patch.object(area_usage, "weekly_usage", side_effect=lambda week: _document(week)),
    ):
        yield fake


def test_the_body_is_exactly_the_contract():
    body = canopy_report.contract_report(_document())

    _assert_contract(body)
    assert "never sent" not in json.dumps(body)
    metrics = body["areas"][0]["metrics"]
    assert metrics["requests"] == 9 and metrics["actions"] == 0 and metrics["p95_ms"] == 120
    # Two spellings of one class are one count; what is not measured is left out, not sent as 0.
    assert metrics["error_classes"] == {"UpstreamError": 4, "HTTP502": 1, "KeyerrorError": 1}
    assert "sessions" not in metrics and "views" not in metrics
    assert body["unmapped"]["top_prefixes"] == [
        {"prefix": "/labs/{id}/", "requests": 4},
        {"prefix": "/mcp/mystery_tool", "requests": 2},
        {"prefix": "/{id}/", "requests": 1},
    ]


@pytest.mark.django_db
def test_a_real_week_is_the_contract_too():
    cache.clear()
    _assert_contract(canopy_report.contract_report(area_usage.weekly_usage(WEEK)))
    cache.clear()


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

    urls = [url for url, _, _ in canopy.posts]
    assert urls == [f"{URL}/manifest"] + [f"{URL}/area-usage"] * canopy_report.WEEKS_PER_RUN
    assert canopy.posts[0][1] == {"manifest": area_usage.MANIFEST_PATH.read_text()}
    last = area_usage.last_complete_week()
    assert canopy.weeks() == [(last - timedelta(weeks=i)).isoformat() for i in range(canopy_report.WEEKS_PER_RUN)]
    assert all(headers == {"Authorization": f"Bearer {KEY}"} for _, _, headers in canopy.posts)


def test_without_a_key_the_job_logs_and_sends_nothing(canopy, settings, caplog):
    settings.CANOPY_PRODUCT_KEY = ""
    with caplog.at_level(logging.INFO, logger=canopy_report.__name__):
        assert report_to_canopy() == {}

    assert canopy.posts == []
    assert "skipped" in caplog.text


@pytest.mark.parametrize(
    "error, said",
    [(None, "422"), (httpx.LocalProtocolError(f"Illegal header value b'Bearer {KEY}'"), "LocalProtocolError")],
)
def test_a_failure_is_logged_without_the_key_or_canopys_words(canopy, caplog, error, said):
    canopy.error = error
    canopy.status = {"/manifest": 422, "/area-usage": 422}
    with caplog.at_level(logging.DEBUG):
        results = report_to_canopy()

    assert set(results.values()) == {said}
    assert said in caplog.text
    for secret in (KEY, "Bearer", "canopy's words"):
        assert secret not in caplog.text and secret not in str(results)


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
    assert "area usage 2026-11-16: sent (200)" in out


def test_the_command_backfills_from_a_week_to_the_last_complete_one(canopy):
    since = area_usage.last_complete_week() - timedelta(weeks=5)
    _run("--since", since.isoformat())

    assert len(canopy.weeks()) == 6 and canopy.weeks()[-1] == since.isoformat()


def test_the_command_fails_loudly(canopy, settings):
    this_week = (area_usage.last_complete_week() + timedelta(weeks=1)).isoformat()
    for bad in (this_week, "2026-11-17", "last week"):
        with pytest.raises(CommandError):
            _run("--week", bad)
    canopy.status = {"/area-usage": 401}
    with pytest.raises(CommandError, match="1 of 2 sends failed"):
        _run()
    settings.CANOPY_PRODUCT_KEY = ""
    with pytest.raises(CommandError, match="not set"):
        _run()


def test_a_dry_run_shows_the_body_and_sends_nothing(canopy, settings):
    settings.CANOPY_PRODUCT_KEY = ""

    _assert_contract(json.loads(_run("--week", "2026-11-16", "--dry-run")))
    assert canopy.posts == []
