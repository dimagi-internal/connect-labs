"""A strict XPath 1.0 subset with CommCare's (JavaRosa's) semantics, for the direct submission path.

Formplayer runs a form's logic in commcore's XPath engine. When labs builds a submission itself
(`direct.py`, no Formplayer), it has to run the same logic, so it parses every expression of a
form here and **refuses the form** if any expression uses something this module does not
implement exactly (`Unsupported`). Nothing is approximated: an unknown function, an axis, ``//``,
``|``, a wildcard or a secondary instance other than ``casedb`` / ``commcaresession`` stops the
form being eligible for direct submission (`contract.compile_xform`).

Values follow JavaRosa (``org.javarosa.xpath``):

* a node-set is unpacked to its single node's typed value (a date-typed node is a `date`, an
  int/decimal one a number, everything else a string); an empty set is ``""``;
* ``=`` / ``!=``: booleans if either side is one, else numbers if either side is one, else
  dates if either side is one, else strings;
* ``<`` ``<=`` ``>`` ``>=`` and arithmetic: both sides as numbers (a date is days since
  1970-01-01; a string that is a number is that number, one that is a date is its days, anything
  else NaN);
* a number prints without a trailing ``.0`` when it is whole; a date prints ``YYYY-MM-DD``.

Node-sets over the form's own instance skip non-relevant nodes, as commcore does (seen in the
differential fixtures: ``count()`` of a non-relevant question is 0).
"""

from __future__ import annotations

import math
import re
import uuid as uuidlib
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any

EPOCH = date(1970, 1, 1)


class Unsupported(ValueError):
    """An expression uses something this evaluator does not implement exactly."""


class EvalError(ValueError):
    """An expression failed at run time (JavaRosa raises the same: e.g. a multi-node unpack)."""


# ---------------------------------------------------------------------------
# The tree expressions run over
# ---------------------------------------------------------------------------


@dataclass(eq=False)
class Node:
    """An element: namespace URI + local name, attributes, children or text."""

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

    def add(self, child: Node) -> Node:
        child.parent = self
        self.children.append(child)
        return child

    def child(self, name: str) -> Node | None:
        return next((c for c in self.children if c.name == name), None)

    def path(self) -> str:
        parts, node = [], self
        while node is not None and node.name:
            parts.append(node.name)
            node = node.parent
        return "/" + "/".join(reversed(parts))


@dataclass(frozen=True, eq=False)
class Attr:
    node: Node
    name: str

    @property
    def relevant(self) -> bool:
        return self.node.relevant


def document(root: Node) -> Node:
    """A document node over `root` (so ``instance('x')/root/...`` and ``/data/...`` both work)."""
    doc = Node(name="")
    doc.add(root)
    return doc


# ---------------------------------------------------------------------------
# Typed values
# ---------------------------------------------------------------------------


DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def parse_date(text: str) -> date | None:
    text = (text or "").strip()
    if DATE_RE.match(text[:10]) and (len(text) == 10 or text[10] in "T "):
        try:
            return date.fromisoformat(text[:10])
        except ValueError:
            return None
    return None


def node_value(item: Node | Attr) -> Any:
    """A node's value as JavaRosa holds it: typed by the node's bind."""
    if isinstance(item, Attr):
        return item.node.attrs.get(item.name, "")
    text = item.text
    if item.children:
        return "".join(_all_text(item))
    if text == "":
        return ""
    if item.dtype == "xsd:date":
        d = parse_date(text)
        return d if d is not None else text
    if item.dtype in ("xsd:int", "xsd:integer", "xsd:long", "xsd:decimal", "xsd:double"):
        try:
            return float(text)
        except ValueError:
            return text
    return text


def _all_text(node: Node):
    if node.children:
        for c in node.children:
            yield from _all_text(c)
    else:
        yield node.text


def unpack(value: Any) -> Any:
    if isinstance(value, list):
        if not value:
            return ""
        if len(value) > 1:
            raise EvalError("An expression expected one value but found several.")
        return node_value(value[0])
    return value


def to_number(value: Any) -> float:
    value = unpack(value)
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, datetime):
        return (value - datetime(1970, 1, 1, tzinfo=value.tzinfo)).total_seconds() / 86400
    if isinstance(value, date):
        return float((value - EPOCH).days)
    text = str(value).strip()
    if not text:
        return math.nan
    try:
        return float(text)
    except ValueError:
        d = parse_date(text)
        return float((d - EPOCH).days) if d and len(text) == 10 else math.nan


def to_bool(value: Any) -> bool:
    if isinstance(value, list):
        if not value:
            return False
        value = unpack(value)
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return not (value == 0 or math.isnan(value))
    if isinstance(value, date):
        return True
    return len(str(value)) > 0


def to_string(value: Any) -> str:
    value = unpack(value)
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        if math.isnan(value):
            return "NaN"
        if math.isinf(value):
            return "Infinity" if value > 0 else "-Infinity"
        return str(int(value)) if value == int(value) else repr(value)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, datetime):
        return format_datetime(value)
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def to_date(value: Any) -> date | None:
    value = unpack(value)
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return None if math.isnan(value) else EPOCH + timedelta(days=int(math.floor(value)))
    return parse_date(str(value))


def format_datetime(value: datetime) -> str:
    value = value.astimezone(timezone.utc)
    return value.strftime("%Y-%m-%dT%H:%M:%S.") + f"{value.microsecond // 1000:03d}Z"


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------

TOKEN_RE = re.compile(
    r"""\s*(?:
      (?P<num>\d+(?:\.\d*)?|\.\d+)
    | (?P<str>'[^']*'|"[^"]*")
    | (?P<op>//|\.\.|!=|<=|>=|::|[/\[\]()@,.=<>+\-*|$])
    | (?P<name>[A-Za-z_][\w.\-]*(?::[A-Za-z_][\w.\-]*)?)
    )""",
    re.VERBOSE,
)

#: Functions implemented exactly, with their argument counts (min, max; None = any).
FUNCTIONS: dict[str, tuple[int, int | None]] = {
    "true": (0, 0),
    "false": (0, 0),
    "not": (1, 1),
    "boolean": (1, 1),
    "string": (1, 1),
    "number": (1, 1),
    "int": (1, 1),
    "round": (1, 1),
    "count": (1, 1),
    "sum": (1, 1),
    "concat": (0, None),
    "if": (3, 3),
    "coalesce": (2, 2),
    "string-length": (1, 1),
    "normalize-space": (1, 1),
    "contains": (2, 2),
    "starts-with": (2, 2),
    "ends-with": (2, 2),
    "substr": (2, 3),
    "selected": (2, 2),
    "count-selected": (1, 1),
    "regex": (2, 2),
    "replace": (3, 3),
    "today": (0, 0),
    "now": (0, 0),
    "uuid": (0, 0),
    "date": (1, 1),
    "instance": (1, 1),
    "current": (0, 0),
}

INSTANCES = ("casedb", "commcaresession")


@dataclass(frozen=True)
class Expr:
    kind: str  # num str fn op neg path
    value: Any = None
    args: tuple = ()


@dataclass(frozen=True)
class Step:
    kind: str  # self parent child attr
    name: str = ""
    predicates: tuple = ()


def tokenize(text: str) -> list[tuple[str, str]]:
    out, pos = [], 0
    text = text.strip()
    while pos < len(text):
        m = TOKEN_RE.match(text, pos)
        if not m or m.end() == pos:
            raise Unsupported(f"Can't read the expression near {text[pos:pos + 20]!r}.")
        pos = m.end()
        kind = m.lastgroup
        out.append((kind, m.group(kind)))
    return out


class _Parser:
    def __init__(self, text: str):
        self.text = text
        self.toks = tokenize(text)
        self.i = 0

    def peek(self, k: int = 0):
        j = self.i + k
        return self.toks[j] if j < len(self.toks) else (None, None)

    def take(self, value: str | None = None):
        tok = self.peek()
        if value is not None and tok[1] != value:
            raise Unsupported(f"Expected {value!r} in {self.text!r}.")
        self.i += 1
        return tok

    def parse(self) -> Expr:
        e = self.expr_or()
        if self.i != len(self.toks):
            raise Unsupported(f"Unexpected {self.peek()[1]!r} in {self.text!r}.")
        return e

    def _binary(self, sub, ops):
        left = sub()
        while self.peek()[1] in ops and self.peek()[0] in ("op", "name"):
            op = self.take()[1]
            left = Expr("op", op, (left, sub()))
        return left

    def expr_or(self):
        return self._binary(self.expr_and, ("or",))

    def expr_and(self):
        return self._binary(self.expr_eq, ("and",))

    def expr_eq(self):
        return self._binary(self.expr_rel, ("=", "!="))

    def expr_rel(self):
        return self._binary(self.expr_add, ("<", "<=", ">", ">="))

    def expr_add(self):
        return self._binary(self.expr_mul, ("+", "-"))

    def expr_mul(self):
        return self._binary(self.expr_unary, ("*", "div", "mod"))

    def expr_unary(self):
        if self.peek()[1] == "-":
            self.take()
            return Expr("neg", None, (self.expr_unary(),))
        return self.expr_path()

    def expr_path(self):
        kind, val = self.peek()
        if val in ("//", "|", "::", "$") or (kind == "op" and val == "*"):
            raise Unsupported(f"{val!r} isn't supported (in {self.text!r}).")
        if val == "/":
            self.take()
            steps = self.steps() if self._step_start() else ()
            return Expr("path", ("root", None), tuple(steps))
        if kind in ("num", "str") or val == "(" or (kind == "name" and self.peek(1)[1] == "("):
            primary = self.primary()
            preds = self.predicates()
            steps = ()
            if self.peek()[1] == "/":
                self.take()
                steps = self.steps()
            elif self.peek()[1] == "//":
                raise Unsupported(f"'//' isn't supported (in {self.text!r}).")
            if not preds and not steps:
                return primary
            if preds:
                raise Unsupported(f"A predicate on a function result isn't supported (in {self.text!r}).")
            return Expr("path", ("expr", primary), tuple(steps))
        if self._step_start():
            return Expr("path", ("context", None), tuple(self.steps()))
        raise Unsupported(f"Unexpected {val!r} in {self.text!r}.")

    def _step_start(self) -> bool:
        kind, val = self.peek()
        return val in (".", "..", "@") or (kind == "name" and val not in ("and", "or", "div", "mod"))

    def steps(self) -> list[Step]:
        out = [self.step()]
        while self.peek()[1] == "/":
            self.take()
            out.append(self.step())
        if self.peek()[1] == "//":
            raise Unsupported(f"'//' isn't supported (in {self.text!r}).")
        return out

    def step(self) -> Step:
        kind, val = self.peek()
        if val == ".":
            self.take()
            return Step("self")
        if val == "..":
            self.take()
            return Step("parent")
        if val == "@":
            self.take()
            k, name = self.take()
            if k != "name":
                raise Unsupported(f"An attribute name is needed (in {self.text!r}).")
            return Step("attr", name.split(":")[-1])
        if kind == "name":
            self.take()
            if self.peek()[1] == "::":
                raise Unsupported(f"Axes aren't supported (in {self.text!r}).")
            return Step("child", name_local(val), tuple(self.predicates()))
        raise Unsupported(f"Unexpected {val!r} in a path (in {self.text!r}).")

    def predicates(self) -> list[Expr]:
        out = []
        while self.peek()[1] == "[":
            self.take()
            out.append(self.expr_or())
            self.take("]")
        return out

    def primary(self) -> Expr:
        kind, val = self.take()
        if kind == "num":
            return Expr("num", float(val))
        if kind == "str":
            return Expr("str", val[1:-1])
        if val == "(":
            e = self.expr_or()
            self.take(")")
            return e
        # A function call.
        name = val
        if name not in FUNCTIONS:
            raise Unsupported(f"The function {name}() isn't supported (in {self.text!r}).")
        self.take("(")
        args = []
        if self.peek()[1] != ")":
            args.append(self.expr_or())
            while self.peek()[1] == ",":
                self.take()
                args.append(self.expr_or())
        self.take(")")
        lo, hi = FUNCTIONS[name]
        if len(args) < lo or (hi is not None and len(args) > hi):
            raise Unsupported(f"{name}() takes {lo}{'' if hi == lo else '+'} arguments (in {self.text!r}).")
        if name == "instance":
            if args[0].kind != "str" or args[0].value not in INSTANCES:
                raise Unsupported(
                    f"Only instance('casedb') and instance('commcaresession') are supported (in {self.text!r})."
                )
        if name in ("regex", "replace") and args[1].kind == "str":
            _compile_regex(args[1].value)
        return Expr("fn", name, tuple(args))


def name_local(qname: str) -> str:
    return qname.split(":")[-1]


_PARSED: dict[str, Expr] = {}


def parse(text: str) -> Expr:
    """Parse `text`, or raise `Unsupported`. Parsed expressions are kept (they are immutable)."""
    if text not in _PARSED:
        _PARSED[text] = _Parser(text).parse()
    return _PARSED[text]


def references(expr: Expr) -> set[str]:
    """Absolute main-instance paths an expression reads (``/data/x``), for dependency order."""
    out: set[str] = set()

    def walk(e):
        if isinstance(e, Expr):
            if e.kind == "path" and e.value[0] == "root":
                out.add("/" + "/".join(s.name for s in e.args if s.kind == "child"))
            for a in e.args:
                walk(a)
            if e.kind == "path" and e.value[0] == "expr":
                walk(e.value[1])
        elif isinstance(e, Step):
            for p in e.predicates:
                walk(p)

    walk(expr)
    return out


# ---------------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------------


@dataclass
class Context:
    """Where an expression runs: the main instance, the secondary instances, the clock, the node."""

    main: Node  # document node of the form's instance
    instances: dict[str, Node]  # instance id -> document node
    now: datetime
    tz: timezone = timezone.utc
    node: Node | Attr | None = None
    uuid: Callable[[], str] = field(default=lambda: str(uuidlib.uuid4()))


_REGEX_CACHE: dict[str, re.Pattern] = {}


def _compile_regex(pattern: str) -> re.Pattern:
    """Java regex → Python. Only constructs that mean the same in both are accepted."""
    if pattern in _REGEX_CACHE:
        return _REGEX_CACHE[pattern]
    if re.search(r"\\[pPQEGZz]|\(\?[<!=]|\(\?[a-zA-Z]|\[\[|&&|\\[0-9]", pattern):
        raise Unsupported(f"The regular expression {pattern!r} uses a construct Java and Python read differently.")
    try:
        compiled = re.compile(pattern)
    except re.error as exc:
        raise Unsupported(f"The regular expression {pattern!r} isn't valid: {exc}") from None
    _REGEX_CACHE[pattern] = compiled
    return compiled


def evaluate(expr: Expr | str, ctx: Context) -> Any:
    if isinstance(expr, str):
        expr = parse(expr)
    return _eval(expr, ctx)


def _eval(e: Expr, ctx: Context) -> Any:
    k = e.kind
    if k == "num":
        return e.value
    if k == "str":
        return e.value
    if k == "neg":
        return -to_number(_eval(e.args[0], ctx))
    if k == "op":
        return _op(e.value, e.args[0], e.args[1], ctx)
    if k == "fn":
        return _fn(e.value, e.args, ctx)
    if k == "path":
        return _path(e, ctx)
    raise EvalError(f"Unknown expression {k}")


def _cmp_eq(a: Any, b: Any) -> bool:
    a, b = unpack(a), unpack(b)
    if isinstance(a, bool) or isinstance(b, bool):
        return to_bool(a) == to_bool(b)
    if isinstance(a, (int, float)) or isinstance(b, (int, float)):
        x, y = to_number(a), to_number(b)
        return x == y
    if isinstance(a, date) or isinstance(b, date):
        return to_number(a) == to_number(b)
    return to_string(a) == to_string(b)


def _op(op: str, left: Expr, right: Expr, ctx: Context) -> Any:
    if op == "or":
        return to_bool(_eval(left, ctx)) or to_bool(_eval(right, ctx))
    if op == "and":
        return to_bool(_eval(left, ctx)) and to_bool(_eval(right, ctx))
    a, b = _eval(left, ctx), _eval(right, ctx)
    if op == "=":
        return _cmp_eq(a, b)
    if op == "!=":
        return not _cmp_eq(a, b)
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
            return math.nan if x == 0 or math.isnan(x) else math.copysign(math.inf, x)
        return x / y
    if op == "mod":
        if y == 0:
            return math.nan
        return math.fmod(x, y)
    raise EvalError(f"Unknown operator {op}")


def _nodes(value: Any, what: str) -> list:
    if not isinstance(value, list):
        raise EvalError(f"{what} needs a path, not a value.")
    return value


def _fn(name: str, args: tuple, ctx: Context) -> Any:
    ev = lambda i: _eval(args[i], ctx)  # noqa: E731
    if name == "true":
        return True
    if name == "false":
        return False
    if name == "not":
        return not to_bool(ev(0))
    if name == "boolean":
        return to_bool(ev(0))
    if name == "string":
        return to_string(ev(0))
    if name == "number":
        return to_number(ev(0))
    if name == "int":
        x = to_number(ev(0))
        return x if math.isnan(x) or math.isinf(x) else float(math.trunc(x))
    if name == "round":
        x = to_number(ev(0))
        return x if math.isnan(x) or math.isinf(x) else float(math.floor(x + 0.5))
    if name == "count":
        return float(len(_nodes(ev(0), "count()")))
    if name == "sum":
        return float(sum(to_number([n]) for n in _nodes(ev(0), "sum()")))
    if name == "concat":
        return "".join(to_string(_eval(a, ctx)) for a in args)
    if name == "if":
        return _eval(args[1], ctx) if to_bool(ev(0)) else _eval(args[2], ctx)
    if name == "coalesce":
        first = to_string(ev(0))
        return first if first != "" else to_string(ev(1))
    if name == "string-length":
        return float(len(to_string(ev(0))))
    if name == "normalize-space":
        return " ".join(to_string(ev(0)).split())
    if name == "contains":
        return to_string(ev(1)) in to_string(ev(0))
    if name == "starts-with":
        return to_string(ev(0)).startswith(to_string(ev(1)))
    if name == "ends-with":
        return to_string(ev(0)).endswith(to_string(ev(1)))
    if name == "substr":
        s = to_string(ev(0))
        start = int(to_number(ev(1)))
        end = int(to_number(ev(2))) if len(args) > 2 else len(s)
        return s[max(start, 0) : max(min(end, len(s)), 0)]
    if name == "selected":
        return to_string(ev(1)).strip() in to_string(ev(0)).split()
    if name == "count-selected":
        return float(len(to_string(ev(0)).split()))
    if name == "regex":
        return _compile_regex(to_string(ev(1))).search(to_string(ev(0))) is not None
    if name == "replace":
        pattern = _compile_regex(to_string(ev(1)))
        repl = to_string(ev(2))
        if "\\" in repl or "$" in repl:
            raise EvalError("replace() with group references isn't supported.")
        return pattern.sub(lambda _m: repl, to_string(ev(0)))
    if name == "today":
        return ctx.now.astimezone(ctx.tz).date()
    if name == "now":
        return ctx.now
    if name == "uuid":
        return ctx.uuid()
    if name == "date":
        d = to_date(ev(0))
        if d is None:
            raise EvalError("date() was given something that isn't a date.")
        return d
    if name == "instance":
        doc = ctx.instances.get(_eval(args[0], ctx))
        return [doc] if doc is not None else []
    if name == "current":
        return [ctx.node] if ctx.node is not None else []
    raise EvalError(f"Unknown function {name}")


def _path(e: Expr, ctx: Context) -> list:
    origin, arg = e.value
    if origin == "root":
        current = [ctx.main]
    elif origin == "context":
        current = [ctx.node] if ctx.node is not None else []
    else:
        current = _nodes(_eval(arg, ctx), "A path")
    for step in e.args:
        nxt: list = []
        for item in current:
            if step.kind == "self":
                nxt.append(item)
            elif step.kind == "parent":
                parent = item.node if isinstance(item, Attr) else item.parent
                if parent is not None:
                    nxt.append(parent)
            elif step.kind == "attr":
                if isinstance(item, Node) and step.name in item.attrs:
                    nxt.append(Attr(item, step.name))
            else:
                if isinstance(item, Node):
                    nxt.extend(c for c in item.children if c.name == step.name and c.relevant)
        for pred in step.predicates if step.kind == "child" else ():
            kept = []
            for pos, item in enumerate(nxt, start=1):
                sub = Context(ctx.main, ctx.instances, ctx.now, ctx.tz, item, ctx.uuid)
                v = _eval(pred, sub)
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    if to_number(v) == pos:
                        kept.append(item)
                elif to_bool(v):
                    kept.append(item)
            nxt = kept
        # Keep document order and drop duplicates (a parent reached twice).
        seen, current = set(), []
        for item in nxt:
            key = (id(item.node), item.name) if isinstance(item, Attr) else id(item)
            if key not in seen:
                seen.add(key)
                current.append(item)
    return current
