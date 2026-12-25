"""The Labs AI review: labs' own model scores each submitted response, saved as kind AI. The model is stubbed.

All names invented.
"""

import pytest
from canopy_sdk.testing.built_once import built_once
from django.urls import reverse
from django.utils import timezone

from connect_labs.ai import calls
from connect_labs.mcp.tool_registry import MCPToolError, get_tool
from connect_labs.solicitations import ai_review
from connect_labs.solicitations.tests.factories import grant, make_call, make_org, make_response, make_user

pytestmark = pytest.mark.django_db


@pytest.fixture
def stub_model(monkeypatch):
    """The model, answering the same review for every response; records each prompt it was sent."""
    prompts = []

    def score_text(prompt):
        prompts.append(prompt)
        return ai_review.AIReview(
            scores=[
                ai_review.CriterionScore(criterion_id="c1", score=8, reason="Ten years of surveys."),
                ai_review.CriterionScore(criterion_id="c2", score=6, reason="Twelve staff."),
                ai_review.CriterionScore(criterion_id="not-a-criterion", score=1, reason="Ignored."),
            ],
            outcome="pick",
            strengths="Long survey record.",
            concerns="Small team.",
            flags=["capacity", "not-a-flag"],
            ask_next="Who leads the fieldwork?",
        )

    monkeypatch.setattr(ai_review, "score_text", score_text)
    return prompts


@built_once
def world():
    owner_org = make_org("air-owner", name="AIR Owner")
    owner = make_user("air-owner-user")
    grant(owner, owner_org)
    firm = make_org("air-firm", name="AIR Firm")
    applicant = make_user("air-applicant")
    grant(applicant, firm)
    other = make_user("air-other-manager")
    grant(other, make_org("air-other", name="AIR Other"))
    call = make_call(owner_org, title="AI reviewed call", listed=False)
    first = make_response(call, applicant, llo_entity=firm, org_name="AIR Firm")
    second = make_response(call, make_user("air-second"), org_name="Second Co")
    draft = make_response(call, make_user("air-drafter"), status="draft", org_name="Drafty")
    return {
        "owner_org": owner_org,
        "owner": owner,
        "applicant": applicant,
        "other_manager": other,
        "outsider": make_user("air-outsider"),
        "call": call,
        "first": first,
        "second": second,
        "draft": draft,
    }


def _tool(**kw):
    return get_tool("solicitation_ai_review_run").handler(**kw)


class TestTheRun:
    def test_every_submitted_response_gets_an_ai_review(self, world, stub_model):
        out = _tool(user=world["owner"], solicitation_id=world["call"].pk)
        assert sorted(r["response_id"] for r in out["reviewed"]) == sorted([world["first"].pk, world["second"].pk])
        assert out["failed"] == [] and out["skipped"] == []
        review = world["first"].reviews.get()
        assert review.kind == "ai" and review.reviewer == world["owner"]
        assert review.criteria_scores == {"c1": 8, "c2": 6}
        assert review.criteria_notes == {"c1": "Ten years of surveys.", "c2": "Twelve staff."}
        assert review.score == 72  # weighted 60/40 from the criteria
        assert (review.outcome, review.flags, review.ask_next) == ("pick", ["capacity"], "Who leads the fieldwork?")
        assert review.strengths == "Long survey record." and review.concerns == "Small team."
        assert review.provenance == {"model": calls.model_name("response_review"), "skill": "labs-ai-review"}
        assert not world["draft"].reviews.exists()
        # The model read the call's criteria and the response's answers.
        assert "Ten years of surveys." in stub_model[0] and "`c1`" in stub_model[0]

    def test_contact_questions_are_left_out_of_what_the_model_reads(self, world):
        call, response = world["call"], world["first"]
        call.questions = [*call.questions, {"id": "contact", "text": "Contact email", "type": "text"}]
        response.responses = {**response.responses, "contact": "someone@partner.example"}
        prompt = ai_review.build_prompt(call, response)
        assert "Ten years of surveys." in prompt
        assert "Contact email" not in prompt and "someone@partner.example" not in prompt

    def test_by_slug_and_for_chosen_responses(self, world, stub_model):
        out = _tool(user=world["owner"], slug=world["call"].slug, response_ids=[world["second"].pk])
        assert [r["response_id"] for r in out["reviewed"]] == [world["second"].pk]
        assert not world["first"].reviews.exists()

    def test_a_draft_or_another_calls_response_is_refused(self, world, stub_model):
        with pytest.raises(MCPToolError) as e:
            _tool(user=world["owner"], solicitation_id=world["call"].pk, response_ids=[world["draft"].pk])
        assert e.value.code == "BAD_REQUEST"

    def test_it_runs_once_per_response_unless_asked_to_redo(self, world, stub_model):
        _tool(user=world["owner"], solicitation_id=world["call"].pk)
        again = _tool(user=world["owner"], solicitation_id=world["call"].pk)
        assert again["reviewed"] == [] and len(again["skipped"]) == 2 and len(stub_model) == 2
        redo = _tool(user=world["owner"], solicitation_id=world["call"].pk, replace=True)
        assert len(redo["reviewed"]) == 2
        assert world["first"].reviews.filter(kind="ai").count() == 1  # replaced in place

    def test_redoing_keeps_an_agents_earlier_ai_review_as_history(self, world, stub_model):
        from connect_labs.solicitations.data_access import SolicitationsDataAccess
        from connect_labs.solicitations.local_models import SolicitationReview

        staff = make_user("air-support", staff=True)
        earlier = SolicitationsDataAccess(user=staff).create_review(
            world["first"].pk, {"kind": "ai", "outcome": "pass", "criteria_scores": {"c1": 2}}
        )
        assert _tool(user=world["owner"], solicitation_id=world["call"].pk)["skipped"][0]["response_id"] == (
            world["first"].pk
        )
        _tool(user=world["owner"], solicitation_id=world["call"].pk, response_ids=[world["first"].pk], replace=True)
        standing = world["first"].reviews.filter(kind="ai")
        assert [r.reviewer for r in standing] == [world["owner"]]
        assert SolicitationReview.all_versions.get(pk=earlier.pk).superseded_at is not None

    def test_a_people_review_is_never_touched(self, world, stub_model):
        from connect_labs.solicitations.data_access import SolicitationsDataAccess

        mine = SolicitationsDataAccess(user=world["owner"]).create_review(
            world["first"].pk, {"outcome": "pass", "notes": "My own view."}
        )
        _tool(user=world["owner"], solicitation_id=world["call"].pk, replace=True)
        mine.refresh_from_db()
        assert mine.kind == "human" and mine.outcome == "pass" and mine.superseded_at is None

    def test_a_model_failure_on_one_response_does_not_stop_the_rest(self, world, monkeypatch):
        calls = []

        def flaky(prompt):
            calls.append(prompt)
            if len(calls) == 1:
                raise RuntimeError("model down")
            return ai_review.AIReview(scores=[], outcome="waitlist")

        monkeypatch.setattr(ai_review, "score_text", flaky)
        out = _tool(user=world["owner"], solicitation_id=world["call"].pk)
        assert len(out["failed"]) == 1 and len(out["reviewed"]) == 1


class TestWhoMayRunIt:
    @pytest.mark.parametrize("who", ["outsider", "applicant", "other_manager"])
    def test_anyone_but_a_manager_finds_nothing_and_nothing_is_written(self, world, stub_model, who):
        for kw in ({"solicitation_id": world["call"].pk}, {"slug": world["call"].slug}):
            with pytest.raises(MCPToolError) as e:
                _tool(user=world[who], **kw)
            assert e.value.code == "NOT_FOUND"
        assert stub_model == [] and not world["first"].reviews.exists()

    def test_platform_support_may(self, world, stub_model):
        out = _tool(user=make_user("air-staff", staff=True), solicitation_id=world["call"].pk)
        assert len(out["reviewed"]) == 2

    def test_it_is_a_background_write_job(self):
        tool = get_tool("solicitation_ai_review_run")
        assert tool.is_write and tool.long_running


class TestDemonstration:
    """ACE's simulated calls: the owner entered invented responses for an organisation it belongs to."""

    @pytest.fixture
    def simulated(self, world):
        invented = make_org("air-invented", name="Invented Firm")
        grant(world["owner"], invented)
        return make_response(world["call"], None, llo_entity=invented, synthetic=True, org_name="Invented Firm")

    def test_without_it_the_owners_own_side_is_refused(self, world, stub_model, simulated):
        out = _tool(user=world["owner"], solicitation_id=world["call"].pk, response_ids=[simulated.pk])
        assert out["reviewed"] == [] and out["failed"][0]["response_id"] == simulated.pk
        assert not simulated.reviews.exists()

    def test_with_it_the_review_is_saved_as_a_demonstration(self, world, stub_model, simulated):
        out = _tool(user=world["owner"], solicitation_id=world["call"].pk, demonstration=True)
        assert {r["response_id"] for r in out["reviewed"]} == {world["first"].pk, world["second"].pk, simulated.pk}
        demo = simulated.reviews.get()
        assert demo.kind == "ai" and demo.demonstration
        # A real response is never marked a demonstration.
        assert not world["first"].reviews.get().demonstration


class TestTheButton:
    def _login(self, client, user):
        client.force_login(user)
        session = client.session
        session["labs_oauth"] = {"access_token": "t", "expires_at": timezone.now().timestamp() + 3600}
        session.save()

    def test_the_ai_review_step_offers_the_labs_ai_review(self, client, world):
        self._login(client, world["owner"])
        body = client.get(reverse("solicitations:review_step", args=[world["call"].public_id, "ai-review"]))
        page = body.content.decode()
        assert 'data-testid="run-labs-ai-review"' in page
        assert reverse("solicitations:review_run", args=[world["call"].public_id]) in page
        assert 'data-testid="start-ai-review"' not in page  # not the assistant

    def test_pressing_it_runs_the_same_code_path_as_the_person(self, client, world, stub_model, settings):
        settings.CELERY_TASK_ALWAYS_EAGER = True
        from config import celery_app

        celery_app.conf.task_always_eager = True
        try:
            self._login(client, world["owner"])
            resp = client.post(reverse("solicitations:review_run", args=[world["call"].public_id]))
        finally:
            celery_app.conf.task_always_eager = False
        assert resp.status_code == 302
        review = world["first"].reviews.get()
        assert review.kind == "ai" and review.reviewer == world["owner"]
        assert review.provenance["skill"] == "labs-ai-review"

    @pytest.mark.parametrize("who", ["outsider", "applicant", "other_manager"])
    def test_nobody_else_can_press_it(self, client, world, stub_model, who):
        self._login(client, world[who])
        resp = client.post(reverse("solicitations:review_run", args=[world["call"].public_id]))
        assert resp.status_code == 404 and stub_model == []
