"""CommCare HQ OAuth as a way into labs for people with no Connect login.

Same HQ OAuth application as Campaign and the labs CommCare connection (``access_apis`` scope,
PKCE). The redirect URI this flow uses, ``/commcare/login/callback/``, has to be registered on that
application in CommCare HQ: until it is, HQ refuses the authorization request.
"""

from __future__ import annotations

import secrets
from datetime import timedelta

from django.contrib.auth import login, logout
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect
from django.shortcuts import render as django_render
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from connect_labs.hqdata import hq_oauth
from connect_labs.hqdata.identity import (
    IdentityError,
    fetch_identity,
    hq_host,
    sync_identity,
    user_for_identity,
)
from connect_labs.hqdata.web import permission_views
from connect_labs.labs.models import UserCCHQToken

_STATE, _VERIFIER, _NEXT = "hq_login_state", "hq_login_verifier", "hq_login_next"


def render(request, template, context=None, **kwargs):
    return django_render(request, template, {"present_mode": True, **(context or {})}, **kwargs)


def _safe_next(value: str | None) -> str:
    """Only paths under /commcare/ (a link from the old /hq/ address is moved over); anything else goes home."""
    value = (value or "").replace("\\", "/")
    if value.startswith("/hq/"):
        value = "/commcare/" + value[len("/hq/") :]
    if ".." in value.split("?")[0].split("/"):
        # a browser resolves /commcare/../x to /x, so it is not under /commcare/ whatever it starts with
        return "/commcare/"
    if value.startswith("/commcare/") and url_has_allowed_host_and_scheme(value, allowed_hosts=None):
        return value
    return "/commcare/"


def _denied(request: HttpRequest, reason: str, status: int) -> HttpResponse:
    return render(request, "hqdata/not_authorized.html", {"reason": reason}, status=status)


def login_page(request: HttpRequest) -> HttpResponse:
    nxt = _safe_next(request.GET.get("next"))
    if request.user.is_authenticated and request.session.get("hq_auth"):
        return redirect(nxt)
    return render(request, "hqdata/login.html", {"next": nxt})


def login_initiate(request: HttpRequest) -> HttpResponse:
    try:
        asked = hq_oauth.ask(request, "access_apis")
    except hq_oauth.OAuthProblem as exc:
        return _denied(request, str(exc), exc.status)
    request.session[_STATE], request.session[_VERIFIER] = asked.state, asked.verifier
    request.session[_NEXT] = _safe_next(request.GET.get("next"))
    return redirect(asked.url)


def login_callback(request: HttpRequest) -> HttpResponse:
    if permission_views.is_answer(request):  # the return address is one, for both trips
        return permission_views.permission_callback(request)
    if request.GET.get("error"):
        return _denied(request, request.GET.get("error_description") or request.GET["error"], 403)

    code, state = request.GET.get("code"), request.GET.get("state")
    saved_state, verifier = request.session.get(_STATE), request.session.get(_VERIFIER)
    if not code or not state or not saved_state or not secrets.compare_digest(state, saved_state) or not verifier:
        return _denied(request, "Invalid or expired sign-in attempt. Please try again.", 400)

    try:
        token = hq_oauth.exchange(request, code, verifier)
    except hq_oauth.OAuthProblem as exc:
        return _denied(request, str(exc), exc.status)
    try:
        identity = fetch_identity(token["access_token"])
    except (IdentityError, KeyError):
        return _denied(request, "Could not read your CommCare identity.", 403)
    if not identity["username"]:
        return _denied(request, "CommCare did not return a username.", 403)

    host = hq_host()
    user = user_for_identity(identity, host=host)
    if not user.is_active:
        return _denied(request, "This account is disabled.", 403)

    # The headless chain scheduled syncs use (cchq_tokens): the same row the labs CommCare
    # connection writes, so a person has one chain however they came in.
    UserCCHQToken.objects.update_or_create(
        user=user,
        defaults={
            "access_token": token["access_token"],
            "refresh_token": token.get("refresh_token", ""),
            "expires_at": timezone.now() + timedelta(seconds=token.get("expires_in", 3600)),
        },
    )
    nxt = request.session.get(_NEXT) or "/commcare/"
    for key in (_STATE, _VERIFIER, _NEXT):
        request.session.pop(key, None)
    login(request, user, backend="django.contrib.auth.backends.ModelBackend")
    request.session["hq_auth"] = {"host": host, "at": timezone.now().timestamp()}
    sync_identity(user, token["access_token"], host=host, identity=identity)
    return redirect(_safe_next(nxt))


@require_POST
def logout_view(request: HttpRequest) -> HttpResponse:
    """POST only, so another site cannot sign someone out with a GET."""
    request.session.pop("hq_auth", None)
    logout(request)
    return redirect("hq:login")
