"""Celery tasks for the Data page: de-identified exports, dictionary scans, kept-table builds,
loads of missing data, and the upkeep of spaces someone is working in."""

from __future__ import annotations

from config import celery_app


@celery_app.task(acks_late=True)
def build_space_export(export_id: int) -> None:
    from .exports import build

    build(export_id)


@celery_app.task
def sweep_space_exports() -> int:
    from .exports import sweep

    return sweep()


@celery_app.task(acks_late=True)
def scan_dictionary(dictionary_id: int) -> None:
    from .dictionary import run_scan

    run_scan(dictionary_id)


@celery_app.task(acks_late=True)
def build_kept_table(table_id: int) -> None:
    from .kept import run_build

    run_build(table_id)


@celery_app.task(acks_late=True, soft_time_limit=50 * 60, time_limit=55 * 60)
def load_missing(key: str, job: str, user_id: int, ref: dict, missing: list[int], stale: list[int]) -> dict:
    from .loads import run

    return run(key, job, user_id, ref, missing, stale)


@celery_app.task
def space_upkeep() -> int:
    """Beat: delete the rows of saved tables past their sources' expiry, then queue one upkeep
    per held data space."""
    from .kept import purge_expired
    from .upkeep import run_all

    purge_expired()
    return len(run_all())


@celery_app.task(acks_late=True, soft_time_limit=8 * 60, time_limit=9 * 60)
def upkeep_space(space_id: int) -> dict:
    from .upkeep import run

    return run(space_id)
