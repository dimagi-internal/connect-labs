"""
Experiment-based Audit Views.

These views use the ExperimentRecord-based data access layer instead of
local Django models. They fetch data dynamically from Connect APIs and
store audit state in ExperimentRecords.

Templates are reused from the existing audit views for consistency.
"""

import csv
import datetime
import json
import logging
import re
from collections import defaultdict
from datetime import timezone as _stdlib_timezone

import httpx
from django.conf import settings
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.cache import cache
from django.db import connection, transaction
from django.http import HttpResponse, JsonResponse
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.utils.decorators import method_decorator
from django.views.generic import DetailView, TemplateView, View
from django_tables2 import SingleTableView

from connect_labs.audit import creation_state
from connect_labs.audit.analysis_config import extract_additional_case_info, extract_images_with_question_ids
from connect_labs.audit.classifier_fail_sync import sync_after_save
from connect_labs.audit.data_access import (
    AuditDataAccess,
    ImageDownloadError,
    filter_audit_sessions,
    mark_audit_creation_cancelled,
    parse_session_id_filter,
)
from connect_labs.audit.image_source import normalize_image_source
from connect_labs.audit.link_helpers import (
    build_connect_visit_url,
    build_hq_form_url,
    image_proxy_path,
    resolve_hq_link_base,
    resolve_org_slug,
)
from connect_labs.audit.models import AI_NOTES_JOIN_SEP, AuditSessionRecord
from connect_labs.audit.tables import AuditTable
from connect_labs.labs import s3_export
from connect_labs.labs.analysis.data_access import get_flw_names_for_opportunity
from connect_labs.labs.analysis.sse_streaming import CeleryTaskStreamView
from connect_labs.labs.context import get_org_data
from connect_labs.labs.integrations.connect.api_client import LabsAPIError
from connect_labs.opportunity.models import VisitValidationStatus
from connect_labs.utils.json_safe import safe_json_for_script
from connect_labs.utils.request_telemetry import emit_handled_exception_metric
from connect_labs.utils.tables import get_validated_page_size

logger = logging.getLogger(__name__)

# Historical audit sessions from the retired "Muac Picture Audit" one-off carry
# per-image ``result`` values of "duplicate" and "fake" -- a split that review
# screen alone could write, removed in #1385 once the product decision behind it
# was withdrawn. Nothing rewrites those stored values, so the shared review
# screen has to READ them: tally_assessment already folds all three of
# duplicate_fake/duplicate/fake into one bucket (audit/models.py), and
# bulk_assessment.html matches the same three so a completed report does not
# render its flagged images as unreviewed. Keep the two in step.
LEGACY_DUPLICATE_FAKE_RESULTS = ("duplicate", "fake")

# Program 217 (CHC - NG - RCT - Aug 2026) runs the daily MUAC AI image audit, where the
# flagged images are the reason the screen gets opened at all -- so its sessions open on
# the "AI Flagged" filter rather than "All". Scoped to one program on purpose: this is
# the shared review screen for EVERY audit workflow, and defaulting globally would open a
# non-AI audit on a filter that hides every image in it. An explicit ?status= always wins.
AI_FLAGGED_DEFAULT_PROGRAM_ID = 217

# Program 60 (Mother Baby Wellness, Solina) checks photos of documents, and its reviewers
# pick what is wrong with a photo from a fixed list, so the same problem is always written
# the same way. (label, what it means). A choice is saved in the photo's ordinary ``notes``,
# as "<label>" or "<label>: <what the reviewer typed>". Other programs keep the free note only.
PHOTO_NOTE_REASONS_BY_PROGRAM = {
    60: (
        ("Not a document", "Photo of an irrelevant object (floor, door, window, tree)"),
        ("Handwritten note / Unofficial document", "Names on blank paper instead of an official document"),
        ("Blank photo", "No visible content"),
        ("Partial document", "Only a portion is visible, with no identifiable name"),
        ("Document page without name", "No mother's or baby's name is visible"),
        ("Irrelevant document", "Does not correspond to the required verification"),
        ("Mother or baby's photo", "Photo of the person instead of the document"),
        ("Blurry / Dark photo", "Unclear due to blur, poor focus or low light"),
    ),
}


def _non_duplicate_ai_label(ai_notes: str) -> str:
    """ai_notes with the duplicate-detector's own label removed, so the
    review UI can show a real classifier verdict (e.g. "MUAC Mismatch") even
    on an image that's ALSO a confirmed duplicate, without the client
    re-implementing this split against hardcoded copies of AI_NOTES_JOIN_SEP
    and DUPLICATE_FLAG_LABEL (a real drift risk: renaming either string
    server-side would silently break a client-side re-parse with no test to
    catch it).
    """
    from connect_labs.audit.duplicate_detection import DUPLICATE_FLAG_LABEL

    labels = [label.strip() for label in (ai_notes or "").split(AI_NOTES_JOIN_SEP) if label.strip()]
    return AI_NOTES_JOIN_SEP.join(label for label in labels if label != DUPLICATE_FLAG_LABEL)


class ExperimentAuditCreateView(LoginRequiredMixin, TemplateView):
    """Audit creation wizard interface (experiment-based)"""

    template_name = "audit/audit_creation_wizard.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = "Create New Audit Session"

        # Pass labs_context to template for pre-selection
        labs_context = getattr(self.request, "labs_context", {})
        context["default_opportunity_id"] = labs_context.get("opportunity_id") or ""
        context["default_program_id"] = labs_context.get("program_id") or ""

        # Pass opportunities from user's org_data (already fetched from opp_org_program API)
        org_data = get_org_data(self.request)
        opportunities = org_data.get("opportunities", [])

        # Map program id -> name so the opportunity table can show the program
        # (each opp carries only its program id; names live on org_data["programs"]).
        programs_by_id = {p.get("id"): p.get("name", "") for p in org_data.get("programs", [])}

        # Filter by program if one is selected in labs_context
        program_id = labs_context.get("program_id")
        if program_id:
            opportunities = [o for o in opportunities if o.get("program") == program_id]

        # Format for template. safe_json_for_script hardens the inline <script>
        # embedding so opp/program names can't break out of the tag.
        context["opportunities_json"] = safe_json_for_script(
            [
                {
                    "id": opp.get("id"),
                    "name": opp.get("name"),
                    "organization_name": opp.get("organization", ""),
                    "program_name": programs_by_id.get(opp.get("program"), ""),
                    "visit_count": opp.get("visit_count", 0),
                    "end_date": opp.get("end_date"),
                    "active": opp.get("is_active", True),
                }
                for opp in opportunities
            ]
        )

        # Visit status choices for the "Visit Type" filter (Step 3)
        context["visit_status_options"] = json.dumps(
            [{"value": value, "label": str(label)} for value, label in VisitValidationStatus.choices]
        )

        # Quick creation URL parameters for pre-filling the wizard
        # These allow other pages to link directly to audit creation with params
        quick_params = {
            "usernames": self.request.GET.get("usernames", ""),  # FLW usernames (comma-separated)
            "user_id": self.request.GET.get("user_id", ""),
            "audit_type": self.request.GET.get("audit_type", ""),  # date_range, last_n_per_flw, etc.
            "granularity": self.request.GET.get("granularity", ""),  # combined, per_opp, per_flw
            "start_date": self.request.GET.get("start_date", ""),
            "end_date": self.request.GET.get("end_date", ""),
            "count": self.request.GET.get("count", ""),  # for last_n types
            "title": self.request.GET.get("title", ""),
            "tag": self.request.GET.get("tag", ""),
            "auto_create": self.request.GET.get("auto_create", ""),  # if 'true', auto-submit
            # Image question paths to pre-select (comma-separated full paths)
            "image_paths": self.request.GET.get("image_paths", ""),
        }
        # Filter out empty values
        quick_params = {k: v for k, v in quick_params.items() if v}
        # From request.GET — safe_json_for_script prevents a </script> breakout.
        context["quick_params"] = safe_json_for_script(quick_params)

        return context


class ExperimentAuditListView(LoginRequiredMixin, SingleTableView):
    """List all experiment-based audit sessions"""

    model = AuditSessionRecord
    table_class = AuditTable
    template_name = "audit/audit_session_list.html"
    paginate_by = 20

    def get_paginate_by(self, table_data):
        # Respect the "Rows per page" selector (base_table.html writes ?page_size=
        # to the URL) instead of always paginating at the hardcoded default.
        return get_validated_page_size(self.request)

    def get_queryset(self):
        # Check if required context is present (program or opportunity)
        labs_context = getattr(self.request, "labs_context", {})
        if not labs_context.get("opportunity_id") and not labs_context.get("program_id"):
            # No program or opportunity selected, return empty list
            self._all_sessions = []
            self._flw_display_names = {}
            return []

        sessions, flw_display_names = self._load_session_list(labs_context)

        self._all_sessions = sessions
        self._flw_display_names = flw_display_names

        filtered = self._apply_filters(sessions)
        # Sort by id descending (higher IDs are more recent)
        return sorted(filtered, key=lambda x: x.id, reverse=True)

    # The list is paginated, sorted and filtered in Python over EVERY session in
    # scope, because the production API can neither page nor project fields. So
    # each page used to re-download every session -- visit_images included, the
    # bulk of each record -- and hold it all in the worker. On 2026-10-13 a curl
    # crawl paging /audit/?page=N past the end (~770 req/min, 623 sessions per
    # page) coincided with 18 web-worker OOM kills (#2512).
    #
    # Pages after the first now read a slim projection of the list cached for
    # SESSION_LIST_CACHE_TTL. Page 1 always refetches, so landing on the list
    # after creating, completing or deleting an audit is never stale; only
    # paging within a minute of that reuses the snapshot. The key is per user
    # AND per scope: the cached set is exactly what that caller's own token
    # returned, so it never widens anyone's access. Filtering stays in Python
    # over the projection, so changing a filter does not refetch either.
    SESSION_LIST_CACHE_TTL = 60

    def _session_list_cache_key(self, labs_context):
        from connect_labs.labs.integrations.connect.oauth import access_generation

        return "audit:session_list:v1:{}:{}:{}:{}".format(
            self.request.user.pk,
            access_generation(getattr(self.request.user, "username", "") or ""),
            labs_context.get("opportunity_id") or "",
            labs_context.get("program_id") or "",
        )

    def _wants_fresh_list(self):
        return self.request.GET.get("page", "1").strip() in ("", "1")

    def _load_session_list(self, labs_context):
        key = self._session_list_cache_key(labs_context)
        if not self._wants_fresh_list():
            cached = cache.get(key)
            if cached is not None:
                return [AuditSessionRecord(row) for row in cached["rows"]], cached["flw_display_names"]

        # Get AuditSessionRecords from API (returns list, not QuerySet)
        data_access = AuditDataAccess(request=self.request)
        try:
            sessions = data_access.get_audit_sessions()

            # Resolve FLW usernames to display names (per opportunity present in
            # the results) so the FLW filter dropdown doesn't show raw connect IDs.
            flw_display_names = {}
            for opp_id in {s.opportunity_id for s in sessions if s.opportunity_id}:
                try:
                    flw_display_names.update(data_access.get_flw_names(opp_id))
                except Exception:
                    logger.warning("Could not fetch FLW names for opp %s", opp_id, exc_info=True)
        finally:
            data_access.close()

        rows = [_slim_session_list_row(s) for s in sessions]
        cache.set(key, {"rows": rows, "flw_display_names": flw_display_names}, self.SESSION_LIST_CACHE_TTL)
        # Serve the slim rows on page 1 too, so every page renders from the same
        # shape and the full records can be freed before the table renders.
        return [AuditSessionRecord(row) for row in rows], flw_display_names

    def _apply_filters(self, sessions):
        """Filter sessions by the opportunity / FLW / audit-completion-date query params."""
        opportunity_id = self.request.GET.get("filter_opportunity_id", "").strip()
        flw_username = self.request.GET.get("filter_flw", "").strip()
        date_from_raw = self.request.GET.get("date_from", "").strip()
        date_to_raw = self.request.GET.get("date_to", "").strip()

        if opportunity_id:
            sessions = [s for s in sessions if str(s.opportunity_id) == opportunity_id]

        if flw_username:
            sessions = [s for s in sessions if s.flw_username == flw_username]

        if date_from_raw or date_to_raw:
            date_from = self._parse_filter_date(date_from_raw)
            date_to = self._parse_filter_date(date_to_raw)

            def in_range(session):
                completed = session.completed_at
                if not completed:
                    return False
                completed_date = (
                    timezone.localtime(completed).date() if timezone.is_aware(completed) else completed.date()
                )
                if date_from and completed_date < date_from:
                    return False
                if date_to and completed_date > date_to:
                    return False
                return True

            sessions = [s for s in sessions if in_range(s)]

        return sessions

    @staticmethod
    def _parse_filter_date(raw):
        if not raw:
            return None
        try:
            return datetime.date.fromisoformat(raw)
        except ValueError:
            return None

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)

        # Check if required context is present (program or opportunity)
        labs_context = getattr(self.request, "labs_context", {})
        context["has_context"] = bool(labs_context.get("opportunity_id") or labs_context.get("program_id"))

        # Filter bar options, computed from the unfiltered session set so choosing
        # one filter doesn't remove the others' options.
        all_sessions = getattr(self, "_all_sessions", [])
        flw_display_names = getattr(self, "_flw_display_names", {})

        opportunities = {}
        flws = {}
        for session in all_sessions:
            if session.opportunity_id:
                opportunities[session.opportunity_id] = (
                    session.opportunity_name or f"Opportunity #{session.opportunity_id}"
                )
            if session.flw_username:
                flws[session.flw_username] = flw_display_names.get(session.flw_username, session.flw_username)

        context["filter_opportunities"] = sorted(opportunities.items(), key=lambda pair: pair[1].lower())
        context["filter_flws"] = sorted(flws.items(), key=lambda pair: pair[1].lower())
        context["selected_opportunity_id"] = self.request.GET.get("filter_opportunity_id", "")
        context["selected_flw"] = self.request.GET.get("filter_flw", "")
        context["selected_date_from"] = self.request.GET.get("date_from", "")
        context["selected_date_to"] = self.request.GET.get("date_to", "")

        # Check for Connect OAuth token (lives in session.labs_oauth, populated at login).
        labs_oauth = self.request.session.get("labs_oauth", {})
        context["has_connect_token"] = bool(labs_oauth.get("access_token"))
        if labs_oauth.get("expires_at"):
            import datetime

            from django.utils import timezone

            context["token_expires_at"] = datetime.datetime.fromtimestamp(
                labs_oauth["expires_at"], tz=timezone.get_current_timezone()
            )
        else:
            context["token_expires_at"] = None

        return context


_SESSION_LIST_DATA_KEYS = (
    "title",
    "tag",
    "description",
    "status",
    "overall_result",
    "completed_at",
    "opportunity_id",
    "opportunity_name",
    "visit_ids",
)


def _slim_session_list_row(session: AuditSessionRecord) -> dict:
    """The api_data for an AuditSessionRecord carrying only what the list renders.

    ``visit_images`` -- the per-visit image and assessment lists that make up
    most of a session's size -- is reduced to the FLW usernames, in first-seen
    order. That is all the list reads from it: ``flw_username`` takes the first
    one and the row's Tasks link wants the distinct set, and both read the same
    from one synthetic visit holding one stub image per username.
    """
    usernames = {}
    for images in session.data.get("visit_images", {}).values():
        for image in images:
            if image.get("username"):
                usernames.setdefault(image["username"], None)
    data = {key: session.data[key] for key in _SESSION_LIST_DATA_KEYS if key in session.data}
    data["visit_images"] = {"_list": [{"username": u} for u in usernames]} if usernames else {}
    return {
        "id": session.id,
        "experiment": session.experiment,
        "type": session.type,
        "data": data,
        "username": session.username,
        # The STORAGE scope, which the constructor routes to storage_opportunity_id;
        # the audit subject rides along in data["opportunity_id"].
        "opportunity_id": session.storage_opportunity_id,
        "organization_id": session.organization_id,
        "program_id": session.program_id,
        "labs_record_id": session.labs_record_id,
        "public": session.public,
    }


class ExperimentBulkAssessmentView(LoginRequiredMixin, DetailView):
    """Bulk assessment interface for experiment-based audit sessions."""

    model = AuditSessionRecord
    template_name = "audit/bulk_assessment.html"
    context_object_name = "session"

    def get_object(self, queryset=None):
        """Fetch session from API instead of using Django ORM."""
        session_id = self.kwargs.get("pk")
        data_access = AuditDataAccess(request=self.request)
        try:
            # Try to find the session across all opportunities the user has access to
            session = data_access.get_audit_session(session_id)
            if not session:
                from django.http import Http404

                raise Http404(f"Session {session_id} not found")
            return session
        finally:
            data_access.close()

    def get_context_data(self, **kwargs):
        from django.conf import settings

        context = super().get_context_data(**kwargs)
        question_filter = self.request.GET.get("question_id", "").strip()
        # Distinguish "no ?status= in the URL" from an explicit "?status=all": the former
        # takes the program's default (resolved below), the latter is a reviewer asking for
        # everything on purpose and must not be overridden.
        requested_status = self.request.GET.get("status", "").strip().lower()

        session = context["session"]
        opportunity_id = session.opportunity_id

        # Look up org_slug from user's OAuth data (opportunities list)
        # Each opportunity in session org data has an "organization" field with the org slug
        org_slug = ""
        program_id = None
        if opportunity_id:
            org_data = get_org_data(self.request)
            opportunities = org_data.get("opportunities", [])
            for opp in opportunities:
                if opp.get("id") == opportunity_id:
                    org_slug = opp.get("organization", "")
                    program_id = opp.get("program")
                    break

        default_status = "ai_flagged" if program_id == AI_FLAGGED_DEFAULT_PROGRAM_ID else "all"
        status_filter = requested_status or default_status

        context.update(
            {
                "selected_question_id": question_filter,
                "selected_status": status_filter,
                "default_status": default_status,
                "bulk_data_url": reverse("audit:bulk_assessment_data", kwargs={"session_id": session.pk}),
                "org_slug": org_slug,
                "opportunity_id": opportunity_id,
                "connect_url": settings.CONNECT_PRODUCTION_URL,
                "workflow_run_id": session.workflow_run_id,
                # The run that launched this page may be PROGRAM-owned while the page
                # itself is opportunity-scoped (?opportunity_id=<n> pins the ambient
                # scope). The production API exact-matches scope, so every
                # /labs/workflow/api/run/<id>/ call from here 404s on such a run --
                # silently, because all three call sites swallow it, which cost the
                # completion write-back and the persisted flw_tasks. This opportunity
                # belongs to exactly one program and it is already resolved above, so
                # hand it back as a fallback scope (see workflow.views._run_program_hint).
                "owning_program_id": program_id,
                "pass_threshold": self.request.GET.get("threshold", "80"),
                "photo_note_reasons": [
                    {"label": label, "help": help_text}
                    for label, help_text in PHOTO_NOTE_REASONS_BY_PROGRAM.get(program_id, ())
                ],
                # The review screen renders a stored "duplicate" or "fake" as
                # Duplicate/Fake rather than as unreviewed -- see
                # LEGACY_DUPLICATE_FAKE_RESULTS above.
                "legacy_duplicate_fake_results": safe_json_for_script(list(LEGACY_DUPLICATE_FAKE_RESULTS)),
                # Non-empty only when this session's duplicate detection partially
                # failed/skipped -- rendered as a banner at the top of the page.
                "duplicate_detection_note": (session.data.get("duplicate_detection_summary") or {}).get("note", ""),
            }
        )

        return context


def _session_opportunity_hint(request) -> int | None:
    """The storage opportunity the client already knows this session lives in.

    Locating a session by id costs a request per candidate scope, because the
    export API authorizes on whichever scope it is handed and has no scope-free
    by-id endpoint. The bulk page has already resolved that opportunity in order
    to render at all, so every subsequent call from that page can hand it back
    instead of making the server rediscover it.

    This matters most for the case that has no cheap rung otherwise: a
    program-scoped caller. The ambient-scope rung is an *opportunity* scope, so
    a DAO scoped to a program misses it by construction and pays the full sweep
    of every opportunity it can see — on every save, every autosave, every
    reload. See #1169.

    Untrusted by construction: it is a hint, not an authorization. The fetch
    still goes out with the caller's own token and the server still runs its
    per-user check, so a wrong value costs one request and a forged one buys
    nothing. Anything unparseable is simply dropped.
    """
    raw = request.POST.get("storage_opportunity_id") or request.GET.get("storage_opportunity_id")
    try:
        return int(raw) if raw else None
    except (TypeError, ValueError):
        return None


class ExperimentSaveAuditView(LoginRequiredMixin, View):
    """Save audit progress without completing"""

    def post(self, request, session_id):
        try:
            # Initialize data access
            data_access = AuditDataAccess(request=request)

            try:
                # Get session
                session = data_access.get_audit_session(session_id, opportunity_id=_session_opportunity_hint(request))
                if not session:
                    return JsonResponse({"error": "Session not found"}, status=404)

                # A completed audit's verdicts must not change through this
                # endpoint. It does not set status, so without this a completed
                # session keeps that status while visit_results are replaced
                # wholesale below -- and the page's read-only-ness was enforced
                # only in the browser (bulk_assessment.html's isReadOnly), so a
                # stale tab, a replayed POST or a future client change would be
                # accepted silently by the server.
                #
                # This used to carry ONE exception -- the "Muac Picture Audit"
                # workflow left completed sessions editable on purpose, so the
                # server ran the same workflow-run probe the template did and
                # skipped the 409 for it. #1385 withdrew that product decision,
                # which makes the rule unconditional: a completed session is
                # read-only for everyone, with no lookup to pay for and no
                # fail-closed edge case to reason about.
                if session.status == "completed":
                    return JsonResponse(
                        {"error": "This audit is completed. Reopen it before making further changes."},
                        status=409,
                    )

                # Get visit_results from frontend
                visit_results_json = request.POST.get("visit_results")
                if visit_results_json:
                    try:
                        visit_results = json.loads(visit_results_json)
                        session.data["visit_results"] = visit_results
                        # This used to re-date a completed session here, because
                        # an audit's conclusions ARE its content: one whose
                        # verdicts changed today was not meaningfully "completed"
                        # on the original date, and the review screen renders that
                        # date beside those verdicts ("Audited in a prior session
                        # on <date>"). That stamp is gone with #1385, not because
                        # the reasoning changed but because the branch became
                        # unreachable -- the guard above now returns 409 for
                        # exactly `status == "completed"`, with no carve-out left
                        # to slip through it.
                        #
                        # The invariant it protected still holds by a different
                        # route: the only way to change a completed audit is to
                        # Reopen it, and that clears completed_at to None and
                        # drops the session back to in_progress, so completing it
                        # again stamps a current date. A verdict can no longer be
                        # edited under a stale completion date.
                        #
                        # Do NOT reintroduce a separate last_edited_at. It was
                        # tried and removed: the original completion time is
                        # already preserved in the HIPAA audit trail (update_record
                        # is @_audited(UPDATE)) with the whole sequence rather than
                        # just the first value, and two timestamps meant the live
                        # index and the projection ordered verdicts on DIFFERENT
                        # ones and could pick different winners for the same image.
                    except json.JSONDecodeError as e:
                        return JsonResponse({"error": f"Invalid JSON: {e}"}, status=400)

                # Session-level notes live on the same page as the image grid, so a
                # progress save has to persist them too. They used to be read only by
                # the completion endpoint, which meant editing the Notes box and
                # hitting Save Progress silently discarded the change until the audit
                # was completed. Keyed on presence rather than truthiness, so a caller
                # that doesn't manage notes can't blank them, and clearing a note works.
                for field in ("notes", "kpi_notes"):
                    if field in request.POST:
                        session.data[field] = request.POST.get(field, "")

                # Save session (keeps status as in_progress)
                session = data_access.save_audit_session(session)
                sync_after_save(session, request, data_access)

                # Calculate updated progress
                progress_stats = session.get_progress_stats()

                return JsonResponse(
                    {
                        "success": True,
                        "progress_percentage": progress_stats["percentage"],
                        "assessed_count": progress_stats["assessed"],
                        "total_assessments": progress_stats["total"],
                    }
                )

            finally:
                data_access.close()

        except LabsAPIError as e:
            # Connect REFUSED the write (e.g. 403). That is not a labs fault, and
            # reporting it as one was how a single tab's autosave loop paged
            # labs-jj-alb-target-5xx-high (#2575). Pass the 4xx through so the
            # page can stop retrying and tell the auditor their work is unsaved.
            if e.status_code is not None and 400 <= e.status_code < 500:
                logger.warning(
                    "Audit save for session %s refused upstream (%s): %s",
                    session_id,
                    e.status_code,
                    (e.body or "")[:300],
                )
                return JsonResponse(
                    {
                        "error": (
                            f"Connect refused to save this audit (HTTP {e.status_code}). "
                            "Your latest changes are NOT saved. Keep this tab open and "
                            "contact the labs team."
                        ),
                        "upstream_status": e.status_code,
                    },
                    status=e.status_code,
                )
            logger.exception("Failed to save audit session")
            return JsonResponse({"error": "An internal error occurred"}, status=500)
        except Exception:
            logger.exception("Failed to load audit session data")
            return JsonResponse({"error": "An internal error occurred"}, status=500)


class ExperimentAuditDeleteView(LoginRequiredMixin, View):
    """Delete an experiment-based audit session"""

    def post(self, request, session_id):
        try:
            # Initialize data access
            data_access = AuditDataAccess(request=request)

            try:
                # Get session (confirms it exists and the user's OAuth scope can see it
                # before we attempt the delete)
                session = data_access.get_audit_session(session_id, opportunity_id=_session_opportunity_hint(request))
                if not session:
                    return JsonResponse({"error": "Session not found"}, status=404)

                if not data_access.delete_audit_session(session_id):
                    return JsonResponse({"error": "Failed to delete session"}, status=500)

                return JsonResponse({"success": True})

            finally:
                data_access.close()

        except Exception:
            logger.exception("Failed to delete audit session")
            return JsonResponse({"error": "An internal error occurred"}, status=500)


# SnapshotBuildError codes meaning "this run's workflow has no completion contract"
# (an action-shaped run): such a run is completed with an empty snapshot. Every
# other code means the contract exists but its snapshot could not be built now.
_NO_COMPLETION_CONTRACT = frozenset({"no_definition_id", "no_contract", "unknown_template", "template_not_saved_runs"})


class ExperimentAuditCompleteView(LoginRequiredMixin, View):
    """Complete an experiment-based audit session"""

    def post(self, request, session_id):
        try:
            # Initialize data access
            data_access = AuditDataAccess(request=request)

            try:
                # Get session
                session = data_access.get_audit_session(session_id, opportunity_id=_session_opportunity_hint(request))
                if not session:
                    return JsonResponse({"error": "Session not found"}, status=404)

                # Guard against a duplicate submission (e.g. the same audit open in two
                # tabs, both completing it) racing to complete an already-completed
                # session — fail fast with a clear message instead of attempting a
                # second write that the underlying API may reject.
                if session.status == "completed":
                    return JsonResponse(
                        {"error": "This audit has already been saved. Refresh the page to see the updated audit."},
                        status=409,
                    )

                # Get visit_results from frontend
                visit_results_json = request.POST.get("visit_results")
                if visit_results_json:
                    try:
                        visit_results = json.loads(visit_results_json)
                        session.data["visit_results"] = visit_results
                    except json.JSONDecodeError as e:
                        return JsonResponse({"error": f"Invalid JSON: {e}"}, status=400)

                overall_result = request.POST.get("overall_result")
                notes = request.POST.get("notes", "")
                kpi_notes = request.POST.get("kpi_notes", "")

                if overall_result not in ["pass", "fail"]:
                    return JsonResponse({"error": "Invalid overall result"}, status=400)

                # Complete session
                session = data_access.complete_audit_session(
                    session=session, overall_result=overall_result, notes=notes, kpi_notes=kpi_notes
                )
                session.data["completed_at"] = timezone.now().isoformat()
                session = data_access.save_audit_session(session)
                s3_export.upsert_audit_session(session)
                sync_after_save(session, request, data_access)

                # If this session belongs to a workflow run, complete the run
                # once ALL of its linked sessions are completed. The run's
                # status is otherwise never written to "completed" (the
                # bulk_image_audit completion path routes status through the
                # state endpoint, which strips it), leaving the run stuck at
                # "In Progress" on the workflow list.
                self._maybe_complete_workflow_run(request, data_access, session)

                return JsonResponse({"success": True})

            finally:
                data_access.close()

        except Exception as e:
            logger.exception("Failed to complete audit session")
            return JsonResponse({"error": f"An internal error occurred: {e}"}, status=500)

    def _maybe_complete_workflow_run(self, request, data_access, session):
        """Complete the linked workflow run once all its sessions are done.

        Finalised the way the run page's own completion (``complete_run_api``)
        does it: the snapshot comes from the workflow's completion contract --
        for weekly_dual_track_audit, the build_snapshot hook that freezes
        ``audit_summary`` -- and the cohort auto-publish and per-opportunity
        hand-down are queued after. Completing with ``snapshot={}`` regardless
        froze such runs with no summary, and the run page cannot redo it: a
        completed run is terminal.

        A run whose workflow declares NO completion contract (action-shaped
        runs such as bulk_image_audit) still completes with an empty snapshot,
        as before. Any other build failure -- the hook's gate, an unreadable
        definition, a cold cache -- leaves the run in progress for the run
        page to finish: an empty snapshot on a completed run is unrecoverable,
        an open run is not.

        Every session completion also writes the run's run-level figures
        (``run_level_audit_state``, plus ``phase``/``completion`` once the last
        session is done) BEFORE any completion. The review page used to write
        them itself, after this request returned: from one session's numbers,
        and -- for the last session -- onto a run this request had already
        completed, where the write was refused and lost.

        Best-effort: any failure here is logged and swallowed so it never
        breaks the (already-successful) session completion.
        """
        from connect_labs.audit.data_access import all_sessions_completed, run_level_audit_state
        from connect_labs.workflow.data_access import WorkflowDataAccess
        from connect_labs.workflow.snapshot_runtime import SnapshotBuildError, build_snapshot_for_run

        run_id = getattr(session, "labs_record_id", None)
        if not run_id:
            return
        try:
            # This page's ambient scope is an opportunity, which cannot see a
            # PROGRAM-owned run; the page hands the owning program back as a hint,
            # as its state writes always did (see test_workflow_run_program_scope).
            raw_hint = str(request.POST.get("owning_program_id") or "")
            program_hint = int(raw_hint) if raw_hint.isdigit() else None
            workflow_data_access = WorkflowDataAccess(request=request)
            try:
                run = workflow_data_access.get_run(run_id, program_hint=program_hint)
                if run is None or run.is_completed:
                    return
                if run.program_id and not workflow_data_access.program_id:
                    # Program-owned: its definition is only readable program-scoped.
                    workflow_data_access.close()
                    workflow_data_access = WorkflowDataAccess(request=request, program_id=run.program_id)
                sessions = self._run_sessions(request, data_access, workflow_data_access, run)
                if not sessions:
                    return
                done = all_sessions_completed(sessions)
                run_state = run_level_audit_state(sessions)
                if done:
                    run_state["phase"] = "completed"
                    run_state["completion"] = {"completed_at": timezone.now().isoformat()}
                # complete_run below writes the run as given, so hand it the updated one.
                run = workflow_data_access.update_run_state(run_id, run_state, run=run) or run
                if not done:
                    return
                built = None
                try:
                    built = build_snapshot_for_run(
                        workflow_data_access,
                        run,
                        request=request,
                        program_id=getattr(workflow_data_access, "program_id", None),
                    )
                except SnapshotBuildError as e:
                    if e.code not in _NO_COMPLETION_CONTRACT:
                        logger.info("Workflow run %s left in progress: snapshot not built (%s)", run_id, e.message)
                        return
                except ValueError as e:
                    # A build_snapshot hook's gate (e.g. audits still open in another
                    # opportunity of a multi-opp run).
                    logger.info("Workflow run %s left in progress: %s", run_id, e)
                    return

                completed = workflow_data_access.complete_run(run_id, built["payload"] if built else {}, run=run)
                if completed is None or built is None:
                    return
                # Same post-completion steps as complete_run_api.
                from connect_labs.benchmarks.tasks import queue_auto_publish
                from connect_labs.workflow.hand_down import queue_hand_down

                queue_auto_publish(workflow_data_access, workflow_id=run.definition_id, run_id=run_id)
                from connect_labs.audit_reviews.tasks import queue_sync_after_save

                queue_sync_after_save(workflow_data_access, workflow_id=run.definition_id)
                queue_hand_down(
                    workflow_data_access,
                    workflow_id=run.definition_id,
                    run_id=run_id,
                    template_type=built["contract"].get("template_key")
                    or getattr(built["definition"], "template_type", None),
                )
            finally:
                workflow_data_access.close()
        except Exception:
            logger.warning("Failed to complete workflow run %s after session completion", run_id, exc_info=True)

    @staticmethod
    def _run_sessions(request, data_access, workflow_data_access, run):
        """Every audit session linked to ``run``.

        A multi-opp run's sessions are filed per opportunity and an opp-scoped
        read sees only its own, so those are read once per opportunity the run
        spans; reading only the ambient scope both under-counted the run-level
        figures and could see "every session done" while another opportunity's
        were still open. A single-opp run keeps the ambient read. A failed read
        raises (nothing is written, nothing completes).
        """
        from connect_labs.workflow.templates import resolve_snapshot_opp_scope

        definition = workflow_data_access.get_definition(run.definition_id) if run.definition_id else None
        opp_ids = resolve_snapshot_opp_scope(run, definition)[1] if definition else []
        if len(opp_ids) <= 1:
            return data_access.get_sessions_by_workflow_run(run.id)
        sessions = []
        for opp_id in dict.fromkeys(opp_ids):
            opp_access = AuditDataAccess(request=request, opportunity_id=opp_id)
            try:
                sessions.extend(opp_access.get_sessions_by_workflow_run(run.id))
            finally:
                opp_access.close()
        return sessions


class ExperimentAuditUncompleteView(LoginRequiredMixin, View):
    """Reopen a completed experiment-based audit session."""

    def post(self, request, session_id):
        data_access = AuditDataAccess(request=request)
        try:
            session = data_access.get_audit_session(session_id, opportunity_id=_session_opportunity_hint(request))
            if not session:
                return JsonResponse({"error": "Session not found"}, status=404)

            session.data["status"] = "in_progress"
            session.data["completed_at"] = None

            # Reopening RETRACTS every verdict this session contributed, and the
            # older session's verdict for those images must come back -- which is
            # why the projection stores one row per (session, image). The
            # withdrawal happens inside save_audit_session, so every writer gets
            # it, not just this view.
            session = data_access.save_audit_session(session)
            return JsonResponse({"success": True})

        except Exception:
            logger.exception("Failed to uncomplete audit session")
            return JsonResponse({"error": "An internal error occurred"}, status=500)
        finally:
            data_access.close()


class ExperimentApplyAssessmentResultsView(LoginRequiredMixin, View):
    """Apply image assessment outcomes to visit-level results."""

    def post(self, request, session_id):
        data_access = AuditDataAccess(request=request)
        try:
            session = data_access.get_audit_session(session_id, opportunity_id=_session_opportunity_hint(request))
            if not session:
                return JsonResponse({"error": "Session not found"}, status=404)

            opportunity_id = session.opportunity_id
            updated_count = 0
            visits_passed = 0
            visits_failed = 0

            for visit_id in session.visit_ids or []:
                assessments = session.get_assessments(visit_id)
                if not assessments:
                    continue

                has_failure = any(a.get("result") == "fail" for a in assessments.values())
                all_assessed = all(a.get("result") in {"pass", "fail"} for a in assessments.values())

                visit_result = session.get_visit_result(visit_id) or {}
                current_result = visit_result.get("result")

                new_result = None
                if has_failure:
                    new_result = "fail"
                    visits_failed += 1
                elif all_assessed:
                    new_result = "pass"
                    visits_passed += 1

                if new_result and new_result != current_result:
                    visit_data = data_access.get_visit_data(visit_id, opportunity_id=opportunity_id)
                    if not visit_data:
                        continue

                    session.set_visit_result(
                        visit_id=visit_id,
                        xform_id=visit_data.get("xform_id", ""),
                        result=new_result,
                        notes=visit_result.get("notes", ""),
                        user_id=visit_data.get("user_id", 0),
                        opportunity_id=visit_data.get("opportunity_id", opportunity_id),
                    )
                    updated_count += 1

            session = data_access.save_audit_session(session)

            return JsonResponse(
                {
                    "success": True,
                    "updated_count": updated_count,
                    "visits_passed": visits_passed,
                    "visits_failed": visits_failed,
                }
            )

        except Exception:
            logger.exception("Failed to apply assessment results")
            return JsonResponse({"error": "An internal error occurred"}, status=500)
        finally:
            data_access.close()


class ExperimentBulkAssessmentDataView(LoginRequiredMixin, View):
    """Return bulk assessment data asynchronously."""

    def get(self, request, session_id):
        data_access = AuditDataAccess(request=request)
        try:
            session = data_access.get_audit_session(session_id, opportunity_id=_session_opportunity_hint(request))
            if not session:
                return JsonResponse({"error": "Session not found"}, status=404)

            visit_ids = session.visit_ids or []
            opportunity_id = session.opportunity_id
            primary_opportunity = ""
            earliest_visit = None
            latest_visit = None

            if opportunity_id:
                try:
                    opportunity_details = data_access.get_opportunity_details(opportunity_id)
                    primary_opportunity = opportunity_details.get("name") if opportunity_details else ""
                except Exception:
                    pass

            question_ids = set()
            all_assessments: list[dict] = []
            bulk_primary_username = ""
            assessment_counter = 0  # Counter to ensure unique IDs even for duplicate visits
            # Sessions created before additional_case_info was captured in visit_images
            # have none stored; collect those visit_ids so we can backfill below.
            visits_missing_case_info: set[int] = set()

            # Build image filter from session's stored related_fields (for display-time filtering
            # of sessions created before storage-level filtering was applied)
            session_related_fields = session.data.get("related_fields", [])
            image_filter_paths = {r.get("image_path", "") for r in session_related_fields if r.get("filter_by_image")}

            # Fetch FLW display names for the opportunity
            flw_names = {}
            try:
                flw_names = data_access.get_flw_names(opportunity_id)
            except Exception:
                pass

            # Ask only about THIS session's images. The pairs are already on the
            # session, so the whole-opportunity index this used to build was pure
            # overhead: production opp 2154 carries 17,653 verdict rows across 712
            # sessions, materialised on every load to answer ~25 lookups, and it
            # grew with every completed audit rather than with the page.
            stored_visit_images = session.data.get("visit_images", {})
            prior_pairs = [
                (visit_id, img.get("blob_id"))
                for visit_id in visit_ids
                for img in stored_visit_images.get(str(visit_id), [])
                if img.get("blob_id")
            ]

            prior_audit_index = {}
            try:
                prior_audit_index = data_access.get_prior_audited_images_for(
                    opportunity_id, prior_pairs, exclude_session_id=session_id
                )
            except Exception:
                logger.warning("Failed to build prior-audit index for opp %s", opportunity_id, exc_info=True)

            def prior_fields(visit_id, blob_id):
                entry = prior_audit_index.get(f"{visit_id}:{blob_id}")
                if not entry:
                    return {"prior_audited": False, "prior_result": "", "prior_session_date": ""}
                raw = entry.get("completed_at") or ""
                return {
                    "prior_audited": True,
                    "prior_result": entry.get("result") or "",
                    "prior_session_date": raw[:10],
                }

            # Use stored visit_images data - no need to fetch visits again!
            for visit_id in visit_ids:
                assessments_map = session.get_assessments(visit_id)
                seen_blob_ids = set()

                # Get images from stored session data (includes question_id, username, visit_date, entity_name)
                images_metadata = session.data.get("visit_images", {}).get(str(visit_id), [])
                if image_filter_paths:
                    images_metadata = [img for img in images_metadata if img.get("question_id") in image_filter_paths]

                if not images_metadata:
                    continue

                # Get visit-level data from first image (all images have same visit data)
                first_image = images_metadata[0]
                username = first_image.get("username", "")
                if not bulk_primary_username and username:
                    bulk_primary_username = username

                visit_date_raw = first_image.get("visit_date", "")
                visit_date_dt = parse_datetime(visit_date_raw) if visit_date_raw else None
                if visit_date_dt and timezone.is_naive(visit_date_dt):
                    # django.utils.timezone.utc was removed in Django 5; use stdlib's
                    # datetime.timezone.utc instead.
                    visit_date_dt = timezone.make_aware(visit_date_dt, _stdlib_timezone.utc)
                visit_date_local = timezone.localtime(visit_date_dt) if visit_date_dt else None
                visit_date_display = visit_date_local.strftime("%b %d, %H:%M") if visit_date_local else ""
                visit_date_sort = visit_date_local.isoformat() if visit_date_local else ""

                if visit_date_local:
                    if earliest_visit is None or visit_date_local < earliest_visit:
                        earliest_visit = visit_date_local
                    if latest_visit is None or visit_date_local > latest_visit:
                        latest_visit = visit_date_local

                entity_name = first_image.get("entity_name", "No Entity")
                child_name = first_image.get("child_name", "")
                childs_dob = first_image.get("childs_dob", "")
                household_name = first_image.get("household_name", "")
                if not (child_name or childs_dob or household_name):
                    visits_missing_case_info.add(visit_id)

                # Convert to dict for easy lookup
                blob_metadata = {
                    img["blob_id"]: {
                        "question_id": img["question_id"],
                        "filename": img["name"],
                        "related_fields": img.get("related_fields", []),
                        "image": img,
                    }
                    for img in images_metadata
                }

                def build_image_url(blob_id: str) -> str:
                    return image_proxy_path(opportunity_id, blob_id, blob_metadata.get(blob_id, {}).get("image"))

                for blob_id, metadata in blob_metadata.items():
                    question_id = metadata.get("question_id") or ""
                    question_ids.add(question_id)
                    assessment_data = assessments_map.get(blob_id, {})
                    result_value = assessment_data.get("result") or ""
                    status_value = (
                        result_value
                        if result_value in {"pass", "fail", "duplicate_fake", "duplicate", "fake"}
                        else "pending"
                    )

                    # Use counter to ensure unique IDs even if same visit appears multiple times
                    assessment_counter += 1
                    assessment_id = str(assessment_counter) + ":" + str(visit_id) + ":" + str(blob_id)
                    all_assessments.append(
                        {
                            **prior_fields(visit_id, blob_id),
                            "id": assessment_id,
                            "visit_id": visit_id,
                            "blob_id": blob_id,
                            "question_id": question_id,
                            "filename": metadata.get("filename") or "",
                            "result": result_value,
                            "notes": assessment_data.get("notes", ""),
                            "status": status_value,
                            "image_url": build_image_url(blob_id),
                            "visit_date": visit_date_display,
                            "visit_date_sort": visit_date_sort,
                            "entity_name": entity_name,
                            "child_name": child_name,
                            "childs_dob": childs_dob,
                            "household_name": household_name,
                            "username": username,
                            "flw_name": flw_names.get(username, username),
                            "opportunity_id": opportunity_id,
                            "related_fields": metadata.get("related_fields", []),
                            "ai_result": assessment_data.get("ai_result", ""),
                            "ai_notes": assessment_data.get("ai_notes", ""),
                            "non_duplicate_ai_label": _non_duplicate_ai_label(assessment_data.get("ai_notes", "")),
                            "ai_confidence": assessment_data.get("ai_confidence"),
                            "duplicate_group": assessment_data.get("duplicate_group"),
                            "duplicate_of_visit_ids": assessment_data.get("duplicate_of_visit_ids"),
                        }
                    )
                    seen_blob_ids.add(blob_id)

                for blob_id, assessment_data in assessments_map.items():
                    if blob_id in seen_blob_ids:
                        continue
                    question_id = assessment_data.get("question_id") or ""
                    question_ids.add(question_id)
                    result_value = assessment_data.get("result") or ""
                    status_value = (
                        result_value
                        if result_value in {"pass", "fail", "duplicate_fake", "duplicate", "fake"}
                        else "pending"
                    )

                    # Use counter to ensure unique IDs
                    assessment_counter += 1
                    assessment_id = str(assessment_counter) + ":" + str(visit_id) + ":" + str(blob_id)
                    all_assessments.append(
                        {
                            **prior_fields(visit_id, blob_id),
                            "id": assessment_id,
                            "visit_id": visit_id,
                            "blob_id": blob_id,
                            "question_id": question_id,
                            "filename": "",
                            "result": result_value,
                            "notes": assessment_data.get("notes", ""),
                            "status": status_value,
                            "image_url": build_image_url(blob_id),
                            "visit_date": visit_date_display,
                            "visit_date_sort": visit_date_sort,
                            "entity_name": entity_name,
                            "child_name": child_name,
                            "childs_dob": childs_dob,
                            "household_name": household_name,
                            "username": username,
                            "flw_name": flw_names.get(username, username),
                            "opportunity_id": opportunity_id,
                            "ai_result": assessment_data.get("ai_result", ""),
                            "ai_notes": assessment_data.get("ai_notes", ""),
                            "non_duplicate_ai_label": _non_duplicate_ai_label(assessment_data.get("ai_notes", "")),
                            "ai_confidence": assessment_data.get("ai_confidence"),
                            "duplicate_group": assessment_data.get("duplicate_group"),
                            "duplicate_of_visit_ids": assessment_data.get("duplicate_of_visit_ids"),
                        }
                    )

            # Backfill child_name/childs_dob/household_name for audit sessions created
            # before additional_case_info was captured in visit_images. Unlike entity_id
            # (a base RawVisitCache column), these live inside form_json, so the backfill
            # fetch needs the full form -- no skip_form_json=True shortcut here.
            if visits_missing_case_info:
                try:
                    backfill_visits = data_access.pipeline.visits_for_display(opportunity_id, visits_missing_case_info)
                    # RawVisitCache.visit_id is a CharField, so keys here are strings — normalize
                    # to str on both sides since assessment["visit_id"] is stored as an int.
                    case_info_by_visit = {}
                    for v in backfill_visits:
                        form_json = v.get("form_json") or {}
                        form_data = form_json.get("form", form_json) if isinstance(form_json, dict) else {}
                        case_info_by_visit[str(v["id"])] = extract_additional_case_info(form_data)
                except Exception:
                    case_info_by_visit = {}
                for assessment in all_assessments:
                    if not (
                        assessment.get("child_name")
                        or assessment.get("childs_dob")
                        or assessment.get("household_name")
                    ):
                        case_info = case_info_by_visit.get(str(assessment["visit_id"]), {})
                        assessment["child_name"] = case_info.get("child_name", "")
                        assessment["childs_dob"] = case_info.get("childs_dob", "")
                        assessment["household_name"] = case_info.get("household_name", "")

            # Attach the Connect UUIDs needed to build a shareable visit link
            # (`user_visits_list?user=<user_id>&visit_id=<user_visit_id>`) — not
            # captured in visit_images at session-creation time, so fetched fresh
            # via one lightweight bulk lookup (skip_form_json) rather than stored.
            visit_ids_for_links = {a["visit_id"] for a in all_assessments}
            link_ids_by_visit: dict[str, tuple[str | None, str | None]] = {}
            if visit_ids_for_links:
                try:
                    link_visits = data_access.pipeline.visits_for_display(
                        opportunity_id, visit_ids_for_links, skip_form_json=True
                    )
                    # RawVisitCache.visit_id is a CharField, so keys here are strings — normalize
                    # to str on both sides since assessment["visit_id"] is stored as an int.
                    link_ids_by_visit = {str(v["id"]): (v.get("user_id"), v.get("user_visit_id")) for v in link_visits}
                except Exception:
                    logger.exception(f"[Audit] Failed to fetch shareable-link IDs for opportunity {opportunity_id}")
            for assessment in all_assessments:
                user_id, user_visit_id = link_ids_by_visit.get(str(assessment["visit_id"]), (None, None))
                assessment["user_id"] = user_id
                assessment["user_visit_id"] = user_visit_id

            # Cluster potential-duplicate images adjacently so reviewers can eyeball
            # them together: within each day, images sharing a duplicate_group sort
            # together (by group index), ahead of ungrouped images; everything else
            # stays chronological. duplicate_group can be 0, so test for None, not
            # truthiness.
            def _assessment_sort_key(a):
                vds = a.get("visit_date_sort") or ""
                day = vds[:10]
                grp = a.get("duplicate_group")
                grp_key = grp if isinstance(grp, int) else 10**9
                return (day, grp_key, vds)

            all_assessments.sort(key=_assessment_sort_key)

            # All filtering happens client-side now
            total_assessments = len(all_assessments)
            pass_count = sum(1 for a in all_assessments if a["status"] == "pass")
            fail_count = sum(1 for a in all_assessments if a["status"] == "fail")
            pending_count = total_assessments - pass_count - fail_count

            visit_summaries_map: dict[int, dict] = defaultdict(
                lambda: {
                    "visit_id": None,
                    "visit_date": "",
                    "visit_date_sort": "",
                    "username": "",
                    "entity_name": "",
                    "assessments": [],
                }
            )

            for assessment in all_assessments:
                summary = visit_summaries_map[assessment["visit_id"]]
                summary["visit_id"] = assessment["visit_id"]
                summary["visit_date"] = assessment["visit_date"]
                summary["visit_date_sort"] = assessment["visit_date_sort"]
                summary["username"] = assessment["username"]
                summary["entity_name"] = assessment["entity_name"]
                summary["assessments"].append(assessment)

            visit_summaries = []
            for summary in visit_summaries_map.values():
                assessments = summary["assessments"]
                total = len(assessments)
                passed = sum(1 for a in assessments if a["status"] == "pass")
                failed = sum(1 for a in assessments if a["status"] == "fail")
                pending = total - passed - failed

                suggested_result = None
                if failed > 0:
                    suggested_result = "fail"
                elif total > 0 and pending == 0:
                    suggested_result = "pass"

                visit_summaries.append(
                    {
                        "visit_id": summary["visit_id"],
                        "visit_date": summary["visit_date"],
                        "username": summary["username"],
                        "entity_name": summary["entity_name"],
                        "total_assessments": total,
                        "passed_count": passed,
                        "failed_count": failed,
                        "pending_count": pending,
                        "suggested_result": suggested_result,
                        "visit_date_sort": summary["visit_date_sort"],
                    }
                )

            visit_summaries.sort(key=lambda item: item["visit_date_sort"] or "")
            start_date_display = earliest_visit.strftime("%b %d, %Y") if earliest_visit else ""
            end_date_display = latest_visit.strftime("%b %d, %Y") if latest_visit else ""

            # Per-FLW duplicate/fake history from the OTHER completed audits of this
            # opportunity, for the strip beside the filters. Keyed by username so the
            # page's client-side FLW filter can switch it without a refetch, and degraded
            # rather than fatal -- a review screen must still load when its history does
            # not. `attributed` False means the projection predates FLW attribution and
            # the page has to say so instead of drawing an empty, reassuring strip.
            prior_duplicates_by_flw = {}
            prior_duplicates_attributed = True
            try:
                prior_duplicates_by_flw, prior_duplicates_attributed = data_access.get_duplicate_history_for_flws(
                    opportunity_id,
                    {a["username"] for a in all_assessments if a.get("username")},
                    exclude_session_id=session_id,
                )
            except Exception:
                logger.warning("Failed to read prior duplicate history for opp %s", opportunity_id, exc_info=True)
                prior_duplicates_attributed = False

            # The threshold is sent rather than duplicated in the template: it decides
            # which days get a column AND appears in the panel's own wording, so a
            # change in one place must not leave the other describing the old rule.
            from connect_labs.audit.prior_audit_projection import DUPLICATE_DAY_THRESHOLD

            response_data = {
                "assessments": all_assessments,
                "prior_duplicates_by_flw": prior_duplicates_by_flw,
                "prior_duplicates_attributed": prior_duplicates_attributed,
                "prior_duplicates_threshold": DUPLICATE_DAY_THRESHOLD,
                "question_ids": sorted(q for q in question_ids if q),
                "total_assessments": total_assessments,
                "pending_count": pending_count,
                "pass_count": pass_count,
                "fail_count": fail_count,
                "visit_summaries": visit_summaries,
                "bulk_primary_username": bulk_primary_username,
                "bulk_primary_flw_name": flw_names.get(bulk_primary_username, bulk_primary_username),
                "bulk_opportunity_name": primary_opportunity,
                "bulk_start_date": start_date_display,
                "bulk_end_date": end_date_display,
                # The COMPLETE stored structure, not a flattened view of it.
                # The page hydrates its `visitResults` from this key and then
                # POSTs that object back, and both save endpoints assign it
                # over session.data["visit_results"] wholesale. So anything
                # missing here is silently destroyed on the next save.
                #
                # This used to send {visit_id: "<visit-level result>"}, which
                # (a) is the wrong shape — the page reads .result/.assessments
                # off each entry — and (b) is empty in practice for image
                # audits, because per-image assessment saves never set a
                # visit-level result. Net effect: every save started from {}
                # and wiped every previously assessed image on the session.
                "visit_results": session.data.get("visit_results", {}),
                "visit_clusters": session.data.get("visit_clusters", []),
            }

            return JsonResponse(response_data)

        except Exception:
            logger.exception("Failed to load bulk assessment data")
            return JsonResponse({"error": "An internal error occurred"}, status=500)
        finally:
            data_access.close()


class ExperimentBulkAssessmentExportCSVView(LoginRequiredMixin, View):
    """Export the bulk assessment image list as CSV: filename, visit date, visit #, CommCareHQ form link."""

    def get(self, request, session_id):
        data_response = ExperimentBulkAssessmentDataView().get(request, session_id)
        if data_response.status_code != 200:
            return data_response

        assessments = json.loads(data_response.content)["assessments"]
        opportunity_id = assessments[0]["opportunity_id"] if assessments else None

        data_access = AuditDataAccess(opportunity_id=opportunity_id, request=request)
        try:
            xform_id_by_visit = {}
            if opportunity_id:
                visit_ids = sorted({a["visit_id"] for a in assessments})
                visits = data_access.get_visits_batch(visit_ids, opportunity_id)
                # RawVisitCache.visit_id is a CharField, so keys here are strings — normalize
                # to str on both sides since assessment["visit_id"] is stored as an int.
                xform_id_by_visit = {str(v["id"]): v.get("xform_id") for v in visits}

            hq_link_base = resolve_hq_link_base(data_access.access_token, opportunity_id) if opportunity_id else None

            response = HttpResponse(content_type="text/csv")
            response["Content-Disposition"] = f'attachment; filename="audit_{session_id}_images.csv"'
            writer = csv.writer(response)
            writer.writerow(["Filename", "Visit Date", "#", "CommCareHQ Form URL"])
            for assessment in assessments:
                xform_id = xform_id_by_visit.get(str(assessment["visit_id"]))
                form_url = build_hq_form_url(hq_link_base, xform_id)
                writer.writerow([assessment["filename"], assessment["visit_date"], assessment["visit_id"], form_url])
            return response
        finally:
            data_access.close()


def _resolve_visit_cluster_group(data_access, request, session_id, group_id):
    """Shared lookup for the cluster CSV export and JSON images views: the
    session, the requested group, and per-visit Connect link + GPS data.
    Returns (error_response, context) — context is None when error_response is set."""
    session = data_access.get_audit_session(session_id, opportunity_id=_session_opportunity_hint(request))
    if not session:
        return JsonResponse({"error": "Session not found"}, status=404), None

    group = next((g for g in session.data.get("visit_clusters", []) if g.get("group_id") == group_id), None)
    if not group:
        return JsonResponse({"error": "Grouping not found"}, status=404), None

    opportunity_id = session.opportunity_id
    visit_images = session.data.get("visit_images", {})

    org_slug = resolve_org_slug(data_access.access_token, opportunity_id, request=request) if opportunity_id else ""

    connect_url = getattr(settings, "CONNECT_PRODUCTION_URL", "https://connect.dimagi.com").rstrip("/")

    link_id_by_visit = {}
    visit_location_by_id = {}
    if opportunity_id:
        try:
            visits = data_access.get_visits_batch(group["visit_ids"], opportunity_id)
            # RawVisitCache.visit_id is a CharField, so keys here are strings — normalize
            # to str on both sides since visit_id (below) is stored as an int.
            link_id_by_visit = {str(v["id"]): (v.get("user_id"), v.get("user_visit_id")) for v in visits}
            visit_location_by_id = {str(v["id"]): v.get("location", "") for v in visits}
        except Exception:
            logger.exception(f"[Audit] Failed to fetch visit batch for opportunity {opportunity_id}")

    return None, {
        "group": group,
        "opportunity_id": opportunity_id,
        "visit_images": visit_images,
        "org_slug": org_slug,
        "connect_url": connect_url,
        "link_id_by_visit": link_id_by_visit,
        "visit_location_by_id": visit_location_by_id,
    }


def _visit_cluster_rows(ctx):
    """Flatten a resolved visit-cluster group into per-image rows for the CSV export."""
    rows = []
    for visit_id in ctx["group"]["visit_ids"]:
        images = ctx["visit_images"].get(str(visit_id), [])
        user_id, user_visit_id = ctx["link_id_by_visit"].get(str(visit_id), (None, None))
        location = ctx["visit_location_by_id"].get(str(visit_id), "")
        visit_url = build_connect_visit_url(
            ctx["connect_url"], ctx["org_slug"], ctx["opportunity_id"], user_id, user_visit_id
        )
        for image in images:
            rows.append(
                {
                    "visit_id": visit_id,
                    "name": image.get("name", ""),
                    "visit_date": image.get("visit_date", ""),
                    "location": location,
                    "visit_url": visit_url,
                }
            )
    return rows


class VisitClusterExportCSVView(LoginRequiredMixin, View):
    """Export one visit-clustering grouping's images as CSV: visit id, filename,
    visit date, GPS location, and a link to the visit in Connect."""

    def get(self, request, session_id, group_id):
        data_access = AuditDataAccess(request=request)
        try:
            error, ctx = _resolve_visit_cluster_group(data_access, request, session_id, group_id)
            if error:
                return error

            response = HttpResponse(content_type="text/csv")
            response["Content-Disposition"] = f'attachment; filename="visit_cluster_{group_id}.csv"'
            writer = csv.writer(response)
            writer.writerow(["Visit ID", "Filename", "Visit Date", "GPS Location", "Connect Visit URL"])
            for row in _visit_cluster_rows(ctx):
                writer.writerow([row["visit_id"], row["name"], row["visit_date"], row["location"], row["visit_url"]])
            return response
        finally:
            data_access.close()


@method_decorator(transaction.non_atomic_requests, name="dispatch")
class ExperimentAuditImageHQView(LoginRequiredMixin, View):
    """Serve an audit photo fetched from CommCare HQ with the reviewer's own HQ sign-in.

    Used instead of ``ExperimentAuditImageConnectView`` for audits created with
    ``image_source == "commcare_hq"``. The review page builds the URL from the
    xform id and attachment name stored on each image entry.

    Why the xform id + name are in the URL rather than a session/blob lookup:
    the proxy then needs no labs-DB read, so the connection slot can be handed
    back before the slow fetch, exactly as in ``ExperimentAuditImageConnectView``
    (read its docstring: #1060). Authorisation does not rely on the client: the
    HQ domain is never taken as given. It is the opportunity's own deliver-app
    domain; an optional ``?domain=`` is honoured only if it is one of that
    opportunity's app domains. The user's own HQ permissions then apply on top,
    because the fetch uses their token.

    Errors are JSON ``{"error": <code>, "message": ...}``; a missing HQ sign-in
    is 401 with ``error == "commcare_hq_not_connected"`` and ``connect_url``.
    """

    CONNECT_HQ_URL = "/labs/commcare/initiate/"

    @staticmethod
    def _error(code: str, message: str, status: int, **extra) -> JsonResponse:
        return JsonResponse({"error": code, "message": message, **extra}, status=status)

    def _not_connected(self) -> JsonResponse:
        # The page appends ``?next=<itself>`` to connect_url before linking to it.
        return self._error(
            "commcare_hq_not_connected",
            "Connect CommCare HQ in Labs to view these photos.",
            401,
            connect_url=self.CONNECT_HQ_URL,
        )

    @staticmethod
    def allowed_domains(connect_token: str, opp_id: int) -> tuple[str, set[str]]:
        """``(default_domain, allowed_domains)`` for an opportunity's deliver app."""
        from connect_labs.labs.analysis.data_access import fetch_opportunity_metadata

        metadata = fetch_opportunity_metadata(connect_token, opp_id)
        default = metadata.get("cc_domain") or ""
        deliver_domain = ((metadata.get("raw") or {}).get("deliver_app") or {}).get("cc_domain") or ""
        return default, {d for d in (default, deliver_domain) if d}

    def get(self, request, opp_id, xform_id, name):
        from connect_labs.audit.hq_images import HQImageError, HQUnauthorized, fetch_hq_image
        from connect_labs.audit.image_source import valid_attachment_name, valid_domain, valid_xform_id
        from connect_labs.labs.integrations.commcare.cchq_tokens import (
            CCHQTokenError,
            get_valid_cchq_access_token,
            refresh_cchq_token,
        )

        requested_domain = request.GET.get("domain") or ""
        if not (valid_xform_id(xform_id) and valid_attachment_name(name)):
            return self._error("bad_request", "Invalid image reference", 400)
        if requested_domain and not valid_domain(requested_domain):
            return self._error("bad_request", "Invalid image reference", 400)

        connect_token = request.session.get("labs_oauth", {}).get("access_token")
        if not connect_token:
            return self._error("not_authenticated", "Sign in to Connect to view these photos.", 401)

        # Everything that needs the labs DB (the user's stored HQ token and its
        # refresh) happens first; the connection is then returned to the pool
        # before any network call.
        try:
            hq_token = get_valid_cchq_access_token(request.user)
        except CCHQTokenError:
            return self._not_connected()
        connection.close()

        try:
            default_domain, allowed = self.allowed_domains(connect_token, opp_id)
        except Exception:
            logger.exception("Could not resolve the CommCare domain for opportunity %s", opp_id)
            return self._error("domain_unresolved", "Could not resolve this opportunity's CommCare project.", 502)
        domain = requested_domain or default_domain
        if not domain or domain not in allowed:
            return self._error("domain_not_allowed", "This image is not in this opportunity's CommCare project.", 403)

        try:
            try:
                content, content_type = fetch_hq_image(hq_token, domain, xform_id, name)
            except HQUnauthorized:
                # The stored access token was rejected: redeem the refresh token once and retry.
                try:
                    hq_token = refresh_cchq_token(request.user, stale_access_token=hq_token).access_token
                except CCHQTokenError:
                    return self._not_connected()
                finally:
                    connection.close()
                content, content_type = fetch_hq_image(hq_token, domain, xform_id, name)
        except HQUnauthorized:
            return self._not_connected()
        except HQImageError as e:
            if e.status_code == 404:
                logger.warning("HQ image not found (opp=%s)", opp_id)
                return self._error("not_found", "Image not found in CommCare HQ.", 404)
            if e.status_code == 403:
                return self._error(
                    "hq_denied", "Your CommCare HQ account cannot view this image (no access to the project?).", 403
                )
            logger.warning("HQ image fetch failed (opp=%s, code=%s, status=%s)", opp_id, e.code, e.status_code)
            return self._error(e.code, "Image temporarily unavailable.", 502)
        except Exception:
            logger.exception("HQ image fetch failed (opp=%s)", opp_id)
            return self._error("hq_fetch_failed", "Image temporarily unavailable.", 502)

        safe_name = name.rsplit("/", 1)[-1].replace('"', "").replace("\r", "").replace("\n", "")
        response = HttpResponse(content, content_type=content_type)
        response["Content-Disposition"] = f'inline; filename="{safe_name}"'
        # Attachments are immutable; same caching as the Connect proxy. "private"
        # because the bytes are only readable with this user's HQ permissions.
        response["Cache-Control"] = "private, max-age=3600"
        return response


@method_decorator(transaction.non_atomic_requests, name="dispatch")
class ExperimentAuditImageConnectView(LoginRequiredMixin, View):
    """Serve audit visit images from Connect API (no CommCare HQ).

    Connection discipline — see #1060. This is a read-only blob proxy: it writes
    nothing to the labs DB, and the bulk audit grid fires one request per image
    tile, so a single page open puts tens-to-hundreds of these in flight at once.

    Django's ASGI handler opens a ``ThreadSensitiveContext`` per request, so each
    concurrent request gets its own thread and therefore its own thread-local DB
    connection; ``ATOMIC_REQUESTS = True`` then pins that connection inside an
    open transaction for the whole request. Left alone, every in-flight image
    request holds a Postgres connection slot for the duration of a multi-second
    fetch against production Connect. On 2026-07-30 that exhausted the server's
    slots, and the requests that arrived next died in ``CsrfViewMiddleware``
    trying to load their session — a 500 raised upstream of this view, which is
    why the ``except`` below never saw them.

    So: no ATOMIC_REQUESTS transaction, and the connection goes back to the pool
    before the upstream fetch starts. Django reopens it lazily if anything later
    in the request needs it (the audit-trail middleware's post-response flush
    does), so the release is transparent to callers.
    """

    def get(self, request, opp_id, blob_id):
        from connect_labs.labs.synthetic.image_server import SyntheticImageServer
        from connect_labs.labs.synthetic.registry import get_synthetic_opp

        if SyntheticImageServer.is_synthetic_blob(blob_id) and get_synthetic_opp(opp_id):
            return self._serve_synthetic_image(blob_id)

        data_access = AuditDataAccess(opportunity_id=opp_id, request=request)
        try:
            # Everything that needs the labs DB (auth, session, the synthetic
            # registry lookup above) has already run. Hand the connection back
            # before the slow part so a grid of images cannot pin one slot each.
            connection.close()
            image_content = data_access.download_image_from_connect(blob_id, opp_id)
        except ImageDownloadError as e:
            if e.status_code == 404:
                # The blob genuinely is not there. Ordinary and uninteresting.
                logger.warning("Audit image %s not found upstream (opp=%s)", blob_id, opp_id)
                return HttpResponse("Image not found", status=404)
            logger.exception("Audit image fetch failed for blob_id=%s opp_id=%s", blob_id, opp_id)
            emit_handled_exception_metric(request, e)
            return HttpResponse("Image temporarily unavailable", status=502)
        except Exception as e:
            # A real fault. Report it as one — reporting these as "404 Image not
            # found" is what kept this endpoint's failures invisible.
            logger.exception("Audit image fetch failed for blob_id=%s opp_id=%s", blob_id, opp_id)
            emit_handled_exception_metric(request, e)
            return HttpResponse("Image temporarily unavailable", status=502)
        finally:
            data_access.close()

        response = HttpResponse(image_content, content_type="image/jpeg")
        response["Content-Disposition"] = 'inline; filename="' + blob_id + '.jpg"'
        # Blobs are immutable, so let the browser cache a fetched image and
        # avoid re-hitting the proxy on every re-render / grid resize.
        response["Cache-Control"] = "private, max-age=3600"
        return response

    def _serve_synthetic_image(self, blob_id: str):
        from connect_labs.labs.synthetic.image_server import get_image_server

        try:
            # Same reasoning as the Connect path: the Drive fetch below is slow
            # network I/O and must not hold a connection slot while it runs.
            connection.close()
            data = get_image_server().get_image(blob_id)
            if data:
                response = HttpResponse(data, content_type="image/jpeg")
                response["Content-Disposition"] = f'inline; filename="{blob_id}.jpg"'
                response["Cache-Control"] = "private, max-age=3600"
                return response
        except Exception:
            logger.exception("Failed to serve synthetic image %s", blob_id)
            return HttpResponse("Synthetic image unavailable", status=502)
        return HttpResponse("Synthetic image not found", status=404)


class ExperimentAuditCreateAPIView(LoginRequiredMixin, View):
    """API endpoint for creating experiment-based audit sessions - synchronous"""

    def post(self, request):
        data_access = None
        try:
            data = json.loads(request.body)
            opportunity_ids = data.get("opportunities", [])
            criteria = data.get("criteria", {})

            if not opportunity_ids or not criteria:
                return JsonResponse({"error": "Missing required data"}, status=400)

            # Get auditor username
            username = request.user.username

            # Initialize data access with first selected opportunity ID
            # (Currently requires exactly one opportunity, will support multiple in future)
            data_access = AuditDataAccess(opportunity_id=opportunity_ids[0], request=request)

            # Extract and normalize criteria
            audit_type = criteria.get("type", criteria.get("audit_type", "date_range"))

            # Map frontend camelCase to backend snake_case
            # Handle related_fields - normalize from camelCase and filter out incomplete rules
            related_fields_raw = criteria.get("related_fields") or criteria.get("relatedFields", [])
            related_fields = [
                {
                    "image_path": rf.get("image_path") or rf.get("imagePath", ""),
                    "field_path": rf.get("field_path") or rf.get("fieldPath", ""),
                    "label": rf.get("label", ""),
                    "filter_by_image": rf.get("filter_by_image") or rf.get("filterByImage", False),
                    "filter_by_field": rf.get("filter_by_field") or rf.get("filterByField", False),
                }
                for rf in related_fields_raw
                # Require image_path; field_path is optional (image-only filter rules are valid)
                if rf.get("image_path") or rf.get("imagePath")
            ]

            normalized_criteria = {
                "audit_type": audit_type,
                "start_date": criteria.get("startDate"),
                "end_date": criteria.get("endDate"),
                "count_per_flw": criteria.get("countPerFlw", 10),
                "count_per_opp": criteria.get("countPerOpp", 10),
                "count_across_all": criteria.get("countAcrossAll", 100),
                "sample_percentage": criteria.get("sample_percentage", criteria.get("samplePercentage", 100)),
                "selected_flw_user_ids": criteria.get("selected_flw_user_ids", []),
                "deliver_unit_types": criteria.get("deliver_unit_types") or criteria.get("deliverUnitTypes") or [],
                "visit_statuses": criteria.get("visit_statuses") or criteria.get("visitStatuses") or [],
                "related_fields": related_fields or None,
            }

            # Check if preview passed pre-computed visit IDs (optimization: skip re-fetch)
            precomputed_visit_ids = data.get("visit_ids")
            precomputed_flw_data = data.get("flw_visit_ids")  # {username: [visit_ids]}

            if precomputed_visit_ids and precomputed_flw_data:
                # Use pre-computed data from preview (no CSV parsing needed!)
                import logging

                logging.info(
                    f"[OPTIMIZATION] Using precomputed data: {len(precomputed_visit_ids)} visit_ids, "
                    f"{len(precomputed_flw_data)} FLWs"
                )
                visit_ids = precomputed_visit_ids
                # Build all_visits_with_info from precomputed data (minimal info needed for grouping)
                all_visits_with_info = []
                for flw_username, flw_visit_ids in precomputed_flw_data.items():
                    for vid in flw_visit_ids:
                        all_visits_with_info.append({"id": vid, "username": flw_username})
            else:
                # Fallback: compute visit IDs (slower path, requires CSV parsing)
                import logging

                logging.info(
                    f"[FALLBACK] Precomputed data not available - "
                    f"visit_ids={bool(precomputed_visit_ids)}, flw_data={bool(precomputed_flw_data)}"
                )
                visit_ids, all_visits_with_info = data_access.get_visit_ids_for_audit(
                    opportunity_ids=opportunity_ids,
                    audit_type=audit_type,
                    criteria=normalized_criteria,
                    return_visits=True,
                )

            # Filter by selected FLW identifiers if provided
            selected_flw_user_ids = normalized_criteria.get("selected_flw_user_ids", [])
            granularity = criteria.get("granularity", "combined")

            # Get FLW names mapping for title construction
            flw_names = {}
            try:
                flw_names = get_flw_names_for_opportunity(request)
            except Exception:
                pass  # Fall back to using FLW IDs

            # Get opportunity name for title construction
            opp_name = None
            if opportunity_ids:
                try:
                    opps = data_access.search_opportunities("", limit=1000)
                    for opp in opps:
                        if opp.get("id") == opportunity_ids[0]:
                            opp_name = opp.get("name")
                            break
                except Exception:
                    pass  # Fall back to no prefix

            # User-provided title suffix
            title_suffix = criteria.get("title", "").strip()
            pass_threshold = criteria.get("pass_threshold", 100)

            # For per_flw granularity with multiple FLWs, create separate sessions
            if granularity == "per_flw" and selected_flw_user_ids and len(selected_flw_user_ids) > 1:
                # OPTIMIZATION: Pre-compute all FLW visit IDs to batch operations
                flw_visit_id_map = {}
                all_flw_visit_ids = []
                for flw_id in selected_flw_user_ids:
                    flw_visit_ids = [
                        v["id"]
                        for v in all_visits_with_info
                        if v.get("username") == flw_id or v.get("user_id") == flw_id
                    ]
                    if flw_visit_ids:
                        flw_visit_id_map[flw_id] = flw_visit_ids
                        all_flw_visit_ids.extend(flw_visit_ids)

                if not flw_visit_id_map:
                    return JsonResponse({"error": "No visits found matching criteria"}, status=400)

                # OPTIMIZATION: Extract images for ALL visits at once (1 CSV parse instead of N)
                opp_id = opportunity_ids[0] if opportunity_ids else None
                all_visit_images = data_access.extract_images_for_visits(
                    all_flw_visit_ids, opp_id, related_fields=related_fields
                )

                # Create one session per FLW with pre-extracted data
                sessions_created = []
                for flw_id, flw_visit_ids in flw_visit_id_map.items():
                    # Construct title: FLW Name - suffix
                    flw_display_name = flw_names.get(flw_id, flw_id)
                    session_title = f"{flw_display_name} - {title_suffix}" if title_suffix else flw_display_name

                    # Filter pre-extracted images to just this FLW's visits
                    flw_images = {str(vid): all_visit_images.get(str(vid), []) for vid in flw_visit_ids}

                    # Create session (from wizard UI, no workflow link)
                    session = data_access.create_audit_session(
                        username=username,
                        visit_ids=flw_visit_ids,
                        title=session_title,
                        tag=criteria.get("tag", ""),
                        opportunity_id=opp_id,
                        audit_type=audit_type,
                        criteria=normalized_criteria,
                        opportunity_name=opp_name or "",
                        visit_images=flw_images,
                        workflow_run_id=None,  # Created from wizard UI
                        pass_threshold=pass_threshold,
                    )
                    sessions_created.append({"session_id": session.id, "flw_id": flw_id, "visits": len(flw_visit_ids)})
                    s3_export.upsert_audit_session(session)

                return JsonResponse(
                    {
                        "success": True,
                        "redirect_url": str(reverse_lazy("audit:session_list")),
                        "sessions_created": len(sessions_created),
                        "sessions": sessions_created,
                        "stats": {"total_visits": sum(s["visits"] for s in sessions_created)},
                    }
                )

            # For combined/per_opp granularity or single FLW, create one session
            if selected_flw_user_ids:
                # Filter visits to selected FLWs
                visit_ids = [
                    v["id"]
                    for v in all_visits_with_info
                    if v.get("username") in selected_flw_user_ids or v.get("user_id") in selected_flw_user_ids
                ]

            if not visit_ids:
                return JsonResponse({"error": "No visits found matching criteria"}, status=400)

            # Construct title based on granularity
            if granularity == "per_flw" and selected_flw_user_ids and len(selected_flw_user_ids) == 1:
                # Single FLW selected
                flw_id = selected_flw_user_ids[0]
                flw_display_name = flw_names.get(flw_id, flw_id)
                session_title = f"{flw_display_name} - {title_suffix}" if title_suffix else flw_display_name
            elif opp_name:
                # Use opportunity name as prefix
                session_title = f"{opp_name} - {title_suffix}" if title_suffix else opp_name
            else:
                # Fallback to just suffix or date
                session_title = title_suffix if title_suffix else f"Audit {timezone.now().strftime('%Y-%m-%d')}"

            # OPTIMIZATION: Extract images for all visits at once (1 CSV parse)
            opp_id = opportunity_ids[0] if opportunity_ids else None
            all_visit_images = data_access.extract_images_for_visits(visit_ids, opp_id, related_fields=related_fields)

            # Create session (from wizard UI, no workflow link)
            session = data_access.create_audit_session(
                username=username,
                visit_ids=visit_ids,
                title=session_title,
                tag=criteria.get("tag", ""),
                opportunity_id=opp_id,
                audit_type=audit_type,
                criteria=normalized_criteria,
                opportunity_name=opp_name or "",
                visit_images=all_visit_images,
                workflow_run_id=None,  # Created from wizard UI
                pass_threshold=pass_threshold,
            )
            s3_export.upsert_audit_session(session)

            # Determine redirect URL
            redirect_url = reverse_lazy("audit:session_list")

            return JsonResponse(
                {
                    "success": True,
                    "redirect_url": str(redirect_url),
                    "session_id": session.id,
                    "stats": {"total_visits": len(visit_ids)},
                }
            )

        except Exception:
            logger.exception("Failed to create audit")
            return JsonResponse({"error": "An internal error occurred"}, status=500)
        finally:
            if data_access:
                data_access.close()


class ExperimentAuditCreateAsyncAPIView(LoginRequiredMixin, View):
    """API endpoint for async audit creation (returns immediately with task_id)."""

    def post(self, request):
        data_access = None
        try:
            data = json.loads(request.body)
            opportunities = data.get("opportunities", [])
            criteria = data.get("criteria", {})
            visit_ids = data.get("visit_ids", [])
            flw_visit_ids = data.get("flw_visit_ids", {})
            template_overrides = data.get("template_overrides", {})
            workflow_run_id = data.get("workflow_run_id")
            ai_agent_id = data.get("ai_agent_id")  # Optional AI agent to run after creation
            # Which AI verdicts the auditor chose to pre-tag as human results.
            # None = legacy per-agent default; a list (possibly empty) is an explicit
            # choice ([] means "flag only — nothing pre-tagged").
            ai_auto_apply_actions = data.get("ai_auto_apply_actions")
            # New wizard: per-image-type reviewers + agent-less context fields.
            image_audits = data.get("image_audits")
            context_fields = data.get("context_fields")

            if not opportunities:
                return JsonResponse({"error": "No opportunities provided"}, status=400)

            try:
                normalize_image_source(criteria, strict=True)
            except ValueError as e:
                return JsonResponse({"error": str(e)}, status=400)

            # Get OAuth token from session
            labs_oauth = request.session.get("labs_oauth", {})
            access_token = labs_oauth.get("access_token")
            if not access_token:
                return JsonResponse({"error": "Not authenticated"}, status=401)

            # Get username
            username = request.user.username if request.user else "anonymous"

            # Build opportunity dicts with id and name
            opportunity_dicts = []
            for opp_id in opportunities:
                if isinstance(opp_id, dict):
                    opportunity_dicts.append(opp_id)
                else:
                    opportunity_dicts.append({"id": opp_id, "name": ""})

            # Generate task ID upfront so we can create the job record first
            # This fixes a race condition where eager mode runs the task before the job exists
            import uuid

            task_id = str(uuid.uuid4())

            # Create a job record BEFORE queueing the task
            # This ensures the task can find and update the job record
            opp_id = opportunity_dicts[0]["id"] if opportunity_dicts else None
            data_access = AuditDataAccess(opportunity_id=opp_id, request=request)
            title = criteria.get("title", "") or "Audit Creation"
            job = data_access.create_audit_creation_job(
                username=username,
                task_id=task_id,
                title=title,
                criteria=criteria,
                opportunities=opportunity_dicts,
            )

            logger.info(f"[AuditCreateAsync] Created job {job['id']} with task_id {task_id}")

            # Now queue the Celery task with the pre-generated task ID
            from connect_labs.audit.tasks import run_audit_creation

            kwargs = {
                "access_token": access_token,
                "username": username,
                "opportunities": opportunity_dicts,
                "criteria": criteria,
                "visit_ids": visit_ids or None,
                "flw_visit_ids": flw_visit_ids or None,
                "template_overrides": template_overrides or None,
                "workflow_run_id": workflow_run_id,
                "ai_agent_id": ai_agent_id,  # Optional AI agent to run
                "ai_auto_apply_actions": ai_auto_apply_actions,
                "image_audits": image_audits,
                "context_fields": context_fields,
            }
            creation_state.remember(task_id, username, kwargs)
            run_audit_creation.apply_async(kwargs=kwargs, task_id=task_id)

            logger.info(f"[AuditCreateAsync] Queued task {task_id} for user {username}")

            return JsonResponse(
                {
                    "success": True,
                    "task_id": task_id,
                    "job_id": job["id"],
                    "message": "Audit creation started",
                }
            )

        except Exception:
            logger.exception("Failed to create async audit")
            return JsonResponse({"error": "An internal error occurred"}, status=500)
        finally:
            if data_access:
                data_access.close()


class AuditCreationJobsAPIView(LoginRequiredMixin, View):
    """API endpoint to list audit creation jobs."""

    def get(self, request):
        data_access = None
        try:
            data_access = AuditDataAccess(request=request)
            jobs = data_access.get_audit_creation_jobs()

            # Filter to only pending/running jobs or recently completed (last hour)
            from datetime import datetime, timedelta

            one_hour_ago = (datetime.now() - timedelta(hours=1)).isoformat()
            filtered_jobs = []
            for job in jobs:
                status = job.get("status", "")
                task_id = job.get("task_id")
                if status in ("pending", "running", "failed") and creation_state.lost(task_id):
                    # Its worker was killed, so nothing else will ever say so. Shown for a day, not an
                    # hour: whoever started it may not be looking.
                    job["can_retry"] = creation_state.can_retry(task_id, request.user.username)
                    job["error"] = creation_state.lost_message(task_id, retry=job["can_retry"])
                    if status != "failed":
                        job["status"] = "failed"
                        self._record_lost(data_access, job)
                    filtered_jobs.append(job)
                elif status in ("pending", "running") and creation_state.abandoned(task_id, job.get("updated_at")):
                    job["status"], job["error"] = "failed", creation_state.ABANDONED
                    self._record_lost(data_access, job)
                    filtered_jobs.append(job)
                elif status in ("pending", "running"):
                    filtered_jobs.append(job)
                elif status in ("completed", "failed"):
                    # Include if created within last hour
                    created_at = job.get("created_at", "")
                    if status == "failed":
                        # When it failed: one that ran for over an hour was never shown.
                        created_at = job.get("updated_at") or created_at
                    if created_at > one_hour_ago:
                        filtered_jobs.append(job)

            return JsonResponse(
                {
                    "success": True,
                    "jobs": filtered_jobs,
                }
            )

        except Exception:
            logger.exception("Failed to list audit creation jobs")
            return JsonResponse({"error": "An internal error occurred", "jobs": []}, status=500)
        finally:
            if data_access:
                data_access.close()

    def _record_lost(self, data_access, job):
        """Say it on the job record too, for when the loss itself is no longer remembered."""
        try:
            data_access.update_audit_creation_job(job_id=job["id"], username=None, status="failed", error=job["error"])
        except Exception:
            logger.warning("Could not mark lost audit creation job %s failed", job["id"], exc_info=True)


class AuditCreationJobRetryAPIView(LoginRequiredMixin, View):
    """Start again an audit creation whose worker was killed before it made any audit."""

    def post(self, request, job_id):
        import uuid

        from connect_labs.audit.tasks import run_audit_creation

        access_token = (request.session.get("labs_oauth") or {}).get("access_token")
        if not access_token:
            return JsonResponse({"error": "Not authenticated"}, status=401)
        data_access = None
        lost_id = None
        handed_over = False
        try:
            data_access = AuditDataAccess(request=request)
            # The caller's own read of the job, so nobody retries one they cannot see.
            job = next((j for j in data_access.get_audit_creation_jobs() if j["id"] == job_id), None)
            if job is None:
                return JsonResponse({"error": "Job not found"}, status=404)
            kwargs = creation_state.take_for_retry(job["task_id"], request.user.username)
            if kwargs is None:
                return JsonResponse(
                    {
                        "error": "This audit cannot be started again from here: only the person who created it "
                        "can, once, within a day, and only when it had made no audit. Create it again instead."
                    },
                    status=409,
                )
            lost_id = job["task_id"]
            task_id = str(uuid.uuid4())
            data_access.update_audit_creation_job(
                job_id=job_id,
                username=request.user.username,
                status="pending",
                progress={"current_stage": 0, "total_stages": 4, "message": "Starting again..."},
                task_id=task_id,
            )
            handed_over = True
            creation_state.remember(task_id, request.user.username, kwargs)
            run_audit_creation.apply_async(kwargs={**kwargs, "access_token": access_token}, task_id=task_id)
            stopped, lost_id, handed_over = lost_id, None, False  # it is running: nothing to hand back
            # Should the first run be alive after all, it stops before it makes an audit.
            mark_audit_creation_cancelled(stopped)
            return JsonResponse({"success": True, "task_id": task_id, "job_id": job_id})
        except Exception:
            logger.exception("Failed to retry audit creation job %s", job_id)
            if lost_id:
                creation_state.give_back(lost_id)
            if handed_over:
                self._hand_back(data_access, job_id, lost_id)
            return JsonResponse({"error": "An internal error occurred"}, status=500)
        finally:
            if data_access:
                data_access.close()

    def _hand_back(self, data_access, job_id, lost_id):
        """It could not be queued: the job is the lost one's again, so it can be retried."""
        try:
            data_access.update_audit_creation_job(
                job_id=job_id, username=None, status="failed", error=creation_state.LOST_RETRY, task_id=lost_id
            )
        except Exception:
            logger.warning("Could not hand audit creation job %s back", job_id, exc_info=True)


class AuditCreationJobCancelAPIView(LoginRequiredMixin, View):
    """API endpoint to cancel an async audit creation job by job_id."""

    def post(self, request, job_id):
        """Cancel a job by its job record ID."""
        data_access = None
        try:
            data_access = AuditDataAccess(request=request)
            result = data_access.cancel_audit_creation(job_id=job_id, cleanup_objects=True)

            if not result["success"]:
                status_code = 404 if "not found" in result.get("error", "").lower() else 400
                return JsonResponse({"error": result.get("error")}, status=status_code)

            return JsonResponse(
                {
                    "success": True,
                    "message": "Job cancelled",
                    "task_id": result.get("task_id"),
                    "cleaned_up": result.get("cleaned_up", []),
                }
            )

        except Exception:
            logger.exception("[AuditJobCancel] Failed to cancel job")
            return JsonResponse({"error": "An internal error occurred"}, status=500)
        finally:
            if data_access:
                data_access.close()


class AuditCreationTaskCancelAPIView(LoginRequiredMixin, View):
    """API endpoint to cancel an async audit creation by task_id."""

    def post(self, request, task_id):
        """Cancel a task by its Celery task ID."""
        data_access = None
        try:
            data_access = AuditDataAccess(request=request)
            result = data_access.cancel_audit_creation(task_id=task_id, cleanup_objects=True)

            if not result["success"]:
                return JsonResponse({"error": result.get("error")}, status=400)

            return JsonResponse(
                {
                    "success": True,
                    "message": "Task cancelled",
                    "task_id": result.get("task_id"),
                    "previous_state": result.get("previous_state"),
                    "cleaned_up": result.get("cleaned_up", []),
                }
            )

        except Exception:
            logger.exception("[AuditTaskCancel] Failed to cancel task")
            return JsonResponse({"error": "An internal error occurred"}, status=500)
        finally:
            if data_access:
                data_access.close()


class AuditCreationProgressStreamView(CeleryTaskStreamView):
    """SSE endpoint for streaming audit creation progress.

    Uses the shared CeleryTaskStreamView base class for standard
    Celery task progress streaming.
    """

    def get_task_id(self, request) -> str:
        """Extract task ID from URL kwargs."""
        return self.kwargs.get("task_id")

    def build_progress_data(self, state: str, info: dict) -> dict:
        return creation_progress(self.kwargs.get("task_id"), state, info)


def creation_progress(task_id: str, state: str, info) -> dict:
    """A creation's progress, or that it failed when its worker was killed: Celery's own record then
    says "in progress" for good, or names a signal number."""
    from connect_labs.labs.analysis.sse_streaming import build_task_progress

    if state not in ("SUCCESS", "REVOKED") and creation_state.lost(task_id):
        message = creation_state.lost_message(task_id)
        return {"status": "failed", "message": message, "error": message}
    return build_task_progress(state, info)


class AuditCreationStatusAPIView(LoginRequiredMixin, View):
    """JSON status endpoint for audit creation (the poll-first transport).

    Returns the same canonical progress shape the SSE stream emits, via the
    shared ``build_task_progress`` translation. This is the default transport
    the frontend polls — a held SSE connection is the opt-in fallback.
    """

    def get(self, request, task_id):
        from celery.result import AsyncResult

        result = AsyncResult(task_id)
        info = result.info if isinstance(result.info, dict) else {}
        return JsonResponse(creation_progress(task_id, result.state, info))


class ExperimentOpportunitySearchAPIView(LoginRequiredMixin, View):
    """API endpoint for searching opportunities (experiment-based)"""

    def get(self, request):
        query = request.GET.get("q", "").strip()
        limit = int(request.GET.get("limit", 1000))  # Default to 1000, no max limit

        # Get program_id from labs_context to filter opportunities
        labs_context = getattr(request, "labs_context", {})
        program_id = labs_context.get("program_id")

        data_access = AuditDataAccess(request=request)
        try:
            opportunities = data_access.search_opportunities(query, limit, program_id=program_id)

            # Convert to JSON-serializable format
            opportunities_data = [
                {
                    "id": opp.get("id"),
                    "name": opp.get("name"),
                    "organization_name": opp.get("organization", ""),  # API returns slug only
                    "program_name": "",  # API returns program ID only, not name
                    "visit_count": opp.get("visit_count", 0),
                    "end_date": opp.get("end_date"),
                    "active": opp.get("is_active", True),  # API field is is_active
                }
                for opp in opportunities
            ]

            return JsonResponse({"success": True, "opportunities": opportunities_data})

        except Exception:
            logger.exception("Failed to list opportunities")
            return JsonResponse(
                {"success": False, "error": "An internal error occurred", "opportunities": []}, status=500
            )
        finally:
            data_access.close()


class ExperimentAuditProgressAPIView(LoginRequiredMixin, View):
    """API endpoint for polling audit creation progress (experiment-based)

    Note: Progress tracking was removed with old service layer.
    This endpoint is kept for API compatibility but returns minimal data.
    """

    def get(self, request):
        task_id = request.GET.get("task_id")
        if not task_id:
            return JsonResponse({"error": "Missing task_id"}, status=400)

        # Return simple progress data (old ProgressTracker service was removed)
        return JsonResponse(
            {
                "task_id": task_id,
                "status": "complete",
                "progress": 100,
                "message": "Progress tracking unavailable in experiment implementation",
            }
        )

    def delete(self, request):
        """Cancel an in-progress audit creation"""
        task_id = request.GET.get("task_id")
        if not task_id:
            return JsonResponse({"error": "Missing task_id"}, status=400)

        # Old ProgressTracker was removed - return success for compatibility
        return JsonResponse({"success": True, "message": "Cancellation not supported in experiment implementation"})


class ExperimentAuditPreviewAPIView(LoginRequiredMixin, View):
    """API endpoint for previewing audit sessions (experiment-based) - synchronous"""

    def post(self, request):
        data_access = None
        try:
            data = json.loads(request.body)
            opportunity_ids = data.get("opportunities", [])
            criteria = data.get("criteria", {})

            if not opportunity_ids or not criteria:
                return JsonResponse({"error": "Missing required data"}, status=400)

            # Initialize data access
            data_access = AuditDataAccess(request=request)

            # Extract and normalize criteria
            audit_type = criteria.get("type", criteria.get("audit_type", "date_range"))

            # Map frontend camelCase to backend snake_case
            normalized_criteria = {
                "audit_type": audit_type,
                "start_date": criteria.get("startDate"),
                "end_date": criteria.get("endDate"),
                "count_per_flw": criteria.get("countPerFlw", 10),
                "count_per_opp": criteria.get("countPerOpp", 10),
                "count_across_all": criteria.get("countAcrossAll", 100),
                "sample_percentage": criteria.get("sample_percentage", criteria.get("samplePercentage", 100)),
                "deliver_unit_types": criteria.get("deliver_unit_types") or criteria.get("deliverUnitTypes") or [],
                "visit_statuses": criteria.get("visit_statuses") or criteria.get("visitStatuses") or [],
                "days_of_week": criteria.get("days_of_week") or criteria.get("daysOfWeek") or [],
            }

            # Get visit IDs AND filtered visits in one call (avoids redundant fetches)
            visit_ids, filtered_visits = data_access.get_visit_ids_for_audit(
                opportunity_ids=opportunity_ids,
                audit_type=audit_type,
                criteria=normalized_criteria,
                return_visits=True,
            )

            # Fetch FLW names mapping (username -> display name) for ALL selected
            # opportunities. The preview can span multiple opps, so resolve names
            # per-opp and merge. (get_flw_names_for_opportunity() only covers the
            # single opp in request context and raises when none is selected, which
            # left every FLW showing its raw connect_id.)
            flw_names = {}
            access_token = request.session.get("labs_oauth", {}).get("access_token")
            if access_token:
                from connect_labs.labs.analysis import fetch_flw_names

                for opp_id in opportunity_ids:
                    try:
                        flw_names.update(fetch_flw_names(access_token, opp_id))
                    except Exception as e:
                        logger.warning(f"Could not fetch FLW names for opp {opp_id}: {e}")

            # Group filtered visits by FLW
            flw_data = {}
            for visit in filtered_visits:
                # Use username as primary identifier
                username = visit.get("username")
                if not username:
                    continue

                if username not in flw_data:
                    flw_data[username] = {
                        "user_id": visit.get("user_id"),  # May be None
                        "name": flw_names.get(username, username),  # Use proper name, fallback to username
                        "connect_id": username,
                        "visit_count": 0,
                        "visits": [],
                        "opportunity_id": visit.get("opportunity_id"),
                        "opportunity_name": visit.get("opportunity_name", ""),
                    }

                flw_data[username]["visit_count"] += 1
                flw_data[username]["visits"].append(
                    {
                        "id": visit.get("id"),
                        "visit_date": visit.get("visit_date"),
                    }
                )

            # Calculate date ranges and format for frontend
            preview_results = []
            for username, flw in flw_data.items():
                # Sort visits by date
                visits = sorted(flw["visits"], key=lambda v: v["visit_date"])
                earliest = visits[0]["visit_date"] if visits else None
                latest = visits[-1]["visit_date"] if visits else None

                preview_results.append(
                    {
                        "user_id": flw["user_id"],  # May be None
                        "username": username,
                        "name": flw["name"],
                        "connect_id": flw["connect_id"],
                        "visit_count": flw["visit_count"],
                        "visit_ids": [v["id"] for v in flw["visits"]],  # For create to skip re-fetch
                        "earliest_visit": earliest,
                        "latest_visit": latest,
                        "opportunity_id": flw["opportunity_id"],
                        "opportunity_name": flw["opportunity_name"],
                        "prior_audit_tags": [],  # TODO: Fetch from audit history
                    }
                )

            return JsonResponse(
                {
                    "success": True,
                    "preview": {
                        "total_visits": len(visit_ids),
                        "total_flws": len(preview_results),
                        "flws": preview_results,
                        "visit_ids": visit_ids,  # Pass to create to skip re-computation
                    },
                }
            )

        except Exception:
            logger.exception("Failed to preview audit creation")
            return JsonResponse({"error": "An internal error occurred"}, status=500)
        finally:
            if data_access:
                data_access.close()


class VisitDetailFromProductionView(LoginRequiredMixin, TemplateView):
    """Fetch and display visit detail HTML from Connect production."""

    template_name = "audit/visit_detail_from_production.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        visit_id = self.kwargs.get("visit_id")

        if not visit_id:
            context["error"] = "Visit ID is required"
            return context

        # Get OAuth token from session
        labs_oauth = self.request.session.get("labs_oauth", {})
        access_token = labs_oauth.get("access_token")

        if not access_token:
            # If user is logged in, they just need to refresh their session
            # Otherwise they need to log in
            if self.request.user.is_authenticated:
                context["error"] = "OAuth token not found in session. Please refresh your session or log in again."
            else:
                context["error"] = "OAuth token not found. Please log in again."
            return context

        # Get visit data to find opportunity_id
        data_access = AuditDataAccess(request=self.request)
        try:
            # Try to get visit data from any opportunity the user has access to
            visit_data = None
            opportunity_id = None
            org_slug = ""

            # Get opportunity_id from labs_context if available
            labs_context = getattr(self.request, "labs_context", {})
            opportunity_id = labs_context.get("opportunity_id")

            # If not in context, try to find visit across all opportunities
            if not opportunity_id:
                org_data = get_org_data(self.request)
                opportunities = org_data.get("opportunities", [])
                for opp in opportunities:
                    opp_id = opp.get("id")
                    if opp_id:
                        visit_data = data_access.get_visit_data(visit_id, opportunity_id=opp_id)
                        if visit_data:
                            opportunity_id = opp_id
                            org_slug = opp.get("organization", "")
                            break
            else:
                # Get org_slug from user's org_data
                org_data = get_org_data(self.request)
                opportunities = org_data.get("opportunities", [])
                for opp in opportunities:
                    if opp.get("id") == opportunity_id:
                        org_slug = opp.get("organization", "")
                        break
                visit_data = data_access.get_visit_data(visit_id, opportunity_id=opportunity_id)

            if not visit_data or not opportunity_id or not org_slug:
                context["error"] = f"Visit {visit_id} not found or you don't have access to it."
                return context

            # Validate that we have all required components for the URL
            if not org_slug.strip():
                context["error"] = f"Unable to determine organization for visit {visit_id}."
                return context

            # Fetch HTML from Connect production
            production_url = settings.CONNECT_PRODUCTION_URL.rstrip("/")
            visit_detail_url = (
                f"{production_url}/a/{org_slug}/opportunity/{opportunity_id}/user_visit_details/{visit_id}/"
            )

            try:
                http_client = httpx.Client(
                    headers={"Authorization": f"Bearer {access_token}"},
                    timeout=30.0,
                    follow_redirects=True,
                )
                response = http_client.get(visit_detail_url)
                http_client.close()

                if response.status_code == 200:
                    # Extract the visit detail HTML from the response
                    html_content = response.text

                    # Extract the visit-details div content
                    # Find the opening tag of div with id="visit-details"
                    opening_tag_pattern = r'<div[^>]*id=["\']visit-details["\'][^>]*>'
                    opening_match = re.search(opening_tag_pattern, html_content, re.IGNORECASE)

                    if opening_match:
                        start_pos = opening_match.start()
                        # Find the matching closing </div> tag by counting nested divs
                        div_count = 0
                        pos = start_pos
                        while pos < len(html_content):
                            # Check for opening div tag (but skip HTML comments)
                            if html_content[pos : pos + 4] == "<div":
                                # Make sure it's not a closing tag, comment, or script/style tag
                                if (
                                    pos + 4 < len(html_content)
                                    and html_content[pos + 1] != "/"
                                    and not html_content[pos : pos + 9].startswith("<!--")
                                ):
                                    div_count += 1
                            # Check for closing div tag
                            elif html_content[pos : pos + 6] == "</div>":
                                div_count -= 1
                                if div_count == 0:
                                    end_pos = pos + 6
                                    context["visit_detail_html"] = html_content[start_pos:end_pos]
                                    break
                            pos += 1
                        else:
                            # Couldn't find matching closing tag, use a simple fallback
                            # Try to find the div with x-data containing slides
                            slides_match = re.search(
                                r'<div[^>]*x-data=["\'][^>]*slides[^>]*>', html_content, re.IGNORECASE
                            )
                            if slides_match:
                                context["visit_detail_html"] = html_content[slides_match.start() :]
                            else:
                                context["visit_detail_html"] = html_content
                    else:
                        # Fallback: try to find div with x-data containing "slides"
                        slides_match = re.search(
                            r'<div[^>]*x-data=["\'][^>]*slides[^>]*>', html_content, re.IGNORECASE
                        )
                        if slides_match:
                            context["visit_detail_html"] = html_content[slides_match.start() :]
                        else:
                            # Last resort: use body content or full HTML
                            body_match = re.search(r"<body[^>]*>(.*?)</body>", html_content, re.DOTALL | re.IGNORECASE)
                            if body_match:
                                context["visit_detail_html"] = body_match.group(1)
                            else:
                                context["visit_detail_html"] = html_content

                    context["visit_id"] = visit_id
                else:
                    logger.error(f"Failed to fetch visit detail: {response.status_code} - {response.text[:200]}")
                    context["error"] = f"Failed to load visit details (HTTP {response.status_code})"
            except httpx.RequestError as e:
                logger.error(f"Error fetching visit detail: {str(e)}")
                context["error"] = f"Error connecting to Connect production: {str(e)}"
            except Exception as e:
                logger.error(f"Unexpected error: {str(e)}")
                context["error"] = f"Unexpected error: {str(e)}"

        finally:
            data_access.close()

        return context


class AIAgentsListAPIView(LoginRequiredMixin, View):
    """API endpoint for listing available AI review agents."""

    def get(self, request):
        """
        Get available AI agents and their metadata.

        Response:
            {
                "agents": [
                    {
                        "agent_id": str,
                        "name": str,
                        "description": str,
                        "result_actions": {...},
                        "auto_apply_result": bool
                    },
                    ...
                ]
            }
        """
        from connect_labs.labs.ai_review_agents.registry import list_agents

        agents_data = []
        for agent_id, agent_class in list_agents():
            agents_data.append(
                {
                    "agent_id": agent_id,
                    "name": agent_class.name,
                    "description": agent_class.description,
                    "result_actions": agent_class.result_actions,
                    # The agent's default disposition — used by the creation UI to
                    # pre-select which verdicts auto-apply (vs flag-only).
                    "auto_apply_result": getattr(agent_class, "auto_apply_result", False),
                    # Declarative settings the wizard renders for this agent (e.g. the
                    # scale agent's "Manual Scale Value" form-field picker).
                    "config_fields": getattr(agent_class, "config_fields", []),
                }
            )

        return JsonResponse({"agents": agents_data})


class WorkflowSessionsAPIView(LoginRequiredMixin, View):
    """API endpoint to get audit sessions linked to a workflow run."""

    def get(self, request, workflow_run_id):
        """
        Get all audit sessions created by a workflow run.

        Sessions are linked via labs_record_id pointing to the workflow run.

        Response:
            {
                "success": bool,
                "sessions": [
                    {
                        "id": int,
                        "title": str,
                        "status": str,
                        "overall_result": str | null,
                        "opportunity_name": str,
                        "description": str,
                        "visit_count": int,
                        "flw_username": str,
                        "flw_display_name": str,
                        "assessment_stats": {
                            "total": int,
                            "pass": int,
                            "fail": int,
                            "duplicate_fake": int,
                            "pending": int,
                            "ai_match": int,
                            "ai_no_match": int,
                            "ai_error": int,
                            "ai_pending": int
                        },
                        "workflow_run_id": int
                    },
                    ...
                ]
            }
        """
        try:
            data_access = AuditDataAccess(request=request)
            try:
                sessions = data_access.get_sessions_by_workflow_run(workflow_run_id)
                session_dicts = [s.to_summary_dict() for s in sessions]

                # Fetch FLW display names and add to each session. A
                # program-scoped workflow run's linked sessions can span
                # MULTIPLE opportunities (see get_sessions_by_workflow_run's
                # program fan-out) — resolve names per distinct opportunity
                # present in the results, not just the first session's.
                if session_dicts:
                    opp_ids = {sd.get("opportunity_id") for sd in session_dicts if sd.get("opportunity_id")}
                    if opp_ids:
                        try:
                            flw_names = {}
                            for opp_id in opp_ids:
                                flw_names.update(data_access.get_flw_names(opp_id))
                            for session_dict in session_dicts:
                                username = session_dict.get("flw_username", "")
                                session_dict["flw_display_name"] = flw_names.get(username, username)
                        except Exception as e:
                            logger.warning(f"Failed to fetch FLW names: {e}")
                            # Fall back to username if fetch fails
                            for session_dict in session_dicts:
                                session_dict["flw_display_name"] = session_dict.get("flw_username", "")

                return JsonResponse(
                    {
                        "success": True,
                        "sessions": session_dicts,
                    }
                )
            finally:
                data_access.close()
        except Exception:
            logger.exception("Error fetching workflow sessions")
            return JsonResponse({"success": False, "error": "An internal error occurred"}, status=500)


#: ``?include=images`` on a sessions-summary endpoint adds these per-image rows.
SUMMARY_IMAGE_FIELDS = (
    "visit_id",
    "blob_id",
    "question_id",
    "result",
    "notes",
    "ai_result",
    "ai_notes",
    "ai_confidence",
    "duplicate_group",
    "username",
    "visit_date_sort",
    "image_url",
)


def _session_image_rows(session) -> list[dict]:
    """One lean row per image in an audit session, read from the session record alone.

    The same images, in the same order, as ``ExperimentBulkAssessmentDataView``
    lists them (stored image metadata first, then assessments with no stored
    metadata, under the session's own image filter), but only the fields in
    ``SUMMARY_IMAGE_FIELDS``. It makes no further calls: no visit fetch, no
    opportunity or worker-name lookup, no prior-audit or duplicate history. So a
    report comparing verdicts across a whole programme can read every image in
    ONE sessions-summary request instead of one bulk-data request per session.
    Case details (child name, date of birth, household) are deliberately left out.
    """
    opportunity_id = session.opportunity_id
    visit_images = session.data.get("visit_images", {}) or {}
    image_filter_paths = {
        r.get("image_path", "") for r in session.data.get("related_fields", []) or [] if r.get("filter_by_image")
    }

    rows = []
    for visit_id in session.visit_ids or []:
        images_metadata = visit_images.get(str(visit_id), []) or []
        if image_filter_paths:
            images_metadata = [img for img in images_metadata if img.get("question_id") in image_filter_paths]
        if not images_metadata:
            continue

        first_image = images_metadata[0]
        username = first_image.get("username", "")
        visit_date_raw = first_image.get("visit_date", "")
        visit_date_dt = parse_datetime(visit_date_raw) if visit_date_raw else None
        if visit_date_dt and timezone.is_naive(visit_date_dt):
            visit_date_dt = timezone.make_aware(visit_date_dt, _stdlib_timezone.utc)
        visit_date_sort = timezone.localtime(visit_date_dt).isoformat() if visit_date_dt else ""

        image_meta = {img["blob_id"]: img for img in images_metadata if img.get("blob_id")}
        assessments_map = session.get_assessments(visit_id)

        def row(blob_id, question_id, assessment):
            return {
                "visit_id": visit_id,
                "blob_id": blob_id,
                "question_id": question_id or "",
                "result": assessment.get("result") or "",
                "notes": assessment.get("notes", ""),
                "ai_result": assessment.get("ai_result", ""),
                "ai_notes": assessment.get("ai_notes", ""),
                "ai_confidence": assessment.get("ai_confidence"),
                "duplicate_group": assessment.get("duplicate_group"),
                "username": username,
                "visit_date_sort": visit_date_sort,
                "image_url": image_proxy_path(opportunity_id, blob_id, image_meta.get(blob_id)),
            }

        for blob_id, img in image_meta.items():
            rows.append(row(blob_id, img.get("question_id"), assessments_map.get(blob_id, {})))
        for blob_id, assessment in assessments_map.items():
            if blob_id not in image_meta:
                rows.append(row(blob_id, assessment.get("question_id"), assessment))
    return rows


def _include_images(request) -> bool:
    return "images" in (request.GET.get("include") or "").split(",")


def _build_audit_summary_dicts(data_access, sessions, include_images=False):
    """Serialize audit sessions for the sessions-summary endpoints (opportunity
    and program scoped), adding the fields a Photo Audit Report needs.

    On each session dict: ``auditor_username`` (who created the audit, distinct
    from the FLW audited), ``workflow_run_id`` (to tell which configured audit
    IDs matched — own id vs run id), ``opportunity_name`` (to group per
    opportunity in program scope), and ``flw_display_name`` resolved per
    distinct opportunity present (a program-scoped result spans several).
    With ``include_images``, also ``storage_opportunity_id`` and ``images``
    (``_session_image_rows``).
    """
    session_dicts = []
    for s in sessions:
        d = s.to_question_summary_dict()
        d["auditor_username"] = s.username
        d["workflow_run_id"] = s.workflow_run_id
        d["opportunity_name"] = s.opportunity_name
        if include_images:
            d["storage_opportunity_id"] = s.storage_opportunity_id
            d["images"] = _session_image_rows(s)
        session_dicts.append(d)

    opp_ids = {d.get("opportunity_id") for d in session_dicts if d.get("opportunity_id")}
    flw_names = {}
    for opp_id in opp_ids:
        try:
            flw_names.update(data_access.get_flw_names(opp_id))
        except Exception as e:  # names are a nicety; never fail the summary over them
            logger.warning(f"Failed to fetch FLW names for opp {opp_id}: {e}")
    for d in session_dicts:
        username = d.get("flw_username", "")
        d["flw_display_name"] = flw_names.get(username, username)
    return session_dicts


class OpportunityAuditSessionsSummaryAPIView(LoginRequiredMixin, View):
    """API endpoint to get every photo-audit session for an opportunity, with
    pass/fail stats disaggregated by photo question type.

    Unlike WorkflowSessionsAPIView (scoped to the sessions created by one
    specific Bulk Image Audit workflow run), this returns every AuditSession
    ever created for the opportunity regardless of which ad-hoc batch created
    it — callers reconcile sessions against their own date ranges themselves
    using each session's start_date/end_date.
    """

    def get(self, request, opp_id: int):
        """
        Get all audit sessions for an opportunity, disaggregated by photo type.

        Response:
            {
                "success": bool,
                "sessions": [
                    {
                        "id": int,
                        "flw_username": str,
                        "flw_display_name": str,
                        "opportunity_id": int,
                        "status": str,
                        "start_date": str | null,
                        "end_date": str | null,
                        "completed_at": str | null,
                        "by_question": {
                            "<question_id>": {
                                "label": str,
                                "pass": int, "fail": int, "duplicate_fake": int,
                                "pending": int, "total": int,
                                "ai_match": int, "ai_no_match": int, "ai_error": int,
                                "ai_pending": int, "ai_flags_by_label": {str: int},
                                "ai_flags_unlabeled": int
                            },
                            ...
                        }

                        NOTE the key is the ASSESSMENT's question_id, which is the
                        comparison FIELD path whenever the photo was checked against
                        one -- not the photo's own path. It cannot be joined to
                        anything image-typed; see
                        AuditSessionRecord.get_assessment_stats_by_question.
                    },
                    ...
                ]
            }
        """
        try:
            data_access = AuditDataAccess(opportunity_id=opp_id, request=request)
            try:
                sessions = data_access.get_audit_sessions()

                # Optional scoping for report callers: ``?ids=`` narrows to a
                # specific set of audits (matched by session id OR the
                # workflow-run id that created them), and ``?created_by=``
                # pins the result to one auditor's username. Both absent =
                # every session for the opportunity, as before.
                # ``?include=images`` adds each session's per-image rows.
                ids = parse_session_id_filter(request.GET.get("ids"))
                created_by = request.GET.get("created_by") or None
                sessions = filter_audit_sessions(sessions, ids=ids, created_by=created_by)

                session_dicts = _build_audit_summary_dicts(
                    data_access, sessions, include_images=_include_images(request)
                )
                return JsonResponse({"success": True, "sessions": session_dicts})
            finally:
                data_access.close()
        except Exception:
            logger.exception("Error fetching opportunity audit sessions summary")
            return JsonResponse({"success": False, "error": "An internal error occurred"}, status=500)


class AuditScopeContextAPIView(LoginRequiredMixin, View):
    """Report the caller's currently-selected labs context (set by the top-right
    context picker) so a report can scope itself to it without server-side
    rendering.

    Returns ``mode`` = "program" | "opportunity" | "none" plus the selected
    program/opportunity id and name. In opportunity mode it also surfaces the
    opportunity's PARENT program (id + name) so a report can offer a
    whole-program view alongside the single-opportunity one.
    """

    def get(self, request):
        labs_context = getattr(request, "labs_context", {}) or {}
        opportunity_id = labs_context.get("opportunity_id")
        program_id = labs_context.get("program_id")

        org_data = get_org_data(request)
        programs = org_data.get("programs", []) or []
        opportunities = org_data.get("opportunities", []) or []

        def program_name(pid):
            return next((p.get("name") for p in programs if p.get("id") == pid), None)

        opportunity_name = None
        if opportunity_id is not None:
            opp = next((o for o in opportunities if o.get("id") == opportunity_id), None)
            opportunity_name = (opp or {}).get("name")
            # Surface the opp's parent program even when only an opp is selected.
            if program_id is None:
                program_id = (opp or {}).get("program")

        if opportunity_id is not None:
            mode = "opportunity"
        elif program_id is not None:
            mode = "program"
        else:
            mode = "none"

        return JsonResponse(
            {
                "success": True,
                "mode": mode,
                "program_id": program_id,
                "program_name": program_name(program_id) if program_id is not None else None,
                "opportunity_id": opportunity_id,
                "opportunity_name": opportunity_name,
            }
        )


class ProgramAuditSessionsSummaryAPIView(LoginRequiredMixin, View):
    """Program-scoped variant of OpportunityAuditSessionsSummaryAPIView.

    Builds a PROGRAM-scoped AuditDataAccess so ``get_audit_sessions`` fans out
    across every member opportunity of the program (the audit layer resolves
    them from the caller's org data — so this is naturally limited to opps the
    caller can access). Each returned session carries its own
    ``opportunity_id``/``opportunity_name`` so a report can group per
    opportunity and pool a program total. Same ``?ids=`` / ``?created_by=``
    filters as the opportunity endpoint.
    ``?include=images`` adds each session's per-image rows (``_session_image_rows``).
    """

    def get(self, request, program_id: int):
        try:
            data_access = AuditDataAccess(program_id=program_id, request=request)
            try:
                sessions = data_access.get_audit_sessions()
                ids = parse_session_id_filter(request.GET.get("ids"))
                created_by = request.GET.get("created_by") or None
                sessions = filter_audit_sessions(sessions, ids=ids, created_by=created_by)
                session_dicts = _build_audit_summary_dicts(
                    data_access, sessions, include_images=_include_images(request)
                )
                return JsonResponse({"success": True, "sessions": session_dicts})
            finally:
                data_access.close()
        except Exception:
            logger.exception("Error fetching program audit sessions summary")
            return JsonResponse({"success": False, "error": "An internal error occurred"}, status=500)


class AIReviewAPIView(LoginRequiredMixin, View):
    """API endpoint for running AI review agents on assessments.

    Note: For listing available agents, use AIAgentsListAPIView at /api/ai-agents/
    """

    def post(self, request, session_id):
        """
        Run AI review on one or more assessments.

        Request body (JSON):
            {
                "assessments": [
                    {
                        "visit_id": int,
                        "blob_id": str,
                        "reading": str  # The value to validate (e.g., weight reading)
                    },
                    ...
                ],
                "agent_id": str  # Optional, defaults to "scale_validation"
            }

        Response:
            {
                "results": [
                    {
                        "visit_id": int,
                        "blob_id": str,
                        "ai_result": "match" | "no_match" | "error",
                        "ai_notes": str  # Details about the result
                    },
                    ...
                ]
            }
        """
        try:
            data = json.loads(request.body)
            assessments = data.get("assessments", [])
            agent_id = data.get("agent_id", "scale_validation")
            opportunity_id = data.get("opportunity_id")

            if not assessments:
                return JsonResponse({"error": "No assessments provided"}, status=400)

            if not opportunity_id:
                return JsonResponse({"error": "opportunity_id is required"}, status=400)

            # Import the agent registry
            from connect_labs.labs.ai_review_agents.registry import get_agent

            # Get the agent
            try:
                agent = get_agent(agent_id)
            except KeyError as e:
                return JsonResponse({"error": str(e)}, status=400)

            import base64

            # Initialize data access for image fetching (only used if image_base64 not provided)
            data_access = AuditDataAccess(opportunity_id=opportunity_id, request=request)

            results = []
            try:
                for assessment in assessments:
                    visit_id = assessment.get("visit_id")
                    blob_id = assessment.get("blob_id")
                    reading = assessment.get("reading", "")
                    image_base64 = assessment.get("image_base64")

                    if not visit_id or not blob_id:
                        results.append(
                            {
                                "visit_id": visit_id,
                                "blob_id": blob_id,
                                "ai_result": "error",
                                "ai_notes": "Missing visit_id or blob_id",
                            }
                        )
                        continue

                    if not reading:
                        results.append(
                            {
                                "visit_id": visit_id,
                                "blob_id": blob_id,
                                "ai_result": "error",
                                "ai_notes": "No reading value - configure related_fields to extract",
                            }
                        )
                        continue

                    try:
                        # Use provided base64 image or fetch from Connect API
                        if image_base64:
                            image_bytes = base64.b64decode(image_base64)
                        else:
                            image_bytes = data_access.download_image_from_connect(blob_id, opportunity_id)

                        # Run AI review using shared utility
                        from connect_labs.audit.ai_review import run_single_ai_review_with_notes

                        ai_result, ai_notes = run_single_ai_review_with_notes(
                            agent=agent,
                            image_bytes=image_bytes,
                            reading=reading,
                            metadata={
                                "visit_id": visit_id,
                                "blob_id": blob_id,
                                "opportunity_id": opportunity_id,
                            },
                        )

                        results.append(
                            {
                                "visit_id": visit_id,
                                "blob_id": blob_id,
                                "ai_result": ai_result,
                                "ai_notes": ai_notes,
                            }
                        )

                    except Exception as e:
                        logger.error(f"AI review failed for blob_id={blob_id}: {e}")
                        results.append(
                            {
                                "visit_id": visit_id,
                                "blob_id": blob_id,
                                "ai_result": "error",
                                "ai_notes": f"Error: {str(e)}",
                            }
                        )

            finally:
                data_access.close()

            return JsonResponse({"results": results})

        except json.JSONDecodeError:
            return JsonResponse({"error": "Invalid JSON"}, status=400)
        except Exception:
            logger.exception("AI review API error")
            return JsonResponse({"error": "An internal error occurred"}, status=500)


# Discovery results for the two question-sampler endpoints below.
#
# These return FORM SCHEMA -- the image question ids and the field paths an app
# collects. That changes when someone edits the app, i.e. approximately never
# during an opportunity's life, which is what makes it cacheable at all. Contrast
# WorkflowRunView's worker list (#1301): same shape of fix, but those records carry
# live visit_count / last_active, so caching them would be wrong.
#
# Worth caching because the call is genuinely expensive on Connect's side and not
# on ours. Measured 2026-08-26: 6.8-9.2s per request, of which 6.2-8.3s is a SINGLE
# outbound call, and the audit wizard fires four concurrently (one per opportunity)
# on every load. Capping page_size to the sampler's MAX_ROWS (#1311) cut the payload
# 12.5x and bought only ~20% -- the cost is Connect generating the response, so the
# only thing left is to stop asking for it. Upstream cost is tracked separately.
#
# 15 minutes, not longer: the bound is how late a NEWLY added image question can
# show up in the audit-creation wizard. Long enough that a wizard session and the
# reloads around it are free, short enough that an app edit is not invisible for an
# afternoon.
QUESTION_DISCOVERY_CACHE_SECONDS = 900


def _question_cache_key(kind: str, opp_id: int) -> str:
    return f"audit:question-discovery:v1:{kind}:{opp_id}"


def _cached_questions(kind: str, opp_id: int):
    """Cached discovery result, or None. Never raises -- a cache that can break the
    page it was added to speed up is worse than no cache."""
    try:
        return cache.get(_question_cache_key(kind, opp_id))
    except Exception:
        logger.debug("question-discovery cache read failed for %s/%s", kind, opp_id, exc_info=True)
        return None


def _cache_questions(kind: str, opp_id: int, result) -> None:
    try:
        cache.set(_question_cache_key(kind, opp_id), result, QUESTION_DISCOVERY_CACHE_SECONDS)
    except Exception:
        logger.debug("question-discovery cache write failed for %s/%s", kind, opp_id, exc_info=True)


class OpportunityImageTypesAPIView(LoginRequiredMixin, View):
    """Discover image types from Connect blob data by sampling visits.

    Streams the visit CSV from Connect and reads just the first few rows
    that have images, then disconnects. This avoids downloading the full
    dataset (which can be 50k+ visits) just to learn a few image field names.

    GET /audit/api/opportunity/<opp_id>/image-questions/
    Response: [{id, label, path}, ...]
    """

    MAX_ROWS = 200
    STABLE_THRESHOLD = 50

    def get(self, request, opp_id: int):
        labs_oauth = request.session.get("labs_oauth", {})
        access_token = labs_oauth.get("access_token", "")
        if not access_token:
            return JsonResponse({"error": "No OAuth token"}, status=401)

        cached = _cached_questions("image", opp_id)
        if cached is not None:
            return JsonResponse(cached, safe=False)

        from connect_labs.labs.integrations.connect.export_client import ExportAPIError, export_failure_level
        from connect_labs.labs.integrations.connect.factory import get_export_client

        endpoint = f"/export/opportunity/{opp_id}/user_visits/"
        # page_size, or the sampler asks for 2500 and reads 200 of them. The export
        # client defaults to DEFAULT_PAGE_SIZE=2500, and `partial_ok` only saves the
        # SECOND page -- the first one is fetched in full before a single row is
        # examined. So this endpoint spent ~5s waiting on Connect to build and ship
        # 12x more image-bearing visits than MAX_ROWS can ever look at, on every call.
        # Measured 2026-08-26: 6.9-8.9s per request, avg 4.8-5.2s of it in outbound
        # wait on ONE call, fired four times concurrently (one per opportunity) by
        # the audit wizard. `paginate` uses setdefault, so an explicit value wins.
        params = {"images": "true", "page_size": self.MAX_ROWS}

        seen_question_ids: set[str] = set()
        rows_with_images = 0
        rows_processed = 0
        stop_early = False

        try:
            with get_export_client(
                opportunity_id=opp_id,
                access_token=access_token,
                timeout=60.0,
            ) as client:
                # partial_ok: this is a sampler — it stops as soon as the set of
                # question ids goes stable. Without the flag the resulting
                # GeneratorExit is audited as a failed bulk-PHI export.
                for page in client.paginate(endpoint, params=params, partial_ok=True):
                    for record in page:
                        rows_processed += 1
                        if rows_processed > self.MAX_ROWS:
                            stop_early = True
                            break

                        images = record.get("images") or []
                        if not images:
                            continue

                        form_json = record.get("form_json") or {}
                        if not isinstance(form_json, dict):
                            form_json = {}

                        visit_data = {"images": images, "form_json": form_json}
                        extracted = extract_images_with_question_ids(visit_data)
                        new_found = False
                        for img in extracted:
                            qid = img.get("question_id")
                            if qid and qid not in seen_question_ids:
                                seen_question_ids.add(qid)
                                new_found = True

                        rows_with_images += 1
                        if not new_found and rows_with_images >= self.STABLE_THRESHOLD:
                            stop_early = True
                            break

                    if stop_early:
                        break

        except ExportAPIError as e:
            logger.log(export_failure_level(e), f"[ImageTypes] Connect export API failure for opp {opp_id}: {e}")
            return JsonResponse({"error": "Connect API error"}, status=502)
        except Exception:
            logger.exception("[ImageTypes] Failed to discover image types for opp %s", opp_id)
            return JsonResponse({"error": "An internal error occurred"}, status=500)

        result = [{"id": qid, "label": qid.rsplit("/", 1)[-1], "path": qid} for qid in sorted(seen_question_ids)]
        _cache_questions("image", opp_id, result)
        return JsonResponse(result, safe=False)


class OpportunityFieldQuestionsAPIView(LoginRequiredMixin, View):
    """Discover non-image form-field paths by sampling visits.

    Sibling of OpportunityImageTypesAPIView — same streaming sampler, but flattens
    form_json leaf scalar paths so the creation wizard can offer a real dropdown for
    agent comparison-field settings (e.g. the scale agent's "Manual Scale Value").

    GET /audit/api/opportunity/<opp_id>/field-questions/
    Response: [{id, label, path}, ...]
    """

    MAX_ROWS = 200
    STABLE_THRESHOLD = 50

    def get(self, request, opp_id: int):
        labs_oauth = request.session.get("labs_oauth", {})
        access_token = labs_oauth.get("access_token", "")
        if not access_token:
            return JsonResponse({"error": "No OAuth token"}, status=401)

        cached = _cached_questions("field", opp_id)
        if cached is not None:
            return JsonResponse(cached, safe=False)

        from connect_labs.audit.analysis_config import extract_field_paths
        from connect_labs.labs.integrations.connect.export_client import ExportAPIError, export_failure_level
        from connect_labs.labs.integrations.connect.factory import get_export_client

        endpoint = f"/export/opportunity/{opp_id}/user_visits/"
        # Same page_size cap as OpportunityImageTypesAPIView, for the same reason --
        # this sampler is a copy of that one and inherited the defect with it.
        params = {"images": "true", "page_size": self.MAX_ROWS}

        seen_paths: set[str] = set()
        rows_processed = 0
        rows_seen = 0
        stop_early = False

        try:
            with get_export_client(opportunity_id=opp_id, access_token=access_token, timeout=60.0) as client:
                # partial_ok: sampler, same as OpportunityImageTypesAPIView.
                for page in client.paginate(endpoint, params=params, partial_ok=True):
                    for record in page:
                        rows_processed += 1
                        if rows_processed > self.MAX_ROWS:
                            stop_early = True
                            break

                        form_json = record.get("form_json") or {}
                        if not isinstance(form_json, dict):
                            continue

                        new_found = False
                        for p in extract_field_paths(form_json):
                            if p not in seen_paths:
                                seen_paths.add(p)
                                new_found = True

                        rows_seen += 1
                        if not new_found and rows_seen >= self.STABLE_THRESHOLD:
                            stop_early = True
                            break

                    if stop_early:
                        break

        except ExportAPIError as e:
            logger.log(export_failure_level(e), f"[FieldTypes] Connect export API failure for opp {opp_id}: {e}")
            return JsonResponse({"error": "Connect API error"}, status=502)
        except Exception:
            logger.exception("[FieldTypes] Failed to discover field types for opp %s", opp_id)
            return JsonResponse({"error": "An internal error occurred"}, status=500)

        result = [{"id": p, "label": p.rsplit("/", 1)[-1], "path": p} for p in sorted(seen_paths)]
        _cache_questions("field", opp_id, result)
        return JsonResponse(result, safe=False)


class OpportunityDeliverUnitTypesAPIView(LoginRequiredMixin, View):
    """List distinct deliver unit types seen in an opportunity's visits.

    Backs the "Deliver Unit Type" filter dropdown in the audit creation wizard
    (Step 3). Uses the raw visit cache (populated on demand if missing).

    Connect never exposes a deliver-unit display name via its export API — only
    the numeric FK id — so "deliver unit type" is derived from the submitted
    form's own display name (form.@name in form_json), which is a stable,
    human-readable proxy since each deliver unit maps to one form.

    GET /audit/api/opportunity/<opp_id>/deliver-unit-types/
    Response: ["Deliver Unit Name 1", "Deliver Unit Name 2", ...]
    """

    def get(self, request, opp_id: int):
        data_access = AuditDataAccess(opportunity_id=opp_id, request=request)
        try:
            deliver_unit_types = data_access.get_deliver_unit_types(opp_id)
            return JsonResponse(deliver_unit_types, safe=False)
        except Exception:
            logger.exception("[DeliverUnitTypes] Failed to list deliver unit types for opp %s", opp_id)
            return JsonResponse({"error": "An internal error occurred"}, status=500)
        finally:
            data_access.close()
