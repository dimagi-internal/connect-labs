"""Pre-warming Formplayer's shared build cache (formplayer patches 0010-0011).

`formplayer.warm_app` is a labs service request (v2, no worker, no token); a newly resolved build
queues one warm per build (`schedule_warm`); worker lists record the apps they show
(`cache.record_apps`) for the hourly beat (`tasks.warm_seen_apps`); and an old Formplayer without
the endpoint is tolerated everywhere.
"""

from __future__ import annotations

import io
import json

import pytest
from django.core.management import CommandError, call_command

from connect_labs.commcare_screens import builds
from connect_labs.connect_web import cache as lcache
from connect_labs.connect_web import formplayer, service, tasks
from connect_labs.connect_web.errors import FormplayerError

from . import fakes

pytestmark = pytest.mark.django_db

LEARN_BUILD = fakes.BUILD_IDS["learnapp123"]
DELIVER_BUILD = fakes.BUILD_IDS["deliverapp456"]


@pytest.fixture
def warm_on(settings):
    settings.CONNECT_WEB_WARM_APPS = True


@pytest.fixture
def queued(monkeypatch):
    """Celery calls made by `schedule_warm`, instead of a broker."""
    calls = []
    monkeypatch.setattr(tasks.warm_app_task, "delay", lambda *args: calls.append(args))
    return calls


def test_warm_app_is_a_tokenless_v2_service_request(servers):
    result = formplayer.warm_app(fakes.HQ, "nets-learn", LEARN_BUILD)

    assert result == formplayer.WarmResult(supported=True, status="ok", template="built", ms=9100)
    request = servers.formplayer.requests[-1]
    assert request.url.path == "/labs/warm_app"
    assert "X-Labs-HQ-Token" not in request.headers
    assert "X-Labs-Signature" not in request.headers  # v1 is refused on this route anyway
    assert request.headers["X-Labs-HQ-Host"] == fakes.HQ
    assert json.loads(request.content) == {"domain": "nets-learn", "app_id": LEARN_BUILD}
    assert servers.formplayer.v2_verified == 1  # the fake checked sha256("") as the token hash


def test_an_old_formplayer_without_the_endpoint_is_unsupported_not_an_error(servers):
    servers.formplayer.warm_reply = None  # 401: its filter wants a token
    assert formplayer.warm_app(fakes.HQ, "nets-learn", LEARN_BUILD).supported is False
    servers.formplayer.warm_reply = (404, {})
    assert formplayer.warm_app(fakes.HQ, "nets-learn", LEARN_BUILD).supported is False


def test_engine_answers_are_passed_back(servers):
    servers.formplayer.warm_reply = (502, {"status": "error", "exception": "Application not found"})
    result = formplayer.warm_app(fakes.HQ, "nets-learn", LEARN_BUILD)
    assert (result.supported, result.status, result.detail) == (True, "error", "Application not found")
    servers.formplayer.warm_reply = (404, {"status": "disabled"})
    assert formplayer.warm_app(fakes.HQ, "nets-learn", LEARN_BUILD).supported is False
    servers.formplayer.warm_reply = (200, {"status": "ok", "template": "exists", "ms": 3})
    assert formplayer.warm_app(fakes.HQ, "nets-learn", LEARN_BUILD).template == "exists"


def test_unreachable_formplayer_raises(servers, monkeypatch):
    import httpx

    def refuse(request):
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(servers.formplayer, "handle", refuse)
    with pytest.raises(FormplayerError):
        formplayer.warm_app(fakes.HQ, "nets-learn", LEARN_BUILD)
    assert tasks.warm_app_task(fakes.HQ, "nets-learn", LEARN_BUILD) == "unreachable"


def test_a_newly_resolved_build_queues_one_warm(servers, warm_on, queued):
    assert formplayer.resolve_build_id(fakes.HQ, "nets-learn", "learnapp123") == LEARN_BUILD
    assert queued == [(fakes.HQ, "nets-learn", LEARN_BUILD)]

    # The build id is cached: nothing new. Expired from the build cache: still the same build,
    # already queued today, so no second warm.
    formplayer.resolve_build_id(fakes.HQ, "nets-learn", "learnapp123")
    builds.forget(fakes.HQ, "nets-learn", "learnapp123")
    formplayer.resolve_build_id(fakes.HQ, "nets-learn", "learnapp123")
    assert len(queued) == 1

    # Another build (a new release) is new.
    formplayer.resolve_build_id(fakes.HQ, "nets-deliver", "deliverapp456")
    assert queued[-1] == (fakes.HQ, "nets-deliver", DELIVER_BUILD)


def test_no_warm_when_switched_off_or_asked_not_to(servers, queued, settings):
    formplayer.resolve_build_id(fakes.HQ, "nets-learn", "learnapp123")  # conftest: off
    settings.CONNECT_WEB_WARM_APPS = True
    builds.forget(fakes.HQ, "nets-learn", "learnapp123")
    formplayer.resolve_build_id(fakes.HQ, "nets-learn", "learnapp123", warm=False)
    assert queued == []


def test_a_broker_outage_never_fails_the_request_and_retries_later(servers, warm_on, monkeypatch):
    def down(*args):
        raise ConnectionError("broker down")

    monkeypatch.setattr(tasks.warm_app_task, "delay", down)
    assert formplayer.resolve_build_id(fakes.HQ, "nets-learn", "learnapp123") == LEARN_BUILD
    # The claim was dropped, so the next resolve tries again.
    assert lcache.claim_warm("www.commcarehq.org", "nets-learn", LEARN_BUILD) is True


def test_the_warm_task_runs_against_formplayer(servers):
    assert tasks.warm_app_task(fakes.HQ, "nets-learn", LEARN_BUILD) == "ok"
    assert servers.formplayer.warms == [(fakes.HQ, {"domain": "nets-learn", "app_id": LEARN_BUILD})]


def test_a_worker_list_records_its_active_apps(servers, staff, pool_worker):
    servers.opportunities = [
        fakes.opportunity(),
        fakes.opportunity(opportunity_id="inactive", is_active=False),
    ]
    session = service.check_out(staff, pool_worker)
    service.list_opportunities(session)

    assert set(lcache.seen_apps()) == {
        (fakes.HQ, "nets-learn", "learnapp123"),
        (fakes.HQ, "nets-deliver", "deliverapp456"),
    }


def test_apps_of_skips_inactive_unknown_hosts_and_missing_apps():
    opps = [
        fakes.opportunity(),
        fakes.opportunity(is_active=False),
        {"learn_app": {"cc_domain": "d", "cc_app_id": "a", "install_url": "https://evil.example/a/d/apps/x"}},
        {"learn_app": {"cc_domain": "d"}},
        "not a dict",
    ]
    assert service.apps_of(opps) == [
        (fakes.HQ, "nets-learn", "learnapp123"),
        (fakes.HQ, "nets-deliver", "deliverapp456"),
    ]


def test_record_apps_is_bounded_and_newest_first(monkeypatch):
    monkeypatch.setattr(lcache, "MAX_APPS", 3)
    for i in range(5):
        lcache.record_apps([(fakes.HQ, "dom", f"app{i}")])
    assert lcache.seen_apps() == [(fakes.HQ, "dom", f"app{i}") for i in (4, 3, 2)]


def test_the_beat_warms_every_seen_app(servers, warm_on):
    lcache.record_apps([(fakes.HQ, "nets-learn", "learnapp123"), (fakes.HQ, "nets-deliver", "deliverapp456")])
    lcache.record_apps([(fakes.HQ, "nets-gone", "noapp")])  # nothing released

    assert tasks.warm_seen_apps() == 2
    assert sorted(body["app_id"] for _, body in servers.formplayer.warms) == sorted([LEARN_BUILD, DELIVER_BUILD])


def test_the_beat_stops_at_an_old_formplayer(servers, warm_on):
    servers.formplayer.warm_reply = None
    lcache.record_apps([(fakes.HQ, "nets-learn", "learnapp123"), (fakes.HQ, "nets-deliver", "deliverapp456")])
    rows = tasks.warm_apps(lcache.seen_apps())
    assert [r["status"] for r in rows] == ["unsupported"]
    assert tasks.warm_seen_apps() == 0


def test_the_beat_does_nothing_when_off(servers, settings):
    lcache.record_apps([(fakes.HQ, "nets-learn", "learnapp123")])
    assert tasks.warm_seen_apps() == 0
    assert servers.formplayer.warms == []


def test_command_warms_one_app_one_build_or_all_seen(servers):
    out = io.StringIO()
    call_command("connect_web_warm_apps", "--domain", "nets-learn", "--app-id", "learnapp123", stdout=out)
    assert f"build={LEARN_BUILD}: ok built 9100ms" in out.getvalue()

    out = io.StringIO()
    servers.formplayer.warm_reply = (200, {"status": "ok", "template": "exists", "ms": 4})
    call_command("connect_web_warm_apps", "--domain", "nets-deliver", "--build-id", DELIVER_BUILD, stdout=out)
    assert f"build={DELIVER_BUILD}: ok exists 4ms" in out.getvalue()

    out = io.StringIO()
    call_command("connect_web_warm_apps", stdout=out)
    assert "No apps seen yet" in out.getvalue()
    lcache.record_apps([(fakes.HQ, "nets-learn", "learnapp123")])
    out = io.StringIO()
    call_command("connect_web_warm_apps", stdout=out)
    assert "nets-learn app=learnapp123" in out.getvalue()

    with pytest.raises(CommandError):
        call_command("connect_web_warm_apps", "--build-id", "x")
    with pytest.raises(CommandError):
        call_command("connect_web_warm_apps", "--domain", "d", "--app-id", "a", "--hq", "https://evil.example")
