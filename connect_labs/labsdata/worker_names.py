"""Frontline workers' display names for ``visits.flw_name``.

``visits.username`` is the worker's Connect (PersonalID) username -- an opaque id. To make
sense of the data, and to match it to the rest of Connect, people need the worker's name
beside it. Connect's ``user_data`` export has it (``username`` -> ``name``); labs keeps a
copy per opportunity in ``WorkerName``.

* ``refresh`` fetches the names of a space's opportunities AS THE PERSON (their Connect
  token), for any opportunity whose copy is missing or older than ``MAX_AGE``. It is run by
  ``service.describe`` -- every open of the Data page -- and never raises: a name that could
  not be fetched is a NULL ``flw_name``, never a failed page.
* ``names_for`` is what the engine reads: ``{username: name}`` over the space's own
  opportunities, handed to the statement as one parameter (the reader role reads no table
  of names, so row-level security is unchanged).

Where labs' Connect Worker sync (``connect_labs.workers``) already holds a name for a worker
on one of these opportunities, it fills any gap.
"""

from __future__ import annotations

import logging
from datetime import timedelta

from django.db import connection, transaction
from django.utils import timezone

from .models import WorkerName

logger = logging.getLogger(__name__)

#: How old an opportunity's names may be before ``refresh`` fetches them again.
MAX_AGE = timedelta(hours=12)
#: The most opportunities one ``refresh`` fetches, so a big program cannot hold a page up.
MAX_FETCHES = 20
#: Names this module's advisory locks (the other half of the key is the opportunity id).
_LOCK_CLASS = 0x574E  # "WN"


def stale(opp_ids: list[int], now=None) -> list[int]:
    """The opportunities whose names were never fetched or were fetched over ``MAX_AGE`` ago."""
    now = now or timezone.now()
    fresh = set(
        WorkerName.objects.filter(opportunity_id__in=opp_ids, fetched_at__gt=now - MAX_AGE)
        .values_list("opportunity_id", flat=True)
        .distinct()
    )
    # An opportunity with no workers at all leaves no row; its marker (empty username) says it was read.
    return [o for o in opp_ids if o not in fresh]


def _fetch(token: str, opp_id: int) -> dict[str, str]:
    from connect_labs.labs.analysis.data_access import fetch_flw_names

    # fetch_flw_names falls back to the username when Connect has no name: keep real names only.
    return {u: n for u, n in fetch_flw_names(token, opp_id, use_cache=False).items() if n and n != u}


def _store(opp_id: int, names: dict[str, str], now) -> bool:
    """Replace an opportunity's names. False when another request is replacing them now.

    Two people opening the same programme both find its names old. Without the lock the second
    waits for the first request to end, then inserts rows the first already wrote."""
    rows = [WorkerName(opportunity_id=opp_id, username=u, name=n[:255], fetched_at=now) for u, n in names.items()]
    # The marker row: "read at ``now``", so an opportunity with no named workers is not re-fetched every open.
    rows.append(WorkerName(opportunity_id=opp_id, username="", name="", fetched_at=now))
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_try_advisory_xact_lock(%s, %s)", [_LOCK_CLASS, opp_id])
            if not cursor.fetchone()[0]:
                return False
        WorkerName.objects.filter(opportunity_id=opp_id).delete()
        WorkerName.objects.bulk_create(rows)
    return True


def refresh(token: str | None, opp_ids: list[int]) -> list[dict]:
    """Fetch, as the token's owner, the names of every stale opportunity in ``opp_ids``.
    Reports what happened per opportunity; never raises."""
    if not token:
        return []
    now = timezone.now()
    report = []
    for opp_id in stale(list(opp_ids), now)[:MAX_FETCHES]:
        try:
            names = _fetch(token, opp_id)
            stored = _store(opp_id, names, now)
        except Exception as e:  # noqa: BLE001 -- one opportunity must not cost the page
            logger.info("labsdata: worker names for opp %s not refreshed", opp_id, exc_info=True)
            report.append({"opportunity_id": opp_id, "error": str(e)[:200]})
            continue
        if stored:
            report.append({"opportunity_id": opp_id, "names": len(names)})
    return report


def _from_worker_sync(opp_ids: list[int]) -> dict[str, str]:
    try:
        from connect_labs.workers.models import WorkerMembership

        return dict(
            WorkerMembership.objects.filter(opportunity_id__in=opp_ids)
            .exclude(worker__name="")
            .values_list("worker__username", "worker__name")
        )
    except Exception:  # noqa: BLE001 -- a fallback, never a failure
        logger.info("labsdata: worker sync names unavailable", exc_info=True)
        return {}


def names_for(opp_ids: list[int]) -> dict[str, str]:
    """``{username: name}`` for the workers of these opportunities, and only these."""
    if not opp_ids:
        return {}
    names = _from_worker_sync(list(opp_ids))
    names.update(
        WorkerName.objects.filter(opportunity_id__in=opp_ids).exclude(username="").values_list("username", "name")
    )
    return names
