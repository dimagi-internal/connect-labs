"""Tests for the microplans read MCP tools against a labs-only program."""

from __future__ import annotations

import pytest
from canopy_sdk.testing.built_once import built_once

import connect_labs.mcp.tools.microplans  # noqa: F401 — trigger @register
from connect_labs.labs.synthetic.models import SyntheticOpportunity
from connect_labs.mcp.tool_registry import get_tool
from connect_labs.microplans.core.data_access import ProgramPlanDataAccess

OPP = 10_088  # labs-only opp floor is 10_000
PROG = OPP  # labs-only program id IS the backing opp id (positive, >= floor)


@pytest.fixture(autouse=True)
def _allow_access(monkeypatch):
    from connect_labs.mcp.tools import synthetic as syn

    monkeypatch.setattr(syn, "_require_opportunity_access", lambda user, opportunity_id: None)


def _pt(lon, lat, props):
    return {"type": "Feature", "geometry": {"type": "Point", "coordinates": [lon, lat]}, "properties": props}


def _pins():
    feats = []
    for i in range(3):  # 3 primaries in cluster C0
        feats.append(
            _pt(
                8.0 + 0.001 * i,
                9.0,
                {"sample_type": "primary", "cluster": "C0", "order_in_cluster": i + 1, "arm": "intervention"},
            )
        )
    for i in range(2):  # 2 alternates in cluster C0
        feats.append(
            _pt(
                8.0 + 0.001 * i,
                9.001,
                {"sample_type": "alternate", "cluster": "C0", "order_in_cluster": i + 1, "arm": "intervention"},
            )
        )
    return {"type": "FeatureCollection", "features": feats}


_EMPTY = {"type": "FeatureCollection", "features": []}


@built_once
def study(db):
    SyntheticOpportunity.objects.create(
        opportunity_id=OPP, label="VM", program_name="VM Synthetic", gdrive_folder_id="f", labs_only=True
    )
    da = ProgramPlanDataAccess(PROG, access_token="labs-local")
    tse = da.create_plan(region="Tse", name="Tse", mode="sampling", pins=_pins(), hulls=_EMPTY)
    danto = da.create_plan(region="Danto", name="Danto", mode="sampling", pins=_pins(), hulls=_EMPTY)
    group = da.create_group(
        name="R1 — Tse × Danto",
        plan_ids=[tse.id, danto.id],
        kind="study",
        arms={str(tse.id): "intervention", str(danto.id): "control"},
    )
    return {"tse": tse.id, "danto": danto.id, "group": group.id}


@pytest.mark.django_db
def test_list_plans_returns_plans_and_group_arms(study, user):
    out = get_tool("microplans_list_plans").handler(user=user, program_id=PROG)
    assert {p["name"] for p in out["plans"]} == {"Tse", "Danto"}
    assert {p["region"] for p in out["plans"]} == {"Tse", "Danto"}
    assert all(p["phase"] == "sampled" for p in out["plans"])
    assert len(out["groups"]) == 1
    g = out["groups"][0]
    assert g["kind"] == "study"
    assert set(g["plan_ids"]) == {study["tse"], study["danto"]}
    assert g["arm_for"][str(study["tse"])] == "intervention"
    assert g["arm_for"][str(study["danto"])] == "control"


@pytest.mark.django_db
def test_plan_work_areas_are_compact_and_carry_sample_type(study, user):
    out = get_tool("microplans_plan_work_areas").handler(user=user, program_id=PROG, plan_id=study["tse"])
    was = out["work_areas"]
    assert out["n"] == 5  # 3 primary + 2 alternate
    types = sorted(w["sample_type"] for w in was)
    assert types == ["alternate", "alternate", "primary", "primary", "primary"]
    for w in was:
        assert w["cluster"] == "C0"
        assert isinstance(w["lon"], float) and isinstance(w["lat"], float)
        assert w["order_in_cluster"] is not None


@pytest.mark.django_db
def test_delete_plan_removes_it(study, user):
    out = get_tool("microplans_delete_plan").handler(user=user, program_id=PROG, plan_id=study["tse"])
    assert out == {"program_id": PROG, "plan_id": study["tse"], "deleted": True}
    remaining = {p["id"] for p in get_tool("microplans_list_plans").handler(user=user, program_id=PROG)["plans"]}
    assert study["tse"] not in remaining
    assert study["danto"] in remaining


@pytest.mark.django_db
def test_delete_plan_refuses_plan_not_in_program(study, user):
    from connect_labs.mcp.tool_registry import MCPToolError

    with pytest.raises(MCPToolError):
        get_tool("microplans_delete_plan").handler(user=user, program_id=PROG, plan_id=999_999)


@pytest.mark.django_db
def test_delete_group_removes_container_not_member_plans(study, user):
    out = get_tool("microplans_delete_group").handler(user=user, program_id=PROG, group_id=study["group"])
    assert out == {"program_id": PROG, "group_id": study["group"], "deleted": True}
    listed = get_tool("microplans_list_plans").handler(user=user, program_id=PROG)
    assert listed["groups"] == []
    # member plans survive the group delete
    assert {p["id"] for p in listed["plans"]} == {study["tse"], study["danto"]}


@pytest.mark.django_db
def test_transition_plan_advances_status(study, user):
    out = get_tool("microplans_transition_plan").handler(
        user=user, program_id=PROG, plan_id=study["tse"], to="in_review"
    )
    assert out["plan_status"] == "in_review"
    out = get_tool("microplans_transition_plan").handler(
        user=user, program_id=PROG, plan_id=study["tse"], to="approved"
    )
    assert out["plan_status"] == "approved"


@pytest.mark.django_db
def test_transition_plan_rejects_illegal_jump(study, user):
    from connect_labs.mcp.tool_registry import MCPToolError

    # draft -> approved skips in_review: illegal
    with pytest.raises(MCPToolError):
        get_tool("microplans_transition_plan").handler(user=user, program_id=PROG, plan_id=study["tse"], to="approved")


@pytest.mark.django_db
def test_transition_deploy_requires_opportunity_id(study, user):
    from connect_labs.mcp.tool_registry import MCPToolError

    for to in ("in_review", "approved"):
        get_tool("microplans_transition_plan").handler(user=user, program_id=PROG, plan_id=study["tse"], to=to)
    with pytest.raises(MCPToolError):
        get_tool("microplans_transition_plan").handler(user=user, program_id=PROG, plan_id=study["tse"], to="deployed")


def _square(lon, lat, d=0.0009):
    ring = [[lon, lat], [lon + d, lat], [lon + d, lat + d], [lon, lat + d], [lon, lat]]
    return {"type": "Polygon", "coordinates": [ring]}


def _coverage_hulls():
    """Six 100 m-ish cells in two clumps, as a coverage frame's hulls."""
    feats = []
    for i, (lon, lat) in enumerate(
        [(45.0, 3.0), (45.001, 3.0), (45.002, 3.0), (45.05, 3.05), (45.051, 3.05), (45.052, 3.05)]
    ):
        feats.append(
            {
                "type": "Feature",
                "geometry": _square(lon, lat),
                "properties": {"building_count": 10 + i, "expected_visit_count": 3 + i},
            }
        )
    return {"type": "FeatureCollection", "features": feats}


@built_once
def coverage_plan(db):
    SyntheticOpportunity.objects.create(
        opportunity_id=OPP, label="CHC", program_name="CHC", gdrive_folder_id="f", labs_only=True
    )
    da = ProgramPlanDataAccess(PROG, access_token="labs-local")
    plan = da.create_plan(region="Kahda", name="Kahda", mode="coverage", pins=_EMPTY, hulls=_coverage_hulls())
    da.close()
    return plan.id


@pytest.mark.django_db
def test_plan_work_areas_carry_coverage_sizing(coverage_plan, user):
    out = get_tool("microplans_plan_work_areas").handler(user=user, program_id=PROG, plan_id=coverage_plan)
    assert out["n"] == 6
    wa = out["work_areas"][0]
    assert wa["building_count"] == 10 and wa["expected_visit_count"] == 3
    assert wa["worker"] is None and "work_area_group" in wa


@pytest.mark.django_db
def test_group_and_assign_groups_then_assigns(coverage_plan, user):
    out = get_tool("microplans_group_and_assign").handler(
        user=user,
        program_id=PROG,
        plan_id=coverage_plan,
        grouping={"strategy": "bfs_adjacency", "target_buildings": 40, "buffer_distance_m": 150},
        assignment={"strategy": "round_robin", "workers": ["fhw-01", "fhw-02"]},
    )
    assert out["work_areas"] == 6 and out["ungrouped_work_areas"] == 0
    assert out["groups"] >= 2
    assert set(out["workers"]) <= {"fhw-01", "fhw-02"} and out["unassigned_work_areas"] == 0
    assert sum(w["expected_visits"] for w in out["workers"].values()) == sum(3 + i for i in range(6))
    # The plan itself now carries the groups and workers, with an audit per change.
    da = ProgramPlanDataAccess(PROG, access_token="labs-local")
    plan = da.get_plan(coverage_plan)
    da.close()
    assert all(w["opportunity_access"] in ("fhw-01", "fhw-02") for w in plan.work_areas)
    assert all(w["audit"] for w in plan.work_areas)


@pytest.mark.django_db
def test_group_and_assign_needs_something_to_do(coverage_plan, user):
    from connect_labs.mcp.tool_registry import MCPToolError

    with pytest.raises(MCPToolError) as exc:
        get_tool("microplans_group_and_assign").handler(user=user, program_id=PROG, plan_id=coverage_plan)
    assert exc.value.code == "INVALID_SCHEMA"


@pytest.mark.django_db
def test_group_and_assign_refuses_sampling_plans(study, user):
    from connect_labs.mcp.tool_registry import MCPToolError

    with pytest.raises(MCPToolError) as exc:
        get_tool("microplans_group_and_assign").handler(
            user=user, program_id=PROG, plan_id=study["tse"], assignment={"strategy": "round_robin", "workers": ["a"]}
        )
    assert exc.value.code == "INVALID_SCHEMA"
