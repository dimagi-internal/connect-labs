"""Custom screens for a **person signed in with CommCare HQ**, on a project they may use: who they are, and which
app they may use. Everything else a screen does is `connect_labs/commcare_screens/`.

* The person is the labs user behind the request, a verified member of the project (`access.may_use_project`).
* The app is the one the saved page names (``commcare_app_id``), in that project, at its released build.
* HQ knows them by a sign-in of its own for screens, `HQScreenPermission`: labs' ordinary sign-in can't read a
  restore or save a form. They give it once a project (`web/permission_views.py`). The project's stored API key is
  never used here: a screen acts as the person.
"""

from __future__ import annotations

from datetime import timedelta

from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from connect_labs.commcare_screens import builds, operations, store
from connect_labs.commcare_screens.client import HQClient
from connect_labs.commcare_screens.errors import HQError
from connect_labs.hqdata.identity import hq_base_url, hq_host
from connect_labs.hqdata.models import HQIdentity, HQProject, HQScreenPermission
from connect_labs.labs.integrations.commcare import cchq_tokens
from connect_labs.workspace_core import screen as screen_blocks
from connect_labs.workspace_core.errors import InvalidInput

#: What a screen's sign-in asks HQ for, besides ``domain:<project>``, which holds it to one project. HQ's restore,
#: search, claim and receiver ask for ``sync``; ``mobile_access`` is the name HQ gives its successor, not yet asked
#: for anywhere; ``access_apis`` tells labs whose sign-in it is.
SCOPES = ("access_apis", "sync", "mobile_access")

NO_APP = "NO_APP"
OTHER_SERVER = "OTHER_SERVER"


class PermissionNeeded(Exception):
    """The person hasn't let labs' screens act as them in this project, or that has ended."""


def scope_for(project: HQProject) -> str:
    return " ".join((*SCOPES, f"domain:{project.domain}"))


def is_screen(render_code: str) -> bool:
    """Whether a page's code starts with a labs-screen block, right or wrong."""
    try:
        return screen_blocks.parse(render_code or "") is not None
    except screen_blocks.BlockError:
        return True


def on_this_server(project: HQProject) -> bool:
    return project.hq_host == hq_host()


def caller(user, project: HQProject, definition, render_code: str) -> operations.Caller:
    """The caller for one of the project's saved pages. ``user`` must already be known to be a member."""
    screen = operations.screen_in(render_code)
    app_id = (definition.data or {}).get("commcare_app_id")
    if not app_id:
        raise InvalidInput(
            "This page doesn't say which CommCare app it uses. Whoever made it can set its commcare_app_id.",
            error_code=NO_APP,
        )
    if not on_this_server(project):
        raise InvalidInput(
            f"This project is on {project.hq_host}, which labs can't use a screen with.", error_code=OTHER_SERVER
        )
    permission = _permission(user, project)
    _token(permission.pk)  # asked for before anything else, so a screen never gets half way
    client = HQClient(
        hq_base_url(),
        project.domain,
        app_id,
        builds.released(hq_base_url(), project.domain, app_id),
        lambda: _token(permission.pk),
        f"{store.PREFIX}:p:{permission.pk}",
    )
    return operations.Caller(client, screen)


def _permission(user, project: HQProject) -> HQScreenPermission:
    """The person's permission, if the CommCare account that gave it is still the one they use."""
    identity = HQIdentity.objects.filter(user=user, hq_host=hq_host()).first()
    found = HQScreenPermission.objects.filter(user=user, project=project).first()
    if found is None or identity is None or found.hq_username != identity.hq_username:
        raise PermissionNeeded
    return found


def _lock(permission_id: int):
    return cchq_tokens.cchq_refresh_lock(f"screen:{permission_id}")


def _held(permission_id: int) -> HQScreenPermission:
    found = HQScreenPermission.objects.filter(pk=permission_id).first()
    if found is None:
        raise PermissionNeeded
    return found


@sensitive_variables("held", "got")
def _token(permission_id: int) -> str:
    """A live access token for one permission. HQ changes the refresh token at each use, so one request renews at a
    time and the rest read what it stored."""
    held = _held(permission_id)
    if not held.is_expired:
        return held.access_token
    with _lock(permission_id) as acquired:
        held = _held(permission_id)
        if not held.is_expired:
            return held.access_token
        if not acquired:
            raise HQError("Labs is renewing your CommCare HQ sign-in. Try again in a moment.")
        try:
            if not held.refresh_token:
                raise cchq_tokens.CCHQReLoginRequired
            got = cchq_tokens.exchange_refresh_token(held.refresh_token, token_id=permission_id)
        except cchq_tokens.CCHQReLoginRequired:
            held.delete()
            raise PermissionNeeded from None
        except cchq_tokens.CCHQTokenError:
            raise HQError() from None
        kept = HQScreenPermission.objects.filter(pk=permission_id).update(
            access_token=got["access_token"],
            refresh_token=got.get("refresh_token") or held.refresh_token,
            expires_at=_expiry(got),
        )
        if not kept:  # withdrawn in the meantime
            revoke(got)
            raise PermissionNeeded
    return got["access_token"]


def _expiry(token: dict):
    return timezone.now() + timedelta(seconds=token.get("expires_in", 900))


@sensitive_variables("token")
def grant(user, project: HQProject, hq_username: str, token: dict) -> HQScreenPermission:
    """Keep the sign-in HQ just gave, in place of any earlier one."""
    for old in HQScreenPermission.objects.filter(user=user, project=project):
        withdraw(old)
    return HQScreenPermission.objects.create(
        user=user,
        project=project,
        hq_username=hq_username,
        access_token=token["access_token"],
        refresh_token=token.get("refresh_token") or "",
        expires_at=_expiry(token),
    )


def revoke(token: dict) -> bool:
    """End a sign-in at HQ. Ending the refresh token ends its access token too."""
    refresh, access = token.get("refresh_token"), token.get("access_token")
    if not refresh and not access:
        return True
    return cchq_tokens.revoke_token(refresh or access, "refresh_token" if refresh else "access_token")


def withdraw(permission: HQScreenPermission) -> bool:
    """End a permission at HQ and here. False when HQ didn't confirm; labs' copy goes either way."""
    with _lock(permission.pk) as acquired:
        held = HQScreenPermission.objects.filter(pk=permission.pk).first()
        if held is None:
            return True
        ended = revoke({"refresh_token": held.refresh_token, "access_token": held.access_token})
        held.delete()
    return ended and acquired


def withdraw_all(user) -> bool:
    return all([withdraw(permission) for permission in HQScreenPermission.objects.filter(user=user)])
