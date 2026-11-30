"""Lookup tables in a registry, and properties that interpolate from them.

A registry may keep a small table as DATA (``properties_doc.tables``) and a property may read a
value off it (``interpolate``), so the table can change without anyone rewriting SQL. KMC's case:
the velocity conversion table of KC Metrics Mode metric 3, which turns a baby's growth velocity
into the equivalent velocity for a 1,500-1,749 g baby::

    tables:
      velocity_conversion:
        bands:                         # columns: half-open ranges on the band value
          - {name: '<1000', below: 1000}
          - {name: '1000-1499', from: 1000, below: 1500}
          - {name: '2000+', from: 2000}
        rows:                          # out = the row's value; values = one cell per band
          - {out: -4, values: [12.3, 1.6, -3.3]}
          - {out: -3, values: [12.4, 4.4, -2.8]}
    properties:
      - name: adj_velocity
        interpolate: {table: velocity_conversion, band_by: start_weight_g, x: velocity, round: 1}
        sql: <generated>

Reading a value for a band column, per the metric's written rules:

* Consecutive rows with the same cell value are one point, at the AVERAGE of their ``out``.
* Between two points: straight-line interpolation. Below the first point or above the last:
  that end point's value (clamped).
* The result is rounded to ``round`` decimal places, half away from zero (omit to keep it
  unrounded). The arithmetic is exact decimal (``numeric``), so a value exactly half-way
  between two roundings always goes the same way.
* NULL when the band value or x is NULL, or the band value is in no band.

The property's ``sql`` is GENERATED from the table (``fill``): every other part of the engine
reads properties by their ``sql``, so they all keep working unchanged. The write path fills it
before saving, and validation refuses a property whose ``sql`` is not exactly what its table
generates, so a table edit can never leave a stale formula behind.
"""

from __future__ import annotations

import copy
import re
from decimal import ROUND_HALF_UP, Decimal
from numbers import Real
from typing import Any

_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")


def _dec(value: Any) -> Decimal:
    """A table number as an exact decimal: the number as written (its shortest repr)."""
    return value if isinstance(value, Decimal) else Decimal(repr(float(value)))


def _num(value: Any) -> str:
    """A number as an exact SQL literal, never in exponent form."""
    text = format(_dec(value).normalize(), "f")
    return f"({text})" if text.startswith("-") else text


def table_problems(name: Any, table: Any) -> list[str]:
    label = f"tables.{name}"
    if not isinstance(name, str) or not _IDENT.match(name):
        return [f"tables: {name!r} is not a valid name (letters, digits and _ only)"]
    if not isinstance(table, dict):
        return [f"{label}: must be a mapping"]
    out: list[str] = []
    bands = table.get("bands")
    rows = table.get("rows")
    if not isinstance(bands, list) or not bands:
        return [f"{label}.bands: must be a non-empty list"]
    if not isinstance(rows, list) or len(rows) < 2:
        return [f"{label}.rows: must be a list of at least 2 rows"]
    prev_below = None
    for i, b in enumerate(bands):
        if not isinstance(b, dict) or not isinstance(b.get("name"), str):
            out.append(f"{label}.bands[{i}]: needs a name")
            continue
        lo, hi = b.get("from"), b.get("below")
        for key, v in (("from", lo), ("below", hi)):
            if v is not None and (isinstance(v, bool) or not isinstance(v, Real)):
                out.append(f"{label}.bands[{i}].{key}: must be a number")
        if (lo is None) != (i == 0):
            out.append(f"{label}.bands[{i}]: only the first band may (and must) leave out 'from'")
        if (hi is None) != (i == len(bands) - 1):
            out.append(f"{label}.bands[{i}]: only the last band may (and must) leave out 'below'")
        if i > 0 and lo is not None and prev_below is not None and lo != prev_below:
            out.append(f"{label}.bands[{i}]: 'from' must equal the previous band's 'below' (no gap, no overlap)")
        if lo is not None and hi is not None and not lo < hi:
            out.append(f"{label}.bands[{i}]: 'from' must be below 'below'")
        prev_below = hi
    if out:
        return out
    outs = []
    for i, r in enumerate(rows):
        if not isinstance(r, dict) or isinstance(r.get("out"), bool) or not isinstance(r.get("out"), Real):
            out.append(f"{label}.rows[{i}].out: must be a number")
            continue
        vals = r.get("values")
        if not isinstance(vals, list) or len(vals) != len(bands):
            out.append(f"{label}.rows[{i}].values: must hold one number per band ({len(bands)})")
            continue
        if any(isinstance(v, bool) or not isinstance(v, Real) for v in vals):
            out.append(f"{label}.rows[{i}].values: must all be numbers")
        outs.append(r["out"])
    if out:
        return out
    if any(b <= a for a, b in zip(outs, outs[1:])):
        out.append(f"{label}.rows: 'out' must strictly increase down the table")
    for j, b in enumerate(bands):
        col = [r["values"][j] for r in rows]
        if any(y < x for x, y in zip(col, col[1:])):
            out.append(
                f"{label}: band {b['name']!r} must not decrease down the table (interpolation needs one value per x)"
            )
    return out


def points(table: dict[str, Any], band_index: int) -> list[tuple[float, float]]:
    """(x, out) points of one band column: runs of equal x collapsed to their mean out."""
    pts: list[tuple[float, list[float]]] = []
    for r in table["rows"]:
        x = float(r["values"][band_index])
        if pts and pts[-1][0] == x:
            pts[-1][1].append(float(r["out"]))
        else:
            pts.append((x, [float(r["out"])]))
    return [(x, sum(ys) / len(ys)) for x, ys in pts]


def interpolate(table: dict[str, Any], band_value: float | None, x: float | None, round_to: int | None = None):
    """The value the generated SQL computes, in Python (the reference the tests compare against)."""
    if band_value is None or x is None:
        return None
    for j, b in enumerate(table["bands"]):
        lo, hi = b.get("from"), b.get("below")
        if (lo is None or band_value >= lo) and (hi is None or band_value < hi):
            pts = points(table, j)
            break
    else:
        return None
    d = Decimal  # exact decimal, as the SQL's numeric
    xd = d(repr(float(x)))
    pts = [(_dec(px), _dec(py)) for px, py in pts]
    if xd <= pts[0][0]:
        y = pts[0][1]
    elif xd >= pts[-1][0]:
        y = pts[-1][1]
    else:
        for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
            if xd <= x1:
                y = y0 + (xd - x0) * (y1 - y0) / (x1 - x0)
                break
    if round_to is None:
        return float(y)
    return float(y.quantize(Decimal(1).scaleb(-round_to), rounding=ROUND_HALF_UP))


def interpolate_sql(table: dict[str, Any], band_by: str, x_col: str, round_to: int | None) -> str:
    x = f"({x_col})::numeric"  # exact decimal arithmetic; see the module docstring
    whens = []
    for j, b in enumerate(table["bands"]):
        lo, hi = b.get("from"), b.get("below")
        cond = " AND ".join(
            c
            for c in (
                f"{band_by} >= {_num(lo)}" if lo is not None else "",
                f"{band_by} < {_num(hi)}" if hi is not None else "",
            )
            if c
        )
        pts = points(table, j)
        if len(pts) == 1:
            curve = _num(pts[0][1])
        else:
            parts = [f"WHEN {x} <= {_num(pts[0][0])} THEN {_num(pts[0][1])}"]
            for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
                parts.append(
                    f"WHEN {x} <= {_num(x1)} THEN {_num(y0)} + ({x} - {_num(x0)}) * "
                    f"{_num(_dec(y1) - _dec(y0))} / {_num(_dec(x1) - _dec(x0))}"
                )
            curve = f"CASE {' '.join(parts)} ELSE {_num(pts[-1][1])} END"
        value = f"ROUND({curve}, {int(round_to)})" if round_to is not None else f"({curve})"
        whens.append(f"WHEN {cond} THEN {value}")
    return f"CASE WHEN {band_by} IS NULL OR {x_col} IS NULL THEN NULL {' '.join(whens)} END"


def _spec_problems(p: dict[str, Any], tables: dict[str, Any]) -> list[str]:
    spec = p["interpolate"]
    label = f"properties.{p.get('name')}.interpolate"
    if not isinstance(spec, dict):
        return [f"{label}: must be a mapping"]
    out = []
    if spec.get("table") not in tables:
        out.append(f"{label}.table: no table named {spec.get('table')!r} in tables")
    for key in ("band_by", "x"):
        if not isinstance(spec.get(key), str) or not _IDENT.match(spec[key]):
            out.append(f"{label}.{key}: must be a single column name")
    r = spec.get("round")
    if r is not None and (isinstance(r, bool) or not isinstance(r, int) or not 0 <= r <= 6):
        out.append(f"{label}.round: must be a whole number from 0 to 6")
    for key in sorted(set(spec) - {"table", "band_by", "x", "round"}):
        out.append(f"{label}.{key}: unknown key")
    return out


def _tables(props_doc: dict[str, Any]) -> dict[str, Any]:
    t = props_doc.get("tables")
    return t if isinstance(t, dict) else {}


def problems(props_doc: dict[str, Any]) -> list[str]:
    """Every problem with the tables and the properties that read them (empty when none declared)."""
    raw = props_doc.get("tables")
    out: list[str] = []
    if raw is not None and not isinstance(raw, dict):
        return ["tables: must be a mapping of name -> table"]
    tables = _tables(props_doc)
    bad = set()
    for name, table in tables.items():
        tp = table_problems(name, table)
        if tp:
            bad.add(name)
        out += tp
    for p in props_doc.get("properties") or []:
        if not isinstance(p, dict) or "interpolate" not in p:
            continue
        sp = _spec_problems(p, tables)
        out += sp
        if sp or p["interpolate"].get("table") in bad:
            continue
        spec = p["interpolate"]
        expected = interpolate_sql(tables[spec["table"]], spec["band_by"], spec["x"], spec.get("round"))
        if p.get("sql") != expected:
            out.append(
                f"properties.{p.get('name')}: sql is not the formula its table generates; "
                "save it through the registry tools (which fill it) or leave sql out to have it filled"
            )
    return out


def fill(props_doc: dict[str, Any]) -> dict[str, Any]:
    """A copy with every interpolate property's sql generated from its table. Anything that does
    not validate is left as it is, for problems() to report."""
    if not any(isinstance(p, dict) and "interpolate" in p for p in props_doc.get("properties") or []):
        return props_doc
    doc = copy.deepcopy(props_doc)
    tables = _tables(doc)
    for p in doc.get("properties") or []:
        if not isinstance(p, dict) or "interpolate" not in p or _spec_problems(p, tables):
            continue
        spec = p["interpolate"]
        if table_problems(spec["table"], tables[spec["table"]]):
            continue
        p["sql"] = interpolate_sql(tables[spec["table"]], spec["band_by"], spec["x"], spec.get("round"))
    return doc
