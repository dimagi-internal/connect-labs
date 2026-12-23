"""Grouping algorithms — cells → work-area groups.

Phase 1 of the two-phase planning pipeline:

    cells  →  [GROUPING]  →  work-area groups  →  [ASSIGNMENT]  →  CHWs

Grouping is the operation of clumping work-area cells into CHW-walkable
territories. It is *spatially-aware* (cell geometry matters) and *load-aware*
(building counts matter), but is independent of *who* (which CHW) walks each
group — that's Phase 2 (assignment.py).

Strategies
----------
- ``bbox``           — quick row/col bucketing of centroids over the cells' bbox.
                       Fast, deterministic, no adjacency check, no building cap.
                       Useful as a placeholder + as a stress test.
- ``bfs_adjacency``  — port of Connect GIS's WorkAreaGrouper. BFS from each
                       unvisited seed cell, walking to adjacent neighbours
                       (shared boundary OR within ``buffer_distance_m``), greedy
                       admit until the cluster's building total would exceed
                       ``target_buildings``. Spatially contiguous + capped load.
                       Distances computed in EPSG:3857 (approximate metres).

                       A second pass then tops up any resulting group under
                       ``min_buildings`` — see ``_top_up_undersized_clusters``.
- ``barrier_aware``  — the SAME BFS as ``bfs_adjacency`` (including the top-up
                       pass), but a link between two cells is dropped when the
                       segment between them crosses a major road / river /
                       railway, so a cluster's border stops at the barrier while
                       it keeps growing in every other direction. Barriers
                       absent → identical to ``bfs_adjacency``.
- ``balanced``       — exactly ``n_groups`` groups with near-equal expected visits,
                       one per worker. Cuts the plan in two again and again, each
                       time along the straight line that divides the visits fairly
                       and, among those, runs through the widest empty land. No
                       building cap and no adjacency promise: a far settlement joins
                       the group on its side of the line.

The grouping operation mutates the ``work_area_group`` field on each work area
in place; nothing else changes (counts, CHW assignment, status all unaffected).

Building-count knobs (bfs_adjacency + barrier_aware), added 2026-07
--------------------------------------------------------------------
Phase-1 BFS clustering aims for ``target_buildings`` per group (this is the
field that used to be called ``max_buildings`` — see the backward-compat note
on ``GroupingConfig.from_payload``). A hard cap alone tends to strand small
"remainder" groups — e.g. a village's last 10-20% of cells, split off into
their own tiny group once the cap is hit. A post-clustering pass fixes this:
any group under ``min_buildings`` merges into (or steals cells from) its
nearest eligible neighbour — see ``_top_up_undersized_clusters`` for the full
algorithm. ``max_buildings`` (the new hard ceiling) and ``max_reach_m`` (the
top-up pass's own search radius, independent of ``buffer_distance_m``) bound
how far this can go. ``min_buildings=0`` (the default) disables the whole pass,
so existing plans/callers that don't set it behave exactly as before.

Shape-sanity loop, added 2026-07
----------------------------------
The top-up pass above is deliberately allowed to reach across genuinely empty
terrain (its whole point, for sparse rural areas) — but that can leave the
merged-in piece geometrically disconnected from the rest of its new WAG, or
mostly-but-not-fully boxed in by a different one. After top-up runs once,
three always-on fixes are iterated together to a fixed point (each can expose
new work for the others): ``_absorb_enclosed_clusters`` (a cluster 100% boxed
in by ONE other cluster), ``_reassign_isolated_pieces_touching_other_wags`` (a
piece disconnected from its own WAG's main body that ALSO touches a different
WAG — touching only open terrain is fine and left alone), and
``_reassign_dominated_cells`` (more strictly-orthogonal neighbours from other
WAGs combined than from its own — even split across several different WAGs,
none individually a majority — with no full enclosure). The first two override
``max_buildings`` — there is no better option for a landlocked or
stranded-next-to-another-WAG piece; the third still respects it, a softer
preference rather than a structural necessity. Priority, in order: hitting
``target_buildings`` exactly is sacrificed first; walkability and not
fragmenting into tiny/stray groups wins.

Final mop-up, added 2026-07
----------------------------
Two more passes run once each, after the shape-sanity loop above has settled,
neither iterated back into it:

  1. ``_reassign_isolated_wa_to_nearest_wag`` — a work area with NO neighbours
     at all within ``buffer_distance_m`` (a true geographic island, left as
     its own phase-1 singleton) can still end up inside some WAG via the
     min_buildings top-up pass reaching across a real gap — but top-up picks
     whichever undersized WAG needs the cells, not necessarily the truly
     closest one. This pass re-homes every such island to whichever WAG is
     actually nearest to it, as long as that WAG has room under
     ``max_buildings`` — happily exceeding ``target_buildings`` to do so,
     since for a lone stranded cell "which WAG is it a short walk from" beats
     "which WAG is under its target."
  2. ``_merge_tiny_wags_into_nearest_wag`` — any WAG left under
     ``TINY_WAG_THRESHOLD`` (an absolute floor, independent of whatever
     ``min_buildings`` is configured) merges wholesale into its single
     nearest other WAG, provided that WAG is still under ``target_buildings``
     and the merge fits under ``max_buildings``. If the nearest WAG is
     already at/over target, the tiny WAG is left stranded rather than
     searched further — better a known small leftover than a merge into
     something increasingly far away.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass

# Connect GIS defaults (microplanning/clustering.py):
#   max_buildings=200, buffer_distance=100 m. We mirror these so a labs plan
#   regrouped with BFS lines up with what Connect's grouper would have done.
DEFAULT_TARGET_SIZE = 30
DEFAULT_TARGET_BUILDINGS = 200
DEFAULT_BUFFER_DISTANCE_M = 100

# Absolute floor for the final tiny-WAG mop-up (see _merge_tiny_wags_into_nearest),
# independent of whatever min_buildings is configured — a WAG this small is a
# planning artifact regardless of the user's own target.
TINY_WAG_THRESHOLD = 50

VALID_STRATEGIES = ("bbox", "bfs_adjacency", "barrier_aware", "balanced")


def _ward_prefix(ward: str | None) -> str:
    """First 3 letters of a ward/area name, uppercased, for a human-guessable
    group-name prefix (e.g. "Kano North" -> "KAN"). Punctuation/spaces are
    dropped before taking the first 3 so short or oddly-formatted names still
    yield a usable prefix. Empty/missing ward -> "" (caller falls back to the
    plain, unprefixed label).

    NOT collision-safe on its own — two different wards can share the same
    first 3 letters (e.g. "Doka" and "Doka Dawa" both -> "DOK"). Labeling a
    batch of multiple wards should go through ``_disambiguated_ward_prefixes``
    instead, which calls this for the natural/preferred prefix and only grows
    it when a real collision would occur."""
    letters = "".join(ch for ch in (ward or "") if ch.isalnum())
    return letters[:3].upper()


def _disambiguated_ward_prefixes(
    wards, ward_lga: dict[str, str] | None = None, preclaimed: set[str] | None = None
) -> dict[str, str]:
    """Map each distinct ward name in ``wards`` to a short, UNIQUE uppercase
    prefix, so two different wards never collide into the same group-name
    prefix — confirmed in real production data: "Doka" and "Doka Dawa" both
    naturally truncate to "DOK", which silently merged their groups' stats
    together downstream (two unrelated ~15km-apart wards' cells sharing one
    label, wildly inflating that "group"'s building count and spread).

    Every ward starts from its natural 3-letter ``_ward_prefix``. Wards are
    considered alphabetically (not first-seen/cluster order, which is an
    arbitrary implementation detail) so which of two colliding names keeps
    the short prefix is stable and predictable. The first ward to claim a
    given prefix keeps it; a LATER ward whose natural prefix is already
    claimed disambiguates in order:

      1. Its own prefix + the first 2 letters of its LGA (``ward_lga``), e.g.
         "Doka Dawa" in Rimin Gado -> "DOKRI" — more meaningful than an
         arbitrary extra letter, since it tells you WHY it's different, not
         just THAT it is. Skipped if ``ward_lga`` wasn't passed, or this
         ward's LGA is empty/has no letters, or that combination is ALSO
         already claimed (e.g. two same-prefix wards in the same LGA).
      2. Growing its own name one letter at a time (e.g. "Doka Dawa" ->
         "DOKA") until unique.
      3. A numeric suffix, once the ward's own full name is exhausted and it
         STILL collides (only possible for genuinely identical letters after
         stripping punctuation) — the last-resort guarantee.

    Empty/missing ward names are skipped entirely — the caller's ``.get(ward,
    "")`` falls back to no prefix, matching ``_ward_prefix``'s own behaviour.

    ``preclaimed`` seeds already-taken codes (e.g. from a precomputed
    nationwide lookup table the caller checked first — see
    ``core.ward_codes.lookup_ward_code``) so this runtime fallback never
    picks a prefix that collides with one of those either."""
    claimed: dict[str, str] = {code: "<preclaimed>" for code in (preclaimed or ())}
    assigned: dict[str, str] = {}
    for ward in sorted({w for w in wards if w}):
        letters = "".join(ch for ch in ward if ch.isalnum()).upper()
        if not letters:
            continue
        prefix = letters[:3]
        if prefix in claimed:
            lga = (ward_lga or {}).get(ward, "")
            lga_letters = "".join(ch for ch in lga if ch.isalnum()).upper()
            lga_candidate = prefix + lga_letters[:2] if lga_letters else None
            if lga_candidate and lga_candidate not in claimed:
                prefix = lga_candidate
            else:
                length = 4
                prefix = letters[:length]
                while prefix in claimed:
                    length += 1
                    if length > len(letters):
                        suffix = 2
                        candidate = f"{letters}{suffix}"
                        while candidate in claimed:
                            suffix += 1
                            candidate = f"{letters}{suffix}"
                        prefix = candidate
                        break
                    prefix = letters[:length]
        claimed[prefix] = ward
        assigned[ward] = prefix
    return assigned


def _group_label(ward: str | None, n) -> str:
    prefix = _ward_prefix(ward)
    return f"{prefix}-group-{n}" if prefix else f"group-{n}"


@dataclass
class GroupingConfig:
    strategy: str = "bfs_adjacency"  # default mirrors Connect GIS
    # bbox-only:
    target_size: int = DEFAULT_TARGET_SIZE  # ~cells per super-grid bucket
    # bfs_adjacency + barrier_aware — phase-1 clustering:
    target_buildings: int = DEFAULT_TARGET_BUILDINGS
    buffer_distance_m: int = DEFAULT_BUFFER_DISTANCE_M
    # bfs_adjacency + barrier_aware — phase-2 top-up for undersized groups.
    # min_buildings=0 (the default) disables the whole pass. max_buildings/
    # max_reach_m of None resolve to target_buildings/buffer_distance_m (no
    # headroom) via the effective_* properties below — so leaving these unset
    # reproduces the pre-2026-07 behaviour exactly.
    max_buildings: int | None = None
    min_buildings: int = 0
    max_reach_m: float | None = None
    # balanced only, and required there: how many groups to make (one per worker).
    n_groups: int | None = None

    @property
    def effective_max_buildings(self) -> int:
        return self.max_buildings if self.max_buildings is not None else self.target_buildings

    @property
    def effective_max_reach_m(self) -> float:
        return self.max_reach_m if self.max_reach_m is not None else float(self.buffer_distance_m)

    @classmethod
    def from_payload(cls, d: dict) -> GroupingConfig:
        strategy = d.get("strategy", "bfs_adjacency")
        if strategy not in VALID_STRATEGIES:
            raise ValueError(f"unknown grouping strategy: {strategy!r} (one of {VALID_STRATEGIES})")
        # "max_buildings" was this field's name before the 2026-07 target/max/min
        # split — a payload carrying it WITHOUT "target_buildings" is old-format
        # (a plan saved before this change, or a caller that hasn't updated), so
        # treat it as target_buildings, exactly what it always meant. A payload
        # from the updated UI sends both keys explicitly, so this fallback never
        # fires for new data.
        target_buildings = max(1, int(d.get("target_buildings", d.get("max_buildings", DEFAULT_TARGET_BUILDINGS))))
        raw_max = d.get("max_buildings")
        max_buildings = max(target_buildings, int(raw_max)) if raw_max is not None else None
        raw_reach = d.get("max_reach_m")
        max_reach_m = max(0.0, float(raw_reach)) if raw_reach is not None else None
        raw_groups = d.get("n_groups")
        n_groups = int(raw_groups) if raw_groups not in (None, "") else None
        if strategy == "balanced" and (n_groups is None or n_groups < 1):
            raise ValueError("the balanced strategy needs n_groups: how many groups to make (at least 1)")
        return cls(
            strategy=strategy,
            n_groups=n_groups,
            target_size=max(1, int(d.get("target_size", DEFAULT_TARGET_SIZE))),
            target_buildings=target_buildings,
            buffer_distance_m=max(0, int(d.get("buffer_distance_m", DEFAULT_BUFFER_DISTANCE_M))),
            max_buildings=max_buildings,
            min_buildings=max(0, int(d.get("min_buildings", 0))),
            max_reach_m=max_reach_m,
        )


def group_work_areas(work_areas: list[dict], config: GroupingConfig, barriers=None) -> list[dict]:
    """Apply ``config.strategy`` to ``work_areas`` in place. Returns the same list.

    ``barriers`` (a shapely geometry of road/rail/water lines, WGS84) is used only by
    the ``barrier_aware`` strategy; when it's None/empty that strategy falls back to
    plain adjacency clustering so it never produces worse groups than today."""
    if not work_areas:
        return work_areas
    if config.strategy == "bbox":
        return _bbox_bucket(work_areas, config.target_size)
    if config.strategy == "balanced":
        return _balanced(work_areas, config.n_groups or 1)
    if config.strategy in ("barrier_aware", "bfs_adjacency"):
        useful = None
        if config.strategy == "barrier_aware":
            # Same algorithm as walkable clusters, but a cluster's border stops at a
            # barrier. None/empty barriers → identical to plain walkable clusters.
            useful = barriers if (barriers is not None and not getattr(barriers, "is_empty", True)) else None
        return _bfs_adjacency(
            work_areas,
            config.target_buildings,
            config.buffer_distance_m,
            useful,
            min_buildings=config.min_buildings,
            max_buildings=config.effective_max_buildings,
            max_reach_m=config.effective_max_reach_m,
        )
    raise ValueError(f"unknown grouping strategy: {config.strategy!r}")


# ---- bbox bucket -------------------------------------------------------------


def _bbox_bucket(work_areas: list[dict], target_size: int) -> list[dict]:
    """Tile the cells' bbox into a sqrt(N/target_size)-side super-grid by centroid.
    Group label = ``{WARD-prefix-}group-N``, prefixed with the first 3 letters of
    the work area's own ward (see ``_ward_prefix``) so the name hints which ward
    it belongs to. ``N`` restarts at 1 for each distinct ward — see
    ``_ward_numbered_labels``.

    No spatial adjacency check, no building-balance — purely positional.
    """
    n = len(work_areas)
    grid_n = max(1, math.ceil(math.sqrt(n / max(1, target_size))))
    centroids = [w["centroid"] for w in work_areas]
    lons = [c[0] for c in centroids]
    lats = [c[1] for c in centroids]
    lon_min, lon_max = min(lons), max(lons)
    lat_min, lat_max = min(lats), max(lats)
    lon_span = max(lon_max - lon_min, 1e-9)
    lat_span = max(lat_max - lat_min, 1e-9)
    bucket_keys = []
    ward_lga: dict[str, str] = {}
    ward_state: dict[str, str] = {}
    for w, (lon, lat) in zip(work_areas, centroids):
        i = min(grid_n - 1, int((lat - lat_min) / lat_span * grid_n))
        j = min(grid_n - 1, int((lon - lon_min) / lon_span * grid_n))
        props = w.get("properties") or {}
        ward = props.get("ward") or ""
        if ward and ward not in ward_lga:
            ward_lga[ward] = props.get("lga") or ""
            ward_state[ward] = props.get("state") or ""
        bucket_keys.append((ward, i * grid_n + j))
    labels = _ward_numbered_labels(bucket_keys, ward_lga, ward_state)
    for w, key in zip(work_areas, bucket_keys):
        w["work_area_group"] = labels[key]
    return work_areas


# ---- balanced: N groups of near-equal expected visits --------------------------

_BALANCED_ANGLES = range(0, 180, 15)
# How far either side of the fair cut to look for empty land, in work areas.
_BALANCED_SEARCH = 6
# An imbalance up to this share of one group's visits costs nothing; past it, balance
# outweighs any gap (gaps count only up to the 1.2 km cap).
_BALANCED_SLACK = 0.12
_BALANCED_GAP_CAP_KM = 1.2
_BALANCED_WEIGHT = 9


def _balanced_loads(work_areas: list[dict]) -> list[float]:
    """What is shared out: expected visits, else buildings, else the areas themselves."""
    for key in ("expected_visit_count", "building_count"):
        loads = [float(w.get(key) or 0) for w in work_areas]
        if sum(loads) > 0:
            return loads
    return [1.0] * len(work_areas)


def _balanced(work_areas: list[dict], n_groups: int) -> list[dict]:
    """``n_groups`` groups of near-equal load (one per work area if there are fewer)."""
    loads = _balanced_loads(work_areas)
    lat0 = math.radians(sum(w["centroid"][1] for w in work_areas) / len(work_areas))
    kx, ky = 111.32 * math.cos(lat0), 110.57
    xy = [(w["centroid"][0] * kx, w["centroid"][1] * ky) for w in work_areas]

    def cut(members: list[int], n: int) -> list[list[int]]:
        if n == 1:
            return [members]
        a = n // 2
        total = sum(loads[i] for i in members)
        # A part with no load left is shared out by number of work areas.
        load = {i: loads[i] if total else 1.0 for i in members}
        total = total or float(len(members))
        fair = total * a / n
        best = None
        for angle in _BALANCED_ANGLES:
            c, s = math.cos(math.radians(angle)), math.sin(math.radians(angle))
            order = sorted(members, key=lambda i: (xy[i][0] * c + xy[i][1] * s, i))
            before = [0.0]
            for i in order:
                before.append(before[-1] + load[i])
            # Each side must keep at least one work area per group it still has to make.
            low, high = a, len(order) - (n - a)
            at = min(range(low, high + 1), key=lambda j: abs(before[j] - fair))
            for j in range(max(low, at - _BALANCED_SEARCH), min(high, at + _BALANCED_SEARCH) + 1):
                (x1, y1), (x0, y0) = xy[order[j]], xy[order[j - 1]]
                gap = (x1 - x0) * c + (y1 - y0) * s
                off = abs(before[j] - fair) / total * n
                score = min(gap, _BALANCED_GAP_CAP_KM) - _BALANCED_WEIGHT * max(0.0, off - _BALANCED_SLACK)
                if best is None or score > best[0]:
                    best = (score, order[:j], order[j:])
        return cut(best[1], a) + cut(best[2], n - a)

    parts = cut(list(range(len(work_areas))), min(max(1, n_groups), len(work_areas)))
    keys, ward_lga, ward_state = [], {}, {}
    for number, part in enumerate(parts):
        # A group may cross a ward border; it is named after the ward with most of its load.
        share: dict[str, float] = {}
        for i in part:
            props = work_areas[i].get("properties") or {}
            ward = props.get("ward") or ""
            share[ward] = share.get(ward, 0) + loads[i]
            if ward and ward not in ward_lga:
                ward_lga[ward], ward_state[ward] = props.get("lga") or "", props.get("state") or ""
        keys.append((max(share, key=lambda w: (share[w], w)), number))
    labels = _ward_numbered_labels(keys, ward_lga, ward_state)
    for key, part in zip(keys, parts):
        for i in part:
            work_areas[i]["work_area_group"] = labels[key]
    return work_areas


def _ward_numbered_labels(
    keys: list[tuple[str, object]],
    ward_lga: dict[str, str] | None = None,
    ward_state: dict[str, str] | None = None,
) -> dict[tuple[str, object], str]:
    """Assign each distinct ``(ward, bucket)`` key a label ``{WARD-}group-N``, where
    ``N`` restarts at 1 for every distinct ward (first-seen order) — so two wards'
    groups don't share a running count (``KAN-group-1, KAN-group-2, MAD-group-1``,
    not ``..., MAD-group-3``).

    Ward PREFIXES are resolved once up front, per distinct ward in ``keys``:
    first a lookup against the precomputed nationwide ``core.ward_codes``
    table (when ``ward_state`` is passed, so state+LGA+ward can be matched)
    — a hit is guaranteed unique nationally, not just within this batch, so
    it's used as-is. Any ward that misses the table (not in the reference
    data, or the plan's own recorded ward/LGA spelling doesn't match GRID3's
    canonical one — e.g. a local annotation like "Galinja (non-RCT)") falls
    back to ``_disambiguated_ward_prefixes`` over the miss-ward set,
    seeded with every code the table lookups already claimed so the runtime
    fallback can't collide with those either. Without ``ward_state`` (or for
    every miss), this is exactly the prior behaviour — two different wards
    whose names happen to share the same first 3 letters (e.g. "Doka" /
    "Doka Dawa", both naturally "DOK") never end up with colliding label
    strings; ``ward_lga`` lets a real collision disambiguate via the LGA
    first (more meaningful than an arbitrary extra letter) before falling
    back to growing the ward's own name."""
    from connect_labs.microplans.core.ward_codes import lookup_ward_code

    distinct_wards = {key[0] for key in keys if key[0]}
    prefixes: dict[str, str] = {}
    preclaimed: set[str] = set()
    misses = []
    for ward in distinct_wards:
        state = (ward_state or {}).get(ward, "")
        code = lookup_ward_code(state, (ward_lga or {}).get(ward, ""), ward) if state else None
        if code:
            prefixes[ward] = code
            preclaimed.add(code)
        else:
            misses.append(ward)
    if misses:
        prefixes.update(_disambiguated_ward_prefixes(misses, ward_lga, preclaimed))
    counters: dict[str, int] = {}
    labels: dict[tuple[str, object], str] = {}
    for key in keys:
        if key in labels:
            continue
        ward = key[0]
        counters[ward] = counters.get(ward, 0) + 1
        prefix = prefixes.get(ward, "")
        n = counters[ward]
        labels[key] = f"{prefix}-group-{n}" if prefix else f"group-{n}"
    return labels


# ---- BFS adjacency (port of Connect GIS WorkAreaGrouper) ---------------------


def _bfs_adjacency(
    work_areas: list[dict],
    target_buildings: int,
    buffer_distance_m: int,
    barriers=None,
    *,
    min_buildings: int = 0,
    max_buildings: int | None = None,
    max_reach_m: float | None = None,
) -> list[dict]:
    """Cluster cells via BFS over a buffer-thickened adjacency graph, capped by
    total building count per cluster, then top up any undersized result.

    Mirrors the production algorithm at
    ``dimagi/commcare-connect/commcare_connect/microplanning/clustering.py``.
    Adjacency check uses EPSG:3857 (Web Mercator) for an approximate metres-
    distance; this is what Connect uses and the same caveats apply (Mercator is
    not equidistant — buffer_distance_m is approximate near the equator).

    ``barriers`` (a shapely geometry of road/rail/water lines in WGS84) is the ONLY
    difference between "walkable clusters" (barriers=None) and "barrier-aware
    clusters": when set, a link between two cells is dropped if the segment between
    their centroids crosses a barrier, so a cluster stops growing across a major
    road/river/railway but keeps growing in every other direction. Everything else —
    seeding, BFS, the building cap — is identical, so walkable clusters behave exactly
    as before. The same barrier test also gates the top-up pass below.

    ``min_buildings``/``max_buildings``/``max_reach_m`` drive the post-clustering
    top-up pass (see ``_top_up_undersized_clusters``); ``min_buildings<=0`` (the
    default) disables it, reproducing the pre-2026-07 behaviour exactly."""
    from pyproj import Transformer
    from shapely import get_dimensions
    from shapely.errors import ShapelyError
    from shapely.geometry import LineString, shape
    from shapely.ops import transform as shp_transform
    from shapely.prepared import prep
    from shapely.strtree import STRtree

    fwd = Transformer.from_crs("EPSG:4326", "EPSG:3857", always_xy=True)
    geoms_3857: dict[str, object] = {}
    cents_3857: dict[str, tuple] = {}
    skipped: list[dict] = []
    for w in work_areas:
        g = w.get("geometry")
        if not g:
            skipped.append(w)
            continue
        try:
            shp = shp_transform(fwd.transform, shape(g))
            if shp.is_empty:
                raise ValueError("empty geometry")
            geoms_3857[w["id"]] = shp
            cents_3857[w["id"]] = (shp.centroid.x, shp.centroid.y)
        except (ShapelyError, ValueError, TypeError):
            skipped.append(w)

    if not geoms_3857:
        # No geometries to cluster — fall back to bbox so every cell still gets a label.
        return _bbox_bucket(work_areas, DEFAULT_TARGET_SIZE)

    # Barrier lines in 3857 (prepared for fast repeated crossing tests). None → the
    # plain walkable-clusters behaviour.
    barriers_3857 = None
    if barriers is not None and not getattr(barriers, "is_empty", True):
        try:
            barriers_3857 = prep(shp_transform(fwd.transform, barriers))
        except (ShapelyError, ValueError, TypeError):
            barriers_3857 = None

    # ---- adjacency graph ----
    wa_ids = list(geoms_3857.keys())
    geoms_list = [geoms_3857[wid] for wid in wa_ids]
    tree = STRtree(geoms_list)
    adjacency: dict[str, set] = {wid: set() for wid in wa_ids}
    distances: dict[tuple, float] = {}

    for wid, geom in geoms_3857.items():
        for idx in tree.query(geom.buffer(buffer_distance_m), predicate="intersects"):
            neighbour = wa_ids[idx]
            if neighbour == wid or neighbour in adjacency[wid]:
                continue
            other = geoms_3857[neighbour]
            shared = geom.intersection(other)
            dist = geom.distance(other)
            # Connect's rule: connected if they share an edge OR are within buffer.
            if not (get_dimensions(shared) >= 1 or dist <= buffer_distance_m):
                continue
            # Barrier-aware: don't link two cells if getting between them crosses a
            # major road / river / railway — the cluster's border is defined there.
            if barriers_3857 is not None and barriers_3857.intersects(
                LineString([cents_3857[wid], cents_3857[neighbour]])
            ):
                continue
            adjacency[wid].add(neighbour)
            adjacency[neighbour].add(wid)
            distances[_pair(wid, neighbour)] = dist
    # Order each cell's neighbours by distance, so BFS tends to walk the closest first.
    for wid in adjacency:
        adjacency[wid] = sorted(adjacency[wid], key=lambda n: distances.get(_pair(wid, n), float("inf")))

    # ---- deterministic seed order (mirror Connect: sort by centroid x asc, y desc) ----
    by_id = {w["id"]: w for w in work_areas if w["id"] in geoms_3857}
    sorted_ids = sorted(
        by_id.keys(),
        key=lambda wid: (by_id[wid]["centroid"][0], -by_id[wid]["centroid"][1]),
    )

    # ---- BFS clusters ----
    unvisited = set(by_id.keys())
    clusters: list[list[str]] = []
    for seed in sorted_ids:
        if seed not in unvisited:
            continue
        cluster = _bfs_single_cluster(seed, unvisited, adjacency, by_id, target_buildings)
        if not cluster:
            # A single oversized cell still gets its own group (Connect's behaviour).
            cluster = [seed]
            unvisited.discard(seed)
        clusters.append(cluster)

    # ---- Always-on: dissolve any cluster fully enclosed by exactly one other
    # cluster — a work area landlocked inside a single other group's territory
    # (every one of its neighbours belongs to that one group) should never stay
    # its own separate group, regardless of size or whether the min_buildings
    # top-up pass below is even enabled. ----
    enclosed_fixed = _absorb_enclosed_clusters([(c[0], c) for c in clusters], adjacency, geoms_3857)
    clusters = [cells for _seed, cells in enclosed_fixed]

    # ---- Phase 2 (optional): top up any cluster under min_buildings by merging/
    # stealing from a nearby neighbour, before labels are assigned. ----
    resolved_max = max_buildings if max_buildings is not None else target_buildings
    resolved_reach = max_reach_m if max_reach_m is not None else float(buffer_distance_m)
    clusters_with_seed = _top_up_undersized_clusters(
        clusters,
        by_id,
        geoms_3857,
        cents_3857,
        adjacency,
        tree,
        wa_ids,
        min_buildings,
        resolved_max,
        resolved_reach,
        barriers_3857,
    )

    # ---- Always-on shape-sanity loop, run to a fixed point. The top-up pass
    # above is allowed to reach across genuinely empty terrain (its whole
    # point, for sparse rural areas) — but that can leave the merged-in piece
    # geometrically disconnected from the rest of its new WAG, and each of the
    # fixes below can expose new work for the others (e.g. dissolving an
    # enclave can suddenly leave some other cell dominated), so they're
    # iterated together rather than run once in a fixed order:
    #
    #   1. _absorb_enclosed_clusters   — a cluster 100% boxed in by ONE other.
    #   2. _reassign_isolated_pieces   — a piece disconnected from its own
    #      WAG's main body that ALSO touches (edge or corner) a different
    #      WAG — the "gap-reached piece happens to land next to someone
    #      else's territory" artifact. A disconnected piece touching only
    #      open terrain is left alone (that's the whole point of reaching
    #      across a real gap) — only touching another WAG is the problem.
    #   3. _reassign_dominated_cells   — strictly-orthogonal neighbours from
    #      OTHER WAGs combined outnumber those from its OWN, even split
    #      across several different WAGs with no single majority, and even
    #      without full enclosure.
    #
    # (1) and (2) override max_buildings — a landlocked or stranded-next-to-
    # another-WAG piece has no better option. (3) still respects it — it's a
    # softer preference, not a structural necessity. This ordering matches
    # priority: exact target_buildings is the first thing sacrificed;
    # walkability and not fragmenting into tiny/stray groups wins.
    for _round in range(10):
        before = frozenset(frozenset(cells) for _seed, cells in clusters_with_seed)
        clusters_with_seed = _absorb_enclosed_clusters(clusters_with_seed, adjacency, geoms_3857)
        clusters_with_seed = _reassign_isolated_pieces_touching_other_wags(
            clusters_with_seed, by_id, geoms_3857, wa_ids, tree, resolved_max, barriers_3857
        )
        clusters_with_seed = _reassign_dominated_cells(
            clusters_with_seed, by_id, geoms_3857, wa_ids, tree, resolved_max, barriers_3857
        )
        after = frozenset(frozenset(cells) for _seed, cells in clusters_with_seed)
        if before == after:
            break

    # ---- Final mop-up, each run once (not iterated back into the loop above).
    # Both are bounded by the SAME resolved_reach as the top-up pass — a lone
    # island or a tiny leftover WAG should only reach as far as min_buildings's
    # own max_reach_m already allows, never arbitrarily far (two small, genuinely
    # separate villages a country apart must never merge just because both
    # happen to be small):
    #   1. a truly isolated work area (no neighbours at all, not just none in its
    #      own WAG) re-homes to whichever WAG is actually nearest, over max_buildings
    #      headroom rather than wherever the top-up pass happened to place it.
    #   2. any WAG still under TINY_WAG_THRESHOLD merges into its nearest other WAG,
    #      if that WAG has room under both target_buildings and max_buildings.
    clusters_with_seed = _reassign_isolated_wa_to_nearest_wag(
        clusters_with_seed, by_id, geoms_3857, wa_ids, adjacency, tree, resolved_max, resolved_reach, barriers_3857
    )
    clusters_with_seed = _merge_tiny_wags_into_nearest_wag(
        clusters_with_seed,
        by_id,
        geoms_3857,
        wa_ids,
        tree,
        target_buildings,
        resolved_max,
        resolved_reach,
        barriers_3857,
    )

    # ---- assign labels ("{WARD-prefix-}group-N", N restarting at 1 per ward — see
    # _ward_numbered_labels). Prefix comes from each cluster's SURVIVING seed's ward
    # (the bigger/established cluster's own original seed when two clusters merge in
    # the top-up pass above) — one label per cluster (mirrors Connect's own
    # WorkAreaGroup.ward, which is stamped from the first row seen with a given group
    # name; see CONNECT_IMPORT_CONTRACT.md) ----
    cluster_keys = []
    ward_lga: dict[str, str] = {}
    ward_state: dict[str, str] = {}
    for i, (seed, _cells) in enumerate(clusters_with_seed):
        props = by_id[seed].get("properties") or {}
        ward = props.get("ward") or ""
        if ward and ward not in ward_lga:
            ward_lga[ward] = props.get("lga") or ""
            ward_state[ward] = props.get("state") or ""
        cluster_keys.append((ward, i))
    labels = _ward_numbered_labels(cluster_keys, ward_lga, ward_state)
    for key, (_seed, cells) in zip(cluster_keys, clusters_with_seed):
        label = labels[key]
        for wid in cells:
            by_id[wid]["work_area_group"] = label
    # Any cells without geometry get a sentinel so they're not silently swept under
    # the last real group — still ward-prefixed per cell (no shared cluster to derive
    # a single label from).
    for w in skipped:
        ward = (w.get("properties") or {}).get("ward")
        w["work_area_group"] = _group_label(ward, "no-geometry")
    return work_areas


def _bfs_single_cluster(
    seed: str,
    unvisited: set,
    adjacency: dict[str, list[str]],
    by_id: dict[str, dict],
    target_buildings: int,
) -> list[str]:
    cluster: list[str] = []
    total = 0
    queue = deque([seed])
    seen = {seed}
    while queue:
        current = queue.popleft()
        if current not in unvisited:
            continue
        b = int(by_id[current].get("building_count", 0))
        if total + b > target_buildings:
            seen.discard(current)
            continue
        cluster.append(current)
        unvisited.discard(current)
        total += b
        for neighbour in adjacency.get(current, []):
            if neighbour in unvisited and neighbour not in seen:
                queue.append(neighbour)
                seen.add(neighbour)
    return cluster


# ---- Always-on: dissolve fully-enclosed clusters -----------------------------


def _absorb_enclosed_clusters(
    clusters_with_seed: list[tuple[str, list[str]]],
    adjacency: dict[str, list[str]],
    geoms_3857: dict[str, object],
) -> list[tuple[str, list[str]]]:
    """Merge any cluster that geometrically FILLS A HOLE in another cluster's
    territory into it — i.e. every side of it is boxed in by that one other
    cluster, with no exposed edge to open/unclaimed terrain or a third group.
    Runs unconditionally (independent of min_buildings/max_buildings) since
    there is no other valid destination for a landlocked cluster; the
    alternative is a WAG map where a lone work area (or a few) sits stranded
    inside another group's territory.

    Takes/returns the same ``[(seed_cell_id, [cell_ids...]), ...]`` shape as
    ``_top_up_undersized_clusters`` so it can run both BEFORE that pass (fixing
    enclosures already present in phase-1's raw output) and AFTER it (the
    top-up pass's own reach-based merges can unify what were separate
    surrounding clusters into one, newly exposing an enclosure that wasn't
    visible before they merged — see the call sites in ``_bfs_adjacency``).

    Being adjacent to only ONE other cluster ("touches exactly one neighbour")
    is NOT enough on its own — that's also true of any ordinary small WAG that
    simply borders a bigger one along one edge while facing open land on its
    other sides, which must NOT be force-merged. The real, precise test is
    geometric: does the union of the OTHER cluster's cells have an interior
    hole, and does this cluster's own union sit inside that hole? A simple
    edge-cell (or a leftover row sitting next to a village) never creates a
    hole in anything, so it correctly doesn't qualify — only a work area (or
    small group of them) truly boxed in on every side does. The adjacency graph
    (which already excludes edges dropped across a barrier) is used only as a
    cheap prefilter for which pairs are even worth the geometric check.

    The geometry is naturally asymmetric — a solid cluster with no interior
    hole can never be "filled into" by anything, so the direction is already
    determined by which side actually has the hole; no size-based tie-break is
    needed (unlike the top-up merge/steal pass above, where "touches only one
    neighbour" genuinely is symmetric).

    Repeats until stable: resolving one enclave can expose another (an enclave
    inside what was itself an enclave), each resolution shrinks the cluster
    count by one, so this always terminates."""
    if len(clusters_with_seed) < 2:
        return clusters_with_seed

    from shapely.geometry import Polygon
    from shapely.ops import unary_union

    def fills_a_hole(inner_cells: list[str], outer_cells: list[str]) -> bool:
        inner_geom = unary_union([geoms_3857[w] for w in inner_cells])
        outer_geom = unary_union([geoms_3857[w] for w in outer_cells])
        polys = outer_geom.geoms if hasattr(outer_geom, "geoms") else [outer_geom]
        for poly in polys:
            for interior in poly.interiors:
                if Polygon(interior).buffer(1e-6).contains(inner_geom):
                    return True
        return False

    active: dict[int, list[str]] = {}
    seeds: dict[int, str] = {}
    cell_owner: dict[str, int] = {}
    for cid, (seed, cells) in enumerate(clusters_with_seed):
        active[cid] = list(cells)
        seeds[cid] = seed
        for w in cells:
            cell_owner[w] = cid

    changed = True
    while changed and len(active) > 1:
        changed = False
        for cid in list(active.keys()):
            if cid not in active:
                continue  # already absorbed earlier this pass
            cells = active[cid]
            neighbour_owners = {
                cell_owner[nb]
                for c in cells
                for nb in adjacency.get(c, [])
                if nb in cell_owner and cell_owner[nb] != cid
            }
            if len(neighbour_owners) != 1:
                continue
            (other_id,) = neighbour_owners
            if not fills_a_hole(cells, active[other_id]):
                continue  # only touches one neighbour, but isn't actually boxed in
            # The surrounding cluster's own identity survives as the seed.
            active[other_id] = active[other_id] + cells
            for w in cells:
                cell_owner[w] = other_id
            del active[cid]
            del seeds[cid]
            changed = True
    return [(seeds[cid], active[cid]) for cid in active]


# ---- Phase-2 top-up: fix undersized clusters (#26) ----------------------------


def _top_up_undersized_clusters(
    clusters: list[list[str]],
    by_id: dict[str, dict],
    geoms_3857: dict[str, object],
    cents_3857: dict[str, tuple],
    adjacency: dict[str, set],
    tree,
    wa_ids: list[str],
    min_buildings: int,
    max_buildings: int,
    max_reach_m: float,
    barriers_3857=None,
) -> list[tuple[str, list[str]]]:
    """Any cluster under ``min_buildings`` merges into (or steals cells from) its
    nearest eligible neighbour:

    1. Find the nearest cross-cluster cell pair within ``max_reach_m`` (independent
       of the ``buffer_distance_m`` used for phase-1 clustering), skipping any pair
       whose connecting segment crosses a barrier under ``barrier_aware``, OR — when
       the pair isn't already graph-adjacent — crosses a cell belonging to a THIRD
       cluster (reaching across genuinely empty terrain is fine; reaching across
       another group's already-claimed territory is not, since that would leave that
       group's cells sitting in the gap between two pieces of the merged group).
    2. If the two clusters' combined total fits under ``max_buildings``, merge them
       whole — the bigger/established cluster's own seed survives as the merged
       group's identity (so its ward-prefixed label doesn't change).
    3. If a whole merge would breach ``max_buildings``, and the nearest pair is
       already graph-adjacent (a real phase-1 edge, not just within max_reach_m),
       steal cells from that donor one at a time — closest-to-recipient first —
       until the recipient reaches ``min_buildings``. A cell is only taken if (a)
       the donor would stay at/above its OWN ``min_buildings``, and (b) the donor's
       remaining cells stay one connected piece (checked by re-running reachability
       over the existing adjacency graph). Non-adjacent candidates can only be used
       via a whole merge — stealing across a gap would leave the recipient with a
       hole, defeating the point of a "walkable" group.
    4. If a donor is exhausted (hit its own floor, or has no more safely-removable
       cells) and the recipient is still short, move to the next-nearest eligible
       donor. No eligible donor at all (within reach, or under the ceiling) →
       leave the cluster standalone, however small.

    Returns ``[(seed_cell_id, [cell_ids...]), ...]`` — the seed identifies which
    cluster's ward a merged group's label is anchored to. Mutates nothing passed
    in; ``clusters`` itself is read-only here."""
    if min_buildings <= 0 or len(clusters) < 2:
        return [(cluster[0], cluster) for cluster in clusters]

    from shapely.geometry import LineString

    def building_count(wid: str) -> int:
        return int(by_id[wid].get("building_count", 0))

    active: dict[int, dict] = {}
    cell_owner: dict[str, int] = {}
    for cid, cluster in enumerate(clusters):
        active[cid] = {
            "cells": set(cluster),
            "seed": cluster[0],
            "total": sum(building_count(w) for w in cluster),
        }
        for w in cluster:
            cell_owner[w] = cid

    def crosses_barrier(a: str, b: str) -> bool:
        if barriers_3857 is None:
            return False
        return barriers_3857.intersects(LineString([cents_3857[a], cents_3857[b]]))

    def is_connected(cell_set: set) -> bool:
        if len(cell_set) <= 1:
            return True
        start = next(iter(cell_set))
        seen = {start}
        stack = [start]
        while stack:
            cur = stack.pop()
            for nb in adjacency.get(cur, []):
                if nb in cell_set and nb not in seen:
                    seen.add(nb)
                    stack.append(nb)
        return len(seen) == len(cell_set)

    def crosses_other_cluster(a: str, b: str, allowed: set) -> bool:
        """True if the straight line between two cells passes through a cell owned
        by a cluster OTHER than the two under consideration (`allowed`). Reaching
        across genuinely empty/unclaimed space (sparse terrain) is fine — reaching
        across a THIRD group's already-claimed territory is not: it would leave
        that group's cells sitting in the gap between two pieces of the merged
        group, which is exactly the "another WAG runs in between" artifact this
        guards against."""
        line = LineString([cents_3857[a], cents_3857[b]])
        for idx in tree.query(line, predicate="intersects"):
            wid2 = wa_ids[idx]
            if wid2 in (a, b):
                continue
            owner = cell_owner.get(wid2)
            if owner is not None and owner not in allowed:
                return True
        return False

    def nearest_donor(recipient_id: int, exclude: set):
        """Nearest (donor_id, is_adjacent) across max_reach_m, or None. A candidate
        reached only via the wider search (not a real phase-1 edge) is skipped if
        the straight line to it crosses a third cluster's cells — see
        crosses_other_cluster."""
        rec = active[recipient_id]
        best = None  # (dist, donor_id, is_adjacent)
        # Sorted (not raw set/hash) order so an exact distance tie always
        # resolves to the same donor across runs, not whichever the current
        # process's string-hash randomization happens to visit first.
        for wid in sorted(rec["cells"]):
            geom = geoms_3857[wid]
            for idx in tree.query(geom.buffer(max_reach_m), predicate="intersects"):
                nb = wa_ids[idx]
                if nb == wid or nb not in cell_owner:
                    continue
                donor_id = cell_owner[nb]
                if donor_id == recipient_id or donor_id in exclude:
                    continue
                dist = geom.distance(geoms_3857[nb])
                if dist > max_reach_m or crosses_barrier(wid, nb):
                    continue
                is_adjacent = nb in adjacency.get(wid, [])
                if not is_adjacent and crosses_other_cluster(wid, nb, {recipient_id, donor_id}):
                    continue
                if best is None or (dist, donor_id) < (best[0], best[1]):
                    best = (dist, donor_id, is_adjacent)
        return best[1:] if best else None

    def has_safe_link(cell: str, recipient_cells: set) -> bool:
        return any(nb in recipient_cells and not crosses_barrier(cell, nb) for nb in adjacency.get(cell, []))

    # Smallest-first, deterministic tie-break by original seed id.
    order = sorted(active.keys(), key=lambda cid: (active[cid]["total"], active[cid]["seed"]))

    for recipient_id in order:
        if recipient_id not in active:
            continue  # already absorbed as someone else's donor
        exhausted: set[int] = set()
        while active[recipient_id]["total"] < min_buildings:
            found = nearest_donor(recipient_id, exhausted)
            if found is None:
                break
            donor_id, is_adjacent = found
            recipient = active[recipient_id]
            donor = active[donor_id]
            combined = recipient["total"] + donor["total"]
            if combined <= max_buildings:
                # Whole merge — the bigger/established cluster's seed survives.
                if donor["total"] >= recipient["total"]:
                    recipient["seed"] = donor["seed"]
                recipient["cells"] |= donor["cells"]
                recipient["total"] = combined
                for w in donor["cells"]:
                    cell_owner[w] = recipient_id
                del active[donor_id]
                continue
            if not is_adjacent:
                # Only reachable via the wider max_reach_m search, not touching —
                # stealing would leave a gap, and whole-merge just failed on size.
                exhausted.add(donor_id)
                continue
            # ---- steal cells from this donor, closest-to-recipient first ----
            took_any = False
            while recipient["total"] < min_buildings:
                # sorted(): donor["cells"] is a set — iterate deterministically so
                # an exact distance tie always picks the same cell across runs.
                boundary = [c for c in sorted(donor["cells"]) if has_safe_link(c, recipient["cells"])]
                if not boundary:
                    break
                boundary.sort(
                    key=lambda c: (min(geoms_3857[c].distance(geoms_3857[r]) for r in recipient["cells"]), c)
                )
                took = False
                for c in boundary:
                    b = building_count(c)
                    if donor["total"] - b < min_buildings:
                        continue
                    remaining = donor["cells"] - {c}
                    if not is_connected(remaining):
                        continue
                    donor["cells"].discard(c)
                    donor["total"] -= b
                    recipient["cells"].add(c)
                    recipient["total"] += b
                    cell_owner[c] = recipient_id
                    took = took_any = True
                    break
                if not took:
                    break
            if not donor["cells"]:
                del active[donor_id]
            if not took_any or recipient["total"] < min_buildings:
                exhausted.add(donor_id)

    return [(rec["seed"], sorted(rec["cells"])) for rec in active.values()]


# ---- Always-on: fix locally-dominated cells ----------------------------------


def _reassign_dominated_cells(
    clusters_with_seed: list[tuple[str, list[str]]],
    by_id: dict[str, dict],
    geoms_3857: dict[str, object],
    wa_ids: list[str],
    tree,
    max_buildings: int,
    barriers_3857=None,
) -> list[tuple[str, list[str]]]:
    """A work area whose STRICTLY orthogonal neighbours (a real shared
    boundary edge — not just within the adjacency buffer, and independent of
    whatever buffer_distance_m is configured) include MORE from OTHER WAGs
    (combined, regardless of how many different WAGs they're split across)
    than from its OWN WAG is locally outnumbered — even without a single
    other WAG holding a 3+ majority, and even without full enclosure (see
    _absorb_enclosed_clusters for that stricter case). Move it to whichever
    other WAG it borders the most, as long as: (a) doing so doesn't push the
    receiving group over max_buildings, and (b) the move doesn't leave it
    still outnumbered — i.e. after moving, the cell's new "own" count
    (neighbours in its new WAG) must be AT LEAST its new "foreign" count
    (every WAG it borders that isn't the new one, including its OLD one). A
    resulting tie is allowed through (moving from 1-own/3-foreign split
    2-and-1 across two other WAGs to a 2-own/2-foreign tie is a genuine
    improvement, and a tie is itself a stable rest state this function never
    re-flags) — only a move that would still leave it a strict minority is
    rejected. Requiring at least parity — not just picking the least-bad
    option — is what stops a cell at a symmetric meeting point of 3+ WAGs
    (nowhere it could move would ever reach parity) from endlessly flipping
    between neighbours each round.

    Runs unconditionally, AFTER the min_buildings top-up pass — that pass's
    own reach-based merges (deliberately allowed to bridge real sparse gaps,
    per the original min_buildings design) are the likely source of an
    outnumbered-but-not-enclosed cell in denser layouts, where a generous
    max_reach_m spans several WAG-widths rather than one genuine gap. Phase-1
    clustering alone can also produce this on its own, independent of the
    top-up pass being enabled at all.

    Iterates to a fixed point (bounded — moving one cell can change the count
    for its own neighbours, so a change can ripple, but each round processes
    every cell once and a plan-sized number of rounds is always enough)."""
    if len(clusters_with_seed) < 2:
        return clusters_with_seed

    from shapely import get_dimensions
    from shapely.geometry import LineString

    def building_count(wid: str) -> int:
        return int(by_id[wid].get("building_count", 0))

    def crosses_barrier(a: str, b: str) -> bool:
        if barriers_3857 is None:
            return False
        return barriers_3857.intersects(
            LineString([geoms_3857[a].centroid.coords[0], geoms_3857[b].centroid.coords[0]])
        )

    # Strict edge-adjacency: a real shared boundary segment (dimension >= 1 —
    # touching along a line, not just at a corner point), independent of
    # buffer_distance_m entirely, so this rule means the same thing regardless
    # of whatever adjacency buffer happens to be configured.
    edge_adjacency: dict[str, list[str]] = {wid: [] for wid in wa_ids}
    for wid in wa_ids:
        geom = geoms_3857[wid]
        for idx in tree.query(geom, predicate="intersects"):
            nb = wa_ids[idx]
            if nb == wid:
                continue
            if get_dimensions(geom.intersection(geoms_3857[nb])) >= 1 and not crosses_barrier(wid, nb):
                edge_adjacency[wid].append(nb)

    active: dict[int, list[str]] = {}
    seeds: dict[int, str] = {}
    cell_owner: dict[str, int] = {}
    for cid, (seed, cells) in enumerate(clusters_with_seed):
        active[cid] = list(cells)
        seeds[cid] = seed
        for w in cells:
            cell_owner[w] = cid

    def total(cid: int) -> int:
        return sum(building_count(w) for w in active[cid])

    changed = True
    rounds = 0
    while changed and rounds < 50:
        changed = False
        rounds += 1
        for wid in list(cell_owner.keys()):
            cid = cell_owner[wid]
            if cid not in active or wid not in active[cid]:
                continue  # already moved earlier this round
            own = 0
            tally: dict[int, int] = {}
            for nb in edge_adjacency.get(wid, []):
                other_cid = cell_owner.get(nb)
                if other_cid is None:
                    continue
                if other_cid == cid:
                    own += 1
                else:
                    tally[other_cid] = tally.get(other_cid, 0) + 1
            foreign_total = sum(tally.values())
            if foreign_total <= own:
                continue  # not outnumbered — leave it alone
            # Deterministic tie-break (lowest cluster id wins a count tie) —
            # matches the same pattern used in the other shape-sanity passes.
            best_cid, best_count = max(tally.items(), key=lambda kv: (kv[1], -kv[0]))
            # The move must actually resolve the imbalance: after moving, the
            # OLD "own" neighbours become foreign too, alongside every other
            # WAG the cell borders that isn't the new one.
            new_own = best_count
            new_foreign = foreign_total - best_count + own
            if new_foreign > new_own:
                continue  # still outnumbered even after moving — leave it
            if total(best_cid) + building_count(wid) > max_buildings:
                continue
            active[cid].remove(wid)
            active[best_cid].append(wid)
            cell_owner[wid] = best_cid
            if seeds[cid] == wid:
                seeds[cid] = active[cid][0] if active[cid] else None
            if not active[cid]:
                del active[cid]
                del seeds[cid]
            changed = True
    return [(seeds[cid], active[cid]) for cid in active]


# ---- Always-on: reassign disconnected pieces that touch another WAG --------


def _reassign_isolated_pieces_touching_other_wags(
    clusters_with_seed: list[tuple[str, list[str]]],
    by_id: dict[str, dict],
    geoms_3857: dict[str, object],
    wa_ids: list[str],
    tree,
    max_buildings: int,
    barriers_3857=None,
) -> list[tuple[str, list[str]]]:
    """Within each WAG, split its cells into connected pieces (linked by
    touching each other — a real shared edge OR just a corner) and leave the
    LARGEST piece alone (the main body — it's expected to touch its literal
    neighbours along an ordinary shared border, which is normal and must not
    trigger anything). Any OTHER (smaller, disconnected-from-the-main-body)
    piece is fine to keep existing under this WAG's label if it only touches
    open/unclaimed terrain — that's the whole point of the min_buildings
    top-up pass being allowed to reach across a genuine gap. But if that
    disconnected piece ALSO touches (edge or corner) a cell from a DIFFERENT
    WAG, it can't stay under its current label — a piece cut off from its own
    group while sitting right against (or diagonally against) another group's
    territory reads as "this actually belongs to whichever WAG it's touching."
    Move the whole piece there (the foreign WAG it touches the most cells of,
    ties broken by cluster id) — UNLESS that would push the receiving WAG over
    ``max_buildings``, in which case the piece is promoted to its own new,
    standalone WAG instead (its own seed, own label) rather than force-merged.

    A small piece overshooting the receiving WAG's ceiling a little is the
    same "modest overshoot beats a stranded piece" trade this whole loop is
    built on — but nothing here previously bounded HOW large a "piece" can
    be, and a real ward's phase-1/top-up output can leave a piece of dozens
    of cells and 100+ buildings disconnected from its main body. Force-merging
    THAT into a neighbour isn't a modest overshoot, it can nearly double the
    receiving WAG's size (confirmed against real production data: a 106-cell,
    322-building piece merged into a already-substantial neighbour, blowing
    past a max_buildings of 180). Standing the piece up as its own WAG fixes
    the disconnection (the actual problem this pass exists to solve) without
    that blowout; if the new WAG ends up small, the later tiny-WAG mop-up
    (which DOES respect max_buildings) gets a fair shot at placing it well.

    Runs unconditionally, iterated together with the other shape-sanity
    passes (see the loop in ``_bfs_adjacency``) — resolving one piece can
    change another WAG's own connectivity, exposing further work."""
    if len(clusters_with_seed) < 2:
        return clusters_with_seed

    from shapely.geometry import LineString

    def building_count(wid: str) -> int:
        return int(by_id[wid].get("building_count", 0))

    def crosses_barrier(a: str, b: str) -> bool:
        if barriers_3857 is None:
            return False
        return barriers_3857.intersects(
            LineString([geoms_3857[a].centroid.coords[0], geoms_3857[b].centroid.coords[0]])
        )

    # "Touches at all" — edge or corner — independent of buffer_distance_m,
    # so a "diagonal" touch counts here even though it wouldn't for the
    # strictly-orthogonal _reassign_dominated_cells above.
    touch_adjacency: dict[str, list[str]] = {wid: [] for wid in wa_ids}
    for wid in wa_ids:
        geom = geoms_3857[wid]
        for idx in tree.query(geom, predicate="intersects"):
            nb = wa_ids[idx]
            if nb != wid and not crosses_barrier(wid, nb):
                touch_adjacency[wid].append(nb)

    active: dict[int, list[str]] = {}
    seeds: dict[int, str] = {}
    cell_owner: dict[str, int] = {}
    for cid, (seed, cells) in enumerate(clusters_with_seed):
        active[cid] = list(cells)
        seeds[cid] = seed
        for w in cells:
            cell_owner[w] = cid
    next_cid = len(clusters_with_seed)  # fresh ids for pieces promoted standalone

    def total(cid: int) -> int:
        return sum(building_count(w) for w in active[cid])

    def connected_pieces(cid: int) -> list[list[str]]:
        # Iterate candidate start cells in SORTED (not raw set/hash) order so the
        # discovered pieces — and therefore which one wins size ties below — are
        # reproducible across runs/processes, not dependent on Python's per-process
        # string-hash randomization (which set() iteration order rides on).
        remaining = set(active[cid])
        pieces = []
        for start in sorted(active[cid]):
            if start not in remaining:
                continue
            piece = []
            stack = [start]
            remaining.discard(start)
            while stack:
                cur = stack.pop()
                piece.append(cur)
                for nb in touch_adjacency.get(cur, []):
                    if nb in remaining:
                        remaining.discard(nb)
                        stack.append(nb)
            pieces.append(piece)
        return pieces

    changed = True
    rounds = 0
    while changed and rounds < 20:
        changed = False
        rounds += 1
        for cid in list(active.keys()):
            if cid not in active or len(active[cid]) <= 1:
                continue
            pieces = connected_pieces(cid)
            if len(pieces) <= 1:
                continue  # this WAG is fully connected internally already
            # Largest first; ties broken by lowest cell id, deterministically
            # (see connected_pieces — this doesn't ride on hash randomization).
            pieces.sort(key=lambda p: (-len(p), min(p)))
            for piece in pieces[1:]:  # every piece except the main body
                tally: dict[int, int] = {}
                for c in piece:
                    for nb in touch_adjacency.get(c, []):
                        other_cid = cell_owner.get(nb)
                        if other_cid is not None and other_cid != cid:
                            tally[other_cid] = tally.get(other_cid, 0) + 1
                if not tally:
                    continue  # touches only open terrain — stays part of cid
                best_cid = max(tally.items(), key=lambda kv: (kv[1], -kv[0]))[0]
                piece_total = sum(building_count(w) for w in piece)
                for w in piece:
                    active[cid].remove(w)
                if total(best_cid) + piece_total <= max_buildings:
                    active[best_cid].extend(piece)
                    for w in piece:
                        cell_owner[w] = best_cid
                else:
                    # Merging would push the receiving WAG well past its ceiling —
                    # stand the piece up as its own WAG instead of force-merging it.
                    new_cid = next_cid
                    next_cid += 1
                    active[new_cid] = sorted(piece)
                    seeds[new_cid] = min(piece)
                    for w in piece:
                        cell_owner[w] = new_cid
                if seeds[cid] in piece:
                    seeds[cid] = active[cid][0] if active[cid] else None
                changed = True
            if not active[cid]:
                del active[cid]
                del seeds[cid]
    return [(seeds[cid], active[cid]) for cid in active]


# ---- Final mop-up: re-home truly isolated work areas -------------------------


def _reassign_isolated_wa_to_nearest_wag(
    clusters_with_seed: list[tuple[str, list[str]]],
    by_id: dict[str, dict],
    geoms_3857: dict[str, object],
    wa_ids: list[str],
    adjacency: dict[str, list],
    tree,
    max_buildings: int,
    max_reach_m: float,
    barriers_3857=None,
) -> list[tuple[str, list[str]]]:
    """A work area with NO neighbours at all within ``buffer_distance_m`` (using
    the SAME phase-1 ``adjacency`` graph BFS clustered over — not touch-adjacency,
    not any other pass's notion of "neighbour") is a true geographic island: it was
    its own phase-1 singleton, and if it ended up inside a WAG at all, that's only
    because the min_buildings top-up pass reached across empty terrain to whichever
    undersized WAG needed cells — not necessarily the WAG actually closest to it.

    Re-homes every such island to whichever WAG is nearest by straight-line distance
    (from the island to the closest cell of that WAG), among WAGs within
    ``max_reach_m`` that also have room under ``max_buildings`` — deliberately
    allowed to exceed ``target_buildings``, since for a lone stranded cell "closest
    walkable WAG" matters more than "under its target." The ``max_reach_m`` bound
    matters just as much: without it, a genuinely remote island with nothing
    actually nearby would get dragged into whichever WAG is merely LEAST far,
    however many kilometres that is. A WAG with no eligible destination within
    reach at all is left exactly where it was.

    Runs once, after the shape-sanity loop has settled — moving an island can't
    change any OTHER island's isolation (islands don't touch anything, by
    definition), so there's nothing here that needs iterating to a fixed point."""
    if len(clusters_with_seed) < 2:
        return clusters_with_seed

    from shapely.geometry import LineString

    def building_count(wid: str) -> int:
        return int(by_id[wid].get("building_count", 0))

    def crosses_barrier(a: str, b: str) -> bool:
        if barriers_3857 is None:
            return False
        return barriers_3857.intersects(
            LineString([geoms_3857[a].centroid.coords[0], geoms_3857[b].centroid.coords[0]])
        )

    active: dict[int, list[str]] = {}
    seeds: dict[int, str] = {}
    cell_owner: dict[str, int] = {}
    for cid, (seed, cells) in enumerate(clusters_with_seed):
        active[cid] = list(cells)
        seeds[cid] = seed
        for w in cells:
            cell_owner[w] = cid

    def total(cid: int) -> int:
        return sum(building_count(w) for w in active[cid])

    # Sorted (not raw set) so processing order — and thus which WAG wins a
    # max_buildings headroom tie — is identical across runs.
    islands = sorted(wid for wid in wa_ids if not adjacency.get(wid))
    for wid in islands:
        cid = cell_owner.get(wid)
        if cid is None or cid not in active or wid not in active[cid]:
            continue  # already moved earlier in this pass
        own_geom = geoms_3857[wid]
        # Only candidates within max_reach_m (via the spatial index, not a scan
        # of the whole dataset), nearest first — the first cell we see
        # belonging to a given WAG is necessarily that WAG's closest cell here.
        candidates = []
        for idx in tree.query(own_geom.buffer(max_reach_m), predicate="intersects"):
            w = wa_ids[idx]
            if w == wid:
                continue
            dist = own_geom.distance(geoms_3857[w])
            if dist > max_reach_m or crosses_barrier(wid, w):
                continue
            candidates.append((dist, w))
        candidates.sort(key=lambda t: (t[0], t[1]))
        seen_wags: set[int] = set()
        best_cid = None
        for _dist, w in candidates:
            other_cid = cell_owner.get(w)
            if other_cid is None or other_cid in seen_wags:
                continue
            seen_wags.add(other_cid)
            headroom_total = total(other_cid) - (building_count(wid) if other_cid == cid else 0)
            if headroom_total + building_count(wid) <= max_buildings:
                best_cid = other_cid
                break
        if best_cid is None or best_cid == cid:
            continue
        active[cid].remove(wid)
        active[best_cid].append(wid)
        cell_owner[wid] = best_cid
        if seeds[cid] == wid:
            seeds[cid] = active[cid][0] if active[cid] else None
        if not active[cid]:
            del active[cid]
            del seeds[cid]
    return [(seeds[cid], active[cid]) for cid in active]


# ---- Final mop-up: merge WAGs left under an absolute tiny-size floor ---------


def _merge_tiny_wags_into_nearest_wag(
    clusters_with_seed: list[tuple[str, list[str]]],
    by_id: dict[str, dict],
    geoms_3857: dict[str, object],
    wa_ids: list[str],
    tree,
    target_buildings: int,
    max_buildings: int,
    max_reach_m: float,
    barriers_3857=None,
) -> list[tuple[str, list[str]]]:
    """Any WAG whose total building count is still under ``TINY_WAG_THRESHOLD`` —
    an absolute floor, independent of whatever ``min_buildings`` the top-up pass
    used — merges wholesale into its single nearest other WAG within
    ``max_reach_m`` (by straight-line distance between the two closest cells), as
    long as that WAG is still under ``target_buildings`` and the merge fits under
    ``max_buildings``. The ``max_reach_m`` bound is what keeps two small but
    genuinely separate WAGs — say, two distinct villages a country apart — from
    merging just because both happen to be small; nothing within reach at all
    behaves exactly like "nearest WAG doesn't qualify" below. If the nearest WAG
    doesn't qualify, the tiny WAG is left exactly where it is rather than
    searched further — a known small leftover beats a merge into whichever WAG
    happens to be next, however far.

    Runs once, last — smallest-total-first, deterministic tie-break by seed id,
    so a merge can only ever make some OTHER WAG bigger, never create a new
    tiny one, meaning there's nothing to iterate to a fixed point here either."""
    if len(clusters_with_seed) < 2:
        return clusters_with_seed

    from shapely.geometry import LineString

    def building_count(wid: str) -> int:
        return int(by_id[wid].get("building_count", 0))

    def crosses_barrier(a: str, b: str) -> bool:
        if barriers_3857 is None:
            return False
        return barriers_3857.intersects(
            LineString([geoms_3857[a].centroid.coords[0], geoms_3857[b].centroid.coords[0]])
        )

    active: dict[int, list[str]] = {}
    seeds: dict[int, str] = {}
    cell_owner: dict[str, int] = {}
    for cid, (seed, cells) in enumerate(clusters_with_seed):
        active[cid] = list(cells)
        seeds[cid] = seed
        for w in cells:
            cell_owner[w] = cid

    def total(cid: int) -> int:
        return sum(building_count(w) for w in active[cid])

    order = sorted(active.keys(), key=lambda cid: (total(cid), seeds[cid]))
    for cid in order:
        if cid not in active or total(cid) >= TINY_WAG_THRESHOLD:
            continue
        best = None  # (dist, other_cid)
        for wid in sorted(active[cid]):
            geom = geoms_3857[wid]
            for idx in tree.query(geom.buffer(max_reach_m), predicate="intersects"):
                other_wid = wa_ids[idx]
                other_cid = cell_owner.get(other_wid)
                if other_cid is None or other_cid == cid or crosses_barrier(wid, other_wid):
                    continue
                dist = geom.distance(geoms_3857[other_wid])
                if dist > max_reach_m:
                    continue
                if best is None or (dist, other_cid) < (best[0], best[1]):
                    best = (dist, other_cid)
        if best is None:
            continue  # nothing reachable within max_reach_m
        _, nearest_cid = best
        if total(nearest_cid) >= target_buildings:
            continue  # nearest is already at/over target — leave it stranded
        if total(nearest_cid) + total(cid) > max_buildings:
            continue
        if total(cid) > total(nearest_cid):
            seeds[nearest_cid] = seeds[cid]
        active[nearest_cid].extend(active[cid])
        for w in active[cid]:
            cell_owner[w] = nearest_cid
        del active[cid]
        del seeds[cid]
    return [(seeds[cid], active[cid]) for cid in active]


def _pair(a: str, b: str) -> tuple:
    return (a, b) if a < b else (b, a)
