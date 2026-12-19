"""A form's submission contract: what the direct path may submit, compiled from the app's own XForm.

The direct path (`direct.py`) builds a submission without Formplayer. What makes that safe is that
labs does not describe the form by hand: it **compiles the released XForm** (the same file
Formplayer would run, read from the build by id) into a `Contract`, and every submission is
produced by running the form's own binds over the answers:

* the instance skeleton (element order, namespaces, attributes, default values);
* each bind: type, ``required``, ``constraint`` (+ message), ``relevant``, ``calculate``,
  ``readonly``;
* the ``setvalue`` actions on ``xforms-ready`` (defaults from the case, meta, new case ids) and
  ``xforms-revalidate`` (``timeEnd``, ``drift``);
* the body's controls: which nodes a person may answer, and a select's allowed values.

Case blocks (create / update / close / index) and Connect's ``deliver`` block are ordinary nodes
with binds, so they come out of the same evaluation, exactly as commcore makes them.

`compile_xform` **fails closed**: anything it can't reproduce exactly -- a repeat, an itemset,
a lookup table, an upload, an unknown function, an event other than ``xforms-ready`` /
``xforms-revalidate`` -- is listed in ``Contract.unsupported``, and `direct.py` refuses such a
form. The proof that "reproduce exactly" holds is the differential test
(``tests/test_direct_differential.py``): Formplayer's instance for the same answers, captured
live, must equal this module's, node for node.
"""

from __future__ import annotations

import hashlib
import math
import re
import uuid as uuidlib
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from . import xpath
from .xpath import Attr, Context, Node

NS_XFORMS = "http://www.w3.org/2002/xforms"
NS_HTML = "http://www.w3.org/1999/xhtml"
NS_JR = "http://openrosa.org/javarosa"
NS_CASE = "http://commcarehq.org/case/transaction/v2"
NS_CONNECT = "http://commcareconnect.com/data/v1/learn"
NS_ORX = "http://openrosa.org/jr/xforms"

#: Body controls a person answers, and the ones the direct path can't take.
ANSWERABLE = {"input", "select1", "select", "textarea"}
UNSUPPORTED_CONTROLS = {"upload", "range", "rank", "odk:rank", "secret"}
TYPES = {
    "xsd:string",
    "xsd:date",
    "xsd:int",
    "xsd:integer",
    "xsd:long",
    "xsd:decimal",
    "xsd:double",
    "xsd:dateTime",
    "xsd:time",
    "geopoint",
    "",
}
#: Longest answer accepted for one question.
MAX_ANSWER = 10_000
#: How many recalculation passes may run before a form is called cyclic.
MAX_PASSES = 25


class ContractError(ValueError):
    """A payload the contract refuses: ``errors`` is ``{question id: why}``."""

    def __init__(self, errors: dict[str, str], message: str = "Some answers need attention; nothing was sent."):
        super().__init__(message)
        self.errors = errors
        self.message = message


def _local(tag: str) -> tuple[str, str]:
    if tag.startswith("{"):
        ns, _, name = tag[1:].partition("}")
        return ns, name
    return "", tag


@dataclass
class Bind:
    path: str
    dtype: str = ""
    required: xpath.Expr | None = None
    constraint: xpath.Expr | None = None
    constraint_msg: str = ""
    relevant: xpath.Expr | None = None
    calculate: xpath.Expr | None = None
    readonly: xpath.Expr | None = None


@dataclass
class Question:
    """One question a person answers: its id (the node name), path, type and, for a select, the
    allowed values with their labels."""

    id: str
    path: str
    control: str
    dtype: str
    label: str
    options: list[tuple[str, str]] = field(default_factory=list)


@dataclass
class Contract:
    xmlns: str
    name: str
    sha256: str
    skeleton: ET.Element
    binds: dict[str, Bind]
    ready: list[tuple[str, xpath.Expr]]
    revalidate: list[tuple[str, xpath.Expr]]
    questions: dict[str, Question]
    itext: dict[str, str]
    unsupported: list[str]

    @property
    def eligible(self) -> bool:
        return not self.unsupported

    def describe(self) -> dict:
        """What a UI binds to (and the design doc shows): questions, case operations, deliver units."""
        skeleton = _tree(self.skeleton, None, self.binds)
        return {
            "xmlns": self.xmlns,
            "name": self.name,
            "contract": self.sha256[:16],
            "eligible": self.eligible,
            "unsupported": self.unsupported,
            "questions": [
                {
                    "id": q.id,
                    "type": _ui_type(q),
                    "label": q.label,
                    "required": _expr_hint(self.binds.get(q.path, Bind(q.path)).required),
                    "relevant": _expr_hint(self.binds.get(q.path, Bind(q.path)).relevant),
                    "constraint_message": self.binds.get(q.path, Bind(q.path)).constraint_msg or None,
                    "options": [{"value": v, "label": lbl} for v, lbl in q.options] or None,
                }
                for q in self.questions.values()
            ],
            "case_operations": _case_operations(skeleton, self.binds),
            "deliver_units": [
                {"id": n.attrs.get("id", ""), "name": (n.child("name").text if n.child("name") else "")}
                for n in _walk(skeleton)
                if n.ns == NS_CONNECT and n.name == "deliver"
            ],
        }


def _ui_type(q: Question) -> str:
    if q.control == "select1":
        return "select"
    if q.control == "select":
        return "multiselect"
    return {"xsd:date": "date", "xsd:int": "int", "xsd:integer": "int", "xsd:decimal": "decimal"}.get(q.dtype, "text")


def _expr_hint(expr: xpath.Expr | None) -> Any:
    """A client-side hint for an expression: True / False for a constant, ``{"question", "equals"}``
    for ``/data/q = 'v'``, else ``"server"`` (the server decides; the client shows the question)."""
    if expr is None:
        return False
    if expr.kind == "fn" and expr.value in ("true", "false"):
        return expr.value == "true"
    if expr.kind == "op" and expr.value == "=":
        a, b = expr.args
        if a.kind == "path" and a.value[0] == "root" and b.kind == "str":
            steps = [s for s in a.args if s.kind == "child"]
            if len(steps) == 2:
                return {"question": steps[-1].name, "equals": b.value}
    return "server"


# ---------------------------------------------------------------------------
# Compiling
# ---------------------------------------------------------------------------


def compile_xform(xml: bytes | str) -> Contract:
    """The contract of one XForm. Never raises for an unsupported feature: it lists it."""
    raw = xml.encode() if isinstance(xml, str) else xml
    if b"<!DOCTYPE" in raw[:4096].upper() or b"<!ENTITY" in raw:
        raise ValueError("A form with a DTD isn't accepted.")
    root = ET.fromstring(raw)
    unsupported: list[str] = []
    head = root.find(f"{{{NS_HTML}}}head")
    model = head.find(f"{{{NS_XFORMS}}}model") if head is not None else None
    if model is None:
        raise ValueError("This isn't an XForm (no model).")
    instances = model.findall(f"{{{NS_XFORMS}}}instance")
    main = next((i for i in instances if not i.get("id") and not i.get("src")), None)
    if main is None or len(main) != 1:
        raise ValueError("The form has no main instance.")
    skeleton = main[0]
    for inst in instances:
        if inst is main:
            continue
        iid = inst.get("id")
        if iid not in xpath.INSTANCES:
            unsupported.append(f"secondary instance {iid!r} ({inst.get('src')})")
        elif iid == "casedb" and inst.get("src") != "jr://instance/casedb":
            unsupported.append("casedb from an unexpected source")
        elif iid == "commcaresession" and inst.get("src") != "jr://instance/session":
            unsupported.append("session from an unexpected source")
    if any(n.get(f"{{{NS_JR}}}template") is not None for n in skeleton.iter()):
        unsupported.append("repeat groups (jr:template)")

    def expr(text: str | None, where: str):
        if text is None:
            return None
        try:
            return xpath.parse(text)
        except xpath.Unsupported as exc:
            unsupported.append(f"{where}: {exc}")
            return None

    itext = _itext(model)
    binds: dict[str, Bind] = {}
    for b in model.findall(f"{{{NS_XFORMS}}}bind"):
        path = b.get("nodeset") or b.get("ref") or ""
        if not path.startswith("/"):
            unsupported.append(f"a bind on a relative path {path!r}")
            continue
        dtype = b.get("type") or ""
        if dtype not in TYPES:
            unsupported.append(f"{path}: type {dtype!r}")
        if path in binds:
            unsupported.append(f"{path}: two binds on one node")
        for attr in b.attrib:
            ns, name = _local(attr)
            if ns == NS_JR and name not in ("constraintMsg", "requiredMsg"):
                unsupported.append(f"{path}: jr:{name}")
            if ns == "" and name not in (
                "nodeset",
                "ref",
                "type",
                "required",
                "constraint",
                "relevant",
                "calculate",
                "readonly",
            ):
                unsupported.append(f"{path}: bind attribute {name!r}")
        msg = b.get(f"{{{NS_JR}}}constraintMsg") or ""
        if msg.startswith("jr:itext("):
            msg = itext.get(msg[len("jr:itext('") : -2], msg)
        binds[path] = Bind(
            path=path,
            dtype=dtype,
            required=expr(b.get("required"), f"{path} required"),
            constraint=expr(b.get("constraint"), f"{path} constraint"),
            constraint_msg=msg,
            relevant=expr(b.get("relevant"), f"{path} relevant"),
            calculate=expr(b.get("calculate"), f"{path} calculate"),
            readonly=expr(b.get("readonly"), f"{path} readonly"),
        )

    ready, revalidate = [], []
    for child in model:
        ns, name = _local(child.tag)
        if name == "setvalue":
            event, ref = child.get("event"), child.get("ref") or ""
            value = expr(
                child.get("value") if child.get("value") is not None else repr(child.text or ""), f"setvalue {ref}"
            )
            if event == "xforms-ready":
                ready.append((ref, value))
            elif event == "xforms-revalidate":
                revalidate.append((ref, value))
            else:
                unsupported.append(f"setvalue on event {event!r} ({ref})")
        elif name == "pollsensor":
            continue  # Android only; labs writes meta/location itself, as Formplayer's labs mode does
        elif name not in ("instance", "bind", "itext"):
            unsupported.append(f"model action <{name}>")
    for sv in root.iter(f"{{{NS_XFORMS}}}setvalue"):
        if sv not in list(model):
            unsupported.append(f"setvalue in the body ({sv.get('ref')})")

    questions: dict[str, Question] = {}
    body = root.find(f"{{{NS_HTML}}}body")
    for el in body.iter() if body is not None else []:
        ns, name = _local(el.tag)
        if name == "repeat":
            unsupported.append(f"repeat {el.get('nodeset')}")
        if name in UNSUPPORTED_CONTROLS:
            unsupported.append(f"{name} control {el.get('ref')}")
        if name == "itemset":
            unsupported.append("a dynamic choice list (itemset)")
        if name == "trigger":
            continue
        if name in ANSWERABLE:
            ref = el.get("ref") or ""
            qid = ref.rstrip("/").rsplit("/", 1)[-1]
            if qid in questions:
                unsupported.append(f"two questions named {qid!r}")
            bind = binds.get(ref, Bind(ref))
            options = []
            for item in el.findall(f"{{{NS_XFORMS}}}item"):
                value = (item.findtext(f"{{{NS_XFORMS}}}value") or "").strip()
                options.append((value, _label(item, itext) or value))
            questions[qid] = Question(qid, ref, name, bind.dtype, _label(el, itext) or qid, options)
            if name == "select":
                unsupported.append(f"multi-select {ref} (not yet checked against Formplayer)")
            if bind.dtype in ("xsd:dateTime", "xsd:time", "geopoint"):
                unsupported.append(f"{ref}: answers of type {bind.dtype} (not yet checked against Formplayer)")

    sha = hashlib.sha256(raw).hexdigest()
    return Contract(
        xmlns=skeleton.get("xmlns") or _local(skeleton.tag)[0],
        name=skeleton.get("name") or "",
        sha256=sha,
        skeleton=skeleton,
        binds=binds,
        ready=ready,
        revalidate=revalidate,
        questions=questions,
        itext=itext,
        unsupported=sorted(set(unsupported)),
    )


def _itext(model: ET.Element) -> dict[str, str]:
    out: dict[str, str] = {}
    itext = model.find(f"{{{NS_XFORMS}}}itext")
    if itext is None:
        return out
    translations = itext.findall(f"{{{NS_XFORMS}}}translation")
    chosen = next((t for t in translations if t.get("default") is not None), translations[0] if translations else None)
    for text in chosen.findall(f"{{{NS_XFORMS}}}text") if chosen is not None else []:
        plain = next((v for v in text.findall(f"{{{NS_XFORMS}}}value") if not v.get("form")), None)
        if plain is not None:
            out[text.get("id")] = "".join(plain.itertext()).strip()
    return out


def _label(el: ET.Element, itext: dict[str, str]) -> str:
    label = el.find(f"{{{NS_XFORMS}}}label")
    if label is None:
        return ""
    ref = label.get("ref") or ""
    if ref.startswith("jr:itext("):
        return itext.get(ref[len("jr:itext('") : -2], "")
    return "".join(label.itertext()).strip()


# ---------------------------------------------------------------------------
# Running the form (what Formplayer would hold) and checking a payload
# ---------------------------------------------------------------------------


def _tree(el: ET.Element, parent: Node | None, binds: dict[str, Bind]) -> Node:
    ns, name = _local(el.tag)
    node = Node(name=name, ns=ns, attrs={_local(k)[1]: v for k, v in el.attrib.items() if not k.startswith("{")})
    if parent is not None:
        parent.add(node)
    for child in el:
        _tree(child, node, binds)
    if not len(el):
        node.text = (el.text or "").strip()
    node.dtype = binds.get(node.path(), Bind("")).dtype
    return node


def _walk(node: Node):
    yield node
    for c in node.children:
        yield from _walk(c)


def _resolve(doc: Node, path: str) -> Node | Attr | None:
    parts = [p for p in path.split("/") if p]
    node = doc
    for i, part in enumerate(parts):
        if part.startswith("@"):
            if i != len(parts) - 1 or not isinstance(node, Node):
                return None
            return Attr(node, part[1:])
        node = next((c for c in node.children if c.name == part.split(":")[-1]), None)
        if node is None:
            return None
    return node


def _store(target: Node | Attr, value: Any, dtype: str) -> None:
    text = _serialize(value, dtype)
    if isinstance(target, Attr):
        target.node.attrs[target.name] = text
    else:
        target.text = text


def _serialize(value: Any, dtype: str) -> str:
    """A computed value as commcore writes it into a node of `dtype`."""
    value = xpath.unpack(value) if isinstance(value, list) else value
    if dtype == "xsd:date":
        d = xpath.to_date(value)
        if d is None:
            s = xpath.to_string(value)
            return "" if s in ("", "NaN") else s
        return d.isoformat()
    if dtype == "xsd:dateTime":
        if isinstance(value, datetime):
            return xpath.format_datetime(value)
        return xpath.to_string(value)
    if dtype in ("xsd:int", "xsd:integer", "xsd:long"):
        x = xpath.to_number(value)
        return "" if math.isnan(x) else str(int(x))
    if dtype in ("xsd:decimal", "xsd:double"):
        x = xpath.to_number(value)
        return "" if math.isnan(x) else xpath.to_string(x)
    if isinstance(value, float) and math.isnan(value):
        return ""  # commcore stores no value for NaN
    return xpath.to_string(value)


@dataclass
class Session:
    """The session a form runs in, chosen by the server: never by the browser."""

    user_id: str
    username: str
    device_id: str
    app_version: str
    data: dict[str, str]  # session datums: case_id, case_id_new_<type>_0, ...
    casedb: Node  # document node: <casedb><case .../></casedb>
    now: datetime
    tz: timezone = timezone.utc
    uuid: Any = None


def session_instance(session: Session) -> Node:
    root = Node("session")
    data = root.add(Node("data"))
    for k, v in session.data.items():
        data.add(Node(k, text=v))
    ctx = root.add(Node("context"))
    for k, v in (
        ("deviceid", session.device_id),
        ("appversion", session.app_version),
        ("username", session.username),
        ("userid", session.user_id),
    ):
        ctx.add(Node(k, text=v))
    return xpath.document(root)


class Form:
    """One run of a form: the instance Formplayer would hold for the same answers."""

    def __init__(self, contract: Contract, session: Session):
        if not contract.eligible:
            raise ContractError({}, "This form can't be submitted directly: " + "; ".join(contract.unsupported))
        self.contract = contract
        self.session = session
        self.doc = xpath.document(_tree(contract.skeleton, None, contract.binds))
        self.ctx = Context(
            main=self.doc,
            instances={"casedb": session.casedb, "commcaresession": session_instance(session)},
            now=session.now,
            tz=session.tz,
            uuid=session.uuid or (lambda: str(uuidlib.uuid4())),
        )
        for ref, value in contract.ready:
            self._setvalue(ref, value)
        self.recalculate()

    # -- evaluation ----------------------------------------------------------

    def _eval(self, expr: xpath.Expr, node: Node | Attr | None) -> Any:
        self.ctx.node = node
        try:
            return xpath.evaluate(expr, self.ctx)
        finally:
            self.ctx.node = None

    def _setvalue(self, ref: str, value: xpath.Expr) -> None:
        target = _resolve(self.doc, ref)
        if target is None:
            raise ContractError({}, f"The form sets a value on {ref}, which it doesn't have.")
        dtype = self.contract.binds.get(ref, Bind(ref)).dtype
        _store(target, self._eval(value, target), dtype)

    def _targets(self):
        for path, bind in self.contract.binds.items():
            target = _resolve(self.doc, path)
            if target is not None:
                yield path, bind, target

    def recalculate(self) -> None:
        """Relevance and calculates to a fixpoint (commcore recomputes in dependency order; a
        fixpoint over the same expressions reaches the same values for an acyclic form)."""
        for _ in range(MAX_PASSES):
            before = self._snapshot()
            self._relevance()
            for path, bind, target in self._targets():
                if bind.calculate is not None:
                    _store(target, self._eval(bind.calculate, target), bind.dtype)
            if self._snapshot() == before:
                self._relevance()
                return
        raise ContractError({}, "The form's calculations don't settle (a cycle).")

    def _relevance(self) -> None:
        own: dict[int, bool] = {}
        for path, bind, target in self._targets():
            if isinstance(target, Node) and bind.relevant is not None:
                # Evaluate against the current flags; a node's own flag is set below.
                own[id(target)] = xpath.to_bool(self._eval(bind.relevant, target))

        def mark(node: Node, inherited: bool):
            node.relevant = inherited and own.get(id(node), True)
            for c in node.children:
                mark(c, node.relevant)

        mark(self.doc, True)

    def _snapshot(self):
        return tuple((n.text, tuple(sorted(n.attrs.items())), n.relevant) for n in _walk(self.doc))

    # -- answers -------------------------------------------------------------

    def answer(self, answers: dict[str, Any]) -> None:
        """Apply `answers` (``{question id: value}``) in the form's question order, as a person
        answering top to bottom would; refuse anything the form wouldn't accept."""
        errors: dict[str, str] = {}
        questions = self.contract.questions
        for qid in answers:
            if qid not in questions:
                errors[qid] = "This form has no such question (computed and case values can't be answered)."
        if errors:
            raise ContractError(errors)
        for qid, q in questions.items():
            if qid not in answers:
                continue
            node = _resolve(self.doc, q.path)
            bind = self.contract.binds.get(q.path, Bind(q.path))
            value = answers[qid]
            if not node.relevant:
                if value not in (None, ""):
                    errors[qid] = "This question isn't asked for these answers."
                continue
            if bind.readonly is not None and xpath.to_bool(self._eval(bind.readonly, node)):
                errors[qid] = "This question can't be changed."
                continue
            try:
                node.text = _clean(q, value)
            except ValueError as exc:
                errors[qid] = str(exc)
                continue
            self.recalculate()
        if errors:
            raise ContractError(errors)

    def validate(self) -> None:
        """Required and constraint, on every relevant question, as submit-all checks them."""
        errors: dict[str, str] = {}
        for qid, q in self.contract.questions.items():
            node = _resolve(self.doc, q.path)
            bind = self.contract.binds.get(q.path, Bind(q.path))
            if not node.relevant:
                continue
            empty = node.text == ""
            if empty and bind.required is not None and xpath.to_bool(self._eval(bind.required, node)):
                errors[qid] = "An answer is required."
            elif not empty and bind.constraint is not None and not xpath.to_bool(self._eval(bind.constraint, node)):
                errors[qid] = bind.constraint_msg or "This answer isn't allowed."
        if errors:
            raise ContractError(errors)

    def finalize(self, meta_location: str | None = None) -> None:
        """What a submit does last: ``xforms-revalidate`` (timeEnd, drift), then recalculation
        (``date_modified`` follows ``timeEnd``). ``meta/location`` as Formplayer's labs mode writes it."""
        for ref, value in self.contract.revalidate:
            self._setvalue(ref, value)
        if meta_location:
            loc = _resolve(self.doc, f"{self._root_path()}/meta/location")
            if isinstance(loc, Node) and not loc.text:
                loc.text = meta_location
        self.recalculate()

    def _root_path(self) -> str:
        return "/" + self.doc.children[0].name

    # -- output --------------------------------------------------------------

    def xml(self) -> bytes:
        """The instance as commcore serialises it: non-relevant nodes left out."""
        root = self.doc.children[0]
        el = _to_element(root)
        return b"<?xml version='1.0' ?>" + ET.tostring(el, encoding="utf-8")

    def case_transactions(self) -> list[dict]:
        """``[{case_id, create?, update, close, index}]`` for every relevant case block, for display and audit."""
        out = []
        for n in _walk(self.doc):
            if n.ns == NS_CASE and n.name == "case" and _relevant_path(n):
                tx = {"case_id": n.attrs.get("case_id", ""), "update": {}, "close": False, "index": {}}
                for part in n.children:
                    if not part.relevant:
                        continue
                    if part.name == "create":
                        tx["create"] = {c.name: c.text for c in part.children if c.relevant}
                    elif part.name == "update":
                        tx["update"] = {c.name: c.text for c in part.children if c.relevant}
                    elif part.name == "close":
                        tx["close"] = True
                    elif part.name == "index":
                        tx["index"] = {c.name: {"case_id": c.text, **c.attrs} for c in part.children if c.relevant}
                out.append(tx)
        return out


def _relevant_path(n: Node) -> bool:
    while n is not None:
        if not n.relevant:
            return False
        n = n.parent
    return True


def _to_element(node: Node) -> ET.Element:
    tag = f"{{{node.ns}}}{node.name}" if node.ns else node.name
    el = ET.Element(tag, dict(node.attrs))
    if node.children:
        for c in node.children:
            if c.relevant:
                el.append(_to_element(c))
    elif node.text:
        el.text = node.text
    return el


def _clean(q: Question, value: Any) -> str:
    """One answer, checked against the question's type and choices, as the node's text."""
    if value is None:
        return ""
    if isinstance(value, bool) or isinstance(value, (list, dict)):
        raise ValueError("This answer isn't the right kind of value.")
    text = str(value).strip() if not isinstance(value, float) else xpath.to_string(value)
    if len(text) > MAX_ANSWER:
        raise ValueError("This answer is too long.")
    if any(ord(c) < 32 and c not in "\t\n\r" for c in text):
        raise ValueError("This answer has characters that can't be sent.")
    if text == "":
        return ""
    if q.control == "select1":
        if text not in {v for v, _ in q.options}:
            raise ValueError(f"{text!r} isn't one of this question's choices.")
        return text
    if q.dtype == "xsd:date":
        d = xpath.parse_date(text)
        if d is None or len(text) != 10:
            raise ValueError("A date is needed (YYYY-MM-DD).")
        return d.isoformat()
    if q.dtype in ("xsd:int", "xsd:integer", "xsd:long"):
        try:
            n = int(text)
        except ValueError:
            raise ValueError("A whole number is needed.") from None
        if not -(2**31) <= n < 2**31:
            raise ValueError("This number is too large.")
        return str(n)
    if q.dtype in ("xsd:decimal", "xsd:double"):
        try:
            x = float(text)
        except ValueError:
            raise ValueError("A number is needed.") from None
        if math.isnan(x) or math.isinf(x):
            raise ValueError("A number is needed.")
        return xpath.to_string(x)
    return text


def _case_operations(skeleton: Node, binds: dict[str, Bind]) -> list[dict]:
    """Each case block the form can write: its path, what it does, its case id's source and when."""
    out = []
    for n in _walk(skeleton):
        if n.ns == NS_CASE and n.name == "case":
            path = n.path()
            ops = [c.name for c in n.children if c.name in ("create", "update", "close", "index")]
            id_bind = binds.get(f"{path}/@case_id")
            cond = [binds[p].relevant for p in _ancestor_paths(path) if p in binds and binds[p].relevant is not None]
            out.append(
                {
                    "path": path,
                    "operations": ops,
                    "case_type": next(
                        (_bind_text(binds, f"{path}/create/case_type") for c in n.children if c.name == "create"), None
                    ),
                    "updates": [c.name for c in (n.child("update").children if n.child("update") else [])],
                    "index": {
                        c.name: c.attrs.get("case_type", "")
                        for c in (n.child("index").children if n.child("index") else [])
                    },
                    "case_id_from": "calculated" if id_bind and id_bind.calculate else "set when the form opens",
                    "conditional": bool(cond),
                }
            )
    return out


def _ancestor_paths(path: str):
    parts = path.strip("/").split("/")
    for i in range(1, len(parts) + 1):
        yield "/" + "/".join(parts[:i])


def _bind_text(binds: dict[str, Bind], path: str) -> str | None:
    b = binds.get(path)
    if b and b.calculate is not None and b.calculate.kind == "str":
        return b.calculate.value
    return None


# ---------------------------------------------------------------------------
# casedb from a restore
# ---------------------------------------------------------------------------


def casedb(cases: list[dict]) -> Node:
    """The ``casedb`` instance commcore builds from a restore's cases:
    ``<case case_id case_type owner_id status><case_name/><date_opened/>...<index>...</index></case>``."""
    root = Node("casedb")
    for c in cases:
        case = root.add(
            Node(
                "case",
                attrs={
                    "case_id": c["case_id"],
                    "case_type": c.get("case_type", ""),
                    "owner_id": c.get("owner_id", ""),
                    "status": "closed" if c.get("closed") else "open",
                },
            )
        )
        case.add(Node("case_name", text=c.get("case_name", "")))
        for k, v in (c.get("properties") or {}).items():
            if k not in ("case_name",):
                case.add(Node(k, text=v))
        if c.get("index"):
            idx = case.add(Node("index"))
            for name, ref in c["index"].items():
                idx.add(
                    Node(
                        name,
                        attrs={
                            "case_type": ref.get("case_type", ""),
                            "relationship": ref.get("relationship", "child"),
                        },
                        text=ref.get("case_id", ""),
                    )
                )
    return xpath.document(root)


# ---------------------------------------------------------------------------
# Comparing two instances (the differential check)
# ---------------------------------------------------------------------------

#: Values that differ between two runs by nature: when, on which device, and which new ids.
VOLATILE_META = {"timeStart", "timeEnd", "instanceID", "deviceID", "appVersion"}


UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def canonical(xml: bytes | str, *, known_ids: set[str] | frozenset = frozenset()) -> list[tuple]:
    """A namespace-prefix-free, order-preserving view of an instance for comparison: ``(path, attrs,
    text)`` per element. Meta that differs by nature is blanked, and every new id (a uuid that isn't
    one of `known_ids`, e.g. a case the form creates) becomes ``<new-1>``, ``<new-2>`` ... in the
    order first seen, so two runs that mint different ids for the same new case compare equal."""
    raw = xml.encode() if isinstance(xml, str) else xml
    root = ET.fromstring(raw)
    names: dict[str, str] = {}

    def norm(v: str) -> str:
        if UUID_RE.match(v or "") and v not in known_ids:
            names.setdefault(v, f"<new-{len(names) + 1}>")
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
