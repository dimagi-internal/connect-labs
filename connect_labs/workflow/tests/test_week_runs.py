"""The current week's open run (week_runs.py): the Monday save completes it instead of writing a second
run of the week, and the schedule opens and starts building the next one. MBW, opp 765, Dec 2026."""

from datetime import date
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from connect_labs.workflow import hand_down as hd
from connect_labs.workflow import week_runs
from connect_labs.workflow.tests.test_hand_down import MINE, FakeRun, FakeWDA, _source_run, payload


class WDA(FakeWDA):
    def __init__(self, *a, fail_complete=False, **k):
        super().__init__(*a, **k)
        self.fail_complete = fail_complete
        self.created = []

    def get_run(self, run_id):
        return next((r for r in self.runs if r.id == run_id), None)

    def update_run_state(self, run_id, new_state, run=None):
        target = next(r for r in self.runs if r.id == run_id)
        target.state = {**(target.state or {}), **new_state}
        return target

    def complete_run(self, run_id, snapshot, run=None):
        if self.fail_complete:
            return None
        return super().complete_run(run_id, snapshot, run)

    def create_run(self, **kw):
        run = super().create_run(**kw)
        self.created.append(run.id)
        return run


def _receiver(opted=True):
    config = {"source_workflow_id": 19778}
    if opted:
        config[week_runs.OPEN_WEEK_KEY] = True
    return SimpleNamespace(
        id=50,
        data={"config": config, "render_source": {"template": "kmc_opp_report"}},
        template_type="kmc_opp_report",
        opportunity_id=MINE,
    )


def _open(run_id=1, end="2026-09-13", state=None):
    return FakeRun(
        id=run_id,
        definition_id=50,
        data={"definition_id": 50},
        period_start="2026-09-07",
        period_end=end,
        status="in_progress",
        snapshot=None,
        completed_at=None,
        state=dict(state or {}),
    )


def _write(wda, source, receiver=None):
    return hd.write_slice(
        wda,
        receiver or _receiver(),
        source,
        payload(),
        opportunity_id=MINE,
        source_workflow_id=19778,
        state_key="snapshot",
    )


class TestTheMondaySaveClosesTheWeeksOpenRun:
    def test_the_open_run_is_completed_not_a_second_run_written(self):
        wda = WDA(runs=[_open()])
        out = _write(wda, _source_run())
        assert out == {"action": "adopted", "run_id": 1}
        assert wda.created == [] and len(wda.runs) == 1
        run = wda.runs[0]
        assert run.is_completed
        assert [r["opp"] for r in run.snapshot["state"]["snapshot"]["byOpp"]] == [MINE]
        assert run.state["adopted"] is True and run.state["hand_down_key"] == "50|2026-09-13"
        assert run.state["generated_by"] == hd.GENERATED_BY

    def test_a_history_hand_down_finds_the_adopted_week_and_writes_no_second(self):
        wda = WDA(runs=[_open()])
        _write(wda, _source_run(run_id=9))
        out = hd.write_slice(
            wda,
            _receiver(),
            _source_run(run_id=10),
            payload(),
            opportunity_id=MINE,
            source_workflow_id=19778,
            state_key="snapshot",
            ledger=hd.Ledger(prefetch=True),
        )
        assert out["action"] == "unchanged" and len(wda.runs) == 1

    def test_an_older_hand_down_of_the_week_goes_when_the_open_run_is_adopted(self):
        wda = WDA(runs=[_open(run_id=1)])
        old = FakeRun(
            id=2,
            definition_id=50,
            data={"definition_id": 50},
            period_start="2026-09-07",
            period_end="2026-09-13",
            status="completed",
            snapshot={},
            completed_at="x",
            state={
                "generated_by": hd.GENERATED_BY,
                "handed_down_from": {"workflow_id": 19778, "run_id": 8, "as_of": "2026-09-13"},
                "hand_down_key": "50|2026-09-13",
            },
        )
        wda.runs.append(old)
        assert _write(wda, _source_run(run_id=9)) == {"action": "adopted", "run_id": 1}
        assert wda.deleted == [2] and [r.id for r in wda.runs] == [1]

    def test_a_later_save_of_the_same_week_never_replaces_or_deletes_it(self):
        wda = WDA(runs=[_open()])
        _write(wda, _source_run(run_id=9))
        out = _write(wda, _source_run(run_id=10))
        assert out["action"] == "unchanged"
        assert wda.deleted == [] and len(wda.runs) == 1, "audits made from the open run stay with it"

    def test_a_report_that_did_not_opt_in_is_handed_down_as_before(self):
        wda = WDA(runs=[_open()])
        out = _write(wda, _source_run(), receiver=_receiver(opted=False))
        assert out["action"] == "created" and len(wda.runs) == 2

    def test_an_open_run_of_another_week_is_left_alone(self):
        wda = WDA(runs=[_open(end="2026-09-20")])
        out = _write(wda, _source_run())
        assert out["action"] == "created"
        assert not wda.runs[0].is_completed

    def test_a_machine_written_open_run_is_not_adopted(self):
        wda = WDA(runs=[_open(state={"generated_by": "history_rebuild"})])
        assert _write(wda, _source_run())["action"] == "created"

    def test_a_week_with_two_open_runs_completes_the_oldest(self):
        wda = WDA(runs=[_open(run_id=7), _open(run_id=3)])
        assert _write(wda, _source_run()) == {"action": "adopted", "run_id": 3}
        assert not next(r for r in wda.runs if r.id == 7).is_completed

    def test_a_completion_that_failed_is_retried_next_time_not_skipped(self):
        wda = WDA(runs=[_open()], fail_complete=True)
        with pytest.raises(hd.HandDownError):
            _write(wda, _source_run())
        assert wda.runs[0].state["adopted"] and not wda.runs[0].is_completed
        wda.fail_complete = False
        assert _write(wda, _source_run()) == {"action": "adopted", "run_id": 1}
        assert wda.runs[0].is_completed and wda.created == []


class TestOpeningTheCurrentWeek:
    def test_the_week_is_monday_to_sunday(self):
        assert week_runs.current_week(date(2026, 12, 10)) == (date(2026, 12, 7), date(2026, 12, 13))
        assert week_runs.current_week(date(2026, 12, 14)) == (date(2026, 12, 14), date(2026, 12, 20))
        assert week_runs.current_week(date(2026, 12, 20)) == (date(2026, 12, 14), date(2026, 12, 20))

    def test_it_opens_a_run_for_the_week(self):
        wda = WDA()
        out = week_runs.open_current_week(wda, _receiver(), MINE, date(2026, 12, 14))
        assert out["action"] == "opened"
        run = wda.runs[0]
        assert (run.period_start, run.period_end) == ("2026-12-14", "2026-12-20")
        assert run.state == {"opened_by": week_runs.OPENED_BY} and not run.is_completed

    def test_a_week_that_has_a_run_gets_no_second(self):
        wda = WDA(runs=[_open(run_id=4, end="2026-12-20")])
        out = week_runs.open_current_week(wda, _receiver(), MINE, date(2026, 12, 14))
        assert out == {"action": "exists", "run_id": 4, "definition_id": 50}
        assert wda.created == []

    def _programme(self):
        return SimpleNamespace(
            id=19778, template_type="kmc_programme_metrics", data={"config": {}}, opportunity_ids=[MINE]
        )

    def _run(self, receivers, prebuild=None):
        wdas = {}

        def make(opp):
            wdas[opp] = WDA(definitions=receivers)
            return wdas[opp]

        with (
            patch(
                "connect_labs.workflow.data_access.WorkflowDataAccess",
                side_effect=lambda **k: make(k["opportunity_id"]),
            ),
            patch.object(week_runs, "prebuild", prebuild or (lambda run, opp, **k: 202)),
        ):
            out = week_runs.open_current_weeks(
                self._programme(), access_token="tok", owner=object(), opportunity_ids=[MINE], today=date(2026, 12, 14)
            )
        return out, wdas

    def test_after_the_programme_save_each_opted_in_report_gets_its_week_open_and_building(self):
        out, wdas = self._run([_receiver()])
        assert len(out) == 1
        assert out[0]["action"] == "opened" and out[0]["prebuild"] == 202 and out[0]["opportunity_id"] == MINE
        assert wdas[MINE].runs[0].period_end == "2026-12-20"
        assert wdas[MINE].closed

    def test_the_saved_report_itself_never_gets_an_open_week(self):
        """Its own next save would skip a week that already has a run, open or not."""
        programme = self._programme()
        programme.data = {"config": {week_runs.OPEN_WEEK_KEY: True}}
        programme.opportunity_id = MINE
        with (
            patch(
                "connect_labs.workflow.data_access.WorkflowDataAccess",
                side_effect=lambda **k: WDA(definitions=[]),
            ),
            patch.object(week_runs, "prebuild", lambda *a, **k: 202),
        ):
            out = week_runs.open_current_weeks(
                programme, access_token="tok", owner=object(), opportunity_ids=[MINE], today=date(2026, 12, 14)
            )
        assert out == []

    def test_a_report_that_did_not_opt_in_gets_nothing(self):
        out, wdas = self._run([_receiver(opted=False)])
        assert out == [] and wdas[MINE].runs == []

    def test_a_build_that_cannot_start_leaves_the_week_open(self):
        def boom(run, opp, **k):
            raise RuntimeError("no token")

        out, wdas = self._run([_receiver()], prebuild=boom)
        assert out[0]["action"] == "opened" and "no token" in out[0]["prebuild_error"]
        assert len(wdas[MINE].runs) == 1

    def test_one_report_failing_is_reported_and_never_raised(self):
        class Broken(WDA):
            def create_run(self, **kw):
                raise RuntimeError("api down")

        with (
            patch(
                "connect_labs.workflow.data_access.WorkflowDataAccess",
                side_effect=lambda **k: Broken(definitions=[_receiver()]),
            ),
            patch.object(week_runs, "prebuild", lambda *a, **k: 202),
        ):
            out = week_runs.open_current_weeks(
                self._programme(), access_token="tok", owner=object(), opportunity_ids=[MINE], today=date(2026, 12, 14)
            )
        assert out == [{"action": "failed", "definition_id": 50, "error": "api down"}]


def test_an_adopted_week_is_counted_as_adopted_not_failed():
    from connect_labs.workflow.history_rebuild import _InlineHandDown

    inline = _InlineHandDown.__new__(_InlineHandDown)
    inline.wda_for, inline.definition_id, inline.targets, inline.ledger = None, 19778, None, None
    report = {}
    with patch.object(hd, "hand_down_run", lambda *a, **k: [{"action": "adopted", "run_id": 1}]):
        inline.hand_down(object(), None, report)
    assert report["hand_down"]["adopted"] == 1 and report["hand_down"]["failed"] == 0


def test_prebuild_makes_the_page_loads_permission_check_first():
    from connect_labs.workflow import views

    run = SimpleNamespace(id=7)
    asked = []
    with (
        patch("connect_labs.workflow.data_access.WorkflowDataAccess") as DA,
        patch.object(views.declared_reads, "run_refusal", lambda req, r: SimpleNamespace(status_code=403)),
        patch.object(views, "_preview_on_worker", lambda *a: asked.append(a)),
    ):
        assert week_runs.prebuild(run, MINE, owner=SimpleNamespace(pk=1), access_token="tok") == 403
    assert asked == [] and DA.return_value.close.called


def test_prebuild_asks_the_preview_path_as_the_owner():
    from connect_labs.workflow import views

    seen = {}

    def preview(request, data_access, run):
        seen.update(user=request.user.pk, token=request.session["labs_oauth"]["access_token"])
        seen.update(scope=request.labs_context, refresh=request.GET.get("refresh"))
        return SimpleNamespace(status_code=202)

    with (
        patch("connect_labs.workflow.data_access.WorkflowDataAccess"),
        patch.object(views.declared_reads, "run_refusal", lambda req, r: None),
        patch.object(views, "_preview_on_worker", preview),
    ):
        assert week_runs.prebuild(SimpleNamespace(id=7), MINE, owner=SimpleNamespace(pk=1), access_token="tok") == 202
    assert seen == {"user": 1, "token": "tok", "scope": {"opportunity_id": MINE}, "refresh": None}


def test_a_run_completed_by_a_person_meanwhile_is_left_alone_and_the_week_handed_down_as_before():
    """CodeRabbit on #3586: the run is read again just before it is adopted."""

    class Racing(WDA):
        def get_run(self, run_id):
            run = super().get_run(run_id)
            run.status = "completed"  # completed by a person since it was found
            return run

    wda = Racing(runs=[_open()])
    out = _write(wda, _source_run())
    assert out["action"] == "created" and len(wda.runs) == 2
    assert "adopted" not in wda.runs[0].state


def test_an_older_hand_down_left_beside_an_adopted_week_goes_on_the_next_hand_down():
    wda = WDA(runs=[_open(run_id=1)])
    _write(wda, _source_run(run_id=9))
    leftover = FakeRun(
        id=2,
        definition_id=50,
        data={"definition_id": 50},
        period_start="2026-09-07",
        period_end="2026-09-13",
        status="completed",
        snapshot={},
        completed_at="x",
        state={
            "generated_by": hd.GENERATED_BY,
            "handed_down_from": {"workflow_id": 19778, "run_id": 8, "as_of": "2026-09-13"},
            "hand_down_key": "50|2026-09-13",
        },
    )
    wda.runs.append(leftover)
    assert _write(wda, _source_run(run_id=10))["action"] == "unchanged"
    assert wda.deleted == [2] and [r.id for r in wda.runs] == [1]
