"""Resolve a transplant's references, as the person who asked: the target app's structure
and every clone's areas as geometries (labs/synthetic/transplant.py).

Runs when a transplant job is QUEUED, inside the person's own request, so every read is
checked against what that person may see: an HQ app is read with their CommCare HQ
login, a Connect opportunity's app with their Connect login, a targeting submission and
a microplan through the same checks their own tools apply. The job then works from
what was resolved and makes no read on anyone's behalf.
"""

from __future__ import annotations

import json
import logging
from typing import Any

import httpx
from django.conf import settings

from .transplant import AreaSpec, TargetApp, TransplantSpec, parse_spec

logger = logging.getLogger(__name__)

#: Outlines are simplified to about this many degrees (~100 m) before they travel to the job.
SIMPLIFY_DEGREES = 0.001
#: A microplan work area with no outline is its centroid, buffered by this many degrees (~250 m).
CENTROID_BUFFER_DEGREES = 0.0025


class ResolveError(ValueError):
    """A reference that could not be read, in words the person can act on."""


def _plain(geometry: dict) -> dict:
    return json.loads(json.dumps(geometry))  # tuples -> lists


def _simplified(geometry: dict) -> dict:
    from shapely.geometry import mapping, shape

    geom = shape(geometry)
    if not geom.is_valid:
        geom = geom.buffer(0)
    small = geom.simplify(SIMPLIFY_DEGREES, preserve_topology=True)
    if small.is_empty:
        small = geom
    return _plain(mapping(small))


# --- the target app ----------------------------------------------------------------


def _hq_app(user, app: TargetApp) -> tuple[dict, dict]:
    from connect_labs.labs.integrations.commcare.cchq_tokens import CCHQTokenError, get_valid_cchq_access_token

    try:
        token = get_valid_cchq_access_token(user)
    except CCHQTokenError as exc:
        raise ResolveError(
            f"labs cannot read HQ app {app.app_id} as you: {exc} Or pass the app's JSON as target_app_json."
        ) from None
    base = getattr(settings, "COMMCARE_HQ_URL", "https://www.commcarehq.org").rstrip("/")
    url = f"{base}/a/{app.domain}/api/application/v1/{app.app_id}/"
    try:
        resp = httpx.get(url, headers={"Authorization": f"Bearer {token}"}, timeout=120.0)
    except httpx.RequestError as exc:
        raise ResolveError(f"could not reach HQ for app {app.app_id}: {exc}") from None
    if resp.status_code >= 400:
        raise ResolveError(
            f"HQ answered {resp.status_code} for app {app.app_id} in project {app.domain}, read as you. "
            "You need access to that project space, or pass the app's JSON as target_app_json."
        )
    return resp.json(), {"source": "hq", "read_as": user.username}


def _connect_app(user, app: TargetApp) -> tuple[dict, dict]:
    from connect_labs.mcp.tools.synthetic import _load_app_structure_for_opp, _require_opportunity_access

    _require_opportunity_access(user, int(app.opportunity_id))
    payload = _load_app_structure_for_opp(int(app.opportunity_id), user) or {}
    deliver = payload.get("deliver_app")
    if not isinstance(deliver, dict):
        raise ResolveError(f"opportunity {app.opportunity_id} has no deliver app labs can read as you")
    return deliver, {"source": "connect_opportunity", "opportunity_id": app.opportunity_id}


def app_meta(app_json: dict, app: TargetApp, how: dict) -> dict:
    """What the report says about the target app, including whether it still is the declared version."""
    current = app_json.get("version")
    builds = {int(v["version"]): v for v in app_json.get("versions") or [] if isinstance(v, dict) and "version" in v}
    meta = {
        **how,
        "name": app_json.get("name"),
        "domain": app.domain,
        "app_id": app.app_id or app_json.get("id"),
        "version": app.version or current,
        "current_version": current,
    }
    if app.version is not None:
        build = builds.get(int(app.version))
        if build is None and current != app.version:
            raise ResolveError(
                f"app {meta['app_id']} has no version {app.version} (its builds: {sorted(builds) or 'none'}; "
                f"current {current})"
            )
        if build is not None:
            meta["build_id"] = build.get("id")
            meta["released"] = bool(build.get("is_released"))
        if current is not None and current != app.version:
            meta["warning"] = (
                f"the app has moved on to version {current} since version {app.version}; the structure read is "
                "the app's current one"
            )
    return meta


def resolve_target_app(user, app: TargetApp, *, app_json: dict | None = None) -> tuple[dict, dict]:
    """``({"learn_app": None, "deliver_app": <app>}, meta)``. ``app_json`` is a caller-supplied app."""
    if app_json is not None:
        how = {"source": "supplied", "supplied_by": user.username}
    elif app.drive_file_id:
        from .gdrive import DriveClient

        app_json = json.loads(DriveClient().download_file(app.drive_file_id).decode())
        how = {"source": "supplied (labs' copy in Drive)", "drive_file_id": app.drive_file_id}
    elif app.opportunity_id is not None:
        app_json, how = _connect_app(user, app)
    else:
        app_json, how = _hq_app(user, app)
    if not isinstance(app_json, dict) or not app_json.get("modules"):
        raise ResolveError("the target app has no modules")
    return {"learn_app": None, "deliver_app": app_json}, app_meta(app_json, app, how)


# --- the places ----------------------------------------------------------------------


def _admin_area(area: AreaSpec) -> list[dict]:
    from connect_labs.microplans.core import iso
    from connect_labs.microplans.core.admin_boundaries import AdminArea, get_resolver, level_label

    ref = dict(area.admin_area or {})
    resolver = get_resolver()
    if ref.get("ref"):
        found = AdminArea.from_json(ref)
    else:
        country = ref.get("country")
        name = ref.get("name")
        level = ref.get("level")
        if not (country and name and level):
            raise ResolveError("an admin_area is {country, level, name}, or a solicitation_area_search row")
        a3 = iso.to_alpha3(country) or str(country).upper()
        rows = resolver.list_areas(a3, int(level), name_contains=str(name), limit=50)
        exact = [r for r in rows if r.name.strip().lower() == str(name).strip().lower()]
        if ref.get("parent"):
            exact = [r for r in exact if str(ref["parent"]).lower() in (r.parent_name or "").lower()]
        if len(exact) != 1:
            names = sorted({f"{r.name} ({r.parent_name})" for r in rows})[:10]
            raise ResolveError(
                f"admin area {name!r} (level {level}, {a3}) matched {len(exact)} areas exactly; "
                f"candidates: {names or 'none'}. Add `parent`, or pass a solicitation_area_search row."
            )
        found = exact[0]
    geom = resolver.geometry(found)
    if not geom:
        raise ResolveError(f"no outline for admin area {found.name!r}")
    return [
        {
            "name": area.name or found.name,
            "geometry": _simplified(geom),
            "source": f"admin boundary {found.name} ({level_label(found.level, found.country)}, {found.country}), "
            f"from {found.source}",
            "workers": area.workers,
        }
    ]


def _targeting(user, area: AreaSpec) -> list[dict]:
    from connect_labs.mcp.tools.targeting import targeting_current

    ref = dict(area.targeting or {})
    if not ref.get("org"):
        raise ResolveError("a targeting area names the organisation: {org, programme?, areas?}")
    view = targeting_current(
        user, org=ref["org"], programme=ref.get("programme"), synthetic=bool(ref.get("synthetic")), geometry=True
    )
    subs = view.get("current") or []
    if not subs:
        raise ResolveError(f"organisation {ref['org']!r} has no current targeting submission")
    wanted = {str(n).lower() for n in ref.get("areas") or []}
    out = []
    for sub in subs:
        for row in sub.get("areas") or []:
            if wanted and str(row.get("name", "")).lower() not in wanted:
                continue
            if not wanted and ref.get("works_here_only", True) and not row.get("works_here"):
                continue
            if not row.get("geometry"):
                continue
            out.append(
                {
                    "name": row.get("name"),
                    "geometry": _simplified(row["geometry"]),
                    "source": f"targeting submission {sub.get('id')} of {sub.get('org')} ({sub.get('programme')})",
                    "workers": None,
                }
            )
    if not out:
        raise ResolveError(f"no area of {ref['org']!r}'s targeting matched {sorted(wanted) or 'works here'}")
    if area.workers:
        # The area's workers are spread over the submission's areas.
        base, extra = divmod(area.workers, len(out))
        for i, row in enumerate(out):
            row["workers"] = base + (1 if i < extra else 0)
            if not row["workers"]:
                raise ResolveError(f"{area.workers} workers cannot cover {len(out)} targeting areas")
    return out


def _microplan(user, area: AreaSpec) -> list[dict]:
    from shapely.geometry import Point, mapping

    from connect_labs.mcp.tools.microplans import _data_access, _require_program_access

    ref = dict(area.microplan or {})
    program_id, plan_id = ref.get("program_id"), ref.get("plan_id")
    if program_id is None or plan_id is None:
        raise ResolveError("a microplan area is {program_id, plan_id}")
    _require_program_access(user, int(program_id))
    da = _data_access(user, int(program_id))
    try:
        plan = da.get_plan(int(plan_id))
        if plan is None:
            raise ResolveError(f"plan {plan_id} is not in program {program_id}, or you cannot open it")
        rows = []
        for wa in plan.work_areas:
            props = wa.get("properties") or {}
            if ref.get("sample_type") and props.get("sample_type") != ref["sample_type"]:
                continue
            if wa.get("excluded_by"):
                continue
            geom = wa.get("geometry")
            if not geom:
                c = wa.get("centroid") or [0.0, 0.0]
                geom = mapping(Point(c[0], c[1]).buffer(CENTROID_BUFFER_DEGREES))
            rows.append(
                {
                    "name": f"{plan.name} · WA {wa.get('id')}",
                    "geometry": geom,
                    "source": f"microplan {plan_id} ({plan.name}) work area {wa.get('id')}",
                    "workers": None,
                    "group": wa.get("work_area_group") or "",
                    "expected": props.get("expected_visit_count", wa.get("expected_visit_count")),
                }
            )
    finally:
        da.close()
    if not rows:
        raise ResolveError(f"plan {plan_id} has no work areas to place visits in")
    return _group_work_areas(rows, plan_label=f"microplan {plan_id} ({plan.name})", plan_name=plan.name)


def _group_work_areas(rows: list[dict], *, plan_label: str, plan_name: str) -> list[dict]:
    """A microplan's work areas as the areas a transplant places workers in.

    A coverage plan groups its work areas into one group per worker
    (microplans_group_and_assign). When it has, each group is ONE area -- the union of its
    work areas -- so a plan of 773 work areas in 91 groups needs 91 workers, not 773.
    Work areas no group holds become one more area together. A plan with no groups keeps
    one area per work area, as before.

    A group also keeps its work areas apart as ``parts`` (``{id, geometry, expected}``), so the
    build can walk its worker through each one (plan_walk.py) instead of leaving every visit
    in whichever work area the worker's own point fell in.
    """
    from shapely.geometry import mapping, shape
    from shapely.ops import unary_union

    if not any(r["group"] for r in rows):
        return [
            {k: (_simplified(v) if k == "geometry" else v) for k, v in r.items() if k not in ("group", "expected")}
            for r in rows
        ]
    by_group: dict[str, list[dict]] = {}
    for r in rows:
        by_group.setdefault(r["group"], []).append(r)
    out = []
    for group in sorted(by_group, key=lambda g: (g == "", g)):
        members = by_group[group]
        shapes = [shape(m["geometry"]) for m in members]
        geom = mapping(unary_union([g if g.is_valid else g.buffer(0) for g in shapes]))
        label = f"group {group}" if group else "ungrouped work areas"
        out.append(
            {
                "name": f"{plan_name} · {label}",
                "geometry": _simplified(geom),
                "source": f"{plan_label} {label} ({len(members)} work areas)",
                "workers": None,
                "parts": [
                    {"id": m["source"], "geometry": _plain(m["geometry"]), "expected": m.get("expected")}
                    for m in members
                ],
            }
        )
    return out


def resolve_area(user, area: AreaSpec) -> list[dict]:
    if area.geometry is not None:
        return [
            {
                "name": area.name,
                "geometry": _simplified(area.geometry),
                "source": "geometry given",
                "workers": area.workers,
            }
        ]
    if area.admin_area is not None:
        return _admin_area(area)
    if area.targeting is not None:
        return _targeting(user, area)
    return _microplan(user, area)


def resolve(user, transplant: dict, *, opportunity_ids: list[int], app_json: dict | None = None) -> dict[str, Any]:
    """Everything a transplant job needs that only the person may read. JSON-serialisable."""
    spec: TransplantSpec = parse_spec(transplant, opportunity_ids=opportunity_ids)
    app_structure, meta = resolve_target_app(user, spec.target_app, app_json=app_json)
    clones = []
    for clone in spec.clones:
        areas: list[dict] = []
        for area in clone.areas:
            areas.extend(resolve_area(user, area))
        names = [a["name"] for a in areas]
        if len(set(names)) != len(names):
            raise ResolveError(f"clone {clone.name!r} has two areas called the same: {names}")
        workers = clone.size.workers if clone.size else None
        if workers is not None and len(areas) > workers:
            raise ResolveError(
                f"clone {clone.name!r} has {len(areas)} areas and {workers} workers: every area needs a worker"
            )
        clones.append({"name": clone.label, "areas": areas})
    return {"app_structure": app_structure, "app_meta": meta, "clones": clones}


def keep_supplied_app(app_json: dict) -> str:
    """Keep a caller-supplied app in labs' Drive so a regeneration reads the same one. Returns its file id."""
    from django.utils import timezone

    from .gdrive import DriveClient

    parent = getattr(settings, "LABS_SYNTHETIC_GDRIVE_PARENT_FOLDER_ID", "")
    if not parent:
        raise ResolveError("LABS_SYNTHETIC_GDRIVE_PARENT_FOLDER_ID is not set; labs cannot keep the app")
    drive = DriveClient()
    folder = drive.create_folder(f"transplant-app-{timezone.now():%Y%m%d-%H%M%S}", parent)
    return drive.upload_file(folder, "app_structure.json", json.dumps(app_json).encode())
