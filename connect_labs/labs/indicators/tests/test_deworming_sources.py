"""Worms and deworming below the country: WHO ESPEN's STH survey sites and treatment table, and WHO's national
pre-school deworming. The site rows are ESPEN's own for Benin as published (December 2026), trimmed to the columns
read; the polygons are squares around them."""

from __future__ import annotations

import io
from types import SimpleNamespace

import openpyxl
import pytest
import shapely

from connect_labs.labs.indicators import measures
from connect_labs.labs.indicators.models import NON_COMMERCIAL, License, Source
from connect_labs.labs.indicators.sources import espen, who_pct

HEAD = "year,latitude,longitude,sthExamined,sthPositive,sthPrevalence\n"
SITES = HEAD + "\n".join(
    [
        "2018,8.7072529999993,2.751514,50,15,30",  # Ayetoro, sentinel site
        "2014,11.276669999999,2.373611,50,2,4",  # Alibori, mapping ...
        "2018,11.276669999999,2.373611,50,2,4",  # ... the same survey listed again as a 2018 sentinel site
        "2014,11.176109999999,2.295278,50,9,18",
        "2017,10.404197222222,2.0,123,5,",
        "2017,10.33666,2.1,124,,11.29",  # no count: positives from the published prevalence
        "2017,0,0,50,10,20",  # no location
        "2017,10.2,2.2,,3,6",  # nobody examined
    ]
)


def test_a_site_is_read_with_its_children_and_the_same_survey_listed_twice_counts_once():
    sites = espen.parse_sites(SITES)
    assert len(sites) == 5
    alibori = [s for s in sites if abs(s.lat - 11.27667) < 1e-3]
    assert [(s.year, s.examined, s.positive) for s in alibori] == [(2018, 50, 2)]
    from_prevalence = next(s for s in sites if s.examined == 124)
    assert from_prevalence.positive == pytest.approx(14.0, abs=0.01)


def test_the_pool_is_children_positive_over_examined_with_a_site_clustered_interval():
    sites = [espen.Site(2020, 0, 0, 100, 10), espen.Site(2020, 0, 0, 100, 30), espen.Site(2021, 0, 0, 200, 20)]
    got = espen.pool(sites)
    assert got.value == pytest.approx(60 / 400 * 100)
    # ratio estimator: k/(k-1) * sum((y - p n)^2) / N^2
    p = 0.15
    se = (3 / 2 * ((10 - p * 100) ** 2 + (30 - p * 100) ** 2 + (20 - p * 200) ** 2) / 400**2) ** 0.5
    assert got.low == pytest.approx(100 * (p - espen.Z95 * se))
    assert got.high == pytest.approx(100 * (p + espen.Z95 * se))
    assert (got.sites, got.examined, got.first, got.last) == (3, 400, 2020, 2021)
    assert espen.pool(sites[:2]) is None  # too few sites
    assert espen.pool([espen.Site(2020, 0, 0, 40, 4)] * 3) is None  # too few children


def test_only_the_countrys_last_ten_years_of_surveys_are_pooled():
    sites = [espen.Site(y, 0, 0, 50, 5) for y in (2009, 2015, 2016, 2025)]
    assert [s.year for s in espen.window(sites)] == [2016, 2025]


def _square(x0, y0, x1, y1):
    return shapely.box(x0, y0, x1, y1)


def test_sites_are_placed_by_their_coordinates_at_every_level(monkeypatch):
    north = SimpleNamespace(pk=2, admin_level=1, iso_code="BEN", name="North", shape=_square(2.0, 10.0, 3.0, 12.0))
    south = SimpleNamespace(pk=3, admin_level=1, iso_code="BEN", name="South", shape=_square(2.0, 6.0, 3.0, 10.0))
    country = SimpleNamespace(pk=1, admin_level=0, iso_code="BEN", name="Benin", shape=_square(0, 0, 5, 15))
    monkeypatch.setattr(espen, "_polygon", lambda b: b.shape)
    sites = espen.parse_sites(SITES)
    rows = {r.boundary.name: r for r in espen.prevalence_rows(sites, [country, north, south])}
    # North holds four sites (2014-2018), South only one: below the minimum, so no figure of its own
    assert set(rows) == {"Benin", "North"}
    north_row = rows["North"]
    assert north_row.indicator == espen.PREVALENCE and north_row.source == Source.ESPEN
    assert north_row.value == pytest.approx(100 * (2 + 9 + 5 + 14) / (50 + 50 + 123 + 124), abs=0.01)
    assert north_row.ci_low < north_row.value < north_row.ci_high
    assert north_row.extra["sites"] == 4 and north_row.year == 2018
    assert north_row.license_code == License.ESPEN_NC and License.ESPEN_NC in NON_COMMERCIAL
    assert rows["Benin"].extra["sites"] == 5


IU = (
    "admin1,year,targetPop,popReq,popTreat\n"
    "Alibori,2023,SAC,1000,900\n"
    "Alibori,2023,PreSAC,500,0\n"  # pre-school rows are never read as coverage
    "Borgou,2023,SAC,3000,1500\n"
    "Borgou,2024,SAC,3000,0\n"  # a year with no treatment reported is not the latest
    "Zou,2023,SAC,0,0\n"  # non-endemic: nobody requires treatment
    "Nowhere,2023,SAC,100,200\n"
)


def test_school_age_coverage_is_the_latest_treated_year_by_state_and_the_country():
    ius = espen.parse_iu(IU)
    assert {u.admin1 for u in ius} == {"Alibori", "Borgou", "Nowhere"}
    assert espen.coverage_year(ius) == 2023
    country = SimpleNamespace(pk=1, iso_code="BEN", name="Benin")
    states = {n: SimpleNamespace(pk=i, iso_code="BEN", name=n) for i, n in enumerate(["Alibori", "Borgou"], 2)}
    matcher = SimpleNamespace(match=lambda name: states.get(name))
    rows, misses = espen.coverage_rows(ius, country, matcher)
    by = {r.boundary.name: r for r in rows}
    assert by["Benin"].value == pytest.approx(100 * 2600 / 4100)
    assert by["Alibori"].value == pytest.approx(90.0)
    assert by["Borgou"].value == pytest.approx(50.0)
    assert misses == ["Nowhere"]
    assert all(r.indicator == espen.COVERAGE_SAC and r.year == 2023 for r in rows)


def test_coverage_above_100_is_capped_and_the_raw_figure_kept():
    row = espen._coverage_row(SimpleNamespace(pk=1), 2023, 100, 130, "x")
    assert row.value == 100.0 and row.extra["raw_coverage"] == 130.0


def _pct_workbook(rows):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["region", "country", "year", who_pct.COLUMN, "National coverage, SAC (%)", "country_code"])
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_who_pre_school_deworming_is_read_once_per_country_year():
    xlsx = _pct_workbook(
        [
            ["AFR", "Nigeria", 2019, 84.9458279952161, 70.9, "nga"],
            ["AFR", "Nigeria", 2019, None, 70.9, "nga"],  # a second drug round repeats the year
            ["AFR", "Nigeria", 2021, "", 27.5, "nga"],  # not reported
            ["AFR", "Kenya", 2024, 64.44, 56.87, "ken"],
            ["AFR", "Uganda", 2021, 116.9, 96.3, "uga"],
        ]
    )
    got = who_pct.parse(xlsx)
    assert set(got) == {("NGA", 2019), ("KEN", 2024), ("UGA", 2021)}
    assert got[("NGA", 2019)]["value"] == pytest.approx(84.9458279952161)


def test_the_new_measures_are_registered_and_never_downscaled():
    for code in (espen.PREVALENCE, espen.COVERAGE_SAC, who_pct.MEASURE):
        m = measures.get(code)
        assert m is not None and not m.downscale
