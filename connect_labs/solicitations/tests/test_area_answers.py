"""A call's area answers: need shown to the organisations asked, and every answer on one page.

These pin (solicitations/targeting.py, geography_views.AreaAnswersView):
  * a targeting link can ask for a call: what is saved is that call's answer, and stays simulated when the link is;
  * the page an organisation fills in shows the call's need map, ranked, and each place's rank beside its grade;
  * the combined page orders places by need, one column per organisation, and counts who could work there now;
  * the preview of the entry page opens signed in and saves nothing;
  * only the call's managers and Dimagi staff read the combined page; a private or internal map is never shown.
"""

from __future__ import annotations

import json

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse

from connect_labs.map_views import layers, service
from connect_labs.mcp.testing import call_tool, mint_token
from connect_labs.solicitations import access, geography, targeting
from connect_labs.solicitations.tests.factories import grant, make_call, make_org, make_user

pytestmark = pytest.mark.django_db


def _square(x, y, d=0.2):
    return {"type": "Polygon", "coordinates": [[[x, y], [x + d, y], [x + d, y + d], [x, y + d], [x, y]]]}


SHAPES = {"d-high": _square(43, 2), "d-mid": _square(44, 2), "d-low": _square(45, 2)}


def area(name, bid, **extra):
    return {"name": name, "level": 2, "source": "hdx", "country": "SOM", "ref": {"boundary_id": bid}, **extra}


@pytest.fixture(autouse=True)
def boundaries(monkeypatch):
    monkeypatch.setattr(
        "connect_labs.solicitations.service_areas._resolve_geometry",
        lambda desc: SHAPES.get((desc.get("ref") or {}).get("boundary_id")),
    )


NEED = {
    "id": "need",
    "kind": "areas",
    "title": "Child malnutrition",
    "provenance": "real",
    "source": "A public survey, 2026",
    "style": "choropleth",
    "scale": {"label": "Cases per under-five", "format": "percent"},
    "ranked": True,
    "columns": [{"key": "severe", "label": "Severe cases", "format": "integer"}],
    "reasons": ["The newest public figure for every district."],
    "areas": [
        area("Lowtown", "d-low", value=0.2, facts={"severe": 100}),
        area("Hightown", "d-high", value=0.9, facts={"severe": 5000}),
        area("Midtown", "d-mid", value=0.5),
    ],
}


@pytest.fixture
def world():
    owner_org, a, b = make_org("funder"), make_org("aa", name="Org A"), make_org("bb", name="Org B")
    manager, outsider = make_user("manager"), make_user("outsider")
    grant(manager, owner_org)
    for org in (a, b):
        grant(manager, org)
    service.save(manager, "need-map", title="Need", country="SOM", layers=[NEED])
    call = make_call(owner_org, need_map="need-map:need")
    return {"call": call, "a": a, "b": b, "manager": manager, "outsider": outsider}


def _answer(world, org, *pairs, **kw):
    areas = [area(name, bid, grade=grade) for name, bid, grade in pairs]
    return targeting.submit(
        access.caller_for(world["manager"]),
        org,
        programme="chc",
        source="followup_form",
        areas=areas,
        solicitation=world["call"],
        synthetic=True,
        **kw,
    )


# -- the ranked need layer --------------------------------------------------------


def test_a_ranked_layer_lists_places_highest_first_with_its_other_figures():
    [need] = layers.clean_layers([NEED])
    ranked = layers.ranking(need)
    assert [(r["rank"], r["name"], r["value"]) for r in ranked["rows"]] == [
        (1, "Hightown", "90%"),
        (2, "Midtown", "50%"),
        (3, "Lowtown", "20%"),
    ]
    assert ranked["rows"][0]["facts"] == ["5,000"]


def test_a_fact_must_belong_to_a_column():
    with pytest.raises(ValidationError, match="facts"):
        layers.clean_layers([{**NEED, "areas": [area("Hightown", "d-high", value=1, facts={"other": 1})]}])


def test_the_map_page_writes_the_ranked_list_and_the_reasons(client, world):
    client.force_login(world["manager"])
    body = client.get(reverse("map_views:view", args=["need-map"])).content.decode()
    assert 'data-testid="mv-ranking"' in body and "The newest public figure" in body
    assert body.index("Hightown", body.index("mv-ranking")) < body.index("Lowtown", body.index("mv-ranking"))


def test_a_private_or_internal_map_is_never_a_calls_need_map(world):
    caller = access.caller_for(world["manager"])
    service.save(world["manager"], "mine", title="Mine", country="SOM", visibility="private", layers=[NEED])
    service.save(world["manager"], "inside", title="In", country="SOM", layers=[{**NEED, "internal": True}])
    for ref in ("mine:need", "inside:need", "need-map:nope", "need-map"):
        with pytest.raises(ValidationError):
            targeting.set_need_map(caller, world["call"], ref)
    with pytest.raises(PermissionDenied):
        targeting.set_need_map(access.caller_for(world["outsider"]), world["call"], "need-map:need")
    targeting.set_need_map(caller, world["call"], "")
    world["call"].refresh_from_db()
    assert world["call"].need_map == ""


# -- the page an organisation fills in ----------------------------------------------


def test_a_link_for_a_call_shows_need_and_saves_that_calls_simulated_answer(client, world):
    link, raw = geography.issue_link(
        access.caller_for(world["manager"]),
        org=world["a"],
        user=world["manager"],
        targeting_mode=True,
        programme="chc",
        answers=world["call"],
        synthetic=True,
    )
    url = reverse("solicitations:geography_link", kwargs={"token": raw})
    page = client.get(url)
    body = page.content.decode()
    assert 'data-testid="tg-need-map"' in body and world["call"].title in body
    assert page.context["tg_config"]["need"]
    assert page.context["picker"]["layers"][0]["id"] == "need"

    graded = json.dumps([area("Hightown", "d-high", grade="confident")])
    assert client.post(url, {"programme": "chc", "graded": graded}).status_code == 200
    [sub] = targeting.for_call(world["call"])
    assert sub.synthetic and sub.org == world["a"] and sub.link == link
    assert targeting.current(world["a"], "chc") is None  # the real chain is untouched


def test_only_a_targeting_link_answers_a_call(world):
    with pytest.raises(ValidationError, match="targeting"):
        geography.issue_link(
            access.caller_for(world["manager"]), org=world["a"], user=world["manager"], answers=world["call"]
        )


def test_the_entry_page_opens_signed_in_as_a_preview_and_saves_nothing(client, world):
    _answer(world, world["a"], ("Hightown", "d-high", "working"))
    client.force_login(world["manager"])
    url = reverse("solicitations:area_answer_form", args=[world["call"].public_id])
    page = client.get(url, {"org": "aa"})
    body = page.content.decode()
    assert page.status_code == 200 and 'data-testid="tg-preview"' in body and 'id="tg-save"' not in body
    assert list(page.context["tg_config"]["previous"].values())[0]["grade"] == "working"
    assert client.post(url).status_code == 405
    assert client.get(url).status_code == 200  # empty, for an organisation not yet asked


# -- every answer on one page ---------------------------------------------------------


def test_answers_are_listed_by_need_with_who_could_work_there(client, world):
    _answer(world, world["a"], ("Lowtown", "d-low", "working"), ("Hightown", "d-high", "confident"))
    _answer(world, world["b"], ("Hightown", "d-high", "working"), ("Midtown", "d-mid", "unsafe"))
    client.force_login(world["manager"])
    page = client.get(reverse("solicitations:area_answers", args=[world["call"].public_id]))
    assert page.status_code == 200 and 'data-testid="aa-simulated"' in page.content.decode()
    table = page.context["table"]
    assert [(r["name"], r["ready"]) for r in table["rows"]] == [("Hightown", 2), ("Midtown", 0), ("Lowtown", 1)]
    assert [bool(c) for c in table["rows"][1]["cells"]] == [False, True]
    assert table["ready_places"] == 2


def test_a_place_without_its_own_figure_takes_that_of_the_area_it_lies_in():
    city = {"key": "hdx-SOM.012", "rank": 9}
    by_key = {"hdx-SOM.012": city}
    assert targeting.need_for(by_key, "hdx-SOM.012.010") is city
    assert targeting.need_for(by_key, "hdx-SOM.013.001") is None


def test_a_later_answer_to_the_call_replaces_the_earlier_one(world):
    _answer(world, world["a"], ("Hightown", "d-high", "unsafe"))
    newest = _answer(world, world["a"], ("Hightown", "d-high", "confident"))
    assert [s.pk for s in targeting.for_call(world["call"])] == [newest.pk]


def test_real_answers_are_shown_unless_simulated_ones_are_asked_for(client, world):
    _answer(world, world["a"], ("Hightown", "d-high", "working"))
    targeting.submit(
        access.caller_for(world["manager"]),
        world["b"],
        programme="chc",
        source="followup_form",
        areas=[area("Lowtown", "d-low", grade="working")],
        solicitation=world["call"],
    )
    client.force_login(world["manager"])
    url = reverse("solicitations:area_answers", args=[world["call"].public_id])
    assert [o.slug for o in client.get(url).context["table"]["orgs"]] == ["bb"]
    assert [o.slug for o in client.get(url, {"synthetic": "1"}).context["table"]["orgs"]] == ["aa"]


def test_an_outsider_reads_neither_page(client, world):
    client.force_login(world["outsider"])
    for name in ("area_answers", "area_answer_form"):
        assert client.get(reverse(f"solicitations:{name}", args=[world["call"].public_id])).status_code in (403, 404)


def test_the_targeting_map_opens_for_a_call(client, world):
    client.force_login(world["manager"])
    page = client.get(reverse("solicitations:targeting_map"), {"solicitation": world["call"].public_id})
    assert page.status_code == 200


def test_the_tools_set_the_need_map_and_read_the_answers(world):
    _answer(world, world["a"], ("Hightown", "d-high", "working"))
    _, raw = mint_token(world["manager"], name="t")
    sid = world["call"].public_id
    out = call_tool(raw, "targeting_call_need_map_set", {"solicitation_id": sid, "need_map": "need-map:need"})
    assert out["result"]["isError"] is False, out
    out = call_tool(raw, "targeting_call_answers", {"solicitation_id": sid, "synthetic": True})
    got = out["result"]["structuredContent"]
    assert got["organisations"] == ["Org A"]
    assert got["places"][0] | {"need": None} == {
        "name": "Hightown",
        "parent_name": got["places"][0]["parent_name"],
        "need_rank": 1,
        "need": None,
        "grades": ["working"],
        "could_work_now": 1,
    }


def test_the_shade_switch_is_a_served_script_and_columns_do_not_repeat_simulated(client, world):
    """base.html puts page scripts in the head, so an inline one ran before the switch existed: it is deferred."""
    world["a"].name = "Org A (simulated)"
    world["a"].save(update_fields=["name"])
    _answer(world, world["a"], ("Hightown", "d-high", "confident"))
    client.force_login(world["manager"])
    page = client.get(reverse("solicitations:area_answers", args=[world["call"].public_id]))
    body = page.content.decode()
    assert "labs/area_answers" in body
    assert page.context["table"]["orgs"][0].column_name == "Org A"


def test_the_entry_page_opens_at_the_level_need_is_given_for(client, world):
    client.force_login(world["manager"])
    page = client.get(reverse("solicitations:area_answer_form", args=[world["call"].public_id]))
    assert page.context["picker"]["level"] == 2


def test_the_entry_page_opens_on_the_country_need_is_given_for(client, world):
    client.force_login(world["manager"])
    page = client.get(reverse("solicitations:area_answer_form", args=[world["call"].public_id]))
    assert page.context["picker"]["start_countries"] == ["SOM"]
    assert page.context["tg_config"]["places_only"] is True
    assert "Where you could work</h1>" in page.content.decode()
