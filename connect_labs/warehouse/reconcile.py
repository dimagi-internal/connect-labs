"""Reconcile: make the core's visits match Connect, opportunity by opportunity.

The minute tail (``pulse/ingest.tail_visits``) and the history walk (``backfill_visits``)
only ever *add* visits, and add them with ``ignore_conflicts``. So two kinds of change
never reached the core:

* **status changes.** A visit is usually stored while ``pending``; its review
  (``approved`` / ``rejected``, the flag, ``review_status``) comes later, and never
  moves its id, so the stored row kept its first status for good.
* **deletions.** A visit Connect deletes stayed in the core forever. The workflow
  cache drops them (``connect_feed._remove_missing``), so the same opportunity could
  count differently in a workflow and on a global page.

A reconcile walks an opportunity's whole export forward by id, one page at a time.
Each page is a complete statement of what Connect holds in its id range
``(previous page's last id, this page's last id]``, so the page alone decides:

* a visit in the page that the core lacks is added;
* a visit whose review fields differ is updated;
* a core row in that range the page does not return is deleted.

Because each page settles its own range, a reconcile is resumable at page
granularity (``PulseCursor.reconcile_from_id``) and never holds the whole id set.
After the last page, core rows above it are deleted only up to the highest id the
core held when the walk started (``reconcile_held_max``): anything newer arrived from
the tail after the export was read and is not evidence of a deletion.

Safety: a page that would delete more than half of the core's rows in its range (and
more than ``MASS_DELETE_FLOOR`` rows) stops that opportunity's reconcile instead, with
the refusal recorded, so a truncated or re-scoped export can't empty the core.

Test opportunities are left out, as everywhere in Pulse. Results are recorded under
``PulseScalar`` ``warehouse_reconcile``.
"""

from __future__ import annotations

import logging
import time

from django.db import transaction
from django.db.models import Max, Q
from django.utils import timezone

logger = logging.getLogger(__name__)

STATUS_KEY = "warehouse_reconcile"
#: The fields a review changes after a visit is first stored. ``usd_to_worker`` follows the
#: status: only approved work pays, so a visit stored while pending gets its value on approval.
REVIEW_FIELDS = ("status", "flagged", "flag_type", "review_status", "usd_to_worker")
#: How often each cursor tier (``PulseCursor.tier``, from the newest visit's age) is walked.
#: Reviews and deletions cluster on recent visits; an opportunity with nothing in 90 days is
#: re-read monthly, so a late change there lands within 30 days.
CADENCE_DAYS = {"hot": 1, "warm": 1, "cold": 7, "dormant": 30}
MASS_DELETE_FLOOR = 100


def _test_opportunities():
    """Test opportunities are left out of the warehouse, as of every Pulse figure."""
    from connect_labs.pulse.models import PulseOpportunity

    return PulseOpportunity.objects.filter(is_test=True).values("opportunity_id")


def _no_access(exc) -> bool:
    """Connect's export answers 404 for an opportunity the poller account cannot see. That is a
    missing grant, not a failure: it is listed apart and retried each night in case access arrives."""
    response = getattr(exc, "response", None)
    return getattr(response, "status_code", None) == 404


class ReconcileRefused(RuntimeError):
    """A page would delete most of the core's rows in its range; nothing was deleted."""


def _page_ids(page) -> list[int]:
    out = []
    for row in page:
        rid = row.get("id")
        if rid is None:
            continue
        try:
            out.append(int(rid))
        except (TypeError, ValueError):
            continue
    return out


def _apply_page(opp_id: int, opp, page, lo: int | None, hi: int, refuse_mass_delete: bool = True) -> dict:
    """Settle the id range ``(lo, hi]`` against one export page. Returns counts."""
    from connect_labs.pulse.models import PulseEvent
    from connect_labs.pulse.normalize import visit_to_event_fields

    incoming = {}
    for row in page:
        fields = visit_to_event_fields(row, opp)
        if fields is not None:
            incoming[fields["connect_visit_id"]] = fields
    returned = set(_page_ids(page))

    in_range = PulseEvent.objects.filter(opportunity_id=opp_id, connect_visit_id__lte=hi)
    if lo is not None:
        in_range = in_range.filter(connect_visit_id__gt=lo)
    held = {e.connect_visit_id: e for e in in_range.only("id", "connect_visit_id", *REVIEW_FIELDS)}

    gone = [vid for vid in held if vid not in returned]
    if refuse_mass_delete and len(gone) > MASS_DELETE_FLOOR and len(gone) * 2 > len(held):
        raise ReconcileRefused(
            f"opp {opp_id}: ids ({lo}, {hi}] would delete {len(gone)} of {len(held)} visits; refused"
        )

    changed = []
    for vid, fields in incoming.items():
        row = held.get(vid)
        if row is None:
            continue
        if any(getattr(row, f) != fields[f] for f in REVIEW_FIELDS):
            for f in REVIEW_FIELDS:
                setattr(row, f, fields[f])
            changed.append(row)
    new = [PulseEvent(**f) for vid, f in incoming.items() if vid not in held]

    with transaction.atomic():
        if gone:
            PulseEvent.objects.filter(opportunity_id=opp_id, connect_visit_id__in=gone).delete()
        if changed:
            PulseEvent.objects.bulk_update(changed, list(REVIEW_FIELDS), batch_size=500)
        if new:
            PulseEvent.objects.bulk_create(new, ignore_conflicts=True, batch_size=500)
    return {"added": len(new), "updated": len(changed), "deleted": len(gone)}


def reconcile_opportunity(client, cursor, *, deadline: float | None = None, page_pause: float = 0.0) -> dict:
    """Walk one opportunity's export forward from where its last reconcile stopped.

    Returns ``{"added", "updated", "deleted", "read", "finished"}``. Progress is saved
    after every page, so a reconcile stopped by ``deadline`` (a ``time.monotonic()``
    value) or an error resumes from its last settled page.
    """
    from connect_labs.pulse import ingest
    from connect_labs.pulse.models import PulseEvent, PulseOpportunity

    opp_id = cursor.opportunity_id
    opp = PulseOpportunity.objects.filter(opportunity_id=opp_id).first()
    if cursor.reconcile_started_at is None:
        cursor.reconcile_started_at = timezone.now()
        cursor.reconcile_from_id = None
        cursor.reconcile_held_max = PulseEvent.objects.filter(opportunity_id=opp_id).aggregate(
            m=Max("connect_visit_id")
        )["m"]
        cursor.save(update_fields=["reconcile_started_at", "reconcile_from_id", "reconcile_held_max"])

    endpoint = f"/export/opportunity/{opp_id}/{ingest.VISITS_ENDPOINT}/"
    params = {"cursor_order": "forward", "page_size": ingest.PAGE_SIZE}
    if cursor.reconcile_from_id:
        params["last_id"] = cursor.reconcile_from_id

    totals = {"added": 0, "updated": 0, "deleted": 0, "read": 0, "finished": False}
    stopped = False
    for page in client.paginate(endpoint, params=params, partial_ok=True):
        if not page:
            continue
        ids = _page_ids(page)
        if not ids:
            continue
        hi = max(ids)
        counts = _apply_page(opp_id, opp, page, cursor.reconcile_from_id, hi)
        for k, v in counts.items():
            totals[k] += v
        totals["read"] += len(page)
        cursor.reconcile_from_id = hi
        cursor.save(update_fields=["reconcile_from_id"])
        if deadline is not None and time.monotonic() >= deadline:
            stopped = True
            break  # declared via partial_ok; resumes from reconcile_from_id
        if page_pause:
            time.sleep(page_pause)

    if stopped:
        return totals

    # The export is exhausted. Rows above the last page that the core already held when
    # the walk started are gone from Connect; newer rows came from the tail meanwhile.
    held_max = cursor.reconcile_held_max
    if held_max is not None and (cursor.reconcile_from_id is None or held_max > cursor.reconcile_from_id):
        tail = PulseEvent.objects.filter(opportunity_id=opp_id, connect_visit_id__lte=held_max)
        if cursor.reconcile_from_id is not None:
            tail = tail.filter(connect_visit_id__gt=cursor.reconcile_from_id)
        n_tail = tail.count()
        if cursor.reconcile_from_id is None and n_tail > MASS_DELETE_FLOOR:
            # An empty export for an opportunity the core holds visits for is not
            # evidence that every visit was deleted (access lost, export down).
            raise ReconcileRefused(f"opp {opp_id}: export returned nothing against {n_tail} held visits; refused")
        if n_tail:
            tail.delete()
        totals["deleted"] += n_tail

    cursor.reconciled_at = timezone.now()
    cursor.reconcile_started_at = None
    cursor.reconcile_from_id = None
    cursor.reconcile_held_max = None
    cursor.save(update_fields=["reconciled_at", "reconcile_started_at", "reconcile_from_id", "reconcile_held_max"])
    totals["finished"] = True
    return totals


def due_cursors(now=None):
    """Visit cursors due a reconcile (``CADENCE_DAYS`` by tier): an unfinished walk first,
    then the longest unreconciled."""
    from datetime import timedelta

    from django.db.models import F

    from connect_labs.pulse import ingest
    from connect_labs.pulse.models import PulseCursor, PulseOpportunity

    now = now or timezone.now()
    due = Q(reconciled_at__isnull=True) | Q(reconcile_started_at__isnull=False)
    for tier, days in CADENCE_DAYS.items():
        # A little slack, so a walk that finished late last night is still due tonight.
        due |= Q(tier=tier, reconciled_at__lt=now - timedelta(days=days) + timedelta(hours=6))
    tests = PulseOpportunity.objects.filter(is_test=True).values("opportunity_id")
    return (
        PulseCursor.objects.filter(endpoint=ingest.VISITS_ENDPOINT)
        .exclude(opportunity_id__in=tests)
        .filter(Q(last_id__isnull=False) | Q(backfill_oldest_id__isnull=False))
        .filter(due)
        .order_by(
            F("reconcile_started_at").asc(nulls_last=True),
            F("reconciled_at").asc(nulls_first=True),
            "opportunity_id",
        )
    )


def run(client, *, max_seconds: int | None = None, opportunity_ids=None, page_pause: float = 0.0) -> dict:
    """Reconcile due opportunities in turn until done or ``max_seconds``; record the result.

    Named opportunities (``opportunity_ids``) are reconciled whether due or not. One run at a time.
    """
    from connect_labs.warehouse.core import LOCK_RECONCILE, session_lock

    with session_lock(LOCK_RECONCILE, "warehouse reconcile"):
        return _run(client, max_seconds=max_seconds, opportunity_ids=opportunity_ids, page_pause=page_pause)


def _run(client, *, max_seconds, opportunity_ids, page_pause) -> dict:
    from connect_labs.pulse import ingest
    from connect_labs.pulse.models import PulseCursor, PulseOpportunity, PulseScalar

    started = time.monotonic()
    deadline = started + max_seconds if max_seconds else None
    if opportunity_ids:
        tests = PulseOpportunity.objects.filter(is_test=True).values("opportunity_id")
        qs = PulseCursor.objects.filter(endpoint=ingest.VISITS_ENDPOINT, opportunity_id__in=opportunity_ids).exclude(
            opportunity_id__in=tests
        )
    else:
        qs = due_cursors()
    summary = {
        "added": 0,
        "updated": 0,
        "deleted": 0,
        "read": 0,
        "finished": 0,
        "refused": [],
        "failed": [],
        "no_access": [],
    }
    per_opp = {}
    for cursor in qs:
        if deadline is not None and time.monotonic() >= deadline:
            break
        try:
            out = reconcile_opportunity(client, cursor, deadline=deadline, page_pause=page_pause)
        except ReconcileRefused as exc:
            summary["refused"].append(str(exc))
            logger.warning("[warehouse] reconcile refused: %s", exc)
            continue
        except Exception as exc:  # noqa: BLE001 -- one opportunity's failure must not stop the rest
            if _no_access(exc):
                summary["no_access"].append(cursor.opportunity_id)
                continue
            summary["failed"].append(f"opp {cursor.opportunity_id}: {type(exc).__name__}: {exc}"[:300])
            logger.warning("[warehouse] reconcile failed for opp %s: %s", cursor.opportunity_id, exc)
            continue
        for k in ("added", "updated", "deleted", "read"):
            summary[k] += out[k]
        summary["finished"] += int(out["finished"])
        if out["added"] or out["updated"] or out["deleted"]:
            per_opp[str(cursor.opportunity_id)] = {k: out[k] for k in ("added", "updated", "deleted")}
    summary["changed_opportunities"] = per_opp
    summary["seconds"] = round(time.monotonic() - started, 1)
    summary["at"] = timezone.now().isoformat()
    PulseScalar.objects.update_or_create(key=STATUS_KEY, defaults={"value": summary})
    logger.info("[warehouse] reconcile: %s", {k: v for k, v in summary.items() if k != "changed_opportunities"})
    return summary


# -- works -------------------------------------------------------------------------------------

WORKS_STATUS_KEY = "warehouse_reconcile_works"


def reconcile_works_opportunity(client, cursor) -> dict:
    """Re-read one opportunity's whole ``completed_works`` export: changes applied, deletions removed.

    ``poll_works`` reads works forward by id only, so a work's later status, payment date or
    amounts, and a work Connect deletes, never arrived. The works stream is small (about 87 MB
    for all history), so the whole of an opportunity is re-read: every row is upserted
    (``ingest._store_works`` updates what changed) and its key noted in a temporary table; then
    works the export no longer returns are deleted. Only works held when the walk started are
    considered, so ones ``poll_works`` adds meanwhile are safe. The same refusals as visits apply.
    """
    from django.db import connection

    from connect_labs.pulse import ingest
    from connect_labs.pulse.models import PulseOpportunity, PulseWork
    from connect_labs.pulse.normalize import work_to_fields

    opp_id = cursor.opportunity_id
    opp = PulseOpportunity.objects.filter(opportunity_id=opp_id).first()
    works = PulseWork._meta.db_table
    held_max = PulseWork.objects.filter(opportunity_id=opp_id).aggregate(m=Max("id"))["m"]
    endpoint = f"/export/opportunity/{opp_id}/{ingest.WORKS_ENDPOINT}/"
    read = 0
    with connection.cursor() as cur:
        cur.execute("CREATE TEMP TABLE IF NOT EXISTS warehouse_seen_works (k varchar(64) PRIMARY KEY)")
        cur.execute("TRUNCATE warehouse_seen_works")
        for page, _next in ingest._paginate_with_next(
            client, endpoint, {"cursor_order": "forward", "page_size": ingest.PAGE_SIZE}
        ):
            if not page:
                continue
            read += len(page)
            ingest._store_works(page, opp)
            keys = sorted({f["work_key"] for f in (work_to_fields(r, opp) for r in page) if f is not None})
            if keys:
                cur.execute(
                    "INSERT INTO warehouse_seen_works (k) SELECT unnest(%s::varchar[]) ON CONFLICT DO NOTHING", [keys]
                )
        deleted = 0
        if held_max is not None:
            gone_sql = (
                f"FROM {works} WHERE opportunity_id = %s AND id <= %s "
                "AND NOT EXISTS (SELECT 1 FROM warehouse_seen_works s WHERE s.k = work_key)"
            )
            cur.execute(f"SELECT count(*) {gone_sql}", [opp_id, held_max])
            gone = cur.fetchone()[0]
            held = PulseWork.objects.filter(opportunity_id=opp_id, id__lte=held_max).count()
            if gone and read == 0 and gone > MASS_DELETE_FLOOR:
                raise ReconcileRefused(
                    f"works opp {opp_id}: export returned nothing against {held} held works; refused"
                )
            if gone > MASS_DELETE_FLOOR and gone * 2 > held:
                raise ReconcileRefused(f"works opp {opp_id}: would delete {gone} of {held} works; refused")
            if gone:
                cur.execute(f"DELETE {gone_sql}", [opp_id, held_max])
                deleted = cur.rowcount
    cursor.reconciled_at = timezone.now()
    cursor.save(update_fields=["reconciled_at"])
    return {"read": read, "deleted": deleted}


def due_works_cursors(now=None):
    """Works cursors due a re-read, by the same tier cadence as visits."""
    from datetime import timedelta

    from django.db.models import F

    from connect_labs.pulse import ingest
    from connect_labs.pulse.models import PulseCursor, PulseOpportunity

    now = now or timezone.now()
    due = Q(reconciled_at__isnull=True)
    for tier, days in CADENCE_DAYS.items():
        due |= Q(tier=tier, reconciled_at__lt=now - timedelta(days=days) + timedelta(hours=6))
    tests = PulseOpportunity.objects.filter(is_test=True).values("opportunity_id")
    return (
        PulseCursor.objects.filter(endpoint=ingest.WORKS_ENDPOINT)
        .exclude(opportunity_id__in=tests)
        .filter(due)
        .order_by(F("reconciled_at").asc(nulls_first=True), "opportunity_id")
    )


def run_works(client, *, max_seconds: int | None = None, opportunity_ids=None) -> dict:
    """Re-read due opportunities' works until done or ``max_seconds``; record the result. One run at a time."""
    from connect_labs.pulse import ingest
    from connect_labs.pulse.models import PulseCursor, PulseScalar
    from connect_labs.warehouse.core import LOCK_RECONCILE_WORKS, session_lock

    with session_lock(LOCK_RECONCILE_WORKS, "warehouse works reconcile"):
        started = time.monotonic()
        if opportunity_ids:
            qs = PulseCursor.objects.filter(endpoint=ingest.WORKS_ENDPOINT, opportunity_id__in=opportunity_ids)
        else:
            qs = due_works_cursors()
        summary = {"read": 0, "deleted": 0, "finished": 0, "refused": [], "failed": [], "no_access": []}
        for cursor in qs:
            if max_seconds and time.monotonic() - started >= max_seconds:
                break
            try:
                out = reconcile_works_opportunity(client, cursor)
            except ReconcileRefused as exc:
                summary["refused"].append(str(exc))
                continue
            except Exception as exc:  # noqa: BLE001 -- one opportunity's failure must not stop the rest
                if _no_access(exc):
                    summary["no_access"].append(cursor.opportunity_id)
                    continue
                summary["failed"].append(f"opp {cursor.opportunity_id}: {type(exc).__name__}: {exc}"[:300])
                logger.warning("[warehouse] works reconcile failed for opp %s: %s", cursor.opportunity_id, exc)
                continue
            summary["read"] += out["read"]
            summary["deleted"] += out["deleted"]
            summary["finished"] += 1
        summary["seconds"] = round(time.monotonic() - started, 1)
        summary["at"] = timezone.now().isoformat()
        PulseScalar.objects.update_or_create(key=WORKS_STATUS_KEY, defaults={"value": summary})
        return summary
