"""The core: Connect's data as one synced, global set.

Today the core is Pulse's mirror. Its tables are kept current from Connect's export
API by ``pulse/ingest.py`` and ``pulse/tasks.py``:

==========================  ===========================================  =============================
Table                       Synced how                                   Connect source
==========================  ===========================================  =============================
``PulseOrganization``       every 5 min (``poll_cheap_tier``)            ``opp_org_program_list``
``PulseProgram``            every 5 min                                  ``opp_org_program_list``
``PulseOpportunity``        every 5 min                                  ``opp_org_program_list``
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


class CoreIncomplete(RuntimeError):
    """The core does not hold every visit, so a rebuild from it would lose history."""


def require_complete_visits() -> None:
    """Refuse unless visit rows are kept indefinitely (retention 0 / None)."""
    if getattr(settings, "PULSE_EVENT_RETENTION_DAYS", 30) not in (None, 0, ""):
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
