"""How many forms and cases a project stores, counted in the background and kept on the project.

PostgreSQL counts by reading every row, and a project can hold millions: counting them while the project
page loaded made that page take over a minute. Pages and tools show the kept numbers and when they are from.
"""

from __future__ import annotations

import logging
from datetime import timedelta

from django.core.cache import cache
from django.utils import timezone

from connect_labs.hqdata.models import HQProject

logger = logging.getLogger(__name__)

# A project this big takes real work to count, so it is counted again at most this often.
BIG = 200_000
RECOUNT_BIG_EVERY = timedelta(hours=6)


def count_in_background(project: HQProject) -> None:
    """Queue a count when the kept numbers are missing or older than the last sync. Once, however often it is asked."""
    if project.is_purging:
        return
    if project.counted_at is None:
        if not project.sources.filter(watermark__isnull=False).exists():
            return  # nothing was ever read
    elif not (
        project.last_synced_at
        and project.last_synced_at > project.counted_at
        and timezone.now() - project.counted_at > RECOUNT_BIG_EVERY
    ):
        return
    if cache.add(f"hqdata:counting:{project.pk}:{project.data_generation}", 1, 15 * 60):
        from connect_labs.hqdata.tasks import count_project_rows

        try:
            count_project_rows.delay(project.pk)
        except Exception:  # whoever asked still gets their answer when the task queue cannot be reached
            logger.exception("could not queue the row count of project %s", project.pk)


def refresh_counts(project_id: int, *, only_if_due: bool = False) -> None:
    """Count what a project stores and keep the numbers. Never raises: a count must not fail a sync."""
    from connect_labs.hqdata.stores import store_for

    project = HQProject.objects.filter(pk=project_id).first()
    if project is None or project.is_purging:
        return
    if only_if_due and project.counted_at is not None:
        big = (project.form_count or 0) + (project.case_count or 0) > BIG
        if big and timezone.now() - project.counted_at < RECOUNT_BIG_EVERY:
            return
    try:
        with store_for(project).session() as store:
            forms = store.forms(project_id).filter(deleted_at__isnull=True).count()
            cases = store.cases(project_id).filter(deleted_at__isnull=True).count()
    except Exception:
        logger.warning("hqdata could not count the rows of project %s", project_id, exc_info=True)
        return
    # Only for the data that was counted: a deletion or a move to another database has its own answer.
    HQProject.objects.filter(pk=project_id, data_generation=project.data_generation, store=project.store).update(
        form_count=forms, case_count=cases, counted_at=timezone.now()
    )
