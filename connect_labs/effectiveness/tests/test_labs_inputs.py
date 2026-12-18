"""A country's coverage inputs come from Labs' newest data by default, the published model's figures one choice away
(``labs_inputs``; owner decision, 18 Dec 2026). Every surface reads the one per-country builder, so they agree."""

import pytest

from connect_labs.effectiveness import (
    baseline,
    choices,
    engine,
    labs_inputs,
    market,
    register,
    sizing,
    sizing_hooks,
    sources,
    valuation,
)
from connect_labs.effectiveness.scenario import Scenario
from connect_labs.effectiveness.views import results

PUBLISHED = {labs_inputs.KEY: labs_inputs.MODEL}


def _held(value, year, release):
    return {"value": value, "year": year, "source": "dhs_national", "release": release, "survey_id": None, "url": None}


#: What the database holds nationally, percent as stored. Nigeria's 2025 DHS moves ORS from the spec's 46.6% to 57.4%;
#: Kenya's deworming comes from its 2022 survey where the spec has 2014; DRC's figures are the spec's own survey.
FIGURES = {
    "NGA": {
        "ors_coverage": _held(57.4, 2025, "Nigeria DHS 2025"),
        "vitamin_a_coverage": _held(40.1, 2025, "Nigeria DHS 2025"),
        "deworming_coverage": _held(30.0, 2025, "Nigeria DHS 2025"),
        "exclusive_breastfeeding": _held(31.0, 2025, "Nigeria DHS 2025"),
    },
    "KEN": {"deworming_coverage": _held(35.5, 2022, "Kenya DHS 2022")},
    # older than the spec's ORS survey by more than a fieldwork span: the spec's newer figure stands
    "COD": {"ors_coverage": _held(20.0, 2013, "Congo Democratic Republic DHS 2013")},
}


@pytest.fixture
def figures(monkeypatch):
    monkeypatch.setattr(sizing_hooks, "national_figures", lambda: FIGURES)
    return FIGURES


def _rows(model, base=None):
    return {r["iso3"]: r for r in sizing.country_market(model, dict(base or {}))}


# ---------------------------------------------------------------------------------------------------- the mapping


def test_every_mapped_input_is_a_place_input_of_its_model_and_a_measure_the_baseline_reads():
    for model, by in labs_inputs.MAPPED.items():
        location = set(engine.location_keys(model))
        for key, m in by.items():
            assert key in location, (model, key)
            assert m.indicator in baseline.MEASURES_READ
            # the territory recipes read the same indicator for the same input, so a country and its regions agree
            assert baseline.RECIPES[model][key] is not None
    # and every place input is Labs' (a survey measure or its own figure) or left on the spec with a reason
    for model in ("chc", "mbw"):
        assert set(engine.location_keys(model)) == set(labs_inputs.MAPPED[model]) | set(labs_inputs.OWN[model]) | set(
            labs_inputs.LEFT_ON_SPEC[model]
        )
    # only the switches stay on the spec
    assert set(labs_inputs.LEFT_ON_SPEC["chc"]) == {"scaling", "rota_on"} and not labs_inputs.LEFT_ON_SPEC["mbw"]


def test_a_percent_in_the_database_is_a_share_in_the_model():
    got = labs_inputs.pick("chc", "ors", 0.466, {"year": 2024, "source": "DHS 2023-24"}, _held(57.4, 2025, "NG"))
    assert got["value"] == pytest.approx(0.574) and not got["fallback"]
    assert "57.4%" in got["how"] and "46.6%" in got["how"]


def test_no_figure_or_a_clearly_newer_spec_survey_keeps_the_spec_and_says_so():
    none = labs_inputs.pick("chc", "ors", 0.466, {"year": 2024, "source": "DHS"}, None)
    assert none["fallback"] and none["value"] == 0.466 and "no national survey figure" in none["how"]
    older = labs_inputs.pick("chc", "ors", 0.348, {"year": 2024, "source": "DHS"}, _held(20.0, 2013, "DHS 2013"))
    assert older["fallback"] and older["value"] == 0.348 and "newer" in older["how"]
    # a year apart is one survey dated by its two fieldwork years: Labs' figure is used
    same = labs_inputs.pick("chc", "ors", 0.257, {"year": 2025, "source": "DHS"}, _held(25.7, 2024, "DHS 2024"))
    assert not same["fallback"] and same["value"] == pytest.approx(0.257)


def test_a_territorys_own_survey_figure_is_kept():
    got, notes = labs_inputs.apply("chc", {"ors": 0.2}, FIGURES["NGA"], {"ors": 0.466}, {}, local={"ors"}, trust=1.0)
    assert got["ors"] == 0.2 and not [n for n in notes if n["input"] == "ors"]


# ---------------------------------------------------------------------------------------------------- the setting


def test_the_link_carries_only_the_published_choice():
    assert sources.from_params({}) == {}
    assert sources.from_params({"inputs_from": "labs"}) == {}
    assert sources.from_params({"inputs_from": "model"}) == PUBLISHED
    sc = Scenario.from_params({"inputs_from": "model"})
    assert sc.baseline.method == PUBLISHED and sc.to_params()["inputs_from"] == "model"
    assert "Inputs: The published model's figures" in choices.phrases(sc.values())


def test_the_published_option_reproduces_the_models_as_vendored_exactly(figures, monkeypatch):
    for model in ("chc", "mbw", "kc"):
        published = _rows(model, PUBLISHED)
        monkeypatch.setattr(sizing_hooks, "national_figures", lambda: {})
        monkeypatch.setattr(labs_inputs, "worm_table", lambda: {})
        before = _rows(model)  # no Labs figures at all: what the pages gave before this change
        monkeypatch.undo()
        monkeypatch.setattr(sizing_hooks, "national_figures", lambda: FIGURES)
        assert {k: r["multiple"] for k, r in published.items()} == {k: r["multiple"] for k, r in before.items()}
        spec = {iso: (engine.country(model, iso) or {}).get("inputs") or {} for iso in published}
        for iso, r in published.items():
            for key in labs_inputs.keys_for(model):
                assert r["inputs_run"][key] == spec[iso][key]


def test_the_default_runs_on_labs_newest_figure_and_names_the_survey(figures):
    rows = _rows("chc")
    nga = rows["NGA"]
    assert nga["inputs_run"]["ors"] == pytest.approx(0.574)
    assert nga["inputs_run"]["dw_cov"] == pytest.approx(0.30)
    assert nga["multiple"] != pytest.approx(_rows("chc", PUBLISHED)["NGA"]["multiple"])
    note = next(n for n in nga["input_notes"] if n["kind"] == "labs_input" and n["input"] == "ors")
    assert note["release"] == "Nigeria DHS 2025" and note["year"] == 2025
    shown = {b["key"]: b for b in nga["baseline_inputs"]}
    assert shown["ors"]["source"] == "labs_national" and shown["ors"]["release"] == "Nigeria DHS 2025"
    # DRC's database survey is older than the spec's: the spec stands, labelled
    cod = next(n for n in rows["COD"]["input_notes"] if n["kind"] == "labs_input" and n["input"] == "ors")
    assert cod["fallback"] and rows["COD"]["inputs_run"]["ors"] == engine.country("chc", "COD")["inputs"]["ors"]
    # a country the database holds nothing for keeps the spec's, labelled
    eth = [n for n in rows["ETH"]["input_notes"] if n["kind"] == "labs_input" and n["input"] in ("ors", "vas")]
    assert eth and all(n["fallback"] for n in eth)


def test_results_rank_and_compare_show_the_figure_the_model_ran_at(figures):
    nga = next(p for p in results.country_places("chc") if p["iso3"] == "NGA")
    assert nga["inputs"]["ors"] == pytest.approx(0.574)
    assert nga["input_sources"]["ors"]["source"] == "Nigeria DHS 2025"
    from connect_labs.effectiveness import explore

    assert explore.run("chc", nga["inputs"])["headline"]["multiple"] == pytest.approx(nga["x"])


@pytest.mark.parametrize("model", ("chc", "mbw"))
def test_every_surface_agrees_under_labs_figures(figures, model):
    from connect_labs.mcp.tools import cea

    shown = {p["iso3"]: p["x"] for p in results.country_places(model)}
    rows = {r["iso3"]: r["multiple"] for r in sizing_hooks.country_rows(model, {})}
    mcp = {p["iso3"]: p["x"] for p in cea._model_run(model, None, ["places"], None, None)["places"]}
    published = {
        p["iso3"]: p["x"] for p in cea._model_run(model, None, ["places"], None, None, None, None, PUBLISHED)["places"]
    }
    assert shown == pytest.approx(rows) and mcp == pytest.approx(rows)
    assert published == pytest.approx({p["iso3"]: p["x"] for p in results.country_places(model, PUBLISHED)})
    for iso3 in ("NGA", "KEN"):
        run = sizing_hooks.prepare_values({}, 1.0, model, {"overrides": {}, "dials": {"reach": 100, "effect": 100}})
        place = {"name": iso3, "iso3": iso3, "units": 1000, "measures": {}}
        got = market.size(model, {iso3: place}, {}, valuation.bar(), adjust=run["adjust"])
        assert got["rows"][0]["multiple"] == pytest.approx(shown[iso3])


def test_the_mcp_refuses_an_unknown_inputs_from():
    from connect_labs.mcp.tool_registry import MCPToolError
    from connect_labs.mcp.tools import cea

    with pytest.raises(MCPToolError):
        cea._input_params({"inputs_from": "newest"})


def test_an_old_spec_survey_replaced_by_labs_is_no_longer_a_fallback_note():
    weak = {w["key"] for w in register.fallbacks("chc", "KEN")}
    assert "dw_cov" in weak  # the spec's 2014 survey
    replaced = {"dw_cov": {"source": "Kenya DHS 2022", "year": 2022, "basis": "survey", "note": None}}
    assert "dw_cov" not in {w["key"] for w in register.fallbacks("chc", "KEN", replaced=replaced)}


@pytest.mark.django_db
@pytest.mark.labs_national
def test_the_loader_takes_the_newest_national_figure_per_country():
    from connect_labs.effectiveness.tests.helpers import boundary, value

    ng = boundary(0, "Nigeria", "NGA", 0, 0, size=2)
    kano = boundary(1, "Kano", "NGA-KN", 0, 0)
    value(ng, "ors_coverage", 46.6, year=2018, source="dhs_national")
    value(ng, "ors_coverage", 57.4, year=2025, source="dhs_national", extra={"survey_id": "NG2024DHS"})
    value(kano, "ors_coverage", 20.0, year=2025, source="dhs")  # a region's figure is never the country's
    got = baseline.labs_national()["NGA"]["ors_coverage"]
    assert got["value"] == 57.4 and got["year"] == 2025 and got["release"] == "dhs_national-2025"
    assert got["survey_id"] == "NG2024DHS"
    assert sizing_hooks.national_figures()["NGA"]["ors_coverage"]["value"] == 57.4
    rows = {r["iso3"]: r for r in sizing.country_market("chc")}
    assert rows["NGA"]["inputs_run"]["ors"] == pytest.approx(0.574)


# ---------------------------------------------------------------------------------------------------- every input


def _fig(value, year, release, source):
    return {"value": value, "year": year, "source": source, "release": release, "survey_id": None, "url": None}


#: Benin as Labs holds it after the cea_sources load (UNICEF, IGME, WUENIC, as published December 2026).
BENIN = {
    "ors_coverage": _fig(14.8, 2021, "Benin MICS 2021-22 (UNICEF MNCH_ORS)", "unicef_survey"),
    "vitamin_a_coverage": _fig(52.2, 2017, "Benin DHS 2017", "dhs_national"),
    "deworming_coverage": _fig(38.3, 2017, "Benin DHS 2017", "dhs_national"),
    "exclusive_breastfeeding": _fig(44.9468, 2021, "Benin MICS 2021 (UNICEF NT_BF_EXBF)", "unicef_survey"),
    "u5_diarrhoea_mortality": _fig(
        2954 / 2_200_874 * 100_000, 2024, "UN IGME / CA CODE 2024 (deaths); UN WPP2024 (population)", "igme_cod"
    ),
    "u5mr": _fig(74.7495024695341, 2024, "UN IGME 2024 (national)", "igme"),
    "imr": _fig(45.1851786369849, 2024, "UN IGME 2024 (national)", "igme"),
    "nmr": _fig(27.2, 2024, "UN IGME 2024 (national)", "igme"),
    "rotavirus_vaccination": {**_fig(64.0, 2025, "WUENIC 2025", "wuenic"), "first_year": 2020},
}


def test_every_country_input_is_read_from_labs_or_its_labelled_fallback(monkeypatch):
    monkeypatch.setattr(sizing_hooks, "national_figures", lambda: {"BEN": BENIN})
    sc = Scenario.from_params({"models": "chc,mbw"})
    for model in ("chc", "mbw"):
        # the register's input table, from the one per-country builder every surface reads
        inputs = register._inputs(model, sc, [_rows(model)["BEN"]], {})
        country = [i for i in inputs if i["model_value_is"] == "country"]
        assert country
        for i in country:
            assert i["read_from"] in ("labs", "labs_fallback"), (model, i["key"], i["read_from"])
        by = {i["key"]: i for i in inputs}
        if model == "chc":
            # the newer MICS over the 2017 DHS, the spec's own survey: nothing moves
            assert by["ors"]["ran_at"] == pytest.approx(0.148) and "MICS 2021-22" in by["ors"]["source"]
            assert by["deaths"]["ran_at"] == pytest.approx(134.22, abs=0.005)
            assert by["mort659"]["ran_at"] == pytest.approx(0.007832, abs=5e-7)
            assert by["rota_gain"]["ran_at"] == 0  # the vaccine came in 2020, before the 2024 death rate
            # GiveWell has no Benin figure: Labs' fallback, the stated median, labelled
            assert by["worm"]["read_from"] == "labs_fallback" and by["worm"]["ran_at"] == 0.093
            assert by["worm"]["basis"] == "median" and "median" in by["worm"]["note"]
        else:
            assert by["ebf"]["ran_at"] == pytest.approx(0.449468) and by["nmr"]["ran_at"] == 27.2


def test_mort659_is_the_models_formula_on_labs_igme_figures():
    got = labs_inputs.own("chc", "BEN", BENIN, {"mort659": 0.007832})
    m = next(n for n in got if n["input"] == "mort659")
    assert m["value"] == pytest.approx(0.007832, abs=5e-7) and "UN IGME 2024" in m["release"]


def test_rotavirus_gain_follows_the_models_rule_on_wuenic():
    came_late = {"rotavirus_vaccination": {**_fig(48.0, 2025, "WUENIC 2025", "wuenic"), "first_year": 2025}}
    assert labs_inputs.rota_gain_of(came_late, 2024)[0] == pytest.approx(0.48)
    assert labs_inputs.rota_gain_of(BENIN, 2024)[0] == 0.0
    assert labs_inputs.rota_gain_of({}, 2024)[0] == 0.0


def test_worm_is_givewells_area_mean_and_the_median_never_overrides_a_figure_of_the_models_own():
    table = labs_inputs.worm_table()
    for iso, place in engine.spec("chc")["places"].items():
        spec = place["inputs"]["worm"]
        if iso in table:
            assert table[iso]["value"] == spec, iso
        else:
            assert spec == labs_inputs.MEDIANS["worm"][0], iso
    assert labs_inputs.MEDIANS["dw_cov"][0] == engine.defaults("chc")["dw_cov"]
    assert labs_inputs.MEDIANS["worm"][0] == engine.defaults("chc")["worm"]


def test_a_zero_death_rate_or_a_country_the_model_does_not_value_is_never_run_on_labs_own_figures():
    zero = {"u5_diarrhoea_mortality": _fig(0.0, 2024, "UN IGME / CA CODE 2024", "igme_cod")}
    assert not [n for n in labs_inputs.own("chc", "SYC", zero, {"deaths": 3.5}) if n["input"] == "deaths"]
    got, notes = labs_inputs.apply("chc", {"deaths": 50.0}, BENIN, {}, {}, iso3="DZA")
    assert got["deaths"] == 50.0 and not [n for n in notes if n["input"] == "deaths"]
