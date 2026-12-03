"""Indicators graded as a count over a deployment target (semantic/targets.py).

The arithmetic is the KC Pulse page's own (its `targetScope` / `targetBetween` / `enrolFigures28At`),
which these tests pin, so moving the targets into the registry cannot change a figure KC Pulse shows.
"""

from __future__ import annotations

import datetime as dt

import pytest

from connect_labs.semantic import snapshot as snap
from connect_labs.semantic import targets

EHA = {
    "2026-07": 192,
    "2026-08": 192,
    "2026-09": 192,
    "2026-10": 192,
    "2026-11": 191,
    "2026-12": 191,
    "2027-01": 191,
    "2027-02": 191,
    "2027-03": 191,
    "2027-04": 0,
    "2027-05": 0,
    "2027-06": 0,
}
SMALL = {"2026-11": 30}  # 1 a day through November
PLANS = {"enrollment": {"unit": "registered babies", "llos": {"EHA": {"monthly": EHA}, "SMALL": {"monthly": SMALL}}}}

MEASURE = {
    "id": "enrol_on_target_28d",
    "indicator": "enrol_on_target_28d",
    "unit": "%",
    "direction": "mid2",
    "bands": [[100, 120], [80, 150]],
    "min_denominator": 10,
    "target_plan": {"table": "enrollment", "window_days": 28},
}
DEPLOY = {"llo_map": {1: "EHA", 2: "SMALL", 3: "NOPLAN"}, "settings": {}, "app_asks": {}, "asks_as": {}}
SPEC = {"builder": "semantic_snapshot", "scopes": ["programme", "llo", "opportunity", "flw"], "case_index": {}}


class TestSpread:
    def test_the_target_is_spread_evenly_over_the_months_with_a_target(self):
        start, end, per_day = targets.span(EHA)
        # Months at 0 are left out: July 2026 to March 2027, 274 days, 1,723 babies.
        assert (start, end) == (dt.date(2026, 7, 1), dt.date(2027, 3, 31))
        assert per_day == pytest.approx(1723 / 274)

    def test_the_window_target_is_the_days_inside_the_span(self):
        end = dt.date(2026, 11, 29)
        first = end - dt.timedelta(days=27)
        assert targets.target_between(EHA, first, end) == pytest.approx(28 * 1723 / 274)
        # A window running past the last target day counts only the days inside.
        assert targets.target_between(SMALL, dt.date(2026, 11, 20), dt.date(2026, 12, 17)) == pytest.approx(11)
        assert targets.target_between(SMALL, dt.date(2027, 1, 1), dt.date(2027, 1, 28)) == 0

    def test_december_rolls_into_the_next_year(self):
        assert targets.span({"2026-12": 31})[:2] == (dt.date(2026, 12, 1), dt.date(2026, 12, 31))


class TestCell:
    def test_the_percent_is_rounded_before_it_is_banded(self):
        # 99.6% reads as 100%: green, as on KC Pulse.
        c = targets.cell(MEASURE, 99.6, 100.0, band_of=snap.band_of)
        assert (c["value"], c["band"], c["n"]) == (1.0, "green", 100)

    @pytest.mark.parametrize(
        "enrolled,band",
        [
            (100, "green"),
            (120, "green"),
            (80, "yellow"),
            (99, "yellow"),
            (121, "yellow"),
            (150, "yellow"),
            (79, "red"),
            (151, "red"),
        ],
    )
    def test_bands(self, enrolled, band):
        assert targets.cell(MEASURE, enrolled, 100.0, band_of=snap.band_of)["band"] == band

    def test_a_target_under_the_minimum_is_insufficient(self):
        c = targets.cell(MEASURE, 5, 9.4, band_of=snap.band_of)
        assert (c["band"], c["value"], c["n"]) == ("insufficient", None, 9)

    def test_no_target_in_the_window_is_no_data(self):
        assert targets.cell(MEASURE, 5, 0.0, band_of=snap.band_of)["band"] == "nodata"


def _payload(as_of="2026-11-29"):
    rows = [
        {"scope": "programme", "n_cases": 900, "enrol_on_target_28d": 300},
        {"scope": "llo", "llo": "EHA", "n_cases": 400, "enrol_on_target_28d": 190},
        {"scope": "llo", "llo": "SMALL", "n_cases": 20, "enrol_on_target_28d": 4},
        {"scope": "llo", "llo": "NOPLAN", "n_cases": 480, "enrol_on_target_28d": 106},
        {"scope": "opportunity", "opportunity_id": 1, "n_cases": 400, "enrol_on_target_28d": 190},
        {"scope": "flw", "opportunity_id": 1, "username": "w1", "n_cases": 10, "enrol_on_target_28d": 9},
    ]
    deployment = {**DEPLOY, "targets": PLANS}
    return snap.build(
        spec=SPEC,
        rows=rows,
        measures=[],
        deployment=deployment,
        cases=[],
        extra_series={"WINDOW": [MEASURE]},
        as_of=as_of,
    )


class TestBuild:
    def test_each_llo_is_its_count_over_its_target_for_the_28_days(self):
        w = _payload()["series"]["WINDOW"]
        by = {r["llo"]: r["ind"]["enrol_on_target_28d"] for r in w["byLLO"]}
        eha_target = 28 * 1723 / 274  # 176.07
        assert by["EHA"]["n"] == 176
        assert by["EHA"]["value"] == round(100 * 190 / eha_target) / 100  # 108%
        assert by["EHA"]["band"] == "green"
        # The window (2-29 November) is all inside SMALL's month: a target of 28, enrolled 4 = 14%, red.
        assert (by["SMALL"]["n"], by["SMALL"]["value"], by["SMALL"]["band"]) == (28, 0.14, "red")
        # An organisation with no target has no figure.
        assert by["NOPLAN"]["band"] == "nodata" and by["NOPLAN"]["value"] is None

    def test_the_programme_sums_only_the_organisations_with_a_target(self):
        cell = _payload()["series"]["WINDOW"]["programme"]["enrol_on_target_28d"]
        target = 28 * 1723 / 274 + 28
        assert cell["n"] == round(target)
        assert cell["value"] == round(100 * (190 + 4) / target) / 100  # NOPLAN's 106 left out

    def test_opportunity_and_worker_cells_are_blank(self):
        w = _payload()["series"]["WINDOW"]
        assert w["byOpp"][0]["ind"]["enrol_on_target_28d"] == {
            "id": "enrol_on_target_28d",
            "n": 0,
            "value": None,
            "band": "nodata",
        }
        assert w["byFLW"][0]["ind"]["enrol_on_target_28d"]["band"] == "nodata"

    def test_the_run_carries_the_targets_it_was_graded_against(self):
        assert _payload()["targets"] == PLANS

    def test_no_targets_no_change(self):
        rows = [{"scope": "programme", "n_cases": 1}]
        payload = snap.build(spec=SPEC, rows=rows, measures=[], deployment=DEPLOY, cases=[])
        assert "targets" not in payload


class TestValidation:
    def test_good_targets_and_a_measure_that_names_them(self):
        m = {"name": "x", "meta": {"target_plan": {"table": "enrollment", "window_days": 28}}}
        assert targets.problems(PLANS, [m]) == []

    def test_bad_shapes_are_refused(self):
        bad = {"enrollment": {"llos": {"EHA": {"monthly": {"2026-13": 5, "2026-07": -1, "2026-08": "x"}}}}}
        errors = targets.problems(bad)
        assert any("2026-13" in e for e in errors)
        assert any("2026-07" in e for e in errors)
        assert any("2026-08" in e for e in errors)
        assert targets.problems({"enrollment": {}}) and targets.problems(["x"])

    def test_a_measure_naming_an_undeclared_target_is_refused(self):
        m = {"name": "x", "meta": {"target_plan": {"table": "visits", "window_days": 28}}}
        assert any("'visits'" in e for e in targets.problems(PLANS, [m]))
        m2 = {"name": "x", "meta": {"target_plan": {"table": "enrollment", "window_days": 0}}}
        assert any("window_days" in e for e in targets.problems(PLANS, [m2]))

    def test_deployment_facts_keep_the_targets(self):
        from connect_labs.semantic.runtime import normalise_deployment_facts

        facts = normalise_deployment_facts({"targets": PLANS})
        assert facts["targets"]["enrollment"]["llos"]["EHA"]["monthly"]["2026-07"] == 192
        assert normalise_deployment_facts(None)["targets"] == {}

    def test_other_keys_are_kept(self):
        plans = {"enrollment": {"goal": {"program": 17893}, "llos": {"EHA": {"before_window": 12, "monthly": EHA}}}}
        out = targets.normalise(plans)["enrollment"]
        assert out["goal"] == {"program": 17893} and out["llos"]["EHA"]["before_window"] == 12
