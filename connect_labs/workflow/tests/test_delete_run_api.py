"""The Delete control on a saved run's row of the workflow list (#3643).

Its permission is the workflow's: the run is read and deleted with the person's own Connect token,
so a run they cannot reach is "not found" and nothing is deleted.

THIS REPOSITORY IS PUBLIC. Every name here is invented.
"""

from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.test import RequestFactory

from config import celery_app
from connect_labs.workflow import views

pytestmark = pytest.mark.django_db


def _request(token="t"):
    request = RequestFactory().post("/labs/workflow/api/run/22/delete/")
    request.user = get_user_model().objects.create(username="someone")
    request.session = {"labs_oauth": {"access_token": token}} if token else {}
    return request


def _run():
    return SimpleNamespace(id=22, definition_id=11, opportunity_id=7, program_id=None, state={}, data={})


def test_without_a_connect_session_nothing_is_read_or_deleted():
    with patch("connect_labs.workflow.views.WorkflowDataAccess") as wda:
        response = views.delete_run_api(_request(token=None), 22)

    assert response.status_code == 401
    wda.assert_not_called()


def test_a_run_the_person_cannot_reach_is_not_found_and_not_deleted():
    with patch("connect_labs.workflow.views.WorkflowDataAccess") as wda:
        wda.return_value.get_run.return_value = None
        response = views.delete_run_api(_request(), 22)

    assert response.status_code == 404
    wda.return_value.delete_run.assert_not_called()


def test_a_reachable_run_is_deleted_with_its_audit_sessions():
    with patch("connect_labs.workflow.views.WorkflowDataAccess") as wda:
        wda.return_value.get_run.return_value = _run()
        wda.return_value.delete_run.return_value = {"run": 1, "audit_sessions": 2}
        response = views.delete_run_api(_request(), 22)

    assert response.status_code == 200
    wda.return_value.delete_run.assert_called_once_with(22, delete_linked=True, even_if_kept=False)
    wda.return_value.delete_definition.assert_not_called()


def test_a_running_job_is_stopped_first():
    run = _run()
    run.state = {"active_job": {"status": "running", "job_id": "job-1"}}
    with (
        patch("connect_labs.workflow.views.WorkflowDataAccess") as wda,
        patch.object(celery_app.control, "revoke") as revoke,
    ):
        wda.return_value.get_run.return_value = run
        wda.return_value.delete_run.return_value = {"run": 1, "audit_sessions": 0}
        response = views.delete_run_api(_request(), 22)

    revoke.assert_called_once_with("job-1", terminate=True)
    assert response.status_code == 200
    assert b'"job_cancelled": true' in response.content
