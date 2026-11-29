"""Locations and boundaries in a case list or a case's properties: the server's copy of the player's
``static/connect_web/geo.ts`` (the MCP tools' screens and the work-areas reader use it).

Formats (the phone's, commcare-android ``gis/EntityMapUtils.kt``, and Connect's microplanning
``serializers.py``):

* a point: a CommCare geopoint, ``"lat lon [alt acc]"`` (Connect's ``centroid``: ``"lat lon"``);
* a ring: ``"lat1 lon1 lat2 lon2 …"`` (the phone's ``geo_boundary``; Connect's ``bounding_box``);
* WKT ``POLYGON`` / ``MULTIPOLYGON`` in ``lon lat`` order (Connect's ``bounding_box_wkt``).

Which case-list column is which follows the player (``geo.mapFields``): ``styles[i].displayFormat``
``"Address"`` is the location; the boundary and its colour are recognised by content, because
Formplayer's ``Style`` drops the phone's ``geo_boundary`` template forms.
"""

from __future__ import annotations

import re
from typing import Any

LatLon = tuple[float, float]

_NUM = re.compile(r"^[-+]?(\d+(\.\d*)?|\.\d+)([eE][-+]?\d+)?$")
#: A WKT value longer than this is not read (a work area's outline is a few KB).
MAX_WKT_CHARS = 200_000


def _numbers(text: str) -> list[float] | None:
    parts = [p for p in re.split(r"[\s,]+", text.strip()) if p]
    if not parts or not all(_NUM.match(p) for p in parts):
        return None
    return [float(p) for p in parts]


def _in_range(lat: float, lon: float) -> bool:
    return -90 <= lat <= 90 and -180 <= lon <= 180


def parse_point(value: Any) -> LatLon | None:
    """``"lat lon [alt acc]"`` → ``(lat, lon)``; None for anything else, or ``0 0``."""
    if not isinstance(value, str) or not value.strip():
        return None
    n = _numbers(value)
    if not n or not 2 <= len(n) <= 4:
        return None
    lat, lon = n[0], n[1]
    if not _in_range(lat, lon) or (lat == 0 and lon == 0):
        return None
    return (lat, lon)


def _close(ring: list[LatLon]) -> list[LatLon] | None:
    if ring and ring[0] != ring[-1]:
        ring = [*ring, ring[0]]
    return ring if len(ring) >= 4 else None


def parse_ring(value: Any) -> list[LatLon] | None:
    """``"lat1 lon1 lat2 lon2 …"``: at least three vertices; closed if it isn't already."""
    if not isinstance(value, str):
        return None
    n = _numbers(value)
    if not n or len(n) < 6 or len(n) % 2:
        return None
    ring = []
    for i in range(0, len(n), 2):
        if not _in_range(n[i], n[i + 1]):
            return None
        ring.append((n[i], n[i + 1]))
    return _close(ring)


def _groups(text: str) -> list[str] | None:
    out, depth, start = [], 0, -1
    for i, c in enumerate(text):
        if c == "(":
            if depth == 0:
                start = i + 1
            depth += 1
        elif c == ")":
            depth -= 1
            if depth < 0:
                return None
            if depth == 0:
                out.append(text[start:i])
    return out if depth == 0 else None


def _wkt_ring(text: str) -> list[LatLon] | None:
    ring = []
    for pair in text.split(","):
        n = _numbers(pair)
        if not n or not 2 <= len(n) <= 4:
            return None
        lon, lat = n[0], n[1]
        if not _in_range(lat, lon):
            return None
        ring.append((lat, lon))
    return _close(ring) if ring else None


_WKT = re.compile(r"^\s*(?:SRID=\d+;\s*)?(MULTIPOLYGON|POLYGON)\s*(?:Z|M|ZM)?\s*\((.*)\)\s*$", re.I | re.S)


def parse_wkt(value: Any) -> list[list[list[LatLon]]] | None:
    """WKT POLYGON / MULTIPOLYGON → polygons, each ``[outer ring, *holes]`` of ``(lat, lon)``."""
    if not isinstance(value, str) or len(value) > MAX_WKT_CHARS:
        return None
    m = _WKT.match(value)
    if not m:
        return None

    def rings_of(body: str):
        parts = _groups(body)
        if not parts:
            return None
        rings = [_wkt_ring(p) for p in parts]
        return None if any(r is None for r in rings) else rings

    if m.group(1).upper() == "POLYGON":
        rings = rings_of(m.group(2))
        return [rings] if rings else None
    polys = _groups(m.group(2))
    if not polys:
        return None
    out = [rings_of(p) for p in polys]
    return None if any(r is None for r in out) else out


def parse_boundary(value: Any) -> list[list[list[LatLon]]] | None:
    """A boundary in either format → polygons, or None."""
    wkt = parse_wkt(value)
    if wkt:
        return wkt
    ring = parse_ring(value)
    return [[ring]] if ring else None


def parse_color(value: Any) -> str | None:
    """``#RRGGBB`` or Android's ``#AARRGGBB`` → ``#rrggbb``."""
    if not isinstance(value, str):
        return None
    m = re.fullmatch(r"\s*#?([0-9a-fA-F]{6}|[0-9a-fA-F]{8})\s*", value)
    if not m:
        return None
    h = m.group(1).lower()
    return "#" + (h[2:] if len(h) == 8 else h)


_BOUNDARY_HEADER = re.compile(r"boundar|bounding|polygon|outline|shape|area", re.I)
_COLOR_HEADER = re.compile(r"colou?r", re.I)
_LOCATION_HEADER = re.compile(r"\b(gps|location|centroid|coordinates?|geo ?point|lat(itude)?[ /,]*lon)", re.I)


def _column_where(result: dict, test, header: re.Pattern, skip: set) -> int | None:
    headers = list(result.get("headers") or [])
    entities = [e for e in (result.get("entities") or []) if isinstance(e, dict)]
    width = max([len(headers)] + [len(e.get("data") or []) for e in entities])
    candidates = []
    for i in range(width):
        if i in skip:
            continue
        seen, ok = 0, True
        for e in entities:
            data = e.get("data") or []
            v = data[i] if i < len(data) else None
            if v is None or str(v).strip() == "":
                continue
            seen += 1
            if not test(v):
                ok = False
                break
        if ok and seen:
            candidates.append(i)
    for i in candidates:
        if i < len(headers) and header.search(str(headers[i] or "")):
            return i
    return candidates[0] if candidates else None


def map_fields(result: dict) -> dict[str, int | None]:
    """``{location, popup, boundary, color}``: the columns of a case list (``type: "entities"``)."""
    styles = result.get("styles") or []
    location = popup = None
    for i, style in enumerate(styles):
        fmt = (style or {}).get("displayFormat") if isinstance(style, dict) else None
        if location is None and fmt == "Address":
            location = i
        if popup is None and fmt == "AddressPopup":
            popup = i
    boundary = _column_where(result, lambda v: parse_boundary(v) is not None, _BOUNDARY_HEADER, {location, popup})
    color = _column_where(result, lambda v: parse_color(v) is not None, _COLOR_HEADER, {location, popup, boundary})
    if location is None:
        headers = list(result.get("headers") or [])
        guess = _column_where(result, lambda v: parse_point(v) is not None, _LOCATION_HEADER, {popup, boundary, color})
        if guess is not None and guess < len(headers) and _LOCATION_HEADER.search(str(headers[guess] or "")):
            location = guess
    return {"location": location, "popup": popup, "boundary": boundary, "color": color}


def ring_center(ring: list[LatLon]) -> LatLon:
    """The mean of a ring's vertices (the closing point excluded)."""
    pts = ring[:-1] if len(ring) > 1 and ring[0] == ring[-1] else ring
    return (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))


def simplify(ring: list[LatLon], most: int) -> list[LatLon]:
    """At most `most` vertices of a ring (every k-th, keeping it closed), for a compact rendering."""
    if len(ring) <= most:
        return ring
    step = -(-len(ring) // (most - 1))
    out = ring[::step]
    if out[-1] != ring[-1]:
        out.append(ring[-1])
    return out
