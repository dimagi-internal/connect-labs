"""One review experience: an owned call gets a directory round's Review tab, confidential to its managers.

An owned call (a call made in labs, owned by an organisation) is reviewed through
the same steps as a marketplace round -- criteria, AI review, AI analysis, human
review -- at /solicitations/<id>/review/<step>/, built by the same view and
templates. Its responses are confidential to the call's managers (members of the
owning organisation, and platform support): to every other signed-in user, every
page here and every review tool is a 404 / NOT_FOUND, as if the call did not exist.
All names invented.
"""

import pytest
from django.urls import reverse
from django.utils import timezone

from connect_labs.marketplace import review_steps
from connect_labs.solicitations.data_access import SolicitationsDataAccess
from connect_labs.solicitations.tests.factories import grant, make_call, make_org, make_response, make_user

pytestmark = pytest.mark.django_db

STEPS = [s.key for s in review_steps.STEPS]


def _login(client, user):
    client.force_login(user)
    session = client.session
    session["labs_oauth"] = {
        "access_token": "test-token",
        "expires_at": timezone.now().timestamp() + 3600,
        "organization_data": {},
    }
    session.save()
    return client


@pytest.fixture
def world():
    owner_org = make_org("owned-org", name="Owned Org")
    owner = make_user("call-owner")
    grant(owner, owner_org)
    firm = make_org("firm-org", name="Firmly Surveys")
    applicant = make_user("call-applicant")
    grant(applicant, firm)
    other_org = make_org("other-org", name="Other Org")
    other_manager = make_user("other-manager")
    grant(other_manager, other_org)
    call = make_call(owner_org, title="Owned household survey", listed=False)
    submitted = make_response(call, applicant, llo_entity=firm, org_name="Firmly Surveys")
    draft = make_response(call, make_user("drafter"), status="draft", org_name="Drafty Unsent")
    ai = SolicitationsDataAccess(user=owner).create_review(
        submitted.pk,
        {
            "kind": "ai",
            "criteria_scores": {"c1": 8, "c2": 6},
            "outcome": "pick",
            "notes": "Strong experience.",
            "provenance": {"model": "test"},
        },
    )
    return {
        "owner_org": owner_org,
        "owner": owner,
        "applicant": applicant,
        "other_manager": other_manager,
        "outsider": make_user("plain-outsider"),
        "staff": make_user("platform-support", staff=True),
        "call": call,
        "submitted": submitted,
        "draft": draft,
        "ai": ai,
    }


def _step(call, step=""):
    if step:
        return reverse("solicitations:review_step", args=[call.public_id, step])
    return reverse("solicitations:review_tab", args=[call.public_id])


class TestTheOwnerGetsTheRoundReview:
    @pytest.mark.parametrize("step", STEPS)
    def test_every_step_renders_for_the_owner_with_the_step_bar(self, client, world, step):
        page = _login(client, world["owner"]).get(_step(world["call"], step))
        assert page.status_code == 200
        body = page.content.decode()
        assert body.count('data-step="') == len(STEPS)
        # The step bar links stay on the call, never on the marketplace.
        for key in STEPS:
            assert f'href="{_step(world["call"], key)}"' in body
        assert "/labs/marketplace/rounds/" not in body

    def test_a_bare_review_opens_a_step_on_the_call(self, client, world):
        page = _login(client, world["owner"]).get(_step(world["call"]))
        assert page.status_code == 302 and page.url.startswith(_step(world["call"]))

    def test_platform_support_gets_it_too(self, client, world):
        assert _login(client, world["staff"]).get(_step(world["call"], "ai-review")).status_code == 200

    def test_ai_review_reads_the_ai_review_and_counts_only_submitted_responses(self, client, world):
        ctx = _login(client, world["owner"]).get(_step(world["call"], "ai-review")).context
        assert [a["response"].pk for a in ctx["applicants"]] == [world["submitted"].pk]
        assert ctx["applicants"][0]["review"]["outcome"] == "pick"
        assert ctx["summary"]["scored"] == 1
        # Criteria set on the call (never versioned) count every standing AI review as current.
        assert ctx["progress"]["ai_on_current"] == 1
        statuses = {s["key"]: s["status"] for s in ctx["steps"]}
        assert statuses["ai-review"] == "1 of 1 scored" and statuses["criteria"] == "2 criteria"

    def test_blind_until_decided(self, client, world):
        body = _login(client, world["owner"]).get(_step(world["call"], "ai-review")).content.decode()
        assert "Firmly Surveys" not in body and f"Response #{world['submitted'].pk}" in body
        # A row opens the blind scoring form, not the named response.
        assert reverse("solicitations:review", args=[world["submitted"].pk]) in body
        assert f'"{reverse("solicitations:response_detail", args=[world["submitted"].pk])}"' not in body
        assert "Drafty Unsent" not in body

    def test_named_once_decided(self, client, world):
        world["submitted"].status = "awarded"
        world["submitted"].save()
        body = _login(client, world["owner"]).get(_step(world["call"], "human-review")).content.decode()
        assert "Firmly Surveys" in body

    def test_the_responses_page_links_to_review(self, client, world):
        body = (
            _login(client, world["owner"])
            .get(reverse("solicitations:responses_list", args=[world["call"].public_id]))
            .content.decode()
        )
        assert 'data-testid="review-tab-link"' in body and _step(world["call"]) in body


class TestConfidentiality:
    @pytest.mark.parametrize("who", ["outsider", "applicant", "other_manager"])
    @pytest.mark.parametrize("step", ["", *STEPS])
    def test_nobody_else_signed_in_sees_any_step(self, client, world, who, step):
        assert _login(client, world[who]).get(_step(world["call"], step)).status_code == 404

    @pytest.mark.parametrize("step", ["", *STEPS])
    def test_anonymous_is_sent_to_sign_in(self, client, world, step):
        page = client.get(_step(world["call"], step))
        assert page.status_code == 302 and "login" in page.url

    @pytest.mark.parametrize("who", ["outsider", "applicant", "other_manager"])
    def test_nobody_else_can_link_its_summary(self, client, world, who):
        url = reverse("solicitations:review_summary", args=[world["call"].public_id])
        assert _login(client, world[who]).post(url, {"summary_url": "https://example.org/x"}).status_code == 404
        world["call"].refresh_from_db()
        assert world["call"].summary_url == ""

    def test_the_owner_links_its_summary(self, client, world):
        url = reverse("solicitations:review_summary", args=[world["call"].public_id])
        assert _login(client, world["owner"]).post(url, {"summary_url": "https://example.org/x"}).status_code == 302
        world["call"].refresh_from_db()
        assert world["call"].summary_url == "https://example.org/x"

    @pytest.mark.parametrize("who", ["owner", "outsider"])
    def test_the_marketplace_round_urls_never_serve_an_owned_call(self, client, world, who):
        _login(client, world[who])
        slug = world["call"].slug
        assert client.get(reverse("marketplace:round_review", args=[slug])).status_code == 404
        assert client.get(reverse("marketplace:round_review_step", args=[slug, "ai-review"])).status_code == 404
        assert client.get(reverse("marketplace:round", args=[slug])).status_code == 404

    def test_the_rounds_list_never_lists_an_owned_call(self, world):
        from connect_labs.mcp.tool_registry import get_tool

        listed = get_tool("marketplace_rounds_list").handler(user=world["owner"])
        assert world["call"].slug not in [r["slug"] for r in listed["rounds"]]


class TestHumanReviewAgreesOrOverrides:
    def test_each_ai_review_offers_agree_and_override(self, client, world):
        page = _login(client, world["owner"]).get(_step(world["call"], "human-review"))
        row = page.context["human_rows"][0]
        assert row["ai"]["id"] == world["ai"].pk and row["can_review"]
        body = page.content.decode()
        assert 'data-testid="agree-with-ai"' in body and 'data-testid="override-ai"' in body
        assert f"?from={world['ai'].pk}&amp;stance=agrees" in body
        assert f"?from={world['ai'].pk}&amp;stance=disagrees" in body

    def test_agreeing_records_a_human_review_based_on_the_ai(self, client, world):
        _login(client, world["owner"])
        url = reverse("solicitations:review", args=[world["submitted"].pk])
        form = client.get(url, {"from": world["ai"].pk, "stance": "agrees"}).context["form"]
        data = {k: v for k, v in form.initial.items() if v not in (None, "", [])}
        assert client.post(url, data).status_code == 302
        mine = world["submitted"].reviews.get(kind="human")
        assert (mine.stance, mine.based_on_id, mine.outcome, mine.reviewer) == (
            "agrees",
            world["ai"].pk,
            "pick",
            world["owner"],
        )
        ai = world["submitted"].reviews.get(kind="ai")
        assert ai.pk == world["ai"].pk and ai.outcome == "pick" and ai.stance == ""
        rows = client.get(_step(world["call"], "human-review")).context["human_rows"]
        assert rows[0]["people"][0]["stance_text"] == "agrees with the AI"

    def test_overriding_needs_a_reason(self, client, world):
        _login(client, world["owner"])
        url = reverse("solicitations:review", args=[world["submitted"].pk])
        base = {
            "score": 40,
            "recommendation": "rejected",
            "outcome": "pass",
            "based_on": world["ai"].pk,
            "stance": "disagrees",
            "criteria_score_c1": 3,
            "criteria_score_c2": 4,
        }
        refused = client.post(url, {**base, "notes": ""})
        assert refused.status_code == 200 and "notes" in refused.context["form"].errors
        assert not world["submitted"].reviews.filter(kind="human").exists()
        assert client.post(url, {**base, "notes": "Their survey count is unverified."}).status_code == 302
        mine = world["submitted"].reviews.get(kind="human")
        assert (mine.stance, mine.outcome, mine.notes) == ("disagrees", "pass", "Their survey count is unverified.")
        page = client.get(_step(world["call"], "human-review"))
        assert page.context["human_counts"]["disagrees"] == 1
        assert page.context["human_counts"]["same_outcome"] == 0

    def test_data_access_refuses_an_override_without_a_reason(self, world):
        from django.core.exceptions import ValidationError

        da = SolicitationsDataAccess(user=world["owner"])
        with pytest.raises(ValidationError):
            da.create_review(world["submitted"].pk, {"based_on": world["ai"].pk, "stance": "disagrees"})
        review = da.create_review(
            world["submitted"].pk, {"based_on": world["ai"].pk, "stance": "disagrees", "notes": "Too costly."}
        )
        assert review.kind == "human"


class TestTheReviewToolsTakeAnOwnedCall:
    def _tool(self, name):
        from connect_labs.mcp.tool_registry import get_tool

        return get_tool(name).handler

    def test_get_solicitation_gives_the_slug_and_the_review_page(self, world):
        out = self._tool("get_solicitation")(user=world["owner"], solicitation_id=world["call"].pk)
        assert out["slug"] == world["call"].slug and out["review_url"] == _step(world["call"])

    def test_the_owner_reads_scores_and_responses(self, world):
        scores = self._tool("marketplace_round_scores")(user=world["owner"], slug=world["call"].slug, reviews="ai")
        assert [a["response_id"] for a in scores["applicants"]] == [world["submitted"].pk]
        responses = self._tool("marketplace_round_responses")(user=world["owner"], slug=world["call"].slug)
        assert [r["response_id"] for r in responses["responses"]] == [world["submitted"].pk]  # never the draft

    @pytest.mark.parametrize("who", ["outsider", "applicant", "other_manager"])
    @pytest.mark.parametrize(
        "tool,args",
        [
            ("marketplace_round_scores", {}),
            ("marketplace_round_responses", {}),
            ("marketplace_round_versions", {}),
            ("marketplace_round_summary_set", {"url": "https://example.org/x"}),
        ],
    )
    def test_anyone_else_finds_nothing(self, world, who, tool, args):
        from connect_labs.mcp.tool_registry import MCPToolError

        with pytest.raises(MCPToolError) as e:
            self._tool(tool)(user=world[who], slug=world["call"].slug, **args)
        assert e.value.code == "NOT_FOUND"

    def test_the_owner_writes_the_ai_review_in_one_batch(self, world):
        # Replace the fixture's AI review with a new AI pass, through the tool the Review tab's button asks for.
        out = self._tool("marketplace_reviews_write")(
            user=world["owner"],
            round_slug=world["call"].slug,
            reviews=[
                {
                    "response_id": world["submitted"].pk,
                    "criteria_scores": {"c1": 7, "c2": 7},
                    "outcome": "backup",
                    "provenance": {"model": "test", "skill": "ai-review"},
                }
            ],
        )
        assert out["written"] == 1
        ai = world["submitted"].reviews.get(kind="ai")
        assert (ai.outcome, ai.reviewer) == ("backup", world["owner"])
        assert not world["submitted"].reviews.filter(kind="human").exists()

    @pytest.mark.parametrize("who", ["outsider", "applicant", "other_manager"])
    def test_nobody_else_writes_one(self, world, who):
        from connect_labs.mcp.tool_registry import MCPToolError

        with pytest.raises(MCPToolError) as e:
            self._tool("marketplace_reviews_write")(
                user=world[who],
                round_slug=world["call"].slug,
                reviews=[{"response_id": world["submitted"].pk, "criteria_scores": {"c1": 1}}],
            )
        assert e.value.code == "NOT_FOUND"
        assert world["submitted"].reviews.get(kind="ai").pk == world["ai"].pk
