"""MCP tools for a follow-up survey study (microplans mode ``followup``).

``microplans_followup_create`` creates (or regenerates) a two-arm follow-up plan from ward
AdminBoundary ids and a source opportunity, and queues the generator on the Celery worker
(``microplans.tasks.generate_followup_task``): it reads the opportunity's visits as the caller,
draws the four groups and writes one blinded work area per household. Poll
``microplans_followup_status`` for the result: the plan id and the per-group counts. The key
itself is never returned here; the plan page serves it as a download to whoever can open the plan.
"""

from __future__ import annotations

from ..tool_registry import MCPToolError, register
from .microplans import _data_access, _require_program_access
from .microplans_create import _access_token_for, _restricted_call


def _ward_areas(boundary_ids, arm: str) -> list[dict]:
    import json

    from connect_labs.labs.admin_boundaries.models import AdminBoundary

    out = []
    for bid in boundary_ids or []:
        boundary = AdminBoundary.objects.filter(boundary_id=str(bid).strip()).first()
        if boundary is None or boundary.geometry is None:
            raise MCPToolError("NOT_FOUND", f"No admin boundary {bid!r}")
        area = {
            "kind": "admin_boundary",
            "boundary_id": boundary.boundary_id,
            "name": boundary.name,
            "arm": arm,
            "geometry": json.loads(boundary.geometry.geojson),
        }
        if boundary.population is not None:
            area["population"] = int(boundary.population)
        out.append(area)
    return out


def _require_source_access(user, opportunity_id: int) -> None:
    """The caller must be able to read the source opportunity. A labs-only one is checked here;
    a real one is enforced by Connect when the worker reads its visits with the caller's token."""
    from connect_labs.labs.synthetic.local_records_backend import is_labs_only_opportunity_id

    if is_labs_only_opportunity_id(int(opportunity_id)):
        from .synthetic import _require_opportunity_access

        _require_opportunity_access(user, int(opportunity_id))


@register(
    name="microplans_followup_create",
    description=(
        "Create (or, with plan_id, regenerate) a blinded follow-up survey study: microplans mode "
        "'followup'. Give the source opportunity (its visits are read as you), the intervention "
        "ward(s) the programme worked in and a bordering comparison ward(s), as AdminBoundary ids. "
        "The worker keeps the screenings whose GPS lies inside the intervention ward, surveys every "
        "treated child (census up to config.treated_census_max, default 500), samples "
        "config.not_treated_n (default 200) screened-not-treated children across workers, and draws "
        "rooftop samples in both wards. Every household becomes one work area with a neutral id "
        "(HH-0001) and only its point; group, arm, weight and source stay in the key on the plan. "
        "Returns {task_id, plan_id}; poll microplans_followup_status."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "program_id": {"type": "integer"},
            "opportunity_id": {"type": "integer", "description": "The opportunity whose visits the study follows up."},
            "intervention_boundary_ids": {"type": "array", "items": {"type": "string"}},
            "comparison_boundary_ids": {"type": "array", "items": {"type": "string"}},
            "name": {"type": "string", "description": "Plan name (new plans)."},
            "plan_id": {
                "type": ["integer", "null"],
                "description": "Regenerate this existing follow-up plan instead of creating one. "
                "Ward ids may then be omitted to keep its wards.",
            },
            "referred_path": {
                "type": "string",
                "default": "form.anthropometric_appetite.muac_measurement.muac_qualifies",
                "description": "Dot path in the visit form to the screening outcome; 'yes' = referred.",
            },
            "config": {
                "type": "object",
                "description": "treated_census_max (500), treated_n (300), not_treated_n (200), seed.",
                "additionalProperties": True,
            },
            "frame_config": {
                "type": "object",
                "description": "Rooftop sampler knobs for the area groups (target_clusters, primary_per_psu, "
                "alternates_per_psu, sources, min_confidence, …); defaults are the sampling defaults.",
                "additionalProperties": True,
            },
        },
        "required": ["program_id", "opportunity_id"],
        "additionalProperties": False,
    },
    is_write=True,
)
def microplans_followup_create(
    user,
    *,
    program_id,
    opportunity_id,
    intervention_boundary_ids=None,
    comparison_boundary_ids=None,
    name="",
    plan_id=None,
    referred_path="",
    config=None,
    frame_config=None,
):
    from connect_labs.microplans.followup import study
    from connect_labs.microplans.models import TaskOwner
    from connect_labs.microplans.tasks import generate_followup_task

    _require_program_access(user, program_id)
    _require_source_access(user, opportunity_id)
    areas = _ward_areas(intervention_boundary_ids, "intervention") + _ward_areas(comparison_boundary_ids, "comparison")
    if plan_id is None and not (intervention_boundary_ids and comparison_boundary_ids):
        raise MCPToolError("INVALID_SCHEMA", "A new study needs intervention_boundary_ids and comparison_boundary_ids")

    block = study.followup_record(
        opportunity_id=opportunity_id,
        referred_path=study.parse_path(referred_path),
        config=study.config_from_payload(config or {}),
        generated=None,
    )
    if frame_config:
        block["frame_config"] = dict(frame_config)

    da = _data_access(user, program_id)
    try:
        if plan_id is None:
            # Arm-neutral defaults: the name and region reach the solicitation, so they list
            # every ward alphabetically and never single out the intervention one.
            wards = ", ".join(sorted({a["name"] for a in areas}))
            title = name or f"Follow-up survey: {wards}"
            plan = da.create_plan(
                region=wards[:255],
                name=title[:255],
                mode="followup",
                pins={"type": "FeatureCollection", "features": []},
                hulls={"type": "FeatureCollection", "features": []},
                input_areas=areas,
                lga=wards[:255],
                followup=block,
            )
            plan_id = plan.id
        else:
            if da.get_plan(int(plan_id)) is None:
                raise MCPToolError("NOT_FOUND", f"plan {plan_id} is not in program {program_id}")
            da.set_followup_inputs(int(plan_id), followup=block, input_areas=areas or None)
    finally:
        da.close()

    access_token = _access_token_for(user, int(program_id))
    task = generate_followup_task.delay(
        int(program_id), int(plan_id), access_token, getattr(user, "pk", None), frame_config
    )
    TaskOwner.record(task.id, user, restricted=_restricted_call())
    return {
        "program_id": int(program_id),
        "plan_id": int(plan_id),
        "task_id": task.id,
        "poll_with": "microplans_followup_status",
    }


@register(
    name="microplans_followup_status",
    description=(
        "Poll a microplans_followup_create task. Only the account that started it can read it. "
        "Returns state (queued|running|completed|failed); when completed, the plan id, household "
        "count and per-group counts (treated, screened_not_treated, intervention_area, "
        "comparison_area), the screening frame (screened in the ward, referred, dropped) and the "
        "plan's review URL. The key and the firm's list are downloads on the plan page."
    ),
    input_schema={
        "type": "object",
        "properties": {"task_id": {"type": "string"}},
        "required": ["task_id"],
        "additionalProperties": False,
    },
)
def microplans_followup_status(user, *, task_id):
    from celery.result import AsyncResult

    from connect_labs.microplans.models import TaskOwner

    if not TaskOwner.owned_by(task_id, user, restricted=_restricted_call()):
        raise MCPToolError("NOT_FOUND", f"No follow-up task {task_id!r} started by your account.")
    result = AsyncResult(str(task_id))
    state = result.state
    if state == "PENDING":
        return {"state": "queued"}
    if state in ("RECEIVED", "STARTED", "PROGRESS"):
        info = result.info if isinstance(result.info, dict) else {}
        return {"state": "running", "message": info.get("message", "")}
    if state == "FAILURE":
        return {"state": "failed", "detail": "The follow-up study failed. Check server logs."}
    payload = result.result if isinstance(result.result, dict) else {}
    if payload.get("status") != "ok":
        return {"state": "failed", "detail": payload.get("detail", "The follow-up study failed.")}
    followup = payload.get("followup") or {}
    return {
        "state": "completed",
        "plan_id": payload.get("plan_id"),
        "households": len(payload.get("work_areas") or []),
        "summary": followup.get("summary"),
        "opportunity_id": followup.get("opportunity_id"),
        "urls": payload.get("urls") or {},
    }


def _followup_plan(user, program_id, plan_id):
    """The plan, loaded as the caller (program access checked), and its data access."""
    _require_program_access(user, program_id)
    da = _data_access(user, program_id)
    plan = da.get_plan(int(plan_id))
    if plan is None:
        raise MCPToolError("NOT_FOUND", f"plan {plan_id} is not in program {program_id}, or you cannot open it")
    return plan


@register(
    name="microplans_followup_simulate_visits",
    description=(
        "Simulate the awarded survey firm's fieldwork on a follow-up study, on a labs-only SYNTHETIC "
        "programme only. Needs a call made from the plan (create_solicitation source_plan_id) with an "
        "awarded response: the visits are recorded as that firm's. One visit per household id on the "
        "firm's list (id, lat, lon) for `completion` of them, spread over `days`, with plausible synthetic "
        "answers on screening, referral, RUTF, recovery and satisfaction. Re-running replaces the earlier "
        "simulated visits. Returns the firm's own progress (visited ids), never groups: read the split by "
        "group with microplans_followup_monitor."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "program_id": {"type": "integer"},
            "plan_id": {"type": "integer"},
            "completion": {"type": "number", "default": 0.92, "minimum": 0, "maximum": 1},
            "days": {"type": "integer", "default": 12, "minimum": 1, "maximum": 120},
            "seed": {"type": "integer", "default": 1},
        },
        "required": ["program_id", "plan_id"],
        "additionalProperties": False,
    },
    is_write=True,
)
def microplans_followup_simulate_visits(user, *, program_id, plan_id, completion=0.92, days=12, seed=1):
    from connect_labs.labs.synthetic.local_records_backend import is_labs_only_program_id
    from connect_labs.microplans.followup import service, survey
    from connect_labs.microplans.models import FollowupVisit

    # A labs-only programme: one whose synthetic opportunity is filed under it (10243 under
    # 10242), or one whose id is its own opportunity's. The opportunity-id check alone misses
    # the first kind, which is how a synthetic clone is filed.
    if not is_labs_only_program_id(int(program_id)):
        raise MCPToolError(
            "FAILED_PRECONDITION",
            "Simulated fieldwork is only for a labs-only synthetic programme; a real study gets real visits.",
        )
    plan = _followup_plan(user, program_id, plan_id)
    try:
        block = service.generated_block(plan)
    except service.FollowupFieldworkError as e:
        raise MCPToolError("FAILED_PRECONDITION", str(e))
    award = service.awarded_firm(plan.id)
    if award is None:
        raise MCPToolError(
            "FAILED_PRECONDITION",
            "No awarded response on a call made from this plan. Create the call with source_plan_id, then award one.",
        )
    _, response = award
    firm = service.firm_slug(response)
    visits = survey.simulate_visits(
        block["key"], seed=int(seed), completion=float(completion), days=max(1, min(120, int(days)))
    )
    FollowupVisit.objects.filter(plan_id=plan.id, synthetic=True).delete()
    result = service.record_visits(program_id=int(program_id), plan=plan, firm=firm, visits=visits, synthetic=True)
    progress = service.firm_view(plan)
    return {
        "plan_id": plan.id,
        "firm": firm,
        "recorded": result["recorded"],
        "refused": result["refused"][:20],
        "firm_progress": {"total": progress["total"], "visited": progress["visited"]},
    }


@register(
    name="microplans_followup_monitor",
    description=(
        "A follow-up study's monitoring, by group: the firm's visits joined to the study's key (labs-side; "
        "only someone who can open the plan). Per group (treated, screened_not_treated, intervention_area, "
        "comparison_area): households assigned and visited, completion, and the headline answers as "
        "design-weighted shares (interviewed, screened, told to seek treatment, received RUTF, recovered) "
        "plus mean satisfaction. Also the awarded firm. The page is /microplans/program/<program_id>/plan/"
        "<plan_id>/followup/monitor/."
    ),
    input_schema={
        "type": "object",
        "properties": {"program_id": {"type": "integer"}, "plan_id": {"type": "integer"}},
        "required": ["program_id", "plan_id"],
        "additionalProperties": False,
    },
)
def microplans_followup_monitor(user, *, program_id, plan_id):
    from django.urls import reverse

    from connect_labs.microplans.followup import service

    plan = _followup_plan(user, program_id, plan_id)
    try:
        result = service.owner_monitor(plan)
    except service.FollowupFieldworkError as e:
        raise MCPToolError("FAILED_PRECONDITION", str(e))
    result["url"] = reverse("microplans:program_followup_monitor", args=[int(program_id), plan.id])
    return result
