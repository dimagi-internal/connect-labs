"""Who may read and write audit reviews through the API."""

import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from django.contrib.auth.models import AnonymousUser
from django.test import RequestFactory

from connect_labs.audit_reviews import api_views, service

pytestmark = pytest.mark.django_db

WORKFLOW = 900
SOURCE_WF = 800


def _definition(**config):
    cfg = {"audit_source_workflow_id": SOURCE_WF, "read_workflows": [SOURCE_WF]}
    cfg.update(config)
    return SimpleNamespace(id=WORKFLOW, data={"config": cfg})


@pytest.fixture
def dao(monkeypatch):
    fake = MagicMock()
    fake.get_definition.return_value = _definition()
    fake.list_runs.return_value = []
    monkeypatch.setattr("connect_labs.workflow.data_access.WorkflowDataAccess", lambda **kw: fake)
    monkeypatch.setattr(api_views, "_scope", lambda request: {"opportunity_id": 10301})
    return fake


def _user(staff=True):
    return SimpleNamespace(
        is_authenticated=True, is_staff=staff, email="someone@example.org", name="Staff One", pk=None
    )


def _get(user, **headers):
    request = RequestFactory().get(f"/labs/audit-reviews/api/{WORKFLOW}/world/?opportunity_id=10301", **headers)
    request.user = user
    return api_views.world_api(request, WORKFLOW)


def test_anonymous_gets_a_bare_401(dao):
    assert _get(AnonymousUser()).status_code == 401


def test_only_dimagi_staff(dao):
    assert _get(_user(staff=False)).status_code == 403


def test_a_sandboxed_call_reads_only_its_own_workflow(dao):
    assert _get(_user(), HTTP_X_LABS_SANDBOX_FOR=str(WORKFLOW + 1)).status_code == 403


def test_a_workflow_the_viewer_cannot_read_is_not_found(dao):
    dao.get_definition.return_value = None
    assert _get(_user()).status_code == 404


def test_the_followed_report_must_be_declared(dao):
    dao.get_definition.return_value = _definition(read_workflows=[])
    assert _get(_user()).status_code == 403


def test_staff_read_the_world(dao):
    response = _get(_user(), HTTP_X_LABS_SANDBOX_FOR=str(WORKFLOW))
    assert response.status_code == 200
    body = json.loads(response.content)
    assert body["source"]["source_workflow_id"] == SOURCE_WF
    dao.close.assert_called()


def test_a_refused_decision_is_a_409_with_the_reason(dao, monkeypatch):
    def refuse(*a, **k):
        raise service.Refused("Closed – other needs a note.")

    monkeypatch.setattr(service, "record_decisions", refuse)
    request = RequestFactory().post(
        f"/labs/audit-reviews/api/{WORKFLOW}/decisions/",
        data=json.dumps({"decisions": [{"kind": "close", "entity": "program", "status": "closed_other"}]}),
        content_type="application/json",
    )
    request.user = _user()
    response = api_views.decisions_api(request, WORKFLOW)
    assert response.status_code == 409
    assert json.loads(response.content)["error"] == "Closed – other needs a note."


def test_a_failure_says_which_step_failed_and_how(dao, monkeypatch):
    def broken(source):
        raise TypeError("'>' not supported")

    monkeypatch.setattr(service, "world", broken)
    response = _get(_user())
    assert response.status_code == 500
    error = json.loads(response.content)["error"]
    assert "working out the reviews" in error and "TypeError" in error
    assert "not supported" not in error  # the type, not the message: messages can carry data


def test_opportunity_names_come_from_the_viewers_session_only():
    request = RequestFactory().get("/")
    request.session = {
        "labs_oauth": {
            "organization_data": {
                "opportunities": [{"id": 1, "name": "KMC Uganda"}, {"id": 2, "name": "Not in these reviews"}]
            }
        }
    }
    payload = {"D": {"source": {"opportunities": [{"id": 1}, {"id": 3}]}}}
    assert api_views._opportunity_names(request, payload) == {"1": "KMC Uganda"}


def _definitions(dao, monkeypatch, *, validated=lambda request, pid: pid, **headers):
    """Call definitions/ with the shared explain answer stubbed: returns (response, calls)."""
    from connect_labs.workflow import views

    calls = []

    def explain(request, definition_id, *, program_hint):
        calls.append((definition_id, program_hint))
        return views.JsonResponse({"indicators": [{"id": request.GET.get("indicators")}]})

    monkeypatch.setattr(views, "explain_definitions_response", explain)
    monkeypatch.setattr(views, "_validated_program_id", validated)
    request = RequestFactory().get(
        f"/labs/audit-reviews/api/{WORKFLOW}/definitions/?opportunity_id=10301&indicators=pct_disc_60_28d",
        **headers,
    )
    request.user = _user()
    return api_views.definitions_api(request, WORKFLOW), calls


def test_definitions_are_read_for_the_followed_report_in_its_own_program(dao, monkeypatch):
    """KC Pulse (program 46) is not in the audit workflow's scope, so the sandbox refuses the page
    naming that program; the program comes from the workflow's config instead."""
    dao.get_definition.return_value = _definition(audit_source_program_id=46)
    response, calls = _definitions(dao, monkeypatch, HTTP_X_LABS_SANDBOX_FOR=str(WORKFLOW))
    assert response.status_code == 200
    assert json.loads(response.content)["indicators"] == [{"id": "pct_disc_60_28d"}]
    assert calls == [(SOURCE_WF, 46)]
    dao.close.assert_called()


def test_definitions_drop_a_program_the_viewer_may_not_use(dao, monkeypatch):
    dao.get_definition.return_value = _definition(audit_source_program_id=46)
    _response, calls = _definitions(dao, monkeypatch, validated=lambda request, pid: None)
    assert calls == [(SOURCE_WF, None)]


def test_definitions_follow_the_same_gate_as_the_rest(dao, monkeypatch):
    _response, calls = _definitions(dao, monkeypatch, HTTP_X_LABS_SANDBOX_FOR=str(WORKFLOW + 1))
    assert _response.status_code == 403 and calls == []


# ---------------------------------------------------------------------------
# open-reviews/: KC Pulse links each row to its open review
# ---------------------------------------------------------------------------

PULSE = 700


@pytest.fixture
def pulse_reads(monkeypatch):
    """Definitions by id: the portal (WORKFLOW) and a report (PULSE) that declares it, or not."""
    declared = {"read_workflows": [WORKFLOW]}

    def get_definition(wf_id):
        if int(wf_id) == WORKFLOW:
            return _definition()
        if int(wf_id) == PULSE:
            return SimpleNamespace(id=PULSE, data={"config": dict(declared)})
        return None

    fake = MagicMock()
    fake.get_definition.side_effect = get_definition
    monkeypatch.setattr("connect_labs.workflow.data_access.WorkflowDataAccess", lambda **kw: fake)
    monkeypatch.setattr(api_views, "_scope", lambda request: {"program_id": 46})
    return declared


def _open_reviews(user, **headers):
    request = RequestFactory().get(f"/labs/audit-reviews/api/{WORKFLOW}/open-reviews/?program_id=46", **headers)
    request.user = user
    return api_views.open_reviews_api(request, WORKFLOW)


def test_open_reviews_lists_only_open_ones_by_entity(pulse_reads, monkeypatch):
    from connect_labs.audit_reviews.models import AuditSource

    AuditSource.objects.create(workflow_id=WORKFLOW, source_workflow_id=SOURCE_WF, program_id=46)
    reviews = [
        {"id": 1001, "ent": "flw:amina", "type": "flw", "name": "Amina", "status": "open"},
        {"id": 1002, "ent": "llo:EHA", "type": "llo", "name": "EHA", "status": "open"},
        {"id": 1003, "ent": "flw:bola", "type": "flw", "name": "Bola", "status": "closed_improved"},
    ]
    monkeypatch.setattr(service, "world", lambda source, auto_apply=True: {"reviews": reviews})
    response = _open_reviews(_user(), HTTP_X_LABS_SANDBOX_FOR=str(PULSE))
    assert response.status_code == 200
    assert json.loads(response.content)["reviews"] == {
        "flw:amina": {"id": 1001, "type": "flw", "name": "Amina"},
        "llo:EHA": {"id": 1002, "type": "llo", "name": "EHA"},
    }


def test_open_reviews_are_for_dimagi_staff_only(pulse_reads):
    assert _open_reviews(_user(staff=False), HTTP_X_LABS_SANDBOX_FOR=str(PULSE)).status_code == 403


def test_a_page_that_does_not_declare_the_portal_cannot_read_its_reviews(pulse_reads):
    pulse_reads["read_workflows"] = []
    assert _open_reviews(_user(), HTTP_X_LABS_SANDBOX_FOR=str(PULSE)).status_code == 403


def test_open_reviews_never_create_a_source(pulse_reads):
    from connect_labs.audit_reviews.models import AuditSource

    response = _open_reviews(_user(), HTTP_X_LABS_SANDBOX_FOR=str(PULSE))
    assert json.loads(response.content)["reviews"] == {}
    assert not AuditSource.objects.filter(workflow_id=WORKFLOW).exists()
