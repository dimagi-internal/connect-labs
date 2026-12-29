"""Whether an audit being created is still being worked on, and starting a lost one again.

``run_audit_creation`` is acknowledged when a worker takes it, so one whose process is killed (out of
memory, a deploy) does not run again by itself. Nothing wrote that down: the job record said "running"
for good and the list page showed its last progress bar. Here:

- a running creation beats (``watched``). One that started and stopped beating without ending is
  ``lost``, whatever killed it: its process, or the whole worker;
- Celery's parent process says so at once when it was only the process (``_on_task_failure``);
- a deploy ends it from inside: the worker's cold shutdown stops the process with a signal, which
  Python raises in the task as ``SystemExit``. ``watched`` does not take that for an ending;
- ``report_all_lost``, on an existing beat, logs the loss whether or not anybody looks;
- the job list and the status endpoints read ``lost`` and tell the person;
- what it was asked to do is kept (never the token), so the person can start it again.

**It is never started again by itself, and only offered again while it had made no audit.** A second run
would make a second copy of each audit the first one made, and finishing the first one's would review
photos again over marks people may have made since.

Not for a creation run inside a workflow job (``.apply()``): that job has its own recovery
(``workflow/job_state.py``).
"""

from __future__ import annotations

import functools
import logging
import threading
from datetime import datetime, timedelta, timezone

from celery import signals
from celery.exceptions import WorkerLostError
from django.core.cache import cache

logger = logging.getLogger(__name__)

BEAT_SECONDS = 30
#: How long after its last beat a creation counts as lost. Ten beats: a busy process is not a dead one.
LOST_AFTER_SECONDS = 5 * 60
#: How long a lost creation is shown, and can be started again.
KEEP_SECONDS = 24 * 60 * 60

LOST = "This stopped part way: the Labs worker running it was restarted or ran out of memory."
LOST_RETRY = f"{LOST} No audit had been made yet. Try again starts it from the beginning."
LOST_NONE_MADE = f"{LOST} No audit had been made yet: create it again."
ABANDONED = f"{LOST} Look for its audits in the list below before creating it again."
LOST_PARTLY_MADE = (
    f"{LOST} It had begun making its audits, so they may be in the list below, some without their AI review. "
    "Check there before creating it again, or you will have two of each."
)


class AuditCreationLostError(Exception):
    """An audit creation whose worker was killed. Logged, so Sentry and canopy count it as a problem of
    its own (``ops/error_reports.py`` sends the class and the place, never the words)."""


def _started(task_id: str) -> str:
    return f"audit_creation:started:{task_id}"


def _beat(task_id: str) -> str:
    return f"audit_creation:beat:{task_id}"


def _request(task_id: str) -> str:
    return f"audit_creation:request:{task_id}"


def _making(task_id: str) -> str:
    return f"audit_creation:making:{task_id}"


def remember(task_id: str, username: str, kwargs: dict) -> None:
    """Keep what a creation was asked to do, before it is queued. Never the token it runs with."""
    kept = {k: v for k, v in kwargs.items() if k != "access_token"}
    cache.set(_request(task_id), {"username": username, "kwargs": kept}, KEEP_SECONDS)


def making_audits(task_id: str) -> None:
    """The creation is about to make its first audit: from here a second run could make copies."""
    if cache.get(_started(task_id)):
        cache.set(_making(task_id), True, KEEP_SECONDS)


def forget(task_id: str) -> None:
    """It ended, or was cancelled or started again: nothing to tell anybody."""
    cache.delete_many([_started(task_id), _beat(task_id), _request(task_id), _making(task_id)])


def lost(task_id: str | None) -> bool:
    """It started, never ended, and nothing is working on it.

    Both marks in one read, and twice: a creation that ends takes both away, and a cache that does not answer
    has no "started" either, so neither is taken for a loss."""
    if not task_id or not (_silent(task_id) and _silent(task_id)):
        return False
    report_lost(task_id)
    return True


def _silent(task_id: str) -> bool:
    marks = cache.get_many([_started(task_id), _beat(task_id)])
    return _started(task_id) in marks and _beat(task_id) not in marks


#: Every watched creation gets the next number, and its id is kept under it: one list all workers can add to.
_STARTS = "audit_creation:starts"
#: How many of the newest `report_all_lost` looks at: far more than start in a day.
_LOOK_BACK = 300


def _nth(number: int) -> str:
    return f"audit_creation:nth:{number}"


def _list_as_started(task_id: str) -> None:
    try:
        cache.add(_STARTS, 0, None)
        cache.set(_nth(cache.incr(_STARTS)), task_id, KEEP_SECONDS)
    except Exception:  # noqa: BLE001 -- only the log line of a loss hangs on it, never the work
        logger.warning("could not list audit creation %s", task_id, exc_info=True)


def report_all_lost() -> int:
    """Log every lost creation not logged yet, so a loss is known without anybody opening the page.
    Two cache reads. Returns how many are lost now."""
    newest = cache.get(_STARTS) or 0
    ids = set(cache.get_many([_nth(n) for n in range(max(1, newest - _LOOK_BACK + 1), newest + 1)]).values())
    marks = cache.get_many([key(i) for i in ids for key in (_started, _beat)])
    gone = [i for i in ids if _started(i) in marks and _beat(i) not in marks]
    # Asked again one by one: it may have ended, or started, between the reads.
    return sum(lost(i) for i in gone)


def report_lost(task_id: str) -> None:
    """Log a lost creation as an error, once however many people look at it."""
    if cache.add(f"audit_creation:reported:{task_id}", True, KEEP_SECONDS):
        logger.error("[AuditCreation] task %s was lost with its worker", task_id, exc_info=AuditCreationLostError())


def abandoned(task_id: str | None, updated_at: str | None) -> bool:
    """A job still "running" whose last word is over a day old, with nothing beating: one from before
    this was tracked, or lost while nobody looked for longer than it is remembered."""
    if task_id and cache.get(_beat(task_id)):
        return False
    try:
        last = datetime.fromisoformat(updated_at or "")
    except ValueError:
        return False
    if last.tzinfo is None:
        last = last.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - last > timedelta(seconds=KEEP_SECONDS)


def can_retry(task_id: str, username: str) -> bool:
    """A lost creation this person asked for, that had made no audit."""
    kept = cache.get(_request(task_id)) or {}
    return lost(task_id) and not cache.get(_making(task_id)) and kept.get("username") == username


def lost_message(task_id: str, *, retry: bool = False) -> str:
    """What to say. ``retry``: a Try again button is beside it."""
    if cache.get(_making(task_id)):
        return LOST_PARTLY_MADE
    return LOST_RETRY if retry else LOST_NONE_MADE


def take_for_retry(task_id: str, username: str) -> dict | None:
    """The kwargs to start a lost creation again with, for the person who asked for it, once: a second
    click gets None. None too when it is not lost or cannot safely run again.

    The first run may be alive after all, its beats lapsed. It is told to stop BEFORE its "making audits" mark
    is read, and it looks whether it was told AFTER it sets that mark (``run_audit_creation``): whichever comes
    first, one of the two sees the other, so the audits are not made twice."""
    from connect_labs.audit.data_access import ask_audit_creation_to_stop

    if not can_retry(task_id, username):
        return None
    if not cache.add(f"audit_creation:retried:{task_id}", True, KEEP_SECONDS):
        return None
    if ask_audit_creation_to_stop(task_id):
        # One read: with the request in it the cache answered, so a missing mark is truly missing.
        marks = cache.get_many([_request(task_id), _making(task_id)])
        if _request(task_id) in marks and _making(task_id) not in marks:
            return marks[_request(task_id)]["kwargs"]
    give_back(task_id)
    return None


def give_back(task_id: str) -> None:
    """The retry could not be started: it may be asked for again, and the first run may go on."""
    from connect_labs.audit.data_access import let_audit_creation_go_on

    let_audit_creation_go_on(task_id)
    cache.delete(f"audit_creation:retried:{task_id}")


def watched(fn):
    """Beat while a bound creation task runs, and forget it when it ends, well or badly. Not when its process
    is told to exit: that is a loss, and what says so has to stay."""

    @functools.wraps(fn)
    def wrapper(self, *args, **kwargs):
        task_id = self.request.id
        if not task_id or self.request.is_eager:
            return fn(self, *args, **kwargs)
        cache.set(_beat(task_id), True, LOST_AFTER_SECONDS)
        cache.set(_started(task_id), True, KEEP_SECONDS)
        _list_as_started(task_id)
        stop = threading.Event()

        def beat():
            while not stop.wait(BEAT_SECONDS):
                try:
                    cache.set(_beat(task_id), True, LOST_AFTER_SECONDS)
                except Exception:  # noqa: BLE001 -- a missed beat must never fail the work
                    logger.debug("audit creation heartbeat failed", exc_info=True)

        thread = threading.Thread(target=beat, name="audit-creation-heartbeat", daemon=True)
        thread.start()
        told_to_exit = False
        try:
            return fn(self, *args, **kwargs)
        except Exception:
            raise
        except BaseException:
            # SystemExit (a deploy's shutdown, Celery's WorkerShutdown and WorkerTerminate), KeyboardInterrupt.
            told_to_exit = True
            raise
        finally:
            stop.set()
            thread.join(timeout=5)
            if told_to_exit:
                cache.delete(_beat(task_id))  # lost from now, not in five minutes
            else:
                forget(task_id)

    return wrapper


@signals.task_failure.connect
def _on_task_failure(sender=None, task_id=None, exception=None, **kwargs):
    """Celery's parent process saw the process running a creation die: no need to wait for its beats."""
    if not isinstance(exception, WorkerLostError) or not task_id:
        return
    if not str(getattr(sender, "name", "") or "").endswith(".run_audit_creation"):
        return
    from connect_labs.audit.data_access import is_audit_creation_cancelled

    if is_audit_creation_cancelled(task_id):
        return
    # Also when it died before its first beat.
    cache.set(_started(task_id), True, KEEP_SECONDS)
    cache.delete(_beat(task_id))
    report_lost(task_id)
