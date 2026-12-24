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
        timedelta(days=4) <= datetime.fromisoformat(out[0]["do_by"] + "T00:00:00+00:00") - drawn <= timedelta(days=7)
    )
    for r in rows:
        assert r["household_id"] not in text
    for group in ("treated", "screened", "area"):
        assert group not in text


def test_a_batch_is_drawn_only_when_its_interviewing_is_over(monkeypatch):
    da, plan = _recurring_plan(monkeypatch)
    visits = _record_survey(plan, completion=0.5)
    assert len(visits) < len(service.issued_key_rows(plan.data["followup"]))
    early = service.draw_backchecks(da, plan)
    assert early["rows"] == [] and [w["batch"] for w in early["waiting"]] == [1]
    shown = actions.preview(plan, "draw_backchecks", check_connect=False)
    assert early["waiting"][0]["last_day"] in shown["summary"]
    # The last field day has come: drawn although some households were never visited.
    last = datetime.fromisoformat(early["waiting"][0]["last_day"] + "T12:00:00+00:00")
    assert service.draw_backchecks(da, plan, at=last)["rows"]


def test_the_next_batch_going_out_ends_the_one_before(monkeypatch):
    da, plan = _recurring_plan(monkeypatch)
    _record_survey(plan, completion=0.5)
    service.issue_next_batch(da, plan)
    drawn = service.draw_backchecks(da, da.plans[plan.id])
    assert {r["batch"] for r in drawn["rows"]} == {1} and [w["batch"] for w in drawn["waiting"]] == [2]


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
