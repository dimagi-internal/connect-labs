"""Where visits were recorded (semantic/visit_locations.py), one rule at a time.

Rows carry the visit-level pipeline's field names, as the snapshot builder hands them
over. Positions are metres north of a point on the equator, where 1 degree of latitude
is 111,195 m on the sphere the module uses.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from connect_labs.semantic import visit_locations as vl

REG, VISIT, OTHER = "x/reg", "x/visit", "x/other"
AS_OF = "2026-12-20"
T0 = datetime(2026, 12, 1, 8, 0)


def spec(**over):
    group = {"name": "A", "opportunities": [1, 2], "tz_hours": 0, **over.pop("group", {})}
    return {
        "pipeline": "location_visits",
        "registration_xmlns": REG,
        "visit_xmlns": [VISIT],
        "min_checked": 1,
        "groups": [group],
        **over,
    }


def at(metres):
    return f"{0.5 + metres / 111_195:.9f} 32.0 1100 5"


_ids = iter(range(10**9))


def form(baby="b1", metres: float | None = 0, day=0, minute=0, un="w1", opp=1, reg=False, **f):
    row = {
        "form_id": f"f{next(_ids):09d}",
        "username": un,
        "opportunity_id": opp,
        "xmlns": REG if reg else VISIT,
        "time_start_raw": (T0 + timedelta(days=day, minutes=minute)).isoformat() + "Z",
        "location_raw": None if metres is None else at(metres),
        "main_case_id": f"mother-{baby}" if reg else baby,
        "sub0_case_id": baby if reg else None,
        "sub0_case_type": "child" if reg else None,
    }
    row.update(f)
    return row


def settled(baby, metres, day=0, n=4, **f):
    """n visits at one place on consecutive days: gives the baby its usual place."""
    return [form(baby, metres, day=day + i, minute=600, **f) for i in range(n)]


def run(rows, as_of=AS_OF, **over):
    return vl.compute(rows, as_of=as_of, spec=spec(**over))["groups"][0]


def worker(rows, period="cumulative", un="w1", **over):
    return {w["username"]: w for w in run(rows, **over)[period]}[un]


# ── Usual place, and visits away from it ─────────────────────────────────────


def test_a_visit_away_beside_the_household_recorded_before_it():
    rows = settled("b1", 0) + settled("b2", 5000, un="w2")
    rows += [form("b2", 5000, day=10, minute=0), form("b1", 5000, day=10, minute=60)]
    w = worker(rows)
    assert (w["atOther"], w["awayAlone"]) == (1, 0)


def test_a_visit_away_beside_the_household_recorded_after_it():
    rows = settled("b1", 0) + settled("b2", 5000, un="w2")
    rows += [form("b1", 5000, day=10, minute=0), form("b2", 5000, day=10, minute=60)]
    assert worker(rows)["atOther"] == 1


def test_a_visit_away_with_no_household_near_is_counted_apart():
    rows = settled("b1", 0) + settled("b2", 5000, un="w2")
    rows += [form("b2", 5000, day=10, minute=0), form("b1", 5201, day=10, minute=60)]
    w = worker(rows)
    assert (w["atOther"], w["awayAlone"]) == (0, 1)


def test_the_neighbour_is_the_household_not_the_row():
    """Two forms in a row for b1: the second still looks past the first to b2."""
    rows = settled("b1", 0) + settled("b2", 5000, un="w2")
    rows += [form("b2", 5000, day=10), form("b1", 5000, day=10, minute=60), form("b1", 5000, day=10, minute=90)]
    assert worker(rows)["atOther"] == 2


def test_a_neighbour_on_another_day_or_by_another_worker_does_not_count():
    rows = settled("b1", 0) + settled("b2", 5000, un="w2")
    rows += [form("b2", 5000, day=9), form("b1", 5000, day=10), form("b2", 5000, day=10, minute=5, un="w2")]
    w = worker(rows)
    assert (w["atOther"], w["awayAlone"]) == (0, 1)


@pytest.mark.parametrize("metres, away", [(99, 0), (101, 1)])
def test_away_is_more_than_100_m(metres, away):
    assert worker(settled("b1", 0) + [form("b1", metres, day=10)])["awayAlone"] == away


def test_the_first_visit_is_not_checked_and_does_not_set_the_usual_place():
    rows = [form("b1", 9000, reg=True)] + settled("b1", 0, day=1)
    w = worker(rows)
    assert (w["located"], w["checked"], w["awayAlone"]) == (5, 4, 0)


def test_visit_number_1_is_a_first_visit_even_after_the_registration():
    rows = [form("b1", 0, reg=True), form("b1", 0, day=1, visit_number_raw="1")] + settled("b1", 0, day=2, n=2)
    assert worker(rows)["checked"] == 2


def test_a_baby_with_two_located_visits_is_not_checked():
    w = worker(settled("b1", 0, n=2) + [form("b1", None, day=5)])
    assert (w["forms"], w["located"], w["checked"], w["scored"]) == (3, 2, 0, False)


# ── The report date ──────────────────────────────────────────────────────────


def test_a_later_visit_never_changes_an_earlier_report():
    before = settled("b1", 0) + settled("b2", 5000, un="w2")
    before += [form("b2", 5000, day=10, minute=0), form("b1", 5000, day=10, minute=60)]
    later = settled("b1", 5000, day=20, n=12) + [form("b9", 5000, day=20, minute=1, caregiver_case_id="c")]
    assert run(before, as_of="2026-12-11") == run(before + later, as_of="2026-12-11")
    assert run(before, as_of="2026-12-31") != run(before + later, as_of="2026-12-31")


def test_the_report_date_is_a_local_day():
    rows = settled("b1", 0) + [form("b1", 0, time_start_raw="2026-12-20T21:30:00.000000Z")]
    assert worker(rows)["forms"] == 5
    assert worker(rows, group={"tz_hours": 3})["forms"] == 4


def test_the_window_counts_its_visits_against_the_whole_history():
    """The usual place comes from before the window; only the window's visit is counted."""
    rows = settled("b1", 0, day=-60) + [form("b1", 5000, day=10)]
    out = run(rows)
    assert [(w["checked"], w["awayAlone"]) for w in out["window"]] == [(1, 1)]
    assert [(w["checked"], w["awayAlone"]) for w in out["cumulative"]] == [(4, 1)]


def test_the_window_is_28_days_with_the_report_date():
    out = vl.compute([], as_of=AS_OF, spec=spec())
    assert out["window"] == {"start": "2026-11-23", "end": "2026-12-20", "days": 28}


# ── Quick switches and the busiest spot ──────────────────────────────────────


@pytest.mark.parametrize("seconds, quick", [(599, 1), (600, 0)])
def test_quick_is_under_ten_minutes(seconds, quick):
    rows = settled("b1", 0) + [form("b2", 0, day=10), form("b1", 0, day=10, minute=seconds / 60)]
    w = worker(rows)
    assert (w["quick"], w["quickOf"]) == (quick, 2)


def test_two_forms_for_one_household_are_not_a_quick_switch():
    rows = settled("b1", 0) + [form("b1", 0, day=10), form("b1", 0, day=10, minute=2)]
    assert worker(rows)["quick"] == 0


def test_the_busiest_spot_is_centred_on_a_visit():
    """0, 80 and 160 m: from the middle visit all three are within 100 m."""
    rows = settled("b1", 0) + [form("b2", 80), form("b3", 160), form("b4", 900)]
    w = worker(rows)
    assert (w["spot"], w["located"], w["pctSpot"]) == (6, 7, 85.7)


# ── Households and twins ─────────────────────────────────────────────────────


def _shared(**f):
    return settled("b1", 0) + [form("b1", 0, day=9, reg=True, **f), form("b2", 0, day=9, reg=True, **f)]


def test_one_caregiver_is_one_household():
    assert worker(_shared(caregiver_case_id="c1"))["multiples"] == 2


def test_name_and_phone_stand_in_where_the_app_has_no_caregiver_case():
    keys = {"mother_name_key": "n", "mother_phone_key": "p"}
    assert worker(_shared(**keys))["multiples"] == 2
    assert worker(_shared(mother_name_key="n"))["multiples"] == 0
    mixed = settled("b1", 0) + [
        form("b1", 0, day=9, reg=True, caregiver_case_id="c1", **keys),
        form("b2", 0, day=9, reg=True, caregiver_case_id="c2", **keys),
    ]
    assert worker(mixed)["multiples"] == 0
    assert worker(mixed, group={"no_caregiver_opportunities": [1]})["multiples"] == 2


@pytest.mark.parametrize("status, n", [("2/2", 1), ("1 / 3", 1), ("1/1", 0), (None, 0)])
def test_a_baby_registered_as_a_multiple(status, n):
    assert worker(settled("b1", 0) + [form("b1", 0, day=-1, reg=True, reg_status=status)])["multiples"] == n


# ── Which rows count, and for whom ───────────────────────────────────────────


def test_a_persons_two_accounts_are_one_worker():
    rows = settled("b1", 0) + settled("b2", 0, un="w1-old")
    out = run(rows, group={"same_person": {"w1-old": "w1"}})
    assert [(w["username"], w["forms"]) for w in out["cumulative"]] == [("w1", 8)]


def test_other_forms_other_opportunities_and_repeats_are_left_out():
    rows = settled("b1", 0)
    rows += [dict(rows[0]), form("b1", 0, xmlns=OTHER), form("b1", 0, opp=7), form("b1", 0, time_start_raw=None)]
    assert worker(rows)["forms"] == 4


@pytest.mark.parametrize("value", ["", None, "0 0 0 0", "95 32", "1e1 32", "abc 32", "12.5"])
def test_an_unusable_position_counts_as_a_form_but_not_as_located(value):
    w = worker(settled("b1", 0) + [form("b1", 0, day=10, location_raw=value)])
    assert (w["forms"], w["located"]) == (5, 4)


def test_forms_with_no_case_are_not_one_baby():
    rows = settled("b1", 0) + [form(None, 0, day=i, main_case_id=None) for i in range(5)]
    assert worker(rows)["checked"] == 3


def test_below_the_minimum_a_worker_has_counts_but_no_percentages():
    w = worker(settled("b1", 0), min_checked=4)
    assert not w["scored"]
    assert w["checked"] == 3
    assert not [k for k in w if k.startswith("pct")]


def test_no_position_is_stored():
    assert "0.5" not in str(run(settled("b1", 0)))


# ── The spec ─────────────────────────────────────────────────────────────────


def test_a_full_spec_is_accepted():
    assert vl.problems(spec(group={"no_caregiver_opportunities": [2], "same_person": {"b": "a"}})) == []


@pytest.mark.parametrize(
    "broken, says",
    [
        ({"pipelin": "x"}, "unknown key"),
        ({"pipeline": None}, "pipeline: required"),
        ({"visit_xmlns": "x"}, "visit_xmlns"),
        ({"near_metres": 0}, "near_metres"),
        ({"min_checked": 2.5}, "whole number"),
        ({"groups": []}, "groups: required"),
        ({"group": {"tz_hours": None}}, "tz_hours"),
        ({"group": {"opportunities": ["1"]}}, "opportunities"),
        ({"group": {"no_caregiver_opportunities": [9]}}, "not in opportunities"),
        ({"group": {"same_person": {"a": "b", "b": "c"}}}, "both sides"),
    ],
)
def test_a_mistake_in_the_spec_is_named(broken, says):
    found = vl.problems(spec(**broken))
    assert any(says in p for p in found), found
    with pytest.raises(ValueError):
        vl.compute([], as_of=AS_OF, spec=spec(**broken))


def test_one_opportunity_cannot_be_in_two_groups():
    s = spec()
    s["groups"].append({**s["groups"][0], "name": "B"})
    assert any("already in 'A'" in p for p in vl.problems(s))
