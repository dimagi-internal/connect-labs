"""Training, a second pass, stock-outs and pay around a simulated campaign's round of visits.

THIS REPOSITORY IS PUBLIC. Every worker, place and figure here is invented.
"""

import copy
import datetime as dt
import json
from decimal import Decimal

import pytest

from connect_labs.labs.synthetic.campaign_steps import ItemSupply, apply_steps, parse_steps, undo
from connect_labs.labs.synthetic.generator.fixtures.person_names import PersonNamesConfig
from connect_labs.labs.synthetic.transplant import parse_spec
from connect_labs.labs.synthetic.transplant_resolve import _group_work_areas

NOTE = "assumption"
SECOND = {"start_date": "2026-12-10", "days": 2, "max_visits_per_worker_day": 4, "found_share": 1.0, "note": NOTE}
TRAINING = {
    "modules": [{"name": "One"}, {"name": "Two"}],
    "passing_score": 80,
    "first_try_pass_share": 0.5,
    "ends_days_before": 2,
    "days": 2,
    "note": NOTE,
}
PAY = {"amount_per_visit": "1.50", "currency": "USD", "pay_dates": ["2026-12-08", "2026-12-20"], "note": NOTE}


def _areas(expected, group="g1", at=0):
    def cell(i):
        x = 45 + at + i * 0.002
        return {"type": "Polygon", "coordinates": [[[x, 2], [x + 4e-4, 2], [x + 4e-4, 2.0004], [x, 2.0004], [x, 2]]]}

    rows = [
        {
            "name": f"{group}{i}",
            "geometry": cell(i),
            "source": f"{group}{i}",
            "workers": None,
            "group": group,
            "expected": e,
        }
        for i, e in enumerate(expected)
    ]
    return _group_work_areas(rows, plan_label="microplan 1", plan_name="P")


def _visit(n, worker="w1", day="2026-12-05", area=0, at=0, **extra):
    gps = f"2.000200 {45.0002 + at + area * 0.002:.6f} 480 6"
    return {
        "id": n,
        "username": worker,
        "entity_id": f"c{n}",
        "entity_name": f"Beneficiary {n}",
        "visit_date": day,
        "date_created": f"{day}T09:00:00+00:00",
        "status": "approved",
        "location": gps,
        "images": [{"blob_id": "x"}],
        "form_json": {
            "metadata": {"location": gps},
            "form": {"on": day, "dob": "2024-12-05", "sex": "male", "used": 1},
        },
        **extra,
    }


def _fixtures(visits):
    workers = sorted({v["username"] for v in visits})
    return {
        "opportunity": {"currency": "KES", "payment_units": []},
        "user_visits": visits,
        "user_data": [{"username": w, "name": w, "archetype": "steady"} for w in workers],
    }


def _supply(handed, item_id=7):
    return ItemSupply(
        item_id,
        "Co-pack",
        {w: [(dt.date.fromisoformat(d), Decimal(q)) for d, q in rows] for w, rows in handed.items()},
        lambda form_json: Decimal(form_json["form"].get("used") or 0),
    )


def test_a_second_pass_fills_the_areas_the_plan_says_are_short():
    # Area 0 has its two children, area 1 one of three, area 2 none of two.
    fixtures = _fixtures([_visit(1), _visit(2), _visit(3, area=1)])
    names = PersonNamesConfig(locale="so", child_paths=["form.child"], sex_paths=["form.sex"])
    result = apply_steps(fixtures, parse_steps({"second_pass": SECOND}), seed=1, areas=_areas([2, 3, 2]), names=names)
    report = result.report["second_pass"]
    assert (report["children_missing_before"], report["visits"], report["workers"]) == (4, 4, 1)
    assert (report["before"]["reached_in_full"], report["after"]["reached_in_full"]) == (1, 3)
    new = [v for v in fixtures["user_visits"] if v["visit_date"] >= "2026-12-10"]
    assert len(new) == 4 and len({v["id"] for v in fixtures["user_visits"]}) == 7
    assert {v["entity_id"] for v in new}.isdisjoint({"c1", "c2", "c3"})
    child = new[0]
    # The answers moved to the new day together, so the child is as old as the one they were drawn from.
    assert child["form_json"]["form"]["on"] == child["visit_date"] == "2026-12-10"
    assert child["form_json"]["form"]["dob"] == "2024-12-10"
    assert child["form_json"]["metadata"]["location"] == child["location"]
    assert child["form_json"]["form"]["child"] and child["images"] == []
    assert fixtures["user_data"][0]["last_active"] == "2026-12-10"


def test_a_second_pass_stops_at_the_days_and_the_daily_cap():
    fixtures = _fixtures([_visit(1)])
    result = apply_steps(fixtures, parse_steps({"second_pass": SECOND}), seed=1, areas=_areas([1, 30]))
    assert result.report["second_pass"]["visits"] == 8
    days = [v["visit_date"] for v in fixtures["user_visits"][1:]]
    assert (days.count("2026-12-10"), days.count("2026-12-11")) == (4, 4)


def test_workers_return_to_their_own_group_and_an_unstaffed_group_is_said_so():
    areas = _areas([2], "g1") + _areas([2], "g2", at=1) + _areas([2], "g3", at=2)
    fixtures = _fixtures([_visit(1), _visit(2, worker="w2", at=1)])
    report = apply_steps(fixtures, parse_steps({"second_pass": SECOND}), seed=1, areas=areas).report["second_pass"]
    assert (report["visits"], report["workers"], report["work_areas_with_no_worker"]) == (2, 2, 1)
    assert report["after"]["not_reached"] == 1


def test_a_second_pass_cannot_overlap_the_first_or_go_without_a_plan():
    with pytest.raises(ValueError, match="visits run to"):
        apply_steps(_fixtures([_visit(1, day="2026-12-10")]), parse_steps({"second_pass": SECOND}), seed=1)
    with pytest.raises(ValueError, match="microplan"):
        apply_steps(_fixtures([_visit(1)]), parse_steps({"second_pass": SECOND}), seed=1, areas=[])


def test_a_worker_with_nothing_left_stops_until_the_next_handout():
    visits = [_visit(n, day=f"2026-12-{4 + n:02d}") for n in range(1, 7)]
    supply = _supply({"w1": [("2026-12-04", "2"), ("2026-12-09", "1")]})
    fixtures = _fixtures(visits)
    result = apply_steps(fixtures, parse_steps({"stock_outs": {}}), seed=1, supplies=[supply])
    # Two used on the 5th and 6th; out on the 7th and 8th; one more on the 9th; out again on the 10th.
    assert [v["visit_date"][-2:] for v in fixtures["user_visits"]] == ["05", "06", "09"]
    report = result.report["stock_outs"]
    assert (report["workers_ran_out"], report["visits_lost"]) == (1, 3)
    assert [(o["from"], o["visits_lost"]) for o in report["stock_outs"]] == [("2026-12-07", 2), ("2026-12-10", 1)]


def test_a_child_who_needs_nothing_is_not_visited_by_a_worker_who_is_out():
    visits = [_visit(1), _visit(2, day="2026-12-06"), _visit(3, day="2026-12-07")]
    visits[2]["form_json"]["form"]["used"] = 0
    fixtures = _fixtures(visits)
    apply_steps(fixtures, parse_steps({"stock_outs": {}}), seed=1, supplies=[_supply({"w1": [("2026-12-04", "1")]})])
    assert [v["id"] for v in fixtures["user_visits"]] == [1]


def test_workers_go_back_for_the_children_a_stock_out_cost():
    visits = [_visit(n, day=f"2026-12-{4 + n:02d}") for n in range(1, 4)]
    supply = _supply({"w1": [("2026-12-04", "1"), ("2026-12-10", "1")]})
    fixtures = _fixtures(visits)
    steps = parse_steps({"second_pass": SECOND, "stock_outs": {}})
    report = apply_steps(fixtures, steps, seed=1, areas=_areas([3]), supplies=[supply]).report
    # All three planned children were reached before stock ran out on the 6th; two are missing again.
    assert report["second_pass"]["children_missing_before"] == report["second_pass"]["visits"] == 2
    # One on hand for the two found: the second stop is counted with the first.
    assert [v["visit_date"][-2:] for v in fixtures["user_visits"]] == ["05", "10"]
    assert (report["stock_outs"]["workers_ran_out"], report["stock_outs"]["visits_lost"]) == (1, 3)


def test_a_worker_never_handed_an_item_does_not_run_out_of_it():
    fixtures = _fixtures([_visit(1), _visit(2, worker="w2")])
    apply_steps(fixtures, parse_steps({"stock_outs": {}}), seed=1, supplies=[_supply({"w1": [("2026-12-04", "5")]})])
    assert len(fixtures["user_visits"]) == 2


def test_everyone_is_trained_and_passes_before_the_first_visit():
    fixtures = _fixtures([_visit(n, worker=f"w{n}") for n in range(1, 5)])
    report = apply_steps(fixtures, parse_steps({"training": TRAINING}), seed=1).report["training"]
    assert (report["passed_first_time"], report["passed_second_time"]) == (2, 2)
    assert len(fixtures["completed_module"]) == 8 and len(fixtures["assessment"]) == 6
    for row in fixtures["user_data"]:
        assert row["date_learn_started"] == "2026-12-02" and row["completed_learn_date"][:10] < "2026-12-05"
        last = [a for a in fixtures["assessment"] if a["username"] == row["username"]][-1]
        assert last["passed"] and last["score"] >= 80


def test_each_pay_day_pays_the_approved_visits_since_the_last():
    visits = [_visit(1), _visit(2, day="2026-12-09"), _visit(3, day="2026-12-09", status="rejected")]
    fixtures = _fixtures(visits)
    report = apply_steps(fixtures, parse_steps({"payments": PAY}), seed=1).report["payments"]
    assert [(p["date_paid"], p["amount"]) for p in fixtures["payment"]] == [
        ("2026-12-08", "1.50"),
        ("2026-12-20", "1.50"),
    ]
    assert report["earned"] == report["paid"] == "3.00"
    assert fixtures["user_data"][0]["payment_accrued"] == 3.0 and fixtures["opportunity"]["currency"] == "USD"


def test_a_visit_over_the_payment_limit_is_not_paid():
    fixtures = _fixtures([_visit(1), _visit(2, status="over_limit"), _visit(3, status="rejected")])
    report = apply_steps(fixtures, parse_steps({"payments": PAY}), seed=1).report["payments"]
    assert (report["approved_visits"], report["paid"]) == (1, "1.50")


def test_steps_give_the_same_result_again_and_none_puts_everything_back():
    steps = parse_steps({"second_pass": SECOND, "stock_outs": {}, "training": TRAINING, "payments": PAY})
    original = _fixtures([_visit(n, day=f"2026-12-{4 + n:02d}") for n in range(1, 4)])
    areas, supplies = _areas([4, 3]), [_supply({"w1": [("2026-12-04", "2"), ("2026-12-10", "2")]})]
    fixtures = copy.deepcopy(original)
    once = apply_steps(fixtures, steps, seed=9, areas=areas, supplies=supplies)
    first = copy.deepcopy(fixtures)
    assert once.report["stock_outs"]["visits_lost"] > 1 and once.report["second_pass"]["visits"]
    again = apply_steps(fixtures, steps, seed=9, areas=areas, supplies=supplies, state=once.state)
    assert fixtures == first and again.report == once.report
    undo(fixtures, again.state)
    assert fixtures["user_visits"] == original["user_visits"] and fixtures["opportunity"] == original["opportunity"]
    assert fixtures["payment"] == [] and "payment_accrued" not in fixtures["user_data"][0]


@pytest.mark.parametrize(
    "steps", [{"second_pass": {**SECOND, "note": ""}}, {"payments": {**PAY, "rate": 1}}, {"third_pass": {}}]
)
def test_a_step_says_where_its_figures_come_from_and_nothing_unknown(steps):
    with pytest.raises(ValueError, match="steps"):
        parse_steps(steps)
    spec = {
        "target_app": {"domain": "d", "app_id": "a"},
        "clones": [{"name": "Partner A", "areas": [{"microplan": {"program_id": 1, "plan_id": 2}}], "steps": steps}],
    }
    with pytest.raises(ValueError, match="Partner A"):
        parse_spec(spec)


# --- ordinary trouble ---------------------------------------------------------------


def _events(**events):
    return parse_steps({"field_events": {"note": NOTE, **events}})


def _days(fixtures, worker="w1"):
    return [v["visit_date"][-2:] for v in fixtures["user_visits"] if v["username"] == worker]


def test_a_rained_off_day_is_made_up_later_and_nobody_works_on_a_day_off():
    # 4 December 2026 is a Friday: nobody works on it, or on the 11th.
    visits = [_visit(n, day=d) for n, d in enumerate(["2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10"], 1)]
    fixtures = _fixtures(
        visits + [_visit(9, worker="w2", day="2026-12-07"), _visit(10, worker="w2", day="2026-12-12")]
    )
    report = apply_steps(fixtures, _events(rain=["2026-12-09"]), seed=1).report["field_events"]
    assert _days(fixtures) == ["07", "08", "10", "12"]
    assert _days(fixtures, "w2") == ["07", "12"]  # a gap in their own round takes nothing with it
    assert (report["visits_moved_later"], report["visits_not_made"], report["last_day"]) == (2, 0, "2026-12-12")
    moved = next(v for v in fixtures["user_visits"] if v["id"] == 3)
    assert moved["form_json"]["form"]["on"] == "2026-12-10" and moved["date_created"].startswith("2026-12-10")


def test_a_round_that_must_stop_loses_the_visits_pushed_past_its_last_day():
    fixtures = _fixtures([_visit(n, day=f"2026-12-{6 + n:02d}") for n in range(1, 4)])
    report = apply_steps(fixtures, _events(rain=["2026-12-08"], last_day="2026-12-09"), seed=1).report["field_events"]
    assert _days(fixtures) == ["07", "09"] and report["visits_not_made"] == 1


def test_a_colleague_covers_some_of_a_sick_worker_and_the_rest_waits():
    fixtures = _fixtures([_visit(n) for n in (1, 2, 3)] + [_visit(4, day="2026-12-06"), _visit(5, worker="w2")])
    sick = {"worker": "w1", "from": "2026-12-05", "to": "2026-12-05", "covered_by": "w2", "cover_visits_per_day": 2}
    report = apply_steps(fixtures, _events(sick=[sick]), seed=1).report["field_events"]
    assert (report["sick"][0]["visits_covered"], report["sick"][0]["visits_waiting"]) == (2, 1)
    assert _days(fixtures, "w2") == ["05"] * 3 and "05" not in _days(fixtures)


def test_a_late_phone_changes_when_visits_arrive_not_when_they_were_made():
    review = {"review_created_on": "2026-12-05T10:30:00+00:00"}
    fixtures = _fixtures([_visit(1, **review), _visit(2, day="2026-12-06")])
    late = {"worker": "w1", "from": "2026-12-05", "to": "2026-12-05", "synced": "2026-12-08"}
    apply_steps(fixtures, _events(late_sync=[late]), seed=1)
    visit = next(v for v in fixtures["user_visits"] if v["id"] == 1)
    assert visit["visit_date"] == "2026-12-05"
    assert (visit["date_created"], visit["review_created_on"]) == (
        "2026-12-08T09:00:00+00:00",
        "2026-12-08T10:30:00+00:00",
    )


CUT = {"worker": "w1", "from": "2026-12-06", "share": 1.0, "found_on": "2026-12-07"}


def test_made_up_visits_share_a_spot_are_rejected_unpaid_and_gone_back_for():
    visits = [_visit(1), _visit(2, day="2026-12-06"), _visit(3, day="2026-12-06", area=1), _visit(4, day="2026-12-07")]
    fixtures = _fixtures(visits + [_visit(5, worker="w2"), _visit(6, worker="w2")])
    steps = parse_steps(
        {"field_events": {"note": NOTE, "corner_cutter": [CUT]}, "second_pass": SECOND, "payments": PAY}
    )
    report = apply_steps(fixtures, steps, seed=1, areas=_areas([4, 1])).report
    cutter = report["field_events"]["corner_cutter"][0]
    assert (cutter["made_up_and_rejected"], cutter["visits_not_made"]) == (2, 1)
    invented = [v for v in fixtures["user_visits"] if v["id"] in (2, 3)]
    assert len({v["location"] for v in invented}) == 1
    assert {v["status"] for v in invented} == {"rejected"}
    assert all(v["flag_reason"]["flags"][0][0] == "location" and v["flagged"] for v in invented)
    # Three honest visits stand, all in the first area; the two invented children were never seen.
    assert report["second_pass"]["before"]["planned_visits_met"] == 3
    assert report["second_pass"]["children_missing_before"] == 2
    assert {v["username"] for v in fixtures["user_visits"] if v["visit_date"] >= "2026-12-10"} == {"w2"}
    assert sum(float(p["amount"]) for p in fixtures["payment"] if p["username"] == "w1") == 1.5


def test_a_worker_who_comes_back_makes_the_rest_of_their_visits_late():
    fixtures = _fixtures([_visit(1), _visit(2, day="2026-12-06"), _visit(3, day="2026-12-07")])
    apply_steps(fixtures, _events(corner_cutter=[{**CUT, "back_on": "2026-12-12"}]), seed=1)
    assert _days(fixtures) == ["05", "06", "12"]


def test_trouble_is_taken_back_exactly_even_with_the_other_steps():
    visits = [_visit(n, day=f"2026-12-{4 + n:02d}", worker=w) for w in ("w1", "w2") for n in range(1, 6)]
    for i, v in enumerate(visits):
        v["id"] = i + 1
    fixtures = _fixtures(visits)
    as_generated = copy.deepcopy(fixtures["user_visits"])
    events = {
        "note": NOTE,
        "rain": ["2026-12-06"],
        "sick": [
            {"worker": "w2", "from": "2026-12-07", "to": "2026-12-08", "covered_by": "w1", "cover_visits_per_day": 1}
        ],
        "late_sync": [{"worker": "w2", "from": "2026-12-05", "to": "2026-12-05", "synced": "2026-12-07"}],
        "corner_cutter": [{**CUT, "found_on": "2026-12-08"}],
        "last_day": "2026-12-09",
    }
    steps = {"field_events": events, "second_pass": {**SECOND, "start_date": "2026-12-15"}, "payments": PAY}
    supply = _supply({"w1": [("2026-12-04", "2")]})
    steps["stock_outs"] = {}
    first = apply_steps(fixtures, parse_steps(steps), seed=1, areas=_areas([9]), supplies=[supply])
    once = copy.deepcopy(fixtures)
    # The state is stored as JSON between calls.
    state = json.loads(json.dumps(first.state))
    again = apply_steps(fixtures, parse_steps(steps), seed=1, areas=_areas([9]), supplies=[supply], state=state)
    assert all(fixtures[k] == once[k] for k in ("user_visits", "payment", "user_data", "completed_works"))
    assert again.report == first.report and again.state == first.state
    undo(fixtures, json.loads(json.dumps(again.state)))
    key = lambda v: v["id"]  # noqa: E731
    assert sorted(fixtures["user_visits"], key=key) == sorted(as_generated, key=key)


@pytest.mark.parametrize(
    "events, why",
    [
        ({}, "no event"),
        ({"sick": [{"worker": "w1", "from": "2026-12-06", "to": "2026-12-05"}]}, "before"),
        ({"sick": [{"worker": "w1", "from": "2026-12-05", "to": "2026-12-05", "covered_by": "w2"}]}, "go together"),
        ({"corner_cutter": [{**CUT, "found_on": "2026-12-06"}]}, "after"),
    ],
)
def test_trouble_that_cannot_happen_is_refused(events, why):
    with pytest.raises(ValueError, match=why):
        _events(**events)


def test_trouble_names_workers_who_are_there_and_nobody_cuts_corners_on_day_one():
    with pytest.raises(ValueError, match="w9"):
        apply_steps(_fixtures([_visit(1)]), _events(corner_cutter=[{**CUT, "worker": "w9"}]), seed=1)
    with pytest.raises(ValueError, match="first day"):
        apply_steps(_fixtures([_visit(1, day="2026-12-06")]), _events(corner_cutter=[CUT]), seed=1)
