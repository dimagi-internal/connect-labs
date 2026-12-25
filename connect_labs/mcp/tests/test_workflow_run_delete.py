"""workflow_run_delete: delete ONE saved run, leave the workflow and its other runs alone (#3643).

THIS REPOSITORY IS PUBLIC. Every name here is invented.
"""

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from canopy_sdk.testing.built_once import built_once
from django.utils import timezone

from connect_labs.labs.models import UserConnectToken
from connect_labs.mcp import token_scopes
from connect_labs.mcp.testing import call_tool, mint_token
from connect_labs.users.models import User
from connect_labs.workflow.data_access import WorkflowDataAccess
from connect_labs.workflow.models import PublicRunShare
from connect_labs.workflow.tests.test_public_shares import _share

pytestmark = pytest.mark.django_db

WDA = "connect_labs.mcp.tools.workflows.WorkflowDataAccess"


@built_once
def raw():
    user = User.objects.create(username="run-deleter")
    _, token = mint_token(user, name="t")
    UserConnectToken.objects.create(
        user=user, access_token="connect-tok", expires_at=timezone.now() + timedelta(hours=1)
    )
    return token


def _run(**kw):
    base = dict(id=22, definition_id=11, opportunity_id=7, program_id=None, data={}, state={})
    return SimpleNamespace(**{**base, **kw})


def _real_wda(run):
    """A real WorkflowDataAccess with only the records API faked, so delete_run's own logic runs."""
    wda = WorkflowDataAccess.__new__(WorkflowDataAccess)
    wda.labs_api = MagicMock()
    wda.opportunity_id, wda.program_id, wda.organization_id = run.opportunity_id, run.program_id, None
    wda.get_run = MagicMock(return_value=run)
    wda.get_definition = MagicMock()
    wda.list_runs = MagicMock()
    wda.close = MagicMock()
    return wda


def _ok(data):
    assert data["result"]["isError"] is False, data
    return data["result"]["structuredContent"]


def _err(data):
    assert data["result"]["isError"] is True, data
    return data["result"]["structuredContent"]["error"]["code"]


def test_deletes_exactly_the_one_run_and_nothing_else(raw):
    wda = _real_wda(_run())
    with patch(WDA, return_value=wda):
        out = _ok(call_tool(raw, "workflow_run_delete", {"run_id": 22, "opportunity_id": 7}))

    assert out["run_id"] == 22
    assert out["workflow_id"] == 11
    assert out["deleted"] == {"run": 1, "audit_sessions": 0, "public_links_ended": 0}
    # One batch, holding only the run: the definition, its render code and sibling runs are untouched.
    wda.labs_api.delete_records.assert_called_once_with([22])
    wda.get_definition.assert_not_called()
    wda.list_runs.assert_not_called()


def test_delete_linked_also_deletes_the_runs_audit_sessions(raw):
    with patch(WDA) as cls:
        cls.return_value.get_run.return_value = _run()
        cls.return_value.delete_run.return_value = {"run": 1, "audit_sessions": 3}
        out = _ok(call_tool(raw, "workflow_run_delete", {"run_id": 22, "opportunity_id": 7, "delete_linked": True}))

    cls.return_value.delete_run.assert_called_once_with(22, delete_linked=True, even_if_kept=False)
    cls.return_value.delete_definition.assert_not_called()
    assert out["deleted"]["audit_sessions"] == 3


def test_audit_sessions_are_kept_by_default_like_workflow_delete(raw):
    with patch(WDA) as cls:
        cls.return_value.get_run.return_value = _run()
        cls.return_value.delete_run.return_value = {"run": 1, "audit_sessions": 0}
        _ok(call_tool(raw, "workflow_run_delete", {"run_id": 22, "program_id": 5}))

    cls.return_value.delete_run.assert_called_once_with(22, delete_linked=False, even_if_kept=False)
    assert cls.call_args.kwargs["program_id"] == 5 and cls.call_args.kwargs["opportunity_id"] is None


def test_its_public_links_end(raw):
    share = _share()
    with patch(WDA) as cls:
        cls.return_value.get_run.return_value = _run()
        cls.return_value.delete_run.return_value = {"run": 1, "audit_sessions": 0}
        out = _ok(call_tool(raw, "workflow_run_delete", {"run_id": 22, "opportunity_id": 7}))

    assert out["deleted"]["public_links_ended"] == 1
    share.refresh_from_db()
    assert share.ended_reason == PublicRunShare.EndedReason.SOURCE_DELETED


@pytest.mark.parametrize(
    "run, args",
    [
        (None, {"opportunity_id": 7}),  # absent, or outside the caller's access
        (_run(opportunity_id=8), {"opportunity_id": 7}),  # filed under another opportunity
        (_run(opportunity_id=None, program_id=6), {"program_id": 5}),  # filed under another program
        (_run(), {"opportunity_id": 7, "workflow_id": 99}),  # a run of another workflow
    ],
)
def test_a_run_outside_the_named_scope_or_missing_is_refused_and_nothing_is_deleted(raw, run, args):
    with patch(WDA) as cls:
        cls.return_value.get_run.return_value = run
        assert _err(call_tool(raw, "workflow_run_delete", {"run_id": 22, **args})) == "NOT_FOUND"

    cls.return_value.delete_run.assert_not_called()


@pytest.mark.parametrize("args", [{}, {"opportunity_id": 7, "program_id": 5}])
def test_exactly_one_scope(raw, args):
    with patch(WDA) as cls:
        assert _err(call_tool(raw, "workflow_run_delete", {"run_id": 22, **args})) == "INVALID_SCHEMA"
    cls.assert_not_called()


def test_a_caller_without_a_connect_token_is_refused():
    user = User.objects.create(username="no-connect")
    _, token = mint_token(user, name="t")
    with patch(WDA) as cls:
        assert (
            _err(call_tool(token, "workflow_run_delete", {"run_id": 22, "opportunity_id": 7})) == "PERMISSION_DENIED"
        )
    cls.assert_not_called()


def test_a_restricted_token_cannot_reach_it():
    assert "workflow_run_delete" not in token_scopes.RESTRICTED_TOOLS
