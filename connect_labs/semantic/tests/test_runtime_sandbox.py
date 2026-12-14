"""The semantic runtime runs registry SQL in labs' one sandbox, as a Data query does.

A registry is editable data spliced into the statement. These pin what the DATABASE lets
that statement do, whatever the grammar thought of it: it runs as labs_data_reader, sees
only the cache rows of the opportunities and slots it was granted, is time-boxed, and is
rolled back. Fixture: test_worker_day_sum's (invented).
"""

from __future__ import annotations

from unittest import mock

import pytest
from django.db import connection

from connect_labs.labs.analysis.backends.sql.models import RawVisitCache
from connect_labs.labs.analysis.config import USER_VISITS_RAW_SLOT
from connect_labs.labsdata import engine, limits
from connect_labs.semantic import runtime
from connect_labs.semantic.layer1 import LOOKUPS_KEY
from connect_labs.semantic.tests import test_worker_day_sum as _fixture
from connect_labs.semantic.tests.test_worker_day_sum import (
    FUTURE,
    INDICATORS,
    OPP,
    PHOTO_PIPELINE,
    PROPS,
    _evaluate,
    _photo_config,
    _visits_config,
)

photo_cache = _fixture.photo_cache

OTHER_OPP = OPP + 1


def _grants_left():
    with connection.cursor() as c:
        c.execute("SELECT COUNT(*) FROM public.labsdata_scope_grant")
        return c.fetchone()[0]


def test_an_evaluation_runs_in_the_sandbox_over_exactly_the_slots_layer1_reads(
    photo_cache,
):
    with mock.patch.object(engine, "run_sandboxed", wraps=engine.run_sandboxed) as sandboxed:
        rows = _evaluate(["programme"])
    assert rows
    (call,) = sandboxed.call_args_list
    grants, timeout = call.args[1], call.args[2]
    assert sorted(grants) == sorted([(OPP, USER_VISITS_RAW_SLOT), (OPP, PHOTO_PIPELINE)])
    assert timeout == limits.SEMANTIC_STATEMENT_TIMEOUT_MS
    assert call.kwargs["readonly"] is True and call.kwargs["search_path"] == "public"


def test_past_the_grammar_the_statement_is_the_reader_and_sees_only_its_grants(
    photo_cache,
):
    """As if the compiler emitted anything at all: the database still decides."""
    RawVisitCache.objects.create(
        opportunity_id=OTHER_OPP,
        pipeline_id=USER_VISITS_RAW_SLOT,
        visit_count=1,
        expires_at=FUTURE,
        visit_id="x1",
        username="someone-else",
        status="approved",
        form_json={"form": {}},
    )
    escaped = (
        "SELECT current_user AS who, COUNT(*) AS n, COUNT(*) FILTER (WHERE opportunity_id <> "
        f"{OPP}) AS others FROM labs_raw_visit_cache"
    )
    with mock.patch.object(runtime, "compile_indicator_sql", return_value=escaped):
        (row,) = _evaluate(scope="programme")
    assert row["who"] == "labs_data_reader"
    assert row["others"] == 0, "another opportunity's visit is invisible to the reader"
    assert row["n"] == 9, "5 visits + 4 audit rows: the two granted slots of OPP"
    with mock.patch.object(runtime, "compile_indicator_sql", return_value="SELECT COUNT(*) AS n FROM users_user"):
        with pytest.raises(runtime.SemanticRuntimeError):
            _evaluate(scope="programme")
    assert _grants_left() == 0


def test_evaluate_with_cases_makes_its_temporary_table_as_the_reader(photo_cache):
    from connect_labs.semantic.runtime import evaluate_with_cases

    with mock.patch.object(engine, "run_sandboxed", wraps=engine.run_sandboxed) as sandboxed:
        rows, _cases, _dropped = evaluate_with_cases(
            _visits_config(),
            [OPP],
            scopes=["programme"],
            case_fields={},
            extra_fields={LOOKUPS_KEY: {"photo_audit": _photo_config()}},
            registry_documents=(PROPS, INDICATORS),
            as_of="DATE '2026-09-30'",
        )
    assert rows
    assert sandboxed.call_args.kwargs["readonly"] is False, "a temporary table needs a read-write transaction"


def test_a_materialised_layer1_is_the_readers_and_leaves_no_grant(photo_cache):
    table = runtime.materialize_visits(
        _visits_config(),
        [OPP],
        extra_fields={LOOKUPS_KEY: {"photo_audit": _photo_config()}},
        registry_documents=(PROPS, INDICATORS),
    )
    try:
        with connection.cursor() as c:
            c.execute("SELECT pg_get_userbyid(relowner) FROM pg_class WHERE oid = to_regclass(%s)", [table])
            assert c.fetchone()[0] == "labs_data_reader"
            c.execute("SELECT current_user")
            assert c.fetchone()[0] != "labs_data_reader", "the role is reset after the table is made"
        assert _grants_left() == 0
        rows = runtime.evaluate(
            _visits_config(),
            [OPP],
            visit_sql=f"SELECT * FROM {table}",
            extra_fields={LOOKUPS_KEY: {"photo_audit": _photo_config()}},
            registry_documents=(PROPS, INDICATORS),
            scope="programme",
            as_of="DATE '2026-09-30'",
        )
        assert rows == _evaluate(scope="programme")
    finally:
        runtime.drop_materialized(table)


def test_a_source_the_reader_is_not_granted_runs_time_boxed_on_the_app_role():
    """A CommCare project's stored rows live outside the caches: no grants, and it says so."""
    with mock.patch("connect_labs.labs.analysis.backends.sql.incremental.maintains_in_place", return_value=True):
        assert runtime._sandbox_grants(_visits_config(), [OPP], {}) is None
    assert runtime._sandbox_grants(_visits_config(), [OPP, OTHER_OPP], {}) == [
        (OPP, USER_VISITS_RAW_SLOT),
        (OTHER_OPP, USER_VISITS_RAW_SLOT),
    ]


@pytest.mark.django_db(transaction=True)
def test_on_the_reader_login_the_figures_are_the_same(settings):
    """Where labs logs in as the reader (AWS), the evaluation runs on that login: the
    grants are committed for it, and gone afterwards. The password is a fixed test value
    (test_reader_login.py)."""
    from connect_labs.semantic.tests import test_worker_day_sum as fixture

    for args in (
        ("1", "ada", "2026-09-01", "m1", 10),
        ("2", "ada", "2026-09-02", "m2", 30),
        ("3", "bola", "2026-09-03", "m1", 5),
    ):
        fixture._visit(*args)
    fixture._audited("1", "ada", 2, 2)
    fixture._audited("3", "bola", 0, 2)
    on_app_role = _evaluate(["programme", "flw"])
    settings.LABSDATA_READER_PASSWORD = "labsdata-reader-test-only"
    try:
        with mock.patch.object(engine.reader_login, "run", wraps=engine.reader_login.run) as login:
            on_login = _evaluate(["programme", "flw"])
        assert login.called
        assert on_login == on_app_role
    finally:
        with connection.cursor() as c:
            c.execute("DELETE FROM public.labsdata_scope_grant")
    assert _grants_left() == 0
