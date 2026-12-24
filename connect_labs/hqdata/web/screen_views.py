"""A project's custom screens: ``POST /commcare/projects/<id>/workflows/<page>/screen/<operation>/``.

The operations, and how each request is read and answered, are `commcare_screens.operations`, as for a Connect worker.
Here the address names the project and one of its saved pages, and the request is held to that page: its code says
which forms and cases, its definition which app. Nothing in the request can name a user, a project, an app or a build.

An answer is always JSON, a refusal ``{"error": {code, message, retryable, action?}}``.
"""

from __future__ import annotations

from django.db import transaction
from django.http import HttpRequest, JsonResponse
from django.urls import reverse
from django.views.decorators.csrf import csrf_exempt

from connect_labs.audit_trail.models import Action
from connect_labs.commcare_screens import operations
from connect_labs.hqdata import screens
from connect_labs.hqdata.audit import project_event
from connect_labs.hqdata.web.decorators import hq_login_required
from connect_labs.hqdata.web.views import _project_for
from connect_labs.hqdata.workflows import ProjectWorkflowsUnavailable, load_page

#: The operations that give out a person's cases.
READS_CASES = frozenset({"cases", "case", "search", "query", "form-search"})


def screen_url(project_id: int, definition_id: int) -> str:
    """What a page's operations are under: the ``commcare_url`` its code is given."""
    return reverse("hq:workflow_page", args=[project_id, definition_id]) + "screen/"


@csrf_exempt  # checked below, after a request too large to accept is refused unread
@transaction.non_atomic_requests  # a renewed sign-in must be kept whatever happens after it
@hq_login_required(json=True)
def screen(request: HttpRequest, project_id: int, definition_id: int, operation: str) -> JsonResponse:
    if operation not in operations.OPERATIONS:
        return operations.refused("NOT_FOUND", "There is no such operation.", 404)
    if request.method != "POST":
        return operations.refused("NOT_FOUND", "Send this as a POST.", 405)
    refused = operations.too_large(request, operation) or operations.csrf_refused(request)
    if refused:
        return refused
    project = _project_for(request, project_id)
    try:
        page = load_page(request.user, project, definition_id)
    except ProjectWorkflowsUnavailable as exc:
        return operations.refused("NOT_AVAILABLE", str(exc), 409)
    if page is None:
        return operations.refused("NOT_FOUND", "This project has no such page.", 404)

    def event(action):
        project_event(
            action,
            project.pk,
            user=request.user,
            kind="screen",
            metadata={"workflow_id": definition_id, "operation": operation},
        )

    try:
        answer = operations.respond(
            request,
            operation,
            lambda: screens.caller(request.user, project, *page),
            on_saved=lambda: event(Action.CREATE),
        )
    except screens.PermissionNeeded:
        return operations.refused(
            "COMMCARE_PERMISSION_NEEDED",
            f"This page reads your cases and saves forms in CommCare HQ as you, in the project {project.domain} only. "
            "CommCare HQ will ask you to allow that.",
            409,
            action={
                "label": "Continue to CommCare HQ",
                "url": reverse("hq:screen_allow", args=[project.pk, definition_id]),
            },
        )
    if operation in READS_CASES and answer.status_code == 200:
        event(Action.READ)
    return answer
