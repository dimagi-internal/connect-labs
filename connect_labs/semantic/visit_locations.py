"""Where visits were recorded: per-worker location patterns, as of a run's date.

KC Pulse's location view asks, per worker, how often a follow-up visit was recorded away
from the baby's usual place and beside the household the worker recorded just before or
after, how much of the worker's recording happened at a single place, and how quickly
the worker moved from one household to the next.

Why this is not a registry measure: the figures rest on a per-entity median position
joined back to each visit, on the neighbouring HOUSEHOLD in the worker's day (not the
neighbouring row), and on the densest 100 m circle among a worker's visits. None of those
is an additive count over entities, and a registry's window columns run before the report
date is applied. So, like `dq_flags.py`, they are computed here in plain Python over one
visit-level pipeline's rows and stored on the saved run (`snapshot.visitLocations`).

Visits after the report date are dropped BEFORE anything is computed, so a later visit
can never move an earlier report's usual place, neighbour or densest spot.

Off unless a workflow's builder spec declares it::

    visit_locations:
      pipeline: location_visits
      registration_xmlns: "http://openrosa.org/formdesigner/<id>"
      visit_xmlns: ["http://openrosa.org/formdesigner/<id>", ...]
      groups:
        - name: LLO A
          opportunities: [1, 2]
          tz_hours: 3                       # local days and times
          no_caregiver_opportunities: [1]   # their app has no caregiver case id
          same_person: {<second username>: <first username>}

A worker's figures pool every opportunity in the group. No coordinate is stored on the
run, only counts and percentages: a saved run is read more widely than visit rows are.
"""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from numbers import Real
from typing import Any

import numpy as np

# The field names this module reads from each visit row (the pipeline's field names),
# beside the `username` and `opportunity_id` every row carries.
FIELDS = (
    "form_id",
    "xmlns",
    "time_start_raw",
    "location_raw",
    "main_case_id",
    "sub0_case_id",
    "sub0_case_type",
    "visit_number_raw",
    "reg_status",
    "caregiver_case_id",
    "mother_name_key",
    "mother_phone_key",
)

DEFAULTS: dict[str, Any] = {
    "window_days": 28,
    # A visit further than this from the usual place is "away".
    "home_metres": 100,
    # ... and "at another household's place" when this close to the household before/after.
    "near_metres": 200,
    # Radius of the busiest spot.
    "spot_metres": 100,
    "quick_minutes": 10,
    # Located visits an entity needs before its visits are checked against its usual place.
    "min_entity_visits": 3,
    # Checked visits a worker needs before the percentages are given.
    "min_checked": 50,
    # The case type a registration form's first subcase must have to be the entity.
    "entity_case_type": "child",
}

_KEYS = frozenset(DEFAULTS) | {"pipeline", "registration_xmlns", "visit_xmlns", "groups"}
_GROUP_KEYS = frozenset({"name", "opportunities", "tz_hours", "no_caregiver_opportunities", "same_person"})

_EARTH_DIAMETER_M = 12_742_000
_NUMBER = re.compile(r"-?[0-9]+(\.[0-9]+)?")
_MULTIPLE = re.compile(r"\s*[0-9]+\s*/\s*([0-9]+)")


# ── The spec ─────────────────────────────────────────────────────────────────


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def problems(spec: Any) -> list[str]:
    """Everything wrong with a declared `visit_locations` block, empty when usable."""
    label = "visit_locations"
    if not isinstance(spec, dict):
        return [f"{label}: must be a mapping"]
    out = [f"{label}.{k}: unknown key; expected one of {sorted(_KEYS)}" for k in sorted(set(spec) - _KEYS, key=str)]
    for key in ("pipeline", "registration_xmlns"):
        if not isinstance(spec.get(key), str) or not spec[key]:
            out.append(f"{label}.{key}: required, a string")
    xmlns = spec.get("visit_xmlns")
    if not isinstance(xmlns, list) or not xmlns or not all(isinstance(x, str) and x for x in xmlns):
        out.append(f"{label}.visit_xmlns: required, a non-empty list of strings")
    for key, default in DEFAULTS.items():
        value = spec.get(key, default)
        if isinstance(default, str):
            if not isinstance(value, str) or not value:
                out.append(f"{label}.{key}: must be a string")
        elif isinstance(value, bool) or not isinstance(value, Real) or not value > 0:
            out.append(f"{label}.{key}: must be a number above 0")
        elif key in ("window_days", "min_entity_visits", "min_checked") and not _is_int(value):
            out.append(f"{label}.{key}: must be a whole number")

    groups = spec.get("groups")
    if not isinstance(groups, list) or not groups:
        return out + [f"{label}.groups: required, a non-empty list"]
    names: set[str] = set()
    owner: dict[int, str] = {}
    for i, g in enumerate(groups):
        where = f"{label}.groups[{i}]"
        if not isinstance(g, dict):
            out.append(f"{where}: must be a mapping")
            continue
        out += [
            f"{where}.{k}: unknown key; expected one of {sorted(_GROUP_KEYS)}"
            for k in sorted(set(g) - _GROUP_KEYS, key=str)
        ]
        name = g.get("name")
        if not isinstance(name, str) or not name:
            out.append(f"{where}.name: required, a string")
        elif name in names:
            out.append(f"{where}.name: {name!r} is used twice")
        else:
            names.add(name)
        tz = g.get("tz_hours")
        if isinstance(tz, bool) or not isinstance(tz, Real) or not -12 <= tz <= 14:
            out.append(f"{where}.tz_hours: required, a number from -12 to 14")
        opps = g.get("opportunities")
        if not isinstance(opps, list) or not opps or not all(_is_int(o) for o in opps):
            out.append(f"{where}.opportunities: required, a non-empty list of opportunity ids")
            opps = []
        for o in opps:
            if o in owner:
                out.append(f"{where}.opportunities: {o} is already in {owner[o]!r}")
            owner[o] = str(name)
        no_cg = g.get("no_caregiver_opportunities", [])
        if not isinstance(no_cg, list) or not all(_is_int(o) for o in no_cg):
            out.append(f"{where}.no_caregiver_opportunities: must be a list of opportunity ids")
        elif set(no_cg) - set(opps):
            out.append(f"{where}.no_caregiver_opportunities: {sorted(set(no_cg) - set(opps))} not in opportunities")
        same = g.get("same_person", {})
        if not isinstance(same, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in same.items()):
            out.append(f"{where}.same_person: must map a username to a username")
        elif set(same) & set(same.values()):
            out.append(f"{where}.same_person: a username may not be on both sides")
    return out


# ── Parsing ──────────────────────────────────────────────────────────────────


def _day(v: Any) -> date:
    if isinstance(v, datetime):
        return v.date()
    return v if isinstance(v, date) else date.fromisoformat(str(v)[:10])


def _when_ms(v: Any) -> int | None:
    """Epoch milliseconds (finer fractions dropped); a time without an offset is UTC."""
    if not v:
        return None
    try:
        t = v if isinstance(v, datetime) else datetime.fromisoformat(str(v).strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    return (t - datetime(1970, 1, 1, tzinfo=timezone.utc)) // timedelta(milliseconds=1)


def _gps(v: Any) -> tuple[float, float] | None:
    parts = str(v or "").split()
    if len(parts) < 2 or not (_NUMBER.fullmatch(parts[0]) and _NUMBER.fullmatch(parts[1])):
        return None
    lat, lon = float(parts[0]), float(parts[1])
    if abs(lat) > 90 or abs(lon) > 180 or (lat == 0 and lon == 0):
        return None
    return lat, lon


def _metres(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat1, lon1, lat2, lon2 = map(math.radians, (*a, *b))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return _EARTH_DIAMETER_M * math.asin(min(1.0, math.sqrt(h)))


def _median(values: list[float]) -> float:
    s = sorted(values)
    return (s[(len(s) - 1) // 2] + s[len(s) // 2]) / 2


def _pct(n: int, d: int) -> float | None:
    """A percentage to one decimal, halves up."""
    return math.floor((100 * n / d + 1e-12) * 10 + 0.5) / 10 if d else None


def _by_time(v: dict) -> tuple:
    return v["ms"], v["form_id"]


def _visits(rows: list[dict], group: dict, cfg: dict, end: date) -> list[dict]:
    """The group's visit forms up to `end` (a local day), each once, parsed."""
    offset = timedelta(hours=group["tz_hours"])
    epoch = datetime(1970, 1, 1)
    opps = {int(o) for o in group["opportunities"]}
    same = group.get("same_person") or {}
    kinds = {cfg["registration_xmlns"], *cfg["visit_xmlns"]}
    seen: set[str] = set()
    out = []
    for r in rows:
        if r.get("xmlns") not in kinds or r.get("opportunity_id") is None or int(r["opportunity_id"]) not in opps:
            continue
        ms = _when_ms(r.get("time_start_raw"))
        form_id = str(r.get("form_id") or "")
        if ms is None or not form_id or form_id in seen:
            continue
        day = (epoch + timedelta(milliseconds=ms) + offset).date()
        if day > end:
            continue
        seen.add(form_id)
        is_reg = r["xmlns"] == cfg["registration_xmlns"]
        entity = r.get("sub0_case_id") if is_reg and r.get("sub0_case_type") == cfg["entity_case_type"] else None
        number = str(r.get("visit_number_raw") if r.get("visit_number_raw") is not None else "")
        multiple = _MULTIPLE.match(str(r.get("reg_status") or ""))
        username = r.get("username")
        out.append(
            {
                "form_id": form_id,
                "worker": same.get(username, username) or None,
                "opp": int(r["opportunity_id"]),
                # A form with no case is its own entity: it must not pool with others.
                "entity": entity or r.get("main_case_id") or f"form:{form_id}",
                "caregiver": r.get("caregiver_case_id") or None,
                "name": r.get("mother_name_key") or None,
                "phone": r.get("mother_phone_key") or None,
                "is_reg": is_reg,
                "first_visit": bool(re.fullmatch("[0-9]+", number)) and int(number) == 1,
                "multiple": bool(multiple) and int(multiple.group(1)) >= 2,
                "ms": ms,
                "day": day,
                "gps": _gps(r.get("location_raw")),
                "checked": False,
                "away": False,
                "at_other": False,
                "quick": False,
                "day_n": 0,
            }
        )
    return out


# ── The calculation ──────────────────────────────────────────────────────────


def _place_entities(visits: list[dict], group: dict, cfg: dict) -> dict[tuple, set]:
    """Give every visit its household and, where located, its distance from the entity's
    usual place. Returns {household: its entities}."""
    no_caregiver = {int(o) for o in group.get("no_caregiver_opportunities") or []}
    entities: dict[str, list[dict]] = defaultdict(list)
    for v in visits:
        entities[v["entity"]].append(v)
    households: dict[tuple, set] = defaultdict(set)
    for entity, vs in entities.items():
        vs.sort(key=lambda v: (not v["is_reg"], *_by_time(v)))
        head = vs[0]
        caregiver = next((v["caregiver"] for v in vs if v["caregiver"]), None)
        if caregiver and head["opp"] not in no_caregiver:
            household = ("caregiver", caregiver)
        elif head["is_reg"] and head["name"] and head["phone"]:
            household = ("mother", head["phone"], head["name"])
        else:
            household = ("entity", entity)
        households[household].add(entity)
        multiple = any(v["multiple"] for v in vs)
        for v in vs:
            v["household"], v["multiple"] = household, multiple

        located = sorted((v for v in vs if v["gps"]), key=_by_time)
        later = []
        for i, v in enumerate(located):
            if not (i == 0 or v["is_reg"] or v["first_visit"]):
                later.append(v)
                v["checked"] = len(located) >= cfg["min_entity_visits"]
        # The usual place: the median position of the visits after the first (all, if none).
        basis = later or located
        if basis:
            usual = (_median([v["gps"][0] for v in basis]), _median([v["gps"][1] for v in basis]))
            for v in later:
                v["away"] = v["checked"] and _metres(v["gps"], usual) > cfg["home_metres"]
    return households


def _walk_days(visits: list[dict], cfg: dict) -> None:
    """Compare each located visit with the household before and after it that day."""
    days: dict[tuple, list[dict]] = defaultdict(list)
    for v in visits:
        if v["gps"]:
            days[(v["worker"], v["day"])].append(v)
    for vs in days.values():
        vs.sort(key=_by_time)
        runs: list[list[dict]] = []
        for i, v in enumerate(vs):
            v["day_n"] = len(vs)
            if i and vs[i - 1]["household"] == v["household"]:
                runs[-1].append(v)
                continue
            v["quick"] = i > 0 and (v["ms"] - vs[i - 1]["ms"]) < cfg["quick_minutes"] * 60_000
            runs.append([v])
        for i, run in enumerate(runs):
            beside = ([runs[i - 1][-1]] if i else []) + ([runs[i + 1][0]] if i + 1 < len(runs) else [])
            for v in run:
                v["at_other"] = v["away"] and any(_metres(v["gps"], b["gps"]) <= cfg["near_metres"] for b in beside)


def _busiest_spot(points: list[tuple[float, float]], metres: float) -> int:
    """The most visits within `metres` of any one visit."""
    counted = Counter(points)
    at = np.radians(np.array(list(counted), dtype=float))
    weight = np.array(list(counted.values()))
    lat, lon = at[:, 0], at[:, 1]
    cos = np.cos(lat)
    best = 0
    for i in range(len(weight)):
        h = np.sin((lat - lat[i]) / 2) ** 2 + cos * cos[i] * np.sin((lon - lon[i]) / 2) ** 2
        near = _EARTH_DIAMETER_M * np.arcsin(np.minimum(1.0, np.sqrt(h))) <= metres
        best = max(best, int(weight[near].sum()))
    return best


def _worker(username: str, vs: list[dict], households: dict, cfg: dict) -> dict:
    located = [v for v in vs if v["gps"]]
    checked = sum(v["checked"] for v in located)
    row: dict[str, Any] = {
        "username": username,
        "opps": sorted({v["opp"] for v in vs}),
        "firstDay": min(v["day"] for v in vs).isoformat(),
        "lastDay": max(v["day"] for v in vs).isoformat(),
        "days": len({v["day"] for v in vs}),
        "forms": len(vs),
        "located": len(located),
        "checked": checked,
        "scored": checked >= cfg["min_checked"],
    }
    if not row["scored"]:
        return row
    by_entity = {v["entity"]: v for v in vs}
    at_other = sum(v["at_other"] for v in located)
    away_alone = sum(v["away"] and not v["at_other"] for v in located)
    quick = sum(v["quick"] for v in located)
    quick_of = sum(v["day_n"] >= 2 for v in located)
    spot = _busiest_spot([v["gps"] for v in located], cfg["spot_metres"])
    multiples = sum(v["multiple"] or len(households[v["household"]]) >= 2 for v in by_entity.values())
    row.update(
        atOther=at_other,
        awayAlone=away_alone,
        quick=quick,
        quickOf=quick_of,
        spot=spot,
        entities=len(by_entity),
        multiples=multiples,
        pctAtOther=_pct(at_other, checked),
        pctAwayAlone=_pct(away_alone, checked),
        pctQuick=_pct(quick, quick_of),
        pctSpot=_pct(spot, len(located)),
        pctMultiples=_pct(multiples, len(by_entity)),
    )
    return row


def _period(visits: list[dict], households: dict, cfg: dict, start: date | None) -> list[dict]:
    by_worker: dict[str, list[dict]] = defaultdict(list)
    for v in visits:
        if v["worker"] and (start is None or v["day"] >= start):
            by_worker[v["worker"]].append(v)
    return [_worker(u, by_worker[u], households, cfg) for u in sorted(by_worker)]


def compute(rows: list[dict], *, as_of: str | date, spec: dict) -> dict:
    """Every group's workers, over the window ending on `as_of` and over all time to it.

    Usual places, households and neighbours always come from everything up to `as_of`;
    the window only chooses which visits are counted.
    """
    found = problems(spec)
    if found:
        raise ValueError("; ".join(found))
    cfg = {**DEFAULTS, **spec}
    end = _day(as_of)
    start = end - timedelta(days=cfg["window_days"] - 1)
    groups = []
    for group in cfg["groups"]:
        visits = _visits(rows, group, cfg, end)
        households = _place_entities(visits, group, cfg)
        _walk_days(visits, cfg)
        groups.append(
            {
                "name": group["name"],
                "opps": sorted(int(o) for o in group["opportunities"]),
                "window": _period(visits, households, cfg, start),
                "cumulative": _period(visits, households, cfg, None),
            }
        )
    return {
        "asOf": end.isoformat(),
        "window": {"start": start.isoformat(), "end": end.isoformat(), "days": cfg["window_days"]},
        "config": {k: cfg[k] for k in DEFAULTS},
        "groups": groups,
    }
