"""The ``commcare_workflow_*`` MCP tools: write and change the workflow pages over a CommCare project.

A page is a workflow of the page kind (``workflow/page_mode.py``): render code drawn by the standard workflow
runner in a sandbox, reading pipelines saved in the project (``commcare_pipeline_save``), with no runs, and read-only
unless it is a custom screen (docs/CUSTOM_SCREENS.md). These tools act as the signed-in person and pass the same gate
as everything in ``hqdata``: a verified member of the project; a project the person is not in is "not found". A
``commcare``-scope token reaches them (``token_scopes.COMMCARE_TOOLS``; a test pins that the registered ``commcare_*``
tools and that list are the same).
"""

from __future__ import annotations

from django.conf import settings

from connect_labs.audit_trail.models import Action
from connect_labs.hqdata.access import is_project_admin
from connect_labs.hqdata.audit import project_event
from connect_labs.hqdata.computed import ComputedWarming
from connect_labs.hqdata.mcp_tools import _PROJECT_ID, _project
from connect_labs.hqdata.models import HQProject
from connect_labs.hqdata.pipelines import PipelineProblem
from connect_labs.hqdata.workflows import (
    PAGE_FIELDS,
    PageNotFound,
    PageProblem,
    ProjectWorkflowsUnavailable,
    create_page,
    delete_page,
    delete_run,
    ensure_campaign_coverage_page,
    get_run,
    list_runs,
    load_page,
    read_project_pipeline_data,
    save_run,
    update_page,
    workflow_dao,
)
from connect_labs.mcp.tool_registry import MCPToolError, register
from connect_labs.workflow.page_mode import is_page

_APP_ID = {
    "type": "string",
    "description": (
        "For a custom screen: the id of the CommCare app it uses, in this project. The app must have a released build."
    ),
}
_WORKFLOW_ID = {"type": "integer", "description": "The page's id (from commcare_workflow_list)."}


def _url(project: HQProject, workflow_id: int) -> str:
    base = (getattr(settings, "LABS_PUBLIC_URL", "") or "").rstrip("/")
    return f"{base}/commcare/projects/{project.pk}/workflows/{workflow_id}/"


def _guard(call):
    """Run ``call``; say a refusal in the tool's own vocabulary."""
    try:
        return call()
    except PageProblem as exc:
        raise MCPToolError("INVALID_SCHEMA", str(exc))
    except PageNotFound as exc:
        raise MCPToolError("NOT_FOUND", str(exc))
    except PipelineProblem as exc:
        raise MCPToolError("INVALID_SCHEMA", str(exc))
    except PermissionError as exc:
        raise MCPToolError("PERMISSION_DENIED", str(exc))
    except ProjectWorkflowsUnavailable as exc:
        raise MCPToolError("UPSTREAM_ERROR", str(exc))
    except ComputedWarming as exc:
        raise MCPToolError("UPSTREAM_ERROR", f"{exc.message} Ask again in a few minutes.")


def _window(max_rows, offset) -> tuple[int, int]:
    """``(rows per call, first row)``: at most 200 rows a call, from ``offset``, so a page of any size can be read
    in full by asking again from ``offset + 200``."""
    try:
        start = max(0, int(offset or 0))
    except (TypeError, ValueError):
        raise MCPToolError("INVALID_SCHEMA", "offset is a row number.")
    return max(1, min(int(max_rows or 20), 200)), start


def _summary(project: HQProject, definition) -> dict:
    data = definition.data or {}
    return {
        "id": definition.id,
        "name": data.get("name"),
        "description": data.get("description", ""),
        "pipeline_sources": data.get("pipeline_sources") or [],
        "commcare_app_id": data.get("commcare_app_id") or None,
        "url": _url(project, definition.id),
    }


@register(
    name="commcare_workflow_list",
    description="The workflow pages in a CommCare project, each with its address.",
    input_schema={"type": "object", "properties": {"project_id": _PROJECT_ID}, "required": ["project_id"]},
)
def commcare_workflow_list(user, project_id=None, **_):
    project = _project(user, project_id)

    def run():
        dao = workflow_dao(user, project)
        try:
            return {"workflows": [_summary(project, d) for d in dao.list_definitions() if is_page(d)]}
        finally:
            dao.close()

    return _guard(run)


@register(
    name="commcare_workflow_get",
    description="One workflow page: its description, pipeline sources, flags and its render code (JSX).",
    input_schema={
        "type": "object",
        "properties": {"project_id": _PROJECT_ID, "workflow_id": _WORKFLOW_ID},
        "required": ["project_id", "workflow_id"],
    },
)
def commcare_workflow_get(user, project_id=None, workflow_id=None, **_):
    project = _project(user, project_id)
    if not isinstance(workflow_id, int):
        raise MCPToolError("INVALID_SCHEMA", "workflow_id is the page's id.")
    loaded = _guard(lambda: load_page(user, project, workflow_id))
    if loaded is None:
        raise MCPToolError("NOT_FOUND", "No such page in this project.")
    definition, render_code = loaded
    return {
        **_summary(project, definition),
        "config": (definition.data or {}).get("config") or {},
        "render_code": render_code,
    }


@register(
    name="commcare_workflow_create",
    description=(
        "Create a workflow page over a CommCare project: render_code (JSX defining function WorkflowUI({definition, "
        "pipelines, scope})) drawn in the standard sandboxed runner, reading pipelines saved with "
        "commcare_pipeline_save. "
        "pipeline_sources is [{pipeline_id, alias}] (or an indicator source, {alias, indicators: {registry_id}, "
        "scopes}); the page reads pipelines.<alias>.rows. Read "
        "commcare_workflow_authoring_guide first. Returns the page's address."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "project_id": _PROJECT_ID,
            "name": {"type": "string"},
            "description": {"type": "string"},
            "render_code": {"type": "string"},
            "pipeline_sources": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "pipeline_id": {"type": "integer"},
                        "alias": {"type": "string"},
                        "indicators": {"type": "object"},
                        "scopes": {"type": "array", "items": {"type": "string"}},
                        "series": {"type": "string"},
                    },
                    "required": ["alias"],
                },
            },
            "config": {
                "type": "object",
                "description": "true/false flags: showFilters, showSummaryCards, renderWhileLoading.",
            },
            "commcare_app_id": _APP_ID,
        },
        "required": ["project_id", "name"],
    },
    is_write=True,
)
def commcare_workflow_create(
    user,
    project_id=None,
    name="",
    description="",
    render_code=None,
    pipeline_sources=None,
    config=None,
    commcare_app_id=None,
    **_,
):
    project = _project(user, project_id)
    definition = _guard(
        lambda: create_page(
            user,
            project,
            name=name,
            description=description,
            render_code=render_code,
            pipeline_sources=pipeline_sources,
            config=config,
            commcare_app_id=commcare_app_id,
        )
    )
    project_event(Action.CREATE, project.pk, user=user, kind="workflow")
    return {"workflow_id": definition.id, "url": _url(project, definition.id)}


@register(
    name="commcare_workflow_update",
    description=(
        "Change a workflow page. Send only what changes: name, description, pipeline_sources (replaces the list), "
        'config flags, commcare_app_id ("" removes it), render_code (replaces the JSX). Any member of '
        "the project may change a page."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "project_id": _PROJECT_ID,
            "workflow_id": _WORKFLOW_ID,
            "name": {"type": "string"},
            "description": {"type": "string"},
            "render_code": {"type": "string"},
            "pipeline_sources": {"type": "array", "items": {"type": "object"}},
            "config": {"type": "object"},
            "commcare_app_id": _APP_ID,
        },
        "required": ["project_id", "workflow_id"],
    },
    is_write=True,
)
def commcare_workflow_update(user, project_id=None, workflow_id=None, **changes):
    project = _project(user, project_id)
    if not isinstance(workflow_id, int):
        raise MCPToolError("INVALID_SCHEMA", "workflow_id is the page's id.")
    unknown = sorted(set(changes) - PAGE_FIELDS)
    if unknown:
        raise MCPToolError(
            "INVALID_SCHEMA", f"commcare_workflow_update changes only {sorted(PAGE_FIELDS)}, not {unknown}."
        )
    allowed = dict(changes)
    _guard(lambda: update_page(user, project, workflow_id, **allowed))
    project_event(Action.UPDATE, project.pk, user=user, kind="workflow")
    return {
        "workflow_id": workflow_id,
        "url": _url(project, workflow_id),
        "changed": sorted(k for k, v in allowed.items() if v is not None),
    }


@register(
    name="commcare_workflow_delete",
    description=(
        "Delete a workflow page (a backup of its definition and code is kept). Its author or a project admin only."
    ),
    input_schema={
        "type": "object",
        "properties": {"project_id": _PROJECT_ID, "workflow_id": _WORKFLOW_ID},
        "required": ["project_id", "workflow_id"],
    },
    is_write=True,
)
def commcare_workflow_delete(user, project_id=None, workflow_id=None, **_):
    project = _project(user, project_id)
    if not isinstance(workflow_id, int):
        raise MCPToolError("INVALID_SCHEMA", "workflow_id is the page's id.")
    is_admin = is_project_admin(user, project)
    _guard(lambda: delete_page(user, project, workflow_id, is_admin=is_admin))
    project_event(Action.DELETE, project.pk, user=user, kind="workflow")
    return {"deleted": True}


@register(
    name="commcare_workflow_data",
    description=(
        "The data a page receives, exactly as its render code sees it: {alias: {rows, metadata}} for each pipeline "
        "source. Use it to write and debug render code. Rows are capped here for size (the page itself gets all)."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "project_id": _PROJECT_ID,
            "workflow_id": _WORKFLOW_ID,
            "max_rows": {"type": "integer", "default": 20, "description": "Rows per source returned, at most 200."},
            "offset": {
                "type": "integer",
                "default": 0,
                "description": "First row to return: ask again from offset + 200 for the rest.",
            },
        },
        "required": ["project_id", "workflow_id"],
    },
)
def commcare_workflow_data(user, project_id=None, workflow_id=None, max_rows=20, offset=0, **_):
    project = _project(user, project_id)
    if not isinstance(workflow_id, int):
        raise MCPToolError("INVALID_SCHEMA", "workflow_id is the page's id.")
    if _guard(lambda: load_page(user, project, workflow_id)) is None:
        raise MCPToolError("NOT_FOUND", "No such page in this project.")
    cap, start = _window(max_rows, offset)
    data = _guard(lambda: read_project_pipeline_data(user, project, workflow_id))
    out = {}
    for alias, entry in data.items():
        rows = entry.get("rows") or []
        out[alias] = {
            "row_count": len(rows),
            "offset": start,
            "rows": rows[start : start + cap],
            "truncated": len(rows) > start + cap,
            "metadata": entry.get("metadata"),
        }
    return {"pipelines": out}


_RUN_ID = {"type": "integer", "description": "The saved run's id (from commcare_workflow_run_list)."}


def _run_url(project: HQProject, workflow_id: int, run_id: int) -> str:
    return f"{_url(project, workflow_id)}?run={run_id}"


@register(
    name="commcare_workflow_run_save",
    description=(
        "Save a run of a workflow page: freeze the data the page has right now (every pipeline's rows) as a "
        "completed, saved run, so a report can be kept as it was (for example weekly). The page's own code draws a "
        "saved run unchanged. period_start / period_end (YYYY-MM-DD) say what span it is about; default today."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "project_id": _PROJECT_ID,
            "workflow_id": _WORKFLOW_ID,
            "period_start": {"type": "string"},
            "period_end": {"type": "string"},
            "name": {"type": "string", "description": "A label, e.g. 'Week 45'."},
        },
        "required": ["project_id", "workflow_id"],
    },
    is_write=True,
)
def commcare_workflow_run_save(
    user, project_id=None, workflow_id=None, period_start=None, period_end=None, name="", **_
):
    project = _project(user, project_id)
    if not isinstance(workflow_id, int):
        raise MCPToolError("INVALID_SCHEMA", "workflow_id is the page's id.")
    run = _guard(
        lambda: save_run(user, project, workflow_id, period_start=period_start, period_end=period_end, name=name)
    )
    project_event(Action.CREATE, project.pk, user=user, kind="workflow_run")
    return {**run, "url": _run_url(project, workflow_id, run["id"])}


@register(
    name="commcare_workflow_run_list",
    description="A workflow page's saved runs, newest first: id, name, period, when it was captured and row counts.",
    input_schema={
        "type": "object",
        "properties": {"project_id": _PROJECT_ID, "workflow_id": _WORKFLOW_ID},
        "required": ["project_id", "workflow_id"],
    },
)
def commcare_workflow_run_list(user, project_id=None, workflow_id=None, **_):
    project = _project(user, project_id)
    if not isinstance(workflow_id, int):
        raise MCPToolError("INVALID_SCHEMA", "workflow_id is the page's id.")
    runs = _guard(lambda: list_runs(user, project, workflow_id))
    return {"runs": [{**r, "url": _run_url(project, workflow_id, r["id"])} for r in runs]}


@register(
    name="commcare_workflow_run_get",
    description="One saved run: its summary and (up to max_rows per pipeline) the rows it froze.",
    input_schema={
        "type": "object",
        "properties": {
            "project_id": _PROJECT_ID,
            "workflow_id": _WORKFLOW_ID,
            "run_id": _RUN_ID,
            "max_rows": {"type": "integer", "default": 20, "description": "Rows per source returned, at most 200."},
            "offset": {
                "type": "integer",
                "default": 0,
                "description": "First row to return: ask again from offset + 200 for the rest.",
            },
        },
        "required": ["project_id", "workflow_id", "run_id"],
    },
)
def commcare_workflow_run_get(user, project_id=None, workflow_id=None, run_id=None, max_rows=20, offset=0, **_):
    project = _project(user, project_id)
    if not isinstance(workflow_id, int) or not isinstance(run_id, int):
        raise MCPToolError("INVALID_SCHEMA", "workflow_id and run_id are ids.")
    run = _guard(lambda: get_run(user, project, workflow_id, run_id))
    cap, start = _window(max_rows, offset)
    pipelines = ((run.data or {}).get("snapshot") or {}).get("pipelines") or {}
    summary = next(r for r in list_runs(user, project, workflow_id) if r["id"] == run.id)
    return {
        **summary,
        "url": _run_url(project, workflow_id, run.id),
        "pipelines": {
            alias: {"rows": (e.get("rows") or [])[start : start + cap], "row_count": len(e.get("rows") or [])}
            for alias, e in pipelines.items()
        },
    }


@register(
    name="commcare_workflow_run_delete",
    description="Delete a saved run. Its author or a project admin only.",
    input_schema={
        "type": "object",
        "properties": {"project_id": _PROJECT_ID, "workflow_id": _WORKFLOW_ID, "run_id": _RUN_ID},
        "required": ["project_id", "workflow_id", "run_id"],
    },
    is_write=True,
)
def commcare_workflow_run_delete(user, project_id=None, workflow_id=None, run_id=None, **_):
    project = _project(user, project_id)
    if not isinstance(workflow_id, int) or not isinstance(run_id, int):
        raise MCPToolError("INVALID_SCHEMA", "workflow_id and run_id are ids.")
    is_admin = is_project_admin(user, project)
    _guard(lambda: delete_run(user, project, workflow_id, run_id, is_admin=is_admin))
    project_event(Action.DELETE, project.pk, user=user, kind="workflow_run")
    return {"deleted": True}


GUIDE = """\
Workflow pages over a CommCare project
======================================

A page is a React component drawn by labs' workflow runner inside a sandboxed frame, for people who belong to the
project. It reads pipelines you save with commcare_pipeline_save.

1. Save a pipeline:   commcare_pipeline_save(project_id, name, store_kind="forms"|"cases", schema={...})
   schema = {"grouping_key": "username", "terminal_stage": "aggregated",
             "fields": [{"name": "forms", "path": "form.meta.username", "aggregation": "count"}]}
   Form field paths start with form. (e.g. form.meta.username, form.<question>); case paths start with case.
   Check it with commcare_pipeline_run. Aggregations include count, sum, avg, min, max, first.
   Two shapes (read live on real projects):
   - "aggregated" groups rows by a worker: forms per username work this way.
   - "visit_level" returns ONE ROW PER form or case with the fields you list (plus entity_name = the case's
     name, username, visit_date), and you group it in render code. Use it for cases, which have no worker to
     group by: {"terminal_stage": "visit_level",
                "fields": [{"name": "case_type", "path": "case.case_type", "aggregation": "first"}]}
     then count rows per case_type with a plain JS reduce.
2. Make a page:      commcare_workflow_create(project_id, name, render_code,
                                            pipeline_sources=[{pipeline_id, alias}])
3. Look at its data: commcare_workflow_data(project_id, workflow_id)   -- exactly what render code receives
4. Change it:        commcare_workflow_update(project_id, workflow_id, render_code=...)
5. Keep it:          commcare_workflow_run_save(project_id, workflow_id, period_start, period_end, name)
                     freezes the page's data as a saved run; the same render code draws it (the page's
                     address with ?run=<id>). commcare_workflow_run_list / _get / _delete manage them.
6. Indicators:       the semantic layer Connect's reports use, over the project's own pipelines. Save a registry
                     with commcare_registry_create(project_id, name, properties_doc, indicators_doc) (or validate one
                     first with commcare_registry_validate); its properties_doc.pipelines.entity names the ALIAS a
                     page gives the pipeline Layer 1 is generated from, and its entity.key a field of that pipeline
                     (a case id path, say). Try it with commcare_indicators(project_id, registry_id,
                     pipelines={alias: pipeline_id}, scopes=["flw", "programme"]). Then add it to a page as a source:
                       {"alias": "kpis", "indicators": {"registry_id": N}, "scopes": ["flw", "programme"]}
                     next to the pipeline source it names. pipelines.kpis.rows is one row per scope key with each
                     measure as a column; pipelines.kpis.metadata.measures has titles, units and bands.

7. A custom screen:  a page that reads the viewer's own cases from CommCare HQ and saves real forms as them. Give the
                     page commcare_app_id, and start its render code, on the first line, with a block naming all it
                     uses (forms by xmlns, case types, and how it reads them):
                       /* labs-screen
                       {"forms": {"visit": "http://openrosa.org/formdesigner/..."},
                        "case_types": ["household"], "reads": ["restore"]}
                       */
                     Its code calls POST scope.commcare_url + "<operation>/" with a JSON body: project ({} -> ready),
                     cases ({case_types} -> cases), case ({case_id}), contract ({form} -> its questions and choices),
                     check and submit ({form, contract, answers: {question id: value}, case_id, files}). submit saves
                     one form, after labs has asked the viewer. An error is {error: {code, message, action}}; show the
                     message, and the action as a link ({label, url}): the first time, it is how the viewer lets the
                     page act as them. scope.commcare_url is null in a saved run and when embedded.
                     The viewer's role in the CommCare project needs "Mobile App Access" (project admins have it), and
                     they see the cases that a mobile worker with their account would: for a web user that is often
                     none but those they made.
                     A whole example: connect_labs/workflow/templates/outreach_day_render.js in connect-labs.

Render code is JSX defining ONE function component:

    function WorkflowUI({ definition, pipelines, scope, config }) {
      const rows = (pipelines.workers || {}).rows || [];
      return (<div className="max-w-4xl"> ... </div>);
    }

- pipelines.<alias>.rows are plain objects (one per group); pipelines.<alias>.metadata has row_count, errors.
- Style with Tailwind utility classes (text-brand-indigo is the accent). React is in scope (React.useState, ...).
  Chart.js is available as window.Chart for charts. Do not fetch(), except a custom screen's operations (7): the
  frame has no network.
- The page is sandboxed: no runs, no links out except plain <a href>, and nothing it can save but a custom screen's
  forms.
- Pipelines are kept up to date with the project's syncs in place: a read after a sync handles only what changed,
  so any size of project can be read. Narrowing a pipeline (app_id/xmlns/case_type) still makes it smaller.
- The page's address (returned by create/get/list) is /commcare/projects/<id>/workflows/<id>/; the same page can be
  embedded inside CommCare HQ once HQ is registered as an embed client.
"""


@register(
    name="commcare_campaign_coverage_page",
    description=(
        "Make (or bring up to date) the project's Campaign coverage page: for a campaign CommCare ran, children given "
        "the dose against the plan per health district, centre and cycle, checked against a satellite population "
        "estimate and the buildings near where doses were recorded. `params` overrides the form paths and rules "
        "(child_path, cycle_path, csi_path, district_path, served_path, served_value, target_csi_path, target_paths, "
        "point_paths, max_accuracy_m, iso, max_dist_m, "
        "exclude_username_prefixes, goal); the defaults are the eCHIS Niger SMC apps'. Returns the page's address."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "project_id": _PROJECT_ID,
            "name": {"type": "string", "description": "The page's title, e.g. Niger SMC 2026 coverage."},
            "params": {"type": "object"},
        },
        "required": ["project_id"],
    },
    is_write=True,
)
def commcare_campaign_coverage_page(user, project_id=None, name=None, params=None, **_):
    project = _project(user, project_id)
    kwargs = {"name": name.strip()} if isinstance(name, str) and name.strip() else {}
    workflow_id = _guard(lambda: ensure_campaign_coverage_page(user, project, params, **kwargs))
    return {"workflow_id": workflow_id, "url": _url(project, workflow_id)}


@register(
    name="commcare_workflow_authoring_guide",
    description=(
        "How to write a workflow page over a CommCare project: the pipeline schema, the render contract, an example."
    ),
    input_schema={"type": "object", "properties": {}},
)
def commcare_workflow_authoring_guide(user, **_):  # noqa: ARG001 -- read-only static text
    return {"guide": GUIDE}
