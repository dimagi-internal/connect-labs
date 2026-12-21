"""Build a country's `PlaceIndex` from the boundary resolver, and keep it.

The index holds the same areas the map draws: the levels the resolver offers for
the country, each from the source the map would use, with the same identity
(``key``), so a place ticked in a list and one clicked on the map are one place.

A source may not say what an area is inside (Overture's finest level, some
curated layers). Those parents are worked out from the outlines, once, when the
index is built; an area that still has none is kept and shown by itself.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Iterable

from django.core.cache import cache

from connect_labs.microplans.core import boundaries, iso, overture
from connect_labs.microplans.core.admin_boundaries import (
    LEVEL_LOCALITY,
    TWIN_LEVELS,
    LabsAdminBoundarySource,
    _parent_name_from_extra,
    _provider_rank,
    get_resolver,
    position,
    provider_twins,
    with_position,
)
from connect_labs.microplans.core.place_aliases import ALIASES
from connect_labs.microplans.core.place_names import (
    SEARCH_LIMIT,
    Countries,
    Place,
    PlaceIndex,
    core,
    match_text,
    norm,
)

logger = logging.getLogger(__name__)

#: Building a country's index can take many seconds, and `_signature` already changes with its boundaries.
CACHE_SECONDS = 60 * 60 * 24 * 30
#: `prepare` builds a list again at this age: `_signature` does not see an area moved to another parent.
REBUILD_SECONDS = 60 * 60 * 24 * 7
KEY_VERSION = 2
#: Outlines used only to find an area's parent: ~500 m is enough for a point well inside it.
PARENT_TOLERANCE = 0.005
_OVERTURE_SUBTYPES = {1: "region", 2: "county", 3: "locality"}
#: Built indexes kept in this process, so typing in the search box does not unpack one per key press,
#: each with when it was read: after a day it is read again, so a rebuilt list reaches every process.
_MEMORY: dict[str, tuple[float, PlaceIndex]] = {}
_MEMORY_SIZE = 6
_MEMORY_SECONDS = 60 * 60 * 24


def countries() -> Countries:
    return Countries(iso.all_countries())


def _signature(iso3: str) -> str:
    """Changes when the country's curated boundaries or the Overture release do."""
    from django.db.models import Count, Max

    from connect_labs.labs.admin_boundaries.models import AdminBoundary

    row = AdminBoundary.objects.filter(iso_code=iso3).aggregate(n=Count("id"), last=Max("id"))
    return f"places:v{KEY_VERSION}:{iso3}:{row['n']}:{row['last'] or 0}:{overture.active_release()}"


def country_index(country: str) -> PlaceIndex | None:
    """The country's places, or None for a code that is not a country.

    ``index.complete`` is False when a source could not be read just now, so some levels
    are missing rather than absent: a caller that must tell "no regions" from "regions
    not read" (`solicitations/reach.py`) checks it. Only complete lists are cached or held.
    """
    iso3 = iso.to_alpha3(country or "")
    if not iso3:
        return None
    key = _signature(iso3)
    held = _MEMORY.get(key)
    if held is not None and time.monotonic() - held[0] < _MEMORY_SECONDS:
        return held[1]
    places = cache.get(key)
    complete = True
    if places is None:
        places, _, complete = _build(iso3, key)
    index = PlaceIndex(iso3, iso.country_name(iso3) or iso3, places)
    index.complete = complete
    if places and complete:
        _MEMORY.pop(key, None)
        while len(_MEMORY) >= _MEMORY_SIZE:
            _MEMORY.pop(next(iter(_MEMORY)))
        _MEMORY[key] = (time.monotonic(), index)
    return index


def _build(iso3: str, key: str) -> tuple[list[Place], bool, bool]:
    """The country's places read from their sources, whether they were kept, and whether every source was read."""
    places, complete = _load(iso3)
    if not (complete and places):  # a source outage is not the country's answer for a month
        return places, False, complete
    cache.set(key, places, CACHE_SECONDS)
    # The cache hides its own errors, so a write can fail quietly and leave last week's list there.
    kept = cache.get(key) == places
    if kept:
        cache.set(_recent(key), True, REBUILD_SECONDS)
    return places, kept, complete


def _recent(key: str) -> str:
    """Held while the list under `key` is younger than `REBUILD_SECONDS`."""
    return f"{key}:recent"


def prepare(country: str) -> str:
    """Have the country's places ready before anyone asks: "ready" (they were), "built", or
    "failed" (nothing new was kept). A list is built again each week while the old one still
    answers, so a correction to the boundaries reaches it and nobody waits for that either."""
    iso3 = iso.to_alpha3(country or "")
    if not iso3:
        return "failed"
    key = _signature(iso3)
    if cache.has_key(_recent(key)) and cache.has_key(key):
        return "ready"
    return "built" if _build(iso3, key)[1] else "failed"


def _load(iso3: str) -> tuple[list[Place], bool]:
    """Every area at the levels the picker offers, and whether every level could be read."""
    resolver = get_resolver()
    complete = True
    above: list[Place] = []
    out: list[Place] = []
    replaced: dict[str, str] = {}  # a dropped provider twin -> the area kept for it
    for level in [lvl for lvl in resolver.levels_for(iso3) if lvl <= LEVEL_LOCALITY]:
        source = resolver.source_for(iso3, level)
        try:
            if isinstance(source, LabsAdminBoundarySource):
                rows = _labs_rows(source, iso3, level, replaced)
            else:
                rows = _overture_rows(iso3, level)
        except Exception:  # noqa: BLE001 -- one level's outage must not hide the others
            logger.exception("place index: could not read %s level %s", iso3, level)
            complete = False
            continue
        known = {p.key for p in above}
        by_region = {p.region: p.key for p in above if p.source == "overture" and p.region}
        for p, _rank in rows:
            p.parent = replaced.get(p.parent, p.parent)
            if p.parent not in known:
                p.parent = by_region.get(p.region, "") if p.source == "overture" and level == 2 else ""
        if above:
            _find_parents([p for p, _ in rows if not p.parent], above)
        above = _one_per_place(rows, replaced)
        out.extend(above)
    return out, complete


def _labs_rows(
    source: LabsAdminBoundarySource, iso3: str, level: int, replaced: dict[str, str]
) -> list[tuple[Place, int]]:
    qs = source._scoped(source._model().objects.filter(iso_code=iso3, admin_level=level)).order_by("name")
    fields = ["boundary_id", "name", "name_local", "parent_boundary_id", "extra", "source"]
    if level in TWIN_LEVELS:
        qs = with_position(qs)
        fields += ["_area", "_centre"]
    found = [r for r in qs.values(*fields) if r["name"]]
    rows = [
        (
            Place(
                key=r["boundary_id"],
                name=r["name"],
                level=level,
                source=source.name,
                country=iso3,
                region=r["boundary_id"],
                ref={"boundary_id": r["boundary_id"]},
                parent=r["parent_boundary_id"] or "",
                # A region's is its country, which the path already starts with.
                parent_name=_parent_name_from_extra(r["extra"]) if level > 1 else "",
                other_names=(r["name_local"],) if r["name_local"] else (),
            ),
            _provider_rank(r["source"]),
        )
        for r in found
    ]
    if level not in TWIN_LEVELS:
        return rows
    twins = provider_twins((r["boundary_id"], level, r["source"], *position(r)) for r in found)
    return _without_twins(rows, twins, replaced)


def _without_twins(rows: list[tuple[Place, int]], twins: dict, replaced: dict[str, str]) -> list[tuple[Place, int]]:
    """The areas kept, each also found by the name the other provider gives it."""
    by_key = {p.key: p for p, _ in rows}
    for gone, kept in twins.items():
        replaced[gone] = kept
        theirs, ours = by_key[gone], by_key[kept]
        ours.parent = ours.parent or theirs.parent
        held = {norm(n) for n in (ours.name, *ours.other_names)}
        ours.other_names += tuple(n for n in (theirs.name, *theirs.other_names) if norm(n) not in held)
    return [(p, rank) for p, rank in rows if p.key not in twins]


def _overture_rows(iso3: str, level: int) -> list[tuple[Place, int]]:
    alpha2, subtype = iso.to_alpha2(iso3), _OVERTURE_SUBTYPES[level]
    rows = boundaries.list_admin_areas(alpha2, subtype=subtype, limit=boundaries.MAX_LAYER_ROWS)
    out = {}
    for r in rows:
        region = r.get("region") or ""
        # The identity the map layer gives the same area (OvertureBoundarySource.list_in_bbox).
        key = f"{subtype}:{region}:{r['name']}"
        ref = {"boundary_id": key, "alpha2": alpha2, "subtype": subtype, "region": region}
        out.setdefault(key, Place(key, r["name"], level, "overture", iso3, region=region, ref=ref))
    return [(p, 0) for p in out.values()]


def _one_per_place(rows: list[tuple[Place, int]], replaced: dict[str, str]) -> list[Place]:
    """One area per name and parent: the merged curated view holds some wards once per provider.

    The preferred provider's is kept, as on the map, and what pointed at the other one
    now points at it. Two areas of one name under different parents are two places."""
    best: dict[tuple, tuple[Place, int]] = {}
    for p, rank in rows:
        # What a region is inside is its country, which only some providers say.
        what = (norm(p.name), (p.parent or norm(p.parent_name)) if p.level > 1 else "")
        held = best.get(what)
        if held is None:
            best[what] = (p, rank)
        elif rank < held[1]:
            replaced[held[0].key] = p.key
            best[what] = (p, rank)
        elif rank > held[1]:
            replaced[p.key] = held[0].key
        else:
            # One provider, twice: two real areas it gives the same name and parent.
            best[(*what, p.key)] = (p, rank)
    return [p for p, _ in best.values()]


def _find_parents(orphans: list[Place], above: list[Place]) -> None:
    """Give each area the one above that contains a point inside it."""
    if not orphans:
        return
    try:
        from shapely import STRtree

        outlines = _outlines(above)
        points = {key: geom.representative_point() for key, geom in _outlines(orphans).items()}
        if not outlines or not points:
            return
        parents = list(outlines)
        tree = STRtree([outlines[k] for k in parents])
        for p in orphans:
            point = points.get(p.key)
            if point is None:
                continue
            hits = sorted(int(i) for i in tree.query(point, predicate="within"))
            if hits:
                p.parent = parents[hits[0]]
    except Exception:  # noqa: BLE001 -- without a parent the area is still found by name
        logger.exception("place index: could not place %d areas in their parents", len(orphans))


def _outlines(places: list[Place]) -> dict:
    """``{key: outline}`` for areas of one level, whichever source each is from."""
    from shapely import from_wkb
    from shapely.geometry import shape

    from connect_labs.labs.admin_boundaries.models import AdminBoundary

    out = {}
    labs = [p.key for p in places if p.source != "overture"]
    for i in range(0, len(labs), 500):
        for key, geom in AdminBoundary.objects.filter(boundary_id__in=labs[i : i + 500]).values_list(
            "boundary_id", "geometry"
        ):
            out[key] = from_wkb(bytes(geom.simplify(PARENT_TOLERANCE, preserve_topology=True).wkb)).buffer(0)
    theirs = [p for p in places if p.source == "overture"]
    if theirs:
        wanted = {p.key for p in theirs}
        subtype = _OVERTURE_SUBTYPES[theirs[0].level]
        for r in boundaries.country_layer(iso.to_alpha2(theirs[0].country), (subtype,), PARENT_TOLERANCE):
            key = f"{subtype}:{r.get('region') or ''}:{r['name']}"
            if key in wanted and r.get("geometry"):
                out.setdefault(key, shape(r["geometry"]).buffer(0))
    return {k: g for k, g in out.items() if not g.is_empty}


# -- what the picker asks ------------------------------------------------------------


def search_places(q: str, country: str = "", limit: int = SEARCH_LIMIT) -> list[dict]:
    """Places at every level for the search box.

    Countries by name everywhere; areas in ``country`` first, when one is known; then
    areas in the countries labs holds curated boundaries for (Overture can only be
    read a country at a time), which the caller says next to the results.
    """
    q = (q or "").strip()[:100]
    if len(norm(q)) < 2:
        return []
    everywhere = countries()
    found = [{**p.descriptor(), "path": "", "also": ""} for p in everywhere.search(q)[:5]]
    index = country_index(country) if country else None
    places = index.search(q, limit) if index is not None else []
    if len(places) < limit:
        # The country in view is only a guess when it comes from the map: what is elsewhere follows it.
        here = index.country if index is not None else ""
        places += [p for p in _search_curated(q, everywhere, limit) if p["country"] != here]
    # An area typed in full comes before a country that only starts the same.
    exact = [p for p in places if norm(p["name"]) == norm(q) or p.get("also") or p.get("group")]
    rest = [p for p in places if p not in exact]
    return (exact + found + rest)[:limit]


def _search_curated(q: str, everywhere: Countries, limit: int) -> list[dict]:
    from connect_labs.labs.admin_boundaries.models import AdminBoundary

    out: list[dict] = []
    for iso3, aliases in ALIASES.items():
        if any(norm(n) == norm(q) for a in aliases for n in a.names):
            index = country_index(iso3)
            out += [r for r in index.search(q, 3) if r.get("group") or r.get("also")] if index else []
    taken = {r["key"] for r in out}
    resolver = get_resolver()
    sources: dict[tuple[str, int], object] = {}
    best: dict[tuple, tuple[int, dict]] = {}
    ranked = []
    rows = AdminBoundary.objects.filter(name__icontains=q, admin_level__gte=1, admin_level__lte=LEVEL_LOCALITY)
    # Shallow levels first, so a common ward name cannot crowd a state of that name out of the cut.
    rows = rows.order_by("admin_level", "name").values(
        "iso_code", "admin_level", "name", "boundary_id", "extra", "source"
    )
    for r in rows[:300]:
        where = (r["iso_code"], r["admin_level"])
        if where not in sources:
            sources[where] = resolver.source_for(*where)
        source = sources[where]
        # Only the layer the map draws there: another provider's twin would not match a click.
        if not isinstance(source, LabsAdminBoundarySource) or (source.db_source and source.db_source != r["source"]):
            continue
        if r["boundary_id"] in taken:
            continue
        # One per place, the preferred provider's. They list what it is inside in either order, some with
        # the country; for a region that is all they can say.
        chain = _parent_name_from_extra(r["extra"]).split(" › ")
        country = norm(everywhere.name(r["iso_code"]))
        inside = frozenset(norm(n) for n in chain) - {"", country} if r["admin_level"] > 1 else frozenset()
        what = (*where, norm(r["name"]), inside)
        rank = _provider_rank(r["source"])
        if what not in best or rank < best[what][0]:
            best[what] = (rank, r)
    for (*where, name, inside), (rank, r) in best.items():
        # A provider that does not say where its areas are: a preferred one has this name, with its place.
        if not inside and any(k[:3] == (*where, name) and v[0] < rank for k, v in best.items()):
            continue
        country = everywhere.name(r["iso_code"])
        chain = _parent_name_from_extra(r["extra"]).split(" › ")
        parent_name = " › ".join(n for n in chain if n and norm(n) != norm(country))
        source = sources[(r["iso_code"], r["admin_level"])]
        place = Place(
            key=r["boundary_id"],
            name=r["name"],
            level=r["admin_level"],
            source=source.name,
            country=r["iso_code"],
            region=r["boundary_id"],
            ref={"boundary_id": r["boundary_id"]},
            parent_name=parent_name,
        )
        path = " › ".join(x for x in (country, parent_name) if x)
        name = norm(place.name)
        rank = 0 if name == norm(q) or core(name) == core(q) else 1 if name.startswith(norm(q)) else 2
        ranked.append((rank, place.level, name, place.key, {**place.descriptor(), "path": path, "also": ""}))
    ranked.sort(key=lambda t: t[:4])
    return (out + [t[-1] for t in ranked])[:limit]


def place_tree(country: str) -> dict | None:
    """The country's regions and districts for the checklist, or None for a code that is not a country."""
    index = country_index(country)
    if index is None:
        return None
    whole = countries().place(index.country)
    return {"country": whole.descriptor(), **index.tree()}


def match_list(text: str, country: str = "", also: Iterable[str] = ()) -> dict:
    """Read a pasted list of places (`place_names.match_text`)."""
    home = iso.to_alpha3(country or "") or ""
    return match_text(text, countries=countries(), load=country_index, country=home, also=also)
