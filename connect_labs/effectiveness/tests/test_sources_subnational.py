"""GBD's own state and province figures (``data/sources/ihme_gbd2023/subnational/``): a place GBD estimates in its
own right takes GBD's figure for it, not its country's ratio laid on the UN estimate's state pattern (2026-12-03)."""

from __future__ import annotations

import csv

import pytest

from connect_labs.effectiveness import sources, stances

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
    st = stances.baseline(stances.from_params({"sources": "gbd"}))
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
    st = stances.baseline(stances.from_params({"baseline_method": "average"}))
    kaduna = _gbd("chc/u5_diarrhea_death_rate_2023.csv", "deaths_per_100k", "Kaduna")
    moved, _ = sources.apply(st, "chc", "NGA", {"deaths": 540.0}, place_name="Kaduna")
    assert moved["deaths"] == pytest.approx((540.0 * kaduna) ** 0.5)


def test_mbw_takes_the_states_newborn_and_infant_mortality_as_a_pair():
    st = stances.baseline(stances.from_params({"sources": "gbd"}))
    moved, _ = sources.apply(st, "mbw", "NGA", {"nmr": 40.0, "imr": 70.0}, place_name="Kano")
    assert moved["nmr"] == pytest.approx(_gbd("shared/nmr_2023.csv", "nmr_per_1000_both", "Kano"))
    assert moved["imr"] == pytest.approx(_gbd("shared/imr_2023.csv", "imr_per_1000_both", "Kano"))


def test_kangaroo_care_risk_uses_the_states_own_newborn_mortality():
    st = stances.baseline(stances.from_params({"sources": "gbd"}))
    kano = _gbd("shared/nmr_2023.csv", "nmr_per_1000_both", "Kano")
    got = sources.kc_risk(st, "NGA", place_name="Kano", local_nmr=40.0)
    assert got["area"] is True
    assert 40.0 * got["factor"] == pytest.approx(kano)
    national = sources.kc_risk(st, "NGA")
    assert got["country_factor"] == pytest.approx(national["factor"])
