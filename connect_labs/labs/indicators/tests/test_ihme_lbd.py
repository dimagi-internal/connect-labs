"""IHME Local Burden of Disease estimates on our boundaries: internal testing only (owner, 19 Dec 2026), matched to
the boundaries Labs owns by shapeID, else by name, and never exportable."""

from types import SimpleNamespace

from connect_labs.labs.indicators import measures
from connect_labs.labs.indicators.models import INTERNAL_ONLY, NON_COMMERCIAL, License, Source
from connect_labs.labs.indicators.sources import ihme_lbd


def _rec(level, sid, name, ind="ors_coverage", value="25.085", lo="11.9512", hi="40.8242"):
    return {
        "iso3": "BEN",
        "admin_level": str(level),
        "shape_id": sid,
        "shape_name": name,
        "indicator": ind,
        "year": "2017",
        "value": value,
        "lower": lo,
        "upper": hi,
        "cells": "1263",
        "weight": "35575.7",
    }


def _b(pk, level, sid, name):
    return SimpleNamespace(pk=pk, iso_code="BEN", admin_level=level, boundary_id=sid, name=name)


def test_a_place_is_matched_by_shape_id_else_by_name_and_carries_the_internal_licence():
    country, alibori, borgou = _b(1, 0, "OLD0", "Benin"), _b(2, 1, "S1", "Alibori"), _b(3, 1, "OLD-B", "Borgou")
    names = SimpleNamespace(match=lambda n: borgou if n == "Borgou" else None)
    rows, misses = ihme_lbd.rows_for(
        [_rec(0, "NEW0", "Benin"), _rec(1, "S1", "Alibori"), _rec(1, "NEW-B", "Borgou"), _rec(1, "X", "Nowhere")],
        [country, alibori, borgou],
        matchers={("BEN", 1): names},
    )
    assert [r.boundary.name for r in rows] == ["Benin", "Alibori", "Borgou"]
    assert misses == ["BEN ADM1 Nowhere"]
    r = rows[1]
    assert (r.indicator, r.value, r.ci_low, r.ci_high) == ("lbd_ors_coverage", 25.085, 11.9512, 40.8242)
    assert r.source == Source.IHME_LBD and r.license_code == License.IHME_INTERNAL
    assert "internal testing only" in r.source_ref.lower() and r.extra["internal_only"]
    assert License.IHME_INTERNAL in INTERNAL_ONLY and License.IHME_INTERNAL in NON_COMMERCIAL


def test_its_own_codes_never_the_survey_indicators_and_none_is_targetable():
    assert set(ihme_lbd.CODES) == {m[0] for m in ihme_lbd.MEASURES.values()}
    for code in ihme_lbd.CODES:
        assert code.startswith("lbd_") and code in measures.MEASURES and code not in measures.TARGETABLE


def test_the_vendored_file_reads_and_names_every_indicator():
    recs = ihme_lbd.read()
    assert len(recs) > 30_000 and {r["indicator"] for r in recs} == set(ihme_lbd.MEASURES)
    kano = next(r for r in recs if r["shape_name"] == "Kano" and r["indicator"] == "nmr" and r["admin_level"] == "1")
    # IHME's own state table: 50.49 per 1,000 (2017)
    assert abs(float(kano["value"]) - 50.49) < 0.5 and float(kano["lower"]) < float(kano["value"]) < float(
        kano["upper"]
    )


def test_diarrhoea_deaths_are_2019_except_nigeria_whose_2019_layer_is_prevalence():
    recs = [r for r in ihme_lbd.read() if r["indicator"] == "u5_diarrhoea_mortality"]
    years = {r["iso3"]: r["year"] for r in recs if r["admin_level"] == "0"}
    assert years["NGA"] == "2015" and years["BEN"] == "2019" and years["KEN"] == "2019"
    zou = next(r for r in recs if r["shape_name"] == "Zou" and r["admin_level"] == "1")
    assert abs(float(zou["value"]) - 104.1) < 5  # IHME's own 2019 table: 104.1 per 100,000
