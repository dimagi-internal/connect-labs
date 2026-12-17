"""Finding places by the names people use (core/place_names.py): search, checklist, pasted lists.

Pure: a small invented index stands in for the boundary files. Place names are public geography.
"""

from __future__ import annotations

import pytest

from connect_labs.microplans.core import iso
from connect_labs.microplans.core.place_names import Countries, Place, PlaceIndex, core, match_text, norm, phrases

COUNTRIES = Countries(iso.all_countries())


def _place(key, name, level, parent="", country="NGA", **kw):
    return Place(
        key=key, name=name, level=level, source="labs", country=country, parent=parent, ref={"boundary_id": key}, **kw
    )


NGA = [
    _place("ng-borno", "Borno", 1),
    _place("ng-kano", "Kano", 1),
    _place("ng-niger", "Niger", 1),
    _place("ng-nasarawa", "Nasarawa", 1),
    _place("ng-benue", "Benue", 1),
    _place("ng-fct", "Federal Capital Territory", 1),
    _place("b-maiduguri", "Maiduguri", 2, "ng-borno"),
    _place("b-jere", "Jere", 2, "ng-borno"),
    _place("k-gwale", "Gwale", 2, "ng-kano"),
    _place("k-dala", "Dala", 2, "ng-kano"),
    _place("k-municipal", "Kano Municipal", 2, "ng-kano"),
    _place("k-nasarawa", "Nasarawa", 2, "ng-kano"),
    _place("n-obi", "Obi", 2, "ng-nasarawa"),
    _place("be-obi", "Obi", 2, "ng-benue"),
    _place("w-gwale", "Gwale", 3, "k-gwale"),
    _place("w-kabuga", "Kabuga", 3, "k-gwale"),
]
UGA = [
    _place("ug-west", "Western Region", 1, country="UGA"),
    _place("ug-north", "Northern Region", 1, country="UGA"),
    _place("u-mbarara", "Mbarara", 2, "ug-west", "UGA"),
    _place("u-arua", "Arua", 2, "ug-north", "UGA"),
    _place("u-yumbe", "Yumbe", 2, "ug-north", "UGA"),
    _place("u-gulu", "Gulu", 2, "ug-north", "UGA"),
]
INDEXES = {"NGA": PlaceIndex("NGA", "Nigeria", NGA), "UGA": PlaceIndex("UGA", "Uganda", UGA)}


def read(text, country="", also=()):
    return match_text(text, countries=COUNTRIES, load=INDEXES.get, country=country, also=also)


def ticked(text, country="NGA"):
    return [p["key"] for it in read(text, country)["items"] if it["ticked"] for p in it["places"]]


def statuses(text, country="NGA"):
    return {it["text"]: it["status"] for it in read(text, country)["items"]}


# -- names -----------------------------------------------------------------------------


def test_names_compare_without_accents_case_or_kind():
    assert norm("  Ségou–Ville, ") == "segou ville"
    assert core("Kano State") == core("KANO") == "kano"
    assert core("Madi-Okollo District") == "madi okollo"
    # A name made only of such words keeps them.
    assert core("Municipal Area Council") == "municipal area council"


# -- the search box ----------------------------------------------------------------------


def keys(q, iso3="NGA"):
    return [r["key"] for r in INDEXES[iso3].search(q)]


def test_one_search_finds_every_level_coarsest_first_with_its_path():
    rows = INDEXES["NGA"].search("gwale")
    assert [(r["key"], r["level"]) for r in rows] == [("k-gwale", 2), ("w-gwale", 3)]
    assert [r["path"] for r in rows] == ["Nigeria › Kano", "Nigeria › Kano › Gwale"]


def test_a_state_comes_before_the_lgas_that_share_or_start_with_its_name():
    assert keys("kano")[:2] == ["ng-kano", "k-municipal"]
    assert keys("kan")[0] == "ng-kano"
    assert keys("kano state")[0] == "ng-kano"


def test_words_from_the_path_narrow_the_search():
    assert keys("obi benue") == ["be-obi"]
    assert keys("obi") == ["n-obi", "be-obi"] or set(keys("obi")) == {"n-obi", "be-obi"}


def test_a_known_other_name_finds_the_place_and_says_which_name():
    first = INDEXES["NGA"].search("MMC")[0]
    assert (first["key"], first["also"]) == ("b-maiduguri", "MMC")
    assert keys("fct")[0] == "ng-fct"


def test_a_local_name_for_several_places_offers_them_together():
    [group] = [r for r in INDEXES["UGA"].search("west nile") if r.get("group")]
    # Only the districts these boundaries have: the rest of West Nile is left out, not invented.
    assert [p["key"] for p in group["places"]] == ["u-arua", "u-yumbe"]


def test_one_letter_or_nothing_finds_nothing():
    assert keys("k") == keys("") == keys("  ,") == []


# -- the checklist -----------------------------------------------------------------------


def test_the_tree_is_regions_with_their_districts_and_keeps_the_unplaced_apart():
    index = PlaceIndex("NGA", "Nigeria", [*NGA, _place("x", "Lost", 2, "gone")])
    tree = index.tree()
    kano = next(r for r in tree["regions"] if r["key"] == "ng-kano")
    assert [c["name"] for c in kano["children"]] == ["Dala", "Gwale", "Kano Municipal", "Nasarawa"]
    assert [p["name"] for p in tree["loose"]] == ["Lost"]


# -- pasted lists -------------------------------------------------------------------------


def test_phrases_know_what_they_were_written_under():
    got = phrases("Borno: MMC, Jere\nKano (Gwale, Dala), Obi")
    assert [(p.text, [got[i].text for i in p.under]) for p in got] == [
        ("Borno", []),
        ("MMC", ["Borno"]),
        ("Jere", ["Borno"]),
        ("Kano", []),
        ("Gwale", ["Kano"]),
        ("Dala", ["Kano"]),
        ("Obi", []),
    ]


def test_a_heading_on_its_own_line_heads_the_lines_below_it_until_a_gap():
    got = phrases("Borno State:\n1. MMC\n2. Jere\n\nKano")
    assert [(p.text, [got[i].text for i in p.under]) for p in got] == [
        ("Borno State", []),
        ("MMC", ["Borno State"]),
        ("Jere", ["Borno State"]),
        ("Kano", []),
    ]


def test_the_specific_places_are_ticked_and_their_heading_is_not():
    result = read("Borno: MMC, Jere", "NGA")
    assert [(it["text"], it["ticked"]) for it in result["items"]] == [("Borno", False), ("MMC", True), ("Jere", True)]
    assert "inside it" in result["items"][0]["note"]


def test_a_region_listed_alone_is_ticked():
    assert ticked("Kano State\nBorno") == ["ng-kano", "ng-borno"]


@pytest.mark.parametrize(
    "text", ["Kano - easy, Borno - hard", "Kano (easy)\nBorno (hard to reach)", "Kano: easy\nBorno: hard"]
)
def test_access_ratings_are_not_places(text):
    assert ticked(text) == ["ng-kano", "ng-borno"]
    assert set(statuses(text)) == {"Kano", "Borno"}


def test_text_that_names_no_place_is_flagged_and_never_guessed():
    assert statuses("Kano, selected LGAs, hard-to-reach communities")["selected LGAs"] == "none"
    assert ticked("Kano, selected LGAs") == ["ng-kano"]


def test_a_near_spelling_is_offered_but_not_ticked():
    [item] = read("Maidugari", "NGA")["items"]
    assert (item["status"], item["ticked"], item["places"][0]["key"]) == ("close", False, "b-maiduguri")


def test_part_of_a_name_offers_the_places_it_could_be():
    places = [
        *NGA,
        _place("a", "Adamawa", 1),
        _place("a-n", "Mubi North", 2, "a"),
        _place("a-s", "Mubi South", 2, "a"),
    ]
    got = match_text(
        "Adamawa - Mubi", countries=COUNTRIES, country="NGA", load={"NGA": PlaceIndex("NGA", "Nigeria", places)}.get
    )
    item = got["items"][1]
    assert (item["status"], item["ticked"], [p["key"] for p in item["places"]]) == ("close", False, ["a-n", "a-s"])


def test_a_country_beside_text_that_was_not_recognised_is_never_taken_whole():
    items = read("Nigeria - Kanoo Ward", "")["items"]
    assert [it["ticked"] for it in items] == [False, False]
    assert "whole country" in items[0]["note"]
    assert ticked("Nigeria - All", "") == ["country:NGA"]
    assert ticked("Uganda\nNigeria: Kano", "") == ["country:UGA", "ng-kano"]


def test_a_shared_name_is_a_choice_unless_the_list_says_which():
    [obi] = read("Obi", "NGA")["items"]
    assert (obi["status"], obi["ticked"], len(obi["places"])) == ("choose", False, 2)
    assert ticked("Benue: Obi") == ["be-obi"]
    assert ticked("Obi (Benue)") == ["be-obi"]
    assert ticked("Obi, Benue State") == ["be-obi"]
    # Benue on another line does not say which Obi.
    assert ticked("Obi\nBenue") == ["ng-benue"]


def test_the_headings_of_places_that_were_read_are_marked():
    items = read("Nigeria - Kano - Gwale\nUganda - somewhere", "")["items"]
    assert [(it["text"], it["heading"]) for it in items] == [
        ("Nigeria", True),
        ("Kano", True),
        ("Gwale", False),
        ("Uganda", False),
        ("somewhere", False),
    ]


def test_a_name_at_two_levels_is_the_region_unless_written_under_one():
    assert ticked("Nasarawa") == ["ng-nasarawa"]
    assert ticked("Kano: Nasarawa") == ["k-nasarawa"]


def test_a_place_written_under_the_wrong_region_is_not_taken():
    item = read("Kano: Jere", "NGA")["items"][1]
    assert (item["status"], item["ticked"], item["note"]) == ("close", False, "Not in Kano.")


def test_the_list_can_name_its_own_countries():
    assert ticked("Uganda: Western Uganda, Gulu. Nigeria: Kano", "") == ["ug-west", "u-gulu", "ng-kano"]
    assert ticked("Mbarara, Uganda", "") == ["u-mbarara"]
    assert ticked("Uganda", "") == ["country:UGA"]


def test_a_list_is_read_in_every_country_the_person_added():
    def keys_of(text, country, also):
        return [(it["status"], [p["key"] for p in it["places"]]) for it in read(text, country, also)["items"]]

    # Uganda is open, and Nigeria was added too.
    assert keys_of("Gulu, Kano, Jere", "UGA", ["UGA", "NGA"]) == [
        ("match", ["u-gulu"]),
        ("match", ["ng-kano"]),
        ("match", ["b-jere"]),
    ]
    # A name shared there is still a choice, a near spelling still only an offer.
    [(status, places)] = keys_of("Obi", "UGA", ["NGA"])
    assert (status, sorted(places)) == ("choose", ["be-obi", "n-obi"])
    assert keys_of("Maidugury", "UGA", ["NGA"]) == [("close", ["b-maiduguri"])]
    # What it was written under says where it is, so it is looked for nowhere else.
    assert keys_of("Northern Region: Kano", "UGA", ["NGA"])[1][0] != "match"
    assert keys_of("Northern Regon: Kano", "UGA", ["NGA"])[1][0] != "match"  # whether or not that was read
    # A name two of them have is a choice between them, whichever was added first.
    shared = {
        "NGA": PlaceIndex("NGA", "Nigeria", [_place("ng-central", "Central", 1)]),
        "UGA": PlaceIndex("UGA", "Uganda", [_place("ug-central", "Central Region", 1, country="UGA")]),
    }
    for also in (["NGA", "UGA"], ["UGA", "NGA"]):
        [(status, places)] = [
            (it["status"], [p["key"] for p in it["places"]])
            for it in match_text("Central", countries=COUNTRIES, load=shared.get, also=also)["items"]
        ]
        assert (status, sorted(places)) == ("choose", ["ng-central", "ug-central"])
    # Niger State, with Nigeria added; the country, once that is added itself.
    assert keys_of("Niger", "UGA", ["NGA"]) == [("match", ["ng-niger"])]
    assert keys_of("Niger", "UGA", ["NGA", "NER"]) == [("match", ["country:NER"])]
    assert read("nowhere at all", "", ["NGA"])["needs_country"] is False


def test_niger_is_a_state_in_a_nigerian_list_and_a_country_otherwise():
    assert ticked("Kano, Niger") == ["ng-kano", "ng-niger"]
    assert ticked("Nigeria: Kano, Niger", "") == ["ng-kano", "ng-niger"]
    assert ticked("Niger", "") == ["country:NER"]


def test_a_local_name_brings_its_districts():
    [item] = read("West Nile", "UGA")["items"]
    assert (item["group"], item["ticked"]) == ("West Nile", True)
    assert [p["key"] for p in item["places"]] == ["u-arua", "u-yumbe"]


@pytest.mark.parametrize(
    "text",
    [
        "Nigeria- Borno- MMC, JERE",
        "Nigeria-Borno-MMC-Jere",
        "- Nigeria - Borno - MMC - Jere - Moderate",
        "-Nigeria - Borno - Maiduguri Metropolitan Council, Jere_Hard",
        "Nigeria Borno: MMC and Jere",
        "Country- Nigeria, State -Borno, LGAs- MMC, Jere",
        "Borno, jere,maiduguri Metropolitan Council, Nigeria.",
    ],
)
def test_the_ways_people_write_the_same_answer(text):
    """Each shape is one people used on the Google Form this replaces."""
    assert sorted(ticked(text, "")) == ["b-jere", "b-maiduguri"]


def test_tight_dashes_separate_places_but_not_the_parts_of_a_name():
    places = [*UGA, _place("u-madi", "Madi-Okollo", 2, "ug-north", "UGA")]
    index = PlaceIndex("UGA", "Uganda", places)
    got = match_text("Uganda-Northern-Madi-Okollo-Gulu", countries=COUNTRIES, load={"UGA": index}.get)
    assert [(it["text"], it["ticked"]) for it in got["items"]] == [
        ("Uganda", False),
        ("Northern", False),
        ("Madi-Okollo", True),
        ("Gulu", True),
    ]


def test_places_side_by_side_with_dashes_are_all_taken():
    assert ticked("Nigeria- Borno -Kano- Benue", "") == ["ng-borno", "ng-kano", "ng-benue"]


def test_a_place_named_with_its_state_is_found():
    assert ticked("Jere and Gwale LGA of Kano State") == ["b-jere", "k-gwale"]


def test_a_list_with_no_country_asks_for_one():
    assert read("Gwale, Dala")["needs_country"] is True
    assert read("Gwale, Dala", "NGA")["needs_country"] is False


def test_a_place_written_twice_is_one_row_and_a_long_paste_is_bounded():
    assert ticked("Kano, Kano State, KANO") == ["ng-kano"]
    assert len(phrases("a place, " * 5000)) <= 250
