"""The open run of the current week, for a report that keeps one (`config.open_week_runs`).

A weekly report is read live through an open ("in progress") run of the current week, and saved
when the week ends. Nothing opened that run: people pressed "Create Run" by hand each week, and the
Monday save then wrote a second, completed run of the same week beside it -- the duplicates people
found on MBW (opp 765, Dec 2026). With the opt-in:

* the Monday save COMPLETES the week's open run with the saved figures instead of writing a second
  run (`hand_down.write_slice` adopts it), so audits made from it stay with it;
* the schedule then opens the new week's run (`open_current_weeks`), and starts building its figures
  at once (`prebuild`), so the first person to open it on Monday sees figures in seconds.
"""

from __future__ import annotations

import logging
from datetime import date, timedelta
from typing import Any

logger = logging.getLogger(__name__)

#: The definition's config key that opts a report in.
OPEN_WEEK_KEY = "open_week_runs"
#: Stamped on a run this module opens.
OPENED_BY = "week_runs"


def opens_week_runs(definition) -> bool:
    config = ((getattr(definition, "data", None) or {}).get("config")) or {}
    return isinstance(config, dict) and config.get(OPEN_WEEK_KEY) is True


def current_week(today: date) -> tuple[date, date]:
    """Monday and Sunday of the week holding `today` (the weeks the periodic save writes)."""
    monday = today - timedelta(days=today.weekday())
    return monday, monday + timedelta(days=6)


def _end(run) -> str:
    return str(getattr(run, "period_end", None) or "")[:10]


def open_runs_for_week(wda, definition_id: int, period_end: str) -> list:
    """The report's open runs of the week ending `period_end`, oldest first."""
    runs = [
        r
        for r in (wda.list_runs(int(definition_id)) or [])
        if _end(r) == str(period_end)[:10] and not getattr(r, "is_completed", False)
    ]
    return sorted(runs, key=lambda r: int(r.id))


def open_current_week(wda, definition, opportunity_id: int, today: date) -> dict:
    """Open the current week's run of `definition` in `opportunity_id`, unless the week has one."""
    monday, sunday = current_week(today)
    existing = [r for r in (wda.list_runs(int(definition.id)) or []) if _end(r) == sunday.isoformat()]
    if existing:
        return {"action": "exists", "run_id": int(existing[0].id), "definition_id": int(definition.id)}
    run = wda.create_run(
        definition_id=int(definition.id),
        opportunity_id=int(opportunity_id),
        period_start=monday.isoformat(),
        period_end=sunday.isoformat(),
        initial_state={"opened_by": OPENED_BY},
    )
    return {"action": "opened", "run_id": int(run.id), "definition_id": int(definition.id), "run": run}


def prebuild(run, opportunity_id: int, *, owner, access_token: str) -> int | None:
    """Start building `run`'s figures now, as the schedule's owner: the same preview path a page poll
    takes (`views._preview_on_worker`), so the build, its kept answer and its key are the page's own.
    Returns the status the poll got (202 while it builds), or None if it could not be asked."""
    from django.test import RequestFactory

    from connect_labs.workflow import views
    from connect_labs.workflow.data_access import WorkflowDataAccess

    request = RequestFactory().get("/", {"opportunity_id": int(opportunity_id)})
    request.user = owner
    request.session = {"labs_oauth": {"access_token": access_token}}
    request.labs_context = {"opportunity_id": int(opportunity_id)}
    data_access = WorkflowDataAccess(access_token=access_token, opportunity_id=int(opportunity_id))
    try:
        # The same permission check a page load makes first (preview_snapshot_api): a run the owner may
        # not read is not built for them.
        refused = views.declared_reads.run_refusal(request, run)
        if refused is not None:
            return refused.status_code
        response = views._preview_on_worker(request, data_access, run)
        return getattr(response, "status_code", None)
    finally:
        data_access.close()


def open_current_weeks(
    definition, *, access_token: str, owner, opportunity_ids: list[int], today: date | None = None
) -> list[dict[str, Any]]:
    """After a schedule's save: open (and start building) the current week's run of every opted-in report
    the save hands down to. Never the saved report itself: its next periodic save skips any week that
    already has a run (`history_rebuild.rebuild_history`, replace=False), so an open run there would
    stop the week being saved at all. Never raises: a report that could not be opened is reported, and
    the save it follows stands."""
    from connect_labs.workflow.data_access import WorkflowDataAccess
    from connect_labs.workflow.hand_down import hands_down, receivers

    today = today or date.today()
    out: list[dict[str, Any]] = []
    targets: list[tuple[Any, Any, int]] = []
    opened_wdas: list = []
    try:
        if hands_down(getattr(definition, "template_type", None)):
            found = receivers(
                lambda opp: WorkflowDataAccess(access_token=access_token, opportunity_id=int(opp)),
                int(definition.id),
                opportunity_ids,
            )
            for opp, pairs in found.items():
                for wda, receiver in pairs:
                    opened_wdas.append(wda)
                    if opens_week_runs(receiver):
                        targets.append((wda, receiver, int(opp)))
        for wda, target, opp in targets:
            try:
                result = open_current_week(wda, target, opp, today)
                run = result.pop("run", None)
                if run is not None:
                    try:
                        result["prebuild"] = prebuild(run, opp, owner=owner, access_token=access_token)
                    except Exception as e:  # noqa: BLE001 -- the first reader builds it instead
                        logger.warning("could not start building run %s", run.id, exc_info=True)
                        result["prebuild_error"] = str(e)[:200]
                out.append({**result, "opportunity_id": opp})
            except Exception as e:  # noqa: BLE001 -- one report must not cost the others
                logger.warning("could not open the current week of workflow %s", target.id, exc_info=True)
                out.append({"action": "failed", "definition_id": int(target.id), "error": str(e)[:200]})
    finally:
        for wda in opened_wdas:
            try:
                wda.close()
            except Exception:  # noqa: BLE001
                pass
    return out
