"""Labs Admin › Reports to canopy: who may open it, what it shows, and that it sends only when asked, and once."""

import json
from datetime import UTC, date, datetime, timedelta
from io import StringIO
from unittest.mock import patch

import pytest
import time_machine
from canopy_sdk import fetch, products
from canopy_sdk.keys import generate_private_key, private_pem
from canopy_sdk.testing.built_once import built_once
from django.conf import settings as django_settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.management import call_command
from django.test import Client
from django.urls import reverse
from django.utils.html import conditional_escape
from django_celery_beat.models import CrontabSchedule, PeriodicTask

from connect_labs.audit_trail.context import audit_context
from connect_labs.audit_trail.models import Action, AuditEvent, Source
from connect_labs.labs.admin import canopy_report_views as views
from connect_labs.labs.tests.test_settings import LABS_MIDDLEWARE, LABS_SETTINGS
from connect_labs.mcp.tool_registry import MCPToolError, list_tools
from connect_labs.ops import area_usage, canopy_report, tasks

pytestmark = pytest.mark.django_db

CANOPY = "https://canopy.example"
MANIFEST, USAGE, AREAS = (
    products.endpoint_url(CANOPY, call) for call in (products.MANIFEST, products.AREA_USAGE, products.AREAS)
)
LAST = area_usage.last_complete_week()
SITE_KEY = private_pem(generate_private_key("EdDSA"))


def _document(week):
    zero = {"requests": 0, "actions": 0, "people": 0, "errors": 0}
    metrics = {
        "requests": 1234,
        "actions": 5,
        "people": 3,
        "errors": 2,
        "error_classes": {"KeyError": 2},
        "p95_ms": 90,
    }
    return {
        "week_start": week.isoformat(),
        "generated_at": f"{(week + timedelta(days=7)).isoformat()}T05:25:00Z",
        "source": ["audit_trail", "mcp_audit_log", "umami"],
        "complete": week > LAST - timedelta(weeks=4),
        "definitions": area_usage.DEFINITIONS,
        "areas_version": "a" * 64,
        "areas": [
            {
                "key": "workflows",
                "metrics": metrics,
                "by_actor": {
                    "person": {"requests": 800, "actions": 4, "people": 2, "errors": 2},
                    "agent": {"requests": 400, "actions": 1, "people": 2, "errors": 0},
                },
            },
            {"key": "audits", "metrics": {**zero, "error_classes": {}}, "by_actor": {"person": zero, "agent": zero}},
        ],
        "unmapped": {"requests": 7, "top_prefixes": [{"prefix": "/never-shown/", "requests": 7}]},
    }


class _Canopy:
    """canopy's end of the wire."""

    def __init__(self):
        self.posts, self.refusal = [], None

    def _refused(self):
        status, code = self.refusal
        return status, json.dumps({"detail": f"{code}: canopy's own words"})

    def post(self, url, body, **_):
        self.posts.append((url, json.loads(body)))
        if self.refusal:
            status, text = self._refused()
            return status, text.encode(), {}
        return 200, b"{}", {}

    def get(self, url, **_):
        if self.refusal:
            status, text = self._refused()
            raise fetch.FetchError("refused", status=status, detail=json.loads(text)["detail"])
        if url == AREAS:
            areas = [
                {"key": "workflows", "name": "Workflows", "status": "confirmed", "pending": False},
                {"key": "audits", "name": "Audits", "status": "proposed", "pending": True},
                {"key": "tasks", "name": "Tasks", "status": "confirmed", "pending": True},
                {"key": "old", "name": "Old area", "status": "retired", "pending": False},
            ]
            return json.dumps({"areas": areas})
        weeks = [LAST - timedelta(weeks=1), LAST, LAST + timedelta(weeks=1)]

        split = {"person": {"requests": 4000}, "agent": {"requests": 321}}

        def series(*metrics):
            return [
                {"week_start": w.isoformat(), "metrics": m, "by_actor": split if m else {}}
                for w, m in zip(weeks, metrics, strict=True)
            ]

        return json.dumps(
            {
                "areas": [
                    {
                        "key": "workflows",
                        "status": "confirmed",
                        "weeks": series({}, {"requests": 4321, "errors": 1}, {}),
                    },
                    {"key": "_unmapped", "status": "unmapped", "weeks": series({}, {"requests": 9999}, {})},
                ],
                "reports": [{"week_start": LAST.isoformat(), "state": "partial"}],
            }
        )

    def weeks(self):
        return [body["week_start"] for url, body in self.posts if url == USAGE]


@pytest.fixture(autouse=True)
def labs(settings):
    for name, value in LABS_SETTINGS.items():
        setattr(settings, name, value)
    # The click is audited by the middleware's context, as in production.
    settings.MIDDLEWARE = [*LABS_MIDDLEWARE, "connect_labs.audit_trail.middleware.AuditTrailMiddleware"]
    settings.CANOPY_BASE_URL = CANOPY
    settings.CANOPY_APP_NAME = "labs-site"
    settings.CANOPY_SIGNING_KEY = SITE_KEY
    cache.clear()
    yield
    cache.clear()


@pytest.fixture(autouse=True)
def canopy():
    fake = _Canopy()
    with (
        patch.object(fetch, "post_bytes", fake.post),
        patch.object(fetch, "get_text", fake.get),
        patch.object(area_usage, "weekly_usage", side_effect=_document),
    ):
        yield fake


@pytest.fixture
def worker():
    """The queued sends, for a test to run as the worker would."""

    class Worker:
        queued = []

        def run(self):
            args, run_id = self.queued.pop(0)
            tasks.send_weeks_to_canopy.apply(args=args, task_id=run_id)

    it = Worker()
    it.queued = []
    with patch.object(
        tasks.send_weeks_to_canopy, "apply_async", lambda args, task_id: it.queued.append((args, task_id))
    ):
        yield it


@built_once
def staff(client):
    user = get_user_model().objects.create_user(username="staff-name", email="s@dimagi.com", password="pw")
    client.force_login(user)
    # Five complete weeks of data, the oldest from its Wednesday on.
    AuditEvent.objects.create(
        action=Action.PAGE_VIEW,
        source=Source.WEB,
        user=user,
        occurred_at=datetime.combine(LAST - timedelta(weeks=4, days=-2), datetime.min.time(), tzinfo=UTC),
    )
    return user


def url(name=""):
    return reverse(f"labs_admin:canopy_reports{name}")


def page(client, name="", **params):
    response = client.get(url(name), params)
    assert response.status_code == 200
    return " ".join(response.content.decode().split())


def send(client, first=LAST, last=LAST):
    return client.post(url(), {"first": str(first), "last": str(last)}, follow=True).content.decode()


# --- access --------------------------------------------------------------------------------------


def test_an_outsider_can_neither_see_nor_send(client, worker):
    client.force_login(get_user_model().objects.create_user(username="o", email="o@partner.example", password="pw"))
    for name in ("", "_held", "_preview", "_last"):
        assert client.get(url(name)).status_code == 403
    assert client.post(url(), {}).status_code == 403
    assert worker.queued == []


def test_a_send_needs_the_csrf_token(staff, worker):
    client = Client(enforce_csrf_checks=True)
    client.force_login(staff)
    assert client.post(url(), {}).status_code == 403
    assert worker.queued == []


def test_no_agent_tool_sends():
    names = {t["name"] for t in list_tools()}
    assert "ops_area_usage" in names
    assert not [n for n in names if "canopy_report" in n or "send_area" in n]


def test_the_admin_index_links_here(client, staff):
    assert url() in client.get(reverse("labs_admin:index")).content.decode()


# --- status --------------------------------------------------------------------------------------


def test_before_any_send_the_page_says_so_and_when_the_next_run_is(client, staff, canopy):
    html = page(client)
    assert "set up as a canopy site, named <strong>labs-site</strong>" in html
    assert "Labs has no send on record." in html
    assert "05:25 UTC" in html and "Monday" in html
    assert canopy.posts == []


@pytest.mark.parametrize(
    "now, due",
    [
        (datetime(2026, 12, 22, 9, 0, 13, tzinfo=UTC), datetime(2026, 12, 28, 5, 25, tzinfo=UTC)),
        (datetime(2026, 12, 28, 5, 24, 0, tzinfo=UTC), datetime(2026, 12, 28, 5, 25, tzinfo=UTC)),
        (datetime(2026, 12, 28, 5, 26, 0, tzinfo=UTC), datetime(2027, 1, 4, 5, 25, tzinfo=UTC)),
    ],
)
def test_the_next_run_is_the_schedules(now, due):
    with time_machine.travel(now, tick=False):
        assert views.next_run() == due


def test_a_job_switched_off_or_moved_in_the_scheduler_is_what_the_page_says(client, staff):
    job = PeriodicTask.objects.create(
        name="canopy-area-usage",
        task=django_settings.CELERY_BEAT_SCHEDULE["canopy-area-usage"]["task"],
        crontab=CrontabSchedule.objects.create(minute=10, hour=7, day_of_week=3),
    )
    assert "07:10 UTC" in page(client) and "Wednesday" in page(client)
    job.enabled = False
    job.save()
    assert "None: the weekly job is switched off." in page(client)


def test_a_scheduled_send_and_an_operators_are_the_last_send_too(client, staff):
    tasks.report_to_canopy.apply()
    html = page(client)
    assert "by the weekly job" in html and "Canopy took all of it." in html

    call_command("send_area_usage", stdout=StringIO())
    assert "by an operator's command" in page(client)


# --- what canopy holds -----------------------------------------------------------------------------


def test_what_canopy_holds_is_its_complete_weeks_and_areas_waiting(client, staff):
    html = page(client, "_held")
    assert "Of labs' 3 areas in canopy, 1 has numbers" in html
    assert "2 areas waiting for an owner" in html and "Audits, Tasks" in html
    assert "4,321" in html and "nothing received" in html
    assert "9,999" not in html and "Old area" not in html
    assert "4,000" in html and "321" in html and html.count("(incomplete)") == 1
    assert (LAST + timedelta(weeks=1)).strftime("%-d %b %Y") not in html


@pytest.mark.parametrize(
    "status, code, advice",
    [
        (403, "not_linked", "links the labs site on the product"),
        (401, "bad_signature", "update labs"),
        (401, "brand_new_code", "no advice for this code"),
    ],
)
def test_a_refused_read_shows_the_code_and_what_to_do(client, staff, canopy, status, code, advice):
    canopy.refusal = (status, code)
    html = page(client, "_held")
    assert f"{status} {code}" in html and advice in html
    assert "own words" not in html


# --- preview ---------------------------------------------------------------------------------------


def test_the_preview_is_the_last_complete_week_and_sends_nothing(client, staff, canopy):
    html = page(client, "_preview")
    assert LAST.strftime("%-d %b %Y") in html
    assert "1,234 requests, 5 actions, 2 errors, in 1 of 2 areas; 7 requests in no area" in html
    assert "Requests by people: 800. By agents: 400. Not known: 34." in html
    assert ">800</td>" in html and ">400</td>" in html and ">1,234</td>" in html
    assert "incomplete" not in html
    assert "KeyError 2" in html and "Send 1 week to canopy" in html
    assert "never-shown" not in html and staff.username not in html
    assert canopy.posts == []


def test_a_range_is_counted_a_week_at_a_time_and_send_comes_last(client, staff):
    first = LAST - timedelta(weeks=1)
    html = page(client, "_preview", first=first, last=LAST)
    assert "at=1" in html and "Send " not in html
    html = page(client, "_preview", first=first, last=LAST, at=1)
    assert first.strftime("%-d %b %Y") in html and "Send 2 weeks to canopy" in html
    assert client.get(url("_preview"), {"at": "9"}).status_code == 400


def test_a_week_only_partly_recorded_says_so_and_why(client, staff):
    first = LAST - timedelta(weeks=4)
    html = page(client, "_preview", first=first, last=first)
    assert "Canopy will be told this week is incomplete: pages were recorded only from" in html


def test_a_week_whose_page_views_cannot_be_read_cannot_be_sent(client, staff):
    without = {"source": ["audit_trail", "mcp_audit_log"]}
    with patch.object(area_usage, "weekly_usage", side_effect=lambda week: _document(week) | without):
        html = page(client, "_preview")
    assert "could not read page views from Umami" in html and "Send 1 week" not in html


def test_the_page_says_what_each_number_counts(client, staff):
    html = page(client)
    for said in area_usage.DEFINITIONS.values():
        assert conditional_escape(said["means"]) in html
    assert set(views.NAMES) == {*area_usage.DEFINITIONS, "error_classes"}


def test_a_week_that_cannot_be_counted_cannot_be_sent(client, staff):
    with patch.object(area_usage, "weekly_usage", side_effect=MCPToolError("UPSTREAM_ERROR", "Too slow.")):
        html = page(client, "_preview")
    assert "Too slow." in html and "Send 1 week" not in html


# --- send --------------------------------------------------------------------------------------------


def test_a_send_is_queued_then_shown_week_by_week(client, staff, canopy, worker):
    first = LAST - timedelta(weeks=1)
    html = send(client, first, LAST)
    assert canopy.posts == [] and len(worker.queued) == 1
    assert "Sending now" in html and html.count("waiting") == 3
    assert "HX-Refresh" not in client.get(url("_last"))

    worker.run()
    assert [to for to, _ in canopy.posts] == [MANIFEST, USAGE, USAGE]
    assert canopy.weeks() == [LAST.isoformat(), first.isoformat()]
    assert client.get(url("_last"))["HX-Refresh"] == "true"
    html = page(client)
    assert "from this page" in html and "Canopy took all of it." in html and html.count(": taken") == 3


def test_a_second_click_starts_nothing(client, staff, worker):
    send(client)
    assert "already running" in send(client)
    assert len(worker.queued) == 1
    worker.run()
    send(client)
    assert len(worker.queued) == 1


def test_a_send_is_in_the_audit_trail_under_whoever_asked(client, staff, worker):
    send(client)
    asked = AuditEvent.objects.get(resource_type="canopy_report_run")
    assert (asked.user_id, asked.action, asked.metadata) == (staff.pk, Action.CREATE, {"weeks": [LAST.isoformat()]})
    worker.run()
    sent = AuditEvent.objects.filter(resource_type=canopy_report.RESOURCE, request_id=f"celery:{asked.resource_id}")
    assert set(sent.values_list("resource_id", "outcome")) == {("manifest", "success"), (LAST.isoformat(), "success")}


def test_a_refused_send_shows_each_code_and_what_to_do(client, staff, canopy, worker):
    canopy.refusal = (403, "not_linked")
    send(client)
    worker.run()
    html = page(client)
    assert "Canopy took none of it." in html and html.count("not taken (<code>403 not_linked</code>)") == 2
    assert html.count("links the labs site on the product") == 1
    assert "own words" not in html


@pytest.mark.parametrize(
    "first, last, why",
    [
        (LAST + timedelta(weeks=1), LAST + timedelta(weeks=1), "complete weeks labs has data for"),
        (LAST - timedelta(weeks=5), LAST, "complete weeks labs has data for"),
        (LAST, LAST - timedelta(weeks=1), "after the last one"),
        (LAST + timedelta(days=1), LAST, "must be a Monday"),
    ],
)
def test_only_complete_weeks_with_data_can_be_sent(client, staff, worker, first, last, why):
    assert why in send(client, first, last)
    assert worker.queued == []


def test_a_broker_that_is_away_is_said_and_does_not_block_the_next_send(client, staff):
    with patch.object(tasks.send_weeks_to_canopy, "apply_async", side_effect=ConnectionError("private")):
        html = send(client)
    assert "could not reach its background worker" in html and "private" not in html
    assert not canopy_report.sending()


def test_a_worker_that_died_is_said_to_have_not_finished(client, staff, worker):
    send(client)
    run_id = worker.queued[0][1]
    with audit_context(source=Source.CELERY, request_id=f"celery:{run_id}"):
        canopy_report.send_manifest(canopy_report.client())
    cache.delete(canopy_report._LOCK)
    html = page(client)
    assert "It did not finish." in html and "no result" in html and "List of areas: taken" in html


def test_a_later_weekly_send_replaces_an_unfinished_one(client, staff, worker):
    send(client)
    cache.delete(canopy_report._LOCK)
    tasks.report_to_canopy.apply()
    assert "by the weekly job" in page(client)


# --- unconfigured ------------------------------------------------------------------------------------


def test_where_labs_is_no_canopy_site_it_says_so_and_cannot_send(client, staff, settings, worker, canopy):
    settings.CANOPY_SIGNING_KEY = ""
    html = page(client)
    assert "not set up as a canopy site here" in html and "CANOPY_SIGNING_KEY" in html
    assert 'data-testid="choose"' not in html
    assert "until it is set up" in page(client, "_held")
    assert "Send 1 week" not in page(client, "_preview")
    assert "Nothing was sent" in send(client)
    assert worker.queued == [] and canopy.posts == []


def test_with_no_data_there_is_nothing_to_choose(client, worker):
    client.force_login(get_user_model().objects.create_user(username="n", email="n@dimagi.com", password="pw"))
    with patch.object(area_usage, "recorded_since", return_value={}):
        assert "no complete week of data yet" in page(client)
        assert "no complete week of data yet" in send(client)
    assert worker.queued == []


def test_weeks_with_data_start_in_the_week_of_the_first_record():
    assert area_usage.weeks_with_data({"web": LAST + timedelta(days=3), "tools": LAST - timedelta(days=1)}) == [
        LAST,
        LAST - timedelta(weeks=1),
    ]
    assert area_usage.weeks_with_data({"web": date.today()}) == []
