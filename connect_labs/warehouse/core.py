"""The core: Connect's data as one synced, global set.

Today the core is Pulse's mirror. Its tables are kept current from Connect's export
API by ``pulse/ingest.py`` and ``pulse/tasks.py``:

==========================  ===========================================  =============================
Table                       Synced how                                   Connect source
==========================  ===========================================  =============================
``PulseOrganization``       every 15 min (``poll_cheap_tier``)            ``opp_org_program_list``
``PulseProgram``            every 15 min                                 ``opp_org_program_list``
``PulseOpportunity``        every 15 min                                 ``opp_org_program_list``
``PulseEvent`` (visits)     per-opportunity cursor: minute tail +        ``opportunity/<id>/user_visits``
                            nightly catch-up walk + nightly reconcile
                            (status changes, deletions;
                            ``warehouse/reconcile.py``); kept
                            indefinitely (``PULSE_EVENT_RETENTION_DAYS=0``)
``PulseWork``               per-opportunity cursor (``poll_works``)      ``completed_works``
==========================  ===========================================  =============================

Rules for the core, which every transform relies on:

1. **Synced, not derived.** Only these tables are written from Connect. Anything
   computed from them is a transform (``warehouse/transforms.py``).
2. **Complete.** Visit rows are never pruned while transforms rebuild from them;
   ``require_complete_visits`` refuses otherwise.
3. **Matches Connect.** The tail and history walk only add; the reconcile applies
   what changes later (a visit's review) and what Connect deletes.
4. **One shape.** Rows keep Connect's identifiers (``connect_visit_id``,
   ``opportunity_id``, ``program_id``, ``org_slug``) so the core can later be
   replaced by an incremental sync in production without changing any transform.

Three kinds of thing read the core:

* **Transforms** (``warehouse/transforms.py``) write derived tables, rebuilt whole each
  night: ``rollups``, ``grid``, ``where_we_work``.
* **Views** compute live from the core behind a short cache and keep no copy, so they
  can't drift from it. These are the warmed Pulse summaries, the network page's
  aggregate (``marketplace/queries.py``), CEA implementation reach and totals
  (``effectiveness/implementation``), marketplace queries and cost figures
  (``pulse/costs.py``, which also reads the ledger imports, inputs entered outside Connect).
* **Identified, per-person reads stay outside the warehouse:** workflows and their visit
  caches, microplanning, audit and worker views.

Accessors below are what transforms read, so the core can move without them changing.
"""

from __future__ import annotations

from django.conf import settings

#: Advisory-lock keys: one writer at a time for each derived table or sync job.
LOCK_ROLLUPS = 4210001
LOCK_RECONCILE = 4210002
LOCK_TRANSFORMS = 4210003
LOCK_RECONCILE_WORKS = 4210004


def lock_for_transaction(key: int) -> None:
    """Wait for the advisory lock ``key``, held until the current transaction ends."""
    from django.db import connection

    with connection.cursor() as cur:
        cur.execute("SELECT pg_advisory_xact_lock(%s)", [key])


class AlreadyRunning(RuntimeError):
    """Another process holds this job's lock; this run was skipped."""


class session_lock:
    """Hold the advisory lock ``key`` for a block, or raise ``AlreadyRunning`` if another process has it."""

    def __init__(self, key: int, name: str):
        self.key, self.name = key, name

    def __enter__(self):
        from django.db import connection

        with connection.cursor() as cur:
            cur.execute("SELECT pg_try_advisory_lock(%s)", [self.key])
            if not cur.fetchone()[0]:
                raise AlreadyRunning(f"{self.name} is already running")
        return self

    def __exit__(self, *exc):
        from django.db import connection

        with connection.cursor() as cur:
            cur.execute("SELECT pg_advisory_unlock(%s)", [self.key])
        return False


class CoreIncomplete(RuntimeError):
    """The core does not hold every visit, so a rebuild from it would lose history."""


def visit_history_days() -> int | None:
    """How many days of visit rows the core holds: ``None`` when it keeps them all.

    ``PULSE_EVENT_RETENTION_DAYS`` of 0 (or None / "") means *keep indefinitely*, not a
    zero-day window. Readers that bound a query by retention must ask here rather than
    compute ``now - timedelta(days=setting)``, which with 0 selects nothing.
    """
    raw = getattr(settings, "PULSE_EVENT_RETENTION_DAYS", 0)
    return None if raw in (None, 0, "") else int(raw)


def require_complete_visits() -> None:
    """Refuse unless visit rows are kept indefinitely (retention 0 / None)."""
    if visit_history_days() is not None:
        raise CoreIncomplete(
            "PULSE_EVENT_RETENTION_DAYS is not 0: visit rows are pruned, so a transform "
            "rebuilt from them would drop history"
        )


def visits():
    """Every synced visit (one row per Connect visit)."""
    from connect_labs.pulse.models import PulseEvent

    return PulseEvent.objects.all()


def opportunities(include_test: bool = False):
    from connect_labs.pulse.models import PulseOpportunity

    qs = PulseOpportunity.objects.all()
    return qs if include_test else qs.filter(is_test=False)


def programs():
    from connect_labs.pulse.models import PulseProgram

    return PulseProgram.objects.all()


def organizations():
    from connect_labs.pulse.models import PulseOrganization

    return PulseOrganization.objects.all()


def works():
    from connect_labs.pulse.models import PulseWork

    return PulseWork.objects.all()
