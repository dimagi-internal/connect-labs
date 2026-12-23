"""Deleting what labs stores for a project, with or without the project itself.

A project can hold millions of rows, so this never happens inside a request. ``start`` records that it was
asked for, which at once stops the schedule and any sync that is running, and queues the work; ``run`` does
it in committed pieces, and the schedule's tick queues it again if its worker was lost (``resume_stalled``).

A sync that was running cannot put rows back. Asking moves the project's ``data_generation``; a sync writes
each batch, and each checkpoint, only while that is still the generation it began in (``still_current``,
``checkpoint``). Both check under the project's write lock, and ``run`` deletes under it too, so a batch
that passed the check just before is stored before ``run`` looks for what is left.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta

from django.core.cache import cache
from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone

from connect_labs.audit_trail.models import Action
from connect_labs.hqdata.audit import project_event
from connect_labs.hqdata.models import HQProject, HQSource
from connect_labs.hqdata.projects import Refused
from connect_labs.hqdata.scope import hq_scope_id

logger = logging.getLogger(__name__)

# How long one task deletes before handing over to the next: well under the worker's limit.
BUDGET_SECONDS = 20 * 60
# A deletion nobody has touched for this long lost its worker.
STALLED_AFTER = timedelta(minutes=10)


class DataDeleted(Exception):
    """The project's stored data was deleted while this sync ran, so the sync stops and writes nothing more."""


# -- what a sync asks --------------------------------------------------------------


def still_current(project_id: int, generation: int) -> None:
    """Raise ``DataDeleted`` unless rows read under ``generation`` may still be stored. Call holding the write lock."""
    if not HQProject.objects.filter(pk=project_id, data_generation=generation, purge_started_at=None).exists():
        raise DataDeleted("Stopped: this project's stored data was deleted.")


def checkpoint(source: HQSource, generation: int, **updates) -> None:
    """Record a sync's progress on its source, unless the data it describes has been deleted since."""
    with transaction.atomic():
        # Locked, so a deletion asked for right now waits, and then resets what this wrote.
        list(HQProject.objects.select_for_update().filter(pk=source.project_id).values_list("pk"))
        still_current(source.project_id, generation)
        HQSource.objects.filter(pk=source.pk).update(**updates)


# -- asking --------------------------------------------------------------------------


def start(project: HQProject, user, *, saved_runs: bool = True, delete_project: bool = False) -> None:
    """Stop syncing ``project`` and delete everything stored for it; with ``delete_project``, the project too.

    Kept unless the project itself goes: its people, API key, sources, pipelines and workflow pages.
    ``saved_runs`` also deletes the workflows' saved runs, which hold copies of the data they showed.
    """
    now = timezone.now()
    with transaction.atomic():
        row = HQProject.objects.select_for_update().get(pk=project.pk)
        if row.is_purging and (row.delete_after_purge or not delete_project):
            raise Refused("This project's stored data is already being deleted.")
        HQProject.objects.filter(pk=project.pk).update(
            data_generation=F("data_generation") + 1,
            storage_mode=HQProject.STORAGE_LIVE,
            status=HQProject.STATUS_ACTIVE,
            last_error="",
            last_synced_at=None,
            form_count=None,
            case_count=None,
            counted_at=None,
            purge_started_at=row.purge_started_at or now,
            purge_heartbeat_at=None,
            purge_removed=row.purge_removed if row.is_purging else 0,
            purge_saved_runs=saved_runs or delete_project or (row.is_purging and row.purge_saved_runs),
            delete_after_purge=delete_project,
        )
        HQSource.objects.filter(project=project).update(
            watermark=None,
            backfill_complete=False,
            last_full_sync_at=None,
            last_reconciled_at=None,
            reconcile_started_at=None,
            reconcile_cursor=None,
            last_error="",
        )
        transaction.on_commit(lambda: _begin(project.pk))
    project_event(
        Action.DELETE,
        project.pk,
        user=user,
        kind="project" if delete_project else "stored_data",
        metadata={"saved_runs": bool(saved_runs or delete_project)},
    )
    project.refresh_from_db()


def _begin(project_id: int) -> None:
    from connect_labs.hqdata.jobs import cancel_syncs

    cancel_syncs(project_id)  # one still queued would otherwise read everything back in afterwards
    _queue(project_id)


def _queue(project_id: int) -> None:
    from connect_labs.hqdata.tasks import purge_project_data

    try:
        purge_project_data.delay(project_id)
    except Exception:  # the broker is away: the schedule's tick queues it again
        logger.exception("hqdata could not queue the deletion of project %s's data", project_id)


# -- doing ---------------------------------------------------------------------------


def _claim(project_id: int, now: datetime) -> bool:
    return (
        HQProject.objects.filter(pk=project_id, purge_started_at__isnull=False)
        .filter(Q(purge_heartbeat_at=None) | Q(purge_heartbeat_at__lt=now - STALLED_AFTER))
        .update(purge_heartbeat_at=now)
        == 1
    )


def _still_asked_for(project_id: int) -> bool:
    return HQProject.objects.filter(pk=project_id, purge_started_at__isnull=False).exists()


def run(project_id: int, *, budget_seconds: float = BUDGET_SECONDS) -> bool:
    """Do the deletion that was asked for, for at most ``budget_seconds``. False when there is more to do.

    True when it is finished, when none was asked for, or when another worker is on it. An unexpected
    failure is raised with the request left standing, so it is tried again rather than reported as done.
    """
    from connect_labs.hqdata.stores import StoreUnavailable, store_for

    if not _claim(project_id, timezone.now()):
        return True
    deadline = time.monotonic() + budget_seconds
    project = HQProject.objects.get(pk=project_id)
    problem = ""
    try:
        with store_for(project).session() as store:
            while True:
                with store.atomic():
                    store.write_lock(project_id)
                    if not _still_asked_for(project_id):
                        return True  # another worker finished it, and what is stored now is new
                    removed = store.purge_some(project_id)
                if not removed:
                    break
                HQProject.objects.filter(pk=project_id).update(
                    purge_removed=F("purge_removed") + removed, purge_heartbeat_at=timezone.now()
                )
                if time.monotonic() >= deadline:
                    HQProject.objects.filter(pk=project_id).update(purge_heartbeat_at=None)
                    return False
            if store.alias != "default":
                _drop_computed(project_id, store.alias)
    except StoreUnavailable as exc:
        problem = (
            "Labs deleted its own copies but could not reach your database, so the rows there were not "
            f"deleted: {exc}"
        )
    _drop_computed(project_id)
    if not _still_asked_for(project_id):
        return True
    project.refresh_from_db()  # deleting the project too may have been asked for meanwhile
    if project.purge_saved_runs:
        _delete_saved_runs(project_id)
    if project.delete_after_purge:
        project.delete()
        _sweep_later(project_id)
        return True
    # Only the request that was carried out is closed: another one (delete the project too) starts a new generation.
    closed = HQProject.objects.filter(pk=project_id, data_generation=project.data_generation).update(
        purge_started_at=None,
        purge_heartbeat_at=None,
        purge_saved_runs=False,
        form_count=None if problem else 0,
        case_count=None if problem else 0,
        counted_at=None if problem else timezone.now(),
        status=HQProject.STATUS_ERROR if problem else HQProject.STATUS_ACTIVE,
        last_error=problem[:2000],
    )
    if not closed:
        return False
    _sweep_later(project_id)
    return True


# Longer than any task that computes from a project's rows may run (``tasks``: 45 minutes).
SWEEP_AFTER_SECONDS = 50 * 60


def _sweep_later(project_id: int) -> None:
    """Drop computed results once more when any report that was already reading the rows must have ended."""
    from connect_labs.hqdata.tasks import drop_computed_results

    try:
        drop_computed_results.apply_async(args=[project_id], countdown=SWEEP_AFTER_SECONDS)
    except Exception:
        logger.exception("hqdata could not queue the second sweep of project %s's results", project_id)


def sweep(project_id: int) -> None:
    """The second sweep. Results of data synced since then go too, and are simply computed again."""
    from connect_labs.hqdata.stores import StoreUnavailable, store_for

    _drop_computed(project_id)
    project = HQProject.objects.filter(pk=project_id).first()
    if project is None or project.store == HQProject.STORE_LABS:
        return
    try:
        with store_for(project).session() as store:
            _drop_computed(project_id, store.alias)
    except StoreUnavailable:
        logger.warning("hqdata could not reach project %s's database for the second sweep", project_id)


def _drop_computed(project_id: int, alias: str = "default") -> None:
    """Delete everything labs worked out from the project's rows: staged copies, pipeline and report results."""
    from connect_labs.hqdata.redirect import default_connection_is
    from connect_labs.labs.analysis.backends.sql.cache import SQLCacheManager

    if alias != "default":
        with default_connection_is(alias):
            SQLCacheManager.delete_all_cache(hq_scope_id(project_id))
        return
    SQLCacheManager.delete_all_cache(hq_scope_id(project_id))
    if hasattr(cache, "delete_pattern"):  # django-redis; the keys are ``computed.result_key``'s
        cache.delete_pattern(f"hqcomputed:{project_id}:*")


def saved_runs(project_id: int):
    """The saved runs of a project's workflow pages: the engine's run records, each with the data it froze."""
    from connect_labs.labs.synthetic.models import LabsLocalRecord

    return LabsLocalRecord.objects.filter(opportunity_id=hq_scope_id(project_id), type="workflow_run")


def _delete_saved_runs(project_id: int) -> None:
    """A large run keeps its frozen data in a record of its own, which goes first."""
    from connect_labs.labs.synthetic.models import LabsLocalRecord
    from connect_labs.workflow.run_snapshot_store import SNAPSHOT_RECORD_TYPE

    LabsLocalRecord.objects.filter(opportunity_id=hq_scope_id(project_id), type=SNAPSHOT_RECORD_TYPE).delete()
    saved_runs(project_id).delete()


def resume_stalled(now: datetime | None = None) -> int:
    """Queue again every deletion that is asked for and that no worker is on. Called by the schedule's tick."""
    now = now or timezone.now()
    stalled = HQProject.objects.filter(purge_started_at__lt=now - STALLED_AFTER).filter(
        Q(purge_heartbeat_at=None) | Q(purge_heartbeat_at__lt=now - STALLED_AFTER)
    )
    ids = list(stalled.values_list("pk", flat=True))
    for project_id in ids:
        _queue(project_id)
    return len(ids)
