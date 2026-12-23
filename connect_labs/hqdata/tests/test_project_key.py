"""A project's syncs read CommCare with that project's own API key, and never with anybody's sign-in."""

from datetime import timedelta
from unittest import mock

import httpx
import pytest
from django.utils import timezone

from connect_labs.hqdata.backends.base import BackendUnavailable
from connect_labs.hqdata.backends.hq_api import HQApiBackend
from connect_labs.hqdata.jobs import queue_sync
from connect_labs.hqdata.keys import remove_key
from connect_labs.hqdata.models import HQProject, HQProjectKey, HQProjectMember, HQSource
from connect_labs.hqdata.projects import Refused, set_storage
from connect_labs.hqdata.sync import sync_project
from connect_labs.hqdata.tests.conftest import add_key, make_hq_user
from connect_labs.hqdata.tests.test_web_views import add_project, post
from connect_labs.labs.integrations.commcare.api_client import CCHQAuthError
from connect_labs.users.tests.factories import UserFactory

pytestmark = pytest.mark.django_db
KEY = "0123456789" * 4  # the shape of a CommCare key


def answering(*statuses):
    """CommCare answering the key check's reads (forms, then cases) with these statuses."""
    replies = [httpx.Response(s, json={}) for s in statuses]
    return mock.patch("connect_labs.hqdata.keys.httpx.get", side_effect=replies)


def test_an_admin_saves_a_key_once_commcare_has_let_it_read_forms_and_cases_in_that_project(client):
    user = make_hq_user(client)
    project = add_project(user, key=False)
    with answering(200, 200) as get:
        post(client, project, "save_key", hq_username="svc@example.org", api_key=f" {KEY}\n")
    urls = [c.args[0] for c in get.call_args_list]
    assert urls == [
        "https://www.commcarehq.org/a/demo/api/form/v1/",
        "https://www.commcarehq.org/a/demo/api/case/v2/",
    ]
    assert {c.kwargs["headers"]["Authorization"] for c in get.call_args_list} == {f"ApiKey svc@example.org:{KEY}"}
    key = HQProjectKey.objects.get(project=project)
    assert (key.hq_username, key.api_key, key.added_by) == ("svc@example.org", KEY, user)


def test_the_key_is_encrypted_in_the_database_and_never_on_the_page(client, encryption_key):
    from django.db import connection

    user = make_hq_user(client)
    project = add_project(user, key=False)
    with answering(200, 200):
        post(client, project, "save_key", hq_username="svc@example.org", api_key=KEY)
    with connection.cursor() as cursor:
        cursor.execute("SELECT api_key FROM hqdata_hqprojectkey")
        assert KEY not in cursor.fetchone()[0]
    body = client.get(f"/commcare/projects/{project.pk}/").content.decode()
    assert "svc@example.org" in body and KEY not in body
    assert KEY not in repr(HQProjectKey.objects.get(project=project))


@pytest.mark.parametrize(
    "statuses,said",
    [((401,), "did not accept"), ((403,), "Edit Data and Access APIs"), ((200, 403), "cases"), ((500,), "HTTP 500")],
)
def test_a_key_commcare_refuses_is_not_saved_and_the_old_one_stays(client, statuses, said):
    user = make_hq_user(client)
    project = add_project(user)
    before = HQProjectKey.objects.get(project=project).api_key
    with answering(*statuses):
        post(client, project, "save_key", hq_username="svc@example.org", api_key=KEY)
    assert HQProjectKey.objects.get(project=project).api_key == before
    body = client.get(f"/commcare/projects/{project.pk}/").content.decode()
    assert said in body and KEY not in body


@pytest.mark.parametrize(
    "username,key",
    [("", KEY), ("a:b", KEY), ("a\u200b@b.org", KEY), ("a@b.org", "short"), ("a@b.org", f"{KEY}\r\nX: 1")],
)
def test_something_that_is_not_a_key_never_reaches_commcare(client, username, key):
    user = make_hq_user(client)
    project = add_project(user, key=False)
    with mock.patch("connect_labs.hqdata.keys.httpx.get") as get:
        post(client, project, "save_key", hq_username=username, api_key=key)
    assert not get.called and not HQProjectKey.objects.exists()


def test_a_key_i_added_can_be_used_for_another_project_and_stays_separate(client):
    user = make_hq_user(client, domains=("demo", "second"))
    first, second = add_project(user), add_project(user, "second", key=False)
    with answering(200, 200) as get:
        post(client, second, "save_key", same_as=str(first.pk))
    assert "/a/second/" in get.call_args_list[0].args[0]  # checked against THIS project
    assert HQProjectKey.objects.get(project=second).api_key == HQProjectKey.objects.get(project=first).api_key
    post(client, first, "remove_key")
    assert HQProjectKey.objects.filter(project=second).exists() and not HQProjectKey.objects.filter(project=first)


def test_a_key_someone_else_added_cannot_be_used_even_by_naming_its_project(client):
    user = make_hq_user(client)
    mine, theirs = add_project(user, key=False), add_project(UserFactory(), "theirs")
    for same_as in (str(theirs.pk), "nonsense"):
        with mock.patch("connect_labs.hqdata.keys.httpx.get") as get:
            post(client, mine, "save_key", same_as=same_as)
        assert not get.called
    assert not HQProjectKey.objects.filter(project=mine).exists()


def test_only_an_admin_can_add_or_remove_a_key(client):
    project = add_project(UserFactory())
    member = make_hq_user(client)
    HQProjectMember.objects.create(project=project, user=member, role="member")
    with mock.patch("connect_labs.hqdata.keys.httpx.get") as get:
        post(client, project, "save_key", hq_username="svc@example.org", api_key=KEY)
        post(client, project, "remove_key")
    assert not get.called and HQProjectKey.objects.get(project=project).hq_username != "svc@example.org"


def test_removing_the_key_stops_the_schedule(client):
    user = make_hq_user(client)
    project = add_project(user, storage_mode="persistent")
    post(client, project, "remove_key")
    project.refresh_from_db()
    assert not project.is_persistent and not HQProjectKey.objects.filter(project=project).exists()


def test_a_replacement_key_clears_a_refusal(client):
    user = make_hq_user(client)
    project = add_project(user, status="needs_reauth", last_error="refused")
    with answering(200, 200):
        post(client, project, "save_key", hq_username="svc@example.org", api_key=KEY)
    project.refresh_from_db()
    assert project.status == "active" and project.last_error == ""


# -- the sync ---------------------------------------------------------------


def test_a_sync_sends_the_projects_key_and_never_asks_for_a_sign_in(client):
    user = make_hq_user(client)  # signed in, with a live CommCare token
    project = add_project(user)
    with (
        mock.patch(
            "connect_labs.labs.integrations.commcare.cchq_tokens.get_valid_cchq_access_token",
            side_effect=AssertionError("a sync used somebody's sign-in"),
        ),
        mock.patch(
            "connect_labs.labs.integrations.commcare.api_client.httpx.get",
            side_effect=lambda url, **kw: httpx.Response(
                200, json={"objects": [], "cases": []}, request=httpx.Request("GET", url)
            ),
        ) as get,
    ):
        sync_project(project)
    key = HQProjectKey.objects.get(project=project)
    assert get.call_count == 2
    assert {c.kwargs["headers"]["Authorization"] for c in get.call_args_list} == {
        f"ApiKey {key.hq_username}:{key.api_key}"
    }


def test_without_a_key_nothing_syncs_even_for_a_signed_in_owner(client):
    user = make_hq_user(client)
    project = add_project(user, key=False)
    with pytest.raises(BackendUnavailable, match="no CommCare API key"):
        HQApiBackend.for_project(project)
    with pytest.raises(Refused, match="API key"):
        queue_sync(project, user=user)
    with pytest.raises(Refused, match="API key"):
        set_storage(project, user, "persistent")
    project.refresh_from_db()
    assert project.storage_mode == "live"


def test_a_refused_key_stops_the_schedule_and_says_which_thing_to_fix():
    project = HQProject.objects.create(domain="demo", storage_mode="persistent")
    HQSource.objects.create(project=project, kind="forms")
    add_key(project)
    with mock.patch(
        "connect_labs.labs.integrations.commcare.api_client.httpx.get",
        side_effect=lambda url, **kw: httpx.Response(401, request=httpx.Request("GET", url)),
    ) as get:
        sync_project(project)
    project.refresh_from_db()
    assert get.call_count == 1  # there is nothing to refresh and try again
    assert project.status == "needs_reauth" and "API key (HTTP 401)" in project.last_error
    assert "authorize" not in project.last_error.lower() and not project.sync_due()


def test_a_key_replaced_during_a_sync_is_not_blamed_for_the_old_ones_refusal():
    project = add_project(UserFactory())

    class OldKeyRefused:
        def __getattr__(self, name):
            def call(*a, **k):
                HQProjectKey.objects.filter(project=project).update(added_at=timezone.now() + timedelta(seconds=5))
                raise CCHQAuthError("401")

            return call

    sync_project(project, OldKeyRefused())
    project.refresh_from_db()
    assert project.status == "active"


def test_removing_the_key_stops_a_running_sync():
    project = add_project(UserFactory())
    with mock.patch("connect_labs.hqdata.keys.cancel_syncs") as cancel:
        remove_key(project, None)
    cancel.assert_called_once_with(project.pk)


def test_a_schedule_with_no_key_is_told_why_it_stopped():
    from importlib import import_module

    from django.apps import apps

    without = add_project(UserFactory(), "without", key=False, storage_mode="persistent")
    live = add_project(UserFactory(), "live", key=False)
    import_module("connect_labs.hqdata.migrations.0019_schedules_wait_for_a_key").wait_for_a_key(apps, None)
    without.refresh_from_db(), live.refresh_from_db()
    assert without.status == "needs_reauth" and "API key" in without.last_error
    assert live.status == "active"
