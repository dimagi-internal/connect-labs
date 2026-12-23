"""labs tells canopy which errors it has (``canopy_sdk.errors``), signed as its other reports are.

A summary every few minutes, from web requests, Celery tasks and MCP calls alike, of everything
logged at ERROR or above and every unhandled exception. Per kind of error it holds the exception's
class, where in the code it happened (file, function, line), how often and when, the release, the
audit trail's request id, the product area, and whether the web tier or the Celery worker sent it
(so canopy notices a dead worker behind a healthy site). NEVER the message, a path, local variables, the
request, a user, or anything from a programme, a partner or a visit: the SDK builds each field from
the code itself, and both it and canopy refuse any other (``canopy_sdk.errors.check_report``).
Anything added here widens what leaves labs, so it needs that decision first.

Sentry keeps the individual errors. canopy keeps one record per problem and gives a new one to the
agent responsible for labs.

On where ``CANOPY_REPORT_ERRORS`` says so (``labs_aws``). Counting is in memory and sending is on a
thread of its own, so a canopy that is away, or does not take error reports yet, costs labs nothing.
"""

from __future__ import annotations

import logging
import threading

from canopy_sdk.django import errors
from canopy_sdk.products import ProductClient
from django.conf import settings
from django.db import connections

from connect_labs.audit_trail.context import get_audit_context


def request_id() -> str:
    """The audit trail's id for what is running: how an error here is found there and in Sentry."""
    ctx = get_audit_context()
    return ctx.request_id if ctx else ""


def area() -> str:
    """The product area being used, from the path or MCP tool; "" in a task, which has neither."""
    from .area_usage import load_manifest

    path = getattr(get_audit_context(), "path", "") or ""
    manifest = load_manifest()
    if path.startswith("mcp:"):
        return manifest.area_for_tool(path.removeprefix("mcp:")) or ""
    return (manifest.area_for_path(path) or "") if path.startswith("/") else ""


def client() -> ProductClient | None:
    """``canopy_report.client``, holding no database connection between sends: labs' site settings
    are read from the database, and the thread that sends never sees the end of a request."""
    from . import canopy_report

    try:
        return canopy_report.client()
    finally:
        if threading.current_thread() is not threading.main_thread():
            connections.close_all()


def install() -> bool:
    if not settings.CANOPY_REPORT_ERRORS:
        return False
    # FastMCP logs an ERROR for each refusal labs' tools raise on purpose. A real failure in a tool is
    # logged by ``mcp.server`` under its own exception (``utils/sentry.py`` draws the same line).
    # OpportunityNotServedError is labs saying a synthetic opportunity is turned off, whoever logs it.
    # ClientDisconnect is an MCP client that hung up before its request was read: the MCP library catches
    # it and logs an ERROR itself, so ``_ClientGone`` (``config/asgi.py``) never sees that one.
    from fastmcp.exceptions import ToolError
    from starlette.requests import ClientDisconnect

    from connect_labs.labs.integrations.connect.export_client import OpportunityNotServedError

    errors.install(
        "connect-labs",
        client=client,
        release=getattr(settings, "APP_RELEASE", None) or "",
        request_id=request_id,
        area=area,
        ignore=(ToolError, OpportunityNotServedError, ClientDisconnect),
    )
    # Sentry's SDK logs its own trouble here (a send to Sentry that was cut off) and, outside its debug
    # mode, filters the line out. canopy's reporter counts a line before any filter runs, so stop it at
    # the logger. By logger, not by class: the same network error from labs' own calls still counts.
    logging.getLogger("sentry_sdk.errors").disabled = True
    return True
