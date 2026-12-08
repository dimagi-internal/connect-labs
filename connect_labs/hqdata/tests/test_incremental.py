"""A pipeline over a CommCare project is kept up to date in place: each stage carries only what changed.

These run with real transactions (``transaction=True``): a stored row's change number is the id of the
transaction that wrote it, so a test that wrote everything in one transaction could not tell a later
write from an earlier one. Every row and name here is invented.
"""

import json
from datetime import datetime, timezone
from unittest import mock

import pytest
from django.db import connection

from connect_labs.hqdata.models import HQCase, HQForm
from connect_labs.hqdata.pipelines import run_pipeline
from connect_labs.hqdata.stores import LabsStore
from connect_labs.hqdata.tests.conftest import make_pipeline
from connect_labs.hqdata.tests.test_pipelines import by_username, hq_form
from connect_labs.labs.analysis.backends.sql import incremental
from connect_labs.labs.analysis.backends.sql.models import RawSlotState, RawVisitCache, StageState

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def alice(transactional_db):
    from connect_labs.users.tests.factories import UserFactory

    return UserFactory()


@pytest.fixture
def project(alice):
    from connect_labs.hqdata.access import create_project

    return create_project(alice, "demo", hq_host="www.commcarehq.org", can_read_domain=lambda: True)


def per_worker(project, alice):
    return make_pipeline(
        project,
        created_by=alice,
        schema={
            "grouping_key": "username",
            "terminal_stage": "aggregated",
            "fields": [
                {"name": "forms", "path": "form.meta.username", "aggregation": "count"},
                {"name": "weight_total", "path": "form.weight", "transform": "float", "aggregation": "sum"},
            ],
        },
    )


def per_visit(project, alice):
    return make_pipeline(
        project,
        created_by=alice,
        name="visits",
        schema={
            "grouping_key": "username",
            "terminal_stage": "visit_level",
            "fields": [{"name": "weight", "path": "form.weight", "transform": "float"}],
        },
    )


def per_weight(project, alice):
    return make_pipeline(
        project,
        created_by=alice,
        name="by weight",
        schema={
            "grouping_key": "username",
            "terminal_stage": "entity",
            "linking_field": "weight",
            "fields": [
                {"name": "weight", "path": "form.weight"},
                {"name": "forms", "path": "form.meta.username", "aggregation": "count"},
            ],
        },
    )


def sync_like(project, *rows):
    """Write rows the way a sync does: one batch, in its own transaction, under the project's write lock."""
    LabsStore().upsert_forms(list(rows))


def form_row(project, form_id, username, weight, **extra):
    return HQForm(
        project_id=project.pk,
        form_id=form_id,
        xmlns="http://x/1",
        app_id="app1",
        username=username,
        received_on=datetime(2026, 11, 1, 10, tzinfo=timezone.utc),
        form_json=hq_form(form_id, username, weight),
        **extra,
    )


@pytest.fixture
def stages():
    """What each run's stages did: ``[{"visits": {...}, "flw": {...}}, ...]``."""
    seen = []
    real = incremental.maintain_stages

    def spy(*args, **kwargs):
        seen.append(real(*args, **kwargs))
        return seen[-1]

    with mock.patch.object(incremental, "maintain_stages", side_effect=spy):
        yield seen


def test_new_forms_are_carried_to_just_the_workers_they_belong_to(alice, project, stages):
    sync_like(project, form_row(project, "f1", "ann", "3.5"), form_row(project, "f2", "bob", "2.0"))
    pipeline = per_worker(project, alice)
    assert by_username(run_pipeline(alice, project, pipeline))["ann"]["forms"] == 1
    sync_like(project, form_row(project, "f3", "ann", "4.5"))
    rows = by_username(run_pipeline(alice, project, pipeline))

    assert rows["ann"]["forms"] == 2 and rows["ann"]["weight_total"] == pytest.approx(8.0)
    assert rows["bob"]["forms"] == 1
    assert stages[0]["flw"]["mode"] == "rebuilt"
    assert stages[1]["flw"] == {"mode": "incremental", "groups": 1}  # ann only: bob's row was not recomputed
    assert stages[1]["visits"] == {"mode": "incremental", "rows": 1}


def test_nothing_changed_means_nothing_recomputed(alice, project, stages):
    sync_like(project, form_row(project, "f1", "ann", "3.5"))
    pipeline = per_worker(project, alice)
    first = run_pipeline(alice, project, pipeline)
    # A delta sync re-reads its overlap: the same form, written again with the same content.
    sync_like(project, form_row(project, "f1", "ann", "3.5"))
    second = run_pipeline(alice, project, pipeline)

    assert second["rows"] == first["rows"]
    assert stages[1] == {"visits": {"mode": "current"}, "flw": {"mode": "current"}}
    assert RawSlotState.objects.get().generation == 0  # an unchanged re-write is not a change


def test_an_archived_or_deleted_form_leaves_the_slot_and_the_totals(alice, project, stages):
    sync_like(
        project,
        form_row(project, "f1", "ann", "3.5"),
        form_row(project, "f2", "ann", "4.5"),
        form_row(project, "f3", "bob", "2.0"),
    )
    pipeline = per_worker(project, alice)
    run_pipeline(alice, project, pipeline)
    sync_like(project, form_row(project, "f2", "ann", "4.5", archived=True))
    sync_like(project, form_row(project, "f3", "bob", "2.0", deleted_at=datetime.now(timezone.utc)))
    rows = by_username(run_pipeline(alice, project, pipeline))

    assert set(rows) == {"ann"} and rows["ann"]["forms"] == 1
    assert set(RawVisitCache.objects.values_list("visit_id", flat=True)) == {"f1"}
    assert stages[1]["flw"]["mode"] == "rebuilt"  # a row left a group it was counted in
    assert stages[1]["visits"]["mode"] == "incremental"


def test_an_edited_form_moves_between_entities(alice, project, stages):
    sync_like(project, form_row(project, "f1", "ann", "3.5"), form_row(project, "f2", "bob", "3.5"))
    pipeline = per_weight(project, alice)
    before = {r["entity_id"]: r["forms"] for r in run_pipeline(alice, project, pipeline)["rows"]}
    sync_like(project, form_row(project, "f2", "bob", "9.0"))
    after = {r["entity_id"]: r["forms"] for r in run_pipeline(alice, project, pipeline)["rows"]}

    assert before == {"3.5": 2} and after == {"3.5": 1, "9.0": 1}


def test_new_forms_reach_an_entity_stage_by_their_keys(alice, project, stages):
    sync_like(project, form_row(project, "f1", "ann", "3.5"), form_row(project, "f2", "bob", "7.0"))
    pipeline = per_weight(project, alice)
    run_pipeline(alice, project, pipeline)
    sync_like(project, form_row(project, "f3", "cy", "3.5"))
    rows = {r["entity_id"]: r["forms"] for r in run_pipeline(alice, project, pipeline)["rows"]}

    assert rows == {"3.5": 2, "7.0": 1}
    assert stages[1]["entity"] == {"mode": "incremental", "groups": 1}


def test_a_visit_stage_built_a_chunk_at_a_time_matches_one_built_whole(alice, project, monkeypatch):
    sync_like(project, *[form_row(project, f"f{i}", f"w{i % 3}", str(i)) for i in range(7)])
    pipeline = per_visit(project, alice)
    whole = sorted(r["id"] for r in run_pipeline(alice, project, pipeline)["rows"])
    monkeypatch.setattr(incremental, "VISIT_CHUNK", 2)
    chunked = sorted(r["id"] for r in run_pipeline(alice, project, pipeline, force_refresh=True)["rows"])
    assert whole == chunked == [f"f{i}" for i in range(7)]


def test_a_stopped_build_resumes_where_it_stopped(alice, project, monkeypatch):
    from connect_labs.labs.analysis.backends.sql import query_builder

    sync_like(project, *[form_row(project, f"f{i}", "ann", str(i)) for i in range(6)])
    pipeline = per_visit(project, alice)
    monkeypatch.setattr(incremental, "VISIT_CHUNK", 2)
    real = query_builder.execute_visit_extraction
    calls = []

    def fails_third(*args, **kwargs):
        calls.append(kwargs.get("extra_where"))
        if len(calls) == 3:
            raise RuntimeError("worker killed")
        return real(*args, **kwargs)

    with mock.patch.object(query_builder, "execute_visit_extraction", side_effect=fails_third):
        with pytest.raises(Exception):
            run_pipeline(alice, project, pipeline)
    state = StageState.objects.get(stage="visits")
    assert state.cursor  # two chunks were kept

    calls.clear()
    with mock.patch.object(query_builder, "execute_visit_extraction", side_effect=real) as resumed:
        rows = run_pipeline(alice, project, pipeline)["rows"]
    assert len(rows) == 6 and resumed.call_count == 1  # only the last chunk was left


def _stop_on_call(n):
    """execute_visit_extraction that fails on its ``n``-th call (a worker killed part way through a build)."""
    from connect_labs.labs.analysis.backends.sql import query_builder

    real = query_builder.execute_visit_extraction
    calls = []

    def stops(*args, **kwargs):
        calls.append(1)
        if len(calls) == n:
            raise RuntimeError("worker killed")
        return real(*args, **kwargs)

    return mock.patch.object(query_builder, "execute_visit_extraction", side_effect=stops)


def _capture_configs(monkeypatch):
    from connect_labs.hqdata import pipelines as hq_pipelines

    seen = []
    real = hq_pipelines.config_for

    def capture(*args, **kwargs):
        seen.append(real(*args, **kwargs))
        return seen[-1]

    monkeypatch.setattr(hq_pipelines, "config_for", capture)
    return seen


def test_a_visit_stage_part_way_through_its_first_build_is_not_served_until_it_finishes(alice, project, monkeypatch):
    # MBW opp 765, 8 Dec 2026: a first build commits a chunk at a time, and the pipeline-query endpoint
    # (which reads the stage without the slot lock) answered "ready" with 20,000 then 140,000 of 198,472.
    from connect_labs.labs.analysis.backends.sql.cache import SQLCacheManager
    from connect_labs.labs.analysis.backends.sql.models import ComputedVisitCache
    from connect_labs.workflow.pipeline_query import cached_queryset

    sync_like(project, *[form_row(project, f"f{i}", "ann", str(i)) for i in range(6)])
    pipeline = per_visit(project, alice)
    monkeypatch.setattr(incremental, "VISIT_CHUNK", 2)
    configs = _capture_configs(monkeypatch)
    with _stop_on_call(3):
        with pytest.raises(Exception):
            run_pipeline(alice, project, pipeline)
    config, scope = configs[-1], project.scope_id
    manager = SQLCacheManager(scope, config)
    held = ComputedVisitCache.objects.filter(opportunity_id=scope, config_hash=manager.config_hash).count()
    assert held == 4, "two chunks of two were kept"
    assert incremental.visits_stage_unfinished(config, scope)
    assert manager.has_valid_computed_visit_cache(0) is False
    assert cached_queryset(config, scope) is None, "the endpoint warms instead of serving 4 of 6"

    assert len(run_pipeline(alice, project, pipeline)["rows"]) == 6
    assert not incremental.visits_stage_unfinished(config, scope)
    assert manager.has_valid_computed_visit_cache(0) is True
    assert cached_queryset(config, scope).count() == 6


def test_a_finished_visit_stage_is_still_served_while_a_later_catch_up_is_part_way(alice, project, monkeypatch):
    from connect_labs.labs.analysis.backends.sql.cache import SQLCacheManager
    from connect_labs.workflow.pipeline_query import cached_queryset

    sync_like(project, *[form_row(project, f"f{i}", "ann", str(i)) for i in range(4)])
    pipeline = per_visit(project, alice)
    monkeypatch.setattr(incremental, "VISIT_CHUNK", 2)
    configs = _capture_configs(monkeypatch)
    assert len(run_pipeline(alice, project, pipeline)["rows"]) == 4
    sync_like(project, *[form_row(project, f"g{i}", "ann", str(i)) for i in range(4)])
    with _stop_on_call(2):
        with pytest.raises(Exception):
            run_pipeline(alice, project, pipeline)
    config, scope = configs[-1], project.scope_id
    assert StageState.objects.get(stage="visits").cursor, "the catch-up stopped part way"
    assert not incremental.visits_stage_unfinished(config, scope)
    assert SQLCacheManager(scope, config).has_valid_computed_visit_cache(0) is True
    assert cached_queryset(config, scope).count() >= 4, "every row it had stays served"


def test_a_batch_committed_after_a_read_with_an_older_sync_stamp_is_not_skipped(alice, project):
    """A sync stamps every batch with the moment the RUN began, so ordering by that stamp would skip a
    batch that commits after a reader passed it. Change numbers follow commit order instead."""
    run_began = datetime(2026, 11, 20, 9, tzinfo=timezone.utc)
    sync_like(project, form_row(project, "f1", "ann", "1", synced_at=run_began))
    pipeline = per_worker(project, alice)
    run_pipeline(alice, project, pipeline)
    sync_like(project, form_row(project, "f2", "ann", "2", synced_at=run_began))  # the run's next batch
    assert by_username(run_pipeline(alice, project, pipeline))["ann"]["forms"] == 2


def test_rows_written_before_change_numbers_existed_are_read_first(alice, project):
    sync_like(project, form_row(project, "f1", "ann", "1"))
    HQForm.objects.update(change_seq=None)  # as the migration leaves every older row
    pipeline = per_worker(project, alice)
    assert by_username(run_pipeline(alice, project, pipeline))["ann"]["forms"] == 1
    sync_like(project, form_row(project, "f2", "ann", "2"))
    assert by_username(run_pipeline(alice, project, pipeline))["ann"]["forms"] == 2


def test_two_pipelines_over_the_same_forms_share_one_copy(alice, project):
    sync_like(project, form_row(project, "f1", "ann", "1"), form_row(project, "f2", "bob", "2"))
    run_pipeline(alice, project, per_worker(project, alice))
    run_pipeline(alice, project, per_visit(project, alice))
    assert RawVisitCache.objects.count() == 2 and RawSlotState.objects.count() == 1


def test_the_slot_holds_what_the_python_normalisers_would_have(alice, project):
    """The feed builds raw rows in SQL; they must equal what ``cchq_forms`` / ``cchq_cases`` produce."""
    from connect_labs.hqdata.pipeline_source import case_as_hq_dict
    from connect_labs.hqdata.scope import hq_scope_id
    from connect_labs.labs.analysis.backends.sql.cchq_cases_fetcher import normalize_cchq_case_to_visit_dict
    from connect_labs.labs.analysis.backends.sql.cchq_fetcher import normalize_cchq_form_to_visit_dict

    sync_like(project, form_row(project, "f1", "ann", "1"))
    LabsStore().upsert_cases(
        [
            HQCase(
                project_id=project.pk,
                case_id="c1",
                case_type="child",
                case_name="Baby A",
                owner_id="o1",
                closed=False,
                date_opened=datetime(2026, 10, 1, 8, 30, tzinfo=timezone.utc),
                last_modified=datetime(2026, 11, 2, 9, 15, 30, 123456, tzinfo=timezone.utc),
                properties={"dob": "2026-09-30"},
                indices={"parent": {"case_id": "m1"}},
            )
        ]
    )
    run_pipeline(alice, project, per_worker(project, alice))
    run_pipeline(
        alice,
        project,
        make_pipeline(
            project,
            created_by=alice,
            name="cases",
            store_kind="cases",
            schema={
                "grouping_key": "username",
                "terminal_stage": "visit_level",
                "fields": [{"name": "n", "path": "case.case_name"}],
            },
        ),
    )

    def expected(visit):
        return {
            "visit_id": str(visit["id"]),
            "username": visit["username"],
            "visit_date": visit["visit_date"],
            "entity_id": visit["entity_id"],
            "entity_name": visit["entity_name"],
            "form_json": visit["form_json"],
        }

    def stored(visit_id):
        row = RawVisitCache.objects.get(visit_id=visit_id)
        return {
            "visit_id": row.visit_id,
            "username": row.username,
            "visit_date": row.visit_date.isoformat(),
            "entity_id": row.entity_id,
            "entity_name": row.entity_name,
            "form_json": contents(row),
        }

    def contents(row):
        """What a query over the slot reads as ``form_json``; the slot itself holds none of it."""
        from connect_labs.hqdata.pipeline_feed import StoreFeed
        from connect_labs.labs.analysis.config import DataSourceConfig

        assert row.form_json == {} and len(row.content_hash) == 64
        kind = "forms" if row.visit_id == "f1" else "cases"
        feed = StoreFeed(DataSourceConfig(type="hq_store", project_id=project.pk, store_kind=kind))
        with connection.cursor() as cursor:
            cursor.execute(f"SELECT form_json FROM ({feed.rows_sql(row.pipeline_id)}) q")
            return json.loads(cursor.fetchone()[0])

    form = HQForm.objects.get(form_id="f1")
    assert stored("f1") == expected(normalize_cchq_form_to_visit_dict(form.form_json, 0))
    case = HQCase.objects.get(case_id="c1")
    assert stored("c1") == expected(
        normalize_cchq_case_to_visit_dict(case_as_hq_dict(case), hq_scope_id(project.pk), 0)
    )


def test_deleting_the_cache_forgets_the_progress_so_it_is_rebuilt(alice, project):
    from connect_labs.labs.analysis.backends.sql.cache import SQLCacheManager

    sync_like(project, form_row(project, "f1", "ann", "1"))
    pipeline = per_worker(project, alice)
    run_pipeline(alice, project, pipeline)
    SQLCacheManager.delete_all_cache(project.scope_id)
    assert not RawSlotState.objects.exists() and not StageState.objects.exists()
    assert by_username(run_pipeline(alice, project, pipeline))["ann"]["forms"] == 1


def test_a_whole_replacement_of_a_slot_by_another_writer_makes_its_stages_rebuild(alice, project):
    """Connect's visits are written whole; a slot that has a state hears about it (``cache.note_replaced``)."""
    from connect_labs.labs.analysis.backends.sql.cache import SQLCacheManager

    RawSlotState.objects.create(opportunity_id=10_001, slot_id=-1, generation=4)
    SQLCacheManager(10_001).store_raw_visits([{"id": 1, "username": "u", "form_json": {}}], 1)
    state = RawSlotState.objects.get()
    assert state.generation == 5 and state.changed_through is not None
    assert RawVisitCache.objects.get(opportunity_id=10_001).changed_at is not None
    # A slot nothing keeps up to date in place is not given a state.
    SQLCacheManager(10_002).store_raw_visits([{"id": 1, "username": "u", "form_json": {}}], 1)
    assert not RawSlotState.objects.filter(opportunity_id=10_002).exists()


def test_writes_to_a_project_take_turns(project):
    """The lock that keeps change numbers in commit order is held for the batch's transaction."""
    from django.db import transaction

    with transaction.atomic():
        LabsStore().write_lock(project.pk)
        with connection.cursor() as cursor:
            cursor.execute("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND objid = %s", [project.pk])
            assert cursor.fetchone()[0] == 1
    with connection.cursor() as cursor:
        cursor.execute("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND objid = %s", [project.pk])
        assert cursor.fetchone()[0] == 0


# -- contents come from the store, not from the slot's copy ------------------------------------------------


def per_case(project, alice):
    return make_pipeline(
        project,
        created_by=alice,
        name="cases",
        store_kind="cases",
        schema={
            "grouping_key": "username",
            "terminal_stage": "visit_level",
            "fields": [
                {"name": "n", "path": "case.case_name"},
                {"name": "dob", "path": "case.properties.dob"},
                {"name": "modified", "path": "case.last_modified"},
                {"name": "mother", "path": "case.indices.parent.case_id"},
            ],
        },
    )


def grouped(project, alice):
    return make_pipeline(
        project,
        created_by=alice,
        name="grouped",
        schema={
            "grouping_key": "username",
            "terminal_stage": "entity",
            "group_by": ["username", "weight"],
            "fields": [
                {"name": "weight", "path": "form.weight"},
                {"name": "forms", "path": "form.meta.username", "aggregation": "count"},
            ],
        },
    )


def a_case(project, case_id="c1", name="Baby A", **extra):
    return HQCase(
        project_id=project.pk,
        case_id=case_id,
        case_type="child",
        case_name=name,
        last_modified=datetime(2026, 11, 2, 9, 15, 30, 123456, tzinfo=timezone.utc),
        properties={"dob": "2026-09-30"},
        indices={"parent": {"case_id": "m1"}},
        **extra,
    )


@pytest.mark.parametrize("build", [per_worker, per_visit, per_weight, per_case, grouped])
def test_every_stage_reads_the_stored_contents_not_the_copy(alice, project, build):
    """Whatever the slot itself holds, each kind of pipeline gives the same answer."""
    sync_like(project, form_row(project, "f1", "ann", "3.5"), form_row(project, "f2", "bob", "2.0"))
    LabsStore().upsert_cases([a_case(project)])
    pipeline = build(project, alice)
    before = run_pipeline(alice, project, pipeline)
    assert before["rows"]
    RawVisitCache.objects.update(form_json={"form": {"weight": "999"}, "case": {"case_name": "wrong"}})
    StageState.objects.all().delete()
    assert run_pipeline(alice, project, pipeline)["rows"] == before["rows"]


def test_changed_entities_are_found_from_the_stored_contents(alice, project, stages):
    """The entity key is in the contents, so finding which entities a sync touched reads the store too."""
    sync_like(project, form_row(project, "f1", "ann", "1"))
    pipeline = per_weight(project, alice)
    run_pipeline(alice, project, pipeline)
    real = incremental.feed_for

    def feed_then_empty(config):
        feed = real(config)
        catch_up = feed.catch_up

        def wrapped(*args, **kwargs):
            read = catch_up(*args, **kwargs)
            RawVisitCache.objects.update(form_json={"form": {"weight": "999"}})
            return read

        feed.catch_up = wrapped
        return feed

    sync_like(project, form_row(project, "f2", "bob", "2"))
    with mock.patch.object(incremental, "feed_for", side_effect=feed_then_empty):
        rows = run_pipeline(alice, project, pipeline)["rows"]
    assert stages[-1]["entity"] == {"mode": "incremental", "groups": 1}
    assert {row["entity_id"] for row in rows} == {"1", "2"}


def test_two_projects_with_the_same_form_id_read_their_own_contents(alice, project):
    from connect_labs.hqdata.access import create_project

    other = create_project(alice, "other", hq_host="www.commcarehq.org", can_read_domain=lambda: True)
    sync_like(project, form_row(project, "f1", "ann", "1"))
    sync_like(other, form_row(other, "f1", "ann", "9"))
    weights = {p.pk: run_pipeline(alice, p, per_visit(p, alice))["rows"][0]["weight"] for p in (project, other)}
    assert weights == {project.pk: 1.0, other.pk: 9.0}


def hold_copies(project):
    """Make the slots look as they did before ``content_hash``: the contents themselves, and no fingerprint."""
    from connect_labs.hqdata.pipeline_feed import _KINDS

    with connection.cursor() as cursor:
        for kind in _KINDS.values():
            cursor.execute(
                f"UPDATE labs_raw_visit_cache r SET form_json = {kind['json']}, content_hash = NULL "
                f"FROM {kind['table']} s WHERE s.project_id = %(p)s AND s.{kind['id']} = r.visit_id",
                {"p": project.pk},
            )


def test_rows_from_before_fingerprints_are_changed_only_when_their_contents_are(alice, project, stages):
    sync_like(project, form_row(project, "f1", "ann", "1"), form_row(project, "f2", "bob", "2"))
    pipeline = per_visit(project, alice)
    run_pipeline(alice, project, pipeline)
    hold_copies(project)
    # A full re-read sends every form again; only f2 is different.
    sync_like(project, form_row(project, "f1", "ann", "1"), form_row(project, "f2", "bob", "5"))
    rows = run_pipeline(alice, project, pipeline)["rows"]
    assert stages[-1]["visits"]["rows"] == 1 and sorted(row["weight"] for row in rows) == [1.0, 5.0]
    assert RawVisitCache.objects.get(visit_id="f1").content_hash is None
    assert RawVisitCache.objects.get(visit_id="f2").form_json == {}


def test_a_re_sent_form_is_not_a_change(alice, project, stages):
    sync_like(project, form_row(project, "f1", "ann", "1"))
    pipeline = per_visit(project, alice)
    run_pipeline(alice, project, pipeline)
    sync_like(project, form_row(project, "f1", "ann", "1"))
    run_pipeline(alice, project, pipeline)
    assert stages[-1]["visits"] == {"mode": "current"}


def test_comparing_the_copies_with_the_store(alice, project):
    from connect_labs.hqdata.pipeline_feed import compare_copies

    sync_like(project, *[form_row(project, f"f{i}", "ann", str(i)) for i in range(5)])
    LabsStore().upsert_cases([a_case(project)])
    run_pipeline(alice, project, per_worker(project, alice))
    run_pipeline(alice, project, per_case(project, alice))
    hold_copies(project)
    case_slot = RawVisitCache.objects.get(visit_id="c1").pipeline_id
    form_slot = RawVisitCache.objects.get(visit_id="f0").pipeline_id

    def compare(slot, **kwargs):
        with connection.cursor() as cursor:
            return compare_copies(cursor, project.scope_id, slot, **kwargs)

    assert compare(case_slot)["equal"] == 1
    RawVisitCache.objects.filter(visit_id="f1").update(form_json={"tampered": True})
    RawVisitCache.objects.filter(visit_id="f2").update(form_json={})
    HQForm.objects.filter(form_id="f3").delete()
    sync_like(project, form_row(project, "f4", "ann", "44"))
    result = compare(form_slot)
    assert result == {
        "rows": 5,
        "without_copy": 1,
        "equal": 1,
        "differ": 1,
        "awaiting_catch_up": 1,
        "not_in_store": 1,
        "next_after": None,
    }
    first = compare(form_slot, limit=2)
    assert first["rows"] == 2 and compare(form_slot, after=first["next_after"])["rows"] == 3
