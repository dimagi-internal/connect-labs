"""data_loads_list / data_load_run: Labs Admin only, registered loads only, as a job, audited."""

from __future__ import annotations

from unittest import mock

import pytest
from canopy_sdk.testing.built_once import built_once
from django.test import override_settings

from connect_labs.audit_trail.models import AuditEvent
from connect_labs.labs import canopy
from connect_labs.labs.admin_boundaries import loads
from connect_labs.mcp import token_scopes
from connect_labs.mcp.models import MCPAuditLog, MCPJob
from connect_labs.mcp.testing import call_tool, mint_token
from connect_labs.mcp.tool_registry import _REGISTRY
from connect_labs.users.models import User

pytestmark = pytest.mark.django_db


@built_once
def admin():
    user = User.objects.create(username="loads-admin", email="loads-admin@dimagi.com")
    return user, mint_token(user, name="loads")[1]


@pytest.fixture
def outsider():
    user = User.objects.create(username="loads-outsider", email="someone@partner.org")
    return user, mint_token(user, name="loads")[1]


@pytest.fixture
def fake_load(monkeypatch):
    calls = []

    def fake(dry_run=False, path=None, log=None):
        calls.append({"dry_run": dry_run, "path": path})
        log("matched 3 wards")
        return {"matched": 3, "dry_run": dry_run}

    monkeypatch.setattr(loads, "load_ward_populations", fake)
    return calls


def _ok(envelope):
    result = envelope.get("result") or {}
    assert not result.get("isError"), envelope
    return result["structuredContent"]


def _error(envelope):
    result = envelope.get("result") or {}
    assert result.get("isError"), envelope
    return result["structuredContent"]["error"]


def test_the_tools_are_registered_as_a_read_and_a_long_running_write():
    assert _REGISTRY["data_loads_list"].is_write is False
    run = _REGISTRY["data_load_run"]
    assert run.is_write and run.long_running and run.job_runner == "standalone" and run.precheck is not None


def test_no_restricted_or_delegated_scope_reaches_them():
    every_scope_tool = set().union(*canopy.SCOPE_TOOLS.values())
    for name in ("data_loads_list", "data_load_run"):
        assert name not in token_scopes.RESTRICTED_TOOLS
        assert name not in token_scopes.COMMCARE_TOOLS
        assert name not in every_scope_tool


# --- who may ------------------------------------------------------------------------------


@pytest.mark.parametrize("tool,args", [("data_loads_list", {}), ("data_load_run", {"name": "load_ward_populations"})])
def test_a_user_without_labs_admin_is_refused(outsider, fake_load, tool, args):
    user, raw = outsider
    assert _error(call_tool(raw, tool, args))["code"] == "PERMISSION_DENIED"
    assert fake_load == []
    assert not MCPJob.objects.exists(), "a refused call is never queued"
    row = MCPAuditLog.objects.get(user=user, tool_name=tool)
    assert row.success is False and row.error_code == "PERMISSION_DENIED"


def test_the_job_rechecks_permission_when_it_runs(admin, fake_load, monkeypatch):
    """Access can change while a job waits: the handler refuses on the worker too."""
    from connect_labs.mcp.tools import data_loads as tools

    user, _ = admin
    monkeypatch.setattr(tools, "user_has_feature_access", lambda u, f: False)
    with pytest.raises(Exception) as e:
        tools.data_load_run(user, name="load_ward_populations")
    assert getattr(e.value, "code", None) == "PERMISSION_DENIED"
    assert fake_load == []


# --- what may run -------------------------------------------------------------------------


def test_an_unknown_load_is_refused_before_queueing(admin):
    user, raw = admin
    err = _error(call_tool(raw, "data_load_run", {"name": "shell", "params": {"command": "import os"}}))
    assert err["code"] == "NOT_FOUND"
    assert "load_hdx_cod" in err["details"]["loads"]
    assert not MCPJob.objects.exists()


def test_bad_params_are_refused_before_queueing(admin, fake_load):
    user, raw = admin
    err = _error(call_tool(raw, "data_load_run", {"name": "load_ward_populations", "params": {"path": "/etc/passwd"}}))
    assert err["code"] == "INVALID_SCHEMA"
    assert fake_load == []
    assert not MCPJob.objects.exists()
    assert MCPAuditLog.objects.get(tool_name="data_load_run").error_code == "INVALID_SCHEMA"


# --- running ------------------------------------------------------------------------------


def test_a_run_is_a_job_that_calls_the_load_with_its_params_and_is_audited(admin, fake_load):
    user, raw = admin
    out = _ok(call_tool(raw, "data_load_run", {"name": "load_ward_populations", "params": {"dry_run": True}}))

    # The job: this tool, these arguments, run as the caller, on its own machine where that is on.
    job = MCPJob.objects.get()
    assert job.tool_name == "data_load_run" and job.user == user
    assert job.arguments == {"name": "load_ward_populations", "params": {"dry_run": True}}
    assert job.runner == MCPJob.STANDALONE
    assert job.state == MCPJob.SUCCEEDED
    # The load: called once, with exactly the validated parameters (and no file path).
    assert fake_load == [{"dry_run": True, "path": None}]
    assert out["load"] == "load_ward_populations" and out["result"] == {"matched": 3, "dry_run": True}
    assert out["job_id"] == str(job.pk)

    # The audit: the call (who, the load and its parameters in full)...
    row = MCPAuditLog.objects.get(tool_name="data_load_run")
    assert row.user == user and row.is_write and row.success
    assert row.arguments == {"name": "load_ward_populations", "params": {"dry_run": True}}
    # ...and the load itself: who, which, with what, in which job, how it ended.
    event = AuditEvent.objects.get(resource_type="data_load")
    assert event.resource_id == "load_ward_populations"
    assert event.username == user.username and event.source == "mcp" and event.outcome == "success"
    assert event.metadata["params"] == {"dry_run": True}
    assert event.metadata["job_id"] == str(job.pk)


def test_a_failed_load_fails_the_job_and_is_audited_as_a_failure(admin, monkeypatch):
    from connect_labs.labs.data_loads import DataLoadError

    user, raw = admin

    def broken(dry_run=False, path=None, log=None):
        raise DataLoadError("the fixture is missing")

    monkeypatch.setattr(loads, "load_ward_populations", broken)
    err = _error(call_tool(raw, "data_load_run", {"name": "load_ward_populations"}))
    assert err["code"] == "UPSTREAM_ERROR" and "fixture is missing" in err["message"]
    job = MCPJob.objects.get()
    assert job.state == MCPJob.FAILED
    event = AuditEvent.objects.get(resource_type="data_load")
    assert event.outcome == "failure" and event.metadata["job_id"] == str(job.pk)


@override_settings(MCP_JOBS_RUN_INLINE=False)
def test_without_waiting_the_call_queues_the_job_and_returns_its_id(admin, fake_load):
    user, raw = admin
    with mock.patch("connect_labs.mcp.tasks.run_mcp_job.apply_async") as queued:
        out = _ok(
            call_tool(
                raw,
                "data_load_run",
                {"name": "load_hdx_cod", "params": {"iso_code": "NER", "dataset": "cod-ab-ner"}, "wait": False},
            )
        )
    job = MCPJob.objects.get()
    assert out["job_id"] == str(job.pk) and out["poll_with"] == "job_status"
    assert job.state == MCPJob.QUEUED
    assert job.arguments == {"name": "load_hdx_cod", "params": {"iso_code": "NER", "dataset": "cod-ab-ner"}}
    queued.assert_called_once_with(args=[str(job.pk)], task_id=str(job.pk))


def test_the_list_shows_every_load_its_schema_and_its_last_run(admin, fake_load):
    user, raw = admin
    _ok(call_tool(raw, "data_load_run", {"name": "load_ward_populations", "params": {"dry_run": True}}))
    out = _ok(call_tool(raw, "data_loads_list", {}))
    by_name = {entry["name"]: entry for entry in out["loads"]}
    assert "load_indicators" in by_name and "load_hdx_cod" in by_name
    assert by_name["load_hdx_cod"]["parameters"]["required"] == ["iso_code", "dataset"]
    assert by_name["load_hdx_cod"]["parameters"]["additionalProperties"] is False
    last = by_name["load_ward_populations"]["last_run"]
    assert last["by"] == user.username and last["outcome"] == "success" and last["params"] == {"dry_run": True}
    assert by_name["load_boundaries"]["last_run"] is None
