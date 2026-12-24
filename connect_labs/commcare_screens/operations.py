"""What a screen can ask for, and how a request for it is read and answered: one set, for every caller.

A caller signs the person in, works out which app they may use, and hands `respond` a `Caller`: ``connect_web/api.py``
for a Connect worker, ``hqdata/web/screen_views.py`` for a person on a CommCare project. The request itself names
forms, cases, answers and searches, never a user, a project, an app or a build: anything else in it is ignored.
"""

from __future__ import annotations

import base64
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass

from django.http import JsonResponse
from django.middleware.csrf import CsrfViewMiddleware
from django.views.decorators.debug import sensitive_variables

from connect_labs.workspace_core import direct as core
from connect_labs.workspace_core import screen as screens
from connect_labs.workspace_core import search as case_search
from connect_labs.workspace_core.errors import NOT_DECLARED
from connect_labs.workspace_core.files import MAX_FILES, File
from connect_labs.workspace_core.screen import Screen
from connect_labs.workspace_core.source import Source

logger = logging.getLogger(__name__)

#: A request larger than this is refused before it is read.
MAX_BODY = 2 * 1024 * 1024
#: A form saved with its photos, as base64 (the page sandbox passes on 4 MB).
MAX_SUBMIT_BODY = 6 * 1024 * 1024
#: The most answers one form may hold (every row of a repeat counts).
MAX_ANSWERS = 5000
#: Longest file name a screen may give (it is never stored: a form refers to a file by a new name).
MAX_FILE_NAME = 200


@dataclass(frozen=True)
class Caller:
    """One signed-in user of one released app, and the screen asking: None for labs' own pages, which may ask for
    anything the user could."""

    source: Source
    screen: Screen | None


def screen_in(code: str) -> Screen:
    """What a screen's own code names. A screen that names nothing may ask for nothing."""
    try:
        found = screens.parse(code)
    except screens.BlockError as exc:
        raise core.InvalidInput(
            f"This screen's labs-screen block isn't right: {exc.message}.", error_code=NOT_DECLARED
        ) from None
    if found is None:
        raise core.InvalidInput(
            "This screen doesn't say what it uses of CommCare HQ (a labs-screen block at the top of its code).",
            error_code=NOT_DECLARED,
        )
    return found


def _form(caller: Caller, data: dict) -> str:
    return caller.screen.form(data.get("form")) if caller.screen else data.get("form")


def _given(data: dict) -> dict:
    """What a form is opened with, as a check and a save both take it."""
    names = ("case_id", "session", "meta_location", "tz_offset_minutes", "language", "window_width")
    return {**{name: data.get(name) for name in names}, "contract_id": data.get("contract")}


def _own_screen(caller: Caller) -> Screen:
    if caller.screen is None:
        raise core.InvalidInput("This is for a screen, which names what it uses.", error_code=NOT_DECLARED)
    return caller.screen


def project(caller: Caller, data: dict) -> dict:
    """``{}`` → ``{ready, forms, reads, queries}``: whether the user's project has what the screen needs, each
    thing with ``{ok, problem}``."""
    return screens.project(caller.source, _own_screen(caller))


def forms(caller: Caller, data: dict) -> dict:
    """``{}`` → ``{"forms": [{xmlns, name, case_type, direct, unsupported, contract}]}``: the app's forms (those the
    screen names) and whether each can be saved from here."""
    found = core.forms(caller.source)
    if caller.screen is not None:
        found = [f for f in found if f["xmlns"] in caller.screen.forms.values()]
    return {"forms": found}


def contract(caller: Caller, data: dict) -> dict:
    """``{form: xmlns, language?}`` → the form's questions, choices, case operations and deliver units, compiled
    from the released form. A screen binds to it."""
    return core.describe(caller.source, _form(caller, data), data.get("language"))


def cases(caller: Caller, data: dict) -> dict:
    """``{case_types?: [..]}`` → ``{"cases": [{case_id, case_type, case_name, properties, index}]}``: the user's
    open cases, from their restore."""
    wanted = data.get("case_types")
    return screens.cases(caller.source, caller.screen, wanted) if caller.screen else core.cases(caller.source, wanted)


def case(caller: Caller, data: dict) -> dict:
    """``{case_id}`` → ``{case, parents, children}``, from the user's restore."""
    case_id = data.get("case_id")
    if caller.screen:
        return screens.case_with_family(caller.source, caller.screen, case_id)
    return core.case_with_family(caller.source, case_id)


def search(caller: Caller, data: dict) -> dict:
    """``{case_type, filters?: {property: text | [text] | {from, to}}}`` → ``{"cases": [...], "more": bool}`` from
    HQ's remote search, for a caseload too large to download. ``more``: HQ had more than it sent. A project without
    case search is refused (``SEARCH_NOT_AVAILABLE``)."""
    case_type, filters = data.get("case_type"), data.get("filters")
    if caller.screen:
        return screens.find(caller.source, caller.screen, case_type, filters)
    return case_search.search(caller.source, case_type, filters)


def query(caller: Caller, data: dict) -> dict:
    """``{query: name, values?: {parameter: text | [text] | {from, to}}}`` → ``{"rows": [...], "more": bool}`` from
    a saved query the screen names. Whose cases they are is filled in here."""
    return screens.run_query(caller.source, _own_screen(caller), data.get("query"), data.get("values"))


def form_search(caller: Caller, data: dict) -> dict:
    """``{form: xmlns, step, session: {step: what was typed or chosen}}`` → ``{cases, related}``: one of the searches
    the form's own design opens it from."""
    return core.form_search(
        caller.source,
        _form(caller, data),
        data.get("session"),
        data.get("step"),
        tz_offset_minutes=data.get("tz_offset_minutes"),
        language=data.get("language"),
    )


def check(caller: Caller, data: dict) -> dict:
    """What `submit` takes, without files → ``{questions, choices, errors, message}``: which questions are asked
    now, what each holds, and what a save would refuse. Saves nothing."""
    return core.check(caller.source, _form(caller, data), data.get("answers"), max_answers=MAX_ANSWERS, **_given(data))


def submit(caller: Caller, data: dict) -> dict:
    """``{form: xmlns, answers: {question id: value}, case_id?, session?, files?: {name: base64}, contract?,
    meta_location?, tz_offset_minutes?, language?, window_width?}`` → ``{submitted, message, form_id,
    case_transactions}`` or ``{submitted: false, errors: {question id: why}, message}``. Checked against the form,
    then saved to HQ as the user. An answer names a file as ``{"file": name}``."""
    return core.submit(
        caller.source,
        _form(caller, data),
        data.get("answers"),
        files=read_files(data.get("files")),
        max_answers=MAX_ANSWERS,
        **_given(data),
    )


#: By the name each has in an address.
OPERATIONS: dict[str, Callable[[Caller, dict], dict]] = {
    "project": project,
    "forms": forms,
    "contract": contract,
    "cases": cases,
    "case": case,
    "search": search,
    "query": query,
    "form-search": form_search,
    "check": check,
    "submit": submit,
}


def read_files(given) -> dict[str, File]:
    """``{name: base64}`` as the files a form's answers name. What a question takes is the form's to check."""
    if given in (None, {}):
        return {}
    if not isinstance(given, dict) or len(given) > MAX_FILES:
        raise core.InvalidInput("The files aren't valid.")
    out = {}
    for name, data in given.items():
        if not name or len(name) > MAX_FILE_NAME or not isinstance(data, str):
            raise core.InvalidInput("The files aren't valid.")
        try:
            body = base64.b64decode(data, validate=True)
        except ValueError:
            raise core.InvalidInput("The files aren't valid.") from None
        out[name] = File(name=name, size=len(body), head=body[:1024], body=body)
    return out


# -- a request ----------------------------------------------------------------------------------------


def refused(code: str, message: str, status: int, *, retryable: bool = False, action: dict | None = None):
    """A failure, as every caller answers one. ``action``: ``{label, url}``, what the person can do about it."""
    error = {"code": code, "message": message, "retryable": retryable}
    return JsonResponse({"error": {**error, "action": action} if action else error}, status=status)


_csrf = CsrfViewMiddleware(lambda request: None)


def csrf_refused(request) -> JsonResponse | None:
    """Django's own CSRF check, with a refusal in JSON, for a view that is ``csrf_exempt`` so that it can refuse a
    request too large to accept before the body is read (Django's middleware reads it)."""
    if _csrf.process_view(request, None, (), {}) is None:
        return None
    return refused("CSRF_FAILED", "Labs refused the request. Reload the page and try again.", 403)


def _limit(name: str) -> int:
    return MAX_SUBMIT_BODY if name == "submit" else MAX_BODY


def too_large(request, name: str) -> JsonResponse | None:
    """A refusal from the request's declared length, before anything reads its body, or None."""
    try:
        length = int(request.headers.get("content-length") or 0)
    except ValueError:
        return refused("INVALID_INPUT", "The request's length isn't valid.", 400)
    return refused("TOO_LARGE", "The request is too large.", 413) if length > _limit(name) else None


def _body(request, name: str) -> dict:
    if len(request.body) > _limit(name):
        raise core.InvalidInput("The request is too large.")
    try:
        data = json.loads(request.body or b"{}")
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise core.InvalidInput("The request isn't valid JSON.")
    return data


@sensitive_variables("data", "result")
def respond(
    request, name: str, open_caller: Callable[[], Caller], on_saved: Callable[[], object] | None = None
) -> JsonResponse:
    """Run the operation ``name`` for the caller `open_caller` returns. ``on_saved`` runs after a form is saved.

    An error `open_caller` raises that isn't this package's is the caller's own, and passes through."""
    try:
        data = _body(request, name)
        result = OPERATIONS[name](open_caller(), data)
    except core.InvalidInput as exc:
        logger.info("commcare_screens %s refused: %s", name, exc.code or "INVALID_INPUT")
        return refused(exc.code or "INVALID_INPUT", exc.message, 400)
    except core.SourceError as exc:
        logger.info("commcare_screens %s failed: %s", name, exc)
        code, retryable = getattr(exc, "code", ""), getattr(exc, "retryable", True)
        return refused(code or "HQError", str(exc), 502, retryable=retryable)
    if result.get("submitted") and on_saved:
        on_saved()
    return JsonResponse(result)
