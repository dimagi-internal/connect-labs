"""Celery entry points for the marketplace."""

from __future__ import annotations

from config import celery_app


@celery_app.task(name="connect_labs.marketplace.tasks.warm_network")
def warm_network() -> int:
    """Recompute the network page's delivery answer before its cache lapses.

    It aggregates the whole pulse spine, which is seconds of work; on a timer
    that runs inside the cache's lifetime, a person clicking a filter never
    waits on it. Returns how many delivering partners it found.
    """
    from connect_labs.marketplace import queries

    # The program page's money figures ride the same timer (see queries._shared).
    queries.committed_by_program(refresh=True)
    queries.fixed_costs_by_program(refresh=True)
    return len(queries.spine_first_service(refresh=True))


@celery_app.task(name="connect_labs.marketplace.tasks.classify_area_choices")
def classify_area_choices(solicitation_id: int) -> dict:
    """Label a round's "how did you choose your areas" answers that are new or changed.

    One run per round at a time: a second queued while one runs returns at once,
    and the first picks up everything stale when it reads the round.
    """
    from django.core.cache import cache

    from connect_labs.marketplace import area_choice
    from connect_labs.solicitations.local_models import Solicitation

    round_ = Solicitation.objects.filter(pk=solicitation_id).first()
    if round_ is None:
        return {"skipped": "no such round"}
    lock = f"marketplace:area-choice:{solicitation_id}"
    if not cache.add(lock, 1, timeout=60 * 60):
        return {"slug": round_.slug, "skipped": "already running"}
    try:
        return area_choice.classify_round(round_)
    finally:
        cache.delete(lock)
