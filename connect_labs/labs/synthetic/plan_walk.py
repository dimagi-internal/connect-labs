"""Walk each simulated worker through the work areas a microplan gave them.

A transplant places a worker in the union of their microplan group's work areas. The fixture
engine scatters households around the worker's own point and puts any that miss the union back
on that point -- and work areas are 25-50 m cells, so nearly every visit landed in ONE of a
worker's dozen areas and the campaign's coverage read about 12% of the plan (Somalia CHC
programme 10264, 2026-12-22).

Here each worker goes area by area, nearest next, seeing the children the plan expects in each
before moving on. A worker who runs out of visits leaves their last areas short; one with visits
to spare found more children than planned, spread over the areas in proportion to the plan.

Only places change: who was visited, by whom, when and what was recorded stay as generated, and
the draws use their own random stream.
"""

from __future__ import annotations

import random
from collections import defaultdict

from .transplant import _point_in


def walk_the_plan(visits: list[dict], manifest, areas: list[dict], *, seed: int) -> dict | None:
    """Re-place ``visits`` over the work areas of each worker's group. None when no area has parts."""
    from shapely.geometry import shape

    geo = manifest.geography
    parts_of = {a["name"]: a["parts"] for a in areas if a.get("parts")}
    if not geo or not parts_of:
        return None

    workers_of: dict[str, list[str]] = defaultdict(list)
    for persona, area in geo.persona_areas.items():
        if area in parts_of:
            workers_of[area].append(persona)
    by_worker: dict[str, list[dict]] = defaultdict(list)
    for v in visits:
        by_worker[v["username"]].append(v)

    planned = met = moved = 0
    reached = short = missed = 0
    for area in sorted(parts_of):
        parts = [(shape(p["geometry"]), _expected(p)) for p in parts_of[area]]
        for persona, mine in _split(parts, sorted(workers_of.get(area) or []), geo.persona_centers):
            # A string seeds the same stream in every process; hash() would not.
            rng = random.Random(f"{seed}:{persona}")
            cases = _cases_in_order(by_worker.get(persona) or [])
            route = _route(mine, geo.persona_centers[persona])
            counts = _allocate([expected for _, expected in route], len(cases))
            queue = iter(cases)
            for (geom, expected), n in zip(route, counts, strict=True):
                planned += expected
                met += min(n, expected)
                reached += n >= expected
                short += 0 < n < expected
                missed += n == 0
                for _ in range(n):
                    point = _point_in(geom, rng)
                    for v in next(queue):
                        moved += _put(v, point)
    return {
        "work_areas": reached + short + missed,
        "reached_in_full": reached,
        "reached_in_part": short,
        "not_reached": missed,
        "planned_visits": planned,
        "planned_visits_met": met,
        "visits_placed": moved,
    }


def _expected(part: dict) -> int:
    """The visits the plan expects in a work area; one when it does not say."""
    try:
        return max(1, round(float(part.get("expected"))))
    except (TypeError, ValueError):
        return 1


def _split(parts, personas, centers):
    """Each worker of a group with their own work areas: all of them for the usual one worker."""
    if not personas:
        return []
    ordered = _route(parts, centers[personas[0]])
    if len(ordered) < len(personas):  # more workers than areas: they share them all
        return [(p, ordered) for p in personas]
    total, out, i, done = sum(e for _, e in ordered), [], 0, 0
    for k, persona in enumerate(personas, 1):
        left = len(personas) - k
        start = i
        while i < len(ordered) - left and (i == start or done < total * k / len(personas)):
            done += ordered[i][1]
            i += 1
        if not left:
            i = len(ordered)
        out.append((persona, ordered[start:i]))
    return out


def _route(parts, start):
    """The work areas in walking order: from the worker's point, always the nearest one left."""
    left, at, out = list(parts), tuple(start), []
    while left:
        nearest = min(left, key=lambda p: (p[0].centroid.x - at[0]) ** 2 + (p[0].centroid.y - at[1]) ** 2)
        left.remove(nearest)
        out.append(nearest)
        at = (nearest[0].centroid.x, nearest[0].centroid.y)
    return out


def _allocate(expected: list[int], n: int) -> list[int]:
    """How many children are seen in each area: the plan in walking order, then any spare in proportion."""
    counts, left = [], n
    for e in expected:
        counts.append(min(e, left))
        left -= counts[-1]
    total = sum(expected)
    if left and total:
        shares = [left * e / total for e in expected]
        extra = [int(s) for s in shares]
        by_remainder = sorted(range(len(shares)), key=lambda i: extra[i] - shares[i])
        for i in by_remainder[: left - sum(extra)]:
            extra[i] += 1
        counts = [c + x for c, x in zip(counts, extra, strict=True)]
    return counts


def _cases_in_order(visits: list[dict]) -> list[list[dict]]:
    """A worker's visits grouped by child, first seen first: a child stays at one house."""
    cases: dict[str, list[dict]] = {}
    for v in sorted(visits, key=lambda v: (v["visit_date"], v.get("date_created") or "", str(v["id"]))):
        cases.setdefault(str(v.get("entity_id") or v["id"]), []).append(v)
    return list(cases.values())


def _put(visit: dict, point) -> int:
    """Move one visit's GPS, wherever the visit repeats it; its altitude and accuracy stay."""
    old = visit.get("location") or ""
    rest = old.split()[2:]
    if not rest:
        return 0  # no GPS was recorded on this visit: do not invent one
    new = " ".join([f"{point.y:.6f}", f"{point.x:.6f}", *rest])
    visit["location"] = new
    if isinstance(visit.get("form_json"), dict):
        visit["form_json"] = _swap(visit["form_json"], old, new)
    return 1


def _swap(node, old: str, new: str):
    if isinstance(node, dict):
        return {k: _swap(v, old, new) for k, v in node.items()}
    if isinstance(node, list):
        return [_swap(v, old, new) for v in node]
    return new if node == old else node
