"""The engine on real Postgres: scoping, generations, the session lock, errors.

Fixture data is invented (no real visits, no names): this repo is public.
"""

import json
import re
from datetime import date, timedelta
from pathlib import Path

import pytest
from canopy_sdk.testing.built_once import built_once
from django.db import connection
from django.utils import timezone

from connect_labs.labs.analysis.backends.sql.models import RawVisitCache
from connect_labs.labs.analysis.config import USER_VISITS_RAW_SLOT
from connect_labs.labsdata import engine
from connect_labs.labsdata.engine import QueryError, run_query
from connect_labs.labsdata.scope import Opportunity

pytestmark = pytest.mark.django_db

HELD = Opportunity(id=901, name="Opp A", llo="LLO One")
ALSO_HELD = Opportunity(id=902, name="Opp B", llo="LLO Two")
NOT_HELD = 903


def _visit(opp, n, place, *, visit_count=10, pipeline_id=USER_VISITS_RAW_SLOT, status="approved"):
    return RawVisitCache(
        opportunity_id=opp,
        pipeline_id=pipeline_id,
        visit_count=visit_count,
        expires_at=timezone.now() + timedelta(hours=1),
        visit_id=f"{opp}-{visit_count}-{n}",
        username=f"flw{n % 3}",
        entity_id=f"case-{opp}-{n % 4}",
        visit_date=date(2026, 9, 1) + timedelta(days=n),
        status=status,
        form_json={"form": {"birth": {"place": place}, "weight": str(1500 + n)}},
    )


@built_once
def cache():
    rows = [_visit(901, i, "hospital" if i % 3 else "home") for i in range(9)]
    rows += [_visit(902, i, "home") for i in range(4)]
    rows += [_visit(NOT_HELD, i, "hospital") for i in range(7)]
    # A stale generation, an unfinalized writer, and another pipeline's slot for 901:
    # none of them may be served.
    rows += [_visit(901, i, "stale", visit_count=5) for i in range(20)]
    rows += [_visit(901, i, "pending", visit_count=-77) for i in range(20)]
    rows += [_visit(901, i, "other-slot", pipeline_id=4242) for i in range(20)]
    RawVisitCache.objects.bulk_create(rows)


def _scalar(opps, sql):
    return run_query(opps, sql).rows[0][0]


def test_reads_only_the_requested_opportunities(cache):
    assert _scalar([HELD], "SELECT COUNT(*) FROM visits") == 9
    assert _scalar([HELD, ALSO_HELD], "SELECT COUNT(*) FROM visits") == 13
    assert _scalar([HELD], f"SELECT COUNT(*) FROM visits WHERE opportunity_id = {NOT_HELD}") == 0


def test_one_finalized_generation_and_one_slot(cache):
    places = {r[0] for r in run_query([HELD], "SELECT DISTINCT form_json #>> '{form,birth,place}' FROM visits").rows}
    assert places == {"hospital", "home"}


def test_hospital_vs_home_by_llo(cache):
    result = run_query(
        [HELD, ALSO_HELD],
        """SELECT llo, form_json #>> '{form,birth,place}' AS place, COUNT(DISTINCT entity_id) AS cases
           FROM visits GROUP BY 1, 2 ORDER BY 1, 2""",
    )
    assert result.columns == ["llo", "place", "cases"]
    # 901: home on visits 0,3,6 (cases 0,3,2); hospital on the other six (cases 0-3).
    assert result.rows == [["LLO One", "home", 3], ["LLO One", "hospital", 4], ["LLO Two", "home", 4]]


def test_percent_literals_survive_the_driver(cache):
    assert _scalar([HELD], "SELECT COUNT(*) FROM visits WHERE username LIKE '%lw1%'") == 3


def test_user_with_clause_and_order_by_survive_wrapping(cache):
    result = run_query(
        [HELD],
        "WITH w AS (SELECT (form_json #>> '{form,weight}')::int AS g FROM visits) "
        "SELECT g FROM w ORDER BY g DESC LIMIT 2",
    )
    assert result.rows == [[1508], [1507]]


def test_truncation_reported(cache):
    result = run_query([HELD], "SELECT visit_id FROM visits", max_rows=5)
    assert result.row_count == 5 and result.truncated


def test_validator_refusal_is_a_query_error(cache):
    with pytest.raises(QueryError) as e:
        run_query([HELD], "SELECT * FROM labs_raw_visit_cache")
    assert e.value.code == "table_not_allowed"


def test_session_lock_is_undone_after_the_query(cache):
    settings = ("search_path", "transaction_read_only", "statement_timeout")

    def read():
        with connection.cursor() as c:
            out = {}
            for name in settings:
                c.execute(f"SHOW {name}")
                out[name] = c.fetchone()[0]
            return out

    before = read()
    assert before["transaction_read_only"] == "off"
    run_query([HELD], "SELECT COUNT(*) FROM visits")
    # Compared to what was there, not to a spelling of 20s: SHOW prints "20s".
    assert read() == before


def test_a_table_the_validator_missed_still_does_not_resolve(cache, monkeypatch):
    # Defence in depth: switch the relation allow-list OFF and name the real cache
    # table. The empty search_path means it does not resolve, so the query fails
    # instead of reading every opportunity's visits.
    from connect_labs.labsdata.validator import ExplorerValidator

    monkeypatch.setattr(ExplorerValidator, "_validate_table_access", lambda self, statement, sql: None)
    with pytest.raises(QueryError) as e:
        run_query([HELD], "SELECT COUNT(*) FROM labs_raw_visit_cache")
    assert e.value.code == "invalid_sql"
    assert "does not exist" in e.value.message


def _without_the_validator(monkeypatch):
    """Switch the relation allow-list off, as if the validator had a bug."""
    from connect_labs.labsdata.validator import ExplorerValidator

    monkeypatch.setattr(ExplorerValidator, "_validate_table_access", lambda self, statement, sql: None)


def test_a_qualified_cache_read_past_the_validator_sees_only_granted_opportunities(cache, monkeypatch):
    # The database is the second boundary: even naming the shared cache table
    # directly, the reader role sees the rows of the opportunities it was granted
    # (901's served slot) and not the other opportunity's 7 or the other slots.
    _without_the_validator(monkeypatch)
    sql = "SELECT opportunity_id, pipeline_id, COUNT(*) FROM public.labs_raw_visit_cache GROUP BY 1, 2 ORDER BY 1, 2"
    rows = run_query([HELD], sql).rows
    assert rows == [[901, USER_VISITS_RAW_SLOT, 49]]  # 9 served + 20 stale + 20 pending, all 901 slot -1


def test_any_other_table_past_the_validator_is_permission_denied(cache, monkeypatch):
    _without_the_validator(monkeypatch)
    with pytest.raises(QueryError) as e:
        run_query([HELD], "SELECT COUNT(*) FROM public.django_migrations")
    assert e.value.code == "invalid_sql"
    assert "permission denied" in e.value.message


def test_grants_and_role_never_outlive_the_query(cache):
    def state():
        with connection.cursor() as c:
            c.execute("SELECT current_user, (SELECT COUNT(*) FROM public.labsdata_scope_grant)")
            return c.fetchone()

    before = state()
    assert before[1] == 0
    run_query([HELD, ALSO_HELD], "SELECT COUNT(*) FROM visits")
    assert state() == before


def test_without_the_reader_role_nothing_runs(cache, monkeypatch):
    # Fail closed: a missing role is a refusal, never a fallback to the app's own role.
    monkeypatch.setattr(engine, "READER_ROLE", "labs_data_reader_missing")
    with pytest.raises(QueryError) as e:
        run_query([HELD], "SELECT COUNT(*) FROM visits")
    assert e.value.code == "query_failed"


SLOW = "SELECT COUNT(*) FROM visits, generate_series(1, 50000000)"


def test_timeout(cache):
    # The space's limit, as service passes it (spaces.OpenSpace.statement_timeout_ms).
    with pytest.raises(QueryError) as e:
        run_query([HELD], SLOW, statement_timeout_ms=50)
    assert e.value.code == "timeout"
    assert "ran past 0.05s" in e.value.message


def test_the_timeout_message_names_the_limit_that_applied():
    class Cancelled(Exception):
        pgcode = "57014"  # query_canceled: what statement_timeout raises

    cancelled = Cancelled()
    assert "ran past 20s" in engine._classify(cancelled).message
    assert "ran past 60s" in engine._classify(cancelled, 60_000).message
    # Never a limit past the cap, whatever the caller passed.
    assert "ran past 120s" in engine._classify(cancelled, 10**7).message


def _show_timeout(monkeypatch):
    """Make the engine's read report the session's statement_timeout from inside the
    locked session (after _lock / the reader login's SET LOCALs), instead of the query."""

    def read(cursor, final_sql, params):
        cursor.execute("SHOW statement_timeout")
        return ["statement_timeout"], ["text"], [[cursor.fetchone()[0]]]

    monkeypatch.setattr(engine, "_read", read)


@pytest.mark.parametrize(
    "stored,shown",
    [(None, "20s"), (60_000, "1min"), (90_000, "90s"), (10**7, "2min")],
)
def test_the_applied_timeout_is_the_spaces_the_default_or_the_cap(cache, monkeypatch, stored, shown):
    _show_timeout(monkeypatch)
    assert _scalar_with(monkeypatch, stored) == shown


def _scalar_with(monkeypatch, statement_timeout_ms):
    return run_query([HELD], "SELECT 1 FROM visits", statement_timeout_ms=statement_timeout_ms).rows[0][0]


def test_a_space_limit_lets_a_query_run_past_the_default(cache, monkeypatch):
    """The SET ROLE path. Scaled down so CI stays fast: a default of 100 ms and a statement
    that takes ~400 ms -- refused under the default, finished under a space's 5 s."""
    monkeypatch.setattr(engine, "STATEMENT_TIMEOUT_MS", 100)
    original = engine._read

    def slow_read(cursor, final_sql, params):
        cursor.execute("SELECT pg_sleep(0.4)")
        return original(cursor, final_sql, params)

    monkeypatch.setattr(engine, "_read", slow_read)
    with pytest.raises(QueryError) as e:
        run_query([HELD], "SELECT COUNT(*) FROM visits")
    assert e.value.code == "timeout" and "ran past 0.1s" in e.value.message
    assert run_query([HELD], "SELECT COUNT(*) FROM visits", statement_timeout_ms=5_000).rows == [[9]]


def test_trig_functions_run(cache):
    row = run_query([HELD], "SELECT sin(1), cos(1), asin(0.5), atan2(1, 1), radians(180), pi() FROM visits LIMIT 1")
    import math

    expected = [math.sin(1), math.cos(1), math.asin(0.5), math.atan2(1, 1), math.radians(180), math.pi]
    assert row.rows[0] == pytest.approx(expected)


def test_bad_sql_is_reported_not_raised_raw(cache):
    with pytest.raises(QueryError) as e:
        run_query([HELD], "SELECT no_such_column FROM visits")
    assert e.value.code == "invalid_sql"


def test_no_opportunities_refused():
    with pytest.raises(QueryError):
        run_query([], "SELECT 1 FROM visits")


def test_each_column_says_what_it_holds(cache):
    result = run_query(
        [HELD],
        "SELECT visit_id, COUNT(*) AS n, AVG((form_json #>> '{form,weight}')::numeric) AS mean_weight, "
        "MIN(visit_date) AS first_visit, NOW() AS read_at, BOOL_OR(status = 'approved') AS any_approved, "
        "MIN(form_json::text)::jsonb AS a_form, ARRAY_AGG(username) AS workers "
        "FROM visits GROUP BY visit_id LIMIT 1",
    )
    assert dict(zip(result.columns, result.column_types)) == {
        "visit_id": "text",
        "n": "integer",
        "mean_weight": "numeric",
        "first_visit": "date",
        "read_at": "timestamp",
        "any_approved": "bool",
        "a_form": "json",
        "workers": "json",
    }
    assert set(result.column_types) <= set(engine.COLUMN_TYPES)
    assert result.as_dict()["column_types"] == result.column_types


def test_the_row_cap_says_where_it_came_from(cache):
    # Left out: the default cap -- a result cut by it is cut off.
    assert run_query([HELD], "SELECT visit_id FROM visits").row_cap == {
        "limit": engine.DEFAULT_MAX_ROWS,
        "source": "default",
    }
    # The caller's own limit: it got the rows it asked for.
    asked = run_query([HELD], "SELECT visit_id FROM visits", max_rows=5)
    assert asked.truncated and asked.row_cap == {"limit": 5, "source": "requested"}
    # More than labs allows: held to the hard cap.
    held = run_query([HELD], "SELECT visit_id FROM visits", max_rows=engine.HARD_MAX_ROWS + 1)
    assert held.row_cap == {"limit": engine.HARD_MAX_ROWS, "source": "hard"}


def _plan_nodes(node):
    yield node
    for child in node.get("Plans", []):
        yield from _plan_nodes(child)


def test_the_generation_is_computed_once_for_an_opportunity_the_planner_has_not_seen():
    """An opportunity cached since the last ANALYZE is not in the planner's statistics, so it
    expects one row and nests the "which generation" aggregate per visit. On 9,822 visits that
    made COUNT(*) run past the statement timeout (2026-12-02). It must run once, not per row."""
    RawVisitCache.objects.bulk_create(
        [_visit(opp, i, "home", visit_count=100) for opp in range(1000, 1020) for i in range(100)]
    )
    with connection.cursor() as cursor:
        cursor.execute("ANALYZE labs_raw_visit_cache")
    RawVisitCache.objects.bulk_create([_visit(HELD.id, i, "home", visit_count=300) for i in range(300)])

    cte, params = engine.visits_cte([HELD])
    with connection.cursor() as cursor:
        cursor.execute(f"EXPLAIN (ANALYZE, FORMAT JSON) WITH {cte} SELECT COUNT(*) FROM visits", params)
        plan = cursor.fetchone()[0]
    plan = json.loads(plan) if isinstance(plan, str) else plan
    reads = [n for n in _plan_nodes(plan[0]["Plan"]) if n.get("Relation Name") == "labs_raw_visit_cache"]
    assert len(reads) == 2, reads  # the generation, and the visits
    assert [n["Actual Loops"] for n in reads] == [1, 1]


def test_explain_plans_the_statement_run_query_runs(cache):
    """``explain_query`` and ``run_query`` share ``compose_query``: the plan is of the real
    statement, as the reader role (its row-level policy calls labsdata_granted())."""
    plan = engine.explain_query([HELD], "SELECT COUNT(*) FROM visits")
    nodes = list(_plan_nodes(plan[0]["Plan"]))
    assert "labs_raw_visit_cache" in {n.get("Relation Name") for n in nodes}
    assert "labsdata_granted" in {n.get("Function Name") for n in nodes}
    composed = engine.compose_query([HELD], "SELECT COUNT(*) FROM visits", max_rows=5)
    assert composed.grants == [(HELD.id, USER_VISITS_RAW_SLOT)]
    assert composed.cap == 5 and "LIMIT 6" in composed.user_sql


def test_explain_refuses_what_run_query_refuses(cache):
    with pytest.raises(QueryError):
        engine.explain_query([HELD], "SELECT * FROM labs_raw_visit_cache")


def test_a_value_that_cannot_be_returned_is_the_querys_error(cache):
    # A mistyped year is a date to Postgres and not to Python: the driver refuses it while reading the rows.
    with pytest.raises(QueryError) as e:
        run_query([HELD], "SELECT '20223-01-05'::date AS d FROM visits")
    assert e.value.code == "invalid_sql" and "20223" in e.value.message and "to_char" in e.value.message


def test_every_number_in_a_result_can_be_written_as_json(cache):
    # A form that holds "NaN" casts to a number that JSON has no word for, and the page could not read the answer.
    sql = "SELECT 'NaN'::numeric, '-Infinity'::float8, ARRAY[1.5, 'NaN'::numeric], ARRAY['2026-09-01'::date], 1.5"
    [row] = run_query([HELD], sql).rows
    assert row == ["NaN", "-Infinity", [1.5, "NaN"], ["2026-09-01"], 1.5]
    json.dumps(row, allow_nan=False)


def test_every_refusal_says_how_to_recover():
    """Each code the Data queries raise is in the guide, and the guide holds no other."""
    source = "".join(p.read_text() for p in Path(engine.__file__).parent.glob("*.py"))
    raised = set(re.findall(r'(?:QueryError\(\s*|error_type=)"(\w+)"', source))
    assert "timeout" in raised and set(engine.ERROR_GUIDE) == raised
    expired = QueryError("table_expired", "x").as_dict()
    assert expired["retryable"] is True and expired["recovery_action"] == "wait_for_table_build"
