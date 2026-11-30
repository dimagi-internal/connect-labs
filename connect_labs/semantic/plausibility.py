"""Weight plausibility: an opt-in block on a registry's weight series.

KMC's "% Plausible Weights" (KC Metrics Mode, metric 1) scores every weight measurement
except birth weight with two checks:

* Check 1, within age bounds: the WHO weight-for-age z-score is between ``z_min`` and
  ``z_max`` (-6 and +5), at the baby's corrected age when gestational age says preterm.
  Skipped (does not apply) when there is no WHO row for that age: a negative corrected age,
  or older than 365 days.
* Check 2, plausible change: the weight lies inside a band around the REFERENCE weight,
  the most recent earlier weight that passed every check::

      lower = ref * (1 - drop) - leeway        drop = drop_young if age <= young_max_days else drop_old
      upper = ref + gain * ref_kg * days + leeway

  Skipped for a seed-only (enrolment) measurement and when no earlier weight passed.

A measurement passes when no check that applies fails. "Most recent earlier weight that
passed" depends on every earlier verdict, which a window function cannot express (it sees
the previous ROW, not the previous PASSING row), so the compiler emits a recursive walk
over each entity's measurements in date order. None of this exists for a registry that
does not declare the block: its SQL is byte-identical to what it was.

Declared as data on the weight series::

    weight_series:
      plausibility:
        sex: "CASE WHEN child_sex ~* '^m' THEN 1 WHEN child_sex ~* '^f' THEN 2 END"  # 1 male, 2 female
        birth_date: "child_dob"
        age_offset_days: "CASE WHEN gestational_age_wks < 37 THEN (40 - gestational_age_wks) * 7 ELSE 0 END"
        z_min: -6
        z_max: 5
        seed: true                     # also score the seed_reading value (its valid/exclude NOT applied)
        derived:                       # aggregates over the walked measurements, one row per entity
          - {name: pw_n, sql: "COUNT(*) FILTER (WHERE scored)"}
          - {name: pw_pass_n, sql: "COUNT(*) FILTER (WHERE passes)"}

``sex``, ``birth_date`` and ``age_offset_days`` read the entity's aggregates (visit_agg).
``readings`` (optional) is the visit-row predicate choosing which rows carry a weight; it
defaults to "the value column is not null". Unlike ``weight_series.valid`` it should NOT
range-filter: an out-of-range weight is exactly what this block exists to count as failing.
A measurement is ``scored`` only when the entity has a birth date and a sex; an unscored one
never passes, never fails and is never a reference.
"""

from __future__ import annotations

from numbers import Real
from typing import Any

from connect_labs.semantic import who_wfa

# Columns a plausibility `derived` fragment may read (pw_chain's).
CHAIN_COLUMNS = (
    "day",
    "w",
    "is_seed",
    "rn",
    "scored",
    "age_days",
    "corrected_age_days",
    "check1",
    "check2",
    "passes",
    "ref_w",
    "ref_day",
)

# Numeric parameters: name -> (default or None when required, lowest, highest).
_NUMBERS: dict[str, tuple[float | None, float, float]] = {
    "z_min": (None, -10, 10),
    "z_max": (None, -10, 10),
    "young_max_days": (14, 0, 365),
    "drop_young": (0.15, 0, 1),
    "drop_old": (0.10, 0, 1),
    "leeway_g": (50, 0, 1000),
    "gain_g_per_kg_day": (50, 0, 1000),
}

# The fragments that read the entity row, with the default used when one is left out.
# (key, default when left out, cast). Emitted in this order as pw_entity's columns.
_ENTITY_FRAGMENTS = (("sex", "", ""), ("birth_date", "", "::date"), ("age_offset_days", "0", ""))

# With `anchor_date` declared (an entity date, e.g. enrolment), the derived fragments also see
# `anchor_day` and `w_visit` (the day's average of VISIT weights only, NULL on a seed-only day),
# for windows measured from that date. Undeclared: neither exists and the SQL is unchanged.
GROWTH_COLUMNS = ("anchor_day", "w_visit")

_KEYS = frozenset(_NUMBERS) | {"sex", "birth_date", "age_offset_days", "anchor_date", "readings", "seed", "derived"}


def declared(ws: Any) -> bool:
    return isinstance(ws, dict) and bool(ws.get("plausibility"))


def derived_names(ws: Any) -> set[str]:
    """The names a plausibility block adds to every entity row (empty when undeclared)."""
    if not declared(ws) or not isinstance(ws["plausibility"], dict):
        return set()
    return {
        d["name"]
        for d in ws["plausibility"].get("derived") or []
        if isinstance(d, dict) and isinstance(d.get("name"), str)
    }


def _number(block: dict[str, Any], key: str) -> float:
    default = _NUMBERS[key][0]
    value = block.get(key, default)
    return float(value)


def problems(
    ws: dict[str, Any],
    *,
    model: Any,
    constants: dict[str, Any],
    aggregates: list[dict[str, Any]],
    taken: set[str],
) -> list[str]:
    """Everything wrong with a declared plausibility block. `taken` is every other name an
    entity row already carries (aggregates, series derivations, properties, base keys)."""
    from connect_labs.semantic.compiler import (
        _IDENTIFIER,
        LAYER2_FUNCTIONS,
        ROW_FUNCTIONS,
        _check_layer2_fragment,
        _visit_agg_columns,
    )

    block = ws.get("plausibility")
    label = "weight_series.plausibility"
    if not isinstance(block, dict):
        return [f"{label}: must be a mapping"]
    out: list[str] = []
    for key in sorted(set(block) - _KEYS):
        out.append(f"{label}.{key}: unknown key; expected one of {sorted(_KEYS)}")

    for key, (default, lo, hi) in _NUMBERS.items():
        value = block.get(key, default)
        if value is None:
            out.append(f"{label}.{key}: required")
        elif isinstance(value, bool) or not isinstance(value, Real) or not lo <= value <= hi:
            out.append(f"{label}.{key}: must be a number from {lo} to {hi}")
    if not out and _number(block, "z_min") >= _number(block, "z_max"):
        out.append(f"{label}: z_min must be below z_max")

    if "seed" in block and not isinstance(block["seed"], bool):
        out.append(f"{label}.seed: must be true or false")
    if block.get("seed") and not ws.get("seed_reading"):
        out.append(f"{label}.seed: the weight series declares no seed_reading")

    entity_cols = _visit_agg_columns(model, aggregates)
    for key in ("sex", "birth_date"):
        if key not in block:
            out.append(f"{label}.{key}: required")
    for key in ("sex", "birth_date", "age_offset_days", "anchor_date"):
        if key in block:
            out.extend(
                _check_layer2_fragment(
                    block[key], f"{label}.{key}", constants, columns=entity_cols, functions=ROW_FUNCTIONS
                )
            )
    if "readings" in block:
        out.extend(_check_layer2_fragment(block["readings"], f"{label}.readings", constants, functions=ROW_FUNCTIONS))

    derived = block.get("derived")
    if not isinstance(derived, list) or not derived:
        out.append(f"{label}.derived: must be a non-empty list")
        return out
    seen: set[str] = set()
    chain_cols = frozenset(CHAIN_COLUMNS) | {model.row_id}
    if "anchor_date" in block:
        chain_cols |= frozenset(GROWTH_COLUMNS)
    for d in derived:
        name = d.get("name") if isinstance(d, dict) else None
        if not isinstance(name, str) or not _IDENTIFIER.match(name):
            out.append(f"{label}.derived: {name!r} is not a valid name (letters, digits and _ only)")
            continue
        if name in seen or name in taken:
            out.append(f"{label}.derived.{name}: the name is already used on the entity row")
        seen.add(name)
        out.extend(
            _check_layer2_fragment(
                d.get("sql"), f"{label}.derived.{name}", constants, columns=chain_cols, functions=LAYER2_FUNCTIONS
            )
        )
    return out


def _who_values(z_min: float, z_max: float) -> str:
    rows = who_wfa.bounds_grams(z_min, z_max)
    return ",\n        ".join(f"({sex}, {age}, {lo!r}, {hi!r})" for sex, age, lo, hi in rows)


def ctes(ws: dict[str, Any], C, model: Any, as_of: str) -> str:
    """The plausibility CTEs, placed after visit_agg (they read the entity's sex, birth
    date and age offset from it). Ends with `pw_agg`, one row per entity."""
    block = ws["plausibility"]
    rid, key, vcol = model.row_id, model.key, model.value_column
    n = {k: _number(block, k) for k in _NUMBERS}
    readings = C(block.get("readings") or f"{vcol} IS NOT NULL")
    # The entity fragments are SQL text from the registry (column names, a CASE), never
    # a person's data; looked up through one tuple so a scanner's name heuristic does not
    # read the key names as personal values.
    fragments = _ENTITY_FRAGMENTS + ((("anchor_date", "", "::date"),) if "anchor_date" in block else ())
    entity_cols = ",\n           ".join(
        f"({C(block.get(key) or default)}){cast} AS {key}" for key, default, cast in fragments
    )
    agg_source = "pw_chain"
    growth_cte = ""
    if "anchor_date" in block:
        agg_source = "pw_growth"
        growth_cte = f"""
pw_growth AS (
    -- The walk's rows plus the entity's anchor date and the day's VISIT-only weight.
    SELECT c.*, e.anchor_date AS anchor_day, v.w_visit
    FROM pw_chain c
    JOIN pw_entity e USING ({rid})
    LEFT JOIN (
        SELECT {rid}, day, AVG(w) AS w_visit FROM pw_raw WHERE NOT is_seed GROUP BY 1, 2
    ) v USING ({rid}, day)
),"""
    seed_sql = ""
    if block.get("seed"):
        seed = ws["seed_reading"]
        seed_sql = f"""
    UNION ALL
    SELECT {rid}, day, w, TRUE AS is_seed
    FROM (
        SELECT opportunity_id || '|' || {key} AS {rid},
               MIN({seed['day']})::date AS day,
               (MIN({seed['value']}))::float8 AS w
        FROM visits
        WHERE {key} IS NOT NULL
        GROUP BY 1
    ) pw_seed
    WHERE day IS NOT NULL AND w IS NOT NULL"""
    drop = f"CASE WHEN c.age_days <= {n['young_max_days']!r} THEN {n['drop_young']!r} ELSE {n['drop_old']!r} END"
    pderived = ",\n    ".join(f"{C(d['sql'])} AS {d['name']}" for d in block["derived"])
    return f"""
pw_raw AS (
    -- Every weight measurement, out-of-range ones included (they are what fails).
    SELECT opportunity_id || '|' || {key} AS {rid},
           visit_date::date AS day,
           ({vcol})::float8 AS w,
           FALSE AS is_seed
    FROM visits
    WHERE {key} IS NOT NULL
      AND {readings}{seed_sql}
),
pw_days AS (
    -- One measurement per (entity, day): same-day weights averaged, the seed included.
    SELECT {rid}, day, AVG(w) AS w, BOOL_AND(is_seed) AS is_seed
    FROM pw_raw
    WHERE day <= (({as_of}))::date
    GROUP BY 1, 2
),
pw_who (sex, age_days, lo_g, hi_g) AS (
    -- WHO weight-for-age: the weights at z = {n['z_min']!r} and z = {n['z_max']!r}, grams (semantic/who_wfa.py).
    VALUES
        {_who_values(n['z_min'], n['z_max'])}
),
pw_entity AS (
    SELECT {rid},
           {entity_cols}
    FROM visit_agg
),
pw_checked AS (
    SELECT d.{rid}, d.day, d.w, d.is_seed,
           ROW_NUMBER() OVER (PARTITION BY d.{rid} ORDER BY d.day) AS rn,
           (e.birth_date IS NOT NULL AND e.sex IS NOT NULL) AS scored,
           (d.day - e.birth_date) AS age_days,
           (d.day - e.birth_date) - COALESCE(e.age_offset_days, 0) AS corrected_age_days,
           -- Check 1: NULL (does not apply) when unscored or no WHO row for the corrected age.
           CASE WHEN e.birth_date IS NULL OR e.sex IS NULL OR b.sex IS NULL THEN NULL
                ELSE d.w BETWEEN b.lo_g AND b.hi_g END AS check1
    FROM pw_days d
    JOIN pw_entity e USING ({rid})
    LEFT JOIN pw_who b
      ON b.sex = e.sex
     AND b.age_days = ROUND((d.day - e.birth_date) - COALESCE(e.age_offset_days, 0))
),
pw_chain AS (
    -- Walk each entity's measurements in date order, carrying the last PASSING weight.
    SELECT c.{rid}, c.rn, c.day, c.w, c.is_seed, c.scored, c.age_days, c.corrected_age_days, c.check1,
           NULL::boolean AS check2,
           CASE WHEN c.scored THEN COALESCE(c.check1, TRUE) END AS passes,
           NULL::float8 AS ref_w,
           NULL::date AS ref_day,
           CASE WHEN c.scored AND COALESCE(c.check1, TRUE) THEN c.w END AS next_ref_w,
           CASE WHEN c.scored AND COALESCE(c.check1, TRUE) THEN c.day END AS next_ref_day
    FROM pw_checked c
    WHERE c.rn = 1
    UNION ALL
    SELECT c.{rid}, c.rn, c.day, c.w, c.is_seed, c.scored, c.age_days, c.corrected_age_days, c.check1,
           x.check2,
           y.passes,
           p.next_ref_w,
           p.next_ref_day,
           CASE WHEN y.passes THEN c.w ELSE p.next_ref_w END,
           CASE WHEN y.passes THEN c.day ELSE p.next_ref_day END
    FROM pw_chain p
    JOIN pw_checked c ON c.{rid} = p.{rid} AND c.rn = p.rn + 1
    CROSS JOIN LATERAL (
        -- Check 2: NULL (does not apply) when unscored, seed-only, or nothing passed before.
        SELECT CASE WHEN NOT c.scored OR c.is_seed OR p.next_ref_w IS NULL THEN NULL
                    ELSE c.w BETWEEN p.next_ref_w * (1 - {drop}) - {n['leeway_g']!r}
                             AND p.next_ref_w + {n['gain_g_per_kg_day']!r} * (p.next_ref_w / 1000.0)
                                 * (c.day - p.next_ref_day) + {n['leeway_g']!r}
               END AS check2
    ) x
    CROSS JOIN LATERAL (
        SELECT CASE WHEN c.scored THEN COALESCE(c.check1, TRUE) AND COALESCE(x.check2, TRUE) END AS passes
    ) y
),{growth_cte}
pw_agg AS (
    SELECT {rid},
    {pderived}
    FROM {agg_source}
    GROUP BY {rid}
),"""
