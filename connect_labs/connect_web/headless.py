"""A headless API over the form engine, for custom UIs that sit on Connect Web.

The form player shows an app as the phone does: menus, a case list, one form at a time. A custom
page (e.g. the Sprouts screens, ``static/connect_web/sprouts``) wants the app as data instead:

* `list_cases` -- every case a case-list module shows, as dicts keyed by the column *header*
  (walking the menus by label and paging through the whole list);
* `fill_form` -- open a named form (on a case, or a registration form), answer by question id
  (the last segment of the question's binding), and submit. HQ's result comes back.

Both go through `engine` -- the one server-side path to Formplayer -- so the scoping, signing and
recovery are the form player's own: the opportunity must be the checked-out worker's (a deliver app
needs a claim), the form session is recorded in the `FormSession` table, and a submit drops what it
changes (`service.form_submitted`). Nothing here sees or returns a token, HQ username, domain or
build id.
"""

from __future__ import annotations

import re
from typing import Any

from . import engine, formplayer, screens
from .errors import InvalidInput
from .models import WorkerSession

#: A module or form label: what a person reads on the phone's menu.
MAX_LABEL = 200
#: A question id: an XForm node name.
QUESTION_ID_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.\-]{0,127}$")
#: How many case-list pages `list_cases` reads at most (at 100 a page).
MAX_PAGES = 50
#: How many menu steps a walk to a form may take (module, form, case; a case-list-first module).
MAX_STEPS = 8
#: How long one case-list cell may be (long JSON text columns are expected).
MAX_CELL = 20_000

MODULE_NOT_FOUND = "MODULE_NOT_FOUND"
FORM_NOT_FOUND = "FORM_NOT_FOUND"
QUESTION_NOT_FOUND = "QUESTION_NOT_FOUND"


class NotFound(InvalidInput):
    """A label or question id the app doesn't have (the API answers 404)."""


def clean_label(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > MAX_LABEL or any(ord(c) < 32 for c in value):
        raise InvalidInput(f"{name} isn't valid.")
    return value.strip()


def clean_case_id(value: Any) -> str | None:
    if value in (None, ""):
        return None
    if not isinstance(value, str) or not formplayer.SELECTION_RE.match(value) or value.startswith("action "):
        raise InvalidInput("The case id isn't valid.")
    return value


def clean_answers_by_id(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict) or len(value) > formplayer.MAX_ANSWERS:
        raise InvalidInput("The answers aren't valid.")
    out = {}
    for key, answer in value.items():
        if not isinstance(key, str) or not QUESTION_ID_RE.match(key):
            raise InvalidInput("A question id isn't valid.")
        out[key] = formplayer.clean_answer(answer)
    return out


def _norm(text: Any) -> str:
    return " ".join(str(text or "").split()).casefold()


def _command_index(screen: dict, label: str) -> str | None:
    """The `select` value of the menu command whose label is `label` (exact, then case/space-insensitive)."""
    commands = [c for c in screen.get("commands") or [] if isinstance(c, dict)]
    for match in (lambda c: c.get("displayText") == label, lambda c: _norm(c.get("displayText")) == _norm(label)):
        for i, command in enumerate(commands):
            if match(command):
                return str(command.get("index", i))
    return None


def _action_index(screen: dict, label: str) -> str | None:
    """A case list's action (e.g. a registration form's "New ..." button) by label."""
    for i, action in enumerate(screen.get("actions") or []):
        if isinstance(action, dict) and _norm(action.get("text")) == _norm(label):
            return f"action {i}"
    return None


def _labels(screen: dict) -> list[str]:
    return [str(c.get("displayText") or "") for c in screen.get("commands") or [] if isinstance(c, dict)]


def _kind(screen: Any) -> str:
    if engine.opened_form(screen) and isinstance(screen.get("tree"), list):
        return "form"
    if isinstance(screen, dict):
        return {"commands": "menu", "entities": "case_list", "query": "query"}.get(screen.get("type"), "unknown")
    return "unknown"


def _nav(ws: WorkerSession, opportunity_id: str, app_kind: str, path: list[str], **options):
    return engine.navigate(ws, opportunity_id, app_kind, path, **options)


def _module_path(ws, opportunity_id, app_kind, module: str, *, start: bool) -> tuple[list[str], dict]:
    root, _ = _nav(ws, opportunity_id, app_kind, [], start=start)
    index = _command_index(root, module) if _kind(root) == "menu" else None
    if index is None:
        raise NotFound(
            f'This app has no menu "{module}" (it has: {", ".join(_labels(root)) or "nothing"}).',
            error_code=MODULE_NOT_FOUND,
        )
    screen, _ = _nav(ws, opportunity_id, app_kind, [index])
    return [index], screen


# ---------------------------------------------------------------------------
# Reading a case list
# ---------------------------------------------------------------------------


def _rows(screen: dict) -> tuple[list[str], list[dict]]:
    headers = [str(h) if h is not None else "" for h in screen.get("headers") or []]
    shown = [i for i, h in enumerate(headers) if h]
    rows = []
    for entity in screen.get("entities") or []:
        if not isinstance(entity, dict):
            continue
        data = entity.get("data") or []
        row: dict[str, Any] = {"case_id": entity.get("id")}
        for i in shown:
            value = data[i] if i < len(data) else ""
            row[headers[i]] = value if isinstance(value, int | float) else screens._text(value, MAX_CELL)
        rows.append(row)
    return [headers[i] for i in shown], rows


def list_cases(
    ws: WorkerSession,
    opportunity_id: str,
    app_kind: str,
    module: str,
    *,
    form: str | None = None,
    fresh: bool = False,
) -> dict:
    """Every case the module's case list shows: ``{"columns", "cases": [{case_id, <header>: value}], "title"}``.

    A module that shows its forms first (a registration form beside follow-ups) reaches its case
    list through a follow-up form: name it as `form`. `fresh` resyncs the worker's case data from HQ
    first (otherwise only when labs hasn't for a while, as the player's first navigation does).
    """
    module = clean_label(module, "The menu name")
    form = clean_label(form, "The form name") if form is not None else None
    if fresh:
        engine.run(ws, opportunity_id, app_kind, lambda fp: formplayer.sync(fp, ws))
    path, screen = _module_path(ws, opportunity_id, app_kind, module, start=not fresh)
    if _kind(screen) == "menu":
        if form is None:
            raise InvalidInput(
                f'"{module}" shows forms first; name the follow-up form whose case list to read '
                f'(one of: {", ".join(_labels(screen))}).',
                error_code=FORM_NOT_FOUND,
            )
        index = _command_index(screen, form)
        if index is None:
            raise NotFound(f'"{module}" has no form "{form}".', error_code=FORM_NOT_FOUND)
        path = [*path, index]
        screen, _ = _nav(ws, opportunity_id, app_kind, path)
    if _kind(screen) != "case_list":
        raise InvalidInput(f'"{form or module}" doesn\'t lead to a case list.', error_code=FORM_NOT_FOUND)
    columns, cases = _rows(screen)
    pages = int(screen.get("pageCount") or 1)
    if pages > 1 or len(cases) >= 10:
        # Formplayer pages a list (10 a page by default): read it again at the largest page size.
        page = 0
        cases = []
        while True:
            screen, _ = _nav(
                ws,
                opportunity_id,
                app_kind,
                path,
                offset=page * formplayer.MAX_CASES_PER_PAGE,
                cases_per_page=formplayer.MAX_CASES_PER_PAGE,
            )
            columns, rows = _rows(screen)
            cases.extend(rows)
            page += 1
            if page >= min(int(screen.get("pageCount") or 1), MAX_PAGES) or not rows:
                break
    return {"title": screens._text(screen.get("title") or "", 200), "columns": columns, "cases": cases}


# ---------------------------------------------------------------------------
# Filling in a form
# ---------------------------------------------------------------------------


def question_id(q: dict) -> str | None:
    """A question's id: the last segment of its binding (``/data/group/heel_result`` → ``heel_result``)."""
    binding = q.get("binding")
    if isinstance(binding, str) and binding.strip("/"):
        return binding.rstrip("/").rsplit("/", 1)[-1]
    qid = q.get("question_id")
    return qid if isinstance(qid, str) and qid else None


def ix_by_question_id(tree: list | None) -> dict[str, dict]:
    """``{question id: question node}`` for every question in a tree (the first, if one repeats)."""
    out: dict[str, dict] = {}
    for q in screens.questions(tree):
        qid = question_id(q)
        if qid and qid not in out and isinstance(q.get("ix"), str):
            out[qid] = q
    return out


def open_form(
    ws: WorkerSession, opportunity_id: str, app_kind: str, module: str, form: str, case_id: str | None = None
) -> dict:
    """Walk the menus to `form` (on `case_id`, or a registration form) and return the form screen."""
    module = clean_label(module, "The menu name")
    form = clean_label(form, "The form name")
    case_id = clean_case_id(case_id)
    path, screen = _module_path(ws, opportunity_id, app_kind, module, start=True)
    form_chosen = case_chosen = False
    for _ in range(MAX_STEPS):
        kind = _kind(screen)
        if kind == "form":
            if case_id is not None and not case_chosen:
                raise InvalidInput(f'"{form}" doesn\'t open on a case.', error_code=FORM_NOT_FOUND)
            return screen
        if kind == "menu" and not form_chosen:
            step = _command_index(screen, form)
            if step is None:
                raise NotFound(f'"{module}" has no form "{form}".', error_code=FORM_NOT_FOUND)
            form_chosen = True
        elif kind == "case_list" and case_id is not None and not case_chosen:
            step, case_chosen = case_id, True
        elif kind == "case_list" and case_id is None and not form_chosen:
            step = _action_index(screen, form)
            if step is None:
                raise InvalidInput(f'"{form}" needs a case.', error_code=FORM_NOT_FOUND)
            form_chosen = True
        elif kind == "case_list" and case_id is None:
            raise InvalidInput(f'"{form}" needs a case.', error_code=FORM_NOT_FOUND)
        else:
            raise InvalidInput(f'"{form}" couldn\'t be opened here.', error_code=FORM_NOT_FOUND)
        path = [*path, step]
        screen, _ = _nav(ws, opportunity_id, app_kind, path)
    raise InvalidInput(f'"{form}" couldn\'t be reached.', error_code=FORM_NOT_FOUND)


def _same(current: Any, value: Any) -> bool:
    if screens.is_empty(current) and screens.is_empty(value):
        return True
    if isinstance(current, list) or isinstance(value, list):
        return current == value
    return str(current) == str(value)


def fill_form(
    ws: WorkerSession,
    opportunity_id: str,
    app_kind: str,
    module: str,
    form: str,
    answers: dict[str, Any],
    *,
    case_id: str | None = None,
    meta_location: Any = None,
) -> dict:
    """Open `form`, answer by question id, submit: ``{"submitted", "message", "errors"?}``.

    A question keeps the answer the form opened with (a follow-up form's defaults from the case)
    unless `answers` names it. A select may be answered by its label or its 1-based number. Only
    answers that change something are sent, one at a time as the player sends them (so the form's
    own logic -- relevance, constraints -- runs), then the form is submitted with every answer it
    holds (`engine.submit`).
    """
    answers = clean_answers_by_id(answers)
    location = formplayer.clean_meta_location(meta_location)
    screen = open_form(ws, opportunity_id, app_kind, module, form, case_id)
    session_id = screen["session_id"]
    tree = screen.get("tree")
    by_id = ix_by_question_id(tree)
    missing = [qid for qid in answers if qid not in by_id]
    if missing:
        raise NotFound(
            f'"{form}" has no question {", ".join(sorted(missing))} (shown now).', error_code=QUESTION_NOT_FOUND
        )
    for qid, value in answers.items():
        q = by_id.get(qid)
        if q is None:
            # An earlier answer hid it (relevance). Nothing to send when there is nothing to say;
            # otherwise the answers don't fit the form, which is the caller's to fix.
            if screens.is_empty(value):
                continue
            return {
                "submitted": False,
                "errors": {qid: "This question isn't asked for these answers."},
                "message": "Some answers need attention; nothing was saved.",
            }
        if _same(q.get("answer"), screens.coerce_answer(q, value)):
            continue
        result, tree = engine.answer(ws, session_id, q["ix"], value)
        if isinstance(result, dict) and result.get("status") not in (None, "accepted"):
            reason = ((result.get("errors") or {}).get(q["ix"]) or {}).get("reason") if result.get("errors") else None
            return {
                "submitted": False,
                "errors": {qid: screens._text(reason or result.get("exception") or "This answer wasn't accepted.")},
                "message": "Some answers need attention; nothing was saved.",
            }
        by_id = ix_by_question_id(tree)  # relevance may have shown or hidden questions
    result, _row = engine.submit(ws, session_id, location)
    out = screens.render_submit(result if isinstance(result, dict) else {}, tree)
    out.pop("next", None)
    if "errors" in out:
        ids = {q.get("ix"): qid for qid, q in ix_by_question_id(tree).items()}
        out["errors"] = {ids.get(ix, ix): e["error"] for ix, e in out["errors"].items()}
    return out
