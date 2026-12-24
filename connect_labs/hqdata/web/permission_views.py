"""A person's leave for a project's custom screens to act as them in CommCare HQ (`hqdata/screens.py`).

A trip to HQ and back, apart from signing in: it asks for more than a sign-in does, only when someone opens a screen
that needs it, for the project that screen is in. It never signs anyone in, and the ordinary sign-in is left as it is.
HQ returns the browser to the same address for both trips; the ``state`` it brings back says which one it was.
"""

from __future__ import annotations

import secrets
from datetime import timedelta

from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import redirect
from django.shortcuts import render as django_render
from django.urls import reverse
from django.views.decorators.debug import sensitive_variables
from django.views.decorators.http import require_GET

from connect_labs.audit_trail.models import Action
from connect_labs.hqdata import hq_oauth, screens
from connect_labs.hqdata.access import is_commcare_only, may_use_project
from connect_labs.hqdata.audit import project_event
from connect_labs.hqdata.identity import IdentityError, fetch_identity, hq_host, sync_identity
from connect_labs.hqdata.models import HQIdentity, HQProject
from connect_labs.hqdata.web.decorators import hq_login_required
from connect_labs.hqdata.workflows import ProjectWorkflowsUnavailable, load_page

_PENDING = "hq_screen_permission"


def _page_url(project_id: int, definition_id: int) -> str:
    return reverse("hq:workflow_page", args=[project_id, definition_id])


def _refused(request: HttpRequest, reason: str, status: int, back: str) -> HttpResponse:
    context = {"present_mode": is_commcare_only(request.user), "reason": reason, "back": back}
    return django_render(request, "hqdata/permission_refused.html", context, status=status)


@hq_login_required
@require_GET
def allow(request: HttpRequest, project_id: int, definition_id: int) -> HttpResponse:
    """Send the person to HQ, which asks whether labs may do this as them."""
    from connect_labs.hqdata.web.views import _project_for

    # Asked again now: the answer is held against the account they use, which they may just have changed.
    sync_identity(request.user, request.hq_token, max_age=timedelta(0))
    project = _project_for(request, project_id)
    try:
        page = load_page(request.user, project, definition_id)
    except ProjectWorkflowsUnavailable:
        page = None
    if page is None or not screens.is_screen(page[1]) or not screens.on_this_server(project):
        raise Http404
    try:
        asked = hq_oauth.ask(request, screens.scope_for(project))
    except hq_oauth.OAuthProblem as exc:
        return _refused(request, str(exc), exc.status, _page_url(project_id, definition_id))
    request.session[_PENDING] = {
        "state": asked.state,
        "verifier": asked.verifier,
        "user": request.user.pk,
        "project": project_id,
        "page": definition_id,
    }
    return redirect(asked.url)


def is_answer(request: HttpRequest) -> bool:
    """Whether HQ is answering `allow`, not a sign-in."""
    pending, state = request.session.get(_PENDING), request.GET.get("state")
    return bool(pending and state and secrets.compare_digest(pending["state"].encode(), state.encode()))


@sensitive_variables("token", "pending")
def permission_callback(request: HttpRequest) -> HttpResponse:
    """HQ's answer. Kept only if it is for this person's own CommCare account, in a project they may use."""
    pending = request.session.pop(_PENDING)
    back = _page_url(pending["project"], pending["page"])
    if not request.user.is_authenticated or request.user.pk != pending["user"]:
        return _refused(request, "You signed in to labs as someone else in the meantime. Please try again.", 403, back)
    if request.GET.get("error") or not request.GET.get("code"):
        return _refused(request, "Labs wasn't given permission in CommCare HQ. Nothing was changed.", 403, back)
    project = HQProject.objects.filter(pk=pending["project"]).first()
    if project is None or not may_use_project(request.user, project):
        raise Http404
    try:
        token = hq_oauth.exchange(request, request.GET["code"], pending["verifier"])
    except hq_oauth.OAuthProblem as exc:
        return _refused(request, str(exc), exc.status, back)
    problem = _wrong_with(request.user, project, token)
    if problem:
        screens.revoke(token)
        return _refused(request, problem, 403, back)
    screens.grant(request.user, project, HQIdentity.objects.get(user=request.user).hq_username, token)
    project_event(Action.CREATE, project.pk, user=request.user, kind="screen_permission")
    return redirect(back)


@sensitive_variables("token")
def _wrong_with(user, project: HQProject, token: dict) -> str:
    """Why this sign-in can't be kept, or ""."""
    if "scope" in token and "sync" not in token["scope"].split():
        return "CommCare HQ didn't give labs what a screen needs."
    try:
        found = fetch_identity(token["access_token"])
    except (IdentityError, KeyError):
        return "Labs couldn't check whose CommCare HQ account that was. Please try again."
    mine = HQIdentity.objects.filter(user=user, hq_host=hq_host()).first()
    if mine is None or found["username"] != mine.hq_username:
        return (
            "That isn't the CommCare HQ account you use in labs. Sign in to CommCare HQ with that one, then try again."
        )
    if project.domain.lower() not in {d.strip().lower() for d in found["domains"]}:
        return f"That CommCare HQ account isn't in the project {project.domain}."
    return ""
