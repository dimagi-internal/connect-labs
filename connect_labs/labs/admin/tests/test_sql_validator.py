import pytest

from connect_labs.labs.admin.sql_validator import build_safe_query, validate_where_clause

FILTERS = [
    "form_json->>'status' = 'complete'",
    "entity_id = 'abc123'",
    "form_json->'form'->>'name' LIKE '%test%'",
    "visit_date > '2026-01-01'::date AND status <> 'rejected'",
    "lower(username) = 'a'",
    "form_json ? 'meta'",
    "deliver_unit IS NOT NULL",
]

ESCAPES = [
    # closes the opportunity filter it is wrapped in
    "username = 'a') OR (1=1",
    # reads another table
    "username IN (SELECT username FROM users_user)",
    "username = 'a' OR (SELECT count(*) FROM mcp_mcpaccesstoken) > 0",
    # a function sqlglot does not know
    "username = 'a' AND current_setting('is_superuser') = 'on'",
    "username = 'a' AND pg_sleep(5) IS NULL",
    # a function outside the shared allowlist, however sqlglot reads it
    "username = 'a' AND pg_read_file('/etc/passwd') IS NULL",
    "username = 'a' AND set_config('role', 'x', true) IS NULL",
    # a type whose input function is not arithmetic
    "username = 'a' AND 'pg_class'::regclass IS NOT NULL",
    # a column outside the visit row
    "username = 'a' AND opportunity_id = 5",
    "username = 'a' AND labs_raw_visit_cache.opportunity_id = 5",
]


@pytest.mark.parametrize("clause", FILTERS)
def test_ordinary_filters_pass(clause):
    assert validate_where_clause(clause) == (True, "")
    query = build_safe_query(clause)
    # Over labs' `visits` relation: the opportunity is the relation's, never the clause's.
    assert query.startswith("SELECT visit_id, ") and " FROM visits WHERE (" in query


@pytest.mark.parametrize("clause", ESCAPES)
def test_clauses_that_reach_past_one_opportunitys_visits_are_refused(clause):
    ok, _ = validate_where_clause(clause)
    assert ok is False


# Accepted now that a keyword list no longer judges structure: a value that is a SQL word.
@pytest.mark.parametrize("clause", ["status = 'update'", "form_json #>> '{form,action}' = 'delete'"])
def test_a_value_that_is_a_sql_keyword_is_just_a_value(clause):
    assert validate_where_clause(clause) == (True, "")


@pytest.mark.django_db
def test_run_where_reads_one_opportunitys_current_visits_through_the_sandbox():
    from datetime import date, timedelta

    from django.utils import timezone

    from connect_labs.labs.admin.sql_validator import run_where
    from connect_labs.labs.analysis.backends.sql.models import RawVisitCache
    from connect_labs.labs.analysis.config import USER_VISITS_RAW_SLOT

    def visit(opp, n, slot=USER_VISITS_RAW_SLOT):
        return RawVisitCache(
            opportunity_id=opp,
            pipeline_id=slot,
            visit_count=2,
            expires_at=timezone.now() + timedelta(hours=1),
            visit_id=f"w{opp}-{slot}-{n}",
            username="flw",
            visit_date=date(2026, 9, 1),
            status="approved",
            form_json={"form": {"n": n}},
        )

    # Another opportunity, and another cache slot of the same one (a pipeline's), stay out.
    RawVisitCache.objects.bulk_create(
        [visit(961, n) for n in range(2)]
        + [visit(962, n) for n in range(2)]
        + [visit(961, n, slot=77) for n in range(2)]
    )
    rows = run_where(961, "username = 'flw'")
    assert sorted(r["visit_id"] for r in rows) == [f"w961-{USER_VISITS_RAW_SLOT}-0", f"w961-{USER_VISITS_RAW_SLOT}-1"]
    assert rows[0]["form_json"] == {"form": {"n": 1}}, "newest first, form decoded"
