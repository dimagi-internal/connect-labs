"""Grade a semantic evaluation into a saved-run payload. One builder, any registry.

WHY THIS IS NOT A TEMPLATE FILE. The thing it replaces was
`workflow/templates/kmc_snapshot.py`: 351 lines of hand-written Python that
re-implemented the KMC render's `buildSnapshot()`/`cEntry()` in a second language,
in a per-template file, requiring a DEPLOY to change. That existed because the
framework's only dynamic snapshot source (`snapshot_inputs` on the definition) can
COPY -- pipeline rows, state keys, workers, verbatim -- and cannot COMPUTE. There
was no declarative way to say "snapshot = evaluate(registry, scopes)", so a repo
hook was the only route to a computed snapshot.

Almost none of that file was KMC-specific. Its banding already read registry data
(`meta.bands`, `meta.direction`, `meta.min_denominator`); what was hardcoded was
four things -- a default min-denominator, a 0.45 coverage floor, `if ind_id ==
"C16"`, and three credibility keys -- and every one of them is now registry or spec
data. So this module grades whatever registry it is handed, and a template opts in
by DECLARING a spec rather than shipping code:

    snapshot_inputs:
      builder: semantic_snapshot
      series:  C
      scopes:  [programme, llo, opportunity, flw, month, llo_month, opportunity_month]
      case_index: {pipeline: children, fields: [entity_id, username, ...]}
      credibility: {C14: mortality_recording_credible, C18: completion_recording_credible}

That spec lives on the workflow definition, so it is patchable through
`workflow_update_definition` with no deploy -- which is the whole point.

PARITY IS STILL THE RISK, and it is now structural rather than clerical. A snapshot
that disagrees with the live view is a funder-facing dashboard whose colours differ
from the one it was captured from. Previously the defence was a hand-port kept in
step by review; now both sides read the SAME registry through `measure_catalog`, so
there is one copy of every threshold. `PARITY.md` and `tests/test_snapshot.py` pin
the grading branches.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from connect_labs.semantic import cohorts, gates
from connect_labs.semantic import targets as _targets
from connect_labs.semantic.compiler import anchor_month_column

# `grade`'s answer when a measure has no row at all.
_NODATA = "nodata"
# The minimum-denominator precedence: the measure's own `min_denominator`, then the
# spec's `min_denominator_default`, then the REGISTRY's `defaults.min_denominator`
# (passed to `build` as `registry_min_denominator`). There is no engine-wide
# number: KMC's 25 -- its render's `var MIN_DEN = 25` -- is declared in its
# indicators document, and supplied by `legacy.py` for records saved before it was.
# The render joins an FLW's (opportunity, username) with this. It is the selection
# identity for the worker table, so it has to match exactly.
FLW_SEP = "::"


def _activity(cases: list[dict]) -> dict:
    """`firstVisit` / `lastVisit`: the earliest first visit and the latest last visit
    over some cases (ISO dates), or None. The one fact each drill level shows that
    otherwise needs the whole case list."""
    firsts = [str(c.get("first_visit_date"))[:10] for c in cases if c.get("first_visit_date")]
    lasts = [str(c.get("last_visit_date"))[:10] for c in cases if c.get("last_visit_date")]
    return {"firstVisit": min(firsts) if firsts else None, "lastVisit": max(lasts) if lasts else None}


def band_of(direction: str | None, bands: Any, value: Any) -> str:
    """Which band a value falls in, by the measure's own direction and thresholds."""
    if value is None:
        return _NODATA
    try:
        x = float(value)
    except (TypeError, ValueError):
        return _NODATA
    if x != x:  # NaN
        return _NODATA
    if not bands:
        return "unbanded"
    if direction == "higher":
        return "green" if x >= bands[0] else ("yellow" if x >= bands[1] else "red")
    if direction == "lower":
        return "green" if x <= bands[0] else ("yellow" if x <= bands[1] else "red")
    if direction == "mid2":
        # Two-sided. Guard the SHAPE: a one-dimensional band here would read as
        # 'unbanded', which is the single outcome a two-sided mortality band exists
        # to prevent (KMC mortality: under ~2% means deaths are not recorded, not
        # that babies live).
        if not bands or not isinstance(bands[0], (list, tuple)) or len(bands[0]) != 2:
            return "unbanded"
        if bands[0][0] <= x <= bands[0][1]:
            return "green"
        if len(bands) > 1 and isinstance(bands[1], (list, tuple)) and len(bands[1]) == 2:
            if bands[1][0] <= x <= bands[1][1]:
                return "yellow"
        return "red"
    return "unbanded"


def pool(
    measure: dict,
    rows: list[dict],
    *,
    min_denominator_default: int | None = None,
) -> dict:
    """One entry pooled ACROSS scope rows: sum the numerators, sum the denominators.

    Not the mean of the rates -- a mean would weight a 20-case LLO like a
    2,000-case one. Ports the render's `cPooled`.

    This cannot be reconstructed from a saved run's graded cells, which is why the
    builder computes it rather than leaving it to the render: a row whose own band
    is `insufficient` or `notinapp` still CONTRIBUTES its numerator and denominator
    here, but stores `value: null`. Pooling from stored values would silently drop
    exactly those rows and move the headline figure.
    """
    mid = measure["id"]
    out: dict[str, Any] = {"id": measure["indicator"], "n": 0, "value": None, "band": _NODATA}
    num = den = 0.0
    any_row = False
    for r in rows:
        nu, de = r.get(f"{mid}_numerator"), r.get(f"{mid}_denominator")
        if nu is None or de is None:
            continue
        any_row = True
        num += float(nu)
        den += float(de)
    if not any_row or not den:
        return out
    out["n"] = int(den)
    pct = 100.0 * num / den
    min_den = measure.get("min_denominator") or min_denominator_default
    if min_den and den < min_den:
        out["band"] = "insufficient"
        return out
    out["band"] = band_of(measure.get("direction"), measure.get("bands"), pct)
    out["value"] = pct / 100 if measure.get("unit") == "%" else pct
    return out


def scope_opps(row: dict, llo_map: dict[int, str]) -> list[int] | None:
    """Which opportunities a scope row covers, for the availability gate."""
    scope = row.get("scope")
    if scope in ("opportunity", "flw"):
        oid = row.get("opportunity_id")
        return [int(oid)] if oid is not None else None
    if scope == "llo":
        return [o for o, l in llo_map.items() if l == row.get("llo")]
    if scope == "worker":
        # Not a column of the row: the builder stamps the person's opportunities
        # (those with a `flw` row for the username) before grading. See worker_rows.
        return row.get("worker_opps")
    return None


def worker_rows(by_scope: dict[str, list[dict]], llo_map: dict[int, str]) -> list[dict]:
    """The `worker` scope rows of people on TWO OR MORE opportunities, each stamped
    with `worker_opps` (for the availability gate) and, when all of them sit in one
    LLO, that `llo` (for credibility).

    A person on one opportunity is already exact in byFLW -- the row would repeat
    it -- so only multi-opportunity people are kept. That bounds the stored run:
    a saved run has a size cap, and every published indicator costs bytes per row.
    """
    opps_of: dict[str, set[int]] = {}
    for r in by_scope.get("flw") or []:
        if r.get("username") is None or r.get("opportunity_id") is None:
            continue
        opps_of.setdefault(str(r["username"]), set()).add(int(r["opportunity_id"]))
    out = []
    for r in by_scope.get("worker") or []:
        opps = sorted(opps_of.get(str(r.get("username")), ()))
        if len(opps) < 2:
            continue
        llos = {llo_map.get(o) for o in opps}
        row = {**r, "worker_opps": opps}
        if len(llos) == 1 and None not in llos:
            row["llo"] = llos.pop()
        out.append(row)
    return sorted(out, key=lambda x: str(x.get("username")))


def llo_of_row(row: dict, llo_map: dict[int, str]) -> str | None:
    if row.get("llo"):
        return row["llo"]
    oid = row.get("opportunity_id")
    if oid is not None:
        return llo_map.get(int(oid))
    return None


def grade(
    measure: dict,
    row: dict | None,
    *,
    llo_map: dict[int, str],
    deployment: dict,
    credibility: dict[str, dict],
    min_denominator_default: int | None = None,
) -> dict:
    """One measure's cell for one scope row. Branch order is load-bearing."""
    ind_id = measure["indicator"]
    out: dict[str, Any] = {"id": ind_id, "n": 0, "value": None, "band": _NODATA}
    if not row:
        return out

    den = row.get(f"{measure['id']}_denominator")
    out["n"] = 0 if den is None else int(float(den))

    # Credibility MARKS a figure, it does not erase it — blanking hides the
    # under-recording, since pooling every LLO reads lower than credible recorders.
    llo = llo_of_row(row, llo_map)
    credible = credibility.get(ind_id)
    not_credible = bool(llo) and credible is not None and credible.get(llo) is not True

    state = gates.input_state(measure, row, scope_opps(row, llo_map), deployment=deployment)
    if state != "ok":
        out["band"] = state
        return out

    raw = row.get(measure["id"])
    if raw is None:
        return out
    try:
        rawf = float(raw)
    except (TypeError, ValueError):
        return out
    if rawf != rawf:
        return out

    min_den = measure.get("min_denominator") or min_denominator_default
    if out["n"] and min_den and out["n"] < min_den:
        out["band"] = "insufficient"
        return out

    out["band"] = "notcredible" if not_credible else band_of(measure.get("direction"), measure.get("bands"), rawf)
    out["value"] = rawf / 100 if measure.get("unit") == "%" else rawf

    # A thin-coverage footnote: the rate is computed over a self-selected minority
    # of the scope. Both the threshold and the measure it is a fraction OF come from
    # the registry (`meta.min_input_coverage` / `meta.coverage_denominator`). This
    # was `if ind_id == "C16"` against a 0.45 literal, which is a programme rule
    # (Neal's spec item 8) sitting in framework code — so a second indicator needing
    # the same treatment meant editing Python.
    floor = measure.get("min_input_coverage")
    base_id = measure.get("coverage_denominator")
    if floor and base_id:
        base = row.get(base_id)
        if base:
            coverage = out["n"] / float(base)
            if coverage < float(floor):
                out["thinDenominator"] = True
                out["coverage"] = coverage
    return out


def grade_all(row: dict | None, measures: list[dict], **kw) -> dict:
    """Every measure's cell for one scope row, keyed by indicator."""
    return {m["indicator"]: grade(m, row, **kw) for m in measures if m.get("indicator")}


def case_rows(pipelines: dict, spec: dict, llo_map: dict[int, str]) -> list[dict]:
    """Slim per-case records for the drill in a saved run.

    A live dashboard still holds the case rows in memory and reads only `.length`
    off the snapshot; a saved run has no live pipeline behind it, so a snapshot that
    carried no cases would dead-end the drill at the worker.

    Which pipeline and which fields are spec, not code: `case_index: {pipeline,
    fields}`. Deliberately SLIM — the per-visit weight series is excluded because a
    snapshot has a 5 MB hard cap and the series would not fit, and the longitudinal
    workflow fetches it live for the one case a user opens.
    """
    cfg = spec.get("case_index") or {}
    alias = cfg.get("pipeline")
    fields = cfg.get("fields") or []
    if not alias or not fields:
        return []
    source = ((pipelines or {}).get(alias) or {}).get("rows") or []
    if cfg.get("group_by"):
        return _grouped_case_rows(source, str(cfg["group_by"]), fields, llo_map)
    out = []
    for r in source:
        oid = r.get("opportunity_id")
        rec = {k: r.get(k) for k in fields if r.get(k) is not None}
        if oid is not None:
            rec["llo"] = llo_map.get(int(oid))
        out.append(rec)
    return out


def _grouped_case_rows(visits: list[dict], key: str, fields: list[str], llo_map: dict[int, str]) -> list[dict]:
    """One case record per (opportunity, entity key), folded from VISIT rows.

    A registry whose entity pipeline is visit-level (visit_quality, or any
    programme that counts over the rows every visit carries) has no per-entity rows
    to index, so the case index is folded here: `entity_id` is the entity key's
    value, dates and the visit count come from the visits, and every other field
    takes its latest non-empty value.
    """
    groups: dict[tuple, dict] = {}
    order: list[tuple] = []
    for v in sorted(visits, key=lambda r: str(r.get("visit_date") or "")):
        ident = v.get(key)
        if ident in (None, ""):
            continue
        k = (v.get("opportunity_id"), str(ident))
        g = groups.get(k)
        if g is None:
            g = groups[k] = {"entity_id": str(ident), "opportunity_id": v.get("opportunity_id"), "total_visits": 0}
            order.append(k)
        g["total_visits"] += 1
        d = str(v.get("visit_date") or "")[:10] or None
        if d:
            g.setdefault("first_visit_date", d)
            g["last_visit_date"] = d
        for f in fields:
            if f in ("entity_id", "opportunity_id", "total_visits", "first_visit_date", "last_visit_date"):
                continue
            if v.get(f) not in (None, ""):
                g[f] = v.get(f)
    out = []
    for k in order:
        rec = {f: groups[k][f] for f in fields if groups[k].get(f) is not None}
        oid = groups[k].get("opportunity_id")
        if oid is not None:
            rec["opportunity_id"] = oid
            rec["llo"] = llo_map.get(int(oid))
        out.append(rec)
    return out


# Which fields of a case-index record date the case (first present wins). Spec,
# `case_index: {date_fields: [...]}`; the default is the field pair every existing
# case index carries.
_DEFAULT_CASE_DATE_FIELDS = ("reg_date", "first_visit_date")


def case_date_fields(spec: dict) -> tuple[str, ...]:
    fields = ((spec or {}).get("case_index") or {}).get("date_fields")
    return tuple(str(f) for f in fields) if isinstance(fields, list) and fields else _DEFAULT_CASE_DATE_FIELDS


_TRUTHY = {"true", "t", "1", "yes", "y"}


def _truthy(v) -> bool:
    if isinstance(v, str):
        return v.strip().lower() in _TRUTHY
    return bool(v)


def daily_counts(
    cases: list[dict],
    spec: dict,
    llo_map: dict,
    as_of: str | None,
) -> dict:
    """Registrations by DAY for the as-of month and the month before it.

    For "this month, day by day": a running total against the month's target,
    beside last month's at the same day. Two months only, per drill scope
    (all / llo:<name>), so the payload stays a few hundred integers.

    The day is the case's first `date_fields` value -- reg_date, else the first
    visit -- which is the registry's cohort date, so a month's daily counts sum to
    what the monthly series counts. `spec.daily.flag` names a case-index field
    that must be true for a case to count (KMC: `registered`, so this sums to
    `registered_cases`); without one every dated case counts, as `weekly` does.

    Returns `{months: [previous, current], as_of, byScope: {scope: {month:
    [count per day]}}}`. The previous month's list runs its full length; the
    current month's stops at the as-of day.
    """
    day = None
    try:
        day = dt.date.fromisoformat(str(as_of)[:10]) if as_of else None
    except ValueError:
        day = None
    day = day or dt.date.today()
    cur = day.replace(day=1)
    prev = (cur - dt.timedelta(days=1)).replace(day=1)
    lengths = {
        prev.strftime("%Y-%m"): (cur - prev).days,
        cur.strftime("%Y-%m"): day.day,
    }
    spec = spec or {}
    flag = (spec.get("daily") or {}).get("flag")
    date_fields = case_date_fields(spec)

    def _blank():
        return {m: [0] * n for m, n in lengths.items()}

    by_scope: dict[str, dict[str, list[int]]] = {"all": _blank()}
    for name in sorted({x for x in (llo_map or {}).values() if x}):
        by_scope[f"llo:{name}"] = _blank()
    for c in cases or []:
        if flag and not _truthy(c.get(flag)):
            continue
        d = str(next((c.get(f) for f in date_fields if c.get(f)), None) or "")[:10]
        m, dd = d[:7], d[8:10]
        if m not in lengths or not dd.isdigit():
            continue
        i = int(dd) - 1
        if i < 0 or i >= lengths[m]:
            continue
        by_scope["all"][m][i] += 1
        llo = c.get("llo")
        if llo and f"llo:{llo}" in by_scope:
            by_scope[f"llo:{llo}"][m][i] += 1
    return {"months": list(lengths), "as_of": day.isoformat(), "byScope": by_scope}


def resolve_credibility(spec: dict, settings: dict) -> dict[str, dict]:
    """indicator -> credibility table, from the spec's mapping onto registry settings.

    The mapping is spec (`credibility: {C14: mortality_recording_credible}`) and the
    tables are registry data. Neither was: three indicator ids and three settings
    keys were baked into the template's hook.
    """
    return {ind: (settings or {}).get(key) or {} for ind, key in (spec.get("credibility") or {}).items()}


def outcome_months_spec(spec: dict) -> dict[str, list[str]]:
    """The spec's `outcome_months` ({anchor: [indicator ids]}), checked; {} when absent.

    A malformed value is refused rather than skipped: a key the author set that
    silently does nothing is the failure BUILDER_SPEC_KEYS exists to prevent.
    """
    raw = spec.get("outcome_months")
    if raw is None:
        return {}
    if not isinstance(raw, dict) or not all(
        isinstance(k, str) and isinstance(v, list) and v and all(isinstance(i, str) for i in v) for k, v in raw.items()
    ):
        raise ValueError("outcome_months must be {<month anchor>: [indicator id, ...]} with a non-empty list each")
    return {k: list(dict.fromkeys(v)) for k, v in raw.items()}


def outcome_month_scopes(spec: dict, llo_map: dict | None) -> list[str]:
    """The extra scopes `outcome_months` needs: programme and, with an llo_map, llo,
    per anchor. Opportunity and worker are left out on purpose: the stored run has a
    5 MB cap and the outcome trend is read at programme and LLO level."""
    out: list[str] = []
    for anchor in outcome_months_spec(spec):
        out.append(f"anchor_month:{anchor}")
        if llo_map:
            out.append(f"llo_anchor_month:{anchor}")
    return out


def build(
    *,
    spec: dict,
    rows: list[dict],
    measures: list[dict],
    deployment: dict,
    cases: list[dict] | None = None,
    meta: dict | None = None,
    generated_at: str | None = None,
    visit_rows: list[dict] | None = None,
    extra_series: dict[str, list[dict]] | None = None,
    as_of: str | None = None,
    registry_min_denominator: int | None = None,
    display: dict | None = None,
    embed_cases: bool = True,
    worker_names: dict | None = None,
) -> dict:
    """Assemble the saved-run payload from evaluated semantic rows.

    `visit_rows` are the visit-level pipeline rows (spec `visits_pipeline`). The
    monthly trend counts them by VISIT month -- activity -- which is a different
    grouping from the cohort month the semantic rows are built on, so it cannot
    come out of `evaluate()` and is counted here instead.

    `registry_min_denominator` is the registry's `defaults.min_denominator` (see
    `model.resolve_model`); the spec's `min_denominator_default` still wins over it.

    `embed_cases=False` leaves the case list OUT of the payload. A programme run
    grades every case but shows none: its cases are stored once, on each
    opportunity's own runs (hand-down), not again on every programme week. What
    the programme page reads off the cases -- each worker's and organisation's
    activity dates, each opportunity's benchmark anchor -- is computed here
    instead, so nothing it shows depends on the list being stored.

    `worker_names` is `{opportunity id (str): {username: display name}}`, resolved
    by the caller once per build (`snapshot_builders.worker_names`). Each worker row
    carries its `name` -- the display name, or the username when none is known --
    beside `flw`/`username`, which stay the IDENTITY: selection keys, audit payloads
    and URLs all use the username, so a name can label a worker but never stand in
    for one.
    """
    llo_map = deployment.get("llo_map") or {}
    settings = deployment.get("settings") or {}
    credibility = resolve_credibility(spec, settings)
    min_den_default = spec.get("min_denominator_default") or registry_min_denominator
    grade_kw = {
        "llo_map": llo_map,
        "deployment": deployment,
        "credibility": credibility,
        "min_denominator_default": min_den_default,
    }

    by_scope: dict[str, list[dict]] = {}
    for r in rows:
        by_scope.setdefault(r.get("scope"), []).append(r)

    measures = [m for m in measures if m.get("indicator")]
    programme = (by_scope.get("programme") or [None])[0]

    by_opp = []
    for r in sorted(by_scope.get("opportunity") or [], key=lambda x: x.get("opportunity_id") or 0):
        oid = r.get("opportunity_id")
        by_opp.append(
            {
                "opp": int(oid) if oid is not None else None,
                "llo": llo_map.get(int(oid)) if oid is not None else None,
                "rows": [],
                "ind": grade_all(r, measures, **grade_kw),
                "n": int(float(r.get("n_cases") or 0)),
            }
        )

    by_llo = []
    for r in sorted(by_scope.get("llo") or [], key=lambda x: str(x.get("llo"))):
        ind = grade_all(r, measures, **grade_kw)
        by_llo.append(
            {
                "llo": r.get("llo"),
                "rows": [],
                "ind": ind,
                "reds": sum(1 for c in ind.values() if c["band"] == "red"),
                "yellows": sum(1 for c in ind.values() if c["band"] == "yellow"),
                "opps": [o for o in by_opp if o["llo"] == r.get("llo")],
            }
        )

    cases = cases or []
    # INDEXES into `cases`, not copies of it. Holding the case dicts here as well as
    # in the flat index stored every case TWICE: measured on a 9,011-case cohort,
    # 3.07 MB each way — 6.14 MB of a 7.0 MB payload against a 5 MB cap, so the
    # snapshot was refused outright. An index list is 0.04 MB and the render
    # rehydrates it on load, so every consumer still sees case objects.
    #
    # The reference is the POSITION, deliberately not an id: a synthetic cohort
    # reuses entity ids across cloned opportunities (751 of 8,173 ids appeared under
    # more than one opp), so an id-keyed index silently drops 838 of 9,011 cases.
    names_by_opp = {str(k): v or {} for k, v in (worker_names or {}).items()}

    def _name(opp, username):
        return (names_by_opp.get(str(opp)) or {}).get(str(username)) or username

    case_idx_by_flw: dict[tuple, list[int]] = {}
    for i, c in enumerate(cases):
        case_idx_by_flw.setdefault((c.get("opportunity_id"), c.get("username")), []).append(i)

    by_flw = []
    for r in by_scope.get("flw") or []:
        opp = r.get("opportunity_id")
        username = r.get("username")
        ind = grade_all(r, measures, **grade_kw)
        case_idx = case_idx_by_flw.get((opp, username), [])
        by_flw.append(
            {
                # The render's selection identity AND its React key
                # (`f.key === selFLW`). Without it every row's key is undefined, so
                # selecting one worker matches all of them.
                "key": f"{opp}{FLW_SEP}{username or '(unassigned)'}",
                "opp": opp,
                # `flw` is what the worker table renders and what an audit payload
                # sends; `username` is what the scope row calls it. Both, because the
                # two names are load-bearing in different places.
                "flw": username,
                "username": username,
                # What a reader calls the worker. Display only -- never a key.
                "name": _name(opp, username),
                "llo": llo_of_row(r, llo_map),
                "rows": case_idx,
                "ind": ind,
                # The month this worker first appeared, for the "started the same
                # month" peer cohort. A FIXED key, deliberately not a tenure band:
                # a band reclassifies people as time passes, so the same worker
                # drifts between cohorts without doing anything. Computed here
                # because the case positions are already in hand -- the alternative
                # is every consumer re-deriving it from the case index.
                "startMonth": cohorts.start_month([cases[i] for i in case_idx]),
                # The span of the worker's own activity, for the audit's date range.
                # Carried so a run that stores no case list still knows it.
                **_activity([cases[i] for i in case_idx]),
                # The red/yellow badges on the worker table. by_llo computed these and
                # byFLW did not, so the badges simply did not appear on a saved run.
                "reds": sum(1 for c in ind.values() if c["band"] == "red"),
                "yellows": sum(1 for c in ind.values() if c["band"] == "yellow"),
                "n": int(float(r.get("n_cases") or 0)),
            }
        )

    # Caseload bands, assigned ONCE over the whole worker population and carried
    # per worker. Deliberately not left to the render: a band is a quantile over
    # everyone, so a client computing its own edges from a filtered subset would
    # silently band workers against a different population than the one the
    # payload describes -- and two clients would disagree. Frozen here, a saved
    # run also stays comparable to the run before it.
    caseload_edges = cohorts.quantile_edges([f["n"] for f in by_flw], bands=3)
    for f in by_flw:
        idx = cohorts.band_index(f["n"], caseload_edges) if caseload_edges else None
        f["caseloadBand"] = idx
        f["caseloadLabel"] = cohorts.caseload_label(idx) if idx is not None else None

    # People on several opportunities, graded over their POOLED cases (`worker`
    # scope). The render merges a person's byFLW rows into one; a rate pools
    # exactly from those, a median does not, so it reads the median from here.
    multi_workers = worker_rows(by_scope, llo_map)

    def _worker_entry(r: dict, ms: list[dict]) -> dict:
        username = r.get("username")
        return {
            "username": username,
            "name": next((_name(o, username) for o in r["worker_opps"] if _name(o, username) != username), username),
            "opps": r["worker_opps"],
            "llo": r.get("llo"),
            "ind": grade_all(r, ms, **grade_kw),
            "n": int(float(r.get("n_cases") or 0)),
        }

    # Only the indicators the spec names, when it names any: a person's pooled row
    # is needed for figures that cannot be pooled from byFLW (medians), and every
    # stored indicator costs bytes per person on a run with a size cap.
    worker_ids = set(spec.get("worker_indicators") or [])

    def _worker_measures(ms: list[dict]) -> list[dict]:
        return [m for m in ms if m.get("indicator") in worker_ids] if worker_ids else ms

    by_worker = [_worker_entry(r, _worker_measures(measures)) for r in multi_workers]

    # For every credibility-gated indicator, the figure pooled over the recorders
    # the workbook accepts. The programme-wide row pools EVERY LLO, so on an
    # indicator like mortality it reads lower than reality -- non-recorders
    # contribute denominator without deaths. The headline card must therefore show
    # the credible-recorder pool, and a saved run cannot rebuild it (see `pool`).
    llo_rows = by_scope.get("llo") or []
    pooled_over_credible = {}
    for m in measures:
        ind_id = m["indicator"]
        table = credibility.get(ind_id)
        if table is None:
            continue
        # An absent table means "no basis to gate", matching the render's
        # `credible === null` branch: pool everything rather than withhold it all.
        credible_rows = [r for r in llo_rows if not table or table.get(r.get("llo")) is True]
        names = [r.get("llo") for r in credible_rows if r.get("llo")]
        pooled_over_credible[ind_id] = {
            "ind": (pool(m, credible_rows, min_denominator_default=min_den_default) if credible_rows else None),
            "llos": names,
            "of": len(llo_rows),
        }

    # Further indicator families, graded from the SAME rows with the SAME gates and
    # credibility. Keyed by series name; each carries its own catalog and its own
    # programme / LLO / opportunity / worker cells, so a scorecard registry rides
    # alongside the headline one without a second evaluation or a second grader.
    series_out: dict[str, dict] = {}
    for name, catalog in (extra_series or {}).items():
        ms = [m for m in catalog if m.get("indicator")]
        series_out[name] = {
            "measures": ms,
            "programme": grade_all(programme, ms, **grade_kw),
            "byLLO": [
                {"llo": r.get("llo"), "ind": grade_all(r, ms, **grade_kw), "n": int(float(r.get("n_cases") or 0))}
                for r in sorted(by_scope.get("llo") or [], key=lambda x: str(x.get("llo")))
            ],
            "byOpp": [
                {
                    "opp": int(r.get("opportunity_id")),
                    "llo": llo_map.get(int(r.get("opportunity_id"))),
                    "ind": grade_all(r, ms, **grade_kw),
                    "n": int(float(r.get("n_cases") or 0)),
                }
                for r in sorted(by_scope.get("opportunity") or [], key=lambda x: x.get("opportunity_id") or 0)
                if r.get("opportunity_id") is not None
            ],
            "byFLW": [
                {
                    "key": f"{r.get('opportunity_id')}{FLW_SEP}{r.get('username') or '(unassigned)'}",
                    "opp": r.get("opportunity_id"),
                    "flw": r.get("username"),
                    "name": _name(r.get("opportunity_id"), r.get("username")),
                    "llo": llo_of_row(r, llo_map),
                    "ind": grade_all(r, ms, **grade_kw),
                    "n": int(float(r.get("n_cases") or 0)),
                }
                for r in by_scope.get("flw") or []
            ],
            "byWorker": [_worker_entry(r, _worker_measures(ms)) for r in multi_workers],
        }

    def _month(r: dict) -> str:
        return str(r.get("cohort_month") or "")[:7]

    def _int(v):
        try:
            return int(v)
        except (TypeError, ValueError):
            return None

    # Visits counted by the month they HAPPENED in, per drill scope. The render's
    # trend tab draws "<entities> started" (a cohort-month measure, from the semantic
    # rows) against "visits" (activity that month, from the visit rows); the two
    # are different groupings on purpose, and the second one is only derivable here.
    visit_rows = visit_rows or []
    llo_month_rows = by_scope.get("llo_month") or []

    def _visits_by_month(pred) -> dict[str, int]:
        out: dict[str, int] = {}
        for v in visit_rows:
            if not pred(v):
                continue
            k = str(v.get("visit_date") or "")[:7]
            if k:
                out[k] = out.get(k, 0) + 1
        return out

    def _counts(r, ms) -> dict[str, int]:
        """Every COUNT indicator's raw figure for one month, ungraded.

        A graded cell suppresses its value under the min-denominator floor, which
        is right for a rate and wrong for a tally: a month that registered 5
        babies registered 5, not "too few to score". Progress against an
        enrolment target sums these month by month, so a suppressed early or
        late month would silently drop out of the cumulative total.
        """
        out: dict[str, int] = {}
        if not r:
            return out
        for m in ms:
            if m.get("kind") != "count":
                continue
            raw = r.get(m["id"])
            try:
                v = float(raw)
            except (TypeError, ValueError):
                continue
            if v == v:
                out[m["indicator"]] = int(round(v))
        return out

    def _series(scope_rows, visits_pred, drilled_llo=None, drilled=False, catalog=None):
        """One trend point per month for one drill scope.

        Each point carries the graded indicators, the cohort size, the visit
        count, and -- for every credibility-gated indicator -- the figure pooled
        over the credible recorders that month. The pool cannot be rebuilt from
        the graded cells (see `pool`), and undrilled it spans the credible LLOs'
        rows for the month while drilled it is the scope's own row, if the
        registry does not suppress it there. Months present only in the visit
        rows still appear, as the live path's union does.
        """
        ms = catalog if catalog is not None else measures
        by_month: dict[str, dict] = {}
        for r in scope_rows:
            by_month.setdefault(_month(r), r)
        vcounts = _visits_by_month(visits_pred)
        out = []
        for k in sorted(k for k in set(by_month) | set(vcounts) if k):
            r = by_month.get(k)
            pooled: dict[str, dict | None] = {}
            for m in ms:
                table = credibility.get(m["indicator"])
                if table is None:
                    continue
                if not drilled:
                    rows = [
                        x for x in llo_month_rows if _month(x) == k and (not table or table.get(x.get("llo")) is True)
                    ]
                else:
                    ok = r is not None and (not table or bool(drilled_llo and table.get(drilled_llo) is True))
                    rows = [r] if ok else []
                pooled[m["indicator"]] = pool(m, rows, min_denominator_default=min_den_default) if rows else None
            out.append(
                {
                    "month": k,
                    "ind": grade_all(r, ms, **grade_kw),
                    "n": int(float((r or {}).get("n_cases") or 0)),
                    "visits": vcounts.get(k, 0),
                    "pooled": pooled,
                    "counts": _counts(r, ms),
                }
            )
        return out

    def _monthly_by_scope(catalog=None) -> tuple[list[dict], dict[str, list[dict]]]:
        """`(monthly, monthlyByScope)` for one indicator catalogue.

        Monthly per drill scope, so a saved run still supports the LLO and
        opportunity drill with no live pipeline behind it. Which scopes exist is
        spec-driven; the `<prefix>:<ident>` keying is the render's contract.

        Parameterised by CATALOGUE because a non-primary family used to get none
        of this. It was not a definitional dependency -- no N measure references
        a C one, and `filter_to_series` walks transitively so an N-only registry
        compiles standalone -- it was only that this was computed once, for the
        primary series. The consequence reached the benchmark store, which
        publishes per-period peer figures from `monthlyByScope`: a scorecard
        family could be benchmarked point-in-time and never over time.
        The rows already carry every family's columns (a multi-series evaluate
        runs with `series=None` and returns them all in one GROUPING SETS pass),
        so grading them again costs no query.
        """
        m_all = _series(by_scope.get("month") or [], lambda v: True, catalog=catalog)
        out: dict[str, list[dict]] = {"all": m_all}
        for prefix, scope_name, field in (
            ("llo:", "llo_month", "llo"),
            ("opp:", "opportunity_month", "opportunity_id"),
        ):
            grouped: dict = {}
            for r in by_scope.get(scope_name) or []:
                ident = r.get(field)
                if ident is None:
                    continue
                grouped.setdefault(ident, []).append(r)
            for ident, rows in grouped.items():
                if field == "llo":
                    pred = lambda v, i=ident: llo_map.get(_int(v.get("opportunity_id"))) == i  # noqa: E731
                    drilled_llo = ident
                else:
                    pred = lambda v, i=_int(ident): _int(v.get("opportunity_id")) == i  # noqa: E731
                    drilled_llo = llo_map.get(_int(ident))
                out[f"{prefix}{ident}"] = _series(rows, pred, drilled_llo=drilled_llo, drilled=True, catalog=catalog)
        return m_all, out

    monthly, monthly_by_scope = _monthly_by_scope()

    # Each further family gets its own monthly from the SAME rows. Attached here
    # rather than where `series_out` is built, because that runs above this and
    # the helper does not exist yet -- the cells a family carries and the trend
    # it carries are computed at two different points in this function.
    for name, entry in series_out.items():
        entry["monthly"], entry["monthlyByScope"] = _monthly_by_scope(catalog=entry["measures"])

    # Outcome-month trends (spec `outcome_months`): each month holds the entities
    # whose OUTCOME closed that month (the registry's `entity.month_anchors`), not
    # the month they registered. Only the listed indicators, only programme and LLO,
    # and only months up to the as-of month: the run is stored under a size cap.
    outcome_spec = outcome_months_spec(spec)
    outcome_monthly: dict[str, dict[str, list[dict]]] = {}
    if outcome_spec:
        by_indicator: dict[str, dict] = {}
        for m in measures + [m for entry in series_out.values() for m in entry["measures"]]:
            by_indicator.setdefault(m["indicator"], m)
        unknown = sorted({i for ids in outcome_spec.values() for i in ids} - set(by_indicator))
        if unknown:
            raise ValueError(f"outcome_months names indicators this registry does not grade: {unknown}")
        last_month = str(as_of)[:7] if as_of else None

        def _outcome_series(scope_rows, column, ms):
            by_month: dict[str, dict] = {}
            for r in scope_rows:
                k = str(r.get(column) or "")[:7]
                if k and (last_month is None or k <= last_month):
                    by_month.setdefault(k, r)
            return [
                {
                    "month": k,
                    "n": int(float(by_month[k].get("n_cases") or 0)),
                    "ind": grade_all(by_month[k], ms, **grade_kw),
                }
                for k in sorted(by_month)
            ]

        for anchor, ids in outcome_spec.items():
            ms = [by_indicator[i] for i in ids]
            column = anchor_month_column(anchor)
            block = {"all": _outcome_series(by_scope.get(f"anchor_month:{anchor}") or [], column, ms)}
            grouped: dict = {}
            for r in by_scope.get(f"llo_anchor_month:{anchor}") or []:
                if r.get("llo") is not None:
                    grouped.setdefault(r.get("llo"), []).append(r)
            for llo in sorted(grouped, key=str):
                block[f"llo:{llo}"] = _outcome_series(grouped[llo], column, ms)
            outcome_monthly[anchor] = block

    # Activity by ISO week (Monday-start), per drill scope: visits that happened
    # and entities registered in the week, cut at `as_of` so a run for a past week
    # shows nothing after its own date. This is the ACTIVITY half of the trend tab;
    # the indicator half is the series of saved runs (one point per run, each
    # computed as of its period end), which the run-history API serves and which no
    # single evaluation could produce. Cohort-month indicator lines are NOT drawn
    # any more: an intake cohort's figures move for weeks after intake as entities
    # mature into each gate, so the newest months always read as a collapse.
    # Worker scope is deliberately absent: hundreds of keys x weeks would not fit
    # the payload cap, and the worker drill has its own workflow.
    cut = str(as_of)[:10] if as_of else None
    date_fields = case_date_fields(spec)

    def _week_of(d) -> str | None:
        try:
            day = dt.date.fromisoformat(str(d)[:10])
        except (TypeError, ValueError):
            return None
        return (day - dt.timedelta(days=day.weekday())).isoformat()

    def _weekly(visit_pred, case_pred) -> list[dict]:
        weeks: dict[str, dict] = {}
        for v in visit_rows:
            if not visit_pred(v):
                continue
            d = str(v.get("visit_date") or "")[:10]
            if not d or (cut and d > cut):
                continue
            w = _week_of(d)
            if w:
                weeks.setdefault(w, {"visits": 0, "registered": 0})["visits"] += 1
        for c in cases:
            if not case_pred(c):
                continue
            d = str(next((c.get(f) for f in date_fields if c.get(f)), None) or "")[:10]
            if not d or (cut and d > cut):
                continue
            w = _week_of(d)
            if w:
                weeks.setdefault(w, {"visits": 0, "registered": 0})["registered"] += 1
        return [{"week": w, "visits": weeks[w]["visits"], "registered": weeks[w]["registered"]} for w in sorted(weeks)]

    weekly: dict[str, list[dict]] = {"all": _weekly(lambda v: True, lambda c: True)}
    for name in sorted({x for x in llo_map.values() if x}):
        weekly[f"llo:{name}"] = _weekly(
            lambda v, n=name: llo_map.get(_int(v.get("opportunity_id"))) == n,
            lambda c, n=name: c.get("llo") == n,
        )
    for oid in sorted({_int(v.get("opportunity_id")) for v in visit_rows} - {None}):
        weekly[f"opp:{oid}"] = _weekly(
            lambda v, o=oid: _int(v.get("opportunity_id")) == o,
            lambda c, o=oid: _int(c.get("opportunity_id")) == o,
        )

    for o in by_opp:
        o.update(_activity([c for c in cases if _int(c.get("opportunity_id")) == o["opp"]]))
    for entry in by_llo:
        entry.update(_activity([c for c in cases if c.get("llo") == entry["llo"]]))
    if not embed_cases:
        for f in by_flw:
            f["rows"] = []

    payload = {
        # Activity by week per drill scope -- see above.
        "weekly": weekly,
        # Registrations by day, as-of month and the one before -- see daily_counts.
        "daily": daily_counts(cases, spec, llo_map, as_of),
        # 3: `byFLW[].rows` carries positions into `cases`; `credibility` replaces the
        # single-purpose `mortalityCredible`; graded by the framework, not a template.
        "schema": 3,
        "generated_at": generated_at or dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z"),
        # A snapshot is "the numbers as published", which has to include what
        # published them — otherwise a later band-threshold change silently
        # re-grades a published run. This is the same catalog the live view grades
        # with, so the two cannot use different thresholds.
        "cMeasures": measures,
        # Every credibility table the spec named, not just mortality's. The render
        # reads these instead of keeping its own copy.
        "credibility": credibility,
        # indicator -> {ind, llos, of}: the figure pooled over credible recorders,
        # the LLOs it pooled, and how many there were in total. The render's
        # headline card reads this; it cannot pool from the graded cells because a
        # row banded `insufficient` still contributes to the pool while storing no
        # value. Shaped as the render's own memo returns it.
        "pooledOverCredible": pooled_over_credible,
        # Further indicator families from the same evaluation -- see above.
        "series": series_out,
        "programInd": grade_all(programme, measures, **grade_kw),
        "byLLO": by_llo,
        "byOpp": by_opp,
        "byFLW": by_flw,
        "byWorker": by_worker,
        # The cut-points behind `caseloadBand`, so a reader can see what
        # "similar caseload" actually meant on this run rather than trusting a
        # label. Empty when there were too few workers to band at all.
        "cohortEdges": {"caseload": caseload_edges},
        "monthly": monthly,
        "monthlyByScope": monthly_by_scope,
        "nSeries": None,  # a template's own extra tab, captured only when it was run
        # The availability facts the gates graded with, so a saved run can explain
        # WHY a cell reads n/a without the repo it was built from.
        "deployment": {
            "llo_map": llo_map,
            "app_asks": deployment.get("app_asks") or {},
            "asks_as": deployment.get("asks_as") or {},
            # opportunity id (str) -> the name a reader knows it by. Resolved when the
            # run was built (snapshot_builders.opportunity_labels), so a saved run
            # names its opportunities without the session that built it.
            "opportunity_labels": deployment.get("opportunity_labels") or {},
        },
        # Flat case index and the ONLY copy of the case records: `byFLW[].rows` holds
        # positions into this list.
        **({"cases": cases} if embed_cases else {}),
        "meta": meta or {},
        # How the report reads: nouns, headline, categories, case columns, the
        # reading series (semantic/display.py). Carried so a saved run keeps its
        # presentation after the registry moves on, like `cMeasures` keeps its
        # thresholds. Absent (not empty) when the caller resolved none.
        **({"display": display} if display else {}),
    }
    if outcome_spec:
        # {anchor: {"all" | "llo:<name>": [{month, n, ind: {<id>: cell}}]}} -- see above.
        # Absent (not empty) when the spec names no outcome months.
        payload["outcomeMonthly"] = outcome_monthly
    # Indicators graded as a count over a plan (semantic/targets.py), e.g. "% enrollment
    # on target". The plan rides on the run, like `cMeasures`, so a page reads the targets
    # this run was graded against rather than keeping its own copy.
    plans = deployment.get("targets") or {}
    if plans:
        payload["targets"] = plans
        _targets.apply(
            payload,
            {None: measures, **{name: s["measures"] for name, s in series_out.items()}},
            by_scope.get("llo") or [],
            plans,
            as_of,
            band_of=band_of,
            min_denominator_default=min_den_default,
        )
    return payload
