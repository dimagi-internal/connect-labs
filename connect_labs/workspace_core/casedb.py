"""The ``casedb`` instance, read as the form's logic asks for it.

commcare-core holds every case of the user's restore and searches them. Here a lookup such as
``case[@case_type = 'visit'][index/parent = ...]`` reads only the cases its filters could let through
(`source.Cases.find`), and the evaluator then applies the filters to those, exactly as it would to all
of them. So narrowing can only leave out cases the filters would have dropped. Where it can't tell, it
reads every case: slower, never different.

The filters a lookup starts with are different: commcare-core answers those from its tables rather than
by comparing, so they match exact text ("7" isn't "07") and links that exist (``[index/parent = '']``
is no case, where a comparison would find every case that has no parent).
"""

from __future__ import annotations

from dataclasses import replace
from functools import lru_cache
from typing import Any

from . import xpath
from .xpath import Context, EvalError, Expr, Node, Path, Step

_ATTRIBUTES = ("case_id", "case_type", "owner_id", "status")


def casedb(cases) -> Node:
    """The document of ``instance('casedb')`` over `cases` (`source.Cases`):
    ``<case case_id case_type owner_id status><case_name/>...<index>...</index></case>`` for each."""
    root = Node("casedb")
    root.source = _Source(cases, root)
    return xpath.document(root)


class _Source:
    def __init__(self, cases, root: Node):
        self.cases, self.root = cases, root
        self.nodes: list[Node] = []  # those read so far; a node's `mult` is its place here
        self.by_id: dict[str, Node] = {}
        #: While one search runs inside another: what each inner lookup found, and that by a property's text.
        self.found: dict[tuple, list[Node]] = {}
        self.by_text: dict[tuple, dict[str, list[Node]]] = {}

    def select(self, name: str, mult: int, predicates: tuple, ctx: Context) -> list[Node]:
        """The cases that could pass `predicates`: never fewer than do."""
        if name not in ("case", "*"):
            return []
        if mult >= 0:
            return self.nodes[mult : mult + 1]
        if ctx.position == -1:  # not inside another search
            self.found.clear()
            self.by_text.clear()
        known, exact, texts = self._known(predicates, ctx)
        if any(value == "" and field not in ("case_type", "owner_id") for field, value in exact):
            return []  # no case has no id, and no link points at nothing
        key = (*sorted(known.items()), *exact)
        nodes = self.found.get(key)
        if nodes is None:
            nodes = self.found[key] = [
                self._node(c) for c in self.cases.find(**known) if all(_has(c, *x) for x in exact)
            ]
        if not texts or len(nodes) < 2:
            return list(nodes)
        name, text = texts[0]
        held = self.by_text.get((key, name))
        if held is None:
            held = self.by_text[key, name] = {}
            for node in nodes:
                held.setdefault(next((n.text for n in node.named(name)), ""), []).append(node)
        return list(held.get(text, ()))

    def prepare(self, predicates: tuple, ctx: Context) -> tuple:
        """`predicates`, with a lookup inside one marked to run once when it is the same for every case.
        Run for each case, one search inside another takes the square of the caseload."""
        return tuple(_once(p, ctx.node is not None) for p in predicates)

    def _node(self, c: dict) -> Node:
        node = self.by_id.get(c["case_id"])
        if node is None:
            node = self.by_id[c["case_id"]] = _case(c)
            node.parent, node.mult = self.root, len(self.nodes)
            self.nodes.append(node)
        return node

    def _known(self, predicates: tuple, ctx: Context) -> tuple[dict[str, Any], list, list]:
        """What every case that passes `predicates` must have, as far as that is plain to see: what to ask
        `find` for, and the ``(field, exact text)`` of the filters commcare-core reads from its tables (None:
        any, but there must be one), and the ``(property, text)`` each must hold. It stops at the first test it
        can't read, which has to run on every case that reaches it."""
        known: dict[str, Any] = {}
        exact: list[tuple[str, str | None]] = []
        texts: list[tuple[str, str]] = []
        leading = True  # commcare-core reads leading [@x = y] filters from outside the case
        nowhere = _case({"case_id": "", "case_type": "", "case_name": ""})
        nowhere.parent = self.root
        inside = ctx._in_predicate(nowhere, 1)
        for p in predicates:
            if leading and p.kind == "fn" and p.value == "selected" and (field := _field(p.args[1])):
                if field not in _ATTRIBUTES:
                    exact.append((field, None))
                continue
            if p.kind != "op" or p.value not in ("=", "!=", "and") or xpath.uses(p, "position"):
                break  # position() counts the cases that reach it
            first = _field(p.args[0]) if p.value != "and" else None
            leading = leading and first is not None and (p.value == "=" or first in _ATTRIBUTES)
            if leading and p.value == "!=":
                continue
            for part in _all_of(p):
                if (found := _property_equality(part)) and _same_for_every_case(found[1], ctx.node is not None):
                    try:
                        value = xpath.unpack(xpath.evaluate(found[1], inside))
                    except EvalError:
                        return known, exact, texts
                    if not isinstance(value, str):
                        return known, exact, texts  # compared as a number or a date
                    texts.append((found[0], value))
                    continue
                field, wanted = _equality(part)
                if not field or not (leading or _same_for_every_case(wanted, ctx.node is not None)):
                    return known, exact, texts
                try:
                    value = xpath.unpack(xpath.evaluate(wanted, ctx if leading else inside))
                except EvalError:
                    return known, exact, texts
                if leading and isinstance(value, str):
                    exact.append((field, value))
                    if not value:
                        continue
                elif not isinstance(value, str) or not value or xpath.is_numeric(value):
                    return known, exact, texts  # commcare-core compares these as numbers: "7" and "07" are the same
                if field == "status":
                    if value not in ("open", "closed"):
                        return known, exact, texts
                    known.setdefault("closed", value == "closed")
                elif field in _ATTRIBUTES:
                    known.setdefault(field, value)
                else:
                    known.setdefault("index", (None if field == "*" else field, value))
        return known, exact, texts


def _has(c: dict, field: str, value: str | None) -> bool:
    if field == "status":
        return value == ("closed" if c.get("closed") else "open")
    if field in _ATTRIBUTES:
        return value == (c.get(field) or "")
    ref = (c.get("index") or {}).get(field)
    return ref is not None and value in (None, ref["case_id"])


def _all_of(p) -> list:
    return [x for a in p.args for x in _all_of(a)] if p.kind == "op" and p.value == "and" else [p]


def _equality(p) -> tuple[str | None, Any]:
    """``(field, the other side)`` when `p` is ``@case_type = ...`` or ``index/parent = ...``."""
    if p.kind == "op" and p.value == "=":
        for a, b in (p.args, p.args[::-1]):
            if field := _field(a):
                return field, b
            if (isinstance(a, Path) and a.origin == "context" and not a.up
                    and [x.name for x in a.steps] == ["index", "*"] and not a.steps[0].predicates):  # fmt: skip
                return "*", b  # index/*[not(@relationship='extension')]: how HQ filters by a parent case
    return None, None


def _property_equality(p) -> tuple[str, Any] | None:
    """``(property, the other side)`` when `p` is ``weight = ...``: two texts, which are equal or not."""
    if p.kind == "op" and p.value == "=":
        for a, b in (p.args, p.args[::-1]):
            if (
                isinstance(a, Path)
                and a.origin == "context"
                and not a.up
                and len(a.steps) == 1
                and not a.steps[0].attr
                and not a.steps[0].predicates
                and a.steps[0].name not in ("*", "index")
            ):
                return a.steps[0].name, b
    return None


def _field(path) -> str | None:
    """``case_type`` for ``@case_type``; ``parent`` for ``index/parent``."""
    if not isinstance(path, Path) or path.origin != "context" or path.up or any(s.predicates for s in path.steps):
        return None
    match path.steps:
        case (Step(attr=True, name=name),) if name in _ATTRIBUTES:
            return name
        case (Step(attr=False, name="index"), Step(attr=False, name=name)) if name not in ("*", *_ATTRIBUTES):
            return name
    return None


def _same_for_every_case(e, has_current: bool) -> bool:
    """Whether `e`, used in a case's filter, gives the same whichever case it is on. Without a place in the
    form for ``current()`` to mean, it means the case."""
    if not has_current and any(isinstance(x, Path) and x.origin == "current" for x in xpath.walk(e)):
        return False
    if isinstance(e, Path):
        if e.origin == "context" or e.instance == "casedb" and not (len(e.steps) > 1 and e.steps[1].predicates):
            return False  # a path into the casedb with no filter means the case it is used on
        return True
    return all(_same_for_every_case(x, has_current) for x in xpath.children(e))


@lru_cache(maxsize=1000)
def _once(e, has_current: bool):
    if e.kind in ("num", "str", "once"):
        return e
    if (any(isinstance(x, Path) and x.origin == "instance" for x in xpath.walk(e))
            and _same_for_every_case(e, has_current) and not xpath.uses(e, "position", "random", "uuid")):  # fmt: skip
        return Expr("once", None, (e,))
    return e if isinstance(e, Path) else replace(e, args=tuple(_once(a, has_current) for a in e.args))


def _case(c: dict) -> Node:
    attrs = {"case_id": c["case_id"], "case_type": c.get("case_type", ""), "owner_id": c.get("owner_id", ""),
             "status": "closed" if c.get("closed") else "open"}  # fmt: skip
    case = Node("case", attrs=attrs, open=True)
    case.add(Node("case_name", text=c.get("case_name", "")))
    for k, v in (c.get("properties") or {}).items():
        if k != "case_name":
            case.add(Node(k, text=v))
    index = case.add(Node("index", open=True))
    for name, ref in (c.get("index") or {}).items():
        kind = {"case_type": ref.get("case_type", ""), "relationship": ref.get("relationship", "child")}
        index.add(Node(name, attrs=kind, text=ref.get("case_id", "")))
    return case
