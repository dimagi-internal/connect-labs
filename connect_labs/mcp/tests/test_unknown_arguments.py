"""An argument a tool does not take, or one it needs and did not get, is refused by name, not raised as a
TypeError traceback.

data_chat_eval (header-matches-raw): the run-page agent passed data_query's `workflow` to
data_workflow_context and got "TypeError: ... unexpected keyword argument 'workflow'" with
the server's traceback.
"""

import pytest
from canopy_sdk.testing.built_once import built_once

from connect_labs.mcp.testing import call_tool, mint_token
from connect_labs.users.models import User


@built_once
def raw_pat(db):
    user = User.objects.create(username="unknown-args")
    _, raw = mint_token(user, name="t")
    return raw


@pytest.mark.django_db
def test_an_argument_the_tool_does_not_take_is_refused_saying_what_it_takes(raw_pat):
    out = call_tool(raw_pat, "data_workflow_context", {"workflow": {"id": 9027, "program_id": 10121}})
    error = out["result"]["structuredContent"]["error"]
    assert error["code"] == "INVALID_SCHEMA"
    assert error["details"]["reason"] == "unknown_argument" and error["details"]["unknown"] == ["workflow"]
    assert "definition_id" in error["message"] and "Traceback" not in error["message"]


@pytest.mark.django_db
def test_a_tool_taking_any_keyword_is_not_second_guessed(raw_pat):
    from connect_labs.mcp import server
    from connect_labs.mcp.tool_registry import get_tool

    spec = get_tool("data_query")
    assert server._unknown_arguments(spec, {"sql": "select 1", "opportunity_ids": [1], "wait": True}) == []
    assert server._unknown_arguments(spec, {"sql": "select 1", "bogus": 1}) == ["bogus"]


@pytest.mark.django_db
def test_an_argument_the_tool_needs_is_asked_for_by_name(raw_pat):
    out = call_tool(raw_pat, "list_funds", {})
    error = out["result"]["structuredContent"]["error"]
    assert error["code"] == "INVALID_SCHEMA"
    assert error["details"] == {"reason": "missing_argument", "missing": ["program_id"]}
    assert "Traceback" not in error["message"]


def test_a_required_argument_the_handler_can_do_without_is_not_asked_for():
    from connect_labs.mcp import server
    from connect_labs.mcp.tool_registry import Tool

    def handler(user, a, b=None):
        return {}

    spec = Tool(name="t", description="d", input_schema={"required": ["a", "b"]}, handler=handler, is_write=False)
    assert server._missing_arguments(spec, {}) == ["a"]
    assert server._missing_arguments(spec, {"a": None}) == []
