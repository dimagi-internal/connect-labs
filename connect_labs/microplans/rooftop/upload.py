"""Work areas from a CSV, for the CHC RoofTop WA Picker: wards whose microplan was made in Simple
Microplan and that are in none of the CHC rounds.

The file is the one Simple Microplan downloads, which has Connect's work-area import columns
(``microplans.core.workarea.CSV_HEADERS``): Area Slug, Ward, Centroid ("lon lat"), Boundary (WKT),
Building Count, LGA, State, Work Area Group Name... Each row becomes a work area in
``select.build_squares``' shape with no Connect status and no visits, so it shows as Not visited and
is picked by hand.

A parsed file is kept in the cache for a day under the uploader's id (``store`` / ``load``), and a
pull names it by its id; nobody else's pull can read it.
"""

from __future__ import annotations

import csv
import io
import uuid

from django.core.cache import cache

UPLOAD_SECONDS = 24 * 60 * 60
MAX_BYTES = 20 * 1024 * 1024
REQUIRED = ("Area Slug", "Ward", "Boundary")


class UploadError(ValueError):
    """A file that cannot be read as work areas; the message says why."""


def _polygon(wkt: str):
    """The boundary as a GeoJSON Polygon (the largest part of a MultiPolygon), or None."""
    from django.contrib.gis.geos import GEOSGeometry, MultiPolygon, Polygon
    from django.contrib.gis.geos.error import GEOSException

    try:
        geom = GEOSGeometry(wkt.strip())
    except (GEOSException, ValueError, TypeError):
        return None
    if isinstance(geom, MultiPolygon) and len(geom):
        geom = max(geom, key=lambda p: p.area)
    if not isinstance(geom, Polygon) or geom.empty:
        return None
    return {"type": "Polygon", "coordinates": [[[float(x), float(y)] for x, y in geom.exterior_ring.coords]]}


def _centre(centroid: str, polygon: dict | None):
    try:
        lon, lat = (float(v) for v in (centroid or "").replace(",", " ").split()[:2])
        return lon, lat
    except ValueError:
        pass
    if polygon:
        from django.contrib.gis.geos import Polygon

        c = Polygon(polygon["coordinates"][0]).centroid
        return float(c.x), float(c.y)
    return None, None


def _int(value) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return 0


def parse(data: bytes, name: str) -> dict:
    """``{"name", "work_areas", "rows", "skipped", "wards"}`` from one file's bytes."""
    if len(data) > MAX_BYTES:
        raise UploadError(f"{name} is larger than {MAX_BYTES // (1024 * 1024)} MB.")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise UploadError(f"{name} is not a UTF-8 CSV file.") from e
    reader = csv.DictReader(io.StringIO(text))
    headers = [h.strip() for h in reader.fieldnames or []]
    reader.fieldnames = headers
    missing = [h for h in REQUIRED if h not in headers]
    if missing:
        raise UploadError(f"{name} has no {', '.join(missing)} column: use the CSV Simple Microplan downloads.")

    work_areas, skipped, seen = [], 0, set()
    for i, row in enumerate(reader):
        slug = (row.get("Area Slug") or "").strip()
        polygon = _polygon(row.get("Boundary") or "")
        lon, lat = _centre(row.get("Centroid") or "", polygon)
        if not slug or slug in seen or lon is None or polygon is None:
            skipped += 1
            continue
        seen.add(slug)
        ward = (row.get("Ward") or row.get("Implementation Area") or "").strip()
        work_areas.append(
            {
                "case_id": f"upload:{i}:{slug}",
                "slug": slug,
                # Connect's upload writes spaces in a ward's name as underscores; the page shows names.
                "ward": (row.get("Implementation Area") or "").strip() or ward.replace("_", " "),
                "lga": (row.get("LGA") or "").strip(),
                "state": (row.get("State") or "").strip(),
                "group": (row.get("Work Area Group Name") or "").strip(),
                "status": "",
                "lon": lon,
                "lat": lat,
                "boundary": polygon,
                "buildings": _int(row.get("Building Count")),
            }
        )
    if not work_areas:
        raise UploadError(f"{name} has no work area with a slug and a boundary.")
    return {
        "name": name,
        "work_areas": work_areas,
        "rows": len(work_areas) + skipped,
        "skipped": skipped,
        "wards": sorted({wa["ward"] for wa in work_areas}),
    }


def _key(user_id: int, upload_id: str) -> str:
    return f"rooftop:upload:{user_id}:{upload_id}"


def store(user_id: int, parsed: dict) -> str:
    upload_id = uuid.uuid4().hex
    cache.set(_key(user_id, upload_id), parsed, UPLOAD_SECONDS)
    return upload_id


def load(user_id: int, upload_id: str) -> dict | None:
    if not upload_id or not str(upload_id).isalnum():
        return None
    return cache.get(_key(user_id, str(upload_id)))
