"""Finding cases by asking CommCare HQ, for caseloads too large to download.

Two ways, both on HQ's search address (``docs/CASE_READS.md``): `search`, HQ's remote case search,
and `run_query`, a query saved on HQ over its ProjectDB. They are never swapped for each other or
for the restore, because they return different cases: where a project has neither, the caller gets
`SEARCH_NOT_AVAILABLE`.

HQ limits neither one to the user's own cases, so this module does, with ids the browser never sees:

* `search` asks once for each owner id the user has (HQ refuses several in one request) and drops
  nothing silently: a row with any other owner is an error.
* A `SavedQuery` must name the parameter that takes the user's id or owner ids. What the query then
  does with it is the query author's to get right; it can't be checked from the answer.

HQ sends at most 500 rows (1,500 in some projects) and doesn't say when there were more. So an
answer of 500 or more has ``more: True``: a list to narrow down, never a total.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from typing import Protocol

from .direct import InvalidInput, SourceError, _local, _safe_xml, public_case

#: HQ's own limit on one answer.
ROW_LIMIT = 500
#: One request each. A user with more owner ids than this can't be searched for.
MAX_OWNERS = 10
MAX_FILTERS = 20
MAX_VALUES = 50
MAX_VALUE_LENGTH = 500

SEARCH_NOT_AVAILABLE = "SEARCH_NOT_AVAILABLE"
SEARCH_REFUSED = "SEARCH_REFUSED"
QUERY_NOT_ALLOWED = "QUERY_NOT_ALLOWED"

CASE_TYPE_RE = re.compile(r"^[\w\-]{1,64}$")
NAME_RE = re.compile(r"^[A-Za-z][\w\-]{0,254}$")
#: Names HQ reads as something other than a case property: whose cases, which query, raw XPath.
RESERVED_PREFIXES = ("commcare_", "x_commcare_")
RESERVED = {
    "case_id",
    "case_type",
    "case_types",
    "custom_related_case_property",
    "data_registry",
    "endpoint_id",
    "include_all_related_cases",
    "include_closed",
    "owner_id",
}

Params = list[tuple[str, str]]


@dataclass(frozen=True)
class Owners:
    """The user's id, and every id their cases can be owned by: their own, and their case-sharing
    groups and locations."""

    user_id: str
    owner_ids: tuple[str, ...]


class SearchSource(Protocol):
    """HQ's search for one signed-in user."""

    def owners(self) -> Owners: ...

    def search(self, params: Params) -> bytes:
        """HQ's answer. Raises `InvalidInput` with one of the codes above when HQ refuses."""
        ...


# ---------------------------------------------------------------------------
# Whose cases
# ---------------------------------------------------------------------------


def read_owners(chunks: Iterable[bytes]) -> Owners:
    """The user's owner ids from the start of a restore, reading no further than needed.

    HQ writes the user, then their case-sharing groups (locations included) and other lookup data,
    then the cases. No groups before the first case means the user has none.
    """
    parser = ET.XMLPullParser(events=("start", "end"))
    head, user_id, groups, root, complete = b"", "", [], None, False
    try:
        for chunk in chunks:
            if len(head) < 4096:
                head += chunk[:4096]
                if b"<!DOCTYPE" in head.upper():
                    raise SourceError("The restore isn't readable.")
            parser.feed(chunk)
            for event, el in parser.read_events():
                name = _local(el.tag)
                if event == "start":
                    root = el if root is None else root
                    complete = complete or name == "case"
                elif name == "Registration":
                    user_id = next(((c.text or "").strip() for c in el if _local(c.tag) == "uuid"), "")
                elif name == "fixture" and el.get("id") == "user-groups":
                    groups = [g.get("id") for g in el.iter() if _local(g.tag) == "group" and g.get("id")]
                    complete = True
                elif el is root:
                    complete = True
            if user_id and complete:
                break
    except ET.ParseError:
        raise SourceError("The restore isn't readable.") from None
    if not user_id or not complete:
        raise SourceError("The restore didn't say who the user is.")
    return Owners(user_id, tuple(dict.fromkeys([user_id, *groups])))


# ---------------------------------------------------------------------------
# What the browser may ask
# ---------------------------------------------------------------------------


def _is_property(name) -> bool:
    return (
        isinstance(name, str)
        and bool(NAME_RE.match(name))
        and name not in RESERVED
        and not name.startswith(RESERVED_PREFIXES)
    )


def _day(value) -> str:
    try:
        return date.fromisoformat(value).isoformat()
    except (TypeError, ValueError):
        raise InvalidInput("A date range needs two dates, as YYYY-MM-DD.") from None


def _values(name: str, value) -> list[str]:
    """One filter's values as HQ takes them: text, a list (any of them), or ``{"from", "to"}`` dates."""
    if isinstance(value, dict):
        if set(value) != {"from", "to"}:
            raise InvalidInput("A date range needs two dates, as YYYY-MM-DD.")
        return [f"__range__{_day(value['from'])}__{_day(value['to'])}"]
    values = value if isinstance(value, list) else [value]
    if not values or len(values) > MAX_VALUES:
        raise InvalidInput(f"{name} needs between 1 and {MAX_VALUES} values.")
    for v in values:
        if not isinstance(v, str) or len(v) > MAX_VALUE_LENGTH or v.startswith("__range__"):
            raise InvalidInput(f"{name} has a value that can't be searched for.")
    return values


def _pairs(filters) -> Params:
    if not isinstance(filters, dict) or len(filters) > MAX_FILTERS:
        raise InvalidInput("The filters aren't valid.")
    return [(name, v) for name, value in filters.items() for v in _values(name, value)]


# ---------------------------------------------------------------------------
# Remote search
# ---------------------------------------------------------------------------


def _elements(content: bytes) -> list[ET.Element]:
    root = _safe_xml(content, "CommCare HQ's answer")
    if _local(root.tag) != "results":
        raise SourceError("CommCare HQ's answer isn't a list of cases.")
    return [el for el in root if _local(el.tag) == "case"]


def _case(el: ET.Element) -> dict:
    case = {
        "case_id": el.get("case_id") or "",
        "case_type": el.get("case_type") or "",
        "case_name": "",
        "owner_id": el.get("owner_id") or "",
        "properties": {},
        "index": {},
        "closed": el.get("status") == "closed",
    }
    for child in el:
        name, value = _local(child.tag), (child.text or "").strip()
        if name == "case_name":
            case["case_name"] = value
        elif name == "index":
            for ref in child:
                case["index"][_local(ref.tag)] = {
                    "case_id": (ref.text or "").strip(),
                    "case_type": ref.get("case_type", ""),
                }
        elif name != "attachment" and not name.startswith("commcare_"):
            case["properties"][name] = value
    return case


def search(src: SearchSource, case_type, filters=None) -> dict:
    """``{"cases", "more"}``: the user's open cases of a type that match every filter.

    HQ's index follows a save by some seconds, so a case just saved may still be missing or old.
    """
    if not isinstance(case_type, str) or not CASE_TYPE_RE.match(case_type):
        raise InvalidInput("Name the case type to search.")
    filters = {} if filters is None else filters
    pairs = _pairs(filters)
    if bad := [name for name in filters if not _is_property(name)]:
        raise InvalidInput(f"{str(bad[0])[:64]!r} can't be searched on.")
    owner_ids = src.owners().owner_ids
    if len(owner_ids) > MAX_OWNERS:
        raise InvalidInput(
            f"You share cases with more than {MAX_OWNERS - 1} groups, which search can't cover.",
            error_code=SEARCH_NOT_AVAILABLE,
        )
    found, more = {}, False
    for owner_id in owner_ids:
        rows = [_case(el) for el in _elements(src.search([("case_type", case_type), ("owner_id", owner_id), *pairs]))]
        if any(not c["case_id"] or c["owner_id"] != owner_id or c["case_type"] != case_type for c in rows):
            raise SourceError("CommCare HQ's answer had cases that weren't asked for.")
        more = more or len(rows) >= ROW_LIMIT
        found.update((c["case_id"], public_case(c)) for c in rows if not c["closed"])
    return {"cases": list(found.values()), "more": more}


# ---------------------------------------------------------------------------
# Saved queries
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SavedQuery:
    """A query saved on HQ that a screen may run. Written on the server, never by the browser.

    HQ always runs the query's latest version: editing it there changes every screen that uses it.
    """

    name: str
    endpoint_id: int
    case_type: str
    #: The parameter that takes the user's own id, and the one that takes all their owner ids (give
    #: that one HQ's "select" type). At least one is needed.
    user_param: str = ""
    owners_param: str = ""
    #: The parameters the browser may fill in.
    params: tuple[str, ...] = ()

    def __post_init__(self):
        ours = [p for p in (self.user_param, self.owners_param) if p]
        if not ours:
            raise ValueError(f"The saved query {self.name!r} isn't limited to the user's cases.")
        names = [*ours, *self.params]
        if len(set(names)) != len(names) or not all(map(_is_property, names)):
            raise ValueError(f"The saved query {self.name!r} has a parameter name that can't be used.")


def run_query(src: SearchSource, allowed: Iterable[SavedQuery], name, values=None) -> dict:
    """``{"rows", "more"}`` from one of the saved queries this screen is `allowed`. A row is the
    query's own columns, as text. A parameter with no value is unset."""
    query = next((q for q in allowed if q.name == name), None)
    if query is None:
        raise InvalidInput("This screen may not run that query.", error_code=QUERY_NOT_ALLOWED)
    values = {} if values is None else values
    pairs = _pairs(values)
    if bad := set(values) - set(query.params):
        raise InvalidInput(f"This query has no value {str(min(bad, key=str))[:64]!r} to fill in.")
    who = src.owners()
    ours = [(query.user_param, who.user_id)] if query.user_param else []
    if query.owners_param:
        ours += [(query.owners_param, owner_id) for owner_id in who.owner_ids]
    answer = src.search(
        [("case_type", query.case_type), ("x_commcare_endpoint_id", str(query.endpoint_id)), *ours, *pairs]
    )
    rows = [{_local(c.tag): (c.text or "").strip() for c in el} for el in _elements(answer)]
    return {"rows": rows, "more": len(rows) >= ROW_LIMIT}
