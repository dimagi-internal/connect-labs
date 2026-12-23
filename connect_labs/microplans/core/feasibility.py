"""Can this plan be walked? A few measured figures per plan, worker and work area.

Pure (dict in, dict out). Each figure is compared with a limit from ``LIMITS``, and every
limit says where it comes from and how strong that is:

* ``published`` -- a figure in a study or in published guidance;
* ``rule``      -- a rule of the programme that pays for the visits;
* ``ours``      -- our own suggestion, to be tested in the field.

A limit can be changed for one plan (``plan.data["feasibility_settings"]``); it then says
it was set for this plan. Nothing here is a verdict: a figure over its limit is a question
to ask the people who know the place.

What the walking figure is
--------------------------
``between``: straight lines from work area to nearest unvisited work area, over all of one
worker's areas, from whichever starting area gives the shortest route.
``inside``: the walk past every building of a work area, estimated from its size and number
of buildings (n buildings scattered over A km2 need about 0.7124 x sqrt(n x A) km: the
Beardwood-Halton-Hammersley constant). Buildings bunched in a corner need less, so this
leans high; paths that bend need more, and so does the walk from home and back, which
labs cannot see.

Is there a density below which going house to house stops making sense?
----------------------------------------------------------------------
None was found in the guidance or studies searched (December 2026). They adjust the number
of homes per day instead. What can be said is arithmetic from the two limits below: 10
visits in a 5 km day leaves 500 m per visit, reached at about 2 homes per km2 if they are
evenly spread (``break_even_density``). The figure used for a plan is therefore metres
walked per visit, not density.
"""

from __future__ import annotations

import math

STATUS_EXCLUDED = "EXCLUDED"
ROUTE_CONSTANT = 0.7124
# Work areas whose edges are this close count as one settlement.
SETTLEMENT_GAP_M = 300
# Above these a territory's route would take too long to work out in a request.
MAX_EVERY_START = 80
MAX_TERRITORY = 1500

PUBLISHED, RULE, OURS = "published", "rule", "ours"
EVIDENCE_LABELS = {
    PUBLISHED: "Published",
    RULE: "Programme rule",
    OURS: "Our suggestion, to be tested",
}

LIMITS = {
    "campaign_days": {
        "label": "Working days in the campaign",
        "value": 20,
        "unit": "days",
        "min": 1,
        "max": 366,
        "evidence": OURS,
        "basis": "Four weeks of five days. Set the real length for each plan.",
        "source": "",
        "url": "",
    },
    "max_visits_per_day": {
        "label": "Most visits one worker makes in a day",
        "value": 10,
        "unit": "visits",
        "min": 1,
        "max": 500,
        "evidence": RULE,
        "basis": (
            "The current child health campaign pays for at most 10 visits per worker per day. It is a payment rule, "
            "not a measure of what can be walked: polio guidance plans 30 to 80 homes a day for a team of two or more."
        ),
        "source": "WHO/GPEI, Best practices in microplanning for polio eradication (2018), Table 3, for comparison",
        "url": "https://polioeradication.org/wp-content/uploads/2018/12/"
        "Best-practices-in-mircoplanning-for-polio-eradication.pdf",
    },
    "max_walk_km_per_day": {
        "label": "Most walking in a full day",
        "value": 5,
        "unit": "km",
        "min": 0.1,
        "max": 100,
        "evidence": PUBLISHED,
        "basis": (
            "Modelled for a pair of health workers in three villages in Burkina Faso: no more than 5 km "
            "(95% CI 3.2 to 6.2) and 45 children a day. One study, in one country."
        ),
        "source": "Ouedraogo et al., BMC Health Services Research 2020, 20:1128",
        "url": "https://doi.org/10.1186/s12913-020-05972-2",
    },
    "max_gap_km": {
        "label": "Furthest one of a worker's settlements may be from the rest",
        "value": 2.5,
        "unit": "km",
        "min": 0.1,
        "max": 100,
        "evidence": OURS,
        "basis": "Half of the 5 km day: further than this, going there and back uses the whole day's walking.",
        "source": "Our arithmetic from Ouedraogo et al. 2020",
        "url": "https://doi.org/10.1186/s12913-020-05972-2",
    },
    "max_small_settlement_pct": {
        "label": "Most settlements with less than a day's work",
        "value": 25,
        "unit": "%",
        "min": 0,
        "max": 100,
        "evidence": OURS,
        "basis": "A settlement with less than one day of visits still costs a trip. We found no published limit.",
        "source": "",
        "url": "",
    },
    "max_left_out_pct": {
        "label": "Most buildings left out",
        "value": 5,
        "unit": "%",
        "min": 0,
        "max": 100,
        "evidence": OURS,
        "basis": (
            "Measles campaigns aim to reach 95% of children, out of reach if more than 5% of homes are left out."
        ),
        "source": "Our arithmetic from WHO AFRO, Measles SIAs planning and implementation field guide (2010)",
        "url": "https://files.givewell.org/files/DWDA%202009/Interventions/Measles/WHOAfricaMeaslesFieldGuide2010.pdf",
    },
}


def clean_settings(raw) -> dict:
    """The limits set for one plan: known keys with a number in range. ValueError otherwise.

    A key set to None goes back to the default."""
    if not isinstance(raw, dict):
        raise ValueError("settings must be an object of limit: number")
    out = {}
    for key, value in raw.items():
        spec = LIMITS.get(key)
        if spec is None:
            raise ValueError(f"unknown limit {key!r}; known: {', '.join(LIMITS)}")
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ValueError(f"{key} must be a number")
        if not spec["min"] <= value <= spec["max"]:
            raise ValueError(f"{key} must be between {spec['min']} and {spec['max']}")
        out[key] = int(value) if float(value).is_integer() else float(value)
    return out


def limits_for(settings: dict | None = None) -> dict:
    """Every limit in force, with its source; ``set_here`` marks one changed for this plan."""
    try:
        chosen = clean_settings(settings or {})
    except ValueError:  # a stored value that is no longer valid must not break the page
        chosen = {}
    out = {}
    for key, spec in LIMITS.items():
        row = {k: v for k, v in spec.items() if k not in ("min", "max")}
        row["evidence_label"] = EVIDENCE_LABELS[spec["evidence"]]
        row["default"] = spec["value"]
        row["set_here"] = key in chosen and chosen[key] != spec["value"]
        if row["set_here"]:
            row["value"] = chosen[key]
            row["evidence_label"] = "Set for this plan"
        out[key] = row
    return out


def break_even_density(walk_km_per_day: float, visits_per_day: float) -> float:
    """Homes per km2, evenly spread, at which a day's visits use up a day's walking."""
    return (ROUTE_CONSTANT * visits_per_day / walk_km_per_day) ** 2


# ---- geometry, on a flat plane in km (a plan is tens of km across) -----------------


def _plane(work_areas):
    lats = [w["centroid"][1] for w in work_areas]
    lat0 = math.radians(sum(lats) / len(lats))
    return 111.32 * math.cos(lat0), 110.57


def _outlines(work_areas, kx, ky):
    """(points, polygons) in km. A work area with no usable outline is a point."""
    from shapely.affinity import scale
    from shapely.geometry import Point, shape

    points, polygons = [], []
    for w in work_areas:
        lon, lat = w["centroid"]
        points.append((lon * kx, lat * ky))
        polygon = None
        try:
            polygon = scale(shape(w["geometry"]), xfact=kx, yfact=ky, origin=(0, 0))
            if polygon.is_empty or not polygon.is_valid:
                polygon = polygon.buffer(0)
        except Exception:  # noqa: BLE001 -- a malformed outline must not stop the page
            polygon = None
        polygons.append(polygon if polygon is not None and not polygon.is_empty else Point(points[-1]))
    return points, polygons


def _settlements(polygons) -> list[int]:
    """Which settlement each work area is in: outlines within SETTLEMENT_GAP_M are one."""
    from shapely.ops import unary_union
    from shapely.strtree import STRtree

    merged = unary_union([p.buffer(SETTLEMENT_GAP_M / 2000, quad_segs=4) for p in polygons])
    parts = list(getattr(merged, "geoms", [merged]))
    tree = STRtree(parts)
    return [int(tree.nearest(p.representative_point())) for p in polygons]


def _distances(points):
    import numpy as np

    xy = np.asarray(points, dtype=float)
    diff = xy[:, None, :] - xy[None, :, :]
    return np.sqrt((diff**2).sum(axis=2))


def _route_km(d) -> float:
    """Shortest nearest-next route over all points (every start tried when there are few)."""
    import numpy as np

    n = len(d)
    if n < 2:
        return 0.0
    best = math.inf
    for start in range(n) if n <= MAX_EVERY_START else (0,):
        left = np.ones(n, dtype=bool)
        left[start] = False
        at, total = start, 0.0
        for _ in range(n - 1):
            row = np.where(left, d[at], np.inf)
            at = int(row.argmin())
            total += float(row[at])
            left[at] = False
        best = min(best, total)
    return best


def _spanning_edges(d) -> list[tuple[float, int, int]]:
    """The shortest set of links joining every point (Prim)."""
    import numpy as np

    n = len(d)
    if n < 2:
        return []
    inside = np.zeros(n, dtype=bool)
    inside[0] = True
    near, frm = d[0].copy(), np.zeros(n, dtype=int)
    edges = []
    for _ in range(n - 1):
        row = np.where(inside, np.inf, near)
        j = int(row.argmin())
        edges.append((float(row[j]), int(frm[j]), j))
        inside[j] = True
        closer = d[j] < near
        near = np.where(closer, d[j], near)
        frm = np.where(closer, j, frm)
    return edges


def _cut_off(edges, n: int, limit: float, weights) -> set[int]:
    """Points left outside the biggest part once links over ``limit`` are cut."""
    part = list(range(n))

    def find(i):
        while part[i] != i:
            part[i] = part[part[i]]
            i = part[i]
        return i

    for length, a, b in edges:
        if length <= limit:
            part[find(a)] = find(b)
    load: dict[int, float] = {}
    for i in range(n):
        load[find(i)] = load.get(find(i), 0) + weights[i]
    main = max(load, key=lambda k: load[k])
    return {i for i in range(n) if find(i) != main}


# ---- the figures ------------------------------------------------------------------


def _int(value) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _usable(w) -> bool:
    c = w.get("centroid") or []
    return len(c) == 2 and all(isinstance(v, (int, float)) for v in c)


def measure(work_areas: list[dict], settings: dict | None = None) -> dict:
    """The walking figures for a coverage plan. See the module docstring for definitions."""
    limits = limits_for(settings)
    lim = {k: v["value"] for k, v in limits.items()}
    active = [w for w in work_areas if w.get("status") != STATUS_EXCLUDED and _usable(w)]
    left_out = sum(_int(w.get("building_count")) for w in work_areas if w.get("status") == STATUS_EXCLUDED)
    out = {"available": bool(active), "limits": limits, "dimension": None, "workers": [], "areas": {}, "checks": []}
    if not active:
        return out

    kx, ky = _plane(active)
    points, polygons = _outlines(active, kx, ky)
    settlement = _settlements(polygons)
    visits = [_int(w.get("expected_visit_count")) for w in active]
    buildings = [_int(w.get("building_count")) for w in active]
    inside_km = [ROUTE_CONSTANT * math.sqrt(b * p.area) for b, p in zip(buildings, polygons)]

    settlement_visits: dict[int, int] = {}
    for s, v in zip(settlement, visits):
        settlement_visits[s] = settlement_visits.get(s, 0) + v
    small = {s for s, v in settlement_visits.items() if v < lim["max_visits_per_day"]}

    assigned = any(w.get("opportunity_access") for w in active)
    key = "opportunity_access" if assigned else "work_area_group"
    out["dimension"] = "worker" if assigned else "group"
    territories: dict[str, list[int]] = {}
    unassigned = 0
    for i, w in enumerate(active):
        name = str(w.get(key) or "")
        if name:
            territories.setdefault(name, []).append(i)
        else:
            unassigned += 1

    area_flags: dict[str, list[str]] = {}
    for i, w in enumerate(active):
        if settlement[i] in small:
            area_flags.setdefault(str(w.get("id")), []).append("small")

    for name, idx in sorted(territories.items()):
        v = sum(visits[i] for i in idx)
        row = {
            "name": name,
            "work_areas": len(idx),
            "settlements": len({settlement[i] for i in idx}),
            "visits": v,
            "buildings": sum(buildings[i] for i in idx),
            "visits_per_day": round(v / lim["campaign_days"], 1),
            "days_needed": math.ceil(v / lim["max_visits_per_day"]),
            "walk_km": None,
            "walk_km_per_day": None,
            "walk_m_per_visit": None,
            "gap_km": None,
            "flags": [],
        }
        if len(idx) <= MAX_TERRITORY:
            d = _distances([points[i] for i in idx])
            walk = _route_km(d) + sum(inside_km[i] for i in idx)
            full_days = max(1.0, v / lim["max_visits_per_day"])
            edges = _spanning_edges(d)
            gap = max((e[0] for e in edges), default=0.0)
            row.update(
                walk_km=round(walk, 1),
                walk_km_per_day=round(walk / full_days, 1),
                walk_m_per_visit=round(1000 * walk / v) if v else None,
                gap_km=round(gap, 1),
            )
            if walk / full_days > lim["max_walk_km_per_day"]:
                row["flags"].append("walk")
            if gap > lim["max_gap_km"]:
                row["flags"].append("gap")
                for j in _cut_off(edges, len(idx), lim["max_gap_km"], [visits[i] for i in idx]):
                    area_flags.setdefault(str(active[idx[j]].get("id")), []).append("far")
        if v / lim["campaign_days"] > lim["max_visits_per_day"]:
            row["flags"].append("visits")
        out["workers"].append(row)

    land_km2 = sum(p.area for p in polygons)
    total_buildings = sum(buildings)
    left_out_pct = 100 * left_out / (left_out + total_buildings) if left_out + total_buildings else 0.0
    small_pct = 100 * len(small) / len(settlement_visits)
    walks = [r["walk_km"] for r in out["workers"] if r["walk_km"] is not None]
    walked_visits = sum(r["visits"] for r in out["workers"] if r["walk_km"] is not None)
    out["areas"] = area_flags
    out["plan"] = {
        "work_areas": len(active),
        "unassigned_work_areas": unassigned,
        "workers": len(territories),
        "visits": sum(visits),
        "buildings": total_buildings,
        "settlements": len(settlement_visits),
        "small_settlements": len(small),
        "small_settlement_pct": round(small_pct, 1),
        "left_out_buildings": left_out,
        "left_out_pct": round(left_out_pct, 1),
        "walk_m_per_visit": round(1000 * sum(walks) / walked_visits) if walked_visits else None,
        # Reported, never flagged: no limit is known (module docstring).
        "buildings_per_km2": round(total_buildings / land_km2) if land_km2 else None,
        "visits_per_km2": round(sum(visits) / land_km2) if land_km2 else None,
        "break_even_visits_per_km2": round(
            break_even_density(lim["max_walk_km_per_day"], lim["max_visits_per_day"]), 1
        ),
    }
    out["checks"] = _checks(out, lim, small_pct, left_out_pct)
    return out


def _checks(out, lim, small_pct, left_out_pct) -> list[dict]:
    """The five questions, answered in one line each, worst figure first."""
    rows, plan = out["workers"], out["plan"]
    noun = "worker" if out["dimension"] == "worker" else "group"
    checks = []

    def per_worker(key, field, limit_key, title, sentence):
        values = [r[field] for r in rows if r[field] is not None]
        if not values:
            return
        over = [r["name"] for r in rows if key in r["flags"]]
        checks.append(
            {
                "key": key,
                "title": title,
                "ok": not over,
                "worst": max(values),
                "typical": sorted(values)[len(values) // 2],
                "over": over,
                "over_text": f"{len(over)} of {len(rows)} {noun}s" if over else "",
                "sentence": sentence(max(values), sorted(values)[len(values) // 2]),
                "limit": limit_key,
            }
        )

    per_worker(
        "visits",
        "visits_per_day",
        "max_visits_per_day",
        "Visits a day",
        lambda worst, mid: f"{mid:g} for a typical {noun}, {worst:g} for the busiest, over {lim['campaign_days']:g} "
        f"working days. Limit {lim['max_visits_per_day']:g}.",
    )
    per_worker(
        "walk",
        "walk_km_per_day",
        "max_walk_km_per_day",
        "Walking on a full day",
        lambda worst, mid: f"{mid:g} km for a typical {noun}, {worst:g} km for the longest, not counting the walk "
        f"from home. Limit {lim['max_walk_km_per_day']:g} km.",
    )
    per_worker(
        "gap",
        "gap_km",
        "max_gap_km",
        "Settlements far apart",
        lambda worst, mid: f"The longest gap inside one {noun}'s area is {worst:g} km. "
        f"Limit {lim['max_gap_km']:g} km.",
    )
    n, total = plan["small_settlements"], plan["settlements"]
    checks.append(
        {
            "key": "small",
            "title": "Very small settlements",
            "ok": small_pct <= lim["max_small_settlement_pct"],
            "worst": plan["small_settlement_pct"],
            "over": [],
            "over_text": "",
            "sentence": f"{n} of {total} settlements have less than a day's work. "
            f"Limit {lim['max_small_settlement_pct']:g}%.",
            "limit": "max_small_settlement_pct",
        }
    )
    checks.append(
        {
            "key": "left_out",
            "title": "Buildings left out",
            "ok": left_out_pct <= lim["max_left_out_pct"],
            "worst": plan["left_out_pct"],
            "over": [],
            "over_text": "",
            "sentence": f"{plan['left_out_buildings']:,} buildings ({plan['left_out_pct']:g}%) are in work areas "
            f"taken out of the plan. Limit {lim['max_left_out_pct']:g}%.",
            "limit": "max_left_out_pct",
        }
    )
    return checks
