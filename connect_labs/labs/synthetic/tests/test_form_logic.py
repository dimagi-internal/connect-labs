"""Generated visits obey the target form's own conditions and calculations (form_logic.py)."""

from __future__ import annotations

import datetime as dt
import random
from collections import Counter

import pytest

from connect_labs.labs.synthetic import form_logic as F
from connect_labs.labs.synthetic.generator.fixtures.manifest import CategoricalDistribution, NormalDistribution

CASE = "instance('casedb')/casedb/case[@case_id = instance('commcaresession')/session/data/case_id]"
NOW = dt.datetime(2026, 12, 7, 12, tzinfo=dt.UTC)


def _q(path, qtype="Select", options=None, relevant=None, calculate=None, required=False):
    q = {"value": f"/data/{path}", "type": qtype, "required": required}
    q["options"] = [{"value": o} for o in options or []]
    q["relevant"], q["calculate"] = relevant, calculate
    return q


def _hidden(path, calculate):
    return _q(path, "DataBindOnly", calculate=calculate)


# The shape of the real CHC form: the services come first, the case values they read come last.
FORM = {
    "name": {"en": "Health Service Delivery"},
    "questions": [
        _q("dw", "Group", relevant=f"{CASE}/age_in_months >= 12 and /data/distance <= 50"),
        _q("dw/recent", options=["yes", "no"], required=True),
        _q("dw/dose", "Group", relevant="/data/dw/recent != 'yes'"),
        _q("dw/dose/half", "MSelect", ["prepared"], relevant=f"{CASE}/age_in_months < 24", required=True),
        _q("dw/dose/whole", "MSelect", ["prepared"], relevant=f"{CASE}/age_in_months >= 24", required=True),
        _q("dw/photo", "Image", required=True),
        _q("removed_vaccine", options=["yes", "no"], relevant="false()", required=True),
        _hidden("dw_done", "if(/data/dw/photo != '' and /data/dw/recent = 'no', 1, 0)"),
        _hidden("photo_link", "concat('https://x/', /data/meta/instanceID, /data/dw/photo)"),
        _hidden("other_case", "instance('casedb')/casedb/case[@case_id = /data/wa]/count"),
        _hidden("distance", "distance(/data/a, /data/b)"),
        _hidden("info/age_in_months", f"{CASE}/age_in_months"),
        _hidden("info/childs_dob", f"{CASE}/childs_dob"),
        _hidden("info/child_age_in_days", "int(today() - /data/info/childs_dob)"),
    ],
}
DISTS = {
    "form.dw.recent": CategoricalDistribution(distribution="categorical", values={"no": 1.0}, null_rate=0.4),
    "form.distance": NormalDistribution(mean=10, stddev=0, null_rate=0.1),
}


def _run(form, dists=DISTS):
    logic = F.compile_form(FORM)
    out, tally = {"form": form}, Counter()
    F.run_visit(logic, out, now=NOW, distributions=dists, rng=random.Random(1), tally=tally)
    return out["form"], tally


def _drawn(age, **over):
    """What the generator hands over: every answer, whatever the child's age."""
    return {
        "dw": {"recent": "no", "dose": {"half": "prepared", "whole": "prepared"}},
        "removed_vaccine": "yes",
        "distance": 10,
        "dw_done": 1,
        "other_case": 4,
        "info": {"age_in_months": age, "child_age_in_days": 1700},
        **over,
    }


def test_a_child_too_young_for_the_service_has_none_of_it():
    form, tally = _run(_drawn(7))
    assert "dw" not in form and "removed_vaccine" not in form
    assert form["dw_done"] == 0
    assert tally["removed"] == 4


@pytest.mark.parametrize("age,dose,other", [(12, "half", "whole"), (23, "half", "whole"), (24, "whole", "half")])
def test_one_child_gets_the_one_dose_their_age_calls_for(age, dose, other):
    form, _ = _run(_drawn(age))
    assert form["dw"]["dose"] == {dose: "prepared"}
    assert other not in form["dw"]["dose"]
    assert form["dw_done"] == 1  # the required photo counts as taken, and is never written
    assert "photo" not in form["dw"] and "photo_link" not in form


def test_what_the_form_requires_is_answered_when_the_draw_left_it_blank():
    form, tally = _run(_drawn(30, dw={}))
    assert form["dw"] == {"recent": "no", "dose": {"whole": "prepared"}}
    assert tally["answered"] == 2


def test_an_answer_that_hides_later_questions_hides_them():
    form, _ = _run(_drawn(30, dw={"recent": "yes", "dose": {"whole": "prepared"}}))
    assert form["dw"] == {"recent": "yes"} and form["dw_done"] == 0


@pytest.mark.parametrize("age", [0, 1, 6, 11, 12, 23, 24, 59])
def test_age_in_months_birth_date_and_days_agree(age):
    form, _ = _run(_drawn(age))
    days = (NOW.date() - dt.date.fromisoformat(form["info"]["childs_dob"])).days
    assert form["info"]["child_age_in_days"] == days
    assert int(days / 30.4375) == age


def test_a_measured_gate_is_never_missing_so_a_blank_location_does_not_erase_the_visit():
    drawn = _drawn(30)
    del drawn["distance"]
    form, _ = _run(drawn)
    assert form["distance"] == 10 and form["dw"]["recent"] == "no"


def test_what_cannot_be_run_is_left_as_drawn_and_named():
    form, tally = _run(_drawn(30))
    assert form["other_case"] == 4 and form["distance"] == 10
    assert tally["calculation:form.other_case"] == 1 and tally["calculation:form.distance"] == 1


def test_a_condition_on_something_unknown_leaves_the_question_shown():
    form_def = {"questions": [_q("a", options=["x"], relevant=f"{CASE}/never_loaded = '1'")]}
    out, tally = {"form": {"a": "x"}}, Counter()
    F.run_visit(F.compile_form(form_def), out, now=NOW, distributions={}, rng=random.Random(1), tally=tally)
    assert out == {"form": {"a": "x"}} and tally["condition:form.a"] == 1


def test_a_form_without_logic_is_untouched():
    assert F.compile_form({"questions": [_q("a", options=["x"])]}) is None
