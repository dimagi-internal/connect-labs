"""A person deleting ONE saved workflow run: the run page's Delete and the `workflow_run_delete` MCP tool.

Runs are historical records, so this is for a run made by mistake. One path for both callers, so
the web control and the tool cannot drift:

0. refuse if something links to the run (``data_access.kept_for``), unless told to go ahead;
1. stop the run's background job, if one is running (it would otherwise write into a run that is gone);
2. delete the run, and with ``delete_linked`` the audit sessions created for it
   (``WorkflowDataAccess.delete_run``). The run's externalized snapshot child record
   (``workflow_run_snapshot``) goes with it by cascade (``run_snapshot_store``);
3. end its public links (``public_shares.end_for_run``).

Step 3 is not inside ``delete_run`` on purpose: hand_down and history_rebuild call that for routine
replacement of a run, which must not end a link someone made. The workflow and its other runs are
never touched.
"""

from __future__ import annotations

import logging

from connect_labs.workflow import public_shares
from connect_labs.workflow.data_access import RunKept, kept_for

logger = logging.getLogger(__name__)


def _cancel_active_job(run) -> str | None:
    """Revoke the run's running Celery job; the revoked job id, or None if there was none."""
    try:
        state = run.state if hasattr(run, "state") else (run.data or {}).get("state", {})
        active_job = state.get("active_job", {}) if isinstance(state, dict) else {}
    except Exception:
        logger.warning("[DeleteRun] Could not read job state for run %s", getattr(run, "id", None), exc_info=True)
        return None
    if not isinstance(active_job, dict) or active_job.get("status") != "running" or not active_job.get("job_id"):
        return None
    job_id = active_job["job_id"]
    try:
        from config import celery_app

        celery_app.control.revoke(job_id, terminate=True)
    except Exception:
        logger.warning("[DeleteRun] Failed to revoke celery task %s", job_id, exc_info=True)
        return None
    logger.info("[DeleteRun] Cancelled celery job %s before deleting run %s", job_id, run.id)
    return job_id


def refuse_if_runs_kept(wda, definition_id: int) -> None:
    """Raise ``RunKept`` when a run of this workflow is in use: without its workflow no run opens."""
    kept = [run for run in wda.list_runs(definition_id) or [] if kept_for(run)]
    if kept:
        raise RunKept(kept)


def delete_saved_run(wda, run, *, user, delete_linked: bool, even_if_kept: bool = False) -> dict:
    """Delete `run` (already read through `wda`, so already inside the caller's scope and access).

    Returns ``{"counts": {"run", "audit_sessions", "public_links_ended"}, "cancelled_job_id"}``.
    """
    if kept_for(run) and not even_if_kept:
        raise RunKept([run])
    cancelled_job_id = _cancel_active_job(run)
    counts = dict(wda.delete_run(run.id, delete_linked=delete_linked, even_if_kept=even_if_kept))
    counts["public_links_ended"] = public_shares.end_for_run(
        run.id, opportunity_id=run.opportunity_id, program_id=run.program_id, user=user
    )
    logger.info(
        "[DeleteRun] Deleted run %s: %s audit sessions, %s public links ended, job_cancelled=%s",
        run.id,
        counts.get("audit_sessions", 0),
        counts["public_links_ended"],
        bool(cancelled_job_id),
    )
    return {"counts": counts, "cancelled_job_id": cancelled_job_id}
