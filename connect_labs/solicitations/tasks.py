"""Celery entry points for solicitations."""

from __future__ import annotations

import logging
import time

from config import celery_app

logger = logging.getLogger(__name__)

#: How often, and how far apart, the button's run asks Connect again when its org list did not answer.
MEMBERSHIP_RETRIES = 3
MEMBERSHIP_RETRY_SECONDS = 60


@celery_app.task(bind=True, name="connect_labs.solicitations.tasks.run_ai_review")
def run_ai_review(self, user_id: int, solicitation_id: int, demonstration: bool = False, replace: bool = False):
    """The Labs AI review of a call, queued by its Review tab's button: runs as the person who pressed it.

    Safe to run twice: responses that already have an AI review are skipped unless `replace`.
    When Connect's org list does not answer, so whether they manage the call is unknown, it
    tries again a minute later, a few times, and then reports a retryable error -- never
    "no such call" (connect-labs#3583).
    """
    from connect_labs.solicitations import ai_review
    from connect_labs.users.models import User

    user = User.objects.filter(pk=user_id).first()
    if user is None:
        return {"error": "no such user"}
    try:
        call = ai_review.find_call(user, solicitation_id=solicitation_id)
        return ai_review.run(user, call, demonstration=demonstration, replace=replace)
    except ai_review.MembershipUnknown as e:
        if self.request.retries < MEMBERSHIP_RETRIES:
            raise self.retry(countdown=MEMBERSHIP_RETRY_SECONDS, max_retries=MEMBERSHIP_RETRIES) from e
        return {"error": str(e), "code": "UPSTREAM_ERROR", "retryable": True}
    except (ai_review.NoSuchCall, ValueError) as e:
        return {"error": str(e)}


#: The nightly run starts no new country after this long; the next night goes on from there.
PREPARE_PLACES_SECONDS = 30 * 60


@celery_app.task(name="connect_labs.solicitations.tasks.prepare_place_lists", ignore_result=True)
def prepare_place_lists(max_seconds: int = PREPARE_PLACES_SECONDS):
    """Build the place list of every country organisations work in, so nobody waits for it.

    The first person to open a country in the area picker used to: up to ten seconds. A list
    built in the last week costs two cache calls, so most runs are short.
    """
    from connect_labs.microplans.core import place_index
    from connect_labs.solicitations.geography import countries_worked_in

    started = time.monotonic()
    done = {"ready": 0, "built": 0, "failed": 0, "left": 0}
    for iso3 in countries_worked_in():
        if time.monotonic() - started > max_seconds:
            done["left"] += 1
            continue
        try:
            done[place_index.prepare(iso3)] += 1
        except Exception:  # noqa: BLE001 -- one country's failure must not stop the others
            logger.exception("place lists: could not prepare %s", iso3)
            done["failed"] += 1
    logger.info("place lists: %s", done)
    return done
