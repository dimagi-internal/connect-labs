"""A refusal says why, in CommCare HQ's own words.

HQ answers 401 both for a dead login and for a project space whose subscription has no API access. Labs used to
drop the body and say "User needs to re-authorize" for both, so a report that lost three project spaces to a
subscription change (2026-12-25) was read as a person who had lost their access.
"""

import httpx
import pytest

from connect_labs.labs.analysis.backends.sql import cchq_cases_fetcher
from connect_labs.labs.analysis.config import DataSourceConfig
from connect_labs.labs.integrations.commcare import api_client
from connect_labs.labs.integrations.commcare.api_client import (
    CCHQ_REAUTH_MARK,
    CCHQAuthError,
    CCHQPlanError,
    CommCareDataAccess,
)

PLAN = {"error": "Your current subscription does not have access to this feature"}


@pytest.fixture
def hq_answers(monkeypatch):
    def answer(status, **body):
        monkeypatch.setattr(api_client.httpx, "get", lambda *a, **k: httpx.Response(status, **body))

    return answer


def refused():
    client = CommCareDataAccess(None, "some-space", cchq_access_token="tok")
    assert client.verify_hq_access() is False
    return client.hq_access_error()


def test_a_subscription_refusal_is_not_a_login_problem(hq_answers):
    hq_answers(401, json=PLAN)
    error = refused()
    assert isinstance(error, CCHQPlanError) and not isinstance(error, CCHQAuthError)
    assert "subscription does not include API access" in str(error)
    assert "some-space" in str(error)
    assert CCHQ_REAUTH_MARK not in str(error)


def test_a_dead_login_still_asks_for_a_new_one(hq_answers):
    hq_answers(401, text="Authorization Required")
    error = refused()
    assert isinstance(error, CCHQAuthError)
    assert error.status_code == 401
    assert "HTTP 401" in str(error) and CCHQ_REAUTH_MARK in str(error)


def test_any_other_reason_hq_gives_is_kept(hq_answers):
    hq_answers(401, json={"error": "API access has been temporarily cut off"})
    assert "API access has been temporarily cut off" in str(refused())


@pytest.mark.parametrize("body", [{"json": ["not", "a", "dict"]}, {"json": {"error": {"code": 1}}}, {"text": ""}])
def test_an_answer_without_a_reason_does_not_break_the_probe(hq_answers, body):
    hq_answers(403, **body)
    assert isinstance(refused(), CCHQAuthError)


def test_an_earlier_refusal_is_forgotten(hq_answers):
    client = CommCareDataAccess(None, "some-space", cchq_access_token="tok")
    hq_answers(401, json=PLAN)
    assert not client.verify_hq_access() and client.plan_refused
    hq_answers(200, json={"objects": []})
    assert client.verify_hq_access() and not client.plan_refused


def test_the_cases_fetcher_raises_it(hq_answers):
    hq_answers(401, json=PLAN)
    source = DataSourceConfig(type="cchq_cases", case_type="work_area", domain="some-space")
    with pytest.raises(CCHQPlanError):
        cchq_cases_fetcher.fetch_cchq_cases_as_visit_dicts(None, source, "tok", 1, cchq_access_token="tok")
