"""Driving the form engine as the checked-out worker, without a browser.

The browser player reaches Formplayer through `api.py`; the MCP tools (`mcp_tools.py`) and the
journey check (`journey.py`) reach it through here. Both go through the same pieces, so what
one proves the other does too:

* `run` -- the app target from the worker's own list (`formplayer.target_for`), a signed client
  carrying the worker's HQ token (`formplayer.client_for`), and the same recovery the API does
  on an engine error (the target is dropped, so the next call re-resolves the build);
* `record_form_session` / `form_session` -- the `FormSession` scoping table: a form session id
  is accepted only if a navigation in the same checkout opened it, for the same opportunity and
  app kind.

Here a form's question tree is also kept on its `FormSession` row (encrypted), because a caller
without a browser holds no tree of its own and a submit sends every answer (`answers_of`).
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from datetime import timedelta
from typing import Any

from django.utils import timezone

from . import formplayer, screens, service
from .errors import ENGINE_ERROR, NO_RELEASED_BUILD, SESSION_UNKNOWN, FormplayerError, HQError, InvalidInput
from .models import FormSession, WorkerSession

logger = logging.getLogger(__name__)

#: How long labs remembers that it opened a form session.
FORM_SESSION_TTL = timedelta(hours=12)


def run(
    worker_session: WorkerSession,
    opportunity_id: str,
    app_kind: str,
    act: Callable[[formplayer.Formplayer], Any],
    *,
    tz_offset_millis: int | None = None,
    tz_from_browser: str | None = None,
) -> tuple[Any, formplayer.AppTarget]:
    """Run `act(client)` against the worker's app for one opportunity and kind: ``(result, target)``.

    The opportunity must be in the worker's own list (a deliver app needs a claim). On an engine
    error the cached target (and its build id) is dropped: the app may have a new release.
    """
    if app_kind not in service.APP_KINDS:
        raise InvalidInput("Unknown app.")
    formplayer.require_configured()
    try:
        target = formplayer.target_for(worker_session, opportunity_id, app_kind)
    except HQError as exc:
        if exc.error_code == NO_RELEASED_BUILD:  # nothing cached but the 30 s negative build entry
            formplayer.forget_target(worker_session, opportunity_id, app_kind)
        raise
    fp = formplayer.client_for(
        worker_session, target, tz_offset_millis=tz_offset_millis, tz_from_browser=tz_from_browser
    )
    try:
        return act(fp), target
    except FormplayerError as exc:
        if exc.error_code == ENGINE_ERROR:
            formplayer.forget_target(worker_session, opportunity_id, app_kind, target)
        raise


# ---------------------------------------------------------------------------
# Form sessions labs opened (the scoping table)
# ---------------------------------------------------------------------------


def opened_form(result: Any) -> str | None:
    """The form session id a navigation result opened, or None (a menu or a case list)."""
    session_id = result.get("session_id") if isinstance(result, dict) else None
    if isinstance(session_id, str) and formplayer.SESSION_ID_RE.match(session_id):
        return session_id
    return None


def record_form_session(
    worker_session: WorkerSession, session_id: str, target: formplayer.AppTarget, *, tree: list | None = None
) -> None:
    """Record a form session a navigation opened (one row per id; the first scope wins).

    `tree` (MCP and journey callers only) is kept on the row, encrypted, for `answers_of`.
    """
    FormSession.objects.bulk_create(
        [
            FormSession(
                worker_session=worker_session,
                session_id=session_id,
                opportunity_id=target.opportunity_id,
                app_kind=target.app_kind,
                last_tree=json.dumps(tree) if tree is not None else "",
            )
        ],
        ignore_conflicts=True,
    )
    FormSession.objects.filter(
        worker_session=worker_session, created_at__lt=timezone.now() - FORM_SESSION_TTL
    ).delete()


def form_session(
    worker_session: WorkerSession, session_id: Any, *, opportunity_id: str | None = None, app_kind: str | None = None
) -> FormSession:
    """The `FormSession` row for `session_id`, if labs opened it in this checkout (and, when given,
    for this opportunity and app kind). Otherwise "start the form again"."""
    session_id = formplayer.clean_session_id(session_id)
    rows = FormSession.objects.filter(
        worker_session=worker_session, session_id=session_id, created_at__gte=timezone.now() - FORM_SESSION_TTL
    )
    if opportunity_id is not None:
        rows = rows.filter(opportunity_id=opportunity_id)
    if app_kind is not None:
        rows = rows.filter(app_kind=app_kind)
    row = rows.first()
    if row is None:
        raise InvalidInput("Start the form again.", error_code=SESSION_UNKNOWN)
    return row


def keep_tree(row: FormSession, result: Any) -> list | None:
    """Save the tree a form response carries on its row; return the tree now current (or None)."""
    tree = result.get("tree") if isinstance(result, dict) else None
    if isinstance(tree, list):
        row.last_tree = json.dumps(tree)
        FormSession.objects.filter(pk=row.pk).update(last_tree=row.last_tree)
        return tree
    return row.get_tree()


def answers_of(tree: list) -> dict[str, Any]:
    """Every answer in a tree, as ``submit-all`` takes it (the player's ``collectAnswers``): info → "OK"."""
    return {
        q["ix"]: "OK" if q.get("datatype") == "info" else q.get("answer")
        for q in screens.questions(tree)
        if isinstance(q.get("ix"), str)
    }


# ---------------------------------------------------------------------------
# Driving a form without a browser (the MCP tools, the journey check)
# ---------------------------------------------------------------------------


def navigate(
    worker_session: WorkerSession,
    opportunity_id: str,
    app_kind: str,
    selections: list[str] | None = None,
    *,
    start: bool = False,
    offset: int | None = None,
    search_text: str | None = None,
    cases_per_page: int | None = None,
) -> tuple[dict, formplayer.AppTarget]:
    """The app's root menu (no selections) or where a menu path leads, as the player navigates.

    `start` is the player's first navigation after a page load: the worker's case data is
    resynced first if labs hasn't lately (`formplayer.ensure_fresh`). A form it opens is recorded
    in the scoping table, with its tree.
    """
    path = formplayer.clean_selections(selections or [])

    def act(fp):
        if start:
            formplayer.ensure_fresh(fp, worker_session)
        return formplayer.navigate(
            fp,
            path,
            offset=formplayer.clean_int(offset, low=0, high=formplayer.MAX_OFFSET, name="The page"),
            search_text=formplayer.clean_search(search_text),
            cases_per_page=formplayer.clean_int(
                cases_per_page, low=1, high=formplayer.MAX_CASES_PER_PAGE, name="The page size"
            ),
        )

    result, target = run(worker_session, opportunity_id, app_kind, act)
    session_id = opened_form(result)
    if session_id is not None:
        record_form_session(worker_session, session_id, target, tree=result.get("tree"))
    return result, target


def _in_form(worker_session: WorkerSession, session_id: Any, act) -> tuple[FormSession, dict]:
    """Run `act(fp, row)` for a form session labs opened in this checkout; keep the tree it returns."""
    row = form_session(worker_session, session_id)
    result, _target = run(worker_session, row.opportunity_id, row.app_kind, lambda fp: act(fp, row))
    return row, result


def answer(worker_session: WorkerSession, session_id: Any, ix: Any, value: Any) -> tuple[dict, list | None]:
    """Answer one question: ``(Formplayer's response, the tree now current)``.

    A select may be answered by its label (`screens.coerce_answer`). A refused answer (a
    constraint) comes back without a tree: the form is unchanged, and the kept tree stands.
    """
    ix = formplayer.clean_ix(ix)

    def act(fp, row):
        value_for = screens.coerce_answer(screens.find(row.get_tree(), ix), value)
        return formplayer.answer(fp, row.session_id, ix, formplayer.clean_answer(value_for))

    row, result = _in_form(worker_session, session_id, act)
    return result, keep_tree(row, result)


def repeat(worker_session: WorkerSession, session_id: Any, ix: Any, action: str) -> tuple[dict, list | None]:
    """Add ("add", at the repeat's "add another" ix) or remove ("delete") a repeat instance."""
    ix = formplayer.clean_ix(ix)
    if action not in ("add", "delete"):
        raise InvalidInput('The repeat action is "add" or "delete".')
    call = formplayer.new_repeat if action == "add" else formplayer.delete_repeat
    row, result = _in_form(worker_session, session_id, lambda fp, row: call(fp, row.session_id, ix))
    return result, keep_tree(row, result)


def submit(worker_session: WorkerSession, session_id: Any, meta_location: Any = None) -> tuple[dict, FormSession]:
    """Submit the form with every answer it holds, as the player does (``submit-all``, prevalidated).

    The answers come from the tree kept on the form's row; a form opened in a browser (whose
    tree labs doesn't keep) is refused rather than submitted blind. On success, what the submit
    changes is dropped from the cache and the opportunity awaits Connect (`service.form_submitted`).
    """
    location = formplayer.clean_meta_location(meta_location)
    row = form_session(worker_session, session_id)
    tree = row.get_tree()
    if tree is None:
        raise InvalidInput(
            "Labs doesn't hold this form's answers (it was opened in a browser). Open it again here first."
        )
    result, _target = run(
        worker_session,
        row.opportunity_id,
        row.app_kind,
        lambda fp: formplayer.submit(fp, row.session_id, answers_of(tree), location),
    )
    if isinstance(result, dict) and result.get("status") == "success":
        logger.info("connect_web: form submitted for opportunity %s (%s), engine", row.opportunity_id, row.app_kind)
        service.form_submitted(worker_session, row.opportunity_id, row.app_kind)
        FormSession.objects.filter(pk=row.pk).delete()  # Formplayer has closed it
    return result, row


def instance(worker_session: WorkerSession, session_id: Any) -> tuple[dict, FormSession]:
    """The open form's instance XML (Formplayer ``get-instance``), for a form labs opened in this
    checkout: ``(Formplayer's response, the row)``. Read-only: the form stays open, nothing is sent."""
    row, result = _in_form(worker_session, session_id, lambda fp, row: formplayer.get_instance(fp, row.session_id))
    return result, row


def discard(worker_session: WorkerSession, session_id: Any) -> FormSession:
    """Close a form labs opened without submitting it: labs forgets the session, so no later answer
    or submit can reach it. Formplayer keeps its own copy, unsent, until its cleanup drops it; only a
    submit (``submit-all``) ever sends a form to HQ."""
    row = form_session(worker_session, session_id)
    FormSession.objects.filter(pk=row.pk).delete()
    logger.info("connect_web: form discarded for opportunity %s (%s), engine", row.opportunity_id, row.app_kind)
    return row
