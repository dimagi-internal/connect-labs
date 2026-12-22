"""
Data Access Layer for Workflows and Pipelines.

This layer uses LabsRecordAPIClient to interact with production LabsRecord API.
It handles:
1. Managing workflow definitions, render code, instances, and chat history
2. Managing pipeline definitions, render code, and chat history
3. Fetching pipeline data for workflows that reference pipelines as sources
4. Sharing workflows and pipelines (making them available to others)
5. Fetching worker data dynamically from Connect OAuth APIs

This is a pure API client with no local database storage.
"""

import logging
from datetime import datetime, timezone

import httpx
from django.conf import settings
from django.http import HttpRequest

from connect_labs.labs.integrations.connect.api_client import LabsAPIError, LabsRecordAPIClient
from connect_labs.labs.models import LocalLabsRecord
from connect_labs.workflow.run_snapshot_store import stored_form
from connect_labs.workflow.template_workflows import (
    apply_to_record,
    apply_to_records,
    forget_template_reads,
    strip_inherited,
)

logger = logging.getLogger(__name__)


def _format_pipeline_date(d):
    """Serialize a pipeline row's date/datetime field for JSON.

    This is the cached/snapshot path's historical behaviour. The live SSE path
    had its own copy that returned a non-date value *unchanged* instead of
    `str(d) if d else None`; unifying on this one is deliberate — the snapshot
    is the reference shape. The only reachable difference is a falsy-but-not-
    None `VisitRow.visit_date` (the SQL backend passes a non-`date` straight
    through, `backends/sql/backend.py`), where the live payload now emits
    `null` where it used to emit `""`.
    """
    if d and hasattr(d, "isoformat"):
        return d.isoformat()
    return str(d) if d else None


def serialize_pipeline_row(row, extra: dict | None = None) -> dict:
    """Canonical JSON shape for ONE pipeline result row.

    This is the single producer of pipeline row dicts. Every payload path goes
    through it so their key sets cannot drift apart:

      * the cached/snapshot reads (`_serialize_pipeline_rows` below), which feed
        a completed run's `instance.snapshot.pipelines.<alias>.rows`,
      * the live SSE stream (`PipelineDataStreamView.stream_data`), which feeds
        an `in_progress` run's dashboard, and
      * the MCP `pipeline_preview` tool (`connect_labs/mcp/tools/pipelines.py`),
        which is what an author checks a pipeline with before wiring a
        dashboard to it.

    They *did* drift. The SSE view hand-rolled its own row dict that omitted
    `status` and `flagged` — the two fields `VisitRow` carries and `FLWRow`
    does not (`connect_labs/labs/analysis/models.py`) — so a `visit_level`
    pipeline read live returned 276 rows with no review outcome on any of
    them. Because ace#1162 requires the one dashboard that shows a reviewer
    *taking* a decision to be left `in_progress` (completing a run makes the
    page read-only), the review dashboard was precisely the one reading the
    payload missing the review outcome: it rendered `0 flagged` / `0 rejected`
    over a dataset with 14 flagged and 6 rejected visits, with no error.
    See ace#1657.

    `extra` is merged *last*, so a framework-supplied value wins over a pipeline
    field of the same name. This is the one point on which the three producers
    used to disagree, and #1306 settled it:

    `chc_audit_history` declares a pipeline field literally named
    `opportunity_id` (path `audit_report.opportunity`), while
    `get_pipeline_data` and `get_cached_pipeline_data` stamped
    `{**row, "opportunity_id": opp_id}` *after* their merge. So the framework
    value won from cache and snapshot, and the pipeline field won live — the
    same failure shape as ace#1657, one field over.

    Framework-wins is the correct side of that disagreement, not merely the
    majority one. Upstream, `AuditReportDataView.get_queryset` filters audit
    reports to the opportunity named in the URL and serializes that FK as its
    pk, so on the prod path `audit_report.opportunity` and the iterating
    `opp_id` are equal by construction and the choice is free. Where they
    *can* differ — a fixture-backed synthetic opp whose rows carry a source
    opp id — the framework value is the one that keeps a multi-opp dashboard
    self-consistent: `chc_audit_history`'s `audit_entries` schema declares no
    `opportunity_id` at all, so its entries always carry the framework tag,
    and its reports-to-entries join only works if the reports do too.

    The practical consequence for template authors: a pipeline field named
    after a framework-supplied key can no longer shadow it. Name such a field
    something else (`source_opportunity_id`) if you need both.
    """
    row_dict = {
        "id": getattr(row, "id", None),
        "username": getattr(row, "username", None),
        "visit_date": _format_pipeline_date(getattr(row, "visit_date", None)),
        "total_visits": getattr(row, "total_visits", 0),
        "approved_visits": getattr(row, "approved_visits", 0),
        "pending_visits": getattr(row, "pending_visits", 0),
        "rejected_visits": getattr(row, "rejected_visits", 0),
        "flagged_visits": getattr(row, "flagged_visits", 0),
        "first_visit_date": _format_pipeline_date(getattr(row, "first_visit_date", None)),
        "last_visit_date": _format_pipeline_date(getattr(row, "last_visit_date", None)),
        "entity_id": getattr(row, "entity_id", None),
        "entity_name": getattr(row, "entity_name", None),
        "status": getattr(row, "status", None),
        "flagged": getattr(row, "flagged", None),
    }
    custom = getattr(row, "custom_fields", None) or getattr(row, "computed", None)
    if custom:
        row_dict.update(custom)
    # Last, so the framework's own tagging wins over a same-named pipeline
    # field — see the note above (#1306). The cached and snapshot producers
    # already stamped it after their merge; this is the live path joining them.
    if extra:
        row_dict.update(extra)
    return row_dict


# Where a bound registry record LIVES, when that is not the workflow's own scope.
# At most one of these may accompany `registry_id` in a workflow's registry_source.
REGISTRY_HOME_SCOPE_KEYS = ("organization_id", "program_id", "opportunity_id")

# Where a referenced PIPELINE record lives, when that is not the scope of the
# workflow reading it: `pipeline_sources` entries may carry
# `home_scope: {opportunity_id: N}` (or program_id / organization_id).
#
# Reads are an exact scope match, and synthetic (labs-only) records live in labs'
# own store while real ones live in production Connect -- so a workflow could only
# ever reference pipelines owned in its own scope, and "the same pipeline" across
# real and synthetic had to be a copy that drifted. With a home scope, a synthetic
# workflow references the real pipeline itself: it is read where it lives, and it
# runs over each opportunity's own data (checked 2026-09-11: production pipeline
# 19776 over synthetic opp 10042 returns the same 613 babies as the synthetic copy).
PIPELINE_HOME_SCOPE_KEYS = ("opportunity_id", "program_id", "organization_id")

# How a workflow loads one of its pipeline sources, stored as the source entry's
# `load` key. "eager" (the default, and what an absent key means) streams the
# pipeline's rows to the run page on load as `pipelines[alias].rows`. "on_demand"
# does not: the page gets `pipelines[alias] = {rows: [], metadata: {on_demand: true}}`
# and the render code asks the server for the rows it needs, filtered and paged in
# SQL, with `actions.queryPipelineRows(alias, ...)` (`pipeline_query_api`).
#
# For a pipeline too big to ship whole: workflow 23765's answers pipeline was 173k
# rows of free text -- 27 s and ~435 MB of browser heap on every load to show one
# question's answers at a time.
PIPELINE_LOAD_EAGER = "eager"
PIPELINE_LOAD_ON_DEMAND = "on_demand"
PIPELINE_LOAD_VALUES = (PIPELINE_LOAD_EAGER, PIPELINE_LOAD_ON_DEMAND)


def is_on_demand_source(source: dict) -> bool:
    """Whether a `pipeline_sources` entry is loaded on demand rather than streamed."""
    return isinstance(source, dict) and source.get("load") == PIPELINE_LOAD_ON_DEMAND


def streamed_and_skipped_aliases(ordered_sources, configs_by_alias) -> tuple[set[str], set[str]]:
    """Split a workflow's sources into (aliases to execute, on-demand aliases whose rows are withheld).

    An on-demand source is normally not executed at all on page load. The one
    exception is a JOIN dependency: an eager pipeline that joins an on-demand one
    reads that pipeline's computed cache, so the dependency still runs (to fill the
    cache) -- but its rows are withheld from the payload all the same.
    """
    on_demand = {s.get("alias") for s in ordered_sources if is_on_demand_source(s)}
    needed = set()
    frontier = [s.get("alias") for s in ordered_sources if not is_on_demand_source(s)]
    seen = set()
    while frontier:
        alias = frontier.pop()
        if alias in seen:
            continue
        seen.add(alias)
        cfg = (configs_by_alias or {}).get(alias)
        for join in getattr(cfg, "joins", None) or []:
            if join.from_alias in on_demand:
                needed.add(join.from_alias)
            frontier.append(join.from_alias)
    execute = {s.get("alias") for s in ordered_sources if not is_on_demand_source(s)} | needed
    return execute, on_demand


def on_demand_placeholder(source: dict, opp_ids) -> dict:
    """What `pipelines[alias]` holds for an on-demand source: no rows, and a flag saying why."""
    return {
        "rows": [],
        "metadata": {
            "pipeline_id": source.get("pipeline_id"),
            "on_demand": True,
            "row_count": 0,
            "opportunity_ids": list(opp_ids),
            "per_opp": {},
        },
    }


def in_project_scope(data_access) -> bool:
    """Whether a data access object works over a CommCare project (opened for a verified member: no Connect
    token, no opportunity). ``is True`` so a test double's auto-attribute never reads as one."""
    return getattr(data_access, "hq_scope", False) is True


def program_drive_scope(config) -> int | None:
    """The program a pipeline config reads a PROGRAM-scoped stamped source for (a Google
    Drive source stamped for a program, or an Open Chat Studio participants source), else None.

    Such a source covers the whole program, so it is read and aggregated ONCE, not
    once per opportunity of the workflow (that would multiply every count by the
    number of opportunities). See `pipeline_read_targets`.
    """
    data_source = getattr(config, "data_source", None)
    if data_source is None or getattr(data_source, "type", None) not in ("gdrive", "ocs_participants"):
        return None
    from connect_labs.labs.analysis.backends.sql.gdrive_fetcher import stamped_program_id

    return stamped_program_id(data_source)


def project_source_scope(config) -> int | None:
    """The CommCare project a pipeline config reads (``hq_store``), else None.

    Like a program-scoped Drive source, a project's rows belong to the project, not to any opportunity of the
    workflow: read once, not once per opportunity (that would multiply every count by the number of them).
    """
    data_source = getattr(config, "data_source", None)
    if data_source is None or getattr(data_source, "type", None) != "hq_store":
        return None
    return getattr(data_source, "project_id", None) or None


def pipeline_read_targets(config, opp_ids) -> list[tuple[str, int | None, int | None]]:
    """What a workflow fan-out reads for one pipeline: ``[(per_opp key, opportunity_id
    to read, opportunity_id to tag each row with)]``.

    One entry per opportunity, except for a program-scoped Drive source: then ONE
    entry, keyed ``"program:<id>"``, read with no opportunity (the pipeline resolves
    the program's own cache scope) and tagging its rows ``opportunity_id: None`` --
    the rows belong to the program, not to any one of its opportunities. A CommCare
    project source is the same, keyed ``"project:<id>"``.
    """
    program_id = program_drive_scope(config)
    if program_id is not None:
        return [(f"program:{program_id}", None, None)]
    project_id = project_source_scope(config)
    if project_id is not None:
        return [(f"project:{project_id}", None, None)]
    return [(str(opp_id), opp_id, opp_id) for opp_id in opp_ids]


def read_once_meta(config) -> dict:
    """Alias-level metadata naming a program-scoped read, so render code can tell why
    its rows carry ``opportunity_id: null``."""
    program_id = program_drive_scope(config)
    if program_id is not None:
        return {"program_id": program_id, "read_once_for_program": True}
    project_id = project_source_scope(config)
    return {"project_id": project_id, "read_once_for_project": True} if project_id is not None else {}


def pipeline_homes_for(sources) -> dict[int, dict]:
    """`{pipeline_id: home scope}` for every source that names where its record lives."""
    homes: dict[int, dict] = {}
    for source in sources or []:
        if not isinstance(source, dict) or source.get("pipeline_id") is None:
            continue
        raw = source.get("home_scope") or {}
        if raw.get("public") is True:
            homes[int(source["pipeline_id"])] = {"public": True}
            continue
        home = {k: int(v) for k, v in raw.items() if k in PIPELINE_HOME_SCOPE_KEYS and v is not None}
        if home:
            homes[int(source["pipeline_id"])] = home
    return homes


class PipelineNotReadable(LabsAPIError):
    """Connect answered 404 for a pipeline record: it is gone, or this user may not read
    it (one homed in a program they are not a member of, opened through an opportunity
    they are). The message is written for that user."""

    def __init__(self, pipeline_id: int, home: dict | None = None):
        where = ", ".join(
            f"{k.removesuffix('_id')} {v}" for k, v in (home or {}).items() if k != "public" and v is not None
        )
        super().__init__(
            f"pipeline {pipeline_id} was not found or is not readable from your account"
            + (f" (it lives in {where})" if where else "")
            + "; ask the workflow's owner to share that pipeline with you",
            status_code=404,
        )


class PipelineCacheMiss(Exception):
    """Raised by the cached-only pipeline read when a required pipeline has no
    usable processed cache for an opportunity. Callers (run completion) should
    surface this as "reload the dashboard, then retry" rather than silently
    re-executing the pipeline."""

    def __init__(self, alias: str, opportunity_id: int, pipeline_name: str = ""):
        self.alias = alias
        self.opportunity_id = opportunity_id
        self.pipeline_name = pipeline_name
        super().__init__(f"No cached data for pipeline {pipeline_name or alias!r} (opportunity {opportunity_id})")


# =============================================================================
# Proxy Models for LabsRecords
# =============================================================================


class WorkflowDefinitionRecord(LocalLabsRecord):
    """Proxy model for workflow definition LabsRecords."""

    @property
    def name(self):
        return self.data.get("name", "Untitled Workflow")

    @property
    def description(self):
        return self.data.get("description", "")

    @property
    def version(self):
        return self.data.get("version", 1)

    @property
    def render_code_id(self):
        return self.data.get("render_code_id")

    @property
    def pipeline_sources(self) -> list[dict]:
        """List of pipeline sources: [{"pipeline_id": 123, "alias": "visits"}]"""
        return self.data.get("pipeline_sources", [])

    @property
    def registry_source(self) -> dict:
        """Which semantic registry this workflow computes indicators from.

        ``{"registry_id": 41}`` binds a live record; ``{"name": "kmc"}`` names one
        of the on-disk registries; ``{}`` (the default) means the built-in, which
        is what every workflow written before registries were records still gets.
        Singular where ``pipeline_sources`` is plural: a workflow draws visit rows
        from several pipelines, but it computes ONE set of indicators over them --
        several families inside one registry are what `series` is for.
        """
        return self.data.get("registry_source") or {}

    @property
    def opportunity_ids(self) -> list[int]:
        """List of opportunity IDs this workflow pulls data from.

        Empty list means legacy single-opp behavior; callers should fall back
        to [primary_opportunity_id] in that case.
        """
        return self.data.get("opportunity_ids", []) or []

    @property
    def template_type(self) -> str:
        return self.data.get("config", {}).get("templateType", "")

    @property
    def snapshot_inputs(self) -> dict | None:
        """Instance-owned completion-snapshot manifest, or None when this
        definition still relies on the template registry (legacy instances
        and hook templates)."""
        value = self.data.get("snapshot_inputs")
        return value if isinstance(value, dict) else None

    @property
    def multi_opp(self) -> bool:
        """Whether this workflow was created from a multi-opp template."""
        return bool(self.data.get("config", {}).get("multi_opp", False))

    @property
    def is_shared(self) -> bool:
        return self.data.get("is_shared", False)

    @property
    def shared_scope(self) -> str:
        return self.data.get("shared_scope", "global")


class WorkflowRenderCodeRecord(LocalLabsRecord):
    """Proxy model for workflow render code LabsRecords."""

    @property
    def definition_id(self):
        return self.data.get("definition_id")

    @property
    def component_code(self):
        return self.data.get("component_code", "")

    @property
    def version(self):
        return self.data.get("version", 1)


class WorkflowRenderCodeVersionRecord(LocalLabsRecord):
    """One saved version of a workflow's (or page's) render code. Append-only: never updated.

    See ``workflow/render_code_versions.py`` for the shape and why it exists.
    """

    @property
    def definition_id(self):
        return self.data.get("definition_id")

    @property
    def number(self) -> int:
        return int(self.data.get("number") or 0)

    @property
    def component_code(self):
        return self.data.get("component_code", "")


# Workflow run status enum. Two states only — abandoned runs are
# indistinguishable from in-progress, so the user explicitly marking a run
# completed is the only terminal transition. See docs/plans/2026-05-04-run-state-final.md.
RUN_STATUS_IN_PROGRESS = "in_progress"
RUN_STATUS_COMPLETED = "completed"
RUN_STATUSES = frozenset({RUN_STATUS_IN_PROGRESS, RUN_STATUS_COMPLETED})

# State keys a COMPLETED run still accepts: links to follow-up work opened after
# the review, not results of it. The bulk review page records the task it opens
# for a field worker who failed the audit as flw_tasks / tasks_created (read back
# by the page and by Audit of Audits). Refusing them once the run completed lost
# the link -- the task existed, but the page offered to create it again. The write
# leaves the run completed and its snapshot untouched; no snapshot reads them.
POST_COMPLETION_STATE_KEYS = frozenset({"flw_tasks", "tasks_created"})


def accepted_after_completion(new_state) -> bool:
    """True iff ``new_state`` writes only POST_COMPLETION_STATE_KEYS."""
    return isinstance(new_state, dict) and bool(new_state) and set(new_state) <= POST_COMPLETION_STATE_KEYS


# Defensive mapping: any prod row that the (now-reverted) 04-30 migration
# touched will read back through the proxy as the canonical value.
_LEGACY_STATUS_MAP = {
    "active": RUN_STATUS_IN_PROGRESS,
    "frozen": RUN_STATUS_COMPLETED,
}


class WorkflowRunRecord(LocalLabsRecord):
    """Proxy model for workflow run LabsRecords."""

    @property
    def definition_id(self):
        return self.data.get("definition_id")

    @property
    def name(self) -> str:
        """User-given display name, or "" if never renamed (callers fall back
        to "Run #<id>"). Stored top-level (sibling to period_start/status),
        not under `state` -- it's a label, not run state, so it isn't wiped
        by state merges and isn't blocked by the completed-run write guard
        that state.* is subject to."""
        return self.data.get("name") or ""

    @property
    def period_start(self):
        top = self.data.get("period_start")
        if top:
            return top
        return self.data.get("state", {}).get("period_start")

    @property
    def period_end(self):
        top = self.data.get("period_end")
        if top:
            return top
        return self.data.get("state", {}).get("period_end")

    @property
    def status(self):
        """Run status. Two values only: in_progress, completed.

        Defaults to in_progress for missing/unknown values so render code never
        sees a third state. Legacy `active`/`frozen` (from a brief vocabulary
        detour) map back to in_progress/completed defensively, so any row a
        deleted migration may have touched still reads correctly.
        """
        top = self.data.get("status") or self.data.get("state", {}).get("status")
        if top in RUN_STATUSES:
            return top
        if top in _LEGACY_STATUS_MAP:
            return _LEGACY_STATUS_MAP[top]
        return RUN_STATUS_IN_PROGRESS

    @property
    def is_completed(self) -> bool:
        return self.status == RUN_STATUS_COMPLETED

    @property
    def completed_at(self):
        # Some legacy rows may have stamped `frozen_at` instead.
        return self.data.get("completed_at") or self.data.get("frozen_at")

    @property
    def state(self):
        return self.data.get("state", {})

    @property
    def snapshot(self):
        return self.data.get("snapshot")

    @property
    def created_at(self):
        return self.data.get("created_at", "")

    @property
    def selected_count(self) -> int:
        state = self.data.get("state", {})
        if "selected_workers" in state:
            selected = state.get("selected_workers", [])
            return len(selected) if isinstance(selected, list) else 0
        if "selected_flws" in state:
            selected = state.get("selected_flws", [])
            return len(selected) if isinstance(selected, list) else 0
        if "flw_count" in state:
            return state.get("flw_count", 0)
        return 0


class WorkflowChatHistoryRecord(LocalLabsRecord):
    """Proxy model for workflow chat history LabsRecords."""

    @property
    def definition_id(self):
        return self.data.get("definition_id")

    @property
    def messages(self):
        return self.data.get("messages", [])


class PipelineDefinitionRecord(LocalLabsRecord):
    """Proxy model for pipeline definition LabsRecords."""

    @property
    def name(self):
        return self.data.get("name", "Untitled Pipeline")

    @property
    def description(self):
        return self.data.get("description", "")

    @property
    def version(self):
        return self.data.get("version", 1)

    @property
    def render_code_id(self):
        return self.data.get("render_code_id")

    @property
    def schema(self) -> dict:
        """Get the pipeline schema (fields, grouping, etc.)."""
        return self.data.get("schema", {})

    @property
    def is_shared(self) -> bool:
        return self.data.get("is_shared", False)

    @property
    def shared_scope(self) -> str:
        return self.data.get("shared_scope", "global")


class SemanticRegistryRecord(LocalLabsRecord):
    """Proxy model for a semantic registry -- Layers 2 and 3 as DATA, not as files.

    A registry is the indicator definitions (`properties` + `indicators`) plus the
    deployment facts the compiler cannot derive (`deployment`: the llo map and the
    credibility gates). Held on disk these could only be changed by a merge and a
    deploy, which is what made "the pipelines are dynamic code" only two-thirds
    true: the extraction was editable live, the indicators over it were not.

    Same shape as a pipeline definition on purpose -- name, description, version,
    is_shared/shared_scope -- so a registry is listed, fetched, shared and bound to
    a workflow through the paths that already exist for pipelines.
    """

    @property
    def name(self):
        return self.data.get("name", "Untitled Registry")

    @property
    def description(self):
        return self.data.get("description", "")

    @property
    def version(self):
        return self.data.get("version", 1)

    @property
    def properties_doc(self) -> dict:
        """Layer 2: the case-level properties the indicators are written against."""
        return self.data.get("properties") or {}

    @property
    def indicators_doc(self) -> dict:
        """Layer 3: the measures, their meta, and the suppression rules."""
        return self.data.get("indicators") or {}

    @property
    def deployment(self) -> dict:
        """What the compiler needs and SQL cannot produce: `llo_map` and `settings`."""
        return self.data.get("deployment") or {}

    @property
    def is_shared(self) -> bool:
        return self.data.get("is_shared", False)

    @property
    def shared_scope(self) -> str:
        return self.data.get("shared_scope", "global")

    @property
    def updated_at(self) -> str | None:
        """ISO time of the last write through the data access -- stamped by create and
        update, because Connect's LabsRecord carries no timestamps of its own. Absent
        on a record last written before the stamp existed."""
        return self.data.get("updated_at")


class PipelineRenderCodeRecord(LocalLabsRecord):
    """Proxy model for pipeline render code LabsRecords."""

    @property
    def definition_id(self):
        return self.data.get("definition_id")

    @property
    def component_code(self):
        return self.data.get("component_code", "")

    @property
    def version(self):
        return self.data.get("version", 1)


class PipelineChatHistoryRecord(LocalLabsRecord):
    """Proxy model for pipeline chat history LabsRecords."""

    @property
    def definition_id(self):
        return self.data.get("definition_id")

    @property
    def messages(self):
        return self.data.get("messages", [])


# =============================================================================
# Base Data Access Class
# =============================================================================


class BaseDataAccess:
    """Base class with shared functionality for data access."""

    #: True only for a data access opened over a CommCare project by ``hqdata.workflows.project_dao``.
    #: A class attribute so an object built without ``__init__`` (tests do) is simply not one.
    hq_scope = False

    def __init__(
        self,
        opportunity_id: int | None = None,
        organization_id: int | None = None,
        program_id: int | None = None,
        user=None,
        request: HttpRequest | None = None,
        access_token: str | None = None,
    ):
        """
        Initialize data access layer.

        Args:
            opportunity_id: Optional opportunity ID for scoped API requests
            organization_id: Optional organization ID for scoped API requests
            program_id: Optional program ID for scoped API requests
            user: Django User object (for OAuth token extraction)
            request: HttpRequest object (for extracting token and org context)
            access_token: OAuth token for Connect production APIs

        A CommCare project's scope id (``hqdata.scope.hq_scope_id``) as the opportunity is accepted only
        for a user who is a verified member of that project right now: the check is here, not left to
        callers, so no tool, task or view can open a project's records by naming its id.
        """
        self.opportunity_id = opportunity_id
        self.organization_id = organization_id
        self.program_id = program_id
        self.user = user
        self.request = request

        # Use labs_context from middleware if available. All-or-nothing: only
        # fall back to session context when the caller supplied NO explicit
        # scope at all. If the caller explicitly picked one scope dimension
        # (e.g. a specific pipeline's owning opportunity_id), don't blend in
        # the session's OTHER-dimension scope (e.g. the page's program_id) —
        # the production API AND-filters every scope param it's given, so an
        # opportunity-owned record silently comes back "not found" once a
        # program_id is added alongside a perfectly correct opportunity_id.
        if request and hasattr(request, "labs_context") and not (opportunity_id or organization_id or program_id):
            labs_context = request.labs_context
            if "opportunity_id" in labs_context:
                self.opportunity_id = labs_context["opportunity_id"]
            if "program_id" in labs_context:
                self.program_id = labs_context["program_id"]
            if "organization_id" in labs_context:
                self.organization_id = labs_context["organization_id"]

        # A CommCare project's records live in labs' own database and no Connect token reaches them.
        from connect_labs.hqdata.scope import is_hq_scope

        if is_hq_scope(self.opportunity_id) or is_hq_scope(self.program_id) or is_hq_scope(self.organization_id):
            self._open_hq_scope(user)
            return

        # A personal page's records live in labs' own database too (workflow/personal_pages.py).
        from connect_labs.workflow.personal_pages import is_personal_scope

        if any(is_personal_scope(x) for x in (self.opportunity_id, self.program_id, self.organization_id)):
            self._open_personal_scope(user or getattr(request, "user", None), request, access_token)
            return

        # Get OAuth token
        if not access_token and request:
            if hasattr(request, "session") and "labs_oauth" in request.session:
                access_token = request.session["labs_oauth"].get("access_token")
            elif user:
                # allauth SocialAccount was removed during labs simplification.
                # Non-labs users won't have Connect tokens via this path.
                pass

        if not access_token:
            raise ValueError("OAuth access token required for data access")

        self.access_token = access_token
        self.production_url = settings.CONNECT_PRODUCTION_URL.rstrip("/")

        # Initialize HTTP client with Bearer token
        self.http_client = httpx.Client(
            headers={"Authorization": f"Bearer {self.access_token}"},
            timeout=120.0,
        )

        # Initialize Labs API client
        self.labs_api = LabsRecordAPIClient(
            access_token,
            opportunity_id=self.opportunity_id,
            organization_id=self.organization_id,
            program_id=self.program_id,
        )

    def _open_hq_scope(self, user) -> None:
        """Set up a data access over a CommCare project, for a verified member of it only."""
        from connect_labs.hqdata.access import may_use_project
        from connect_labs.hqdata.models import HQProject
        from connect_labs.hqdata.scope import is_hq_scope, project_id_from_scope

        if not is_hq_scope(self.opportunity_id) or self.program_id is not None or self.organization_id is not None:
            raise PermissionError("A CommCare project's scope is only ever the opportunity scope.")
        self.opportunity_id = int(self.opportunity_id)
        project = HQProject.objects.filter(pk=project_id_from_scope(self.opportunity_id)).first()
        if project is None or not may_use_project(user, project):
            raise PermissionError("Not a verified member of that CommCare project.")
        self.hq_scope = True
        self.hq_user = user
        self.access_token = None
        self.production_url = settings.CONNECT_PRODUCTION_URL.rstrip("/")
        self.http_client = None
        self.labs_api = LabsRecordAPIClient("", opportunity_id=self.opportunity_id)

    def _open_personal_scope(self, user, request, access_token) -> None:
        """Set up a data access over one personal page's records, for someone who may open the page.

        Read-only (every write refused by the records client) for anyone who may not change it.
        """
        from connect_labs.workflow import personal_pages

        if self.program_id is not None or self.organization_id is not None:
            raise PermissionError("A personal page's scope is only ever the opportunity scope.")
        self.opportunity_id = int(self.opportunity_id)
        page = personal_pages.page_of_scope(self.opportunity_id)
        if page is None or personal_pages.view_refusal(user, page, request=request, access_token=access_token):
            raise PermissionError("Not a page you can open.")
        self.personal_page = page
        self.access_token = None
        self.production_url = settings.CONNECT_PRODUCTION_URL.rstrip("/")
        self.http_client = None
        self.labs_api = LabsRecordAPIClient("", opportunity_id=self.opportunity_id)
        self.labs_api.read_only_reason = personal_pages.edit_refusal(user, page)

    def close(self):
        """Close HTTP client. Safe to call multiple times (idempotent)."""
        if self.http_client:
            self.http_client.close()
            self.http_client = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()

    def _call_connect_api(self, endpoint: str) -> httpx.Response:
        """Call Connect production API with OAuth token."""
        url = f"{self.production_url}{endpoint}"
        response = self.http_client.get(url)
        response.raise_for_status()
        return response


# =============================================================================
# Workflow Data Access
# =============================================================================


class WorkflowDataAccess(BaseDataAccess):
    """
    Data access layer for workflows.

    Handles workflow definitions, render code, instances, chat history,
    and fetching pipeline data for workflows that reference pipelines.
    """

    EXPERIMENT = "workflow"

    # -------------------------------------------------------------------------
    # Workflow Definition Methods
    # -------------------------------------------------------------------------

    def list_definitions(self, include_shared: bool = False) -> list[WorkflowDefinitionRecord]:
        """
        List workflow definitions.

        Args:
            include_shared: If True, also include shared workflows from others

        Returns:
            List of WorkflowDefinitionRecord instances
        """
        # Get user's own workflows
        records = self.labs_api.get_records(
            experiment=self.EXPERIMENT,
            type="workflow_definition",
            model_class=WorkflowDefinitionRecord,
        )

        if include_shared:
            # Also get shared workflows (public=True)
            shared_records = self.labs_api.get_records(
                experiment=self.EXPERIMENT,
                type="workflow_definition",
                model_class=WorkflowDefinitionRecord,
                public=True,
            )
            # Merge, avoiding duplicates
            seen_ids = {r.id for r in records}
            for r in shared_records:
                if r.id not in seen_ids:
                    records.append(r)

        # A follower of a template workflow is read with the template's config and
        # snapshot_inputs under its own (workflow/template_workflows.py).
        return apply_to_records(self.labs_api, records)

    def get_definition(self, definition_id: int) -> WorkflowDefinitionRecord | None:
        """Get a workflow definition by ID.

        A follower of a template workflow comes back EFFECTIVE: the template's
        config and snapshot_inputs under its own; the raw record is `own_data`.
        """
        return apply_to_record(
            self.labs_api,
            self.labs_api.get_record_by_id(
                record_id=definition_id,
                experiment=self.EXPERIMENT,
                type="workflow_definition",
                model_class=WorkflowDefinitionRecord,
            ),
        )

    def create_definition(self, name: str, description: str, **kwargs) -> WorkflowDefinitionRecord:
        """
        Create a new workflow definition.

        Args:
            name: Workflow name
            description: Workflow description
            **kwargs: Additional data fields (statuses, config, pipeline_sources, opportunity_ids)

        Returns:
            Created WorkflowDefinitionRecord
        """
        data = {
            "name": name,
            "description": description,
            "version": 1,
            "statuses": kwargs.get(
                "statuses",
                [
                    {"id": "pending", "label": "Pending", "color": "gray"},
                    {"id": "reviewed", "label": "Reviewed", "color": "green"},
                ],
            ),
            "config": kwargs.get("config", {"showSummaryCards": True, "showFilters": True}),
            "pipeline_sources": kwargs.get("pipeline_sources", []),
            "opportunity_ids": kwargs.get("opportunity_ids", []),
            "is_shared": False,
            "shared_scope": "global",
        }
        # Instance-owned completion contract — only present when explicitly
        # provided (an empty dict is meaningful: "capture everything").
        if kwargs.get("snapshot_inputs") is not None:
            data["snapshot_inputs"] = kwargs["snapshot_inputs"]
        # The registry binding travels with the definition. Without it a clone of a
        # workflow bound to a live registry record silently falls back to the on-disk
        # registry -- same dashboard, different definitions, nothing to say so.
        if kwargs.get("registry_source"):
            data["registry_source"] = kwargs["registry_source"]
        if kwargs.get("render_source"):
            data["render_source"] = kwargs["render_source"]
        # Supply sources (workflow/supply_sources.py): read beside pipelines, as the viewer.
        if kwargs.get("supply_sources"):
            data["supply_sources"] = kwargs["supply_sources"]
        # A page is a workflow with no runs (workflow/page_mode.py): its kind, its slug,
        # and the page-or-workflow sources (other workflows' runs, the scope's settings).
        for key in ("kind", "page", "workflow_sources", "config_reads"):
            if kwargs.get(key) is not None:
                data[key] = kwargs[key]

        record = self.labs_api.create_record(
            experiment=self.EXPERIMENT,
            type="workflow_definition",
            data=data,
        )

        return WorkflowDefinitionRecord(
            {
                "id": record.id,
                "experiment": record.experiment,
                "type": record.type,
                "data": record.data,
                "opportunity_id": record.opportunity_id,
                "program_id": record.program_id,
            }
        )

    def update_definition(self, definition_id: int, data: dict) -> WorkflowDefinitionRecord | None:
        """Update a workflow definition.

        Inherited template-workflow values are stripped first, so a read-modify-write
        of an effective definition never bakes them into the follower.
        """
        data = strip_inherited(self.labs_api, data)
        result = self.labs_api.update_record(
            record_id=definition_id,
            experiment=self.EXPERIMENT,
            type="workflow_definition",
            data=data,
        )
        # A template workflow's own definition may just have changed under the
        # per-client read memo (workflow/template_workflows.py).
        forget_template_reads(self.labs_api)
        if result:
            return WorkflowDefinitionRecord(
                {
                    "id": result.id,
                    "experiment": result.experiment,
                    "type": result.type,
                    "data": result.data,
                    "opportunity_id": result.opportunity_id,
                }
            )
        return None

    def update_schedule_defaults(self, definition_id: int, values: dict) -> WorkflowDefinitionRecord | None:
        """Merge ``values`` into a definition's ``config.schedule_defaults``.

        A MERGE at both levels, never a replace: ``update_definition`` overwrites the
        whole data blob, so building the payload from anything less than the existing
        record would silently drop the rest of config (opp_meta, the image paths, the
        agent map) along with the sibling schedule_defaults keys - including the
        ``_note`` recording why a cohort was chosen.

        Returns None if the definition cannot be loaded, and writes nothing when
        ``values`` is empty.
        """
        existing = self.get_definition(definition_id)
        if not existing:
            return None
        if not values:
            return existing

        config = {**(existing.data.get("config") or {})}
        config["schedule_defaults"] = {**(config.get("schedule_defaults") or {}), **values}
        return self.update_definition(definition_id, {**existing.data, "config": config})

    def update_opportunity_ids(
        self, definition_id: int, opportunity_ids: list[int]
    ) -> WorkflowDefinitionRecord | None:
        """Replace the opportunity_ids list on a workflow definition.

        Other fields in `data` are preserved.
        """
        existing = self.get_definition(definition_id)
        if not existing:
            return None

        updated_data = {**existing.data, "opportunity_ids": list(opportunity_ids)}
        return self.update_definition(definition_id, updated_data)

    def _definition_opportunity_ids(self, definition) -> list[int]:
        """Opportunities a definition's audits may span: the WDA's own opp plus
        the definition's multi-opp ``opportunity_ids``."""
        opp_ids: list[int] = []
        if self.opportunity_id:
            opp_ids.append(self.opportunity_id)
        if definition is not None:
            for oid in definition.data.get("opportunity_ids") or []:
                if oid and oid not in opp_ids:
                    opp_ids.append(oid)
        return opp_ids

    def _scoped_audit_session_ids(self, run_id: int, opportunity_ids: list[int]) -> list[int]:
        """AuditSession record ids linked to ``run_id`` across every given
        opportunity.

        Audit sessions carry ``labs_record_id=run_id`` but are scoped per
        opportunity — the labs API injects the client's ``opportunity_id`` into
        every GET, so a single-opp query misses a multi-opp run's sessions in
        the other opps. Querying each opportunity with its own scoped client
        gathers them all; deletion is membership-based, so one
        ``delete_records`` call removes sessions across several opps at once.
        """
        from connect_labs.audit.data_access import AuditDataAccess

        token = self.access_token
        if not token and self.request is not None:
            token = (self.request.session.get("labs_oauth", {}) or {}).get("access_token")

        ids: list[int] = []
        seen: set[int] = set()
        for opp_id in opportunity_ids:
            if not opp_id:
                continue
            ada = AuditDataAccess(access_token=token, opportunity_id=opp_id)
            try:
                for session in ada.get_sessions_by_workflow_run(run_id):
                    if session.id not in seen:
                        seen.add(session.id)
                        ids.append(session.id)
            except Exception as e:
                logger.warning("Failed to query audit sessions for run %s opp %s: %s", run_id, opp_id, e)
            finally:
                try:
                    ada.close()
                except Exception:
                    pass
        return ids

    def delete_definition(self, definition_id: int, delete_linked: bool = False) -> dict:
        """Delete a workflow definition and optionally related records.

        Args:
            definition_id: ID of the workflow definition to delete
            delete_linked: If True, also delete runs and their linked audit sessions.
                          Render code and chat history are always deleted with the definition.

        Returns:
            dict with counts of deleted records:
            {"definition": 1, "render_code": N, "runs": N, "audit_sessions": N, "chat_history": N}
        """
        deleted_counts = {"definition": 0, "render_code": 0, "runs": 0, "audit_sessions": 0, "chat_history": 0}

        # Collect all IDs to delete in a single batch at the end
        ids_to_delete: list[int] = []

        # Fetch the definition + render code up front: both feed the safety
        # backup below, and the definition is reused to scope linked deletes.
        definition = self.get_definition(definition_id)
        render_code = self.get_render_code(definition_id)

        # Safety backup: persist the workflow (definition + render-code JSX) to
        # the labs DB BEFORE anything is deleted. Fail-closed — if the backup
        # cannot be written, the exception propagates and nothing is deleted.
        self._backup_definition(definition, render_code)

        # Always delete render code (belongs to the definition)
        if render_code:
            ids_to_delete.append(render_code.id)
            deleted_counts["render_code"] = 1

        # Always delete chat history (belongs to the definition)
        chat_history = self.get_chat_history(definition_id)
        if chat_history:
            ids_to_delete.append(chat_history.id)
            deleted_counts["chat_history"] = 1

        if delete_linked:
            # Collect all run and audit session IDs for batch deletion. Audits
            # are gathered across every opportunity the definition spans (a
            # multi-opp workflow's audits live in several opps), not just the
            # primary — otherwise non-primary opps' audits orphan on delete.
            opp_ids = self._definition_opportunity_ids(definition)
            runs = self.list_runs(definition_id)
            for run in runs:
                run_opp_ids = list(opp_ids)
                if getattr(run, "opportunity_id", None) and run.opportunity_id not in run_opp_ids:
                    run_opp_ids.append(run.opportunity_id)
                audit_ids = self._scoped_audit_session_ids(run.id, run_opp_ids)
                ids_to_delete.extend(audit_ids)
                deleted_counts["audit_sessions"] += len(audit_ids)

                ids_to_delete.append(run.id)
                deleted_counts["runs"] += 1

        # Add the definition itself
        ids_to_delete.append(definition_id)
        deleted_counts["definition"] = 1

        # Single batch delete for all collected IDs
        self.labs_api.delete_records(ids_to_delete)

        return deleted_counts

    def _backup_definition(self, definition, render_code) -> None:
        """Persist a restorable copy of a workflow to the labs DB before delete.

        Captures the definition JSON plus its render-code JSX so a deleted
        workflow can be reconstructed by hand. Runs are intentionally excluded.
        Fail-closed: any exception propagates to the caller, which aborts the
        delete. A missing definition (already gone) is a no-op — nothing to save.
        """
        if definition is None:
            return

        # Imported here to avoid a module-level dependency of the API-backed
        # data-access layer on a labs-DB Django model.
        from connect_labs.labs.models import DeletedWorkflowBackup

        DeletedWorkflowBackup.objects.create(
            definition_id=definition.id,
            opportunity_id=getattr(definition, "opportunity_id", None) or self.opportunity_id or 0,
            name=definition.name,
            # A workflow built from scratch or cloned off a template has none; the
            # column is NOT NULL, and a failed backup aborts the delete.
            template_type=definition.template_type or "",
            definition_data=definition.data,
            render_code=(render_code.component_code if render_code else ""),
            deleted_by=(self.user.username if getattr(self, "user", None) else ""),
        )
        logger.info(
            "[WorkflowBackup] backed up definition=%s opp=%s name=%r by=%s",
            definition.id,
            getattr(definition, "opportunity_id", None),
            definition.name,
            (self.user.username if getattr(self, "user", None) else ""),
        )

    # -------------------------------------------------------------------------
    # Workflow Render Code Methods
    # -------------------------------------------------------------------------

    def _records_for_definition(self, type_: str, definition_id: int, model_class) -> list:
        """This definition's records of one type, filtered by the SERVER where it can.

        Was: every render-code record in the scope, downloaded on every load and scanned
        here. The same JSON text lookup `_get_run_records` uses (`definition_id__iexact`)
        makes it one workflow's records; if the server refuses the lookup the whole list is
        fetched, and the filter below still applies: slower, never wrong.
        """
        kwargs = {"experiment": self.EXPERIMENT, "type": type_, "model_class": model_class}
        try:
            records = self.labs_api.get_records(**kwargs, definition_id__iexact=str(int(definition_id)))
        except Exception:  # noqa: BLE001 -- fall back to the full list, filtered locally
            logger.warning("server-side %s filter refused for workflow %s; listing all", type_, definition_id)
            records = self.labs_api.get_records(**kwargs)
        return [r for r in records or [] if r.data.get("definition_id") == definition_id]

    def get_render_code(self, definition_id: int) -> WorkflowRenderCodeRecord | None:
        """Get render code for a workflow definition (the head: what the runner draws)."""
        records = self._records_for_definition("workflow_render_code", definition_id, WorkflowRenderCodeRecord)
        return records[0] if records else None

    def list_render_code_versions(self, definition_id: int) -> list[WorkflowRenderCodeVersionRecord]:
        """Every saved version of this workflow's render code, newest first."""
        from connect_labs.workflow.render_code_versions import VERSION_TYPE

        records = self._records_for_definition(VERSION_TYPE, definition_id, WorkflowRenderCodeVersionRecord)
        return sorted(records, key=lambda r: r.number, reverse=True)

    def get_render_code_version(self, definition_id: int, number: int) -> WorkflowRenderCodeVersionRecord | None:
        return next((r for r in self.list_render_code_versions(definition_id) if r.number == int(number)), None)

    def save_render_code(
        self,
        definition_id: int,
        component_code: str,
        version: int | None = None,
        *,
        expected_version: int | None = None,
        author: str | None = None,
        note: str = "",
        source: str = "",
        restores_version: int | None = None,
    ) -> WorkflowRenderCodeRecord:
        """Save render code for a workflow definition, as a new version.

        Every save appends an immutable ``workflow_render_code_version`` record (number,
        author, time, note, sha256, the code) and then moves the head record the runner
        reads (``workflow/render_code_versions.py``). The number is always one past the
        highest already recorded: ``version`` is accepted for old callers and ignored, because
        a caller-chosen number is how the web editor kept resetting it to 1.

        ``expected_version``: the head's version the caller read. When given and the head
        has moved, nothing is written and ``RenderCodeVersionConflict`` is raised.

        After writing the render_code record, repoints the workflow
        definition's `render_code_id` at it. Without that step, repeated
        saves create orphan records and the runner reads stale (or null)
        code — exactly the bug that hit MBW v3 when push-render appeared
        to succeed but the dashboard kept rendering blank.
        """
        from connect_labs.workflow import render_code_versions as rcv

        del version  # see the docstring: the number is the history's, not the caller's
        existing = self.get_render_code(definition_id)
        current = existing.version if existing else 0
        if expected_version is not None and int(expected_version) != int(current or 0):
            raise rcv.RenderCodeVersionConflict(int(current or 0), int(expected_version))

        if author is None:
            author = rcv.author_of(
                getattr(self, "user", None) or getattr(getattr(self, "request", None), "user", None)
            )
        history = self.list_render_code_versions(definition_id)
        if existing and not history and existing.component_code:
            # Saved before history began: keep what is live now as the first version, so
            # the first edit after this change can still be rolled back.
            self.labs_api.create_record(
                experiment=self.EXPERIMENT,
                type=rcv.VERSION_TYPE,
                data=rcv.version_data(
                    definition_id=definition_id,
                    number=int(current or 1),
                    code=existing.component_code,
                    author="",
                    note="the code that was live when version history began",
                    source="baseline",
                ),
            )
            history_numbers = [int(current or 1)]
        else:
            history_numbers = [r.number for r in history]
        number = rcv.next_number(current, history_numbers)

        version_data = rcv.version_data(
            definition_id=definition_id,
            number=number,
            code=component_code,
            author=author,
            note=note,
            source=source,
            restores_version=restores_version,
        )
        version_record = self.labs_api.create_record(
            experiment=self.EXPERIMENT,
            type=rcv.VERSION_TYPE,
            data=version_data,
        )

        data = {
            "definition_id": definition_id,
            "component_code": component_code,
            "version": number,
            "sha256": version_data["sha256"],
            "updated_by": version_data["author"],
            "updated_at": version_data["created_at"],
            "version_record_id": getattr(version_record, "id", None),
        }

        if existing:
            result = self.labs_api.update_record(
                record_id=existing.id,
                experiment=self.EXPERIMENT,
                type="workflow_render_code",
                data=data,
            )
        else:
            result = self.labs_api.create_record(
                experiment=self.EXPERIMENT,
                type="workflow_render_code",
                data=data,
            )

        # Repoint the workflow's render_code_id at the (possibly new) record
        # so the runner's `get_render_code` finds it. Initial creation via
        # `create_from_template` sets this once; subsequent saves used to
        # leak orphan records.
        definition = self.get_definition(definition_id)
        if definition and definition.data.get("render_code_id") != result.id:
            updated_data = strip_inherited(self.labs_api, {**definition.data, "render_code_id": result.id})
            self.labs_api.update_record(
                record_id=definition_id,
                experiment=self.EXPERIMENT,
                type="workflow_definition",
                data=updated_data,
            )

        return WorkflowRenderCodeRecord(
            {
                "id": result.id,
                "experiment": result.experiment,
                "type": result.type,
                "data": result.data,
                "opportunity_id": result.opportunity_id,
            }
        )

    def rollback_render_code(
        self,
        definition_id: int,
        to_version: int,
        *,
        expected_version: int | None = None,
        author: str | None = None,
        note: str = "",
    ) -> WorkflowRenderCodeRecord:
        """Make version ``to_version`` live again, as a NEW version that copies it. History only grows."""
        from connect_labs.workflow import render_code_versions as rcv

        source = self.get_render_code_version(definition_id, to_version)
        if source is None:
            raise rcv.RenderCodeVersionNotFound(f"workflow {definition_id} has no render code version {to_version}")
        return self.save_render_code(
            definition_id,
            source.component_code,
            expected_version=expected_version,
            author=author,
            note=note or f"rollback to v{int(to_version)}",
            source="rollback",
            restores_version=int(to_version),
        )

    # -------------------------------------------------------------------------
    # Workflow Run Methods
    # -------------------------------------------------------------------------

    def list_runs(self, definition_id: int | None = None) -> list[WorkflowRunRecord]:
        """List workflow runs.

        When this DAO is program-scoped (``program_id`` set, no owning
        ``opportunity_id`` of its own), also fans out across the relevant
        definition(s)' own ``opportunity_ids`` and merges the results, deduped
        by id. A program-owned MULTI-OPP definition's per-report runs are
        created opportunity_id-scoped, one per member opportunity (see
        flw_weekly_audit_report's run_default) — a program-scoped-only query
        can never see those: the production API does an exact-match scope
        filter, not a hierarchy resolution, so an opportunity-tagged record is
        invisible to a program_id-only query. This is the same bug class as
        the program-view audit-session gap (fixed for AuditDataAccess) —
        confirmed live: workflow 6621's 16 backfilled per-opportunity runs
        were invisible on the program-scoped workflow list page, showing only
        the 2 runs created directly from that page (which really are
        program-scoped).
        """
        records = self._get_run_records(definition_id)
        if definition_id:
            records = [r for r in records if r.data.get("definition_id") == definition_id]

        if self.opportunity_id is None and self.program_id is not None:
            by_id = {r.id: r for r in records}
            if definition_id:
                definition = self.get_definition(definition_id)
                member_opp_ids = set(definition.opportunity_ids) if definition else set()
            else:
                member_opp_ids = {
                    opp_id for definition in self.list_definitions() for opp_id in definition.opportunity_ids
                }
            for opp_id in member_opp_ids:
                opp_access = WorkflowDataAccess(access_token=self.access_token, opportunity_id=opp_id)
                try:
                    opp_runs = opp_access.list_runs(definition_id)
                finally:
                    opp_access.close()
                for run in opp_runs:
                    by_id[run.id] = run
            records = list(by_id.values())

        return records

    def _get_run_records(self, definition_id: int | None) -> list[WorkflowRunRecord]:
        """Every run in scope -- or, with `definition_id`, only that workflow's runs,
        filtered by the SERVER.

        The labs-record API hands every query parameter to the Django ORM, so a JSON
        text lookup works: `data__definition_id__iexact=21115` compares the stored
        number as text (`->>`) and matches it, where the plain `data__definition_id=`
        compares against the JSON STRING "21115" and matches nothing (see
        hand_down.hand_down_key). Filtering here rather than after the download is
        the difference between fetching one workflow's runs and fetching every run
        of every workflow in the opportunity, snapshots included.

        If the server ever refuses the lookup, the unfiltered list is fetched and the
        caller's own filter still applies: slower, never wrong.
        """
        kwargs = {"experiment": self.EXPERIMENT, "type": "workflow_run", "model_class": WorkflowRunRecord}
        if definition_id:
            try:
                return self.labs_api.get_records(**kwargs, definition_id__iexact=str(int(definition_id)))
            except Exception:  # noqa: BLE001 -- fall back to the full list, filtered locally
                logger.warning("server-side run filter refused for workflow %s; listing all runs", definition_id)
        return self.labs_api.get_records(**kwargs)

    def _get_run_direct(self, run_id: int) -> WorkflowRunRecord | None:
        """One by-id lookup at THIS DAO's scope, with no fallback of any kind."""
        return self.labs_api.get_record_by_id(
            record_id=run_id,
            experiment=self.EXPERIMENT,
            type="workflow_run",
            model_class=WorkflowRunRecord,
        )

    def get_run(self, run_id: int, *, program_hint: int | None = None) -> WorkflowRunRecord | None:
        """Get a workflow run by ID.

        Same bug class as ``list_runs``: when this DAO is program-scoped
        (``program_id`` set, no owning ``opportunity_id`` of its own), a
        direct lookup only sees runs tagged ``program_id=<X>`` — the
        production API does an exact-match scope filter, not a hierarchy
        resolution. A program-owned MULTI-OPP definition's per-report runs
        are created opportunity_id-scoped, one per member opportunity (see
        flw_weekly_audit_report's run_default), so those are invisible to a
        program-scoped-only lookup. Confirmed live: opening a per-opportunity
        run from the program-scoped workflow list page (e.g. run 6888 under
        workflow 6621, owned by opportunity 1978) 404s with "not found" even
        though the run genuinely exists and shows up in the equivalent
        ``list_runs`` fan-out. If the direct lookup misses, fall back to
        fanning out across every definition's own ``opportunity_ids`` and
        return the first hit.

        ``program_hint`` handles the MIRROR IMAGE of that, which had no fallback
        at all: an OPPORTUNITY-scoped DAO looking up a PROGRAM-owned run. The
        exact-match filter misses it for the same reason in the other direction,
        and the fan-out above cannot help because it only runs when
        ``opportunity_id`` is unset. There is no cheap way for the DAO to guess
        which program to try, so the caller — which usually knows, because the
        opportunity it is scoped to belongs to exactly one program — passes it in.
        Untrusted by construction, like ``_session_opportunity_hint``: the retry
        goes out with the caller's own token and the server still runs its own
        per-user check, so a wrong value costs one request and a forged one buys
        nothing.

        The hint is a FALLBACK, never a replacement: an opportunity-owned run is
        still found by the scope the DAO already has, and pays nothing extra.
        """
        run = self._get_run_direct(run_id)
        if run is not None:
            return run

        if self.opportunity_id is None and self.program_id is not None:
            member_opp_ids = {
                opp_id for definition in self.list_definitions() for opp_id in definition.opportunity_ids
            }
            for opp_id in member_opp_ids:
                opp_access = WorkflowDataAccess(access_token=self.access_token, opportunity_id=opp_id)
                try:
                    run = opp_access.get_run(run_id)
                finally:
                    opp_access.close()
                if run is not None:
                    return run

        if program_hint is not None and self.program_id is None:
            # The hint is untrusted, and a LABS-ONLY program has no downstream
            # per-user check (it reads the local records backend, filtered by scope
            # only). Refuse one this user cannot reach, as the context middleware
            # does for a program_id on a URL, before reading anything there.
            from connect_labs.labs.synthetic.access import labs_only_scope_denied_reason

            denied = labs_only_scope_denied_reason(getattr(self.request, "user", None), program_id=program_hint)
            if denied:
                logger.warning("get_run: ignoring program hint: %s", denied)
                return None
            # Full get_run, not _get_run_direct: the hinted program may not own the
            # run either. A program's runs can be owned by any ONE of its member
            # opportunities, and the page is scoped to a DIFFERENT member -- so a
            # direct program lookup misses exactly as the opportunity one did.
            # Recursing here reuses the fan-out above, which is the only thing that
            # resolves that case.
            #
            # This started life as a direct lookup, to keep a genuine 404 at one
            # request rather than one per member opportunity. Measured after
            # deploying it: run 18921 is owned by opportunity 1487 while the page
            # sits in its sibling 1488 (program 46), and the hint fired, missed, and
            # 404'd anyway -- the cheap version simply did not fix the bug for that
            # shape. The fan-out cost is bounded by the program's membership and is
            # paid only on a miss, which is now the rare path.
            prog_access = WorkflowDataAccess(access_token=self.access_token, program_id=program_hint)
            try:
                return prog_access.get_run(run_id)
            finally:
                prog_access.close()

        return None

    def create_run(
        self,
        definition_id: int,
        *,
        opportunity_id: int | None = None,
        program_id: int | None = None,
        period_start: str,
        period_end: str,
        initial_state: dict | None = None,
    ) -> WorkflowRunRecord:
        """
        Create a new workflow run.

        A run is owned by exactly one of an opportunity or a program:

        - **Opportunity-owned** (``opportunity_id``): the per-opp case, e.g. an
          audit run whose sessions live under that opportunity. The record's
          opportunity FK is set by the (opp-scoped) client.
        - **Program-owned** (``program_id``): an orchestration/rollup run for a
          program-level workflow (a program's Creator or Report). It carries no
          owning opportunity — the record's program FK is set instead, and the
          audits it coordinates live under the per-opp runs.

        Exactly one of ``opportunity_id`` / ``program_id`` must be given.

        Args:
            definition_id: ID of the workflow definition
            opportunity_id: ID of the owning opportunity (opp-owned run)
            program_id: ID of the owning program (program-owned run)
            period_start: Start date of the period (ISO format)
            period_end: End date of the period (ISO format)
            initial_state: Optional initial state dict

        Returns:
            Created WorkflowRunRecord

        Raises:
            ValueError: if neither or both of opportunity_id / program_id are given
        """
        if (opportunity_id is None) == (program_id is None):
            raise ValueError("create_run requires exactly one of opportunity_id / program_id")

        data = {
            "definition_id": definition_id,
            "period_start": period_start,
            "period_end": period_end,
            "status": RUN_STATUS_IN_PROGRESS,
            "state": initial_state or {},
            "created_at": datetime.now(timezone.utc).isoformat(),
        }

        if program_id is not None:
            # Program-owned run: set the program FK on the record (no owning
            # opp) and stamp the owner in the data too for reference.
            data["program_id"] = program_id
            record = self.labs_api.create_record(
                experiment=self.EXPERIMENT,
                type="workflow_run",
                data=data,
                program_id=program_id,
            )
        else:
            # Opp-owned run — byte-for-behavior identical to the legacy path
            # (the opp FK is injected by the opp-scoped client).
            record = self.labs_api.create_record(
                experiment=self.EXPERIMENT,
                type="workflow_run",
                data=data,
            )

        return WorkflowRunRecord(
            {
                "id": record.id,
                "experiment": record.experiment,
                "type": record.type,
                "data": record.data,
                "opportunity_id": record.opportunity_id,
                "program_id": record.program_id,
            }
        )

    def delete_run(self, run_id: int, delete_linked: bool = True) -> dict:
        """Delete a workflow run and optionally its linked records.

        Args:
            run_id: ID of the workflow run to delete
            delete_linked: If True, also delete linked audit sessions

        Returns:
            dict with counts of deleted records:
            {"run": 1, "audit_sessions": N}
        """
        deleted_counts = {"run": 0, "audit_sessions": 0}

        ids_to_delete: list[int] = []
        # Read once, BEFORE anything is deleted: the definition this run belonged
        # to is what the history cache is keyed by.
        doomed_run = self.get_run(run_id)

        if delete_linked:
            # Audits are gathered across every opportunity the run spans (a
            # multi-opp run creates audits in several opps), not just the
            # primary — otherwise non-primary opps' audits orphan on delete.
            run = doomed_run
            definition = self.get_definition(run.definition_id) if (run and run.definition_id) else None
            opp_ids = self._definition_opportunity_ids(definition)
            if run is not None and getattr(run, "opportunity_id", None) and run.opportunity_id not in opp_ids:
                opp_ids.append(run.opportunity_id)
            audit_ids = self._scoped_audit_session_ids(run_id, opp_ids)
            ids_to_delete.extend(audit_ids)
            deleted_counts["audit_sessions"] = len(audit_ids)
            if audit_ids:
                logger.info(
                    "Deleting %d audit session(s) linked to run %s across opps %s", len(audit_ids), run_id, opp_ids
                )

        # Add the run itself
        ids_to_delete.append(run_id)
        deleted_counts["run"] = 1

        # Single batch delete
        self.labs_api.delete_records(ids_to_delete)

        # One point fewer on every trend that reads this definition.
        from connect_labs.workflow.history_cache import invalidate

        invalidate(getattr(doomed_run, "definition_id", None))

        return deleted_counts

    def update_run_state(
        self, run_id: int, new_state: dict, run: WorkflowRunRecord | None = None
    ) -> WorkflowRunRecord | None:
        """Merge new_state into run.data['state']. In-progress runs only -- except
        a write of nothing but POST_COMPLETION_STATE_KEYS, which a completed run
        also takes (it stays completed, its snapshot untouched).

        Returns None if the run doesn't exist or is already completed (caller
        view turns that into a 409). Status and period_* are not accepted in
        new_state — those are managed by create_run / complete_run.
        """
        if run is None:
            run = self.get_run(run_id)
        if not run:
            return None
        if run.is_completed and not accepted_after_completion(new_state):
            # Caller is responsible for translating this into a 409 response.
            return None

        # Strip protected keys silently — render code occasionally piggybacks
        # them and we want a clean separation between state writes and status
        # transitions. Status changes go through complete_run only.
        sanitized = {k: v for k, v in new_state.items() if k not in {"status", "period_start", "period_end"}}

        current_state = run.data.get("state", {})
        merged_state = {**current_state, **sanitized}
        # stored_form: the run's fields as stored, its snapshot NOT fetched -- an
        # externalized one rides along as its ref (see run_snapshot_store).
        updated_data = {**stored_form(run.data), "state": merged_state}

        result = self.labs_api.update_record(
            record_id=run_id,
            experiment=self.EXPERIMENT,
            type="workflow_run",
            data=updated_data,
            current_record=run,
        )
        if result:
            return WorkflowRunRecord(
                {
                    "id": result.id,
                    "experiment": result.experiment,
                    "type": result.type,
                    "data": result.data,
                    "opportunity_id": result.opportunity_id,
                }
            )
        return None

    def rename_run(self, run_id: int, name: str, run: WorkflowRunRecord | None = None) -> WorkflowRunRecord | None:
        """Set the run's display name (top-level `data.name`, not `state`).

        Unlike update_run_state, this is allowed on completed runs too -- a
        display label isn't run business state, so there's no reason renaming
        should be blocked once a run finishes.
        """
        if run is None:
            run = self.get_run(run_id)
        if not run:
            return None

        # stored_form: a rename must not fetch a multi-MB snapshot only to write
        # the same one back (see run_snapshot_store).
        updated_data = {**stored_form(run.data), "name": name}

        result = self.labs_api.update_record(
            record_id=run_id,
            experiment=self.EXPERIMENT,
            type="workflow_run",
            data=updated_data,
            current_record=run,
        )
        if result:
            return WorkflowRunRecord(
                {
                    "id": result.id,
                    "experiment": result.experiment,
                    "type": result.type,
                    "data": result.data,
                    "opportunity_id": result.opportunity_id,
                }
            )
        return None

    def complete_run(
        self,
        run_id: int,
        snapshot: dict,
        run: WorkflowRunRecord | None = None,
    ) -> WorkflowRunRecord | None:
        """Atomic in_progress → completed transition: persist the snapshot,
        flip status, stamp completed_at — single LabsRecord write.

        The caller (the completion API endpoint) builds the snapshot via the
        template's build_snapshot hook before calling this. If the build
        raises, the caller never invokes complete_run and the run stays
        in_progress.

        Returns None if the run is missing or already completed.
        """
        if run is None:
            run = self.get_run(run_id)
        if not run:
            return None
        if run.is_completed:
            # Idempotency: completed is terminal. Caller should 409 rather than
            # silently re-write a snapshot the user can't re-derive.
            return None

        completed_at = datetime.now(timezone.utc).isoformat()
        updated_data = {
            **stored_form(run.data),
            "status": RUN_STATUS_COMPLETED,
            "completed_at": completed_at,
            "snapshot": snapshot,
        }

        result = self.labs_api.update_record(
            record_id=run_id,
            experiment=self.EXPERIMENT,
            type="workflow_run",
            data=updated_data,
            current_record=run,
        )
        if result:
            # A new point on every trend that reads this definition.
            from connect_labs.workflow.history_cache import invalidate

            invalidate(run.definition_id)
            return WorkflowRunRecord(
                {
                    "id": result.id,
                    "experiment": result.experiment,
                    "type": result.type,
                    "data": result.data,
                    "opportunity_id": result.opportunity_id,
                }
            )
        return None

    # -------------------------------------------------------------------------
    # Pipeline Source Methods
    # -------------------------------------------------------------------------

    def add_pipeline_source(
        self,
        definition_id: int,
        pipeline_id: int,
        alias: str,
        home_scope: dict | None = None,
        load: str | None = None,
    ) -> WorkflowDefinitionRecord | None:
        """Add a pipeline as a data source for a workflow.

        ``home_scope`` names where the pipeline record lives when that is not this
        workflow's scope -- a synthetic workflow referencing a real pipeline, say.
        Re-pointing an alias replaces its home scope too, so a stale one cannot linger.

        ``load`` is ``"eager"`` or ``"on_demand"`` (see PIPELINE_LOAD_ON_DEMAND).
        None keeps what the alias already had, so re-pointing an on-demand alias at a
        new pipeline does not silently start streaming it.
        """
        if load is not None and load not in PIPELINE_LOAD_VALUES:
            raise ValueError(f"load must be one of {list(PIPELINE_LOAD_VALUES)}; got {load!r}")
        definition = self.get_definition(definition_id)
        if not definition:
            return None

        previous = next((s for s in definition.data.get("pipeline_sources", []) if s.get("alias") == alias), None)
        entry = {"pipeline_id": pipeline_id, "alias": alias}
        if home_scope:
            entry["home_scope"] = dict(home_scope)
        if load is None:
            load = PIPELINE_LOAD_ON_DEMAND if previous and is_on_demand_source(previous) else PIPELINE_LOAD_EAGER
        if load == PIPELINE_LOAD_ON_DEMAND:
            entry["load"] = PIPELINE_LOAD_ON_DEMAND
        sources = [s for s in definition.data.get("pipeline_sources", []) if s.get("alias") != alias]
        existing = [s.get("alias") for s in definition.data.get("pipeline_sources", [])]
        # Keep the alias where it was, so a re-point does not reorder the sources.
        position = existing.index(alias) if alias in existing else len(sources)
        sources.insert(position, entry)

        updated_data = {**definition.data, "pipeline_sources": sources}
        return self.update_definition(definition_id, updated_data)

    def remove_pipeline_source(self, definition_id: int, alias: str) -> WorkflowDefinitionRecord | None:
        """Remove a pipeline source from a workflow."""
        definition = self.get_definition(definition_id)
        if not definition:
            return None

        sources = definition.data.get("pipeline_sources", [])
        sources = [s for s in sources if s.get("alias") != alias]

        updated_data = {**definition.data, "pipeline_sources": sources}
        return self.update_definition(definition_id, updated_data)

    def get_pipeline_data(
        self, definition_id: int, opportunity_id: int, skip_on_demand: bool = False
    ) -> dict[str, dict]:
        """
        Fetch data from all pipeline sources defined in a workflow.

        ``skip_on_demand``: withhold the rows of sources marked ``load: "on_demand"``
        (they come back as `on_demand_placeholder`), as the run page's stream does.
        Set by the page-load endpoint; server-side jobs that genuinely need every row
        leave it False.

        If the workflow has a non-empty `opportunity_ids` list, each pipeline is
        executed once per opp and rows are concatenated with an `opportunity_id`
        tag on every row. Otherwise, falls back to [opportunity_id] (the primary
        opp passed in), preserving legacy single-opp behavior.

        Returns:
            Dict mapping alias to pipeline result:
                {
                    "visits": {
                        "rows": [{...fields, "opportunity_id": int}, ...],
                        "metadata": {
                            "opportunity_ids": [int, ...],
                            "per_opp": {opp_id: {...per-opp metadata or {"error": str}}},
                            "row_count": int,
                        },
                    },
                }
        """
        if in_project_scope(self):
            return self._get_hq_pipeline_data(definition_id, None, None, None)

        definition = self.get_definition(definition_id)
        if not definition:
            return {}

        sources = definition.pipeline_sources
        if not sources:
            return {}

        # A program-owned workflow may span no opportunities at all when everything it
        # reads is program-scoped (a program Drive source is read once for the program).
        opp_ids = definition.opportunity_ids or ([opportunity_id] if opportunity_id else [])

        results = {}
        # Pipeline records are opportunity-owned regardless of who owns this
        # workflow — don't forward self.organization_id/self.program_id here.
        # The production API AND-filters every scope param it's given, so a
        # perfectly correct opportunity_id alongside this workflow's program_id
        # (e.g. a program-owned workflow) makes an opportunity-owned pipeline
        # silently come back "not found".
        pipeline_access = PipelineDataAccess(
            request=self.request,
            access_token=self.access_token,
            opportunity_id=opportunity_id,
        )
        pipeline_access.use_sources(sources)

        # Pre-resolve cross-pipeline JOIN config_hashes and topologically sort
        # so dependencies run before dependents. Mirrors what the SSE pipeline
        # stream view does — keeps celery-driven and SSE-driven paths consistent.
        # Without this, the visits pipeline (which JOINs registrations) errors
        # out with "resolved_config_hash not set" before any SQL runs.
        from connect_labs.labs.analysis.utils import resolve_join_hashes
        from connect_labs.workflow.views import _resolve_pipeline_sources_for_run

        ordered_sources, configs_by_alias = _resolve_pipeline_sources_for_run(
            pipeline_access, sources, opp_ids=opp_ids, request=self.request, access_token=self.access_token
        )
        if configs_by_alias:
            resolve_join_hashes(configs_by_alias)
        execute, on_demand = streamed_and_skipped_aliases(ordered_sources, configs_by_alias)
        if not skip_on_demand:
            execute, on_demand = execute | on_demand, set()

        try:
            for source in ordered_sources:
                pipeline_id = source.get("pipeline_id")
                alias = source.get("alias")
                if not pipeline_id or not alias:
                    continue
                if alias in on_demand and alias not in execute:
                    results[alias] = on_demand_placeholder(source, opp_ids)
                    continue

                merged_rows: list[dict] = []
                # Keys are stringified because JSON serialization coerces dict
                # keys to strings. Using str keys here matches what JS clients
                # see, so `metadata.per_opp[String(oppId)]` works end-to-end.
                per_opp_meta: dict[str, dict] = {}
                # One read per opportunity -- or ONE for a program-scoped Drive source.
                config = configs_by_alias.get(alias)
                for key, opp_id, tag in pipeline_read_targets(config, opp_ids):
                    try:
                        pipeline_result = pipeline_access.execute_pipeline(pipeline_id, opp_id, config=config)
                        if alias in on_demand:
                            # Ran only to fill the cache an eager pipeline JOINs.
                            continue
                        merged_rows.extend({**row, "opportunity_id": tag} for row in pipeline_result.get("rows", []))
                        per_opp_meta[key] = pipeline_result.get("metadata", {})
                    except Exception as e:
                        logger.exception("Pipeline %s failed for %s", pipeline_id, key)
                        per_opp_meta[key] = {"error": str(e)}

                if alias in on_demand:
                    results[alias] = on_demand_placeholder(source, opp_ids)
                    continue
                results[alias] = {
                    "rows": merged_rows,
                    "metadata": {
                        # pipeline_id is the same across opp_ids (it's the
                        # pipeline definition id, not opp-specific). Surfaced
                        # at alias level so the V2 job handler can look up
                        # full forms in RawVisitCache by (opp, pipeline_id)
                        # without digging into per_opp metadata.
                        "pipeline_id": pipeline_id,
                        "opportunity_ids": list(opp_ids),
                        "per_opp": per_opp_meta,
                        "row_count": len(merged_rows),
                        **read_once_meta(config),
                    },
                }
        finally:
            pipeline_access.close()

        return results

    def _get_hq_pipeline_data(self, definition_id, aliases, period_start, period_end) -> dict[str, dict]:
        """The pipelines of a page over a CommCare project, live or for a snapshot: the project's own stored rows
        read as the verified member (nothing here is a Connect cache), over a run's window where a pipeline opts in.
        """
        from connect_labs.hqdata.models import HQProject
        from connect_labs.hqdata.scope import project_id_from_scope
        from connect_labs.hqdata.workflows import read_sources

        definition = self.get_definition(definition_id)
        if not definition:
            return {}
        project = HQProject.objects.get(pk=project_id_from_scope(self.opportunity_id))
        window = (period_start, period_end) if period_start and period_end else None
        return read_sources(
            self.hq_user,
            project,
            definition,
            aliases=None if aliases is None else set(aliases),
            window=window,
        )

    def get_cached_pipeline_data(
        self,
        definition_id: int,
        opportunity_id: int,
        aliases: list[str] | None = None,
        period_start: str | None = None,
        period_end: str | None = None,
        memo: dict | None = None,
    ) -> dict[str, dict]:
        """Cache-only counterpart of `get_pipeline_data`, scoped to a manifest.

        Used by run completion: the snapshot must freeze the data the user was
        already looking at, so this never executes a pipeline — it only reads
        the processed cache the runner page populated. `aliases` limits the
        read to the pipelines a snapshot contract actually captures (None
        means all of the workflow's sources; the caller should skip calling
        this entirely for an empty manifest).

        When `period_start`/`period_end` are given (a saved run that carries a
        period), any source whose pipeline schema sets `period_scoped: true` is
        re-aggregated to that half-open `[period_start, period_end)` visit-date
        window instead of returning the all-time cache (ace#764) — so each
        weekly snapshot freezes its own slice rather than the whole-program
        total. This still reads from the existing cache (no download/recompute);
        sources without the flag are unaffected.

        Raises PipelineCacheMiss if any required pipeline has no usable cache
        for any of the workflow's opportunities — completion should fail fast
        with "reload the dashboard" rather than snapshot partial data.

        `memo` (a history rebuild's per-batch dict) reuses what does not depend on
        the period across the batch's periods: the definition, the resolved sources
        and configs, each pipeline's `period_scoped` flag, and the rows of every
        source that is NOT period-scoped. A period-scoped source is still re-read
        for each period. None means read everything fresh, as before.
        """

        def _once(key, load):
            if memo is None:
                return load()
            if key not in memo:
                memo[key] = load()
            return memo[key]

        if in_project_scope(self):
            return self._get_hq_pipeline_data(definition_id, aliases, period_start, period_end)

        definition = _once(("definition", definition_id), lambda: self.get_definition(definition_id))
        if not definition:
            return {}

        sources = definition.pipeline_sources
        wanted = None if aliases is None else set(aliases)
        if not sources or (wanted is not None and not any(s.get("alias") in wanted for s in sources)):
            return {}

        # A program-owned workflow may span no opportunities at all when everything it
        # reads is program-scoped (a program Drive source is read once for the program).
        opp_ids = definition.opportunity_ids or ([opportunity_id] if opportunity_id else [])

        # See get_pipeline_data: pipeline records are opportunity-owned
        # regardless of who owns this workflow — don't forward
        # self.organization_id/self.program_id here.
        pipeline_access = PipelineDataAccess(
            request=self.request,
            access_token=self.access_token,
            opportunity_id=opportunity_id,
        )
        pipeline_access.use_sources(sources)

        # Same JOIN-hash resolution as the execute path: cache keys are
        # config-hash-addressed, so the cached read must build configs the
        # exact same way or it will look up the wrong (missing) hash. Resolve
        # over ALL sources (a captured pipeline may JOIN an uncaptured one);
        # the `wanted` filter applies only to what gets read and returned.
        from connect_labs.labs.analysis.utils import resolve_join_hashes
        from connect_labs.workflow.views import _resolve_pipeline_definition, _resolve_pipeline_sources_for_run

        def _resolve_sources():
            ordered, configs = _resolve_pipeline_sources_for_run(
                pipeline_access, sources, opp_ids=opp_ids, request=self.request, access_token=self.access_token
            )
            if configs:
                resolve_join_hashes(configs)
            return ordered, configs

        ordered_sources, configs_by_alias = _once(
            ("pipeline_sources", definition_id, tuple(opp_ids)), _resolve_sources
        )

        want_period = bool(period_start and period_end)

        results: dict[str, dict] = {}
        try:
            for source in ordered_sources:
                pipeline_id = source.get("pipeline_id")
                alias = source.get("alias")
                if not pipeline_id or not alias:
                    continue
                if wanted is not None and alias not in wanted:
                    continue

                # Period-scope this source only when the run carries a period
                # AND the pipeline's own schema opts in via `period_scoped`.
                period_scoped = False
                if want_period:

                    def _is_period_scoped(pipeline_id=pipeline_id):
                        pdef = _resolve_pipeline_definition(
                            pipeline_access,
                            pipeline_id,
                            opp_ids=opp_ids,
                            request=self.request,
                            access_token=self.access_token,
                        )
                        return bool(pdef and (pdef.schema or {}).get("period_scoped"))

                    period_scoped = _once(("period_scoped", pipeline_id), _is_period_scoped)

                # The all-time rows of a source that is not period-scoped are the same
                # for every period of a batch: read once, reused.
                rows_key = ("pipeline_rows", definition_id, alias, tuple(opp_ids))
                if not period_scoped and memo is not None and rows_key in memo:
                    results[alias] = memo[rows_key]
                    continue

                merged_rows: list[dict] = []
                per_opp_meta: dict[str, dict] = {}
                config = configs_by_alias.get(alias)
                # Once per opportunity -- or once for a program-scoped Drive source,
                # exactly as the live page read it (get_pipeline_data).
                for key, opp_id, tag in pipeline_read_targets(config, opp_ids):
                    if period_scoped:
                        cached = pipeline_access.get_period_scoped_pipeline_result(
                            pipeline_id,
                            opp_id,
                            period_start,
                            period_end,
                            config=config,
                        )
                    else:
                        cached = pipeline_access.get_cached_pipeline_result(pipeline_id, opp_id, config=config)
                    if cached is None:
                        raise PipelineCacheMiss(alias, opp_id if opp_id is not None else key, source.get("name", ""))
                    merged_rows.extend({**row, "opportunity_id": tag} for row in cached.get("rows", []))
                    per_opp_meta[key] = cached.get("metadata", {})

                results[alias] = {
                    "rows": merged_rows,
                    "metadata": {
                        "pipeline_id": pipeline_id,
                        "opportunity_ids": list(opp_ids),
                        "per_opp": per_opp_meta,
                        "row_count": len(merged_rows),
                        **read_once_meta(config),
                    },
                }
                if not period_scoped and memo is not None:
                    memo[rows_key] = results[alias]
        finally:
            pipeline_access.close()

        return results

    # -------------------------------------------------------------------------
    # Sharing Methods
    # -------------------------------------------------------------------------

    def share_workflow(self, definition_id: int, scope: str = "global") -> WorkflowDefinitionRecord | None:
        """Share a workflow (make it available to others).

        Sets both the data.is_shared metadata flag AND the record-level public flag
        to make the workflow queryable by others without scope parameters.
        """
        definition = self.get_definition(definition_id)
        if not definition:
            return None

        updated_data = strip_inherited(self.labs_api, {**definition.data, "is_shared": True, "shared_scope": scope})

        # Update the record with public=True so others can query it
        result = self.labs_api.update_record(
            record_id=definition_id,
            experiment=self.EXPERIMENT,
            type="workflow_definition",
            data=updated_data,
            public=True,  # Set ACL flag to make record publicly queryable
        )

        if result:
            return WorkflowDefinitionRecord(
                {
                    "id": result.id,
                    "experiment": result.experiment,
                    "type": result.type,
                    "data": result.data,
                    "opportunity_id": result.opportunity_id,
                }
            )
        return None

    def unshare_workflow(self, definition_id: int) -> WorkflowDefinitionRecord | None:
        """Unshare a workflow (make it private again).

        Sets both the data.is_shared metadata flag to False AND the record-level
        public flag to False to restrict visibility.
        """
        definition = self.get_definition(definition_id)
        if not definition:
            return None

        updated_data = strip_inherited(self.labs_api, {**definition.data, "is_shared": False, "shared_scope": None})

        # Update the record with public=False to restrict access
        result = self.labs_api.update_record(
            record_id=definition_id,
            experiment=self.EXPERIMENT,
            type="workflow_definition",
            data=updated_data,
            public=False,  # Set ACL flag to make record private
        )

        if result:
            return WorkflowDefinitionRecord(
                {
                    "id": result.id,
                    "experiment": result.experiment,
                    "type": result.type,
                    "data": result.data,
                    "opportunity_id": result.opportunity_id,
                }
            )
        return None

    def list_shared_workflows(self, scope: str = "global") -> list[WorkflowDefinitionRecord]:
        """List workflows shared by others."""
        records = self.labs_api.get_records(
            experiment=self.EXPERIMENT,
            type="workflow_definition",
            model_class=WorkflowDefinitionRecord,
            public=True,
        )
        # Filter by scope and is_shared flag
        return [r for r in records if r.is_shared and r.shared_scope == scope]

    def copy_workflow(
        self, definition_id: int, new_name: str | None = None, source_is_public: bool = False
    ) -> WorkflowDefinitionRecord | None:
        """Create a copy of a workflow definition.

        Args:
            definition_id: ID of the workflow to copy
            new_name: Optional new name for the copy (defaults to "Copy of {original_name}")
            source_is_public: If True, fetch the source from public records (for copying shared workflows)

        Returns:
            The newly created workflow definition, or None if source not found
        """
        # Fetch the source definition
        if source_is_public:
            # Fetch from public records (for copying shared workflows)
            records = self.labs_api.get_records(
                experiment=self.EXPERIMENT,
                type="workflow_definition",
                model_class=WorkflowDefinitionRecord,
                public=True,
            )
            source = next((r for r in records if r.id == definition_id), None)
        else:
            source = self.get_definition(definition_id)

        if not source:
            return None

        # Prepare data for the copy (reset sharing flags)
        copied_data = {
            "name": new_name or f"Copy of {source.name}",
            "description": source.description,
            "version": 1,
            "statuses": source.data.get("statuses", []),
            "config": source.data.get("config", {}),
            "pipeline_sources": source.data.get("pipeline_sources", []),
            "opportunity_ids": source.data.get("opportunity_ids", []),
            "is_shared": False,
            "shared_scope": "global",
        }

        # Create the new definition (private by default)
        result = self.labs_api.create_record(
            experiment=self.EXPERIMENT,
            type="workflow_definition",
            data=copied_data,
            public=False,
        )

        new_definition = WorkflowDefinitionRecord(
            {
                "id": result.id,
                "experiment": result.experiment,
                "type": result.type,
                "data": result.data,
                "opportunity_id": result.opportunity_id,
            }
        )

        # Copy render code if exists
        if source_is_public:
            # Fetch render code from public records
            render_records = self.labs_api.get_records(
                experiment=self.EXPERIMENT,
                type="workflow_render_code",
                model_class=WorkflowRenderCodeRecord,
                public=True,
            )
            source_render = next((r for r in render_records if r.data.get("definition_id") == definition_id), None)
        else:
            source_render = self.get_render_code(definition_id)

        if source_render:
            self.save_render_code(new_definition.id, source_render.component_code)

        return new_definition

    # -------------------------------------------------------------------------
    # Chat History Methods
    # -------------------------------------------------------------------------

    def get_chat_history(self, definition_id: int) -> WorkflowChatHistoryRecord | None:
        """Get chat history for a workflow definition."""
        records = self.labs_api.get_records(
            experiment=self.EXPERIMENT,
            type="workflow_chat_history",
            model_class=WorkflowChatHistoryRecord,
        )
        definition_id_int = int(definition_id)
        for record in records:
            record_def_id = record.data.get("definition_id")
            if record_def_id is not None and int(record_def_id) == definition_id_int:
                return record
        return None

    def get_chat_messages(self, definition_id: int) -> list[dict]:
        """Get chat messages for a workflow definition."""
        record = self.get_chat_history(definition_id)
        return record.messages if record else []

    def save_chat_history(self, definition_id: int, messages: list[dict]) -> WorkflowChatHistoryRecord:
        """Save chat history for a workflow definition."""
        now = datetime.now(timezone.utc).isoformat()
        definition_id_int = int(definition_id)
        existing = self.get_chat_history(definition_id_int)

        data = {
            "definition_id": definition_id_int,
            "messages": messages,
            "updated_at": now,
        }

        if existing:
            data["created_at"] = existing.data.get("created_at", now)
            result = self.labs_api.update_record(
                record_id=existing.id,
                experiment=self.EXPERIMENT,
                type="workflow_chat_history",
                data=data,
            )
        else:
            data["created_at"] = now
            result = self.labs_api.create_record(
                experiment=self.EXPERIMENT,
                type="workflow_chat_history",
                data=data,
            )

        return WorkflowChatHistoryRecord(
            {
                "id": result.id,
                "experiment": result.experiment,
                "type": result.type,
                "data": result.data,
                "opportunity_id": result.opportunity_id,
            }
        )

    def add_chat_message(self, definition_id: int, role: str, content: str) -> bool:
        """Add a single message to the chat history."""
        messages = self.get_chat_messages(definition_id)
        messages.append({"role": role, "content": content})
        self.save_chat_history(definition_id, messages)
        return True

    def clear_chat_history(self, definition_id: int) -> bool:
        """Clear chat history for a workflow definition."""
        existing = self.get_chat_history(definition_id)
        if existing:
            self.save_chat_history(definition_id, [])
            return True
        return False

    # -------------------------------------------------------------------------
    # Worker Data Methods
    # -------------------------------------------------------------------------

    def get_workers(self, opportunity_id: int) -> list[dict]:
        """
        Get workers for an opportunity from Connect API.

        Returns:
            List of worker dicts with username, name, visit_count, last_active,
            suspended, suspension_date. Note: visit_count is not in the v2
            serializer; it will default to 0 unless the serializer is
            extended on the production side.
        """
        from connect_labs.labs.integrations.connect.export_client import ExportAPIError, export_failure_level
        from connect_labs.labs.integrations.connect.factory import get_export_client

        endpoint = f"/export/opportunity/{opportunity_id}/user_data/"
        try:
            with get_export_client(
                opportunity_id=opportunity_id,
                access_token=self.access_token,
                timeout=60.0,
            ) as client:
                records = client.fetch_all(endpoint)
        except ExportAPIError as e:
            logger.log(export_failure_level(e), f"Failed to fetch workers for opp {opportunity_id}: {e}")
            return []

        workers = []
        for row in records:
            username = row.get("username")
            if not username:
                continue
            worker = {
                "username": str(username),
                "name": str(row.get("name") or username),
                "visit_count": int(row.get("total_visits") or 0),
                "last_active": str(row["last_active"]) if row.get("last_active") else None,
            }
            # Pass through any other fields the v2 serializer happens to include.
            # suspended/suspension_date power the FLW-suspended badge on the
            # daily-summary reports (Program 217) -- suspension_reason is NOT
            # in this export.
            for key in (
                "phone_number",
                "approved_visits",
                "flagged_visits",
                "rejected_visits",
                "email",
                "suspended",
                "suspension_date",
            ):
                if row.get(key) is not None:
                    worker[key] = row[key]
            workers.append(worker)

        return workers


# =============================================================================
# Pipeline Data Access
# =============================================================================


class SemanticRegistryDataAccess(BaseDataAccess):
    """CRUD for semantic registries, with validation on the write path.

    The read path is deliberately dumb and the WRITE path is where the safety is.
    On disk, a bad registry could not reach production without passing CI; in the
    database there is no CI, so `create_registry` and `update_registry` refuse
    anything `validate_registry` rejects. Saving a registry that cannot compile
    would take the dashboard down at the next load with a raw driver error, and
    the person who broke it would not be the person who sees it.
    """

    EXPERIMENT = "semantic"
    RECORD_TYPE = "semantic_registry"

    def list_registries(self, include_shared: bool = True) -> list[SemanticRegistryRecord]:
        """Registries this caller owns, plus shared ones.

        Shared defaults ON here where pipelines default it OFF: a registry is the
        thing you are most likely to want to reuse across programmes rather than
        re-derive, which is the whole reason it is a shareable record.
        """
        records = self.labs_api.get_records(
            experiment=self.EXPERIMENT,
            type=self.RECORD_TYPE,
            model_class=SemanticRegistryRecord,
        )
        if include_shared:
            seen = {r.id for r in records}
            for r in self.labs_api.get_records(
                experiment=self.EXPERIMENT,
                type=self.RECORD_TYPE,
                model_class=SemanticRegistryRecord,
                public=True,
            ):
                if r.id not in seen:
                    records.append(r)
        return records

    def get_registry(self, registry_id: int, **home_scope) -> SemanticRegistryRecord | None:
        """Read a registry by id -- in its HOME scope when the binding names one.

        `home_scope` is at most one of organization_id / program_id / opportunity_id,
        taken from the workflow's `registry_source`. Without it the read runs in this
        accessor's own scope, which is the workflow's -- and since reads are an exact
        scope match, a registry owned by the organization is invisible from an
        opportunity-owned workflow. That is why "shared" registries could be listed
        (`list_registries` merges public records in) yet never bound.
        """
        if home_scope.get("public") is True:
            # Shared by its owner: readable by anyone signed in, editable only in its
            # home scope. This is what lets a synthetic report compute from the real
            # report's registry for a viewer with no access to the real programme.
            return self.labs_api.get_public_record_by_id(
                registry_id, experiment=self.EXPERIMENT, type=self.RECORD_TYPE, model_class=SemanticRegistryRecord
            )
        scope = {k: v for k, v in home_scope.items() if k in REGISTRY_HOME_SCOPE_KEYS and v is not None}
        try:
            record = self.labs_api.get_record_by_id(
                registry_id,
                experiment=self.EXPERIMENT,
                type=self.RECORD_TYPE,
                model_class=SemanticRegistryRecord,
                **scope,
            )
        except LabsAPIError as exc:
            if exc.status_code != 404:
                raise
            record = None
        if record is not None:
            return record
        # Not found in that scope -- but the record may since have been made PUBLIC
        # by its owner, and a binding written before then still names the org scope.
        # Connect answers an org-scoped read with a 404 to anyone who is not a
        # member of that org, so a shared registry bound as {registry_id, org} was
        # unreadable to every outside viewer (#2216: workflow 19778's popover).
        # Retrying the same id as a public record cannot leak a private one: with no
        # scope the server serves public records only.
        return self.labs_api.get_public_record_by_id(
            registry_id, experiment=self.EXPERIMENT, type=self.RECORD_TYPE, model_class=SemanticRegistryRecord
        )

    def create_registry(
        self,
        name: str,
        properties: dict,
        indicators: dict,
        deployment: dict | None = None,
        description: str = "",
        is_shared: bool = False,
    ) -> SemanticRegistryRecord:
        from connect_labs.semantic import tables
        from connect_labs.semantic.validation import assert_registry_valid

        # A property that interpolates from a registry table gets its sql generated here, so
        # the stored formula always matches the stored table (no-op when none is declared).
        properties = tables.fill(properties)
        assert_registry_valid(properties, indicators, deployment)

        data = {
            "name": name,
            "description": description,
            "version": 1,
            "properties": properties,
            "indicators": indicators,
            "deployment": deployment or {},
            "is_shared": is_shared,
            "shared_scope": "global",
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        # `is_shared` is only meaningful if the RECORD is public: the data flag alone
        # listed a registry nobody outside its scope could read.
        result = self.labs_api.create_record(
            experiment=self.EXPERIMENT,
            type=self.RECORD_TYPE,
            data=data,
            public=bool(is_shared),
        )
        return SemanticRegistryRecord(
            {
                "id": result.id,
                "experiment": self.EXPERIMENT,
                "type": self.RECORD_TYPE,
                "data": data,
                "opportunity_id": self.opportunity_id,
            }
        )

    def update_registry(
        self,
        registry_id: int,
        name: str | None = None,
        description: str | None = None,
        properties: dict | None = None,
        indicators: dict | None = None,
        deployment: dict | None = None,
        is_shared: bool | None = None,
    ) -> SemanticRegistryRecord | None:
        """Patch a registry. Any change to the DEFINITION bumps the version.

        Validation runs against the MERGED result, never against the fragment that
        was sent: a change to `properties` alone can invalidate an indicator that
        references a property it just renamed away, and validating the patch in
        isolation would wave that through.
        """
        from connect_labs.semantic.validation import assert_registry_valid

        existing = self.get_registry(registry_id)
        if not existing:
            return None

        data = existing.data.copy()
        definition_changed = False

        if name is not None:
            data["name"] = name
        if description is not None:
            data["description"] = description
        if is_shared is not None:
            data["is_shared"] = is_shared
        if properties is not None:
            from connect_labs.semantic import tables

            properties = tables.fill(properties)  # see create_registry
        for key, value in (("properties", properties), ("indicators", indicators), ("deployment", deployment)):
            if value is not None:
                data[key] = value
                definition_changed = True

        if definition_changed:
            assert_registry_valid(data["properties"], data["indicators"], data.get("deployment"))
            data["version"] = data.get("version", 1) + 1
        data["updated_at"] = datetime.now(timezone.utc).isoformat()

        self.labs_api.update_record(
            registry_id,
            experiment=self.EXPERIMENT,
            type=self.RECORD_TYPE,
            data=data,
            # Sharing sets the record's public flag, so a shared registry can be READ by
            # the workflows that bind it from other scopes; unsharing clears it.
            **({"public": bool(is_shared)} if is_shared is not None else {}),
        )
        return SemanticRegistryRecord(
            {
                "id": registry_id,
                "experiment": self.EXPERIMENT,
                "type": self.RECORD_TYPE,
                "data": data,
                "opportunity_id": self.opportunity_id,
            }
        )

    def get_registry_in_scope(self, registry_id: int) -> SemanticRegistryRecord | None:
        """Read a registry ONLY in this accessor's own scope -- no public fallback.

        This is the read that proves write access before a delete. Connect answers
        a scoped read with a 404 to anyone who is not a member of that scope, so a
        hit here means the caller may write the record. `get_registry` would also
        return a SHARED registry read from outside its scope, which proves nothing
        about who may delete it.
        """
        try:
            return self.labs_api.get_record_by_id(
                registry_id,
                experiment=self.EXPERIMENT,
                type=self.RECORD_TYPE,
                model_class=SemanticRegistryRecord,
            )
        except LabsAPIError as exc:
            if exc.status_code != 404:
                raise
            return None

    def delete_registry(self, registry_id: int) -> None:
        self.labs_api.delete_record(registry_id)


class RegistryBindingsUnknown(Exception):
    """Could not establish which workflows bind a registry -- so it must not be deleted."""


def find_registry_bindings(access_token: str, registry_id: int, scopes: list[dict]) -> list[dict]:
    """Every workflow definition, in `scopes`, whose `registry_source` binds `registry_id`.

    `scopes` is a list of single-key scope dicts (`{"opportunity_id": 5}`, ...);
    `{}` means the PUBLIC (shared) definitions. Reads are an exact scope match, so
    there is no one query for "every workflow that binds this": each scope is read
    on its own. Any scope that cannot be read raises `RegistryBindingsUnknown` --
    a delete gated on this must fail closed, never treat "could not look" as
    "nothing there".
    """
    from concurrent.futures import ThreadPoolExecutor

    from django.db import connections

    registry_id = int(registry_id)

    def _scan(scope: dict) -> list[dict]:
        try:
            with WorkflowDataAccess(access_token=access_token, **scope) as wda:
                try:
                    if scope:
                        records = wda.labs_api.get_records(
                            experiment=wda.EXPERIMENT, type="workflow_definition", model_class=WorkflowDefinitionRecord
                        )
                    else:
                        records = wda.labs_api.get_records(
                            experiment=wda.EXPERIMENT,
                            type="workflow_definition",
                            model_class=WorkflowDefinitionRecord,
                            public=True,
                        )
                finally:
                    wda.labs_api.close()
        except Exception as exc:  # noqa: BLE001 -- re-raised as the one error a caller must handle
            label = ", ".join(f"{k}={v}" for k, v in scope.items()) or "public"
            raise RegistryBindingsUnknown(f"could not read the workflows in scope {label}: {exc}") from exc
        finally:
            # The labs-only path and the audit trail use the ORM from this worker thread.
            connections.close_all()
        hits = []
        for record in records:
            bound = (record.registry_source or {}).get("registry_id")
            try:
                matches = bound is not None and int(bound) == registry_id
            except (TypeError, ValueError):
                matches = False
            if matches:
                hits.append({"workflow_id": record.id, "name": record.name, "scope": dict(scope) or "public"})
        return hits

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(_scan, scopes))
    seen, out = set(), []
    for hits in results:
        for hit in hits:
            if hit["workflow_id"] not in seen:
                seen.add(hit["workflow_id"])
                out.append(hit)
    return sorted(out, key=lambda h: h["workflow_id"])


class PipelineDataAccess(BaseDataAccess):
    """
    Data access layer for pipelines.

    Handles pipeline definitions, render code, chat history, and execution.
    """

    EXPERIMENT = "pipeline"

    # `{pipeline_id: home scope}` -- pipelines this accessor reads where they LIVE
    # rather than in its own scope. Set with `use_sources()` from a workflow's
    # pipeline_sources; every definition read goes through `get_definition`, so
    # execution, cached reads and config building all honour it.
    pipeline_homes: dict[int, dict] = {}

    # CommCare HQ token for executing cchq_forms / cchq_cases pipelines with no browser
    # session (passed by headless callers such as the visit-cache warm). None keeps the
    # old behaviour: such pipelines need `request`.
    cchq_access_token: str | None = None

    def __init__(self, *args, cchq_access_token: str | None = None, **kwargs):
        super().__init__(*args, **kwargs)
        self.cchq_access_token = cchq_access_token

    def use_sources(self, sources) -> "PipelineDataAccess":
        """Read each referenced pipeline in its home scope. Returns self, for chaining."""
        self.pipeline_homes = pipeline_homes_for(sources)
        return self

    # -------------------------------------------------------------------------
    # Pipeline Definition Methods
    # -------------------------------------------------------------------------

    def list_definitions(
        self, include_shared: bool = False, opportunity_id: int | None = None
    ) -> list[PipelineDefinitionRecord]:
        """List pipeline definitions.

        ``opportunity_id`` re-scopes this one call, so a program-scoped caller can
        sweep its member opportunities on a single client. Pipeline definitions are
        OPPORTUNITY-owned, so a program-scoped list returns nothing (#1302).
        """
        records = self.labs_api.get_records(
            experiment=self.EXPERIMENT,
            type="pipeline_definition",
            model_class=PipelineDefinitionRecord,
            opportunity_id=opportunity_id,
        )

        if include_shared:
            shared_records = self.labs_api.get_records(
                experiment=self.EXPERIMENT,
                type="pipeline_definition",
                model_class=PipelineDefinitionRecord,
                public=True,
            )
            seen_ids = {r.id for r in records}
            for r in shared_records:
                if r.id not in seen_ids:
                    records.append(r)

        return records

    def get_definition(self, definition_id: int) -> PipelineDefinitionRecord | None:
        """Get a pipeline definition by ID -- in its home scope when a source named one."""
        home = self.pipeline_homes.get(int(definition_id)) if definition_id is not None else None
        if home and home.get("public"):
            # Shared by its owner: read by anyone signed in, whatever their scope.
            return self.labs_api.get_public_record_by_id(
                definition_id,
                experiment=self.EXPERIMENT,
                type="pipeline_definition",
                model_class=PipelineDefinitionRecord,
            )
        return self.labs_api.get_record_by_id(
            definition_id,
            experiment=self.EXPERIMENT,
            type="pipeline_definition",
            model_class=PipelineDefinitionRecord,
            **(home or {}),
        )

    def create_definition(
        self,
        name: str,
        description: str,
        schema: dict,
        render_code: str = "",
        created_by: int | None = None,
    ) -> PipelineDefinitionRecord:
        """Create a new pipeline definition."""
        definition_data = {
            "name": name,
            "description": description,
            "version": 1,
            "schema": schema,
            "is_shared": False,
            "shared_scope": "global",
        }
        if created_by is not None:
            definition_data["created_by"] = created_by

        result = self.labs_api.create_record(
            experiment=self.EXPERIMENT,
            type="pipeline_definition",
            data=definition_data,
        )

        definition_id = result.id

        if render_code:
            render_result = self.labs_api.create_record(
                experiment=self.EXPERIMENT,
                type="pipeline_render_code",
                data={
                    "definition_id": definition_id,
                    "component_code": render_code,
                    "version": 1,
                },
            )
            definition_data["render_code_id"] = render_result.id
            self.labs_api.update_record(
                definition_id,
                experiment=self.EXPERIMENT,
                type="pipeline_definition",
                data=definition_data,
            )

        return PipelineDefinitionRecord(
            {
                "id": definition_id,
                "experiment": self.EXPERIMENT,
                "type": "pipeline_definition",
                "data": definition_data,
                "opportunity_id": self.opportunity_id,
            }
        )

    def update_definition(
        self,
        definition_id: int,
        name: str | None = None,
        description: str | None = None,
        schema: dict | None = None,
    ) -> PipelineDefinitionRecord | None:
        """Update a pipeline definition."""
        existing = self.get_definition(definition_id)
        if not existing:
            return None

        data = existing.data.copy()

        if name is not None:
            data["name"] = name
        if description is not None:
            data["description"] = description
        if schema is not None:
            data["schema"] = schema
            data["version"] = data.get("version", 1) + 1

        self.labs_api.update_record(
            definition_id,
            experiment=self.EXPERIMENT,
            type="pipeline_definition",
            data=data,
        )

        return PipelineDefinitionRecord(
            {
                "id": definition_id,
                "experiment": self.EXPERIMENT,
                "type": "pipeline_definition",
                "data": data,
                "opportunity_id": self.opportunity_id,
            }
        )

    def delete_definition(self, definition_id: int) -> None:
        """Delete a pipeline definition."""
        self.labs_api.delete_record(definition_id)

    # -------------------------------------------------------------------------
    # Pipeline Render Code Methods
    # -------------------------------------------------------------------------

    def get_render_code(self, definition_id: int) -> PipelineRenderCodeRecord | None:
        """Get render code for a pipeline definition."""
        definition = self.get_definition(definition_id)
        if not definition or not definition.render_code_id:
            return None

        return self.labs_api.get_record_by_id(
            definition.render_code_id,
            experiment=self.EXPERIMENT,
            type="pipeline_render_code",
            model_class=PipelineRenderCodeRecord,
        )

    def save_render_code(self, definition_id: int, component_code: str) -> PipelineRenderCodeRecord:
        """Save render code for a pipeline definition."""
        definition = self.get_definition(definition_id)
        if not definition:
            raise ValueError(f"Pipeline definition {definition_id} not found")

        if definition.render_code_id:
            existing = self.labs_api.get_record_by_id(
                definition.render_code_id,
                experiment=self.EXPERIMENT,
                type="pipeline_render_code",
            )
            if existing:
                data = existing.data.copy()
                data["component_code"] = component_code
                data["version"] = data.get("version", 1) + 1

                self.labs_api.update_record(
                    definition.render_code_id,
                    experiment=self.EXPERIMENT,
                    type="pipeline_render_code",
                    data=data,
                )

                return PipelineRenderCodeRecord(
                    {
                        "id": definition.render_code_id,
                        "experiment": self.EXPERIMENT,
                        "type": "pipeline_render_code",
                        "data": data,
                        "opportunity_id": self.opportunity_id,
                    }
                )

        render_data = {
            "definition_id": definition_id,
            "component_code": component_code,
            "version": 1,
        }

        result = self.labs_api.create_record(
            experiment=self.EXPERIMENT,
            type="pipeline_render_code",
            data=render_data,
        )

        # Update definition with render_code_id
        def_data = definition.data.copy()
        def_data["render_code_id"] = result.id
        self.labs_api.update_record(
            definition_id,
            experiment=self.EXPERIMENT,
            type="pipeline_definition",
            data=def_data,
        )

        return PipelineRenderCodeRecord(
            {
                "id": result.id,
                "experiment": self.EXPERIMENT,
                "type": "pipeline_render_code",
                "data": render_data,
                "opportunity_id": self.opportunity_id,
            }
        )

    # -------------------------------------------------------------------------
    # Sharing Methods
    # -------------------------------------------------------------------------

    def share_pipeline(self, definition_id: int, scope: str = "global") -> PipelineDefinitionRecord | None:
        """Share a pipeline (make it available to others).

        Sets both the data.is_shared metadata flag AND the record-level public flag
        to make the pipeline queryable by others without scope parameters.
        """
        definition = self.get_definition(definition_id)
        if not definition:
            return None

        data = definition.data.copy()
        data["is_shared"] = True
        data["shared_scope"] = scope

        # Update the record with public=True so others can query it
        result = self.labs_api.update_record(
            definition_id,
            experiment=self.EXPERIMENT,
            type="pipeline_definition",
            data=data,
            public=True,  # Set ACL flag to make record publicly queryable
        )

        if result:
            return PipelineDefinitionRecord(
                {
                    "id": result.id,
                    "experiment": self.EXPERIMENT,
                    "type": "pipeline_definition",
                    "data": result.data,
                    "opportunity_id": self.opportunity_id,
                }
            )
        return None

    def unshare_pipeline(self, definition_id: int) -> PipelineDefinitionRecord | None:
        """Unshare a pipeline (make it private again).

        Sets both the data.is_shared metadata flag to False AND the record-level
        public flag to False to restrict visibility.
        """
        definition = self.get_definition(definition_id)
        if not definition:
            return None

        data = definition.data.copy()
        data["is_shared"] = False
        data["shared_scope"] = None

        # Update the record with public=False to restrict access
        result = self.labs_api.update_record(
            definition_id,
            experiment=self.EXPERIMENT,
            type="pipeline_definition",
            data=data,
            public=False,  # Set ACL flag to make record private
        )

        if result:
            return PipelineDefinitionRecord(
                {
                    "id": result.id,
                    "experiment": self.EXPERIMENT,
                    "type": "pipeline_definition",
                    "data": result.data,
                    "opportunity_id": self.opportunity_id,
                }
            )
        return None

    def list_shared_pipelines(self, scope: str = "global") -> list[PipelineDefinitionRecord]:
        """List pipelines shared by others."""
        records = self.labs_api.get_records(
            experiment=self.EXPERIMENT,
            type="pipeline_definition",
            model_class=PipelineDefinitionRecord,
            public=True,
        )
        return [r for r in records if r.is_shared and r.shared_scope == scope]

    def copy_pipeline(
        self, definition_id: int, new_name: str | None = None, source_is_public: bool = False
    ) -> PipelineDefinitionRecord | None:
        """Create a copy of a pipeline definition.

        Args:
            definition_id: ID of the pipeline to copy
            new_name: Optional new name for the copy (defaults to "Copy of {original_name}")
            source_is_public: If True, fetch the source from public records (for copying shared pipelines)

        Returns:
            The newly created pipeline definition, or None if source not found
        """
        # Fetch the source definition
        if source_is_public:
            # Fetch from public records (for copying shared pipelines)
            records = self.labs_api.get_records(
                experiment=self.EXPERIMENT,
                type="pipeline_definition",
                model_class=PipelineDefinitionRecord,
                public=True,
            )
            source = next((r for r in records if r.id == definition_id), None)
        else:
            source = self.get_definition(definition_id)

        if not source:
            return None

        # Prepare data for the copy (reset sharing flags)
        copied_data = {
            "name": new_name or f"Copy of {source.name}",
            "description": source.description,
            "version": 1,
            "schema": source.schema,
            "is_shared": False,
            "shared_scope": "global",
        }

        # Create the new definition (private by default)
        result = self.labs_api.create_record(
            experiment=self.EXPERIMENT,
            type="pipeline_definition",
            data=copied_data,
            public=False,
        )

        return PipelineDefinitionRecord(
            {
                "id": result.id,
                "experiment": self.EXPERIMENT,
                "type": "pipeline_definition",
                "data": result.data,
                "opportunity_id": self.opportunity_id,
            }
        )

    # -------------------------------------------------------------------------
    # Chat History Methods
    # -------------------------------------------------------------------------

    def get_chat_history(self, definition_id: int) -> list[dict]:
        """Get chat history for a pipeline definition."""
        records = self.labs_api.get_records(
            experiment=self.EXPERIMENT,
            type="pipeline_chat_history",
            model_class=PipelineChatHistoryRecord,
        )
        for record in records:
            if record.data.get("definition_id") == definition_id:
                return record.data.get("messages", [])
        return []

    def add_chat_message(self, definition_id: int, role: str, content: str) -> None:
        """Add a message to chat history."""
        records = self.labs_api.get_records(
            experiment=self.EXPERIMENT,
            type="pipeline_chat_history",
            model_class=PipelineChatHistoryRecord,
        )

        existing_record = None
        for record in records:
            if record.data.get("definition_id") == definition_id:
                existing_record = record
                break

        message = {
            "role": role,
            "content": content,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }

        if existing_record:
            data = existing_record.data.copy()
            messages = data.get("messages", [])
            messages.append(message)
            data["messages"] = messages
            data["updated_at"] = datetime.now(timezone.utc).isoformat()

            self.labs_api.update_record(
                existing_record.id,
                experiment=self.EXPERIMENT,
                type="pipeline_chat_history",
                data=data,
            )
        else:
            self.labs_api.create_record(
                experiment=self.EXPERIMENT,
                type="pipeline_chat_history",
                data={
                    "definition_id": definition_id,
                    "messages": [message],
                    "created_at": datetime.now(timezone.utc).isoformat(),
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                },
            )

    def clear_chat_history(self, definition_id: int) -> None:
        """Clear chat history for a pipeline definition."""
        records = self.labs_api.get_records(
            experiment=self.EXPERIMENT,
            type="pipeline_chat_history",
            model_class=PipelineChatHistoryRecord,
        )

        for record in records:
            if record.data.get("definition_id") == definition_id:
                data = record.data.copy()
                data["messages"] = []
                data["updated_at"] = datetime.now(timezone.utc).isoformat()

                self.labs_api.update_record(
                    record.id,
                    experiment=self.EXPERIMENT,
                    type="pipeline_chat_history",
                    data=data,
                )
                break

    # -------------------------------------------------------------------------
    # Pipeline Execution
    # -------------------------------------------------------------------------

    def _analysis_pipeline(self, pipeline_cls, *, cchq: bool = False):
        """The analysis pipeline for whoever this data access acts as.

        Over a CommCare project there is no Connect token and no web session to take one from:
        the pipeline runs as the verified member (``local_only_user``) and refuses every source but
        that project's own rows.
        """
        if in_project_scope(self):
            return pipeline_cls(None, local_only_user=self.user)
        if self.request is not None:
            return pipeline_cls(self.request)
        if cchq:
            return pipeline_cls(access_token=self.access_token, cchq_access_token=self.cchq_access_token)
        return pipeline_cls(access_token=self.access_token)

    def execute_pipeline(self, definition_id: int, opportunity_id: int, config=None) -> dict:
        """
        Execute a pipeline and return results.

        Contract: this method never raises. On any failure (pipeline not
        found, missing schema, analysis error) it returns the same shape
        as the success case with `metadata["error"]` populated and an empty
        `rows` list. Callers iterating over multiple opportunities should
        inspect `result["metadata"].get("error")` to detect per-opp failures
        rather than wrapping the call in try/except.

        Args:
            definition_id: Pipeline definition labs-record id.
            opportunity_id: Opportunity to scope this pipeline run to.
            config: Optional pre-built `AnalysisPipelineConfig`. When the
                caller is orchestrating multiple sibling pipelines and has
                already resolved cross-pipeline JOIN config_hashes via
                `resolve_join_hashes`, pass that config here. Without this,
                a fresh `_schema_to_config` call rebuilds the config and
                drops any resolved JOIN hashes — leading to "resolved_config_hash
                not set" SQL build errors at execute time. Falls back to
                fresh parsing when omitted (backwards-compatible).
        Returns:
            Dict with keys:
                "rows": list of row dicts (empty on failure)
                "metadata": dict with at least one of:
                    - {"row_count", "from_cache", "pipeline_name", "terminal_stage"} on success
                    - {"error": <str>} on failure
        """
        from connect_labs.labs.analysis.pipeline import AnalysisPipeline

        definition = self.get_definition(definition_id)
        if not definition:
            return {"rows": [], "metadata": {"error": "Pipeline not found"}}

        schema = definition.schema
        if not schema:
            return {"rows": [], "metadata": {"error": "Pipeline has no schema"}}

        try:
            # Use the pre-resolved config if the caller passed one (multi-
            # pipeline orchestration path); otherwise build a fresh one.
            if config is None:
                config = self._schema_to_config(schema, definition_id)

            # Execute pipeline using the AnalysisPipeline.
            # Works with either a Django request (web UI path) or a bare access_token
            # (MCP server path, which has no browser session).
            pipeline = self._analysis_pipeline(AnalysisPipeline, cchq=True)
            result = pipeline.stream_analysis_ignore_events(config, opportunity_id)

            rows = self._serialize_pipeline_rows(result)
            metadata = {
                "row_count": len(rows),
                "from_cache": getattr(result, "from_cache", False),
                "pipeline_id": definition_id,
                "pipeline_name": definition.name,
                "terminal_stage": schema.get("terminal_stage", "visit_level"),
            }
            # Surfaced when a raw-visit refetch came back suspiciously smaller
            # than what was already cached and got rejected in favor of the
            # previous (larger, still-good) data — see
            # SQLBackend.stream_raw_visits / fetch_raw_visits and
            # AnalysisPipeline.stream_analysis. Render code can check this the
            # same way it already checks metadata.auth_error, to show a
            # dismissible warning banner rather than silently serving data
            # that's quietly out of date.
            result_metadata = getattr(result, "metadata", None)
            raw_fetch_anomaly = result_metadata.get("raw_fetch_anomaly") if isinstance(result_metadata, dict) else None
            if raw_fetch_anomaly:
                metadata["raw_fetch_anomaly"] = raw_fetch_anomaly
            return {"rows": rows, "metadata": metadata}

        except Exception as e:
            logger.exception("Pipeline execution failed")
            # Tag CCHQ auth errors specifically so the FE can show
            # "Authorize CommCare HQ" instead of a generic error message.
            from connect_labs.labs.integrations.commcare.api_client import CCHQAuthError

            error_meta = {"error": str(e)}
            if isinstance(e, CCHQAuthError):
                error_meta["auth_error"] = "commcare_hq"
                error_meta["auth_error_domain"] = e.domain
                error_meta["auth_authorize_url"] = "/labs/commcare/initiate/"
            return {"rows": [], "metadata": error_meta}

    def get_cached_pipeline_result(
        self,
        definition_id: int,
        opportunity_id: int,
        config=None,
        username: str | None = None,
        limit: int | None = None,
    ) -> dict | None:
        """Read a pipeline's processed cache without executing anything.

        The cache-only counterpart of `execute_pipeline`, used by run
        completion: snapshots must capture the data the user was already
        looking at, never trigger a fresh download/recompute inside a web
        request (a 100k-visit opp takes many minutes and has OOM-killed
        workers). Returns the same `{"rows", "metadata"}` shape as
        `execute_pipeline` on a hit, or None when nothing usable is cached
        (caller decides how to surface the miss).

        `username` and `limit` narrow the read to one worker's rows and at most that
        many (`AnalysisPipeline.get_cached_result_only`).
        """
        from connect_labs.labs.analysis.pipeline import AnalysisPipeline

        definition = self.get_definition(definition_id)
        if not definition:
            return None
        schema = definition.schema
        if not schema:
            return None

        try:
            if config is None:
                config = self._schema_to_config(schema, definition_id)
            pipeline = self._analysis_pipeline(AnalysisPipeline)
            result = pipeline.get_cached_result_only(config, opportunity_id, username=username, limit=limit)
            if result is None:
                return None
            rows = self._serialize_pipeline_rows(result)
            return {
                "rows": rows,
                "metadata": {
                    "row_count": len(rows),
                    "from_cache": True,
                    "pipeline_id": definition_id,
                    "pipeline_name": definition.name,
                    "terminal_stage": schema.get("terminal_stage", "visit_level"),
                },
            }
        except Exception:
            logger.exception("Cached pipeline read failed for pipeline %s opp %s", definition_id, opportunity_id)
            return None

    def get_period_scoped_pipeline_result(
        self,
        definition_id: int,
        opportunity_id: int,
        date_from: str | None,
        date_to: str | None,
        config=None,
    ) -> dict | None:
        """Read a pipeline result re-aggregated to a `[date_from, date_to)`
        visit-date window from the EXISTING cache (ace#764).

        The period-scoped counterpart of `get_cached_pipeline_result`. Used by
        saved-run snapshots whose template marks a pipeline `period_scoped` so
        each run freezes its own period instead of the whole-program total. Like
        the cache read it never downloads or recomputes from source — it re-runs
        the FLW GROUP BY over the already-cached visits with a date predicate
        (cheap, bounded, writes nothing). The window is excluded from the config
        hash, so the same cache slot serves every period. Returns `{"rows",
        "metadata"}` on a hit, or None on a cache miss (caller surfaces it the
        same way as a `get_cached_pipeline_result` miss).
        """
        from connect_labs.labs.analysis.pipeline import AnalysisPipeline

        definition = self.get_definition(definition_id)
        if not definition:
            return None
        schema = definition.schema
        if not schema:
            return None

        try:
            if config is None:
                config = self._schema_to_config(schema, definition_id)
            # Window is query-time only (excluded from config hash), so setting
            # it here does not move the cache key the join-resolution already
            # used — the raw-visit slot is found identically.
            config.date_from = date_from or ""
            config.date_to = date_to or ""
            pipeline = self._analysis_pipeline(AnalysisPipeline)
            result = pipeline.get_period_scoped_result_only(config, opportunity_id)
            if result is None:
                return None
            rows = self._serialize_pipeline_rows(result)
            return {
                "rows": rows,
                "metadata": {
                    "row_count": len(rows),
                    "from_cache": True,
                    "period_scoped": True,
                    "date_from": config.date_from,
                    "date_to": config.date_to,
                    "pipeline_id": definition_id,
                    "pipeline_name": definition.name,
                    "terminal_stage": schema.get("terminal_stage", "visit_level"),
                },
            }
        except Exception:
            logger.exception(
                "Period-scoped pipeline read failed for pipeline %s opp %s", definition_id, opportunity_id
            )
            return None

    def execute_pipeline_from_schema(self, schema: dict, opportunity_id: int, alias: str = "pipeline") -> dict:
        """Execute a pipeline directly from a schema dict (no DB lookup).

        Used by server-side job handlers that import their own PIPELINE_SCHEMAS
        and need to fetch data without going through the browser round-trip.

        Args:
            schema: raw schema dict (same format as PIPELINE_SCHEMAS[n]["schema"])
            opportunity_id: opportunity to fetch data for
            alias: used as the cache experiment name (use the pipeline alias for stable caching)
        """
        from connect_labs.labs.analysis.pipeline import AnalysisPipeline

        if not self.request:
            return {"rows": [], "metadata": {"error": "Request object required for pipeline execution"}}

        try:
            # Use a deterministic fake definition_id for cache experiment naming
            fake_id = abs(hash(alias)) % 900000 + 100000
            config = self._schema_to_config(schema, fake_id)
            pipeline = AnalysisPipeline(self.request)
            result = pipeline.stream_analysis_ignore_events(config, opportunity_id)
            rows = self._serialize_pipeline_rows(result)
            return {
                "rows": rows,
                "metadata": {
                    "row_count": len(rows),
                    "from_cache": getattr(result, "from_cache", False),
                    "alias": alias,
                },
            }
        except Exception as e:
            logger.error(f"Pipeline schema execution failed (alias={alias}): {e}", exc_info=True)
            return {"rows": [], "metadata": {"error": str(e)}}

    def _serialize_pipeline_rows(self, result) -> list:
        """Convert pipeline result rows to serializable dicts.

        Delegates to the module-level `serialize_pipeline_row` so this payload
        and the live SSE payload share one key set (ace#1657).
        """
        if not hasattr(result, "rows"):
            return []
        return [serialize_pipeline_row(row) for row in result.rows]

    def _schema_to_config(self, schema: dict, definition_id: int):
        """Convert JSON schema to AnalysisPipelineConfig."""
        from connect_labs.labs.analysis.config import (
            AnalysisPipelineConfig,
            CacheStage,
            DataSourceConfig,
            FieldComputation,
            HistogramComputation,
            JoinConfig,
        )
        from connect_labs.labs.analysis.person_keys import person_name_key, person_phone_key

        # Transform registry
        transform_registry = {
            "kg_to_g": lambda x: (
                int(float(x) * 1000) if x and str(x).replace(".", "").replace("-", "").isdigit() else None
            ),
            "float": lambda x: float(x) if x else None,
            "int": lambda x: int(float(x)) if x else None,
            # Integerize a decimal string by rounding to nearest (vs `int`, which
            # truncates). Use for jitter-noised ordinals, e.g. followup_number
            # 2.897 -> 3. `round_int` is an explicit alias of `round`.
            "round": lambda x: round(float(x)) if x else None,
            "round_int": lambda x: round(float(x)) if x else None,
            "date": None,
            "string": lambda x: str(x) if x else None,
            # GPS-string parsing for "lat lon altitude accuracy" packed format.
            # The MBW data model packs all four into one form field; v3's window
            # fields need lat/lon as separate float columns.
            "gps_lat": lambda x: float(x.split()[0]) if x and isinstance(x, str) and len(x.split()) >= 2 else None,
            "gps_lon": lambda x: float(x.split()[1]) if x and isinstance(x, str) and len(x.split()) >= 2 else None,
            # Match the same person across forms without sending their name or phone number.
            "person_name_key": person_name_key,
            "person_phone_key": person_phone_key,
        }

        def get_transform(name):
            if not name:
                return None
            # Fail loud on an unknown transform name rather than silently treating
            # it as a no-op (the old `.get()` returned None for typos, so a
            # mis-named transform passed values through untransformed — exactly
            # how a jittered ordinal reached render code un-integerized, #958).
            # `date` is a registered no-op (value None), so a KeyError here means
            # a genuinely unknown name.
            if name not in transform_registry:
                raise ValueError(
                    f"Unknown pipeline transform {name!r}. Known transforms: {sorted(transform_registry)}"
                )
            return transform_registry[name]

        # Extractor registry — multi-path / multi-input field computations
        # that the path/transform machinery can't express. Schemas reference
        # by name (string); only the cchq cache loader currently consumes
        # extractors (SQL builders ignore them on aggregated queries).
        from datetime import date

        def _v1_mbw_age(visit_dict: dict) -> str:
            """v1-fidelity mother age: DOB-derived if mother_dob is parseable,
            else fall back to recorded age fields. Mirrors
            `extract_mother_metadata_from_forms` line 615-629 in v1.

            Receives the visit_dict wrapper (form_json + base fields), same
            shape produced by both cchq_cache_loader and
            SQLBackend._process_visit_level. The actual cchq form payload
            sits under `form_json`.
            """
            form_json = visit_dict.get("form_json", {}) if isinstance(visit_dict, dict) else {}
            form = form_json.get("form", {}) if isinstance(form_json, dict) else {}
            md = form.get("mother_details", {}) if isinstance(form, dict) else {}
            if not isinstance(md, dict):
                return ""
            mother_dob = md.get("mother_dob") or ""
            if mother_dob:
                try:
                    dob = date.fromisoformat(str(mother_dob)[:10])
                    today = date.today()
                    age_years = today.year - dob.year - ((today.month, today.day) < (dob.month, dob.day))
                    return str(age_years)
                except (ValueError, TypeError):
                    pass
            return md.get("age_in_years_rounded") or md.get("mothers_age") or ""

        # MBW visit-type create flags + completion flags. v1 uses these to
        # determine which visits a mother is scheduled for and which were
        # completed. JS-side follow-up classification consumes the schedules
        # list shape produced by `_mbw_visit_schedules`.
        _MBW_VISIT_CREATE_FLAGS = {
            "ANC Visit": "create_antenatal_visit",
            "Postnatal Delivery Visit": "create_postnatal_visit",
            "1 Week Visit": "create_one_two_visit",
            "1 Month Visit": "create_one_month_visit",
            "3 Month Visit": "create_three_month_visit",
            "6 Month Visit": "create_six_month_visit",
        }

        def _mbw_visit_schedules(visit_dict: dict) -> list:
            """v1-fidelity expected-visits extraction. Walks var_visit_1..6
            on the registration form, filters out blocks where the create
            flag isn't set, and returns a list of schedule dicts the JS
            follow-up adapter can match against actual visits.

            Receives the visit_dict wrapper (form_json + base fields). The
            actual cchq form payload sits under `form_json`.
            """
            form_json = visit_dict.get("form_json", {}) if isinstance(visit_dict, dict) else {}
            form = form_json.get("form", {}) if isinstance(form_json, dict) else {}
            if not isinstance(form, dict):
                return []
            schedules = []
            for i in range(1, 7):
                var_visit = form.get(f"var_visit_{i}")
                if not isinstance(var_visit, dict):
                    continue
                visit_type = var_visit.get("visit_type", "")
                create_flag_name = _MBW_VISIT_CREATE_FLAGS.get(visit_type)
                if create_flag_name and str(var_visit.get(create_flag_name, "")) != "1":
                    continue
                schedules.append(
                    {
                        "visit_type": visit_type,
                        "visit_date_scheduled": var_visit.get("visit_date_scheduled", ""),
                        "visit_expiry_date": var_visit.get("visit_expiry_date", ""),
                        "mother_case_id": var_visit.get("mother_case_id", ""),
                    }
                )
            return schedules

        extractor_registry = {
            "v1_mbw_age": _v1_mbw_age,
            "mbw_visit_schedules": _mbw_visit_schedules,
        }

        def get_extractor(name):
            if not name:
                return None
            return extractor_registry.get(name)

        fields = []
        for field_def in schema.get("fields", []):
            fields.append(
                FieldComputation(
                    name=field_def["name"],
                    path=field_def.get("path", ""),
                    paths=field_def.get("paths"),
                    conditional_paths=field_def.get("conditional_paths"),
                    aggregation=field_def.get("aggregation", "first"),
                    transform=get_transform(field_def.get("transform")),
                    description=field_def.get("description", ""),
                    default=field_def.get("default"),
                    filter_path=field_def.get("filter_path", ""),
                    filter_paths=field_def.get("filter_paths"),
                    filter_value=field_def.get("filter_value", ""),
                    filter_op=field_def.get("filter_op", "eq"),
                    pre_aggregate_by=field_def.get("pre_aggregate_by", ""),
                    pre_aggregation=field_def.get("pre_aggregation", "first"),
                    pre_aggregate_attribute_to=field_def.get("pre_aggregate_attribute_to", ""),
                    extractor=get_extractor(field_def.get("extractor")),
                )
            )

        histograms = []
        for hist_def in schema.get("histograms", []):
            histograms.append(
                HistogramComputation(
                    name=hist_def["name"],
                    path=hist_def.get("path", ""),
                    paths=hist_def.get("paths"),
                    lower_bound=hist_def["lower_bound"],
                    upper_bound=hist_def["upper_bound"],
                    num_bins=hist_def["num_bins"],
                    bin_name_prefix=hist_def.get("bin_name_prefix", ""),
                    transform=get_transform(hist_def.get("transform")),
                    description=hist_def.get("description", ""),
                    include_out_of_range=hist_def.get("include_out_of_range", True),
                )
            )

        terminal_stage = CacheStage.VISIT_LEVEL
        if schema.get("terminal_stage") == "aggregated":
            terminal_stage = CacheStage.AGGREGATED
        elif schema.get("terminal_stage") == "entity":
            terminal_stage = CacheStage.ENTITY

        # Composite / multiple groupings (entity stage). A schema declaring them
        # without a terminal_stage means the entity stage -- they mean nothing else.
        from connect_labs.labs.analysis.config import groupings_from_schema

        group_by, groupings = groupings_from_schema(schema)
        if (group_by or groupings) and not schema.get("terminal_stage"):
            terminal_stage = CacheStage.ENTITY

        # Parse data source config
        data_source_dict = schema.get("data_source") or {}
        from connect_labs.labs.analysis.backends.sql.ocs_fetcher import ocs_api_key_for
        from connect_labs.labs.integrations.ocs.ocs_tokens import (
            OCSTokenError,
            current_mcp_caller,
            get_valid_ocs_access_token,
        )

        mcp_ocs_caller = current_mcp_caller()
        mcp_ocs_bearer = ""
        if (
            mcp_ocs_caller is not None
            and data_source_dict.get("type") == "ocs_sessions"
            and not data_source_dict.get("api_key")
        ):
            try:
                mcp_ocs_bearer = get_valid_ocs_access_token(mcp_ocs_caller)
            except OCSTokenError as e:
                raise ValueError(
                    f"This pipeline reads Open Chat Studio sessions, which an MCP call reads with your own "
                    f"OCS access: {e}"
                ) from e
        data_source = DataSourceConfig(
            type=data_source_dict.get("type", "connect_csv"),
            form_name=data_source_dict.get("form_name", ""),
            app_id=data_source_dict.get("app_id", ""),
            app_id_source=data_source_dict.get("app_id_source", ""),
            gs_app_id=data_source_dict.get("gs_app_id", ""),
            experiment_id=data_source_dict.get("experiment_id", ""),
            # Credential comes from CONFIGURATION, never from a stored schema.
            # A workflow template is version-controlled source and a stored
            # schema is a database row a user can read; a key written into
            # either is a key that leaks, and one committed to git stays in
            # history after it is removed. A schema may still name an explicit
            # key to reach a NON-default OCS instance; when it does not, use
            # the configured one. (2026-09-07: the interviews_reporting_v2
            # template carried a live OCS key inline since 2026-06-30.)
            # Under an MCP call the server's key is never used: the pipeline reads
            # OCS as the caller (ocs_tokens.current_mcp_caller).
            # An ocs_participants source reads with the login its stamp names, never a key.
            api_key=(
                ""
                if data_source_dict.get("type") == "ocs_participants"
                else ocs_api_key_for(data_source_dict, mcp_caller=mcp_ocs_caller)
            ),
            ocs_team=data_source_dict.get("ocs_team", ""),
            session_detail=data_source_dict.get("session_detail", False),
            bearer_token=mcp_ocs_bearer,
            endpoint=data_source_dict.get("endpoint", ""),
            case_type=data_source_dict.get("case_type", ""),
            form_lookback_days=data_source_dict.get("form_lookback_days", 0) or 0,
            domain=data_source_dict.get("domain", ""),
            project_id=data_source_dict.get("project_id", 0) or 0,
            store_kind=data_source_dict.get("store_kind", ""),
            xmlns=data_source_dict.get("xmlns", ""),
            incremental=False if data_source_dict.get("incremental") is None else data_source_dict.get("incremental"),
            file_id=data_source_dict.get("file_id", ""),
            folder_id=data_source_dict.get("folder_id", ""),
            file_pattern=data_source_dict.get("file_pattern", ""),
            username_column=data_source_dict.get("username_column", ""),
            date_column=data_source_dict.get("date_column", ""),
            null_values=data_source_dict.get("null_values") or [""],
            columns=data_source_dict.get("columns"),
            authorization=data_source_dict.get("authorization") or {},
        )
        if in_project_scope(self) and data_source.type == "hq_store":
            # Over a CommCare project a stored schema cannot name another project: the scope this data
            # access was opened for (and the member proven for) is the only project it reads. getattr,
            # because hqdata.pipelines.config_for calls this with no self at all.
            from connect_labs.hqdata.scope import project_id_from_scope

            data_source.project_id = project_id_from_scope(self.opportunity_id)

        # Window fields (e.g., distance_from_prev_case_visit_m via lag_haversine).
        # Each entry references already-extracted fields by name — config-level
        # validation in AnalysisPipelineConfig.__post_init__ catches dangling refs.
        from connect_labs.labs.analysis.config import WindowFieldComputation

        window_fields = []
        for wf_def in schema.get("window_fields", []):
            window_fields.append(
                WindowFieldComputation(
                    name=wf_def["name"],
                    operation=wf_def.get("operation", "lag_haversine"),
                    partition_by=wf_def.get("partition_by", ""),
                    order_by=wf_def.get("order_by", ""),
                    lat_field=wf_def.get("lat_field", ""),
                    lon_field=wf_def.get("lon_field", ""),
                    description=wf_def.get("description", ""),
                )
            )

        # Cross-pipeline joins. Each entry pulls fields from a sibling
        # pipeline's computed cache. `resolved_config_hash` stays empty here —
        # the orchestrator must populate it via `resolve_join_hashes` (or an
        # equivalent walk) once sibling configs are constructed, because
        # resolution requires knowing the sibling's full config to hash it.
        joins = []
        for j_def in schema.get("joins", []):
            joins.append(
                JoinConfig(
                    from_alias=j_def["from_alias"],
                    local_key=j_def["local_key"],
                    remote_key_field=j_def["remote_key_field"],
                    fields=list(j_def.get("fields", [])),
                )
            )

        return AnalysisPipelineConfig(
            grouping_key=schema.get("grouping_key", "username"),
            fields=fields,
            histograms=histograms,
            filters=schema.get("filters", {}),
            date_field=schema.get("date_field", "visit_date"),
            experiment=f"pipeline_{definition_id}",
            terminal_stage=terminal_stage,
            linking_field=schema.get("linking_field", "entity_id"),
            data_source=data_source,
            window_fields=window_fields,
            extracted_filters=schema.get("extracted_filters", []),
            joins=joins,
            group_by=group_by,
            groupings=groupings,
            # Discriminate the raw-visit cache by pipeline id so multiple
            # pipelines for the same opp don't clobber each other (#116).
            pipeline_id=definition_id,
        )


# =============================================================================
# Cross-workflow reader for program_admin_report (spec §5.5)
# =============================================================================


def get_saved_runs_for_program_report(
    wda: "WorkflowDataAccess | None" = None,
    *,
    watched_sources: list[dict],
    window_start,
    window_end,
    access_token: str | None = None,
    request=None,
) -> list[dict]:
    """For each (opp_id, workflow_definition_id) pair in ``watched_sources``,
    return every completed run whose ``completed_at`` falls within
    ``[window_start, window_end]``.

    Returns a list of ``{opportunity_id, workflow_definition_id, runs:
    list[WorkflowRunRecord]}`` entries. A source with no completed runs in
    the window still appears with ``runs=[]`` so the caller can render a
    "no run" cell.

    The window is inclusive on both ends. ``completed_at`` is compared as
    parsed datetime; bad/missing timestamps are skipped.

    Window bounds are coerced to UTC if naive so comparison against
    Connect's TZ-aware ``completed_at`` doesn't raise TypeError.
    """
    from datetime import datetime, timezone

    def _to_utc(dt_):
        if dt_ is None:
            return None
        if dt_.tzinfo is None:
            return dt_.replace(tzinfo=timezone.utc)
        return dt_.astimezone(timezone.utc)

    ws = _to_utc(window_start)
    we = _to_utc(window_end)

    def _within(completed_at_str):
        if not completed_at_str:
            return False
        try:
            ts = datetime.fromisoformat(completed_at_str.replace("Z", "+00:00"))
        except ValueError:
            return False
        ts = _to_utc(ts)
        return ws <= ts <= we

    # Per-source WDA so list_runs is scoped to the watched opp. A single
    # opp-less WDA would hit the LabsRecord API with no scope param and
    # return only public records, which workflow_runs are not — silently
    # producing an empty rollup. Caller can pass ``wda`` (with no opp scope)
    # for the legacy single-source path; if so we still re-scope per source
    # by minting a fresh WDA per loop iteration.
    if access_token is None and wda is not None:
        access_token = getattr(wda, "access_token", None)

    out = []
    for source in watched_sources:
        opp_id = source["opportunity_id"]
        def_id = source["workflow_definition_id"]
        scoped_wda = WorkflowDataAccess(
            request=request,
            access_token=access_token,
            opportunity_id=opp_id,
        )
        try:
            all_runs = scoped_wda.list_runs(definition_id=def_id)
        finally:
            scoped_wda.close()
        matched = [
            r for r in all_runs if r.opportunity_id == opp_id and r.status == "completed" and _within(r.completed_at)
        ]
        out.append(
            {
                "opportunity_id": opp_id,
                "workflow_definition_id": def_id,
                "runs": matched,
            }
        )
    return out
