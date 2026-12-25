"""Tests for the get_opportunity_apps MCP tool."""

from datetime import timedelta
from unittest.mock import MagicMock, patch

import httpx
import pytest
from canopy_sdk.testing.built_once import built_once
from django.utils import timezone

from connect_labs.labs.models import UserConnectToken
from connect_labs.mcp.testing import call_tool, mint_token
from connect_labs.mcp.tool_registry import MCPToolError, get_tool
from connect_labs.users.models import User


@built_once
def auth_user(db):
    user = User.objects.create(username="apps-test")
    _, raw = mint_token(user, name="t")
    UserConnectToken.objects.create(
        user=user,
        access_token="connect-tok",
        expires_at=timezone.now() + timedelta(hours=1),
    )
    return user, raw


def _call_tool(client, raw_pat, tool_name, arguments):
    # client is unused: the MCP protocol endpoint is now a FastMCP ASGI app,
    # not a Django view. call_tool drives the same auth/handler/audit/rate-limit
    # path in-process and returns the same JSON-RPC-shaped envelope.
    return call_tool(raw_pat, tool_name, arguments)


def _mock_client():
    mock_client = MagicMock()
    mock_client.base_url = "https://connect.example.com"
    return mock_client


def test_registered_as_read_only():
    tool = get_tool("get_opportunity_apps")
    assert tool is not None
    assert tool.is_write is False


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.apps.LabsRecordAPIClient")
def test_happy_path_default_both(mock_client_cls, client, auth_user):
    _, raw = auth_user
    mock_client = _mock_client()
    mock_client_cls.return_value = mock_client

    fake_resp = MagicMock(spec=httpx.Response)
    fake_resp.status_code = 200
    fake_resp.json.return_value = {
        "learn_app": {"name": "Learn", "modules": []},
        "deliver_app": {"name": "Deliver", "modules": []},
    }
    mock_client.http_client.get.return_value = fake_resp

    data = _call_tool(client, raw, "get_opportunity_apps", {"opportunity_id": 42})

    assert data["result"]["isError"] is False, data
    content = data["result"]["structuredContent"]
    assert content["learn_app"]["name"] == "Learn"
    assert content["deliver_app"]["name"] == "Deliver"

    mock_client.http_client.get.assert_called_once()
    call = mock_client.http_client.get.call_args
    assert call.args[0] == "https://connect.example.com/export/opportunity/42/app_structure/"
    assert call.kwargs["params"] == {"app_type": "both"}
    mock_client.close.assert_called_once()


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.apps.LabsRecordAPIClient")
def test_app_type_learn_only(mock_client_cls, client, auth_user):
    _, raw = auth_user
    mock_client = _mock_client()
    mock_client_cls.return_value = mock_client

    fake_resp = MagicMock(spec=httpx.Response)
    fake_resp.status_code = 200
    fake_resp.json.return_value = {"learn_app": {"name": "Learn"}, "deliver_app": None}
    mock_client.http_client.get.return_value = fake_resp

    data = _call_tool(client, raw, "get_opportunity_apps", {"opportunity_id": 42, "app_type": "learn"})

    assert data["result"]["isError"] is False
    assert data["result"]["structuredContent"]["deliver_app"] is None
    assert mock_client.http_client.get.call_args.kwargs["params"] == {"app_type": "learn"}


@pytest.mark.django_db
def test_invalid_app_type_rejected(client, auth_user):
    _, raw = auth_user
    data = _call_tool(client, raw, "get_opportunity_apps", {"opportunity_id": 42, "app_type": "bogus"})
    # Schema validation in transport rejects before reaching the handler.
    assert data["result"]["isError"] is True


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.apps.LabsRecordAPIClient")
def test_404_maps_to_not_found(mock_client_cls, client, auth_user):
    _, raw = auth_user
    mock_client = _mock_client()
    mock_client_cls.return_value = mock_client

    fake_resp = MagicMock(spec=httpx.Response)
    fake_resp.status_code = 404
    mock_client.http_client.get.return_value = fake_resp

    data = _call_tool(client, raw, "get_opportunity_apps", {"opportunity_id": 9999})
    assert data["result"]["structuredContent"]["error"]["code"] == "NOT_FOUND"


def _message_for_404(json_response):
    """The tool's error when Connect answers 404, called directly (no token, no database)."""
    resp = MagicMock(spec=httpx.Response)
    resp.status_code = 404
    resp.json = json_response
    mock_client = _mock_client()
    mock_client.http_client.get.return_value = resp
    with (
        patch("connect_labs.mcp.tools.apps.LabsRecordAPIClient", return_value=mock_client),
        patch("connect_labs.mcp.tools.apps.require_connect_token", return_value="t"),
        pytest.raises(MCPToolError) as e,
    ):
        get_tool("get_opportunity_apps").handler(user=MagicMock(), opportunity_id=9999)
    assert e.value.code == "NOT_FOUND"
    return e.value.message


@pytest.mark.django_db
def test_404_for_an_opportunity_without_a_key_says_only_that():
    """Connect's own wording (AppStructureView). This key is the opportunity's, not the caller's
    login, and must not read like one: canopy's credential guard aborted two ACE turns on the old
    catch-all's "has no API key" (2026-11-03)."""
    message = _message_for_404(lambda: {"detail": "Opportunity does not have an associated API key."})
    assert "CommCare HQ key" in message
    assert "no api key" not in message.lower()
    assert "access" not in message


@pytest.mark.django_db
def test_404_for_anything_else_says_not_found_or_no_access():
    message = _message_for_404(lambda: {"detail": "No Opportunity matches the given query."})
    assert message == "Opportunity 9999 not found, or you do not have access to it."


@pytest.mark.django_db
def test_404_whose_body_is_not_json_says_not_found_or_no_access():
    def not_json():
        raise ValueError("not json")

    assert _message_for_404(not_json) == "Opportunity 9999 not found, or you do not have access to it."


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.apps.LabsRecordAPIClient")
def test_502_maps_to_upstream_error(mock_client_cls, client, auth_user):
    _, raw = auth_user
    mock_client = _mock_client()
    mock_client_cls.return_value = mock_client

    fake_resp = MagicMock(spec=httpx.Response)
    fake_resp.status_code = 502
    mock_client.http_client.get.return_value = fake_resp

    data = _call_tool(client, raw, "get_opportunity_apps", {"opportunity_id": 42})
    assert data["result"]["structuredContent"]["error"]["code"] == "UPSTREAM_ERROR"


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.apps.LabsRecordAPIClient")
def test_request_error_maps_to_upstream_error(mock_client_cls, client, auth_user):
    _, raw = auth_user
    mock_client = _mock_client()
    mock_client_cls.return_value = mock_client
    mock_client.http_client.get.side_effect = httpx.ConnectError("dns fail")

    data = _call_tool(client, raw, "get_opportunity_apps", {"opportunity_id": 42})
    assert data["result"]["structuredContent"]["error"]["code"] == "UPSTREAM_ERROR"


@pytest.mark.django_db
def test_requires_connect_token(client, db):
    user = User.objects.create(username="no-conn-apps")
    _, raw = mint_token(user, name="t")

    data = _call_tool(client, raw, "get_opportunity_apps", {"opportunity_id": 42})
    assert data["result"]["structuredContent"]["error"]["code"] == "PERMISSION_DENIED"


# ---------------------------------------------------------------------------
# Synthetic opportunities and the Learn app as text
# ---------------------------------------------------------------------------

LEARN_APP = {
    "name": {"en": "KMC Learn"},
    "modules": [
        {
            "name": {"en": "Weighing the baby"},
            "forms": [
                {
                    "name": {"en": "How to weigh"},
                    "questions": [
                        {"label": "**Zero the scale** before the baby goes on.", "type": "Trigger"},
                        {
                            "label": "What do you do first?",
                            "type": "Select",
                            "options": [{"label": "Zero the scale"}, {"label": "Dress the baby"}],
                        },
                    ],
                }
            ],
        },
        {
            "name": {"en": "Danger signs"},
            "forms": [{"name": {"en": "Signs"}, "questions": [{"label": "Fast breathing"}]}],
        },
    ],
}


def test_the_learn_digest_reads_each_forms_words_and_filters_by_a_word():
    from connect_labs.mcp.tools.apps import learn_digest

    whole = learn_digest(LEARN_APP)
    assert [m["module"] for m in whole] == ["Weighing the baby", "Danger signs"]
    text = whole[0]["forms"][0]["text"]
    assert "Zero the scale before the baby goes on." in text and "choices: Zero the scale | Dress the baby" in text
    weigh = learn_digest(LEARN_APP, "weigh")
    assert [m["module"] for m in weigh] == ["Weighing the baby"]


@pytest.mark.django_db
def test_a_synthetic_opportunity_serves_its_cloned_learn_app_from_its_fixtures(auth_user):
    user, _raw = auth_user
    fake = MagicMock(cloned_from_opportunity_id=None)
    store = MagicMock()
    store.load_endpoint.return_value = {"learn_app": LEARN_APP, "deliver_app": None}
    with (
        patch("connect_labs.labs.synthetic.registry.get_synthetic_opp", return_value=fake),
        patch("connect_labs.mcp.tools.synthetic._require_opportunity_access"),
        patch("connect_labs.labs.integrations.connect.factory._get_fixture_store", return_value=store),
        patch("connect_labs.mcp.tools.apps.LabsRecordAPIClient") as connect,
    ):
        out = get_tool("learn_content").handler(user=user, opportunity_id=10131, search="weigh")
    connect.assert_not_called()  # never asks Connect about a labs-only opp
    assert out["app"] == "KMC Learn" and out["modules"][0]["module"] == "Weighing the baby"


@pytest.mark.django_db
def test_a_synthetic_opportunity_without_fixture_apps_reads_its_source(auth_user):
    user, _raw = auth_user
    fake = MagicMock(cloned_from_opportunity_id=777)
    store = MagicMock()
    store.load_endpoint.return_value = {}
    resp = MagicMock(spec=httpx.Response)
    resp.status_code = 200
    resp.json.return_value = {"learn_app": LEARN_APP}
    with (
        patch("connect_labs.labs.synthetic.registry.get_synthetic_opp", return_value=fake),
        patch("connect_labs.mcp.tools.synthetic._require_opportunity_access"),
        patch("connect_labs.labs.integrations.connect.factory._get_fixture_store", return_value=store),
        patch("connect_labs.mcp.tools.apps.LabsRecordAPIClient") as connect,
    ):
        connect.return_value = _mock_client()
        connect.return_value.http_client.get.return_value = resp
        out = get_tool("get_opportunity_apps").handler(user=user, opportunity_id=10131, app_type="learn")
    assert "/opportunity/777/app_structure/" in connect.return_value.http_client.get.call_args[0][0]
    assert out["source_opportunity_id"] == 777 and out["learn_app"]["name"] == {"en": "KMC Learn"}
