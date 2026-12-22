"""Timed jobs for the ops reads."""

from __future__ import annotations

from datetime import date

from config import celery_app

from . import canopy_report


@celery_app.task(name="connect_labs.ops.tasks.report_to_canopy")
def report_to_canopy() -> dict[str, str]:
    """Send canopy labs' area manifest and its last complete weeks of area usage (``ops/canopy_report.py``).

    Weekly. Where labs is not configured as a canopy site (local, tests) it does nothing.
    """
    results = canopy_report.send(canopy_report.recent_weeks(canopy_report.WEEKS_PER_RUN))
    return {r.what: r.detail for r in results or ()}


@celery_app.task(bind=True, name="connect_labs.ops.tasks.send_weeks_to_canopy")
def send_weeks_to_canopy(self, weeks: list[str]) -> dict[str, str]:
    """Send the manifest and ``weeks`` (Mondays), as asked for at Labs Admin (``canopy_report.queue``)."""
    try:
        results = canopy_report.send([date.fromisoformat(week) for week in weeks])
    finally:
        canopy_report.finished(self.request.id)
    return {r.what: r.detail for r in results or ()}
