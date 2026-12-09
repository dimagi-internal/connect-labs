"""Celery entry points for solicitations."""

from __future__ import annotations

from config import celery_app


@celery_app.task(name="connect_labs.solicitations.tasks.run_ai_review")
def run_ai_review(user_id: int, solicitation_id: int, demonstration: bool = False, replace: bool = False) -> dict:
    """The Labs AI review of a call, queued by its Review tab's button: runs as the person who pressed it.

    Safe to run twice: responses that already have an AI review are skipped unless `replace`.
    """
    from connect_labs.solicitations import ai_review
    from connect_labs.users.models import User

    user = User.objects.filter(pk=user_id).first()
    if user is None:
        return {"error": "no such user"}
    try:
        call = ai_review.find_call(user, solicitation_id=solicitation_id)
        return ai_review.run(user, call, demonstration=demonstration, replace=replace)
    except (ai_review.NoSuchCall, ValueError) as e:
        return {"error": str(e)}
