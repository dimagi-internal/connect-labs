"""Worker data-quality flags: patterns honest data rarely produces.

KC Pulse Phase 2 metric "3+ Data Quality Flags" (KC Metrics Mode spec). Eight flags
across four domains are computed per PERSON over a rolling window (28 days by
default) ending on the run's as-of date, pooled across every opportunity the person
worked in. A flag is assessed only when the person meets its minimum sample; a
person is scored only with enough flags assessed; and a scored person is red with
3+ flags tripped, yellow with 2, green otherwise. Every opportunity, LLO and the
programme report the share of their scored people who are red.

Why this is not a registry measure: three flags need a statistic of a person's
visits that no additive count can carry (the share held by the most common value,
same-day pairs of different children, any other child's visit within 50 m), and the
aggregate is a share of PEOPLE, not of cases. So the figures are computed here, in
plain Python over the visit-level rows of one pipeline, and stored on the saved run
beside the registry's payload (`snapshot.dqFlags`).

Every threshold, minimum and window is config (`DEFAULTS`, overridable per field
from the builder spec), so a cut-off panel can retune them without a code change.

Input rows are a visit-level pipeline's rows: one per form, carrying `username`,
`opportunity_id`, `visit_date` and the fields named in `FIELDS`.
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from typing import Any

# The field names this module reads from each visit row (the pipeline's field names).
FIELDS = (
    "form_name",
    "baby_id",
    "visit_type",
    "visit_number",
    "child_alive",
    "kmc_status",
    "weight_visit",
    "weight_reg",
    "breath_count",
    "heart_rate",
    "temperature",
    "feeds_24h",
    "kmc_hours",
    "kmc_hours_secondary",
    "danger_sign_positive",
    "time_start",
    "time_end",
    "location",
)

DEFAULTS: dict[str, Any] = {
    "window_days": 28,
    "visit_form": "Record Visit Details",
    "registration_form_pattern": ("registration", "register"),
    "kmc_visit_type": "KMC Visit",
    "min_assessed": 5,
    "red_at": 3,
    "yellow_at": 2,
    "flags": {
        # F1 weight rounding: share of weights that are multiples of `step` g.
        "f1": {"share": 0.30, "step": 100, "min": 20},
        # F2 same weight, same day: identical weights among same-day pairs of
        # different children.
        "f2": {"share": 0.15, "min_pairs": 20},
        # F3 vital-sign rounding: breath + heart counts ending in 0 or 5, or whole
        # temperatures.
        "f3": {"count_share": 0.50, "min_counts": 20, "temp_share": 0.50, "min_temps": 10},
        # F4 vital signs don't vary: modal value holds `share` of readings for at
        # least `of` of breath, heart rate, temperature.
        "f4": {"share": 0.50, "of": 2, "min_kmc_visits": 15},
        # F5 recall answers don't vary: modal feeds, or modal KMC hours.
        "f5": {"share": 0.70, "min_kmc_visits": 15},
        # F6 form too fast: continuing visits shorter than `minutes`.
        "f6": {"share": 0.20, "minutes": 3, "min": 10},
        # F7 visits too close together: within `minutes` of the previous visit to a
        # different child, or within `metres` of another child's visit that day.
        "f7": {
            "share": 0.25,
            "minutes": 15,
            "metres": 50,
            "min": 10,
            "include_registrations": False,
            "from_visit_number": 1,
        },
        # F8 danger signs never recorded.
        "f8": {"min_kmc_visits": 50},
    },
}

DOMAINS = {
    "f1": "Weight",
    "f2": "Weight",
    "f3": "Vital signs",
    "f4": "Vital signs",
    "f5": "Recall answers",
    "f6": "Visit timing",
    "f7": "Visit timing",
    "f8": "Danger signs",
}

FLAG_IDS = tuple(DOMAINS)


def resolve_config(spec: dict | None) -> dict:
    """DEFAULTS with the spec's overrides applied field by field (flags merged per flag)."""
    spec = dict(spec or {})
    out = {k: v for k, v in DEFAULTS.items() if k != "flags"}
    out.update({k: v for k, v in spec.items() if k in DEFAULTS and k != "flags"})
    flags = {}
    for fid, base in DEFAULTS["flags"].items():
        flags[fid] = {**base, **((spec.get("flags") or {}).get(fid) or {})}
    out["flags"] = flags
    return out


# ── Parsing ──────────────────────────────────────────────────────────────────


def _num(v) -> float | None:
    if v is None or v == "":
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def _int(v) -> int | None:
    x = _num(v)
    return int(x) if x is not None and x == int(x) else None


def _when(v) -> datetime | None:
    if not v:
        return None
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        return None


def _day(v) -> date | None:
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    if not v:
        return None
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        return None


def _gps(v) -> tuple[float, float] | None:
    parts = str(v or "").split()
    if len(parts) < 2:
        return None
    lat, lon = _num(parts[0]), _num(parts[1])
    return (lat, lon) if lat is not None and lon is not None else None


def _metres(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Equirectangular distance: exact enough at tens of metres."""
    dlat = math.radians(b[0] - a[0])
    dlon = math.radians(b[1] - a[1]) * math.cos(math.radians((a[0] + b[0]) / 2))
    return 6_371_000 * math.hypot(dlat, dlon)


def _mode_share(values: list) -> float:
    if not values:
        return 0.0
    return Counter(values).most_common(1)[0][1] / len(values)


# ── One person's flags ───────────────────────────────────────────────────────


def _visit_rows(rows: list[dict], cfg: dict) -> list[dict]:
    """Normalise the raw rows once: types, form kind, and the parsed values."""
    pats = tuple(p.lower() for p in cfg["registration_form_pattern"])
    out = []
    for r in rows:
        name = str(r.get("form_name") or "")
        is_visit = name == cfg["visit_form"]
        is_reg = not is_visit and any(p in name.lower() for p in pats)
        if not (is_visit or is_reg):
            continue
        kmc = is_visit and r.get("visit_type") == cfg["kmc_visit_type"]
        vitals_ok = kmc or is_reg
        weight = _num(r.get("weight_visit")) if kmc else (_num(r.get("weight_reg")) if is_reg else None)
        kh1 = _int(r.get("kmc_hours")) if kmc else None
        out.append(
            {
                "opp": r.get("opportunity_id"),
                "day": _day(r.get("visit_date")),
                "baby": r.get("baby_id"),
                "is_visit": is_visit,
                "is_reg": is_reg,
                "kmc": kmc,
                "cont": is_visit and r.get("child_alive") == "yes" and r.get("kmc_status") == "continue",
                "visit_number": str(r.get("visit_number") or ""),
                "w": weight,
                "br": _num(r.get("breath_count")) if vitals_ok else None,
                "hr": _num(r.get("heart_rate")) if vitals_ok else None,
                "t": _num(r.get("temperature")) if vitals_ok else None,
                "feeds": _int(r.get("feeds_24h")) if kmc else None,
                "kh": (kh1 + (_int(r.get("kmc_hours_secondary")) or 0)) if kh1 is not None else None,
                "dsp": r.get("danger_sign_positive") == "yes" and (kmc or is_reg),
                "ts": _when(r.get("time_start")),
                "te": _when(r.get("time_end")),
                "gps": _gps(r.get("location")),
            }
        )
    return out


def _flag(state_value: bool | None, value: float | None, n: int, threshold: float | None) -> dict:
    state = "not_assessed" if state_value is None else ("tripped" if state_value else "passed")
    return {"state": state, "value": value, "n": n, "threshold": threshold}


def person_flags(visits: list[dict], cfg: dict) -> dict[str, dict]:
    """The eight flags for one person's normalised visit rows (already windowed)."""
    F = cfg["flags"]
    out: dict[str, dict] = {}
    kmc_n = sum(1 for v in visits if v["kmc"])

    # F1: weights (KMC visits + registrations, never birth weight).
    ws = [v["w"] for v in visits if v["w"] is not None]
    hit = sum(1 for w in ws if w % F["f1"]["step"] == 0)
    share = hit / len(ws) if ws else None
    out["f1"] = _flag(
        share >= F["f1"]["share"] if len(ws) >= F["f1"]["min"] else None, share, len(ws), F["f1"]["share"]
    )

    # F2: same-day pairs of different children, per weight record.
    by_day: dict = defaultdict(list)
    for v in visits:
        if v["w"] is not None and v["baby"]:
            by_day[v["day"]].append((v["baby"], v["w"]))
    pairs = same = 0
    for recs in by_day.values():
        for i in range(len(recs)):
            for j in range(i + 1, len(recs)):
                if recs[i][0] != recs[j][0]:
                    pairs += 1
                    same += recs[i][1] == recs[j][1]
    share = same / pairs if pairs else None
    out["f2"] = _flag(
        share >= F["f2"]["share"] if pairs >= F["f2"]["min_pairs"] else None, share, pairs, F["f2"]["share"]
    )

    # F3: counts ending in 0 or 5; whole-degree temperatures.
    counts = [x for v in visits for x in (v["br"], v["hr"]) if x is not None]
    temps = [v["t"] for v in visits if v["t"] is not None]
    c_share = sum(1 for x in counts if x % 5 == 0) / len(counts) if counts else None
    t_share = sum(1 for t in temps if t == int(t)) / len(temps) if temps else None
    c_ok, t_ok = len(counts) >= F["f3"]["min_counts"], len(temps) >= F["f3"]["min_temps"]
    state = None
    if c_ok or t_ok:
        state = (c_ok and c_share >= F["f3"]["count_share"]) or (t_ok and t_share >= F["f3"]["temp_share"])
    out["f3"] = _flag(
        state,
        max(x for x in (c_share, t_share) if x is not None) if counts or temps else None,
        len(counts) + len(temps),
        F["f3"]["count_share"],
    )

    # F4: the modal value of each vital, KMC visits only.
    kv = [v for v in visits if v["kmc"]]
    shares = {k: _mode_share([v[k] for v in kv if v[k] is not None]) for k in ("br", "hr", "t")}
    held = sum(1 for s in shares.values() if s >= F["f4"]["share"])
    out["f4"] = _flag(
        held >= F["f4"]["of"] if kmc_n >= F["f4"]["min_kmc_visits"] else None,
        max(shares.values()),
        kmc_n,
        F["f4"]["share"],
    )

    # F5: the modal recall answer, KMC visits only (KMC hours: visit 2 onward, where asked).
    s_feeds = _mode_share([v["feeds"] for v in visits if v["feeds"] is not None])
    s_kh = _mode_share([v["kh"] for v in visits if v["kh"] is not None])
    out["f5"] = _flag(
        max(s_feeds, s_kh) >= F["f5"]["share"] if kmc_n >= F["f5"]["min_kmc_visits"] else None,
        max(s_feeds, s_kh),
        kmc_n,
        F["f5"]["share"],
    )

    # F6: continuing-visit forms shorter than `minutes`.
    durs = [(v["te"] - v["ts"]) for v in visits if v["cont"] and v["ts"] and v["te"]]
    short = sum(1 for d in durs if d < timedelta(minutes=F["f6"]["minutes"]))
    share = short / len(durs) if durs else None
    out["f6"] = _flag(
        share >= F["f6"]["share"] if len(durs) >= F["f6"]["min"] else None, share, len(durs), F["f6"]["share"]
    )

    # F7: close in time to the previous visit to a different child, or close in space
    # to any other child's visit that day.
    f7 = F["f7"]
    seq = [
        v
        for v in visits
        if v["ts"]
        and (v["is_visit"] or (f7["include_registrations"] and v["is_reg"]))
        and not (int(f7["from_visit_number"]) > 1 and v["visit_number"] == "1")
    ]
    seq.sort(key=lambda v: v["ts"])
    by_day = defaultdict(list)
    for v in seq:
        by_day[v["day"]].append(v)
    hits = 0
    for i, v in enumerate(seq):
        near_time = (
            i > 0
            and v["ts"] - seq[i - 1]["ts"] <= timedelta(minutes=f7["minutes"])
            and seq[i - 1]["baby"] != v["baby"]
        )
        near_place = v["gps"] is not None and any(
            o is not v
            and o["baby"] != v["baby"]
            and o["gps"] is not None
            and _metres(v["gps"], o["gps"]) <= f7["metres"]
            for o in by_day[v["day"]]
        )
        hits += near_time or near_place
    share = hits / len(seq) if seq else None
    out["f7"] = _flag(share >= f7["share"] if len(seq) >= f7["min"] else None, share, len(seq), f7["share"])

    # F8: no danger sign recorded on any KMC visit or registration.
    dsp = sum(1 for v in visits if v["dsp"])
    out["f8"] = _flag(dsp == 0 if kmc_n >= F["f8"]["min_kmc_visits"] else None, float(dsp), kmc_n, None)
    return out


def _band(assessed: int, tripped: int, cfg: dict) -> str:
    if assessed < cfg["min_assessed"]:
        return "insufficient"
    if tripped >= cfg["red_at"]:
        return "red"
    if tripped >= cfg["yellow_at"]:
        return "yellow"
    return "green"


# ── The whole cohort ─────────────────────────────────────────────────────────


def compute(rows: list[dict], *, as_of: str | date, llo_map: dict | None = None, spec: dict | None = None) -> dict:
    """Flags for every person with a visit in the window, and their roll-ups.

    `llo_map` is {opportunity id: LLO}. A person counts at an opportunity when they
    have a visit there in the window; at an LLO or the programme they count once.
    """
    cfg = resolve_config(spec)
    end = _day(as_of)
    start = end - timedelta(days=int(cfg["window_days"]) - 1)
    llo_of = {int(k): v for k, v in (llo_map or {}).items()}

    by_person: dict[str, list[dict]] = defaultdict(list)
    for v, username in _with_usernames(rows, cfg, start, end):
        by_person[username].append(v)

    people = []
    for username in sorted(by_person):
        vs = by_person[username]
        flags = person_flags(vs, cfg)
        assessed = sum(1 for f in flags.values() if f["state"] != "not_assessed")
        tripped = sum(1 for f in flags.values() if f["state"] == "tripped")
        opps = sorted({int(v["opp"]) for v in vs if v["opp"] is not None})
        people.append(
            {
                "username": username,
                "opps": opps,
                "llos": sorted({llo_of[o] for o in opps if o in llo_of}),
                "flags": flags,
                "assessed": assessed,
                "tripped": tripped,
                "band": _band(assessed, tripped, cfg),
                "domains": sorted({DOMAINS[f] for f, x in flags.items() if x["state"] == "tripped"}),
                "visits": len(vs),
            }
        )

    def roll(members: list[dict]) -> dict:
        scored = [p for p in members if p["band"] != "insufficient"]
        red = sum(1 for p in scored if p["band"] == "red")
        return {
            "workers": len(members),
            "scored": len(scored),
            "notScored": len(members) - len(scored),
            "red": red,
            "yellow": sum(1 for p in scored if p["band"] == "yellow"),
            "green": sum(1 for p in scored if p["band"] == "green"),
            "pctRed": (red / len(scored)) if scored else None,
            "flags": {
                f: {
                    "tripped": sum(1 for p in members if p["flags"][f]["state"] == "tripped"),
                    "assessed": sum(1 for p in members if p["flags"][f]["state"] != "not_assessed"),
                }
                for f in FLAG_IDS
            },
        }

    opp_ids = sorted({o for p in people for o in p["opps"]})
    llos = sorted({name for p in people for name in p["llos"]})
    return {
        "asOf": end.isoformat(),
        "window": {"start": start.isoformat(), "end": end.isoformat(), "days": int(cfg["window_days"])},
        "config": cfg,
        "domains": DOMAINS,
        "programme": roll(people),
        "byLLO": [{"llo": name, **roll([p for p in people if name in p["llos"]])} for name in llos],
        "byOpp": [{"opp": o, "llo": llo_of.get(o), **roll([p for p in people if o in p["opps"]])} for o in opp_ids],
        "byWorker": people,
    }


def _with_usernames(rows: list[dict], cfg: dict, start: date, end: date):
    """(normalised visit, username) for each in-window visit row, rows without a
    username dropped."""
    for raw in rows:
        username = raw.get("username")
        if not username:
            continue
        norm = _visit_rows([raw], cfg)
        if not norm:
            continue
        v = norm[0]
        if v["day"] and start <= v["day"] <= end:
            yield v, str(username)
