"""Can this plan be walked? (core/feasibility.py). Pure: no database."""

import math

import pytest

from connect_labs.microplans.core import feasibility as f

KM = 1 / 110.57  # degrees of latitude in a km, near the equator


def _area(i, east_km, north_km, *, visits=10, buildings=10, worker="W-1", size_km=0.1, **extra):
    x, y, h = east_km / 111.32, north_km * KM, size_km / 2
    dx, dy = h / 111.32, h * KM
    ring = [[x - dx, y - dy], [x + dx, y - dy], [x + dx, y + dy], [x - dx, y + dy], [x - dx, y - dy]]
    return {
        "id": f"A{i}",
        "geometry": {"type": "Polygon", "coordinates": [ring]},
        "centroid": [x, y],
        "building_count": buildings,
        "expected_visit_count": visits,
        "opportunity_access": worker,
        "status": "UNASSIGNED",
        **extra,
    }


def _worker(out, name="W-1"):
    return next(r for r in out["workers"] if r["name"] == name)


def _check(out, key):
    return next(c for c in out["checks"] if c["key"] == key)


def test_the_walk_is_the_route_between_areas_plus_the_walk_inside_them():
    out = f.measure([_area(0, 0, 0), _area(1, 1, 0), _area(2, 2, 0)])
    row = _worker(out)
    inside = 3 * f.ROUTE_CONSTANT * math.sqrt(10 * 0.01)
    assert row["walk_km"] == pytest.approx(2 + inside, abs=0.06)
    assert row["walk_km_per_day"] == pytest.approx((2 + inside) / 3, abs=0.06)  # 30 visits fill 3 days
    assert row["visits_per_day"] == 1.5  # over the default 20 working days
    assert row["gap_km"] == pytest.approx(1.0, abs=0.01)
    assert row["settlements"] == 3
    assert row["flags"] == []


def test_a_worker_split_between_far_settlements_is_flagged_with_the_far_areas():
    out = f.measure([_area(0, 0, 0), _area(1, 0.2, 0), _area(2, 6, 0)])
    assert _worker(out)["flags"] == ["gap"]
    assert _check(out, "gap")["over"] == ["W-1"]
    assert "far" in out["areas"]["A2"]
    assert "A0" not in out["areas"]


def test_too_many_visits_a_day_depends_on_the_length_of_the_campaign():
    areas = [_area(0, 0, 0, visits=150)]
    assert _worker(f.measure(areas))["flags"] == []
    assert _worker(f.measure(areas, {"campaign_days": 10}))["flags"] == ["visits"]


def test_a_long_walk_is_flagged_and_the_limit_is_a_setting():
    areas = [_area(i, 2 * i, 0, visits=1) for i in range(6)]  # 10 km for 6 visits
    assert "walk" in _worker(f.measure(areas))["flags"]
    assert "walk" not in _worker(f.measure(areas, {"max_walk_km_per_day": 20}))["flags"]


def test_buildings_left_out_count_only_against_the_plan():
    out = f.measure([_area(0, 0, 0, buildings=90), _area(1, 0.2, 0, buildings=10, status="EXCLUDED")])
    assert out["plan"]["left_out_pct"] == 10.0
    assert not _check(out, "left_out")["ok"]
    assert out["plan"]["work_areas"] == 1


def test_small_settlements_do_not_depend_on_how_finely_the_plan_was_cut():
    """Forty tiny work areas side by side are one settlement with a full day's work."""
    out = f.measure([_area(i, 0.05 * i, 0, visits=1, buildings=1, size_km=0.05) for i in range(40)])
    assert out["plan"]["settlements"] == 1
    assert out["plan"]["small_settlements"] == 0


def test_groups_stand_in_until_workers_are_assigned():
    out = f.measure([_area(0, 0, 0, worker=None, work_area_group="G1")])
    assert out["dimension"] == "group"
    assert out["workers"][0]["name"] == "G1"


@pytest.mark.parametrize("areas", [[], [{"id": "x", "centroid": []}]])
def test_a_plan_with_nothing_to_measure_says_so(areas):
    assert f.measure(areas)["available"] is False


def test_a_broken_outline_does_not_stop_the_figures():
    assert f.measure([_area(0, 0, 0, geometry={"type": "Polygon", "coordinates": "?"})])["available"]


def test_every_limit_says_how_strong_it_is_and_published_ones_say_where():
    for key, limit in f.limits_for().items():
        assert limit["evidence_label"], key
        assert limit["basis"], key
        if limit["evidence"] == f.PUBLISHED:
            assert limit["source"] and limit["url"].startswith("https://"), key
    assert f.LIMITS["max_visits_per_day"]["evidence"] == f.RULE
    assert f.LIMITS["max_gap_km"]["evidence"] == f.OURS


def test_a_limit_changed_for_a_plan_no_longer_claims_its_source():
    limit = f.limits_for({"max_walk_km_per_day": 8})["max_walk_km_per_day"]
    assert limit["value"] == 8 and limit["set_here"]
    assert limit["evidence_label"] == "Set for this plan"


@pytest.mark.parametrize(
    "bad",
    [{"nope": 1}, {"campaign_days": 0}, {"campaign_days": "9"}, {"campaign_days": True}, {"max_gap_km": 1e9}, []],
)
def test_bad_settings_are_refused(bad):
    with pytest.raises(ValueError):
        f.clean_settings(bad)


def test_density_is_never_a_check():
    """No published density limit was found, so the plan reports density and flags nothing on it."""
    out = f.measure([_area(0, 0, 0)])
    assert out["plan"]["visits_per_km2"] == pytest.approx(1000, rel=0.02)
    assert {c["key"] for c in out["checks"]} == {"visits", "walk", "gap", "small", "left_out"}
    assert f.break_even_density(5, 10) == pytest.approx(2.03, abs=0.01)
