"""Filling a cold cache off the request: the one protocol every reader shares.

**A read answers from the cache, or it says a fill is under way. It never fills.** A cold
cache on a big opportunity takes minutes to fill and pins a CPU while it does. Run inside
a web request, that work outlives the viewer and competes with every other request on a
1-vCPU task: on 2026-11-03 two viewers of one report held a web task at 100% for most of
17 minutes (#2810). The protocol:

    the endpoint  claims the slot and queues a Celery task, then answers 202
                  `{status: "warming", message, progress, elapsed_seconds, retry_after_ms}`
    the task      fills the cache, says what it is doing, leaves an outcome
    the client    asks again until the answer stops being 202
                  (components/workflow/warming.ts, used by the runner, and by the sandbox
                  host for every read a render makes, so no render has to know)

A slot is one fill. Concurrent readers share it: the first claims it, the rest watch.

`progress` is `TaskProgress` (static/js/task-progress.ts), from the same
`build_task_progress` that translates a Celery job's state, so a fill and a job say the
same thing in the same fields. It lives here rather than in Celery's result backend
because a reader joins a fill by what it fills, and may arrive before the task has started.

**A dead worker cannot strand a reader.** A running task's claim is short and kept alive
by a heartbeat, so a task killed by a deploy loses its claim within minutes and the next
poll starts a new one. A claim that has not started yet lasts longer, because it may be
waiting its turn on a busy worker.

**An outcome breaks the loop.** A fill can finish and leave the reader's data still
missing: one export failed, or an opportunity really has no visits. An endpoint that
simply warmed again would poll forever, so a finished slot keeps its outcome for a while
and the endpoint answers from it. Reading a failure with `take_outcome` spends it, so
that the reader's Retry really does try again.

Design: docs/superpowers/specs/2026-11-03-one-loading-path-design.md
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from celery.exceptions import SoftTimeLimitExceeded
from django.core.cache import cache
from django.http import JsonResponse

from connect_labs.labs.analysis.sse_streaming import build_task_progress

logger = logging.getLogger(__name__)

# How long a claim survives before a worker picks the task up.
QUEUED_SECONDS = 10 * 60
# How long a started task's claim survives without a heartbeat...
RUNNING_SECONDS = 3 * 60
# ...and how often the heartbeat renews it.
HEARTBEAT_SECONDS = 30
OUTCOME_SECONDS = 10 * 60
RETRY_AFTER_MS = 5000
# A started fill leaves a mark that only its own `finish` removes. A later claim that finds the
# mark still there knows that fill died part way (a deploy, a worker killed for memory) and never
# said so. Without this the next poll queued the same fill again, silently, from the start: seen
# live on 8 Dec 2026, a 30-minute load that began again at "first load" with no error.
LIVE_SECONDS = 6 * 60 * 60
# How many such deaths in LOST_WINDOW_SECONDS are retried before readers are told instead.
MAX_LOST_RUNS = 2
LOST_WINDOW_SECONDS = 60 * 60


def failure_words(exc: BaseException) -> str:
    """What a reader is told of an exception that ended a fill or a build. Celery's own text for one stopped
    by its time limit is "SoftTimeLimitExceeded()"."""
    cause: BaseException | None = exc
    seen: set[int] = set()
    while cause is not None and id(cause) not in seen:
        seen.add(id(cause))
        if isinstance(cause, SoftTimeLimitExceeded):
            return "it took longer than Labs allows, so it was stopped."
        cause = cause.__cause__ or cause.__context__
    return str(exc) or type(exc).__name__


class WarmSlot:
    """One background fill of one cache, keyed by what it fills."""

    def __init__(self, key: str, token: str | None = None):
        """`token` is the claim a task was queued with (`queue_once`). Without one, the
        slot acts for whichever fill holds it."""
        self.key = key
        self.outcome_key = key + ":outcome"
        self.cold_key = key + ":cold"
        self.live_key = key + ":live"
        self.lost_key = key + ":lost"
        self.token = token

    def claim(self, **details: Any) -> str | None:
        """Take the slot, and return its token. None means a fill is already under way.
        `details` stay on the claim, for a reader deciding whether this fill is its own."""
        token = uuid.uuid4().hex
        taken = cache.add(
            self.key,
            {**details, "token": token, "message": None, "started_at": time.time(), "running": False},
            QUEUED_SECONDS,
        )
        if not taken:
            return None
        refusal = self._after_lost_runs()
        if refusal is not None:
            cache.delete(self.key)
            cache.set(self.outcome_key, {"error": refusal, "code": "fill_lost"}, OUTCOME_SECONDS)
            return None
        self.token = token
        return token

    def _after_lost_runs(self) -> str | None:
        """Count a fill that started and never finished; past MAX_LOST_RUNS, why not to start another."""
        previous = cache.get(self.live_key)
        if not (isinstance(previous, dict) and previous.get("running")):
            return None
        cache.delete(self.live_key)
        cache.add(self.lost_key, 0, LOST_WINDOW_SECONDS)
        try:
            lost = cache.incr(self.lost_key)
        except ValueError:  # the count lapsed between the two calls
            cache.set(self.lost_key, 1, LOST_WINDOW_SECONDS)
            lost = 1
        logger.warning("warm fill %s stopped without finishing (%s in the last hour)", self.key, lost)
        if lost <= MAX_LOST_RUNS:
            return None
        # Kept marked as lost, so every claim in the window is refused until the count lapses.
        cache.set(self.live_key, previous, LIVE_SECONDS)
        return (
            f"The background load stopped {lost} times without finishing (the worker was restarted or ran "
            "out of memory). It is not started again for up to an hour. Reload then, or tell the Labs team."
        )

    def queue_once(self, enqueue: Callable[[str], Any], **details: Any) -> None:
        """Have `enqueue(token)` queue the fill, if no fill is under way yet.

        If it cannot be queued, no task is coming, so no claim may stand: the next read
        hears why instead of polling for ten minutes on nothing.
        """
        token = self.claim(**details)
        if token is None:
            return
        try:
            enqueue(token)
        except Exception as exc:
            self.finish(f"the background fill could not be queued: {exc}")
            raise

    def state(self) -> dict[str, Any] | None:
        """What the fill under way is doing, or None when there is none."""
        found = cache.get(self.key)
        if found is None or isinstance(found, dict):
            return found
        # A claim written before this format, still live across a deploy.
        return {"message": None, "started_at": None}

    def note_cold(self, state: dict[str, Any]) -> None:
        """A reader that could have been served through this fill found it cannot.

        Refreshing leaves the old cache serving readers, but finding out what is still
        warm means loading it, which on a big report is seconds of web CPU. One reader
        pays that once per fill; the polls after it just wait. In its own key because
        the task rewrites the claim as it reports.
        """
        if state.get("token"):
            cache.set(self.cold_key, state["token"], QUEUED_SECONDS)

    def known_cold(self, state: dict[str, Any]) -> bool:
        """Whether a reader already found this fill's data cold. A later fill starts over."""
        return bool(state.get("token")) and cache.get(self.cold_key) == state["token"]

    def superseded(self) -> bool:
        """This task's claim lapsed while it queued and a newer fill holds the slot.
        That fill will do the work; this one must neither repeat it nor release its claim."""
        current = self.state()
        return bool(current and self.token and current.get("token") != self.token)

    def report(self, message: str, **progress: Any) -> None:
        """Say what the task is doing now. A reader sees it on its next poll.

        `progress` takes what `set_task_progress` takes (`stage_name`, `current_stage`,
        `total_stages`, `processed`, `total`), and what it leaves out reads as unknown.
        """
        self._write({"message": str(message)[:200], "progress": progress})

    def _write(self, changes: dict[str, Any]) -> None:
        if self.superseded():
            return
        current = self.state() or {"started_at": time.time()}
        cache.set(
            self.key,
            {**current, "token": self.token or current.get("token"), "running": True, **changes},
            RUNNING_SECONDS,
        )

    @contextmanager
    def running(self) -> Iterator[dict[str, Any]]:
        """Hold the claim while the body runs, then release it and leave the outcome.

        Yields the outcome: set its `error` to report a failure, and any other key to
        leave it for the reader. An exception out of the body is reported too, and still
        raised.

        The heartbeat is a thread because the slow part is one long blocking download
        that has nothing to tick from. If the process dies, so does the thread, and the
        claim lapses by itself: that is the point.
        """
        self._write({})
        if not self.superseded():
            cache.set(self.live_key, {"token": self.token, "running": True}, LIVE_SECONDS)
        stop = threading.Event()

        def beat():
            while not stop.wait(HEARTBEAT_SECONDS):
                try:
                    # Only the expiry: rewriting the value could undo a stage just
                    # reported, and a lapsed key must stay lapsed.
                    cache.touch(self.key, RUNNING_SECONDS)
                except Exception:  # noqa: BLE001 -- a missed beat must never fail the work
                    logger.debug("warm heartbeat failed for %s", self.key, exc_info=True)

        thread = threading.Thread(target=beat, name="cache-warm-heartbeat", daemon=True)
        thread.start()
        outcome: dict[str, Any] = {"error": None}
        try:
            yield outcome
        except Exception as exc:
            outcome["error"] = failure_words(exc)
            raise
        finally:
            stop.set()
            thread.join(timeout=5)
            self.finish(outcome["error"], **{k: v for k, v in outcome.items() if k != "error"})

    def finish(self, error: str | None = None, **details: Any) -> None:
        """Release the claim and leave what happened for the next reader."""
        if self.superseded():
            return
        cache.set(self.outcome_key, {"error": error[:500] if error else None, **details}, OUTCOME_SECONDS)
        cache.delete(self.key)
        cache.delete_many([self.live_key, self.lost_key])

    def start_afresh(self) -> None:
        """A person asked for this fill again: let one more run through. Its last ending is dropped, and so
        is the mark of the run that died, but not the count: should this one die too, `claim` refuses again."""
        cache.delete_many([self.outcome_key, self.live_key])

    def outcome(self) -> dict[str, Any] | None:
        """How the last fill ended, if it ended recently. Leaves it in place."""
        return cache.get(self.outcome_key)

    def take_outcome(self) -> dict[str, Any] | None:
        """How the last fill ended, spent: the next reader to find it cold fills again."""
        found = cache.get(self.outcome_key)
        if found is not None:
            cache.delete(self.outcome_key)
        return found


def warming_progress(state: dict[str, Any] | None, message: str) -> dict[str, Any]:
    """What a fill is doing, in the shape every kind of progress takes. `message` is the
    wording until the task has its own."""
    state = state or {}
    wording = state.get("message") or message
    started = state.get("started_at")
    return {
        "message": wording,
        "progress": build_task_progress("PROGRESS", {**(state.get("progress") or {}), "message": wording}),
        "elapsed_seconds": max(0, int(time.time() - started)) if started else 0,
        "retry_after_ms": RETRY_AFTER_MS,
    }


def warming_response(request, state: dict[str, Any] | None, message: str) -> JsonResponse:
    """The 202 a reader polls on.

    A reader that neither polls nor is the runner reads `error`. That happens only with
    LABS_WORKFLOW_SANDBOX=off, the emergency switch, so the emergency path says something
    true instead of "no figures in the answer". `error` beside a 202 means nothing to a
    reader that does poll.
    """
    body: dict[str, Any] = {"status": "warming", **warming_progress(state, message)}
    if not request.headers.get("x-labs-sandbox-for"):
        body["error"] = f"{body['message']} Reload this page in a few minutes."
    return JsonResponse(body, status=202)
