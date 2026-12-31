"""The explorer's SQL rules: Scout's checks plus the relation allow-list, as ``compose_query`` applies them."""

import pytest

from connect_labs.labsdata.engine import NO_DATA, QueryError, compose_query
from connect_labs.labsdata.validator import HARD_MAX_ROWS

pytestmark = pytest.mark.django_db


def _ok(sql, max_rows=500):
    return compose_query([NO_DATA], sql, max_rows).user_sql


def _refused(sql):
    with pytest.raises(QueryError) as e:
        compose_query([NO_DATA], sql)
    return e.value


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM visits",
        "SELECT llo, COUNT(DISTINCT entity_id) FROM visits GROUP BY llo",
        "WITH b AS (SELECT form_json #>> '{form,place}' AS place FROM visits) "
        "SELECT place, COUNT(*) FROM b GROUP BY 1",
        "SELECT v.visit_id, item ->> 'w' FROM visits v "
        "CROSS JOIN LATERAL jsonb_array_elements(v.form_json -> 'r') AS item",
        "SELECT date_trunc('month', visit_date) m, COUNT(*) FROM visits WHERE username LIKE '%a%' GROUP BY 1",
        "SELECT a FROM (SELECT 1 AS a FROM visits) s UNION ALL SELECT 2",
        'SELECT * FROM "visits"',
        "SELECT llo, GROUPING(llo) AS total, COUNT(*) FROM visits GROUP BY GROUPING SETS ((llo), ())",
    ],
)
def test_allowed(sql):
    assert "LIMIT" in _ok(sql).upper()


@pytest.mark.parametrize(
    "sql,error_type",
    [
        ("SELECT * FROM labs_raw_visit_cache", "table_not_allowed"),
        ("SELECT * FROM public.labs_raw_visit_cache", "schema_not_allowed"),
        ("SELECT * FROM public.visits", "schema_not_allowed"),
        ("SELECT * FROM users_user", "table_not_allowed"),
        ("SELECT * FROM visits v JOIN auth_group g ON true", "table_not_allowed"),
        ("SELECT * FROM visits WHERE visit_id IN (SELECT token FROM labs_token)", "table_not_allowed"),
    ],
)
def test_refuses_any_other_relation(sql, error_type):
    assert _refused(sql).code == error_type


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM pg_class",
        "SELECT * FROM information_schema.tables",
        "SELECT pg_sleep(10) FROM visits",
        "SELECT pg_read_file('/etc/passwd')",
        "DELETE FROM visits",
        "INSERT INTO visits VALUES (1)",
        "SELECT 1 FROM visits; SELECT 2 FROM visits",
        "WITH d AS (DELETE FROM visits RETURNING *) SELECT * FROM d",
        "SELECT set_config('search_path', 'public', true)",
        "SELECT * INTO copy_of_visits FROM visits",
    ],
)
def test_refuses_scout_categories(sql):
    _refused(sql)


def test_a_cte_named_like_a_real_table_cannot_reach_it():
    # The CTE shadows the name, so the reference is to the CTE -- whose own body
    # must still pass the allow-list.
    _refused("WITH x AS (SELECT * FROM labs_raw_visit_cache) SELECT * FROM x")
    assert _ok("WITH labs_raw_visit_cache AS (SELECT * FROM visits) SELECT * FROM labs_raw_visit_cache")


def test_limit_injected_and_capped():
    # One row past the cap, so a result that is cut off is known to be.
    assert "LIMIT 26" in _ok("SELECT * FROM visits", max_rows=25)
    assert "LIMIT 26" in _ok("SELECT * FROM visits LIMIT 1000", max_rows=25)
    assert "LIMIT 10" in _ok("SELECT * FROM visits LIMIT 10", max_rows=25)
    assert f"LIMIT {HARD_MAX_ROWS + 1}" in _ok("SELECT * FROM visits", max_rows=10**9)


def test_a_catalog_refusal_points_at_labs_own_schema_tool():
    # Scout's message named its describe_table / list_tables tools, which labs does not have.
    message = str(_refused("SELECT relname FROM pg_class"))
    assert "data_describe" in message
    assert "describe_table" not in message and "list_tables" not in message


TRIG = ("sin", "cos", "tan", "asin", "acos", "atan", "atan2", "radians", "degrees", "pi", "exp")


@pytest.mark.parametrize("fn", TRIG)
def test_each_trig_function_is_allowed(fn):
    args = {"atan2": "1, 1", "pi": ""}.get(fn, "0.5")
    assert "LIMIT" in _ok(f"SELECT {fn}({args}) FROM visits").upper()


def test_haversine_validates():
    # The GPS-check distance the agent had to approximate with series expansions.
    sql = (
        "SELECT 2 * 6371 * asin(sqrt(power(sin(radians(2.0 - 1.0) / 2), 2) "
        "+ cos(radians(1.0)) * cos(radians(2.0)) * power(sin(radians(4.0 - 3.0) / 2), 2))) AS km "
        "FROM visits"
    )
    assert "LIMIT" in _ok(sql).upper()


@pytest.mark.parametrize("sql", ["SELECT cot(1) FROM visits", "SELECT sind(30) FROM visits"])
def test_a_function_outside_the_allowlist_is_still_refused(sql):
    assert _refused(sql).code == "function_not_allowed"


@pytest.mark.parametrize("name", ["sem_indicators", "p_children"])
def test_a_workflows_table_says_where_it_comes_from(name):
    refused = _refused(f"SELECT * FROM {name}")
    assert refused.code == "table_not_allowed"
    assert "choose one as the source" in str(refused)
    assert "workflow" not in str(_refused("SELECT * FROM users_user"))


def test_grouping_is_syntax_and_takes_no_schema():
    # Postgres has no function pg_catalog.grouping: the call exists only as syntax.
    out = _ok("SELECT llo, GROUPING(llo) AS total FROM visits GROUP BY GROUPING SETS ((llo), ())")
    assert "GROUPING(llo) AS total" in out and "pg_catalog.GROUPING" not in out
