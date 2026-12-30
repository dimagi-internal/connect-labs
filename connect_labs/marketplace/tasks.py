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


@celery_app.task(name="connect_labs.marketplace.tasks.refresh_open_rounds")
def refresh_open_rounds() -> dict:
    """Re-read the rounds still taking applications, between the daily full import.

    A round in its last weeks takes dozens of submissions a day, and a day's wait
    meant the round page and its goals lagged what the team saw in the form. Only
    open rounds are read (a closed one does not change), and with none open this
    does nothing. Another import already running is not an error: it is skipped.
    """
    from connect_labs.marketplace import queries
    from connect_labs.marketplace.importer import ImportFailed, run_import

    if not queries.open_rounds().exists():
        return {"skipped": "no open rounds"}
    try:
        result = run_import(eoi_rounds=True, open_only=True)
    except ImportFailed as exc:
        if exc.code == "IMPORT_IN_PROGRESS":
            return {"skipped": "another import is running"}
        raise
    rounds = result.get("rounds") or {}
    return {"rounds": rounds.get("selected", []), "warnings": rounds.get("intake_warnings", [])}


@celery_app.task(
    name="connect_labs.marketplace.tasks.run_credibility", soft_time_limit=3 * 60 * 60, time_limit=3 * 60 * 60 + 120
)
def run_credibility(user_id: int, solicitation_id: int, replace: bool = False) -> dict:
    """Score a round's follow-up applicants on Capability and Quality, as the person who asked.

    Safe to run twice: an applicant already scored on the rubric as it stands is skipped unless `replace`.
    """
    from django.core.exceptions import PermissionDenied

    from connect_labs.marketplace import credibility
    from connect_labs.solicitations.local_models import Solicitation
    from connect_labs.users.models import User

    user = User.objects.filter(pk=user_id).first()
    round_ = Solicitation.objects.filter(pk=solicitation_id).first()
    if user is None or round_ is None:
        return {"error": "no such user or round"}
    try:
        result = credibility.run(user, round_, replace=replace)
    except (PermissionDenied, ValueError) as e:
        return {"error": str(e)}
    return {k: (len(v) if isinstance(v, list) else v) for k, v in result.items()}
