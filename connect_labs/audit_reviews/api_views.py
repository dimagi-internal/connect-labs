"""Audit reviews API, called by the audit workflow's render code through the sandbox bridge.

    GET  /labs/audit-reviews/api/<workflow>/world/?opportunity_id=<opp>      sync, then the page's answer
    POST /labs/audit-reviews/api/<workflow>/decisions/?opportunity_id=<opp>  {"decisions": [...]}
    POST /labs/audit-reviews/api/<workflow>/events/?opportunity_id=<opp>     {"review_key", "id", "type", "payload"}
                                             type: action | comment | pin | unpin | owner
    GET  /labs/audit-reviews/api/<workflow>/link-preview/?url=<https link>&opportunity_id=<opp>
    GET  /labs/audit-reviews/api/<workflow>/ocs-bots/?opportunity_id=<opp>  the Open Chat Studio bots I can use
    GET  /labs/audit-reviews/api/<workflow>/definitions/?opportunity_id=<opp>&indicators=<ids>[&scope&format]
                                             the followed report's indicator definitions, read in its own scope
    GET  /labs/audit-reviews/api/<workflow>/open-reviews/?program_id=<program>  open reviews by entity, for a page
         that declares this workflow (KC Pulse's "Review #N" links); never syncs or changes anything
    GET  /labs/audit-reviews/api/<workflow>/calls/?opportunity_id=<opp>     LLO call notes (calls.py)
    POST /labs/audit-reviews/api/<workflow>/calls/?opportunity_id=<opp>     {"op", "id", ...}: change one
    POST /labs/audit-reviews/api/<workflow>/files/?opportunity_id=<opp>&name=<file name>  the file's bytes as the
                                             body; answers {"attachment": {id, name, size, type}} for an action
    GET  /labs/audit-reviews/api/<workflow>/files/<id>/?opportunity_id=<opp>  that document, as a download

Who may: a signed-in Dimagi staff member (audit reviews are for Dimagi staff only) who can read the
audit workflow as themselves, in a scope they may use. The workflow must declare the report it
follows (``config.read_workflows``), as any reader of another workflow's runs must. A sandboxed call
may only name its own workflow.

Anonymous callers get a bare 401 rather than a redirect: these answer JSON only.
"""

from __future__ import annotations

import json
import logging

from django.core.cache import cache
from django.http import FileResponse, HttpResponse, JsonResponse
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from connect_labs.audit_reviews import service
from connect_labs.utils.dimagi_user import is_dimagi_staff

logger = logging.getLogger(__name__)


def _display_name(user) -> str:
    return (getattr(user, "name", "") or getattr(user, "username", "") or "Staff").strip()[:200]


def _scope(request) -> dict:
    from connect_labs.workflow.views import _coerce_int, _validated_opportunity_id, _validated_program_id

    opp = _validated_opportunity_id(request, _coerce_int(request.GET.get("opportunity_id")))
    if opp:
        return {"opportunity_id": opp}
    program = _validated_program_id(request, _coerce_int(request.GET.get("program_id")))
    return {"program_id": program} if program else {}


def _open(request, workflow_id: int):
    """(source, dao, definition) for this request, or (None, response, None) when refused.

    The caller must close the dao."""
    from connect_labs.workflow import declared_reads
    from connect_labs.workflow.data_access import WorkflowDataAccess

    if not request.user.is_authenticated:
        return None, HttpResponse(status=401), None
    if not is_dimagi_staff(request.user):
        return None, JsonResponse({"error": "Audit reviews are for Dimagi staff."}, status=403), None
    framed_for = declared_reads.reader(request)
    if framed_for is not None and framed_for != workflow_id:
        return None, JsonResponse({"error": "Not this workflow's reviews."}, status=403), None
    scope = _scope(request)
    if not scope:
        return None, JsonResponse({"error": "opportunity_id or program_id is required."}, status=400), None
    try:
        dao = WorkflowDataAccess(request=request, **scope)
    except ValueError:
        return None, HttpResponse(status=401), None
    definition = dao.get_definition(workflow_id)
    if definition is None:
        dao.close()
        return None, JsonResponse({"error": "No such workflow."}, status=404), None
    report = service._config(definition).get("audit_source_workflow_id")
    if report and int(report) not in declared_reads.readable_definition_ids(definition):
        dao.close()
        return None, JsonResponse({"error": "The workflow does not declare the report it follows."}, status=403), None
    try:
        source = service.open_source(
            definition, **scope, may_read_workflow=lambda wf, sc: _can_read_workflow(request, wf, sc)
        )
    except service.Refused as e:
        dao.close()
        return None, JsonResponse({"error": str(e)}, status=400), None
    if source.source_workflow_id not in declared_reads.readable_definition_ids(definition):
        dao.close()
        return None, JsonResponse({"error": "The workflow does not declare the report it follows."}, status=403), None
    return source, dao, definition


def _can_read_workflow(request, workflow_id: int, scope: dict) -> bool:
    """Whether this person can read ``workflow_id`` in ``scope``, with their own sign-in (the records
    API checks their access to that opportunity or program)."""
    from connect_labs.workflow.data_access import WorkflowDataAccess

    try:
        dao = WorkflowDataAccess(request=request, **scope)
    except ValueError:
        return False
    try:
        return dao.get_definition(int(workflow_id)) is not None
    except Exception:  # noqa: BLE001 -- unreadable means not readable; never move on a failed check
        logger.warning("audit_reviews: could not check access to workflow %s", workflow_id, exc_info=True)
        return False
    finally:
        dao.close()


def _body(request) -> dict:
    try:
        body = json.loads(request.body or b"{}")
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


def _opportunity_names(request, payload: dict) -> dict:
    """Names of the opportunities in these reviews, from the viewer's own Labs session (KC Pulse's runs
    carry ids only). Only opportunities the viewer's session lists; others stay as ids."""
    session = getattr(request, "session", None) or {}
    org_data = (session.get("labs_oauth") or {}).get("organization_data") or {}
    names = {
        str(o.get("id")): o.get("name") for o in org_data.get("opportunities") or [] if o.get("id") and o.get("name")
    }
    wanted = {str(o.get("id")) for o in ((payload.get("D") or {}).get("source") or {}).get("opportunities") or []}
    return {k: v for k, v in names.items() if k in wanted}


@require_GET
def world_api(request, workflow_id: int):
    source, dao, definition = _open(request, workflow_id)
    if source is None:
        return dao
    step = "reading KC Pulse's runs"
    try:
        service.sync(source, dao, definition)
        step = "working out the reviews"
        payload = service.world(source)
    except Exception as e:
        logger.exception("audit_reviews: could not build the world for workflow %s (%s)", workflow_id, step)
        # Staff only: say which step failed and how, so a report of it can be acted on.
        return JsonResponse(
            {"error": f"Could not read the reviews: failed while {step} ({type(e).__name__}).", "step": step},
            status=500,
        )
    finally:
        dao.close()
    return JsonResponse(
        {
            **payload,
            "opportunity_names": _opportunity_names(request, payload),
            "owner_candidates": service.owner_candidates(source),
            # Saved image audit setups a metric can use (made with the audit wizard's "Save as setup").
            "audit_setups": service.audit_setup_choices(),
            # Chatbot tasks (Settings) can be set up: the kinds there are, for the page to offer.
            "chatbot_kinds": sorted(service.CHATBOT_KINDS),
            "me": {"id": request.user.pk, "name": service.owner_name(request.user)},
        }
    )


@require_GET
def link_preview_api(request, workflow_id: int):
    """A link's title for a comment's card: {"url", "title"} (title null for a private page)."""
    from connect_labs.audit_reviews import links

    source, dao, _definition = _open(request, workflow_id)
    if source is None:
        return dao
    dao.close()
    # A person pasting links reads a handful; this keeps the endpoint from being a fetcher.
    key = f"audit_reviews:link-rate:{request.user.pk}"
    used = cache.get_or_set(key, 0, 60)
    if used >= 60:
        return JsonResponse({"error": "Too many link previews; try again in a minute."}, status=429)
    try:
        cache.incr(key)
    except ValueError:
        cache.set(key, 1, 60)
    try:
        return JsonResponse(links.preview(request.GET.get("url") or ""))
    except links.Refused as e:
        return JsonResponse({"error": str(e)}, status=400)


@require_GET
def ocs_bots_api(request, workflow_id: int):
    """The Open Chat Studio bots this person can use, for a chatbot task's picker in Settings:
    {"bots": [{id, name}]}, or {"bots": null, "connect_url"} when they have not connected OCS."""
    from connect_labs.workflow.actions import _ocs_bots

    source, dao, _definition = _open(request, workflow_id)
    if source is None:
        return dao
    dao.close()
    bots = _ocs_bots(request.user, request)
    if bots is None:
        return JsonResponse({"bots": None, "connect_url": "/labs/ocs/initiate/"})
    return JsonResponse({"bots": sorted(bots, key=lambda b: (b.get("name") or "").lower())})


@require_GET
def definitions_api(request, workflow_id: int):
    """The followed report's indicator definitions (``indicator-definitions/``'s answer, same query
    params: indicators, scope, format, download), looked up where that report lives.

    The page cannot ask KC Pulse's own endpoint for them: KC Pulse is owned by a program
    (``audit_source_program_id``) the audit workflow does not cover, so the sandbox refuses a request
    naming it. Here the program comes from the workflow's config, not from the caller, and is
    validated as any program scope is."""
    from connect_labs.workflow.views import _validated_program_id, explain_definitions_response

    source, dao, definition = _open(request, workflow_id)
    if source is None:
        return dao
    dao.close()
    hint = None
    pid = service._config(definition).get("audit_source_program_id")
    if pid:
        try:
            hint = _validated_program_id(request, int(pid))
        except (TypeError, ValueError):
            hint = None
    return explain_definitions_response(request, source.source_workflow_id, program_hint=hint)


@require_GET
def open_reviews_api(request, workflow_id: int):
    """The reviews open now, one per entity, for another page to link to: KC Pulse shows "Review #N" on
    each row and opens the review in the portal. Read-only.

    Answers ``{"workflow_id", "reviews": {<entity>: {"id", "type", "name"}}}``, entities keyed as the
    portal keys them (``program``, ``llo:<name>``, ``opp:<id>``, ``flw:<username>``). Only for Dimagi
    staff, and from a sandboxed page only when its workflow declares this one (``read_workflows``).
    Unlike ``world/`` it never syncs, opens or moves anything: it reads the stored result."""
    from connect_labs.audit_reviews.models import AuditSource
    from connect_labs.workflow import declared_reads
    from connect_labs.workflow.data_access import WorkflowDataAccess

    if not request.user.is_authenticated:
        return HttpResponse(status=401)
    if not is_dimagi_staff(request.user):
        return JsonResponse({"error": "Audit reviews are for Dimagi staff."}, status=403)
    refused = declared_reads.refusal(request, workflow_id)
    if refused is not None:
        return refused
    scope = _scope(request)
    if not scope:
        return JsonResponse({"error": "opportunity_id or program_id is required."}, status=400)
    try:
        dao = WorkflowDataAccess(request=request, **scope)
    except ValueError:
        return HttpResponse(status=401)
    try:
        definition = dao.get_definition(workflow_id)  # the viewer must be able to read the portal itself
    finally:
        dao.close()
    if definition is None:
        return JsonResponse({"error": "No such workflow."}, status=404)
    source = AuditSource.objects.filter(workflow_id=int(workflow_id)).first()
    payload = service.world(source, auto_apply=False) if source is not None else {}
    reviews = {
        rv["ent"]: {"id": rv["id"], "type": rv.get("type"), "name": rv.get("name")}
        for rv in payload.get("reviews") or []
        if rv.get("status") == "open" and rv.get("ent")
    }
    return JsonResponse({"workflow_id": int(workflow_id), "reviews": reviews})


#: What ``POST calls/`` can do, by ``op``. Each takes the body and returns the call it changed (or None).
CALL_OPS = ("save", "add_item", "update_item", "remove_item", "held", "carry", "import_notes")


@require_http_methods(["GET", "POST"])
def calls_api(request, workflow_id: int):
    """LLO call notes (``calls.py``).

    GET   {"calls": [...], "llos": [{key, name}], "drive_reader": <the address to share Gemini notes with>}:
          every planned call and the latest held ones.
    POST  {"op": save | add_item | update_item | remove_item | held | carry, "id": <call>, ...}:
          answers {"call": <the call changed>, "calls": [...]}, and "world" too when holding a call
          recorded actions on reviews. ``import_notes`` answers {"drafts": ...} (call_import.py) and
          changes nothing."""
    from connect_labs.audit_reviews import call_import, calls

    source, dao, _definition = _open(request, workflow_id)
    if source is None:
        return dao
    dao.close()
    if request.method == "GET":
        return JsonResponse(
            {
                "calls": calls.list_notes(source),
                "llos": calls.llos(service.world(source)),
                "drive_reader": call_import.reader_email(),
            }
        )
    body = _body(request)
    op = body.get("op")
    if op not in CALL_OPS:
        return JsonResponse({"error": "Unknown call operation."}, status=400)
    item = body.get("item") if body.get("item") is not None else {}
    if not isinstance(item, dict):
        return JsonResponse({"error": "A point must be an object."}, status=400)
    by = _display_name(request.user)
    out: dict = {}
    try:
        if op == "save":
            note = calls.save_note(source, body, user=request.user, by=by)
        elif op == "add_item":
            calls.add_item(source, body.get("id"), item, user=request.user, by=by)
            note = calls._note(source, body.get("id"))
        elif op == "update_item":
            calls.update_item(source, body.get("id"), item, by=by)
            note = calls._note(source, body.get("id"))
        elif op == "remove_item":
            calls.remove_item(source, body.get("id"), item.get("id"), by=by)
            note = calls._note(source, body.get("id"))
        elif op == "import_notes":
            note = calls._note(source, body.get("id"))
            out = {"drafts": call_import.draft_outcomes(note)}
        elif op == "held":
            out = calls.mark_held(source, body.get("id"), body, user=request.user, by=by)
            note = calls._note(source, body.get("id"))
            if out.get("recorded"):
                out["world"] = service.world(source)
        else:
            note = calls.carry_over(source, body.get("id"), body, user=request.user, by=by)
    except service.Refused as e:
        return JsonResponse({"error": e.args[0] if e.args else "Refused."}, status=409)
    return JsonResponse({**out, "call": calls.note_info(note), "calls": calls.list_notes(source)})


@require_POST
def decisions_api(request, workflow_id: int):
    source, dao, _definition = _open(request, workflow_id)
    if source is None:
        return dao
    dao.close()
    try:
        body = _body(request)
        done = service.record_decisions(
            source,
            body.get("decisions"),
            user=request.user,
            by=_display_name(request.user),
            run_id=body.get("run_id"),
        )
    except service.Refused as e:
        return JsonResponse({"error": e.args[0] if e.args else "Refused."}, status=409)
    return JsonResponse({"recorded": done, "world": service.world(source)})


@require_POST
def events_api(request, workflow_id: int):
    source, dao, _definition = _open(request, workflow_id)
    if source is None:
        return dao
    dao.close()
    body = _body(request)
    try:
        made = service.record_event(
            source,
            review_key=str(body.get("review_key") or ""),
            event_id=str(body.get("id") or ""),
            type=str(body.get("type") or ""),
            payload=body.get("payload") if isinstance(body.get("payload"), dict) else {},
            user=request.user,
            by=_display_name(request.user),
        )
    except service.Refused as e:
        return JsonResponse({"error": e.args[0] if e.args else "Refused."}, status=409)
    return JsonResponse({"recorded": made, "world": service.world(source)})


@require_POST
def files_api(request, workflow_id: int):
    """Upload one document (e.g. the record of an escalation): the request body is the file itself."""
    source, dao, _definition = _open(request, workflow_id)
    if source is None:
        return dao
    dao.close()
    if len(request.body or b"") > service.MAX_ATTACHMENT_BYTES:
        return JsonResponse({"error": "That file is too large."}, status=413)
    try:
        info = service.upload_attachment(
            source,
            request.body or b"",
            str(request.GET.get("name") or ""),
            user=request.user,
            by=_display_name(request.user),
        )
    except service.Refused as e:
        return JsonResponse({"error": e.args[0] if e.args else "Refused."}, status=400)
    return JsonResponse({"attachment": info})


@require_GET
def file_api(request, workflow_id: int, attachment_id: int):
    """One of this workflow's documents, always as a download (never shown inline)."""
    source, dao, _definition = _open(request, workflow_id)
    if source is None:
        return dao
    dao.close()
    found = service.open_attachment(source, attachment_id)
    if found is None:
        return JsonResponse({"error": "No such document."}, status=404)
    attachment, handle = found
    response = FileResponse(
        handle, as_attachment=True, filename=attachment.filename, content_type=attachment.content_type
    )
    response["X-Content-Type-Options"] = "nosniff"
    return response


def _settings_call(request, workflow_id: int, do):
    source, dao, _definition = _open(request, workflow_id)
    if source is None:
        return dao
    dao.close()
    body = _body(request)
    try:
        out = do(source, body)
    except service.Refused as e:
        return JsonResponse({"error": e.args[0] if e.args else "Refused."}, status=409)
    return JsonResponse(out)


@require_POST
def settings_preview_api(request, workflow_id: int):
    """What the reviews would look like under these settings. Saves nothing."""
    return _settings_call(
        request, workflow_id, lambda source, body: service.preview_settings(source, body.get("settings"))
    )


@require_POST
def settings_save_api(request, workflow_id: int):
    def do(source, body):
        saved = service.save_settings(
            source,
            body.get("settings"),
            user=request.user,
            by=_display_name(request.user),
            note=str(body.get("note") or ""),
            expected_version=body.get("expected_version"),
        )
        return {"saved": saved, "world": service.world(source)}

    return _settings_call(request, workflow_id, do)


@require_POST
def settings_undo_api(request, workflow_id: int):
    def do(source, body):
        saved = service.undo_settings(
            source, user=request.user, by=_display_name(request.user), expected_version=body.get("expected_version")
        )
        return {"saved": saved, "world": service.world(source)}

    return _settings_call(request, workflow_id, do)
