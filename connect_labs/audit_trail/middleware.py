"""Audit context middleware.

Opens a buffered audit context for every request so data-access choke points
(``LabsRecordAPIClient``, ``ExportAPIClient``) and auth signals can record
events without a request object, then flushes the buffer after the response.

Ordering: must sit after AuthenticationMiddleware (needs request.user).
Flushing happens in the response phase of ``__call__``, which runs OUTSIDE the
view's ATOMIC_REQUESTS transaction — audit rows survive request rollbacks and
carry the final status code.
"""

import time
import uuid

from connect_labs.audit_trail import service
from connect_labs.audit_trail.context import AuditContext, reset_audit_context, set_audit_context
from connect_labs.audit_trail.models import Action, Outcome, Source
from connect_labs.utils.client_ip import client_ip


def _client_ip(request) -> str:
    """The address the load balancer saw (its own, rightmost, X-Forwarded-For entry), else
    REMOTE_ADDR. Never the leftmost entry: the caller writes that one."""
    return client_ip(request)[:45]


#: Methods that change something. A signed-in person's request with one of these that no
#: data choke point recorded is a ``submit`` event, so every app's writes are counted.
MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

#: Actions a data choke point records for a write; a request that has one needs no ``submit``.
WRITE_ACTIONS = frozenset({Action.CREATE, Action.UPDATE, Action.DELETE, Action.EXPORT})


def _is_recorded_write(event: dict) -> bool:
    """Whether a choke point's ``event`` says what the person did. Labs fetching from Connect on the way is
    an ``export`` event too, told by the ``endpoint`` it names (``export_client.py``), and does not."""
    if event.get("action") == Action.EXPORT and "endpoint" in (event.get("metadata") or {}):
        return False
    return event.get("action") in WRITE_ACTIONS


class AuditTrailMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def process_exception(self, request, exception):
        """Keep the class name of the exception a view raised, for the ``error`` event.

        Django turns the exception into a 500 response before ``__call__`` sees it, so this
        hook is the one place its class is known. The message is never kept: it can quote
        data. Returns None, so Django's own handling goes on unchanged.
        """
        request._audit_error_class = type(exception).__name__
        return None

    def __call__(self, request):
        started = time.monotonic()
        ctx = AuditContext(
            source=Source.WEB,
            ip_address=_client_ip(request),
            user_agent=request.headers.get("user-agent") or "",
            request_id=str(uuid.uuid4()),
            path=request.path,
            query_string=service.redact_query_string(request.META.get("QUERY_STRING", "")),
            buffer=[],
            request=request,
        )
        token = set_audit_context(ctx)
        try:
            response = self.get_response(request)
        except Exception as exc:
            # The exception escaped the view (500). Flush what we have so the
            # attempted access is still on record, then re-raise.
            if self._is_known_actor(request):
                request._audit_error_class = type(exc).__name__
                self._record_error(request, 500, started)
            service.flush_buffer(ctx, status_code=500)
            reset_audit_context(token)
            raise
        try:
            if response.status_code == 403 and self._is_known_actor(request):
                service.record(
                    Action.ACCESS_DENIED,
                    resource_type="http",
                    outcome=Outcome.FAILURE,
                    status_code=403,
                )
            if self._is_page_view(request, response):
                scope = self._page_scope(request)
                service.record(
                    Action.PAGE_VIEW,
                    resource_type="page",
                    status_code=response.status_code,
                    metadata={**scope.pop("metadata", {}), "duration_ms": _elapsed_ms(started)},
                    **scope,
                )
            elif response.status_code >= 500 and self._is_known_actor(request):
                self._record_error(request, response.status_code, started)
            elif self._is_submit(request, response, ctx):
                scope = self._page_scope(request)
                service.record(
                    Action.SUBMIT,
                    resource_type="http",
                    outcome=Outcome.FAILURE if response.status_code >= 400 else Outcome.SUCCESS,
                    status_code=response.status_code,
                    metadata={
                        **scope.pop("metadata", {}),
                        "method": request.method,
                        "duration_ms": _elapsed_ms(started),
                    },
                    **scope,
                )
            service.flush_buffer(ctx, status_code=response.status_code)
        finally:
            reset_audit_context(token)
        return response

    def _record_error(self, request, status_code: int, started: float) -> None:
        """A signed-in person's request that failed on the server: its class, never its message."""
        scope = self._page_scope(request)
        metadata = {**scope.pop("metadata", {}), "method": request.method, "duration_ms": _elapsed_ms(started)}
        error_class = getattr(request, "_audit_error_class", "")
        if error_class:
            metadata["error_class"] = error_class
        service.record(
            Action.ERROR,
            resource_type="http",
            outcome=Outcome.FAILURE,
            status_code=status_code,
            metadata=metadata,
            **scope,
        )

    def _is_submit(self, request, response, ctx) -> bool:
        """A signed-in person's write that no data choke point recorded.

        Apps that keep their own tables (supply chain, CEA, maps, marketplace, messaging ...)
        write without passing ``LabsRecordAPIClient``, so before ``submit`` their use left no
        trace beyond page views. A 403 is already an ``access_denied`` event; a request that
        recorded a create/update/delete/export needs nothing more, unless the export was only
        labs fetching from Connect.
        """
        if request.method not in MUTATING_METHODS or response.status_code == 403:
            return False
        if not self._is_known_actor(request):
            return False
        return not any(_is_recorded_write(event) for event in ctx.buffer or ())

    @staticmethod
    def _is_known_actor(request) -> bool:
        """Whether a 403 is worth recording as an access denial.

        §164.308(a)(1)(ii)(D) is about a KNOWN workforce member being refused
        access — that is the signal a reviewer acts on. An anonymous 403 is a
        stranger who was never going to get in: over 2026-07-24..28 every single
        one of the 82 recorded denials was unauthenticated, 75 of them bare `/`
        hits and the rest internet background scanners probing /admin/index.php,
        /admin/login.php, /admin/uploads.php. Recording those buries real
        denials in noise and trains reviewers to ignore the card — and it is the
        card an alarm would key on.

        Unauthenticated 403s remain in the web-server access logs, which is the
        right place for scanner traffic.
        """
        user = getattr(request, "user", None)
        return bool(user is not None and getattr(user, "is_authenticated", False))

    @staticmethod
    def _page_scope(request) -> dict:
        """The organisation / programme / opportunity the page was viewed in.

        Read from ``request.labs_context`` (set by the context middleware, URL or
        session), so a page view says which scope it belonged to without anyone
        parsing its URL later. Organisation is a slug, which the integer column
        cannot hold, so it rides in metadata. Labs usage analytics
        (``labs/admin/usage.py``) reads all three.
        """
        context = getattr(request, "labs_context", None) or {}
        scope = {}
        for key in ("opportunity_id", "program_id"):
            if isinstance(context.get(key), int):
                scope[key] = context[key]
        org = context.get("organization_id")
        if isinstance(org, str) and org:
            scope["metadata"] = {"organization_slug": org[:120]}
        return scope

    @staticmethod
    def _is_page_view(request, response) -> bool:
        """Authenticated HTML GET renders — the navigation record that makes a
        user's session reconstructable even for pages that touch no data.
        htmx partial refreshes are excluded (sub-page churn, not navigation)."""
        if request.method != "GET" or response.status_code != 200:
            return False
        user = getattr(request, "user", None)
        if user is None or not getattr(user, "is_authenticated", False):
            return False
        if request.headers.get("HX-Request"):
            return False
        content_type = response.headers.get("Content-Type", "") if hasattr(response, "headers") else ""
        return content_type.startswith("text/html")


def _elapsed_ms(started: float) -> int:
    """Wall time since ``started`` in whole milliseconds: the request's server time so far."""
    return round((time.monotonic() - started) * 1000)
