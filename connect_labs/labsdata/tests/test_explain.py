"""data_explain: cost before running, through the same door, grants and limit as data_query.

Fixture data is invented (no real visits, no names): this repo is public.
"""

import hashlib
from datetime import date, timedelta
from unittest import mock

import pytest
from canopy_sdk.testing.built_once import built_once
from django.utils import timezone

from connect_labs.audit_trail.models import AuditEvent
from connect_labs.labs import canopy_panel
from connect_labs.labs.access import scopes
from connect_labs.labs.analysis.backends.sql.models import RawVisitCache
from connect_labs.labs.analysis.config import USER_VISITS_RAW_SLOT
from connect_labs.labsdata import engine, explain, scope, service, spaces
from connect_labs.labsdata.scope import Opportunity

pytestmark = pytest.mark.django_db

OPP = Opportunity(id=951, name="Opp E", llo="LLO E")
FORM_SQL = (
    "SELECT username, form_json #>> '{form,a}', form_json #>> '{form,b}', form_json #>> '{form,c}', "
    "form_json #>> '{form,d}', form_json #>> '{form,e}' FROM visits"
)


@built_once
def cache():
    RawVisitCache.objects.bulk_create(
        RawVisitCache(
            opportunity_id=OPP.id,
            pipeline_id=USER_VISITS_RAW_SLOT,
            visit_count=4,
            expires_at=timezone.now() + timedelta(hours=1),
            visit_id=f"e{n}",
            username="flw-secret",
            visit_date=date(2026, 9, 1),
            status="approved",
            form_json={"form": {"a": "1"}},
        )
        for n in range(4)
    )


def _caller():
    return scopes.Caller(access_token="t")


@pytest.fixture
def resolved():
    with mock.patch.object(scope, "resolve", return_value=[OPP]):
        yield


def _space():
    return spaces.generate(_caller(), [OPP.id])


def test_explain_plans_without_running_and_counts_the_visits_in_scope(cache, resolved):
    out = service.explain(_caller(), _space(), "SELECT username, COUNT(*) FROM visits GROUP BY 1")
    assert out["analyze"] is False
    assert out["relations"] == ["visits"]
    assert "labs_raw_visit_cache" in out["tables_read"]
    assert out["estimate"]["visits_in_scope"] == 4
    assert out["estimate"]["form_unpacks_per_visit"] == 0
    assert out["estimate"]["verdict"] == explain.FITS
    assert out["estimate"]["time_limit_seconds"] == 20
    assert "flw-secret" not in str(out), "planned, never executed: no row comes back"


def test_explain_refuses_what_data_query_refuses(cache, resolved):
    with pytest.raises(engine.QueryError) as e:
        service.explain(_caller(), _space(), "SELECT * FROM users_user")
    assert e.value.code == "table_not_allowed"


def test_the_verdict_follows_form_unpacks_and_says_how_to_rewrite(cache, resolved):
    with mock.patch.object(service, "_visits_in_scope", return_value=800_000):
        out = service.explain(_caller(), _space(), FORM_SQL)
    assert out["estimate"]["form_unpacks_per_visit"] == 5
    assert out["estimate"]["verdict"] == explain.OVER
    assert any("OFFSET 0" in h for h in out["hints"])
    once = (
        "WITH raw AS (SELECT username, form_json -> 'form' AS f FROM visits OFFSET 0) "
        "SELECT f #>> '{a}', f #>> '{b}', f #>> '{c}', f #>> '{d}', f #>> '{e}' FROM raw"
    )
    with mock.patch.object(service, "_visits_in_scope", return_value=800_000):
        rewritten = service.explain(_caller(), _space(), once)
    assert rewritten["estimate"]["form_unpacks_per_visit"] == 1
    assert rewritten["estimate"]["verdict"] == explain.FITS
    assert "hints" not in rewritten


def test_a_space_limit_is_the_limit_explained_against(cache, resolved):
    space = _space()
    longer = mock.PropertyMock(return_value=120_000)
    with (
        mock.patch.object(service, "_visits_in_scope", return_value=800_000),
        mock.patch.object(type(space), "statement_timeout_ms", longer),
    ):
        out = service.explain(_caller(), space, FORM_SQL)
    assert out["estimate"]["time_limit_seconds"] == 120
    assert out["estimate"]["verdict"] == explain.FITS


def test_an_uncleared_agent_gets_the_verdict_never_the_counts(cache, resolved):
    refused = canopy_panel.Clearance(False, "not cleared")
    with mock.patch.object(canopy_panel, "call_sensitive_data_clearance", return_value=refused):
        out = service.explain(_caller(), _space(), FORM_SQL, for_agent=True)
    assert out["estimate"]["verdict"] in {explain.FITS, explain.CLOSE, explain.OVER}
    assert "visits_in_scope" not in out["estimate"] and "seconds" not in out["estimate"]
    assert "estimated_rows" not in out["plan"] and "total_cost" not in out["plan"]
    assert out["withheld"]


def test_explain_is_audited_by_hash_never_the_sql(cache, resolved):
    sql = "SELECT COUNT(*) FROM visits WHERE username = 'someone-named'"
    service.explain(_caller(), _space(), sql)
    event = AuditEvent.objects.filter(resource_type=service.RESOURCE_TYPE).latest("id")
    assert event.metadata["explain"] is True
    assert event.metadata["sql_sha256"] == hashlib.sha256(sql.encode()).hexdigest()
    assert "someone-named" not in str(event.metadata)


def test_a_workflow_relation_is_explained_like_visits():
    """Any relation a selection composes (p_*, and later kept tables / sem_*) is named and read."""
    assert explain.relations_named("WITH x AS (SELECT * FROM p_reg) SELECT * FROM x JOIN visits USING (visit_id)") == [
        "p_reg",
        "visits",
    ]


def test_bad_plan_shapes_raise_the_verdict():
    plan = [
        {
            "Plan": {
                "Node Type": "Nested Loop",
                "Total Cost": 10,
                "Plan Rows": 1,
                "Plans": [
                    {"Node Type": "Seq Scan", "Relation Name": "x", "Parent Relationship": "Outer"},
                    {
                        "Node Type": "Seq Scan",
                        "Relation Name": "labs_raw_visit_cache",
                        "Parent Relationship": "Inner",
                        "Total Cost": 250_000,
                    },
                ],
            }
        }
    ]
    out = explain.explain(
        "SELECT COUNT(*) FROM visits", plan, visits_in_scope=10, statement_timeout_ms=20_000, opportunity_count=1
    )
    assert out["estimate"]["verdict"] == explain.CLOSE
    assert len(out["plan"]["warnings"]) == 2


def _loop(outer):
    return [
        {
            "Plan": {
                "Node Type": "Aggregate",
                "Total Cost": 103,
                "Plan Rows": 1,
                "Plans": [
                    {
                        "Node Type": "Nested Loop",
                        "Parent Relationship": "Outer",
                        "Plans": [
                            outer,
                            {
                                "Node Type": "Index Scan",
                                "Relation Name": "labs_raw_visit_cache",
                                "Parent Relationship": "Inner",
                            },
                        ],
                    }
                ],
            }
        }
    ]


def test_the_loop_visits_is_built_from_is_not_a_warning():
    """Prod's plan for SELECT COUNT(*) FROM visits (2026-12-10): the cache read once per
    opportunity, looped over the explorer_generations CTE. It must read as `fits`."""
    plan = _loop({"Node Type": "CTE Scan", "CTE Name": "explorer_generations", "Parent Relationship": "Outer"})
    assert explain.summarise_plan(plan)["cache_reads_inside_nested_loop"] == []
    out = explain.explain(
        "SELECT COUNT(*) FROM visits", plan, visits_in_scope=536, statement_timeout_ms=20_000, opportunity_count=1
    )
    assert out["estimate"]["verdict"] == explain.FITS
    assert "warnings" not in out["plan"] or not out["plan"]["warnings"]


def test_a_loop_over_the_analysts_own_rows_still_warns():
    plan = _loop({"Node Type": "CTE Scan", "CTE Name": "visits", "Parent Relationship": "Outer"})
    assert len(explain.summarise_plan(plan)["cache_reads_inside_nested_loop"]) == 1


def test_a_cheap_seq_scan_is_a_small_table_not_a_warning():
    plan = [{"Plan": {"Node Type": "Seq Scan", "Relation Name": "labs_raw_visit_cache", "Total Cost": 33}}]
    assert explain.summarise_plan(plan)["cache_seq_scans"] == []
