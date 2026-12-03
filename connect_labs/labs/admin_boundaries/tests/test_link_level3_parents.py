"""Level-3 rows must link to the level-2 row the picker shows, or a loaded layer
is invisible when someone drills down (the picker narrows by parent link)."""

from __future__ import annotations

from io import StringIO

import pytest
from django.contrib.gis.geos import MultiPolygon, Polygon
from django.core.management import call_command

from connect_labs.labs.admin_boundaries.management.commands.link_level3_parents import parent_source
from connect_labs.labs.admin_boundaries.models import AdminBoundary

pytestmark = pytest.mark.django_db

_n = iter(range(1, 10_000))


def _sq(x, y, s):
    return MultiPolygon(Polygon(((x, y), (x + s, y), (x + s, y + s), (x, y + s), (x, y))))


def _b(level, name, x, y, s, source, parent=""):
    return AdminBoundary.objects.create(
        iso_code="KEN",
        admin_level=level,
        name=name,
        boundary_id=f"k{next(_n)}",
        geometry=_sq(x, y, s),
        source=source,
        parent_boundary_id=parent,
    )


def test_parent_source_follows_the_picker_preference():
    assert parent_source({"geoboundaries", "geopode"}) == "geopode"
    assert parent_source({"geoboundaries"}) == "geoboundaries"
    assert parent_source({"hdx"}) == "hdx"
    assert parent_source(set()) is None


def test_links_to_the_preferred_provider_and_fills_parent_names():
    county = _b(1, "Nairobi", 0, 0, 2, "geoboundaries")
    shown = _b(2, "Westlands", 0, 0, 1, "geopode", parent=county.boundary_id)
    _b(2, "Westlands (gb twin)", 0, 0, 1, "geoboundaries")
    ward = _b(3, "Parklands", 0.1, 0.1, 0.3, "geoboundaries")
    # A ward drawn slightly across the district line still gets the district it mostly sits in.
    straddler = _b(3, "Kitisuru", 0.8, 0.1, 0.3, "geoboundaries")

    out = StringIO()
    call_command("link_level3_parents", iso="KEN", stdout=out)

    ward.refresh_from_db()
    straddler.refresh_from_db()
    assert ward.parent_boundary_id == shown.boundary_id
    assert ward.extra["parent_names"] == {"level1": "Nairobi", "level2": "Westlands"}
    assert straddler.parent_boundary_id == shown.boundary_id
    assert "linked 2 level-3 rows to geopode level 2" in out.getvalue()


def test_dry_run_writes_nothing_and_existing_links_are_kept():
    _b(2, "Westlands", 0, 0, 1, "geoboundaries")
    ward = _b(3, "Parklands", 0.1, 0.1, 0.3, "geoboundaries", parent="kept")
    fresh = _b(3, "Karura", 0.5, 0.5, 0.2, "geoboundaries")

    call_command("link_level3_parents", iso="KEN", dry_run=True, stdout=StringIO())
    fresh.refresh_from_db()
    assert fresh.parent_boundary_id == ""

    call_command("link_level3_parents", iso="KEN", stdout=StringIO())
    ward.refresh_from_db()
    fresh.refresh_from_db()
    assert ward.parent_boundary_id == "kept"
    assert fresh.parent_boundary_id != ""


def test_a_null_geoboundaries_name_is_stored_as_unnamed_not_null():
    # DZA ADM3 (31) and BDI ADM3 (1) publish shapeName: null; one used to abort the whole level.
    from connect_labs.labs.admin_boundaries.services import UNNAMED_AREA, GeoBoundariesLoader

    feature = {
        "type": "Feature",
        "properties": {"shapeName": None, "shapeNameLocal": None, "shapeID": "DZA-x1"},
        "geometry": {"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]]},
    }
    row = GeoBoundariesLoader()._feature_to_boundary(feature, "DZA", 3, "https://example.test/dza.geojson")
    assert row.name == UNNAMED_AREA
    assert row.name_local == ""
    assert row.boundary_id == "DZA-x1"


def test_a_country_with_no_level_2_links_level_3_to_level_1():
    region = _b(1, "Punjab", 0, 0, 2, "geoboundaries")
    tehsil = _b(3, "Lahore City", 0.2, 0.2, 0.3, "geoboundaries")
    out = StringIO()
    call_command("link_level3_parents", iso="KEN", stdout=out)
    tehsil.refresh_from_db()
    assert tehsil.parent_boundary_id == region.boundary_id
    assert tehsil.extra["parent_names"] == {"level1": "Punjab"}
    assert "to geoboundaries level 1" in out.getvalue()
