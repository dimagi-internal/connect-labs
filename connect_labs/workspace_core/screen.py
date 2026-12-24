"""What one screen may ask for: written at the top of its own code, and held to on the server.

A screen's code starts with a block that names everything it uses of CommCare HQ::

    /* labs-screen
    {
      "forms": {"record": "http://openrosa.org/formdesigner/..."},
      "case_types": ["household"],
      "reads": ["restore", "search"],
      "queries": [
        {"name": "due_visits", "endpoint_id": 12, "case_type": "household",
         "owners_param": "owners", "params": ["village"]}
      ]
    }
    */

* ``forms``: the forms it opens and saves, each under a short name of the screen's own.
* ``case_types``: the cases it reads.
* ``reads``: how: ``restore`` (the whole caseload; the default) or ``search`` (HQ's remote search). They can
  return different cases, so a screen names the ones it uses and none stands in for another.
* ``queries``: the saved queries it may run, as `search.SavedQuery`.

The block is part of the code, so it is versioned and rolled back with it. The server reads it from the
code it keeps, never from the browser. A block that isn't right is an error: nothing in it is skipped.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, fields

from . import direct, search
from .errors import NOT_DECLARED, InvalidInput, SourceError
from .source import Source

RESTORE, SEARCH = READS = ("restore", "search")
BLOCK_RE = re.compile(r"\s*/\*\s*labs-screen\s(.*?)\*/", re.DOTALL)
ALIAS_RE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
#: Most of anything a screen may name.
MAX_NAMED = 20
#: A case name nobody has: what `project` searches for to learn whether search is there.
NOBODY = "labs-screen-check-no-such-case"


@dataclass(frozen=True)
class Screen:
    forms: dict[str, str]
    case_types: tuple[str, ...]
    reads: tuple[str, ...]
    queries: tuple[search.SavedQuery, ...]

    def form(self, xmlns) -> str:
        if xmlns not in self.forms.values():
            raise InvalidInput("This screen doesn't name that form.", error_code=NOT_DECLARED)
        return xmlns

    def types(self, case_types=None) -> list[str]:
        """The case types to read: those asked for, or all the screen names."""
        asked = [case_types] if isinstance(case_types, str) else case_types or list(self.case_types)
        if not isinstance(asked, list) or not asked or any(t not in self.case_types for t in asked):
            raise InvalidInput("This screen doesn't name those cases.", error_code=NOT_DECLARED)
        return asked

    def reading(self, how: str) -> None:
        if how not in self.reads:
            raise InvalidInput(f"This screen doesn't name {how!r} as a way it reads cases.", error_code=NOT_DECLARED)


def _names(value, what: str, pattern: re.Pattern) -> tuple[str, ...]:
    if (
        not isinstance(value, list)
        or len(value) > MAX_NAMED
        or not all(isinstance(v, str) and pattern.match(v) for v in value)
        or len(set(value)) != len(value)
    ):
        raise ValueError(f"{what} isn't a list of names")
    return tuple(value)


def _query(value) -> search.SavedQuery:
    known = {f.name for f in fields(search.SavedQuery)}
    if not isinstance(value, dict) or set(value) - known or not {"name", "endpoint_id", "case_type"} <= set(value):
        raise ValueError(f"a query needs name, endpoint_id and case_type, and takes only {', '.join(sorted(known))}")
    endpoint = value["endpoint_id"]
    if isinstance(endpoint, bool) or not isinstance(endpoint, int) or endpoint < 1:
        raise ValueError("a query's endpoint_id is its number on CommCare HQ")
    for name, pattern in (("name", ALIAS_RE), ("case_type", search.CASE_TYPE_RE)):
        if not isinstance(value[name], str) or not pattern.match(value[name]):
            raise ValueError(f"a query's {name} isn't valid")
    for name in ("user_param", "owners_param"):
        if not isinstance(value.get(name, ""), str):
            raise ValueError(f"a query's {name} is a parameter's name")
    return search.SavedQuery(
        **{**value, "params": _names(value.get("params", []), "a query's params", search.NAME_RE)}
    )


def parse(code: str) -> Screen | None:
    """What a screen's code says it uses, or None when it has no block. Raises ValueError, saying what is
    wrong, for a block that isn't right."""
    block = BLOCK_RE.match(code or "")
    if block is None:
        return None
    try:
        given = json.loads(block[1])
    except ValueError as exc:
        raise ValueError(f"it isn't JSON ({exc})") from None
    if not isinstance(given, dict) or (extra := set(given) - {"forms", "case_types", "reads", "queries"}):
        raise ValueError(
            "it isn't a JSON object" if not isinstance(given, dict) else f"it can't say {', '.join(sorted(extra))}"
        )
    forms = given.get("forms", {})
    if (
        not isinstance(forms, dict)
        or len(forms) > MAX_NAMED
        or not all(ALIAS_RE.match(a) and isinstance(x, str) and direct.XMLNS_RE.match(x) for a, x in forms.items())
    ):
        raise ValueError("forms isn't an object of short names, each with a form's xmlns")
    reads = _names(given.get("reads", [RESTORE]), "reads", re.compile("|".join(f"{r}$" for r in READS)))
    queries = given.get("queries", [])
    if not isinstance(queries, list) or len(queries) > MAX_NAMED:
        raise ValueError("queries isn't a list")
    queries = tuple(_query(q) for q in queries)
    if len({q.name for q in queries}) != len(queries):
        raise ValueError("two queries have the same name")
    return Screen(
        forms=forms,
        case_types=_names(given.get("case_types", []), "case_types", search.CASE_TYPE_RE),
        reads=reads,
        queries=queries,
    )


# ---------------------------------------------------------------------------
# What the worker's project has of it
# ---------------------------------------------------------------------------


def _tried(attempt: Callable[[], str | None]) -> dict:
    """``{"ok", "problem"}``: `attempt` returns a problem, or raises one."""
    try:
        problem = attempt()
    except InvalidInput as exc:
        problem = exc.message
    except SourceError as exc:
        problem = str(exc)
    return {"ok": not problem, "problem": problem or ""}


def project(src: Source, screen: Screen) -> dict:
    """Whether this worker's project has what the screen needs: ``{ready, forms, reads, queries}``, each
    thing with ``{ok, problem}``. HQ has no address that says so, so search and each saved query are tried."""

    def form(xmlns: str) -> str | None:
        reasons = direct.describe(src, xmlns)["unsupported"]
        return "This form can't be used here: " + "; ".join(reasons) if reasons else None

    def searching() -> str | None:
        if not screen.case_types:
            return "This screen names no cases to search for."
        search.search(src, screen.case_types[0], {"case_name": NOBODY})
        return None

    def query(name: str) -> str | None:
        search.run_query(src, screen.queries, name)
        return None

    out = {
        "forms": {alias: _tried(lambda x=xmlns: form(x)) for alias, xmlns in screen.forms.items()},
        # Every project has restore: it is how the mobile app gets its cases.
        "reads": {how: _tried(searching if how == SEARCH else lambda: None) for how in screen.reads},
        "queries": {q.name: _tried(lambda n=q.name: query(n)) for q in screen.queries},
    }
    return {"ready": all(t["ok"] for group in out.values() for t in group.values()), **out}


# ---------------------------------------------------------------------------
# What a screen asks, held to what it names
# ---------------------------------------------------------------------------


def cases(src: Source, screen: Screen, case_types=None) -> dict:
    screen.reading(RESTORE)
    return direct.cases(src, screen.types(case_types))


def case_with_family(src: Source, screen: Screen, case_id) -> dict:
    """`direct.case_with_family`, leaving out relatives of a type the screen doesn't name."""
    screen.reading(RESTORE)
    found = direct.case_with_family(src, case_id)
    screen.types([found["case"]["case_type"]])
    return {
        "case": found["case"],
        **{k: [c for c in found[k] if c["case_type"] in screen.case_types] for k in ("parents", "children")},
    }


def find(src: Source, screen: Screen, case_type, filters=None) -> dict:
    screen.reading(SEARCH)
    return search.search(src, screen.types([case_type])[0], filters)


def run_query(src: Source, screen: Screen, name, values=None) -> dict:
    return search.run_query(src, screen.queries, name, values)
