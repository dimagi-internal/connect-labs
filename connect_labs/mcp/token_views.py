"""User-facing MCP Personal Access Token management.

Mounted at /labs/mcp/tokens/ via labs/urls.py. Each user can create, list,
revoke, and rotate their own tokens — no staff role required, since the
universally-permitted action is "manage your own credentials."

The raw token is rendered exactly once, in the response that creates it.
It is never persisted in session or shown on a refresh — same contract as
the mcp_create_token management command.
"""

from __future__ import annotations

from datetime import timedelta

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST
from oauth2_provider.models import get_access_token_model, get_application_model, get_refresh_token_model

from . import full_access, token_scopes
from .models import MCPAccessToken
from .snippets import build_claude_mcp_add, build_mcp_json_snippet

#: What the form's lifetime starts at. Short on purpose; the form says the day it means.
FORM_TTL_DAYS = 1


def _connected_mcp_clients(user):
    """Apps this user has signed in to from an MCP client, newest sign-in first.

    Built from unrevoked REFRESH tokens as well as live access tokens. An access
    token lasts two weeks while a refresh token has no expiry of its own, so a
    client whose access token has lapsed can still refresh straight back in.
    Listing live access tokens alone would drop exactly that client off this page
    while it kept its access — leaving the user no way to disconnect it.
    """
    access_tokens = (
        get_access_token_model()
        .objects.filter(user=user, application__mcp_client__isnull=False, expires__gt=timezone.now())
        .select_related("application")
    )
    refresh_tokens = (
        get_refresh_token_model()
        .objects.filter(user=user, application__mcp_client__isnull=False, revoked__isnull=True)
        .select_related("application")
    )
    connected: dict[int, dict] = {}
    for token in list(access_tokens) + list(refresh_tokens):
        connected.setdefault(
            token.application_id,
            {"application": token.application, "signed_in_at": token.created},
        )
    return sorted(connected.values(), key=lambda row: row["signed_in_at"], reverse=True)


def _render_index(
    request,
    *,
    raw_token: str | None = None,
    raw_token_name: str | None = None,
    raw_token_scope: str | None = None,
    full_access_notice: dict | None = None,
    agent_request: dict | None = None,
    status: int = 200,
):
    tokens = MCPAccessToken.objects.filter(user=request.user, is_active=True).order_by("-created_at")
    now = timezone.now()
    made = MCPAccessToken.verify(raw_token) if raw_token else None
    context = {
        "tokens": tokens,
        "connected_clients": _connected_mcp_clients(request.user),
        "now": now,
        # The form's lifetime until somebody changes it, and the day that is.
        "form_ttl_days": FORM_TTL_DAYS,
        "form_stops_on": now + timedelta(days=FORM_TTL_DAYS),
        "raw_token_expires_at": made.expires_at if made else None,
        "raw_token": raw_token,
        "raw_token_name": raw_token_name,
        # A coaching-pictures token does not work with MCP, so it gets no MCP config.
        "mcp_json_snippet": (
            build_mcp_json_snippet(raw_token)
            if raw_token and raw_token_scope not in token_scopes.NOT_MCP_SCOPES
            else None
        ),
        "claude_add_command": (
            build_claude_mcp_add(raw_token)
            if raw_token and raw_token_scope not in token_scopes.NOT_MCP_SCOPES
            else None
        ),
        "access_levels": [
            {"value": value, "label": label, "text": token_scopes.ACCESS_TEXT[value]}
            for value, label in token_scopes.SCOPE_CHOICES
        ],
        "full_scope": token_scopes.FULL,
        "no_uservisit_data_scope": token_scopes.NO_USERVISIT_DATA,
        "coach_images_scope": token_scopes.COACH_IMAGES,
        "may_self_mint": full_access.may_self_mint(request.user),
        # A full-access mint waiting on (or refused) the person's passkey (full_access._show).
        "full_access_notice": full_access_notice,
        # An agent's request for a temporary token, answered here (agent_request_views.card).
        "ar": agent_request,
    }
    return render(request, "mcp/tokens.html", context, status=status)


@login_required
@require_http_methods(["GET"])
def tokens_index(request):
    return _render_index(request)


def _parse_ttl(value: str | None) -> int:
    """Convert form-string ttl_days to an int. Blank/invalid → 90.

    0 (historically "no expiry") and anything above the model's MAX_TTL_DAYS
    clamp to MAX_TTL_DAYS — self-service tokens must always age out.
    """
    if value is None or value == "":
        return 90
    try:
        ttl = int(value)
    except (TypeError, ValueError):
        return 90
    if ttl <= 0 or ttl > MCPAccessToken.MAX_TTL_DAYS:
        return MCPAccessToken.MAX_TTL_DAYS
    return ttl


@login_required
@require_POST
def tokens_create(request):
    name = (request.POST.get("name") or "").strip()
    if not name:
        messages.error(request, "Token name is required.")
        return redirect(reverse("labs:mcp_tokens_index"))
    if len(name) > 100:
        name = name[:100]

    scope = request.POST.get("scope") or token_scopes.FULL
    if scope not in dict(token_scopes.SCOPE_CHOICES):
        messages.error(request, "Unknown token access level.")
        return redirect(reverse("labs:mcp_tokens_index"))

    ttl_days = _parse_ttl(request.POST.get("ttl_days"))
    allowed = None
    if scope == token_scopes.FULL:
        # Full access needs the person's passkey through canopy, unless this account
        # may self-mint (full_access.py).
        allowed = full_access.self_minted(request.user)
        if allowed is None:
            return full_access.begin(
                request, full_access.PendingFullAccess.TOKEN_CREATE, {"name": name, "ttl_days": ttl_days}
            )
    _, raw = MCPAccessToken.create_token(request.user, name=name, ttl_days=ttl_days, scope=scope, full_access=allowed)
    return _render_index(request, raw_token=raw, raw_token_name=name, raw_token_scope=scope)


@login_required
@require_POST
def tokens_revoke(request, pk: int):
    token = get_object_or_404(MCPAccessToken, pk=pk, user=request.user)
    if token.is_active:
        token.is_active = False
        token.save(update_fields=["is_active"])
        messages.success(request, f"Revoked token “{token.name}”.")
    return redirect(reverse("labs:mcp_tokens_index"))


@login_required
@require_POST
def clients_disconnect(request, pk: int):
    """Cut a signed-in MCP client off for good.

    Deleting its access token is not enough, which is why this exists rather
    than a link to the toolkit's own "authorized tokens" page: that page deletes
    the AccessToken only, the RefreshToken survives it
    (``RefreshToken.access_token`` is SET_NULL) and carries no expiry of its own,
    so the client mints a fresh access token on its next call and "revoked"
    lasts until it next refreshes. Revoke the refresh tokens, then clear
    whatever access tokens are left.
    """
    application = get_object_or_404(get_application_model(), pk=pk, mcp_client__isnull=False)
    refresh_tokens = list(get_refresh_token_model().objects.filter(user=request.user, application=application))
    with transaction.atomic():
        for refresh_token in refresh_tokens:
            refresh_token.revoke()
        deleted, _ = get_access_token_model().objects.filter(user=request.user, application=application).delete()
    if refresh_tokens or deleted:
        messages.success(request, f"Disconnected “{application.name}”. It will have to sign in again.")
    return redirect(reverse("labs:mcp_tokens_index"))


@login_required
@require_POST
def tokens_rotate(request, pk: int):
    """Revoke + recreate-with-same-name in one step.

    Common when migrating between machines. Original TTL is not preserved —
    the new token defaults to 90 days, matching the management command. The
    scope IS preserved: rotating a no-uservisit-data token must never widen it.
    """
    old = get_object_or_404(MCPAccessToken, pk=pk, user=request.user)
    name = old.name
    allowed = None
    if old.scope == token_scopes.FULL:
        # A full token rotates into another full token, so it asks like a new one; the
        # old token stays live until the new one is approved.
        allowed = full_access.self_minted(request.user)
        if allowed is None:
            return full_access.begin(
                request, full_access.PendingFullAccess.TOKEN_ROTATE, {"name": name, "rotate_of": old.pk}
            )
    with transaction.atomic():
        if old.is_active:
            old.is_active = False
            old.save(update_fields=["is_active"])
        _, raw = MCPAccessToken.create_token(
            request.user, name=name, ttl_days=90, scope=old.scope, full_access=allowed
        )
    return _render_index(request, raw_token=raw, raw_token_name=name, raw_token_scope=old.scope)


@login_required
@require_http_methods(["GET"])
def full_access_approved(request):
    """Where canopy sends the browser after the person approved or declined a full-access
    credential with their passkey (``full_access.approved``)."""
    return full_access.approved(request)


@login_required
@require_POST
def full_access_collect(request, ref: str):
    """Finish a full-access credential an agent's owner approved in canopy (``full_access.collect``)."""
    return full_access.collect(request, ref)
