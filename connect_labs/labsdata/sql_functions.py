"""The one list of SQL functions that analyst and agent SQL may call, on every surface.

Three surfaces take SQL a person or an agent wrote: Data queries (``validator``), the admin
visit inspector's WHERE clause (``labs/admin/sql_validator.py``) and the semantic
registry's fragments (``semantic/compiler.py``). Each used to keep its own function list,
so a function added to one (trigonometry, #3590) was still refused by the others, and
nothing said that a narrower surface could only narrow. Now:

- ``ALLOWED`` is the list, in the names ``sql_validator.SQLValidator`` checks (Postgres
  names, as sqlglot normalises them). Data queries and the admin WHERE clause use it whole.
- A surface that admits fewer functions -- the registry grammar, which works on sqlglot's
  node classes -- declares its subset by class name through ``narrow``, which refuses (at
  import, so the app does not start) any class whose function is not in ``ALLOWED``. A
  narrowing layer can never widen.

Adding a function: add it to ``sql_validator.ALLOWED_ANALYTICS_FUNCTIONS`` after reviewing
what it does (not just its return type); then, if a narrower surface needs it, name it in
that surface's ``narrow`` call.
"""

from __future__ import annotations

from collections.abc import Iterable

from sqlglot import exp

from .sql_validator import ALLOWED_ANALYTICS_FUNCTIONS

#: Every function analyst or agent SQL may call.
ALLOWED: frozenset[str] = ALLOWED_ANALYTICS_FUNCTIONS

#: sqlglot classes whose Postgres function differs from their own name: the stock Postgres
#: parser reads date_trunc('month', x) with a literal unit as TimestampTrunc.
_POSTGRES_NAME = {"TimestampTrunc": "date_trunc"}

#: Node classes a grammar lists beside its functions that are syntax, not calls
#: (ORDER BY inside ARRAY_AGG / WITHIN GROUP).
_SYNTAX = frozenset({"Order", "Ordered"})


def postgres_name(class_name: str) -> str | None:
    """The function a sqlglot class calls, as ``ALLOWED`` names it; None for syntax."""
    if class_name in _SYNTAX:
        return None
    if class_name in _POSTGRES_NAME:
        return _POSTGRES_NAME[class_name]
    cls = getattr(exp, class_name, None)
    if cls is None or not issubclass(cls, exp.Func):
        raise ValueError(f"{class_name} is not a sqlglot function class")
    return cls.sql_name().lower()


def narrow(class_names: Iterable[str]) -> frozenset[str]:
    """A narrower surface's functions, by sqlglot class name. Each must call a function in
    ``ALLOWED``; one that does not is a ValueError, raised where the surface declares its list."""
    names = frozenset(class_names)
    wider = sorted(n for n in names if (fn := postgres_name(n)) is not None and fn not in ALLOWED)
    if wider:
        raise ValueError(
            f"{', '.join(wider)} call functions outside the shared allowlist (labsdata/sql_functions.py): "
            "a narrowing layer cannot widen it"
        )
    return names
