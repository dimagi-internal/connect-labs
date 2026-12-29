"""An audit creation whose worker is killed says so, and can be started again only while that is safe.

It used to say "running" for good: the job record is written by the task itself, and a killed process
writes nothing.
"""

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from celery.exceptions import WorkerLostError, WorkerShutdown, WorkerTerminate
from django.core.cache import cache, caches
from django.test import RequestFactory

from connect_labs.audit import creation_state, tasks, views
from connect_labs.audit.data_access import is_audit_creation_cancelled, mark_audit_creation_cancelled

TASK = "11111111-1111-1111-1111-111111111111"
KWARGS = {"access_token": "sekret", "username": "maker", "opportunities": [{"id": 7}], "criteria": {"title": "A"}}


@pytest.fixture(autouse=True)
def _clean():
    cache.clear()
    yield
    cache.clear()


def _job(**over):
    now = datetime.now(timezone.utc).isoformat()
    return {
        "id": 5,
        "task_id": TASK,
        "title": "A",
        "status": "running",
        "progress": {},
        "result": None,
        "error": None,
        "created_at": now,
        "updated_at": now,
        **over,
    }


def _kill(*, making=False):
    """A creation that started and whose process then died, as Celery's parent process reports it."""
    creation_state.remember(TASK, "maker", KWARGS)
    cache.set(creation_state._started(TASK), True, 60)
    cache.set(creation_state._beat(TASK), True, 60)
    if making:
        creation_state.making_audits(TASK)
    creation_state._on_task_failure(
        sender=tasks.run_audit_creation, task_id=TASK, exception=WorkerLostError("signal 9 (SIGKILL)")
    )


@pytest.fixture
def api(monkeypatch):
    store = {"job": _job(), "sent": []}
    da = MagicMock()
    da.get_audit_creation_jobs.side_effect = lambda **k: [dict(store["job"])]

    def update(job_id, username, **changes):
        store["job"].update({k: v for k, v in changes.items() if v is not None})

    da.update_audit_creation_job.side_effect = update
    monkeypatch.setattr(views, "AuditDataAccess", lambda **k: da)
    monkeypatch.setattr(tasks.run_audit_creation, "apply_async", lambda **k: store["sent"].append(k))

    def request(view, method="get", username="maker", **url):
        req = getattr(RequestFactory(), method)("/")
        req.user = SimpleNamespace(username=username, is_authenticated=True)
        req.session = {"labs_oauth": {"access_token": "fresh"}}
        response = view.as_view()(req, **url)
        return response.status_code, json.loads(response.content)

    store["da"] = da
    store["list"] = lambda username="maker": request(views.AuditCreationJobsAPIView, username=username)[1]["jobs"]
    store["retry"] = lambda username="maker": request(
        views.AuditCreationJobRetryAPIView, "post", username=username, job_id=5
    )
    store["status"] = lambda: request(views.AuditCreationStatusAPIView, task_id=TASK)[1]
    return store


def test_a_killed_creation_is_listed_as_failed_and_can_be_started_again(api):
    _kill()
    [job] = api["list"]()
    assert (job["status"], job["can_retry"]) == ("failed", True)
    assert "stopped part way" in job["error"] and "Try again" in job["error"]
    assert api["job"]["status"] == "failed"  # on the record too


def test_a_running_or_waiting_creation_is_not_failed(api):
    creation_state.remember(TASK, "maker", KWARGS)
    assert api["list"]()[0]["status"] == "running"  # queued, not started
    cache.set(creation_state._started(TASK), True, 60)
    cache.set(creation_state._beat(TASK), True, 60)
    assert api["list"]()[0]["status"] == "running"


def test_a_worker_that_went_whole_is_noticed_by_its_missing_beats(api):
    creation_state.remember(TASK, "maker", KWARGS)
    cache.set(creation_state._started(TASK), True, 60)
    assert api["list"]()[0]["status"] == "failed"


def test_the_status_endpoint_says_it_failed(api, monkeypatch):
    monkeypatch.setattr("celery.result.AsyncResult", lambda task_id: SimpleNamespace(state="PROGRESS", info={}))
    assert api["status"]()["status"] != "failed"
    _kill()
    answer = api["status"]()
    assert answer["status"] == "failed" and "stopped part way" in answer["error"]


def test_try_again_starts_it_once_with_the_askers_own_token(api):
    _kill()
    status, answer = api["retry"]()
    assert status == 200 and answer["task_id"] != TASK
    [sent] = api["sent"]
    assert sent["task_id"] == answer["task_id"] == api["job"]["task_id"]
    assert sent["kwargs"] == {**KWARGS, "access_token": "fresh"}
    api["job"]["task_id"] = TASK  # a second click on a stale page
    assert api["retry"]()[0] == 409
    assert len(api["sent"]) == 1


def test_nobody_else_can_start_it_again(api):
    _kill()
    assert api["list"](username="other")[0]["can_retry"] is False
    assert api["retry"](username="other")[0] == 409
    assert api["sent"] == []


def test_one_that_had_begun_making_audits_is_never_started_again(api):
    """A second run would make a second copy of each."""
    _kill(making=True)
    [job] = api["list"]()
    assert job["can_retry"] is False and "two of each" in job["error"]
    assert api["retry"]()[0] == 409
    assert api["sent"] == []


def test_a_running_creation_cannot_be_retried(api):
    creation_state.remember(TASK, "maker", KWARGS)
    cache.set(creation_state._started(TASK), True, 60)
    cache.set(creation_state._beat(TASK), True, 60)
    assert api["retry"]()[0] == 409


def test_a_retry_that_cannot_be_queued_can_be_asked_for_again(api, monkeypatch):
    _kill()

    def refuse(**k):
        raise ConnectionError("broker down")

    monkeypatch.setattr(tasks.run_audit_creation, "apply_async", refuse)
    assert api["retry"]()[0] == 500
    assert api["job"]["task_id"] == TASK
    assert api["list"]()[0]["can_retry"] is True


def test_the_token_is_never_kept():
    creation_state.remember(TASK, "maker", KWARGS)
    assert "sekret" not in repr(cache.get(creation_state._request(TASK)))


def test_a_cancelled_creation_is_not_a_lost_one(api):
    cache.set(creation_state._started(TASK), True, 60)
    mark_audit_creation_cancelled(TASK)
    creation_state._on_task_failure(
        sender=tasks.run_audit_creation, task_id=TASK, exception=WorkerLostError("signal 15")
    )
    assert not creation_state.lost(TASK)


def test_it_is_reported_once_and_other_failures_are_not(api, caplog):
    creation_state._on_task_failure(sender=tasks.run_audit_creation, task_id="x", exception=ValueError())
    creation_state._on_task_failure(sender=SimpleNamespace(name="a.b"), task_id="x", exception=WorkerLostError())
    assert not caplog.records
    _kill()
    api["list"]()
    api["list"]()
    reports = [r for r in caplog.records if r.exc_info and r.exc_info[0] is creation_state.AuditCreationLostError]
    assert len(reports) == 1


def test_an_old_running_job_nothing_is_working_on_is_closed(api):
    """Left "running" by a worker killed before any of this was tracked."""
    old = (datetime.now(timezone.utc) - timedelta(days=3)).isoformat()
    api["job"].update(created_at=old, updated_at=old)
    [job] = api["list"]()
    assert job["status"] == "failed" and "stopped part way" in job["error"]
    assert api["job"]["status"] == "failed"


def test_an_ended_creation_leaves_nothing_behind():
    seen = {}

    def work(self):
        seen["beating"] = cache.get(creation_state._beat(TASK))
        raise ValueError("ordinary failure")

    task = SimpleNamespace(request=SimpleNamespace(id=TASK, is_eager=False))
    creation_state.remember(TASK, "maker", KWARGS)
    with pytest.raises(ValueError):
        creation_state.watched(work)(task)
    assert seen["beating"] and not creation_state.lost(TASK)
    assert cache.get(creation_state._request(TASK)) is None


def test_the_task_is_watched():
    assert hasattr(tasks.run_audit_creation.run, "__wrapped__")


def _stopped_by(ending):
    """A creation running in a worker when `ending` is raised in it."""

    def work(self):
        raise ending

    creation_state.remember(TASK, "maker", KWARGS)
    task = SimpleNamespace(request=SimpleNamespace(id=TASK, is_eager=False))
    with pytest.raises(type(ending)):
        creation_state.watched(work)(task)


@pytest.mark.parametrize("ending", [SystemExit(-241), WorkerShutdown(0), WorkerTerminate(1), KeyboardInterrupt()])
def test_a_creation_a_deploy_stopped_is_lost_at_once_and_can_be_started_again(api, ending):
    """A deploy's SIGTERM is a cold shutdown: the process running the task is told to exit, which Python raises
    in the task as SystemExit. That ran the clean-up of a finished creation, and it read "running" for good."""
    _stopped_by(ending)
    [job] = api["list"]()
    assert (job["status"], job["can_retry"]) == ("failed", True)
    assert api["retry"]()[0] == 200


def test_a_person_who_cancels_is_not_told_of_a_loss(api):
    def work(self):
        mark_audit_creation_cancelled(TASK)
        raise SystemExit(-241)  # the revoke's own signal

    creation_state.remember(TASK, "maker", KWARGS)
    with pytest.raises(SystemExit):
        creation_state.watched(work)(SimpleNamespace(request=SimpleNamespace(id=TASK, is_eager=False)))
    assert not creation_state.lost(TASK) and creation_state.report_all_lost() == 0


def _losses(caplog):
    return [r for r in caplog.records if r.exc_info and r.exc_info[0] is creation_state.AuditCreationLostError]


@pytest.mark.django_db
def test_a_loss_is_logged_by_the_periodic_sweep_without_anybody_looking(caplog):
    from connect_labs.workflow.tasks import sweep_stale_workflow_runs

    _stopped_by(SystemExit(-241))
    assert not _losses(caplog)
    sweep_stale_workflow_runs()
    sweep_stale_workflow_runs()
    assert len(_losses(caplog)) == 1


def test_the_sweep_logs_only_what_was_lost(caplog):
    def task(name):
        return SimpleNamespace(request=SimpleNamespace(id=name, is_eager=False))

    seen = []
    creation_state.watched(lambda self: seen.append(creation_state.report_all_lost()))(task("ended"))
    creation_state._list_as_started("beating")
    cache.set(creation_state._started("beating"), True, 60)
    cache.set(creation_state._beat("beating"), True, 60)
    assert seen == [0] and creation_state.report_all_lost() == 0
    cache.delete(creation_state._beat("beating"))  # killed with its whole machine
    assert creation_state.report_all_lost() == 1
    assert len(_losses(caplog)) == 1


def _alive():
    creation_state.remember(TASK, "maker", KWARGS)
    cache.set(creation_state._beat(TASK), True, 60)
    cache.set(creation_state._started(TASK), True, 60)


def _on_first_read_of_the_beat(monkeypatch, do):
    """The first read of the beat finds nothing, after `do` has happened."""
    backend = type(caches["default"])
    real, seen = backend.get, []

    def get(self, key, *args, **kwargs):
        if key == creation_state._beat(TASK) and not seen:
            seen.append(key)
            do()
            return None
        return real(self, key, *args, **kwargs)

    monkeypatch.setattr(backend, "get", get)
    return seen


@pytest.mark.parametrize("what", ["it ended", "the cache did not answer"])
def test_one_missed_beat_does_not_fail_a_finished_or_live_creation(api, monkeypatch, what):
    _alive()
    seen = _on_first_read_of_the_beat(
        monkeypatch, (lambda: creation_state.forget(TASK)) if what == "it ended" else (lambda: None)
    )
    assert api["list"]()[0]["status"] == "running"
    assert seen and api["job"]["status"] == "running"


def test_a_first_run_that_begins_making_audits_during_try_again_is_not_doubled(api, monkeypatch):
    """Its beats lapsed but it is alive, and gets past its own check as Try again is pressed."""
    _kill()
    backend = type(caches["default"])
    real = backend.add

    def add(self, key, *args, **kwargs):
        if key == f"audit_creation:retried:{TASK}":
            creation_state.making_audits(TASK)
        return real(self, key, *args, **kwargs)

    monkeypatch.setattr(backend, "add", add)
    assert api["retry"]()[0] == 409
    assert api["sent"] == [] and api["job"]["task_id"] == TASK
    assert not is_audit_creation_cancelled(TASK), "the run that is making them may go on"


def test_try_again_marks_the_first_run_stopped_before_it_looks_whether_it_made_audits(api, monkeypatch):
    _kill()
    backend = type(caches["default"])
    real, marked = backend.get, []

    def get(self, key, *args, **kwargs):
        if key == creation_state._making(TASK):
            marked.append(is_audit_creation_cancelled(TASK))
        return real(self, key, *args, **kwargs)

    monkeypatch.setattr(backend, "get", get)
    assert api["retry"]()[0] == 200
    assert marked[-1] is True


def test_try_again_is_refused_when_the_first_run_cannot_be_told_to_stop(api, monkeypatch):
    _kill()
    backend = type(caches["default"])
    real = backend.set
    monkeypatch.setattr(
        backend, "set", lambda self, key, *a, **k: None if "cancelled" in key else real(self, key, *a, **k)
    )
    assert api["retry"]()[0] == 409
    assert api["sent"] == []


def test_a_retry_that_cannot_be_queued_leaves_the_first_run_unmarked(api, monkeypatch):
    _kill()
    monkeypatch.setattr(tasks.run_audit_creation, "apply_async", MagicMock(side_effect=ConnectionError))
    assert api["retry"]()[0] == 500
    assert not is_audit_creation_cancelled(TASK)


def test_a_creation_stopped_as_it_begins_making_audits_makes_none(monkeypatch):
    """Try again lands between its cancel check and its mark that audits are being made."""
    from connect_labs.audit.tests.test_run_audit_creation_run_checkpoints import _patch_audit_stack

    created = []
    _patch_audit_stack(monkeypatch, created, [])
    monkeypatch.setattr(creation_state, "making_audits", lambda task_id: mark_audit_creation_cancelled(task_id))
    result = tasks.run_audit_creation.apply(
        task_id=TASK,
        kwargs={
            "access_token": "tok",
            "username": "maker",
            "opportunities": [{"id": 7, "name": "A"}],
            "criteria": {
                "audit_type": "date_range",
                "start_date": "2026-06-22",
                "end_date": "2026-06-28",
                "sample_percentage": 100,
                "granularity": "per_flw",
            },
            "visit_ids": [101],
            "flw_visit_ids": {"flwA": [101]},
        },
    ).result
    assert created == [] and result["cancelled"] is True
