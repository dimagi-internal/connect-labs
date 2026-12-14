"""
The visit inspector's WHERE clause: a narrowing layer on labs' one SQL validator, run in
labs' one sandbox.

A labs admin types a boolean expression over one visit row; labs runs
``SELECT ... FROM visits WHERE (<clause>)`` over the opportunity in context. The checks:

1. This module's narrowing rules: ONE expression (no statement, subquery or set
   operation), over only the visit columns listed below, no ``;`` or comments, at most
   1,000 characters.
2. The shared validator (``labsdata/validator.ExplorerValidator`` over Scout's
   ``labsdata/sql_validator.py``) on the whole statement: the one function allowlist
   (``labsdata/sql_functions.py``), safe cast types, no system catalogs, only ``visits``.
3. The sandbox (``labsdata/engine.run_query``): ``visits`` holds only that opportunity's
   current visits, and the statement runs as ``labs_data_reader`` under row-level grants
   for exactly that opportunity, read-only, time-boxed, with no search path, rolled back.

It used to be a keyword blacklist and a hand-built statement on the app's own connection,
reading every cache slot of the opportunity.
"""

import logging

import sqlglot
from sqlglot import exp

logger = logging.getLogger(__name__)

#: The visit columns a WHERE clause may filter on (all columns of ``visits``).
ALLOWED_COLUMNS = ["form_json", "entity_id", "username", "visit_date", "status", "deliver_unit"]

#: The columns the inspector shows, newest visit first.
RESULT_COLUMNS = ["visit_id", "username", "visit_date", "status", "deliver_unit", "entity_id", "form_json"]

MAX_CLAUSE_CHARS = 1000


def validate_where_clause(clause: str) -> tuple[bool, str]:
    """(is_valid, error_message) for a user-provided WHERE clause (without ``WHERE``).

    >>> validate_where_clause("form_json->>'status' = 'complete'")
    (True, '')
    >>> validate_where_clause("username = 'admin' OR 1=1; DROP TABLE users")[0]
    False
    """
    if not clause or not clause.strip():
        return False, "WHERE clause cannot be empty"
    if ";" in clause:
        return False, "Semicolons are not allowed in WHERE clauses"
    # sqlglot drops comments silently, so the text checked could differ from the text run.
    if "--" in clause or "/*" in clause or "*/" in clause:
        return False, "SQL comments are not allowed"
    if len(clause) > MAX_CLAUSE_CHARS:
        return False, f"WHERE clause is too long (max {MAX_CLAUSE_CHARS} characters)"
    try:
        build_safe_query(clause)
    except ValueError as e:
        return False, str(e)
    return True, ""


#: Node types a filter on one visit row never needs: anything that reads another table.
_FORBIDDEN_NODES = (exp.Query, exp.Subquery, exp.Command, exp.Block)


def _parse_where_clause(clause: str, allowed_columns: list[str]) -> exp.Expression:
    """Parse ``clause`` as ONE Postgres boolean expression over ``allowed_columns``.

    Raises ValueError saying why it is not one. Functions are judged by the shared
    allowlist when the statement is validated (``build_safe_query``)."""
    try:
        tree = sqlglot.parse_one(clause, dialect="postgres")
    except sqlglot.errors.ParseError as e:
        raise ValueError("WHERE clause is not a single valid expression") from e
    if tree is None or isinstance(tree, (exp.Query, exp.Block, exp.Command)):
        raise ValueError("WHERE clause is not a single valid expression")
    columns = 0
    for node in tree.walk():
        if isinstance(node, _FORBIDDEN_NODES):
            raise ValueError("Subqueries are not allowed in WHERE clauses")
        if isinstance(node, exp.Column):
            if node.table or node.name.lower() not in allowed_columns:
                raise ValueError(f"Column {node.sql()!r} is not one of: {', '.join(allowed_columns)}")
            columns += 1
    if not columns:
        raise ValueError(f"WHERE clause must reference one of the allowed columns: {', '.join(allowed_columns)}")
    return tree


def build_safe_query(where_clause: str) -> str:
    """The statement the inspector runs over ``visits``, checked by the shared validator.

    The clause is re-rendered from what sqlglot parsed, so the SQL that runs is the SQL that
    was checked (not text Postgres might read differently, e.g. dollar quoting). Raises
    ValueError when either layer refuses it."""
    from connect_labs.labsdata.sql_validator import SQLValidationError
    from connect_labs.labsdata.validator import ExplorerValidator

    canonical = _parse_where_clause(where_clause, ALLOWED_COLUMNS).sql(dialect="postgres")
    sql = f"SELECT {', '.join(RESULT_COLUMNS)} FROM visits WHERE ({canonical}) ORDER BY visit_id DESC"
    try:
        ExplorerValidator(schema="explorer", allowed_schemas=[]).validate(sql)
    except SQLValidationError as e:
        raise ValueError(e.message) from e
    return sql


def run_where(opportunity_id: int, where_clause: str, limit: int = 1000) -> list[dict]:
    """The visits of ``opportunity_id`` matching ``where_clause``, newest first, at most
    ``limit``: through labs' sandbox (``engine.run_query``), like a Data query."""
    from connect_labs.labsdata import engine
    from connect_labs.labsdata.scope import Opportunity

    result = engine.run_query(
        [Opportunity(id=int(opportunity_id), name="", llo="")], build_safe_query(where_clause), max_rows=limit
    )
    return [dict(zip(result.columns, row)) for row in result.rows]
