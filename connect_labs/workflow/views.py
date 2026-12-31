"""
Workflow views for dynamic AI-generated workflows.

These views handle listing, viewing, and executing workflows that are stored
as LabsRecord objects with React component code for rendering.
"""

import contextlib
import contextvars
import hashlib
import json
import logging
import re
import time
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor, as_completed

import httpx
from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.cache import cache
from django.http import HttpResponse, HttpResponseRedirect, JsonResponse, StreamingHttpResponse
from django.utils import timezone as dj_timezone
from django.views import View
from django.views.decorators.http import require_GET, require_http_methods, require_POST
from django.views.generic import TemplateView

from connect_labs.audit.data_access import AuditDataAccess
from connect_labs.flags.data_access import FlagsDataAccess
from connect_labs.labs import s3_export
from connect_labs.labs.analysis.sse_streaming import BaseSSEStreamView
from connect_labs.labs.context import CONTEXT_PARAMS, denied_context, get_org_data, validate_context_access
from connect_labs.labs.integrations.connect.api_client import LabsAPIError
from connect_labs.labs.presentation import is_present_mode
from connect_labs.tasks.data_access import TaskDataAccess
from connect_labs.utils.feature_access import can_create_from_template, get_allowed_templates
from connect_labs.workflow import declared_reads, public_shares
from connect_labs.workflow.cache_warm import WarmSlot, warming_progress, warming_response
from connect_labs.workflow.data_access import (
    PIPELINE_LOAD_VALUES,
    PipelineDataAccess,
    PipelineNotReadable,
    WorkflowDataAccess,
    accepted_after_completion,
    program_drive_scope,
)
from connect_labs.workflow.page_mode import is_page as _is_page
from connect_labs.workflow.pipeline_reads import (
    pipeline_rows_slot,
    probe_cchq_access,
    queue_fill,
    read_pipeline_data,
    read_pipeline_rows,
    unfillable_reason,
)
from connect_labs.workflow.public_share_views import share_list_context
from connect_labs.workflow.templates import (
    MULTI_OPTION_COERCERS,
    TEMPLATES,
    companion_links,
)
from connect_labs.workflow.templates import create_workflow_from_template as create_from_template
from connect_labs.workflow.templates import (
    definition_supports_default_run,
    schedule_options_for_definition,
    template_groups,
    with_inherited_config_flags,
)
from connect_labs.workflow.templates.weekly_dual_track_audit import CLASSIFIER_KEYS
from connect_labs.workflow.visit_cache import visit_warm_slot

logger = logging.getLogger(__name__)


def _read_failed(exc: Exception, what: str, log_message: str, *log_args) -> JsonResponse:
    """The JSON answer to a read that raised. Call it from the ``except`` block.

    Connect answers 404 for a scope or record that is not there OR is not this person's
    to read, and the records client raises that rather than returning None. It is an
    answer, not a labs fault: pass it on as a 404. Anything else is logged and is a 500.
    """
    if isinstance(exc, LabsAPIError) and exc.status_code == 404:
        logger.info(f"{log_message}: Connect answered 404", *log_args)
        return JsonResponse({"error": f"{what} not found, or you do not have access to it"}, status=404)
    logger.exception(log_message, *log_args)
    return JsonResponse({"error": "An internal error occurred"}, status=500)


def _coerce_int(value):
    """Return int(value) or None. Tolerates the stringified ``undefined`` /
    ``null`` a program-scoped runner sends for an absent opportunity_id — the
    record is program-owned (opportunity_id=None), so the frontend has no
    numeric opp to interpolate and older bundles wrote the literal
    ``opportunity_id=undefined``. ``int("undefined")`` used to crash pipeline
    endpoints into a generic 500 before any scope-resolution ran.
    """
    if value in (None, "", "undefined", "null"):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


# Bounds for `pipeline_rows_api`: a worker has hundreds of cases, not thousands,
# and a case has tens of weighings. Generous enough for both, small enough that no
# single call can re-create the 30 MB payload this endpoint exists to replace.
MAX_ROWS_CASE_IDS = 200
MAX_ROWS_DEFAULT_LIMIT = 5000
MAX_ROWS_HARD_LIMIT = 20000


def _run_program_hint(request) -> int | None:
    """The program a caller already knows this run might be owned by.

    Deliberately NOT named ``program_id``: that is one of
    ``labs.context.CONTEXT_PARAMS``, so putting it on a URL rewrites the
    session's ambient scope for every later request from the same page. A page
    scoped to one opportunity that merely wants to READ a program-owned run must
    not thereby become program-scoped — its own opportunity-scoped calls would
    then start missing.

    Untrusted by construction, exactly like ``audit.views._session_opportunity_hint``:
    it is a hint, not an authorization. The retry still goes out with the caller's
    own token and the server still runs its per-user check, so a wrong value costs
    one request and a forged one buys nothing. Anything unparseable is dropped.

    Except where there is no server-side check: a LABS-ONLY program routes to the
    local records backend, which filters by scope, never by user. So the hint is
    put through the same validation the middleware applies to a program_id on a
    URL (``validate_context_access``, which refuses another tenant's labs-only
    program) and dropped when that refuses it.
    """
    return _validated_program_id(
        request, _coerce_int(request.POST.get("owning_program_id") or request.GET.get("owning_program_id"))
    )


def _validated_program_id(request, program_id: int | None) -> int | None:
    """``program_id`` if this user may scope to it, as the context middleware decides
    for a URL param (a program in their OAuth data, or a pass-through to a real
    Connect program the downstream API then checks), else None. A labs-only program
    the user cannot reach is refused here, because nothing downstream would."""
    if program_id is None:
        return None
    try:
        validated = validate_context_access(request, {"program_id": program_id})
    except Exception:  # noqa: BLE001 -- unvalidated means unused, never trusted
        logger.warning("Could not validate program scope %s", program_id, exc_info=True)
        return None
    return program_id if validated.get("program_id") == program_id else None


def _program_in_oauth_data(request, program_id: int | None) -> bool:
    """Whether ``program_id`` is one of the user's own programs in their cached OAuth
    data -- the only scope proven for this user without a downstream call. A
    validated pass-through id is NOT: the records API checks it on read, but a
    shared cache would answer before that read."""
    if program_id is None:
        return False
    programs = (get_org_data(request) or {}).get("programs", []) or []
    return any(p.get("id") == program_id for p in programs)


def _opportunity_in_oauth_data(request, opportunity_id: int | None) -> bool:
    """The opportunity equivalent of ``_program_in_oauth_data``."""
    if opportunity_id is None:
        return False
    opportunities = (get_org_data(request) or {}).get("opportunities", []) or []
    return any(o.get("id") == opportunity_id for o in opportunities)


def _validated_opportunity_id(request, opportunity_id: int | None) -> int | None:
    """The same validation as ``_validated_program_id``, for an opportunity id."""
    if opportunity_id is None:
        return None
    try:
        validated = validate_context_access(request, {"opportunity_id": opportunity_id})
    except Exception:  # noqa: BLE001 -- unvalidated means unused, never trusted
        logger.warning("Could not validate opportunity scope %s", opportunity_id, exc_info=True)
        return None
    return opportunity_id if validated.get("opportunity_id") == opportunity_id else None


def _scoped_opportunity_id(request) -> int | None:
    """The opportunity in view: the checked labs context's, else the URL's after the
    same check. The context middleware DROPS a labs-only id the user cannot reach, so
    falling back to the raw ``?opportunity_id=`` would put it straight back."""
    in_context = _coerce_int((getattr(request, "labs_context", {}) or {}).get("opportunity_id"))
    return in_context or _validated_opportunity_id(request, _coerce_int(request.GET.get("opportunity_id")))


def _scoped_program_id(request) -> int | None:
    """``_scoped_opportunity_id`` for a program."""
    in_context = _coerce_int((getattr(request, "labs_context", {}) or {}).get("program_id"))
    return in_context or _validated_program_id(request, _coerce_int(request.GET.get("program_id")))


def _resolve_pipeline_definition(pipeline_access, pipeline_id, opp_ids=None, request=None, access_token=None):
    """Look up a pipeline definition, retrying across every opportunity a
    multi-opp workflow spans.

    Pipeline records are individually opportunity-owned regardless of which
    opportunity/program owns the *workflow* that references them (see
    WorkflowDataAccess.get_pipeline_data's "don't forward program_id" note
    a few lines up from its own PipelineDataAccess construction). Callers
    scope `pipeline_access` to a single opportunity — for a program-owned
    workflow that's an arbitrary member of definition.opportunity_ids
    (whichever the caller picked as its scope fallback), which 404s for a
    pipeline owned by any OTHER spanned opportunity. Retry with a
    freshly-scoped PipelineDataAccess for each remaining opp before giving
    up, so "reuse an existing opportunity-owned pipeline under a new
    program-owned workflow" (the normal, recommended way to build one)
    doesn't silently 404 depending on which opp happens to own it.

    Connect's 404 reaches here as a raised LabsAPIError, not as None. If every
    scope answers that way it leaves as one `PipelineNotReadable`, never as None:
    a caller that went on without the pipeline would show or freeze empty figures.
    """
    not_found = None

    def read(access):
        nonlocal not_found
        try:
            return access.get_definition(pipeline_id)
        except LabsAPIError as exc:
            if exc.status_code != 404:
                raise
            not_found = exc
            return None

    def give_up():
        if not_found is not None:
            raise PipelineNotReadable(pipeline_id, pipeline_access.pipeline_homes.get(int(pipeline_id))) from not_found
        return None

    definition = read(pipeline_access)
    if definition:
        return definition
    if not opp_ids or len(opp_ids) <= 1 or not request or not access_token:
        return give_up()
    for opp_id in opp_ids:
        if opp_id == pipeline_access.opportunity_id:
            continue
        retry_access = PipelineDataAccess(request=request, access_token=access_token, opportunity_id=int(opp_id))
        retry_access.pipeline_homes = pipeline_access.pipeline_homes
        definition = read(retry_access)
        if definition:
            return definition
    return give_up()


def _resolve_pipeline_sources_for_run(
    pipeline_access, pipeline_sources: list[dict], opp_ids=None, request=None, access_token=None
):
    """Pre-build configs for every pipeline source and topologically sort
    them so JOIN dependencies execute before their dependents.

    Returns (ordered_sources, configs_by_alias). The caller passes
    configs_by_alias to `resolve_join_hashes` and consumes ordered_sources
    in order so each pipeline runs after the pipelines its JOINs read from.

    Why topological sort matters: visits.joins[0]={"from_alias":"registrations"}
    means visits' SQL reads `labs_computed_visit_cache WHERE config_hash =
    <registrations_hash>`. If registrations hasn't run yet that cache slot is
    empty and visits' JOIN returns NULL for every joined field — silent
    correctness gap, not an error. Running registrations FIRST populates the
    slot before visits queries it.

    `opp_ids`/`request`/`access_token` are optional — pass them (a multi-opp
    workflow's spanned opportunities) so a pipeline owned by a different opp
    than `pipeline_access`'s own scope still resolves; see
    `_resolve_pipeline_definition`. Omit them to keep the old single-scope
    lookup (harmless for pipelines that already match `pipeline_access`'s
    scope, which covers every existing caller before this parameter existed).

    Edge cases:
    - A pipeline whose schema can't be loaded is excluded from the topo sort
      and appended at the end so the rest of the workflow still progresses.
      The streaming loop will surface the per-pipeline error from its own
      definition lookup.
    - Cycles (rare, would mean two pipelines JOIN each other) fall through to
      definition order rather than infinite-looping. Worth detecting later.
    """
    # Build {alias: (source, config)} keeping insertion order for tie-breaking
    pipeline_meta: dict[str, dict] = {}
    configs_by_alias: dict = {}
    for source in pipeline_sources:
        pid = source.get("pipeline_id")
        alias = source.get("alias", f"pipeline_{pid}")
        if not pid:
            continue
        pipeline_def = _resolve_pipeline_definition(
            pipeline_access, pid, opp_ids=opp_ids, request=request, access_token=access_token
        )
        if not pipeline_def or not pipeline_def.schema:
            # Defer surfacing — the streaming loop emits a per-pipeline
            # "Pipeline not found" event for this case.
            pipeline_meta[alias] = {"source": source, "config": None}
            continue
        try:
            cfg = pipeline_access._schema_to_config(pipeline_def.schema, pid)
            pipeline_meta[alias] = {"source": source, "config": cfg}
            configs_by_alias[alias] = cfg
        except Exception:
            logger.exception("[PipelineSort] Failed to build config for pipeline %s (%s)", pid, alias)
            pipeline_meta[alias] = {"source": source, "config": None}

    # Topological order: a pipeline depends on every JOIN's from_alias. Use
    # a simple DFS-based topo sort with cycle protection (cycles fall back
    # to insertion order).
    visited: set[str] = set()
    visiting: set[str] = set()
    ordered_aliases: list[str] = []

    def _visit(alias: str):
        if alias in visited or alias in visiting:
            return
        visiting.add(alias)
        cfg = configs_by_alias.get(alias)
        if cfg is not None:
            for j in getattr(cfg, "joins", None) or []:
                if j.from_alias in pipeline_meta:
                    _visit(j.from_alias)
        visiting.discard(alias)
        visited.add(alias)
        ordered_aliases.append(alias)

    for alias in pipeline_meta:
        _visit(alias)

    ordered_sources = [pipeline_meta[a]["source"] for a in ordered_aliases]
    return ordered_sources, configs_by_alias


def _schedule_seed_value(option):
    """One schedule option's current value, shaped for the dialog's JS state.

    Kept out of the Django template because the "nothing set yet" cases are what a
    template filter gets subtly wrong: an unset integer must seed as "" so the input
    renders blank and posts back as "clear it", NOT as 0 (a cap of zero) or as the string
    "None".
    """
    if option["type"] in MULTI_OPTION_COERCERS:
        return option.get("selected") or []
    if option["type"] == "bool":
        return bool(option.get("value"))
    if option["type"] == "choice":
        # Already resolved to an offered value (or the default) by
        # schedule_options_for_definition, so a select never seeds blank.
        return option.get("value") or ""

    value = option.get("value")
    if value is None:
        return ""
    # Clamp a stored int into the option's declared range before seeding.
    #
    # The dialog posts EVERY option, so an out-of-range value already in config (set by
    # hand, or left behind by a narrowed max) would fail validation and make cadence,
    # hour and opportunities unsaveable - on a field the user never touched. Seeding a
    # legal value means they are never posting something they did not enter.
    try:
        number = int(value)
    except (TypeError, ValueError):
        return ""
    return min(max(number, option["min"]), option["max"])


class WorkflowTemplateListAPIView(LoginRequiredMixin, View):
    """API endpoint to list available workflow templates."""

    def get(self, request):
        """Return list of workflow templates with metadata for UI rendering,
        and the picker's groups in display order."""
        return JsonResponse({"templates": get_allowed_templates(request.user), "groups": template_groups()})


def sandboxed_run_links(request) -> HttpResponse:
    """The workflow list as a sandboxed workflow gets it: only links to the runs of
    the workflows it declares (declared_reads), in the scope of the request, and
    nothing else of the list page (no CSRF token, no names of other workflows).

    Old dashboards find run ids by reading the list page (``/labs/workflow/<def>/run/
    ?run_id=<run>`` links, ``Run #<id>`` and its date); this is that, cut to what the
    reader may read. Spec: "Every live copy runs sandboxed".
    """
    from django.utils.html import escape

    readable = declared_reads.readable_for(request) or set()
    runs = []
    if readable:
        access = WorkflowDataAccess(request=request)
        try:
            runs = declared_reads.filter_runs(request, access.list_runs())
        except Exception:  # noqa: BLE001 -- nothing listed rather than a 500
            logger.warning("sandbox: could not list runs for the run links", exc_info=True)
            runs = []
        finally:
            access.close()
    rows = []
    for run in sorted(runs, key=lambda r: r.id, reverse=True):
        definition_id = (run.data or {}).get("definition_id")
        created = str((run.data or {}).get("created_at") or "")[:10]
        rows.append(
            f'<li><a href="/labs/workflow/{int(definition_id)}/run/?run_id={int(run.id)}">'
            f"Run #{int(run.id)}</a> {escape(created)}</li>"
        )
    body = "<!doctype html><title>Runs</title><ul>" + "".join(rows) + "</ul>"
    response = HttpResponse(body, content_type="text/html; charset=utf-8")
    response["Cache-Control"] = "no-store"
    return response


class WorkflowListView(LoginRequiredMixin, TemplateView):
    """List all workflow definitions the user can access."""

    template_name = "workflow/list.html"

    def get(self, request, *args, **kwargs):
        # A request the sandbox host makes for a framed workflow (X-Labs-Sandbox-For)
        # gets only the run links of what that workflow declares, never the page.
        if declared_reads.reader(request) is not None:
            return sandboxed_run_links(request)
        return super().get(request, *args, **kwargs)

    def _prefetch_pipeline_cache(self, pipeline_access, opportunity_ids=None):
        """Seed the per-request pipeline cache with ONE list call instead of one
        round-trip per pipeline.

        The list view only needs each pipeline's *name*, but the LabsRecord API
        lives on production Connect, so the old per-id ``get_definition`` loop cost
        one sequential HTTPS call per distinct pipeline. Page time was therefore
        ``2 + N`` outbound calls: measured at 6.6-10.1s for a user with 10
        pipelines and up to 68s for one with 22 (2026-08-26 telemetry, 263 loads
        over 5s across 12 users in a week). ``list_definitions`` returns the whole
        in-scope set in a single call, which makes the page cost constant.

        Anything NOT in scope (a cross-opp or shared pipeline) is simply absent
        from the returned dict, so ``_build_workflow_row`` still falls through to
        its per-id fetch and its ``Pipeline {id}`` fallback for those. A failure
        here degrades to the old behaviour rather than breaking the page.
        """
        # Pipeline definitions are OPPORTUNITY-owned. A program-scoped list therefore
        # matches nothing, which is why this prefetch was a silent no-op in program
        # mode: #1309's logging measured `scope=program_id=217 prefetched=0 ids=[]` on
        # every one of five real user loads, while each referenced pipeline resolved
        # fine on a per-id call carrying the identical scope string. Opportunity mode
        # was unaffected (`scope=opportunity_id=2190 prefetched=1`), which is why the
        # original fix looked like it worked.
        #
        # So in program mode, sweep the program's member opportunities instead. Same
        # single client, one call per opportunity -- and a program has far fewer
        # opportunities than its workflows have pipelines (4 vs 15 on program 217),
        # which is the whole win.
        scopes = list(opportunity_ids) if opportunity_ids else [None]
        cache = {}
        for scope in scopes:
            try:
                for d in pipeline_access.list_definitions(opportunity_id=scope):
                    cache[d.id] = d
            except Exception:
                # Degrade to per-id loads for whatever this scope would have covered,
                # rather than losing the scopes that already succeeded.
                logger.warning(
                    "Pipeline prefetch failed for scope %s; falling back to per-id loads",
                    scope,
                    exc_info=True,
                )
        # Diagnostic, not decoration. On 2026-08-26 this prefetch shipped, deployed,
        # and did NOTHING in program mode: a `/labs/workflow/` load at 13:40 UTC made
        # the list call and then 15 per-id calls anyway. It did not raise, and no
        # per-id fetch failed -- the prefetched set and the referenced set were simply
        # DISJOINT, so every lookup fell through and the page cost was unchanged.
        #
        # Which of those two sets is wrong cannot be read from the outside: the miss
        # looks identical whether the prefetch came back empty or came back full of
        # the wrong records. `BaseDataAccess` needs an OAuth token from a user session,
        # so a management shell cannot reproduce the call either.
        #
        # Log what it actually got, so the next program-mode page load answers it
        # instead of the next guess doing so. See #1302; remove once that lands.
        logger.info(
            "[pipeline-prefetch] scope=%s prefetched=%d ids=%s",
            getattr(pipeline_access, "program_id", None)
            and f"program_id={pipeline_access.program_id}"
            or f"opportunity_id={getattr(pipeline_access, 'opportunity_id', None)}",
            len(cache),
            sorted(cache)[:40],
        )
        return cache

    def _build_workflow_row(self, definition, runs, pipeline_access, pipeline_cache, schedules_by_def):
        """Enrich one definition into a template row: sorted runs + pipeline names
        + scheduling info.

        Shared by opp-mode and program-mode so both render identical cards.
        """
        runs = sorted(runs, key=lambda r: r.id, reverse=True)

        # Display-only period override: `period_start`/`period_end` are frozen
        # at create_run time (often the generic "+Create Run" button's ISO-week
        # default) and update_run_state deliberately never touches them ("Status
        # and period_* are managed by create_run / complete_run" -- see its
        # docstring). But several audit-window templates (weekly_dual_track_audit,
        # program_audit_creator, program_admin_report, audit_par) persist the
        # window they ACTUALLY fired into state.window_start/window_end once a
        # batch runs -- which can be a completely different range than the
        # creation-time shell period. Showing the stale creation-time period next
        # to the run's own "Audit window" (which reads state.window_start
        # directly) looks like a bug even though both values are individually
        # correct for what they represent. Prefer the fired window for display
        # once one exists; templates that never write these keys are unaffected.
        for run in runs:
            state = run.data.get("state", {}) or {}
            run.display_period_start = state.get("window_start") or run.period_start
            run.display_period_end = state.get("window_end") or run.period_end

        pipelines = []
        # A source may name where its pipeline lives (a synthetic workflow on a real
        # pipeline); read it there. Set per row -- the accessor is shared by the list.
        pipeline_access.use_sources(definition.pipeline_sources)
        for source in definition.pipeline_sources:
            pipeline_id = source.get("pipeline_id")
            alias = source.get("alias")
            if not pipeline_id:
                continue
            if pipeline_id not in pipeline_cache:
                # A miss here is one sequential HTTPS round-trip to Connect. Say so,
                # with the type, because an int/str key mismatch and a genuine
                # out-of-scope record produce the SAME miss (#1302).
                logger.info(
                    "[pipeline-prefetch] MISS id=%r (%s) definition=%s",
                    pipeline_id,
                    type(pipeline_id).__name__,
                    definition.id,
                )
                try:
                    pipeline_cache[pipeline_id] = pipeline_access.get_definition(pipeline_id)
                except Exception:
                    # Cross-opp pipeline scoping can 404; degrade to a name fallback
                    # rather than failing the whole list.
                    logger.warning("Failed to load pipeline %s for list view", pipeline_id, exc_info=True)
                    pipeline_cache[pipeline_id] = None
            pipeline_def = pipeline_cache.get(pipeline_id)
            pipelines.append(
                {
                    "id": pipeline_id,
                    "alias": alias,
                    "name": pipeline_def.name if pipeline_def else f"Pipeline {pipeline_id}",
                }
            )

        sched = schedules_by_def.get(definition.id)
        schedule_dict = None
        if sched is not None:
            schedule_dict = {
                "id": sched.id,
                "cadence": sched.cadence,
                "cadence_label": sched.get_cadence_display(),
                "hour": sched.hour,
                "day_of_week": sched.day_of_week,
                "day_of_month": sched.day_of_month,
                # Required by list.html's per-card x-data. A key missing here does not
                # render as empty -- Django returns string_if_invalid AND SKIPS the
                # filter, so `|default_if_none:6` never runs and the card emits
                # `interval_hours: ,`. That is a syntax error in the x-data object
                # literal, which kills Alpine for the whole card: the title is an
                # `x-text` inside a `<template x-if>` and simply does not render, and
                # neither do Create Run, Copy or Share. Only SCHEDULED cards were hit,
                # because the {% else %} branch hardcodes a literal.
                "interval_hours": sched.interval_hours,
                "enabled": sched.enabled,
                "last_status": sched.last_status,
            }

        schedule_options = schedule_options_for_definition(definition)
        return {
            "definition": definition,
            "runs": runs,
            "run_count": len(runs),
            "pipelines": pipelines,
            "template_type": definition.template_type,
            # page_mode.is_page, never `kind` alone: a definition made from page_blank
            # before `kind` was written onto pages is a page too.
            "is_page": _is_page(definition),
            "latest_run_id": runs[0].id if runs else 0,
            "schedulable": definition_supports_default_run(definition),
            "schedule": schedule_dict,
            # Settings the schedule dialog offers, each already carrying its choices and
            # the value currently saved on this definition. Empty for every template that
            # declares none, which leaves the dialog exactly as it was.
            "schedule_options": schedule_options,
            # The same values as a JSON literal for the dialog's Alpine state. Built here
            # rather than assembled in the template: every value is an int or list of
            # ints, and json.dumps gets the "no value set" cases right without relying on
            # Django filters to produce valid JS.
            # Unavailable options are omitted, so an option whose choices could not be
            # resolved is never posted and cannot block the rest of the schedule saving.
            "schedule_defaults_seed": json.dumps(
                {opt["key"]: _schedule_seed_value(opt) for opt in schedule_options if not opt.get("unavailable")}
            ),
        }

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)

        # Check for labs context. Mode discriminator: opportunity_id present =>
        # opportunity view; else program_id present (no opportunity_id) =>
        # program view (cross-opportunity workflows).
        labs_context = getattr(self.request, "labs_context", {})
        opportunity_id = labs_context.get("opportunity_id")
        program_id = labs_context.get("program_id")
        context["has_context"] = bool(opportunity_id or program_id)
        context["opportunity_id"] = opportunity_id
        context["opportunity_name"] = labs_context.get("opportunity_name")
        view_mode = "opportunity" if opportunity_id else ("program" if program_id else None)
        context["view_mode"] = view_mode
        # Share on a saved run's row (templates/workflow/_public_run_share.html).
        context.update(share_list_context(self.request.user))
        context["program_id"] = program_id

        # Restrict Create Workflow button based on allowed templates
        allowed_templates = get_allowed_templates(self.request.user)
        context["available_templates"] = allowed_templates
        context["can_create_workflow"] = bool(allowed_templates)
        context["workflows"] = []
        context["definitions"] = []

        if not context["has_context"]:
            return context

        try:
            if view_mode == "program":
                self._populate_program_mode(context, program_id, allowed_templates)
            else:
                self._populate_opportunity_mode(context, opportunity_id, allowed_templates)
        except Exception as e:
            logger.error(f"Failed to load workflow definitions: {e}", exc_info=True)
            context["error"] = str(e)

        return context

    def _populate_opportunity_mode(self, context, opportunity_id, allowed_templates):
        """Opportunity view: this opp's workflows, EXCLUDING any that are
        explicitly program-owned (``config.program_id`` set) — those live in the
        program view — and a nav link to this opp's program is exposed."""
        from connect_labs.workflow.data_access import PipelineDataAccess
        from connect_labs.workflow.program_view import opp_owned_definitions

        # Nav: link out to this opportunity's program view.
        org_data = get_org_data(self.request) or {}
        current_opp = next(
            (o for o in org_data.get("opportunities", []) if o.get("id") == opportunity_id),
            None,
        )
        current_program_id = (current_opp or {}).get("program")
        context["current_program_id"] = current_program_id
        if current_program_id is not None:
            context["current_program_name"] = next(
                (p.get("name") for p in org_data.get("programs", []) if p.get("id") == current_program_id),
                None,
            )

        data_access = None
        pipeline_access = None
        try:
            data_access = WorkflowDataAccess(request=self.request)
            pipeline_access = PipelineDataAccess(request=self.request)
            # Pages have no runs (page_mode.py), so the run list leaves them out.
            definitions = [d for d in data_access.list_definitions() if not _is_page(d)]

            # Program-owned workflows must not appear in an opp view.
            opp_defs = opp_owned_definitions(definitions)

            runs_by_def = {}
            for run in data_access.list_runs():
                runs_by_def.setdefault(run.data.get("definition_id"), []).append(run)

            from connect_labs.labs.models import WorkflowSchedule

            schedules_by_def = {
                s.definition_id: s
                for s in WorkflowSchedule.objects.filter(owner=self.request.user, opportunity_id=opportunity_id)
            }

            pipeline_cache = self._prefetch_pipeline_cache(pipeline_access)
            workflows_with_runs = [
                self._build_workflow_row(
                    definition,
                    runs_by_def.get(definition.id, []),
                    pipeline_access,
                    pipeline_cache,
                    schedules_by_def,
                )
                for definition in opp_defs
            ]

            context["workflows"] = workflows_with_runs
            context["definitions"] = opp_defs
        finally:
            if pipeline_access is not None:
                pipeline_access.close()
            if data_access is not None:
                data_access.close()

    def _populate_program_mode(self, context, program_id, allowed_templates):
        """Program view: workflows OWNED by this program, resolved DIRECTLY by
        program scope.

        A program-owned workflow's LabsRecord carries a program FK, so a
        program-scoped ``WorkflowDataAccess(program_id=P)`` lists exactly those
        definitions (and their program-scoped runs) in one call — no owning
        opportunity, no per-opp loop. Enrichment (runs + pipeline names) uses
        the same program-scoped DAO."""
        from connect_labs.workflow.data_access import PipelineDataAccess

        org_data = get_org_data(self.request) or {}
        context["program_name"] = next(
            (p.get("name") for p in org_data.get("programs", []) if p.get("id") == program_id),
            None,
        )
        # Nav: member opportunities the user can jump into.
        context["program_member_opps"] = [
            {"id": o["id"], "name": o.get("name")}
            for o in org_data.get("opportunities", [])
            if o.get("program") == program_id and o.get("id") is not None
        ]

        token = (self.request.session.get("labs_oauth") or {}).get("access_token")

        data_access = None
        pipeline_access = None
        try:
            data_access = WorkflowDataAccess(access_token=token, program_id=program_id)
            pipeline_access = PipelineDataAccess(access_token=token, program_id=program_id)

            # Program-scoped list: records whose program FK == this program. Pages have
            # no runs (page_mode.py), so the run list leaves them out.
            owned_defs = [d for d in data_access.list_definitions() if not _is_page(d)]

            runs_by_def: dict = {}
            for run in data_access.list_runs():
                runs_by_def.setdefault(run.data.get("definition_id"), []).append(run)

            from connect_labs.labs.models import WorkflowSchedule

            schedules_by_def = {
                s.definition_id: s
                for s in WorkflowSchedule.objects.filter(owner=self.request.user, program_id=program_id)
            }

            pipeline_cache = self._prefetch_pipeline_cache(
                pipeline_access,
                opportunity_ids=[o["id"] for o in context.get("program_member_opps") or []],
            )
            workflows_with_runs = [
                self._build_workflow_row(
                    definition,
                    runs_by_def.get(definition.id, []),
                    pipeline_access,
                    pipeline_cache,
                    schedules_by_def,
                )
                for definition in owned_defs
            ]

            context["workflows"] = workflows_with_runs
            context["definitions"] = owned_defs
        finally:
            if pipeline_access is not None:
                pipeline_access.close()
            if data_access is not None:
                data_access.close()


class PipelineListView(LoginRequiredMixin, TemplateView):
    """List all pipeline definitions the user can access."""

    template_name = "workflow/pipeline_list.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        from connect_labs.workflow.data_access import PipelineDataAccess

        # Check for labs context
        labs_context = getattr(self.request, "labs_context", {})
        context["has_context"] = bool(labs_context.get("opportunity_id") or labs_context.get("program_id"))
        context["opportunity_id"] = labs_context.get("opportunity_id")
        context["opportunity_name"] = labs_context.get("opportunity_name")

        # Get pipeline definitions
        if context["has_context"]:
            try:
                data_access = PipelineDataAccess(request=self.request)
                definitions = data_access.list_definitions()
                data_access.close()

                pipelines = []
                for definition in definitions:
                    pipelines.append(
                        {
                            "definition": definition,
                        }
                    )

                context["pipelines"] = pipelines
            except Exception as e:
                logger.error(f"Failed to load pipeline definitions: {e}")
                context["pipelines"] = []
                context["error"] = str(e)
        else:
            context["pipelines"] = []

        return context


class WorkflowDefinitionView(LoginRequiredMixin, TemplateView):
    """View workflow definition details."""

    template_name = "workflow/detail.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        definition_id = self.kwargs.get("definition_id")

        try:
            data_access = WorkflowDataAccess(request=self.request)
            definition = data_access.get_definition(definition_id)
            context["definition"] = definition
            context["definition_json"] = json.dumps(definition.data if definition else {}, indent=2)
        except Exception as e:
            logger.error(f"Failed to load workflow definition {definition_id}: {e}")
            context["error"] = str(e)

        return context


def _scope_is_reachable(request, key: str, scope_id) -> bool:
    """Whether ``scope_id`` is in the viewer's own Connect membership.

    ``labs_context`` deliberately passes an unrecognised program/opportunity id
    straight through rather than rejecting it, so its presence proves the URL
    said it -- never that the viewer can read it.
    """
    if not scope_id:
        return False
    entries = (get_org_data(request) or {}).get(key, []) or []
    return any(str(entry.get("id")) == str(scope_id) for entry in entries)


def _definition_unavailable_message(request, definition_id, opportunity_id, program_id) -> str:
    """Say whether a workflow is missing or merely out of reach -- they differ.

    Upstream, ``_get_opportunity_or_404`` / ``_get_program_or_404`` filter by the
    caller's org membership and raise ``NotFound``, so **"you may not read this"
    and "this does not exist" arrive as the same 404**. Reporting the second when
    it was the first sends people hunting for a deleted record: on 2026-08-25 a
    user signed in under a personal address that had opportunity access but not
    program access opened a program-scoped link, was told the workflow did not
    exist, and it was escalated as a missing workflow. It was there the whole
    time. (#1280)

    The sibling opportunity-recovery branch in this view already draws this
    distinction (``unauthorized_opportunity_id``); the scoped branch did not.
    """
    if program_id and not _scope_is_reachable(request, "programs", program_id):
        return (
            f"You don't have access to program {program_id}, so workflow {definition_id} "
            f"can't be loaded in this context. It may well exist -- ask whoever shared this "
            f"link to grant you access to the program, or open it under an opportunity you "
            f"do have access to. If you have more than one login, check you're using the one "
            f"your Connect access is on."
        )
    if opportunity_id and not _scope_is_reachable(request, "opportunities", opportunity_id):
        return (
            f"You don't have access to opportunity {opportunity_id}, so workflow "
            f"{definition_id} can't be loaded in this context. It may well exist -- ask "
            f"whoever shared this link to grant you access."
        )
    # The scope we are reporting may not be the one the link asked for: when a context
    # param is refused, LabsContextMiddleware strips it and the session's own selection
    # takes over, silently. Saying "not found under <the opp we fell back to>" sends
    # people looking for a deleted workflow -- the 2026-11-19 escalation, where the
    # link named opportunity 10034 and the message named 2384.
    refused = denied_context(request)
    refused_opp = refused.get("opportunity_id")
    refused_program = refused.get("program_id")
    if refused_opp and str(refused_opp) != str(opportunity_id):
        landed = f"opportunity {opportunity_id}" if opportunity_id else "your own saved context"
        return (
            f"This link asked for opportunity {refused_opp}, which your labs context can't "
            f"resolve, so you were moved to {landed} -- where workflow {definition_id} doesn't "
            f"exist. The workflow is probably fine. Either you don't have access to opportunity "
            f"{refused_opp}, or your cached access is out of date: reload the page to let labs "
            f"re-check with Connect, and if it still fails ask for access to that opportunity."
        )
    if refused_program and str(refused_program) != str(program_id):
        return (
            f"This link asked for program {refused_program}, which your labs context can't "
            f"resolve, so it was dropped -- and workflow {definition_id} doesn't exist in the "
            f"context you were left in. Reload to let labs re-check with Connect, and if it "
            f"still fails ask for access to that program."
        )
    scope = f"program {program_id}" if program_id else f"opportunity {opportunity_id}"
    message = f"Workflow definition {definition_id} not found under {scope}."
    if request.GET.get("run_id"):
        # A link that names no scope is given the session's before this page sees it, so the page
        # cannot tell which it was: say what to check.
        message += (
            " If the link you were sent did not name an opportunity or a program, labs opened it under "
            "the one you used last. Ask whoever sent it for the full link, which names the opportunity or "
            "program the run belongs to."
        )
    return message


def _page_only_panel(request, panel: dict) -> dict:
    """A page's panel grants ``page:read`` and nothing else, whichever route draws it.

    The SDK signs the page token for the route that resolved. On a route registered
    with more (the workflow run URL also grants the run scopes), the token is signed
    again for ``PAGE_ON_ANOTHER_ROUTE``, whose only scope is ``page:read``.
    """
    from connect_labs.labs.canopy import PAGE_ON_ANOTHER_ROUTE, PAGE_ONLY_SCOPES, PAGE_SCOPES

    if not panel.get("ready"):
        return panel
    from canopy_sdk.django import conf as canopy_conf

    # In the SDK's key mode the BROWSER names the page by its path, so a page at the
    # run URL would be granted the run's scopes: no panel there, fail closed (labs
    # signs its page tokens; this only guards a configuration change).
    if canopy_conf.page_mode() != canopy_conf.SIGNED:
        return {**panel, "ready": False}
    if not panel.get("page_token"):
        return panel  # an unregistered route: the mint carries no grant
    route = getattr(getattr(request, "resolver_match", None), "view_name", "") or ""
    if tuple(PAGE_SCOPES.get(route, ())) == PAGE_ONLY_SCOPES:
        return panel
    from canopy_sdk.django import conf
    from canopy_sdk.django.pages import _token_url, panel_options

    token = conf.page_tokens().issue(PAGE_ON_ANOTHER_ROUTE, request.user.pk)
    panel = {**panel, "page_token": token, "token_url": _token_url(token)}
    panel["options"] = panel_options(panel)
    return panel


class WorkflowRunView(LoginRequiredMixin, TemplateView):
    """Main UI for executing a workflow. Also handles edit mode via ?edit=true."""

    template_name = "workflow/run.html"

    def get(self, request, *args, **kwargs):
        """Render the workflow runner.

        Pre-2026-04-30 this view auto-created a run on every visit without a
        `run_id`, which silently piled up untouched run records on every
        reload. The lifecycle (see docs/plans/2026-05-04-run-state-final.md)
        removes the auto-create:

        - `?run_id=<id>` → render that specific run (in_progress or completed)
        - `?edit=true`   → preview-only, no run record involved
        - no run_id      → render the run picker (list of past runs +
                          "Start Run" button). Creating a run is now an
                          explicit user action.

        The picker is just the same template with `select_run_mode=True` —
        run.html branches on it.

        Opportunity recovery: a workflow run always belongs to a specific
        opportunity, yet the only signal this view reads is the labs context.
        The LabsContextMiddleware silently drops `opportunity_id` from the URL
        when it isn't a bare integer, so a hand-edited / copy-pasted run link
        (e.g. `?opportunity_id=1251 stacked bar chart`) lands here with no
        context and the user is told to re-pick an opportunity the URL already
        names. Before falling through to that prompt, recover the opp the
        workflow itself belongs to and redirect to the canonical URL — that way
        the middleware re-seeds the session and the address bar is corrected,
        so every downstream link and the runner JS see a clean integer.
        """
        labs_context = getattr(request, "labs_context", {}) or {}
        definition_id = self.kwargs.get("definition_id")
        own_scope = self._scope_of_labs_only_run(request, definition_id, labs_context)
        if own_scope:
            params = request.GET.copy()
            for key in CONTEXT_PARAMS:
                params.pop(key, None)
            params.update(own_scope)
            return HttpResponseRedirect(f"{request.path}?{params.urlencode()}")
        # Program-owned runs resolve by program_id (no owning opportunity), so
        # skip opp recovery entirely when the context is program-scoped.
        program_scoped = bool(labs_context.get("program_id")) and not labs_context.get("opportunity_id")
        if not labs_context.get("opportunity_id") and not program_scoped:
            recovered = self._recover_opportunity_id(definition_id)
            # Only redirect when the recovered id differs from whatever raw
            # value is already in the URL — guards against a redirect loop if a
            # future middleware change were to refuse the value.
            if recovered and (request.GET.get("opportunity_id") or "") != str(recovered):
                params = request.GET.copy()
                params["opportunity_id"] = str(recovered)
                return HttpResponseRedirect(f"{request.path}?{params.urlencode()}")
            if not recovered:
                # No opportunity to recover and no program in context -- an
                # organisation context, or none. A program report's drill links
                # name their program (`owning_program_id`), so a program-owned
                # definition is still found there: redirect into its program
                # rather than asking for an opportunity it does not have. The
                # URL check stops a loop if the middleware refuses the program.
                definition = self._definition_in_hinted_program(request, definition_id)
                def_program_id = getattr(definition, "program_id", None) if definition else None
                if (
                    def_program_id
                    and not getattr(definition, "opportunity_id", None)
                    and (request.GET.get("program_id") or "") != str(def_program_id)
                ):
                    params = request.GET.copy()
                    params.pop("opportunity_id", None)
                    params["program_id"] = str(def_program_id)
                    return HttpResponseRedirect(f"{request.path}?{params.urlencode()}")
        elif labs_context.get("opportunity_id"):
            # LabsContextMiddleware stamps whatever context the session last
            # held onto a bare workflow URL (no opportunity_id/program_id of
            # its own) — see its "session has context but URL doesn't"
            # redirect. That ambient value can be completely unrelated to
            # THIS workflow: e.g. the user was last browsing a per-opportunity
            # page, then opens a program-owned, multi-opp run (spans several
            # CCHQ domains, one per opportunity) whose own record carries no
            # owning opportunity at all. Trusting the stale opportunity_id
            # here scopes every downstream call (auth-status, pipeline
            # stream) to the WRONG CCHQ domain, which then reports a
            # spurious auth failure and re-triggers the OAuth prompt even
            # though the user's CCHQ session is perfectly valid. Detect that
            # mismatch and redirect to the workflow's own true scope before
            # rendering — this also re-seeds the session (see
            # save_context_to_session in LabsContextMiddleware) so the next
            # page load doesn't repeat the mistake.
            try:
                definition = WorkflowDataAccess(request=self.request).get_definition(definition_id)
            except Exception:
                definition = None
            if definition is None:
                # Not found under the ambient opportunity at all: a program-owned
                # definition is not read in an opportunity's scope. The link itself
                # may name the program it belongs to -- the program report's own
                # drill links carry `owning_program_id` -- so look there before
                # telling the user it does not exist ("Workflow definition 9027 not
                # found under opportunity 10065", for a link the report built).
                definition = self._definition_in_hinted_program(request, definition_id)
            def_program_id = getattr(definition, "program_id", None) if definition else None
            def_opportunity_id = getattr(definition, "opportunity_id", None) if definition else None
            if def_program_id and not def_opportunity_id:
                # This workflow is program-owned; the ambient opportunity_id
                # scope is simply wrong for it.
                if str(labs_context.get("program_id") or "") != str(def_program_id):
                    params = request.GET.copy()
                    params.pop("opportunity_id", None)
                    params["program_id"] = str(def_program_id)
                    return HttpResponseRedirect(f"{request.path}?{params.urlencode()}")
        # The per-run-page picker landing is deprecated. Run organization —
        # listing past runs and starting new ones — lives on the workflow LIST
        # page. A bare run URL (no run_id and not edit-mode) therefore bounces
        # to the list with this workflow's card highlighted, instead of
        # rendering a redundant run picker here.
        if not request.GET.get("run_id") and request.GET.get("edit") != "true":
            if not (labs_context.get("opportunity_id") or program_scoped) and denied_context(request):
                # The link named a scope this viewer was refused: say which, never a list of something else.
                return super().get(request, *args, **kwargs)

            from django.urls import reverse
            from django.utils.http import urlencode

            # A page (workflow/page_mode.py) has no runs to pick: it renders here, in page mode.
            is_page_definition = self._is_page_definition(definition_id)
            if is_page_definition is None:
                # Could not tell: render here (never the list redirect), and let the render decide.
                return super().get(request, *args, **kwargs)
            if is_page_definition:
                self.page_mode = True
                return super().get(request, *args, **kwargs)

            params = {}
            opp_id = labs_context.get("opportunity_id")
            if opp_id:
                params["opportunity_id"] = opp_id
            elif labs_context.get("program_id"):
                # Program-owned workflow: keep the program scope so the list page
                # lands in program mode with this workflow highlighted.
                params["program_id"] = labs_context.get("program_id")
            if definition_id:
                params["highlight"] = definition_id
            query = f"?{urlencode(params)}" if params else ""
            anchor = f"#workflow-{definition_id}" if definition_id else ""
            return HttpResponseRedirect(f"{reverse('labs:workflow:list')}{query}{anchor}")
        return super().get(request, *args, **kwargs)

    @staticmethod
    def _scope_of_labs_only_run(request, definition_id, labs_context) -> dict:
        """``{"opportunity_id": n}`` or ``{"program_id": n}``: where this link's run is filed, when the page
        was opened somewhere else and the viewer may scope there. Else ``{}``.

        Only for a run kept in the labs database (a labs-only opportunity or program): Connect
        does not say where a run is filed without being told. It decides which scope is opened, never who
        may open it: the scope goes through the check a URL's does."""
        run_id = request.GET.get("run_id") or ""
        if not re.fullmatch(r"\d{1,9}", run_id):
            return {}
        from connect_labs.labs.synthetic.models import LabsLocalRecord

        run = (
            LabsLocalRecord.objects.filter(
                pk=int(run_id), type="workflow_run", data__definition_id__in=[definition_id, str(definition_id)]
            )
            .values("opportunity_id", "program_id")
            .first()
        )
        if not run or any(value and value == _coerce_int(labs_context.get(key)) for key, value in run.items()):
            return {}
        if run["opportunity_id"]:
            allowed = _validated_opportunity_id(request, run["opportunity_id"])
            return {"opportunity_id": str(allowed)} if allowed else {}
        allowed = _validated_program_id(request, run["program_id"])
        return {"program_id": str(allowed)} if allowed else {}

    # Set by the page views (workflow/page_views.py) and the supply tab view: render the
    # definition with no run (workflow/page_mode.py), with `page_scope` as its `scope` prop.
    page_mode = False
    page_scope = None

    def _is_page_definition(self, definition_id) -> bool:
        from connect_labs.workflow.page_mode import is_page

        try:
            return is_page(WorkflowDataAccess(request=self.request).get_definition(definition_id))
        except Exception:
            # Fail closed: "cannot tell" is not "not a page". The caller renders, and the
            # render reads the definition itself and decides (sandbox.should_sandbox) --
            # or shows that it could not be read. It never draws it unsandboxed by default.
            logger.warning("Could not read definition %s to see if it is a page", definition_id, exc_info=True)
            return None

    @staticmethod
    def _definition_in_hinted_program(request, definition_id):
        """The definition, read in the program the URL names (`program_id`, or the
        `owning_program_id` the program report's links carry), or None."""
        hint = request.GET.get("program_id") or request.GET.get("owning_program_id") or ""
        if not re.fullmatch(r"\d+", hint.strip()):
            return None
        # A labs-only program reads from a backend with no per-user check: only a
        # program this user may scope to is looked in (see _validated_program_id).
        program_id = _validated_program_id(request, int(hint))
        if program_id is None:
            return None
        try:
            return WorkflowDataAccess(request=request, program_id=program_id).get_definition(definition_id)
        except Exception:
            logger.info("Scope recovery: definition %s not found in program %s", definition_id, hint)
            return None

    def _recover_opportunity_id(self, definition_id):
        """Best-effort recovery of the opportunity a workflow run belongs to
        when the labs context is empty. Returns an int the user can access, or
        None.

        Precedence:
        1. A leading integer salvaged from the raw (unparsed) URL param. The
           middleware drops `opportunity_id=1251 stacked bar chart` whole; the
           id `1251` is still right there.
        2. The definition's own `opportunity_id`. Only fetchable un-scoped for
           public workflows — the prod LabsRecord API returns just public=True
           records when no opportunity/program/organization scope is passed, so
           a private definition can't be read without the opp we're missing.

        Recovered ids are validated against the user's accessible opportunities
        when that list is cached; when the OAuth org cache came back empty we
        pass the id through and let the downstream API enforce access (same
        philosophy as labs.context.validate_context_access).
        """
        org_data = get_org_data(self.request) or {}
        accessible = {o.get("id") for o in org_data.get("opportunities", [])}

        # 1. Leading integer from the raw URL param.
        raw = self.request.GET.get("opportunity_id") or ""
        match = re.match(r"\s*(\d+)", raw)
        if match:
            candidate = int(match.group(1))
            if not accessible or candidate in accessible:
                logger.info("Recovered opportunity_id %s from URL param %r", candidate, raw)
                return candidate

        # 2. The definition's own opportunity (public workflows only).
        try:
            definition = WorkflowDataAccess(request=self.request).get_definition(definition_id)
        except Exception:
            logger.exception("Opp recovery: failed to fetch definition %s", definition_id)
            definition = None
        if definition is not None:
            opp = getattr(definition, "opportunity_id", None)
            if opp and (not accessible or opp in accessible):
                logger.info("Recovered opportunity_id %s from workflow definition %s", opp, definition_id)
                return opp
        return None

    @staticmethod
    def _load_workers(data_access, effective_opp_ids):
        """Workers for every opportunity a (possibly multi-opp) workflow spans.

        Concurrent, because these are independent and almost entirely network wait.
        Measured 2026-08-26 on /labs/workflow/13234/run/: eleven SEQUENTIAL calls to
        /export/opportunity/<id>/user_data/, ~350-580ms each, 4.3s of a 6.3s page.

        Caching would be the other obvious move and it is WRONG here. A worker record
        carries visit_count / last_active / approved_visits / flagged_visits -- live
        numbers, on a page someone drives an audit from. The sibling Drive-backed path
        IS cached (#1300) because fixtures are static; the two arms look identical and
        have opposite caching properties. See #1301.
        """
        if not effective_opp_ids:
            return []

        # One context copy PER TASK, made HERE in the request thread.
        #
        # request_telemetry counts outbound calls in a ContextVar, and a pool thread
        # starts with an EMPTY context -- so calling copy_context() inside the worker
        # copies the worker's own blank context and every call goes uncounted. That
        # would re-create, in a new place, exactly the blind spot #1300 removed. It
        # has to be copied on this side of the submit.
        #
        # A separate copy each, not one shared: Context.run() refuses to be entered
        # re-entrantly, so a single copy submitted N times raises "cannot enter
        # context: already entered". The copies share the same RequestStats object,
        # which is what makes the counts add up.
        contexts = {oid: contextvars.copy_context() for oid in effective_opp_ids}

        # Bounded: this runs inside a request on a shared web task, and an unbounded
        # pool over a large multi-opp workflow would open that many sockets at once.
        max_workers = min(len(effective_opp_ids), 8)
        results: dict[int, list[dict]] = {}
        with ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="wf-workers") as pool:
            futures = {pool.submit(contexts[oid].run, data_access.get_workers, oid): oid for oid in effective_opp_ids}
            for fut in as_completed(futures):
                oid = futures[fut]
                try:
                    results[oid] = fut.result()
                except Exception:
                    logger.exception("Failed to load workers for opp %s", oid)

        # Re-assembled in the ORIGINAL opportunity order. as_completed yields by
        # completion time, and the runner renders this list as given -- so consuming
        # that order would shuffle the roster nondeterministically between loads.
        workers: list[dict] = []
        for oid in effective_opp_ids:
            for w in results.get(oid, []):
                workers.append({**w, "opportunity_id": oid})
        return workers

    def _add_actions_and_agent(self, context, definition, run_data, workers):
        """The workflow's own actions, and — if it shares its runs — the agent panel.

        * ``workflow_data.actions`` — what this workflow lets you do (workflow/actions.py),
          for its buttons: render code calls ``actions.runAction(key, {workers})`` and
          the runner previews it and asks the person to confirm. Nothing about agents.
        * ``canopy_panel`` — the canopy SDK's agent panel, only when the workflow shares
          its runs (``config.agent.share``, workflow/agent_sharing.py). Its page state is
          the SELECTION: the run, the scope it is filed under (the scope every run tool
          is called with) and the worker keys on it — never the rows, which the agent
          reads as the visitor. ``backing_tool`` names where those rows are read; which
          tools the agent may call is labs' decision (the page's scopes, and the
          visitor's own access), not the page state's.
        """
        from connect_labs.workflow.actions import definition_actions
        from connect_labs.workflow.agent_sharing import agent_config, worker_key

        run_id = run_data["id"]
        context["workflow_data"]["actions"] = [
            {k: a[k] for k in ("key", "type", "label", "description")} for a in definition_actions(definition)
        ]
        context["workflow_data"]["apiEndpoints"]["actionBase"] = f"/labs/workflow/api/run/{run_id}/actions/"
        context["workflow_data"]["apiEndpoints"]["actionExecutionBase"] = "/labs/workflow/api/actions/executions/"
        offered = agent_config(definition)
        if not offered.share:
            return

        from connect_labs.labs import canopy, canopy_panel

        # The workflow's choice of agent (config.agent.agent), from those Labs Admin
        # shows and canopy lists. One that works with sensitive data (handles sensitive data in
        # canopy, or allowed sensitive data in labs) runs on sensitive-data runners, its token
        # signed for RUN_FOR_DATA_AGENT: the run's reads and confirmed workflow edits, no
        # actions. One that is not available here: no panel, not another agent in its place.
        reads = canopy_panel.workflow_reads(definition, run_data.get("opportunity_id"))
        available = canopy_panel.availability(offered.agent, reads)
        if not available.ok:
            # Never silent: the Agent box says why the chosen agent is not here.
            context["agent_held_back"] = list(available.reasons)
            return
        page_key = canopy.RUN_FOR_DATA_AGENT if available.read_only else ""
        scope = (
            {"opportunity_id": run_data["opportunity_id"]}
            if run_data.get("opportunity_id")
            else {"program_id": run_data.get("program_id")}
        )
        # Over sensitive data (non-generated visits) no agent is offered unless labs has
        # cleared it for sensitive data (labs/canopy_panel.py): no panel, no page token, no grant.
        from connect_labs.labsdata import page_holds

        panel = canopy_panel.panel(
            self.request,
            reads=reads,
            available=available,
            page_key=page_key,
            # The agent's data reads are held to this: the workflow's opportunities and pipelines.
            holds=page_holds.for_workflow(
                definition.id,
                scope,
                reads.opportunity_ids,
                run_id=run_id,
                pipeline_ids=[
                    src.get("pipeline_id")
                    for src in (getattr(definition, "pipeline_sources", None) or [])
                    if isinstance(src, dict) and src.get("pipeline_id") is not None
                ],
            ),
            resource=f"labs-workflow://{definition.id}/runs/{run_id}",
            backing_tool="workflow_run_indicators",
            visible_ids=[worker_key(w.get("opportunity_id"), w.get("username")) for w in workers if w.get("username")],
            filters={"definition_id": definition.id, "run_id": run_id, **scope, "workflow": definition.name},
            path=self.request.get_full_path(),
        )
        if panel is not None:
            context["canopy_panel"] = panel
        if panel is not None and (scope.get("opportunity_id") or scope.get("program_id")):
            # page_showQuery here opens the Data page on this workflow in a new tab
            # (static/labsdata/run_page_actions.js); ids only, and the Data page reads them
            # again as the person.
            from urllib.parse import urlencode

            from django.urls import reverse

            kind, owner = (
                ("opp", scope["opportunity_id"]) if scope.get("opportunity_id") else ("program", scope["program_id"])
            )
            context["labsdata_run_page"] = {
                "dataPageUrl": reverse("labsdata:index")
                + "?"
                + urlencode({"workflow": f"{int(definition.id)}:{kind}:{int(owner)}"})
            }

    def _add_agent_settings(self, context, definition, run_data):
        """What the run page's "Agent" box shows and saves (``UpdateAgentConfigView``):
        this workflow's ``config.agent``, and every agent labs shows (Labs Admin ›
        Canopy agents), each as THIS workflow would get it -- one not available over what
        it reads is greyed, with why (``canopy_panel.availability``)."""
        from django.urls import reverse

        from connect_labs.labs import canopy_panel, canopy_settings
        from connect_labs.workflow.agent_sharing import BRIEF_MAX_CHARS, agent_config

        reads = canopy_panel.workflow_reads(definition, run_data.get("opportunity_id"))
        ticks = canopy_settings.current()
        listing = canopy_settings.site_agents()
        choices = []
        for slug in ticks.offered:
            here = canopy_panel.availability(slug, reads, ticks=ticks, listing=listing)
            listed = listing.agent(slug) if listing is not None else None
            choices.append(
                {
                    "slug": slug,
                    "default": slug == ticks.default_agent,
                    "description": listed.description if listed else "",
                    "read_only": here.read_only,
                    "sensitive_data": slug in ticks.sensitive_data_agents,
                    "available": here.ok,
                    "reasons": list(here.reasons),
                }
            )
        config = agent_config(definition).as_config()
        # A legacy role ("site", "data") is shown as the agent it names now.
        config["agent"] = canopy_settings.resolve_choice(config["agent"], ticks, listing) or config["agent"]
        context["agent_settings"] = {
            **config,
            "choices": choices,
            "held_back": context.get("agent_held_back") or [],
            "brief_max": BRIEF_MAX_CHARS,
            "url": reverse("labs:workflow:api_update_agent_config", args=[definition.id]),
        }

    def _add_page_actions(self, context, definition, scope_qs):
        """A page's declared actions (workflow/actions.py): the same preview -> confirm ->
        execute as a run's, within the page's scope instead (``PageScope``). Its
        buttons call ``actions.runAction`` and the runner's own dialog asks the person.
        ``actionScope`` is the owner scope the page is read in (an organisation-owned
        page's is added by PageView)."""
        from connect_labs.workflow.actions import definition_actions

        offered = [{k: a[k] for k in ("key", "type", "label", "description")} for a in definition_actions(definition)]
        context["workflow_data"]["actions"] = offered
        if not offered:
            return
        endpoints = context["workflow_data"]["apiEndpoints"]
        endpoints["actionBase"] = f"/labs/workflow/api/{definition.id}/page-actions/"
        endpoints["actionExecutionBase"] = "/labs/workflow/api/actions/executions/"
        endpoints["actionScope"] = scope_qs

    def _sandbox_workflow_data(self, context):
        """A sandboxed page: what the host runner needs to draw the frame. A page gets
        what a workflow gets (pipelines, workers, the same bridge) except a run."""
        from connect_labs.workflow.sandbox import host_payload

        workflow_data = context["workflow_data"]
        workflow_data["sandbox"] = host_payload(self.request)
        workflow_data["mapboxToken"] = settings.MAPBOX_TOKEN or ""

    def _add_page_agent(self, context, definition, scope, labs_context):
        """The canopy panel on a page, gated exactly as on a run page (``config.agent.share``).

        The page state names the page and the scope; the agent reads what the page is
        built from through ``page_context``, as the visitor. The page narrows the view
        (``view.shareSelection``); it never changes the resource or the tool -- when the
        page is sandboxed. Drawn unsandboxed (the switch off) the page's code shares the
        document with the panel and can call the widget itself, as an unsandboxed
        workflow's code can on a run page: what it can then steer is the agent, over
        what the visitor can read anyway; the scopes stay ``page:read``, decided here. Only for a
        definition that IS a page -- ``page_context`` refuses anything else, so a workflow
        a route draws in page mode (a supply tab) would get a panel that can read nothing.
        """
        from connect_labs.workflow.agent_sharing import definition_shares_with_agent

        if not _is_page(definition) or not definition_shares_with_agent(definition):
            return
        from connect_labs.labs import canopy_panel

        slug = ((definition.data or {}).get("page") or {}).get("slug") or str(definition.id)
        scope_type = scope.type if scope else ""
        scope_key = str(scope.key) if scope else ""
        owner = {
            k: labs_context[k] for k in ("opportunity_id", "program_id", "organization_id") if labs_context.get(k)
        }
        # A page's workflow sources carry run summaries computed from visits: over sensitive
        # data, no agent unless cleared (labs/canopy_panel.py).
        token = ((self.request.session.get("labs_oauth") or {}).get("access_token")) or ""
        panel = canopy_panel.panel(
            self.request,
            reads=canopy_panel.page_reads(definition, token),
            resource=f"labs-page://{scope_type}/{scope_key}/{slug}",
            backing_tool="page_context",
            visible_ids=[],
            filters={"definition_id": definition.id, "scope_type": scope_type, "scope_key": scope_key, **owner},
            path=self.request.path,
        )
        if panel is not None:
            context["canopy_panel"] = _page_only_panel(self.request, panel)

    def render_to_response(self, context, **response_kwargs):
        if context.get("run_missing"):
            response_kwargs["status"] = 404  # a link checker sees only the status
        response = super().render_to_response(context, **response_kwargs)
        if context.get("sandboxed"):
            # The second, enforced policy: the sandboxed frame may be navigated only to its
            # shell (and the canopy panel's embed), so it cannot leave with data in a URL.
            from connect_labs.workflow.sandbox import host_frame_src, labs_origin

            response["Content-Security-Policy"] = host_frame_src(labs_origin(self.request))
            response.csp_extra_policy = True
        return response

    def get_context_data(self, **kwargs):
        # `?template_draft=1`: someone with write access to a template workflow's scope
        # sees the follower rendered with the template's unpublished draft (render,
        # config, snapshot spec), for this request only. The draft record is never
        # public, so anyone else reads the published version as usual.
        if self.request.GET.get("template_draft") == "1":
            from connect_labs.workflow.template_workflows import preview_drafts

            with preview_drafts(self.request.user):
                return self._run_context_data(**kwargs)
        return self._run_context_data(**kwargs)

    def _run_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        definition_id = self.kwargs.get("definition_id")

        # Check for run_id in query params (to load existing run)
        run_id = self.request.GET.get("run_id")
        # Check for edit mode (temporary run, not persisted)
        is_edit_mode = self.request.GET.get("edit") == "true"

        # Get labs context
        labs_context = getattr(self.request, "labs_context", {})
        opportunity_id = labs_context.get("opportunity_id")
        program_id = labs_context.get("program_id")
        # Program-scoped: a program-owned workflow's run resolves by program_id
        # with NO owning opportunity. Its reads go through the (already
        # program-scoped) request DAO.
        program_scoped = bool(program_id) and not opportunity_id
        # An organisation-owned page (workflow/page_views.py) is read by its organisation alone.
        org_scoped = (
            self.page_mode and bool(labs_context.get("organization_id")) and not (opportunity_id or program_id)
        )
        context["opportunity_id"] = opportunity_id
        context["program_id"] = program_id
        context["opportunity_name"] = labs_context.get("opportunity_name")
        # `?present=1` strips the application shell for a link shared with a
        # funder/partner (connect-labs#1295). Set before every early return
        # below, so an error or no-context page shares the same chrome as the
        # page the recipient was sent to.
        context["present_mode"] = is_present_mode(self.request)
        context["has_context"] = bool(opportunity_id or program_scoped or org_scoped)
        context["user_opportunities"] = (get_org_data(self.request) or {}).get("opportunities", [])
        # Mapbox token for workflow templates that render maps via the shared
        # ConnectMap module (real admin boundaries + basemap).
        context["mapbox_token"] = settings.MAPBOX_TOKEN or ""

        if not opportunity_id and not program_scoped and not org_scoped:
            # We get here only when recovery in get() couldn't adopt an opp.
            # get() redirects on any id the user can access (or any id at all
            # when the OAuth opp cache is empty), so if the link still carries a
            # parseable opportunity id, the user simply isn't a member of the
            # org that owns it — an access problem, not a parsing one. Say so,
            # instead of a context-less "pick an opportunity" prompt. If there's
            # no parseable id, surface the rejected raw value so a genuinely
            # mangled link is diagnosable. run.html renders both.
            raw_opp = self.request.GET.get("opportunity_id") or ""
            match = re.match(r"\s*(\d+)", raw_opp)
            if match:
                context["unauthorized_opportunity_id"] = match.group(1)
            elif raw_opp:
                context["malformed_opportunity_param"] = raw_opp
            else:
                # The middleware takes a refused scope off the URL and remembers it.
                refused = denied_context(self.request)
                context["unauthorized_opportunity_id"] = refused.get("opportunity_id")
                context["unauthorized_program_id"] = refused.get("program_id")
            return context

        try:
            data_access = WorkflowDataAccess(request=self.request)

            # Get workflow definition
            definition = data_access.get_definition(definition_id)
            if not definition:
                context["error"] = _definition_unavailable_message(
                    self.request, definition_id, opportunity_id, program_id
                )
                return context
            context["definition"] = definition
            if is_edit_mode and _is_page(definition):
                from connect_labs.workflow.page_mode import page_edit_refusal

                refusal = page_edit_refusal(self.request, definition)
                if refusal:
                    # Edit mode is the editor (render code, save): refused outright
                    # for someone the save would refuse, not drawn and then failed on save.
                    context["error"] = refusal
                    context["edit_refused"] = True
                    return context
            # Whether this render runs in the page sandbox (workflow/sandbox.py): decided
            # ONCE, here, from the consuming definition's own kind, on every route that
            # draws it (a page's address, its run URL, edit mode, present mode, a supply tab).
            from connect_labs.workflow.render_source import resolve_render_code
            from connect_labs.workflow.sandbox import should_sandbox

            resolved_render = resolve_render_code(data_access, definition)
            sandboxed = should_sandbox(definition, page_mode=self.page_mode, request=self.request)
            context["sandboxed"] = sandboxed
            # A page and a workflow are handed the same data and the same bridge
            # (Jonathan, 2026-10-12: "pages should be completely definable like workflows
            # are"); a page just has no run. What either does with the viewer's session
            # goes through the host (sandbox/routes.ts).
            page_sandbox = sandboxed and (self.page_mode or _is_page(definition))
            if page_sandbox or _is_page(definition):
                # A page has no runs: a `run_id` on its address names nothing of its own,
                # so it is never read (another definition's run, snapshot and all, must
                # not reach a page's frame).
                run_id = None

            # (`?sync=true` used to overwrite the render code from a template on this GET.
            # A write on a GET is one any link can make, so it is gone: sync with
            # POST /labs/workflow/api/<id>/sync-template/ or the workflow_sync_* MCP tools.)

            # Render code always comes from the workflow's LabsRecord — same
            # in local and prod. Local doesn't shortcut to the template file:
            # a workflow's render_code is data, not source, and serving it
            # from disk in DEBUG diverges local behavior from prod in a
            # confusing way. Iteration loop for render-code edits is now:
            # edit .js → `inv push-render` → reload page (works against any
            # environment, including labs.connect.dimagi.com).
            # ...unless the workflow FOLLOWS its template (render_source), in which case
            # the deployed template's code is the render -- see workflow/render_source.py.
            context["render_code"], context["render_source"] = resolved_render

            # Determine effective opportunity list. Program-owned runs have no
            # owning opportunity — the opps come from the definition's
            # multi-opp list, so drop the None primary in that case.
            effective_opp_ids = definition.opportunity_ids or ([opportunity_id] if opportunity_id else [])

            # Bound to a local as well: workflow_data below serialises the same list
            # into the runner payload.
            workers = self._load_workers(data_access, effective_opp_ids)
            context["workers"] = workers

            # Hoisted: flags are loaded only on the run-id branch (live
            # query — never frozen on the watched workflow's snapshot, per
            # spec §3.3). For edit mode and the picker branch, this stays [].
            flags_for_run: list[dict] = []
            # Audits + Tasks created against this run. Same live-query
            # philosophy as flags: the source of truth lives on the
            # AuditSession / Task records, not on the workflow_run
            # snapshot. Render code reads via `view.auditsFor(username)`
            # / `view.tasksFor(username)` to know whether a per-row
            # "View" affordance should replace the "Create" menus.
            audits_for_run: list[dict] = []
            tasks_for_run: list[dict] = []

            from connect_labs.workflow.page_mode import blank_instance, is_page, run_instance

            # A page has no runs: opened with no run named (and not being edited), it renders
            # in page mode -- a blank in-memory instance, and no run endpoints.
            page = not is_edit_mode and not run_id and (self.page_mode or is_page(definition))
            context["is_page"] = page

            # Get or create run based on mode
            if page:
                run_data = blank_instance(definition_id, opportunity_id, program_id, effective_opp_ids)
                run_data["opportunity_name"] = labs_context.get("opportunity", {}).get("name")
                context["is_edit_mode"] = False
            elif is_edit_mode:
                # Edit mode: create temporary run (not persisted)
                from datetime import datetime, timedelta, timezone

                today = datetime.now(timezone.utc).date()
                week_start = today - timedelta(days=today.weekday())
                week_end = week_start + timedelta(days=6)

                run_data = {
                    "id": 0,  # Temporary ID — edit mode is not persisted.
                    "definition_id": definition_id,
                    "opportunity_id": opportunity_id,
                    # Program-owned runs have no owning opp; the render reads
                    # instance.program_id to dispatch program-scoped jobs.
                    "program_id": program_id,
                    "opportunity_ids": effective_opp_ids,
                    "opportunity_name": labs_context.get("opportunity", {}).get("name"),
                    # No real run to name yet in edit mode.
                    "name": "",
                    # Edit mode is in_progress for render-code purposes; the FE
                    # sees `is_edit_mode: true` separately and disables persistence.
                    "status": "in_progress",
                    "state": {"worker_states": {}},
                    "period_start": week_start.isoformat(),
                    "period_end": week_end.isoformat(),
                }
                context["is_edit_mode"] = True
            elif run_id:
                # Load existing run by ID
                run = data_access.get_run(int(run_id))
                if not run:
                    context["error"] = f"Workflow run {run_id} not found."
                    context["run_missing"] = True
                    return context
                if str(run.definition_id) != str(definition_id):
                    # A run is drawn only by its own workflow: never another definition's
                    # render, which would be handed this run's state and snapshot.
                    context["error"] = f"Workflow run {run_id} does not belong to this workflow."
                    context["run_missing"] = True
                    return context
                run_data = run_instance(
                    run,
                    definition_id,
                    opportunity_ids=effective_opp_ids,
                    opportunity_name=labs_context.get("opportunity", {}).get("name"),
                )
                context["is_edit_mode"] = False

                # Flags / Audits / Tasks are surfaced to render code via
                # view.flagsFor / view.auditsFor / view.tasksFor. Each is a
                # FULL-table scan of the relevant LabsRecord type (the
                # export API can't filter by labs_record_id / workflow_run_id
                # server-side), so loading all three on every run-detail
                # page is expensive — and pointless for a template that
                # doesn't read that surface. The Program Admin Report, for
                # instance, builds its own per-FLW rollup from its snapshot
                # and never touches view.flagsFor/auditsFor/tasksFor; loading
                # them just added three wasted scans to its (already heavy
                # multi-opp) page load, which showed up as a multi-second
                # blank screen at the top of the recorded drill-through.
                #
                # Gate each load on whether the render code actually
                # references the helper. Self-maintaining: a template that
                # starts using view.auditsFor automatically gets the data.
                # Match the call form (".flagsFor(") rather than the bare
                # word so a prose comment that merely mentions a helper
                # (e.g. PAR's render code has a comment about
                # "ensureAutoFlags") doesn't trigger a needless scan.
                render_code_str = context.get("render_code") or ""
                wants_flags = ".flagsFor(" in render_code_str or ".ensureAutoFlags(" in render_code_str
                wants_audits = ".auditsFor(" in render_code_str
                wants_tasks = ".tasksFor(" in render_code_str

                if wants_flags:
                    try:
                        fda = FlagsDataAccess(request=self.request, opportunity_id=opportunity_id)
                        for f in fda.get_flags_for_run(int(run_id)):
                            flags_for_run.append(
                                {
                                    "id": f.id,
                                    "flw_id": f.flw_id,
                                    "flag_key": f.flag_key,
                                    "flag_label": f.flag_label,
                                    "evidence": f.evidence,
                                    "source": f.source,
                                    "flagged_at": f.flagged_at,
                                    "flagged_by": f.flagged_by,
                                }
                            )
                    except Exception:
                        logger.warning("Failed to load flags for run %s", run_id, exc_info=True)

                if wants_audits:
                    try:
                        ada = AuditDataAccess(request=self.request, opportunity_id=opportunity_id)
                        for a in ada.get_sessions_by_workflow_run(int(run_id)):
                            # Match the per-FLW shape PAR's build_snapshot uses
                            # so template render code can read both surfaces
                            # without diverging field names.
                            img = a.data.get("image_results") or {}
                            audits_for_run.append(
                                {
                                    "id": a.id,
                                    "flw_id": a.username or (a.data.get("flw_id") or ""),
                                    "status": a.status,
                                    "overall_result": a.overall_result,
                                    "pass_count": img.get("pass", 0),
                                    "fail_count": img.get("fail", 0),
                                    "pending_count": img.get("pending", 0),
                                }
                            )
                    except Exception:
                        logger.warning("Failed to load audits for run %s", run_id, exc_info=True)

                if wants_tasks:
                    try:
                        tda = TaskDataAccess(request=self.request, opportunity_id=opportunity_id)
                        for t in tda.get_tasks_for_run(int(run_id)):
                            tasks_for_run.append(
                                {
                                    "id": t.id,
                                    "flw_id": t.username or (t.data.get("username") or ""),
                                    "status": t.status,
                                    "title": t.title,
                                    "priority": t.priority,
                                    "official_action": (t.resolution_details or {}).get("official_action"),
                                }
                            )
                    except Exception:
                        logger.warning("Failed to load tasks for run %s", run_id, exc_info=True)
            else:
                # Unreachable in normal flow: get() redirects bare run URLs
                # (no run_id and not edit-mode) to the workflow list, where run
                # listing and creation live — the per-run-page picker is
                # deprecated. Kept as a defensive fallback that shows a gentle
                # message instead of a broken mount if ever reached directly.
                context["error"] = "No run selected. Open or start a run from the workflow list."
                return context

            # Pipeline data will be loaded async via SSE - don't block page load
            # Pass empty data initially; frontend will connect to SSE stream
            pipeline_data = {}

            # Stamp the run's own scope onto its API endpoints as an explicit URL
            # query param. Without this, these fetches fall through to whatever
            # request.labs_context/session happens to hold at click time — which
            # unrelated same-page background requests (e.g. the per-opportunity
            # sessions-list fetch) can clobber between page load and the actual
            # click, especially for a program-owned run (session drifts to a
            # stale member opp with program_id gone entirely). Reproduced live as
            # a "Failed to update state" error on a program-owned run whose
            # audit-creation job had otherwise completed successfully.
            run_scope_qs = (
                f"?opportunity_id={run_data['opportunity_id']}"
                if run_data.get("opportunity_id")
                else (f"?program_id={run_data['program_id']}" if run_data.get("program_id") else "")
            )

            # Prepare data for React (pass as dict, json_script will handle encoding)
            context["workflow_data"] = {
                # Render-contract flags its template declares but its own config
                # predates -- resolved on read, never written back. See
                # templates.with_inherited_config_flags.
                "definition": with_inherited_config_flags(definition.data, definition.template_type),
                "definition_id": definition.id,
                "opportunity_id": opportunity_id,
                # Program-owned workflows (record has program_id, no owning opp)
                # expose their program scope + spanned opps so the runner can
                # drive auth-status and pipeline fetches by program_id instead
                # of a single (absent) opportunity_id. See §"program scope".
                "program_id": program_id,
                "program_scoped": program_scoped,
                "opportunity_ids": effective_opp_ids,
                "multi_opp": definition.multi_opp,
                "render_code": context.get("render_code"),
                # The stored version the editor loaded: its Save sends it back as
                # expected_version, so a save over someone else's newer one is refused.
                "render_code_version": (
                    (context.get("render_source") or {}).get("version")
                    if (context.get("render_source") or {}).get("source") == "stored"
                    else None
                ),
                "instance": run_data,
                "is_edit_mode": is_edit_mode,
                "workers": workers,
                "pipeline_data": pipeline_data,
                "flags": flags_for_run,
                "audits": audits_for_run,
                "tasks": tasks_for_run,
                "links": {
                    "auditUrlBase": "/audit/create/",
                    "taskUrlBase": "/tasks/new/",
                },
                "apiEndpoints": {
                    # In edit mode, state updates are local only
                    "updateState": (
                        None if is_edit_mode else f"/labs/workflow/api/run/{run_data['id']}/state/{run_scope_qs}"
                    ),
                    "getWorkers": "/labs/workflow/api/workers/",
                    "getPipelineData": f"/labs/workflow/api/{definition_id}/pipeline-data/",
                    # actions.queryPipelineRows -- server-side rows of one alias.
                    "queryPipelineRows": f"/labs/workflow/api/{definition_id}/pipeline-query/",
                    # Supply sources (supply_sources.py): the `supply` prop and actions.querySupply.
                    "getSupplyData": f"/labs/workflow/api/{definition_id}/supply-data/",
                    "querySupply": f"/labs/workflow/api/{definition_id}/supply-query/",
                    # SSE stream for async pipeline data loading
                    "streamPipelineData": f"/labs/workflow/api/{definition_id}/pipeline-data/stream/",
                    # Framework: auth-status for declared auth_requires
                    "authStatus": "/labs/workflow/api/auth-status/",
                    # MBW monitoring actions
                    "saveWorkerResult": f"/labs/workflow/api/run/{run_data['id']}/worker-result/{run_scope_qs}",
                    # Renaming is allowed regardless of run status (unlike
                    # updateState/completeRun above), but the URL still needs
                    # the run's own scope stamped on -- same ambient-session-
                    # drift risk as those other run-scoped endpoints.
                    "renameRun": (
                        None if is_edit_mode else f"/labs/workflow/api/run/{run_data['id']}/rename/{run_scope_qs}"
                    ),
                    # Single completion verb — handles snapshot build + status flip atomically.
                    "completeRun": (
                        None if is_edit_mode else f"/labs/workflow/api/run/{run_data['id']}/complete/{run_scope_qs}"
                    ),
                    "updateOpportunityIds": f"/labs/workflow/api/{definition_id}/opportunity-ids/",
                    # Read-only snapshot inspection (debug); render code reads
                    # instance.snapshot via the useRunView helper, not this URL.
                    "getSnapshot": (
                        None if is_edit_mode else f"/labs/workflow/api/run/{run_data['id']}/snapshot/{run_scope_qs}"
                    ),
                },
            }
            # Every render reads the scope in view and the settings it declares (page_mode.py).
            from connect_labs.scope_config.service import scope_in_view
            from connect_labs.workflow.page_mode import RUN_ENDPOINTS, page_config, page_scope

            scope = self.page_scope or scope_in_view(labs_context)
            workflow_data = context["workflow_data"]
            workflow_data["is_page"] = page
            # Staff see whether this render runs in the sandbox, and a link to try it there
            # (the rollout is per workflow; sandbox.py).
            workflow_data["viewer_is_staff"] = bool(getattr(self.request.user, "is_staff", False))
            workflow_data["scope"] = page_scope(self.request, scope)
            workflow_data["config"] = page_config(self.request, definition, scope)
            # Other workflows' runs (workflow/workflow_sources.py): the `workflows` prop and
            # actions.queryWorkflow.
            workflow_data["apiEndpoints"]["getWorkflowData"] = f"/labs/workflow/api/{definition_id}/workflow-data/"
            workflow_data["apiEndpoints"]["queryWorkflow"] = f"/labs/workflow/api/{definition_id}/workflow-query/"
            if page:
                for key in RUN_ENDPOINTS:
                    workflow_data["apiEndpoints"][key] = None
            if page_sandbox:
                self._sandbox_workflow_data(context)
            elif sandboxed:
                from connect_labs.workflow.sandbox import host_payload

                workflow_data["sandbox"] = host_payload(self.request, mode="workflow")
                workflow_data["mapboxToken"] = settings.MAPBOX_TOKEN or ""
            if workflow_data.get("sandbox"):
                # The other workflows whose runs this one declares it reads: the host
                # binds a definition named in a frame's request to these, and the
                # server binds a run to them by its definition (declared_reads.py).
                workflow_data["sandbox"]["readable_definitions"] = sorted(
                    declared_reads.readable_definition_ids(definition)
                )

            # Not in edit mode (no real run), not a page (no run either), and not on a
            # presentation link: a page shared with a funder carries no actions and no agent.
            if not is_edit_mode and not page and not context["present_mode"]:
                self._add_actions_and_agent(context, definition, run_data, workers)
                self._add_agent_settings(context, definition, run_data)
            elif page and not context["present_mode"]:
                self._add_page_actions(context, definition, run_scope_qs)
                self._add_page_agent(context, definition, scope, labs_context)

        except LabsAPIError as e:
            # A 404 here means the scoped opportunity fetch was rejected — the
            # user isn't a member of the org that owns it (or the workflow was
            # removed). This is the empty-OAuth-cache path: get() couldn't
            # access-check the recovered opp, passed it through, and the API
            # enforced. Show a clean access message instead of the raw wrapped
            # error (which leaks the internal /export/labs_record/ URL).
            logger.warning("Workflow %s load failed (status=%s): %s", definition_id, e.status_code, e)
            if e.status_code == 404:
                context["error"] = (
                    f"This workflow couldn't be loaded for opportunity {opportunity_id}. You may not have "
                    "access to that opportunity, or the workflow may have been removed. Ask whoever shared "
                    "the link to confirm you have access to its opportunity."
                )
            else:
                context["error"] = "This workflow couldn't be loaded right now. Please try again."
            return context
        except Exception as e:
            logger.error(f"Failed to load workflow {definition_id}: {e}", exc_info=True)
            context["error"] = str(e)

        return context


class WorkflowRunDetailView(LoginRequiredMixin, TemplateView):
    """View a specific workflow run."""

    template_name = "workflow/run_detail.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        run_id = self.kwargs.get("run_id")

        try:
            data_access = WorkflowDataAccess(request=self.request)
            run = data_access.get_run(run_id)
            if run:
                context["run"] = run
                # Template historically renders via `instance` — keep that working.
                context["instance"] = run
                # Pretty-printed for the "Instance State" panel; autoescaped there,
                # because run state is writable by opportunity members.
                context["state_json"] = json.dumps(run.state or {}, indent=2, default=str)
                # Also get the definition
                definition_id = run.data.get("definition_id")
                if definition_id:
                    context["definition"] = data_access.get_definition(definition_id)

                # Tasks created by this run (live query — current state, not snapshot).
                from connect_labs.tasks.data_access import TaskDataAccess

                try:
                    task_da = TaskDataAccess(user=self.request.user, request=self.request)
                    context["tasks_for_run"] = task_da.get_tasks_for_run(run_id)
                    task_da.close()
                except Exception as e:
                    logger.warning(f"Failed to load tasks for run {run_id}: {e}")
                    context["tasks_for_run"] = []
        except Exception as e:
            logger.error(f"Failed to load workflow run {run_id}: {e}")
            context["error"] = str(e)

        return context


class OpportunitySummaryView(LoginRequiredMixin, TemplateView):
    """
    Summary view showing all objects (tasks, audits, workflows, pipelines)
    associated with a particular opportunity.
    """

    template_name = "workflow/summary.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)

        # Get labs context
        labs_context = getattr(self.request, "labs_context", {})
        opportunity_id = labs_context.get("opportunity_id")
        context["opportunity_id"] = opportunity_id
        context["opportunity_name"] = labs_context.get("opportunity_name")
        context["has_context"] = bool(opportunity_id)

        if not opportunity_id:
            context["error"] = "Please select an opportunity to view its summary."
            return context

        # Initialize summary data
        context["tasks_summary"] = self._get_tasks_summary()
        context["audits_summary"] = self._get_audits_summary()
        context["workflows_summary"] = self._get_workflows_summary()
        context["pipelines_summary"] = self._get_pipelines_summary()

        return context

    def _get_tasks_summary(self):
        """Get task summary data."""
        from connect_labs.tasks.data_access import TaskDataAccess

        summary = {
            "total": 0,
            "by_status": {},
            "recent": [],
            "error": None,
        }

        try:
            data_access = TaskDataAccess(user=self.request.user, request=self.request)
            tasks = data_access.get_tasks()
            data_access.close()

            summary["total"] = len(tasks)

            # Count by status
            status_counts = {}
            for task in tasks:
                status = task.status or "unknown"
                status_counts[status] = status_counts.get(status, 0) + 1
            summary["by_status"] = status_counts

            # Get recent tasks (last 5, sorted by ID desc)
            sorted_tasks = sorted(tasks, key=lambda x: x.id, reverse=True)
            summary["recent"] = [
                {
                    "id": t.id,
                    "title": t.title,
                    "status": t.status,
                    "username": t.data.get("username", ""),
                }
                for t in sorted_tasks[:5]
            ]

        except Exception as e:
            logger.error(f"Failed to fetch tasks summary: {e}")
            summary["error"] = str(e)

        return summary

    def _get_audits_summary(self):
        """Get audit summary data."""
        from connect_labs.audit.data_access import AuditDataAccess

        summary = {
            "total": 0,
            "by_status": {},
            "recent": [],
            "error": None,
        }

        try:
            data_access = AuditDataAccess(request=self.request)
            audits = data_access.get_audit_sessions()
            data_access.close()

            summary["total"] = len(audits)

            # Count by status
            status_counts = {}
            for audit in audits:
                status = audit.data.get("status", "unknown")
                status_counts[status] = status_counts.get(status, 0) + 1
            summary["by_status"] = status_counts

            # Get recent audits (last 5)
            sorted_audits = sorted(audits, key=lambda x: x.id, reverse=True)
            summary["recent"] = [
                {
                    "id": a.id,
                    "title": a.data.get("title", f"Audit {a.id}"),
                    "status": a.data.get("status", "unknown"),
                    "visit_count": a.data.get("visit_count", 0),
                    "opportunity_id": a.opportunity_id,
                }
                for a in sorted_audits[:5]
            ]

        except Exception as e:
            logger.error(f"Failed to fetch audits summary: {e}")
            summary["error"] = str(e)

        return summary

    def _get_workflows_summary(self):
        """Get workflow summary data."""
        summary = {
            "total": 0,
            "items": [],
            "error": None,
        }

        try:
            data_access = WorkflowDataAccess(request=self.request)
            definitions = data_access.list_definitions()
            data_access.close()

            summary["total"] = len(definitions)
            summary["items"] = [
                {
                    "id": d.id,
                    "name": d.name,
                    "description": d.description,
                    "is_shared": d.is_shared,
                }
                for d in definitions
            ]

        except Exception as e:
            logger.error(f"Failed to fetch workflows summary: {e}")
            summary["error"] = str(e)

        return summary

    def _get_pipelines_summary(self):
        """Get pipeline summary data."""
        from connect_labs.workflow.data_access import PipelineDataAccess

        summary = {
            "total": 0,
            "items": [],
            "error": None,
        }

        try:
            data_access = PipelineDataAccess(request=self.request)
            definitions = data_access.list_definitions()
            data_access.close()

            summary["total"] = len(definitions)
            summary["items"] = [
                {
                    "id": d.id,
                    "name": d.name,
                    "description": d.description,
                    "is_shared": d.is_shared,
                }
                for d in definitions
            ]

        except Exception as e:
            logger.error(f"Failed to fetch pipelines summary: {e}")
            summary["error"] = str(e)

        return summary


@login_required
@require_GET
def workflow_auth_status_api(request):
    """
    Workflow framework auth-status endpoint.

    Returns the live state of every OAuth provider the workflow runner can
    require: Connect, CommCare HQ, OCS. Each entry has `active` (true if the
    session has a non-expired access token), `authorize_url` (where to send
    the user to refresh that service), and `label` (display name).

    The runner reads `definition.config.auth_requires` (a list of provider
    keys) and gates entry to the workflow's render_code on every required
    provider being `active`. Templates that don't list this field default to
    `["connect"]` (already enforced by labs login_required middleware).

    Behavior beyond a timestamp check:
      * For each provider, if the access token has expired, attempt a silent
        refresh using the stored refresh_token. The framework gate then only
        forces re-authorization when refresh actually fails.
      * For `commcare_hq`, when ?opportunity_id= is supplied, we additionally
        ping the CCHQ Application API for the opportunity's domain. This
        catches the case where refresh "succeeded" but came back with a
        downgraded scope, or the user lost domain membership — situations
        where the timestamp would say active but pipelines still 403.

    Query params:
        next (optional): URL to redirect back to after re-authorization.
            Defaults to the request's referer or the workflow runner page.
        opportunity_id (optional): If supplied, enable the real CCHQ ping for
            that opportunity's domain. Without this we can only do timestamp +
            refresh checks for CCHQ.
        requires (optional): Comma-separated provider keys the runner actually
            gates on (from `definition.config.auth_requires`). When present and
            it does NOT include `commcare_hq`, we skip the CommCare/Connect
            metadata round-trip entirely — a connect-only workflow shouldn't
            pay (or hang on) a probe whose only purpose is the CCHQ
            domain-access check. Absent => probe as before (back-compat with
            older runner bundles that don't send this param).
    """
    from django.urls import reverse
    from django.utils import timezone
    from django.utils.http import url_has_allowed_host_and_scheme, urlencode

    from connect_labs.labs.integrations.commcare.api_client import CommCareDataAccess, plan_refusal_text
    from connect_labs.labs.integrations.connect.oauth import refresh_connect_token
    from connect_labs.labs.integrations.ocs.api_client import OCSDataAccess

    next_url = request.GET.get("next") or request.headers.get("Referer", "/labs/overview/")
    next_url = (next_url or "/labs/overview/").replace("\\", "/")
    if not url_has_allowed_host_and_scheme(next_url, allowed_hosts=None):
        next_url = "/labs/overview/"

    opportunity_id_param = request.GET.get("opportunity_id")
    # Guard against the runner sending a stringified `undefined` for a
    # program-owned workflow (its initialData carries no opportunity_id).
    if opportunity_id_param in (None, "", "undefined", "null"):
        opportunity_id_param = None

    # Which providers does this workflow actually gate on? The CommCare probes
    # below (opp-metadata fetch + token/domain ping) exist ONLY to answer the
    # `commcare_hq` question, so a connect-only workflow shouldn't run them —
    # they're wasted work, and during a Connect blip the metadata fetch is what
    # makes the "Checking authorization…" spinner hang. `requires` absent =>
    # probe as before (older runner bundles don't send it).
    requires_param = request.GET.get("requires")
    requires = {r.strip() for r in requires_param.split(",") if r.strip()} if requires_param else None
    probe_cchq = (requires is None) or ("commcare_hq" in requires)

    # Program scope: a program-owned workflow's runner sends ?program_id=
    # (and NO opportunity_id) because the record has program_id set and
    # opportunity_id=None. There's no single CCHQ domain to probe at program
    # scope — the workflow spans several opps, each with its own domain, and
    # the per-opp pipeline stream does the real CCHQ enforcement. So instead
    # of a per-opp CCHQ ping we verify PROGRAM membership: if the user has
    # access to the program, the required providers are reported active
    # (token-alive still gates commcare_hq so a genuinely dead token surfaces
    # the Authorize gate). Opportunity behavior below is unchanged.
    program_id_param = request.GET.get("program_id")
    if program_id_param in (None, "", "undefined", "null"):
        program_id_param = None
    program_scoped = bool(program_id_param) and not opportunity_id_param
    program_member = True
    if program_scoped:
        try:
            program_id_int = int(program_id_param)
        except (TypeError, ValueError):
            program_id_int = None
        org_data = get_org_data(request) or {}
        program_ids = {p.get("id") for p in org_data.get("programs", []) if p.get("id") is not None}
        # If we have cached program data, require membership; if the OAuth
        # program cache is empty (org_data not yet hydrated), pass through —
        # the pipeline endpoints re-enforce access per-opp. Mirrors
        # validate_context_access's cache-empty passthrough.
        if program_ids and program_id_int is not None:
            program_member = program_id_int in program_ids
        if not program_member:
            logger.info(
                "auth-status: user %s requested program %s they are not a member of",
                getattr(request.user, "username", "?"),
                program_id_param,
            )

    def _is_active(session_key: str) -> bool:
        """Timestamp check against the *current* session state."""
        oauth = request.session.get(session_key, {}) or {}
        if not oauth.get("access_token"):
            return False
        return timezone.now().timestamp() < oauth.get("expires_at", 0)

    # ---- Connect -----------------------------------------------------------
    if not _is_active("labs_oauth"):
        # Try a silent refresh before declaring inactive.
        refresh_connect_token(request)
    connect_active = _is_active("labs_oauth")

    # ---- OCS ---------------------------------------------------------------
    if not _is_active("ocs_oauth"):
        try:
            with OCSDataAccess(request) as ocs_client:
                ocs_client._refresh_token()
        except Exception:
            logger.exception("OCS silent refresh attempt raised")
    ocs_active = _is_active("ocs_oauth")

    # ---- CommCare HQ -------------------------------------------------------
    # Two distinct questions:
    #   1) Is the OAuth token alive at all? (verify_token_alive — domain-less)
    #   2) Does this token have access to the *specific* domain pipelines need?
    #      (verify_hq_access — pings form/v1 on the opp's domain)
    #
    # The two answers map to different user-facing actions:
    #   token dead     → "Authorize CommCare HQ" (re-auth fixes it)
    #   wrong domain   → "Your account doesn't have access to <domain>"
    #                    (re-auth WON'T fix it — needs HQ admin)
    cchq_active = _is_active("commcare_oauth")
    cchq_reason: str | None = None
    cchq_domain_for_probe: str | None = None

    # Unlike Connect/OCS above, a merely-expired (not revoked) CCHQ access
    # token used to go straight to "token_expired" here with no refresh
    # attempt at all: the real-ping branch below is only reached when
    # cchq_active is ALREADY True, so a token that expired purely by
    # timestamp (they're commonly ~1hr, see oauth_views.py) skipped the
    # refresh-token exchange entirely and forced the user through the full
    # OAuth screen even though the stored refresh_token was still good.
    # Mirror the silent-refresh-before-declaring-dead pattern used for
    # Connect/OCS just above.
    if not cchq_active and (request.session.get("commcare_oauth") or {}).get("refresh_token"):
        try:
            CommCareDataAccess(request, "")._refresh_token()
        except Exception:
            logger.exception("CCHQ silent refresh attempt raised")
        cchq_active = _is_active("commcare_oauth")

    if opportunity_id_param and probe_cchq:
        try:
            from connect_labs.labs.analysis.data_access import fetch_opportunity_metadata

            access_token = (request.session.get("labs_oauth") or {}).get("access_token", "")
            if access_token:
                # Short timeout: a user is watching a spinner on this, and the
                # probe fails open (except below), so favour failing fast over
                # hanging when Connect is slow/blipping.
                metadata = fetch_opportunity_metadata(access_token, int(opportunity_id_param), timeout=8.0)
                cchq_domain_for_probe = metadata.get("cc_domain") or None
        except Exception:
            logger.exception("Failed to look up cc_domain for auth-status probe")

    cchq_plan_refused = False
    if cchq_active and probe_cchq:
        # NOTE: this supersedes PR #104's "skip the probe when timestamp
        # is active" approach. PR #104 was solving the right problem
        # (false-negative loop for users without domain membership) but
        # via a workaround. Here we fix the root cause: switch the probe
        # from /api/application/v1 (needs app-builder scope LLO accounts
        # often lack) to /api/form/v1 (the SAME endpoint pipelines use),
        # AND split token-alive from domain-access so the UI can say
        # "account lacks access to <domain>" instead of looping on
        # Authorize. See verify_token_alive vs verify_hq_access.
        try:
            client = CommCareDataAccess(request, cchq_domain_for_probe or "")
            if not client.verify_token_alive():
                cchq_active = False
                cchq_reason = "token_expired"
            elif cchq_domain_for_probe and not client.verify_hq_access():
                # Token works, but the user can't read forms in this opp's
                # domain. Re-auth would not fix this — surface the actual
                # situation so the user can talk to a CCHQ admin.
                cchq_active = False
                cchq_reason = "no_domain_access"
                cchq_plan_refused = client.plan_refused is True
        except Exception:
            logger.exception("CCHQ probe raised")
            cchq_active = False
            cchq_reason = "probe_error"
    elif not cchq_active:
        cchq_reason = "token_expired"

    cchq_payload: dict = {
        "active": cchq_active,
        "authorize_url": reverse("labs:commcare_initiate") + "?" + urlencode({"next": next_url}),
        "label": "CommCare HQ",
    }
    if cchq_reason:
        cchq_payload["reason"] = cchq_reason
    if cchq_reason == "no_domain_access" and cchq_domain_for_probe:
        cchq_payload["domain"] = cchq_domain_for_probe
        cchq_payload["message"] = (
            plan_refusal_text(cchq_domain_for_probe)
            if cchq_plan_refused
            else f"Your CommCare HQ account does not have form-read access to "
            f"{cchq_domain_for_probe!r}. Re-authorizing won't fix this — "
            f"contact a CommCare HQ admin to add your account to that project."
        )

    return JsonResponse(
        {
            "connect": {
                "active": connect_active,
                "authorize_url": "/labs/login/?" + urlencode({"next": next_url}),
                "label": "Connect",
            },
            "commcare_hq": cchq_payload,
            "ocs": {
                "active": ocs_active,
                "authorize_url": reverse("labs:ocs_initiate") + "?" + urlencode({"next": next_url}),
                "label": "OCS",
            },
        }
    )


@login_required
@require_GET
def get_workers_api(request):
    """API endpoint to fetch workers for an opportunity."""
    opportunity_id = _scoped_opportunity_id(request)

    if not opportunity_id:
        return JsonResponse({"error": "opportunity_id required"}, status=400)

    try:
        data_access = WorkflowDataAccess(request=request)
        workers = data_access.get_workers(opportunity_id)
        return JsonResponse({"workers": workers})
    except Exception:
        logger.exception("Failed to fetch workers")
        return JsonResponse({"error": "An internal error occurred"}, status=500)


class OpportunityFLWListAPIView(LoginRequiredMixin, View):
    """List FLWs for one or more opportunities, enriched with audit history.

    Generic render-support endpoint for workflow templates' render_code: shows
    per-FLW past assessment results and open-task indicators during FLW
    selection. Lives in the workflow app (not a specific template package) so
    any template can consume it at /labs/workflow/api/opportunity-flws/.

    History is assembled from traditional audit sessions, monitoring workflow
    runs, and open tasks.
    """

    def post(self, request):
        from connect_labs.labs.analysis.data_access import fetch_flw_names

        try:
            data = json.loads(request.body)
            opportunity_ids = data.get("opportunities", [])

            if not opportunity_ids:
                return JsonResponse({"error": "No opportunities provided"}, status=400)

            access_token = request.session.get("labs_oauth", {}).get("access_token")
            if not access_token:
                return JsonResponse({"error": "Not authenticated"}, status=401)

            # Fetch users for each opportunity and merge
            all_flws = []
            seen_usernames = set()

            for opp_id in opportunity_ids:
                try:
                    flw_names = fetch_flw_names(access_token, opp_id)
                    for username, display_name in flw_names.items():
                        if username not in seen_usernames:
                            seen_usernames.add(username)
                            all_flws.append(
                                {
                                    "username": username,
                                    "name": display_name,
                                    "connect_id": username,
                                    "opportunity_id": opp_id,
                                }
                            )
                except Exception as e:
                    logger.warning(f"Failed to fetch FLWs for opportunity {opp_id}: {e}")

            # Enrich with audit history and task indicators
            flw_history = self._build_flw_history(request)
            for flw in all_flws:
                flw["history"] = flw_history.get(flw["username"].lower(), flw_history.get(flw["username"], {}))

            return JsonResponse(
                {
                    "success": True,
                    "flws": all_flws,
                    "total": len(all_flws),
                }
            )

        except json.JSONDecodeError:
            return JsonResponse({"error": "Invalid JSON"}, status=400)
        except Exception as e:
            logger.error(f"Failed to list opportunity FLWs: {e}", exc_info=True)
            return JsonResponse({"error": str(e)}, status=500)

    def _build_flw_history(self, request):
        """Build per-FLW audit history from both audit sessions and workflow runs.

        Returns dict: {username: {last_audit_date, last_audit_result, audit_count,
                                   open_task_count, latest_task_date, latest_task_title}}

        Reads from two sources:
        - Traditional audit sessions (via AuditDataAccess) — single FLW per session
        - Monitoring workflow runs (via WorkflowDataAccess) — per-FLW results in state.flw_results
        """
        from collections import defaultdict

        history = defaultdict(
            lambda: {
                "last_audit_date": None,
                "last_audit_result": None,
                "audit_count": 0,
                "open_task_count": 0,
                "latest_task_id": None,
                "latest_task_date": None,
                "latest_task_title": None,
            }
        )

        # 1. Read traditional audit sessions
        try:
            data_access = AuditDataAccess(request=request)
            all_sessions = data_access.get_audit_sessions()
            data_access.close()

            for session in all_sessions:
                # Traditional audit: single FLW per session
                username = session.flw_username
                if not username:
                    continue
                result = session.overall_result
                if not result:
                    continue
                h = history[username]
                h["audit_count"] += 1
                session_date = session.data.get("created_at") or session.data.get("start_date")
                if session_date:
                    if not h["last_audit_date"] or session_date > h["last_audit_date"]:
                        h["last_audit_date"] = session_date
                        h["last_audit_result"] = result.lower()
        except Exception as e:
            logger.warning(f"Failed to fetch audit history: {e}")

        # 2. Read monitoring results from workflow runs
        try:
            wf_access = WorkflowDataAccess(request=request)
            all_runs = wf_access.list_runs()
            wf_access.close()

            for run in all_runs:
                state = run.data.get("state", {})
                flw_results = state.get("worker_results", state.get("flw_results", {}))
                if not flw_results:
                    continue
                for username, result_data in flw_results.items():
                    assessed_at = result_data.get("assessed_at")
                    result = result_data.get("result")
                    if not result:
                        continue
                    h = history[username]
                    h["audit_count"] += 1
                    if not h["last_audit_date"] or (assessed_at and assessed_at > h["last_audit_date"]):
                        h["last_audit_date"] = assessed_at
                        h["last_audit_result"] = result
        except Exception as e:
            logger.warning(f"Failed to fetch workflow monitoring history: {e}")

        # 3. Fetch open tasks
        try:
            task_access = TaskDataAccess(request=request)
            all_tasks = task_access.get_tasks()
            task_access.close()

            for task in all_tasks:
                username = task.task_username
                if not username:
                    continue
                if task.status != "closed":
                    h = history[username]
                    h["open_task_count"] += 1
                    task_date = None
                    if task.date_created:
                        task_date = task.date_created.isoformat()
                    if task_date and (not h["latest_task_date"] or task_date > h["latest_task_date"]):
                        h["latest_task_id"] = task.id
                        h["latest_task_date"] = task_date
                        h["latest_task_title"] = task.title
        except Exception as e:
            logger.warning(f"Failed to fetch task history: {e}")

        return dict(history)


@login_required
@require_POST
def update_state_api(request, run_id):
    """API endpoint to update workflow run state.

    Refuses with 409 if the run is already completed — completed runs are
    immutable artifacts — unless the write carries only follow-up links
    (``POST_COMPLETION_STATE_KEYS``, e.g. the task opened for a worker), which
    a completed run still takes without reopening.
    """
    try:
        data = json.loads(request.body)
        new_state = data.get("state")

        if new_state is None:
            return JsonResponse({"error": "state required in request body"}, status=400)

        data_access = WorkflowDataAccess(request=request)
        # POSTs carry the hint in the JSON body, not the querystring: LabsContextMiddleware
        # only decorates GETs, and a POST body is the one thing a redirect cannot preserve.
        run = data_access.get_run(run_id, program_hint=_coerce_int(data.get("owning_program_id")))
        if not run:
            return JsonResponse({"error": "Run not found"}, status=404)
        # From the sandbox frame: its own run, or (asked first by the host) a run of a
        # workflow it declares -- never any run the viewer can write.
        no = declared_reads.run_refusal(request, run)
        if no is not None:
            return no
        if run.is_completed and not accepted_after_completion(new_state):
            return JsonResponse(
                {"error": "Run is completed; state is immutable. Start a new run."},
                status=409,
            )

        updated_run = data_access.update_run_state(run_id, new_state, run=run)

        if updated_run:
            s3_export.upsert_workflow_run(
                updated_run,
                username=getattr(request.user, "username", "") or "",
            )
            return JsonResponse(
                {
                    "success": True,
                    "run": {
                        "id": updated_run.id,
                        "state": updated_run.data.get("state", {}),
                    },
                }
            )
        else:
            return JsonResponse({"error": "Failed to update run state"}, status=500)

    except json.JSONDecodeError:
        return JsonResponse({"error": "Invalid JSON"}, status=400)
    except Exception:
        logger.exception("Failed to update run state")
        return JsonResponse({"error": "An internal error occurred"}, status=500)


@login_required
@require_POST
def reconcile_generation_api(request, run_id):
    """Reconcile a program-audit run's per-opp ``generation`` statuses from the
    AUTHORITATIVE per-opp run state.

    The program creator fans out one async audit job per opportunity; each job
    writes its completion only to ITS OWN run's ``active_job`` — nothing writes it
    back to the program run's ``generation`` (and a client state write races the
    runner's refetch + prod read-after-write lag, so it can't win). This endpoint
    is the server-side, program-scoped writer: for each ``running`` generation
    entry whose opp run is terminal, it flips the entry to its terminal status +
    real audit count and persists it, so the program state (and its S3 export)
    are accurate. MONOTONIC — only running→terminal, never reverts — so repeated /
    concurrent calls converge.
    """
    from connect_labs.audit.data_access import AuditDataAccess

    access_token = request.session.get("labs_oauth", {}).get("access_token")
    if not access_token:
        return JsonResponse({"error": "Not authenticated"}, status=401)

    pwda = WorkflowDataAccess(request=request)  # program-scoped via session labs_context
    try:
        run = pwda.get_run(run_id)
        if not run:
            return JsonResponse({"error": "Run not found"}, status=404)
        # From the sandbox frame: its own run only, and only the opportunities its
        # workflow covers. The entries are run state the frame can write, so they
        # cannot be what says which opportunity is read.
        no = declared_reads.run_refusal(request, run)
        if no is not None:
            return no
        covered = declared_reads.covered_opportunity_ids(request)
        state = run.data.get("state", {}) or {}
        generation = dict(state.get("generation") or {})
        if run.is_completed:
            return JsonResponse({"success": True, "generation": generation})

        changed = False
        for key, entry in generation.items():
            if not isinstance(entry, dict) or entry.get("status") != "running":
                continue
            opp_id = entry.get("opportunity_id")
            opp_run_id = entry.get("run_id")
            if opp_id is None or opp_run_id is None:
                continue
            if covered is not None and _coerce_int(opp_id) not in covered:
                continue

            owda = WorkflowDataAccess(access_token=access_token, opportunity_id=opp_id)
            try:
                opp_run = owda.get_run(opp_run_id)
            finally:
                owda.close()
            aj = ((getattr(opp_run, "data", None) or {}).get("state", {}) or {}).get("active_job", {}) or {}
            aj_status = aj.get("status")
            if aj_status not in ("completed", "failed", "cancelled"):
                continue  # still running / unknown — leave as-is (monotonic)

            ada = AuditDataAccess(request=request, access_token=access_token, opportunity_id=opp_id)
            try:
                sessions = ada.get_sessions_by_workflow_run(opp_run_id)
            finally:
                ada.close()
            count = len(sessions or [])
            # A completed job with no audits didn't really finish; surface as failed.
            term = (
                "ready"
                if (aj_status == "completed" and count > 0)
                else ("failed" if aj_status != "cancelled" else "cancelled")
            )
            generation[key] = {**entry, "status": term, "session_count": count}
            changed = True

        if changed:
            pwda.update_run_state(run_id, {"generation": generation}, run=run)
        return JsonResponse({"success": True, "generation": generation, "reconciled": changed})
    except Exception:
        logger.exception("Failed to reconcile generation for run %s", run_id)
        return JsonResponse({"error": "An internal error occurred"}, status=500)
    finally:
        pwda.close()


@login_required
@require_POST
def save_worker_result_api(request, run_id):
    """Save an assessment result for a worker in a workflow run.

    Handles the shallow-merge caveat: reads the full worker_results dict,
    adds/updates the entry for the specified worker, then writes the entire
    dict back via update_run_state().

    Request body:
        {
            "username": "worker@example.com",
            "result": "eligible_for_renewal" | "probation" | "requires_improvement" | "suspended" | null,
            "notes": "Optional notes"
        }
    """
    VALID_RESULTS = ("eligible_for_renewal", "probation", "requires_improvement", "suspended")

    data_access = None
    try:
        data = json.loads(request.body)
        username = data.get("username")
        result = data.get("result")
        notes = data.get("notes", "")

        if not username:
            return JsonResponse({"error": "username is required"}, status=400)

        if result and result not in VALID_RESULTS:
            return JsonResponse(
                {"error": f"result must be one of {VALID_RESULTS} or null"},
                status=400,
            )

        data_access = WorkflowDataAccess(request=request)
        run = data_access.get_run(run_id)
        if not run:
            return JsonResponse({"error": "Run not found"}, status=404)
        if run.is_completed:
            return JsonResponse(
                {"error": "Run is completed; worker results are immutable. Start a new run."},
                status=409,
            )

        # Read-modify-write: get full worker_results, update one entry, write back
        current_state = run.data.get("state", {})
        current_results = current_state.get("worker_results") or current_state.get("flw_results", {})

        from datetime import datetime
        from datetime import timezone as tz

        updated_results = {
            **current_results,
            username: {
                "result": result,
                "notes": notes,
                "assessed_by": request.user.id if request.user.is_authenticated else 0,
                "assessed_at": datetime.now(tz.utc).isoformat(),
            },
        }

        # Write back the full dict (shallow merge safe)
        updated_run = data_access.update_run_state(
            run_id,
            {
                "worker_results": updated_results,
            },
            run=run,
        )

        if not updated_run:
            return JsonResponse({"error": "Failed to update run"}, status=500)

        # Compute progress
        selected = current_state.get("selected_workers") or current_state.get("selected_flws", [])
        total = len(selected)
        assessed = sum(1 for u in selected if updated_results.get(u, {}).get("result"))
        pct = round((assessed / total) * 100) if total > 0 else 0

        return JsonResponse(
            {
                "success": True,
                "worker_results": updated_results,
                "progress": {"percentage": pct, "assessed": assessed, "total": total},
            }
        )

    except json.JSONDecodeError:
        return JsonResponse({"error": "Invalid JSON"}, status=400)
    except Exception:
        logger.exception("Failed to save worker result for run %s", run_id)
        return JsonResponse({"error": "An internal error occurred"}, status=500)
    finally:
        if data_access:
            data_access.close()


def _snapshot_build_error_response(e):
    """Map a SnapshotBuildError onto this API's HTTP shape."""
    if e.code == "definition_not_found":
        return JsonResponse({"error": "Workflow definition not found"}, status=404)
    if e.code == "pipeline_not_readable":
        return JsonResponse({"error": e.message, "code": e.code}, status=404)
    if e.code == "cache_miss":
        return JsonResponse(
            {
                "error": (
                    "The dashboard data is no longer cached, so the snapshot can't capture what "
                    "you were reviewing. Reload the run page, let the dashboard finish loading, "
                    "then try again. (" + e.message + ")"
                ),
                "code": e.code,
            },
            status=409,
        )
    if e.code == "not_staged":
        # The run stays in_progress, which is the whole point: an empty snapshot on
        # a completed run is unrecoverable, an un-completed run is not.
        return JsonResponse({"error": e.message, "missing_state_keys": e.missing, "code": e.code}, status=400)
    if e.code == "non_dict":
        return JsonResponse({"error": "Snapshot builder returned non-dict; run stays in_progress"}, status=500)
    return JsonResponse({"error": e.message, "code": e.code}, status=400)


# One live preview build per viewer and run, and its answer kept briefly (#2810).
# A report page asks for its preview from several render fetchers at once, and a
# build is minutes of one statement on a big opportunity. Built side by side, six
# builds of one run held a web task at 70-100% CPU and labs p95 at 20-31s for 20
# minutes on 2026-11-19 (`labs-jj-alb-latency-high`). Now the first request builds,
# the others get the same 202 a cold cache gives (the sandbox host polls it), and the
# polls read the finished answer. The key carries the run's own data, so a state
# edit is a new key; `?refresh=1` skips the stored answer.
PREVIEW_RESULT_SECONDS = 120
PREVIEW_BUILDING_MESSAGE = "Building the report from the cached data."
# Where a viewer (re)connects CommCare HQ: the browser OAuth flow labs stores their token from.
CCHQ_RECONNECT_URL = "/labs/commcare/initiate/"


def _cchq_reconnect_response(domain: str | None = None) -> JsonResponse:
    """409: this viewer's CommCare HQ login cannot read the report's HQ pipelines.
    Nothing but reconnecting fixes it, so say that rather than "could not be loaded"."""
    return JsonResponse(
        {
            "error": (
                "This report reads CommCare HQ data, and CommCare HQ did not accept "
                "your connection (it may have expired). Reconnect CommCare HQ at "
                + CCHQ_RECONNECT_URL
                + ", then come back and press Retry. If it still fails, your CommCare "
                "HQ account may not have access to this report's project space."
            ),
            "code": "cchq_reconnect",
            "reconnect_url": CCHQ_RECONNECT_URL,
            "cchq_auth_required": True,
            "domain": domain,
        },
        status=409,
    )


def _preview_keys(request, run) -> tuple[str, str]:
    data = getattr(run, "data", None) or {}
    digest = hashlib.sha256(json.dumps(data, sort_keys=True, default=str).encode()).hexdigest()[:16]
    user = getattr(getattr(request, "user", None), "pk", None)
    base = f"snapshot_preview:{user}:{int(run.id)}"
    return f"{base}:build", f"{base}:result:{run.definition_id}:{digest}"


def _shared_preview_keys(run, scope_tag: str) -> tuple[str, str]:
    """`_preview_keys` for an answer every viewer of the run in this scope shares
    (`config.preview_shared`): no viewer in it."""
    data = getattr(run, "data", None) or {}
    digest = hashlib.sha256(json.dumps(data, sort_keys=True, default=str).encode()).hexdigest()[:16]
    base = f"snapshot_preview:shared:{scope_tag}:{int(run.id)}"
    return f"{base}:build", f"{base}:result:{run.definition_id}:{digest}"


#: How long a reader's opportunity names are remembered for a shared answer.
READER_SECONDS = 600
#: How long a reader's worker list is: it carries live counts (see WorkflowRunView._load_workers, #1301),
#: so only long enough that the polls of one wait do not each ask Connect again.
READER_WORKERS_SECONDS = 60


def _cache_get(key):
    try:
        return cache.get(key)
    except Exception:  # noqa: BLE001 -- the cache is an optimisation here
        return None


def _cache_set(key, value, seconds):
    try:
        cache.set(key, value, seconds)
    except Exception:  # noqa: BLE001
        pass


def _reader_view(request, data_access, body: dict) -> dict:
    """A shared kept answer as this reader sees it (preview_build.personalise): their own worker list,
    read with their own token (only when the build captured one), and their opportunity names."""
    from connect_labs.workflow import preview_build
    from connect_labs.workflow.data_access import in_project_scope
    from connect_labs.workflow.snapshot_builders import opportunity_labels

    ids = sorted({int(o) for o in (body.get("opportunity_ids") or [body.get("opportunity_id")]) if o})
    user = _viewer_pk(request)
    tag = ",".join(str(i) for i in ids)
    workers = None
    if body.get("reader_workers") and not in_project_scope(data_access):
        key = f"preview_reader_workers:{user}:{tag}"
        workers = _cache_get(key)
        if workers is None:
            # Concurrent, one call per opportunity; one the reader cannot list shows no workers.
            workers = WorkflowRunView._load_workers(data_access, ids)
            _cache_set(key, workers, READER_WORKERS_SECONDS)
    key = f"preview_reader_labels:{user}:{tag}"
    labels = _cache_get(key)
    if labels is None:
        try:
            labels = opportunity_labels(ids, request=request)
        except Exception:  # noqa: BLE001 -- a name is a label
            labels = {}
        _cache_set(key, labels, READER_SECONDS)
    return preview_build.personalise(body, workers=workers, labels=labels)


def _remember_preview(result_key: str, body: dict) -> None:
    try:
        cache.set(result_key, body, PREVIEW_RESULT_SECONDS)
    except Exception:  # noqa: BLE001 -- an unstored answer is only a slower next read
        logger.warning("could not store preview %s", result_key, exc_info=True)


def _preview_on_worker(request, data_access, run, *, start_again: bool = False) -> JsonResponse | None:
    """The live preview of a report with `config.preview_on_worker`: built on a worker and
    kept until its data changes (preview_build.py). None for every other report, which
    builds in the request as before.

    Answers, in order: the kept answer for this viewer, run state and cached data; 202
    while the cache fills or the build runs; the build's failure, kept a while for this data
    (`preview_build.keep_failure`; `?retry=<its id>` builds again); else queue the build and
    answer 202. A build that finds the cache missing makes this fill it, the
    same fill a request-side build would have asked for. `start_again` builds past a kept failure
    somebody has been told of, as "Try again" does, and says which on the response (`failed_before`).

    Stale while revalidating: when this viewer already has an answer for the run built
    from older data, every one of those 202s is that answer instead, marked `stale`, so
    nobody waits on a refresh. And a report whose visits come through the change feed
    (`connect_visits_feed`) is refreshed in the background once the feed was last brought
    up to date more than `preview_build.FRESH_MINUTES` ago: the reader gets the kept
    answer at once, marked `refreshing`.
    """
    from connect_labs.workflow import preview_build
    from connect_labs.workflow.tasks import build_preview_snapshot

    definition = data_access.get_definition(run.definition_id)
    if definition is None or not preview_build.on_worker(definition):
        return None
    opportunity_ids = definition.opportunity_ids or ([run.opportunity_id] if run.opportunity_id else [])
    refresh = request.GET.get("refresh") == "1"
    # The raw slots this report's build reads (None: every slot of its opportunities), so another
    # report's write on the same opportunity does not make this one's kept answer stale.
    stamp, slots, feed_slots, stamp_complete = preview_build.stamp_sources(request, definition)
    if refresh:
        preview_build.forget_fingerprint(opportunity_ids, slots)
    # While this report's fill runs, the poll is answered from the fill alone (below), and the data
    # fingerprint is never taken. It reads every cached row of the opportunity, the rows the fill is
    # writing: mid-fill it took 24-110 s a poll, recomputed by every poll as its 30 s memo lapsed, and
    # paged labs-jj-alb-latency-high on 9 Dec 2026 (MBW opp 765, three fills, ~970 polls in 45 min).
    # A fingerprint taken mid-fill is stale by the next write anyway, and the older answer shown while
    # waiting is found by run prefix, not fingerprint.
    fill = visit_warm_slot(run.definition_id)
    filling = None if refresh else fill.state()
    fingerprint = None if filling else preview_build.data_fingerprint(opportunity_ids, slots)
    scope_opportunity = getattr(data_access, "opportunity_id", None)
    scope_program = getattr(data_access, "program_id", None)
    scope = (
        {"program_id": scope_program}
        if scope_program and not scope_opportunity
        else {"opportunity_id": int(scope_opportunity or run.opportunity_id or (opportunity_ids or [0])[0])}
    )
    # One answer for every viewer (config.preview_shared), unless this reader's stamp is not the whole
    # one: then their own, as before. The scope is in the key: a program-scoped build reads more.
    share = stamp_complete and preview_build.shared(definition)
    if share:
        scope_tag = f"p{scope['program_id']}" if "program_id" in scope else f"o{scope['opportunity_id']}"
        build_key, result_key = _shared_preview_keys(run, scope_tag)
        shared_base = build_key[: -len("build")]
    else:
        build_key, result_key = _preview_keys(request, run)
    build_key += ":worker"
    # The definition the figures are computed from is part of the key, beside the data. An answer
    # for this run under any definition or data (`run_prefix`) is what is shown, marked stale,
    # while the current one builds.
    run_prefix = result_key + ":"
    answer_prefix = f"{run_prefix}{stamp}:"
    # None while filling: no answer is looked up or kept under it, as the fill returns first.
    result_key = None if fingerprint is None else answer_prefix + fingerprint

    def answer(body, **extra):
        if share:
            body = _reader_view(request, data_access, body)
        return JsonResponse({**body, **extra})

    def failed(failure):
        """A kept failure: beside the older answer when there is one. The header is for the page's host,
        which offers "Try again" for any render (components/workflow/sandbox/host.ts)."""
        if older is not None:
            response = answer(older, stale=True, refresh_error=failure["error"], retry=failure["id"])
        else:
            response = JsonResponse(
                {"error": failure["error"], "code": failure["code"], "retry": failure["id"]},
                status=failure["status"],
            )
        response["X-Labs-Preview-Retry"] = failure["id"]
        return response

    def killed():
        """Its worker was killed each time it was tried, so it is not started again unasked."""
        return preview_build.keep_failure(
            build_key, result_key, error=preview_build.KILLED, code="build_failed", replace=False
        )

    owner = _warm_owner(definition, opportunity_ids)
    can_fill = _warm_cache_on_read(definition) and owner is not None
    connect_token = (request.session.get("labs_oauth", {}) or {}).get("access_token")

    def build_kwargs():
        """The build this poll would queue: queued now, or after a fill (`then_build`), so a fill
        started here rebuilds the report even if nobody is still on the page."""
        labels = {}
        try:
            from connect_labs.workflow.snapshot_builders import opportunity_labels

            labels = opportunity_labels(opportunity_ids, request=request)
        except Exception:  # noqa: BLE001 -- a name is a label, never a reason to fail
            logger.warning("could not read opportunity names for run %s", run.id, exc_info=True)
        return {
            "run_id": int(run.id),
            "scope": scope,
            "build_key": build_key,
            "result_key": result_key,
            "user_id": _viewer_pk(request),
            "labels": labels,
            "answer_prefix": answer_prefix,
            "opportunity_ids": [int(o) for o in opportunity_ids],
            **({"slots": slots} if slots is not None else {}),
            **({"shared_prefix": shared_base} if share else {}),
        }

    # Where this reader may fill on read, a build that finds its cache missing queues the fill itself.
    heal = (
        {
            "definition_id": int(definition.id),
            "owner_opportunity_id": int(owner),
            "scope": _warm_scope(data_access, owner),
            "user_id": _viewer_pk(request),
        }
        if can_fill
        else None
    )

    if not refresh and not filling:
        kept = preview_build.load(result_key)
        if kept is not None:
            if can_fill and not fill.state() and preview_build.feed_needs_refresh(opportunity_ids, feed_slots):
                try:
                    preview_build.forget_fingerprint(opportunity_ids, slots)
                    queued = _warm_in_background(
                        request, data_access, definition, opportunity_ids, then_build=build_kwargs()
                    )
                    # A refusal (no HQ login, 409) queues nothing: the answer is not refreshing.
                    if queued.status_code == 202:
                        kept = {**kept, "refreshing": True}
                except Exception:  # noqa: BLE001 -- the kept figures are still the answer
                    logger.warning("could not queue the feed refresh for run %s", run.id, exc_info=True)
            return answer(kept)
    older = (
        None
        if refresh
        else preview_build.load_latest(
            run_id=run.id, user_id=None if share else _viewer_pk(request), prefix=run_prefix
        )
    )

    def waiting(state, message):
        if older is not None:
            return answer(older, stale=True, refreshing=True)
        return warming_response(request, state, message)

    # Seen above, or started since: either way the poll waits on it. Never re-read a fill seen above as
    # over, or a fill that ended meanwhile would carry on below with no fingerprint.
    filling = filling or fill.state()
    if filling:
        return waiting(filling, COLD_CACHE_MESSAGE)

    building = WarmSlot(build_key)
    in_flight = building.state()
    if in_flight is not None:
        return waiting(in_flight, PREVIEW_BUILDING_MESSAGE)
    viewer = _viewer_pk(request)
    failed_before = None
    failure = None if refresh else preview_build.failure_for(build_key, result_key, user_id=viewer)
    if failure is not None:
        # Its outcome still there: nobody has heard of it yet, so a Save says it before it builds again.
        unsaid = (building.outcome() or {}).get("kept")
        if request.GET.get("retry") != failure["id"] and (unsaid or not start_again):
            if unsaid:
                building.take_outcome()
            return failed(failure)
        failed_before = failure["reason"]
        if preview_build.spend_failure(build_key, failure):
            building.start_afresh()
            fill.start_afresh()
    finished = building.take_outcome()
    if finished is not None and finished.get("kept"):
        # The worker kept this failure, and it is not this reader's to hear: over, spent, another person's,
        # or for other data. A refresh skipped the look above, and hears how its own build ended.
        said = refresh and preview_build.failure_for(build_key, finished["result_key"], user_id=viewer)
        if said:
            return failed(said)
        finished = None
    if finished is not None and finished.get("stored") and not refresh:
        kept = preview_build.load(result_key)
        if kept is not None:
            return answer(kept)  # it finished since this poll looked
    if finished is not None and finished.get("error"):
        if finished.get("code") in preview_build.FILL_CODES:
            if can_fill:
                done = fill.outcome()
                if done is not None and (done.get("kept") == build_key or done.get("user_id") not in (None, viewer)):
                    done = None  # kept above and spent since, or about another person's sign-in or access
                else:
                    fill.take_outcome()
                if done is not None and done.get("code") == "cchq_reconnect":
                    return _cchq_reconnect_response()
                if done is not None and done.get("error"):
                    # A fill nobody's build was waiting on, or one refused after its worker was killed.
                    return failed(
                        preview_build.keep_failure(
                            build_key,
                            result_key,
                            error=preview_build.fill_error(done["error"], done.get("code")),
                            code="warm_failed",
                            user_id=done.get("user_id"),
                            replace=False,
                        )
                    )
                if done is None:
                    preview_build.forget_fingerprint(opportunity_ids, slots)
                    warming = _warm_in_background(
                        request,
                        data_access,
                        definition,
                        opportunity_ids,
                        then_build={**build_kwargs(), "needed": True},
                    )
                    if older is not None and warming.status_code == 202:
                        return answer(older, stale=True, refreshing=True)
                    return warming
                # The fill finished cleanly since: build again below.
            else:
                return JsonResponse({"error": finished["error"], "code": finished.get("code")}, status=409)
        elif finished.get("code") == "fill_lost":
            return failed(killed())
        else:
            # It never started (it could not be queued), so there is nothing to spare: the next look tries again.
            if older is not None:
                return answer(older, stale=True, refresh_error=finished["error"])
            return JsonResponse(
                {"error": f"The report could not be built: {finished['error']}", "code": "build_failed"}, status=502
            )

    kwargs = build_kwargs()
    building.queue_once(
        lambda claim: build_preview_snapshot.delay(connect_token, **kwargs, heal=heal, claim=claim),
        run_id=run.id,
    )
    in_flight = building.state()
    if in_flight is None and (building.outcome() or {}).get("code") == "fill_lost":
        building.take_outcome()
        return failed(killed())
    response = waiting(in_flight, PREVIEW_BUILDING_MESSAGE)
    response.failed_before = failed_before
    return response


def _viewer_pk(request):
    return getattr(getattr(request, "user", None), "pk", None)


@login_required
@require_GET
def preview_snapshot_api(request, run_id):
    """What completing this run WOULD store, built now and not persisted.

    A live run renders from this, and a completed run renders from the stored
    snapshot -- the same payload from the same builder, so the dashboard is one
    view over one shape rather than a JavaScript re-implementation for the live
    case. For a completed run the stored snapshot is returned as-is.

    `cache` says whether the visit cache behind the build was cold or partial:
    a preview over a cold cache is every metric zero, which reads as a programme
    with no babies, and the payload cannot say so itself.
    """
    from connect_labs.workflow.snapshot_runtime import SnapshotBuildError, build_snapshot_for_run, cache_state

    data_access = None
    release = contextlib.ExitStack()
    try:
        data_access = WorkflowDataAccess(request=request)
        run = data_access.get_run(run_id, program_hint=_run_program_hint(request))
        if not run:
            return JsonResponse({"error": "Run not found"}, status=404)
        no = declared_reads.run_refusal(request, run)
        if no is not None:
            return no
        if run.is_completed and run.snapshot:
            return JsonResponse({"source": "stored", "snapshot": run.snapshot, "cache": None})

        worker_answer = _preview_on_worker(request, data_access, run)
        if worker_answer is not None:
            return worker_answer

        build_key, result_key = _preview_keys(request, run)
        if request.GET.get("refresh") != "1":
            answered = cache.get(result_key)
            if answered is not None:
                return JsonResponse(answered)

        # A fill under way answers before any building: this is what a reader's poll
        # hits every few seconds, and building over a half-filled cache is wasted work.
        def warm_opportunities(definition):
            return definition.opportunity_ids or ([run.opportunity_id] if run.opportunity_id else [])

        slot = visit_warm_slot(run.definition_id)
        filling = slot.state()
        if filling:
            # ...unless some of it has landed: a partial cache answers now, with its flag.
            definition = data_access.get_definition(run.definition_id)
            ids = warm_opportunities(definition) if definition is not None else []
            if not cache_state(ids).get("partial_cache"):
                return warming_response(request, filling, COLD_CACHE_MESSAGE)

        # One build of this run at a time for this viewer: the rest wait for its answer.
        building = WarmSlot(build_key)
        claimed = building.claim(run_id=run.id)
        if claimed is None:
            in_flight = building.state()
            if in_flight is not None:
                return warming_response(request, in_flight, PREVIEW_BUILDING_MESSAGE)
            # The holder may have just finished: try once more before calling the cache down.
            claimed = building.claim(run_id=run.id)
            if claimed is None and (in_flight := building.state()) is not None:
                return warming_response(request, in_flight, PREVIEW_BUILDING_MESSAGE)
            # Still no claim and no holder: the cache is unreachable, so build unguarded, as before.
        if claimed is not None:
            # Heartbeat-held, so a build killed with its worker frees the run within minutes.
            release.enter_context(building.running())
            # A build that finished just before this claim has already left its answer.
            if request.GET.get("refresh") != "1":
                answered = cache.get(result_key)
                if answered is not None:
                    return JsonResponse(answered)

        try:
            built = build_snapshot_for_run(
                data_access,
                run,
                request=request,
                program_id=getattr(data_access, "program_id", None),
            )
        except SnapshotBuildError as e:
            # A report that fills its own cache (`warm_cache_on_read`) has it filled,
            # rather than telling its reader to go and open some other page first. The
            # opportunity report streams no pipelines, so nothing else on its page would
            # ever fill it. The fill is off this request (cache_warm.py).
            definition = data_access.get_definition(run.definition_id) if e.code == "cache_miss" else None
            if (
                definition is None
                or not _warm_cache_on_read(definition)
                or _warm_owner(definition, warm_opportunities(definition)) is None
            ):
                return _snapshot_build_error_response(e)
            finished = slot.take_outcome()
            if finished is not None and finished.get("code") == "cchq_reconnect":
                # The fill ran as this viewer and had no usable CommCare HQ login to read
                # the workflow's HQ pipelines with (none, expired, or refused by HQ).
                # Another fill fails the same way, so tell them the one thing that fixes
                # it rather than "could not be loaded".
                return _cchq_reconnect_response()
            if finished is not None:
                # It already ran and the data is still not there: say so, and let the
                # reader's Retry try again. Filling again here would poll forever.
                return JsonResponse(
                    {
                        "error": f"The report's data could not be loaded: {finished.get('error') or e.message}",
                        "code": "warm_failed",
                    },
                    status=502,
                )
            return _warm_in_background(request, data_access, definition, warm_opportunities(definition))

        cache_report = cache_state(built["opportunity_ids"])
        if cache_report.get("cold_cache") or cache_report.get("partial_cache"):
            # A builder that does not read pipelines builds happily over a cold cache:
            # every figure zero. Cold, wait for the fill. Partial, answer now with the
            # flag the page already shows, and fill behind it, which is what makes that
            # notice's "reload in a minute" true.
            definition = data_access.get_definition(run.definition_id)
            if (
                definition is not None
                and _warm_cache_on_read(definition)
                and slot.outcome() is None
                and _warm_owner(definition, warm_opportunities(definition)) is not None
            ):
                try:
                    waiting = _warm_in_background(request, data_access, definition, warm_opportunities(definition))
                except Exception:
                    # Figures in hand are still worth answering with; cold ones are not.
                    if cache_report.get("cold_cache"):
                        raise
                    logger.warning("could not queue the fill behind a partial cache", exc_info=True)
                else:
                    if cache_report.get("cold_cache"):
                        return waiting
        body = {
            "source": "preview",
            "snapshot": built["payload"],
            "opportunity_id": built["opportunity_id"],
            "opportunity_ids": built["opportunity_ids"],
            "cache": cache_report,
        }
        if not (cache_report.get("cold_cache") or cache_report.get("partial_cache")):
            # A partial answer is not kept: the fill behind it is about to make it whole.
            _remember_preview(result_key, body)
        return JsonResponse(body)
    except Exception as exc:
        return _read_failed(exc, "Run", "Failed to preview snapshot for run %s", run_id)
    finally:
        release.close()
        if data_access:
            data_access.close()


class PipelineRowsError(Exception):
    """A pipeline-rows request that cannot be served, with the status the caller owes.

    Both transports (`pipeline_rows_api`, `PipelineRowsStreamView`) resolve a request
    through the same helpers below, so a validation rule cannot hold on one and not
    the other. Raising rather than returning is what lets the streaming view report
    the same failure as an SSE `error` event instead of a JSON body it cannot send
    once the stream has opened.
    """

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


def _parse_pipeline_rows_params(request) -> dict:
    """The query contract for both pipeline-rows transports.

    Split out of `pipeline_rows_api` when the streaming variant arrived: two copies
    of "at most 200 case_ids" is how the stream comes to accept what the JSON
    endpoint rejects.
    """
    alias = (request.GET.get("alias") or "").strip()
    # Both ids come from the URL, so each passes the context check (a labs-only one the
    # user cannot reach reads as absent).
    url_opp = _validated_opportunity_id(request, _coerce_int(request.GET.get("opportunity_id")))
    opportunity_id = _validated_opportunity_id(request, _coerce_int(request.GET.get("rows_opportunity_id"))) or url_opp
    # The scope the RECORDS (workflow, pipeline) are read in, as distinct from the
    # opportunity whose rows are wanted. They coincide for a single-opp caller and
    # diverge on a multi-opp drill.
    scope_opportunity_id = url_opp or opportunity_id
    if not alias or not opportunity_id:
        raise PipelineRowsError("alias and opportunity_id are required")
    case_ids = {c.strip() for c in (request.GET.get("case_ids") or "").split(",") if c.strip()}
    if len(case_ids) > MAX_ROWS_CASE_IDS:
        raise PipelineRowsError(f"at most {MAX_ROWS_CASE_IDS} case_ids")
    try:
        limit = max(1, min(int(request.GET.get("limit") or MAX_ROWS_DEFAULT_LIMIT), MAX_ROWS_HARD_LIMIT))
    except ValueError:
        raise PipelineRowsError("limit must be a number") from None
    # Which row column `case_ids` match. Default: the KMC pair (`baby_case_id`,
    # then `entity_id`) every existing caller relies on. A generic report names its
    # registry's entity key instead. Identifier-checked: it is a dict key, not SQL,
    # but a typo should be an error, not a filter that matches nothing.
    case_key = (request.GET.get("case_key") or "").strip()
    if case_key and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", case_key):
        raise PipelineRowsError("case_key must be a column name")
    return {
        "alias": alias,
        "opportunity_id": opportunity_id,
        "scope_opportunity_id": scope_opportunity_id,
        "case_key": case_key or None,
        "username": (request.GET.get("username") or "").strip(),
        "case_ids": case_ids,
        "limit": limit,
    }


def _resolve_pipeline_rows_pipeline(request, definition_id: int, params: dict, wf_access, pipeline_access_box: list):
    """Resolve (definition → alias → pipeline record → config) for a pipeline-rows read.

    Returns `(pipeline_id, config)` and appends the opened `PipelineDataAccess` to
    `pipeline_access_box` so the caller can close it in its own `finally` — the
    streaming view cannot use a `with` here because the access has to outlive this
    call and stay open for the whole stream.
    """
    alias = params["alias"]
    opportunity_id = params["opportunity_id"]
    definition = wf_access.get_definition(definition_id)
    if not definition:
        raise PipelineRowsError("Workflow not found", status=404)
    spanned = [int(o) for o in (definition.opportunity_ids or [])] or [opportunity_id]
    # No rows opportunity: only a program-scoped Drive pipeline can be read that way
    # (it belongs to the program, not to one opportunity) -- the caller checks that
    # once the config is known.
    if opportunity_id is not None and opportunity_id not in spanned:
        # The workflow's own opportunities are the only ones it may read.
        raise PipelineRowsError(f"workflow {definition_id} does not span opportunity {opportunity_id}", status=403)
    source = next((s for s in (definition.pipeline_sources or []) if s.get("alias") == alias), None)
    if not source or not source.get("pipeline_id"):
        raise PipelineRowsError(f"no pipeline source with alias {alias!r}", status=404)

    pipeline_id = int(source["pipeline_id"])
    # Where a fill on the worker finds this workflow again. A program-owned one is only
    # visible in its program: looked up in the rows opportunity it is "workflow N not found".
    owning_program = getattr(definition, "program_id", None)
    params["definition_scope"] = {"program_id": int(owning_program)} if owning_program else None
    # Scoped to the WORKFLOW, not to the rows. A pipeline record lives with the
    # workflow that references it (unless its source names a `home_scope`), and
    # `PipelineDataAccess` already splits the two: the client's own scope governs
    # the record read in `get_definition`, while `execute_pipeline` and
    # `get_cached_pipeline_result` take the data opportunity as an explicit
    # argument below. Building the client from the rows opp sent the record read
    # into an opportunity that does not own it -- "pipeline 19776 not found",
    # from a request that had already found the workflow.
    record_scope = (
        {"opportunity_id": params["scope_opportunity_id"]}
        if params.get("scope_opportunity_id")
        else {"program_id": params.get("scope_program_id") or getattr(definition, "program_id", None)}
    )
    pipeline_access = PipelineDataAccess(
        request=request,
        access_token=(request.session.get("labs_oauth", {}) or {}).get("access_token"),
        **record_scope,
    )
    pipeline_access_box.append(pipeline_access)
    # A referenced pipeline is read where it lives (its source's home_scope).
    pipeline_access.use_sources(definition.pipeline_sources)
    try:
        pdef = pipeline_access.get_definition(pipeline_id)
    except LabsAPIError as exc:
        # The client RAISES on Connect's 404 rather than returning None, so without
        # this the not-found check below is unreachable and every transport answers
        # its catch-all 500. Connect's 404 also means "this user may not read it":
        # a program-homed pipeline, opened by someone with only the opportunity
        # (#3783: one user's reloads paged labs-jj-alb-target-5xx-high).
        if exc.status_code != 404:
            raise
        home = pipeline_access.pipeline_homes.get(pipeline_id) or record_scope
        raise PipelineRowsError(str(PipelineNotReadable(pipeline_id, home)), status=404) from exc
    if not pdef or not pdef.schema:
        raise PipelineRowsError(f"pipeline {pipeline_id} not found", status=404)
    return pipeline_id, pipeline_access._schema_to_config(pdef.schema, pipeline_id)


def _filter_pipeline_rows(rows, params: dict) -> list:
    """Apply the request's worker/case/limit filters, tagging each row with its opp.

    Shared so the streaming transport cannot return a different set of rows from the
    JSON one for the same query — the whole point of the stream is that it is the
    same answer with progress in front of it.
    """
    username = params["username"]
    case_ids = params["case_ids"]
    limit = params["limit"]
    opportunity_id = params["opportunity_id"]
    out = []
    for row in rows or []:
        if username and (row.get("username") or "") != username:
            continue
        if case_ids:
            key = params.get("case_key")
            value = row.get(key) if key else (row.get("baby_case_id") or row.get("entity_id"))
            if str(value or "") not in case_ids:
                continue
        out.append({**row, "opportunity_id": opportunity_id})
        if len(out) >= limit:
            break
    return out


def _pipeline_rows_metadata(params: dict, pipeline_id: int, rows: list, from_cache: bool) -> dict:
    return {
        "alias": params["alias"],
        "pipeline_id": pipeline_id,
        "opportunity_id": params["opportunity_id"],
        "row_count": len(rows),
        "from_cache": from_cache,
        "truncated": len(rows) >= params["limit"],
    }


@login_required
@require_GET
def pipeline_rows_api(request, definition_id):
    """One pipeline alias's rows for ONE opportunity, filtered server-side.

    The alternative -- and what the worker review used to do -- is the framework's
    default: stream every pipeline's rows for every opportunity the workflow spans
    to the browser, and filter there. For the KMC review that is ~8,900 baby rows
    and ~36,000 weighings, about 30 MB, to show one worker's ~250 cases: ~20s warm
    and minutes cold, on a 1-vCPU web task that everything else then queues behind
    (measured 2026-09-11).

    Params: `alias` and an opportunity (both required), then any of `username`,
    `case_ids` (comma-separated, the pipeline's entity/baby key) and `limit`. The
    read is the processed cache, filled on a miss for THAT pipeline and THAT opportunity
    -- never the whole cohort.

    Two different questions, which one param used to answer badly.
    `opportunity_id` is the SCOPE the workflow record is read in -- the context
    middleware takes it off the query string into `request.labs_context`, and a
    definition can only be read in the scope that owns it. `rows_opportunity_id`
    is which of the spanned opportunities to read rows for. A multi-opp drill
    needs them to DIFFER: the KMC worker review is owned by opp 523 and opens a
    worker in opp 874. Sending both under one name meant `QueryDict.get` took the
    last, the definition was looked up in an opportunity that does not own it, and
    the endpoint answered "Workflow not found" from a correct-looking URL.
    `rows_opportunity_id` falls back to `opportunity_id`, so a single-opp caller
    (where the two genuinely coincide) is unchanged.

    A cold cache answers 202 while the worker fills it (cache_warm.py): it can take
    minutes, on a 1-vCPU web task everything else queues behind.
    """
    wf_access = None
    pipeline_access_box: list = []
    try:
        params = _parse_pipeline_rows_params(request)
        wf_access = WorkflowDataAccess(request=request)
        pipeline_id, config = _resolve_pipeline_rows_pipeline(
            request, definition_id, params, wf_access, pipeline_access_box
        )
        answer = read_pipeline_rows(request, definition_id, params, pipeline_access_box[0], pipeline_id, config)
        if answer.warming is not None:
            return warming_response(request, answer.warming, answer.waiting_message)
        if answer.error:
            return JsonResponse({"error": answer.error}, status=answer.status)
        rows = _filter_pipeline_rows(answer.data["cached"].get("rows", []), params)
        return JsonResponse(
            {"rows": rows, "metadata": _pipeline_rows_metadata(params, pipeline_id, rows, answer.data["from_cache"])}
        )
    except PipelineRowsError as exc:
        return JsonResponse({"error": exc.message}, status=exc.status)
    except Exception as exc:
        logger.exception("Failed to read pipeline rows for definition %s", definition_id)
        from connect_labs.utils.request_telemetry import emit_handled_exception_metric

        emit_handled_exception_metric(request, exc)
        return JsonResponse({"error": "An internal error occurred"}, status=500)
    finally:
        for access in pipeline_access_box:
            access.close()
        if wf_access:
            wf_access.close()


# One case's answer costs a whole-opportunity evaluation: the entity key is computed, so
# it is applied after Layer 1 and every visit of the opportunity is extracted first. The
# case panel also asks again each time it remounts. On 2026-11-05, 32 requests for ONE
# case, about 48s each, took RDS to 99% and paged labs-jj-alb-latency-high (#2876). So a
# viewer's answer is kept briefly, and overlapping reads wait for the one already running.
CASE_STATES_ANSWER_SECONDS = 10 * 60
CASE_STATES_FILL_SECONDS = 3 * 60
CASE_STATES_WAIT_SECONDS = 2 * 60
CASE_STATES_POLL_SECONDS = 1.0


def _case_states_once(key, compute):
    """`compute()`'s answer, run by at most one request per `key` at a time.

    Failures raise and are not kept, so the next reader tries again. A cache that is down
    (`IGNORE_EXCEPTIONS` makes it refuse quietly) must not leave anyone waiting on a fill
    that does not exist, so a refused claim with no fill to wait for computes directly.
    """
    fill_key = f"{key}:fill"
    deadline = time.monotonic() + CASE_STATES_WAIT_SECONDS
    nobody_filling = False
    while True:
        answer = cache.get(key)
        if answer is not None:
            return answer
        if cache.add(fill_key, 1, CASE_STATES_FILL_SECONDS):
            claimed_at = time.monotonic()
            try:
                # A fill may have finished between the read above and this claim.
                answer = cache.get(key)
                if answer is None:
                    answer = compute()
                    cache.set(key, answer, CASE_STATES_ANSWER_SECONDS)
                return answer
            finally:
                # Past its lease the claim may be another reader's, so leave it to expire.
                if time.monotonic() - claimed_at < CASE_STATES_FILL_SECONDS:
                    cache.delete(fill_key)
        if cache.get(fill_key) is None:
            # Once is a fill that just ended. Twice running, nothing can hold a claim.
            if nobody_filling:
                return compute()
            nobody_filling = True
            continue
        nobody_filling = False
        if time.monotonic() >= deadline:
            return {"case_state": None, "reason": "busy"}
        time.sleep(CASE_STATES_POLL_SECONDS)


@login_required
@require_GET
def case_states_api(request, definition_id):
    """ONE case's CASE STATES (``semantic/case_states.py``), read as the viewer from the
    workflow's own registry: what a case panel needs to offer "Coach about this baby".
    Params: ``rows_opportunity_id`` (an opportunity the workflow spans), ``case_id`` and,
    optionally, ``run_id``: a run of this workflow, whose report date (``period_end``)
    the states are read as of -- the same date "Coach about this baby" checks them
    against, so the page never offers a coaching the action then refuses. Without it,
    as of today. Answers ``{case_state, label, facts, case_states, username, as_of}``
    -- ``case_state`` the most urgent one the case is in, or null."""
    from connect_labs.semantic import case_states
    from connect_labs.workflow.snapshot_builders import case_context, case_rows

    def read_answer(definition, opportunity_id, case_id, token, as_of):
        r = case_context(definition, opportunity_id=opportunity_id, access_token=token, request=request)
        catalog = case_states.catalog(r["props_doc"])
        if not catalog:
            return {"case_state": None, "reason": "no_case_states", "as_of": as_of}
        rows = case_rows(r, opportunity_id=opportunity_id, entity_ids=[case_id], as_of=as_of)
        if not rows:
            return {"case_state": None, "reason": "no_such_case", "as_of": as_of}
        row = rows[0]
        held = case_states.true_case_states(row, catalog)
        if not held:
            return {"case_state": None, "case_states": [], "username": row.get("username"), "as_of": as_of}
        state = held[0]
        return {
            "case_state": state["name"],
            "label": state["label"],
            "facts": case_states.facts(state, row),
            "case_states": [s["name"] for s in held],
            "username": row.get("username"),
            "as_of": as_of,
        }

    opportunity_id = _coerce_int(request.GET.get("rows_opportunity_id"))
    case_id = (request.GET.get("case_id") or "").strip()
    if not opportunity_id or not case_id:
        return JsonResponse({"error": "rows_opportunity_id and case_id are required"}, status=400)
    wf_access = WorkflowDataAccess(request=request)
    try:
        definition = wf_access.get_definition(definition_id)
        if not definition:
            return JsonResponse({"error": "Workflow not found"}, status=404)
        spanned = [int(o) for o in (definition.opportunity_ids or [])] or [opportunity_id]
        if opportunity_id not in spanned:
            return JsonResponse({"error": "this workflow does not span that opportunity"}, status=403)
        as_of = None
        run_id = _coerce_int(request.GET.get("run_id"))
        if run_id:
            run = wf_access.get_run(run_id)
            if not run or int(run.definition_id or 0) != int(definition_id):
                return JsonResponse({"error": "no such run of this workflow"}, status=404)
            as_of = str(run.period_end or "")[:10] or None
        token = (request.session.get("labs_oauth", {}) or {}).get("access_token")
        # Per viewer, because the read resolves the workflow's pipelines as the person.
        # The id is hashed because it comes straight from the query string.
        parts = (request.user.username, definition_id, opportunity_id, case_id, as_of or dj_timezone.now().date())
        key = "case-states:" + hashlib.sha256(repr(parts).encode()).hexdigest()
        return JsonResponse(
            _case_states_once(key, lambda: read_answer(definition, opportunity_id, case_id, token, as_of))
        )
    except Exception:
        logger.exception("Failed to read the case states for definition %s", definition_id)
        return JsonResponse({"error": "An internal error occurred"}, status=500)
    finally:
        wf_access.close()


class PipelineRowsStreamView(BaseSSEStreamView):
    """`pipeline_rows_api`'s answer as events, for renders that open this route.

    `kmc_flw_review` and `r2_revisit_analysis` do, and so do their forked live copies. It
    does no work: it waits on the same read, says what the fill says, and sends the same
    rows. The last event is either `{"data": {"rows": [...], "metadata": {...}}}` or
    `{"error": "..."}`.
    """

    def stream_data(self, request):
        from connect_labs.labs.analysis.sse_streaming import send_sse_event

        definition_id = self.kwargs.get("definition_id")
        wf_access = None
        pipeline_access_box: list = []
        try:
            params = _parse_pipeline_rows_params(request)
            yield send_sse_event(f"Loading the {params['alias']} pipeline...")
            wf_access = WorkflowDataAccess(request=request)
            pipeline_id, config = _resolve_pipeline_rows_pipeline(
                request, definition_id, params, wf_access, pipeline_access_box
            )
            answer = yield from _relay_while_warming(
                lambda: read_pipeline_rows(request, definition_id, params, pipeline_access_box[0], pipeline_id, config)
            )
            if answer.error:
                yield send_sse_event("Error", error=answer.error, data={"status": answer.status})
                return
            rows = _filter_pipeline_rows(answer.data["cached"].get("rows", []), params)
            yield send_sse_event(
                "Complete",
                data={
                    "rows": rows,
                    "metadata": _pipeline_rows_metadata(params, pipeline_id, rows, answer.data["from_cache"]),
                },
            )
        except PipelineRowsError as exc:
            # The stream is already open, so the status code has nowhere to go --
            # it travels in the event instead, and the client maps it back.
            yield send_sse_event("Error", error=exc.message, data={"status": exc.status})
        except Exception as exc:
            logger.exception("Failed to stream pipeline rows for definition %s", definition_id)
            # The class name is diagnostic and leaks nothing about the data; a bare
            # "an internal error occurred" on a five-stage chain names no stage.
            yield send_sse_event("Error", error=f"{type(exc).__name__}: {exc}")
        finally:
            for access in pipeline_access_box:
                access.close()
            if wf_access:
                wf_access.close()


# How often an old stream route looks at the fill it is relaying. A poll, like any reader's.
RELAY_SECONDS = 3
# The same patience as a polling client (components/workflow/warming.ts).
RELAY_TIMEOUT_SECONDS = 30 * 60


def _relay_while_warming(read):
    """`read` until it stops being a fill to wait on, as events. Returns its final answer.

    Only the stream routes need this. Their connection stays open but costs a thread
    asleep, not a CPU: the work is on the worker.
    """
    from connect_labs.labs.analysis.sse_streaming import send_sse_event
    from connect_labs.workflow.pipeline_reads import PipelineAnswer

    deadline = time.monotonic() + RELAY_TIMEOUT_SECONDS
    last = None
    while True:
        answer = read()
        if answer.warming is None:
            return answer
        if time.monotonic() > deadline:
            return PipelineAnswer(error="The data is still loading. Try again in a few minutes.", status=504)
        message = warming_progress(answer.warming, answer.waiting_message)["message"]
        if message != last:
            last = message
            yield send_sse_event(message)
        time.sleep(RELAY_SECONDS)


@login_required
@require_POST
def pipeline_query_api(request, definition_id):
    """Filtered, searched, ordered and paged rows of ONE pipeline alias, answered in SQL.

    Backs `actions.queryPipelineRows(alias, {filters, search, order_by, limit, offset})`
    in render code -- the read path for a `load: "on_demand"` pipeline source, which the
    run page does not stream (WORKFLOW_REFERENCE.md, "On-demand pipeline sources").

    POST body: ``{alias, opportunity_id?, filters?, search?, order_by?, limit?, offset?}``
    (see ``pipeline_query.parse_query``); the workflow's scope rides the query string
    like every runner call. ``opportunity_id`` picks which of a multi-opp workflow's
    opportunities to read; a single-opportunity workflow may omit it.

    Gates, the same as the page stream's: a signed-in user; a workflow readable in the
    caller's scope that spans the opportunity; the alias one of its sources; the
    pipeline record readable; for a Google Drive pipeline, ``check_gdrive_access`` with
    that pipeline's own stamp and the caller's membership -- before any cache is read.

    Answers:
      200 ``{status: "ready", rows, total, limit, offset}``
      202 ``{status: "warming", retry_after_ms}`` -- the cache was cold; a background
          task is filling it the normal way (it can take minutes on a big source,
          past the 60 s load-balancer timeout). Ask again.
      4xx/5xx ``{status: "error", error}``
    """
    from connect_labs.labs.analysis.backends.sql.gdrive_fetcher import GDriveSourceError
    from connect_labs.labs.analysis.pipeline import AnalysisPipeline
    from connect_labs.workflow.pipeline_query import PipelineQueryError, cached_queryset, parse_query, run_query

    def error(message, status):
        return JsonResponse({"status": "error", "error": message}, status=status)

    wf_access = None
    pipeline_access_box: list = []
    try:
        try:
            body = json.loads(request.body or b"{}")
        except json.JSONDecodeError:
            return error("the body must be JSON", 400)
        query = parse_query(body)
        alias = body.get("alias")
        if not isinstance(alias, str) or not alias.strip():
            return error("alias is required", 400)

        scope_opp = _scoped_opportunity_id(request)
        scope_program = _scoped_program_id(request)
        rows_opp = _validated_opportunity_id(request, _coerce_int(body.get("opportunity_id"))) or scope_opp

        wf_access = WorkflowDataAccess(request=request)
        several_opps = False
        if not rows_opp:
            definition = wf_access.get_definition(definition_id)
            if not definition:
                return error("Workflow not found", 404)
            spanned = [int(o) for o in (definition.opportunity_ids or [])]
            if len(spanned) == 1:
                rows_opp = spanned[0]
            else:
                # Fine for a program-scoped Drive pipeline (read once for the program,
                # no opportunity involved); refused below for anything else.
                several_opps = bool(spanned)

        params = {
            "alias": alias.strip(),
            "opportunity_id": rows_opp,
            "scope_opportunity_id": scope_opp or rows_opp,
            "scope_program_id": scope_program,
        }
        try:
            pipeline_id, config = _resolve_pipeline_rows_pipeline(
                request, definition_id, params, wf_access, pipeline_access_box
            )
        except PipelineRowsError as exc:
            return error(exc.message, exc.status)

        program_scope = program_drive_scope(config)
        if program_scope is None and not rows_opp:
            if several_opps:
                return error("opportunity_id is required: this workflow spans several opportunities", 400)
            return error("opportunity_id is required", 400)

        try:
            AnalysisPipeline(request)._check_drive_access(config, rows_opp)
        except GDriveSourceError as exc:
            return error(str(exc), 403)

        # The cache key the rows live under: the opportunity, or the program's own
        # key for a program-scoped Drive source (see AnalysisPipeline.data_scope).
        cache_scope = AnalysisPipeline.data_scope(config, rows_opp)
        qs = cached_queryset(config, cache_scope)
        if qs is None:
            refused = unfillable_reason(config, cache_scope)
            if refused:
                return error(refused, 404)
            slot = pipeline_rows_slot(config, cache_scope)
            finished = None if slot.state() else slot.take_outcome()  # report once; the next call tries again
            if finished and finished.get("error"):
                return error(f"Filling the {params['alias']} pipeline failed: {finished['error']}", 502)
            if finished:
                # It ran and stored nothing: a source with no rows. Filling again would poll forever.
                return JsonResponse(
                    {
                        "status": "ready",
                        "alias": params["alias"],
                        "pipeline_id": pipeline_id,
                        "rows": [],
                        "total": 0,
                        "limit": query["limit"],
                        "offset": query["offset"],
                    }
                )
            scope = {"program_id": scope_program} if (scope_program and not scope_opp) else {}
            if not scope and not scope_opp and program_scope is not None:
                scope = {"program_id": program_scope}
            queue_fill(
                request,
                slot,
                definition_id=definition_id,
                scope=scope or {"opportunity_id": scope_opp or rows_opp},
                definition_scope=params.get("definition_scope"),
                opportunity_ids=[cache_scope],
                aliases=[params["alias"]],
            )
            return warming_response(
                request,
                slot.state(),
                f"Loading the {params['alias']} pipeline; this can take a few minutes the first time.",
            )

        # A program-scoped source's rows belong to the program: tagged opportunity_id null.
        row_opp = None if program_scope is not None else rows_opp
        result = run_query(config, row_opp, query, qs)
        return JsonResponse(
            {
                "status": "ready",
                "alias": params["alias"],
                "pipeline_id": pipeline_id,
                "opportunity_id": row_opp,
                **({"program_id": program_scope} if program_scope is not None else {}),
                "rows": result["rows"],
                "total": result["total"],
                "limit": query["limit"],
                "offset": query["offset"],
            }
        )
    except PipelineQueryError as exc:
        return error(exc.message, exc.status)
    except Exception:
        logger.exception("Failed to query pipeline rows for definition %s", definition_id)
        return error("An internal error occurred", 500)
    finally:
        for access in pipeline_access_box:
            access.close()
        if wf_access:
            wf_access.close()


@login_required
@require_GET
def run_history_api(request, definition_id):
    """Every COMPLETED run of a definition, with a projection of each saved snapshot.

    This is how a dashboard draws a time series without a second data model: each
    saved run is one point, computed AS OF its period end by the same builder that
    computed every other point, and the render asks for the few paths it charts
    (`?keys=programInd,meta`). Generic on purpose -- `flw_audit_report_history_api`
    and `flw_daily_indicator_history_api` above are the same idea written twice
    with a template's state key baked in; a third copy for KMC would have been the
    signal to write this.

    Scoping is `list_runs`'s: program-owned multi-opp definitions fan out across
    their member opportunities, so the history is complete wherever the page is
    opened from.
    """
    from connect_labs.workflow import history_cache
    from connect_labs.workflow.run_snapshot_store import snapshot_state
    from connect_labs.workflow.snapshot_runtime import project_state

    no = declared_reads.refusal(request, definition_id)
    if no is not None:
        return no
    keys = [k.strip() for k in (request.GET.get("keys") or "").split(",") if k.strip()]
    if not keys:
        return JsonResponse({"error": "keys is required: comma-separated paths under the snapshot state"}, status=400)
    # The answer depends on the scope it was read in (list_runs fans out differently
    # for a program), so that is part of the key.
    labs_context = getattr(request, "labs_context", {}) or {}
    # Every scope that keys the cache or reads runs is a VALIDATED one: the context
    # middleware already validated labs_context; a raw URL param or the hint is put
    # through the same check here, so an unvalidated id (a labs-only program the
    # user cannot reach) never selects a read.
    opp = labs_context.get("opportunity_id")
    program = labs_context.get("program_id")
    if not opp and not program:
        opp = _validated_opportunity_id(request, _coerce_int(request.GET.get("opportunity_id")))
        program = _validated_program_id(request, _coerce_int(request.GET.get("program_id")))
    if not opp and not program:
        # An organisation (or empty) session scope, set by another tab, reads no
        # program-owned runs at all, so the trend went blank. The program report
        # names its owner as owning_program_id; read the history there.
        program = _run_program_hint(request)
    # The read uses the scope the answer is keyed by, whichever source gave it.
    scope_kwargs = {"opportunity_id": opp} if opp else ({"program_id": program} if program else {})
    # The cached answer is shared by everyone reading that scope and is served
    # before any records-API check. "Validated" is not enough for that: the
    # middleware passes a REAL Connect program or opportunity the user's OAuth data
    # does not list straight through, for the API to check on read. So the cache is
    # used only for a scope in the user's own OAuth data; anything else is read live.
    use_cache = _opportunity_in_oauth_data(request, opp) if opp else _program_in_oauth_data(request, program)
    scope_key = f"opp{opp}" if opp else (f"prog{program}" if program else "none")
    try:
        cached = history_cache.get(definition_id, scope_key, keys) if use_cache else None
        if cached is not None:
            return JsonResponse({"runs": cached, "cached": True})
        wf_access = WorkflowDataAccess(request=request, **scope_kwargs)
        try:
            runs = wf_access.list_runs(definition_id=definition_id)
        finally:
            wf_access.close()
        out = []
        for run in runs:
            if not run.is_completed:
                continue
            # From the run's snapshot_summary when it carries every requested path
            # -- no snapshot fetch at all -- else from the full snapshot.
            state = snapshot_state(run, keys)
            out.append(
                {
                    "id": run.id,
                    "name": run.name,
                    "opportunity_id": run.opportunity_id,
                    "period_start": run.period_start,
                    "period_end": run.period_end,
                    "completed_at": run.completed_at,
                    "state": project_state(state, keys),
                }
            )
        out.sort(key=lambda r: (str(r["period_end"] or ""), str(r["completed_at"] or "")))
        if use_cache:
            history_cache.store(definition_id, scope_key, keys, out)
        return JsonResponse({"runs": out})
    except Exception as exc:
        return _read_failed(exc, "Workflow", "Failed to build run history for definition %s", definition_id)


#: Said when "Save" finds a worker-built report still updating: nothing is built in the request.
SAVE_WHILE_UPDATING = (
    "The report is still updating with the newest data. Its figures are being built now: "
    "try Save again in a few minutes."
)
#: Said when the last build had failed, and "Save" started a new one.
SAVE_AFTER_A_FAILURE = (
    "It was not saved: the last build of the figures failed. {reason}. They are being built again now: "
    "try Save again in a few minutes."
)


def _kept_answer_to_save(request, data_access, run):
    """For a report built on a worker (`config.preview_on_worker`), the answer the page shows, to save
    as it is: the payload of the kept, current preview. A JsonResponse (409) while it is not current
    yet, with the build it needs already queued by the same preview path the page polls. None for any
    other report, which saves by building in the request, as before.

    Before this, "Save" rebuilt the whole report inside the request: 8-10 min on MBW (opp 765), past
    the gateway's limit, so the save failed with an HTML error page (live, 9 Dec 2026), while the
    same figures were already built and kept for the page."""
    from connect_labs.workflow import preview_build

    definition = data_access.get_definition(run.definition_id)
    if definition is None or not preview_build.on_worker(definition):
        return None
    # Pressing Save after a failure asks for the figures again.
    response = _preview_on_worker(request, data_access, run, start_again=True)
    if response is None:
        return None
    try:
        body = json.loads(response.content)
    except (TypeError, ValueError):
        body = {}
    if response.status_code not in (200, 202):
        # A failed build, a failed fill, a CommCare reconnect: said as the page says it, never as "try again".
        return response
    if body.get("refresh_error"):
        return JsonResponse(
            {"error": f"The latest update of the report failed, so it was not saved: {body['refresh_error']}"},
            status=502,
        )
    current = (
        response.status_code == 200
        and isinstance(body.get("snapshot"), dict)
        and not body.get("stale")
        # A feed catch-up under way: the kept answer is about to be replaced by a newer one.
        and not body.get("refreshing")
        and not (body.get("cache") or {}).get("cold_cache")
        and not (body.get("cache") or {}).get("partial_cache")
    )
    if current:
        return {"payload": body["snapshot"], "definition": definition}
    failed_before = getattr(response, "failed_before", None)
    said = SAVE_AFTER_A_FAILURE.format(reason=failed_before.rstrip(". ")) if failed_before else SAVE_WHILE_UPDATING
    return JsonResponse(
        {"error": said, "code": "preview_updating", "status": body.get("status")},
        status=409,
    )


def _complete_from_kept(data_access, run, kept: dict) -> JsonResponse:
    """Complete `run` with the kept answer's payload, then the same follow-ups as a built save."""
    from connect_labs.workflow.templates import resolve_snapshot_contract

    definition = kept["definition"]
    completed_run = data_access.complete_run(run.id, kept["payload"], run=run)
    if completed_run is None:
        return JsonResponse({"error": "Failed to persist completion — run stays in_progress"}, status=500)
    # The key a built save would pass: a template recovered by name counts (resolve_snapshot_contract).
    try:
        template_key = resolve_snapshot_contract(definition).get("template_key")
    except Exception:  # noqa: BLE001 -- the run is saved; fall back to the stored type
        logger.warning("could not resolve the snapshot contract of workflow %s", run.definition_id, exc_info=True)
        template_key = None
    _after_save(data_access, run, template_key or getattr(definition, "template_type", None))
    return JsonResponse(
        {
            "success": True,
            "status": completed_run.status,
            "completed_at": completed_run.completed_at,
            "snapshot": completed_run.snapshot,
            "saved_from": "kept_preview",
        }
    )


def _after_save(data_access, run, template_key) -> None:
    """What every save queues, off the request: benchmarks republish, audit-review sync, hand-down."""
    from connect_labs.benchmarks.tasks import queue_auto_publish

    queue_auto_publish(data_access, workflow_id=run.definition_id, run_id=run.id)
    from connect_labs.audit_reviews.tasks import queue_sync_after_save

    # ...and brings any audit reviews that follow it up to date (audit_reviews/tasks.py).
    queue_sync_after_save(data_access, workflow_id=run.definition_id)
    # ...and hands each opportunity its own slice (workflow/hand_down.py).
    from connect_labs.workflow.hand_down import queue_hand_down

    queue_hand_down(data_access, workflow_id=run.definition_id, run_id=run.id, template_type=template_key)


@login_required
@require_POST
def complete_run_api(request, run_id):
    """Mark a workflow run as completed — atomic terminal transition.

    The snapshot contract is resolved from the workflow definition itself
    (instance-owned `snapshot_inputs` manifest) with the template registry as
    fallback for legacy instances and hook templates — see
    `resolve_snapshot_contract`. The snapshot is built, then status=completed,
    completed_at, and the snapshot are written in a single LabsRecord write.
    If snapshot assembly raises, the run stays in_progress.

    Returns:
      - 200 with `{success, status, completed_at, snapshot}` on success.
      - 404 if the run/definition is missing.
      - 409 if the run is already completed.
      - 400 if no completion contract can be resolved.
    """
    from connect_labs.workflow.snapshot_runtime import SnapshotBuildError, build_snapshot_for_run

    data_access = None
    try:
        data_access = WorkflowDataAccess(request=request)
        run = data_access.get_run(run_id)
        if not run:
            return JsonResponse({"error": "Run not found"}, status=404)
        if run.is_completed:
            return JsonResponse(
                {"error": "Run is already completed; start a new run to redo this work."},
                status=409,
            )

        kept = _kept_answer_to_save(request, data_access, run)
        if isinstance(kept, JsonResponse):
            return kept
        if kept is not None:
            return _complete_from_kept(data_access, run, kept)

        # ONE build step, shared with the MCP tool and the live preview. This view
        # and workflow_save_snapshot each carried their own copy of it, and the two
        # drifted in the builder context they passed. See snapshot_runtime.
        try:
            built = build_snapshot_for_run(
                data_access,
                run,
                request=request,
                program_id=getattr(data_access, "program_id", None),
            )
        except SnapshotBuildError as e:
            return _snapshot_build_error_response(e)
        snapshot_payload = built["payload"]
        contract = built["contract"]
        definition = built["definition"]
        definition_id = run.data.get("definition_id")

        if contract["recovered_template_key"] or contract["source"] == "template_inputs":
            # Self-heal: persist what we resolved so future completions read it
            # straight off the definition — a name-recovered templateType, and
            # (for declarative templates) the manifest itself, making the
            # instance the owner of its completion contract from now on.
            # Best-effort — completion proceeds even if the stamp write fails.
            try:
                new_def_data = dict(definition.data)
                if contract["recovered_template_key"]:
                    new_def_config = dict(new_def_data.get("config") or {})
                    new_def_config["templateType"] = contract["template_key"]
                    new_def_data["config"] = new_def_config
                if contract["source"] == "template_inputs":
                    new_def_data["snapshot_inputs"] = dict(contract["snapshot_inputs"] or {})
                data_access.update_definition(definition_id, new_def_data)
            except Exception:
                logger.exception(
                    "Failed to stamp resolved snapshot contract on definition %s",
                    definition_id,
                )

        completed_run = data_access.complete_run(run_id, snapshot_payload, run=run)
        if completed_run is None:
            return JsonResponse(
                {"error": "Failed to persist completion — run stays in_progress"},
                status=500,
            )

        # A cohort that follows this workflow republishes from the run just saved, and the rest
        # (benchmarks/auto_publish.py, audit_reviews/tasks.py, workflow/hand_down.py), off the request.
        _after_save(data_access, run, contract.get("template_key") or getattr(definition, "template_type", None))

        return JsonResponse(
            {
                "success": True,
                "status": completed_run.status,
                "completed_at": completed_run.completed_at,
                "snapshot": completed_run.snapshot,
            }
        )
    except json.JSONDecodeError:
        return JsonResponse({"error": "Invalid JSON"}, status=400)
    except Exception:
        logger.exception("Failed to complete run %s", run_id)
        return JsonResponse({"error": "An internal error occurred"}, status=500)
    finally:
        if data_access:
            data_access.close()


@login_required
@require_GET
def get_run_api(request, run_id):
    """API endpoint to get workflow run details."""
    try:
        data_access = WorkflowDataAccess(request=request)
        run = data_access.get_run(run_id, program_hint=_run_program_hint(request))

        no = declared_reads.run_refusal(request, run) if run else None
        if no is not None:
            return no
        if run:
            return JsonResponse(
                {
                    "run": {
                        "id": run.id,
                        "definition_id": run.data.get("definition_id"),
                        "opportunity_id": run.opportunity_id,
                        "status": run.status,
                        "state": run.data.get("state", {}),
                        "snapshot": run.data.get("snapshot"),
                        "completed_at": run.completed_at,
                    }
                }
            )
        else:
            return JsonResponse({"error": "Run not found"}, status=404)

    except Exception as exc:
        return _read_failed(exc, "Run", "Failed to get run")


@login_required
@require_GET
def get_snapshot_api(request, run_id):
    """Read-only inspection: return the saved snapshot for a completed run.

    Used by the framework's `useRunView` helper on the FE; render code does
    not call this directly (it reads `instance.snapshot` from props instead).
    """
    try:
        data_access = WorkflowDataAccess(request=request)
        run = data_access.get_run(run_id)
        if not run:
            return JsonResponse({"error": "Run not found"}, status=404)
        no = declared_reads.run_refusal(request, run)
        if no is not None:
            return no
        return JsonResponse(
            {
                "has_snapshot": bool(run.snapshot),
                "snapshot": run.snapshot,
                "completed_at": run.completed_at,
                "status": run.status,
            }
        )
    except Exception as exc:
        return _read_failed(exc, "Run", "Failed to get snapshot for run %s", run_id)


def _resolve_run_scope(labs_context, post_opp=None, get_opp=None, post_program=None, get_program=None):
    """Decide whether a start-run request creates a PROGRAM-scoped or an
    OPP-scoped run, from the request's own params first, then its labs context.

    Program-owned workflows live in the program view: the "Create Run" form
    submits the ``program_id`` as an explicit hidden field. That explicit signal
    is the user's stated intent for THIS request and must win over ambient
    session context — which a background tab that opened an opp-scoped run link
    (e.g. the program creator's per-opp "open run ↗" links) can silently poison
    with an ``opportunity_id``. Without honoring the posted program_id, such a
    poisoned session resolves to opp scope and "Create Run" 404s with
    "Workflow not found" for the program-owned definition.

    Precedence:
      1. explicit ``program_id`` (POST/GET) → program run
      2. program-scoped session context (``program_id``, no ``opportunity_id``)
      3. session ``opportunity_id`` (the run's owner)
      4. explicit ``opportunity_id`` (POST preferred over GET)

    Returns ``("program", program_id)``, ``("opportunity", opp_id)``, or
    ``(None, None)`` when neither can be resolved.
    """

    def _as_int(value):
        try:
            return int(value) if value not in (None, "") else None
        except (TypeError, ValueError):
            return None

    ctx_opp = labs_context.get("opportunity_id")
    ctx_program = labs_context.get("program_id")

    # 1. Explicit program_id from the submitted form / URL — the user's stated
    #    intent, authoritative over any ambient (session) context.
    explicit_program = _as_int(post_program if post_program not in (None, "") else get_program)
    if explicit_program is not None:
        return ("program", explicit_program)

    # 2. Program-scoped context (program view) → program run, no owning opp.
    if ctx_program and not ctx_opp:
        program_id = _as_int(ctx_program)
        return ("program", program_id) if program_id is not None else (None, None)

    # 3. Session opportunity (the run's owner).
    if ctx_opp:
        opp = _as_int(ctx_opp)
        return ("opportunity", opp) if opp is not None else (None, None)

    # 4. Explicit opp fallback (POST preferred over GET).
    explicit_opp = _as_int(post_opp if post_opp not in (None, "") else get_opp)
    if explicit_opp is not None:
        return ("opportunity", explicit_opp)

    return (None, None)


@login_required
@require_POST
def start_run_api(request, definition_id):
    """Create a new active run for a workflow definition.

    Replaces the implicit auto-create that used to happen on every URL visit.
    Now an explicit user action: client POSTs here, gets back the new run_id,
    redirects to ?run_id=<id>.

    Program-aware: the "Create Run" form submits an explicit ``program_id``
    (program-owned workflow) or ``opportunity_id`` (opp-owned) hidden field.
    That explicit scope wins over ambient session context (see
    ``_resolve_run_scope``), so a program run is created even when the session
    was poisoned with a stray ``opportunity_id`` by a background tab.

    Failure mode: returns 4xx if the workflow doesn't exist or neither a
    program nor an opportunity can be resolved from the request.
    """
    from datetime import datetime, timedelta
    from datetime import timezone as _tz

    labs_context = getattr(request, "labs_context", {})
    scope, scope_id = _resolve_run_scope(
        labs_context,
        post_opp=request.POST.get("opportunity_id"),
        get_opp=request.GET.get("opportunity_id"),
        post_program=request.POST.get("program_id"),
        get_program=request.GET.get("program_id"),
    )
    if scope is None:
        return JsonResponse({"error": "Select an opportunity before starting a run"}, status=400)

    try:
        # Scope the DAO to the RESOLVED owner so get_definition + the run write
        # both resolve. Program mode → program-scoped (the program-owned
        # definition + its program run); opp mode → opp-scoped (the definition's
        # owning opp, in program-view cards where the session has no opp) —
        # otherwise "Create Run" 404s with "Workflow not found".
        if scope == "program":
            data_access = WorkflowDataAccess(request=request, program_id=scope_id)
        else:
            data_access = WorkflowDataAccess(request=request, opportunity_id=scope_id)
        definition = data_access.get_definition(definition_id)
        if not definition:
            return JsonResponse({"error": "Workflow not found"}, status=404)
        if _is_page(definition):
            # A page has no runs (page_mode.py): it is opened, never started.
            return JsonResponse({"error": "This is a page: it has no runs to start."}, status=400)

        # Default period: current ISO week (Mon–Sun, UTC). Templates that need a
        # different period scheme should override via update_run_state immediately
        # after creation.
        today = datetime.now(_tz.utc).date()
        week_start = today - timedelta(days=today.weekday())
        week_end = week_start + timedelta(days=6)

        owner_kwargs = {"program_id": scope_id} if scope == "program" else {"opportunity_id": scope_id}
        run = data_access.create_run(
            definition_id=definition_id,
            period_start=week_start.isoformat(),
            period_end=week_end.isoformat(),
            initial_state={"worker_states": {}},
            **owner_kwargs,
        )

        # Mirror to S3 for the runs-list export (same convention as legacy auto-create).
        try:
            org_data = get_org_data(request)
            opp_map = {o["id"]: o.get("name", "") for o in org_data.get("opportunities", [])}
            s3_export.upsert_workflow_run(
                run,
                opportunity_name=opp_map.get(run.opportunity_id, ""),
                username=getattr(request.user, "username", "") or "",
            )
        except Exception:
            logger.exception("Failed to S3-mirror new run %s", run.id)

        # Carry the resolved scope into the run URL so the runner lands
        # correctly scoped without leaning on the session→URL heal — a
        # program-owned run opened with only ?run_id would otherwise resolve
        # against a poisoned/empty session and 404.
        scope_param = f"program_id={scope_id}" if scope == "program" else f"opportunity_id={scope_id}"
        redirect_url = f"/labs/workflow/{definition_id}/run/?run_id={run.id}&{scope_param}"

        # If the request came from an HTML form (e.g. the run-picker page's
        # "Start Run" button), redirect into the new run. Programmatic clients
        # that ask for JSON (Accept includes application/json) get the run_id
        # back and decide what to do client-side.
        accepts_json = "application/json" in request.headers.get("Accept", "")
        if not accepts_json and "text/html" in request.headers.get("Accept", ""):
            from django.shortcuts import redirect as _redirect

            return _redirect(redirect_url)

        return JsonResponse(
            {
                "success": True,
                "run_id": run.id,
                "status": run.status,
                "redirect": redirect_url,
            }
        )
    except Exception:
        logger.exception("Failed to start run for definition %s", definition_id)
        return JsonResponse({"error": "An internal error occurred"}, status=500)


@login_required
@require_POST
def create_workflow_from_template_view(request):
    """Create a workflow from a template.

    For multi_opp templates, accepts an `opportunity_ids` POST field (getlist)
    and validates each ID against the user's accessible opportunities.
    """
    from django.contrib import messages
    from django.core.exceptions import PermissionDenied
    from django.shortcuts import redirect

    from connect_labs.workflow.templates import get_template

    template_key = request.POST.get("template", "performance_review")

    if not can_create_from_template(request.user, template_key):
        raise PermissionDenied

    if template_key not in TEMPLATES:
        messages.error(request, f"Unknown template: {template_key}")
        return redirect("labs:workflow:list")

    # Parse opportunity_ids, if provided
    raw_opp_ids = request.POST.getlist("opportunity_ids")
    opportunity_ids: list[int] = []
    if raw_opp_ids:
        try:
            opportunity_ids = [int(x) for x in raw_opp_ids if str(x).strip()]
        except (TypeError, ValueError):
            messages.error(request, "Invalid opportunity_ids.")
            return redirect("labs:workflow:list")

        # Validate against user's accessible opportunities
        user_opp_ids = {
            int(o["id"]) for o in (get_org_data(request) or {}).get("opportunities", []) if o.get("id") is not None
        }
        invalid = [oid for oid in opportunity_ids if oid not in user_opp_ids]
        if invalid:
            messages.error(
                request,
                f"You do not have access to opportunities: {invalid}",
            )
            return redirect("labs:workflow:list")

    # Only multi_opp templates should receive opportunity_ids
    template = get_template(template_key)
    if not template.get("multi_opp"):
        opportunity_ids = []  # silently ignored for single-opp templates

    try:
        data_access = WorkflowDataAccess(request=request)
        definition, render_code, pipeline = create_from_template(
            data_access,
            template_key,
            request=request,
            opportunity_ids=opportunity_ids,
        )

        created = f"Created workflow: {definition.name} (ID: {definition.id})"
        if pipeline:
            created += f" with pipeline: {pipeline.name}"
        # Companions (a drill's second page, created alongside) — say so, or the
        # extra card on the list reads as a mystery.
        companions = companion_links(definition)
        if companions:
            created += ", and its companion " + ", ".join(
                f"workflow {link['workflow_id']}" + (f" (run {link['run_id']})" if link.get("run_id") else "")
                for link in companions.values()
            )
        messages.success(request, created)
        return redirect("labs:workflow:list")

    except Exception as e:
        logger.error(
            f"Failed to create workflow from template {template_key}: {e}",
            exc_info=True,
        )
        messages.error(request, f"Failed to create workflow: {e}")
        return redirect("labs:workflow:list")


# Keep old function name for backwards compatibility
@login_required
@require_POST
def create_example_workflow(request):
    """Create the example 'Weekly Performance Review' workflow. Deprecated: use create_workflow_from_template_view."""
    # Inject the template parameter and forward to the new function
    request.POST = request.POST.copy()
    request.POST["template"] = "performance_review"
    return create_workflow_from_template_view(request)


def _page_write_refused(request, definition):
    """A 403 if `definition` is a page the viewer may not edit, else None.

    The page rule (page_mode.page_edit_refusal: its owning scope's write rule) is
    checked here as well as on the Edit link, so hiding the link is never the only
    thing in the way -- labs-only scopes' records sit in labs' own database, with no
    Connect check behind the write. Workflows are not checked here: their writes
    are the LabsRecord ACL's, as before.
    """
    if definition is None or not _is_page(definition):
        return None
    from connect_labs.workflow.page_mode import page_edit_refusal

    reason = page_edit_refusal(request, definition)
    return JsonResponse({"error": reason}, status=403) if reason else None


@login_required
@require_POST
def save_render_code_api(request, definition_id):
    """API endpoint to save render code for a workflow definition, as a new version.

    Body: ``component_code``; optional ``expected_version`` (the version the editor loaded --
    a save based on an older one is refused with 409 instead of overwriting someone's
    work), ``note`` (why, kept in the history) and ``definition``. The code passes the same
    write-time check as every other save (``render_code_problem``: not empty, not oversized,
    it parses, it defines ``WorkflowUI``).
    """
    from connect_labs.workflow.render_code_lint import render_code_problem
    from connect_labs.workflow.render_code_versions import RenderCodeVersionConflict

    try:
        data = json.loads(request.body)
        if not isinstance(data, dict):
            return JsonResponse({"error": "The body must be a JSON object"}, status=400)
        component_code = data.get("component_code")
        definition_data = data.get("definition")
        expected_version = data.get("expected_version")
        note = data.get("note") or ""

        if not component_code:
            return JsonResponse({"error": "component_code is required"}, status=400)
        if not isinstance(component_code, str):
            return JsonResponse({"error": "component_code must be text"}, status=400)
        problem = render_code_problem(component_code)
        if problem:
            return JsonResponse({"error": problem}, status=400)
        if expected_version is not None and (
            isinstance(expected_version, bool) or not isinstance(expected_version, int)
        ):
            return JsonResponse({"error": "expected_version must be an integer"}, status=400)
        if not isinstance(note, str):
            return JsonResponse({"error": "note must be text"}, status=400)

        data_access = WorkflowDataAccess(request=request)

        # A workflow that follows its template renders the template: a save here would
        # be accepted and never shown, so it is refused with the way out.
        from connect_labs.workflow.render_source import RenderFollowsTemplate, refuse_edit_if_following

        definition = data_access.get_definition(definition_id)
        if definition is None:
            # Not one this user can read: never write render code (and history) for it.
            return JsonResponse({"error": "Workflow not found"}, status=404)
        refused = _page_write_refused(request, definition)
        if refused is not None:
            return refused
        try:
            refuse_edit_if_following(definition)
        except RenderFollowsTemplate as exc:
            return JsonResponse({"error": str(exc)}, status=409)

        try:
            render_code_record = data_access.save_render_code(
                definition_id=definition_id,
                component_code=component_code,
                expected_version=expected_version,
                author=getattr(request.user, "username", "") or "",
                note=note,
                source="web",
            )
        except RenderCodeVersionConflict as exc:
            return JsonResponse(
                {
                    "error": f"This render code was changed (now version {exc.current}) since you opened it. "
                    "Reload to see the change, then apply yours again.",
                    "code": "VERSION_CONFLICT",
                    "server_version": exc.current,
                    "expected": exc.expected,
                },
                status=409,
            )

        # Optionally update definition if provided
        if definition_data:
            data_access.update_definition(definition_id, definition_data)

        payload = {
            "success": True,
            "definition_id": definition_id,
            "render_code_id": render_code_record.id,
        }
        if isinstance(getattr(render_code_record, "version", None), int):
            payload["version"] = render_code_record.version
        # Non-blocking: name any CSS class the deployed bundles don't define, so
        # the author hears about it now instead of shipping an invisible panel
        # (labs#1294). The record is ALREADY written at this point, and this
        # whole block sits inside a try whose handler returns a 500 — so an
        # unguarded advisory check would report a failed save on a save that
        # succeeded, and the author would retry a write that already landed.
        try:
            from connect_labs.workflow.render_code_lint import render_code_warning

            warning = render_code_warning(component_code)
            if warning:
                payload["render_code_warning"] = warning
        except Exception:
            logger.exception("render_code class check failed for definition %s", definition_id)
        return JsonResponse(payload)

    except json.JSONDecodeError:
        return JsonResponse({"error": "Invalid JSON"}, status=400)
    except Exception:
        logger.exception("Failed to save render code for definition %s", definition_id)
        return JsonResponse({"error": "An internal error occurred"}, status=500)


@login_required
@require_GET
def render_code_versions_api(request, definition_id):
    """GET: this workflow's render code versions, newest first (no code). ``?number=N``: one, with code.

    Whoever can read the workflow can read its history: the LabsRecord ACL decides, as for the code.
    """
    from connect_labs.workflow.render_code_versions import describe

    data_access = None
    try:
        data_access = WorkflowDataAccess(request=request)
        definition = data_access.get_definition(definition_id)
        if definition is None:
            return JsonResponse({"error": "Workflow not found"}, status=404)
        number = request.GET.get("number")
        if number is not None:
            if not (number.isascii() and number.isdigit()):
                return JsonResponse({"error": "number must be a version number"}, status=400)
            record = data_access.get_render_code_version(definition_id, int(number))
            if record is None:
                return JsonResponse({"error": f"No version {number}"}, status=404)
            return JsonResponse({"definition_id": definition_id, "version": describe(record, with_code=True)})
        head = data_access.get_render_code(definition_id)
        return JsonResponse(
            {
                "definition_id": definition_id,
                "current_version": head.version if head else None,
                "versions": [describe(r) for r in data_access.list_render_code_versions(definition_id)],
            }
        )
    except Exception as exc:
        return _read_failed(exc, "Workflow", "Failed to list render code versions for definition %s", definition_id)
    finally:
        if data_access:
            data_access.close()


@login_required
@require_POST
def rollback_render_code_api(request, definition_id):
    """POST ``{to_version, expected_version?, note?}``: make an earlier version live again, as a NEW
    version that copies it. Refused like a save: a page the viewer may not edit, a workflow that
    follows its template, a stale ``expected_version`` (409), code the save gate refuses."""
    from connect_labs.workflow.render_code_lint import render_code_problem
    from connect_labs.workflow.render_code_versions import RenderCodeVersionConflict, RenderCodeVersionNotFound
    from connect_labs.workflow.render_source import RenderFollowsTemplate, refuse_edit_if_following

    data_access = None
    try:
        try:
            data = json.loads(request.body or b"{}")
        except json.JSONDecodeError:
            return JsonResponse({"error": "Invalid JSON"}, status=400)
        if not isinstance(data, dict):
            return JsonResponse({"error": "The body must be a JSON object"}, status=400)
        to_version, expected_version = data.get("to_version"), data.get("expected_version")
        if isinstance(to_version, bool) or not isinstance(to_version, int):
            return JsonResponse({"error": "to_version is the version number to restore"}, status=400)
        if expected_version is not None and (
            isinstance(expected_version, bool) or not isinstance(expected_version, int)
        ):
            return JsonResponse({"error": "expected_version must be an integer"}, status=400)
        data_access = WorkflowDataAccess(request=request)
        definition = data_access.get_definition(definition_id)
        if definition is None:
            return JsonResponse({"error": "Workflow not found"}, status=404)
        refused = _page_write_refused(request, definition)
        if refused is not None:
            return refused
        try:
            refuse_edit_if_following(definition)
        except RenderFollowsTemplate as exc:
            return JsonResponse({"error": str(exc)}, status=409)
        source = data_access.get_render_code_version(definition_id, to_version)
        if source is None:
            return JsonResponse({"error": f"No version {to_version}"}, status=404)
        problem = render_code_problem(source.component_code)
        if problem:
            return JsonResponse({"error": f"Version {to_version} cannot be restored: {problem}"}, status=400)
        try:
            record = data_access.rollback_render_code(
                definition_id,
                to_version,
                expected_version=expected_version,
                author=getattr(request.user, "username", "") or "",
                note=str(data.get("note") or ""),
            )
        except RenderCodeVersionConflict as exc:
            return JsonResponse(
                {"error": str(exc), "code": "VERSION_CONFLICT", "server_version": exc.current}, status=409
            )
        except RenderCodeVersionNotFound:
            return JsonResponse({"error": f"No version {to_version}"}, status=404)
        return JsonResponse(
            {
                "success": True,
                "definition_id": definition_id,
                "restored_version": to_version,
                "version": record.version,
            }
        )
    except Exception:
        logger.exception("Failed to roll back render code for definition %s", definition_id)
        return JsonResponse({"error": "An internal error occurred"}, status=500)
    finally:
        if data_access:
            data_access.close()


@login_required
@require_POST
def sync_template_render_code_api(request, definition_id):
    """Sync render code from the source template for a workflow definition.

    Accepts JSON body with optional 'template_key'. If not provided, tries to
    detect the template from the definition name.
    """
    data_access = None
    try:
        data = json.loads(request.body) if request.body else {}
        template_key = data.get("template_key")

        data_access = WorkflowDataAccess(request=request)
        definition = data_access.get_definition(definition_id)
        if not definition:
            return JsonResponse({"error": "Workflow not found"}, status=404)

        # Following its template already IS synced -- there is no copy to update.
        from connect_labs.workflow.render_source import followed_template, followed_template_workflow

        if followed_template_workflow(definition) is not None:
            return JsonResponse(
                {
                    "success": True,
                    "follows_template_workflow": followed_template_workflow(definition),
                    "changed": False,
                }
            )
        following = followed_template(definition)
        if following:
            return JsonResponse({"success": True, "follows_template": following, "changed": False})

        # Auto-detect template from definition name if not provided
        if not template_key:
            from connect_labs.workflow.templates import detect_template_key_from_name

            template_key = detect_template_key_from_name(definition.name)

        if not template_key:
            return JsonResponse(
                {
                    "error": "Could not detect template. Pass 'template_key' in request body.",
                    "available": list(TEMPLATES.keys()),
                },
                status=400,
            )

        from connect_labs.workflow.templates import get_template

        template = get_template(template_key)
        if not template:
            return JsonResponse({"error": f"Template '{template_key}' not found"}, status=404)

        render_code_record = data_access.save_render_code(
            definition_id=definition_id,
            component_code=template["render_code"],
            author=getattr(request.user, "username", "") or "",
            note=f"synced from the deployed template {template_key!r}",
            source="template_sync",
        )

        return JsonResponse(
            {
                "success": True,
                "definition_id": definition_id,
                "render_code_id": render_code_record.id,
                "template_key": template_key,
            }
        )
    except json.JSONDecodeError:
        return JsonResponse({"error": "Invalid JSON"}, status=400)
    except Exception:
        logger.exception("Failed to sync template render code for definition %s", definition_id)
        return JsonResponse({"error": "An internal error occurred"}, status=500)
    finally:
        if data_access:
            data_access.close()


# =============================================================================
# OCS Integration APIs
# =============================================================================


@login_required
def ocs_status_api(request):
    """Check if OCS OAuth is configured and valid for the current user."""
    from connect_labs.labs.integrations.ocs.api_client import OCSDataAccess

    try:
        ocs = OCSDataAccess(request=request)
        connected = ocs.check_token_valid()
        ocs.close()

        return JsonResponse(
            {
                "connected": connected,
                "login_url": "/labs/ocs/initiate/",
            }
        )
    except Exception as e:
        logger.error(f"Error checking OCS status: {e}")
        return JsonResponse(
            {
                "connected": False,
                "login_url": "/labs/ocs/initiate/",
                "error": str(e),
            }
        )


@login_required
def ocs_bots_api(request):
    """List available OCS bots for the current user."""
    from connect_labs.labs.integrations.ocs.api_client import OCSAPIError, OCSDataAccess

    try:
        ocs = OCSDataAccess(request=request)

        if not ocs.check_token_valid():
            ocs.close()
            return JsonResponse({"success": False, "needs_oauth": True}, status=401)

        experiments = ocs.list_experiments()
        ocs.close()

        # Format bots for frontend
        bots = [
            {
                "id": exp.get("public_id") or exp.get("id"),
                "name": exp.get("name", "Unnamed Bot"),
                "version": exp.get("version_number", 1),
            }
            for exp in experiments
        ]

        return JsonResponse({"success": True, "bots": bots})

    except OCSAPIError:
        logger.exception("OCS API error listing bots")
        return JsonResponse({"success": False, "error": "An internal error occurred"}, status=500)
    except Exception:
        logger.exception("Error listing OCS bots")
        return JsonResponse({"success": False, "error": "An internal error occurred"}, status=500)


# =============================================================================
# Pipeline Data APIs
# =============================================================================


@login_required
@require_GET
def get_pipeline_data_api(request, definition_id):
    """A workflow's eager pipelines: what the run page reads, polling while they fill.

    Answers 200 with `{alias: {rows, metadata}}`, or 202 while the worker fills a cold
    cache (cache_warm.py). On-demand sources are withheld: render code queries them.
    """
    try:
        answer = read_pipeline_data(request, definition_id)
    except PipelineNotReadable as exc:
        return JsonResponse({"error": str(exc)}, status=404)
    except Exception:
        logger.exception("Failed to fetch pipeline data for workflow %s", definition_id)
        return JsonResponse({"error": "An internal error occurred"}, status=500)
    if answer.warming is not None:
        return warming_response(request, answer.warming, answer.waiting_message)
    if answer.error:
        return JsonResponse({"error": answer.error, **answer.details}, status=answer.status)
    return JsonResponse(answer.data)


def _deployment_facts_for_render(deployment: dict | None) -> dict:
    """See ``semantic.workflow_binding.deployment_facts_for_render`` (shared with CommCare pages)."""
    from connect_labs.semantic.workflow_binding import deployment_facts_for_render

    return deployment_facts_for_render(deployment)


def _cached_opportunities(opportunity_ids, slot=None) -> tuple[list[int], list[int]]:
    """(opportunities with live cached rows in `slot`, opportunities without), in request order.

    `slot` defaults to the Connect visits slot. It must be a slot: an opportunity
    also caches its other sources' rows (CommCare HQ forms, each pipeline in its
    own slot), and counting any slot read an opportunity whose visits were cold as
    cached.
    """
    from connect_labs.labs.analysis.backends.sql.models import RawVisitCache
    from connect_labs.labs.analysis.config import USER_VISITS_RAW_SLOT

    requested = [int(o) for o in opportunity_ids]
    present = set(
        RawVisitCache.objects.filter(
            opportunity_id__in=requested,
            pipeline_id=USER_VISITS_RAW_SLOT if slot is None else slot,
            visit_count__gt=0,
            expires_at__gt=dj_timezone.now(),
        ).values_list("opportunity_id", flat=True)
    )
    return [o for o in requested if o in present], [o for o in requested if o not in present]


def _warm_cache_on_read(definition) -> bool:
    """The template's `warm_cache_on_read`, resolved the way the run page resolves
    config -- so an instance created before the flag existed still gets it."""
    data = with_inherited_config_flags(
        getattr(definition, "data", None) or {}, getattr(definition, "template_type", None)
    )
    return bool((data.get("config") or {}).get("warm_cache_on_read"))


def _warm_owner(definition, opportunity_ids) -> int | None:
    """Which opportunity a fill runs under: the workflow's own, else its first."""
    return getattr(definition, "opportunity_id", None) or (opportunity_ids[0] if opportunity_ids else None)


COLD_CACHE_MESSAGE = "Loading visit data. The first load can take several minutes on a large opportunity."


def _warm_scope(data_access, owner) -> dict:
    """The scope a fill reads under: the reader's program, else the opportunity."""
    scope_opportunity = getattr(data_access, "opportunity_id", None)
    scope_program = getattr(data_access, "program_id", None)
    if scope_program and not scope_opportunity:
        return {"program_id": scope_program}
    return {"opportunity_id": int(scope_opportunity or owner)}


def _warm_in_background(request, data_access, definition, opportunity_ids, only=None, then_build=None) -> JsonResponse:
    """Have this workflow's visit cache filled off the request -- or, with `only`, that
    ONE opportunity's -- and answer the 202 the reader polls on (cache_warm.py). The
    first reader to find it cold queues the fill; the rest watch the same one.

    A fill that would read CommCare HQ with a login HQ refuses is not queued: it would
    run for minutes and fail, and the reader is told to reconnect instead (409)."""
    from connect_labs.workflow.tasks import warm_visit_cache

    slot = visit_warm_slot(definition.id, only)
    owner = _warm_owner(definition, opportunity_ids)
    connect_token = (request.session.get("labs_oauth", {}) or {}).get("access_token")
    if not slot.state():
        refused = probe_cchq_access(request, definition, owner, connect_token)
        if refused is not None:
            if refused.details.get("cchq_auth_required"):
                return _cchq_reconnect_response(refused.details.get("domain"))
            return JsonResponse({"error": refused.error}, status=refused.status)
    slot.queue_once(
        lambda claim: warm_visit_cache.delay(
            connect_token,
            definition_id=int(definition.id),
            owner_opportunity_id=int(owner),
            scope=_warm_scope(data_access, owner),
            only=int(only) if only is not None else None,
            user_id=getattr(request.user, "pk", None),
            claim=claim,
            # A whole-workflow fill only: the build reads every opportunity it fills.
            **({"then_build": then_build} if then_build and only is None else {}),
        )
    )
    return warming_response(request, slot.state(), COLD_CACHE_MESSAGE)


@login_required
@require_GET
def semantic_explain_api(request, definition_id):
    """The exact logic behind each indicator of the registry this workflow is bound
    to -- plain English AND the resolved SQL chain -- for the page to show, copy and
    download. Same reader as the `semantic_registry_explain` MCP tool
    (connect_labs/semantic/explain.py), so the page and an agent read one thing.

    Route: api/<definition_id>/indicator-definitions/ -- deliberately not under
    /semantic/, which the render is forbidden to reference (it must never fetch
    numbers from the semantic endpoint; definitions carry none).

    Query params:
      indicators  comma-separated ids or measure names (N15,C14); omitted = every
                  top-level indicator in the bound registry
      scope       the compiled statement's grouping: programme (default), llo,
                  opportunity, flw
      format      json (default) | md | sql
      download    1 to send md/sql/json as an attachment
    """
    return explain_definitions_response(request, definition_id, program_hint=_run_program_hint(request))


def explain_definitions_response(request, definition_id, *, program_hint: int | None):
    """``semantic_explain_api``'s answer for ``definition_id``, looked up in ``program_hint``
    when the session's scope cannot see it. The caller validates the hint (``_run_program_hint``,
    or a scope its own server-side config names, as audit reviews do for the report it follows)."""
    from connect_labs.labs.integrations.connect.api_client import LabsAPIError
    from connect_labs.semantic.explain import UnknownIndicator, explainer, to_markdown, to_sql
    from connect_labs.semantic.legacy import DEFAULT_REGISTRY_NAME
    from connect_labs.semantic.runtime import RegistryNotFound, SemanticRuntimeError
    from connect_labs.semantic.workflow_binding import resolve_registry_for
    from connect_labs.workflow.data_access import SemanticRegistryDataAccess

    no = declared_reads.refusal(request, definition_id)
    if no is not None:
        return no
    fmt = (request.GET.get("format") or "json").strip().lower()
    scope = (request.GET.get("scope") or "programme").strip() or "programme"
    wanted = [i.strip() for i in (request.GET.get("indicators") or "").split(",") if i.strip()]
    download = (request.GET.get("download") or "").strip().lower() in ("1", "true", "yes")
    try:
        data_access = WorkflowDataAccess(request=request)
        definition = data_access.get_definition(definition_id)
        scope_kwargs = {}
        if definition is None and program_hint is not None and data_access.program_id != program_hint:
            # The session's labs scope is shared by every tab, so a program report
            # left open while another tab visits an opportunity page gets that
            # opportunity stamped on its next call -- and a program-owned
            # definition is invisible at opportunity scope. Measured: workflow 6371
            # (program 10082) 404'd on a column click after an audit tab moved the
            # session to opportunity 1978. The page sends its owner as
            # owning_program_id, so retry there; the registry is read at the same
            # scope. Untrusted like every _run_program_hint: the caller's own token,
            # the server's own per-user check.
            data_access.close()
            scope_kwargs = {"program_id": program_hint}
            data_access = WorkflowDataAccess(request=request, **scope_kwargs)
            definition = data_access.get_definition(definition_id)
        if definition is None:
            return JsonResponse({"error": "Workflow not found"}, status=404)
        try:
            props_doc, full_registry, llo_map, reg_settings, _deployment, registry_source = resolve_registry_for(
                definition,
                registry_access_factory=lambda: SemanticRegistryDataAccess(request=request, **scope_kwargs),
            )
        except RegistryNotFound as exc:
            # Shown verbatim in the indicator popover: name the registry, in words
            # (#2216 -- this used to reach the page as "An internal error occurred").
            return JsonResponse({"error": str(exc), "registry_id": exc.registry_id}, status=404)
        except SemanticRuntimeError as exc:
            return JsonResponse({"error": str(exc)}, status=400)
        except LabsAPIError as exc:
            registry_id = (getattr(definition, "registry_source", None) or {}).get("registry_id")
            logger.warning("Indicator definitions unreadable for workflow %s: %s", definition_id, exc)
            return JsonResponse(
                {
                    "error": (
                        f"The indicator definitions (registry {registry_id}) could not be read from "
                        f"Connect just now (HTTP {exc.status_code or 'error'}). Try again in a moment."
                    ),
                    "registry_id": registry_id,
                },
                status=502,
            )
        if not wanted:
            wanted = [
                (m.get("meta") or {}).get("indicator")
                for m in full_registry.get("measures") or []
                if (m.get("meta") or {}).get("indicator")
            ]
        # One explainer for the whole request: the compiled statement is registry-wide,
        # and compiling it per indicator pinned the web tier (connect-labs#3726).
        explain_one = explainer(
            props_doc,
            full_registry,
            scope=scope,
            llo_map=llo_map or None,
            settings=reg_settings or None,
        )
        out = []
        for ind in wanted:
            try:
                out.append(explain_one(ind))
            except UnknownIndicator:
                return JsonResponse({"error": f"No indicator or measure named {ind!r}"}, status=404)
            except Exception as exc:
                return JsonResponse({"error": f"{ind}: {type(exc).__name__}: {exc}"}, status=400)
        label = (
            f"registry {registry_source.get('registry_id')}"
            if registry_source.get("registry_id")
            else f"registry {registry_source.get('name') or DEFAULT_REGISTRY_NAME}"
        )
        stem = f"indicators-{definition_id}"
        if fmt == "md":
            resp = HttpResponse(to_markdown(out, registry_label=label), content_type="text/markdown; charset=utf-8")
            if download:
                resp["Content-Disposition"] = f'attachment; filename="{stem}.md"'
            return resp
        if fmt == "sql":
            resp = HttpResponse(to_sql(out, registry_label=label), content_type="text/plain; charset=utf-8")
            if download:
                resp["Content-Disposition"] = f'attachment; filename="{stem}.sql"'
            return resp
        resp = JsonResponse(
            {"definition_id": definition_id, "registry": registry_source, "scope": scope, "indicators": out}
        )
        if download:
            resp["Content-Disposition"] = f'attachment; filename="{stem}.json"'
        return resp
    except Exception:
        logger.exception("Semantic explain failed for definition %s", definition_id)
        return JsonResponse({"error": "An internal error occurred"}, status=500)


@login_required
@require_GET
def semantic_indicators_api(request, definition_id):
    """Evaluate the semantic registry for a workflow and return indicator rows.

    The registry, compiler and gates were proven long before anything could reach
    them: nothing in the application imported ``connect_labs.semantic``, so the
    workflow named "SQL semantic layer" served numbers frozen into a saved run
    rather than numbers that code produced. ``semantic.runtime.evaluate`` made it
    executable; this is the door.

    Query params:
      series  one indicator family, by the name the registry declares (KMC declares
              one, "KMC"; visit_quality "Q"). Omitted returns the registry as written.
      scopes  comma-separated. Several scopes come back from ONE pass via
              GROUPING SETS, which is the only version where pushing this into SQL
              is an improvement: per-scope calls re-run the whole Layer 1
              extraction each time (28.2s + 31.2s + 27.3s for three, measured).
      as_of   SQL date literal; defaults to CURRENT_DATE.
      catalog_only
              return the measure catalog and NO rows, short-circuiting before any
              pipeline or database work. A frozen run holds its own values but
              still needs titles, units, directions and bands to render them, and
              the render no longer keeps a copy of those.
    """
    from connect_labs.semantic.legacy import DEFAULT_REGISTRY_NAME
    from connect_labs.semantic.runtime import SemanticRuntimeError, evaluate, filter_to_series, measure_catalog
    from connect_labs.semantic.workflow_binding import resolve_registry_for
    from connect_labs.workflow.data_access import SemanticRegistryDataAccess

    no = declared_reads.refusal(request, definition_id)
    if no is not None:
        return no
    series = (request.GET.get("series") or "").strip() or None
    scopes = [s for s in (request.GET.get("scopes") or "").split(",") if s.strip()]
    # `as_of` is spliced into SQL as a date literal, so only a date may pass: an
    # ISO date (a report's `meta.as_of`), or nothing for today.
    as_of_param = (request.GET.get("as_of") or "").strip()
    if as_of_param and as_of_param != "CURRENT_DATE":
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", as_of_param):
            return JsonResponse({"error": "as_of must be an ISO date (YYYY-MM-DD)"}, status=400)
        as_of = f"DATE '{as_of_param}'"
    else:
        as_of = "CURRENT_DATE"
    # `flw=<opportunity_id>::<username>` restricts the evaluation to ONE worker's
    # visits before Layer 2 runs -- the worker review's case table is the `case`
    # scope for one worker, at the cost of that worker's visits rather than the
    # cohort's. The key is the payload's own worker key.
    visit_filter = None
    flw_param = (request.GET.get("flw") or "").strip()
    if flw_param:
        opp_part, sep, user_part = flw_param.partition("::")
        if not sep or not opp_part.isdigit():
            return JsonResponse({"error": "flw must be <opportunity_id>::<username>"}, status=400)
        visit_filter = {"opportunity_id": int(opp_part), "username": user_part}
    catalog_only = (request.GET.get("catalog_only") or "").strip().lower() in ("1", "true", "yes")
    registry_id_param = (request.GET.get("registry_id") or "").strip()

    # The display contract WITHOUT the numbers. A frozen run already holds its own
    # values in its snapshot, but it still needs titles, units, directions and bands
    # to render them -- and the render can no longer keep a hand-written copy of
    # those, which is the duplication the semantic layer exists to end. Running the
    # full GROUPING SETS query just to read 22 labels would make every frozen
    # dashboard pay for numbers it is not going to use, so this short-circuits
    # before any pipeline, definition or database work.
    data_access = None
    try:
        # catalog_only must keep working for a caller that cannot do database work --
        # a frozen dashboard holds its own numbers and asks only for the labels, and
        # that path deliberately predates any definition read. So the binding is read
        # BEST-EFFORT here and hard everywhere else. The three cases are distinct:
        #
        #   definition unreadable      -> the built-in registry, flagged in the
        #                                 response, which is exactly what this
        #                                 endpoint did before registries were records
        #   readable, nothing bound    -> the built-in registry, which is correct
        #   readable, registry bound   -> resolve it or 400; never quietly serve one
        #                                 registry's labels for another's numbers
        definition = None
        registry_fallback = False
        try:
            # Constructing the accessor is itself the thing that needs a token, so it
            # has to sit INSIDE the guard -- it raises before get_definition is ever
            # reached, which is how the first version of this still broke the very
            # callers it was written to protect.
            data_access = WorkflowDataAccess(request=request)
            definition = data_access.get_definition(definition_id)
        except Exception as exc:
            if not catalog_only:
                raise
            logger.warning(
                "Semantic: catalog_only could not read workflow %s (%s); using the built-in registry",
                definition_id,
                type(exc).__name__,
            )
            registry_fallback = True

        if definition is None and not registry_fallback:
            return JsonResponse({"error": "Workflow not found"}, status=404)

        # Which registry this workflow computes from — resolved by the SAME helper the
        # template's build_snapshot hook uses, so a saved run and this endpoint cannot
        # end up on different registries. `?registry_id=` overrides the binding so a
        # candidate registry can be read against real data BEFORE it is bound: the dry
        # run that makes editing indicators live a safe thing to do.
        override = None
        if registry_id_param:
            try:
                override = int(registry_id_param)
            except ValueError:
                return JsonResponse({"error": "registry_id must be an integer"}, status=400)
        try:
            props_doc, full_registry, llo_map, reg_settings, deployment, registry_source = resolve_registry_for(
                definition,
                registry_access_factory=lambda: SemanticRegistryDataAccess(request=request),
                registry_id_override=override,
            )
        except SemanticRuntimeError as exc:
            return JsonResponse({"error": str(exc)}, status=400)

        # The display contract WITHOUT the numbers, short-circuited before any
        # pipeline or database work. It still resolves the DEFINITION first: the
        # catalog used to come from the built-in registry unconditionally, so a
        # workflow bound to its own registry would have rendered its values against
        # someone else's titles, units and bands -- wrong labels on right numbers,
        # which is worse than an error because it looks fine.
        if catalog_only:
            catalog_registry = full_registry
            if series:
                try:
                    catalog_registry = filter_to_series(catalog_registry, series)
                except SemanticRuntimeError as exc:
                    return JsonResponse({"error": str(exc)}, status=400)
            return JsonResponse(
                {
                    "rows": [],
                    "measures": measure_catalog(catalog_registry),
                    "deployment": _deployment_facts_for_render(deployment),
                    "catalog_only": True,
                    "series": series or "all",
                    "registry": registry_source or {"name": DEFAULT_REGISTRY_NAME},
                    "registry_fallback": registry_fallback,
                    "row_count": 0,
                }
            )

        # One place builds these, shared with the template's build_snapshot hook —
        # see connect_labs/semantic/workflow_binding.py. Two copies is how a frozen
        # run and the live dashboard come to disagree about a number.
        from connect_labs.semantic.workflow_binding import SemanticBindingError, build_evaluate_inputs
        from connect_labs.workflow.data_access import PipelineDataAccess

        try:
            pipeline_config, extra_fields = build_evaluate_inputs(
                definition, lambda: PipelineDataAccess(request=request), props_doc=props_doc
            )
        except SemanticBindingError as exc:
            # Still a reportable 400 naming WHICH pipeline could not be read, not an
            # internal error.
            return JsonResponse({"error": exc.reason}, status=400)

        opportunity_ids = definition.opportunity_ids or []
        if not opportunity_ids:
            opp = _scoped_opportunity_id(request)
            if not opp:
                return JsonResponse({"error": "opportunity_id required"}, status=400)
            opportunity_ids = [opp]

        # A workflow that reads ONE opportunity's figures on demand (the opportunity
        # report) fills its own cache when it finds it cold, instead of rendering
        # "no cached visits" until someone opens the programme report. Opt-in via
        # the template's config: a multi-opportunity report would turn one page load
        # into a download of every opportunity it spans.
        # ONE worker's figures (the worker review's case table) come from ONE
        # opportunity: the filter already restricts the visits to it, so evaluate and
        # judge the cache over that opportunity alone. Asking the programme report's
        # dozen opportunities meant a cold or partly-expired cache anywhere answered
        # "ready" with empty rows -- the case table stayed blank until a reload found
        # the cache refilled. One opportunity is a cheap download, so a cold one is
        # warmed on read whatever the template says.
        warm_only = None
        if visit_filter is not None:
            worker_opp = int(visit_filter["opportunity_id"])
            if worker_opp not in [int(o) for o in opportunity_ids]:
                return JsonResponse({"error": f"opportunity {worker_opp} is not in this workflow"}, status=400)
            opportunity_ids = [worker_opp]
            warm_only = worker_opp
        if _warm_cache_on_read(definition) or warm_only is not None:
            # The fill is off this request (cache_warm.py). One that has just finished
            # and left this cold answers below with the cold/partial flags: filling
            # again would poll forever.
            # A partial cache answers now with its flag and fills behind it, as the
            # preview does; only a cold one has nothing to answer with yet.
            slot = visit_warm_slot(definition.id, warm_only)
            cached, missing = _cached_opportunities(opportunity_ids)
            filling = slot.state()
            # One opportunity mid-download can look cached, so anything but a true
            # partial waits: its rows may not all be there yet.
            if filling and not (cached and missing):
                return warming_response(request, filling, COLD_CACHE_MESSAGE)
            if missing and slot.outcome() is None:
                try:
                    waiting = _warm_in_background(request, data_access, definition, opportunity_ids, only=warm_only)
                except Exception:
                    if not cached:
                        raise
                    logger.warning("could not queue the fill behind a partial cache", exc_info=True)
                else:
                    if not cached:
                        return waiting

        rows = evaluate(
            pipeline_config,
            [int(o) for o in opportunity_ids],
            extra_fields=extra_fields,
            registry_documents=(props_doc, full_registry),
            series=series,
            scopes=scopes or None,
            scope=(scopes[0] if scopes else "programme"),
            as_of=as_of,
            llo_map=llo_map or None,
            settings=reg_settings or None,
            visit_filter=visit_filter,
        )
        # The display contract travels WITH the rows: bands, direction and unit come
        # from the same YAML that produced the numbers, so a threshold cannot drift
        # from the measure it grades.
        reg = full_registry
        if series:
            reg = filter_to_series(reg, series)

        # This endpoint only READS the visit cache; the pipelines fill it. So the
        # answer is only ever about the opportunities actually cached RIGHT NOW,
        # and there are two ways for that to differ from what was asked for.
        #
        # COLD -- nothing cached -- produces a full table of zeros, which reads as
        # "this programme has no cases" rather than "nothing has been cached yet".
        #
        # PARTIAL is the dangerous one, and it used to be silent. Production expires
        # cached visits after an hour and nothing refills them together, so a
        # programme total can be computed from 1 of 11 opportunities and still return
        # HTTP 200 with a confident number. Measured live: 608 cases reported for a
        # cohort of 8,718, with nothing saying ten opportunities were missing. An
        # all-zeros check cannot catch it -- the number is not zero, it is wrong.
        # A number that is quietly 7% of the truth is worse than an obvious zero.
        requested = [int(o) for o in opportunity_ids]
        with_data, missing = _cached_opportunities(requested)
        cold = not with_data
        partial = bool(with_data) and bool(missing)
        # A lookup reads ANOTHER pipeline's rows (CommCare HQ forms, say) from that
        # pipeline's own slot, and a cold one reads as NULL on every visit -- the
        # same silent understatement as a partial visit cache. Name them.
        from connect_labs.semantic.layer1 import LOOKUPS_KEY

        lookups_missing = {}
        for name, lookup_config in ((extra_fields or {}).get(LOOKUPS_KEY) or {}).items():
            gaps = _cached_opportunities(requested, slot=lookup_config.raw_slot_id)[1]
            if gaps:
                lookups_missing[name] = gaps

        return JsonResponse(
            {
                "rows": rows,
                "measures": measure_catalog(reg),
                # The availability facts the render needs to say "not in this app"
                # rather than "recorded nothing". It used to carry its own hand-kept
                # `APP_ASKS` literal, which drifted from the server's copy and
                # decided what a user actually saw -- the render's copy won, so EHA
                # and GHI read "not in this app" over a real 72.40% and 94.50%.
                # Served from the bound registry, so there is one copy.
                "deployment": _deployment_facts_for_render(deployment),
                "cold_cache": cold,
                "partial_cache": partial,
                "opportunities_with_data": with_data,
                "opportunities_missing": missing,
                "lookups_missing": lookups_missing,
                "cold_cache_hint": (
                    "No cached visits for these opportunities, so every metric is zero "
                    "rather than genuinely zero. Load the workflow's data once (the "
                    "Indicators tab does this) to populate the cache, then re-run."
                    if cold
                    else (
                        f"Computed from {len(with_data)} of {len(requested)} opportunities: "
                        f"{', '.join(str(o) for o in missing)} "
                        f"{'has' if len(missing) == 1 else 'have'} no cached visits, so "
                        "these totals are understated. Re-run the workflow's data load "
                        "to include them."
                        if partial
                        else None
                    )
                ),
                "series": series or "all",
                "scopes": scopes or ["programme"],
                "opportunity_ids": [int(o) for o in opportunity_ids],
                "row_count": len(rows),
            }
        )
    except SemanticRuntimeError as exc:
        # A registry or SQL problem is the caller's to see -- it names the missing
        # column or relation, which is the whole diagnostic. Generic 500s here sent
        # people to the logs for something the response could have told them.
        logger.warning("Semantic evaluation failed for workflow %s: %s", definition_id, exc)
        return JsonResponse({"error": str(exc)}, status=400)
    except Exception as exc:
        # The class name is diagnostic and leaks nothing about the data. A bare
        # "An internal error occurred" on a five-stage chain (definition -> pipeline
        # -> layer 1 -> compile -> execute) tells the caller only that one of five
        # things broke, which is what made the first live 500 here unactionable.
        logger.exception("Failed to evaluate semantic indicators for workflow %s", definition_id)
        return JsonResponse(
            {"error": f"unexpected failure in the semantic pipeline ({type(exc).__name__})"},
            status=500,
        )
    finally:
        if data_access is not None:
            data_access.close()


@login_required
@require_GET
def list_available_pipelines_api(request):
    """
    API endpoint to list pipelines available to add as sources.

    Returns user's own pipelines plus shared pipelines.
    """
    from connect_labs.workflow.data_access import PipelineDataAccess

    try:
        data_access = PipelineDataAccess(request=request)
        pipelines = data_access.list_definitions(include_shared=True)
        data_access.close()

        result = [
            {
                "id": p.id,
                "name": p.name,
                "description": p.description,
                "is_shared": p.is_shared,
                "shared_scope": p.shared_scope,
            }
            for p in pipelines
        ]

        return JsonResponse({"pipelines": result})

    except Exception:
        logger.exception("Failed to list available pipelines")
        return JsonResponse({"error": "An internal error occurred"}, status=500)


@login_required
@require_POST
def add_pipeline_source_api(request, definition_id):
    """
    API endpoint to add a pipeline as a data source for a workflow.
    """
    try:
        data = json.loads(request.body)
        pipeline_id = data.get("pipeline_id")
        alias = data.get("alias")
        load = data.get("load")

        if not pipeline_id or not alias:
            return JsonResponse({"error": "pipeline_id and alias are required"}, status=400)
        if load is not None and load not in PIPELINE_LOAD_VALUES:
            return JsonResponse({"error": f"load must be one of {list(PIPELINE_LOAD_VALUES)}"}, status=400)

        data_access = WorkflowDataAccess(request=request)
        updated = data_access.add_pipeline_source(definition_id, int(pipeline_id), alias, load=load)
        data_access.close()

        if updated:
            return JsonResponse(
                {
                    "success": True,
                    "definition_id": definition_id,
                    "pipeline_sources": updated.pipeline_sources,
                }
            )
        else:
            return JsonResponse({"error": "Workflow not found"}, status=404)

    except json.JSONDecodeError:
        return JsonResponse({"error": "Invalid JSON"}, status=400)
    except Exception:
        logger.exception("Failed to add pipeline source")
        return JsonResponse({"error": "An internal error occurred"}, status=500)


@login_required
@require_POST
def remove_pipeline_source_api(request, definition_id):
    """
    API endpoint to remove a pipeline source from a workflow.
    """
    try:
        data = json.loads(request.body)
        alias = data.get("alias")

        if not alias:
            return JsonResponse({"error": "alias is required"}, status=400)

        data_access = WorkflowDataAccess(request=request)
        updated = data_access.remove_pipeline_source(definition_id, alias)
        data_access.close()

        if updated:
            return JsonResponse(
                {
                    "success": True,
                    "definition_id": definition_id,
                    "pipeline_sources": updated.pipeline_sources,
                }
            )
        else:
            return JsonResponse({"error": "Workflow not found"}, status=404)

    except json.JSONDecodeError:
        return JsonResponse({"error": "Invalid JSON"}, status=400)
    except Exception:
        logger.exception("Failed to remove pipeline source")
        return JsonResponse({"error": "An internal error occurred"}, status=500)


# =============================================================================
# Sharing APIs
# =============================================================================


@login_required
@require_POST
def share_workflow_api(request, definition_id):
    """API endpoint to share a workflow."""
    try:
        data = json.loads(request.body)
        scope = data.get("scope", "global")

        if scope not in ("program", "organization", "global"):
            return JsonResponse({"error": "scope must be 'program', 'organization', or 'global'"}, status=400)

        data_access = WorkflowDataAccess(request=request)
        updated = data_access.share_workflow(definition_id, scope)
        data_access.close()

        if updated:
            return JsonResponse(
                {
                    "success": True,
                    "definition_id": definition_id,
                    "is_shared": True,
                    "shared_scope": scope,
                }
            )
        else:
            return JsonResponse({"error": "Workflow not found"}, status=404)

    except json.JSONDecodeError:
        return JsonResponse({"error": "Invalid JSON"}, status=400)
    except Exception:
        logger.exception("Failed to share workflow %s", definition_id)
        return JsonResponse({"error": "An internal error occurred"}, status=500)


@login_required
@require_POST
def unshare_workflow_api(request, definition_id):
    """API endpoint to unshare a workflow."""
    try:
        data_access = WorkflowDataAccess(request=request)
        updated = data_access.unshare_workflow(definition_id)
        data_access.close()

        if updated:
            return JsonResponse(
                {
                    "success": True,
                    "definition_id": definition_id,
                    "is_shared": False,
                }
            )
        else:
            return JsonResponse({"error": "Workflow not found"}, status=404)

    except Exception:
        logger.exception("Failed to unshare workflow %s", definition_id)
        return JsonResponse({"error": "An internal error occurred"}, status=500)


@login_required
@require_POST
def delete_workflow_api(request, definition_id):
    """API endpoint to delete a workflow definition.

    Accepts JSON body with optional:
        delete_linked: bool - if True, also deletes render code, runs, and chat history
        even_if_kept: bool - delete although something links to one of its runs (else 409)
    """
    from connect_labs.workflow.data_access import RunKept
    from connect_labs.workflow.run_delete import refuse_if_runs_kept

    try:
        # Parse request body for options
        delete_linked = even_if_kept = False
        if request.body:
            try:
                body = json.loads(request.body)
                delete_linked = body.get("delete_linked", False)
                even_if_kept = body.get("even_if_kept", False)
            except json.JSONDecodeError:
                pass  # Treat as delete_linked=False

        data_access = WorkflowDataAccess(request=request)
        if not even_if_kept:
            refuse_if_runs_kept(data_access, definition_id)
        deleted_counts = data_access.delete_definition(definition_id, delete_linked=delete_linked)
        public_shares.end_for_definition(
            definition_id,
            opportunity_id=data_access.opportunity_id,
            program_id=data_access.program_id,
            user=request.user,
        )
        data_access.close()

        return JsonResponse(
            {
                "success": True,
                "definition_id": definition_id,
                "deleted_counts": deleted_counts,
            }
        )

    except RunKept as e:
        return JsonResponse({"error": str(e), "kept": True}, status=409)
    except Exception:
        logger.exception("Failed to delete workflow %s", definition_id)
        return JsonResponse({"error": "An internal error occurred"}, status=500)


@login_required
@require_POST
def rename_workflow_api(request, definition_id):
    """API endpoint to rename a workflow definition."""
    try:
        data = json.loads(request.body)
        new_name = data.get("name", "").strip()

        if not new_name:
            return JsonResponse({"error": "name is required"}, status=400)

        data_access = WorkflowDataAccess(request=request)
        definition = data_access.get_definition(definition_id)

        if not definition:
            return JsonResponse({"error": "Workflow not found"}, status=404)
        refused = _page_write_refused(request, definition)
        if refused is not None:
            return refused

        # Update the name in the definition data
        definition_data = definition.data or {}
        definition_data["name"] = new_name
        data_access.update_definition(definition_id, definition_data)
        data_access.close()

        return JsonResponse({"success": True, "definition_id": definition_id, "name": new_name})

    except json.JSONDecodeError:
        return JsonResponse({"error": "Invalid JSON"}, status=400)
    except Exception:
        logger.exception("Failed to rename workflow %s", definition_id)
        return JsonResponse({"error": "An internal error occurred"}, status=500)


@login_required
@require_POST
def rename_run_api(request, run_id):
    """API endpoint to set a workflow run's display name.

    Allowed regardless of run status -- unlike update_state_api, a name is a
    label, not run business state, so there's no reason to block it once a
    run completes.
    """
    try:
        data = json.loads(request.body)
        new_name = data.get("name", "").strip()

        if not new_name:
            return JsonResponse({"error": "name is required"}, status=400)

        data_access = WorkflowDataAccess(request=request)
        run = data_access.get_run(run_id)

        if not run:
            data_access.close()
            return JsonResponse({"error": "Run not found"}, status=404)

        data_access.rename_run(run_id, new_name, run=run)
        data_access.close()

        return JsonResponse({"success": True, "run_id": run_id, "name": new_name})

    except json.JSONDecodeError:
        return JsonResponse({"error": "Invalid JSON"}, status=400)
    except Exception:
        logger.exception("Failed to rename run %s", run_id)
        return JsonResponse({"error": "An internal error occurred"}, status=500)


@login_required
@require_POST
def delete_pipeline_api(request, definition_id):
    """API endpoint to delete a pipeline definition."""
    from connect_labs.workflow.data_access import PipelineDataAccess

    try:
        data_access = PipelineDataAccess(request=request)
        data_access.delete_definition(definition_id)
        data_access.close()

        return JsonResponse({"success": True, "definition_id": definition_id})

    except Exception:
        logger.exception("Failed to delete pipeline %s", definition_id)
        return JsonResponse({"error": "An internal error occurred"}, status=500)


@login_required
@require_GET
def list_shared_workflows_api(request):
    """API endpoint to list shared workflows."""
    scope = request.GET.get("scope", "global")

    try:
        data_access = WorkflowDataAccess(request=request)
        shared = data_access.list_shared_workflows(scope)
        data_access.close()

        result = [
            {
                "id": w.id,
                "name": w.name,
                "description": w.description,
                "shared_scope": w.shared_scope,
            }
            for w in shared
        ]

        return JsonResponse({"workflows": result})

    except Exception:
        logger.exception("Failed to list shared workflows")
        return JsonResponse({"error": "An internal error occurred"}, status=500)


@login_required
@require_POST
def copy_workflow_api(request, definition_id):
    """API endpoint to copy a workflow definition."""
    try:
        data = json.loads(request.body) if request.body else {}
        new_name = data.get("name")
        source_is_public = data.get("source_is_public", False)

        data_access = WorkflowDataAccess(request=request)
        copied = data_access.copy_workflow(definition_id, new_name, source_is_public)
        data_access.close()

        if copied:
            return JsonResponse(
                {
                    "success": True,
                    "definition_id": copied.id,
                    "name": copied.name,
                }
            )
        else:
            return JsonResponse({"error": "Workflow not found"}, status=404)

    except json.JSONDecodeError:
        return JsonResponse({"error": "Invalid JSON"}, status=400)
    except Exception:
        logger.exception("Failed to copy workflow %s", definition_id)
        return JsonResponse({"error": "An internal error occurred"}, status=500)


# =============================================================================
# Pipeline Sharing APIs
# =============================================================================


@login_required
@require_POST
def share_pipeline_api(request, definition_id):
    """API endpoint to share a pipeline."""
    try:
        data = json.loads(request.body) if request.body else {}
        scope = data.get("scope", "global")

        if scope not in ("program", "organization", "global"):
            return JsonResponse({"error": "scope must be 'program', 'organization', or 'global'"}, status=400)

        data_access = PipelineDataAccess(request=request)
        updated = data_access.share_pipeline(definition_id, scope)
        data_access.close()

        if updated:
            return JsonResponse(
                {
                    "success": True,
                    "definition_id": definition_id,
                    "is_shared": True,
                    "shared_scope": scope,
                }
            )
        else:
            return JsonResponse({"error": "Pipeline not found"}, status=404)

    except json.JSONDecodeError:
        return JsonResponse({"error": "Invalid JSON"}, status=400)
    except Exception:
        logger.exception("Failed to share pipeline %s", definition_id)
        return JsonResponse({"error": "An internal error occurred"}, status=500)


@login_required
@require_POST
def unshare_pipeline_api(request, definition_id):
    """API endpoint to unshare a pipeline."""
    try:
        data_access = PipelineDataAccess(request=request)
        updated = data_access.unshare_pipeline(definition_id)
        data_access.close()

        if updated:
            return JsonResponse(
                {
                    "success": True,
                    "definition_id": definition_id,
                    "is_shared": False,
                }
            )
        else:
            return JsonResponse({"error": "Pipeline not found"}, status=404)

    except Exception:
        logger.exception("Failed to unshare pipeline %s", definition_id)
        return JsonResponse({"error": "An internal error occurred"}, status=500)


@login_required
@require_GET
def list_shared_pipelines_api(request):
    """API endpoint to list shared pipelines."""
    scope = request.GET.get("scope", "global")

    try:
        data_access = PipelineDataAccess(request=request)
        shared = data_access.list_shared_pipelines(scope)
        data_access.close()

        result = [
            {
                "id": p.id,
                "name": p.name,
                "description": p.description,
                "shared_scope": p.shared_scope,
            }
            for p in shared
        ]

        return JsonResponse({"pipelines": result})

    except Exception:
        logger.exception("Failed to list shared pipelines")
        return JsonResponse({"error": "An internal error occurred"}, status=500)


@login_required
@require_POST
def copy_pipeline_api(request, definition_id):
    """API endpoint to copy a pipeline definition."""
    try:
        data = json.loads(request.body) if request.body else {}
        new_name = data.get("name")
        source_is_public = data.get("source_is_public", False)

        data_access = PipelineDataAccess(request=request)
        copied = data_access.copy_pipeline(definition_id, new_name, source_is_public)
        data_access.close()

        if copied:
            return JsonResponse(
                {
                    "success": True,
                    "definition_id": copied.id,
                    "name": copied.name,
                }
            )
        else:
            return JsonResponse({"error": "Pipeline not found"}, status=404)

    except json.JSONDecodeError:
        return JsonResponse({"error": "Invalid JSON"}, status=400)
    except Exception:
        logger.exception("Failed to copy pipeline %s", definition_id)
        return JsonResponse({"error": "An internal error occurred"}, status=500)


# =============================================================================
# Pipeline Editor Views and APIs
# =============================================================================


class PipelineEditView(LoginRequiredMixin, TemplateView):
    """
    Standalone pipeline editor view.

    Allows editing pipeline schema and previewing extracted data.
    Can also be embedded in workflow UI via tabs.
    """

    template_name = "workflow/pipeline_edit.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        definition_id = self.kwargs.get("definition_id")

        # Get labs context
        labs_context = getattr(self.request, "labs_context", {})
        opportunity_id = labs_context.get("opportunity_id")
        context["opportunity_id"] = opportunity_id
        context["opportunity_name"] = labs_context.get("opportunity_name")
        context["has_context"] = bool(opportunity_id)

        if not opportunity_id:
            context["error"] = "Please select an opportunity to edit this pipeline."
            return context

        try:
            from connect_labs.workflow.data_access import PipelineDataAccess

            data_access = PipelineDataAccess(request=self.request)

            # Get pipeline definition
            definition = data_access.get_definition(definition_id)
            if not definition:
                context["error"] = f"Pipeline {definition_id} not found."
                return context

            context["definition"] = definition
            context["definition_id"] = definition_id

            # Get initial data preview (limited rows for performance)
            try:
                preview_data = data_access.execute_pipeline(definition_id, opportunity_id)
                # Limit to 100 rows for preview
                if preview_data.get("rows"):
                    preview_data["rows"] = preview_data["rows"][:100]
                    preview_data["metadata"]["preview_limited"] = len(preview_data["rows"]) >= 100
                context["preview_data"] = preview_data
            except Exception as e:
                logger.warning(f"Failed to get pipeline preview: {e}")
                context["preview_data"] = {"rows": [], "metadata": {"error": str(e)}}

            # Prepare data for React component
            context["pipeline_data"] = {
                "definition_id": definition_id,
                "opportunity_id": opportunity_id,
                "definition": definition.data,
                "preview_data": context.get("preview_data", {}),
                "apiEndpoints": {
                    "getDefinition": f"/labs/workflow/api/pipeline/{definition_id}/",
                    "updateSchema": f"/labs/workflow/api/pipeline/{definition_id}/schema/",
                    "preview": f"/labs/workflow/api/pipeline/{definition_id}/preview/",
                    "sqlPreview": f"/labs/workflow/api/pipeline/{definition_id}/sql/",
                },
            }

            data_access.close()

        except Exception as e:
            logger.error(f"Failed to load pipeline {definition_id}: {e}", exc_info=True)
            context["error"] = str(e)

        return context


@login_required
@require_GET
def get_pipeline_definition_api(request, definition_id):
    """API endpoint to get a pipeline definition."""
    from connect_labs.workflow.data_access import PipelineDataAccess

    try:
        data_access = PipelineDataAccess(request=request)
        definition = data_access.get_definition(definition_id)
        data_access.close()

        if not definition:
            return JsonResponse({"error": "Pipeline not found"}, status=404)

        return JsonResponse(
            {
                "success": True,
                "definition": {
                    "id": definition.id,
                    "name": definition.name,
                    "description": definition.description,
                    "version": definition.version,
                    "schema": definition.schema,
                    "is_shared": definition.is_shared,
                    "shared_scope": definition.shared_scope,
                },
            }
        )

    except Exception as exc:
        return _read_failed(exc, "Pipeline", "Failed to get pipeline definition %s", definition_id)


@login_required
@require_POST
def update_pipeline_schema_api(request, definition_id):
    """API endpoint to update a pipeline schema."""
    from connect_labs.workflow.data_access import PipelineDataAccess

    try:
        data = json.loads(request.body)
        schema = data.get("schema")
        name = data.get("name")
        description = data.get("description")

        if schema is None:
            return JsonResponse({"error": "schema is required"}, status=400)
        if isinstance(schema, dict):
            from connect_labs.labs.analysis.config import field_name_problem

            for f in schema.get("fields") or []:
                problem = field_name_problem(f.get("name") if isinstance(f, dict) else None)
                if problem:
                    return JsonResponse({"error": problem}, status=400)
            from connect_labs.labs.analysis.config import schema_grouping_problems

            grouping_problems = schema_grouping_problems(schema)
            if grouping_problems:
                return JsonResponse({"error": "; ".join(grouping_problems)}, status=400)
            from connect_labs.labs.analysis.config import schema_gdrive_column_problems

            column_problems = schema_gdrive_column_problems(schema)
            if column_problems:
                return JsonResponse({"error": "; ".join(column_problems)}, status=400)

        data_access = PipelineDataAccess(request=request)

        source_type = (schema.get("data_source") or {}).get("type") if isinstance(schema, dict) else None
        if source_type in ("gdrive", "ocs_participants"):
            is_ocs = source_type == "ocs_participants"
            from connect_labs.labs.analysis.backends.sql.gdrive_fetcher import (
                GDriveSourceError,
                authorize_schema_drive_source,
            )

            labs_context = getattr(request, "labs_context", {}) or {}
            opportunity_id = labs_context.get("opportunity_id")
            # A program-scoped pipeline (program context, no opportunity) is stamped
            # for the program: readable by the program's owning organization only.
            program_id = None if opportunity_id else labs_context.get("program_id")
            if not opportunity_id and not program_id:
                data_access.close()
                return JsonResponse(
                    {
                        "error": (
                            "An Open Chat Studio participants source needs a program context"
                            if is_ocs
                            else "A Google Drive source needs an opportunity or program context"
                        )
                    },
                    status=400,
                )
            stored = data_access.get_definition(definition_id)
            try:
                # Against the stored schema, so a re-save keeps an unchanged target's
                # stamp and only a new/changed target needs (and gets) a staff stamp.
                schema = authorize_schema_drive_source(
                    schema,
                    opportunity_id or None,
                    request.user,
                    previous_schema=stored.schema if stored else None,
                    pipeline_id=int(definition_id),
                    program_id=program_id,
                )
            except GDriveSourceError:
                # Fixed messages: exception text is not echoed to the browser.
                logger.info("Refused stamped source for pipeline %s", definition_id, exc_info=True)
                data_access.close()
                return JsonResponse(
                    {
                        "error": (
                            "This Open Chat Studio source cannot be authorized: only Dimagi staff with a "
                            "connected Open Chat Studio login can set one, on a program-owned pipeline."
                            if is_ocs
                            else "This Google Drive source cannot be authorized: only Dimagi staff can set one, "
                            "and it must be inside the shared workflow-data folder."
                        )
                    },
                    status=403,
                )
            except ValueError:
                logger.info("Invalid stamped source for pipeline %s", definition_id, exc_info=True)
                data_access.close()
                return JsonResponse(
                    {
                        "error": (
                            "Invalid Open Chat Studio data_source: set experiment_id to the chatbot's public id."
                            if is_ocs
                            else "Invalid Google Drive data_source: set exactly one of file_id or folder_id."
                        )
                    },
                    status=400,
                )

        updated = data_access.update_definition(
            definition_id,
            name=name,
            description=description,
            schema=schema,
        )
        data_access.close()

        if not updated:
            return JsonResponse({"error": "Pipeline not found"}, status=404)

        return JsonResponse(
            {
                "success": True,
                "definition": {
                    "id": updated.id,
                    "name": updated.name,
                    "description": updated.description,
                    "version": updated.version,
                    "schema": updated.schema,
                },
            }
        )

    except json.JSONDecodeError:
        return JsonResponse({"error": "Invalid JSON"}, status=400)
    except Exception:
        logger.exception("Failed to update pipeline schema %s", definition_id)
        return JsonResponse({"error": "An internal error occurred"}, status=500)


@login_required
@require_GET
def execute_pipeline_preview_api(request, definition_id):
    """
    API endpoint to execute a pipeline and return preview data.

    Optionally accepts a schema in query params for previewing unsaved changes.
    """
    from connect_labs.workflow.data_access import PipelineDataAccess

    labs_context = getattr(request, "labs_context", {})
    # Pipeline preview is inherently single-opp (CCHQ data is per-opportunity).
    # For a program-scoped workflow the runner supplies one of the workflow's
    # spanned opps as opportunity_id (it can't derive a pipeline's opp from the
    # bare pipeline id). _coerce_int tolerates a stray `undefined` from older
    # bundles; a real numeric opp is still required to run the preview.
    opportunity_id = _scoped_opportunity_id(request)

    # In a program context a program-scoped Drive pipeline previews with no
    # opportunity (it is read once for the program); anything else still needs one,
    # and execute_pipeline reports that as the result's error.
    if not opportunity_id and not labs_context.get("program_id"):
        return JsonResponse({"error": "opportunity_id required"}, status=400)

    try:
        data_access = PipelineDataAccess(request=request)
        result = data_access.execute_pipeline(definition_id, int(opportunity_id) if opportunity_id else None)
        data_access.close()

        # Limit to 100 rows for preview
        if result.get("rows"):
            total_rows = len(result["rows"])
            result["rows"] = result["rows"][:100]
            result["metadata"]["total_rows"] = total_rows
            result["metadata"]["preview_limited"] = total_rows > 100

        return JsonResponse(result)

    except Exception:
        logger.exception("Failed to execute pipeline preview %s", definition_id)
        return JsonResponse({"error": "An internal error occurred"}, status=500)


@login_required
@require_GET
def get_pipeline_sql_preview_api(request, definition_id):
    """
    API endpoint to get the SQL that would be generated from a pipeline schema.

    Returns the SQL queries without executing them, useful for debugging
    and understanding what the pipeline will do.
    """
    from connect_labs.labs.analysis.backends.sql.query_builder import generate_sql_preview
    from connect_labs.workflow.data_access import PipelineDataAccess

    # Single-opp like the preview endpoint above — a program-scoped runner
    # passes one of the workflow's spanned opps as opportunity_id.
    opportunity_id = _scoped_opportunity_id(request)

    if not opportunity_id:
        return JsonResponse({"error": "opportunity_id required"}, status=400)

    try:
        data_access = PipelineDataAccess(request=request)
        definition = data_access.get_definition(definition_id)

        if not definition:
            data_access.close()
            return JsonResponse({"error": "Pipeline not found"}, status=404)

        # definition is a PipelineDefinitionRecord object, access .data for the dict
        schema = definition.data.get("schema", {})

        # Convert schema to config (before closing data_access)
        config = data_access._schema_to_config(schema, definition_id)
        data_access.close()

        # Generate SQL preview
        sql_preview = generate_sql_preview(config, int(opportunity_id))

        return JsonResponse(
            {
                "success": True,
                "definition_id": definition_id,
                "opportunity_id": opportunity_id,
                "sql_preview": sql_preview,
            }
        )

    except Exception as exc:
        return _read_failed(exc, "Pipeline", "Failed to generate SQL preview for pipeline %s", definition_id)


# =============================================================================
# Workflow Job APIs
# =============================================================================


@login_required
@require_POST
def start_job_api(request, run_id):
    """
    Start an async workflow job.

    Kicks off a Celery task to execute a multi-stage job (pipeline + processing).
    Results are saved incrementally to workflow run state.
    """
    from connect_labs.workflow.tasks import run_workflow_job

    try:
        data = json.loads(request.body)
        job_config = data.get("job_config")

        if not job_config:
            return JsonResponse({"error": "job_config required"}, status=400)
        # Every job handler acts on job_config["run_id"]: it is the run in the URL, the
        # one the checks below (and the sandbox's route table) were made against.
        named_run = job_config.get("run_id")
        if named_run not in (None, "") and str(named_run) != str(run_id):
            return JsonResponse({"error": "job_config.run_id must be the run this job is started on"}, status=400)
        job_config["run_id"] = run_id

        access_token = request.session.get("labs_oauth", {}).get("access_token")
        if not access_token:
            return JsonResponse({"error": "Not authenticated"}, status=401)

        # A rollup started from the sandbox reads the watched sources in the run's
        # state, which the frame can write: they must be declared (declared_reads).
        if declared_reads.reader(request) is not None and job_config.get("job_type") in (
            declared_reads.WATCHED_SOURCE_JOBS
        ):
            reader_access = WorkflowDataAccess(request=request)
            try:
                own_run = reader_access.get_run(run_id, program_hint=_run_program_hint(request))
            finally:
                reader_access.close()
            if own_run is None:
                return JsonResponse({"error": "Run not found"}, status=404)
            no = declared_reads.refuse_job(request, own_run, job_config)
            if no is not None:
                return no

        # Dispatch scope: a PROGRAM-owned workflow's run has a program FK and NO
        # owning opportunity, so its job must be dispatched program-scoped. An
        # opp-owned run is dispatched opp-scoped. Read both signals from the
        # session context (with the render's job_config as a fallback source).
        labs_context = getattr(request, "labs_context", {}) or {}
        job_config_opportunity_id = (job_config or {}).get("opportunity_id")
        job_config_program_id = (job_config or {}).get("program_id")
        program_id = labs_context.get("program_id") or job_config_program_id
        candidates = []
        # If the render explicitly declares this run program-owned (program_id
        # set, no opportunity_id, in job_config — which WorkflowRunView builds
        # from the RUN RECORD's own opportunity_id/program_id, not ambient
        # context), trust that over labs_context.opportunity_id. Session-level
        # labs_context is a page-wide side channel that unrelated same-page
        # background fetches (e.g. a per-opportunity sessions-list call) can
        # clobber between page load and this POST, long after the run's own
        # true scope was already known — see the "Create Audits" 500 on a
        # program-owned Weekly Dual-Track Audit run for the reproduction.
        trust_program_scope = bool(job_config_program_id) and not job_config_opportunity_id
        if not trust_program_scope:
            for c in (labs_context.get("opportunity_id"), job_config_opportunity_id):
                if c and c not in candidates:
                    candidates.append(c)

        if program_id and not candidates:
            # Program dispatch: the run resolves by program_id alone. Confirm it
            # loads under program scope (best-effort — the task re-reads it).
            try:
                WorkflowDataAccess(access_token=access_token, program_id=program_id).get_run(run_id)
            except Exception as e:
                logger.warning(
                    "[StartJob] program-scoped get_run(%s) under program %s failed: %s", run_id, program_id, e
                )

            task = run_workflow_job.delay(
                job_config=job_config,
                access_token=access_token,
                run_id=run_id,
                program_id=program_id,
            )
        else:
            # Opp dispatch. The job must query the run scoped to the opportunity
            # that OWNS it. The caller's session opp can drift to a non-owning
            # member opp of a multi-opp workflow, and the job then does
            # get_run(run_id) scoped to the wrong opp, 404s, and dies immediately.
            # Resolve the run's own opportunity_id from the run record itself: try
            # the session opp and the render-reported opp (job_config.opportunity_id)
            # as lookup candidates, then use the located run's authoritative owning opp.
            if not candidates:
                return JsonResponse({"error": "opportunity_id required in context"}, status=400)

            opportunity_id = candidates[0]
            for candidate in candidates:
                try:
                    run = WorkflowDataAccess(access_token=access_token, opportunity_id=candidate).get_run(run_id)
                except Exception as e:
                    logger.warning("[StartJob] get_run(%s) under opp %s failed: %s", run_id, candidate, e)
                    run = None
                if run is not None and getattr(run, "opportunity_id", None):
                    opportunity_id = run.opportunity_id
                    break

            task = run_workflow_job.delay(
                job_config=job_config,
                access_token=access_token,
                run_id=run_id,
                opportunity_id=opportunity_id,
            )

        logger.info(f"[StartJob] Started job {task.id} for run {run_id}")

        return JsonResponse(
            {
                "success": True,
                "task_id": task.id,
                "run_id": run_id,
                "status": "pending",
            }
        )

    except json.JSONDecodeError:
        return JsonResponse({"error": "Invalid JSON"}, status=400)
    except Exception:
        logger.exception("Failed to start job for run %s", run_id)
        return JsonResponse({"error": "An internal error occurred"}, status=500)


def _resolve_schedule_scope(request):
    """Return (opportunity_id, program_id) from labs_context. A patchable seam so
    view tests don't have to reproduce the context middleware."""
    labs_context = getattr(request, "labs_context", {}) or {}
    return labs_context.get("opportunity_id"), labs_context.get("program_id")


def _clean_schedule_defaults(raw, options):
    """Validate posted schedule defaults against a definition's DECLARED options.

    Returns ``(values, error)``. ``values`` holds only keys the template declared and is
    safe to merge into ``config.schedule_defaults``; an unrecognised key is an error
    rather than a silent drop, because a caller that thinks it set a cap and did not is
    exactly the failure this whole surface exists to remove.

    Validating against ``options`` - the same list the dialog was rendered from - is what
    stops this becoming a general config-write endpoint.
    """
    if raw is None:
        return {}, None
    if not isinstance(raw, dict):
        return None, "defaults must be a JSON object"

    by_key = {opt["key"]: opt for opt in options}
    unknown = sorted(set(raw) - set(by_key))
    if unknown:
        return None, "not settable on this workflow: %s" % ", ".join(unknown)

    values = {}
    for key, value in raw.items():
        opt = by_key[key]

        if opt["type"] == "bool":
            # Strict: a truthy string like "false" silently arming a live run is exactly
            # the kind of near-miss a dry-run flag exists to prevent.
            if not isinstance(value, bool):
                return None, f"{opt['label']} must be true or false"
            values[key] = value
            continue

        if opt["type"] == "int":
            # Blank clears the setting. run_default treats a missing key as "no cap",
            # so store None rather than 0 and keep one meaning for "unset".
            if value in (None, ""):
                values[key] = None
                continue
            try:
                number = int(value)
            except (TypeError, ValueError):
                return None, f"{opt['label']} must be a whole number"
            if not opt["min"] <= number <= opt["max"]:
                return None, f"{opt['label']} must be between {opt['min']} and {opt['max']}"
            values[key] = number
            continue

        if opt["type"] == "choice":
            allowed = [c["value"] for c in opt.get("choices") or []]
            if value not in allowed:
                return None, f"{opt['label']} must be one of: {', '.join(allowed)}"
            values[key] = value
            continue

        # multi_int / multi_str -- one path, so a string-valued multi-select is
        # validated exactly as strictly as an integer-valued one.
        coerce = MULTI_OPTION_COERCERS[opt["type"]]
        if not isinstance(value, list):
            return None, f"{opt['label']} must be a list"
        allowed = {c["value"] for c in opt.get("choices") or []}
        chosen = []
        for item in value:
            try:
                coerced = coerce(item)
            except (TypeError, ValueError):
                expected = "whole numbers" if opt["type"] == "multi_int" else "text values"
                return None, f"{opt['label']} must contain {expected}"
            # No `allowed and ...` guard: an empty choice set means nothing is selectable,
            # so every value must be rejected. Skipping the check there would let any id
            # through - and it is now an EXPECTED state (see the unavailable flag), where
            # the omission is only client-side and so not something to rely on.
            if coerced not in allowed:
                return None, f"{coerced} is not one of this workflow's {opt['label'].lower()}"
            if coerced not in chosen:
                chosen.append(coerced)
        if not chosen:
            # Saving an empty set would leave a schedule that fires nightly and audits
            # nothing - run_default's loudest failure, and avoidable here.
            return None, f"select at least one of {opt['label'].lower()}"
        values[key] = sorted(chosen)

    return values, None


@login_required
@require_http_methods(["GET", "POST"])
def schedule_upsert_api(request, definition_id):
    """GET the schedule's status, or create/update the current user's schedule.

    Scope (opportunity vs program) is taken from labs_context, matching the list
    view. Only workflows whose template supports default-run may be scheduled.

    GET exists so a report can tell its readers when its data was last synced.
    That fact lived only in this row and on the admin page, so render code had
    no way to reach it -- a report whose cache is warmed every two hours could
    only show when the viewer's own browser last pulled, which on any device
    that had not triggered a pull itself understated freshness by hours.
    """
    from connect_labs.labs.models import WorkflowSchedule
    from connect_labs.workflow.schedules import INTERVAL_HOURS_CHOICES

    access_token = request.session.get("labs_oauth", {}).get("access_token")
    if not access_token:
        return JsonResponse({"error": "Not authenticated"}, status=401)

    opportunity_id, program_id = _resolve_schedule_scope(request)
    if not opportunity_id and not program_id:
        return JsonResponse({"error": "opportunity_id or program_id required in context"}, status=400)

    if request.method == "GET":
        # Deliberately NOT filtered to request.user. A schedule belongs to
        # whoever created it, but the cache it warms is shared by every viewer,
        # so the honest answer to "when was this data last synced" is the most
        # recent run of ANY schedule on this definition and scope -- which is
        # what the admin page shows, and what every reader should see alike.
        rows = WorkflowSchedule.objects.filter(definition_id=definition_id)
        rows = rows.filter(opportunity_id=opportunity_id) if opportunity_id else rows.filter(program_id=program_id)
        sched = rows.exclude(last_run_at=None).order_by("-last_run_at").first() or rows.first()
        if sched is None:
            return JsonResponse({"schedule": None})
        return JsonResponse(
            {
                "schedule": {
                    "cadence": sched.cadence,
                    "interval_hours": sched.interval_hours,
                    "enabled": sched.enabled,
                    "last_run_at": sched.last_run_at.isoformat() if sched.last_run_at else None,
                    "next_run_at": sched.next_run_at.isoformat() if sched.next_run_at else None,
                    "last_status": sched.last_status,
                }
            }
        )

    try:
        body = json.loads(request.body or "{}")
    except ValueError:
        return JsonResponse({"error": "invalid JSON body"}, status=400)
    if not isinstance(body, dict):
        return JsonResponse({"error": "body must be a JSON object"}, status=400)

    cadence = body.get("cadence")
    valid_cadences = {c[0] for c in WorkflowSchedule.CADENCE_CHOICES}
    if cadence not in valid_cadences:
        return JsonResponse({"error": f"cadence must be one of {sorted(valid_cadences)}"}, status=400)
    try:
        hour = int(body.get("hour", 6))
    except (TypeError, ValueError):
        return JsonResponse({"error": "hour must be an integer 0-23"}, status=400)
    if not 0 <= hour <= 23:
        return JsonResponse({"error": "hour must be 0-23"}, status=400)

    day_of_week = body.get("day_of_week")
    day_of_month = body.get("day_of_month")
    interval_hours = None
    # Biweekly is weekly-with-a-skip: it needs the same day_of_week, and rejecting it
    # here would let a schedule save with day_of_week None, which compute_next_run then
    # uses in arithmetic.
    if cadence in (WorkflowSchedule.CADENCE_WEEKLY, WorkflowSchedule.CADENCE_BIWEEKLY):
        label = "weekly" if cadence == WorkflowSchedule.CADENCE_WEEKLY else "biweekly"
        try:
            day_of_week = int(day_of_week)
        except (TypeError, ValueError):
            return JsonResponse({"error": f"{label} cadence needs day_of_week 0-6"}, status=400)
        if not 0 <= day_of_week <= 6:
            return JsonResponse({"error": f"{label} cadence needs day_of_week 0-6"}, status=400)
        day_of_month = None
    elif cadence == WorkflowSchedule.CADENCE_MONTHLY:
        try:
            day_of_month = int(day_of_month)
        except (TypeError, ValueError):
            return JsonResponse({"error": "monthly cadence needs day_of_month 1-28"}, status=400)
        if not 1 <= day_of_month <= 28:
            return JsonResponse({"error": "monthly cadence needs day_of_month 1-28"}, status=400)
        day_of_week = None
    elif cadence == WorkflowSchedule.CADENCE_INTERVAL:
        # `hour` is already validated 0-23 above and is the anchor within the
        # daily grid; interval_hours is the gap. Restricted to divisors of 24 so
        # every fire time stays derivable from the clock alone -- see
        # schedules.INTERVAL_HOURS_CHOICES for why a non-divisor cannot work
        # with a stateless compute_next_run.
        try:
            interval_hours = int(body.get("interval_hours"))
        except (TypeError, ValueError):
            return JsonResponse(
                {"error": f"interval cadence needs interval_hours, one of {list(INTERVAL_HOURS_CHOICES)}"},
                status=400,
            )
        if interval_hours not in INTERVAL_HOURS_CHOICES:
            return JsonResponse(
                {"error": f"interval_hours must be one of {list(INTERVAL_HOURS_CHOICES)}"},
                status=400,
            )
        day_of_week = None
        day_of_month = None
    else:
        day_of_week = None
        day_of_month = None

    # Load the definition (scoped) to (a) verify access, (b) snapshot its name, and
    # (c) persist any schedule defaults the dialog sent. The client stays open across
    # all three so the write reuses the connection that already proved access.
    if opportunity_id:
        da = WorkflowDataAccess(access_token=access_token, opportunity_id=opportunity_id)
    else:
        da = WorkflowDataAccess(access_token=access_token, program_id=program_id)
    try:
        definition = da.get_definition(definition_id)
        if definition is None:
            return JsonResponse({"error": "Workflow definition not found"}, status=404)
        if not definition_supports_default_run(definition):
            return JsonResponse({"error": "This workflow does not support scheduling."}, status=400)

        # Settings first, schedule second. A schedule created before its config lands
        # would fire on the OLD settings if the write then failed, which is the silent
        # wrong-volume run this endpoint is meant to prevent.
        values, error = _clean_schedule_defaults(body.get("defaults"), schedule_options_for_definition(definition))
        if error:
            return JsonResponse({"error": error}, status=400)
        if values:
            if da.update_schedule_defaults(definition_id, values) is None:
                return JsonResponse({"error": "Could not save the schedule settings"}, status=502)
    except LabsAPIError as exc:
        # The upstream client RAISES on a failed write rather than returning None, so
        # without this the None-check above is unreachable for real API failures and the
        # caller gets Django's HTML 500 into `await response.json()` - surfacing to the
        # user as "Unexpected token '<'" instead of the intended message.
        logger.warning("Schedule upsert failed for definition %s: %s", definition_id, exc)
        return JsonResponse({"error": "Could not save the schedule settings"}, status=502)
    finally:
        da.close()

    sched, _created = WorkflowSchedule.objects.update_or_create(
        definition_id=definition_id,
        opportunity_id=opportunity_id,
        program_id=program_id if not opportunity_id else None,
        owner=request.user,
        defaults={
            "definition_name": definition.name or f"Workflow {definition_id}",
            "cadence": cadence,
            "hour": hour,
            "day_of_week": day_of_week,
            "day_of_month": day_of_month,
            "interval_hours": interval_hours,
            "enabled": True,
            "last_status": None,
            "last_error": "",
        },
    )
    sched.recompute_next_run(dj_timezone.now())
    return JsonResponse(
        {
            "id": sched.id,
            "cadence": sched.cadence,
            "hour": sched.hour,
            "day_of_week": sched.day_of_week,
            "day_of_month": sched.day_of_month,
            "interval_hours": sched.interval_hours,
            "enabled": sched.enabled,
            "next_run_at": sched.next_run_at.isoformat() if sched.next_run_at else None,
        }
    )


@login_required
@require_POST
def schedule_delete_api(request, schedule_id):
    """Delete one of the current user's schedules."""
    from connect_labs.labs.models import WorkflowSchedule

    deleted, _ = WorkflowSchedule.objects.filter(pk=schedule_id, owner=request.user).delete()
    if not deleted:
        return JsonResponse({"error": "Schedule not found"}, status=404)
    return JsonResponse({"deleted": True})


@login_required
@require_POST
def schedule_toggle_api(request, schedule_id):
    """Enable/disable one of the current user's schedules."""
    from connect_labs.labs.models import WorkflowSchedule

    try:
        sched = WorkflowSchedule.objects.get(pk=schedule_id, owner=request.user)
    except WorkflowSchedule.DoesNotExist:
        return JsonResponse({"error": "Schedule not found"}, status=404)
    sched.enabled = not sched.enabled
    if sched.enabled:
        sched.recompute_next_run(dj_timezone.now())
    sched.save(update_fields=["enabled", "next_run_at"])
    return JsonResponse({"enabled": sched.enabled})


@login_required
@require_POST
def run_default_api(request, definition_id):
    """Run a workflow in its default (no-UI) mode.

    Generic dispatcher: loads the definition (opp-scoped) and hands it to the
    template's ``run_default`` hook via ``run_default_for_definition``. The labs
    OAuth token + opportunity are resolved from the session the same way
    ``start_job_api`` does. Returns the hook's result dict. Responds 400 with the
    ValueError message when the definition's template doesn't support default-run.
    """
    from connect_labs.workflow.templates import run_default_for_definition

    access_token = request.session.get("labs_oauth", {}).get("access_token")
    if not access_token:
        return JsonResponse({"error": "Not authenticated"}, status=401)

    labs_context = getattr(request, "labs_context", {}) or {}
    opportunity_id = labs_context.get("opportunity_id")
    if not opportunity_id:
        return JsonResponse({"error": "opportunity_id required in context"}, status=400)

    definition = WorkflowDataAccess(access_token=access_token, opportunity_id=opportunity_id).get_definition(
        definition_id
    )
    if definition is None:
        return JsonResponse({"error": "Workflow definition not found"}, status=404)

    try:
        result = run_default_for_definition(definition, access_token=access_token, request=request)
    except ValueError as e:
        return JsonResponse({"error": str(e)}, status=400)
    except Exception:
        logger.exception("Failed to run default for workflow %s", definition_id)
        return JsonResponse({"error": "An internal error occurred"}, status=500)

    return JsonResponse(result)


def read_active_job(request, run_id):
    """Best-effort read of a run's authoritative ``active_job`` from run state.

    A create job whose worker died mid-batch never writes a terminal status, so
    Celery reports PENDING forever — indistinguishable from a live PENDING task.
    The run's own ``active_job`` carries the real status + ``started_at``, so it is
    the source of truth on reconnect. Returns ``{}`` when the run has no active_job
    and ``None`` when there's no ``run_id`` or the read failed.
    """
    if not run_id:
        return None
    try:
        data_access = WorkflowDataAccess(request=request)
        try:
            run = data_access.get_run(int(run_id))
        finally:
            data_access.close()
        if not run:
            return None
        if declared_reads.run_refusal(request, run) is not None:
            # The sandbox reads only the jobs of runs its workflow declares.
            return None
        return (run.data.get("state", {}) or {}).get("active_job", {}) or {}
    except Exception:
        logger.warning("[JobStatus] active_job read failed for run %s", run_id, exc_info=True)
        return None


# active_job_age_seconds / JOB_STALE_SECONDS live in workflow.job_state so the
# non-view callers that must judge staleness identically (the resume path in
# audit_generation, and the stale-run sweep when it lands) can reach them
# without importing this views module. Re-exported here because this is where
# they have always been imported from.
from connect_labs.workflow.job_state import (  # noqa: E402
    JOB_STALE_SECONDS,
    active_job_age_seconds,
    job_worker_confirmed_gone,
)


def job_status_snapshot(task_id, active_job):
    """One-shot canonical progress dict for the JSON poll endpoint.

    Trusts the run's recorded ``active_job`` over Celery (whose result for a
    dead/expired task decays to PENDING), else translates live Celery meta via the
    shared ``build_task_progress``. Never blocks — the client controls cadence, so
    polling can't hang the worker the way a held SSE generator can.
    """
    from celery.result import AsyncResult

    from connect_labs.labs.analysis.sse_streaming import build_task_progress

    aj_status = (active_job or {}).get("status")
    if aj_status == "completed":
        return {"status": "completed", "message": "Complete!", "result": (active_job or {}).get("results", {}) or {}}
    if aj_status == "cancelled":
        return {"status": "cancelled", "message": "Cancelled"}
    if aj_status == "failed":
        return {
            "status": "failed",
            "message": "Failed",
            "error": (active_job or {}).get("error") or "Job did not complete",
        }
    age = active_job_age_seconds(active_job)
    # Either the job's own process is gone (a fact — see job_worker_confirmed_gone)
    # or it has been silent long enough to infer it. Reporting the first case
    # promptly is what stops the page insisting a job is running for another
    # 45 minutes after a deploy already killed it.
    stopped = aj_status == "running" and (
        job_worker_confirmed_gone(active_job) or (age is not None and age > JOB_STALE_SECONDS)
    )
    if stopped:
        return {
            "status": "failed",
            "message": "Failed",
            "error": (
                "The previous run didn't finish — the server job stopped before " "completing. Re-create to try again."
            ),
        }
    task = AsyncResult(task_id)
    info = task.info if isinstance(task.info, dict) else {}
    return build_task_progress(task.state, info)


class JobStatusAPIView(LoginRequiredMixin, View):
    """JSON status endpoint for a workflow job — the poll-first transport.

    Returns one progress snapshot per request and returns immediately. Unlike the
    SSE stream (``JobStatusStreamView``), it holds no connection and pins no worker
    thread for the job's lifetime, so N concurrent users polling their jobs scale
    fine on the small ASGI worker pool. Progress is already persisted to run state
    by the task, so a missed poll is never a correctness problem.
    """

    def get(self, request, task_id):
        run_id = request.GET.get("run_id")
        active_job = read_active_job(request, run_id)
        return JsonResponse(job_status_snapshot(task_id, active_job))


class JobStatusStreamView(LoginRequiredMixin, View):
    """
    SSE endpoint for real-time multi-stage job progress streaming.

    Opt-in, low-latency alternative to ``JobStatusAPIView`` (the default poll
    transport). Prefer polling: a held SSE generator pins a worker thread (plus a
    heartbeat producer thread) for its whole lifetime, and the ASGI web tier runs
    only ``WEB_CONCURRENCY`` workers, so concurrent streams starve each other.

    Shows stage progress: "Stage 1/2: Loading data...", "Stage 2/2: Validating 5/10"

    Results are already being saved to workflow state by the task.
    This endpoint is for live viewing - user can close and return later.
    """

    def get(self, request, task_id):
        import time
        from datetime import datetime

        from celery.result import AsyncResult

        from connect_labs.labs.analysis.sse_streaming import send_sse_event

        # A create job whose worker dies mid-batch never writes a terminal status,
        # so Celery reports PENDING forever (our tasks don't push progress meta to
        # the result backend, so a live job is ALSO PENDING — the two are
        # indistinguishable from Celery alone). Without a bound, the poll loop below
        # streams "running" eternally and the runner spins on "Reconnecting…". The
        # run-state short-circuit — the run's own active_job carries the
        # authoritative status + heartbeat — is re-checked periodically for the
        # WHOLE life of the stream, not just once before the loop: reading it only
        # up front meant a worker that died moments after the stream opened kept
        # reporting "running" off decaying Celery meta until an unrelated
        # wall-clock cap (previously a shorter, hardcoded 30 min, independent of
        # JOB_STALE_SECONDS) finally cut it off -- the same
        # divergent-duplicate-threshold bug this PR fixed for the poll transport,
        # reintroduced here. RECHECK_INTERVAL_SECONDS throttles the re-fetch (it's
        # a real API call) instead of doing it on every 0.5s tick.
        run_id = request.GET.get("run_id")
        RECHECK_INTERVAL_SECONDS = 10
        # Pure resource-safety backstop now (not a staleness judgment) -- must
        # stay comfortably above JOB_STALE_SECONDS so it never cuts off a stream
        # before the heartbeat-based check above would have already ended it.
        MAX_STREAM_SECONDS = JOB_STALE_SECONDS + 30 * 60

        def _terminal_event(active_job):
            """SSE event string if active_job reports a terminal/stale state,
            else None. Shared between the pre-loop check and periodic re-checks
            inside the loop so both apply the exact same rule."""
            aj_status = (active_job or {}).get("status")
            if aj_status == "completed":
                # The client's onComplete reloads sessions from the API, so an empty
                # results payload here is fine — it just unsticks the stream.
                return send_sse_event(
                    "Complete!", data={"status": "completed", "results": (active_job or {}).get("results", {})}
                )
            if aj_status == "cancelled":
                return send_sse_event("Cancelled", data={"status": "cancelled"})
            if aj_status == "failed":
                return send_sse_event("Failed", error=(active_job or {}).get("error") or "Job did not complete")
            age = active_job_age_seconds(active_job)
            if aj_status == "running" and age is not None and age > JOB_STALE_SECONDS:
                return send_sse_event(
                    "Failed",
                    error=(
                        "The previous run didn't finish — the server job stopped before "
                        "completing. Re-create to try again."
                    ),
                )
            return None

        def stream_progress():
            task = AsyncResult(task_id)

            # Reconnect short-circuit: trust the run's recorded outcome over Celery,
            # whose result for a dead/expired task has decayed to PENDING.
            terminal = _terminal_event(read_active_job(request, run_id))
            if terminal is not None:
                yield terminal
                return

            stream_started = datetime.now()
            last_recheck = stream_started
            while True:
                task_meta = task._get_task_meta()
                status = task_meta.get("status")

                if status == "SUCCESS":
                    yield send_sse_event(
                        "Complete!",
                        data={
                            "status": "completed",
                            "results": task.get(),
                        },
                    )
                    break
                elif status == "FAILURE":
                    error_msg = str(task.result) if task.result else "Unknown error"
                    yield send_sse_event("Failed", error=error_msg)
                    break
                elif status == "REVOKED":
                    yield send_sse_event(
                        "Cancelled",
                        data={"status": "cancelled"},
                    )
                    break
                else:
                    # A task waiting to be retried holds the exception that made it retry here, not progress.
                    meta = task_meta.get("result")
                    if not isinstance(meta, dict):
                        meta = {}

                    # Build event data with stage info
                    event_data = {
                        "status": "running",
                        "current_stage": meta.get("current_stage", 1),
                        "total_stages": meta.get("total_stages", 1),
                        "stage_name": meta.get("stage_name", "Processing"),
                        "processed": meta.get("processed", 0),
                        "total": meta.get("total", 0),
                    }

                    # Include item_result for real-time row updates
                    if meta.get("item_result"):
                        event_data["item_result"] = meta["item_result"]

                    yield send_sse_event(
                        meta.get("message", "Processing..."),
                        data=event_data,
                    )

                # Re-check the run's authoritative active_job periodically (not
                # every 0.5s tick -- it's a real API call) so a worker that dies
                # mid-stream is caught by the SAME heartbeat-based rule the poll
                # transport uses, not just at connection-open time.
                now = datetime.now()
                if (now - last_recheck).total_seconds() > RECHECK_INTERVAL_SECONDS:
                    last_recheck = now
                    terminal = _terminal_event(read_active_job(request, run_id))
                    if terminal is not None:
                        yield terminal
                        break

                # Hard backstop: a non-terminal task that outlives the max stream
                # window is treated as dead so the runner can never hang forever.
                if (datetime.now() - stream_started).total_seconds() > MAX_STREAM_SECONDS:
                    yield send_sse_event(
                        "Failed",
                        error="The run stopped responding — the server job may have ended. Re-create to try again.",
                    )
                    break

                time.sleep(0.5)  # Poll every 500ms for responsive updates

        response = StreamingHttpResponse(
            stream_progress(),
            content_type="text/event-stream",
        )
        response["Cache-Control"] = "no-cache"
        response["X-Accel-Buffering"] = "no"
        return response


@login_required
@require_POST
def cancel_job_api(request, task_id):
    """
    Cancel a running job.

    Revokes the Celery task. Partial results are preserved in workflow state.
    """
    from datetime import datetime

    from celery.result import AsyncResult

    from config import celery_app
    from connect_labs.audit.data_access import mark_audit_creation_cancelled

    try:
        data = json.loads(request.body) if request.body else {}
        run_id = data.get("run_id")

        task = AsyncResult(task_id)

        # Check if task is still running
        if task.state in ("PENDING", "STARTED", "PROGRESS", "RETRY"):
            # Revoke the task (terminate if running) -- a best-effort hard-kill
            # that only takes effect on a real distributed worker.
            celery_app.control.revoke(task_id, terminate=True, signal="SIGTERM")

            # Cooperative cancellation, keyed off THIS task_id -- the same
            # fresh, single-use id run_workflow_job threads into job_config as
            # "_task_id" (see connect_labs/workflow/tasks.py) for handlers that
            # invoke run_audit_creation via .apply() *inside* this task. Using
            # this task's own id (rather than the long-lived run_id) means a
            # later retry on the same run always gets a brand-new key -- no
            # stale flag can carry over and silently no-op it.
            mark_audit_creation_cancelled(task_id)

            # Update job state in workflow run if run_id provided
            if run_id:
                access_token = request.session.get("labs_oauth", {}).get("access_token")
                labs_context = getattr(request, "labs_context", {})
                opportunity_id = labs_context.get("opportunity_id")

                if access_token and opportunity_id:
                    data_access = WorkflowDataAccess(request=request)
                    run = data_access.get_run(int(run_id))
                    if run:
                        current_state = run.data.get("state", {})
                        current_job = current_state.get("active_job", {})
                        current_job.update(
                            {
                                "status": "cancelled",
                                "cancelled_at": datetime.now().isoformat(),
                                "cancelled_by": request.user.username if request.user else None,
                            }
                        )
                        data_access.update_run_state(int(run_id), {"active_job": current_job})
                    data_access.close()

            logger.info(f"[CancelJob] Cancelled job {task_id}")

            return JsonResponse(
                {
                    "success": True,
                    "task_id": task_id,
                    "status": "cancelled",
                }
            )
        else:
            return JsonResponse(
                {
                    "success": False,
                    "error": f"Task is not running (state: {task.state})",
                },
                status=400,
            )

    except json.JSONDecodeError:
        return JsonResponse({"error": "Invalid JSON"}, status=400)
    except Exception:
        logger.exception("Failed to cancel job %s", task_id)
        return JsonResponse({"error": "An internal error occurred"}, status=500)


@login_required
@require_GET
def open_tasks_api(request):
    """
    Return open tasks for the current opportunity, keyed by lowercase username.

    Used by render code to fetch task state independently of the background job,
    so task display works reliably regardless of Celery worker deployment state.
    """
    from connect_labs.tasks.data_access import TaskDataAccess

    try:
        task_access = TaskDataAccess(request=request)
        all_tasks = task_access.get_tasks()
        task_access.close()

        by_username: dict = {}
        for task in all_tasks:
            if task.data.get("status") == "closed":
                continue
            username = (task.data.get("username") or "").lower()
            if not username:
                continue
            created_at = ""
            for event in task.data.get("events", []):
                if event.get("event_type") == "created":
                    created_at = event.get("timestamp") or ""
                    break
            existing = by_username.get(username)
            if not existing or created_at > existing.get("triggered_at", ""):
                by_username[username] = {
                    "task_id": task.id,
                    "status": task.data.get("status", "investigating"),
                    "triggered_at": created_at,
                    "title": task.data.get("title", ""),
                }

        return JsonResponse({"open_tasks": by_username, "total_fetched": len(all_tasks)})
    except Exception:
        logger.exception("Failed to fetch open tasks for opportunity")
        return JsonResponse({"error": "An internal error occurred"}, status=500)


def _coaching_indicators(task_data: dict) -> list:
    """The indicators a coaching task was created to cover, in the order they should be worked.

    Written by the dashboard into ``extra_data`` at creation and never updated, which is the
    point: it is the one part of coaching progress the chatbot cannot influence. The bot
    reports which topics it finished; this says how many there were to finish.

    ``task.data`` is free-form JSON with no schema, so an older task has no key at all and a
    hand-edited one can hold anything. Everything unusable is dropped rather than guessed at,
    and an empty list means "we do not know what this task was for" — which a caller must be
    able to tell apart from "it covered nothing".
    """
    raw = task_data.get("coaching_indicators")
    if not isinstance(raw, list):
        return []
    out = []
    for item in raw:
        if not isinstance(item, str):
            continue
        key = item.strip()
        # Order is meaningful (worst first), so keep first-seen rather than sorting.
        if key and key not in out:
            out.append(key)
    return out


@login_required
@require_GET
def worker_tasks_api(request):
    """
    Return EVERY task for the current opportunity, grouped by lowercase username.

    The difference from ``open_tasks_api`` is the whole point of this endpoint, and it is
    not cosmetic:

      * ``open_tasks_api`` drops closed tasks and keeps only the most recent one per
        worker, so a dashboard reading it cannot show task history or a closed task's
        verdict.
      * ``view.tasksFor`` is built from ``get_tasks_for_run``, so it only ever sees the
        run currently being viewed.

    Neither can answer "every task this worker has, across every run". Tasks are stored
    per OPPORTUNITY (``TaskDataAccess.get_tasks``); only ``data.workflow_run_id`` records
    which run created one, and nothing filters reads by it. So a single opportunity-scoped
    read is both correct and cheap, and every workflow on that opportunity — the audit
    dashboard, the control room, the tasking dashboard — sees the same answer.

    Each task carries its ``review`` verdict, which lives on the task rather than in
    workflow run state precisely so it is the same verdict in every run.
    """
    from connect_labs.tasks.data_access import TaskDataAccess

    try:
        task_access = TaskDataAccess(request=request)
        all_tasks = task_access.get_tasks()
        task_access.close()

        by_username: dict = {}
        skipped = 0
        non_coaching = 0
        for task in all_tasks:
            # ONE malformed record must not cost the whole opportunity its index. task.data is
            # free-form JSON with no schema, written by several versions of this code and
            # editable by hand, so a single bad row is a question of when, not if. Before
            # this, any exception in here returned 500 for every worker -- and a dashboard
            # reading that 500 could only fall back to open-tasks/, which drops closed tasks
            # and carries no verdict, so a reviewer saw their saved verdicts simply not appear.
            try:
                username = (task.data.get("username") or "").lower()
                if not username:
                    continue

                created_at = ""
                updated_at = ""
                updated_by = ""
                last_change = ""
                session_ids = []
                # Explicitly null, a dict, a number: all legal JSON, none of them iterable as
                # a list of events. `or []` also covers the null case, which the two-argument
                # get() does NOT -- its default applies only to a MISSING key.
                events = task.data.get("events") or []
                if not isinstance(events, list):
                    events = []
                for event in events:
                    if not isinstance(event, dict):
                        continue
                    event_type = event.get("event_type")
                    stamp = event.get("timestamp") or ""
                    if event_type == "created" and not created_at:
                        created_at = stamp
                    elif event_type == "ai_session":
                        session_id = event.get("session_id")
                        if session_id and session_id not in session_ids:
                            session_ids.append(session_id)
                    # Who last CHANGED this task, and when. Only "updated" events count: a
                    # chatbot session opening, or the task being created, is activity but
                    # nobody editing the record, and reporting "changed by system" for an
                    # ai_session would be worse than reporting nothing. This deliberately
                    # matches what the dashboard derives from the per-task event log, so the
                    # two routes to the same fact cannot disagree.
                    #
                    # Timestamps are compared as strings, which is correct for ISO-8601 and
                    # avoids parsing a field that several versions of this code have written
                    # in slightly different shapes.
                    if event_type == "updated" and stamp >= updated_at:
                        updated_at = stamp
                        updated_by = event.get("actor") or ""
                        last_change = event.get("description") or ""
            except Exception:
                # By id, so the offending record can be found and repaired rather than counted.
                logger.exception(
                    "Skipping malformed task %s while building the worker index",
                    getattr(task, "id", "?"),
                )
                skipped += 1
                continue

            indicators = _coaching_indicators(task.data)
            # A coaching task is one THIS dashboard made. Everything else -- tasks from the
            # Tasks app, from older features -- is returned anyway and labelled, never
            # dropped: a task that vanishes with no explanation is worse than one shown in
            # the wrong place, and the client needs the count to say what it set aside.
            is_coaching = bool(task.data.get("source") == "kmc_audit_dashboard" or indicators)
            if not is_coaching:
                non_coaching += 1

            by_username.setdefault(username, []).append(
                {
                    "task_id": task.id,
                    "status": task.data.get("status", "investigating"),
                    "title": task.data.get("title", ""),
                    "created_at": created_at,
                    "updated_at": updated_at,
                    "updated_by": updated_by,
                    "last_change": last_change,
                    "review": task.data.get("review"),
                    "session_ids": session_ids,
                    "workflow_run_id": task.data.get("workflow_run_id"),
                    # From task.data, like every other field here. Reading the attribute
                    # off the record wrapper was the one value in this dict that was not
                    # plain JSON, and create_task writes opportunity_id into data anyway.
                    "opportunity_id": task.data.get("opportunity_id"),
                    "coaching": is_coaching,
                    # What the dashboard asked the chatbot to cover, written at creation and
                    # never touched afterwards. This is the DENOMINATOR for coaching progress:
                    # the chatbot reports which topics it finished, but it cannot change how
                    # many there were, so a conversation that closes early can be recognised
                    # rather than taken at its word.
                    "coaching_indicators": indicators,
                }
            )

        # Newest first, by task id. Creation timestamps are only present when a "created"
        # event was recorded, so sorting on them would put undated tasks in an arbitrary
        # place; ids are monotonic and always there.
        for tasks in by_username.values():
            tasks.sort(key=lambda t: t["task_id"], reverse=True)

        # `skipped` is reported rather than swallowed: a caller that sees tasks AND a
        # non-zero count knows the answer is incomplete, which is a different thing from an
        # opportunity that genuinely has none.
        return JsonResponse(
            {
                "tasks": by_username,
                "total_fetched": len(all_tasks),
                "skipped": skipped,
                "non_coaching": non_coaching,
            }
        )
    except Exception:
        logger.exception("Failed to fetch worker tasks for opportunity")
        return JsonResponse({"error": "An internal error occurred"}, status=500)


#: What the coaching bot itself reports about a conversation, as opposed to the reviewer's
#: verdict on it. The bot advances this; Labs only reads it.
#:
#: Ordered, and that order is load-bearing: the dashboard shows the FURTHEST state reached,
#: so a stale value can never appear to move a conversation backwards.
CHATBOT_STATUS_ORDER = ["not_started", "initiated", "in_progress", "completed"]


@login_required
@require_GET
def chatbot_status_api(request):
    """
    The coaching bot's own status per field worker, for one chatbot.

    Read from PARTICIPANT data, not from sessions. `update-user-data` in an OCS prompt, and
    `set_participant_data` in a Python node, both write there — and OCS keys participant data
    by (participant, experiment), so this is the only place that answers "what does THIS bot
    think about this worker". Session state is a mirror the bot has to maintain by hand; the
    participant record is the thing being mirrored.

    One HTTP call for the whole cohort. The obvious alternative, fetching each worker's
    session, is a round trip per row and reads the mirror rather than the original.

    Requires the caller's OCS OAuth. Without it the dashboard should show nothing rather than
    a wrong value, so an unauthorised caller gets `ocs_auth_required` and no data.
    """
    from connect_labs.labs.integrations.ocs.api_client import OCSAPIError, OCSDataAccess

    experiment_id = (request.GET.get("experiment") or "").strip()
    if not experiment_id:
        return JsonResponse({"error": "experiment is required"}, status=400)

    client = None
    try:
        client = OCSDataAccess(request=request)
        if not client.check_token_valid():
            return JsonResponse(
                {
                    "ocs_auth_required": True,
                    "statuses": {},
                    "topics_done": {},
                    "login_url": "/labs/ocs/initiate/",
                }
            )

        by_username: dict = {}
        done_by_username: dict = {}
        for participant in client.list_participants(experiment_id):
            identifier = (participant.get("identifier") or "").lower()
            if not identifier:
                continue
            # The filter already narrows `data` to this chatbot, but a participant who has
            # talked to several still carries one entry each on some responses; match on the
            # id rather than trusting position.
            for entry in participant.get("data") or []:
                if experiment_id not in (str(entry.get("chatbot_id") or ""), ""):
                    continue
                entry_data = entry.get("data") or {}

                # Which topics the bot says it has finished. Separate from the status because
                # they answer different questions: the status is how far the CONVERSATION got,
                # this is how much of the WORK is done. A bot that closes after one topic of
                # three reports completed and one entry here, and the caller can see the gap.
                for topic in _chatbot_topics_done(entry_data):
                    seen = done_by_username.setdefault(identifier, [])
                    if topic not in seen:
                        seen.append(topic)

                status = (entry_data.get("chatbot_task_status") or "").strip()
                if not status:
                    continue
                prior = by_username.get(identifier)
                # Keep the furthest state reached. Two entries for one worker should not
                # happen, but if they do, moving a conversation backwards is the worse error.
                if prior is None or _chatbot_status_rank(status) > _chatbot_status_rank(prior):
                    by_username[identifier] = status

        return JsonResponse({"statuses": by_username, "topics_done": done_by_username, "experiment": experiment_id})
    except OCSAPIError as e:
        logger.warning("OCS refused the participant read for %s: %s", experiment_id, e)
        return JsonResponse(
            {"error": "Open Chat Studio could not be read.", "statuses": {}, "topics_done": {}},
            status=502,
        )
    except Exception:
        logger.exception("Failed to fetch chatbot status for experiment %s", experiment_id)
        return JsonResponse({"error": "An internal error occurred"}, status=500)
    finally:
        if client is not None:
            try:
                client.close()
            except Exception:
                pass


def _chatbot_status_rank(value: str) -> int:
    """Position in CHATBOT_STATUS_ORDER, or -1 for anything the bot invented."""
    try:
        return CHATBOT_STATUS_ORDER.index(value)
    except ValueError:
        return -1


def _chatbot_topics_done(entry_data: dict) -> list:
    """Topics the chatbot says it has finished for this worker, in the order it finished them.

    Written by the OCS pipeline with ``append_to_participant_data_key``, so the natural shape
    is a list that only ever grows — a later turn cannot erase what an earlier one recorded.

    Two tolerances, both deliberate:

    * a single string is accepted as a one-item list, because a Python node written with
      ``set_participant_data_key`` instead of the append helper produces exactly that, and
      silently reading it as zero topics would understate real progress;
    * anything else — a dict, a number, a nested list — is dropped rather than coerced.

    Nothing here validates the topic names. The dashboard compares them against the list it
    wrote on the task itself, so a name this endpoint has never heard of should reach the
    reader intact and be visible as unmatched, not be quietly filtered out here.
    """
    raw = entry_data.get("chatbot_topics_done")
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list):
        return []
    out = []
    for item in raw:
        if not isinstance(item, str):
            continue
        topic = item.strip()
        if topic and topic not in out:
            out.append(topic)
    return out


@login_required
@require_GET
def prev_categories_api(request):
    """
    Return worker_results from the most recent run (any workflow version) that
    has at least one category assigned for this opportunity.

    Scoped by opportunity via labs_context — intentionally ignores definition_id
    so categories from prior workflow versions are visible.
    """
    try:
        wf_access = WorkflowDataAccess(request=request)
        runs = declared_reads.filter_runs(request, wf_access.list_runs())
        wf_access.close()

        candidates = [r for r in runs if r.is_completed and (r.data.get("state") or {}).get("worker_results")]
        if not candidates:
            return JsonResponse({"prev_categories": {}, "source_run_id": None})

        candidates.sort(key=lambda r: r.data.get("created_at") or "", reverse=True)
        best = candidates[0]
        worker_results = (best.data.get("state") or {}).get("worker_results") or {}
        return JsonResponse({"prev_categories": worker_results, "source_run_id": best.id})
    except Exception:
        logger.exception("Failed to fetch prev categories for opportunity")
        return JsonResponse({"error": "An internal error occurred"}, status=500)


@login_required
def run_category_history_api(request):
    """
    Return completed runs with category distributions for the improvement-over-time
    chart. Each entry has completed_at + per-category counts so the frontend can
    build a step-constant stacked bar per month.
    """
    try:
        wf_access = WorkflowDataAccess(request=request)
        runs = declared_reads.filter_runs(request, wf_access.list_runs())
        wf_access.close()

        # Only include completed runs — in-progress runs may have partial/test categories
        # that shouldn't appear in the historical chart.
        # Older completed runs may lack completed_at; fall back to created_at so they
        # still get a date rather than being sorted to the front.
        def _run_date(r):
            return r.completed_at or r.data.get("created_at") or ""

        candidates = [r for r in runs if r.is_completed and (r.data.get("state") or {}).get("worker_results")]
        result = []
        for run in sorted(candidates, key=_run_date):
            wr = (run.data.get("state") or {}).get("worker_results") or {}
            if not wr:
                continue
            dist = {"eligible_for_renewal": 0, "requires_improvement": 0, "suspended": 0}
            for entry in wr.values():
                cat = entry.get("result") if isinstance(entry, dict) else str(entry or "")
                if cat == "probation":
                    cat = "requires_improvement"
                if cat in dist:
                    dist[cat] += 1
            result.append(
                {
                    "id": run.id,
                    "completed_at": _run_date(run),
                    "dist": dist,
                    "total": len(wr),
                }
            )

        return JsonResponse({"runs": result})
    except Exception:
        logger.exception("Failed to fetch run category history")
        return JsonResponse({"error": "An internal error occurred"}, status=500)


@login_required
@require_GET
def flw_audit_report_history_api(request):
    """
    Return every completed run's flw_audit_report snapshot for a given
    source workflow definition (see flw_weekly_audit_report's run_default),
    flattened into one entry per opportunity per week, for the trend
    dashboard (flw_audit_trend_dashboard) to chart.

    ?definition_id=<id> selects the source workflow (the weekly-report
    generator, not this dashboard's own definition). Scoped via
    request.labs_context same as any other page — WorkflowDataAccess.list_runs
    already fans out across a program-owned definition's own member
    opportunities, so this correctly picks up per-opportunity runs regardless
    of whether the current page is opened at the program or opportunity level.
    """
    definition_id = request.GET.get("definition_id")
    if not definition_id:
        return JsonResponse({"error": "definition_id is required"}, status=400)
    try:
        definition_id = int(definition_id)
    except (TypeError, ValueError):
        return JsonResponse({"error": "definition_id must be an integer"}, status=400)
    no = declared_reads.refusal(request, definition_id)
    if no is not None:
        return no

    try:
        wf_access = WorkflowDataAccess(request=request)
        runs = wf_access.list_runs(definition_id=definition_id)
        wf_access.close()

        weeks = []
        for run in runs:
            if not run.is_completed:
                continue
            report = ((run.data.get("snapshot") or {}).get("state") or {}).get("flw_audit_report")
            if not report:
                continue
            weeks.append(
                {
                    "run_id": run.id,
                    "opportunity_id": run.opportunity_id,
                    "period_start": report.get("period_start"),
                    "period_end": report.get("period_end"),
                    "generated_at": report.get("generated_at"),
                    "flws": report.get("flws") or [],
                }
            )

        weeks.sort(key=lambda w: (w["period_start"] or "", w["opportunity_id"] or 0))
        return JsonResponse({"weeks": weeks})
    except Exception:
        logger.exception("Failed to fetch flw_audit_report history for definition %s", definition_id)
        return JsonResponse({"error": "An internal error occurred"}, status=500)


@login_required
@require_GET
def flw_daily_indicator_history_api(request):
    """
    Return every completed run's flw_daily_indicators snapshot for a given
    source workflow definition (see flw_daily_indicator_report's run_default),
    flattened into one entry per opportunity per day, for the daily indicator
    table (flw_daily_indicator_table) to build its 14-day grid.

    ?definition_id=<id> selects the source workflow (the daily-report
    generator, not the table's own definition). Same scoping/fan-out pattern
    as flw_audit_report_history_api above -- this is its daily-granularity
    sibling, not a generalization of it (state key and shape both differ).
    """
    definition_id = request.GET.get("definition_id")
    if not definition_id:
        return JsonResponse({"error": "definition_id is required"}, status=400)
    try:
        definition_id = int(definition_id)
    except (TypeError, ValueError):
        return JsonResponse({"error": "definition_id must be an integer"}, status=400)
    no = declared_reads.refusal(request, definition_id)
    if no is not None:
        return no

    try:
        wf_access = WorkflowDataAccess(request=request)
        runs = wf_access.list_runs(definition_id=definition_id)
        wf_access.close()

        days = []
        for run in runs:
            if not run.is_completed:
                continue
            report = ((run.data.get("snapshot") or {}).get("state") or {}).get("flw_daily_indicators")
            if not report:
                continue
            days.append(
                {
                    "run_id": run.id,
                    "opportunity_id": run.opportunity_id,
                    "date": report.get("date"),
                    "generated_at": report.get("generated_at"),
                    "flws": report.get("flws") or [],
                }
            )

        days.sort(key=lambda d: (d["date"] or "", d["opportunity_id"] or 0))
        return JsonResponse({"days": days})
    except Exception:
        logger.exception("Failed to fetch flw_daily_indicators history for definition %s", definition_id)
        return JsonResponse({"error": "An internal error occurred"}, status=500)


@login_required
@require_GET
def flw_daily_summary_history_api(request):
    """
    Return every completed run's flw_daily_summary snapshot for a given
    source workflow definition (see flw_daily_summary_report's run_default),
    flattened into one entry per opportunity per day, for the FLW day-by-day
    report (Program 217) to build its 14-day grid.

    ?definition_id=<id> selects the source workflow (the daily-report
    generator, not the grid's own definition). Same scoping/fan-out pattern
    as flw_daily_indicator_history_api above -- this is its Program-217
    sibling, not a generalization of it (state key differs: flw_daily_summary,
    not flw_daily_indicators).
    """
    definition_id = request.GET.get("definition_id")
    if not definition_id:
        return JsonResponse({"error": "definition_id is required"}, status=400)
    try:
        definition_id = int(definition_id)
    except (TypeError, ValueError):
        return JsonResponse({"error": "definition_id must be an integer"}, status=400)
    no = declared_reads.refusal(request, definition_id)
    if no is not None:
        return no

    try:
        wf_access = WorkflowDataAccess(request=request)
        runs = wf_access.list_runs(definition_id=definition_id)
        wf_access.close()

        days = []
        for run in runs:
            if not run.is_completed:
                continue
            report = ((run.data.get("snapshot") or {}).get("state") or {}).get("flw_daily_summary")
            if not report:
                continue
            days.append(
                {
                    "run_id": run.id,
                    "opportunity_id": run.opportunity_id,
                    "date": report.get("date"),
                    "generated_at": report.get("generated_at"),
                    "flws": report.get("flws") or [],
                }
            )

        days.sort(key=lambda d: (d["date"] or "", d["opportunity_id"] or 0))
        return JsonResponse({"days": days})
    except Exception:
        logger.exception("Failed to fetch flw_daily_summary history for definition %s", definition_id)
        return JsonResponse({"error": "An internal error occurred"}, status=500)


@login_required
def open_run_state_api(request):
    """
    Return merged worker_results and audit_statuses across all open (in-progress
    or completed) runs for this opportunity, sorted oldest-first so newer runs
    overwrite older ones per FLW. Used by V5 to pre-populate Category, Notes,
    and Audit Status from whatever run last touched each FLW.
    """
    try:
        wf_access = WorkflowDataAccess(request=request)
        runs = declared_reads.filter_runs(request, wf_access.list_runs())
        wf_access.close()

        runs_with_data = [r for r in runs if (r.data.get("state") or {}).get("worker_results")]
        if not runs_with_data:
            return JsonResponse({"worker_results": {}, "audit_statuses": {}})

        runs_with_data.sort(key=lambda r: r.data.get("created_at") or "")

        merged_worker_results = {}
        merged_audit_statuses = {}
        for run in runs_with_data:
            state = run.data.get("state") or {}
            for username, entry in (state.get("worker_results") or {}).items():
                merged_worker_results[username] = entry
            for username, entry in (state.get("audit_statuses") or {}).items():
                merged_audit_statuses[username] = entry

        return JsonResponse({"worker_results": merged_worker_results, "audit_statuses": merged_audit_statuses})
    except Exception:
        logger.exception("Failed to fetch open run state for opportunity")
        return JsonResponse({"error": "An internal error occurred"}, status=500)


class PipelineDataStreamView(BaseSSEStreamView):
    """`get_pipeline_data_api`'s answer as events, for renders that open this route.

    The run page polls now. Forked live copies and a few templates still open this
    (`streamPipelineData`). It does no work: it waits on the same read, says what the
    fill says, and sends the same payload, so a cold open costs a sleeping thread rather
    than a CPU.

    Heartbeats (BaseSSEStreamView) keep the connection alive through the wait.
    """

    def stream_data(self, request) -> Generator[str]:
        """The stream, bracketed by ``pipeline_stream`` telemetry (#1575): a start line,
        a step line per pipeline read, an end line in ``finally``."""
        from connect_labs.utils.request_telemetry import StreamTrace

        trace = StreamTrace("pipeline_stream", definition_id=_coerce_int(self.kwargs.get("definition_id")))
        try:
            yield from self._stream_pipeline_data(request, trace)
        except BaseException as exc:
            trace.outcome = "error" if isinstance(exc, Exception) else "closed"
            raise
        finally:
            trace.end()

    def _stream_pipeline_data(self, request, trace) -> Generator[str]:
        from connect_labs.labs.analysis.sse_streaming import send_sse_event

        definition_id = self.kwargs.get("definition_id")
        try:
            # Before any work: flushes the headers, so the EventSource opens at once.
            yield send_sse_event("Loading workflow configuration...")
            answer = yield from _relay_while_warming(
                lambda: read_pipeline_data(request, definition_id, on_read=trace.step)
            )
            if answer.error:
                yield send_sse_event("Error", error=answer.error, data=answer.details or None)
                return
            if not answer.data:
                yield send_sse_event("No pipelines", data={"pipelines": {}})
                return
            total = sum(len(p.get("rows", [])) for p in answer.data.values())
            yield send_sse_event(f"Loaded {total} records", data={"pipelines": answer.data})
        except Exception:
            logger.exception("[PipelineStream] Error")
            yield send_sse_event("Error", error="An internal error occurred")


@login_required
@require_POST
def delete_run_api(request, run_id):
    """Delete one saved workflow run, for the Delete control on the workflow list's run row.

    The same permission as editing the workflow: the run is read and deleted with the person's own
    Connect token, so the LabsRecord ACL decides (a run they cannot reach is "not found"). The work
    itself is ``run_delete.delete_saved_run``, shared with the ``workflow_run_delete`` MCP tool:
    stop a running job, delete the run and its audit sessions, end its public links.
    """
    from connect_labs.workflow.data_access import RunKept
    from connect_labs.workflow.run_delete import delete_saved_run

    data_access = None
    try:
        access_token = request.session.get("labs_oauth", {}).get("access_token")
        if not access_token:
            return JsonResponse({"error": "Not authenticated"}, status=401)

        data_access = WorkflowDataAccess(request=request)
        run = data_access.get_run(run_id)

        if not run:
            return JsonResponse({"error": "Run not found"}, status=404)

        result = delete_saved_run(
            data_access,
            run,
            user=request.user,
            delete_linked=True,
            even_if_kept=request.GET.get("even_if_kept") == "1",
        )

        return JsonResponse(
            {
                "success": True,
                "run_id": run_id,
                "deleted": True,
                "deleted_counts": result["counts"],
                "job_cancelled": result["cancelled_job_id"] is not None,
                "cancelled_job_id": result["cancelled_job_id"],
            }
        )

    except RunKept as e:
        return JsonResponse({"error": str(e), "kept": True}, status=409)
    except Exception:
        logger.exception("[DeleteRun] Failed to delete run %s", run_id)
        return JsonResponse({"error": "An internal error occurred"}, status=500)
    finally:
        if data_access:
            try:
                data_access.close()
            except Exception:
                pass


# =============================================================================
# Image Proxy and Visit Images API
# =============================================================================


class WorkflowImageProxyView(LoginRequiredMixin, View):
    """Serve visit images from Connect production API for workflow templates."""

    def get(self, request, opp_id, blob_id):
        try:
            labs_oauth = request.session.get("labs_oauth", {})
            access_token = labs_oauth.get("access_token")
            if not access_token:
                return HttpResponse("Unauthorized", status=401)

            production_url = settings.CONNECT_PRODUCTION_URL.rstrip("/")
            with httpx.Client(
                headers={"Authorization": f"Bearer {access_token}"},
                timeout=30.0,
            ) as client:
                resp = client.get(
                    f"{production_url}/export/opportunity/{opp_id}/image/",
                    params={"blob_id": blob_id},
                )
                resp.raise_for_status()

            response = HttpResponse(resp.content, content_type="image/jpeg")
            response["Content-Disposition"] = f'inline; filename="{blob_id}.jpg"'  # noqa: E702
            response["Cache-Control"] = "public, max-age=86400"
            return response
        except Exception as e:
            logger.error(f"Workflow image fetch failed: blob_id={blob_id}, opp_id={opp_id}: {e}")
            return HttpResponse("Image not found", status=404)


@login_required
@require_GET
def visit_images_api(request, opp_id):
    """Return image metadata for visits, keyed by visit_id.

    Query params:
        visit_ids: comma-separated visit IDs
    """
    visit_ids_raw = request.GET.get("visit_ids", "")
    if not visit_ids_raw:
        return JsonResponse({"error": "visit_ids required"}, status=400)

    try:
        visit_ids = [int(v.strip()) for v in visit_ids_raw.split(",") if v.strip()]
    except ValueError:
        return JsonResponse({"error": "Invalid visit_ids"}, status=400)

    if len(visit_ids) > 100:
        return JsonResponse({"error": "Max 100 visit IDs"}, status=400)

    try:
        labs_oauth = request.session.get("labs_oauth", {})
        access_token = labs_oauth.get("access_token")
        if not access_token:
            return JsonResponse({"error": "Unauthorized"}, status=401)

        from connect_labs.labs.analysis.pipeline import AnalysisPipeline

        pipeline = AnalysisPipeline(request=request)
        visit_dicts = pipeline.fetch_raw_visits(
            opportunity_id=opp_id,
            filter_visit_ids=set(visit_ids),
            include_images=True,
        )

        from connect_labs.audit.analysis_config import extract_images_with_question_ids

        result = {}
        for visit_dict in visit_dicts:
            vid = str(visit_dict.get("id", ""))
            images = extract_images_with_question_ids(visit_dict)
            if images:
                result[vid] = images

        return JsonResponse({"visit_images": result})
    except Exception:
        logger.exception("Visit images fetch failed: opp_id=%s", opp_id)
        return JsonResponse({"error": "An internal error occurred"}, status=500)


class UpdateOpportunityIdsView(LoginRequiredMixin, View):
    """API endpoint to replace the opportunity_ids list on a workflow definition.

    POST JSON body: {"opportunity_ids": [int, ...]}
    All IDs are validated against the user's accessible opportunities.
    """

    def post(self, request, definition_id):
        from connect_labs.labs.context import get_org_data

        try:
            body = json.loads(request.body or b"{}")
        except json.JSONDecodeError:
            return JsonResponse({"error": "Invalid JSON"}, status=400)

        raw = body.get("opportunity_ids", [])
        if not isinstance(raw, list):
            return JsonResponse({"error": "opportunity_ids must be a list"}, status=400)

        try:
            opportunity_ids = [int(x) for x in raw]
        except (TypeError, ValueError):
            return JsonResponse({"error": "Invalid opportunity_ids"}, status=400)

        if not opportunity_ids:
            return JsonResponse(
                {"error": "opportunity_ids must contain at least one opportunity"},
                status=400,
            )

        # Validate against user's accessible opportunities
        user_opp_ids = {
            int(o["id"]) for o in (get_org_data(request) or {}).get("opportunities", []) if o.get("id") is not None
        }
        unauthorized = [oid for oid in opportunity_ids if oid not in user_opp_ids]
        if unauthorized:
            return JsonResponse(
                {"error": f"Not authorized for opportunities: {unauthorized}"},
                status=403,
            )

        data_access = WorkflowDataAccess(request=request)
        try:
            existing = data_access.get_definition(definition_id)
            if not existing:
                return JsonResponse({"error": "Workflow not found"}, status=404)
            if not existing.multi_opp:
                return JsonResponse(
                    {"error": "Workflow is not multi-opp"},
                    status=400,
                )

            result = data_access.update_opportunity_ids(definition_id, opportunity_ids)
            if not result:
                return JsonResponse({"error": "Workflow not found"}, status=404)
            return JsonResponse(
                {
                    "success": True,
                    "definition_id": definition_id,
                    "opportunity_ids": opportunity_ids,
                }
            )
        except Exception:
            logger.exception("Failed to update opportunity_ids for %s", definition_id)
            return JsonResponse({"error": "An internal error occurred"}, status=500)
        finally:
            data_access.close()


class UpdateAuditBatchConfigView(LoginRequiredMixin, View):
    """API endpoint for a Weekly Dual-Track Audit workflow to self-service its
    pinned per-opp image paths and track display names — the in-app
    replacement for hand-editing config.audit_batch.per_opp via the
    workflow_update_definition MCP tool.

    POST JSON body: {"track_a_name": str, "track_b_name": str,
    "per_opp": {"<opp_id>": {"muac_image_paths": [...], "rest_image_paths": [...]}}}
    All keys are optional; only provided keys are updated. per_opp opp ids are
    validated against the user's accessible opportunities.
    """

    def post(self, request, definition_id):
        try:
            body = json.loads(request.body or b"{}")
        except json.JSONDecodeError:
            return JsonResponse({"error": "Invalid JSON"}, status=400)

        per_opp = body.get("per_opp")
        if per_opp is not None:
            if not isinstance(per_opp, dict):
                return JsonResponse({"error": "per_opp must be an object"}, status=400)
            try:
                opp_id_keys = [int(k) for k in per_opp]
            except (TypeError, ValueError):
                return JsonResponse({"error": "per_opp keys must be opportunity ids"}, status=400)
            for key, cfg in per_opp.items():
                if not isinstance(cfg, dict):
                    return JsonResponse({"error": f"per_opp[{key}] must be an object"}, status=400)
                for paths_key in ("muac_image_paths", "rest_image_paths"):
                    if paths_key in cfg and not isinstance(cfg[paths_key], list):
                        return JsonResponse({"error": f"per_opp[{key}].{paths_key} must be a list"}, status=400)
                if "classifiers" in cfg:
                    classifiers = cfg["classifiers"]
                    if not isinstance(classifiers, dict):
                        return JsonResponse({"error": f"per_opp[{key}].classifiers must be an object"}, status=400)
                    for path, keys in classifiers.items():
                        if not isinstance(keys, list) or not all(isinstance(k, str) for k in keys):
                            return JsonResponse(
                                {"error": f"per_opp[{key}].classifiers[{path}] must be a list of strings"},
                                status=400,
                            )
                        unknown = set(keys) - CLASSIFIER_KEYS
                        if unknown:
                            return JsonResponse(
                                {
                                    "error": f"per_opp[{key}].classifiers[{path}] has unknown classifier(s): "
                                    f"{sorted(unknown)}"
                                },
                                status=400,
                            )

            user_opp_ids = {
                int(o["id"]) for o in (get_org_data(request) or {}).get("opportunities", []) if o.get("id") is not None
            }
            unauthorized = [oid for oid in opp_id_keys if oid not in user_opp_ids]
            if unauthorized:
                return JsonResponse(
                    {"error": f"Not authorized for opportunities: {unauthorized}"},
                    status=403,
                )

        data_access = WorkflowDataAccess(request=request)
        try:
            definition = data_access.get_definition(definition_id)
            if not definition:
                return JsonResponse({"error": "Workflow not found"}, status=404)

            new_def_data = dict(definition.data)
            new_config = dict(new_def_data.get("config") or {})
            audit_batch = dict(new_config.get("audit_batch") or {})

            if "track_a_name" in body:
                track_a = dict(audit_batch.get("track_a") or {})
                track_a["name"] = body["track_a_name"]
                audit_batch["track_a"] = track_a
            if "track_b_name" in body:
                track_b = dict(audit_batch.get("track_b") or {})
                track_b["name"] = body["track_b_name"]
                audit_batch["track_b"] = track_b
            if per_opp is not None:
                existing_per_opp = dict(audit_batch.get("per_opp") or {})
                # Merge each opp's entry key by key, not wholesale: the render only
                # ever sends the keys it edits (paths + classifiers), so replacing the
                # entry dropped anything else set on it -- a hand-set
                # muac_reading_field was wiped by the next Save or auto-save.
                for key, cfg in per_opp.items():
                    existing_per_opp[key] = {**(existing_per_opp.get(key) or {}), **cfg}
                audit_batch["per_opp"] = existing_per_opp

            new_config["audit_batch"] = audit_batch
            new_def_data["config"] = new_config

            updated = data_access.update_definition(definition_id, new_def_data)
            if not updated:
                return JsonResponse({"error": "Workflow not found"}, status=404)
            return JsonResponse(
                {"success": True, "audit_batch": updated.data.get("config", {}).get("audit_batch", {})}
            )
        except Exception:
            logger.exception("Failed to update audit_batch config for %s", definition_id)
            return JsonResponse({"error": "An internal error occurred"}, status=500)
        finally:
            data_access.close()


class UpdateAgentConfigView(LoginRequiredMixin, View):
    """The run page's "Agent" box: whether this workflow offers an embedded agent, which
    one (from those Labs Admin shows), and the author's
    brief for it --
    ``config.agent`` (workflow/agent_sharing.py), in place of hand-editing it through
    ``workflow_update_definition``. Saved as the person, under the workflow's own
    LabsRecord ACL, like every definition write.

    POST JSON body: {"share": bool, "agent": <a slug labs shows>, "brief": str}.
    """

    def post(self, request, definition_id):
        from connect_labs.labs import canopy_settings
        from connect_labs.workflow.agent_sharing import clean_agent_config

        try:
            body = json.loads(request.body or b"{}")
        except json.JSONDecodeError:
            return JsonResponse({"error": "Invalid JSON"}, status=400)
        if not isinstance(body, dict):
            return JsonResponse({"error": "Expected an object"}, status=400)
        try:
            wanted = clean_agent_config(
                share=body.get("share"),
                agent=body.get("agent") or canopy_settings.current().default_agent,
                brief=body.get("brief", ""),
                offered=canopy_settings.current().offered,
            )
        except ValueError as e:
            return JsonResponse({"error": str(e)}, status=400)

        data_access = WorkflowDataAccess(request=request)
        try:
            definition = data_access.get_definition(definition_id)
            if not definition:
                return JsonResponse({"error": "Workflow not found"}, status=404)
            refused = _page_write_refused(request, definition)
            if refused is not None:
                return refused
            new_def_data = dict(definition.data)
            new_config = dict(new_def_data.get("config") or {})
            # Merged, not replaced: any other key set on config.agent survives a Save.
            new_config["agent"] = {**(new_config.get("agent") or {}), **wanted.as_config()}
            new_def_data["config"] = new_config
            updated = data_access.update_definition(definition_id, new_def_data)
            if not updated:
                return JsonResponse({"error": "Workflow not found"}, status=404)
            return JsonResponse({"success": True, "agent": wanted.as_config()})
        except Exception:
            logger.exception("Failed to update the agent config for %s", definition_id)
            return JsonResponse({"error": "An internal error occurred"}, status=500)
        finally:
            data_access.close()
