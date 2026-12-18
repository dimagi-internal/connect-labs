"""One per-country table (``sizing.country_market``, built as Market size builds a place): Results by country, Rank
countries, Compare, the every-source line, ``cea_model_run``'s places and Market size are views over it, so a
country's multiple is the same on each."""

import pytest

from connect_labs.effectiveness import engine, market, place_risk, sizing, sizing_hooks, valuation
from connect_labs.effectiveness.views import results

COUNTRIES = ("NGA", "KEN", "UGA", "IND", "COD")


def _market_size(model: str, iso3: str) -> float:
    """The country on Market size: its people (any count), its newborn mortality as ``people.attach_risk`` gives it,
    the scenario's hooks at their defaults."""
    nmr = place_risk.national_nmr(iso3)
    place = {"name": iso3, "iso3": iso3, "units": 12_345, "measures": {"nmr": nmr, "nmr_country": nmr}}
    run = sizing_hooks.prepare_values({}, 1.0, model, {"overrides": {}, "dials": {"reach": 100, "effect": 100}})
    got = market.size(
        model, {iso3: place}, {}, valuation.bar(), adjust=run["adjust"], risk_source=run.get("risk_source")
    )
    return got["rows"][0]["multiple"]


def _mcp_places(model: str) -> dict:
    from connect_labs.mcp.tools import cea

    return {p["iso3"]: p for p in cea._model_run(model, None, ["places"], None, None)["places"]}


@pytest.mark.parametrize("model", engine.MODELS)
def test_a_countrys_multiple_is_the_same_on_every_surface(model):
    shown = results.with_sources(model, results.country_places(model))  # Results by country, Rank, Compare
    rows = {r["iso3"]: r for r in sizing_hooks.country_rows(model, {})}  # the every-source line, cea_model_run
    mcp = _mcp_places(model)
    assert len(shown) == len(rows) == len(mcp) == 47
    for p in shown:
        iso3 = p["iso3"]
        x = p["x"]
        assert rows[iso3]["multiple"] == pytest.approx(x)
        assert mcp[iso3]["x"] == pytest.approx(x) and mcp[iso3]["baseline"]["multiple"] == pytest.approx(x)
        if iso3 in COUNTRIES:
            assert _market_size(model, iso3) == pytest.approx(x)


@pytest.mark.parametrize("model", engine.MODELS)
def test_the_headline_and_its_lowest_come_from_the_same_row(model):
    base = {"baseline_method": "latest", "sources": "gbd"}
    for p in results.with_sources(model, results.country_places(model, base)):
        row = next(r for r in sizing.country_market(model, base) if r["iso3"] == p["iso3"])
        assert p["x"] == pytest.approx(row["multiple"])
        if p.get("by_source"):
            assert p["lowest"] == pytest.approx(results.by_source(row["source_spread"])["lowest"])


def test_kangaroo_care_places_are_returned_by_the_tool():
    # ``cea_model_run include=places`` returned nothing for Kangaroo Care while it read the spec's own places
    got = _mcp_places("kc")
    assert got["NGA"]["input_sources"]["post_ref"]["source"].startswith("4 x newborn mortality")
    assert got["UGA"]["baseline"]["risk"] == pytest.approx(place_risk.MODEL_SETS["kc"]["UGA"])


def test_a_place_reproduces_its_multiple_from_its_inputs():
    from connect_labs.effectiveness import explore

    for model in engine.MODELS:
        p = results.country_places(model)[0]
        assert explore.run(model, p["inputs"])["headline"]["multiple"] == pytest.approx(p["x"])
