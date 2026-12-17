"""The CHC RoofTop WA Picker's rules, as pure functions over what ``fetch`` read.

**Rounds become squares.** Each round (R0, R1, R2, ...) is its own Connect opportunity, but a revisit
round's work areas are the original's 50 m squares carried over unchanged, so a square is matched
across rounds by its exact centre (rounded to ``CENTRE_DECIMALS`` places, about 1 cm). A later-round
work area with no exact match joins an earlier square whose centre lies within half a square of its
own (a square drawn again, slightly off); otherwise it is a square of its own. Every unique square is
listed once, described by the earliest round that has it.

**Combined status**, across every round (``combined_status``):

- ``child_found``: a Health Service Delivery visit in any round, so a square with No Children
  Found in R0 and children in R1 is Child Found;
- ``ncf``: a No Children Found visit in some round and no service delivery in any;
- ``inaccessible``: Connect's status ``INACCESSIBLE`` in some round and no visit at all (a request
  still awaiting review, ``REQUEST_FOR_INACCESSIBLE``, does not count);
- ``not_visited``: everything else.

A visit counts at every review status except ``duplicate`` (already counted once) and ``trial`` (a
practice submission), the rule WA Revisit uses, so a rejected visit is still a visit.

**Neighbours** are the 8 squares touching a square, on any side or corner, whatever their ward: every
square whose centre is within 1.5 squares (75 m on a 50 m grid). The next ring out is 2 squares
away, so it never counts. Squares with no buildings never became work areas and have no status, and
a ``not_visited`` neighbour never blocks anything.

**Eligible** (``is_eligible``):

- Child Found, with at least ``min_visits`` service-delivery visits summed over every round, and no
  neighbour that is NCF or Inaccessible;
- NCF, with no neighbour that is Child Found or Inaccessible.

**Picking** within a ward (``pick_most_visits``): the eligible Child Found squares with the most
service-delivery visits first, and the eligible NCF squares with the most No Children Found visits
first; ties go to more buildings, then the slug, so the same data always gives the same pick.
"""

from __future__ import annotations

import math
from collections import defaultdict

CHILD_FOUND = "child_found"
NCF = "ncf"
INACCESSIBLE = "inaccessible"
NOT_VISITED = "not_visited"
STATUSES = (CHILD_FOUND, NCF, INACCESSIBLE, NOT_VISITED)

HSD_FORM_NAME = "Health Service Delivery"
NCF_FORM_NAME = "No Children Found"
# Connect's review statuses a visit is NOT counted at: a duplicate of one already counted, and a
# practice submission. Everything else (approved, pending, rejected, over_limit) is a real visit.
UNCOUNTED_VISIT_STATUSES = frozenset({"duplicate", "trial"})
INACCESSIBLE_CONNECT_STATUS = "INACCESSIBLE"

CENTRE_DECIMALS = 7
DEFAULT_SQUARE_M = 50.0
# Touching squares are 1 (side) or 1.41 (corner) squares apart; the next ring is 2 away.
NEIGHBOUR_SQUARES = 1.5

DEFAULT_MIN_VISITS = 10
DEFAULT_CHILD_FOUND_PER_WARD = 18
DEFAULT_NCF_PER_WARD = 6
EXPECTED_VISITS = 3

_M_PER_DEG_LAT = 110_574.0
_M_PER_DEG_LON_EQUATOR = 111_320.0


def centre_key(lon, lat) -> str | None:
    if lon is None or lat is None:
        return None
    try:
        return f"{round(float(lon), CENTRE_DECIMALS)},{round(float(lat), CENTRE_DECIMALS)}"
    except (TypeError, ValueError):
        return None


def ward_key(ward) -> str:
    """A ward's name as a match key: R2 opportunities write ``Gidan_Maikano`` for ``Gidan Maikano``."""
    return " ".join(str(ward or "").replace("_", " ").split()).lower()


def count_visits(visits: list[dict]) -> dict[str, dict]:
    """``{wa_case_id: {"hsd": n, "ncf": n}}`` from one round's visit rows
    (``{"wa_case_id", "form_name", "status"}``), at every status but duplicate and trial."""
    counts: dict[str, dict] = {}
    for v in visits:
        case_id = v.get("wa_case_id")
        if not case_id or str(v.get("status") or "").lower() in UNCOUNTED_VISIT_STATUSES:
            continue
        form = v.get("form_name")
        if form == HSD_FORM_NAME:
            counts.setdefault(case_id, {"hsd": 0, "ncf": 0})["hsd"] += 1
        elif form == NCF_FORM_NAME:
            counts.setdefault(case_id, {"hsd": 0, "ncf": 0})["ncf"] += 1
    return counts


def combined_status(hsd: int, ncf: int, inaccessible: bool) -> str:
    if hsd > 0:
        return CHILD_FOUND
    if ncf > 0:
        return NCF
    if inaccessible:
        return INACCESSIBLE
    return NOT_VISITED


class _Projection:
    """Metres on a flat plane around one latitude: exact enough for squares 50-75 m apart."""

    def __init__(self, lat0: float):
        self.kx = _M_PER_DEG_LON_EQUATOR * math.cos(math.radians(lat0))

    def xy(self, lon: float, lat: float) -> tuple[float, float]:
        return lon * self.kx, lat * _M_PER_DEG_LAT


def _square_side_m(boundary, proj: _Projection) -> float | None:
    """A work area's side in metres, from its boundary's extent."""
    try:
        ring = boundary["coordinates"][0]
        xs, ys = zip(*(proj.xy(float(p[0]), float(p[1])) for p in ring))
    except (TypeError, KeyError, IndexError, ValueError):
        return None
    side = math.sqrt(max(xs) - min(xs)) * math.sqrt(max(ys) - min(ys))
    return side if side > 0 else None


class _Grid:
    """Squares bucketed by position, for 'which squares are near this point'."""

    def __init__(self, cell_m: float):
        self.cell = cell_m
        self.buckets: dict[tuple[int, int], list] = defaultdict(list)

    def _cell(self, x, y):
        return int(math.floor(x / self.cell)), int(math.floor(y / self.cell))

    def add(self, x, y, item):
        self.buckets[self._cell(x, y)].append((x, y, item))

    def near(self, x, y, radius):
        cx, cy = self._cell(x, y)
        reach = int(math.ceil(radius / self.cell))
        for i in range(cx - reach, cx + reach + 1):
            for j in range(cy - reach, cy + reach + 1):
                for ox, oy, item in self.buckets.get((i, j), ()):
                    if math.hypot(ox - x, oy - y) <= radius:
                        yield item


def build_squares(rounds: list[dict]) -> dict:
    """Every unique square across ``rounds`` with its combined status and neighbours.

    ``rounds`` is in round order (uploaded files last, marked ``uploaded``); each is
    ``{"opportunity_id", "label", "work_areas": [...],
    "visit_counts": {wa_case_id: {"hsd", "ncf"}}}`` and each work area ``{"case_id", "slug", "ward",
    "lga", "state", "group", "status", "lon", "lat", "boundary", "buildings"}``.

    Returns ``{"squares": [...], "square_m": side, "neighbour_m": radius, "unplaced": n}``: work
    areas with no centre cannot be placed and are only counted."""
    placed = [(r, wa) for r, rnd in enumerate(rounds) for wa in rnd.get("work_areas", []) if wa.get("lon") is not None]
    unplaced = sum(len(rnd.get("work_areas", [])) for rnd in rounds) - len(placed)
    if not placed:
        return {
            "squares": [],
            "square_m": DEFAULT_SQUARE_M,
            "neighbour_m": DEFAULT_SQUARE_M * NEIGHBOUR_SQUARES,
            "unplaced": unplaced,
        }

    proj = _Projection(sum(wa["lat"] for _, wa in placed) / len(placed))
    # The square's size comes from Connect's rounds: an uploaded file's work areas (``uploaded``)
    # may be drawn another way, and must not change which CHC squares are neighbours.
    measured = [(r, wa) for r, wa in placed if not rounds[r].get("uploaded")] or placed
    sides = sorted(s for s in (_square_side_m(wa.get("boundary"), proj) for _, wa in measured) if s)
    square_m = sides[len(sides) // 2] if sides else DEFAULT_SQUARE_M

    squares: list[dict] = []
    by_key: dict[str, dict] = {}
    grid = _Grid(square_m)
    for r, wa in placed:
        key = centre_key(wa["lon"], wa["lat"])
        x, y = proj.xy(wa["lon"], wa["lat"])
        square = by_key.get(key)
        if square is None:
            # Drawn again slightly off: the earlier square whose centre is within half a square.
            square = next(
                (s for s in grid.near(x, y, square_m / 2) if not any(p["r"] == r for p in s["rounds"])), None
            )
        if square is None:
            square = {
                "key": key,
                "slug": wa.get("slug") or "",
                "ward": wa.get("ward") or "",
                "ward_key": ward_key(wa.get("ward")),
                "lga": wa.get("lga") or "",
                "state": wa.get("state") or "",
                "group": wa.get("group") or "",
                "lon": wa["lon"],
                "lat": wa["lat"],
                "boundary": wa.get("boundary"),
                "buildings": int(wa.get("buildings") or 0),
                "rounds": [],
                "_xy": (x, y),
            }
            squares.append(square)
            grid.add(x, y, square)
        by_key.setdefault(key, square)
        counts = rounds[r].get("visit_counts", {}).get(wa.get("case_id") or "", {})
        square["rounds"].append(
            {
                "r": r,
                "slug": wa.get("slug") or "",
                "status": str(wa.get("status") or "").upper(),
                "hsd": int(counts.get("hsd", 0)),
                "ncf": int(counts.get("ncf", 0)),
            }
        )

    for s in squares:
        s["hsd"] = sum(p["hsd"] for p in s["rounds"])
        s["ncf"] = sum(p["ncf"] for p in s["rounds"])
        s["inaccessible"] = any(p["status"] == INACCESSIBLE_CONNECT_STATUS for p in s["rounds"])
        s["status"] = combined_status(s["hsd"], s["ncf"], s["inaccessible"])

    neighbour_m = square_m * NEIGHBOUR_SQUARES
    for s in squares:
        x, y = s.pop("_xy")
        nbrs = [n for n in grid.near(x, y, neighbour_m) if n is not s]
        s["neighbours"] = [n["key"] for n in nbrs]
        s["nbr"] = {st: sum(1 for n in nbrs if n["status"] == st) for st in STATUSES}

    return {
        "squares": squares,
        "square_m": round(square_m, 1),
        "neighbour_m": round(neighbour_m, 1),
        "unplaced": unplaced,
    }


def why_not_eligible(square: dict, min_visits: int) -> str | None:
    """None when ``square`` is eligible, else the reason in words."""
    nbr = square.get("nbr", {})
    status = square.get("status")
    if status == CHILD_FOUND:
        reasons = []
        if square.get("hsd", 0) < min_visits:
            reasons.append(f"{square.get('hsd', 0)} service-delivery visits, fewer than {min_visits}")
        if nbr.get(NCF):
            reasons.append(f"{nbr[NCF]} NCF neighbour(s)")
        if nbr.get(INACCESSIBLE):
            reasons.append(f"{nbr[INACCESSIBLE]} inaccessible neighbour(s)")
        return "; ".join(reasons) or None
    if status == NCF:
        reasons = []
        if nbr.get(CHILD_FOUND):
            reasons.append(f"{nbr[CHILD_FOUND]} Child Found neighbour(s)")
        if nbr.get(INACCESSIBLE):
            reasons.append(f"{nbr[INACCESSIBLE]} inaccessible neighbour(s)")
        return "; ".join(reasons) or None
    return "neither Child Found nor NCF"


def is_eligible(square: dict, min_visits: int) -> bool:
    return why_not_eligible(square, min_visits) is None


def pick_most_visits(
    squares: list[dict],
    min_visits: int,
    *,
    child_found_per_ward: int = DEFAULT_CHILD_FOUND_PER_WARD,
    ncf_per_ward: int = DEFAULT_NCF_PER_WARD,
) -> dict[str, list[str]]:
    """``{ward_key: [square key, ...]}``: per ward, the eligible Child Found squares with the most
    service-delivery visits and the eligible NCF squares with the most NCF visits, up to the targets."""
    by_ward: dict[str, dict[str, list]] = defaultdict(lambda: {CHILD_FOUND: [], NCF: []})
    for s in squares:
        if is_eligible(s, min_visits):
            by_ward[s["ward_key"]][s["status"]].append(s)
    picks = {}
    for ward, groups in by_ward.items():
        cf = sorted(groups[CHILD_FOUND], key=lambda s: (-s["hsd"], -s["buildings"], s["slug"]))
        nc = sorted(groups[NCF], key=lambda s: (-s["ncf"], -s["buildings"], s["slug"]))
        picks[ward] = [s["key"] for s in cf[:child_found_per_ward]] + [s["key"] for s in nc[:ncf_per_ward]]
    return picks
