"""A follow-up study's work plan, its fieldwork actions, and fieldwork simulated as planned.

The rules these tests hold:

* territories are compact and their sizes differ by at most one; no enumerator-day exceeds the cap;
* a day is flagged against the research thresholds (route over 10 km, hop over 1 km, over 6 hours);
* an action previews without changing anything, and runs only when asked;
* a back check never goes to the enumerator whose interview it checks;
* simulated fieldwork follows the plan: the planned enumerator, a start before the finish, field
  days after the issue and never on a Sunday.
"""

from __future__ import annotations

import pytest
from django.utils.dateparse import parse_datetime

from connect_labs.microplans.followup import actions, recurring, service, survey, workplan
from connect_labs.microplans.tests.test_followup_recurring import (  # noqa: F401
    _call,
    _recurring_plan,
    recurring_tools,
)


def _grid(n, lon0=7.0, lat0=12.0, step=0.001):
    return [{"id": f"HH-{i:04d}", "lat": lat0 + (i // 10) * step, "lon": lon0 + (i % 10) * step} for i in range(n)]


def test_territories_are_balanced_and_cover_every_household():
    rows = _grid(37)
    parts = workplan.territories(rows, 4)
    sizes = sorted(len(p) for p in parts)
    assert sizes[-1] - sizes[0] <= 1
    assert sorted(r["id"] for p in parts for r in p) == sorted(r["id"] for r in rows)


def test_a_plan_caps_each_day_and_routes_near_neighbours():
    made = workplan.plan_batch(_grid(48), ["a", "b"])
    assert {a["household_id"] for a in made["assignments"]} == {r["id"] for r in _grid(48)}
    assert all(len(d["households"]) <= workplan.THRESHOLDS["interviews_per_day"] for d in made["days"])
    # 24 households each at 6 a day is 4 days each; a 100 m grid is a short walk.
    assert [e["days"] for e in made["enumerators"]] == [4, 4]
    assert all(d["status"] == "ok" and d["route_km"] < 2 for d in made["days"])


def _line(clusters, step=0.001, gap=0.03):
    """Households in a west-to-east line: ``clusters`` sizes, ``step`` apart, ``gap`` (~3 km) between."""
    rows, lon = [], 7.0
    for size in clusters:
        for _ in range(size):
            rows.append({"id": f"HH-{len(rows):04d}", "lat": 12.0, "lon": round(lon, 6)})
            lon += step
        lon += gap - step
    return rows


def test_a_day_ends_at_a_big_gap_instead_of_crossing_it():
    made = workplan.plan_batch(_line([4, 6]), ["a"])
    assert [len(d["households"]) for d in made["days"]] == [4, 6]
    assert made["flagged_days"] == 0
    # One extra day clears a flag: 12 households fit in two days of six only by crossing gaps.
    assert workplan.plan_batch(_line([4, 5, 3]), ["a"])["flagged_days"] == 0


def test_scattered_households_do_not_each_get_a_day_of_their_own():
    made = workplan.plan_batch(_line([1, 1, 1, 1]), ["a"])
    assert len(made["days"]) < 4 and made["flagged_days"] >= 1


@pytest.mark.parametrize("clusters", [[1], [6], [7], [2, 9, 1], [13, 5, 6]])
def test_the_cuts_keep_the_tour_and_the_cap(clusters):
    rows = _line(clusters)
    days = workplan.cut_days(rows)
    assert [r["id"] for d in days for r in d] == [r["id"] for r in rows]
    assert all(1 <= len(d) <= workplan.THRESHOLDS["interviews_per_day"] for d in days)
    assert workplan.cut_days([]) == []


def test_days_are_flagged_against_the_thresholds():
    far = [{"id": "A", "lat": 12.0, "lon": 7.0}, {"id": "B", "lat": 12.0, "lon": 7.12}]  # ~13 km apart
    m = workplan.day_measures([(r["lat"], r["lon"]) for r in far], 2)
    assert m["status"] == "flag" and {"route_over_flag", "long_hop"} <= set(m["flags"])
    mid = workplan.day_measures([(12.0, 7.0), (12.0, 7.0827)], 1)  # ~9 km
    assert "route_over_review" in mid["flags"]
    assert workplan.day_measures([(12.0, 7.0)] * 7, 7)["flags"] == ["too_many_interviews"]
    assert "long_day" in workplan.day_measures([(12.0, 7.0)] * 10, 10)["flags"]


def test_back_checks_never_go_to_the_original_enumerator():
    rows = [dict(r, enumerator="enumerator-1") for r in _grid(6)]
    made = workplan.assign_backchecks(rows, ["backchecker-1", "backchecker-2"])
    assert made["conflicts"] == []
    # Named so that one back-checker is also an enumerator whose work is checked: reported, not hidden.
    # With somebody else on the team it is dealt to them instead, and the loads stay even.
    mixed = [dict(r, enumerator=("ada", "bo")[i % 2]) for i, r in enumerate(_grid(6))]
    made = workplan.assign_backchecks(mixed, ["ada", "bo"])
    who = {r["id"]: r["enumerator"] for r in mixed}
    assert made["conflicts"] == [] and all(a["enumerator"] != who[a["household_id"]] for a in made["assignments"])
    assert len(made["assignments"]) == len(rows)
    assert len({e["households"] for e in made["enumerators"]}) == 1
    lone = workplan.assign_backchecks(rows, ["enumerator-1", "cy"])
    assert lone["conflicts"] == [] and {a["enumerator"] for a in lone["assignments"]} == {"cy"}
    clash = workplan.assign_backchecks(rows, ["enumerator-1"])
    assert sorted(clash["conflicts"]) == sorted(r["id"] for r in rows)


def test_assign_previews_without_saving_then_runs(monkeypatch):
    da, plan = _recurring_plan(monkeypatch)
    shown = actions.preview(plan, "assign", {"enumerators": ["ada", "bo"]})
    assert shown["batch"] == 1 and shown["enumerators"] == ["ada", "bo"]
    assert shown["assignment_csv"].splitlines()[0] == "work_area,username,day,order"
    assert not service.assignments(plan.data["followup"])
    actions.run(da, plan, "assign", {"enumerators": ["ada", "bo"]})
    kept = service.assignments(da.plans[plan.id].data["followup"])
    assert kept["1"]["enumerators"] == ["ada", "bo"]


def test_an_unknown_action_is_refused(monkeypatch):
    _da, plan = _recurring_plan(monkeypatch)
    with pytest.raises(actions.ActionError):
        actions.preview(plan, "delete_everything")


def test_simulated_fieldwork_follows_the_plan(monkeypatch):
    da, plan = _recurring_plan(monkeypatch)
    actions.run(da, plan, "assign", {"enumerators": ["sim-enumerator-1", recurring.SIM_CARELESS]})
    block = da.plans[plan.id].data["followup"]
    planned = {a["household_id"]: a for a in service.assignments(block)["1"]["plan"]["assignments"]}
    visits = recurring.simulate_planned_visits(
        service.issued_key_rows(block), service.batches(block), service.assignments(block), seed=4, completion=1.0
    )
    assert visits
    issued = parse_datetime(service.issued_batches(block)[0]["issued_at"])
    careless, others = [], []
    for v in visits:
        assert v["enumerator"] == planned[v["household_id"]]["enumerator"]
        started, done = parse_datetime(v["started_at"]), parse_datetime(v["visited_at"])
        assert started < done and started.date() > issued.date() and started.weekday() != 6
        if v["answers"].get("reached") == survey.YES:
            minutes = (done - started).total_seconds() / 60
            (careless if v["enumerator"] == recurring.SIM_CARELESS else others).append(minutes)
    assert sorted(careless)[len(careless) // 2] < sorted(others)[len(others) // 2]


@pytest.mark.django_db
def test_the_action_tool_previews_then_runs_and_the_simulator_walks_the_plan(recurring_tools):  # noqa: F811
    user, plan = recurring_tools["user"], recurring_tools["plan"]
    args = {"program_id": 10242, "plan_id": plan.id}
    shown = _call(user, "microplans_followup_action", {**args, "action": "assign"})["structuredContent"]
    assert shown["preview"] is True and shown["days"]
    done = _call(user, "microplans_followup_action", {**args, "action": "assign", "run": True})["structuredContent"]
    assert done["done"] is True
    sim = _call(user, "microplans_followup_simulate_visits", args)["structuredContent"]
    assert sim["recorded"] > 0
    from connect_labs.microplans.models import FollowupVisit

    v = FollowupVisit.objects.filter(plan_id=plan.id).first()
    assert v.started_at is not None and v.enumerator.startswith("enumerator-")


def test_the_monitor_checks_fieldwork_daily_by_enumerator_and_on_the_map(monkeypatch):
    from connect_labs.microplans.followup import fieldwork_monitor

    da, plan = _recurring_plan(monkeypatch)
    actions.run(da, plan, "assign", {"enumerators": ["sim-enumerator-1", "sim-enumerator-2", recurring.SIM_CARELESS]})
    block = da.plans[plan.id].data["followup"]

    def monitored(seed):
        visits = recurring.simulate_planned_visits(
            service.issued_key_rows(block),
            service.batches(block),
            service.assignments(block),
            seed=seed,
            completion=1.0,
        )
        return fieldwork_monitor.fieldwork(
            block["key"], service.batches(block), service.assignments(block), visits, [], [], {}, cadence="week"
        )

    fw = monitored(2)
    assert fw["period_label"] == "Week" and fw["daily"]
    assert fw["daily"][-1]["cumulative_completed"] == fw["totals"]["completed"]
    assert fw["daily"][-1]["cumulative_planned"] == fw["totals"]["assigned"]
    assert {p["status"] for p in fw["map"]["points"]} <= {"to_go", "visited", "not_reached"}
    # About five interviews each, so one draw can miss: over ten, the careless one is always the quick
    # one and mostly flagged, and nobody else ever is.
    flagged = 0
    for seed in range(10):
        for e in monitored(seed)["enumerators"]:
            if e["enumerator"] == recurring.SIM_CARELESS:
                assert e["median_minutes"] < 20
                flagged += bool(e["flags"])
            else:
                assert not e["flags"]
    assert flagged >= 6
    assert fw["distance"]["planned"] and fw["distance"]["actual"]
    assert "enum_speed_outlier" in fw["quality"]


def test_the_final_dataset_is_weighted_and_the_analysis_has_intervals(monkeypatch):
    from connect_labs.microplans.followup import analysis

    da, plan = _recurring_plan(monkeypatch)
    actions.run(da, plan, "assign", {"enumerators": ["sim-enumerator-1", "sim-enumerator-2"]})
    block = da.plans[plan.id].data["followup"]
    visits = recurring.simulate_planned_visits(
        service.issued_key_rows(block), service.batches(block), service.assignments(block), seed=3, completion=0.9
    )
    data = service.final_dataset(block, {"survey": visits, "backcheck": []})
    rows = data["rows"]
    assert len(rows) == len(service.issued_key_rows(block))
    assert {c["variable"] for c in data["codebook"]} >= {"final_weight", "outcome", "received_rutf", "cluster"}
    for g in ("treated", "intervention_area"):
        issued_w = sum(r["design_weight"] for r in rows if r["group"] == g)
        final_w = sum(r["final_weight"] for r in rows if r["group"] == g)
        assert abs(issued_w - final_w) < 0.01 * issued_w  # non-response adjusted back to the group's total
    assert all(r["final_weight"] == 0 for r in rows if r["outcome"] != "completed")
    out = analysis.analyse(rows)
    for e in out["estimates"]:
        for i in e["indicators"]:
            if i["share"] is not None:
                assert i["low"] <= i["share"] <= i["high"]
    assert out["programme_records"] and {r["group"] for r in out["programme_records"]} == {
        "treated",
        "screened_not_treated",
    }
    assert analysis.dataset_csv(rows).splitlines()[0].startswith("household_id,group,arm")


def test_flagged_interviews_are_counted_from_interviews_only(monkeypatch):
    """A visit that found nobody home can be far from the household; it is not a flagged interview."""
    row = {"flag_short": "no", "flag_gps_far": "yes", "flag_enumerator_backcheck": "yes"}
    row.update(backchecked="no", backcheck_agrees="")
    rows = [{**row, "outcome": o} for o in ("completed", "not_home", "refused")]
    monkeypatch.setattr(service, "issued_batches", lambda block: [1])
    monkeypatch.setattr(service, "final_dataset", lambda *a: {"rows": rows, "codebook": []})
    monkeypatch.setattr(
        "connect_labs.microplans.followup.analysis.analyse", lambda rows: {"interviewed": 1, "issued": 3}
    )
    cleaning = service.final_analysis({}, {}, {})["cleaning"]
    assert (cleaning["flag_gps_far"], cleaning["flag_enumerator_backcheck"]) == (1, 1)


def test_close_fieldwork_makes_it_final_and_stops_batches(monkeypatch):
    da, plan = _recurring_plan(monkeypatch)
    actions.run(da, plan, "close_fieldwork")
    plan = da.plans[plan.id]
    with pytest.raises(actions.ActionError):
        actions.run(da, plan, "issue_batch")
    with pytest.raises(actions.ActionError):
        actions.preview(plan, "close_fieldwork")


def test_connect_times_with_and_without_a_zone_compare():
    """Connect's visit_date has no zone and its form's timeStart has one (the live RUTF study's monitor
    failed on it, 9 Dec): both are read as aware times."""
    from connect_labs.microplans.followup import fieldwork_monitor as fm

    v = {"started_at": "2026-12-05T09:00:00.000+01:00", "visited_at": "2026-12-05T08:30:00", "answers": {}}
    assert fm._minutes(v) == 30.0
    assert fm._dt("2026-12-05").tzinfo is not None
    assert fm._dt("not a date") is None
    fw = fm.fieldwork(
        [{"id": "HH-1", "group": "treated", "lat": 12.0, "lon": 7.0, "quarter": 1, "batch": 1, "weight": 1}],
        [{"number": 1, "quarter": 1, "batch": 1, "issued_at": "2026-12-01T00:00:00+00:00"}],
        {},
        [{"household_id": "HH-1", "enumerator": "u1", "lat": 12.0, "lon": 7.0, **v, "answers": {"reached": "yes"}}],
        [],
        [],
        {},
    )
    assert fw["totals"]["completed"] == 1


def test_interview_length_from_connect_runs_from_form_opened_to_form_finished():
    """Connect sets visit_date to the form's timeStart, so the length must come from timeEnd: read
    from visit_date it was always blank, and "too short" never fired (found on real visits, 23 Dec)."""
    from connect_labs.microplans.followup import connect_visits
    from connect_labs.microplans.followup import fieldwork_monitor as fm

    start, end = "2026-12-23T09:00:00.000Z", "2026-12-23T09:07:00.000Z"
    form = {"household_id": "HH-0001", "reached": "yes", "meta": {"timeStart": start, "timeEnd": end}}
    [visit] = connect_visits.survey_visits([{"username": "ada", "visit_date": start, "form_json": {"form": form}}])
    assert fm._minutes(visit) == 7
    form["meta"] = {}
    [visit] = connect_visits.survey_visits([{"username": "ada", "visit_date": start, "form_json": {"form": form}}])
    assert visit["visited_at"] == start and fm._minutes(visit) is None
