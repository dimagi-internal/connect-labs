"""How easy each place an organisation works in is to reach (solicitations/reach.py).

What these pin:
  * a picked place is rated as itself; a whole country is rated region by region,
    and a country with no regions in the place index is rated as itself;
  * a page refuses to save until every place is rated, and saves nothing then;
  * a draft response saves unrated, a submitted one does not;
  * the ratings travel with the areas: onto the organisation's service areas, into
    the targeting history, and from a response to the organisation.

The boundary resolver is replaced by invented squares, and the place index by a
fixed list of Nigeria's regions (Kano, Lagos).
"""

from __future__ import annotations

import json

import pytest
from canopy_sdk.testing.built_once import built_once
from django.core.exceptions import ValidationError
from django.urls import reverse

from connect_labs.solicitations import access, geography, reach, service_areas, targeting
from connect_labs.solicitations.data_access import SolicitationsDataAccess
from connect_labs.solicitations.local_models import SolicitationResponse
from connect_labs.solicitations.tests.factories import grant, make_org, make_user

pytestmark = pytest.mark.django_db


def _square(x0, y0, x1, y1):
    return {"type": "Polygon", "coordinates": [[[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]]}


SHAPES = {
    "Nigeria": _square(3, 4, 14, 14),
    "Kano": _square(8, 11, 9, 12),
    "Gwale": _square(8.4, 11.4, 8.5, 11.5),
    "Lagos": _square(3, 6, 4, 7),
    "Ghana": _square(-3, 5, 1, 11),
}


def area(name, level, country="NGA", **kw):
    return {"name": name, "level": level, "source": "labs", "country": country, "ref": {"boundary_id": name}, **kw}


NIGERIA, KANO, GWALE, LAGOS = area("Nigeria", 0), area("Kano", 1), area("Gwale", 3), area("Lagos", 1)
GHANA = area("Ghana", 0, country="GHA")


def rated(**ratings):
    return json.dumps([{"key": k, "reach": v} for k, v in ratings.items()])


_REAL_REGIONS = reach._regions


@pytest.fixture(autouse=True)
def boundaries(monkeypatch):
    monkeypatch.setattr(service_areas, "_resolve_geometry", lambda desc: SHAPES.get(desc["name"]))
    # Nigeria's regions are Kano and Lagos; Ghana has none in the index.
    monkeypatch.setattr(reach, "_regions", lambda iso: [KANO, LAGOS] if iso == "NGA" else [])


@built_once
def world():
    org = make_org("firm-org")
    member = make_user("member")
    grant(member, org)
    owner_org = make_org("owner-org")
    owner = make_user("owner")
    grant(owner, owner_org)
    return {"org": org, "member": member, "owner_org": owner_org, "owner": owner}


def stored(*areas):
    return service_areas.normalise(list(areas), field="areas", country_only=True)


# -- which places are rated ----------------------------------------------------------


def test_a_picked_place_is_rated_as_itself():
    assert [(r["key"], r["level"]) for r in reach.to_rate(stored(GWALE, LAGOS))] == [("Gwale", 3), ("Lagos", 1)]


def test_a_whole_country_is_rated_region_by_region():
    rows = reach.to_rate(stored(NIGERIA))
    assert [r["name"] for r in rows] == ["Kano", "Lagos"]
    assert {r["whole_country"] for r in rows} == {"Nigeria"}


def test_a_country_only_named_is_rated_by_its_regions_too():
    rows = reach.to_rate(stored({**NIGERIA, "no_detail": True}))
    assert [r["name"] for r in rows] == ["Kano", "Lagos"]


def test_a_country_with_no_regions_in_the_index_is_rated_as_itself():
    assert [r["name"] for r in reach.to_rate(stored(GHANA))] == ["Ghana"]


# -- the rule: rate every place -------------------------------------------------------


def test_every_place_must_be_rated_and_the_missing_ones_are_named():
    with pytest.raises(ValidationError, match="before saving: Lagos"):
        reach.clean(rated(Kano="easy"), stored(NIGERIA), required=True)


def test_only_easy_moderate_or_hard():
    with pytest.raises(ValidationError, match="not impossible"):
        reach.clean(rated(Kano="impossible"), stored(KANO), required=False)


def test_a_rating_for_a_place_not_asked_about_is_dropped():
    rows = reach.clean(rated(Kano="hard", Lagos="easy"), stored(KANO), required=True)
    assert [(r["key"], r["reach"]) for r in rows] == [("Kano", "hard")]


def test_not_required_keeps_what_was_rated():
    rows = reach.clean(rated(Kano="moderate"), stored(NIGERIA), required=False)
    assert [(r["name"], r["reach"]) for r in rows] == [("Kano", "moderate")]


# -- an organisation's own page and its link -----------------------------------------


def test_setting_where_an_organisation_works_keeps_the_ratings(world):
    caller = access.Caller(user=world["member"])
    record = geography.set_org_areas(
        caller,
        world["org"],
        [NIGERIA],
        user=world["member"],
        reach_raw=rated(Kano="easy", Lagos="hard"),
        require_reach=True,
    )
    assert record.areas[0]["name"] == "Nigeria"  # the answer stays a country
    assert [(r["name"], r["reach"]) for r in record.reach] == [("Kano", "easy"), ("Lagos", "hard")]
    assert targeting.current(world["org"], "").reach == record.reach


def test_a_page_save_with_a_place_unrated_saves_nothing(world):
    caller = access.Caller(user=world["member"])
    with pytest.raises(ValidationError, match="Lagos"):
        geography.set_org_areas(
            caller, world["org"], [NIGERIA], user=world["member"], reach_raw=rated(Kano="easy"), require_reach=True
        )
    assert geography.org_areas(world["org"]) == []


def test_the_org_page_refuses_an_unrated_save_and_keeps_what_was_said(client, world):
    client.force_login(world["member"])
    url = reverse("solicitations:org_areas", kwargs={"org_slug": world["org"].slug})
    page = client.get(url).content.decode()
    assert 'data-testid="reach"' in page and "area_reach.js" in page
    refused = client.post(url, {"action": "save", "areas": json.dumps([NIGERIA]), "reach": rated(Kano="easy")})
    assert refused.status_code == 400
    body = refused.content.decode()
    assert "before saving: Lagos" in body
    assert '"initial": {"Kano": "easy"}' in body  # the rating given is not lost
    assert geography.org_areas(world["org"]) == []
    saved = client.post(
        url, {"action": "save", "areas": json.dumps([NIGERIA]), "reach": rated(Kano="easy", Lagos="moderate")}
    )
    assert saved.status_code == 302
    assert len(geography.org_areas_record(world["org"]).reach) == 2


def test_a_link_save_needs_every_place_rated(client, world):
    _, raw = geography.issue_link(access.Caller(user=world["member"]), org=world["org"], user=world["member"])
    url = reverse("solicitations:geography_link", kwargs={"token": raw})
    refused = client.post(url, {"areas": json.dumps([NIGERIA])})
    assert refused.status_code == 400 and "Kano, Lagos" in refused.content.decode()
    assert geography.org_areas(world["org"]) == []
    saved = client.post(url, {"areas": json.dumps([NIGERIA]), "reach": rated(Kano="hard", Lagos="hard")})
    assert saved.status_code == 200 and "how easy 2 places are to reach" in saved.content.decode()
    assert {r["reach"] for r in geography.org_areas_record(world["org"]).reach} == {"hard"}


def test_a_call_link_asks_no_ratings(client, world):
    da = SolicitationsDataAccess(user=world["owner"])
    call = da.create_solicitation(
        {"title": "Survey", "description": "d", "solicitation_type": "rfp", "status": "active", "is_public": True},
        owner_org=world["owner_org"],
    )
    _, raw = geography.issue_link(access.Caller(user=world["owner"]), solicitation=call, user=world["owner"])
    url = reverse("solicitations:geography_link", kwargs={"token": raw})
    assert 'data-testid="reach"' not in client.get(url).content.decode()
    assert client.post(url, {"areas": json.dumps([KANO])}).status_code == 200


# -- a response -----------------------------------------------------------------------


@built_once
def call(world):
    return SolicitationsDataAccess(user=world["owner"]).create_solicitation(
        {"title": "Survey", "description": "d", "solicitation_type": "rfp", "status": "active", "is_public": True},
        owner_org=world["owner_org"],
    )


def _respond(client, call, **extra):
    body = {"org": "firm-org", "question_q1": "x", "service_areas": json.dumps([KANO, LAGOS]), **extra}
    return client.post(reverse("solicitations:respond", kwargs={"pk": call.public_id}), body)


def test_a_response_cannot_be_submitted_unrated_but_a_draft_can(client, world, call):
    client.force_login(world["member"])
    refused = _respond(client, call, service_area_reach=rated(Kano="easy"), submit="1")
    assert refused.status_code == 200 and "before saving: Lagos" in refused.content.decode()
    assert not SolicitationResponse.objects.exclude(status="draft").exists()
    draft = _respond(client, call, service_area_reach=rated(Kano="easy"), save_draft="1")
    assert draft.status_code == 302
    assert [r["key"] for r in SolicitationResponse.objects.get(status="draft").service_area_reach] == ["Kano"]


def test_a_submitted_response_carries_its_ratings_to_the_organisation(client, world, call):
    client.force_login(world["member"])
    sent = _respond(client, call, service_area_reach=rated(Kano="easy", Lagos="moderate"), submit="1")
    assert sent.status_code == 302
    response = SolicitationResponse.objects.get(status="submitted")
    assert [(r["key"], r["reach"]) for r in response.service_area_reach] == [("Kano", "easy"), ("Lagos", "moderate")]
    assert [r["key"] for r in geography.org_areas_record(world["org"]).reach] == ["Kano", "Lagos"]


def test_the_api_can_still_respond_without_ratings(world, call):
    response = SolicitationsDataAccess(user=world["member"]).create_response(
        call.public_id,
        llo_entity_id="firm-org",
        data={"responses": {}, "status": "submitted", "service_areas": [KANO]},
    )
    assert response.status == "submitted" and response.service_area_reach == []


# -- review follow-ups -------------------------------------------------------------------


def _down(iso):
    raise reach.RegionsUnavailable(iso)


def test_a_place_index_outage_never_drops_stored_ratings(monkeypatch):
    kept = reach.clean(rated(Kano="easy", Lagos="hard"), stored(NIGERIA), required=False)
    monkeypatch.setattr(reach, "_regions", _down)
    # Stored rows (as a response's re-clean sends them) are kept as they were.
    assert reach.clean(kept, stored(NIGERIA), required=False) == kept
    # A bare {key: rating} cannot be checked against regions nobody can list: refused, not emptied.
    with pytest.raises(ValidationError, match="could not be loaded"):
        reach.clean(rated(Kano="easy"), stored(NIGERIA), required=False)
    with pytest.raises(ValidationError, match="could not be loaded"):
        reach.clean(kept, stored(NIGERIA), required=True)


def test_a_rating_key_must_be_text_and_a_page_skips_malformed_rows():
    with pytest.raises(ValidationError, match="key"):
        reach.clean(json.dumps([{"key": ["Kano"], "reach": "easy"}]), stored(KANO), required=True)
    assert reach.initial([{"key": ["Kano"], "reach": "easy"}, {"key": "Lagos", "reach": "hard"}]) == {"Lagos": "hard"}


def test_a_targeting_save_for_no_programme_keeps_the_ratings(world):
    org, member = world["org"], world["member"]
    geography.set_org_areas(access.Caller(user=member), org, [NIGERIA], reach_raw=rated(Kano="easy", Lagos="hard"))
    targeting.submit(
        access.Caller(user=member),
        org,
        programme="",
        source="eoi_response",
        areas=[{**NIGERIA, "grade": "working"}],
    )
    assert reach.initial(geography.org_areas_record(org).reach) == {"Kano": "easy", "Lagos": "hard"}


def test_only_members_see_ratings_through_mcp(world):
    from connect_labs.mcp.tools import geography as tools

    org, member = world["org"], world["member"]
    geography.set_org_areas(access.Caller(user=member), org, [KANO], reach_raw=rated(Kano="moderate"))
    assert [r["reach"] for r in tools.org_service_areas_get(member, org=org.slug)["reach"]] == ["moderate"]
    assert tools.org_service_areas_get(world["owner"], org=org.slug)["reach"] is None


def test_a_draft_save_during_a_regions_outage_keeps_the_ratings(world, call, monkeypatch):
    """End to end: a level that fails to load makes the index incomplete, and a draft resave keeps the ratings."""
    from connect_labs.microplans.core import place_index

    da = SolicitationsDataAccess(user=world["member"])
    response = da.create_response(
        call.public_id,
        llo_entity_id="firm-org",
        data={
            "responses": {},
            "status": "draft",
            "service_areas": [NIGERIA],
            "service_area_reach": rated(Kano="easy", Lagos="hard"),
        },
    )
    assert [r["key"] for r in response.service_area_reach] == ["Kano", "Lagos"]

    monkeypatch.setattr(reach, "_regions", _REAL_REGIONS)  # the real lookup, over an index that is cold...
    monkeypatch.setattr(place_index, "_load", lambda iso3: ([], False))  # ...and built while a level is down
    place_index._MEMORY.clear()
    monkeypatch.setattr(place_index.cache, "get", lambda *a, **kw: None)
    again = da.update_response(response.pk, {"service_areas": [NIGERIA]})
    assert [(r["key"], r["reach"]) for r in again.service_area_reach] == [("Kano", "easy"), ("Lagos", "hard")]
