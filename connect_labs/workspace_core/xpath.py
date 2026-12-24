"""CommCare's XPath, for checking a submission: the whole language commcare-core accepts, with its semantics.

Formplayer and the CommCare app run a form's logic in commcare-core. When this package builds a
submission itself (`direct.py`, no Formplayer) it has to reach the same values, so this module
follows commcare-core's own evaluator: its lexer and parser, its paths and how they take their
position from where they are used, its predicates, its comparisons and all of its functions. What it
gave for each is recorded in ``tests/fixtures/xpath_core.json`` and `tests/test_xpath.py` checks this
module against that record, function by function, so a function commcare-core has and this module
doesn't fails a test.

XPath commcare-core refuses (``//``, ``|``, the other axes, ``text()``, a predicate on a function,
functions it doesn't have) is refused here as well, when the expression is read: `Unsupported`.

Values, as in ``org.javarosa.xpath``:

* a number is a ``float``, a truth value a ``bool``, text a ``str``;
* a date or a date and time is one type, an aware ``datetime`` in the session's time zone. As text it
  is always ``YYYY-MM-DD``;
* a path gives a `NodeSet`; used as a value it must hold at most one node, and none is ``""``.
  Nodes that aren't relevant are left out;
* ``distinct-values()`` gives a `Sequence`, ``json-object()`` a `Json`.
"""

from __future__ import annotations

import math
import random
import uuid as uuidlib
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone, tzinfo
from typing import Any

from . import xpath_lib as lib
from .xpath_lib import FunctionError, Json


class Unsupported(ValueError):
    """An expression commcare-core has no meaning for, or one this module can't run exactly."""


class EvalError(ValueError):
    """An expression failed when it ran, as it does in commcare-core (e.g. a path that found several
    nodes where one value is needed)."""


#: Two numbers closer than this are equal, and one this close to a whole number is that number.
CLOSE = 1.0e-12

# ---------------------------------------------------------------------------
# The tree expressions run over
# ---------------------------------------------------------------------------


@dataclass(eq=False, slots=True)
class Node:
    """An element: namespace URI + local name, attributes, and children or a value.

    Children of one name are kept together, in the place of the first, as commcare-core keeps (and
    writes) them. ``mult`` is a node's place among them, from 0."""

    name: str
    ns: str = ""
    attrs: dict[str, str] = field(default_factory=dict)
    children: list[Node] = field(default_factory=list)
    text: str = ""
    parent: Node | None = field(default=None, repr=False)
    #: The node's bind type ("xsd:date", "xsd:int", ...), set by the contract.
    dtype: str = ""
    #: False when the node (or an ancestor) is not relevant. Only the main instance sets it.
    relevant: bool = True
    #: The typed value, when it isn't simply ``text`` read by ``dtype``. The contract sets both.
    value: Any = None
    mult: int = 0
    #: The template of each repeat that belongs here, by name: how a path into a repeat with no
    #: entries is known to be a path of the form.
    templates: dict[str, Node] = field(default_factory=dict, repr=False)
    #: What finds this node's children, when they aren't all held in memory (the casedb): see `Source`.
    source: Any = field(default=None, repr=False)
    #: True where any child or attribute may be asked for (a case's properties).
    open: bool = False
    _named: dict[str, list[Node]] = field(default_factory=dict, repr=False)

    def __post_init__(self):
        children, self.children = self.children, []
        for child in children:
            self.add(child)

    def add(self, child: Node) -> Node:
        child.parent = self
        same = self._named.setdefault(child.name, [])
        child.mult = len(same)
        if same and self.children[-1] is not same[-1]:
            self.children.insert(self.children.index(same[-1]) + 1, child)
        else:
            self.children.append(child)
        same.append(child)
        return child

    def remove(self, child: Node) -> None:
        self.children.remove(child)
        same = self._named[child.name]
        same.remove(child)
        for i, node in enumerate(same):
            node.mult = i
        child.parent = None

    def named(self, name: str) -> list[Node]:
        return self.children if name == "*" else self._named.get(name, [])

    def attr_value(self, name: str) -> Any:
        return self.attrs.get(name, "")

    def attr_relevant(self, name: str) -> bool:
        return self.relevant

    def child(self, name: str) -> Node | None:
        return next(iter(self.named(name)), None)

    def path(self) -> str:
        parts, node = [], self
        while node is not None and node.name:
            parts.append(node.name)
            node = node.parent
        return "/" + "/".join(reversed(parts))


@dataclass(frozen=True, eq=False, slots=True)
class Attr:
    node: Node
    name: str

    @property
    def relevant(self) -> bool:
        return self.node.attr_relevant(self.name)


def document(root: Node) -> Node:
    """A document node over `root` (so ``instance('x')/root/...`` and ``/data/...`` both work)."""
    doc = Node(name="")
    doc.add(root)
    return doc


# ---------------------------------------------------------------------------
# Values
# ---------------------------------------------------------------------------

NUMBER_TYPES = {"xsd:int", "xsd:integer", "xsd:long", "xsd:decimal", "xsd:double", "xsd:float"}


class Sequence(tuple):
    """Several values that aren't nodes (``distinct-values()``)."""


class NodeSet(list):
    """The nodes a path found. `invalid` names the path when the form has no such place: counting
    it gives 0, and using it as a value is an error."""

    def __init__(self, nodes=(), ctx: Context | None = None, invalid: str = ""):
        super().__init__(nodes)
        self.ctx = ctx
        self.invalid = invalid

    def values(self) -> list:
        if self.invalid:
            raise EvalError(f"The form's logic uses {self.invalid}, which it doesn't have.")
        return [node_value(n, self.ctx) for n in self]

    def unpack(self) -> Any:
        if len(self) > 1:
            raise EvalError("The form's logic expected one value but found several.")
        values = self.values()
        return values[0] if values else ""


def node_value(item: Node | Attr, ctx: Context | None = None) -> Any:
    """A node's value as commcare-core holds it, typed by its bind."""
    if ctx is not None and item is ctx.node and ctx.candidate is not None:
        return ctx.candidate
    if isinstance(item, Attr):
        return item.node.attr_value(item.name)
    if item.value is not None:
        return item.value
    if item.children:
        return ""
    return typed(item.text, item.dtype, ctx.tz if ctx else timezone.utc) if item.dtype else item.text


def typed(text: str, dtype: str, tz: tzinfo) -> Any:
    """`text` as a value of a bind's type; the text itself where it isn't one."""
    if text == "":
        return ""
    if dtype in ("xsd:date", "xsd:dateTime"):
        d = lib.parse_datetime(text, tz)
        return text if d is None else lib.midnight(d) if dtype == "xsd:date" else d
    if dtype in NUMBER_TYPES:
        try:
            return float(text)
        except ValueError:
            return text
    if dtype == "xsd:boolean":
        return text in ("1", "true")
    return text


def unpack(value: Any) -> Any:
    return value.unpack() if isinstance(value, NodeSet) else value


def _numeric_text(text: str) -> float | None:
    """`text` as a number if it is one: digits, ``-`` and ``.`` only, so no ``1e3`` and no ``+5``."""
    if text and not text.strip("-.0123456789"):
        try:
            return float(text)
        except ValueError:
            pass
    return None


def is_numeric(text: str) -> bool:
    return _numeric_text(text) is not None


def to_number(value: Any) -> float:
    value = unpack(value)
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, datetime):
        return float(lib.days_since_epoch(value))
    if isinstance(value, Json) or not isinstance(value, str):
        raise EvalError("The form's logic uses something that isn't a number as one.")
    text = value.strip()
    number = _numeric_text(text)
    if number is not None:
        return number
    if text.strip("-.0123456789"):
        return math.nan
    d = lib.parse_datetime(text, timezone.utc)
    return math.nan if d is None else float(lib.days_since_epoch(d))


def to_double(value: Any) -> float:
    """``double()`` and the arithmetic functions: a date keeps its time of day, unless it comes
    straight from a node (commcare-core sees a node, not a date, there)."""
    return lib.fractional_days(value) if isinstance(value, datetime) else to_number(value)


def to_int(value: Any) -> float:
    x = to_number(value)
    return x if math.isnan(x) or math.isinf(x) else float(math.trunc(x))


def to_bool(value: Any) -> bool:
    value = unpack(value)
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return abs(value) > CLOSE and not math.isnan(value)
    if isinstance(value, datetime):
        return True
    if isinstance(value, Json) or not isinstance(value, str):
        raise EvalError("The form's logic uses something that isn't true or false as if it were.")
    return value != ""


def to_string(value: Any) -> str:
    value = unpack(value)
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        x = float(value)
        if math.isnan(x):
            return "NaN"
        if abs(x) < CLOSE:
            return "0"
        if math.isinf(x):
            return "Infinity" if x > 0 else "-Infinity"
        whole = lib.java_int(x)
        return str(whole) if abs(x - whole) < CLOSE else lib.java_double(x)
    if isinstance(value, datetime):
        return lib.iso_day(value)
    if isinstance(value, Json) or not isinstance(value, str):
        raise EvalError("The form's logic uses something that has no text as text.")
    return value


def to_date(value: Any, tz: tzinfo) -> Any:
    """``date()``: a datetime, or ``""`` / NaN for no date. Raises for text that isn't a date."""
    value = unpack(value)
    if isinstance(value, datetime):
        return lib.midnight(value)
    if isinstance(value, float):
        days = to_int(value)
        if math.isnan(days):
            return days
        if math.isinf(days) or not lib.INT_MIN <= days <= lib.INT_MAX:
            raise EvalError("The form's logic has a date that is out of range.")
        return lib.date_from_days(int(days), tz)
    if isinstance(value, bool) or isinstance(value, Json) or not isinstance(value, str):
        raise EvalError("The form's logic uses something that isn't a date as one.")
    if value == "":
        return ""
    d = lib.parse_datetime(value, tz)
    if d is None:
        raise EvalError(f"The form's logic uses {value!r} as a date, and it isn't one.")
    return d


def _as_date(value: Any, tz: tzinfo) -> datetime | None:
    d = value if isinstance(value, datetime) else to_date(value, tz)
    return d if isinstance(d, datetime) else None


def _sequence(value: Any) -> list:
    if isinstance(value, NodeSet):
        return value.values()
    if isinstance(value, Sequence):
        return list(value)
    return lib.split_on_spaces(_text_only(value))


def _text_only(value: Any) -> str:
    value = unpack(value)
    if not isinstance(value, str):
        raise EvalError("The form's logic uses a value that isn't text where only text can be.")
    return value


def equal(a: Any, b: Any) -> bool:
    a, b = unpack(a), unpack(b)
    if isinstance(a, bool) or isinstance(b, bool):
        return to_bool(a) == to_bool(b)
    if isinstance(a, (int, float)) or isinstance(b, (int, float)):
        return abs(to_number(a) - to_number(b)) < CLOSE
    return to_string(a) == to_string(b)


# ---------------------------------------------------------------------------
# Reading an expression
# ---------------------------------------------------------------------------

ATTRIBUTE, UNBOUND = -4, -1


@dataclass(frozen=True)
class Expr:
    kind: str  # num str fn op neg path
    value: Any = None
    args: tuple = ()


@dataclass(frozen=True)
class Step:
    """One level of a path: a child (``*`` for any) or an attribute, with its predicates."""

    name: str
    attr: bool = False
    predicates: tuple[Expr, ...] = ()


@dataclass(frozen=True)
class Path(Expr):
    """``origin`` is ``root`` (``/data/x``), ``context`` (``../x``), ``current`` (``current()/../x``)
    or ``instance`` (``instance('id')/x``); ``up`` counts the ``..``."""

    kind: str = "path"
    origin: str = "root"
    instance: str = ""
    up: int = 0
    steps: tuple[Step, ...] = ()

    def __str__(self) -> str:
        start = {"root": "", "instance": f"instance('{self.instance}')", "current": "current()"}.get(self.origin, ".")
        return "/".join([start, *[".."] * self.up, *(("@" if s.attr else "") + s.name for s in self.steps)])


#: Every function commcare-core has (``ASTNodeFunctionCall``), with its least and most arguments.
FUNCTIONS: dict[str, tuple[int, int | None]] = {
    "if": (3, 3), "cond": (3, None), "coalesce": (1, None),
    "true": (0, 0), "false": (0, 0), "not": (1, 1), "boolean": (1, 1), "boolean-from-string": (1, 1),
    "number": (1, 1), "int": (1, 1), "double": (1, 1), "string": (1, 1), "date": (1, 1),
    "today": (0, 0), "now": (0, 0), "format-date": (2, 2), "format-date-for-calendar": (2, 3),
    "selected": (2, 2), "is-selected": (2, 2), "count-selected": (1, 1), "selected-at": (2, 2),
    "position": (0, 1), "count": (1, 1), "sum": (1, 1), "max": (1, None), "min": (1, None),
    "concat": (0, None), "join": (1, None), "join-chunked": (3, None),
    "substr": (2, 3), "substring-before": (2, 2), "substring-after": (2, 2), "string-length": (1, 1),
    "upper-case": (1, 1), "lower-case": (1, 1), "contains": (2, 2), "starts-with": (2, 2), "ends-with": (2, 2),
    "translate": (3, 3), "replace": (3, 3), "regex": (2, 2),
    "checklist": (2, None), "weighted-checklist": (2, None), "depend": (1, None),
    "random": (0, 0), "uuid": (0, 1), "sleep": (2, 2),
    "pow": (2, 2), "abs": (1, 1), "ceiling": (1, 1), "floor": (1, 1), "round": (1, 1),
    "log": (1, 1), "log10": (1, 1), "exp": (1, 1), "sqrt": (1, 1), "pi": (0, 0),
    "sin": (1, 1), "cos": (1, 1), "tan": (1, 1), "asin": (1, 1), "acos": (1, 1), "atan": (1, 1), "atan2": (2, 2),
    "distance": (2, 2), "closest-point-on-polygon": (2, 2), "is-point-inside-polygon": (2, 2),
    "id-compress": (5, 5), "checksum": (2, 2), "encrypt-string": (3, 3), "decrypt-string": (3, 3),
    "sort": (1, 2), "sort-by": (2, 3), "distinct-values": (1, 1), "index-of": (2, 2),
    "json-property": (2, 2), "json-object": (0, None), "json-array": (0, None), "json-stringify": (1, 1),
}  # fmt: skip
#: What a running form adds to them (``FormDef``, Formplayer).
FORM_FUNCTIONS: dict[str, tuple[int, int | None]] = {"jr:itext": (1, 1), "jr:choice-name": (2, 2), "here": (0, 0)}
#: Functions whose value isn't fixed by the form's answers.
VOLATILE = {"random", "uuid", "now", "today"}

_AXES = {
    "child", "descendant", "parent", "ancestor", "following-sibling", "preceding-sibling", "following", "preceding",
    "attribute", "namespace", "self", "descendant-or-self", "ancestor-or-self",
}  # fmt: skip
_NODE_TESTS = {"node", "text", "comment", "processing-instruction"}


def _alpha(c: str) -> bool:
    return c.islower() or c.isupper()


def _nc_name(text: str, i: int) -> int:
    start = i
    while i < len(text) and (
        _alpha(text[i]) or text[i] == "_" or (i > start and (text[i].isdigit() or text[i] in ".-"))
    ):
        i += 1
    return i


def tokenize(text: str) -> list[tuple[str, Any]]:
    """commcare-core's lexer: what ``-``, ``*``, ``and``, ``or``, ``div`` and ``mod`` mean depends on
    whether a value or an operator can come next."""
    out: list[tuple[str, Any]] = []
    i, value_next = 0, True
    while i < len(text):
        c, two = text[i], text[i : i + 2]
        if c in " \n\t\f\r":
            i += 1
            continue
        if two in ("!=", "<=", ">=", "//", "..", "::"):
            token, i = ("op", two), i + 2
        elif c.isdigit() or (c == "." and two[1:].isdigit()):
            end, dot = i, False
            while end < len(text) and (text[end].isdigit() or (text[end] == "." and not dot)):
                dot = dot or text[end] == "."
                end += 1
            token, i = ("num", float(text[i:end])), end
        elif c in "=<>+|/[]().@,":
            token, i = ("op", c), i + 1
        elif c == "-":
            token, i = ("op", "neg" if value_next else "-"), i + 1
        elif c == "*":
            token, i = ("op", "any" if value_next else "*"), i + 1
        elif not value_next and (
            word := next((w for w in ("and", "or", "div", "mod") if text.startswith(w, i)), None)
        ):
            token, i = ("op", word), i + len(word)
        elif c in "'\"":
            end = text.find(c, i + 1)
            if end == -1:
                raise Unsupported(f"Text in quotes isn't closed (in {text!r}).")
            token, i = ("str", text[i + 1 : end]), end + 1
        elif value_next and (_alpha(c) or c == "_"):
            end = _nc_name(text, i)
            if text[end : end + 1] == ":" and (more := _nc_name(text, end + 1)) > end + 1:
                end = more
            token, i = ("name", text[i:end]), end
            if text[i : i + 2] == ":*":
                raise Unsupported(f"{token[1]}:* isn't a step CommCare has (in {text!r}).")
        elif c == "$":
            raise Unsupported(f"CommCare forms have no variables (in {text!r}).")
        else:
            raise Unsupported(f"Can't read the expression near {text[i:i + 20]!r}.")
        out.append(token)
        value_next = token[0] == "op" and token[1] not in ("]", ")", ".", "..", "any")
    return out


class _Parser:
    def __init__(self, text: str):
        self.text = text
        self.toks = tokenize(text)
        self.i = 0

    def fail(self, why: str):
        raise Unsupported(f"{why} (in {self.text!r}).")

    def peek(self, k: int = 0):
        j = self.i + k
        return self.toks[j] if j < len(self.toks) else (None, None)

    def at(self, op: str, k: int = 0) -> bool:
        return self.peek(k) == ("op", op)

    def take(self, op: str | None = None):
        tok = self.peek()
        if op is not None and tok != ("op", op):
            self.fail(f"Expected {op!r}")
        self.i += 1
        return tok

    def parse(self) -> Expr:
        if not self.toks:
            self.fail("The expression is empty")
        e = self.expression()
        if self.i != len(self.toks):
            self.fail(f"Unexpected {self.peek()[1]!r}")
        return e

    _LEVELS = (("or",), ("and",), ("=", "!="), ("<", "<=", ">", ">="), ("+", "-"), ("*", "div", "mod"))

    def expression(self, level: int = 0) -> Expr:
        if level == len(self._LEVELS):
            return self.unary()
        left = self.expression(level + 1)
        while self.peek()[0] == "op" and self.peek()[1] in self._LEVELS[level]:
            op = self.take()[1]
            left = Expr("op", op, (left, self.expression(level + 1)))
        return left

    def unary(self) -> Expr:
        if self.at("neg"):
            self.take()
            return Expr("neg", None, (self.unary(),))
        e = self.operand()
        if self.at("|"):
            self.fail("CommCare can't join node sets with '|'")
        return e

    def operand(self) -> Expr:
        kind, val = self.peek()
        if self.at("//"):
            self.fail("CommCare has no '//'")
        if self.at("/"):
            self.take()
            if not self._step_next():
                self.fail("'/' alone isn't a path CommCare can use")
            return self.path("root", up_allowed=False)
        if kind == "num":
            self.take()
            e = Expr("num", val)
        elif kind == "str":
            self.take()
            e = Expr("str", val)
        elif self.at("("):
            self.take()
            e = self.expression()
            self.take(")")
        elif kind == "name" and self.at("(", 1) and val not in _NODE_TESTS:
            e = self.function()
            if isinstance(e, Path):
                return e
        elif self._step_next():
            return self.path("context", up_allowed=True)
        else:
            self.fail(f"Unexpected {val!r}" if kind else "The expression ends too soon")
        if self.at("[") or self.at("/") or self.at("//"):
            self.fail("CommCare can't filter or step from the result of an expression")
        return e

    def _step_next(self) -> bool:
        kind, val = self.peek()
        return kind == "name" or (kind == "op" and val in (".", "..", "@", "any"))

    def path(self, origin: str, up_allowed: bool, instance: str = "") -> Path:
        up, steps = 0, []
        while True:
            step = self.step()
            if step == "..":
                if not up_allowed or steps:
                    self.fail("CommCare allows '..' only at the start of a path")
                up += 1
            elif step != ".":
                if steps and steps[-1].attr:
                    self.fail("An attribute has nothing inside it")
                steps.append(step)
            if self.at("//"):
                self.fail("CommCare has no '//'")
            if not self.at("/"):
                return Path(origin=origin, instance=instance, up=up, steps=tuple(steps))
            self.take()

    def step(self) -> Step | str:
        kind, val = self.take()
        if (kind, val) in (("op", "."), ("op", "..")):
            if self.at("["):
                self.fail("CommCare can't filter '.' or '..'")
            return val
        attr = (kind, val) == ("op", "@")
        if attr:
            kind, val = self.take()
        elif kind == "name" and self.at("::"):
            axis = val
            self.take()
            kind, val = self.take()
            if axis not in _AXES:
                self.fail(f"There is no axis {axis!r}")
            if axis in ("self", "parent") and (kind, val) == ("name", "node") and self.at("("):
                self.take()
                self.take(")")
                return "." if axis == "self" else ".."
            if axis not in ("child", "attribute"):
                self.fail(f"CommCare has no {axis}:: axis")
            attr = axis == "attribute"
        if kind == "name" and self.at("("):
            self.fail(f"CommCare has no {val}() step")
        if (kind, val) == ("op", "any"):
            if attr:
                self.fail("CommCare has no '@*'")
            val = "*"
        elif kind != "name":
            self.fail("A path needs a name")
        predicates = []
        while self.at("["):
            self.take()
            predicates.append(self.expression())
            self.take("]")
        return Step(name_local(val), attr, tuple(predicates))

    def function(self) -> Expr:
        name = self.take()[1]
        self.take("(")
        args = []
        if not self.at(")"):
            args.append(self.expression())
            while self.at(","):
                self.take()
                args.append(self.expression())
        self.take(")")
        if name in ("instance", "current"):
            if not self.at("/"):
                self.fail(f"{name}() has to start a path")
            if name == "instance":
                if len(args) != 1 or args[0].kind != "str":
                    self.fail("instance() takes one id in quotes")
                self.take()
                return self.path("instance", up_allowed=False, instance=args[0].value)
            if args:
                self.fail("current() takes no arguments")
            self.take()
            return self.path("current", up_allowed=True)
        arity = FUNCTIONS.get(name) or FORM_FUNCTIONS.get(name)
        if arity is None:
            self.fail(f"CommCare has no function {name}()")
        lo, hi = arity
        odd = {"cond": 1, "weighted-checklist": 0, "json-object": 0}.get(name)
        if len(args) < lo or (hi is not None and len(args) > hi) or (odd is not None and len(args) % 2 != odd):
            self.fail(f"{name}() can't take {len(args)} arguments")
        if name in ("regex", "replace") and args[1].kind == "str":
            try:
                lib.java_regex(args[1].value)
            except lib.UnsupportedPattern as exc:
                self.fail(f"The regular expression {args[1].value!r} uses {exc}, which only Java can run")
            except FunctionError:
                pass  # not valid in Java either: an error if it's ever run
        return Expr("fn", name, tuple(args))


def name_local(qname: str) -> str:
    return qname.split(":")[-1]


_PARSED: dict[str, Expr] = {}
_PARSED_MAX = 50_000


def parse(text: str) -> Expr:
    """Read `text`, or raise `Unsupported`. Expressions are kept once read (they never change)."""
    found = _PARSED.get(text)
    if found is None:
        found = _Parser(text).parse()
        if len(_PARSED) >= _PARSED_MAX:
            _PARSED.clear()
        _PARSED[text] = found
    return found


def children(e: Expr) -> Iterator[Expr]:
    """The expressions directly inside `e`."""
    if isinstance(e, Path):
        for step in e.steps:
            yield from step.predicates
    else:
        yield from e.args


def walk(e: Expr) -> Iterator[Expr]:
    yield e
    for c in children(e):
        yield from walk(c)


def uses(e: Expr, *functions: str) -> bool:
    return any(x.kind == "fn" and x.value in functions for x in walk(e))


# ---------------------------------------------------------------------------
# Where an expression runs
# ---------------------------------------------------------------------------


@dataclass
class Context:
    """The main instance, the secondary instances, the clock, and the node an expression is on."""

    main: Node  # document node of the form's instance
    instances: Mapping[str, Node]  # instance id -> document node
    now: datetime
    tz: tzinfo = timezone.utc
    node: Node | Attr | None = None
    uuid: Callable[[], str] = field(default=lambda: str(uuidlib.uuid4()))
    random: Callable[[], float] = field(default=random.random)
    #: ``jr:itext(id)``, ``jr:choice-name(value, path)`` and ``here()``, which the form answers.
    itext: Callable[[str], str] | None = None
    choice_name: Callable[[str, str, Context], str] | None = None
    here: str = ""
    #: The value a constraint is checked against: what ``.`` means there.
    candidate: Any = None
    #: Inside a predicate: the node ``current()`` means, and this node's place (from 1).
    original: Node | Attr | None = None
    position: int = -1
    #: Inside a search of the casedb: what the parts that are the same for every case came to.
    once: dict[int, Any] | None = None

    def on(self, node: Node | Attr | None, candidate: Any = None) -> Context:
        """The same place in time, on another node, outside any predicate."""
        return self._with(node=node, candidate=candidate, original=None, position=-1)

    def _in_predicate(self, node: Node | Attr, position: int) -> Context:
        original = self.original if self.original is not None else self.node if self.node is not None else node
        return self._with(node=node, original=original, position=position)

    def _with(self, **changed) -> Context:
        out = object.__new__(Context)  # what dataclasses.replace does, for the busiest call there is
        out.__dict__.update(self.__dict__, **changed)
        return out


@dataclass(slots=True)
class _Level:
    name: str
    mult: int
    predicates: tuple[Expr, ...] = ()


def _place(item: Node | Attr) -> tuple[Node, list[_Level]]:
    """The document `item` is in, and the way to it."""
    levels = []
    if isinstance(item, Attr):
        levels.append(_Level(item.name, ATTRIBUTE))
        item = item.node
    while item.parent is not None:
        levels.append(_Level(item.name, item.mult))
        item = item.parent
    levels.reverse()
    return item, levels


def _contextualize(path: Path, at: tuple[Node, list[_Level]] | None, own_doc: Node):
    """``TreeReference.contextualize``: a path takes its place from where it's used. Level by level,
    as long as the names are the same, a level with no position and no predicate means the entry the
    expression is in: inside the second entry of a repeat, ``/data/rep/x`` is that entry's ``x``."""
    doc, here = at if at is not None else (own_doc, [])
    levels = [_Level(s.name, ATTRIBUTE if s.attr else UNBOUND, s.predicates) for s in path.steps]
    if path.origin in ("context", "current"):
        if path.up > len(here):
            raise EvalError(f"The form's logic uses {path}, which goes above the form.")
        levels = [replace_level(x) for x in here[: len(here) - path.up]] + levels
    elif own_doc is not doc:
        return own_doc, levels
    for level, ours in zip(levels, here):
        if level.name == "*" and ours.name != "*":
            level.name = ours.name
        if level.name != ours.name:
            break
        if not level.predicates and level.mult == UNBOUND and ours.mult >= 0:
            level.mult = ours.mult
    return doc, levels


def replace_level(x: _Level) -> _Level:
    return _Level(x.name, x.mult, x.predicates)


def _exists(node: Node, levels: list[_Level], i: int = 0) -> bool:
    """Whether the instance has a place like this at all (``DataInstance.hasTemplatePath``)."""
    if i == len(levels) or node.open or node.source is not None:
        return True
    level = levels[i]
    if level.mult == ATTRIBUTE:
        return level.name in node.attrs or i == len(levels) - 1
    if level.name in node.templates:
        return _exists(node.templates[level.name], levels, i + 1)
    return any(_exists(c, levels, i + 1) for c in node.named(level.name))


def _attribute_filter(kids: list, predicates: tuple, ctx: Context):
    """commcare-core's shortcut for leading predicates like ``[@id = 'x']``
    (``TreeUtilities.tryBatchChildFetch``), which reads the attribute as a number when it looks like
    one, and the right-hand side from outside the predicate. ``(nodes, predicates left)``."""
    if not kids:
        return kids, predicates
    first, left = kids[0], 0
    for p in predicates:
        if p.kind != "op" or p.value not in ("=", "!="):
            break
        a, b = p.args
        if not (isinstance(a, Path) and a.origin == "context" and not a.up and len(a.steps) == 1 and a.steps[0].attr
                and not a.steps[0].predicates and (isinstance(b, Path) or b.kind == "str")
                and a.steps[0].name in first.attrs):  # fmt: skip
            break
        try:
            wanted = to_string(_eval(b, ctx))
        except (EvalError, FunctionError):
            break
        key = a.steps[0].name

        def matches(kid):
            text = kid.attrs.get(key, "")
            number = _numeric_text(text)
            return equal(text if number is None else number, wanted)

        kids = [k for k in kids if matches(k) == (p.value == "=")]
        left += 1
    return kids, predicates[left:]


def _expand(doc: Node, levels: list[_Level], ctx: Context) -> list:
    found: list = [doc]
    for level in levels:
        following: list = []
        for parent in found:
            if isinstance(parent, Attr):
                continue
            predicates = level.predicates
            if level.mult == ATTRIBUTE:
                kids = [Attr(parent, level.name)] if level.name in parent.attrs else []
            elif parent.source is not None:
                kids, predicates = _attribute_filter(
                    parent.source.select(level.name, level.mult, predicates, ctx), predicates, ctx)  # fmt: skip
            elif level.mult >= 0:
                kids = parent.named(level.name)[level.mult : level.mult + 1]
            elif predicates:
                kids, predicates = _attribute_filter(parent.named(level.name), predicates, ctx)
            else:
                kids = parent.named(level.name)
            if not predicates:
                following.extend(kids)
                continue
            if parent.source is not None:
                predicates = parent.source.prepare(predicates, ctx)
                ctx = ctx._with(once={})
            counts = [0] * len(predicates)
            for kid in kids:
                for i, p in enumerate(predicates):
                    counts[i] += 1
                    v = unpack(_eval(p, ctx._in_predicate(kid, counts[i])))
                    if not (v if isinstance(v, bool) else isinstance(v, float) and lib.java_int(v) == counts[i]):
                        break
                else:
                    following.append(kid)
        found = following
    return found


def find(e: Path, ctx: Context) -> NodeSet:
    """The nodes `e` names, relevant or not: how the form itself finds a node (an action's target)."""
    return _path(e, ctx, relevant=None)


def _path(e: Path, ctx: Context, relevant: bool | None = True) -> NodeSet:
    if e.origin == "instance":
        own_doc = ctx.instances.get(e.instance)
        if own_doc is None:
            raise EvalError(f"The form's logic uses {e}, which isn't available.")
    else:
        own_doc = ctx.main
    node = ctx.original if e.origin == "current" and ctx.original is not None else ctx.node
    doc, levels = _contextualize(e, _place(node) if node is not None else None, own_doc)
    found = _expand(doc, levels, ctx)
    if not found and not _exists(doc, levels):
        return NodeSet((), ctx, invalid=str(e))
    return NodeSet([n for n in found if n.relevant or relevant is None], ctx)


def triggers(expr: Expr, at: tuple[str, ...]) -> dict[tuple[str, ...], int | None]:
    """The places in the main instance `expr` reads when it's used at `at`, as names from the root
    (``("data", "rep", "@id")``): a change at one of them can change the expression's value. Each with
    the first of its levels that has a predicate, if one does."""
    out: dict[tuple[str, ...], int | None] = {}

    def visit(e: Expr, here: tuple[str, ...] | None):
        if not isinstance(e, Path):
            for c in children(e):
                visit(c, here)
            return
        names = tuple(("@" if s.attr else "") + s.name for s in e.steps)
        base: tuple[str, ...] | None = ()
        if e.origin == "instance":
            base = None
        elif e.origin == "current":
            base = at[: len(at) - e.up]
        elif e.origin == "context":
            base = here[: len(here) - e.up] if here is not None else None
        if base is not None:
            place = base + names
            filtered = next((len(base) + i for i, s in enumerate(e.steps) if s.predicates), None)
            known = out.get(place)
            out[place] = known if filtered is None else filtered if known is None else min(known, filtered)
        for i, s in enumerate(e.steps, start=1):
            for p in s.predicates:
                visit(p, None if base is None else base + names[:i])

    visit(expr, at)
    return out


# ---------------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------------


def evaluate(expr: Expr | str, ctx: Context) -> Any:
    try:
        return _eval(parse(expr) if isinstance(expr, str) else expr, ctx)
    except lib.UnsupportedPattern as exc:
        raise EvalError(f"The form's logic uses a regular expression with {exc}, which only Java can run.") from None
    except FunctionError as exc:
        raise EvalError(str(exc)) from None


def _eval(e: Expr, ctx: Context) -> Any:
    kind = e.kind
    if kind == "path":
        return _path(e, ctx)
    if kind in ("num", "str"):
        return e.value
    if kind == "fn":
        lazy = _LAZY.get(e.value)
        if lazy is not None:
            return lazy(e.args, ctx)
        return _CALLS[e.value](ctx, *[_eval(a, ctx) for a in e.args])
    if kind == "neg":
        return -to_number(_eval(e.args[0], ctx))
    if kind == "once":
        if id(e) not in ctx.once:
            ctx.once[id(e)] = _eval(e.args[0], ctx)
        return ctx.once[id(e)]
    return _operator(e.value, e.args[0], e.args[1], ctx)


def _operator(op: str, left: Expr, right: Expr, ctx: Context) -> Any:
    if op == "or":
        return to_bool(_eval(left, ctx)) or to_bool(_eval(right, ctx))
    if op == "and":
        return to_bool(_eval(left, ctx)) and to_bool(_eval(right, ctx))
    a, b = _eval(left, ctx), _eval(right, ctx)
    if op == "=":
        return equal(a, b)
    if op == "!=":
        return not equal(a, b)
    x, y = to_number(a), to_number(b)
    if op == "<":
        return x < y
    if op == "<=":
        return x <= y
    if op == ">":
        return x > y
    if op == ">=":
        return x >= y
    if op == "+":
        return x + y
    if op == "-":
        return x - y
    if op == "*":
        return x * y
    if op == "div":
        if y == 0:
            return math.nan if x == 0 or math.isnan(x) else math.copysign(math.inf, x) * math.copysign(1, y)
        return x / y
    # mod: the sign of the left side, as Java's %
    return math.nan if y == 0 or math.isinf(x) else math.fmod(x, y)


# -- functions that choose which of their arguments to run -------------------


def _if(args, ctx):
    return _eval(args[1] if to_bool(_eval(args[0], ctx)) else args[2], ctx)


def _cond(args, ctx):
    for i in range(0, len(args) - 1, 2):
        if to_bool(_eval(args[i], ctx)):
            return _eval(args[i + 1], ctx)
    return _eval(args[-1], ctx)


def _coalesce(args, ctx):
    for a in args[:-1]:
        v = unpack(_eval(a, ctx))
        if not (v == "" and isinstance(v, str) or isinstance(v, float) and math.isnan(v)):
            return v
    return _eval(args[-1], ctx)


_LAZY = {"if": _if, "cond": _cond, "coalesce": _coalesce}

# -- the rest ----------------------------------------------------------------


def _one_or_several(values: tuple) -> list:
    """A function of several values also takes one path to all of them."""
    return values[0].values() if len(values) == 1 and isinstance(values[0], NodeSet) else list(values)


def _needs_path(value: Any, name: str) -> NodeSet:
    if not isinstance(value, NodeSet):
        raise EvalError(f"{name}() needs a path.")
    return value


def _join(sep: str, values: list) -> str:
    return sep.join(to_string(v) for v in values)


def _join_fn(ctx, sep, *values):
    if len(values) == 1 and isinstance(values[0], (NodeSet, Sequence)):
        values = _sequence(values[0])
    return _join(to_string(sep), list(values))


def _join_chunked(ctx, sep, size, *values):
    text, size = _join("", _one_or_several(values)), lib.java_int(to_int(size))
    if size <= 0:
        if len(text) > 1 and size == 0:
            raise EvalError("join-chunked() needs a size.")
        size = -size or 1
    return to_string(sep).join(text[i : i + size] for i in range(0, len(text), size))


def _substr(ctx, text, start, end=None):
    s = to_string(text)
    if not s:
        return ""
    start = lib.java_int(to_int(start))
    end = len(s) if end is None else lib.java_int(to_int(end))
    start = start + len(s) if start < 0 else start
    end = end + len(s) if end < 0 else end
    start = min(max(0, start), end)
    return s[start:end] if 0 <= start <= end <= len(s) else ""


def _substring_before(ctx, text, sep):
    s = to_string(text)
    at = s.find(to_string(sep))
    return s[:at] if at > 0 else ""


def _substring_after(ctx, text, sep):
    s, sep = to_string(text), to_string(sep)
    at = s.find(sep)
    return s if at == -1 else s[at + len(sep) :]


def _translate(ctx, text, old, new):
    old, new = to_string(old), to_string(new)
    table: dict[int, str | None] = {}
    for a, b in zip(old, new):
        table.setdefault(ord(a), b)
    table.update({ord(c): None for c in old[len(new) :]})
    return to_string(text).translate(table)


def _replace(ctx, text, pattern, new):
    s, regex, new = to_string(text), lib.java_regex(to_string(pattern)), to_string(new)
    return regex.sub(lambda _m: new, s)


def _selected(ctx, chosen, value):
    chosen, value = unpack(chosen), unpack(value)
    if not isinstance(chosen, str) or not isinstance(value, str):
        raise EvalError("selected() needs a list of choices and one choice, both text.")
    return f" {value.strip()} " in f" {chosen} "


def _selected_at(ctx, chosen, index):
    items, i = lib.split_on_spaces(_text_only(chosen)), lib.java_int(to_int(index))
    if not 0 <= i < len(items):
        raise EvalError(f"The form's logic asks for choice {i} of a list of {len(items)}.")
    return items[i]


def _position(ctx, nodes=None):
    if nodes is not None:
        nodes = _needs_path(nodes, "position")
        if nodes.invalid or not nodes:
            raise EvalError("position() was given a path to nothing.")
        return _mult(nodes[0])
    if ctx.position != -1:
        return float(ctx.position)
    return _mult(ctx.node) if ctx.node is not None else 0.0


def _mult(item: Node | Attr) -> float:
    return float(ATTRIBUTE if isinstance(item, Attr) else item.mult)


def _extreme(pick, ctx, values):
    numbers = [to_number(v) for v in _one_or_several(values)]
    if not numbers or any(math.isnan(x) for x in numbers):
        return math.nan
    return pick(numbers)


def _checklist(ctx, least, most, *flags):
    least, most = (lib.java_int(to_number(x)) for x in (least, most))
    count = sum(to_bool(f) for f in _one_or_several(flags))
    return (least < 0 or count >= least) and (most < 0 or count <= most)


def _weighted_checklist(ctx, least, most, *rest):
    if len(rest) == 2 and all(isinstance(r, NodeSet) for r in rest):
        flags, weights = rest[0].values(), rest[1].values()
        if len(flags) != len(weights):
            raise EvalError("weighted-checklist() needs as many weights as answers.")
    else:
        flags, weights = rest[::2], rest[1::2]
    total = sum(w for f, w in [(to_bool(f), to_number(w)) for f, w in zip(flags, weights)] if f)
    return to_number(least) <= total <= to_number(most)


def _utf16(text: str) -> bytes:
    return text.encode("utf-16-be", "surrogatepass")


def _sort(ctx, items, ascending=True):
    out = sorted(lib.split_on_spaces(to_string(items)), key=_utf16, reverse=not to_bool(ascending))
    if not out:
        raise EvalError("sort() was given nothing to sort.")
    return " ".join(out)


def _sort_by(ctx, items, keys, ascending=True):
    items, keys = (lib.split_on_spaces(to_string(x)) for x in (items, keys))
    if len(items) != len(keys):
        raise EvalError("sort-by() needs two lists of the same length.")
    if not items:
        raise EvalError("sort-by() was given nothing to sort.")
    pairs = sorted(zip(keys, items), key=lambda p: (_utf16(p[0]), _utf16(p[1])), reverse=not to_bool(ascending))
    return " ".join(item for _, item in pairs)


def _index_of(ctx, items, wanted):
    wanted = to_string(wanted)
    for i, item in enumerate(_sequence(items)):
        if isinstance(item, str) and item == wanted:
            return float(i)
    return ""


def _format_date(ctx, value, fmt):
    d = _as_date(value, ctx.tz)
    return "" if d is None else lib.format_date(d, to_string(fmt))


def _format_date_for_calendar(ctx, value, calendar, fmt=None):
    fmt, d = None if fmt is None else to_string(fmt), _as_date(value, ctx.tz)
    if d is None:
        return ""
    return lib.format_date_for_calendar(d, None if isinstance(calendar, NodeSet) else calendar, fmt)


def _distance(ctx, a, b):
    a, b = _text_only(a), _text_only(b)
    return lib.distance(a, b) if a and b else -1.0


def _polygon(run):
    def call(ctx, point, polygon):
        point, polygon = _text_only(point), _text_only(polygon)
        if not point or not polygon:
            raise EvalError("The form's logic needs a point and a polygon.")
        return run(point, polygon)

    return call


def _json_encode(value: Any) -> str:
    value = unpack(value)
    if isinstance(value, Json):
        return str(value)
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return lib.json_number(value)
    return lib.json_quote(to_string(value))


def _json_object(ctx, *pairs):
    entries = {to_string(k): _json_encode(v) for k, v in zip(pairs[::2], pairs[1::2])}
    return Json("{" + ",".join(f"{lib.json_quote(k)}:{v}" for k, v in entries.items()) + "}")


def _json_array(ctx, *values):
    items = [v for value in values for v in (value.values() if isinstance(value, NodeSet) else [value])]
    return Json("[" + ",".join(map(_json_encode, items)) + "]")


def _json_stringify(ctx, value):
    if not isinstance(value, Json):
        raise EvalError("json-stringify() needs the result of json-object() or json-array().")
    return "".join(value)


def _uuid(ctx, length=None):
    if length is None:
        return ctx.uuid()
    size = max(0, lib.java_int(to_int(length)))
    if size > 10_000:
        raise EvalError("uuid() was asked for too long an id.")
    return "".join("0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"[int(ctx.random() * 36)] for _ in range(size))


def _here(ctx):
    return ctx.here


def _itext(ctx, text_id):
    return ctx.itext(to_string(text_id)) if ctx.itext else f"[itext:{to_string(text_id)}]"


def _choice_name(ctx, value, path):
    return ctx.choice_name(to_string(value), to_string(path), ctx) if ctx.choice_name else ""


def _power(a: float, b: float) -> float:
    if math.isnan(b) or (abs(a) == 1 and math.isinf(b)):
        return math.nan
    try:
        out = math.pow(a, b)
    except ValueError:  # a negative number to a part power, or 0 to a negative one
        return math.nan if a < 0 else math.inf
    except OverflowError:
        return -math.inf if a < 0 and math.fmod(b, 2) in (1.0, -1.0) else math.inf
    return out


def _math(run, below_domain=math.nan):
    """A one-number function that gives NaN (not an error) where it has no value."""

    def call(ctx, value):
        try:
            return float(run(to_double(value)))
        except ValueError:
            return below_domain
        except OverflowError:
            return math.inf

    return call


def _whole(run):
    return _math(lambda x: x if math.isnan(x) or math.isinf(x) else math.copysign(run(x), run(x) or x))


def _log(run):
    return _math(lambda x: -math.inf if x == 0 else run(x))


_CALLS: dict[str, Callable] = {
    "true": lambda ctx: True,
    "false": lambda ctx: False,
    "not": lambda ctx, v: not to_bool(v),
    "boolean": lambda ctx, v: to_bool(v),
    "boolean-from-string": lambda ctx, v: to_string(v) == "1" or to_string(v).lower() == "true",
    "number": lambda ctx, v: to_number(v),
    "int": lambda ctx, v: to_int(v),
    "double": lambda ctx, v: to_double(v),
    "string": lambda ctx, v: to_string(v),
    "date": lambda ctx, v: to_date(v, ctx.tz),
    "today": lambda ctx: lib.midnight(ctx.now.astimezone(ctx.tz)),
    "now": lambda ctx: lib.to_millis(ctx.now.astimezone(ctx.tz)),
    "format-date": _format_date,
    "format-date-for-calendar": _format_date_for_calendar,
    "selected": _selected,
    "is-selected": _selected,
    "count-selected": lambda ctx, v: float(len(lib.split_on_spaces(_text_only(v)))),
    "selected-at": _selected_at,
    "position": _position,
    "count": lambda ctx, v: float(len(_needs_path(v, "count"))),
    "sum": lambda ctx, v: _sum(_needs_path(v, "sum").values()),
    "max": lambda ctx, *v: _extreme(max, ctx, v),
    "min": lambda ctx, *v: _extreme(min, ctx, v),
    "concat": lambda ctx, *v: _join("", _one_or_several(v)),
    "join": _join_fn,
    "join-chunked": _join_chunked,
    "substr": _substr,
    "substring-before": _substring_before,
    "substring-after": _substring_after,
    "string-length": lambda ctx, v: len(_utf16(to_string(v))) / 2,
    "upper-case": lambda ctx, v: to_string(v).upper(),
    "lower-case": lambda ctx, v: to_string(v).lower(),
    "contains": lambda ctx, a, b: to_string(b) in to_string(a),
    "starts-with": lambda ctx, a, b: to_string(a).startswith(to_string(b)),
    "ends-with": lambda ctx, a, b: to_string(a).endswith(to_string(b)),
    "translate": _translate,
    "replace": _replace,
    "regex": lambda ctx, a, b: lib.java_regex(to_string(b)).search(to_string(a)) is not None,
    "checklist": _checklist,
    "weighted-checklist": _weighted_checklist,
    "depend": lambda ctx, v, *_: v,
    "random": lambda ctx: ctx.random(),
    "uuid": _uuid,
    "sleep": lambda ctx, millis, v: v,  # the wait changes nothing that is saved
    "pow": lambda ctx, a, b: _power(to_double(a), to_double(b)),
    "abs": _math(abs),
    "ceiling": _whole(math.ceil),
    "floor": _whole(math.floor),
    "round": lambda ctx, v: _whole(math.floor)(ctx, to_double(v) + 0.5),
    "log": _log(math.log),
    "log10": _log(math.log10),
    "exp": _math(math.exp),
    "sqrt": _math(math.sqrt),
    "pi": lambda ctx: math.pi,
    "sin": _math(math.sin),
    "cos": _math(math.cos),
    "tan": _math(math.tan),
    "asin": _math(math.asin),
    "acos": _math(math.acos),
    "atan": _math(math.atan),
    "atan2": lambda ctx, a, b: math.atan2(to_double(a), to_double(b)),
    "distance": _distance,
    "closest-point-on-polygon": _polygon(lib.closest_point_on_polygon),
    "is-point-inside-polygon": _polygon(lib.is_point_inside_polygon),
    "id-compress": lambda ctx, n, growth, lead, body, size: lib.compress_id(
        lib.java_int(to_int(n)), to_string(growth), to_string(lead), to_string(body), lib.java_int(to_int(size))),
    "checksum": lambda ctx, a, b: lib.checksum(to_string(a), to_string(b)),
    "encrypt-string": lambda ctx, *v: lib.encrypt_string(*map(to_string, v)),
    "decrypt-string": lambda ctx, *v: lib.decrypt_string(*map(to_string, v)),
    "sort": _sort,
    "sort-by": _sort_by,
    "distinct-values": lambda ctx, v: Sequence(dict.fromkeys(to_string(x) for x in _sequence(v))),
    "index-of": _index_of,
    "json-property": lambda ctx, a, b: lib.json_property(to_string(a), to_string(b)),
    "json-object": _json_object,
    "json-array": _json_array,
    "json-stringify": _json_stringify,
    "jr:itext": _itext,
    "jr:choice-name": _choice_name,
    "here": _here,
}  # fmt: skip


def _sum(values: list) -> float:
    total = 0.0
    for v in values:
        total += to_number(v)
    return total
