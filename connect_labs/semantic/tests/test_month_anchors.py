"""Outcome-month scopes: `entity.month_anchors` and the `anchor_month:<name>` scopes.

Every month scope groups by `cohort_month`, the month an entity REGISTERED. A figure
about an outcome (alive at day 60) is then filed months before the outcome closed. A
registry may declare `entity.month_anchors: {name: sql over properties}`; each
becomes a `<name>_month` column on `props`, and `anchor_month:<name>` (plus its llo
and opportunity forms) groups by it.

The static checks pin that a registry WITHOUT anchors compiles exactly as before,
that the anchor columns sit after the property levels, and that an anchor the
registry does not declare is refused by name. The execution test (Postgres) pins a
hand-computed case: a baby registered in January is counted in March for d60.
"""

from __future__ import annotations

import copy
from datetime import date
from pathlib import Path

import pytest

from connect_labs.semantic import snapshot as snap
from connect_labs.semantic.compiler import (
    RegistryError,
    compile_indicator_sql,
    compile_props_sql,
    compile_rollup_sql,
    scope_columns,
    validate_properties_doc,
)
from connect_labs.semantic.tests.pg import connect_or_skip
from connect_labs.utils import fast_yaml

VISIT_SQL = "SELECT * FROM ma_fixture_visits"
AS_OF = "DATE '2026-06-30'"

PROPS = {
    "version": 1,
    "entity": {"name": "baby", "plural": "babies", "key": "baby_case_id", "cohort_date": "reg"},
    "aggregates": [
        {"name": "num_visits", "sql": "COUNT(*)"},
        {"name": "first_visit", "sql": "MIN(visit_date)"},
        {"name": "reg", "sql": "MIN(reg_date)"},
        {"name": "died", "sql": "MIN(died_date)"},
    ],
    "properties": [
        {"name": "enrol_date", "type": "date", "sql": "reg"},
        {"name": "one", "type": "number", "sql": "1"},
        {
            "name": "dead_d60",
            "type": "number",
            "sql": "CASE WHEN died IS NOT NULL AND died <= enrol_date + 60 THEN 1 ELSE 0 END",
        },
    ],
}

INDICATORS = {
    "version": 1,
    "cube": "baby",
    "defaults": {"min_denominator": 1},
    "measures": [
        {"name": "n_babies", "type": "sum", "sql": "{CUBE}.one"},
        {"name": "n_dead", "type": "sum", "sql": "{CUBE}.dead_d60"},
        {"name": "pct_dead", "type": "number", "sql": "100.0 * {n_dead} / NULLIF({n_babies}, 0)"},
    ],
}

LLO_MAP = {1: "EHA", 2: "GHI"}


def _anchored(**anchors):
    props = copy.deepcopy(PROPS)
    props["entity"]["month_anchors"] = anchors or {"d60": "enrol_date + 60"}
    return props


# ── No anchors: nothing changes ──────────────────────────────────────────────


KMC = Path(__file__).resolve().parents[1] / "registry" / "kmc"


@pytest.mark.parametrize("compile_fn", ["rollup", "single", "props"])
def test_a_registry_without_anchors_compiles_exactly_as_before(compile_fn):
    """The opt-in is free: the only new SQL is the final `props` CTE, and only
    when anchors are declared. Stripping that CTE back to its one-line form gives
    the unanchored statement byte for byte, and the unanchored form is the
    one-line `props AS (SELECT * FROM props_N)` it has always been."""
    props_doc = fast_yaml.safe_load((KMC / "properties.yml").read_text())
    registry = fast_yaml.safe_load((KMC / "indicators.yml").read_text())
    anchored = copy.deepcopy(props_doc)
    anchored["entity"]["month_anchors"] = {"d60": "first_visit::date + 60"}

    def run(p):
        if compile_fn == "rollup":
            return compile_rollup_sql(p, registry, VISIT_SQL, scopes=["programme", "month"], as_of=AS_OF)
        if compile_fn == "single":
            return compile_indicator_sql(p, registry, VISIT_SQL, scope="month", as_of=AS_OF)
        return compile_props_sql(p, registry, VISIT_SQL, as_of=AS_OF)[0]

    plain, with_anchor = run(props_doc), run(anchored)
    assert "_month AS" not in plain.split("props AS (")[-1].split(")")[0]
    start = with_anchor.index("props AS (\n    SELECT ")
    end = with_anchor.index("\n)", start) + 2
    final = with_anchor[start:end].split("FROM ")[-1].split("\n")[0]
    restored = with_anchor[:start] + f"props AS (SELECT * FROM {final})" + with_anchor[end:]
    if compile_fn == "props":
        restored = restored.replace(", props.d60_month", "")
    assert restored == plain
    # An empty mapping is the same as none.
    empty = copy.deepcopy(props_doc)
    empty["entity"]["month_anchors"] = {}
    assert run(empty) == plain


# ── Anchors compile ──────────────────────────────────────────────────────────


def test_anchor_columns_sit_after_the_property_levels():
    sql = compile_rollup_sql(
        _anchored(d60="enrol_date + 60", d42="enrol_date + 42"),
        INDICATORS,
        VISIT_SQL,
        scopes=["programme", "anchor_month:d60", "llo_anchor_month:d42", "opportunity_anchor_month:d60"],
        as_of=AS_OF,
        llo_map=LLO_MAP,
    )
    props_cte = sql[sql.index("props AS (") :]
    assert "DATE_TRUNC('month', (enrol_date + 60))::date AS d60_month" in props_cte
    assert "DATE_TRUNC('month', (enrol_date + 42))::date AS d42_month" in props_cte
    # Read from the LAST property level, so every property is visible to it.
    assert sql.index("props_1 AS (") < sql.index("props AS (") or "props_1" not in sql
    assert "(props.d60_month)" in sql
    assert "(props.llo, props.d42_month)" in sql
    assert "(props.opportunity_id, props.d60_month)" in sql
    assert "THEN 'anchor_month:d60'" in sql
    assert "THEN 'llo_anchor_month:d42'" in sql


def test_scope_columns():
    assert scope_columns("llo_month") == ["llo", "cohort_month"]
    assert scope_columns("anchor_month:d60") == ["d60_month"]
    assert scope_columns("llo_anchor_month:fv") == ["llo", "fv_month"]
    assert scope_columns("opportunity_anchor_month:d42") == ["opportunity_id", "d42_month"]


def test_the_props_table_carries_the_anchor_month():
    sql, _ = compile_props_sql(_anchored(), INDICATORS, VISIT_SQL, as_of=AS_OF)
    assert "props.d60_month" in sql.split("SELECT props.case_id")[-1]


# ── Refused by name ──────────────────────────────────────────────────────────


def test_an_undeclared_anchor_is_refused_by_name():
    with pytest.raises(RegistryError, match="'nope'"):
        compile_rollup_sql(_anchored(), INDICATORS, VISIT_SQL, scopes=["anchor_month:nope"], as_of=AS_OF)
    with pytest.raises(RegistryError, match="does not declare"):
        compile_rollup_sql(PROPS, INDICATORS, VISIT_SQL, scopes=["anchor_month:d60"], as_of=AS_OF)


def test_an_llo_anchor_scope_without_an_llo_map_is_refused():
    with pytest.raises(RegistryError, match="llo_map"):
        compile_rollup_sql(_anchored(), INDICATORS, VISIT_SQL, scopes=["llo_anchor_month:d60"], as_of=AS_OF)


@pytest.mark.parametrize("scope", ["anchor_month", "anchor_month:", "anchor_month:D60", "foo_month:d60"])
def test_a_malformed_anchor_scope_is_unknown(scope):
    with pytest.raises(RegistryError, match="unknown scope"):
        compile_rollup_sql(_anchored(), INDICATORS, VISIT_SQL, scopes=[scope], as_of=AS_OF)


@pytest.mark.parametrize(
    "anchors, problem",
    [
        ({"D60": "enrol_date + 60"}, "lower-case"),
        ({"d60": "no_such_column + 60"}, "no_such_column"),
        ({"d60": ""}, "non-empty"),
        ({"cohort": "enrol_date"}, "already a column"),
    ],
)
def test_bad_anchors_do_not_validate(anchors, problem):
    problems = validate_properties_doc(_anchored(**anchors))
    assert any(problem in p for p in problems), problems


def test_good_anchors_validate():
    assert validate_properties_doc(_anchored(d60="enrol_date + 60", fv="enrol_date + one")) == []


# ── Executed: a January baby lands in March for d60 ──────────────────────────

# (baby, opportunity, registered, died)
BABIES = [
    ("a", 1, date(2026, 1, 10), date(2026, 2, 1)),  # d60 = 11 Mar, dead by then
    ("b", 1, date(2026, 1, 20), None),  # d60 = 21 Mar, alive
    ("c", 2, date(2026, 2, 5), None),  # d60 = 6 Apr, alive
    ("d", 2, date(2026, 5, 20), None),  # d60 = 19 Jul, after the as-of month
]

DDL = """
DROP TABLE IF EXISTS ma_fixture_visits;
CREATE TABLE ma_fixture_visits (
    baby_case_id text, visit_date timestamp, opportunity_id int, username text, reg_date date, died_date date
);
"""


@pytest.fixture(scope="module")
def conn():
    c = connect_or_skip("the month-anchor test")
    cur = c.cursor()
    cur.execute(DDL)
    for baby, opp, reg, died in BABIES:
        cur.execute("INSERT INTO ma_fixture_visits VALUES (%s, %s, %s, 'flw1', %s, %s)", (baby, reg, opp, reg, died))
    c.commit()
    yield c
    cur = c.cursor()
    cur.execute("DROP TABLE IF EXISTS ma_fixture_visits")
    c.commit()
    c.close()


def _rows(conn, sql):
    cur = conn.cursor()
    cur.execute(sql)
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def test_a_baby_registered_in_january_counts_in_march_for_d60(conn):
    sql = compile_rollup_sql(
        _anchored(),
        INDICATORS,
        VISIT_SQL,
        scopes=["month", "anchor_month:d60", "llo_anchor_month:d60"],
        as_of=AS_OF,
        llo_map=LLO_MAP,
    )
    rows = _rows(conn, sql)

    def series(scope, column, llo=None):
        return {
            str(r[column])[:7]: (int(r["n_cases"]), None if r["pct_dead"] is None else float(r["pct_dead"]))
            for r in rows
            if r["scope"] == scope and (llo is None or r["llo"] == llo)
        }

    # By registration month (unchanged): January holds a and b.
    assert series("month", "cohort_month") == {"2026-01": (2, 50.0), "2026-02": (1, 0.0), "2026-05": (1, 0.0)}
    # By d60 month, by hand: a and b close in March (1 of 2 dead = 50%), c in
    # April (0 of 1), d in July. Two months after registration, not in it.
    assert series("anchor_month:d60", "d60_month") == {
        "2026-03": (2, 50.0),
        "2026-04": (1, 0.0),
        "2026-07": (1, 0.0),
    }
    assert series("llo_anchor_month:d60", "d60_month", llo="EHA") == {"2026-03": (2, 50.0)}
    assert series("llo_anchor_month:d60", "d60_month", llo="GHI") == {"2026-04": (1, 0.0), "2026-07": (1, 0.0)}


# ── The snapshot payload: outcomeMonthly ─────────────────────────────────────

PCT = {"id": "pct_dead", "indicator": "pct_deceased_d60", "unit": "%", "direction": "lower", "bands": [5, 10]}
VPC = {"id": "vpc", "indicator": "visits_per_case_60", "direction": "higher", "bands": [6, 4]}
OTHER = {"id": "other", "indicator": "not_listed", "direction": "higher", "bands": [1, 0]}
DEPLOY = {"llo_map": {1: "EHA", 2: "GHI"}, "settings": {}, "app_asks": {}, "asks_as": {}}


def _payload_rows():
    def row(scope, month=None, llo=None, n=2, pct=50.0, vpc=7.0):
        r = {"scope": scope, "n_cases": n, "pct_dead": pct, "pct_dead_denominator": n, "vpc": vpc}
        r.update({"vpc_denominator": n, "other": 1, "other_denominator": n})
        if month:
            r["d60_month"] = date.fromisoformat(month + "-01")
        if llo:
            r["llo"] = llo
        return r

    return [
        row("programme", n=4),
        row("anchor_month:d60", "2026-03"),
        row("anchor_month:d60", "2026-04", n=1, pct=0.0),
        row("anchor_month:d60", "2026-07", n=1, pct=0.0),  # after the as-of month
        {**row("anchor_month:d60", n=0), "d60_month": None},  # no anchor date
        row("llo_anchor_month:d60", "2026-03", llo="EHA"),
        row("llo_anchor_month:d60", "2026-04", llo="GHI", n=1, pct=0.0),
    ]


def _build(spec, rows=None):
    return snap.build(
        spec=spec,
        rows=_payload_rows() if rows is None else rows,
        measures=[PCT, VPC, OTHER],
        deployment=DEPLOY,
        as_of="2026-06-30",
        generated_at="x",
    )


def test_outcome_monthly_carries_only_the_listed_indicators_up_to_the_as_of_month():
    payload = _build({"outcome_months": {"d60": ["pct_deceased_d60", "visits_per_case_60"]}})
    om = payload["outcomeMonthly"]
    assert set(om) == {"d60"}
    assert set(om["d60"]) == {"all", "llo:EHA", "llo:GHI"}
    assert [p["month"] for p in om["d60"]["all"]] == ["2026-03", "2026-04"]
    march = om["d60"]["all"][0]
    assert set(march["ind"]) == {"pct_deceased_d60", "visits_per_case_60"}
    assert march["n"] == 2
    assert march["ind"]["pct_deceased_d60"] == {"id": "pct_deceased_d60", "n": 2, "value": 0.5, "band": "red"}
    assert [p["month"] for p in om["d60"]["llo:GHI"]] == ["2026-04"]


def test_without_the_key_the_payload_is_unchanged():
    spec = {"min_denominator_default": 1}
    plain = _build(spec)
    assert "outcomeMonthly" not in plain
    # Rows for an anchor scope nothing asked for change nothing either.
    assert plain == _build(spec, rows=[r for r in _payload_rows() if r["scope"] == "programme"])


def test_an_indicator_the_registry_does_not_grade_is_refused():
    with pytest.raises(ValueError, match="nope"):
        _build({"outcome_months": {"d60": ["pct_deceased_d60", "nope"]}})


@pytest.mark.parametrize("bad", [[], {"d60": []}, {"d60": "pct"}, {"d60": [1]}])
def test_a_malformed_outcome_months_is_refused(bad):
    with pytest.raises(ValueError, match="outcome_months"):
        snap.outcome_months_spec({"outcome_months": bad})


def test_outcome_month_scopes_are_programme_and_llo_only():
    spec = {"outcome_months": {"d60": ["a"], "fv": ["b"]}}
    assert snap.outcome_month_scopes(spec, {1: "EHA"}) == [
        "anchor_month:d60",
        "llo_anchor_month:d60",
        "anchor_month:fv",
        "llo_anchor_month:fv",
    ]
    assert snap.outcome_month_scopes(spec, {}) == ["anchor_month:d60", "anchor_month:fv"]
    assert snap.outcome_month_scopes({}, {1: "EHA"}) == []
