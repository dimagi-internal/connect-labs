"""`weight_series.plausibility`: KC Metrics Mode metric 1, "% Plausible Weights".

The compiled SQL is EXECUTED against Postgres and compared, measurement by
measurement, with a Python port of the written rules. The port computes each
z-score from the WHO L, M, S values (``who_wfa.z_score``) rather than reusing the
weight bounds the compiler emits, so a mistake in either path shows as a mismatch.

Each fixture baby puts one rule on a boundary:

* ref    -- a wrong entry fails, and the NEXT weight is compared with the last
            PASSING weight, so it passes (a "previous row" rule would fail it too).
* pre    -- preterm (GA 30): negative corrected age, so check 1 does not apply;
            with no earlier passing weight neither check applies and it counts as
            plausible (user decision 2026-11-27).
* young  -- the 14-day switch: on day 14 the 15% drop allows exactly 1650 from 2000.
* older  -- on day 15 the 10% drop's floor is 1750, so 1749 from 2000 fails.
* seed   -- the enrolment weight alone on its day is scored on check 1 only and
            fails it; with no passing reference the next weight is check 1 only.
* seedlate -- an enrolment weight AFTER a visit is still check 1 only (1500 g passes
            it though 40% below the visit before), and as a passing weight it becomes
            the reference, so the next visit's 2550 g fails against it.
* pre14  -- the 14-day switch reads CHRONOLOGICAL age: day 30 is past it although the
            corrected age (-12) is not, so the floor is 2000*0.9-50 = 1750 and 1740 fails.
* small  -- a LATER weight can fail check 1 alone: 1400 g on day 40 is inside the
            change band from 1100 g but below the WHO floor (1623 g).
* twice  -- two weights on one day are averaged: (2100 + 1100) / 2 = 1600 is below the
            day-10 floor of 1650 from 2000, though the larger reading alone is not.
* future -- an enrolment weight dated after the report date does not exist yet.
* edge   -- the WHO row is the one for THIS age: 1622.5 g is under day 40's floor
            (1622.849 g) and over day 39's.
* merged -- enrolment and first visit on the same day are averaged into one
            measurement, which is not seed-only, so check 2 applies to it.
* nodob  -- no date of birth: unscored, in neither count.
* range  -- 9,999 g (outside the series' own 250-8000 `valid`) is still counted,
            and fails.
* old    -- older than 365 days: no WHO row, so check 1 does not apply.
* late   -- a visit after the report date does not exist.
"""

from __future__ import annotations

import copy
from datetime import date, timedelta

import pytest

from connect_labs.semantic import who_wfa
from connect_labs.semantic.compiler import (
    RegistryError,
    case_row_columns,
    compile_indicator_sql,
    compile_props_sql,
    validate,
)
from connect_labs.semantic.tests.pg import connect_or_skip

psycopg2 = pytest.importorskip("psycopg2")

D0 = date(2026, 1, 1)
AS_OF = D0 + timedelta(days=200)
AS_OF_SQL = f"DATE '{AS_OF.isoformat()}'"

PLAUSIBILITY = {
    "sex": "CASE WHEN child_sex ~* '^m' THEN 1 WHEN child_sex ~* '^f' THEN 2 END",
    "birth_date": "child_dob",
    "age_offset_days": "CASE WHEN ga_wks < 37 THEN (40 - ga_wks) * 7 ELSE 0 END",
    "z_min": -6,
    "z_max": 5,
    "seed": True,
    "derived": [
        {"name": "pw_n", "sql": "COUNT(*) FILTER (WHERE scored)"},
        {"name": "pw_pass_n", "sql": "COUNT(*) FILTER (WHERE passes)"},
        {"name": "pw_n_28d", "sql": "COUNT(*) FILTER (WHERE scored AND day > (:as_of)::date - 28)"},
        {"name": "pw_pass_n_28d", "sql": "COUNT(*) FILTER (WHERE passes AND day > (:as_of)::date - 28)"},
        {"name": "pw_fail_days", "sql": "ARRAY_AGG(day ORDER BY day) FILTER (WHERE scored AND NOT passes)"},
    ],
}

PROPS = {
    "version": 1,
    "entity": {"name": "baby", "plural": "babies", "key": "baby_case_id", "cohort_date": "first_visit"},
    "constants": {"WMIN": 250, "WMAX": 8000},
    "aggregates": [
        {"name": "num_visits", "sql": "COUNT(*)"},
        {"name": "first_visit", "sql": "MIN(visit_date)"},
        {"name": "child_sex", "sql": "MIN(sex)"},
        {"name": "child_dob", "sql": "MIN(dob)"},
        {"name": "ga_wks", "sql": "MIN(ga)"},
        {"name": "birth_weight_g", "sql": "MIN(birth_weight_g)"},
    ],
    "properties": [{"name": "visited", "type": "bool", "sql": "num_visits > 0"}],
    "weight_series": {
        "value_column": "weight_g",
        "day_collapse": "AVG(weight_g)",
        "valid": "weight_g BETWEEN :WMIN AND :WMAX",
        "seed_reading": {
            "day": "reg_date",
            "value": "enrollment_weight_g",
            "exclude": "ABS(weight_g - birth_weight_g) < 1",
        },
        "derived": [{"name": "n_weight_days", "sql": "COUNT(*) FILTER (WHERE NOT is_seed)"}],
    },
}

INDICATORS = {
    "version": 1,
    "cube": "baby",
    "defaults": {"min_denominator": 1},
    "measures": [
        {"name": "pct_pw", "type": "number", "sql": "100.0 * {pw_pass} / NULLIF({pw_n}, 0)"},
        {"name": "pw_n", "type": "sum", "sql": "{CUBE}.pw_n"},
        {"name": "pw_pass", "type": "sum", "sql": "{CUBE}.pw_pass_n"},
        {"name": "pw_n_28d", "type": "sum", "sql": "{CUBE}.pw_n_28d"},
        {"name": "pw_pass_28d", "type": "sum", "sql": "{CUBE}.pw_pass_n_28d"},
    ],
}


def _props(**block_changes):
    props = copy.deepcopy(PROPS)
    props["weight_series"]["plausibility"] = {**copy.deepcopy(PLAUSIBILITY), **block_changes}
    return props


# ── The fixture ──────────────────────────────────────────────────────────────
# Per baby: sex, date of birth (days after D0, or None), GA weeks, birth weight,
# registration day and enrolment weight (or None), and visits as (day, weight).
BABIES = {
    "ref": ("male", 0, 38, 2000, 2, 2000, [(5, 2100), (10, 2250), (12, 3900), (15, 2400)]),
    "pre": ("female", 0, 30, 1000, 3, None, [(10, 700), (14, 760), (60, 1500)]),
    "young": ("male", 0, 40, 2100, 1, None, [(10, 2000), (14, 1650)]),
    "older": ("male", 0, 40, 2100, 1, None, [(10, 2000), (15, 1749)]),
    "seed": ("female", 0, 39, 2600, 5, 400, [(9, 2500), (16, 2700)]),
    "seedlate": ("female", 0, 40, 2600, 6, 1500, [(2, 2500), (10, 2550)]),
    "small": ("female", 0, 40, 1100, 1, None, [(3, 1100), (40, 1400), (47, 1800)]),
    "twice": ("male", 0, 40, 2000, 1, None, [(5, 2000), (10, 2100), (10, 1100)]),
    "future": ("female", 100, 40, 3000, 201, 2900, [(195, 3000)]),
    "edge": ("female", 0, 40, 1700, 1, None, [(40, 1622.5)]),
    "pre14": ("male", 0, 34, 2000, 1, None, [(20, 2000), (30, 1740)]),
    "merged": ("male", 0, 40, 2500, 6, 2300, [(1, 2600), (6, 2500), (20, 3000)]),
    "nodob": ("male", None, 40, 2500, 1, 2400, [(5, 2500), (12, 2700)]),
    "range": ("female", 0, 40, 2800, 1, None, [(4, 2900), (11, 9999), (18, 3200)]),
    "old": ("male", -400, 40, 3000, 1, None, [(2, 9500), (190, 9800)]),
    "late": ("female", 100, 40, 3000, 150, 3000, [(160, 3100), (190, 3300), (230, 3400)]),
}

DDL = """
DROP TABLE IF EXISTS pw_fixture_visits;
CREATE TABLE pw_fixture_visits (
    baby_case_id text, visit_date timestamp, weight_g float8, opportunity_id int, username text,
    reg_date date, enrollment_weight_g float8, birth_weight_g float8, sex text, dob date, ga float8
);
"""


@pytest.fixture(scope="module")
def conn():
    c = connect_or_skip("the plausibility test")
    cur = c.cursor()
    cur.execute(DDL)
    for baby, (sex, dob, ga, bw, reg, ew, visits) in BABIES.items():
        for i, (day, w) in enumerate(visits):
            first = i == 0
            cur.execute(
                "INSERT INTO pw_fixture_visits VALUES (%s, %s, %s, 1, 'flw1', %s, %s, %s, %s, %s, %s)",
                (
                    baby,
                    D0 + timedelta(days=day),
                    w,
                    D0 + timedelta(days=reg) if first else None,
                    ew if first else None,
                    bw if first else None,
                    sex,
                    D0 + timedelta(days=dob) if dob is not None else None,
                    ga,
                ),
            )
    c.commit()
    yield c
    c.close()


# ── The reference: the written rules, in Python ──────────────────────────────


def _reference(baby):
    """[(day, passes or None when unscored)] for one baby, per the spec."""
    sex, dob, ga, _bw, reg, ew, visits = BABIES[baby]
    readings = {}
    for day, w in visits:
        readings.setdefault(day, []).append((w, False))
    if ew is not None:
        readings.setdefault(reg, []).append((ew, True))
    as_of_day = (AS_OF - D0).days
    out = []
    ref = None  # (weight, day) of the last passing measurement
    for day in sorted(d for d in readings if d <= as_of_day):
        ws = readings[day]
        w = sum(x for x, _ in ws) / len(ws)
        seed_only = all(s for _, s in ws)
        if dob is None or sex is None:
            out.append((day, None))
            continue
        age = day - dob
        corrected = age - ((40 - ga) * 7 if ga is not None and ga < 37 else 0)
        code = 1 if sex.startswith("m") else 2
        check1 = None
        if 0 <= corrected <= who_wfa.MAX_AGE_DAYS:
            z = who_wfa.z_score(code, round(corrected), w / 1000)
            check1 = -6 - 1e-6 <= z <= 5 + 1e-6
        check2 = None
        if not seed_only and ref is not None:
            rw, rd = ref
            lower = rw * (1 - (0.15 if age <= 14 else 0.10)) - 50
            upper = rw + 50 * (rw / 1000) * (day - rd) + 50
            check2 = lower <= w <= upper
        passes = check1 is not False and check2 is not False
        if passes:
            ref = (w, day)
        out.append((day, passes))
    return out


def test_the_reference_puts_each_rule_on_its_boundary():
    """The fixture means what its docstring says, before any SQL is involved."""
    fails = {b: [d for d, p in _reference(b) if p is False] for b in BABIES}
    assert fails["ref"] == [12]  # 2400 on day 15 passes against 2250, not against 3900
    assert fails["pre"] == []  # corrected age negative throughout the early weights
    assert fails["young"] == []  # 1650 on day 14 passes: the floor is inclusive
    assert fails["older"] == [15]  # 1749 on day 15 fails
    assert fails["seed"] == [5]  # the 400 g enrolment weight, check 1 only
    assert fails["range"] == [11]
    assert fails["seedlate"] == [10]
    assert fails["pre14"] == [30]
    assert fails["small"] == [40]
    assert fails["twice"] == [10]
    assert fails["edge"] == [40]
    assert [d for d, _ in _reference("future")] == [195]
    assert fails["old"] == []
    assert all(p is None for _, p in _reference("nodob"))
    assert [d for d, _ in _reference("late")] == [150, 160, 190]
    # merged: day 6 is the average of 2500 (visit) and 2300 (enrolment) = 2400; not
    # seed-only, so check 2 against day 1's 2600 applies: floor 2600*0.85-50 = 2160.
    assert dict(_reference("merged"))[6] is True


# ── The SQL ──────────────────────────────────────────────────────────────────


def _case_rows(conn, props=None):
    sql, _ = compile_props_sql(props or _props(), INDICATORS, "SELECT * FROM pw_fixture_visits", as_of=AS_OF_SQL)
    cur = conn.cursor()
    cur.execute(sql)
    cols = [c.name for c in cur.description]
    return {r["baby_id"].split("|", 1)[1]: r for r in (dict(zip(cols, row)) for row in cur.fetchall())}


def test_every_measurement_matches_the_reference(conn):
    rows = _case_rows(conn)
    window_start = (AS_OF - D0).days - 28
    for baby in BABIES:
        ref = _reference(baby)
        scored = [(d, p) for d, p in ref if p is not None]
        row = rows[baby]
        assert row["pw_n"] == len(scored), baby
        assert row["pw_pass_n"] == sum(1 for _, p in scored if p), baby
        assert row["pw_n_28d"] == sum(1 for d, _ in scored if d > window_start), baby
        assert row["pw_pass_n_28d"] == sum(1 for d, p in scored if p and d > window_start), baby
        expected_fails = [D0 + timedelta(days=d) for d, p in scored if not p]
        assert list(row["pw_fail_days"] or []) == expected_fails, baby


def test_the_programme_rate_matches_the_reference(conn):
    sql = compile_indicator_sql(
        _props(), INDICATORS, "SELECT * FROM pw_fixture_visits", scope="programme", as_of=AS_OF_SQL
    )
    cur = conn.cursor()
    cur.execute(sql)
    row = dict(zip([c.name for c in cur.description], cur.fetchone()))
    scored = [p for b in BABIES for _, p in _reference(b) if p is not None]
    assert int(row["pw_n"]) == len(scored)
    assert int(row["pw_pass"]) == sum(scored)
    assert float(row["pct_pw"]) == pytest.approx(100.0 * sum(scored) / len(scored))


def test_parameters_move_the_verdicts(conn):
    """The numbers are data: a 30 g leeway makes day 14's 1650 fail (floor 1680)."""
    rows = _case_rows(conn, _props(leeway_g=30))
    assert [d.isoformat() for d in rows["young"]["pw_fail_days"]] == ["2026-01-15"]


def test_the_existing_series_is_untouched(conn):
    """Plausibility reads every weight; the series keeps its own valid/exclude rules."""
    rows = _case_rows(conn)
    assert rows["range"]["n_weight_days"] == 2  # 9,999 g is outside the series' 250-8000


# ── Opt-in: a registry without the block compiles exactly as before ─────────


def test_without_the_block_nothing_is_emitted():
    sql, _ = compile_props_sql(PROPS, INDICATORS | {"measures": []}, "SELECT * FROM v", as_of=AS_OF_SQL)
    assert sql.startswith("WITH visits_all AS (")
    assert "RECURSIVE" not in sql and "pw_" not in sql
    with_block, _ = compile_props_sql(_props(), INDICATORS, "SELECT * FROM v", as_of=AS_OF_SQL)
    assert with_block.startswith("WITH RECURSIVE visits_all AS (")


def test_the_block_names_are_case_row_columns():
    assert {"pw_n", "pw_pass_n", "pw_fail_days"} <= case_row_columns(_props())
    assert "pw_n" not in case_row_columns(PROPS)


# ── Validation ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "change, needle",
    [
        ({"z_min": None}, "z_min: required"),
        ({"z_min": 6}, "z_min must be below z_max"),
        ({"drop_young": 2}, "drop_young: must be a number"),
        ({"seed": "yes"}, "seed: must be true or false"),
        ({"sex": "(SELECT 1)"}, "plausibility.sex"),
        ({"birth_date": "no_such_column"}, "plausibility.birth_date"),
        ({"age_offset_days": "MAX(ga_wks)"}, "plausibility.age_offset_days"),
        ({"readings": "pg_sleep(1) IS NULL"}, "plausibility.readings"),
        ({"derived": []}, "derived: must be a non-empty list"),
        ({"derived": [{"name": "num_visits", "sql": "COUNT(*)"}]}, "already used"),
        ({"derived": [{"name": "x", "sql": "COUNT(*) FILTER (WHERE child_sex IS NULL)"}]}, "derived.x"),
        ({"surprise": 1}, "surprise: unknown key"),
    ],
)
def test_a_bad_block_is_refused(change, needle):
    problems = validate(_props(**change), INDICATORS)
    assert any(needle in p for p in problems), problems
    with pytest.raises(RegistryError):
        compile_props_sql(_props(**change), INDICATORS, "SELECT * FROM v")


def test_seed_needs_a_seed_reading():
    props = _props()
    del props["weight_series"]["seed_reading"]
    assert any("no seed_reading" in p for p in validate(props, INDICATORS))


def test_a_good_block_validates():
    assert validate(_props(), INDICATORS) == []


def test_the_who_bounds_are_the_weights_at_the_cutoffs():
    """Spot values from the WHO expanded tables, and z at every bound is the cutoff."""
    bounds = {(s, a): (lo, hi) for s, a, lo, hi in who_wfa.bounds_grams(-6, 5)}
    assert len(bounds) == 732
    assert bounds[(1, 0)] == (943.294, 6253.21)
    assert bounds[(2, 365)] == (3968.688, 16328.949)
    for (sex, age), (lo, hi) in bounds.items():
        assert who_wfa.z_score(sex, age, lo / 1000) == pytest.approx(-6, abs=1e-5)
        assert who_wfa.z_score(sex, age, hi / 1000) == pytest.approx(5, abs=1e-5)
