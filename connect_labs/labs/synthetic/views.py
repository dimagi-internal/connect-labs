"""CRUD views for SyntheticOpportunity registry entries."""

from __future__ import annotations

import logging
import re

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.http import Http404, HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.views import View
from django.views.decorators.http import require_POST
from django.views.generic import CreateView, DeleteView, ListView, UpdateView

from connect_labs.labs.synthetic import registry
from connect_labs.labs.synthetic.access import real_opp_fixtures_denied_reason
from connect_labs.labs.synthetic.forms import LabsOnlySyntheticOpportunityForm, SyntheticOpportunityForm
from connect_labs.labs.synthetic.gdrive import DriveAPIError, DriveAuthError, DriveClient
from connect_labs.labs.synthetic.invalidation import invalidate_synthetic_caches
from connect_labs.labs.synthetic.models import SyntheticOpportunity

logger = logging.getLogger(__name__)


class SyntheticListView(LoginRequiredMixin, ListView):
    model = SyntheticOpportunity
    template_name = "labs/synthetic/list.html"
    context_object_name = "opps"

    def get_queryset(self):
        opp_ids = registry.accessible_opp_ids(self.request)
        qs = super().get_queryset().filter(opportunity_id__in=opp_ids)
        # Annotate each row with the Connect opp name so the template can
        # show "Demo Opp (1237)" rather than a bare integer.
        from connect_labs.labs.context import get_org_data

        names = {
            int(o["id"]): o.get("name", "")
            for o in get_org_data(self.request).get("opportunities", [])
            if o.get("id") is not None
        }
        rows = list(qs)
        for r in rows:
            r.connect_name = names.get(r.opportunity_id, "")
        return rows

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        opps = ctx["opps"]
        ctx["active_count"] = sum(1 for o in opps if o.enabled)
        ctx["disabled_count"] = sum(1 for o in opps if not o.enabled)
        ctx["accessible_count"] = len(registry.accessible_opp_ids(self.request))
        ctx["programmes"] = _programmes_for(self.request)
        return ctx


def _programmes_for(request) -> list[dict]:
    """The synthetic programmes with a definition this person may use: what Regenerate is offered on."""
    from connect_labs.labs.access.scopes import Caller
    from connect_labs.labs.synthetic import definitions
    from connect_labs.scope_config import service
    from connect_labs.scope_config.scopes import Scope

    caller = Caller(user=request.user, request=request)
    out = []
    for program_id, layer in definitions.programmes_with_definitions():
        try:
            if service.refusal(caller, Scope.of("program", program_id)):
                continue
        except Exception:  # noqa: BLE001 -- one unreadable programme must not hide the page
            logger.warning("synthetic list: could not check access to program %s", program_id, exc_info=True)
            continue
        definition = layer.get("definition") or {}
        last = layer.get("last_generation") or {}
        out.append(
            {
                "id": program_id,
                "name": definition.get("program_name") or f"Program {program_id}",
                "sources": len(definition.get("opportunity_ids") or []),
                "last": last,
                "last_at": parse_datetime(last["at"]) if last.get("at") else None,
            }
        )
    return out


class SyntheticCreateView(LoginRequiredMixin, CreateView):
    model = SyntheticOpportunity
    form_class = SyntheticOpportunityForm
    template_name = "labs/synthetic/form.html"
    success_url = reverse_lazy("labs:synthetic:list")

    def dispatch(self, request, *args, **kwargs):
        labs_context = getattr(request, "labs_context", None) or {}
        opp_id = labs_context.get("opportunity_id")
        accessible = registry.accessible_opp_ids(request)
        if not opp_id or opp_id not in accessible:
            messages.warning(
                request,
                "Select an opportunity from the context selector before creating a synthetic entry.",
            )
            return HttpResponseRedirect(reverse("labs:synthetic:list"))
        refused = real_opp_fixtures_denied_reason(request.user, opp_id)
        if refused:
            # A wrapped real opp is served these fixtures for every one of its users.
            messages.warning(request, refused)
            return HttpResponseRedirect(reverse("labs:synthetic:list"))
        self._context_opp_id = opp_id
        return super().dispatch(request, *args, **kwargs)

    def get_initial(self):
        return {"opportunity_id": self._context_opp_id}

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        if self.request.method in ("POST", "PUT") and "data" in kwargs:
            # Inject the context opp_id so form validation passes even though
            # the hidden input was not submitted in the POST body.
            data = kwargs["data"].copy()
            data["opportunity_id"] = self._context_opp_id
            kwargs["data"] = data
        return kwargs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        name, org = self._lookup_opp(self._context_opp_id)
        ctx["context_opp_id"] = self._context_opp_id
        ctx["context_opp_name"] = name
        ctx["context_opp_org"] = org
        return ctx

    def _lookup_opp(self, opp_id: int) -> tuple[str, str]:
        from connect_labs.labs.context import get_org_data

        for opp in get_org_data(self.request).get("opportunities", []):
            if int(opp.get("id", 0)) == int(opp_id):
                return opp.get("name", ""), opp.get("organization", "")
        return "", ""

    def form_valid(self, form):
        form.instance.created_by = self.request.user
        # Reassert from context to prevent POST tampering of the hidden input.
        form.instance.opportunity_id = self._context_opp_id
        return super().form_valid(form)


def _manageable(qs, request):
    """The rows ``request.user`` may change: opps they can access, and a REAL opp's only for staff.

    A row wrapping a real Connect opportunity is served to every user of it
    (``real_opp_fixtures_denied_reason``), so editing, deleting or reloading one is for
    Dimagi staff; labs-only rows keep their own access model.
    """
    from connect_labs.utils.dimagi_user import is_dimagi_staff

    qs = qs.filter(opportunity_id__in=registry.accessible_opp_ids(request))
    if not is_dimagi_staff(request.user):
        qs = qs.filter(labs_only=True)
    return qs


class _AccessScopedMixin:
    """Restrict the queryset to rows the current user may change (``_manageable``)."""

    def get_queryset(self):
        return _manageable(super().get_queryset(), self.request)


class SyntheticUpdateView(LoginRequiredMixin, _AccessScopedMixin, UpdateView):
    model = SyntheticOpportunity
    form_class = SyntheticOpportunityForm
    template_name = "labs/synthetic/form.html"
    success_url = reverse_lazy("labs:synthetic:list")

    def form_valid(self, form):
        # opportunity_id is identity; never allow it to change after creation.
        form.instance.opportunity_id = self.get_object().opportunity_id
        return super().form_valid(form)


class SyntheticDeleteView(LoginRequiredMixin, _AccessScopedMixin, DeleteView):
    model = SyntheticOpportunity
    template_name = "labs/synthetic/confirm_delete.html"
    success_url = reverse_lazy("labs:synthetic:list")


class LabsOnlySyntheticCreateView(LoginRequiredMixin, CreateView):
    """Create a brand-new labs-only synthetic opp (no real Connect opp behind it).

    Unlike SyntheticCreateView, this does NOT require a Connect opp in the
    labs_context — labs-only opps are stand-alone fixtures. opportunity_id is
    auto-allocated by the form via SyntheticOpportunity.next_labs_only_opp_id().
    """

    model = SyntheticOpportunity
    form_class = LabsOnlySyntheticOpportunityForm
    template_name = "labs/synthetic/labs_only_form.html"
    success_url = reverse_lazy("labs:synthetic:list")

    def form_valid(self, form):
        form.instance.created_by = self.request.user
        response = super().form_valid(form)
        registry.invalidate_cache()
        messages.success(
            self.request,
            f"Labs-only synthetic opp {self.object.opportunity_id} created.",
        )
        return response


class LabsOnlySyntheticUpdateView(LoginRequiredMixin, UpdateView):
    """Edit a labs-only synthetic opp. Access scoped to labs_only rows the user owns or can see."""

    model = SyntheticOpportunity
    form_class = LabsOnlySyntheticOpportunityForm
    template_name = "labs/synthetic/labs_only_form.html"
    success_url = reverse_lazy("labs:synthetic:list")

    def get_queryset(self):
        # Limit to labs_only rows the user can see — visibility uses the same is_visible_to
        # gate that controls labs_context injection, with created_by as a fallback for
        # opps the user authored before turning view_synthetic_opps on.
        user = self.request.user
        qs = super().get_queryset().filter(labs_only=True)
        visible_ids = [opp.id for opp in qs if opp.is_visible_to(user) or opp.created_by_id == user.id]
        return qs.filter(id__in=visible_ids)

    def form_valid(self, form):
        # opportunity_id is identity; never allow it to change after creation.
        form.instance.opportunity_id = self.get_object().opportunity_id
        response = super().form_valid(form)
        registry.invalidate_cache()
        return response


class LabsOnlyCloneFromOppView(LoginRequiredMixin, CreateView):
    """Clone an existing SyntheticOpportunity (real OR labs-only) into a new labs-only one.

    Reuses the source's gdrive_folder_id by default (same fixture set, new opp_id).
    The user lands on the labs-only create form with everything pre-filled and can
    edit before saving. Source opp must be one the user can access via the registry.
    """

    model = SyntheticOpportunity
    form_class = LabsOnlySyntheticOpportunityForm
    template_name = "labs/synthetic/labs_only_form.html"
    success_url = reverse_lazy("labs:synthetic:list")

    def dispatch(self, request, *args, **kwargs):
        source_opp_id = kwargs["source_opp_id"]
        accessible = registry.accessible_opp_ids(request)
        if source_opp_id not in accessible:
            messages.warning(
                request,
                f"You don't have access to opportunity {source_opp_id} — cannot clone.",
            )
            return HttpResponseRedirect(reverse("labs:synthetic:list"))
        self._source = get_object_or_404(SyntheticOpportunity, opportunity_id=source_opp_id)
        return super().dispatch(request, *args, **kwargs)

    def get_initial(self):
        src = self._source
        return {
            "label": f"Clone of {src.label or src.opportunity_id}",
            "org_name": src.org_name or "Labs Synthetic",
            "program_name": src.program_name or "Labs Synthetic",
            "gdrive_folder_id": src.gdrive_folder_id,
            "enabled": True,
            "notes": f"Cloned from opp {src.opportunity_id} on {timezone.now().date().isoformat()}.",
        }

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["source"] = self._source
        ctx["clone_mode"] = True
        return ctx

    def form_valid(self, form):
        form.instance.created_by = self.request.user
        response = super().form_valid(form)
        registry.invalidate_cache()
        messages.success(
            self.request,
            f"Cloned opp {self._source.opportunity_id} → labs-only opp {self.object.opportunity_id}.",
        )
        return response


@login_required
@require_POST
def refresh_cache_view(request):
    """Clear the in-worker registry cache."""
    registry.invalidate_cache()
    messages.success(request, "Registry cache refreshed.")
    return HttpResponseRedirect(reverse("labs:synthetic:list"))


@login_required
@require_POST
def toggle_view_synthetic_opps_view(request):
    """Flip the current user's view_synthetic_opps toggle.

    Labs-only synthetic opps appear in this user's labs_context iff this is on
    AND their email domain matches one of the opp's allowed_domains.
    """
    user = request.user
    user.view_synthetic_opps = not user.view_synthetic_opps
    user.save(update_fields=["view_synthetic_opps"])
    state = "on" if user.view_synthetic_opps else "off"
    messages.success(request, f"view_synthetic_opps is now {state}.")
    return HttpResponseRedirect(reverse("labs:synthetic:list"))


@login_required
@require_POST
def reload_fixtures_view(request, pk: int):
    """Drop the in-process fixture cache for one opp so the next call re-pulls from GDrive."""
    opp = get_object_or_404(_manageable(SyntheticOpportunity.objects.all(), request), pk=pk)
    # Not just the fixture store: the analysis rows a pipeline reads are keyed on
    # (opportunity_id, config_hash) and survive a fixture reload, so a dashboard
    # would keep serving the previous dataset and look perfectly healthy doing it
    # (#1034).
    invalidate_synthetic_caches(opp.opportunity_id)
    messages.success(request, f"Fixtures and analysis cache cleared for opp {opp.opportunity_id}.")
    return HttpResponseRedirect(reverse("labs:synthetic:list"))


@login_required
def test_access_view(request):
    """AJAX endpoint: list files visible in a GDrive folder for the current service account."""
    folder_id = request.GET.get("folder_id", "").strip()
    if not folder_id:
        return JsonResponse({"ok": False, "error": "folder_id is required"}, status=400)
    # Drive file IDs are restricted to this charset. Rejecting anything else stops a
    # quote (') in folder_id from breaking out of the Drive `q` clause in
    # DriveClient.list_folder (query-operator injection / folder enumeration).
    if not re.fullmatch(r"[A-Za-z0-9_-]+", folder_id):
        return JsonResponse({"ok": False, "error": "invalid folder_id"}, status=400)
    try:
        drive = DriveClient()
        files = drive.list_folder(folder_id)
    except DriveAuthError as e:
        return JsonResponse({"ok": False, "error": f"Auth failure: {e}"}, status=500)
    except DriveAPIError as e:
        return JsonResponse({"ok": False, "error": f"Drive error: {e}"}, status=500)
    return JsonResponse({"ok": True, "files": sorted(files.keys())})


# ---- clone a real opportunity, from a page ----------------------------------
#
# The same job the `synthetic_clone_opp` MCP tool starts, behind a form: pick the
# real opportunities you can see, press one button, and follow the job on a
# status page. It runs as the signed-in person, with their own Connect access --
# nobody needs a token to make a synthetic clone. The tool's own function does
# the work, so the access check, the per-person limits and the job are the same.


def _clone_choices(request) -> list[dict]:
    """The real opportunities this person can see, newest first, for the picker."""
    from connect_labs.labs.context import get_org_data
    from connect_labs.labs.synthetic.models import LABS_ONLY_OPP_ID_FLOOR

    rows = []
    for opp in get_org_data(request).get("opportunities", []):
        try:
            opp_id = int(opp.get("id"))
        except (TypeError, ValueError):
            continue
        if opp_id >= LABS_ONLY_OPP_ID_FLOOR:
            continue
        rows.append(
            {"id": opp_id, "name": opp.get("name") or f"Opportunity {opp_id}", "visits": opp.get("visit_count")}
        )
    return sorted(rows, key=lambda r: -r["id"])


class CloneRealOppView(LoginRequiredMixin, View):
    template_name = "labs/synthetic/clone.html"

    def get(self, request):
        from django.shortcuts import render

        # A link that names its opportunities (?opportunity=2230, repeatable) opens with just
        # those ticked and in view; "Show all" brings back the rest.
        named = [x for x in request.GET.getlist("opportunity") if str(x).isdigit()]
        choices = _clone_choices(request)
        visible = {str(c["id"]) for c in choices}
        # Focus only on named opportunities the account can see; if it can see none of
        # them, show the whole list (with the warning) rather than an empty box.
        return render(
            request,
            self.template_name,
            {
                "choices": choices,
                "chosen": [x for x in named if x in visible],
                "chosen_missing": [x for x in named if x not in visible],
                "templates": _template_names(),
            },
        )

    def post(self, request):
        from django.shortcuts import render

        from connect_labs.mcp.tool_registry import MCPToolError
        from connect_labs.mcp.tools.synthetic import clone_opp_from_page

        ids = [int(x) for x in request.POST.getlist("opportunity") if str(x).isdigit()]
        template = (request.POST.get("template") or "").strip() or None

        def refused(message):
            # The picker is rebuilt only when the page is shown again, not on the way to a
            # started job: on success the person is sent straight to the job's status page.
            context = {
                "choices": _clone_choices(request),
                "chosen": [str(i) for i in ids],
                "chosen_missing": [],
                "templates": _template_names(),
                "error": message,
            }
            return render(request, self.template_name, context, status=400)

        if not ids and not template:
            return refused("Choose at least one opportunity to clone, or a template.")
        try:
            # Authorized from the session's org data, as every labs page is, not a fresh
            # production fetch of the whole list (~7 s for one click, connect-labs#3481).
            started = clone_opp_from_page(
                request.user,
                session_opp_ids=registry.accessible_opp_ids(request),
                source_opportunity_ids=ids or None,
                program_name=(request.POST.get("program_name") or "").strip() or None,
                # An unticked checkbox is not posted at all: absent means off.
                case_timelines=request.POST.get("case_timelines") == "on",
                template=template,
            )
        except MCPToolError as error:
            return refused(getattr(error, "message", None) or str(error))
        return HttpResponseRedirect(reverse("labs:synthetic:clone_status", args=[started["task_id"]]))


def _template_names() -> list[str]:
    from connect_labs.labs.synthetic.definitions import template_names

    return template_names()


class ProgrammeRegenerateView(LoginRequiredMixin, View):
    """Regenerate a synthetic programme from its definition, as the person who clicked."""

    def post(self, request, program_id):
        from connect_labs.mcp.tool_registry import MCPToolError
        from connect_labs.mcp.tools.synthetic import regenerate_programme_from_page

        try:
            started = regenerate_programme_from_page(
                request.user, program_id=program_id, session_opp_ids=registry.accessible_opp_ids(request)
            )
        except MCPToolError as error:
            messages.error(request, getattr(error, "message", None) or str(error))
            return HttpResponseRedirect(reverse("labs:synthetic:list"))
        return HttpResponseRedirect(reverse("labs:synthetic:clone_status", args=[started["task_id"]]))


class CloneStatusView(LoginRequiredMixin, View):
    """Where a clone job stands: a page, and (?format=json) what the page polls."""

    template_name = "labs/synthetic/clone_status.html"

    def get(self, request, task_id):
        from django.shortcuts import render

        from connect_labs.mcp.tool_registry import MCPToolError
        from connect_labs.mcp.tools.synthetic import job_status_from_page

        try:
            status = job_status_from_page(
                request.user, task_id=task_id, session_opp_ids=registry.accessible_opp_ids(request)
            )
        except MCPToolError:
            raise Http404("No clone job you can follow with that id.") from None
        if request.GET.get("format") == "json":
            return JsonResponse(status)
        return render(request, self.template_name, {"status": status, "task_id": task_id})


_STATE_WORDS = {
    "PENDING": "Queued",
    "RECEIVED": "Queued",
    "RETRY": "Waiting for a free slot",
    "STARTED": "Running",
    "PROGRESS": "Running",
    "SUCCESS": "Done",
    "FAILURE": "Failed",
    "REVOKED": "Cancelled",
}
_KIND_WORDS = {"clone_opp": "Clone", "regenerate": "Regenerate"}


class SyntheticJobsView(LoginRequiredMixin, View):
    """Your synthetic jobs (clones and profiles), where each stands, and a way to stop one.

    Also the clones and regenerations others started that you may follow -- on opportunities
    or a program you can use -- so whoever drives the work sees a failure (connect-labs#3476).
    Only the starter can cancel a job.

    Also how many of the system-wide slots are busy -- the reason a job waits -- and
    whether a job waiting for a slot is waiting while one is free, which is what a job
    lost in a worker restart looks like.
    """

    template_name = "labs/synthetic/jobs.html"

    def get(self, request):
        from django.shortcuts import render

        from connect_labs.labs.synthetic.tasks import slot_holders
        from connect_labs.mcp import profile_limits
        from connect_labs.mcp.tools.synthetic import _job_readable_by

        jobs = profile_limits.recent_jobs(request.user)
        mine = {job["task_id"] for job in jobs}
        session_opp_ids = registry.accessible_opp_ids(request)
        others = profile_limits.shared_jobs(
            request.user,
            readable=lambda task_id: task_id not in mine
            and _job_readable_by(request.user, task_id, session_opp_ids=session_opp_ids),
        )
        jobs = sorted(jobs + others, key=lambda r: r["started"], reverse=True)
        holders = slot_holders()
        free = sum(1 for holder in holders if holder is None)
        for job in jobs:
            job["state_words"] = _STATE_WORDS.get(job["state"], job["state"].capitalize())
            job["kind_words"] = _KIND_WORDS.get(job["kind"], job["kind"].replace("_", " ").capitalize() or "Job")
            job["live"] = profile_limits.is_live(job["state"])
            job["mine"] = job["task_id"] in mine
            job["stuck"] = job["state"] == "RETRY" and free > 0
        context = {
            "jobs": jobs,
            "slots": [{"busy": h is not None, "mine": h in mine} for h in holders],
            "free": free,
        }
        return render(request, self.template_name, context)


class CancelSyntheticJobView(LoginRequiredMixin, View):
    """Stop one of your own synthetic jobs. Someone else's id is refused as if it did not exist."""

    def post(self, request, task_id):
        from connect_labs.labs.synthetic.tasks import cancel_job
        from connect_labs.mcp.tools.synthetic import _profile_task_owned_by

        if not _profile_task_owned_by(request.user, task_id):
            raise Http404("No synthetic job of yours with that id.")
        cancel_job(task_id)
        messages.success(request, "Job cancelled. You can start it again whenever you like.")
        return HttpResponseRedirect(reverse("labs:synthetic:jobs"))
