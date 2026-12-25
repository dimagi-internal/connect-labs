"""MCP tools for the labs synthetic-data system."""

from __future__ import annotations

import functools
import json
import logging
import os
import re
import tempfile
import time
from contextvars import ContextVar
from typing import Any

import httpx
from django.conf import settings

from connect_labs.labs.integrations.connect.api_client import LabsRecordAPIClient
from connect_labs.labs.synthetic.access import (
    labs_only_program_denied_reason,
    labs_only_target_denied_reason,
    real_opp_fixtures_denied_reason,
)
from connect_labs.labs.synthetic.bundle import read_bundle
from connect_labs.labs.synthetic.clone_from_prod import (
    _streams_profiles,
    generate_cohort,
    generate_opp_from_bundle,
    generate_opps_bulk,
)
from connect_labs.labs.synthetic.cohort import CohortSpec
from connect_labs.labs.synthetic.gdrive import DriveClient
from connect_labs.labs.synthetic.generator.fixtures.engine import generate as _generate
from connect_labs.labs.synthetic.generator.fixtures.fidelity import compare, compare_to_source
from connect_labs.labs.synthetic.generator.fixtures.form_flow import FormFlowError
from connect_labs.labs.synthetic.generator.fixtures.manifest import (
    Manifest,
    ManifestValidationError,
    NormalDistribution,
    UniformDistribution,
)
from connect_labs.labs.synthetic.generator.fixtures.profiler import profile as _profile
from connect_labs.labs.synthetic.generator.fixtures.schema_loader import (
    parse_form_schema_from_app_json,
    parse_form_schemas_from_app_json,
)
from connect_labs.labs.synthetic.generator.fixtures.stream_profile import fetch_visits as _fetch_visits
from connect_labs.labs.synthetic.generator.fixtures.stream_profile import profile_text as _profile_text
from connect_labs.labs.synthetic.generator.io.uploader import copy_generated_folder, upload_and_register
from connect_labs.labs.synthetic.invalidation import invalidate_synthetic_caches
from connect_labs.labs.synthetic.models import SyntheticOpportunity
from connect_labs.labs.synthetic.prod_export import _fetch_endpoint
from connect_labs.labs.synthetic.provenance import is_generated, mark_generated, replays_real_cases
from connect_labs.labs.synthetic.provisioning import register_labs_only_opp
from connect_labs.labs.synthetic.registry import invalidate_cache
from connect_labs.labs.synthetic.visit_count import resync_visit_count
from connect_labs.utils.dimagi_user import DIMAGI_DOMAINS

from ..connect_token import require_connect_token
from ..progress import NULL_PROGRESS
from ..tool_registry import MCPToolError, get_tool, register

logger = logging.getLogger(__name__)

# user_id -> (monotonic timestamp, accessible opportunity ids). Short-lived: long
# enough to cover one bulk operation, short enough that a real membership change
# is picked up promptly.
_ACCESS_CACHE: dict[int, tuple[float, set[int]]] = {}
_ACCESS_CACHE_TTL_SECONDS = 60
# (user_id, opportunity_id) -> (timestamp, granted). Shares the access cache's
# clock so a bulk operation costs at most one probe per opportunity. Only a
# CONFIRMED GRANT is ever stored — see _production_grants_access.
_PROBE_CACHE: dict[tuple, tuple[float, bool]] = {}
# user_id -> org labels the accessible set was derived from. Diagnostic only,
# never a permission input: it is what lets a denial say which identity's org
# tree produced the set (connect-labs#1195).
_ORG_LABEL_CACHE: dict[int, list[str]] = {}


def _accessible_opp_ids_for_user(user) -> set[int]:
    """Return the set of opportunity IDs the user has Connect access to.

    The labs UI's ``registry.accessible_opp_ids(request)`` reads the org
    data the OAuth callback stashed in the user's session. MCP tools don't
    have a request, so we fetch the same data fresh from production using
    the user's stored Connect access token. This is the same upstream
    endpoint (``/export/opp_org_program_list/``) the OAuth callback hits.

    Returns an empty set if the user has no Connect token. If the upstream call
    itself fails this raises UPSTREAM_ERROR rather than returning empty: an empty
    set means "denied", and reporting a network blip as a denial sends the caller
    hunting for an access problem that does not exist.

    The result is cached briefly per user. A bulk operation gates every opportunity
    it touches, and without this an 11-opp cohort made 11 full production org-list
    round-trips purely to authorize — 11 chances for one blip to fail the whole run.
    """
    from connect_labs.labs.integrations.connect.oauth import fetch_user_organization_data

    try:
        token = require_connect_token(user)
    except MCPToolError:
        return set()

    key = getattr(user, "id", None)
    now = time.monotonic()
    if key is not None:
        cached = _ACCESS_CACHE.get(key)
        if cached is not None and (now - cached[0]) < _ACCESS_CACHE_TTL_SECONDS:
            return cached[1]

    # require_connect_token(user) returned this token FOR this user, so the owner is proven.
    org_data = fetch_user_organization_data(token, owner=getattr(user, "username", None))
    if org_data is None:
        # Distinguish "we could not ask" from "you may not". Collapsing the two
        # made a transient upstream blip surface as a confident PERMISSION_DENIED
        # naming a specific opportunity the caller demonstrably owns.
        raise MCPToolError(
            "UPSTREAM_ERROR",
            "Could not reach production Connect to check opportunity access. "
            "This is not a permission denial — retry.",
        )

    ids = {int(o["id"]) for o in org_data.get("opportunities", []) if o.get("id") is not None}
    if key is not None:
        _ACCESS_CACHE[key] = (now, ids)
        _ORG_LABEL_CACHE[key] = [
            str(o.get("slug") or o.get("name"))
            for o in org_data.get("organizations", [])
            if o.get("slug") or o.get("name")
        ]
    return ids


def _production_grants_access(user, opportunity_id: int) -> bool:
    """Ask production Connect whether this caller may read this opportunity.

    The accessible-opportunity list is a local COPY of a decision production owns
    and enforces on every export call. When that copy is incomplete the honest move
    is to ask the authority rather than infer from the copy: a 200 here means the
    caller genuinely has access; anything else leaves the denial standing.

    This can only ever GRANT access production itself confirms — it can never
    override a denial — so it is strictly safer than trusting a partial list.

    Needed because the list really is partial: it returned 273 entries whose lowest
    id was 948, so every older opportunity looked inaccessible, while labs_context
    listed those same opportunities and production served their exports 200 OK
    (connect-labs#1195).
    """
    try:
        token = require_connect_token(user)
    except MCPToolError:
        return False

    key = (getattr(user, "id", None), opportunity_id)
    now = time.monotonic()
    cached = _PROBE_CACHE.get(key)
    if cached is not None and (now - cached[0]) < _ACCESS_CACHE_TTL_SECONDS:
        return cached[1]

    # Reuse `_fetch_endpoint` rather than hand-rolling the request: it is the exact
    # call the profiler already makes successfully against this endpoint, including
    # follow_redirects=True, which production needs (see the note in
    # integrations/connect/export_client.py — a redirect there is not a denial, but a
    # bare httpx.get reads one as a non-200 and denies a caller who does have access).
    try:
        detail = _fetch_endpoint(settings.CONNECT_PRODUCTION_URL, opportunity_id, "", token)
        granted = bool(detail)
    except Exception:  # noqa: BLE001 — an unreachable or refusing authority is not a grant
        logger.info("Access probe did not confirm opportunity_id=%s; leaving the denial in place", opportunity_id)
        granted = False

    # Cache the GRANT only. A denial is the answer we are least sure of — it is
    # what a transient 404, a redirect, or a slow upstream all look like — and
    # caching it applies one bad reply to the rest of the TTL. That is how an
    # 11-opp cohort refused all 11 opportunities the single-opp tool profiled
    # fine seconds either side, and why re-driving the run could not recover
    # inside 60s: the retry was answered from the cache, never from production
    # (connect-labs#1195). Re-probing a denial costs one request against the
    # authority; replaying it costs the whole run.
    if granted:
        _PROBE_CACHE[key] = (now, granted)
    return granted


def _labs_only_access(user, opportunity_id: int) -> bool:
    """True if ``opportunity_id`` is a labs-only opp the user may use; False if it is not labs-only.

    Raises PERMISSION_DENIED for a labs-only opp outside the user's ``allowed_domains``: that row
    is the whole security boundary for the local-backend namespace, so no other path may grant it.
    """
    opp = SyntheticOpportunity.objects.filter(opportunity_id=opportunity_id, labs_only=True).first()
    if opp is None:
        return False
    if opp.is_accessible_to(user):
        return True
    raise MCPToolError(
        "PERMISSION_DENIED",
        f"labs-only opportunity_id {opportunity_id} is not permitted for your account "
        f"(scoped by allowed_domains).",
    )


def _require_session_opportunity_access(user, opportunity_id: int, session_opp_ids: set[int]) -> None:
    """The web pages' check: ``_require_opportunity_access`` against the SESSION's org data.

    Every other labs page authorizes against ``get_org_data(request)`` -- the org/program/opportunity
    list the OAuth callback stored in the session -- and the clone form already listed its choices
    from it. Asking production for the whole list again cost a page ~7 s for one click
    (connect-labs#3481). Production still enforces access on every export call the job makes with
    the person's own token. Internal only: no tool schema can reach it, so the MCP tools keep their
    own fresh check.

    Unlike the MCP path this never asks production about an opportunity outside the list: the page
    only offers what the list holds, so anything else is refused here, without an outbound call.
    """
    if _labs_only_access(user, opportunity_id):
        return
    if int(opportunity_id) in session_opp_ids:
        return
    raise MCPToolError(
        "PERMISSION_DENIED",
        f"You do not have access to opportunity {opportunity_id} in Connect. If you were given it "
        "since you signed in, sign out of labs and back in to refresh your opportunities.",
    )


def _require_opportunity_access(user, opportunity_id: int) -> None:
    """Raise PERMISSION_DENIED if the user has no access to ``opportunity_id``.

    Two paths are accepted:
    1. The opp is a registered labs-only ``SyntheticOpportunity`` and the user
       clears its ACCESS model (``is_accessible_to`` — scoped by ``allowed_domains``
       with Dimagi-internal + creator carve-outs). Labs-only opps route to the
       local backend with no Connect membership behind them, so this is the sole
       security boundary. The ``view_synthetic_opps`` UI toggle is intentionally
       NOT sufficient on its own — otherwise any opted-in user could reach another
       tenant's labs-only opp regardless of ``allowed_domains``.
    2. The opp is a real Connect opp in the user's live membership data. Empty set
       (no token, upstream failure) is treated as "no access" so an unauthenticated
       caller can't slip a write through.
    """
    # Path 1 — registered labs-only opp. Gated by the synthetic ACCESS model
    # (allowed_domains, with Dimagi-internal + creator carve-outs). This is the
    # security boundary for the local-backend namespace; the `view_synthetic_opps`
    # UI toggle is deliberately NOT sufficient on its own — otherwise any opted-in
    # user could reach another tenant's labs-only opp regardless of allowed_domains.
    if _labs_only_access(user, opportunity_id):
        return

    # Path 2 — a real Connect opp the caller is a member of. (An id without a
    # registered labs-only row is not a labs-only opp, so it must clear real
    # Connect membership.)
    accessible = _accessible_opp_ids_for_user(user)
    if opportunity_id not in accessible:
        # The list is only a copy — production is the authority, and it enforces this
        # on every export call anyway. Ask it before turning a partial list into a
        # permission decision (connect-labs#1195).
        if _production_grants_access(user, opportunity_id):
            return

        # Say how big the set was. "Not in your accessible set" is indistinguishable
        # between "production says you may not touch this opportunity" and "we asked
        # and got back nothing useful" — and the second one sends people hunting for
        # a permissions problem that does not exist (connect-labs#1195, where the same
        # opportunity profiles fine through the single-opp tool seconds later).
        sample = sorted(accessible)[:8]
        # Name the identity the call actually resolved to. "Not in your accessible
        # set" is equally true when the caller lacks access and when the call ran
        # as a DIFFERENT identity than the caller believes — a second PAT, another
        # labs account — and from outside the two are indistinguishable. That
        # ambiguity, not the access decision, is what made connect-labs#1195 cost
        # days: production answered consistently for each identity throughout,
        # while the error named neither.
        who = getattr(user, "username", None) or getattr(user, "email", None) or f"user_id={getattr(user, 'id', '?')}"
        orgs = _ORG_LABEL_CACHE.get(getattr(user, "id", None), [])
        logger.warning(
            "Access denied for opportunity_id=%s as labs user %s — accessible set had %d entries "
            "(sample: %s) derived from orgs: %s",
            opportunity_id,
            who,
            len(accessible),
            sample,
            orgs or "(none reported)",
        )
        detail = (
            "your accessible set came back EMPTY, which usually means the upstream "
            "opportunity list could not be read rather than that you lack access"
            if not accessible
            else f"{len(accessible)} opportunities are visible to you"
        )
        org_note = f", via orgs: {', '.join(orgs)}" if orgs else ""
        raise MCPToolError(
            "PERMISSION_DENIED",
            f"opportunity_id {opportunity_id} is not in your accessible set ({detail}), "
            f"and production Connect did not confirm access to it. "
            f"This call resolved to labs user {who!r}{org_note} — if that is not the account you "
            f"expected, the token in use belongs to someone else.",
        )


def _require_labs_only_target(user, opportunity_id) -> None:
    """Refuse to write generated data onto ``opportunity_id`` unless it is the caller's to write.

    See ``labs_only_target_denied_reason``: labs-only ids only, and an existing opp
    must already be accessible to the caller.
    """
    reason = labs_only_target_denied_reason(user, opportunity_id)
    if reason:
        raise MCPToolError("PERMISSION_DENIED", reason)


def _require_fixture_target(user, opportunity_id) -> None:
    """Access to ``opportunity_id``, and Dimagi staff when it is a real Connect opportunity.

    Registering, repointing, reloading or turning off fixtures for a REAL opp changes what
    every member of it is served (``real_opp_fixtures_denied_reason``); membership alone
    lets one member do that to everyone else.
    """
    _require_opportunity_access(user, opportunity_id)
    reason = real_opp_fixtures_denied_reason(user, opportunity_id)
    if reason:
        raise MCPToolError("PERMISSION_DENIED", reason)


def _require_labs_only_program(user, program_id) -> None:
    """Refuse to file an opp under a labs-only program the caller cannot already see."""
    reason = labs_only_program_denied_reason(user, program_id)
    if reason:
        raise MCPToolError("PERMISSION_DENIED", reason)


# A queued profiling job's result is a manifest built from a real opportunity, so it
# is readable only by whoever queued it. Celery hands any task's result to anyone
# holding its id, so the owner is written down HERE, at enqueue, before the worker
# can possibly finish. The TTL outlives the Celery result backend's default (1 day).
_PROFILE_OWNER_KEY = "synthetic_profile_owner:{task_id}"

# Modelled case timelines (labs/synthetic/generator/fixtures/case_model.py). This was
# "mirror", which shipped each real case lightly perturbed; the switch is the same and
# the old name still works, but what ships now is cases SAMPLED from models.
_CASE_TIMELINES_PARAM = {
    "type": "boolean",
    "default": False,
    "description": (
        "Model each worker's caseload and each case's timeline, so the clone follows cases "
        "over time like the source does: every worker keeps its number of cases and their "
        "lengths, and each case's growth, spacing, constants (birth weight, date of birth) "
        "and outcomes are drawn from models of the real cases -- a slow grower is as likely "
        "to die as in the source. Every case is NEW: no real case, date or rare answer is "
        "copied. Use it when an analysis follows individual cases (growth curves, outcomes "
        "by trajectory). Default false: the faster field-by-field profile."
    ),
}
_MIRROR_ALIAS_PARAM = {
    "type": "boolean",
    "default": False,
    "description": "Old name for case_timelines; does the same thing.",
}
_PROFILE_OWNER_TTL_SECONDS = 7 * 24 * 3600


def _admit_profile(user, *, kind: str, opportunity_ids: list[int], args: dict) -> dict[str, Any] | None:
    """Apply the per-person profiling limits (``mcp.profile_limits``) before queueing.

    Returns the response for an identical job already running -- hand it back instead
    of queueing the same work twice -- or None to go ahead. Raises RATE_LIMITED.
    """
    from .. import profile_limits
    from ..visit_access import caller_restricted

    existing = profile_limits.admit(
        user, kind=kind, opportunity_ids=opportunity_ids, args=args, restricted=caller_restricted()
    )
    if existing is None:
        return None
    return {
        "task_id": existing,
        "deduplicated": True,
        "note": "An identical profiling job of yours is already running; this is its task_id.",
        "poll_with": "synthetic_profile_status",
    }


def _new_profile_task_id(user, *, kind: str = "", opportunity_ids: list[int] = (), args: dict | None = None) -> str:
    import uuid

    from django.core.cache import cache

    from .. import profile_limits

    task_id = str(uuid.uuid4())
    cache.set(_PROFILE_OWNER_KEY.format(task_id=task_id), getattr(user, "id", None), _PROFILE_OWNER_TTL_SECONDS)
    # Counted before the job is queued, so it holds its slot from the start.
    profile_limits.record(user, task_id, kind=kind, opportunity_ids=list(opportunity_ids), args=args or {})
    return task_id


def _set_job_owner(user, task_id: str) -> None:
    from django.core.cache import cache

    cache.set(_PROFILE_OWNER_KEY.format(task_id=task_id), getattr(user, "id", None), _PROFILE_OWNER_TTL_SECONDS)


# ---------------------------------------------------------------------------
# Heavy tools run on the worker (connect_labs.labs.synthetic.tasks.run_synthetic_tool)
# ---------------------------------------------------------------------------

#: How long a tool waits for its job before handing back a job id instead. Under the
#: web tier's 600s request cap, with room for the reply.
_WAIT_SECONDS = 480

_WAIT_PARAM = {
    "type": "boolean",
    "default": True,
    "description": (
        "true (default): wait for the result, up to 8 minutes, then return a task_id to poll with "
        "synthetic_job_status if it is still running. false: return the task_id at once."
    ),
}

_on_worker: ContextVar[bool] = ContextVar("labs_synthetic_on_worker", default=False)


def _runs_on_worker(fn):
    """Run this tool's work as a background job on the worker, not in the web request.

    The tool's reply is unchanged: by default it waits for the job and returns its
    result. Only on the worker (run_on_this_worker) does the body itself run.
    """

    @functools.wraps(fn)
    def tool(user, *, wait: bool = True, **kwargs):
        # Only a call arriving over HTTP is moved: that is the web request this keeps
        # the work out of. In-process callers (the worker itself, management commands,
        # tests) run the body directly, as they always have.
        if _on_worker.get() or not _in_web_request():
            return fn(user, **kwargs)
        kwargs.pop("progress", None)  # the worker reports its own progress
        return _run_on_worker(user, fn.__name__, kwargs, wait=wait)

    tool.runs_on_worker = fn
    return tool


def _in_web_request() -> bool:
    """True when this tool call arrived over HTTP (the MCP endpoint)."""
    try:
        from fastmcp.server.dependencies import get_http_request

        get_http_request()
    except Exception:  # noqa: BLE001 -- no HTTP request: in-process call
        return False
    return True


def _run_on_worker(user, tool_name: str, arguments: dict, *, wait: bool) -> dict[str, Any]:
    import uuid

    from celery.result import AsyncResult

    from config import celery_app
    from connect_labs.labs.synthetic.tasks import run_synthetic_tool

    from ..visit_access import caller_restricted

    task_id = str(uuid.uuid4())
    _set_job_owner(user, task_id)
    run_synthetic_tool.apply_async(
        kwargs={
            "tool_name": tool_name,
            "arguments": arguments,
            "user_id": user.pk,
            "restricted": caller_restricted(),
        },
        task_id=task_id,
    )
    queued = {"task_id": task_id, "state": "QUEUED", "poll_with": "synthetic_job_status"}
    if not wait:
        return queued
    result = AsyncResult(task_id, app=celery_app)
    deadline = time.monotonic() + _WAIT_SECONDS
    while not result.ready() and time.monotonic() < deadline:
        time.sleep(1)
    if not result.ready():
        return {**queued, "state": result.state, "note": "Still running. Poll synthetic_job_status with task_id."}
    if result.failed():
        error = result.result
        if isinstance(error, MCPToolError):
            raise error
        raise MCPToolError("UPSTREAM_ERROR", f"{tool_name} failed on the worker: {error}")
    value = result.result
    return {**value, "task_id": task_id} if isinstance(value, dict) else {"value": value, "task_id": task_id}


def run_on_this_worker(tool_name: str, user, arguments: dict, *, progress=NULL_PROGRESS):
    """The worker side of _run_on_worker: run the tool's own body, as ``user``."""
    tool = get_tool(tool_name)
    if tool is None or not hasattr(tool.handler, "runs_on_worker"):
        raise MCPToolError("NOT_FOUND", f"{tool_name} is not a tool that runs on the worker")
    reset = _on_worker.set(True)
    try:
        kwargs = dict(arguments)
        if tool.wants_progress:
            kwargs["progress"] = progress
        return tool.handler(user=user, **kwargs)
    finally:
        _on_worker.reset(reset)


def _profile_task_owned_by(user, task_id: str) -> bool:
    from django.core.cache import cache

    owner = cache.get(_PROFILE_OWNER_KEY.format(task_id=task_id))
    return owner is not None and owner == getattr(user, "id", None)


@register(
    name="synthetic_register",
    description=(
        "Register or update a synthetic-opportunity entry. Set enabled=True "
        "to make labs serve fixtures from the given GDrive folder for this "
        "opportunity_id; set enabled=False to disable without deleting."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "opportunity_id": {"type": "integer"},
            "gdrive_folder_id": {"type": "string"},
            "enabled": {"type": "boolean", "default": True},
            "label": {"type": ["string", "null"], "default": None},
        },
        "required": ["opportunity_id", "gdrive_folder_id"],
        "additionalProperties": False,
    },
    is_write=True,
)
def synthetic_register(
    user,
    *,
    opportunity_id: int,
    gdrive_folder_id: str,
    enabled: bool = True,
    label: str | None = None,
) -> dict[str, Any]:
    _require_fixture_target(user, opportunity_id)
    defaults: dict[str, Any] = {
        "gdrive_folder_id": gdrive_folder_id,
        "enabled": enabled,
    }
    if label is not None:
        defaults["label"] = label
    existing = SyntheticOpportunity.objects.filter(opportunity_id=opportunity_id).first()
    previous_folder_id = existing.gdrive_folder_id if existing else None
    if existing is None:
        # The creator is an access grant (is_accessible_to), so it is recorded on
        # create only. Re-registering someone else's opp must not make it yours.
        defaults["created_by"] = user
    # Never marks the opp generated: the caller names the folder, and nothing here
    # knows what is in it. Pointing at a new folder un-marks it (provenance.py).
    row, _created = SyntheticOpportunity.objects.update_or_create(
        opportunity_id=opportunity_id,
        defaults=defaults,
    )
    # Everything downstream of the fixtures, not just the registry: the fixture
    # store, and the raw/computed analysis rows keyed on (opp, pipeline) and
    # (opp, config_hash). Clearing only the registry is what made a regenerated
    # dataset unreachable from a dashboard (#1034).
    invalidate_synthetic_caches(opportunity_id)
    # The row now points at different fixtures, so the cached count describes
    # the old ones. Left alone it prints in the labs chrome next to the new
    # data (#1197). No-ops when the folder didn't actually change.
    resync_visit_count(row, previous_folder_id=previous_folder_id)
    return {
        "opportunity_id": row.opportunity_id,
        "gdrive_folder_id": row.gdrive_folder_id,
        "enabled": row.enabled,
        "label": row.label,
        "visit_count": row.visit_count,
    }


@register(
    name="synthetic_reload_fixtures",
    description=(
        "Force an opportunity to re-read its fixtures from GDrive and drop every "
        "cached artifact derived from them: the fixture store (across all worker "
        "processes), and the raw + computed analysis rows a pipeline reads.\n\n"
        "Use this after editing fixture files IN PLACE in a registered Drive "
        "folder. Registering a new folder id, minting a new pipeline and bumping "
        "a schema version do NOT achieve this on their own -- the analysis caches "
        "are keyed on (opportunity_id, config_hash), so two pipelines with "
        "identical schemas share rows. Until this is called the dashboard renders "
        "cleanly while serving the previous dataset."
    ),
    input_schema={
        "type": "object",
        "properties": {"opportunity_id": {"type": "integer"}},
        "required": ["opportunity_id"],
        "additionalProperties": False,
    },
    is_write=True,
)
def synthetic_reload_fixtures(user, *, opportunity_id: int) -> dict[str, Any]:
    """The escape hatch that existed in code but was reachable from nowhere.

    `FixtureStore.reload` has been the right answer since it was written, but its
    only caller was a button in the labs UI -- so anyone driving labs over MCP
    (the normal way to iterate a synthetic dataset) had no way to invoke it, and
    #1034 burned an afternoon rediscovering that.
    """
    _require_fixture_target(user, opportunity_id)
    try:
        row = SyntheticOpportunity.objects.get(opportunity_id=opportunity_id)
    except SyntheticOpportunity.DoesNotExist:
        raise MCPToolError("NOT_FOUND", f"No synthetic entry for opportunity_id={opportunity_id}")

    outcome = invalidate_synthetic_caches(opportunity_id)
    count = resync_visit_count(row, previous_folder_id=None)
    return {
        "opportunity_id": opportunity_id,
        "gdrive_folder_id": row.gdrive_folder_id,
        "invalidated": outcome,
        "visit_count": count,
    }


@register(
    name="synthetic_disable",
    description=(
        "Disable a synthetic-opportunity entry without deleting it. The "
        "GDrive folder is retained for forensics; labs reverts to real "
        "export reads for this opportunity_id on next request."
    ),
    input_schema={
        "type": "object",
        "properties": {"opportunity_id": {"type": "integer"}},
        "required": ["opportunity_id"],
        "additionalProperties": False,
    },
    is_write=True,
)
def synthetic_disable(user, *, opportunity_id: int) -> dict[str, Any]:
    _require_fixture_target(user, opportunity_id)
    try:
        row = SyntheticOpportunity.objects.get(opportunity_id=opportunity_id)
    except SyntheticOpportunity.DoesNotExist:
        raise MCPToolError("NOT_FOUND", f"No synthetic entry for opportunity_id={opportunity_id}")
    row.enabled = False
    row.save(update_fields=["enabled", "updated_at"])
    invalidate_cache()
    return {
        "opportunity_id": row.opportunity_id,
        "gdrive_folder_id": row.gdrive_folder_id,
        "enabled": row.enabled,
    }


@register(
    name="synthetic_repoint_by_source",
    description=(
        "Re-point the labs-only synthetic opportunity that was cloned from a given "
        "SOURCE opportunity to a new GDrive fixture folder. Looks up the "
        "SyntheticOpportunity by cloned_from_opportunity_id and updates its "
        "gdrive_folder_id in place (preserving its labs opp id), so a locally-generated "
        "fixture set overwrites what labs serves. This is the server-side half of the "
        "PREFERRED local clone flow: run `synthetic_generate_opps --spec <spec> "
        "--no-register` on a fast machine (heavy copula generation + GDrive upload, no "
        "DB), then call this once per printed `source_opp -> gdrive_folder_id` line to "
        "repoint the existing opps — no prod-DB connection needed on the generating box, "
        "and no slow/timeout-prone server-side generation. Re-pointing never marks the opp "
        "as generated data (it cannot see what the folder holds); an engineer runs "
        "manage.py synthetic_mark_generated to mark generator-named folders."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "source_opportunity_id": {
                "type": "integer",
                "description": "The real source opp id the labs opp was cloned from (its cloned_from_opportunity_id).",
            },
            "gdrive_folder_id": {
                "type": "string",
                "description": "New fixture folder id, from `synthetic_generate_opps --no-register` output.",
            },
            "enabled": {"type": "boolean", "default": True},
        },
        "required": ["source_opportunity_id", "gdrive_folder_id"],
        "additionalProperties": False,
    },
    is_write=True,
)
def synthetic_repoint_by_source(
    user,
    *,
    source_opportunity_id: int,
    gdrive_folder_id: str,
    enabled: bool = True,
) -> dict[str, Any]:
    try:
        row = SyntheticOpportunity.objects.get(cloned_from_opportunity_id=source_opportunity_id)
    except SyntheticOpportunity.DoesNotExist:
        raise MCPToolError(
            "NOT_FOUND",
            f"No synthetic opportunity cloned from source_opportunity_id={source_opportunity_id}",
        )
    except SyntheticOpportunity.MultipleObjectsReturned:
        raise MCPToolError(
            "CONFLICT",
            f"Multiple synthetic opportunities cloned from source_opportunity_id={source_opportunity_id}; "
            "repoint by opportunity_id with synthetic_register instead",
        )
    _require_fixture_target(user, row.opportunity_id)
    previous = row.gdrive_folder_id
    row.gdrive_folder_id = gdrive_folder_id
    row.enabled = enabled
    row.save(update_fields=["gdrive_folder_id", "enabled", "updated_at"])
    invalidate_synthetic_caches(row.opportunity_id)
    resync_visit_count(row, previous_folder_id=previous)
    return {
        "opportunity_id": row.opportunity_id,
        "source_opportunity_id": source_opportunity_id,
        "previous_gdrive_folder_id": previous,
        "gdrive_folder_id": row.gdrive_folder_id,
        "enabled": row.enabled,
        "visit_count": row.visit_count,
    }


def _load_opportunity_detail(opportunity_id: int, user) -> dict:
    """Pull live opportunity detail from prod via the user's OAuth token.

    Uses the same /export/opportunity/<id>/ endpoint that the labs admin's
    AppDownloaderDataAccess.get_opportunity_details hits, authenticated with
    the calling user's stored Connect access token.

    Falls back to a minimal stub if the user has no token, the upstream call
    fails, or the user lacks access to the opportunity. The engine tolerates
    an empty payload and still produces fixtures (no payment_units / no
    deliver_unit_id, but every visit still gets the standard 23 metadata
    fields).
    """
    fallback: dict[str, Any] = {
        "id": opportunity_id,
        "name": "(synthetic)",
        "payment_units": [],
        "deliver_units": [],
    }
    try:
        token = require_connect_token(user)
    except MCPToolError:
        logger.warning(
            "synthetic_generate_from_manifest: no Connect token for user; "
            "using empty opportunity_detail stub for opp_id=%s",
            opportunity_id,
        )
        return fallback

    client = LabsRecordAPIClient(access_token=token)
    try:
        url = f"{client.base_url}/export/opportunity/{opportunity_id}/"
        try:
            resp = client.http_client.get(url, timeout=60.0)
        except httpx.RequestError as exc:
            logger.warning(
                "synthetic_generate_from_manifest: upstream RequestError loading opp %s: %s; " "falling back to stub.",
                opportunity_id,
                exc,
            )
            return fallback
        if resp.status_code >= 400:
            logger.warning(
                "synthetic_generate_from_manifest: opp_detail GET %s returned %s; " "falling back to stub.",
                url,
                resp.status_code,
            )
            return fallback
        return resp.json()
    finally:
        client.close()


def _load_app_structure_for_opp(opportunity_id: int, user) -> dict:
    """The opp's deliver app structure, from Connect's app_structure endpoint.

    Calls ``/export/opportunity/<id>/app_structure/?app_type=deliver`` (the same
    upstream the ``get_opportunity_apps`` MCP tool uses). The caller reads it as one
    merged schema (``parse_form_schema_from_app_json``) and as its forms one by one
    (``parse_form_schemas_from_app_json``, for a ``form_flow`` manifest).

    Falls back to ``{}`` -- an empty schema and no forms -- if the user has no
    Connect token, the upstream call fails, or the opp has no deliver app. The
    engine's field filler tolerates an empty schema (no per-question form_json
    fields are added, but every visit still carries the standard 23 metadata fields).
    """
    try:
        token = require_connect_token(user)
    except MCPToolError:
        logger.warning(
            "synthetic_generate_from_manifest: no Connect token for user; using an empty app structure for opp_id=%s",
            opportunity_id,
        )
        return {}

    client = LabsRecordAPIClient(access_token=token)
    try:
        url = f"{client.base_url}/export/opportunity/{opportunity_id}/app_structure/"
        try:
            resp = client.http_client.get(url, params={"app_type": "deliver"}, timeout=120.0)
        except httpx.RequestError as exc:
            logger.warning(
                "synthetic_generate_from_manifest: upstream RequestError loading app_structure for opp %s: %s; "
                "falling back to empty schema.",
                opportunity_id,
                exc,
            )
            return {}
        if resp.status_code >= 400:
            logger.warning(
                "synthetic_generate_from_manifest: app_structure GET %s returned %s; falling back to empty schema.",
                url,
                resp.status_code,
            )
            return {}
        return resp.json()
    finally:
        client.close()


@register(
    name="synthetic_generate_from_manifest",
    description=(
        "To simulate a programme that already runs on Connect in another app or country, do not hand-write "
        "a manifest: use synthetic_clone_opp with a `transplant` block (docs/SYNTHETIC_OPPS.md). "
        "Generate the five fixture JSON files from a YAML manifest, upload "
        "them to a fresh GDrive folder, and register the opportunity as "
        "synthetic. Returns the new folder_id, a human-openable folder_url, "
        "per-endpoint record counts so callers can verify the upload, and `generated`: whether labs counts "
        "the data as generated (agents read it without sensitive-data clearance). A transplant pool you "
        "wrote yourself (not profiled from an opportunity) must say so -- longitudinal `numbers: authored` -- "
        "or a mirror pool counts as replaying real cases and the data is NOT generated."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "opportunity_id": {"type": "integer"},
            "manifest_yaml": {"type": "string"},
        },
        "required": ["opportunity_id", "manifest_yaml"],
        "additionalProperties": False,
    },
    is_write=True,
)
@_runs_on_worker
def synthetic_generate_from_manifest(
    user,
    *,
    opportunity_id: int,
    manifest_yaml: str,
) -> dict[str, Any]:
    from ..visit_access import caller_restricted

    if caller_restricted():
        # Generating onto a REAL opp id wraps it (labs_only=False): labs then serves
        # these fixtures for that opportunity to everyone. Only a labs-only target
        # without access to user visit data.
        _require_labs_only_target(user, opportunity_id)
    else:
        _require_fixture_target(user, opportunity_id)
    try:
        manifest = Manifest.from_yaml(manifest_yaml)
    except ManifestValidationError as exc:
        raise MCPToolError("INVALID_SCHEMA", str(exc))

    if manifest.opportunity_id != opportunity_id:
        raise MCPToolError(
            "INVALID_SCHEMA",
            f"manifest.opportunity_id ({manifest.opportunity_id}) != " f"tool arg opportunity_id ({opportunity_id})",
        )

    detail = _load_opportunity_detail(opportunity_id, user)
    app_json = _load_app_structure_for_opp(opportunity_id, user)
    form_schema = parse_form_schema_from_app_json(app_json, app_type="deliver")
    try:
        fixtures = _generate(
            manifest=manifest,
            opportunity_detail=detail,
            form_schema=form_schema,
            app_forms=parse_form_schemas_from_app_json(app_json, app_type="deliver"),
        )
    except FormFlowError as exc:
        raise MCPToolError("INVALID_SCHEMA", str(exc))
    drive = DriveClient()
    result = upload_and_register(
        drive=drive,
        opportunity_id=opportunity_id,
        opportunity_name=manifest.opportunity_name,
        fixtures=fixtures,
        replays_real_cases=(replays := replays_real_cases(manifest)),
    )

    task_records = fixtures.get("task_records", [])
    tasks_created = 0
    if task_records:
        # For labs-only opps the client has no Connect token; the dispatch in
        # LabsRecordAPIClient routes writes to LabsLocalRecord instead. Pass
        # token=None (won't be used) rather than require_connect_token which
        # would raise for users without a Connect membership.
        try:
            token = require_connect_token(user)
        except MCPToolError:
            token = ""
        client = LabsRecordAPIClient(access_token=token, opportunity_id=opportunity_id)
        try:
            for rec in task_records:
                # Write as Task records so the Tasks UI (experiment="tasks",
                # type="Task") picks them up. The synthetic generator already
                # produces records in the Task schema; this just registers them
                # under the right experiment/type tags.
                client.create_record(
                    experiment="tasks",
                    type="Task",
                    data=rec,
                    username=rec.get("username") or "",
                )
                tasks_created += 1
        finally:
            client.close()

    # Invalidate the labs analysis SQL cache so the next pipeline read sees the
    # fresh visits/fixtures we just uploaded — otherwise stale aggregated cache
    # from a prior fixture set keeps shadowing the new data.
    from connect_labs.labs.analysis.backends.sql.cache import SQLCacheManager
    from connect_labs.labs.synthetic.registry import invalidate_cache as _reg_invalidate

    SQLCacheManager.delete_all_cache(opportunity_id)
    _reg_invalidate()

    # Cache the visit count on the registry row so the labs-context picker shows the
    # real number instead of 0 (the fixtures we just generated are authoritative).
    try:
        from connect_labs.labs.synthetic.models import SyntheticOpportunity

        SyntheticOpportunity.objects.filter(opportunity_id=opportunity_id).update(
            visit_count=len(fixtures.get("user_visits") or [])
        )
    except Exception:  # noqa: BLE001
        logger.exception("synthetic_generate_from_manifest: visit_count cache failed for opp %s", opportunity_id)

    # Surfaced so a manifest that declares image_config but produced no images
    # (its visits carry no MUAC field to hang one off) is visible HERE, rather
    # than a week later as an image audit with nothing in it.
    image_stats = fixtures.get("image_stats")

    return {
        "folder_id": result.folder_id,
        "folder_url": result.folder_url,
        "record_counts": result.record_counts,
        "form_schema_questions": len(form_schema.questions),
        "tasks_created": tasks_created,
        "image_stats": image_stats,
        # Whether labs counts this opp's data as GENERATED (provenance.py): only then may an
        # agent read it without sensitive-data clearance -- a run page over it shows the
        # canopy panel, data_query answers it. Said here so a caller sees at once when not.
        "generated": not replays,
        **(
            {
                "not_generated_because": (
                    "the manifest's transplant pool is a mirror pool (or a modelled one without numbers: modelled), "
                    "which labs treats as replaying real cases. If you wrote every series yourself, mark the "
                    "cohort's longitudinal block numbers: authored and generate again."
                )
            }
            if replays
            else {}
        ),
    }


@register(
    name="synthetic_create_labs_only",
    description=(
        "Create a labs-only synthetic opportunity from scratch. No real Connect "
        "opp is required — opportunity_id is auto-allocated from the labs-only "
        "reserved range (10_000+). The opp is surfaced into labs_context only "
        "for users with view_synthetic_opps=True whose email domain matches one "
        "of allowed_domains. Returns the new opportunity_id."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "label": {"type": "string"},
            "gdrive_folder_id": {"type": "string"},
            "org_name": {"type": "string", "default": "Labs Synthetic"},
            "program_name": {"type": "string", "default": "Labs Synthetic"},
            "program_id": {
                "type": ["integer", "null"],
                "default": None,
                "description": "Labs-only program this opp belongs to (reserved >= 10_000). Set it to file "
                "this opp under an existing labs-only program (e.g. a study's program) instead of giving "
                "it its own. Unset = the opp is its own program (program_id = opportunity_id).",
            },
            "allowed_domains": {
                "type": "array",
                "items": {"type": "string"},
                "default": ["@dimagi.com"],
                "description": "Email-domain allowlist (e.g. ['@dimagi.com']). Empty = any.",
            },
            "enabled": {"type": "boolean", "default": True},
            "notes": {"type": "string", "default": ""},
        },
        "required": ["label", "gdrive_folder_id"],
        "additionalProperties": False,
    },
    is_write=True,
)
def synthetic_create_labs_only(
    user,
    *,
    label: str,
    gdrive_folder_id: str,
    org_name: str = "Labs Synthetic",
    program_name: str = "Labs Synthetic",
    program_id: int | None = None,
    allowed_domains: list[str] | None = None,
    enabled: bool = True,
    notes: str = "",
) -> dict[str, Any]:
    if program_id is not None:
        _require_labs_only_program(user, program_id)
    # Not marked generated: the folder is the caller's, so its contents are unknown.
    row = register_labs_only_opp(
        label=label,
        gdrive_folder_id=gdrive_folder_id,
        org_name=org_name,
        program_name=program_name,
        program_id=program_id,
        allowed_domains=allowed_domains if allowed_domains is not None else ["@dimagi.com"],
        enabled=enabled,
        created_by=user,
    )
    if notes:
        SyntheticOpportunity.objects.filter(opportunity_id=row.opportunity_id).update(notes=notes)
        row.refresh_from_db()
    return {
        "opportunity_id": row.opportunity_id,
        "label": row.label,
        "gdrive_folder_id": row.gdrive_folder_id,
        "org_name": row.org_name,
        "program_name": row.program_name,
        "program_id": row.program_id,
        "allowed_domains": list(row.allowed_domains),
        "labs_only": True,
        "enabled": row.enabled,
    }


_DOMAIN_RE = re.compile(r"^@[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+$")


def _normalise_allowed_domains(raw: list[str]) -> list[str]:
    out: list[str] = []
    for value in raw:
        domain = (value or "").strip().lower()
        if not domain.startswith("@"):
            domain = "@" + domain
        if not _DOMAIN_RE.match(domain):
            raise MCPToolError("INVALID_ARGUMENT", f"not an email domain: {value!r}")
        if domain not in out:
            out.append(domain)
    return out


@register(
    name="synthetic_set_allowed_domains",
    description=(
        "Replace a labs-only synthetic opportunity's email-domain allowlist — who, "
        "besides Dimagi staff and the creator, may open it and its workflows. Use it "
        "to let ONE partner's domain review ONE run's labs data (ACE "
        "clone-to-new-workspace), instead of regenerating the cascade. Only the "
        "opp's creator or Dimagi staff may change it: a partner who can "
        "read an opp cannot widen its audience. Refuses an empty list (that would "
        "mean anyone). Labs-only opps only."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "opportunity_id": {"type": "integer"},
            "allowed_domains": {
                "type": "array",
                "items": {"type": "string"},
                "minItems": 1,
                "description": "The new allowlist, e.g. ['@sparkmicrogrants.org', '@dimagi.com'].",
            },
        },
        "required": ["opportunity_id", "allowed_domains"],
        "additionalProperties": False,
    },
    is_write=True,
)
def synthetic_set_allowed_domains(user, *, opportunity_id: int, allowed_domains: list[str]) -> dict[str, Any]:
    from connect_labs.utils.dimagi_user import is_dimagi_staff

    try:
        row = SyntheticOpportunity.objects.get(opportunity_id=opportunity_id)
    except SyntheticOpportunity.DoesNotExist:
        raise MCPToolError("NOT_FOUND", f"No synthetic entry for opportunity_id={opportunity_id}")
    if not row.labs_only:
        raise MCPToolError(
            "INVALID_ARGUMENT",
            "Only labs-only opps have an allowlist; a real-backed opp is gated by Connect membership.",
        )
    email = (getattr(user, "email", "") or "").lower()
    is_creator = bool(row.created_by_id) and row.created_by_id == getattr(user, "id", None)
    if not (is_creator or is_dimagi_staff(user)):
        raise MCPToolError(
            "PERMISSION_DENIED",
            "Only the opp's creator or Dimagi staff may change who can see it.",
        )
    if not allowed_domains:
        raise MCPToolError("INVALID_ARGUMENT", "allowed_domains must not be empty (empty means anyone).")
    domains = _normalise_allowed_domains(allowed_domains)
    before = list(row.allowed_domains or [])
    row.allowed_domains = domains
    row.save(update_fields=["allowed_domains", "updated_at"])
    invalidate_cache()
    logger.info(
        "synthetic_set_allowed_domains opp=%s by=%s before=%s after=%s",
        opportunity_id,
        email or "<no email>",
        before,
        domains,
    )
    return {
        "opportunity_id": row.opportunity_id,
        "allowed_domains": list(row.allowed_domains),
        "previous_allowed_domains": before,
    }


@register(
    name="synthetic_visits_patch",
    description=(
        "Hand-edit chosen visits of a labs-only synthetic opportunity, in place: set form values, "
        "attach synthetic stock photos to form questions (so audit and case cards show the photo "
        "next to its question), and rename cases. For named demo cases (a child whose numbers "
        "and photos tell one story) without regenerating the programme. visits: "
        "[{visit_id, fields?: {'form.a.b': value}, photos?: [{blob_id: 'synth-<corpus>-NNN', "
        "question: 'form.a.photo'}], entity_name?, visit_date?}] (photos replaces that visit's images). "
        "entity_names: {entity_id: name} renames a case on all its visits. All or nothing: an "
        "unknown visit or case, a path outside form_json, or a blob that is not a stock photo "
        "refuses the call. Rewrites the opportunity's user_visits.json and reloads its caches. "
        "A regeneration replaces the file and drops these edits."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "opportunity_id": {"type": "integer"},
            "visits": {
                "type": "array",
                "maxItems": 500,
                "items": {
                    "type": "object",
                    "properties": {
                        "visit_id": {"type": ["string", "integer"]},
                        "fields": {"type": "object"},
                        "photos": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {"blob_id": {"type": "string"}, "question": {"type": "string"}},
                                "required": ["blob_id", "question"],
                                "additionalProperties": False,
                            },
                        },
                        "entity_name": {"type": "string"},
                        "visit_date": {"type": "string", "description": "YYYY-MM-DD; timestamps move with it."},
                    },
                    "required": ["visit_id"],
                    "additionalProperties": False,
                },
            },
            "entity_names": {"type": "object", "additionalProperties": {"type": "string"}},
        },
        "required": ["opportunity_id"],
        "additionalProperties": False,
    },
    is_write=True,
)
def synthetic_visits_patch(
    user, *, opportunity_id: int, visits: list[dict] | None = None, entity_names: dict | None = None
) -> dict[str, Any]:
    import json

    from connect_labs.labs.synthetic.image_server import SyntheticImageServer
    from connect_labs.labs.synthetic.visit_patch import VisitPatchError, apply_visit_patches

    _require_labs_only_target(user, opportunity_id)
    try:
        row = SyntheticOpportunity.objects.get(opportunity_id=opportunity_id)
    except SyntheticOpportunity.DoesNotExist:
        raise MCPToolError("NOT_FOUND", f"No synthetic entry for opportunity_id={opportunity_id}")
    if not (visits or entity_names):
        raise MCPToolError("INVALID_ARGUMENT", "Nothing to change: pass visits and/or entity_names.")
    drive = DriveClient()
    file_id = drive.list_folder(row.gdrive_folder_id).get("user_visits.json")
    if not file_id:
        raise MCPToolError("NOT_FOUND", f"Opportunity {opportunity_id}'s fixture folder has no user_visits.json")
    data = json.loads(drive.download_file(file_id))
    try:
        outcome = apply_visit_patches(
            data, visits or [], entity_names=entity_names, is_photo=SyntheticImageServer.is_synthetic_blob
        )
    except VisitPatchError as exc:
        raise MCPToolError("INVALID_ARGUMENT", str(exc))
    drive.update_file(file_id, json.dumps(data).encode())
    invalidate_synthetic_caches(opportunity_id)
    logger.info("synthetic_visits_patch opp=%s by=%s %s", opportunity_id, getattr(user, "email", ""), outcome)
    return {"opportunity_id": opportunity_id, **outcome, "visit_count": len(data)}


@register(
    name="synthetic_campaign_steps",
    description=(
        "Add to a generated labs-only opportunity the parts of a campaign around its first round of visits, in "
        "place. steps: {field_events?, training?, second_pass?, stock_outs?, payments?}. field_events: {rain: [date], "
        "sick: [{worker, from, to, covered_by?, cover_visits_per_day?}], late_sync: [{worker, from, to, synced}], "
        "corner_cutter: [{worker, from, share, found_on, back_on?}], last_day?, note}: ordinary trouble and what the "
        "supervisor does about it; a day nobody works is made up later, made-up visits are flagged, rejected and "
        "unpaid, and a second pass goes back for those children. training: {modules: [{name, minutes}], "
        "passing_score, first_try_pass_share, ends_days_before, days, note}: every worker completes the modules and "
        "passes the assessment before the first visit. second_pass: {start_date, days, max_visits_per_worker_day, "
        "found_share, note}: workers return to the work areas of their microplan group that are short of the plan "
        "and find a share of the children still missing. stock_outs: {item_ids?}: a worker who has used the last of "
        "an item they were handed (the supply chain's records) makes no more visits until the next handout. "
        "payments: {amount_per_visit, currency, pay_dates, confirmed_share, note}: approved visits are paid for. "
        "note says where the figures come from (a source, or 'assumption'). Each call REPLACES what an earlier call "
        "did, so pass every step you want; {} takes them all back. The same steps give the same result. Saved on the "
        "programme's definition, so a regeneration applies them again. dry_run (the default) returns the counts "
        "and changes nothing. Training and pay show on /labs/workers/training-and-pay/."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "opportunity_id": {"type": "integer"},
            "steps": {"type": "object"},
            "dry_run": {"type": "boolean", "default": True},
        },
        "required": ["opportunity_id", "steps"],
        "additionalProperties": False,
    },
    is_write=True,
)
def synthetic_campaign_steps(user, *, opportunity_id: int, steps: dict, dry_run: bool = True) -> dict[str, Any]:
    from connect_labs.labs.access.scopes import Caller
    from connect_labs.labs.synthetic.campaign_steps import parse_steps
    from connect_labs.labs.synthetic.campaign_steps_apply import apply_to_opportunity
    from connect_labs.scope_config import service

    _require_labs_only_target(user, opportunity_id)
    row = SyntheticOpportunity.objects.filter(opportunity_id=opportunity_id).first()
    if row is None:
        raise MCPToolError("NOT_FOUND", f"No synthetic entry for opportunity_id={opportunity_id}")
    # Steps rewrite visits, so they are for generated data only: never a replay of real cases.
    if not is_generated(row):
        raise MCPToolError("INVALID_ARGUMENT", f"Opportunity {opportunity_id} does not hold generated visits.")
    try:
        return apply_to_opportunity(
            user,
            row,
            parse_steps(steps),
            drive=DriveClient(),
            dry_run=dry_run,
            # The token is how the supply chain settles what this caller holds. A dry run never asks.
            caller=Caller(user=user, access_token=None if dry_run else require_connect_token(user)),
            via="mcp:synthetic_campaign_steps",
        )
    except service.Forbidden as exc:
        raise MCPToolError("PERMISSION_DENIED", str(exc))
    except (ValueError, service.ConfigError) as exc:
        raise MCPToolError("INVALID_ARGUMENT", str(exc))


@register(
    name="synthetic_clone_to_labs_only",
    description=(
        "Clone an existing SyntheticOpportunity (real-backed or labs-only) into a "
        "new labs-only opp. Reuses the source's gdrive_folder_id (same fixture set, "
        "new opp_id from the 10_000+ range). The caller must already be able to see "
        "the source (its labs-only allowlist, or Connect membership for a real-backed "
        "source), because the clone re-exposes the source's folder to a new audience. "
        "The clone counts as generated data only if the source does. Records are "
        "copied (the same folder), never regenerated. Pass program_id to file the "
        "copy under an existing labs-only program, so several opps copied from one "
        "cascade stay in ONE program; omit it and the copy is its own program. The copy SHARES the "
        "source's data unless own_data is true: pass it to try anything that changes visits "
        "(synthetic_campaign_steps, synthetic_visits_patch) without touching the source."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "source_opportunity_id": {"type": "integer"},
            "label": {
                "type": ["string", "null"],
                "default": None,
                "description": "Label for the new opp. Defaults to 'Clone of <source label>'.",
            },
            "org_name": {"type": ["string", "null"], "default": None},
            "program_name": {"type": ["string", "null"], "default": None},
            "program_id": {
                "type": ["integer", "null"],
                "default": None,
                "description": "Labs-only program the copy joins (reserved >= 10_000). The caller must "
                "already be able to see that program. Set it to keep several copied opps (e.g. every "
                "partner opp of one cascade) in one program. Unset = the copy is its own program "
                "(program_id = opportunity_id).",
            },
            "own_data": {
                "type": "boolean",
                "default": False,
                "description": "Copy the source's files into a new folder. Generated sources only.",
            },
            "allowed_domains": {
                "type": "array",
                "items": {"type": "string"},
                "default": list(DIMAGI_DOMAINS),
                "description": (
                    "Email-domain allowlist for the new labs-only opp. Default is the Dimagi "
                    f"domains ({list(DIMAGI_DOMAINS)}) so ace@dimagi-ai.com can use it."
                ),
            },
        },
        "required": ["source_opportunity_id"],
        "additionalProperties": False,
    },
    is_write=True,
)
def synthetic_clone_to_labs_only(
    user,
    *,
    source_opportunity_id: int,
    label: str | None = None,
    org_name: str | None = None,
    program_name: str | None = None,
    program_id: int | None = None,
    own_data: bool = False,
    allowed_domains: list[str] | None = None,
) -> dict[str, Any]:
    try:
        source = SyntheticOpportunity.objects.get(opportunity_id=source_opportunity_id)
    except SyntheticOpportunity.DoesNotExist:
        raise MCPToolError(
            "NOT_FOUND",
            f"No SyntheticOpportunity for opportunity_id={source_opportunity_id}. "
            "Register the source as synthetic first via synthetic_register or "
            "synthetic_generate_from_manifest.",
        )

    # The clone is a second view onto the source's folder, so it hands whatever the
    # source's data is to a new audience. That folder may be a dump of REAL exports
    # (dump.py) or a real-backed opp's fixtures, so the caller must already be able to
    # see the source: its labs-only access model, or Connect membership for a
    # real-backed one. Without this a caller could re-expose any registered folder
    # under an allowlist of their choosing.
    _require_opportunity_access(user, source_opportunity_id)
    # A program is a read scope, so joining one is checked exactly as
    # synthetic_create_labs_only checks it: an existing program must already be yours.
    if program_id is not None:
        _require_labs_only_program(user, program_id)
    folder_id = source.gdrive_folder_id
    if own_data:
        # A second copy of real people's records is not ours to make.
        if not is_generated(source):
            raise MCPToolError("INVALID_ARGUMENT", "own_data copies generated data only; the source is not generated.")
        folder_id = copy_generated_folder(
            DriveClient(), source.gdrive_folder_id, SyntheticOpportunity.next_labs_only_opp_id()
        )
    row = register_labs_only_opp(
        label=label or f"Clone of {source.label or source.opportunity_id}",
        gdrive_folder_id=folder_id,
        org_name=org_name or source.org_name or "Labs Synthetic",
        program_name=program_name or source.program_name or "Labs Synthetic",
        program_id=program_id,
        allowed_domains=(allowed_domains if allowed_domains is not None else list(DIMAGI_DOMAINS)),
        enabled=True,
        created_by=user,
    )
    SyntheticOpportunity.objects.filter(opportunity_id=row.opportunity_id).update(
        notes=f"Cloned from opp {source_opportunity_id} via MCP."
    )
    # Provenance travels only with the SAME generated folder: the clone serves exactly
    # what the source serves, so it is generated exactly when the source is.
    if own_data or (is_generated(source) and source.generated_folder_id == row.gdrive_folder_id):
        mark_generated(row.opportunity_id, row.gdrive_folder_id)
    return {
        "opportunity_id": row.opportunity_id,
        "source_opportunity_id": source_opportunity_id,
        "label": row.label,
        "gdrive_folder_id": row.gdrive_folder_id,
        "org_name": row.org_name,
        "program_name": row.program_name,
        "program_id": row.program_id,
        "allowed_domains": list(row.allowed_domains),
        "labs_only": True,
    }


@register(
    name="synthetic_image_server_status",
    description=(
        "Diagnostic: report the synthetic image-server config and folder access — "
        "whether LABS_SYNTHETIC_STOCK_IMAGES_FOLDER_ID is set, what filenames the "
        "service-account can see in that folder, and whether a sample stock image "
        "downloads. Used to root-cause why audit MUAC photo cards render with "
        "placeholders."
    ),
    input_schema={"type": "object", "properties": {}, "additionalProperties": False},
    is_write=False,
)
def synthetic_image_server_status(user) -> dict[str, Any]:
    import json as _json
    import os as _os

    from django.conf import settings

    from connect_labs.labs.synthetic.image_server import SyntheticImageServer

    # Try to expose the labs Drive service-account email so the operator
    # knows what address to share the stock-images folder with when the
    # listing comes back empty.
    sa_email = None
    raw = _os.environ.get("LABS_SYNTHETIC_GDRIVE_SA_KEY", "")
    if raw:
        try:
            if raw.strip().startswith("{"):
                sa_email = _json.loads(raw).get("client_email")
            else:
                with open(raw) as _f:
                    sa_email = _json.load(_f).get("client_email")
        except Exception:  # noqa: BLE001 — best-effort, don't fail the diagnostic
            pass

    folder_id = getattr(settings, "LABS_SYNTHETIC_STOCK_IMAGES_FOLDER_ID", "") or ""
    result: dict[str, Any] = {
        "folder_id_set": bool(folder_id),
        "folder_id": folder_id,
        "service_account_email": sa_email,
        "listing_files": [],
        "listing_error": None,
        "sample_blob_id": None,
        "sample_download_ok": False,
        "sample_bytes": 0,
        "sample_download_error": None,
    }
    if not folder_id:
        return result

    server = SyntheticImageServer()
    try:
        listing = server.list_stock_folder()
        result["listing_files"] = sorted(listing.keys())
    except Exception as exc:  # noqa: BLE001 — diagnostic surfaces all errors
        result["listing_error"] = f"{type(exc).__name__}: {exc}"
        return result

    # Pick the first muac_NNN.jpg from the listing and translate to its blob_id.
    # Hardcoding "synth-muac-001" would 404 if the operator's stock folder
    # used a different numbering scheme.
    sample_blob_id = None
    for fn in result["listing_files"]:
        if fn.startswith("muac_") and fn.endswith(".jpg"):
            digits = fn[len("muac_") : -len(".jpg")]
            if digits.isdigit():
                sample_blob_id = f"synth-muac-{int(digits):03d}"
                break
    result["sample_blob_id"] = sample_blob_id
    if not sample_blob_id:
        return result

    try:
        data = server.get_image(sample_blob_id)
        result["sample_download_ok"] = bool(data)
        result["sample_bytes"] = len(data) if data else 0
    except Exception as exc:  # noqa: BLE001 — diagnostic surfaces all errors
        result["sample_download_error"] = f"{type(exc).__name__}: {exc}"

    return result


def _require_local_records_access(user, opportunity_id) -> None:
    """The diagnostic record tools read ``LabsLocalRecord`` straight from the ORM, so they
    open only a registered labs-only opportunity the caller may access. Without this they
    also read a CommCare project's records (a negative scope, which the central labs-only
    gate does not treat as labs-only) and records left behind by a deleted opportunity."""
    from connect_labs.labs.synthetic.access import user_can_access_labs_only_opp

    if not user_can_access_labs_only_opp(user, opportunity_id):
        raise MCPToolError(
            "PERMISSION_DENIED", f"{opportunity_id} is not a labs-only opportunity your account can access"
        )


@register(
    name="synthetic_local_records_count",
    description=(
        "Diagnostic: return counts of LabsLocalRecord rows for a labs-only opp, "
        "grouped by (experiment, type). Useful for verifying that synthetic-data "
        "writes landed correctly in the labs-local backend before triaging UI gaps."
    ),
    input_schema={
        "type": "object",
        "properties": {"opportunity_id": {"type": "integer"}},
        "required": ["opportunity_id"],
        "additionalProperties": False,
    },
    is_write=False,
)
def synthetic_local_records_count(user, *, opportunity_id: int) -> dict[str, Any]:
    _require_local_records_access(user, opportunity_id)
    from django.db.models import Count

    from connect_labs.labs.synthetic.models import LabsLocalRecord

    rows = (
        LabsLocalRecord.objects.filter(opportunity_id=opportunity_id)
        .values("experiment", "type")
        .annotate(count=Count("id"))
        .order_by("-count")
    )
    return {
        "opportunity_id": opportunity_id,
        "groups": list(rows),
        "total": LabsLocalRecord.objects.filter(opportunity_id=opportunity_id).count(),
    }


@register(
    name="synthetic_local_record_dump",
    description=(
        "Diagnostic: return the full ``data`` JSON for a single LabsLocalRecord "
        "row, scoped to the caller's labs-only opp. Used to debug shape "
        "mismatches between the synthetic generator's emitted dict and what "
        "the labs UI reads back."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "opportunity_id": {"type": "integer"},
            "record_id": {"type": "integer"},
        },
        "required": ["opportunity_id", "record_id"],
        "additionalProperties": False,
    },
    is_write=False,
)
def synthetic_local_record_dump(user, *, opportunity_id: int, record_id: int) -> dict[str, Any]:
    _require_local_records_access(user, opportunity_id)
    from connect_labs.labs.synthetic.models import LabsLocalRecord

    try:
        rec = LabsLocalRecord.objects.get(id=record_id, opportunity_id=opportunity_id)
    except LabsLocalRecord.DoesNotExist:
        raise MCPToolError(
            "NOT_FOUND",
            f"no LabsLocalRecord with id={record_id} in opp {opportunity_id}",
        )
    return {
        "id": rec.id,
        "opportunity_id": rec.opportunity_id,
        "experiment": rec.experiment,
        "type": rec.type,
        "username": rec.username,
        "data_keys": sorted(rec.data.keys()) if isinstance(rec.data, dict) else [],
        "data": rec.data,
    }


@register(
    name="synthetic_set_my_visibility",
    description=(
        "Toggle the calling user's `view_synthetic_opps` setting. When on, "
        "labs-only synthetic opportunities whose `allowed_domains` matches the "
        "user's email domain are merged into the user's labs_context (org/"
        "program/opportunity lists). Off by default. Returns the new state."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "enabled": {
                "type": "boolean",
                "description": "True to opt in to seeing labs-only opps; False to opt out.",
            },
        },
        "required": ["enabled"],
        "additionalProperties": False,
    },
    is_write=True,
)
def synthetic_set_my_visibility(user, *, enabled: bool) -> dict[str, Any]:
    user.view_synthetic_opps = bool(enabled)
    user.save(update_fields=["view_synthetic_opps"])
    return {
        "view_synthetic_opps": user.view_synthetic_opps,
        "email": user.email,
    }


def _profile_from_prod_inner(
    *, opportunity_id: int, token: str, form_json_paths=None, mirror: bool = False, progress=None
) -> dict[str, Any]:
    """The prod fetch + profile, with no `user` and no request.

    Split out so the Celery task can run it: the worker has no request, and
    permission + token are resolved by the caller before anything is queued.
    """
    base_url = settings.CONNECT_PRODUCTION_URL

    def _tick(n, total, msg):
        if progress:
            progress(n, total, msg)

    logger.info("profile_from_prod: fetching exports for opp %s", opportunity_id)
    _tick(0, 4, f"fetching exports for opportunity {opportunity_id}")
    detail = _fetch_endpoint(base_url, opportunity_id, "", token)
    _tick(1, 4, "fetched opportunity detail")
    kwargs = dict(
        opportunity_id=opportunity_id,
        opportunity_detail=detail if isinstance(detail, dict) else {},
        form_json_paths=form_json_paths,
        mirror=mirror,
    )
    if _streams_profiles():
        # The export goes to a file page by page and is profiled from there (stream_profile).
        with tempfile.TemporaryDirectory(prefix="labs-profile-") as tmp:
            visits = _fetch_visits(base_url, opportunity_id, token, os.path.join(tmp, "visits.jsonl"))
            _tick(2, 4, f"fetched {len(visits)} visits")
            user_data = _fetch_endpoint(base_url, opportunity_id, "user_data", token)
            _tick(3, 4, "fetched user data")
            if not len(visits):
                raise MCPToolError("NOT_FOUND", f"No user_visits data for opportunity_id={opportunity_id}")
            kwargs["user_data"] = user_data if isinstance(user_data, list) else []
            manifest_yaml = _profile_text(visits=visits, **kwargs)
            counts = _source_counts(visits)
    else:
        user_visits = _fetch_endpoint(base_url, opportunity_id, "user_visits", token)
        _tick(2, 4, f"fetched {len(user_visits) if isinstance(user_visits, list) else 0} visits")
        user_data = _fetch_endpoint(base_url, opportunity_id, "user_data", token)
        _tick(3, 4, "fetched user data")
        if not isinstance(user_visits, list) or not user_visits:
            raise MCPToolError("NOT_FOUND", f"No user_visits data for opportunity_id={opportunity_id}")
        kwargs["user_data"] = user_data if isinstance(user_data, list) else []
        manifest_yaml = _profile(user_visits=user_visits, **kwargs)
        counts = _source_counts(user_visits)
    _tick(4, 4, "built manifest")
    return {"manifest_yaml": manifest_yaml, "mode": "case_timelines" if mirror else "marginal", **counts}


def _source_counts(visits) -> dict[str, int]:
    """Visit, FLW and entity counts, in one pass over the visits (a list or a VisitFile)."""
    n, flws, entities = 0, set(), set()
    for v in visits:
        n += 1
        if v.get("username"):
            flws.add(v["username"])
        if v.get("entity_id"):
            entities.add(v["entity_id"])
    return {"source_visit_count": n, "source_flw_count": len(flws), "source_entity_count": len(entities)}


@register(
    name="synthetic_profile_from_prod",
    description=(
        "Analyze real production data for an opportunity and produce a "
        "synthetic-data manifest that reproduces the same statistical shape. "
        "Reads the five export endpoints server-side, computes per-FLW "
        "distributions (approval rates, flag rates, visit cadence), field "
        "value distributions from form_json, and timeline parameters. "
        "Returns a YAML manifest string (no PII) ready to pass to "
        "synthetic_generate_from_manifest."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "opportunity_id": {"type": "integer"},
            "form_json_paths": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "Optional explicit list of form_json dot-paths to profile "
                    "(e.g. ['form.case.update.soliciter_muac_cm']). If omitted, "
                    "auto-discovers numeric fields from a sample of visits."
                ),
            },
            "case_timelines": _CASE_TIMELINES_PARAM,
            "mirror": _MIRROR_ALIAS_PARAM,
        },
        "required": ["opportunity_id"],
        "additionalProperties": False,
    },
    is_write=False,
)
def synthetic_profile_from_prod(
    user,
    *,
    opportunity_id: int,
    form_json_paths: list[str] | None = None,
    case_timelines: bool = False,
    mirror: bool = False,
) -> dict[str, Any]:
    """QUEUED. Returns a task_id; poll synthetic_profile_status."""
    from connect_labs.labs.synthetic.tasks import run_synthetic_profile_from_prod

    mirror = mirror or case_timelines  # the profiler's switch is still named mirror internally

    _require_opportunity_access(user, opportunity_id)
    try:
        token = require_connect_token(user)
    except MCPToolError:
        raise MCPToolError("PERMISSION_DENIED", "No Connect token — cannot fetch production data.")

    limit_args = {"opportunity_id": opportunity_id, "form_json_paths": form_json_paths, "mirror": mirror}
    running = _admit_profile(user, kind="from_prod", opportunity_ids=[opportunity_id], args=limit_args)
    if running:
        return running
    task_id = _new_profile_task_id(user, kind="from_prod", opportunity_ids=[opportunity_id], args=limit_args)
    run_synthetic_profile_from_prod.apply_async(
        kwargs={
            "opportunity_id": opportunity_id,
            "oauth_token": token,
            "form_json_paths": form_json_paths,
            "mirror": mirror,
        },
        task_id=task_id,
    )
    return {
        "task_id": task_id,
        "opportunity_id": opportunity_id,
        "state": "QUEUED",
        "poll_with": "synthetic_profile_status",
    }


# =============================================================================
# Composite env templates (synthetic_env_*)
#
# Env manifests are first-class TEMPLATES, discovered by a registry that mirrors
# the workflow template registry. These three tools extend the synthetic_*
# family with the same naming + (user, *, ...) signature + return-dict / error
# conventions: list the available env templates, inspect one, and realize one
# server-side via the ensure engine. ``synthetic_env_ensure`` is the rename of
# the former one-off ``ensure_synthetic_env`` tool.
# =============================================================================


@register(
    name="synthetic_env_list",
    description=(
        "List the available composite synthetic ENVIRONMENT templates "
        "(checked-in manifests under connect_labs/labs/synthetic/envs/). "
        "Each entry is a summary of the env template (NOT a realization): its "
        "key (pass to synthetic_env_get / synthetic_env_ensure), declared "
        "resource kinds, and the opportunity ids it touches. Use this to "
        "discover which envs exist before realizing one."
    ),
    input_schema={"type": "object", "properties": {}, "additionalProperties": False},
    is_write=False,
)
def synthetic_env_list(user) -> dict[str, Any]:
    from connect_labs.labs.synthetic.ensure.registry import list_envs

    return {"envs": list_envs()}


@register(
    name="synthetic_env_get",
    description=(
        "Get the registry summary for a single composite synthetic ENV "
        "template by key (e.g. 'program-admin-report'). Returns the template's "
        "declared shape — env name, resource list (kind + opportunity ids), "
        "timeline window — NOT a realization (use synthetic_env_ensure to "
        "realize). Unknown or unsafe names raise NOT_FOUND."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "env": {
                "type": "string",
                "description": (
                    "Env template key (a single plain segment, e.g. "
                    "'program-admin-report'). Path separators and '..' are rejected."
                ),
            },
        },
        "required": ["env"],
        "additionalProperties": False,
    },
    is_write=False,
)
def synthetic_env_get(user, *, env: str) -> dict[str, Any]:
    from connect_labs.labs.synthetic.ensure.registry import get_env

    try:
        entry = get_env(env)
    except ValueError as exc:
        raise MCPToolError("NOT_FOUND", str(exc))

    summary = entry.summary
    summary["resources"] = [
        {
            "kind": r.kind,
            "opportunity_id": getattr(r, "opportunity_id", None),
            "opportunity_ids": list(getattr(r, "opportunity_ids", None) or []),
        }
        for r in entry.manifest.resources
    ]
    return summary


@register(
    name="synthetic_env_ensure",
    description=(
        "Realize a composite synthetic ENVIRONMENT template server-side on labs "
        "(idempotent). Resolves an env template key via the registry to the "
        "checked-in manifest at connect_labs/labs/synthetic/envs/<env>.yaml "
        "and runs the ensure engine in-app, so labs-only synthetic opps are "
        "written through the local-records backend on the labs DB — the only "
        "transport that reaches labs prod for synthetic opportunities. Returns "
        "the realized id map (the ${...} vars a walkthrough spec interpolates: "
        "par_run_id, par_url, good_*/incomplete_* drill targets, wk4_*, etc.). "
        "Re-running does not duplicate or churn ids (current-week runs may reset "
        "per the manifest). Pass fresh=true to first DELETE the env's regenerable "
        "records (runs/flags/audits/tasks for its opps) and rebuild cleanly — use "
        "it when prior records no longer match the manifest (ids will churn). "
        "Use env='program-admin-report' for the PAR demo."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "env": {
                "type": "string",
                "description": (
                    "Env template key (a single plain segment, e.g. "
                    "'program-admin-report'). Resolves to "
                    "connect_labs/labs/synthetic/envs/<env>.yaml. Path "
                    "separators and '..' are rejected."
                ),
            },
            "fresh": {
                "type": "boolean",
                "description": (
                    "When true, delete the env's regenerable records (workflow "
                    "runs, flags, audits, tasks) for its opportunities before "
                    "re-seeding, then rebuild. Definitions, render code, and "
                    "pipelines are preserved. Churns run/audit/task ids. Default false."
                ),
            },
        },
        "required": ["env"],
        "additionalProperties": False,
    },
    is_write=True,
)
@_runs_on_worker
def synthetic_env_ensure(user, *, env: str, fresh: bool = False) -> dict[str, Any]:
    from connect_labs.labs.synthetic.ensure.engine import ensure_synthetic_data
    from connect_labs.labs.synthetic.ensure.registry import get_env_path
    from connect_labs.utils.dimagi_user import is_dimagi_staff

    # The envs are Dimagi's shared demo environments, named in the repo rather than by
    # an opportunity argument, so the dispatcher's labs-only gate never sees them; and
    # fresh=true deletes every run, flag, audit and task in one.
    if not is_dimagi_staff(user):
        raise MCPToolError("PERMISSION_DENIED", "Only Dimagi staff may seed the shared synthetic environments.")

    try:
        env_path = get_env_path(env)
    except ValueError as exc:
        raise MCPToolError("NOT_FOUND", str(exc))
    return ensure_synthetic_data(str(env_path), fresh=fresh)


# =============================================================================
# Task 19: Two-phase clone tools (profile / generate / fidelity)
# =============================================================================


@register(
    name="synthetic_profile_opp",
    description=(
        "ADVANCED -- most people want synthetic_clone_opp, which does this and the next step in one "
        "call (and, with a `transplant` block, moves a real programme onto another app and places). "
        "Step 1 of 2 of a clone: measures one real opportunity on the server (reads production; "
        "runs in the background, poll synthetic_job_status) into a "
        "self-contained bundle (manifest.yaml + app_structure.json + scrubbed "
        "opportunity.json) on a Celery worker; returns a task_id immediately. Poll with "
        "synthetic_profile_status. Reads real exports with the caller's OAuth token and "
        "persists ONLY aggregate stats + program config — no row-level data. "
        "Phase 2 (synthetic_generate_opp) needs no prod access.\n\n"
        "There is no inline variant: the web tier caps one request at 600s total "
        "(gunicorn --timeout), so an opportunity that profiles for longer is killed "
        "mid-call and its finished bundles discarded with the cancelled request "
        "(#1581). Every profile goes through a worker, which has no such cap."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "source_opportunity_id": {"type": "integer"},
            "curate": {"type": "boolean", "default": False},
            "case_timelines": _CASE_TIMELINES_PARAM,
            "mirror": _MIRROR_ALIAS_PARAM,
            "out_dir": {
                "type": "string",
                "description": (
                    "Where to write the <opp_id>/ bundle: a local directory path, or "
                    "'gdrive:<folder_id>' (or bare 'gdrive:' to auto-create a run folder)."
                ),
            },
        },
        "required": ["source_opportunity_id"],
        "additionalProperties": False,
    },
    is_write=False,
)
def synthetic_profile_opp(
    user,
    *,
    source_opportunity_id: int,
    out_dir: str = "gdrive:",
    curate: bool = False,
    case_timelines: bool = False,
    mirror: bool = False,
) -> dict[str, Any]:
    from connect_labs.labs.synthetic.tasks import run_synthetic_profile_opp

    mirror = mirror or case_timelines  # the profiler's switch is still named mirror internally

    # Access is checked HERE, in the request, while we still have the user. The
    # worker runs with no request and cannot re-derive it, so an unchecked queue
    # would hand a token to a job nobody authorised.
    _require_opportunity_access(user, source_opportunity_id)
    try:
        token = require_connect_token(user)
    except MCPToolError:
        raise MCPToolError("PERMISSION_DENIED", "No Connect token — cannot fetch production data.")

    limit_args = {"opportunity_id": source_opportunity_id, "out_dir": out_dir, "curate": curate, "mirror": mirror}
    running = _admit_profile(user, kind="opp", opportunity_ids=[source_opportunity_id], args=limit_args)
    if running:
        return running
    task_id = _new_profile_task_id(user, kind="opp", opportunity_ids=[source_opportunity_id], args=limit_args)
    run_synthetic_profile_opp.apply_async(
        kwargs={
            "source_opportunity_id": source_opportunity_id,
            "out_dir": out_dir,
            "oauth_token": token,
            "curate": curate,
            "mirror": mirror,
        },
        task_id=task_id,
    )
    return {
        "task_id": task_id,
        "source_opportunity_id": source_opportunity_id,
        "state": "QUEUED",
        "poll_with": "synthetic_profile_status",
    }


@register(
    name="synthetic_profile_status",
    description=(
        "Older name for synthetic_job_status, which follows any synthetic background job (prefer it). "
        "Readable by the same accounts as synthetic_job_status. Returns "
        "state (PENDING | PROGRESS | SUCCESS | FAILURE), the last progress message, and "
        "on success the job's result."
    ),
    input_schema={
        "type": "object",
        "properties": {"task_id": {"type": "string"}},
        "required": ["task_id"],
        "additionalProperties": False,
    },
    is_write=False,
)
def synthetic_profile_status(user, *, task_id: str) -> dict[str, Any]:
    return _job_status(user, task_id)


def _job_status(user, task_id: str, *, session_opp_ids: set[int] | None = None) -> dict[str, Any]:
    from celery.result import AsyncResult

    from config import celery_app

    # Only those who may follow the job read it (``_job_readable_by``). An unknown id and
    # somebody else's unreadable id get the same answer, so a guessed id reveals nothing,
    # not even that the job exists.
    if not _job_readable_by(user, task_id, session_opp_ids=session_opp_ids):
        raise MCPToolError("NOT_FOUND", f"No synthetic job {task_id!r} you can follow.")
    res = AsyncResult(task_id, app=celery_app)
    out: dict[str, Any] = {"task_id": task_id, "state": res.state}
    if res.state == "PROGRESS" and isinstance(res.info, dict):
        out.update({k: res.info.get(k) for k in ("current", "total", "message")})
    elif res.state == "SUCCESS":
        out["result"] = res.result
    elif res.state == "FAILURE":
        # str() rather than the exception object: the caller gets JSON, and a
        # traceback here would leak worker internals into an agent transcript.
        out["error"] = str(res.info)
    return out


@register(
    name="synthetic_profile_opps_bulk",
    description=(
        "ADVANCED -- most people want synthetic_clone_opp. Step 1 of 2 of a clone, for several "
        "opportunities: reads production, runs in the background; returns a task_id, poll "
        "synthetic_job_status. Profile multiple real opportunities into "
        "self-contained profile bundles. Each opp is profiled independently; "
        "failures are logged and skipped so a single bad opp doesn't abort the rest. "
        "Returns the resolved bundle_root (pass it to synthetic_generate_opps_bulk) "
        "plus the per-opp bundle handles. Use out_dir='gdrive:' for a durable, "
        "container-independent run that survives partial failures."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "source_opportunity_ids": {
                "type": "array",
                "items": {"type": "integer"},
                "description": "List of real opportunity IDs to profile.",
            },
            "curate": {
                "type": "boolean",
                "default": False,
                "description": (
                    "Floor flag rates and give degenerate clinical categoricals minority mass so "
                    "derived rates have variance to model (#670). Outcome fields such as child_alive "
                    "are never curated (#1189)."
                ),
            },
            "case_timelines": _CASE_TIMELINES_PARAM,
            "mirror": _MIRROR_ALIAS_PARAM,
            "out_dir": {
                "type": "string",
                "description": (
                    "Where to write the bundles: a local directory path, or "
                    "'gdrive:<folder_id>' (or bare 'gdrive:' to auto-create a run folder) "
                    "to persist them durably in Google Drive."
                ),
            },
        },
        "required": ["source_opportunity_ids"],
        "additionalProperties": False,
    },
    is_write=False,
)
def synthetic_profile_opps_bulk(
    user,
    *,
    source_opportunity_ids: list[int],
    out_dir: str = "gdrive:",
    curate: bool = False,
    case_timelines: bool = False,
    mirror: bool = False,
) -> dict[str, Any]:
    """QUEUED. Returns a task_id; poll synthetic_profile_status."""
    from connect_labs.labs.synthetic.tasks import run_synthetic_profile_opps_bulk

    mirror = mirror or case_timelines  # the profiler's switch is still named mirror internally

    for opp_id in source_opportunity_ids:
        _require_opportunity_access(user, opp_id)
    try:
        token = require_connect_token(user)
    except MCPToolError:
        raise MCPToolError("PERMISSION_DENIED", "No Connect token — cannot fetch production data.")

    opp_ids = list(source_opportunity_ids)
    limit_args = {"opportunity_ids": sorted(opp_ids), "out_dir": out_dir, "curate": curate, "mirror": mirror}
    running = _admit_profile(user, kind="bulk", opportunity_ids=opp_ids, args=limit_args)
    if running:
        return running
    task_id = _new_profile_task_id(user, kind="bulk", opportunity_ids=opp_ids, args=limit_args)
    run_synthetic_profile_opps_bulk.apply_async(
        kwargs={
            "source_opportunity_ids": source_opportunity_ids,
            "out_dir": out_dir,
            "oauth_token": token,
            "curate": curate,
            "mirror": mirror,
        },
        task_id=task_id,
    )
    return {
        "task_id": task_id,
        "requested": len(source_opportunity_ids),
        "state": "QUEUED",
        "poll_with": "synthetic_profile_status",
    }


@register(
    name="synthetic_fidelity_vs_source",
    description=(
        "PROD-TOUCHING. Score a clone against the REAL opportunity it was cloned from — "
        "the measurement that answers 'would an analysis run on this clone reach the same "
        "conclusion as on real data'. Regenerates the clone deterministically from its "
        "profile bundle, fetches the real opp's visits, and returns an overall 0-1 fidelity "
        "score plus its components: per-field normalized Wasserstein distance and "
        "out-of-range leakage, per-entity trajectory slope deltas (the growth-curve axis), "
        "and total-variation distance on visits-per-case and cases-per-FLW. "
        "Distinct from synthetic_fidelity_report, which only checks a clone against its OWN "
        "manifest (did generation hit its targets) and so cannot detect drift from reality. "
        "Output is aggregate statistics only — no row-level data leaves the source."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "bundle_dir": {
                "type": "string",
                "description": (
                    "The clone's profile bundle: a local path, or 'gdrive:<subfolder_id>'. "
                    "The clone is regenerated from it deterministically (same seed), so the "
                    "scored fixtures match what was registered."
                ),
            },
            "top_n_fields": {
                "type": "integer",
                "description": "Cap per-field detail in the response (default 15). The score always uses every field.",
            },
        },
        "required": ["bundle_dir"],
        "additionalProperties": False,
    },
    is_write=False,
)
@_runs_on_worker
def synthetic_fidelity_vs_source(user, *, bundle_dir: str, top_n_fields: int = 15) -> dict[str, Any]:
    try:
        token = require_connect_token(user)
    except Exception:
        raise MCPToolError("PERMISSION_DENIED", "No Connect token — cannot fetch the real source opportunity.")

    drive = DriveClient() if str(bundle_dir).startswith("gdrive:") else None
    if drive is not None:
        from connect_labs.labs.synthetic.bundle import GDriveBundleStore

        bundle = GDriveBundleStore(drive, "").read(str(bundle_dir)[len("gdrive:") :])
    else:
        bundle = read_bundle(bundle_dir)

    try:
        manifest = Manifest.from_yaml(bundle.manifest_yaml)
    except ManifestValidationError as exc:
        raise MCPToolError("INVALID_SCHEMA", str(exc))

    source_visits = _fetch_endpoint(settings.CONNECT_PRODUCTION_URL, bundle.source_opp_id, "user_visits", token)
    if not isinstance(source_visits, list) or not source_visits:
        raise MCPToolError("UPSTREAM_ERROR", f"No user_visits returned for source opp {bundle.source_opp_id}.")

    form_schema = parse_form_schema_from_app_json(bundle.app_structure, app_type="deliver")
    clone_visits = _generate(
        manifest=manifest,
        opportunity_detail=bundle.opportunity,
        form_schema=form_schema,
        app_structure=bundle.app_structure,
    ).get("user_visits", [])

    cohort = manifest.beneficiary_cohorts[0]
    numeric_paths = {
        path
        for path, dist in cohort.field_distributions.items()
        if isinstance(dist, (NormalDistribution, UniformDistribution))
    }
    if not numeric_paths:
        raise MCPToolError("INVALID_SCHEMA", "Bundle manifest declares no numeric fields to score.")

    report = compare_to_source(source_visits, clone_visits, numeric_paths=numeric_paths)

    fields = report.get("fields", {})
    worst = sorted(fields.items(), key=lambda kv: -kv[1].get("wasserstein_norm", 0.0))[:top_n_fields]
    return {
        "source_opportunity_id": bundle.source_opp_id,
        "score": report.get("score"),
        "source_visit_count": len(source_visits),
        "clone_visit_count": len(clone_visits),
        "visits_per_case_tvd": report.get("visits_per_case_tvd"),
        "cases_per_flw_tvd": report.get("cases_per_flw_tvd"),
        "fields_scored": len(fields),
        "worst_fields": dict(worst),
        "trajectory": report.get("trajectory", {}),
    }


@register(
    name="synthetic_generate_opp",
    description=(
        "ADVANCED -- most people want synthetic_clone_opp. Step 2 of 2 of a clone (reads no "
        "production data). Generate fixture data and register a labs-only "
        "synthetic opportunity from a profile bundle written by synthetic_profile_opp. "
        "Idempotent: if a SyntheticOpportunity cloned from the same source already "
        "exists and fresh=False, returns the existing row immediately (skipped=True). "
        "Pass fresh=True to regenerate from scratch, or target_opportunity_id to "
        "register onto a specific labs-only opp (bypasses the cloned_from lookup — "
        "how a source whose twin is claimed elsewhere gets a second, explicitly-placed twin)."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "bundle_dir": {
                "type": "string",
                "description": (
                    "Path to the bundle directory (e.g. /tmp/bundles/523), or "
                    "'gdrive:<subfolder_id>' for a bundle subfolder in Drive."
                ),
            },
            "program_id": {
                "type": "integer",
                "description": "Labs-only program to file this opp under. Optional: a new program is made if omitted.",
            },
            "program_name": {"type": "string", "default": "Labs Synthetic"},
            "org_name": {"type": "string", "default": "Labs Synthetic"},
            "fresh": {
                "type": "boolean",
                "default": False,
                "description": "If True, regenerate even if a row for this source already exists.",
            },
            "target_opportunity_id": {
                "type": "integer",
                "description": (
                    "Register onto THIS labs-only opp id, bypassing the cloned_from "
                    "idempotency lookup entirely; the existing twin (if any) is untouched."
                ),
            },
        },
        "required": ["bundle_dir"],
        "additionalProperties": False,
    },
    is_write=True,
)
@_runs_on_worker
def synthetic_generate_opp(
    user,
    *,
    bundle_dir: str,
    program_id: int | None = None,
    program_name: str = "Labs Synthetic",
    org_name: str = "Labs Synthetic",
    fresh: bool = False,
    target_opportunity_id: int | None = None,
) -> dict[str, Any]:
    if program_id is None:
        from connect_labs.labs.synthetic.provisioning import allocate_shared_program_id

        program_id = allocate_shared_program_id()
    else:
        _require_labs_only_program(user, program_id)
    if target_opportunity_id is not None:
        _require_labs_only_target(user, target_opportunity_id)
    drive = DriveClient()
    result = generate_opp_from_bundle(
        bundle_dir,
        drive=drive,
        program_id=program_id,
        program_name=program_name,
        org_name=org_name,
        fresh=fresh,
        target_opportunity_id=target_opportunity_id,
        # A fresh regeneration overwrites the source's existing twin, which the
        # SOURCE picks, not the caller, so it may be somebody else's.
        authorize=lambda opp_id: _require_labs_only_target(user, opp_id),
        created_by=user,
    )
    return {
        "source_opportunity_id": result.source_opportunity_id,
        "opportunity_id": result.opportunity_id,
        "gdrive_folder_id": result.gdrive_folder_id,
        "folder_url": result.folder_url,
        "record_counts": result.record_counts,
        "app_structure_present": result.app_structure_present,
        "skipped": result.skipped,
        "dropped_pool_paths": list(getattr(result, "dropped_pool_paths", []) or []),
        "parity": getattr(result, "parity", {}) or {},
    }


@register(
    name="synthetic_generate_opps_bulk",
    description=(
        "ADVANCED -- most people want synthetic_clone_opp. Step 2 of 2 of a clone, for several "
        "bundles (reads no production data). Generate fixtures and register labs-only "
        "synthetic opportunities for every bundle subdirectory under bundle_root. "
        "Allocates one shared program_id for the cohort. Per-opp failures are "
        "logged and skipped. Returns a list of CloneResult dicts."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "bundle_root": {
                "type": "string",
                "description": "Directory whose immediate subdirectories are bundle dirs.",
            },
            "program_name": {"type": "string", "default": "Labs Synthetic"},
            "org_name": {"type": "string", "default": "Labs Synthetic"},
            "fresh": {
                "type": "boolean",
                "default": False,
                "description": "If True, regenerate even where a row already exists.",
            },
        },
        "required": ["bundle_root"],
        "additionalProperties": False,
    },
    is_write=True,
)
@_runs_on_worker
def synthetic_generate_opps_bulk(
    user,
    *,
    bundle_root: str,
    program_name: str = "Labs Synthetic",
    org_name: str = "Labs Synthetic",
    fresh: bool = False,
) -> dict[str, Any]:
    drive = DriveClient()
    results = generate_opps_bulk(
        bundle_root,
        drive=drive,
        program_name=program_name,
        org_name=org_name,
        fresh=fresh,
        # Each bundle's existing twin is found by its source id, not chosen by the
        # caller, so a fresh run must not regenerate over one the caller cannot see.
        # A refused bundle is logged and skipped like any other per-opp failure.
        authorize=lambda opp_id: _require_labs_only_target(user, opp_id),
        created_by=user,
    )
    return {
        "results": [
            {
                "source_opportunity_id": r.source_opportunity_id,
                "opportunity_id": r.opportunity_id,
                "gdrive_folder_id": r.gdrive_folder_id,
                "folder_url": r.folder_url,
                "record_counts": r.record_counts,
                "app_structure_present": r.app_structure_present,
                "skipped": r.skipped,
                # Non-empty means the clone is missing data its source records.
                "dropped_pool_paths": list(getattr(r, "dropped_pool_paths", []) or []),
                "parity": getattr(r, "parity", {}) or {},
            }
            for r in results
        ],
        "succeeded": len(results),
    }


@register(
    name="synthetic_fidelity_report",
    description=(
        "Compare the synthetic fixtures in a profile bundle against the manifest "
        "they were generated from. Reads the bundle's manifest.yaml and "
        "user_visits fixture, then computes per-field mean/std/TVD deltas and a "
        "correlation Frobenius distance. Use this to verify that a generated "
        "dataset faithfully reproduces the target statistical shape."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "bundle_dir": {
                "type": "string",
                "description": "Path to the bundle directory (e.g. /tmp/bundles/523).",
            },
        },
        "required": ["bundle_dir"],
        "additionalProperties": False,
    },
    is_write=False,
)
def synthetic_fidelity_report(user, *, bundle_dir: str) -> dict[str, Any]:
    bundle = read_bundle(bundle_dir)
    try:
        manifest = Manifest.from_yaml(bundle.manifest_yaml)
    except ManifestValidationError as exc:
        raise MCPToolError("INVALID_SCHEMA", str(exc))

    form_schema = parse_form_schema_from_app_json(bundle.app_structure, app_type="deliver")
    synthetic_visits = _generate(
        manifest=manifest,
        opportunity_detail=bundle.opportunity,
        form_schema=form_schema,
        app_structure=bundle.app_structure,
    ).get("user_visits", [])

    report = compare(manifest, synthetic_visits)
    return {
        "bundle_dir": bundle_dir,
        "source_opportunity_id": bundle.source_opp_id,
        "synthetic_visit_count": len(synthetic_visits),
        **report,
    }


@register(
    name="synthetic_clone_profile",
    description=(
        "ADVANCED -- most people want synthetic_clone_opp. Step 1 of 2 of a cohort clone (reads "
        "production; runs in the background) for a whole cohort described by a YAML spec. The spec "
        "names opportunity_ids, the program (id + names), and bundle_root (use "
        "'gdrive:' for durable Drive storage). Profiles every opp into bundle_root and "
        "returns the UPDATED spec_yaml with the resolved bundle_root recorded — hand "
        "that returned spec straight to synthetic_clone_generate. Persists aggregate "
        "stats only; no row-level data."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "spec_yaml": {
                "type": "string",
                "description": (
                    "Cohort spec YAML: opportunity_ids (required), program_id, "
                    "program_name, org_name, bundle_root ('gdrive:' recommended)."
                ),
            },
        },
        "required": ["spec_yaml"],
        "additionalProperties": False,
    },
    is_write=False,
)
def synthetic_clone_profile(user, *, spec_yaml: str) -> dict[str, Any]:
    """QUEUED. Returns a task_id; poll synthetic_profile_status.

    The longest of the profiling calls — a cohort is every opportunity in the
    spec, one after another — so this is the one that could never have run
    inline.
    """
    from connect_labs.labs.synthetic.tasks import run_synthetic_clone_profile

    try:
        spec = CohortSpec.from_yaml(spec_yaml)
    except ValueError as exc:
        raise MCPToolError("INVALID_SCHEMA", str(exc))
    for opp_id in spec.opportunity_ids:
        _require_opportunity_access(user, opp_id)
    try:
        token = require_connect_token(user)
    except MCPToolError:
        raise MCPToolError("PERMISSION_DENIED", "No Connect token — cannot fetch production data.")

    limit_args = {"spec_yaml": spec_yaml}
    running = _admit_profile(user, kind="cohort", opportunity_ids=list(spec.opportunity_ids), args=limit_args)
    if running:
        return running
    task_id = _new_profile_task_id(user, kind="cohort", opportunity_ids=list(spec.opportunity_ids), args=limit_args)
    run_synthetic_clone_profile.apply_async(kwargs={"spec_yaml": spec_yaml, "oauth_token": token}, task_id=task_id)
    return {
        "task_id": task_id,
        "opportunity_ids": spec.opportunity_ids,
        "state": "QUEUED",
        "poll_with": "synthetic_profile_status",
    }


def _as_bool(name: str, value) -> bool:
    """A boolean that may arrive as the STRING "true"/"false" (MCP clients differ); "false"
    is truthy, so anything else is refused rather than read as True."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() in {"true", "false"}:
        return value.strip().lower() == "true"
    raise MCPToolError("INVALID_SCHEMA", f"{name} must be a boolean, got {value!r}.")


@register(
    name="synthetic_clone_generate",
    description=(
        "ADVANCED -- most people want synthetic_clone_opp. Step 2 of 2 of a cohort clone (reads no "
        "production data) for a whole cohort described by a YAML spec — the "
        "spec returned by synthetic_clone_profile. Reads the bundles from bundle_root "
        "and registers every opp as a labs-only opportunity under the spec's program_id "
        "(allocated + recorded back if unset) with program_name/org_name. Idempotent; "
        "pass fresh=true to regenerate. By default a source that already has a clone "
        "anywhere is reused (refresh in place); new_opportunities=true makes every source "
        "a NEW labs-only opportunity under this program, leaving existing clones untouched "
        "-- for a second, fresher copy of a cohort beside the old one."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "spec_yaml": {
                "type": "string",
                "description": "The cohort spec YAML returned by synthetic_clone_profile (bundle_root resolved).",
            },
            "fresh": {"type": "boolean", "default": False},
            "new_opportunities": {"type": "boolean", "default": False},
        },
        "required": ["spec_yaml"],
        "additionalProperties": False,
    },
    is_write=True,
    wants_progress=True,
)
@_runs_on_worker
def synthetic_clone_generate(
    user, *, spec_yaml: str, fresh: bool = False, new_opportunities: bool = False, progress=NULL_PROGRESS
) -> dict[str, Any]:
    try:
        spec = CohortSpec.from_yaml(spec_yaml)
    except ValueError as exc:
        raise MCPToolError("INVALID_SCHEMA", str(exc))
    if spec.program_id is not None:
        _require_labs_only_program(user, spec.program_id)
    drive = DriveClient()
    spec, results = generate_cohort(
        spec,
        drive=drive,
        fresh=fresh,
        progress=progress,
        authorize=lambda opp_id: _require_labs_only_target(user, opp_id),
        created_by=user,
        new_opportunities=_as_bool("new_opportunities", new_opportunities),
    )
    return {
        "spec_yaml": spec.to_yaml(),
        "program_id": spec.program_id,
        "program_name": spec.program_name,
        "generated": sum(1 for r in results if not r.skipped),
        "skipped": sum(1 for r in results if r.skipped),
        "opportunities": [
            {
                "source_opportunity_id": r.source_opportunity_id,
                "opportunity_id": r.opportunity_id,
                "skipped": r.skipped,
                # Non-empty means the clone is missing data its source records.
                "dropped_pool_paths": list(getattr(r, "dropped_pool_paths", []) or []),
                "parity": getattr(r, "parity", {}) or {},
            }
            for r in results
        ],
    }


# Every tool that runs on the worker takes `wait` (see _WAIT_PARAM).
for _name in (
    "synthetic_generate_from_manifest",
    "synthetic_env_ensure",
    "synthetic_fidelity_vs_source",
    "synthetic_generate_opp",
    "synthetic_generate_opps_bulk",
    "synthetic_clone_generate",
):
    get_tool(_name).input_schema["properties"]["wait"] = _WAIT_PARAM


# =============================================================================
# The starting point: clone an opportunity in one call, then follow one job.
# =============================================================================

_STATE_WORDS = {
    "PENDING": "Waiting to start (queued, or waiting for a free synthetic slot).",
    "RETRY": "Waiting for a free synthetic slot -- other clones are running.",
    "STARTED": "Running.",
    "PROGRESS": "Running.",
    "SUCCESS": "Done.",
    "FAILURE": "Failed.",
}


@register(
    name="synthetic_clone_opp",
    description=(
        "START HERE to make synthetic data. Clones one or more real opportunities into new synthetic "
        "(labs-only) opportunities, in one call, as a background job. It measures each real "
        "opportunity on the server and generates a clone from the measurements: every worker keeps "
        "its caseload, each case follows a timeline modelled on the real cases (growth, visit "
        "spacing, outcomes), and no real visit, case, name or date is copied. Returns a task_id at "
        "once; follow it with synthetic_job_status (a small opportunity takes a few minutes, a "
        "large one up to about 20). When it finishes you get the new opportunity ids, filed under "
        "a new program, already visible in your labs lists. You need access to each source "
        "opportunity. The program keeps what it was built from (its definition, in the program's "
        "'synthetic' settings), so later synthetic_programme_regenerate rebuilds it in place from "
        "fresh measurements. Name a template (e.g. 'kmc') or pass definition_yaml to build a "
        "program with more than a plain clone (curation, invented names, demo photo cases). "
        "SIMULATING A PROGRAMME THAT ALREADY RUNS, IN ANOTHER APP OR COUNTRY (e.g. 'simulate programme X in "
        "country Y'): this is the tool -- do not hand-write a manifest or copy an existing clone. Pass "
        "definition_yaml with a `transplant` block: the real opportunities to measure, the target (mutated) "
        "app, each partner's target areas (an admin area, a targeting submission, microplan work areas or a "
        "geometry) and its size (beneficiaries, workers, start date, days, most visits a worker-day). Each "
        "clone keeps the MEASURED answer distributions, is generated into the target app's questions and "
        "places, and carries a provenance record of what was measured, remapped, authored or left blank "
        "(docs/SYNTHETIC_OPPS.md, 'Transplant'). Works on the no-user-visit address: the profile is "
        "aggregate and nothing generated is real."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "source_opportunity_ids": {
                "type": "array",
                "items": {"type": "integer"},
                "minItems": 1,
                "description": "The real opportunities to clone (labs_context lists the ones you can access).",
            },
            "program_name": {
                "type": "string",
                "description": "Name for the new synthetic program the clones are filed under. Optional.",
            },
            "case_timelines": {
                "type": "boolean",
                "default": True,
                "description": (
                    "Model each case's timeline (default). false makes a faster clone that matches each "
                    "field's overall spread but does not follow individual cases over time."
                ),
            },
            "template": {
                "type": "string",
                "description": (
                    "Build from a reviewed template in the labs repo "
                    "(connect_labs/labs/synthetic/cohorts/<name>.yaml, e.g. 'kmc'): its sources, names, "
                    "curation, invented names and demo photo cases. "
                    "source_opportunity_ids may then be left out."
                ),
            },
            "definition_yaml": {
                "type": "string",
                "description": (
                    "Build from a definition you write: a cohort spec (opportunity_ids, program_name, org_name, "
                    "curate, case_timelines, person_names, image_config, transplant). source_opportunity_ids may "
                    "then be left out."
                ),
            },
            "target_app_json": {
                "type": "string",
                "description": (
                    "Transplant only, optional: the target app as JSON (CommCare HQ's application API response, "
                    "GET /a/<domain>/api/application/v1/<app_id>/), when labs cannot read it from HQ as you. "
                    "Labs keeps a copy so a regeneration reads the same app."
                ),
            },
        },
        "additionalProperties": False,
    },
    is_write=True,
)
def synthetic_clone_opp(
    user,
    *,
    source_opportunity_ids: list[int] | None = None,
    program_name: str | None = None,
    case_timelines: bool = True,
    template: str | None = None,
    definition_yaml: str | None = None,
    target_app_json: str | None = None,
) -> dict[str, Any]:
    definition = _clone_definition(
        source_opportunity_ids=source_opportunity_ids,
        program_name=program_name,
        case_timelines=case_timelines,
        template=template,
        definition_yaml=definition_yaml,
    )
    return _queue_programme_generation(
        user, definition=definition, program_id=None, kind="clone_opp", target_app_json=target_app_json
    )


def clone_opp_from_page(
    user,
    *,
    session_opp_ids: set[int],
    source_opportunity_ids: list[int] | None = None,
    program_name: str | None = None,
    case_timelines: bool = True,
    template: str | None = None,
) -> dict[str, Any]:
    """The clone form's ``synthetic_clone_opp``: the same job, authorized from the session's org data.

    Not a tool. ``session_opp_ids`` comes from ``registry.accessible_opp_ids(request)``, which only
    a signed-in web request has; see ``_require_session_opportunity_access`` (connect-labs#3481).
    """
    definition = _clone_definition(
        source_opportunity_ids=source_opportunity_ids,
        program_name=program_name,
        case_timelines=case_timelines,
        template=template,
        definition_yaml=None,
    )
    return _queue_programme_generation(
        user, definition=definition, program_id=None, kind="clone_opp", session_opp_ids=session_opp_ids
    )


def _clone_definition(
    *,
    source_opportunity_ids: list[int] | None,
    program_name: str | None,
    case_timelines: bool,
    template: str | None,
    definition_yaml: str | None,
) -> dict:
    from connect_labs.labs.synthetic import definitions

    if template and definition_yaml:
        raise MCPToolError("INVALID_SCHEMA", "Pass a template or a definition_yaml, not both.")
    try:
        if template:
            definition = definitions.template_definition(template)
        elif definition_yaml:
            definition = definitions.definition_from_yaml(definition_yaml)
        else:
            if not source_opportunity_ids:
                raise MCPToolError(
                    "INVALID_SCHEMA", "Name the source_opportunity_ids to clone, or a template / definition_yaml."
                )
            definition = definitions.definition_from_spec(
                CohortSpec(
                    opportunity_ids=[int(x) for x in source_opportunity_ids],
                    program_name=program_name
                    or f"Synthetic clone of {', '.join(str(i) for i in source_opportunity_ids)}",
                    org_name="Labs Synthetic",
                    mirror=bool(case_timelines),
                )
            )
        if source_opportunity_ids and (template or definition_yaml):
            definition["opportunity_ids"] = [int(x) for x in source_opportunity_ids]
        if program_name and (template or definition_yaml):
            definition["program_name"] = program_name
        definitions.spec_from_definition(definition)
    except ValueError as exc:
        raise MCPToolError("INVALID_SCHEMA", str(exc))
    return definition


def _resolve_transplant(user, definition: dict, target_app_json: str | None) -> dict | None:
    """A transplant's target app and places, read as `user` now (transplant_resolve.py), or None."""
    transplant = definition.get("transplant")
    if not transplant:
        if target_app_json:
            raise MCPToolError("INVALID_SCHEMA", "target_app_json is for a transplant; the definition has none.")
        return None
    from connect_labs.labs.synthetic import transplant_resolve

    app_json = None
    if target_app_json:
        try:
            app_json = json.loads(target_app_json)
        except ValueError as exc:
            raise MCPToolError("INVALID_SCHEMA", f"target_app_json is not JSON: {exc}")
        if not isinstance(app_json, dict) or not app_json.get("modules"):
            raise MCPToolError("INVALID_SCHEMA", "target_app_json is an HQ application (an object with modules).")
    try:
        resolved = transplant_resolve.resolve(
            user, transplant, opportunity_ids=[int(x) for x in definition["opportunity_ids"]], app_json=app_json
        )
        if app_json is not None:
            # Kept, so a regeneration (which has no JSON to hand) reads the same app.
            transplant.setdefault("target_app", {})["drive_file_id"] = transplant_resolve.keep_supplied_app(app_json)
    except ValueError as exc:
        raise MCPToolError("INVALID_SCHEMA", str(exc))
    return resolved


def _queue_programme_generation(
    user,
    *,
    definition: dict,
    program_id: int | None,
    kind: str,
    session_opp_ids: set[int] | None = None,
    target_app_json: str | None = None,
) -> dict[str, Any]:
    """Queue the one generation job (first build or regeneration), as `user`, after checking access.

    ``session_opp_ids`` is given only by a web page (the session's org data); a tool call leaves
    it None and every source is checked against production (``_require_opportunity_access``).
    """
    from connect_labs.labs.synthetic.tasks import run_synthetic_programme_generate

    from .. import profile_limits
    from ..visit_access import caller_restricted

    opp_ids = [int(x) for x in definition["opportunity_ids"]]
    for opp_id in opp_ids:
        if session_opp_ids is None:
            _require_opportunity_access(user, opp_id)
        else:
            _require_session_opportunity_access(user, opp_id, session_opp_ids)
    try:
        token = require_connect_token(user)
    except MCPToolError:
        raise MCPToolError("PERMISSION_DENIED", "No Connect token -- cannot read the real opportunities.")
    transplant_resolved = _resolve_transplant(user, definition, target_app_json)
    limit_args = {"opportunity_ids": sorted(opp_ids), "program_id": program_id, "definition": definition}
    running = _admit_profile(user, kind=kind, opportunity_ids=opp_ids, args=limit_args)
    if running:
        return {**running, "poll_with": "synthetic_job_status"}
    task_id = _new_profile_task_id(user, kind=kind, opportunity_ids=opp_ids, args=limit_args)
    # Whoever can use the sources (or the program) follows the job too, not only its starter
    # (connect-labs#3476).
    _set_job_sources(task_id, opp_ids)
    profile_limits.share(user, task_id, kind=kind, opportunity_ids=opp_ids)
    if program_id is not None:
        _set_job_program(task_id, program_id)
    run_synthetic_programme_generate.apply_async(
        kwargs={
            "definition": definition,
            "program_id": program_id,
            "oauth_token": token,
            "user_id": user.pk,
            "restricted": caller_restricted(),
            **({"transplant_resolved": transplant_resolved} if transplant_resolved else {}),
        },
        task_id=task_id,
    )
    labs = (getattr(settings, "LABS_PUBLIC_URL", "") or "").rstrip("/")
    return {
        "task_id": task_id,
        "state": "QUEUED",
        "poll_with": "synthetic_job_status",
        "status_url": f"{labs}/labs/synthetic/clone/{task_id}/",
        "what_happens": (
            "Step 1 of 2 measures the real opportunities; step 2 "
            + ("regenerates the program's clones in place." if program_id else "generates the clones.")
        ),
    }


@register(
    name="synthetic_programme_regenerate",
    description=(
        "Regenerate a synthetic program: measure its real source opportunities afresh and rebuild every "
        "clone in it IN PLACE from its stored definition (the program's 'synthetic' settings: sources, "
        "names, curation, invented names, demo photo cases). Every opportunity keeps its id, so the "
        "program's reports and links keep working. Runs as you, in the background: you need access to "
        "each source opportunity. Returns a task_id; follow it with synthetic_job_status (anyone who can "
        "use the program can follow it). To change what it makes, pass definition_yaml (or a template) "
        "-- saved to the program first, attributed and undoable -- or edit it with labs_config_set "
        "(namespace 'synthetic'). The same thing as the Regenerate button on /labs/synthetic/. A "
        "transplant programme re-reads its target app and places as you and rebuilds each clone in place."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "program_id": {"type": "integer", "description": "The synthetic (labs-only) program to regenerate."},
            "definition_yaml": {
                "type": "string",
                "description": "Optional: a new definition (cohort spec) to save on the program before regenerating.",
            },
            "template": {
                "type": "string",
                "description": "Optional: replace the program's definition with a repo template (e.g. 'kmc') first.",
            },
        },
        "required": ["program_id"],
        "additionalProperties": False,
    },
    is_write=True,
)
def synthetic_programme_regenerate(
    user, *, program_id: int, definition_yaml: str | None = None, template: str | None = None
) -> dict[str, Any]:
    return _regenerate_programme(user, program_id=program_id, definition_yaml=definition_yaml, template=template)


@register(
    name="synthetic_programme_definition_set",
    description=(
        "Save a synthetic (labs-only) program's definition WITHOUT running it, so a person can start "
        "the job themselves with the Regenerate button on /labs/synthetic/, under their own signed-in "
        "session. Use this when the source opportunities are ones you (an agent) cannot read: never "
        "ask the person for a labs token to run synthetic_clone_opp; save the definition here and send "
        "them the page. The definition is validated (sources, transplant block, sizes) and saved "
        "attributed and undoable. For a transplant whose target app the person may not be able to "
        "read in HQ, pass target_app_json (HQ's application API response): labs keeps a copy and the "
        "regeneration reads that copy. Nothing is measured or generated by this call."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "program_id": {"type": "integer", "description": "The synthetic (labs-only) program."},
            "definition_yaml": {"type": "string", "description": "The definition (cohort spec), as YAML."},
            "target_app_json": {
                "type": "string",
                "description": "Optional, transplants only: the target app's JSON, kept by labs for the run.",
            },
        },
        "required": ["program_id", "definition_yaml"],
        "additionalProperties": False,
    },
    is_write=True,
)
def synthetic_programme_definition_set(
    user, *, program_id: int, definition_yaml: str, target_app_json: str | None = None
) -> dict[str, Any]:
    from connect_labs.labs.access.scopes import Caller
    from connect_labs.labs.synthetic import definitions, transplant_resolve
    from connect_labs.scope_config import service

    program_id = int(program_id)
    _require_labs_only_program(user, program_id)
    try:
        definition = definitions.definition_from_yaml(definition_yaml)
    except ValueError as exc:
        raise MCPToolError("INVALID_SCHEMA", str(exc))
    transplant = definition.get("transplant")
    if target_app_json:
        if not transplant:
            raise MCPToolError("INVALID_SCHEMA", "target_app_json is for a transplant; the definition has none.")
        try:
            app_json = json.loads(target_app_json)
        except ValueError as exc:
            raise MCPToolError("INVALID_SCHEMA", f"target_app_json is not JSON: {exc}")
        if not isinstance(app_json, dict) or not app_json.get("modules"):
            raise MCPToolError("INVALID_SCHEMA", "target_app_json is an HQ application (an object with modules).")
        try:
            transplant.setdefault("target_app", {})["drive_file_id"] = transplant_resolve.keep_supplied_app(app_json)
        except ValueError as exc:
            raise MCPToolError("INVALID_SCHEMA", str(exc))
    try:
        definitions.save_definition(
            program_id, definition, Caller(user=user), via="mcp:synthetic_programme_definition_set"
        )
    except service.Forbidden as exc:
        raise MCPToolError("PERMISSION_DENIED", str(exc))
    except service.ConfigError as exc:
        raise MCPToolError("INVALID_SCHEMA", str(exc))
    labs = (getattr(settings, "LABS_PUBLIC_URL", "") or "").rstrip("/")
    return {
        "program_id": program_id,
        "saved": True,
        "ran": False,
        "sources": [int(x) for x in definition.get("opportunity_ids") or []],
        "clones": [c.get("name") for c in (transplant or {}).get("clones") or []],
        "target_app_kept": bool(transplant and (transplant.get("target_app") or {}).get("drive_file_id")),
        "start_it_here": f"{labs}/labs/synthetic/",
        "how": "The person clicks Regenerate on this program at start_it_here; it runs as them.",
    }


def regenerate_programme_from_page(user, *, program_id: int, session_opp_ids: set[int]) -> dict[str, Any]:
    """The Regenerate button: the same job, its sources authorized from the session's org data."""
    return _regenerate_programme(user, program_id=program_id, session_opp_ids=session_opp_ids)


def _regenerate_programme(
    user,
    *,
    program_id: int,
    definition_yaml: str | None = None,
    template: str | None = None,
    session_opp_ids: set[int] | None = None,
) -> dict[str, Any]:
    from connect_labs.labs.access.scopes import Caller
    from connect_labs.labs.synthetic import definitions
    from connect_labs.scope_config import service

    program_id = int(program_id)
    _require_labs_only_program(user, program_id)
    if template and definition_yaml:
        raise MCPToolError("INVALID_SCHEMA", "Pass a template or a definition_yaml, not both.")
    if template or definition_yaml:
        try:
            new = (
                definitions.template_definition(template)
                if template
                else definitions.definition_from_yaml(definition_yaml)
            )
            definitions.save_definition(program_id, new, Caller(user=user), via="mcp:synthetic_programme_regenerate")
        except ValueError as exc:
            raise MCPToolError("INVALID_SCHEMA", str(exc))
        except service.Forbidden as exc:
            raise MCPToolError("PERMISSION_DENIED", str(exc))
        except service.ConfigError as exc:
            raise MCPToolError("INVALID_SCHEMA", str(exc))
    definition = definitions.definition_for(program_id)
    if not definition:
        raise MCPToolError(
            "NOT_FOUND",
            f"Program {program_id} has no synthetic definition, so there is nothing to regenerate it from. "
            "Pass template (e.g. 'kmc') or definition_yaml to give it one.",
        )
    return _queue_programme_generation(
        user, definition=definition, program_id=program_id, kind="regenerate", session_opp_ids=session_opp_ids
    )


_JOB_PROGRAM_KEY = "synthetic:job-program:{task_id}"


_JOB_SOURCES_KEY = "synthetic:job-sources:{task_id}"


def _set_job_program(task_id: str, program_id: int) -> None:
    """The program a generation job builds or regenerates, so the program's members can follow it.

    A regeneration knows it when queued; a first build records it when it has made the program.
    """
    from django.core.cache import cache

    cache.set(_JOB_PROGRAM_KEY.format(task_id=task_id), int(program_id), _PROFILE_OWNER_TTL_SECONDS)


def _set_job_sources(task_id: str, opportunity_ids: list[int]) -> None:
    """The real opportunities a generation job measures, so whoever can use them can follow it."""
    from django.core.cache import cache

    cache.set(_JOB_SOURCES_KEY.format(task_id=task_id), [int(o) for o in opportunity_ids], _PROFILE_OWNER_TTL_SECONDS)


def _job_readable_by(user, task_id: str, *, session_opp_ids: set[int] | None = None) -> bool:
    """Who may follow a job (its state, progress and error -- connect-labs#3476):

    * its starter;
    * anyone who may use the program it builds or regenerates;
    * for a clone or regeneration, anyone who may use EVERY source opportunity it measures. The
      job only says how its work on those opportunities is going, which such a person may read
      anyway.

    A profiling job records no sources, so it stays its starter's alone: its result is a manifest
    built from a real opportunity. ``session_opp_ids`` is the web pages' way to check the sources
    (the session's org data, no outbound call); a tool call leaves it None and asks production.
    """
    if _profile_task_owned_by(user, task_id):
        return True
    from django.core.cache import cache

    program_id = cache.get(_JOB_PROGRAM_KEY.format(task_id=task_id))
    if program_id is not None:
        from connect_labs.labs.access.scopes import Caller
        from connect_labs.scope_config import service
        from connect_labs.scope_config.scopes import Scope

        if service.refusal(Caller(user=user), Scope.of("program", program_id)) is None:
            return True

    sources = cache.get(_JOB_SOURCES_KEY.format(task_id=task_id))
    if not sources or not getattr(user, "is_authenticated", False):
        return False
    try:
        for opp_id in sources:
            if session_opp_ids is None:
                _require_opportunity_access(user, opp_id)
            else:
                _require_session_opportunity_access(user, opp_id, session_opp_ids)
    except MCPToolError as error:
        if error.code == "PERMISSION_DENIED":
            return False
        raise
    return True


@register(
    name="synthetic_job_status",
    description=(
        "Follow a synthetic background job: synthetic_clone_opp, a profile, or a generation that returned "
        "a task_id. Says in plain words where it is ('Step 1 of 2: measuring...'), and when it is done, "
        "returns its result (for a clone: the new opportunity ids and how to open them), or why it "
        "failed. Readable by the account that started it, and for a clone or regeneration by anyone "
        "who can access all of its source opportunities or the program it builds."
    ),
    input_schema={
        "type": "object",
        "properties": {"task_id": {"type": "string"}},
        "required": ["task_id"],
        "additionalProperties": False,
    },
    is_write=False,
)
def synthetic_job_status(user, *, task_id: str) -> dict[str, Any]:
    return _with_status_words(_job_status(user, task_id))


def job_status_from_page(user, *, task_id: str, session_opp_ids: set[int]) -> dict[str, Any]:
    """``synthetic_job_status`` for the status page: its sources checked against the session's org data."""
    return _with_status_words(_job_status(user, task_id, session_opp_ids=session_opp_ids))


def _with_status_words(out: dict[str, Any]) -> dict[str, Any]:
    out["status"] = out.get("message") or _STATE_WORDS.get(out["state"], out["state"])
    return out
