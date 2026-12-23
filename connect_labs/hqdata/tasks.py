"""The schedule for CommCare project sync. The sync itself is a durable job (``jobs.py``)."""

from __future__ import annotations

import logging
from datetime import timedelta

from django.utils import timezone

from config import celery_app
from connect_labs.hqdata.alerts import stale_projects
from connect_labs.hqdata.jobs import queue_sync
from connect_labs.hqdata.models import HQProject, HQSyncRun
from connect_labs.hqdata.projects import Refused
from connect_labs.hqdata.purge import resume_stalled
from connect_labs.hqdata.sync import reap_interrupted_runs

logger = logging.getLogger(__name__)

# A project whose last sync failed is tried again at this pace, not on every tick of the schedule.
RETRY_AFTER_FAILURE = timedelta(minutes=15)


@celery_app.task(name="connect_labs.hqdata.tasks.sync_due_projects")
def sync_due_projects() -> dict:
    """Beat entry (every 5 minutes): queue a sync job for each persistent project that is due.

    Also closes the history of runs a stopped worker left unfinished, and carries on a deletion of stored
    data that lost its worker. A project that already has a
    sync queued or running is left alone (``queue_sync`` dedupes), so a long first read, which runs as
    a chain of jobs, is never doubled up.
    """
    now = timezone.now()
    reaped = reap_interrupted_runs(now)
    resume_stalled(now)
    queued = skipped = 0
    for project in HQProject.objects.filter(storage_mode=HQProject.STORAGE_PERSISTENT).exclude(
        status__in=[HQProject.STATUS_PAUSED, HQProject.STATUS_NEEDS_REAUTH]
    ):
        if not project.sync_due(now):
            continue
        if (
            project.status == HQProject.STATUS_ERROR
            and HQSyncRun.objects.filter(source__project=project, started_at__gt=now - RETRY_AFTER_FAILURE).exists()
        ):
            skipped += 1
            continue
        try:
            reply = queue_sync(project, actor="scheduler")
        except Refused as exc:
            logger.warning("hqdata: could not queue a sync of project %s: %s", project.pk, exc)
            skipped += 1
            continue
        if not reply.get("already_running"):
            queued += 1
    return {"queued": queued, "skipped": skipped, "reaped": reaped, "stale": len(stale_projects(now))}


@celery_app.task(name="connect_labs.hqdata.tasks.purge_project_data", soft_time_limit=40 * 60, time_limit=45 * 60)
def purge_project_data(project_id: int) -> None:
    """Delete a project's stored data in the background, a stretch at a time (``purge.run``)."""
    from connect_labs.hqdata import purge

    if not purge.run(project_id):
        purge_project_data.delay(project_id)


@celery_app.task(name="connect_labs.hqdata.tasks.drop_computed_results")
def drop_computed_results(project_id: int) -> None:
    """The second sweep after a deletion (``purge.sweep``)."""
    from connect_labs.hqdata import purge

    purge.sweep(project_id)


@celery_app.task(name="connect_labs.hqdata.tasks.count_project_rows", soft_time_limit=15 * 60, time_limit=20 * 60)
def count_project_rows(project_id: int) -> None:
    """Count what a project stores, for its page (``counts``)."""
    from connect_labs.hqdata.counts import refresh_counts

    refresh_counts(project_id)


@celery_app.task(name="connect_labs.hqdata.tasks.fill_computed_source", soft_time_limit=40 * 60, time_limit=45 * 60)
def fill_computed_source(project_id: int, user_id: int, name: str, params: dict, token: str) -> None:
    """Compute one slow computed source of a project as the person who asked, keeping it (``computed.fill``)."""
    from django.contrib.auth import get_user_model

    from connect_labs.hqdata import computed

    project = HQProject.objects.get(pk=project_id)
    user = get_user_model().objects.get(pk=user_id)
    computed.fill(user, project, name, params, token)


@celery_app.task(name="connect_labs.hqdata.tasks.catch_up_pipeline", soft_time_limit=40 * 60, time_limit=45 * 60)
def catch_up_pipeline(
    project_id: int, user_id: int, schema: dict, pipeline_id, reset: bool, token: str, raw_only: bool = False
) -> None:
    """One part of bringing a large project pipeline up to date, as the person who read it (``catchup.run``)."""
    from django.contrib.auth import get_user_model

    from connect_labs.hqdata import catchup

    project = HQProject.objects.get(pk=project_id)
    user = get_user_model().objects.get(pk=user_id)
    catchup.run(user, project, schema, pipeline_id, reset, token, raw_only)
