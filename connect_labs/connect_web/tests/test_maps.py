"""Maps: locations and boundaries in case lists (`geo`, `screens`), and the worker's Connect work areas
(`work_areas`, `api.WorkAreasView`, `connect_web_work_areas`) read from their restore.

What matters: the case-list columns are read as the phone reads them (an ``address`` column, a
"lat lon …" ring or WKT boundary, a colour); work areas come from the worker's own restore with
the worker's own HQ token — never from the browser, never shown to it — only for a claimed
opportunity, cached briefly and dropped by a submitted deliver form; and a ``work_area_update``
form's photo is submitted under the name the form records.
"""

import json
from pathlib import Path

import pytest
from canopy_sdk.testing.built_once import built_once
from django.urls import reverse

from connect_labs.commcare_screens import client
from connect_labs.connect_web import geo
from connect_labs.connect_web import mcp_tools as tools
from connect_labs.connect_web import screens, service, work_areas
from connect_labs.mcp.tool_registry import MCPToolError

from . import fake_formplayer, fakes

OPP = fakes.OPP_UUID
CASE_LIST = json.loads((Path(__file__).parent / "fixtures" / "work_areas.json").read_text())["case_list"]
WA1, WA2 = "0f8c3a10-aaaa-4bbb-8ccc-000000000001", "0f8c3a10-aaaa-4bbb-8ccc-000000000002"


def _claim(servers):
    servers.opportunities = [fakes.opportunity(claim={"max_payments": 20, "date_claimed": "2026-11-05"})]


# -- geo: the same reading as the player's geo.ts --------------------------------------------


def test_points_rings_and_wkt_parse_as_the_player_does():
    assert geo.parse_point("12.5 8.25 410 12") == (12.5, 8.25)
    assert geo.parse_point("0 0") is None and geo.parse_point("Kano") is None
    ring = geo.parse_ring("12.0 8.5 12.0 8.6 12.1 8.6")
    assert ring[0] == ring[-1] == (12.0, 8.5) and len(ring) == 4
    assert geo.parse_ring("12.5 8.25 410 12") is None  # a geopoint is not a ring
    wkt = geo.parse_wkt("POLYGON ((8.5 12.0, 8.6 12.0, 8.6 12.1, 8.5 12.0))")
    assert wkt == [[[(12.0, 8.5), (12.0, 8.6), (12.1, 8.6), (12.0, 8.5)]]]
    multi = geo.parse_wkt("MULTIPOLYGON (((8.5 12, 8.6 12, 8.6 12.1, 8.5 12)), ((9 13, 9.1 13, 9.1 13.1, 9 13)))")
    assert len(multi) == 2 and multi[1][0][0] == (13.0, 9.0)
    assert geo.parse_wkt("POLYGON ((8.5 12.0, 8.6 12.0") is None
    assert geo.parse_color("#80ff0000") == "#ff0000" and geo.parse_color("red") is None


def test_map_fields_read_the_address_column_and_find_the_boundary_and_colour():
    assert geo.map_fields(CASE_LIST) == {"location": 2, "popup": None, "boundary": 3, "color": 4}
    assert geo.map_fields(fake_formplayer.fixture("case_list")) == {
        "location": None,
        "popup": None,
        "boundary": None,
        "color": None,
    }


def test_simplify_keeps_a_ring_closed_and_short():
    ring = [(0.0, float(i)) for i in range(100)] + [(0.0, 0.0)]
    out = geo.simplify(ring, 24)
    assert len(out) <= 25 and out[0] == out[-1] == (0.0, 0.0)


# -- the MCP screens carry locations and boundaries ------------------------------------------


def test_a_case_list_row_carries_its_location_and_boundary_for_an_agent():
    screen = screens.render_navigation(CASE_LIST, ["1"])
    assert screen["map"] == {"location": "Centroid", "boundary": "column 3"}
    assert screen["columns"] == ["Work area", "Status", "Centroid"]
    first, second, third = screen["rows"]
    assert first["location"] == [12.0051, 8.5151]
    assert first["boundary"]["vertices"] == 4
    assert first["boundary"]["center"] == [12.0051, 8.5151]
    assert first["boundary"]["outline"][0] == first["boundary"]["outline"][-1]
    assert first["boundary"]["color"] == "#2563eb"
    assert second["boundary"]["color"] == "#d97706"  # Android's #AARRGGBB
    assert "location" not in third and "boundary" not in third


def test_a_case_list_without_geo_columns_is_unchanged():
    screen = screens.render_navigation(fake_formplayer.fixture("case_list"), ["0"])
    assert "map" not in screen
    assert all(set(r) == {"select", "values"} for r in screen["rows"])


# -- work areas from the restore -------------------------------------------------------------


def test_the_restore_parser_keeps_open_work_area_cases_only():
    cases = work_areas.parse_cases(fakes.WORK_AREA_RESTORE.encode())
    assert [c["case_id"] for c in cases] == [WA1, WA2]  # not the household, not the closed one
    assert cases[0]["case_name"] == "KN-WA-001"
    assert cases[0]["properties"]["wa_status"] == "NOT_VISITED"
    assert "owner_id" not in cases[0]["properties"]


def test_a_restore_with_a_dtd_is_refused():
    evil = b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><OpenRosaResponse>&a;</OpenRosaResponse>'
    assert work_areas.parse_cases(evil) == []


def test_a_work_area_prefers_the_wkt_and_falls_back_to_the_ring():
    by_id = {c["case_id"]: work_areas.work_area(c) for c in work_areas.parse_cases(fakes.WORK_AREA_RESTORE.encode())}
    one, two = by_id[WA1], by_id[WA2]
    assert one["status"] == "NOT_VISITED" and one["status_label"] == "Not visited"
    assert one["centroid"] == [12.0051, 8.5151]
    assert one["polygons"][0][0][0] == [12.0001, 8.5101]  # WKT is lon lat; served as lat lon
    assert (one["expected_visit_count"], one["building_count"]) == (30, 42)
    assert (one["ward"], one["lga"], one["state"], one["group"]) == ("Fagge", "Kano Municipal", "Kano", "G1")
    assert two["polygons"][0][0][0] == [12.0201, 8.5301]  # empty WKT: the bounding_box ring
    assert two["status_label"] == "Visits complete"


@built_once
def acting(client, staff, pool_worker):
    client.force_login(staff)
    service.check_out(staff, pool_worker)
    return client


def _get(client, **params):
    return client.get(reverse("connect_web:api_work_areas", args=[OPP]), params)


@pytest.mark.django_db
def test_the_api_reads_the_workers_restore_with_their_own_hq_token(acting, servers):
    _claim(servers)
    response = _get(acting)
    assert response.status_code == 200, response.content
    data = response.json()
    assert [a["case_id"] for a in data["work_areas"]] == [WA1, WA2]  # NOT_VISITED before complete
    assert data["counts"] == {"NOT_VISITED": 1, "EXPECTED_VISIT_REACHED": 1}
    (restore,) = (r for r in servers.requests if r.url.path.endswith("/phone/restore/"))
    assert restore.url.path == "/a/nets-deliver/phone/restore/"
    assert restore.url.params["skip_fixtures"] == "true"
    assert restore.url.params["device_id"] == client.CASES_DEVICE
    assert restore.headers["Authorization"].startswith("Bearer hq-")
    text = response.content.decode()
    for secret in ("hq-1", "pid-access", "pooluserone@", fakes.BUILD_IDS["deliverapp456"]):
        assert secret not in text, secret


@pytest.mark.django_db
def test_work_areas_are_cached_and_a_deliver_submit_drops_them(acting, servers, staff):
    _claim(servers)
    assert _get(acting).status_code == 200
    assert _get(acting).status_code == 200
    assert servers.restores_served == 1
    assert _get(acting, fresh="1").status_code == 200
    assert servers.restores_served == 2
    session = service.current_session(staff)
    service.form_submitted(session, OPP, "deliver")
    assert _get(acting).status_code == 200
    assert servers.restores_served == 3


@pytest.mark.django_db
def test_an_unclaimed_opportunity_has_no_work_areas_to_read(acting, servers):
    response = _get(acting)
    assert response.status_code == 409
    assert servers.restores_served == 0


@pytest.mark.django_db
def test_no_work_areas_is_an_empty_list(acting, servers):
    _claim(servers)
    servers.restore_xml = servers.restore_xml.replace("<case_type>work-area</case_type>", "<case_type>x</case_type>")
    assert _get(acting).json() == {"work_areas": [], "counts": {}}


@pytest.mark.django_db
@pytest.mark.parametrize("status,retryable", [(202, True), (500, True), (401, False)])
def test_a_restore_hq_refuses_is_a_plain_error_and_is_not_cached(acting, servers, status, retryable):
    _claim(servers)
    servers.restore_status = status
    response = _get(acting)
    assert response.status_code == 502
    assert response.json()["error"]["retryable"] is retryable
    servers.restore_status = 200
    assert _get(acting).status_code == 200


@pytest.mark.django_db
def test_the_mcp_tool_lists_work_areas_with_outlines(staff, pool_worker, servers):
    service.check_out(staff, pool_worker)
    _claim(servers)
    result = tools.connect_web_work_areas(staff, OPP)
    assert result["total"] == 2
    assert result["counts"] == {"NOT_VISITED": 1, "EXPECTED_VISIT_REACHED": 1}
    first = result["work_areas"][0]
    assert first["case_id"] == WA1 and first["status_label"] == "Not visited"
    assert first["vertices"] == 4 and first["outline"][0] == first["outline"][-1]
    assert first["expected_visit_count"] == 30
    assert "hq-1" not in json.dumps(result)


@pytest.mark.django_db
def test_the_mcp_tool_needs_a_claim(staff, pool_worker, servers):
    service.check_out(staff, pool_worker)
    with pytest.raises(MCPToolError):
        tools.connect_web_work_areas(staff, OPP)


# -- the pages hand the player a Mapbox token only if it is a public one ---------------------


@pytest.mark.django_db
@pytest.mark.parametrize("token,expected", [("pk.public", "pk.public"), ("sk.secret", ""), (None, "")])
def test_only_a_public_mapbox_token_reaches_the_page(acting, servers, settings, token, expected):
    settings.MAPBOX_TOKEN = token
    _claim(servers)
    page = acting.get(reverse("connect_web:opportunity", args=[OPP]), {"tab": "deliver"})
    assert page.status_code == 200
    config = page.context["work_areas_config"]
    assert config["mapboxToken"] == expected
    assert config["opportunityId"] == OPP
    html = page.content.decode()
    assert 'id="cw-work-areas-root"' in html and "connect-web-bundle.js" in html
    if token and not expected:
        assert token not in html
    form = acting.get(reverse("connect_web:form_entry", args=[OPP, "deliver"]))
    assert form.context["player_config"]["mapboxToken"] == expected


@pytest.mark.django_db
def test_no_work_areas_mount_before_a_claim(acting, servers):
    page = acting.get(reverse("connect_web:opportunity", args=[OPP]), {"tab": "deliver"})
    assert "work_areas_config" not in page.context
    assert "cw-work-areas-root" not in page.content.decode()


# -- work_area_update: the photo evidence goes through the existing photo path ---------------


@pytest.mark.django_db
def test_a_work_area_update_photo_is_answered_with_the_name_formplayer_gives_it(acting, servers):
    """Connect's processor needs `photo_evidence` to name one of the form's attachments. The
    player sends the photo to Formplayer's ``answer_media``, which stores it under a generated
    name and answers the question with that name — the name the submission attaches it as — so
    the form's `photo_evidence` (a calculate on the photo question) matches by construction. Labs
    must pass the photo through unrenamed and keep the answer Formplayer returns."""
    _claim(servers)
    nav = acting.post(
        reverse("connect_web:api_navigate", args=[OPP, "deliver"]),
        data=json.dumps({"selections": ["0", "1"]}),
        content_type="application/json",
    )
    session_id = nav.json()["session_id"]
    jpeg = b"\xff\xd8\xff\xe0" + b"0" * 64
    from django.core.files.uploadedfile import SimpleUploadedFile

    response = acting.post(
        reverse("connect_web:api_answer_media", args=[OPP, "deliver"]),
        {"session_id": session_id, "ix": "1", "file": SimpleUploadedFile("evidence.jpg", jpeg, "image/jpeg")},
    )
    assert response.status_code == 200, response.content
    (call,) = (r for r in servers.formplayer.requests if r.url.path == "/answer_media")
    assert jpeg in call.content  # the bytes as taken, not re-encoded or renamed by labs
    named = next(n for n in response.json()["tree"] if n.get("ix") == "1")["answer"]
    assert named == "1700000000000.jpg"  # Formplayer's name for the attachment
    submit = acting.post(
        reverse("connect_web:api_submit", args=[OPP, "deliver"]),
        data=json.dumps({"session_id": session_id, "answers": {"1": named}, "meta_location": "12.0051 8.5151 0 8"}),
        content_type="application/json",
    )
    assert submit.json()["status"] == "success"
    sent = servers.formplayer.body_for("submit-all")[-1]
    assert sent["answers"]["1"] == named and sent["meta_location"] == "12.0051 8.5151 0 8"


def test_the_routes_the_bundle_builds_match_the_urls():
    """static/connect_web/api.ts builds these from fixed routes (no page text becomes a URL)."""
    assert reverse("connect_web:api_work_areas", args=["X"]) == "/connect-web/api/opportunities/X/work-areas/"
    assert reverse("connect_web:form_entry", args=["X", "deliver"]) == "/connect-web/opportunities/X/form/deliver/"
