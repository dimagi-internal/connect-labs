"""What a person goes through in the app before a form opens: the ``<session>`` of its entry in the build's
``suite.xml``.

An entry's steps run in order, each adding to the session the next ones read:

* **choose** (``<datum nodeset>``): one item of a list, usually a case. The browser names it; it must be in
  the list as the app filters it.
* **choose several** (``<instance-datum>``): a list of items, up to the app's limit.
* **search** (``<query>``): a case search, run by HQ. The browser gives what the person
  typed; the results are what the next choice is made from.
* **compute** (``<datum function>``): a value the server works out, such as a new case's id.

Then the entry's assertions must hold, one of the menus that list the form must show it (``<menu relevant>``,
``<command relevant>``, and the same for the menus above it), and a case the person found by searching is
claimed for them (``<post>``) before the form is saved, as Web Apps claims it when the form opens.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field, replace
from functools import lru_cache
from typing import Any

from . import xpath
from .cases import safe_xml
from .contract import CASEDB, SESSION
from .errors import CASE_NOT_YOURS, FORM_HIDDEN, InvalidInput
from .form import Outside, Session, plain_tree
from .xpath import Expr, Node, Path

#: How many items a person can choose where the app sets no limit (commcare-core's ``DEFAULT_MAX_SELECT_VAL``).
MAX_CHOSEN = 100
#: What joins several values typed for one search field.
SEVERAL = "#,#"

SELECTED, REMOTE, TYPED = (f"jr://instance/{x}/" for x in ("selected-entities", "remote", "search-input"))
RESTATED = "instance('commcaresession')/session/data/"
_CASES_OF_TYPE = re.compile(r"^instance\('casedb'\)/casedb/case\[@case_type='([\w\-]+)'\]")
_PHONE_URL = re.compile(r"^https?://[^/]+(?:/[\w\-./]*?)?/a/([\w.:\-]+)/phone/(\w[\w\-]*)/(?:([\w\-]+)/)?$")
_DAYS = re.compile(r"^(\d{4}-\d\d-\d\d) to (\d{4}-\d\d-\d\d)$")
_DAY_RANGE = re.compile(r"^__range__(\d{4}-\d\d-\d\d)?__(\d{4}-\d\d-\d\d)?$")


@dataclass(frozen=True)
class Data:
    """A value sent with a search or a claim: ``<data key ref>``, or one for each node of ``nodeset``."""

    key: str
    ref: Expr
    nodeset: Expr | None = None
    exclude: Expr | None = None


@dataclass(frozen=True)
class Prompt:
    """A field of a search."""

    key: str
    default: Expr | None = None
    required: Expr | None = None
    required_text: str = ""
    checks: tuple[tuple[Expr, str], ...] = ()  # what must hold, and what to say when it doesn't
    choices: Path | None = None
    value: Expr | None = None
    exclude: Expr | None = None
    hidden: bool = False
    dates: bool = False


@dataclass(frozen=True)
class Step:
    kind: str  # choose, search, compute
    id: str
    nodeset: Path | None = None
    value: Expr | None = None  # choose: of an item; compute: the value itself (None: a new id)
    several: bool = False
    most: int = MAX_CHOSEN
    auto: bool = False  # taken without asking when there is only one
    case_type: str | None = None
    address: tuple[str, str, str] | None = None  # search: project, route, app
    data: tuple[Data, ...] = ()
    prompts: tuple[Prompt, ...] = ()
    cases: bool = False  # what it finds is read as the case list is: a property a case lacks is empty


@dataclass(frozen=True)
class Steps:
    """The steps, what they read, what must hold after them, and the cases to claim."""

    steps: tuple[Step, ...] = ()
    instances: dict[str, str] = field(default_factory=dict)  # id -> address
    must_hold: tuple[tuple[Expr, str], ...] = ()
    claim: tuple[Data, ...] = ()
    claim_when: Expr | None = None
    unsupported: tuple[str, ...] = ()


@dataclass(frozen=True)
class Shown:
    """What has to hold for one menu, or one line of it, to be on the person's screen."""

    when: tuple[Expr, ...]
    must_hold: tuple[tuple[Expr, str], ...] = ()
    instances: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class FormEntry:
    xmlns: str
    location: str  # ./modules-2/forms-0.xml
    command: str  # m2-f0
    before: Steps
    #: The search a person can run from the form's case list for a case that isn't theirs yet.
    search: Steps | None = None
    #: The ways to it through the app's menus: every part of one has to be shown. None: no menu decides.
    ways: tuple[tuple[Shown, ...], ...] | None = None
    unreadable: tuple[str, ...] = ()  # the conditions of its menus this server can't work out

    @property
    def unsupported(self) -> tuple[str, ...]:
        return (*self.before.unsupported, *self.unreadable)

    @property
    def main(self) -> Step | None:
        """The choice a request's ``case_id`` makes."""
        chosen = [s for s in self.before.steps if s.kind == "choose" and not s.several]
        return next((s for s in chosen if s.id == "case_id"), chosen[-1] if chosen else None)

    @property
    def case_type(self) -> str | None:
        return self.main.case_type if self.main else None

    @property
    def new_ids(self) -> tuple[str, ...]:
        return tuple(s.id for s in self.before.steps if s.kind == "compute" and s.value is None)

    def describe(self) -> list[dict]:
        """What a request has to say for the form to open: ``session``, by these ids."""
        looked_up = [s for s in self.search.steps if s.kind == "search"] if self.search else []
        return [
            (
                {
                    "id": s.id,
                    "kind": "choose",
                    "case_type": s.case_type,
                    "several": s.several,
                    **({"max": s.most} if s.several else {}),
                    "automatic": s.auto,
                }
                if s.kind == "choose"
                else {
                    "id": s.id,
                    "kind": "search",
                    "optional": s in looked_up,
                    "fields": [
                        {"key": p.key, "required": p.required is not None, "choices": p.choices is not None}
                        for p in s.prompts
                        if not p.hidden
                    ],
                }
            )
            for s in [*looked_up, *self.before.steps]
            if s.kind != "compute"
        ]


# ---------------------------------------------------------------------------
# Reading the suite
# ---------------------------------------------------------------------------


def parse_suite(content: bytes) -> dict[str, FormEntry]:
    """``{xmlns: FormEntry}`` from a build's ``suite.xml``."""
    root = safe_xml(content, "The app's suite")
    locations = {
        loc.text.strip() for loc in root.iterfind(".//xform/resource/location[@authority='remote']") if loc.text
    } or {loc.text.strip() for loc in root.iterfind(".//xform/resource/location") if loc.text}
    searches = {}
    for el in root.iter("remote-request"):
        command = el.find("command")
        if command is not None:
            searches[(command.get("id") or "").rpartition(".")[2]] = _Reader(el).steps()  # search_command.m0
    menus, out = _Menus(root), {}
    for el in root.iter("entry"):
        xmlns, command = el.findtext("form"), el.find("command")
        if not xmlns or command is None:
            continue
        name = command.get("id") or ""
        ways, unreadable = menus.ways(name)
        if (same := out.get(xmlns.strip())) is not None:  # one form in two menus (a shadow menu): either may show it
            ways = None if ways is None or same.ways is None else (*same.ways, *ways)
        out[xmlns.strip()] = FormEntry(
            xmlns=xmlns.strip(),
            location=_location_for(name, locations),
            command=name,
            before=_Reader(el).steps(),
            search=searches.get(name.partition("-")[0]),
            ways=ways,
            unreadable=unreadable,
        )
    return out


class _Menus:
    """The suite's menus: how a person gets to each form, and when the app shows the way there."""

    def __init__(self, root: ET.Element):
        self.menus = list(root.iter("menu"))
        self.actions = [(_opens(a), a) for a in root.iter("action")]
        # A link at the end of another form, or a smart link that says so, opens a form whatever its menu shows.
        self.linked = set().union(
            *(_opens(e) for e in root.iter("entry")),
            *(_opens(e) for e in root.iter("endpoint") if e.get("respect-relevancy") == "false"),
        )

    def ways(self, command: str) -> tuple[tuple[tuple[Shown, ...], ...] | None, tuple[str, ...]]:
        reader = _Reader(ET.Element("menu"))
        lines = [(m, c) for m in self.menus for c in m.iterfind("command") if c.get("id") == command]
        if not lines or command in self.linked:
            return None, ()
        out = [
            (self.shown(reader, menu, line), *above) for menu, line in lines for above in self.above(reader, menu, ())
        ]
        # A button on a case list opens its form without going through the form's own menu.
        for opens, action in self.actions:
            if command in opens:
                out.append((self.shown(reader, action),))
        return tuple(out), tuple(dict.fromkeys(reader.no))

    def above(self, reader: _Reader, menu: ET.Element, seen: tuple[str, ...]) -> list[tuple[Shown, ...]]:
        """The ways to a menu's own screen, from the app's first one."""
        root = menu.get("root") or "root"
        if (menu.get("id") or "root") == "root" or root == "root" or root in seen:
            return [()]
        parents = [m for m in self.menus if m.get("id") == root]
        return [(self.shown(reader, m), *rest) for m in parents for rest in self.above(reader, m, (*seen, root))] or [
            ()
        ]

    @staticmethod
    def shown(reader: _Reader, box: ET.Element, line: ET.Element | None = None) -> Shown:
        when = (reader.expr(x.get("relevant"), "when the app shows it") for x in (box, line) if x is not None)
        return Shown(
            tuple(e for e in when if e is not None),
            tuple(
                (e, _text_id(a))
                for a in box.iterfind("assertions/assert")
                if (e := reader.expr(a.get("test"), "an assertion")) is not None
            ),
            {i.get("id"): i.get("src") or "" for i in box.iterfind("instance")},
        )


def _opens(el: ET.Element) -> set[str]:
    """The forms an element's ``<stack>`` goes to."""
    named = {(c.get("value") or "").strip("'") for c in el.iterfind("stack/*/command")}
    return {n for n in named if re.match(r"^m\d+-f\d+$", n)}


def _location_for(command_id: str, locations: set[str]) -> str:
    m = re.match(r"^m(\d+)-f(\d+)$", command_id or "")
    if not m:
        return ""
    wanted = f"./modules-{m.group(1)}/forms-{m.group(2)}.xml"
    return wanted if wanted in locations else ""


class _Reader:
    def __init__(self, el: ET.Element):
        self.el, self.no = el, []

    def expr(self, text: str | None, what: str) -> Expr | None:
        if text is None:
            return None
        try:
            return xpath.parse(text)
        except (xpath.Unsupported, xpath.EvalError) as exc:
            self.no.append(f"{what}: {exc}")
            return None

    def steps(self) -> Steps:
        steps = [s for d in self.el.iterfind("session/*") if (s := self.step(d))]
        claim, when = (), None
        post = self.el.find("post")
        if post is not None:
            url = _PHONE_URL.match(post.get("url") or "")
            if not url or url[2] != "claim-case":
                self.no.append(f"data sent to {post.get('url')} before the form opens")
            claim = self.data(post)
            if post.get("relevant") != "$case_id != ''":  # if any are left to claim: `to_claim` sends no blanks
                when = self.expr(post.get("relevant"), "when to claim a case")
        return Steps(
            steps=tuple(steps),
            instances={i.get("id"): i.get("src") or "" for i in self.el.iterfind("instance")},
            must_hold=tuple(
                (e, _text_id(a))
                for a in self.el.iterfind("assertions/assert")
                if (e := self.expr(a.get("test"), "an assertion")) is not None
            ),
            claim=claim,
            claim_when=when,
            unsupported=tuple(self.no),
        )

    def step(self, d: ET.Element) -> Step | None:
        sid = d.get("id") or ""
        if d.tag == "query":
            return self.search(d)
        if d.tag not in ("datum", "instance-datum"):
            self.no.append(f"a {d.tag} step")
            return None
        if function := d.get("function"):
            if function.replace(" ", "") == "uuid()":
                return Step("compute", sid)
            value = self.expr(function, f"session value {sid}")
            return value and Step("compute", sid, value=value)
        if not d.get("nodeset"):
            if d.get("value") != RESTATED + sid:  # a case list opened first states the case again
                self.no.append(f"session value {sid}")
            return None
        nodeset = self.expr(d.get("nodeset"), f"the list for {sid}")
        value = self.expr(d.get("value"), f"the list for {sid}")
        if not isinstance(nodeset, Path) or value is None:
            self.no.append(f"the list for {sid}: {d.get('nodeset')}")
            return None
        kind = _CASES_OF_TYPE.match(d.get("nodeset").strip())
        most = d.get("max-select-value") or ""
        return Step(
            "choose",
            sid,
            nodeset,
            value,
            several=d.tag == "instance-datum",
            auto=d.get("autoselect") in ("true", "True"),
            most=int(most) if most.isdigit() else MAX_CHOSEN,
            case_type=kind[1] if kind else None,
        )

    def data(self, el: ET.Element) -> tuple[Data, ...]:
        out = []
        for d in el.iterfind("data"):
            key = d.get("key") or ""
            ref = self.expr(d.get("ref"), f"{key} of a search")
            if ref is not None:
                out.append(Data(key, ref, self.expr(d.get("nodeset"), key), self.expr(d.get("exclude"), key)))
        return tuple(out)

    def search(self, d: ET.Element) -> Step | None:
        sid = d.get("storage-instance") or ""
        url = _PHONE_URL.match(d.get("url") or "")
        if not url or url[2] not in ("search", "case_fixture", "registry_case"):
            self.no.append(f"a search of {d.get('url')}")
            return None
        prompts = []
        for p in d.iterfind("prompt"):
            key, needed, items = p.get("key") or "", p.find("required"), p.find("itemset")
            required = needed.get("test") if needed is not None else p.get("required")
            prompts.append(
                Prompt(
                    key,
                    self.expr(p.get("default"), key),
                    self.expr(required, key),
                    _text_id(needed) if needed is not None else "",
                    tuple((self.expr(v.get("test"), key), _text_id(v)) for v in p.iterfind("validation")),
                    self.expr(items.get("nodeset"), key) if items is not None else None,
                    self.expr(items.find("value").get("ref"), key) if items is not None else None,
                    self.expr(p.get("exclude"), key),
                    p.get("hidden") == "true",
                    p.get("input") == "daterange",
                )
            )
        return Step(
            "search",
            sid,
            address=(url[1], url[2], url[3] or ""),
            data=self.data(d),
            prompts=tuple(prompts),
            cases=d.get("template") == "case",
        )


def _as_cases(results: Node) -> None:
    results.open = True
    for case in results.named("case"):
        case.open = True
        for index in case.named("index"):
            index.open = True


def _text_id(el: ET.Element) -> str:
    """What an element says: the id of one of the app's strings."""
    locale = el.find(".//locale")
    return "" if locale is None else locale.get("id") or ""


# ---------------------------------------------------------------------------
# Going through the steps
# ---------------------------------------------------------------------------


@dataclass
class Opened:
    """The session a form opens in, and the cases to claim before it is saved."""

    session: Session
    claims: list[str]


def go_through(entry: FormEntry, session: Session, given: Any, source: Any, *, stop_at: str | None = None):
    """Take a form's steps with what the browser gave (``{step id: value}``): `Opened`, or raise
    `InvalidInput`. ``stop_at`` names a search: its results are returned instead, as XML, with the values
    the next step offers."""
    if given is None:
        given = {}
    if not isinstance(given, dict):
        raise InvalidInput("The form's session isn't valid.")
    offered = {s["id"] for s in entry.describe()}
    if unknown := [k for k in given if k not in offered]:
        raise InvalidInput(f"The form doesn't open with {', '.join(map(repr, unknown[:5]))}.")
    held: dict[str, ET.Element] = {}
    outside = session.outside
    read = lru_cache(maxsize=None)(outside)
    session = replace(session, outside=lambda src: held[src] if src in held else read(src))
    claims: list[str] = []
    ways = [entry.before]
    if entry.search and any(s.id in given for s in entry.search.steps if s.kind == "search"):
        ways.insert(0, entry.search)  # look the case up first; then it is one of the person's own
        if entry.search.unsupported:
            raise InvalidInput("This form's search can't be run: " + "; ".join(entry.search.unsupported))
    for way in ways:
        run = _Run(way, session, given, source, held)
        for i, step in enumerate(way.steps):
            if step.kind == "compute":
                run.compute(step)
            elif step.kind == "search":
                results = run.search(step)
                if step.id == stop_at:
                    following = next((s for s in way.steps[i:] if s.kind == "choose"), None)
                    return results, run.list(following) if following else []
            else:
                run.choose(step, main=entry.main if way is entry.before else None, chosen=entry.main)
        if stop_at and way is ways[-1]:
            raise InvalidInput(f"The form has no search {stop_at!r}.")
        found = run.to_claim()
        if found:
            claims += found
            source.lend(found)
        run.assertions()
    run.shown(entry)
    return Opened(session, claims)


class _Run:
    def __init__(self, way: Steps, session: Session, given: dict, source: Any, held: dict):
        self.way, self.session, self.given, self.source, self.held = way, session, given, source, held

    def ctx(self, extra: dict | None = None, instances: dict[str, str] | None = None) -> xpath.Context:
        """Where an expression runs now: a step sees what the ones before it left."""
        known = Outside({**self.way.instances, **(instances or {})}, self.session)
        known.update(extra or {})
        return xpath.Context(
            main=xpath.document(Node("session")),
            instances=known,
            now=self.session.now,
            tz=self.session.tz,
            **({"uuid": self.session.uuid} if self.session.uuid else {}),
        )

    def text(self, e: Expr, ctx: xpath.Context) -> str:
        return xpath.to_string(self.value(e, ctx))

    def value(self, e: Expr, ctx: xpath.Context) -> Any:
        try:
            return xpath.unpack(xpath.evaluate(e, ctx))
        except xpath.EvalError as exc:
            raise InvalidInput(f"The app's menu can't be worked out here: {exc}") from None

    def nodes(self, e: Expr, ctx: xpath.Context) -> list:
        try:
            return list(xpath.evaluate(e, ctx))
        except xpath.EvalError as exc:
            raise InvalidInput(f"The app's menu can't be worked out here: {exc}") from None

    def compute(self, step: Step) -> None:
        self.session.data[step.id] = self.session.uuid() if step.value is None else self.text(step.value, self.ctx())

    # -- choosing ----------------------------------------------------------------------

    def choose(self, step: Step, main: Step | None, chosen: Step | None) -> None:
        what = f"one of your open {step.case_type} cases" if step.case_type else f"in the form's list ({step.id})"
        given = self.given.get(step.id)
        if given is None and main is None and chosen is not None:
            given = self.given.get(chosen.id)  # a search's own choice is the form's case
            if given is None:
                return
        if given in (None, "", []):
            offered = self.list(step) if step.auto else []
            if len(offered) != 1 and not (offered and step.several and len(offered) <= step.most):
                needs = "a case" if step is main else f"a choice of {step.id}"
                raise InvalidInput(f"This form needs {needs}.")
            given = offered if step.several else offered[0]
        wanted = given if step.several else [given]
        if not isinstance(wanted, list) or not all(isinstance(v, str) and 0 < len(v) <= 255 for v in wanted):
            raise InvalidInput(f"{step.id} isn't valid.")
        if len(wanted) > step.most:
            raise InvalidInput(f"Choose at most {step.most} ({step.id}).")
        if len(set(wanted)) != len(wanted):
            raise InvalidInput(f"{step.id} names the same one twice.")
        for v in wanted:
            if not self.offered(step, v):
                raise InvalidInput(f"That isn't {what}.", CASE_NOT_YOURS)
        if not step.several:
            self.session.data[step.id] = given
            return
        self.session.data[step.id] = self.session.uuid()  # the list's own id, as in Web Apps
        self.held[SELECTED + step.id] = results = ET.Element("results", {"id": step.id})
        for v in wanted:
            ET.SubElement(results, "value").text = v

    def list(self, step: Step) -> list[str]:
        ctx = self.ctx()
        return [self.text(step.value, ctx.on(n)) for n in self.nodes(step.nodeset, ctx)]

    def offered(self, step: Step, value: str) -> bool:
        """Whether `value` is in the step's list. A case is looked up by its id, then put to the filters."""
        nodeset, ctx = step.nodeset, self.ctx()
        at = len(nodeset.steps) - 1
        last = nodeset.steps[at]
        by_id = str(step.value) == "./@case_id" and not any(xpath.uses(p, "position") for p in last.predicates)
        if by_id:
            same = Expr(
                "op", "=", (Path(origin="context", steps=(xpath.Step("case_id", attr=True),)), Expr("str", value))
            )
            last = replace(last, predicates=(same, *last.predicates))
            nodeset = replace(nodeset, steps=(*nodeset.steps[:at], last))
        return any(self.text(step.value, ctx.on(n)) == value for n in self.nodes(nodeset, ctx))

    # -- searching ---------------------------------------------------------------------

    def search(self, step: Step) -> ET.Element:
        given = self.given.get(step.id) or {}
        fields = {p.key: p for p in step.prompts}
        if not isinstance(given, dict):
            raise InvalidInput(f"The search {step.id} isn't valid.")
        for key, v in given.items():
            values = v if isinstance(v, list) else [v]
            if key not in fields or fields[key].hidden:
                raise InvalidInput(f"The search has no field {key!r}.")
            if len(values) > MAX_CHOSEN or not all(
                isinstance(x, str) and len(x) <= 1000 and SEVERAL not in x for x in values
            ):
                raise InvalidInput(f"{key} isn't valid.")
        typed: dict[str, str] = {}
        for p in step.prompts:
            v = given.get(p.key)
            if v is None and p.default is not None:
                v = self.text(p.default, self.ctx())
            typed[p.key] = SEVERAL.join(v) if isinstance(v, list) else v or ""
            if p.dates and typed[p.key]:
                days = _DAYS.match(typed[p.key])
                if days:
                    typed[p.key] = f"__range__{days[1]}__{days[2]}"
                elif not _DAY_RANGE.match(typed[p.key]):
                    raise InvalidInput(f"{p.key} takes two dates: YYYY-MM-DD to YYYY-MM-DD.")
        typed = {k: v for k, v in typed.items() if v}
        self.held[TYPED + step.id] = box = ET.Element("input", {"id": step.id})
        for k, v in typed.items():
            ET.SubElement(box, "field", {"name": k}).text = v
        self.held[TYPED.rstrip("/")] = box
        ctx = self.ctx({k: self._node(box) for k in (f"search-input:{step.id}", "search-input")})
        self._check(step, typed, ctx)
        params: dict[str, list[str]] = {}
        for key, v in self._sent(step.data, ctx):
            params.setdefault(key, []).append(v)
        for p in step.prompts:
            if p.key in typed and not (p.exclude is not None and xpath.to_bool(self.value(p.exclude, ctx))):
                for v in typed[p.key].split(SEVERAL):
                    if v not in params.get(p.key, ()):
                        params.setdefault(p.key, []).append(v)
        results = self.source.search(*step.address, params)
        self.held[REMOTE + step.id] = found = plain_tree(results)
        if step.cases:
            _as_cases(found)
        return results

    def _check(self, step: Step, typed: dict[str, str], ctx: xpath.Context) -> None:
        box = ctx.instances[f"search-input:{step.id}"].children[0]
        for p in step.prompts:
            text = typed.get(p.key, "")
            if not text:
                if p.required is not None and xpath.to_bool(self.value(p.required, ctx)):
                    raise InvalidInput(self.source.say(p.required_text) or f"The search needs {p.key}.")
                continue
            if p.choices is not None:
                offered = {self.text(p.value, ctx.on(n)) for n in self.nodes(p.choices, ctx)}
                if not set(text.split(SEVERAL)) <= offered:
                    raise InvalidInput(f"{p.key} isn't one of the choices.")
            here = ctx.on(next(n for n in box.children if n.attrs.get("name") == p.key))
            for test, message in p.checks:
                if not xpath.to_bool(self.value(test, here)):
                    raise InvalidInput(self.source.say(message) or f"{p.key} isn't valid.")

    @staticmethod
    def _node(el: ET.Element) -> Node:
        return xpath.document(plain_tree(el))

    # -- after the steps -----------------------------------------------------------------

    def _sent(self, data: tuple[Data, ...], ctx: xpath.Context):
        for d in data:
            for at in [ctx] if d.nodeset is None else [ctx.on(n) for n in self.nodes(d.nodeset, ctx)]:
                if d.exclude is None or not xpath.to_bool(self.value(d.exclude, at)):
                    yield d.key, self.text(d.ref, at)

    def to_claim(self) -> list[str]:
        ctx = self.ctx()
        if self.way.claim_when is not None and not xpath.to_bool(self.value(self.way.claim_when, ctx)):
            return []
        return [v for key, v in self._sent(self.way.claim, ctx) if key == "case_id" and v]

    def assertions(self) -> None:
        for test, message in self.way.must_hold:
            if not xpath.to_bool(self.value(test, self.ctx())):
                raise InvalidInput(self.source.say(message) or "The app doesn't let you open this form now.")

    def shown(self, entry: FormEntry) -> None:
        """The app has to show the form to this person now, with this case: refuse it otherwise."""
        if entry.ways is None:
            return
        refusal = ""
        for way in entry.ways:
            for part in way:
                ctx = self.ctx(instances={"casedb": CASEDB, "commcaresession": SESSION, **part.instances})
                if not all(xpath.to_bool(self.value(e, ctx)) for e in part.when):
                    break
                failed = next((m for test, m in part.must_hold if not xpath.to_bool(self.value(test, ctx))), None)
                if failed is not None:
                    refusal = refusal or self.source.say(failed)
                    break
            else:
                return
        raise InvalidInput(refusal or "The app doesn't show this form now.", FORM_HIDDEN)
