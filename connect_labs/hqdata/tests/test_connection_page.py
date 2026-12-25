"""Disconnecting CommCare: the sign-in labs holds is revoked at CommCare and deleted here."""

import time
from datetime import timedelta
from unittest import mock

import httpx
import pytest
from canopy_sdk.testing.built_once import built_once
from django.contrib.auth import SESSION_KEY
from django.utils import timezone

from connect_labs.hqdata.models import HQProjectKey
from connect_labs.hqdata.tests.conftest import make_hq_user
from connect_labs.hqdata.tests.test_web_views import add_project
from connect_labs.labs.models import UserCCHQToken, WorkflowSchedule
from connect_labs.users.tests.factories import UserFactory

pytestmark = pytest.mark.django_db
POST = "connect_labs.labs.integrations.commcare.cchq_tokens.httpx.post"


@built_once
def person(client):
    """Someone with a Connect login who connected CommCare."""
    user = UserFactory()
    UserCCHQToken.objects.create(
        user=user, access_token="row-a", refresh_token="row-r", expires_at=timezone.now() + timedelta(hours=1)
    )
    client.force_login(user)
    session = client.session
    session["labs_oauth"] = {"access_token": "t", "expires_at": time.time() + 3600}
    session["commcare_oauth"] = {"access_token": "row-a", "refresh_token": "row-r", "expires_at": time.time() + 900}
    session.save()
    return user


def test_the_page_says_what_uses_the_sign_in_and_never_shows_it(client, person):
    WorkflowSchedule.objects.create(definition_id=1, definition_name="Weekly numbers", owner=person, cadence="daily")
    WorkflowSchedule.objects.create(
        definition_id=2, definition_name="Turned off", owner=person, cadence="daily", enabled=False
    )
    body = client.get("/commcare/connection/").content.decode()
    assert "Connected" in body and "Weekly numbers" in body and "Turned off" not in body
    assert "row-a" not in body and "row-r" not in body


def test_disconnecting_revokes_at_commcare_and_deletes_every_copy_here(client, person):
    key_owner_project = add_project(person)
    with mock.patch(POST, return_value=httpx.Response(200)) as post:
        resp = client.post("/commcare/connection/")
    assert resp["Location"] == "/commcare/connection/"
    assert post.call_count == 1 and post.call_args.args[0] == "https://www.commcarehq.org/oauth/revoke_token/"
    assert post.call_args.kwargs["data"]["token"] == "row-r"
    assert not UserCCHQToken.objects.filter(user=person).exists()
    assert "commcare_oauth" not in client.session and SESSION_KEY in client.session
    assert HQProjectKey.objects.filter(project=key_owner_project).exists()  # a project's key is separate
    # The page they land on does not send them off to connect again.
    page = client.get("/commcare/connection/")
    assert page.status_code == 200 and b"Not connected" in page.content


def test_a_browser_holding_a_different_copy_has_that_one_revoked_too(client, person):
    session = client.session
    session["commcare_oauth"] = {"access_token": "s-a", "refresh_token": "s-r", "expires_at": 0}
    session.save()
    with mock.patch(POST, return_value=httpx.Response(200)) as post:
        client.post("/commcare/connection/")
    assert {c.kwargs["data"]["token"] for c in post.call_args_list} == {"row-r", "s-r"}


@pytest.mark.parametrize("answer", [{"return_value": httpx.Response(503)}, {"side_effect": httpx.ConnectError("x")}])
def test_when_commcare_does_not_confirm_labs_still_forgets_it_and_says_how_to_finish(client, person, answer):
    with mock.patch(POST, **answer):
        body = client.post("/commcare/connection/", follow=True).content.decode()
    assert not UserCCHQToken.objects.filter(user=person).exists()
    assert "did not confirm" in body and "/oauth/authorized_tokens/" in body


def test_a_refresh_in_flight_is_waited_for_not_raced(client, person):
    import contextlib

    @contextlib.contextmanager
    def busy(user_id):
        yield False

    with (
        mock.patch("connect_labs.labs.integrations.commcare.cchq_tokens.cchq_refresh_lock", busy),
        mock.patch(POST) as post,
    ):
        body = client.post("/commcare/connection/", follow=True).content.decode()
    assert not post.called and UserCCHQToken.objects.filter(user=person).exists() and "Try again" in body


def test_someone_signed_in_with_commcare_is_signed_out_as_well(client):
    user = make_hq_user(client)
    with mock.patch(POST, return_value=httpx.Response(200)):
        resp = client.post("/commcare/connection/")
    assert resp["Location"] == "/commcare/login/" and SESSION_KEY not in client.session
    assert not UserCCHQToken.objects.filter(user=user).exists()


def test_signed_out_people_are_sent_to_sign_in(client):
    assert client.get("/commcare/connection/")["Location"].startswith("/commcare/login/")


def test_the_disconnect_on_the_labs_pages_does_the_same(client, person):
    with mock.patch(POST, return_value=httpx.Response(200)) as post:
        client.post("/labs/commcare/logout/")
    assert post.called and not UserCCHQToken.objects.filter(user=person).exists()
    assert "commcare_oauth" not in client.session


def test_a_browser_that_still_holds_a_copy_can_disconnect_it(client, person):
    UserCCHQToken.objects.filter(user=person).delete()  # disconnected from another browser
    assert "Disconnect CommCare" in client.get("/commcare/connection/").content.decode()
    with mock.patch(POST, return_value=httpx.Response(200)):
        client.post("/commcare/connection/")
    assert "commcare_oauth" not in client.session
