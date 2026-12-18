"""
SQL cache models for the analysis framework.

Four tables for different cache levels:
- RawVisitCache: Raw visit data from CSV (one row per visit)
- ComputedVisitCache: Computed visit fields (one row per visit per config)
- ComputedFLWCache: Aggregated FLW results (one row per FLW per config)
- ComputedEntityCache: Aggregated per-entity results (one row per linking_field value per config)

All tables use TTL-based cleanup via expires_at field.
Cache invalidation is based on visit_count changes.
"""

from django.db import models
from django.utils import timezone

# One expired-row purge used to be a single DELETE of everything past its expiry: on
# the raw visit cache that was ~70k wide rows (each with TOASTed form JSON) in one
# statement, mean 12.8s and up to 190s, holding one transaction and one WAL burst on
# the database every other labs app shares. Batches keep each statement short.
PURGE_BATCH_SIZE = 2000


def delete_expired_in_batches(model, batch_size: int = PURGE_BATCH_SIZE) -> int:
    """Delete ``model``'s rows that expired before now, ``batch_size`` at a time.

    The cut-off is read once, so rows that expire while the purge runs wait for the
    next one rather than keeping this loop going. Each batch is its own statement
    (autocommit), picked through the ``expires_at`` index.
    """
    cutoff = timezone.now()
    total = 0
    while True:
        ids = list(model.objects.filter(expires_at__lt=cutoff).values_list("pk", flat=True)[:batch_size])
        if not ids:
            return total
        deleted, _ = model.objects.filter(pk__in=ids, expires_at__lt=cutoff).delete()
        total += deleted
        if len(ids) < batch_size:
            return total


class RawVisitCache(models.Model):
    """
    Cached raw visit data from the Connect API.

    One row per visit. Mirrors the columns from UserVisitDataSerializer.
    Shared across all configs for the same opportunity.
    """

    # Cache metadata
    opportunity_id = models.IntegerField(db_index=True)
    # Pipeline-id discriminator. Multiple pipelines for the same opportunity
    # (e.g. visits + registrations + gs_forms in MBW V2) used to share this
    # table — each pipeline's wholesale DELETE+INSERT clobbered the previous
    # pipeline's rows, leaving only the last writer's data (issue #116).
    # With pipeline_id set, every pipeline on a non-visits source owns its own
    # slot. Pipelines on the user_visits export all read the identical export,
    # so they share ONE slot per opportunity, tagged USER_VISITS_RAW_SLOT (-1)
    # -- see analysis.config.raw_cache_slot (#1921). Nullable so callers
    # without a workflow definition id (legacy / ad-hoc analyses) still work;
    # in that case the cache behaves as it did before #116.
    pipeline_id = models.IntegerField(null=True, blank=True, db_index=True)
    visit_count = models.IntegerField(help_text="Visit count when cached, for invalidation")
    expires_at = models.DateTimeField(db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    # Visit data (mirrors UserVisitDataSerializer columns)
    visit_id = models.CharField(
        max_length=255, db_index=True, help_text="Visit ID (numeric for Connect, UUID for CCHQ)"
    )
    username = models.CharField(max_length=255, db_index=True)
    deliver_unit = models.CharField(max_length=500, blank=True)
    deliver_unit_id = models.IntegerField(null=True, blank=True)
    entity_id = models.CharField(max_length=255, blank=True)
    entity_name = models.CharField(max_length=500, blank=True)
    visit_date = models.DateField(db_index=True, null=True, blank=True)
    status = models.CharField(max_length=50, db_index=True, blank=True)
    reason = models.TextField(blank=True)
    location = models.CharField(max_length=255, blank=True)
    flagged = models.BooleanField(default=False)
    flag_reason = models.JSONField(default=dict, blank=True)
    form_json = models.JSONField(default=dict, blank=True)
    completed_work = models.JSONField(default=dict, blank=True)
    status_modified_date = models.DateTimeField(null=True, blank=True)
    review_status = models.CharField(max_length=50, blank=True)
    review_created_on = models.DateTimeField(null=True, blank=True)
    justification = models.TextField(blank=True)
    date_created = models.DateTimeField(null=True, blank=True)
    completed_work_id = models.IntegerField(null=True, blank=True)
    images = models.JSONField(default=list, blank=True)
    # Whether the fetch that wrote this row ASKED Connect for images. Without it,
    # "no images on these rows" is ambiguous -- it means either "this visit has no
    # photo" or "nobody asked for photos when this was cached" -- and the image
    # reader resolved that ambiguity by re-downloading the whole opportunity. For a
    # case whose visits have no photo that happened on EVERY open: measured
    # 2026-09-11, 40s for one case on opp 524 (23s of it outbound).
    images_fetched = models.BooleanField(default=False)
    user_id = models.CharField(
        max_length=64, blank=True, help_text="Connect user UUID, for building shareable visit links"
    )
    user_visit_id = models.CharField(
        max_length=64, blank=True, help_text="Connect UserVisit UUID, for building shareable visit links"
    )
    # When this row last changed in the slot. A slot kept up to date in place (``incremental``) reads
    # it to carry only what changed into the stages computed from the slot. NULL on rows written
    # before it existed.
    changed_at = models.DateTimeField(null=True, blank=True)
    # A fingerprint of the row's contents, for a source whose contents are read from where they are
    # kept: ``form_json`` is then empty, and this is how a changed row is told from a re-sent one.
    # NULL on every other row, and on rows written before it existed (their ``form_json`` is compared).
    content_hash = models.CharField(max_length=64, null=True, blank=True)

    class Meta:
        app_label = "labs"
        db_table = "labs_raw_visit_cache"
        constraints = [
            # Pipeline-isolated unique key. Includes pipeline_id so two
            # pipelines for the same opportunity don't collide (#116);
            # includes visit_count so concurrent streaming writers (each
            # tagged with its own negative sentinel visit_count) can
            # coexist until one finalizes (#109). Within a single writer
            # for a single pipeline, an in-batch dup raises
            # CacheConcurrencyError.
            models.UniqueConstraint(
                fields=["opportunity_id", "pipeline_id", "visit_count", "visit_id"],
                name="uniq_raw_visit_cache_opp_pipe_count_visit",
            ),
        ]
        indexes = [
            models.Index(fields=["opportunity_id", "visit_count"]),
            models.Index(fields=["opportunity_id", "username"]),
            models.Index(
                fields=["opportunity_id", "pipeline_id", "changed_at", "visit_id"], name="raw_visit_slot_changed"
            ),
            # ``slot_has_image_data`` asks whether a slot was fetched with images. A
            # slot is fetched with them or without them as a whole, so the answer is
            # usually "no" -- which, without this, meant reading every row of the
            # slot to find none. Partial: only slots fetched with images are in it.
            models.Index(
                fields=["opportunity_id", "pipeline_id", "visit_count"],
                condition=models.Q(images_fetched=True),
                name="raw_visit_images_fetched",
            ),
        ]

    @classmethod
    def cleanup_expired(cls):
        """Delete all expired cache entries (in batches: see ``delete_expired_in_batches``)."""
        return delete_expired_in_batches(cls)

    @classmethod
    def invalidate_opportunity(cls, opportunity_id: int):
        """Delete all cache entries for an opportunity."""
        deleted, _ = cls.objects.filter(opportunity_id=opportunity_id).delete()
        return deleted


class ComputedVisitCache(models.Model):
    """
    Cached computed visit results.

    One row per visit per config. Stores computed fields as JSON.
    Different configs produce different rows (identified by config_hash).
    """

    # Cache metadata
    opportunity_id = models.IntegerField(db_index=True)
    # Same pipeline-id discriminator as RawVisitCache (issue #116). This table
    # never got the #116 fix originally applied to RawVisitCache: rows were
    # keyed only by (opportunity_id, config_hash), so two different pipelines
    # for the same opportunity whose configs happened to hash identically
    # (config_hash excludes pipeline_id/data_source/grouping_key — see
    # get_config_hash) would silently read and overwrite each other's cached
    # rows. Nullable so legacy/ad-hoc callers without a pipeline_id keep the
    # pre-existing shared-slot behavior.
    pipeline_id = models.IntegerField(null=True, blank=True, db_index=True)
    config_hash = models.CharField(max_length=32, db_index=True, help_text="Hash of analysis config")
    visit_count = models.IntegerField(help_text="Visit count when cached, for invalidation")
    expires_at = models.DateTimeField(db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    # Visit identification
    visit_id = models.CharField(max_length=255, db_index=True)
    username = models.CharField(max_length=255)

    # Base visit fields (denormalized from RawVisitCache to avoid joins)
    visit_date = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=50, blank=True, null=True)
    flagged = models.BooleanField(default=False)
    location = models.CharField(max_length=255, blank=True, null=True)
    deliver_unit = models.CharField(max_length=500, blank=True, null=True)
    deliver_unit_id = models.IntegerField(null=True, blank=True)
    entity_id = models.CharField(max_length=255, blank=True, null=True, db_index=True)
    entity_name = models.CharField(max_length=500, blank=True, null=True)

    # Computed data
    computed_fields = models.JSONField(default=dict, help_text="Computed field values from config")

    class Meta:
        app_label = "labs"
        db_table = "labs_computed_visit_cache"
        constraints = [
            # Concurrent pipeline runs targeting the same (opp, config)
            # used to silently both succeed and produce 2x rows. The
            # constraint forces one writer to win on insert; the loser
            # raises CacheConcurrencyError → pipeline reports a clear
            # "another run in flight" message and stops.
            models.UniqueConstraint(
                fields=["opportunity_id", "pipeline_id", "config_hash", "visit_id"],
                name="uniq_computed_visit_cache_opp_pipe_config_visit",
            ),
        ]
        indexes = [
            models.Index(fields=["opportunity_id", "pipeline_id", "config_hash", "visit_count"]),
        ]

    @classmethod
    def cleanup_expired(cls):
        """Delete all expired cache entries (in batches: see ``delete_expired_in_batches``)."""
        return delete_expired_in_batches(cls)

    @classmethod
    def invalidate_opportunity_config(cls, opportunity_id: int, config_hash: str):
        """Delete cache entries for a specific opportunity and config."""
        deleted, _ = cls.objects.filter(
            opportunity_id=opportunity_id,
            config_hash=config_hash,
        ).delete()
        return deleted


class ComputedEntityCache(models.Model):
    """
    Cached aggregated per-entity results.

    One row per entity per config. Stores aggregated fields as JSON. Used by analyses
    whose unit of interest is a tracked thing (a beneficiary case, child, household)
    rather than the worker who served them. The pipeline groups raw visits by
    AnalysisPipelineConfig.linking_field and emits one row per distinct value.

    Mirrors ComputedFLWCache field-for-field, swapping `username` for `entity_id` as
    the row key. `username` is retained as a denormalized representative FLW
    (typically `first(username)` per entity) so callers can answer "all entities for
    this FLW" without a join.
    """

    # Cache metadata
    opportunity_id = models.IntegerField(db_index=True)
    # See ComputedVisitCache.pipeline_id — same #116-style isolation gap, fixed
    # the same way.
    pipeline_id = models.IntegerField(null=True, blank=True, db_index=True)
    config_hash = models.CharField(max_length=32, help_text="Hash of analysis config")
    visit_count = models.IntegerField(help_text="Visit count when cached, for invalidation")
    expires_at = models.DateTimeField(db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    # Entity identification
    entity_id = models.CharField(max_length=255)
    entity_name = models.CharField(max_length=500, blank=True)
    username = models.CharField(
        max_length=255,
        blank=True,
        help_text="Representative FLW (typically first(username) per entity)",
    )

    # Aggregated data
    aggregated_fields = models.JSONField(default=dict, help_text="Aggregated field values")

    # Standard counters (parallels FLW)
    total_visits = models.IntegerField(default=0)
    first_visit_date = models.DateField(null=True, blank=True)
    last_visit_date = models.DateField(null=True, blank=True)

    class Meta:
        app_label = "labs"
        db_table = "labs_computed_entity_cache"
        constraints = [
            # See ComputedVisitCache constraint — same concurrency contract.
            models.UniqueConstraint(
                fields=["opportunity_id", "pipeline_id", "config_hash", "entity_id"],
                name="uniq_computed_entity_cache_opp_pipe_config_entity",
            ),
        ]
        indexes = [
            models.Index(fields=["opportunity_id", "pipeline_id", "config_hash", "visit_count"]),
            models.Index(fields=["opportunity_id", "pipeline_id", "config_hash", "username"]),
        ]

    @classmethod
    def cleanup_expired(cls):
        """Delete all expired cache entries (in batches: see ``delete_expired_in_batches``)."""
        return delete_expired_in_batches(cls)

    @classmethod
    def invalidate_opportunity_config(cls, opportunity_id: int, config_hash: str):
        """Delete cache entries for a specific opportunity and config."""
        deleted, _ = cls.objects.filter(
            opportunity_id=opportunity_id,
            config_hash=config_hash,
        ).delete()
        return deleted


class ComputedFLWCache(models.Model):
    """
    Cached aggregated FLW results.

    One row per FLW per config. Stores aggregated fields as JSON.
    This is the final output level for FLW analysis dashboards.
    """

    # Cache metadata
    opportunity_id = models.IntegerField(db_index=True)
    # See ComputedVisitCache.pipeline_id — same #116-style isolation gap, fixed
    # the same way.
    pipeline_id = models.IntegerField(null=True, blank=True, db_index=True)
    config_hash = models.CharField(max_length=32, db_index=True, help_text="Hash of analysis config")
    visit_count = models.IntegerField(help_text="Visit count when cached, for invalidation")
    expires_at = models.DateTimeField(db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    # FLW identification
    username = models.CharField(max_length=255, db_index=True)

    # Aggregated data
    aggregated_fields = models.JSONField(default=dict, help_text="Aggregated field values")

    # Standard FLW metrics (computed during aggregation)
    total_visits = models.IntegerField(default=0)
    approved_visits = models.IntegerField(default=0)
    pending_visits = models.IntegerField(default=0)
    rejected_visits = models.IntegerField(default=0)
    flagged_visits = models.IntegerField(default=0)
    first_visit_date = models.DateField(null=True, blank=True)
    last_visit_date = models.DateField(null=True, blank=True)

    class Meta:
        app_label = "labs"
        db_table = "labs_computed_flw_cache"
        constraints = [
            # See ComputedVisitCache constraint — same concurrency contract.
            models.UniqueConstraint(
                fields=["opportunity_id", "pipeline_id", "config_hash", "username"],
                name="uniq_computed_flw_cache_opp_pipe_config_username",
            ),
        ]
        indexes = [
            models.Index(fields=["opportunity_id", "pipeline_id", "config_hash", "visit_count"]),
        ]

    @classmethod
    def cleanup_expired(cls):
        """Delete all expired cache entries (in batches: see ``delete_expired_in_batches``)."""
        return delete_expired_in_batches(cls)

    @classmethod
    def invalidate_opportunity_config(cls, opportunity_id: int, config_hash: str):
        """Delete cache entries for a specific opportunity and config."""
        deleted, _ = cls.objects.filter(
            opportunity_id=opportunity_id,
            config_hash=config_hash,
        ).delete()
        return deleted


class RawSlotState(models.Model):
    """How far a raw slot that is kept up to date in place has read its source.

    One row per slot (``opportunity_id``, ``slot_id``), written in the same transaction as the rows
    it describes, so it never claims rows that are not there. ``incremental`` explains the scheme.
    """

    opportunity_id = models.IntegerField()
    slot_id = models.IntegerField()
    # Where the source's change feed stopped, in the source's own terms.
    source_cursor = models.JSONField(default=dict, blank=True)
    # The ``changed_at`` of the last rows written: the slot holds every change up to it.
    changed_through = models.DateTimeField(null=True, blank=True)
    # Moves when the slot loses a row or a row changes: a stage built on an older generation cannot
    # add what changed onto what it has, because what it has may count a row that is gone or moved.
    generation = models.IntegerField(default=0)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        app_label = "labs"
        db_table = "labs_raw_slot_state"
        constraints = [models.UniqueConstraint(fields=["opportunity_id", "slot_id"], name="uniq_raw_slot_state")]


class StageState(models.Model):
    """How far one computed stage of one pipeline config has carried its raw slot's changes.

    ``stage`` is ``visits``, ``flw`` or ``entity``. Written in the same transaction as the stage's
    rows. A stage whose row is missing, or whose ``generation`` is not its slot's, is rebuilt whole.
    """

    opportunity_id = models.IntegerField()
    pipeline_id = models.IntegerField(null=True, blank=True)
    config_hash = models.CharField(max_length=32)
    stage = models.CharField(max_length=16)
    # The raw slot the stage is computed from: rebuilding the slot forgets its stages.
    slot_id = models.IntegerField(null=True, blank=True)
    changed_through = models.DateTimeField(null=True, blank=True)
    # Progress beyond ``changed_through`` of a catch-up still under way: ``{"at": ..., "id": ...}`` of
    # the last raw row carried, so a run that was stopped resumes there.
    cursor = models.JSONField(default=dict, blank=True)
    generation = models.IntegerField(default=0)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        app_label = "labs"
        db_table = "labs_stage_state"
        constraints = [
            models.UniqueConstraint(
                fields=["opportunity_id", "pipeline_id", "config_hash", "stage"], name="uniq_stage_state"
            )
        ]
