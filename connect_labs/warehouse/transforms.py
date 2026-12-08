"""Transforms: every derived table, declared once and rebuilt from the core.

A transform names what it reads from the core, how to build its output, and nothing
else. It never patches its output in place from an earlier output, so it can always
be dropped and rebuilt; it is never "kept alongside" the core where the two could
disagree. ``run_all`` (nightly, ``warehouse-transforms`` on beat) builds them in
order, and each run's result is recorded under ``PulseScalar`` key
``warehouse_transforms``, so "when was X last built, and how" has one answer.

Registered here:

- ``row_attributes``: the program, partner, delivery type, country and payment value on each
  visit and work, from the opportunity tables.
- ``rollups``: hourly visit counts by opportunity and status, read by reports and the API.
- ``grid``: the night map's ~1 km density cells, aggregated from every visit row.
  Replaces the old fold, which added visits to cells and then deleted the rows, so
  cells outlived the visits behind them.
- ``where_we_work``: proven delivery by admin area (``pulse/where.py``).

Add a transform with ``@transform(name, reads=[...])`` on a function that builds
and returns a small summary.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from django.db import connection, transaction
from django.db.models import Sum
from django.utils import timezone

from connect_labs.warehouse import core

logger = logging.getLogger(__name__)

STATUS_KEY = "warehouse_transforms"
GRID_BACKUP_KEY = "grid_before_warehouse"


@dataclass
class Transform:
    name: str
    reads: list[str]
    build: Callable[[], dict]
    doc: str = ""
    order: int = 0
    tags: list[str] = field(default_factory=list)


REGISTRY: dict[str, Transform] = {}


def transform(name: str, reads: list[str], order: int = 0):
    """Register ``fn`` as the build of transform ``name`` (run in ``order``)."""

    def wrap(fn):
        REGISTRY[name] = Transform(name=name, reads=reads, build=fn, doc=(fn.__doc__ or "").strip(), order=order)
        return fn

    return wrap


def _scalar():
    from connect_labs.pulse.models import PulseScalar

    return PulseScalar


def status() -> dict:
    row = _scalar().objects.filter(key=STATUS_KEY).first()
    return dict(row.value) if row else {}


def run(name: str) -> dict:
    """Build one transform and record the outcome (a failure is recorded, then raised)."""
    t = REGISTRY[name]
    started = time.monotonic()
    entry = {"started_at": timezone.now().isoformat(), "reads": t.reads}
    try:
        entry["result"] = t.build()
        entry["ok"] = True
    except Exception as exc:
        entry.update(ok=False, error=f"{type(exc).__name__}: {exc}"[:500])
        raise
    finally:
        entry["seconds"] = round(time.monotonic() - started, 1)
        state = status()
        state[name] = entry
        _scalar().objects.update_or_create(key=STATUS_KEY, defaults={"value": state})
        logger.info("[warehouse] transform %s: %s", name, entry)
    return entry


def run_all() -> dict:
    """Build every transform in order; one failing does not stop the rest. One run at a time."""
    with core.session_lock(core.LOCK_TRANSFORMS, "warehouse transforms"):
        return _run_all()


def _run_all() -> dict:
    out = {}
    for t in sorted(REGISTRY.values(), key=lambda t: (t.order, t.name)):
        try:
            out[t.name] = run(t.name)
        except Exception:  # noqa: BLE001 -- recorded by run(); the others still build
            logger.exception("[warehouse] transform %s failed", t.name)
            out[t.name] = status().get(t.name)
    return out


@transform("row_attributes", reads=["opportunities", "visits", "works"], order=1)
def build_row_attributes() -> dict:
    """Program, partner, delivery type, country and payment value on every visit and work,
    from the opportunity tables (``warehouse/attributes.py``). First, because rollups sum the
    payment value and the grid groups by program and delivery type."""
    from connect_labs.warehouse import attributes

    return attributes.apply()


@transform("rollups", reads=["visits"], order=5)
def build_rollups() -> dict:
    """Hourly visit counts by opportunity and status (``PulseRollup``), rebuilt whole from every visit row.

    Read by the Pulse reports, the opportunity tracker and the API's status series. The tail keeps
    the recent days current between nightly rebuilds (``ingest.rebuild_rollups(since=...)``).
    """
    from django.db.models import Sum

    from connect_labs.pulse import ingest
    from connect_labs.pulse.models import PulseRollup

    core.require_complete_visits()
    before = PulseRollup.objects.aggregate(s=Sum("n"))["s"] or 0
    rows = ingest.rebuild_rollups()
    after = PulseRollup.objects.aggregate(s=Sum("n"))["s"] or 0
    return {"rows": rows, "visits_before": before, "visits_after": after}


@transform("grid", reads=["visits"], order=10)
def build_grid() -> dict:
    """The night map's density cells: one per (~1 km cell, service, program), from every visit row.

    Rebuilt whole in one transaction, so readers see the previous grid until it commits.
    The grid as it stood before the first rebuild is kept once under ``grid_before_warehouse``.
    Test opportunities are left out, as in every Pulse figure.
    """
    from connect_labs.pulse.models import PulseEvent, PulseGridCell

    core.require_complete_visits()
    from connect_labs.pulse.models import PulseOpportunity

    cells = PulseGridCell._meta.db_table
    events = PulseEvent._meta.db_table
    opps = PulseOpportunity._meta.db_table
    with transaction.atomic():
        before = PulseGridCell.objects.aggregate(s=Sum("n"))["s"] or 0
        if not _scalar().objects.filter(key=GRID_BACKUP_KEY).exists():
            _scalar().objects.create(
                key=GRID_BACKUP_KEY,
                value={
                    "saved_at": timezone.now().isoformat(),
                    "cells": list(
                        PulseGridCell.objects.values(
                            "lat_q", "lon_q", "country", "service_slug", "program_id", "n", "approved_n", "flagged_n"
                        )
                    ),
                },
            )
        with connection.cursor() as cur:
            cur.execute(f"DELETE FROM {cells}")
            # Same key as the fold that preceded this: Postgres's round(double)
            # rounds half to even, like Python's round().
            cur.execute(f"""
                INSERT INTO {cells}
                    (lat_q, lon_q, country, service_slug, program_id, n, approved_n, flagged_n, first_ts, last_ts)
                SELECT round(lat * 100)::int, round(lon * 100)::int, max(coalesce(country, '')),
                       coalesce(service_slug, ''), program_id, count(*),
                       count(*) FILTER (WHERE status = 'approved'), count(*) FILTER (WHERE flagged),
                       min(field_ts), max(field_ts)
                FROM {events}
                WHERE lat IS NOT NULL AND lon IS NOT NULL
                  AND opportunity_id NOT IN (SELECT opportunity_id FROM {opps} WHERE is_test)
                GROUP BY 1, 2, 4, 5
                """)
        after = PulseGridCell.objects.aggregate(s=Sum("n"))["s"] or 0
    return {"cells": PulseGridCell.objects.count(), "services_before": before, "services_after": after}


@transform("where_we_work", reads=["visits", "opportunities", "programs", "organizations"], order=20)
def build_where_we_work() -> dict:
    """Proven delivery by admin area (pulse/where.py), from visit rows only."""
    from connect_labs.pulse import where

    return where.build()
