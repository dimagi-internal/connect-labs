"""The sources behind the CEA models' country inputs: UNICEF's national survey figures (DHS and MICS together),
vitamin A as reported, WUENIC rotavirus coverage, and UN IGME / CA CODE diarrhoea deaths over UN WPP population.

The records are UNICEF's own CSV rows for Benin as published (December 2026), trimmed to the columns read."""

from __future__ import annotations

import gzip
from types import SimpleNamespace

from connect_labs.labs.indicators import measures
from connect_labs.labs.indicators.models import Source
from connect_labs.labs.indicators.sources import igme_cod, unicef_national

BEN = SimpleNamespace(iso_code="BEN", name="Benin")
ADM0 = {"BEN": BEN}


def _ors(year, value, source, sex="_T"):
    return {
        "REF_AREA": "BEN",
        "INDICATOR": "MNCH_ORS",
        "SEX": sex,
        "AGE": "Y0T4",
        "TIME_PERIOD": str(year),
        "OBS_VALUE": str(value),
        "DATA_SOURCE": source,
    }


ORS = [
    _ors(2018, 22.2, "Demographic and Health Survey 2017-2018"),
    _ors(2022, 14.8, "Multiple Indicator Cluster Survey 2021-2022"),
    _ors(2022, 11.2, "Multiple Indicator Cluster Survey 2021-2022", sex="F"),
    _ors(2014, 25.4, "Multiple Indicator Cluster Survey 2014"),
]


def test_a_survey_is_dated_by_the_year_its_fieldwork_began_so_a_dhs_ties_with_the_dhs_programs_own():
    rows = {r.year: r for r in unicef_national.rows_for("ors_coverage", ORS, ADM0)}
    assert sorted(rows) == [2014, 2017, 2021]
    assert rows[2021].value == 14.8 and rows[2021].source == Source.UNICEF_SURVEY
    assert rows[2021].source_ref == "Benin MICS 2021-22 (UNICEF MNCH_ORS)"
    assert rows[2017].source_ref == "Benin DHS 2017-18 (UNICEF MNCH_ORS)"
    assert rows[2021].extra["unicef_year"] == 2022


def test_a_survey_is_labelled_with_the_countrys_common_name_not_its_boundarys():
    formal = {"BEN": SimpleNamespace(iso_code="BEN", name="The Republic of Benin")}
    assert {r.source_ref.split(" ")[0] for r in unicef_national.rows_for("ors_coverage", ORS, formal)} == {"Benin"}


def test_a_citations_publication_year_is_not_its_survey_year():
    rec = {
        "REF_AREA": "BEN",
        "INDICATOR": "NT_BF_EXBF",
        "SEX": "_T",
        "AGE": "_T",
        "TIME_PERIOD": "2001",
        "COVERAGE_TIME": "2001",
        "OBS_VALUE": "37.9",
        "DATA_SOURCE": "Enquête démographique et de santé au Bénin 2001. Calverton ORC Macro 2002",
    }
    (row,) = unicef_national.rows_for("exclusive_breastfeeding", [rec], ADM0)
    assert row.year == 2001 and row.source_ref.startswith("Benin DHS 2001")


def test_vitamin_a_as_reported_and_rotavirus_coverage_keep_their_own_source_codes():
    vas = {"REF_AREA": "BEN", "INDICATOR": "NT_VAS_TWODOSE", "SEX": "_T", "TIME_PERIOD": "2023", "OBS_VALUE": "7"}
    rota = {
        "REF_AREA": "BEN",
        "INDICATOR": "IM_ROTAC",
        "SEX": "_T",
        "AGE": "M12T23",
        "TIME_PERIOD": "2020",
        "OBS_VALUE": "63",
        "DATA_SOURCE": "WHO/UNICEF estimates of national immunization coverage, 2025 revision",
    }
    (v,) = unicef_national.rows_for("vitamin_a_two_dose", [vas], ADM0)
    (r,) = unicef_national.rows_for("rotavirus_vaccination", [rota], ADM0)
    assert (v.source, v.year, v.extra["kind"]) == (Source.UNICEF_ADMIN, 2023, "admin")
    assert (r.source, r.year, r.value) == (Source.WUENIC, 2020, 63.0)


def test_the_diarrhoea_death_rate_is_igme_deaths_over_wpp_children_and_gives_the_models_figure():
    deaths = [
        {
            "REF_AREA": "BEN",
            "INDICATOR": "DEATHS",
            "CAUSE_OF_DEATH": "DIARRHOEAL",
            "SEX": "_T",
            "AGE_GROUP": "Y0T4",
            "TIME_PERIOD": "2024",
            "OBS_VALUE": "2954.0",
            "LOWER_BOUND": "1971.0",
            "UPPER_BOUND": "3936.0",
        }
    ]
    csv_text = b"ISO3_code,Variant,Time,AgeGrp,PopTotal\nBEN,Medium,2024,0-4,2200.874\nBEN,Medium,2024,5-9,2000\n"
    pop = igme_cod.parse_population(gzip.compress(csv_text), {"BEN"}, {2024})
    (row,) = igme_cod.rows_for(deaths, pop, ADM0)
    assert row.indicator == "u5_diarrhoea_mortality" and row.source == Source.IGME_COD
    assert round(row.value, 2) == 134.22  # the published CHC model's Benin figure
    assert row.ci_low < row.value < row.ci_high


def test_the_new_measures_are_registered_and_not_targetable():
    for code in ("u5_diarrhoea_mortality", "rotavirus_vaccination", "vitamin_a_two_dose"):
        assert measures.get(code).is_rate
        assert code not in measures.TARGETABLE
