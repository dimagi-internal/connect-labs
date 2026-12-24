"""Running a form over a set of answers, as commcare-core would, to get its submission.

A `Form` is one run: the instance opened for a user (starting values, ``xforms-ready``, relevance and
calculates), the answers applied in the form's order with every calculation that follows from each, the
checks (required, constraint, choices, entry counts) and what a save adds. `contract.py` says what the
form is; this module holds what it is now.
"""

from __future__ import annotations

import uuid as uuidlib
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from dataclasses import dataclass, field, fields, replace
from datetime import datetime, timezone
from typing import Any

from . import contract as C
from . import files, values, xpath
from .contract import Contract, ContractError, Names, Question, Repeat, Scope
from .xpath import Attr, Context, Node

#: Longest answer accepted for one question.
MAX_ANSWER = 10_000
#: Most entries one submission may have, over all its repeats. Past it the submission is refused.
MAX_ENTRIES = 1_000

NOT_ASKED = "This question isn't asked for these answers."


class FormNode(Node):
    """A node of the form itself: what `Node` has, with its own relevance and typed attributes."""

    __slots__ = ("own", "off", "attr_values", "attr_ns", "added", "order")

    def __init__(self, name: str, ns: str = "", attrs: dict | None = None):
        super().__init__(name, ns, attrs or {})
        self.own = True  # its own relevant expression; `relevant` also counts what it is in
        self.off: set[str] = set()  # attributes that aren't relevant
        self.attr_values: dict[str, Any] = {}
        self.attr_ns: dict[str, str] = {}
        self.added = False  # an entry this run added
        self.order: list[str] = []  # the names of its children, as the form has them

    def attr_value(self, name: str) -> Any:
        value = self.attr_values.get(name)
        return self.attrs.get(name, "") if value is None else value

    def attr_relevant(self, name: str) -> bool:
        return self.relevant and name not in self.off

    def add(self, child: Node) -> Node:
        super().add(child)
        child.settle()
        return child

    def add_entry(self, entry: Node) -> Node:
        """Add a repeat's entry: after the others, or where the form has the repeat when it is the first."""
        self.add(entry)
        if entry.mult == 0 and self.order:
            before = set(self.order[: self.order.index(entry.name)])
            self.children.remove(entry)
            at = max((i for i, c in enumerate(self.children, start=1) if c.name in before), default=0)
            self.children.insert(at, entry)
        return entry

    def show(self, own: bool) -> None:
        self.own = own
        self.settle()

    def settle(self) -> None:
        now = self.own and (self.parent is None or self.parent.relevant)
        if now != self.relevant:
            self.relevant = now
            for c in self.children:
                c.settle()

    def copy(self) -> FormNode:
        out = FormNode(self.name, self.ns, dict(self.attrs))
        out.attr_values, out.attr_ns, out.off = dict(self.attr_values), self.attr_ns, set(self.off)
        out.text, out.value, out.dtype, out.own, out.order = self.text, self.value, self.dtype, self.own, self.order
        for c in self.children:
            out.add(c.copy())
        return out


def walk(node: Node) -> Iterator[Node]:
    yield node
    for c in node.children:
        yield from walk(c)


@dataclass
class Session:
    """The session a form runs in, chosen by the server: never by the browser."""

    user_id: str
    username: str
    device_id: str
    app_version: str
    data: dict[str, str]  # session datums: case_id, case_id_new_<type>_0, ...
    casedb: Node  # `casedb.casedb`
    now: datetime
    tz: timezone = timezone.utc
    uuid: Any = None
    user_data: dict[str, str] = field(default_factory=dict)
    language: str = ""
    window_width: str = ""
    here: str = ""  # where the browser is, if it said
    #: The data restore sends a device under an address (``jr://fixture/item-list:towns``), or None.
    outside: Any = lambda src: None
    #: What a web address the form's design names answers: ``(address, [(name, value)])`` to text, or None.
    fetch: Any = lambda address, params: None
    #: The files sent with the answers, by the name an answer refers to them by. None: not sent (a check).
    files: dict[str, files.File] | None = field(default_factory=dict)


def session_instance(session: Session) -> Node:
    root = Node("session")
    data = root.add(Node("data"))
    data.open = True
    for k, v in session.data.items():
        data.add(Node(k, text=v))
    ctx = root.add(Node("context"))
    for k, v in (
        ("deviceid", session.device_id),
        ("appversion", session.app_version),
        ("username", session.username),
        ("userid", session.user_id),
        ("drift", "0"),
        ("window_width", session.window_width),
        ("applanguage", session.language),
    ):
        ctx.add(Node(k, text=v))
    user = root.add(Node("user", children=[Node("data", open=True)])).children[0]
    for k, v in session.user_data.items():
        user.add(Node(k, text=v))
    return xpath.document(root)


def plain_tree(el: ET.Element) -> Node:
    """Data a form reads (a lookup table, an inline instance), as nodes."""
    ns, name = C._local(el.tag)
    node = Node(name, ns, {C._local(k)[1]: v for k, v in el.attrib.items()}, [plain_tree(c) for c in el])
    if not len(el):
        node.text = (el.text or "").strip()
    return node


class Outside(dict):
    """The instances a form (or its entry in the app's suite) declares, by id, each read when the logic
    first uses it."""

    def __init__(self, sources: dict[str, ET.Element | str], session: Session):
        super().__init__()
        self.sources, self.session = sources, session

    def get(self, iid: str, default=None) -> Node | None:
        if iid not in self and iid in self.sources:
            self[iid] = self._read(self.sources[iid])
        return super().get(iid, default)

    def _read(self, src: ET.Element | str) -> Node:
        if src == C.CASEDB:
            return self.session.casedb
        if src == C.SESSION:
            return session_instance(self.session)
        if isinstance(src, str):
            address, src = src, self.session.outside(src)
            if src is None:
                raise xpath.EvalError(f"it reads {address}, which this project or worker doesn't have.")
        if isinstance(src, Node):
            return xpath.document(src)
        return xpath.document(plain_tree(src))


@dataclass(eq=False)
class _Given:
    """The answers for one scope (the form, or one entry), and what is still to apply."""

    scope: Scope
    label: str  # "" or "visits[0]."
    node: Node | None = None
    values: dict[Question, Any] = field(default_factory=dict)
    lists: dict[Repeat, list[_Given]] = field(default_factory=dict)
    key: str | None = None  # the entry's @id, when the answers name it
    waiting: set = field(default_factory=set)

    def where(self, item: Question | Repeat) -> str:
        return self.label + item.id


class Form:
    """One run of a form: the instance Formplayer would hold for the same answers."""

    def __init__(self, contract: Contract, session: Session):
        if not contract.eligible:
            raise ContractError({}, "This form can't be submitted directly: " + "; ".join(contract.unsupported))
        self.contract = contract
        self.session = session
        self.claims: list[str] = []  # cases to claim for the user before the form is saved (`suite`)
        self.errors: dict[str, str] = {}
        self.answered: list[tuple[Question, Node, str]] = []
        self.entries = 0
        self.attached: dict[str, tuple[str, Node]] = {}  # a sent file: the name it is stored under, and where
        self.root = self._tree(contract.skeleton, ())
        self.doc = FormNode("")
        self.doc.add(self.root)
        self._types_of_some()
        self.templates: dict[Names, FormNode] = {}
        self._templates()
        self.copied = self._copied()
        self.ctx = Context(
            main=self.doc,
            instances=Outside(contract.instances, session),
            here=session.here,
            now=session.now,
            tz=session.tz,
            uuid=session.uuid or (lambda: str(uuidlib.uuid4())),
            itext=lambda text_id: contract.itext.get(text_id, f"[itext:{text_id}]"),
            choice_name=self._choice_name,
        )
        for action in contract.actions.get("xforms-ready", ()):
            self._act(action, None)
        self._run(contract.triggers, None)
        self._grow()

    # -- the instance ----------------------------------------------------------

    def _tree(self, el: ET.Element, at: Names) -> FormNode:
        """The form's own instance. A repeat's template goes to its parent's `templates`."""
        ns, name = C._local(el.tag)
        here = at + (name,)
        node = FormNode(name, ns)
        for key, text in el.attrib.items():
            attr_ns, attr = C._local(key)
            if attr_ns == C.NS_JR and attr in ("template", "recordset"):
                continue
            node.attrs[attr], node.attr_values[attr] = self._starting(text, here + ("@" + attr,))
            if attr_ns:
                node.attr_ns[attr] = attr_ns
        for child in el:
            made = self._tree(child, here)
            if made.name not in node.order:
                node.order.append(made.name)
            if child.get(f"{{{C.NS_JR}}}template") is None:
                node.add(made)
            else:
                node.templates[made.name] = made
        node.dtype = self.contract.kinds.get(here, "")
        if not len(el):
            node.text, node.value = self._starting((el.text or "").strip(), here)
        return node

    def _starting(self, text: str, names: Names) -> tuple[str, Any]:
        try:
            return values.read(text, self.contract.kinds.get(names, ""), self.session.tz)
        except ValueError as exc:
            raise ContractError({}, f"The form starts {C.path_text(names)} at {text!r}. {exc}") from None

    def _types_of_some(self) -> None:
        """The types that binds give to some of the nodes at a place."""
        ctx = Context(main=self.doc, instances={}, now=self.session.now, tz=self.session.tz)
        for binds in self.contract.some.values():
            for bind in binds:
                for node in xpath.find(bind.where, ctx.on(self.root)) if bind.kind else ():
                    if isinstance(node, Node):
                        node.dtype = bind.kind
                        try:
                            node.text, node.value = values.read(node.text, bind.kind, self.session.tz)
                        except ValueError as exc:
                            raise ContractError({}, f"The form starts {bind.where} at {node.text!r}. {exc}") from None

    def _kind(self, item: Node | Attr, names: Names) -> str:
        return self.contract.kinds.get(names, "") if isinstance(item, Attr) else item.dtype

    def _rules(self, names: Names, node: Node) -> C.Bind:
        """What the form's binds say of one node."""
        rules = self.contract.bind(names)
        for bind in self.contract.some.get(names, ()):
            if node in self._matching(bind.where):
                said = {f.name: v for f in fields(bind) if (v := getattr(bind, f.name))}
                rules = replace(rules, **said)
        return rules

    def _matching(self, path: xpath.Path) -> list:
        try:
            return list(xpath.find(path, self.ctx.on(None)))
        except xpath.EvalError as exc:
            raise ContractError({}, f"This form's own logic failed: {exc}") from None

    def _templates(self) -> None:
        """Each repeat's template: the one the form gives, or its first entry without its values and the
        entries of repeats inside it."""
        repeats = {r.names for r in self.contract.repeats}

        def trim(node: FormNode, at: Names) -> None:
            node.text, node.value = "", None
            for c in list(node.children):
                if at + (c.name,) in repeats:
                    node.remove(c)
                else:
                    trim(c, at + (c.name,))

        given = self._drop_strays(self.root, (self.root.name,), repeats, True)
        for repeat in self.contract.repeats:  # outer before inner
            names = repeat.names
            holder: Node | None = self.root
            for depth, name in enumerate(names[1:-1], start=2):
                holder = self.templates.get(names[:depth]) or holder.child(name)
                if holder is None:
                    raise ContractError({}, f"The form has no entry to copy for {repeat.path}.")
            found = holder.templates.get(names[-1]) if names in given else None
            if found is None:
                first = next(iter(self._at(names, None)), None)
                if first is None:
                    raise ContractError({}, f"The form has no entry to copy for {repeat.path}.")
                found = first.copy()
                trim(found, names)
                holder.templates[names[-1]] = found
            found.parent = holder
            self.templates[names] = found

    def _drop_strays(self, node: Node, at: Names, repeats: set[Names], allowed: bool) -> set[Names]:
        """Forget templates commcare-core ignores: of what isn't a repeat, or inside an entry that isn't
        itself a template. Returns the places of those that stay."""
        kept = set()
        for name in list(node.templates):
            if at + (name,) not in repeats or not allowed:
                del node.templates[name]
            else:
                kept |= {at + (name,)} | self._drop_strays(node.templates[name], at + (name,), repeats, True)
        for c in node.children:
            here = at + (c.name,)
            kept |= self._drop_strays(c, here, repeats, allowed and here not in repeats)
        return kept

    def _at(self, names: Names, near: Node | Attr | None, wide_from: int | None = None) -> list[Node | Attr]:
        """The nodes at `names`: as far as the way there is the way to `near`, in the entries `near` is
        in (down to level `wide_from`)."""
        here = xpath._place(near)[1] if near is not None else []
        found: list[Node | Attr] = [self.doc]
        same = True
        for i, name in enumerate(names):
            if name.startswith("@"):
                return [Attr(n, name[1:]) for n in found if name[1:] in n.attrs]
            same = same and i < len(here) and here[i].name == name
            if same and here[i].mult >= 0 and (wide_from is None or i < wide_from):
                found = [k for n in found for k in n.named(name)[here[i].mult : here[i].mult + 1]]
            else:
                found = [k for n in found for k in n.named(name)]
        return found

    # -- the form's logic --------------------------------------------------------

    def _eval(self, expr: xpath.Expr, node: Node | Attr | None, candidate: Any = None) -> Any:
        try:
            return xpath.unpack(xpath.evaluate(expr, self.ctx.on(node, candidate)))
        except xpath.EvalError as exc:
            raise ContractError({}, f"This form's own logic failed: {exc}") from None

    def _true(self, expr: xpath.Expr | None, node: Node, candidate: Any = None) -> bool:
        return expr is not None and xpath.to_bool(self._eval(expr, node, candidate))

    def _set(self, item: Node | Attr, text: str, value: Any) -> None:
        if isinstance(item, Attr):
            item.node.attrs[item.name], item.node.attr_values[item.name] = text, value
        else:
            item.text, item.value = text, value

    def _names(self, item: Node | Attr) -> Names:
        return tuple(("@" if x.mult == xpath.ATTRIBUTE else "") + x.name for x in xpath._place(item)[1])

    def _run(self, start: list[C.Trigger], near: Node | Attr | None, new_entry: bool = False) -> None:
        """Run `start` and everything that follows from it, each after what it reads."""
        todo = list(start)
        seen = {id(t) for t in todo}
        for t in todo:  # grows as it goes
            for d in t.down_new if new_entry else t.down:
                if id(d) not in seen:
                    seen.add(id(d))
                    todo.append(d)
        for t in self.contract.triggers:
            if id(t) in seen:
                places = self._at(t.context, near, t.wide_from)
                if t.where is not None:
                    some = self._matching(t.where)
                    places = [p for p in places if p in some]
                for place in places:
                    self._run_one(t, place)

    def _run_one(self, t: C.Trigger, place: Node | Attr) -> None:
        if t.at == t.context:
            node = place
        else:
            node = next(iter(self._at(t.at, place)), place)
        result = self._eval(t.expr, node)
        for names in t.targets:
            for target in self._at(names, place):  # every entry under `place`, not only the one `node` is in
                if t.kind == "calculate":
                    try:
                        self._set(target, *values.computed(result, self._kind(target, names)))
                    except xpath.EvalError as exc:
                        raise ContractError({}, str(exc)) from None
                elif isinstance(target, Attr):
                    (target.node.off.discard if xpath.to_bool(result) else target.node.off.add)(target.name)
                else:
                    target.show(xpath.to_bool(result))

    def _changed(self, item: Node | Attr) -> None:
        self._run(self.contract.readers.get(self._names(item), []), item)

    def _act(self, action: C.Action, near: Node | None, only_in: Node | None = None) -> list[C.Trigger]:
        """One ``setvalue``. With `only_in`, only when its target is inside that entry. Returns the
        triggers its target sets off."""
        if any(s.predicates for s in action.target.steps):
            try:
                found = list(xpath.find(action.target, self.ctx.on(near)))
            except xpath.EvalError as exc:
                raise ContractError({}, f"This form's own logic failed: {exc}") from None
        else:
            found = self._at(action.names, near)
        if only_in is not None:
            found = [f for f in found if self._inside(f, only_in)]
        if len(found) > 1 and any(s.predicates for s in action.target.steps):
            raise ContractError({}, f"The form sets one value on several places ({action.target}).")
        if len(found) != 1:
            return []  # nothing there now, or no one entry it could mean
        (target,) = found
        kind = self._kind(target, action.names)
        if action.address:
            given = [c for n in self._at(action.sends, None) for c in n.children if c.text] if action.sends else []
            text = self.session.fetch(action.address, [(c.name, c.text) for c in given])
            if text is None:
                return []  # as in Web Apps: no answer, no change
            try:
                self._check_text(text)
            except ValueError as exc:
                raise ContractError({}, f"The form can't take what {action.address} answers: {exc}") from None
        else:
            text, _ = values.computed(self._eval(action.value, target), "" if kind == "xsd:decimal" else kind)
        try:
            self._set(target, *values.read(text, kind, self.session.tz))
        except ValueError as exc:
            raise ContractError({}, f"The form sets {C.path_text(action.names)} to {text!r}. {exc}") from None
        self._changed(target)
        return self.contract.readers.get(action.names, [])

    @staticmethod
    def _inside(item: Node | Attr, holder: Node) -> bool:
        node = item.node if isinstance(item, Attr) else item
        while node is not None and node is not holder:
            node = node.parent
        return node is holder

    # -- repeats ---------------------------------------------------------------------

    def _holder(self, repeat: Repeat, near: Node | None) -> Node | None:
        return next(iter(self._at(repeat.names[:-1], near)), None)

    def _add_entry(self, repeat: Repeat, holder: Node) -> Node:
        self.entries += 1
        if self.entries > MAX_ENTRIES:
            raise ContractError({}, f"A form can't have more than {MAX_ENTRIES:,} entries in its lists.")
        entry = self.templates[repeat.names].copy()
        entry.added = True
        holder.add_entry(entry)
        done: set[int] = set()
        for action in self.contract.actions.get("jr-insert", ()):
            done |= {id(t) for t in self._act(action, entry, only_in=entry)}
        self._changed(entry)
        inside = [t for t in self.contract.triggers if id(t) not in done
                  and any(n[: len(repeat.names)] == repeat.names for n in t.targets)]  # fmt: skip
        self._run(inside, entry, new_entry=True)
        return entry

    def _remove_entry(self, entry: Node, names: Names) -> None:
        holder = entry.parent
        holder.remove(entry)
        # what read the entry reads the rest now; run it for the list as a whole
        self._run(self.contract.readers.get(names, []) + [
            t for t in self.contract.triggers if any(r[: len(names)] == names for r in t.reads)], holder)  # fmt: skip

    def _count(self, repeat: Repeat, holder: Node) -> int:
        """What ``jr:count`` says now, for the repeat inside `holder`."""
        found = self._at(repeat.count, holder)
        if not found:
            return 0
        item = found[0]
        text = item.node.attrs[item.name] if isinstance(item, Attr) else item.text
        try:
            return max(0, int(values.read(text, "xsd:int", self.session.tz)[1] or 0))
        except ValueError:
            raise ContractError(
                {}, f"The form asks for {text!r} entries of {repeat.path}, which isn't a number."
            ) from None

    def _grow(self) -> bool:
        """Give every counted repeat the entries its count asks for. Entries are only added: a count that
        falls takes back the ones it added."""
        changed = False
        for repeat in self.contract.repeats:
            if repeat.count is None:
                continue
            for holder in self._at(repeat.names[:-1], None):
                wanted = self._count(repeat, holder)
                while len(holder.named(repeat.names[-1])) < wanted:
                    self._add_entry(repeat, holder)
                    changed = True
                    wanted = self._count(repeat, holder)
                while (have := holder.named(repeat.names[-1])) and len(have) > wanted and have[-1].added:
                    self._remove_entry(have[-1], repeat.names)
                    changed = True
        return changed

    # -- answers -----------------------------------------------------------------------

    def answer(self, answers: dict[str, Any]) -> None:
        """Apply `answers` in the form's order, as a person answering top to bottom would, and refuse
        anything the form wouldn't accept. ``{question: value}``; a repeat's value is a list with
        one such dict for each entry, in order. A question that only a LATER answer makes relevant
        is applied on a further pass, once that answer is in (a person scrolling back up); one that
        is still not asked at the end is refused."""
        self._apply(answers)
        self._stop_on_errors()

    def _apply(self, answers: dict[str, Any], check: bool = False) -> None:
        """`answer`, leaving what it refused in `errors`. `check`: go on past answers that can't be read."""
        self.errors = {}
        given = self._read(self.contract.form, answers, "")
        if self.errors and not check:
            return
        given.node = self.root
        while True:
            moved = self._fill(given)
            moved = self._grow() or moved
            if not moved:
                break
        self._leftover(given)

    def _stop_on_errors(self) -> None:
        if self.errors:
            raise ContractError(self.errors)

    def _read(self, scope: Scope, answers: Any, label: str) -> _Given:
        """Match a dict of answers to the scope's questions."""
        given = _Given(scope, label)
        if not isinstance(answers, dict):
            self.errors[label.rstrip(".") or "answers"] = "Each entry has to be a set of answers."
            return given
        for name, value in answers.items():
            item = scope.keys.get(name)
            if name == "@id" and scope is not self.contract.form and isinstance(value, str):
                given.key = value
            elif item is None:
                self.errors[f"{label}{name}"] = (
                    "This form has no such question (computed and case values can't be answered).")  # fmt: skip
            elif item in given.waiting:
                self.errors[given.where(item)] = "This question is answered twice."
            elif isinstance(item, Question):
                given.values[item] = value
                given.waiting.add(item)
            elif value is not None and not isinstance(value, list):
                self.errors[given.where(item)] = "A list of entries is needed."
            else:
                given.lists[item] = [
                    self._read(item.scope, entry, f"{given.where(item)}[{_entry_name(item, entry, i)}].")
                    for i, entry in enumerate(value or [])
                ]
                given.waiting.add(item)
                if item.keyed and any(g.key is None for g in given.lists[item]):
                    self.errors[given.where(item)] = 'Each entry has to say which one it is, as "@id".'
        return given

    def _shown(self, item: Question | Repeat, near: Node) -> list[Question | Repeat]:
        """The controls for one place (nearly always just one) that every group around them lets show."""
        return [way for way in (item, *item.also)
                if all(n.relevant for names in way.groups for n in self._at(names, near))]  # fmt: skip

    def _asked(self, item: Question | Repeat, near: Node) -> bool:
        """Whether Web Apps would show this now: it and every group around it is relevant."""
        if not self._shown(item, near):
            return False
        if isinstance(item, Repeat):
            holder = self._holder(item, near)
            relevant = self.contract.bind(item.names).relevant
            if holder is None or not holder.relevant:
                return False
            return relevant is None or bool(holder.named(item.names[-1])) or self._true(relevant, holder)
        node = next(iter(self._at(item.names, near)), None)
        return node is not None and node.relevant and near.relevant

    def _fill(self, given: _Given) -> bool:
        """Apply what can be applied now. True if anything was."""
        moved = False
        for item in given.scope.items:
            if isinstance(item, Repeat):
                moved = self._fill_repeat(item, given) or moved
            elif item in given.waiting and self._asked(item, given.node):
                given.waiting.discard(item)
                moved = True
                self._answer(item, given)
            elif item in given.waiting and given.values[item] in (None, "", []):
                given.waiting.discard(item)  # nothing asked, nothing said
        return moved

    def _fill_repeat(self, repeat: Repeat, given: _Given) -> bool:
        if repeat not in given.lists:
            return False
        moved, entries = False, given.lists[repeat]
        if repeat in given.waiting:
            if not self._asked(repeat, given.node):
                if not entries:
                    given.waiting.discard(repeat)
                return False
            holder = self._holder(repeat, given.node)
            name = repeat.names[-1]
            if repeat.count is not None:
                self._grow()
            elif repeat.fixed:
                if len(entries) > len(holder.named(name)):
                    self.errors[given.where(repeat)] = f"This list always has {_entries(len(holder.named(name)))}."
                    given.waiting.discard(repeat)
                    return True
            else:
                while len(holder.named(name)) > len(entries):
                    self._remove_entry(holder.named(name)[-1], repeat.names)
                while len(holder.named(name)) < len(entries):
                    self._add_entry(repeat, holder)
            have = holder.named(name)
            for i, entry in enumerate(entries):
                if entry.node is None or entry.node.parent is None:
                    found = have[i] if i < len(have) else None
                    if repeat.keyed:
                        found = next((n for n in have if n.attrs.get("id") == entry.key), None)
                    entry.node = found
                    moved = moved or found is not None
            if all(e.node is not None for e in entries):
                given.waiting.discard(repeat)
        for entry in entries:
            if entry.node is not None and entry.node.parent is not None:
                moved = self._fill(entry) or moved
        return moved

    def _answer(self, q: Question, given: _Given) -> None:
        (node,) = self._at(q.names, given.node)
        where = given.where(q)
        if self._true(self._rules(q.names, node).readonly, node):
            self.errors[where] = "This question can't be changed."
            return
        refused, way = [], None
        for control in self._shown(q, given.node):  # any control on the place may give the answer
            try:
                text, value = self._clean(control, given.values[q], node)
                way = control
                break
            except ContractError:
                raise
            except ValueError as exc:
                refused.append(str(exc))
        if way is None:
            self.errors[where] = refused[0]
            return
        self.answered.append((way, node, where))
        if text == node.text and not (way.itemset and way.itemset.copy):
            return
        if way.itemset and way.itemset.copy:
            self._copy_choices(way, node, text)
        else:
            self._set(node, text, value)
            self._changed(node)
        for action in way.changed:
            self._act(action, node)

    def _leftover(self, given: _Given) -> None:
        for item in given.scope.items:
            if isinstance(item, Repeat) and item in given.lists:
                entries = given.lists[item]
                if item in given.waiting:
                    if not self._asked(item, given.node):
                        self.errors[given.where(item)] = "This list isn't asked for these answers."
                        continue
                    have = len(self._holder(item, given.node).named(item.names[-1]))
                    for e in entries:
                        if e.node is None:
                            self.errors[e.label.rstrip(".")] = (
                                f"This list has no entry {e.key!r}." if item.keyed
                                else f"This list has {_entries(have)}, set by the form.")  # fmt: skip
                for e in entries:
                    if e.node is not None:
                        self._leftover(e)
                if item.keyed and len({id(e.node) for e in entries if e.node}) < sum(
                    e.node is not None for e in entries
                ):
                    self.errors[given.where(item)] = 'Two entries have the same "@id".'
            elif item in given.waiting:
                self.errors[given.where(item)] = NOT_ASKED

    # -- one answer -----------------------------------------------------------------------

    def _clean(self, q: Question, value: Any, node: Node) -> tuple[str, Any]:
        """One answer, checked against the question's type and choices, as the node's text and value."""
        several = q.control in ("select", "rank")
        if value is None or value == "" or value == [] and several:
            return "", None
        if several:
            return self._clean_several(q, value, node)
        if q.control == "trigger":
            if value is not True and value != "OK":
                raise ValueError("Only true (it was acknowledged) can be sent here.")
            return "OK", "OK"
        if q.control == "upload":
            return self._clean_file(q, value, node)
        if isinstance(value, bool):
            if node.dtype != "xsd:boolean":
                raise ValueError("This answer isn't the right kind of value.")
            return ("1", True) if value else ("0", False)
        if isinstance(value, float):
            text = xpath.to_string(value)
        elif isinstance(value, (str, int)):
            text = str(value).strip()
        else:
            raise ValueError("This answer isn't the right kind of value.")
        self._check_text(text)
        if text == "":
            return "", None
        if q.control == "select1":
            if text not in dict(self._choices(q, node)):
                raise ValueError(f"{text!r} isn't one of this question's choices.")
            return text, text
        text, held = values.read_answer(text, node.dtype, self.session.tz)
        if q.control == "range":
            low, high = (float(s) if s else None for s in q.span)
            if (low is not None and float(text) < low) or (high is not None and float(text) > high):
                raise ValueError(f"A number from {q.span[0]} to {q.span[1]} is needed.")
        return text, held

    def _clean_file(self, q: Question, value: Any, node: Node) -> tuple[str, Any]:
        name = value.get("file") if isinstance(value, dict) and set(value) == {"file"} else None
        if not isinstance(name, str) or not name:
            raise ValueError('A file is needed, as {"file": its name in the request}.')
        if self.session.files is None:
            self._check_text(name)
            return name, name
        sent = self.session.files.get(name)
        if sent is None:
            raise ValueError(f"The request has no file {name!r}.")
        if name in self.attached:
            raise ValueError("This file is already the answer to another question.")
        files.check(sent, q.takes)
        stored = files.stored_name(sent)
        self.attached[name] = (stored, node)
        return stored, stored

    def attachments(self) -> dict[str, files.File]:
        """The files to store with the form, by the name the form gives them."""
        return {stored: self.session.files[name] for name, (stored, node) in self.attached.items()
                if node.relevant and node.text == stored}  # fmt: skip

    def _check_text(self, text: str) -> None:
        if len(text) > MAX_ANSWER:
            raise ValueError("This answer is too long.")
        if any(ord(c) < 32 and c not in "\t\n\r" or 0xD800 <= ord(c) < 0xE000 or c in "\ufffe\uffff" for c in text):
            raise ValueError("This answer has characters that can't be sent.")

    def _clean_several(self, q: Question, value: Any, node: Node) -> tuple[str, Any]:
        chosen = value.split() if isinstance(value, str) else value
        if not isinstance(chosen, list) or not all(
            isinstance(v, (str, int)) and not isinstance(v, bool) for v in chosen
        ):
            raise ValueError("A list of choices is needed.")
        chosen = [str(v).strip() for v in chosen]
        allowed = [v for v, _ in self._choices(q, node)]
        for v in chosen:
            if v not in allowed:
                raise ValueError(f"{v!r} isn't one of this question's choices.")
        if len(set(chosen)) != len(chosen):
            raise ValueError("A choice is listed twice.")
        if q.control == "rank" and set(chosen) != set(allowed):
            raise ValueError("Every choice has to be put in order.")
        text = " ".join(chosen)
        return text, text

    def options(self, q: Question, node: Node) -> list[tuple[str, str]]:
        """A question's choices now, ``(value, label)``: its list, or what its data gives."""
        return list(dict.fromkeys(o for c in (q, *q.also) for o in self._choices(c, node)))

    def _choices(self, control: Question, node: Node) -> list[tuple[str, str]]:
        """One control's own choices."""
        if control.itemset is None:
            return control.options
        return control.options + [(value, label) for value, label, _ in self._itemset(control.itemset, node)]

    def _itemset(self, itemset: C.Itemset, node: Node) -> list[tuple[str, str, Node]]:
        try:
            found = xpath.find(itemset.nodes, self.ctx.on(node))
            if found.invalid:
                raise xpath.EvalError(f"its choices come from {found.invalid}, which isn't there.")
            rows = []
            for i, item in enumerate(found):
                here = self.ctx.on(item)
                label = xpath.to_string(xpath.evaluate(itemset.label, here))
                value = (
                    f"dynamic:{i}" if itemset.value is None else xpath.to_string(xpath.evaluate(itemset.value, here))
                )
                sort = xpath.to_string(xpath.evaluate(itemset.sort, here)) if itemset.sort is not None else ""
                rows.append((sort, value, label, item))
        except xpath.EvalError as exc:
            raise ContractError({}, f"This form's own logic failed: {exc}") from None
        if itemset.sort is not None:
            rows.sort(key=lambda r: xpath._utf16(r[0]))
        return [(value, label, item) for _, value, label, item in rows]

    def _copied(self) -> dict[Names, FormNode]:
        """What a chosen item is copied into, for each itemset that copies."""
        out = {}
        for q in self.contract.form.walk():
            if isinstance(q, Question) and q.itemset and q.itemset.copy:
                place = next((c for n in self._at(q.names, None) for c in n.named(q.itemset.copy[-1])), None)
                for holder in [] if place else self.templates.values():
                    names = self._names(holder)
                    if q.names[: len(names)] == names:
                        at = holder
                        for name in (*q.names[len(names) :], q.itemset.copy[-1]):
                            at = at and at.child(name)
                        place = place or at
                if place is None:
                    raise ContractError({}, f"The form has nowhere to copy the items chosen for {q.path}.")
                out[q.names] = place.copy()
        return out

    def _copy_choices(self, q: Question, node: Node, text: str) -> None:
        """An itemset with ``<copy>``: the chosen items themselves go under the question."""
        name = q.itemset.copy[-1]
        for old in list(node.named(name)):
            node.remove(old)

        def filled(place: FormNode, item: Node) -> FormNode:
            for c in list(place.children):
                for extra in item.named(c.name)[1:]:
                    place.add(filled(c.copy(), extra))
                if source := item.child(c.name):
                    filled(c, source)
            if not place.children:
                place.text, place.value = values.read(item.text, place.dtype, self.session.tz)
            return place

        items = {value: item for value, _, item in self._itemset(q.itemset, node)}
        for value in text.split() if q.control == "select" else [text] if text else []:
            node.add(filled(self.copied[q.names].copy(), items[value]))
        self._changed(node)
        self._run([t for t in self.contract.triggers
                   if any(r[: len(q.names)] == q.names for r in (*t.reads, *t.targets))], node)  # fmt: skip

    def _choice_name(self, value: str, path: str, ctx: Context) -> str:
        """``jr:choice-name(value, '/data/question')``: a choice's label."""
        parsed = xpath.parse(path)
        if not isinstance(parsed, xpath.Path):
            return ""
        near = ctx.original or ctx.node
        found = list(xpath.find(parsed, ctx.on(near)))
        if not found or isinstance(found[0], Attr):
            return ""
        names = self._names(found[0])
        q = next((i for i in self.contract.form.walk() if isinstance(i, Question) and i.names == names), None)
        return dict(reversed(self.options(q, found[0]))).get(value, "") if q else ""

    # -- the whole form ----------------------------------------------------------------------

    def validate(self) -> None:
        """Required, constraint and choices, on every question asked, as a submit checks them."""
        self.errors = {}
        self._validate_all()
        for name in self.session.files or {}:
            if name not in self.attached:
                self.errors.setdefault(name, "This file was sent, but no answer refers to it.")
        self._stop_on_errors()

    def _validate_all(self) -> None:
        self._validate(self.contract.form, self.root, "")
        for q, node, where in self.answered:
            if q.itemset and node.text and not q.itemset.copy and where not in self.errors and node.relevant:
                allowed = dict(self._choices(q, node))
                chosen = node.text.split() if q.control == "select" else [node.text]
                if any(v not in allowed for v in chosen):
                    self.errors[where] = "This isn't one of the question's choices for these answers."

    def check(self, answers: dict[str, Any]) -> dict:
        """What the form makes of `answers` so far, for a screen being filled in: which questions are
        asked now, what each holds (a default or a calculated value included), the choices that come
        from data, and what a save would refuse. ``{questions, choices, errors}``; a question or repeat
        is named as errors name it (``visits[0].town``)."""
        self._apply(answers, check=True)
        refused, self.errors = self.errors, {}
        self._validate_all()
        out = {"questions": {}, "choices": {}, "errors": {**self.errors, **refused}}
        self._state(self.contract.form, self.root, "", out, {})
        return out

    def _state(self, scope: Scope, near: Node, label: str, out: dict, lists: dict) -> None:
        for item in scope.items:
            where, asked = label + item.id, self._asked(item, near)
            state = out["questions"][where] = {"asked": asked}
            if not asked:
                continue
            if isinstance(item, Repeat):
                have = self._holder(item, near).named(item.names[-1])
                state["entries"] = [e.attrs.get("id", "") for e in have] if item.keyed else len(have)
                for i, entry in enumerate(have):
                    key = entry.attrs.get("id", "") if item.keyed else i
                    self._state(item.scope, entry, f"{where}[{key}].", out, lists)
                continue
            (node,) = self._at(item.names, near)
            bind = self._rules(item.names, node)
            state["value"] = node.text.split() if item.control in ("select", "rank") else node.text
            state["required"] = self._true(bind.required, node)
            state["readonly"] = self._true(bind.readonly, node)
            if any(c.itemset for c in (item, *item.also)):
                options = tuple(self.options(item, node))
                # entries often share one long list: it is given once, under the first to have it
                state["choices"] = lists.setdefault(options, where)
                if state["choices"] == where:
                    out["choices"][where] = [{"value": v, "label": lbl} for v, lbl in options]

    def _validate(self, scope: Scope, near: Node, label: str) -> None:
        for item in scope.items:
            if not self._asked(item, near):
                continue
            where = label + item.id
            if isinstance(item, Repeat):
                for i, entry in enumerate(self._holder(item, near).named(item.names[-1])):
                    self._validate(item.scope, entry, f"{where}[{entry.attrs['id'] if item.keyed else i}].")
                continue
            (node,) = self._at(item.names, near)
            bind = self._rules(item.names, node)
            if node.text == "" and not node.children:
                if self._true(bind.required, node):
                    self.errors[where] = bind.required_msg or "An answer is required."
            elif bind.constraint is not None and not self._true(
                bind.constraint, node, xpath.node_value(node, self.ctx)
            ):
                self.errors[where] = bind.constraint_msg or item.constraint_msg or "This answer isn't allowed."

    def finalize(self, meta_location: str | None = None) -> None:
        """What a submit does last: ``xforms-revalidate`` (timeEnd, drift) and what follows from it
        (``date_modified`` follows ``timeEnd``). ``meta/location`` is written as Formplayer writes a
        location the browser supplied."""
        for action in self.contract.actions.get("xforms-revalidate", ()):
            self._act(action, None)
        if meta_location:
            for loc in self._at((self.root.name, "meta", "location"), None):
                if not loc.text:
                    self._set(loc, meta_location, meta_location)
                    self._changed(loc)

    # -- output --------------------------------------------------------------------------------

    def xml(self) -> bytes:
        """The instance as commcare-core writes it: nodes that aren't relevant left out."""
        return b"<?xml version='1.0' ?>" + ET.tostring(_element(self.root), encoding="utf-8")

    def case_transactions(self) -> list[dict]:
        """``[{case_id, create?, update, close, index}]`` for every relevant case block, for display and audit."""
        out = []
        for n in walk(self.root):
            if n.ns == C.NS_CASE and n.name == "case" and n.relevant:
                tx = {"case_id": n.attrs.get("case_id", ""), "update": {}, "close": False, "index": {}}
                for part in n.children:
                    if not part.relevant:
                        continue
                    if part.name in ("create", "update"):
                        tx[part.name] = {c.name: c.text for c in part.children if c.relevant}
                    elif part.name == "close":
                        tx["close"] = True
                    elif part.name == "attachment":
                        tx["attachment"] = {c.name: c.attrs.get("src", "") for c in part.children if c.relevant}
                    elif part.name == "index":
                        tx["index"] = {c.name: {"case_id": c.text, **c.attrs} for c in part.children if c.relevant}
                out.append(tx)
        return out


def _entry_name(repeat: Repeat, answers: Any, i: int) -> Any:
    """What messages call an entry: its place in the list, or its "@id" where the form gives it one."""
    key = answers.get("@id") if repeat.keyed and isinstance(answers, dict) else None
    return key if isinstance(key, str) else i


def _entries(n: int) -> str:
    return "1 entry" if n == 1 else f"{n} entries" if n else "no entries"


def _element(node: Node) -> ET.Element:
    names = node.attr_ns
    el = ET.Element(f"{{{node.ns}}}{node.name}" if node.ns else node.name,
                    {(f"{{{names[k]}}}{k}" if k in names else k): v for k, v in node.attrs.items()})  # fmt: skip
    if node.children:
        el.extend(_element(c) for c in node.children if c.relevant)
    elif node.text:
        el.text = node.text
    return el
