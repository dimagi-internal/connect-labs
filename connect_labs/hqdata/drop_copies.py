"""Delete the copies of form and case contents left in CommCare projects' slots, and give the disk back.

A slot row used to hold a copy of its form's or case's contents. Pipelines read them from the store
now and a new row holds only their fingerprint (``pipeline_feed``). This does the same to the old rows:

1. ``clear``: a copy is replaced by its fingerprint only where it equals the stored row, checked in the
   statement that clears it. A copy that differs, or whose row the store no longer has, is left; a
   differing one goes when its slot next catches up. ``changed_at`` does not move: nothing recomputes.
2. ``rewrite``: deleting leaves the disk with the table, so ``VACUUM FULL`` once, in the quiet hours. It
   locks the table while it runs.

Temporary: a schedule seeded by ``hqdata`` 0015 runs ``step`` until there is nothing left to do, then
removes itself. Each step is short and resumable, because a deploy stops the worker at any time. Delete
this module, its task and the schedule row once it has finished. Labs' own database only.
"""

from __future__ import annotations

import logging
import time

from django.core.cache import cache
from django.db import OperationalError, connection, transaction
from django.utils import timezone

from connect_labs.hqdata.pipeline_feed import _KINDS, _hash
from connect_labs.hqdata.scope import HQ_SCOPE_FLOOR, project_id_from_scope
from connect_labs.labs.analysis.backends.sql.incremental import MAINTAINED_LABEL, slot_key
from connect_labs.labs.analysis.backends.sql.models import RawSlotState

logger = logging.getLogger(__name__)

SCHEDULE = "hqdata-drop-store-copies"
BATCH = 1_000
#: How long one step clears for. The schedule ticks every 10 minutes.
STEP_SECONDS = 8 * 60
#: Rest after each batch, as a share of what it took: the database is shared.
REST = 0.5
#: UTC hours the rewrite may start in: the least used of the day.
QUIET_HOURS = (4, 5)
#: The rewrite needs free disk for a second copy of what the table still holds. Above this, a person decides.
MAX_KEPT_BYTES = 5 * 1024**3

_POSITION = "hqdata-drop-copies:{}:{}"
_DONE = "done"
_REMEMBER = 7 * 24 * 3600


def _clear_batch(scope_id: int, slot_id: int, after: str) -> tuple[str | None, int, int]:
    """Clear one batch of a slot's copies after ``after``: (last id seen or None at the end, seen, cleared)."""
    params = {"scope": scope_id, "slot": slot_id, "label": MAINTAINED_LABEL, "after": after, "limit": BATCH}
    params["project"] = project_id_from_scope(scope_id)
    same = " OR ".join(
        f"EXISTS (SELECT 1 FROM {k['table']} s WHERE s.project_id = %(project)s AND s.{k['id']} = r.visit_id "
        f"AND {k['json']} = r.form_json)"
        for k in _KINDS.values()
    )
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT id, visit_id FROM labs_raw_visit_cache "
            "WHERE opportunity_id = %(scope)s AND pipeline_id = %(slot)s AND visit_count = %(label)s "
            "AND visit_id > %(after)s AND content_hash IS NULL ORDER BY visit_id LIMIT %(limit)s",
            params,
        )
        rows = cursor.fetchall()
        if not rows:
            return None, 0, 0
        params["ids"] = [row[0] for row in rows]
        cursor.execute(
            f"UPDATE labs_raw_visit_cache r SET content_hash = {_hash('r.form_json')}, form_json = '{{}}'::jsonb "
            f"WHERE r.id = ANY(%(ids)s) AND r.content_hash IS NULL AND ({same})",
            params,
        )
        return rows[-1][1], len(rows), cursor.rowcount


def clear(seconds: float = STEP_SECONDS) -> dict:
    """Clear copies for up to ``seconds``, from where the last call stopped."""
    deadline = time.monotonic() + seconds
    out = {"seen": 0, "cleared": 0, "finished": True}
    slots = RawSlotState.objects.filter(opportunity_id__lte=-HQ_SCOPE_FLOOR).order_by("opportunity_id", "slot_id")
    for scope_id, slot_id in slots.values_list("opportunity_id", "slot_id"):
        position = _POSITION.format(scope_id, slot_id)
        after = cache.get(position, "")
        while after != _DONE:
            if time.monotonic() >= deadline:
                return {**out, "finished": False}
            started = time.monotonic()
            with transaction.atomic():
                with connection.cursor() as cursor:
                    # The lock a catch-up of this slot holds. Never wait for it: the next step carries on.
                    cursor.execute("SELECT pg_try_advisory_xact_lock(%s, %s)", slot_key(scope_id, slot_id))
                    if not cursor.fetchone()[0]:
                        out["finished"] = False
                        break
                last, seen, cleared = _clear_batch(scope_id, slot_id, after)
            after = _DONE if last is None else last
            cache.set(position, after, _REMEMBER)
            out["seen"] += seen
            out["cleared"] += cleared
            time.sleep((time.monotonic() - started) * REST)
    return out


def sizes() -> dict:
    """Bytes of contents the table still holds, and what its out-of-line storage takes on disk."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT COALESCE(sum(pg_column_size(form_json)), 0)::bigint FROM labs_raw_visit_cache")
        kept = cursor.fetchone()[0]
        cursor.execute(
            "SELECT pg_total_relation_size(reltoastrelid) FROM pg_class WHERE oid = 'labs_raw_visit_cache'::regclass"
        )
        return {"kept_bytes": kept, "toast_bytes": cursor.fetchone()[0]}


def rewrite() -> None:
    """Rewrite the table without its dead space. Nothing can read it meanwhile; gives up rather than queue."""
    with connection.cursor() as cursor:
        cursor.execute("SET lock_timeout = '5s'")
        cursor.execute("SET statement_timeout = '15min'")
        try:
            cursor.execute("VACUUM (FULL, ANALYZE) labs_raw_visit_cache")
        finally:
            cursor.execute("RESET lock_timeout")
            cursor.execute("RESET statement_timeout")


def step() -> dict:
    """One tick of the schedule: clear, then (in the quiet hours) rewrite, then remove the schedule."""
    done = clear()
    if not done["finished"]:
        return done
    if timezone.now().hour not in QUIET_HOURS:
        return {**done, "waiting_for": "quiet hours"}
    size = sizes()
    # Also what says an earlier rewrite finished: a worker stopped mid-way does not stop the database.
    if size["toast_bytes"] > 2 * size["kept_bytes"] + 100 * 1024**2:
        if size["kept_bytes"] > MAX_KEPT_BYTES:
            logger.error("[drop copies] the table still holds %s bytes: not rewriting it", size["kept_bytes"])
            return {**done, **size, "waiting_for": "a person"}
        started = time.monotonic()
        try:
            rewrite()
        except OperationalError as error:
            logger.warning("[drop copies] the rewrite did not run: %s", error)
            return {**done, **size, "waiting_for": "the table"}
        done["rewrite_seconds"] = round(time.monotonic() - started)
        size = sizes()

    from django_celery_beat.models import PeriodicTask

    PeriodicTask.objects.filter(name=SCHEDULE).delete()
    return {**done, **size, "complete": True}
