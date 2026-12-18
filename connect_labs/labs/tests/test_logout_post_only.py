"""Logging out (or disconnecting a service) takes a POST.

A GET that signs someone out can be fired by any other site with an image tag, and
a POST needs labs' CSRF token, so every logout here refuses GET and changes
nothing.
"""

import time

import pytest
from django.contrib.auth import SESSION_KEY

pytestmark = pytest.mark.django_db


@pytest.fixture
def signed_in(client, django_user_model):
    user = django_user_model.objects.create_user(username="logout-check", password="x")
    client.force_login(user)
    session = client.session
    session["labs_oauth"] = {"access_token": "t", "expires_at": time.time() + 3600}
    session["commcare_oauth"] = {"access_token": "c"}
    session["ocs_oauth"] = {"access_token": "o"}
    session["hq_auth"] = {"host": "h", "at": time.time()}
    session.save()
    return client


SIGN_OUT = ["/labs/logout/", "/commcare/logout/"]
DISCONNECT = [("/labs/commcare/logout/", "commcare_oauth"), ("/labs/ocs/logout/", "ocs_oauth")]


@pytest.mark.parametrize("path", SIGN_OUT)
def test_a_get_does_not_sign_out(signed_in, path):
    assert signed_in.get(path).status_code == 405
    assert SESSION_KEY in signed_in.session


@pytest.mark.parametrize("path", SIGN_OUT)
def test_a_post_signs_out(signed_in, path):
    assert signed_in.post(path).status_code == 302
    assert SESSION_KEY not in signed_in.session


@pytest.mark.parametrize("path,key", DISCONNECT)
def test_a_get_does_not_disconnect(signed_in, path, key):
    assert signed_in.get(path).status_code == 405
    assert key in signed_in.session


@pytest.mark.parametrize("path,key", DISCONNECT)
def test_a_post_disconnects(signed_in, path, key):
    assert signed_in.post(path).status_code == 302
    assert key not in signed_in.session
    assert SESSION_KEY in signed_in.session


def test_the_unused_drf_password_to_token_endpoint_is_gone(client):
    """DRF's obtain_auth_token was routed but no API accepts its tokens
    (TokenAuthentication is not configured): an unthrottled password check
    with nothing behind it."""
    assert client.post("/auth-token/", {"username": "a", "password": "b"}).status_code == 404
