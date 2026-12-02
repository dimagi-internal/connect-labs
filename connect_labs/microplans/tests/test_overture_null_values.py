"""An Overture division with no region (or no area) must come back as None, never NaN.

DuckDB hands a NULL VARCHAR to pandas as NaN, and NaN is truthy, so
`r.get("region") or ""` kept it, and the JSON an area search or the map layer
returned carried a bare `NaN` that no JSON parser accepts. Seen live on Somalia,
2026-12-01: Berbera and Sheikh (Somaliland) have no Overture region, so
`solicitation_area_search(country="SOM", q="a", level=2)` failed outright.

The frames below are made by DuckDB itself, so they carry the dtypes the real
query returns.
"""

from __future__ import annotations

import json

import duckdb
import pytest
from django.core.cache import cache

from connect_labs.microplans.core import boundaries
from connect_labs.microplans.core.admin_boundaries import OvertureBoundarySource

ROWS_SQL = """
SELECT * FROM (VALUES
    ('Baidoa', 'county', 'SO-BY', 12910.9, '{"type":"Point","coordinates":[43.6,3.1]}'),
    ('Berbera', 'county', NULL, NULL, '{"type":"Point","coordinates":[45.0,10.4]}')
) t(name, subtype, region, area_km2, geom)
"""


class _FakeConnection:
    def __init__(self, columns):
        self.columns = columns

    def execute(self, sql, params=None):
        return duckdb.sql(f"SELECT {', '.join(self.columns)} FROM ({ROWS_SQL})")


@pytest.fixture
def overture_rows(monkeypatch):
    cache.clear()
    monkeypatch.setattr(boundaries, "_division_area", lambda: "unused")
    monkeypatch.setattr(boundaries.overture, "active_release", lambda: "test")

    def use(columns):
        monkeypatch.setattr(boundaries.overture, "connect", lambda: _FakeConnection(columns))

    yield use
    cache.clear()


def test_listed_areas_carry_none_not_nan(overture_rows):
    overture_rows(["name", "subtype", "region", "area_km2"])
    rows = boundaries.list_admin_areas("SO", subtype="county")
    berbera = next(r for r in rows if r["name"] == "Berbera")
    assert berbera["region"] is None and berbera["area_km2"] is None
    json.dumps(rows, allow_nan=False)


def test_bbox_areas_carry_none_not_nan(overture_rows):
    overture_rows(
        [
            "name",
            "subtype",
            "region",
            "area_km2",
            "geom",
            "40.0 AS xmin",
            "0.0 AS ymin",
            "52.0 AS xmax",
            "12.0 AS ymax",
        ]
    )
    rows = boundaries.list_admin_areas_in_bbox("SO", "POLYGON((40 0,52 0,52 12,40 12,40 0))", subtypes=["county"])
    json.dumps(rows, allow_nan=False)


def test_area_with_no_region_serialises_for_the_picker(overture_rows):
    overture_rows(["name", "subtype", "region", "area_km2"])
    areas = OvertureBoundarySource().list_areas("SOM", 2, name_contains="er")
    berbera = next(a for a in areas if a.name == "Berbera")
    assert berbera.region == "" and berbera.ref["region"] == ""
    json.dumps([a.to_json() for a in areas], allow_nan=False)


def test_rows_cached_before_the_fix_are_cleaned_on_read(overture_rows):
    """A listing cached with NaN (before the fix) must not be served as-is for 30 days."""
    overture_rows(["name", "subtype", "region", "area_km2"])
    key = boundaries._key("list", "SO", "county", None, None, 500)
    cache.set(key, [{"name": "Berbera", "subtype": "county", "region": float("nan"), "area_km2": float("nan")}])
    rows = boundaries.list_admin_areas("SO", subtype="county")
    assert rows[0]["region"] is None
    json.dumps(rows, allow_nan=False)
