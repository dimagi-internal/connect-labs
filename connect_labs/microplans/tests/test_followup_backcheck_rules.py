"""Who may do a back check: labs draws them, the organisation picks the person, and that person is
never the enumerator who did the interview."""

import csv
import io
from datetime import datetime, timedelta, timezone

import pytest

from connect_labs.microplans.followup import actions, recurring, service
from connect_labs.microplans.tests.test_followup_connect_work_areas import (  # noqa: F401
    OPP,
    _as_me,
    _study,
    connect,
)
from connect_labs.microplans.tests.test_followup_recurring import _record_survey, _recurring_plan

pytestmark = pytest.mark.django_db


def _drawn(monkeypatch, share=1.0):
    da, plan = _recurring_plan(monkeypatch)
    _record_survey(plan)
    rows = service.draw_backchecks(da, plan, share=share)["rows"]
    return da, da.plans[plan.id], rows


def _visit(row, who, answers=None):
    return {
        "household_id": row["id"],
        "enumerator": who,
        "visited_at": datetime.now(timezone.utc).isoformat(),
        "answers": answers or {"reached": "yes", "child_under5": "yes"},
    }


def _record(plan, visits):
    service.record_backcheck_visits(program_id=10242, plan=plan, firm="bc", visits=visits, synthetic=True)


def test_a_back_check_by_the_original_enumerator_is_not_counted_and_is_drawn_again(monkeypatch):
    da, plan, rows = _drawn(monkeypatch)
    wrong, right = rows[0], rows[1]
    # Connect usernames can come back in another case; it is still the same person.
    _record(plan, [_visit(wrong, wrong["enumerator"].upper()), _visit(right, "someone-else")])

    result = service.owner_monitor(plan)
    bc = result["backchecks"]
    assert [r["id"] for r in bc["same_person"]] == [wrong["id"]]
    assert bc["revisited"] == 1 and bc["drawn"] == len(rows)
    points = {p["id"]: p["status"] for p in result["fieldwork"]["map"]["points"]}
    assert points[wrong["household_id"]] == "back_check_due"
    assert points[right["household_id"]] == "back_checked"
    dataset = {
        r["household_id"]: r for r in service.final_dataset(plan.data["followup"], service.study_visits(plan))["rows"]
    }
    assert dataset[wrong["household_id"]]["backchecked"] == "no"
    assert dataset[right["household_id"]]["backchecked"] == "yes"

    again = service.draw_backchecks(da, plan, share=1.0)
    (new,) = again["rows"]
    assert again["redrawn"] == 1 and new["replaces"] == wrong["id"] and new["id"] != wrong["id"]
    assert new["household_id"] == wrong["household_id"] and new["enumerator"] == wrong["enumerator"]
    assert new["cell"] != wrong["cell"]  # its own work area in Connect
    plan = da.plans[plan.id]
    after = service.owner_monitor(plan)["backchecks"]
    assert after["drawn"] == len(rows) and after["same_person"] == []  # replaced, not added
    assert service.draw_backchecks(da, plan, share=1.0)["rows"] == []

    _record(plan, [_visit(new, "someone-else")])
    assert service.owner_monitor(plan)["backchecks"]["revisited"] == 2


def test_a_later_visit_by_somebody_else_makes_the_back_check_count(monkeypatch):
    rows = [{"id": "BC-0001", "household_id": "HH-0001", "enumerator": "ada"}]
    visits = [{"household_id": "BC-0001", "enumerator": w, "answers": {}} for w in ("ada", "bo")]
    valid, same = recurring.split_backcheck_visits(rows, visits)
    assert [v["enumerator"] for v in valid] == ["bo"] and [v["enumerator"] for v in same] == ["ada"]
    # An unknown enumerator is nobody's match.
    assert not recurring.same_person("", "") and not recurring.same_person(None, "")


def test_the_suggestion_defaults_to_the_studys_own_enumerators_and_refuses_the_original(monkeypatch):
    da, plan, rows = _drawn(monkeypatch)
    block = plan.data["followup"]
    names = sorted({r["enumerator"] for r in rows})
    block["recurring"]["assignments"] = {"1": {"batch": 1, "enumerators": names, "plan": {"days": []}}}
    made = service.plan_backcheck_assignment(plan)
    who = {r["id"]: r["enumerator"] for r in rows}
    assert set(made["backcheckers"]) == set(names)
    assert all(r["username"] != who[r["work_area"]] for r in made["connect_rows"])

    alone = names[0]
    with pytest.raises(actions.ActionError, match="somebody else"):
        actions.preview(plan, "assign_backchecks", {"backcheckers": [alone]})
    with pytest.raises(actions.ActionError, match="somebody else"):
        actions.run(da, plan, "assign_backchecks", {"backcheckers": [alone], "assign_in_connect": True})
    assert service.backcheck_assignments(da.plans[plan.id].data["followup"]) == {}


def test_the_organisations_list_names_who_not_to_send_and_nothing_else(monkeypatch):
    da, plan, rows = _drawn(monkeypatch)
    text = service.backcheck_org_csv(rows, {rows[0]["enumerator"]: "Ada Bello"})
    out = list(csv.DictReader(io.StringIO(text)))
    assert list(out[0]) == ["id", "lat", "lon", "do_not_send", "do_not_send_username", "do_by"]
    assert out[0]["do_not_send"] == "Ada Bello" and out[0]["do_not_send_username"] == rows[0]["enumerator"]
    drawn = datetime.fromisoformat(rows[0]["drawn_at"])
    assert (
        timedelta(days=2) <= datetime.fromisoformat(out[0]["do_by"] + "T00:00:00+00:00") - drawn <= timedelta(days=4)
    )
    for r in rows:
        assert r["household_id"] not in text
    for group in ("treated", "screened", "area"):
        assert group not in text


def _rows(n_by_enumerator, day="2026-11-10"):
    """A one-batch key and its finished interviews: ``{enumerator: how many}`` on ``day``."""
    key, done = [], []
    for who, n in n_by_enumerator.items():
        for _ in range(n):
            hid = f"HH-{len(key) + 1:04d}"
            key.append({"id": hid, "quarter": 1, "batch": 1, "lat": 11.0 + len(key) / 1000, "lon": 13.0})
            done.append({"household_id": hid, "enumerator": who, "visited_at": f"{day}T10:00:00+00:00"})
    return key, done


def _draw(key, done, already=(), *, now, share=0.2, draw=1, seed=1):
    already = list(already)
    rows = recurring.draw_backchecks(
        key,
        done,
        already,
        share=share,
        seed=seed,
        start_number=len(already) + 1,
        occupied=set(),
        draw=draw,
        now=datetime.fromisoformat(now + "T20:00:00+00:00"),
    )
    return [{**r, "drawn_at": now + "T20:00:00+00:00"} for r in rows]


@pytest.mark.parametrize("seed", range(8))
def test_every_enumerator_is_checked_every_week_whatever_the_chance(seed):
    key, done = _rows({"ada": 40, "bo": 8, "cy": 1})
    first = _draw(key, done, now="2026-11-11", seed=seed)
    assert {r["enumerator"] for r in first} == {"ada", "bo", "cy"}
    assert len(first) == 10  # 20% of 49: the guarantee is part of the share, not on top of it
    # Again the same week: everybody was checked and nothing new is finished.
    assert _draw(key, done, first, now="2026-11-13", draw=2) == []
    # A week on, each gets one of their new interviews, even past the share.
    more, later = _rows({"ada": 1, "bo": 1}, day="2026-11-18")
    for i, (r, v) in enumerate(zip(more, later)):
        r["id"] = v["household_id"] = f"HH-9{i:03d}"
    second = _draw(key + more, done + later, first, now="2026-11-19", draw=2)
    assert {r["household_id"] for r in second} == {"HH-9000", "HH-9001"}
    # Nobody works: a week later there is nothing recent to check, and nothing is drawn.
    assert _draw(key + more, done + later, first + second, now="2026-12-10", draw=3) == []


def test_recent_interviews_are_drawn_before_older_ones():
    key, done = _rows({"ada": 20})
    for v in done[:10]:
        v["visited_at"] = "2026-11-02T10:00:00+00:00"
    drawn = _draw(key, done, now="2026-11-11", share=0.4)
    assert len(drawn) == 8 and {r["household_id"] for r in drawn} <= {v["household_id"] for v in done[10:]}
    # The share still comes first: older ones are taken when the recent ones run out.
    assert len(_draw(key, done, now="2026-11-11", share=0.6)) == 12


def test_a_draw_does_not_wait_for_the_batch_to_end_and_is_due_in_three_field_days(monkeypatch):
    da, plan = _recurring_plan(monkeypatch)
    visits = _record_survey(plan, completion=0.5)
    assert len(visits) < len(service.issued_key_rows(plan.data["followup"]))
    rows = service.draw_backchecks(da, plan)["rows"]
    assert rows
    due = recurring.backcheck_due({"drawn_at": "2026-11-12T20:00:00+00:00"})  # a Thursday; Sunday is skipped
    assert f"{due:%Y-%m-%d}" == "2026-11-16"


def test_the_monitor_says_when_the_next_draw_is_due():
    key, done = _rows({"ada": 5})
    assert recurring.next_draw(done, []) == {"since_last": 5, "draw_by": "2026-11-13"}
    first = _draw(key, done, now="2026-11-11")
    assert recurring.next_draw(done, first) == {"since_last": 0, "draw_by": None}


def test_a_share_given_once_is_kept_for_later_draws(monkeypatch):
    da, plan = _recurring_plan(monkeypatch)
    _record_survey(plan)
    actions.run(da, plan, "draw_backchecks", {"share": 0.5})
    plan = da.plans[plan.id]
    assert plan.data["followup"]["recurring"]["config"]["backcheck_share"] == 0.5
    assert "50%" in actions.preview(plan, "draw_backchecks", check_connect=False)["summary"]
    for bad in (0, 20, "some"):
        with pytest.raises(actions.ActionError, match="share"):
            actions.preview(plan, "draw_backchecks", {"share": bad}, check_connect=False)


def test_the_flag_is_over_ten_percent_and_the_next_step_weighs_the_answers():
    step = recurring.backcheck_next_step
    assert step(0.10, 100) is None and step(None, 0) is None
    assert step(1.0, 3) == "Check more of their interviews"  # one household is not evidence
    assert [step(d, 40) for d in (0.12, 0.25, 0.5)] == [
        "Warn, then check more",
        "Re-visit one together, check 3 more",
        "Redo those interviews, check the rest",
    ]
    rows = [{"id": f"BC-{i}", "household_id": f"HH-{i}", "enumerator": "ada"} for i in range(8)]
    answers = {"reached": "yes", "child_under5": "yes"}
    visits = [
        {"household_id": f"BC-{i}", "answers": {**answers, "child_under5": "no" if i == 0 else "yes"}}
        for i in range(8)
    ]
    survey_by_id = {f"HH-{i}": {"answers": answers} for i in range(8)}
    (ada,) = recurring.backcheck_agreement(rows, survey_by_id, visits)["enumerators"]
    assert ada["overall"]["share"] == 7 / 8 and ada["flag"] is True  # 12.5%: over 10%, under the old 15%


def test_people_named_to_do_only_back_checks_are_kept_and_others_are_pointed_out(monkeypatch):
    da, plan, rows = _drawn(monkeypatch)
    block = plan.data["followup"]
    names = sorted({r["enumerator"] for r in rows})
    block["recurring"]["assignments"] = {"1": {"batch": 1, "enumerators": names, "plan": {"days": []}}}
    asked = actions.preview(plan, "assign_backchecks", check_connect=False)["summary"]
    assert "also do interviews" in asked and "only do back checks" in asked

    actions.run(da, plan, "assign_backchecks", {"backcheckers": ["checker-a", "checker-b"]})
    plan = da.plans[plan.id]
    again = actions.preview(plan, "assign_backchecks", check_connect=False)
    assert again["backcheckers"] == ["checker-a", "checker-b"] and "also do interviews" not in again["summary"]

    swap = next(n for n in names if n != rows[0]["enumerator"])
    _record(plan, [_visit(rows[0], swap), _visit(rows[1], "checker-a")])
    bc = service.owner_monitor(plan)["backchecks"]
    assert bc["by_interviewers"] == 1 and bc["revisited"] == 2  # still counted, only pointed out


# --- what the organisation did in Connect --------------------------------------------------------


def _with_backchecks(monkeypatch, fake, holders):
    monkeypatch.setattr(service, "worker_names", lambda block, token: {"ada": "Ada Bello"})
    da, plan = _study(monkeypatch)
    key = plan.data["followup"]["key"]
    plan.data["followup"]["backcheck_key"] = [
        {
            "id": f"BC-000{i}",
            "household_id": key[i]["id"],
            "enumerator": "ada",
            "lat": 12.0 + i / 1000,
            "lon": 7.0,
            "cell": [70000 + i, 120000],
            "draw": 1,
            "batch": 1,
            "quarter": 1,
        }
        for i, _ in enumerate(holders, 1)
    ]
    expected = actions._expected_points(plan, plan.data["followup"], "backcheck")
    for i, who in enumerate(holders, 1):
        fake.add_area(f"BC-000{i}", username=who, centroid=expected[f"BC-000{i}"])
        if who:
            fake.areas[f"BC-000{i}"]["status"] = "NOT_VISITED"
    return da, plan


def test_labs_checks_the_organisations_assignment_and_takes_back_the_original(monkeypatch, connect):  # noqa: F811
    da, plan = _with_backchecks(monkeypatch, connect, ["ADA", "bo", None])
    shown = actions.preview(plan, "check_backcheck_assignment", connect=_as_me())
    assert [r["status"] for r in shown["assignments"]] == ["original", "ok", "unassigned"]
    assert not any(r["visited"] for r in shown["assignments"])
    assert shown["assignments"][0]["do_not_send"] == "Ada Bello"
    assert shown["take_back"] == ["BC-0001"] and shown["can_run"] is True and connect.writes() == []

    done = actions.run(da, plan, "check_backcheck_assignment", connect=_as_me())
    assert done["taken_back"] == 1
    held = {a["slug"]: a["username"] for a in connect.areas.values()}
    assert not held["BC-0001"] and held["BC-0002"] == "bo"
    assert actions.preview(plan, "check_backcheck_assignment", connect=_as_me())["can_run"] is False


def test_the_suggestion_is_not_assigned_in_connect_unless_asked(monkeypatch, connect):  # noqa: F811
    da, plan = _with_backchecks(monkeypatch, connect, [None, None])
    done = actions.run(da, plan, "assign_backchecks", {"backcheckers": ["bo", "cy"]}, connect=_as_me())
    assert done["connect_assignment"]["assigned_in_connect"] is False and connect.writes() == []
    assert "organisation" in done["handoff"]
