"""``GET /api/analytics/area-usage``: the ``ops_area_usage`` document over plain HTTP.

For a caller that is not an MCP client (canopy's weekly pull). Same gate as every ops read:
Labs Admin (``access.require_ops``: Dimagi users), on the same per-user ops budget. The caller
is either signed in to labs (a browser session) or sends ``Authorization: Bearer <labs
Personal Access Token>`` -- a full-access token, as the export API takes
(``mcp/auth.authenticate_request``).
"""

from __future__ import annotations

from django.http import JsonResponse
from django.views.decorators.http import require_GET

from connect_labs.mcp.tool_registry import MCPToolError

from . import area_usage
from .access import record_ops_read, require_ops

_STATUS = {"PERMISSION_DENIED": 403, "RATE_LIMITED": 429, "UPSTREAM_ERROR": 503}


def _error(code: str, message: str, status: int) -> JsonResponse:
    return JsonResponse({"error": {"code": code, "message": message}}, status=status)


@require_GET
def area_usage_view(request):
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        if "authorization" not in request.headers:
            return _error("PERMISSION_DENIED", "Sign in to labs, or send a labs Personal Access Token.", 401)
        from connect_labs.mcp.auth import authenticate_request

        user, refused = authenticate_request(request)
        if refused is not None:
            return refused
    try:
        week = area_usage.parse_week(request.GET.get("week"))
    except ValueError as e:
        return _error("INVALID_ARGUMENT", str(e), 400)
    try:
        require_ops(user)
        result = area_usage.weekly_usage(week)
    except MCPToolError as e:
        return _error(e.code, e.message, _STATUS.get(e.code, 400))
    record_ops_read("area_usage", asked={"week": week.isoformat()})
    return JsonResponse(result)
