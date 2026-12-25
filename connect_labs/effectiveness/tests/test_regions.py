"""Regions in a scenario: a country narrowed to the regions chosen in it is sized from just those.

The link carries them as ``regions=ISO3:<boundary id>`` (geoBoundaries' ``shapeID``, the key a snapshot imports by),
the baseline question narrows to them, and every page and the agent name the place set the same way (``place_set``).
"""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from canopy_sdk.testing.built_once import built_once
from django.urls import reverse

from connect_labs.effectiveness import people, place_set, saved
from connect_labs.effectiveness.scenario import Scenario
from connect_labs.labs.indicators.query import Question

KANO, KADUNA, LAGOS = "NGA:NGA-KN", "NGA:NGA-KD", "NGA:NGA-LA"


# ---- the link (pure) ------------------------------------------------------------------------------------------------


def test_regions_round_trip_through_the_link():
    sc = Scenario.from_params({"models": "chc", "iso": "KEN", "regions": f"{KANO},nga:NGA-KD"})
    assert sc.places.iso == ("KEN",) and sc.places.regions == (KANO, KADUNA)
    assert sc.to_params() == {"models": "chc", "iso": "KEN", "regions": f"{KANO},{KADUNA}"}
    assert Scenario.from_params(sc.to_params()) == sc


def test_a_country_with_regions_chosen_is_those_regions_not_the_whole_country_as_well():
    sc = Scenario.from_params({"iso": "NGA,KEN", "regions": KANO})
    assert sc.places.iso == ("KEN",) and sc.places.regions == (KANO,) and sc.places.countries == ("KEN", "NGA")


def test_malformed_regions_are_dropped_and_none_leaves_the_link_as_it_was():
    sc = Scenario.from_params({"iso": "NGA", "regions": "Kano,NG:x,NGA:,:y,NGA:NGA-KN,NGA:NGA-KN"})
    assert sc.places.regions == (KANO,)
    plain = Scenario.from_params({"iso": "NGA,NER"})
    assert plain.places.regions == () and "regions" not in plain.to_params()
    assert plain.place_params()["iso"] == "NGA,NER" and "regions" not in plain.place_params()


def test_the_baseline_is_asked_about_the_regions_countries_too():
    only = Scenario.from_params({"regions": f"{KANO},{KADUNA}"}).place_params()
    assert only["iso"] == "NGA" and only["regions"] == f"{KANO},{KADUNA}"
    mixed = Scenario.from_params({"iso": "KEN", "regions": KANO}).place_params()
    assert mixed["iso"] == "KEN,NGA" and mixed["regions"] == KANO


def test_narrowing_to_one_country_keeps_its_regions_or_the_country_whole():
    sc = Scenario.from_params({"iso": "KEN", "regions": f"{KANO},{KADUNA},ETH:ET-1"})
    assert sc.narrowed_to("nga").places.iso == () and sc.narrowed_to("nga").places.regions == (KANO, KADUNA)
    assert sc.narrowed_to("KEN").places.iso == ("KEN",) and sc.narrowed_to("KEN").places.regions == ()


def test_the_page_state_carries_the_regions():
    state = Scenario.from_params({"regions": KANO}).to_state(6.0)
    assert state["regions"] == [{"id": KANO, "iso3": "NGA", "name": ""}] and state["iso"] == ""


@pytest.mark.django_db
def test_the_question_reads_regions_and_keeps_its_old_cache_key_without_them():
    q = Question.from_request(SimpleNamespace(GET={"iso": "NGA", "regions": f"{KANO},FRA:x,bad"}))
    assert q.regions == (KANO,)
    plain = Question.from_request(SimpleNamespace(GET={"iso": "NGA"}))
    assert plain.regions == () and len(plain.cache_key()) == 8
    assert q.cache_key() != plain.cache_key()


# ---- how a place set is named (pure; the same cases as AreaPicker.chips) ------------------------------------------


CASES = json.loads((Path(__file__).parents[2] / "static" / "labs" / "area_picker_cases.json").read_text())


@pytest.mark.parametrize("case", CASES["cases"], ids=[c["text"] for c in CASES["cases"]])
def test_a_place_set_is_named_as_the_picker_names_it(case):
    v = case["value"]
    kw = {"limit": case["limit"]} if "limit" in case else {}
    assert place_set.summary(v["countries"], v["regions"], names=CASES["names"], **kw)["text"] == case["text"]


def test_the_summary_parts_name_every_country():
    got = place_set.summary(
        ["KEN"], [{"id": KANO, "iso3": "NGA", "name": "Kano"}], names={"KEN": "Kenya", "NGA": "Nigeria"}
    )
    assert got["countries"] == [{"iso3": "KEN", "name": "Kenya"}]
    assert got["regions"] == [{"id": KANO, "iso3": "NGA", "name": "Kano"}]
    assert got["names"] == {"KEN": "Kenya", "NGA": "Nigeria"} and got["all"] is False


# ---- sizing from the baseline ---------------------------------------------------------------------------------------


@built_once
def nigeria(db):
    """Nigeria with three states (Kano 1.0M children under five, Kaduna 0.6M, Lagos 0.5M) and Kenya with two."""
    from django.core.cache import cache

    from connect_labs.effectiveness.tests.helpers import boundary, value

    cache.clear()
    ng = boundary(0, "Nigeria", "NGA", 0, 0, size=3)
    value(ng, "u5mr", 100.0, source="igme")
    for name, bid, x, diarrhoea, u5mr, u5 in (
        ("Kano", "NGA-KN", 0, 30.0, 150.0, 1_000_000),
        ("Kaduna", "NGA-KD", 1, 20.0, 120.0, 600_000),
        ("Lagos", "NGA-LA", 2, 10.0, 90.0, 500_000),
    ):
        state = boundary(1, name, bid, x, 0)
        value(state, "diarrhoea_prevalence", diarrhoea, source="dhs")
        value(state, "u5mr", u5mr, source="dhs")
        value(state, "pop_u5", u5)
        value(state, "births", u5 / 4)
        value(state, "births_lbw", u5 / 40)
    ke = boundary(0, "Kenya", "KEN", 10, 0, size=2, iso="KEN")
    value(ke, "u5mr", 40.0, source="igme")
    for name, bid, x, u5 in (("Nairobi", "KEN-NA", 10, 300_000), ("Turkana", "KEN-TU", 11, 100_000)):
        region = boundary(1, name, bid, x, 0, iso="KEN")
        value(region, "diarrhoea_prevalence", 15.0, source="dhs")
        value(region, "u5mr", 60.0, source="dhs")
        value(region, "pop_u5", u5)
        value(region, "births", u5 / 4)
        value(region, "births_lbw", u5 / 40)


def _found(params, grain="country"):
    q, everywhere = people.question_for(Scenario.from_params({**params, "grain": grain}))
    return people.people_by_place(q, grain, everywhere=everywhere)


def test_a_country_narrowed_to_two_regions_is_sized_from_just_those(nigeria):
    whole = _found({"iso": "NGA"})["places"]["NGA"]["counts"]["pop_u5"]
    narrowed = _found({"regions": f"{KANO},{KADUNA}"})
    assert whole == 2_100_000  # a scenario with no regions is what it always was
    assert set(narrowed["places"]) == {"NGA"}
    assert narrowed["places"]["NGA"]["counts"]["pop_u5"] == 1_600_000  # Kano + Kaduna, not Lagos
    assert narrowed["regions"] == 2


def test_at_the_territory_grain_only_the_chosen_regions_are_places(nigeria):
    found = _found({"regions": f"{KANO},{KADUNA}"}, grain="territory")
    assert sorted(p["name"] for p in found["places"].values()) == ["Kaduna", "Kano"]
    assert sum(p["counts"]["pop_u5"] for p in found["places"].values()) == 1_600_000


def test_a_country_named_whole_stays_whole_beside_one_narrowed(nigeria):
    found = _found({"iso": "KEN", "regions": KANO})
    assert found["places"]["KEN"]["counts"]["pop_u5"] == 400_000
    assert found["places"]["NGA"]["counts"]["pop_u5"] == 1_000_000


def test_a_narrowed_country_is_never_rolled_up_to_the_whole_country(nigeria):
    # every state clears 80, so the whole country rolls up to one row; narrowed, only the chosen states count
    whole = _found({"indicator": "u5mr", "threshold": "80", "iso": "NGA"})
    narrowed = _found({"indicator": "u5mr", "threshold": "80", "regions": f"{KANO},{LAGOS}"})
    assert whole["places"]["NGA"]["counts"]["pop_u5"] == 2_100_000
    assert narrowed["places"]["NGA"]["counts"]["pop_u5"] == 1_500_000


def test_a_threshold_still_applies_inside_the_chosen_regions(nigeria):
    found = _found({"indicator": "u5mr", "threshold": "130", "regions": f"{KANO},{KADUNA}"}, grain="territory")
    assert [p["name"] for p in found["places"].values()] == ["Kano"]


def test_a_national_method_counts_only_the_chosen_regions(nigeria):
    found = _found({"indicator": "u5mr", "threshold": "50", "method": "national_igme", "regions": KADUNA})
    assert found["places"]["NGA"]["counts"]["pop_u5"] == 600_000


def test_the_places_are_named_with_their_regions(nigeria):
    sc = Scenario.from_params({"iso": "KEN", "regions": f"{KANO},{KADUNA}"})
    got = place_set.places_summary(sc)
    assert got["text"] == "Kenya; Nigeria: Kano, Kaduna"
    assert place_set.places_summary(Scenario())["text"] == place_set.ALL_TEXT


def test_a_countrys_regions_and_naming_them(nigeria):
    assert [r["name"] for r in place_set.country_regions("NGA")] == ["Kaduna", "Kano", "Lagos"]
    assert place_set.country_regions("nga")[1] == {"id": KANO, "iso3": "NGA", "name": "Kano"}
    assert place_set.resolve_refs(["NGA:kano", "NGA:NGA-KD", "nga:Kano"]) == [KANO, KADUNA]
    with pytest.raises(place_set.PlaceError, match="Its regions: Kaduna, Kano, Lagos"):
        place_set.resolve_refs(["NGA:Atlantis"])
    with pytest.raises(place_set.PlaceError, match="ISO3:region"):
        place_set.resolve_refs(["Kano"])
    assert place_set.region_items([KANO, "NGA:gone"]) == [
        {"id": KANO, "iso3": "NGA", "name": "Kano"},
        {"id": "NGA:gone", "iso3": "NGA", "name": ""},
    ]


# ---- saved scenarios and the pages ----------------------------------------------------------------------------------


def test_a_saved_scenario_keeps_its_regions(nigeria, django_user_model):
    ann = django_user_model.objects.create_user(username="ann", password="x")
    record, _ = saved.save(ann, "Two states", {"models": "chc", "iso": "KEN", "regions": f"{KANO},{KADUNA}"})
    record.refresh_from_db()
    assert record.params["regions"] == f"{KANO},{KADUNA}"
    assert saved.scenario_of(record).places.regions == (KANO, KADUNA)


@pytest.fixture
def signed_in(client, django_user_model):
    client.force_login(django_user_model.objects.create_user(username="picker", password="x"))
    return client


def test_the_picker_asks_for_a_countrys_regions(nigeria, signed_in):
    client = signed_in
    got = client.get(reverse("cea:regions"), {"iso": "nga"}).json()
    assert got["iso3"] == "NGA" and [r["id"] for r in got["regions"]] == ["NGA:NGA-KD", KANO, LAGOS]
    assert client.get(reverse("cea:regions"), {"iso": "FRA"}).status_code == 400


def test_market_size_offers_the_area_picker_and_starts_with_the_regions_named(nigeria, signed_in):
    client = signed_in
    page = client.get(reverse("cea:market"), {"regions": f"{KANO},{KADUNA}"})
    assert page.status_code == 200
    html = page.content.decode()
    assert "labs/area_picker.js" in html
    data = page.context["data"]
    assert data["area_picker"]["regions_url"] == reverse("cea:regions")
    assert {"alpha3": "NGA", "name": "Nigeria"} in data["area_picker"]["countries"]
    assert data["state"]["regions"] == [
        {"id": KANO, "iso3": "NGA", "name": "Kano"},
        {"id": KADUNA, "iso3": "NGA", "name": "Kaduna"},
    ]


def test_the_country_page_names_the_places_its_figures_are_for(nigeria, signed_in):
    page = signed_in.get(reverse("cea:country", args=["NGA"]), {"models": "chc", "regions": f"{KANO},{KADUNA}"})
    assert page.status_code == 200
    html = page.content.decode()
    assert 'data-testid="country-places"' in html and "Nigeria: Kano, Kaduna" in html and "labs/area_picker.js" in html
