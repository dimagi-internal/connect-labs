"""Delivery outputs (FLWs, LLOs, people and dollars over years) and the dollar target.

The rules must reproduce Shayoni's own Workforce estimates tab: the Sheet's Nigeria results are vendored beside its
assumptions (``data/workforce.json``), so these tests read the Sheet's numbers rather than retyping them.
"""

import json
import os
from pathlib import Path

import pytest

from connect_labs.effectiveness import budget, delivery, engine, market, workforce_vendor
from connect_labs.effectiveness.scenario import PlanLimits, Scenario

VENDORED = json.loads(delivery.FILE.read_text(encoding="utf-8"))
#: A connect-cea-models checkout to vendor from again, when one is at hand (``CEA_MODELS_CHECKOUT``).
UPSTREAM = Path(os.environ.get("CEA_MODELS_CHECKOUT", "/nonexistent"))


@pytest.mark.parametrize("model", ["chc", "mbw", "kc"])
def test_every_row_of_the_sheets_own_nigeria_results_is_reproduced(model):
    sheet = VENDORED["programs"][model]["sheet_results"]
    a = delivery.sheet_assumptions(model)
    reached = delivery.reached_from_eligible(sheet["eligible"], a)
    got = delivery.outputs(reached, a)
    for key in ("reached", "treatments", "months_worked", "flws", "flws_all", "llos", "flw_months"):
        assert got[key] == sheet[key], key
    assert got["people_5y"] == pytest.approx(sheet["people_5y"])
    assert got["people_10y"] == pytest.approx(sheet["people_10y"])


def test_the_headline_nigeria_figures_are_the_sheets():
    """The brief's anchors, as a reader would check them against the Sheet."""
    got = {
        m: delivery.outputs(
            delivery.reached_from_eligible(
                VENDORED["programs"][m]["sheet_results"]["eligible"], a := delivery.sheet_assumptions(m)
            ),
            a,
        )
        for m in ("chc", "mbw", "kc")
    }
    assert [got[m]["flws"] for m in ("chc", "mbw", "kc")] == [14594, 21567, 2895]
    assert [got[m]["llos"] for m in ("chc", "mbw", "kc")] == [117, 108, 20]
    assert got["chc"]["flws_all"] == 2 * 14594  # the same FLWs in both rounds: FLW-months double, not FLWs
    assert VENDORED["source"]["country"] == "Nigeria" and VENDORED["source"]["tab"] == "Workforce estimates"


def test_every_assumption_carries_the_sheets_own_label_and_cell():
    for m, p in VENDORED["programs"].items():
        assert p["assumptions"]["flws_per_llo"]["label"] == "FLWs per LLO"
        assert p["assumptions"]["share"]["cell"] == f"{p['column']}8"
    assert VENDORED["programs"]["chc"]["assumptions"]["enrolled_per_flw_month"]["formula"] == "=B9/B10"
    assert VENDORED["source"]["sheet_id"] and VENDORED["source"]["snapshot_taken"]


def test_the_llo_directory_is_counts_only():
    d = VENDORED["llo_directory"]
    assert d["source"] and d["read"]
    assert all(set(c) == {"listed", "used"} for c in d["counts"].values())
    assert delivery.llo_directory("NGA") == {"listed": 121, "used": 21}  # the Sheet's rows 17 and 18 for Nigeria
    assert delivery.llo_directory("XXX") is None


def test_chc_treatments_follow_the_scenarios_campaigns():
    two = delivery.assumptions("chc", {})
    one = delivery.assumptions("chc", {"campaigns": 1})
    assert two.treatments_per_year == engine.defaults("chc")["campaigns"] == 2
    assert one.treatments_per_year == 1 and one.months_worked == 2
    a, b = delivery.outputs(1_000_000, two), delivery.outputs(1_000_000, one)
    # The same FLWs work both rounds: one campaign halves the FLW-months, not the FLWs.
    assert a["flws"] == b["flws"] and a["flw_months"] == 2 * b["flw_months"] and a["treatments"] == 2 * b["treatments"]
    assert delivery.assumptions("mbw", {"campaigns": 9}).treatments_per_year == 1  # only CHC has the input


def test_dollars_over_years_are_a_years_spend_times_the_years():
    d = delivery.outputs(1000, delivery.assumptions("kc"), 60_000.0)
    assert (d["usd_year"], d["usd_5y"], d["usd_10y"]) == (60_000.0, 300_000.0, 600_000.0)
    assert d["people_5y"] == 1000 * (1 + 4 * 1.0)  # every KC baby is new


def test_places_add_up_rounded_per_place():
    a = delivery.assumptions("kc")
    one = delivery.outputs(10, a)  # 10 babies need a whole FLW and a whole LLO
    assert one["flws"] == 1 and one["llos"] == 1
    assert delivery.add([one, one, None])["flws"] == 2 and delivery.add([one, one])["llos"] == 2


def test_nothing_reached_needs_nobody():
    d = delivery.outputs(0, delivery.assumptions("chc"))
    assert d["flws"] == d["llos"] == d["flw_months"] == 0


@pytest.mark.skipif(not UPSTREAM.exists(), reason="needs a connect-cea-models checkout")
def test_vendoring_again_from_connect_cea_models_writes_the_same_programmes():
    spec_inputs = {m: {i["label"]: i["key"] for i in engine.spec(m)["inputs"]} for m in engine.MODELS}
    built = workforce_vendor.build(UPSTREAM, spec_inputs)
    assert built["programs"] == VENDORED["programs"] and built["source"]["sheet_id"] == VENDORED["source"]["sheet_id"]


def test_a_changed_sheet_formula_stops_the_vendoring(tmp_path):
    if not UPSTREAM.exists():
        pytest.skip("needs a connect-cea-models checkout")
    for rel in ("app/engine/programs", "app/engine/snapshots"):
        (tmp_path / rel).mkdir(parents=True)
    for m in ("workforce", "chc", "mbw", "kc"):
        (tmp_path / f"app/engine/programs/{m}.json").write_text(
            (UPSTREAM / f"app/engine/programs/{m}.json").read_text()
        )
    snap = json.loads((UPSTREAM / "app/engine/snapshots/workforce.json").read_text())
    snap["tabs"]["Workforce estimates"]["f"][36][1] = "=ROUNDUP(B35/B12/2,0)"  # LLOs needed, changed
    (tmp_path / "app/engine/snapshots/workforce.json").write_text(json.dumps(snap))
    with pytest.raises(workforce_vendor.VendorError, match="chc llos"):
        workforce_vendor.build(tmp_path, {"chc": {"Campaigns per year": "campaigns"}})


# ---- in the market and the plan

PEOPLE = {
    "NGA": {"name": "Nigeria", "iso3": "NGA", "units": 30_000_000, "measures": {"nmr": 39.0}},
    "NER": {"name": "Niger", "iso3": "NER", "units": 4_000_000, "measures": {"nmr": 32.8}},
    "TUN": {"name": "Tunisia", "iso3": "TUN", "units": None},
}


def test_the_market_carries_delivery_per_place_and_in_total():
    out = delivery.attach(market.size("chc", PEOPLE, {}, 6.0), "chc", {})
    nga = next(r for r in out["rows"] if r["key"] == "NGA")
    assert nga["delivery"]["reached"] == 30_000_000 and nga["delivery"]["usd_year"] == pytest.approx(nga["market_usd"])
    assert nga["llo_directory"] == {"listed": 121, "used": 21}
    assert next(r for r in out["rows"] if r["key"] == "TUN")["delivery"] is None
    t = out["delivery"]
    assert t["flws"] == sum(r["delivery"]["flws"] for r in out["rows"] if r["delivery"])
    assert t["about"]["treatments_from"] == "campaigns" and t["source"]["tab"] == "Workforce estimates"


def test_a_plan_carries_delivery_per_place_per_country_and_in_total():
    out = delivery.attach(market.size("chc", PEOPLE, {}, 6.0, target=5_000_000), "chc", {})
    plan = out["plan"]
    assert plan["delivery"]["reached"] == pytest.approx(5_000_000, abs=2)
    assert plan["delivery"]["llos"] == sum(c["delivery"]["llos"] for c in plan["countries"])
    assert all(c["iso3"] for c in plan["countries"])


# ---- the dollar target


def test_a_budget_is_the_people_plan_in_dollars():
    rows = market.size("kc", PEOPLE, {}, 6.0)["rows"]
    got = budget.plan(rows, 100_000_000.0)
    assert got["totals"]["cost"] == pytest.approx(100_000_000.0)
    assert got["budget"]["binds"] == "budget" and got["feasible"]
    # the same places, in the same order, as a people plan for the people it bought
    same = market.plan(rows, got["target"])
    assert [p["key"] for p in same["places"]] == [p["key"] for p in got["places"]]


def test_a_budget_fills_the_best_multiple_first():
    rows = market.size("kc", PEOPLE, {}, 6.0)["rows"]
    got = budget.plan(rows, 1_000_000.0)
    best = max((r for r in rows if r["multiple"] is not None), key=lambda r: r["multiple"])
    assert [p["key"] for p in got["places"]] == [best["key"]]


def test_a_budget_larger_than_the_places_spends_what_they_can_take():
    rows = market.size("kc", PEOPLE, {}, 6.0)["rows"]
    got = budget.plan(rows, 1e15)
    assert got["budget"]["binds"] == "capacity" and not got["feasible"]
    assert got["budget"]["unspent"] == pytest.approx(1e15 - got["totals"]["cost"])


def test_a_people_target_that_comes_first_stops_a_budget_plan():
    rows = market.size("kc", PEOPLE, {}, 6.0)["rows"]
    got = budget.plan(rows, 100_000_000.0, target=10_000)
    assert got["budget"]["binds"] == "target" and got["totals"]["people"] == pytest.approx(10_000)


def test_a_budget_keeps_the_plan_limits():
    rows = market.size("kc", PEOPLE, {}, 6.0)["rows"]
    got = budget.plan(rows, 200_000_000.0, PlanLimits(max_countries=1))
    assert {p["country"] for p in got["places"]} == {got["places"][0]["country"]}
    assert got["totals"]["cost"] == pytest.approx(200_000_000.0, abs=budget.TOLERANCE_USD)
    small = budget.plan(rows, 1e12, PlanLimits(min_place=5_000_000))
    assert "Niger" not in {p["country"] for p in small["places"]}


def test_budget_is_part_of_the_scenario_link():
    s = Scenario.from_params({"models": "chc", "budget": "100000000"})
    assert s.plan.budget == 100_000_000.0 and s.to_params()["budget"] == "100000000"
    assert Scenario.from_params(s.to_params()) == s
    assert Scenario.from_params({"budget": "-5"}).plan.budget is None


def test_sizing_answers_a_budget_with_its_delivery_in_one_call(db, monkeypatch):
    from connect_labs.effectiveness import people, sizing

    found = {"places": {}, "method": "test", "grain": "country", "regions": 0, "unsupported": []}
    monkeypatch.setattr(people, "people_by_place", lambda q, grain="country", **_: found)
    monkeypatch.setattr(people, "for_model", lambda f, k: PEOPLE)
    monkeypatch.setattr(people, "describe", lambda q, f, e: {"countries": 3})
    out = sizing.market_of(Scenario.from_params({"models": "chc", "budget": "50000000"}))
    plan = out["models"][0]["plan"]
    assert plan["budget"]["usd"] == 50_000_000 and plan["totals"]["cost"] == pytest.approx(50_000_000)
    assert out["overall"]["cost"] == pytest.approx(50_000_000) and out["budget"] == 50_000_000
    assert out["overall"]["delivery"]["flws"] == plan["delivery"]["flws"] > 0
    assert out["overall"]["delivery"]["usd_10y"] == pytest.approx(500_000_000)


def test_the_mcp_tools_take_a_budget_and_describe_it():
    from connect_labs.mcp.tools import cea

    assert cea._plan_params(target=None, caps={"budget": 1e8}) == {"budget": 1e8}
    assert "budget" in cea._PLAN_PROPERTIES and "delivery" in cea._PLAN_PROPERTIES["budget"]["description"]


def test_spend_100m_a_year_on_chc_across_africa_is_one_tool_call(db, monkeypatch):
    """Jon's question, as an agent asks it: `cea_market_size` with `budget` (people here are test places)."""
    from connect_labs.effectiveness import people
    from connect_labs.mcp.tools import cea

    found = {"places": {}, "method": "test", "grain": "country", "regions": 0, "unsupported": []}
    monkeypatch.setattr(people, "people_by_place", lambda q, grain="country", **_: found)
    monkeypatch.setattr(people, "for_model", lambda f, k: PEOPLE)
    monkeypatch.setattr(
        people,
        "describe",
        lambda q, f, e: {"threshold": None, "method": "test", "countries": 3, "places": 3, "unsupported": []},
    )
    out = cea.cea_market_size(None, indicator="all", model="chc", budget=100_000_000)
    plan = out["plan"]
    assert plan["budget"]["usd"] == 100_000_000 and plan["totals"]["cost"] == pytest.approx(100_000_000)
    assert plan["delivery"]["flws"] > 0 and plan["delivery"]["llos"] > 0
    assert "budget=100000000" in out["explorer_path"] and out["market"]["delivery"]["about"]["who"] == "Under-fives"
