"""CommCare HQ's OAuth for a person in a browser: the address that asks them, and the trade of its answer for a
token. Labs has one application on HQ, with one registered return address, for sign-in and for a screen's permission.
"""

from __future__ import annotations

import hashlib
import logging
import secrets
from base64 import urlsafe_b64encode
from dataclasses import dataclass
from urllib.parse import urlencode

import httpx
from django.conf import settings
from django.http import HttpRequest
from django.urls import reverse
from django.views.decorators.debug import sensitive_variables

from connect_labs.hqdata.identity import hq_base_url

logger = logging.getLogger(__name__)


class OAuthProblem(Exception):
    """Why the person can't carry on, in words for them, and the status to answer with."""

    def __init__(self, message: str, status: int):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class Asked:
    """One trip to HQ: where to send the browser, and what to keep in its session until it comes back."""

    url: str
    state: str
    verifier: str


def _callback_uri(request: HttpRequest) -> str:
    """The redirect URI sent to HQ, which must match one registered on its OAuth app exactly."""
    return request.build_absolute_uri(reverse("hq:login_callback"))


def ask(request: HttpRequest, scope: str) -> Asked:
    client_id = getattr(settings, "COMMCARE_OAUTH_CLIENT_ID", None)
    if not client_id:
        raise OAuthProblem("CommCare sign-in is not configured on this server.", 500)
    verifier = secrets.token_urlsafe(64)
    challenge = urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).decode("ascii").rstrip("=")
    state = secrets.token_urlsafe(32)
    params = {
        "client_id": client_id,
        "redirect_uri": _callback_uri(request),
        "scope": scope,
        "response_type": "code",
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    return Asked(f"{hq_base_url()}/oauth/authorize/?{urlencode(params)}", state, verifier)


@sensitive_variables("code", "verifier")
def exchange(request: HttpRequest, code: str, verifier: str) -> dict:
    """HQ's token answer for the code it sent the browser back with."""
    try:
        with httpx.Client() as client:
            resp = client.post(
                f"{hq_base_url()}/oauth/token/",
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": _callback_uri(request),
                    "client_id": settings.COMMCARE_OAUTH_CLIENT_ID,
                    "client_secret": settings.COMMCARE_OAUTH_CLIENT_SECRET,
                    "code_verifier": verifier,
                },
                timeout=30.0,
            )
    except httpx.RequestError as exc:
        logger.warning("hq oauth token exchange network error: %s", type(exc).__name__)
        raise OAuthProblem("Could not reach CommCare.", 502) from None
    if resp.status_code != 200:
        logger.warning("hq oauth token exchange failed: %s", resp.status_code)
        raise OAuthProblem("CommCare rejected the sign-in.", 403)
    try:
        return resp.json()
    except ValueError:
        raise OAuthProblem("CommCare's answer couldn't be read.", 502) from None
