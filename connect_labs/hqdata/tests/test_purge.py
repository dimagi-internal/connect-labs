"""Stopping a project's sync and deleting what labs stores for it, while keeping the project."""

import uuid
from datetime import timedelta
from unittest import mock

import pytest
from canopy_sdk.testing.built_once import built_once
from django.utils import timezone

from connect_labs.hqdata import purge
from connect_labs.hqdata.models import (
    HQCase,
    HQForm,
    HQProject,
    HQProjectKey,
    HQProjectMember,
    HQSource,
    HQSyncRun,
)
from connect_labs.hqdata.projects import Refused
from connect_labs.hqdata.scope import hq_scope_id
from connect_labs.hqdata.sync import sync_project, sync_source
from connect_labs.hqdata.tasks import sync_due_projects
from connect_labs.hqdata.tests.conftest import make_hq_user, make_pipeline
from connect_labs.hqdata.tests.test_sync import FakeBackend, form
from connect_labs.hqdata.tests.test_web_views import add_project, post
from connect_labs.labs.synthetic.models import LabsLocalRecord
from connect_labs.mcp.models import MCPJob
from connect_labs.users.tests.factories import UserFactory

pytestmark = pytest.mark.django_db


@built_once
def project(db):
    project = add_project(UserFactory(), storage_mode="persistent", last_synced_at=timezone.now())
    HQForm.objects.bulk_create([HQForm(project_id=project.pk, form_id=f"f{i}") for i in range(7)])
    HQCase.objects.bulk_create([HQCase(project_id=project.pk, case_id=f"c{i}") for i in range(4)])
    HQSource.objects.filter(project=project).update(watermark=timezone.now(), backfill_complete=True)
    return project


@pytest.fixture(autouse=True)
def later():
    """The second sweep, queued for when every running report must have ended."""
    with mock.patch("connect_labs.hqdata.tasks.drop_computed_results.apply_async") as queued:
        yield queued


@pytest.fixture
def tasks():
    """The queue: records which projects a deletion was queued for."""
    with mock.patch("connect_labs.hqdata.tasks.count_project_rows.delay"):
        with mock.patch("connect_labs.hqdata.tasks.purge_project_data.delay") as delay:
            yield delay


def stored(project):
    return HQForm.objects.filter(project_id=project.pk).count(), HQCase.objects.filter(project_id=project.pk).count()


def test_it_stops_the_sync_and_deletes_the_data_and_keeps_the_project(project, tasks):
    other = add_project(UserFactory(), "other")
    HQForm.objects.create(project_id=other.pk, form_id="theirs")
    make_pipeline(project)
    purge.start(project, None)
    assert not project.is_persistent and project.is_purging and not project.sync_due()
    assert purge.run(project.pk) is True
    project.refresh_from_db()
    assert stored(project) == (0, 0) and stored(other) == (1, 0)
    assert not project.is_purging and project.status == "active" and project.last_synced_at is None
    assert (project.form_count, project.case_count, project.purge_removed) == (0, 0, 11)
    # A later sync starts from nothing.
    assert set(project.sources.values_list("watermark", "backfill_complete")) == {(None, False)}
    # What people set up stays.
    assert HQProjectKey.objects.filter(project=project).exists() and project.members.count() == 1
    assert LabsLocalRecord.objects.filter(opportunity_id=hq_scope_id(project.pk)).exists()


def test_it_deletes_what_was_worked_out_from_the_data_too(project, tasks):
    scope = hq_scope_id(project.pk)
    from connect_labs.labs.analysis.backends.sql.models import RawVisitCache

    RawVisitCache.objects.create(
        opportunity_id=scope, visit_count=1, expires_at=timezone.now() + timedelta(days=1), visit_id=1, username="w"
    )
    purge.start(project, None)
    with mock.patch.object(purge, "cache") as cache:
        purge.run(project.pk)
    cache.delete_pattern.assert_called_once_with(f"hqcomputed:{project.pk}:*")
    assert not RawVisitCache.objects.filter(opportunity_id=scope).exists()


@pytest.mark.parametrize("also", [True, False])
def test_saved_runs_hold_copies_so_they_go_when_asked_and_only_then(project, tasks, also):
    scope = hq_scope_id(project.pk)
    for kind in ("workflow_run", "workflow_definition"):
        LabsLocalRecord.objects.create(experiment="workflow", type=kind, opportunity_id=scope)
    purge.start(project, None, saved_runs=also)
    purge.run(project.pk)
    kinds = set(LabsLocalRecord.objects.filter(opportunity_id=scope).values_list("type", flat=True))
    assert kinds == ({"workflow_definition"} if also else {"workflow_definition", "workflow_run"})


def test_a_large_project_is_deleted_in_stretches(project, tasks):
    purge.start(project, None)
    with mock.patch("connect_labs.hqdata.stores.Store.purge_some.__defaults__", (3,)):
        assert purge.run(project.pk, budget_seconds=0) is False
        assert sum(stored(project)) == 8
        project.refresh_from_db()
        assert project.is_purging and project.purge_removed == 3
        assert purge.run(project.pk) is True
    assert stored(project) == (0, 0)


def test_a_sync_that_was_running_cannot_put_the_data_back(project, tasks):
    """The deletion is asked for, and finishes, while a sync waits for CommCare's next page."""

    class Slow(FakeBackend):
        def iter_records(self, source, since):
            yield form("late-1")
            purge.start(project, None)
            purge.run(project.pk)
            yield form("late-2")

    source = project.sources.get(kind="forms")
    with mock.patch("connect_labs.hqdata.sync.BATCH_SIZE", 1):
        results = sync_project(project, Slow([]))
    assert isinstance(results[source.pk], purge.DataDeleted) and len(results) == 1
    project.refresh_from_db()
    source.refresh_from_db()
    assert stored(project) == (0, 0)
    assert source.watermark is None and not source.backfill_complete and source.running_since is None
    assert project.last_synced_at is None and project.status == "active" and project.last_error == ""
    assert "deleted" in HQSyncRun.objects.get(source=source).error


def test_a_checkpoint_from_before_the_deletion_is_refused(project, tasks):
    source, generation = project.sources.first(), project.data_generation
    purge.start(project, None)
    purge.run(project.pk)
    with pytest.raises(purge.DataDeleted):
        purge.checkpoint(source, generation, watermark=timezone.now())
    source.refresh_from_db()
    assert source.watermark is None


def test_nothing_syncs_while_it_is_being_deleted_and_it_can_after(project, tasks):
    purge.start(project, None)
    assert isinstance(sync_project(project, FakeBackend([form("x")]))[None], purge.DataDeleted)
    with pytest.raises(purge.DataDeleted):
        sync_source(project.sources.get(kind="forms"), FakeBackend([form("x")]))
    from connect_labs.hqdata.jobs import queue_sync

    with pytest.raises(Refused, match="being deleted"):
        queue_sync(project)
    purge.run(project.pk)
    sync_project(project, FakeBackend([form("x")]))
    assert stored(project)[0] == 1


def test_queued_sync_jobs_are_cancelled(project, tasks, django_capture_on_commit_callbacks):
    def job(project_id):
        return MCPJob.objects.create(
            id=uuid.uuid4(),
            user=project.sync_owner,
            tool_name="commcare_project_sync",
            arguments={"project_id": project_id, "mode": None},
            state=MCPJob.QUEUED,
        )

    mine, other = job(project.pk), job(project.pk + 1)
    with django_capture_on_commit_callbacks(execute=True):
        purge.start(project, None)
    mine.refresh_from_db()
    other.refresh_from_db()
    assert mine.state == MCPJob.CANCELLED and other.state == MCPJob.QUEUED
    tasks.assert_called_once_with(project.pk)


def test_a_deletion_that_lost_its_worker_is_picked_up_by_the_schedule(project, tasks):
    purge.start(project, None)
    sync_due_projects()
    assert not tasks.called  # just asked for
    long_ago = timezone.now() - timedelta(hours=1)
    HQProject.objects.filter(pk=project.pk).update(purge_started_at=long_ago, purge_heartbeat_at=long_ago)
    sync_due_projects()
    tasks.assert_called_once_with(project.pk)


def test_two_workers_do_not_both_delete_and_a_late_one_leaves_new_data_alone(project, tasks):
    purge.start(project, None)
    HQProject.objects.filter(pk=project.pk).update(purge_heartbeat_at=timezone.now())
    assert purge.run(project.pk) is True and sum(stored(project)) == 11  # someone else is on it
    HQProject.objects.filter(pk=project.pk).update(purge_heartbeat_at=None)
    # Finished by another worker, and synced again, between this one's claim and its first piece:
    with mock.patch.object(purge, "_still_asked_for", return_value=False):
        purge.run(project.pk)
    assert sum(stored(project)) == 11


def test_a_failure_part_way_is_not_reported_as_done(project, tasks):
    purge.start(project, None)
    with (
        mock.patch(
            "connect_labs.labs.analysis.backends.sql.cache.SQLCacheManager.delete_all_cache", side_effect=RuntimeError
        ),
        pytest.raises(RuntimeError),
    ):
        purge.run(project.pk)
    project.refresh_from_db()
    assert project.is_purging


def test_a_customers_database_that_cannot_be_reached_is_said_so(project, tasks):
    from connect_labs.hqdata.stores import StoreUnavailable

    purge.start(project, None)
    with mock.patch("connect_labs.hqdata.stores.store_for", side_effect=StoreUnavailable("no route")):
        purge.run(project.pk)
    project.refresh_from_db()
    assert (
        not project.is_purging and project.status == "error" and "could not reach your database" in project.last_error
    )
    assert project.counted_at is None


# -- the page ----------------------------------------------------------------


def test_the_page_asks_for_the_projects_name_and_only_from_an_admin(client, project, tasks):
    member = make_hq_user(client)
    HQProjectMember.objects.create(project=project, user=member, role="member")
    assert "delete the stored data" not in client.get(f"/commcare/projects/{project.pk}/").content.decode()
    post(client, project, "delete_data", confirm_domain="demo")
    HQProjectMember.objects.filter(user=member).update(role="admin")
    post(client, project, "delete_data", confirm_domain="wrong")
    project.refresh_from_db()
    assert not project.is_purging and project.is_persistent
    assert "delete the stored data" in client.get(f"/commcare/projects/{project.pk}/").content.decode()
    post(client, project, "delete_data", confirm_domain="Demo")
    project.refresh_from_db()
    assert project.is_purging and not project.is_persistent and not project.purge_saved_runs
    body = client.get(f"/commcare/projects/{project.pk}/").content.decode()
    assert "Deleting" in body and "Sync now" not in body


def test_opening_the_page_never_counts_the_rows(client, project):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    member = make_hq_user(client)
    HQProjectMember.objects.create(project=project, user=member, role="admin")
    with mock.patch("connect_labs.hqdata.tasks.count_project_rows.delay") as count:
        with CaptureQueriesContext(connection) as queries:
            body = client.get(f"/commcare/projects/{project.pk}/").content.decode()
            client.get(f"/commcare/projects/{project.pk}/")
    assert not [q for q in queries if "labs_commcare_" in q["sql"]]
    assert "Not counted yet" in body and count.call_count == 1  # asked for once, not per load


def test_the_page_opens_when_the_task_queue_is_down(client, project):
    member = make_hq_user(client)
    HQProjectMember.objects.create(project=project, user=member, role="admin")
    with mock.patch("connect_labs.hqdata.tasks.count_project_rows.delay", side_effect=RuntimeError("no queue")):
        assert client.get(f"/commcare/projects/{project.pk}/").status_code == 200


def test_a_large_runs_separately_kept_data_goes_with_it(project, tasks):
    scope = hq_scope_id(project.pk)
    for kind in ("workflow_run", "workflow_run_snapshot", "workflow_definition"):
        LabsLocalRecord.objects.create(opportunity_id=scope, type=kind, experiment="workflow", data={})
    purge.start(project, None, saved_runs=True)
    assert purge.run(project.pk)
    kept = LabsLocalRecord.objects.filter(opportunity_id=scope).values_list("type", flat=True)
    assert list(kept) == ["workflow_definition"]


def test_asking_for_the_whole_project_to_go_while_the_data_deletion_ends_is_not_lost(project, tasks):
    purge.start(project, None)

    def meanwhile(project_id):
        purge.start(project, None, delete_project=True)

    with mock.patch.object(purge, "_delete_saved_runs", side_effect=meanwhile):
        assert purge.run(project.pk) is False
    assert HQProject.objects.get(pk=project.pk).is_purging
    assert purge.run(project.pk) is True
    assert not HQProject.objects.filter(pk=project.pk).exists()


def test_a_report_still_computing_does_not_bring_deleted_data_back(project, tasks):
    from django.core.cache import cache

    from connect_labs.hqdata import computed

    def compute(user, project_, params, report):
        purge.start(HQProject.objects.get(pk=project_.pk), None)
        purge.run(project_.pk)
        return {"rows": [{"a": 1}]}

    computed._load()
    with (
        mock.patch.dict(computed._REGISTRY, {"probe": (lambda p: p, compute)}),
        mock.patch.dict(computed._VERSIONS, {"probe": 1}),
    ):
        computed.fill(None, project, "probe", {}, "token")
        assert cache.get(computed.latest_key(project, "probe", {})) is None
        assert cache.get(computed.result_key(project, "probe", {})) is None


def test_results_are_swept_again_once_every_running_report_has_ended(project, tasks, later):
    purge.start(project, None)
    purge.run(project.pk)
    later.assert_called_once_with(args=[project.pk], countdown=purge.SWEEP_AFTER_SECONDS)
    with mock.patch.object(purge, "_drop_computed") as drop:
        purge.sweep(project.pk)
        purge.sweep(987654)  # the project itself was deleted
    assert drop.call_args_list == [mock.call(project.pk), mock.call(987654)]


def test_a_project_being_deleted_cannot_be_added_again_until_it_is_gone(client, project, tasks):
    from connect_labs.hqdata.projects import register_project

    person = make_hq_user(client)
    purge.start(project, None, delete_project=True)
    with mock.patch("connect_labs.hqdata.projects.sync_identity"), pytest.raises(Refused, match="being deleted"):
        register_project(person, "demo", "token")
    assert not HQProjectMember.objects.filter(project=project, user=person).exists()
