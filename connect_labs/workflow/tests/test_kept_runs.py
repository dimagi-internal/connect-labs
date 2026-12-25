"""A saved run something links to is kept: nothing deletes it without being told to.

THIS REPOSITORY IS PUBLIC. Every name here is invented.
"""

import json
from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from canopy_sdk.testing.built_once import built_once
from django.contrib.auth import get_user_model
from django.test import RequestFactory
from django.utils import timezone

from connect_labs.labs.models import UserConnectToken
from connect_labs.mcp.testing import call_tool, mint_token
from connect_labs.workflow import views
from connect_labs.workflow.data_access import RunKept, WorkflowDataAccess
from connect_labs.workflow.history_rebuild import prune_history

pytestmark = pytest.mark.django_db

WDA = "connect_labs.mcp.tools.workflows.WorkflowDataAccess"
DECK = {"used_by": "Spring campaign deck", "url": "https://example.org/deck", "by": "sam", "at": "2026-12-25"}


def _run(kept=(), **kw):
    data = {"kept_for": list(kept)} if kept else {}
    base = dict(id=22, definition_id=11, opportunity_id=7, program_id=None, data=data, state={}, completed_at=None)
    return SimpleNamespace(**{**base, **kw})


def _wda(run, runs=None):
    """A real WorkflowDataAccess with only the records API faked."""
    wda = WorkflowDataAccess.__new__(WorkflowDataAccess)
    wda.labs_api = MagicMock()
    wda.opportunity_id, wda.program_id, wda.organization_id = 7, None, None
    wda.access_token = "t"
    wda.get_run = MagicMock(return_value=run)
    wda.get_definition = MagicMock(return_value=SimpleNamespace(id=11, data={}, opportunity_ids=[]))
    wda.get_render_code = MagicMock(return_value=None)
    wda.get_chat_history = MagicMock(return_value=None)
    wda._backup_definition = MagicMock()
    wda.list_runs = MagicMock(return_value=runs if runs is not None else [run])
    wda.close = MagicMock()
    return wda


@built_once
def raw():
    user = get_user_model().objects.create(username="sam")
    _, token = mint_token(user, name="t")
    UserConnectToken.objects.create(user=user, access_token="c", expires_at=timezone.now() + timedelta(hours=1))
    return token


def _error(data):
    assert data["result"]["isError"] is True, data
    return data["result"]["structuredContent"]["error"]


def test_a_kept_run_is_not_deleted_and_the_refusal_names_what_uses_it():
    wda = _wda(_run([DECK]))
    with pytest.raises(RunKept, match=r"Spring campaign deck \(https://example.org/deck\)"):
        wda.delete_run(22)
    wda.labs_api.delete_records.assert_not_called()

    wda.delete_run(22, even_if_kept=True)
    wda.labs_api.delete_records.assert_called_once_with([22])


def test_the_tool_refuses_to_delete_a_kept_run_and_stops_no_job(raw):
    wda = _wda(_run([DECK]))
    with patch(WDA, return_value=wda), patch("connect_labs.workflow.run_delete._cancel_active_job") as cancel:
        error = _error(call_tool(raw, "workflow_run_delete", {"run_id": 22, "opportunity_id": 7}))
    assert error["code"] == "CONFLICT"
    assert "Spring campaign deck" in error["message"]
    cancel.assert_not_called()
    wda.labs_api.delete_records.assert_not_called()


def test_a_workflow_with_a_kept_run_is_not_deleted_even_when_its_runs_would_stay(raw):
    wda = _wda(_run(), runs=[_run(), _run([DECK], id=23)])
    with patch(WDA, return_value=wda):
        error = _error(call_tool(raw, "workflow_delete", {"workflow_id": 11, "opportunity_id": 7}))
    assert error["code"] == "CONFLICT"
    assert "run 23" in error["message"]
    wda.labs_api.delete_records.assert_not_called()


def test_pruning_history_leaves_a_kept_run_and_says_so():
    run = _run([DECK], period_end="2026-01-04", period_start=None, name="", status="completed")
    run.state = {"generated_by": "history_rebuild"}
    run.data["state"] = run.state
    wda = _wda(run)
    out = prune_history(wda, 11, keep_from=date(2026, 6, 1), dry_run=False)
    assert out["pruned"] == 0 and out["failed"] == 1
    assert "Spring campaign deck" in out["runs"]["failed"][0]["error"]


def test_keep_and_release_by_name(raw):
    run = _run([DECK])
    wda = _wda(run)

    def written():
        return wda.labs_api.update_record.call_args.kwargs["data"]["kept_for"]

    with patch(WDA, return_value=wda):
        args = {"run_ids": [22], "opportunity_id": 7}
        call_tool(raw, "workflow_run_keep", {**args, "used_by": "Partner report"})
        assert [u["used_by"] for u in written()] == ["Spring campaign deck", "Partner report"]
        assert written()[1]["by"] == "sam"
        # Kept again under the same name: one entry, the newer address.
        call_tool(
            raw, "workflow_run_keep", {**args, "used_by": "Spring campaign deck", "url": "https://example.org/2"}
        )
        assert [(u["used_by"], u["url"]) for u in written()] == [("Spring campaign deck", "https://example.org/2")]
        call_tool(raw, "workflow_run_keep", {**args, "used_by": "Spring campaign deck", "release": True})
        assert written() == []


def test_keeping_a_run_that_is_gone_is_said_and_the_others_are_kept(raw):
    wda = _wda(_run())
    wda.get_run = MagicMock(side_effect=lambda rid: _run() if rid == 22 else None)
    with patch(WDA, return_value=wda):
        out = call_tool(raw, "workflow_run_keep", {"run_ids": [22, 99], "opportunity_id": 7, "used_by": "Deck"})
    assert out["result"]["structuredContent"] == {"used_by": "Deck", "kept": [22], "not_found": [99]}


def _delete_request(query=""):
    request = RequestFactory().post(f"/labs/workflow/api/run/22/delete/{query}")
    request.user = get_user_model().objects.create(username="someone")
    request.session = {"labs_oauth": {"access_token": "t"}}
    return request


def test_in_the_browser_a_kept_run_asks_first():
    wda = _wda(_run([DECK]))
    wda.delete_run = MagicMock(wraps=wda.delete_run)
    with patch("connect_labs.workflow.views.WorkflowDataAccess", return_value=wda):
        response = views.delete_run_api(_delete_request(), 22)
        assert response.status_code == 409
        body = json.loads(response.content)
        assert body["kept"] is True and "Spring campaign deck" in body["error"]
        wda.labs_api.delete_records.assert_not_called()


def test_in_the_browser_a_person_may_delete_it_anyway():
    wda = _wda(_run([DECK]))
    wda._scoped_audit_session_ids = MagicMock(return_value=[])
    with patch("connect_labs.workflow.views.WorkflowDataAccess", return_value=wda):
        response = views.delete_run_api(_delete_request("?even_if_kept=1"), 22)
    assert response.status_code == 200
    wda.labs_api.delete_records.assert_called_once_with([22])
