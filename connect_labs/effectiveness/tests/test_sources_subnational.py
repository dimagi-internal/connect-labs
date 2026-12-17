"""GBD's own state and province figures (``data/sources/ihme_gbd2023/subnational/``): a place GBD estimates in its
own right takes GBD's figure for it, not its country's ratio laid on the UN estimate's state pattern (2026-12-03)."""

from __future__ import annotations

import csv

import pytest

from connect_labs.effectiveness import choices, sources

SUB = sources.SUB_DIR


def _gbd(rel, col, name):
    with (SUB / rel).open(encoding="utf-8") as f:
        return float(next(r for r in csv.DictReader(f) if r["location_name"] == name)[col])


def test_every_unit_file_covers_the_units_it_says():
    units = list(csv.DictReader((SUB / "units.csv").open(encoding="utf-8")))
    assert len(units) == 144 and {u["country_iso3"] for u in units} == {"NGA", "KEN", "ETH", "ZAF", "IND", "PAK"}
    for (model, key), years in sources.GBD_FILES.items():
        for year, (rel, col) in years.items():
            got = sources._gbd_sub_csv(rel, col)
            assert len(got) == 144, (rel, len(got))


@pytest.mark.parametrize(
    "iso, name, gbd",
    [
        ("NGA", "Kaduna", "Kaduna"),
        ("NGA", "Abuja Federal Capital Territory", "FCT (Abuja)"),
        ("NGA", "Niger", "Niger"),
        ("PAK", "Punjab", "Punjab"),
        ("IND", "Punjab", "Punjab"),
        ("IND", "Ladakh", "Jammu & Kashmir and Ladakh"),
        ("IND", "Puducherry", "Other Union Territories"),
        ("ETH", "Beneshangul Gumu", "Benishangul-Gumuz"),
        ("ZAF", "Nothern Cape", "Northern Cape"),
        ("KEN", "Tharaka", "Tharaka Nithi"),
    ],
)
def test_a_place_name_finds_its_gbd_unit(iso, name, gbd):
    assert sources.gbd_unit(iso, name)[1] == gbd


def test_the_same_name_in_two_countries_is_two_units_and_a_country_is_none():
    assert sources.gbd_unit("IND", "Punjab")[0] != sources.gbd_unit("PAK", "Punjab")[0]
    assert sources.gbd_unit("NGA", "Nigeria") is None
    assert sources.gbd_unit("UGA", "Kampala") is None  # GBD does not split Uganda


def test_choosing_gbd_puts_a_state_on_gbds_own_figure():
    st = choices.baseline(choices.from_params({"sources": "gbd"}))
    kaduna = _gbd("chc/u5_diarrhea_death_rate_2023.csv", "deaths_per_100k", "Kaduna")
    moved, notes = sources.apply(st, "chc", "NGA", {"deaths": 540.0}, place_name="Kaduna")
    assert moved["deaths"] == pytest.approx(kaduna)
    assert notes[0]["area"] is True
    # a country GBD does not split keeps the country ratio on the place's own pattern
    own = sources._own("chc", "UGA")["deaths"]
    country = sources._figure("gbd", "chc", "UGA")["values"]["deaths"]
    moved, notes = sources.apply(st, "chc", "UGA", {"deaths": 2 * own}, place_name="Kampala")
    assert moved["deaths"] == pytest.approx(2 * country)
    assert notes[0]["area"] is False


def test_a_blend_averages_the_states_own_figures():
    st = choices.baseline(choices.from_params({"baseline_method": "average"}))
    kaduna = _gbd("chc/u5_diarrhea_death_rate_2023.csv", "deaths_per_100k", "Kaduna")
    moved, _ = sources.apply(st, "chc", "NGA", {"deaths": 540.0}, place_name="Kaduna")
    assert moved["deaths"] == pytest.approx((540.0 * kaduna) ** 0.5)


def test_mbw_takes_the_states_newborn_and_infant_mortality_as_a_pair():
    st = choices.baseline(choices.from_params({"sources": "gbd"}))
    moved, _ = sources.apply(st, "mbw", "NGA", {"nmr": 40.0, "imr": 70.0}, place_name="Kano")
    assert moved["nmr"] == pytest.approx(_gbd("shared/nmr_2023.csv", "nmr_per_1000_both", "Kano"))
    assert moved["imr"] == pytest.approx(_gbd("shared/imr_2023.csv", "imr_per_1000_both", "Kano"))


def test_kangaroo_care_risk_uses_the_states_own_newborn_mortality():
    st = choices.baseline(choices.from_params({"sources": "gbd"}))
    kano = _gbd("shared/nmr_2023.csv", "nmr_per_1000_both", "Kano")
    got = sources.kc_risk(st, "NGA", place_name="Kano", local_nmr=40.0)
    assert got["area"] is True
    assert 40.0 * got["factor"] == pytest.approx(kano)
    national = sources.kc_risk(st, "NGA")
    assert got["country_factor"] == pytest.approx(national["factor"])


class TestTheDefaultIsTheNewestEstimate:
    """The default baseline method (``newest``, Jon 2026-12-03): per place the most recent estimate held for it."""

    def test_an_empty_link_is_newest_and_a_sources_only_link_still_means_that_source(self):
        assert sources.from_params({}) == {} and sources.method({}) == "newest"
        assert sources.is_default({}) and not sources.moves_nothing({})
        assert sources.method(sources.from_params({"sources": "gbd"})) == "latest"
        assert sources.from_params({"sources": "gbd"}) == {"sources": "gbd"}
        un = sources.from_params({"baseline_method": "latest"})
        assert un == {"baseline_method": "latest"} and sources.moves_nothing(un)
        assert sources.from_params({"baseline_method": "newest", "sources": "igme,gbd"}) == {}

    def test_a_country_keeps_the_un_estimate_which_is_newer_than_gbd_2023(self):
        assert sources.resolve({}, "chc", "NGA") is None
        assert sources.apply({}, "chc", "NGA", {"deaths": 540.0}) == ({"deaths": 540.0}, [])
        assert sources.kc_risk({}, "NGA") is None

    def test_a_state_gbd_estimates_takes_gbd_2023_over_igmes_2021_small_area_figure(self):
        kaduna = _gbd("chc/u5_diarrhea_death_rate_2023.csv", "deaths_per_100k", "Kaduna")
        moved, notes = sources.apply({}, "chc", "NGA", {"deaths": 540.0}, place_name="Kaduna")
        assert moved["deaths"] == pytest.approx(kaduna)
        note = next(n for n in notes if n["input"] == "deaths")
        assert note["area"] is True and note["source"] == "gbd" and "most recent" in note["how"]
        assert "2021" in note["how"]  # it says what it was newer than

    def test_a_state_gbd_does_not_split_keeps_the_un_estimate(self):
        assert sources.apply({}, "chc", "UGA", {"deaths": 300.0}, place_name="Kampala") == ({"deaths": 300.0}, [])

    def test_kangaroo_care_in_a_gbd_state_takes_gbds_newborn_mortality_and_reference(self):
        k = sources.kc_risk({}, "NGA", place_name="Kaduna", local_nmr=40.0)
        assert k["area"] is True and k["family"] == "gbd"
        assert k["reference"] == pytest.approx(sources.kc_reference("gbd", "NGA")[0])

    def test_the_page_offers_the_un_estimate_by_name(self):
        rows = {c["label"]: c["params"] for c in sources.choices()}
        assert rows["UN estimate (IGME 2024)"] == {"baseline_method": "latest"}
        assert next(c for c in sources.choices() if c["params"] == {})["label"].startswith("Most recent estimate")


@pytest.mark.parametrize("model", ["chc", "mbw"])
def test_the_ihme_figure_beside_a_state_is_ihmes_own_figure_for_it_not_the_countrys(model):
    """Market size's and Rank countries' IHME column for a state GBD splits out: the state at GBD's figure for it, as
    choosing IHME gives; a place GBD does not split keeps its country's figure levelled by the place."""
    from connect_labs.effectiveness import engine, sizing_hooks

    def spread_for(iso, name):
        row = {"iso3": iso, "name": name, "multiple": 10.0, "deaths_averted": 100.0, "risk_basis": "place"}
        sizing_hooks.spread_rows(model, {"rows": [row]}, {})
        return next(f for f in row["source_spread"] if f["source"] == "gbd")

    own = {**engine.defaults(model), **engine.country(model, "NGA")["inputs"]}
    area = sources._area_figure("gbd", model, "NGA", {"unit": sources.gbd_unit("NGA", "Borno"), "name": "Borno"})
    x = sizing_hooks._x_and_d
    want = 10.0 * x(model, sizing_hooks._alt_inputs(model, "NGA", own, area, area_values=True))[0] / x(model, own)[0]
    got = spread_for("NGA", "Borno")
    assert got["multiple"] == pytest.approx(want) and "Borno" in got["release"]
    assert got["values"] == area["values"]
    # Benin has no GBD split: its region keeps the country's figure
    ben = spread_for("BEN", "Alibori")
    assert "Alibori" not in ben["release"]
