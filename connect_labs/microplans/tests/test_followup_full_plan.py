"""A follow-up study planned whole before fieldwork, then unlocked a week (or month) at a time.

The rules these tests hold:

* the plan covers every household once, and nobody gets more field days than there are before the
  next unlock; a plan that does not fit says who and when, and cannot be confirmed;
* confirming sends EVERY household to Connect at once, assigned to nobody, its group naming the day;
* unlocking a batch assigns that batch only, exactly as the confirmed plan dealt it, in order;
* the monitor reads progress against the one plan from before the first visit;
* a study running the older way (issue, then assign) is untouched.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from connect_labs.microplans.followup import actions, recurring, service, workplan
from connect_labs.microplans.tests.test_followup_connect_work_areas import (  # noqa: F401
    OPP,
    TOKEN,
    connect,
)
from connect_labs.microplans.tests.test_followup_recurring import (  # noqa: F401
    _call,
    _next_quarter,
    _recurring_plan,
    recurring_tools,
)
from connect_labs.microplans.tests.test_followup_workplan import _line

TEAM = ["ada", "bo"]
MONDAY = "2026-11-09"
HELD = {"drawn_at": "2026-11-06T09:00:00+00:00", "hold_first_batch": True}


def _held(monkeypatch, cadence="week"):
    da, plan = _recurring_plan(monkeypatch, simulated_dates=HELD)
    plan.data["followup"]["recurring"]["config"]["cadence"] = cadence
    return da, plan


def _confirmed(monkeypatch, **kw):
    da, plan = _held(monkeypatch, **kw)
    actions.run(da, plan, "confirm_plan", {"enumerators": TEAM, "start": MONDAY})
    return da, da.plans[plan.id]


def _block(da, plan):
    return da.plans[plan.id].data["followup"]


# --- the planner ------------------------------------------------------------------------------------


def test_the_days_stay_within_the_days_there_are():
    rows = _line([4, 5, 3])
    assert len(workplan.cut_days(rows)) == 3
    capped = workplan.cut_days(rows, max_days=2)
    assert [r["id"] for d in capped for r in d] == [r["id"] for r in rows] and len(capped) == 2
    # Thirteen households cannot fit in two days of six: the caller must see that, not a longer day.
    over = workplan.cut_days(_line([13]), max_days=2)
    assert len(over) == 3 and all(len(d) <= 6 for d in over)


def test_field_days_skip_sundays_and_months_are_calendar_months():
    monday = datetime(2026, 11, 9, tzinfo=timezone.utc)
    weeks = recurring.period_starts(monday, 3, "week")
    assert [d.day for d in weeks] == [9, 16, 23]
    assert recurring.field_days(weeks[0], weeks[1]) == 6
    months = recurring.period_starts(monday, 2, "month")
    assert (months[1].month, months[1].day) == (12, 9)
    assert recurring.field_days(*months) == 26


# --- making and confirming the plan --------------------------------------------------------------------


def test_the_plan_covers_every_household_once_and_the_preview_saves_nothing(monkeypatch):
    da, plan = _held(monkeypatch)
    before = repr(plan.data)
    shown = actions.preview(plan, "confirm_plan", {"enumerators": TEAM, "start": MONDAY})
    assert repr(plan.data) == before
    ids = [line.split(",")[-1] for line in shown["assignment_csv"].splitlines()[1:]]
    assert sorted(ids) == sorted(r["id"] for r in plan.data["followup"]["key"])
    assert shown["fits"] and [w["unlocks"] for w in shown["weeks"]] == ["2026-11-09", "2026-11-16", "2026-11-23"]
    assert shown["first_day"] == "2026-11-10"  # the day after the first unlock
    assert all(e["days"] <= w["days_available"] == 6 for w in shown["weeks"] for e in w["enumerators"])


def test_a_plan_that_does_not_fit_says_who_and_cannot_be_confirmed(monkeypatch):
    da, plan = _held(monkeypatch)
    monkeypatch.setitem(workplan.THRESHOLDS, "interviews_per_day", 1)
    args = {"enumerators": ["ada"], "start": MONDAY}
    shown = actions.preview(plan, "confirm_plan", args)
    assert not shown["fits"] and "ada needs" in shown["problems"][0]
    with pytest.raises(actions.ActionError, match="does not fit"):
        actions.run(da, plan, "confirm_plan", args)
    assert service.full_plan(_block(da, plan)) is None
    # The team size it asks for is enough, and one fewer is not.
    n = shown["enumerators_needed"]
    fits = [service.make_full_plan(plan, enumerators=[f"e{i}" for i in range(k)], start=MONDAY) for k in (n - 1, n)]
    assert [f["fits"] for f in fits] == [False, True]


def test_unlocking_needs_a_plan_and_issuing_a_planned_batch_is_refused(monkeypatch):
    da, plan = _held(monkeypatch)
    with pytest.raises(actions.ActionError, match="Confirm the full plan first"):
        actions.preview(plan, "unlock_batch")
    actions.run(da, plan, "confirm_plan", {"enumerators": TEAM, "start": MONDAY})
    with pytest.raises(actions.ActionError, match="unlock week 1"):
        actions.run(da, da.plans[plan.id], "issue_batch")


# --- unlocking -------------------------------------------------------------------------------------------


def test_each_unlock_follows_the_confirmed_plan_in_order(monkeypatch):
    da, plan = _confirmed(monkeypatch)
    planned = service.planned_entries(_block(da, plan))
    with pytest.raises(actions.ActionError, match="Unlock week 1 first"):
        actions.run(da, plan, "unlock_batch", {"batch": 2})
    for n in (1, 2, 3):
        assert actions.preview(da.plans[plan.id], "unlock_batch")["label"] == f"Unlock week {n}"
        actions.run(da, da.plans[plan.id], "unlock_batch")
        block = _block(da, plan)
        assert [int(b["number"]) for b in service.issued_batches(block)] == list(range(1, n + 1))
        assert service.assignments(block)[str(n)]["plan"] == planned[str(n)]["plan"]
        assert len(service.assignments(block)) == n
    with pytest.raises(actions.ActionError, match="Every week is already unlocked"):
        actions.preview(da.plans[plan.id], "unlock_batch")


def test_confirming_again_replans_only_what_is_still_locked(monkeypatch):
    da, plan = _confirmed(monkeypatch)
    actions.run(da, plan, "unlock_batch")
    first = service.planned_entries(_block(da, plan))["1"]
    actions.run(da, da.plans[plan.id], "confirm_plan", {"enumerators": ["cy", *TEAM], "start": "2026-11-16"})
    entries = service.planned_entries(_block(da, plan))
    assert entries["1"] == first
    assert entries["2"]["enumerators"] == ["cy", *TEAM] and entries["2"]["starts_at"].startswith("2026-11-16")


def test_planning_again_while_a_week_is_out_does_not_double_book_its_enumerators(monkeypatch):
    da, plan = _confirmed(monkeypatch)
    monday = datetime(2026, 11, 9, 12, tzinfo=timezone.utc)
    actions.run(da, plan, "unlock_batch", at=monday)
    entry = service.planned_entries(_block(da, plan))["1"]
    last = max(recurring._field_date(entry["starts_at"], d["day"]).date() for d in entry["plan"]["days"])
    assert last.isoformat() > "2026-11-10"
    live = da.plans[plan.id]
    # Left to itself, the rest starts once week 1 is walked; asked to start sooner, it says so.
    after = service.make_full_plan(live, enumerators=TEAM, at=monday)
    assert after["overlap"] is None and after["first_day"] > last.isoformat()
    early = actions.preview(live, "confirm_plan", {"enumerators": TEAM, "start": MONDAY})
    assert "Week 1 is already out" in early["summary"] and last.isoformat() in early["overlap"]
    # Nobody named: the confirmed team, not placeholders who are busy with nothing.
    again = actions.preview(live, "confirm_plan", {}, at=monday)
    assert again["enumerators"] == TEAM and again["overlap"] is None and again["start_chosen"] is False
    assert again["first_day"] == after["first_day"]
    # A week unlocked late is still being walked after the days it was planned for.
    block = live.data["followup"]
    issued = [
        {**b, "issued_at": "2026-11-19T08:00:00+00:00"} if b.get("issued_at") else b for b in service.batches(block)
    ]
    late = {**block, "recurring": {**block["recurring"], "batches": issued}}
    assert service._planned_until(late, TEAM)["day"] > max(last, datetime(2026, 11, 19).date())
    # Assigned the older way, with no planned start: its days count from when it was issued.
    old = {k: {x: y for x, y in v.items() if x != "starts_at"} for k, v in service.assignments(late).items()}
    older = {**late, "recurring": {**late["recurring"], "assignments": old}}
    assert service._planned_until(older, TEAM) == service._planned_until(late, TEAM)
    # Other people are free that week.
    assert service.make_full_plan(live, enumerators=["cy", "di"], start=MONDAY)["overlap"] is None


@pytest.mark.django_db
def test_a_draw_and_the_dataset_read_the_visits_afresh(recurring_tools, monkeypatch):  # noqa: F811
    """A kept copy a few minutes old once hid 54 of a week's 60 interviews from the back-check draw."""
    from connect_labs.mcp.tools import microplans_followup as tools

    asked = []
    real = tools._visits_loader

    def loader(user, program_id, refresh=False):
        asked.append(refresh)
        return real(user, program_id, refresh)

    monkeypatch.setattr(tools, "_visits_loader", loader)
    user, plan = recurring_tools["user"], recurring_tools["plan"]
    args = {"program_id": 10242, "plan_id": plan.id}
    _call(user, "microplans_followup_action", {**args, "action": "draw_backchecks", "run": False})
    _call(user, "microplans_followup_draw_backchecks", args)
    _call(user, "microplans_followup_dataset", args)
    assert asked == [True, True, True]


def test_connect_gets_every_household_on_confirming_and_an_enumerator_only_the_unlocked_week(
    monkeypatch, connect  # noqa: F811
):
    da, plan = _held(monkeypatch)
    service.set_connect(da, plan, survey_opportunity_id=OPP)
    plan = da.plans[plan.id]
    as_me = actions.ConnectAccess(token=lambda: TOKEN)
    actions.run(da, plan, "confirm_plan", {"enumerators": TEAM, "start": MONDAY}, connect=as_me)
    key = _block(da, plan)["key"]
    assert set(connect.areas) == {r["id"] for r in key}
    assert all(a["username"] is None for a in connect.areas.values())
    sent = [i for method, tail, body in connect.calls if method == "POST" for i in body]
    wards = {r["id"]: r["ward"] for r in key}
    assert {i["ward"] for i in sent} == set(wards.values())  # the day goes in the group, not the ward
    groups = {}
    for item in sent:
        groups.setdefault(item["work_area_group_name"], set()).add(wards[item["slug"]])
    assert all(len(w) == 1 for w in groups.values())  # Connect refuses a group that spans wards
    assert any(name.startswith("2026-11-10 Tue, week 1, ") for name in groups)

    args = {"access_ids": {"ada": 101, "bo": 102}}
    again = actions.preview(da.plans[plan.id], "confirm_plan", {"enumerators": TEAM, "start": MONDAY}, connect=as_me)
    assert again["connect_path"]["would_move"] == 0 and "move to their new" not in again["summary"]
    out = actions.run(da, da.plans[plan.id], "unlock_batch", args, connect=as_me)
    assert out["connect_assignment"]["assigned_in_connect"] and "connect_upload" not in out
    block = _block(da, plan)
    held = {slug for slug, a in connect.areas.items() if a["username"]}
    assert held == {r["id"] for r in service.issued_key_rows(block)} and len(held) < len(key)


def _in_connect(monkeypatch, connect):  # noqa: F811
    da, plan = _held(monkeypatch)
    service.set_connect(da, plan, survey_opportunity_id=OPP)
    as_me = actions.ConnectAccess(token=lambda: TOKEN)
    actions.run(da, da.plans[plan.id], "confirm_plan", {"enumerators": TEAM, "start": MONDAY}, connect=as_me)
    return da, plan, as_me


def test_a_changed_plan_moves_the_days_connect_already_holds(monkeypatch, connect):  # noqa: F811
    da, plan, as_me = _in_connect(monkeypatch, connect)
    ids = {"access_ids": {"ada": 101, "bo": 102}}
    actions.run(da, da.plans[plan.id], "unlock_batch", ids, connect=as_me)
    week_1 = {r["id"] for r in service.issued_key_rows(_block(da, plan))}
    before = {slug: a["work_area_group_name"] for slug, a in connect.areas.items()}
    args = {"enumerators": TEAM, "start": "2026-11-23"}
    shown = actions.preview(da.plans[plan.id], "confirm_plan", args, connect=as_me)
    locked = len(before) - len(week_1)
    assert f"{locked} already there move to their new visit day" in shown["summary"]
    assert {s: a["work_area_group_name"] for s, a in connect.areas.items()} == before  # a preview writes nothing
    writes = len(connect.writes())
    out = actions.run(da, da.plans[plan.id], "confirm_plan", args, connect=as_me)
    assert out["connect_upload"]["days_moved"] == locked
    after = {slug: a["work_area_group_name"] for slug, a in connect.areas.items()}
    assert {s for s in after if after[s] == before[s]} == week_1  # what is out keeps its day
    assert all(after[s] >= "2026-11-24" for s in after if s not in week_1)
    # Every household once, and nobody's assignment is touched by a change of day.
    moved = [i for m, tail, body in connect.calls if m == "PATCH" for i in body if "work_area_group" in i]
    assert len(moved) == locked and all("opportunity_access" not in i for i in moved)
    writes = len(connect.writes())
    actions.run(da, da.plans[plan.id], "confirm_plan", args, connect=as_me)
    assert len(connect.writes()) == writes  # nothing changed, nothing sent


def test_the_labels_sort_into_the_order_the_days_are_walked(monkeypatch):
    da, plan = _confirmed(monkeypatch, cadence="month")  # days past the 9th, months past the year's end
    block = _block(da, plan)
    rows = service.visit_labels(block, block["key"])
    dates = {}
    for entry in service.planned_entries(block).values():
        for a in entry["plan"]["assignments"]:
            dates[a["household_id"]] = recurring._field_date(entry["starts_at"], a["day"])
    by_label = sorted(rows, key=lambda r: r["visit_label"])
    assert [dates[r["id"]] for r in by_label] == sorted(dates.values())


def test_dealing_an_unlocked_week_again_rewrites_its_days(monkeypatch, connect):  # noqa: F811
    da, plan, as_me = _in_connect(monkeypatch, connect)
    connect.workers[103] = "cy"
    ids = {"access_ids": {"ada": 101, "bo": 102, "cy": 103}}
    actions.run(da, da.plans[plan.id], "unlock_batch", ids, connect=as_me)
    monkeypatch.setitem(workplan.THRESHOLDS, "interviews_per_day", 1)
    args = {**ids, "batch": 1, "enumerators": ["ada", "bo", "cy"]}
    actions.run(da, da.plans[plan.id], "assign", args, connect=as_me)
    block = _block(da, plan)
    labels = {r["id"]: r for r in service.visit_labels(block, service.issued_key_rows(block))}
    for slug, row in labels.items():
        assert connect.areas[slug]["work_area_group_name"] == f"{row['visit_label']}, {row['ward']}"
    assert len({r["visit_label"] for r in labels.values()}) > 1


def test_a_finished_household_keeps_its_day_and_a_refused_move_is_said(monkeypatch, connect):  # noqa: F811
    da, plan, as_me = _in_connect(monkeypatch, connect)
    done = sorted(connect.areas)[0]
    connect.areas[done]["status"] = "EXPECTED_VISIT_REACHED"
    was = connect.areas[done]["work_area_group_name"]
    args = {"enumerators": TEAM, "start": "2026-11-23"}
    connect.fail[("POST", "work_area_groups/write/")] = (400, {"name": ["no"]})
    out = actions.run(da, da.plans[plan.id], "confirm_plan", args, connect=as_me)
    assert out["done"] and "visit days could not be changed in Connect" in out["summary"]
    connect.fail.clear()
    out = actions.run(da, da.plans[plan.id], "confirm_plan", args, connect=as_me)
    assert out["connect_upload"]["days_moved"] == len(connect.areas) - 1
    assert connect.areas[done]["work_area_group_name"] == was


def test_an_unlock_connect_refused_can_be_sent_again(monkeypatch, connect):  # noqa: F811
    da, plan = _held(monkeypatch)
    service.set_connect(da, plan, survey_opportunity_id=OPP)
    as_me = actions.ConnectAccess(token=lambda: TOKEN)
    actions.run(da, da.plans[plan.id], "confirm_plan", {"enumerators": TEAM, "start": MONDAY}, connect=as_me)
    out = actions.run(da, da.plans[plan.id], "unlock_batch", connect=as_me)  # nobody's access id is known
    assert not out["connect_assignment"]["assigned_in_connect"] and out["handoff"]
    unlocked = service.issued_batches(_block(da, plan))
    args = {"batch": 1, "access_ids": {"ada": 101, "bo": 102}}
    out = actions.run(da, da.plans[plan.id], "unlock_batch", args, connect=as_me)
    assert out["connect_assignment"]["assigned_in_connect"]
    assert service.issued_batches(_block(da, plan)) == unlocked  # sent again, not unlocked again


# --- the monitor ------------------------------------------------------------------------------------------


@pytest.mark.django_db
def test_progress_is_read_against_the_whole_plan(monkeypatch):
    da, plan = _confirmed(monkeypatch)
    everyone = len(_block(da, plan)["key"])
    fw = service.owner_monitor(da.plans[plan.id])["fieldwork"]
    assert fw["plan"]["households"] == everyone and fw["plan"]["next"] == 1 and fw["plan"]["completed"] == 0
    assert fw["map"]["status_counts"] == {"locked": everyone}
    assert fw["daily"][-1]["cumulative_planned"] == everyone
    assert fw["first_issue"] == MONDAY and fw["totals"]["assigned"] == 0
    actions.run(da, da.plans[plan.id], "unlock_batch")
    fw = service.owner_monitor(da.plans[plan.id])["fieldwork"]
    first = fw["plan"]["weeks"][0]
    assert first["unlocked_at"] and fw["plan"]["next"] == 2
    assert fw["map"]["status_counts"] == {"to_go": first["households"], "locked": everyone - first["households"]}


@pytest.mark.django_db
def test_a_locked_week_is_not_counted_as_an_enumerators_assigned_work(monkeypatch):
    da, plan = _confirmed(monkeypatch)
    actions.run(da, da.plans[plan.id], "unlock_batch")
    block = _block(da, plan)
    row = service.issued_key_rows(block)[0]
    who = next(
        a["enumerator"]
        for a in service.assignments(block)["1"]["plan"]["assignments"]
        if a["household_id"] == row["id"]
    )
    visit = {
        "household_id": row["id"],
        "enumerator": who,
        "visited_at": "2026-11-10T10:00:00+00:00",
        "answers": {"reached": True},
    }
    from connect_labs.microplans.followup import fieldwork_monitor

    fw = fieldwork_monitor.fieldwork(
        block["key"],
        service.batches(block),
        service.assignments(block),
        [visit],
        [],
        [],
        {},
        full_plan=service.full_plan(block),
    )
    mine = [a for a in service.assignments(block)["1"]["plan"]["assignments"] if a["enumerator"] == who]
    assert next(e for e in fw["enumerators"] if e["enumerator"] == who)["assigned"] == len(mine)


def test_a_late_unlock_reads_as_late_against_the_plan(monkeypatch):
    da, plan = _confirmed(monkeypatch)
    actions.run(da, plan, "unlock_batch", at=datetime(2026, 11, 12, 9, tzinfo=timezone.utc))
    from connect_labs.microplans.followup import fieldwork_monitor

    block = _block(da, plan)
    dates = fieldwork_monitor.planned_dates(service.issued_batches(block), service.assignments(block))
    assert min(dates.values()).isoformat() == "2026-11-10"


def test_an_earlier_moment_has_no_plan_and_a_rewind_removes_it(monkeypatch):
    da, plan = _held(monkeypatch)
    at = datetime(2026, 11, 7, 9, tzinfo=timezone.utc)
    actions.run(da, plan, "confirm_plan", {"enumerators": TEAM, "start": MONDAY}, at=at)
    block = _block(da, plan)
    assert service.full_plan(service.block_as_of(block, service.parse_as_of("2026-11-07")))
    assert service.full_plan(service.block_as_of(block, service.parse_as_of("2026-11-06"))) is None


# --- the next quarter, and studies running the older way --------------------------------------------------


def test_the_next_quarter_of_a_planned_study_waits_for_its_own_plan(monkeypatch):
    da, plan = _confirmed(monkeypatch, cadence="month")
    for _ in range(3):
        actions.run(da, da.plans[plan.id], "unlock_batch")
    plan = _next_quarter(da, da.plans[plan.id])
    assert [b["issued_at"] is None for b in service.batches(plan.data["followup"])] == [False] * 3 + [True] * 3
    with pytest.raises(actions.ActionError, match="Month 4 is not in the confirmed plan"):
        actions.preview(plan, "unlock_batch")
    actions.run(da, plan, "confirm_plan", {"enumerators": TEAM, "start": "2027-02-08"})
    assert set(service.planned_entries(_block(da, plan))) == {"1", "2", "3", "4", "5", "6"}


def test_a_study_without_a_plan_still_issues_its_first_batch_at_once(monkeypatch):
    _da, plan = _recurring_plan(monkeypatch)
    block = plan.data["followup"]
    assert [bool(b["issued_at"]) for b in service.batches(block)] == [True, False, False]
    wards = {r["ward"] for r in block["key"]}
    assert {w["work_area_group"] for w in plan.data["work_areas"]} <= wards


@pytest.mark.django_db
def test_the_tool_plans_then_unlocks_and_the_simulator_walks_it(recurring_tools, monkeypatch):  # noqa: F811
    da, plan = _held(monkeypatch)
    monkeypatch.setattr("connect_labs.mcp.tools.microplans_followup._data_access", lambda user, program_id: da)
    user, args = recurring_tools["user"], {"program_id": 10242, "plan_id": plan.id}

    def act(action, at, **more):
        return _call(user, "microplans_followup_action", {**args, "action": action, "at": at, **more})

    act("confirm_plan", "2026-11-07", start=MONDAY, enumerators=TEAM, run=True)
    out = act("unlock_batch", MONDAY, run=True)["structuredContent"]
    assert out["done"] and out["batch"] == 1
    sim = {**args, "seed": 3, "start_date": "2026-11-10", "until": "2026-11-16"}
    assert _call(user, "microplans_followup_simulate_visits", sim)["structuredContent"]["recorded"] > 0
    late = {**args, "batch": 3}
    assert _call(user, "microplans_followup_batch", late)["structuredContent"]["households"] > 0
