"""Every function the allowlist lets a query call must exist on Postgres in the form the validator writes it.

The validator puts ``pg_catalog.`` in front of each call, so a name that is only syntax (GROUPING) or that Postgres does
not have (REGEXP_EXTRACT) passes every check on the text and fails in front of the person who asked."""

import pytest
from django.db import connection

from connect_labs.labsdata.sql_validator import ALLOWED_ANALYTICS_FUNCTIONS, PARSER_ONLY_FUNCTIONS
from connect_labs.labsdata.validator import validator

#: One row with a column of each kind the calls below take.
VISITS = """WITH visits AS (
    SELECT 0.5::float8 AS x, 3 AS n, 'abc'::text AS t, '2026-01-31'::timestamp AS d, ARRAY[1, 2] AS nums,
           '[1, 2]'::jsonb AS arr, '{"a": 1}'::jsonb AS obj
) """

#: A call as a query writes it -> the functions called that way.
CALLS = {
    "{}(x)": "abs acos array_agg asin atan avg ceil ceiling cos count degrees exp floor json_agg jsonb_agg ln log max min "
    "pg_typeof radians round sign sin sqrt stddev stddev_pop stddev_samp sum tan to_json to_jsonb trunc var_pop var_samp "
    "variance",
    "{}(x, x)": "atan2 corr covar_pop covar_samp pow power",
    "{}(x, 1)": "coalesce greatest least nullif",
    "{}(x > 0)": "bool_and bool_or",
    "{}(n, 2)": "mod",
    "{}(x, 0, 10, 5)": "width_bucket",
    "{}()": "now pi",
    "{}(1, 2)": "generate_series",
    "{}(t)": "btrim char_length character_length grouping length lower ltrim md5 rtrim trim upper",
    "{}(t, 1)": "left right",
    "{}(t, 1, 2)": "substring",
    "{}(t, 'a')": "regexp_like regexp_split_to_array regexp_split_to_table str_position",
    "{}(t, 'a', 'b')": "regexp_replace replace translate",
    "{}(t, 'b', 1)": "split_part",
    "{}(t, 5, '0')": "lpad rpad",
    "{}(t, ',')": "string_agg",
    "{}(t, x)": "concat json_build_array json_build_object json_object_agg jsonb_build_array jsonb_build_object "
    "jsonb_object_agg",
    "{}('-', t, x)": "concat_ws",
    "{}('a' IN t)": "position",
    "{}(t, 'timestamp with time zone')": "pg_input_is_valid",
    "{}('12', '99')": "to_number",
    "{}('2026-01-31', 'YYYY-MM-DD')": "to_date to_timestamp",
    "{}(d, d)": "age",
    "{}(d, 'YYYY-MM')": "to_char",
    "{}('month', d)": "date_part date_trunc",
    "{}(nums)": "array_size cardinality unnest",
    "{}(nums, 1)": "array_length",
    "{}(nums, ',')": "array_to_string",
    "{}(arr)": "jsonb_array_elements jsonb_array_elements_text jsonb_array_length jsonb_typeof",
    "{}(CAST(arr AS JSON))": "json_array_elements json_array_elements_text json_array_length",
    "{}(obj, 'a')": "jsonb_extract_path jsonb_extract_path_text",
    "{}() OVER (ORDER BY x)": "cume_dist dense_rank percent_rank rank row_number",
    "{}(x) OVER (ORDER BY x)": "first_value lag last_value lead",
    "{}(x, 1) OVER (ORDER BY x)": "nth_value",
    "{}(2) OVER (ORDER BY x)": "ntile",
    "{}(0.5) WITHIN GROUP (ORDER BY x)": "percentile_cont percentile_disc",
}
CALL_OF = {fn: call.format(fn) for call, names in CALLS.items() for fn in names.split()}


def test_every_function_a_query_may_name_is_tried_here():
    """Add a function to the allowlist and it needs a call in CALLS, which the next test runs."""
    assert set(CALL_OF) == ALLOWED_ANALYTICS_FUNCTIONS - PARSER_ONLY_FUNCTIONS


@pytest.mark.django_db
@pytest.mark.parametrize("fn", sorted(CALL_OF))
def test_an_allowed_function_runs_on_postgres(fn):
    group = " GROUP BY GROUPING SETS ((t), ())" if fn == "grouping" else ""
    check = validator()
    sql = check.inject_limit(check.validate(f"SELECT {CALL_OF[fn]} FROM visits{group}")).sql(dialect="postgres")
    with connection.cursor() as cursor:
        cursor.execute("SET LOCAL search_path = ''")  # as the engine runs it
        cursor.execute(VISITS + sql)
        assert cursor.fetchall()
