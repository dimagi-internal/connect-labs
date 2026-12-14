"""The follow-up survey sample: programme records + area pins, blinded (microplans/followup/frame.py)."""

from collections import Counter

from connect_labs.microplans.followup import frame


def _visit(entity, worker, outcome, date="2026-10-01", location="12.0 7.5 0 5"):
    form = {"form": {"anthropometric_appetite": {"muac_measurement": {"muac_qualifies": outcome}}}}
    return {"entity_id": entity, "username": worker, "visit_date": date, "location": location, "form_json": form}


def test_the_first_screening_decides_whether_a_child_was_referred():
    visits = [
        _visit("c1", "w1", "no", date="2026-10-05"),
        _visit("c1", "w1", "yes", date="2026-10-01"),  # earlier: this one counts
        _visit("c2", "w2", "no"),
    ]
    records, dropped = frame.screening_records(visits)
    assert {r.entity_id: r.referred for r in records} == {"c1": True, "c2": False}
    assert dropped == {"no_gps": 0}


def test_visits_without_an_outcome_are_not_screenings_and_no_gps_is_counted():
    visits = [
        {"entity_id": "c9", "username": "w", "visit_date": "2026-10-01", "location": "1 1 0 0", "form_json": {}},
        _visit("c1", "w1", "no", location=""),
        _visit("c2", "w1", "no", location="0 0 0 0"),
    ]
    records, dropped = frame.screening_records(visits)
    assert records == []
    assert dropped == {"no_gps": 2}


def _records(n_treated, per_worker):
    records = [frame.ScreeningRecord(f"t{i}", "w0", 12.0, 7.5, True) for i in range(n_treated)]
    for worker, n in per_worker.items():
        records += [frame.ScreeningRecord(f"{worker}-{i}", worker, 12.0, 7.5, False) for i in range(n)]
    return records


def test_a_small_treated_group_is_surveyed_in_full():
    households = frame.draw_list_groups(_records(40, {"a": 100}), frame.FollowupConfig(not_treated_n=10))
    treated = [h for h in households if h.group == "treated"]
    assert len(treated) == 40 and all(h.weight == 1.0 for h in treated)


def test_a_large_treated_group_is_sampled_with_weights():
    config = frame.FollowupConfig(treated_census_max=50, treated_n=25, not_treated_n=0)
    treated = [h for h in frame.draw_list_groups(_records(100, {}), config) if h.group == "treated"]
    assert len(treated) == 25 and len({h.source for h in treated}) == 25
    assert all(h.weight == 4.0 for h in treated)


def test_the_not_treated_sample_is_allocated_across_workers_in_proportion():
    config = frame.FollowupConfig(not_treated_n=100)
    households = frame.draw_list_groups(_records(0, {"busy": 900, "quiet": 100}), config)
    per_worker = Counter(h.worker for h in households if h.group == "screened_not_treated")
    assert per_worker == {"busy": 90, "quiet": 10}
    # Weighting back gives each worker's screened count.
    weights = {w: sum(h.weight for h in households if h.worker == w) for w in per_worker}
    assert round(weights["busy"]) == 900 and round(weights["quiet"]) == 100


def test_the_draw_is_reproducible_from_its_seed():
    records = _records(0, {"a": 500, "b": 300})
    first = frame.draw_list_groups(records, frame.FollowupConfig(not_treated_n=50, seed=7))
    again = frame.draw_list_groups(records, frame.FollowupConfig(not_treated_n=50, seed=7))
    assert [h.source for h in first] == [h.source for h in again]


def _pin(arm, cluster, sample_type="primary", weight=2.5):
    return {
        "geometry": {"type": "Point", "coordinates": [7.6, 12.1]},
        "properties": {"arm": arm, "cluster": cluster, "sample_type": sample_type, "weight": weight},
    }


def test_area_pins_become_area_groups_and_alternates_are_left_out():
    pins = [_pin("intervention", 3), _pin("comparison", 4), _pin("comparison", 4, sample_type="alternate")]
    households = frame.area_households(pins)
    assert [h.group for h in households] == ["intervention_area", "comparison_area"]
    assert households[0].lat == 12.1 and households[0].lon == 7.6
    assert households[1].source == "comparison:psu-4" and households[1].weight == 2.5


def test_the_firm_list_carries_nothing_that_tells_the_groups_apart():
    households = frame.draw_list_groups(_records(5, {"a": 20}), frame.FollowupConfig(not_treated_n=5))
    households += frame.area_households([_pin("intervention", 1), _pin("comparison", 2)])
    firm, key = frame.blind(households, seed=1)
    assert all(set(row) == {"id", "lat", "lon"} for row in firm)
    assert [row["id"] for row in firm] == [row["id"] for row in key]
    assert firm[0]["id"] == "HH-0001"
    # The shuffle mixes the groups rather than keeping them in blocks.
    groups_in_order = [row["group"] for row in key]
    assert groups_in_order != sorted(groups_in_order, key=frame.GROUPS.index)
    assert frame.summarise(key)["by_group"] == {
        "treated": 5,
        "screened_not_treated": 5,
        "intervention_area": 1,
        "comparison_area": 1,
    }


def test_area_sample_check_states_a_comparison_shortfall_and_why():
    """A comparison arm either reaches its planned rooftops or the plan says how short and why."""
    from connect_labs.microplans.followup.frame import area_sample_check

    stats = [
        {"arm": "intervention", "psus_selected": 12, "psus_target": 12, "primaries": 96, "primaries_target": 96},
        {
            "arm": "comparison",
            "psus_selected": 9,
            "psus_target": 12,
            "primaries": 72,
            "primaries_target": 96,
            "shortfall": {
                "reason": "density_mismatch",
                "psus": 9,
                "psus_target": 12,
                "primaries": 72,
                "primaries_target": 96,
                "clusters_formed": 30,
                "clusters_in_density_range": 9,
            },
        },
    ]
    wards = [{"name": "Mairi", "arm": "intervention"}, {"name": "Dalori", "arm": "comparison"}]
    rows = {r["arm"]: r for r in area_sample_check(stats, wards)}
    assert rows["intervention"]["note"] is None
    assert (rows["intervention"]["planned"], rows["intervention"]["drawn"]) == (96, 96)
    note = rows["comparison"]["note"]
    assert (rows["comparison"]["planned"], rows["comparison"]["drawn"]) == (96, 72)
    assert "72 of 96 planned households drawn in Dalori" in note
    assert "only 9 of its 30 settlement clusters" in note
    assert "Add a bordering" in note


def test_area_sample_check_is_quiet_when_every_arm_reaches_its_plan():
    from connect_labs.microplans.followup.frame import area_sample_check

    stats = [
        {"arm": a, "primaries": 96, "primaries_target": 96, "shortfall": None} for a in ("intervention", "comparison")
    ]
    assert all(r["note"] is None for r in area_sample_check(stats, []))
