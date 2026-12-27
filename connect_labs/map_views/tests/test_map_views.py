"""Map views: saved layered maps on the shared area picker (map_views/, docs/map-views.md).

These pin: every layer says real or simulated and where it comes from; the page draws on
the shared AreaPicker (read-only, one config) with a checkbox per layer; ``?layers=`` picks
what starts on and ``?present=1`` hides the chrome; internal layers (a call's respondents
per area) reach only the call's readers, as counts, never names unless asked and allowed;
a targeting layer shows each organisation by its display label; only an owner or Dimagi
staff change a view; and the MCP atoms say the same as the page.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from canopy_sdk.testing.built_once import built_once
from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse

from connect_labs.map_views import layers, service
from connect_labs.mcp.testing import call_tool, mint_token
from connect_labs.mcp.tool_registry import get_tool
from connect_labs.solicitations import access, targeting
from connect_labs.solicitations.tests.factories import make_call, make_org, make_response, make_user

pytestmark = pytest.mark.django_db


def _square(x, y, d=1):
    return {"type": "Polygon", "coordinates": [[[x, y], [x + d, y], [x + d, y + d], [x, y + d], [x, y]]]}


SHAPES = {"r-bay": _square(43, 2), "r-hiraan": _square(45, 4), "d-baidoa": _square(43.5, 2.5, 0.2)}


def area(name, bid, level=1, **extra):
    return {"name": name, "level": level, "source": "hdx", "country": "SOM", "ref": {"boundary_id": bid}, **extra}


@pytest.fixture(autouse=True)
def boundaries(monkeypatch):
    monkeypatch.setattr(
        "connect_labs.solicitations.service_areas._resolve_geometry",
        lambda desc: SHAPES.get((desc.get("ref") or {}).get("boundary_id")),
    )


FMS = {
    "id": "fms",
    "kind": "areas",
    "title": "Federal member states",
    "provenance": "real",
    "source": "A newspaper, 2026",
    "style": "categorical",
    "categories": [
        {"key": "cooperating", "label": "Cooperating", "colour": "#2563eb"},
        {"key": "suspended", "label": "Suspended ties", "colour": "#dc2626"},
    ],
    "areas": [
        area("Bay", "r-bay", category="cooperating", label="South West State"),
        area("Hiraan", "r-hiraan", category="suspended"),
    ],
}
NEED = {
    "id": "need",
    "kind": "areas",
    "title": "Acute malnutrition caseload per under-five",
    "provenance": "real",
    "source": "FSNAU 2026",
    "style": "choropleth",
    "scale": {"label": "Caseload per under-five", "format": "percent"},
    "areas": [area("Baidoa", "d-baidoa", level=2, value=0.4, tip="Under-fives: 100,000", cite="FSNAU 2026")],
}


@built_once
def owner():
    return make_user("owner")


def _save(user, layers_=None, **kw):
    return service.save(user, "test-map", title="Test map", country="SOM", layers=layers_ or [FMS, NEED], **kw)[0]


# -- layers -----------------------------------------------------------------------


def test_every_layer_says_real_or_simulated_and_resolves_its_areas_once():
    with pytest.raises(ValidationError, match="provenance"):
        layers.clean_layers([{**FMS, "provenance": "maybe"}])
    with pytest.raises(ValidationError, match="category must be one of"):
        layers.clean_layers([{**FMS, "areas": [area("Bay", "r-bay", category="other")]}])
    with pytest.raises(ValidationError, match="unique"):
        layers.clean_layers([FMS, FMS])
    with pytest.raises(ValidationError, match="could not find the boundary"):
        layers.clean_layers([{**FMS, "areas": [area("Nowhere", "x-none", category="cooperating")]}])
    [fms] = layers.clean_layers([FMS])
    assert fms["areas"][0]["geometry"]["type"] == "Polygon" and fms["areas"][0]["label"] == "South West State"


def test_respondent_counts_are_always_internal():
    [counts] = layers.clean_layers(
        [{"id": "eoi", "kind": "respondent_area_counts", "provenance": "real", "solicitation": 7, "internal": False}]
    )
    assert counts["internal"] is True


def test_a_choropleth_paints_by_band_and_states_each_value():
    [need] = layers.clean_layers(
        [{**NEED, "areas": [area("Bay", "r-bay", value=0.1), area("Hiraan", "r-hiraan", value=0.9)]}]
    )
    body = layers._render_areas(need)
    colours = [a["colour"] for a in body["areas"]]
    assert colours[0] != colours[1]
    assert "Caseload per under-five: 90%" in body["areas"][1]["tip"]
    assert sum(item["count"] for item in body["legend"]) == 2


def test_merge_replaces_by_id_and_appends(owner):
    _save(owner)
    view, _ = service.save(owner, "test-map", layers=[{**NEED, "title": "Need v2"}, {**FMS, "id": "fms2"}], merge=True)
    assert [la["id"] for la in view.layers] == ["fms", "need", "fms2"]
    assert view.layers[1]["title"] == "Need v2"
    view, _ = service.save(owner, "test-map", remove_layers=["fms2"])
    assert [la["id"] for la in view.layers] == ["fms", "need"]


def test_only_the_owner_or_dimagi_staff_change_a_view(owner):
    _save(owner)
    with pytest.raises(PermissionDenied):
        service.save(make_user("other"), "test-map", title="Mine now")
    service.save(make_user("staffer", staff=True), "test-map", title="Retitled")


# -- the page -----------------------------------------------------------------------


def test_the_page_draws_every_layer_on_the_shared_picker_with_its_badge_and_source(client, owner):
    _save(owner, [FMS, {**NEED, "provenance": "simulated"}])
    client.force_login(make_user("reader"))
    page = client.get(reverse("map_views:view", args=["test-map"]))
    assert page.status_code == 200 and "no-store" in page["Cache-Control"]
    picker = page.context["picker"]
    assert picker["id"] == "mapview" and "input_id" not in picker  # the read-only shared picker
    assert [la["id"] for la in picker["layers"]] == ["fms", "need"]
    assert all(la["areas"][0]["geometry"] for la in picker["layers"])
    body = page.content.decode()
    assert "labs/area_picker.js" in body and 'data-mv-toggle="fms"' in body
    assert ">Real<" in body and ">Simulated<" in body and "Source:</span> FSNAU 2026" in body


def test_layers_in_the_address_choose_what_is_on_and_present_hides_the_chrome(client, owner):
    _save(owner)
    client.force_login(owner)
    url = reverse("map_views:view", args=["test-map"])
    page = client.get(url, {"layers": "need", "present": "1"})
    assert {la["id"]: la["visible"] for la in page.context["picker"]["layers"]} == {"fms": False, "need": True}
    assert page.context["present_mode"] is True
    body = page.content.decode()
    assert 'data-present="1"' in body
    # A screenshot shows only what the link switched on.
    assert 'data-mv-toggle="need"' in body and 'data-mv-toggle="fms"' not in body
    assert client.get(url, {"print": "1"}).context["present_mode"] is True


def test_a_private_view_and_a_signed_out_reader(client, owner):
    _save(owner, visibility="private")
    url = reverse("map_views:view", args=["test-map"])
    assert client.get(url).status_code == 302  # to the labs sign-in
    client.force_login(make_user("reader"))
    assert client.get(url).status_code == 404
    client.force_login(owner)
    assert client.get(url).status_code == 200


# -- internal: who answered a call, by area -------------------------------------------


@built_once
def call_with_respondents():
    owner_org = make_org("call-owner")
    call = make_call(owner_org)
    for slug in ("first-org", "second-org"):
        make_response(call, llo_entity=make_org(slug, name=f"{slug} name"))
    return call


def _counts_layer(call, **extra):
    return {
        "id": "eoi",
        "kind": "respondent_area_counts",
        "title": "Applicants by area",
        "provenance": "real",
        "solicitation": call.pk,
        "areas": [area("Bay", "r-bay", count=2), area("Hiraan", "r-hiraan", count=1)],
        **extra,
    }


def test_respondent_counts_reach_only_the_calls_readers(client, owner, call_with_respondents, monkeypatch):
    call = call_with_respondents
    _save(owner, [FMS, _counts_layer(call)])
    url = reverse("map_views:view", args=["test-map"])
    reader = make_user("reader")
    client.force_login(reader)
    page = client.get(url)
    assert [la["id"] for la in page.context["picker"]["layers"]] == ["fms"]
    assert page.context["withheld"] == 1
    monkeypatch.setattr(layers, "may_read_responses", lambda caller, sol: caller.user == reader)
    page = client.get(url)
    eoi = next(la for la in page.context["panel"] if la["id"] == "eoi")
    assert eoi["internal"] and sum(item["count"] for item in eoi["legend"]) == 2
    assert "first-org name" not in page.content.decode()


def test_counts_from_the_respondents_own_areas_never_name_them_unless_asked(owner, call_with_respondents):
    call = call_with_respondents
    from connect_labs.solicitations.geography_models import OrgServiceAreas
    from connect_labs.solicitations.service_areas import normalise

    for slug in ("first-org", "second-org"):
        org = access.resolve_org(slug)
        OrgServiceAreas.objects.create(org=org, areas=normalise([area("Bay", "r-bay")], field="a"))
    [plain] = layers.clean_layers([{**_counts_layer(call), "areas": []}])
    body = layers._render_counts(plain)
    assert [a["tip"] for a in body["areas"]] == ["2 organisations say they work here"]
    assert "names" not in body
    [named] = layers.clean_layers([{**_counts_layer(call), "areas": [], "names_list": True}])
    assert layers._render_counts(named)["names"] == [{"area": "Bay", "orgs": ["first-org name", "second-org name"]}]


# -- targeting and microplans ---------------------------------------------------------


def test_a_targeting_layer_paints_grades_under_each_organisations_display_label(owner, monkeypatch):
    org = make_org("bay-partner", name="Bay Partner Real Name")
    monkeypatch.setattr(targeting, "may_read", lambda caller, o: True)
    targeting.submit(
        access.Caller(user=make_user("staff", staff=True)),
        org,
        programme="chc",
        source="eoi_response",
        areas=[area("Baidoa", "d-baidoa", level=2, grade="confident")],
        synthetic=True,
    )
    [layer] = layers.clean_layers(
        [
            {
                "id": "t",
                "kind": "targeting",
                "provenance": "simulated",
                "programme": "chc",
                "synthetic": True,
                "orgs": [{"org": "bay-partner", "label": "Baidoa partner"}],
            }
        ]
    )
    body = layers._render_targeting(layer, access.Caller(user=owner))
    colour = {g["key"]: g["colour"] for g in targeting.vocabulary()["grades"]}["confident"]
    assert [(a["name"], a["colour"]) for a in body["areas"]] == [("Baidoa partner: Baidoa", colour)]
    assert body["groups"] == [{"label": "Baidoa partner", "count": 1}]
    assert "Real Name" not in str(body)


def test_a_microplans_layer_with_no_plans_yet_is_a_legend_and_a_note():
    [layer] = layers.clean_layers(
        [
            {
                "id": "microplans",
                "kind": "microplan_work_areas",
                "provenance": "simulated",
                "plan_ids": [],
                "note": "Pending: the simulated campaign week",
            }
        ]
    )
    body = layers._render_microplans(layer, None)
    assert body["areas"] == [] and [c["label"] for c in body["legend"]][:3] == [
        "Covered",
        "Partly covered",
        "Not reached",
    ]
    assert layers._coverage_key(0.85, "x") == "covered" and layers._coverage_key(0.3, "x") == "partly"
    assert layers._coverage_key(0, "x") == "not_reached"


def _campaign(by_day, **extra):
    return {
        "id": "microplans",
        "kind": "microplan_work_areas",
        "provenance": "simulated",
        "program_id": 10,
        "plan_ids": [7],
        "coverage_by_day": by_day,
        **extra,
    }


@pytest.fixture
def plan_7(monkeypatch):
    """Plan 7: two work areas, whose own coverage is the campaign's last."""
    work_areas = [
        {"id": w, "geometry": _square(x, 2), "properties": {"coverage": "covered"}} for w, x in (("a", 43), ("b", 44))
    ]
    plan = SimpleNamespace(name="Baidoa", work_areas=work_areas)
    monkeypatch.setattr("connect_labs.mcp.tools.microplans._require_program_access", lambda user, pid: None)
    monkeypatch.setattr(
        "connect_labs.mcp.tools.microplans._data_access",
        lambda user, pid: SimpleNamespace(get_plan=lambda i: plan, close=lambda: None),
    )


BY_DAY = {"2026-12-07": {"7:a": "covered", "7:b": "not_reached"}, "2026-12-05": {"7:a": "partly"}}


def _counts(body):
    return {c["label"]: c["count"] for c in body["legend"] if c["count"]}


def test_a_day_shows_the_coverage_of_that_day_and_nothing_later(plan_7):
    [layer] = layers.clean_layers([_campaign(BY_DAY, coverage={"7:a": "covered"})])
    # b is not named on the 5th: not reached yet, though the plan itself says covered since.
    assert _counts(layers._render_microplans(layer, None, "2026-12-05")) == {
        "Partly covered": 1,
        "No coverage yet": 1,
    }
    last = layers._render_microplans(layer, None)
    assert last["day"] == "2026-12-07" and last["days"] == ["2026-12-05", "2026-12-07"]
    assert _counts(last) == {"Covered": 1, "Not reached": 1}
    # A day with no record of its own is the last one before it; before the first, the first.
    assert [layers.coverage_day(layer, d) for d in ("2026-12-06", "2026-12-01", "junk")] == [
        "2026-12-05",
        "2026-12-05",
        "2026-12-07",
    ]


def test_a_layer_without_days_is_as_it_was(plan_7):
    layer = _campaign({}, coverage={"7:a": "partly"})
    [layer] = layers.clean_layers([layer])
    body = layers._render_microplans(layer, None, "2026-12-05")
    assert "coverage_by_day" not in layer and "days" not in body
    assert _counts(body) == {"Partly covered": 1, "Covered": 1}


@pytest.mark.parametrize(
    "bad", [{"5 Dec": {}}, {"20261205": {}}, {"2026-12-05": ["a"]}, {"2026-12-05": {"a": "done"}}, ["2026-12-05"]]
)
def test_days_that_are_not_dates_or_not_coverage_are_refused(bad):
    with pytest.raises(ValidationError):
        layers.clean_layers([_campaign(bad)])


def test_the_page_steps_through_the_days_and_keeps_the_rest_of_the_address(client, owner, plan_7):
    _save(owner, [_campaign(BY_DAY)])
    client.force_login(owner)
    url = reverse("map_views:view", args=["test-map"])
    page = client.get(url + "?layers=microplans&at=3.1,43.6,14&day=2026-12-05&present=1").content.decode()
    assert page.count("data-mv-day=") == 2 and 'data-mv-day="2026-12-05" aria-current="date"' in page
    assert "day=2026-12-07" in page and "at=3.1%2C43.6%2C14" in page
    assert "mv-days" not in client.get(url + "?layers=").content.decode()
    assert layers.summary(service.get(owner, "test-map").layers[0])["coverage_days"] == sorted(BY_DAY)


# -- the MCP atoms -------------------------------------------------------------------


def _ok(envelope):
    assert envelope["result"]["isError"] is False, envelope
    return envelope["result"]["structuredContent"]


def test_the_atoms_save_read_and_list_and_withhold_internal_layers(call_with_respondents):
    assert get_tool("map_view_set").is_write is True
    assert get_tool("map_view_get").is_write is False and get_tool("map_view_list").is_write is False
    author = make_user("author")
    _, raw = mint_token(author, name="t")
    saved = _ok(
        call_tool(
            raw,
            "map_view_set",
            {
                "slug": "atoms-map",
                "title": "Atoms",
                "country": "som",
                "layers": [FMS, _counts_layer(call_with_respondents)],
            },
        )
    )
    assert saved["created"] is True and saved["country"] == "SOM" and saved["url"].endswith("/labs/maps/atoms-map/")
    got = _ok(call_tool(raw, "map_view_get", {"slug": "atoms-map"}))
    assert got["layers"][0]["id"] == "fms" and "geometry" not in got["layers"][0]["areas"][0]
    assert got["layers"][1] == {
        "id": "eoi",
        "kind": "respondent_area_counts",
        "title": "Applicants by area",
        "internal": True,
        "withheld": True,
    }
    listed = _ok(call_tool(raw, "map_view_list", {}))
    assert [v["slug"] for v in listed["views"]] == ["atoms-map"]
    _, other = mint_token(make_user("other"), name="t")
    refused = call_tool(other, "map_view_set", {"slug": "atoms-map", "title": "Mine"})
    assert refused["result"]["structuredContent"]["error"]["code"] == "PERMISSION_DENIED"


def test_a_summary_counts_the_large_parts_and_one_layer_reads_in_full(call_with_respondents):
    _, raw = mint_token(make_user("author"), name="t")
    many = {**FMS, "note": "kept", "areas": [{**a, "tip": "x" * 500} for a in FMS["areas"][:2]]}
    layers = [many, _counts_layer(call_with_respondents)]
    _ok(call_tool(raw, "map_view_set", {"slug": "big-map", "title": "Big", "country": "som", "layers": layers}))
    whole = _ok(call_tool(raw, "map_view_get", {"slug": "big-map"}))
    short = _ok(call_tool(raw, "map_view_get", {"slug": "big-map", "summary": True}))
    fms = short["layers"][0]
    assert fms["id"] == "fms" and fms["note"] == "kept"
    assert fms["areas"]["omitted"] == "list" and fms["areas"]["items"] == 2 and fms["areas"]["chars"] > 1000
    assert short["layers"][1]["withheld"] is True
    one = _ok(call_tool(raw, "map_view_get", {"slug": "big-map", "layer": "fms"}))
    assert one["layers"] == [whole["layers"][0]]
    missing = call_tool(raw, "map_view_get", {"slug": "big-map", "layer": "nope"})["result"]["structuredContent"]
    assert missing["error"]["code"] == "NOT_FOUND" and "fms" in missing["error"]["message"]
