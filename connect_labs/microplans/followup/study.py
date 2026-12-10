"""Generate a follow-up study plan: the programme's records plus area pins, blinded, as work areas.

``frame.py`` draws the groups; this module wires it to a plan. Given the visits of the source
opportunity and the plan's two-arm ``input_areas`` (wards tagged ``intervention`` /
``comparison``), it:

1. keeps the screening records whose GPS point lies inside the intervention ward(s), since the
   follow-up is about that ward and a point elsewhere is not one the area samples can be compared
   with;
2. draws ``treated`` and ``screened_not_treated`` from those records;
3. runs the rooftop sampler on the two wards for ``intervention_area`` and ``comparison_area``;
4. blinds every household into one shuffled list with neutral ids;
5. turns each household into a work area that carries nothing but its id and point.

The firm sees work areas. Every one looks the same: id ``HH-0001``, a small square around the
point, the ward it falls in, no ``properties``. Group, arm, weight and source live only in the
key, which the caller stores on the plan, labs-side.

Pure apart from the injected sampler (``frame_fn``), so it is tested without footprints.
"""

from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timezone

from shapely.geometry import Point, mapping, shape
from shapely.ops import unary_union
from shapely.prepared import prep

from connect_labs.microplans.followup import frame as ff

#: Half-width of the square drawn around each household. The same for every group, so a
#: work area's shape says nothing about where it came from (a rooftop pin's real footprint
#: would give the area groups away next to the list groups' squares).
HOUSEHOLD_HALF_M = 8.0

DEFAULT_REFERRED_PATH = ".".join(ff.DEFAULT_REFERRED_PATH)


def parse_path(path) -> tuple[str, ...]:
    """``"form.a.b"`` or ``["form", "a", "b"]`` to a key tuple; blank means the RUTF default."""
    if isinstance(path, (list, tuple)):
        parts = [str(p).strip() for p in path if str(p).strip()]
    else:
        parts = [p.strip() for p in str(path or "").split(".") if p.strip()]
    return tuple(parts) or ff.DEFAULT_REFERRED_PATH


def config_from_payload(payload: dict | None) -> ff.FollowupConfig:
    """A ``FollowupConfig`` from a plan's stored ``followup.config``, clamped to sane bounds."""
    payload = payload or {}
    base = ff.FollowupConfig()

    def _int(key, lo, hi):
        try:
            value = int(payload.get(key, getattr(base, key)))
        except (TypeError, ValueError):
            value = getattr(base, key)
        return max(lo, min(hi, value))

    return ff.FollowupConfig(
        treated_census_max=_int("treated_census_max", 0, 100_000),
        treated_n=_int("treated_n", 1, 100_000),
        not_treated_n=_int("not_treated_n", 0, 100_000),
        seed=_int("seed", 0, 2_000_000_000),
    )


def _area_name(area: dict, index: int) -> str:
    return str(area.get("name") or area.get("ward") or f"Area {index + 1}")


def arm_areas(input_areas: list, resolve_boundary) -> list[dict]:
    """``[{arm, name, geometry}]`` for the plan's input areas, with boundary-only ones resolved.

    An area with no arm is treated as intervention (the same fallback the sampler uses)."""
    out = []
    for index, area in enumerate(input_areas or []):
        geometry = area.get("geometry")
        if not geometry and area.get("boundary_id"):
            geometry = resolve_boundary(area["boundary_id"])
        if not geometry:
            continue
        out.append({"arm": area.get("arm") or "intervention", "name": _area_name(area, index), "geometry": geometry})
    return out


def _union(areas, arm):
    shapes = [shape(a["geometry"]) for a in areas if a["arm"] == arm]
    return unary_union(shapes) if shapes else None


def records_inside(records, geometry) -> list:
    """The screening records whose point lies in ``geometry`` (shapely)."""
    if geometry is None or geometry.is_empty:
        return []
    inside = prep(geometry)
    return [r for r in records if inside.covers(Point(r.lon, r.lat))]


def _ward_namer(areas):
    prepared = [(prep(shape(a["geometry"])), a["name"]) for a in areas]

    def name_for(lon, lat):
        point = Point(lon, lat)
        for geometry, name in prepared:
            if geometry.covers(point):
                return name
        return prepared[0][1] if prepared else ""

    return name_for


def household_work_areas(firm_rows: list[dict], ward_for) -> list[dict]:
    """One work area per blinded household: the id, a square around the point, the ward.

    Built from the FIRM's rows (id, lat, lon) only, so nothing the key holds can reach a work
    area. ``arm`` is blank and ``properties`` empty for every one."""
    from connect_labs.microplans.core import plan as plan_lib
    from connect_labs.microplans.core.workarea import footprint_boundary_shape

    out = []
    for row in firm_rows:
        lon, lat = float(row["lon"]), float(row["lat"])
        geometry = mapping(footprint_boundary_shape(None, lon, lat, 0.0, HOUSEHOLD_HALF_M))
        out.append(
            plan_lib._make_work_area(
                wa_id=row["id"],
                geom=geometry,
                building_count=1,
                expected=1,
                target_population=0,
                work_area_group=ward_for(lon, lat),
                arm="",
                properties={},
            )
        )
    return out


class FollowupError(ValueError):
    """A follow-up study that cannot be generated, with a reason the owner can act on."""


def draw_households(
    visits,
    input_areas: list,
    *,
    resolve_boundary,
    frame_fn,
    frame_config,
    config: ff.FollowupConfig,
    referred_path=ff.DEFAULT_REFERRED_PATH,
    exclude_sources=frozenset(),
) -> dict:
    """Draw the four groups, unblinded: ``{areas, list_households, area_households, frame, result}``.

    ``exclude_sources`` (programme case ids) are left out of the list frame: a recurring study
    passes the cases surveyed in its last few quarters. Raises ``FollowupError`` like ``generate``."""
    areas = arm_areas(input_areas, resolve_boundary)
    if not any(a["arm"] == "intervention" for a in areas):
        raise FollowupError("Add an intervention ward: the area the programme worked in.")
    if not any(a["arm"] == "comparison" for a in areas):
        raise FollowupError("Add a comparison ward: a bordering ward the programme did not work in.")

    records, dropped = ff.screening_records(visits, referred_path=referred_path)
    in_ward = records_inside(records, _union(areas, "intervention"))
    dropped = {**dropped, "outside_intervention_ward": len(records) - len(in_ward)}
    if not in_ward:
        raise FollowupError(
            f"None of the opportunity's {len(records)} screenings with GPS lie inside the intervention ward. "
            "Pick the ward the visits are in."
        )
    eligible = [r for r in in_ward if r.entity_id not in exclude_sources] if exclude_sources else in_ward
    if exclude_sources:
        dropped["surveyed_recently"] = len(in_ward) - len(eligible)

    list_households = ff.draw_list_groups(eligible, config)
    result = frame_fn([{"arm": a["arm"], "geometry": a["geometry"]} for a in areas], frame_config)
    area_households = ff.area_households(result.pins_geojson.get("features", []))
    frame = {
        "screened_with_gps": len(records),
        "screened_in_ward": len(in_ward),
        "referred_in_ward": sum(1 for r in in_ward if r.referred),
        "not_referred_in_ward": sum(1 for r in in_ward if not r.referred),
        "dropped": dropped,
        "area_samples": ff.area_sample_check(result.stats, areas),
    }
    return {
        "areas": areas,
        "list_households": list_households,
        "area_households": area_households,
        "frame": frame,
        "result": result,
    }


def generate(
    visits,
    input_areas: list,
    *,
    resolve_boundary,
    frame_fn,
    frame_config,
    config: ff.FollowupConfig,
    referred_path=ff.DEFAULT_REFERRED_PATH,
) -> dict:
    """Generate the study. Returns ``{work_areas, firm, key, summary, frame_stats, psu_hulls}``.

    ``frame_fn(areas, frame_config)`` is ``sampling.frame.generate_frame`` in production.
    Raises ``FollowupError`` when the plan has no intervention or comparison ward, or the
    opportunity has no screening inside the intervention ward."""
    drawn = draw_households(
        visits,
        input_areas,
        resolve_boundary=resolve_boundary,
        frame_fn=frame_fn,
        frame_config=frame_config,
        config=config,
        referred_path=referred_path,
    )
    areas, result = drawn["areas"], drawn["result"]
    firm, key = ff.blind(drawn["list_households"] + drawn["area_households"], seed=config.seed)

    # The key also holds each household's point, so the owner can map or re-find any row.
    points = {row["id"]: (row["lat"], row["lon"]) for row in firm}
    for row in key:
        row["lat"], row["lon"] = points[row["id"]]

    summary = ff.summarise(key)
    summary["frame"] = drawn["frame"]
    summary["wards"] = [{"name": a["name"], "arm": a["arm"]} for a in areas]
    return {
        "work_areas": household_work_areas(firm, _ward_namer(areas)),
        "firm": firm,
        "key": key,
        "summary": summary,
        "frame_stats": result.stats,
        "psu_hulls": result.hulls_geojson,
    }


def generate_quarter(
    visits,
    input_areas: list,
    *,
    resolve_boundary,
    frame_fn,
    frame_config,
    config: ff.FollowupConfig,
    referred_path=ff.DEFAULT_REFERRED_PATH,
    previous_key: list | None = None,
    quarter: int,
    recurring_cfg: dict,
    start_number: int,
) -> dict:
    """Draw one quarter of a recurring study (``recurring.py``): a fresh frame, minus the list cases
    surveyed in the last ``exclude_quarters`` quarters, issued as monthly batches whose ids carry on
    from ``start_number``. Returns ``{firm, key, summary, notes, frame_stats, psu_hulls, wards}``
    for THIS quarter; the caller appends them to the plan's running key."""
    from connect_labs.microplans.followup import recurring as rec

    previous_key = list(previous_key or [])
    exclude = rec.recent_list_sources(previous_key, quarter, recurring_cfg["exclude_quarters"])
    drawn = draw_households(
        visits,
        input_areas,
        resolve_boundary=resolve_boundary,
        frame_fn=frame_fn,
        frame_config=frame_config,
        config=config,
        referred_path=referred_path,
        exclude_sources=frozenset(exclude),
    )
    occupied = rec.occupied_cells(previous_key)
    firm, key, notes = rec.draw_quarter(
        drawn["list_households"] + drawn["area_households"],
        quarter=quarter,
        batches=recurring_cfg["batches"],
        seed=rec.quarter_seed(config.seed, quarter),
        start_number=start_number,
        occupied=occupied,
        recent_cells=rec.recent_area_cells(previous_key, quarter, recurring_cfg["exclude_quarters"]),
    )
    ward_for = _ward_namer(drawn["areas"])
    for row in key:
        row["ward"] = ward_for(row["lon"], row["lat"])
    summary = rec.quarter_summary(key, quarter, recurring_cfg["batches"])
    summary["frame"] = drawn["frame"]
    summary["wards"] = [{"name": a["name"], "arm": a["arm"]} for a in drawn["areas"]]
    return {
        "firm": firm,
        "key": key,
        "summary": summary,
        "notes": notes,
        "frame_stats": drawn["result"].stats,
        "psu_hulls": drawn["result"].hulls_geojson,
    }


def followup_record(*, opportunity_id, referred_path, config: ff.FollowupConfig, generated: dict | None) -> dict:
    """The ``followup`` block stored on the plan. Labs-side only: ``plan_to_json`` drops the key."""
    record = {
        "opportunity_id": int(opportunity_id),
        "referred_path": ".".join(parse_path(referred_path)),
        "config": asdict(config),
    }
    if generated is not None:
        record.update(
            {
                "summary": generated["summary"],
                "firm": generated["firm"],
                "key": generated["key"],
                "frame_stats": generated["frame_stats"],
                "generated_at": datetime.now(timezone.utc).isoformat(),
            }
        )
    return record


def public_followup(record: dict | None) -> dict | None:
    """What the plan page shows of a follow-up block: everything but the firm list and the key.

    Both are served as downloads by their own endpoints."""
    if not record:
        return None
    return {k: v for k, v in record.items() if k not in ("key", "firm", "backcheck_key")}
