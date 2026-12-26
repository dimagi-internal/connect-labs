"""Workflow tools — live-instance iteration from Claude Code."""

import logging
import re
from datetime import date
from pathlib import Path

import connect_labs.workflow as _workflow_pkg
from connect_labs.labs.integrations.connect.oauth import fetch_user_organization_data
from connect_labs.workflow import public_shares
from connect_labs.workflow.data_access import PipelineDataAccess, RunKept, WorkflowDataAccess, kept_for

from ..connect_token import require_connect_token
from ..tool_registry import MCPToolError, register

logger = logging.getLogger(__name__)


def _collect_user_opportunity_ids(access_token: str, user=None) -> set[int]:
    """Return the set of opportunity IDs the caller can see on production Connect.

    Used to validate opportunity_ids before persisting them on a workflow
    definition — matches the validation the Labs web-app does at
    ``workflow/views.py`` so multi-opp writes from the MCP stay in lockstep.
    Returns an empty set if the upstream call fails; the caller is expected to
    treat that as \"cannot validate\" and either error or skip as appropriate.
    """
    # ``user`` is who require_connect_token minted this token for, so it is the
    # token's proven owner and safe to key the org-tree cache on.
    data = fetch_user_organization_data(access_token, owner=getattr(user, "username", None))
    if not data:
        return set()
    return {opp.get("id") for opp in data.get("opportunities") or [] if opp.get("id") is not None}


def _collect_labs_only_opp_ids(user) -> set[int]:
    """Labs-only synthetic opp IDs visible to the caller (registry-backed, no prod call).

    Mirrors the merge ``labs/context.py:_merge_labs_only_opps`` performs for
    labs_context — without this, multi-opp validation rejects the very synthetic
    opps the caller can see and run workflows on (e.g. a clone cohort under a
    labs-only program), because they never appear in production's opp list.

    The walk itself now lives in ``labs/access/scopes.py`` alongside the
    programme and organisation projections of the same query, so there is one
    place that decides which synthetic opps a caller can see rather than one
    per consumer.
    """
    from connect_labs.labs.access.scopes import labs_only_opportunity_ids

    return labs_only_opportunity_ids(user)


def _data_access(user, opportunity_id=None, program_id=None, organization_id=None) -> WorkflowDataAccess:
    """Build a WorkflowDataAccess for the user, carrying their Connect token.

    BaseDataAccess accepts access_token as a direct kwarg. The scope IDs are
    also passed at construction time so labs_api is initialised with the correct
    opportunity_id / program_id / organization_id for scoped API calls.
    """
    token = require_connect_token(user)
    return WorkflowDataAccess(
        access_token=token,
        opportunity_id=opportunity_id,
        program_id=program_id,
        organization_id=organization_id,
    )


@register(
    name="workflow_list",
    description=(
        "List workflows visible to the calling user. "
        "Scope by exactly one of: opportunity_id, program_id, organization_id. "
        "kind='page' lists only pages (workflows with no runs, workflow/page_mode.py); kind='workflow' "
        "only the rest. Returns minimal metadata; use workflow_get to fetch the full workflow."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "opportunity_id": {"type": "integer"},
            "program_id": {"type": "integer"},
            "organization_id": {"type": "integer"},
            "kind": {"type": "string", "enum": ["page", "workflow"]},
        },
        "additionalProperties": False,
    },
)
def workflow_list(user, opportunity_id=None, program_id=None, organization_id=None, kind=None):
    scope_count = sum(1 for x in (opportunity_id, program_id, organization_id) if x is not None)
    if scope_count != 1:
        raise MCPToolError(
            "INVALID_SCHEMA",
            "workflow_list requires exactly one of opportunity_id / program_id / organization_id.",
        )

    da = _data_access(
        user,
        opportunity_id=opportunity_id,
        program_id=program_id,
        organization_id=organization_id,
    )
    try:
        # list_definitions() uses the scope set at construction time (via labs_api).
        # Scope params are NOT accepted by list_definitions() itself.
        definitions = da.list_definitions()
    finally:
        da.close()
    from connect_labs.workflow.page_mode import is_page

    if kind is not None:
        definitions = [d for d in definitions if is_page(d) == (kind == "page")]

    return {
        "workflows": [
            {
                "id": d.id,
                "name": d.name,
                "description": d.description,
                "template_type": d.template_type,
                "kind": "page" if is_page(d) else "workflow",
                # updated_at is not on LocalLabsRecord; omit rather than error
                "updated_at": None,
                "pipeline_source_count": len(d.pipeline_sources),
            }
            for d in definitions
        ]
    }


#: Definition config a workflow's render code writes as people use it, without asking
#: them (the page sandbox's ``own`` route ``/labs/workflow/api/<def>/audit-batch-config/``).
#: Code a no-user-visit caller authored could copy visit values in there, so that caller
#: is not shown it (token_scopes, "residual risk").
RENDER_WRITTEN_CONFIG_KEYS = ("audit_batch",)


def _config_for_caller(config: dict) -> dict:
    from ..visit_access import caller_restricted

    if not isinstance(config, dict) or not caller_restricted():
        return config
    withheld = [key for key in RENDER_WRITTEN_CONFIG_KEYS if key in config]
    if not withheld:
        return config
    out = {k: v for k, v in config.items() if k not in withheld}
    out["_withheld"] = {
        key: "written by the page as people use it; not shown without access to user visit data" for key in withheld
    }
    return out


@register(
    name="workflow_get",
    description=(
        "Fetch everything needed to iterate on a workflow in one call: "
        "definition (name, description, statuses, config), latest render_code "
        "with its version number, linked pipeline metadata, and (if the "
        "workflow was created from a run-shaped template) saved-runs metadata "
        "from the template registry: supports_saved_runs, snapshot_inputs, "
        "and snapshot_schema. Use saved-runs metadata to know whether render "
        "code should expect the `view` prop (in_progress|completed lifecycle) "
        "and what shape `view.X` will have when the run is completed. "
        "Set include_render_code=false for a lighter response when you only "
        "need metadata (render_code can be 20+ KB)."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "workflow_id": {"type": "integer"},
            "opportunity_id": {
                "type": "integer",
                "description": "Scope by the owning opportunity (per-opp workflow). Provide this OR program_id.",
            },
            "program_id": {
                "type": "integer",
                "description": "Scope by the owning program (program-owned workflow). Provide this OR opportunity_id.",
            },
            "include_render_code": {
                "type": "boolean",
                "description": (
                    "When false, render_code is omitted and render_code_version "
                    "is still returned. Defaults to true."
                ),
            },
        },
        "required": ["workflow_id"],
        "additionalProperties": False,
    },
)
def workflow_get(
    user, workflow_id: int, opportunity_id: int = None, program_id: int = None, include_render_code: bool = True
):
    """Fetch one workflow with all the context needed to edit it."""
    from connect_labs.semantic.workflow_binding import registry_binding

    if (opportunity_id is None) == (program_id is None):
        raise MCPToolError("INVALID_SCHEMA", "Provide exactly one of opportunity_id / program_id.")
    token = require_connect_token(user)

    wda = WorkflowDataAccess(access_token=token, opportunity_id=opportunity_id, program_id=program_id)
    try:
        definition = wda.get_definition(workflow_id)
        if definition is None:
            raise MCPToolError("NOT_FOUND", f"No workflow with id {workflow_id}")

        # get_render_code is the actual method name (not get_latest_render_code)
        render_code = wda.get_render_code(workflow_id)
        from connect_labs.workflow.render_source import resolve_render_code

        resolved_code, render_source = resolve_render_code(wda, definition)
        pipeline_sources = definition.data.get("pipeline_sources", [])

        # Fetch each linked pipeline's summary.
        pda = PipelineDataAccess(access_token=token, opportunity_id=opportunity_id, program_id=program_id)
        pda.use_sources(pipeline_sources)
        try:
            enriched_sources = []
            for src in pipeline_sources:
                pid = src.get("pipeline_id")
                pdef = pda.get_definition(pid) if pid else None
                enriched_sources.append(
                    {
                        "pipeline_id": pid,
                        "alias": src.get("alias"),
                        # Set when the pipeline is REFERENCED from another scope (e.g. a
                        # synthetic workflow on a real pipeline): edits to it happen there.
                        **({"home_scope": src["home_scope"]} if src.get("home_scope") else {}),
                        # "on_demand": not streamed to the run page; render code reads
                        # it with actions.queryPipelineRows. Absent = "eager".
                        "load": src.get("load") or "eager",
                        "name": pdef.name if pdef else None,
                        "schema_summary": {
                            "field_count": len(pdef.data.get("schema", {}).get("fields", [])) if pdef else 0,
                        },
                    }
                )
        finally:
            pda.close()
    finally:
        wda.close()

    out = {
        "id": definition.id,
        "name": definition.name,
        "description": definition.description,
        "statuses": definition.data.get("statuses", []),
        "config": _config_for_caller(definition.data.get("config", {})),
        "template_type": definition.template_type,
        "render_code_version": render_code.version if render_code else None,
        # Where the page's render comes from: this workflow's stored copy, or the
        # deployed template it follows (render_source) -- in which case the stored
        # copy is not what anyone sees.
        "render_source": render_source,
        "pipeline_sources": enriched_sources,
        # WHERE THIS WORKFLOW'S INDICATOR DEFINITIONS COME FROM. Unbound means the
        # built-in on-disk registry, which changes only on a deploy -- and nothing
        # used to say so: the real KMC reports ran on the on-disk copy for weeks
        # while edits went to a record that only the synthetic workflow was bound
        # to. Stated here so the question "which registry is this?" has an answer.
        "registry": registry_binding(definition),
        # The opportunities a multi-opp workflow reads, and -- when they follow its
        # program (workflow/program_opportunities.py) -- the rule that resolved them.
        "opportunity_ids": definition.data.get("opportunity_ids") or [],
        "opportunity_source": definition.data.get("opportunity_source"),
    }

    # Saved-runs metadata — resolved the same way completion resolves it: the
    # definition's own snapshot_inputs manifest first, template registry as
    # fallback. `source` tells callers who owns the contract. Tells callers
    # whether render code should expect the `view` prop and what shape the
    # snapshot takes when the run is completed. See WORKFLOW_REFERENCE.md
    # §"Saved-runs templates".
    from connect_labs.workflow.templates import TEMPLATES as _TEMPLATES
    from connect_labs.workflow.templates import resolve_snapshot_contract as _resolve_contract

    template = _TEMPLATES.get(definition.template_type) if definition.template_type else None
    contract = _resolve_contract(definition)
    if contract["ok"]:
        saved_runs_meta: dict = {
            "supports_saved_runs": True,
            "source": contract["source"],
        }
        if contract["snapshot_inputs"] is not None:
            saved_runs_meta["snapshot_inputs"] = contract["snapshot_inputs"]
        if template and "snapshot_schema" in template:
            saved_runs_meta["snapshot_schema"] = template["snapshot_schema"]
        # Whether the snapshot shape is computed (Python hook) vs verbatim
        # capture of the declared inputs.
        saved_runs_meta["has_build_snapshot_hook"] = contract["source"] == "template_hook"
        # A DECLARED BUILDER is also computed server-side, and is the preferred shape:
        # the spec rides on the definition, so the snapshot can be changed through
        # workflow_update_definition with no deploy, where a hook cannot.
        declared_builder = (contract.get("snapshot_inputs") or {}).get("builder")
        if declared_builder:
            saved_runs_meta["snapshot_builder"] = declared_builder
        # The operational consequence, spelled out — it is the single fact that
        # decides whether workflow_save_snapshot works unattended, and a caller had
        # no way to infer it from the boolean alone.
        if declared_builder:
            saved_runs_meta["snapshot_via_api"] = "server_side"
            saved_runs_meta["snapshot_note"] = (
                f"workflow_save_snapshot builds this snapshot server-side via the "
                f"{declared_builder!r} builder: create a run and complete it, no page visit "
                "needed. The builder's spec is this workflow's own snapshot_inputs, so it is "
                "patchable with workflow_update_definition — no deploy."
            )
        elif saved_runs_meta["has_build_snapshot_hook"]:
            saved_runs_meta["snapshot_via_api"] = "server_side"
            saved_runs_meta["snapshot_note"] = (
                "workflow_save_snapshot builds this snapshot server-side: create a run and "
                "complete it, no page visit needed."
            )
        else:
            declared = list((contract.get("snapshot_inputs") or {}).get("state_keys") or [])
            saved_runs_meta["snapshot_via_api"] = "requires_staged_state" if declared else "declarative"
            if declared:
                saved_runs_meta["snapshot_note"] = (
                    "This template has NO server-side build_snapshot hook: its snapshot is "
                    f"whatever its render staged into run state under {declared}. "
                    "workflow_save_snapshot on a run nobody has opened is refused rather than "
                    "freezing an empty snapshot. Stage those keys via "
                    "POST /labs/workflow/api/run/<run_id>/state/ first, or add a build_snapshot hook."
                )
        out["saved_runs"] = saved_runs_meta
    elif template is not None:
        out["saved_runs"] = {
            "supports_saved_runs": False,
            "has_build_snapshot_hook": callable(template.get("build_snapshot")),
        }

    if include_render_code:
        # What the page actually renders -- the template's code for a follower.
        out["render_code"] = resolved_code
    return out


def _validate_render_code(jsx: str) -> None:
    """Minimal validation for render_code: reject what is obviously broken (empty,
    oversized, doesn't parse, defines no ``WorkflowUI``) and let everything else
    through; Babel in the browser still has the last word at render time. Policy
    constraints like `var`-only or naming conventions used to live here but were
    removed — they block valid modern JS (``let``,
    ``const``, arrow-function components) and give no benefit the client
    can't provide at render time with a clearer error. The check is shared with
    a data space's artifacts (``render_code_lint.render_code_problem``).
    """
    from connect_labs.workflow.render_code_lint import render_code_problem

    problem = render_code_problem(jsx)
    if problem:
        raise MCPToolError("INVALID_JSX", problem)


def _save_versioned(wda, user, workflow_id, code, *, expected_version, note="", source=""):
    """Save render code as a new version (workflow/render_code_versions.py), refusing a stale write.

    `version` is still passed for readers of the call; the DAO numbers versions itself."""
    from connect_labs.workflow.render_code_versions import RenderCodeVersionConflict, author_of

    try:
        return wda.save_render_code(
            definition_id=workflow_id,
            component_code=code,
            version=expected_version + 1,
            expected_version=expected_version,
            author=author_of(user),
            note=note or "",
            source=source,
        )
    except RenderCodeVersionConflict as exc:
        raise MCPToolError(
            "VERSION_CONFLICT",
            f"render_code is at version {exc.current}, not {exc.expected}. Call workflow_get to re-read and retry.",
            details={"server_version": exc.current, "expected": exc.expected},
        ) from None


def _attach_render_code_warning(result: dict, jsx: str) -> dict:
    """Name any CSS class the deployed stylesheet bundles don't define.

    Advisory only, attached to a SUCCESSFUL write. render_code lives in the
    database, so Tailwind never scans it and silently ships without whatever
    utilities labs' own sources happen not to contain — an invisible bar, a
    zero-height wrapper, no error anywhere (labs#1294). This is the signal an
    authoring agent needs at the moment of the write. It is not a rejection:
    see connect_labs/workflow/render_code_lint.py for why.
    """
    from connect_labs.workflow.render_code_lint import render_code_warning

    try:
        warning = render_code_warning(jsx)
    except Exception:  # never let an advisory check break a successful write
        logger.exception("render_code class check failed")
        return result
    if warning:
        result["render_code_warning"] = warning
    return result


from connect_labs.workflow.templates import (  # noqa: E402  # isort: skip
    create_workflow_from_template as _create_workflow_from_template,
)
from connect_labs.workflow.templates import companion_links  # noqa: E402

_DEFINITION_PATCH_ALLOWED = {
    "name",
    "description",
    "statuses",
    "config",
    "snapshot_inputs",
    "registry_source",
    "render_source",
    "supply_sources",
    # Pages (workflow/page_mode.py) and the sources any render may read.
    "kind",
    "page",
    "workflow_sources",
    "config_reads",
    # {program_id[, exclude_opportunity_ids]}: read every opportunity of that program
    # the viewer can access, resolved on each read (workflow/program_opportunities.py).
    "opportunity_source",
}

_SNAPSHOT_INPUTS_ALLOWED_KEYS = {"pipelines", "workers", "state_keys", "supply"}


def _validate_pipeline_home_scope(home_scope, token: str, pipeline_id: int) -> dict:
    """One home-scope key, an integer, and the pipeline actually readable there.

    A reference that cannot be read would break the workflow at its next load, for
    whoever opens it -- so it is proven on the write path, the same rule a registry
    binding follows.
    """
    from connect_labs.workflow.data_access import PIPELINE_HOME_SCOPE_KEYS, PipelineDataAccess

    if home_scope == {"public": True}:
        # A pipeline its owner shared: read by anyone signed in, from any scope.
        pda = PipelineDataAccess(access_token=token).use_sources(
            [{"pipeline_id": pipeline_id, "home_scope": {"public": True}}]
        )
        try:
            found = pda.get_definition(pipeline_id)
        finally:
            pda.close()
        if found is None:
            raise MCPToolError(
                "NOT_FOUND", f"pipeline {pipeline_id} is not shared (public); share it first with pipeline_set_shared"
            )
        return {"public": True}
    if (
        not isinstance(home_scope, dict)
        or len(home_scope) != 1
        or next(iter(home_scope)) not in PIPELINE_HOME_SCOPE_KEYS
    ):
        raise MCPToolError(
            "INVALID_SCHEMA",
            f"home_scope must be exactly one of {list(PIPELINE_HOME_SCOPE_KEYS)} with an integer id",
        )
    key, value = next(iter(home_scope.items()))
    if isinstance(value, bool) or not isinstance(value, int):
        raise MCPToolError("INVALID_SCHEMA", f"home_scope.{key} must be an integer")
    pda = PipelineDataAccess(access_token=token, **{key: value}).use_sources(
        [{"pipeline_id": pipeline_id, "home_scope": {key: value}}]
    )
    try:
        found = pda.get_definition(pipeline_id)
    except Exception as exc:  # noqa: BLE001 -- surfaced as a sentence, not a traceback
        found, detail = None, f" ({exc})"
    else:
        detail = ""
    finally:
        pda.close()
    if found is None:
        raise MCPToolError("NOT_FOUND", f"pipeline {pipeline_id} cannot be read in {key}={value}{detail}")
    return {key: value}


def _pipeline_lives_in_program(token: str, pipeline_id: int, program_id: int) -> bool:
    """Whether ``pipeline_id`` is a PROGRAM-owned record of ``program_id``.

    Record reads are an exact scope match, so an opportunity-owned pipeline (the
    usual source of a program workflow) is not found here and keeps its old
    behaviour; any failure reads as "no" for the same reason.
    """
    from connect_labs.workflow.data_access import PipelineDataAccess

    pda = PipelineDataAccess(access_token=token, program_id=program_id)
    try:
        return pda.get_definition(pipeline_id) is not None
    except Exception:  # noqa: BLE001 -- an unreadable record simply is not program-owned here
        return False
    finally:
        pda.close()


def _is_semantic_workflow(data: dict) -> bool:
    """Whether a workflow's template computes semantic indicators (declares a registry)."""
    from connect_labs.workflow.templates import get_template

    template = get_template(((data or {}).get("config") or {}).get("templateType") or "")
    return bool(template and template.get("semantic_registry"))


def _validate_registry_source(value, wda, *, opportunity_id=None, program_id=None) -> None:
    """Validate a registry binding, and prove the registry is actually readable.

    This is the binding that makes indicators editable without a deploy — the whole
    point of registries-as-records. Until now nothing could WRITE it: `registry_source`
    was read from the definition, and `seed_semantic_registry` told a human to go bind
    it by hand. A capability you cannot reach from the API is one that does not exist
    for an agent, which is how the KMC dashboard sat on the on-disk registry for weeks
    after the record support shipped.

    Binding a registry that cannot be read would take the dashboard down at the next
    load with a raw resolver error, and the person who bound it is not the person who
    sees that. So the id is resolved HERE, on the write path, exactly as the registry
    write path validates documents.
    """
    if not isinstance(value, dict):
        raise MCPToolError(
            "INVALID_SCHEMA",
            'registry_source must be a dict: {} for the built-in, {"name": "kmc"} for a '
            'named on-disk registry, or {"registry_id": <int>} for a live record -- optionally with '
            "the scope the record lives in (organization_id, program_id or opportunity_id)",
        )
    from connect_labs.workflow.data_access import REGISTRY_HOME_SCOPE_KEYS

    unknown = set(value) - {"name", "registry_id", "public", *REGISTRY_HOME_SCOPE_KEYS}
    if unknown:
        raise MCPToolError("INVALID_SCHEMA", f"Unknown registry_source keys: {sorted(unknown)}")
    if "name" in value and "registry_id" in value:
        raise MCPToolError("INVALID_SCHEMA", "registry_source takes name OR registry_id, not both")
    if "name" in value and not isinstance(value["name"], str):
        raise MCPToolError("INVALID_SCHEMA", "registry_source.name must be a string")
    if "public" in value:
        # A SHARED record, read by anyone signed in: it names no scope of its own.
        if value["public"] is not True:
            raise MCPToolError("INVALID_SCHEMA", "registry_source.public, when given, must be true")
        if "registry_id" not in value or any(value.get(k) is not None for k in REGISTRY_HOME_SCOPE_KEYS):
            raise MCPToolError(
                "INVALID_SCHEMA", "registry_source.public goes with a registry_id and no home scope key"
            )
    home = {k: value[k] for k in REGISTRY_HOME_SCOPE_KEYS if value.get(k) is not None}
    if home and "registry_id" not in value:
        raise MCPToolError("INVALID_SCHEMA", f"registry_source scope keys {sorted(home)} only apply to a registry_id")
    if len(home) > 1:
        raise MCPToolError(
            "INVALID_SCHEMA", f"registry_source names one home scope for its record, not several: {sorted(home)}"
        )
    for k, v in home.items():
        if isinstance(v, bool) or not isinstance(v, int):
            raise MCPToolError("INVALID_SCHEMA", f"registry_source.{k} must be an integer")
    if "registry_id" in value:
        try:
            registry_id = int(value["registry_id"])
        except (TypeError, ValueError):
            raise MCPToolError("INVALID_SCHEMA", "registry_source.registry_id must be an integer") from None
        from connect_labs.semantic.runtime import SemanticRuntimeError, resolve_registry
        from connect_labs.workflow.data_access import SemanticRegistryDataAccess

        # SCOPED the same way the workflow read was. A registry record is owned by an
        # opportunity/program, so an unscoped accessor cannot see one that exists —
        # which reads back as "no semantic registry with id N" and is indistinguishable
        # from a genuinely bad id. Measured: registry 5500 resolved fine through the
        # semantic endpoint (which passes opportunity_id) while this refused it.
        access = SemanticRegistryDataAccess(
            access_token=getattr(wda, "access_token", None),
            opportunity_id=opportunity_id,
            program_id=program_id,
        )
        from connect_labs.labs.integrations.connect.api_client import LabsAPIError

        # Resolved exactly as the workflow will resolve it at load -- in the record's
        # HOME scope when one is named -- so a binding that validates here cannot fail
        # there for a scoping reason.
        if value.get("public") is True:
            home = {"public": True}
        where = (
            " as a shared (public) record"
            if value.get("public") is True
            else (f" in {next(iter(home))}={next(iter(home.values()))}" if home else " in this workflow's scope")
        )
        try:
            resolve_registry({"registry_id": registry_id, **home}, access)
        except SemanticRuntimeError as exc:
            raise MCPToolError("INVALID_SCHEMA", f"registry_id {registry_id} is not usable: {exc}") from exc
        except LabsAPIError as exc:
            raise MCPToolError(
                "INVALID_SCHEMA",
                f"registry_id {registry_id} cannot be read{where}. Reads are an exact scope match, so a "
                "registry owned by an organization must be bound with that organization_id. "
                f"Upstream said: {exc}",
            ) from exc
        finally:
            access.close()


def _resolved_program_opportunities(source: dict, token: str, user) -> list[int]:
    from connect_labs.workflow.program_opportunities import program_opportunity_ids

    data = fetch_user_organization_data(token, owner=getattr(user, "username", None))
    return program_opportunity_ids(data, source["program_id"], source.get("exclude_opportunity_ids"))


def _validate_opportunity_source(value, token: str, user) -> None:
    """A well-formed source naming a program with opportunities the caller can see.

    A typo'd program id would otherwise leave the workflow silently on its stored list."""
    if value is None:
        return
    from connect_labs.workflow.program_opportunities import source_problem

    problem = source_problem(value)
    if problem:
        raise MCPToolError("INVALID_SCHEMA", problem)
    if not _resolved_program_opportunities(value, token, user):
        raise MCPToolError(
            "PERMISSION_DENIED",
            f"You can see no opportunities under program {value['program_id']} (after exclusions).",
        )


def _validate_snapshot_inputs(value) -> None:
    """Validate an instance snapshot manifest. Raises MCPToolError on junk —
    a typo'd manifest would otherwise silently change what completed runs
    capture forever."""
    if not isinstance(value, dict):
        raise MCPToolError("INVALID_SCHEMA", "snapshot_inputs must be a dict (or null to revert to the template)")
    # A manifest that names a BUILDER is that builder's spec, so its own keys are
    # allowed too. Without this the write path refused every spec key and a computed
    # snapshot could only be configured by editing the template -- i.e. by a deploy,
    # which is the cost the builder exists to remove. Same shape as `registry_source`
    # being readable but unwritable: a capability an agent cannot reach does not
    # exist for an agent.
    allowed = set(_SNAPSHOT_INPUTS_ALLOWED_KEYS)
    builder = value.get("builder")
    if builder is not None:
        from connect_labs.workflow.snapshot_builders import BUILDER_SPEC_KEYS, BUILDERS

        if builder not in BUILDERS:
            raise MCPToolError(
                "INVALID_SCHEMA",
                f"snapshot_inputs.builder is {builder!r}, which is not a registered builder. "
                f"Known: {sorted(BUILDERS)}",
            )
        allowed |= {"builder"} | set(BUILDER_SPEC_KEYS.get(builder, ()))

    unknown = set(value) - allowed
    if unknown:
        raise MCPToolError(
            "INVALID_SCHEMA",
            f"Unknown snapshot_inputs keys: {sorted(unknown)}. Allowed: {sorted(allowed)}",
        )
    pipelines = value.get("pipelines")
    if pipelines is not None and not (isinstance(pipelines, list) and all(isinstance(p, str) for p in pipelines)):
        raise MCPToolError("INVALID_SCHEMA", "snapshot_inputs.pipelines must be a list of alias strings (or null)")
    if "workers" in value and not isinstance(value["workers"], bool):
        raise MCPToolError("INVALID_SCHEMA", "snapshot_inputs.workers must be a bool")
    state_keys = value.get("state_keys")
    if state_keys is not None and not (isinstance(state_keys, list) and all(isinstance(k, str) for k in state_keys)):
        raise MCPToolError("INVALID_SCHEMA", "snapshot_inputs.state_keys must be a list of strings (or null)")
    if value.get("outcome_months") is not None:
        from connect_labs.semantic.snapshot import outcome_months_spec

        try:
            outcome_months_spec(value)
        except ValueError as exc:
            raise MCPToolError("INVALID_SCHEMA", f"snapshot_inputs.{exc}") from exc
    if value.get("visit_locations") is not None:
        from connect_labs.semantic.visit_locations import problems

        found = problems(value["visit_locations"])
        alias = value["visit_locations"].get("pipeline") if not found else None
        if alias and pipelines is not None and alias not in pipelines:
            found = [f"visit_locations.pipeline: {alias!r} is not in snapshot_inputs.pipelines, so it has no rows"]
        if found:
            raise MCPToolError("INVALID_SCHEMA", "snapshot_inputs." + "; ".join(found))


@register(
    name="workflow_update_definition",
    description=(
        "Update fields on a workflow definition. Accepts a patch dict. "
        "Allowed keys: name, description, statuses, config, snapshot_inputs, registry_source, "
        "render_source, supply_sources, and for pages (workflow/page_mode.py) kind ('page' or null), page "
        "({slug}), workflow_sources ([{alias, workflow, read: latest_run|saved_runs|summary, <owner scope>}]) "
        "and config_reads ([settings namespaces]) -- each replaced wholesale, null removes. "
        "`opportunity_source: {program_id: <int>, exclude_opportunity_ids?: [<int>]}` makes a multi-opp "
        "workflow read EVERY opportunity of that program the viewer can access, resolved on each load, so "
        "opportunities added to the program later appear with no edit (null goes back to the stored "
        "opportunity_ids). "
        "FASTER: to change a report that several workflows show without a deploy, make them "
        "follow a template workflow (workflow_template_create + workflow_follow_template) and edit/publish that. "
        "`render_source: {template: <this workflow's template key>}` makes the "
        "workflow FOLLOW the deployed template -- a deploy updates it, nothing to sync, and "
        "edits to its stored render are refused; null forks it back onto a stored copy "
        "(seeded with the template's current code, so the page does not change). "
        "`statuses` replaces wholesale; `config` shallow-merges (a `config.actions` list -- the "
        "workflow's own actions, e.g. {key, type: 'start_ocs_outreach', label, defaults} -- is "
        "checked against the known action types and refused if invalid); "
        "`snapshot_inputs` (the instance-owned completion-snapshot manifest: "
        "{pipelines: [aliases]|null, workers: bool, state_keys: [keys]|null}) "
        "replaces wholesale, or pass null to revert the workflow to "
        "template-registry resolution. It may instead name a framework snapshot "
        "BUILDER ({builder: 'semantic_snapshot', ...spec}), in which case that "
        "builder owns the payload and its own spec keys are accepted here — which "
        "is how a COMPUTED snapshot is reconfigured without a deploy. Unknown keys "
        "rejected with INVALID_SCHEMA. Uses expected_version for optimistic "
        "concurrency."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "workflow_id": {"type": "integer"},
            "opportunity_id": {
                "type": "integer",
                "description": "Scope by owning opportunity. Provide this OR program_id.",
            },
            "program_id": {
                "type": "integer",
                "description": "Scope by owning program (program-owned workflow). Provide this OR opportunity_id.",
            },
            "patch": {"type": "object"},
            "expected_version": {"type": "integer"},
        },
        "required": ["workflow_id", "patch", "expected_version"],
        "additionalProperties": False,
    },
    is_write=True,
)
def workflow_update_definition(
    user,
    workflow_id: int,
    patch: dict,
    expected_version: int,
    opportunity_id: int = None,
    program_id: int = None,
):
    if (opportunity_id is None) == (program_id is None):
        raise MCPToolError("INVALID_SCHEMA", "Provide exactly one of opportunity_id / program_id.")
    unknown_keys = set(patch) - _DEFINITION_PATCH_ALLOWED
    if unknown_keys:
        raise MCPToolError(
            "INVALID_SCHEMA",
            f"Unknown patch keys: {sorted(unknown_keys)}. " f"Allowed: {sorted(_DEFINITION_PATCH_ALLOWED)}",
        )
    if isinstance(patch.get("page"), dict) and "slug" in patch["page"]:
        # `/labs/p/<scope>/<key>/pages/` is the list of a scope's pages (workflow/page_manager.py).
        from connect_labs.workflow.page_manager import slug_problem

        problem = slug_problem(patch["page"]["slug"])
        if problem:
            raise MCPToolError("INVALID_SCHEMA", f"page.slug: {problem}")
    if isinstance(patch.get("config"), dict) and "actions" in patch["config"]:
        # The workflow's own actions (workflow/actions.py). A page skips an action it
        # cannot run, so a bad declaration would otherwise surface only as a button
        # that never appears. `config` shallow-merges, so this list is the saved one.
        from connect_labs.workflow.actions import declaration_problems

        problems = declaration_problems(patch["config"]["actions"])
        if problems:
            raise MCPToolError("INVALID_SCHEMA", "; ".join(problems))

    if "supply_sources" in patch:
        from connect_labs.workflow.supply_sources import declaration_problems as supply_problems

        problems = supply_problems(patch["supply_sources"])
        if problems:
            raise MCPToolError("INVALID_SCHEMA", "; ".join(problems))

    token = require_connect_token(user)
    if "opportunity_source" in patch:
        _validate_opportunity_source(patch["opportunity_source"], token, user)
    wda = WorkflowDataAccess(access_token=token, opportunity_id=opportunity_id, program_id=program_id)
    try:
        current = wda.get_definition(workflow_id)
        if current is None:
            raise MCPToolError("NOT_FOUND", f"No workflow with id {workflow_id}")
        current_version = current.data.get("version", 1)
        if current_version != expected_version:
            raise MCPToolError(
                "VERSION_CONFLICT",
                f"workflow definition is at version {current_version}, not {expected_version}. "
                "Call workflow_get to re-read and retry.",
                details={"server_version": current_version, "expected": expected_version},
            )

        # Build the updated payload. Keep existing data, then apply patch per rules.
        # Real update_definition(definition_id, data) takes only id + full data dict.
        new_data = dict(current.data)  # shallow copy
        if "name" in patch:
            new_data["name"] = patch["name"]
        if "description" in patch:
            new_data["description"] = patch["description"]
        if "statuses" in patch:
            new_data["statuses"] = patch["statuses"]  # replace wholesale
        if "supply_sources" in patch:
            new_data["supply_sources"] = patch["supply_sources"]  # replace wholesale
        if "opportunity_source" in patch:
            if patch["opportunity_source"] is None:
                new_data.pop("opportunity_source", None)
            else:
                new_data["opportunity_source"] = patch["opportunity_source"]
                # Stored too, as the list a reader falls back on when the viewer's
                # tree cannot be had.
                new_data["opportunity_ids"] = _resolved_program_opportunities(patch["opportunity_source"], token, user)
        for key in ("kind", "page", "workflow_sources", "config_reads"):
            if key in patch:
                if patch[key] is None:
                    new_data.pop(key, None)
                else:
                    new_data[key] = patch[key]  # replace wholesale
        if "registry_source" in patch:
            # A workflow built on a semantic template stays on a live record. Unbinding
            # it (null, {}) or binding the on-disk copy ({"name": ...}) would freeze its
            # indicators until the next deploy while every edit to its record went
            # nowhere -- the state template creation now refuses to produce.
            rs = patch["registry_source"]
            if _is_semantic_workflow(new_data) and not (isinstance(rs, dict) and rs.get("registry_id") is not None):
                raise MCPToolError(
                    "INVALID_SCHEMA",
                    "this workflow computes semantic indicators and must stay bound to a registry record "
                    "({registry_id: <int>}); unbinding it or naming the on-disk copy would stop indicator "
                    "edits reaching it.",
                )
            # For any other workflow, null reverts to the built-in on-disk registry,
            # the same escape hatch snapshot_inputs has.
            if rs is None:
                new_data.pop("registry_source", None)
            else:
                _validate_registry_source(
                    patch["registry_source"], wda, opportunity_id=opportunity_id, program_id=program_id
                )
                new_data["registry_source"] = patch["registry_source"]
        if "config" in patch:
            merged_config = dict(new_data.get("config", {}))
            merged_config.update(patch["config"])
            new_data["config"] = merged_config
        if "snapshot_inputs" in patch:
            # Instance-owned completion contract: replaces wholesale; null
            # removes it (reverting the workflow to template-registry
            # resolution at completion time).
            if patch["snapshot_inputs"] is None:
                new_data.pop("snapshot_inputs", None)
            else:
                _validate_snapshot_inputs(patch["snapshot_inputs"])
                new_data["snapshot_inputs"] = patch["snapshot_inputs"]
        new_data["version"] = expected_version + 1

        fork_from = None
        if "render_source" in patch:
            from connect_labs.workflow.render_source import followed_template, validate_render_source

            try:
                chosen = validate_render_source(patch["render_source"], current)
            except ValueError as exc:
                raise MCPToolError("INVALID_SCHEMA", str(exc)) from exc
            if chosen is None:
                # Forking: the stored copy becomes the render, so seed it with what the
                # page shows NOW -- the template's code -- or it would jump to whatever
                # stale copy was saved before the workflow started following. A
                # template-workflow follower forks through workflow_follow_template.
                from connect_labs.workflow.render_source import followed_template_workflow

                if followed_template_workflow(current) is not None:
                    raise MCPToolError(
                        "INVALID_SCHEMA",
                        "this workflow follows a template workflow; unfollow it with workflow_follow_template "
                        "(follow=false), which forks the published render into a stored copy",
                    )
                fork_from = followed_template(current)
                new_data.pop("render_source", None)
            else:
                new_data["render_source"] = chosen

        updated = wda.update_definition(
            definition_id=workflow_id,
            data=new_data,
        )
        if fork_from:
            from connect_labs.workflow.templates import get_template

            stored = wda.get_render_code(workflow_id)
            wda.save_render_code(
                definition_id=workflow_id,
                component_code=get_template(fork_from)["render_code"],
                version=(stored.version if stored else 0) + 1,
            )
        new_version = updated.data.get("version", expected_version + 1)
        return {
            "workflow_id": workflow_id,
            "new_version": new_version,
            "_version_before": expected_version,
            "_version_after": new_version,
        }
    finally:
        if hasattr(wda, "close"):
            wda.close()


@register(
    name="workflow_add_pipeline_source",
    description=(
        "Add (or re-point / update) a pipeline data source on a workflow definition. "
        "Stores {pipeline_id, alias[, load]}; if the alias already exists it is "
        "re-pointed to the given pipeline_id. The alias is the key the render "
        "code reads as view.pipelines[alias].rows. Set load='on_demand' for a "
        "pipeline too large to ship to the browser: the run page then does NOT "
        "stream its rows on load (pipelines[alias] = {rows: [], metadata: "
        "{on_demand: true}}), and render code fetches filtered, paged rows with "
        "actions.queryPipelineRows(alias, {filters, search, order_by, limit, offset}) "
        "-> {rows, total}, answered in SQL from the pipeline's cache. load='eager' "
        "(the default) streams it as before; omitting load on an existing alias "
        "keeps its current setting. Mirrors the web add-pipeline-source endpoint "
        "(no version check needed — the source list is keyed by alias). With "
        "program_id and no home_scope, a pipeline owned by that program (e.g. a "
        "program-scoped Google Drive pipeline from pipeline_create(program_id=...)) "
        "gets home_scope {program_id} automatically. Returns "
        "the full updated pipeline_sources."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "workflow_id": {"type": "integer"},
            "opportunity_id": {
                "type": "integer",
                "description": "Scope by owning opportunity. Provide this OR program_id.",
            },
            "program_id": {
                "type": "integer",
                "description": "Scope by owning program (program-owned workflow). Provide this OR opportunity_id.",
            },
            "pipeline_id": {"type": "integer"},
            "alias": {"type": "string"},
            "home_scope": {
                "type": "object",
                "description": (
                    "Where the pipeline record LIVES, when that is not this workflow's scope: exactly "
                    "one of {opportunity_id}, {program_id}, {organization_id} -- or {public: true} for a "
                    "pipeline its owner shared, readable by any viewer. Lets a workflow reference "
                    "a pipeline owned elsewhere -- e.g. a synthetic report on the real report's pipeline -- "
                    "instead of a copy, so a fix to the pipeline reaches both. The pipeline is proven "
                    "readable there before the source is saved."
                ),
            },
            "load": {
                "type": "string",
                "enum": ["eager", "on_demand"],
                "description": (
                    "How the run page loads this source. 'eager' (default): its rows are "
                    "streamed on page load into pipelines[alias].rows. 'on_demand': nothing "
                    "is streamed; render code queries it server-side with "
                    "actions.queryPipelineRows(alias, {filters, search, order_by, limit, offset}). "
                    "Omit to keep an existing alias's setting."
                ),
            },
        },
        "required": ["workflow_id", "pipeline_id", "alias"],
        "additionalProperties": False,
    },
    is_write=True,
)
def workflow_add_pipeline_source(
    user,
    workflow_id: int,
    pipeline_id: int,
    alias: str,
    opportunity_id: int = None,
    program_id: int = None,
    home_scope: dict = None,
    load: str = None,
):
    if not alias:
        raise MCPToolError("INVALID_SCHEMA", "alias is required and must be non-empty")
    if (opportunity_id is None) == (program_id is None):
        raise MCPToolError("INVALID_SCHEMA", "Provide exactly one of opportunity_id / program_id.")
    if load is not None and load not in ("eager", "on_demand"):
        raise MCPToolError("INVALID_SCHEMA", "load must be 'eager' or 'on_demand'")

    token = require_connect_token(user)
    if home_scope is not None:
        home_scope = _validate_pipeline_home_scope(home_scope, token, int(pipeline_id))
    elif program_id is not None and _pipeline_lives_in_program(token, int(pipeline_id), int(program_id)):
        # A program-owned pipeline (e.g. a program-scoped Drive source) under a program
        # workflow: name its home, so it is read in the program scope even when the
        # workflow also spans opportunities (whose scope the run page reads records in).
        home_scope = {"program_id": int(program_id)}
    wda = WorkflowDataAccess(access_token=token, opportunity_id=opportunity_id, program_id=program_id)
    try:
        updated = wda.add_pipeline_source(workflow_id, int(pipeline_id), alias, home_scope=home_scope, load=load)
        if updated is None:
            raise MCPToolError("NOT_FOUND", f"No workflow with id {workflow_id}")
        return {
            "workflow_id": workflow_id,
            "alias": alias,
            "pipeline_id": pipeline_id,
            "pipeline_sources": updated.pipeline_sources,
        }
    finally:
        if hasattr(wda, "close"):
            wda.close()


@register(
    name="workflow_remove_pipeline_source",
    description=(
        "Remove a pipeline data source from a workflow definition by alias. "
        "The pipeline itself is untouched -- only this workflow's reference "
        "to it is dropped, so other workflows sharing the same pipeline are "
        "unaffected. Mirrors the web pipeline-sources/remove endpoint. "
        "Removing an alias that isn't attached is a no-op (returns the "
        "unchanged pipeline_sources). Returns the full updated pipeline_sources."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "workflow_id": {"type": "integer"},
            "opportunity_id": {
                "type": "integer",
                "description": "Scope by owning opportunity. Provide this OR program_id.",
            },
            "program_id": {
                "type": "integer",
                "description": "Scope by owning program (program-owned workflow). Provide this OR opportunity_id.",
            },
            "alias": {"type": "string"},
        },
        "required": ["workflow_id", "alias"],
        "additionalProperties": False,
    },
    is_write=True,
)
def workflow_remove_pipeline_source(
    user, workflow_id: int, alias: str, opportunity_id: int = None, program_id: int = None
):
    if not alias:
        raise MCPToolError("INVALID_SCHEMA", "alias is required and must be non-empty")
    if (opportunity_id is None) == (program_id is None):
        raise MCPToolError("INVALID_SCHEMA", "Provide exactly one of opportunity_id / program_id.")

    token = require_connect_token(user)
    wda = WorkflowDataAccess(access_token=token, opportunity_id=opportunity_id, program_id=program_id)
    try:
        updated = wda.remove_pipeline_source(workflow_id, alias)
        if updated is None:
            raise MCPToolError("NOT_FOUND", f"No workflow with id {workflow_id}")
        return {
            "workflow_id": workflow_id,
            "alias": alias,
            "pipeline_sources": updated.pipeline_sources,
        }
    finally:
        if hasattr(wda, "close"):
            wda.close()


@register(
    name="workflow_update_opportunity_ids",
    description=(
        "Replace the opportunity_ids list on a multi-opportunity workflow "
        "definition. Every id must be an opportunity the caller has access "
        "to (validated against /export/opp_org_program_list/). Pass an empty "
        "list to revert the workflow to single-opportunity behaviour. Uses "
        "expected_version for optimistic concurrency; other definition data "
        "(name, statuses, config, etc.) is preserved. This is the only way to "
        "set opportunity_ids via the MCP — workflow_update_definition does "
        "not accept it."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "workflow_id": {"type": "integer"},
            "opportunity_id": {
                "type": "integer",
                "description": (
                    "The owning opportunity (scoping the Labs record), not one "
                    "of the opportunity_ids being set. Usually the primary opp "
                    "the workflow was created under. Provide this OR program_id."
                ),
            },
            "program_id": {
                "type": "integer",
                "description": "Scope by owning program (program-owned workflow). Provide this OR opportunity_id.",
            },
            "opportunity_ids": {
                "type": "array",
                "items": {"type": "integer"},
            },
            "expected_version": {"type": "integer"},
        },
        "required": [
            "workflow_id",
            "opportunity_ids",
            "expected_version",
        ],
        "additionalProperties": False,
    },
    is_write=True,
)
def workflow_update_opportunity_ids(
    user,
    workflow_id: int,
    opportunity_ids: list[int],
    expected_version: int,
    opportunity_id: int = None,
    program_id: int = None,
):
    if (opportunity_id is None) == (program_id is None):
        raise MCPToolError("INVALID_SCHEMA", "Provide exactly one of opportunity_id / program_id.")

    # De-dupe while preserving order; reject non-int entries early.
    seen: set[int] = set()
    cleaned: list[int] = []
    for oid in opportunity_ids:
        if not isinstance(oid, int) or isinstance(oid, bool):
            raise MCPToolError(
                "INVALID_SCHEMA",
                f"opportunity_ids must be a list of ints. Got {oid!r}.",
            )
        if oid not in seen:
            seen.add(oid)
            cleaned.append(oid)

    token = require_connect_token(user)

    if cleaned:
        # Validate every id is something the caller can actually access. Mirrors
        # the check Labs does at workflow/views.py so we don't persist ids the
        # user couldn't otherwise set via the UI.
        user_opp_ids = _collect_user_opportunity_ids(token, user) | _collect_labs_only_opp_ids(user)
        if not user_opp_ids:
            raise MCPToolError(
                "UPSTREAM_ERROR",
                "Could not fetch caller's opportunities from production Connect to validate opportunity_ids.",
            )
        invalid = [oid for oid in cleaned if oid not in user_opp_ids]
        if invalid:
            raise MCPToolError(
                "PERMISSION_DENIED",
                f"Caller has no access to opportunity_ids {sorted(invalid)}.",
                details={"invalid_opportunity_ids": sorted(invalid)},
            )

    wda = WorkflowDataAccess(access_token=token, opportunity_id=opportunity_id, program_id=program_id)
    try:
        current = wda.get_definition(workflow_id)
        if current is None:
            raise MCPToolError("NOT_FOUND", f"No workflow with id {workflow_id}")

        current_version = current.data.get("version", 1)
        if current_version != expected_version:
            raise MCPToolError(
                "VERSION_CONFLICT",
                f"workflow definition is at version {current_version}, not {expected_version}. "
                "Call workflow_get to re-read and retry.",
                details={"server_version": current_version, "expected": expected_version},
            )
        if current.data.get("opportunity_source"):
            # The list is resolved from the program on every read; a written one
            # would be replaced at the next load without a word.
            raise MCPToolError(
                "INVALID_SCHEMA",
                "this workflow reads its program's opportunities (opportunity_source); narrow it with "
                "opportunity_source.exclude_opportunity_ids, or set opportunity_source to null first "
                "(workflow_update_definition).",
            )

        # Build the updated payload. update_opportunity_ids() preserves other
        # data but doesn't bump version — do that ourselves so the concurrency
        # check on the next write is consistent with workflow_update_definition.
        new_data = {**current.data, "opportunity_ids": list(cleaned)}
        new_data["version"] = expected_version + 1

        updated = wda.update_definition(definition_id=workflow_id, data=new_data)
        new_version = updated.data.get("version", expected_version + 1)
        return {
            "workflow_id": workflow_id,
            "opportunity_ids": list(cleaned),
            "new_version": new_version,
            "_version_before": expected_version,
            "_version_after": new_version,
        }
    finally:
        if hasattr(wda, "close"):
            wda.close()


def _refuse_if_render_follows(wda, workflow_id: int) -> None:
    """A workflow that follows its template renders the template; an edit to its stored
    copy would be accepted and never shown, so it is refused with the way out."""
    from connect_labs.workflow.render_source import RenderFollowsTemplate, refuse_edit_if_following

    try:
        refuse_edit_if_following(wda.get_definition(workflow_id))
    except RenderFollowsTemplate as exc:
        details = {"follows_template": exc.template_key}
        if getattr(exc, "template_workflow_id", None) is not None:
            details = {"follows_template_workflow": exc.template_workflow_id}
        raise MCPToolError("CONFLICT", str(exc), details=details) from exc


def _binding_or_none(definition):
    """The registry binding for a semantic workflow; None for one with no indicators."""
    from connect_labs.semantic.workflow_binding import registry_binding

    return registry_binding(definition) if getattr(definition, "registry_source", None) else None


@register(
    name="workflow_create_from_template",
    description=(
        "Create a new workflow from a built-in Python seed template. To create a TEMPLATE WORKFLOW from a code "
        "template instead -- render/config/snapshot spec as data that followers pick up with no deploy -- use "
        "workflow_template_create. A page of YOUR OWN (no organisation, programme or opportunity; shared with the "
        "people and scopes you choose) is personal_page_create, not page_blank here. "
        "template_key is one of the registered templates in "
        "connect_labs/workflow/templates/*.py (e.g. 'performance_review'); "
        "call list_templates to enumerate. Returns the new workflow_id. "
        "If the template declares a pipeline_schema (or pipeline_schemas), "
        "the pipeline(s) are created and linked automatically. For multi-opp "
        "templates, pass opportunity_ids to attach multiple opportunities in "
        "one call — each must be accessible to the caller. "
        "Record ownership: pass exactly one of opportunity_id (per-opp workflow) "
        "or program_id (program-owned workflow — a program's Creator/Report, "
        "owned by the program with no owning opportunity). opportunity_ids is "
        "orthogonal — it is the list of opportunities the workflow spans, stored "
        "as data regardless of who owns the record.\n\n"
        "INDICATORS. A template that computes semantic indicators (e.g. "
        "kmc_programme_metrics) is ALWAYS created bound to a live registry record, so "
        "an indicator edit reaches it without a deploy. Pass registry_source="
        "{registry_id: N} (plus the record's home scope -- organization_id, program_id "
        "or opportunity_id -- if it lives elsewhere) to share an existing record, e.g. "
        "the one your other reports use. Omit it and a new record is seeded from the "
        "template's on-disk registry in this workflow's scope. The response's "
        "`registry` says which."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "template_key": {"type": "string"},
            "registry_source": {
                "type": "object",
                "description": (
                    "Semantic templates only: the registry record to bind, {registry_id: N} with an "
                    "optional home scope key. Omit to seed a new record from the template's on-disk "
                    "registry. Never binds the on-disk copy itself."
                ),
            },
            "opportunity_id": {
                "type": "integer",
                "description": (
                    "The primary/owning opportunity for the new workflow record. "
                    "Provide this OR program_id, not both."
                ),
            },
            "program_id": {
                "type": "integer",
                "description": (
                    "Own the new workflow at the program level (no owning opportunity). "
                    "Provide this OR opportunity_id, not both."
                ),
            },
            "organization_id": {
                "type": "integer",
                "description": (
                    "Pages only (a template whose kind is 'page', e.g. page_blank): own the page at an "
                    "organisation's level, by its Connect organisation id. A labs-only organisation has "
                    "no id to own records with -- give its page to one of its programmes instead."
                ),
            },
            "name": {
                "type": "string",
                "description": "Optional override for the workflow name.",
            },
            "opportunity_ids": {
                "type": "array",
                "items": {"type": "integer"},
                "description": (
                    "Optional list of opportunities the workflow should merge data from "
                    "(multi-opp templates only). Each id is validated against the caller's "
                    "access; single-opp templates silently ignore this."
                ),
            },
            "pipelines_from": {
                "type": "object",
                "description": (
                    "Optional. REFERENCE another workflow's pipeline records instead of creating the "
                    "template's own: {workflow_id: N, opportunity_id | program_id: <its scope>}. Each "
                    "source keeps (or gains) a home_scope so it is read where it lives -- one cache, "
                    "no copies to drift. The pipelines' aliases must be the ones the bound registry "
                    "names (properties.pipelines). Companions share the same records."
                ),
            },
            "config": {
                "type": "object",
                "description": (
                    "Optional config keys stamped on the new definition at create time, e.g. "
                    "{source_workflow_id: N} so an opportunity report names the programme report it "
                    "receives hand-downs from."
                ),
            },
        },
        "required": ["template_key"],
        "additionalProperties": False,
    },
    is_write=True,
)
def workflow_create_from_template(
    user,
    template_key: str,
    opportunity_id: int = None,
    program_id: int = None,
    name: str = None,
    opportunity_ids: list[int] = None,
    registry_source: dict = None,
    pipelines_from: dict = None,
    config: dict = None,
    organization_id: int = None,
):
    # Record ownership is exactly one of opportunity / program -- or, for a page, organisation.
    if organization_id is not None:
        from connect_labs.workflow.templates import get_template

        if opportunity_id is not None or program_id is not None:
            raise MCPToolError(
                "INVALID_SCHEMA", "organization_id owns the page alone: drop opportunity_id / program_id."
            )
        if (get_template(template_key) or {}).get("kind") != "page":
            raise MCPToolError(
                "INVALID_SCHEMA", "only a page (e.g. template_key 'page_blank') can be owned by an organisation."
            )
    elif (opportunity_id is None) == (program_id is None):
        raise MCPToolError(
            "INVALID_SCHEMA",
            "workflow_create_from_template requires exactly one of opportunity_id / program_id.",
        )

    token = require_connect_token(user)

    # Validate opportunity_ids up-front so we don't leave a half-created workflow
    # around if the caller tries to attach an opp they can't access. Mirrors the
    # check in workflow_update_opportunity_ids for consistency.
    cleaned_opp_ids: list[int] = []
    if opportunity_ids:
        seen: set[int] = set()
        for oid in opportunity_ids:
            if not isinstance(oid, int) or isinstance(oid, bool):
                raise MCPToolError(
                    "INVALID_SCHEMA",
                    f"opportunity_ids must be a list of ints. Got {oid!r}.",
                )
            if oid not in seen:
                seen.add(oid)
                cleaned_opp_ids.append(oid)
        user_opp_ids = _collect_user_opportunity_ids(token, user) | _collect_labs_only_opp_ids(user)
        if not user_opp_ids:
            raise MCPToolError(
                "UPSTREAM_ERROR",
                "Could not fetch caller's opportunities from production Connect to validate opportunity_ids.",
            )
        invalid = [oid for oid in cleaned_opp_ids if oid not in user_opp_ids]
        if invalid:
            raise MCPToolError(
                "PERMISSION_DENIED",
                f"Caller has no access to opportunity_ids {sorted(invalid)}.",
                details={"invalid_opportunity_ids": sorted(invalid)},
            )

    wda = WorkflowDataAccess(
        access_token=token,
        opportunity_id=opportunity_id,
        program_id=program_id,
        organization_id=organization_id,
    )
    try:
        if registry_source is not None:
            # Proven readable BEFORE anything is created, so a bad id cannot leave a
            # half-made workflow behind. Only a record: the on-disk copy is the static
            # state template creation no longer produces.
            if not isinstance(registry_source, dict) or registry_source.get("registry_id") is None:
                raise MCPToolError(
                    "INVALID_SCHEMA",
                    "registry_source must name a registry record: {registry_id: <int>} with an optional "
                    "home scope key. Omit it to seed a new record from the template's on-disk registry.",
                )
            _validate_registry_source(registry_source, wda, opportunity_id=opportunity_id, program_id=program_id)
        pipeline_sources_override = None
        if pipelines_from is not None:
            pipeline_sources_override = _pipelines_from(pipelines_from, token)
        if config is not None and not isinstance(config, dict):
            raise MCPToolError("INVALID_SCHEMA", "config must be an object of config keys")
        try:
            # request=None means we go through the access_token path.
            # Pipelines are created via data_access.access_token forwarding.
            definition, render_code, pipeline = _create_workflow_from_template(
                data_access=wda,
                template_key=template_key,
                request=None,
                opportunity_ids=cleaned_opp_ids or None,
                program_id=program_id,
                registry_source=registry_source,
                pipeline_sources_override=pipeline_sources_override,
                config_overrides=config or None,
            )
        except ValueError as e:
            # create_workflow_from_template raises ValueError on unknown template.
            raise MCPToolError("NOT_FOUND", str(e))

        # If an override name was passed, apply it via a second update.
        if name and name != definition.name:
            new_data = dict(definition.data)
            new_data["name"] = name
            wda.update_definition(
                definition_id=definition.id,
                data=new_data,
            )

        return {
            "workflow_id": definition.id,
            "render_code_version": render_code.version if render_code else None,
            "pipeline_id": pipeline.id if pipeline else None,
            "opportunity_ids": list(cleaned_opp_ids),
            "program_id": program_id,
            # Workflows created ALONGSIDE this one by the template's `companions`
            # declaration, keyed by the config key that links them — e.g.
            # {"flw_review": {"workflow_id": 5618, "run_id": 5620}}. Empty for
            # templates that declare none.
            "companions": companion_links(definition),
            # Which indicator definitions this workflow computes from -- a record for
            # every semantic template, stated so nobody has to go and look.
            "registry": _binding_or_none(definition),
            "_version_before": None,
            "_version_after": 1,
        }
    finally:
        if hasattr(wda, "close"):
            wda.close()


@register(
    name="workflow_create",
    description=(
        "Create a workflow from scratch — no template, no source workflow. "
        "Only opportunity_id and name are required; everything else falls back "
        "to the same defaults a blank workflow gets (statuses → pending/reviewed, "
        "config → {showSummaryCards, showFilters}, pipeline_sources → [], "
        "opportunity_ids → []). Optionally author the whole thing in one call by "
        "passing statuses / config / pipeline_sources / opportunity_ids / "
        "render_code. If render_code is supplied it is validated (non-empty, "
        "≤ 512 KB) and saved at version 1; otherwise the workflow starts with no "
        "render and you fill it later via workflow_update_render_code. The result "
        "is editable via the existing workflow_update_definition / "
        "workflow_update_render_code tools. Before authoring render_code, fetch "
        "workflow_authoring_guide for the current best practices. Returns "
        "{workflow_id, render_code_version}. Pass program_id instead of opportunity_id "
        "for a PROGRAM-owned workflow (no owning opportunity) -- e.g. a dashboard over "
        "program-scoped Google Drive pipelines, which are read once for the program and "
        "need no opportunity_ids at all."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "opportunity_id": {
                "type": "integer",
                "description": (
                    "The primary/owning opportunity for the new workflow record. Provide this OR program_id."
                ),
            },
            "program_id": {
                "type": "integer",
                "description": (
                    "Own the new workflow at the program level (no owning opportunity). Provide this "
                    "OR opportunity_id."
                ),
            },
            "name": {"type": "string"},
            "description": {"type": "string"},
            "statuses": {
                "type": "array",
                "items": {"type": "object"},
                "description": "Optional status list. Omit to get the pending/reviewed default.",
            },
            "config": {
                "type": "object",
                "description": "Optional config dict. Omit to get {showSummaryCards, showFilters} default.",
            },
            "pipeline_sources": {
                "type": "array",
                "items": {"type": "object"},
                "description": "Optional list of {pipeline_id, alias} sources. Defaults to [].",
            },
            "opportunity_ids": {
                "type": "array",
                "items": {"type": "integer"},
                "description": (
                    "Optional multi-opp list. Each id is validated against the caller's "
                    "access (same check as workflow_update_opportunity_ids). Defaults to []."
                ),
            },
            "render_code": {
                "type": "string",
                "description": (
                    "Optional JSX render code. Validated (non-empty, ≤ 512 KB) and saved at "
                    "version 1. Real syntax checking happens in the browser via Babel at render time."
                ),
            },
            "snapshot_inputs": {
                "type": "object",
                "description": (
                    "Optional instance-owned completion-snapshot manifest "
                    "({pipelines: [aliases]|null, workers: bool, state_keys: [keys]|null}). "
                    "Declaring it makes this workflow's runs completable (saved-runs "
                    "lifecycle) without any template. An empty dict means 'capture "
                    "everything'."
                ),
            },
        },
        "required": ["name"],
        "additionalProperties": False,
    },
    is_write=True,
)
def workflow_create(
    user,
    name: str,
    opportunity_id: int = None,
    description: str = "",
    statuses: list = None,
    config: dict = None,
    pipeline_sources: list = None,
    opportunity_ids: list = None,
    render_code: str = None,
    snapshot_inputs: dict = None,
    program_id: int = None,
):
    if (opportunity_id is None) == (program_id is None):
        raise MCPToolError("INVALID_SCHEMA", "workflow_create requires exactly one of opportunity_id / program_id.")
    token = require_connect_token(user)

    # Validate render_code up-front so we don't create a definition we can't
    # complete — mirrors the order in workflow_create_from_template (validate
    # before any write).
    if render_code is not None:
        _validate_render_code(render_code)
    if snapshot_inputs is not None:
        _validate_snapshot_inputs(snapshot_inputs)

    # Validate opportunity_ids the same way workflow_update_opportunity_ids and
    # workflow_create_from_template do: de-dupe, reject non-ints, and confirm the
    # caller has access to every id before persisting.
    cleaned_opp_ids: list[int] = []
    if opportunity_ids:
        seen: set[int] = set()
        for oid in opportunity_ids:
            if not isinstance(oid, int) or isinstance(oid, bool):
                raise MCPToolError(
                    "INVALID_SCHEMA",
                    f"opportunity_ids must be a list of ints. Got {oid!r}.",
                )
            if oid not in seen:
                seen.add(oid)
                cleaned_opp_ids.append(oid)
        user_opp_ids = _collect_user_opportunity_ids(token, user) | _collect_labs_only_opp_ids(user)
        if not user_opp_ids:
            raise MCPToolError(
                "UPSTREAM_ERROR",
                "Could not fetch caller's opportunities from production Connect to validate opportunity_ids.",
            )
        invalid = [oid for oid in cleaned_opp_ids if oid not in user_opp_ids]
        if invalid:
            raise MCPToolError(
                "PERMISSION_DENIED",
                f"Caller has no access to opportunity_ids {sorted(invalid)}.",
                details={"invalid_opportunity_ids": sorted(invalid)},
            )

    wda = WorkflowDataAccess(access_token=token, opportunity_id=opportunity_id, program_id=program_id)
    try:
        # create_definition supplies sane defaults for any kwarg we don't pass,
        # so the minimal call (name + opportunity_id) yields a valid blank
        # workflow. Only forward optional fields that were actually provided so
        # omitted ones hit those defaults rather than None.
        create_kwargs: dict = {}
        if statuses is not None:
            create_kwargs["statuses"] = statuses
        if config is not None:
            create_kwargs["config"] = config
        if pipeline_sources is not None:
            create_kwargs["pipeline_sources"] = pipeline_sources
        if cleaned_opp_ids:
            create_kwargs["opportunity_ids"] = cleaned_opp_ids
        if snapshot_inputs is not None:
            create_kwargs["snapshot_inputs"] = snapshot_inputs

        definition = wda.create_definition(
            name=name,
            description=description or "",
            **create_kwargs,
        )

        render_code_version = None
        if render_code is not None:
            saved = wda.save_render_code(
                definition_id=definition.id,
                component_code=render_code,
                version=1,
            )
            render_code_version = saved.version

        result = {
            "workflow_id": definition.id,
            "render_code_version": render_code_version,
            "opportunity_ids": list(cleaned_opp_ids),
            **({"program_id": program_id} if program_id is not None else {}),
            "_version_before": None,
            "_version_after": 1,
        }
        if render_code is not None:
            result = _attach_render_code_warning(result, render_code)
        return result
    finally:
        if hasattr(wda, "close"):
            wda.close()


_TEMPLATE_SCOPE_PATTERN = re.compile(r"^(global|org:\d+|program:\d+)$")


def _validate_template_scope(scope: str, user) -> None:
    """Validate the template_scope string and check caller permissions.

    Scope can be 'global', 'org:<id>', or 'program:<id>'. 'global' requires
    labs admin role (user.is_staff as a stand-in until we have a real role).
    """
    if not _TEMPLATE_SCOPE_PATTERN.match(scope):
        raise MCPToolError(
            "INVALID_SCHEMA",
            f"template_scope must match 'global' or 'org:<id>' or 'program:<id>'. Got {scope!r}.",
        )
    if scope == "global" and not getattr(user, "is_staff", False):
        raise MCPToolError(
            "PERMISSION_DENIED",
            "Only labs admins can set template_scope='global'.",
        )


@register(
    name="workflow_set_template_flag",
    description=(
        "Mark a workflow as a template (or unmark it). Templates can be cloned "
        "via workflow_clone. Scope controls who sees the template in the clone "
        "picker: 'global' (all labs users, admin-only to set), 'org:<id>' "
        "(org members), or 'program:<id>' (program members)."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "workflow_id": {"type": "integer"},
            "opportunity_id": {
                "type": "integer",
                "description": "Scope by owning opportunity. Provide this OR program_id.",
            },
            "program_id": {
                "type": "integer",
                "description": "Scope by owning program (program-owned workflow). Provide this OR opportunity_id.",
            },
            "is_template": {"type": "boolean"},
            "template_scope": {"type": "string"},
        },
        "required": ["workflow_id", "is_template"],
        "additionalProperties": False,
    },
    is_write=True,
)
def workflow_set_template_flag(
    user,
    workflow_id: int,
    is_template: bool,
    opportunity_id: int = None,
    program_id: int = None,
    template_scope: str = None,
):
    if is_template:
        if not template_scope:
            raise MCPToolError(
                "INVALID_SCHEMA",
                "template_scope is required when is_template=true.",
            )
        _validate_template_scope(template_scope, user)
    if (opportunity_id is None) == (program_id is None):
        raise MCPToolError("INVALID_SCHEMA", "Provide exactly one of opportunity_id / program_id.")

    token = require_connect_token(user)
    wda = WorkflowDataAccess(access_token=token, opportunity_id=opportunity_id, program_id=program_id)
    try:
        current = wda.get_definition(workflow_id)
        if current is None:
            raise MCPToolError("NOT_FOUND", f"No workflow with id {workflow_id}")

        new_data = dict(current.data)
        if is_template:
            new_data["is_template"] = True
            new_data["template_scope"] = template_scope
        else:
            new_data.pop("is_template", None)
            new_data.pop("template_scope", None)

        wda.update_definition(definition_id=workflow_id, data=new_data)
        return {
            "workflow_id": workflow_id,
            "is_template": is_template,
            "template_scope": template_scope if is_template else None,
        }
    finally:
        wda.close()


def _pipelines_from(value, token: str) -> list[dict]:
    """The pipeline sources of the workflow `value` names, referenced where they live."""
    if not isinstance(value, dict) or not isinstance(value.get("workflow_id"), int):
        raise MCPToolError(
            "INVALID_SCHEMA",
            "pipelines_from must be {workflow_id: <int>, opportunity_id | program_id: <its scope>}",
        )
    opp, pgm = value.get("opportunity_id"), value.get("program_id")
    if (opp is None) == (pgm is None):
        raise MCPToolError("INVALID_SCHEMA", "pipelines_from needs exactly one of opportunity_id / program_id")
    scope = {"opportunity_id": int(opp)} if opp is not None else {"program_id": int(pgm)}
    src = WorkflowDataAccess(access_token=token, **scope)
    try:
        source = src.get_definition(int(value["workflow_id"]))
    finally:
        src.close()
    if source is None:
        raise MCPToolError(
            "NOT_FOUND", f"No workflow {value['workflow_id']} readable in scope {scope} -- nothing was created."
        )
    sources = source.data.get("pipeline_sources") or []
    if not sources:
        raise MCPToolError("INVALID_SCHEMA", f"workflow {value['workflow_id']} has no pipeline sources to share")
    return _linked_sources(sources, scope, token)


def _linked_sources(sources, source_scope: dict, token: str) -> list[dict]:
    """The source workflow's pipelines, REFERENCED rather than re-pointed.

    A clone already shares its source's pipeline ids, but a read is an exact scope
    match -- so the same ids are invisible from another scope (a synthetic twin of
    a real report), and the twin needed copies that then drifted. Each source
    keeps whatever home it already had; otherwise it gains one: `public` when the
    pipeline record is shared, else the source workflow's own scope.
    """
    from connect_labs.workflow.data_access import PipelineDataAccess

    out = []
    for source in sources or []:
        entry = dict(source)
        pid = entry.get("pipeline_id")
        if pid is not None and not entry.get("home_scope"):
            shared = False
            pda = PipelineDataAccess(access_token=token)
            pda.use_sources([{"pipeline_id": pid, "home_scope": {"public": True}}])
            try:
                shared = pda.get_definition(int(pid)) is not None
            except Exception:  # noqa: BLE001 -- not shared, or unreadable as public
                shared = False
            finally:
                pda.close()
            entry["home_scope"] = {"public": True} if shared else dict(source_scope)
        out.append(entry)
    return out


@register(
    name="workflow_clone",
    description=(
        "Create a new workflow by cloning any existing workflow the caller can "
        "read. Used both for generic duplication and for instantiating DB-backed "
        "templates (workflows flagged with is_template=true). The new workflow's "
        "is_template flag is always false — cloning from a template produces a "
        "regular workflow. Copies the definition (statuses, config), the latest "
        "render_code, and the pipeline_sources list verbatim. Does NOT clone "
        "linked pipelines — the new workflow references the same pipelines as "
        "the source."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "source_workflow_id": {"type": "integer"},
            "source_opportunity_id": {
                "type": "integer",
                "description": "Source's owning opportunity. Provide this OR source_program_id.",
            },
            "source_program_id": {
                "type": "integer",
                "description": "Source's owning program. Provide this OR source_opportunity_id.",
            },
            "target_opportunity_id": {
                "type": "integer",
                "description": "New workflow's owning opportunity. Provide this OR target_program_id.",
            },
            "target_program_id": {
                "type": "integer",
                "description": "New workflow's owning program. Provide this OR target_opportunity_id.",
            },
            "new_name": {"type": "string"},
            "linked": {
                "type": "boolean",
                "description": (
                    "Default false: a fork -- its own copy of the render, and the same pipeline ids "
                    "(only readable from the source's own scope). True: a twin that stays IN SYNC -- "
                    "the source's pipelines referenced where they live (shared/public when they are, "
                    "else the source's scope), its registry binding resolvable from the new scope, and "
                    "a render that follows the deployed template. Use it for the same report over "
                    "another dataset, e.g. a synthetic twin of a real programme report."
                ),
            },
        },
        "required": [
            "source_workflow_id",
        ],
        "additionalProperties": False,
    },
    is_write=True,
)
def workflow_clone(
    user,
    source_workflow_id: int,
    source_opportunity_id: int = None,
    source_program_id: int = None,
    target_opportunity_id: int = None,
    target_program_id: int = None,
    new_name: str = None,
    linked: bool = False,
):
    if (source_opportunity_id is None) == (source_program_id is None):
        raise MCPToolError("INVALID_SCHEMA", "Provide exactly one of source_opportunity_id / source_program_id.")
    if (target_opportunity_id is None) == (target_program_id is None):
        raise MCPToolError("INVALID_SCHEMA", "Provide exactly one of target_opportunity_id / target_program_id.")

    token = require_connect_token(user)

    src_wda = WorkflowDataAccess(
        access_token=token, opportunity_id=source_opportunity_id, program_id=source_program_id
    )
    try:
        source_def = src_wda.get_definition(source_workflow_id)
        if source_def is None:
            raise MCPToolError("NOT_FOUND", f"No workflow with id {source_workflow_id}")
        source_render = src_wda.get_render_code(source_workflow_id)
    finally:
        src_wda.close()

    # Build the new workflow's data dict, stripping template flags so clones are
    # always regular workflows.
    new_data = dict(source_def.data)
    new_data.pop("is_template", None)
    new_data.pop("template_scope", None)
    new_data["version"] = 1
    cloned_name = new_name or f"{source_def.name} (copy)"

    if linked:
        # In sync with the source rather than a fork of it: the same pipelines
        # (referenced where they live), the same registry, and a render that
        # follows the deployed template instead of a copy that needs syncing.
        source_scope = (
            {"opportunity_id": source_opportunity_id}
            if source_opportunity_id is not None
            else {"program_id": source_program_id}
        )
        new_data["pipeline_sources"] = _linked_sources(new_data.get("pipeline_sources"), source_scope, token)
        binding = dict(new_data.get("registry_source") or {})
        if binding.get("registry_id") is not None and not binding.get("public"):
            home = {k: v for k, v in binding.items() if k != "registry_id"}
            if not home:
                # The record lives in the source's scope; say so, or the clone
                # cannot read it from its own.
                binding.update(source_scope)
                new_data["registry_source"] = binding
        template_key = (new_data.get("config") or {}).get("templateType")
        if template_key:
            from connect_labs.workflow.templates import get_template

            if get_template(template_key):
                new_data["render_source"] = {"template": template_key}

    dst_wda = WorkflowDataAccess(
        access_token=token, opportunity_id=target_opportunity_id, program_id=target_program_id
    )
    try:
        # create_definition(name, description, **kwargs) — pass statuses, config,
        # pipeline_sources, and opportunity_ids as explicit kwargs so they override
        # the defaults inside create_definition. Pass the full cleaned new_data dict
        # as **kwargs to forward any extra fields the source may carry.
        new_def = dst_wda.create_definition(
            name=cloned_name,
            description=source_def.description,
            statuses=new_data.get("statuses"),
            config=new_data.get("config"),
            pipeline_sources=new_data.get("pipeline_sources", []),
            opportunity_ids=new_data.get("opportunity_ids", []),
            # The comment above promised "any extra fields", but only the four above
            # were ever passed -- so a clone lost its completion contract and its
            # registry binding, and computed from different definitions than its
            # source while looking identical to it.
            snapshot_inputs=new_data.get("snapshot_inputs"),
            registry_source=new_data.get("registry_source"),
            # A clone of a follower follows the same template: in sync is the point.
            render_source=new_data.get("render_source"),
        )
        render_code_version = None
        if linked and new_data.get("render_source"):
            # It follows the template; a stored copy would only go stale.
            source_render = None
        if source_render is not None:
            new_render = dst_wda.save_render_code(
                definition_id=new_def.id,
                component_code=source_render.component_code,
                version=1,
            )
            render_code_version = new_render.version
    finally:
        dst_wda.close()

    return {
        "new_workflow_id": new_def.id,
        "source_workflow_id": source_workflow_id,
        "name": cloned_name,
        "linked": bool(linked),
        "pipeline_sources": new_data.get("pipeline_sources", []),
        "registry": new_data.get("registry_source") if linked else None,
        "render_source": new_data.get("render_source") if linked else None,
        "render_code_version": render_code_version,
        "_version_before": None,
        "_version_after": 1,
    }


@register(
    name="workflow_update_render_code",
    description=(
        "Replace a workflow's render_code (the JSX UI). Server-side validation "
        "is intentionally minimal: rejects empty payloads and oversized ones "
        "(> 512 KB). Real syntax checking happens in the browser via Babel "
        "standalone at render time, where errors are surfaced with full stack "
        "traces. Uses expected_version for optimistic concurrency — re-fetch "
        "via workflow_get on VERSION_CONFLICT."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "workflow_id": {"type": "integer"},
            "opportunity_id": {
                "type": "integer",
                "description": "Scope by owning opportunity. Provide this OR program_id.",
            },
            "program_id": {
                "type": "integer",
                "description": "Scope by owning program (program-owned workflow). Provide this OR opportunity_id.",
            },
            "component_code": {"type": "string"},
            "expected_version": {"type": "integer"},
            "note": {"type": "string", "description": "Why this change: kept in the version history."},
        },
        "required": ["workflow_id", "component_code", "expected_version"],
        "additionalProperties": False,
    },
    is_write=True,
)
def workflow_update_render_code(
    user,
    workflow_id: int,
    component_code: str,
    expected_version: int,
    opportunity_id: int = None,
    program_id: int = None,
    note: str = "",
):
    _validate_render_code(component_code)
    if (opportunity_id is None) == (program_id is None):
        raise MCPToolError("INVALID_SCHEMA", "Provide exactly one of opportunity_id / program_id.")

    token = require_connect_token(user)
    wda = WorkflowDataAccess(access_token=token, opportunity_id=opportunity_id, program_id=program_id)
    try:
        _refuse_if_render_follows(wda, workflow_id)
        current = wda.get_render_code(workflow_id)
        if current is None:
            raise MCPToolError(
                "NOT_FOUND",
                f"No render_code for workflow {workflow_id}. "
                "Create the workflow first via workflow_create_from_template.",
            )
        if current.version != expected_version:
            raise MCPToolError(
                "VERSION_CONFLICT",
                f"render_code is at version {current.version}, not {expected_version}. "
                "Call workflow_get to re-read and retry.",
                details={"server_version": current.version, "expected": expected_version},
            )
        new_record = _save_versioned(
            wda,
            user,
            workflow_id,
            component_code,
            expected_version=expected_version,
            note=note,
            source="mcp:workflow_update_render_code",
        )
        return _attach_render_code_warning(
            {
                "workflow_id": workflow_id,
                "new_version": new_record.version,
                "_version_before": expected_version,
                "_version_after": new_record.version,
            },
            component_code,
        )
    finally:
        if hasattr(wda, "close"):
            wda.close()


@register(
    name="workflow_patch_render_code",
    description=(
        "Apply a search/replace patch to a workflow's render_code without "
        "re-sending the whole file. `search` must match exactly once; "
        "otherwise we refuse the patch (no silent ambiguity). Dramatically "
        "cheaper than workflow_update_render_code for small tweaks. Uses "
        "expected_version for optimistic concurrency — re-fetch via "
        "workflow_get on VERSION_CONFLICT. Same 512 KB size cap applies to "
        "the resulting code."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "workflow_id": {"type": "integer"},
            "opportunity_id": {
                "type": "integer",
                "description": "Scope by owning opportunity. Provide this OR program_id.",
            },
            "program_id": {
                "type": "integer",
                "description": "Scope by owning program (program-owned workflow). Provide this OR opportunity_id.",
            },
            "search": {
                "type": "string",
                "description": "Exact substring to find. Must match once.",
            },
            "replace": {
                "type": "string",
                "description": "Replacement string (can be empty to delete).",
            },
            "expected_version": {"type": "integer"},
            "note": {"type": "string", "description": "Why this change: kept in the version history."},
        },
        "required": ["workflow_id", "search", "replace", "expected_version"],
        "additionalProperties": False,
    },
    is_write=True,
)
def workflow_patch_render_code(
    user,
    workflow_id: int,
    search: str,
    replace: str,
    expected_version: int,
    opportunity_id: int = None,
    program_id: int = None,
    note: str = "",
):
    if not search:
        raise MCPToolError("INVALID_JSX", "search must not be empty")
    if (opportunity_id is None) == (program_id is None):
        raise MCPToolError("INVALID_SCHEMA", "Provide exactly one of opportunity_id / program_id.")

    token = require_connect_token(user)
    wda = WorkflowDataAccess(access_token=token, opportunity_id=opportunity_id, program_id=program_id)
    try:
        _refuse_if_render_follows(wda, workflow_id)
        current = wda.get_render_code(workflow_id)
        if current is None:
            raise MCPToolError("NOT_FOUND", f"No render_code for workflow {workflow_id}.")
        if current.version != expected_version:
            raise MCPToolError(
                "VERSION_CONFLICT",
                f"render_code is at version {current.version}, not {expected_version}. "
                "Call workflow_get to re-read and retry.",
                details={"server_version": current.version, "expected": expected_version},
            )

        existing = current.component_code or ""
        occurrences = existing.count(search)
        if occurrences == 0:
            raise MCPToolError(
                "NOT_FOUND",
                "search string did not match any substring of the current render_code.",
                details={"occurrences": 0},
            )
        if occurrences > 1:
            raise MCPToolError(
                "INVALID_JSX",
                f"search string matched {occurrences} times — refusing to patch ambiguously. "
                "Provide a longer search that is unique in the file.",
                details={"occurrences": occurrences},
            )

        patched = existing.replace(search, replace, 1)
        _validate_render_code(patched)

        new_record = _save_versioned(
            wda,
            user,
            workflow_id,
            patched,
            expected_version=expected_version,
            note=note,
            source="mcp:workflow_patch_render_code",
        )
        return _attach_render_code_warning(
            {
                "workflow_id": workflow_id,
                "new_version": new_record.version,
                "chars_before": len(existing),
                "chars_after": len(patched),
                "_version_before": expected_version,
                "_version_after": new_record.version,
            },
            patched,
        )
    finally:
        if hasattr(wda, "close"):
            wda.close()


@register(
    name="workflow_render_code_history",
    description=(
        "A workflow's (or page's) render_code version history, newest first: number, author, time, note "
        "(why), source (which path saved it), sha256, size, and which version a rollback restored. Every save "
        "appends a version; none is ever overwritten. Pass `number` to get that one version's code too."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "workflow_id": {"type": "integer"},
            "opportunity_id": {"type": "integer", "description": "Scope by owning opportunity. This OR program_id."},
            "program_id": {"type": "integer", "description": "Scope by owning program. This OR opportunity_id."},
            "number": {"type": "integer", "description": "One version, with its code."},
            "limit": {"type": "integer", "description": "At most this many versions (default 50)."},
        },
        "required": ["workflow_id"],
        "additionalProperties": False,
    },
)
def workflow_render_code_history(
    user, workflow_id: int, opportunity_id: int = None, program_id: int = None, number: int = None, limit: int = 50
):
    from connect_labs.workflow.render_code_versions import describe

    if (opportunity_id is None) == (program_id is None):
        raise MCPToolError("INVALID_SCHEMA", "Provide exactly one of opportunity_id / program_id.")
    token = require_connect_token(user)
    wda = WorkflowDataAccess(access_token=token, opportunity_id=opportunity_id, program_id=program_id)
    try:
        head = wda.get_render_code(workflow_id)
        if number is not None:
            record = wda.get_render_code_version(workflow_id, number)
            if record is None:
                raise MCPToolError("NOT_FOUND", f"workflow {workflow_id} has no render_code version {number}.")
            return {"workflow_id": workflow_id, "version": describe(record, with_code=True)}
        versions = wda.list_render_code_versions(workflow_id)
        limit = max(1, min(int(limit or 50), 500))
        return {
            "workflow_id": workflow_id,
            "current_version": head.version if head else None,
            "versions": [describe(r) for r in versions[:limit]],
            "total": len(versions),
            "note": (
                "No history yet: it begins with the next save, which records the live code first."
                if head is not None and not versions
                else ""
            ),
        }
    finally:
        if hasattr(wda, "close"):
            wda.close()


@register(
    name="workflow_rollback_render_code",
    description=(
        "Make an earlier render_code version live again. Done as a NEW version that copies it (history only "
        "grows), so a rollback can itself be rolled back. Uses expected_version (the CURRENT version) for "
        "optimistic concurrency, like workflow_update_render_code. See workflow_render_code_history."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "workflow_id": {"type": "integer"},
            "opportunity_id": {"type": "integer", "description": "Scope by owning opportunity. This OR program_id."},
            "program_id": {"type": "integer", "description": "Scope by owning program. This OR opportunity_id."},
            "to_version": {"type": "integer", "description": "The version to restore."},
            "expected_version": {"type": "integer", "description": "The current version, as you read it."},
            "note": {"type": "string", "description": "Why: kept in the version history."},
        },
        "required": ["workflow_id", "to_version", "expected_version"],
        "additionalProperties": False,
    },
    is_write=True,
)
def workflow_rollback_render_code(
    user,
    workflow_id: int,
    to_version: int,
    expected_version: int,
    opportunity_id: int = None,
    program_id: int = None,
    note: str = "",
):
    from connect_labs.workflow.render_code_versions import (
        RenderCodeVersionConflict,
        RenderCodeVersionNotFound,
        author_of,
    )

    if (opportunity_id is None) == (program_id is None):
        raise MCPToolError("INVALID_SCHEMA", "Provide exactly one of opportunity_id / program_id.")
    token = require_connect_token(user)
    wda = WorkflowDataAccess(access_token=token, opportunity_id=opportunity_id, program_id=program_id)
    try:
        _refuse_if_render_follows(wda, workflow_id)
        source = wda.get_render_code_version(workflow_id, to_version)
        if source is None:
            raise MCPToolError("NOT_FOUND", f"workflow {workflow_id} has no render_code version {to_version}.")
        from connect_labs.workflow.render_code_lint import render_code_problem

        problem = render_code_problem(source.component_code)
        if problem:
            # The save gate rejects code that could not draw anyway; restoring it would only
            # trade one broken render for another.
            raise MCPToolError("INVALID_JSX", f"version {to_version} cannot be restored: {problem}")
        try:
            new_record = wda.rollback_render_code(
                workflow_id, to_version, expected_version=expected_version, author=author_of(user), note=note
            )
        except RenderCodeVersionConflict as exc:
            raise MCPToolError(
                "VERSION_CONFLICT",
                f"render_code is at version {exc.current}, not {exc.expected}. Re-read and retry.",
                details={"server_version": exc.current, "expected": exc.expected},
            ) from None
        except RenderCodeVersionNotFound as exc:
            raise MCPToolError("NOT_FOUND", str(exc)) from None
        return {
            "workflow_id": workflow_id,
            "restored_version": int(to_version),
            "new_version": new_record.version,
            "_version_before": expected_version,
            "_version_after": new_record.version,
        }
    finally:
        if hasattr(wda, "close"):
            wda.close()


@register(
    name="workflow_sync_from_deployed_template",
    description=(
        "Sync a workflow's render_code from the template file that is DEPLOYED on "
        "this server — no upload. Use this to bring a live workflow up to what has "
        "merged and shipped, which is the step that makes merged render work "
        "actually reach a dashboard. `workflow_sync_from_template_file` is the "
        "sibling for the other direction (push a LOCAL, unmerged template to a "
        "preview workflow); this one carries no payload and cannot drift from the "
        "running code. The template is resolved from the workflow's own "
        "`template_type`, falling back to name detection, or pass template_key to "
        "force it. Set dry_run=true to see the size delta without writing. Uses "
        "expected_version for optimistic concurrency — re-fetch via workflow_get "
        "on VERSION_CONFLICT."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "workflow_id": {"type": "integer"},
            "opportunity_id": {
                "type": "integer",
                "description": "Scope by owning opportunity. Provide this OR program_id.",
            },
            "program_id": {
                "type": "integer",
                "description": "Scope by owning program (program-owned workflow). Provide this OR opportunity_id.",
            },
            "template_key": {
                "type": "string",
                "description": "Force a template instead of resolving from the workflow's template_type.",
            },
            "expected_version": {"type": "integer"},
            "dry_run": {"type": "boolean"},
        },
        "required": ["workflow_id", "expected_version"],
        "additionalProperties": False,
    },
    is_write=True,
)
def workflow_sync_from_deployed_template(
    user,
    workflow_id: int,
    expected_version: int,
    opportunity_id: int = None,
    program_id: int = None,
    template_key: str = None,
    dry_run: bool = False,
):
    """Pull the deployed template's render_code onto a live workflow.

    The gap this closes: merging a render change and deploying it does NOT update
    any existing workflow. Every live dashboard keeps serving the render_code saved
    on it, so shipped work sits inert until something rewrites that row. The only
    agent-reachable writer was `workflow_update_render_code`, which needs the whole
    file as an argument -- ~128 KB for kmc_programme_metrics -- and the
    file-carrying alternative, `workflow_sync_from_template_file`, cannot parse
    several shipped templates at all. So in practice nothing synced, and workflow
    5456 was found running a render ~528 lines behind main with a broken N-series
    tab whose fix had merged hours earlier.

    A Django view (`sync_template_render_code_api`) already did this and was never
    exposed. It also hardcoded `version=1` on every save, which resets the
    optimistic-concurrency counter and lets a concurrent writer's check pass
    against a version that has already moved; this takes `expected_version` and
    increments, like every other render writer here.
    """
    from connect_labs.workflow.templates import detect_template_key_from_name, get_template

    if (opportunity_id is None) == (program_id is None):
        raise MCPToolError("INVALID_SCHEMA", "Provide exactly one of opportunity_id / program_id.")

    token = require_connect_token(user)
    wda = WorkflowDataAccess(access_token=token, opportunity_id=opportunity_id, program_id=program_id)
    try:
        definition = wda.get_definition(workflow_id)
        if not definition:
            raise MCPToolError("NOT_FOUND", f"No workflow {workflow_id}.")

        # A workflow that FOLLOWS its template renders the deployed code already;
        # there is no copy to bring forward (workflow/render_source.py).
        from connect_labs.workflow.render_source import followed_template, followed_template_workflow

        template_workflow = followed_template_workflow(definition)
        if template_workflow is not None:
            return {
                "workflow_id": workflow_id,
                "follows_template_workflow": template_workflow,
                "identical": True,
                "dry_run": dry_run,
                "note": "follows a template workflow; edit and publish the template instead -- nothing to sync",
            }
        following = followed_template(definition)
        if following:
            return {
                "workflow_id": workflow_id,
                "template_key": following,
                "follows_template": True,
                "identical": True,
                "dry_run": dry_run,
                "note": "follows the deployed template; nothing to sync",
            }

        # template_type is what the workflow itself records; name detection is the
        # older heuristic and stays only as a fallback, because a renamed workflow
        # would otherwise silently resolve to the wrong template -- or to none.
        key = (
            template_key
            or getattr(definition, "template_type", None)
            or detect_template_key_from_name(definition.name or "")
        )
        if not key:
            raise MCPToolError(
                "NOT_FOUND",
                f"Could not resolve a template for workflow {workflow_id}; pass template_key.",
            )
        template = get_template(key)
        if not template:
            raise MCPToolError("NOT_FOUND", f"Template {key!r} is not registered on this server.")

        deployed = template.get("render_code") or ""
        if not deployed:
            raise MCPToolError("NOT_FOUND", f"Template {key!r} ships no render_code.")

        current = wda.get_render_code(workflow_id)
        if current is None:
            raise MCPToolError("NOT_FOUND", f"No render_code for workflow {workflow_id}.")
        if current.version != expected_version:
            raise MCPToolError(
                "VERSION_CONFLICT",
                f"render_code is at version {current.version}, not {expected_version}. "
                "Call workflow_get to re-read and retry.",
                details={"server_version": current.version, "expected": expected_version},
            )

        existing = current.component_code or ""
        result = {
            "workflow_id": workflow_id,
            "template_key": key,
            "chars_before": len(existing),
            "chars_after": len(deployed),
            "identical": existing == deployed,
            "dry_run": bool(dry_run),
        }
        if dry_run or existing == deployed:
            result["new_version"] = current.version
            return result

        _validate_render_code(deployed)
        new_record = _save_versioned(
            wda,
            user,
            workflow_id,
            deployed,
            expected_version=expected_version,
            note=f"synced from the deployed template {key!r}",
            source="template_sync",
        )
        result["new_version"] = new_record.version
        result["_version_before"] = expected_version
        result["_version_after"] = new_record.version
        return _attach_render_code_warning(result, deployed)
    finally:
        if hasattr(wda, "close"):
            wda.close()


def _unless_kept(work, *args, **kwargs):
    """Run a delete; a run something links to is a CONFLICT that says what uses it."""
    try:
        return work(*args, **kwargs)
    except RunKept as e:
        raise MCPToolError("CONFLICT", f"{e} Release it first with workflow_run_keep (release=true).") from None


@register(
    name="workflow_run_keep",
    description=(
        "Say that something outside Labs links to saved runs (a slide deck, a report, a simulation), so "
        "nobody deletes them by mistake. While a run is kept, deleting it, deleting its workflow and pruning "
        "or rebuilding history all leave it alone and say what uses it; in the browser a person is asked "
        "first. used_by names the thing in words, url is its address. Calling again with the same used_by "
        "replaces that entry; release=true removes it, once it no longer links to the run. Provide exactly "
        "one of opportunity_id / program_id, the scope the runs are filed under. Returns the run ids kept "
        "(or released) and those not found."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "run_ids": {"type": "array", "items": {"type": "integer"}, "minItems": 1, "maxItems": 100},
            "used_by": {"type": "string", "minLength": 3, "maxLength": 200},
            "url": {"type": "string", "maxLength": 500},
            "opportunity_id": {"type": "integer"},
            "program_id": {"type": "integer"},
            "release": {"type": "boolean", "default": False},
        },
        "required": ["run_ids", "used_by"],
        "additionalProperties": False,
    },
    is_write=True,
)
def workflow_run_keep(
    user,
    run_ids: list[int],
    used_by: str,
    url: str = "",
    opportunity_id: int = None,
    program_id: int = None,
    release: bool = False,
):
    if (opportunity_id is None) == (program_id is None):
        raise MCPToolError("INVALID_SCHEMA", "Provide exactly one of opportunity_id / program_id.")
    wda = WorkflowDataAccess(
        access_token=require_connect_token(user), opportunity_id=opportunity_id, program_id=program_id
    )
    done, not_found = [], []
    try:
        for run_id in dict.fromkeys(run_ids):
            run = wda.get_run(run_id)
            if run is None:
                not_found.append(run_id)
                continue
            uses = [u for u in kept_for(run) if u["used_by"] != used_by]
            if not release:
                uses.append({"used_by": used_by, "url": url, "by": user.username, "at": date.today().isoformat()})
            wda.set_kept_for(run, uses)
            done.append(run_id)
    finally:
        if hasattr(wda, "close"):
            wda.close()
    return {"used_by": used_by, "released" if release else "kept": done, "not_found": not_found}


@register(
    name="workflow_delete",
    description=(
        "Delete a workflow definition and its associated render_code + chat "
        "history. By default, runs and their audit sessions are preserved "
        "(they are historical records); set delete_linked=true to cascade "
        "into runs and audit sessions too. Returns counts of deleted records. "
        "Refused with CONFLICT while something links to one of its runs "
        "(workflow_run_keep). IRREVERSIBLE — use with care."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "workflow_id": {"type": "integer"},
            "opportunity_id": {
                "type": "integer",
                "description": "Scope by owning opportunity. Provide this OR program_id.",
            },
            "program_id": {
                "type": "integer",
                "description": "Scope by owning program (program-owned workflow). Provide this OR opportunity_id.",
            },
            "delete_linked": {
                "type": "boolean",
                "description": "If true, also delete runs and linked audit sessions. Defaults to false.",
            },
        },
        "required": ["workflow_id"],
        "additionalProperties": False,
    },
    is_write=True,
)
def workflow_delete(
    user, workflow_id: int, opportunity_id: int = None, program_id: int = None, delete_linked: bool = False
):
    if (opportunity_id is None) == (program_id is None):
        raise MCPToolError("INVALID_SCHEMA", "Provide exactly one of opportunity_id / program_id.")
    token = require_connect_token(user)
    wda = WorkflowDataAccess(access_token=token, opportunity_id=opportunity_id, program_id=program_id)
    try:
        existing = wda.get_definition(workflow_id)
        if existing is None:
            raise MCPToolError("NOT_FOUND", f"No workflow with id {workflow_id}")
        from connect_labs.workflow.run_delete import refuse_if_runs_kept

        _unless_kept(refuse_if_runs_kept, wda, workflow_id)
        counts = wda.delete_definition(workflow_id, delete_linked=delete_linked)
        public_shares.end_for_definition(workflow_id, opportunity_id=opportunity_id, program_id=program_id, user=user)
        return {"workflow_id": workflow_id, "deleted": counts}
    finally:
        if hasattr(wda, "close"):
            wda.close()


@register(
    name="workflow_run_delete",
    description=(
        "Delete ONE saved run of a workflow, e.g. a run made by mistake. Runs are historical "
        "records: delete one only when it should never have existed, never to tidy history "
        "(workflow_prune_history is for rebuilt history). The workflow and its other runs are "
        "left alone. Deleted with the run: its snapshot, any running background job (stopped), "
        "and its public links (ended). Like workflow_delete, the run's audit sessions are kept "
        "unless delete_linked=true. Provide exactly one of opportunity_id / program_id -- the "
        "scope the run is filed under -- and optionally workflow_id as a guard: a run of another "
        "workflow is refused. A run something links to is refused with CONFLICT, naming what uses "
        "it: release it with workflow_run_keep only once that no longer links to it. "
        "Returns counts of what was deleted. IRREVERSIBLE. The web "
        "counterpart is Delete on the run's row of the workflow list."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "run_id": {"type": "integer"},
            "opportunity_id": {
                "type": "integer",
                "description": "Scope by owning opportunity. Provide this OR program_id.",
            },
            "program_id": {
                "type": "integer",
                "description": "Scope by owning program (program-owned workflow). Provide this OR opportunity_id.",
            },
            "workflow_id": {
                "type": "integer",
                "description": "Optional guard: the workflow the run must belong to.",
            },
            "delete_linked": {
                "type": "boolean",
                "description": "If true, also delete the audit sessions created for this run. Defaults to false.",
            },
        },
        "required": ["run_id"],
        "additionalProperties": False,
    },
    is_write=True,
)
def workflow_run_delete(
    user,
    run_id: int,
    opportunity_id: int = None,
    program_id: int = None,
    workflow_id: int = None,
    delete_linked: bool = False,
):
    from connect_labs.workflow.run_delete import delete_saved_run

    if (opportunity_id is None) == (program_id is None):
        raise MCPToolError("INVALID_SCHEMA", "Provide exactly one of opportunity_id / program_id.")
    token = require_connect_token(user)
    wda = WorkflowDataAccess(access_token=token, opportunity_id=opportunity_id, program_id=program_id)
    try:
        # Read with the caller's own token in the scope they named: a run outside their access or
        # outside that scope is not found, exactly as workflow_delete treats a definition.
        run = wda.get_run(run_id)
        if run is None:
            raise MCPToolError("NOT_FOUND", f"No workflow run with id {run_id}")
        # The upstream read already filters by scope; say so explicitly when a caller names the
        # wrong one, rather than deleting a run filed somewhere else.
        if opportunity_id is not None and run.opportunity_id and run.opportunity_id != opportunity_id:
            raise MCPToolError("NOT_FOUND", f"Workflow run {run_id} is not filed under opportunity {opportunity_id}.")
        if program_id is not None and run.program_id and run.program_id != program_id:
            raise MCPToolError("NOT_FOUND", f"Workflow run {run_id} is not filed under program {program_id}.")
        if workflow_id is not None and run.definition_id != workflow_id:
            raise MCPToolError("NOT_FOUND", f"Workflow run {run_id} is not a run of workflow {workflow_id}.")
        result = _unless_kept(delete_saved_run, wda, run, user=user, delete_linked=delete_linked)
        return {
            "run_id": run_id,
            "workflow_id": run.definition_id,
            "deleted": result["counts"],
            "job_cancelled": result["cancelled_job_id"] is not None,
        }
    finally:
        if hasattr(wda, "close"):
            wda.close()


# Resolve the authoring reference relative to the workflow package so it works
# regardless of where the repo is checked out / deployed (worktrees, ECS image).
_AUTHORING_GUIDE_PATH = Path(_workflow_pkg.__file__).parent / "WORKFLOW_REFERENCE.md"


@register(
    name="workflow_authoring_guide",
    description=(
        "Return the full text of WORKFLOW_REFERENCE.md — the canonical, "
        "constantly-improving guide to authoring labs workflows (Template "
        "Anatomy, Pipeline Schema, Render Code Contract, Actions API, UI "
        "Patterns, Building from External Specs, Validation Checklist; §16 says "
        "what a PAGE may and may not do -- its code runs sandboxed). Fetch "
        "this before authoring or editing render_code so a remote client "
        "without this repo checked out can follow the latest best practices at "
        "author-time. Read-only; no auth needed beyond the PAT. Returns "
        "{content, byte_length}."
    ),
    input_schema={"type": "object", "properties": {}, "additionalProperties": False},
)
def workflow_authoring_guide(user):  # noqa: ARG001 — PAT auth happens upstream; tool is read-only
    try:
        content = _AUTHORING_GUIDE_PATH.read_text(encoding="utf-8")
    except OSError as e:
        # The doc ships in the repo, so a missing/unreadable file is a server
        # deployment problem, not a client error.
        raise MCPToolError(
            "UPSTREAM_ERROR",
            f"Could not read WORKFLOW_REFERENCE.md: {e}",
        )
    return {"content": content, "byte_length": len(content.encode("utf-8"))}
