"""connect-labs#3583: background work reads the person's Connect org data; when it cannot, say so.

A long-running MCP job (and the Review tab's button, a Celery task) runs as the person
with no web session, so whether they manage a call comes from Connect's org list via
the cache. (a) Every such job warms that cache in the request first. (b) When the org
list still cannot be read, the refusal is a retryable UPSTREAM_ERROR naming it, never
NOT_FOUND; NOT_FOUND stays for a real "not a manager". All names invented.
"""

import pytest
from canopy_sdk.testing.built_once import built_once
from django.urls import reverse
from django.utils import timezone

from connect_labs.mcp.tool_registry import MCPToolError, get_tool
from connect_labs.solicitations import access, ai_review
from connect_labs.solicitations.tests.factories import make_call, make_org, make_response, make_user

pytestmark = pytest.mark.django_db

CONNECT_ORG_ID = 4242


@pytest.fixture
def stub_model(monkeypatch):
    def score_text(prompt):
        return ai_review.AIReview(
            scores=[ai_review.CriterionScore(criterion_id="c1", score=7, reason="Fine.")], outcome="backup"
        )

    monkeypatch.setattr(ai_review, "score_text", score_text)


@built_once
def world():
    # Managed through Connect: the owner's membership is Connect's org list, not a labs grant.
    owner_org = make_org("um-owner", name="UM Owner", connect_organization_id=CONNECT_ORG_ID)
    owner = make_user("um-owner-user")
    call = make_call(owner_org, title="Membership call")
    response = make_response(call, make_user("um-applicant"), org_name="UM Firm")
    return {"owner": owner, "call": call, "response": response}


def _connect_says(monkeypatch, ids):
    """What Connect's org list answers for the call's owner: a set of org ids, or None (it did not answer).

    Anyone else belongs to nothing.
    """
    from connect_labs.supply_chain import identity

    def caller_org_ids(access_):
        return ids if getattr(getattr(access_, "user", None), "username", "") == "um-owner-user" else set()

    monkeypatch.setattr(identity, "caller_org_ids", caller_org_ids)


def _run(world):
    return get_tool("solicitation_ai_review_run").handler(user=world["owner"], solicitation_id=world["call"].pk)


class TestAnUnknowableMembershipIsNotNotFound:
    def test_a_manager_by_connect_reviews_when_connect_answers(self, monkeypatch, world, stub_model):
        _connect_says(monkeypatch, {CONNECT_ORG_ID})
        out = _run(world)
        assert len(out["reviewed"]) == 1, (out["failed"], out["skipped"])

    def test_connect_not_answering_is_a_retryable_upstream_error(self, monkeypatch, world, stub_model):
        _connect_says(monkeypatch, None)
        with pytest.raises(MCPToolError) as e:
            _run(world)
        assert e.value.code == "UPSTREAM_ERROR"
        assert "/export/opp_org_program_list/" in e.value.message and "Try again" in e.value.message
        assert e.value.details == {"retryable": True, "cause": "connect_org_list"}
        assert not world["response"].reviews.exists()

    def test_a_real_non_manager_is_still_not_found(self, monkeypatch, world, stub_model):
        _connect_says(monkeypatch, {999})
        with pytest.raises(MCPToolError) as e:
            _run(world)
        assert e.value.code == "NOT_FOUND"

    def test_an_answer_that_now_includes_the_org_is_retryable_too(self, monkeypatch, world):
        # The first read failed (so: refused); asked again, Connect says they are a member.
        _connect_says(monkeypatch, {CONNECT_ORG_ID})
        assert access.manager_unconfirmed(world["owner"], world["call"]) is True

    def test_never_unconfirmed_for_a_labs_only_owner_or_platform_support(self, monkeypatch, world):
        _connect_says(monkeypatch, None)
        assert access.manager_unconfirmed(make_user("um-staff", staff=True), world["call"]) is False
        labs_only = make_call(make_org("um-labs-only", name="Labs only", labs_only=True), title="LO")
        assert access.manager_unconfirmed(world["owner"], labs_only) is False

    def test_the_buttons_task_retries_then_reports_a_retryable_error(self, monkeypatch, world):
        from connect_labs.solicitations import tasks

        _connect_says(monkeypatch, None)
        retried = []
        monkeypatch.setattr(
            tasks.run_ai_review, "retry", lambda **kw: retried.append(kw) or RuntimeError("retry"), raising=False
        )
        with pytest.raises(RuntimeError):
            tasks.run_ai_review.run(world["owner"].pk, world["call"].pk)
        assert retried and retried[0]["countdown"] == tasks.MEMBERSHIP_RETRY_SECONDS
        # Past its retries it reports the cause; it never says "no such call".
        result = tasks.run_ai_review.apply(
            args=[world["owner"].pk, world["call"].pk], retries=tasks.MEMBERSHIP_RETRIES
        ).get()
        assert result["code"] == "UPSTREAM_ERROR" and result["retryable"] is True


class TestTheCacheIsWarmedBeforeBackgroundWork:
    def test_every_long_running_job_warms_the_callers_org_data_before_it_is_queued(
        self, monkeypatch, world, stub_model, settings
    ):
        from connect_labs.labs.integrations.connect import oauth
        from connect_labs.mcp import jobs
        from connect_labs.mcp.models import MCPJob

        settings.MCP_JOBS_RUN_INLINE = True
        _connect_says(monkeypatch, {CONNECT_ORG_ID})
        seen = []
        monkeypatch.setattr(oauth, "warm_user_organization_data", lambda u: seen.append((u, MCPJob.objects.count())))
        jobs.submit(
            get_tool("solicitation_ai_review_run"),
            world["owner"],
            {"solicitation_id": world["call"].pk},
            restricted=False,
        )
        assert seen == [(world["owner"], 0)]  # in the request, before the job exists

    def test_the_button_warms_before_it_queues_the_task(self, client, monkeypatch, world):
        from connect_labs.labs.integrations.connect import oauth
        from connect_labs.solicitations import tasks

        _connect_says(monkeypatch, {CONNECT_ORG_ID})
        order = []
        monkeypatch.setattr(oauth, "warm_user_organization_data", lambda u: order.append("warm"))
        monkeypatch.setattr(tasks.run_ai_review, "delay", lambda *a, **k: order.append("queued"))
        client.force_login(world["owner"])
        session = client.session
        session["labs_oauth"] = {"access_token": "t", "expires_at": timezone.now().timestamp() + 3600}
        session.save()
        resp = client.post(reverse("solicitations:review_run", args=[world["call"].public_id]))
        assert resp.status_code == 302 and order == ["warm", "queued"]


class TestTheWarm:
    def test_it_fetches_into_the_owner_keyed_cache(self, monkeypatch, world):
        from connect_labs.labs import connect_tokens
        from connect_labs.labs.integrations.connect import oauth

        calls = []
        monkeypatch.setattr(connect_tokens, "get_valid_access_token", lambda user: "tok")
        monkeypatch.setattr(
            oauth, "fetch_user_organization_data", lambda token, owner=None, **k: calls.append((token, owner)) or {}
        )
        assert oauth.warm_user_organization_data(world["owner"]) is True
        assert calls == [("tok", world["owner"].username)]

    def test_it_never_raises(self, monkeypatch, world):
        from connect_labs.labs import connect_tokens
        from connect_labs.labs.integrations.connect import oauth

        def boom(user):
            raise RuntimeError("no token")

        monkeypatch.setattr(connect_tokens, "get_valid_access_token", boom)
        assert oauth.warm_user_organization_data(world["owner"]) is False
        monkeypatch.setattr(connect_tokens, "get_valid_access_token", lambda user: "tok")
        monkeypatch.setattr(oauth, "fetch_user_organization_data", lambda *a, **k: None)  # Connect timed out
        assert oauth.warm_user_organization_data(world["owner"]) is False
