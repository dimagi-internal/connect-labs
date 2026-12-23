"""The scheduled try of every AI call."""

import logging

from config import celery_app
from connect_labs.ai import checks
from connect_labs.messaging.canopy_bridge import conf

logger = logging.getLogger(__name__)


@celery_app.task(ignore_result=True, soft_time_limit=300)
def check_ai_calls():
    """Try every AI call as it is set up (`checks`), so a dead route is known before a person meets it."""
    if not conf.site_configured():
        return
    for result in checks.check_all():
        if result["passed"]:
            logger.info("ai check: %(use)s via %(via)s: passed in %(seconds)ss: %(said)s", result)
        else:
            logger.error("ai check: %(use)s via %(via)s: FAILED after %(seconds)ss: %(said)s", result)
