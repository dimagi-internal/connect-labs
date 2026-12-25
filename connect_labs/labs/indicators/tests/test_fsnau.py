"""FSNAU's Somalia burden table: the vendored figures are the published ones, and they land on the right places."""

import pytest
from canopy_sdk.testing.built_once import built_once

from connect_labs.effectiveness.tests.helpers import boundary
from connect_labs.labs.admin_boundaries.models import AdminBoundary
from connect_labs.labs.indicators import loads, policy
from connect_labs.labs.indicators.models import NON_COMMERCIAL, IndicatorValue
from connect_labs.labs.indicators.resolve import resolve
from connect_labs.labs.indicators.sources import fsnau


def _region(name):
    return next(r for r in fsnau.regions(fsnau.read()) if r["name"] == name)


@pytest.mark.parametrize(
    "name, rate", [("Bay", 70), ("Hiraan", 62), ("Bakool", 60), ("Lower Shabelle", 56), ("Gedo", 54)]
)
def test_a_regions_rate_is_the_published_one(name, rate):
    assert round(fsnau.figures(_region(name))[fsnau.RATE]) == rate


def test_the_file_is_the_whole_published_table():
    rows = fsnau.read()
    assert _region("Banadir")["gam"] == 291_640
    assert len(rows) == 74 and len(fsnau.regions(rows)) == 18
    # The document's own TOTAL row.
    assert [sum(r[k] for r in rows) for k in ("under5", "sam", "mam", "gam")] == [
        3_888_431,
        432_770,
        1_482_350,
        1_915_120,
    ]
    assert all(r["sam"] + r["mam"] == r["gam"] for r in rows)


def _hdx(level, name, code, x):
    b = boundary(level, name, f"hdx-{code}", x, 0, iso="SOM")
    AdminBoundary.objects.filter(pk=b.pk).update(source=AdminBoundary.Source.HDX)
    return b


@built_once
def somalia(db):
    codes = {r["region"]: ".".join(r["place_code"].split(".")[:2]) for r in fsnau.read()}
    district = next(r for r in fsnau.read() if r["region"] == "Bay" and r["place_code"].count(".") == 2)
    return {
        "bay": _hdx(1, "Bay", codes["Bay"], 0),
        "banadir": _hdx(1, "Banadir", codes["Banadir"], 2),
        "district": _hdx(2, district["district"], district["place_code"], 0),
        "district_row": district,
        # geoBoundaries spells these two its own way.
        "hiiraan": boundary(1, "Hiiraan", "g-hii", 4, 0, iso="SOM"),
        "shebelle": boundary(1, "Lower Shebelle", "g-she", 6, 0, iso="SOM"),
    }


def _load():
    return loads.load_indicators(iso_codes=["SOM"], stage="acute_malnutrition")


def _value(code, place):
    return IndicatorValue.objects.get(indicator=code, boundary=place).value


def test_figures_land_on_both_boundary_sets_and_a_rerun_changes_nothing(somalia):
    _load()
    assert _value(fsnau.CASES, somalia["banadir"]) == 291_640
    assert round(_value(fsnau.RATE, somalia["bay"])) == 70
    assert _value(fsnau.CASES, somalia["district"]) == somalia["district_row"]["gam"]
    assert round(_value(fsnau.RATE, somalia["hiiraan"])) == 62
    assert round(_value(fsnau.RATE, somalia["shebelle"])) == 56
    before = IndicatorValue.objects.count()
    _load()
    assert IndicatorValue.objects.count() == before == 5 * len(fsnau.CODES)


def test_a_place_code_that_now_names_somewhere_else_gets_nothing(somalia):
    AdminBoundary.objects.filter(pk=somalia["bay"].pk).update(name="Mudug")
    rows, misses = fsnau.load()
    assert "Bay" in misses["hdx"]
    assert not any(r.boundary.pk == somalia["bay"].pk for r in rows)


def test_the_denominator_is_fsnaus_own_and_its_terms_are_not_assumed(somalia):
    _load()
    assert not IndicatorValue.objects.filter(indicator="pop_u5").exists()
    assert "fsnau" not in policy.sources("pop_u5")
    assert set(IndicatorValue.objects.values_list("license_code", flat=True)) <= set(NON_COMMERCIAL)


def test_a_region_answers_a_question_about_it(somalia):
    _load()
    got = resolve(fsnau.RATE, somalia["hiiraan"])
    assert round(got.value) == 62 and got.source == "fsnau"
