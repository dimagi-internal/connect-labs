"""Tests for workflow_* MCP tools.

Mocks WorkflowDataAccess to avoid hitting the real Connect API.
"""

from datetime import timedelta
from unittest.mock import MagicMock, patch

import pytest
from canopy_sdk.testing.built_once import built_once
from django.utils import timezone

from connect_labs.labs.models import UserConnectToken
from connect_labs.mcp.testing import call_tool, mint_token
from connect_labs.users.models import User


@built_once
def auth_user(db):
    """A user with a PAT AND a UserConnectToken (fully set up for tool calls)."""
    user = User.objects.create(username="wftest")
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


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_workflow_list_returns_workflows_for_opportunity(mock_wda, client, auth_user):
    _, raw = auth_user

    mock_def = MagicMock()
    mock_def.id = 42
    mock_def.name = "Perf Review"
    mock_def.description = "Test"
    mock_def.template_type = "performance_review"
    mock_def.pipeline_sources = [{"pipeline_id": 1, "alias": "d"}]

    mock_instance = MagicMock()
    mock_instance.list_definitions.return_value = [mock_def]
    mock_wda.return_value = mock_instance

    data = _call_tool(client, raw, "workflow_list", {"opportunity_id": 123})
    assert data["result"]["isError"] is False, data
    workflows = data["result"]["structuredContent"]["workflows"]
    assert len(workflows) == 1
    assert workflows[0]["id"] == 42
    assert workflows[0]["pipeline_source_count"] == 1


@pytest.mark.django_db
def test_workflow_list_rejects_missing_scope(client, auth_user):
    _, raw = auth_user
    data = _call_tool(client, raw, "workflow_list", {})
    assert data["result"]["isError"] is True
    assert data["result"]["structuredContent"]["error"]["code"] == "INVALID_SCHEMA"


@pytest.mark.django_db
def test_workflow_list_rejects_multiple_scopes(client, auth_user):
    _, raw = auth_user
    data = _call_tool(client, raw, "workflow_list", {"opportunity_id": 1, "program_id": 2})
    assert data["result"]["isError"] is True
    assert data["result"]["structuredContent"]["error"]["code"] == "INVALID_SCHEMA"


@pytest.mark.django_db
def test_workflow_list_rejects_user_without_connect_token(client, db):
    """A user with a PAT but no UserConnectToken row gets PERMISSION_DENIED."""
    user = User.objects.create(username="notoken")
    _, raw = mint_token(user, name="t")
    data = _call_tool(client, raw, "workflow_list", {"opportunity_id": 1})
    assert data["result"]["isError"] is True
    assert data["result"]["structuredContent"]["error"]["code"] == "PERMISSION_DENIED"


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.PipelineDataAccess")
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_workflow_get_returns_full_bundle(mock_wda_cls, mock_pda_cls, client, auth_user):
    _, raw = auth_user

    mock_def = MagicMock(
        id=42,
        description="Test",
        data={
            "pipeline_sources": [{"pipeline_id": 7, "alias": "data"}],
            "statuses": [{"key": "open", "label": "Open"}],
            "config": {"templateType": "perf"},
        },
    )
    # MagicMock(name=...) sets the mock's internal name, not an attribute — override explicitly.
    mock_def.name = "My Workflow"
    mock_def.template_type = "perf"
    mock_wda_cls.return_value.get_definition.return_value = mock_def
    mock_wda_cls.return_value.get_render_code.return_value = MagicMock(
        component_code="function WorkflowUI(){}",
        version=3,
    )

    mock_pipeline = MagicMock(
        data={"schema": {"fields": [{"name": "a"}, {"name": "b"}, {"name": "c"}]}},
    )
    # MagicMock auto-creates .name as Mock; override explicitly to a string.
    mock_pipeline.name = "P1"
    mock_pda_cls.return_value.get_definition.return_value = mock_pipeline

    data = _call_tool(client, raw, "workflow_get", {"workflow_id": 42, "opportunity_id": 100})
    assert data["result"]["isError"] is False, data
    content = data["result"]["structuredContent"]
    assert content["id"] == 42
    assert content["render_code"] == "function WorkflowUI(){}"
    assert content["render_code_version"] == 3
    assert content["template_type"] == "perf"
    assert content["pipeline_sources"][0]["pipeline_id"] == 7
    assert content["pipeline_sources"][0]["alias"] == "data"
    assert content["pipeline_sources"][0]["name"] == "P1"
    assert content["pipeline_sources"][0]["schema_summary"]["field_count"] == 3
    # template_type "perf" is not in the real registry — saved_runs metadata
    # should be absent for unknown templates (rather than {} or all-defaults).
    assert "saved_runs" not in content


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.PipelineDataAccess")
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_workflow_get_surfaces_saved_runs_metadata_for_run_shaped_template(
    mock_wda_cls, mock_pda_cls, client, auth_user
):
    """When the workflow's template_type points at a registered run-shaped
    template, workflow_get returns saved_runs metadata so the agent knows
    the render code expects the `view` prop.
    """
    _, raw = auth_user

    mock_def = MagicMock(
        id=99,
        description="Performance review instance",
        data={
            "pipeline_sources": [],
            "statuses": [],
            "config": {"templateType": "performance_review"},
        },
    )
    mock_def.name = "PR Instance"
    mock_def.template_type = "performance_review"  # real registry entry
    mock_wda_cls.return_value.get_definition.return_value = mock_def
    mock_wda_cls.return_value.get_render_code.return_value = MagicMock(
        component_code="function WorkflowUI(){}",
        version=1,
    )
    mock_pda_cls.return_value.get_definition.return_value = None

    data = _call_tool(client, raw, "workflow_get", {"workflow_id": 99, "opportunity_id": 100})
    assert data["result"]["isError"] is False, data
    content = data["result"]["structuredContent"]
    assert "saved_runs" in content
    sr = content["saved_runs"]
    assert sr["supports_saved_runs"] is True
    # performance_review uses the declarative path (snapshot_inputs), not a hook —
    # render code recomputes summary cards from the captured workers + state.
    assert sr["has_build_snapshot_hook"] is False
    # snapshot_inputs declares what to capture.
    assert "snapshot_inputs" in sr
    assert sr["snapshot_inputs"]["state_keys"] == ["worker_states"]
    # snapshot_schema documents the render-side contract.
    assert "snapshot_schema" in sr
    assert sr["snapshot_schema"]["version"] == 1
    assert "workers" in sr["snapshot_schema"]["keys"]


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.PipelineDataAccess")
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_workflow_get_action_shaped_template_reports_no_saved_runs(mock_wda_cls, mock_pda_cls, client, auth_user):
    """Action-shaped templates (no supports_saved_runs flag) should still
    return a saved_runs block, but with supports_saved_runs=False — so the
    agent can branch on a single key rather than testing presence."""
    _, raw = auth_user

    mock_def = MagicMock(
        id=77,
        description="Action-shaped",
        data={
            "pipeline_sources": [],
            "statuses": [],
            "config": {"templateType": "bulk_image_audit"},
        },
    )
    mock_def.name = "Audit Instance"
    mock_def.template_type = "bulk_image_audit"
    mock_wda_cls.return_value.get_definition.return_value = mock_def
    mock_wda_cls.return_value.get_render_code.return_value = MagicMock(
        component_code="function WorkflowUI(){}",
        version=1,
    )
    mock_pda_cls.return_value.get_definition.return_value = None

    data = _call_tool(client, raw, "workflow_get", {"workflow_id": 77, "opportunity_id": 100})
    assert data["result"]["isError"] is False, data
    content = data["result"]["structuredContent"]
    assert content["saved_runs"]["supports_saved_runs"] is False
    assert content["saved_runs"]["has_build_snapshot_hook"] is False
    # Action-shaped templates omit snapshot_inputs / snapshot_schema.
    assert "snapshot_inputs" not in content["saved_runs"]
    assert "snapshot_schema" not in content["saved_runs"]


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_workflow_get_not_found(mock_wda_cls, client, auth_user):
    _, raw = auth_user
    mock_wda_cls.return_value.get_definition.return_value = None

    data = _call_tool(client, raw, "workflow_get", {"workflow_id": 999, "opportunity_id": 100})
    assert data["result"]["isError"] is True
    assert data["result"]["structuredContent"]["error"]["code"] == "NOT_FOUND"


@pytest.mark.django_db
def test_workflow_get_rejects_user_without_connect_token(client, db):
    user = User.objects.create(username="no-connect")
    _, raw = mint_token(user, name="t")
    data = _call_tool(client, raw, "workflow_get", {"workflow_id": 1, "opportunity_id": 100})
    assert data["result"]["isError"] is True
    assert data["result"]["structuredContent"]["error"]["code"] == "PERMISSION_DENIED"


@pytest.mark.django_db
def test_workflow_get_rejects_missing_required_args(client, auth_user):
    _, raw = auth_user
    # Missing opportunity_id
    data = _call_tool(client, raw, "workflow_get", {"workflow_id": 42})
    # Missing a required positional arg raises TypeError which the transport catches
    # as an unhandled exception and returns a JSON-RPC level error (data["error"])
    # rather than a tool-level isError result.  Either format signals failure.
    assert "error" in data or data.get("result", {}).get("isError") is True


VALID_JSX = "function WorkflowUI(props) { var x = 1; return null; }"


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_update_render_code_happy_path(mock_wda_cls, client, auth_user):
    _, raw = auth_user
    mock_wda_cls.return_value.get_render_code.return_value = MagicMock(version=3)
    mock_wda_cls.return_value.save_render_code.return_value = MagicMock(version=4)

    data = _call_tool(
        client,
        raw,
        "workflow_update_render_code",
        {
            "workflow_id": 42,
            "opportunity_id": 100,
            "component_code": VALID_JSX,
            "expected_version": 3,
        },
    )
    assert data["result"]["isError"] is False, data
    content = data["result"]["structuredContent"]
    assert content["new_version"] == 4
    # Private _version_* keys must NOT leak to the client
    assert "_version_before" not in content
    assert "_version_after" not in content


@pytest.mark.django_db
@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_update_render_code_accepts_const_let(mock_wda_cls, client, auth_user):
    """Modern JS declarations are fine — the browser's Babel step handles them.
    We used to reject them server-side; that was policy, not a real syntax
    check, and it blocked legitimate modern code."""
    _, raw = auth_user
    mock_render = MagicMock()
    mock_render.version = 1
    mock_wda_cls.return_value.get_render_code.return_value = mock_render
    new_record = MagicMock(version=2)
    mock_wda_cls.return_value.save_render_code.return_value = new_record

    data = _call_tool(
        client,
        raw,
        "workflow_update_render_code",
        {
            "workflow_id": 42,
            "opportunity_id": 100,
            "component_code": "function WorkflowUI() { const x = 1; let y = 2; return null; }",
            "expected_version": 1,
        },
    )
    assert data["result"]["isError"] is False, data


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_update_render_code_accepts_arrow_component(mock_wda_cls, client, auth_user):
    """Arrow-function components are also OK now. If the caller gets the
    contract wrong (e.g. function name mismatch), Babel will tell them at
    render time with a clearer error than a server-side regex."""
    _, raw = auth_user
    mock_render = MagicMock()
    mock_render.version = 1
    mock_wda_cls.return_value.get_render_code.return_value = mock_render
    mock_wda_cls.return_value.save_render_code.return_value = MagicMock(version=2)

    data = _call_tool(
        client,
        raw,
        "workflow_update_render_code",
        {
            "workflow_id": 42,
            "opportunity_id": 100,
            "component_code": "var WorkflowUI = (props) => null;",
            "expected_version": 1,
        },
    )
    assert data["result"]["isError"] is False, data


@pytest.mark.django_db
def test_update_render_code_rejects_oversized(client, auth_user):
    """Size cap still enforced so no one accidentally uploads a minified
    bundle the size of the internet."""
    _, raw = auth_user
    huge = "function WorkflowUI(){return null;} /* " + ("x" * (512 * 1024 + 1)) + " */"
    data = _call_tool(
        client,
        raw,
        "workflow_update_render_code",
        {
            "workflow_id": 42,
            "opportunity_id": 100,
            "component_code": huge,
            "expected_version": 1,
        },
    )
    err = data["result"]["structuredContent"]["error"]
    assert err["code"] == "INVALID_JSX"
    assert "512" in err["message"]


@pytest.mark.django_db
def test_update_render_code_rejects_empty(client, auth_user):
    _, raw = auth_user
    data = _call_tool(
        client,
        raw,
        "workflow_update_render_code",
        {
            "workflow_id": 42,
            "opportunity_id": 100,
            "component_code": "   ",
            "expected_version": 1,
        },
    )
    assert data["result"]["structuredContent"]["error"]["code"] == "INVALID_JSX"


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_update_render_code_version_conflict(mock_wda_cls, client, auth_user):
    _, raw = auth_user
    mock_wda_cls.return_value.get_render_code.return_value = MagicMock(version=5)
    data = _call_tool(
        client,
        raw,
        "workflow_update_render_code",
        {
            "workflow_id": 42,
            "opportunity_id": 100,
            "component_code": VALID_JSX,
            "expected_version": 3,
        },
    )
    err = data["result"]["structuredContent"]["error"]
    assert err["code"] == "VERSION_CONFLICT"
    assert err["details"]["server_version"] == 5
    assert err["details"]["expected"] == 3


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_update_render_code_not_found(mock_wda_cls, client, auth_user):
    _, raw = auth_user
    mock_wda_cls.return_value.get_render_code.return_value = None
    data = _call_tool(
        client,
        raw,
        "workflow_update_render_code",
        {
            "workflow_id": 999,
            "opportunity_id": 100,
            "component_code": VALID_JSX,
            "expected_version": 1,
        },
    )
    assert data["result"]["structuredContent"]["error"]["code"] == "NOT_FOUND"


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_update_render_code_audits_version_transition(mock_wda_cls, client, auth_user):
    """The transport's audit hook should capture _version_before/_version_after."""
    from connect_labs.mcp.models import MCPAuditLog

    user, raw = auth_user
    mock_wda_cls.return_value.get_render_code.return_value = MagicMock(version=7)
    mock_wda_cls.return_value.save_render_code.return_value = MagicMock(version=8)

    _call_tool(
        client,
        raw,
        "workflow_update_render_code",
        {
            "workflow_id": 42,
            "opportunity_id": 100,
            "component_code": VALID_JSX,
            "expected_version": 7,
        },
    )
    log = MCPAuditLog.objects.get(user=user, tool_name="workflow_update_render_code")
    assert log.success is True
    assert log.is_write is True
    assert log.version_before == 7
    assert log.version_after == 8


# =============================================================================
# workflow_update_definition tests
# =============================================================================


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_update_definition_happy_path(mock_wda_cls, client, auth_user):
    _, raw = auth_user
    current = MagicMock(
        id=42,
        description="old desc",
        data={"version": 3, "config": {"a": 1}, "statuses": [{"key": "old"}], "name": "Old Name"},
    )
    current.name = "Old Name"
    mock_wda_cls.return_value.get_definition.return_value = current
    updated = MagicMock(
        data={"version": 4, "config": {"a": 1, "b": 2}, "statuses": [{"key": "new"}]},
    )
    mock_wda_cls.return_value.update_definition.return_value = updated

    data = _call_tool(
        client,
        raw,
        "workflow_update_definition",
        {
            "workflow_id": 42,
            "opportunity_id": 100,
            "patch": {"name": "New Name", "config": {"b": 2}, "statuses": [{"key": "new"}]},
            "expected_version": 3,
        },
    )
    assert data["result"]["isError"] is False, data
    content = data["result"]["structuredContent"]
    assert content["new_version"] == 4
    # Private _version_* keys must NOT leak to the client
    assert "_version_before" not in content
    assert "_version_after" not in content


@pytest.mark.django_db
def test_update_definition_rejects_unknown_patch_keys(client, auth_user):
    _, raw = auth_user
    data = _call_tool(
        client,
        raw,
        "workflow_update_definition",
        {"workflow_id": 42, "opportunity_id": 100, "patch": {"secret_field": "x"}, "expected_version": 1},
    )
    assert data["result"]["structuredContent"]["error"]["code"] == "INVALID_SCHEMA"


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_update_definition_sets_and_removes_page_keys(mock_wda_cls, client, auth_user):
    """A page's kind, slug and sources (workflow/page_mode.py) are set like any other key; null removes one."""
    _, raw = auth_user
    current = MagicMock(id=42, description="d", data={"version": 3, "name": "P", "config_reads": ["supply"]})
    current.name = "P"
    mock_wda_cls.return_value.get_definition.return_value = current
    mock_wda_cls.return_value.update_definition.return_value = MagicMock(data={"version": 4})
    sources = [{"alias": "review", "workflow": 8481, "read": "latest_run", "opportunity_id": 10113}]

    data = _call_tool(
        client,
        raw,
        "workflow_update_definition",
        {
            "workflow_id": 42,
            "opportunity_id": 100,
            "patch": {"kind": "page", "page": {"slug": "ops"}, "workflow_sources": sources, "config_reads": None},
            "expected_version": 3,
        },
    )

    assert data["result"]["isError"] is False, data
    call = mock_wda_cls.return_value.update_definition.call_args
    written = call.kwargs.get("data") or call.args[1]
    assert written["kind"] == "page" and written["page"] == {"slug": "ops"} and written["workflow_sources"] == sources
    assert "config_reads" not in written


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_update_definition_refuses_the_reserved_page_slug(mock_wda_cls, client, auth_user):
    """`/labs/p/<scope>/<key>/pages/` is the list of a scope's pages (workflow/page_manager.py)."""
    _, raw = auth_user
    data = _call_tool(
        client,
        raw,
        "workflow_update_definition",
        {"workflow_id": 42, "opportunity_id": 100, "patch": {"page": {"slug": "pages"}}, "expected_version": 3},
    )

    error = data["result"]["structuredContent"]["error"]
    assert error["code"] == "INVALID_SCHEMA" and "taken" in error["message"]
    mock_wda_cls.return_value.update_definition.assert_not_called()


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_update_definition_version_conflict(mock_wda_cls, client, auth_user):
    _, raw = auth_user
    mock_wda_cls.return_value.get_definition.return_value = MagicMock(
        data={"version": 7},
    )
    data = _call_tool(
        client,
        raw,
        "workflow_update_definition",
        {"workflow_id": 42, "opportunity_id": 100, "patch": {"name": "X"}, "expected_version": 3},
    )
    err = data["result"]["structuredContent"]["error"]
    assert err["code"] == "VERSION_CONFLICT"
    assert err["details"]["server_version"] == 7


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_update_definition_not_found(mock_wda_cls, client, auth_user):
    _, raw = auth_user
    mock_wda_cls.return_value.get_definition.return_value = None
    data = _call_tool(
        client,
        raw,
        "workflow_update_definition",
        {"workflow_id": 999, "opportunity_id": 100, "patch": {"name": "X"}, "expected_version": 1},
    )
    assert data["result"]["structuredContent"]["error"]["code"] == "NOT_FOUND"


# =============================================================================
# workflow_create_from_template tests
# =============================================================================


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows._create_workflow_from_template")
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_create_from_template_happy_path(mock_wda_cls, mock_create, client, auth_user):
    _, raw = auth_user
    mock_def = MagicMock(id=101, description="", data={"name": "Perf Review", "version": 1})
    mock_def.name = "Perf Review"
    mock_render = MagicMock(version=1)
    mock_create.return_value = (mock_def, mock_render, None)

    data = _call_tool(
        client,
        raw,
        "workflow_create_from_template",
        {"template_key": "performance_review", "opportunity_id": 100},
    )
    assert data["result"]["isError"] is False, data
    content = data["result"]["structuredContent"]
    assert content["workflow_id"] == 101
    assert content["render_code_version"] == 1
    assert content["pipeline_id"] is None
    assert "_version_before" not in content
    assert "_version_after" not in content


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows._create_workflow_from_template")
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_create_from_template_with_name_override(mock_wda_cls, mock_create, client, auth_user):
    _, raw = auth_user
    mock_def = MagicMock(id=101, description="", data={"name": "Original Name", "version": 1})
    mock_def.name = "Original Name"
    mock_render = MagicMock(version=1)
    mock_create.return_value = (mock_def, mock_render, None)

    data = _call_tool(
        client,
        raw,
        "workflow_create_from_template",
        {"template_key": "performance_review", "opportunity_id": 100, "name": "My Custom Name"},
    )
    assert data["result"]["isError"] is False, data
    # update_definition should have been called to apply the name override
    mock_wda_cls.return_value.update_definition.assert_called_once()
    call_kwargs = mock_wda_cls.return_value.update_definition.call_args[1]
    assert call_kwargs["data"]["name"] == "My Custom Name"


@pytest.mark.django_db
def test_create_from_template_unknown_template(client, auth_user):
    """With no mocks, the real create_workflow_from_template raises ValueError for
    an unknown template key which we map to NOT_FOUND."""
    _, raw = auth_user
    data = _call_tool(
        client,
        raw,
        "workflow_create_from_template",
        {"template_key": "nonexistent-template-xyz", "opportunity_id": 100},
    )
    err = data["result"]["structuredContent"]["error"]
    assert err["code"] in ("NOT_FOUND", "UPSTREAM_ERROR")


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows._create_workflow_from_template")
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_create_from_template_program_owned(mock_wda_cls, mock_create, client, auth_user):
    """program_id ownership: the DAO is scoped to the program (no owning opp) and
    program_id is threaded into the template factory."""
    _, raw = auth_user
    mock_def = MagicMock(id=201, description="", data={"name": "Program Report", "version": 1})
    mock_def.name = "Program Report"
    mock_render = MagicMock(version=1)
    mock_create.return_value = (mock_def, mock_render, None)

    data = _call_tool(
        client,
        raw,
        "workflow_create_from_template",
        {"template_key": "program_admin_report", "program_id": 176},
    )
    assert data["result"]["isError"] is False, data
    content = data["result"]["structuredContent"]
    assert content["workflow_id"] == 201
    assert content["program_id"] == 176

    # DAO scoped to the program, no owning opportunity.
    ctor_kwargs = mock_wda_cls.call_args.kwargs
    assert ctor_kwargs["program_id"] == 176
    assert ctor_kwargs["opportunity_id"] is None
    # program_id threaded through to the factory.
    assert mock_create.call_args.kwargs["program_id"] == 176


@pytest.mark.django_db
def test_create_from_template_rejects_no_owner(client, auth_user):
    _, raw = auth_user
    data = _call_tool(
        client,
        raw,
        "workflow_create_from_template",
        {"template_key": "performance_review"},
    )
    err = data["result"]["structuredContent"]["error"]
    assert err["code"] == "INVALID_SCHEMA"


@pytest.mark.django_db
def test_create_from_template_rejects_both_owners(client, auth_user):
    _, raw = auth_user
    data = _call_tool(
        client,
        raw,
        "workflow_create_from_template",
        {"template_key": "performance_review", "opportunity_id": 100, "program_id": 176},
    )
    err = data["result"]["structuredContent"]["error"]
    assert err["code"] == "INVALID_SCHEMA"


# =============================================================================
# workflow_create (from scratch) tests
# =============================================================================


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_workflow_create_blank(mock_wda_cls, client, auth_user):
    """name + opportunity_id only → valid blank workflow, defaults applied,
    no render_code persisted."""
    _, raw = auth_user
    mock_wda_cls.return_value.create_definition.return_value = MagicMock(id=501)

    data = _call_tool(
        client,
        raw,
        "workflow_create",
        {"opportunity_id": 100, "name": "From Scratch"},
    )
    assert data["result"]["isError"] is False, data
    content = data["result"]["structuredContent"]
    assert content["workflow_id"] == 501
    assert content["render_code_version"] is None
    assert content["opportunity_ids"] == []
    assert "_version_before" not in content
    assert "_version_after" not in content

    # create_definition called with name + description only — optional fields
    # omitted so create_definition's own defaults apply.
    call_kwargs = mock_wda_cls.return_value.create_definition.call_args.kwargs
    assert call_kwargs["name"] == "From Scratch"
    assert "statuses" not in call_kwargs
    assert "config" not in call_kwargs
    assert "pipeline_sources" not in call_kwargs
    # No render_code → save_render_code never called.
    mock_wda_cls.return_value.save_render_code.assert_not_called()


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_workflow_create_with_full_payload(mock_wda_cls, client, auth_user):
    """statuses / config / pipeline_sources / render_code all authored in one call."""
    _, raw = auth_user
    mock_wda_cls.return_value.create_definition.return_value = MagicMock(id=502)
    mock_wda_cls.return_value.save_render_code.return_value = MagicMock(version=1)

    data = _call_tool(
        client,
        raw,
        "workflow_create",
        {
            "opportunity_id": 100,
            "name": "Full",
            "description": "desc",
            "statuses": [{"id": "open", "label": "Open"}],
            "config": {"showFilters": False},
            "pipeline_sources": [{"pipeline_id": 7, "alias": "data"}],
            "render_code": VALID_JSX,
        },
    )
    assert data["result"]["isError"] is False, data
    content = data["result"]["structuredContent"]
    assert content["workflow_id"] == 502
    assert content["render_code_version"] == 1

    call_kwargs = mock_wda_cls.return_value.create_definition.call_args.kwargs
    assert call_kwargs["description"] == "desc"
    assert call_kwargs["statuses"] == [{"id": "open", "label": "Open"}]
    assert call_kwargs["config"] == {"showFilters": False}
    assert call_kwargs["pipeline_sources"] == [{"pipeline_id": 7, "alias": "data"}]

    save_kwargs = mock_wda_cls.return_value.save_render_code.call_args.kwargs
    assert save_kwargs["definition_id"] == 502
    assert save_kwargs["component_code"] == VALID_JSX
    assert save_kwargs["version"] == 1


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_workflow_create_rejects_empty_render_code(mock_wda_cls, client, auth_user):
    """Empty render_code is rejected before any write."""
    _, raw = auth_user
    data = _call_tool(
        client,
        raw,
        "workflow_create",
        {"opportunity_id": 100, "name": "X", "render_code": "   "},
    )
    assert data["result"]["structuredContent"]["error"]["code"] == "INVALID_JSX"
    mock_wda_cls.return_value.create_definition.assert_not_called()


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_workflow_create_rejects_oversized_render_code(mock_wda_cls, client, auth_user):
    """Oversized render_code is rejected before any write."""
    _, raw = auth_user
    huge = "function WorkflowUI(){return null;} /* " + ("x" * (512 * 1024 + 1)) + " */"
    data = _call_tool(
        client,
        raw,
        "workflow_create",
        {"opportunity_id": 100, "name": "X", "render_code": huge},
    )
    err = data["result"]["structuredContent"]["error"]
    assert err["code"] == "INVALID_JSX"
    assert "512" in err["message"]
    mock_wda_cls.return_value.create_definition.assert_not_called()


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.fetch_user_organization_data")
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_workflow_create_validates_opportunity_ids(mock_wda_cls, mock_fetch, client, auth_user):
    """opportunity_ids must all be in the caller's access — mirrors the other tools."""
    _, raw = auth_user
    mock_fetch.return_value = {"opportunities": [{"id": 100}]}

    data = _call_tool(
        client,
        raw,
        "workflow_create",
        {"opportunity_id": 100, "name": "X", "opportunity_ids": [100, 999]},
    )
    err = data["result"]["structuredContent"]["error"]
    assert err["code"] == "PERMISSION_DENIED"
    assert err["details"]["invalid_opportunity_ids"] == [999]
    mock_wda_cls.return_value.create_definition.assert_not_called()


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.fetch_user_organization_data")
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_workflow_create_forwards_valid_opportunity_ids(mock_wda_cls, mock_fetch, client, auth_user):
    """Valid multi-opp ids are de-duped and forwarded to create_definition."""
    _, raw = auth_user
    mock_fetch.return_value = {"opportunities": [{"id": 100}, {"id": 200}]}
    mock_wda_cls.return_value.create_definition.return_value = MagicMock(id=503)

    data = _call_tool(
        client,
        raw,
        "workflow_create",
        {"opportunity_id": 100, "name": "X", "opportunity_ids": [100, 200, 100]},
    )
    assert data["result"]["isError"] is False, data
    assert data["result"]["structuredContent"]["opportunity_ids"] == [100, 200]
    call_kwargs = mock_wda_cls.return_value.create_definition.call_args.kwargs
    assert call_kwargs["opportunity_ids"] == [100, 200]


@pytest.mark.django_db
def test_workflow_create_rejects_user_without_connect_token(client, db):
    user = User.objects.create(username="create-no-connect")
    _, raw = mint_token(user, name="t")
    data = _call_tool(client, raw, "workflow_create", {"opportunity_id": 1, "name": "X"})
    assert data["result"]["structuredContent"]["error"]["code"] == "PERMISSION_DENIED"


# =============================================================================
# workflow_authoring_guide tests
# =============================================================================


@pytest.mark.django_db
def test_workflow_authoring_guide_returns_reference(client, auth_user):
    """Returns the current WORKFLOW_REFERENCE.md contents with a byte length."""
    _, raw = auth_user
    data = _call_tool(client, raw, "workflow_authoring_guide", {})
    assert data["result"]["isError"] is False, data
    content = data["result"]["structuredContent"]
    # Anchor on stable headings the reference is guaranteed to carry.
    assert "Render Code Contract" in content["content"]
    assert content["byte_length"] == len(content["content"].encode("utf-8"))
    assert content["byte_length"] > 1000


# =============================================================================
# workflow_clone tests
# =============================================================================


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_workflow_clone_happy_path(mock_wda_cls, client, auth_user):
    _, raw = auth_user
    src = MagicMock()
    dst = MagicMock()
    mock_wda_cls.side_effect = [src, dst]

    source_def = MagicMock(
        id=1,
        description="orig",
        data={
            "version": 5,
            "config": {},
            "statuses": [],
            "pipeline_sources": [],
            "opportunity_ids": [],
            "is_template": True,
            "template_scope": "global",
        },
    )
    source_def.name = "Template WF"
    src.get_definition.return_value = source_def
    src.get_render_code.return_value = MagicMock(
        component_code="function WorkflowUI(){}",
        version=3,
    )

    dst.create_definition.return_value = MagicMock(id=42)
    dst.save_render_code.return_value = MagicMock(version=1)

    data = _call_tool(
        client,
        raw,
        "workflow_clone",
        {
            "source_workflow_id": 1,
            "source_opportunity_id": 10,
            "target_opportunity_id": 20,
            "new_name": "My Copy",
        },
    )
    assert data["result"]["isError"] is False, data
    content = data["result"]["structuredContent"]
    assert content["new_workflow_id"] == 42
    assert content["name"] == "My Copy"
    assert content["render_code_version"] == 1

    # Template flags must have been stripped — create_definition receives
    # explicit kwargs (statuses, config, etc.), not a raw data dict.
    create_call = dst.create_definition.call_args
    assert create_call.kwargs["name"] == "My Copy"
    # is_template and template_scope must NOT be forwarded as kwargs
    assert "is_template" not in create_call.kwargs
    assert "template_scope" not in create_call.kwargs


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_workflow_clone_without_new_name_uses_copy_suffix(mock_wda_cls, client, auth_user):
    _, raw = auth_user
    src, dst = MagicMock(), MagicMock()
    mock_wda_cls.side_effect = [src, dst]
    source_def = MagicMock(
        id=1,
        description="",
        data={
            "version": 1,
            "statuses": [],
            "config": {},
            "pipeline_sources": [],
            "opportunity_ids": [],
        },
    )
    source_def.name = "Original"
    src.get_definition.return_value = source_def
    src.get_render_code.return_value = None
    dst.create_definition.return_value = MagicMock(id=99)

    data = _call_tool(
        client,
        raw,
        "workflow_clone",
        {
            "source_workflow_id": 1,
            "source_opportunity_id": 10,
            "target_opportunity_id": 20,
        },
    )
    content = data["result"]["structuredContent"]
    assert content["name"] == "Original (copy)"
    assert content["render_code_version"] is None


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_workflow_clone_source_not_found(mock_wda_cls, client, auth_user):
    _, raw = auth_user
    src = MagicMock()
    mock_wda_cls.return_value = src
    src.get_definition.return_value = None

    data = _call_tool(
        client,
        raw,
        "workflow_clone",
        {
            "source_workflow_id": 999,
            "source_opportunity_id": 10,
            "target_opportunity_id": 20,
        },
    )
    assert data["result"]["structuredContent"]["error"]["code"] == "NOT_FOUND"


# =============================================================================
# workflow_set_template_flag tests
# =============================================================================


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_set_template_flag_org_scope_non_admin_ok(mock_wda_cls, client, auth_user):
    _, raw = auth_user
    current = MagicMock(data={"version": 1})
    mock_wda_cls.return_value.get_definition.return_value = current

    data = _call_tool(
        client,
        raw,
        "workflow_set_template_flag",
        {
            "workflow_id": 42,
            "opportunity_id": 100,
            "is_template": True,
            "template_scope": "org:7",
        },
    )
    assert data["result"]["isError"] is False
    content = data["result"]["structuredContent"]
    assert content["is_template"] is True
    assert content["template_scope"] == "org:7"


@pytest.mark.django_db
def test_set_template_flag_global_rejected_for_non_admin(client, auth_user):
    user, raw = auth_user
    assert user.is_staff is False
    data = _call_tool(
        client,
        raw,
        "workflow_set_template_flag",
        {
            "workflow_id": 42,
            "opportunity_id": 100,
            "is_template": True,
            "template_scope": "global",
        },
    )
    assert data["result"]["structuredContent"]["error"]["code"] == "PERMISSION_DENIED"


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_set_template_flag_global_accepted_for_admin(mock_wda_cls, client, db):
    from datetime import timedelta

    from django.utils import timezone

    from connect_labs.labs.models import UserConnectToken
    from connect_labs.users.models import User

    admin = User.objects.create(username="admin-user", is_staff=True)
    _, raw = mint_token(admin, name="t")
    UserConnectToken.objects.create(
        user=admin,
        access_token="ok",
        expires_at=timezone.now() + timedelta(hours=1),
    )
    mock_wda_cls.return_value.get_definition.return_value = MagicMock(data={"version": 1})

    data = _call_tool(
        client,
        raw,
        "workflow_set_template_flag",
        {
            "workflow_id": 42,
            "opportunity_id": 100,
            "is_template": True,
            "template_scope": "global",
        },
    )
    assert data["result"]["isError"] is False


@pytest.mark.django_db
def test_set_template_flag_invalid_scope_string(client, auth_user):
    _, raw = auth_user
    data = _call_tool(
        client,
        raw,
        "workflow_set_template_flag",
        {
            "workflow_id": 42,
            "opportunity_id": 100,
            "is_template": True,
            "template_scope": "group:7",
        },
    )
    assert data["result"]["structuredContent"]["error"]["code"] == "INVALID_SCHEMA"


@pytest.mark.django_db
def test_set_template_flag_missing_scope_when_flagging(client, auth_user):
    _, raw = auth_user
    data = _call_tool(
        client,
        raw,
        "workflow_set_template_flag",
        {"workflow_id": 42, "opportunity_id": 100, "is_template": True},
    )
    err = data["result"]["structuredContent"]["error"]
    assert err["code"] == "INVALID_SCHEMA"
    assert "template_scope is required" in err["message"]


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_set_template_flag_unmark(mock_wda_cls, client, auth_user):
    _, raw = auth_user
    current = MagicMock(data={"version": 1, "is_template": True, "template_scope": "org:7"})
    mock_wda_cls.return_value.get_definition.return_value = current

    data = _call_tool(
        client,
        raw,
        "workflow_set_template_flag",
        {"workflow_id": 42, "opportunity_id": 100, "is_template": False},
    )
    assert data["result"]["isError"] is False
    # update_definition was called with a data dict missing the template keys
    call_kwargs = mock_wda_cls.return_value.update_definition.call_args.kwargs
    assert "is_template" not in call_kwargs["data"]
    assert "template_scope" not in call_kwargs["data"]


# --- workflow_update_opportunity_ids ------------------------------------------


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.fetch_user_organization_data")
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_update_opportunity_ids_happy_path(mock_wda_cls, mock_fetch, client, auth_user):
    """Happy path: all opps are in caller's access, update succeeds, version bumps."""
    _, raw = auth_user
    mock_fetch.return_value = {
        "opportunities": [{"id": 100}, {"id": 200}, {"id": 300}],
    }
    current = MagicMock(data={"version": 3, "name": "Perf", "statuses": [{"id": "x"}]})
    updated = MagicMock(
        data={"version": 4, "name": "Perf", "statuses": [{"id": "x"}], "opportunity_ids": [100, 200, 300]}
    )
    mock_wda_cls.return_value.get_definition.return_value = current
    mock_wda_cls.return_value.update_definition.return_value = updated

    data = _call_tool(
        client,
        raw,
        "workflow_update_opportunity_ids",
        {
            "workflow_id": 42,
            "opportunity_id": 100,
            "opportunity_ids": [100, 200, 300],
            "expected_version": 3,
        },
    )
    assert data["result"]["isError"] is False, data
    content = data["result"]["structuredContent"]
    assert content["workflow_id"] == 42
    assert content["opportunity_ids"] == [100, 200, 300]
    assert content["new_version"] == 4

    # update_definition received the merged data — other fields preserved, version bumped.
    call_kwargs = mock_wda_cls.return_value.update_definition.call_args.kwargs
    assert call_kwargs["data"]["opportunity_ids"] == [100, 200, 300]
    assert call_kwargs["data"]["name"] == "Perf"  # preserved
    assert call_kwargs["data"]["version"] == 4


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.fetch_user_organization_data")
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_update_opportunity_ids_rejects_ids_outside_user_access(mock_wda_cls, mock_fetch, client, auth_user):
    """If any id isn't in the caller's access, reject with PERMISSION_DENIED."""
    _, raw = auth_user
    mock_fetch.return_value = {"opportunities": [{"id": 100}, {"id": 200}]}

    data = _call_tool(
        client,
        raw,
        "workflow_update_opportunity_ids",
        {
            "workflow_id": 42,
            "opportunity_id": 100,
            "opportunity_ids": [100, 999],  # 999 not in user's access
            "expected_version": 3,
        },
    )
    err = data["result"]["structuredContent"]["error"]
    assert err["code"] == "PERMISSION_DENIED"
    assert err["details"]["invalid_opportunity_ids"] == [999]
    # Did not touch the DB.
    mock_wda_cls.return_value.update_definition.assert_not_called()


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.fetch_user_organization_data")
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_update_opportunity_ids_accepts_visible_labs_only_opps(mock_wda_cls, mock_fetch, client, auth_user):
    """Labs-only synthetic opps visible to the caller pass validation even though
    production Connect has never heard of them — the validator unions the registry
    (mirroring labs_context's merge). Without this, a synthetic cohort can't be
    attached to a multi-opp workflow via the MCP at all."""
    from connect_labs.labs.synthetic.models import SyntheticOpportunity

    user, raw = auth_user
    user.view_synthetic_opps = True
    user.email = "ace@dimagi-ai.com"
    user.save()
    for oid in (10042, 10016):
        SyntheticOpportunity.objects.create(
            opportunity_id=oid,
            label=f"[Synthetic] {oid}",
            labs_only=True,
            enabled=True,
            gdrive_folder_id="f",
            allowed_domains=["@dimagi.com", "@dimagi-ai.com"],
        )
    # Prod knows only 100; the labs-only ids come from the registry.
    mock_fetch.return_value = {"opportunities": [{"id": 100}]}
    current = MagicMock(data={"version": 3, "name": "KMC", "statuses": []})
    updated = MagicMock(data={"version": 4, "name": "KMC", "statuses": [], "opportunity_ids": [10042, 10016]})
    mock_wda_cls.return_value.get_definition.return_value = current
    mock_wda_cls.return_value.update_definition.return_value = updated

    data = _call_tool(
        client,
        raw,
        "workflow_update_opportunity_ids",
        {
            "workflow_id": 42,
            "opportunity_id": 10042,
            "opportunity_ids": [10042, 10016],
            "expected_version": 3,
        },
    )
    assert data["result"]["isError"] is False, data
    assert data["result"]["structuredContent"]["opportunity_ids"] == [10042, 10016]


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.fetch_user_organization_data")
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_update_opportunity_ids_empty_list_skips_validation(mock_wda_cls, mock_fetch, client, auth_user):
    """An empty list is allowed (revert to single-opp) and doesn't need access validation."""
    _, raw = auth_user
    current = MagicMock(data={"version": 1, "name": "Perf"})
    updated = MagicMock(data={"version": 2, "name": "Perf", "opportunity_ids": []})
    mock_wda_cls.return_value.get_definition.return_value = current
    mock_wda_cls.return_value.update_definition.return_value = updated

    data = _call_tool(
        client,
        raw,
        "workflow_update_opportunity_ids",
        {
            "workflow_id": 42,
            "opportunity_id": 100,
            "opportunity_ids": [],
            "expected_version": 1,
        },
    )
    assert data["result"]["isError"] is False, data
    assert data["result"]["structuredContent"]["opportunity_ids"] == []
    mock_fetch.assert_not_called()  # no validation call for empty list


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.fetch_user_organization_data")
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_update_opportunity_ids_dedupes(mock_wda_cls, mock_fetch, client, auth_user):
    """Duplicate ids are collapsed while preserving first-seen order."""
    _, raw = auth_user
    mock_fetch.return_value = {"opportunities": [{"id": 100}, {"id": 200}]}
    current = MagicMock(data={"version": 1, "name": "Perf"})
    updated = MagicMock(data={"version": 2, "name": "Perf", "opportunity_ids": [100, 200]})
    mock_wda_cls.return_value.get_definition.return_value = current
    mock_wda_cls.return_value.update_definition.return_value = updated

    data = _call_tool(
        client,
        raw,
        "workflow_update_opportunity_ids",
        {
            "workflow_id": 42,
            "opportunity_id": 100,
            "opportunity_ids": [100, 200, 100, 200],
            "expected_version": 1,
        },
    )
    assert data["result"]["isError"] is False, data
    call_kwargs = mock_wda_cls.return_value.update_definition.call_args.kwargs
    assert call_kwargs["data"]["opportunity_ids"] == [100, 200]


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.fetch_user_organization_data")
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_update_opportunity_ids_version_conflict(mock_wda_cls, mock_fetch, client, auth_user):
    """expected_version mismatch produces VERSION_CONFLICT."""
    _, raw = auth_user
    mock_fetch.return_value = {"opportunities": [{"id": 100}]}
    current = MagicMock(data={"version": 5, "name": "Perf"})
    mock_wda_cls.return_value.get_definition.return_value = current

    data = _call_tool(
        client,
        raw,
        "workflow_update_opportunity_ids",
        {
            "workflow_id": 42,
            "opportunity_id": 100,
            "opportunity_ids": [100],
            "expected_version": 3,
        },
    )
    err = data["result"]["structuredContent"]["error"]
    assert err["code"] == "VERSION_CONFLICT"
    mock_wda_cls.return_value.update_definition.assert_not_called()


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.fetch_user_organization_data")
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_update_opportunity_ids_not_found(mock_wda_cls, mock_fetch, client, auth_user):
    """Missing workflow → NOT_FOUND."""
    _, raw = auth_user
    mock_fetch.return_value = {"opportunities": [{"id": 100}]}
    mock_wda_cls.return_value.get_definition.return_value = None

    data = _call_tool(
        client,
        raw,
        "workflow_update_opportunity_ids",
        {
            "workflow_id": 999,
            "opportunity_id": 100,
            "opportunity_ids": [100],
            "expected_version": 1,
        },
    )
    err = data["result"]["structuredContent"]["error"]
    assert err["code"] == "NOT_FOUND"


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.fetch_user_organization_data")
def test_update_opportunity_ids_upstream_failure_blocks_write(mock_fetch, client, auth_user):
    """If we can't fetch the user's opportunities, we must refuse to validate rather than persist blindly."""
    _, raw = auth_user
    mock_fetch.return_value = None

    data = _call_tool(
        client,
        raw,
        "workflow_update_opportunity_ids",
        {
            "workflow_id": 42,
            "opportunity_id": 100,
            "opportunity_ids": [100, 200],
            "expected_version": 1,
        },
    )
    err = data["result"]["structuredContent"]["error"]
    assert err["code"] == "UPSTREAM_ERROR"


# --- workflow_get include_render_code ---------------------------------------


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.PipelineDataAccess")
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_workflow_get_omits_render_code_when_requested(mock_wda_cls, mock_pda_cls, client, auth_user):
    """include_render_code=false keeps render_code_version but drops the
    component_code string. Saves ~20 KB per call when the caller only wants
    metadata."""
    _, raw = auth_user
    mock_def = MagicMock(data={"pipeline_sources": []})
    mock_def.id = 1
    mock_def.name = "WF"
    mock_def.description = "d"
    mock_def.template_type = "performance_review"
    mock_wda_cls.return_value.get_definition.return_value = mock_def

    mock_rc = MagicMock()
    mock_rc.component_code = "function WorkflowUI(){}"
    mock_rc.version = 5
    mock_wda_cls.return_value.get_render_code.return_value = mock_rc
    mock_pda_cls.return_value.get_definition.return_value = None

    data = _call_tool(
        client,
        raw,
        "workflow_get",
        {"workflow_id": 1, "opportunity_id": 100, "include_render_code": False},
    )
    assert data["result"]["isError"] is False, data
    content = data["result"]["structuredContent"]
    assert "render_code" not in content
    assert content["render_code_version"] == 5


# --- workflow_create_from_template with opportunity_ids ---------------------


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.fetch_user_organization_data")
@patch("connect_labs.mcp.tools.workflows._create_workflow_from_template")
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_create_from_template_forwards_opportunity_ids(mock_wda_cls, mock_create, mock_fetch, client, auth_user):
    """opportunity_ids validation mirrors workflow_update_opportunity_ids —
    each id must be in the caller's access."""
    _, raw = auth_user
    mock_fetch.return_value = {"opportunities": [{"id": 100}, {"id": 200}, {"id": 300}]}
    mock_def = MagicMock(id=42, name="N", data={"name": "N"})
    mock_render = MagicMock(version=1)
    mock_create.return_value = (mock_def, mock_render, None)

    data = _call_tool(
        client,
        raw,
        "workflow_create_from_template",
        {
            "template_key": "performance_review",
            "opportunity_id": 100,
            "opportunity_ids": [100, 200, 300],
        },
    )
    assert data["result"]["isError"] is False, data
    # cleaned list was forwarded to create_workflow_from_template
    kwargs = mock_create.call_args.kwargs
    assert kwargs["opportunity_ids"] == [100, 200, 300]
    assert data["result"]["structuredContent"]["opportunity_ids"] == [100, 200, 300]


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.fetch_user_organization_data")
def test_create_from_template_rejects_unauthorized_opportunity_ids(mock_fetch, client, auth_user):
    _, raw = auth_user
    mock_fetch.return_value = {"opportunities": [{"id": 100}]}
    data = _call_tool(
        client,
        raw,
        "workflow_create_from_template",
        {
            "template_key": "performance_review",
            "opportunity_id": 100,
            "opportunity_ids": [100, 999],
        },
    )
    err = data["result"]["structuredContent"]["error"]
    assert err["code"] == "PERMISSION_DENIED"
    assert err["details"]["invalid_opportunity_ids"] == [999]


# --- workflow_patch_render_code ---------------------------------------------


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_patch_render_code_applies_unique_match(mock_wda_cls, client, auth_user):
    """Unique search → the patch is applied and version bumps."""
    _, raw = auth_user
    mock_rc = MagicMock()
    mock_rc.component_code = "function WorkflowUI(){ var x = 1; return x; }"
    mock_rc.version = 3
    mock_wda_cls.return_value.get_render_code.return_value = mock_rc
    mock_wda_cls.return_value.save_render_code.return_value = MagicMock(version=4)

    data = _call_tool(
        client,
        raw,
        "workflow_patch_render_code",
        {
            "workflow_id": 1,
            "opportunity_id": 100,
            "search": "var x = 1;",
            "replace": "var x = 42;",
            "expected_version": 3,
        },
    )
    assert data["result"]["isError"] is False, data
    call_kwargs = mock_wda_cls.return_value.save_render_code.call_args.kwargs
    assert "var x = 42;" in call_kwargs["component_code"]


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_patch_render_code_refuses_ambiguous_match(mock_wda_cls, client, auth_user):
    """Search string matching >1 times must be refused — we don't guess
    which occurrence the caller meant."""
    _, raw = auth_user
    mock_rc = MagicMock()
    mock_rc.component_code = "var x; var x;"
    mock_rc.version = 1
    mock_wda_cls.return_value.get_render_code.return_value = mock_rc

    data = _call_tool(
        client,
        raw,
        "workflow_patch_render_code",
        {
            "workflow_id": 1,
            "opportunity_id": 100,
            "search": "var x;",
            "replace": "var y;",
            "expected_version": 1,
        },
    )
    err = data["result"]["structuredContent"]["error"]
    assert err["code"] == "INVALID_JSX"
    assert err["details"]["occurrences"] == 2


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_patch_render_code_zero_matches_is_not_found(mock_wda_cls, client, auth_user):
    _, raw = auth_user
    mock_rc = MagicMock()
    mock_rc.component_code = "function WorkflowUI(){}"
    mock_rc.version = 1
    mock_wda_cls.return_value.get_render_code.return_value = mock_rc

    data = _call_tool(
        client,
        raw,
        "workflow_patch_render_code",
        {
            "workflow_id": 1,
            "opportunity_id": 100,
            "search": "nonexistent",
            "replace": "anything",
            "expected_version": 1,
        },
    )
    err = data["result"]["structuredContent"]["error"]
    assert err["code"] == "NOT_FOUND"


# --- workflow_delete --------------------------------------------------------


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_workflow_delete_returns_counts(mock_wda_cls, client, auth_user):
    _, raw = auth_user
    mock_wda_cls.return_value.get_definition.return_value = MagicMock(id=42)
    mock_wda_cls.return_value.delete_definition.return_value = {
        "definition": 1,
        "render_code": 1,
        "runs": 0,
        "audit_sessions": 0,
        "chat_history": 0,
    }
    data = _call_tool(
        client,
        raw,
        "workflow_delete",
        {"workflow_id": 42, "opportunity_id": 100},
    )
    assert data["result"]["isError"] is False, data
    content = data["result"]["structuredContent"]
    assert content["deleted"]["definition"] == 1
    mock_wda_cls.return_value.delete_definition.assert_called_once_with(42, delete_linked=False)


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_workflow_delete_cascade_with_delete_linked(mock_wda_cls, client, auth_user):
    _, raw = auth_user
    mock_wda_cls.return_value.get_definition.return_value = MagicMock(id=42)
    mock_wda_cls.return_value.delete_definition.return_value = {
        "definition": 1,
        "render_code": 1,
        "runs": 3,
        "audit_sessions": 2,
        "chat_history": 1,
    }
    data = _call_tool(
        client,
        raw,
        "workflow_delete",
        {"workflow_id": 42, "opportunity_id": 100, "delete_linked": True},
    )
    assert data["result"]["isError"] is False
    mock_wda_cls.return_value.delete_definition.assert_called_once_with(42, delete_linked=True)


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_workflow_delete_not_found(mock_wda_cls, client, auth_user):
    _, raw = auth_user
    mock_wda_cls.return_value.get_definition.return_value = None
    data = _call_tool(
        client,
        raw,
        "workflow_delete",
        {"workflow_id": 999, "opportunity_id": 100},
    )
    err = data["result"]["structuredContent"]["error"]
    assert err["code"] == "NOT_FOUND"


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_workflow_remove_pipeline_source_returns_updated_sources(mock_wda_cls, client, auth_user):
    _, raw = auth_user
    mock_wda_cls.return_value.remove_pipeline_source.return_value = MagicMock(
        pipeline_sources=[{"pipeline_id": 12897, "alias": "approved_visits"}]
    )
    data = _call_tool(
        client,
        raw,
        "workflow_remove_pipeline_source",
        {"workflow_id": 13003, "program_id": 217, "alias": "hsd_visits"},
    )
    assert data["result"]["isError"] is False, data
    content = data["result"]["structuredContent"]
    assert content["alias"] == "hsd_visits"
    assert content["pipeline_sources"] == [{"pipeline_id": 12897, "alias": "approved_visits"}]
    mock_wda_cls.return_value.remove_pipeline_source.assert_called_once_with(13003, "hsd_visits")


@pytest.mark.django_db
def test_workflow_remove_pipeline_source_rejects_missing_scope(client, auth_user):
    _, raw = auth_user
    data = _call_tool(client, raw, "workflow_remove_pipeline_source", {"workflow_id": 42, "alias": "hsd_visits"})
    assert data["result"]["structuredContent"]["error"]["code"] == "INVALID_SCHEMA"


@pytest.mark.django_db
def test_workflow_remove_pipeline_source_rejects_both_scopes(client, auth_user):
    _, raw = auth_user
    data = _call_tool(
        client,
        raw,
        "workflow_remove_pipeline_source",
        {"workflow_id": 42, "opportunity_id": 1, "program_id": 2, "alias": "hsd_visits"},
    )
    assert data["result"]["structuredContent"]["error"]["code"] == "INVALID_SCHEMA"


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_workflow_remove_pipeline_source_not_found(mock_wda_cls, client, auth_user):
    _, raw = auth_user
    mock_wda_cls.return_value.remove_pipeline_source.return_value = None
    data = _call_tool(
        client,
        raw,
        "workflow_remove_pipeline_source",
        {"workflow_id": 999, "opportunity_id": 100, "alias": "hsd_visits"},
    )
    err = data["result"]["structuredContent"]["error"]
    assert err["code"] == "NOT_FOUND"


# ── workflow_sync_from_deployed_template ─────────────────────────────────────
#
# The gap: merging and deploying a render change updates NO existing workflow.
# Every dashboard keeps serving the render_code saved on its own row, so shipped
# work sits inert. Found live — workflow 5456 was running a render ~528 lines
# behind main, with a broken N-series tab whose fix had merged hours earlier.


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_sync_from_deployed_template_writes_the_shipped_render(mock_wda_cls, client, auth_user):
    _, raw = auth_user
    wda = mock_wda_cls.return_value
    wda.get_definition.return_value = MagicMock(template_type="kmc_programme_metrics", name="KMC Demo")
    wda.get_render_code.return_value = MagicMock(version=5, component_code="OLD RENDER")
    wda.save_render_code.return_value = MagicMock(version=6)

    with patch(
        "connect_labs.workflow.templates.get_template",
        return_value={"render_code": VALID_JSX},
    ):
        data = _call_tool(
            client,
            raw,
            "workflow_sync_from_deployed_template",
            {"workflow_id": 5456, "opportunity_id": 10042, "expected_version": 5},
        )

    assert data["result"]["isError"] is False, data
    content = data["result"]["structuredContent"]
    assert content["new_version"] == 6
    assert content["template_key"] == "kmc_programme_metrics"
    assert content["identical"] is False

    # The version must ADVANCE. sync_template_render_code_api -- the Django view
    # this replaces -- passed version=1 on every save, resetting the counter that
    # every other writer here uses for optimistic concurrency.
    assert wda.save_render_code.call_args.kwargs["version"] == 6
    assert wda.save_render_code.call_args.kwargs["component_code"] == VALID_JSX


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_sync_from_deployed_template_dry_run_writes_nothing(mock_wda_cls, client, auth_user):
    _, raw = auth_user
    wda = mock_wda_cls.return_value
    wda.get_definition.return_value = MagicMock(template_type="kmc_programme_metrics", name="KMC Demo")
    wda.get_render_code.return_value = MagicMock(version=5, component_code="OLD RENDER")

    with patch("connect_labs.workflow.templates.get_template", return_value={"render_code": VALID_JSX}):
        data = _call_tool(
            client,
            raw,
            "workflow_sync_from_deployed_template",
            {"workflow_id": 5456, "opportunity_id": 10042, "expected_version": 5, "dry_run": True},
        )

    assert data["result"]["isError"] is False, data
    assert data["result"]["structuredContent"]["dry_run"] is True
    wda.save_render_code.assert_not_called()


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_sync_from_deployed_template_is_a_noop_when_already_current(mock_wda_cls, client, auth_user):
    """Re-syncing a current workflow must not burn a version."""
    _, raw = auth_user
    wda = mock_wda_cls.return_value
    wda.get_definition.return_value = MagicMock(template_type="kmc_programme_metrics", name="KMC Demo")
    wda.get_render_code.return_value = MagicMock(version=5, component_code=VALID_JSX)

    with patch("connect_labs.workflow.templates.get_template", return_value={"render_code": VALID_JSX}):
        data = _call_tool(
            client,
            raw,
            "workflow_sync_from_deployed_template",
            {"workflow_id": 5456, "opportunity_id": 10042, "expected_version": 5},
        )

    content = data["result"]["structuredContent"]
    assert content["identical"] is True
    assert content["new_version"] == 5
    wda.save_render_code.assert_not_called()


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_sync_from_deployed_template_refuses_a_stale_version(mock_wda_cls, client, auth_user):
    _, raw = auth_user
    wda = mock_wda_cls.return_value
    wda.get_definition.return_value = MagicMock(template_type="kmc_programme_metrics", name="KMC Demo")
    wda.get_render_code.return_value = MagicMock(version=7, component_code="OLD")

    with patch("connect_labs.workflow.templates.get_template", return_value={"render_code": VALID_JSX}):
        data = _call_tool(
            client,
            raw,
            "workflow_sync_from_deployed_template",
            {"workflow_id": 5456, "opportunity_id": 10042, "expected_version": 5},
        )

    assert data["result"]["isError"] is True, data
    wda.save_render_code.assert_not_called()


class TestRegistrySourceBinding:
    """`registry_source` is the binding that makes indicators editable without a
    deploy. Nothing could WRITE it until this: it was read from the definition, and
    `seed_semantic_registry` told a human to go bind it by hand. A capability an agent
    cannot reach does not exist for an agent — which is how the KMC dashboard sat on
    the on-disk registry for weeks after record support shipped.
    """

    def test_registry_source_is_an_allowed_patch_key(self):
        from connect_labs.mcp.tools.workflows import _DEFINITION_PATCH_ALLOWED

        assert "registry_source" in _DEFINITION_PATCH_ALLOWED

    def test_rejects_a_non_dict(self):
        import pytest

        from connect_labs.mcp.tool_registry import MCPToolError
        from connect_labs.mcp.tools.workflows import _validate_registry_source

        with pytest.raises(MCPToolError):
            _validate_registry_source("kmc", None)

    def test_rejects_unknown_keys(self):
        import pytest

        from connect_labs.mcp.tool_registry import MCPToolError
        from connect_labs.mcp.tools.workflows import _validate_registry_source

        with pytest.raises(MCPToolError):
            _validate_registry_source({"registry": 5}, None)

    def test_rejects_name_and_id_together(self):
        import pytest

        from connect_labs.mcp.tool_registry import MCPToolError
        from connect_labs.mcp.tools.workflows import _validate_registry_source

        with pytest.raises(MCPToolError):
            _validate_registry_source({"name": "kmc", "registry_id": 5}, None)

    def test_the_registry_read_is_scoped_like_the_workflow_read(self):
        """A registry record is owned by an opportunity/program. An unscoped accessor
        cannot see one that exists, and reports it as "no semantic registry with id N"
        — indistinguishable from a genuinely bad id. Measured: registry 5500 resolved
        through the semantic endpoint (which passes opportunity_id) while this refused
        it."""
        import inspect

        from connect_labs.mcp.tools.workflows import _validate_registry_source

        params = inspect.signature(_validate_registry_source).parameters
        assert "opportunity_id" in params and "program_id" in params

    def test_a_named_on_disk_registry_needs_no_database_read(self):
        from connect_labs.mcp.tools.workflows import _validate_registry_source

        assert _validate_registry_source({"name": "kmc"}, None) is None

    def test_empty_dict_is_the_builtin_and_is_valid(self):
        from connect_labs.mcp.tools.workflows import _validate_registry_source

        assert _validate_registry_source({}, None) is None


class TestSnapshotInputsAcceptsABuilderSpec:
    """The write path is what makes a COMPUTED snapshot deploy-free.

    `snapshot_inputs` allowed exactly `pipelines` / `workers` / `state_keys`, which
    are the keys of the copy-only default builder. A manifest naming a framework
    builder was refused key by key, so a computed snapshot could only be configured
    by editing the template — a deploy, which is the cost the builder exists to
    remove. Exactly the shape `registry_source` had: readable, unwritable, and so
    unreachable for an agent.

    Strictness is kept. An unrecognised key is still refused, because a typo'd
    manifest silently changes what every completed run captures, forever.
    """

    def _validate(self, value):
        from connect_labs.mcp.tools.workflows import _validate_snapshot_inputs

        return _validate_snapshot_inputs(value)

    def test_a_builder_spec_is_accepted(self):
        assert (
            self._validate(
                {
                    "builder": "semantic_snapshot",
                    "series": "KMC",
                    "scopes": ["programme", "flw"],
                    "pipelines": ["children", "visits"],
                    "case_index": {"pipeline": "children", "fields": ["entity_id"]},
                    "visits_pipeline": "visits",
                    "credibility": {"mortality": "mortality_recording_credible"},
                    "min_denominator_default": 25,
                    "workers": False,
                }
            )
            is None
        )

    def test_outcome_months_can_be_switched_on(self):
        spec = {"builder": "semantic_snapshot", "outcome_months": {"d60": ["visits_per_case_60", "pct_deceased_d60"]}}
        assert self._validate(spec) is None

    def test_a_malformed_outcome_months_is_refused(self):
        from connect_labs.mcp.tool_registry import MCPToolError

        with pytest.raises(MCPToolError) as exc:
            self._validate({"builder": "semantic_snapshot", "outcome_months": {"d60": "pct_deceased_d60"}})
        assert "outcome_months" in str(exc.value)

    def _visit_locations(self, **over):
        return {
            "builder": "semantic_snapshot",
            "pipelines": ["visits", "location_visits"],
            "visit_locations": {
                "pipeline": "location_visits",
                "registration_xmlns": "x/reg",
                "visit_xmlns": ["x/visit"],
                "groups": [{"name": "A", "opportunities": [1], "tz_hours": 3}],
                **over,
            },
        }

    def test_visit_locations_can_be_switched_on(self):
        assert self._validate(self._visit_locations()) is None

    @pytest.mark.parametrize(
        "over, says",
        [({"groups": []}, "groups"), ({"pipeline": "nope"}, "is not in snapshot_inputs.pipelines")],
    )
    def test_a_visit_locations_that_could_not_run_is_refused(self, over, says):
        from connect_labs.mcp.tool_registry import MCPToolError

        with pytest.raises(MCPToolError) as exc:
            self._validate(self._visit_locations(**over))
        assert says in str(exc.value)

    def test_an_unregistered_builder_is_refused_by_name(self):
        from connect_labs.mcp.tool_registry import MCPToolError

        with pytest.raises(MCPToolError) as exc:
            self._validate({"builder": "does_not_exist", "series": "KMC"})
        assert "not a registered builder" in str(exc.value)
        assert "semantic_snapshot" in str(exc.value)

    def test_a_typo_in_a_spec_key_is_still_refused(self):
        from connect_labs.mcp.tool_registry import MCPToolError

        with pytest.raises(MCPToolError) as exc:
            self._validate({"builder": "semantic_snapshot", "scoeps": ["programme"]})
        assert "scoeps" in str(exc.value)

    def test_spec_keys_are_not_allowed_without_a_builder(self):
        """`series` on a copy-only manifest means the author thinks something will
        compute, and nothing will."""
        from connect_labs.mcp.tool_registry import MCPToolError

        with pytest.raises(MCPToolError) as exc:
            self._validate({"series": "KMC", "scopes": ["programme"]})
        assert "series" in str(exc.value)

    def test_every_allowed_spec_key_is_actually_consumed(self):
        """The allow-list must not promise a key nothing reads.

        A key accepted here and read nowhere is worse than a rejected one: the write
        succeeds, the author believes the setting took effect, and the snapshot is
        built as if they had never set it. The builder hands the whole spec down to
        `semantic.snapshot`, so both are scanned.
        """
        from pathlib import Path

        from connect_labs.semantic import snapshot as snap
        from connect_labs.workflow import snapshot_builders
        from connect_labs.workflow.snapshot_builders import BUILDER_SPEC_KEYS

        src = Path(snapshot_builders.__file__).read_text() + Path(snap.__file__).read_text()
        for key in BUILDER_SPEC_KEYS["semantic_snapshot"]:
            assert f'spec.get("{key}")' in src, f"{key} is allowed on the spec but nothing reads spec[{key!r}]"


def test_every_key_a_template_declares_can_be_written_back_to_a_definition():
    """A template's semantic_snapshot spec is copied onto each definition, and
    `workflow_update_definition` validates edits against BUILDER_SPEC_KEYS. A key
    the template declares but the allowlist lacks makes the definition's own copy
    uneditable -- `maturity_anchor` shipped that way and could not be patched in."""
    from connect_labs.workflow.snapshot_builders import BUILDER_SPEC_KEYS
    from connect_labs.workflow.templates import TEMPLATES

    framework = {"builder", "pipelines", "workers", "state_keys"}
    for key, template in TEMPLATES.items():
        inputs = template.get("snapshot_inputs") or {}
        if inputs.get("builder") != "semantic_snapshot":
            continue
        unknown = set(inputs) - framework - BUILDER_SPEC_KEYS["semantic_snapshot"]
        assert not unknown, f"{key} declares {sorted(unknown)}, which a definition could not be patched with"


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows._validate_registry_source")
@patch("connect_labs.mcp.tools.workflows._create_workflow_from_template")
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_create_from_template_binds_the_named_registry_and_says_so(
    mock_wda_cls, mock_create, mock_validate, client, auth_user
):
    """The named record is proven readable BEFORE creation, reaches the factory, and
    the response states the binding -- so nobody has to go and look."""
    _, raw = auth_user
    source = {"registry_id": 5500}
    mock_def = MagicMock(id=301, description="", data={"name": "KMC", "version": 1, "registry_source": source})
    mock_def.name = "KMC"
    mock_def.registry_source = source
    mock_create.return_value = (mock_def, MagicMock(version=1), None)

    data = _call_tool(
        client,
        raw,
        "workflow_create_from_template",
        {"template_key": "kmc_programme_metrics", "opportunity_id": 10042, "registry_source": source},
    )
    assert data["result"]["isError"] is False, data
    mock_validate.assert_called_once()
    assert mock_create.call_args.kwargs["registry_source"] == source
    assert data["result"]["structuredContent"]["registry"] == {"source": "record", "registry_id": 5500}


@pytest.mark.django_db
@pytest.mark.parametrize("disk", [{"name": "kmc"}, {}])
@patch("connect_labs.mcp.tools.workflows._create_workflow_from_template")
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_create_from_template_refuses_a_disk_binding_before_creating_anything(
    mock_wda_cls, mock_create, disk, client, auth_user
):
    _, raw = auth_user
    data = _call_tool(
        client,
        raw,
        "workflow_create_from_template",
        {"template_key": "kmc_programme_metrics", "opportunity_id": 10042, "registry_source": disk},
    )
    assert data["result"]["structuredContent"]["error"]["code"] == "INVALID_SCHEMA"
    mock_create.assert_not_called()


@pytest.mark.django_db
@pytest.mark.parametrize("static", [None, {}, {"name": "kmc"}])
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_a_semantic_workflow_cannot_be_moved_back_onto_static_definitions(mock_wda_cls, static, client, auth_user):
    """Unbinding a semantic workflow, or naming the on-disk copy, would freeze its
    indicators until the next deploy while edits to its record went nowhere."""
    _, raw = auth_user
    current = MagicMock(
        id=42,
        data={
            "version": 3,
            "name": "KMC",
            "config": {"templateType": "kmc_programme_metrics"},
            "registry_source": {"registry_id": 19784, "organization_id": 179},
        },
    )
    current.name = "KMC"
    mock_wda_cls.return_value.get_definition.return_value = current
    data = _call_tool(
        client,
        raw,
        "workflow_update_definition",
        {"workflow_id": 42, "opportunity_id": 523, "patch": {"registry_source": static}, "expected_version": 3},
    )
    err = data["result"]["structuredContent"]["error"]
    assert err["code"] == "INVALID_SCHEMA" and "registry record" in err["message"]
    mock_wda_cls.return_value.update_definition.assert_not_called()


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_a_workflow_with_no_indicators_can_still_drop_its_binding(mock_wda_cls, client, auth_user):
    _, raw = auth_user
    current = MagicMock(
        id=43,
        data={"version": 3, "name": "Perf", "config": {"templateType": "performance_review"}, "registry_source": {}},
    )
    current.name = "Perf"
    mock_wda_cls.return_value.get_definition.return_value = current
    mock_wda_cls.return_value.update_definition.return_value = MagicMock(data={"version": 4})
    data = _call_tool(
        client,
        raw,
        "workflow_update_definition",
        {"workflow_id": 43, "opportunity_id": 100, "patch": {"registry_source": None}, "expected_version": 3},
    )
    assert data["result"]["isError"] is False, data


# =============================================================================
# Pipeline sources that REFERENCE a pipeline living in another scope
# =============================================================================


@pytest.mark.django_db
@pytest.mark.parametrize(
    "bad",
    [{"opportunity_id": 523, "program_id": 1}, {"workspace": 3}, {"opportunity_id": "523"}, {"opportunity_id": True}],
)
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_add_pipeline_source_refuses_a_malformed_home(mock_wda_cls, bad, client, auth_user):
    _, raw = auth_user
    data = _call_tool(
        client,
        raw,
        "workflow_add_pipeline_source",
        {"workflow_id": 5456, "opportunity_id": 10042, "pipeline_id": 19776, "alias": "children", "home_scope": bad},
    )
    assert data["result"]["structuredContent"]["error"]["code"] == "INVALID_SCHEMA"
    mock_wda_cls.return_value.add_pipeline_source.assert_not_called()


@pytest.mark.django_db
@patch("connect_labs.workflow.data_access.PipelineDataAccess.get_definition", return_value=None)
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_add_pipeline_source_refuses_a_home_where_the_pipeline_cannot_be_read(mock_wda_cls, _get, client, auth_user):
    _, raw = auth_user
    data = _call_tool(
        client,
        raw,
        "workflow_add_pipeline_source",
        {
            "workflow_id": 5456,
            "opportunity_id": 10042,
            "pipeline_id": 19776,
            "alias": "children",
            "home_scope": {"opportunity_id": 523},
        },
    )
    assert data["result"]["structuredContent"]["error"]["code"] == "NOT_FOUND"
    mock_wda_cls.return_value.add_pipeline_source.assert_not_called()


@pytest.mark.django_db
@patch("connect_labs.workflow.data_access.PipelineDataAccess.get_definition", return_value=MagicMock(name="p"))
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_add_pipeline_source_stores_a_readable_home(mock_wda_cls, _get, client, auth_user):
    _, raw = auth_user
    mock_wda_cls.return_value.add_pipeline_source.return_value = MagicMock(pipeline_sources=[])
    data = _call_tool(
        client,
        raw,
        "workflow_add_pipeline_source",
        {
            "workflow_id": 5456,
            "opportunity_id": 10042,
            "pipeline_id": 19776,
            "alias": "children",
            "home_scope": {"opportunity_id": 523},
        },
    )
    assert data["result"]["isError"] is False, data
    assert mock_wda_cls.return_value.add_pipeline_source.call_args.kwargs["home_scope"] == {"opportunity_id": 523}


# =============================================================================
# render_source: following the deployed template
# =============================================================================


def _follower(mock_wda_cls, template_key="kmc_programme_metrics", version=3):
    current = MagicMock(
        id=19778,
        data={"version": version, "name": "KMC", "config": {"templateType": template_key}},
    )
    current.name = "KMC"
    current.data["render_source"] = {"template": template_key}
    mock_wda_cls.return_value.get_definition.return_value = current
    return current


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_update_render_code_is_refused_for_a_follower(mock_wda_cls, client, auth_user):
    _, raw = auth_user
    _follower(mock_wda_cls)
    data = _call_tool(
        client,
        raw,
        "workflow_update_render_code",
        {
            "workflow_id": 19778,
            "opportunity_id": 523,
            "component_code": "function WorkflowUI(){}",
            "expected_version": 3,
        },
    )
    err = data["result"]["structuredContent"]["error"]
    assert err["code"] == "CONFLICT" and "follows the deployed" in err["message"]
    mock_wda_cls.return_value.save_render_code.assert_not_called()


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_sync_from_deployed_template_is_a_no_op_for_a_follower(mock_wda_cls, client, auth_user):
    _, raw = auth_user
    _follower(mock_wda_cls)
    data = _call_tool(
        client,
        raw,
        "workflow_sync_from_deployed_template",
        {"workflow_id": 19778, "opportunity_id": 523, "expected_version": 3},
    )
    content = data["result"]["structuredContent"]
    assert content["follows_template"] is True and content["identical"] is True
    mock_wda_cls.return_value.save_render_code.assert_not_called()


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_a_workflow_can_be_set_to_follow_its_own_template(mock_wda_cls, client, auth_user):
    _, raw = auth_user
    current = MagicMock(
        id=19778, data={"version": 3, "name": "KMC", "config": {"templateType": "kmc_programme_metrics"}}
    )
    current.name = "KMC"
    mock_wda_cls.return_value.get_definition.return_value = current
    mock_wda_cls.return_value.update_definition.return_value = MagicMock(data={"version": 4})
    data = _call_tool(
        client,
        raw,
        "workflow_update_definition",
        {
            "workflow_id": 19778,
            "opportunity_id": 523,
            "patch": {"render_source": {"template": "kmc_programme_metrics"}},
            "expected_version": 3,
        },
    )
    assert data["result"]["isError"] is False, data
    written = mock_wda_cls.return_value.update_definition.call_args.kwargs["data"]
    assert written["render_source"] == {"template": "kmc_programme_metrics"}


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_forking_seeds_the_copy_with_what_the_page_shows_now(mock_wda_cls, client, auth_user):
    from connect_labs.workflow.templates import get_template

    _, raw = auth_user
    _follower(mock_wda_cls)
    mock_wda_cls.return_value.update_definition.return_value = MagicMock(data={"version": 4})
    mock_wda_cls.return_value.get_render_code.return_value = MagicMock(version=9)
    data = _call_tool(
        client,
        raw,
        "workflow_update_definition",
        {"workflow_id": 19778, "opportunity_id": 523, "patch": {"render_source": None}, "expected_version": 3},
    )
    assert data["result"]["isError"] is False, data
    assert "render_source" not in mock_wda_cls.return_value.update_definition.call_args.kwargs["data"]
    saved = mock_wda_cls.return_value.save_render_code.call_args.kwargs
    assert saved["component_code"] == get_template("kmc_programme_metrics")["render_code"]
    assert saved["version"] == 10


# =============================================================================
# workflow_clone(linked=True) tests
# =============================================================================


def _linked_source_def():
    source_def = MagicMock(
        id=19778,
        description="real KMC",
        data={
            "version": 4,
            "config": {"templateType": "kmc_programme_metrics"},
            "statuses": [],
            "pipeline_sources": [{"alias": "visits", "pipeline_id": 19776}],
            "opportunity_ids": [523],
            "registry_source": {"registry_id": 19784},
        },
    )
    source_def.name = "KMC Programme Metrics"
    return source_def


@pytest.mark.django_db
@patch("connect_labs.workflow.data_access.PipelineDataAccess")
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_workflow_clone_linked_references_an_unshared_pipeline_in_its_source_scope(
    mock_wda_cls, mock_pda_cls, client, auth_user
):
    _, raw = auth_user
    src, dst = MagicMock(), MagicMock()
    mock_wda_cls.side_effect = [src, dst]
    src.get_definition.return_value = _linked_source_def()
    src.get_render_code.return_value = MagicMock(component_code="function WorkflowUI(){}", version=7)
    dst.create_definition.return_value = MagicMock(id=5456)
    # Not readable as public, so the clone must name the source's own scope.
    mock_pda_cls.return_value.get_definition.return_value = None

    data = _call_tool(
        client,
        raw,
        "workflow_clone",
        {
            "source_workflow_id": 19778,
            "source_opportunity_id": 523,
            "target_opportunity_id": 10042,
            "linked": True,
        },
    )
    assert data["result"]["isError"] is False, data
    content = data["result"]["structuredContent"]
    assert content["linked"] is True
    assert content["pipeline_sources"] == [
        {"alias": "visits", "pipeline_id": 19776, "home_scope": {"opportunity_id": 523}}
    ]
    # The registry binding has to be resolvable from the NEW scope.
    assert content["registry"] == {"registry_id": 19784, "opportunity_id": 523}
    # It follows the template, so no copy of the render code is stored.
    assert content["render_source"] == {"template": "kmc_programme_metrics"}
    assert content["render_code_version"] is None
    dst.save_render_code.assert_not_called()


@pytest.mark.django_db
@patch("connect_labs.workflow.data_access.PipelineDataAccess")
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_workflow_clone_linked_prefers_public_for_a_shared_pipeline(mock_wda_cls, mock_pda_cls, client, auth_user):
    _, raw = auth_user
    src, dst = MagicMock(), MagicMock()
    mock_wda_cls.side_effect = [src, dst]
    src.get_definition.return_value = _linked_source_def()
    src.get_render_code.return_value = None
    dst.create_definition.return_value = MagicMock(id=5456)
    mock_pda_cls.return_value.get_definition.return_value = MagicMock(id=19776)

    data = _call_tool(
        client,
        raw,
        "workflow_clone",
        {
            "source_workflow_id": 19778,
            "source_opportunity_id": 523,
            "target_opportunity_id": 10042,
            "linked": True,
        },
    )
    content = data["result"]["structuredContent"]
    assert content["pipeline_sources"] == [{"alias": "visits", "pipeline_id": 19776, "home_scope": {"public": True}}]


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_workflow_clone_unlinked_still_forks_the_render_code(mock_wda_cls, client, auth_user):
    _, raw = auth_user
    src, dst = MagicMock(), MagicMock()
    mock_wda_cls.side_effect = [src, dst]
    src.get_definition.return_value = _linked_source_def()
    src.get_render_code.return_value = MagicMock(component_code="function WorkflowUI(){}", version=7)
    dst.create_definition.return_value = MagicMock(id=5456)
    dst.save_render_code.return_value = MagicMock(version=1)

    data = _call_tool(
        client,
        raw,
        "workflow_clone",
        {
            "source_workflow_id": 19778,
            "source_opportunity_id": 523,
            "target_opportunity_id": 10042,
        },
    )
    content = data["result"]["structuredContent"]
    assert content["linked"] is False
    assert content["render_code_version"] == 1
    assert content["render_source"] is None
    dst.save_render_code.assert_called_once()


# --- opportunity_source: a workflow that reads its program's opportunities ----

_PROGRAM_TREE = {
    "opportunities": [{"id": 2154, "program": 217}, {"id": 2356, "program": 217}, {"id": 7, "program": 1}]
}


def _update(client, raw, patch, tool="workflow_update_definition"):
    return _call_tool(client, raw, tool, {"workflow_id": 42, "program_id": 217, "patch": patch, "expected_version": 3})


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.fetch_user_organization_data", return_value=_PROGRAM_TREE)
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_update_definition_sets_opportunity_source_and_stores_its_list(mock_wda_cls, _fetch, client, auth_user):
    _, raw = auth_user
    mock_wda_cls.return_value.get_definition.return_value = MagicMock(data={"version": 3, "opportunity_ids": [2154]})
    mock_wda_cls.return_value.update_definition.return_value = MagicMock(data={"version": 4})

    data = _update(client, raw, {"opportunity_source": {"program_id": 217}})
    assert data["result"]["isError"] is False, data
    written = mock_wda_cls.return_value.update_definition.call_args.kwargs["data"]
    assert written["opportunity_source"] == {"program_id": 217}
    assert written["opportunity_ids"] == [2154, 2356]


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.fetch_user_organization_data", return_value=_PROGRAM_TREE)
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_update_definition_refuses_a_program_the_caller_sees_nothing_of(mock_wda_cls, _fetch, client, auth_user):
    _, raw = auth_user
    data = _update(client, raw, {"opportunity_source": {"program_id": 999}})
    assert data["result"]["structuredContent"]["error"]["code"] == "PERMISSION_DENIED"
    mock_wda_cls.return_value.update_definition.assert_not_called()


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_update_definition_refuses_a_malformed_opportunity_source(mock_wda_cls, client, auth_user):
    _, raw = auth_user
    data = _update(client, raw, {"opportunity_source": {"program": 217}})
    assert data["result"]["structuredContent"]["error"]["code"] == "INVALID_SCHEMA"


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_update_definition_null_opportunity_source_removes_it(mock_wda_cls, client, auth_user):
    _, raw = auth_user
    mock_wda_cls.return_value.get_definition.return_value = MagicMock(
        data={"version": 3, "opportunity_source": {"program_id": 217}, "opportunity_ids": [2154, 2356]}
    )
    mock_wda_cls.return_value.update_definition.return_value = MagicMock(data={"version": 4})
    data = _update(client, raw, {"opportunity_source": None})
    assert data["result"]["isError"] is False, data
    written = mock_wda_cls.return_value.update_definition.call_args.kwargs["data"]
    assert "opportunity_source" not in written
    assert written["opportunity_ids"] == [2154, 2356]


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.workflows.fetch_user_organization_data", return_value=_PROGRAM_TREE)
@patch("connect_labs.mcp.tools.workflows.WorkflowDataAccess")
def test_update_opportunity_ids_refuses_a_workflow_that_follows_its_program(mock_wda_cls, _fetch, client, auth_user):
    _, raw = auth_user
    mock_wda_cls.return_value.get_definition.return_value = MagicMock(
        data={"version": 3, "opportunity_source": {"program_id": 217}}
    )
    data = _call_tool(
        client,
        raw,
        "workflow_update_opportunity_ids",
        {"workflow_id": 42, "program_id": 217, "opportunity_ids": [2154], "expected_version": 3},
    )
    assert data["result"]["structuredContent"]["error"]["code"] == "INVALID_SCHEMA"
    mock_wda_cls.return_value.update_definition.assert_not_called()
