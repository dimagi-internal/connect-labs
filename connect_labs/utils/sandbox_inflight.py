"""One user's sandboxed render code can have only so many requests in flight on labs.

Every request the page sandbox's host makes for render code carries
``X-Labs-Sandbox-For`` (components/workflow/sandbox/host.ts). The host already caps
one FRAME at ``RATE.workflow.inFlight`` (24) requests at once, but a frame cap is per
frame: the same workflow open for fifteen opportunities is fifteen frames, and up to
360 requests in flight from one person. Each holds a Django request -- and its
database connection -- for as long as the view waits on the Connect API. That is what
paged labs-jj-rds-connections-high on 2026-12-10 11:04Z: 296 run lookups at ~6 s each
from one user's render code across 15 opportunities' pages took RDS from 33 to 154
connections in a minute (connect-labs #2769).

So the bound that matters is per USER, across frames and tabs, and only the server
can count that. This middleware keeps a per-user counter in the cache (Redis in
production) and answers 429 before the view runs once the user already has
``LABS_SANDBOX_USER_IN_FLIGHT`` sandboxed requests in flight. The default equals the
per-frame budget, so a single frame can never trip it; only many frames at once can.
``None``/0 turns it off.

What it counts: view time. A streaming response returns from ``get_response`` before
its body flows, so a stream gives its slot back when it starts -- which is right, as
the slot stands for the database connection a sync view holds while it waits.

Fails open: a cache error (django_redis IGNORE_EXCEPTIONS returns None) lets the
request through uncounted. The counter carries a TTL so a worker killed mid-request
cannot leak a slot for longer than that.
"""

from __future__ import annotations

import logging

from django.conf import settings
from django.core.cache import cache
from django.http import JsonResponse

logger = logging.getLogger(__name__)

META_KEY = "HTTP_X_LABS_SANDBOX_FOR"  # declared_reads._META_KEY
KEY_PREFIX = "sandbox-inflight"
#: Long enough to outlive any request; short enough that a leaked slot heals itself.
TTL_SECONDS = 300


def _limit() -> int:
    return int(getattr(settings, "LABS_SANDBOX_USER_IN_FLIGHT", 0) or 0)


def _acquire(key: str) -> int | None:
    """Take a slot; the in-flight count including this request, or None if uncountable."""
    try:
        cache.add(key, 0, TTL_SECONDS)
        try:
            return cache.incr(key)
        except ValueError:
            # Expired between add and incr: seed it with this request.
            cache.set(key, 1, TTL_SECONDS)
            return 1
    except Exception:  # noqa: BLE001 -- a safety cap must never fail a request
        logger.warning("sandbox in-flight counter unavailable", exc_info=True)
        return None


def _release(key: str) -> None:
    try:
        cache.decr(key)
    except ValueError:
        pass  # expired meanwhile: nothing left to give back
    except Exception:  # noqa: BLE001
        logger.warning("sandbox in-flight counter release failed", exc_info=True)


class SandboxInFlightLimitMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        limit = _limit()
        user = getattr(request, "user", None)
        if limit <= 0 or META_KEY not in request.META or user is None or not getattr(user, "is_authenticated", False):
            return self.get_response(request)

        key = f"{KEY_PREFIX}:{user.pk}"
        count = _acquire(key)
        if count is None:
            return self.get_response(request)
        if count > limit:
            _release(key)
            logger.warning(
                "sandbox in-flight cap: user %s has %s in flight (limit %s), refused %s",
                user.pk,
                count - 1,
                limit,
                request.path,
            )
            response = JsonResponse(
                {
                    "error": (
                        f"Too many requests at once from your open labs pages (limit {limit}). "
                        "Wait for some to finish, or close pages you are not using."
                    )
                },
                status=429,
            )
            response["Retry-After"] = "2"
            return response
        try:
            return self.get_response(request)
        finally:
            _release(key)
