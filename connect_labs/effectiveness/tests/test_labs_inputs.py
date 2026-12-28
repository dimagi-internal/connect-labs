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


# ---------------------------------------------------------------------------------------------------- the rules


def _cand(value, year, source, release, lo=None, hi=None, n=None, survey=None):
    return {
        "value": value,
        "year": year,
        "source": source,
        "release": release,
        "survey": survey,
        "ci_low": lo,
        "ci_high": hi,
        "n": n,
        "survey_id": None,
        "url": None,
    }


#: Benin's ORS surveys (the figures as published; the intervals and sample size are made up for the arithmetic): the
#: DHS Program's 2017-18 DHS, UNICEF's copy of it, the 2021-22 MICS and the 2014 MICS.
BENIN_ORS = [
    _cand(22.2, 2017, "dhs_national", "Benin DHS 2017-18", n=1600),
    _cand(22.2, 2017, "unicef_survey", "Benin DHS 2017-18 (UNICEF)", survey="Demographic and Health Survey 2017-2018"),
    _cand(14.8, 2021, "unicef_survey", "Benin MICS 2021-22", lo=12.9, hi=16.7),
    _cand(25.4, 2014, "unicef_survey", "Benin MICS 2014", lo=22.0, hi=28.8),
]


def test_newest_is_the_default_and_keeps_todays_figure():
    assert labs_inputs.DEFAULT_RULE == labs_inputs.NEWEST
    got = labs_inputs.choose(BENIN_ORS, labs_inputs.NEWEST)
    assert got["value"] == 14.8 and got["release"] == "Benin MICS 2021-22"
    # every survey is listed once: UNICEF's copy of the DHS the DHS Program publishes is dropped
    assert [c["release"] for c in got["candidates"]] == ["Benin MICS 2021-22", "Benin DHS 2017-18", "Benin MICS 2014"]
    assert [c["used"] for c in got["candidates"]] == [True, False, False]


def test_a_standard_error_comes_from_the_interval_else_the_sample_under_a_design_effect():
    se, why = labs_inputs.se_of(BENIN_ORS[2])
    assert se == pytest.approx((16.7 - 12.9) / (2 * labs_inputs.Z95)) and "interval" in why
    se, why = labs_inputs.se_of(BENIN_ORS[0])
    assert se == pytest.approx(100 * (0.222 * 0.778 / (1600 / 2)) ** 0.5) and "sample" in why
    assert labs_inputs.se_of(_cand(30.0, 2020, "x", "x")) == (None, "")


def test_most_confident_takes_the_narrowest_recent_survey_never_an_old_one():
    got = labs_inputs.choose(BENIN_ORS, labs_inputs.CONFIDENT)
    # the 2021 MICS (se 0.97) beats the 2017 DHS (se 1.47); the 2014 MICS is more than five years older than the newest
    assert got["release"] == "Benin MICS 2021-22" and got["rule"] == labs_inputs.CONFIDENT
    tight_old = BENIN_ORS + [_cand(30.0, 2010, "unicef_survey", "Benin MICS 2010", lo=29.9, hi=30.1)]
    assert labs_inputs.choose(tight_old, labs_inputs.CONFIDENT)["release"] == "Benin MICS 2021-22"
    tight_recent = [
        _cand(14.8, 2021, "unicef_survey", "M", lo=10.0, hi=20.0),
        _cand(20.0, 2019, "dhs_national", "D", n=9000),
    ]
    assert labs_inputs.choose(tight_recent, labs_inputs.CONFIDENT)["release"] == "D"


def test_blend_weights_the_surveys_of_the_period_by_their_variance():
    a = _cand(14.8, 2021, "unicef_survey", "MICS 2021", lo=12.9, hi=16.7)
    b = _cand(20.0, 2019, "dhs_national", "DHS 2019", lo=17.0, hi=23.0)
    old = _cand(40.0, 2012, "dhs_national", "DHS 2012", lo=38.0, hi=42.0)
    got = labs_inputs.choose([a, b, old], labs_inputs.BLEND)
    wa, wb = 1 / labs_inputs.se_of(a)[0] ** 2, 1 / labs_inputs.se_of(b)[0] ** 2
    assert got["value"] == pytest.approx((14.8 * wa + 20.0 * wb) / (wa + wb))
    assert got["year"] == 2021 and "(blend)" in got["release"]
    assert [c["used"] for c in got["candidates"]] == [True, True, False]
    assert sum(c["weight"] for c in got["candidates"]) == pytest.approx(1.0, abs=0.002)
    # without an uncertainty for every survey, the period's surveys count equally
    c = _cand(20.0, 2019, "dhs_national", "DHS 2019")
    assert labs_inputs.choose([a, c], labs_inputs.BLEND)["value"] == pytest.approx(17.4)
    # one survey in the period is that survey
    assert labs_inputs.choose([a, old], labs_inputs.BLEND)["value"] == 14.8


def test_the_rule_rides_the_link_and_the_published_figures_ignore_it():
    assert labs_inputs.from_params({"input_rule": "blend"}) == {"input_rule": "blend"}
    assert labs_inputs.from_params({"input_rule": "newest"}) == {}
    assert labs_inputs.from_params({"input_rule": "nonsense"}) == {}
    assert choices.from_params({"input_rule": "confident"})["input_rule"] == "confident"
    assert labs_inputs.rule_of({}) == labs_inputs.NEWEST
    note = labs_inputs.pick("chc", "ors", 0.2, {"year": 2018}, {**BENIN_ORS[2], "candidates": BENIN_ORS}, "blend")
    assert note["rule"] == "blend" and note["candidates"] and not note["fallback"]
    assert note["value"] == pytest.approx(0.148)  # one survey within three years of the newest


def test_every_rule_records_what_picked_each_value_and_from_what(figures):
    held = {"BEN": {"ors_coverage": {**BENIN_ORS[2], "candidates": BENIN_ORS}}}
    spec = engine.country("chc", "BEN")["inputs"]
    for rule in labs_inputs.RULES:
        _, notes = labs_inputs.apply(
            "chc", dict(spec), held["BEN"], spec, engine.place_input_sources("chc", "BEN") or {}, iso3="BEN", rule=rule
        )
        ors = next(n for n in notes if n["input"] == "ors")
        assert ors["rule"] == rule and len(ors["candidates"]) == 3


def test_deworming_with_no_survey_takes_whos_programme_figure_before_the_median():
    held = {"deworming_presac_admin": {"value": 64.44, "year": 2024, "source": "who_pct", "release": "WHO PCT 2024"}}
    spec = engine.country("chc", "BEN")["inputs"]
    _, notes = labs_inputs.apply("chc", dict(spec), held, spec, {"dw_cov": {"basis": "median"}}, iso3="BEN")
    dw = next(n for n in notes if n["input"] == "dw_cov")
    assert (
        dw["value"] == pytest.approx(0.6444) and dw["basis"] == "admin" and dw["indicator"] == "deworming_presac_admin"
    )
    _, notes = labs_inputs.apply("chc", dict(spec), {}, spec, {"dw_cov": {"basis": "median"}}, iso3="BEN")
    assert next(n for n in notes if n["input"] == "dw_cov")["labs_fallback"]
    # a programme figure at 100% (more treatments than children) or over ten years old is no coverage: the median
    for bad in ({"value": 100.0, "year": 2020}, {"value": 60.0, "year": 2010}):
        held = {"deworming_presac_admin": {**bad, "source": "who_pct", "release": "WHO PCT"}}
        _, notes = labs_inputs.apply("chc", dict(spec), held, spec, {"dw_cov": {"basis": "median"}}, iso3="BEN")
        assert next(n for n in notes if n["input"] == "dw_cov")["labs_fallback"], bad


def test_an_areas_worm_burden_is_the_countrys_moved_by_its_worm_prevalence():
    from types import SimpleNamespace

    area_b = SimpleNamespace(admin_level=1, name="Alibori")
    area = SimpleNamespace(value=30.0, year=2024, source="espen", measured_at=area_b, boundary=area_b, extra={})

    class Ctx:
        country_inputs = {"worm": 0.2}

        def get(self, indicator):
            return area if indicator == "sth_prevalence" else None

        def country_row(self, indicator, source, year):
            return SimpleNamespace(value=15.0) if (indicator, source) == ("sth_prevalence", "espen") else None

    v = baseline.RECIPES["chc"]["worm"](Ctx(), "worm")
    assert v.value == pytest.approx(0.4) and v.level == "state or province" and "sth_prevalence" in v.source


def test_the_country_page_names_the_rule_and_every_survey_it_chose_from():
    note = labs_inputs.pick("chc", "ors", 0.2, {"year": 2018}, {**BENIN_ORS[2], "candidates": BENIN_ORS}, "newest")
    text = register.rule_text(note)
    assert text.startswith("Rule: Newest survey (v1).")
    assert "Other rules would give:" in text
    assert (
        "Benin MICS 2021-22 14.8% ±1.9 (used)" in text and "Benin DHS 2017-18 22.2%" in text and "(not used)" in text
    )


def test_a_regions_own_figure_names_its_source_and_how_it_was_made():
    how = {"source": "espen 2024 (sth_prevalence)", "how": "the country's worm burden x ...", "measured_at": "Kwara"}
    place = {
        "name": "Kwara",
        "country": "Nigeria",
        "iso3": "NGA",
        "units": 1000.0,
        "measures": {},
        "inputs": {"worm": 0.47},
        "inputs_how": {"worm": how},
    }
    row = market.size("chc", {"k": place}, {}, 6.0)["rows"][0]
    assert row["local_inputs"] == ["worm"] and row["local_how"] == {"worm": how}


# ---------------------------------------------------------------------------------------------------- modelled figures


LBD = {"value": 25.1, "year": 2017, "source": "ihme_lbd", "release": "IHME LBD ORT 2017", "ci_low": 11.95,
       "ci_high": 40.8, "modelled": True}  # fmt: skip


def test_newest_is_the_newest_survey_never_a_modelled_figure():
    older_survey = _cand(22.2, 2014, "dhs", "Benin DHS 2014", n=300)
    got = labs_inputs.choose([older_survey, LBD], labs_inputs.NEWEST)
    assert got["release"] == "Benin DHS 2014"
    assert [c.get("modelled", False) for c in got["candidates"]] == [True, False]


def test_blend_and_confident_may_take_the_modelled_figure_in_the_period():
    survey = _cand(22.2, 2017, "dhs", "Benin DHS 2017 (Alibori)", n=120)
    blend = labs_inputs.choose([survey, LBD], labs_inputs.BLEND)
    assert all(c["used"] for c in blend["candidates"]) and 22.2 < blend["value"] < 25.1
    tight = {**LBD, "ci_low": 24.0, "ci_high": 26.2}
    assert labs_inputs.choose([survey, tight], labs_inputs.CONFIDENT)["release"] == "IHME LBD ORT 2017"


def test_a_regions_survey_inputs_follow_the_rule_and_newest_moves_nothing():
    cands = {"ors": [_cand(22.2, 2017, "dhs", "Benin DHS 2017 (Alibori)", n=120), LBD]}
    inputs = {"ors": 0.222}
    same, notes = labs_inputs.place_rule("chc", inputs, cands, {"ors": 0.148}, labs_inputs.NEWEST)
    assert same["ors"] == 0.222 and notes[0]["rule"] == "newest" and len(notes[0]["candidates"]) == 2
    moved, notes = labs_inputs.place_rule("chc", inputs, cands, {"ors": 0.148}, labs_inputs.BLEND, trust=1.0)
    assert 0.222 < moved["ors"] < 0.251 and notes[0]["kind"] == "labs_place"
    half, _ = labs_inputs.place_rule("chc", inputs, cands, {"ors": 0.148}, labs_inputs.BLEND, trust=0.5)
    assert half["ors"] == pytest.approx(0.148 + 0.5 * (moved["ors"] - 0.148))


def test_the_same_survey_dated_by_its_start_and_by_its_end_is_one_survey():
    held = {
        "value": 20.1,
        "year": 2019,
        "source": "dhs_national",
        "release": "Gabon DHS 2019",
        "survey_id": "GA2019DHS",
    }
    note = labs_inputs.pick(
        "chc", "ors", 0.2, {"year": 2021, "source": "Demographic and Health Survey 2019-2021"}, held
    )
    assert not note["fallback"] and note["value"] == pytest.approx(0.201)
    by_id = {"year": 2021, "source": "Gabon DHS 2019-21 (GA2019DHS), DHS Program Indicator Data API"}
    assert not labs_inputs.pick("chc", "vas", 0.195, by_id, {**held, "value": 19.5})["fallback"]
    newer = labs_inputs.pick("chc", "ors", 0.2, {"year": 2021, "source": "Gabon MICS 2021"}, held)
    assert newer["fallback"]  # a genuinely newer survey still stands


def test_no_wuenic_coverage_is_labs_own_zero_once_the_stage_has_run_for_the_country():
    ran = {"u5_diarrhoea_mortality": {"value": 120.0, "year": 2024, "source": "igme_cod", "release": "x"}}
    note = labs_inputs._rota(ran, 0.0, 2024)
    assert note["value"] == 0.0 and note["source"] == "wuenic" and "no rotavirus" in note["how"]
    assert labs_inputs._rota({}, 0.0, 2024) is None


# ---------------------------------------------------------------------------------------------------- provenance


def test_every_rule_is_registered_with_a_version_and_the_names_callers_use_still_resolve():
    from connect_labs.effectiveness import provenance

    assert set(labs_inputs.RULES) == set(provenance.RULES) >= {"newest", "confident", "blend"}
    assert labs_inputs.DEFAULT_RULE == "newest"
    for r in provenance.RULES.values():
        assert r.version >= 1 and r.label and r.summary
    d = provenance.describe()
    assert d["default_rule"] == "newest" and {a["key"] for a in d["assumptions"]} >= {"trust_pull", "spec_figure"}


def test_a_value_records_its_rule_version_alternatives_and_assumptions():
    note = labs_inputs.pick("chc", "ors", 0.2, {"year": 2018}, {**BENIN_ORS[2], "candidates": BENIN_ORS}, "newest")
    assert note["rule"] == "newest" and note["rule_version"] == 1
    assert set(note["alternatives"]) == {"newest", "confident", "blend"}
    assert note["alternatives"]["newest"] == pytest.approx(note["value"])
    assert "survey_counted_once" in note["assumptions"]  # UNICEF's copy of the DHS was dropped


def test_fallbacks_and_the_trust_dial_name_themselves():
    none = labs_inputs.pick("chc", "ors", 0.2, {"year": 2018, "source": "x"}, None)
    assert none["assumptions"] == ["spec_figure"]
    assert labs_inputs.labs_fallback("dw_cov", 0.46)["assumptions"] == ["median_fallback"]
    held = {"vitamin_a_two_dose": {"value": 60.0, "year": 2023, "source": "unicef_admin", "release": "x"}}
    assert labs_inputs.admin_figure("vas", held, 0.5)["assumptions"] == ["admin_fallback"]
    spec = engine.country("chc", "BEN")["inputs"]
    held = {"ors_coverage": {**BENIN_ORS[2], "candidates": BENIN_ORS}}
    _, notes = labs_inputs.apply("chc", dict(spec), held, spec, {}, iso3="BEN", trust=0.5)
    assert "trust_pull" in next(n for n in notes if n["input"] == "ors")["assumptions"]


def test_a_record_never_cites_an_unregistered_assumption():
    from connect_labs.effectiveness import provenance

    with pytest.raises(KeyError):
        provenance.record(value=1.0, assumptions=["made_up"])
    rec = provenance.record(value=0.2, rule="blend", assumptions=["trust_pull", "trust_pull"])
    assert rec["rule"] == {"key": "blend", "version": 1, "label": "Blend of recent figures"}
    assert rec["assumptions"] == ["trust_pull"]


def test_a_new_rule_is_one_registration_and_every_surface_lists_it(monkeypatch):
    from connect_labs.effectiveness import provenance

    monkeypatch.setattr(provenance, "RULES", dict(provenance.RULES))
    provenance.register_rule(
        provenance.Rule("oldest", 1, "Oldest survey", "For a test.", lambda cs, p: ([(cs[-1], 1.0)], "the oldest"))
    )
    got = labs_inputs.choose(BENIN_ORS, "oldest")
    assert got["rule"] == "oldest" and got["value"] == 25.4  # the 2014 MICS, the oldest distinct survey
    assert "oldest" in got["alternatives"] and "oldest" in {r["key"] for r in provenance.describe()["rules"]}


def test_mortality_values_name_their_baseline_method_from_the_same_registry():
    from connect_labs.effectiveness import provenance, sources

    assert set(provenance.METHODS) == set(sources.METHODS)
    ref = provenance.method_ref("average")
    assert ref == {
        "family": "baseline_method",
        "key": "average",
        "version": 1,
        "label": "Geometric blend of the families",
    }
    assert provenance.record(value=30.0, rule=ref)["rule"]["family"] == "baseline_method"
    assert {m["key"] for m in provenance.describe()["baseline_methods"]} == set(sources.METHODS)


# --------------------------------------------------------------------------------------------------- the source picker


def _un(value, year, source="igme", **extra):
    return {"value": value, "year": year, "source": source, "release": f"{source} {year}", **extra}


#: A UN release the vendored specs do not carry yet: each figure well away from the published model's own.
NEWER_UN = {
    "NGA": {
        "u5_diarrhoea_mortality": _un(200.0, 2025, "igme_cod"),
        "rotavirus_vaccination": _un(60.0, 2025, "wuenic", first_year=2022),
        "nmr": _un(30.0, 2025),
        "imr": _un(60.0, 2025),
    }
}
ON_GBD = {"baseline_method": "latest", "sources": "gbd"}


def _ran_at(row, key):
    return next(i["value"] for i in row["baseline_inputs"] if i["key"] == key)


def _sized_places(model, base, places, trust=1.0):
    """Places of any level sized as Market size sizes them: the run, and its rows by name."""
    run = {
        "places": places,
        "overrides": {},
        "bar": 1.0,
        "dials": dict(sizing.KNOB_DEFAULT),
        "place_risk": True,
        "target": None,
        "limits": None,
    }
    run = sizing_hooks.prepare_values(dict(base), trust, model, run)
    out = sizing._size(model, trust, run)
    sizing_hooks.spread_rows(model, out, run)
    return run, {r["name"]: r for r in out["rows"]}


@pytest.fixture
def newer_un(monkeypatch):
    monkeypatch.setattr(sizing_hooks, "national_figures", lambda: NEWER_UN)


@pytest.mark.parametrize("model", ["chc", "mbw"])
def test_a_chosen_source_is_run_at_its_own_figure_whatever_un_release_labs_holds(newer_un, model):
    row = _rows(model, ON_GBD)["NGA"]
    for key, value in sources._figure("gbd", model, "NGA")["values"].items():
        assert _ran_at(row, key) == pytest.approx(value)


@pytest.mark.parametrize("exact_places", [sizing_hooks.EXACT_SPREAD_PLACES, 0])
def test_the_bracket_quotes_labs_un_figure_and_what_choosing_each_source_gives(newer_un, monkeypatch, exact_places):
    # 0: a long table works a country's bracket out once, on the country's own inputs
    monkeypatch.setattr(sizing_hooks, "EXACT_SPREAD_PLACES", exact_places)
    row = _rows("chc")["NGA"]
    shown = {s["source"]: s for s in row["source_spread"]}
    assert (shown["igme"]["value"], shown["igme"]["year"]) == (200.0, 2025)
    assert shown["igme"]["multiple"] == pytest.approx(row["multiple"])
    assert shown["gbd"]["multiple"] == pytest.approx(_rows("chc", ON_GBD)["NGA"]["multiple"])


def test_a_blend_takes_labs_un_figure(newer_un):
    gbd = sources._figure("gbd", "chc", "NGA")["values"]["deaths"]
    row = _rows("chc", {"baseline_method": "average", "sources": "igme,gbd"})["NGA"]
    assert _ran_at(row, "deaths") == pytest.approx((200.0 * gbd) ** 0.5)


def test_the_default_baseline_moves_nothing_on_labs_figures(newer_un):
    chc, mbw = _rows("chc")["NGA"], _rows("mbw")["NGA"]
    assert _ran_at(chc, "deaths") == 200.0 and _ran_at(chc, "rota_gain") == 0.0
    assert (_ran_at(mbw, "nmr"), _ran_at(mbw, "imr")) == (30.0, 60.0)


def test_the_published_figures_keep_the_models_own_un_estimate_in_the_picker(newer_un):
    spec = engine.country("chc", "NGA")["inputs"]["deaths"]
    row = _rows("chc", PUBLISHED)["NGA"]
    assert next(s["value"] for s in row["source_spread"] if s["source"] == "igme") == spec
    gbd = sources._figure("gbd", "chc", "NGA")["values"]["deaths"]
    assert _ran_at(_rows("chc", {**PUBLISHED, **ON_GBD})["NGA"], "deaths") == pytest.approx(gbd)


def test_kangaroo_cares_reference_stays_on_the_published_newborn_mortality(newer_un):
    published = engine.country("mbw", "NGA")["inputs"]["nmr"]
    assert sources._figure("igme", "kc", "NGA")["values"] == {"nmr": published}


@pytest.mark.parametrize("trust", [0.0, 0.5, 1.0])
def test_a_chosen_source_is_run_at_its_own_figure_at_any_trust(newer_un, trust):
    # trust pulls Labs' UN figure toward the published one, and the source replaces the figure that results
    gbd = sources._figure("gbd", "chc", "NGA")["values"]["deaths"]
    nga = {"name": "Nigeria", "iso3": "NGA", "units": 1000}
    run, _ = _sized_places("chc", ON_GBD, {"nga": nga}, trust)
    assert run["_record"][("NGA", "Nigeria")][1]["deaths"] == pytest.approx(gbd)
    default, _ = _sized_places("chc", {}, {"nga": nga}, trust)
    spec = engine.country("chc", "NGA")["inputs"]["deaths"]
    assert default["_record"][("NGA", "Nigeria")][1]["deaths"] == pytest.approx(spec + trust * (200.0 - spec))


@pytest.mark.parametrize("exact_places", [sizing_hooks.EXACT_SPREAD_PLACES, 0])
def test_a_region_with_its_own_pattern_is_levelled_to_the_chosen_source(newer_un, monkeypatch, exact_places):
    # its own death rate is the published country figure x its ratio, so that is what the source's figure replaces
    monkeypatch.setattr(sizing_hooks, "EXACT_SPREAD_PLACES", exact_places)
    gbd = sources._figure("gbd", "chc", "NGA")["values"]["deaths"]
    spec = engine.country("chc", "NGA")["inputs"]["deaths"]
    places = {
        "region": {"name": "A region", "iso3": "NGA", "units": 1000, "inputs": {"deaths": spec * 1.2}},
        "country": {"name": "Nigeria", "iso3": "NGA", "units": 1000},
    }
    run, on_gbd = _sized_places("chc", ON_GBD, places)
    assert run["_record"][("NGA", "A region")][1]["deaths"] == pytest.approx(gbd * 1.2)
    _, default = _sized_places("chc", {}, places)
    for name in ("A region", "Nigeria"):
        shown = {s["source"]: s for s in default[name]["source_spread"]}
        assert shown["igme"]["multiple"] == pytest.approx(default[name]["multiple"])
        if exact_places or name == "Nigeria":
            assert shown["gbd"]["multiple"] == pytest.approx(on_gbd[name]["multiple"])


OLDER_UN = {
    "NGA": {
        "u5_diarrhoea_mortality": _un(200.0, 2021, "igme_cod"),
        "rotavirus_vaccination": _un(60.0, 2025, "wuenic", first_year=2022),
    }
}


def test_an_older_un_figure_stays_the_default_and_keeps_its_rotavirus_gain_to_itself(monkeypatch):
    monkeypatch.setattr(sizing_hooks, "national_figures", lambda: OLDER_UN)
    default = _rows("chc")["NGA"]
    # "most recent" names the UN estimate for a country: a copy ending before GBD 2023 does not hand it to GBD
    assert _ran_at(default, "deaths") == 200.0 and _ran_at(default, "rota_gain") == pytest.approx(0.6)
    on_gbd = _rows("chc", ON_GBD)["NGA"]
    # the vaccine came in after the 2021 UN rate but by GBD's 2023, so only the UN rate has it taken out
    assert _ran_at(on_gbd, "rota_gain") == 0.0
    shown = {s["source"]: s["multiple"] for s in default["source_spread"]}
    assert shown["igme"] == pytest.approx(default["multiple"])
    assert shown["gbd"] == pytest.approx(on_gbd["multiple"])
