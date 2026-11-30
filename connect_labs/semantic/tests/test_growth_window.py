"""Registry lookup tables (`tables` + `interpolate`) and the plausibility walk's growth window
(`anchor_date`): KC Metrics Mode metric 3, "Weight-Adjusted Growth Rate".

Executed against Postgres and compared with Python ports of the written rules:

* the interpolation SQL the compiler generates, over a fine grid of velocities in every band of
  the real conversion table, against ``tables.interpolate``;
* a growth window per fixture baby (start = first plausible VISIT weight on or after enrolment,
  last = last plausible visit weight through day 42, Analysis Ready = 3+ such weights spanning
  14+ days), velocity and adjusted velocity, against a port that re-derives each verdict.
"""

from __future__ import annotations

import copy
from datetime import date, timedelta

import pytest

from connect_labs.semantic import tables
from connect_labs.semantic.compiler import RegistryError, compile_props_sql, validate
from connect_labs.semantic.tests.pg import connect_or_skip
from connect_labs.semantic.tests.test_plausibility import INDICATORS, PLAUSIBILITY, PROPS

psycopg2 = pytest.importorskip("psycopg2")

# The current table of the KC Metrics Mode doc (27 Nov 2026): columns are start-weight bands.
TABLE = {
    "bands": [
        {"name": "<1000", "below": 1000},
        {"name": "1000-1499", "from": 1000, "below": 1500},
        {"name": "1500-1749", "from": 1500, "below": 1750},
        {"name": "1750-1999", "from": 1750, "below": 2000},
        {"name": "2000+", "from": 2000},
    ],
    "rows": [
        {"out": o, "values": v}
        for o, v in [
            (-4, [12.3, 1.6, -3.8, 0.0, -3.3]),
            (-3, [12.4, 4.4, -1.5, 1.5, -2.8]),
            (-2, [12.4, 4.4, -1.5, 1.5, -2.8]),
            (-1, [12.5, 5.0, 1.6, 1.9, -2.5]),
            (0, [12.5, 5.0, 1.6, 1.9, -2.5]),
            (1, [12.5, 5.0, 1.6, 1.9, -2.5]),
            (2, [12.6, 6.0, 2.3, 3.3, -1.5]),
            (3, [12.8, 6.5, 3.2, 4.0, -0.2]),
            (4, [13.0, 7.3, 4.2, 4.2, 1.0]),
            (5, [13.4, 7.8, 5.4, 5.0, 2.2]),
            (6, [13.6, 8.2, 6.1, 5.4, 2.2]),
            (7, [14.0, 8.9, 7.0, 5.9, 2.3]),
            (8, [14.4, 10.3, 8.0, 6.6, 4.0]),
            (9, [14.6, 11.4, 9.0, 7.2, 4.6]),
            (10, [14.8, 12.3, 10.0, 7.9, 5.7]),
            (11, [17.5, 13.9, 11.0, 8.7, 7.0]),
            (12, [18.2, 15.3, 12.0, 9.3, 8.2]),
            (13, [20.3, 16.9, 13.0, 10.0, 10.5]),
            (14, [22.1, 18.2, 14.0, 10.9, 13.1]),
            (15, [25.2, 19.3, 15.0, 11.5, 14.4]),
            (16, [26.7, 20.6, 16.0, 12.2, 14.8]),
            (17, [27.4, 21.8, 17.0, 12.9, 16.0]),
            (18, [28.8, 23.0, 18.0, 13.6, 16.4]),
            (19, [29.0, 24.4, 19.0, 14.5, 16.8]),
            (20, [30.5, 25.8, 20.0, 15.5, 17.3]),
            (21, [31.0, 26.9, 21.0, 16.5, 17.9]),
            (22, [32.3, 27.7, 22.0, 17.4, 19.1]),
            (23, [34.1, 29.2, 23.0, 18.9, 23.3]),
            (24, [34.2, 29.9, 24.0, 19.9, 25.1]),
            (25, [34.3, 32.1, 24.9, 20.8, 27.2]),
            (26, [34.3, 32.8, 25.9, 21.5, 27.6]),
            (27, [34.3, 33.7, 26.9, 23.4, 27.6]),
            (28, [34.4, 34.4, 27.5, 24.7, 27.6]),
        ]
    ],
}


@pytest.fixture(scope="module")
def conn():
    c = connect_or_skip("the growth window test")
    yield c
    c.close()


# ── Tables ───────────────────────────────────────────────────────────────────


def test_the_rules_on_hand_worked_values():
    assert tables.interpolate(TABLE, 1600, 14.0, 1) == 14.0  # an exact row
    assert tables.interpolate(TABLE, 1600, 1.6, 1) == 0.0  # rows -1, 0, 1 tie: their mean
    assert tables.interpolate(TABLE, 1600, -10, 1) == -4.0  # below the first row: clamped
    assert tables.interpolate(TABLE, 1600, 99, 1) == 28.0  # above the last row: clamped
    assert tables.interpolate(TABLE, 1800, 11.0, 1) == 14.2  # 14 + 0.1/0.6, rounded
    assert tables.interpolate(TABLE, 900, 34.3, 1) == 26.0  # rows 25-27 tie
    assert tables.interpolate(TABLE, 2100, 27.6, 1) == 27.0  # the top tie, clamped above
    assert tables.interpolate(TABLE, 1499.99, 5.0, 1) == 0.0  # 1000-1499: the band is half-open
    assert tables.interpolate(TABLE, 1500, 5.0, 1) == 4.7  # 1500 is the next band
    assert tables.interpolate(TABLE, None, 5.0, 1) is None


def test_the_generated_sql_equals_the_rules_across_every_band(conn):
    sql = tables.interpolate_sql(TABLE, "bw", "v", 1)
    grid = [
        (bw, round(-12 + i * 0.05, 2))
        for bw in (950, 1000, 1499, 1500, 1749, 1750, 1999, 2000, 3200)
        for i in range(1041)
    ]
    grid += [(bw, v) for bw in (950, 1200, 1600, 1800, 2400) for r in TABLE["rows"] for v in r["values"]]
    cur = conn.cursor()
    cur.execute("DROP TABLE IF EXISTS interp_grid; CREATE TEMP TABLE interp_grid (bw float8, v float8)")
    cur.executemany("INSERT INTO interp_grid VALUES (%s, %s)", grid)
    cur.execute(f"SELECT bw, v, {sql} FROM interp_grid")
    mismatches = [
        (bw, v, got, tables.interpolate(TABLE, bw, v, 1))
        for bw, v, got in cur.fetchall()
        if float(got) != tables.interpolate(TABLE, bw, v, 1)
    ]
    assert not mismatches, mismatches[:10]
    assert len(grid) > 9000


@pytest.mark.parametrize(
    "change, needle",
    [
        (lambda t: t["rows"][3]["values"].__setitem__(2, 9.9), "must not decrease"),
        (lambda t: t["rows"][1].__setitem__("out", -5), "strictly increase"),
        (lambda t: t["bands"][1].__setitem__("from", 900), "no gap, no overlap"),
        (lambda t: t["rows"][0]["values"].pop(), "one number per band"),
        (lambda t: t["bands"][0].__setitem__("from", 0), "only the first band"),
    ],
)
def test_a_bad_table_is_refused(change, needle):
    t = copy.deepcopy(TABLE)
    change(t)
    assert any(needle in p for p in tables.table_problems("t", t))


# ── The growth window over the plausibility walk ─────────────────────────────

D0 = date(2026, 1, 1)
AS_OF = D0 + timedelta(days=150)
AS_OF_SQL = f"DATE '{AS_OF.isoformat()}'"
WINDOW = 42

# baby: (dob, enrolment day, enrolment weight, visits [(day, weight)]); all male, term, scored.
BABIES = {
    "ready": (0, 5, 1500, [(5, 1600), (12, 1700), (19, 1850), (33, 2100)]),
    "two": (0, 5, 1500, [(6, 1600), (30, 1900)]),
    "short": (0, 5, 1500, [(6, 1600), (10, 1650), (19, 1700)]),
    "badfirst": (0, 3, 1400, [(4, 9999), (8, 1500), (15, 1600), (25, 1750)]),
    "late": (0, 2, 1900, [(3, 1950), (10, 2050), (20, 2200), (44, 2600), (45, 2700)]),
    "early": (0, 10, 1800, [(8, 1800), (11, 1850), (18, 1950), (30, 2150)]),
    "small": (0, 0, 960, [(0, 980), (7, 1080), (20, 1350)]),
    "big": (0, 3, 2300, [(5, 2400), (20, 2700), (40, 3300)]),
}

# The plausible VISIT weights in the growth window (enrolment day through day 42).
_IN_WINDOW = "passes AND NOT is_seed AND day BETWEEN anchor_day AND anchor_day + :GW"
GROWTH_DERIVED = [
    {
        "name": "g_n",
        "sql": f"COUNT(*) FILTER (WHERE {_IN_WINDOW})",
    },
    {
        "name": "g_start_day",
        "sql": f"MIN(day) FILTER (WHERE {_IN_WINDOW})",
    },
    {
        "name": "g_last_day",
        "sql": f"MAX(day) FILTER (WHERE {_IN_WINDOW})",
    },
    {
        "name": "g_start_w",
        "sql": f"(ARRAY_AGG(w_visit ORDER BY day) FILTER (WHERE {_IN_WINDOW}))[1]",
    },
    {
        "name": "g_last_w",
        "sql": f"(ARRAY_AGG(w_visit ORDER BY day DESC) FILTER (WHERE {_IN_WINDOW}))[1]",
    },
]
GROWTH_PROPERTIES = [
    {"name": "analysis_ready", "type": "bool", "sql": "COALESCE(g_n, 0) >= 3 AND g_last_day - g_start_day >= 14"},
    {
        "name": "g_velocity",
        "sql": (
            "CASE WHEN analysis_ready THEN (g_last_w - g_start_w) / (g_last_day - g_start_day)"
            " / ((g_start_w + g_last_w) / 2.0 / 1000.0) END"
        ),
    },
    {
        "name": "g_adj_velocity",
        "interpolate": {"table": "velocity_conversion", "band_by": "g_start_w", "x": "g_velocity", "round": 1},
    },
]


def _props(**extra):
    props = copy.deepcopy(PROPS)
    props["constants"]["GW"] = WINDOW
    props["aggregates"].append({"name": "enrol_d", "sql": "MIN(reg_date)"})
    block = copy.deepcopy(PLAUSIBILITY)
    block["anchor_date"] = "enrol_d"
    block["derived"] = block["derived"] + copy.deepcopy(GROWTH_DERIVED)
    props["weight_series"]["plausibility"] = block
    props["tables"] = {"velocity_conversion": copy.deepcopy(TABLE)}
    props["properties"] = props["properties"] + copy.deepcopy(GROWTH_PROPERTIES)
    props.update(extra)
    return tables.fill(props)


def _reference(baby):
    """Per the spec: verdicts as in metric 1 (male, term), then the growth window."""
    from connect_labs.semantic import who_wfa

    dob, reg, ew, visits = BABIES[baby]
    readings = {}
    for day, w in visits:
        readings.setdefault(day, []).append((w, False))
    readings.setdefault(reg, []).append((ew, True))
    ref, measured = None, []
    for day in sorted(readings):
        ws = readings[day]
        w = sum(x for x, _ in ws) / len(ws)
        visit = [x for x, s in ws if not s]
        age = day - dob
        check1 = -6 - 1e-6 <= who_wfa.z_score(1, age, w / 1000) <= 5 + 1e-6 if 0 <= age <= 365 else None
        check2 = None
        if visit and ref is not None:
            lower = ref[0] * (1 - (0.15 if age <= 14 else 0.10)) - 50
            check2 = lower <= w <= ref[0] + 50 * (ref[0] / 1000) * (day - ref[1]) + 50
        passes = check1 is not False and check2 is not False
        if passes:
            ref = (w, day)
        if passes and visit and reg <= day <= reg + WINDOW:
            measured.append((day, sum(visit) / len(visit)))
    ready = len(measured) >= 3 and measured[-1][0] - measured[0][0] >= 14
    if not ready:
        return {"ready": False, "adj": None}
    (d0, w0), (d1, w1) = measured[0], measured[-1]
    v = (w1 - w0) / (d1 - d0) / ((w0 + w1) / 2 / 1000)
    return {"ready": True, "start": (d0, w0), "last": (d1, w1), "adj": tables.interpolate(TABLE, w0, v, 1)}


def test_the_fixture_puts_each_rule_on_its_boundary():
    r = {b: _reference(b) for b in BABIES}
    assert r["ready"]["ready"] and r["ready"]["start"] == (5, 1600)  # the visit weight, not the average with 1500
    assert not r["two"]["ready"] and not r["short"]["ready"]  # 2 weights; 3 weights over 13 days
    assert r["badfirst"]["start"] == (8, 1500)  # the failed first visit is not the start
    assert r["late"]["last"] == (44, 2600)  # day 44 = enrolment day 2 + 42 is in; day 45 is not
    assert r["early"]["start"] == (11, 1850)  # a visit before enrolment is not the start
    assert r["small"]["ready"] and r["small"]["start"][1] < 1000 and r["big"]["ready"]


def test_the_window_matches_the_reference(conn):
    cur = conn.cursor()
    cur.execute(
        "DROP TABLE IF EXISTS gw_visits; CREATE TABLE gw_visits (baby_case_id text, visit_date timestamp,"
        " weight_g float8, opportunity_id int, username text, reg_date date, enrollment_weight_g float8,"
        " birth_weight_g float8, sex text, dob date, ga float8)"
    )
    for baby, (dob, reg, ew, visits) in BABIES.items():
        for i, (day, w) in enumerate(visits):
            cur.execute(
                "INSERT INTO gw_visits VALUES (%s, %s, %s, 1, 'flw1', %s, %s, NULL, 'male', %s, 40)",
                (
                    baby,
                    D0 + timedelta(days=day),
                    w,
                    D0 + timedelta(days=reg),
                    ew if i == 0 else None,
                    D0 + timedelta(days=dob),
                ),
            )
    conn.commit()
    sql, _ = compile_props_sql(_props(), INDICATORS, "SELECT * FROM gw_visits", as_of=AS_OF_SQL)
    cur.execute(sql)
    cols = [c.name for c in cur.description]
    rows = {r["baby_id"].split("|", 1)[1]: r for r in (dict(zip(cols, x)) for x in cur.fetchall())}
    for baby in BABIES:
        ref, row = _reference(baby), rows[baby]
        assert bool(row["analysis_ready"]) == ref["ready"], baby
        if ref["ready"]:
            assert (row["g_start_day"] - D0).days == ref["start"][0] and row["g_start_w"] == ref["start"][1], baby
            assert (row["g_last_day"] - D0).days == ref["last"][0] and row["g_last_w"] == ref["last"][1], baby
            assert float(row["g_adj_velocity"]) == ref["adj"], baby
        else:
            assert row["g_adj_velocity"] is None, baby


# ── Validation and opt-in ────────────────────────────────────────────────────


def test_a_stale_formula_is_refused_and_fill_repairs_it():
    props = _props()
    assert validate(props, INDICATORS) == []
    props["tables"]["velocity_conversion"]["rows"][10]["values"][2] = 6.2  # the table changes
    assert any("not the formula its table generates" in p for p in validate(props, INDICATORS))
    assert validate(tables.fill(props), INDICATORS) == []
    with pytest.raises(RegistryError):
        compile_props_sql(props, INDICATORS, "SELECT * FROM v")


def test_growth_columns_need_anchor_date():
    props = _props()
    del props["weight_series"]["plausibility"]["anchor_date"]
    assert any("g_n" in p for p in validate(props, INDICATORS))


def test_a_registry_without_tables_is_returned_as_is():
    assert tables.fill(PROPS) is PROPS
    assert tables.problems(PROPS) == []
    with_block, _ = compile_props_sql(_props(), INDICATORS, "SELECT * FROM v", as_of=AS_OF_SQL)
    assert "pw_growth" in with_block
    plain = copy.deepcopy(PROPS)
    plain["weight_series"]["plausibility"] = copy.deepcopy(PLAUSIBILITY)
    assert "pw_growth" not in compile_props_sql(plain, INDICATORS, "SELECT * FROM v", as_of=AS_OF_SQL)[0]


def test_the_validate_tool_fills_the_formula_as_the_write_path_does():
    """A registry sent with the table and the interpolate spec but no sql validates: the tool
    generates the formula, as saving does (workflow/data_access create_registry/update_registry)."""
    from connect_labs.mcp.tools.semantic import semantic_registry_validate

    props = _props()
    for p in props["properties"]:
        if "interpolate" in p:
            del p["sql"]
    fn = getattr(semantic_registry_validate, "__wrapped__", semantic_registry_validate)
    assert fn(None, props, INDICATORS) == {"valid": True, "errors": []}
