"""Make generated visits obey the app they claim to come from.

The generator draws every answer from its own distribution, so on its own it deworms
infants, records a half and a whole tablet for one child, and gives a child an age in
months that disagrees with its age in days. A real submission cannot do any of that: the
form hides the question, or computes the value. This pass runs the target form's own
logic over each finished visit:

* an answer to a question the form would not have shown is removed;
* a required question the form would have shown, but the draw left blank, is drawn from
  the same distribution (its shares are shares of the people who were ASKED, so they are
  the right ones to use here; the blanks were mostly the source's own skips);
* a value the form computes is computed.

Expressions run in ``workspace_core.xpath`` (CommCare's semantics, strict). What it does
not implement, and what depends on something a simulated visit does not have (another
case, the submission's id), is left exactly as drawn and named in the report, never
guessed. The child's case is read back from the hidden values the form loads from it.
"""

from __future__ import annotations

import datetime as dt
import math
import random
import re
from collections import Counter
from dataclasses import dataclass
from functools import cached_property
from typing import Any

from connect_labs.workspace_core import xpath as X

from .generator.fixtures.fields import _get_nested, _set_nested, draw_answer
from .generator.fixtures.manifest import Manifest
from .generator.fixtures.schema_loader import QuestionSpec, _hq_walk_question

#: ``instance('casedb')/casedb/case[@case_id = instance('commcaresession')/session/data/<var>]``
_SESSION_CASE = re.compile(
    r"instance\('casedb'\)/casedb/case\[\s*@case_id\s*=\s*"
    r"instance\('commcaresession'\)/session/data/([\w-]+)\s*\]/([\w-]+)"
)
#: The synthetic sibling of the form's own questions that holds the session's case(s).
_CASES = "/data/session_cases__"
_CASE_ONLY = re.compile(rf"^\s*{_CASES}/[\w-]+/[\w-]+\s*$")
_DOB = re.compile(r"^(childs?_)?(dob|date_of_birth|birth_date)$")
_AGE_MONTHS = re.compile(r"^(childs?_)?age_in_months$")
#: A photo is never in a synthetic visit, but the worker did take the required one.
_PHOTO = "photo-taken"
_NO_ANSWER = {"Group", "FieldList", "Repeat", "Trigger"}
_MONTH_DAYS = 30.4375


@dataclass
class _Item:
    path: str  # /data/...
    qtype: str
    spec: QuestionSpec | None
    required: bool
    relevant: X.Expr | None = None
    calculate: X.Expr | None = None
    # Reads something no simulated visit can supply, or uses an unsupported function.
    relevant_unreadable: bool = False
    relevant_reads: frozenset[str] = frozenset()
    calculate_reads: frozenset[str] = frozenset()
    from_case: str | None = None  # the case property this hidden value is a copy of
    gate: bool = False  # some condition reads it
    node: X.Node | None = None
    parent: _Item | None = None

    @cached_property
    def json_path(self) -> str:
        return "form." + self.path[len("/data/") :].replace("/", ".")


@dataclass
class FormLogic:
    """One form, compiled once and run over many visits."""

    items: list[_Item]
    order: list[_Item]
    doc: X.Node
    case_nodes: dict[str, X.Node]


def _localise(expr: str) -> str:
    return _SESSION_CASE.sub(lambda m: f"{_CASES}/{m.group(1)}/{m.group(2)}", expr)


def _parse(expr: str | None) -> tuple[X.Expr | None, bool]:
    if not expr or not str(expr).strip():
        return None, False
    text = _localise(str(expr))
    if "instance(" in text:
        return None, True
    try:
        parsed = X.parse(text)
        return (None, True) if X.uses(parsed, "random") else (parsed, False)
    except X.Unsupported:
        return None, True


def _reads(expr: X.Expr) -> frozenset[str]:
    """The questions an expression reads (``/data/x``)."""
    return frozenset(
        "/" + "/".join(s.name for s in e.steps if not s.attr)
        for e in X.walk(expr)
        if isinstance(e, X.Path) and e.origin == "root"
    )


def _flat(questions: list[dict]) -> list[dict]:
    out = []
    for q in questions or []:
        if isinstance(q, dict):
            out.append(q)
            out.extend(_flat(q.get("children") or []))
    return out


def _node_at(nodes: dict[str, X.Node], path: str) -> X.Node:
    if path not in nodes:
        parent = _node_at(nodes, path.rsplit("/", 1)[0])
        nodes[path] = parent.add(X.Node(name=path.rsplit("/", 1)[1]))
    return nodes[path]


def compile_form(form: dict[str, Any]) -> FormLogic | None:
    """The form's logic, or None when it has none (nothing to enforce)."""
    raw = [q for q in _flat(form.get("questions") or []) if str(q.get("value") or "").startswith("/data/")]
    if not any(q.get("relevant") or q.get("calculate") for q in raw):
        return None
    root = X.Node(name="data")
    nodes = {"/data": root}
    items: dict[str, _Item] = {}
    for q in raw:
        path = q["value"]
        if path in items:
            continue
        specs = _hq_walk_question({**q, "children": None})
        item = _Item(path=path, qtype=q.get("type", ""), spec=specs[0], required=bool(q.get("required")))
        item.relevant, item.relevant_unreadable = _parse(q.get("relevant"))
        item.calculate, _ = _parse(q.get("calculate"))
        if q.get("calculate") and _CASE_ONLY.match(_localise(str(q["calculate"]))):
            item.from_case = _localise(str(q["calculate"])).strip()
        item.relevant_reads = _reads(item.relevant) if item.relevant is not None else frozenset()
        item.calculate_reads = _reads(item.calculate) if item.calculate is not None else frozenset()
        item.node = _node_at(nodes, path)
        items[path] = item
    for item in items.values():
        up = item.path.rsplit("/", 1)[0]
        while up != "/data" and up not in items:
            up = up.rsplit("/", 1)[0]
        item.parent = items.get(up)

    case_nodes: dict[str, X.Node] = {}
    for item in items.values():
        for ref in item.relevant_reads | item.calculate_reads:
            if ref.startswith(_CASES + "/"):
                case_nodes[ref] = _node_at(nodes, ref)
    read_by_conditions = frozenset().union(*(i.relevant_reads for i in items.values()))
    for item in items.values():
        item.gate = item.path in read_by_conditions or item.from_case in read_by_conditions

    # Every item after what it reads. A cycle (a form can hold one) falls back to the
    # order questions are written in.
    order: list[_Item] = []
    state: dict[str, int] = {}

    def visit(item: _Item) -> None:
        if state.get(item.path):
            return
        state[item.path] = 1
        if item.parent is not None:
            visit(item.parent)
        for ref in sorted(item.relevant_reads | item.calculate_reads):
            if ref in items:
                visit(items[ref])
        order.append(item)

    for item in items.values():
        visit(item)
    return FormLogic(items=list(items.values()), order=order, doc=X.document(root), case_nodes=case_nodes)


def _to_text(value: Any) -> str:
    if isinstance(value, float) and math.isnan(value):
        return ""
    return X.to_string(value)


def _put(node: X.Node, value: Any) -> None:
    """Hold a value in the tree; a number keeps being one, so a copy of it is one too."""
    if value is None or isinstance(value, (dict, list)):
        value = ""
    node.text = _to_text(value)
    node.dtype = "xsd:decimal" if isinstance(value, (int, float)) and not isinstance(value, bool) else ""


def _to_json(value: Any) -> Any:
    value = X.unpack(value)
    if isinstance(value, bool):
        return X.to_string(value)
    if isinstance(value, (int, float)):
        if math.isnan(value) or math.isinf(value):
            return ""
        return int(value) if float(value).is_integer() else round(value, 3)
    return X.to_string(value)


def _delete(form_json: dict, dotted: str) -> None:
    """Drop a value, and any group that leaves empty."""
    parts = dotted.split(".")
    chain = [form_json]
    for part in parts[:-1]:
        nxt = chain[-1].get(part)
        if not isinstance(nxt, dict):
            return
        chain.append(nxt)
    chain[-1].pop(parts[-1], None)
    for depth in range(len(chain) - 1, 1, -1):
        if chain[depth]:
            break
        chain[depth - 1].pop(parts[depth - 1], None)


def _agree_on_age(logic: FormLogic, form_json: dict, on: dt.date, rng: random.Random) -> None:
    """A date of birth that gives the age in months the visit already has.

    The registration form computes one from the other; this form only loads both from the
    case, so nothing in it ties them together."""
    dob = next((i for i in logic.items if i.from_case and _DOB.match(i.path.rsplit("/", 1)[1])), None)
    age = next((i for i in logic.items if i.from_case and _AGE_MONTHS.match(i.path.rsplit("/", 1)[1])), None)
    if dob is None or age is None:
        return
    months = X.to_number(_get_nested(form_json, age.json_path) or "")
    if _get_nested(form_json, age.json_path) == 0:
        months = 0.0
    if math.isnan(months) or months < 0:
        return
    first = math.ceil(int(months) * _MONTH_DAYS)
    last = math.ceil((int(months) + 1) * _MONTH_DAYS) - 1
    _set_nested(form_json, dob.json_path, (on - dt.timedelta(days=rng.randint(first, last))).isoformat())


def run_visit(
    logic: FormLogic, form_json: dict, *, now: dt.datetime, distributions: dict, rng: random.Random, tally: Counter
) -> None:
    """Rewrite one visit's ``form_json`` in place so that the form could have produced it."""
    # What gates others has to exist: a visit with no age or no location shows no service at all.
    for item in logic.items:
        dist = distributions.get(item.json_path)
        if item.gate and item.spec.calculated and dist is not None and _get_nested(form_json, item.json_path) is None:
            _set_nested(form_json, item.json_path, draw_answer(item.spec, dist, rng))
    _agree_on_age(logic, form_json, now.date(), rng)

    unknown: set[str] = set()  # paths whose value nobody can say
    for path, node in logic.case_nodes.items():
        node.relevant = True
        _put(node, "")
        unknown.add(path)
    for item in logic.items:
        value = _get_nested(form_json, item.json_path)
        item.node.relevant = True
        _put(item.node, value)
        if item.from_case and value is not None and item.from_case in logic.case_nodes:
            _put(logic.case_nodes[item.from_case], value)
            unknown.discard(item.from_case)
    known_paths = {i.path for i in logic.items} | set(logic.case_nodes)

    ctx = X.Context(main=logic.doc, instances={}, now=now)

    def run(expr: X.Expr, reads: frozenset[str]) -> tuple[Any, bool]:
        if any(r in unknown or r not in known_paths for r in reads):
            return None, False
        try:
            return X.evaluate(expr, ctx), True
        except (X.EvalError, X.Unsupported):
            return None, False

    for item in logic.order:
        shown = item.parent is None or item.parent.node.relevant
        if shown and item.relevant is not None:
            value, ok = run(item.relevant, item.relevant_reads)
            if ok:
                shown = X.to_bool(value)
            elif item.qtype != "Trigger":  # a label: nobody answers it
                tally[f"condition:{item.json_path}"] += 1
        elif shown and item.relevant_unreadable and item.qtype != "Trigger":
            tally[f"condition:{item.json_path}"] += 1
        item.node.relevant = shown
        if item.qtype in _NO_ANSWER:
            continue
        present = _get_nested(form_json, item.json_path)
        if isinstance(present, (dict, list)):
            continue
        if not shown:
            if present is not None:
                _delete(form_json, item.json_path)
                tally["removed"] += 1
            _put(item.node, "")
            continue
        if item.spec.calculated:
            if item.from_case and present is not None:
                continue  # this IS the case's value
            value, ok = None, False
            if item.calculate is not None:
                value, ok = run(item.calculate, item.calculate_reads)
            if ok:
                value = _to_json(value)
                _put(item.node, value)
                if value == "" or _PHOTO in str(value):
                    if present is not None:
                        _delete(form_json, item.json_path)
                elif value != present:
                    _set_nested(form_json, item.json_path, value)
                    tally["computed"] += 1
            elif present is None:
                unknown.add(item.path)
            else:
                tally[f"calculation:{item.json_path}"] += 1
            continue
        if item.spec.kind == "image":
            _put(item.node, _PHOTO if item.required else "")
            continue
        if present in (None, "") and item.required:
            dist = distributions.get(item.json_path)
            if dist is not None:
                value = draw_answer(item.spec, dist, rng)
            elif len(item.spec.choices) == 1:
                value = item.spec.choices[0]  # "OK" / "confirm": the only thing it can be
            else:
                tally[f"unanswered:{item.json_path}"] += 1
                continue
            _set_nested(form_json, item.json_path, value)
            _put(item.node, value)
            tally["answered"] += 1


def _the_visits_form(app_structure: dict, distributions: dict) -> dict | None:
    """The deliver form these visits are submissions of: the one most of their fields are on."""
    best, score = None, 0
    for module in ((app_structure or {}).get("deliver_app") or {}).get("modules") or []:
        for form in module.get("forms") or []:
            paths = {
                "form." + str(q.get("value") or "")[len("/data/") :].replace("/", ".")
                for q in _flat(form.get("questions") or [])
            }
            hits = len(paths & set(distributions))
            if hits > score:
                best, score = form, hits
    return best


def _when(visit: dict) -> dt.datetime:
    day = dt.date.fromisoformat(str(visit["visit_date"])[:10])
    return dt.datetime.combine(day, dt.time(12), tzinfo=dt.UTC)


def apply_form_logic(visits: list[dict], manifest: Manifest, app_structure: dict, *, seed: int) -> dict:
    """Run the target form's logic over every visit, in place. Returns what it did."""
    distributions = dict(manifest.beneficiary_cohorts[0].field_distributions)
    form = _the_visits_form(app_structure, distributions)
    logic = compile_form(form) if form else None
    if logic is None:
        return {"applied": False, "why": "the target form has no conditions or calculations"}
    overrides = {p.id: p.field_overrides or {} for p in manifest.flw_personas}
    tally: Counter = Counter()
    for i, visit in enumerate(visits):
        run_visit(
            logic,
            visit["form_json"],
            now=_when(visit),
            distributions={**distributions, **overrides.get(visit.get("username"), {})},
            rng=random.Random(f"form-logic:{seed}:{i}"),
            tally=tally,
        )

    def named(prefix: str) -> dict[str, int]:
        return {k.split(":", 1)[1]: n for k, n in sorted(tally.items()) if k.startswith(prefix + ":")}

    return {
        "applied": True,
        "form": form.get("name"),
        "answers_removed_form_would_not_ask": tally["removed"],
        "answers_drawn_form_would_require": tally["answered"],
        "values_computed": tally["computed"],
        # Left as drawn / shown / blank, with the number of visits each touched.
        "conditions_not_run": named("condition"),
        "calculations_not_run": named("calculation"),
        "required_left_blank": named("unanswered"),
    }
