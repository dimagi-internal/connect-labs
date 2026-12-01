"""The semantic layer, EXECUTED in process.

The registry, compiler, Layer 1 and gates were all proven and none of them were
reachable: a grep for ``connect_labs.semantic`` across the application returned the
package and its own tests and nothing else. The workflow named "SQL semantic layer"
was serving numbers frozen into a saved run rather than numbers this code produced.

These run the real thing against real Postgres through the same
``connection.cursor()`` the analysis SQL backend uses, because "it compiles" was
never the claim in question.
"""

from __future__ import annotations

import pytest

from connect_labs.semantic.runtime import SemanticRuntimeError, evaluate, filter_to_series, load_registry

psycopg2 = pytest.importorskip("psycopg2")

pytestmark = pytest.mark.django_db


# ── registry loading and series selection (no database needed) ───────────────


def test_the_registry_loads():
    props, inds = load_registry("kmc")
    assert props["entity"]["name"] == "baby"
    assert inds["cube"] == "kmc_case"


def test_an_unknown_registry_says_so_rather_than_raising_a_bare_oserror():
    with pytest.raises(SemanticRuntimeError, match="no semantic registry"):
        load_registry("does-not-exist")


def test_selecting_a_series_keeps_the_parts_its_indicators_are_built_from():
    """Numerators, denominators and the input-availability gates carry no `meta`.
    Dropping them alongside the other series would compile an indicator whose own
    pieces no longer exist."""
    _, inds = load_registry("kmc")
    kmc = filter_to_series(inds, "KMC")
    names = {m["name"] for m in kmc["measures"]}

    ids = {m["meta"]["indicator"] for m in kmc["measures"] if m.get("meta")}
    assert len(ids) == 34
    # the pieces survive
    assert "pct_slow_growth_numerator" in names and "pct_slow_growth_denominator" in names
    assert "anyrec_weights" in names


def test_the_one_family_carries_every_measure_the_registry_declares():
    """KMC is one set now (#2004): asking for its family returns all of it, and the
    family name is case-insensitive the way a query-string param arrives."""
    _, inds = load_registry("kmc")
    assert {m["name"] for m in filter_to_series(inds, "kmc")["measures"]} == {m["name"] for m in inds["measures"]}


def test_an_unknown_series_is_refused():
    _, inds = load_registry("kmc")
    with pytest.raises(SemanticRuntimeError, match="unknown indicator series"):
        filter_to_series(inds, "Z")


def test_evaluate_refuses_a_call_it_cannot_build_layer1_for():
    with pytest.raises(SemanticRuntimeError, match="pipeline_schema"):
        evaluate(None, [1], visit_sql=None, registry_name="kmc")


# ── execution against Postgres ───────────────────────────────────────────────


@pytest.fixture
def fixture_visits(db):
    """Two babies over the same shape the parity fixture uses.

    Column names and types are copied from test_parity's DDL rather than invented:
    the compiled SQL selects them by name, so a guessed schema fails on the first
    missing column and tells you nothing about the runtime under test.
    """
    from django.db import connection

    with connection.cursor() as cur:
        cur.execute("DROP TABLE IF EXISTS rt_fixture_visits")
        cur.execute("""
            CREATE TABLE rt_fixture_visits (
                baby_case_id text, visit_date timestamp, weight_g double precision,
                child_alive_no boolean, danger_sign_yes boolean, referred_yes boolean,
                self_referral_yes boolean, ebf_recorded boolean, form_name text,
                days_discharge_to_reg double precision, birth_weight_g double precision,
                enrollment_weight_g double precision, gestational_age_wks double precision,
                kmc_hours_mean double precision,
                reg_date timestamp, hospital_discharge_date timestamp,
                opportunity_id int, username text
            )
            """)
        rows = [
            # b1: registered + started, weighed across the growth window, survives.
            ("b1", 0, 1500.0, "Registration"),
            ("b1", 10, 1650.0, "Follow-up"),
            ("b1", 28, 1900.0, "Follow-up"),
            ("b1", 44, 2100.0, "Follow-up"),
            # b2: a second worker's baby, so the flw scope has more than one row.
            ("b2", 0, 1400.0, "Registration"),
            ("b2", 30, 1750.0, "Follow-up"),
        ]
        for baby, off, w, form in rows:
            cur.execute(
                "INSERT INTO rt_fixture_visits VALUES (%s, DATE '2026-01-01' + %s, %s,"
                " false, false, false, false, true, %s, 1.0, 1500.0, 1500.0, 34.0, 4.0,"
                " DATE '2026-01-01', DATE '2026-01-01' - 2, 10042, %s)",
                (baby, off, w, form, "asha" if baby == "b1" else "ravi"),
            )
        from connect_labs.semantic.tests.parity_fixture import add_case_state_columns

        add_case_state_columns(cur, "rt_fixture_visits")
    yield "SELECT * FROM rt_fixture_visits"
    with connection.cursor() as cur:
        cur.execute("DROP TABLE IF EXISTS rt_fixture_visits")


def test_the_registry_actually_runs_and_returns_rows(fixture_visits):
    """The whole point. Not "it compiles" — it executes, through the same cursor the
    analysis SQL backend uses, and hands back rows."""
    rows = evaluate(
        None,
        [10042],
        visit_sql=fixture_visits,
        registry_name="kmc",
        series="KMC",
        scope="programme",
        as_of="'2026-04-01'",
    )
    assert len(rows) == 1
    row = rows[0]
    assert row["n_cases"] == 2
    # a value AND its denominator, which is the registry's structural rule
    assert "started_cases" in row and "started_cases_denominator" in row


def test_several_scopes_come_back_from_ONE_pass(fixture_visits):
    """compile_rollup_sql exists because per-scope calls re-run the entire Layer 1
    extraction each time — 28.2s + 31.2s + 27.3s for three scopes on opp 10042."""
    rows = evaluate(
        None,
        [10042],
        visit_sql=fixture_visits,
        registry_name="kmc",
        series="KMC",
        scopes=["programme", "opportunity", "flw"],
        as_of="'2026-04-01'",
    )
    assert {r["scope"] for r in rows} == {"programme", "opportunity", "flw"}


def test_a_failing_query_raises_a_readable_error_not_a_raw_driver_traceback(db):
    """The compiled statement is hundreds of lines and the useful part is which
    relation or column was missing, so the SQL goes to debug and the message stays
    readable.

    Wrapped in atomic(): a failed statement aborts the surrounding transaction, and
    without a savepoint to roll back to that leaks into teardown as
    InFailedSqlTransaction — an error about the NEXT thing, which is exactly the
    kind of misdirection this test exists to prevent.
    """
    from django.db import transaction

    with pytest.raises(SemanticRuntimeError, match="semantic query failed"):
        with transaction.atomic():
            evaluate(None, [10042], visit_sql="SELECT * FROM no_such_relation", registry_name="kmc", series="KMC")


def test_selecting_a_series_does_not_drag_in_the_other_series_parts():
    """An indicator is three measures and only the VALUE carries `meta`, so "keep
    everything without meta" is the obvious rule and the wrong one -- it retains every
    other series' numerators and denominators, which compile into the result as
    columns nobody asked for.

    KMC has one family now, so this is pinned on a two-family registry.
    """

    def ind(name):
        return [
            {"name": name, "type": "number", "sql": "{" + name + "_numerator}", "meta": {"indicator": name.upper()}},
            {"name": f"{name}_numerator", "type": "count"},
            {"name": f"{name}_denominator", "type": "count"},
        ]

    two = {"series": ["A", "B"], "measures": ind("a01") + ind("b01")}
    a_names = {m["name"] for m in filter_to_series(two, "A")["measures"]}
    assert a_names == {"a01", "a01_numerator", "a01_denominator"}, "B's parts leaked into A"
    b_names = {m["name"] for m in filter_to_series(two, "B")["measures"]}
    assert b_names == {"b01", "b01_numerator", "b01_denominator"}, "A's parts leaked into B"


def test_an_indicator_keeps_its_denominator_even_when_its_value_never_references_it():
    """A count indicator's sql is just {x_numerator}. Following references alone
    drops the denominator — and the registry's no-bare-numbers rule is precisely
    that a value is never reportable without one."""
    _, inds = load_registry("kmc")
    names = {m["name"] for m in filter_to_series(inds, "KMC")["measures"]}
    for ind in ("total_cases", "registered_cases", "started_cases", "cumulative_svns_reached"):
        assert f"{ind}_denominator" in names, f"{ind} lost its denominator"


def test_the_measure_catalog_carries_what_a_renderer_needs_to_band_a_value():
    """Bands, direction and unit travel WITH the rows, from the same YAML that
    produced the numbers — otherwise a renderer keeps its own copy and the threshold
    drifts from the measure it grades, which is the duplication this layer exists to
    end."""
    from connect_labs.semantic.runtime import measure_catalog

    _, inds = load_registry("kmc")
    cat = {c["indicator"]: c for c in measure_catalog(filter_to_series(inds, "KMC"))}
    assert len(cat) == 34

    banded = [c for c in cat.values() if c["bands"]]
    unbanded = {c["indicator"] for c in cat.values() if not c["bands"]}
    # the counts, the case-mix medians and the care indicators have no threshold yet;
    # nor do the rows Neal's workbook (2026-10-03) leaves TBD -- visits per case (C24),
    # the rounding rate (C31, blocked on the scale-precision setting), credible
    # enrolment weight (C29) and expected dip (C30). Unbanded beats a guessed band.
    assert unbanded == {
        "total_cases",
        "registered_cases",
        "started_cases",
        "cumulative_svns_reached",
        "median_gestational_age",
        "median_birthweight",
        "danger_sign_incidence",
        "pct_danger_signs_referred",
        "self_referrals_per_100",
        "mean_kmc_hours",
        "visits_per_case",
        "weight_rounding_rate",
        "pct_enrollment_weight_credible",
        "pct_expected_dip",
        # case-state counts: a number to plan coaching from, never a grade
        "count_case_state_danger_unreferred",
        "count_case_state_weight_check",
        "count_case_state_faltering",
        "count_case_state_thriving",
    }
    for c in banded:
        assert c["direction"] in {"higher", "lower", "mid2"}, c["indicator"]


def test_mortality_is_two_sided_because_implausibly_low_means_under_recording():
    """The spec is explicit that under ~2% mortality means deaths are not being
    recorded, not that babies are surviving. A one-sided lower-is-better band would
    paint exactly that failure green."""
    from connect_labs.semantic.runtime import measure_catalog

    _, inds = load_registry("kmc")
    mort = [c for c in measure_catalog(inds) if c["indicator"] == "mortality"][0]
    assert mort["direction"] == "mid2"
    assert mort["bands"][0][0] == 4 and mort["bands"][1][0] == 2


def test_percent_bands_are_on_the_percent_scale_the_measures_return():
    """The % measures return 100.0 * num/den. The workbook stored its thresholds as
    FRACTIONS, so a threshold copied across without rescaling would be wrong by 100x
    and would band everything green."""
    from connect_labs.semantic.runtime import measure_catalog

    _, inds = load_registry("kmc")
    for c in measure_catalog(inds):
        if c["unit"] == "%" and c["bands"] and c["direction"] != "mid2":
            assert max(c["bands"]) > 1, f"{c['indicator']} bands look like fractions"


def test_evaluate_refuses_the_raw_schema_dict_by_name():
    """The bug that made the endpoint's first live call a 500.

    build_visit_sql delegates to the pipeline engine's query builder, which wants an
    AnalysisPipelineConfig. Handed the stored schema DICT instead, it failed five
    frames down as `'dict' object has no attribute 'terminal_stage'` — naming neither
    the offending argument nor the caller — and reached the caller as a bare
    "An internal error occurred".
    """
    with pytest.raises(SemanticRuntimeError, match="AnalysisPipelineConfig"):
        evaluate({"fields": [], "terminal_stage": "entity"}, [10042], registry_name="kmc", series="KMC")


def test_the_case_scope_returns_one_row_per_baby_and_a_worker_filter_narrows_it(fixture_visits):
    """The fixture has two babies under two workers. Unfiltered, the case scope
    yields both; filtered to one worker, only theirs -- and a rate at case scope is
    the baby's own contribution (a 0/100 with a 0/1 denominator)."""
    rows = evaluate(
        None,
        [10042],
        visit_sql=fixture_visits,
        registry_name="kmc",
        series="KMC",
        scopes=["case"],
        as_of="'2026-04-01'",
    )
    assert len(rows) == 2
    assert {r["username"] for r in rows} == {"asha", "ravi"}
    assert all(r["case_id"] for r in rows)
    for r in rows:
        assert r["started_cases_denominator"] == 1
        assert r["started_cases"] in (0.0, 1.0)
    one = evaluate(
        None,
        [10042],
        visit_sql=fixture_visits,
        registry_name="kmc",
        series="KMC",
        scopes=["case"],
        as_of="'2026-04-01'",
        visit_filter={"username": "asha", "opportunity_id": 10042},
    )
    assert [r["username"] for r in one] == ["asha"]


_CASE_FIELDS = {
    "reg_date": "reg_date",
    "first_visit_date": "first_visit",
    "last_visit_date": "last_visit",
    "total_visits": "num_visits",
    "birth_weight_g": "birth_weight_g",
    "last_weight_g": "last_weight_g",
    "not_a_column": "no_such_column",
}


def test_one_extraction_gives_the_scores_and_the_case_list(fixture_visits):
    """The indicators are exactly `evaluate`'s, and the case list comes from the SAME
    props rows: identity, the declared fields under the reader's names, and any field
    the registry cannot serve reported rather than refused."""
    from connect_labs.semantic.runtime import evaluate_with_cases

    kwargs = dict(visit_sql=fixture_visits, registry_name="kmc", series="KMC", as_of="'2026-04-01'")
    plain = evaluate(None, [10042], scopes=["programme", "flw"], **kwargs)
    rows, cases, dropped = evaluate_with_cases(
        None, [10042], scopes=["programme", "flw"], case_fields=_CASE_FIELDS, **kwargs
    )
    assert rows == plain
    assert dropped == ["not_a_column"]
    by_id = {c["entity_id"]: c for c in cases}
    assert set(by_id) == {"b1", "b2"}
    assert by_id["b1"]["username"] == "asha" and by_id["b2"]["username"] == "ravi"
    assert by_id["b1"]["opportunity_id"] == 10042
    assert by_id["b1"]["total_visits"] == 4
    assert by_id["b1"]["first_visit_date"] == "2026-01-01" and by_id["b1"]["last_visit_date"] == "2026-02-14"
    assert by_id["b1"]["last_weight_g"] == 2100


def test_the_case_list_is_as_of_the_run_not_as_of_today(fixture_visits):
    """A past week's list shows each case as it stood that week: later visits do not
    exist yet, so they neither count nor move the last-visit date or latest weight."""
    from connect_labs.semantic.runtime import evaluate_with_cases

    _rows, cases, _ = evaluate_with_cases(
        None,
        [10042],
        visit_sql=fixture_visits,
        registry_name="kmc",
        series="KMC",
        scopes=["programme"],
        case_fields=_CASE_FIELDS,
        as_of="DATE '2026-01-15'",
    )
    b1 = next(c for c in cases if c["entity_id"] == "b1")
    assert b1["total_visits"] == 2
    assert b1["last_visit_date"] == "2026-01-11"
    assert b1["last_weight_g"] == 1650


def test_the_case_list_can_be_limited_to_some_opportunities(fixture_visits):
    from connect_labs.semantic.runtime import evaluate_with_cases

    kwargs = dict(
        visit_sql=fixture_visits, registry_name="kmc", series="KMC", scopes=["programme"], case_fields=_CASE_FIELDS
    )
    rows, none, _ = evaluate_with_cases(None, [10042], case_opportunity_ids=[], **kwargs)
    assert rows and none == []
    _rows, other, _ = evaluate_with_cases(None, [10042], case_opportunity_ids=[999], **kwargs)
    assert other == []
    _rows, own, _ = evaluate_with_cases(None, [10042], case_opportunity_ids=[10042], **kwargs)
    assert len(own) == 2


def test_grading_off_a_materialised_extraction_changes_no_figure(fixture_visits):
    """A history rebuild extracts Layer 1 once and grades every date off the table.
    The date cuts the visit set inside the compiled chain, so each date's figures
    must be exactly those of a fresh extraction."""
    from connect_labs.semantic.runtime import drop_materialized, materialize_visits, materialized_exists

    table = materialize_visits(None, [10042], registry_name="kmc", visit_sql=fixture_visits)
    try:
        assert materialized_exists(table)
        for as_of in ("DATE '2026-01-15'", "'2026-04-01'"):
            kwargs = dict(registry_name="kmc", series="KMC", scopes=["programme", "flw"], as_of=as_of)
            fresh = evaluate(None, [10042], visit_sql=fixture_visits, **kwargs)
            reused = evaluate(None, [10042], visit_sql=f"SELECT * FROM {table}", **kwargs)
            assert reused == fresh
    finally:
        drop_materialized(table)
    assert not materialized_exists(table)


def test_the_worker_scope_pools_one_person_across_opportunities(fixture_visits):
    """A person on two opportunities: their median is the median of ALL their cases,
    not a blend of each opportunity's median. b1 (1000 g) is asha's on 10042; b2
    (1100 g) and b3 (2000 g) are hers on 20042. Per opportunity the medians are 1000
    and 1550; weighting those by cases gives 1366.7, the pooled median is 1100."""
    from django.db import connection

    with connection.cursor() as cur:
        cur.execute(
            "INSERT INTO rt_fixture_visits SELECT 'b3', visit_date, weight_g, child_alive_no, danger_sign_yes,"
            " referred_yes, self_referral_yes, ebf_recorded, form_name, days_discharge_to_reg, birth_weight_g,"
            " enrollment_weight_g, gestational_age_wks, kmc_hours_mean, reg_date, hospital_discharge_date,"
            " opportunity_id, username FROM rt_fixture_visits WHERE baby_case_id = 'b2'"
        )
        cur.execute(
            "UPDATE rt_fixture_visits SET opportunity_id = 20042, username = 'asha' WHERE baby_case_id <> 'b1'"
        )
        for baby, bw in (("b1", 1000.0), ("b2", 1100.0), ("b3", 2000.0)):
            cur.execute("UPDATE rt_fixture_visits SET birth_weight_g = %s WHERE baby_case_id = %s", (bw, baby))
    rows = evaluate(
        None,
        [10042, 20042],
        visit_sql=fixture_visits,
        registry_name="kmc",
        series="KMC",
        scopes=["flw", "worker"],
        as_of="'2026-04-01'",
    )
    flw = {r["opportunity_id"]: r for r in rows if r["scope"] == "flw"}
    worker = [r for r in rows if r["scope"] == "worker"]
    assert {o: float(r["median_birthweight"]) for o, r in flw.items()} == {10042: 1000.0, 20042: 1550.0}
    assert len(worker) == 1 and worker[0]["username"] == "asha"
    assert worker[0]["n_cases"] == 3
    assert float(worker[0]["median_birthweight"]) == 1100.0
