"""MCP tools for a plan's partner review and its walking figures."""

import json

import pytest

from connect_labs.labs.synthetic.models import SyntheticOpportunity
from connect_labs.mcp.tool_registry import MCPToolError, get_tool
from connect_labs.microplans.core.data_access import ProgramPlanDataAccess

pytestmark = pytest.mark.django_db
PROG = 10_412
_EMPTY = {"type": "FeatureCollection", "features": []}
_HULLS = {
    "type": "FeatureCollection",
    "features": [
        {
            "type": "Feature",
            "geometry": {"type": "Polygon", "coordinates": [[[x, 2], [x + 0.001, 2], [x + 0.001, 2.001], [x, 2]]]},
            "properties": {"cluster": f"C{x}", "building_count": 12, "expected_visit_count": 10},
        }
        for x in (45.0, 45.002, 45.1)
    ],
}


@pytest.fixture
def plan(db, monkeypatch):
    from connect_labs.mcp.tools import synthetic as syn

    monkeypatch.setattr(syn, "_require_opportunity_access", lambda user, opportunity_id: None)
    SyntheticOpportunity.objects.create(
        opportunity_id=PROG, label="P", program_name="P", gdrive_folder_id="f", labs_only=True
    )
    da = ProgramPlanDataAccess(PROG, access_token="labs-local")
    return da.create_plan(region="N", name="N", mode="coverage", pins=_EMPTY, hulls=_HULLS)


def _call(name, user, plan, **kwargs):
    return get_tool(name).handler(user=user, program_id=PROG, plan_id=plan.id, **kwargs)


def test_a_link_is_issued_listed_without_its_url_and_revoked(plan, user, client):
    out = _call("microplans_review_link_issue", user, plan, label="Partner")
    assert out["plan_status"] == "in_review"
    path = "/microplans/r/" + out["url"].split("/microplans/r/")[1]
    assert client.get(path).status_code == 200
    listed = _call("microplans_review_links", user, plan)
    assert out["url"] not in json.dumps(listed)
    _call("microplans_review_link_revoke", user, plan, link_id=out["link"]["id"])
    assert client.get(path).status_code == 404
    with pytest.raises(MCPToolError):
        _call("microplans_review_link_revoke", user, plan, link_id=999_999)


def test_reading_a_plan_gives_its_status_and_the_partners_comments(plan, user, client):
    out = _call("microplans_review_link_issue", user, plan)
    path = "/microplans/r/" + out["url"].split("/microplans/r/")[1]
    area = plan.work_areas[0]["id"]
    body = {"action": "comment", "kind": "area", "target": area, "reason": "nobody_lives_here", "name": "Amina"}
    assert client.post(path, json.dumps(body), content_type="application/json").status_code == 200
    read = _call("microplans_plan_work_areas", user, plan)
    assert read["status"] == "in_review"
    comment = read["partner_review"]["comments"][0]
    assert (comment["target"], comment["reason"], comment["name"]) == (area, "nobody_lives_here", "Amina")


def test_walking_figures_try_settings_and_save_them(plan, user):
    assert _call("microplans_feasibility", user, plan)["limits"]["campaign_days"]["value"] == 20
    tried = _call("microplans_feasibility", user, plan, settings={"campaign_days": 2})
    assert tried["limits"]["campaign_days"]["value"] == 2
    assert _call("microplans_feasibility", user, plan)["limits"]["campaign_days"]["value"] == 20
    _call("microplans_feasibility_set", user, plan, settings={"campaign_days": 2, "max_gap_km": 3})
    _call("microplans_feasibility_set", user, plan, settings={"campaign_days": None})
    saved = _call("microplans_feasibility", user, plan)["limits"]
    assert (saved["campaign_days"]["value"], saved["max_gap_km"]["value"]) == (20, 3)
    with pytest.raises(MCPToolError):
        _call("microplans_feasibility", user, plan, settings={"nope": 1})
