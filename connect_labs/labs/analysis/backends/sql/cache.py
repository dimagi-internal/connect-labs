"""
SQL cache manager for the analysis framework.

Handles reading/writing cache data to PostgreSQL tables.
"""

import logging
import random
import time
from datetime import date, datetime, timedelta

import sentry_sdk
from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.db.models import Min, Q, Subquery
from django.db.models.fields.json import KeyTextTransform
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime

from connect_labs.labs.analysis.backends.sql.models import (
    ComputedEntityCache,
    ComputedFLWCache,
    ComputedVisitCache,
    RawVisitCache,
)
from connect_labs.labs.analysis.config import (
    USER_VISITS_RAW_SLOT,
    USER_VISITS_SOURCE,
    AnalysisPipelineConfig,
    raw_cache_slot,
)
from connect_labs.labs.analysis.utils import get_config_hash

logger = logging.getLogger(__name__)


def filter_computed_visits(queryset, filters: dict | None):
    """Apply a pipeline's `filters` to a ComputedVisitCache queryset (read-time filtering).

    `entity_id` and `status` are columns; every other key is a computed field and
    matches by JSONB containment. A list value means "any of these" (as it does for
    `status`): one containment per element, OR-ed, plus the whole-value containment
    so an array-valued computed field filtered by an array still matches as before.
    A scalar value is a single containment, unchanged.
    """
    for key, value in (filters or {}).items():
        if key == "entity_id":
            queryset = queryset.filter(entity_id=value)
        elif key == "status":
            queryset = queryset.filter(status__in=value) if isinstance(value, list) else queryset.filter(status=value)
        elif isinstance(value, list):
            match = Q(computed_fields__contains={key: value})
            for element in value:
                match |= Q(computed_fields__contains={key: element})
            queryset = queryset.filter(match)
        else:
            queryset = queryset.filter(computed_fields__contains={key: value})
    return queryset


def raw_row(
    opportunity_id: int, slot_id: int, v: dict, visit_count: int, expires_at, images_fetched: bool, changed_at
) -> RawVisitCache:
    """One visit dict (``visit_record.record_to_visit_dict``) as an unsaved raw-cache row: the one mapping
    every writer of Connect visits uses, so a whole fetch and the change feed store identical rows."""
    return RawVisitCache(
        opportunity_id=opportunity_id,
        pipeline_id=slot_id,
        visit_count=visit_count,
        expires_at=expires_at,
        images_fetched=images_fetched,
        changed_at=changed_at,
        visit_id=v.get("id", 0),
        username=v.get("username") or "",
        deliver_unit=v.get("deliver_unit") or "",
        deliver_unit_id=v.get("deliver_unit_id"),
        entity_id=v.get("entity_id") or "",
        entity_name=v.get("entity_name") or "",
        visit_date=_parse_date(v.get("visit_date")),
        status=v.get("status") or "",
        reason=v.get("reason") or "",
        location=v.get("location") or "",
        flagged=v.get("flagged") or False,
        flag_reason=v.get("flag_reason") or {},
        form_json=v.get("form_json") or {},
        completed_work=v.get("completed_work") or {},
        status_modified_date=_parse_datetime(v.get("status_modified_date")),
        review_status=v.get("review_status") or "",
        review_created_on=_parse_datetime(v.get("review_created_on")),
        justification=v.get("justification") or "",
        date_created=_parse_datetime(v.get("date_created")),
        completed_work_id=v.get("completed_work_id"),
        images=v.get("images") or [],
        user_id=v.get("user_id") or "",
        user_visit_id=v.get("user_visit_id") or "",
    )


class CacheConcurrencyError(Exception):
    """
    Raised when a cache write conflicts with another writer mid-flight.

    Two pipeline runs targeting the same (opportunity, config) bucket can
    race in the cache layer: each tries to write its full row set, and
    without the unique constraint they used to silently both succeed —
    producing 2x rows. We added unique indexes (see migration 0011);
    concurrent writers now collide on insert, and the loser raises this
    error instead of corrupting the cache.

    Callers (the pipeline view) should treat this as terminal: emit a
    clean SSE error explaining a parallel run is already in flight, and
    stop. The user should retry — by then the winning writer has
    finished and a cache hit is likely.

    Attributes:
        table: the cache table name where the conflict occurred (for logs)
        opportunity_id: opp the conflict applied to
    """

    def __init__(self, message: str, *, table: str, opportunity_id: int | None = None):
        super().__init__(message)
        self.table = table
        self.opportunity_id = opportunity_id


class DuplicateSourceVisitsError(CacheConcurrencyError):
    """The visit source itself repeats visit ids, so no write of it can succeed.

    The unique index that catches a concurrent writer also fires when one fetch
    hands back the same ``visit_id`` twice, and the two used to share one message:
    "the export API likely returned the same visit_id twice ... Retry should
    succeed". A retry re-reads the same source, so for a deterministic source -- a
    synthetic opportunity's ``user_visits.json`` fixture above all -- it fails
    identically every time, and the message named no id to go and fix.

    Detected BEFORE the insert, so it never reaches the database. Subclasses
    ``CacheConcurrencyError`` so every existing handler still treats it as
    terminal; the pipeline view checks for it first to report what happened.
    """

    def __init__(self, *, opportunity_id: int | None, duplicate_ids: list[str], total_rows: int):
        self.duplicate_ids = duplicate_ids
        self.total_rows = total_rows
        sample = ", ".join(duplicate_ids[:5]) + (" ..." if len(duplicate_ids) > 5 else "")
        super().__init__(
            f"The visit source for opp {opportunity_id} repeats {len(duplicate_ids)} visit id(s) "
            f"across {total_rows} rows (e.g. {sample}). Each visit id must be unique within an "
            f"opportunity, so the cache cannot store this set and a retry will fail the same way. "
            f"For a synthetic opportunity, fix the duplicate ids in its user_visits.json fixture "
            f"and call synthetic_reload_fixtures.",
            table="labs_raw_visit_cache",
            opportunity_id=opportunity_id,
        )


class RawCacheWriteRefused(CacheConcurrencyError):
    """A raw-cache writer would have published fewer rows than it walked, so it published nothing.

    A slot's ``visit_count`` label is what ``has_valid_raw_cache`` compares against
    the opportunity's visit count, so a label above the rows it sits on makes a short
    copy look complete. That is how opp 2230 served 143 of its 2,643 visits
    (2026-10-24): two walkers of one cold slot, each finalize deleting the other's
    rows, the second labelling its survivors with what it had downloaded. A writer
    now publishes only when every row it walked is still there, and labels them with
    the number it promoted.

    ``peer_published`` is True when the refusal was a peer finalizing the same
    generation at the same instant (the unique key collided): the peer's copy stands
    and is complete, so a caller can serve it. Otherwise rows went missing under the
    writer, and whatever the slot already held is untouched.
    """

    def __init__(self, message: str, *, opportunity_id: int | None, walked: int, held: int, peer_published: bool):
        super().__init__(message, table="labs_raw_visit_cache", opportunity_id=opportunity_id)
        self.walked = walked
        self.held = held
        self.peer_published = peer_published


class _Unpublishable(Exception):
    """Rolls a finalize back from inside its transaction; never leaves this module."""

    def __init__(self, held: int):
        super().__init__(held)
        self.held = held


def _raise_if_duplicate_visit_ids(visit_dicts, opportunity_id) -> None:
    """Fail loudly, naming the ids, when one fetch repeats a visit id (see DuplicateSourceVisitsError)."""
    seen: set[str] = set()
    dups: list[str] = []
    for v in visit_dicts:
        key = str(v.get("id", 0))
        if key in seen:
            if key not in dups:
                dups.append(key)
        else:
            seen.add(key)
    if dups:
        raise DuplicateSourceVisitsError(
            opportunity_id=opportunity_id, duplicate_ids=dups, total_rows=len(visit_dicts)
        )


# Default cache TTL. Read from settings to allow dev override.
# Production: 1 hour. Local dev: configurable via PIPELINE_CACHE_TTL_HOURS.
DEFAULT_TTL_HOURS = 1

# A hold writes this much past what was asked, so asking again soon writes nothing.
# Moving an expiry rewrites every row of the slot (and its index entries), and holds
# repeat: each pipeline of a workflow holds the opportunity's one shared visits slot,
# and each batch of a history rebuild holds them all. Aiming at exactly now + minutes
# made every repeat a full rewrite that bought seconds.
#
# The slack is half the hold (between HOLD_SLACK and HOLD_SLACK_MAX), not a flat 15
# minutes: with 15, a 90-minute hold repeated every 20 minutes still rewrote the whole
# slot on every repeat, and the two TTL UPDATEs were the heaviest statements on the
# shared labs database (2026-12: ~1s each, tens of calls a minute, ~1.7M rows an hour).
HOLD_SLACK = timedelta(minutes=15)
HOLD_SLACK_MAX = timedelta(minutes=60)
# Shorter extensions (the shrink guard's re-check, lending to a peer's rebuild) are short
# on purpose and never land past where they were asked to. They still must not rewrite
# the slot on every call: lending runs once per request that arrives while a rebuild is
# in flight, and aiming at exactly now + minutes moved every row again on each of them.
# So a row that still has half the window left is left alone.
HOLD_SLACK_FROM_MINUTES = 60


def _hold_window(now, minutes: int):
    """``(needed, write)``: rows expiring before ``needed`` are moved to ``write``.

    A long hold (``HOLD_SLACK_FROM_MINUTES`` or more) guarantees the full window and
    writes past it, so repeating it inside the slack writes nothing. A short one never
    writes past ``now + minutes`` and guarantees at least half of it.
    """
    asked = now + timedelta(minutes=minutes)
    if minutes >= HOLD_SLACK_FROM_MINUTES:
        slack = min(max(timedelta(minutes=minutes) / 2, HOLD_SLACK), HOLD_SLACK_MAX)
        return asked, asked + slack
    return now + timedelta(minutes=minutes) / 2, asked


def _parse_date(value) -> date | None:
    """Parse a date value from various formats."""
    if value is None:
        return None
    if isinstance(value, date):
        return value
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, str):
        # Try parsing as datetime first (for ISO format with time)
        dt = parse_datetime(value)
        if dt:
            return dt.date()
        # Try parsing as date
        return parse_date(value)
    return None


def _parse_datetime(value) -> datetime | None:
    """Parse a datetime value from various formats."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        return parse_datetime(value)
    return None


def note_replaced(opportunity_id: int, slot_id: int | None, stored: int) -> None:
    """A writer replaced a slot's rows whole: stages kept up to date from it must rebuild (``incremental``).

    Only a slot that already has a state is touched, so sources without a change feed pay one
    UPDATE that matches nothing. ``stored`` is how many rows it wrote.
    """
    from django.db.models import F

    from connect_labs.labs.analysis.backends.sql.models import RawSlotState

    note_visits_read(opportunity_id, slot_id, stored)
    if slot_id is None:
        return
    RawSlotState.objects.filter(opportunity_id=opportunity_id, slot_id=slot_id).update(
        changed_through=timezone.now(), source_cursor={}, generation=F("generation") + 1
    )


#: How long the time of an opportunity's last visit load is remembered. The rows live an hour; this outlives them.
_LAST_READ_SECONDS = 30 * 24 * 60 * 60


def _last_read_key(opportunity_id: int) -> str:
    return f"raw_visits_last_read:{opportunity_id}"


def _read_empty_key(opportunity_id: int) -> str:
    return f"raw_visits_read_empty:{opportunity_id}"


def note_visits_read(opportunity_id: int, slot_id: int | None, stored: int) -> None:
    """The opportunity's visits were just stored: remember when, past the rows' own deletion. A load of no visits
    leaves no row, so for as long as rows would live it is remembered as one (``visits_read_empty``)."""
    from django.conf import settings

    if slot_id != USER_VISITS_RAW_SLOT:
        return
    now = timezone.now().isoformat()

    def remember():
        cache.set(_last_read_key(opportunity_id), now, timeout=_LAST_READ_SECONDS)
        if stored:
            cache.delete(_read_empty_key(opportunity_id))
        else:
            hours = getattr(settings, "PIPELINE_CACHE_TTL_HOURS", DEFAULT_TTL_HOURS)
            cache.set(_read_empty_key(opportunity_id), now, timeout=int(hours * 3600))

    transaction.on_commit(remember, robust=True)


def visits_read_empty(opportunity_ids) -> dict[int, str]:
    """When each opportunity's visits were loaded and there were none (ISO), until that load expires or is cleared."""
    found = cache.get_many([_read_empty_key(o) for o in opportunity_ids])
    return {o: found[_read_empty_key(o)] for o in opportunity_ids if _read_empty_key(o) in found}


def visits_last_read(opportunity_ids) -> dict[int, str]:
    """When each opportunity's visits were last stored (ISO), though the rows may since be gone. Those known only."""
    found = cache.get_many([_last_read_key(o) for o in opportunity_ids])
    return {o: found[_last_read_key(o)] for o in opportunity_ids if _last_read_key(o) in found}


def forget_progress(opportunity_id: int, *, config_hash: str | None = None) -> None:
    """Drop what slots and stages kept up to date in place recorded about rows that are being deleted.

    Every delete of cached rows calls this first: a stage whose rows are gone but whose state still
    says it has carried every change would never rebuild them (``incremental``). With
    ``config_hash`` only that config's stages; without, the opportunity's slots and stages too.
    """
    from connect_labs.labs.analysis.backends.sql.models import RawSlotState, StageState

    stages = StageState.objects.filter(opportunity_id=opportunity_id)
    if config_hash is not None:
        stages.filter(config_hash=config_hash).delete()
        return
    stages.delete()
    RawSlotState.objects.filter(opportunity_id=opportunity_id).delete()
    cache.delete(_read_empty_key(opportunity_id))


class SQLCacheManager:
    """
    Manages SQL-based caching for analysis results.

    Four cache levels:
    - Raw visits: One row per visit, shared across configs
    - Computed visits: One row per visit per config
    - Computed FLWs: One row per FLW per config
    - Computed entities: One row per linking_field value per config
    """

    def __init__(
        self,
        opportunity_id: int,
        config: AnalysisPipelineConfig | None = None,
        *,
        pipeline_id: int | None = None,
    ):
        self.opportunity_id = opportunity_id
        self.config = config
        self.config_hash = get_config_hash(config) if config else None
        # Pipeline-id discriminator for the raw cache (#116). Prefer the
        # explicit `pipeline_id` kwarg (used by the raw-fetch path which
        # only knows the data source, not the full config) and fall back
        # to the config's pipeline_id. None means "legacy/ad-hoc caller
        # without a pipeline id" — those callers share a single None-tagged
        # slot per opportunity.
        if pipeline_id is not None:
            self.pipeline_id = pipeline_id
        else:
            self.pipeline_id = config.pipeline_id if config else None
        # The RAW slot is not the pipeline id (#1921): every reader of the
        # user_visits export shares one slot per opportunity, and only other
        # sources keep a per-pipeline slot (#116). A manager built WITHOUT a
        # config is the raw-fetch path, which only ever walks user_visits.
        # `pipeline_id` above still keys the computed caches. A Google Drive
        # source shares a slot with every pipeline on the same read target; the
        # pipeline layer gates each read with that pipeline's own stamp.
        source_type = config.data_source.type if config else USER_VISITS_SOURCE
        self.raw_slot_id = raw_cache_slot(self.pipeline_id, source_type, config.data_source if config else None)
        from django.conf import settings

        ttl_hours = getattr(settings, "PIPELINE_CACHE_TTL_HOURS", DEFAULT_TTL_HOURS)
        self.ttl = timedelta(hours=ttl_hours)
        if source_type == "hq_store":
            # A CommCare project's cache is invalidated by its sync (hqdata.sync clears the
            # project's scope when rows change), so the clock is only the upper bound on
            # trusting it. Cached results are what a persistent project keeps instead of
            # rebuilding hourly.
            self.ttl = timedelta(hours=getattr(settings, "HQ_PIPELINE_CACHE_TTL_HOURS", 24 * 30))
        elif source_type == "gdrive":
            # A Drive cache is invalidated by its files changing, checked on every
            # read (gdrive_freshness); the expiry is only the upper bound on trusting
            # it without a re-read.
            from connect_labs.labs.analysis.backends.sql.gdrive_freshness import max_age

            self.ttl = max_age()

    def _raw_filter(self):
        """Base filter for this manager's slot of RawVisitCache.

        Scopes by (opportunity_id, raw slot): the shared user_visits slot for a
        visits reader, the pipeline's own slot for any other source -- so a visits
        pipeline never sees registrations rows, etc. (#116, #1921).
        """
        return {"opportunity_id": self.opportunity_id, "pipeline_id": self.raw_slot_id}

    def _get_expires_at(self):
        return timezone.now() + self.ttl

    # -------------------------------------------------------------------------
    # Raw Visit Cache
    # -------------------------------------------------------------------------

    def has_valid_raw_cache(self, expected_visit_count: int, tolerance_pct: int = 100) -> bool:
        """Check if we have valid raw visit cache.

        Args:
            expected_visit_count: The live visit count from the opportunity.
            tolerance_pct: Accept cache if it has >= this % of expected visits.
                           100 = strict (default), 95 = accept if >=95% of visits cached.

        Valid means the slot's live generation is WHOLE (it holds as many rows as its
        label claims; see ``raw_generation``) and its label reaches the expected count.
        The label alone used to decide, so a copy that had lost rows after it was
        labelled was served as complete -- and with no expected count (a headless
        caller passes 0) any unexpired rows at all were accepted. A short slot now
        reads as a miss, and the rebuild that follows replaces it: it heals on the
        next read instead of living out its TTL, or a hold's extension of it.
        """
        min_count = int(expected_visit_count * tolerance_pct / 100) if tolerance_pct < 100 else expected_visit_count
        generation = self.raw_generation()
        if generation is None:
            return False
        label, rows = generation
        if rows < label:
            logger.warning(
                "[SQLCache] opp %s slot %s holds %s rows under a label of %s -- treating as a miss so it is rebuilt",
                self.opportunity_id,
                self.raw_slot_id,
                rows,
                label,
            )
            return False
        return label >= min_count

    def raw_generation(self, *, ignore_ttl: bool = False) -> tuple[int, int] | None:
        """``(label, rows)`` for the slot's live finalized generation, or None when it has none.

        The generation is the largest label, as every reader serves it (see
        ``_one_generation``). ``rows`` is how many rows carry that label. Every row
        of a generation is written with one expiry and moved together, so the count
        needs no expiry filter, and it runs on the unique index's
        (opportunity_id, pipeline_id, visit_count) prefix.
        """
        live = RawVisitCache.objects.filter(**self._raw_filter(), visit_count__gt=0)
        if not ignore_ttl:
            live = live.filter(expires_at__gt=timezone.now())
        label = live.order_by("-visit_count").values_list("visit_count", flat=True).first()
        if label is None:
            return None
        rows = RawVisitCache.objects.filter(**self._raw_filter(), visit_count=label).count()
        return label, rows

    def whole_raw_visit_count(self, *, ignore_ttl: bool = False) -> int:
        """Rows in the slot's live generation, or 0 when it is empty or SHORT of its label.

        What anything that is about to rely on, lend or hold a slot should ask: a
        short copy is not a copy.
        """
        generation = self.raw_generation(ignore_ttl=ignore_ttl)
        if generation is None:
            return 0
        label, rows = generation
        return rows if rows >= label else 0

    @staticmethod
    def _one_generation(qs):
        """Narrow a raw-slot queryset to a single finalized generation.

        Every writer leaves one ``visit_count`` label on a slot -- a full
        rebuild's finalize deletes every other row, a top-up re-stamps the old
        rows onto the new label -- so on a healthy slot this changes nothing.
        But two rebuilds that commit concurrently can each keep their own rows,
        and since the unique key includes ``visit_count``, two labels of the
        same visits never collide. Readers then got every visit twice: the
        visit-level computed write collided with itself (reported, misleadingly,
        as "another pipeline run is in flight"), and the shrink guard's baseline
        doubled, so a correct refresh read as a 50% shrink and was thrown away
        -- the slot could not heal. Seen 2026-09-23 as 118,309 rows for ~59.7k
        visits. Serving the largest generation keeps every reader at one copy;
        the next finalize deletes the other, as it always did.
        """
        largest = qs.order_by("-visit_count").values("visit_count")[:1]
        return qs.filter(visit_count=Subquery(largest))

    def get_raw_visit_count(self) -> int:
        """Get count of cached raw visits (excludes in-progress sentinel rows)."""
        return self._one_generation(
            RawVisitCache.objects.filter(
                **self._raw_filter(),
                visit_count__gt=0,
                expires_at__gt=timezone.now(),
            )
        ).count()

    def get_raw_visit_count_ignoring_ttl(self) -> int:
        """Count of raw visit rows currently occupying this slot, regardless of
        whether their TTL has already lapsed (excludes in-progress sentinel rows).

        Used as the "what's about to be replaced" baseline for the shrink guard
        in backend.py. A naturally TTL-expired cache is exactly the case that
        guard exists to protect -- by the time a fetch reaches that guard, the
        cache is a "miss" precisely because it *is* expired, so get_raw_visit_count
        (which filters on expires_at__gt=now()) would always read 0 there and
        silently disable the guard for the one scenario it was built for.

        Counts ONE generation (see ``_one_generation``): measured against every
        row of a doubled slot, a correct refresh looks like a 50% shrink.
        """
        return self._one_generation(
            RawVisitCache.objects.filter(
                **self._raw_filter(),
                visit_count__gt=0,
            )
        ).count()

    def get_stored_visits_queryset(self):
        """The slot's live generation whether or not its TTL has lapsed (see ``get_raw_visits_queryset``)."""
        return self._one_generation(RawVisitCache.objects.filter(**self._raw_filter(), visit_count__gt=0))

    def _raw_fetch_anomaly_cache_key(self) -> str:
        return f"raw_fetch_anomaly:{self.opportunity_id}:{self.raw_slot_id}"

    def get_pending_raw_fetch_anomaly(self) -> dict | None:
        """Anomaly the shrink guard (see backend.py) recorded for THIS slot, if
        the cache is still serving old/fallback data rather than a confirmed-
        good refresh.

        Without this, the anomaly only ever surfaced on the exact request that
        exhausted the guard's retries: extend_raw_cache_ttl() makes the old
        rows look like an ordinary valid cache again, so the very next
        request -- a page reload, a different tab, a scheduled job -- would
        take the plain cache-HIT branch and silently drop the flag. Backed by
        Django's cache framework rather than a DB column: this is a
        short-lived, best-effort UI signal, not data of record, so losing it
        early (e.g. an eviction) just means the banner stops a bit sooner --
        never a correctness problem for the actual cached visits.
        """
        return cache.get(self._raw_fetch_anomaly_cache_key())

    def set_pending_raw_fetch_anomaly(self, anomaly: dict, minutes: int):
        """Record `anomaly` so get_pending_raw_fetch_anomaly() keeps surfacing
        it on cache-HIT reads until cleared or it times out on its own."""
        cache.set(self._raw_fetch_anomaly_cache_key(), anomaly, timeout=minutes * 60)

    def clear_pending_raw_fetch_anomaly(self):
        """Called once a fetch is accepted as good -- the data's confirmed
        fresh again, so any earlier flag no longer applies."""
        cache.delete(self._raw_fetch_anomaly_cache_key())

    def extend_raw_cache_ttl(self, minutes: int):
        """Push out expiry on the CURRENT finalized raw cache rows, without
        touching their data.

        Used when a fresh fetch came back suspiciously smaller than what's
        already cached (see RAW_CACHE_SHRINK_THRESHOLD_PCT in backend.py) --
        we keep serving the old, larger, still-good rows rather than
        overwrite them, but we don't want to wait out the full TTL before
        checking again, since whatever caused the undercount (replica lag,
        a network blip) may already have resolved. Only extends forward
        (`expires_at__lt`) so this never SHORTENS an already-longer-lived
        entry.

        Never extends a SHORT slot (fewer rows than its label, see
        ``whole_raw_visit_count``): its expiry is what replaces it, and a hold
        (``ensure_visit_cache`` holds for up to three hours) would otherwise keep a
        partial copy in service long after its TTL. Returns the rows extended: 0 when
        they already last that long (see ``HOLD_SLACK``).
        """
        generation = self.raw_generation(ignore_ttl=True)
        if generation is not None and generation[1] < generation[0]:
            logger.warning(
                "[SQLCache] not extending opp %s slot %s: %s rows under a label of %s",
                self.opportunity_id,
                self.raw_slot_id,
                generation[1],
                generation[0],
            )
            return 0
        needed, new_expiry = _hold_window(timezone.now(), minutes)
        return RawVisitCache.objects.filter(
            **self._raw_filter(),
            visit_count__gt=0,
            expires_at__lt=needed,
        ).update(expires_at=new_expiry)

    def hold_computed_caches(self, minutes: int) -> int:
        """Push out expiry on this slot's LIVE computed caches -- visit, entity and FLW.

        The computed caches outlive the raw cache they were built from, and are what a
        pipeline answers from; a job that reads them across an hour-long walk (a
        history rebuild) otherwise watches them expire and get deleted mid-walk. Only
        rows still unexpired are touched, so this never resurrects stale results, and
        only forward (`expires_at__lt`), so it never shortens a longer-lived entry.
        Returns the number of rows moved: 0 when they already last that long (see
        ``HOLD_SLACK``).
        """
        from connect_labs.labs.analysis.backends.sql.models import (
            ComputedEntityCache,
            ComputedFLWCache,
            ComputedVisitCache,
        )

        now = timezone.now()
        needed, new_expiry = _hold_window(now, minutes)
        held = 0
        for model in (ComputedVisitCache, ComputedEntityCache, ComputedFLWCache):
            held += model.objects.filter(
                opportunity_id=self.opportunity_id,
                pipeline_id=self.pipeline_id,
                expires_at__gt=now,
                expires_at__lt=needed,
            ).update(expires_at=new_expiry)
        return held

    def _raw_row(self, v: dict, visit_count: int, expires_at, images_fetched: bool, changed_at) -> RawVisitCache:
        """One visit dict as an unsaved row of this manager's slot."""
        return raw_row(self.opportunity_id, self.raw_slot_id, v, visit_count, expires_at, images_fetched, changed_at)

    def store_raw_visits(self, visit_dicts: list[dict], visit_count: int, images_fetched: bool = False):
        """
        Store raw visit data to SQL cache.

        Args:
            visit_dicts: List of visit dicts (from `record_to_visit_dict`)
            visit_count: Total visit count for invalidation
            images_fetched: True when the fetch asked Connect for images, so an
                empty `images` on a row means the visit HAS no photo.
        """
        _raise_if_duplicate_visit_ids(visit_dicts, self.opportunity_id)
        expires_at = self._get_expires_at()
        # The label is the number of rows written, whatever the caller passed: it is
        # what has_valid_raw_cache trusts, so it may never claim rows that are not here.
        label = len(visit_dicts)
        if visit_count != label:
            logger.info(
                "[SQLCache] opp %s slot %s: labelling %s stored rows by their count, not the %s passed",
                self.opportunity_id,
                self.raw_slot_id,
                label,
                visit_count,
            )

        # Build rows first (outside transaction for speed)
        changed_at = timezone.now()
        rows = [self._raw_row(v, label, expires_at, images_fetched, changed_at) for v in visit_dicts]

        # DELETE-then-INSERT scoped to (opportunity_id, pipeline_id) so
        # concurrent pipelines for the same opp don't clobber each other
        # (#116). The unique constraint
        # (opportunity_id, pipeline_id, visit_count, visit_id) catches
        # within-pipeline concurrent writers (one wins, the loser raises
        # CacheConcurrencyError — #109). Only FINALIZED rows are replaced: a
        # streaming writer's in-progress sentinel rows (negative visit_count)
        # belong to that writer, and deleting them is how its finalize ended up
        # publishing a short copy (see store_raw_visits_finalize).
        #
        # The loser writes once more. The index refuses it only when the other run has
        # committed, so the second DELETE sees those rows and replaces them, exactly as
        # if this run had started a moment later. A second refusal is reported.
        def replace():
            with transaction.atomic():
                RawVisitCache.objects.filter(**self._raw_filter(), visit_count__gt=0).delete()
                RawVisitCache.objects.bulk_create(rows, batch_size=1000)
                note_replaced(self.opportunity_id, self.raw_slot_id, label)

        try:
            try:
                replace()
            except IntegrityError:
                logger.info("[SQLCache] opp %s: another run stored these visits first; replacing", self.opportunity_id)
                replace()
        except IntegrityError as e:
            raise CacheConcurrencyError(
                f"Concurrent write to RawVisitCache for opp {self.opportunity_id} "
                f"pipeline {self.pipeline_id} detected. Another run is in flight "
                f"for the same (opportunity, pipeline). Retry — a cache hit is likely.",
                table="labs_raw_visit_cache",
                opportunity_id=self.opportunity_id,
            ) from e

        logger.info(
            f"[SQLCache] Stored {len(rows)} raw visits for opp {self.opportunity_id} " f"pipeline {self.pipeline_id}"
        )

    def get_raw_delta_anchor(self):
        """What an incremental top-up would need, or None when one is unsafe.

        Returns ``(visible_count, max_visit_id, expires_at)``.

        The high-water mark is computed in Python rather than with a SQL ``Max``:
        ``visit_id`` is a CharField, so the database would order it
        lexicographically ("9" > "10") and hand back a mark that silently skips
        rows. Casting instead would raise on the first non-numeric id, in
        production, inside a request. Scanning one column is cheap next to the
        40k-row HTTP pagination this exists to avoid, and it gives the
        all-ids-are-numeric guard for free: anything unparseable returns None and
        the caller does a normal full rebuild.
        """
        rows = list(
            RawVisitCache.objects.filter(**self._raw_filter(), visit_count__gt=0).values_list(
                "visit_id", "visit_count", "expires_at"
            )
        )
        if not rows:
            return None

        visit_ids = [r[0] for r in rows]
        numeric = [int(v) for v in visit_ids if v is not None and v.lstrip("-").isdigit()]
        if len(numeric) != len(visit_ids):
            logger.info(
                "[SQLCache] opp %s pipeline %s has non-numeric visit ids — no delta anchor",
                self.opportunity_id,
                self.pipeline_id,
            )
            return None

        counts = {r[1] for r in rows}
        if len(counts) != 1:
            # Mixed visit_count means a writer is mid-finalize; a top-up now
            # could not re-stamp the set coherently.
            return None

        label = counts.pop()
        if len(rows) != label:
            # A short slot (rows lost after it was labelled) cannot anchor a top-up:
            # the delta would be sized against the label, fetch only what is above the
            # high-water mark, and re-stamp the survivors as if they were all there.
            # Only a full rebuild recovers the missing rows.
            logger.warning(
                "[SQLCache] opp %s slot %s holds %s rows under a label of %s -- no delta anchor",
                self.opportunity_id,
                self.raw_slot_id,
                len(rows),
                label,
            )
            return None

        return label, max(numeric), max(r[2] for r in rows)

    def store_raw_visits_append_start(self, expires_at, images_fetched: bool = False):
        """Prepare to ADD rows to the existing cache rather than replace it.

        Same sentinel trick as ``store_raw_visits_start`` so the new rows stay
        invisible until finalize — but the expiry is INHERITED from the rows
        already there, never refreshed. ``has_valid_raw_cache`` is an
        ``.exists()``, so one row with a later expiry would make the whole slot
        look fresh; topping up a busy opportunity would then keep pushing its
        deadline out and it would never do the full rebuild that is the only
        thing which picks up status changes on existing visits.
        """
        self._pending_visit_count = -random.randint(1, 2**31 - 1)
        self._pending_expires_at = expires_at
        self._pending_images_fetched = bool(images_fetched)

    def store_raw_visits_append_finalize(self, prior_count: int, new_total: int) -> int:
        """Make the appended rows visible and re-stamp the existing ones to match.

        Both sets must end on the same ``visit_count``: it doubles as the cached
        count that ``has_valid_raw_cache`` compares against, so a slot left with
        two different values is neither valid nor invalid coherently.

        Returns the number of rows now visible, or 0 if the previously-visible set
        was not where we left it — another writer finalized underneath us, whose
        result is at least as fresh, so this top-up is abandoned rather than
        merged into it.

        The same rule as a full finalize: the new label must be exactly the rows
        it ends up on. If the base set is not ``prior_count`` rows (a short slot,
        or one that moved) or the appended rows are not all there, the whole
        top-up rolls back and returns 0, and the caller does a full rebuild.
        """
        try:
            with transaction.atomic():
                promoted_existing = RawVisitCache.objects.filter(
                    **self._raw_filter(),
                    visit_count=prior_count,
                ).update(visit_count=new_total)
                if promoted_existing != prior_count:
                    raise _Unpublishable(promoted_existing)
                promoted_new = RawVisitCache.objects.filter(
                    **self._raw_filter(),
                    visit_count=self._pending_visit_count,
                ).update(visit_count=new_total)
                if promoted_existing + promoted_new != new_total:
                    raise _Unpublishable(promoted_existing + promoted_new)
        except (_Unpublishable, IntegrityError) as e:
            RawVisitCache.objects.filter(
                **self._raw_filter(),
                visit_count=self._pending_visit_count,
            ).delete()
            logger.info(
                "[SQLCache] append for opp %s pipeline %s abandoned — the base cache moved or is short (%s)",
                self.opportunity_id,
                self.pipeline_id,
                e.held if isinstance(e, _Unpublishable) else "a peer published the same generation",
            )
            return 0

        note_visits_read(self.opportunity_id, self.raw_slot_id, new_total)
        logger.info(
            "[SQLCache] appended %s visits to opp %s pipeline %s (%s -> %s)",
            promoted_new,
            self.opportunity_id,
            self.pipeline_id,
            prior_count,
            new_total,
        )
        return promoted_existing + promoted_new

    def store_raw_visits_start(self, visit_count: int, images_fetched: bool = False):
        """
        Delete existing raw cache and prepare for batched inserts.

        Must be called before store_raw_visits_batch(). Rows are inserted
        with a unique negative visit_count (sentinel) so they're invisible
        to readers until store_raw_visits_finalize() is called.

        Each writer gets a unique negative sentinel to prevent cross-contamination
        when concurrent writers insert rows for the same opportunity.

        Args:
            visit_count: Estimated count (used for logging only, not stored)
        """
        # Unique negative sentinel per writer — prevents finalize cross-contamination
        self._pending_visit_count = -random.randint(1, 2**31 - 1)
        self._pending_expires_at = self._get_expires_at()
        self._pending_images_fetched = bool(images_fetched)
        # Don't delete here — old rows remain visible to readers until finalize().
        # This prevents Writer B's start() from wiping Writer A's in-progress batches.
        logger.info(
            f"[SQLCache] Preparing raw cache for opp {self.opportunity_id}, "
            f"~{visit_count} visits (sentinel={self._pending_visit_count})"
        )

    def store_raw_visits_batch(self, visit_dicts: list[dict]) -> int:
        """
        Insert a batch of raw visits. Call store_raw_visits_start() first.

        Returns:
            Number of rows inserted
        """
        # Only duplicates WITHIN this batch are caught here; a repeat split across
        # two batches still reaches the unique index below.
        _raise_if_duplicate_visit_ids(visit_dicts, self.opportunity_id)
        changed_at = timezone.now()
        rows = [
            self._raw_row(
                v,
                self._pending_visit_count,
                self._pending_expires_at,
                getattr(self, "_pending_images_fetched", False),
                changed_at,
            )
            for v in visit_dicts
        ]
        # The unique constraint is (opportunity_id, visit_count, visit_id);
        # since this writer's rows all share the same negative sentinel
        # visit_count, the constraint catches in-batch dups but lets a
        # *concurrent* writer (different sentinel) coexist until finalize.
        try:
            RawVisitCache.objects.bulk_create(rows, batch_size=1000)
        except IntegrityError as e:
            raise CacheConcurrencyError(
                f"Conflict inserting raw visits batch for opp {self.opportunity_id} "
                f"(sentinel={self._pending_visit_count}). The export API likely "
                f"returned the same visit_id twice in this run. Retry should "
                f"succeed.",
                table="labs_raw_visit_cache",
                opportunity_id=self.opportunity_id,
            ) from e
        return len(rows)

    def store_raw_visits_finalize(self, actual_count: int) -> int:
        """
        Atomically make batched rows visible by setting the real visit_count.

        Must be called after all store_raw_visits_batch() calls. In a single
        transaction: replaces the slot's FINALIZED rows with THIS writer's
        sentinel rows, labelled with the number promoted -- making them visible
        to has_valid_raw_cache(). Returns that number.

        Two rules make a short copy impossible, whatever order concurrent writers
        of one slot finalize in:

        * **Another writer's in-progress rows are never touched.** Only finalized
          rows (``visit_count > 0``) are deleted. This used to delete everything in
          the slot that was not its own, including a peer's sentinel rows: on
          2026-10-24 two jobs walked opp 2230's cold slot at once, the first to
          finish deleted the second's first 2,500 rows, and the second's finalize
          then deleted the first's complete copy. Abandoned sentinels (a writer
          that died) carry an expiry and go with the periodic cleanup.
        * **Nothing is published that this writer does not hold.** The label is
          the rows promoted, and if that is not ``actual_count`` -- rows the writer
          walked went missing (the expiry cleanup takes a walk that outlives its
          TTL) -- the transaction rolls back, the writer's rows are dropped, the
          slot keeps whatever it held, and ``RawCacheWriteRefused`` is raised. The
          second writer in the incident labelled 143 survivors 2,643, which passed
          ``has_valid_raw_cache(2643)`` for as long as it lived.

        Two writers finalizing the same generation at the same instant collide on
        the unique key; the later one's ``RawCacheWriteRefused`` says
        ``peer_published``, and the peer's complete copy stands. Equal-sized
        copies finalized one after another simply replace each other, and two
        different-sized ones committing together leave two whole generations, of
        which readers serve one (``_one_generation``) until the next finalize.
        """
        sentinel = self._pending_visit_count
        try:
            with transaction.atomic():
                held = RawVisitCache.objects.filter(**self._raw_filter(), visit_count=sentinel).count()
                if held != actual_count:
                    raise _Unpublishable(held)
                # Within this slot only -- never other pipelines' rows for the opp (#116).
                RawVisitCache.objects.filter(**self._raw_filter(), visit_count__gt=0).delete()
                updated = RawVisitCache.objects.filter(**self._raw_filter(), visit_count=sentinel).update(
                    visit_count=held
                )
                if updated != held:
                    raise _Unpublishable(updated)
                note_replaced(self.opportunity_id, self.raw_slot_id, held)
        except _Unpublishable as short:
            self.store_raw_visits_abort()
            message = (
                f"Raw cache write for opp {self.opportunity_id} slot {self.raw_slot_id} refused: walked "
                f"{actual_count} visits but only {short.held} of its rows remain, so it was not published"
            )
            logger.error(f"[SQLCache] {message}")
            sentry_sdk.capture_message(message, level="error")
            raise RawCacheWriteRefused(
                message,
                opportunity_id=self.opportunity_id,
                walked=actual_count,
                held=short.held,
                peer_published=False,
            ) from None
        except IntegrityError as e:
            self.store_raw_visits_abort()
            message = (
                f"Raw cache write for opp {self.opportunity_id} slot {self.raw_slot_id}: a concurrent writer "
                f"published the same {actual_count}-visit generation first; keeping theirs"
            )
            logger.warning(f"[SQLCache] {message}")
            raise RawCacheWriteRefused(
                message,
                opportunity_id=self.opportunity_id,
                walked=actual_count,
                held=actual_count,
                peer_published=True,
            ) from e
        self._pending_visit_count = None
        logger.info(
            f"[SQLCache] Finalized {updated} raw visits for opp {self.opportunity_id} "
            f"pipeline {self.pipeline_id} (visit_count={updated})"
        )
        return updated

    def store_raw_visits_abort(self):
        """
        Abort an in-progress streaming write started by store_raw_visits_start().

        Deletes all sentinel rows for this writer (rows tagged with the unique
        negative _pending_visit_count). Safe to call multiple times. Should be
        called from an exception handler when streaming fails partway through,
        so orphan sentinel rows don't accumulate until TTL expiry.

        Old finalized rows from previous successful runs are NOT touched —
        readers continue to see the previous successful cache.
        """
        if getattr(self, "_pending_visit_count", None) is None:
            return  # nothing to abort

        deleted, _ = RawVisitCache.objects.filter(
            **self._raw_filter(),
            visit_count=self._pending_visit_count,
        ).delete()
        logger.info(
            f"[SQLCache] Aborted streaming write for opp {self.opportunity_id} "
            f"pipeline {self.pipeline_id}: deleted {deleted} sentinel rows"
        )
        self._pending_visit_count = None

    def slot_has_image_data(self, *, ignore_ttl: bool = False) -> bool:
        """Whether this slot was filled by a fetch that ASKED for images.

        The image reader's question is "does this visit have a photo", and only a
        slot fetched WITH images can answer it. Asking the rows instead -- "does any
        requested row carry an image" -- cannot tell "no photo" from "photos were
        never fetched", so a case with no photos re-downloaded its whole
        opportunity every time it was opened.
        """
        qs = RawVisitCache.objects.filter(**self._raw_filter(), visit_count__gt=0, images_fetched=True)
        if not ignore_ttl:
            qs = qs.filter(expires_at__gt=timezone.now())
        return qs.exists()

    def slot_fetched_since(self, since, *, require_images: bool = False) -> bool:
        """Whether this slot holds a live, finalized copy fetched entirely at or after ``since``.

        This answers a forced refresh (#1926): "has somebody already fetched this
        export since I asked for fresh data?" It reads the OLDEST ``created_at`` in the
        slot, which is the first page of the walk that wrote it, so a slot passes only
        if every row in it came off the export after ``since``. Two consequences are
        deliberate. A delta top-up does not count, because its base rows keep their
        original fetch time. And ``extend_raw_cache_ttl`` does not count either,
        because it moves ``expires_at`` and never ``created_at``: an old cache kept
        alive by the shrink guard never passes for a fresh one.
        """
        qs = RawVisitCache.objects.filter(**self._raw_filter(), visit_count__gt=0, expires_at__gt=timezone.now())
        if require_images and not qs.filter(images_fetched=True).exists():
            return False
        oldest = self.raw_slot_read_at()
        return oldest is not None and oldest >= since

    def raw_slot_read_at(self):
        """When this slot's live copy was read: its OLDEST row's ``created_at``, or None with no copy."""
        qs = RawVisitCache.objects.filter(**self._raw_filter(), visit_count__gt=0, expires_at__gt=timezone.now())
        return qs.aggregate(oldest=Min("created_at"))["oldest"]

    def get_raw_visits_queryset(self):
        """Get queryset of cached raw visits (excludes in-progress sentinel rows).

        One generation only, so no reader sees a visit twice -- see ``_one_generation``.
        """
        return self._one_generation(
            RawVisitCache.objects.filter(
                **self._raw_filter(),
                visit_count__gt=0,
                expires_at__gt=timezone.now(),
            )
        )

    # -------------------------------------------------------------------------
    # Computed Visit Cache
    # -------------------------------------------------------------------------

    def has_valid_computed_visit_cache(self, expected_visit_count: int, tolerance_pct: int = 100) -> bool:
        """Check if we have valid computed visit cache for this config."""
        if not self.config_hash:
            return False
        min_count = int(expected_visit_count * tolerance_pct / 100) if tolerance_pct < 100 else expected_visit_count
        if self.config is not None:
            from connect_labs.labs.analysis.backends.sql.incremental import visits_stage_unfinished

            # A maintained stage built a chunk at a time holds part of its rows until it finishes.
            if visits_stage_unfinished(self.config, self.opportunity_id):
                return False
        return ComputedVisitCache.objects.filter(
            opportunity_id=self.opportunity_id,
            pipeline_id=self.pipeline_id,
            config_hash=self.config_hash,
            visit_count__gte=min_count,
            expires_at__gt=timezone.now(),
        ).exists()

    def store_computed_visits(self, visits_data: list[dict], visit_count: int):
        """
        Store computed visit results.

        Args:
            visits_data: List of dicts with visit_id, username, base fields, and computed_fields
            visit_count: Total visit count for invalidation
        """
        if not self.config_hash:
            return

        # Build rows first (outside transaction for speed)
        rows = self.computed_visit_rows(visits_data, visit_count, self._get_expires_at())

        # DELETE then INSERT inside a transaction. The unique constraint
        # UNIQUE(opportunity_id, config_hash, visit_id) added in migration
        # 0011 makes concurrent writers collide on insert: one wins, the
        # loser raises IntegrityError -> CacheConcurrencyError. Without
        # the constraint, concurrent writers could both succeed (no row
        # locks taken on an empty DELETE) and the cache ended up with 2x
        # rows — see incident on opp 765 (172120 instead of 86060).
        try:
            with transaction.atomic():
                ComputedVisitCache.objects.filter(
                    opportunity_id=self.opportunity_id,
                    pipeline_id=self.pipeline_id,
                    config_hash=self.config_hash,
                ).delete()
                ComputedVisitCache.objects.bulk_create(rows, batch_size=1000)
        except IntegrityError as e:
            raise CacheConcurrencyError(
                f"Concurrent write to ComputedVisitCache for opp "
                f"{self.opportunity_id}, config_hash={self.config_hash[:8]}... "
                f"detected. Another pipeline run is in flight for the same "
                f"(opportunity, config). Retry — a cache hit is likely.",
                table="labs_computed_visit_cache",
                opportunity_id=self.opportunity_id,
            ) from e

        logger.info(f"[SQLCache] Stored {len(rows)} computed visits for opp {self.opportunity_id}")

    def computed_visit_rows(self, visits_data: list[dict], visit_count: int, expires_at) -> list[ComputedVisitCache]:
        """Unsaved ``ComputedVisitCache`` rows for this config (shared by the full write and ``incremental``)."""
        return [
            ComputedVisitCache(
                opportunity_id=self.opportunity_id,
                pipeline_id=self.pipeline_id,
                config_hash=self.config_hash,
                visit_count=visit_count,
                expires_at=expires_at,
                visit_id=v["visit_id"],
                username=v["username"],
                # Base fields (allow None/NULL for missing values)
                visit_date=_parse_date(v.get("visit_date")),
                status=v.get("status") or None,
                flagged=v.get("flagged", False),
                location=v.get("location") or None,
                deliver_unit=v.get("deliver_unit") or None,
                deliver_unit_id=v.get("deliver_unit_id"),
                entity_id=v.get("entity_id") or None,
                entity_name=v.get("entity_name") or None,
                # Computed fields
                computed_fields=v["computed_fields"],
            )
            for v in visits_data
        ]

    def delete_computed_visits(self) -> int:
        """Drop this config's per-visit rows (an entity pipeline that no longer writes them)."""
        if not self.config_hash:
            return 0
        deleted, _ = ComputedVisitCache.objects.filter(
            opportunity_id=self.opportunity_id,
            pipeline_id=self.pipeline_id,
            config_hash=self.config_hash,
        ).delete()
        return deleted

    def get_computed_visits_queryset(self):
        """Get queryset of computed visits for this config."""
        if not self.config_hash:
            return ComputedVisitCache.objects.none()
        return ComputedVisitCache.objects.filter(
            opportunity_id=self.opportunity_id,
            pipeline_id=self.pipeline_id,
            config_hash=self.config_hash,
            expires_at__gt=timezone.now(),
        )

    # -------------------------------------------------------------------------
    # Computed FLW Cache
    # -------------------------------------------------------------------------

    def has_valid_flw_cache(self, expected_visit_count: int, tolerance_pct: int = 100) -> bool:
        """Check if we have valid FLW cache for this config."""
        if not self.config_hash:
            return False
        min_count = int(expected_visit_count * tolerance_pct / 100) if tolerance_pct < 100 else expected_visit_count
        return ComputedFLWCache.objects.filter(
            opportunity_id=self.opportunity_id,
            pipeline_id=self.pipeline_id,
            config_hash=self.config_hash,
            visit_count__gte=min_count,
            expires_at__gt=timezone.now(),
        ).exists()

    def store_flw_results(self, flw_data: list[dict], visit_count: int):
        """
        Store aggregated FLW results.

        Args:
            flw_data: List of dicts with FLW aggregated data
            visit_count: Total visit count for invalidation
        """
        if not self.config_hash:
            return

        # Build rows first (outside transaction for speed)
        rows = self.flw_rows(flw_data, visit_count, self._get_expires_at())

        # See ComputedVisitCache.store_computed_visits comment — same
        # concurrency contract via UNIQUE(opportunity_id, config_hash, username).
        try:
            with transaction.atomic():
                ComputedFLWCache.objects.filter(
                    opportunity_id=self.opportunity_id,
                    pipeline_id=self.pipeline_id,
                    config_hash=self.config_hash,
                ).delete()
                ComputedFLWCache.objects.bulk_create(rows, batch_size=1000)
        except IntegrityError as e:
            raise CacheConcurrencyError(
                f"Concurrent write to ComputedFLWCache for opp "
                f"{self.opportunity_id}. Another pipeline run is in flight. "
                f"Retry — a cache hit is likely.",
                table="labs_computed_flw_cache",
                opportunity_id=self.opportunity_id,
            ) from e

        logger.info(f"[SQLCache] Stored {len(rows)} FLW results for opp {self.opportunity_id}")

    def flw_rows(self, flw_data: list[dict], visit_count: int, expires_at) -> list[ComputedFLWCache]:
        """Unsaved ``ComputedFLWCache`` rows for this config (shared by the full write and ``incremental``)."""
        return [
            ComputedFLWCache(
                opportunity_id=self.opportunity_id,
                pipeline_id=self.pipeline_id,
                config_hash=self.config_hash,
                visit_count=visit_count,
                expires_at=expires_at,
                username=f["username"],
                aggregated_fields=f.get("aggregated_fields", {}),
                total_visits=f.get("total_visits", 0),
                approved_visits=f.get("approved_visits", 0),
                pending_visits=f.get("pending_visits", 0),
                rejected_visits=f.get("rejected_visits", 0),
                flagged_visits=f.get("flagged_visits", 0),
                first_visit_date=_parse_date(f.get("first_visit_date")),
                last_visit_date=_parse_date(f.get("last_visit_date")),
            )
            for f in flw_data
        ]

    def get_flw_results_queryset(self):
        """Get queryset of FLW results for this config."""
        if not self.config_hash:
            return ComputedFLWCache.objects.none()
        return ComputedFLWCache.objects.filter(
            opportunity_id=self.opportunity_id,
            pipeline_id=self.pipeline_id,
            config_hash=self.config_hash,
            expires_at__gt=timezone.now(),
        )

    # -------------------------------------------------------------------------
    # Computed Entity Cache
    # -------------------------------------------------------------------------

    def has_valid_entity_cache(self, expected_visit_count: int, tolerance_pct: int = 100) -> bool:
        """Check if we have valid entity cache for this config."""
        if not self.config_hash:
            return False
        min_count = int(expected_visit_count * tolerance_pct / 100) if tolerance_pct < 100 else expected_visit_count
        return ComputedEntityCache.objects.filter(
            opportunity_id=self.opportunity_id,
            pipeline_id=self.pipeline_id,
            config_hash=self.config_hash,
            visit_count__gte=min_count,
            expires_at__gt=timezone.now(),
        ).exists()

    def store_entity_results(self, entity_data: list[dict], visit_count: int):
        """
        Store aggregated per-entity results.

        Args:
            entity_data: List of dicts with entity aggregated data. Each dict should
                contain entity_id, optionally entity_name, username, total_visits,
                first_visit_date, last_visit_date, and aggregated_fields (dict).
            visit_count: Total visit count for invalidation.
        """
        if not self.config_hash:
            return

        rows = self.entity_rows(entity_data, visit_count, self._get_expires_at())

        # See ComputedVisitCache.store_computed_visits comment — same
        # concurrency contract via UNIQUE(opportunity_id, config_hash, entity_id).
        try:
            with transaction.atomic():
                ComputedEntityCache.objects.filter(
                    opportunity_id=self.opportunity_id,
                    pipeline_id=self.pipeline_id,
                    config_hash=self.config_hash,
                ).delete()
                ComputedEntityCache.objects.bulk_create(rows, batch_size=1000)
        except IntegrityError as e:
            raise CacheConcurrencyError(
                f"Concurrent write to ComputedEntityCache for opp "
                f"{self.opportunity_id}. Another pipeline run is in flight. "
                f"Retry — a cache hit is likely.",
                table="labs_computed_entity_cache",
                opportunity_id=self.opportunity_id,
            ) from e

        logger.info(f"[SQLCache] Stored {len(rows)} entity results for opp {self.opportunity_id}")

    def entity_rows(self, entity_data: list[dict], visit_count: int, expires_at) -> list[ComputedEntityCache]:
        """Unsaved ``ComputedEntityCache`` rows for this config (shared by the full write and ``incremental``)."""
        return [
            ComputedEntityCache(
                opportunity_id=self.opportunity_id,
                pipeline_id=self.pipeline_id,
                config_hash=self.config_hash,
                visit_count=visit_count,
                expires_at=expires_at,
                entity_id=e.get("entity_id") or "",
                entity_name=e.get("entity_name") or "",
                username=e.get("username") or "",
                aggregated_fields=e.get("aggregated_fields", {}),
                total_visits=e.get("total_visits", 0),
                first_visit_date=_parse_date(e.get("first_visit_date")),
                last_visit_date=_parse_date(e.get("last_visit_date")),
            )
            for e in entity_data
        ]

    def get_entity_results_queryset(self):
        """Get queryset of entity results for this config."""
        if not self.config_hash:
            return ComputedEntityCache.objects.none()
        return ComputedEntityCache.objects.filter(
            opportunity_id=self.opportunity_id,
            pipeline_id=self.pipeline_id,
            config_hash=self.config_hash,
            expires_at__gt=timezone.now(),
        )

    # -------------------------------------------------------------------------
    # Cache Invalidation
    # -------------------------------------------------------------------------

    # -------------------------------------------------------------------------
    # Empty-result marker
    # -------------------------------------------------------------------------
    #
    # Every cache table above says "this config is cached" by the EXISTENCE of its
    # rows (has_valid_*_cache is an .exists() on expires_at / visit_count), so a
    # result with zero rows leaves nothing to find and a cache-only read can never
    # tell "built, empty" from "never built". For a labs_audits source that is the
    # normal initial state (no audits reviewed yet), so the empty result is
    # recorded as a marker in Django's cache instead, with the same TTL as the row
    # caches. Best-effort like the raw-fetch anomaly flag: losing it only costs a
    # rebuild, never a wrong answer. The opportunity "epoch" lets a whole-opp cache
    # delete drop every marker without enumerating config hashes.

    def _empty_epoch_key(self) -> str:
        return f"empty_result_epoch:{self.opportunity_id}"

    def _empty_marker_key(self) -> str:
        epoch = cache.get(self._empty_epoch_key(), 0)
        return self._empty_marker_key_for(self.opportunity_id, self.config_hash, epoch)

    @staticmethod
    def _empty_marker_key_for(opportunity_id: int, config_hash: str, epoch) -> str:
        # Keyed by config hash, not pipeline: the hash is what the config-scoped cache
        # deletes address, and every labs_audits pipeline with the same hash on one
        # opportunity reads the same audits, so they say the same thing.
        return f"empty_result:{opportunity_id}:{epoch}:{config_hash}"

    def store_empty_marker(self) -> None:
        """Record that this config was built from zero rows (valid until the TTL)."""
        if self.config_hash:
            cache.set(self._empty_marker_key(), True, timeout=int(self.ttl.total_seconds()))

    def has_empty_marker(self) -> bool:
        return bool(self.config_hash) and bool(cache.get(self._empty_marker_key()))

    def clear_empty_marker(self) -> None:
        if self.config_hash:
            cache.delete(self._empty_marker_key())

    @classmethod
    def _clear_empty_marker_for(cls, opportunity_id: int, config_hash: str) -> None:
        """Drop ONE config's marker, leaving the opportunity's others valid."""
        epoch = cache.get(f"empty_result_epoch:{opportunity_id}", 0)
        cache.delete(cls._empty_marker_key_for(opportunity_id, config_hash, epoch))

    @classmethod
    def _invalidate_empty_markers(cls, opportunity_id: int) -> None:
        cache.set(f"empty_result_epoch:{opportunity_id}", time.time_ns(), timeout=None)

    def invalidate_all(self):
        """Invalidate all cache for this opportunity."""
        self._invalidate_empty_markers(self.opportunity_id)
        RawVisitCache.objects.filter(opportunity_id=self.opportunity_id).delete()
        forget_progress(self.opportunity_id)
        ComputedVisitCache.objects.filter(opportunity_id=self.opportunity_id).delete()
        ComputedFLWCache.objects.filter(opportunity_id=self.opportunity_id).delete()
        ComputedEntityCache.objects.filter(opportunity_id=self.opportunity_id).delete()
        logger.info(f"[SQLCache] Invalidated all cache for opp {self.opportunity_id}")

    def delete_config(self):
        """
        Delete all cache for this opportunity and config.

        Deletes computed visit, FLW, and entity cache for current config_hash.
        Does not delete raw cache as it's shared across configs.
        """
        if not self.config_hash:
            logger.warning("[SQLCache] Cannot delete config cache without config_hash")
            return {"computed_visit": 0, "computed_flw": 0, "computed_entity": 0}

        self.clear_empty_marker()
        forget_progress(self.opportunity_id, config_hash=self.config_hash)
        visit_deleted, _ = ComputedVisitCache.objects.filter(
            opportunity_id=self.opportunity_id,
            config_hash=self.config_hash,
        ).delete()

        flw_deleted, _ = ComputedFLWCache.objects.filter(
            opportunity_id=self.opportunity_id,
            config_hash=self.config_hash,
        ).delete()

        entity_deleted, _ = ComputedEntityCache.objects.filter(
            opportunity_id=self.opportunity_id,
            config_hash=self.config_hash,
        ).delete()

        logger.info(
            f"[SQLCache] Deleted config cache for opp {self.opportunity_id}, "
            f"config {self.config_hash}: {visit_deleted} visits, {flw_deleted} FLWs, "
            f"{entity_deleted} entities"
        )

        return {
            "computed_visit": visit_deleted,
            "computed_flw": flw_deleted,
            "computed_entity": entity_deleted,
        }

    # -------------------------------------------------------------------------
    # Cache Management (Class Methods)
    # -------------------------------------------------------------------------

    @classmethod
    def delete_all_cache(cls, opportunity_id: int) -> dict[str, int]:
        """
        Delete all cache for an opportunity (all cache types, all configs).

        Args:
            opportunity_id: Opportunity to delete cache for

        Returns:
            Dict with deletion counts for each cache type
        """
        cls._invalidate_empty_markers(opportunity_id)
        forget_progress(opportunity_id)
        raw_deleted = RawVisitCache.invalidate_opportunity(opportunity_id)

        visit_deleted, _ = ComputedVisitCache.objects.filter(opportunity_id=opportunity_id).delete()

        flw_deleted, _ = ComputedFLWCache.objects.filter(opportunity_id=opportunity_id).delete()

        entity_deleted, _ = ComputedEntityCache.objects.filter(opportunity_id=opportunity_id).delete()

        logger.info(
            f"[SQLCache] Deleted all cache for opp {opportunity_id}: "
            f"{raw_deleted} raw, {visit_deleted} computed visits, {flw_deleted} FLWs, "
            f"{entity_deleted} entities"
        )

        return {
            "raw": raw_deleted,
            "computed_visit": visit_deleted,
            "computed_flw": flw_deleted,
            "computed_entity": entity_deleted,
        }

    @classmethod
    def delete_config_cache(cls, opportunity_id: int, config_hash: str) -> dict[str, int]:
        """
        Delete cache for a specific opportunity and config combination.

        Args:
            opportunity_id: Opportunity to delete cache for
            config_hash: Config hash to delete cache for

        Returns:
            Dict with deletion counts
        """
        cls._clear_empty_marker_for(opportunity_id, config_hash)
        forget_progress(opportunity_id, config_hash=config_hash)
        visit_deleted = ComputedVisitCache.invalidate_opportunity_config(opportunity_id, config_hash)

        flw_deleted = ComputedFLWCache.invalidate_opportunity_config(opportunity_id, config_hash)

        entity_deleted = ComputedEntityCache.invalidate_opportunity_config(opportunity_id, config_hash)

        logger.info(
            f"[SQLCache] Deleted config cache for opp {opportunity_id}, "
            f"config {config_hash}: {visit_deleted} visits, {flw_deleted} FLWs, "
            f"{entity_deleted} entities"
        )

        return {
            "computed_visit": visit_deleted,
            "computed_flw": flw_deleted,
            "computed_entity": entity_deleted,
        }

    @classmethod
    def get_cache_stats(cls, opportunity_id: int) -> dict[str, dict]:
        """
        Get comprehensive cache statistics for an opportunity.

        Args:
            opportunity_id: Opportunity to get stats for

        Returns:
            Dict with stats for each cache type
        """
        from django.db.models import Count

        # Raw cache stats
        raw_stats = RawVisitCache.objects.filter(opportunity_id=opportunity_id).aggregate(
            count=Count("id"),
            total_rows=Count("visit_id"),
        )

        # Computed visit cache stats
        computed_visit_stats = ComputedVisitCache.objects.filter(opportunity_id=opportunity_id).aggregate(
            count=Count("id"),
            total_rows=Count("visit_id"),
        )

        computed_visit_configs = list(
            ComputedVisitCache.objects.filter(opportunity_id=opportunity_id)
            .values_list("config_hash", flat=True)
            .distinct()
        )

        # Computed FLW cache stats
        computed_flw_stats = ComputedFLWCache.objects.filter(opportunity_id=opportunity_id).aggregate(
            count=Count("id"),
            total_rows=Count("username"),
        )

        computed_flw_configs = list(
            ComputedFLWCache.objects.filter(opportunity_id=opportunity_id)
            .values_list("config_hash", flat=True)
            .distinct()
        )

        # Computed Entity cache stats
        computed_entity_stats = ComputedEntityCache.objects.filter(opportunity_id=opportunity_id).aggregate(
            count=Count("id"),
            total_rows=Count("entity_id"),
        )

        computed_entity_configs = list(
            ComputedEntityCache.objects.filter(opportunity_id=opportunity_id)
            .values_list("config_hash", flat=True)
            .distinct()
        )

        return {
            "raw": {
                "count": raw_stats["count"] or 0,
                "total_rows": raw_stats["total_rows"] or 0,
                "configs": [],
            },
            "computed_visit": {
                "count": computed_visit_stats["count"] or 0,
                "total_rows": computed_visit_stats["total_rows"] or 0,
                "configs": computed_visit_configs,
            },
            "computed_flw": {
                "count": computed_flw_stats["count"] or 0,
                "total_rows": computed_flw_stats["total_rows"] or 0,
                "configs": computed_flw_configs,
            },
            "computed_entity": {
                "count": computed_entity_stats["count"] or 0,
                "total_rows": computed_entity_stats["total_rows"] or 0,
                "configs": computed_entity_configs,
            },
        }

    @classmethod
    def get_all_opportunities_with_cache(cls) -> list[int]:
        """
        Get list of all opportunity IDs that have any cache.

        Returns:
            List of unique opportunity IDs
        """
        # Get opportunity IDs from all four cache tables
        raw_opps = set(RawVisitCache.objects.values_list("opportunity_id", flat=True).distinct())
        visit_opps = set(ComputedVisitCache.objects.values_list("opportunity_id", flat=True).distinct())
        flw_opps = set(ComputedFLWCache.objects.values_list("opportunity_id", flat=True).distinct())
        entity_opps = set(ComputedEntityCache.objects.values_list("opportunity_id", flat=True).distinct())

        # Combine and return sorted list
        all_opps = sorted(raw_opps | visit_opps | flw_opps | entity_opps)
        return all_opps

    @classmethod
    def get_configs_for_opportunity(cls, opportunity_id: int) -> list[str]:
        """
        Get list of config hashes for a specific opportunity.

        Args:
            opportunity_id: Opportunity to get configs for

        Returns:
            List of unique config hashes
        """
        # Get config hashes from computed caches
        visit_configs = set(
            ComputedVisitCache.objects.filter(opportunity_id=opportunity_id)
            .values_list("config_hash", flat=True)
            .distinct()
        )

        flw_configs = set(
            ComputedFLWCache.objects.filter(opportunity_id=opportunity_id)
            .values_list("config_hash", flat=True)
            .distinct()
        )

        entity_configs = set(
            ComputedEntityCache.objects.filter(opportunity_id=opportunity_id)
            .values_list("config_hash", flat=True)
            .distinct()
        )

        # Combine and return sorted list
        all_configs = sorted(visit_configs | flw_configs | entity_configs)
        return all_configs

    @classmethod
    def get_cache_details(cls) -> list[dict]:
        """
        Get comprehensive details about all cache entries.

        Returns:
            List of dicts with cache entry details (without size - size calculation removed to avoid confusion)
        """
        from django.db.models import Count, Min

        details = []

        # Raw cache entries (group by opportunity)
        # Note: Use Min() for created_at since it's an aggregate function.
        # Coalesce is NOT an aggregate - it would add created_at to GROUP BY,
        # splitting rows by their individual timestamps.
        raw_entries = (
            RawVisitCache.objects.values("opportunity_id", "visit_count", "expires_at")
            .annotate(row_count=Count("id"), created_at_min=Min("created_at"))
            .order_by("opportunity_id")
        )

        for entry in raw_entries:
            details.append(
                {
                    "opportunity_id": entry["opportunity_id"],
                    "cache_type": "raw",
                    "config_hash": None,
                    "row_count": entry["row_count"],
                    "expires_at": entry["expires_at"],
                    "created_at": entry["created_at_min"],
                    "visit_count": entry["visit_count"],
                }
            )

        # Computed visit cache entries (group by opportunity + config)
        visit_entries = (
            ComputedVisitCache.objects.values("opportunity_id", "config_hash", "visit_count", "expires_at")
            .annotate(row_count=Count("id"), created_at_min=Min("created_at"))
            .order_by("opportunity_id", "config_hash")
        )

        for entry in visit_entries:
            details.append(
                {
                    "opportunity_id": entry["opportunity_id"],
                    "cache_type": "computed_visit",
                    "config_hash": entry["config_hash"],
                    "row_count": entry["row_count"],
                    "expires_at": entry["expires_at"],
                    "created_at": entry["created_at_min"],
                    "visit_count": entry["visit_count"],
                }
            )

        # Computed FLW cache entries (group by opportunity + config)
        flw_entries = (
            ComputedFLWCache.objects.values("opportunity_id", "config_hash", "visit_count", "expires_at")
            .annotate(row_count=Count("id"), created_at_min=Min("created_at"))
            .order_by("opportunity_id", "config_hash")
        )

        for entry in flw_entries:
            details.append(
                {
                    "opportunity_id": entry["opportunity_id"],
                    "cache_type": "computed_flw",
                    "config_hash": entry["config_hash"],
                    "row_count": entry["row_count"],
                    "expires_at": entry["expires_at"],
                    "created_at": entry["created_at_min"],
                    "visit_count": entry["visit_count"],
                }
            )

        # Computed Entity cache entries (group by opportunity + config)
        entity_entries = (
            ComputedEntityCache.objects.values("opportunity_id", "config_hash", "visit_count", "expires_at")
            .annotate(row_count=Count("id"), created_at_min=Min("created_at"))
            .order_by("opportunity_id", "config_hash")
        )

        for entry in entity_entries:
            details.append(
                {
                    "opportunity_id": entry["opportunity_id"],
                    "cache_type": "computed_entity",
                    "config_hash": entry["config_hash"],
                    "row_count": entry["row_count"],
                    "expires_at": entry["expires_at"],
                    "created_at": entry["created_at_min"],
                    "visit_count": entry["visit_count"],
                }
            )

        return details

    # -------------------------------------------------------------------------
    # Visit Filtering (for Audit)
    # -------------------------------------------------------------------------

    @staticmethod
    def _form_name_transform() -> KeyTextTransform:
        """SQL expression extracting form_json["form"]["@name"] — the form's display name.

        Connect never serializes a deliver-unit *name*, only the numeric FK id, so
        the "deliver unit type" filter uses this instead (each deliver unit maps to
        one form, and its `@name` is stable and human-readable).
        """
        return KeyTextTransform("@name", KeyTextTransform("form", "form_json"))

    def filter_visits(
        self,
        usernames: list[str] | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
        last_n_per_user: int | None = None,
        last_n_total: int | None = None,
        sample_percentage: int = 100,
        deliver_unit_types: list[str] | None = None,
        visit_statuses: list[str] | None = None,
        days_of_week: list[int] | None = None,
    ):
        """
        Build a filtered queryset of visits using SQL.

        Returns a queryset that can be further processed or converted to values.
        Uses window functions for last_n_per_user (much faster than Python groupby).
        """
        from django.db.models import F, Window
        from django.db.models.functions import ExtractWeekDay, RowNumber

        # DEBUG: Log filter parameters
        logger.info(
            f"[SQLCache.filter_visits] last_n_total={last_n_total}, "
            f"last_n_per_user={last_n_per_user}, usernames={usernames is not None}, "
            f"sample_percentage={sample_percentage}, deliver_unit_types={deliver_unit_types}, "
            f"visit_statuses={visit_statuses}"
        )

        # Start with base queryset (valid cache)
        qs = self.get_raw_visits_queryset()

        # Filter by usernames
        if usernames:
            qs = qs.filter(username__in=usernames)

        # Filter by date range
        if start_date:
            qs = qs.filter(visit_date__gte=start_date)
        if end_date:
            qs = qs.filter(visit_date__lte=end_date)

        # Filter by day(s) of week. days_of_week is ISO weekday (1=Monday..7=Sunday);
        # Django's ExtractWeekDay uses the SQL/US convention (1=Sunday..7=Saturday), so
        # convert: django_dow = (iso_dow % 7) + 1.
        if days_of_week:
            django_dows = [(d % 7) + 1 for d in days_of_week]
            qs = qs.annotate(_dow=ExtractWeekDay("visit_date")).filter(_dow__in=django_dows)

        # Filter by deliver unit type(s). Connect's own deliver_unit/deliver_unit_id
        # fields are just the numeric FK PK (no name is ever serialized by the export
        # API), so "deliver unit type" is instead derived from the submitted form's
        # display name (form.@name in form_json) — the same proxy already used
        # elsewhere in this codebase (RUTF/KMC timeline configs) as "visit type".
        if deliver_unit_types:
            qs = qs.annotate(_form_name=self._form_name_transform()).filter(_form_name__in=deliver_unit_types)

        # Filter by visit status(es)
        if visit_statuses:
            qs = qs.filter(status__in=visit_statuses)

        # Apply last_n_per_user using window function
        if last_n_per_user:
            # Add row number partitioned by username, ordered by visit_date desc
            qs = qs.annotate(
                row_num=Window(
                    expression=RowNumber(),
                    partition_by=[F("username")],
                    order_by=F("visit_date").desc(),
                )
            ).filter(row_num__lte=last_n_per_user)

        # Apply last_n_total
        if last_n_total:
            logger.info(f"[SQLCache.filter_visits] Applying last_n_total={last_n_total} LIMIT")
            qs = qs.order_by("-visit_date")[:last_n_total]

        # Apply sampling (using random ordering)
        # Note: For large datasets, TABLESAMPLE would be better but isn't portable
        if sample_percentage < 100:
            # Get count first, then limit
            total_count = qs.count()
            sample_size = max(1, int(total_count * sample_percentage / 100))
            # Order by random and take sample_size
            qs = qs.order_by("?")[:sample_size]

        return qs

    def get_filtered_visit_ids(
        self,
        usernames: list[str] | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
        last_n_per_user: int | None = None,
        last_n_total: int | None = None,
        sample_percentage: int = 100,
        deliver_unit_types: list[str] | None = None,
        visit_statuses: list[str] | None = None,
        days_of_week: list[int] | None = None,
    ) -> list[int]:
        """Get filtered visit IDs using SQL. Returns only IDs (very fast)."""
        qs = self.filter_visits(
            usernames=usernames,
            start_date=start_date,
            end_date=end_date,
            last_n_per_user=last_n_per_user,
            last_n_total=last_n_total,
            sample_percentage=sample_percentage,
            deliver_unit_types=deliver_unit_types,
            visit_statuses=visit_statuses,
            days_of_week=days_of_week,
        )
        return list(qs.values_list("visit_id", flat=True))

    def get_filtered_visits_slim(
        self,
        usernames: list[str] | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
        last_n_per_user: int | None = None,
        last_n_total: int | None = None,
        sample_percentage: int = 100,
        deliver_unit_types: list[str] | None = None,
        visit_statuses: list[str] | None = None,
        days_of_week: list[int] | None = None,
    ) -> list[dict]:
        """
        Get filtered visits WITHOUT form_json (slim mode).

        Returns visit dicts suitable for preview display.
        """
        qs = self.filter_visits(
            usernames=usernames,
            start_date=start_date,
            end_date=end_date,
            last_n_per_user=last_n_per_user,
            last_n_total=last_n_total,
            sample_percentage=sample_percentage,
            deliver_unit_types=deliver_unit_types,
            visit_statuses=visit_statuses,
            days_of_week=days_of_week,
        )

        # Defer heavy columns
        qs = qs.defer("form_json", "completed_work", "flag_reason")

        visits = []
        for row in qs.iterator():
            visits.append(
                {
                    "id": row.visit_id,
                    "opportunity_id": row.opportunity_id,
                    "username": row.username,
                    "deliver_unit": row.deliver_unit,
                    "deliver_unit_id": row.deliver_unit_id,
                    "entity_id": row.entity_id,
                    "entity_name": row.entity_name,
                    "visit_date": row.visit_date.isoformat() if row.visit_date else None,
                    "status": row.status,
                    "reason": row.reason,
                    "location": row.location,
                    "flagged": row.flagged,
                    "review_status": row.review_status,
                    "images": row.images,
                }
            )

        logger.info(f"[SQLCache] Filtered to {len(visits)} visits (slim)")
        return visits

    def get_distinct_deliver_unit_types(self) -> list[str]:
        """Get distinct deliver unit types (form.@name) seen in cached raw visits, for audit filter dropdowns."""
        qs = (
            self.get_raw_visits_queryset()
            .annotate(_form_name=self._form_name_transform())
            .exclude(_form_name__isnull=True)
            .exclude(_form_name="")
            .values_list("_form_name", flat=True)
            .distinct()
            .order_by("_form_name")
        )
        return list(qs)
