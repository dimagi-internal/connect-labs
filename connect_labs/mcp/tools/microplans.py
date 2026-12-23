"""MCP read tools for microplans programs.

A generic, read-only window onto a program's plans, study groups, and sampled
work areas — enough for an external caller (e.g. the synthetic survey generator)
to ground synthetic data on the real primary/alternate footprints without a
session. Works for labs-only synthetic programs (``program_id`` in the reserved
``>= LABS_ONLY_OPP_ID_FLOOR`` range = the backing opp id), which short-circuit to
the labs DB; real program reads (PKs below the floor) go through the production
LabsRecord API, which enforces membership.
"""

from __future__ import annotations

import logging

from ..connect_token import require_connect_token
from ..tool_registry import MCPToolError, register

logger = logging.getLogger(__name__)

# Lifecycle statuses a plan can be moved to (see microplans.core.plan.PLAN_STATUSES).
_PLAN_STATUSES = ("draft", "in_review", "approved", "deployed", "archived")


def _is_labs_only(program_id) -> bool:
    """A labs-only program surfaces as a program id in the reserved
    ``>= LABS_ONLY_OPP_ID_FLOOR`` range (= its backing opp id)."""
    from connect_labs.labs.synthetic.local_records_backend import is_labs_only_opportunity_id

    return is_labs_only_opportunity_id(int(program_id))


def _require_program_access(user, program_id: int) -> None:
    """Gate access. Labs-only programs are checked via the synthetic opp's labs
    visibility (the program id IS the backing opp id); real programs rely on the
    prod LabsRecord API membership check at read time, so we only require the
    caller to carry a Connect token."""
    if _is_labs_only(program_id):
        from .synthetic import _require_opportunity_access

        _require_opportunity_access(user, int(program_id))
    else:
        require_connect_token(user)


def _data_access(user, program_id: int):
    """Build a ProgramPlanDataAccess for ``program_id``. BaseDataAccess requires
    an access token to construct; for a labs-only program it is never used (the
    client short-circuits to the local backend), so a placeholder is fine when the
    user has no Connect token."""
    from connect_labs.microplans.core.data_access import ProgramAccessDenied, ProgramPlanDataAccess

    if _is_labs_only(program_id):
        try:
            token = require_connect_token(user)
        except MCPToolError:
            token = "labs-local"  # unused for labs-only programs
    else:
        token = require_connect_token(user)
    try:
        return ProgramPlanDataAccess(int(program_id), user=user, access_token=token)
    except ProgramAccessDenied:
        # The dispatcher's labs-only gate refuses this first; this is the same
        # answer for a caller that reaches the handler without it.
        raise MCPToolError("NOT_FOUND", f"program {program_id} is not there, or you cannot open it")


@register(
    name="microplans_list_plans",
    description=(
        "List a microplans program's plans and study/bundle groups. For each "
        "group, includes the per-plan arm assignment (arm_for). Read-only. "
        "Works for labs-only synthetic programs (negative program_id = "
        "-opportunity_id)."
    ),
    input_schema={
        "type": "object",
        "properties": {"program_id": {"type": "integer"}},
        "required": ["program_id"],
        "additionalProperties": False,
    },
)
def microplans_list_plans(user, *, program_id):
    _require_program_access(user, program_id)
    da = _data_access(user, program_id)
    try:
        plans = [
            {
                "id": p.id,
                "name": p.name,
                "region": p.region,
                "phase": p.phase,
                "status": p.status,
                "n_work_areas": len(p.work_areas),
                # Batch provenance — groups plans created together by one bulk run so a
                # parameter-tuning batch is identifiable in the list.
                "run_id": (p.data.get("run_meta") or {}).get("run_id"),
                # Workspace programs only (labs.workspaces): the Connect org slug of
                # the team the plan belongs to; "" = Program Managers only.
                **({"team": p.data.get("team") or ""} if da.workspace is not None else {}),
            }
            for p in da.list_plans()
        ]
        groups = [
            {
                "group_id": g.id,
                "name": g.name,
                "kind": g.kind,
                "plan_ids": g.plan_ids,
                "arm_for": {str(pid): g.arm_for(pid) for pid in g.plan_ids},
                **({"team": g.data.get("team") or ""} if da.workspace is not None else {}),
            }
            for g in da.list_groups()
        ]
        return {"program_id": int(program_id), "plans": plans, "groups": groups}
    finally:
        da.close()


@register(
    name="microplans_plan_work_areas",
    description=(
        "Return a plan's work areas in a compact form: per work area the "
        "centroid (lon/lat), sample_type (primary|alternate), cluster, "
        "order_in_cluster, stratum, arm, and for coverage plans building_count, "
        "expected_visit_count, work_area_group, worker and status. Also the plan's "
        "lifecycle `status` and `partner_review`: the comments and answers its partner gave "
        "through a review link (microplans_review_link_issue). Read-only. Use to "
        "ground synthetic data on the real footprints or to size a campaign."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "program_id": {"type": "integer"},
            "plan_id": {"type": "integer"},
        },
        "required": ["program_id", "plan_id"],
        "additionalProperties": False,
    },
)
def microplans_plan_work_areas(user, *, program_id, plan_id):
    from connect_labs.microplans.partner_review import review_state

    _require_program_access(user, program_id)
    da = _data_access(user, program_id)
    try:
        p = da.get_plan(int(plan_id))
        if p is None:
            raise MCPToolError("NOT_FOUND", f"plan {plan_id} is not in program {program_id}")
        was = []
        for w in p.work_areas:
            c = w.get("centroid") or [None, None]
            props = w.get("properties") or {}
            was.append(
                {
                    "wa_id": w.get("id"),
                    "lon": c[0],
                    "lat": c[1],
                    "sample_type": props.get("sample_type"),
                    "cluster": props.get("cluster"),
                    "order_in_cluster": props.get("order_in_cluster"),
                    "stratum": props.get("stratum"),
                    "arm": w.get("arm"),
                    # Coverage plans: what a campaign is sized and assigned on.
                    "building_count": w.get("building_count"),
                    "expected_visit_count": w.get("expected_visit_count"),
                    "work_area_group": w.get("work_area_group") or "",
                    "worker": w.get("opportunity_access"),
                    "status": w.get("status"),
                }
            )
        return {
            "program_id": int(program_id),
            "plan_id": int(plan_id),
            "name": p.name,
            "phase": p.phase,
            "status": p.status,
            "revision": int(p.data.get("revision", 0)),
            "partner_review": review_state(program_id, p),
            "n": len(was),
            "work_areas": was,
            # The arm-tagged study wards + the selected-PSU hulls, so a consumer (the
            # verified-monitoring generator) can draw the DESIGNED plan via PlanLayers.
            "input_areas": p.data.get("input_areas") or [],
            "psu_hulls": p.data.get("psu_hulls") or {"type": "FeatureCollection", "features": []},
            # Coverage capture: the exact params that produced this plan + the frame
            # metrics the review UI shows (fetched/after_filters/retained_buildings/
            # per-ward breakdown, …) + batch provenance — so a tuning run is inspectable
            # and reproducible without re-fetching footprints. Empty for sampling plans.
            "coverage_config": p.data.get("coverage_config"),
            "coverage_stats": p.data.get("coverage_stats"),
            "run_meta": p.data.get("run_meta"),
        }
    finally:
        da.close()


@register(
    name="microplans_delete_plan",
    description=(
        "Hard-delete one plan from a microplans program. Program-scoped: refuses if "
        "the plan is not in this program (never deletes by raw id). In a workspace "
        "program only a Program Manager may delete (others archive). Use to wipe "
        "sample/residue plans; for normal lifecycle prefer microplans_transition_plan "
        "to 'archived'. Works for labs-only synthetic programs (program_id >= the "
        "labs-only floor = the backing opp id)."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "program_id": {"type": "integer"},
            "plan_id": {"type": "integer"},
        },
        "required": ["program_id", "plan_id"],
        "additionalProperties": False,
    },
    is_write=True,
)
def microplans_delete_plan(user, *, program_id, plan_id):
    from connect_labs.microplans.core.data_access import RecordNotInProgramError, WorkspaceDeleteForbidden

    _require_program_access(user, program_id)
    da = _data_access(user, program_id)
    try:
        try:
            da.delete_plan(int(plan_id))
        except WorkspaceDeleteForbidden as e:
            raise MCPToolError("PERMISSION_DENIED", str(e))
        except RecordNotInProgramError as e:
            raise MCPToolError("NOT_FOUND", str(e))
        return {"program_id": int(program_id), "plan_id": int(plan_id), "deleted": True}
    finally:
        da.close()


@register(
    name="microplans_delete_group",
    description=(
        "Hard-delete one study/bundle group from a microplans program (the group "
        "container only — member plans are NOT deleted; delete those separately with "
        "microplans_delete_plan). Program-scoped: refuses if the group is not in this "
        "program. Use to wipe residue study groups. Works for labs-only synthetic "
        "programs (program_id >= the labs-only floor = the backing opp id)."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "program_id": {"type": "integer"},
            "group_id": {"type": "integer"},
        },
        "required": ["program_id", "group_id"],
        "additionalProperties": False,
    },
    is_write=True,
)
def microplans_delete_group(user, *, program_id, group_id):
    from connect_labs.microplans.core.data_access import RecordNotInProgramError, WorkspaceDeleteForbidden

    _require_program_access(user, program_id)
    da = _data_access(user, program_id)
    try:
        try:
            da.delete_group(int(group_id))
        except WorkspaceDeleteForbidden as e:
            raise MCPToolError("PERMISSION_DENIED", str(e))
        except RecordNotInProgramError as e:
            raise MCPToolError("NOT_FOUND", str(e))
        return {"program_id": int(program_id), "group_id": int(group_id), "deleted": True}
    finally:
        da.close()


@register(
    name="microplans_transition_plan",
    description=(
        "Advance a plan's lifecycle status: draft -> in_review -> approved -> "
        "deployed, or -> archived. Deploying requires opportunity_id (the live "
        "Connect opp the plan binds to). Illegal transitions are rejected. The "
        "acting user is recorded in the plan's status_log. Works for labs-only "
        "synthetic programs (program_id >= the labs-only floor = the backing opp id)."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "program_id": {"type": "integer"},
            "plan_id": {"type": "integer"},
            "to": {"type": "string", "enum": list(_PLAN_STATUSES)},
            "opportunity_id": {
                "type": ["integer", "null"],
                "description": "Required only when to='deployed'.",
            },
        },
        "required": ["program_id", "plan_id", "to"],
        "additionalProperties": False,
    },
    is_write=True,
)
def microplans_transition_plan(user, *, program_id, plan_id, to, opportunity_id=None):
    from connect_labs.microplans.core.data_access import RecordNotInProgramError, StalePlanError

    if to not in _PLAN_STATUSES:
        raise MCPToolError("INVALID_SCHEMA", f"unknown status {to!r}; expected one of {', '.join(_PLAN_STATUSES)}")
    _require_program_access(user, program_id)
    da = _data_access(user, program_id)
    try:
        actor = user.get_username() if hasattr(user, "get_username") else str(user)
        try:
            plan = da.transition_plan(int(plan_id), to, actor, opportunity_id=opportunity_id)
        except RecordNotInProgramError as e:
            raise MCPToolError("NOT_FOUND", str(e))
        except StalePlanError as e:
            raise MCPToolError("CONFLICT", f"stale plan: {e}")
        except ValueError as e:
            raise MCPToolError("INVALID_SCHEMA", str(e))
        return {
            "program_id": int(program_id),
            "plan_id": plan.id,
            "plan_status": plan.status,
            "opportunity_id": plan.data.get("opportunity_id"),
        }
    finally:
        da.close()


_GROUPING_STRATEGIES = ("bfs_adjacency", "barrier_aware", "bbox", "balanced")


@register(
    name="microplans_group_and_assign",
    description=(
        "Group a coverage plan's work areas into worker territories and/or assign those "
        "groups to workers -- the two planning passes the plan editor runs, headless. "
        "grouping (GroupingConfig, see microplans_coverage_param_schema: strategy, "
        "target_buildings, ...) re-buckets every active work area into work_area_group; "
        "strategy balanced with n_groups = the number of workers makes exactly that many "
        "groups with near-equal expected visits; "
        "assignment (AssignmentConfig: strategy minimax_spread|round_robin|manual, workers "
        "= worker ids) sets each group's worker. Give either or both (grouping runs first). "
        "Each changed work area gets an audit entry. Works for labs-only synthetic programs."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "program_id": {"type": "integer"},
            "plan_id": {"type": "integer"},
            "grouping": {"type": ["object", "null"], "additionalProperties": True},
            "assignment": {"type": ["object", "null"], "additionalProperties": True},
        },
        "required": ["program_id", "plan_id"],
        "additionalProperties": False,
    },
    is_write=True,
)
def microplans_group_and_assign(user, *, program_id, plan_id, grouping=None, assignment=None):
    from collections import Counter

    from connect_labs.microplans.core.data_access import RecordNotInProgramError, StalePlanError

    if not grouping and not assignment:
        raise MCPToolError("INVALID_SCHEMA", "give `grouping`, `assignment`, or both")
    if grouping and grouping.get("strategy", "bfs_adjacency") not in _GROUPING_STRATEGIES:
        raise MCPToolError("INVALID_SCHEMA", f"grouping.strategy must be one of {', '.join(_GROUPING_STRATEGIES)}")
    _require_program_access(user, program_id)
    da = _data_access(user, program_id)
    try:
        actor = user.get_username() if hasattr(user, "get_username") else str(user)
        if da.workspace is not None:
            # Workspace programs plan in Simple Microplan, with team roles this tool does not model.
            raise MCPToolError(
                "PERMISSION_DENIED", "workspace programs are planned in Simple Microplan, not by this tool"
            )
        plan = da.get_plan(int(plan_id))
        if plan is None:
            raise MCPToolError("NOT_FOUND", f"plan {plan_id} is not in program {program_id}")
        if plan.mode != "coverage":
            raise MCPToolError("INVALID_SCHEMA", "grouping and assignment apply to coverage plans")
        try:
            if grouping:
                plan = da.regroup_plan(int(plan_id), dict(grouping), actor)
            if assignment:
                plan = da.reassign_plan(int(plan_id), dict(assignment), actor)
        except RecordNotInProgramError as e:
            raise MCPToolError("NOT_FOUND", str(e))
        except StalePlanError as e:
            raise MCPToolError("CONFLICT", f"stale plan: {e}")
        except ValueError as e:
            raise MCPToolError("INVALID_SCHEMA", str(e))
        active = [w for w in plan.work_areas if w.get("status") != "EXCLUDED"]
        groups = Counter(w.get("work_area_group") or "" for w in active)
        per_worker: dict[str, dict] = {}
        for w in active:
            key = w.get("opportunity_access") or ""
            if not key:
                continue
            row = per_worker.setdefault(key, {"work_areas": 0, "buildings": 0, "expected_visits": 0, "groups": set()})
            row["work_areas"] += 1
            row["buildings"] += int(w.get("building_count") or 0)
            row["expected_visits"] += int(w.get("expected_visit_count") or 0)
            row["groups"].add(w.get("work_area_group") or "")
        return {
            "program_id": int(program_id),
            "plan_id": plan.id,
            "work_areas": len(active),
            "groups": len([g for g in groups if g]),
            "ungrouped_work_areas": groups.get("", 0),
            "workers": {
                k: {**{kk: vv for kk, vv in v.items() if kk != "groups"}, "groups": len(v["groups"])}
                for k, v in sorted(per_worker.items())
            },
            "unassigned_work_areas": sum(1 for w in active if not w.get("opportunity_access")),
        }
    finally:
        da.close()
