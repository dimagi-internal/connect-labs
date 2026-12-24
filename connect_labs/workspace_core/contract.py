"""A form's submission contract: what may be submitted, compiled from the app's own XForm.

`direct.py` builds a submission without Formplayer. What makes that safe is that nothing describes
the form by hand: this module **compiles the released XForm** (the same file Formplayer would run,
read from the build by id) into a `Contract`, and every submission is produced by running the form's
own logic over the answers (`form.py`):

* the instance: element order, namespaces, attributes, starting values, each repeat's template;
* each bind: type, ``required``, ``constraint`` (and its message), ``relevant``, ``calculate``,
  ``readonly``;
* the actions: ``setvalue`` when the form opens, when a repeat gains an entry, when an answer
  changes and when the form is saved;
* the body: which nodes a person may answer, the choices a question has, and the repeats.

Case blocks (create / update / close / index) and Connect's ``deliver`` block are ordinary nodes
with binds, so they come out of the same evaluation, exactly as commcare-core makes them.

`compile_xform` **fails closed**: what it can't run exactly is listed in ``Contract.unsupported``
and `direct.py` refuses such a form.
"""

from __future__ import annotations

import hashlib
import re
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from . import files, values, xpath

NS_XFORMS = "http://www.w3.org/2002/xforms"
NS_HTML = "http://www.w3.org/1999/xhtml"
NS_JR = "http://openrosa.org/javarosa"
NS_CASE = "http://commcarehq.org/case/transaction/v2"
NS_CONNECT = "http://commcareconnect.com/data/v1/learn"
NS_ORX = "http://openrosa.org/jr/xforms"

QUESTIONS = {"input", "secret", "select", "select1", "textarea", "trigger", "upload", "range", "rank"}
#: Inside a control, but nothing to answer.
CAPTIONS = {"label", "hint", "help", "alert", "constraint", "output"}
#: The bind attributes that change a submission. commcare-core reads ``preload`` and does nothing with it.
BIND_ATTRIBUTES = {
    "id", "nodeset", "ref", "type", "required", "constraint", "relevant", "calculate", "readonly", "constraintMsg",
    "requiredMsg", "preload", "preloadParams",
}  # fmt: skip
EVENTS = {"xforms-ready", "xforms-revalidate", "xforms-value-changed", "jr-insert"}
#: The instances the server fills for a form, and where each comes from.
CASEDB, SESSION = "jr://instance/casedb", "jr://instance/session"
#: What a form can read from outside itself: the cases, the session, and what restore sends a device
#: (lookup tables, locations, groups, products, reports, stock).
OUTSIDE = re.compile(
    r"jr://(instance/(casedb|session|ledgerdb|(selected-entities|remote|search-input)(/.+)?)|fixture/.+)"
)

Names = tuple[str, ...]  # a place in the form, from the root: ("data", "visits", "@id")


class ContractError(ValueError):
    """A payload the contract refuses: ``errors`` is ``{question: why}``; a question inside a repeat
    is ``visits[0].date``, counting entries from 0 as the answers do."""

    def __init__(self, errors: dict[str, str], message: str = "Some answers need attention; nothing was sent."):
        super().__init__(message)
        self.errors = errors
        self.message = message


def _local(tag: str) -> tuple[str, str]:
    if tag.startswith("{"):
        ns, _, name = tag[1:].partition("}")
        return ns, name
    return "", tag


def _child_text(el: ET.Element, name: str) -> str:
    return next(((c.text or "").strip() for c in el if _local(c.tag)[1] == name), "")


def path_text(names: Names) -> str:
    return "/" + "/".join(names)


@dataclass
class Bind:
    names: Names
    kind: str = ""
    #: The bind's own path when it filters (``/data/r[@id = 'a']/v``): it holds for those nodes only.
    where: xpath.Path | None = None
    required: xpath.Expr | None = None
    constraint: xpath.Expr | None = None
    constraint_msg: str = ""
    required_msg: str = ""
    relevant: xpath.Expr | None = None
    calculate: xpath.Expr | None = None
    readonly: xpath.Expr | None = None


@dataclass
class Action:
    """A ``setvalue``: `target` is a path, which may filter (``/data/r[@id = 'x']/v``). Or a ``send``: its
    value is what a web address answers."""

    target: xpath.Path
    names: Names
    value: xpath.Expr
    address: str = ""  # a send's
    sends: Names = ()  # the place whose children go with it, each as a parameter


@dataclass
class Itemset:
    """Choices read from data: `nodes` finds them, the rest are read from each one."""

    nodes: xpath.Path
    label: xpath.Expr
    value: xpath.Expr | None
    sort: xpath.Expr | None = None
    copy: Names | None = None  # <copy>: a chosen item is copied here, not just named


@dataclass(eq=False)
class Question:
    """One question a person answers. `id` is what the answers call it: its node's name, or its path
    from the repeat (or form) it is in when two questions there have that name."""

    names: Names
    control: str
    kind: str
    label: str
    groups: tuple[Names, ...] = ()  # the groups around it, which hide it when they aren't relevant
    options: list[tuple[str, str]] = field(default_factory=list)
    itemset: Itemset | None = None
    changed: list[Action] = field(default_factory=list)
    constraint_msg: str = ""
    takes: tuple[str, ...] = ()  # an upload's file extensions
    span: tuple[str, str] = ("", "")  # a range's start and end
    also: list[Question] = field(default_factory=list)  # other controls on the same node
    id: str = ""

    @property
    def path(self) -> str:
        return path_text(self.names)


@dataclass(eq=False)
class Scope:
    """Where answers are given: the form, or one entry of a repeat. `items` are its questions and
    repeats in the form's order; `keys` finds one by id, by path from here, or by full path."""

    names: Names
    items: list[Question | Repeat] = field(default_factory=list)
    keys: dict[str, Question | Repeat] = field(default_factory=dict)

    def walk(self) -> Iterator[Question | Repeat]:
        for item in self.items:
            yield item
            if isinstance(item, Repeat):
                yield from item.scope.walk()


@dataclass(eq=False)
class Repeat:
    names: Names
    label: str
    scope: Scope
    groups: tuple[Names, ...] = ()  # the groups around it
    count: Names | None = None  # jr:count: the node that says how many entries there are
    fixed: bool = False  # jr:noAddRemove: the entries it starts with, no more and no fewer
    keyed: bool = False  # each entry is about one thing (model iteration), named in its @id
    start: int = 0  # entries when the form opens
    also: list[Repeat] = field(default_factory=list)  # the same list, shown again elsewhere
    id: str = ""

    @property
    def path(self) -> str:
        return path_text(self.names)


@dataclass(eq=False)
class Trigger:
    """A ``calculate`` or ``relevant``, with every node that has it. Binds with the same expression
    over the same nodes are one, as in commcare-core (two ``uuid()`` give one id)."""

    kind: str  # calculate | relevant
    expr: xpath.Expr
    at: Names  # where its paths are read from
    context: Names  # the deepest place all its targets share
    reads: dict[Names, int | None]
    targets: list[Names]
    #: From this level down it runs for every entry, not only the one that changed: a filter there
    #: may look at the others.
    wide_from: int | None = None
    where: xpath.Path | None = None  # only for the nodes this finds
    down: list[Trigger] = field(default_factory=list)  # what a change to its targets sets off
    down_new: list[Trigger] = field(default_factory=list)  # the same, inside an entry just added


@dataclass
class Contract:
    xmlns: str
    name: str
    sha256: str
    skeleton: ET.Element
    binds: dict[Names, Bind]
    kinds: dict[Names, str]
    form: Scope
    repeats: list[Repeat]
    actions: dict[str, list[Action]]  # by event
    triggers: list[Trigger]  # in the order they run
    itext: dict[str, str]
    language: str
    languages: list[str]
    instances: dict[str, ET.Element | str]  # inline content, or the address it comes from
    exprs: list[xpath.Expr]
    unsupported: list[str]
    #: What reads each place in the form: run when it changes.
    readers: dict[Names, list[Trigger]] = field(default_factory=dict)
    #: Binds that hold for some of the nodes at a place.
    some: dict[Names, list[Bind]] = field(default_factory=dict)

    @property
    def eligible(self) -> bool:
        return not self.unsupported

    @property
    def questions(self) -> dict[str, Question]:
        """The form's own questions (not those inside repeats), by id."""
        return {i.id: i for i in self.form.items if isinstance(i, Question)}

    def bind(self, names: Names) -> Bind:
        return self.binds.get(names) or Bind(names, self.kinds.get(names, ""))

    def describe(self) -> dict:
        """What a UI binds to (and the docs show): questions and repeats, case operations, deliver units."""
        return {
            "xmlns": self.xmlns,
            "name": self.name,
            "contract": self.sha256[:16],
            "language": self.language,
            "languages": self.languages,
            "eligible": self.eligible,
            "unsupported": self.unsupported,
            "questions": [self._describe(i, self.form) for i in self.form.items],
            "case_operations": case_operations(self),
            "deliver_units": [
                {"id": el.get("id", ""), "name": _child_text(el, "name")}
                for el in self.skeleton.iter()
                if _local(el.tag) == (NS_CONNECT, "deliver")
            ],
        }  # fmt: skip

    def _describe(self, item: Question | Repeat, scope: Scope) -> dict:
        bind = self.bind(item.names)
        out = {"id": item.id, "type": "repeat" if isinstance(item, Repeat) else _ui_type(item), "label": item.label}
        relevant = _expr_hint(bind.relevant, scope, unset=True)
        if isinstance(item, Repeat):
            return {**out, "relevant": relevant, "entries": self._entries(item, scope),
                    "questions": [self._describe(i, item.scope) for i in item.scope.items]}  # fmt: skip
        out |= {
            "required": (
                "server"
                if any(b.required for b in self.some.get(item.names, ()))
                else _expr_hint(bind.required, scope)
            ),
            "relevant": relevant,
            "constraint_message": bind.constraint_msg or item.constraint_msg or None,
            "options": [{"value": v, "label": lbl} for v, lbl in _all_options(item)] or None,
        }
        if item.itemset is not None:
            out["options_from"] = "data"  # they depend on the data, and may on other answers
        if item.control == "upload":
            out |= {"takes": list(item.takes), "max_size": files.MAX_FILE}
        return out

    def _entries(self, repeat: Repeat, scope: Scope) -> dict:
        """How many entries a repeat has and who decides: ``user`` (add and remove), ``fixed`` (always
        `min`) or ``calculated`` (`from` names the question that sets it, if one does)."""
        if repeat.fixed:
            return {"set_by": "fixed", "min": repeat.start, "max": repeat.start, "start": repeat.start}
        if repeat.count is None:
            return {"set_by": "user", "min": 0, "max": None, "start": repeat.start}
        n = self._constant_count(repeat.count)
        if n is not None:
            return {"set_by": "fixed", "min": n, "max": n, "start": n}
        source = next((i.id for i in scope.items if i.names == repeat.count), None)
        out = {"set_by": "calculated", "min": 0, "max": None, "start": repeat.start, "from": source}
        return {**out, "key": "@id"} if repeat.keyed else out

    def _constant_count(self, names: Names) -> int | None:
        bind = self.binds.get(names)
        found = [bind.calculate] if bind and bind.calculate is not None else []
        found += [a.value for acts in self.actions.values() for a in acts if a.names == names]
        if len(found) != 1 or found[0].kind not in ("num", "str"):
            return None
        try:
            return max(0, int(float(found[0].value)))
        except ValueError:
            return None


def _all_options(q: Question) -> list[tuple[str, str]]:
    return list(dict.fromkeys(o for c in (q, *q.also) for o in c.options))


def _ui_type(q: Question) -> str:
    named = {"select1": "select", "select": "multiselect", "rank": "rank", "secret": "secret", "upload": "upload",
             "trigger": "acknowledge"}.get(q.control)  # fmt: skip
    return named or {
        "xsd:date": "date", "xsd:dateTime": "datetime", "xsd:time": "time", "xsd:int": "int", "xsd:long": "int",
        "xsd:decimal": "decimal", "xsd:boolean": "boolean", "geopoint": "geopoint", "barcode": "barcode",
    }.get(q.kind, "text")  # fmt: skip


def _expr_hint(expr: xpath.Expr | None, scope: Scope, unset: bool = False) -> Any:
    """A client-side hint for an expression: True / False for a constant, ``{"question", "equals"}``
    for ``/data/q = 'v'`` where `q` is asked beside it, else ``"server"`` (the server decides; the
    client shows the question). `unset` when the form has no such rule."""
    if expr is None:
        return unset
    if expr.kind == "fn" and expr.value in ("true", "false"):
        return expr.value == "true"
    if expr.kind == "op" and expr.value == "=":
        a, b = expr.args
        if isinstance(a, xpath.Path) and a.origin == "root" and b.kind == "str":
            q = scope.keys.get(path_text(tuple(s.name for s in a.steps)))
            if isinstance(q, Question) and not any(s.predicates or s.attr for s in a.steps):
                return {"question": q.id, "equals": b.value}
    return "server"


# ---------------------------------------------------------------------------
# Compiling
# ---------------------------------------------------------------------------


def compile_xform(xml: bytes | str, language: str | None = None) -> Contract:
    """The contract of one XForm, its texts in `language` where the form has them. Never raises
    for an unsupported feature: it lists it."""
    raw = xml.encode() if isinstance(xml, str) else xml
    if b"<!DOCTYPE" in raw[:4096].upper() or b"<!ENTITY" in raw:
        raise ValueError("A form with a DTD isn't accepted.")
    return _Compiler(raw, language).contract()


def _x(name: str) -> str:
    return f"{{{NS_XFORMS}}}{name}"


class _Compiler:
    def __init__(self, raw: bytes, language: str | None = None):
        self.sha = hashlib.sha256(raw).hexdigest()
        root = ET.fromstring(raw)
        head = root.find(f"{{{NS_HTML}}}head")
        model = head.find(_x("model")) if head is not None else None
        if model is None:
            raise ValueError("This isn't an XForm (no model).")
        self.model, self.body = model, root.find(f"{{{NS_HTML}}}body")
        self.unsupported: list[str] = []
        self.exprs: list[xpath.Expr] = []
        self.binds: dict[Names, Bind] = {}
        self.some: dict[Names, list[Bind]] = {}
        self.by_id: dict[str, Names] = {}
        #: Each relevant and calculate, in bind order, with the bind's path if that filters.
        self.logic: list[tuple[str, xpath.Expr, Names, xpath.Path | None]] = []
        self.actions: dict[str, list[Action]] = {}
        self.repeats: list[Repeat] = []
        self.instances: dict[str, ET.Element | str] = {}
        self.skeleton = self._instances()
        self.root: Names = (_local(self.skeleton.tag)[1],)
        self.places: set[Names] = set()
        self._places(self.skeleton, ())
        self.language, self.languages, self.itext = _itext(model, language)

    def no(self, what: str) -> None:
        self.unsupported.append(what)

    def expr(self, text: str | None, where: str) -> xpath.Expr | None:
        if text is None:
            return None
        try:
            found = xpath.parse(text)
        except xpath.Unsupported as exc:
            self.no(f"{where}: {exc}")
            return None
        self.exprs.append(found)
        return found

    def names(self, ref: str, base: Names, where: str, filters: bool = False) -> Names | None:
        """A binding path (``/data/x``, ``../x``) as names from the root. `filters`: it may filter, and the
        names leave that out."""
        try:
            path = xpath.parse(ref)
        except xpath.Unsupported as exc:
            self.no(f"{where}: {exc}")
            return None
        if not isinstance(path, xpath.Path) or path.origin not in ("root", "context") or path.up > len(base):
            self.no(f"{where}: {ref!r} isn't a place in the form")
        elif any(s.predicates and not filters or s.name == "*" for s in path.steps):
            self.no(f"{where}: a path that filters ({ref})")
        else:
            start = base[: len(base) - path.up] if path.origin == "context" else ()
            return start + tuple(("@" if s.attr else "") + s.name for s in path.steps)
        return None

    # -- the model -------------------------------------------------------------

    def _instances(self) -> ET.Element:
        main = None
        for inst in self.model.findall(_x("instance")):
            iid, src = inst.get("id"), inst.get("src")
            if main is None and not src and len(inst) == 1 and not iid:
                main = inst[0]
            elif not iid:
                self.no(f"an instance with no id ({src})")
            elif len(inst):
                self.instances[iid] = inst[0]
            elif OUTSIDE.fullmatch(src or ""):
                self.instances[iid] = src
            else:
                self.no(f"secondary instance {iid!r} ({src})")
        if main is None:
            raise ValueError("The form has no main instance.")
        return main

    def _places(self, el: ET.Element, at: Names) -> None:
        here = at + (_local(el.tag)[1],)
        self.places.add(here)
        for key in el.attrib:
            if _local(key)[0] != NS_JR:
                self.places.add(here + ("@" + _local(key)[1],))
        for child in el:
            self._places(child, here)

    def _message(self, text: str) -> str:
        m = re.fullmatch(r"\s*jr:itext\(\s*'([^']*)'\s*\)\s*", text)
        return self.itext.get(m.group(1), "") if m else text

    def _bind(self, b: ET.Element) -> None:
        ref = b.get("nodeset") or b.get("ref") or ""
        names = self.names(ref, self.root, f"bind {ref}", filters=True) if ref else None
        if names is None:
            if not ref:
                self.no("a bind with no nodeset")
            return
        path = path_text(names)
        for attr in b.attrib:
            ns, name = _local(attr)
            if ns in ("", NS_JR) and name not in BIND_ATTRIBUTES:
                self.no(f"{path}: bind attribute {name!r}")
        kind = values.kind(b.get("type"))
        if kind is None:
            self.no(f"{path}: type {b.get('type')!r}")
        if b.get("id"):
            self.by_id[b.get("id")] = names
        exprs = {name: self.expr(b.get(name), f"{path} {name}")
                 for name in ("required", "constraint", "relevant", "calculate", "readonly")}  # fmt: skip
        if names not in self.places:
            return  # commcare-core ignores a bind on a node the form doesn't have
        where = self._place(xpath.parse(ref))
        if any(s.predicates for s in where.steps):
            bind = Bind(names, where=where)
            self.some.setdefault(names, []).append(bind)
        else:
            where, bind = None, self.binds.setdefault(names, Bind(names))
        bind.kind = kind or bind.kind
        for name, value in exprs.items():
            if value is not None:
                setattr(bind, name, value)
                if name in ("relevant", "calculate"):
                    self.logic.append((name, value, names, where))
        bind.constraint_msg = self._message(b.get(f"{{{NS_JR}}}constraintMsg") or "") or bind.constraint_msg
        bind.required_msg = self._message(b.get(f"{{{NS_JR}}}requiredMsg") or "") or bind.required_msg

    def _place(self, path: xpath.Path) -> xpath.Path:
        """A path read from the form's root, as one from the document."""
        if path.origin != "context":
            return path
        return xpath.Path(steps=(xpath.Step(self.root[0]), *path.steps))

    def _send(self, el: ET.Element) -> tuple[str, Action] | None:
        """``<send event submission>``, with the ``<submission>`` it names."""
        event, name = el.get("event"), el.get("submission") or ""
        about = next((s for s in self.model.findall(_x("submission")) if s.get("id") == name), None)
        if event not in EVENTS or about is None:
            self.no(f"send on event {event!r} (submission {name!r})")
            return None
        how = {k: about.get(k) for k in ("method", "replace", "mode")}
        places = []
        for ref in (about.get("targetref") or "", about.get("ref") or ""):
            path = self.expr(ref, f"submission {name}") if ref else None
            places.append(tuple(s.name for s in path.steps) if isinstance(path, xpath.Path) and path.origin == "root"
                          and not any(s.predicates or s.attr for s in path.steps) else ())  # fmt: skip
        address = about.get("resource") or ""
        if (how != {"method": "get", "replace": "text", "mode": "synchronous"}
                or not address.startswith(("http://", "https://"))
                or places[0] not in self.places or about.get("ref") and places[1] not in self.places):  # fmt: skip
            self.no(f"submission {name!r}: only a synchronous get of a web address, into a place in the form")
            return None
        target = xpath.parse(path_text(places[0]))
        return event, Action(target, places[0], xpath.Expr("str", ""), address, places[1])

    def _action(self, el: ET.Element, base: Names) -> tuple[str, Action] | None:
        event, ref = el.get("event"), el.get("ref") or ""
        if event not in EVENTS:
            self.no(f"setvalue on event {event!r} ({ref})")
            return None
        if el.get("bind"):
            names = self.by_id.get(el.get("bind"))
            target = xpath.parse(path_text(names)) if names else None
        else:
            target = self.expr(ref, f"setvalue {ref}") if ref else None
            names = None
            if isinstance(target, xpath.Path) and target.origin in ("root", "context"):
                steps = tuple(("@" if s.attr else "") + s.name for s in target.steps)
                names = steps if target.origin == "root" else self.root + steps
                target = self._place(target)
        text = el.get("value")
        value = self.expr(text, f"setvalue {ref}") if text is not None else xpath.Expr("str", el.text or "")
        if names is None or names not in self.places:
            self.no(f"setvalue on a place the form doesn't have ({ref or el.get('bind')})")
            return None
        return None if value is None else (event, Action(target, names, value))

    # -- the body ----------------------------------------------------------------

    def _controls(self, parent: ET.Element, base: Names, groups: tuple[Names, ...], scope: Scope) -> None:
        for el in parent:
            ns, name = _local(el.tag) if isinstance(el.tag, str) else ("", "")
            if name in CAPTIONS or ns not in (NS_XFORMS, "") or name in ("setvalue", "send"):
                continue  # an action on a group: commcare-core never runs it
            ref = el.get("nodeset") if name == "repeat" else el.get("ref")
            if el.get("bind"):
                names = self.by_id.get(el.get("bind"))
                if names is None:
                    self.no(f"<{name}> on an unknown bind {el.get('bind')!r}")
                    continue
            elif ref:
                names = self.names(ref, base, f"<{name}>", filters=name in ("group", "repeat"))  # it shows them all
                if names is None:
                    continue
            else:
                names = base if name == "group" else None
            if name in ("group", "repeat") and names is not None and names not in self.places:
                self.no(f"<{name}> on a place the form doesn't have ({ref})")
            elif name == "group":
                self._controls(el, names, groups + (names,), scope)
            elif name == "repeat" and names is not None:
                self._repeat(el, names, base, groups, scope)
            elif name in QUESTIONS:
                self._question(el, name, names, groups, scope)
            else:
                self.no(f"<{name}> in the form's body")

    def _repeat(self, el, names: Names, base: Names, groups, scope: Scope) -> None:
        count = el.get(f"{{{NS_JR}}}count")
        repeat = Repeat(
            names=names,
            label=_label(el, self.itext) or self._around(el),
            scope=Scope(names),
            groups=groups,
            count=self.names(count, base, f"{path_text(names)} jr:count") if count is not None else None,
            fixed=count is None and el.get(f"{{{NS_JR}}}noAddRemove") is not None,
        )
        same = next((r for r in self.repeats if r.names == names), None)
        if same is not None:  # one list, shown twice: its questions are those of both
            if repeat.count not in (None, same.count) and same.count is not None:
                self.no(f"two counts for one list ({repeat.path})")
            same.count, same.fixed = same.count or repeat.count, same.fixed and repeat.fixed
            same.also.append(repeat)
            for item in same.scope.items:  # each is asked where its own way of showing the list is
                for way in (item, *item.also):
                    way.groups = same.groups + way.groups
            return self._controls(el, names, groups, same.scope)
        self.repeats.append(repeat)
        scope.items.append(repeat)
        self._controls(el, names, (), repeat.scope)

    def _around(self, repeat: ET.Element) -> str:
        """A repeat's caption is its group's: ``<group><label/><repeat/></group>``."""
        group = next((g for g in self.body.iter(_x("group")) if repeat in list(g)), None)
        return _label(group, self.itext) if group is not None else ""

    def _question(self, el, control: str, names: Names | None, groups, scope: Scope) -> None:
        if names is None:
            if control != "trigger":  # a caption bound to nothing
                self.no(f"<{control}> with no ref")
            return
        if names not in self.places:
            self.no(f"<{control}> on a place the form doesn't have ({path_text(names)})")
            return
        if control == "trigger" and (el.get("appearance") or "") in ("", "minimal") and not self._required(names):
            return  # text on the screen: Web Apps offers nothing to press
        if names[: len(scope.names)] != scope.names or names == scope.names:
            self.no(f"a question outside its repeat ({path_text(names)})")
            return
        q = Question(
            names=names, control="input" if control == "textarea" else control, kind="", label=_label(el, self.itext),
            groups=groups, span=(el.get("start") or "", el.get("end") or ""),
        )  # fmt: skip
        if control == "upload":
            q.takes = files.accepted(el.get("mediatype") or "", "signature" in (el.get("appearance") or "").split())
        alert = next((c for c in el if _local(c.tag)[1] in ("alert", "constraint")), None)
        if alert is not None:
            q.constraint_msg = self._message(alert.get("ref") or "") or "".join(alert.itertext()).strip()
        for item in el.findall(_x("item")):
            value = (item.findtext(_x("value")) or "").strip()
            q.options.append((value, _label(item, self.itext) or value))
        itemset = el.find(_x("itemset"))
        if itemset is not None:
            q.itemset = self._itemset(itemset, names)
        for act in el:
            kind = _local(act.tag)[1]
            found = self._action(act, names) if kind == "setvalue" else self._send(act) if kind == "send" else None
            if found and found[0] == "xforms-value-changed":
                q.changed.append(found[1])
        same = next((i for i in scope.items if isinstance(i, Question) and i.names == names), None)
        if same is None:
            scope.items.append(q)
        else:
            same.also.append(q)

    def _required(self, names: Names) -> bool:
        return names in self.binds and self.binds[names].required is not None

    def _itemset(self, el: ET.Element, names: Names) -> Itemset | None:
        where = f"{path_text(names)} choices"
        nodes = self.expr(el.get("nodeset"), where)
        parts = {_local(c.tag)[1]: c for c in el}
        label = self.expr(parts["label"].get("ref"), where) if "label" in parts else None
        value = self.expr(parts["value"].get("ref"), where) if "value" in parts else None
        sort = self.expr(parts["sort"].get("ref"), where) if "sort" in parts else None
        copy = self.expr(parts["copy"].get("ref"), where) if "copy" in parts else None
        if not isinstance(nodes, xpath.Path) or label is None or (value is None and copy is None):
            self.no(f"{where}: an itemset without its nodeset, label or value")
            return None
        if copy is not None:
            # a chosen item is copied under the question, by its own name; choices are told apart by value
            # or, without one, by their place in the list
            if not isinstance(copy, xpath.Path) or not nodes.steps:
                self.no(f"{where}: a <copy> that isn't a path")
                return None
            return Itemset(nodes, label, value, sort, names + ((copy.steps or nodes.steps)[-1].name,))
        return Itemset(nodes, label, value, sort)

    # -- putting it together -------------------------------------------------------

    def contract(self) -> Contract:
        for b in self.model.findall(_x("bind")):
            self._bind(b)
        for child in self.model:
            ns, name = _local(child.tag)
            if ns == NS_XFORMS and name in ("setvalue", "send"):
                found = self._action(child, self.root) if name == "setvalue" else self._send(child)
                if found:
                    self.actions.setdefault(found[0], []).append(found[1])
            elif ns == NS_XFORMS and name not in ("instance", "bind", "itext", "submission"):
                self.no(f"model action <{name}>")
            # other namespaces (pollsensor) are for the phone: commcare-core skips them too
        form = Scope(self.root)
        if self.body is not None:
            self._controls(self.body, self.root, (), form)
        self._name(form)
        kinds = self._kinds(form)
        for repeat in self.repeats:
            self._starts(repeat)
        triggers = self._triggers()
        for e in self.exprs:
            for x in xpath.walk(e):
                if isinstance(x, xpath.Path) and x.origin == "instance" and x.instance not in self.instances:
                    self.no(f"the form reads instance({x.instance!r}), which it doesn't declare")
        return Contract(
            xmlns=self.skeleton.get("xmlns") or _local(self.skeleton.tag)[0],
            name=self.skeleton.get("name") or "",
            sha256=self.sha,
            skeleton=self.skeleton,
            binds=self.binds,
            kinds=kinds,
            form=form,
            repeats=sorted(self.repeats, key=lambda r: len(r.names)),
            actions=self.actions,
            triggers=triggers,
            itext=self.itext,
            language=self.language,
            languages=self.languages,
            instances=self.instances,
            exprs=self.exprs,
            unsupported=sorted(set(self.unsupported)),
            readers=self.readers,
            some=self.some,
        )

    def _name(self, scope: Scope) -> None:
        """Give each question and repeat its id, unique in its scope, and the other names it goes by."""

        def short(item):
            names = item.names
            if isinstance(item, Repeat):
                self._name(item.scope)
                if names[-1] == "item" and item.count is not None and item.count[:-1] == names[:-1]:
                    names = names[:-1]  # model iteration: <visits><item/></visits>
            return names[-1]

        ids = [short(i) for i in scope.items]
        for item, name in zip(scope.items, ids):
            rest = "/".join(item.names[len(scope.names) :])
            item.id = name if ids.count(name) == 1 else rest
            scope.keys[rest] = scope.keys[path_text(item.names)] = item
        for item in scope.items:
            scope.keys[item.id] = item

    def _kinds(self, form: Scope) -> dict[Names, str]:
        kinds = {names: b.kind for names, b in self.binds.items()}
        for item in form.walk():
            if isinstance(item, Question):
                controls = {c.control for c in (item, *item.also)}
                chosen = "select1" if "select1" in controls else "select" if controls & {"select", "rank"} else None
                if chosen and kinds.get(item.names, "") in ("", "xsd:string"):
                    kinds[item.names] = chosen
                item.kind = kinds.get(item.names, "")
                for other in item.also:
                    other.kind = item.kind
        return kinds

    def _starts(self, repeat: Repeat) -> None:
        def look(el: ET.Element, names: Names):
            """The elements at `names` under `el`: entries, and the template."""
            if not names:
                yield el
                return
            for c in el:
                if _local(c.tag)[1] == names[0]:
                    yield from look(c, names[1:])

        found = list(look(self.skeleton, repeat.names[1:]))
        template = f"{{{NS_JR}}}template"
        repeat.start = sum(el.get(template) is None for el in found)
        repeat.keyed = repeat.count is not None and any(
            a.names == repeat.names + ("@id",) for a in self.actions.get("jr-insert", []))  # fmt: skip

    def _triggers(self) -> list[Trigger]:
        """Every calculate and relevant in the order commcare-core runs them: each after those it reads."""
        out: list[Trigger] = []
        for kind, expr, names, where in self.logic:
            reads = xpath.triggers(expr, names)
            # commcare-core runs one expression once for all the places that have it, except a random one
            same = (
                None
                if where or xpath.uses(expr, "uuid", "random")
                else next(
                    (
                        t
                        for t in out
                        if not t.where and t.kind == kind and t.expr == expr and set(t.reads) == set(reads)
                    ),
                    None,
                )
            )
            if same is not None:
                same.context = same.context[: _shared(names, same.context)]
                if names not in same.targets:
                    same.targets.append(names)
                continue
            t = Trigger(kind, expr, names, names, reads, [names], where=where)
            for place, level in reads.items():
                if level is not None and place[: level + 1] == names[: level + 1]:
                    t.wide_from = level if t.wide_from is None else min(t.wide_from, level)
            out.append(t)
        readers: dict[Names, list[Trigger]] = {}
        for t in out:
            for place in t.reads:
                for real in [place] if "*" not in place else [p for p in self.places if _matches(place, p)]:
                    if real is place or real not in t.targets:  # count(/data/*) isn't a reader of itself
                        readers.setdefault(real, []).append(t)
        for t in out:
            for target in t.targets:
                inside = [p for p in sorted(self.places) if len(p) > len(target) and p[: len(target)] == target]
                t.down_new += [r for r in readers.get(target, []) if r not in t.down_new]
                for place in [target, *(inside if t.kind == "relevant" else ())]:
                    t.down += [r for r in readers.get(place, []) if r not in t.down]
        self.readers = readers
        ordered, left = [], list(out)
        while left:
            later = {id(d) for t in left for d in t.down}
            ready = [t for t in left if id(t) not in later]
            if not ready:
                self.no("calculations that depend on each other: "
                        + ", ".join(path_text(t.targets[0]) for t in left[:5]))  # fmt: skip
                return ordered + left
            for t in left:
                for d in t.down:
                    if t.wide_from is not None and (d.wide_from is None or t.wide_from < d.wide_from):
                        if _shared(t.context, d.context) >= t.wide_from:
                            d.wide_from = t.wide_from
            ordered += ready
            left = [t for t in left if t not in ready]
        return ordered


def _shared(a: Names, b: Names) -> int:
    """How many levels `a` and `b` have in common, from the root."""
    return next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))


def _matches(pattern: Names, place: Names) -> bool:
    return len(pattern) == len(place) and all(
        a == b or (a == "*" and not b.startswith("@")) for a, b in zip(pattern, place))  # fmt: skip


def _itext(model: ET.Element, wanted: str | None) -> tuple[str, list[str], dict[str, str]]:
    """The language used, those the form has, and its texts: the default's where `wanted` lacks one."""
    itext = model.find(_x("itext"))
    translations = itext.findall(_x("translation")) if itext is not None else []
    default = next(
        (t for t in translations if t.get("default") is not None), translations[0] if translations else None
    )
    chosen = next((t for t in translations if t.get("lang") == wanted), default)
    out: dict[str, str] = {}
    for translation in dict.fromkeys(t for t in (default, chosen) if t is not None):
        for text in translation.findall(_x("text")):
            plain = next((v for v in text.findall(_x("value")) if not v.get("form")), None)
            if plain is not None:
                out[text.get("id")] = "".join(plain.itertext()).strip()
    return chosen.get("lang") or "" if chosen is not None else "", [t.get("lang") or "" for t in translations], out


def _label(el: ET.Element, itext: dict[str, str]) -> str:
    label = el.find(_x("label"))
    if label is None:
        return ""
    ref = label.get("ref") or ""
    if ref.startswith("jr:itext("):
        return itext.get(ref[len("jr:itext('") : -2], "")
    return "".join(label.itertext()).strip()


def case_operations(c: Contract) -> list[dict]:
    """Each case block the form can write: its path, what it does, its case id's source and when.
    ``each`` names the repeat it is written once for, entry by entry."""
    out = []

    def walk(el: ET.Element, at: Names):
        ns, name = _local(el.tag)
        here = at + (name,)
        if (ns, name) == (NS_CASE, "case"):
            parts = {_local(p.tag)[1]: p for p in el}
            id_bind = c.binds.get(here + ("@case_id",))
            kind = c.binds.get(here + ("create", "case_type"))
            if kind and kind.calculate:
                kind = kind.calculate.value if kind.calculate.kind == "str" else None
            else:  # written into the form as it is
                made = next((x for x in parts.get("create", ()) if _local(x.tag)[1] == "case_type"), None)
                kind = made is not None and (made.text or "").strip() or None
            repeat = next((r for r in reversed(c.repeats) if here[: len(r.names)] == r.names), None)
            block = {
                "path": path_text(here),
                "operations": [p for p in parts if p in ("create", "update", "close", "index", "attachment")],
                "case_type": kind,
                "updates": [_local(p.tag)[1] for p in parts.get("update", ())],
                "index": {_local(p.tag)[1]: p.get("case_type", "") for p in parts.get("index", ())},
                "case_id_from": "calculated" if id_bind and id_bind.calculate else "set when the form opens",
                "conditional": any(
                    c.binds[here[:i]].relevant is not None for i in range(1, len(here) + 1) if here[:i] in c.binds
                ),
            }
            out.append({**block, "each": repeat.id} if repeat else block)
        for child in el:
            walk(child, here)

    walk(c.skeleton, ())
    return out


# ---------------------------------------------------------------------------
# Comparing two instances (the differential check)
# ---------------------------------------------------------------------------

#: Values that differ between two runs by nature: when, on which device, and which new ids.
VOLATILE_META = {"timeStart", "timeEnd", "instanceID", "deviceID", "appVersion"}


UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}(\.\w+)?$")


def canonical(xml: bytes | str, *, known_ids: set[str] | frozenset = frozenset()) -> list[tuple]:
    """A namespace-prefix-free, order-preserving view of an instance for comparison: ``(path, attrs,
    text)`` per element. Meta that differs by nature is blanked, and every new id (a uuid that isn't
    one of `known_ids`, e.g. a case the form creates) becomes ``<new-1>``, ``<new-2>`` ... in the
    order first seen, so two runs that mint different ids for the same new case compare equal."""
    raw = xml.encode() if isinstance(xml, str) else xml
    root = ET.fromstring(raw)
    names: dict[str, str] = {}

    def norm(v: str) -> str:
        if UUID_RE.match(v or "") and v not in known_ids:  # a stored file's name is one too
            names.setdefault(v, f"<new-{len(names) + 1}>{v[36:]}")
            return names[v]
        return v

    out = []

    def walk(el, path):
        ns, name = _local(el.tag)
        p = f"{path}/{{{ns}}}{name}" if ns else f"{path}/{name}"
        attrs = tuple(sorted((k, norm(v)) for k, v in el.attrib.items() if not k.startswith("{")))
        text = (el.text or "").strip() if not len(el) else ""
        if name in VOLATILE_META and "/{%s}meta/" % NS_ORX in p:
            text = "<volatile>"
        if name == "case" and ns == NS_CASE:
            attrs = tuple((k, "<volatile>" if k == "date_modified" else v) for k, v in attrs)
        out.append((p, attrs, norm(text)))
        for c in el:
            walk(c, p)

    walk(root, "")
    return out
