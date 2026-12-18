"""CASE STATES: a case's condition as of the report date, declared in the registry.

An indicator counts cases; a FLAG is a bool property; a STATE is a bool property a
person acts on about ONE case -- "this baby is growing well", "this weighing is
hard to believe" -- with what is needed to talk about it. It is the case-level
sibling of an indicator, and like one it is pure registry data: the rule is the
property's SQL (evaluated per case with ``:as_of``, so a saved run holds the state
as of its week), and its ``case_state:`` meta says how to present it:

    properties:
      - name: case_state_weight_check       # the case state's key (a coaching topic key)
        label: 'A weighing that is hard to believe'
        means: 'One weight recorded for this baby is hard to believe ...'
        type: bool
        sql: 'NOT weight_series_believable AND COALESCE(check_date >= ..., FALSE)'
        case_state:
          tone: check                       # celebrate | check | concern | urgent
          priority: 2                       # lower is more urgent; a case's state is
                                            # the true state with the lowest priority
          date: check_date                  # the date the evidence points to (recency, ordering)
          evidence: [step_change_g, step_days, step_from_date, step_to_date, step_rate]
          facts: 'Weight rose {step_change_g|signed} g in {step_days|days} ...'
          picture: {type: series_highlight_step, series: weight, ...}
          coach: {approach: '...', next_steps: '...', limits: '...'}

a registry may say what one line about a case reads (``about``, below), what the case
is called (``case_name``: the first choice whose columns are all set; when none is,
the case's label field), and the per-visit series a case is read with:

    case_about: 'Birth weight {birth_weight_g|grams} g; registered {reg_date|day}; ...'
    case_name:
      - {when: [child_name, mother_name], text: 'Baby {child_name} · mother {mother_name}'}
      - {when: mother_name, text: 'Baby of {mother_name}'}


    case_series:
      - {name: weight, column: visit_weight_g, label: Weight, unit: g, format: grams,
         line: 'weight {value} g', missing: 'weight not recorded'}

``case_state_problems`` / ``case_series_problems`` are part of ``compiler.validate``.
``catalog`` is what a saved run stores (``caseStateCatalog``) and the run tools return;
``case_fields`` is what a case index needs to carry them; ``case_state``, ``facts``
and ``visit_lines`` read one case; ``case_visits`` reads its series. Nothing here
knows what a programme is.
"""

from __future__ import annotations

import datetime as dt
import math
import re
from typing import Any

TONES = ("celebrate", "check", "concern", "urgent")

#: The picture types a state may name, and the keys each takes. Drawn by
#: ``workflow/coach_charts/case_types.py``; every word in a picture is registry data.
PICTURE_TYPES: dict[str, frozenset[str]] = {
    # The series climbing above a reference band, a star at the latest reading, a badge.
    "series_vs_reference": frozenset({"series", "title", "badge", "reference", "gain_label"}),
    # The series with one step ringed and labelled, dashed into and out of it, and a checklist.
    "series_highlight_step": frozenset({"series", "title", "highlight", "checklist_title", "checklist"}),
    # The series against a reference band, with a second series as bars underneath.
    "series_with_bars": frozenset({"series", "title", "reference", "bars", "bars_title"}),
    # A card: the labels a case column lists, why each matters, and what to do.
    "sign_card": frozenset({"title", "badge", "date", "signs", "sign_text", "why", "actions_title", "actions"}),
    # An EMR-style case summary: a banner of facts about the case under the title, and
    # up to four panels in a 2x2 grid, each a kind from PANEL_KINDS.
    # ``lead``: the sentence a WORKER reads under the title (the case card), in their words;
    # the state's ``facts`` (the briefing's, the staff view's) is used when it is absent.
    # ``next_step``: the case card's last line, what the worker does next.
    "case_summary": frozenset({"title", "lead", "banner", "panels", "next_step"}),
}

#: The panels a ``case_summary`` picture may hold, and the keys each takes.
PANEL_KINDS: dict[str, frozenset[str]] = {
    # One case_series as a line: optionally against a reference band from its first
    # reading, a floor or target line (its value a number or one of the registry's
    # constants), a ringed step. `status` words the panel's pill ({bad, good}).
    # `photo` (the case card only): each visit's photo of a form question, and what to
    # ask about the flagged one ({question, label, ask}; `{value}` in ask is its reading).
    "series": frozenset({"series", "title", "reference", "floor", "highlight", "star", "note", "status", "photo"}),
    # One case_series as bars, one per visit (the latest few).
    "bars": frozenset({"series", "title", "last"}),
    # The visits as a timeline: on time or late, the danger-sign check, a referral, the
    # next visit's window (overdue when its column says so) and the last visit's vitals.
    "visits": frozenset(
        {
            "title",
            "timeliness",
            "on_time",
            "danger",
            "danger_yes",
            "referred",
            "referred_yes",
            "due_from",
            "due_to",
            "overdue_days",
            "vitals",
            "status",
        }
    ),
    # A titled numbered list: a checklist, what to do, next steps.
    # `details`, `hint`, `done` (the case card only): a line under each item, one under
    # the title, one when every item is ticked -- the card draws the list as a checklist.
    "list": frozenset({"title", "items", "tone", "details", "hint", "done"}),
    # The labels a case column lists and when, and why each matters.
    "signs": frozenset({"title", "badge", "date", "signs", "sign_text"}),
    # A badge and a few lines worded from the case: milestones, a summary.
    "facts": frozenset({"title", "badge", "lines"}),
}
PANEL_TONES = ("indigo", "sunset", "green")

COACH_KEYS = ("approach", "next_steps", "limits")
#: How many chips a case_summary banner may hold, and panels it may hold.
MAX_BANNER = 8
MAX_PANELS = 4
CASE_STATE_KEYS = frozenset({"tone", "priority", "date", "evidence", "facts", "picture", "coach"})
SERIES_FORMATS = ("number", "grams", "hours", "text")

_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")


def _sql_ident(value: Any, what: str) -> str:
    """``value`` if it is a bare column name, else raise.

    Series names and columns are checked when a registry is saved
    (``case_series_problems``), but a statement is built from whatever document it is
    handed -- an older record, a document mid-edit, a caller that skipped validation --
    so every identifier spliced into SQL is checked again here. Left unquoted on
    purpose: the save check allows mixed case, and quoting would make ``Foo`` stop
    matching the column Postgres folded to ``foo``.
    """
    if not isinstance(value, str) or not _IDENT.match(value):
        raise ValueError(f"{what}: {value!r} is not a single column name")
    return value


_PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)((?:\|[a-z0-9]+)*)\}")
FILTERS = ("int", "1dp", "abs", "signed", "date", "day", "days", "grams", "words", "list")


def _text_problem(value: Any, label: str, limit: int) -> list[str]:
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        return [f"{label}: must be text of 1-{limit} characters"]
    return []


def _template_problems(text: Any, label: str, columns: frozenset[str] | None, limit: int = 600) -> list[str]:
    """A text template -- or a list of ``{when, text}`` choices, the first whose
    ``when`` column is set (true, non-empty) on the case being worded."""
    if isinstance(text, list):
        if not 1 <= len(text) <= 8:
            return [f"{label}: must list 1 to 8 {{when, text}} choices"]
        problems: list[str] = []
        for i, choice in enumerate(text):
            where = f"{label}[{i}]"
            if not isinstance(choice, dict):
                problems.append(f"{where}: must be a mapping of when and text")
                continue
            when = choice.get("when")
            names = when if isinstance(when, list) else [when] if when is not None else []
            if isinstance(when, list) and not 1 <= len(when) <= 4:
                problems.append(f"{where}.when: must name 1 to 4 columns")
            for name in names:
                if columns is not None and name not in columns:
                    problems.append(f"{where}.when: {name!r} is not a column of this registry")
            problems += _template_problems(choice.get("text"), f"{where}.text", columns, limit)
        return problems
    problems = _text_problem(text, label, limit)
    if problems:
        return problems
    for m in _PLACEHOLDER.finditer(text):
        name, filters = m.group(1), [f for f in m.group(2).split("|") if f]
        if columns is not None and name not in columns:
            problems.append(f"{label}: {{{name}}} is not a column of this registry")
        problems += [f"{label}: |{f} is not a filter ({', '.join(FILTERS)})" for f in filters if f not in FILTERS]
    return problems


def _properties(props_doc: dict[str, Any]) -> list[dict]:
    return [p for p in props_doc.get("properties") or [] if isinstance(p, dict) and isinstance(p.get("name"), str)]


def series_names(props_doc: dict[str, Any]) -> set[str]:
    return {s["name"] for s in props_doc.get("case_series") or [] if isinstance(s, dict) and s.get("name")}


def _picture_problems(
    pic: Any, label: str, columns: frozenset[str], series: set[str], constants: dict | None = None
) -> list[str]:
    if not isinstance(pic, dict) or pic.get("type") not in PICTURE_TYPES:
        return [f"{label}: must be a mapping whose type is one of {', '.join(PICTURE_TYPES)}"]
    allowed = PICTURE_TYPES[pic["type"]] | {"type"}
    problems = [f"{label}.{k}: not a key of a {pic['type']} picture" for k in pic if k not in allowed]
    if pic["type"] == "case_summary":
        return problems + _summary_problems(pic, label, columns, series, constants or {})
    for key in ("series",):
        if key in pic and pic[key] not in series:
            problems.append(f"{label}.{key}: {pic[key]!r} is not one of this registry's case_series")
    bars = pic.get("bars")
    if bars is not None and bars not in series:
        problems.append(f"{label}.bars: {bars!r} is not one of this registry's case_series")
    for key in ("title", "badge", "checklist_title", "why", "actions_title", "bars_title"):
        if key in pic:
            problems += _template_problems(pic[key], f"{label}.{key}", columns, 300)
    for key in ("checklist", "actions"):
        if key in pic:
            items = pic[key]
            if not isinstance(items, list) or not 1 <= len(items) <= 8:
                problems.append(f"{label}.{key}: must list 1 to 8 steps")
            else:
                for i, item in enumerate(items):
                    problems += _text_problem(item, f"{label}.{key}[{i}]", 120)
    ref = pic.get("reference")
    if ref is not None:
        if not isinstance(ref, dict):
            problems.append(f"{label}.reference: must be a mapping of low, high (per 1000 per day) and label")
        else:
            for k in ("low", "high"):
                v = ref.get(k)
                if not isinstance(v, (int, float)) or isinstance(v, bool) or not 0 <= v <= 1000:
                    problems.append(f"{label}.reference.{k}: must be a number from 0 to 1000")
            problems += _text_problem(ref.get("label"), f"{label}.reference.label", 40)
    hl = pic.get("highlight")
    if hl is not None:
        if not isinstance(hl, dict):
            problems.append(f"{label}.highlight: must be a mapping of from, to and label")
        else:
            for k in ("from", "to"):
                if hl.get(k) not in columns:
                    problems.append(f"{label}.highlight.{k}: must name a date column of this registry")
            problems += _template_problems(hl.get("label"), f"{label}.highlight.label", columns, 60)
    for key in ("date", "signs"):
        if key in pic and pic[key] not in columns:
            problems.append(f"{label}.{key}: must name a column of this registry")
    problems += _sign_text_problems(pic.get("sign_text"), f"{label}.sign_text")
    return problems


def _status_problems(status: Any, label: str) -> list[str]:
    """A panel's pill wording: ``{bad, good}``, each optional text."""
    if status is None:
        return []
    if not isinstance(status, dict) or any(k not in ("bad", "good") for k in status):
        return [f"{label}: must be a mapping of bad and good (the pill's words)"]
    return [p for k in status for p in _text_problem(status[k], f"{label}.{k}", 40)]


def _reference_problems(ref: Any, label: str) -> list[str]:
    if not isinstance(ref, dict):
        return [f"{label}: must be a mapping of low, high (per 1000 per day) and label"]
    problems = []
    for k in ("low", "high"):
        v = ref.get(k)
        if not isinstance(v, (int, float)) or isinstance(v, bool) or not 0 <= v <= 1000:
            problems.append(f"{label}.{k}: must be a number from 0 to 1000")
    return problems + _text_problem(ref.get("label"), f"{label}.label", 40)


def _number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _summary_problems(
    pic: dict, label: str, columns: frozenset[str], series: set[str], constants: dict | None = None
) -> list[str]:
    """A ``case_summary`` picture: its title, banner chips and panels."""
    problems = _template_problems(pic.get("title"), f"{label}.title", columns, 300)
    if "lead" in pic:
        problems += _template_problems(pic["lead"], f"{label}.lead", columns, 300)
    if "next_step" in pic:
        problems += _template_problems(pic["next_step"], f"{label}.next_step", columns, 200)
    banner = pic.get("banner", [])
    if not isinstance(banner, list) or len(banner) > MAX_BANNER:
        problems.append(f"{label}.banner: must list up to {MAX_BANNER} chips")
    else:
        for i, chip in enumerate(banner):
            problems += _template_problems(chip, f"{label}.banner[{i}]", columns, 80)
    panels = pic.get("panels")
    if not isinstance(panels, list) or not 1 <= len(panels) <= MAX_PANELS:
        return problems + [f"{label}.panels: must list 1 to {MAX_PANELS} panels"]

    def series_key(panel: dict, key: str, where: str, required: bool = True) -> list[str]:
        if key not in panel:
            return [f"{where}.{key}: required"] if required else []
        if panel[key] not in series:
            return [f"{where}.{key}: {panel[key]!r} is not one of this registry's case_series"]
        return []

    def column_key(panel: dict, key: str, where: str) -> list[str]:
        if key in panel and panel[key] not in columns:
            return [f"{where}.{key}: must name a column of this registry"]
        return []

    for i, panel in enumerate(panels):
        where = f"{label}.panels[{i}]"
        if not isinstance(panel, dict) or panel.get("kind") not in PANEL_KINDS:
            problems.append(f"{where}: must be a mapping whose kind is one of {', '.join(PANEL_KINDS)}")
            continue
        kind = panel["kind"]
        problems += [
            f"{where}.{k}: not a key of a {kind} panel" for k in panel if k not in PANEL_KINDS[kind] | {"kind"}
        ]
        problems += _template_problems(panel.get("title"), f"{where}.title", columns, 60)
        if kind == "series":
            problems += series_key(panel, "series", where)
            if "reference" in panel:
                problems += _reference_problems(panel["reference"], f"{where}.reference")
            floor = panel.get("floor")
            value = floor.get("value") if isinstance(floor, dict) else None
            if isinstance(value, str) and _number((constants or {}).get(value)):
                value = constants[value]
            if floor is not None and (not isinstance(floor, dict) or not _number(value)):
                problems.append(
                    f"{where}.floor: must be a mapping of value (a number, or the name of one of the "
                    "registry's constants) and label"
                )
            elif floor is not None:
                problems += _text_problem(floor.get("label"), f"{where}.floor.label", 40)
            hl = panel.get("highlight")
            if hl is not None:
                if not isinstance(hl, dict):
                    problems.append(f"{where}.highlight: must be a mapping of from, to and label")
                else:
                    problems += column_key(hl, "from", f"{where}.highlight") + column_key(
                        hl, "to", f"{where}.highlight"
                    )
                    problems += _template_problems(hl.get("label"), f"{where}.highlight.label", columns, 60)
            if "star" in panel and not isinstance(panel["star"], bool):
                problems.append(f"{where}.star: must be true or false")
            if "note" in panel:
                problems += _template_problems(panel["note"], f"{where}.note", columns, 80)
            photo = panel.get("photo")
            if photo is not None:
                if not isinstance(photo, dict) or not isinstance(photo.get("question"), str) or not photo["question"]:
                    problems.append(f"{where}.photo: must be a mapping of question (a form question), label and ask")
                else:
                    problems += [
                        f"{where}.photo.{k}: not a key of a photo"
                        for k in photo
                        if k not in {"question", "label", "ask"}
                    ]
                    if "label" in photo:
                        problems += _text_problem(photo["label"], f"{where}.photo.label", 40)
                    if "ask" in photo:
                        ask = photo["ask"].replace("{value}", "") if isinstance(photo["ask"], str) else photo["ask"]
                        problems += _template_problems(ask, f"{where}.photo.ask", columns, 160)
            problems += _status_problems(panel.get("status"), f"{where}.status")
        elif kind == "bars":
            problems += series_key(panel, "series", where)
            last = panel.get("last", 3)
            if not isinstance(last, int) or isinstance(last, bool) or not 1 <= last <= 6:
                problems.append(f"{where}.last: must be a whole number from 1 to 6")
        elif kind == "visits":
            for key in ("timeliness", "danger", "referred"):
                problems += series_key(panel, key, where, required=False)
            for key in ("due_from", "due_to", "overdue_days"):
                problems += column_key(panel, key, where)
            for key in ("on_time", "danger_yes", "referred_yes"):
                if key in panel:
                    problems += _text_problem(panel[key], f"{where}.{key}", 40)
            vitals = panel.get("vitals", [])
            if not isinstance(vitals, list) or len(vitals) > 4:
                problems.append(f"{where}.vitals: must list up to 4 readings")
            else:
                for j, v in enumerate(vitals):
                    w = f"{where}.vitals[{j}]"
                    if not isinstance(v, dict):
                        problems.append(f"{w}: must be a mapping of series, label, low and high")
                        continue
                    problems += series_key(v, "series", w)
                    problems += _text_problem(v.get("label"), f"{w}.label", 12)
                    problems += [f"{w}.{k}: must be a number" for k in ("low", "high") if k in v and not _number(v[k])]
            problems += _status_problems(panel.get("status"), f"{where}.status")
        elif kind == "list":
            items = panel.get("items")
            if not isinstance(items, list) or not 1 <= len(items) <= 6:
                problems.append(f"{where}.items: must list 1 to 6 steps")
            else:
                for j, item in enumerate(items):
                    problems += _template_problems(item, f"{where}.items[{j}]", columns, 120)
            details = panel.get("details")
            if details is not None:
                if not isinstance(details, list) or len(details) > len(items or []):
                    problems.append(f"{where}.details: must list at most one line per item")
                else:
                    for j, line in enumerate(details):
                        problems += _template_problems(line, f"{where}.details[{j}]", columns, 160)
            for key, limit in (("hint", 80), ("done", 120)):
                if key in panel:
                    problems += _template_problems(panel[key], f"{where}.{key}", columns, limit)
            if panel.get("tone", "indigo") not in PANEL_TONES:
                problems.append(f"{where}.tone: must be one of {', '.join(PANEL_TONES)}")
        elif kind == "signs":
            problems += column_key(panel, "date", where) + column_key(panel, "signs", where)
            if "signs" not in panel:
                problems.append(f"{where}.signs: required")
            if "badge" in panel:
                problems += _template_problems(panel["badge"], f"{where}.badge", columns, 40)
            problems += _sign_text_problems(panel.get("sign_text"), f"{where}.sign_text")
        elif kind == "facts":
            if "badge" in panel:
                problems += _template_problems(panel["badge"], f"{where}.badge", columns, 40)
            lines = panel.get("lines")
            if not isinstance(lines, list) or not 1 <= len(lines) <= 5:
                problems.append(f"{where}.lines: must list 1 to 5 lines")
            else:
                for j, line in enumerate(lines):
                    problems += _template_problems(line, f"{where}.lines[{j}]", columns, 120)
    return problems


def _sign_text_problems(st: Any, label: str) -> list[str]:
    if st is None:
        return []
    if not isinstance(st, dict) or len(st) > 40:
        return [f"{label}: must map up to 40 labels to {{title, why}}"]
    problems = []
    for k, v in st.items():
        if not isinstance(v, dict):
            problems.append(f"{label}.{k}: must be a mapping of title and why")
            continue
        problems += _text_problem(v.get("title"), f"{label}.{k}.title", 60)
        problems += _text_problem(v.get("why"), f"{label}.{k}.why", 200)
    return problems


def case_state_problems(props_doc: dict[str, Any], columns: frozenset[str]) -> list[str]:
    """Every property's ``case_state:`` meta, checked: only on a bool property, known keys,
    evidence and placeholders naming real columns, a known picture. And ``case_about``."""
    problems: list[str] = []
    if props_doc.get("case_about") is not None:
        problems += _template_problems(props_doc["case_about"], "case_about", columns, 300)
    if props_doc.get("case_name") is not None:
        problems += _template_problems(props_doc["case_name"], "case_name", columns, 120)
    problems += case_call_problems(props_doc, columns)
    series = series_names(props_doc)
    constants = props_doc.get("constants") if isinstance(props_doc.get("constants"), dict) else {}
    priorities: dict[int, str] = {}
    for p in _properties(props_doc):
        meta = p.get("case_state")
        if meta is None:
            continue
        label = f"properties.{p['name']}.case_state"
        if not isinstance(meta, dict):
            problems.append(f"{label}: must be a mapping")
            continue
        if p.get("type") != "bool":
            problems.append(f"{label}: a case state is a bool property (type: bool)")
        problems += [
            f"{label}.{k}: not a case_state key ({', '.join(sorted(CASE_STATE_KEYS))})"
            for k in meta
            if k not in CASE_STATE_KEYS
        ]
        if meta.get("tone") not in TONES:
            problems.append(f"{label}.tone: must be one of {', '.join(TONES)}")
        prio = meta.get("priority")
        if not isinstance(prio, int) or isinstance(prio, bool) or not 0 <= prio <= 100:
            problems.append(f"{label}.priority: must be a whole number from 0 to 100")
        elif prio in priorities:
            problems.append(f"{label}.priority: {prio} is also {priorities[prio]}'s -- a case's state must be unique")
        else:
            priorities[prio] = p["name"]
        if meta.get("date") is not None and meta["date"] not in columns:
            problems.append(f"{label}.date: {meta['date']!r} is not a column of this registry")
        evidence = meta.get("evidence") or []
        if not isinstance(evidence, list) or len(evidence) > 20:
            problems.append(f"{label}.evidence: must list up to 20 column names")
        else:
            problems += [
                f"{label}.evidence: {e!r} is not a column of this registry" for e in evidence if e not in columns
            ]
        if "facts" in meta:
            problems += _template_problems(meta["facts"], f"{label}.facts", columns)
        if "picture" in meta:
            problems += _picture_problems(meta["picture"], f"{label}.picture", columns, series, constants)
        coach = meta.get("coach")
        if coach is not None:
            if not isinstance(coach, dict):
                problems.append(f"{label}.coach: must be a mapping of {', '.join(COACH_KEYS)}")
            else:
                problems += [f"{label}.coach.{k}: not a coach key" for k in coach if k not in COACH_KEYS]
                for k in COACH_KEYS:
                    problems += _text_problem(coach.get(k), f"{label}.coach.{k}", 1500)
    return problems


def case_call(props_doc: dict[str, Any]) -> list[dict]:
    """Who to call about a case (the case card's contact): the registry's ``case_call``,
    a list of ``{column, label}`` -- the first whose column holds a number wins. Empty
    when the registry declares none."""
    raw = props_doc.get("case_call")
    if not isinstance(raw, list):
        return []
    return [c for c in raw if isinstance(c, dict) and isinstance(c.get("column"), str)]


def case_call_problems(props_doc: dict[str, Any], columns: frozenset[str]) -> list[str]:
    raw = props_doc.get("case_call")
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > 5:
        return ["case_call: must list up to 5 {column, label} choices"]
    problems: list[str] = []
    for i, c in enumerate(raw):
        label = f"case_call[{i}]"
        if not isinstance(c, dict):
            problems.append(f"{label}: must be a mapping of column and label")
            continue
        problems += [f"{label}.{k}: not a case_call key (column, label)" for k in c if k not in ("column", "label")]
        if not isinstance(c.get("column"), str) or (columns and c["column"] not in columns):
            problems.append(f"{label}.column: {c.get('column')!r} is not a column of this registry")
        if "label" in c:
            problems += _template_problems(c["label"], f"{label}.label", columns, 80)
    return problems


def case_series_problems(props_doc: dict[str, Any]) -> list[str]:
    raw = props_doc.get("case_series")
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > 12:
        return ["case_series: must list up to 12 series"]
    problems: list[str] = []
    seen: set[str] = set()
    # A series reads a VISIT COLUMN, never a raw pipeline field: a visit column can be
    # `optional` (NULL until the pipeline carries its field), a raw field just errors.
    # A record saved before the model existed declares no visit_columns (the legacy
    # shim supplies them), so there is nothing to check its series against.
    declared = (
        {c.get("name") for c in props_doc["visit_columns"] or [] if isinstance(c, dict)}
        if "visit_columns" in props_doc
        else None
    )
    for i, s in enumerate(raw):
        label = f"case_series[{i}]"
        if not isinstance(s, dict):
            problems.append(f"{label}: must be a mapping")
            continue
        for k in ("name", "column"):
            if not isinstance(s.get(k), str) or not _IDENT.match(s[k]):
                problems.append(f"{label}.{k}: must be a single column name")
        if declared is not None and isinstance(s.get("column"), str) and s["column"] not in declared:
            problems.append(f"{label}.column: {s['column']!r} is not one of this registry's visit_columns")
        if s.get("name") in seen:
            problems.append(f"{label}.name: declared twice")
        seen.add(s.get("name"))
        if s.get("format", "number") not in SERIES_FORMATS:
            problems.append(f"{label}.format: must be one of {', '.join(SERIES_FORMATS)}")
        problems += _text_problem(s.get("label"), f"{label}.label", 40)
        if "line" in s:
            line = s["line"]
            if not isinstance(line, str) or "{value}" not in line or len(line) > 120:
                problems.append(f"{label}.line: must be text up to 120 characters containing {{value}}")
        for k in ("missing", "unit", "empty"):
            if k in s:
                problems += _text_problem(s[k], f"{label}.{k}", 80)
        if "seed" in s and not isinstance(s["seed"], bool):
            problems.append(
                f"{label}.seed: must be true or false (true: the weight series' seed reading fills its day)"
            )
        elif s.get("seed") is True and not (
            isinstance(props_doc.get("weight_series"), dict) and props_doc["weight_series"].get("seed_reading")
        ):
            problems.append(f"{label}.seed: this registry's weight_series declares no seed_reading")
        if "brief" in s and not isinstance(s["brief"], bool):
            problems.append(f"{label}.brief: must be true or false (false: drawn, not in the briefing's visit lines)")
    return problems


# ---------------------------------------------------------------------------
# Reading states
# ---------------------------------------------------------------------------


def catalog(props_doc: dict[str, Any]) -> list[dict]:
    """The registry's case states, most urgent first: everything a reader needs to
    present one -- the property's own label and plain meaning, and its ``case_state:``
    meta."""
    out = []
    for p in _properties(props_doc):
        meta = p.get("case_state")
        if not isinstance(meta, dict):
            continue
        out.append(
            {
                "name": p["name"],
                "label": p.get("label") or p["name"],
                "means": p.get("means") or "",
                "tone": meta.get("tone"),
                "priority": meta.get("priority"),
                "date": meta.get("date"),
                "evidence": list(meta.get("evidence") or []),
                "facts": meta.get("facts") or "",
                "picture": _with_constants(meta.get("picture") or {}, props_doc.get("constants")),
                "coach": dict(meta.get("coach") or {}),
            }
        )
    out.sort(key=lambda s: (s["priority"] if isinstance(s["priority"], int) else 999, s["name"]))
    return out


def _with_constants(pic: dict, constants: Any) -> dict:
    """``pic`` with each panel's ``floor.value`` that names one of the registry's
    constants replaced by the constant's value (``S2S_TARGET_HOURS`` -> 8)."""
    import copy

    out = copy.deepcopy(dict(pic))
    constants = constants if isinstance(constants, dict) else {}
    for panel in out.get("panels") or []:
        floor = panel.get("floor") if isinstance(panel, dict) else None
        if isinstance(floor, dict) and isinstance(floor.get("value"), str) and floor["value"] in constants:
            floor["value"] = constants[floor["value"]]
    return out


def case_fields(props_doc: dict[str, Any]) -> dict[str, str]:
    """``{output: column}`` a case index needs to carry every state: each state, its
    date and its evidence (the picture's and facts' columns too), under their own names."""
    names: list[str] = _template_columns(props_doc.get("case_about")) + _template_columns(props_doc.get("case_name"))
    for choice in case_call(props_doc):
        names.append(choice["column"])
        names += _template_columns(choice.get("label"))
    for s in catalog(props_doc):
        names.append(s["name"])
        if s["date"]:
            names.append(s["date"])
        names += s["evidence"]
        pic = s["picture"]
        names += [c for c in (pic.get("date"), pic.get("signs")) if c]
        hl = pic.get("highlight") or {}
        names += [c for c in (hl.get("from"), hl.get("to")) if c]
        for panel in pic.get("panels") or []:
            if not isinstance(panel, dict):
                continue
            names += [c for c in (panel.get(k) for k in ("date", "signs", "due_from", "due_to", "overdue_days")) if c]
            phl = panel.get("highlight") or {}
            names += [c for c in (phl.get("from"), phl.get("to")) if c]
        texts = [s["facts"], *_picture_texts(s)]
        names += [c for t in texts for c in _template_columns(t)]
    return {n: n for n in dict.fromkeys(names)}


def _template_columns(text: Any) -> list[str]:
    if isinstance(text, list):
        out = []
        for choice in text:
            if isinstance(choice, dict):
                when = choice.get("when")
                out += list(when) if isinstance(when, list) else [when] if when else []
                out += _template_columns(choice.get("text"))
            else:
                out += _template_columns(choice)
        return out
    return [m.group(1) for m in _PLACEHOLDER.finditer(text or "")] if isinstance(text, str) else []


def _picture_texts(state: dict) -> list:
    pic = state.get("picture") or {}
    texts = [
        pic[k]
        for k in ("title", "lead", "badge", "checklist_title", "why", "actions_title", "bars_title")
        if pic.get(k)
    ]
    hl = pic.get("highlight") or {}
    if hl.get("label"):
        texts.append(hl["label"])
    texts += list(pic.get("banner") or [])
    for panel in pic.get("panels") or []:
        if not isinstance(panel, dict):
            continue
        texts += [panel[k] for k in ("title", "badge", "note") if panel.get(k)]
        texts += list(panel.get("items") or []) + list(panel.get("lines") or [])
        if (panel.get("highlight") or {}).get("label"):
            texts.append(panel["highlight"]["label"])
    return texts


def truthy(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in ("true", "t", "1", "yes")
    return bool(value)


def true_case_states(case: dict, states: list[dict]) -> list[dict]:
    """The states true for ``case`` (a case-index row), most urgent first."""
    return [s for s in states if truthy(case.get(s["name"]))]


def case_state(case: dict, states: list[dict], wanted: str | None = None) -> dict | None:
    """The case's state -- ``wanted`` if it holds -- or None."""
    true = true_case_states(case, states)
    if wanted:
        return next((s for s in true if s["name"] == wanted), None)
    return true[0] if true else None


# ---------------------------------------------------------------------------
# Words
# ---------------------------------------------------------------------------


def _as_date(value: Any) -> dt.date | None:
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    try:
        return dt.date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


def _as_number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def day_long(d: dt.date) -> str:
    """``17 May 2026``."""
    return f"{d.day} {d.strftime('%b')} {d.year}"


def day_short(d: dt.date) -> str:
    """``17 May``."""
    return f"{d.day} {d.strftime('%b')}"


def format_value(value: Any, filters: list[str]) -> str:
    """A value as a sentence words it, through ``filters``; ``not recorded`` when absent."""
    if value is None or value == "":
        return "not recorded"
    if "words" in filters or "list" in filters:
        # A choice value as words: `Direct_breastfeed` -> `Direct breastfeed`; and for
        # a multi-select (`list`), `mother father` -> `mother & father`.
        # A multi-select is space-separated choice values, each of which may itself be
        # several words joined by `_` (`Mother_in_law`): split first, then word each one,
        # and say a choice once however it was cased (`mother Mother` is one mother).
        if "list" in filters:
            words, seen = [], set()
            for choice in str(value).split():
                word = choice.replace("_", " ").strip()
                if word and word.lower() not in seen:
                    seen.add(word.lower())
                    words.append(word.lower() if word[:1].isupper() and word[1:].islower() else word)
        else:
            words = [str(value).replace("_", " ").strip()]
        words = [w for w in words if w]
        if not words:
            return "not recorded"
        return words[0] if len(words) == 1 else ", ".join(words[:-1]) + " & " + words[-1]
    for f in filters:
        if f in ("date", "day"):
            d = _as_date(value)
            if d is None:
                return "not recorded"
            return day_short(d) if f == "date" else day_long(d)
        n = _as_number(value)
        if n is None:
            break
        if f == "abs":
            value = abs(n)
        elif f == "signed":
            return ("+" if n > 0 else "−" if n < 0 else "") + f"{abs(round(n)):,}"
        elif f in ("int", "grams"):
            return f"{int(round(n)):,}"
        elif f == "1dp":
            return f"{n:.1f}"
        elif f == "days":
            k = int(round(n))
            return f"{k} day" if k == 1 else f"{k} days"
    n = _as_number(value)
    if n is not None and not isinstance(value, str):
        if abs(n - round(n)) < 1e-9:
            return f"{int(round(n)):,}"
        return f"{n:.1f}" if abs(n) < 10 else f"{int(round(n)):,}"
    d = _as_date(value) if isinstance(value, (dt.date, dt.datetime)) else None
    return day_short(d) if d else str(value)


def choose(template: Any, case: dict) -> str:
    """The template itself, or -- for a list of ``{when, text}`` -- the first choice
    whose ``when`` column is set on the case (a choice with no ``when`` always is)."""
    if isinstance(template, list):
        for choice in template:
            if not isinstance(choice, dict):
                continue
            when = choice.get("when")
            names = when if isinstance(when, list) else [when] if when else []
            if all(_is_set(case.get(n)) for n in names):
                return str(choice.get("text") or "")
        return ""
    return template or ""


def _is_set(value: Any) -> bool:
    if isinstance(value, str):
        return bool(value.strip()) and value.strip().lower() not in ("false", "f", "0")
    return value is not None and value is not False


def fill(template: Any, case: dict) -> str:
    """``template`` (chosen for the case, see ``choose``) with each ``{column|filters}``
    replaced from ``case``."""

    def repl(m: re.Match) -> str:
        return format_value(case.get(m.group(1)), [f for f in m.group(2).split("|") if f])

    return _PLACEHOLDER.sub(repl, choose(template, case))


def fill_if_set(template: Any, case: dict) -> str | None:
    """``fill``, or None when the chosen text names a column the case has no value for
    -- a banner chip or a line is left out rather than reading "not recorded"."""
    text = choose(template, case)
    if not text or any(not _is_set(case.get(m.group(1))) for m in _PLACEHOLDER.finditer(text)):
        return None
    return fill(text, case).strip() or None


def case_display_name(props_doc: dict[str, Any], case: dict, fallback: str | None = None) -> str | None:
    """What the case is called: the registry's ``case_name`` (the first choice whose
    columns are all set), else ``fallback`` (the case's label field)."""
    named = fill_if_set(props_doc.get("case_name"), case) if props_doc.get("case_name") else None
    return named or fallback


def about(props_doc: dict[str, Any], case: dict) -> str:
    """The registry's one line about a case (``case_about``), filled from its row."""
    return fill(props_doc.get("case_about") or "", case).strip()


def facts(state: dict, case: dict) -> str:
    """The state's facts sentence, filled from the case's evidence as of the run."""
    return fill(state.get("facts") or "", case).strip()


# ---------------------------------------------------------------------------
# A case's visit series
# ---------------------------------------------------------------------------


def case_series(props_doc: dict[str, Any]) -> list[dict]:
    return [dict(s) for s in props_doc.get("case_series") or [] if isinstance(s, dict) and s.get("name")]


def series_value(spec: dict, value: Any) -> str | None:
    """One visit's value as its line words it, or None when absent."""
    if value is None or value == "":
        return None
    fmt = spec.get("format", "number")
    if fmt == "text":
        return str(value)
    n = _as_number(value)
    if n is None:
        return str(value)
    if fmt == "grams":
        return f"{int(round(n)):,}"
    return f"{int(round(n))}" if abs(n - round(n)) < 0.05 else f"{n:.1f}"


def visit_line(series: list[dict], visit: dict) -> str:
    """``- 17 May 2026: weight 1,350 g; ...`` -- one visit, every series in order
    (but those marked ``brief: false``, which are drawn and not told)."""
    parts = []
    for s in series:
        if s.get("brief") is False:
            continue
        shown = series_value(s, visit.get(s["name"]))
        if shown is None:
            parts.append(s.get("missing") or f"{s['label'].lower()} not recorded")
        else:
            parts.append((s.get("line") or "{value}").replace("{value}", shown))
    d = _as_date(visit.get("visit_date"))
    return f"- {day_long(d) if d else visit.get('visit_date')}: " + "; ".join(parts)


def case_visits(
    pipeline_config,
    props_doc: dict[str, Any],
    *,
    opportunity_id: int,
    entity_id: str,
    as_of: str | None,
    extra_fields: dict[str, Any] | None = None,
) -> list[dict]:
    """One case's visits up to ``as_of`` (ISO date; None = today), oldest first: the
    visit date and each ``case_series`` column, read through Layer 1 -- the same
    extraction its indicators and states were computed from."""
    from connect_labs.semantic.layer1 import build_visit_sql

    visit_sql = build_visit_sql(
        pipeline_config,
        [int(opportunity_id)],
        extra_fields=extra_fields,
        visit_filter={"opportunity_id": int(opportunity_id)},
        props_doc=props_doc,
    )
    return case_visits_from_sql(visit_sql, props_doc, entity_id=entity_id, as_of=as_of)


def case_visits_from_sql(
    visit_sql: str, props_doc: dict[str, Any], *, entity_id: str, as_of: str | None
) -> list[dict]:
    """``case_visits`` over a Layer-1 statement already built.

    A series declared ``seed: true`` reads what the registry's weight series reads on
    the seed reading's day: a visit that day with no value of its own shows the seed
    value (the enrolment weight on the registration day), unless another visit that
    day measured one -- a measured reading wins, as it does in the series. Without
    it the facts (read from the series) and the visit lines (read from the visits)
    disagree whenever the registration form is not a row of its own: a pending
    registration the pipeline filters out, a follow-up filed the same day
    (connect-labs#2412).
    """
    from django.db import connection

    from connect_labs.semantic.model import resolve_model

    series = case_series(props_doc)
    model = resolve_model(props_doc)
    cols = ", ".join(
        f"v.{_sql_ident(s.get('column'), 'case_series.column')} AS {_sql_ident(s.get('name'), 'case_series.name')}"
        for s in series
    )
    key = _sql_ident(model.key, "entity.key")
    cut = "AND v.visit_date < (%s::date + 1)" if as_of else ""
    sql = (
        f"SELECT v.visit_date, v.visit_id{', ' + cols if cols else ''} FROM ({visit_sql}) v "
        f"WHERE v.{key}::text = %s {cut} ORDER BY v.visit_date, v.visit_id"
    )
    params: list[Any] = [str(entity_id)] + ([str(as_of)[:10]] if as_of else [])
    with connection.cursor() as cursor:
        cursor.execute(sql.replace("%", "%%").replace("%%s", "%s"), params)
        names = [c[0] for c in cursor.description]
        rows = [dict(zip(names, row)) for row in cursor.fetchall()]
    seeded = [s["name"] for s in series if s.get("seed") is True]
    if seeded and rows:
        _fill_seed_reading(rows, seeded, visit_sql, props_doc, model, entity_id=entity_id, as_of=as_of)
    return rows


def _fill_seed_reading(rows, names, visit_sql, props_doc, model, *, entity_id, as_of) -> None:
    from django.db import connection

    from connect_labs.semantic.compiler import seed_reading_sql

    as_of_iso = str(as_of)[:10] if as_of else None
    seed_sql = seed_reading_sql(props_doc, as_of_sql=f"DATE '{as_of_iso}'" if as_of_iso else "CURRENT_DATE")
    if not seed_sql:
        return
    key = _sql_ident(model.key, "entity.key")
    value_column = _sql_ident(model.value_column, "weight_series.value_column")
    cut = "AND v.visit_date < (%s::date + 1)" if as_of_iso else ""
    sql = (
        f"WITH visits AS (SELECT v.* FROM ({visit_sql}) v WHERE v.{key}::text = %s {cut}) "
        f"SELECT s.day, s.{value_column} FROM ({seed_sql}) s"
    )
    params: list[Any] = [str(entity_id)] + ([as_of_iso] if as_of_iso else [])
    with connection.cursor() as cursor:
        cursor.execute(sql.replace("%", "%%").replace("%%s", "%s"), params)
        found = cursor.fetchone()
    if not found or found[0] is None or found[1] is None:
        return
    day, value = _as_date(found[0]), found[1]
    on_day = [r for r in rows if _as_date(r.get("visit_date")) == day]
    for name in names:
        if any(r.get(name) not in (None, "") for r in on_day):
            continue
        for r in on_day:
            r[name] = value
