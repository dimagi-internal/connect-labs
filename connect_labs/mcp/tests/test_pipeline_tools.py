# connect_labs/mcp/tests/test_pipeline_tools.py
"""Tests for pipeline_* MCP tools.

Mirror the workflow tool test pattern: mock PipelineDataAccess, avoid
hitting the real API.
"""

from datetime import timedelta
from unittest.mock import MagicMock, patch

import pytest
from canopy_sdk.testing.built_once import built_once
from django.utils import timezone

from connect_labs.labs.analysis.config import VALID_AGGREGATIONS
from connect_labs.labs.models import UserConnectToken
from connect_labs.mcp.testing import call_tool, mint_token
from connect_labs.users.models import User


@built_once
def auth_user(db):
    """User with a PAT AND a UserConnectToken (fully set up)."""
    user = User.objects.create(username="pltest")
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
@patch("connect_labs.mcp.tools.pipelines.PipelineDataAccess")
def test_pipeline_list_returns_pipelines_for_opportunity(mock_pda_cls, client, auth_user):
    _, raw = auth_user

    mock_def = MagicMock(
        id=7,
        description="Test",
        version=2,
        data={"version": 2, "schema": {"fields": [{"name": "a"}]}, "updated_at": None},
    )
    mock_def.name = "MyPipeline"
    mock_pda_cls.return_value.list_definitions.return_value = [mock_def]

    data = _call_tool(client, raw, "pipeline_list", {"opportunity_id": 100})
    assert data["result"]["isError"] is False, data
    content = data["result"]["structuredContent"]
    assert len(content["pipelines"]) == 1
    assert content["pipelines"][0]["id"] == 7
    assert content["pipelines"][0]["name"] == "MyPipeline"
    assert content["pipelines"][0]["version"] == 2


@pytest.mark.django_db
def test_pipeline_list_rejects_missing_scope(client, auth_user):
    _, raw = auth_user
    data = _call_tool(client, raw, "pipeline_list", {})
    assert data["result"]["isError"] is True
    assert data["result"]["structuredContent"]["error"]["code"] == "INVALID_SCHEMA"


@pytest.mark.django_db
def test_pipeline_list_rejects_multiple_scopes(client, auth_user):
    _, raw = auth_user
    data = _call_tool(client, raw, "pipeline_list", {"opportunity_id": 1, "program_id": 2})
    assert data["result"]["isError"] is True
    assert data["result"]["structuredContent"]["error"]["code"] == "INVALID_SCHEMA"


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.pipelines.PipelineDataAccess")
def test_pipeline_get_returns_full_schema(mock_pda_cls, client, auth_user):
    _, raw = auth_user

    mock_def = MagicMock(
        id=7,
        description="Test",
        version=3,
        schema={
            "fields": [
                {"name": "visits", "aggregation": "count"},
                {"name": "flw", "aggregation": "count_distinct"},
            ]
        },
        data={
            "version": 3,
            "schema": {
                "fields": [
                    {"name": "visits", "aggregation": "count"},
                    {"name": "flw", "aggregation": "count_distinct"},
                ]
            },
        },
    )
    mock_def.name = "Perf Pipeline"
    mock_pda_cls.return_value.get_definition.return_value = mock_def

    data = _call_tool(client, raw, "pipeline_get", {"pipeline_id": 7, "opportunity_id": 100})
    assert data["result"]["isError"] is False, data
    content = data["result"]["structuredContent"]
    assert content["id"] == 7
    assert content["version"] == 3
    assert len(content["schema"]["fields"]) == 2


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.pipelines.PipelineDataAccess")
def test_pipeline_get_not_found(mock_pda_cls, client, auth_user):
    _, raw = auth_user
    mock_pda_cls.return_value.get_definition.return_value = None
    data = _call_tool(client, raw, "pipeline_get", {"pipeline_id": 999, "opportunity_id": 100})
    assert data["result"]["isError"] is True
    assert data["result"]["structuredContent"]["error"]["code"] == "NOT_FOUND"


@pytest.mark.django_db
def test_pipeline_tools_reject_user_without_connect_token(client, db):
    user = User.objects.create(username="no-connect-pl")
    _, raw = mint_token(user, name="t")
    data = _call_tool(client, raw, "pipeline_list", {"opportunity_id": 1})
    assert data["result"]["isError"] is True
    assert data["result"]["structuredContent"]["error"]["code"] == "PERMISSION_DENIED"


VALID_SCHEMA = {
    "fields": [
        {"name": "visits", "aggregation": "count"},
        {"name": "flw_id", "aggregation": "count_distinct"},
    ],
}


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.pipelines.PipelineDataAccess")
def test_pipeline_update_schema_happy_path(mock_pda_cls, client, auth_user):
    _, raw = auth_user
    current = MagicMock()
    current.version = 3
    mock_pda_cls.return_value.get_definition.return_value = current
    updated = MagicMock()
    updated.version = 4
    mock_pda_cls.return_value.update_definition.return_value = updated

    data = _call_tool(
        client,
        raw,
        "pipeline_update_schema",
        {
            "pipeline_id": 42,
            "opportunity_id": 100,
            "schema": VALID_SCHEMA,
            "expected_version": 3,
        },
    )
    assert data["result"]["isError"] is False, data
    content = data["result"]["structuredContent"]
    assert content["new_version"] == 4
    assert "_version_before" not in content


@pytest.mark.django_db
def test_pipeline_update_schema_rejects_unknown_aggregation(client, auth_user):
    _, raw = auth_user
    bad = {"fields": [{"name": "x", "aggregation": "median_of_medians"}]}
    data = _call_tool(
        client,
        raw,
        "pipeline_update_schema",
        {
            "pipeline_id": 42,
            "opportunity_id": 100,
            "schema": bad,
            "expected_version": 1,
        },
    )
    err = data["result"]["structuredContent"]["error"]
    assert err["code"] == "INVALID_SCHEMA"
    assert "median_of_medians" in err["message"]


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.pipelines.PipelineDataAccess")
def test_pipeline_update_schema_accepts_documented_aggregations(mock_pda_cls, client, auth_user):
    """Every aggregation the SQL builder implements must be accepted here.

    This has now bitten twice: the hand-maintained allow-list first missed
    count_unique/list, then median/mode/mode_share/dup_share (#1183). The
    validator reads the engine's own constant, so the list below is the
    engine's — see test_mcp_allowlist_cannot_drift_from_the_engine.
    """
    _, raw = auth_user
    mock_pda = mock_pda_cls.return_value
    existing = MagicMock()
    existing.version = 1
    mock_pda.get_definition.return_value = existing
    mock_pda.update_definition.return_value = MagicMock(version=2)

    for agg in sorted(VALID_AGGREGATIONS):
        schema = {"fields": [{"name": "x", "path": "form.x", "aggregation": agg}]}
        data = _call_tool(
            client,
            raw,
            "pipeline_update_schema",
            {
                "pipeline_id": 42,
                "opportunity_id": 100,
                "schema": schema,
                "expected_version": 1,
            },
        )
        assert data["result"]["isError"] is False, (agg, data)


def test_mcp_allowlist_cannot_drift_from_the_engine():
    """The MCP validator must not keep its own copy of the aggregation names.

    Twice now a second hand-maintained list fell behind the SQL builder and
    rejected aggregations the engine implements — a false negative that looks
    to the caller like an unsupported feature (#1183). Asserting identity, not
    equality of contents, is what makes a future copy-paste fail here.
    """
    from connect_labs.mcp.tools import pipelines

    assert pipelines.VALID_AGGREGATIONS is VALID_AGGREGATIONS
    assert not hasattr(pipelines, "_VALID_AGGREGATIONS")


def test_every_documented_aggregation_is_a_real_one():
    """WORKFLOW_REFERENCE.md is served verbatim by workflow_authoring_guide, so
    for a repo-less MCP client it *is* the contract. A name in the table the
    engine doesn't implement is a promise nobody can keep; a name the engine
    implements that is missing from the table is a silent capability loss —
    which is how dup_share went undocumented.
    """
    import re
    from pathlib import Path

    ref = Path(__file__).resolve().parents[2] / "workflow" / "WORKFLOW_REFERENCE.md"
    text = ref.read_text()
    table = text.split("### Transform Types")[0].split("| Aggregation")[1]
    documented = set(re.findall(r"^\| `(\w+)`", table, re.MULTILINE))

    assert documented == set(VALID_AGGREGATIONS), {
        "documented but not implemented": sorted(documented - set(VALID_AGGREGATIONS)),
        "implemented but undocumented": sorted(set(VALID_AGGREGATIONS) - documented),
    }


@pytest.mark.django_db
def test_pipeline_update_schema_rejects_malformed_schema(client, auth_user):
    _, raw = auth_user
    data = _call_tool(
        client,
        raw,
        "pipeline_update_schema",
        {
            "pipeline_id": 42,
            "opportunity_id": 100,
            "schema": {"fields": "not a list"},
            "expected_version": 1,
        },
    )
    assert data["result"]["structuredContent"]["error"]["code"] == "INVALID_SCHEMA"


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.pipelines.PipelineDataAccess")
def test_pipeline_update_schema_version_conflict(mock_pda_cls, client, auth_user):
    _, raw = auth_user
    current = MagicMock()
    current.version = 5
    mock_pda_cls.return_value.get_definition.return_value = current

    data = _call_tool(
        client,
        raw,
        "pipeline_update_schema",
        {
            "pipeline_id": 42,
            "opportunity_id": 100,
            "schema": VALID_SCHEMA,
            "expected_version": 3,
        },
    )
    err = data["result"]["structuredContent"]["error"]
    assert err["code"] == "VERSION_CONFLICT"
    assert err["details"]["server_version"] == 5


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.pipelines.PipelineDataAccess")
def test_pipeline_update_schema_not_found(mock_pda_cls, client, auth_user):
    _, raw = auth_user
    mock_pda_cls.return_value.get_definition.return_value = None
    data = _call_tool(
        client,
        raw,
        "pipeline_update_schema",
        {
            "pipeline_id": 999,
            "opportunity_id": 100,
            "schema": VALID_SCHEMA,
            "expected_version": 1,
        },
    )
    assert data["result"]["structuredContent"]["error"]["code"] == "NOT_FOUND"


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.pipelines.PipelineDataAccess")
def test_pipeline_update_schema_audits_version_transition(mock_pda_cls, client, auth_user):
    """Transport audit captures _version_before / _version_after."""
    from connect_labs.mcp.models import MCPAuditLog

    user, raw = auth_user
    current = MagicMock()
    current.version = 7
    mock_pda_cls.return_value.get_definition.return_value = current
    updated = MagicMock()
    updated.version = 8
    mock_pda_cls.return_value.update_definition.return_value = updated

    _call_tool(
        client,
        raw,
        "pipeline_update_schema",
        {
            "pipeline_id": 42,
            "opportunity_id": 100,
            "schema": VALID_SCHEMA,
            "expected_version": 7,
        },
    )
    log = MCPAuditLog.objects.get(user=user, tool_name="pipeline_update_schema")
    assert log.success is True
    assert log.is_write is True
    assert log.version_before == 7
    assert log.version_after == 8


# =============================================================================
# pipeline_preview tests
# =============================================================================

SAMPLE_ROWS = [
    {"flw_id": "a", "visits": 12},
    {"flw_id": "b", "visits": 7},
    {"flw_id": "c", "visits": 3},
]


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.pipelines.PipelineDataAccess")
def test_pipeline_preview_happy_path(mock_pda_cls, client, auth_user):
    _, raw = auth_user
    mock_pda_cls.return_value.get_definition.return_value = MagicMock(
        data={"schema": {"fields": [{"name": "flw_id"}]}},
    )
    mock_pda_cls.return_value.execute_pipeline.return_value = {
        "rows": SAMPLE_ROWS,
        "metadata": {"row_count": 3, "from_cache": False},
    }

    data = _call_tool(
        client,
        raw,
        "pipeline_preview",
        {"pipeline_id": 42, "opportunity_id": 100, "sample_size": 2},
    )
    assert data["result"]["isError"] is False, data
    content = data["result"]["structuredContent"]
    assert len(content["rows"]) == 2  # sample_size cap applied
    assert content["row_count_before_sample"] == 3
    assert content["used_schema_override"] is False


@pytest.mark.django_db
@patch("connect_labs.labs.analysis.pipeline.AnalysisPipeline")
@patch("connect_labs.mcp.tools.pipelines.PipelineDataAccess")
def test_pipeline_preview_schema_override_does_not_persist(mock_pda_cls, mock_pipeline_cls, client, auth_user):
    """schema_override is previewed but update_definition is never called.

    With schema_override, the tool bypasses execute_pipeline entirely and calls
    AnalysisPipeline directly (lower-level path), so the definition record is
    never mutated.
    """
    _, raw = auth_user
    mock_defn = MagicMock(data={"schema": {"fields": [{"name": "original"}]}})
    mock_defn.name = "TestPipeline"
    mock_pda_cls.return_value.get_definition.return_value = mock_defn
    # _schema_to_config is called on the pda instance (a MagicMock), so it
    # returns a MagicMock config automatically.
    mock_raw_result = MagicMock()
    mock_raw_result.rows = []
    mock_raw_result.from_cache = False
    mock_pipeline_cls.return_value.stream_analysis_ignore_events.return_value = mock_raw_result

    override = {"fields": [{"name": "new_field", "aggregation": "sum"}]}
    data = _call_tool(
        client,
        raw,
        "pipeline_preview",
        {
            "pipeline_id": 42,
            "opportunity_id": 100,
            "schema_override": override,
        },
    )
    assert data["result"]["isError"] is False, data
    assert data["result"]["structuredContent"]["used_schema_override"] is True

    # CRITICAL: update_definition must NOT have been called — override is preview-only
    mock_pda_cls.return_value.update_definition.assert_not_called()


@pytest.mark.django_db
def test_pipeline_preview_rejects_invalid_override(client, auth_user):
    _, raw = auth_user
    bad = {"fields": [{"name": "x", "aggregation": "not_a_real_agg"}]}
    data = _call_tool(
        client,
        raw,
        "pipeline_preview",
        {
            "pipeline_id": 42,
            "opportunity_id": 100,
            "schema_override": bad,
        },
    )
    assert data["result"]["structuredContent"]["error"]["code"] == "INVALID_SCHEMA"


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.pipelines.PipelineDataAccess")
def test_pipeline_preview_surfaces_executor_error(mock_pda_cls, client, auth_user):
    _, raw = auth_user
    mock_pda_cls.return_value.get_definition.return_value = MagicMock(
        data={"schema": {"fields": []}},
    )
    mock_pda_cls.return_value.execute_pipeline.return_value = {
        "rows": [],
        "metadata": {"error": "Table 'oh_no' does not exist"},
    }

    data = _call_tool(
        client,
        raw,
        "pipeline_preview",
        {"pipeline_id": 42, "opportunity_id": 100},
    )
    err = data["result"]["structuredContent"]["error"]
    assert err["code"] == "UPSTREAM_ERROR"
    assert "oh_no" in err["message"]


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.pipelines.PipelineDataAccess")
def test_pipeline_preview_not_found(mock_pda_cls, client, auth_user):
    _, raw = auth_user
    mock_pda_cls.return_value.get_definition.return_value = None
    data = _call_tool(
        client,
        raw,
        "pipeline_preview",
        {"pipeline_id": 999, "opportunity_id": 100},
    )
    assert data["result"]["structuredContent"]["error"]["code"] == "NOT_FOUND"


# =============================================================================
# pipeline_sql tests
# =============================================================================


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.pipelines.generate_sql_preview")
@patch("connect_labs.mcp.tools.pipelines.PipelineDataAccess")
def test_pipeline_sql_happy_path(mock_pda_cls, mock_sql, client, auth_user):
    """generate_sql_preview is imported at module-top, so patch here."""
    _, raw = auth_user
    mock_pda_cls.return_value.get_definition.return_value = MagicMock(
        schema={"fields": []},
        data={"schema": {"fields": []}},
    )
    expected_sql_info = {
        "visit_extraction_sql": "SELECT 1",
        "flw_aggregation_sql": None,
        "terminal_stage": "visit_level",
        "field_expressions": {},
        "histogram_expressions": {},
        "computed_fields": [],
    }
    mock_sql.return_value = expected_sql_info

    data = _call_tool(
        client,
        raw,
        "pipeline_sql",
        {"pipeline_id": 42, "opportunity_id": 100},
    )
    assert data["result"]["isError"] is False, data
    content = data["result"]["structuredContent"]
    assert content["sql"] == expected_sql_info
    assert content["used_schema_override"] is False


# --- pipeline_preview multi-opp fan-out -------------------------------------


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.pipelines.PipelineDataAccess")
def test_pipeline_preview_fans_out_across_opportunity_ids(mock_pda_cls, client, auth_user):
    """opportunity_ids triggers per-opp execution; rows get tagged with
    opportunity_id and the totals reflect all merged rows."""
    _, raw = auth_user
    mock_pda_cls.return_value.get_definition.return_value = MagicMock(
        data={"schema": {"fields": [{"name": "f", "aggregation": "count"}]}},
    )

    def _exec(pipeline_id, oid):
        return {"rows": [{"username": f"u{oid}"}], "metadata": {"row_count": 1}}

    mock_pda_cls.return_value.execute_pipeline.side_effect = _exec

    data = _call_tool(
        client,
        raw,
        "pipeline_preview",
        {
            "pipeline_id": 1,
            "opportunity_id": 100,
            "opportunity_ids": [100, 200, 300],
            "sample_size": 10,
        },
    )
    assert data["result"]["isError"] is False, data
    content = data["result"]["structuredContent"]
    # 3 opps × 1 row each
    assert content["row_count_before_sample"] == 3
    assert {r["opportunity_id"] for r in content["rows"]} == {100, 200, 300}
    assert content["opportunity_ids"] == [100, 200, 300]
    assert set(content["per_opp_metadata"].keys()) == {"100", "200", "300"}


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.pipelines.PipelineDataAccess")
def test_pipeline_preview_partial_failure_returns_successful_rows(mock_pda_cls, client, auth_user):
    """If one opp errors but others succeed, we return the successful rows
    and tag the erroring opp in opps_with_errors."""
    _, raw = auth_user
    mock_pda_cls.return_value.get_definition.return_value = MagicMock(
        data={"schema": {"fields": []}},
    )

    def _exec(pipeline_id, oid):
        if oid == 200:
            return {"rows": [], "metadata": {"error": "boom"}}
        return {"rows": [{"username": f"u{oid}"}], "metadata": {"row_count": 1}}

    mock_pda_cls.return_value.execute_pipeline.side_effect = _exec

    data = _call_tool(
        client,
        raw,
        "pipeline_preview",
        {
            "pipeline_id": 1,
            "opportunity_id": 100,
            "opportunity_ids": [100, 200, 300],
        },
    )
    assert data["result"]["isError"] is False
    content = data["result"]["structuredContent"]
    # 2 rows from 100 + 300, 200 errored
    assert content["row_count_before_sample"] == 2
    assert content["metadata"]["opps_with_errors"] == ["200"]


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.pipelines.PipelineDataAccess")
def test_pipeline_preview_error_hint_for_ungrouped_column(mock_pda_cls, client, auth_user):
    """When every opp errors with a known-pattern SQL message, we surface a
    hint pointing at the likely-offending fields (first/last aggregations)."""
    _, raw = auth_user
    mock_def = MagicMock()
    mock_def.data = {
        "schema": {
            "fields": [
                {"name": "c", "path": "x", "aggregation": "count"},
                {"name": "last_v", "path": "x", "aggregation": "last"},
            ],
        },
    }
    mock_pda_cls.return_value.get_definition.return_value = mock_def
    mock_pda_cls.return_value.execute_pipeline.return_value = {
        "rows": [],
        "metadata": {
            "error": 'subquery uses ungrouped column "labs_raw_visit_cache.opportunity_id" from outer query',
        },
    }
    data = _call_tool(
        client,
        raw,
        "pipeline_preview",
        {"pipeline_id": 1, "opportunity_id": 100},
    )
    err = data["result"]["structuredContent"]["error"]
    assert err["code"] == "UPSTREAM_ERROR"
    assert err["details"]["hint"] is not None
    assert "last_v" in err["details"]["hint"]


# --- pipeline_delete ---------------------------------------------------------


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.pipelines.PipelineDataAccess")
def test_pipeline_delete_happy_path(mock_pda_cls, client, auth_user):
    _, raw = auth_user
    mock_pda_cls.return_value.get_definition.return_value = MagicMock(id=1)
    data = _call_tool(
        client,
        raw,
        "pipeline_delete",
        {"pipeline_id": 1, "opportunity_id": 100},
    )
    assert data["result"]["isError"] is False, data
    assert data["result"]["structuredContent"]["deleted"] is True
    mock_pda_cls.return_value.delete_definition.assert_called_once_with(1)


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.pipelines.PipelineDataAccess")
def test_pipeline_delete_not_found(mock_pda_cls, client, auth_user):
    _, raw = auth_user
    mock_pda_cls.return_value.get_definition.return_value = None
    data = _call_tool(
        client,
        raw,
        "pipeline_delete",
        {"pipeline_id": 999, "opportunity_id": 100},
    )
    err = data["result"]["structuredContent"]["error"]
    assert err["code"] == "NOT_FOUND"
    mock_pda_cls.return_value.delete_definition.assert_not_called()


# --- pipeline_preview fields_all_null diagnostic ---------------------------


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.pipelines.PipelineDataAccess")
def test_pipeline_preview_flags_fields_that_extracted_null_in_every_row(mock_pda_cls, client, auth_user):
    """fields_all_null is the canonical signal that a field.path is wrong —
    SQL succeeded, but every row came back null for that field. The response
    names the offending fields and hints at get_form_json_paths for fixing
    them. The hint is ONLY present when there are actual offenders — we don't
    spam the response when everything is healthy."""
    _, raw = auth_user
    mock_pda_cls.return_value.get_definition.return_value = MagicMock(
        data={
            "schema": {
                "fields": [
                    {"name": "visit_count", "aggregation": "count"},
                    {"name": "bad_path_field", "aggregation": "last"},
                ],
            },
        },
    )
    # visit_count looks fine; bad_path_field is null across all rows — classic
    # symptom of a wrong field.path.
    mock_pda_cls.return_value.execute_pipeline.return_value = {
        "rows": [
            {"username": "a", "visit_count": 5, "bad_path_field": None},
            {"username": "b", "visit_count": 3, "bad_path_field": None},
        ],
        "metadata": {"row_count": 2},
    }

    data = _call_tool(
        client,
        raw,
        "pipeline_preview",
        {"pipeline_id": 1, "opportunity_id": 100},
    )
    assert data["result"]["isError"] is False, data
    content = data["result"]["structuredContent"]
    assert content["fields_all_null"] == ["bad_path_field"]
    assert content["fields_all_null_hint"] is not None
    assert "get_form_json_paths" in content["fields_all_null_hint"]


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.pipelines.PipelineDataAccess")
def test_pipeline_preview_clean_response_has_no_null_hint(mock_pda_cls, client, auth_user):
    """When every custom field has at least one non-null value, the hint
    field is null — the response stays lean for healthy pipelines."""
    _, raw = auth_user
    mock_pda_cls.return_value.get_definition.return_value = MagicMock(
        data={"schema": {"fields": [{"name": "visit_count", "aggregation": "count"}]}},
    )
    mock_pda_cls.return_value.execute_pipeline.return_value = {
        "rows": [{"username": "a", "visit_count": 5}],
        "metadata": {"row_count": 1},
    }
    data = _call_tool(
        client,
        raw,
        "pipeline_preview",
        {"pipeline_id": 1, "opportunity_id": 100},
    )
    content = data["result"]["structuredContent"]
    assert content["fields_all_null"] == []
    assert content["fields_all_null_hint"] is None


# --- pipeline_preview fields_suspect diagnostic ----------------------------
#
# The sibling of fields_all_null, for the class it is structurally blind to: a
# field that extracted the WRONG value rather than none. dimagi-internal/ace#2431
# -- a `count` over the JSONB column `flag_reason` returned each worker's
# total_visits (235 / 315 / 260) where the truth was 17 / 9 / 11, and a filter on
# the same column matched zero rows. Both were non-null, so fields_all_null was
# empty in every case and a reviewer had no way to know the number was the row
# count.


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.pipelines.PipelineDataAccess")
def test_pipeline_preview_flags_a_count_equal_to_the_row_count(mock_pda_cls, client, auth_user):
    _, raw = auth_user
    mock_pda_cls.return_value.get_definition.return_value = MagicMock(
        data={"schema": {"fields": [{"name": "held_for_review", "path": "flag_reason", "aggregation": "count"}]}},
    )
    mock_pda_cls.return_value.execute_pipeline.return_value = {
        "rows": [
            {"username": "a", "total_visits": 235, "held_for_review": 235},
            {"username": "b", "total_visits": 315, "held_for_review": 315},
        ],
        "metadata": {"row_count": 2},
    }
    data = _call_tool(client, raw, "pipeline_preview", {"pipeline_id": 1, "opportunity_id": 100})
    content = data["result"]["structuredContent"]

    assert content["fields_all_null"] == [], "the defect is invisible to the NULL-only signal"
    assert [f["name"] for f in content["fields_suspect"]] == ["held_for_review"]
    assert content["fields_suspect"][0]["signal"] == "equals_row_count"
    assert content["fields_suspect_hint"] is not None


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.pipelines.PipelineDataAccess")
def test_pipeline_preview_flags_a_filter_that_matched_nothing_anywhere(mock_pda_cls, client, auth_user):
    _, raw = auth_user
    mock_pda_cls.return_value.get_definition.return_value = MagicMock(
        data={
            "schema": {
                "fields": [
                    {
                        "name": "outlier_holds",
                        "path": "flag_reason",
                        "aggregation": "count",
                        "filter_path": "flag_reason",
                        "filter_value": "response_pattern_outlier",
                    }
                ]
            }
        },
    )
    mock_pda_cls.return_value.execute_pipeline.return_value = {
        "rows": [
            {"username": "a", "total_visits": 235, "outlier_holds": 0},
            {"username": "b", "total_visits": 315, "outlier_holds": 0},
        ],
        "metadata": {"row_count": 2},
    }
    data = _call_tool(client, raw, "pipeline_preview", {"pipeline_id": 1, "opportunity_id": 100})
    content = data["result"]["structuredContent"]

    assert content["fields_all_null"] == [], "zero is not null"
    assert [f["signal"] for f in content["fields_suspect"]] == ["filter_matched_nothing"]


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.pipelines.PipelineDataAccess")
def test_pipeline_preview_leaves_a_healthy_count_alone(mock_pda_cls, client, auth_user):
    """A count that differs from total_visits on any row is not the signature,
    and a healthy response stays lean -- this is a report, not a gate, so a
    false positive costs a reader's attention on every preview."""
    _, raw = auth_user
    mock_pda_cls.return_value.get_definition.return_value = MagicMock(
        data={"schema": {"fields": [{"name": "held_for_review", "path": "flag_reason", "aggregation": "count"}]}},
    )
    mock_pda_cls.return_value.execute_pipeline.return_value = {
        "rows": [
            {"username": "a", "total_visits": 235, "held_for_review": 235},
            {"username": "b", "total_visits": 315, "held_for_review": 9},
        ],
        "metadata": {"row_count": 2},
    }
    data = _call_tool(client, raw, "pipeline_preview", {"pipeline_id": 1, "opportunity_id": 100})
    content = data["result"]["structuredContent"]

    assert content["fields_suspect"] == []
    assert content["fields_suspect_hint"] is None


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.pipelines.PipelineDataAccess")
def test_pipeline_preview_does_not_flag_an_empty_opportunity(mock_pda_cls, client, auth_user):
    """total_visits = 0 makes "count equals the row count" trivially true for
    every field. An opportunity with no visits is not a defect."""
    _, raw = auth_user
    mock_pda_cls.return_value.get_definition.return_value = MagicMock(
        data={"schema": {"fields": [{"name": "held_for_review", "path": "flag_reason", "aggregation": "count"}]}},
    )
    mock_pda_cls.return_value.execute_pipeline.return_value = {
        "rows": [{"username": "a", "total_visits": 0, "held_for_review": 0}],
        "metadata": {"row_count": 1},
    }
    data = _call_tool(client, raw, "pipeline_preview", {"pipeline_id": 1, "opportunity_id": 100})

    assert data["result"]["structuredContent"]["fields_suspect"] == []


# =============================================================================
# pipeline_preview over a CommCare HQ source reads HQ with the caller's own login
# =============================================================================
#
# These run the real AnalysisPipeline down to the HQ fetcher. The preview used to build it
# without the caller's stored HQ token, so every cchq_forms / cchq_cases preview failed with
# CCHQHeadlessError, was reported as a labs error, and told the caller to use the web UI.

HQ_FETCHERS = {
    "cchq_forms": "connect_labs.labs.analysis.backends.sql.cchq_fetcher.iter_cchq_forms_as_visit_dicts",
    "cchq_cases": "connect_labs.labs.analysis.backends.sql.cchq_cases_fetcher.fetch_cchq_cases_as_visit_dicts",
}


def _hq_schema(source_type):
    source = {
        "type": source_type,
        "domain": "a-domain",
        "app_id": "app",
        "form_name": "Register",
        "case_type": "mother",
    }
    return {"data_source": source, "terminal_stage": "visit_level", "fields": [{"name": "age", "path": "form.age"}]}


@pytest.fixture
def hq_preview(auth_user, monkeypatch):
    """Preview an HQ pipeline, saved or as an override, with the caller's HQ login being `login`."""
    from connect_labs.labs.analysis import pipeline as pipeline_module
    from connect_labs.labs.integrations.commcare import cchq_tokens
    from connect_labs.workflow.data_access import PipelineDataAccess

    captured = MagicMock()
    monkeypatch.setattr(pipeline_module.sentry_sdk, "capture_exception", captured)

    def go(source_type, *, login, override):
        def stored(user):
            assert user == auth_user[0], "the caller's own login"
            if login is None:
                raise cchq_tokens.CCHQTokenError("no stored HQ login")
            return login

        schema = _hq_schema(source_type)
        definition = MagicMock(data={"schema": schema}, schema=schema)
        definition.name = "HQ"
        monkeypatch.setattr(cchq_tokens, "get_valid_cchq_access_token", stored)
        monkeypatch.setattr(PipelineDataAccess, "get_definition", lambda self, pipeline_id: definition)
        arguments = {"pipeline_id": 42, "opportunity_id": 100}
        if override:
            arguments["schema_override"] = schema
        return _call_tool(None, auth_user[1], "pipeline_preview", arguments)["result"]

    go.captured = captured
    return go


@pytest.mark.django_db
@pytest.mark.parametrize("override", [False, True], ids=["saved", "override"])
@pytest.mark.parametrize("source_type", list(HQ_FETCHERS))
def test_pipeline_preview_reads_hq_with_the_callers_login(hq_preview, monkeypatch, source_type, override):
    from connect_labs.workflow.visit_cache import current_cchq_token

    seen = []

    def fetch(*args, cchq_access_token=None, **kwargs):
        seen.append(current_cchq_token(cchq_access_token))
        return []

    monkeypatch.setattr(HQ_FETCHERS[source_type], fetch)
    result = hq_preview(source_type, login="hq-token", override=override)
    assert result["isError"] is False, result
    assert seen == ["hq-token"]


@pytest.mark.django_db
@pytest.mark.parametrize("override", [False, True], ids=["saved", "override"])
@pytest.mark.parametrize("source_type", list(HQ_FETCHERS))
def test_pipeline_preview_without_an_hq_login_says_to_connect_it(hq_preview, caplog, source_type, override):
    """The caller's to fix: told where, and not reported as a labs error."""
    result = hq_preview(source_type, login=None, override=override)
    err = result["structuredContent"]["error"]
    assert "/labs/commcare/initiate/" in err["message"]
    assert err["details"]["headless_cchq_forms"] is True
    assert not hq_preview.captured.called
    assert not [r for r in caplog.records if r.levelname == "ERROR" and "analysis.pipeline" in r.name]


def test_a_caller_that_never_looked_for_an_hq_login_is_still_a_labs_error(monkeypatch):
    from connect_labs.labs.analysis import pipeline as pipeline_module
    from connect_labs.labs.integrations.commcare.api_client import CCHQHeadlessError

    captured = MagicMock()
    monkeypatch.setattr(pipeline_module.sentry_sdk, "capture_exception", captured)
    pipeline = pipeline_module.AnalysisPipeline(access_token="t")
    monkeypatch.setattr(pipeline, "_check_drive_access", MagicMock(side_effect=CCHQHeadlessError("no login")))
    with pytest.raises(pipeline_module.AnalysisPipelineError):
        pipeline.stream_analysis_ignore_events(MagicMock(), 100)
    assert captured.called


@pytest.mark.django_db
@patch("connect_labs.mcp.tools.pipelines.PipelineDataAccess")
def test_pipeline_preview_connect_csv_pipeline_works_without_request(mock_pda_cls, client, auth_user):
    """connect_csv pipelines have no Django-session dependency and must work
    cleanly when invoked via MCP (no request object). This is the canonical
    "does my schema fix extract data" tool — it has to work for non-cchq
    pipelines via the MCP entry point."""
    _, raw = auth_user
    mock_pda_cls.return_value.get_definition.return_value = MagicMock(
        data={"schema": {"data_source": {"type": "connect_csv"}}},
    )
    mock_pda_cls.return_value.execute_pipeline.return_value = {
        "rows": [{"flw_id": "a", "visits": 5}],
        "metadata": {"row_count": 1, "from_cache": False},
    }

    data = _call_tool(
        client,
        raw,
        "pipeline_preview",
        {"pipeline_id": 42, "opportunity_id": 100, "sample_size": 10},
    )
    assert data["result"]["isError"] is False, data
    content = data["result"]["structuredContent"]
    assert content["row_count_before_sample"] == 1
    assert content["rows"][0]["flw_id"] == "a"
