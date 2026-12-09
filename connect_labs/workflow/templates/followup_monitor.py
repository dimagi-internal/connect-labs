"""A follow-up study's monitor as a workflow, so a moment of it can be kept as a saved run.

The monitor page (``/microplans/program/<p>/plan/<id>/followup/monitor/``) always shows the study
now. A time-based simulation (ace-web ``docs/specs/2026-12-08-time-based-simulation-design.md``)
needs it as it stood at each frame, and Labs already has one way to keep a moment: a workflow's
saved run, immutable once completed and reopened with ``?run_id=``. This template is that run.

- Live (an in-progress run): the render reads ``followup/monitor/data/`` as the viewer, the same
  content the page shows (``microplans/followup/monitor_page.py``).
- Completed: ``build_snapshot`` builds the same content server-side when the run is completed and
  freezes it under ``state.monitor``; the render reads ``view.state.monitor`` and never re-reads.

The plan is the run's ``state.plan_id``, set when the run is created (``initial_state``); a live
render falls back to the definition's ``config.plan_id``. Completing a run needs no browser: ``workflow_create_run`` then
``workflow_save_snapshot``.
"""

from datetime import datetime, timezone
from pathlib import Path

_RENDER = (Path(__file__).parent / "followup_monitor_render.js").read_text()

DEFINITION = {
    "name": "Follow-up study monitor",
    "description": (
        "A follow-up study's fieldwork by group, monthly LQAS flags and back-check agreement. "
        "Save a run to keep the study as it stood at that moment."
    ),
    "version": 1,
    "templateType": "followup_monitor",
    "statuses": [],
    "config": {
        "templateType": "followup_monitor",
        "showFilters": False,
        "showSummaryCards": False,
        "renderWhileLoading": True,
        "noPipelineStream": True,
        "plan_id": None,
    },
    "pipeline_sources": [],
}

SNAPSHOT_SCHEMA = {
    "version": 1,
    "keys": {
        "state.plan_id": "The follow-up plan the run shows",
        "state.monitor": "The monitor's content at completion (monitor_page.monitor_context)",
        "state.frozen_at": "When the content was built (UTC)",
    },
}


class FollowupMonitorSnapshotError(ValueError):
    pass


def _plan_id(state):
    raw = (state or {}).get("plan_id")
    try:
        return int(raw)
    except (TypeError, ValueError):
        raise FollowupMonitorSnapshotError("No plan: create the run with state {plan_id: <id>}.")


def build_snapshot(*, state, program_id=None, request=None, access_token=None, **_):
    """The monitor's content now, frozen into the run."""
    from connect_labs.microplans.core.data_access import ProgramPlanDataAccess
    from connect_labs.microplans.followup import monitor_page, service

    if not program_id:
        raise FollowupMonitorSnapshotError("A follow-up monitor run belongs to a program.")
    plan_id = _plan_id(state)
    if request is not None:
        da = ProgramPlanDataAccess(int(program_id), request=request)
    else:
        da = ProgramPlanDataAccess(int(program_id), access_token=access_token or "labs-local")
    plan = da.get_plan(plan_id)
    if plan is None:
        raise FollowupMonitorSnapshotError(f"Plan {plan_id} is not in program {program_id}.")
    loader = monitor_page.visits_loader_for(
        request=request, access_token=access_token, user=getattr(request, "user", None)
    )
    try:
        result = service.owner_monitor(plan, loader)
    except service.FollowupFieldworkError as e:
        raise FollowupMonitorSnapshotError(str(e))
    content = monitor_page.monitor_context(int(program_id), plan, result)
    return {
        "schema_version": 1,
        "state": {
            **(state or {}),
            "plan_id": plan_id,
            "monitor": content,
            "frozen_at": datetime.now(timezone.utc).isoformat(),
        },
    }


TEMPLATE = {
    "key": "followup_monitor",
    "name": DEFINITION["name"],
    "description": DEFINITION["description"],
    "icon": "fa-clipboard-check",
    "color": "indigo",
    "multi_opp": False,
    "supports_saved_runs": True,
    # An instance carries no code of its own: a deploy reaches every monitor drawn from it.
    "follow_template": True,
    "snapshot_schema": SNAPSHOT_SCHEMA,
    "definition": DEFINITION,
    "render_code": _RENDER,
}
