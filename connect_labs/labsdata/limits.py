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

#: Every statement, unless its space allows longer.
DEFAULT_STATEMENT_TIMEOUT_MS = 20_000
#: The most any space may allow. A stored value above it is clamped here, on every open,
#: never trusted from the database. Raising it needs sign-off from whoever owns database
#: performance (docs/PERFORMANCE_RUNBOOK.md): these statements run on the shared database.
MAX_STATEMENT_TIMEOUT_MS = 120_000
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
