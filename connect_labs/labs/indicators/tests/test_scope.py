"""Which countries Labs answers for: Africa by default, plus the few named beyond it.

India and Pakistan were added for the Community Health RFI 2026. What these tests
guard is that adding them changed nothing for Africa: a blank request still means
the 55 African countries, and only a request that names India or Pakistan reaches
them.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from connect_labs.labs.indicators import africa
from connect_labs.labs.indicators.africa import (
    AFRICA,
    BEYOND_AFRICA,
    ISO_CODES,
    M49_SUBREGION,
    M49_SUBREGION_BEYOND_AFRICA,
    SCOPE,
    SCOPE_CODES,
    name_for,
)
from connect_labs.labs.indicators.models import Source
from connect_labs.labs.indicators.query import Question, iso_codes_param
from connect_labs.labs.indicators.resolve import select_above
from connect_labs.labs.indicators.sources import dhs, unicef_lbw
from connect_labs.labs.indicators.tests.test_resolve import make_boundary, set_value


def _request(**params):
    return SimpleNamespace(GET=params)


class TestTheTwoSets:
    def test_africa_is_still_the_55_it_was(self):
        assert len(ISO_CODES) == 55
        assert ISO_CODES == sorted(AFRICA)
        assert not set(BEYOND_AFRICA) & set(ISO_CODES)

    def test_india_and_pakistan_are_in_scope_but_not_in_africa(self):
        assert set(BEYOND_AFRICA) == {"IND", "PAK"}
        assert SCOPE == {**AFRICA, **BEYOND_AFRICA}
        assert SCOPE_CODES == sorted(set(ISO_CODES) | {"IND", "PAK"})
        assert africa.in_scope("ind") and not africa.is_african("IND")

    def test_names(self):
        assert name_for("IND") == "India"
        assert name_for("pak") == "Pakistan"
        assert name_for("KEN") == "Kenya"
        assert name_for("XYZ") == "XYZ"

    def test_m49_subregions_stay_african_and_the_extras_have_their_own(self):
        assert set(M49_SUBREGION) == set(ISO_CODES)
        assert set(M49_SUBREGION_BEYOND_AFRICA) == set(BEYOND_AFRICA)
        assert set(M49_SUBREGION_BEYOND_AFRICA.values()) == {"UNSDG_SOUTHASIA"}


class TestTheRequestedCountries:
    def test_blank_means_africa_only(self):
        assert iso_codes_param(_request()) == ISO_CODES
        assert "IND" not in iso_codes_param(_request(iso=""))

    def test_naming_india_or_pakistan_is_honoured(self):
        assert iso_codes_param(_request(iso="IND,PAK")) == ["IND", "PAK"]
        assert iso_codes_param(_request(iso="ind KEN")) == ["IND", "KEN"]

    def test_an_unknown_code_is_still_dropped(self):
        assert iso_codes_param(_request(iso="IND,XYZ")) == ["IND"]
        assert iso_codes_param(_request(iso="BGD")) == ISO_CODES

    @pytest.mark.django_db
    def test_the_question_carries_them(self):
        assert Question.from_request(_request(iso="PAK"), indicator="u5mr").iso_codes == ("PAK",)
        assert "PAK" not in Question.from_request(_request(), indicator="u5mr").iso_codes


@pytest.mark.django_db
class TestSelection:
    """With India loaded beside Kenya, a blank question still counts Kenya alone."""

    @pytest.fixture
    def loaded(self):
        out = {}
        for i, iso in enumerate(("KEN", "IND")):
            country = make_boundary(iso, 0, iso, f"{iso}-0", x=i * 4)
            region = make_boundary(iso, 1, f"{iso} region", f"{iso}-1", x=i * 4)
            set_value(country, "u5mr", 40.0 + i, source=Source.IGME)
            set_value(region, "pop_u5", 1000.0 * (i + 1))
            out[iso] = region
        return out

    def test_blank_is_africa(self, loaded):
        question = Question.from_request(_request(), indicator="u5mr", threshold=0.0)
        sel = select_above(indicator="u5mr", threshold=0.0, iso_codes=list(question.iso_codes), method="national_igme")
        assert {a.iso_code for a in sel.areas} == {"KEN"}

    def test_named_india_is_answered(self, loaded):
        question = Question.from_request(_request(iso="IND"), indicator="u5mr", threshold=0.0)
        sel = select_above(indicator="u5mr", threshold=0.0, iso_codes=list(question.iso_codes), method="national_igme")
        assert {a.iso_code for a in sel.areas} == {"IND"}
        assert sel.areas[0].country_name == "India"


class TestDhsCountries:
    def test_africa_by_region_plus_the_named_extras(self, monkeypatch):
        countries = [
            {"DHS_CountryCode": "KE", "ISO3_CountryCode": "KEN", "RegionName": "Sub-Saharan Africa"},
            {"DHS_CountryCode": "EG", "ISO3_CountryCode": "EGY", "RegionName": "North Africa/West Asia/Europe"},
            {"DHS_CountryCode": "IA", "ISO3_CountryCode": "IND", "RegionName": "South & Southeast Asia"},
            {"DHS_CountryCode": "PK", "ISO3_CountryCode": "PAK", "RegionName": "South & Southeast Asia"},
            {"DHS_CountryCode": "BD", "ISO3_CountryCode": "BGD", "RegionName": "South & Southeast Asia"},
            {"DHS_CountryCode": "XX", "ISO3_CountryCode": "", "RegionName": "Sub-Saharan Africa"},
        ]
        monkeypatch.setattr(dhs, "http_json", lambda *a, **k: {"Data": countries})
        assert dhs.african_countries() == {"KE": "KEN", "EG": "EGY", "IA": "IND", "PK": "PAK"}


@pytest.mark.django_db
class TestPakistanLowBirthweight:
    """UNICEF-WHO publishes no national estimate for Pakistan; it takes Southern Asia's, flagged."""

    FIXTURE = Path(__file__).parent / "fixtures" / "unicef_lbw_nt_bw_lbw.json"

    def _payload_with_southern_asia(self):
        payload = copy.deepcopy(json.loads(self.FIXTURE.read_text()))
        structure = payload["data"]["structure"]
        areas = structure["dimensions"]["observation"][0]["values"]
        template_key = f"{[a['id'] for a in areas].index('UNSDG_EASTERNAFR')}:0:0:1"
        areas.append({"id": "UNSDG_SOUTHASIA", "name": "Southern Asia (UNSDG)"})
        observations = payload["data"]["dataSets"][0]["observations"]
        obs = list(observations[template_key])
        # The live value for Southern Asia, 2020 (UNICEF SDMX, read 2 Dec 2026).
        obs[0] = "24.3580"
        observations[f"{len(areas) - 1}:0:0:1"] = obs
        return payload

    def test_pakistan_takes_the_southern_asia_aggregate(self):
        make_boundary("PAK", 0, "Pakistan", "PAK-0")
        (row,) = unicef_lbw.load(["PAK"], payload=self._payload_with_southern_asia())
        assert row.source == Source.UNICEF_LBW_REGIONAL
        assert row.value == pytest.approx(24.358)
        assert row.extra["regional_proxy"] is True
        assert row.extra["proxy_region"] == "UNSDG_SOUTHASIA"
        assert "Pakistan" in row.method

    def test_a_blank_load_never_reaches_pakistan(self):
        make_boundary("PAK", 0, "Pakistan", "PAK-0")
        assert unicef_lbw.load(payload=self._payload_with_southern_asia()) == []
