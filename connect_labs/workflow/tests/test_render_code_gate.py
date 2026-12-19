"""The render-code save gate (render_code_lint.render_code_problem): not empty, not oversized,
parses (JSX included, wrapped as compileRenderCode wraps it), defines WorkflowUI."""

from pathlib import Path

import pytest

from connect_labs.workflow.render_code_lint import MAX_RENDER_CODE_BYTES, render_code_problem

TEMPLATE_DIR = Path(__file__).resolve().parents[1] / "templates"


def _shipped_renders():
    from connect_labs.workflow.templates import TEMPLATES

    for key, template in sorted(TEMPLATES.items()):
        if template.get("render_code"):
            yield f"template:{key}", template["render_code"]
    for path in sorted(TEMPLATE_DIR.glob("*_render.js")):
        yield f"file:{path.name}", path.read_text()


SHIPPED = list(_shipped_renders())


def test_there_are_shipped_renders_to_check():
    assert len(SHIPPED) > 40


@pytest.mark.parametrize("name,code", SHIPPED, ids=[n for n, _ in SHIPPED])
def test_every_render_labs_ships_passes_the_gate(name, code):
    """A false refusal would stop all authoring on a workflow: everything labs itself ships must pass."""
    assert render_code_problem(code) is None


@pytest.mark.parametrize(
    "code",
    [
        "function WorkflowUI({ definition }) { return <div className='a'>Don't {definition.name}</div>; }",
        "const WorkflowUI = (props) => <>{props.x?.y ?? 'none'}</>;",
        "let WorkflowUI; WorkflowUI = () => null;",  # declared, assigned later
        "var WorkflowUI = function () { return null; };",
        "class WorkflowUI extends React.Component { #n = 1; render() { return null; } }",
        "function helper(a) { return a / 2 / 3; }\nconst re = /a\\/b[/]c/g;\nfunction WorkflowUI() { return null; }",
        # A top-level return is legal: the runner wraps the code in a function.
        "function WorkflowUI() { return null; }\nreturn WorkflowUI;",
        "async function load() { for await (const x of y) {} }\nfunction WorkflowUI() { return `t ${1 + 1}`; }",
    ],
)
def test_valid_render_code_passes(code):
    assert render_code_problem(code) is None


@pytest.mark.parametrize(
    "code,expected",
    [
        ("function WorkflowUI() { return <div><span>x</div>; }", "does not parse at line 1"),
        ("function WorkflowUI() {\n  const x = ;\n  return null;\n}", "does not parse at line 2"),
        ("function WorkflowUI() {\n  if (a) {\n    return 1;\n}", "something opened is never closed"),
        ("function Report() { return null; }", "must define its component"),
        ("function outer() { function WorkflowUI() { return null; } }", "must define its component"),
        ("", "empty"),
        ("   \n", "empty"),
        (None, "empty"),
    ],
)
def test_broken_render_code_is_refused_with_a_reason(code, expected):
    problem = render_code_problem(code)
    assert problem and expected in problem, problem


def test_oversized_render_code_is_refused_before_it_is_parsed():
    code = "function WorkflowUI() { return null; }\n" + "// x\n" * (MAX_RENDER_CODE_BYTES // 4)
    assert "exceeds" in render_code_problem(code)


def test_the_mcp_write_tools_refuse_code_that_does_not_parse():
    from connect_labs.mcp.tool_registry import MCPToolError
    from connect_labs.mcp.tools.workflows import _validate_render_code

    with pytest.raises(MCPToolError) as exc:
        _validate_render_code("function WorkflowUI() { return <div>; }")
    assert "does not parse" in str(exc.value)
    _validate_render_code("function WorkflowUI() { return <div/>; }")


def test_a_template_draft_that_does_not_parse_cannot_be_published():
    from unittest.mock import MagicMock, patch

    from connect_labs.workflow import template_workflows as tw

    template = MagicMock(workflow_id=7, public=False)
    home = MagicMock()
    draft = MagicMock(data={"render_code": "function WorkflowUI() { return <div>; }"})
    with (
        patch.object(tw, "require_edit"),
        patch.object(tw, "read_draft", return_value=draft),
        pytest.raises(tw.TemplateWorkflowError) as exc,
    ):
        tw.publish_draft(home, template, user=None)
    assert exc.value.code == "INVALID_JSX" and "does not parse" in str(exc.value)
    home.labs_api.create_record.assert_not_called()
