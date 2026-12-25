"""A solicitation made from a follow-up survey study: it carries the wards and the household
count, and nothing a responder sees tells them which household is in which group.

The study's snapshot comes from ``microplans.core.solicitation_snapshot`` (the create form's
"from plan" path and ``create_solicitation(source_plan_id=...)`` both use it). These tests make a
real call from it, through the data access the form and the MCP tool share, then render the pages a
responder opens: the call page and the respond page.
"""

from __future__ import annotations

import json
import re
from types import SimpleNamespace

import pytest
from canopy_sdk.testing.built_once import built_once
from django.urls import reverse
from django.utils import timezone

from connect_labs.mcp.testing import call_tool, mint_token
from connect_labs.microplans.core.solicitation_snapshot import build_plan_snapshot
from connect_labs.microplans.tests.test_followup_study import _followup_plan
from connect_labs.solicitations.data_access import SolicitationsDataAccess
from connect_labs.solicitations.local_models import Solicitation
from connect_labs.solicitations.tests.factories import grant, make_org, make_user

pytestmark = pytest.mark.django_db

# Words that would tell a responder there are groups, or which ward is the counterfactual.
GROUP_WORDS = (
    "treated",
    "screened",
    "intervention",
    "comparison",
    "control group",
    "control ward",
    "counterfactual",
    "design weight",
)


@built_once
def world():
    owner_org = make_org("owner-org")
    owner = make_user("owner")
    grant(owner, owner_org)
    firm_org = make_org("firm-org")
    applicant = make_user("applicant")
    grant(applicant, firm_org)
    return {"owner_org": owner_org, "owner": owner, "applicant": applicant}


def _snapshot():
    plan, out = _followup_plan()
    da = SimpleNamespace(program_id=10242, get_plan=lambda pid: plan)
    return build_plan_snapshot(da, plan_id=plan.id), plan, out


def _make_call(world, **kw):
    snapshot, plan, out = _snapshot()
    data = {
        "title": snapshot["suggested_title"],
        "description": "A household survey.",
        "scope_of_work": snapshot["suggested_scope"],
        "solicitation_type": "rfp",
        "status": "active",
        "is_public": True,
        "plans": snapshot["plans"],
        "source_program_id": snapshot["source_program_id"],
        "source_plan_ids": snapshot["source_plan_ids"],
        "questions": [{"id": "q1", "text": "How would you run it?", "type": "textarea"}],
        **kw,
    }
    call = SolicitationsDataAccess(user=world["owner"]).create_solicitation(data, owner_org=world["owner_org"])
    return call, out


def _login(client, user):
    client.force_login(user)
    session = client.session
    session["labs_oauth"] = {"access_token": "t", "expires_at": timezone.now().timestamp() + 3600}
    session.save()


def _assert_nothing_identifies_a_group(text, key):
    lowered = text.lower()
    for word in GROUP_WORDS:
        assert word not in lowered, f"{word!r} reached a responder"
    for row in key:
        assert row["source"] not in text, "a programme case id or cluster reached a responder"
        assert row["id"] not in text, "a household id reached the call itself"


def test_a_follow_up_snapshot_is_a_valid_call_with_its_household_count(world):
    # Before the household count was allowed, the validator refused this snapshot ("unknown keys").
    call, out = _make_call(world)
    entry = call.plans[0]
    assert entry["household_count"] == len(out["firm"])
    assert entry["wards"] == ["Dala", "Gwale"]
    assert "arms" not in entry and all("arm" not in b for b in entry["boundaries"])


def test_the_call_page_names_wards_and_households_and_no_group(client, world):
    call, out = _make_call(world)
    page = client.get(reverse("solicitations:public_detail", kwargs={"pk": call.public_id})).content.decode()
    assert f"{len(out['firm'])} households" in page
    assert "Dala, Gwale" in page
    _assert_nothing_identifies_a_group(page, out["key"])
    coverage = re.search(r'<script id="sol-coverage-data" type="application/json">(.*?)</script>', page, re.S)
    plans = json.loads(coverage.group(1))
    assert all("arm" not in b for p in plans for b in p.get("boundaries", []))
    assert all("arms" not in p for p in plans)


def test_the_respond_page_shows_no_group(client, world):
    call, out = _make_call(world)
    _login(client, world["applicant"])
    page = client.get(reverse("solicitations:respond", kwargs={"pk": call.public_id})).content.decode()
    assert "Which areas can you cover?" in page
    _assert_nothing_identifies_a_group(page, out["key"])


# --- the MCP tool builds the snapshot itself from source_plan_id -----------------------------


@pytest.fixture
def plan_access(monkeypatch):
    plan, out = _followup_plan()
    fake = SimpleNamespace(program_id=10242, get_plan=lambda pid: plan if int(pid) == plan.id else None)
    from connect_labs.mcp.tools import microplans as mp_tools

    monkeypatch.setattr(mp_tools, "_require_program_access", lambda user, program_id: None)
    monkeypatch.setattr(mp_tools, "_data_access", lambda user, program_id: fake)
    return plan, out


def _pat(user):
    return mint_token(user, name="t")[1]


def _ok(envelope):
    assert envelope["result"]["isError"] is False, envelope
    return envelope["result"]["structuredContent"]


def test_create_solicitation_from_a_plan_id_carries_the_blind_snapshot(world, plan_access):
    plan, out = plan_access
    content = _ok(
        call_tool(
            _pat(world["owner"]),
            "create_solicitation",
            {
                "org_slug": "owner-org",
                "program_id": "10242",
                "source_plan_id": plan.id,
                "title": "Household survey firm wanted",
                "description": "A survey.",
                "solicitation_type": "rfp",
            },
        )
    )
    call = Solicitation.objects.get(pk=content["id"])
    assert call.source_plan_ids == [plan.id]
    assert call.plans[0]["household_count"] == len(out["firm"])
    assert "947" not in call.scope_of_work and str(len(out["firm"])) in call.scope_of_work
    _assert_nothing_identifies_a_group(json.dumps({"plans": call.plans, "scope": call.scope_of_work}), out["key"])


def test_create_solicitation_from_a_plan_id_needs_the_programme_and_no_plans(world, plan_access):
    plan, _ = plan_access
    base = {"org_slug": "owner-org", "title": "T", "description": "D", "solicitation_type": "rfp"}
    no_program = call_tool(_pat(world["owner"]), "create_solicitation", {**base, "source_plan_id": plan.id})
    assert no_program["result"]["isError"] is True
    both = call_tool(
        _pat(world["owner"]),
        "create_solicitation",
        {**base, "program_id": "10242", "source_plan_id": plan.id, "plans": [{"plan_id": 1, "name": "x"}]},
    )
    assert both["result"]["isError"] is True
    missing = call_tool(
        _pat(world["owner"]), "create_solicitation", {**base, "program_id": "10242", "source_plan_id": 12345}
    )
    assert missing["result"]["structuredContent"]["error"]["code"] == "NOT_FOUND"
