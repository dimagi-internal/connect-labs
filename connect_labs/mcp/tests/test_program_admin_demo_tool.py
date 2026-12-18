"""program_admin_demo_seed names its opportunities inside opps[], out of the
dispatcher's labs-only gate, so the tool checks each one itself."""

from unittest.mock import patch

import pytest

import connect_labs.mcp.tools.program_admin_demo  # noqa: F401 — trigger @register
from connect_labs.mcp.tool_registry import MCPToolError, get_tool


def _opps(opp_id):
    return [{"opportunity_id": opp_id, "label": "A", "network_manager": "nm", "flws": [{}]}]


def test_each_nested_opportunity_passes_the_labs_only_gate():
    def deny(user, opportunity_id):
        return "labs-only opportunity 10050 is not accessible to your account" if opportunity_id == 10050 else None

    with (
        patch("connect_labs.labs.synthetic.access.labs_only_target_denied_reason", side_effect=deny),
        patch("connect_labs.mcp.tools.program_admin_demo._seed") as seed,
    ):
        with pytest.raises(MCPToolError) as exc:
            get_tool("program_admin_demo_seed").handler(user=object(), weeks=["2026-11-02"], opps=_opps(10050))
    assert exc.value.code == "PERMISSION_DENIED"
    seed.assert_not_called()


def test_a_real_connect_opportunity_is_refused():
    # cleanup_first deletes the opp's runs, audits and tasks and writes invented ones:
    # never on a real Connect opportunity, whatever the caller's membership.
    with patch("connect_labs.mcp.tools.program_admin_demo._seed") as seed:
        with pytest.raises(MCPToolError) as exc:
            get_tool("program_admin_demo_seed").handler(user=object(), weeks=["2026-11-02"], opps=_opps(25))
    assert exc.value.code == "PERMISSION_DENIED"
    assert "not a labs-only id" in exc.value.message
    seed.assert_not_called()
