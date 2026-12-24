"""Celery entry points for Connect Web.

`journey_check`: the journey check (`journey.py`), every six hours (CELERY_BEAT_SCHEDULE).

`warm_cards_task`: queued by the Inbox's poll, fetches a worker's recent card pages into the cache
(as ciphertext) so a conversation shows its cards at once.

`warm_player_task`: queued by a checkout and by an opportunity page (`service.schedule_player_warm`),
resolves what the player's first navigation needs (`formplayer.warm_player`) so the worker's first
tap on an app does not wait on Connect, HQ and a restore.

The rest keep Formplayer's shared build cache warm.

Formplayer (patch 0010) installs each app build once into a shared template and copies it for
every worker; `formplayer.warm_app` asks it to build that template before anyone opens the build,
so a worker's first open costs only their restore. Two triggers:

* `warm_app_task`: queued by `formplayer.schedule_warm` the first time labs resolves a newly
  released build (once per build per day).
* `warm_seen_apps`: hourly (``CELERY_BEAT_SCHEDULE["connect-web-warm-apps"]``), for the apps of
  the active opportunities workers' lists showed in the last two weeks (`cache.seen_apps`), at most
  `MAX_BEAT_APPS`. A restarted or redeployed Formplayer starts with an empty disk, and this refills
  it. A build that already has a template costs Formplayer milliseconds.

Both tolerate a Formplayer without the endpoint (``supported=False``) and never raise on an app
error: warming is an optimisation, and the worker's own first open installs the build anyway.
"""

from __future__ import annotations

import logging
from datetime import timedelta
from urllib.parse import urlsplit

from config import celery_app

logger = logging.getLogger(__name__)

#: The most apps one beat run warms (sequentially: a cold build is ~10 s of Formplayer's time).
MAX_BEAT_APPS = 40


@celery_app.task(name="connect_labs.connect_web.tasks.warm_app_task", ignore_result=True, soft_time_limit=300)
def warm_app_task(hq_base: str, domain: str, build_id: str) -> str:
    from . import cache as lcache
    from . import engine_power, formplayer
    from .errors import FormplayerError

    if not engine_power.is_awake():  # not worth starting it for: the hourly beat or the first open installs it
        lcache.unclaim_warm(urlsplit(hq_base).netloc, domain, build_id)
        return "asleep"
    try:
        return formplayer.warm_app(hq_base, domain, build_id).status
    except FormplayerError as exc:
        logger.info("connect_web warm_app_task: %s", exc)
        return "unreachable"


def warm_apps(apps: list[tuple[str, str, str]], *, limit: int = MAX_BEAT_APPS) -> list[dict]:
    """Resolve each app's released build and warm it. One row per app, for the command and the beat.

    ``{"hq_base", "domain", "cc_app_id", "build_id", "status", "template", "ms"}``; ``status`` is
    the warm's answer, ``no_build`` (nothing released), ``hq_error``, ``unsupported`` (an old
    Formplayer: the run stops there, the rest would say the same) or ``unreachable``.
    """
    from . import formplayer
    from .errors import NO_RELEASED_BUILD, FormplayerError, HQError

    rows = []
    for hq_base, domain, cc_app_id in apps[:limit]:
        row = {"hq_base": hq_base, "domain": domain, "cc_app_id": cc_app_id, "build_id": None}
        rows.append(row)
        try:
            build_id = formplayer.resolve_build_id(hq_base, domain, cc_app_id, warm=False)
        except HQError as exc:
            row["status"] = "no_build" if exc.error_code == NO_RELEASED_BUILD else "hq_error"
            continue
        row["build_id"] = build_id
        try:
            result = formplayer.warm_app(hq_base, domain, build_id)
        except FormplayerError:
            row["status"] = "unreachable"
            break
        if not result.supported:
            row["status"] = "unsupported"
            break
        row.update(status=result.status, template=result.template, ms=result.ms)
    return rows


@celery_app.task(name="connect_labs.connect_web.tasks.warm_seen_apps", ignore_result=True, soft_time_limit=1500)
def warm_seen_apps() -> int:
    """Warm every app workers can see (bounded). Returns how many builds Formplayer had to install."""
    from django.conf import settings

    from . import cache as lcache
    from . import engine_power, formplayer

    if not getattr(settings, "CONNECT_WEB_WARM_APPS", True) or not formplayer.is_configured():
        return 0
    if not engine_power.is_awake():
        return 0
    rows = warm_apps(lcache.seen_apps())
    built = sum(1 for r in rows if r.get("template") == "built")
    logger.info("connect_web warm_seen_apps: %d app(s), %d built", len(rows), built)
    return built


@celery_app.task(name="connect_labs.connect_web.tasks.journey_check", soft_time_limit=15 * 60, time_limit=16 * 60)
def journey_check() -> str:
    """Run the non-submitting journey as the configured pool worker; record it and alert on failure.

    A failure is an ERROR log line (`journey.alert`), which Sentry reports. A run skipped because
    someone holds the worker is a warning: it is not a regression.

    A sleeping Formplayer is woken for this once a day, which also proves that it wakes; the other
    runs leave it asleep (``asleep``, not recorded).
    """
    from . import engine_power, journey

    if journey.checked_within(timedelta(hours=23)) and not engine_power.is_awake():
        return "asleep"
    with engine_power.held("journey-check", minutes=20):
        result = journey.run()
    journey.record(result, trigger="schedule")
    journey.alert(result)
    return result.status


@celery_app.task(name="connect_labs.connect_web.tasks.warm_cards_task", ignore_result=True, soft_time_limit=120)
def warm_cards_task(session_id: int) -> int:
    """Cache the ciphertext of a checked-out worker's recent card pages (`messaging.warm_cards`).

    Queued by the Inbox's poll (`messaging.schedule_card_warm`). A session released or ended before
    the task runs is skipped; one that ends mid-run stops it. Returns how many pages it fetched.
    """
    from . import messaging
    from .models import WorkerSession

    session = WorkerSession.objects.filter(pk=session_id, ended_at__isnull=True).select_related("pool_worker").first()
    if session is None:
        return 0
    return messaging.warm_cards(session)


@celery_app.task(name="connect_labs.connect_web.tasks.sync_messages_task", ignore_result=True, soft_time_limit=60)
def sync_messages_task(session_id: int) -> bool:
    """Fetch what connect-id has for a checked-out worker (`messaging.sync`), queued by `messaging.schedule_sync`.

    The poll that queued it already holds the throttle, so this sync is forced. A session released
    or ended before the task runs is skipped; a connect-id failure is logged (the next poll tries again).
    """
    from . import messaging
    from .errors import ConnectWebError
    from .models import WorkerSession

    session = WorkerSession.objects.filter(pk=session_id, ended_at__isnull=True).select_related("pool_worker").first()
    if session is None:
        return False
    from . import cache

    try:
        synced = messaging.sync(session, force=True)
    except ConnectWebError as exc:
        logger.info("connect_web sync_messages_task: %s", exc)
        cache.set_sync_failed(session.pool_worker, exc.user_message)
        return False
    cache.clear_sync_failed(session.pool_worker)
    return synced


@celery_app.task(
    bind=True,
    name="connect_labs.connect_web.tasks.warm_player_task",
    ignore_result=True,
    soft_time_limit=180,
    max_retries=12,
    default_retry_delay=15,
)
def warm_player_task(self, session_id: int, opportunity_id: str | None = None) -> int:
    """Warm the player for a checked-out worker (`formplayer.warm_player`). Returns how many apps are ready.

    A session released or ended before the task runs is skipped; a Connect, HQ or engine failure
    is logged and ends the run (the worker's own tap does the work then). A sleeping Formplayer has
    been woken by the attempt, while the worker is still choosing; this tries again until it is up.
    """
    from . import formplayer
    from .errors import ENGINE_STARTING, ConnectWebError
    from .models import WorkerSession

    session = WorkerSession.objects.filter(pk=session_id, ended_at__isnull=True).select_related("pool_worker").first()
    if session is None:
        return 0
    try:
        ready = formplayer.warm_player(session, opportunity_id)
    except ConnectWebError as exc:
        logger.info("connect_web warm_player_task: worker %s: %s", session.pool_worker_id, exc.error_code or exc)
        if exc.error_code == ENGINE_STARTING and self.request.retries < self.max_retries:
            raise self.retry()
        return 0
    logger.info("connect_web warm_player_task: worker %s, %d app(s) ready", session.pool_worker_id, ready)
    return ready
