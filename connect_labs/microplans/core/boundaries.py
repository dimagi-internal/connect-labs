"""Admin boundaries from Overture Maps' global `divisions` theme.

The existing `labs.admin_boundaries` app is a curated ~14-country library
(geoBoundaries/OSM/GRID3 per-country configs). Overture's divisions theme is
global and queryable through the same DuckDB path, over labs' own snapshot
(overture.py), that we use for buildings, so the rooftop area-picker can offer "pick an admin area" for any
country with no new infrastructure.

Subtype hierarchy (Overture): country → region (state/province) → county
(district/LGA) → locality (ward/settlement). The picker walks down from a
country; the chosen area's polygon becomes the sampling frame's boundary.

Quality varies by country (Overture fuses OSM + open boundary sets), so where
`labs.admin_boundaries` has a higher-quality local source we still prefer it;
Overture is the universal default/fallback.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math

from django.core.cache import cache

from connect_labs.microplans.core import overture

logger = logging.getLogger(__name__)


def _division_area() -> str:
    """The divisions glob in the active snapshot (a call, so a release switch
    reaches a long-running worker without a restart)."""
    return overture.theme_path("divisions", "division_area")


CACHE_TTL_SECONDS = 60 * 60 * 24 * 30  # 30 days — admin boundaries are stable.

# Overture subtypes that make sense as a sampling-area choice, coarse → fine.
PICKABLE_SUBTYPES = ("region", "county", "locality")

# Overture keeps a land and a maritime outline for every coastal division, under
# the same name and region (Somalia: 24 of its 113 counties). A picker listing
# both shows each coastal district twice, and a pick may resolve to the one at
# sea. Only land outlines are offered; `class` is null-safe for older releases.
LAND_ONLY = "coalesce(class, 'land') <> 'maritime'"


def _records(frame) -> list[dict]:
    """A DuckDB result frame as plain dicts, with every missing value as None.

    DuckDB hands a NULL to pandas as NaN, which is truthy (so `value or ""`
    keeps it) and is not JSON: a search or map response carrying one fails to
    parse. Somalia's Berbera and Sheikh have no Overture region, for example.
    """
    return _without_nan(frame.to_dict("records"))


def _without_nan(rows: list[dict]) -> list[dict]:
    """Rows with every float NaN replaced by None (also applied to cached rows,
    which may have been stored before `_records` existed)."""
    return [{k: (None if isinstance(v, float) and math.isnan(v) else v) for k, v in row.items()} for row in rows]


# Bumped when what a listing returns changes, so a cached answer from before is not
# served for the rest of its 30 days (2: maritime outlines left out).
KEY_VERSION = "2"


def _key(prefix: str, *parts) -> str:
    h = hashlib.sha256("|".join([overture.active_release(), KEY_VERSION, *map(str, parts)]).encode()).hexdigest()[:24]
    return f"rooftop:boundaries:{prefix}:{h}"


def list_admin_areas(
    country_iso2: str,
    subtype: str | None = None,
    region: str | None = None,
    name_contains: str | None = None,
    limit: int = 500,
) -> list[dict]:
    """List admin areas for a country (no geometry — for picker dropdowns).

    Returns dicts: {name, subtype, region, area_km2}. `region` filters to a
    state code (e.g. "NG-BO"); `subtype` filters the level; `name_contains`
    does a case-insensitive substring match.
    """
    key = _key("list", country_iso2, subtype, region, name_contains, limit)
    cached = cache.get(key)
    if cached is not None:
        return _without_nan(cached)

    # Parameterised binds for all user-influenced values (the parquet path is a
    # module constant; LIMIT is an int cast). Same `?`-bind pattern as footprints.
    where = ["country = ?", LAND_ONLY]
    params: list = [country_iso2]
    if subtype:
        where.append("subtype = ?")
        params.append(subtype)
    else:
        where.append("subtype IN (" + ",".join("?" for _ in PICKABLE_SUBTYPES) + ")")
        params.extend(PICKABLE_SUBTYPES)
    if region:
        where.append("region = ?")
        params.append(region)
    if name_contains:
        where.append("lower(names.primary) LIKE ?")
        params.append(f"%{name_contains.lower()}%")

    con = overture.connect()
    rows = con.execute(
        f"""
        SELECT names.primary AS name, subtype, region,
               round(ST_Area_Spheroid(geometry)/1e6, 1) AS area_km2
        FROM read_parquet('{_division_area()}', filename=false, hive_partitioning=true)
        WHERE {' AND '.join(where)} AND names.primary IS NOT NULL
        ORDER BY subtype, name
        LIMIT {int(limit)}
        """,
        params,
    ).df()
    result = _records(rows)
    cache.set(key, result, CACHE_TTL_SECONDS)
    logger.info("rooftop boundaries listed: %d areas (%s/%s)", len(result), country_iso2, subtype)
    return result


def get_admin_area_geojson(country_iso2: str, name: str, subtype: str, region: str | None = None) -> dict | None:
    """Return the GeoJSON geometry for one admin area (for use as a sampling boundary)."""
    key = _key("geom", country_iso2, name, subtype, region)
    cached = cache.get(key)
    if cached is not None:
        return cached

    # A whole country is found by its code alone: the name a map shows for it
    # ("Ivory Coast") need not be the one Overture stores ("Côte d'Ivoire").
    # Overture holds a land and a maritime outline per country; the land one is
    # the smaller, so it comes first.
    whole_country = subtype == "country"
    where = ["country = ?", "subtype = ?"]
    params: list = [country_iso2, subtype]
    if not whole_country:
        where.append("names.primary = ?")
        params.append(name)
    if region and not whole_country:
        where.append("region = ?")
        params.append(region)
    # Land before maritime for every subtype (a coastal district has both, under one name).
    order = "ORDER BY coalesce(class, 'land') = 'maritime'" + (", ST_Area(geometry)" if whole_country else "")

    con = overture.connect()
    rows = con.execute(
        f"""
        SELECT ST_AsGeoJSON(geometry) AS geojson
        FROM read_parquet('{_division_area()}', filename=false, hive_partitioning=true)
        WHERE {' AND '.join(where)}
        {order}
        LIMIT 1
        """,
        params,
    ).fetchall()
    geom = json.loads(rows[0][0]) if rows else None
    cache.set(key, geom, CACHE_TTL_SECONDS)
    return geom


#: A whole-country layer is fetched once per simplification bucket; full resolution
#: is floored at ~20 m so a country's finest layer stays a bounded cache entry.
MIN_LAYER_TOLERANCE = 0.0002
#: Enough for any country's counties (India: 787) and most localities (India: 5,360).
MAX_LAYER_ROWS = 20000


def country_layer(country_iso2: str, subtypes, simplify: float | None) -> list[dict]:
    """Every land division of ``subtypes`` in a country, with geometry and its bbox, largest first.

    One S3 read per (country, subtypes, tolerance), cached like the listings. The
    map layer used to scan the country's parquet for EVERY pan (a new bbox is a new
    cache key), 3-10 s for an Overture-backed country; the picker aborts a pending
    fetch on each move, so while someone panned nothing ever arrived and the last
    country's outlines stayed on screen (Jonathan, 2026-12-02: Yemen/Saudi viewports
    aborted after 2.8-10.5 s). Viewports are now cut from this list in memory.
    """
    subtypes = tuple(subtypes) if subtypes else PICKABLE_SUBTYPES
    tolerance = max(float(simplify or 0), MIN_LAYER_TOLERANCE)
    key = _key("layer", country_iso2, subtypes, tolerance)
    cached = cache.get(key)
    if cached is not None:
        return _without_nan(cached)
    con = overture.connect()
    rows = con.execute(
        f"""
        SELECT names.primary AS name, subtype, region,
               round(ST_Area_Spheroid(geometry)/1e6, 1) AS area_km2,
               ST_AsGeoJSON(ST_Simplify(geometry, ?)) AS geom,
               bbox.xmin AS xmin, bbox.ymin AS ymin, bbox.xmax AS xmax, bbox.ymax AS ymax
        FROM read_parquet('{_division_area()}', filename=false, hive_partitioning=true)
        WHERE country = ? AND {LAND_ONLY}
          AND subtype IN ({",".join("?" for _ in subtypes)}) AND names.primary IS NOT NULL
        ORDER BY area_km2 DESC
        LIMIT {MAX_LAYER_ROWS}
        """,
        [tolerance, country_iso2, *subtypes],
    ).df()
    result = []
    for r in _records(rows):
        geom = r.pop("geom", None)
        r["geometry"] = json.loads(geom) if geom else None
        result.append(r)
    cache.set(key, result, CACHE_TTL_SECONDS)
    logger.info("rooftop boundaries layer: %d areas (%s %s @%s)", len(result), country_iso2, subtypes, tolerance)
    return result


def _extent(bbox_wkt: str) -> tuple[float, float, float, float]:
    from django.contrib.gis.geos import GEOSGeometry

    return GEOSGeometry(bbox_wkt).extent


def list_admin_areas_in_bbox(
    country_iso2: str,
    bbox_wkt: str,
    subtypes: tuple[str, ...] | list[str] | None = None,
    simplify: float | None = None,
    limit: int = 1500,
) -> list[dict]:
    """List admin areas *with geometry* whose extent meets a bbox, for the map layer.

    Cut in memory from `country_layer` (one cached read per country and zoom bucket),
    largest first so a `limit` cut keeps the most prominent boundaries. The test is
    on each area's bounding box, a superset of `ST_Intersects` that only ever adds
    an outline just off-screen. Returns dicts: {name, subtype, region, area_km2, geometry}.
    """
    xmin, ymin, xmax, ymax = _extent(bbox_wkt)
    out = []
    for r in country_layer(country_iso2, subtypes, simplify):
        if r.get("xmin") is not None and (
            r["xmax"] < xmin or r["xmin"] > xmax or r["ymax"] < ymin or r["ymin"] > ymax
        ):
            continue
        out.append({k: r.get(k) for k in ("name", "subtype", "region", "area_km2", "geometry")})
        if len(out) >= int(limit):
            break
    return out


def division_coverage(country_iso2: str) -> dict:
    """How much of a country's land each Overture subtype covers, and the land itself.

    ``{"country_km2": float | None, "share": {subtype: fraction}}``. A complete layer
    (regions, counties) sums to about 1.0; Somalia's 89 "localities" are scattered
    villages that sum to about 0.0 (release 2026-10-21.0: SO county 1.0, locality
    0.0; KE locality 0.59; NG locality 0.42). Maritime outlines are left out, as in
    every listing. Cached like the listings.
    """
    key = _key("coverage-finite", country_iso2)  # new key: earlier answers cached NaN
    cached = cache.get(key)
    if cached is not None:
        return cached
    con = overture.connect()
    rows = con.execute(
        f"""
        SELECT subtype, sum(ST_Area_Spheroid(geometry)) / 1e6 AS km2
        FROM read_parquet('{_division_area()}', filename=false, hive_partitioning=true)
        WHERE country = ? AND {LAND_ONLY} AND subtype IN ('country', 'region', 'county', 'locality')
        GROUP BY subtype
        """,
        [country_iso2],
    ).fetchall()
    # A non-finite area is unknown, not a size. India's country outline returned NaN on
    # release 2026-10-21.0; NaN is truthy, so it divided every share into NaN and the
    # >= 0.8 test hid all three of India's levels from the picker.
    km2 = {subtype: float(area or 0) for subtype, area in rows}
    km2 = {subtype: (area if math.isfinite(area) else None) for subtype, area in km2.items()}
    country = km2.pop("country", None) or None
    result = {
        "country_km2": country,
        "share": {
            subtype: (area / country if country and area is not None else None) for subtype, area in km2.items()
        },
    }
    cache.set(key, result, CACHE_TTL_SECONDS)
    return result
