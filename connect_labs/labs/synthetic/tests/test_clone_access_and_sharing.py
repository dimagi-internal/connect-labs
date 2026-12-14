"""Who may start a clone from the page, and who may follow a clone job.

* connect-labs#3481: the clone form authorizes from the session's org data, as every labs
  page does, instead of fetching the whole org list from production (~7 s a click). The MCP
  tool keeps its own production check.
* connect-labs#3476: a clone job's state and error are readable by everyone who may use its
  source opportunities (or the program it builds), not only its starter -- and by nobody else.
"""

from unittest import mock

import pytest
from django.core.cache import cache
from django.urls import reverse

import connect_labs.mcp.tools.synthetic as synthetic
from connect_labs.labs.synthetic import tasks
from connect_labs.mcp import profile_limits
from connect_labs.mcp.tool_registry import MCPToolError, get_tool

ORG_DATA = "connect_labs.labs.context.get_org_data"
FETCH_ORGS = "connect_labs.labs.integrations.connect.oauth.fetch_user_organization_data"
SESSION = {"opportunities": [{"id": 2230, "name": "RUTF Deliver", "visit_count": 900}]}
ELSEWHERE = {"opportunities": [{"id": 4455, "name": "Something else"}]}


@pytest.fixture(autouse=True)
def clean_cache():
    synthetic._ACCESS_CACHE.clear()
    synthetic._PROBE_CACHE.clear()
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def queued(monkeypatch):
    calls = []
    monkeypatch.setattr(tasks.run_synthetic_programme_generate, "apply_async", lambda **kw: calls.append(kw))
    monkeypatch.setattr(synthetic, "require_connect_token", lambda u: "tok")
    return calls


@pytest.fixture
def no_production(monkeypatch):
    """Any outbound access check fails the test: the web path must not make one."""
    fetch = mock.Mock(side_effect=AssertionError("fetched the org list from production"))
    probe = mock.Mock(side_effect=AssertionError("probed production for one opportunity"))
    monkeypatch.setattr(FETCH_ORGS, fetch)
    monkeypatch.setattr(synthetic, "_fetch_endpoint", probe)
    return fetch, probe


def _user(django_user_model, name):
    return django_user_model.objects.create_user(username=name, password="x", email=f"{name}@dimagi.com")


class _Result:
    def __init__(self, state, info=None):
        self.state, self.info, self.result = state, info, info


def _celery_state(monkeypatch, state, info=None):
    import celery.result

    monkeypatch.setattr(celery.result, "AsyncResult", lambda task_id, app=None: _Result(state, info))
    monkeypatch.setattr(profile_limits, "_state", lambda task_id: state)


# ---------------------------------------------------------------------------
# #3481 -- the page authorizes from the session; the tool still asks production
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_the_clone_form_starts_a_job_without_asking_production(client, django_user_model, queued, no_production):
    jo = _user(django_user_model, "jo")
    client.force_login(jo)
    with mock.patch(ORG_DATA, return_value=SESSION):
        response = client.post(reverse("labs:synthetic:clone"), {"opportunity": ["2230"]})
    assert response.status_code == 302
    (call,) = queued
    assert call["kwargs"]["definition"]["opportunity_ids"] == [2230]
    fetch, probe = no_production
    fetch.assert_not_called()
    probe.assert_not_called()


@pytest.mark.django_db
def test_the_clone_form_refuses_an_opportunity_outside_the_sessions_org_data(
    client, django_user_model, queued, no_production
):
    jo = _user(django_user_model, "jo")
    client.force_login(jo)
    with mock.patch(ORG_DATA, return_value=SESSION):
        response = client.post(reverse("labs:synthetic:clone"), {"opportunity": ["4455"]})
    assert response.status_code == 400
    assert "You do not have access to opportunity 4455" in response.content.decode()
    assert queued == []
    fetch, probe = no_production
    fetch.assert_not_called()
    probe.assert_not_called()


@pytest.mark.django_db
def test_the_tool_still_checks_access_against_production(django_user_model, queued, monkeypatch):
    jo = _user(django_user_model, "jo")
    with mock.patch(FETCH_ORGS, return_value=SESSION) as fetch:
        out = get_tool("synthetic_clone_opp").handler(user=jo, source_opportunity_ids=[2230])
    fetch.assert_called_once()
    assert out["task_id"] and len(queued) == 1


@pytest.mark.django_db
def test_the_tool_refuses_what_production_does_not_grant(django_user_model, queued, monkeypatch):
    jo = _user(django_user_model, "jo")
    monkeypatch.setattr(synthetic, "_fetch_endpoint", mock.Mock(side_effect=RuntimeError("404")))
    with mock.patch(FETCH_ORGS, return_value=ELSEWHERE), pytest.raises(MCPToolError) as refused:
        get_tool("synthetic_clone_opp").handler(user=jo, source_opportunity_ids=[2230])
    assert refused.value.code == "PERMISSION_DENIED"
    assert queued == []


def test_the_tool_schema_has_no_way_to_skip_the_check():
    schema = get_tool("synthetic_clone_opp").input_schema
    assert "session_opp_ids" not in schema["properties"]
    assert schema["additionalProperties"] is False


# ---------------------------------------------------------------------------
# #3476 -- whoever may use the sources follows the job; nobody else does
# ---------------------------------------------------------------------------


def _started_by(user, queued, opp_ids=(2230,)):
    """A clone `user` started through the tool, its access check passed."""
    with mock.patch.object(synthetic, "_require_opportunity_access"):
        return get_tool("synthetic_clone_opp").handler(user=user, source_opportunity_ids=list(opp_ids))["task_id"]


@pytest.mark.django_db
def test_someone_who_can_see_the_source_follows_a_failed_clone_on_the_page(
    client, django_user_model, queued, monkeypatch, no_production
):
    task_id = _started_by(_user(django_user_model, "jon"), queued)
    _celery_state(monkeypatch, "FAILURE", RuntimeError("#2230 failed while measuring the real opportunity: boom"))
    client.force_login(_user(django_user_model, "ace"))
    with mock.patch(ORG_DATA, return_value=SESSION):
        status = client.get(reverse("labs:synthetic:clone_status", args=[task_id]), {"format": "json"})
        jobs = client.get(reverse("labs:synthetic:jobs")).content.decode()
    assert status.status_code == 200
    assert status.json()["state"] == "FAILURE"
    assert "failed while measuring" in status.json()["error"]
    # Listed, saying who started it -- but only its starter can cancel it.
    assert f'data-task-id="{task_id}"' in jobs
    assert "started by jon@dimagi.com" in jobs
    assert 'data-testid="job-cancel"' not in jobs


@pytest.mark.django_db
def test_someone_who_cannot_see_the_source_does_not_learn_the_job_exists(
    client, django_user_model, queued, monkeypatch, no_production
):
    task_id = _started_by(_user(django_user_model, "jon"), queued)
    _celery_state(monkeypatch, "FAILURE", RuntimeError("secret detail"))
    client.force_login(_user(django_user_model, "stranger"))
    with mock.patch(ORG_DATA, return_value=ELSEWHERE):
        status = client.get(reverse("labs:synthetic:clone_status", args=[task_id]), {"format": "json"})
        jobs = client.get(reverse("labs:synthetic:jobs")).content.decode()
    assert status.status_code == 404
    assert task_id not in jobs


@pytest.mark.django_db
def test_a_clone_of_several_sources_needs_access_to_every_one(
    client, django_user_model, queued, monkeypatch, no_production
):
    task_id = _started_by(_user(django_user_model, "jon"), queued, opp_ids=(2230, 4455))
    _celery_state(monkeypatch, "PROGRESS", {"message": "Step 1 of 2"})
    client.force_login(_user(django_user_model, "ace"))
    with mock.patch(ORG_DATA, return_value=SESSION):  # sees 2230, not 4455
        assert client.get(reverse("labs:synthetic:clone_status", args=[task_id])).status_code == 404


@pytest.mark.django_db
def test_the_status_tool_follows_the_same_rule(django_user_model, queued, monkeypatch):
    task_id = _started_by(_user(django_user_model, "jon"), queued)
    _celery_state(monkeypatch, "FAILURE", RuntimeError("boom"))
    monkeypatch.setattr(synthetic, "_fetch_endpoint", mock.Mock(side_effect=RuntimeError("404")))
    status = get_tool("synthetic_job_status").handler

    ace = _user(django_user_model, "ace")
    with mock.patch(FETCH_ORGS, return_value=SESSION):
        out = status(user=ace, task_id=task_id)
    assert out["state"] == "FAILURE" and out["error"] == "boom"

    stranger = _user(django_user_model, "stranger")
    with mock.patch(FETCH_ORGS, return_value=ELSEWHERE), pytest.raises(MCPToolError) as refused:
        status(user=stranger, task_id=task_id)
    assert refused.value.code == "NOT_FOUND"


@pytest.mark.django_db
def test_a_profiling_job_stays_its_starters_alone(django_user_model, monkeypatch):
    """A profile's result is a manifest of a real opportunity; it records no sources to share by."""
    jon = _user(django_user_model, "jon")
    task_id = synthetic._new_profile_task_id(jon, kind="profile_opp", opportunity_ids=[2230], args={})
    _celery_state(monkeypatch, "SUCCESS", {"manifest": "..."})
    with mock.patch(FETCH_ORGS, return_value=SESSION), pytest.raises(MCPToolError):
        get_tool("synthetic_job_status").handler(user=_user(django_user_model, "ace"), task_id=task_id)


@pytest.mark.django_db
def test_a_member_of_the_program_a_clone_built_can_follow_it(django_user_model, queued, monkeypatch):
    from connect_labs.scope_config import service

    task_id = _started_by(_user(django_user_model, "jon"), queued)
    synthetic._set_job_program(task_id, 10701)  # what the job records once it has built the program
    _celery_state(monkeypatch, "SUCCESS", {"program_id": 10701})
    monkeypatch.setattr(service, "refusal", lambda caller, scope: None)
    with mock.patch(FETCH_ORGS, side_effect=AssertionError("no source check needed")):
        out = get_tool("synthetic_job_status").handler(user=_user(django_user_model, "member"), task_id=task_id)
    assert out["state"] == "SUCCESS"
