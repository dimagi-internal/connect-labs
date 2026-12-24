"""The worker's Connect **work areas** (commcare-connect ``microplanning``), for "My work areas".

Connect pushes each work area assigned to a worker to HQ as a case of type ``work-area`` owned by
that worker (``microplanning/serializers.py``), so it reaches the worker's phone in their restore.
Properties, all strings: ``centroid`` "lat lon", ``bounding_box`` "lat lon lat lon …" (the outer
ring), ``bounding_box_wkt`` (WKT POLYGON), ``wa_status`` (``UNASSIGNED``, ``NOT_VISITED``,
``VISITED``, ``REQUEST_FOR_INACCESSIBLE``, ``EXPECTED_VISIT_REACHED``, ``INACCESSIBLE``,
``EXCLUDED``), ``expected_visit_count``, ``building_count``, ``ward``, ``lga``, ``state``,
``work_area_group``, ``wag_centroid``; the case name is the work area's slug.

Labs reads them the way the phone gets them: the worker's **restore** from HQ
(``GET <hq>/a/<domain>/phone/restore/?version=2.0&skip_fixtures=true``, the worker's own HQ token
— the one Formplayer restores with; never from the browser, and the browser never sees the token),
parsed for ``work-area`` cases only. There is no Formplayer endpoint that lists a worker's cases
by type, and walking the app's menus would only find them if the app lists them. Cached
``WORK_AREAS_TTL`` per worker and opportunity (the data is the worker's, like the opportunity
list); a submitted deliver form drops it, since a ``work_area_update`` block changes a status.

A restore is a restore: HQ records a sync for the device id ``DEVICE_ID`` (labs' own, so it never
touches the sync state of Formplayer's or a phone's).
"""

from __future__ import annotations

import contextlib
import io
import logging
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from urllib.parse import quote, urlencode

import httpx

from . import cache as lcache
from . import formplayer, geo, http, service
from .errors import HQError

logger = logging.getLogger(__name__)

CASE_TYPE = "work-area"
#: labs' device id on HQ for these restores (a separate sync record from Formplayer's).
DEVICE_ID = "connect-web-labs-work-areas"
#: And for reading whose cases the worker can hold: HQ may answer a device from its cache, and the
#: other restores leave out the lookup data (the worker's groups) this one is read for.
OWNERS_DEVICE_ID = "connect-web-labs-owners"
WORK_AREAS_TTL = 5 * 60
#: The largest restore labs reads (a deliver worker's cases, fixtures skipped).
MAX_RESTORE_BYTES = 40 * 1024 * 1024
RESTORE_BUDGET_SECONDS = 60
#: The most work areas returned, and vertices kept per ring (for the browser; the shape stays).
MAX_AREAS = 500
MAX_VERTICES = 400

STATUSES = (
    "UNASSIGNED",
    "NOT_VISITED",
    "VISITED",
    "REQUEST_FOR_INACCESSIBLE",
    "EXPECTED_VISIT_REACHED",
    "INACCESSIBLE",
    "EXCLUDED",
)
STATUS_LABELS = {
    "NOT_VISITED": "Not visited",
    "VISITED": "Visited",
    "EXPECTED_VISIT_REACHED": "Visits complete",
    "REQUEST_FOR_INACCESSIBLE": "Inaccessible (requested)",
    "INACCESSIBLE": "Inaccessible",
    "EXCLUDED": "Excluded",
    "UNASSIGNED": "Unassigned",
}


def cache_name(opportunity_uuid: str) -> str:
    return f"wa:{opportunity_uuid}"


def restore_url(hq_base: str, domain: str, since: str = "", state: str = "") -> str:
    url = (
        f"{hq_base.rstrip('/')}/a/{quote(domain, safe='')}/phone/restore/"
        f"?version=2.0&skip_fixtures=true&device_id={DEVICE_ID}"
    )
    return f"{url}&{urlencode({'since': since, 'state': state})}" if since else url


def _stream(url: str, token: str) -> Iterator[bytes]:
    """A restore payload as it arrives. A 202 (HQ preparing a large restore) is retryable."""
    try:
        with http.client().stream(
            "GET",
            url,
            headers={"Authorization": f"Bearer {token}", "X-OpenRosa-Version": "3.0"},
            timeout=httpx.Timeout(RESTORE_BUDGET_SECONDS, connect=http.CONNECT_TIMEOUT),
        ) as response:
            if response.status_code == 202:
                raise HQError("CommCare HQ is still preparing the worker's data. Try again in a minute.", status=503)
            if response.status_code != 200:
                raise HQError(status=response.status_code)
            yield from response.iter_bytes()
    except httpx.TimeoutException:
        raise HQError("CommCare HQ took too long to send the worker's data") from None
    except httpx.HTTPError as exc:
        raise HQError(f"CommCare HQ could not be reached ({type(exc).__name__})") from None


def fetch_restore(hq_base: str, domain: str, token: str, since: str = "", state: str = "") -> bytes:
    """The worker's restore payload (bounded), without lookup data. With `since` and `state`, what
    changed since that sync (`workspace_core.caseload`)."""
    chunks, size = [], 0
    with contextlib.closing(_stream(restore_url(hq_base, domain, since, state), token)) as stream:
        for chunk in stream:
            size += len(chunk)
            if size > MAX_RESTORE_BYTES:
                raise HQError("The worker's data from CommCare HQ is too large to read here.", status=413)
            chunks.append(chunk)
    return b"".join(chunks)


def stream_restore_with_groups(hq_base: str, domain: str, token: str) -> Iterator[bytes]:
    """The worker's restore with its lookup data (groups, tables, places), which HQ writes before the
    cases: for a reader that stops early (`search.read_owners`, `cases.read_fixtures`)."""
    query = urlencode({"version": "2.0", "device_id": OWNERS_DEVICE_ID})
    return _stream(f"{hq_base.rstrip('/')}/a/{quote(domain, safe='')}/phone/restore/?{query}", token)


def _local(tag) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def parse_cases(content: bytes, case_type: str | None = CASE_TYPE) -> list[dict]:
    """``[{case_id, case_name, case_type, properties}]`` for the open cases of `case_type` (``None``:
    every type) in a restore.

    A document with a DTD is refused (no entity expansion). The restore is read as a stream and
    each case element dropped once read.
    """
    if b"<!DOCTYPE" in content[:4096].upper() or b"<!ENTITY" in content:
        return []
    out: list[dict] = []
    try:
        for _event, element in ET.iterparse(io.BytesIO(content), events=("end",)):
            if _local(element.tag) != "case":
                continue
            props: dict[str, str] = {}
            closed = False
            ctype = name = None
            for block in element:
                kind = _local(block.tag)
                if kind == "close":
                    closed = True
                if kind not in ("create", "update"):
                    continue
                for field in block:
                    key = _local(field.tag)
                    value = (field.text or "").strip()
                    if key == "case_type":
                        ctype = value
                    elif key == "case_name":
                        name = value
                    elif key != "owner_id":
                        props[key] = value
            case_id = element.get("case_id")
            element.clear()
            if closed or not case_id or (case_type is not None and ctype != case_type):
                continue
            out.append({"case_id": case_id, "case_name": name or "", "case_type": ctype or "", "properties": props})
    except ET.ParseError:
        logger.warning("connect_web work areas: the restore isn't valid XML (read %d cases)", len(out))
    return out


def _int(value) -> int | None:
    try:
        return int(float(str(value).strip()))
    except (TypeError, ValueError):
        return None


def work_area(case: dict) -> dict:
    """One ``work-area`` case as the map shows it (and the MCP tool returns it)."""
    props = case.get("properties") or {}
    polygons = geo.parse_wkt(props.get("bounding_box_wkt")) or geo.parse_boundary(props.get("bounding_box")) or []
    polygons = [[geo.simplify(ring, MAX_VERTICES) for ring in poly] for poly in polygons]
    centroid = geo.parse_point(props.get("centroid"))
    if centroid is None and polygons:
        centroid = geo.ring_center(polygons[0][0])
    status = (props.get("wa_status") or "").strip().upper()
    return {
        "case_id": case["case_id"],
        "name": case.get("case_name") or props.get("slug") or "Work area",
        "status": status,
        "status_label": STATUS_LABELS.get(status, status.replace("_", " ").lower() or "unknown"),
        "centroid": list(centroid) if centroid else None,
        "polygons": [[[list(p) for p in ring] for ring in poly] for poly in polygons],
        "expected_visit_count": _int(props.get("expected_visit_count")),
        "building_count": _int(props.get("building_count")),
        "ward": props.get("ward") or "",
        "lga": props.get("lga") or "",
        "state": props.get("state") or "",
        "group": props.get("work_area_group") or "",
    }


def for_opportunity(session, opportunity_id: str, *, fresh: bool = False) -> list[dict]:
    """The worker's work areas in the opportunity's deliver domain (claimed opportunities only)."""
    target = formplayer.target_for(session, opportunity_id, "deliver")

    def fetch() -> list[dict]:
        token = service.hq_token(session, target.domain, target.hq_base)
        cases = parse_cases(fetch_restore(target.hq_base, target.domain, token))
        areas = [work_area(c) for c in cases[:MAX_AREAS]]
        areas.sort(key=lambda a: (STATUSES.index(a["status"]) if a["status"] in STATUSES else 99, a["name"]))
        return areas

    return lcache.cached(session, cache_name(target.opportunity_id), WORK_AREAS_TTL, fetch, bypass=fresh)


def summary(areas: list[dict]) -> dict[str, int]:
    """How many work areas are in each status."""
    counts: dict[str, int] = {}
    for a in areas:
        counts[a["status"] or "UNKNOWN"] = counts.get(a["status"] or "UNKNOWN", 0) + 1
    return counts
