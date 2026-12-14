"""Celery entry points for Pulse ingest.

Three jobs on different clocks:

* ``poll_cheap_tier`` — every 5 min. All opportunities; scope scalars and money.
* ``poll_visit_tail`` — every minute. Only cursors whose tier says they're due.
* ``backfill_visits`` — one-shot, manual. Deliberately not on beat.

Backfill is a separate task from tailing on purpose: it is slow (hours for deep
history) and must never stall the live tail behind it.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime
from datetime import timezone as dt_timezone

from django.db.models import F
from django.utils import timezone

from config import celery_app
from connect_labs.pulse import ingest
from connect_labs.pulse.client import PulseAuthError, get_client
from connect_labs.pulse.models import PulseCursor, PulseOpportunity

logger = logging.getLogger(__name__)

# "Complete to the beginning of time" — recorded when a stream is exhausted, so
# no future request, however deep, re-walks an opportunity with no more history.
_EPOCH = datetime(1970, 1, 1, tzinfo=dt_timezone.utc)

TIER_CHEAP = "cheap"
TIER_TAIL = "tail"
TIER_WORKS = "works"


@celery_app.task(name="connect_labs.pulse.tasks.poll_cheap_tier")
def poll_cheap_tier() -> dict:
    """Refresh opportunity metadata and the scope scalars. One request.

    Everything whose inputs move on the order of hours -- per-service rates, the
    derived country, the denormalised delivery type -- lives in
    ``poll_slow_maintenance`` instead. They were on this five-minute path, and
    measured on prod the task took 17.8s on average (44.6s at worst) to change
    ten rows, because the two backfills issue one UPDATE per opportunity against
    a million-row table whether or not anything disagrees.
    """
    try:
        with get_client() as client:
            scope = ingest.refresh_opportunities(client)
            ingest.ensure_cursors()

        ingest.record_success(TIER_CHEAP)
        return {"scope": scope}
    except PulseAuthError as exc:
        # The expired-refresh-token case. Must be loud: this is the failure that
        # otherwise looks exactly like "no new data".
        ingest.record_failure(TIER_CHEAP, f"auth: {exc}")
        raise
    except Exception as exc:
        ingest.record_failure(TIER_CHEAP, str(exc))
        raise


@celery_app.task(name="connect_labs.pulse.tasks.poll_slow_maintenance")
def poll_slow_maintenance(rate_sample_limit: int = 25) -> dict:
    """The sweeps whose inputs move in hours, not minutes.

    Split off the cheap tier, which runs every five minutes. None of this is
    time-critical:

    * per-service rates are measured payouts that change when a program
      renegotiates, not between polls;
    * an opportunity's country is derived from the modal country of its visits,
      so it only moves when a genuinely new opportunity starts delivering;
    * the delivery-type resync exists to push a *definition* change onto
      history, which happens when the code changes, not when data arrives.

    Each also costs one query per opportunity against ``PulseWork`` (1M rows)
    regardless of whether anything differs, so the cadence is what matters.
    """
    rated = 0
    try:
        with get_client() as client:
            active = PulseOpportunity.objects.filter(is_active=True).order_by("updated_at")[:rate_sample_limit]
            for opp in active:
                try:
                    if ingest.refresh_rate(client, opp) is not None:
                        rated += 1
                except Exception as exc:  # one bad opp must not kill the sweep
                    logger.warning("[pulse] rate refresh failed for opp %s: %s", opp.opportunity_id, exc)

            # Budgets come from a different endpoint and move even more slowly,
            # so they ride the same bounded slice: least recently asked first,
            # every opportunity re-read on a rolling basis.
            budgeted = ingest.refresh_budgets(client, rate_sample_limit)

            # Invoices: unread first, then the oldest-read, so every
            # opportunity is re-read on a rolling basis and a new invoice
            # reaches the cost figures within a few sweeps.
            invoiced = 0
            for opp in PulseOpportunity.objects.filter(is_test=False).order_by(
                F("invoices_synced_at").asc(nulls_first=True)
            )[:rate_sample_limit]:
                try:
                    ingest.refresh_invoices(client, opp)
                    invoiced += 1
                except Exception as exc:  # noqa: BLE001 — one opp must not kill the sweep
                    logger.warning("[pulse] invoice refresh failed for opp %s: %s", opp.opportunity_id, exc)
            if invoiced:
                from connect_labs.pulse import costs

                costs.invalidate()

        countries = ingest.refresh_opportunity_countries()
        reclassified = ingest.reclassify_opportunities()
        services = ingest.resync_service_slugs()
        return {
            "rates_refreshed": rated,
            "reclassified": reclassified,
            "budgets_refreshed": budgeted,
            "invoices_refreshed": invoiced,
            "countries_set": countries,
            "services_resynced": services,
        }
    except PulseAuthError as exc:
        ingest.record_failure(TIER_CHEAP, f"auth: {exc}")
        raise


# One invocation sweeps repeatedly instead of the beat firing more often.
#
# Measured on prod: Celery costs 3-7s of dispatch overhead per invocation --
# calling poll_cheap_tier directly took 5.2-7.6s while Celery reported 8.3-14.1s
# for the same work. So buying freshness by shortening the beat would spend most
# of the extra budget on dispatch, not on polling. Sweeping inside one
# invocation pays that overhead once a minute however fresh the view gets.
#
# Bounded well under the 60s beat so two invocations can never overlap and
# double-poll the same cursors.
SWEEP_INTERVAL_SECONDS = 15
SWEEP_DEADLINE_SECONDS = 50


@celery_app.task(name="connect_labs.pulse.tasks.poll_visit_tail")
def poll_visit_tail(
    limit: int = 40,
    sweep_interval: float = SWEEP_INTERVAL_SECONDS,
    deadline: float = SWEEP_DEADLINE_SECONDS,
) -> dict:
    """Tail user_visits for every due cursor, sweeping repeatedly for ~50s.

    The live view claims to show delivery as it happens, so what matters is the
    lag between a visit reaching Connect and reaching this screen. That is the
    cursor's due interval plus the wait for the next sweep -- previously 60 + 60
    at worst. Now 15 + 15.
    """
    started = time.monotonic()
    stored = polled = sweeps = 0
    touched: set[int] = set()
    try:
        with get_client() as client:
            while True:
                cursors = ingest.due_cursors(limit=limit)
                failed = 0
                last_error = ""
                for cursor in cursors:
                    try:
                        result = ingest.tail_visits(client, cursor)
                        stored += result["stored"]
                        if result["stored"]:
                            touched.add(cursor.opportunity_id)
                        polled += 1
                    except Exception as exc:
                        # Isolate per-opportunity failures: one opp erroring must
                        # not stop the rest of the sweep or freeze the display.
                        failed += 1
                        last_error = str(exc)[:2000]
                        cursor.consecutive_failures += 1
                        cursor.last_error = last_error
                        cursor.last_failed_at = timezone.now()
                        cursor.save(update_fields=["consecutive_failures", "last_error", "last_failed_at"])
                        logger.warning("[pulse] tail failed for opp %s: %s", cursor.opportunity_id, exc)
                sweeps += 1

                # Recorded per sweep, not once at the end: health should reflect
                # the most recent sweep, not the start of a minute-long task.
                #
                # A sweep in which EVERY due cursor failed is not a successful
                # sweep. This used to record success unconditionally, which zeroed
                # `consecutive_failures` and cleared `last_error` on the tier --
                # so 80 cursors could 404 continuously for 27 days (1.7M failed
                # calls) while the tail tier read perfectly healthy and nothing
                # ever raised an alarm. An empty sweep (nothing due) IS healthy;
                # a sweep that tried and failed at everything is not. (#1277)
                if cursors and failed == len(cursors):
                    ingest.record_failure(TIER_TAIL, f"all {failed} due cursor(s) failed; last: {last_error}")
                else:
                    ingest.record_success(TIER_TAIL)

                elapsed = time.monotonic() - started
                if elapsed + sweep_interval >= deadline:
                    break
                time.sleep(sweep_interval)

        if touched:
            ingest.rebuild_rollups(since=_recent_window(), opportunity_ids=touched)
        return {"polled": polled, "stored": stored, "sweeps": sweeps}
    except PulseAuthError as exc:
        ingest.record_failure(TIER_TAIL, f"auth: {exc}")
        raise
    except Exception as exc:
        ingest.record_failure(TIER_TAIL, str(exc))
        raise


def _recent_window():
    from django.utils import timezone

    return timezone.now() - timezone.timedelta(days=4)


@celery_app.task(name="connect_labs.pulse.tasks.backfill_visits", bind=True)
def backfill_visits(
    self,
    days: int = 90,
    opportunity_ids: list[int] | None = None,
    page_pause: float | None = None,
    max_seconds: int | None = None,
    max_pages_per_opp: int | None = None,
) -> dict:
    """Walk history backwards, one opportunity at a time, resumably.

    Manual and one-shot, and the expensive part of the whole system: ~4.6 KB
    per row, because ``user_visits`` ships every form's full JSON and offers no
    way to ask for less. Measured against production: ~330 rows/sec, ~2.25 GB
    and ~84 minutes of pulling for the full 1.67M-visit history.

    Three properties make that survivable, and all three are deliberate:

    * **Per opportunity.** Each opportunity has its own cursor, so the unit of
      work is small and a failure is contained to one program.
    * **Resumable at page granularity.** ``_backfill_one`` commits its cursor
      after every page, so an interrupted run resumes where it stopped rather
      than restarting the opportunity.
    * **Paced.** ``page_pause`` seconds between requests, so a full walk is a
      steady trickle against a production endpoint rather than a flood.

    ``max_seconds`` bounds a single invocation so this can be run repeatedly in
    modest slices; opportunities not reached simply stay incomplete and are
    picked up next time.
    """
    from django.conf import settings
    from django.utils import timezone

    if page_pause is None:
        page_pause = float(getattr(settings, "PULSE_BACKFILL_PAGE_PAUSE", 0.25))

    from django.db.models import Q

    started = time.monotonic()
    cutoff = timezone.now() - timezone.timedelta(days=days)

    # Skip only what is provably complete to AT LEAST this depth. Selecting on
    # `backfill_complete` alone let a shallow pass permanently cap every deeper
    # one -- see PulseCursor.backfill_complete_to. A NULL depth is treated as
    # unknown and re-checked, which costs one request and cannot hide history.
    # Test opportunities are left out of every Pulse figure, and Connect's export
    # 404s many of them to the poller, so walking them only ever fails and leaves
    # them "remaining" forever (connect-labs#3495: 205 of 219 incomplete cursors).
    tests = PulseOpportunity.objects.filter(is_test=True).values("opportunity_id")
    qs = (
        PulseCursor.objects.filter(endpoint=ingest.VISITS_ENDPOINT)
        .exclude(opportunity_id__in=tests)
        .exclude(
            Q(backfill_complete=True) & Q(backfill_complete_to__isnull=False) & Q(backfill_complete_to__lte=cutoff)
        )
    )
    if opportunity_ids:
        qs = qs.filter(opportunity_id__in=opportunity_ids)

    total = 0
    done = 0
    satisfied = 0
    failed = 0
    stopped_early = False

    with get_client(timeout=300.0) as client:
        # Ordered oldest-activity-last so the programs a funder is most
        # likely to ask about are filled in first, and a bounded slice is still
        # useful rather than arbitrary.
        for cursor in qs.order_by("-newest_sync_ts"):
            if max_seconds is not None and (time.monotonic() - started) >= max_seconds:
                stopped_early = True
                break
            before = (cursor.backfill_complete, cursor.backfill_complete_to)
            try:
                total += _backfill_one(client, cursor, cutoff, page_pause=page_pause, max_pages=max_pages_per_opp)
                done += 1
                # "Processed without error" is not progress -- a pass that only
                # re-checks the same opportunities looks identical every time.
                # Progress is a cursor actually changing completion state, and
                # it is what a caller must watch to know another pass can help.
                if (cursor.backfill_complete, cursor.backfill_complete_to) != before:
                    satisfied += 1
            except Exception as exc:
                failed += 1
                logger.warning("[pulse] backfill failed for opp %s: %s", cursor.opportunity_id, exc)

    # Rollups are not rebuilt here: the nightly warehouse transform `rollups` (03:20)
    # rebuilds them whole from the visit rows, including everything this pass stored.

    remaining = (
        PulseCursor.objects.filter(endpoint=ingest.VISITS_ENDPOINT, backfill_complete=False)
        .exclude(opportunity_id__in=tests)
        .count()
    )
    return {
        "stored": total,
        "opportunities_completed": done,
        "opportunities_satisfied": satisfied,
        "opportunities_failed": failed,
        "opportunities_remaining": remaining,
        "stopped_early": stopped_early,
        "elapsed_seconds": round(time.monotonic() - started, 1),
        "cutoff": cutoff.isoformat(),
    }


def _backfill_one(
    client, cursor: PulseCursor, cutoff, *, page_pause: float = 0.0, max_pages: int | None = None
) -> int:
    """Page backwards from newest until we cross the cutoff or run out.

    Progress is committed **after every page**, not at the end. The previous
    version saved once the whole opportunity was done, which meant a task killed
    mid-opportunity -- a deploy, an OOM, a lost token -- threw away everything it
    had pulled for that opportunity and restarted from the same place next time.
    On the largest program (chc, ~1.25M visits) that is not a slow recovery,
    it is a run that can never finish. Saving per page makes the walk genuinely
    resumable: re-running continues from the oldest id already seen.

    ``page_pause`` puts a deliberate gap between requests. A full history walk
    is ~1.6M rows off a production export endpoint that serialises every visit's
    form JSON, so the polite pace matters more than the elapsed time.
    """
    opp = PulseOpportunity.objects.filter(opportunity_id=cursor.opportunity_id).first()
    endpoint = f"/export/opportunity/{cursor.opportunity_id}/{ingest.VISITS_ENDPOINT}/"
    params = {"cursor_order": "reverse", "page_size": ingest.PAGE_SIZE}
    if cursor.backfill_oldest_id:
        params["last_id"] = cursor.backfill_oldest_id

    stored = 0
    finished = False
    exhausted = False
    pages = 0

    for page in client.paginate(endpoint, params=params, partial_ok=True):
        if not page:
            continue
        batch_stored, off_map = ingest._store_events(page, opp)
        stored += batch_stored
        if off_map:
            ingest._bump_off_map(off_map)

        ids = [r.get("id") for r in page if r.get("id")]
        if ids:
            cursor.backfill_oldest_id = min(ids)
            # Forward cursor must also know about these rows, or the tail would
            # re-fetch history it already has.
            cursor.last_id = max(cursor.last_id or 0, max(ids))
            cursor.save(update_fields=["backfill_oldest_id", "last_id"])

        pages += 1

        # Only consider timestamps that actually parsed. `min()` over the raw
        # values returns "" when any row lacks date_created, and "" is falsy --
        # so the cutoff check silently never fired and the walk ran past it.
        stamps = [r.get("date_created") for r in page if r.get("date_created")]
        if stamps and min(stamps) < cutoff.isoformat():
            finished = True
            break  # declared via partial_ok

        if max_pages is not None and pages >= max_pages:
            break  # bounded slice; not finished, so the cursor stays resumable

        if page_pause:
            time.sleep(page_pause)
    else:
        # The generator ended on its own. That is only evidence of "no more
        # history" if we actually SAW something -- an empty response is
        # ambiguous, and `backfill_complete` is sticky, so guessing wrong stops
        # an opportunity being walked ever again.
        #
        # This exact mistake cost a run: 409 opportunities returned zero rows
        # and were marked complete, including ones holding 100k+ unfetched
        # visits (opp 411: 1,000 held against 101,458 lifetime). Requiring a
        # page makes the failure mode "re-check an exhausted opp once per run",
        # which is one cheap empty request, instead of "silently stop pulling
        # real data", which is unrecoverable without a manual reset.
        finished = exhausted = pages > 0

    if finished:
        cursor.backfill_complete = True
        # Record how deep this counts as. Exhausting the stream means there is
        # genuinely nothing older, so it satisfies any future depth; stopping at
        # the cutoff only satisfies requests no deeper than that cutoff.
        cursor.backfill_complete_to = _EPOCH if exhausted else cutoff
        cursor.save(update_fields=["backfill_complete", "backfill_complete_to"])
    elif pages == 0 and cursor.backfill_complete and cursor.backfill_complete_to is None:
        # A completion recorded before depth existed, re-checked at this cutoff,
        # and the stream past backfill_oldest_id had nothing more. The
        # completion claim is not new -- only the depth just verified is --
        # so record it. Without this the cursor can never leave the
        # depth-unknown state (marking complete requires seeing a page), and
        # every run re-requests all such opportunities, forever: observed in
        # production as ~420 empty requests per pass, every pass.
        cursor.backfill_complete_to = cutoff
        cursor.save(update_fields=["backfill_complete_to"])
    return stored


@celery_app.task(name="connect_labs.pulse.tasks.rebuild_rollups")
def rebuild_rollups(days: int = 7) -> int:
    from django.utils import timezone

    return ingest.rebuild_rollups(since=timezone.now() - timezone.timedelta(days=days))


@celery_app.task(name="connect_labs.pulse.tasks.poll_works")
def poll_works(limit: int = 40) -> dict:
    """Tail completed_works — the money and payment-status spine.

    Separate from the visit tail because it is ~25x cheaper per row and carries
    the full history, while the visit tail is deliberately kept to a rolling
    window. This is the stream that answers "how much was earned and paid".
    """
    cursors = [
        c for c in PulseCursor.objects.filter(endpoint=ingest.WORKS_ENDPOINT).order_by("-newest_sync_ts") if c.is_due()
    ][:limit]
    if not cursors:
        ingest.record_success(TIER_WORKS)
        return {"polled": 0, "stored": 0}

    stored = polled = failed = 0
    last_error = ""
    try:
        with get_client() as client:
            for cursor in cursors:
                try:
                    stored += ingest.sync_works(client, cursor)["stored"]
                    polled += 1
                except Exception as exc:
                    failed += 1
                    last_error = str(exc)[:2000]
                    cursor.consecutive_failures += 1
                    cursor.last_error = last_error
                    cursor.last_failed_at = timezone.now()
                    cursor.save(update_fields=["consecutive_failures", "last_error", "last_failed_at"])
                    logger.warning("[pulse] works sync failed for opp %s: %s", cursor.opportunity_id, exc)
        # Same rule as the tail tier: everything failing is not a success (#1277).
        if failed == len(cursors):
            ingest.record_failure(TIER_WORKS, f"all {failed} due cursor(s) failed; last: {last_error}")
        else:
            ingest.record_success(TIER_WORKS)
        return {"polled": polled, "stored": stored}
    except PulseAuthError as exc:
        ingest.record_failure(TIER_WORKS, f"auth: {exc}")
        raise
    except Exception as exc:
        ingest.record_failure(TIER_WORKS, str(exc))
        raise


@celery_app.task(name="connect_labs.pulse.tasks.warm_summary_cache")
def warm_summary_cache() -> int:
    """Recompute the summary the displays open with, so no viewer pays cold.

    The summary aggregates the full-history event table (~18s cold). The cache
    on SummaryView makes repeat loads instant, but somebody still has to be
    first -- and "first" is exactly the funder opening a public link. Warming
    the two unscoped variants (partner names on and off, the only entitlement
    axis) on a timer means the interactive path is always a cache hit; scoped
    requests (a filter applied) are rarer, warm on first use, and ride the
    same TTL.

    Only while someone is WATCHING, though. Four variants take ~54s against a
    60s beat, so warming unconditionally kept one database core busy around the
    clock: measured 2026-10-23, it was ~80% of labs-jj-postgres' active time
    and the whole of the step from ~22% to ~70% baseline CPU, on a day with
    zero summary requests. With no viewer in ``PULSE_SUMMARY_WATCHED_SECONDS``
    it refreshes every ``PULSE_SUMMARY_IDLE_WARM_SECONDS`` instead, and writes a
    TTL that outlives that gap -- so a cold public link is still a cache hit
    (a baseline at most that old, with live events on top), and that viewer's
    request puts the warmer back on the 60s cadence.
    """
    from django.conf import settings
    from django.core.cache import cache
    from django.http import QueryDict

    from connect_labs.pulse.api import SUMMARY_WATCHED_KEY, SummaryView

    ttl = None  # SummaryView's own TTL
    idle_every = getattr(settings, "PULSE_SUMMARY_IDLE_WARM_SECONDS", 900)
    if idle_every and not cache.get(SUMMARY_WATCHED_KEY):
        last = cache.get(_SUMMARY_LAST_WARM_KEY)
        if last is not None and time.time() - last < idle_every:
            return 0
        ttl = idle_every + getattr(settings, "PULSE_SUMMARY_CACHE_SECONDS", 180)

    class _User:
        is_authenticated = True

    class _Anon:
        is_authenticated = False

    class _Req:
        def __init__(self, user, query=""):
            self.GET = QueryDict(query)
            self.user = user

    warmed = 0
    # Both views of fixed costs: the wall opens in either, per the viewer's toggle.
    # The four are one scope, so `shared` scans the history once for all of them.
    shared = {}
    for user in (_User(), _Anon()):
        for query in ("", "costs=spread"):
            SummaryView().get(_Req(user, query), refresh=True, ttl=ttl, shared=shared)
            warmed += 1
    cache.set(_SUMMARY_LAST_WARM_KEY, time.time(), None)
    return warmed


_SUMMARY_LAST_WARM_KEY = "pulse:summary:last_warm:v1"


@celery_app.task(name="connect_labs.pulse.tasks.import_partner_directory")
def import_partner_directory():
    """Pull the organisation registry from the LLO Directory into the database.

    On beat rather than left to a human because the directory is edited by the
    team that owns partner relationships, not by whoever last deployed. A daily
    pull means their correction reaches the board the next morning instead of
    waiting for someone to remember a management command.

    It also removes the bootstrap problem: a fresh environment names nobody
    until this has run once, which is safe — partners render as slugs — but
    looks broken. On beat, it heals itself.

    `eoi=True` because the rounds tab is edited by the same people and carries
    decisions only they can make — which Connect program a round is for, and
    the response sheet's link. Pulling organisations daily but leaving rounds
    to whoever remembers a flag meant a correction to either could sit in the
    sheet indefinitely. It also keeps the access and next-step columns, which
    labs writes from a real read, from going stale.
    """
    from django.core.management import call_command

    call_command("marketplace_import", eoi=True)


@celery_app.task(name="connect_labs.pulse.tasks.warehouse_transforms")
def warehouse_transforms() -> dict:
    """Nightly: rebuild every warehouse transform from the synced core (connect_labs/warehouse)."""
    from connect_labs.warehouse import transforms

    return transforms.run_all()


@celery_app.task(name="connect_labs.pulse.tasks.warehouse_reconcile")
def warehouse_reconcile(max_seconds: int = 7200, opportunity_ids: list[int] | None = None) -> dict:
    """Nightly: make the core's visits match Connect (status changes, deletions).

    Bounded by ``max_seconds`` and resumable per page, so the estate is covered over
    as many nights as it takes; see connect_labs/warehouse/reconcile.py.
    """
    from django.conf import settings

    from connect_labs.warehouse import reconcile

    pause = float(getattr(settings, "PULSE_BACKFILL_PAGE_PAUSE", 0.25))
    with get_client(timeout=300.0) as client:
        return reconcile.run(client, max_seconds=max_seconds, opportunity_ids=opportunity_ids, page_pause=pause)


@celery_app.task(name="connect_labs.pulse.tasks.warehouse_reconcile_works")
def warehouse_reconcile_works(max_seconds: int = 3600) -> dict:
    """Nightly: re-read due opportunities' works so later status, payment and deletions arrive
    (connect_labs/warehouse/reconcile.py, ``run_works``)."""
    from connect_labs.warehouse import reconcile

    with get_client(timeout=300.0) as client:
        return reconcile.run_works(client, max_seconds=max_seconds)


@celery_app.task(name="connect_labs.pulse.tasks.boundary_releases")
def boundary_releases() -> dict:
    """Monthly: which boundary layers have a newer release (connect_labs/labs/admin_boundaries/releases.py)."""
    from connect_labs.labs.admin_boundaries import releases
    from connect_labs.pulse.models import PulseScalar

    result = releases.check()
    PulseScalar.objects.update_or_create(key=releases.STATUS_KEY, defaults={"value": result})
    return result
