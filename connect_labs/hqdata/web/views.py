"""The /commcare/ pages: a person's CommCare projects, their sync, and what is stored."""

from __future__ import annotations

import json
from datetime import timedelta

from django.contrib import messages
from django.contrib.auth import logout
from django.contrib.auth.decorators import login_required
from django.db import IntegrityError, transaction
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import redirect
from django.shortcuts import render as django_render
from django.utils import timezone
from django.views.decorators.http import require_POST

from connect_labs.hqdata import purge
from connect_labs.hqdata.access import is_project_admin, manageable_projects, may_manage_project, may_use_project
from connect_labs.hqdata.audit import project_denied
from connect_labs.hqdata.counts import count_in_background
from connect_labs.hqdata.external import SECURE_SSLMODES, check_connection
from connect_labs.hqdata.identity import hq_base_url
from connect_labs.hqdata.jobs import queue_sync
from connect_labs.hqdata.keys import remove_key, reusable_keys, save_key
from connect_labs.hqdata.models import (
    HQExternalDatabase,
    HQIdentity,
    HQProject,
    HQProjectKey,
    HQSource,
    HQSyncRun,
)
from connect_labs.hqdata.netguard import HostRefused, check_host, check_port
from connect_labs.hqdata.pipelines import (
    PipelineProblem,
    SavedPipeline,
    delete_pipeline,
    describe,
    find_pipeline,
    list_pipelines,
    run_pipeline,
    save_pipeline,
)
from connect_labs.hqdata.projects import Refused, register_project, set_storage
from connect_labs.hqdata.store_schema import SCHEMA_NAME_RE
from connect_labs.hqdata.store_switch import SwitchRefused, switch_store
from connect_labs.hqdata.web.decorators import ConnectFirst, ProjectNotYours, hq_login_required
from connect_labs.labs.integrations.commcare.oauth_views import disconnect_commcare
from connect_labs.labs.models import UserCCHQToken, WorkflowSchedule


def render(request, template, context=None, **kwargs):
    """Every CommCare page, in the standard labs layout (sidebar, header) for anyone who has a Connect login.

    Only a person who reaches labs through CommCare alone gets the bare layout: labs' header and sidebar read
    their Connect organisations and opportunities, which such a person does not have.
    """
    from connect_labs.hqdata.access import is_commcare_only

    return django_render(
        request, template, {"present_mode": is_commcare_only(request.user), **(context or {})}, **kwargs
    )


def _project_for(request: HttpRequest, project_id: int) -> HQProject:
    """The project, or a 404: a project the person cannot use is indistinguishable from one that is not there."""
    project = HQProject.objects.filter(pk=project_id).first()
    if project is None or not may_use_project(request.user, project):
        project_denied(project_id, request.user, kind="page")
        raise ProjectNotYours
    return project


def _managed_project(request: HttpRequest, project_id: int) -> HQProject:
    """The project for its own page, which an admin may open without a CommCare connection."""
    project = HQProject.objects.filter(pk=project_id).first()
    if project is not None and may_manage_project(request.user, project):
        return project
    if request.hq_token is None:
        raise ConnectFirst  # the same answer whether or not the project exists
    project_denied(project_id, request.user, kind="page")
    raise ProjectNotYours


@hq_login_required(connected=False)
def home(request: HttpRequest) -> HttpResponse:
    projects = manageable_projects(request.user).order_by("domain")
    identity = HQIdentity.objects.filter(user=request.user).first()
    # Every project CommCare lists for the person that they are not a member of here yet: ones nobody has
    # added AND ones someone else already added (adding one of those joins it; register_project proves
    # the person's own access either way). Offering only unregistered ones left a second person unable
    # to reach a project a colleague had added.
    mine = {p.domain.lower() for p in projects}
    joinable = sorted(d for d in (identity.domains if identity else []) if d.lower() not in mine)
    return render(
        request,
        "hqdata/home.html",
        {
            "projects": projects,
            "identity": identity,
            "unregistered": joinable,
            "connected": request.hq_token is not None,
        },
    )


@hq_login_required
@require_POST
def project_create(request: HttpRequest) -> HttpResponse:
    domain = (request.POST.get("domain") or "").strip().lower()
    try:
        project = register_project(request.user, domain, request.hq_token)
    except Refused as exc:
        messages.error(request, str(exc))
        return redirect("hq:home")
    messages.success(request, f"{project.domain} is added. Add an API key to bring its data in.")
    return redirect("hq:project_detail", project_id=project.pk)


def _sync_state(project: HQProject, key: HQProjectKey | None) -> dict:
    """What the page says first about a project: one word for its state, its colour and a sentence."""
    every = "hour" if project.sync_interval_minutes == 60 else f"{project.sync_interval_minutes} minutes"
    if project.is_purging:
        what = "This project, with everything" if project.delete_after_purge else "Everything"
        return {
            "word": "Deleting",
            "tone": "amber",
            "text": f"{what} labs stored for this project is being deleted. You can leave this page.",
        }
    if project.status == HQProject.STATUS_NEEDS_REAUTH or (project.is_persistent and key is None):
        return {"word": "Needs a key", "tone": "red", "text": "Nothing syncs until a working API key is added below."}
    if project.status == HQProject.STATUS_PAUSED:
        return {"word": "Paused", "tone": "gray", "text": "Labs is not copying anything from CommCare."}
    if project.is_persistent:
        if project.status == HQProject.STATUS_ERROR:
            return {"word": "Last sync failed", "tone": "red", "text": f"Labs tries again about every {every}."}
        return {"word": "Syncing", "tone": "green", "text": f"Labs copies new data from CommCare about every {every}."}
    if key is None:
        text = "Labs is not copying anything from CommCare. To start, add this project's own API key below."
    else:
        text = "Labs copies data from CommCare only when someone presses Sync now."
    return {"word": "Not syncing", "tone": "gray", "text": text}


@hq_login_required(connected=False)
def project_detail(request: HttpRequest, project_id: int) -> HttpResponse:
    project = _managed_project(request, project_id)
    sources = list(project.sources.order_by("kind", "app_id", "xmlns", "case_type"))
    count_in_background(project)
    # Only what the page shows about the key: the key itself is never read here.
    key = HQProjectKey.objects.filter(project=project).defer("api_key").select_related("added_by").first()
    is_admin = is_project_admin(request.user, project)
    runs = HQSyncRun.objects.filter(source__project=project).select_related("source").order_by("-started_at")[:15]
    return render(
        request,
        "hqdata/project.html",
        {
            "project": project,
            "state": _sync_state(project, key),
            "can_sync": key is not None
            and not project.is_purging
            and project.status not in (HQProject.STATUS_NEEDS_REAUTH, HQProject.STATUS_PAUSED),
            "sources": sources,
            "runs": runs,
            "is_admin": is_admin,
            "connected": request.hq_token is not None,
            "proven": may_use_project(request.user, project),
            "members": project.members.select_related("user").order_by("role", "user__name"),
            "key": key,
            "other_keys": reusable_keys(request.user, project).defer("api_key") if is_admin else [],
            "hq_keys_url": f"{hq_base_url()}/account/api_keys/",
            "saved_run_count": purge.saved_runs(project.pk).count() if is_admin else 0,
            "external": HQExternalDatabase.objects.filter(project=project).first(),
            "db_modes": HQExternalDatabase.SSLMODE_CHOICES,
        },
    )


def _queue(request: HttpRequest, project: HQProject, success: str, mode: str | None = None) -> None:
    try:
        reply = queue_sync(project, user=request.user, mode=mode, actor="page")
    except Refused as exc:
        messages.error(request, str(exc))
        return
    messages.success(
        request, "A sync is already running for this project." if reply.get("already_running") else success
    )


_ADMIN_ONLY = {
    "save_key",
    "remove_key",
    "set_storage",
    "delete_data",
    "add_source",
    "toggle_source",
    "delete_project",
    "full_resync",
    "save_database",
    "check_database",
    "use_database",
    "use_labs",
    "remove_database",
}
# These decide where CommCare's data goes, so labs' record of who is an admin is not enough for them.
_NEEDS_PROOF = {"save_database", "check_database", "use_database", "use_labs", "remove_database"}
_CONNECTION_FIELDS = ("host", "port", "dbname", "schema", "username")


@hq_login_required(connected=False)
@require_POST
def project_action(request: HttpRequest, project_id: int) -> HttpResponse:
    project = _managed_project(request, project_id)
    action = request.POST.get("action", "")
    # A sync job runs as the person who asked, and refuses one who is neither verified nor the sync owner.
    runs_as_them = action in ("sync_now", "full_resync") and project.sync_owner_id != request.user.pk
    if (action in _NEEDS_PROOF or runs_as_them) and not may_use_project(request.user, project):
        messages.error(request, "Connect CommCare first: labs has to check you still belong to this project.")
        return redirect("hq:project_detail", project_id=project.pk)
    if action in _ADMIN_ONLY and not is_project_admin(request.user, project):
        messages.error(request, "Only a project admin can do that.")
        return redirect("hq:project_detail", project_id=project.pk)
    back = redirect("hq:project_detail", project_id=project.pk)

    if action == "sync_now":
        _queue(request, project, "The sync has started. Reload this page to see how far it is.")
    elif action == "full_resync":
        _queue(
            request,
            project,
            "A full re-read is queued. It also marks anything CommCare has since deleted.",
            mode=HQSyncRun.MODE_RECONCILE,
        )
    elif action == "save_key":
        try:
            save_key(
                project,
                request.user,
                hq_username=request.POST.get("hq_username") or "",
                api_key=request.POST.get("api_key") or "",
                same_as=request.POST.get("same_as") or "",
            )
        except Refused as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, "The key works and is saved. This project's syncs use it from now on.")
    elif action == "remove_key":
        if remove_key(project, request.user):
            messages.success(
                request,
                "Labs has deleted its copy of the key, and scheduled syncs are off. To cancel the key itself, "
                "deactivate it in CommCare.",
            )
        else:
            messages.error(request, "This project has no key.")
    elif action == "set_storage":
        mode = request.POST.get("storage_mode") or ""
        try:
            set_storage(project, request.user, mode)
        except Refused as exc:
            messages.error(request, str(exc))
            return back
        if mode == HQProject.STORAGE_PERSISTENT:
            _queue(request, project, "Scheduled syncs are on, and the first one has started.")
        else:
            messages.success(request, "Scheduled syncs are off. What labs already stored is still here.")
    elif action == "delete_data":
        if not _confirmed(request, project):
            return back
        try:
            purge.start(project, request.user, saved_runs=bool(request.POST.get("saved_runs")))
        except Refused as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, "Syncing has stopped, and labs is deleting the stored data.")
    elif action == "add_source":
        kind = request.POST.get("kind")
        fields = {"kind": kind, "app_id": "", "xmlns": "", "case_type": ""}
        if kind == HQSource.KIND_FORMS:
            fields["app_id"] = (request.POST.get("app_id") or "").strip()
            fields["xmlns"] = (request.POST.get("xmlns") or "").strip()
        elif kind == HQSource.KIND_CASES:
            fields["case_type"] = (request.POST.get("case_type") or "").strip()
        else:
            messages.error(request, "Choose forms or cases.")
            return back
        try:
            with transaction.atomic():
                HQSource.objects.create(project=project, **fields)
        except IntegrityError:
            messages.error(request, "That source is already set up.")
        else:
            messages.success(request, "Source added.")
    elif action == "toggle_source":
        source = project.sources.filter(pk=request.POST.get("source_id")).first()
        if source is None:
            raise Http404
        source.enabled = not source.enabled
        source.save(update_fields=["enabled"])
    elif action == "save_database":
        _save_database(request, project)
    elif action == "check_database":
        record = HQExternalDatabase.objects.filter(project=project).first()
        if record is None:
            messages.error(request, "Save the database details first.")
        else:
            for check in check_connection(record):
                (messages.success if check.ok else messages.error)(
                    request, f"{check.name}{': ' + check.detail if check.detail else ''}"
                )
    elif action in ("use_database", "use_labs"):
        try:
            outcome = switch_store(
                project, HQProject.STORE_EXTERNAL if action == "use_database" else HQProject.STORE_LABS
            )
        except SwitchRefused as exc:
            messages.error(request, str(exc))
        else:
            if outcome["changed"]:
                _queue(
                    request,
                    project,
                    "The project now keeps its data "
                    + ("in your database" if action == "use_database" else "in labs")
                    + ". Everything is being read from CommCare again; this takes a while for a large project.",
                )
    elif action == "remove_database":
        record = HQExternalDatabase.objects.filter(project=project).first()
        if record is None:
            messages.error(request, "There is no database to remove.")
        elif project.store == HQProject.STORE_EXTERNAL:
            messages.error(request, "The project is keeping its data there. Move it back to labs first.")
        else:
            record.delete()
            messages.success(request, "The database details are removed.")
    elif action == "delete_project":
        if not _confirmed(request, project):
            return back
        try:
            purge.start(project, request.user, delete_project=True)
        except Refused as exc:
            messages.error(request, str(exc))
            return back
        messages.success(request, f"{project.domain} is being deleted, with everything stored for it.")
        return redirect("hq:home")
    else:
        messages.error(request, "Unknown action.")
    return back


def _confirmed(request: HttpRequest, project: HQProject) -> bool:
    if (request.POST.get("confirm_domain") or "").strip().lower() == project.domain:
        return True
    messages.error(request, "Type the project name to confirm. Nothing was deleted.")
    return False


def _save_database(request: HttpRequest, project: HQProject) -> None:
    post = request.POST
    record = HQExternalDatabase.objects.filter(project=project).first()
    fresh = {
        "host": (post.get("host") or "").strip().lower(),
        "port": (post.get("port") or "5432").strip(),
        "dbname": (post.get("dbname") or "").strip(),
        "schema": (post.get("schema") or "labs_commcare").strip().lower(),
        "username": (post.get("username") or "").strip(),
        "sslmode": post.get("sslmode") or "verify-full",
    }
    password = post.get("password") or ""
    try:
        port = check_port(fresh["port"])
        check_host(fresh["host"], allow_private=bool(record and record.allow_private_network))
    except HostRefused as exc:
        messages.error(request, str(exc))
        return
    if not SCHEMA_NAME_RE.match(fresh["schema"]):
        messages.error(request, "The schema name may only use lower-case letters, digits and underscores.")
        return
    if not (fresh["dbname"] and fresh["username"]):
        messages.error(request, "The database name and user are needed.")
        return
    if fresh["sslmode"] not in SECURE_SSLMODES:
        messages.error(request, "Labs only connects with the database's certificate verified.")
        return
    if record is None and not password:
        messages.error(request, "Enter the database password.")
        return
    if (
        record is not None
        and project.store == HQProject.STORE_EXTERNAL
        and any(str(getattr(record, f)) != str(port if f == "port" else fresh[f]) for f in _CONNECTION_FIELDS)
    ):
        messages.error(
            request,
            "The project is keeping its data in this database, so only the password and the "
            "certificate setting can change. Move it back to labs first to point it somewhere else.",
        )
        return
    record = record or HQExternalDatabase(project=project)
    record.host, record.port, record.dbname = fresh["host"], port, fresh["dbname"]
    record.schema, record.username, record.sslmode = fresh["schema"], fresh["username"], fresh["sslmode"]
    if password:
        record.password = password
    record.verified_at = None
    record.save()
    messages.success(request, "Saved. Run the check to make sure labs can use it.")


# -- pipelines ----------------------------------------------------------------

_EXAMPLE_SCHEMA = {
    "grouping_key": "username",
    "terminal_stage": "aggregated",
    "fields": [{"name": "forms", "path": "form.meta.username", "aggregation": "count"}],
}


def _pipeline_for(request: HttpRequest, project: HQProject, pipeline_id: int):
    record = find_pipeline(request.user, project, pipeline_id=pipeline_id)
    if record is None:
        raise Http404
    return record


def _posted_pipeline(request: HttpRequest, store_kind: str) -> tuple[dict | None, str | None]:
    """The pipeline fields posted by the form, as ``save_pipeline`` keywords, or what is wrong with them."""
    kind = request.POST.get("store_kind") or store_kind
    try:
        schema = json.loads(request.POST.get("schema") or "")
    except json.JSONDecodeError as exc:
        return None, f"The schema is not valid JSON: {exc}"
    if not isinstance(schema, dict):
        return None, "The schema must be a JSON object."
    return {
        "name": request.POST.get("name") or "",
        "store_kind": kind,
        "schema": schema,
        "app_id": (request.POST.get("app_id") or "").strip(),
        "xmlns": (request.POST.get("xmlns") or "").strip(),
        "case_type": (request.POST.get("case_type") or "").strip(),
    }, None


@hq_login_required
def pipeline_list(request: HttpRequest, project_id: int) -> HttpResponse:
    project = _project_for(request, project_id)
    draft = SavedPipeline(0, "", "forms", "", "", "", _EXAMPLE_SCHEMA, None)
    if request.method == "POST":
        fields, problem = _posted_pipeline(request, "forms")
        if problem is None:
            try:
                record = save_pipeline(request.user, project, must_be_new=True, **fields)
            except PipelineProblem as exc:
                problem = str(exc)
            else:
                messages.success(request, "Pipeline saved.")
                return redirect("hq:pipeline_detail", project_id=project.pk, pipeline_id=record.id)
        messages.error(request, problem)
    return render(
        request,
        "hqdata/pipelines.html",
        {
            "project": project,
            "pipelines": list_pipelines(request.user, project),
            "draft": draft,
            "draft_schema": request.POST.get("schema") or json.dumps(_EXAMPLE_SCHEMA, indent=2),
        },
    )


@hq_login_required
def pipeline_detail(request: HttpRequest, project_id: int, pipeline_id: int) -> HttpResponse:
    project = _project_for(request, project_id)
    record = _pipeline_for(request, project, pipeline_id)
    pipeline = describe(record)
    result, error = None, None
    schema_text = json.dumps(pipeline.schema, indent=2)
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "delete":
            try:
                delete_pipeline(request.user, project, record, is_admin=is_project_admin(request.user, project))
            except PermissionError as exc:
                messages.error(request, str(exc))
            else:
                messages.success(request, "Pipeline deleted.")
                return redirect("hq:pipeline_list", project_id=project.pk)
        elif action in ("save", "run"):
            schema_text = request.POST.get("schema") or schema_text
            fields, problem = _posted_pipeline(request, pipeline.store_kind)
            if problem is None:
                try:
                    record = save_pipeline(request.user, project, pipeline_id=record.id, **fields)
                except PipelineProblem as exc:
                    problem = str(exc)
            if problem is not None:
                error = problem
            elif action == "save":
                messages.success(request, "Pipeline saved.")
                return redirect("hq:pipeline_detail", project_id=project.pk, pipeline_id=record.id)
            else:
                pipeline = describe(record)
                try:
                    result = run_pipeline(request.user, project, record, force_refresh=bool(request.POST.get("fresh")))
                except PipelineProblem as exc:
                    error = str(exc)
                except Exception as exc:  # shown, not swallowed: the person wrote this schema
                    error = f"{type(exc).__name__}: {exc}"
    return render(
        request,
        "hqdata/pipeline.html",
        {"project": project, "pipeline": pipeline, "schema_text": schema_text, "result": result, "error": error},
    )


# -- the person's CommCare sign-in ----------------------------------------------


@login_required(login_url="/commcare/login/")
def connection(request: HttpRequest) -> HttpResponse:
    """The CommCare sign-in labs holds for this person: what uses it, and the button that ends it.

    Not behind ``hq_login_required``, which would send someone who has just disconnected to connect again.
    """
    if request.method == "POST":
        signed_in_with_it = bool(request.session.get("hq_auth"))
        if disconnect_commcare(request) and signed_in_with_it:
            logout(request)  # their labs session was that sign-in
            return redirect("hq:login")
        return redirect("hq:connection")
    identity = HQIdentity.objects.filter(user=request.user).first()
    return render(
        request,
        "hqdata/connection.html",
        {
            # Another browser may have disconnected: this one's session can still hold a copy of its own.
            "session_copy": bool(request.session.get("commcare_oauth")),
            "token": UserCCHQToken.objects.filter(user=request.user).defer("access_token", "refresh_token").first(),
            "identity": identity,
            "schedules": WorkflowSchedule.objects.filter(owner=request.user, enabled=True).order_by("definition_name"),
            "keys": HQProjectKey.objects.filter(added_by=request.user)
            .defer("api_key")
            .select_related("project")
            .order_by("project__domain"),
            "hq_apps_url": f"{hq_base_url()}/oauth/authorized_tokens/",
        },
    )


# -- API tokens ---------------------------------------------------------------

#: What the form's lifetime starts at, and what a missing or unreadable one is taken as.
TOKEN_DAYS = 90


@hq_login_required
def tokens(request: HttpRequest) -> HttpResponse:
    """Mint and revoke the person's CommCare-scope MCP tokens (``token_scopes.COMMCARE``).

    A token made here reaches the ``commcare_*`` tools and nothing else, so it is something a person with
    no Connect login may hold. The raw token is shown once, in the response that creates it.
    """
    from connect_labs.mcp import token_scopes
    from connect_labs.mcp.models import MCPAccessToken

    made = raw = None
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "create":
            name = (request.POST.get("name") or "").strip()[:100] or "CommCare access"
            try:
                days = int(request.POST.get("days") or TOKEN_DAYS)
            except ValueError:
                days = TOKEN_DAYS
            days = max(1, min(days, MCPAccessToken.MAX_TTL_DAYS))
            made, raw = MCPAccessToken.create_token(request.user, name, days, scope=token_scopes.COMMCARE)
        elif action == "revoke":
            MCPAccessToken.objects.filter(
                pk=request.POST.get("token_id"), user=request.user, scope=token_scopes.COMMCARE
            ).update(is_active=False)
            messages.success(request, "Token revoked.")
    mine = MCPAccessToken.objects.filter(user=request.user, scope=token_scopes.COMMCARE, is_active=True).order_by(
        "-created_at"
    )
    return render(
        request,
        "hqdata/tokens.html",
        {
            "tokens": mine,
            "raw_token": raw,
            "raw_token_expires_at": made.expires_at if made else None,
            "form_days": TOKEN_DAYS,
            "form_stops_on": timezone.now() + timedelta(days=TOKEN_DAYS),
            "mcp_url": request.build_absolute_uri("/mcp/"),
            "max_days": MCPAccessToken.MAX_TTL_DAYS,
        },
    )
