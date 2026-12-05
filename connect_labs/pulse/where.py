"""Where we work: proven delivery, aggregated to admin areas.

Answers "where has Connect actually delivered?" at the deepest official admin
level labs holds for each country (ward in Nigeria, district in Somalia, ...).
It uses only visit GPS, the same evidence the night map draws. It never uses
where a partner is based or says it can work: a claim is not proof.

The work is precomputed (``build``) and stored as one ``PulseScalar`` row,
because the point-in-polygon pass over the whole spine is far too slow for a
page request. The page filters the stored payload in the browser.

**Two spines, and what each can say.** ``PulseEvent`` is one row per visit
with its opportunity and partner. Labs has kept those rows since retention was
set to "indefinitely" (``PULSE_EVENT_RETENTION_DAYS=0``, 2026-08-14), so they
cover nearly all history: 2.12M rows against 2.23M services in the grid on
2026-12-03. ``PulseGridCell`` is keyed on (cell, service, program), with no
opportunity; a cell's ``n`` includes every event folded into it. So:

* every held event is an attributed row (opportunity, partner, service);
* a cell contributes only its **remainder**, ``n`` minus the events still held
  that were folded into it: visits whose rows were pruned before retention
  went to indefinite. That remainder is counted by service and program only,
  and the page says what share of services is attributed.

Counting a cell's full ``n`` as well as its held events would double them.

**One source per level per country.** ``AdminBoundary`` holds alternative
tessellations of the same land from several providers. Mixing two inside one
level double-counts, so each (country, level) uses exactly one source, chosen
by ``choose_sources``. Each point is placed at every level independently, so
the levels may come from different providers. That is safe because a level is
never mixed with itself.
"""

from __future__ import annotations

import logging
from collections import Counter, defaultdict

from django.db import connection, transaction
from django.db.models import Count, Q
from django.utils import timezone

from connect_labs.microplans.core import iso as iso_codes
from connect_labs.pulse.normalize import COUNTRY_NAMES, service_label

logger = logging.getLogger(__name__)

SCALAR_KEY = "where_we_work"
GEO_SCALAR_KEY = "where_we_work_geo"

# The level a person means by "the third official level", where that is not
# ADM3. Somalia's district is its second level (regions above it).
TARGET_LEVEL = {"SO": 2}
DEFAULT_TARGET_LEVEL = 3

# Names for the levels, where the team uses a specific word. Everything else is
# "Level N", which is true and cannot be mistaken for a considered label.
LEVEL_NAMES = {
    "NG": ["State", "LGA", "Ward"],
    "ET": ["Region", "Zone", "Woreda"],
    "UG": ["Region", "District", "Sub-county"],
    "KE": ["County", "Sub-county", "Ward"],
    "SO": ["Region", "District", ""],
    "NE": ["Region", "Department", "Commune"],
}

# Which provider wins when a level is loaded from more than one. GRID3 first at
# the third level: it is the operational ward layer the team asked for.
_PREFERENCE = {
    3: ("grid3", "geopode", "hdx", "geoboundaries"),
    2: ("geoboundaries", "geopode", "hdx", "grid3"),
    1: ("geoboundaries", "geopode", "hdx", "grid3"),
}

# Simplification tolerance for the drawn polygons (degrees, ~100 m). The map is
# read at district-to-ward zoom; full-resolution ward outlines are ~10x larger.
SIMPLIFY = 0.001


def target_level(iso2: str) -> int:
    return TARGET_LEVEL.get(iso2, DEFAULT_TARGET_LEVEL)


def level_names(iso2: str) -> list[str]:
    names = LEVEL_NAMES.get(iso2) or []
    return [(names[i] if i < len(names) and names[i] else f"Level {i + 1}") for i in range(3)]


def choose_sources(counts: dict[tuple[str, int, str], int], iso3: str, max_level: int) -> dict[int, str]:
    """Pick one provider per admin level (1..max_level) for one country.

    ``counts`` is {(iso3, level, source): rows}. A level with no rows is left
    out, which is how the caller learns the deepest level it can draw.
    """
    chosen: dict[int, str] = {}
    for level in range(1, max_level + 1):
        present = {src: n for (iso, lvl, src), n in counts.items() if iso == iso3 and lvl == level and n}
        if not present:
            continue
        preferred = [s for s in _PREFERENCE.get(level, ()) if s in present]
        chosen[level] = preferred[0] if preferred else max(present, key=lambda s: (present[s], s))
    return chosen


def area_key(placement: dict[int, tuple[str, str]], deepest: int) -> str | None:
    """The id of the deepest unit a point fell in, or None if it fell in none."""
    unit = placement.get(deepest)
    return unit[0] if unit else None


def parents_by_area(point_placements: list[tuple[dict[int, tuple[str, str]], int]], deepest: int) -> dict:
    """For each deepest-level unit, the name of its level-1 and level-2 parent.

    Taken as the most common parent among the points inside it (weighted by
    services), because the levels are placed independently and a point on a
    border can land in a neighbour's parent.
    """
    votes: dict[str, dict[int, Counter]] = defaultdict(lambda: defaultdict(Counter))
    for placement, weight in point_placements:
        key = area_key(placement, deepest)
        if key is None:
            continue
        for level in range(1, deepest):
            if level in placement:
                votes[key][level][placement[level][1]] += weight
    return {key: {lvl: c.most_common(1)[0][0] for lvl, c in by_level.items() if c} for key, by_level in votes.items()}


def _boundary_counts() -> dict[tuple[str, int, str], int]:
    from connect_labs.labs.admin_boundaries.models import AdminBoundary

    rows = AdminBoundary.objects.filter(admin_level__in=[1, 2, 3]).values("iso_code", "admin_level", "source")
    rows = rows.annotate(n=Count("id"))
    return {(r["iso_code"], r["admin_level"], r["source"]): r["n"] for r in rows}


def _place(iso3: str, level: int, source: str, cells: list[tuple[int, int]]) -> dict[tuple[int, int], tuple[str, str]]:
    """Point-in-polygon for one (country, level, source): cell -> (boundary_id, name)."""
    if not cells:
        return {}
    lats = [c[0] for c in cells]
    lons = [c[1] for c in cells]
    sql = """
        SELECT DISTINCT ON (p.lat_q, p.lon_q) p.lat_q, p.lon_q, b.boundary_id, b.name
        FROM unnest(%s::int[], %s::int[]) AS p(lat_q, lon_q)
        JOIN labs_admin_boundary b
          ON b.iso_code = %s AND b.admin_level = %s AND b.source = %s
         AND ST_Intersects(b.geometry, ST_SetSRID(ST_MakePoint(p.lon_q / 100.0, p.lat_q / 100.0), 4326))
        ORDER BY p.lat_q, p.lon_q, b.boundary_id
    """
    with connection.cursor() as cur:
        cur.execute(sql, [lats, lons, iso3, level, source])
        return {(r[0], r[1]): (r[2], r[3]) for r in cur.fetchall()}


def _geometries(iso3: str, level: int, source: str, ids: list[str]) -> list[dict]:
    if not ids:
        return []
    sql = """
        SELECT boundary_id, ST_AsGeoJSON(ST_SimplifyPreserveTopology(geometry, %s), 5)
        FROM labs_admin_boundary
        WHERE iso_code = %s AND admin_level = %s AND source = %s AND boundary_id = ANY(%s)
    """
    import json

    with connection.cursor() as cur:
        cur.execute(sql, [SIMPLIFY, iso3, level, source, ids])
        return [{"type": "Feature", "id": r[0], "properties": {"id": r[0]}, "geometry": json.loads(r[1])} for r in cur]


def _q(x: float) -> int:
    return int(round(x * 100))


def collect_rows():
    """See ``_collect_rows``; read under one snapshot."""
    # The nightly fold moves rows from events into cells. Reading the two in
    # separate snapshots could catch a visit in neither (or both), so read
    # them in one REPEATABLE READ transaction.
    # Inside a caller's transaction (a test, a shell) the isolation level is
    # already fixed by its first query, so only set it on a fresh one.
    fresh = not connection.in_atomic_block
    with transaction.atomic():
        if fresh:
            with connection.cursor() as cur:
                cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        return _collect_rows()


def _collect_rows():
    """Read the two spines into flat rows keyed by 1/100-degree cell.

    Returns (history, recent):
    history: [(lat_q, lon_q, iso2, service, program_id, remainder, last_ts)], a cell's
             services not covered by a held event: ``n`` minus the held events in its key
             dated within its span (first_ts..last_ts), >= 0. Counting by span rather
             than by ``folded_at`` keeps it right while a full regrid has re-fetched old
             visits that are not folded yet (pulse/regrid.py).
    recent:  [(lat_q, lon_q, iso2, service, program_id, opp_id, n, n, last_ts)], every
             held event, attributed (the count is repeated: counted and attributed)
    Test opportunities are left out of both.
    """
    from connect_labs.pulse.models import PulseEvent, PulseGridCell, PulseOpportunity

    test_opps = set(PulseOpportunity.objects.filter(is_test=True).values_list("opportunity_id", flat=True))
    test_programs = set(
        PulseOpportunity.objects.filter(is_test=True)
        .exclude(program_id=None)
        .values_list("program_id", flat=True)
        .distinct()
    ) - set(
        PulseOpportunity.objects.filter(is_test=False)
        .exclude(program_id=None)
        .values_list("program_id", flat=True)
        .distinct()
    )

    # The fold keys a cell on (lat_q, lon_q, service, program), not country.
    cells = {
        (r["lat_q"], r["lon_q"], r["service_slug"] or "", r["program_id"]): r
        for r in PulseGridCell.objects.values(
            "lat_q", "lon_q", "country", "service_slug", "program_id", "n", "first_ts", "last_ts"
        )
    }
    covered: Counter = Counter()  # cell key -> held events dated within that cell's span

    grouped: dict[tuple, list] = {}
    events = (
        PulseEvent.objects.exclude(lat=None)
        .exclude(lon=None)
        .values("lat", "lon", "country", "service_slug", "program_id", "opportunity_id", "folded_at", "field_ts")
        .iterator(chunk_size=20000)
    )
    for e in events:
        if e["opportunity_id"] in test_opps:
            continue
        key = (
            _q(e["lat"]),
            _q(e["lon"]),
            e["country"] or "",
            e["service_slug"] or "",
            e["program_id"],
            e["opportunity_id"],
        )
        slot = grouped.setdefault(key, [0, 0, None])
        cell = cells.get((key[0], key[1], key[3], key[4]))
        ts = e["field_ts"]
        if (
            cell is not None
            and ts is not None
            and (cell["first_ts"] is None or ts >= cell["first_ts"])
            and (cell["last_ts"] is None or ts <= cell["last_ts"])
        ):
            covered[(key[0], key[1], key[3], key[4])] += 1
        slot[0] += 1
        slot[1] += 1
        if e["field_ts"] and (slot[2] is None or e["field_ts"] > slot[2]):
            slot[2] = e["field_ts"]
    recent = [(*k, v[0], v[1], v[2]) for k, v in grouped.items()]

    history = []
    for key, r in cells.items():
        if r["program_id"] in test_programs:
            continue
        remainder = r["n"] - covered.get(key, 0)
        if remainder > 0:
            history.append((key[0], key[1], r["country"] or "", key[2], key[3], remainder, r["last_ts"]))
    return history, recent


def _date(ts) -> str | None:
    return ts.date().isoformat() if ts else None


def build() -> dict:
    """Compute the payload and store it. Returns a short summary for logs."""
    from connect_labs.pulse.models import PulseOpportunity, PulseOrganization, PulseProgram, PulseScalar

    started = timezone.now()
    history, recent = collect_rows()
    counts = _boundary_counts()

    # Every distinct cell, by country.
    # Only visits are shown. Every one is a visit Connect recorded, with its place,
    # opportunity and LLO: the proof the page promises. The grid's remainder -- counts
    # folded before Labs kept visit rows (2026-08) that no visit Connect still serves
    # accounts for -- is reported, not drawn. A full re-read of Connect (2026-12-05)
    # returned no visits Labs did not already hold, so nothing can tie it to anyone.
    unbacked = sum(r[5] for r in history)
    history = []

    cells_by_country: dict[str, set] = defaultdict(set)
    weight: Counter = Counter()
    for r in history:
        cells_by_country[r[2]].add((r[0], r[1]))
        weight[(r[0], r[1], r[2])] += r[5]
    for r in recent:
        cells_by_country[r[2]].add((r[0], r[1]))
        weight[(r[0], r[1], r[2])] += r[6]

    countries: dict[str, dict] = {}
    cell_area: dict[tuple[int, int], str] = {}
    area_meta: dict[str, dict] = {}
    features: list[dict] = []
    unplaced = 0
    for iso2, cells in cells_by_country.items():
        iso3 = iso_codes.to_alpha3(iso2) if iso2 else None
        cells = sorted(cells)
        if not iso3:
            unplaced += sum(weight[(*c, iso2)] for c in cells)
            continue
        target = target_level(iso2)
        sources = choose_sources(counts, iso3, target)
        if not sources:
            unplaced += sum(weight[(*c, iso2)] for c in cells)
            continue
        deepest = max(sources)
        placed = {level: _place(iso3, level, src, cells) for level, src in sources.items()}
        placements = []
        for c in cells:
            p = {level: placed[level][c] for level in placed if c in placed[level]}
            key = area_key(p, deepest)
            if key is None:
                unplaced += weight[(*c, iso2)]
                continue
            cell_area[(*c, iso2)] = f"{iso2}:{key}"
            placements.append((p, weight[(*c, iso2)]))
        parents = parents_by_area(placements, deepest)
        names = {p[deepest][0]: p[deepest][1] for p, _ in placements}
        for bid, name in names.items():
            par = parents.get(bid, {})
            levels = [par.get(1), par.get(2), None]
            levels[deepest - 1] = name
            area_meta[f"{iso2}:{bid}"] = {"c": iso2, "lv": deepest, "n": levels}
        for f in _geometries(iso3, deepest, sources[deepest], sorted(names)):
            f["id"] = f"{iso2}:{f['id']}"
            f["properties"]["id"] = f["id"]
            features.append(f)
        countries[iso2] = {
            "name": COUNTRY_NAMES.get(iso2) or iso_codes.country_name(iso2) or iso2,
            "target_level": target,
            "level": deepest,
            "level_names": level_names(iso2),
            "sources": {str(k): v for k, v in sources.items()},
        }

    area_ids = sorted(area_meta)
    index = {a: i for i, a in enumerate(area_ids)}

    # rows: [area, service, program, opp|None, n_counted, n_attributed, last_date]
    agg: dict[tuple, list] = {}
    for lat_q, lon_q, c2, svc, pid, n, last in history:
        a = cell_area.get((lat_q, lon_q, c2))
        if a is None:
            continue
        slot = agg.setdefault((index[a], svc, pid, None), [0, 0, None])
        slot[0] += n
        d = _date(last)
        slot[2] = max(filter(None, [slot[2], d]), default=None)
    for lat_q, lon_q, c2, svc, pid, opp, n_counted, n_all, last in recent:
        a = cell_area.get((lat_q, lon_q, c2))
        if a is None:
            continue
        slot = agg.setdefault((index[a], svc, pid, opp), [0, 0, None])
        slot[0] += n_counted
        slot[1] += n_all
        d = _date(last)
        slot[2] = max(filter(None, [slot[2], d]), default=None)
    rows = [
        [*k, *v] for k, v in sorted(agg.items(), key=lambda kv: (kv[0][0], kv[0][1], str(kv[0][2]), str(kv[0][3])))
    ]

    opp_ids = {r[3] for r in rows if r[3] is not None}
    program_ids = {r[2] for r in rows if r[2] is not None}
    opps = {}
    for o in PulseOpportunity.objects.filter(Q(opportunity_id__in=opp_ids) | Q(program_id__in=program_ids)).filter(
        is_test=False
    ):
        opps[str(o.opportunity_id)] = {
            "name": o.name or str(o.opportunity_id),
            "org": o.org_slug,
            "active": bool(o.is_active),
            "end": o.end_date.isoformat() if o.end_date else None,
            "program": o.program_id,
            "service": o.service_slug,
        }
    # A link to the opportunity in Connect, through the program's managing organisation
    # (the org a program manager reaches it from; connect_links.viewer_org_slug), else
    # the delivering organisation's own.
    from django.conf import settings as dj_settings

    connect = (getattr(dj_settings, "CONNECT_PRODUCTION_URL", "") or "https://connect.dimagi.com").rstrip("/")
    managing = dict(
        PulseProgram.objects.filter(program_id__in={o["program"] for o in opps.values() if o["program"]})
        .exclude(org_slug="")
        .values_list("program_id", "org_slug")
    )
    for oid, o in opps.items():
        org = managing.get(o["program"]) or o["org"]
        o["connect_url"] = f"{connect}/a/{org}/opportunity/{int(oid)}/" if org else None
    org_slugs = {o["org"] for o in opps.values() if o["org"]}
    named = {o.slug: o.display_name for o in PulseOrganization.objects.filter(slug__in=org_slugs)}
    programs = {
        str(p.program_id): p.name or str(p.program_id) for p in PulseProgram.objects.filter(program_id__in=program_ids)
    }
    services = sorted({r[1] for r in rows})

    counted = sum(r[4] for r in rows)
    attributed = sum(r[5] for r in rows)
    payload = {
        "generated_at": started.isoformat(),
        # Share of the services on the map that are tied to an opportunity and LLO.
        "attributed_share": round(attributed / counted, 3) if counted else None,
        # Services the night map counts that no visit in Connect backs; not shown here.
        "unbacked_history_services": unbacked,
        "countries": countries,
        "areas": [{"id": a, **area_meta[a]} for a in area_ids],
        "services": {s: service_label(s) if s else "Unspecified" for s in services},
        "programs": programs,
        "opps": opps,
        "orgs": {s: named.get(s, s) for s in sorted(org_slugs)},
        "fields": ["area", "service", "program", "opp", "n", "n_attributed", "last"],
        "rows": rows,
        "unplaced_services": unplaced,
    }
    # Both or neither: the page draws rows against these polygons by area id.
    with transaction.atomic():
        PulseScalar.objects.update_or_create(key=SCALAR_KEY, defaults={"value": payload})
        PulseScalar.objects.update_or_create(
            key=GEO_SCALAR_KEY, defaults={"value": {"type": "FeatureCollection", "features": features}}
        )
    summary = {
        "areas": len(area_ids),
        "rows": len(rows),
        "countries": sorted(countries),
        "unplaced_services": unplaced,
        "seconds": round((timezone.now() - started).total_seconds(), 1),
    }
    logger.info("[pulse] where-we-work built: %s", summary)
    return summary
