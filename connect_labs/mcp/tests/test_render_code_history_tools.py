"""MCP: render code saves are versions, a stale save is refused by the DAO as well as the tool, and
history and rollback are reachable (workflow_render_code_history / workflow_rollback_render_code)."""

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from canopy_sdk.testing.built_once import built_once
from django.utils import timezone

from connect_labs.labs.models import UserConnectToken
from connect_labs.mcp.testing import call_tool, mint_token
from connect_labs.users.models import User
from connect_labs.workflow.render_code_versions import RenderCodeVersionConflict

JSX = "function WorkflowUI(props) { return null; }"


@built_once
def raw(db):
    user = User.objects.create(username="rchist")
    _, token = mint_token(user, name="t")
    UserConnectToken.objects.create(
        user=user, access_token="connect-tok", expires_at=timezone.now() + timedelta(hours=1)
    )
    return token


def _ok(data):
    assert data["result"]["isError"] is False, data
    return data["result"]["structuredContent"]


def _err(data):
    assert data["result"]["isError"] is True, data
    return data["result"]["structuredContent"]["error"]


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_update_saves_a_version_with_its_note_author_and_expected_version(cls, raw):
    wda = cls.return_value
    wda.get_render_code.return_value = MagicMock(version=3)
    wda.save_render_code.return_value = MagicMock(version=4)

    out = _ok(
        call_tool(
            raw,
            "workflow_update_render_code",
            {"workflow_id": 42, "opportunity_id": 100, "component_code": JSX, "expected_version": 3, "note": "why"},
        )
    )

    assert out["new_version"] == 4
    kwargs = wda.save_render_code.call_args.kwargs
    assert kwargs["expected_version"] == 3 and kwargs["note"] == "why"
    assert kwargs["author"] == "rchist" and kwargs["source"] == "mcp:workflow_update_render_code"


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_a_save_that_loses_the_race_after_the_tools_check_is_a_version_conflict(cls, raw):
    """The tool's own read can pass and the DAO still find the head moved: that is refused too."""
    wda = cls.return_value
    wda.get_render_code.return_value = MagicMock(version=3)
    wda.save_render_code.side_effect = RenderCodeVersionConflict(4, 3)

    error = _err(
        call_tool(
            raw,
            "workflow_update_render_code",
            {"workflow_id": 42, "opportunity_id": 100, "component_code": JSX, "expected_version": 3},
        )
    )
    assert error["code"] == "VERSION_CONFLICT"
    assert error["details"]["server_version"] == 4


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_history_lists_versions_and_one_with_its_code(cls, raw):
    wda = cls.return_value
    v1 = SimpleNamespace(id=1, data={"number": 1, "component_code": "a", "author": "x", "note": "first"})
    v2 = SimpleNamespace(id=2, data={"number": 2, "component_code": "b"})
    wda.get_render_code.return_value = MagicMock(version=2)
    wda.list_render_code_versions.return_value = [v2, v1]
    wda.get_render_code_version.return_value = v1

    listed = _ok(call_tool(raw, "workflow_render_code_history", {"workflow_id": 42, "opportunity_id": 100}))
    assert listed["current_version"] == 2 and [v["number"] for v in listed["versions"]] == [2, 1]
    assert "component_code" not in listed["versions"][0]

    one = _ok(call_tool(raw, "workflow_render_code_history", {"workflow_id": 42, "opportunity_id": 100, "number": 1}))
    assert one["version"]["component_code"] == "a" and one["version"]["note"] == "first"


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_rollback_restores_as_a_new_version(cls, raw):
    wda = cls.return_value
    wda.get_render_code_version.return_value = SimpleNamespace(component_code=JSX)
    wda.rollback_render_code.return_value = MagicMock(version=6)

    out = _ok(
        call_tool(
            raw,
            "workflow_rollback_render_code",
            {"workflow_id": 42, "opportunity_id": 100, "to_version": 2, "expected_version": 5, "note": "bad patch"},
        )
    )

    assert (out["restored_version"], out["new_version"]) == (2, 6)
    args, kwargs = wda.rollback_render_code.call_args
    assert args == (42, 2) and kwargs["expected_version"] == 5 and kwargs["note"] == "bad patch"


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_rollback_to_code_the_gate_refuses_says_why(cls, raw):
    cls.return_value.get_render_code_version.return_value = SimpleNamespace(component_code="  ")

    error = _err(
        call_tool(
            raw,
            "workflow_rollback_render_code",
            {"workflow_id": 42, "opportunity_id": 100, "to_version": 2, "expected_version": 5},
        )
    )
    assert error["code"] == "INVALID_JSX" and "version 2 cannot be restored" in error["message"]
    cls.return_value.rollback_render_code.assert_not_called()


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_rollback_to_a_missing_version_is_not_found(cls, raw):
    cls.return_value.get_render_code_version.return_value = None
    error = _err(
        call_tool(
            raw,
            "workflow_rollback_render_code",
            {"workflow_id": 42, "opportunity_id": 100, "to_version": 9, "expected_version": 5},
        )
    )
    assert error["code"] == "NOT_FOUND"
