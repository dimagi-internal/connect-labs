"""What ``data_describe(load_missing)`` and the Data page load, within a call's time budget.

Two kinds of work have no useful upper bound inside a request: reading an opportunity's visits
from Connect (minutes for a large one, or a wait of up to ten for another reader's download of
the same visits), and rebuilding a workflow's pipelines on it. Checking the clock between
opportunities cannot bound either, because one opportunity can outlast any budget: calls took
65, 116 and 598 seconds in December 2026, and the caller had given up at 60.

So the work runs in the Celery worker, and the call only WAITS for it: ``BUDGET_SECONDS`` at
most for an agent's tool call, ``PAGE_WAIT_SECONDS`` for a page, which can ask again by itself.
What is not done by then is reported as pending and carries on; the next call for the same
person and selection joins the running job instead of starting another.

One cache entry per (person, selection) is the job's whole state: which job it is, what is done,
and whether it has finished. It is also what keeps a second call from starting a second job.
It lives ``LEASE_SECONDS`` past the job's last heartbeat, so when a worker dies with the job the
entry lapses and the next call starts over. A deploy requeues the job (``acks_late``), which goes
on from what the entry says is done.

The worker loads AS THE PERSON: their stored Connect token, and their selection resolved again
(``spaces.from_request``), so somebody who lost a source loads nothing. Only ids travel through
the queue, never a token.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
import uuid

from django.core.cache import cache

from connect_labs.labs.access import scopes
from connect_labs.labs.access.scopes import Caller

logger = logging.getLogger(__name__)

#: The longest one call waits for the work before it answers with the rest pending.
BUDGET_SECONDS = 25
#: The longest a PAGE's call waits. The wait holds one of the web tier's few request threads, and
#: a page asks again until the load is done, so a long one keeps that thread for the whole load:
#: on 2026-12-31 one person's load was 26-second requests back to back, and paged
#: ``labs-jj-alb-latency-high`` (requests over 10 s). The page pauses between calls instead.
PAGE_WAIT_SECONDS = 3
POLL_SECONDS = 0.5
#: A job starts no further opportunity after this long; the next call starts a job for the rest.
#: With the task's own time limit it stays under the broker's one-hour redelivery.
JOB_SECONDS = 30 * 60
#: How long a job may wait in the queue before a call may queue another.
QUEUED_SECONDS = 15 * 60
LEASE_SECONDS = 90
HEARTBEAT_SECONDS = 20
#: A finished report waits this long for the call that collects it, then goes soon after, so
#: that asking again tries the failures again.
FINISHED_SECONDS = 10 * 60
COLLECTED_SECONDS = 5


class _Superseded(Exception):
    """Another job has taken this one's place."""


def load_missing(caller: Caller, space, *, wait_seconds: float | None = None) -> tuple[list[dict], dict | None]:
    """Load what the open ``space`` has not stored, waiting ``wait_seconds`` at most
    (``BUDGET_SECONDS`` unless given; a page gives ``PAGE_WAIT_SECONDS``).

    Returns ``(loaded, rebuilt)``: one entry per opportunity whose visits were missing
    (``loaded_visits``, ``error`` or ``pending``), and what became of the pipelines without
    current rows (``rebuilt`` / ``failed`` / ``pending``; None when there were none)."""
    from . import service

    deadline = time.monotonic() + (BUDGET_SECONDS if wait_seconds is None else wait_seconds)
    missing = service.missing_visits(space.selection.opportunities)
    stale = service.stale_pipeline_opportunities(space.selection)
    if not missing and not stale:
        return [], None
    user = caller.user or getattr(getattr(caller, "request", None), "user", None)
    if not getattr(user, "pk", None) or not service._token(caller):
        return _report(_failed(_new_state(), missing, stale, "no Connect token to load with"), missing, stale)
    key, ref = _key(user, space), _reference(space)
    state = cache.get(key)
    if state is None or (state["finished"] and not _covers(state, missing, stale)):
        state = _start(key, state, user, ref, missing, stale)
    while not state["finished"] and time.monotonic() < deadline:
        time.sleep(min(POLL_SECONDS, max(0.0, deadline - time.monotonic())))
        latest = cache.get(key)
        if latest is None:  # the job died, or another call collected its report
            break
        state = latest
    if state["finished"]:
        cache.touch(key, COLLECTED_SECONDS)
    return _report(state, missing, stale)


def _new_state() -> dict:
    return {"job": uuid.uuid4().hex, "finished": False, "visits": [], "rebuilt": [], "failed": []}


def _start(key: str, previous: dict | None, user, ref: dict, missing: list[int], stale: list[int]) -> dict:
    """Queue a job, or return the one another call has just queued."""
    from . import tasks

    state = _new_state()
    if previous is not None:
        cache.set(key, state, QUEUED_SECONDS)
    elif not cache.add(key, state, QUEUED_SECONDS):
        return cache.get(key) or state
    try:
        # At once, not on commit: the caller waits for it, and it reads nothing this request wrote.
        tasks.load_missing.delay(key, state["job"], user.pk, ref, missing, stale)
    except Exception:  # noqa: BLE001 -- a report, never a failed describe
        logger.exception("could not queue a load")
        cache.delete(key)
        return _failed(state, missing, stale, "the load could not be started; try again")
    return cache.get(key) or state


def _reference(space) -> dict:
    """The selection as ``spaces.from_request`` takes it: ids only."""
    if space.saved:
        return {"space_id": space.id, "workflow": space.through}
    return dict(space.requested)


def _key(user, space) -> str:
    # The opportunities too: a program gains some, and a saved space's sources can be updated.
    parts = json.dumps([_reference(space), sorted(space.selection.ids)], sort_keys=True, default=str)
    return f"labsdata:load:{user.pk}:{hashlib.sha256(parts.encode()).hexdigest()[:32]}"


def _done(state: dict) -> tuple[set[int], set[int]]:
    """The opportunities whose visits, and whose pipelines, the job has dealt with."""
    return (
        {v["opportunity_id"] for v in state["visits"]},
        set(state["rebuilt"]) | {f["opportunity_id"] for f in state["failed"]},
    )


def _covers(state: dict, missing: list[int], stale: list[int]) -> bool:
    visits, pipelines = _done(state)
    return set(missing) <= visits and set(stale) <= pipelines


def _failed(state: dict, missing: list[int], stale: list[int], error: str) -> dict:
    """``state`` finished, with everything it had not dealt with failed for the same reason."""
    visits, pipelines = _done(state)
    return {
        **state,
        "finished": True,
        "visits": state["visits"] + [{"opportunity_id": o, "error": error} for o in missing if o not in visits],
        "failed": state["failed"] + [{"opportunity_id": o, "error": error} for o in stale if o not in pipelines],
    }


def _report(state: dict, missing: list[int], stale: list[int]) -> tuple[list[dict], dict | None]:
    visits, pipelines = _done(state)
    loaded = [v for v in state["visits"] if v["opportunity_id"] in missing]
    loaded += [{"opportunity_id": o, "pending": True} for o in missing if o not in visits]
    if not stale:
        return loaded, None
    pending = [o for o in stale if o not in pipelines]
    return loaded, {
        "rebuilt": [o for o in state["rebuilt"] if o in stale],
        "failed": [f for f in state["failed"] if f["opportunity_id"] in stale],
        "pending": pending,
        **({"refresh_queued": True} if pending else {}),
    }


class _Heartbeat(threading.Thread):
    """Keeps the job's entry alive while one opportunity takes minutes."""

    def __init__(self, key: str):
        super().__init__(name="labsdata-load-heartbeat", daemon=True)
        self.key, self._stopped = key, threading.Event()

    def run(self):
        while not self._stopped.wait(HEARTBEAT_SECONDS):
            try:
                cache.touch(self.key, LEASE_SECONDS)
            except Exception:  # noqa: BLE001 -- a missed beat is recoverable
                logger.warning("load heartbeat failed", exc_info=True)

    def stop(self):
        self._stopped.set()
        self.join(timeout=5)


def run(key: str, job: str, user_id: int, ref: dict, missing: list[int], stale: list[int]) -> dict:
    """The job (``tasks.load_missing``): load the visits, then rebuild the pipelines, keeping the
    entry up to date after each opportunity. Safe to run again: it goes on from the entry."""
    state = cache.get(key) or {**_new_state(), "job": job}
    if state["job"] != job or state["finished"]:
        return {"skipped": "superseded" if state["job"] != job else "finished"}

    def save(ttl: int = LEASE_SECONDS) -> None:
        current = cache.get(key)
        if current is not None and current["job"] != job:
            raise _Superseded
        cache.set(key, state, ttl)

    save()
    beat = _Heartbeat(key)
    beat.start()
    try:
        _work(state, save, user_id, ref, missing, stale)
    except _Superseded:
        return {"skipped": "superseded"}
    except Exception as e:  # noqa: BLE001 -- the waiting call must hear it
        logger.warning("load of missing data failed", exc_info=True)
        state = _failed(state, missing, stale, str(e)[:200])
    finally:
        beat.stop()
    state["finished"] = True
    try:
        save(FINISHED_SECONDS)
    except _Superseded:
        return {"skipped": "superseded"}
    return {"visits": len(state["visits"]), "rebuilt": len(state["rebuilt"]), "failed": len(state["failed"])}


def _work(state: dict, save, user_id: int, ref: dict, missing: list[int], stale: list[int]) -> None:
    from django.contrib.auth import get_user_model

    from connect_labs.labs.integrations.ocs.ocs_tokens import mcp_caller

    from . import pipelines, service, spaces

    started = time.monotonic()
    user = get_user_model().objects.get(pk=user_id, is_active=True)

    def visits_done(entry: dict) -> None:
        state["visits"].append(entry)
        save()

    def pipelines_done(report: dict) -> None:
        state["rebuilt"], state["failed"] = before["rebuilt"] + report["rebuilt"], before["failed"] + report["failed"]
        save()

    # The audit trail names the person already: a task is attributed to whoever queued it.
    with mcp_caller(user):
        caller = Caller(user=user, access_token=scopes._token_for(user))
        opened = spaces.from_request(caller, **ref)
        visits, rebuilt = _done(state)
        todo = [o for o in opened.selection.opportunities if o.id in set(missing) - visits]
        service.warm(caller, todo, budget_seconds=JOB_SECONDS, on_done=visits_done)
        before = {"rebuilt": list(state["rebuilt"]), "failed": list(state["failed"])}
        held = set(opened.selection.ids)
        left = JOB_SECONDS - (time.monotonic() - started)
        if left > 0:
            pipelines.refill(
                caller,
                opened.selection,
                [o for o in stale if o in held and o not in rebuilt],
                budget_seconds=left,
                on_done=pipelines_done,
            )
