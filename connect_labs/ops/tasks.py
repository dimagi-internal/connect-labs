"""Timed jobs for the ops reads."""

from __future__ import annotations

from config import celery_app

from . import canopy_report


@celery_app.task(name="connect_labs.ops.tasks.report_to_canopy")
def report_to_canopy() -> dict[str, str]:
    """Send canopy labs' area manifest and its last complete weeks of area usage (``ops/canopy_report.py``).

    Weekly. Where labs is not configured as a canopy site (local, tests) it does nothing.
    """
    results = canopy_report.send(canopy_report.recent_weeks(canopy_report.WEEKS_PER_RUN))
    return {r.what: r.detail for r in results or ()}
