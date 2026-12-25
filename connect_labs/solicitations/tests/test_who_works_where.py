"""Who works where: counting organisations by the places they say they work in today.

The map is a few invented squares: the West region holds two districts, North and South
holds none of them, and every organisation is invented.
"""

from __future__ import annotations

import json

import pytest
from canopy_sdk.testing.built_once import built_once
from django.urls import reverse

from connect_labs.marketplace.models import OrgProfile
from connect_labs.solicitations import geography, service_areas
from connect_labs.solicitations.data_access import SolicitationsDataAccess
from connect_labs.solicitations.geography_models import OrgServiceAreas
from connect_labs.solicitations.tests.factories import grant, make_call, make_org, make_user

pytestmark = pytest.mark.django_db

URL = "solicitations:who_works_where"


def square(x0, y0, x1, y1):
    return {"type": "Polygon", "coordinates": [[[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]]}


SHAPES = {
    "Uganda": square(0, 0, 40, 40),
    "West": square(0, 0, 10, 10),
    "East": square(20, 0, 30, 10),
    "Mbarara": square(1, 1, 2, 2),
    "Kabale": square(5, 5, 6, 6),
    "Kenya": square(50, 0, 60, 10),
    "Nairobi": square(51, 1, 52, 2),
}


def place(name, level, country="UGA"):
    return {"name": name, "level": level, "source": "labs", "country": country, "ref": {"boundary_id": name}}


WEST, EAST = place("West", 1), place("East", 1)
MBARARA, KABALE = place("Mbarara", 2), place("Kabale", 2)
UGANDA, KENYA = place("Uganda", 0), place("Kenya", 0, "KEN")


@pytest.fixture(autouse=True)
def boundaries(monkeypatch):
    monkeypatch.setattr(service_areas, "_resolve_geometry", lambda desc: SHAPES.get(desc["name"]))


def works_in(slug, *places, **kw):
    org = make_org(slug, **kw)
    areas = service_areas.normalise(list(places), field="areas", country_only=True)
    OrgServiceAreas.objects.create(org=org, areas=areas)
    return org


def ask(*places):
    got = geography.who_works_where(service_areas.normalise(list(places), field="place"))
    return (
        [(r["org"].slug, [a["name"] for a in r["areas"]], r["wider"]) for r in got["works"]],
        [r["org"].slug for r in got["whole_country"]],
        got["unanswered"],
    )


@built_once
def orgs():
    works_in("all-of-west", WEST)
    works_in("both-districts", MBARARA, KABALE)
    works_in("east-only", EAST)
    works_in("kenya", KENYA)
    works_in("whole-uganda", UGANDA)


def test_a_region_counts_each_organisation_in_it_once(orgs):
    works, whole, _ = ask(WEST)
    assert works == [
        ("all-of-west", ["West"], False),
        ("both-districts", ["Mbarara", "Kabale"], False),
    ]
    assert whole == ["whole-uganda"]


def test_all_of_a_region_counts_for_a_district_in_it_and_says_so(orgs):
    works, _, _ = ask(KABALE)
    assert works == [("all-of-west", ["West"], True), ("both-districts", ["Kabale"], False)]


def test_a_whole_country_counts_everyone_in_it_and_nobody_outside(orgs):
    works, whole, _ = ask(UGANDA)
    assert [w[0] for w in works] == ["all-of-west", "both-districts", "east-only", "whole-uganda"]
    assert whole == []


def test_several_places_count_an_organisation_once(orgs):
    works, _, _ = ask(MBARARA, KABALE)
    assert [w[0] for w in works] == ["all-of-west", "both-districts"]


def test_made_up_organisations_are_left_out():
    works_in("demo", WEST, labs_only=True)
    assert ask(WEST)[0] == []


def test_the_organisations_that_have_not_said_are_counted_by_country():
    OrgProfile.objects.create(org=make_org("quiet"), countries=["Uganda"])
    OrgProfile.objects.create(org=make_org("elsewhere"), countries=["Kenya"])
    answered = works_in("answered", EAST)
    OrgProfile.objects.create(org=answered, country_iso3="UGA")
    assert ask(WEST)[2] == 1


def test_niger_is_not_also_nigeria():
    OrgProfile.objects.create(org=make_org("niger-org"), countries=["Niger"])
    OrgProfile.objects.create(org=make_org("nigeria-org"), countries=["Nigeria"])
    assert [o.slug for o in geography.directory_orgs(country="Niger")] == ["niger-org"]
    assert [o.slug for o in geography.directory_orgs(country="NGA")] == ["nigeria-org"]


# -- the page ------------------------------------------------------------------------------


def test_only_dimagi_staff_see_the_page(client, orgs):
    client.force_login(make_user("someone"))
    assert client.get(reverse(URL)).status_code == 403
    client.force_login(make_user("helper", staff=True))
    page = client.get(reverse(URL))
    assert page.status_code == 200 and page["Cache-Control"] == "no-store"
    assert "www-answer" not in page.content.decode()


def test_the_page_answers_for_a_place_and_can_add_the_whole_country_answers(client, orgs):
    client.force_login(make_user("helper", staff=True))
    page = client.get(reverse(URL), {"place": json.dumps([WEST])}).content.decode()
    assert "2 organisations" in page and "Both Districts" in page
    assert "Whole Uganda</a>" not in page and "Include the 1 that answered" in page
    page = client.get(reverse(URL), {"place": json.dumps([WEST]), "country_wide": "1"}).content.decode()
    assert "3 organisations" in page and "Whole Uganda</a>" in page


def test_a_country_with_no_places_given_is_told_apart_from_all_of_it(client, orgs):
    works_in("just-uganda", {**UGANDA, "no_detail": True})
    _works, whole, _unanswered = ask(WEST)
    assert set(whole) == {"just-uganda", "whole-uganda"}
    client.force_login(make_user("helper", staff=True))
    page = client.get(reverse(URL), {"place": json.dumps([WEST]), "country_wide": "1"}).content.decode()
    assert page.count("Uganda (no places given)<") == 1 and page.count("All of Uganda<") == 1
    # Asking about the country itself says it too.
    page = client.get(reverse(URL), {"place": json.dumps([UGANDA])}).content.decode()
    assert page.count("Uganda (no places given)<") == 1 and page.count("All of Uganda<") == 1


def test_each_country_answered_is_shown_as_it_was_answered(client):
    works_in("two-countries", {**UGANDA, "no_detail": True}, KENYA)
    client.force_login(make_user("helper", staff=True))
    asked = json.dumps([WEST, place("Nairobi", 1, "KEN")])
    page = client.get(reverse(URL), {"place": asked, "country_wide": "1"}).content.decode()
    assert "Uganda (no places given), All of Kenya<" in page


def test_a_place_that_cannot_be_found_is_an_error_on_the_page(client, orgs):
    client.force_login(make_user("helper", staff=True))
    page = client.get(reverse(URL), {"place": json.dumps([place("Nowhere", 2)])})
    assert page.status_code == 400 and 'data-testid="www-error"' in page.content.decode()
    assert client.get(reverse(URL), {"place": "not json"}).status_code == 400


# -- an answer on a call is the organisation's answer ------------------------------------------


@built_once
def firm():
    org, user = make_org("firm-org"), make_user("applicant")
    grant(user, org)
    return org, user


def respond(user, call, areas, status="submitted"):
    da = SolicitationsDataAccess(user=user)
    data = {"service_areas": areas, "responses": {"q1": "x"}, "status": status}
    response = da.create_response(call.public_id, llo_entity_id="firm-org", data=data)
    geography.record_from_response(da.caller, response, user=user)


def test_answering_where_you_work_on_a_call_keeps_it_for_the_organisation(firm):
    org, user = firm
    call = make_call(make_org("owner-org"), status="active")
    respond(user, call, [MBARARA], status="draft")
    assert geography.org_areas(org) == []
    respond(user, call, [MBARARA])
    assert [a["name"] for a in geography.org_areas(org)] == ["Mbarara"]
    assert geography.org_areas_record(org).updated_by == user


def test_a_limited_calls_areas_are_not_where_the_organisation_works(firm):
    org, user = firm
    limits = service_areas.normalise([WEST], field="service_area_limits")
    call = make_call(make_org("owner-org"), status="active", service_area_limits=limits)
    respond(user, call, [MBARARA])
    assert geography.org_areas(org) == []


def test_the_respond_page_asks_where_you_work_now_and_starts_from_what_you_said(client, firm):
    org, user = firm
    OrgServiceAreas.objects.create(org=org, areas=service_areas.normalise([KABALE], field="areas"))
    call = make_call(make_org("owner-org"), status="active")
    client.force_login(user)
    page = client.get(reverse("solicitations:respond", kwargs={"pk": call.public_id})).content.decode()
    assert "Where do you work now?" in page
    assert "Add every place you work today. Please be as specific as possible." in page
    assert "Kabale" in page
    assert reverse("microplans:boundary_tree") in page
