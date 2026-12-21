"""Celery tasks for synthetic profiling.

Why this module exists: `docker/start` runs gunicorn with `--timeout 600`, a hard
cap on one request's wall time. Profiling a large opportunity exceeds it — opp 874
(11,581 visits) needs ~600s+ — so the worker is killed mid-call and the bundles it
had already written are abandoned along with the request (connect-labs#1581).
Nothing is wrong with the profiler; it never gets to finish.

Per-stage progress (#1220) could not fix that. Progress keeps a client's *idle*
timer alive, but gunicorn's is a total-duration cap: it fires whether or not bytes
are flowing. The only fix that removes the class is to stop doing the work inside
the request.

A worker has no such cap, so the job runs to completion and the caller polls. The
same shape audit creation already uses (`run_audit_creation`), including the
pre-generated task id so a result can be found before the task starts.
"""

import dataclasses
import functools
import logging
from typing import Any

from celery import signals
from celery.exceptions import Ignore
from django.conf import settings

from config import celery_app

logger = logging.getLogger(__name__)

# The worker is shared (audits, AI reviews, beat) and the project sets no global task
# time limit, so a profiling job that never finishes would hold its slot forever.
# opp 874 (11,581 visits) takes ~10 minutes; two hours is generous for a cohort.
PROFILE_SOFT_TIME_LIMIT = 2 * 3600
PROFILE_TIME_LIMIT = PROFILE_SOFT_TIME_LIMIT + 300

# At most this many synthetic jobs (profiling, generation, cloning) run at once across
# the whole system, whoever queued them. The worker's other slots stay free for
# audits and AI reviews however many people are cloning. A job that finds every slot
# taken waits on the queue (a Celery retry) rather than running anyway. The per-person
# limits are separate (connect_labs.mcp.profile_limits).
_SLOT_RETRY_SECONDS = 20
_SLOT_MAX_RETRIES = (2 * 3600) // _SLOT_RETRY_SECONDS


def _slots() -> int:
    return int(getattr(settings, "SYNTHETIC_JOB_SLOTS", 2))


def _acquire_slot(task_id: str) -> int | None:
    from django.core.cache import cache

    for i in range(_slots()):
        # cache.add is atomic: it sets the key only if no live job holds it. The TTL
        # outlives the hard time limit, so a worker killed mid-job frees its slot.
        if cache.add(f"synthetic:job-slot:{i}", task_id or "?", PROFILE_TIME_LIMIT + 60):
            return i
    return None


def _release_slot(slot: int, task_id: str) -> None:
    from django.core.cache import cache

    key = f"synthetic:job-slot:{slot}"
    if cache.get(key) == (task_id or "?"):
        cache.delete(key)


# ---- a deploy restarts the worker ---------------------------------------------
#
# Every labs deploy replaces the worker. A synthetic job the old worker had accepted --
# waiting for a slot, or running -- went with it, and its last recorded state stayed
# RETRY or STARTED: the person saw "Waiting for a free slot" with both slots free, and
# asking again handed back the same dead job for hours. So on shutdown the worker marks
# every synthetic job it holds as failed, saying why, and frees its slot. Not requeued:
# Redis may still redeliver the original message an hour later, and a requeued copy
# beside it would run the clone twice. That late copy, if it comes, is skipped below.

RESTARTED = "Labs restarted while this job was waiting or running, so it stopped. Start it again."
_TASK_PREFIX = f"{__name__}."


def fail_jobs_held_by_this_worker(requests) -> list[str]:
    """Mark each synthetic job among `requests` (Celery worker Requests) failed by a restart."""
    failed = []
    for request in requests:
        if not str(getattr(request, "name", "") or "").startswith(_TASK_PREFIX):
            continue
        celery_app.backend.store_result(request.id, RuntimeError(RESTARTED), "FAILURE")
        for i in range(_slots()):
            _release_slot(i, request.id)
        failed.append(request.id)
    return failed


def _failed_by_restart(task_id: str) -> bool:
    from celery.result import AsyncResult

    result = AsyncResult(task_id, app=celery_app)
    return result.state == "FAILURE" and str(result.info) == RESTARTED


@signals.worker_shutting_down.connect
def _on_worker_shutting_down(**kwargs):
    from celery.worker import state

    try:
        failed = fail_jobs_held_by_this_worker([*state.reserved_requests, *state.active_requests])
    except Exception:  # noqa: BLE001 -- shutdown must go on whatever this does
        logger.exception("could not mark synthetic jobs failed on worker shutdown")
        return
    if failed:
        logger.warning("worker shutting down: marked %d synthetic job(s) failed: %s", len(failed), failed)


def holds_a_synthetic_slot(fn):
    """Run a bound task only while holding one of the system-wide synthetic slots."""

    @functools.wraps(fn)
    def wrapper(self, *args, **kwargs):
        from connect_labs.labs.synthetic import ecs_runner

        task_id = getattr(self.request, "id", None) or ""
        # On a task of its own (ecs_runner): the job has the machine to itself, so
        # it takes no worker slot -- and nothing here can be a stale redelivery.
        if ecs_runner.in_runner():
            return fn(self, *args, **kwargs)
        if ecs_runner.should_launch():
            # Hand the job to a standalone ECS task, which a deploy does not stop.
            # Capped across the cluster; at the cap, wait on the queue as a slot does.
            if ecs_runner.at_capacity():
                raise self.retry(countdown=_SLOT_RETRY_SECONDS, max_retries=_SLOT_MAX_RETRIES)
            ecs_runner.launch(self.name, task_id, kwargs)
            self.update_state(
                state="PROGRESS",
                meta={"current": 0, "total": 1, "message": "Starting on a machine of its own"},
            )
            # Ignore, not return: the task now owns this job id's state; a return
            # would store SUCCESS over it before the job has run.
            raise Ignore()
        # A copy of a job a restart already failed (redelivered late): its owner has been
        # told to start again, and may have, so running this one would clone twice.
        # Ignore, not return: a return would store SUCCESS over the failure its owner was shown.
        if task_id and _failed_by_restart(task_id):
            logger.warning("skipping synthetic job %s: a restart already failed it", task_id)
            raise Ignore()
        slot = _acquire_slot(task_id)
        if slot is None:
            raise self.retry(countdown=_SLOT_RETRY_SECONDS, max_retries=_SLOT_MAX_RETRIES)
        try:
            return fn(self, *args, **kwargs)
        finally:
            _release_slot(slot, task_id)

    return wrapper


@celery_app.task(bind=True, soft_time_limit=PROFILE_SOFT_TIME_LIMIT, time_limit=PROFILE_TIME_LIMIT)
@holds_a_synthetic_slot
def run_synthetic_profile_opp(
    self,
    *,
    source_opportunity_id: int,
    out_dir: str,
    oauth_token: str,
    curate: bool = False,
    mirror: bool = False,
) -> dict[str, Any]:
    """Profile one opportunity into a bundle. Returns the same dict the inline atom did.

    The OAuth token is passed in rather than re-derived: the worker has no request
    and no session, so the caller's credential has to travel with the job. It is
    used only to read the export endpoints and is never persisted — the bundle
    carries aggregate stats and program config, not credentials.
    """
    from connect_labs.labs.synthetic.bundle import make_bundle_store
    from connect_labs.labs.synthetic.clone_from_prod import profile_opp_to_bundle
    from connect_labs.labs.synthetic.gdrive import DriveClient

    def _progress(current, total, message=""):
        # Surfaced through AsyncResult.info so a poller can show real movement
        # rather than a spinner. update_state is cheap and the backend is Redis.
        self.update_state(
            state="PROGRESS",
            meta={
                "current": current,
                "total": total,
                "message": str(message),
                "source_opportunity_id": source_opportunity_id,
            },
        )

    logger.info("[SyntheticProfile] start opp=%s out=%s", source_opportunity_id, out_dir)
    drive = DriveClient() if str(out_dir).startswith("gdrive:") else None
    store = make_bundle_store(out_dir, drive=drive)
    handle = profile_opp_to_bundle(
        source_opportunity_id,
        curate=curate,
        mirror=mirror,
        base_url=settings.CONNECT_PRODUCTION_URL,
        oauth_token=oauth_token,
        store=store,
        progress=_progress,
    )
    resolved = f"gdrive:{store.root_folder_id}" if hasattr(store, "root_folder_id") else str(out_dir)
    logger.info("[SyntheticProfile] done opp=%s bundle=%s", source_opportunity_id, handle)
    return {
        "bundle_dir": str(handle),
        "bundle_root": resolved,
        "source_opportunity_id": source_opportunity_id,
    }


def _progress_reporter(task, **context):
    """A progress callback that reports through the task's own state.

    Surfaced via AsyncResult.info so a poller shows real movement rather than a
    spinner. Cheap: the result backend is Redis.
    """

    def _report(current, total, message=""):
        task.update_state(
            state="PROGRESS",
            meta={"current": current, "total": total, "message": str(message), **context},
        )

    return _report


@celery_app.task(bind=True, soft_time_limit=PROFILE_SOFT_TIME_LIMIT, time_limit=PROFILE_TIME_LIMIT)
@holds_a_synthetic_slot
def run_synthetic_profile_opps_bulk(
    self,
    *,
    source_opportunity_ids: list[int],
    out_dir: str,
    oauth_token: str,
    curate: bool = False,
    mirror: bool = False,
) -> dict[str, Any]:
    """Profile several opportunities into one bundle_root."""
    from connect_labs.labs.synthetic.clone_from_prod import profile_opps_bulk
    from connect_labs.labs.synthetic.gdrive import DriveClient

    drive = DriveClient() if str(out_dir).startswith("gdrive:") else None
    resolved, handles = profile_opps_bulk(
        source_opportunity_ids,
        curate=curate,
        mirror=mirror,
        base_url=settings.CONNECT_PRODUCTION_URL,
        oauth_token=oauth_token,
        bundle_root=out_dir,
        drive=drive,
        progress=_progress_reporter(self, opportunity_ids=source_opportunity_ids),
    )
    return {
        "bundle_root": resolved,
        "bundle_dirs": handles,
        "succeeded": len(handles),
        "requested": len(source_opportunity_ids),
    }


@celery_app.task(bind=True, soft_time_limit=PROFILE_SOFT_TIME_LIMIT, time_limit=PROFILE_TIME_LIMIT)
@holds_a_synthetic_slot
def run_synthetic_clone_profile(self, *, spec_yaml: str, oauth_token: str) -> dict[str, Any]:
    """Phase 1 for a whole cohort spec. The longest of these by far."""
    from connect_labs.labs.synthetic.clone_from_prod import profile_cohort
    from connect_labs.labs.synthetic.cohort import CohortSpec
    from connect_labs.labs.synthetic.gdrive import DriveClient

    spec = CohortSpec.from_yaml(spec_yaml)
    drive = DriveClient() if str(spec.bundle_root).startswith("gdrive:") else None
    spec = profile_cohort(
        spec,
        base_url=settings.CONNECT_PRODUCTION_URL,
        oauth_token=oauth_token,
        drive=drive,
        progress=_progress_reporter(self, opportunity_ids=spec.opportunity_ids),
    )
    return {
        "spec_yaml": spec.to_yaml(),
        "bundle_root": spec.bundle_root,
        "opportunity_ids": spec.opportunity_ids,
    }


@celery_app.task(bind=True, soft_time_limit=PROFILE_SOFT_TIME_LIMIT, time_limit=PROFILE_TIME_LIMIT)
@holds_a_synthetic_slot
def run_synthetic_profile_from_prod(
    self,
    *,
    opportunity_id: int,
    oauth_token: str,
    form_json_paths: list[str] | None = None,
    mirror: bool = False,
) -> dict[str, Any]:
    """Profile one opportunity straight to a manifest YAML (no bundle)."""
    from connect_labs.mcp.tools.synthetic import _profile_from_prod_inner

    return _profile_from_prod_inner(
        opportunity_id=opportunity_id,
        token=oauth_token,
        form_json_paths=form_json_paths,
        mirror=mirror,
        progress=_progress_reporter(self, opportunity_id=opportunity_id),
    )


@celery_app.task(bind=True, soft_time_limit=PROFILE_SOFT_TIME_LIMIT, time_limit=PROFILE_TIME_LIMIT)
@holds_a_synthetic_slot
def run_synthetic_tool(self, *, tool_name: str, arguments: dict, user_id: int, restricted: bool) -> Any:
    """Run a synthetic MCP tool's work on the worker, as the person who called it.

    Generation, cloning and fidelity scoring are CPU-heavy, and the web tier is
    three processes on one vCPU: run inline, one person's clone stalls everyone's
    page loads. The tool queues this instead and (by default) waits for it, so its
    reply is unchanged. ``restricted`` is the calling MCP request's answer, carried
    over because the worker has no request to read it from.
    """
    from connect_labs.mcp.tools.synthetic import run_on_this_worker
    from connect_labs.mcp.visit_access import restricted_job
    from connect_labs.users.models import User

    user = User.objects.get(pk=user_id)
    with restricted_job(restricted):
        return run_on_this_worker(tool_name, user, arguments, progress=_progress_reporter(self, tool=tool_name))


@celery_app.task(bind=True, soft_time_limit=PROFILE_SOFT_TIME_LIMIT, time_limit=PROFILE_TIME_LIMIT)
@holds_a_synthetic_slot
def run_synthetic_clone_opp(
    self,
    *,
    source_opportunity_ids: list[int],
    program_name: str,
    case_timelines: bool,
    oauth_token: str,
    user_id: int,
    restricted: bool,
) -> dict[str, Any]:
    """The clone job as queued before definitions: a bare definition, a first build."""
    from connect_labs.labs.synthetic.cohort import CohortSpec
    from connect_labs.labs.synthetic.definitions import definition_from_spec

    definition = definition_from_spec(
        CohortSpec(
            opportunity_ids=[int(x) for x in source_opportunity_ids],
            program_name=program_name,
            org_name="Labs Synthetic",
            mirror=case_timelines,
        )
    )
    return _generate_programme(
        self, definition=definition, program_id=None, oauth_token=oauth_token, user_id=user_id, restricted=restricted
    )


@celery_app.task(bind=True, soft_time_limit=PROFILE_SOFT_TIME_LIMIT, time_limit=PROFILE_TIME_LIMIT)
@holds_a_synthetic_slot
def run_synthetic_programme_generate(
    self,
    *,
    definition: dict,
    program_id: int | None,
    oauth_token: str,
    user_id: int,
    restricted: bool,
    transplant_resolved: dict | None = None,
) -> dict[str, Any]:
    """Generate a synthetic programme from its definition: measure every source, then build.

    `program_id` None is a FIRST build: a new programme, every source a new labs-only
    opportunity, and the definition saved on the programme so it can be regenerated.
    A `program_id` REGENERATES that programme in place: each source's clone in it is
    rebuilt from fresh measurements, keeping its id, so every report and link on the
    programme keeps working.
    """
    return _generate_programme(
        self,
        definition=definition,
        program_id=program_id,
        oauth_token=oauth_token,
        user_id=user_id,
        restricted=restricted,
        transplant_resolved=transplant_resolved,
    )


def _generate_programme(
    self, *, definition, program_id, oauth_token, user_id, restricted, transplant_resolved=None
) -> dict[str, Any]:
    """One job, so a person asks once and follows one page.

    Access to every source was checked when the job was queued; the clones are
    written only onto labs-only ids the person may write (the same authorizer
    synthetic_clone_generate uses), and they are made visible to their creator.
    """
    from django.utils import timezone

    from connect_labs.labs.synthetic import definitions
    from connect_labs.labs.synthetic.access import labs_only_target_denied_reason
    from connect_labs.labs.synthetic.clone_from_prod import generate_cohort, profile_cohort
    from connect_labs.labs.synthetic.gdrive import DriveClient
    from connect_labs.mcp.visit_access import restricted_job
    from connect_labs.users.models import User

    user = User.objects.get(pk=user_id)
    spec = definitions.spec_from_definition(definition, program_id=program_id)
    regenerate = program_id is not None
    progress = _progress_reporter(self, opportunity_ids=spec.opportunity_ids)
    drive = DriveClient()

    def authorize(opp_id):
        reason = labs_only_target_denied_reason(user, opp_id)
        if reason:
            raise PermissionError(reason)

    failures = []
    with restricted_job(restricted):
        progress(0, 2, "Step 1 of 2: measuring the real opportunities")
        spec = profile_cohort(
            spec,
            base_url=settings.CONNECT_PRODUCTION_URL,
            oauth_token=oauth_token,
            drive=drive,
            progress=progress,
            failures=failures,
        )
        if len(failures) >= len(spec.opportunity_ids):
            # Nothing to generate from. Stop before step 2, which would hand out a
            # program id that holds no clone (and that the next clone then reuses).
            raise CloneJobFailed(_failure_message(failures, len(spec.opportunity_ids)))
        progress(1, 2, f"Step 2 of 2: {'regenerating' if regenerate else 'generating'} the clones")
        transplant_reports = None
        if spec.transplant:
            # A transplant: one clone per declared clone, in the target app and places
            # (transplant_build.py), from what the person's request resolved.
            from connect_labs.labs.synthetic.transplant_build import generate_transplant_cohort, report_summary

            if not transplant_resolved:
                raise CloneJobFailed("This transplant was queued without its target app and places; queue it again.")
            spec, results = generate_transplant_cohort(
                spec,
                drive=drive,
                resolved=transplant_resolved,
                regenerate=regenerate,
                authorize=authorize,
                created_by=user,
                progress=progress,
                failures=failures,
            )
            transplant_reports = [report_summary(r.report) for r in results]
        else:
            spec, results = generate_cohort(
                spec,
                drive=drive,
                # Regenerating rebuilds each source's clone in THIS programme in place; a first
                # build makes new ones (never an older clone of the same source elsewhere).
                fresh=regenerate,
                new_opportunities=not regenerate,
                authorize=authorize,
                created_by=user,
                progress=progress,
                failures=failures,
            )
    clones = [
        {"source_opportunity_id": r.source_opportunity_id, "opportunity_id": r.opportunity_id}
        for r in results
        if not r.skipped
    ]
    if not clones:
        # A job that made nothing is a FAILURE, never a "Done" over an empty list.
        raise CloneJobFailed(_failure_message(failures, len(spec.opportunity_ids)))
    definitions.record_generation(
        spec.program_id,
        {
            "at": timezone.now().isoformat(),
            "by": user.username,
            "task_id": getattr(self.request, "id", None),
            "kind": "regenerate" if regenerate else "first build",
            "opportunities": clones,
            "failed": [dataclasses.asdict(f) for f in failures],
            "bundles": spec.bundle_root,
            # A transplant's provenance: what each clone measured, remapped, authored, where.
            **({"transplant": transplant_reports} if transplant_reports is not None else {}),
        },
        # A first build keeps what it was built from; a regeneration was built FROM the stored one.
        definition=None if regenerate else definition,
    )
    task_id = getattr(self.request, "id", None)
    if task_id and spec.program_id is not None:
        # Whoever may use the new program can now follow the job that made it (connect-labs#3476).
        from connect_labs.mcp.tools.synthetic import _set_job_program

        _set_job_program(task_id, spec.program_id)
    if not user.view_synthetic_opps:
        user.view_synthetic_opps = True
        user.save(update_fields=["view_synthetic_opps"])
    labs = (getattr(settings, "LABS_PUBLIC_URL", "") or "").rstrip("/")
    return {
        "program_id": spec.program_id,
        "program_name": spec.program_name,
        "regenerated": regenerate,
        "clones": clones,
        # The opportunities that were asked for and not cloned, each with its reason,
        # so a partly failed job says which and why on its own page.
        "failed": [dataclasses.asdict(f) for f in failures],
        "profile_bundles": spec.bundle_root,
        **({"transplant": transplant_reports} if transplant_reports is not None else {}),
        "how_to_open": (
            f"Open {labs}/labs/overview/ and pick the clone in the opportunity selector, under program "
            f"'{spec.program_name}'. Synthetic opportunities are now shown in your labs lists."
        ),
    }


class CloneJobFailed(RuntimeError):
    """A clone job that made no clone at all. Its message is what the status page shows."""


_STEP_WORDS = {"measure": "while measuring the real opportunity", "generate": "while generating the clone"}


def _failure_message(failures, requested: int) -> str:
    """One readable sentence per opportunity that failed, for the job's FAILURE."""
    if not failures:
        return f"No clone was made from the {requested} opportunities asked for, and no error was recorded."
    lines = [
        f"#{f.source_opportunity_id or '?'} failed {_STEP_WORDS.get(f.step, f.step)}: {f.error}" for f in failures
    ]
    return "No clone was made. " + " ".join(lines)


def slot_holders() -> list[str | None]:
    """The task id holding each system-wide synthetic slot, or None where the slot is free."""
    from django.core.cache import cache

    return [cache.get(f"synthetic:job-slot:{i}") for i in range(_slots())]


@celery_app.task
def reap_synthetic_job_tasks() -> dict[str, list[str]]:
    """Beat: the backstop that turns synthetic jobs' own machines off (ecs_runner.reap)."""
    from connect_labs.labs.synthetic import ecs_runner

    if not ecs_runner.enabled():
        return {"stopped_overrun": [], "failed": []}
    return ecs_runner.reap()


def cancel_job(task_id: str) -> None:
    """Stop a synthetic job: revoke it (ending it if it is running), mark it revoked, free its slot.

    Marking it revoked in the result backend is what the per-person limits and the
    status page read, so a job lost in a worker restart -- queued forever as RETRY --
    stops counting against its owner at once.
    """
    from django.core.cache import cache

    from connect_labs.labs.synthetic import ecs_runner

    try:
        ecs_runner.stop(task_id)
    except Exception:  # noqa: BLE001 -- still revoke and free the slot below
        logger.exception("could not stop the ECS task of synthetic job %s", task_id)
    celery_app.control.revoke(task_id, terminate=True)
    celery_app.backend.store_result(task_id, None, "REVOKED")
    for i in range(_slots()):
        key = f"synthetic:job-slot:{i}"
        if cache.get(key) == task_id:
            cache.delete(key)
