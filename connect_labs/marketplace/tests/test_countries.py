"""Reading a country cell written in English or in French."""

from connect_labs.marketplace.countries import country_to_iso3, parse_cell
from connect_labs.microplans.core import iso as iso_codes
from connect_labs.pulse import hq_location


class TestFrenchNames:
    def test_a_french_forms_checkbox_cell_reads_as_countries(self):
        names, unresolved = parse_cell("Bénin, RDC, Soudan du Sud, Cameroun")
        assert [country_to_iso3(n) for n in names] == ["BEN", "COD", "SSD", "CMR"]
        assert unresolved == []

    def test_one_french_name_is_one_country(self):
        names, _ = parse_cell("Soudan du Sud")
        assert names == ["South Sudan"]

    def test_french_and_english_spellings_meet(self):
        for french, english in [
            ("République Centrafricaine", "Central African Republic"),
            ("Côte d’Ivoire", "Côte d'Ivoire"),
            ("Congo-Kinshasa", "DRC"),
            ("Ouganda", "Uganda"),
            ("Guinée", "Guinea"),
        ]:
            assert country_to_iso3(french) == country_to_iso3(english), french

    def test_sudan_and_south_sudan_stay_apart(self):
        assert country_to_iso3("Soudan") == "SDN"
        assert country_to_iso3("Soudan du Sud") == "SSD"

    def test_a_place_that_is_not_a_country_is_still_reported(self):
        _, unresolved = parse_cell("RDC, Guinée Conakry siège International")
        assert unresolved == ["Guinée Conakry siège International"]


class TestTheLookupIsBuiltOnce:
    """A round page looks a country up several times per applicant, so a lookup must not re-read the whole list."""

    def test_every_iso_name_resolves_to_its_own_code(self):
        for row in iso_codes.all_countries():
            assert hq_location.country_to_iso3(row["name"]) == row["alpha3"], row["name"]

    def test_the_country_list_is_read_once_however_many_lookups(self, monkeypatch):
        reads = []
        real = iso_codes.all_countries
        monkeypatch.setattr(iso_codes, "all_countries", lambda: reads.append(1) or real())
        hq_location._countries_by_key.cache_clear()
        for cell in ("Kenya, Uganda", "Nigeria", "DRC", "Atlantis"):
            parse_cell(cell)
        assert len(reads) == 1
