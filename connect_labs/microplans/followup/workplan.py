"""Who visits which household on which day, and whether the walking is reasonable.

A batch's households are dealt to enumerators by PROXIMITY and WORKLOAD:

1. Territories. The households are split into one compact territory per enumerator by balanced
   recursive bisection (cut the longer side of the bounding box at the point that gives each half
   its share of enumerators), so territories are contiguous and their sizes differ by at most one.
2. Route. Within a territory the households are toured nearest-neighbour from the westmost one,
   then improved with 2-opt, so consecutive households are close.
3. Days. The tour is cut into days of at most ``interviews_per_day`` households, in tour order. The
   cuts go where the households are far apart (``cut_days``): a day ends at a big gap rather than
   crossing it, as long as that takes no more than ``EXTRA_DAYS_PER_FLAG`` extra days per flag saved.

Each enumerator-day is then measured: straight-line route length, the longest single hop, and the
day's hours (walking at ``speed_kmh`` plus each interview and its locate-and-consent overhead).
It is flagged against the thresholds in ``THRESHOLDS``.

Where the thresholds come from: ACE's research note "RUTF follow-up survey: gold-standard monitoring
and enumerator workload" (9 Dec 2026). Walking speeds are sourced (Weiss et al. 2020 cap road walking
at 5 km/h; AccessMod 5 uses 4 km/h in low vegetation); the 6-hour field day with at most 2 hours of
walking, the 30-minute interview and the 10-minute overhead are ASSUMPTIONS, to be reset from the
first week's real GPS and durations. Straight-line distance understates the walk.

Back checks are dealt the same way, as a suggestion (``assign_backchecks``), never to the
enumerator whose interview is being checked.

Everything here is pure.
"""

from __future__ import annotations

import math
from collections import defaultdict

#: The checks a work plan is held to. ``review`` asks a person to look; ``flag`` says it is too much.
THRESHOLDS = {
    "route_km_review": 8.0,
    "route_km_flag": 10.0,
    "hop_km_flag": 1.0,
    "hours_flag": 6.0,
    "speed_kmh": 4.0,
    "interview_min": 30,
    "overhead_min": 10,
    "interviews_per_day": 6,
}

#: How many extra field days it is worth to clear one flagged day. 1.5 means one extra day is always
#: worth it and two are not, so an isolated household does not cost a day of its own on each side.
EXTRA_DAYS_PER_FLAG = 1.5

THRESHOLD_SOURCE = (
    "ACE research note, 9 Dec 2026: walking 4-5 km/h (Weiss et al. 2020; AccessMod 5); a 6-hour field "
    "day with at most 2 hours walking, 30-minute interviews and 10 minutes to locate and consent are "
    "assumptions to reset from the first week's data."
)


def haversine_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Great-circle distance between two (lat, lon) points, in km."""
    lat1, lon1 = map(math.radians, a)
    lat2, lon2 = map(math.radians, b)
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 2 * 6371.0088 * math.asin(min(1.0, math.sqrt(h)))


def _pt(row: dict) -> tuple[float, float]:
    return float(row["lat"]), float(row["lon"])


def route_km(points: list[tuple[float, float]]) -> float:
    return sum(haversine_km(points[i], points[i + 1]) for i in range(len(points) - 1))


def max_hop_km(points: list[tuple[float, float]]) -> float:
    return max((haversine_km(points[i], points[i + 1]) for i in range(len(points) - 1)), default=0.0)


# --- territories ---------------------------------------------------------------------------------


def territories(rows: list[dict], k: int) -> list[list[dict]]:
    """``rows`` split into ``k`` compact groups whose sizes differ by at most one."""
    k = max(1, min(int(k), len(rows) or 1))
    if not rows:
        return [[] for _ in range(k)]

    def split(items: list[dict], parts: int) -> list[list[dict]]:
        if parts <= 1 or len(items) <= 1:
            return [items] + [[] for _ in range(parts - 1)]
        lats = [float(r["lat"]) for r in items]
        lons = [float(r["lon"]) for r in items]
        mid_lat = math.radians(sum(lats) / len(lats))
        span_lat = max(lats) - min(lats)
        span_lon = (max(lons) - min(lons)) * math.cos(mid_lat)
        if span_lat >= span_lon:
            ordered = sorted(items, key=lambda r: (float(r["lat"]), float(r["lon"]), r["id"]))
        else:
            ordered = sorted(items, key=lambda r: (float(r["lon"]), float(r["lat"]), r["id"]))
        left_parts = parts // 2
        # Each part's share of the households, so every part ends up within one of the others.
        base, extra = divmod(len(ordered), parts)
        cut = left_parts * base + min(extra, left_parts)
        return split(ordered[:cut], left_parts) + split(ordered[cut:], parts - left_parts)

    return split(list(rows), k)


# --- routes --------------------------------------------------------------------------------------


def tour(rows: list[dict]) -> list[dict]:
    """A short walking order through ``rows``: nearest neighbour from the westmost, then 2-opt."""
    if len(rows) <= 2:
        return sorted(rows, key=lambda r: (float(r["lon"]), r["id"]))
    remaining = sorted(rows, key=lambda r: (float(r["lon"]), r["id"]))
    order = [remaining.pop(0)]
    while remaining:
        last = _pt(order[-1])
        nxt = min(range(len(remaining)), key=lambda i: (haversine_km(last, _pt(remaining[i])), remaining[i]["id"]))
        order.append(remaining.pop(nxt))
    pts = [_pt(r) for r in order]
    improved = True
    passes = 0
    while improved and passes < 50:
        improved = False
        passes += 1
        for i in range(1, len(order) - 1):
            for j in range(i + 1, len(order)):
                a, b = pts[i - 1], pts[i]
                c = pts[j]
                d = pts[j + 1] if j + 1 < len(pts) else None
                before = haversine_km(a, b) + (haversine_km(c, d) if d else 0.0)
                after = haversine_km(a, c) + (haversine_km(b, d) if d else 0.0)
                if after + 1e-9 < before:
                    order[i : j + 1] = reversed(order[i : j + 1])
                    pts[i : j + 1] = reversed(pts[i : j + 1])
                    improved = True
    return order


def day_measures(points: list[tuple[float, float]], interviews: int, thresholds: dict | None = None) -> dict:
    """One enumerator-day's route length, longest hop, hours and flags."""
    t = {**THRESHOLDS, **(thresholds or {})}
    km = route_km(points)
    hop = max_hop_km(points)
    hours = km / t["speed_kmh"] + interviews * (t["interview_min"] + t["overhead_min"]) / 60.0
    flags = []
    if km > t["route_km_flag"]:
        flags.append("route_over_flag")
    elif km > t["route_km_review"]:
        flags.append("route_over_review")
    if hop > t["hop_km_flag"]:
        flags.append("long_hop")
    if hours > t["hours_flag"]:
        flags.append("long_day")
    if interviews > t["interviews_per_day"]:
        flags.append("too_many_interviews")
    return {
        "route_km": round(km, 2),
        "max_hop_km": round(hop, 2),
        "hours": round(hours, 2),
        "flags": flags,
        "status": "flag" if any(f != "route_over_review" for f in flags) else ("review" if flags else "ok"),
    }


def cut_days(ordered: list[dict], thresholds: dict | None = None, max_days: int | None = None) -> list[list[dict]]:
    """``ordered`` (a tour) cut into days of at most ``interviews_per_day``, keeping its order.

    Of every way to cut it, the one with the lowest ``days + EXTRA_DAYS_PER_FLAG * flagged days``, and
    among those the shortest total walk. With no flagged day possible that is the fewest days.

    ``max_days`` keeps it to the field days there are, even at the price of a flagged day. When the
    households cannot fit in that many days at all, it is ignored: the caller sees too many days."""
    t = {**THRESHOLDS, **(thresholds or {})}
    cap = max(1, int(t["interviews_per_day"]))
    pts = [_pt(r) for r in ordered]
    n = len(ordered)
    spans = {}
    for j in range(1, n + 1):
        for i in range(max(0, j - cap), j):
            m = day_measures(pts[i:j], j - i, t)
            spans[i, j] = (1 + (EXTRA_DAYS_PER_FLAG if m["status"] == "flag" else 0), m["route_km"])
    limit = n if max_days is None or int(max_days) * cap < n else min(n, int(max_days))
    # best[d][j] = (cost, km, where the last day starts) for the first j households in exactly d days.
    best: list[dict[int, tuple[float, float, int]]] = [{0: (0.0, 0.0, 0)}]
    for d in range(1, limit + 1):
        row = {}
        for (i, j), (cost, km) in spans.items():
            before = best[d - 1].get(i)
            if before is None:
                continue
            option = (before[0] + cost, round(before[1] + km, 6), i)
            if j not in row or option < row[j]:
                row[j] = option
        best.append(row)
    if not n:
        return []
    d = min((d for d in range(1, limit + 1) if n in best[d]), key=lambda d: best[d][n][:2])
    out, j = [], n
    while j:
        i = best[d][j][2]
        out.append(ordered[i:j])
        j, d = i, d - 1
    return out[::-1]


def _same(a, b) -> bool:
    from connect_labs.microplans.followup.recurring import same_person

    return same_person(a, b)


def _keep_apart(groups: list[list[dict]], names: list[str]):
    """Take each row out of the hands of the person named on it (``enumerator``), in place: swapped
    with the nearest household of someone else's that they may visit, so nobody's load changes; when
    there is none to swap, it goes to whoever has the fewest."""
    if len(set(names)) < 2:
        return
    groups.extend([] for _ in range(len(names) - len(groups)))
    for i, name in enumerate(names):
        for row in [r for r in groups[i] if _same(r.get("enumerator"), name)]:
            others = [j for j in range(len(names)) if not _same(names[j], name)]
            swaps = [
                (haversine_km(_pt(row), _pt(r)), r["id"], j)
                for j in others
                for r in groups[j]
                if not _same(r.get("enumerator"), name)
            ]
            groups[i].remove(row)
            if swaps:
                _km, other_id, j = min(swaps)
                other = next(r for r in groups[j] if r["id"] == other_id)
                groups[j].remove(other)
                groups[i].append(other)
            else:
                j = min(others, key=lambda j: (len(groups[j]), j))
            groups[j].append(row)


def plan_batch(
    rows: list[dict],
    enumerators: list[str],
    *,
    thresholds: dict | None = None,
    max_days: int | None = None,
    keep_apart: bool = False,
) -> dict:
    """Assign ``rows`` (``id, lat, lon``) to ``enumerators`` and cut each one's route into days.

    Returns ``{assignments: [{household_id, enumerator, day, order}], days: [{enumerator, day,
    households, route_km, max_hop_km, hours, flags, status, path}], enumerators: [{enumerator,
    households, days, route_km}], thresholds}``. ``day`` is 1-based within the batch. ``max_days`` is
    the field days each enumerator has for it (``cut_days``). ``keep_apart`` never gives a row to the
    person named on it (``enumerator``), as long as there is someone else."""
    t = {**THRESHOLDS, **(thresholds or {})}
    names = [str(e) for e in enumerators if str(e)] or ["enumerator-1"]
    groups = territories(rows, len(names))
    if keep_apart:
        _keep_apart(groups, names)
    assignments, days, summary = [], [], []
    for name, members in zip(names, groups):
        ordered = tour(members)
        total_km, n_days = 0.0, 0
        for day, chunk in enumerate(cut_days(ordered, t, max_days), start=1):
            n_days = day
            pts = [_pt(r) for r in chunk]
            m = day_measures(pts, len(chunk), t)
            total_km += m["route_km"]
            days.append(
                {
                    "enumerator": name,
                    "day": day,
                    "households": [r["id"] for r in chunk],
                    **m,
                    "path": [[round(p[1], 6), round(p[0], 6)] for p in pts],
                }
            )
            for order, r in enumerate(chunk, start=1):
                assignments.append({"household_id": r["id"], "enumerator": name, "day": day, "order": order})
        summary.append(
            {"enumerator": name, "households": len(ordered), "days": n_days, "route_km": round(total_km, 2)}
        )
    return {
        "assignments": sorted(assignments, key=lambda a: a["household_id"]),
        "days": days,
        "enumerators": summary,
        "thresholds": t,
        "threshold_source": THRESHOLD_SOURCE,
        "flagged_days": sum(1 for d in days if d["status"] == "flag"),
        "review_days": sum(1 for d in days if d["status"] == "review"),
    }


def assign_backchecks(bc_rows: list[dict], backcheckers: list[str], *, thresholds: dict | None = None) -> dict:
    """Back checks (``id, lat, lon, enumerator``) to the back-check team, by proximity, never to the
    enumerator who made the interview. Same shape as ``plan_batch``, plus ``conflicts``: the ones where
    that could not be avoided, because the team has nobody else."""
    names = [str(b) for b in backcheckers if str(b)] or ["backchecker-1"]
    plan = plan_batch(bc_rows, names, thresholds=thresholds, keep_apart=True)
    by_id = {r["id"]: r for r in bc_rows}
    plan["conflicts"] = [
        a["household_id"]
        for a in plan["assignments"]
        if _same(by_id[a["household_id"]].get("enumerator"), a["enumerator"])
    ]
    return plan


# --- what actually happened ----------------------------------------------------------------------


def actual_days(visits: list[dict], thresholds: dict | None = None) -> list[dict]:
    """Each enumerator-day's walk as the GPS points recorded it, in visit order."""
    by_day = defaultdict(list)
    for v in visits:
        if v.get("lat") is None or v.get("lon") is None or not v.get("visited_at"):
            continue
        by_day[(v.get("enumerator") or "", str(v["visited_at"])[:10])].append(v)
    out = []
    for (enumerator, date), items in sorted(by_day.items()):
        items.sort(key=lambda v: str(v.get("started_at") or v["visited_at"]))
        pts = [(float(v["lat"]), float(v["lon"])) for v in items]
        m = day_measures(pts, len(items), thresholds)
        out.append(
            {
                "enumerator": enumerator,
                "date": date,
                "visits": len(items),
                **m,
                "path": [[round(p[1], 6), round(p[0], 6)] for p in pts],
            }
        )
    return out
