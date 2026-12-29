"""A refused key says that it expired, and when, to whoever presents that key, and to nobody else."""

from datetime import datetime, timedelta, timezone

import pytest
from django.test import RequestFactory
from django.urls import reverse

from connect_labs.mcp.models import MCPAccessToken
from connect_labs.mcp.testing import call_tool, mint_token
from connect_labs.users.models import User

ENDED = datetime(2026, 3, 4, 23, 30, tzinfo=timezone.utc)


@pytest.fixture
def expired(db):
    user = User.objects.create(username="holder")
    token, raw = mint_token(user, name="laptop")
    token.expires_at = ENDED
    token.save()
    return token, raw


def _refusals(client, raw):
    """What each place that takes a key answers to it."""
    from connect_labs.mcp.auth import authenticate_request

    header = f"Bearer {raw}"
    _, view = authenticate_request(RequestFactory().get("/", headers={"authorization": header}))
    agent = client.post(reverse("mcp:agent_request_create"), headers={"authorization": header})
    export = client.get("/api/export/opportunities/", headers={"authorization": header})
    picture = client.get(reverse("labs:coach_image", args=["x"]), headers={"authorization": header})
    assert {r.status_code for r in (view, agent, export, picture)} == {401}
    return [r.content.decode() for r in (view, agent, export, picture)] + [
        call_tool(raw, "list_templates", {})["error"]["message"]
    ]


def test_every_refusal_says_the_day_it_expired(client, expired):
    for said in _refusals(client, expired[1]):
        assert "expired on 2026-03-04" in said, said


@pytest.mark.parametrize("why", ["unknown", "revoked", "person switched off"])
def test_nothing_is_said_about_any_other_key(client, expired, why):
    token, raw = expired
    if why == "unknown":
        raw = raw[:-1] + ("a" if raw[-1] != "a" else "b")
    elif why == "revoked":
        MCPAccessToken.objects.filter(pk=token.pk).update(is_active=False)
    else:
        User.objects.filter(pk=token.user_id).update(is_active=False)
    for said in _refusals(client, raw):
        assert "expired on" not in said and "2026-03-04" not in said, said


def test_a_live_key_has_no_expiry_to_tell(expired):
    token, raw = expired
    token.expires_at = datetime.now(timezone.utc) + timedelta(hours=1)
    token.save()
    assert MCPAccessToken.expired_on(raw) is None
    assert MCPAccessToken.expired_on("") is None


def _mcp(raw, scheme="Bearer"):
    from config.asgi import build_application
    from connect_labs.mcp.tests.test_asgi_integration import _post_without_valid_auth

    return _post_without_valid_auth(build_application(), authorization=f"{scheme} {raw}")


@pytest.mark.django_db(transaction=True)
def test_the_mcp_server_says_the_day_it_expired():
    user = User.objects.create(username="holder")
    token, raw = mint_token(user, name="laptop")
    MCPAccessToken.objects.filter(pk=token.pk).update(expires_at=ENDED)
    answer = _mcp(raw)
    assert answer.status_code == 401
    assert answer.json()["error"] == "invalid_token"
    assert "expired on 2026-03-04" in answer.json()["error_description"]
    assert "expired on 2026-03-04" in answer.headers["www-authenticate"]


@pytest.mark.django_db(transaction=True)
def test_the_mcp_server_says_nothing_of_a_revoked_one():
    user = User.objects.create(username="holder")
    token, raw = mint_token(user, name="laptop")
    MCPAccessToken.objects.filter(pk=token.pk).update(expires_at=ENDED, is_active=False)
    answer = _mcp(raw)
    assert answer.status_code == 401
    assert "expired on" not in answer.text + answer.headers["www-authenticate"]


@pytest.mark.django_db
def test_the_form_says_when_the_key_will_stop(client):
    user = User.objects.create(username="maker")
    client.force_login(user)
    page = client.get(reverse("labs:mcp_tokens_index")).content.decode()
    tomorrow = (datetime.now(timezone.utc) + timedelta(days=1)).date().isoformat()
    note = page.split('id="ttl_stops"')[1].split("</p>")[0]
    assert "stops working" in note and tomorrow in note
