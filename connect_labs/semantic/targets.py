"""Targets in a registry, and indicators graded as a count over a target.

Some indicators are not a ratio of two case counts: "% enrollment on target" is the babies an
organisation enrolled over the number it COMMITTED to enrol, and that commitment is a plan, not a
case property. The plan is deployment data, kept beside ``llo_map`` and ``settings``::

    deployment:
      targets:
        enrollment:
          unit: registered babies
          source: revised monthly enrollment targets
          as_of: '2026-11-20'
          note: ...
          llos:
            EHA: {monthly: {'2026-07': 192, '2026-08': 192, ...}}
            PIPN: {monthly: {'2026-07': 1108, ...}}

An indicator names the target it is graded against in ``meta.target_plan``, and its own ``sql`` is
the COUNT (so it compiles and evaluates like any other measure)::

    - name: enrol_on_target_28d
      sql: '{registered_cases_28d_numerator}'
      meta: {indicator: enrol_on_target_28d, unit: '%', direction: mid2,
             bands: [[100, 120], [80, 150]], min_denominator: 10,
             window: last_28_days, target_plan: {table: enrollment, window_days: 28}}

The snapshot builder then replaces that measure's cells (``apply``):

* Each organisation's target is spread evenly over every day from the first to the last month
  with a target above zero (total / days), and the target for the window is the per-day target
  times the days of the window inside that span. The window is the ``window_days`` days ending
  on the run's as-of date.
* LLO cell: the count over the LLO's target for the window. ``n`` is that target, rounded.
* Programme cell: summed over the organisations that HAVE a target -- an organisation without
  one adds neither enrolments nor target.
* The % is rounded to a whole number before it is banded (and is stored rounded), so 99.6% is
  100%, as the KC Pulse page has always read it.
* Under ``min_denominator`` (a target under 10 by default) the cell is ``insufficient``. There
  are no opportunity, worker or person cells: the targets are set per organisation.
"""

from __future__ import annotations

import datetime as dt
import re
from decimal import ROUND_HALF_UP, Decimal
from numbers import Real
from typing import Any

_MONTH = re.compile(r"\d{4}-(0[1-9]|1[0-2])\Z")
_NODATA = "nodata"


def normalise(doc: Any) -> dict[str, dict]:
    """``deployment.targets`` with keys as strings and every monthly figure a number."""
    out: dict[str, dict] = {}
    for name, table in (doc or {}).items() if isinstance(doc, dict) else []:
        if not isinstance(table, dict):
            continue
        llos = {}
        for llo, t in (table.get("llos") or {}).items():
            monthly = (t or {}).get("monthly") if isinstance(t, dict) else None
            # Other keys an LLO carries (e.g. `before_window`, enrolments before the plan
            # that a cumulative view counts in) are kept as written.
            llos[str(llo)] = {
                **({k: v for k, v in t.items() if k != "monthly"} if isinstance(t, dict) else {}),
                "monthly": {
                    str(m): v for m, v in (monthly or {}).items() if isinstance(v, Real) and not isinstance(v, bool)
                },
            }
        out[str(name)] = {**{k: v for k, v in table.items() if k != "llos"}, "llos": llos}
    return out


def problems(doc: Any, measures: list[dict] | None = None) -> list[str]:
    """Why ``deployment.targets`` (and the measures that name a target) cannot be saved."""
    errors: list[str] = []
    if doc is not None and not isinstance(doc, dict):
        return ["deployment.targets: must be a mapping of target name -> {llos: {LLO: {monthly: {...}}}}"]
    for name, table in (doc or {}).items():
        label = f"deployment.targets.{name}"
        if not isinstance(table, dict) or not isinstance(table.get("llos"), dict) or not table["llos"]:
            errors.append(f"{label}: needs `llos`, a mapping of LLO -> {{monthly: {{YYYY-MM: number}}}}")
            continue
        for llo, t in table["llos"].items():
            monthly = t.get("monthly") if isinstance(t, dict) else None
            if not isinstance(monthly, dict) or not monthly:
                errors.append(f"{label}.llos.{llo}: needs `monthly`, a mapping of YYYY-MM -> number")
                continue
            for month, v in monthly.items():
                if not isinstance(month, str) or not _MONTH.match(month):
                    errors.append(f"{label}.llos.{llo}.monthly: {month!r} is not a YYYY-MM month")
                if isinstance(v, bool) or not isinstance(v, Real) or v < 0:
                    errors.append(f"{label}.llos.{llo}.monthly.{month}: must be a number, 0 or more")
    for m in measures or []:
        meta = m.get("meta") if isinstance(m, dict) else None
        spec = (meta or {}).get("target_plan")
        if spec is None:
            continue
        label = f"{m.get('name')}: meta.target_plan"
        if not isinstance(spec, dict) or not isinstance(spec.get("table"), str):
            errors.append(f"{label} must be {{table: <deployment.targets name>, window_days: <days>}}")
            continue
        if spec["table"] not in (doc or {}):
            errors.append(f"{label} names {spec['table']!r}, which deployment.targets does not declare")
        days = spec.get("window_days")
        if isinstance(days, bool) or not isinstance(days, int) or days < 1:
            errors.append(f"{label}.window_days must be a whole number of days, 1 or more")
    return errors


def _day(value: Any) -> dt.date | None:
    try:
        return dt.date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


def span(monthly: dict[str, Any]) -> tuple[dt.date, dt.date, float] | None:
    """(first day, last day, target per day) over the months with a target above zero."""
    months = sorted(m for m, v in (monthly or {}).items() if _MONTH.match(str(m)) and float(v or 0) > 0)
    if not months:
        return None
    total = sum(float(monthly[m]) for m in months)
    start = dt.date(int(months[0][:4]), int(months[0][5:7]), 1)
    y, mo = int(months[-1][:4]), int(months[-1][5:7])
    end = dt.date(y + (mo == 12), mo % 12 + 1, 1) - dt.timedelta(days=1)
    return start, end, total / ((end - start).days + 1)


def target_between(monthly: dict[str, Any], first: dt.date, last: dt.date) -> float:
    """The target for the days ``first``..``last`` (inclusive)."""
    s = span(monthly)
    if s is None:
        return 0.0
    a, b = max(first, s[0]), min(last, s[1])
    return 0.0 if b < a else s[2] * ((b - a).days + 1)


def _whole_pct(enrolled: float, target: float) -> int:
    return int(Decimal(repr(100.0 * enrolled / target)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def cell(measure: dict, enrolled: float | None, target: float, *, band_of, min_denominator_default=None) -> dict:
    """One graded cell: the count over the target, as a whole-number %."""
    out: dict[str, Any] = {"id": measure["indicator"], "n": int(round(target)), "value": None, "band": _NODATA}
    if enrolled is None or target <= 0:
        return out
    min_den = measure.get("min_denominator") or min_denominator_default
    if min_den and target < min_den:
        out["band"] = "insufficient"
        return out
    pct = _whole_pct(enrolled, target)
    out["band"] = band_of(measure.get("direction"), measure.get("bands"), pct)
    out["value"] = pct / 100 if measure.get("unit") == "%" else pct
    out["enrolled"] = enrolled
    return out


def _count(row: dict | None, measure_id: str) -> float | None:
    v = (row or {}).get(measure_id)
    try:
        return None if v is None else float(v)
    except (TypeError, ValueError):
        return None


def apply(
    payload: dict,
    measures_by_series: dict[str, list[dict]],
    llo_rows: list[dict],
    targets: dict[str, dict],
    as_of: str | None,
    *,
    band_of,
    min_denominator_default=None,
) -> None:
    """Replace every target measure's cells in ``payload`` (see the module docstring)."""
    end = _day(as_of)
    rows_by_llo = {str(r.get("llo")): r for r in llo_rows if r.get("llo") is not None}
    for series, measures in measures_by_series.items():
        block = payload if series is None else (payload.get("series") or {}).get(series)
        if not block:
            continue
        for m in measures:
            spec = m.get("target_plan")
            if not isinstance(spec, dict) or not m.get("indicator"):
                continue
            ind = m["indicator"]
            table = (targets or {}).get(spec.get("table")) or {}
            days = spec.get("window_days") or 28
            per_llo: dict[str, tuple[float | None, float]] = {}
            if end is not None:
                first = end - dt.timedelta(days=int(days) - 1)
                for llo, t in (table.get("llos") or {}).items():
                    if span(t.get("monthly") or {}) is None:
                        continue
                    per_llo[llo] = (
                        _count(rows_by_llo.get(llo), m["id"]),
                        target_between(t.get("monthly") or {}, first, end),
                    )

            def grade(enrolled, target):
                return cell(m, enrolled, target, band_of=band_of, min_denominator_default=min_denominator_default)

            blank = {"id": ind, "n": 0, "value": None, "band": _NODATA}
            prog_key = "programInd" if series is None else "programme"
            if per_llo:
                block[prog_key] = {
                    **(block.get(prog_key) or {}),
                    ind: grade(sum(e or 0 for e, _ in per_llo.values()), sum(t for _, t in per_llo.values())),
                }
            elif isinstance(block.get(prog_key), dict):
                block[prog_key][ind] = dict(blank)
            for entry in block.get("byLLO") or []:
                e_t = per_llo.get(str(entry.get("llo")))
                entry.setdefault("ind", {})[ind] = grade(*e_t) if e_t else dict(blank)
                if series is None:
                    entry["reds"] = sum(1 for c in entry["ind"].values() if c.get("band") == "red")
                    entry["yellows"] = sum(1 for c in entry["ind"].values() if c.get("band") == "yellow")
                for o in entry.get("opps") or []:
                    if ind in (o.get("ind") or {}):
                        o["ind"][ind] = dict(blank)
            for key in ("byOpp", "byFLW", "byWorker"):
                for entry in block.get(key) or []:
                    if ind in (entry.get("ind") or {}):
                        entry["ind"][ind] = dict(blank)
