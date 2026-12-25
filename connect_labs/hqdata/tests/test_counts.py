from datetime import timedelta
from unittest import mock

import pytest
from canopy_sdk.testing.built_once import built_once
from django.utils import timezone

from connect_labs.hqdata.counts import refresh_counts
from connect_labs.hqdata.models import HQCase, HQForm, HQProject, HQSource
from connect_labs.hqdata.sync import sync_project
from connect_labs.hqdata.tests.test_sync import FakeBackend, form

pytestmark = pytest.mark.django_db


@built_once
def project(db):
    project = HQProject.objects.create(domain="demo")
    HQSource.objects.create(project=project, kind="forms")
    return project


def test_a_sync_keeps_the_count_and_rows_commcare_deleted_are_left_out(project):
    HQForm.objects.create(project_id=project.pk, form_id="gone", deleted_at=timezone.now())
    HQCase.objects.create(project_id=project.pk, case_id="c")
    sync_project(project, FakeBackend([form("f1"), form("f2")]))
    project.refresh_from_db()
    assert (project.form_count, project.case_count) == (2, 1) and project.counted_at


def test_a_big_project_is_not_counted_after_every_sync(project):
    recent, old = timezone.now() - timedelta(hours=1), timezone.now() - timedelta(hours=7)
    HQProject.objects.filter(pk=project.pk).update(form_count=5_000_000, case_count=0, counted_at=recent)
    refresh_counts(project.pk, only_if_due=True)
    project.refresh_from_db()
    assert project.form_count == 5_000_000
    HQProject.objects.filter(pk=project.pk).update(counted_at=old)
    refresh_counts(project.pk, only_if_due=True)
    project.refresh_from_db()
    assert project.form_count == 0


def test_a_count_that_fails_does_not_fail_the_sync(project):
    with mock.patch("connect_labs.hqdata.stores.Store.cases", side_effect=RuntimeError):
        sync_project(project, FakeBackend([form("f1")]))
    project.refresh_from_db()
    assert project.status == "active" and project.last_synced_at and project.counted_at is None


def test_a_finished_first_read_is_counted_even_right_after_a_big_count(project):
    now = timezone.now()
    HQProject.objects.filter(pk=project.pk).update(form_count=800_000, case_count=0, counted_at=now)
    sync_project(project, FakeBackend([form("f1")]))
    project.refresh_from_db()
    assert project.form_count == 1


def test_a_count_older_than_the_last_sync_is_asked_for_again(project):
    from connect_labs.hqdata.counts import count_in_background

    now = timezone.now()
    with mock.patch("connect_labs.hqdata.tasks.count_project_rows.delay") as count:
        project.counted_at, project.last_synced_at = now - timedelta(hours=7), now - timedelta(hours=8)
        count_in_background(project)
        assert not count.called  # nothing was synced since
        project.last_synced_at = now
        count_in_background(project)
        count_in_background(project)
    assert count.call_count == 1
