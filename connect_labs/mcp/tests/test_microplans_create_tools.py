"""Tests for the microplans bulk-create MCP tools (enqueue / status / param schema)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from canopy_sdk.testing.built_once import built_once
from django.contrib.auth import get_user_model

import connect_labs.mcp.tools.microplans_create  # noqa: F401 — triggers @register
from connect_labs.mcp.tool_registry import MCPToolError, get_tool

OPP = 10_091  # labs-only opp floor is 10_000
PROG = OPP


@built_once
def user(db):
    return get_user_model().objects.create_user(username="mc", password="p")


@pytest.fixture(autouse=True)
def _allow_access(monkeypatch):
    """Labs-only program access is gated on synthetic-opp visibility; stub it open."""
    from connect_labs.mcp.tools import synthetic as syn

    monkeypatch.setattr(syn, "_require_opportunity_access", lambda user, opportunity_id: None)


@built_once
def synthetic_opp(db):
    """Register the backing opp so PROG resolves as labs-only (no Connect token needed)."""
    from connect_labs.labs.synthetic.models import SyntheticOpportunity

    return SyntheticOpportunity.objects.create(
        opportunity_id=OPP, label="X", program_name="X", gdrive_folder_id="f", labs_only=True
    )


@pytest.mark.django_db
def test_bulk_create_enqueues_and_returns_run_id(user, synthetic_opp, monkeypatch):
    from connect_labs.microplans import tasks

    captured = {}

    def fake_delay(*args, **kwargs):
        captured["args"], captured["kwargs"] = args, kwargs
        return SimpleNamespace(id="task-xyz")

    monkeypatch.setattr(tasks.bulk_create_plans_task, "delay", fake_delay)

    out = get_tool("microplans_bulk_create_plans").handler(
        user=user,
        program_id=PROG,
        boundary_ids=["w1", "w2", "w3"],
        mode="coverage",
        cell_size_m=125,
        coverage_config={"min_confidence": 0.5, "exclude_isolated_singletons": True},
        grouping={"strategy": "bbox", "target_size": 20},
    )
    assert out["task_id"] == "task-xyz"
    assert out["run_id"].startswith("bulk-")
    assert out["n_wards"] == 3
    # The full coverage parameter surface + run_id/actor reach the task verbatim.
    kw = captured["kwargs"]
    assert kw["coverage_config"] == {"min_confidence": 0.5, "exclude_isolated_singletons": True}
    assert kw["run_id"] == out["run_id"]
    assert kw["actor"] == "mc"
    # plans_input carries one boundary per ward.
    plans_input = captured["args"][1]
    assert [p["boundary_id"] for p in plans_input] == ["w1", "w2", "w3"]


@pytest.mark.django_db
def test_bulk_create_rejects_empty_boundary_ids(user, synthetic_opp):
    with pytest.raises(MCPToolError) as exc:
        get_tool("microplans_bulk_create_plans").handler(user=user, program_id=PROG, boundary_ids=[])
    assert exc.value.code == "INVALID_SCHEMA"


@pytest.mark.django_db
def test_bulk_create_status_maps_states(user, monkeypatch):
    import connect_labs.mcp.tools.microplans_create as mc

    # A SUCCESS result surfaces the final rows + run_id.
    fake = SimpleNamespace(
        state="SUCCESS",
        info={},
        result={
            "results": [{"boundary_id": "w1", "status": "ok", "plan_id": 7}],
            "created": 1,
            "total": 1,
            "run_id": "bulk-abc",
        },
    )
    monkeypatch.setattr(mc, "AsyncResult", lambda tid: fake, raising=False)
    # AsyncResult is imported inside the handler, so patch the celery symbol it binds.
    monkeypatch.setattr("celery.result.AsyncResult", lambda tid: fake)
    from connect_labs.microplans.models import TaskOwner

    TaskOwner.record("task-xyz", user)
    out = get_tool("microplans_bulk_create_status").handler(user=user, task_id="task-xyz")
    assert out["state"] == "completed"
    assert out["created"] == 1 and out["run_id"] == "bulk-abc"
    assert out["results"][0]["plan_id"] == 7


def _succeeded(monkeypatch):
    """A finished task whose results name a plan -- what a stranger must not see."""
    fake = SimpleNamespace(
        state="SUCCESS",
        info={},
        result={"results": [{"boundary_id": "w1", "status": "ok", "plan_id": 7}], "created": 1, "total": 1},
    )
    monkeypatch.setattr("celery.result.AsyncResult", lambda tid: fake)


@pytest.mark.django_db
def test_bulk_create_records_the_starter_and_only_they_can_poll(user, synthetic_opp, monkeypatch):
    from connect_labs.microplans import tasks

    monkeypatch.setattr(tasks.bulk_create_plans_task, "delay", lambda *a, **k: SimpleNamespace(id="task-own"))
    get_tool("microplans_bulk_create_plans").handler(user=user, program_id=PROG, boundary_ids=["w1"])
    _succeeded(monkeypatch)

    status = get_tool("microplans_bulk_create_status").handler
    assert status(user=user, task_id="task-own")["results"][0]["plan_id"] == 7

    stranger = get_user_model().objects.create_user(username="other", password="p")
    with pytest.raises(MCPToolError) as exc:
        status(user=stranger, task_id="task-own")
    assert exc.value.code == "NOT_FOUND"


@pytest.mark.django_db
def test_bulk_create_status_hides_another_users_task_like_an_unknown_one(user, monkeypatch):
    from connect_labs.microplans.models import TaskOwner

    owner = get_user_model().objects.create_user(username="owner", password="p")
    TaskOwner.record("task-theirs", owner)
    _succeeded(monkeypatch)
    status = get_tool("microplans_bulk_create_status").handler

    with pytest.raises(MCPToolError) as theirs:
        status(user=user, task_id="task-theirs")
    with pytest.raises(MCPToolError) as unknown:
        status(user=user, task_id="task-nobody")
    assert theirs.value.code == unknown.value.code == "NOT_FOUND"
    assert "plan_id" not in theirs.value.message and "task-theirs" in theirs.value.message


@pytest.mark.django_db
def test_a_restricted_call_cannot_poll_a_task_a_full_access_call_started(user, monkeypatch):
    import connect_labs.mcp.tools.microplans_create as mc
    from connect_labs.microplans.models import TaskOwner

    TaskOwner.record("task-full", user, restricted=False)
    _succeeded(monkeypatch)
    monkeypatch.setattr(mc, "_restricted_call", lambda: True)
    with pytest.raises(MCPToolError) as exc:
        get_tool("microplans_bulk_create_status").handler(user=user, task_id="task-full")
    assert exc.value.code == "NOT_FOUND"


@pytest.mark.django_db
def test_coverage_param_schema_reflects_dataclasses(user):
    out = get_tool("microplans_coverage_param_schema").handler(user=user)
    cov_fields = {f["name"] for f in out["coverage_config"]["fields"]}
    # Every CoverageConfig knob is discoverable — not just cell_size_m.
    assert {"cell_size_m", "min_confidence", "sources", "exclude_isolated_singletons", "population"} <= cov_fields
    group_fields = {f["name"] for f in out["grouping"]["fields"]}
    assert {
        "strategy",
        "target_size",
        "target_buildings",
        "buffer_distance_m",
        "max_buildings",
        "min_buildings",
        "max_reach_m",
    } <= group_fields
    assert set(out["grouping"]["strategies"]) == {"bbox", "bfs_adjacency", "barrier_aware", "balanced"}
    assign_fields = {f["name"] for f in out["assignment"]["fields"]}
    assert {"strategy", "workers", "restarts", "seed"} <= assign_fields
    # Defaults + help are present so the surface is self-describing.
    cell = next(f for f in out["coverage_config"]["fields"] if f["name"] == "cell_size_m")
    assert cell["default"] == 100.0 and cell["help"]


_EMPTY = {"type": "FeatureCollection", "features": []}


def _coverage_cell():
    return {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": {"type": "Polygon", "coordinates": [[[0, 0], [0, 0.001], [0.001, 0.001], [0, 0]]]},
                "properties": {
                    "building_count": 4,
                    "expected_visit_count": 4,
                    "cluster": "0-0",
                    "area_id": 0,
                    "ward": "W",
                    "cell_size_m": 100,
                    "roof_area_m2": 120.0,
                    "dist_to_multi_m": 0.0,
                },
            }
        ],
    }


@pytest.mark.django_db
def test_coverage_capture_round_trips_through_read_tools(user):
    """Real LabsRecord round-trip: create_plan persists coverage_config/coverage_stats/
    run_meta and the read tools surface them (closes the mocked-DA gap)."""
    import connect_labs.mcp.tools.microplans  # noqa: F401 — register read tools
    from connect_labs.labs.synthetic.models import SyntheticOpportunity
    from connect_labs.microplans.core.data_access import ProgramPlanDataAccess

    SyntheticOpportunity.objects.create(
        opportunity_id=OPP, label="X", program_name="X", gdrive_folder_id="f", labs_only=True
    )
    da = ProgramPlanDataAccess(PROG, access_token="labs-local")
    stats = [{"work_areas": 1, "retained_buildings": 4, "per_area": [{"ward": "W", "work_areas": 1}]}]
    plan = da.create_plan(
        region="W",
        name="W",
        mode="coverage",
        pins=_EMPTY,
        hulls=_coverage_cell(),
        coverage_config={"cell_size_m": 100, "min_confidence": 0.5},
        coverage_stats=stats,
        run_meta={"run_id": "bulk-rt", "index": 0},
    )

    out = get_tool("microplans_plan_work_areas").handler(user=user, program_id=PROG, plan_id=plan.id)
    assert out["coverage_config"] == {"cell_size_m": 100, "min_confidence": 0.5}
    assert out["coverage_stats"] == stats
    assert out["run_meta"]["run_id"] == "bulk-rt"

    listed = get_tool("microplans_list_plans").handler(user=user, program_id=PROG)
    assert listed["plans"][0]["run_id"] == "bulk-rt"


_TOWN = {"type": "Polygon", "coordinates": [[[43.6, 3.1], [43.7, 3.1], [43.7, 3.2], [43.6, 3.2], [43.6, 3.1]]]}


@pytest.mark.django_db
def test_bulk_create_takes_drawn_areas(user, synthetic_opp, monkeypatch):
    from connect_labs.microplans import tasks

    captured = {}
    monkeypatch.setattr(
        tasks.bulk_create_plans_task,
        "delay",
        lambda *a, **k: captured.update(args=a, kwargs=k) or SimpleNamespace(id="t-d"),
    )
    out = get_tool("microplans_bulk_create_plans").handler(
        user=user, program_id=PROG, areas=[{"name": "Baidoa town", "geometry": _TOWN, "population": 5000}]
    )
    assert out["n_wards"] == 1 and out["n_drawn"] == 1
    assert captured["args"][1] == [{"name": "Baidoa town", "geometry": _TOWN, "population": 5000}]


@pytest.mark.django_db
@pytest.mark.parametrize(
    "area",
    [
        {"name": "x", "geometry": {"type": "Point", "coordinates": [1, 2]}},
        {"name": "", "geometry": _TOWN},
        {"name": "x", "geometry": _TOWN, "population": -1},
        {"name": "x", "geometry": {"type": "Polygon", "coordinates": [[[400, 3], [401, 3], [401, 4], [400, 3]]]}},
    ],
)
def test_bulk_create_refuses_bad_drawn_areas(user, synthetic_opp, area):
    with pytest.raises(MCPToolError) as exc:
        get_tool("microplans_bulk_create_plans").handler(user=user, program_id=PROG, areas=[area])
    assert exc.value.code == "INVALID_SCHEMA"


@pytest.mark.django_db
def test_bulk_task_plans_a_drawn_area(monkeypatch):
    """The worker grids an inline geometry (no AdminBoundary) and stores it as a drawn input area."""
    from connect_labs.microplans import tasks

    seen = {}

    def fake_create(da, **kw):
        seen.update(kw)
        return SimpleNamespace(id=99, work_areas=[1, 2])

    monkeypatch.setattr(tasks, "create_boundary_plan", fake_create)
    monkeypatch.setattr(tasks, "set_task_progress", lambda *a, **k: None)

    class _DA:
        def close(self):
            pass

    monkeypatch.setattr("connect_labs.microplans.core.data_access.ProgramPlanDataAccess", lambda *a, **k: _DA())
    out = tasks.bulk_create_plans_task.run(
        PROG, [{"name": "Baidoa town", "geometry": _TOWN, "population": 5000}], "coverage", {}, 100.0, "labs-local"
    )
    assert out["created"] == 1, out
    assert seen["geometry"] == _TOWN and seen["population"] == 5000
    assert seen["kind"] == "draw" and seen["boundary_id"] == ""
