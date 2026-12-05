"""Rebuild the grid from every visit, after re-fetching the history that was pruned.

Until 2026-08-14 Pulse deleted visit rows 30 days after folding them into the
grid. Retention is now indefinite (``PULSE_EVENT_RETENTION_DAYS=0``), so the
visits held since then carry their opportunity and partner, but the grid cells
folded before it are anonymous: "Where we work" counts them by service only
(``pulse/where.py``, the cell *remainder*). Re-fetching those visits from
Connect and rebuilding the grid from the visit rows removes the remainder.

It is requested, then run by the nightly ``full_regrid`` task (00:30 UTC), so
it lands at a quiet hour and survives a deploy in between:

    python manage.py pulse_full_regrid --request     # run at the next 00:30 UTC
    python manage.py pulse_full_regrid --status

Steps, each refusing rather than guessing:

1. **Refuse unless retention is indefinite.** The rebuild makes the grid exactly
   the visit rows; with pruning on, that would discard history.
2. **Re-walk every visit cursor** to the beginning (``backfill_visits``). Rows
   already held are ignored on insert. The nightly fold and catch-up skip while
   a regrid is in progress (``in_progress``), so re-fetched old visits are not
   folded a second time into cells that already count them.
3. **Report coverage**: how much of the cells' services no visit held at the same
   place and time accounts for (matched on place and date, not labels, which are
   corrected after folding).
4. **Rebuild in one transaction**: back up the cells, aggregate new cells from
   the visit rows, and keep each old cell's unexplained remainder as unattributed
   history, so nothing the map showed is lost; mark every visit folded. Readers
   see the old grid until the commit, so the map never shows a gap.
5. Refresh "Where we work".

If the walk does not finish in ``MAX_SECONDS`` the request stays open and the
next night continues where it stopped (cursors resume per page).
"""

from __future__ import annotations

import logging
import time

from django.conf import settings
from django.db import connection, transaction
from django.db.models import Sum
from django.utils import timezone

logger = logging.getLogger(__name__)

REQUEST_KEY = "full_regrid"
BACKUP_KEY = "grid_backup_before_full_regrid"
#: Wall-clock budget for one night's re-walk (the task then exits; the next night resumes).
MAX_SECONDS = 5 * 3600
#: Visit history depth re-walked (Connect began delivery in 2023).
DAYS = 3650


def _scalar():
    from connect_labs.pulse.models import PulseScalar

    return PulseScalar


def status() -> dict:
    row = _scalar().objects.filter(key=REQUEST_KEY).first()
    return dict(row.value) if row else {}


def _save(state: dict) -> None:
    _scalar().objects.update_or_create(key=REQUEST_KEY, defaults={"value": state})


def in_progress() -> bool:
    """True from a request until its rebuild finishes (or is refused)."""
    return status().get("state") in ("requested", "walking")


def request(by: str = "") -> dict:
    """Ask for a regrid at the next nightly run. Idempotent."""
    state = status()
    if state.get("state") in ("requested", "walking"):
        return state
    state = {"state": "requested", "requested_at": timezone.now().isoformat(), "requested_by": by}
    _save(state)
    return state


def cancel(by: str = "") -> dict:
    """Withdraw a request (the nightly fold and catch-up resume). Idempotent."""
    state = status()
    if state.get("state") in ("requested", "walking"):
        state.update(state="cancelled", cancelled_at=timezone.now().isoformat(), cancelled_by=by)
        _save(state)
    return state


def _retention_is_indefinite() -> bool:
    return getattr(settings, "PULSE_EVENT_RETENTION_DAYS", 30) in (None, 0, "")


def reset_cursors() -> int:
    """Make every visit cursor walk again from the newest visit back to the first."""
    from connect_labs.pulse import ingest
    from connect_labs.pulse.models import PulseCursor

    return PulseCursor.objects.filter(endpoint=ingest.VISITS_ENDPOINT).update(
        backfill_oldest_id=None, backfill_complete=False, backfill_complete_to=None
    )


_REMAINDER_SQL = """
    WITH ev AS (
        SELECT round(lat * 100)::int AS lat_q, round(lon * 100)::int AS lon_q, program_id, field_ts
        FROM {events} WHERE lat IS NOT NULL AND lon IS NOT NULL
    ),
    per_cell AS (
        SELECT c.id, c.lat_q, c.lon_q, c.country, coalesce(c.service_slug, '') AS service_slug, c.program_id,
               c.n, c.first_ts, c.last_ts, count(ev.field_ts) AS held
        FROM {cells} c
        LEFT JOIN ev ON ev.lat_q = c.lat_q AND ev.lon_q = c.lon_q
             -- A cell that records a program matches only that program's visits, so two
             -- programs at one place do not both claim them; a cell folded before cells
             -- carried a program (NULL) matches any. Service is not matched: slugs were
             -- re-synced after folding.
             AND (c.program_id IS NULL OR ev.program_id = c.program_id)
             AND (c.first_ts IS NULL OR ev.field_ts >= c.first_ts)
             AND (c.last_ts IS NULL OR ev.field_ts <= c.last_ts)
        GROUP BY c.id, c.lat_q, c.lon_q, c.country, c.service_slug, c.program_id, c.n, c.first_ts, c.last_ts
    )
"""


def coverage() -> dict:
    """How much of the grid's services no visit row accounts for.

    A cell's services are matched to the visits held **at the same place, within its
    dates and of its program** (any program for a cell folded before cells carried one),
    whatever their service label: service slugs were re-synced after folding, and a
    relabelled visit is still that cell's visit. ``uncovered`` is what is left.
    """
    from connect_labs.pulse.models import PulseEvent, PulseGridCell

    sql = _REMAINDER_SQL.format(events=PulseEvent._meta.db_table, cells=PulseGridCell._meta.db_table)
    sql += " SELECT coalesce(sum(n), 0), coalesce(sum(greatest(n - held, 0)), 0) FROM per_cell"
    with connection.cursor() as cur:
        cur.execute(sql)
        total, uncovered = cur.fetchone()
    total, uncovered = int(total), int(uncovered)
    return {
        "grid_services": total,
        "uncovered": uncovered,
        "uncovered_share": round(uncovered / total, 4) if total else 0.0,
    }


def rebuild_grid() -> dict:
    """Rebuild the grid from every visit row, keeping what no visit accounts for. Atomic.

    New cells are aggregated from the visits (so they carry the visits' current labels).
    Each old cell's services that no held visit at that place and time explains are kept,
    under the old cell's own key, as unattributed history: nothing the map showed is lost,
    and "Where we work" shows that remainder as not tied to an opportunity.
    """
    from connect_labs.pulse.models import PulseEvent, PulseGridCell

    cells = PulseGridCell._meta.db_table
    events = PulseEvent._meta.db_table
    with transaction.atomic():
        backup = list(
            PulseGridCell.objects.values(
                "lat_q", "lon_q", "country", "service_slug", "program_id", "n", "approved_n", "flagged_n"
            )
        )
        _scalar().objects.update_or_create(
            key=BACKUP_KEY, defaults={"value": {"saved_at": timezone.now().isoformat(), "cells": backup}}
        )
        before = sum(c["n"] for c in backup)
        with connection.cursor() as cur:
            # 1. What no held visit explains, per old cell, before the cells go.
            cur.execute(
                "CREATE TEMP TABLE regrid_keep ON COMMIT DROP AS "
                + _REMAINDER_SQL.format(events=events, cells=cells)
                + """ SELECT lat_q, lon_q, country, service_slug, program_id,
                             n - held AS keep, first_ts, last_ts
                      FROM per_cell WHERE n > held"""
            )
            cur.execute(f"DELETE FROM {cells}")
            # 2. Cells from every visit, same key as the nightly fold.
            cur.execute(f"""
                INSERT INTO {cells}
                    (lat_q, lon_q, country, service_slug, program_id, n, approved_n, flagged_n, first_ts, last_ts)
                SELECT round(lat * 100)::int, round(lon * 100)::int, max(coalesce(country, '')),
                       coalesce(service_slug, ''), program_id, count(*),
                       count(*) FILTER (WHERE status = 'approved'), count(*) FILTER (WHERE flagged),
                       min(field_ts), max(field_ts)
                FROM {events}
                WHERE lat IS NOT NULL AND lon IS NOT NULL
                GROUP BY 1, 2, 4, 5
                """)
            # 3. The kept remainder: added to a cell with the same key, else a cell of its own.
            cur.execute(f"""
                UPDATE {cells} c SET n = c.n + k.keep,
                       first_ts = least(c.first_ts, k.first_ts), last_ts = greatest(c.last_ts, k.last_ts)
                FROM regrid_keep k
                WHERE c.lat_q = k.lat_q AND c.lon_q = k.lon_q AND c.service_slug = k.service_slug
                  AND c.program_id IS NOT DISTINCT FROM k.program_id
                """)
            cur.execute(f"""
                INSERT INTO {cells}
                    (lat_q, lon_q, country, service_slug, program_id, n, approved_n, flagged_n, first_ts, last_ts)
                SELECT k.lat_q, k.lon_q, k.country, k.service_slug, k.program_id, k.keep, 0, 0, k.first_ts, k.last_ts
                FROM regrid_keep k
                WHERE NOT EXISTS (
                    SELECT 1 FROM {cells} c WHERE c.lat_q = k.lat_q AND c.lon_q = k.lon_q
                      AND c.service_slug = k.service_slug AND c.program_id IS NOT DISTINCT FROM k.program_id)
                """)
            cur.execute("SELECT coalesce(sum(keep), 0) FROM regrid_keep")
            kept = int(cur.fetchone()[0])
            cur.execute(f"UPDATE {events} SET folded_at = %s WHERE folded_at IS NULL", [timezone.now()])
        after = PulseGridCell.objects.aggregate(s=Sum("n"))["s"] or 0
    return {
        "cells": PulseGridCell.objects.count(),
        "services_before": before,
        "services_after": after,
        "kept_unattributed": kept,
    }


def rebuild_now() -> dict:
    """Rebuild without walking: for when the walk has finished (or a run refused on the
    old rule). Refuses while visit cursors are still incomplete, since a rebuild then
    would keep, as unattributed, history the walk was about to attribute."""
    from connect_labs.pulse import ingest, where
    from connect_labs.pulse.models import PulseCursor

    if not _retention_is_indefinite():
        return {"state": "refused", "reason": "PULSE_EVENT_RETENTION_DAYS is not 0"}
    incomplete = PulseCursor.objects.filter(endpoint=ingest.VISITS_ENDPOINT, backfill_complete=False).count()
    if incomplete:
        return {"state": "refused", "reason": f"{incomplete} visit cursors have not finished walking"}
    state = status()
    state["coverage"] = coverage()
    state["rebuild"] = rebuild_grid()
    state["where"] = where.build()
    state.update(state="done", finished_at=timezone.now().isoformat())
    _save(state)
    return state


def run(max_seconds: int = MAX_SECONDS) -> dict:
    """The nightly entry: do nothing unless requested; otherwise walk, check, rebuild."""
    state = status()
    if state.get("state") not in ("requested", "walking"):
        return {"skipped": "not requested"}
    if not _retention_is_indefinite():
        state.update(state="refused", reason="PULSE_EVENT_RETENTION_DAYS is not 0: a rebuild would discard history")
        _save(state)
        return state

    from connect_labs.pulse import tasks, where

    if state["state"] == "requested":
        state.update(state="walking", walk_started_at=timezone.now().isoformat(), cursors_reset=reset_cursors())
        _save(state)

    started = time.monotonic()
    walk = tasks.backfill_visits(days=DAYS, max_seconds=max_seconds, respect_regrid=False)
    state["last_walk"] = {**walk, "seconds": round(time.monotonic() - started)}
    if walk.get("opportunities_remaining"):
        state["note"] = "walk not finished; continues at the next nightly run"
        _save(state)
        return state

    # Reported, not a gate: the rebuild keeps whatever no visit accounts for.
    state["coverage"] = coverage()

    state["rebuild"] = rebuild_grid()
    state["where"] = where.build()
    state.update(state="done", finished_at=timezone.now().isoformat())
    _save(state)
    logger.info("[pulse] full regrid done: %s", state)
    return state
