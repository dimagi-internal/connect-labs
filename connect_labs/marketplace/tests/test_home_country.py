from types import SimpleNamespace

import pytest

from connect_labs.marketplace import home_country as hc


def _profile(iso3="", precision=""):
    return SimpleNamespace(country_iso3=iso3, location_precision=precision)


class TestDialledCountry:
    @pytest.mark.parametrize(
        "number,country",
        [
            ("+211 912 345 678", "South Sudan"),
            ("00234 803 000 0000", "Nigeria"),
            ("234-803-000-0000", "Nigeria"),
            ("+243 81 000 0000", "Congo, Democratic Republic of the"),
            ("+254700000000", "Kenya"),
        ],
    )
    def test_reads_an_international_number(self, number, country):
        assert hc.dialled_country(number) == country

    @pytest.mark.parametrize("number", ["0912 345 678", "", "n/a", "+1 202 555 0100", "12345"])
    def test_a_local_or_shared_code_names_no_country(self, number):
        assert hc.dialled_country(number) is None


class TestHomeCountry:
    def test_the_only_country_it_works_in(self):
        assert hc.home_country(["South Sudan"], None, "+234 803 000 0000") == ("South Sudan", hc.ONLY)

    def test_a_head_office_placed_in_a_town_wins_over_the_phone(self):
        named = ["Nigeria", "South Sudan"]
        assert hc.home_country(named, _profile("NGA", "city"), "+211 912 345 678") == ("Nigeria", hc.OFFICE)

    def test_an_office_known_only_to_the_country_is_not_used(self):
        named = ["Nigeria", "South Sudan"]
        assert hc.home_country(named, _profile("NGA", "country"), "+211 912 345 678") == ("South Sudan", hc.PHONE)

    def test_the_phone_counts_only_when_it_is_a_country_it_works_in(self):
        named = ["Benin", "Niger"]
        assert hc.home_country(named, None, "+234 803 000 0000") == ("Benin", hc.UNSURE)

    def test_nothing_named_is_no_country(self):
        assert hc.home_country([], None, "+211 912 345 678") == ("", hc.NONE)


def test_phone_questions_on_either_form():
    questions = [
        {"id": "a", "text": "Primary contact phone number"},
        {"id": "b", "text": "Numéro de téléphone de la personne de contact principale"},
        {"id": "c", "text": "Which countries do you work in today?"},
    ]
    assert hc.phone_question_ids(questions) == ["a", "b"]
