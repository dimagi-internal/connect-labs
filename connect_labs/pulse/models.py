"""Local storage for Connect Pulse — funder-facing service-delivery telemetry.

These are real labs-DB tables (unlike most labs apps, which proxy LabsRecords),
because the whole point is to hold a local, queryable mirror of what has flowed
into Connect so a dashboard never waits on the prod export API.

Design constraints that are load-bearing, not stylistic:

* **PulseEvent is PII-free by construction.** The Connect export carries real
  beneficiary names and phone numbers on ``entity_name`` and real FLW identities
  on ``user_data.name``/``phone``. None of that has a column here. Stripping at
  ingest rather than at render means a careless template can't leak it, and
  ``test_models.py`` asserts the field list so a future change can't quietly add
  one back.
* **Cursors are per (opportunity, endpoint).** Connect's export API paginates on
  ``last_id``, which makes it a change feed: store the high-water mark and the
  next poll returns only new rows.
* **Health is a first-class row, not a log line.** The failure mode that matters
  is ingest silently stopping while the screen keeps showing yesterday's numbers
  under a green LIVE badge. Something has to be queryable to prevent that.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from datetime import timezone as dt_timezone

from django.conf import settings
from django.db import models
from django.utils import timezone

# Sentinel "due forever ago" for cursors that have never been polled.
_EPOCH = datetime(1970, 1, 1, tzinfo=dt_timezone.utc)

# Poll cadence by how recently an opportunity produced work. Polling all ~494
# visible opps uniformly would be absurd; in practice ~14 are live at any time.
TIER_HOT = "hot"
TIER_WARM = "warm"
TIER_COLD = "cold"
TIER_DORMANT = "dormant"

TIER_CHOICES = [
    (TIER_HOT, "Hot — visit in the last 6h"),
    (TIER_WARM, "Warm — visit in the last 7d"),
    (TIER_COLD, "Cold — visit in the last 90d"),
    (TIER_DORMANT, "Dormant — nothing recent"),
]

# How often each INGEST tier's beat actually fires. Distinct from
# TIER_INTERVALS_SECONDS below, which is the per-opportunity CURSOR cadence --
# they were conflated, and health was judged against the wrong one.
# Keep in step with CELERY_BEAT_SCHEDULE.
TIER_CADENCE_SECONDS = {
    "tail": 60,
    "works": 2 * 60,
    "cheap": 15 * 60,
}

# Retry schedule for a cursor whose polls keep failing (see
# PulseCursor.failure_backoff_seconds): 60s, 120s, 240s ... capped at 6h.
# The cap is what makes this recoverable rather than terminal -- a cursor whose
# access is restored resumes on its own within six hours, with no operator step.
_FAILURE_BACKOFF_BASE_SECONDS = 60
_FAILURE_BACKOFF_CAP_SECONDS = 6 * 60 * 60
_FAILURE_BACKOFF_MAX_DOUBLINGS = 16

TIER_INTERVALS_SECONDS = {
    # 15s, not 60. This is the floor on how fresh the live view can be: a hot
    # opportunity is only re-polled once its cursor is due, so at 60 a visit
    # could sit for a minute before the map knew about it. The live view's whole
    # claim is that it is happening now.
    TIER_HOT: 15,
    TIER_WARM: 15 * 60,
    TIER_COLD: 24 * 60 * 60,
    TIER_DORMANT: 7 * 24 * 60 * 60,
}


class PulseProgram(models.Model):
    """Connect's own programs — the grouping a funder actually asks about.

    Arrives in the same ``opp_org_program_list`` response as the opportunities,
    and was previously read only to derive an org slug. It carries two things
    worth keeping:

    ``name`` is presentable as-is ("ECD Nigeria 2025"), so a program filter
    needs no labels invented in labs.

    ``delivery_type`` is Connect's service taxonomy — ``ecd``, ``chc``, ``mbw``,
    ``readers``, ``kmc``. Pulse used to infer that by regex over opportunity
    *names*, which had no pattern for ``ecd`` and so filed 163,473 Early
    Childhood Development visits — the largest delivery type on the platform —
    under the generic "Service delivery" bucket. Taking the field Connect
    already publishes removes the guess.
    """

    program_id = models.IntegerField(unique=True, db_index=True)
    name = models.CharField(max_length=300, blank=True)
    delivery_type = models.CharField(max_length=48, blank=True, db_index=True)
    org_slug = models.CharField(max_length=120, blank=True)
    currency = models.CharField(max_length=8, blank=True)

    # Programs named as tests are excluded from the filter menu. Computed at
    # ingest rather than at query time so the rule is applied in one place and
    # is inspectable in the DB.
    is_test = models.BooleanField(default=False, db_index=True)

    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return f"{self.name or self.program_id} ({self.delivery_type or '—'})"


class PulseOrganization(models.Model):
    """The delivery partners — who actually runs the work.

    Arrives in the same ``opp_org_program_list`` response as the opportunities
    and programs, which published ``["id", "slug", "name", "funder"]`` per org
    all along. Pulse read ``len(organizations)`` for a headline count and threw
    the rows away, so the only org identity anywhere downstream was the
    ``org_slug`` denormalised onto events and works.

    That is the same omission ``PulseProgram`` documents above, and it has the
    same consequence: a slug is not a name. Drilling into "connect-nigeria"
    puts an internal identifier on a funder's screen, and title-casing it in
    labs would be inventing a label -- the failure the ``SERVICE_LABELS``
    comment exists to prevent. Connect knows these names; we just have to keep
    them.

    ``funder`` is kept because on a funder-facing display "who else backs this
    partner" is a question the screen can now answer for free.
    """

    # Keyed on slug, not on Connect's numeric id: the slug is what ingest
    # denormalises onto every event and work row, so it is the only join key
    # pulse actually uses. Carrying the numeric id as well would be an unused
    # unique column that ingest could crash on -- two orgs with no id upstream
    # would collide on the same default.
    slug = models.CharField(max_length=120, unique=True, db_index=True)
    name = models.CharField(max_length=300, blank=True)
    funder_slug = models.CharField(max_length=120, blank=True)

    updated_at = models.DateTimeField(auto_now=True)

    # A row existing here means Connect named this partner to us. Most partners
    # have no row -- the export scopes its organizations list to the poller's
    # memberships -- and are represented by ``api._UnnamedOrg``, which sets this
    # False. Declared here so both stand-ins answer the same question and the
    # display can mark the difference. Not a field: it is true of the class.
    named = True

    def __str__(self) -> str:
        return f"{self.name or self.slug}"

    @property
    def display_name(self) -> str:
        """Never blank: falls back to the slug rather than rendering nothing.

        A partner with no name upstream should read as its identifier, which is
        at least true, instead of as an empty cell that looks like a bug.
        """
        return self.name or self.slug


class PulseOppGroup(models.Model):
    """Several Connect opportunities that were really one engagement.

    Connect creates an opportunity per cohort, and the Connect Interviews work
    was run as one engagement per partner: 37 opportunities for one partner, 35
    for another. Every Pulse surface repeated that split -- a partner reading
    as 40 engagements when it ran four, and an organisation's fee that had to
    be entered 37 times because a cost belongs to an opportunity.

    A group is a READING of the data, never a rewrite. The cohorts keep their
    own rows, their own services and their own invoices, because those are what
    Connect's exports and bills key on; delete the group and they are exactly
    as they were. That is also why membership is a nullable link rather than
    anything the ingest maintains: Connect has no grouping to mirror.
    """

    slug = models.SlugField(max_length=120, unique=True)
    name = models.CharField(max_length=300)
    # The group's own partner. A group spanning two organisations would have to
    # appear under both partners or neither, so the seeding command refuses one.
    org_slug = models.CharField(max_length=120, blank=True)
    why = models.TextField()

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]
        verbose_name = "grouped opportunity"

    def save(self, *args, **kwargs):
        if not (self.why or "").strip():
            raise ValueError(
                f"PulseOppGroup({self.slug!r}) needs a stated reason: a grouping says several "
                "engagements were really one, and unexplained it is a guess someone later trusts."
            )
        return super().save(*args, **kwargs)

    def __str__(self) -> str:
        return self.name


class PulseOpportunity(models.Model):
    """Cheap-tier mirror of an opportunity's display + rate metadata.

    Fed by ``/export/opp_org_program_list/``, which returns every visible opp
    *with* its lifetime ``visit_count`` in a single request — so the headline
    scale numbers cost essentially nothing to keep current.
    """

    opportunity_id = models.IntegerField(unique=True, db_index=True)
    name = models.CharField(max_length=300, blank=True)
    org_slug = models.CharField(max_length=120, blank=True)
    program_id = models.IntegerField(null=True, blank=True, db_index=True)
    country = models.CharField(max_length=2, blank=True)
    # Indexed: the delivery-type filter selects on it across every spine,
    # and the type menu groups by it.
    service_slug = models.CharField(max_length=48, blank=True, db_index=True)

    is_active = models.BooleanField(default=False)
    end_date = models.DateField(null=True, blank=True)
    lifetime_visit_count = models.IntegerField(default=0)
    # Scaffolding rather than delivery: a test program, a sandbox or demo
    # org, or an opportunity named as a test. Every Pulse figure excludes these,
    # and so does the marketplace. See `normalize.is_test_opportunity`.
    is_test = models.BooleanField(default=False, db_index=True)
    # Connect's own `Opportunity.is_test`, as the export sends it. `is_test` above is
    # this OR labs' name and org rules, so neither source alone can let a test through.
    connect_is_test = models.BooleanField(default=False)

    # The engagement this cohort belongs to, when several were really one.
    # On the opportunity rather than as a list on the group, so the database
    # guarantees one group per opportunity: a service counted under two groups
    # would make a partner's total disagree with the estate's, and no care in
    # application code enforces that as well as the column does.
    group = models.ForeignKey(
        "pulse.PulseOppGroup", null=True, blank=True, on_delete=models.SET_NULL, related_name="members"
    )

    currency = models.CharField(max_length=8, blank=True)
    # Filled from /export/opportunity/<id>/ on the slow tier. Null means the
    # budget has not been read yet or was never set on Connect — deliberately
    # distinct from zero, which would read as "fully spent".
    budget_per_visit = models.BigIntegerField(null=True, blank=True)
    total_budget = models.BigIntegerField(null=True, blank=True)
    budget_per_user = models.BigIntegerField(null=True, blank=True)
    max_visits_per_user = models.BigIntegerField(null=True, blank=True)
    # When the budget was last ASKED for, whether or not the read succeeded or
    # changed anything. The sweep takes the least recently asked first, so an
    # opportunity Connect 404s or leaves unset goes to the back of the queue
    # instead of holding its place at the front forever.
    budget_read_at = models.DateTimeField(null=True, blank=True)

    # USD per unit of this opportunity's own currency, taken from prod's own
    # conversion rather than an FX table: a completed work carries both
    # `saved_payment_accrued` and `saved_payment_accrued_usd`, and their ratio
    # IS the rate Connect applied. Read from the newest works first, so it
    # tracks the current rate rather than the one in force years ago.
    usd_rate = models.DecimalField(max_digits=18, decimal_places=12, null=True, blank=True)

    # Measured USD actually accrued to the worker per approved unit of work.
    # Preferred over converting budget_per_visit, because it is what was really
    # paid; the two agree to within cents, which the ingest asserts.
    usd_per_service = models.DecimalField(max_digits=12, decimal_places=4, null=True, blank=True)

    # When this opportunity's invoices were last read (`PulseInvoice`). Null
    # until the first read, so a sweep can drain the unread ones first.
    invoices_synced_at = models.DateTimeField(null=True, blank=True)

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name_plural = "pulse opportunities"

    def __str__(self) -> str:
        return f"{self.opportunity_id} · {self.name[:40]}"


class PulseEvent(models.Model):
    """One delivered service.

    NOTE: adding a column here is a privacy decision. See the module docstring —
    there is a test asserting exactly this field list.
    """

    connect_visit_id = models.BigIntegerField(unique=True, db_index=True)
    opportunity_id = models.IntegerField(db_index=True)
    program_id = models.IntegerField(null=True, blank=True, db_index=True)
    # Indexed for the same reason program_id is: the partner filter selects on
    # it directly and the partner menu groups by it, both over the whole table.
    org_slug = models.CharField(max_length=120, blank=True, db_index=True)

    # field_ts = when the service happened; sync_ts = when Connect received it.
    # These differ by a median of 9 minutes and a p90 of ~3 hours because the
    # work happens where there is no signal. Both matter: replay is paced on
    # field_ts, freshness is judged on sync_ts.
    field_ts = models.DateTimeField(db_index=True)
    sync_ts = models.DateTimeField(db_index=True)

    lat = models.FloatField(null=True, blank=True)
    lon = models.FloatField(null=True, blank=True)
    country = models.CharField(max_length=2, blank=True, db_index=True)

    status = models.CharField(max_length=32, db_index=True)
    flagged = models.BooleanField(default=False)
    flag_type = models.CharField(max_length=48, blank=True)
    review_status = models.CharField(max_length=24, blank=True)

    # Indexed: the delivery-type filter selects on it across every spine,
    # and the type menu groups by it.
    service_slug = models.CharField(max_length=48, blank=True, db_index=True)
    # Indexed: the worker roster on a partner window groups by this across the
    # whole table, and a worker window selects on it directly.
    worker_hash = models.CharField(max_length=64, blank=True, db_index=True)
    usd_to_worker = models.DecimalField(max_digits=12, decimal_places=4, null=True, blank=True)

    # When this row's coordinates were folded into PulseGridCell. Separating
    # "folded" from "deleted" is what lets the rows be KEPT as a local fact
    # store: the fold used to guarantee it could not double-count by deleting
    # in the same transaction, and this timestamp provides that guarantee
    # instead. Retention then becomes a second, independent step that can be
    # turned off (PULSE_EVENT_RETENTION_DAYS = None) without breaking the map.
    #
    # Why keep them at all: re-deriving a new aggregate from local rows is a
    # query, whereas re-pulling them is ~1.6M rows over an API that ships each
    # visit's full form JSON -- about an hour and ~2 GB. The rows themselves are
    # cheap (no form_json is ever stored, so ~300 MB for all history).
    folded_at = models.DateTimeField(null=True, blank=True, db_index=True)

    class Meta:
        indexes = [
            models.Index(fields=["field_ts", "opportunity_id"]),
            models.Index(fields=["sync_ts"]),
            # The connectivity pairs (connectivity._pair_counts) read every event in
            # worker order: LEAD(field_ts) OVER (PARTITION BY worker_hash ORDER BY
            # field_ts). Their date bound keeps nearly every row, so no range index
            # helps; this hands the window its rows already sorted, from the index
            # alone, instead of an external sort of the whole table on every call.
            models.Index(
                fields=["worker_hash", "field_ts"],
                include=["sync_ts", "lon", "country", "opportunity_id"],
                name="pulseevent_worker_seq",
            ),
            # Each partner's first sync (network_api.first_service_by_partner): one
            # index probe per partner instead of a scan of every event.
            models.Index(fields=["org_slug", "sync_ts"], name="pulseevent_org_sync"),
        ]

    def __str__(self) -> str:
        return f"visit {self.connect_visit_id} · {self.status}"


class PulseWork(models.Model):
    """One unit of payable work — the money and payment-status spine.

    Sourced from ``completed_works``, which is **25x cheaper than
    ``user_visits``** (53 vs 1,346 bytes/row gzipped) because it carries no
    ``form_json``. All 1.65M visits' worth of history is ~87 MB here versus
    ~7.5 GB via visits, so this stream — not the visit stream — is what carries
    deep history.

    It is *not* one row per visit. Measured ratios of works-to-visits: ~0.92 for
    simple programs (Malaria RDT, Sahaj), but ~0.23 for KMC, where one payment
    unit spans several follow-up visits. So this answers "how much work was done
    and paid for", never "how many visits happened" — that number comes free
    from ``PulseOpportunity.lifetime_visit_count``.

    No natural key: the export omits ``id`` (it is used for the cursor but not
    serialised). ``work_key`` is a salted hash of the identifying tuple, so rows
    dedupe across overlapping polls without storing the beneficiary identifier
    the tuple contains.
    """

    work_key = models.CharField(max_length=64, unique=True, db_index=True)
    opportunity_id = models.IntegerField(db_index=True)
    program_id = models.IntegerField(null=True, blank=True, db_index=True)
    # Indexed: money per partner groups by this across every row of the spine.
    org_slug = models.CharField(max_length=120, blank=True, db_index=True)

    # Indexed for the same reason as on PulseEvent: money per worker groups by
    # this over every row of the spine.
    worker_hash = models.CharField(max_length=64, blank=True, db_index=True)
    payment_unit_id = models.IntegerField(null=True, blank=True)
    # Keyed hash of (opportunity, beneficiary): distinct values on an
    # opportunity count the people it reached. Never the identifier itself --
    # see ``normalize.beneficiary_key_for``. Blank on rows synced before it existed.
    beneficiary_key = models.CharField(max_length=64, blank=True, default="")
    # Indexed: the delivery-type filter selects on it across every spine,
    # and the type menu groups by it.
    service_slug = models.CharField(max_length=48, blank=True, db_index=True)
    # Denormalised from the opportunity (works carry no GPS of their own) so
    # money can be grouped by country without a join on every card.
    country = models.CharField(max_length=2, blank=True)

    status = models.CharField(max_length=32, db_index=True)
    created_ts = models.DateTimeField(db_index=True)
    status_ts = models.DateTimeField(null=True, blank=True)
    payment_date = models.DateTimeField(null=True, blank=True)

    approved_count = models.IntegerField(default=0)
    completed_count = models.IntegerField(default=0)
    usd_to_worker = models.DecimalField(max_digits=12, decimal_places=4, null=True, blank=True)
    usd_to_org = models.DecimalField(max_digits=12, decimal_places=4, null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["created_ts", "opportunity_id"]),
        ]

    def __str__(self) -> str:
        return f"work {self.work_key[:8]} · {self.status}"


class PulseGridCell(models.Model):
    """Aggregated geography, so the map can show history without holding it.

    Visit-level rows expire (see ``PULSE_EVENT_RETENTION_DAYS``); before they
    do, their coordinates are folded into ~1 km cells and the rows are deleted.
    A cell recording "412 services here" is genuinely not client-level data —
    it cannot be resolved back to a household — yet it renders a *denser* map
    than retaining the rows would, because it accumulates indefinitely.

    This is the mechanism that lets Pulse show years of coverage while storing
    no deep archive of beneficiary-level records.
    """

    lat_q = models.IntegerField()  # round(lat * 100) — ~1.1 km
    lon_q = models.IntegerField()
    country = models.CharField(max_length=2, blank=True, db_index=True)
    # Indexed: the delivery-type filter selects on it across every spine,
    # and the type menu groups by it.
    service_slug = models.CharField(max_length=48, blank=True, db_index=True)

    # Part of the cell key, so filtering the map by program narrows the
    # accumulated geography as well as the live points. The events being folded
    # always carried this; the fold simply never selected it, which left the
    # density layer showing every program's history under one program's
    # header -- a map glowing across four countries beside "COUNTRIES 1".
    # Nullable for cells folded before this existed.
    program_id = models.IntegerField(null=True, blank=True, db_index=True)

    n = models.IntegerField(default=0)
    # Kept per cell so the historical map can show *quality*, not just volume —
    # a cell with a high flag ratio is a story a bare count can't tell.
    approved_n = models.IntegerField(default=0)
    flagged_n = models.IntegerField(default=0)

    first_ts = models.DateTimeField(null=True, blank=True)
    last_ts = models.DateTimeField(null=True, blank=True, db_index=True)

    class Meta:
        unique_together = [("lat_q", "lon_q", "service_slug", "program_id")]
        indexes = [models.Index(fields=["country", "n"])]

    def __str__(self) -> str:
        return f"cell {self.lat_q/100:.2f},{self.lon_q/100:.2f} n={self.n}"

    @property
    def lat(self) -> float:
        return self.lat_q / 100.0

    @property
    def lon(self) -> float:
        return self.lon_q / 100.0


class PulseCursor(models.Model):
    """High-water mark for one (opportunity, endpoint) export stream."""

    opportunity_id = models.IntegerField(db_index=True)
    endpoint = models.CharField(max_length=48)

    last_id = models.BigIntegerField(null=True, blank=True)
    newest_sync_ts = models.DateTimeField(null=True, blank=True)
    last_polled_at = models.DateTimeField(null=True, blank=True)

    tier = models.CharField(max_length=12, choices=TIER_CHOICES, default=TIER_COLD, db_index=True)

    # Backfill walks *backwards* from the oldest row we hold; tailing walks
    # forwards from last_id. Keeping them separate means a slow backfill can
    # never stall the live tail.
    backfill_complete = models.BooleanField(default=False)
    backfill_oldest_id = models.BigIntegerField(null=True, blank=True)

    # How deep the completed walk actually went. `backfill_complete` alone is a
    # boolean with no notion of depth, and that is not a nuance -- it silently
    # caps every future backfill at the shallowest one ever run.
    #
    # Observed on prod: a `--days 37` pass walked each opportunity back 37 days.
    # For a large one the newest page of 1,000 visits already spans more than
    # that, so it hit the cutoff after a single page and was marked complete --
    # correct for 37 days. A later all-history pass then SKIPPED those
    # opportunities entirely, because complete-is-complete. They were the
    # opportunities holding almost all the volume: opp 411 sat at 1,000 stored
    # against 101,458 lifetime, flagged done.
    #
    # Storing the cutoff reached lets a deeper request re-open a shallower
    # completion. NULL means "completed at an unknown depth" (rows predating
    # this column) and is therefore always re-checked rather than trusted.
    backfill_complete_to = models.DateTimeField(null=True, blank=True)

    consecutive_failures = models.IntegerField(default=0)
    last_error = models.TextField(blank=True)
    # Only ``last_polled_at`` existed, and it is set on SUCCESS only. So a
    # cursor that always fails kept a frozen (or null) last_polled_at, stayed
    # permanently past due, and was re-polled on every single sweep -- forever,
    # with no record of when it last tried. Backoff needs its own clock. (#1277)
    last_failed_at = models.DateTimeField(null=True, blank=True)

    # The warehouse reconcile (connect_labs/warehouse/reconcile.py): a forward walk of
    # the whole export that applies status changes and deletions, resumable by page.
    reconciled_at = models.DateTimeField(null=True, blank=True)
    reconcile_started_at = models.DateTimeField(null=True, blank=True)
    reconcile_from_id = models.BigIntegerField(null=True, blank=True)
    reconcile_held_max = models.BigIntegerField(null=True, blank=True)

    class Meta:
        unique_together = [("opportunity_id", "endpoint")]

    def __str__(self) -> str:
        return f"{self.opportunity_id}/{self.endpoint} @ {self.last_id}"

    @property
    def due_at(self):
        """When this cursor next wants polling.

        A never-polled cursor is due at the epoch, not at ``now()``. Returning
        ``now()`` here looks equivalent but is not: callers capture their own
        ``now`` first and compare against this, so a freshly-evaluated ``now()``
        is always a few microseconds *later* and the cursor is never due. That
        bug polls nothing, forever, while looking perfectly healthy.

        A failing cursor backs off exponentially from its last ATTEMPT. Without
        this, an opportunity the poller cannot read (deleted upstream, or moved
        out of the poller user's org membership -- indistinguishable, since
        Connect answers both with 404) is retried at its tier cadence, which for
        a hot cursor is every 15 seconds, indefinitely. Measured 2026-08-25: 80
        such cursors, the worst at 71,905 consecutive failures dating to
        2026-07-29, together spending ~130k failed calls a day against
        production Connect. Backoff is capped rather than terminal so access
        that comes back is picked up on its own within the cap.
        """
        if self.consecutive_failures and self.last_failed_at is not None:
            return self.last_failed_at + timedelta(seconds=self.failure_backoff_seconds)
        if self.last_polled_at is None:
            return _EPOCH
        return self.last_polled_at + timedelta(seconds=TIER_INTERVALS_SECONDS[self.tier])

    @property
    def failure_backoff_seconds(self) -> int:
        """Delay before retrying a failing cursor: 60s doubling to a 6h ceiling.

        The exponent is clamped before shifting, not after -- ``2 **
        consecutive_failures`` on the real worst-case value (71,905) is an
        integer with ~21,600 digits, and computing one per cursor per sweep to
        then throw it away would be its own outage.
        """
        if not self.consecutive_failures:
            return 0
        exponent = min(self.consecutive_failures - 1, _FAILURE_BACKOFF_MAX_DOUBLINGS)
        return min(_FAILURE_BACKOFF_BASE_SECONDS * (2**exponent), _FAILURE_BACKOFF_CAP_SECONDS)

    def is_due(self, now=None) -> bool:
        return (now or timezone.now()) >= self.due_at


class PulseRollup(models.Model):
    """Hourly aggregate, so no card ever scans raw events."""

    bucket_hour = models.DateTimeField(db_index=True)
    opportunity_id = models.IntegerField(db_index=True)
    status = models.CharField(max_length=32)

    n = models.IntegerField(default=0)
    flagged_n = models.IntegerField(default=0)
    usd = models.DecimalField(max_digits=14, decimal_places=4, default=0)

    class Meta:
        unique_together = [("bucket_hour", "opportunity_id", "status")]
        indexes = [models.Index(fields=["bucket_hour", "status"])]


class PulseCountryOverride(models.Model):
    """A country set by a person for an opportunity whose visits carry no GPS.

    ``PulseOpportunity.country`` is the modal country of an opportunity's visits (``ingest.
    refresh_opportunity_countries``), and nothing else says where one ran. An opportunity whose app never recorded a
    location therefore has none, and every country-scoped figure, the cost-effectiveness ranking included, leaves it
    out. A person who knows where it ran records it here, with the evidence in ``note``. GPS always wins: the refresh
    applies an override only to an opportunity none of whose stored visits has a country.
    """

    opportunity_id = models.IntegerField(unique=True)
    country = models.CharField(max_length=2, help_text="ISO alpha-2, e.g. ZM")
    note = models.CharField(max_length=300, help_text="Why: the evidence for the country")
    set_by = models.CharField(max_length=120, blank=True)
    set_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.opportunity_id} -> {self.country}"


class PulseServiceOverride(models.Model):
    """A delivery type set by a person where Connect's is wrong for the work.

    ``PulseOpportunity.service_slug`` is Connect's programme delivery type (else a name-based guess), and it picks the
    cost-effectiveness model. A programme Connect recorded as a non-managed or legacy type that in fact ran a modelled
    intervention (Solina's August 2024 Child Health Campaign, in the "Legacy Real Program") is then never valued. A
    person who knows records the right type here, with the evidence in ``note``; it wins over Connect's each refresh
    (``ingest.refresh_opportunities`` and ``reclassify_opportunities``), and ``pulse_set_service`` sets and clears it.
    """

    opportunity_id = models.IntegerField(unique=True)
    service_slug = models.CharField(max_length=48, help_text="e.g. chc, mbw, kmc")
    note = models.CharField(max_length=300, help_text="Why: the evidence for the type")
    set_by = models.CharField(max_length=120, blank=True)
    set_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.opportunity_id} -> {self.service_slug}"


class PulseScalar(models.Model):
    """All-time figures refreshed on the cheap tier (lifetime visits, opp counts…)."""

    key = models.CharField(max_length=64, unique=True)
    value = models.JSONField(default=dict)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return self.key


class PulseIngestHealth(models.Model):
    """Per-tier ingest health.

    Exists so the read API can refuse to claim LIVE when ingest is actually
    dead. The poller runs on a user's refreshable Connect token, and refresh
    tokens have an absolute lifetime — so "stopped working days ago" is a real
    steady state that must be visible rather than inferred.
    """

    tier = models.CharField(max_length=24, unique=True)
    last_success_at = models.DateTimeField(null=True, blank=True)
    last_attempt_at = models.DateTimeField(null=True, blank=True)
    last_error_at = models.DateTimeField(null=True, blank=True)
    last_error = models.TextField(blank=True)
    consecutive_failures = models.IntegerField(default=0)

    def __str__(self) -> str:
        return f"{self.tier}: {'ok' if self.is_healthy else 'UNHEALTHY'}"

    @property
    def stale_after_seconds(self) -> int:
        """How old a success may get on THIS tier before it means anything.

        Each ingest tier runs on its own beat, so one shared threshold is only
        ever right for the fastest of them. It used to be 6x the hot interval --
        six minutes -- which held while every tier ran at least every five. When
        the cheap tier moved to every fifteen (it is one ~4.5s upstream call
        against a list that changes daily), it spent nine minutes out of every
        fifteen looking dead, and the whole display said "Data is not live" over
        data that was thirty seconds old.

        Six times the tier's OWN cadence keeps the original intent: generous
        enough that one transient failure does not red-flag a wall display,
        bounded enough that a dead token cannot masquerade as live all
        afternoon.
        """
        return 6 * TIER_CADENCE_SECONDS.get(self.tier, TIER_INTERVALS_SECONDS[TIER_HOT])

    @property
    def is_healthy(self) -> bool:
        """Healthy = a success recently enough to trust what's on screen."""
        if self.last_success_at is None:
            return False
        age = (timezone.now() - self.last_success_at).total_seconds()
        return age < self.stale_after_seconds and self.consecutive_failures < 5


class PulseReport(models.Model):
    """A donor stewardship report — a saved scope, window and set of manual copy.

    The report holds *only* what Pulse cannot compute. Every figure that can be
    derived is derived at render time from the works spine, so a report reopened
    six months later reflects corrected data rather than a stale copy taken the
    day it was written. That is the opposite of the usual "snapshot the numbers"
    instinct, and it is deliberate: a donor report whose figures silently
    disagree with the platform is worse than one that has to be re-read.

    **Everything counted here is verified, reimbursed delivery.** The spine is
    ``PulseWork`` filtered to ``status="approved"``, not ``PulseEvent``, for two
    independent reasons that happen to point the same way:

    * It is the reimbursement record. Counting recorded-but-unapproved visits
      would put work we did not pay for into a funder's total.
    * Events are retained ~30 days (``PULSE_EVENT_RETENTION_DAYS``) because they
      carry ``form_json`` at 1,346 B/row; works are 53 B/row and are kept in
      full. Keying the report on events would make any window older than a month
      silently report zero.

    Note that a work is *not* a visit: measured ratios run ~0.92 for simple
    programs and ~0.23 for KMC, where one payment unit spans several follow-up
    visits. So this reports units of service delivered and paid for, which is
    what a funder is being told about, and never claims to be a visit count.
    """

    # Basis for a derived deliverable line. Deliberately short: every option is
    # a verified, reimbursed quantity. There is no "recorded visits" basis --
    # see the class docstring.
    BASIS_SERVICES = "services"
    BASIS_WORKS = "works"
    BASIS_WORKERS = "workers"
    BASIS_MANUAL = "manual"

    BASIS_CHOICES = [
        (BASIS_SERVICES, "Verified service deliveries"),
        (BASIS_WORKS, "Completed care episodes (payment units)"),
        (BASIS_WORKERS, "Frontline workers"),
        (BASIS_MANUAL, "Entered by hand"),
    ]

    # URL identity. Unguessable so the same row can back both the authenticated
    # editor and a shared read-only link without a second identifier.
    slug = models.CharField(max_length=64, unique=True, db_index=True)

    eyebrow = models.CharField(max_length=120, blank=True, default="Donor stewardship report")
    title = models.CharField(max_length=300, blank=True)
    prepared_for = models.CharField(max_length=300, blank=True)

    # The gift is the funder's own figure; Connect never sees it. Stored as
    # text, not a decimal, because reports say "$20,000" and also "£15k over two
    # years" and coercing the second into a number would lose the report.
    gift_line = models.CharField(max_length=300, blank=True)

    window_start = models.DateField(null=True, blank=True)
    window_end = models.DateField(null=True, blank=True)

    # Scope. Composes exactly as the display filters do -- these are handed
    # straight to the same `_program_scope` the live API uses, so a report can
    # never drift from what the dashboard would show for the same selection.
    program_id = models.IntegerField(null=True, blank=True, db_index=True)
    org_slug = models.CharField(max_length=120, blank=True)
    opportunity_id = models.IntegerField(null=True, blank=True)
    service_slug = models.CharField(max_length=48, blank=True)

    intro = models.TextField(blank=True)
    where_we_worked = models.TextField(blank=True)
    partner_funding = models.TextField(blank=True)
    footnote = models.TextField(blank=True)

    photo = models.ImageField(upload_to="pulse_reports/", null=True, blank=True)
    photo_caption = models.TextField(blank=True)

    # [{"label", "description", "basis", "multiplier", "override", "emphasis"}]
    # A line with basis=manual, or with a non-null override, is human-entered
    # and is badged as such in the editor -- the reader of a donor report is
    # entitled to know which figures the platform stands behind.
    deliverables = models.JSONField(default=list, blank=True)
    # Free-text site names (camps, wards, facilities). Connect does not model
    # these, so they are typed.
    site_chips = models.JSONField(default=list, blank=True)

    show_partner_names = models.BooleanField(default=True)
    revoked = models.BooleanField(default=False)

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="pulse_reports"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at"]

    def __str__(self) -> str:
        return f"{self.title or 'Untitled report'}{' (revoked)' if self.revoked else ''}"

    @property
    def is_usable(self) -> bool:
        return not self.revoked

    def scope_params(self) -> dict:
        """The report's scope as the GET params ``_program_scope`` expects.

        Expressed as query params rather than as a bespoke filter path so the
        report and the dashboard cannot disagree: both run the same resolver.
        """
        params = {}
        if self.program_id:
            params["program"] = str(self.program_id)
        if self.org_slug:
            params["org"] = self.org_slug
        if self.opportunity_id:
            params["opportunity"] = str(self.opportunity_id)
        if self.service_slug:
            params["service"] = self.service_slug
        if self.window_start:
            params["from"] = self.window_start.isoformat()
        if self.window_end:
            params["to"] = self.window_end.isoformat()
        return params


class PulsePublicToken(models.Model):
    """A revocable, individually-scoped public link.

    Individually scoped on purpose: a link handed to one funder can be killed
    without breaking anyone else's. A single shared public URL would be a
    one-way door.
    """

    token = models.CharField(max_length=64, unique=True, db_index=True)
    label = models.CharField(max_length=200, blank=True)
    layout_slug = models.CharField(max_length=64, default="nightmap")

    # If False the page renders partner orgs as descriptors ("a partner in
    # northern Nigeria") instead of names. Partner volumes and per-service
    # rates are commercial information; this is the escape hatch if one objects.
    show_partner_names = models.BooleanField(default=True)

    revoked = models.BooleanField(default=False)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="pulse_tokens"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    last_viewed_at = models.DateTimeField(null=True, blank=True)
    view_count = models.IntegerField(default=0)

    def __str__(self) -> str:
        return f"{self.label or self.token[:8]}{' (revoked)' if self.revoked else ''}"

    @property
    def is_usable(self) -> bool:
        return not self.revoked


class PulseInvoice(models.Model):
    """An invoice exactly as Connect exports it (`/export/opportunity/<id>/invoice/`).

    Mirrored as-is and rewritten on every sync, so nothing labs decides may be
    stored here -- that lives on `PulseInvoiceReview` and `PulseCostEntry`,
    which the sync never touches.

    Connect raises two kinds of invoice, and they mean different things for
    what a service cost:

    * **Service delivery** (`service_delivery=True`) bills the per-service pay
      that already accrued on completed works (worker + org). Counting it again
      would double the money, so it is used to *reconcile*, not to add.
    * **Custom** (`service_delivery=False`) is everything else an organisation
      is paid for: start-up and other fixed costs. None of it is visible on a
      completed work, which is why the portfolio's figures left out $241k of
      it until this model existed.
    """

    opportunity_id = models.IntegerField(db_index=True)
    invoice_number = models.CharField(max_length=50)
    amount = models.DecimalField(max_digits=16, decimal_places=2, null=True, blank=True)  # local currency
    amount_usd = models.DecimalField(max_digits=16, decimal_places=2, null=True, blank=True)
    date = models.DateField(null=True, blank=True)
    service_delivery = models.BooleanField(default=True)
    # Connect exports only the ExchangeRate row's id, not the rate.
    exchange_rate_id = models.IntegerField(null=True, blank=True)

    synced_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ("opportunity_id", "invoice_number")

    def __str__(self) -> str:
        kind = "service delivery" if self.service_delivery else "fixed"
        return f"{self.opportunity_id} · {self.invoice_number} ({kind})"


class PulseInvoiceReview(models.Model):
    """A person's decision about one invoice. Labs-only; Connect never sees it.

    Keyed by the invoice's natural key rather than a foreign key, so it
    survives the mirror being rewritten and applies to an invoice before it has
    even been synced. A decision without a reason is not accepted -- the same
    rule as the directory's mapping tabs.
    """

    opportunity_id = models.IntegerField(db_index=True)
    invoice_number = models.CharField(max_length=50)
    usd_override = models.DecimalField(max_digits=16, decimal_places=2, null=True, blank=True)
    exclude = models.BooleanField(default=False, help_text="Leave this invoice out of every cost figure.")
    reason = models.TextField()
    decided_by = models.CharField(max_length=200, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        from connect_labs.pulse import costs

        costs.invalidate()

    def delete(self, *args, **kwargs):
        result = super().delete(*args, **kwargs)
        from connect_labs.pulse import costs

        costs.invalidate()
        return result

    class Meta:
        unique_together = ("opportunity_id", "invoice_number")


class PulseCostEntry(models.Model):
    """A cost Connect does not hold, entered in labs.

    For money that really went to an organisation but never passed through
    Connect -- the interview cohorts' org fees are the first case: 72
    opportunities with worker pay and neither org pay nor a single invoice.

    An entry names an opportunity OR an engagement (`PulseOppGroup`), never
    both and never neither. The interviews are why the second exists: one fee
    was agreed for work Connect recorded as 37 opportunities, and entering a
    thirty-seventh of it against each of them would be inventing a split
    nobody agreed. A group's entry is apportioned over its cohorts' approved
    units when costs are read, so every per-opportunity figure keeps working.
    """

    KIND_FIXED = "fixed"
    KIND_ORG_FEE = "org_fee"
    KIND_CHOICES = [
        (KIND_FIXED, "Startup and supplies"),
        (KIND_ORG_FEE, "Organisation's per-service fee paid outside Connect"),
    ]

    opportunity_id = models.IntegerField(null=True, blank=True, db_index=True)
    group = models.ForeignKey(
        "pulse.PulseOppGroup", null=True, blank=True, on_delete=models.CASCADE, related_name="cost_entries"
    )
    kind = models.CharField(max_length=16, choices=KIND_CHOICES)
    usd = models.DecimalField(max_digits=16, decimal_places=2)
    date = models.DateField(null=True, blank=True)
    reason = models.TextField()
    source = models.CharField(
        max_length=300, blank=True, help_text="Where the figure came from: contract, ledger, email."
    )
    entered_by = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def save(self, *args, **kwargs):
        named = [x for x in (self.opportunity_id, self.group_id) if x is not None]
        if len(named) != 1:
            raise ValueError(
                "PulseCostEntry names an opportunity or an engagement, never both and never "
                f"neither (opportunity_id={self.opportunity_id!r}, group_id={self.group_id!r}). "
                "A cost with two owners is counted twice; a cost with none is counted nowhere."
            )
        super().save(*args, **kwargs)
        from connect_labs.pulse import costs

        costs.invalidate()

    def delete(self, *args, **kwargs):
        result = super().delete(*args, **kwargs)
        from connect_labs.pulse import costs

        costs.invalidate()
        return result

    class Meta:
        verbose_name_plural = "pulse cost entries"


class PulseReconstructedInvoice(models.Model):
    """An invoice Connect would hold had every payment for the opportunity gone through it.

    Imported from the invoices sheet (``pulse.ledger``), which is built outside labs from a filtered
    Intacct pull: what Dimagi paid an organisation beyond what Connect recorded (``LLO_PAYMENT``),
    and what it bought directly for the programme (``DIRECT_COST``). Labs keeps no accounting line
    behind it; ``description`` names the organisation or supplier and the bill numbers.

    The fields are Connect's own ``PaymentInvoice`` fields, so each row is the
    entry that would be written back to Connect: an ``LLO_PAYMENT`` is a custom invoice
    (``service_delivery=False``) paid to the opportunity's organisation; a ``DIRECT_COST`` has no
    Connect object yet (it was paid to a supplier, not the organisation) and says so.

    Replaced on every import. A row counts in every cost figure (``costs.opportunity_costs``)
    unless the sheet says it does not count; ``pushed_invoice_number`` is set once it has been
    written to Connect.
    """

    LLO_PAYMENT, DIRECT_COST = "llo_payment", "direct_cost"
    KIND_CHOICES = [
        (LLO_PAYMENT, "Payment to the organisation Connect did not record (a Connect custom invoice)"),
        (DIRECT_COST, "Bought directly for the programme (no Connect object yet)"),
    ]

    opportunity_id = models.IntegerField(db_index=True)
    kind = models.CharField(max_length=16, choices=KIND_CHOICES)
    # Connect's PaymentInvoice fields.
    invoice_number = models.CharField(max_length=50, unique=True)
    amount_usd = models.DecimalField(max_digits=16, decimal_places=2)
    date = models.DateField(null=True, blank=True)
    start_date = models.DateField(null=True, blank=True)
    end_date = models.DateField(null=True, blank=True)
    title = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    # How it was made, and what has been decided about it.
    basis = models.JSONField(default=dict)
    excluded_reason = models.TextField(blank=True)
    pushed_invoice_number = models.CharField(max_length=50, blank=True)
    built_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["opportunity_id", "kind"]
        constraints = [
            models.UniqueConstraint(fields=["opportunity_id", "kind"], name="pulse_one_reconstructed_per_kind")
        ]

    @property
    def service_delivery(self) -> bool:
        return False

    @property
    def counted(self) -> bool:
        return not self.excluded_reason

    def __str__(self) -> str:
        return f"{self.opportunity_id} · {self.kind} · {self.amount_usd}"
