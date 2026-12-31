"""Keep a data space someone is working in ready to analyse, in the background.

A read of a saved space marks it held for a working day (``spaces.mark_held``). Every ten
minutes (celery beat, ``tasks.space_upkeep``) each held space is brought up to date AS THE
PERSON WHO LAST READ IT -- their token, ``spaces.open`` again, so someone who lost a source
stops the upkeep rather than widening it:

1. Visits: each opportunity's raw visits are loaded the way every labs page loads them -- a
   cache hit while they are current, a refresh once their hour is up. A refresh that wrote a
   new generation means the visits MOVED.
2. Pipelines (``p_*``): rebuilt (``pipelines.refill``) on every opportunity whose visits moved
   or that has no current rows, within a budget; what the budget did not reach is carried to
   the next run, first. Everything else is HELD until ``held_until`` -- the rows the dashboard
   draws stay readable all day instead of expiring an hour after the page last ran. The
   indicators those rows can answer are then checked against the visits (``stored_indicators``).
3. Saved dataspace tables (kept tables): each one whose sources moved on is rebuilt
   (``kept.request_rebuild``), and each one whose rows expired with their sources is rebuilt
   (``kept.rebuild_expired``); the tables reading it follow (``kept._rebuild_dependents``).
   Beat also deletes the rows of every expired table (``kept.purge_expired``): no table
   outlives the source data it was built from.

Why hold the pipelines' own stored output rather than copy them into kept tables:
docs/superpowers/specs/2026-12-10-kept-tables-and-held-pipelines.md section 3.

Reports, never raises: a space that cannot be kept up is skipped and logged (ids only).
"""

from __future__ import annotations

import logging
import time

from django.core.cache import cache
from django.utils import timezone

from connect_labs.labs.access import scopes
from connect_labs.labs.access.scopes import Caller

from . import engine, kept, pipelines, spaces, stored_indicators
from .models import KeptTable

logger = logging.getLogger(__name__)

#: One run's spend on loading visits and rebuilding pipelines, per space.
BUDGET_SECONDS = 240
#: A run holds this lock so two never work one space at once (beat every 10 min).
LOCK_SECONDS = 9 * 60
_LOCK = "labsdata:upkeep:lock:{}"
#: Opportunities whose pipelines a run did not reach, carried to the next run.
_PENDING = "labsdata:upkeep:pending:{}"


def run_all() -> list[int]:
    """Queue an upkeep of every held space; the ids queued."""
    from . import tasks

    ids = spaces.held_space_ids()
    for space_id in ids:
        tasks.upkeep_space.delay(space_id)
    return ids


def run(space_id: int) -> dict:
    """One upkeep of a held space (module docstring). A report of ids and counts."""
    if not cache.add(_LOCK.format(space_id), 1, timeout=LOCK_SECONDS):
        return {"space_id": space_id, "skipped": "already_running"}
    try:
        return _run(space_id)
    finally:
        cache.delete(_LOCK.format(space_id))


def _run(space_id: int) -> dict:
    held = spaces.holder(space_id)
    if held is None:
        return {"space_id": space_id, "skipped": "not_held"}
    user, until = held
    if not user.is_active:
        return {"space_id": space_id, "skipped": "holder_inactive"}
    caller = Caller(user=user, access_token=scopes._token_for(user))
    try:
        opened = spaces.open(caller, space_id)
    except Exception as e:  # noqa: BLE001 -- the holder may have lost a source: stop, never widen
        logger.info("upkeep: space %s does not open for its holder (%s)", space_id, type(e).__name__)
        return {"space_id": space_id, "skipped": "cannot_open"}
    started = time.monotonic()
    selection = opened.selection
    opp_ids = [o.id for o in selection.opportunities]
    minutes = max(1, int((until - timezone.now()).total_seconds() // 60))
    report: dict = {"space_id": space_id, "held_minutes": minutes}

    report["visits"] = _load_visits(caller, selection.opportunities)
    moved = sorted(r["opportunity_id"] for r in report["visits"] if r.get("moved"))

    if selection.relations and selection.workflow:
        pending_key = _PENDING.format(space_id)
        carried = [o for o in (cache.get(pending_key) or []) if o in opp_ids]
        status = engine.pipeline_status(selection.opportunities, selection.relations)
        empty = {oid for counts in status.values() for oid, n in counts.items() if not n}
        # What was left last time first, then visits that moved, then the empty ones.
        todo = list(dict.fromkeys(carried + moved + sorted(empty)))
        left = max(5.0, BUDGET_SECONDS - (time.monotonic() - started))
        refilled = pipelines.refill(caller, selection, todo, budget_seconds=left) if todo else None
        pending = list((refilled or {}).get("pending") or [])
        # Visits that moved (now, or before and still carried) and pipelines not rebuilt since: the
        # stored rows are of the old visits.
        behind = [o for o in dict.fromkeys(carried + moved) if o not in set((refilled or {}).get("rebuilt") or [])]
        # The next run starts with what this one did not reach, then what failed: a rebuild that
        # keeps failing is tried again without holding up the others.
        carry = list(dict.fromkeys(pending + behind))
        if carry:
            cache.set(pending_key, carry, timeout=int(spaces.HOLD.total_seconds()))
        else:
            cache.delete(pending_key)
        # Hold what is current. Rows that are behind keep the expiry they have, never a later one;
        # once they expire the query says INCOMPLETE.
        held_ids = [o for o in opp_ids if o not in carry]
        report["pipelines"] = {
            "rebuilt": (refilled or {}).get("rebuilt", []),
            "failed": [f.get("opportunity_id") for f in (refilled or {}).get("failed", [])],
            "pending": pending,
            "held_rows": _hold_pipelines(held_ids, selection.relations, minutes),
        }

    if selection.relations and selection.workflow:
        _check_indicators(opened, user)

    report["tables"] = _rebuild_stale_tables(opened, user) + kept.rebuild_expired(opened, user)
    logger.info(
        "upkeep: space %s visits_moved=%s pipelines=%s tables=%s",
        space_id,
        moved,
        {k: len(v) if isinstance(v, list) else v for k, v in (report.get("pipelines") or {}).items()},
        report["tables"],
    )
    return report


def _check_indicators(opened: spaces.OpenSpace, user) -> None:
    """Have the indicators the rebuilt pipelines store checked against the visits now, so the next
    question finds them ready (``stored_indicators``). A copy already checked costs one read."""
    try:
        stored_indicators.overview(
            opened.selection, on_unchecked=lambda src, st: stored_indicators.request_check(src, st, user, opened)
        )
    except Exception:  # noqa: BLE001 -- the visits go on answering
        logger.warning("upkeep: could not ask for the check of stored indicators", exc_info=True)


def _load_visits(caller: Caller, opps) -> list[dict]:
    """Load each opportunity's visits as every labs page does (a hit while current, a refresh
    once expired), and say which ones a refresh rewrote (``moved``)."""
    from connect_labs.labs.analysis.pipeline import AnalysisPipeline

    if not caller.access_token:
        return [{"opportunity_id": o.id, "error": "no Connect token to load with"} for o in opps]
    before = kept._visit_generations([o.id for o in opps])
    analysis = AnalysisPipeline(access_token=caller.access_token)
    out = []
    for o in opps:
        try:
            analysis.backend.fetch_raw_visits(
                opportunity_id=o.id,
                access_token=caller.access_token,
                expected_visit_count=analysis.expected_visits_for(o.id),
                skip_form_json=True,
                user=caller.user,
            )
            out.append({"opportunity_id": o.id})
        except Exception as e:  # noqa: BLE001 -- one opportunity must not cost the rest
            logger.warning("upkeep: loading visits failed for opp %s", o.id, exc_info=True)
            out.append({"opportunity_id": o.id, "error": str(e)[:200]})
    after = kept._visit_generations([o.id for o in opps])
    for entry in out:
        key = str(entry["opportunity_id"])
        if after.get(key) and after.get(key) != before.get(key):
            entry["moved"] = True
    return out


def _hold_pipelines(opp_ids: list[int], relations, minutes: int) -> int:
    """Hold every live ``p_*`` row of ``opp_ids`` for ``minutes`` (only forward, never
    resurrecting an expired one: ``SQLCacheManager.hold_computed_caches``)."""
    from connect_labs.labs.analysis.backends.sql.cache import SQLCacheManager

    held = 0
    for oid in opp_ids:
        for pid in sorted({rel.pipeline_id for rel in relations}):
            held += SQLCacheManager(oid, pipeline_id=pid).hold_computed_caches(minutes)
    return held


def _rebuild_stale_tables(opened: spaces.OpenSpace, user) -> list[int]:
    """Queue a rebuild of each ready table whose sources moved on and whose upstream tables
    are current; the tables reading it are rebuilt after it. Failed tables wait for a person."""
    tables = list(spaces.kept_tables(opened))
    stale = {t.name: t for t in tables if t.status == KeptTable.READY and kept.stale_reasons(opened, t)}
    queued = []
    for t in stale.values():
        if any(name in stale for name in t.reads or []):
            continue
        kept.request_rebuild(opened, user, t)
        queued.append(t.pk)
    return queued
