"""The connect-labs FastMCP 3.x server.

This replaces the hand-rolled JSON-RPC dispatch in ``transport.py``. It does
NOT replace the curated tool layer: connect-labs ships ~60 explicit,
composed tools (each calling the labs service layer directly) registered via
``tool_registry.register``. Rewriting all of them as ``@mcp.tool`` functions
would be a large, error-prone change and would force their hand-crafted JSON
schemas through FastMCP's signature inference. Instead we *bridge* the
existing registry into FastMCP: for every registered ``Tool`` we mount a
``RegistryTool`` whose ``parameters`` is the existing ``input_schema`` verbatim
and whose ``run`` executes the EXACT same path the old transport did —
resolve the authenticated user, enforce the write rate limit, call the same
handler, strip private keys, and write an ``MCPAuditLog`` row.

Net effect:
  * tool NAMES, DESCRIPTIONS, and input SCHEMAS are byte-identical to before,
  * tool BEHAVIOR is the same (same handler, same service layer),
  * the write rate limit and per-call audit are preserved,
  * the only thing that changed is the protocol plumbing (FastMCP 3.x
    Streamable-HTTP instead of the hand-rolled POST view).

Auth — per-user Personal Access Token (unchanged token system):
  * ``CommCarePATVerifier`` wraps the existing ``MCPAccessToken.verify(raw)``
    and returns a FastMCP ``AccessToken`` carrying the user id in ``sub`` /
    ``user_id`` claims. Tools run AS that user (recovered via
    ``current_user()``). The token model, minting (``token_views.py``,
    ``mcp_create_token``), and consent flow are untouched.

The module exposes:
  * ``mcp``            — the FastMCP instance (auth attached)
  * ``build_http_app()`` — builds the Streamable-HTTP ASGI app, called once
    from ``config/asgi.py`` at mount time.
"""

from __future__ import annotations

import asyncio
import contextvars
import functools
import json
import logging
import time
import traceback
import uuid
from typing import Any

from asgiref.sync import sync_to_async
from django.db import connections
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.auth import AccessToken, TokenVerifier
from fastmcp.server.dependencies import get_access_token, get_context, get_http_headers
from fastmcp.server.middleware import Middleware
from fastmcp.tools import Tool, ToolResult
from mcp.types import ToolAnnotations

from connect_labs.audit_trail.context import audit_context, get_audit_context
from connect_labs.labs.integrations.connect.api_client import LabsAPIError
from connect_labs.utils.request_telemetry import emit_tool_metric

from . import token_scopes
from .models import MCPAccessToken, MCPAuditLog
from .outline import AGENT_ANSWER_CHARS
from .progress import NULL_PROGRESS, make_thread_safe_reporter
from .rate_limit import enforce_write_limit
from .tool_registry import _REGISTRY, ANSWER_PATH, MCPToolError
from .tool_registry import Tool as RegistryToolSpec

logger = logging.getLogger(__name__)

SERVER_INSTRUCTIONS = (
    "Connect Labs MCP server. Tools run as the authenticated user "
    "(signed in through OAuth, or a per-user Personal Access Token)."
)


# ---------------------------------------------------------------------------
# DB connection cleanup — close per request, since Django's signals don't fire.
# ---------------------------------------------------------------------------


#: ValueErrors nobody raises to refuse a call: unreadable data, so a fault wherever they surface.
NOT_REFUSALS = (UnicodeError, json.JSONDecodeError)


def _tool_error(e: MCPToolError) -> ToolError:
    """The error a client receives: the message, and -- when the tool gave them -- its
    details (a query's ``category`` / ``retryable`` / ``recovery_action``) as a JSON line
    after it, so an agent and a View can act on them rather than parse prose."""
    if not e.details:
        return ToolError(e.message)
    return ToolError(f"{e.message}\n{json.dumps({'code': e.code, **e.details}, default=str)}")


@functools.cache
def _handler_params(handler) -> frozenset[str] | None:
    """The keyword arguments ``handler`` accepts, or None when it takes ``**kwargs``."""
    import inspect

    try:
        params = inspect.signature(handler).parameters.values()
    except (TypeError, ValueError):
        return None
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params):
        return None
    return frozenset(p.name for p in params if p.kind in (p.POSITIONAL_OR_KEYWORD, p.KEYWORD_ONLY))


def _unknown_arguments(spec, arguments: dict) -> list[str]:
    """Arguments neither the handler nor its declared schema takes (``wait`` and
    ``progress`` are the server's own)."""
    accepted = _handler_params(spec.handler)
    if accepted is None:
        return []
    declared = set((spec.input_schema or {}).get("properties") or {})
    return sorted(k for k in arguments if k not in accepted and k not in declared and k not in ("wait", "progress"))


def _missing_arguments(spec, arguments: dict) -> list[str]:
    """Arguments the tool's schema requires that were not given and that the handler has no default for."""
    import inspect

    required = (spec.input_schema or {}).get("required") or []
    try:
        params = inspect.signature(spec.handler).parameters
    except (TypeError, ValueError):
        return []
    return [
        name
        for name in required
        if name not in arguments and name in params and params[name].default is inspect.Parameter.empty
    ]


def _closing_connections(fn):
    """Wrap a sync callable so it closes this thread's DB connections on exit.

    This FastMCP app is mounted in ``config.asgi`` as a Starlette sub-app,
    OUTSIDE Django's ``ASGIHandler``. Django recycles DB connections via
    ``close_old_connections``, which is wired to the ``request_started`` /
    ``request_finished`` signals — signals that ONLY Django's request handling
    emits. An MCP request never reaches ``ASGIHandler``, so those signals never
    fire and nothing ever recycles the connection.

    Each MCP call resolves the PAT (``_verify_pat_sync``) and runs a tool
    (``_run_registry_tool``) inside an asgiref worker thread, which opens a
    thread-local Django connection. With ``CONN_MAX_AGE > 0`` that connection is
    kept open for reuse but, absent the request-finished signal, is never
    closed — it sits ``idle`` on RDS indefinitely, one leaked connection per
    worker thread, until the instance runs out of slots (issue #667).

    Closing here — in the ``finally``, in the SAME worker thread that opened the
    connection — restores per-request cleanup. ``close_all()`` (rather than
    ``close_old_connections()``) is deliberate: the asgiref thread pool churns,
    so a connection left open by ``CONN_MAX_AGE`` on a thread that never serves
    another MCP call would still leak; closing unconditionally guarantees it
    can't.

    Applied ONLY at the ``sync_to_async`` boundary (the production path). The
    in-process test bridge (``testing.call_tool``) calls the sync core directly
    on pytest-django's transactional connection — closing that would break test
    DB visibility — so the wrapper must NOT live inside the sync core itself.

    NOTE: ``config.asgi._ClosingConnectionsApp`` is now the PRIMARY,
    comprehensive close point — it wraps the whole ``/mcp`` mount and closes at
    the request boundary, covering auth + tools + audit + any future MCP DB
    entrypoint. This per-function wrapper is retained as defense-in-depth (and
    because the in-process test bridge relies on the sync core staying
    unwrapped); do not remove it without a strong reason.
    """

    @functools.wraps(fn)
    def _wrapped(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        finally:
            connections.close_all()

    return _wrapped


# ---------------------------------------------------------------------------
# Auth — per-user PAT verifier wrapping the existing MCPAccessToken model.
# ---------------------------------------------------------------------------

# Coarse scope advertised for a full-access PAT. Those act as the user; per-tool
# authorization happens inside each handler and the write rate limiter. A
# no-uservisit-data PAT is stamped ``connect_labs:no-uservisit-data`` instead, which
# makes it a restricted caller (``token_scopes``).
PAT_SCOPES = [token_scopes.TOKEN_SCOPE_STRINGS[token_scopes.FULL]]


def _verify_pat_sync(raw: str):
    """Synchronous PAT lookup + touch. Returns the token or None.

    Wraps the UNCHANGED ``MCPAccessToken.verify`` + ``touch`` exactly as the
    old ``auth.authenticate_request`` did.
    """
    token = MCPAccessToken.verify(raw)
    if token is None or not getattr(token.user, "is_active", False):
        # ``verify`` already refuses a deactivated user's token; checked again at the door.
        return None
    if token.scope in token_scopes.NOT_MCP_SCOPES:
        # A PAT that is not for MCP at all (a coaching-pictures token) is refused,
        # not mapped to a tool set; no OAuth or delegated token matches it either.
        return None
    token.touch()
    return token


def _verify_bearer_sync(raw: str, presented_jkt: str | None = None):
    """``_resolve_bearer_sync``, narrowed for anyone who reaches labs only through CommCare.

    ``/o/`` (the MCP sign-in) is outside the labs session boundary, so a CommCare-only session
    could mint a token there, and every Connect tool acts as the user with a Connect token a
    CommCare-only identity does not have. So such a person gets in with exactly one kind of
    credential, a PAT of the ``commcare`` scope (minted at /commcare/tokens/), which
    ``allowed_tools`` confines to ``COMMCARE_TOOLS``. Any other credential is refused here, at the
    one door.
    """
    resolved = _resolve_bearer_sync(raw, presented_jkt)
    if resolved is not None:
        from connect_labs.hqdata.access import is_commcare_only

        user, method, _client_id, scopes, _extra = resolved
        if is_commcare_only(user) and not (method == "pat" and token_scopes.is_commcare(scopes)):
            return None
    return resolved


def _resolve_bearer_sync(raw: str, presented_jkt: str | None = None):
    """Resolve a bearer to ``(user, auth_method, client_id, scopes, extra_claims)``, or None.

    A Personal Access Token first -- unchanged, for scripts and headless agents --
    then an OAuth access token from the standard MCP sign-in (``oauth.py``), then
    a token canopy redeemed for a visitor (the canopy SDK's jwt-bearer grant).
    Only that last kind is DPoP-bound, so only it looks at ``presented_jkt``: the
    key the request's DPoP proof was signed with, as checked by ``dpop_gate``.
    """
    pat = _verify_pat_sync(raw)
    if pat is not None:
        scopes = [
            token_scopes.TOKEN_SCOPE_STRINGS.get(
                pat.scope, token_scopes.TOKEN_SCOPE_STRINGS[token_scopes.NO_USERVISIT_DATA]
            )
        ]
        return pat.user, "pat", str(pat.user.pk), scopes, {}

    from .oauth import MCP_SCOPE, resolve_mcp_access_token

    resolved = resolve_mcp_access_token(raw)
    if resolved is not None:
        user, client_id, scopes = resolved
        return user, "oauth", client_id, scopes or [MCP_SCOPE], {}

    return _resolve_delegated_sync(raw, presented_jkt)


# ---------------------------------------------------------------------------
# Canopy acting as a visitor — the canopy SDK's host half, wired into labs' MCP.
# ---------------------------------------------------------------------------


def dpop_gate(app):
    """Wrap the MCP app: ``Authorization: DPoP`` is verified (proof, ``ath``,
    freshness, single use) and handed on as a plain bearer; everything else
    passes through untouched. A labs with no grant configured (no signing key,
    the grant not ticked at Labs Admin › Canopy agents, or an unreadable key)
    refuses a DPoP request 401
    ``invalid_dpop_proof`` — the SDK's gate, never a 500. See
    ``canopy_sdk.django.asgi.dpop_gate``."""
    from canopy_sdk.django.asgi import dpop_gate as sdk_dpop_gate

    from connect_labs.labs import canopy_settings

    def run_sync(fn, *args):
        # thread_sensitive: the ORM's connections are per-thread.
        return sync_to_async(_closing_connections(fn), thread_sensitive=True)(*args)

    gate = sdk_dpop_gate(app, run_sync=run_sync)

    async def with_agent_settings(scope, receive, send):
        # The gate builds canopy's host config ON the event loop, and whether the grant
        # is on is a saved setting (Labs Admin › Canopy agents): read it here, off the
        # loop, once per request, and hold the request to that one reading.
        if scope.get("type") != "http":
            await gate(scope, receive, send)
            return
        ticks = await run_sync(canopy_settings.current)
        with canopy_settings.bound(ticks):
            await gate(scope, receive, send)

    return with_agent_settings


def _resolve_delegated_sync(raw: str, presented_jkt: str | None):
    """A live delegated token as ``_verify_bearer_sync``'s tuple, else None.

    Live means what the SDK checks — known, unexpired, its subject active, and
    ALWAYS presented with a proof by the key it is bound to — plus that the
    subject is still a labs user to run the tools as.
    """
    from canopy_sdk.django.asgi import resolve_delegated

    from connect_labs.users.models import User

    # None while the grant is off (or the key is unreadable): no grants here,
    # so no delegated tokens either. Never raises for configuration.
    principal = resolve_delegated(raw, presented_jkt)
    if principal is None:
        return None
    try:
        user = User.objects.get(pk=int(principal.subject), is_active=True)
    except (TypeError, ValueError, User.DoesNotExist):
        return None
    return (
        user,
        "delegated",
        principal.client_id,
        list(principal.scopes),
        {
            # RFC 8693 / RFC 9449 shapes, so what the audit and the tool gate
            # read is the standard vocabulary rather than a private one.
            "act": {"sub": principal.actor},
            "cnf": {"jkt": principal.cnf_jkt},
            "expires_at": int(principal.expires_at),
            # The ID-JAG this token was redeemed from: which page it was granted on, for
            # the tools that hold a call to its page (labsdata/page_holds.py).
            "grant_jti": _grant_jti(raw),
        },
    )


def _grant_jti(raw: str) -> str:
    """The ``jti`` of the ID-JAG a live delegated token was redeemed from ("" if unknown)."""
    from canopy_sdk import contract
    from canopy_sdk.django.models import DelegatedToken

    return (
        DelegatedToken.objects.filter(token_checksum=contract.token_checksum(raw))
        .values_list("grant_jti", flat=True)
        .first()
        or ""
    )


def endpoint_restricted() -> bool:
    """True when this request came in on ``/mcp/no_user_visit/``.

    ``config/asgi.py`` marks the ASGI scope of every request on that mount. Read per
    MCP message from the HTTP request it arrived on, so a session opened on one URL
    and continued on the other is judged by the URL of each request.
    """
    try:
        from fastmcp.server.dependencies import get_http_request

        request = get_http_request()
    except Exception:  # noqa: BLE001 -- no HTTP request (in-process calls, tests)
        return False
    return request.scope.get("labs_mcp_endpoint") == token_scopes.NO_USER_VISIT_ENDPOINT


def restricted_call(access_token) -> bool:
    """True when this call must keep to "no user visit data", by endpoint or by credential."""
    if endpoint_restricted():
        return True
    claims = getattr(access_token, "claims", None) or {}
    # A person an admin set to "no user visit data" is restricted on every address,
    # with every kind of credential, including a delegated one.
    if claims.get("labs_restricted_user"):
        return True
    if claims.get("auth_method") in ("pat", "oauth"):
        return token_scopes.is_restricted(getattr(access_token, "scopes", None))
    return False


def allowed_tools(access_token) -> frozenset[str] | None:
    """The tools a caller may reach, or ``None`` for "every tool" (full PATs, OAuth sign-ins).

    A call is limited by its credential and by its endpoint, and the two only ever
    narrow each other:

    * a token issued by the delegated grant reaches its scopes' tools
      (``connect_labs.labs.canopy.SCOPE_TOOLS``) — never widened;
    * a restricted call (``restricted_call``: the ``/mcp/no_user_visit/`` endpoint, a
      no-uservisit-data PAT, or an ``mcp:no-uservisit-data`` sign-in) reaches
      ``token_scopes.RESTRICTED_TOOLS``, some of them only on generated data
      (``visit_access``).
    """
    permitted: frozenset[str] | None = None
    claims = getattr(access_token, "claims", None) or {}
    if claims.get("auth_method") == "delegated":
        from connect_labs.labs import canopy

        permitted = canopy.allowed_tools(getattr(access_token, "scopes", None) or [])
        # A token that can start a job can follow it. job_status still shows only jobs
        # whose tool this token reaches (tools/jobs.py).
        if any(getattr(_REGISTRY.get(name), "long_running", False) for name in permitted):
            permitted = permitted | token_scopes.JOB_TOOLS
    if restricted_call(access_token):
        permitted = token_scopes.RESTRICTED_TOOLS if permitted is None else permitted & token_scopes.RESTRICTED_TOOLS
    if token_scopes.is_commcare(getattr(access_token, "scopes", None)):
        if permitted is None:
            # commcare_project_sync hands back a job id for anything past 30s; a CommCare-only person
            # must be able to follow and cancel it. Never added once another limit narrows the set.
            permitted = token_scopes.COMMCARE_TOOLS | token_scopes.JOB_TOOLS
        else:
            permitted = permitted & token_scopes.COMMCARE_TOOLS
    return permitted


class CommCarePATVerifier(TokenVerifier):
    """Resolve a bearer -- a Personal Access Token or an OAuth access token -- to an AccessToken.

    Mirrors the old ``auth.authenticate_request`` contract for PATs: a valid,
    active, non-expired ``MCPAccessToken`` resolves to its user. An OAuth access
    token resolves when it is live, carries the ``mcp`` scope and was issued to an
    MCP client (``oauth.resolve_mcp_access_token``). Anything else
    (missing/garbage/revoked/expired) returns ``None``, which FastMCP turns into a
    401. Either way the tools run as the resolved user.
    """

    async def verify_token(self, token: str) -> AccessToken | None:
        if not token:
            return None
        from canopy_sdk.host import presented_dpop_jkt

        resolved = await sync_to_async(_closing_connections(_verify_bearer_sync), thread_sensitive=True)(
            token, presented_dpop_jkt.get()
        )
        if resolved is None:
            return None
        user, auth_method, client_id, scopes, extra = resolved
        claims = {
            "sub": str(user.pk),
            "user_id": user.pk,
            "username": getattr(user, "username", "") or "",
            "auth_method": auth_method,
            # The person is held to "no user visit data" whatever credential and
            # address they use (User.mcp_no_uservisit_data; restricted_call).
            "labs_restricted_user": bool(getattr(user, "mcp_no_uservisit_data", False)),
        }
        expires_at = extra.pop("expires_at", None)
        claims.update(extra)
        return AccessToken(
            token=token,
            client_id=client_id,
            scopes=scopes,
            expires_at=expires_at,
            claims=claims,
        )


def current_user():
    """Return the authenticated Django user, or None.

    Recovers the user id from the FastMCP access token (set by
    ``CommCarePATVerifier``) and loads the Django user. Used inside tool
    execution so handlers run AS the caller — the same ``user`` object the
    old transport passed straight through from ``authenticate_request``.
    """
    access = get_access_token()
    if access is None:
        return None
    claims = access.claims or {}
    uid = claims.get("user_id")
    if uid is None:
        uid = claims.get("sub")
    if uid is None:
        return None
    try:
        uid = int(uid)
    except (TypeError, ValueError):
        return None
    from connect_labs.users.models import User

    try:
        return User.objects.get(pk=uid)
    except User.DoesNotExist:
        return None


# ---------------------------------------------------------------------------
# Audit — same MCPAuditLog write the old transport did, per tool call.
# ---------------------------------------------------------------------------


#: When the tool call in progress started (``time.monotonic()``), for its log row's duration.
_call_started: contextvars.ContextVar[float | None] = contextvars.ContextVar("mcp_call_started", default=None)


def _scope_ids(arguments: dict) -> dict:
    """The organisation / programme / opportunity a call's arguments name.

    Read from the top-level arguments every tool uses for scope; anything that
    is not a plain id (a string that is not digits, a nested object) is ignored,
    so nothing but opaque ids reaches the log.
    """

    def as_int(value):
        if isinstance(value, bool):
            return None
        if isinstance(value, int):
            return value if 0 < value < 2**31 else None
        if isinstance(value, str) and value.isdigit() and len(value) <= 9:
            return int(value)
        return None

    arguments = arguments if isinstance(arguments, dict) else {}
    opps = []
    raw = arguments.get("opportunity_ids")
    for value in [arguments.get("opportunity_id"), *(raw if isinstance(raw, list) else [])]:
        opp = as_int(value)
        if opp is not None and opp not in opps:
            opps.append(opp)
    org = arguments.get("organization_id") or arguments.get("organization_slug") or ""
    return {
        "opportunity_ids": opps[:50],
        "program_id": as_int(arguments.get("program_id")),
        "organization_slug": org[:120] if isinstance(org, str) else "",
    }


def _write_audit(
    user,
    tool_name: str,
    arguments: dict,
    *,
    success: bool,
    is_write: bool = False,
    error_code: str = "",
    version_before: int | None = None,
    version_after: int | None = None,
    client_id: str = "",
    actor: str = "",
    execution: dict | None = None,
) -> None:
    """Best-effort audit write. Never raises — failure to log must not abort
    a tool call. Identical semantics to ``transport._log``.

    ``client_id`` / ``actor`` are set only for a delegated call (canopy acting
    for the visitor, who is ``user``)."""
    try:
        ctx = get_audit_context()
        started = _call_started.get()
        MCPAuditLog.objects.create(
            request_id=(ctx.request_id if ctx is not None else "")[:64],
            duration_ms=round((time.monotonic() - started) * 1000) if started is not None else None,
            **_scope_ids(arguments),
            client_id=(client_id or "")[:255],
            actor=(actor or "")[:100],
            execution=execution or {},
            user=user if (user and getattr(user, "is_authenticated", False)) else None,
            tool_name=tool_name,
            is_write=is_write,
            arguments=arguments if is_write else {},
            success=success,
            error_code=error_code or "",
            version_before=version_before,
            version_after=version_after,
        )
    except Exception:  # noqa: BLE001
        logger.exception("Failed to write MCPAuditLog row (non-fatal)")


# ---------------------------------------------------------------------------
# Tool bridge — one RegistryTool per entry in the legacy _REGISTRY.
# ---------------------------------------------------------------------------


def _delegation_audit(actor_header: str = "") -> dict:
    """Audit fields for a delegated call, or {} for everyone else."""
    access = get_access_token()
    claims = getattr(access, "claims", None) or {}
    if claims.get("auth_method") != "delegated":
        return {}
    # The client (canopy) and the agent it says is acting. The header is
    # informational — logged, never trusted for anything — so it is recorded
    # beside the authenticated client rather than instead of it.
    from . import execution

    call = execution.current()
    return {
        "client_id": access.client_id or "",
        "actor": actor_header or "",
        # Who canopy says executed the call -- agent, commit, declaration, runner --
        # as verified, or why it could not be.
        "execution": call.audit() if call else {},
    }


def _reads_as_agent(headers) -> bool:
    """Whether an agent reads this call's answer itself: Claude Code calling directly, or an agent's turn
    through canopy, which vouches for it with ``Canopy-Execution`` (a person's own View carries
    ``Canopy-View`` instead). Decides only how a long answer is laid out, so the header is not verified."""
    return headers.get("user-agent", "").startswith("claude-code/") or "canopy-execution" in headers


def _answer(spec, structured: dict, path: str | None, limit: int | None) -> dict:
    """What a call that only reads sends back: the part at ``path`` when the caller asked for one, and an outline
    with how to read each part when that is longer than ``limit``, the most this caller can receive (``outline``).

    ``limit`` is set for an agent only (``_reads_as_agent``). A script or a View reads fields out of the answer
    without looking at it, so for them a long answer stays whole."""
    from . import outline

    if path == outline.WHOLE:
        return structured
    if path:
        structured = {ANSWER_PATH: path, "value": outline.part_at(structured, path), **outline.notes_of(structured)}
    return outline.cut(structured, spec.name, limit, within=path or "") if limit else structured


def _run_registry_tool(
    spec: RegistryToolSpec,
    arguments: dict,
    progress=NULL_PROGRESS,
    actor_header: str = "",
    answer_limit: int | None = None,
) -> ToolResult:
    """Execute a legacy registry tool. Runs synchronously (in FastMCP's
    threadpool) so the existing sync handlers + ORM work unchanged.

    This is a faithful port of ``transport._handle_tools_call``: same user
    resolution, write-limit enforcement, audit writes, private-key stripping,
    and error wrapping. The only difference is the return shape — a FastMCP
    ``ToolResult`` instead of a JSON-RPC envelope (FastMCP builds the envelope).
    """
    user = current_user()
    # MCP traffic bypasses Django middleware (FastMCP mounts outside the
    # ASGIHandler), so open the audit context here — data-access calls inside
    # handlers are then attributed to the PAT's user, and so is anything the
    # error paths below report to Sentry. It wraps the WHOLE call, not just the
    # handler, because the most valuable events to attribute are the ones the
    # except-branches log.
    from connect_labs.labs.integrations.ocs.ocs_tokens import mcp_caller

    # mcp_caller: any pipeline this call runs reads Open Chat Studio as this user, never
    # with the server's team key (ocs_tokens.current_mcp_caller).
    from . import execution

    with (
        audit_context(
            user=user,
            source="mcp",
            request_id=f"mcp:{uuid.uuid4().hex}",
            path=f"mcp:{spec.name}",
        ),
        mcp_caller(user),
        # Canopy acting for a visitor: verify its Canopy-Execution statement ONCE for
        # this call (it is single-use) and keep it for every check the call makes.
        execution.bound(_call_execution(spec.name, arguments)) as call,
        # ...or, for a call from a View, its Canopy-View: the person's own click.
        execution.bound_view(_call_view(spec, arguments, call)),
    ):
        began = time.monotonic()
        started = _call_started.set(began)
        ok = False
        try:
            result = _run_registry_tool_inner(spec, arguments, user, progress, actor_header, answer_limit)
            ok = True
            return result
        finally:
            _call_started.reset(started)
            emit_tool_metric(spec.name, round((time.monotonic() - began) * 1000), ok=ok)


def _call_execution(tool_name: str, arguments: dict):
    """This delegated call's verified statement (or refusal); None for any other caller.
    The statement must be for THIS ``tools/call`` -- this tool, these arguments."""
    from . import execution

    access = get_access_token()
    if (getattr(access, "claims", None) or {}).get("auth_method") != "delegated":
        return None
    return execution.for_this_request(
        access, rpc=("tools/call", {"name": tool_name, "arguments": dict(arguments or {})})
    )


def _view_uri(spec) -> str:
    """The View a tool belongs to (its ``_meta.ui.resourceUri``), or ""."""
    ui = (getattr(spec, "meta", None) or {}).get("ui") or {}
    return str(ui.get("resourceUri") or "")


def app_only(spec) -> bool:
    """A tool only a View may call (``_meta.ui.visibility == ["app"]``): the person's click."""
    ui = (getattr(spec, "meta", None) or {}).get("ui") or {}
    return list(ui.get("visibility") or ()) == ["app"]


def _call_view(spec, arguments: dict, call):
    """This delegated call's verified ``Canopy-View`` (or why not), for a tool that belongs
    to a View and a call that carries no verified agent statement; None for anything else.
    Verified once here (it is single-use) and kept for the call (``execution.current_view``)."""
    from . import execution

    if call is None or call.execution is not None:
        return None  # not delegated, or an agent's call: never a View
    uri = _view_uri(spec)
    if not uri:
        return None
    return execution.view_for_this_call(get_access_token(), uri=uri, tool_name=spec.name, arguments=arguments)


def view_denial(spec) -> str | None:
    """Why this delegated call may not make an app-only tool's call, or None.

    Hosts hide an app-only tool from the agent, but that is the host's rule: labs admits the
    call only on canopy's signed word that it is the person's own View (``Canopy-View``, for
    this very ``tools/call``) -- never on the absence of an agent's statement."""
    from . import execution

    if not app_only(spec) or execution.is_persons_view():
        return None
    view = execution.current_view()
    why = view.refused if view is not None else "no_statement"
    return (
        f"{spec.name} is the person's own click in canopy's card, and canopy did not say this call is "
        f"their View ({why}). The agent cannot make it."
    )


def policy_denial(tool_name: str, arguments: dict, user, restricted: bool, delegated: bool = False) -> str | None:
    """Why this call is refused on policy grounds, or None. Raises nothing.

    The checks every tool call passes after its scope: what a restricted caller may do
    with synthetic tools, the generated-only visit readers, and the labs-only access
    gate. A long-running job runs them again when it starts (``jobs.execute``), so a
    job queued a moment before an opportunity or a membership changed is held to
    the rules as they are when it runs.
    """
    if restricted:
        from .visit_access import synthetic_denied_reason

        reason = synthetic_denied_reason(tool_name, arguments)
        if reason:
            return reason
    # Without access to user visit data, a tool that reads visits runs only when every
    # opportunity the call reads holds generated data.
    if restricted and tool_name in token_scopes.GENERATED_ONLY_TOOLS:
        from .visit_access import denied_reason

        reason = denied_reason(user, tool_name, arguments)
        if reason:
            return reason
    # Canopy acting for a visitor: a tool that shows the agent visit data runs on real
    # data only for an agent labs has cleared (labs/canopy_panel.py) -- the rule that
    # also keeps the panel off such a page.
    if delegated:
        from .visit_access import delegated_denied_reason

        reason = delegated_denied_reason(user, tool_name, arguments)
        if reason:
            return reason
    # Central labs-only access gate. Any tool scoped to a labs-only opp/program
    # routes to the local backend with no downstream Connect membership check, so
    # enforce the synthetic access model here -- one place every tool passes through,
    # rather than relying on each handler to remember its own gate. Real opps are
    # untouched (the production API enforces them per request).
    spec = _REGISTRY.get(tool_name)
    skip = spec.scope_gated_in_handler if spec is not None else ()
    return labs_only_arguments_denied_reason(user, {k: v for k, v in arguments.items() if k not in skip})


def labs_only_arguments_denied_reason(user, arguments) -> str | None:
    """The labs-only gate over EVERY opportunity and program a call names.

    Not only the top-level ``opportunity_id`` / ``program_id``: a scope also arrives
    as a list (``pipeline_preview``'s ``opportunity_ids``), under a prefixed name
    (``workflow_clone``'s ``source_opportunity_id`` / ``target_program_id``) or nested
    (``workflow_add_pipeline_source``'s ``home_scope``, a ``registry_source``, each
    ``pipeline_sources[].home_scope``, ``program_admin_demo_seed``'s ``opps[]``). Each
    of those tools once let a caller read or write a labs-only opportunity it could
    not open, because its author did not repeat the check (#3123). So the whole
    argument tree is walked, and any key ending in ``opportunity_id(s)`` or
    ``program_id(s)`` is gated. A scope reached only through a record id (a workflow,
    a run) is still the handler's to resolve.
    """
    from connect_labs.labs.synthetic.access import labs_only_scope_denied_reason

    for kind, value in _named_scopes(arguments):
        reason = labs_only_scope_denied_reason(user, **{kind: value})
        if reason:
            return reason
    return None


_SCOPE_KEY_SUFFIXES = (
    ("opportunity_ids", "opportunity_id"),
    ("program_ids", "program_id"),
    ("opportunity_id", "opportunity_id"),
    ("program_id", "program_id"),
)


def _named_scopes(value, depth: int = 0):
    """Yield ``(kind, id)`` for every opportunity or program named anywhere in ``value``."""
    if depth > 8:
        return
    if isinstance(value, dict):
        for key, item in value.items():
            kind = next((k for suffix, k in _SCOPE_KEY_SUFFIXES if str(key).endswith(suffix)), None)
            if kind is not None:
                for one in _id_list(item):
                    if not isinstance(one, (dict, list)):
                        yield kind, one
            yield from _named_scopes(_decoded(item), depth + 1)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _named_scopes(_decoded(item), depth + 1)


def _decoded(value):
    """MCP arguments can arrive as a JSON string despite their declared schema."""
    if isinstance(value, str) and value[:1] in ("[", "{"):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def _id_list(value) -> list:
    """An id argument as the tool will read it: one id, or a list of them."""
    value = _decoded(value)
    if isinstance(value, (list, tuple)):
        return list(value)
    return [] if value is None else [value]


def _run_registry_tool_inner(
    spec: RegistryToolSpec,
    arguments: dict,
    user,
    progress=NULL_PROGRESS,
    actor_header: str = "",
    answer_limit: int | None = None,
) -> ToolResult:
    """The gate → run → audit body of a tool call, inside an open audit context."""
    audit = functools.partial(_write_audit, **_delegation_audit(actor_header))

    # A delegated token (canopy acting for a visitor) reaches only the tools its
    # scopes map to. Checked here as well as in ToolScopeMiddleware, so a path
    # that reaches the tool without the middleware still cannot widen it.
    access_token = get_access_token()
    permitted = allowed_tools(access_token)
    if permitted is not None and spec.name not in permitted:
        audit(user, spec.name, arguments, success=False, error_code="PERMISSION_DENIED", is_write=spec.is_write)
        raise ToolError(f"This token's scope does not include {spec.name}.")
    restricted = restricted_call(access_token)
    if restricted:
        # Registry tools receive raw arguments -- FastMCP validates only its own
        # function tools -- so a declared "integer" is not enforced, and an id that is
        # interpolated into a URL path can carry a path. A restricted call is held to
        # the schema each tool declares.
        import jsonschema

        try:
            jsonschema.validate(arguments, spec.input_schema)
        except jsonschema.ValidationError as e:
            audit(user, spec.name, arguments, success=False, error_code="INVALID_SCHEMA", is_write=spec.is_write)
            raise ToolError(f"Invalid arguments for {spec.name}: {e.message}") from e
    unknown = _unknown_arguments(spec, arguments)
    if unknown:
        # An argument the tool does not take reached the handler as a TypeError and came
        # back as a traceback; say plainly what it takes instead (data_chat_eval: an agent
        # passed data_query's `workflow` to data_workflow_context).
        audit(user, spec.name, arguments, success=False, error_code="INVALID_SCHEMA", is_write=spec.is_write)
        takes = sorted((spec.input_schema or {}).get("properties") or {})
        err = MCPToolError(
            "INVALID_SCHEMA",
            f"{spec.name} does not take {', '.join(map(repr, unknown))}. It takes: {', '.join(takes)}.",
            {"reason": "unknown_argument", "unknown": unknown, "takes": takes},
        )
        raise _tool_error(err) from err
    missing = _missing_arguments(spec, arguments)
    if missing:
        audit(user, spec.name, arguments, success=False, error_code="INVALID_SCHEMA", is_write=spec.is_write)
        err = MCPToolError(
            "INVALID_SCHEMA",
            f"{spec.name} needs {', '.join(map(repr, missing))}.",
            {"reason": "missing_argument", "missing": missing},
        )
        raise _tool_error(err) from err
    answer_path = None
    if ANSWER_PATH in arguments:
        # The server's own argument, like ``wait``: the handler never sees it.
        arguments = dict(arguments)
        answer_path = str(arguments.pop(ANSWER_PATH) or "") or None
    delegated = (getattr(access_token, "claims", None) or {}).get("auth_method") == "delegated"
    if delegated:
        # Before anything is read for it: a run page's grant reaches only its own run and
        # workflow (labsdata/page_holds.py), as labs recorded them when it drew the page --
        # never what the arguments say.
        from connect_labs.labsdata import page_holds

        outside = page_holds.run_denial(spec.name, arguments, user=user)
        if outside is not None:
            audit(user, spec.name, arguments, success=False, error_code="PERMISSION_DENIED", is_write=spec.is_write)
            err = MCPToolError("PERMISSION_DENIED", outside.message, outside.as_dict())
            raise _tool_error(err) from err
        # A tool only the person's View may call: on canopy's signed word, never on trust.
        not_view = view_denial(spec)
        if not_view is not None:
            audit(user, spec.name, arguments, success=False, error_code="PERMISSION_DENIED", is_write=spec.is_write)
            err = MCPToolError("PERMISSION_DENIED", not_view, {"reason": "not_the_persons_view"})
            raise _tool_error(err) from err
    denied = policy_denial(spec.name, arguments, user, restricted, delegated=delegated)
    if denied:
        audit(user, spec.name, arguments, success=False, error_code="PERMISSION_DENIED", is_write=spec.is_write)
        raise ToolError(denied)

    precheck = getattr(spec, "precheck", None)
    if precheck is not None:
        # The tool's own refusal, in the request: before a write is counted or a job queued.
        try:
            precheck(user, {k: v for k, v in arguments.items() if k != "wait"})
        except MCPToolError as e:
            audit(user, spec.name, arguments, success=False, error_code=e.code, is_write=spec.is_write)
            raise _tool_error(e) from e

    if spec.is_write:
        try:
            enforce_write_limit(user)
        except MCPToolError as e:
            audit(user, spec.name, arguments, success=False, error_code=e.code, is_write=True)
            raise _tool_error(e) from e

    if spec.long_running:
        # Every gate above has passed; the work itself runs as a durable job (jobs.py),
        # which re-applies policy_denial when it starts.
        from . import jobs

        arguments = dict(arguments)
        wait = arguments.pop("wait", True)
        delegation = _delegation_audit(actor_header)
        try:
            result = jobs.submit(
                spec,
                user,
                arguments,
                restricted=restricted,
                client_id=delegation.get("client_id", ""),
                actor=delegation.get("actor", ""),
                wait=wait not in (False, "false", "False", 0),
                progress=progress,
            )
        except MCPToolError as e:
            audit(user, spec.name, arguments, success=False, error_code=e.code, is_write=spec.is_write)
            raise _tool_error(e) from e
        audit(user, spec.name, arguments, success=True, is_write=spec.is_write)
        return ToolResult(
            content=[{"type": "text", "text": json.dumps(result, default=str)}], structured_content=result
        )

    # `progress` is passed OUT OF BAND — it is not a caller-supplied argument, so
    # it stays out of `arguments` and therefore out of both the advertised input
    # schema and the audit log's captured arguments.
    handler_kwargs = dict(arguments)
    if spec.wants_progress:
        handler_kwargs["progress"] = progress

    from . import outline

    try:
        # A path is looked up in the whole answer, so the tool must not shorten that one.
        with outline.at_most(None if spec.is_write or answer_path else answer_limit):
            result = spec.handler(user=user, **handler_kwargs)
    except MCPToolError as e:
        audit(user, spec.name, arguments, success=False, error_code=e.code, is_write=spec.is_write)
        raise _tool_error(e) from e
    except Exception as e:  # noqa: BLE001
        if isinstance(e, getattr(spec, "refusals", ())) and not isinstance(e, NOT_REFUSALS):
            # The tool's own answer to what it was asked, not a fault in it.
            audit(user, spec.name, arguments, success=False, error_code="INVALID_ARGUMENT", is_write=spec.is_write)
            raise _tool_error(MCPToolError("INVALID_ARGUMENT", getattr(e, "message", "") or str(e))) from e
        if isinstance(e, LabsAPIError) and e.status_code == 404:
            # Connect's answer, not a fault: it does not have this, or this person may not see it.
            audit(user, spec.name, arguments, success=False, error_code="NOT_FOUND", is_write=spec.is_write)
            err = MCPToolError(
                "NOT_FOUND",
                f"Connect has nothing here that you can see: it does not exist, or your account has no access. ({e})",
                {"reason": "not_found_or_no_access"},
            )
            raise _tool_error(err) from e
        audit(user, spec.name, arguments, success=False, error_code="UPSTREAM_ERROR", is_write=spec.is_write)
        # Surface the full traceback inline — same diagnostic choice the old
        # transport made; faster to debug than digging through CloudWatch. The
        # request id is the audit context's, so this log line, the audit rows
        # this call wrote, and the Sentry event all carry the same correlation
        # id (Sentry surfaces it as the `labs.request_id` tag).
        ctx = get_audit_context()
        request_id = ctx.request_id if ctx is not None else ""
        logger.exception("MCP tool error [tool=%s request_id=%s]", spec.name, request_id)
        detail = f"{type(e).__name__}: {e}"
        if isinstance(e, LabsAPIError):
            if e.status_code is not None:
                detail += f" (upstream_status={e.status_code})"
            if e.body is not None:
                detail += f" upstream_body={e.body}"
        raise ToolError(f"{detail}\n{traceback.format_exc()}") from e

    version_before = None
    version_after = None
    links: list[dict] = []
    if isinstance(result, dict):
        version_before = result.get("_version_before")
        version_after = result.get("_version_after")
        # Kept results (mcp/kept_results.py): the resource_link(s) naming what this
        # call kept, put in the content beside the text rather than in the result.
        links = list(result.get("_links") or [])
        # Strip private keys before returning to the caller.
        result = {k: v for k, v in result.items() if not k.startswith("_")}

    audit(
        user,
        spec.name,
        arguments,
        success=True,
        is_write=spec.is_write,
        version_before=version_before,
        version_after=version_after,
    )

    structured = result if isinstance(result, dict) else {"value": result}
    render = spec.text
    if not spec.is_write:
        try:
            sent = _answer(spec, structured, answer_path, answer_limit)
        except MCPToolError as e:
            raise _tool_error(e) from e
        if sent is not structured:
            result = structured = sent
            render = None  # the tool's own text is written from its whole answer
    # Mirror the old transport's content block (a JSON text blob) so existing
    # clients that read content[0].text keep working -- unless the tool renders its
    # own text, because its result carries something bulky meant for a View.
    text = render(structured) if render is not None else json.dumps(result)
    if links:
        # The facts as text and each kept result as an MCP resource_link (2025-06-18),
        # typed: FastMCP serialises a list of plain dicts into ONE text block.
        from mcp.types import ResourceLink, TextContent

        return ToolResult(
            content=[TextContent(type="text", text=text), *(ResourceLink.model_validate(link) for link in links)],
            structured_content=structured,
        )
    return ToolResult(
        content=[{"type": "text", "text": text}],
        structured_content=structured,
    )


class RegistryTool(Tool):
    """A FastMCP Tool backed by a legacy ``tool_registry`` entry.

    ``parameters`` is the registry tool's ``input_schema`` verbatim, so the
    advertised schema is byte-identical to the old ``tools/list`` output.
    ``run`` defers to ``_run_registry_tool`` in a threadpool (the legacy
    handlers are synchronous and do blocking ORM / HTTP work).
    """

    spec: RegistryToolSpec

    model_config = {"arbitrary_types_allowed": True}

    async def run(self, arguments: dict[str, Any]) -> ToolResult:
        # Build the progress bridge HERE, on the event loop that owns the MCP
        # session — the handler itself runs in a worker thread and can neither
        # await nor reach this loop on its own (connect-labs#1220). Tools that
        # did not opt in get the no-op, so nothing else changes shape.
        progress = NULL_PROGRESS
        if self.spec.wants_progress:
            try:
                progress = make_thread_safe_reporter(get_context(), asyncio.get_running_loop())
            except Exception:  # noqa: BLE001 — no context (tests, direct calls) is not an error
                logger.debug("no MCP context for progress reporting on %s", self.spec.name, exc_info=True)
        # Read on the event loop, where FastMCP's request context lives.
        headers = get_http_headers()
        actor_header = (headers.get("canopy-actor") or "")[:100]
        answer_limit = AGENT_ANSWER_CHARS if _reads_as_agent(headers) else None
        return await sync_to_async(_closing_connections(_run_registry_tool), thread_sensitive=True)(
            self.spec, arguments, progress, actor_header, answer_limit
        )


def _build_registry_tools() -> list[RegistryTool]:
    # Importing the tools package runs every @register decorator, populating
    # _REGISTRY. (Also done in apps.MCPConfig.ready(), but be defensive in
    # case the server is built before app-ready in some contexts.)
    from . import tools  # noqa: F401

    built: list[RegistryTool] = []
    for spec in _REGISTRY.values():
        built.append(
            RegistryTool(
                name=spec.name,
                description=spec.description,
                parameters=spec.input_schema,
                meta=spec.meta,
                # MCP's standard read-only hint, from the registry's own write flag: a host
                # (canopy) records a person's call from a View only when it changes something.
                annotations=ToolAnnotations(readOnlyHint=not spec.is_write),
                spec=spec,
            )
        )
    return built


# ---------------------------------------------------------------------------
# MCP Apps (SEP-1865) -- the extension, and the Views this server serves.
# ---------------------------------------------------------------------------


class UIExtensionMiddleware(Middleware):
    """Declare ``io.modelcontextprotocol/ui`` in this server's capabilities.

    FastMCP advertises the extension, but on a handshake-era (``initialize``)
    connection the SDK sieves the result through that protocol version's schema,
    which has no ``capabilities.extensions`` -- so a 2025-era client never sees it.
    Restored here, after the sieve, with the content type this server serves.
    ``server/discover`` (2026-era) already carries it; the settings are made the
    same there.

    Nothing here reads the CLIENT's capability: the server is stateless
    (``build_http_app``), so a later call cannot know what its connection
    negotiated. A tool's behaviour therefore never depends on it -- a client
    without the extension just gets the tool's text.
    """

    @staticmethod
    def _declare(capabilities):
        from .ui import UI_EXTENSION_ID, UI_EXTENSION_SETTINGS

        extensions = dict(getattr(capabilities, "extensions", None) or {})
        extensions[UI_EXTENSION_ID] = dict(UI_EXTENSION_SETTINGS)
        return capabilities.model_copy(update={"extensions": extensions})

    async def on_initialize(self, context, call_next):
        result = await call_next(context)
        if result is None or getattr(result, "capabilities", None) is None:
            return result
        return result.model_copy(update={"capabilities": self._declare(result.capabilities)})

    async def on_discover(self, context, call_next):
        result = await call_next(context)
        if isinstance(result, dict) or getattr(result, "capabilities", None) is None:
            return result
        return result.model_copy(update={"capabilities": self._declare(result.capabilities)})


def _register_ui_resources(server: FastMCP) -> None:
    """Every View in ``ui.RESOURCES`` as a ``ui://`` resource (``text/html;profile=mcp-app``).

    Static documents with no data in them: what a View shows, it reads by calling a
    tool as the viewer. Listed in ``resources/list`` as well as readable, so a host can
    review them (SEP-1865 "Predeclared Resource Review")."""
    from .ui import MCP_APP_MIME_TYPE, RESOURCES

    def reader(resource):
        def read() -> str:
            return resource.html()

        return read

    for resource in RESOURCES:
        server.resource(
            resource.uri,
            name=resource.name,
            description=resource.description,
            mime_type=MCP_APP_MIME_TYPE,
            meta={"ui": dict(resource.meta)},
        )(reader(resource))


class ToolScopeMiddleware(Middleware):
    """A limited token sees and calls only the tools its scopes map to.

    Limited means a delegated token or a no-uservisit-data PAT. A full PAT and an
    OAuth sign-in get the whole catalogue: ``allowed_tools`` answers ``None``.
    """

    async def on_list_tools(self, context, call_next):
        tools = await call_next(context)
        permitted = allowed_tools(get_access_token())
        if permitted is None:
            return tools
        return [tool for tool in tools if tool.name in permitted]

    async def on_call_tool(self, context, call_next):
        permitted = allowed_tools(get_access_token())
        if permitted is not None and context.message.name not in permitted:
            raise ToolError(f"This token's scope does not include {context.message.name}.")
        return await call_next(context)


def _build_server() -> FastMCP:
    server = FastMCP(
        "connect_labs",
        instructions=SERVER_INSTRUCTIONS,
        auth=CommCarePATVerifier(),
        middleware=[ToolScopeMiddleware(), UIExtensionMiddleware()],
    )
    for tool in _build_registry_tools():
        server.add_tool(tool)
    _register_ui_resources(server)
    # Kept results: resources/read on labs-result://{id}{?page,page_size,sort,dir} (mcp/kept_results.py).
    from . import kept_results

    kept_results.mount(server)
    return server


mcp = _build_server()


def build_http_app():
    """Build the Streamable-HTTP ASGI app for mounting at /mcp/.

    ``path="/"`` because ``config/asgi.py`` mounts this app under the ``/mcp``
    prefix; the MCP endpoint then lives at exactly ``/mcp/`` — the same public
    URL the hand-rolled view served (see ``snippets.DEFAULT_SERVER_URL``).

    ``stateless_http=True`` is REQUIRED for this deployment. ``docker/start``
    runs gunicorn with ``-w ${WEB_CONCURRENCY:-3}`` UvicornWorkers (and ECS may
    run >1 task), so there is no single process to hold FastMCP's default
    in-memory session store. In the default stateful mode, ``initialize`` mints
    a session on whichever worker answers it, but the follow-up ``tools/list`` /
    ``tools/call`` round-robins to a *different* worker that has never seen that
    session id and replies ``-32600 "Session not found"``. The client's
    connection check (``initialize`` only) still passes, so the server looks
    "connected" while tools intermittently fail to load. Stateless mode makes
    every request self-contained, so it is correct under horizontal scaling.
    """
    return mcp.http_app(path="/", transport="streamable-http", stateless_http=True)
