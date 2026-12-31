"""Connect's 404 on a read -- not there, or not this person's to read -- is a 404 here too.

The records client raises it, so a view's catch-all turned it into a 500 and an error log:
someone opening a program they are not in read as a labs fault.
"""

import logging
from unittest.mock import MagicMock, patch

import pytest

from connect_labs.labs.integrations.connect.api_client import LabsAPIError
from connect_labs.workflow import views

pytestmark = pytest.mark.django_db

WORKFLOW = "connect_labs.workflow.views.WorkflowDataAccess"
PIPELINE = "connect_labs.workflow.data_access.PipelineDataAccess"

READS = [
    pytest.param("run_history_api", WORKFLOW, "list_runs", "keys=meta&program_id=46", id="run-history"),
    pytest.param("get_run_api", WORKFLOW, "get_run", "program_id=46", id="run"),
    pytest.param("get_snapshot_api", WORKFLOW, "get_run", "program_id=46", id="snapshot"),
    pytest.param("preview_snapshot_api", WORKFLOW, "get_run", "program_id=46", id="snapshot-preview"),
    pytest.param("render_code_versions_api", WORKFLOW, "get_definition", "program_id=46", id="code-versions"),
    pytest.param("get_pipeline_definition_api", PIPELINE, "get_definition", "program_id=46", id="pipeline"),
    pytest.param("get_pipeline_sql_preview_api", PIPELINE, "get_definition", "opportunity_id=765", id="pipeline-sql"),
]


def _answer(rf, view, access_path, method, query, error):
    request = rf.get(f"/labs/workflow/api/x/?{query}")
    request.user = MagicMock(is_authenticated=True)
    request.labs_context = {"opportunity_id": 765} if "opportunity_id" in query else {"program_id": 46}
    request.session = {"labs_oauth": {"access_token": "t", "organization_data": {}}}
    access = MagicMock()
    getattr(access, method).side_effect = error
    with (
        patch(access_path, return_value=access),
        patch("connect_labs.workflow.views.declared_reads.refusal", return_value=None),
    ):
        response = getattr(views, view)(request, 31971)
    assert getattr(access, method).called
    return response


@pytest.mark.parametrize("view, access_path, method, query", READS)
def test_connects_404_is_passed_on_and_is_not_an_error(rf, caplog, view, access_path, method, query):
    error = LabsAPIError("Client error '404 Not Found' for url 'https://connect/export/'", status_code=404)
    with caplog.at_level(logging.INFO):
        response = _answer(rf, view, access_path, method, query, error)
    assert response.status_code == 404
    assert b"do not have access" in response.content
    assert b"export" not in response.content
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


@pytest.mark.parametrize(
    "error", [LabsAPIError("bad gateway", status_code=502), LabsAPIError("no answer"), KeyError("x")]
)
@pytest.mark.parametrize("view, access_path, method, query", READS)
def test_any_other_failure_is_still_an_error(rf, caplog, view, access_path, method, query, error):
    response = _answer(rf, view, access_path, method, query, error)
    assert response.status_code == 500
    assert [r for r in caplog.records if r.levelno >= logging.ERROR]
