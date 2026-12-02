"""Overture's maritime outlines are never offered or resolved (dimagi-internal/connect-labs#3345).

Overture keeps a land and a maritime outline for every coastal division under the
same name and region: 24 of Somalia's 113 counties in release 2026-10-21.0. A
listing that kept both showed each coastal district twice, and a geometry read
by (name, subtype, region) could return the one at sea.

These capture the SQL each function sends, because the filter is the whole fix.
"""

from __future__ import annotations

import duckdb
import pytest
from django.core.cache import cache

from connect_labs.microplans.core import boundaries


class _Capture:
    def __init__(self):
        self.sql = []

    def execute(self, sql, params=None):
        self.sql.append(" ".join(sql.split()))
        return self

    def df(self):
        return duckdb.sql(
            "SELECT 'x' AS name, 'county' AS subtype, 'SO-BY' AS region, 1.0 AS area_km2, NULL AS geom"
        ).df()

    def fetchall(self):
        return [('{"type":"Point","coordinates":[0,0]}',)]


@pytest.fixture
def captured(monkeypatch):
    cache.clear()
    con = _Capture()
    monkeypatch.setattr(boundaries, "_division_area", lambda: "unused")
    monkeypatch.setattr(boundaries.overture, "active_release", lambda: "test")
    monkeypatch.setattr(boundaries.overture, "connect", lambda: con)
    yield con
    cache.clear()


def test_listing_leaves_out_maritime_outlines(captured):
    boundaries.list_admin_areas("SO", subtype="county")
    assert boundaries.LAND_ONLY in captured.sql[0]


def test_the_map_layer_leaves_out_maritime_outlines(captured):
    boundaries.list_admin_areas_in_bbox("SO", "POLYGON((40 0,52 0,52 12,40 12,40 0))", subtypes=["county"])
    assert boundaries.LAND_ONLY in captured.sql[0]


@pytest.mark.parametrize("subtype", ["county", "country"])
def test_a_geometry_read_prefers_the_land_outline(captured, subtype):
    boundaries.get_admin_area_geojson("SO", "Berbera", subtype, region=None)
    assert "ORDER BY coalesce(class, 'land') = 'maritime'" in captured.sql[0]


def test_answers_cached_before_the_change_are_not_reused(monkeypatch):
    monkeypatch.setattr(boundaries.overture, "active_release", lambda: "test")
    before = boundaries._key("list", "SO", "county")
    monkeypatch.setattr(boundaries, "KEY_VERSION", "1")
    assert boundaries._key("list", "SO", "county") != before
