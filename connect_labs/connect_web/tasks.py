"""Connect Web's timed job: the journey check (`journey.py`), every six hours (CELERY_BEAT_SCHEDULE)."""

from __future__ import annotations

import logging

from config import celery_app

logger = logging.getLogger(__name__)


@celery_app.task(name="connect_labs.connect_web.tasks.journey_check", soft_time_limit=15 * 60, time_limit=16 * 60)
def journey_check() -> str:
    """Run the non-submitting journey as the configured pool worker; record it and alert on failure.

    A failure is an ERROR log line (`journey.alert`), which Sentry reports. A run skipped because
    someone holds the worker is a warning: it is not a regression.
    """
    from . import journey

    result = journey.run(submit=False)
    journey.record(result, trigger="schedule")
    journey.alert(result)
    return result.status
