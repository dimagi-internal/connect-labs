"""Which boundary layers have a newer release than Labs holds, so the boundaries stay current.

Checked monthly (beat ``boundary-releases``; the Pulse task keeps the result under ``PulseScalar``
``boundary_releases``, since this baseline module must not import Pulse). ``ops_warehouse_status``
lists any newer release under ``problems``.
Loading a newer release is a deliberate step (``load_grid3`` / ``load_hdx_cod``): the old one
is kept as history.

* **GRID3:** a new version is a new service (``…_v4_0`` -> ``…_v5_0``) on GRID3's ArcGIS org,
  so the check lists the org's services and flags any whose version is higher than the one in
  ``grid3.DATASETS``. A dated layer is flagged when its last edit is newer than the loaded version.
* **COD-AB (hdx):** each country loaded from HDX is checked against the dataset's
  ``last_modified`` date on HDX.
"""

from __future__ import annotations

import json
import re
import urllib.parse
import urllib.request

from django.utils import timezone

STATUS_KEY = "boundary_releases"
HDX_API = "https://data.humdata.org/api/3/action/package_show"
_VERSIONED = re.compile(r"^(?P<stem>.+)_v(?P<major>\d+)_(?P<minor>\d+)$")


def _get(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=120) as r:  # noqa: S310 -- GRID3 / HDX public APIs
        return json.load(r)


def _version_key(service: str):
    m = _VERSIONED.match(service)
    return (m["stem"].lower(), int(m["major"]), int(m["minor"])) if m else None


def grid3_newer(fetch=_get) -> list[dict]:
    from connect_labs.labs.admin_boundaries import grid3

    services = [s["name"] for s in fetch(f"{grid3.ORG}?f=json").get("services", [])]
    out = []
    for ds in grid3.DATASETS.values():
        mine = _version_key(ds.service)
        if mine:
            newer = [s for s in services if (k := _version_key(s)) and k[0] == mine[0] and k[1:] > mine[1:]]
            if newer:
                out.append({"dataset": ds.key, "loaded": ds.service, "newer": sorted(newer)})
            continue
        latest = grid3.layer_version(ds, fetch)
        held = _held_version("grid3", ds.iso, ds.level)
        if latest and held is not None and latest > held:
            out.append({"dataset": ds.key, "loaded": held, "newer": [latest]})
    return out


def _held_version(source: str, iso: str, level: int):
    from connect_labs.labs.admin_boundaries.models import AdminBoundary

    versions = set(
        AdminBoundary.objects.filter(source=source, iso_code=iso, admin_level=level).values_list("version", flat=True)
    )
    return max(versions) if versions else None


def hdx_newer(fetch=_get) -> list[dict]:
    from connect_labs.labs.admin_boundaries.models import AdminBoundary

    out = []
    for iso in sorted(set(AdminBoundary.objects.filter(source="hdx").values_list("iso_code", flat=True))):
        dataset = f"cod-ab-{iso.lower()}"
        try:
            package = fetch(f"{HDX_API}?{urllib.parse.urlencode({'id': dataset})}")["result"]
        except Exception as exc:  # noqa: BLE001 -- one country's lookup failing must not hide the rest
            out.append({"dataset": dataset, "error": f"{type(exc).__name__}: {exc}"[:200]})
            continue
        latest = str(package.get("last_modified") or "")[:10]
        held = max(
            set(AdminBoundary.objects.filter(source="hdx", iso_code=iso).values_list("version", flat=True)) or {""}
        )
        if latest and latest > (held or ""):
            out.append({"dataset": dataset, "loaded": held or "(unrecorded)", "newer": [latest]})
    return out


def check(fetch=_get) -> dict:
    result = {"at": timezone.now().isoformat(), "grid3": [], "hdx": [], "errors": []}
    for key, fn in (("grid3", grid3_newer), ("hdx", hdx_newer)):
        try:
            result[key] = fn(fetch)
        except Exception as exc:  # noqa: BLE001 -- record and keep going
            result["errors"].append(f"{key}: {type(exc).__name__}: {exc}"[:300])
    return result
