"""One function allowlist: every surface that takes analyst or agent SQL narrows it, none widens it."""

import pytest

from connect_labs.labsdata import sql_functions


def test_a_narrowing_layer_cannot_widen_the_shared_list():
    with pytest.raises(ValueError, match="cannot widen"):
        sql_functions.narrow({"Sum", "Uuid"})  # gen_random_uuid() is on no list


def test_every_registry_grammar_function_is_a_shared_one():
    from connect_labs.semantic import compiler

    for name in compiler.LAYER2_FUNCTIONS | compiler.ALLOWED_FUNCTIONS | compiler.ROW_FUNCTIONS:
        fn = sql_functions.postgres_name(name)
        assert fn is None or fn in sql_functions.ALLOWED, name


def test_the_admin_where_clause_is_judged_by_the_shared_list():
    from connect_labs.labs.admin.sql_validator import validate_where_clause

    # A function the shared list allows (trigonometry, #3590) and one it refuses.
    assert validate_where_clause("cos(1) > 0 AND username = 'a'") == (True, "")
    ok, message = validate_where_clause("username = 'a' AND current_setting('role') = 'x'")
    assert not ok and "current_setting" in message
