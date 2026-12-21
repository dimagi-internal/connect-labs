"""The web side of render code versions: the editor's save, the history and the rollback endpoints.

Before: `save_render_code_api` wrote `version=1` on every save ("TODO: implement versioning"),
resetting the counter the MCP tools use for optimistic concurrency, and skipped the size check
every other save path makes.
"""

import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from connect_labs.workflow.render_code_lint import MAX_RENDER_CODE_BYTES
from connect_labs.workflow.render_code_versions import RenderCodeVersionConflict

GOOD = "function WorkflowUI() { return null; }"


def _req(rf, path, body=None, method="post"):
    if method == "post":
        request = rf.post(path, data=json.dumps(body or {}), content_type="application/json")
    else:
        request = rf.get(path, body or {})
    request.user = SimpleNamespace(is_authenticated=True, username="amina")
    return request


def _workflow():
    return SimpleNamespace(id=5230, data={"name": "W"}, name="W")


@pytest.fixture
def wda():
    with patch("connect_labs.workflow.views.WorkflowDataAccess") as cls:
        instance = cls.return_value
        instance.get_definition.return_value = _workflow()
        instance.save_render_code.return_value = SimpleNamespace(id=42, version=7)
        yield instance


def test_save_is_a_new_version_with_the_editors_expected_version(rf, wda):
    from connect_labs.workflow.views import save_render_code_api

    response = save_render_code_api(
        _req(rf, "/x/", {"component_code": GOOD, "expected_version": 6, "note": "fix the header"}), 5230
    )

    assert response.status_code == 200, response.content
    assert json.loads(response.content)["version"] == 7
    kwargs = wda.save_render_code.call_args.kwargs
    assert kwargs["expected_version"] == 6 and kwargs["note"] == "fix the header"
    assert kwargs["source"] == "web" and kwargs["author"] == "amina"
    assert "version" not in kwargs, "the server numbers versions; the editor no longer sends version=1"


def test_a_stale_save_is_refused_with_409(rf, wda):
    from connect_labs.workflow.views import save_render_code_api

    wda.save_render_code.side_effect = RenderCodeVersionConflict(8, 6)
    response = save_render_code_api(_req(rf, "/x/", {"component_code": GOOD, "expected_version": 6}), 5230)

    assert response.status_code == 409
    body = json.loads(response.content)
    assert body["code"] == "VERSION_CONFLICT" and body["server_version"] == 8


def test_oversized_code_is_refused_before_anything_is_written(rf, wda):
    """The size check every other save makes (render_code_problem); this endpoint skipped it."""
    from connect_labs.workflow.views import save_render_code_api

    big = "// " + "x" * (MAX_RENDER_CODE_BYTES + 1)
    response = save_render_code_api(_req(rf, "/x/", {"component_code": big}), 5230)

    assert response.status_code == 400
    wda.save_render_code.assert_not_called()


@pytest.mark.parametrize("bad", ["7", True, 1.5])
def test_a_malformed_expected_version_is_refused(rf, wda, bad):
    from connect_labs.workflow.views import save_render_code_api

    response = save_render_code_api(_req(rf, "/x/", {"component_code": GOOD, "expected_version": bad}), 5230)
    assert response.status_code == 400
    wda.save_render_code.assert_not_called()


def test_history_lists_versions_without_code_and_one_with_code(rf, wda):
    from connect_labs.workflow.views import render_code_versions_api

    v1 = SimpleNamespace(id=1, data={"number": 1, "component_code": "a", "author": "amina", "note": "n"})
    v2 = SimpleNamespace(id=2, data={"number": 2, "component_code": "b", "source": "web"})
    wda.list_render_code_versions.return_value = [v2, v1]
    wda.get_render_code.return_value = SimpleNamespace(version=2)
    wda.get_render_code_version.return_value = v1

    listed = json.loads(render_code_versions_api(_req(rf, "/x/", method="get"), 5230).content)
    assert listed["current_version"] == 2
    assert [v["number"] for v in listed["versions"]] == [2, 1]
    assert all("component_code" not in v for v in listed["versions"])

    one = json.loads(render_code_versions_api(_req(rf, "/x/", {"number": "1"}, method="get"), 5230).content)
    assert one["version"]["component_code"] == "a" and one["version"]["author"] == "amina"


def test_rollback_restores_a_version_as_a_new_one(rf, wda):
    from connect_labs.workflow.views import rollback_render_code_api

    wda.get_render_code_version.return_value = SimpleNamespace(component_code=GOOD)
    wda.rollback_render_code.return_value = SimpleNamespace(version=9)

    response = rollback_render_code_api(_req(rf, "/x/", {"to_version": 3, "expected_version": 8}), 5230)

    assert response.status_code == 200, response.content
    assert json.loads(response.content) == {
        "success": True,
        "definition_id": 5230,
        "restored_version": 3,
        "version": 9,
    }
    args, kwargs = wda.rollback_render_code.call_args
    assert args == (5230, 3) and kwargs["expected_version"] == 8 and kwargs["author"] == "amina"


def test_rollback_refuses_code_the_save_gate_refuses_and_says_why(rf, wda):
    from connect_labs.workflow.views import rollback_render_code_api

    wda.get_render_code_version.return_value = SimpleNamespace(component_code="   ")
    response = rollback_render_code_api(_req(rf, "/x/", {"to_version": 3}), 5230)

    assert response.status_code == 400
    assert "Version 3 cannot be restored" in json.loads(response.content)["error"]
    wda.rollback_render_code.assert_not_called()


def test_rollback_of_a_workflow_that_follows_its_template_is_refused(rf, wda):
    from connect_labs.workflow.views import rollback_render_code_api

    wda.get_definition.return_value = SimpleNamespace(
        id=5230, data={"render_source": {"template": "kmc_opp_report"}}, name="W", template_type="kmc_opp_report"
    )
    response = rollback_render_code_api(_req(rf, "/x/", {"to_version": 1}), 5230)

    assert response.status_code == 409
    wda.rollback_render_code.assert_not_called()


def test_rollback_needs_a_version_number(rf, wda):
    from connect_labs.workflow.views import rollback_render_code_api

    assert rollback_render_code_api(_req(rf, "/x/", {"to_version": "3"}), 5230).status_code == 400
    assert rollback_render_code_api(_req(rf, "/x/", {}), 5230).status_code == 400


def _raw(rf, body: str):
    request = rf.post("/x/", data=body, content_type="application/json")
    request.user = SimpleNamespace(is_authenticated=True, username="amina")
    return request


@pytest.mark.parametrize("body", ['["component_code"]', '"x"', "7", "null"])
def test_a_body_that_is_not_a_json_object_is_a_400_not_a_500(rf, wda, body):
    from connect_labs.workflow.views import rollback_render_code_api, save_render_code_api

    assert save_render_code_api(_raw(rf, body), 5230).status_code == 400
    assert rollback_render_code_api(_raw(rf, body), 5230).status_code == 400
    wda.save_render_code.assert_not_called()
    wda.rollback_render_code.assert_not_called()


def test_saving_render_code_for_a_workflow_the_user_cannot_read_writes_nothing(rf, wda):
    from connect_labs.workflow.views import save_render_code_api

    wda.get_definition.return_value = None
    response = save_render_code_api(_req(rf, "/x/", {"component_code": GOOD}), 5230)

    assert response.status_code == 404
    wda.save_render_code.assert_not_called()


@pytest.mark.parametrize("number", ["²", "1.5", "-1", "one"])
def test_a_version_number_that_is_not_ascii_digits_is_a_400(rf, wda, number):
    from connect_labs.workflow.views import render_code_versions_api

    response = render_code_versions_api(_req(rf, "/x/", {"number": number}, method="get"), 5230)
    assert response.status_code == 400
    wda.get_render_code_version.assert_not_called()


def test_a_version_gone_between_the_check_and_the_rollback_is_a_404(rf, wda):
    from connect_labs.workflow.render_code_versions import RenderCodeVersionNotFound
    from connect_labs.workflow.views import rollback_render_code_api

    wda.get_render_code_version.return_value = SimpleNamespace(component_code=GOOD)
    wda.rollback_render_code.side_effect = RenderCodeVersionNotFound("gone")
    response = rollback_render_code_api(_req(rf, "/x/", {"to_version": 3}), 5230)

    assert response.status_code == 404
