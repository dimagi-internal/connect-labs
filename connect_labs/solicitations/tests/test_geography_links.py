"""Geography links: set where an organisation works, or a call's area limits, without a login.

The design these pin (solicitations/geography.py, geography_views.py):
  * only a keyed hash of a token is stored, the raw token is returned once, and an
    unknown, expired or revoked token gets one and the same refusal;
  * issuing needs the standing the change itself needs (org members / support,
    the call's managers), and a micro-plan call gets no link;
  * a save through a link writes only its own target and is recorded;
  * the boundary endpoints the map reads work behind the token, without a login.
"""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
from canopy_sdk.testing.built_once import built_once
from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse
from django.utils import timezone

from connect_labs.solicitations import access, geography
from connect_labs.solicitations.geography_models import GeographyLink, GeographyLinkSave, OrgServiceAreas

pytestmark = pytest.mark.django_db

SQUARE = {"type": "Polygon", "coordinates": [[[8, 11], [9, 11], [9, 12], [8, 12], [8, 11]]]}
INNER = {"type": "Polygon", "coordinates": [[[8.2, 11.2], [8.4, 11.2], [8.4, 11.4], [8.2, 11.4], [8.2, 11.2]]]}


def _desc(name="Kano", level=1, boundary_id="b-kano"):
    return {"name": name, "level": level, "source": "labs", "country": "NGA", "ref": {"boundary_id": boundary_id}}


@pytest.fixture(autouse=True)
def boundaries(monkeypatch):
    """Resolve descriptors to fixed shapes instead of the boundary sources."""
    shapes = {"b-kano": SQUARE, "b-gwale": INNER}
    monkeypatch.setattr(
        "connect_labs.solicitations.service_areas._resolve_geometry",
        lambda desc: shapes.get((desc.get("ref") or {}).get("boundary_id")),
    )


@built_once
def org(db):
    from connect_labs.labs.models import LabsOrg

    return LabsOrg.objects.create(name="Somali Health Partners", slug="somali-health-partners")


@pytest.fixture
def member(org, monkeypatch, django_user_model):
    user = django_user_model.objects.create_user(username="member", email="member@example.org")
    monkeypatch.setattr(access.Caller, "is_member", lambda self, o: self.user == user and o.pk == org.pk)
    monkeypatch.setattr(access.Caller, "is_operator", property(lambda self: False))
    return user


@pytest.fixture
def stranger(django_user_model):
    return django_user_model.objects.create_user(username="stranger", email="stranger@example.org")


@built_once
def call(org):
    from connect_labs.solicitations.local_models import Solicitation

    return Solicitation.objects.create(title="Bay region CHW call", owner_org=org, source="labs")


# -- tokens and issuing ---------------------------------------------------------------


def test_only_a_hash_is_kept_and_the_raw_token_finds_the_link(org, member):
    link, raw = geography.issue_link(access.Caller(user=member), org=org, label="for Amina", user=member)
    assert raw not in link.token_hash and link.token_hash == geography.hash_token(raw)
    assert geography.find_usable_link(raw).pk == link.pk
    assert link.kind == "org" and link.org == org and link.label == "for Amina"
    assert timedelta(days=29) < link.expires_at - timezone.now() <= timedelta(days=30)


def test_a_supply_update_link_hash_never_matches(org, member):
    from connect_labs.supply_chain.update_links import tokens

    _, raw = geography.issue_link(access.Caller(user=member), org=org, user=member)
    assert tokens.hash_token(raw) != geography.hash_token(raw)


@pytest.mark.parametrize("change", ["expire", "revoke"])
def test_expired_or_revoked_links_find_nothing(org, member, change):
    link, raw = geography.issue_link(access.Caller(user=member), org=org, user=member)
    if change == "expire":
        GeographyLink.objects.filter(pk=link.pk).update(expires_at=timezone.now() - timedelta(seconds=1))
    else:
        geography.revoke_link(access.Caller(user=member), link, user=member)
    assert geography.find_usable_link(raw) is None
    assert geography.find_usable_link("not-a-token") is None
    assert geography.find_usable_link("x" * 500) is None


def test_a_stranger_cannot_issue_or_revoke(org, member, stranger):
    with pytest.raises(PermissionDenied):
        geography.issue_link(access.Caller(user=stranger), org=org, user=stranger)
    link, _ = geography.issue_link(access.Caller(user=member), org=org, user=member)
    with pytest.raises(PermissionDenied):
        geography.revoke_link(access.Caller(user=stranger), link, user=stranger)


def test_days_are_bounded(org, member):
    with pytest.raises(ValidationError):
        geography.issue_link(access.Caller(user=member), org=org, days=geography.MAX_DAYS + 1, user=member)


def test_a_micro_plan_call_gets_no_link(call, member):
    call.plans = [{"id": 1, "name": "Plan A"}]
    call.save(update_fields=["plans"])
    with pytest.raises(ValidationError):
        geography.issue_link(access.Caller(user=member), solicitation=call, user=member)


# -- saving through a link ------------------------------------------------------------


def test_an_org_link_sets_the_orgs_areas_and_is_recorded(org, member):
    link, _ = geography.issue_link(access.Caller(user=member), org=org, user=member)
    areas = geography.save_through_link(link, json.dumps([_desc()]))
    record = OrgServiceAreas.objects.get(org=org)
    assert [a["name"] for a in record.areas] == ["Kano"] and record.areas[0]["geometry"]
    assert record.updated_via_id == link.pk and record.updated_by is None
    save = GeographyLinkSave.objects.get(link=link)
    assert save.area_count == 1 and "Kano" in save.summary
    assert areas == record.areas


def test_a_call_link_sets_only_that_calls_limits(call, member):
    link, _ = geography.issue_link(access.Caller(user=member), solicitation=call, user=member)
    geography.save_through_link(link, [_desc()])
    call.refresh_from_db()
    assert [a["name"] for a in call.service_area_limits] == ["Kano"]
    assert not OrgServiceAreas.objects.exists()


def test_an_empty_save_is_refused(org, member):
    link, _ = geography.issue_link(access.Caller(user=member), org=org, user=member)
    with pytest.raises(ValidationError):
        geography.save_through_link(link, "[]")


def test_a_revoked_link_cannot_save(org, member):
    link, _ = geography.issue_link(access.Caller(user=member), org=org, user=member)
    geography.revoke_link(access.Caller(user=member), link, user=member)
    with pytest.raises(PermissionDenied):
        geography.save_through_link(link, [_desc()])


def test_a_member_sets_the_orgs_areas_signed_in(org, member, stranger):
    geography.set_org_areas(access.Caller(user=member), org, [_desc(), _desc("Gwale", 3, "b-gwale")], user=member)
    # Gwale lies inside Kano, so only Kano is kept (service_areas drops nested picks).
    assert [a["name"] for a in geography.org_areas(org)] == ["Kano"]
    with pytest.raises(PermissionDenied):
        geography.set_org_areas(access.Caller(user=stranger), org, [_desc()], user=stranger)


# -- the page behind a link -------------------------------------------------------------


def test_the_link_page_needs_no_login_and_saves(client, org, member):
    link, raw = geography.issue_link(access.Caller(user=member), org=org, user=member)
    url = reverse("solicitations:geography_link", kwargs={"token": raw})
    page = client.get(url)
    assert page.status_code == 200
    assert "no-store" in page["Cache-Control"] and "noindex" in page["X-Robots-Tag"]
    assert "Where Somali Health Partners works" in page.content.decode()
    # The map reads boundaries through the token, not the sign-in-only endpoints.
    config = page.content.decode()
    assert f"/solicitations/g/{raw}/boundaries/viewport/" in config
    saved = client.post(
        url, {"areas": json.dumps([_desc()]), "reach": json.dumps([{"key": "b-kano", "reach": "easy"}])}
    )
    assert saved.status_code == 200 and 'data-testid="geo-saved"' in saved.content.decode()
    assert [a["name"] for a in geography.org_areas(org)] == ["Kano"]


def test_every_bad_token_gets_the_same_answer(client, org, member):
    link, raw = geography.issue_link(access.Caller(user=member), org=org, user=member)
    geography.revoke_link(access.Caller(user=member), link, user=member)
    revoked = client.get(reverse("solicitations:geography_link", kwargs={"token": raw}))
    unknown = client.get(reverse("solicitations:geography_link", kwargs={"token": "nope"}))
    assert revoked.status_code == unknown.status_code == 404
    assert revoked.content == unknown.content


def test_boundary_endpoints_work_behind_the_token_without_a_login(client, org, member, monkeypatch):
    from connect_labs.microplans.core import admin_boundaries

    class Resolver:
        def level_coverage(self, country):
            return {
                1: {"source": "hdx", "coverage": 1.0, "offered": True},
                2: {"source": "hdx", "coverage": 1.0, "offered": True},
            }

    monkeypatch.setattr(admin_boundaries, "get_resolver", lambda: Resolver())
    _, raw = geography.issue_link(access.Caller(user=member), org=org, user=member)
    ok = client.get(reverse("solicitations:geography_link_levels", kwargs={"token": raw}), {"iso": "SOM"})
    assert ok.status_code == 200 and ok.json()["levels"] == [1, 2]
    refused = client.get(reverse("solicitations:geography_link_levels", kwargs={"token": "nope"}), {"iso": "SOM"})
    assert refused.status_code == 404
    # The sign-in endpoint itself still wants a login.
    assert client.get(reverse("microplans:boundary_levels"), {"iso": "SOM"}).status_code in (302, 401, 403)


# -- the signed-in pages ----------------------------------------------------------------


def test_issuing_on_the_org_page_shows_the_link_once(client, org, member):
    client.force_login(member)
    url = reverse("solicitations:org_areas", kwargs={"org_slug": org.slug})
    assert client.get(url).status_code == 200
    issued = client.post(url, {"action": "issue", "label": "for Amina", "days": "14"})
    assert issued.status_code == 200
    body = issued.content.decode()
    assert 'data-testid="geo-new-link"' in body and "/solicitations/g/" in body
    link = GeographyLink.objects.get(org=org)
    assert link.label == "for Amina"
    # Shown once: the next page view does not carry it.
    assert "/solicitations/g/" not in client.get(url).content.decode()


def test_a_stranger_cannot_open_the_org_areas_page(client, org, member, stranger):
    client.force_login(stranger)
    assert client.get(reverse("solicitations:org_areas", kwargs={"org_slug": org.slug})).status_code == 403


def test_call_area_links_page_issues_a_call_link(client, call, member):
    client.force_login(member)
    url = reverse("solicitations:call_area_links", kwargs={"pk": call.public_id})
    assert client.get(url).status_code == 200
    issued = client.post(url, {"action": "issue", "label": "Bay office"})
    assert issued.status_code == 200 and 'data-testid="geo-new-link"' in issued.content.decode()
    assert GeographyLink.objects.get(solicitation=call).kind == "call"


# -- MCP tools --------------------------------------------------------------------------


def test_mcp_issue_list_revoke_and_set(org, member):
    from connect_labs.mcp.tool_registry import MCPToolError
    from connect_labs.mcp.tools import geography as tools

    issued = tools.geography_link_issue(member, org=org.slug, label="for Amina")
    assert "/solicitations/g/" in issued["url"] and issued["link"]["label"] == "for Amina"
    listed = tools.geography_link_list(member, org=org.slug)["links"]
    assert [link["id"] for link in listed] == [issued["link"]["id"]] and "token_hash" not in listed[0]
    assert tools.geography_link_revoke(member, link_id=issued["link"]["id"])["link"]["state"] == "revoked"

    tools.org_service_areas_set(member, org=org.slug, areas=[_desc()])
    got = tools.org_service_areas_get(member, org=org.slug)
    assert got["described"] == ["Kano (Level 1)"] and "geometry" not in got["areas"][0]

    with pytest.raises(MCPToolError):
        tools.geography_link_issue(member, org=org.slug, solicitation_id=1)


def test_mcp_refuses_a_stranger(org, member, stranger):
    from connect_labs.mcp.tool_registry import MCPToolError
    from connect_labs.mcp.tools import geography as tools

    with pytest.raises(MCPToolError):
        tools.geography_link_issue(stranger, org=org.slug)
    with pytest.raises(MCPToolError):
        tools.geography_link_list(stranger, org=org.slug)


def test_the_marketplace_org_page_shows_where_it_works(client, org, member):
    client.force_login(member)
    url = reverse("marketplace:organisation", kwargs={"slug": org.slug})
    assert "Not set yet." in client.get(url).content.decode()
    geography.set_org_areas(access.Caller(user=member), org, [_desc()], user=member)
    body = client.get(url).content.decode()
    assert 'data-testid="org-service-areas"' in body and "Kano (Level 1)" in body
    assert reverse("solicitations:org_areas", kwargs={"org_slug": org.slug}) in body


def test_an_organisation_is_asked_its_countries_first_and_a_calls_owner_is_not(client, org, call, member):
    def asks(url):
        return '-countries" class=' in client.get(url).content.decode()

    _, for_org = geography.issue_link(access.Caller(user=member), org=org, user=member)
    _, for_call = geography.issue_link(access.Caller(user=member), solicitation=call, user=member)
    assert asks(reverse("solicitations:geography_link", kwargs={"token": for_org}))
    assert not asks(reverse("solicitations:geography_link", kwargs={"token": for_call}))
