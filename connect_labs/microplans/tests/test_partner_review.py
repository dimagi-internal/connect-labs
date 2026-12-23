"""A partner reviews a plan through a private link (partner_review.py and its views)."""

import json
from datetime import timedelta

import pytest
from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone

from connect_labs.labs.synthetic.models import SyntheticOpportunity
from connect_labs.microplans import partner_review
from connect_labs.microplans.core.data_access import ProgramPlanDataAccess
from connect_labs.microplans.review_models import PlanReviewComment, PlanReviewDecision, PlanReviewLink

pytestmark = pytest.mark.django_db
PROGRAM = 10_411
_EMPTY = {"type": "FeatureCollection", "features": []}


def _hulls(n, lon=45.0):
    def ring(i):
        x = lon + 0.002 * i
        return [[x, 2.0], [x + 0.001, 2.0], [x + 0.001, 2.001], [x, 2.001], [x, 2.0]]

    return {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": {"type": "Polygon", "coordinates": [ring(i)]},
                "properties": {"cluster": f"C{i}", "building_count": 12, "expected_visit_count": 10},
            }
            for i in range(n)
        ],
    }


@pytest.fixture(autouse=True)
def _clean_cache():
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def da(db):
    SyntheticOpportunity.objects.create(
        opportunity_id=PROGRAM, label="Plans", program_name="Plans", gdrive_folder_id="f", labs_only=True
    )
    return ProgramPlanDataAccess(PROGRAM, access_token="labs-local")


def _plan(da, workers=("BAI-01", "BAI-02"), n=4, lon=45.0):
    plan = da.create_plan(region="North", name="North villages", mode="coverage", pins=_EMPTY, hulls=_hulls(n, lon))
    data = dict(plan.data)
    data["work_areas"] = [
        {**w, "opportunity_access": workers[i % len(workers)], "audit": [{"actor": "secret-planner@example.org"}]}
        for i, w in enumerate(data["work_areas"])
    ]
    return da._save_plan(plan, data)


@pytest.fixture
def plan(da):
    return _plan(da)


@pytest.fixture
def issued(da, plan, user):
    link, raw, _plan_now = partner_review.issue_link(da, plan.id, label="Village partner", user=user)
    return link, reverse("microplans:plan_review_link", args=[raw]), raw


def _post(client, url, **data):
    return client.post(url, json.dumps(data), content_type="application/json")


def _comment(client, url, plan, **extra):
    data = {"action": "comment", "kind": "area", "target": plan.work_areas[0]["id"], "reason": "not_safe"}
    return _post(client, url, **{**data, "name": "Amina", **extra})


def _config(response):
    return response.context["config"]


# ---- the link ----


def test_issuing_moves_a_draft_to_review_and_stores_no_token(da, plan, issued):
    link, _url, raw = issued
    assert da.get_plan(plan.id).status == "in_review"
    assert raw not in json.dumps([str(v) for v in PlanReviewLink.objects.values().get().values()])
    assert link.snapshot is None  # labs-only: read live


def test_the_page_opens_with_no_login_and_is_private(client, issued):
    r = client.get(issued[1])
    assert r.status_code == 200
    assert "no-store" in r["Cache-Control"]
    assert "noindex" in r["X-Robots-Tag"]
    assert r["Referrer-Policy"] == "same-origin"
    assert PlanReviewLink.objects.get().last_used_at is None  # looking is not using


@pytest.mark.parametrize("why", ["unknown", "expired", "revoked", "plan deleted"])
def test_every_unusable_link_gets_the_same_page(client, da, plan, issued, why):
    link, url, _raw = issued
    if why == "unknown":
        url = reverse("microplans:plan_review_link", args=["never-was"])
    elif why == "expired":
        PlanReviewLink.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
    elif why == "revoked":
        partner_review.revoke_link(link)
    else:
        da.delete_plan(plan.id)
    r = client.get(url)
    assert r.status_code == 404
    other = client.get(reverse("microplans:plan_review_link", args=["another-guess"]))
    assert r.content == other.content


def test_guessing_is_shut_out(client, issued):
    bad = reverse("microplans:plan_review_link", args=["guess"])
    for _ in range(30):
        client.get(bad)
    assert client.get(bad).status_code == 429
    assert client.get(issued[1]).status_code == 429  # from that address, even a good one


def test_the_token_stays_out_of_the_audit_trail(client, issued):
    from connect_labs.audit_trail.models import AuditEvent

    client.get(issued[1])
    _post(client, issued[1], action="nonsense")
    assert not any(issued[2] in json.dumps(row, default=str) for row in AuditEvent.objects.values())


def test_a_link_is_refused_for_a_plan_that_cannot_be_reviewed(da, plan, user):
    da.transition_plan(plan.id, "archived", "t")
    with pytest.raises(partner_review.ReviewError, match="archived"):
        partner_review.issue_link(da, plan.id, user=user)
    with pytest.raises(partner_review.ReviewError):
        partner_review.issue_link(da, 999_999, user=user)


@pytest.mark.parametrize("days", [0, 91, True, "7"])
def test_a_link_lasts_at_most_ninety_days(da, plan, user, days):
    with pytest.raises(partner_review.ReviewError):
        partner_review.issue_link(da, plan.id, days=days, user=user)


# ---- what the page is given ----


def test_the_page_holds_this_plan_and_nothing_behind_it(client, da, plan, issued):
    other = _plan(da, workers=("OTHER-1",), lon=46.0)
    r = client.get(issued[1])
    text = r.content.decode()
    assert "secret-planner@example.org" not in text
    assert other.work_areas[0]["id"] not in text and "OTHER-1" not in text
    assert str(PROGRAM) not in text
    assert set(_config(r)["plan"]) == {
        "name", "revision", "status", "areas", "workers", "totals", "campaign_days",
    }  # fmt: skip
    assert set(_config(r)["plan"]["areas"][0]) == {
        "id", "geometry", "centroid", "buildings", "visits", "worker", "left_out",
    }  # fmt: skip


def test_workers_who_are_not_plain_codes_are_numbered(client, da, user):
    plan = _plan(da, workers=("someone@example.org", "+2526100000"))
    _link, raw, _p = partner_review.issue_link(da, plan.id, user=user)
    url = reverse("microplans:plan_review_link", args=[raw])
    r = client.get(url)
    assert "someone@example.org" not in r.content.decode() and "2526100000" not in r.content.decode()
    assert [w["name"] for w in _config(r)["plan"]["workers"]] == ["Worker 1", "Worker 2"]
    r = _comment(client, url, plan, kind="worker", target="Worker 2", reason="too_far")
    assert r.json()["state"]["comments"][0]["target"] == "Worker 2"
    assert PlanReviewComment.objects.get().target == "someone@example.org"  # planners see who it is


# ---- comments ----


def test_a_comment_is_kept_with_who_where_and_why(client, plan, issued):
    r = _comment(client, issued[1], plan, note="  Flooded since May ")
    assert r.status_code == 200
    comment = PlanReviewComment.objects.get()
    assert (comment.author_name, comment.reason, comment.note) == ("Amina", "not_safe", "Flooded since May")
    assert comment.lon == pytest.approx(plan.work_areas[0]["centroid"][0], abs=1e-5)
    assert r.json()["state"]["comments"][0]["reason_label"] == "Not safe"
    assert PlanReviewLink.objects.get().last_used_at is not None


def test_a_missing_place_can_be_marked_near_the_plan_only(client, plan, issued):
    near = {"kind": "place", "target": "", "reason": "families_missing"}
    assert _comment(client, issued[1], plan, **near, lon=45.05, lat=2.03).status_code == 200
    assert _comment(client, issued[1], plan, **near, lon=8.5, lat=12.0).status_code == 400
    assert _comment(client, issued[1], plan, **near, lon="45", lat=None).status_code == 400
    assert PlanReviewComment.objects.count() == 1


@pytest.mark.parametrize(
    "bad",
    [
        {"name": " "},
        {"reason": "because"},
        {"reason": "other", "note": ""},
        {"target": "NOPE"},
        {"kind": "worker", "target": "NOPE"},
        {"kind": "plan"},
        {"note": "x" * 1001},
    ],
)
def test_a_comment_that_makes_no_sense_is_refused(client, plan, issued, bad):
    r = _comment(client, issued[1], plan, **bad)
    assert r.status_code == 400 and r.json()["detail"]
    assert not PlanReviewComment.objects.exists()


def test_a_work_area_of_another_plan_is_refused(client, da, issued):
    other = _plan(da, lon=46.0)
    assert _comment(client, issued[1], other).status_code == 400


def test_a_comment_can_be_taken_back_until_the_answer_is_sent(client, da, plan, issued):
    _comment(client, issued[1], plan)
    pk = PlanReviewComment.objects.get().pk
    assert _post(client, issued[1], action="withdraw", id=pk).json()["state"]["comments"] == []
    assert _post(client, issued[1], action="withdraw", id=pk).status_code == 400
    assert _post(client, issued[1], action="withdraw", id="x").status_code == 400


def test_one_link_cannot_remove_what_came_through_another(client, da, plan, issued, user):
    _comment(client, issued[1], plan)
    _link, raw, _p = partner_review.issue_link(da, plan.id, user=user)
    url = reverse("microplans:plan_review_link", args=[raw])
    assert _post(client, url, action="withdraw", id=PlanReviewComment.objects.get().pk).status_code == 400
    assert PlanReviewComment.objects.get().withdrawn_at is None


def test_saving_needs_a_csrf_token(issued, plan):
    from django.test import Client

    assert _comment(Client(enforce_csrf_checks=True), issued[1], plan).status_code == 403


# ---- the answer ----


def _decide(client, url, decision, **extra):
    revision = _config(client.get(url))["plan"]["revision"]
    return _post(client, url, **{"action": "decide", "decision": decision, "revision": revision, "name": "A", **extra})


def test_approving_moves_the_plan_and_closes_the_review(client, da, plan, issued):
    r = _decide(client, issued[1], "approve", name="Amina", note="Looks right")
    assert r.status_code == 200, r.content
    assert r.json()["state"]["open"] is False
    now = da.get_plan(plan.id)
    assert now.status == "approved"
    assert now.data["status_log"][-1]["actor"] == "partner review: Amina"
    assert now.data["partner_decision"]["decision"] == "approve"
    assert now.data["partner_decision"]["at"]
    assert _comment(client, issued[1], plan).status_code == 409
    assert client.get(issued[1]).status_code == 200  # still readable


def test_asking_for_changes_sends_the_plan_back_with_its_comments(client, da, plan, issued):
    _comment(client, issued[1], plan)
    assert _decide(client, issued[1], "changes").status_code == 200
    assert da.get_plan(plan.id).status == "draft"
    decision = PlanReviewDecision.objects.get()
    assert decision.applied and list(decision.comments.all()) == [PlanReviewComment.objects.get()]
    # Sent to review again, the same link takes a second answer.
    da.transition_plan(plan.id, "in_review", "planner")
    assert _decide(client, issued[1], "approve").status_code == 200
    assert da.get_plan(plan.id).status == "approved"


def test_asking_for_changes_needs_something_to_change(client, da, plan, issued):
    assert _decide(client, issued[1], "changes").status_code == 400
    assert _decide(client, issued[1], "changes", note="Too many workers").status_code == 200


def test_an_answer_to_a_plan_that_changed_meanwhile_is_refused(client, da, plan, issued):
    old = da.get_plan(plan.id).data["revision"]
    da.regroup_plan(plan.id, {"strategy": "bbox"}, "planner")
    r = _decide(client, issued[1], "approve", revision=old)
    assert r.status_code == 409 and "changed" in r.json()["detail"]
    assert not PlanReviewDecision.objects.exists()
    assert da.get_plan(plan.id).status == "in_review"


def test_a_failed_save_leaves_no_answer_behind(client, da, plan, issued, monkeypatch):
    from connect_labs.microplans.core import data_access

    def stale(*args, **kwargs):
        raise data_access.StalePlanError("changed")

    monkeypatch.setattr(data_access.ProgramPlanDataAccess, "record_partner_decision", stale)
    _comment(client, issued[1], plan)
    assert _decide(client, issued[1], "approve").status_code == 409
    assert not PlanReviewDecision.objects.exists()
    assert PlanReviewComment.objects.get().decision_id is None


def test_a_program_held_in_connect_shows_a_snapshot_and_waits_for_a_planner(client, da, plan, issued, monkeypatch):
    link, url, _raw = issued
    now = da.get_plan(plan.id)
    link.snapshot = {
        "page": partner_review.public_plan(now),
        "workers": partner_review.worker_labels(now.work_areas),
    }
    link.save()
    monkeypatch.setattr(partner_review, "_live_access", lambda pid: pytest.fail("read Connect with no sign-in"))
    assert client.get(url).status_code == 200
    assert _comment(client, url, plan, kind="worker", target="BAI-01").status_code == 200
    assert _decide(client, url, "approve").json()["state"]["open"] is False
    assert PlanReviewDecision.objects.get().applied is False
    assert da.get_plan(plan.id).status == "in_review"
    assert partner_review.review_state(PROGRAM, now)["awaiting_planner"] == "approved"


# ---- the planner's side ----


@pytest.fixture
def planner(client, user, monkeypatch):
    """A signed-in planner who may use the program."""
    from connect_labs.microplans import access

    monkeypatch.setattr(access, "scope_denied_reason", lambda *a, **k: None)
    real = ProgramPlanDataAccess.__init__

    def init(self, program_id, **kwargs):
        real(self, program_id, access_token="labs-local")

    monkeypatch.setattr(ProgramPlanDataAccess, "__init__", init)
    client.force_login(user)
    session = client.session
    session["labs_oauth"] = {"access_token": "t", "expires_at": (timezone.now() + timedelta(days=1)).timestamp()}
    session.save()
    return client


def test_planners_issue_see_and_stop_links_from_the_plan_page(planner, plan):
    url = reverse("microplans:program_plan_partner_review", args=[PROGRAM, plan.id])
    out = _post(planner, url, action="issue", label="Village partner").json()
    assert "/microplans/r/" in out["url"]
    assert out["review"]["plan_status"] == "in_review"
    token_page = out["url"].replace("http://testserver", "")
    _comment(planner, token_page, plan)
    review = planner.get(url).json()["review"]
    assert review["open_comments"] == 1
    assert review["comments"][0]["still_in_plan"] is True
    assert out["url"] not in json.dumps(review)
    out = _post(planner, url, action="revoke", link_id=review["links"][0]["id"]).json()
    assert out["review"]["links"][0]["state"] == "revoked"
    assert planner.get(token_page).status_code == 404


def test_the_preview_shows_the_page_and_the_walking_figures_take_settings(planner, plan):
    r = planner.get(reverse("microplans:program_plan_partner_preview", args=[PROGRAM, plan.id]))
    assert r.status_code == 200 and _config(r)["preview"] is True
    url = reverse("microplans:program_plan_feasibility", args=[PROGRAM, plan.id])
    before = planner.get(url).json()
    assert before["feasibility"]["limits"]["campaign_days"]["value"] == 20
    after = _post(planner, url, settings={"campaign_days": 5}, revision=before["revision"]).json()
    assert after["feasibility"]["limits"]["campaign_days"]["value"] == 5
    assert _post(planner, url, settings={"campaign_days": 5}, revision=before["revision"]).status_code == 409
    assert _post(planner, url, settings={"campaign_days": 0}).status_code == 400


@pytest.mark.parametrize(
    "name", ["program_plan_partner_review", "program_plan_partner_preview", "program_plan_feasibility"]
)
def test_the_planner_side_needs_a_sign_in(client, plan, name):
    assert client.get(reverse(f"microplans:{name}", args=[PROGRAM, plan.id])).status_code == 302


def test_the_plan_page_and_glossary_carry_the_panels(planner, plan):
    page = planner.get(reverse("microplans:program_review", args=[PROGRAM, plan.id])).content.decode()
    assert "Can this be walked?" in page and "Partner review" in page
    glossary = planner.get(reverse("microplans:metric_glossary")).content.decode()
    assert "We found no published density" in glossary and "10.1186/s12913-020-05972-2" in glossary
