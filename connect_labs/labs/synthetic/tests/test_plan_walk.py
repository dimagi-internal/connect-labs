"""Workers walk every work area their microplan group holds, not only the one they start in."""

from collections import Counter
from types import SimpleNamespace

import pytest

from connect_labs.labs.synthetic.plan_walk import walk_the_plan
from connect_labs.labs.synthetic.transplant_resolve import _group_work_areas


def _cell(i, size=0.0004, gap=0.002):
    x = 45 + i * gap
    return {
        "type": "Polygon",
        "coordinates": [[[x, 2], [x + size, 2], [x + size, 2 + size], [x, 2 + size], [x, 2]]],
    }


def _areas(expected, group="g1"):
    rows = [
        {"name": f"wa{i}", "geometry": _cell(i), "source": f"wa{i}", "workers": None, "group": group, "expected": e}
        for i, e in enumerate(expected)
    ]
    return _group_work_areas(rows, plan_label="microplan 1", plan_name="P")


def _manifest(areas, personas=("w1",)):
    return SimpleNamespace(
        geography=SimpleNamespace(
            persona_centers={p: [45.0002, 2.0002] for p in personas},
            persona_areas={p: areas[0]["name"] for p in personas},
        )
    )


def _visits(n, worker="w1", per_child=1):
    at = "2.000200 45.000200 480 6"
    return [
        {
            "id": f"{worker}-{i}",
            "username": worker,
            "entity_id": f"{worker}-c{i // per_child}",
            "visit_date": f"2026-12-{5 + i % 7:02d}",
            "location": at,
            "form_json": {"metadata": {"location": at}, "form": {"where": {"gps": at}, "n": i}},
        }
        for i in range(n)
    ]


def _cells_visited(visits):
    return Counter(round((float(v["location"].split()[1]) - 45.0002) / 0.002) for v in visits)


def test_a_full_plan_is_met_area_by_area():
    areas = _areas([3, 5, 2])
    visits = _visits(10)
    report = walk_the_plan(visits, _manifest(areas), areas, seed=1)
    assert _cells_visited(visits) == {0: 3, 1: 5, 2: 2}
    assert report["reached_in_full"] == 3 and report["not_reached"] == 0
    assert report["planned_visits"] == report["planned_visits_met"] == 10


def test_too_few_visits_leave_the_last_areas_short():
    areas = _areas([3, 5, 2])
    visits = _visits(6)
    report = walk_the_plan(visits, _manifest(areas), areas, seed=1)
    assert _cells_visited(visits) == {0: 3, 1: 3}
    assert (report["reached_in_full"], report["reached_in_part"], report["not_reached"]) == (1, 1, 1)


def test_visits_beyond_the_plan_are_spread_by_it():
    areas = _areas([3, 5, 2])
    visits = _visits(20)
    report = walk_the_plan(visits, _manifest(areas), areas, seed=1)
    assert _cells_visited(visits) == {0: 6, 1: 10, 2: 4}
    assert report["planned_visits_met"] == 10


def test_only_places_change_and_every_copy_of_the_gps_agrees():
    areas = _areas([3, 5, 2])
    visits, before = _visits(10), _visits(10)
    walk_the_plan(visits, _manifest(areas), areas, seed=1)
    for v, old in zip(visits, before, strict=True):
        assert v["form_json"]["metadata"]["location"] == v["form_json"]["form"]["where"]["gps"] == v["location"]
        assert v["location"].split()[2:] == ["480", "6"]
        assert {k: v[k] for k in ("id", "username", "entity_id", "visit_date")} == {
            k: old[k] for k in ("id", "username", "entity_id", "visit_date")
        }
        assert v["form_json"]["form"]["n"] == old["form_json"]["form"]["n"]


def test_a_child_seen_twice_stays_at_one_house():
    areas = _areas([3, 5, 2])
    visits = _visits(10, per_child=2)
    walk_the_plan(visits, _manifest(areas), areas, seed=1)
    homes = {}
    for v in visits:
        homes.setdefault(v["entity_id"], set()).add(v["location"])
    assert all(len(places) == 1 for places in homes.values())


def test_two_workers_in_a_group_divide_its_areas():
    areas = _areas([4, 4, 4, 4])
    visits = _visits(8, "w1") + _visits(8, "w2")
    walk_the_plan(visits, _manifest(areas, ("w1", "w2")), areas, seed=1)
    assert not set(_cells_visited(visits[:8])) & set(_cells_visited(visits[8:]))
    assert set(_cells_visited(visits)) == {0, 1, 2, 3}


def test_the_same_seed_gives_the_same_places():
    areas = _areas([3, 5, 2])
    a, b = _visits(10), _visits(10)
    walk_the_plan(a, _manifest(areas), areas, seed=1)
    walk_the_plan(b, _manifest(areas), areas, seed=1)
    assert [v["location"] for v in a] == [v["location"] for v in b]


@pytest.mark.parametrize("where", ["", None])
def test_a_visit_without_gps_gets_none(where):
    areas = _areas([3])
    visits = [{**v, "location": where} for v in _visits(3)]
    assert walk_the_plan(visits, _manifest(areas), areas, seed=1)["visits_placed"] == 0
    assert all(v["location"] == where for v in visits)


def test_areas_without_a_grouped_plan_are_left_alone():
    areas = _areas([3, 5], group="")
    assert all("parts" not in a for a in areas)
    assert walk_the_plan(_visits(4), _manifest(areas), areas, seed=1) is None


def test_visits_in_planned_work_areas_count_as_inside():
    """The worker's area is simplified to ~100 m; the check reads the plan's own 25-50 m cells."""
    from connect_labs.labs.synthetic.transplant import coverage_check

    areas = _areas([3, 5, 2])
    manifest = _manifest(areas)
    far = {"type": "Polygon", "coordinates": [[[50, 9], [51, 9], [51, 10], [50, 10], [50, 9]]]}
    manifest.geography.areas = {areas[0]["name"]: far}  # a coarse outline that misses the cells
    visits = _visits(10)
    walk_the_plan(visits, manifest, areas, seed=1)
    assert coverage_check(visits, manifest)["share_inside_worker_area"] == 0.0
    assert coverage_check(visits, manifest, areas)["share_inside_worker_area"] == 1.0
    visits[0]["location"] = "3.5 47.5 480 6"
    assert coverage_check(visits, manifest, areas)["share_inside_worker_area"] == 0.9


def test_the_settings_summary_says_how_much_of_the_plan_was_walked():
    from connect_labs.labs.synthetic.transplant_build import report_summary

    walked = {"planned_visits": 10, "planned_visits_met": 9}
    assert report_summary({"plan_walk": walked})["plan_walk"] == walked
