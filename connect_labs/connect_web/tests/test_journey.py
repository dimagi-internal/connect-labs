"""The journey check (`journey.py`), its command, its scheduled task and the picker's Health strip,
against the fake PersonalID / Connect / HQ / Formplayer."""

import json
import logging

import pytest
from django.core.management import CommandError, call_command
from django.urls import reverse

from connect_labs.connect_web import journey, service, tasks
from connect_labs.connect_web.models import JourneyCheck, PoolWorker, WorkerSession

from . import fakes

pytestmark = pytest.mark.django_db

WORKER = "Test Worker 1"


@pytest.fixture(autouse=True)
def _no_bundle_on_disk(monkeypatch):
    # The test run has no built bundle; the step itself is pinned below.
    monkeypatch.setattr(journey, "bundle_present", lambda: "connect-web-bundle.abc123.js (512 KB)")


def _claim(servers):
    servers.opportunities = [fakes.opportunity(claim={"max_payments": 20, "date_claimed": "2026-11-05"})]


def _steps(result):
    return {s.step: s for s in result.steps}


def test_the_journey_drives_learn_and_deliver_without_submitting(servers, pool_worker):
    _claim(servers)
    result = journey.run(worker=WORKER)
    assert result.status == "ok", journey.format_table(result)
    names = [s.step for s in result.steps]
    assert names == [
        "checkout",
        "sign_in",
        "opportunities",
        "opportunity",
        "player_bundle",
        "learn_open",
        "learn_form",
        "learn_answer",
        "deliver_open",
        "deliver_form",
        "deliver_answer",
        "release",
    ]
    steps = _steps(result)
    assert "answered 1 (text): accepted" in steps["learn_answer"].detail
    assert "2 deliveries" in steps["opportunity"].detail
    # Nothing reached HQ or Connect: no submit, and the worker is free again.
    assert servers.formplayer.body_for("submit-all") == []
    assert not result.submitted
    assert pool_worker.active_session() is None
    # Learn and deliver ran as the worker, in their own domains.
    domains = {b["domain"] for b in servers.formplayer.body_for("navigate_menu_start")}
    assert domains == {"nets-learn", "nets-deliver"}


def test_an_unclaimed_opportunity_skips_deliver(servers, pool_worker):
    result = journey.run(worker=WORKER)
    assert result.ok
    assert _steps(result)["deliver_open"].detail.startswith("skipped")


def test_a_failure_is_a_failed_step_with_plain_text_and_the_worker_is_released(servers, pool_worker):
    servers.formplayer.responses["navigate_menu_start"] = (401, {})
    result = journey.run(worker=WORKER)
    assert result.status == "failed"
    assert result.failed_step == "learn_open"
    assert "ENGINE_AUTH_FAILED" in _steps(result)["learn_open"].detail
    assert _steps(result)["release"].ok
    assert pool_worker.active_session() is None
    assert "hq-" not in json.dumps(result.to_dict()) and "pid-access" not in json.dumps(result.to_dict())


def test_a_sign_in_failure_stops_the_run(servers, pool_worker):
    servers.backup_code = "999999"  # PersonalID refuses the saved code
    result = journey.run(worker=WORKER)
    assert result.failed_step == "sign_in"
    assert [s.step for s in result.steps][-1] == "release"


def test_a_worker_someone_else_holds_is_left_alone(servers, pool_worker, other_staff):
    service.check_out(other_staff, pool_worker)
    result = journey.run(worker=WORKER)
    assert result.status == "skipped"
    assert "Col League" in result.summary
    assert pool_worker.active_session().user == other_staff
    assert servers.requests == []


def test_take_over_puts_the_holders_checkout_back(servers, pool_worker, other_staff):
    service.check_out(other_staff, pool_worker)
    WorkerSession.objects.update(last_used_at="2000-01-01T00:00:00Z")
    result = journey.run(worker=WORKER, take_over=True)
    assert result.ok, journey.format_table(result)
    assert "restored" in _steps(result)["release"].detail
    assert pool_worker.active_session().user == other_staff


def test_an_unknown_worker_fails_setup(servers, db):
    result = journey.run(worker="Nobody")
    assert result.status == "failed" and result.failed_step == "setup"


def test_submitting_needs_the_canary(servers, pool_worker, settings):
    settings.CONNECT_WEB_JOURNEY_CANARY_OPPORTUNITY = ""
    with pytest.raises(Exception, match="CANARY"):
        journey.run(worker=WORKER, submit=True)
    settings.CONNECT_WEB_JOURNEY_CANARY_OPPORTUNITY = fakes.OPP_UUID
    with pytest.raises(Exception, match="only on the configured canary"):
        journey.run(worker=WORKER, submit=True, opportunity="77")
    assert servers.formplayer.body_for("submit-all") == []


def test_the_canary_submits_and_waits_for_connect(servers, pool_worker, settings, monkeypatch):
    settings.CONNECT_WEB_JOURNEY_CANARY_OPPORTUNITY = fakes.OPP_UUID
    monkeypatch.setattr(journey, "PROGRESS_POLL_SECONDS", 0)
    handle = servers.formplayer.handle

    def counted(request):
        response = handle(request)
        if request.url.path == "/submit-all":  # Connect hears of the assessment
            servers.learn_progress["assessments"].append({"date": "2026-11-28", "score": 80, "passed": True})
        return response

    servers.formplayer.handle = counted
    result = journey.run(worker=WORKER, submit=True, progress_wait_seconds=5)
    assert result.ok, journey.format_table(result)
    assert result.submitted
    steps = _steps(result)
    assert "learn form submitted" in steps["submit"].detail
    assert steps["progress"].detail == "learn progress 1 → 2"
    answers = servers.formplayer.body_for("submit-all")[-1]["answers"]
    assert answers["1"] and answers["9"] == 1  # required questions got test answers


def test_the_canary_fails_when_connect_never_counts_it(servers, pool_worker, settings, monkeypatch):
    settings.CONNECT_WEB_JOURNEY_CANARY_OPPORTUNITY = fakes.OPP_UUID
    monkeypatch.setattr(journey, "PROGRESS_POLL_SECONDS", 0)
    _claim(servers)
    result = journey.run(worker=WORKER, submit=True, progress_wait_seconds=0)
    assert result.failed_step == "progress"


def test_the_table_and_the_record(servers, pool_worker):
    result = journey.run(worker=WORKER)
    table = journey.format_table(result)
    assert table.splitlines()[0] == f"Connect Web journey: OK -- worker {WORKER}"
    assert "learn_answer" in table
    row = journey.record(result, trigger="manual")
    assert row.status == "ok" and row.steps[0]["step"] == "checkout" and journey.latest() == row


def test_the_bundle_step_fails_when_the_bundle_is_missing(monkeypatch):
    monkeypatch.undo()
    from django.contrib.staticfiles import finders

    monkeypatch.setattr(finders, "find", lambda path: None)
    with pytest.raises(Exception, match="bundle"):
        journey.bundle_present()


# -- the command -------------------------------------------------------------------------------


def test_the_command_prints_the_table_and_passes(servers, pool_worker, capsys):
    call_command("connect_web_journey_check", "--worker", WORKER)
    out = capsys.readouterr().out
    assert "Connect Web journey: OK" in out and "learn_form" in out
    assert JourneyCheck.objects.count() == 0  # recorded only when asked


def test_the_command_json_and_record(servers, pool_worker, capsys):
    call_command("connect_web_journey_check", "--worker", WORKER, "--json", "--record")
    data = json.loads(capsys.readouterr().out)
    assert data["status"] == "ok" and data["steps"][0]["step"] == "checkout"
    assert JourneyCheck.objects.get().trigger == "command"


def test_the_command_fails_on_a_failed_step(servers, pool_worker):
    servers.formplayer.responses["navigate_menu_start"] = (401, {})
    with pytest.raises(CommandError, match="learn_open"):
        call_command("connect_web_journey_check", "--worker", WORKER)


# -- the scheduled check and the picker -----------------------------------------------------------


def test_the_task_records_and_alerts_on_failure(servers, pool_worker, settings, caplog):
    settings.CONNECT_WEB_JOURNEY_WORKER = WORKER
    servers.formplayer.responses["navigate_menu_start"] = (401, {})
    with caplog.at_level(logging.WARNING, logger="connect_labs.connect_web.journey"):
        assert tasks.journey_check() == "failed"
    check = JourneyCheck.objects.get()
    assert check.status == "failed" and check.trigger == "schedule" and check.failed_step == "learn_open"
    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert errors and "journey check FAILED" in errors[0].getMessage()


def test_the_task_never_submits(servers, pool_worker, settings):
    settings.CONNECT_WEB_JOURNEY_WORKER = WORKER
    settings.CONNECT_WEB_JOURNEY_CANARY_OPPORTUNITY = fakes.OPP_UUID
    _claim(servers)
    assert tasks.journey_check() == "ok"
    assert servers.formplayer.body_for("submit-all") == []


def test_the_schedule_runs_the_task():
    from django.conf import settings as django_settings

    entry = django_settings.CELERY_BEAT_SCHEDULE["connect-web-journey-check"]
    assert entry["task"] == tasks.journey_check.name


def test_staff_see_the_health_strip(client, staff, servers, pool_worker):
    journey.record(journey.run(worker=WORKER), trigger="schedule")
    client.force_login(staff)
    page = client.get(reverse("connect_web:workers")).content.decode()
    assert 'data-testid="cw-health"' in page and "journey check passed" in page


def test_an_allow_listed_non_staff_user_does_not(client, outsider, settings, servers, pool_worker):
    settings.CONNECT_WEB_ALLOWED_EMAILS = ["outsider@example.com"]
    JourneyCheck.objects.create(status="failed", failed_step="learn_open", summary="x")
    client.force_login(outsider)
    page = client.get(reverse("connect_web:workers")).content.decode()
    assert "cw-health" not in page


def test_the_check_user_cannot_sign_in(db):
    user = journey.check_user()
    assert not user.has_usable_password() and journey.check_user() == user
    assert PoolWorker.objects.count() == 0


def test_the_canary_runs_as_its_own_worker_from_its_path(servers, pool_worker, settings, monkeypatch):
    settings.CONNECT_WEB_JOURNEY_WORKER = "Nobody"  # the 6-hourly check's worker is not the canary's
    settings.CONNECT_WEB_JOURNEY_CANARY_WORKER = WORKER
    settings.CONNECT_WEB_JOURNEY_CANARY_OPPORTUNITY = fakes.OPP_UUID
    settings.CONNECT_WEB_JOURNEY_CANARY_PATH = "0, 0"
    monkeypatch.setattr(journey, "PROGRESS_POLL_SECONDS", 0)
    walked = []
    navigate = journey.engine.navigate

    def spy(ws, opp_id, kind, selections, **kwargs):
        if not kwargs.get("start"):
            walked.append(list(selections))
        return navigate(ws, opp_id, kind, selections, **kwargs)

    monkeypatch.setattr(journey.engine, "navigate", spy)
    result = journey.run(submit=True, progress_wait_seconds=0)
    assert result.worker == WORKER
    assert walked[0] == ["0", "0"]  # straight to the configured screen, not the first item of the root
    assert result.submitted


def test_the_canary_task_is_off_until_an_opportunity_is_set(servers, pool_worker, settings):
    settings.CONNECT_WEB_JOURNEY_CANARY_OPPORTUNITY = ""
    assert tasks.journey_canary() == "off"
    assert not JourneyCheck.objects.exists()


def test_the_canary_task_submits_and_records(servers, pool_worker, settings, monkeypatch):
    settings.CONNECT_WEB_JOURNEY_CANARY_WORKER = WORKER
    settings.CONNECT_WEB_JOURNEY_CANARY_OPPORTUNITY = fakes.OPP_UUID
    monkeypatch.setattr(journey, "PROGRESS_WAIT_SECONDS", 0)
    tasks.journey_canary()
    check = JourneyCheck.objects.get()
    assert check.trigger == "canary" and check.submitted
    assert servers.formplayer.body_for("submit-all")


def test_the_schedule_runs_the_canary():
    from django.conf import settings as django_settings

    entry = django_settings.CELERY_BEAT_SCHEDULE["connect-web-journey-canary"]
    assert entry["task"] == tasks.journey_canary.name
