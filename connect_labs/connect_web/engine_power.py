"""Formplayer sleeps when nobody is filling in forms, and labs wakes it (docs/ON_DEMAND_COMPUTE.md).

Formplayer has no public address, so nobody opens it directly: labs is its only visitor. When a
call finds it asleep, `starting` asks its waker (`canopy_sdk.ondemand.WakeOnVisit`) to start it
and says so with ``ENGINE_STARTING``; the player waits and sends the same request again (api.ts).
Labs' own background work asks `is_awake` first and leaves it asleep.

``CONNECT_WEB_FORMPLAYER_WAKER`` names the waker's function. Empty: Formplayer is always on, and
everything here steps aside.
"""

from __future__ import annotations

import contextlib
import logging
from functools import lru_cache

from canopy_sdk.ondemand import OnDemandError, WakeOnVisit
from django.conf import settings

from .errors import ENGINE_STARTING, FormplayerError

logger = logging.getLogger(__name__)

#: Longer than a start has ever taken; the waker's own alarm covers a start that fails.
START_TIMEOUT = 5 * 60


@lru_cache(maxsize=2)
def _client(function_name: str, region: str) -> WakeOnVisit:
    return WakeOnVisit(function_name, region)


def _waker() -> WakeOnVisit | None:
    name = getattr(settings, "CONNECT_WEB_FORMPLAYER_WAKER", "")
    return _client(name, settings.LABS_AWS_DEFAULT_REGION) if name else None


def about(seconds: int) -> str:
    minutes = max(1, round(seconds / 60))
    return "about a minute" if minutes == 1 else f"about {minutes} minutes"


def starting(by: str = "labs") -> FormplayerError | None:
    """Called when Formplayer could not be reached. If it sleeps, wake it and return the error that says so.

    None when it is not asleep: it is always on, it is running and broken, or its waker can't be
    asked. The caller then reports the failure it saw.
    """
    waker = _waker()
    if waker is None:
        return None
    try:
        status = waker.wake(by)
    except OnDemandError as exc:
        logger.error("connect_web: Formplayer can't be reached, and neither can its waker: %s", exc)
        return None
    if status["ready"]:
        return None
    return FormplayerError(
        f"Forms are starting. This usually takes {about(status['usual_s'])}.", error_code=ENGINE_STARTING
    )


def is_awake() -> bool:
    """Whether background work may call Formplayer without waking it. True when that can't be told."""
    waker = _waker()
    if waker is None:
        return True
    try:
        return waker.status()["ready"]
    except OnDemandError as exc:
        logger.warning("connect_web: Formplayer's waker can't be asked: %s", exc)
        return True


@contextlib.contextmanager
def held(by: str, minutes: int):
    """Formplayer started, ready and kept awake for the block.

    If it does not start that is logged and the block runs anyway: its own calls then fail and say so.
    """
    waker = _waker()
    if waker is None:
        yield
        return
    try:
        waker.hold(by, minutes)
        waker.wait_until_ready(START_TIMEOUT)
    except OnDemandError as exc:
        logger.error("connect_web: Formplayer did not start for %s: %s", by, exc)
    try:
        yield
    finally:
        try:
            waker.release(by)
        except OnDemandError as exc:  # the hold ends by itself after its minutes
            logger.warning("connect_web: could not release Formplayer (%s): %s", by, exc)
