"""A country's places by name, as the picker's search box, checklist and pasted list ask for them.

Every shape here is an invented square. The reading of names is tested without a database in
test_place_names.py; these pin what is read from the boundary sources and what the endpoints answer.
"""

from __future__ import annotations

import json

import pytest
from canopy_sdk.testing.built_once import built_once
from django.contrib.gis.geos import GEOSGeometry, MultiPolygon
from django.core.cache import cache
from django.urls import reverse

from connect_labs.microplans.core import boundaries, overture, place_index
from connect_labs.microplans.core.admin_boundaries import LabsAdminBoundarySource

pytestmark = pytest.mark.django_db


def square(x0, y0, size):
    x1, y1 = x0 + size, y0 + size
    return {"type": "Polygon", "coordinates": [[[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]]}


def boundary(name, level, geojson, key, *, parent="", source="hdx", country="NGA", inside=None):
    from connect_labs.labs.admin_boundaries.models import AdminBoundary

    return AdminBoundary.objects.create(
        iso_code=country,
        admin_level=level,
        name=name,
        boundary_id=key,
        geometry=MultiPolygon(GEOSGeometry(json.dumps(geojson), srid=4326), srid=4326),
        source=source,
        parent_boundary_id=parent,
        extra={"parent_names": inside} if inside else {},
    )


class Resolver:
    """Labs' curated areas for Nigeria, Overture's for everywhere else."""

    def levels_for(self, country):
        return [1, 2]

    def source_for(self, country, level):
        return LabsAdminBoundarySource() if country == "NGA" else object()


@pytest.fixture(autouse=True)
def sources(monkeypatch):
    monkeypatch.setattr(place_index, "get_resolver", lambda: Resolver())
    monkeypatch.setattr(overture, "active_release", lambda: "test")
    cache.clear()
    place_index._MEMORY.clear()
    yield
    place_index._MEMORY.clear()


@built_once
def nigeria():
    boundary("Borno", 1, square(0, 0, 10), "ng-bo")
    boundary("Kano", 1, square(20, 0, 10), "ng-kn")
    boundary("Maiduguri", 2, square(1, 1, 1), "bo-mai")
    boundary("Jere", 2, square(3, 1, 1), "bo-jere", parent="ng-bo")
    boundary("Gwale", 2, square(21, 1, 1), "kn-gwale")


def test_districts_are_listed_in_their_region_even_when_the_source_does_not_say_which(nigeria):
    tree = place_index.place_tree("NGA")
    assert tree["country"]["key"] == "country:NGA"
    assert {r["name"]: [c["name"] for c in r["children"]] for r in tree["regions"]} == {
        "Borno": ["Jere", "Maiduguri"],
        "Kano": ["Gwale"],
    }
    assert tree["loose"] == []


def test_the_search_finds_every_level_and_other_names(nigeria):
    found = place_index.search_places("gwale", "NGA")
    assert [(p["name"], p["path"]) for p in found] == [("Gwale", "Nigeria › Kano")]
    assert place_index.search_places("MMC", "NGA")[0]["key"] == "bo-mai"
    # Known by another name even before a country is chosen.
    assert place_index.search_places("MMC")[0]["key"] == "bo-mai"
    assert place_index.search_places("niger")[0]["level"] == 0


def test_a_place_outside_the_country_in_view_is_still_found(nigeria, monkeypatch):
    monkeypatch.setattr(boundaries, "list_admin_areas", lambda *a, **kw: [])
    monkeypatch.setattr(boundaries, "country_layer", lambda *a, **kw: [])
    assert [p["key"] for p in place_index.search_places("gwale", "UGA")] == ["kn-gwale"]


def test_overtures_areas_carry_the_key_the_map_gives_them(monkeypatch):
    rows = {
        "region": [{"name": "Western Region", "region": "UG-W", "geometry": square(0, 0, 10)}],
        "county": [{"name": "Mbarara", "region": "UG-W", "geometry": square(1, 1, 1)}],
    }
    monkeypatch.setattr(boundaries, "list_admin_areas", lambda iso2, subtype, limit: rows[subtype])
    monkeypatch.setattr(boundaries, "country_layer", lambda iso2, subtypes, tolerance: rows[subtypes[0]])
    tree = place_index.place_tree("UGA")
    (region,) = tree["regions"]
    assert region["key"] == "region:UG-W:Western Region"
    assert [c["key"] for c in region["children"]] == ["county:UG-W:Mbarara"]
    assert region["children"][0]["ref"]["boundary_id"] == "county:UG-W:Mbarara"


def test_a_source_that_fails_is_asked_again(monkeypatch):
    calls = []

    def fails(*a, **kw):
        calls.append(1)
        raise OSError("down")

    monkeypatch.setattr(boundaries, "list_admin_areas", fails)
    assert place_index.place_tree("UGA")["regions"] == []
    first = len(calls)
    place_index.place_tree("UGA")
    assert len(calls) == 2 * first


def test_a_country_is_prepared_once_and_then_opens_without_reading_its_sources(nigeria, monkeypatch):
    assert place_index.prepare("NGA") == "built"
    assert place_index._MEMORY == {}  # a job over many countries holds none of them

    def unread(*a, **kw):
        raise AssertionError("read again")

    monkeypatch.setattr(place_index, "_load", unread)
    assert place_index.prepare("NGA") == "ready"
    assert [r["name"] for r in place_index.place_tree("NGA")["regions"]] == ["Borno", "Kano"]


def test_a_prepared_country_is_built_again_once_it_is_a_week_old(nigeria):
    place_index.prepare("NGA")
    assert place_index.prepare("NGA") == "ready"
    move_jere_to_kano()
    assert place_index.prepare("NGA") == "built"
    assert (districts("Borno"), districts("Kano")) == (["Maiduguri"], ["Gwale", "Jere"])


def test_a_list_the_cache_did_not_take_is_not_called_built(nigeria, monkeypatch):
    monkeypatch.setattr(cache, "set", lambda *a, **kw: None)  # as django-redis does when Redis is down
    assert place_index.prepare("NGA") == "failed"
    assert len(place_index.place_tree("NGA")["regions"]) == 2  # whoever asks is still answered


def move_jere_to_kano():
    """In place, as `link_level3_parents --relink` does: the same rows, so the same signature."""
    from connect_labs.labs.admin_boundaries.models import AdminBoundary

    AdminBoundary.objects.filter(boundary_id="bo-jere").update(parent_boundary_id="ng-kn")
    cache.delete(place_index._recent(place_index._signature("NGA")))  # and a week has passed


def districts(region):
    (found,) = (r for r in place_index.place_tree("NGA")["regions"] if r["name"] == region)
    return [c["name"] for c in found["children"]]


def test_an_old_list_left_by_a_lost_write_is_not_called_built(nigeria, monkeypatch):
    assert place_index.prepare("NGA") == "built"
    move_jere_to_kano()
    with monkeypatch.context() as down:
        down.setattr(cache, "set", lambda *a, **kw: None)
        assert place_index.prepare("NGA") == "failed"
    assert districts("Kano") == ["Gwale"]  # the old list still answers
    assert place_index.prepare("NGA") == "built"  # and the next night tries again


def test_a_rebuilt_list_reaches_a_process_that_holds_the_old_one(nigeria, monkeypatch):
    place_index.prepare("NGA")
    assert districts("Kano") == ["Gwale"]
    move_jere_to_kano()
    place_index.prepare("NGA")
    assert districts("Kano") == ["Gwale"]  # held in this process
    monkeypatch.setattr(place_index, "_MEMORY_SECONDS", 0)
    assert districts("Kano") == ["Gwale", "Jere"]


def test_an_index_built_while_a_level_fails_says_it_is_incomplete(nigeria, monkeypatch):
    real = place_index._labs_rows

    def regions_down(source, iso3, level, replaced):
        if level == 1:
            raise OSError("down")
        return real(source, iso3, level, replaced)

    monkeypatch.setattr(place_index, "_labs_rows", regions_down)
    index = place_index.country_index("NGA")
    assert index.complete is False and not any(p.level == 1 for p in index.places.values())
    assert place_index._MEMORY == {}  # not held, so the next ask reads again
    monkeypatch.setattr(place_index, "_labs_rows", real)
    assert place_index.country_index("NGA").complete is True


def test_preparing_keeps_nothing_from_a_source_that_fails(monkeypatch):
    def fails(*a, **kw):
        raise OSError("down")

    monkeypatch.setattr(boundaries, "list_admin_areas", fails)
    assert place_index.prepare("UGA") == "failed"
    assert place_index.prepare("nowhere") == "failed"


# -- the endpoints -----------------------------------------------------------------------


def test_the_endpoints_want_a_login(client):
    assert client.get(reverse("microplans:boundary_places"), {"q": "kano"}).status_code == 302
    assert client.get(reverse("microplans:boundary_tree"), {"iso": "NGA"}).status_code == 302
    assert client.post(reverse("microplans:boundary_match"), {}, content_type="application/json").status_code == 302


def test_the_endpoints_answer_the_picker(client, nigeria, django_user_model):
    client.force_login(django_user_model.objects.create_user(username="picker", email="picker@example.org"))
    found = client.get(reverse("microplans:boundary_places"), {"q": "jere", "iso": "NGA"}).json()
    assert [p["key"] for p in found["places"]] == ["bo-jere"]
    tree = client.get(reverse("microplans:boundary_tree"), {"iso": "NGA"}).json()
    assert [r["name"] for r in tree["regions"]] == ["Borno", "Kano"]
    assert client.get(reverse("microplans:boundary_tree"), {"iso": "nowhere"}).status_code == 400

    def match(body):
        return client.post(reverse("microplans:boundary_match"), json.dumps(body), content_type="application/json")

    read = match({"text": "Nigeria - Borno - MMC, Jere - Hard\nselected LGAs", "iso": ""}).json()
    assert [(i["text"], i["status"], i["ticked"]) for i in read["items"]] == [
        ("Nigeria", "match", False),
        ("Borno", "match", False),
        ("MMC", "match", True),
        ("Jere", "match", True),
        ("selected LGAs", "none", False),
    ]
    for also, status in ((["NGA", "nowhere", None], "match"), ([], "none"), ("NGA", "none")):
        assert [i["status"] for i in match({"text": "Jere", "iso": "", "also": also}).json()["items"]] == [status]
    assert match({"text": " "}).status_code == 400
    assert match({"text": 3}).status_code == 400
    assert match([]).status_code == 400


# -- a country two providers describe ------------------------------------------------------


@built_once
def two_providers():
    """GeoPoDe and geoBoundaries over one country: other spellings, and only one says what a place is inside."""
    boundary("Borno", 1, square(0, 0, 10), "gp-bo", source="geopode", inside=["Nigeria"])
    boundary("Bas Kano", 1, square(20, 0, 10), "gp-kn", source="geopode", inside=["Nigeria"])
    boundary("Borno", 1, square(0.1, 0, 10), "gb-bo", source="geoboundaries")
    boundary("Lower Kano", 1, square(20, 0.1, 10), "gb-kn", source="geoboundaries")
    boundary("Yobe", 1, square(40, 0, 10), "gb-yo", source="geoboundaries")
    boundary("Jere", 2, square(3, 1, 1), "gp-jere", source="geopode", parent="gp-bo", inside=["Borno", "Nigeria"])
    boundary("Jere", 2, square(3, 1.02, 1), "gb-jere", source="geoboundaries", parent="gb-bo")
    boundary("Gwale", 2, square(21, 1, 1), "gb-gwale", source="geoboundaries", parent="gb-kn")


def test_a_place_two_providers_have_is_listed_once(two_providers):
    tree = place_index.place_tree("NGA")
    assert {r["key"]: [c["key"] for c in r["children"]] for r in tree["regions"]} == {
        "gp-bo": ["gp-jere"],
        "gp-kn": ["gb-gwale"],  # a district only the other provider has is in the region that was kept
        "gb-yo": [],
    }


def test_the_other_providers_name_for_a_place_finds_it(two_providers):
    assert [p["key"] for p in place_index.search_places("lower kano", "NGA")] == ["gp-kn"]


def test_a_pasted_place_two_providers_have_is_not_a_question(two_providers):
    items = place_index.match_list("Borno, Yobe", "NGA")["items"]
    assert [(i["status"], i["ticked"], [p["key"] for p in i["places"]]) for i in items] == [
        ("match", True, ["gp-bo"]),
        ("match", True, ["gb-yo"]),
    ]


def test_a_search_with_no_country_finds_a_place_once_too(two_providers):
    assert [(p["key"], p["path"]) for p in place_index.search_places("jere")] == [("gp-jere", "Nigeria › Borno")]
    assert [(p["key"], p["path"]) for p in place_index.search_places("borno")] == [("gp-bo", "Nigeria")]


def test_the_map_draws_the_places_the_lists_have(two_providers):
    from django.contrib.gis.geos import Polygon

    tree = place_index.place_tree("NGA")
    listed = {1: {r["key"] for r in tree["regions"]}, 2: {c["key"] for r in tree["regions"] for c in r["children"]}}
    box = Polygon.from_bbox((-1, -1, 60, 20))
    box.srid = 4326
    for level, keys in listed.items():
        drawn = LabsAdminBoundarySource().list_in_bbox(box, iso="NGA", levels=[level])
        assert {f.boundary_id for f in drawn} == keys
