"""The seam from a scenario's places to the baseline's question."""

import pytest
from canopy_sdk.testing.built_once import built_once

from connect_labs.effectiveness import people
from connect_labs.effectiveness.scenario import Scenario

pytestmark = pytest.mark.django_db


def test_everywhere_asks_the_widest_indicator_with_no_threshold():
    q, everywhere = people.question_for(Scenario())
    assert everywhere and q.indicator == people.EVERYWHERE_INDICATOR and q.threshold == 0.0


def test_a_chosen_indicator_and_threshold_are_the_questions():
    q, everywhere = people.question_for(Scenario.from_params({"indicator": "u5mr", "threshold": "90", "iso": "ner"}))
    assert not everywhere and (q.indicator, q.threshold, q.iso_codes) == ("u5mr", 90.0, ("NER",))


def test_an_unknown_indicator_falls_back_as_every_baseline_endpoint_does():
    q, _ = people.question_for(Scenario.from_params({"indicator": "nope"}))
    assert q.indicator == "u5mr"


def test_a_method_in_the_link_reaches_the_baseline():
    q, _ = people.question_for(Scenario.from_params({"indicator": "u5mr", "method": "national_igme"}))
    assert q.method == "national_igme"


def test_the_indicator_choices_lead_with_everywhere():
    choices = people.indicator_choices()
    assert choices[0] == {"key": "all", "label": "Everywhere with data", "threshold": None}
    assert {c["key"] for c in choices[1:]} <= set(people.TARGET_INDICATORS)


# --- a country no survey can place is still sized "everywhere"; every country left out is named with why ---


@built_once
def places(db):
    """Nigeria, surveyed (diarrhoea in both states); Somalia, never surveyed but counted (IGME's national under-five
    mortality, and population and births in its regions); Liberia, outlined but never counted."""
    from django.core.cache import cache

    from connect_labs.effectiveness.tests.helpers import boundary, value

    cache.clear()
    ng = boundary(0, "Nigeria", "NGA", 0, 0, size=2)
    value(ng, "u5mr", 100.0, source="igme")
    for name, bid, x, d, u5 in (("Kano", "NGA-KN", 0, 30.0, 1_000_000), ("Lagos", "NGA-LA", 1, 10.0, 500_000)):
        state = boundary(1, name, bid, x, 0)
        value(state, "diarrhoea_prevalence", d, source="dhs")
        value(state, "pop_u5", u5)
        value(state, "births", u5 / 4)
        value(state, "births_lbw", u5 / 40)
    so = boundary(0, "Somalia", "SOM", 10, 0, size=2, iso="SOM")
    value(so, "u5mr", 110.0, source="igme")
    for name, bid, x, u5 in (("Banadir", "SOM-BN", 10, 300_000), ("Bari", "SOM-BR", 11, 200_000)):
        region = boundary(1, name, bid, x, 0, iso="SOM")
        value(region, "pop_u5", u5)
        value(region, "births", u5 / 4)
        value(region, "births_lbw", u5 / 40)
    lr = boundary(0, "Liberia", "LBR", 20, 0, size=2, iso="LBR")
    value(lr, "u5mr", 70.0, source="igme")
    boundary(1, "Montserrado", "LBR-MO", 20, 0, iso="LBR")


def _found(params, grain="country"):
    q, everywhere = people.question_for(Scenario.from_params({**params, "grain": grain}))
    return people.people_by_place(q, grain, everywhere=everywhere)


def test_everywhere_sizes_a_country_no_survey_can_place_from_its_own_counts(places):
    found = _found({"iso": "NGA,SOM"})
    so = found["places"]["SOM"]
    assert so["counts"] == {"pop_u5": 500_000, "births": 125_000, "births_lbw": 12_500}
    assert (so["sized_at"], so["sized_by"]) == ("country", people.NATIONAL_FALLBACK_METHOD)
    assert "sized_at" not in found["places"]["NGA"]
    assert found["sized_nationally"] == ["Somalia"] and found["unsupported"] == [] and found["not_sized"] == []


def test_a_country_already_sized_is_unchanged_by_it(places):
    from django.core.cache import cache

    q, _ = people.question_for(Scenario.from_params({"iso": "NGA,SOM"}))
    before = people.people_by_place(q, "country", everywhere=False)  # the answer as it was: Somalia left out
    cache.clear()
    after = people.people_by_place(q, "country", everywhere=True)
    assert set(before["places"]) == {"NGA"} and before["unsupported"] == ["Somalia"]
    assert after["places"]["NGA"] == before["places"]["NGA"]


def test_at_the_territory_grain_it_is_one_place_at_its_countrys_figures(places):
    found = _found({"iso": "NGA,SOM"}, grain="territory")
    whole = [p for p in found["places"].values() if p["iso3"] == "SOM"]
    assert len(whole) == 1 and whole[0]["name"] == "Somalia" and whole[0]["sized_at"] == "country"
    assert whole[0]["counts"]["pop_u5"] == 500_000
    assert sorted(p["name"] for p in found["places"].values() if p["iso3"] == "NGA") == ["Kano", "Lagos"]


def test_with_a_threshold_a_country_with_no_figure_is_reported_not_sized(places):
    found = _found({"indicator": "diarrhoea_prevalence", "threshold": "20", "iso": "NGA,SOM"})
    assert {p["iso3"] for p in found["places"].values()} == {"NGA"}
    why = {e["iso3"]: e["why"] for e in found["not_sized"]}
    assert why == {"SOM": "no_indicator_data"} and found["unsupported"] == ["Somalia"]
    assert "sized_nationally" not in found


def test_below_the_threshold_is_named_but_is_not_a_lack_of_data(places):
    found = _found({"indicator": "diarrhoea_prevalence", "threshold": "50", "iso": "NGA"})
    assert found["places"] == {} and found["unsupported"] == []
    assert [e["why"] for e in found["not_sized"]] == ["below_threshold"]


def test_every_country_left_out_everywhere_is_named_with_why(places):
    found = _found({"iso": "NGA,SOM,LBR,ERI"})
    assert {p["iso3"] for p in found["places"].values()} == {"NGA", "SOM"}
    why = {e["iso3"]: (e["name"], e["why"]) for e in found["not_sized"]}
    assert why == {"LBR": ("Liberia", "no_counts"), "ERI": ("Eritrea", "no_boundaries")}
    assert all(e["reason"] == people.NOT_SIZED_REASONS[e["why"]] for e in found["not_sized"])
    assert sorted(found["unsupported"]) == ["Eritrea", "Liberia"]


def test_a_requested_country_outside_labs_scope_is_named_not_dropped():
    selection = people.with_requested(
        {"unsupported": ["Somalia"], "not_sized": []}, ("ner", "IND", "PAK", "XYZ"), asked=("NER", "SOM")
    )
    assert [(e["iso3"], e["name"], e["why"]) for e in selection["not_sized"]] == [
        ("IND", "India", "out_of_scope"),
        ("PAK", "Pakistan", "out_of_scope"),
        ("XYZ", "XYZ", "unknown_code"),
    ]
    assert selection["unsupported"] == ["Somalia", "India", "Pakistan", "XYZ"]
    assert people.with_requested({"unsupported": []}, ("NER",), asked=("NER",)) == {"unsupported": []}


def test_the_market_sizes_it_says_so_on_its_row_and_names_what_it_left_out(places):
    from connect_labs.effectiveness import sizing

    got = sizing.market_of(Scenario.from_params({"models": "chc", "iso": "NGA,SOM,FRA"}))
    rows = {r["iso3"]: r for r in got["models"][0]["rows"]}
    assert rows["SOM"]["sized_at"] == "country" and rows["SOM"]["units_all"] == 500_000
    assert rows["SOM"]["market_usd"] > 0 and rows["SOM"]["deaths_averted"] > 0
    assert "sized_at" not in rows["NGA"]
    sel = got["selection"]
    assert sel["sized_nationally"] == ["Somalia"] and sel["countries"] == 2
    assert [(e["iso3"], e["why"]) for e in sel["not_sized"]] == [("FRA", "out_of_scope")]
    assert sel["unsupported"] == ["France"]


# --- regions a country's survey has no figure for ---


@built_once
def patchy(places):
    """Nigeria with two regions its survey missed: Yobe, counted, and Borno, never counted."""
    from connect_labs.effectiveness.tests.helpers import boundary, value

    yobe = boundary(1, "Yobe", "NGA-YO", 2, 0)
    value(yobe, "pop_u5", 500_000)
    value(yobe, "births", 125_000)
    value(yobe, "births_lbw", 12_500)
    boundary(1, "Borno", "NGA-BO", 3, 0)


def test_a_region_with_no_survey_figure_is_counted_in_its_country(patchy):
    found = _found({"iso": "NGA"})
    ng = found["places"]["NGA"]
    assert ng["counts"] == {"pop_u5": 2_000_000, "births": 500_000, "births_lbw": 50_000}
    assert ng["unsurveyed"] == {"regions": 2, "of": 4, "share": 0.25}
    assert "pop_u5" in ng["partial"]  # Borno was never counted, so the total is a floor
    (gap,) = found["without_survey"]
    assert (gap["country"], gap["names"], gap["counted"]) == ("Nigeria", ["Borno", "Yobe"], True)
    assert gap["uncounted"] == ["Borno"]


def test_at_the_territory_grain_it_is_a_place_of_its_own_and_says_so(patchy):
    found = _found({"iso": "NGA"}, grain="territory")
    by_name = {p["name"]: p for p in found["places"].values()}
    assert sorted(by_name) == ["Kano", "Lagos", "Yobe"]
    assert by_name["Yobe"]["counts"]["pop_u5"] == 500_000 and "chosen_on" not in by_name["Yobe"]
    assert (by_name["Yobe"]["sized_at"], by_name["Yobe"]["sized_by"]) == (people.UNSURVEYED, people.COUNTRY_FIGURES)
    assert "sized_at" not in by_name["Kano"]


def test_both_grains_count_the_same_people(patchy):
    country = _found({"iso": "NGA"})["places"]["NGA"]["counts"]
    territories = _found({"iso": "NGA"}, grain="territory")["places"].values()
    for m, v in country.items():
        assert v == sum(p["counts"].get(m, 0) for p in territories)


def test_with_a_threshold_it_is_not_judged_and_the_total_is_said_to_be_short(patchy):
    found = _found({"indicator": "diarrhoea_prevalence", "threshold": "5", "iso": "NGA"})
    assert found["places"]["NGA"]["counts"]["pop_u5"] == 1_500_000
    (gap,) = found["without_survey"]
    assert gap["counted"] is False and gap["uncounted"] == ["Borno", "Yobe"]


def test_a_country_surveyed_everywhere_has_no_gap(places):
    found = _found({"iso": "NGA"})
    assert found["without_survey"] == [] and "unsurveyed" not in found["places"]["NGA"]


def test_the_market_marks_it_on_the_row_and_in_the_selection(patchy):
    from connect_labs.effectiveness import footnotes, sizing

    got = sizing.market_of(Scenario.from_params({"models": "chc", "iso": "NGA"}))
    (row,) = got["models"][0]["rows"]
    assert row["units_all"] == 2_000_000 and row["unsurveyed"]["regions"] == 2
    assert [n.key for n in footnotes.for_row("chc", row, 6)].count("unsurveyed") == 1
    assert got["selection"]["without_survey"][0]["uncounted"] == ["Borno"]


# --- regions a threshold left out of a country someone named ---


def _market(params):
    from connect_labs.effectiveness import sizing

    return sizing.market_of(Scenario.from_params({"models": "chc", "indicator": "diarrhoea_prevalence", **params}))


def test_a_named_countrys_regions_below_the_threshold_are_listed_apart_and_change_no_total(places):
    ask = {"iso": "NGA", "grain": "territory"}
    got = _market({**ask, "threshold": "20"})["models"][0]
    assert [r["name"] for r in got["rows"]] == ["Kano"] and got["totals"]["places"] == 1
    (lagos,) = got["below_threshold"]
    assert (lagos["name"], lagos["below_threshold"], lagos["chosen_on"]) == ("Lagos", True, 10.0)
    # valued exactly as it is when the threshold lets it in
    whole = _market({**ask, "threshold": "5"})["models"][0]
    assert "below_threshold" not in whole
    assert lagos["multiple"] == pytest.approx(next(r for r in whole["rows"] if r["name"] == "Lagos")["multiple"])


def test_with_no_country_named_or_by_country_nothing_is_added(places):
    assert "below_threshold" not in _market({"grain": "territory", "threshold": "20"})["models"][0]
    assert "below_threshold" not in _market({"iso": "NGA", "threshold": "20"})["models"][0]
