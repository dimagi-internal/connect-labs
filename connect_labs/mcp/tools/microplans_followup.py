"""MCP tools for a follow-up survey study (microplans mode ``followup``).

``microplans_followup_create`` creates (or regenerates) a two-arm follow-up plan from ward
AdminBoundary ids and a source opportunity, and queues the generator on the Celery worker
(``microplans.tasks.generate_followup_task``): it reads the opportunity's visits as the caller,
draws the four groups and writes one blinded work area per household. Poll
``microplans_followup_status`` for the result: the plan id and the per-group counts. The key
itself is never returned here; the plan page serves it as a download to whoever can open the plan.
"""

from __future__ import annotations

from ..connect_token import require_connect_token
from ..tool_registry import MCPToolError, register
from .microplans import _data_access, _require_program_access
from .microplans_create import _access_token_for, _restricted_call


def _ward_areas(boundary_ids, arm: str) -> list[dict]:
    import json

    from connect_labs.labs.admin_boundaries.models import AdminBoundary

    out = []
    for bid in boundary_ids or []:
        boundary = AdminBoundary.lookup_one(str(bid).strip())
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
            "recurring": {
                "type": ["object", "null"],
                "description": "Run the study as continuous monitoring: a quarterly frame split into monthly "
                "batches. Nothing is issued by the draw: plan the whole quarter, then unlock a batch at a time "
                "(microplans_followup_action confirm_plan, unlock_batch). plan_first: false issues batch 1 at "
                "once instead (microplans_followup_issue_batch issues the next). Other keys "
                "(defaults): batches (3), treated_n (105), not_treated_n (60), target_clusters (32) and "
                "primary_per_psu (8) per ward, exclude_quarters (2), backcheck_share (0.20), enumerators (6) and "
                "backcheckers (2) the work plan deals households to, cadence ('month'; 'week' for a short first "
                "test whose batches are weekly). Pass {} for the defaults.",
                "additionalProperties": False,
                "properties": {
                    "batches": {"type": "integer"},
                    "treated_n": {"type": "integer"},
                    "not_treated_n": {"type": "integer"},
                    "target_clusters": {"type": "integer"},
                    "primary_per_psu": {"type": "integer"},
                    "exclude_quarters": {"type": "integer"},
                    "backcheck_share": {"type": "number"},
                    "enumerators": {"type": "integer"},
                    "backcheckers": {"type": "integer"},
                    "cadence": {"type": "string", "enum": ["month", "week"]},
                },
            },
            "from_plan_id": {
                "type": ["integer", "null"],
                "description": "Copy the wards (and, unless given, the source opportunity and outcome path) "
                "from this follow-up plan in the same program. Ward ids may then be omitted.",
            },
            "survey_opportunity_id": {
                "type": ["integer", "null"],
                "description": "The real Connect opportunity the survey firm submits to (monitor reads it).",
            },
            "backcheck_opportunity_id": {
                "type": ["integer", "null"],
                "description": "The real Connect opportunity the back-check team submits to.",
            },
            "simulated_dates": {
                "type": ["object", "null"],
                "description": (
                    "Labs-only synthetic programmes, recurring studies: date a simulation. drawn_at = when "
                    "the quarter is drawn, first_batch_issued_at = when batch 1 is issued (YYYY-MM-DD or ISO). "
                    "hold_first_batch: true leaves batch 1 unissued, so the whole study is planned first and then "
                    "unlocked a batch at a time (microplans_followup_action confirm_plan, unlock_batch)."
                ),
                "properties": {
                    "drawn_at": {"type": "string"},
                    "first_batch_issued_at": {"type": "string"},
                    "hold_first_batch": {"type": "boolean"},
                },
                "additionalProperties": False,
            },
        },
        "required": ["program_id"],
        "additionalProperties": False,
    },
    is_write=True,
)
def microplans_followup_create(
    user,
    *,
    program_id,
    intervention_boundary_ids=None,
    comparison_boundary_ids=None,
    name="",
    plan_id=None,
    referred_path="",
    config=None,
    frame_config=None,
    recurring=None,
    from_plan_id=None,
    survey_opportunity_id=None,
    backcheck_opportunity_id=None,
    opportunity_id=None,
    simulated_dates=None,
):
    from connect_labs.microplans.followup import recurring as rec
    from connect_labs.microplans.followup import study
    from connect_labs.microplans.models import TaskOwner
    from connect_labs.microplans.tasks import generate_followup_task

    _require_program_access(user, program_id)
    areas = _ward_areas(intervention_boundary_ids, "intervention") + _ward_areas(comparison_boundary_ids, "comparison")
    if from_plan_id is not None:
        source = _followup_plan(user, program_id, from_plan_id)
        source_block = (source.data or {}).get("followup") or {}
        if not areas:
            areas = [dict(a) for a in (source.data or {}).get("input_areas") or []]
        opportunity_id = opportunity_id or source_block.get("opportunity_id")
        referred_path = referred_path or source_block.get("referred_path") or ""
        if config is None and source_block.get("config"):
            config = {"seed": source_block["config"].get("seed")}
    if not opportunity_id:
        raise MCPToolError(
            "INVALID_SCHEMA", "Give opportunity_id (or from_plan_id): the programme the study follows up."
        )
    _require_source_access(user, opportunity_id)
    if plan_id is None and not (
        any(a.get("arm") == "intervention" for a in areas) and any(a.get("arm") == "comparison" for a in areas)
    ):
        raise MCPToolError(
            "INVALID_SCHEMA",
            "A new study needs intervention_boundary_ids and comparison_boundary_ids (or from_plan_id)",
        )

    block = study.followup_record(
        opportunity_id=opportunity_id,
        referred_path=study.parse_path(referred_path),
        config=study.config_from_payload(config or {}),
        generated=None,
    )
    if frame_config:
        block["frame_config"] = dict(frame_config)
    if recurring is not None:
        # Planned whole, then unlocked a batch at a time, unless the first batch's issue is dated here.
        plan_first = not (simulated_dates or {}).get("first_batch_issued_at")
        block["recurring"] = {
            "config": rec.recurring_config({"plan_first": plan_first, **recurring}),
            "draw_quarter": 1,
        }
        if simulated_dates:
            dates = {
                k: _simulated_at(program_id, simulated_dates.get(k), name=f"simulated_dates.{k}")
                for k in ("drawn_at", "first_batch_issued_at")
            }
            block["recurring"]["simulated_dates"] = {k: v.isoformat() for k, v in dates.items() if v}
            if simulated_dates.get("hold_first_batch"):
                from connect_labs.labs.synthetic.local_records_backend import is_labs_only_program_id

                if not is_labs_only_program_id(int(program_id)):
                    raise MCPToolError(
                        "FAILED_PRECONDITION", "hold_first_batch is for a labs-only synthetic programme only."
                    )
                if simulated_dates.get("first_batch_issued_at"):
                    raise MCPToolError("INVALID_SCHEMA", "Give first_batch_issued_at or hold_first_batch, not both.")
                block["recurring"]["simulated_dates"]["hold_first_batch"] = True
    elif simulated_dates:
        raise MCPToolError("INVALID_SCHEMA", "simulated_dates is for a recurring study (give `recurring`).")
    if survey_opportunity_id or backcheck_opportunity_id:
        block["connect"] = {
            "survey_opportunity_id": int(survey_opportunity_id) if survey_opportunity_id else None,
            "backcheck_opportunity_id": int(backcheck_opportunity_id) if backcheck_opportunity_id else None,
        }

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
        "Simulate fieldwork on a follow-up study, on a labs-only SYNTHETIC programme only. A one-off study "
        "needs a call made from the plan (create_solicitation source_plan_id) with an awarded response: the "
        "visits are recorded as that firm's. One visit per household id on the firm's list (id, lat, lon) for "
        "`completion` of them, spread over the last `days`, with plausible synthetic answers. On a RECURRING "
        "study only the issued batches are visited, each visit carries a simulated enumerator, and the drawn "
        "back checks get simulated back-check visits (one enumerator's answers often disagree). A synthetic "
        "call made from the plan is dated before the fieldwork (published three weeks before, responses and "
        "award before it starts). Re-running replaces the earlier simulated visits. Returns the firm's own "
        "progress (visited ids), never groups: read the split with microplans_followup_monitor. "
        "`start_date` (YYYY-MM-DD) dates a simulation: visits spread over `days` FROM that date instead of "
        "over the last `days`, and each back check is visited one to three days after its own draw. "
        "`until` (YYYY-MM-DD = end of that day, or ISO) keeps only the visits made by then, so a "
        "simulation can step time forward: call again with a later `until` (same seed, start_date and "
        "days) and the earlier visits are the same, with the later ones added. A recurring study whose "
        "batches have work plans (microplans_followup_assign) is walked AS PLANNED instead: each "
        "enumerator visits their day's households in route order from 07:30, about one in twelve slips a "
        "day, and each visit records when the interview started and ended; back checks with a plan are "
        "visited by their assigned back-checker. Every household has one true story, so a back check or a "
        "redone interview disagrees because of what happened in the field. `events` adds a rain day (`date`), "
        "somebody ill (`enumerator`, `from`, `to`), a phone that syncs late (`from`, `to`, `synced`) and who "
        "cuts corners (`enumerator`, optional `from`); without `events` sim-enumerator-4 does. Pass the same "
        "`events` every time, adding later ones."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "program_id": {"type": "integer"},
            "plan_id": {"type": "integer"},
            "completion": {"type": "number", "default": 0.92, "minimum": 0, "maximum": 1},
            "days": {"type": "integer", "default": 12, "minimum": 1, "maximum": 120},
            "seed": {"type": "integer", "default": 1},
            "start_date": {"type": ["string", "null"], "description": "First day of simulated fieldwork"},
            "until": {"type": ["string", "null"], "description": "Keep only visits made by then"},
            "events": {
                "type": ["array", "null"],
                "description": "Ordinary troubles of fieldwork, for a study walked as planned",
                "items": {
                    "type": "object",
                    "properties": {
                        "type": {"type": "string", "enum": ["rain", "sick", "late_sync", "corner_cutter"]},
                        "enumerator": {"type": "string"},
                        "date": {"type": "string", "description": "rain: the day nobody works"},
                        "from": {"type": "string"},
                        "to": {"type": "string"},
                        "synced": {"type": "string", "description": "late_sync: when the phone's visits arrive"},
                    },
                    "required": ["type"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["program_id", "plan_id"],
        "additionalProperties": False,
    },
    is_write=True,
)
def microplans_followup_simulate_visits(
    user, *, program_id, plan_id, completion=0.92, days=12, seed=1, start_date=None, until=None, events=None
):
    from datetime import datetime, timedelta, timezone

    from connect_labs.labs.synthetic.local_records_backend import is_labs_only_program_id
    from connect_labs.microplans.followup import recurring as rec
    from connect_labs.microplans.followup import service, simulate, survey, team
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
    recurring = service.is_recurring(block)
    award = service.awarded_firm(plan.id)
    if award is None and not recurring:
        raise MCPToolError(
            "FAILED_PRECONDITION",
            "No awarded response on a call made from this plan. Create the call with source_plan_id, then award one.",
        )
    firm = service.firm_slug(award[1]) if award else "simulated-firm"
    days = max(1, min(120, int(days)))
    dated_sim = start_date not in (None, "")
    if dated_sim:
        try:
            start = service.parse_as_of(start_date).replace(hour=0, minute=0, second=0, microsecond=0)
        except service.FollowupFieldworkError as e:
            raise MCPToolError("INVALID_SCHEMA", str(e))
    else:
        start = datetime.now(timezone.utc) - timedelta(days=days)
    cutoff = None
    if until not in (None, ""):
        if not dated_sim:
            raise MCPToolError("INVALID_SCHEMA", "`until` steps a dated simulation; give `start_date` too.")
        try:
            cutoff = service.parse_as_of(until)
        except service.FollowupFieldworkError as e:
            raise MCPToolError("INVALID_SCHEMA", str(e))
    rows = service.issued_key_rows(block)
    planned = recurring and bool(service.assignments(block))
    if planned:
        # Batches with a work plan are walked as planned, day by day; any without one are not visited.
        try:
            visits = simulate.survey_visits(
                rows,
                service.batches(block),
                service.assignments(block),
                seed=int(seed),
                completion=float(completion),
                events=events,
                redo_rows=team.redo_rows(block),
                redo_plan=team.redo_entry(block),
                stopped=team.off(block),
            )
        except (ValueError, KeyError) as e:
            raise MCPToolError("INVALID_SCHEMA", f"events: {e}")
        made = visits
        visits = simulate.arrived(visits, cutoff)
    elif recurring:
        visits = rec.simulate_survey_visits(rows, seed=int(seed), completion=float(completion), days=days, start=start)
    else:
        visits = survey.simulate_visits(rows, seed=int(seed), completion=float(completion), days=days, start=start)
    # The whole window is generated (same seed, same visits), then cut at `until`: stepping time
    # forward only ever adds visits.
    visits = service.visits_as_of(visits, cutoff)
    FollowupVisit.objects.filter(plan_id=plan.id, synthetic=True).delete()
    result = service.record_visits(program_id=int(program_id), plan=plan, firm=firm, visits=visits, synthetic=True)
    backchecks = None
    if recurring and service.backcheck_rows(block):
        by_id = rec.latest_visits(visits)
        if planned:
            bc_visits = simulate.arrived(
                simulate.backcheck_visits(
                    service.backcheck_rows(block),
                    rec.latest_visits(made),
                    rows,
                    service.backcheck_assignments(block),
                    seed=int(seed),
                    events=events,
                ),
                cutoff,
            )
        else:
            bc_visits = rec.simulate_backcheck_visits(
                service.backcheck_rows(block),
                by_id,
                seed=int(seed) + 1,
                start=datetime.now(timezone.utc) - timedelta(days=3),
                after_draw=dated_sim,
            )
        bc_visits = service.visits_as_of(bc_visits, cutoff)
        backchecks = service.record_backcheck_visits(
            program_id=int(program_id), plan=plan, firm="simulated-backcheck-team", visits=bc_visits, synthetic=True
        )
        backchecks = {"recorded": backchecks["recorded"], "refused": backchecks["refused"][:20]}
    dated = service.backdate_synthetic_call(plan.id, start)
    progress = service.firm_view(plan)
    return {
        "plan_id": plan.id,
        "firm": firm,
        "recorded": result["recorded"],
        "refused": result["refused"][:20],
        "firm_progress": {"total": progress["total"], "visited": progress["visited"]},
        "backchecks": backchecks,
        "fieldwork_start": start.isoformat(),
        "until": cutoff.isoformat() if cutoff else None,
        "call_dated_before_fieldwork": dated,
    }


def _simulated_at(program_id, at, name="at"):
    """A simulated moment for a dated simulation (ace-web's time-based simulations). Only a labs-only
    synthetic programme may date its records; a real study is stamped with the real time."""
    from connect_labs.labs.synthetic.local_records_backend import is_labs_only_program_id
    from connect_labs.microplans.followup import service

    if at in (None, ""):
        return None
    if not is_labs_only_program_id(int(program_id)):
        raise MCPToolError(
            "FAILED_PRECONDITION",
            f"`{name}` dates a simulated step; it is only for a labs-only synthetic programme.",
        )
    try:
        return service.parse_as_of(at)
    except service.FollowupFieldworkError as e:
        raise MCPToolError("INVALID_SCHEMA", str(e))


def _visits_loader(user, program_id, refresh=False):
    """Read a Connect opportunity's visits as the caller (their Connect token).

    The loader notes each opportunity's first read in ``reads`` (``_reads``): when the visits were read
    from Connect, and whether a refresh reused a copy already read in the last few minutes."""
    from datetime import timedelta

    from django.utils import timezone

    from connect_labs.labs.analysis.backends.sql.backend import FORCED_REFRESH_REUSE_MINUTES
    from connect_labs.microplans.tasks import load_opportunity_visits, opportunity_visits_read_at

    def load(opportunity_id):
        token = require_connect_token(user)
        asked = timezone.now()
        visits = load_opportunity_visits(int(opportunity_id), token, user, force_refresh=bool(refresh))
        if int(opportunity_id) not in load.reads:
            read_at = opportunity_visits_read_at(int(opportunity_id))
            reused = read_at is not None and read_at < asked
            entry = {
                "opportunity_id": int(opportunity_id),
                "read_at": read_at.isoformat() if read_at else None,
                "reused": reused,
            }
            if reused:
                entry["refresh_again_at"] = (read_at + timedelta(minutes=FORCED_REFRESH_REUSE_MINUTES)).isoformat()
            load.reads[int(opportunity_id)] = entry
        return visits

    load.reads = {}
    return load


def _reads(loader) -> dict:
    """``{"reads": [...]}`` for a result whose visits came from Connect, else nothing to add."""
    reads = list(getattr(loader, "reads", {}).values())
    return {"reads": reads} if reads else {}


_READS_DOC = (
    "`reads` says, per Connect opportunity, when its visits were read (`read_at`) and whether a kept copy was "
    "`reused`: a refresh reuses one read in the last five minutes, so a newer visit is not in it. To see newer "
    "visits, refresh once at or after `refresh_again_at`; asking sooner returns the same copy. "
)


@register(
    name="microplans_followup_monitor",
    description=(
        "A follow-up study's monitoring, by group: the visits joined to the study's key (labs-side; only "
        "someone who can open the plan). Per group (treated, screened_not_treated, intervention_area, "
        "comparison_area): households assigned and visited, completion, the headline answers as "
        "design-weighted shares and mean satisfaction. A RECURRING study reports the rolling quarter (last "
        "3 issued monthly batches) in those groups and adds `months` (per batch: assigned, visited and an "
        "LQAS flag per list group: pass / fail / too_few, with the binomial decision rule for that month's "
        "n) and `backchecks` (agreement by original enumerator, per stable question and overall, % agree, "
        "n re-visited, flagged above 10% disagreement). Visits come from the study's Connect opportunities "
        "when set (microplans_followup_set_connect), read as you; `refresh` re-reads them from Connect. "
        + _READS_DOC
        + "The page is /microplans/program/<program_id>/plan/<plan_id>/followup/monitor/. To keep the "
        "study as it stood at a moment, save a run of a `followup_monitor` workflow then (its saved "
        "runs are frozen and reopen with ?run_id=)."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "program_id": {"type": "integer"},
            "plan_id": {"type": "integer"},
            "refresh": {"type": "boolean", "default": False},
        },
        "required": ["program_id", "plan_id"],
        "additionalProperties": False,
    },
)
def microplans_followup_monitor(user, *, program_id, plan_id, refresh=False):
    from django.urls import reverse

    from connect_labs.microplans.followup import service

    plan = _followup_plan(user, program_id, plan_id)
    loader = _visits_loader(user, program_id, refresh)
    try:
        result = service.owner_monitor(plan, loader)
    except service.FollowupFieldworkError as e:
        raise MCPToolError("FAILED_PRECONDITION", str(e))
    result.update(_reads(loader))
    result["url"] = reverse("microplans:program_followup_monitor", args=[int(program_id), plan.id])
    return result


def _recurring_plan(user, program_id, plan_id):
    from connect_labs.microplans.followup import service

    plan = _followup_plan(user, program_id, plan_id)
    try:
        block = service.recurring_block(plan)
    except service.FollowupFieldworkError as e:
        raise MCPToolError("FAILED_PRECONDITION", str(e))
    return plan, block


def _download_urls(program_id, plan_id, kind, number):
    from django.urls import reverse

    organisation = (
        {
            "organisation_csv": reverse(
                "microplans:program_followup_batch_download",
                args=[int(program_id), int(plan_id), kind, int(number), "organisation"],
            )
        }
        if kind == "backcheck"
        else {}
    )
    return {
        **organisation,
        "households_csv": reverse(
            "microplans:program_followup_batch_download",
            args=[int(program_id), int(plan_id), kind, int(number), "households"],
        ),
        "work_areas_csv": reverse(
            "microplans:program_followup_batch_download",
            args=[int(program_id), int(plan_id), kind, int(number), "work_areas"],
        ),
    }


def _batch_payload(program_id, plan, block, batch, include_csv):
    from connect_labs.microplans.followup import recurring as rec
    from connect_labs.microplans.followup import service

    rows = service.batch_key_rows(block, batch)
    out = {
        "plan_id": plan.id,
        "batch": int(batch["number"]),
        "quarter": int(batch["quarter"]),
        "batch_in_quarter": int(batch["batch"]),
        "issued_at": batch.get("issued_at"),
        "households": len(rows),
        "work_area_rows": len(rows),
        "first_id": rows and min(r["id"] for r in rows) or None,
        "last_id": rows and max(r["id"] for r in rows) or None,
        "urls": _download_urls(program_id, plan.id, "batch", batch["number"]),
        # Owner-side only: never forward this to the firm.
        "owner_counts_by_group": rec.quarter_summary(rows, batch["quarter"], 0)["by_group"],
    }
    if include_csv:
        csv_text, missing = service.connect_csv(plan, rows)
        out["work_areas_csv"] = csv_text
        out["households_csv"] = service.households_csv(rec.firm_rows_for(rows))
        out["connect_ready"] = not missing
        if missing:
            out["missing"] = missing
    return out


@register(
    name="microplans_followup_batch",
    description=(
        "A recurring follow-up study's monthly batch, for the field team: the blinded households (id, lat, "
        "lon) and Connect's work-area import CSV (one work area per household, slug = the household id, a "
        "grid-cell boundary that never overlaps another work area in the opportunity; Connect accepts it on "
        "an opportunity that already has work areas). `batch` is the study-wide month number (quarter 1 = "
        "batches 1-3); default the latest issued. With include_csv (default true) the CSV text is returned "
        "inline; the same files are downloads at urls.*. owner_counts_by_group is for the study owner only."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "program_id": {"type": "integer"},
            "plan_id": {"type": "integer"},
            "batch": {"type": ["integer", "null"]},
            "include_csv": {"type": "boolean", "default": True},
        },
        "required": ["program_id", "plan_id"],
        "additionalProperties": False,
    },
)
def microplans_followup_batch(user, *, program_id, plan_id, batch=None, include_csv=True):
    from connect_labs.microplans.followup import service

    plan, block = _recurring_plan(user, program_id, plan_id)
    try:
        chosen = service.find_batch(block, batch)
    except service.FollowupFieldworkError as e:
        raise MCPToolError("NOT_FOUND", str(e))
    if not service.is_planned(block, chosen):
        raise MCPToolError(
            "FAILED_PRECONDITION",
            f"Batch {chosen['number']} is not planned or issued yet: microplans_followup_action confirm_plan.",
        )
    return _batch_payload(program_id, plan, block, chosen, include_csv)


@register(
    name="microplans_followup_issue_batch",
    description=(
        "Issue the next monthly batch of a recurring follow-up study that has no confirmed plan (with one, use "
        "microplans_followup_action unlock_batch: this refuses a planned batch). When the quarter's batches are all "
        "issued, draws the next quarter instead (a fresh frame without the list households surveyed in the "
        "last exclude_quarters quarters; ids carry on) on the worker and issues its first batch: then returns "
        "{task_id} to poll with microplans_followup_status (a study planned whole draws it with nothing issued: "
        "confirm its plan next). Otherwise returns the issued batch (as "
        "microplans_followup_batch, without CSV text). `at` (labs-only synthetic programmes only) dates the "
        "issue at a simulated moment instead of now."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "program_id": {"type": "integer"},
            "plan_id": {"type": "integer"},
            "at": {"type": ["string", "null"], "description": "Simulated moment, YYYY-MM-DD or ISO date-time"},
        },
        "required": ["program_id", "plan_id"],
        "additionalProperties": False,
    },
    is_write=True,
)
def microplans_followup_issue_batch(user, *, program_id, plan_id, at=None):
    from connect_labs.microplans.followup import service
    from connect_labs.microplans.models import TaskOwner
    from connect_labs.microplans.tasks import generate_followup_task

    when = _simulated_at(program_id, at)
    plan, block = _recurring_plan(user, program_id, plan_id)
    da = _data_access(user, program_id)
    try:
        issued = service.issue_next_batch(da, plan, at=when)
        if issued is not None:
            plan = da.get_plan(int(plan_id))
            return _batch_payload(program_id, plan, service.generated_block(plan), issued, False)
        next_quarter = 1 + max(int(q["quarter"]) for q in block["recurring"].get("quarters") or [{"quarter": 0}])
        new_block = dict(block)
        new_block["recurring"] = {**block["recurring"], "draw_quarter": next_quarter}
        da.update_followup(int(plan_id), followup=new_block)
    finally:
        da.close()
    access_token = _access_token_for(user, int(program_id))
    task = generate_followup_task.delay(int(program_id), int(plan_id), access_token, getattr(user, "pk", None), None)
    TaskOwner.record(task.id, user, restricted=_restricted_call())
    return {
        "plan_id": int(plan_id),
        "quarter": next_quarter,
        "task_id": task.id,
        "poll_with": "microplans_followup_status",
    }


@register(
    name="microplans_followup_rewind",
    description=(
        "Put a SIMULATED recurring follow-up study back to how it stood at `to`, keeping its households, so a "
        "simulation can be replayed from that step (labs-only synthetic programmes only). Batches issued after "
        "`to` are unissued; later work plans, back-check draws and the close of fieldwork are undone; simulated "
        "visits finished after it are deleted. Saved runs of the monitor workflow are frozen and stay as they "
        "are. Then step forward again with microplans_followup_action (`at`) and "
        "microplans_followup_simulate_visits. Do not regenerate the plan for this: the building data changes, "
        "so the same seed can draw different households. Refused when the study reads a Connect opportunity or "
        "has a real visit. Returns the counts before and after."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "program_id": {"type": "integer"},
            "plan_id": {"type": "integer"},
            "to": {
                "type": "string",
                "description": "Simulated moment, YYYY-MM-DD (the end of that day) or ISO date-time",
            },
        },
        "required": ["program_id", "plan_id", "to"],
        "additionalProperties": False,
    },
    is_write=True,
)
def microplans_followup_rewind(user, *, program_id, plan_id, to):
    from connect_labs.microplans.followup import service

    when = _simulated_at(program_id, to, name="to")
    if when is None:
        raise MCPToolError("INVALID_SCHEMA", "Give `to`: the simulated moment to go back to.")
    plan, _block = _recurring_plan(user, program_id, plan_id)
    da = _data_access(user, program_id)
    try:
        result = service.rewind(da, plan, when)
    except service.FollowupFieldworkError as e:
        raise MCPToolError("FAILED_PRECONDITION", str(e))
    finally:
        da.close()
    return {"plan_id": int(plan_id), **result}


def _backcheck_payload(program_id, plan, block, draw, rows, include_csv):
    from connect_labs.microplans.followup import recurring as rec
    from connect_labs.microplans.followup import service

    out = {
        "plan_id": plan.id,
        "draw": draw,
        "backchecks": len(rows),
        "work_area_rows": len(rows),
        "by_batch": {},
        "urls": _download_urls(program_id, plan.id, "backcheck", draw) if draw else {},
    }
    for r in rows:
        out["by_batch"][str(r["batch"])] = out["by_batch"].get(str(r["batch"]), 0) + 1
    if rows:
        out["organisation_list"] = service.backcheck_org_rows(rows)
    if include_csv and rows:
        csv_text, missing = service.connect_csv(plan, service.backcheck_work_rows(block, rows))
        out["work_areas_csv"] = csv_text
        out["households_csv"] = service.households_csv(rec.firm_rows_for(rows))
        out["connect_ready"] = not missing
    return out


@register(
    name="microplans_followup_draw_backchecks",
    description=(
        "Draw back checks for a recurring follow-up study: a random backcheck_share (default 20%, at least "
        "one) of each issued batch's COMPLETED survey visits (reached = yes) so far, read from the survey "
        "Connect opportunity when set, else the labs-recorded visits. Run it every 3 days or sooner while "
        "interviews are going on: each draw tops every batch up to its share, gives every enumerator not "
        "checked for a week one, and prefers interviews of the last few days, so a re-visit (due in 3 field "
        "days) comes within a week. Nothing is re-drawn, except one done by the original enumerator. `share` "
        "is kept for later draws. Each back check gets a new neutral id (BC-0001) and "
        "its own grid-cell work area for the back-check opportunity; the key (BC id -> household id, original "
        "enumerator, batch) stays labs-side. Returns organisation_list (each back check with do_not_send, the "
        "one enumerator the organisation must not send, and do_by; the organisation decides who else goes), "
        "the draw's blinded list and Connect work-area CSV (include_csv). `at` (labs-only synthetic "
        "programmes only) makes it a draw at that simulated moment: it sees only the visits done by then and "
        "is dated then."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "program_id": {"type": "integer"},
            "plan_id": {"type": "integer"},
            "batch": {"type": ["integer", "null"], "description": "Only this study-wide batch number."},
            "share": {"type": ["number", "null"], "minimum": 0, "maximum": 1},
            "include_csv": {"type": "boolean", "default": True},
            "refresh": {"type": "boolean", "default": True},
            "at": {"type": ["string", "null"], "description": "Simulated moment, YYYY-MM-DD or ISO date-time"},
        },
        "required": ["program_id", "plan_id"],
        "additionalProperties": False,
    },
    is_write=True,
)
def microplans_followup_draw_backchecks(
    user, *, program_id, plan_id, batch=None, share=None, include_csv=True, refresh=True, at=None
):
    from connect_labs.microplans.followup import service

    plan, block = _recurring_plan(user, program_id, plan_id)
    loader = _visits_loader(user, program_id, refresh)
    da = _data_access(user, program_id)
    try:
        drawn = service.draw_backchecks(
            da,
            plan,
            visits_loader=loader,
            share=share,
            batch=batch,
            at=_simulated_at(program_id, at),
        )
        plan = da.get_plan(int(plan_id))
    except service.FollowupFieldworkError as e:
        raise MCPToolError("FAILED_PRECONDITION", str(e))
    finally:
        da.close()
    out = _backcheck_payload(
        program_id, plan, service.generated_block(plan), drawn["draw"], drawn["rows"], include_csv
    )
    out["source"] = drawn["source"]
    out["errors"] = drawn["errors"]
    out.update(_reads(loader))
    out["redrawn"], out["share"] = drawn["redrawn"], drawn["share"]
    if not drawn["rows"]:
        out["note"] = "No new back checks: every batch has its share and every enumerator was checked this week."
    return out


@register(
    name="microplans_followup_backchecks",
    description=(
        "A recurring follow-up study's back-check draws: per draw, the count and download URLs; with `draw`, "
        "that draw's blinded list (id, lat, lon) and Connect work-area CSV inline (include_csv)."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "program_id": {"type": "integer"},
            "plan_id": {"type": "integer"},
            "draw": {"type": ["integer", "null"]},
            "include_csv": {"type": "boolean", "default": True},
        },
        "required": ["program_id", "plan_id"],
        "additionalProperties": False,
    },
)
def microplans_followup_backchecks(user, *, program_id, plan_id, draw=None, include_csv=True):
    from connect_labs.microplans.followup import service

    plan, block = _recurring_plan(user, program_id, plan_id)
    if draw is None:
        return {
            "plan_id": plan.id,
            "draws": [
                {**d, "urls": _download_urls(program_id, plan.id, "backcheck", d["draw"])}
                for d in block["recurring"].get("backcheck_draws") or []
            ],
        }
    rows = service.backcheck_rows(block, int(draw))
    if not rows:
        raise MCPToolError("NOT_FOUND", f"No back-check draw {draw}.")
    return _backcheck_payload(program_id, plan, block, int(draw), rows, include_csv)


@register(
    name="microplans_followup_set_connect",
    description=(
        "Point a follow-up study's monitor at its real Connect opportunities: the survey opportunity (the "
        "firm's Deliver app; form.household_id = the work-area slug) and the back-check opportunity. Once "
        "set, microplans_followup_monitor and the monitor page read visits from Connect (as the viewer) "
        "instead of labs-recorded ones. Pass 0 to clear one."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "program_id": {"type": "integer"},
            "plan_id": {"type": "integer"},
            "survey_opportunity_id": {"type": ["integer", "null"]},
            "backcheck_opportunity_id": {"type": ["integer", "null"]},
        },
        "required": ["program_id", "plan_id"],
        "additionalProperties": False,
    },
    is_write=True,
)
def microplans_followup_set_connect(
    user, *, program_id, plan_id, survey_opportunity_id=None, backcheck_opportunity_id=None
):
    from connect_labs.microplans.followup import service

    plan = _followup_plan(user, program_id, plan_id)
    da = _data_access(user, program_id)
    try:
        connect = service.set_connect(
            da, plan, survey_opportunity_id=survey_opportunity_id, backcheck_opportunity_id=backcheck_opportunity_id
        )
    except service.FollowupFieldworkError as e:
        raise MCPToolError("FAILED_PRECONDITION", str(e))
    finally:
        da.close()
    return {"plan_id": int(plan_id), "connect": connect}


@register(
    name="microplans_followup_action",
    description=(
        "Run one of a recurring follow-up study's fieldwork actions, the same ones the monitor workflow's "
        "buttons run: confirm_plan (plan EVERY batch at once before fieldwork: deal each batch's households to "
        "`enumerators`, give every one a day, the first batch unlocking on `start` and the others a week or month "
        "apart; the preview says whether it fits the field days (fits, problems, enumerators_needed) and run "
        "refuses one that does not; run then sends every household to Connect as a work area assigned to nobody, "
        "its group naming the planned day, e.g. '2026-11-10 Tue, week 1, Dalori'; run again to re-plan what is not "
        "unlocked yet), unlock_batch (the next week or month of the confirmed plan: assigns that batch's work "
        "areas to the enumerators the plan names, which is what shows them in the app; re-plans nothing; with "
        "`batch` = an unlocked one it sends the assignment again), and the older one-batch-at-a-time pair for "
        "studies without a confirmed plan: issue_batch (the next batch's households become work areas; with "
        "`batch` = an already-issued batch it issues nothing and re-sends that batch's work areas Connect lacks, e.g. "
        "after a refusal or a simulation), assign (deal the latest "
        "or given `batch`'s households to `enumerators` by proximity, cut each one's route into days of at "
        "most 6, ending a day at a big gap between households where that saves a flagged day, and flag days "
        "whose straight-line route is over 8 km (review) or 10 km, has a hop over 1 km, or runs over 6 "
        "hours), draw_backchecks (a random share of completed interviews), "
        "assign_backchecks (suggest who does the latest or given `draw` among `backcheckers`, by default the "
        "study's own enumerators; the organisation decides, so nothing is assigned in Connect unless "
        "assign_in_connect is true; refused when one could only go to its original enumerator), "
        "check_backcheck_assignment (read from Connect who the organisation assigned each back check to; run "
        "takes back the ones that went to the enumerator who did the interview), "
        "watch_enumerator (`enumerator`: later draws back-check half of all their interviews; they go on "
        "working), take_off_enumerator (`enumerator` stops: every household planned for them that nobody has "
        "visited, on their phone or still locked, is dealt to `enumerators` (default: the rest of the team; "
        "somebody new may be named) on their next days with room under the daily cap, and reassigned in "
        "Connect), redo_interviews (`enumerator`'s interviews that no back check has confirmed go out again as "
        "new work areas, `HH-0001R`, to `enumerators`; the first interview is kept, the new one replaces it in "
        "the results, and one that cannot be redone is left out of them), "
        "close_fieldwork (no more batches; the dataset is final; households nobody visited are "
        "unassigned in Connect, which takes them off the enumerators' phones). "
        "Without `run: true` it only PREVIEWS: the summary, the work plan's days with their distances and "
        "flags, assignment_csv (work_area, username, day, order) and connect_path (path: connect or handoff, "
        "with the reason): which way run would go, read from Connect without writing to it. Show it to the "
        "person and run on their yes. When the study's Connect opportunity is set (microplans_followup_set_"
        "connect), run acts in Connect as you through its work-area API: issue_batch / draw_backchecks upload "
        "the new work areas (only slugs Connect lacks) and return connect_upload {opportunity_id, sent, "
        "already_in_connect, result, work_areas: [{slug, id, status, username}], error?, skipped?}; assign / "
        "assign_backchecks resolve each username's Connect access id (Connect's audit entries first, then "
        "access_ids, which is kept on the study per opportunity and reused) and each slug's work-area id, "
        "assign them and read them back: connect_assignment {assigned_in_connect, assigned, work_areas: "
        "[{slug, username}]} or, when anything is missing, assigned_in_connect: false with the reason (e.g. "
        "the usernames with no access id). Assigning needs an ADMIN of the program-manager organisation, not "
        "only the holding one. Whenever Connect is not used (no opportunity set, a labs-only opportunity, a "
        "dated `at` simulation, no sign-in, a refusal) the answer is the hand-off: the files and the Connect "
        "pages (connect_pages, Labs links that redirect there) where a person uploads and assigns them. "
        "access_ids: [{username, access_id}] or {username: access_id} (Connect OpportunityAccess ids; ACE "
        "reads them with ace-connect connect_list_microplanning_assignees). `at` dates the action (labs-only "
        "synthetic programmes only; never sent to Connect)."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "program_id": {"type": "integer"},
            "plan_id": {"type": "integer"},
            "action": {
                "type": "string",
                "enum": [
                    "confirm_plan",
                    "unlock_batch",
                    "issue_batch",
                    "assign",
                    "draw_backchecks",
                    "assign_backchecks",
                    "check_backcheck_assignment",
                    "watch_enumerator",
                    "take_off_enumerator",
                    "redo_interviews",
                    "close_fieldwork",
                ],
            },
            "enumerator": {
                "type": ["string", "null"],
                "description": "watch_enumerator / take_off_enumerator / redo_interviews: whose work it is about.",
            },
            "note": {
                "type": ["string", "null"],
                "description": "Why, for the same three: kept on the study and shown on the monitor.",
            },
            "start": {
                "type": ["string", "null"],
                "description": "confirm_plan: the day the first batch is unlocked, YYYY-MM-DD (default today, or "
                "`at`). Field days start the next day; Sundays are skipped.",
            },
            "batch": {"type": ["integer", "null"]},
            "draw": {"type": ["integer", "null"]},
            "enumerators": {"type": "array", "items": {"type": "string"}},
            "backcheckers": {
                "type": "array",
                "items": {"type": "string"},
                "description": "assign_backchecks: the people the organisation named to do only back checks; "
                "kept for later draws.",
            },
            "share": {
                "type": ["number", "null"],
                "description": "draw_backchecks: the part of the interviews to back-check (0.2 is 20%); kept "
                "for later draws.",
            },
            "missed_share": {
                "type": ["number", "null"],
                "description": "draw_backchecks: also this part of the visits that found nobody home, to ask "
                "whether anybody came; kept for later draws.",
            },
            "assign_in_connect": {
                "type": "boolean",
                "default": False,
                "description": "assign_backchecks: also assign the suggestion in Connect. Only when the "
                "organisation asked for that; otherwise it assigns its own people.",
            },
            "access_ids": {
                "type": ["array", "object", "null"],
                "description": (
                    "Connect OpportunityAccess id per username, for assigning in Connect: "
                    "[{username, access_id}] or {username: access_id}. Kept on the study per opportunity."
                ),
                "items": {
                    "type": "object",
                    "properties": {"username": {"type": "string"}, "access_id": {"type": "integer"}},
                    "required": ["username", "access_id"],
                },
                "additionalProperties": {"type": "integer"},
            },
            "run": {"type": "boolean", "default": False},
            "at": {"type": ["string", "null"], "description": "Simulated moment, YYYY-MM-DD or ISO date-time"},
        },
        "required": ["program_id", "plan_id", "action"],
        "additionalProperties": False,
    },
    is_write=True,
)
def microplans_followup_action(
    user,
    *,
    program_id,
    plan_id,
    action,
    batch=None,
    draw=None,
    enumerators=None,
    backcheckers=None,
    share=None,
    assign_in_connect=False,
    access_ids=None,
    start=None,
    enumerator=None,
    note=None,
    missed_share=None,
    run=False,
    at=None,
):
    from connect_labs.microplans.followup import actions, service

    plan, _block = _recurring_plan(user, program_id, plan_id)
    args = {
        "batch": batch,
        "draw": draw,
        "enumerators": enumerators,
        "backcheckers": backcheckers,
        "share": share,
        "assign_in_connect": bool(assign_in_connect),
        "access_ids": access_ids,
        "start": start,
        "enumerator": enumerator,
        "note": note,
        "missed_share": missed_share,
    }
    # A draw and the steps about one person go by the visits made SO FAR, not the kept copy of them
    # (a forced read is at most five minutes old).
    loader = _visits_loader(user, program_id, refresh=action in actions.READS_NOW)
    when = _simulated_at(program_id, at)
    connect = actions.ConnectAccess(token=lambda: require_connect_token(user))
    try:
        if not run:
            return {
                "plan_id": int(plan_id),
                "preview": True,
                **actions.preview(plan, action, args, visits_loader=loader, at=when, connect=connect),
            }
        da = _data_access(user, program_id)
        try:
            return {
                "plan_id": int(plan_id),
                "preview": False,
                **actions.run(da, plan, action, args, at=when, visits_loader=loader, connect=connect),
            }
        finally:
            da.close()
    except (actions.ActionError, service.FollowupFieldworkError) as e:
        raise MCPToolError("FAILED_PRECONDITION", str(e))


@register(
    name="microplans_followup_dataset",
    description=(
        "A recurring follow-up study's final dataset and analysis: one cleaned row per issued household (group, "
        "arm, batch, cluster, design and non-response-adjusted final weights, outcome, enumerator, date, interview "
        "length, GPS offset, every answer, back-check result, quality flags), its codebook, and the analysis "
        "(weighted shares by group with 95% CIs by linearisation over clusters and design effects; intervention "
        "minus comparison ward with CIs and p-values; the list groups against what the programme recorded). "
        "`closed` says whether fieldwork is closed (else it is interim). `include_csv` adds dataset_csv and "
        "codebook_csv; the monitor page links the same CSVs. " + _READS_DOC.strip()
    ),
    input_schema={
        "type": "object",
        "properties": {
            "program_id": {"type": "integer"},
            "plan_id": {"type": "integer"},
            "include_csv": {"type": "boolean", "default": False},
        },
        "required": ["program_id", "plan_id"],
        "additionalProperties": False,
    },
)
def microplans_followup_dataset(user, *, program_id, plan_id, include_csv=False):
    from connect_labs.microplans.followup import analysis, service

    plan, block = _recurring_plan(user, program_id, plan_id)
    loader = _visits_loader(user, program_id, refresh=True)
    try:
        visits = service.require_read(service.study_visits(plan, loader))
        result = service.recurring_monitor(plan, loader)
        data = service.final_dataset(block, visits, result.get("fieldwork"))
    except service.FollowupFieldworkError as e:
        raise MCPToolError("FAILED_PRECONDITION", str(e))
    out = {"plan_id": int(plan_id), "analysis": result.get("analysis"), "rows": len(data["rows"]), **_reads(loader)}
    if include_csv:
        out["dataset_csv"] = analysis.dataset_csv(data["rows"])
        out["codebook_csv"] = analysis.codebook_csv(data["codebook"])
    return out
