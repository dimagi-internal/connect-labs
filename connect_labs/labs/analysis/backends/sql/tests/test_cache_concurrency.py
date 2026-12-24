"""Tests for cache concurrency guard.

Background: concurrent pipeline runs targeting the same (opportunity,
config) used to silently both succeed in writing their full row sets
because the delete-then-insert "guard" took no row locks when the table
was empty. Result: 2x rows in cache (incident on opp 765 — 172120 rows
for 86060 actual visits).

Migration 0011 adds UNIQUE constraints on each cache table. A concurrent
write now collides on insert: one writer wins, the loser raises
IntegrityError which the cache layer surfaces as
``CacheConcurrencyError``. The pipeline view catches this and reports a
clean SSE error so the user can retry.

These tests assert the new contract: single writes still work, and a
duplicate within a single batch raises the typed error.
"""

import pytest
from django.db import IntegrityError

from connect_labs.labs.analysis.backends.sql.cache import (
    CacheConcurrencyError,
    DuplicateSourceVisitsError,
    SQLCacheManager,
)
from connect_labs.labs.analysis.backends.sql.models import (
    ComputedEntityCache,
    ComputedFLWCache,
    ComputedVisitCache,
    RawVisitCache,
)


def _make_manager(opportunity_id=42, pipeline_id=1001, data_source=None):
    """Cache manager with config_hash + pipeline_id set so writes are scoped properly.

    Real production callers always have a pipeline_id (the workflow definition id).
    Tests pass an explicit one so unique constraints fire — Postgres treats NULLs
    as distinct, so the constraint doesn't catch in-batch dups when pipeline_id is None.
    """
    from connect_labs.labs.analysis.config import AnalysisPipelineConfig, DataSourceConfig

    config = AnalysisPipelineConfig(
        grouping_key="username", pipeline_id=pipeline_id, data_source=data_source or DataSourceConfig()
    )
    m = SQLCacheManager(opportunity_id=opportunity_id, config=config)
    m.config_hash = "deadbeefcafe1234deadbeefcafe1234"
    return m


@pytest.fixture
def manager():
    return _make_manager()


@pytest.mark.django_db
class TestRawVisitCacheConcurrency:
    """RawVisitCache: UNIQUE(opportunity_id, pipeline_id, visit_count, visit_id)."""

    def test_single_write_succeeds(self, manager):
        manager.store_raw_visits(
            visit_dicts=[
                {"id": 1, "username": "alice"},
                {"id": 2, "username": "bob"},
            ],
            visit_count=2,
        )
        assert RawVisitCache.objects.filter(opportunity_id=42).count() == 2

    def test_in_batch_dup_raises_concurrency_error(self, manager):
        """Same visit_id twice in one bulk_create -> caught by unique index -> typed error."""
        with pytest.raises(CacheConcurrencyError) as excinfo:
            manager.store_raw_visits(
                visit_dicts=[
                    {"id": 1, "username": "alice"},
                    {"id": 1, "username": "alice"},  # dup
                ],
                visit_count=2,
            )
        assert excinfo.value.table == "labs_raw_visit_cache"
        assert excinfo.value.opportunity_id == 42

    @pytest.mark.parametrize("refusals", [1, 2])
    def test_a_run_beaten_to_the_insert_writes_once_more(self, manager, monkeypatch, refusals):
        """Another run commits the same visits between this one's DELETE and INSERT."""
        real = RawVisitCache.objects.bulk_create
        left = [refusals]

        def beaten(rows, **kwargs):
            if left[0]:
                left[0] -= 1
                raise IntegrityError("duplicate key")
            return real(rows, **kwargs)

        manager.store_raw_visits([{"id": 1, "username": "peer"}, {"id": 2, "username": "peer"}], visit_count=2)
        monkeypatch.setattr(RawVisitCache.objects, "bulk_create", beaten)
        mine = [{"id": 1, "username": "mine"}, {"id": 2, "username": "mine"}]
        if refusals == 1:
            manager.store_raw_visits(mine, visit_count=2)
        else:
            with pytest.raises(CacheConcurrencyError):
                manager.store_raw_visits(mine, visit_count=2)
        names = list(RawVisitCache.objects.filter(opportunity_id=42).values_list("username", flat=True))
        assert names == ["mine" if refusals == 1 else "peer"] * 2

    def test_source_duplicate_ids_name_the_ids_and_say_retry_will_not_help(self, manager):
        """A source that repeats ids is not a race: a retry re-reads the same source.

        The old shared message said "Retry should succeed" and named no id, which is
        false for a deterministic source such as a synthetic opportunity's
        user_visits.json fixture -- it fails identically on every retry.
        """
        visits = [
            {"id": 7, "username": "alice"},
            {"id": 8, "username": "bob"},
            {"id": 7, "username": "alice"},
            {"id": 9, "username": "carol"},
            {"id": 9, "username": "carol"},
        ]
        with pytest.raises(DuplicateSourceVisitsError) as excinfo:
            manager.store_raw_visits(visit_dicts=visits, visit_count=5)
        err = excinfo.value
        assert isinstance(err, CacheConcurrencyError)  # existing handlers stay terminal
        assert err.duplicate_ids == ["7", "9"]
        assert err.opportunity_id == 42
        assert "7, 9" in str(err)
        assert "retry will fail" in str(err)
        assert "Retry should succeed" not in str(err)
        assert RawVisitCache.objects.filter(opportunity_id=42).count() == 0

    def test_source_duplicate_ids_in_a_streamed_batch_write_nothing(self, manager):
        """Detected before the insert, so no sentinel rows are left behind."""
        manager.store_raw_visits_start(visit_count=3)
        with pytest.raises(DuplicateSourceVisitsError):
            manager.store_raw_visits_batch(
                [{"id": 1, "username": "a"}, {"id": 2, "username": "b"}, {"id": 1, "username": "a"}]
            )
        assert RawVisitCache.objects.filter(opportunity_id=42).count() == 0

    def test_streaming_writers_with_different_sentinels_coexist(self, manager):
        """The streaming protocol uses unique negative sentinels per writer.

        Two writers can insert overlapping visit_ids as long as their
        visit_count sentinels differ (UNIQUE includes visit_count). After
        finalize, one wins and the other's rows are deleted.
        """
        # Same pipeline_id — both writers are racing within the same pipeline's slot.
        writer_a = _make_manager(pipeline_id=1001)
        writer_b = _make_manager(pipeline_id=1001)

        writer_a.store_raw_visits_start(visit_count=10)
        writer_b.store_raw_visits_start(visit_count=10)

        # Different sentinels by construction (random.randint)
        assert writer_a._pending_visit_count != writer_b._pending_visit_count

        writer_a.store_raw_visits_batch([{"id": 1, "username": "alice"}])
        writer_b.store_raw_visits_batch([{"id": 1, "username": "alice"}])  # same visit_id, different sentinel

        # Both rows coexist (different sentinels = different unique keys)
        assert RawVisitCache.objects.filter(opportunity_id=42).count() == 2

        # Writer A finalizes -> wipes everything except its own rows
        writer_a.store_raw_visits_finalize(actual_count=1)
        assert RawVisitCache.objects.filter(opportunity_id=42, visit_count=1).count() == 1

    def test_different_pipelines_dont_clobber_each_other(self):
        """Two pipelines on DIFFERENT sources for the same opp keep separate raw caches (#116).

        This is the core regression that produced empty per-mother metrics
        on V2: each pipeline used to wholesale DELETE+INSERT for the opp,
        so the last pipeline to run was the only one with raw rows visible.
        (Two pipelines on the SAME user_visits export share a slot on purpose,
        #1921 -- see test_shared_visits_slot.py.)
        """
        from connect_labs.labs.analysis.config import USER_VISITS_RAW_SLOT, DataSourceConfig

        visits_pipeline = _make_manager(pipeline_id=2718)
        regs_pipeline = _make_manager(
            pipeline_id=2719,
            data_source=DataSourceConfig(type="cchq_forms", form_name="Register Mother", app_id="app"),
        )

        visits_pipeline.store_raw_visits(
            visit_dicts=[{"id": "v1", "username": "alice"}, {"id": "v2", "username": "bob"}],
            visit_count=2,
        )
        # Registrations writes after — must NOT delete the visits pipeline's rows.
        regs_pipeline.store_raw_visits(
            visit_dicts=[{"id": "m1", "username": "alice"}],
            visit_count=1,
        )

        # Each pipeline reads only its own slot
        assert RawVisitCache.objects.filter(opportunity_id=42, pipeline_id=USER_VISITS_RAW_SLOT).count() == 2
        assert RawVisitCache.objects.filter(opportunity_id=42, pipeline_id=2719).count() == 1
        # Total across pipelines
        assert RawVisitCache.objects.filter(opportunity_id=42).count() == 3

        # Same visit_id can exist in both pipelines without conflict
        # (separate slots, separate unique keys)
        regs_pipeline2 = _make_manager(
            pipeline_id=2719,
            data_source=DataSourceConfig(type="cchq_forms", form_name="Register Mother", app_id="app"),
        )
        regs_pipeline2.store_raw_visits(
            visit_dicts=[{"id": "v1", "username": "alice"}],  # same visit_id as visits pipeline
            visit_count=1,
        )
        assert RawVisitCache.objects.filter(opportunity_id=42, visit_id="v1").count() == 2


@pytest.mark.django_db
class TestComputedVisitCacheConcurrency:
    """ComputedVisitCache: UNIQUE(opportunity_id, config_hash, visit_id)."""

    def test_single_write_succeeds(self, manager):
        manager.store_computed_visits(
            visits_data=[
                {"visit_id": "v1", "username": "alice", "computed_fields": {}},
                {"visit_id": "v2", "username": "bob", "computed_fields": {}},
            ],
            visit_count=2,
        )
        assert ComputedVisitCache.objects.filter(opportunity_id=42).count() == 2

    def test_in_batch_dup_raises_concurrency_error(self, manager):
        with pytest.raises(CacheConcurrencyError) as excinfo:
            manager.store_computed_visits(
                visits_data=[
                    {"visit_id": "v1", "username": "alice", "computed_fields": {}},
                    {"visit_id": "v1", "username": "alice", "computed_fields": {}},
                ],
                visit_count=2,
            )
        assert excinfo.value.table == "labs_computed_visit_cache"

    def test_second_write_overwrites_first(self, manager):
        """Sequential (non-overlapping) writes still work via delete-then-insert."""
        manager.store_computed_visits(
            visits_data=[{"visit_id": "v1", "username": "alice", "computed_fields": {"x": 1}}],
            visit_count=1,
        )
        manager.store_computed_visits(
            visits_data=[
                {"visit_id": "v1", "username": "alice", "computed_fields": {"x": 2}},
                {"visit_id": "v2", "username": "bob", "computed_fields": {"x": 3}},
            ],
            visit_count=2,
        )
        rows = ComputedVisitCache.objects.filter(opportunity_id=42).order_by("visit_id")
        assert rows.count() == 2
        # Confirm second write replaced the first
        assert rows[0].computed_fields == {"x": 2}


@pytest.mark.django_db
class TestComputedFLWCacheConcurrency:
    def test_single_write_succeeds(self, manager):
        manager.store_flw_results(
            flw_data=[{"username": "alice"}, {"username": "bob"}],
            visit_count=10,
        )
        assert ComputedFLWCache.objects.filter(opportunity_id=42).count() == 2

    def test_in_batch_dup_raises_concurrency_error(self, manager):
        with pytest.raises(CacheConcurrencyError) as excinfo:
            manager.store_flw_results(
                flw_data=[{"username": "alice"}, {"username": "alice"}],
                visit_count=10,
            )
        assert excinfo.value.table == "labs_computed_flw_cache"


@pytest.mark.django_db
class TestComputedEntityCacheConcurrency:
    def test_single_write_succeeds(self, manager):
        manager.store_entity_results(
            entity_data=[
                {"entity_id": "e1", "username": "alice"},
                {"entity_id": "e2", "username": "bob"},
            ],
            visit_count=10,
        )
        assert ComputedEntityCache.objects.filter(opportunity_id=42).count() == 2

    def test_in_batch_dup_raises_concurrency_error(self, manager):
        with pytest.raises(CacheConcurrencyError) as excinfo:
            manager.store_entity_results(
                entity_data=[
                    {"entity_id": "e1", "username": "alice"},
                    {"entity_id": "e1", "username": "alice"},
                ],
                visit_count=10,
            )
        assert excinfo.value.table == "labs_computed_entity_cache"
