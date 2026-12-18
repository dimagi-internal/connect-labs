"""The cea_ tools take and report stances, the source policy and the stated range, as the pages do."""

from __future__ import annotations

import pytest

from connect_labs.effectiveness import engine
from connect_labs.mcp.tests.test_cea_tools import fake_people  # noqa: F401  (a fixture)
from connect_labs.mcp.tool_registry import MCPToolError
from connect_labs.mcp.tools import cea


@pytest.mark.django_db
def test_market_size_takes_stances_and_reports_them_with_a_range_on_every_result(fake_people):  # noqa: F811
    plain = cea.cea_market_size(None, indicator="u5mr", model="mbw")
    got = cea.cea_market_size(
        None, indicator="u5mr", model="mbw", effectiveness={"confidence": "0.8", "later": "1.5"}, range_pct=10
    )
    a, b = plain["market"]["rows"][0], got["market"]["rows"][0]
    assert b["multiple"] == pytest.approx(a["multiple"] * 0.8 * 1.5 / engine.defaults("mbw")["later"])
    assert "confidence=0.8" in got["explorer_path"] and "later=1.5" in got["explorer_path"]
    assert "range=10" in got["explorer_path"]
    assert got["choices"]["used"] == [
        "Dimagi delivery confidence: 0.8",
        "MBW later children: 1.5 everywhere",
        "Stated range: ±10%",
    ]
    assert got["range"]["pct"] == 10 and got["range"]["shapes"] == {"mbw": "downside"}
    assert b["range"]["multiple"]["high"] == pytest.approx(b["multiple"])  # MBW: downside only
    assert got["range"]["overall"]["multiple"]["low"] < got["market"]["totals"]["multiple"]


@pytest.mark.django_db
def test_market_size_takes_a_source_policy_and_gives_each_place_its_spread(fake_people):  # noqa: F811
    got = cea.cea_market_size(None, indicator="u5mr", model="chc", source="givewell")
    rows = {r["iso3"]: r for r in got["market"]["rows"]}
    assert rows["NGA"]["source_spread"] and "sources=givewell" in got["explorer_path"]
    assert got["market"]["applied"]["baseline_sources"] == ["givewell"]
    assert got["market"]["applied"]["baseline_fallback_countries"] == ["Niger"]
    new = cea.cea_market_size(None, indicator="u5mr", model="chc", baseline_method="latest", sources="givewell")
    assert new["explorer_path"] == got["explorer_path"]


@pytest.mark.django_db
def test_market_size_takes_a_baseline_method_and_refuses_an_unknown_one(fake_people):  # noqa: F811
    got = cea.cea_market_size(None, indicator="u5mr", model="mbw", baseline_method="average")
    assert "baseline_method=average" in got["explorer_path"]
    row = {r["iso3"]: r for r in got["market"]["rows"]}["NGA"]
    # the blend's own result, whatever the vendored model gives for it (MBW 1.0: 22.2x)
    assert row["source_bracket"]["text"].startswith(f"{row['multiple']:.1f}x using a blend of published estimates")
    assert {i["key"]: i for i in row["baseline_inputs"]}["nmr"]["method"] == "average"
    with pytest.raises(MCPToolError, match="baseline_method is one of"):
        cea.cea_market_size(None, indicator="u5mr", model="mbw", baseline_method="median")
    with pytest.raises(MCPToolError, match="sources are"):
        cea.cea_market_size(None, indicator="u5mr", model="mbw", sources="unicef")


@pytest.mark.django_db
def test_model_run_gives_each_country_under_the_baseline_method():
    got = cea.cea_model_run(None, model="chc", include=["places"], sources="gbd")
    cod = {p["iso3"]: p for p in got["places"]}["COD"]["baseline"]
    assert cod["multiple"] == pytest.approx(4.84, abs=0.01)
    assert got["baseline"]["label"] == "IHME estimate (GBD 2023)"


@pytest.mark.parametrize(
    "section, given, why",
    [
        ("effectiveness", {"later": "3"}, "later is one of"),
        ("effectiveness", {"nope": "x"}, "is not one of the effectiveness section"),
        ("effectiveness", {"repeat_enrol": 2}, "a share"),
        # funging is Counterfactual: given under Effectiveness it is refused, naming what Effectiveness holds
        ("effectiveness", {"funging": "all_1"}, "is not one of the effectiveness section"),
    ],
)
@pytest.mark.django_db
def test_an_unknown_input_or_value_or_the_wrong_section_is_refused_with_the_choices(
    fake_people, section, given, why  # noqa: F811
):
    with pytest.raises(MCPToolError, match=why):
        cea.cea_market_size(None, indicator="u5mr", model="mbw", **{section: given})


@pytest.mark.django_db
def test_model_run_takes_stances_beneath_its_overrides_and_states_its_range():
    got = cea.cea_model_run(None, model="mbw", effectiveness={"mbw_trials": "home", "confidence": "0.8"}, include=[])
    assert got["choices"]["inputs_set"] == {"diarr_red": 0.126}
    # the run is under the judgement calls, as the Models page shows it: confidence is on its headline
    unfactored = cea.cea_model_run(None, model="mbw", effectiveness={"mbw_trials": "home"}, include=[])
    assert got["run"]["headline"]["multiple"] == pytest.approx(unfactored["run"]["headline"]["multiple"] * 0.8)
    assert got["choices"]["multiple_after_factor"] == pytest.approx(got["run"]["headline"]["multiple"])
    assert got["range"]["multiple"]["high"] == pytest.approx(got["choices"]["multiple_after_factor"])
    mine = cea.cea_model_run(
        None, model="mbw", effectiveness={"mbw_trials": "home"}, overrides={"diarr_red": 0.2}, include=[]
    )
    assert mine["run"]["overrides"]["diarr_red"] == 0.2 and mine["choices"]["inputs_set"] == {}
    with pytest.raises(MCPToolError, match="per place"):
        cea.cea_model_run(None, model="mbw", effectiveness={"later": "richmond"})


@pytest.mark.django_db
def test_a_saved_scenario_keeps_its_stances(django_user_model):
    user = django_user_model.objects.create_user(username="st", password="x")
    got = cea.cea_scenario_save(
        user, name="MBW at 1 child, gap on", models=["mbw"], effectiveness={"later": "1", "gap": "on"}, source="ihme"
    )
    from connect_labs.effectiveness import saved

    sc = saved.scenario_of(saved.get(user, got["id"]))
    assert sc.values() == {"later": "1", "gap": "on", "sources": "gbd"}


def test_the_unit_cost_mode_says_it_is_not_a_model():
    from connect_labs.mcp.tool_registry import get_tool

    described = get_tool("cea_market_size").description
    assert "NON-MODEL ESTIMATE" in described and "`estimate`" in described
