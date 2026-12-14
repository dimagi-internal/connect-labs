"""GRID3's boundary layers, each loaded at its latest release, with earlier releases kept.

GRID3 (https://grid3.org) publishes operational boundaries on its ArcGIS org
(``services3.arcgis.com/BU6Aadhn6tbBEdyk``), listed on its data hub (data.grid3.org). These
are every boundary layer it published as of 2026-12-09. Its other layers (settlement extents,
names and points, schools, health facilities, the COVID-era indicator layers) are not
boundaries.

Burkina Faso's health districts (``BFA_Districts_Sanitaires_2022``, 70) are its level 2: Labs
loads no administrative level 2 there, and 349 of the 351 COD-AB communes lie within one
district (only Ouagadougou and Bobo-Dioulasso, each served by several districts, span more;
measured 2026-12-09). An earlier note here said they did not nest. That came from
geoBoundaries' Burkina Faso communes, whose names are attached to the wrong polygons.

A release is identified by its version label where GRID3 gives one (``v4.0``), otherwise by
the layer's last edit date on the service. ``load_grid3`` makes each layer current with
``AdminBoundary.replace_layer``, so the release it replaces (Nigeria's v1.0 wards, for one) stays
as history. Boundary ids carry the dataset and, where GRID3 has no stable code, the version
(``grid3-nga-ward-v4.0-<OBJECTID>``), so ids from two releases never collide.
"""

from __future__ import annotations

import json
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import UTC, datetime

from django.contrib.gis.geos import GEOSGeometry, MultiPolygon

from connect_labs.labs.admin_boundaries.models import AdminBoundary

ORG = "https://services3.arcgis.com/BU6Aadhn6tbBEdyk/arcgis/rest/services"
PAGE = 2000  # the services' maxRecordCount


@dataclass
class Dataset:
    key: str
    iso: str
    level: int
    service: str
    version: str  # "" = take the layer's last edit date
    id_field: str
    name_field: str
    id_prefix: str
    parent_names: dict = field(default_factory=dict)  # extra.parent_names key -> field
    parent_codes: dict = field(default_factory=dict)  # extra.parent_codes key -> field
    keep: tuple = ()  # further fields copied into extra
    id_has_version: bool = False
    parent: tuple = ()  # (id_prefix, field): parent_boundary_id among GRID3's own rows


DATASETS = {
    d.key: d
    for d in (
        Dataset(
            "nga-states",
            "NGA",
            1,
            "NGA_State_Boundaries_V2",
            "",
            "statecode",
            "statename",
            "grid3-nga-state",
            keep=("geozone", "capcity"),
        ),
        Dataset(
            "nga-lgas",
            "NGA",
            2,
            "NGA_LGA_Boundaries_2",
            "",
            "lgacode",
            "lganame",
            "grid3-nga-lga",
            parent_names={"state": "statename"},
            parent_codes={"state": "statecode"},
            parent=("grid3-nga-state", "statecode"),
        ),
        Dataset(
            "nga-wards",
            "NGA",
            3,
            "GRID3_NGA_operational_wards_v4_0",
            "v4.0",
            "OBJECTID",
            "ward",
            "grid3-nga-ward",
            parent_names={"state": "state", "lga": "lga"},
            parent_codes={"state": "statecode"},
            keep=("ward_alt_names", "ward_v1_grid3", "lga_alt_names", "date", "source"),
            id_has_version=True,
        ),
        Dataset(
            "cod-health-zones",
            "COD",
            2,
            "GRID3_COD_health_zones_v9_0",
            "v9.0",
            "zs_uid",
            "zonesante",
            "grid3-cod-zs",
            parent_names={"state": "province"},
            parent_codes={"state": "prov_uid"},
            keep=("antenne", "grid3id", "date"),
        ),
        Dataset(
            "cod-health-areas",
            "COD",
            3,
            "GRID3_COD_health_areas_v9_0",
            "v9.0",
            "as_uid",
            "airesante",
            "grid3-cod-as",
            parent_names={"state": "province", "lga": "zonesante"},
            parent_codes={"state": "prov_uid", "lga": "zs_uid"},
            keep=("asnom_alt", "antenne", "grid3id", "date"),
        ),
        Dataset(
            "zmb-districts",
            "ZMB",
            2,
            "Zambia_Administrative_Boundaries_Districts_2020",
            "",
            "DIST_CODE",
            "DISTRICT",
            "grid3-zmb-district",
            parent_names={"state": "PROVINCE"},
            parent_codes={"state": "PROV_CODE"},
        ),
        Dataset(
            "bfa-health-districts",
            "BFA",
            2,
            "BFA_Districts_Sanitaires_2022",
            "2022",
            "Numero_DS",
            "Nom_DS",
            "grid3-bfa-ds",
            parent_names={"state": "Region"},
        ),
    )
}


def _get(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=180) as r:  # noqa: S310 -- GRID3's own ArcGIS host
        return json.load(r)


def layer_version(ds: Dataset, fetch=_get) -> str:
    """The release label: GRID3's version where it gives one, else the layer's last edit date."""
    if ds.version:
        return ds.version
    meta = fetch(f"{ORG}/{ds.service}/FeatureServer/0?f=json")
    ms = (meta.get("editingInfo") or {}).get("lastEditDate") or (meta.get("editingInfo") or {}).get("dataLastEditDate")
    return datetime.fromtimestamp(ms / 1000, tz=UTC).date().isoformat() if ms else ""


def fetch_pages(ds: Dataset, fetch=_get):
    """The layer's features a page at a time, so a large layer never sits in memory whole
    (DRC's 9,720 health areas ran a 4 GB task out of memory when read in one go, 2026-12-09)."""
    offset = 0
    while True:
        params = {
            "where": "1=1",
            "outFields": "*",
            "outSR": "4326",
            "f": "geojson",
            "geometryPrecision": 6,
            "resultOffset": offset,
            "resultRecordCount": PAGE,
        }
        page = (
            fetch(f"{ORG}/{ds.service}/FeatureServer/0/query?{urllib.parse.urlencode(params)}").get("features") or []
        )
        yield page
        if len(page) < PAGE:
            return
        offset += PAGE


def fetch_features(ds: Dataset, fetch=_get) -> list[dict]:
    return [f for page in fetch_pages(ds, fetch) for f in page]


def _multi(geom: dict | None):
    if not geom:
        return None
    g = GEOSGeometry(json.dumps(geom))
    if g.srid is None:
        g.srid = 4326
    if g.geom_type == "Polygon":
        g = MultiPolygon(g)
    return g if g.geom_type == "MultiPolygon" else None


def build_rows(ds: Dataset, features: list[dict], version: str, seen: set | None = None) -> list[AdminBoundary]:
    rows, seen = [], (set() if seen is None else seen)
    for feat in features:
        props = feat.get("properties") or {}
        code, name, geom = (
            props.get(ds.id_field),
            (props.get(ds.name_field) or "").strip(),
            _multi(feat.get("geometry")),
        )
        if code in (None, "") or not name or geom is None:
            continue
        boundary_id = f"{ds.id_prefix}-{version}-{code}" if ds.id_has_version else f"{ds.id_prefix}-{code}"
        if boundary_id in seen:
            continue
        seen.add(boundary_id)
        rows.append(
            AdminBoundary(
                iso_code=ds.iso,
                admin_level=ds.level,
                name=name,
                boundary_id=boundary_id,
                geometry=geom,
                source=AdminBoundary.Source.GRID3,
                source_url=f"{ORG}/{ds.service}/FeatureServer/0",
                # Level 3 is linked to the level 2 the picker shows (link_level3_parents);
                # a level 2 whose level 1 GRID3 also publishes links to it.
                parent_boundary_id=(
                    f"{ds.parent[0]}-{props.get(ds.parent[1])}" if ds.parent and props.get(ds.parent[1]) else ""
                ),
                version=version,
                extra={
                    "provider": "GRID3",
                    "dataset": ds.key,
                    "own_code": str(code),
                    "parent_names": {k: props.get(f) or "" for k, f in ds.parent_names.items()},
                    "parent_codes": {k: str(props.get(f) or "") for k, f in ds.parent_codes.items()},
                    **{k: props.get(k) for k in ds.keep if props.get(k) not in (None, "")},
                },
            )
        )
    return rows


def load(ds: Dataset, fetch=_get, dry_run: bool = False) -> dict:
    """Make the latest release current, page by page in one transaction: readers keep the previous
    layer until the whole new one is written, and memory holds one page at a time."""
    from django.db import transaction

    version = layer_version(ds, fetch)
    out = {"dataset": ds.key, "iso": ds.iso, "level": ds.level, "version": version, "rows": 0}
    seen: set = set()
    with transaction.atomic():
        if not dry_run:
            out.update(AdminBoundary.clear_layer_for(ds.iso, ds.level, AdminBoundary.Source.GRID3, version))
        for page in fetch_pages(ds, fetch):
            rows = build_rows(ds, page, version, seen)
            out["rows"] += len(rows)
            if not dry_run:
                AdminBoundary.all_versions.bulk_create(rows, batch_size=100)
        out["created"] = 0 if dry_run else out["rows"]
    return out
