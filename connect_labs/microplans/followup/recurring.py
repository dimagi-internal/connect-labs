"""A follow-up study run as continuous monitoring: a quarterly frame issued as monthly batches.

The one-off study (``study.generate``) draws every household at once. Run continuously, the unit is
a QUARTER: one frame is drawn per quarter and issued as three monthly batches, each about a third of
the list groups and a third of each ward's rooftop clusters. Reports pool the last three batches (a
rolling quarter) for estimates, and judge each month's list groups on their own with LQAS.

A random fifth of each batch's completed households (the study's share) is re-visited by somebody
else (``draw_backchecks``), blinded the same way: a neutral id (``BC-0001``) and a point. Drawn every
few days from finished interviews, with every enumerator checked at least once a week.

Ids and Connect work areas
    Household ids run on across batches and quarters (``HH-0001`` … ``HH-0956`` …), so a work-area
    slug is unique for the life of a Connect opportunity. Each household's work area is one cell of
    a fixed lon/lat grid (``GRID_DEG``): cells never share more than an edge, so no two work areas in
    the opportunity overlap, which Connect's importer refuses beyond 5% of the smaller one. Two
    households in one cell: the later one takes the nearest free cell. The cells taken are kept in
    the key, so the next batch, quarter or back-check draw avoids them.

Everything here is pure. ``service.py`` stores it on the plan; ``survey.py`` reads the answers.
"""

from __future__ import annotations

import math
import random
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from connect_labs.microplans.followup import survey
from connect_labs.microplans.followup.frame import GROUPS

#: Edge of a household's grid cell, in degrees (about 11 m at the equator).
GRID_DEG = 0.0001

#: Planning sizes per quarter (sample-size research for the RUTF follow-up, 2026-12-05):
#: treated 105, screened-not-treated 60, rooftops about 255 a ward (32 clusters of 8).
QUARTER_DEFAULTS = {
    "batches": 3,
    "treated_n": 105,
    "not_treated_n": 60,
    "target_clusters": 32,
    "primary_per_psu": 8,
    "exclude_quarters": 2,  # a list household surveyed in the last N quarters is not drawn again
    # J-PAL and IPA: at least 10% of interviews; 15-20% for a small survey, which these are.
    "backcheck_share": 0.20,
    # On top of that share: re-visits to households recorded as not home, refused or not found (IPA:
    # include missing respondents). 0 until the back-check form asks whether anybody came.
    "missed_share": 0.0,
    "enumerators": 6,  # survey enumerators a batch is dealt to (followup.workplan)
    "backcheckers": 2,
}

#: How often a batch is issued. A quarter of three MONTHLY batches is the continuous design; a
#: four-week first test issues WEEKLY batches, so the monitor and its labels read in weeks.
CADENCES = ("month", "week")

#: The monthly LQAS alarm for each list group: the question, the answer that counts, its label,
#: and the adequate / failing levels the decision rule separates.
LQAS_INDICATORS = {
    "treated": {
        "question": "received_rutf",
        "value": survey.YES,
        "label": "Received RUTF",
        "upper": 0.8,
        "lower": 0.5,
    },
    "screened_not_treated": {
        "question": "screened",
        "value": survey.YES,
        "label": "Child screened",
        "upper": 0.8,
        "lower": 0.5,
    },
}

#: A month is classified only when both misclassification risks are at or below this.
LQAS_MAX_ERROR = 0.15

#: The questions a back check re-asks: answers that should not change in a week or two.
STABLE_QUESTIONS = (
    ("child_under5", "Child under five"),
    ("children_under5", "How many under five"),
    ("screened", "Child screened"),
    ("received_rutf", "Received RUTF"),
)

#: IPA's two kinds. A FACT does not depend on who answers or when, so a mismatch is about the
#: enumerator. The rest are the study's own outcomes: a family may misremember, or another adult may
#: answer, so when EVERYBODY's disagree the question is at fault, not a person.
FACT_QUESTIONS = ("child_under5", "children_under5")

#: Asked first, before any answer is compared: did anybody from the survey come?
INTERVIEWED = "interviewed"

#: Households saying nobody interviewed them, at which an enumerator's work stops counting on its own
#: word IF the phone's own record of their interviews looks wrong too. One, or two behind interviews of a
#: normal length at the right house, can be another adult who did not know.
REFUTED_STOP = 2

#: How often a family that WAS interviewed says nobody came: an assumption, and a cautious one (another
#: adult answers about a quarter of back checks). When denials alone are rarer than ``REFUTED_CHANCE``
#: at that rate, they mean stop whatever the phone says.
HONEST_DENIAL = 0.05
REFUTED_CHANCE = 0.01

#: While somebody is being watched, this share of ALL their interviews is back-checked.
WATCHED_SHARE = 0.5

#: Why a back check was drawn. RANDOM ones alone give the study's own error rate; the others were
#: picked because something looked wrong, so counting them in it would overstate it.
RANDOM, WATCHED, MISSED = "random", "watched", "missed"

#: An enumerator whose answers disagree with the back check on more than this share gets a flag
#: (J-PAL and IPA: over 10% is a red flag). Every page and the dataset read this one number.
BACKCHECK_FLAG_DISAGREEMENT = 0.10

#: Under this many compared answers (about seven back checks) a flag only means "check more".
BACKCHECK_FEW_ANSWERS = 20


def refuted_means_stop(refuted: int, asked: int, phone_signs: bool = False) -> bool:
    """Whether ``refuted`` of ``asked`` families saying nobody came is reason to stop somebody: with
    ``phone_signs`` (short interviews, or points away from the house) two are enough; without, it takes
    more than families an honest enumerator visited would say."""
    if refuted < REFUTED_STOP:
        return False
    fewer = sum(math.comb(asked, k) * HONEST_DENIAL**k * (1 - HONEST_DENIAL) ** (asked - k) for k in range(refuted))
    return phone_signs or 1 - fewer < REFUTED_CHANCE


def backcheck_next_step(disagreement: float | None, answers: int, refuted: int = 0, stop: bool = False) -> str | None:
    """What to do about an enumerator's back checks, after IPA's action plan; None below the flag.
    ``refuted``: households that say nobody came for the interview, which outranks any answer.
    ``stop``: what ``refuted_means_stop`` says of them."""
    if stop:
        return "Stop them, redo their interviews"
    if refuted >= REFUTED_STOP:
        return "Ask those families again with a supervisor"
    if refuted:
        return "Go back with them, check more"
    if disagreement is None or disagreement <= BACKCHECK_FLAG_DISAGREEMENT:
        return None
    if answers < BACKCHECK_FEW_ANSWERS:
        return "Check more of their interviews"
    if disagreement >= 0.40:
        return "Redo those interviews, check the rest"
    if disagreement >= 0.20:
        return "Re-visit one together, check 3 more"
    return "Warn, then check more"


def recurring_config(payload: dict | None) -> dict:
    """The recurring settings from a payload, with the planning defaults and sane bounds."""
    payload = payload or {}
    out = {}
    for key, default in QUARTER_DEFAULTS.items():
        raw = payload.get(key, default)
        try:
            value = float(raw) if isinstance(default, float) else int(raw)
        except (TypeError, ValueError):
            value = default
        out[key] = value
    out["batches"] = max(1, min(12, out["batches"]))
    out["treated_n"] = max(0, min(100_000, out["treated_n"]))
    out["not_treated_n"] = max(0, min(100_000, out["not_treated_n"]))
    out["target_clusters"] = max(1, min(500, out["target_clusters"]))
    out["primary_per_psu"] = max(1, min(100, out["primary_per_psu"]))
    out["exclude_quarters"] = max(0, min(20, out["exclude_quarters"]))
    out["backcheck_share"] = max(0.0, min(1.0, out["backcheck_share"]))
    out["missed_share"] = max(0.0, min(1.0, out["missed_share"]))
    out["enumerators"] = max(1, min(200, out["enumerators"]))
    out["backcheckers"] = max(1, min(50, out["backcheckers"]))
    cadence = str(payload.get("cadence") or "month")
    out["cadence"] = cadence if cadence in CADENCES else "month"
    # A quarter is drawn with nothing issued: it is planned whole (action confirm_plan), then unlocked
    # a batch at a time. Studies from before this have no such setting and issue their first batch.
    out["plan_first"] = bool(payload.get("plan_first"))
    return out


def batch_number(quarter: int, batch: int, batches: int) -> int:
    """The batch's place in the whole study: quarter 2, batch 1 of 3 is month 4."""
    return (int(quarter) - 1) * int(batches) + int(batch)


def period_starts(start: datetime, n: int, cadence: str) -> list[datetime]:
    """``n`` unlock moments from ``start``, a week or a calendar month apart."""
    from dateutil.relativedelta import relativedelta

    step = (lambda i: relativedelta(weeks=i)) if cadence == "week" else (lambda i: relativedelta(months=i))
    return [start + step(i) for i in range(n)]


def field_days(start: datetime, end: datetime) -> int:
    """The field days (not Sundays) after ``start``'s day, up to and including ``end``'s: what a team
    has for a batch unlocked at ``start`` before the next is unlocked at ``end``."""
    n = 0
    while _field_date(start, n + 1).date() <= end.date():
        n += 1
    return n


def quarter_seed(seed: int, quarter: int) -> int:
    return int(seed) + 7919 * int(quarter)


# --- the grid ------------------------------------------------------------------------------------


def cell_of(lat: float, lon: float) -> tuple[int, int]:
    return (math.floor(float(lon) / GRID_DEG), math.floor(float(lat) / GRID_DEG))


def _ring(i: int, j: int, r: int):
    if r == 0:
        yield (i, j)
        return
    for di in range(-r, r + 1):
        for dj in range(-r, r + 1):
            if max(abs(di), abs(dj)) == r:
                yield (i + di, j + dj)


def free_cell(lat: float, lon: float, occupied: set) -> tuple[int, int]:
    """The point's own cell if free, else the nearest free one (by distance to the point)."""
    home = cell_of(lat, lon)
    if home not in occupied:
        return home
    px, py = float(lon) / GRID_DEG, float(lat) / GRID_DEG
    for r in range(1, 50):
        free = [c for c in _ring(*home, r) if c not in occupied]
        if free:
            return min(free, key=lambda c: ((c[0] + 0.5 - px) ** 2 + (c[1] + 0.5 - py) ** 2, c))
    raise ValueError("No free grid cell near the household.")


def cell_coords(cell) -> list[list[float]]:
    """The cell's ring as ``[[lon, lat], …]``. Edges are computed from the integer index the same
    way for both neighbours, so two adjacent cells share an edge exactly and no area."""
    i, j = int(cell[0]), int(cell[1])
    x0, x1 = round(i * GRID_DEG, 7), round((i + 1) * GRID_DEG, 7)
    y0, y1 = round(j * GRID_DEG, 7), round((j + 1) * GRID_DEG, 7)
    return [[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]


def cell_geometry(cell) -> dict:
    return {"type": "Polygon", "coordinates": [cell_coords(cell)]}


def work_area_for(row: dict, ward: str) -> dict:
    """One Connect work area for a blinded row (``id``, ``lat``, ``lon``, ``cell``): its grid cell,
    its ward and, when planned, its visit day (``visit_label``), nothing else. Built from those fields
    only, so nothing in the key can reach it."""
    from connect_labs.microplans.core import plan as plan_lib

    # Under a confirmed full plan the work area's group says WHEN to go ("2026-11-10 Tue, week 1, Dalori"):
    # Connect carries it to the enumerator's app. The ward then travels in the properties.
    when = str(row.get("visit_label") or "")
    work_area = plan_lib._make_work_area(
        wa_id=row["id"],
        geom=cell_geometry(row["cell"]),
        building_count=1,
        expected=1,
        target_population=0,
        work_area_group=f"{when}, {ward}" if when and ward else (when or ward),
        arm="",
        properties={"ward": ward} if when else {},
    )
    # The household's point, not the cell's middle: it is where the enumerator goes.
    work_area["centroid"] = [float(row["lon"]), float(row["lat"])]
    return work_area


# --- drawing a quarter ---------------------------------------------------------------------------


def _split(items: list, batches: int, rng: random.Random) -> list[int]:
    """A batch index (0-based) for each item: shuffled, then dealt round-robin, so batch sizes
    differ by at most one."""
    order = list(range(len(items)))
    rng.shuffle(order)
    out = [0] * len(items)
    for n, index in enumerate(order):
        out[index] = n % batches
    return out


def assign_batches(households: list, batches: int, rng: random.Random) -> list[int]:
    """Each household's batch (0-based). List groups are split household by household; an area
    group is split by CLUSTER, so each month visits about a third of each ward's clusters whole."""
    out = [0] * len(households)
    by_group: dict[str, list[int]] = defaultdict(list)
    for index, household in enumerate(households):
        by_group[household.group].append(index)
    for group in sorted(by_group):
        indexes = by_group[group]
        if group.endswith("_area"):
            clusters = sorted({households[i].source for i in indexes})
            dealt = dict(zip(clusters, _split(clusters, batches, rng)))
            for i in indexes:
                out[i] = dealt[households[i].source]
        else:
            for i, b in zip(indexes, _split(indexes, batches, rng)):
                out[i] = b
    return out


def draw_quarter(
    households: list,
    *,
    quarter: int,
    batches: int,
    seed: int,
    start_number: int,
    occupied: set,
    recent_cells: set = frozenset(),
    prefix: str = "HH",
    width: int = 4,
) -> tuple[list[dict], list[dict], dict]:
    """Blind one quarter's households into ``batches`` monthly batches.

    Ids continue from ``start_number``, batch 1 first, shuffled within each batch so an id says
    nothing about a household's group. ``occupied`` (cells already used in the Connect opportunity)
    is updated in place. A rooftop pin landing on a cell surveyed in the last few quarters
    (``recent_cells``) is the same building again, so it is dropped rather than moved.

    Returns ``(firm_rows, key_rows, notes)``. Firm rows are ``{id, lat, lon}``; key rows add group,
    weight, source, worker, quarter, batch (1-based within the quarter) and the cell."""
    rng = random.Random(seed)
    kept, dropped_recent = [], 0
    for household in households:
        if household.group.endswith("_area") and cell_of(household.lat, household.lon) in recent_cells:
            dropped_recent += 1
            continue
        kept.append(household)
    batch_of = assign_batches(kept, batches, rng)
    firm_rows, key_rows = [], []
    number = int(start_number)
    moved = 0
    for b in range(batches):
        members = [h for h, hb in zip(kept, batch_of) if hb == b]
        rng.shuffle(members)
        for household in members:
            hid = f"{prefix}-{number:0{width}d}"
            number += 1
            cell = free_cell(household.lat, household.lon, occupied)
            if cell != cell_of(household.lat, household.lon):
                moved += 1
            occupied.add(cell)
            lat, lon = round(household.lat, 6), round(household.lon, 6)
            firm_rows.append({"id": hid, "lat": lat, "lon": lon})
            key_rows.append(
                {
                    "id": hid,
                    "group": household.group,
                    "weight": round(household.weight, 4),
                    "source": household.source,
                    "worker": household.worker,
                    "lat": lat,
                    "lon": lon,
                    "quarter": int(quarter),
                    "batch": b + 1,
                    "cell": [int(cell[0]), int(cell[1])],
                }
            )
    notes = {"dropped_recent_buildings": dropped_recent, "moved_to_free_cell": moved, "next_number": number}
    return firm_rows, key_rows, notes


def quarter_summary(key_rows: list[dict], quarter: int, batches: int) -> dict:
    """Households per group, overall and per batch, for one quarter. Owner-side only."""
    rows = [r for r in key_rows if int(r.get("quarter") or 0) == int(quarter)]
    by_group = {g: 0 for g in GROUPS}
    by_batch = []
    for b in range(1, batches + 1):
        counts = {g: 0 for g in GROUPS}
        for r in rows:
            if int(r["batch"]) == b:
                counts[r["group"]] = counts.get(r["group"], 0) + 1
        by_batch.append({"batch": b, "total": sum(counts.values()), "by_group": counts})
    for r in rows:
        by_group[r["group"]] = by_group.get(r["group"], 0) + 1
    return {"quarter": int(quarter), "total": len(rows), "by_group": by_group, "by_batch": by_batch}


def recent_list_sources(key_rows: list[dict], quarter: int, exclude_quarters: int) -> set[str]:
    """Programme case ids drawn into a list group in the ``exclude_quarters`` before ``quarter``."""
    lo = int(quarter) - int(exclude_quarters)
    return {
        str(r["source"])
        for r in key_rows
        if not str(r["group"]).endswith("_area") and lo <= int(r.get("quarter") or 0) < int(quarter)
    }


def recent_area_cells(key_rows: list[dict], quarter: int, exclude_quarters: int) -> set:
    lo = int(quarter) - int(exclude_quarters)
    return {
        tuple(r["cell"])
        for r in key_rows
        if str(r["group"]).endswith("_area") and r.get("cell") and lo <= int(r.get("quarter") or 0) < int(quarter)
    }


def occupied_cells(rows: list[dict]) -> set:
    return {tuple(r["cell"]) for r in rows if r.get("cell")}


def batch_rows(key_rows: list[dict], quarter: int, batch: int) -> list[dict]:
    return [
        r for r in key_rows if int(r.get("quarter") or 0) == int(quarter) and int(r.get("batch") or 0) == int(batch)
    ]


def firm_rows_for(rows: list[dict]) -> list[dict]:
    """What a field team receives for these rows: id and point only."""
    return [{"id": r["id"], "lat": r["lat"], "lon": r["lon"]} for r in rows]


# --- back checks ---------------------------------------------------------------------------------


def draw_backchecks(
    key_rows: list[dict],
    completed: list[dict],
    already: list[dict],
    *,
    share: float,
    seed: int,
    start_number: int,
    occupied: set,
    draw: int,
    now: datetime | None = None,
    batches: set | None = None,
    redo: list[dict] | None = None,
    watched: set | None = None,
    missed: list[dict] | None = None,
    missed_share: float = 0.0,
    prefix: str = "BC",
    width: int = 4,
) -> list[dict]:
    """A random ``share`` (at least one) of each batch's completed households, for re-visiting, with
    every enumerator checked at least once a week.

    An enumerator with no back check drawn in the week before ``now`` gets one first, at random from
    their own interviews; the rest of the share is drawn from everybody's. Interviews of the last few
    days go before older ones, so that a re-visit comes within a week.

    ``completed`` are survey visits that reached the household: ``{household_id, enumerator, visited_at}``.
    ``already`` are the back-check rows drawn before: a batch is topped up to its share of what is
    completed now, never re-drawn. ``redo`` are drawn rows whose only visit was by the original
    enumerator: each gets a new row (``replaces`` = the old id), since Connect counts its old work area
    as visited. ``watched`` enumerators get extra ones, up to ``WATCHED_SHARE`` of all their interviews,
    and ``missed_share`` of the ``missed`` visits (nobody interviewed) are re-visited to hear whether
    anybody came. Both are on top of the random share and say so (``why``). Returns the new back-check
    key rows: ``{id, household_id, enumerator, quarter, batch, number, lat, lon, cell, draw}``;
    ``occupied`` (cells used in the back-check opportunity) is updated in place."""
    by_id = {r["id"]: r for r in key_rows}
    now = now or datetime.now(timezone.utc)
    done_by_batch: dict[tuple, dict] = defaultdict(dict)
    finished: dict[str, datetime | None] = {}
    for visit in completed:
        row = by_id.get(visit["household_id"])
        if row is None:
            continue
        key = (int(row["quarter"]), int(row["batch"]))
        if batches is not None and key not in batches:
            continue
        done_by_batch[key][row["id"]] = visit.get("enumerator") or ""
        finished[row["id"]] = _moment(visit.get("visited_at"))
    checked = defaultdict(set)
    for r in already:
        checked[(int(r["quarter"]), int(r["batch"]))].add(r["household_id"])
    at_random = {r["household_id"] for r in already if r.get("why", RANDOM) == RANDOM}
    rng = random.Random(seed)
    out = []
    number = int(start_number)

    def add(hid, who, why):
        nonlocal number
        row = by_id[hid]
        cell = free_cell(row["lat"], row["lon"], occupied)
        occupied.add(cell)
        out.append(
            {
                "id": f"{prefix}-{number:0{width}d}",
                "household_id": hid,
                "enumerator": who,
                "quarter": int(row["quarter"]),
                "batch": int(row["batch"]),
                "lat": row["lat"],
                "lon": row["lon"],
                "cell": [int(cell[0]), int(cell[1])],
                "draw": int(draw),
                "why": why,
            }
        )
        number += 1

    def within(hid, days):
        when = finished.get(hid)
        return when is not None and when > now - timedelta(days=days)

    # First, everybody whose work has not been checked for a week.
    first = defaultdict(set)
    if share > 0:
        ever = {r.get("enumerator") for r in already}
        lately = {
            r.get("enumerator")
            for r in already
            if (when := _moment(r.get("drawn_at"))) is not None and when > now - timedelta(days=BACKCHECK_EACH_DAYS)
        }
        open_by_enumerator = defaultdict(list)
        for key in sorted(done_by_batch):
            for hid, who in sorted(done_by_batch[key].items()):
                if who and who not in lately and hid not in checked[key]:
                    open_by_enumerator[who].append((key, hid))
        for who in sorted(open_by_enumerator):
            theirs = open_by_enumerator[who]
            pool = [c for c in theirs if within(c[1], BACKCHECK_EACH_DAYS)]
            if not pool and who not in ever:
                pool = theirs
            if pool:
                key, hid = rng.choice(pool)
                first[key].add(hid)

    for key in sorted(done_by_batch):
        done = done_by_batch[key]
        want = max(1, math.ceil(share * len(done) - 1e-9)) if done and share > 0 else 0
        chosen = sorted(first[key])
        take = want - len(checked[key] & at_random) - len(chosen)
        candidates = sorted(set(done) - checked[key] - first[key])
        for pool in (
            [h for h in candidates if within(h, BACKCHECK_FRESH_DAYS)],
            [h for h in candidates if not within(h, BACKCHECK_FRESH_DAYS)],
        ):
            if take > 0 and pool:
                picked = rng.sample(pool, min(take, len(pool)))
                chosen += picked
                take -= len(picked)
        for hid in chosen:
            add(hid, done[hid], RANDOM)

    # Then more of the work somebody is worried about.
    taken = {r["household_id"] for r in out} | {r["household_id"] for r in already}
    for who in sorted(watched or ()):
        theirs = sorted(h for done in done_by_batch.values() for h, name in done.items() if same_person(name, who))
        open_ones = [h for h in theirs if h not in taken]
        take = math.ceil(WATCHED_SHARE * len(theirs) - 1e-9) - (len(theirs) - len(open_ones))
        for hid in sorted(rng.sample(open_ones, max(0, min(take, len(open_ones))))):
            add(hid, who, WATCHED)

    # And a few of the visits that found nobody.
    absent = {}
    for visit in missed or []:
        row = by_id.get(visit["household_id"])
        if row and (batches is None or (int(row["quarter"]), int(row["batch"])) in batches):
            absent[row["id"]] = visit.get("enumerator") or ""
    before = sum(1 for r in already if r.get("why") == MISSED)
    open_ones = sorted(h for h in absent if h not in taken)
    take = math.ceil(missed_share * len(absent) - 1e-9) - before
    for hid in sorted(rng.sample(open_ones, max(0, min(take, len(open_ones))))):
        add(hid, absent[hid], MISSED)
    for old in redo or []:
        cell = free_cell(old["lat"], old["lon"], occupied)
        occupied.add(cell)
        out.append(
            {
                **{k: old[k] for k in ("household_id", "enumerator", "quarter", "batch", "lat", "lon")},
                "id": f"{prefix}-{number:0{width}d}",
                "cell": [int(cell[0]), int(cell[1])],
                "draw": int(draw),
                "why": old.get("why", RANDOM),
                "replaces": old["id"],
            }
        )
        number += 1
    # Shuffle the new ids among themselves so an id's order says nothing about its batch.
    ids = [r["id"] for r in out]
    rng.shuffle(ids)
    for r, new_id in zip(out, ids):
        r["id"] = new_id
    return sorted(out, key=lambda r: r["id"])


# --- monitoring ----------------------------------------------------------------------------------


def _binom_cdf(k: int, n: int, p: float) -> float:
    if k < 0:
        return 0.0
    return sum(math.comb(n, i) * p**i * (1 - p) ** (n - i) for i in range(0, min(k, n) + 1))


def lqas_rule(n: int, upper: float = 0.8, lower: float = 0.5) -> dict:
    """The LQAS decision rule for a sample of ``n``: the threshold ``d`` that best separates an
    adequate rate (``upper``) from a failing one (``lower``), with both misclassification risks.

    ``alpha`` = P(fewer than d | adequate), the chance an adequate month is flagged; ``beta`` =
    P(d or more | failing), the chance a failing month passes. ``d`` minimises the larger of the two
    (n=19, 80% vs 50%: d=13, about 7% and 8%)."""
    n = int(n)
    if n <= 0:
        return {"n": 0, "d": None, "alpha": None, "beta": None, "classifiable": False}
    best = None
    for d in range(0, n + 1):
        alpha = _binom_cdf(d - 1, n, upper)
        beta = 1.0 - _binom_cdf(d - 1, n, lower)
        worst = max(alpha, beta)
        if best is None or worst < best[0] - 1e-12:
            best = (worst, d, alpha, beta)
    worst, d, alpha, beta = best
    return {"n": n, "d": d, "alpha": alpha, "beta": beta, "classifiable": worst <= LQAS_MAX_ERROR}


def _answered(answers: dict, question: str) -> bool:
    return question in answers and answers[question] != survey.DONT_KNOW and survey.asked(question, answers)


def lqas_month(rows_with_answers: list[tuple[dict, dict]], group: str) -> dict:
    """One month's LQAS flag for a list group: ``pass``, ``fail`` or ``too_few``."""
    spec = LQAS_INDICATORS[group]
    q = spec["question"]
    answers = [a for _, a in rows_with_answers if _answered(a, q)]
    n = len(answers)
    hits = sum(1 for a in answers if a[q] == spec["value"])
    rule = lqas_rule(n, spec["upper"], spec["lower"])
    if not rule["classifiable"]:
        status = "too_few"
    else:
        status = "pass" if hits >= rule["d"] else "fail"
    return {
        "group": group,
        "indicator": spec["label"],
        "question": q,
        "n": n,
        "yes": hits,
        "decision_rule": rule["d"],
        "alpha": rule["alpha"],
        "beta": rule["beta"],
        "adequate": spec["upper"],
        "failing": spec["lower"],
        "status": status,
    }


def latest_visits(visits: list[dict]) -> dict:
    """The latest visit per household id."""
    out = {}
    for v in visits:
        hid = v.get("household_id")
        if not hid:
            continue
        if hid not in out or str(v.get("visited_at") or "") >= str(out[hid].get("visited_at") or ""):
            out[hid] = v
    return out


#: Back checks are drawn every few days from the interviews finished so far, and each has this many
#: field days, so a re-visit comes within a week of the interview (IPA: a week at most) and the word
#: that a household is being checked has little time to travel.
BACKCHECK_DRAW_EVERY_DAYS = 3
BACKCHECK_FIELD_DAYS = 3
#: An interview this recent can still be re-visited within a week.
BACKCHECK_FRESH_DAYS = 4
#: Every enumerator is checked at least this often (IPA: once a week).
BACKCHECK_EACH_DAYS = 7


def _moment(value) -> datetime | None:
    """An ISO moment (or a datetime) as an aware datetime, or None."""
    from django.utils.dateparse import parse_datetime

    when = value if isinstance(value, datetime) else parse_datetime(str(value or ""))
    if when is not None and when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return when


def next_draw(completed: list[dict], backcheck_rows: list[dict]) -> dict:
    """The interviews finished since the last draw, and the day the next one should be made by:
    ``{since_last, draw_by}`` (``draw_by`` None when there are none)."""
    drawn = {r["household_id"] for r in backcheck_rows}
    draws = [when for r in backcheck_rows if (when := _moment(r.get("drawn_at"))) is not None]
    last = max(draws) if draws else None
    since = [
        when
        for v in completed
        if v.get("household_id") not in drawn
        and (when := _moment(v.get("visited_at"))) is not None
        and (last is None or when > last)
    ]
    by = min(since) + timedelta(days=BACKCHECK_DRAW_EVERY_DAYS) if since else None
    return {"since_last": len(since), "draw_by": f"{by:%Y-%m-%d}" if by else None}


def backcheck_due(row: dict):
    """The last day to do this back check (a datetime), or None when the row has no draw time."""
    return _field_date(row["drawn_at"], BACKCHECK_FIELD_DAYS) if row.get("drawn_at") else None


def same_person(a, b) -> bool:
    """Whether two Connect usernames are one person. An unknown one is nobody's."""
    a, b = str(a or "").strip().casefold(), str(b or "").strip().casefold()
    return bool(a) and a == b


def split_backcheck_visits(backcheck_rows: list[dict], visits: list[dict]) -> tuple[list[dict], list[dict]]:
    """``(valid, same_person)``: a back check made by whoever did the interview it checks is not a
    back check. The organisation assigns its people in Connect, so labs can only see this here."""
    original = {r["id"]: r.get("enumerator") for r in backcheck_rows}
    valid, same = [], []
    for v in visits:
        (same if same_person(original.get(v.get("household_id")), v.get("enumerator")) else valid).append(v)
    return valid, same


def live_backcheck_rows(rows: list[dict]) -> list[dict]:
    """The back checks that stand: a row drawn again (``replaces``) takes the place of the old one."""
    replaced = {r["replaces"] for r in rows if r.get("replaces")}
    return [r for r in rows if r["id"] not in replaced]


def checked_visit(row: dict, first_by_id: dict, latest_by_id: dict) -> dict | None:
    """The interview a back-check ``row`` re-asks: the redone one when it was drawn under the name of
    whoever redid it, else the first."""
    again = latest_by_id.get(row["household_id"])
    if again and again.get("redone") and same_person(again.get("enumerator"), row.get("enumerator")):
        return again
    return first_by_id.get(row["household_id"])


def backcheck_agreement(
    backcheck_rows: list[dict], survey_by_id: dict, backcheck_visits: list[dict], latest_by_id: dict | None = None
) -> dict:
    """Back-check agreement per original enumerator, per stable question and overall. ``survey_by_id`` are
    the first interviews, ``latest_by_id`` the ones the results stand on when some were redone.

    A question is compared when both the survey and the back check answered it (not "don't know")
    and it applied in both. A household counts as re-visited when the back-check team reached it."""
    bc_by_id = {r["id"]: r for r in backcheck_rows}
    stats: dict[str, dict] = {}

    def entry(enumerator):
        if enumerator not in stats:
            stats[enumerator] = {
                "enumerator": enumerator,
                "drawn": 0,
                "revisited": 0,
                "confirm": {"asked": 0, "yes": 0, "no": 0},
                "missed": {"asked": 0, "nobody_came": 0},
                "questions": {q: {"n": 0, "agree": 0} for q, _ in STABLE_QUESTIONS},
            }
        return stats[enumerator]

    for r in backcheck_rows:
        entry(r.get("enumerator") or "")["drawn"] += 1
    unmatched = 0
    for hid, visit in latest_visits(backcheck_visits).items():
        row = bc_by_id.get(hid)
        if row is None:
            unmatched += 1
            continue
        e = entry(row.get("enumerator") or "")
        bc = visit.get("answers") or {}
        if bc.get("reached") != survey.YES:
            continue
        came = bc.get(INTERVIEWED)
        if row.get("why") == MISSED:
            # Nobody was interviewed here: the one question is whether anybody came at all.
            if came in (survey.YES, survey.NO):
                e["missed"]["asked"] += 1
                e["missed"]["nobody_came"] += int(came == survey.NO)
            continue
        e["revisited"] += 1
        if came in (survey.YES, survey.NO):
            e["confirm"]["asked"] += 1
            e["confirm"][came] += 1
        original = (checked_visit(row, survey_by_id, latest_by_id or {}) or {}).get("answers") or {}
        for q, _ in STABLE_QUESTIONS:
            if _answered(original, q) and _answered(bc, q):
                e["questions"][q]["n"] += 1
                e["questions"][q]["agree"] += int(original[q] == bc[q])
    enumerators = []

    def tally(e, ids):
        n = sum(e["questions"][q]["n"] for q in ids)
        agree = sum(e["questions"][q]["agree"] for q in ids)
        return {"n": n, "agree": agree, "share": agree / n if n else None}

    outcomes = [q for q, _ in STABLE_QUESTIONS if q not in FACT_QUESTIONS]
    for name in sorted(stats):
        e = stats[name]
        refuted = e["confirm"]["no"] + e["missed"]["nobody_came"]
        refuted_of = e["confirm"]["asked"] + e["missed"]["asked"]
        n = sum(v["n"] for v in e["questions"].values())
        agree = sum(v["agree"] for v in e["questions"].values())
        questions = [
            {
                "question": q,
                "label": label,
                "n": e["questions"][q]["n"],
                "agree": e["questions"][q]["agree"],
                "share": (e["questions"][q]["agree"] / e["questions"][q]["n"]) if e["questions"][q]["n"] else None,
            }
            for q, label in STABLE_QUESTIONS
        ]
        share = agree / n if n else None
        disagreement = (1 - share) if share is not None else None
        enumerators.append(
            {
                "enumerator": name,
                "drawn": e["drawn"],
                "revisited": e["revisited"],
                "questions": questions,
                "overall": {"n": n, "agree": agree, "share": share},
                "facts": tally(e, FACT_QUESTIONS),
                "outcomes": tally(e, outcomes),
                "confirm": e["confirm"],
                "missed": e["missed"],
                "refuted": refuted,
                "refuted_of": refuted_of,
                "flag": bool(refuted) or (disagreement is not None and disagreement > BACKCHECK_FLAG_DISAGREEMENT),
                "next_step": backcheck_next_step(disagreement, n, refuted, refuted_means_stop(refuted, refuted_of)),
            }
        )
    # A question the people NOT under suspicion also miss is a question to look at again.
    steady = [stats[e["enumerator"]] for e in enumerators if not e["refuted"]]
    questions = []
    for q, label in STABLE_QUESTIONS:
        n = sum(e["questions"][q]["n"] for e in steady)
        agree = sum(e["questions"][q]["agree"] for e in steady)
        questions.append(
            {
                "question": q,
                "label": label,
                "kind": "fact" if q in FACT_QUESTIONS else "outcome",
                "n": n,
                "agree": agree,
                "ask_again": n >= BACKCHECK_FEW_ANSWERS and 1 - agree / n > BACKCHECK_FLAG_DISAGREEMENT,
            }
        )
    return {
        "enumerators": enumerators,
        "questions": questions,
        "why": {k: sum(1 for r in backcheck_rows if r.get("why", RANDOM) == k) for k in (RANDOM, WATCHED, MISSED)},
        "drawn": len(backcheck_rows),
        "revisited": sum(e["revisited"] for e in enumerators),
        "flag_disagreement_over": BACKCHECK_FLAG_DISAGREEMENT,
        "unmatched": unmatched,
    }


def monitor(
    key_rows: list[dict],
    batches: list[dict],
    survey_visits: list[dict],
    backcheck_rows: list[dict] | None = None,
    backcheck_visits: list[dict] | None = None,
    *,
    window: int = 3,
    first_visits: list[dict] | None = None,
) -> dict:
    """The continuous-monitoring view of a recurring study.

    ``batches`` are the plan's batch records (``number``, ``quarter``, ``batch``, ``issued_at``);
    only issued ones count. Returns the rolling-quarter estimates (``survey.monitor`` over the last
    ``window`` issued batches, design-weighted with each household's quarter weight), one LQAS row
    per month and list group, and back-check agreement by enumerator. ``first_visits`` are the interviews
    as first recorded, which is what a back check is held against, when some were redone since."""
    issued = sorted((b for b in batches if b.get("issued_at")), key=lambda b: int(b["number"]))
    by_id = {r["id"]: r for r in key_rows}
    latest = latest_visits(survey_visits)
    in_batch = defaultdict(list)
    for r in key_rows:
        in_batch[(int(r.get("quarter") or 0), int(r.get("batch") or 0))].append(r)

    rolling_batches = issued[-window:]
    rolling_keys = {(int(b["quarter"]), int(b["batch"])) for b in rolling_batches}
    rolling_rows = [r for k in rolling_keys for r in in_batch.get(k, [])]
    rolling_ids = {r["id"] for r in rolling_rows}
    rolling = survey.monitor(rolling_rows, [v for hid, v in latest.items() if hid in rolling_ids])
    rolling["unmatched"] = sum(1 for hid in latest if hid not in by_id)

    months = []
    for b in issued:
        rows = in_batch.get((int(b["quarter"]), int(b["batch"])), [])
        visited = [(r, latest[r["id"]]["answers"]) for r in rows if r["id"] in latest]
        flags = []
        for group in LQAS_INDICATORS:
            members = [(r, a) for r, a in visited if r["group"] == group]
            flags.append(lqas_month(members, group))
        months.append(
            {
                "number": int(b["number"]),
                "quarter": int(b["quarter"]),
                "batch": int(b["batch"]),
                "issued_at": b.get("issued_at"),
                "assigned": len(rows),
                "visited": len(visited),
                "lqas": flags,
            }
        )
    backchecks = backcheck_agreement(
        backcheck_rows or [], latest_visits(first_visits) if first_visits else latest, backcheck_visits or [], latest
    )
    return {
        "rolling": {
            "batches": [int(b["number"]) for b in rolling_batches],
            "window": window,
            **rolling,
        },
        "months": months,
        "backchecks": backchecks,
        "issued_batches": len(issued),
    }


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# --- simulated fieldwork (synthetic programmes only) ---------------------------------------------

SIM_ENUMERATORS = tuple(f"sim-enumerator-{i}" for i in range(1, 7))
#: The simulated enumerator whose answers the back checks often contradict, so the flag shows.
SIM_CARELESS = "sim-enumerator-4"


def sim_enumerator(household_id: str) -> str:
    digits = "".join(ch for ch in str(household_id) if ch.isdigit()) or "0"
    return SIM_ENUMERATORS[int(digits) % len(SIM_ENUMERATORS)]


def simulate_survey_visits(key_rows: list[dict], *, seed: int, completion: float, days: int, start=None) -> list[dict]:
    """``survey.simulate_visits`` with an enumerator on each visit."""
    visits = survey.simulate_visits(key_rows, seed=seed, completion=completion, days=days, start=start)
    for v in visits:
        v["enumerator"] = sim_enumerator(v["household_id"])
    return visits


def _flip(value: str) -> str:
    return {survey.YES: survey.NO, survey.NO: survey.YES}.get(value, value)


def simulate_backcheck_visits(
    backcheck_rows: list[dict], survey_by_id: dict, *, seed: int, start, days: int = 3, after_draw: bool = False
) -> list[dict]:
    """A simulated back-check team's visits: ``{household_id (BC id), lat, lon, visited_at, answers}``.

    ``after_draw``: date each visit within ``days`` after its own row's ``drawn_at`` (a dated
    simulation), falling back to ``start`` for a row with no draw time.

    It re-asks the stable questions; answers mostly match the survey's, except for
    ``SIM_CARELESS``'s households, where about a third disagree."""
    rng = random.Random(seed)
    out = []
    for row in sorted(backcheck_rows, key=lambda r: r["id"]):
        original = (survey_by_id.get(row["household_id"]) or {}).get("answers") or {}
        if rng.random() >= 0.92:
            continue
        answers = {"reached": survey.YES if rng.random() < 0.95 else survey.NO}
        if answers["reached"] == survey.YES:
            p_flip = 0.33 if row.get("enumerator") == SIM_CARELESS else 0.03
            for q in ("child_under5", "screened", "received_rutf"):
                if q == "child_under5" or answers.get("child_under5") == survey.YES:
                    value = original.get(q) or (survey.YES if rng.random() < 0.5 else survey.NO)
                    answers[q] = _flip(value) if rng.random() < p_flip else value
        base = start
        if after_draw and row.get("drawn_at"):
            from django.utils.dateparse import parse_datetime

            drawn = parse_datetime(str(row["drawn_at"]))
            if drawn is not None:
                base = drawn.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
        when = base + timedelta(days=rng.randrange(max(1, days)), minutes=rng.randrange(8 * 60, 17 * 60))
        out.append(
            {
                "household_id": row["id"],
                "lat": row["lat"],
                "lon": row["lon"],
                "visited_at": when.isoformat(),
                "answers": answers,
                "enumerator": f"sim-backchecker-{1 + int(rng.random() * 2)}",
            }
        )
    return out


# --- field days ----------------------------------------------------------------------------------


def _field_date(issued_at, day: int):
    """The ``day``-th field day (1-based) after a batch is issued, skipping Sundays."""
    from django.utils.dateparse import parse_datetime

    issued = parse_datetime(str(issued_at)) if not hasattr(issued_at, "year") else issued_at
    d = issued.replace(hour=0, minute=0, second=0, microsecond=0)
    left = int(day)
    while left > 0:
        d = d + timedelta(days=1)
        if d.weekday() != 6:
            left -= 1
    return d
