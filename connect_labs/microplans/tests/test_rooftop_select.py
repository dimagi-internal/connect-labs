"""CHC RoofTop WA Picker rules (``microplans/rooftop/select.py``), on generated 50 m grids."""

import math

import pytest

from connect_labs.microplans.rooftop import select

LON0, LAT0 = 11.18, 9.74
DLAT = 50 / 110_574
DLON = 50 / (111_320 * math.cos(math.radians(LAT0)))


def _wa(i, j, *, case_id=None, status="VISITED", ward="Boh", slug=None, buildings=3):
    """The work area in grid column ``i``, row ``j``: a 50 m square."""
    lon, lat = LON0 + i * DLON, LAT0 + j * DLAT
    ring = [
        [lon - DLON / 2, lat - DLAT / 2],
        [lon + DLON / 2, lat - DLAT / 2],
        [lon + DLON / 2, lat + DLAT / 2],
        [lon - DLON / 2, lat + DLAT / 2],
        [lon - DLON / 2, lat - DLAT / 2],
    ]
    return {
        "case_id": case_id or f"c{i}_{j}",
        "slug": slug or f"S{i}_{j}",
        "ward": ward,
        "lga": "Shongom",
        "state": "Gombe",
        "group": "G1",
        "status": status,
        "lon": lon,
        "lat": lat,
        "boundary": {"type": "Polygon", "coordinates": [ring]},
        "buildings": buildings,
    }


def _round(was, visits=None, label="R0"):
    """``visits``: {case_id: (hsd, ncf)}."""
    rows = []
    for case_id, (hsd, ncf) in (visits or {}).items():
        rows += [{"wa_case_id": case_id, "form_name": select.HSD_FORM_NAME, "status": "approved"}] * hsd
        rows += [{"wa_case_id": case_id, "form_name": select.NCF_FORM_NAME, "status": "approved"}] * ncf
    return {"opportunity_id": 1, "label": label, "work_areas": was, "visit_counts": select.count_visits(rows)}


def _by_slug(result):
    return {s["slug"]: s for s in result["squares"]}


def test_visits_count_at_every_status_but_duplicate_and_trial():
    rows = [
        {"wa_case_id": "a", "form_name": select.HSD_FORM_NAME, "status": st}
        for st in ("approved", "pending", "rejected", "over_limit", "duplicate", "trial")
    ] + [{"wa_case_id": "a", "form_name": "Something else", "status": "approved"}]
    assert select.count_visits(rows) == {"a": {"hsd": 4, "ncf": 0}}


def test_combined_status_order():
    assert select.combined_status(1, 5, True) == select.CHILD_FOUND
    assert select.combined_status(0, 1, True) == select.NCF
    assert select.combined_status(0, 0, True) == select.INACCESSIBLE
    assert select.combined_status(0, 0, False) == select.NOT_VISITED


def test_rounds_merge_on_the_same_square_and_children_in_any_round_make_it_child_found():
    r0 = _round([_wa(0, 0)], {"c0_0": (0, 2)})
    r1 = _round([_wa(0, 0, case_id="r1", slug="NEWSLUG")], {"r1": (3, 0)}, "R1")
    result = select.build_squares([r0, r1])
    assert len(result["squares"]) == 1
    sq = result["squares"][0]
    assert sq["slug"] == "S0_0"  # described by the earliest round
    assert (sq["hsd"], sq["ncf"], sq["status"]) == (3, 2, select.CHILD_FOUND)
    assert [(p["r"], p["slug"], p["hsd"], p["ncf"]) for p in sq["rounds"]] == [(0, "S0_0", 0, 2), (1, "NEWSLUG", 3, 0)]


def test_a_square_only_in_a_later_round_is_still_listed():
    result = select.build_squares([_round([_wa(0, 0)]), _round([_wa(5, 5)], label="R1")])
    assert sorted(s["slug"] for s in result["squares"]) == ["S0_0", "S5_5"]


def test_a_square_drawn_slightly_off_in_a_later_round_joins_the_earlier_one():
    later = _wa(0, 0, case_id="r1", slug="OFF")
    later["lon"] += DLON * 0.1
    result = select.build_squares([_round([_wa(0, 0)]), _round([later], {"r1": (1, 0)}, "R1")])
    assert len(result["squares"]) == 1 and result["squares"][0]["hsd"] == 1


def test_inaccessible_needs_connects_approved_status_and_no_visits():
    r0 = _round([_wa(0, 0, status="INACCESSIBLE"), _wa(3, 0, status="REQUEST_FOR_INACCESSIBLE")])
    r1 = _round([_wa(0, 0, case_id="x"), _wa(3, 0, case_id="y")], label="R1")
    sq = _by_slug(select.build_squares([r0, r1]))
    assert sq["S0_0"]["status"] == select.INACCESSIBLE
    assert sq["S3_0"]["status"] == select.NOT_VISITED


def test_neighbours_are_the_8_touching_squares_and_not_the_next_ring():
    was = [_wa(i, j) for i in range(-2, 3) for j in range(-2, 3)]
    sq = _by_slug(select.build_squares([_round(was)]))
    centre = sq["S0_0"]
    touching = {f"S{i}_{j}" for i in (-1, 0, 1) for j in (-1, 0, 1)} - {"S0_0"}
    keys = {s["key"]: slug for slug, s in sq.items()}
    assert {keys[k] for k in centre["neighbours"]} == touching
    assert len(sq["S-2_-2"]["neighbours"]) == 3  # a corner of the block


def test_neighbours_ignore_the_ward():
    sq = _by_slug(select.build_squares([_round([_wa(0, 0, ward="A"), _wa(1, 0, ward="B")])]))
    assert len(sq["S0_0"]["neighbours"]) == 1


def test_child_found_needs_the_minimum_visits_summed_over_rounds():
    r0 = _round([_wa(0, 0)], {"c0_0": (6, 0)})
    r1 = _round([_wa(0, 0, case_id="r1")], {"r1": (4, 0)}, "R1")
    sq = select.build_squares([r0, r1])["squares"][0]
    assert sq["hsd"] == 10
    assert select.is_eligible(sq, 10)
    assert not select.is_eligible(sq, 11)
    assert "fewer than 11" in select.why_not_eligible(sq, 11)


def test_child_found_is_blocked_by_an_ncf_or_inaccessible_neighbour_even_on_a_corner():
    for neighbour in (_wa(1, 1), _wa(1, 1, status="INACCESSIBLE")):
        visits = {"c0_0": (12, 0), "c1_1": (0, 1)} if neighbour["status"] == "VISITED" else {"c0_0": (12, 0)}
        sq = _by_slug(select.build_squares([_round([_wa(0, 0), neighbour], visits)]))
        assert not select.is_eligible(sq["S0_0"], 10)


def test_child_found_is_not_blocked_by_child_found_or_not_visited_neighbours_or_the_next_ring():
    was = [_wa(0, 0), _wa(1, 0), _wa(0, 1), _wa(2, 0)]
    visits = {"c0_0": (10, 0), "c1_0": (1, 0), "c2_0": (0, 3)}  # c0_1 not visited; c2_0 is NCF 2 squares away
    sq = _by_slug(select.build_squares([_round(was, visits)]))
    assert select.is_eligible(sq["S0_0"], 10)
    assert not select.is_eligible(sq["S1_0"], 10)  # 1 visit, and the NCF square touches it


def test_ncf_is_blocked_by_child_found_or_inaccessible_neighbours_only():
    was = [_wa(0, 0), _wa(1, 0), _wa(0, 1), _wa(5, 5), _wa(6, 5, status="INACCESSIBLE"), _wa(9, 9)]
    visits = {"c0_0": (0, 1), "c1_0": (0, 1), "c0_1": (0, 0), "c5_5": (0, 1), "c9_9": (0, 1)}
    sq = _by_slug(select.build_squares([_round(was, visits)]))
    assert select.is_eligible(sq["S0_0"], 10)  # NCF + not-visited neighbours only
    assert not select.is_eligible(sq["S5_5"], 10)  # inaccessible neighbour
    was2 = [_wa(0, 0), _wa(0, 1)]
    sq2 = _by_slug(select.build_squares([_round(was2, {"c0_0": (0, 2), "c0_1": (1, 0)})]))
    assert "Child Found neighbour" in select.why_not_eligible(sq2["S0_0"], 10)


def test_a_neighbour_that_found_children_in_a_later_round_blocks_an_ncf_square():
    r0 = _round([_wa(0, 0), _wa(0, 1)], {"c0_0": (0, 1), "c0_1": (0, 1)})
    r1 = _round([_wa(0, 1, case_id="r1")], {"r1": (2, 0)}, "R1")
    sq = _by_slug(select.build_squares([r0, r1]))
    assert sq["S0_1"]["status"] == select.CHILD_FOUND
    assert not select.is_eligible(sq["S0_0"], 10)


def test_inaccessible_and_not_visited_squares_are_never_eligible():
    sq = _by_slug(select.build_squares([_round([_wa(0, 0, status="INACCESSIBLE"), _wa(5, 5)])]))
    assert not select.is_eligible(sq["S0_0"], 0) and not select.is_eligible(sq["S5_5"], 0)


def test_ward_names_match_with_underscores_and_case():
    assert select.ward_key("Gidan_Maikano") == select.ward_key("gidan  maikano")


def test_most_visits_first_per_ward_up_to_the_targets():
    # Ward A: 4 isolated Child Found squares (3 squares apart) and 2 NCF; ward B: 1 Child Found.
    was = [_wa(3 * k, 0, ward="A", buildings=k) for k in range(4)]
    was += [_wa(3 * k, 9, ward="A") for k in range(2)] + [_wa(30, 30, ward="B")]
    visits = {"c0_0": (10, 0), "c3_0": (20, 0), "c6_0": (15, 0), "c9_0": (15, 0), "c0_9": (0, 1), "c3_9": (0, 4)}
    visits["c30_30"] = (11, 0)
    sq = _by_slug(select.build_squares([_round(was, visits)]))
    picks = select.pick_most_visits(list(sq.values()), 10, child_found_per_ward=3, ncf_per_ward=1)
    slug_of = {s["key"]: slug for slug, s in sq.items()}
    # 20 first; the two with 15 tie and the one with more buildings wins; then the NCF with more visits.
    assert [slug_of[k] for k in picks["a"]] == ["S3_0", "S9_0", "S6_0", "S3_9"]
    assert [slug_of[k] for k in picks["b"]] == ["S30_30"]


def test_the_square_size_is_measured_from_the_boundaries():
    result = select.build_squares([_round([_wa(0, 0), _wa(1, 0)])])
    assert abs(result["square_m"] - 50) < 1 and abs(result["neighbour_m"] - 75) < 1.5


def _scaled(wa, factor):
    """``wa`` with its boundary ``factor`` times as wide, about the same centre."""
    ring = [
        [wa["lon"] + (x - wa["lon"]) * factor, wa["lat"] + (y - wa["lat"]) * factor]
        for x, y in wa["boundary"]["coordinates"][0]
    ]
    return {**wa, "boundary": {"type": "Polygon", "coordinates": [ring]}}


def test_an_uploaded_files_work_areas_do_not_change_the_square_size():
    # 50 m squares from Connect; the file's five areas are 200 m across. The square stays 50 m.
    connect = _round([_wa(0, 0), _wa(1, 0)])
    big = [_scaled(_wa(100 + 8 * k, 100, case_id=f"u{k}"), 4) for k in range(5)]
    built = select.build_squares([connect, {"label": "CSV 1", "uploaded": True, "work_areas": big}])
    assert built["square_m"] == pytest.approx(50, rel=0.05)
    # Without the mark, the five big ones would set it.
    unmarked = select.build_squares([connect, {"label": "CSV 1", "work_areas": big}])
    assert unmarked["square_m"] > 150
