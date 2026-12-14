"""Celery entry points for solicitations."""

from __future__ import annotations

from config import celery_app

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
