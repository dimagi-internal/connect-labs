"""A follow-up study's fieldwork: the firm records visits by household id, the owner reads them by group.

The rule these tests hold: the firm's side (its visits, its progress, what the simulate tool
returns) never carries the key -- no group, weight, source or worker, and no group names. Only the
owner's monitor joins the key in, and only someone who can open the plan reaches it.
"""

from __future__ import annotations

import json
import random

import pytest
from canopy_sdk.testing.built_once import built_once
from django.urls import reverse

from connect_labs.microplans.followup import service, survey
from connect_labs.microplans.models import FollowupVisit
from connect_labs.microplans.tests.test_followup_study import _followup_plan, _login, fake_da  # noqa: F401
from connect_labs.solicitations.tests.factories import grant, make_call, make_org, make_response, make_user

GROUP_NAMES = ("treated", "screened_not_treated", "intervention_area", "comparison_area")


def _assert_firm_safe(payload, key):
    text = json.dumps(payload)
    for field in survey.KEY_FIELDS:
        assert f'"{field}"' not in text, f"{field} reached the firm"
    for name in GROUP_NAMES:
        assert name not in text, f"{name} reached the firm"
    for row in key:
        assert row["source"] not in text


# --- the instrument ---------------------------------------------------------------------------


def test_a_visit_to_an_id_not_on_the_firms_list_is_refused():
    with pytest.raises(survey.VisitError, match="not on your household list"):
        survey.validate_visit(["HH-0001"], "HH-0999", {"reached": "yes"})


def test_answers_follow_the_skip_logic_and_the_options():
    ids = ["HH-0001"]
    assert survey.validate_visit(ids, "HH-0001", {"reached": "no"}) == {"reached": "no"}
    with pytest.raises(survey.VisitError, match="does not apply"):
        survey.validate_visit(ids, "HH-0001", {"reached": "no", "child_under5": "yes"})
    with pytest.raises(survey.VisitError, match="not one of"):
        survey.validate_visit(ids, "HH-0001", {"reached": "maybe"})
    with pytest.raises(survey.VisitError, match="Unknown questions"):
        survey.validate_visit(ids, "HH-0001", {"reached": "yes", "group": "treated"})


def test_simulated_visits_are_valid_firm_visits_and_carry_nothing_else():
    _, out = _followup_plan()
    visits = survey.simulate_visits(out["key"], seed=3, completion=1.0)
    assert len(visits) == len(out["key"])
    firm_ids = [r["id"] for r in out["firm"]]
    for visit in visits:
        assert set(visit) == {"household_id", "lat", "lon", "visited_at", "answers"}
        assert survey.validate_visit(firm_ids, visit["household_id"], visit["answers"]) == visit["answers"]
    assert survey.simulate_visits(out["key"], seed=3, completion=1.0)[0]["answers"] == visits[0]["answers"]


def test_simulated_groups_differ_the_way_the_programme_would_make_them():
    rng = random.Random(7)
    rutf = {
        g: sum(survey.simulate_answers(g, rng).get("received_rutf") == "yes" for _ in range(2000)) for g in GROUP_NAMES
    }
    assert rutf["treated"] > rutf["screened_not_treated"] and rutf["intervention_area"] > rutf["comparison_area"]


# --- the owner's monitor ----------------------------------------------------------------------


def test_monitor_counts_completion_and_weights_shares_by_group():
    key = [
        {"id": "HH-1", "group": "treated", "weight": 1.0},
        {"id": "HH-2", "group": "treated", "weight": 1.0},
        {"id": "HH-3", "group": "intervention_area", "weight": 3.0},
        {"id": "HH-4", "group": "intervention_area", "weight": 1.0},
        {"id": "HH-5", "group": "comparison_area", "weight": 2.0},
    ]
    yes = {"reached": "yes", "child_under5": "yes", "screened": "yes", "received_rutf": "yes", "recovered": "yes"}
    no = {"reached": "yes", "child_under5": "yes", "screened": "no", "received_rutf": "no"}
    visits = [
        {"household_id": "HH-1", "answers": yes, "visited_at": "2026-12-01T10:00:00+00:00"},
        {"household_id": "HH-3", "answers": yes, "visited_at": "2026-12-02T10:00:00+00:00"},
        {"household_id": "HH-4", "answers": no, "visited_at": "2026-12-03T10:00:00+00:00"},
        {"household_id": "HH-9", "answers": yes, "visited_at": "2026-12-03T10:00:00+00:00"},
    ]
    result = survey.monitor(key, visits)
    by = {g["group"]: g for g in result["groups"]}
    assert (by["treated"]["assigned"], by["treated"]["visited"], by["treated"]["completion"]) == (2, 1, 0.5)
    rutf = {h["question"]: h for h in by["intervention_area"]["headline"]}["received_rutf"]
    assert rutf["share"] == pytest.approx(0.75) and rutf["n"] == 2  # weight 3 of 4
    assert rutf["few"] is True  # two answers: shown, but marked as too few to read
    assert by["comparison_area"]["visited"] == 0 and by["comparison_area"]["completion"] == 0.0
    assert result["total"] == {"assigned": 5, "visited": 3, "completion": 0.6}
    assert result["unmatched"] == 1 and result["last_visit_at"].startswith("2026-12-03")


def test_the_firms_progress_carries_no_key():
    _, out = _followup_plan()
    visits = survey.simulate_visits(out["key"], seed=1, completion=0.5)
    progress = survey.firm_progress(out["firm"], visits)
    assert progress["total"] == len(out["firm"]) and progress["visited"] == len(visits)
    for household in progress["households"]:
        assert set(household) == {"id", "lat", "lon", "visited", "visited_at"}
    _assert_firm_safe(progress, out["key"])


# --- labs-side: the awarded firm, recorded visits, the tools and the page ----------------------


@built_once
def awarded(db):
    owner_org = make_org("owner-org")
    owner = make_user("owner-u")
    grant(owner, owner_org)
    firm = make_org("sahel-field-research", name="Sahel Field Research")
    plan, out = _followup_plan()
    call = make_call(owner_org, listed=False, source_plan_ids=[plan.id])
    response = make_response(call, None, llo_entity=firm, synthetic=True)
    response.status = "awarded"
    response.demonstration_award = True
    response.save()
    return {"plan": plan, "out": out, "call": call, "response": response, "owner": owner}


@pytest.mark.django_db
def test_visits_are_recorded_against_the_firms_list_and_monitored_by_group(awarded):
    plan, out = awarded["plan"], awarded["out"]
    assert service.awarded_firm(plan.id)[1].pk == awarded["response"].pk
    visits = survey.simulate_visits(out["key"], seed=2, completion=0.8)
    visits.append({"household_id": "HH-9999", "answers": {"reached": "yes"}, "visited_at": visits[0]["visited_at"]})
    result = service.record_visits(
        program_id=10242, plan=plan, firm="sahel-field-research", visits=visits, synthetic=True
    )
    assert result["recorded"] == len(visits) - 1
    assert result["refused"][0]["household_id"] == "HH-9999"
    stored = FollowupVisit.objects.filter(plan_id=plan.id)
    assert stored.count() == len(visits) - 1
    for visit in stored:
        assert set(visit.as_dict()) == {
            "household_id",
            "enumerator",
            "lat",
            "lon",
            "visited_at",
            "started_at",
            "answers",
        }
    _assert_firm_safe(service.firm_view(plan), out["key"])
    monitor = service.owner_monitor(plan)
    assert monitor["total"]["visited"] == len(visits) - 1
    assert monitor["firm"]["name"] and monitor["firm"]["demonstration_award"] is True


@pytest.fixture
def tool_access(monkeypatch, awarded):
    from types import SimpleNamespace

    from connect_labs.mcp.tools import microplans_followup as tools

    plan = awarded["plan"]
    fake = SimpleNamespace(program_id=10242, get_plan=lambda pid: plan if int(pid) == plan.id else None)
    monkeypatch.setattr(tools, "_require_program_access", lambda user, program_id: None)
    monkeypatch.setattr(tools, "_data_access", lambda user, program_id: fake)
    # 10242 is a labs-only programme the way a synthetic clone is filed (its opportunity, 10243,
    # under it): the programme check says so; the opportunity check alone would not.
    from connect_labs.labs.synthetic import local_records_backend as lrb

    monkeypatch.setattr(lrb, "is_labs_only_program_id", lambda pid: int(pid) == 10242)
    monkeypatch.setattr(lrb, "is_labs_only_opportunity_id", lambda pid: False)
    return awarded


def _call(user, name, args):
    from connect_labs.mcp.testing import call_tool, mint_token

    envelope = call_tool(mint_token(user, name="t")[1], name, args)
    return envelope["result"]


@pytest.mark.django_db
def test_the_simulate_tool_records_the_awarded_firms_visits_and_returns_no_groups(tool_access):
    plan, out, owner = tool_access["plan"], tool_access["out"], tool_access["owner"]
    result = _call(owner, "microplans_followup_simulate_visits", {"program_id": 10242, "plan_id": plan.id})
    assert result["isError"] is False, result
    body = result["structuredContent"]
    assert body["firm"] == "sahel-field-research" and body["recorded"] > 0
    _assert_firm_safe(body, out["key"])
    again = _call(owner, "microplans_followup_simulate_visits", {"program_id": 10242, "plan_id": plan.id, "seed": 9})
    assert again["structuredContent"]["recorded"] == FollowupVisit.objects.filter(plan_id=plan.id).count()
    monitor = _call(owner, "microplans_followup_monitor", {"program_id": 10242, "plan_id": plan.id})
    assert {g["group"] for g in monitor["structuredContent"]["groups"]} == set(GROUP_NAMES)


@pytest.mark.django_db
def test_the_simulate_tool_is_for_synthetic_programmes_only(tool_access):
    result = _call(tool_access["owner"], "microplans_followup_simulate_visits", {"program_id": 25, "plan_id": 9})
    assert result["isError"] is True
    assert result["structuredContent"]["error"]["code"] == "FAILED_PRECONDITION"
    assert not FollowupVisit.objects.exists()


@pytest.mark.django_db
def test_the_simulate_tool_needs_an_award(tool_access):
    tool_access["response"].delete()
    result = _call(tool_access["owner"], "microplans_followup_simulate_visits", {"program_id": 10242, "plan_id": 9})
    assert result["structuredContent"]["error"]["code"] == "FAILED_PRECONDITION"


@pytest.mark.django_db
def test_the_monitor_page_shows_each_group_to_whoever_can_open_the_plan(  # noqa: F811
    client, django_user_model, fake_da, awarded  # noqa: F811
):
    _login(client, django_user_model)
    plan, out = awarded["plan"], awarded["out"]
    fake_da.plans[plan.id] = plan
    service.record_visits(
        program_id=25,
        plan=plan,
        firm="sahel-field-research",
        visits=survey.simulate_visits(out["key"]),
        synthetic=True,
    )
    page = client.get(reverse("microplans:program_followup_monitor", args=[25, plan.id]))
    assert page.status_code == 200
    html = page.content.decode()
    for label in ("Treated", "Screened, not treated", "Intervention ward", "Comparison ward", "Programme reach"):
        assert label in html
    assert "Sahel Field Research" in html
    assert "few answers" in html  # the small test study has groups under 20 answers


@pytest.mark.django_db
def test_the_monitor_page_is_not_there_for_a_plan_you_cannot_open(client, django_user_model, fake_da):  # noqa: F811
    _login(client, django_user_model)
    assert client.get(reverse("microplans:program_followup_monitor", args=[25, 404])).status_code == 404
