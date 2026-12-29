"""A live preview built on a worker and kept until its data changes (preview_build.py).

MBW's Solina report built its live figures in the web request on every open: 342 s with
a warm cache on a one-vCPU web task, kept 120 s. A report with `config.preview_on_worker`
queues the build instead, answers 202 while it runs (the sandbox host polls), and serves
the kept answer until the cached data behind it changes. These pin that, and that a
report without the flag is untouched.
"""

import contextlib
import json
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.core.cache import cache
from django.http import JsonResponse
from django.test import RequestFactory
from django.utils import timezone

from connect_labs.workflow import preview_build, views
from connect_labs.workflow.models import PreviewResult

BUILT = {
    "payload": {"state": {"snapshot": {"meta": {"cases": 3}}}, "opportunity_labels": {}},
    "opportunity_id": 10042,
    "opportunity_ids": [10042],
}
WHOLE = {"cold_cache": False, "partial_cache": False}


@pytest.fixture(autouse=True)
def _clear_cache():
    cache.clear()
    yield
    cache.clear()


def _dao(state, config, snapshot_inputs=None):
    class _DAO:
        opportunity_id = 10042
        program_id = None

        def __init__(self, *a, **k):
            pass

        def get_run(self, run_id, program_hint=None):
            return SimpleNamespace(
                id=run_id,
                definition_id=5,
                opportunity_id=10042,
                is_completed=False,
                snapshot=None,
                data={"definition_id": 5, "state": dict(state)},
            )

        def get_definition(self, definition_id):
            data = {"config": dict(config)}
            if snapshot_inputs is not None:
                data["snapshot_inputs"] = snapshot_inputs
            return SimpleNamespace(id=definition_id, opportunity_id=10042, opportunity_ids=[], data=data)

        def close(self):
            pass

        def complete_run(self, run_id, snapshot, run=None):
            COMPLETED.append((run_id, snapshot))
            return SimpleNamespace(status="completed", completed_at="2026-12-10T00:00:00", snapshot=snapshot)

    return _DAO


COMPLETED = []


class Harness:
    def __init__(self, monkeypatch, config=None, snapshot_inputs=None):
        self.monkeypatch = monkeypatch
        self.builds = 0
        self.state = {}
        self.config = {"preview_on_worker": True} if config is None else config
        self.snapshot_inputs = snapshot_inputs
        self.queued = []
        self.fingerprint = "f1"
        self.build_error = None
        self.cache_report = WHOLE
        monkeypatch.setattr("connect_labs.workflow.snapshot_runtime.build_snapshot_for_run", self._build)
        monkeypatch.setattr("connect_labs.workflow.snapshot_runtime.cache_state", lambda ids: self.cache_report)
        monkeypatch.setattr(views, "_warm_cache_on_read", lambda d: True)
        self.fingerprint_slots = []
        monkeypatch.setattr(preview_build, "data_fingerprint", self._fingerprint)
        monkeypatch.setattr(preview_build, "_fresh_token", lambda uid: None)
        self.feed_stale = False
        self.probe = None
        self.refresh_slots = []
        monkeypatch.setattr(preview_build, "feed_needs_refresh", self._feed_needs_refresh)
        self.sources = {"registry:26480": "r1", "pipeline:26664": "p1"}
        self.sources_error = None
        self.slot_map = {26664: 26664}
        monkeypatch.setattr(preview_build, "_source_versions", self._sources)

    def _feed_needs_refresh(self, ids, slots=None):
        self.refresh_slots.append(slots)
        return self.feed_stale

    def _fingerprint(self, ids, slots=None):
        self.fingerprint_slots.append(slots)
        return self.fingerprint

    def _sources(self, request, definition, slots=None):
        if self.sources_error is not None:
            raise self.sources_error
        if slots is not None:
            slots.update(self.slot_map)
        return dict(self.sources)

    def _build(self, *a, **k):
        self.builds += 1
        if self.build_error is not None:
            raise self.build_error
        return json.loads(json.dumps(BUILT))

    def dao(self):
        return _dao(self.state, self.config, self.snapshot_inputs)

    def get(self, query="", user=7):
        self.monkeypatch.setattr(views, "WorkflowDataAccess", self.dao())
        request = RequestFactory().get("/" + query, headers={"x-labs-sandbox-for": "5"})
        request.user = SimpleNamespace(is_authenticated=True, pk=user)
        request.session = {"labs_oauth": {"access_token": "tok"}}
        with (
            patch("connect_labs.workflow.tasks.build_preview_snapshot") as task,
            patch("connect_labs.workflow.tasks.warm_visit_cache") as warm,
            patch.object(views, "probe_cchq_access", lambda *a, **k: self.probe),
        ):
            task.delay.side_effect = lambda token, **kw: self.queued.append((token, kw))
            self.warm = warm
            return views.preview_snapshot_api.__wrapped__.__wrapped__(request, run_id=1)

    def save(self, user=7):
        """Press "Save this week" (complete_run_api). Returns the response; saves land in COMPLETED."""
        self.monkeypatch.setattr(views, "WorkflowDataAccess", self.dao())
        self.after_save = []
        request = RequestFactory().post("/", headers={"x-labs-sandbox-for": "5"})
        request.user = SimpleNamespace(is_authenticated=True, pk=user)
        request.session = {"labs_oauth": {"access_token": "tok"}}
        with (
            patch("connect_labs.workflow.tasks.build_preview_snapshot") as task,
            patch("connect_labs.workflow.tasks.warm_visit_cache") as warm,
            patch.object(views, "probe_cchq_access", lambda *a, **k: self.probe),
            patch.object(views, "_after_save", lambda da, run, key: self.after_save.append((run.id, key))),
        ):
            task.delay.side_effect = lambda token, **kw: self.queued.append((token, kw))
            self.warm = warm
            return views.complete_run_api.__wrapped__.__wrapped__(request, run_id=1)

    def run_worker(self):
        """Run the newest queued build as the worker would. A fill it queues lands in `self.fills`."""
        token, kwargs = self.queued[-1]
        self.monkeypatch.setattr("connect_labs.workflow.data_access.WorkflowDataAccess", self.dao())
        if not hasattr(self, "fills"):
            self.fills = []
        with patch("connect_labs.workflow.tasks.warm_visit_cache") as warm:
            warm.delay.side_effect = lambda token, **kw: self.fills.append((token, kw))
            return preview_build.build_and_keep(token, **kwargs)

    def run_fill(self, failed=()):
        """Run the newest fill as the worker would: `failed` opportunities left uncached."""
        from connect_labs.workflow import visit_cache

        token, kwargs = self.fills[-1]
        report = {"failed": list(failed), "opportunities": [{"error": "boom"}] if failed else []}
        with (
            patch.object(visit_cache, "ensure_visit_cache", lambda *a, **k: report),
            patch.object(visit_cache, "WorkflowDataAccess", self.dao(), create=True),
            patch("connect_labs.workflow.data_access.WorkflowDataAccess", self.dao()),
            patch("connect_labs.workflow.tasks.build_preview_snapshot") as task,
        ):
            task.delay.side_effect = lambda token, **kw: self.queued.append((token, kw))
            return visit_cache.warm_visit_cache_in_background(token, **kwargs)


@pytest.mark.django_db
def test_the_first_open_queues_the_build_and_builds_nothing_in_the_request(monkeypatch):
    h = Harness(monkeypatch)
    first = h.get()
    assert first.status_code == 202
    assert json.loads(first.content)["status"] == "warming"
    assert h.builds == 0, "the web request must not build"
    assert len(h.queued) == 1
    token, kwargs = h.queued[0]
    assert token == "tok" and kwargs["run_id"] == 1 and kwargs["scope"] == {"opportunity_id": 10042}


@pytest.mark.django_db
def test_polls_during_the_build_queue_nothing_more(monkeypatch):
    h = Harness(monkeypatch)
    h.get()
    assert h.get().status_code == 202
    assert h.get().status_code == 202
    assert len(h.queued) == 1


@pytest.mark.django_db
def test_after_the_worker_builds_every_open_reads_the_kept_answer(monkeypatch):
    h = Harness(monkeypatch)
    h.get()
    report = h.run_worker()
    assert report["status"] == "stored"
    for _ in range(3):
        again = h.get()
        assert again.status_code == 200
        body = json.loads(again.content)
        assert body["snapshot"]["state"]["snapshot"]["meta"]["cases"] == 3
        assert body["cache"] == WHOLE
    assert h.builds == 1
    assert len(h.queued) == 1
    assert PreviewResult.objects.count() == 1


@pytest.mark.django_db
def test_the_answer_is_kept_past_the_old_two_minutes(monkeypatch):
    h = Harness(monkeypatch)
    h.get()
    h.run_worker()
    row = PreviewResult.objects.get()
    assert row.expires_at > timezone.now() + timedelta(hours=preview_build.RESULT_HOURS - 1)


@pytest.mark.django_db
def test_new_data_is_a_new_build_and_the_old_answer_is_dropped(monkeypatch):
    h = Harness(monkeypatch)
    h.get()
    h.run_worker()
    h.fingerprint = "f2"
    stale = h.get()
    assert stale.status_code == 200 and json.loads(stale.content)["stale"] is True
    assert len(h.queued) == 2
    h.run_worker()
    fresh = h.get()
    assert fresh.status_code == 200 and "stale" not in json.loads(fresh.content)
    assert PreviewResult.objects.count() == 1, "this viewer's answer for the old data is removed"


@pytest.mark.django_db
def test_a_state_edit_is_a_new_build(monkeypatch):
    h = Harness(monkeypatch)
    h.get()
    h.run_worker()
    h.state = {"reviewed": True}
    assert h.get().status_code == 202
    assert len(h.queued) == 2


@pytest.mark.django_db
def test_another_viewer_does_not_read_my_answer(monkeypatch):
    h = Harness(monkeypatch)
    h.get(user=7)
    h.run_worker()
    assert h.get(user=8).status_code == 202


@pytest.mark.django_db
def test_refresh_builds_again(monkeypatch):
    h = Harness(monkeypatch)
    h.get()
    h.run_worker()
    assert h.get("?refresh=1").status_code == 202
    assert len(h.queued) == 2


def _fail_a_build(h, error="db went away"):
    h.build_error = RuntimeError(error)
    with pytest.raises(RuntimeError):
        h.run_worker()


@pytest.mark.django_db
def test_a_failed_build_is_kept_and_said_to_every_viewer_without_building_again(monkeypatch):
    """The failure was forgotten by the first page to read it, so the next look, or the same page's
    next poll, started the same doomed build: one report rebuilt for over 20 minutes, 15 Dec 2026."""
    h = Harness(monkeypatch)
    h.get()
    _fail_a_build(h)
    for _ in range(4):
        failed = h.get()
        assert failed.status_code == 502
        body = json.loads(failed.content)
        assert "db went away" in body["error"] and "Try again" in body["error"]
        assert body["retry"] and failed["X-Labs-Preview-Retry"] == body["retry"]
    assert len(h.queued) == 1, "one failing preview, one build"


@pytest.mark.django_db
def test_a_shared_failure_is_one_build_for_all_viewers(monkeypatch):
    h = Harness(monkeypatch, config={"preview_on_worker": True, "preview_shared": True})
    h.get(user=7)
    _fail_a_build(h)
    assert [h.get(user=u).status_code for u in (7, 8, 9)] == [502, 502, 502]
    assert len(h.queued) == 1


@pytest.mark.django_db
def test_try_again_builds_once_however_often_it_is_asked(monkeypatch):
    """`retry` names the failure it spends, so the polls of that retry, and a second viewer pressing
    the same button, do not each start a build when the new one fails too."""
    h = Harness(monkeypatch)
    h.get()
    _fail_a_build(h)
    first = json.loads(h.get().content)["retry"]
    assert h.get(f"?retry={first}").status_code == 202
    assert h.get(f"?retry={first}").status_code == 202
    assert len(h.queued) == 2
    _fail_a_build(h, "still broken")
    again = h.get(f"?retry={first}")
    assert again.status_code == 502 and "still broken" in json.loads(again.content)["error"]
    assert json.loads(again.content)["retry"] != first
    assert h.get("?retry=nonsense").status_code == 502
    assert len(h.queued) == 2


def _forget_the_outcome(h):
    """As `OUTCOME_SECONDS` does: nobody looked for ten minutes."""
    cache.delete(h.queued[-1][1]["build_key"] + ":outcome")


@pytest.mark.django_db
def test_a_failure_nobody_looked_at_in_time_is_still_kept(monkeypatch):
    h = Harness(monkeypatch)
    h.get()
    _fail_a_build(h)
    _forget_the_outcome(h)
    assert h.get().status_code == 502
    assert len(h.queued) == 1


@pytest.mark.django_db
def test_two_looks_at_the_same_moment_start_one_build(monkeypatch):
    """The second look comes in while the first is reading how the build ended."""
    from connect_labs.workflow.cache_warm import WarmSlot

    h = Harness(monkeypatch)
    h.get()
    _fail_a_build(h)
    second = []
    real = WarmSlot.take_outcome

    def take(slot):
        found = real(slot)
        if not second:
            second.append(None)
            second[0] = h.get().status_code
        return found

    monkeypatch.setattr(WarmSlot, "take_outcome", take)
    assert (h.get().status_code, second) == (502, [502])
    assert len(h.queued) == 1
    failure = json.loads(h.get().content)["retry"]
    assert h.get(f"?retry={failure}").status_code == 202
    assert len(h.queued) == 2


@pytest.mark.django_db
def test_two_people_pressing_try_again_at_once_start_one_build(monkeypatch):
    h = Harness(monkeypatch)
    h.get()
    _fail_a_build(h)
    failure = json.loads(h.get().content)["retry"]
    answers = []
    real = preview_build.spend_failure

    def spend(build_key, kept):
        if not answers:
            answers.append(None)
            answers[0] = h.get(f"?retry={failure}").status_code
        return real(build_key, kept)

    monkeypatch.setattr(preview_build, "spend_failure", spend)
    assert (h.get(f"?retry={failure}").status_code, answers) == (202, [202])
    assert len(h.queued) == 2


def _refused(status=401):
    from connect_labs.labs.integrations.connect.api_client import LabsAPIError

    return LabsAPIError("Connect refused", status_code=status)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "how", ["sign-in ended", "wrapped", "pipeline not readable", "run not readable", "not a member"]
)
def test_a_failure_of_one_viewers_access_is_theirs_alone(monkeypatch, how):
    from connect_labs.workflow.snapshot_runtime import SnapshotBuildError

    h = Harness(monkeypatch, config={"preview_on_worker": True, "preview_shared": True})
    h.get(user=7)
    if how == "run not readable":
        real = h.dao
        h.dao = lambda: type("_NoRun", (real(),), {"get_run": lambda self, run_id, program_hint=None: None})
        h.run_worker()
        h.dao = real
    else:
        h.build_error = _refused()
        if how == "wrapped":
            h.build_error = RuntimeError("could not read")
            h.build_error.__cause__ = _refused(403)
        elif how == "pipeline not readable":
            h.build_error = SnapshotBuildError("pipeline_not_readable", "not yours")
            h.build_error.__cause__ = _refused(404)
        elif how == "not a member":
            h.build_error = PermissionError("Not a verified member of that CommCare project.")
        with contextlib.suppress(Exception):
            h.run_worker()
    assert h.get(user=7).status_code == 502
    assert h.get(user=8).status_code == 202, "somebody else's build may work"
    assert h.queued[-1][1]["user_id"] == 8 and len(h.queued) == 2
    h.build_error = None
    h.run_worker()
    assert h.get(user=8).status_code == 200
    assert h.get(user=7).status_code == 200, "and what they built is for everybody"


@pytest.mark.django_db
def test_a_fill_that_lost_one_viewers_sign_in_does_not_tell_another_to_reconnect(monkeypatch):
    from connect_labs.workflow import visit_cache
    from connect_labs.workflow.snapshot_runtime import SnapshotBuildError

    h = Harness(monkeypatch, config={"preview_on_worker": True, "preview_shared": True})
    h.get(user=7)
    h.build_error = SnapshotBuildError("cache_miss", "no cached data")
    h.run_worker()
    monkeypatch.setattr(visit_cache, "_failed_for_want_of_cchq_login", lambda report, had_token: True)
    h.fills[-1][1]["user_id"] = 7
    h.run_fill(failed=[10042])
    assert h.get(user=8).status_code == 202
    assert h.warm.delay.call_args.kwargs["user_id"] == 8


def _pipeline_fails_with(monkeypatch, error):
    """The fill's pipeline run ends in `error`, inside the real `execute_pipeline` and `ensure_visit_cache`."""
    from unittest.mock import MagicMock

    from connect_labs.workflow import visit_cache
    from connect_labs.workflow.data_access import PipelineDataAccess

    pda = PipelineDataAccess.__new__(PipelineDataAccess)
    pda.get_definition = lambda pid: error and SimpleNamespace(schema={"fields": []}, name="visits")
    pda._schema_to_config = lambda schema, pid: None
    pda._analysis_pipeline = lambda *a, **k: SimpleNamespace(
        stream_analysis_ignore_events=MagicMock(side_effect=error)
    )
    slots = (lambda opp, pid: MagicMock(), lambda opp, pid: 1, pda.execute_pipeline)
    monkeypatch.setattr(visit_cache, "_default_slot", lambda *a, **k: slots)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "how, own",
    [
        ("refused", True),
        ("no access", True),
        ("pipeline not found", True),
        ("not in the Drive source's opportunity", True),
        ("project not theirs", True),
        ("server error", False),
        ("a file of the machine", False),
    ],
)
def test_a_pipeline_one_viewer_was_refused_is_not_everybodys_failed_load(monkeypatch, how, own):
    from connect_labs.labs.analysis.backends.sql.gdrive_fetcher import GDriveSourceError
    from connect_labs.workflow import visit_cache
    from connect_labs.workflow.snapshot_runtime import SnapshotBuildError

    error = RuntimeError("Analysis pipeline failed: Connect said no")
    error.__cause__ = {
        "refused": _refused(401),
        "no access": _refused(403),
        "server error": _refused(500),
        "project not theirs": PermissionError("This sign-in can read CommCare projects only."),
        "a file of the machine": PermissionError(13, "Permission denied"),
        "not in the Drive source's opportunity": GDriveSourceError("you are not a member", refused_viewer=True),
    }.get(how)
    h = Harness(monkeypatch, config={"preview_on_worker": True, "preview_shared": True})
    h.get(user=7)
    h.build_error = SnapshotBuildError("cache_miss", "no cached data")
    h.run_worker()
    _pipeline_fails_with(monkeypatch, None if how == "pipeline not found" else error)
    monkeypatch.setattr(visit_cache, "workflow_pipeline_ids", lambda definition: [11])
    monkeypatch.setattr("connect_labs.workflow.data_access.WorkflowDataAccess", h.dao())
    token, kwargs = h.fills[-1]
    visit_cache.warm_visit_cache_in_background(token, **{**kwargs, "user_id": 7})
    assert h.get(user=7).status_code == 502
    assert h.get(user=8).status_code == (202 if own else 502)


@pytest.mark.django_db
@pytest.mark.parametrize("wrapped", [False, True])
def test_a_build_past_its_time_limit_says_so_in_plain_words(monkeypatch, wrapped):
    from celery.exceptions import SoftTimeLimitExceeded

    from connect_labs.workflow.snapshot_runtime import SnapshotBuildError

    h = Harness(monkeypatch)
    h.get()
    h.build_error = SoftTimeLimitExceeded()
    if wrapped:
        h.build_error = SnapshotBuildError("builder_failed", "the builder failed: SoftTimeLimitExceeded()")
        h.build_error.__cause__ = SoftTimeLimitExceeded()
    with contextlib.suppress(SoftTimeLimitExceeded):
        h.run_worker()
    outcome = cache.get(h.queued[-1][1]["build_key"] + ":outcome")
    answer = json.loads(h.get().content)["error"]
    assert "took longer than Labs allows" in answer
    assert "SoftTimeLimit" not in answer + outcome["error"]


@pytest.mark.django_db
def test_a_failed_fill_nobody_looked_at_in_time_is_still_kept(monkeypatch):
    from connect_labs.workflow.snapshot_runtime import SnapshotBuildError

    h = Harness(monkeypatch)
    h.get()
    h.build_error = SnapshotBuildError("cache_miss", "no cached data")
    h.run_worker()
    h.run_fill(failed=[10042])
    _forget_the_outcome(h)
    cache.delete("visit_cache:warm:5:all:outcome")
    answer = h.get()
    assert answer.status_code == 502
    assert len(h.queued) == 1 and len(h.fills) == 1
    assert h.get(f"?retry={json.loads(answer.content)['retry']}").status_code == 202
    assert len(h.queued) == 2


@pytest.mark.django_db
def test_a_failed_catch_up_of_a_kept_answer_is_not_a_failed_build(monkeypatch):
    """A feed refresh behind a kept answer: nothing was waiting on it, so new data still builds."""
    h = Harness(monkeypatch)
    h.get()
    h.run_worker()
    h.feed_stale = True
    h.get()
    h.fills = [("tok", h.warm.delay.call_args.kwargs)]
    h.fingerprint = "f2"
    h.run_fill(failed=[10042])
    h.feed_stale = False
    assert json.loads(h.get().content)["refreshing"] is True
    assert len(h.queued) == 2


def _killed(h):
    """The worker dies in the middle of the newest build: its claim lapses, and nothing is said."""
    from connect_labs.workflow.cache_warm import WarmSlot

    _, kwargs = h.queued[-1]
    slot = WarmSlot(kwargs["build_key"], token=kwargs["claim"])
    cache.set(slot.live_key, {"token": slot.token, "running": True}, 600)
    cache.delete(slot.key)


@pytest.mark.django_db
def test_a_build_killed_each_time_offers_try_again_which_builds_once(monkeypatch):
    h = Harness(monkeypatch)
    h.get()
    while len(h.queued) < 3:
        _killed(h)
        assert h.get().status_code == 202
    _killed(h)
    answers = [h.get() for _ in range(3)]
    assert [a.status_code for a in answers] == [502] * 3
    body = json.loads(answers[0].content)
    assert "ran out of memory" in body["error"] and "Try again" in body["error"]
    assert {json.loads(a.content)["retry"] for a in answers} == {body["retry"]}
    assert len(h.queued) == 3
    assert h.get(f"?retry={body['retry']}").status_code == 202
    assert len(h.queued) == 4
    _killed(h)
    assert h.get().status_code == 502, "one press, one build"
    assert len(h.queued) == 4


@pytest.mark.django_db
def test_a_build_a_deploy_stopped_is_built_again_without_asking(monkeypatch):
    h = Harness(monkeypatch)
    h.get()
    h.build_error = SystemExit(-241)
    with pytest.raises(SystemExit):
        h.run_worker()
    assert h.get().status_code == 202
    assert len(h.queued) == 2


@pytest.mark.django_db
def test_save_after_a_failed_build_starts_a_new_one(monkeypatch):
    COMPLETED.clear()
    h = Harness(monkeypatch)
    h.get()
    _fail_a_build(h)
    assert h.get().status_code == 502
    answer = h.save()
    assert answer.status_code == 409
    said = json.loads(answer.content)["error"]
    assert "db went away" in said and "built again now" in said and "press Try again" not in said
    assert len(h.queued) == 2
    assert "still updating" in json.loads(h.save().content)["error"] and len(h.queued) == 2
    h.build_error = None
    h.run_worker()
    assert h.save().status_code == 200 and len(COMPLETED) == 1


@pytest.mark.django_db
def test_a_refresh_hears_how_its_own_build_ended(monkeypatch):
    h = Harness(monkeypatch)
    h.get("?refresh=1")
    _fail_a_build(h)
    assert h.get("?refresh=1").status_code == 502
    assert len(h.queued) == 1


@pytest.mark.django_db
def test_a_kept_failure_does_not_hold_back_new_data_or_a_changed_run(monkeypatch):
    h = Harness(monkeypatch)
    h.get()
    _fail_a_build(h)
    assert h.get().status_code == 502
    h.fingerprint = "f2"
    assert h.get().status_code == 202, "new data builds at once"
    _fail_a_build(h)
    assert h.get().status_code == 502
    h.state = {"reviewed": True}
    assert h.get().status_code == 202, "so does a changed run"
    assert len(h.queued) == 3


@pytest.mark.django_db
def test_a_refresh_builds_past_a_kept_failure(monkeypatch):
    h = Harness(monkeypatch)
    h.get()
    _fail_a_build(h)
    assert h.get().status_code == 502
    assert h.get("?refresh=1").status_code == 202
    assert len(h.queued) == 2


@pytest.mark.django_db
def test_a_build_that_could_not_be_queued_is_not_kept_as_a_failure(monkeypatch):
    """No build ran, so there is nothing to spare: the next look tries the queue again."""
    from connect_labs.workflow.cache_warm import WarmSlot

    h = Harness(monkeypatch)
    h.get()
    _, kwargs = h.queued[-1]
    WarmSlot(kwargs["build_key"], token=kwargs["claim"]).finish("the background fill could not be queued: x")
    assert h.get().status_code == 502
    assert h.get().status_code == 202


@pytest.mark.django_db
def test_a_failed_fill_is_kept_too(monkeypatch):
    from connect_labs.workflow.snapshot_runtime import SnapshotBuildError

    h = Harness(monkeypatch)
    h.get()
    h.build_error = SnapshotBuildError("cache_miss", "no cached data")
    h.run_worker()
    h.run_fill(failed=[10042])
    answers = [h.get() for _ in range(3)]
    assert [a.status_code for a in answers] == [502] * 3
    assert json.loads(answers[-1].content)["code"] == "warm_failed"
    assert len(h.queued) == 1 and len(h.fills) == 1 and not h.warm.delay.called


@pytest.mark.django_db
@pytest.mark.parametrize("code", ["cold_cache", "partial_cache"])
def test_a_cache_still_incomplete_after_its_fill_is_a_failure_not_another_round(monkeypatch, code):
    h = Harness(monkeypatch)
    h.cache_report = {
        "cold_cache": code == "cold_cache",
        "partial_cache": code == "partial_cache",
        "cold_cache_hint": "2 of 3 opportunities have no visits",
    }
    h.get()
    h.run_worker()
    h.run_fill()
    h.run_worker()
    for _ in range(3):
        answer = h.get()
        assert answer.status_code == 502 and "no visits" in json.loads(answer.content)["error"]
    assert h.builds == 2 and len(h.fills) == 1


@pytest.mark.django_db
def test_a_build_over_a_missing_cache_fills_it(monkeypatch):
    from connect_labs.workflow.snapshot_runtime import SnapshotBuildError

    h = Harness(monkeypatch)
    h.get()
    h.build_error = SnapshotBuildError("cache_miss", "no cached data")
    h.run_worker()
    answer = h.get()
    assert answer.status_code == 202
    assert len(h.fills) == 1, "the fill is queued, by the worker itself now"
    assert not h.warm.delay.called, "the poll finds it under way and queues no second one"


@pytest.mark.django_db
def test_a_cold_answer_is_not_kept(monkeypatch):
    h = Harness(monkeypatch)
    h.get()
    h.cache_report = {"cold_cache": True, "partial_cache": False, "cold_cache_hint": "cold"}
    h.run_worker()
    assert PreviewResult.objects.count() == 0


@pytest.mark.django_db
def test_opportunity_names_the_worker_cannot_read_are_carried_from_the_request(monkeypatch):
    h = Harness(monkeypatch)
    monkeypatch.setattr(
        "connect_labs.workflow.snapshot_builders.opportunity_labels",
        lambda ids, request=None, declared=None: {"10042": "MBW"},
    )
    h.get()
    h.run_worker()
    body = json.loads(h.get().content)
    assert body["snapshot"]["opportunity_labels"] == {"10042": "MBW"}


def test_without_the_flag_nothing_changes(monkeypatch):
    h = Harness(monkeypatch, config={})
    answer = h.get()
    assert answer.status_code == 200
    assert h.builds == 1 and h.queued == []


def test_a_report_with_supply_keeps_building_in_the_request(monkeypatch):
    h = Harness(monkeypatch, snapshot_inputs={"supply": ["stock"]})
    assert h.get().status_code == 200
    assert h.builds == 1 and h.queued == []


@pytest.mark.django_db
def test_the_fingerprint_follows_writes_and_expiry():
    from connect_labs.labs.analysis.backends.sql.models import RawVisitCache

    real = preview_build.data_fingerprint
    now = timezone.now()

    def row(visit_id, changed, expires):
        return RawVisitCache.objects.create(
            opportunity_id=765,
            pipeline_id=-1,
            visit_count=2,
            expires_at=expires,
            visit_id=visit_id,
            username="u",
            changed_at=changed,
        )

    a = row("1", now, now + timedelta(hours=1))
    row("2", now, now + timedelta(hours=1))
    first = real([765])
    assert real([765]) == first
    preview_build.forget_fingerprint([765])
    assert real([765]) == first, "the same data is the same fingerprint"

    a.changed_at = now + timedelta(seconds=5)
    a.save()
    preview_build.forget_fingerprint([765])
    changed = real([765])
    assert changed != first, "a row written again is new data"

    RawVisitCache.objects.update(expires_at=now - timedelta(seconds=1))
    preview_build.forget_fingerprint([765])
    assert real([765]) not in (first, changed), "expired data is not the data a kept answer was built from"


@pytest.mark.django_db
def test_new_data_shows_the_older_answer_at_once_while_the_new_one_builds(monkeypatch):
    h = Harness(monkeypatch)
    h.get()
    h.run_worker()
    h.fingerprint = "f2"
    for _ in range(2):
        answer = json.loads(h.get().content)
        assert answer["stale"] is True and answer["refreshing"] is True
        assert answer["snapshot"]["state"]["snapshot"]["meta"]["cases"] == 3
    assert len(h.queued) == 2, "one rebuild, however many opens"
    assert h.builds == 1


@pytest.mark.django_db
def test_a_failed_refresh_keeps_showing_the_older_answer_and_says_so(monkeypatch):
    h = Harness(monkeypatch)
    h.get()
    h.run_worker()
    h.fingerprint = "f2"
    h.get()
    h.build_error = RuntimeError("db went away")
    with pytest.raises(RuntimeError):
        h.run_worker()
    answer = h.get()
    assert answer.status_code == 200
    body = json.loads(answer.content)
    assert body["stale"] is True and "db went away" in body["refresh_error"]
    again = json.loads(h.get().content)
    assert again["stale"] is True and again["retry"] == body["retry"], "still said, and not built again"
    assert len(h.queued) == 2


@pytest.mark.django_db
def test_an_old_feed_is_refreshed_behind_the_kept_answer(monkeypatch):
    h = Harness(monkeypatch)
    h.get()
    h.run_worker()
    h.feed_stale = True
    answer = h.get()
    assert answer.status_code == 200
    assert json.loads(answer.content)["refreshing"] is True
    assert h.warm.delay.called, "the fill (which catches the feed up) is queued in the background"


@pytest.mark.django_db
def test_polls_during_a_fill_never_take_the_fingerprint(monkeypatch):
    """Live, 9 Dec 2026: the fingerprint reads every cached row of the opportunity, the rows the
    fill is writing. Taken on every poll of a filling preview it ran 24-110 s and paged."""
    from connect_labs.workflow.snapshot_runtime import SnapshotBuildError

    h = Harness(monkeypatch)
    h.get()
    h.build_error = SnapshotBuildError("cache_miss", "no cached data")
    h.run_worker()
    assert h.fills, "the fill is under way (queued by the worker)"
    assert h.get().status_code == 202
    taken = len(h.fingerprint_slots)
    for _ in range(3):
        poll = h.get()
        assert poll.status_code == 202
        assert json.loads(poll.content)["status"] == "warming"
    assert len(h.fingerprint_slots) == taken, "no poll during the fill reads the cache for a fingerprint"


@pytest.mark.django_db
def test_polls_during_a_feed_refresh_show_the_kept_answer_without_a_fingerprint(monkeypatch):
    h = Harness(monkeypatch)
    h.get()
    h.run_worker()
    h.feed_stale = True
    assert json.loads(h.get().content)["refreshing"] is True
    taken = len(h.fingerprint_slots)
    answer = h.get()
    assert answer.status_code == 200
    body = json.loads(answer.content)
    assert body["refreshing"] is True and body["stale"] is True
    assert body["snapshot"]["state"]["snapshot"]["meta"]["cases"] == 3
    assert len(h.fingerprint_slots) == taken


@pytest.mark.django_db
def test_a_refresh_that_was_refused_is_not_said_to_be_running(monkeypatch):
    """A viewer with no CommCare HQ login: the fill is refused (409), so nothing is refreshing."""
    h = Harness(monkeypatch)
    h.get()
    h.run_worker()
    h.feed_stale = True
    h.probe = SimpleNamespace(details={"cchq_auth_required": True, "domain": "d"}, error="no login", status=409)
    answer = h.get()
    assert answer.status_code == 200
    assert "refreshing" not in json.loads(answer.content)
    assert not h.warm.delay.called


@pytest.mark.django_db
def test_a_fresh_feed_is_not_refreshed(monkeypatch):
    h = Harness(monkeypatch)
    h.get()
    h.run_worker()
    answer = h.get()
    assert "refreshing" not in json.loads(answer.content)
    assert not h.warm.delay.called


@pytest.mark.django_db
def test_feed_needs_refresh_reads_when_the_feed_was_last_caught_up():
    from datetime import timedelta

    from connect_labs.labs.analysis.backends.sql.models import RawSlotState
    from connect_labs.labs.analysis.config import CONNECT_FEED_RAW_SLOT

    real = preview_build.feed_needs_refresh
    assert real([765]) is False, "no feed slot: the shared slot refreshes by its expiry"
    state = RawSlotState.objects.create(opportunity_id=765, slot_id=CONNECT_FEED_RAW_SLOT)
    assert real([765]) is False
    RawSlotState.objects.filter(pk=state.pk).update(
        updated_at=timezone.now() - timedelta(minutes=preview_build.FRESH_MINUTES + 1)
    )
    assert real([765]) is True


@pytest.mark.django_db
def test_the_answer_is_kept_under_the_data_the_build_read_not_the_data_when_asked(monkeypatch):
    """Live, 4 Dec: a fill finished between the reader's ask and the build, the reader's remembered
    fingerprint was the pre-fill one, and the kept answer was never found: a second build ran."""
    h = Harness(monkeypatch)
    h.get()  # asked while the data was f1
    h.fingerprint = "f2"  # the fill finished before the worker started
    h.run_worker()
    answer = h.get()
    assert answer.status_code == 200 and "stale" not in json.loads(answer.content)
    assert len(h.queued) == 1, "no second build"


@pytest.mark.django_db
def test_a_definition_edit_is_not_served_the_old_answer_as_current(monkeypatch):
    # Live, 4 Dec 2026: re-pointing a copy's `visits` pipeline kept serving the answer built from the old one.
    h = Harness(monkeypatch)
    h.get()
    h.run_worker()
    h.config = {**h.config, "pipeline_swapped": True}  # any edit to the definition record
    answer = json.loads(h.get().content)
    assert answer["stale"] is True and answer["refreshing"] is True, "the old figures, said to be old"
    assert len(h.queued) == 2, "and a build for the edited definition"
    h.run_worker()
    assert "stale" not in json.loads(h.get().content)


@pytest.mark.django_db
def test_a_registry_or_pipeline_edit_reaches_the_answer_within_a_minute(monkeypatch):
    h = Harness(monkeypatch)
    h.get()
    h.run_worker()
    h.sources = {**h.sources, "registry:26480": "r2"}
    assert "stale" not in json.loads(h.get().content), "remembered for DEFINITION_SECONDS"
    cache.delete_many([k for k in [f"preview_definition_slots:5:{preview_build._digest({'config': h.config})}"]])
    answer = json.loads(h.get().content)
    assert answer["stale"] is True
    assert len(h.queued) == 2


@pytest.mark.django_db
def test_an_unreadable_registry_falls_back_to_the_definition_and_the_page_still_answers(monkeypatch):
    h = Harness(monkeypatch)
    h.sources_error = RuntimeError("labs api down")
    h.get()
    h.run_worker()
    again = h.get()
    assert again.status_code == 200 and "stale" not in json.loads(again.content)


# -- shared answers (config.preview_shared) ----------------------------------------------------------------


class SharedHarness(Harness):
    """Two viewers of one report. The build reads workers with the builder's token; each reader's own
    list is what `get_workers` returns for the reader whose request it is."""

    def __init__(self, monkeypatch, **kw):
        super().__init__(monkeypatch, config={"preview_on_worker": True, "preview_shared": True}, **kw)
        self.workers_by_user = {7: [{"username": "seen-by-7"}], 8: [{"username": "seen-by-8"}]}
        self.reader = None
        monkeypatch.setattr(
            "connect_labs.workflow.snapshot_builders.opportunity_labels",
            lambda ids, request=None, declared=None: {"10042": f"Opp as user {request.user.pk}"},
        )

    def _build(self, *a, **k):
        built = super()._build(*a, **k)
        built["payload"]["workers"] = [{"username": "builder-only"}]
        return built

    def dao(self):
        base = super().dao()
        harness = self

        class _DAO(base):
            def get_workers(self, oid):
                seen = harness.workers_by_user.get(harness.reader, [])
                if isinstance(seen, Exception):
                    raise seen
                return list(seen)

        return _DAO

    def get(self, query="", user=7):
        self.reader = user
        return super().get(query, user=user)


@pytest.mark.django_db
def test_a_shared_answer_is_built_once_for_every_viewer(monkeypatch):
    h = SharedHarness(monkeypatch)
    assert h.get(user=7).status_code == 202
    h.run_worker()
    first = h.get(user=7)
    second = h.get(user=8)
    assert first.status_code == 200 and second.status_code == 200
    assert h.builds == 1, "the second viewer must not build again"
    assert len(h.queued) == 1
    row = PreviewResult.objects.get()
    assert row.user_id is None and row.key.startswith("snapshot_preview:shared:o10042:1:")


@pytest.mark.django_db
def test_each_reader_sees_their_own_workers_and_names_never_the_builders(monkeypatch):
    h = SharedHarness(monkeypatch)
    h.get(user=7)
    h.run_worker()
    stored = preview_build.load(PreviewResult.objects.get().key)
    assert stored["snapshot"]["workers"] == [], "the builder's worker list is not kept"
    body = json.loads(h.get(user=8).content)
    assert body["snapshot"]["workers"] == [{"username": "seen-by-8", "opportunity_id": 10042}]
    assert body["snapshot"]["opportunity_labels"] == {"10042": "Opp as user 8"}
    mine = json.loads(h.get(user=7).content)
    assert mine["snapshot"]["workers"] == [{"username": "seen-by-7", "opportunity_id": 10042}]


@pytest.mark.django_db
def test_a_reader_who_cannot_list_workers_sees_none(monkeypatch):
    h = SharedHarness(monkeypatch)
    h.get(user=7)
    h.run_worker()
    h.workers_by_user[8] = RuntimeError("403 from the export")
    body = json.loads(h.get(user=8).content)
    assert body["snapshot"]["workers"] == []


@pytest.mark.django_db
def test_new_data_shows_the_shared_answer_stale_to_another_viewer_while_one_rebuild_runs(monkeypatch):
    h = SharedHarness(monkeypatch)
    h.get(user=7)
    h.run_worker()
    h.fingerprint = "f2"
    body = json.loads(h.get(user=8).content)
    assert body.get("stale") and body.get("refreshing")
    assert body["snapshot"]["workers"] == [{"username": "seen-by-8", "opportunity_id": 10042}]
    assert len(h.queued) == 2
    h.get(user=7)
    assert len(h.queued) == 2, "the rebuild is shared too"
    h.run_worker()
    assert PreviewResult.objects.count() == 1, "the older shared answer is replaced"


@pytest.mark.django_db
def test_a_reader_whose_stamp_is_incomplete_keeps_their_own_answer(monkeypatch):
    h = SharedHarness(monkeypatch)
    h.get(user=7)
    h.run_worker()
    h.sources_error = RuntimeError("cannot read the registry")
    cache.clear()
    assert h.get(user=8).status_code == 202, "not served the shared answer under another stamp"
    _, kwargs = h.queued[-1]
    assert "shared_prefix" not in kwargs and kwargs["build_key"].startswith("snapshot_preview:8:")


@pytest.mark.django_db
def test_a_source_this_reader_cannot_see_is_not_remembered_for_everyone(monkeypatch):
    h = SharedHarness(monkeypatch)
    h.sources = {"registry:26480": None}
    cannot = SimpleNamespace(user=SimpleNamespace(pk=8))
    stamp, complete = preview_build.stamp_and_whether_complete(cannot, SimpleNamespace(id=5, data={"a": 1}))
    assert complete is False
    h.sources = {"registry:26480": "r1"}
    can = SimpleNamespace(user=SimpleNamespace(pk=7))
    again, complete = preview_build.stamp_and_whether_complete(can, SimpleNamespace(id=5, data={"a": 1}))
    assert complete is True and again != stamp


@pytest.mark.django_db
def test_without_the_flag_answers_stay_per_viewer(monkeypatch):
    h = Harness(monkeypatch)
    h.get(user=7)
    h.run_worker()
    assert h.get(user=8).status_code == 202
    assert PreviewResult.objects.get().user_id == 7


@pytest.mark.django_db
def test_shared_answers_need_the_worker_path():
    definition = SimpleNamespace(id=5, data={"config": {"preview_shared": True}})
    assert preview_build.shared(definition) is False
    definition.data["config"]["preview_on_worker"] = True
    assert preview_build.shared(definition) is True
    definition.data["snapshot_inputs"] = {"supply": ["stock"]}
    assert preview_build.shared(definition) is False


@pytest.mark.django_db
def test_storing_a_shared_answer_keeps_other_scopes_and_viewers():
    def keep(key, user=None, prefix=None):
        preview_build.store(key, run_id=1, user_id=user, body={"k": key}, shared_prefix=prefix)

    keep("snapshot_preview:7:1:result:a", user=7)
    keep("snapshot_preview:shared:p60:1:result:x", prefix="snapshot_preview:shared:p60:1:result:")
    keep("snapshot_preview:shared:o10042:1:result:old", prefix="snapshot_preview:shared:o10042:1:result:")
    keep("snapshot_preview:shared:o10042:1:result:new", prefix="snapshot_preview:shared:o10042:1:result:")
    assert sorted(PreviewResult.objects.values_list("key", flat=True)) == [
        "snapshot_preview:7:1:result:a",
        "snapshot_preview:shared:o10042:1:result:new",
        "snapshot_preview:shared:p60:1:result:x",
    ]


@pytest.mark.django_db
def test_a_report_without_a_worker_list_asks_connect_for_none(monkeypatch):
    monkeypatch.setattr(SharedHarness, "_build", Harness._build)  # the semantic reports' empty list
    h = SharedHarness(monkeypatch)
    calls = []
    h.workers_by_user = {7: calls, 8: calls}
    original = h.dao

    def counting():
        base = original()

        class _DAO(base):
            def get_workers(self, oid):
                calls.append(oid)
                return []

        return _DAO

    h.dao = counting
    h.get(user=7)
    h.run_worker()
    body = json.loads(h.get(user=8).content)
    assert calls == [] and "reader_workers" not in body
    assert body["snapshot"]["opportunity_labels"] == {"10042": "Opp as user 8"}


@pytest.mark.django_db
def test_a_new_run_state_replaces_the_shared_answer_for_the_old_one(monkeypatch):
    h = SharedHarness(monkeypatch)
    h.get(user=7)
    h.run_worker()
    h.state["reviewed"] = ["w1"]
    assert h.get(user=8).status_code == 202
    h.run_worker()
    assert PreviewResult.objects.count() == 1


@pytest.mark.django_db
def test_an_incomplete_stamp_is_remembered_for_that_reader_only(monkeypatch):
    h = SharedHarness(monkeypatch)
    reads = []
    h.sources = {"registry:26480": None}
    monkeypatch.setattr(preview_build, "_source_versions", lambda r, d, slots=None: reads.append(1) or dict(h.sources))
    definition = SimpleNamespace(id=5, data={"a": 1})
    reader = SimpleNamespace(user=SimpleNamespace(pk=8))
    preview_build.stamp_and_whether_complete(reader, definition)
    preview_build.stamp_and_whether_complete(reader, definition)
    assert len(reads) == 1, "remembered for this reader"
    h.sources = {"registry:26480": "r1"}
    _, complete = preview_build.stamp_and_whether_complete(SimpleNamespace(user=SimpleNamespace(pk=7)), definition)
    assert complete is True


# --- The fingerprint covers the raw slots this report reads, not every slot of its opportunity ---

SEMANTIC = {"builder": "semantic_snapshot"}


def _raw(opp, slot, visit_id, changed, expires, count=1):
    from connect_labs.labs.analysis.backends.sql.models import RawVisitCache

    return RawVisitCache.objects.create(
        opportunity_id=opp,
        pipeline_id=slot,
        visit_count=count,
        expires_at=expires,
        visit_id=visit_id,
        username="u",
        changed_at=changed,
    )


@pytest.mark.django_db
def test_a_write_to_a_slot_this_report_does_not_read_leaves_its_fingerprint():
    real = preview_build.data_fingerprint
    now = timezone.now()
    later = now + timedelta(hours=1)
    mine = _raw(765, 26665, "1", now, later)
    _raw(765, -1, "2", now, later)
    first = real([765], [26665])
    other = _raw(765, 99999, "3", now, later)
    preview_build.forget_fingerprint([765], [26665])
    assert real([765], [26665]) == first, "another report's slot on the same opportunity is not this report's data"
    preview_build.forget_fingerprint([765])
    whole = real([765])
    other.changed_at = now + timedelta(seconds=5)
    other.save()
    preview_build.forget_fingerprint([765])
    assert real([765]) != whole, "without slots, every slot still counts (the old behaviour)"

    mine.changed_at = now + timedelta(seconds=9)
    mine.save()
    preview_build.forget_fingerprint([765], [26665])
    moved = real([765], [26665])
    assert moved != first, "a write to a slot this report reads is new data"

    mine.expires_at = now - timedelta(seconds=1)
    mine.save()
    preview_build.forget_fingerprint([765], [26665])
    assert real([765], [26665]) not in (first, moved), "an expired slot this report reads drops out"


@pytest.mark.django_db
def test_each_read_slot_counts_and_the_slot_list_is_part_of_the_fingerprint():
    real = preview_build.data_fingerprint
    now = timezone.now()
    later = now + timedelta(hours=1)
    rows = {slot: _raw(765, slot, str(slot), now, later) for slot in (-1, 26665, 26666)}
    base = real([765], [-1, 26665, 26666])
    assert real([765], [26666, 26665, -1]) == base, "the order of the slots does not matter"
    assert real([765], [-1, 26665]) != base, "a different set of slots is a different fingerprint"
    for slot, row in rows.items():
        row.changed_at = row.changed_at + timedelta(seconds=3)
        row.save()
        preview_build.forget_fingerprint([765], [-1, 26665, 26666])
        now_fp = real([765], [-1, 26665, 26666])
        assert now_fp != base, f"a write to slot {slot} moves it"
        base = now_fp


@pytest.mark.django_db
def test_the_memo_of_one_slot_list_is_not_another_reports():
    real = preview_build.data_fingerprint
    now = timezone.now()
    _raw(765, 1, "1", now, now + timedelta(hours=1))
    _raw(765, 2, "2", now, now + timedelta(hours=1))
    one, two = real([765], [1]), real([765], [2])
    assert one != two
    assert real([765], [1]) == one and real([765], [2]) == two


def test_a_pipeline_maps_to_the_raw_slot_its_rows_sit_in():
    from connect_labs.labs.analysis.config import CONNECT_FEED_RAW_SLOT, USER_VISITS_RAW_SLOT

    def record(kind, **extra):
        return {"schema": {"data_source": {"type": kind, **extra}}}

    assert preview_build._slot_of(31119, record("connect_visits_feed")) == CONNECT_FEED_RAW_SLOT
    assert preview_build._slot_of(26664, record("connect_csv")) == USER_VISITS_RAW_SLOT
    for kind in ("cchq_forms", "cchq_cases", "connect_export", "labs_audits", "ocs_sessions"):
        assert preview_build._slot_of(26665, record(kind)) == 26665, kind
    assert (
        preview_build._slot_of(1, record("gdrive", folder_id="x")) is None
    ), "a Drive source sits under another scope"
    assert preview_build._slot_of(1, record("hq_store", project_id=3)) is None, "a project's rows sit under its scope"
    assert preview_build._slot_of(1, record("something_new")) is None, "an unknown source is whole-opportunity"
    assert preview_build._slot_of(1, {}) is None and preview_build._slot_of(1, None) is None


@pytest.mark.django_db
def test_slots_are_given_only_for_a_report_whose_reads_all_go_through_its_sources(monkeypatch):
    h = Harness(monkeypatch)
    h.slot_map = {26664: -1, 26665: 26665}
    reader = SimpleNamespace(user=SimpleNamespace(pk=7))
    semantic = SimpleNamespace(id=5, data={"snapshot_inputs": SEMANTIC})
    stamp, slots, complete = preview_build.stamp_slots_and_whether_complete(reader, semantic)
    assert slots == [-1, 26665] and complete is True
    assert preview_build.stamp_and_whether_complete(reader, semantic) == (stamp, True), "the stamp is unchanged"
    cache.clear()
    hook = SimpleNamespace(id=6, data={"config": {}})
    assert preview_build.stamp_slots_and_whether_complete(reader, hook)[1] is None, "a template hook may read anything"
    cache.clear()
    h.slot_map = {26664: -1, 26665: None}
    assert preview_build.stamp_slots_and_whether_complete(reader, semantic)[1] is None, "one unsure source: whole opp"
    cache.clear()
    h.slot_map = {}
    assert preview_build.stamp_slots_and_whether_complete(reader, semantic)[1] is None, "no sources: whole opp"


@pytest.mark.django_db
def test_a_reports_own_feed_slots_are_known_whatever_its_builder(monkeypatch):
    # The fingerprint stays whole-opportunity for a builder that may read anything, but the freshness of
    # the feeds among its own pipelines is still checked (a CommCare feed never expires on its own).
    h = Harness(monkeypatch)
    h.slot_map = {26664: -1, 26665: 26665, 9: None}
    reader = SimpleNamespace(user=SimpleNamespace(pk=7))
    hook = SimpleNamespace(id=6, data={"config": {}})
    stamp, slots, feeds, complete = preview_build.stamp_sources(reader, hook)
    assert slots is None and feeds == [-1, 26665] and complete is True
    assert preview_build.stamp_sources(reader, hook)[2] == [-1, 26665], "remembered with the stamp"
    assert preview_build.stamp_slots_and_whether_complete(reader, hook) == (stamp, None, True)


@pytest.mark.django_db
def test_the_view_checks_the_reports_own_feed_slots_for_a_hook_report(monkeypatch):
    h = Harness(monkeypatch)
    h.slot_map = {26664: 26664}
    h.get()
    h.run_worker()
    h.feed_stale = True
    assert json.loads(h.get().content)["refreshing"] is True
    assert h.refresh_slots[-1] == [26664], "a report whose builder is not slot-scoped still checks its own feeds"


@pytest.mark.django_db
def test_an_incomplete_stamp_never_narrows_the_fingerprint(monkeypatch):
    h = Harness(monkeypatch)
    h.slot_map = {26664: -1}
    h.sources = {"registry:26480": None, "pipeline:26664": "p1"}
    reader = SimpleNamespace(user=SimpleNamespace(pk=8))
    semantic = SimpleNamespace(id=5, data={"snapshot_inputs": SEMANTIC})
    _, slots, complete = preview_build.stamp_slots_and_whether_complete(reader, semantic)
    assert complete is False and slots is None
    _, slots, complete = preview_build.stamp_slots_and_whether_complete(reader, semantic)
    assert complete is False and slots is None, "remembered for that reader, still whole opp"


@pytest.mark.django_db
def test_the_slots_memo_never_shares_a_key_with_the_plain_stamp_memo(monkeypatch):
    """A process still on the code before slots (rolling deploy) reads `preview_definition:` as a stamp."""
    Harness(monkeypatch)
    definition = SimpleNamespace(id=5, data={"snapshot_inputs": SEMANTIC})
    old_key = f"preview_definition:5:{preview_build._digest(definition.data)}"
    cache.set(old_key, "oldstamp", 60)
    stamp, _slots, _ = preview_build.stamp_slots_and_whether_complete(None, definition)
    assert stamp != "oldstamp", "the old key's value is not read as this memo"
    assert cache.get(old_key) == "oldstamp", "and this memo never writes a dict where old code reads a stamp"


@pytest.mark.django_db
def test_the_reader_and_the_worker_take_the_fingerprint_over_the_same_slots(monkeypatch):
    h = Harness(monkeypatch, snapshot_inputs=SEMANTIC)
    h.slot_map = {26664: -1}
    assert h.get().status_code == 202
    _, kwargs = h.queued[-1]
    assert kwargs["slots"] == [-1], "the worker is told the reader's slots"
    h.run_worker()
    assert h.fingerprint_slots and all(s == [-1] for s in h.fingerprint_slots)
    assert h.get().status_code == 200, "the worker kept its answer under the reader's key"


@pytest.mark.django_db
def test_a_report_with_a_template_hook_keeps_the_whole_opportunity_fingerprint(monkeypatch):
    h = Harness(monkeypatch)
    h.slot_map = {26664: -1}
    h.get()
    _, kwargs = h.queued[-1]
    assert "slots" not in kwargs
    h.run_worker()
    assert all(s is None for s in h.fingerprint_slots)
    assert h.get().status_code == 200


@pytest.mark.django_db
def test_another_reports_write_on_the_same_opportunity_keeps_the_kept_answer_live(monkeypatch):
    """End to end with the real fingerprint: MBW's case on 7 Dec 2026 (live report 26762 refetching its
    CommCare slot every hour on opp 765 made the test copy's answer stale every time)."""
    h = Harness(monkeypatch, snapshot_inputs=SEMANTIC)
    h.slot_map = {26664: -1}
    monkeypatch.setattr(preview_build, "data_fingerprint", _real_fingerprint)
    now = timezone.now()
    _raw(10042, -1, "1", now, now + timedelta(hours=1))
    other = _raw(10042, 55555, "2", now, now + timedelta(hours=1))
    h.get()
    h.run_worker()
    assert h.get().status_code == 200
    other.changed_at = now + timedelta(seconds=30)
    other.save()
    preview_build.forget_fingerprint([10042], [-1])
    body = h.get()
    assert body.status_code == 200 and not json.loads(body.content).get("stale"), "not stale for another's write"
    assert h.builds == 1


_real_fingerprint = preview_build.data_fingerprint


@pytest.mark.django_db
def test_a_slots_fingerprint_moves_with_a_new_label_and_ignores_a_writers_unfinished_rows():
    from connect_labs.labs.analysis.backends.sql.models import RawVisitCache

    real = preview_build.data_fingerprint
    now = timezone.now()
    later = now + timedelta(hours=1)
    done = [_raw(765, 26665, str(i), now, later) for i in range(3)]
    first = real([765], [26665])

    RawVisitCache.objects.filter(pk__in=[r.pk for r in done]).update(visit_count=7)
    preview_build.forget_fingerprint([765], [26665])
    relabelled = real([765], [26665])
    assert relabelled != first, "a whole write that relabels the slot is new data"

    # A streaming writer's rows: a negative label until it finishes. Its newer stamp moves the
    # fingerprint (as the aggregate did); its label never stands for the slot's.
    pending = _raw(765, 26665, "9", now + timedelta(seconds=4), later)
    RawVisitCache.objects.filter(pk=pending.pk).update(visit_count=-12345)
    preview_build.forget_fingerprint([765], [26665])
    assert real([765], [26665]) != relabelled
    RawVisitCache.objects.filter(pk=pending.pk).delete()
    preview_build.forget_fingerprint([765], [26665])
    assert real([765], [26665]) == relabelled, "the same finished rows are the same fingerprint again"

    # A writer that died left its rows behind (older than the finished ones): the finished label still
    # stands for the slot, so a later relabel is still seen.
    dead = _raw(765, 26665, "8", now - timedelta(minutes=5), later)
    RawVisitCache.objects.filter(pk=dead.pk).update(visit_count=-777)
    preview_build.forget_fingerprint([765], [26665])
    with_dead = real([765], [26665])
    RawVisitCache.objects.filter(pk__in=[r.pk for r in done]).update(visit_count=9)
    preview_build.forget_fingerprint([765], [26665])
    assert real([765], [26665]) != with_dead, "a relabel is seen past a dead writer's rows"


@pytest.mark.django_db
def test_a_slots_fingerprint_is_a_few_lookups_not_an_aggregate_over_its_rows():
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    now = timezone.now()
    for slot in (-1, 26665, 26666):
        for i in range(5):
            _raw(765, slot, f"{slot}-{i}", now, now + timedelta(hours=1))
    preview_build.forget_fingerprint([765], [-1, 26665, 26666])
    with CaptureQueriesContext(connection) as seen:
        preview_build.data_fingerprint([765], [-1, 26665, 26666])
    sql = [q["sql"].upper() for q in seen.captured_queries if "LABS_RAW_VISIT_CACHE" in q["sql"].upper()]
    assert len(sql) == 6, "two per slot"
    assert all("GROUP BY" not in q and "MAX(" not in q and "LIMIT 1" in q for q in sql)


# --- A build that finds its cache missing fills it and builds again, with nobody polling ---------------
# Live, workflow 31300 (MBW, opp 765), 9 Dec 2026: a build missed `flw_limits` at 15:53:31 and nothing
# ran until someone opened the run at 17:46, because each next step waited for a reader's poll.


@pytest.mark.django_db
def test_a_build_that_misses_its_cache_queues_the_fill_itself(monkeypatch):
    from connect_labs.workflow.snapshot_runtime import SnapshotBuildError

    h = Harness(monkeypatch)
    h.get()
    h.build_error = SnapshotBuildError("cache_miss", "no cached data for pipeline flw_limits")
    done = h.run_worker()
    assert done["code"] == "cache_miss" and done["fill_queued"] is True
    assert len(h.fills) == 1, "the fill is queued by the worker, not by a later poll"
    _, fill = h.fills[0]
    assert fill["definition_id"] == 5 and fill["owner_opportunity_id"] == 10042
    assert fill["then_build"]["run_id"] == 1 and "claim" not in fill["then_build"]
    assert "heal" not in fill["then_build"]


@pytest.mark.django_db
def test_the_fill_then_builds_and_the_report_is_current_with_nobody_polling(monkeypatch):
    from connect_labs.workflow.snapshot_runtime import SnapshotBuildError

    h = Harness(monkeypatch)
    h.get()
    h.build_error = SnapshotBuildError("cache_miss", "no cached data")
    h.run_worker()
    h.build_error = None
    before = len(h.queued)
    h.run_fill()
    assert len(h.queued) == before + 1, "the fill queues the build when it ends cleanly"
    _, rebuilt = h.queued[-1]
    assert "heal" not in rebuilt, "the build after a fill never fills again: no loop"
    assert h.run_worker()["status"] == "stored"
    answer = h.get()
    assert answer.status_code == 200 and not json.loads(answer.content).get("stale")


@pytest.mark.django_db
def test_a_build_after_a_fill_that_still_misses_does_not_loop(monkeypatch):
    from connect_labs.workflow.snapshot_runtime import SnapshotBuildError

    h = Harness(monkeypatch)
    h.get()
    h.build_error = SnapshotBuildError("cache_miss", "no cached data")
    h.run_worker()
    h.run_fill()
    fills = len(h.fills)
    done = h.run_worker()
    assert done["code"] == "cache_miss" and "fill_queued" not in done
    assert len(h.fills) == fills, "one fill per miss, never a chain"


@pytest.mark.django_db
def test_a_fill_that_fails_does_not_build(monkeypatch):
    from connect_labs.workflow.snapshot_runtime import SnapshotBuildError

    h = Harness(monkeypatch)
    h.get()
    h.build_error = SnapshotBuildError("cache_miss", "no cached data")
    h.run_worker()
    before = len(h.queued)
    h.run_fill(failed=[10042])
    assert len(h.queued) == before, "the reader hears the fill's error; no build over a broken cache"


@pytest.mark.django_db
def test_a_fill_already_running_is_not_doubled(monkeypatch):
    from connect_labs.workflow.snapshot_runtime import SnapshotBuildError
    from connect_labs.workflow.visit_cache import visit_warm_slot

    h = Harness(monkeypatch)
    h.get()
    visit_warm_slot(5).claim()
    h.build_error = SnapshotBuildError("cache_miss", "no cached data")
    done = h.run_worker()
    assert done["fill_queued"] is False and h.fills == []


@pytest.mark.django_db
def test_a_build_that_fails_otherwise_queues_no_fill(monkeypatch):
    from connect_labs.workflow.snapshot_runtime import SnapshotBuildError

    h = Harness(monkeypatch)
    h.get()
    h.build_error = SnapshotBuildError("no_opportunity", "nothing to snapshot")
    done = h.run_worker()
    assert "fill_queued" not in done and getattr(h, "fills", []) == []


@pytest.mark.django_db
def test_without_fill_on_read_the_build_queues_no_fill(monkeypatch):
    from connect_labs.workflow.snapshot_runtime import SnapshotBuildError

    h = Harness(monkeypatch)
    monkeypatch.setattr(views, "_warm_cache_on_read", lambda d: False)
    h.get()
    assert h.queued[-1][1]["heal"] is None
    h.build_error = SnapshotBuildError("cache_miss", "no cached data")
    done = h.run_worker()
    assert "fill_queued" not in done and h.fills == []


@pytest.mark.django_db
def test_the_feed_refresh_rebuilds_with_nobody_polling(monkeypatch):
    h = Harness(monkeypatch)
    h.get()
    h.run_worker()
    h.feed_stale = True
    h.get()
    kwargs = h.warm.delay.call_args.kwargs
    assert kwargs["then_build"]["run_id"] == 1, "the feed catch-up carries the build to follow it"
    h.fills = [("tok", kwargs)]
    h.fingerprint = "f2"  # the catch-up brought new visits
    before = len(h.queued)
    h.run_fill()
    assert len(h.queued) == before + 1
    assert h.run_worker()["status"] == "stored"


@pytest.mark.django_db
def test_a_feed_refresh_that_brought_nothing_new_builds_nothing(monkeypatch):
    h = Harness(monkeypatch)
    h.get()
    h.run_worker()
    h.feed_stale = True
    h.get()
    h.fills = [("tok", h.warm.delay.call_args.kwargs)]
    before = len(h.queued)
    h.run_fill()
    assert len(h.queued) == before, "the answer over the same data is already kept"


@pytest.mark.django_db
def test_a_build_after_a_fill_never_carries_heal_even_if_handed_one():
    queued = []
    with patch("connect_labs.workflow.tasks.build_preview_snapshot") as task:
        task.delay.side_effect = lambda token, **kw: queued.append(kw)
        assert preview_build.build_after_fill(
            "tok", {"run_id": 1, "build_key": "k:build:worker", "heal": {"definition_id": 5}, "claim": "old"}
        )
    assert "heal" not in queued[0] and queued[0]["claim"] != "old"


# --- "Save this week" saves the kept answer, never builds in the request -------------------------------
# Live, 9 Dec 2026 (MBW, opp 765): the save rebuilt the report inside the request (8-10 min), past the
# gateway's limit, and failed with an HTML page, while the same figures were already kept for the page.


@pytest.mark.django_db
def test_save_stores_the_kept_answer_without_building(monkeypatch):
    COMPLETED.clear()
    h = Harness(monkeypatch)
    h.get()
    h.run_worker()
    builds = h.builds
    response = h.save()
    assert response.status_code == 200
    body = json.loads(response.content)
    assert body["saved_from"] == "kept_preview" and body["status"] == "completed"
    assert h.builds == builds, "nothing is built in the request"
    ((run_id, snapshot),) = COMPLETED
    assert run_id == 1 and snapshot == json.loads(h.get().content)["snapshot"], "the saved figures are the page's"
    assert h.after_save == [(1, None)], "the follow-ups (benchmarks, audit sync, hand-down) are queued"


@pytest.mark.django_db
def test_save_with_nothing_built_yet_says_so_and_starts_the_build(monkeypatch):
    COMPLETED.clear()
    h = Harness(monkeypatch)
    response = h.save()
    assert response.status_code == 409
    assert json.loads(response.content)["code"] == "preview_updating"
    assert h.builds == 0 and COMPLETED == []
    assert len(h.queued) == 1, "the build the save needs is queued, as a page poll would"


@pytest.mark.django_db
def test_save_while_new_data_is_being_built_waits_for_it(monkeypatch):
    COMPLETED.clear()
    h = Harness(monkeypatch)
    h.get()
    h.run_worker()
    h.fingerprint = "f2"  # newer data arrived: the kept answer is the older one
    response = h.save()
    assert response.status_code == 409 and COMPLETED == []
    assert h.builds == 1


@pytest.mark.django_db
def test_save_after_a_failed_refresh_does_not_store_the_older_figures(monkeypatch):
    from connect_labs.workflow.snapshot_runtime import SnapshotBuildError

    COMPLETED.clear()
    h = Harness(monkeypatch)
    h.get()
    h.run_worker()
    h.fingerprint = "f2"
    h.get()
    h.build_error = SnapshotBuildError("no_opportunity", "db went away")
    h.run_worker()
    response = h.save()
    assert response.status_code == 502 and COMPLETED == []
    assert "db went away" in json.loads(response.content)["error"], "the failure is said, not 'try again'"


@pytest.mark.django_db
def test_save_after_a_failed_first_build_says_the_failure(monkeypatch):
    COMPLETED.clear()
    h = Harness(monkeypatch)
    h.get()
    h.build_error = RuntimeError("db went away")
    with pytest.raises(RuntimeError):
        h.run_worker()
    response = h.save()
    assert response.status_code == 502 and COMPLETED == []
    assert "db went away" in json.loads(response.content)["error"]
    assert h.save().status_code == 409 and len(h.queued) == 2, "pressed again, it builds again"


@pytest.mark.django_db
def test_save_of_a_shared_answer_carries_the_readers_labels(monkeypatch):
    COMPLETED.clear()
    h = SharedHarness(monkeypatch)
    h.get()
    h.run_worker()
    assert h.save().status_code == 200
    ((_, snapshot),) = COMPLETED
    assert snapshot == json.loads(h.get().content)["snapshot"]


@pytest.mark.django_db
def test_a_report_not_built_on_a_worker_saves_as_before(monkeypatch):
    COMPLETED.clear()
    h = Harness(monkeypatch, config={})

    def built(*a, **k):
        h.builds += 1
        contract = {"recovered_template_key": None, "source": "definition", "template_key": None}
        return {"payload": json.loads(json.dumps(BUILT)), "contract": contract, "definition": SimpleNamespace()}

    monkeypatch.setattr("connect_labs.workflow.snapshot_runtime.build_snapshot_for_run", built)
    response = h.save()
    assert response.status_code == 200
    assert "saved_from" not in json.loads(response.content)
    assert h.builds == 1, "built in the request, as before"
    assert len(COMPLETED) == 1


@pytest.mark.django_db
def test_save_while_the_feed_catches_up_waits_for_the_newer_figures(monkeypatch):
    """CodeRabbit on #3586: a kept answer marked `refreshing` is about to be replaced."""
    COMPLETED.clear()
    h = Harness(monkeypatch)
    h.get()
    h.run_worker()
    monkeypatch.setattr(
        views,
        "_preview_on_worker",
        lambda *a, **k: JsonResponse({"snapshot": {"x": 1}, "refreshing": True, "cache": {}}, status=200),
    )
    response = h.save()
    assert response.status_code == 409 and COMPLETED == []


@pytest.mark.django_db
def test_save_from_the_kept_answer_hands_down_with_the_recovered_template(monkeypatch):
    COMPLETED.clear()
    h = Harness(monkeypatch)
    h.get()
    h.run_worker()
    monkeypatch.setattr(
        "connect_labs.workflow.templates.resolve_snapshot_contract",
        lambda d: {"template_key": "kmc_programme_metrics"},
    )
    assert h.save().status_code == 200
    assert h.after_save == [(1, "kmc_programme_metrics")]
