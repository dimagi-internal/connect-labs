"""A microplan's worker groups, not its work areas, are the areas a transplant staffs."""

from connect_labs.labs.synthetic.transplant_resolve import _group_work_areas


def _square(x: float, y: float, d: float = 0.01) -> dict:
    return {
        "type": "Polygon",
        "coordinates": [[[x, y], [x + d, y], [x + d, y + d], [x, y + d], [x, y]]],
    }


def _row(i: int, group: str) -> dict:
    return {
        "name": f"P · WA {i}",
        "geometry": _square(i * 0.02, 0.0),
        "source": "s",
        "workers": None,
        "group": group,
    }


def test_grouped_work_areas_become_one_area_per_group():
    # 773 work areas in 91 groups needed 773 workers (the error Jonathan hit on regenerate);
    # grouped, the plan needs one worker per group.
    rows = [_row(i, f"g{i % 91}") for i in range(773)]
    out = _group_work_areas(rows, plan_label="microplan 1 (P)", plan_name="P")
    assert len(out) == 91
    assert all(a["workers"] is None and "group" not in a for a in out)
    assert all(a["geometry"]["type"] in ("Polygon", "MultiPolygon") for a in out)


def test_ungrouped_work_areas_are_kept_together_as_one_more_area():
    rows = [_row(0, "a"), _row(1, "a"), _row(2, ""), _row(3, "")]
    out = _group_work_areas(rows, plan_label="microplan 1 (P)", plan_name="P")
    assert [a["name"] for a in out] == ["P · group a", "P · ungrouped work areas"]
    assert "2 work areas" in out[1]["source"]


def test_a_plan_without_groups_keeps_one_area_per_work_area():
    rows = [_row(i, "") for i in range(3)]
    out = _group_work_areas(rows, plan_label="microplan 1 (P)", plan_name="P")
    assert [a["name"] for a in out] == ["P · WA 0", "P · WA 1", "P · WA 2"]
