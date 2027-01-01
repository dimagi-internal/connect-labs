"""How long one Data statement may run.

Its own module because both ``engine`` (which applies it) and ``spaces`` (which reads a
space's stored value when the space is opened) need it, and ``spaces`` must never import
the engine (``tests/test_spaces_gate.py``).

A data space stores no tables, so every step of a multi-step analysis re-reads raw
``form_json`` from the visit cache; on a large org one such step can need well over the
default. A space's managers may raise its limit (``DataSpace.statement_timeout_ms``,
``spaces.set_statement_timeout``), never past ``MAX_STATEMENT_TIMEOUT_MS``, and no agent
can change it.
"""

from __future__ import annotations

#: The longest query labs will save, keep in an artifact or a table, or hand to the page. One
#: number for each of those (``service``, ``kept``, ``views``, and ``MAX_SQL`` in
#: ``static/labsdata/data_actions.js`` + ``run_page_actions.js``, pinned equal by
#: ``tests/test_sql_length_limit.py``). It was 20,000, which a multi-opportunity comparison
#: passes: the agent could RUN such a query (``data_query`` has no length cap) but not
#: save or propose it, so it saved a cut-down one. SQL is stored in a TextField and the
#: statement timeout, not the text, is what bounds its cost.
MAX_SQL_CHARS = 100_000

#: Every statement, unless its space allows longer.
DEFAULT_STATEMENT_TIMEOUT_MS = 20_000
#: The most any space may allow. A stored value above it is clamped here, on every open,
#: never trusted from the database. Raising it needs sign-off from whoever owns database
#: performance (docs/PERFORMANCE_RUNBOOK.md): these statements run on the shared database.
MAX_STATEMENT_TIMEOUT_MS = 120_000
#: A semantic registry's evaluation (``semantic/runtime.py``), which has no space: one pass
#: grades every scope of a programme, and the slowest measured week of the KMC cohort took
#: 66 s (2026-10-04) and grows with it. This bounds a runaway, not a normal evaluation.
#: MBW (registry 26480, opp 765) runs far longer: its evaluation statement averaged ~437 s,
#: max ~654 s, in pg stats before this limit existed, and at 300 s every MBW preview build
#: and weekly save failed with "canceling statement due to statement timeout" (2026-12-11).
#: 840 s clears that with headroom and stays under the worker preview task's 900 s soft limit
#: (workflow/tasks.py ``build_preview_snapshot``), so a slow build ends with this clear error
#: rather than a killed task. A web-request build is still bounded by gunicorn's 600 s.
SEMANTIC_STATEMENT_TIMEOUT_MS = 840_000
#: The least a space may be set to: anything lower is the default, not a tighter limit.
MIN_STATEMENT_TIMEOUT_MS = DEFAULT_STATEMENT_TIMEOUT_MS


def applied_statement_timeout_ms(stored: int | None) -> int:
    """The limit a statement in a space with ``stored`` actually runs under.

    ``None`` (or anything not a positive whole number) is the default; anything above
    the cap is the cap."""
    try:
        value = int(stored) if stored is not None else None
    except (TypeError, ValueError):
        value = None
    if not value or value <= 0:
        return DEFAULT_STATEMENT_TIMEOUT_MS
    return max(MIN_STATEMENT_TIMEOUT_MS, min(value, MAX_STATEMENT_TIMEOUT_MS))


# --- kept tables (``kept.py``; docs/superpowers/specs/2026-12-10-kept-tables-and-held-pipelines.md) ---
# A kept table is a query's result stored in a data space. These bound what one space can
# keep on the shared database; a build past any of them fails and says which, it is never
# cut off. Stated to the agent (``guidance``) and on the page.

#: The most rows one kept table holds.
MAX_TABLE_ROWS = 100_000
#: The most stored JSON one kept table holds, in bytes.
MAX_TABLE_BYTES = 50 * 1024 * 1024
#: The most kept tables one space holds.
MAX_SPACE_TABLES = 25
#: The most rows all of one space's kept tables hold together.
MAX_SPACE_ROWS = 500_000
#: The most stored JSON all of one space's kept tables hold together, in bytes.
MAX_SPACE_BYTES = 250 * 1024 * 1024


def kept_caps() -> dict:
    """The caps, as the agent and the page are told them."""
    return {
        "rows_per_table": MAX_TABLE_ROWS,
        "mb_per_table": MAX_TABLE_BYTES // (1024 * 1024),
        "tables_per_space": MAX_SPACE_TABLES,
        "rows_per_space": MAX_SPACE_ROWS,
        "mb_per_space": MAX_SPACE_BYTES // (1024 * 1024),
    }
