"""The JSON API the form player (``static/connect_web``) calls: a proxy to Formplayer, scoped on the server.

The browser names only the opportunity and the app kind (in the URL) and what the person did (a
menu path, an answer). Everything that decides *whose* data and *which* app — the HQ username, the
domain, the build id, the HQ token — comes from the checked-out worker's session through
`formplayer.target_for` (the worker's own opportunity list; a deliver app needs a claim). A
``username``, ``domain``, ``app_id`` or ``restoreAs`` in a request body is ignored.

A form session id is accepted only if labs opened it for this checkout (the labs user's
`WorkerSession`, so the same worker), opportunity and app — recorded in `models.FormSession` when
a navigation opens a form — so one opportunity's player can't drive another's form, and a second
tab can't lose the first tab's form (the Django session, where this used to live, is re-saved
whole by every request).

Every endpoint is a CSRF-protected POST (the progress read is a GET), returns JSON, and answers a
failure as ``{"error": {"code", "message", "retryable"}}`` with an HTTP status that says who is
at fault — never a token, a body from HQ that labs didn't choose to show, or a stack trace.
"""

from __future__ import annotations

import json
import logging
import re

from django.core.exceptions import PermissionDenied
from django.http import HttpResponse, JsonResponse
from django.middleware.csrf import CsrfViewMiddleware
from django.views import View
from django.views.decorators.csrf import csrf_exempt

from connect_labs.workspace_core.errors import NOT_DECLARED

from . import (
    aiki_strings,
    direct,
    engine,
    family_cases,
    formplayer,
    headless,
    media,
    screen_requests,
    service,
    work_areas,
    worker_day,
)
from .access import can_use
from .errors import (
    ENGINE_AUTH_FAILED,
    ENGINE_BUSY,
    ENGINE_STARTING,
    FAILED_USER_CREATE,
    SESSION_EXPIRED,
    SESSION_UNKNOWN,
    ConnectWebError,
    FormplayerError,
    GuardRefused,
    InvalidInput,
    NotConfigured,
    ServiceError,
    WorkerUnavailable,
    user_message,
)

logger = logging.getLogger(__name__)

#: A JSON request body larger than this is refused before parsing (a form's answers are small).
MAX_JSON_BODY = 2 * 1024 * 1024
#: A form saved with its photos, as base64 (the page sandbox passes on 4 MB).
MAX_SUBMIT_BODY = 6 * 1024 * 1024
#: Room for a multipart upload's other parts and boundaries, on top of the photo itself.
MULTIPART_OVERHEAD = 64 * 1024
#: Request header naming an agent's handled checkout (`connect_web_checkout`'s `checkout`). Without
#: it the page API acts as the labs user's default checkout (the pages' own).
CHECKOUT_HEADER = "X-Connect-Web-Checkout"
#: How long labs remembers that it opened a form session (engine.py keeps the table).
FORM_SESSION_TTL = engine.FORM_SESSION_TTL


def error_response(code: str, message: str, status: int, *, retryable: bool = False) -> JsonResponse:
    return JsonResponse({"error": {"code": code, "message": message, "retryable": retryable}}, status=status)


def _status_for(exc: ConnectWebError) -> tuple[int, bool]:
    """(HTTP status, retryable) for a refused or failed call."""
    if exc.error_code in (SESSION_EXPIRED, SESSION_UNKNOWN):
        return 410, False
    if isinstance(exc, InvalidInput):
        return 400, False
    if isinstance(exc, NotConfigured):
        return 503, False
    if isinstance(exc, GuardRefused | WorkerUnavailable):
        return 409, False
    if exc.error_code == FAILED_USER_CREATE:
        return 502, False  # fails the same way until HQ is fixed
    if isinstance(exc, FormplayerError):
        if exc.error_code in (ENGINE_BUSY, ENGINE_STARTING):
            return 503, True
        if exc.error_code == ENGINE_AUTH_FAILED:
            return 502, False
        return 502, exc.status is None or exc.status >= 500
    if isinstance(exc, ServiceError):
        return 502, exc.status is None or exc.status >= 500
    if exc.error_code == "NO_OPPORTUNITY_ACCESS":
        return 403, False
    return 400, False


def _status(exc: ConnectWebError) -> tuple[int, bool]:
    if isinstance(exc, headless.NotFound):
        return 404, False
    return _status_for(exc)


_csrf = CsrfViewMiddleware(lambda request: None)


class _JSONView(View):
    """Signed in and allowed (as JSON, not a redirect), with the user's open worker session.

    CSRF is checked here rather than by the middleware, so a request too large to accept is
    refused from its declared length *before* anything reads the body (the middleware reads a
    multipart POST — spooling its upload to disk — to look for a form token).
    """

    @classmethod
    def as_view(cls, **initkwargs):
        return csrf_exempt(super().as_view(**initkwargs))

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return error_response("SIGNED_OUT", "Sign in to labs again.", 401)
        if not can_use(request.user):
            return error_response("FORBIDDEN", "Connect Web isn't open to this account.", 403)
        if refused := self.refuse_early(request):
            return refused
        if request.method not in ("GET", "HEAD", "OPTIONS", "TRACE"):
            if _csrf.process_view(request, None, (), {}) is not None:
                return error_response("CSRF_FAILED", "Labs refused the request. Reload the page and try again.", 403)
        handle = request.headers.get(CHECKOUT_HEADER)
        if handle:
            # An agent's handled checkout (connect_web_checkout with a holder): the page API acts
            # as that checkout's worker, as the MCP tools do with `checkout` (ace#3631). Only the
            # labs user's own handle resolves; an ended one fails CHECKOUT_LOST naming the holder.
            try:
                self.worker_session = service.handled_session(request.user, handle)
            except ConnectWebError as exc:
                status, retryable = _status(exc)
                return error_response(
                    exc.error_code or type(exc).__name__, user_message(exc), status, retryable=retryable
                )
        else:
            self.worker_session = service.current_session(request.user)
        if self.worker_session is None:
            return error_response("NO_WORKER", "Pick a worker to act as first.", 409)
        try:
            service.touch(self.worker_session)  # the player in use keeps the checkout from looking idle
            return super().dispatch(request, *args, **kwargs)
        except PermissionDenied:
            return error_response("FORBIDDEN", "Connect Web isn't open to this account.", 403)
        except ConnectWebError as exc:
            status, retryable = _status(exc)
            logger.info("connect_web api %s failed: %s", type(self).__name__, exc)
            return error_response(exc.error_code or type(exc).__name__, user_message(exc), status, retryable=retryable)

    def refuse_early(self, request):
        """A response that refuses the request before its body is read, or None."""
        return None


class ProgressView(_JSONView):
    """Learn and delivery progress, polled by the opportunity page after a submission.

    ``?kind=learn|deliver`` (what the poller is waiting for) reads only that kind, fresh: one
    Connect call, the list coming from the cache. The other kind is ``null``. Without ``kind``,
    both (as the opportunity page has them).
    """

    http_method_names = ["get"]

    def get(self, request, opportunity_id):
        kind = request.GET.get("kind")
        if kind in service.APP_KINDS:
            data = service.progress(self.worker_session, opportunity_id, kind)
            claimed = data["claimed"]
            return JsonResponse(
                {
                    "claimed": claimed,
                    "learn": _learn_progress(data["learn"]) if kind == "learn" else None,
                    "deliver": _deliver_progress(data["delivery"]) if kind == "deliver" else None,
                }
            )
        detail = service.opportunity_detail(self.worker_session, opportunity_id)
        return JsonResponse(progress_of(detail))


class WorkAreasView(_JSONView):
    """The worker's Connect work areas in a claimed opportunity (`work_areas`), for "My work areas".

    ``GET`` → ``{"work_areas": [...], "counts": {status: n}}``; ``?fresh=1`` skips labs' cache.
    An unclaimed opportunity is a 409 like every deliver call.
    """

    http_method_names = ["get"]

    def get(self, request, opportunity_id):
        areas = work_areas.for_opportunity(self.worker_session, opportunity_id, fresh=request.GET.get("fresh") == "1")
        return JsonResponse({"work_areas": areas, "counts": work_areas.summary(areas)})


def _learn_progress(learn: dict | None) -> dict | None:
    if learn is None:
        return None
    latest = learn.get("latest_assessment") or {}
    return {
        "modules_done": learn["modules_done"],
        "modules_total": learn["modules_total"],
        "assessments": len(learn.get("assessments") or []),
        "latest_score": latest.get("score"),
        "passed": learn["passed"],
        "complete": learn["complete"],
    }


def _deliver_progress(delivery: dict | None) -> dict:
    deliveries = (delivery or {}).get("deliveries") or []
    statuses: dict[str, int] = {}
    for d in deliveries:
        key = str(d.get("status") or "pending")
        statuses[key] = statuses.get(key, 0) + 1
    return {
        "visits": len(deliveries),
        # The CommCare home screen's "Daily Visits" (ConnectJobRecord.numberOfDeliveriesToday).
        "today": service.visits_today(delivery),
        "statuses": statuses,
        "accrued": (delivery or {}).get("payment_accrued"),
    }


def progress_of(detail: dict) -> dict:
    return {
        "claimed": detail["claimed"],
        "learn": _learn_progress(detail["learn"]),
        "deliver": _deliver_progress(detail.get("delivery")),
    }


class _EngineView(_JSONView):
    """One Formplayer endpoint for the worker's opportunity and app kind."""

    http_method_names = ["post"]
    #: The client may send a body of this kind: "json" or "multipart".
    body_kind = "json"

    def post(self, request, opportunity_id, app_kind):
        if app_kind not in service.APP_KINDS:
            return error_response("NOT_FOUND", "Unknown app.", 404)
        formplayer.require_configured()
        data = self._body(request)
        tz_offset, tz_name = formplayer.clean_timezone(data.get("tz_offset_millis"), data.get("tz_from_browser"))
        # The same path the MCP tools and the journey check take (engine.py): target, signed
        # client, and a dropped target after an engine error.
        result, target = engine.run(
            self.worker_session,
            opportunity_id,
            app_kind,
            lambda fp: self.act(fp, data),
            tz_offset_millis=tz_offset,
            tz_from_browser=tz_name,
        )
        self._remember(result, target)
        self._keep_tree(result)
        return JsonResponse(result)

    def act(self, fp: formplayer.Formplayer, data: dict) -> dict:
        raise NotImplementedError

    def _limit(self) -> int:
        if self.body_kind == "multipart":
            return formplayer.media_max_bytes() + MULTIPART_OVERHEAD
        return MAX_JSON_BODY

    def refuse_early(self, request):
        """413 from the declared length, before the body is read or an upload spooled to disk."""
        try:
            length = int(request.headers.get("content-length") or 0)
        except ValueError:
            return error_response("INVALID_INPUT", "The request's length isn't valid.", 400)
        if length > self._limit():
            what = "photo" if self.body_kind == "multipart" else "request"
            return error_response("TOO_LARGE", f"The {what} is too large.", 413)
        return None

    def _body(self, request) -> dict:
        if self.body_kind == "multipart":
            return request.POST.dict()
        if len(request.body) > self._limit():
            raise InvalidInput("The request is too large.")
        try:
            data = json.loads(request.body or b"{}")
        except ValueError:
            raise InvalidInput("The request isn't valid JSON.") from None
        if not isinstance(data, dict):
            raise InvalidInput("The request isn't valid JSON.")
        return data

    # -- form sessions labs opened ------------------------------------------------------------
    def _remember(self, result: dict, target: formplayer.AppTarget) -> None:
        """Record a form session a navigation opened (one row per id; the first scope wins)."""
        session_id = engine.opened_form(result)
        if session_id is None or not isinstance(self, NavigateView):
            return  # only a navigation opens a form; other answers just echo the id
        engine.record_form_session(self.worker_session, session_id, target)

    def form_session(self, fp: formplayer.Formplayer, data: dict) -> str:
        """The request's form session id, if labs opened it for this checkout, opportunity and app."""
        self._form_row = engine.form_session(
            self.worker_session,
            data.get("session_id"),
            opportunity_id=fp.target.opportunity_id,
            app_kind=fp.target.app_kind,
        )
        return self._form_row.session_id

    def _keep_tree(self, result: dict) -> None:
        """A form labs keeps the answers of (opened through the MCP tools or the journey check) stays
        current when the page's API answers it too: `engine.submit` sends the kept answers, so a stale
        tree would submit the answers as they were before these (seen live: an assessment answered
        here was submitted with only its first answer, and refused as incomplete)."""
        row = getattr(self, "_form_row", None)
        if row is not None and row.last_tree and isinstance(self, _TREE_CHANGING):
            engine.keep_tree(row, result)


class NavigateView(_EngineView):
    def act(self, fp, data):
        selections = formplayer.clean_selections(data.get("selections"))
        if data.get("start") is True:
            # The player's first navigation after a page load: resync stale case data first.
            formplayer.ensure_fresh(fp, self.worker_session)
        return formplayer.navigate(
            fp,
            selections,
            offset=formplayer.clean_int(data.get("offset"), low=0, high=formplayer.MAX_OFFSET, name="The page"),
            search_text=formplayer.clean_search(data.get("search_text")),
            cases_per_page=formplayer.clean_int(
                data.get("cases_per_page"), low=1, high=formplayer.MAX_CASES_PER_PAGE, name="The page size"
            ),
        )


class DetailsView(_EngineView):
    def act(self, fp, data):
        selections = formplayer.clean_selections(data.get("selections"))
        if not selections:
            raise InvalidInput("Pick a case first.")
        return formplayer.details(fp, selections)


class AnswerView(_EngineView):
    def act(self, fp, data):
        session_id = self.form_session(fp, data)
        ix = formplayer.clean_ix(data.get("ix"))
        return formplayer.answer(fp, session_id, ix, formplayer.clean_answer(data.get("answer")))


class AnswerMediaView(_EngineView):
    body_kind = "multipart"

    def act(self, fp, data):
        session_id = self.form_session(fp, data)
        ix = formplayer.clean_ix(data.get("ix"))
        upload = self.request.FILES.get("file")
        if upload is None:
            raise InvalidInput("Choose a photo first.")
        if upload.size > formplayer.media_max_bytes():
            raise InvalidInput(
                f"The photo is too large (the limit is {formplayer.media_max_bytes() // (1024 * 1024)} MB)."
            )
        content = upload.read(formplayer.media_max_bytes() + 1)
        return formplayer.answer_media(fp, session_id, ix, content=content)


class NewRepeatView(_EngineView):
    def act(self, fp, data):
        return formplayer.new_repeat(fp, self.form_session(fp, data), formplayer.clean_ix(data.get("ix")))


class DeleteRepeatView(_EngineView):
    def act(self, fp, data):
        return formplayer.delete_repeat(fp, self.form_session(fp, data), formplayer.clean_ix(data.get("ix")))


class ChangeLocaleView(_EngineView):
    def act(self, fp, data):
        return formplayer.change_locale(fp, self.form_session(fp, data), formplayer.clean_locale(data.get("locale")))


#: The views whose response carries the form's new tree.
_TREE_CHANGING = (AnswerView, AnswerMediaView, NewRepeatView, DeleteRepeatView, ChangeLocaleView)


class SubmitView(_EngineView):
    def act(self, fp, data):
        session_id = self.form_session(fp, data)
        answers = formplayer.clean_answers(data.get("answers") or {})
        meta_location = formplayer.clean_meta_location(data.get("meta_location"))
        result = formplayer.submit(fp, session_id, answers, meta_location)
        if result.get("status") == "success":
            # Connect hears about the form from HQ later; progress is read back from Connect.
            logger.info(
                "connect_web: form submitted for opportunity %s (%s)", fp.target.opportunity_id, fp.target.app_kind
            )
            service.form_submitted(self.worker_session, fp.target.opportunity_id, fp.target.app_kind)
        return result


class SyncView(_EngineView):
    def act(self, fp, data):
        return formplayer.sync(fp, self.worker_session)


class MediaView(_JSONView):
    """One of the app's media files (``?path=jr://file/...``), from the build the worker runs (`media`).

    The file comes from HQ's public multimedia store, so no credential is involved; labs relays it
    so the player stays same-origin and the type and size are labs' choice. The type comes from the
    file's extension and HQ media type; ``nosniff`` and a sandboxing CSP keep an SVG or a mislabelled
    file from ever running as a page on labs' origin. The browser keeps it a day, then revalidates on
    the ETag (the HQ multimedia id, which names one immutable file) — a 304 costs no HQ call.
    """

    http_method_names = ["get", "head"]

    def get(self, request, opportunity_id, app_kind):
        if app_kind not in service.APP_KINDS:
            return error_response("NOT_FOUND", "Unknown app.", 404)
        jr_path = media.clean_jr_path(request.GET.get("path"))
        target = formplayer.target_for(self.worker_session, opportunity_id, app_kind)
        found = media.lookup(target, jr_path)
        if found is None:
            return error_response("NOT_FOUND", "This app has no such media file.", 404)
        headers = {
            "Cache-Control": f"private, max-age={media.BROWSER_MAX_AGE}",
            "ETag": found.etag,
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox",
            "Accept-Ranges": "bytes",
        }
        if found.etag in [t.strip() for t in request.headers.get("if-none-match", "").split(",")]:
            response = HttpResponse(status=304)
            for name, value in headers.items():
                response[name] = value
            return response
        try:
            content = media.fetch_cached(target.hq_base, found)
        except media.MediaTooLarge:
            return error_response("TOO_LARGE", "This media file is too large to show here.", 413)
        status, body = 200, content
        span = media.byte_range(request.headers.get("range"), len(content))
        if span is not None:
            status, body = 206, content[span[0] : span[1] + 1]
            headers["Content-Range"] = f"bytes {span[0]}-{span[1]}/{len(content)}"
        response = HttpResponse(body, status=status, content_type=found.content_type)
        for name, value in headers.items():
            response[name] = value
        response["Content-Disposition"] = 'inline; filename="{}"'.format(re.sub(r"[^A-Za-z0-9._-]", "_", found.name))
        return response


# ---------------------------------------------------------------------------
# The headless API (headless.py): an app as data, for custom pages on Connect Web
# ---------------------------------------------------------------------------


class _HeadlessView(_EngineView):
    """A POST naming the opportunity and app kind in the URL, and labels / answers in the body.

    Scoped as every engine call is (`engine.run` inside `headless`): the worker's own opportunity,
    a claim for deliver, the server's username, domain, build and token.
    """

    def post(self, request, opportunity_id, app_kind):
        if app_kind not in service.APP_KINDS:
            return error_response("NOT_FOUND", "Unknown app.", 404)
        formplayer.require_configured()
        return JsonResponse(self.handle(self._body(request), opportunity_id, app_kind))

    def handle(self, data: dict, opportunity_id: str, app_kind: str) -> dict:
        raise NotImplementedError


class CasesView(_HeadlessView):
    """``{module, form?, fresh?}`` → ``{title, columns, cases: [{case_id, <column header>: value}]}``.

    Every case the module's case list shows, all pages. `form` names the follow-up form whose case
    list to read when the module shows its forms first.
    """

    def handle(self, data, opportunity_id, app_kind):
        return headless.list_cases(
            self.worker_session,
            opportunity_id,
            app_kind,
            data.get("module"),
            form=data.get("form"),
            fresh=data.get("fresh") is True,
        )


class FillFormView(_HeadlessView):
    """``{module, form, case_id?, answers: {question id: answer}, meta_location?}`` → HQ's result.

    Opens the form (on the case, or a registration form), answers by question id and submits:
    ``{"submitted": true, "message"}`` or ``{"submitted": false, "errors": {question id: why}, "message"}``.
    """

    def handle(self, data, opportunity_id, app_kind):
        return headless.fill_form(
            self.worker_session,
            opportunity_id,
            app_kind,
            data.get("module"),
            data.get("form"),
            data.get("answers") or {},
            case_id=data.get("case_id"),
            meta_location=data.get("meta_location"),
        )


class FamilyCaseView(_HeadlessView):
    """``{family, name?}`` → ``{"case_id": <CommCare case id> | null}``: the case of one of the worker's
    families (a Connect delivery's entity id up to its first ``-``, and the family's name), read from
    the worker's restore (`family_cases`). Aiki's "Start visit" opens that case's form with it.
    Deliver only.
    """

    def handle(self, data, opportunity_id, app_kind):
        if app_kind != "deliver":
            raise InvalidInput("Families are in the deliver app.")
        family, name = data.get("family"), data.get("name")
        if not isinstance(family, str) or (name is not None and not isinstance(name, str)):
            raise InvalidInput("Name the family to look for.")
        return {"case_id": family_cases.case_for_family(self.worker_session, opportunity_id, family, name or "")}


class _DirectView(_EngineView):
    """The direct submission path (`direct.py`): no Formplayer. Same scoping, CSRF, body limit and
    errors as the engine routes; the deliver app only (Connect's deliveries are deliver forms).

    A request a sandboxed screen makes is held to what the screen's own code names
    (`screen_requests.screen_of`): ``self.screen``, None for labs' own pages.
    """

    def post(self, request, opportunity_id, app_kind):
        if app_kind != "deliver":
            return error_response("NOT_FOUND", "Direct submission is for the deliver app.", 404)
        self.screen = screen_requests.screen_of(request)
        return JsonResponse(self.handle(self._body(request), opportunity_id))

    def handle(self, data: dict, opportunity_id: str) -> dict:
        raise NotImplementedError


class _ScreenView(_DirectView):
    """A route that only means something for a screen."""

    def handle(self, data, opportunity_id):
        if self.screen is None:
            raise InvalidInput("This is for a screen, which names what it uses.", error_code=NOT_DECLARED)
        return self.handle_screen(data, opportunity_id)

    def handle_screen(self, data: dict, opportunity_id: str) -> dict:
        raise NotImplementedError


class DirectProjectView(_ScreenView):
    """``{}`` → ``{ready, forms, reads, queries}``: whether the worker's project has what the screen
    needs, each thing with ``{ok, problem}``."""

    def handle_screen(self, data, opportunity_id):
        return direct.project(self.worker_session, opportunity_id, self.screen)


class DirectFormsView(_DirectView):
    """``{}`` → ``{"forms": [{xmlns, name, case_type, direct, unsupported, contract}]}``: every form in
    the worker's build and whether labs can submit it without Formplayer."""

    def handle(self, data, opportunity_id):
        return {"forms": direct.forms(self.worker_session, opportunity_id, screen=self.screen)}


class DirectContractView(_DirectView):
    """``{form: xmlns, language?}`` → the form's submission contract (questions, choices, case operations,
    deliver units), compiled from the released XForm. A UI binds to it."""

    def handle(self, data, opportunity_id):
        return direct.describe(
            self.worker_session, opportunity_id, data.get("form"), language=data.get("language"), screen=self.screen
        )


class DirectCasesView(_DirectView):
    """``{case_types?: [..]}`` → ``{"cases": [{case_id, case_type, case_name, properties, index}]}``
    from the worker's HQ restore (no Formplayer)."""

    def handle(self, data, opportunity_id):
        return direct.cases(self.worker_session, opportunity_id, data.get("case_types"), screen=self.screen)


class DirectCaseView(_DirectView):
    """``{case_id}`` → ``{case, parents, children}`` from the worker's restore."""

    def handle(self, data, opportunity_id):
        return direct.case_with_family(self.worker_session, opportunity_id, data.get("case_id"), screen=self.screen)


class DirectSearchView(_DirectView):
    """``{case_type, filters?: {property: text | [text] | {from, to}}}`` → ``{"cases": [...], "more": bool}``
    from HQ's remote search, for a caseload too large to download. ``more``: HQ had more than it sent, so
    this is not the whole list. A project without case search is refused (``SEARCH_NOT_AVAILABLE``)."""

    def handle(self, data, opportunity_id):
        return direct.search(
            self.worker_session, opportunity_id, data.get("case_type"), data.get("filters"), screen=self.screen
        )


class DirectQueryView(_ScreenView):
    """``{query: name, values?: {parameter: text | [text] | {from, to}}}`` → ``{"rows": [...], "more": bool}``
    from one of the saved queries the screen names. Labs fills in whose cases they are."""

    def handle_screen(self, data, opportunity_id):
        return direct.run_query(
            self.worker_session, opportunity_id, self.screen, data.get("query"), data.get("values")
        )


class DirectFormSearchView(_DirectView):
    """``{form: xmlns, step, session: {step: what was typed or chosen}}`` → ``{cases, related}``: one of
    the searches the form's own design opens it from."""

    def handle(self, data, opportunity_id):
        return direct.form_search(
            self.worker_session,
            opportunity_id,
            data.get("form"),
            data.get("session"),
            data.get("step"),
            tz_offset_minutes=data.get("tz_offset_minutes"),
            language=data.get("language"),
            screen=self.screen,
        )


def _given(data: dict) -> dict:
    """What a form is opened with, as a check and a save both take it."""
    names = ("case_id", "session", "meta_location", "tz_offset_minutes", "language", "window_width")
    return {**{name: data.get(name) for name in names}, "contract_id": data.get("contract")}


class DirectCheckView(_DirectView):
    """What `DirectSubmitView` takes, without files → ``{questions, choices, errors, message}``: which
    questions are asked now, what each holds, and what a save would refuse. Saves nothing."""

    def handle(self, data, opportunity_id):
        return direct.check(
            self.worker_session,
            opportunity_id,
            data.get("form"),
            data.get("answers"),
            screen=self.screen,
            **_given(data),
        )


class DirectSubmitView(_DirectView):
    """``{form: xmlns, answers: {question id: value}, case_id?, session?, files?: {name: base64}, contract?,
    meta_location?, tz_offset_minutes?, language?, window_width?}`` → ``{submitted, message, form_id,
    case_transactions}`` or ``{submitted: false, errors: {question id: why}, message}``. Checked against
    the form's contract, then POSTed to HQ's receiver as the worker. An answer names a file as
    ``{"file": name}``."""

    def _limit(self) -> int:
        return MAX_SUBMIT_BODY

    def handle(self, data, opportunity_id):
        return direct.submit(
            self.worker_session,
            opportunity_id,
            data.get("form"),
            data.get("answers"),
            files=direct.read_files(data.get("files")),
            screen=self.screen,
            **_given(data),
        )


class AikiAsksView(_JSONView):
    """``GET`` → ``{"asks": [question, ...]}``: the Aiki assistant's quick questions from the worker's
    own state (`worker_day.quick_asks`) — the next family's visit, a payment to confirm, a visit to
    fix, learning not finished. Asked by the conversation after it has drawn (generic questions show
    until then), from the same cached reads the Today page makes; a failure is an empty list.
    """

    http_method_names = ["get"]

    def get(self, request):
        try:
            items = service.list_opportunities(self.worker_session)
            item = worker_day.focus_item(items, request.session.get(worker_day.AIKI_FOCUS_KEY))
            detail = service.opportunity_detail(self.worker_session, item["opp"]["opportunity_id"]) if item else None
        except ConnectWebError as exc:
            logger.info("connect_web aiki asks: %s", exc)
            return JsonResponse({"asks": []})
        return JsonResponse({"asks": worker_day.quick_asks(items, detail, lang=aiki_strings.language_for(request))})
