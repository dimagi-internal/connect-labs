"""The audit bot's briefing on an OPEN run of a report built on a worker reads the preview the
page already keeps, instead of rebuilding the whole report inside the click (MBW, opp 765:
the rebuild outlasted the request, 15 Dec 2026)."""

from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.http import JsonResponse
from django.test import RequestFactory

from connect_labs.workflow import action_views, run_grading
from connect_labs.workflow.actions import ActionError, briefing_source

GRADED = {"slimmed": True}
WDA = SimpleNamespace(opportunity_id=765, program_id=None)


def _run(completed=False):
    return SimpleNamespace(id=7, is_completed=completed, snapshot={"stored": 1}, opportunity_id=765, program_id=None)


def _request():
    return RequestFactory().post("/labs/workflow/api/run/7/actions/x/preview/?opportunity_id=765")


def _respond(body, status=200):
    return JsonResponse(body, status=status)


# --- _kept_grading: reading the kept preview ------------------------------------------------------


def test_no_kept_preview_answers_none_so_the_old_path_builds():
    with patch("connect_labs.workflow.views._preview_on_worker", return_value=None):
        assert action_views._kept_grading(_request(), WDA, _run()) is None


@pytest.mark.parametrize("extra", [{}, {"stale": True, "refreshing": True}])
def test_a_kept_answer_is_graded_even_while_the_next_one_builds(extra):
    body = {"snapshot": {"byFLW": []}, "cache": {"cold_cache": False}, **extra}
    with (
        patch("connect_labs.workflow.views._preview_on_worker", return_value=_respond(body)),
        patch.object(run_grading, "graded_from_kept", return_value=GRADED) as graded,
    ):
        assert action_views._kept_grading(_request(), WDA, _run()) is GRADED
    graded.assert_called_once_with({"byFLW": []}, cache={"cold_cache": False})


@pytest.mark.parametrize(
    "body,status",
    [
        ({"status": "warming", "message": "Building"}, 202),
        ({"snapshot": {"byFLW": []}, "cache": {"cold_cache": True}}, 200),
        ({"snapshot": {"byFLW": []}, "cache": {"partial_cache": True}}, 200),
    ],
)
def test_no_usable_kept_answer_is_refused_as_try_again_never_built_here(body, status):
    with (
        patch("connect_labs.workflow.views._preview_on_worker", return_value=_respond(body, status)),
        patch("connect_labs.workflow.snapshot_runtime.build_snapshot_for_run") as build,
    ):
        with pytest.raises(run_grading.GradingUnavailable) as e:
            action_views._kept_grading(_request(), WDA, _run())
    assert e.value.message == action_views.KEPT_NOT_READY
    build.assert_not_called()


def test_a_failed_build_is_said_as_the_page_says_it():
    with patch(
        "connect_labs.workflow.views._preview_on_worker",
        return_value=_respond({"error": "build failed: boom"}, 502),
    ):
        with pytest.raises(run_grading.GradingUnavailable) as e:
            action_views._kept_grading(_request(), WDA, _run())
    assert e.value.message == "build failed: boom"


# --- graded_from_kept ------------------------------------------------------------------------------


def test_graded_from_kept_slims_the_kept_payload():
    with (
        patch("connect_labs.workflow.agent_sharing.graded_payload", return_value={"p": 1}),
        patch.object(run_grading, "slim", return_value={"s": 1}),
    ):
        out = run_grading.graded_from_kept({"x": 1}, cache={"cold_cache": False})
    assert out == {"s": 1, "source": "kept", "cache": {"cold_cache": False}}


def test_graded_from_kept_without_per_worker_grading_is_not_graded():
    with patch("connect_labs.workflow.agent_sharing.graded_payload", return_value=None):
        with pytest.raises(run_grading.NotGraded):
            run_grading.graded_from_kept({"x": 1})


# --- briefing_source: kept first, then the old paths ------------------------------------------------


@pytest.fixture
def semantic():
    with (
        patch.object(run_grading, "is_semantic_report", return_value=True),
        patch("connect_labs.workflow.coach_briefing.programme_name", return_value="MBW"),
    ):
        yield


def test_an_open_run_is_briefed_from_the_kept_preview_without_building(semantic):
    with patch.object(run_grading, "graded_for_run") as built:
        load = briefing_source(None, object(), _run(), object(), kept=lambda: GRADED)
        assert load() == (GRADED, "MBW")
    built.assert_not_called()


def test_a_report_that_keeps_nothing_falls_back_to_building(semantic):
    with patch.object(run_grading, "graded_for_run", return_value={"live": 1}) as built:
        load = briefing_source(None, object(), _run(), object(), kept=lambda: None)
        assert load() == ({"live": 1}, "MBW")
    built.assert_called_once()


def test_a_saved_run_never_reads_the_kept_preview(semantic):
    def kept():
        raise AssertionError("a completed run reads its stored snapshot")

    with (
        patch.object(run_grading, "graded_for_run", return_value={"source": "stored"}),
        patch("connect_labs.workflow.actions._with_live_coaching", side_effect=lambda g, *a: g),
    ):
        load = briefing_source(None, object(), _run(completed=True), object(), kept=kept)
        assert load() == ({"source": "stored"}, "MBW")


def test_a_restricted_caller_is_still_graded_live(semantic):
    def kept():
        raise AssertionError("restricted callers are graded live")

    with patch.object(run_grading, "graded_for_run", return_value={"live": 1}):
        load = briefing_source(None, object(), _run(), object(), restricted=True, kept=kept)
        assert load() == ({"live": 1}, "MBW")


def test_kept_not_ready_is_refused_as_an_action_error(semantic):
    def kept():
        raise run_grading.GradingUnavailable(action_views.KEPT_NOT_READY)

    load = briefing_source(None, object(), _run(), object(), kept=kept)
    with pytest.raises(ActionError) as e:
        load()
    assert e.value.code == "grading_unavailable"
    assert action_views.KEPT_NOT_READY in e.value.public_message


def test_the_page_briefing_passes_the_kept_reader():
    seen = {}

    def fake_source(user, wda, run, definition, **kw):
        seen.update(kw)
        return "src"

    request = _request()
    request.user = object()
    with patch.object(action_views, "briefing_source", side_effect=fake_source):
        assert action_views._briefing(request, object(), _run(), object()) == "src"
    assert seen["opportunity_id"] == 765
    assert callable(seen["kept"])


def test_a_url_scope_other_than_the_data_access_scope_falls_back_to_building():
    wda = SimpleNamespace(opportunity_id=999, program_id=None)
    with patch("connect_labs.workflow.views._preview_on_worker") as reader:
        assert action_views._kept_grading(_request(), wda, _run()) is None
    reader.assert_not_called()


def test_a_matching_scope_reads_the_kept_preview():
    wda = SimpleNamespace(opportunity_id=765, program_id=None)
    body = {"snapshot": {"byFLW": []}, "cache": {}}
    with (
        patch("connect_labs.workflow.views._preview_on_worker", return_value=_respond(body)),
        patch.object(run_grading, "graded_from_kept", return_value=GRADED),
    ):
        assert action_views._kept_grading(_request(), wda, _run()) is GRADED


def test_a_data_access_without_the_asked_scope_falls_back_to_building():
    wda = SimpleNamespace(opportunity_id=None, program_id=60)
    with patch("connect_labs.workflow.views._preview_on_worker") as reader:
        assert action_views._kept_grading(_request(), wda, _run()) is None
    reader.assert_not_called()
