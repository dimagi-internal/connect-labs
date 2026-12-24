"""The /commcare/ door.

``/commcare/`` is a satellite prefix: the labs boundary leaves it alone, so everything here decides
for itself. A person gets in with a CommCare token that works, which is either the CommCare
login they used to arrive, or the CommCare connection a Connect person made earlier. Their
domains are proven to labs as they pass (``sync_identity``).
"""

from __future__ import annotations

from functools import partial, wraps
from urllib.parse import quote

from django.contrib.auth import logout
from django.http import Http404
from django.shortcuts import redirect, render

from connect_labs.commcare_screens.operations import refused
from connect_labs.hqdata.identity import sync_identity
from connect_labs.labs.integrations.commcare.cchq_tokens import cchq_token_or_none


class ProjectNotYours(Http404):
    """The project is not one this person may use. Says the same whether or not it exists."""


class ConnectFirst(Exception):
    """The person has no CommCare connection, and what they asked for needs one."""


def _connect_first(request):
    # Say so and let them choose: being sent straight to CommCare looks like a fault, most of all to
    # someone who has just disconnected.
    back_to = request.get_full_path() if request.method in ("GET", "HEAD") else "/commcare/"
    return render(request, "hqdata/connect_first.html", {"present_mode": False, "next": back_to}, status=403)


def _signed_out(request, json):
    if json:
        return refused("SIGNED_OUT", "You're signed out. Reload the page to sign in again.", 401)
    return redirect(f"/commcare/login/?next={quote(request.get_full_path(), safe='/')}")


def hq_login_required(view=None, *, connected=True, json=False):
    """``connected=False`` also lets in a Connect person with no CommCare connection: ``request.hq_token`` is
    then None, and the view raises ``ConnectFirst`` for whatever does need one. ``json=True`` is for a view a page's
    code calls: the same door, with each refusal as JSON instead of a page."""
    if view is None:
        return partial(hq_login_required, connected=connected, json=json)

    @wraps(view)
    def wrapper(request, *args, **kwargs):
        user = request.user
        if not user.is_authenticated:
            return _signed_out(request, json)
        token = cchq_token_or_none(user)
        if token is None:
            if request.session.get("hq_auth"):
                # Signed in with CommCare, and the token is gone and cannot be refreshed.
                logout(request)
                return _signed_out(request, json)
            if connected:
                if json:
                    return refused("SIGNED_OUT", "Labs needs your CommCare sign-in. Reload the page to connect.", 401)
                return _connect_first(request)
        request.hq_token = token
        if token is not None:
            sync_identity(user, token)
        try:
            return view(request, *args, **kwargs)
        except ConnectFirst:
            return _connect_first(request)
        except ProjectNotYours:
            if json:
                return refused("NOT_FOUND", "This isn't a project you can use.", 404)
            # A bare "page not found" tells someone who simply has not joined a project nothing about what to do.
            # This says the same thing whether the project exists or not, so it reveals nothing about it.
            from connect_labs.hqdata.access import is_commcare_only

            return render(
                request, "hqdata/not_yours.html", {"present_mode": is_commcare_only(request.user)}, status=404
            )

    return wrapper
