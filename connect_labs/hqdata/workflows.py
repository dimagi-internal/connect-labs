"""Workflows over a CommCare project: where they are stored and who may open them.

A project's workflow records (definitions, render code, pipeline definitions) are labs
``LabsLocalRecord`` rows scoped by the project's cache scope id (``scope.hq_scope_id``), exactly
as a labs-only opportunity's are, so the workflow engine reads and writes them unchanged. Nothing
is asked of Connect: there is no Connect token for a person who reaches labs only through CommCare.

The local backend itself checks nothing (the scope is the tenant boundary), so membership is checked
where a data access object is built: ``BaseDataAccess`` refuses a project scope for anyone who is not
a verified member right now. ``project_dao`` is the front door (it also refuses a project that keeps
its data in a customer's database). Never build one from ``labs_context`` or a URL.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timezone
from pathlib import Path

from django.db import transaction

from connect_labs.commcare_screens import builds
from connect_labs.commcare_screens.errors import NO_RELEASED_BUILD, HQError
from connect_labs.hqdata import computed
from connect_labs.hqdata.access import require_project
from connect_labs.hqdata.identity import hq_base_url, hq_host
from connect_labs.hqdata.models import HQProject
from connect_labs.hqdata.pipelines import find_pipeline, save_pipeline
from connect_labs.hqdata.scope import hq_scope_id
from connect_labs.workflow.data_access import PipelineDataAccess, WorkflowDataAccess
from connect_labs.workspace_core.screen import BlockError
from connect_labs.workspace_core.screen import parse as parse_screen_block

_APP_ID = re.compile(r"^[A-Za-z0-9-]{1,64}$")


class ProjectWorkflowsUnavailable(Exception):
    """This project cannot hold workflows (yet): said plainly rather than failing in the engine."""


def _refuse_external(project: HQProject) -> None:
    # A project that chose a customer's database promises nothing computed from it stays in labs
    # (hqdata/pipeline_source.py). Definitions hold no data, but run snapshots do, and the engine
    # has no customer-database path for them yet.
    if project.store == HQProject.STORE_EXTERNAL:
        raise ProjectWorkflowsUnavailable(
            "Workflows are not available for a project that keeps its data in your own database yet."
        )


def project_dao(user, project: HQProject, cls=WorkflowDataAccess):
    """A data access object over this project's workflow records, for a verified member only.

    Refuses a project that keeps its data in a customer's database unless ``cls`` only holds definitions
    (pipelines, semantic registries): a workflow's run snapshots hold data and would land in labs.
    """
    from connect_labs.workflow.data_access import SemanticRegistryDataAccess

    require_project(user, project)
    if cls not in (PipelineDataAccess, SemanticRegistryDataAccess):
        _refuse_external(project)
    return cls(opportunity_id=hq_scope_id(project.pk), user=user)


def workflow_dao(user, project: HQProject) -> WorkflowDataAccess:
    return project_dao(user, project, WorkflowDataAccess)


def pipeline_dao(user, project: HQProject) -> PipelineDataAccess:
    return project_dao(user, project, PipelineDataAccess)


def load_page(user, project: HQProject, definition_id: int):
    """``(definition, render_code)`` of one of the project's pages for a verified member, else None.

    Only a page (no runs) is ever served over a project. The definition is read in the project's own
    scope, so an id that belongs to another project is simply not found.
    """
    from connect_labs.workflow.page_mode import is_page

    dao = workflow_dao(user, project)
    try:
        definition = dao.get_definition(int(definition_id))
        if definition is None or not is_page(definition):
            return None
        record = dao.get_render_code(definition.id)
        code = ((record.data or {}).get("component_code") if record else "") or ""
        shipped = SYSTEM_RENDER_CODE.get((definition.data or {}).get("system"))
        if shipped is not None and code != shipped:
            # A page labs maintains draws with the code this deploy ships, not the copy saved when it was made.
            dao.save_render_code(definition.id, shipped, version=(record.version + 1) if record else 1)
            code = shipped
        return definition, code
    finally:
        dao.close()


# -- the project dashboard ---------------------------------------------------------------------------

DASHBOARD_PIPELINE_NAME = "Forms per worker"
DASHBOARD_NAME = "Project overview"
#: Marks the overview labs maintains, so renaming or re-sourcing it cannot make labs lose track of it.
DASHBOARD_SYSTEM_KEY = "commcare_project_overview"


def dashboard_pipeline_schema() -> dict:
    """Forms per worker over the project's stored forms (the data source is stamped on by ``save_pipeline``)."""
    return {
        "grouping_key": "username",
        "terminal_stage": "aggregated",
        "fields": [{"name": "forms", "path": "form.meta.username", "aggregation": "count"}],
    }


#: Drawn in the page sandbox (workflow/sandbox.py): this code is data to the frame, not code the host runs.
DASHBOARD_RENDER_CODE = (Path(__file__).with_name("project_overview.jsx")).read_text()


def ensure_system_page(user, project: HQProject, *, key: str, name: str, description: str, render_code: str, sources):
    """Make a page labs maintains over the project if it has none, else bring it up to date; returns its id.

    A page-kind definition with repo-owned render code, found by its ``system`` marker (never by its name, so
    renaming or re-sourcing it cannot make labs lose track of it). Serialised per project and key, so a double click
    or two members opening it at once never make two. Its code and sources are rewritten when the repo's differ, so a
    fix reaches projects that already have one. ``sources`` is what the page reads (``clean_sources`` shapes).
    """
    from django.db import connection

    lock = 74_100 + (sum(key.encode()) % 800)
    workflows = workflow_dao(user, project)
    try:
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_xact_lock(%s, %s)", [lock, project.pk])
            config = {"templateType": key, "showFilters": False, "showSummaryCards": False}
            existing = next(
                (
                    d
                    for d in workflows.list_definitions()
                    if (d.data or {}).get("system") == key
                    # made before the marker existed: labs' own (no author) and still named for it
                    or (d.name == name and not (d.data or {}).get("created_by") and not (d.data or {}).get("system"))
                ),
                None,
            )
            if existing is not None:
                wanted = {**existing.data, "name": name, "system": key, "pipeline_sources": sources, "config": config}
                if wanted != existing.data:
                    workflows.update_definition(existing.id, wanted)
                stored = workflows.get_render_code(existing.id)
                if stored is None or (stored.data or {}).get("component_code") != render_code:
                    workflows.save_render_code(existing.id, render_code)
                return existing.id
            definition = workflows.create_definition(
                name,
                description,
                kind="page",
                statuses=[],
                templateType=key,
                config=config,
                pipeline_sources=sources,
                opportunity_ids=[],
            )
            workflows.update_definition(definition.id, {**definition.data, "system": key})
            workflows.save_render_code(definition.id, render_code)
            return definition.id
    finally:
        workflows.close()


def ensure_project_dashboard(user, project: HQProject) -> int:
    """The project's overview page (and its pipeline): forms per worker over the project's stored forms."""
    pipeline = save_pipeline(
        user, project, name=DASHBOARD_PIPELINE_NAME, store_kind="forms", schema=dashboard_pipeline_schema()
    )
    return ensure_system_page(
        user,
        project,
        key=DASHBOARD_SYSTEM_KEY,
        name=DASHBOARD_NAME,
        description="Forms per worker over this CommCare project.",
        render_code=DASHBOARD_RENDER_CODE,
        sources=[{"pipeline_id": pipeline.id, "alias": "workers"}],
    )


#: A campaign CommCare ran, against its plan: children reached per health centre and cycle (``campaign_coverage``).
COVERAGE_SYSTEM_KEY = "commcare_campaign_coverage"
COVERAGE_NAME = "Campaign coverage"
COVERAGE_RENDER_CODE = (Path(__file__).with_name("campaign_coverage.jsx")).read_text()
#: The code each page labs maintains draws with, by its ``system`` marker. Opening such a page brings a saved copy
#: up to this, so a fix reaches every project's page with the deploy that ships it (``load_page``).
SYSTEM_RENDER_CODE = {DASHBOARD_SYSTEM_KEY: DASHBOARD_RENDER_CODE, COVERAGE_SYSTEM_KEY: COVERAGE_RENDER_CODE}


def ensure_campaign_coverage_page(
    user, project: HQProject, params: dict | None = None, *, name: str = COVERAGE_NAME
) -> int:
    """The project's campaign coverage page: reported coverage per health district, health centre and cycle."""
    sources = [
        computed.clean({"computed": "campaign_coverage", "alias": "coverage", "params": params or {}}),
        computed.clean({"computed": "campaign_reach", "alias": "reach", "params": params or {}}),
    ]
    return ensure_system_page(
        user,
        project,
        key=COVERAGE_SYSTEM_KEY,
        name=name,
        description="Children given the dose against each health centre's plan, by cycle.",
        render_code=COVERAGE_RENDER_CODE,
        sources=sources,
    )


def _source_alias(source: dict) -> str:
    return source.get("alias") or f"pipeline_{source.get('pipeline_id')}"


def _pipeline_entry(user, project: HQProject, source: dict, window=None) -> dict:
    """One ``pipelines`` entry for a source naming a saved pipeline of this project."""
    from connect_labs.hqdata.pipelines import PipelineProblem, config_for, pipeline_rows
    from connect_labs.hqdata.stores import StoreUnavailable
    from connect_labs.workflow.pipeline_reads import _alias_metadata

    scope = hq_scope_id(project.pk)
    pipeline_id = source.get("pipeline_id")
    record = find_pipeline(user, project, pipeline_id=pipeline_id)
    if record is None:
        error = f"Pipeline {pipeline_id!r} is not in this project."
        return {
            "rows": [],
            "metadata": {
                "pipeline_id": pipeline_id,
                "pipeline_name": None,
                "row_count": 0,
                "opportunity_ids": [scope],
                "per_opp": {str(scope): {"row_count": 0, "from_cache": False, "error": error}},
            },
        }
    error = None
    rows: list[dict] = []
    try:
        rows = pipeline_rows(user, project, record, window=window)
    except (PipelineProblem, StoreUnavailable) as exc:
        error = str(exc)
    per_opp = {str(scope): {"row_count": len(rows), "from_cache": False, **({"error": error} if error else {})}}
    try:
        metadata = _alias_metadata(
            pipeline_id=record.id,
            name=record.name,
            rows=rows,
            opp_ids=[scope],
            per_opp=per_opp,
            config=config_for(record.schema, record.id),
        )
    except PipelineProblem as exc:
        # One source that cannot run shows its own error; it never takes the page's other sources down with it.
        per_opp[str(scope)]["error"] = per_opp[str(scope)].get("error") or str(exc)
        metadata = {
            "pipeline_id": record.id,
            "pipeline_name": record.name,
            "row_count": len(rows),
            "opportunity_ids": [scope],
            "per_opp": per_opp,
        }
    return {"rows": rows, "metadata": metadata}


def read_project_pipeline_data(user, project: HQProject, definition_id: int) -> dict:
    """The ``pipelines`` prop of one of this project's workflows: ``{alias: {"rows", "metadata"}}``.

    Read through the engine's own data access (``get_pipeline_data``), as the snapshot of a saved run is
    (``get_cached_pipeline_data``): the two share ``read_sources`` below, so a page and its saved runs
    cannot read differently.
    """
    dao = workflow_dao(user, project)
    try:
        return dao.get_pipeline_data(definition_id, dao.opportunity_id)
    finally:
        dao.close()


def read_sources(user, project: HQProject, definition, *, aliases=None, window=None) -> dict:
    """``{alias: {"rows", "metadata"}}`` for a workflow's sources: each ``{"pipeline_id", "alias"}`` names a
    pipeline saved in this project (what the ``commcare_pipeline_*`` tools manage), or ``{"computed", "alias",
    "params"}``: a table a report computes (``hqdata.computed``). Computed inline from the
    project's stored rows (they are labs' own, so there is no download to wait on). Every read passes the
    project gate again, inside the pipeline, as this member.

    ``aliases`` limits the read to those sources; ``window`` (``(start, end)``, half-open) limits a
    ``period_scoped`` pipeline to that span (see ``pipelines.pipeline_rows``). Called by the workflow data
    access for a project scope; read pages through ``read_project_pipeline_data``.
    """
    out: dict[str, dict] = {}
    waiting: list = []
    for source in definition.pipeline_sources or []:
        if not isinstance(source, dict):
            continue
        alias = _source_alias(source)
        if aliases is not None and alias not in aliases:
            continue
        if source.get("computed"):
            try:
                out[alias] = computed.read(user, project, source)
            except computed.ComputedWarming as warming:
                # Keep going: every slow source is started at once, not one after another.
                waiting.append((computed.label(source), warming))
        elif source.get("indicators"):
            from connect_labs.hqdata.indicators import indicator_entry

            out[alias] = indicator_entry(user, project, definition, source)
        elif source.get("pipeline_id") is not None:
            try:
                out[alias] = _pipeline_entry(user, project, source, window)
            except computed.ComputedWarming as warming:  # a big first read, carried in the background
                waiting.append((f"Pipeline {alias}", warming))
    if waiting:
        raise computed.merge_warming(waiting)
    return out


# -- authoring a project's pages ---------------------------------------------------------------------

#: The runner flags a page may set. Anything else (``sandbox``, agent sharing...) is not an author's to choose.
PAGE_CONFIG_FLAGS = frozenset({"showFilters", "showSummaryCards", "renderWhileLoading"})
MAX_PAGE_SOURCES = 20
MAX_RENDER_CODE_BYTES = 300_000
_ALIAS = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,40}$")


class PageProblem(ValueError):
    """What is wrong with a page being made or changed, written for the person (or AI) who sent it."""


class PageNotFound(LookupError):
    """No such page in this project. Its own type so a stray KeyError is never mistaken for it."""


def clean_sources(user, project: HQProject, sources) -> list[dict]:
    """``[{"pipeline_id", "alias"}]`` for pipelines saved in THIS project, or ``PageProblem``.

    A source names a saved ``commcare_pipeline_*`` pipeline by id and the alias the page reads it under
    (``pipelines.<alias>.rows``), a computed table (``computed``), or indicators computed from the page's own
    pipelines by a semantic registry (``indicators``). Nothing else is accepted, so a page cannot point at another
    project's pipeline, a Connect source, or anything the engine would fetch on its own.
    """
    if sources is None:
        return []
    if not isinstance(sources, list) or len(sources) > MAX_PAGE_SOURCES:
        raise PageProblem(f"pipeline_sources is a list of at most {MAX_PAGE_SOURCES} entries.")
    from connect_labs.hqdata.indicators import IndicatorProblem, clean_indicator_source

    out, seen = [], set()
    for entry in sources:
        if isinstance(entry, dict) and ("computed" in entry or "indicators" in entry):
            try:
                entry = computed.clean(entry) if "computed" in entry else clean_indicator_source(entry)
            except (computed.ComputedProblem, IndicatorProblem) as exc:
                raise PageProblem(str(exc)) from exc
            alias = entry["alias"]
            if not isinstance(alias, str) or not _ALIAS.match(alias):
                raise PageProblem("alias starts with a letter and is letters, digits and underscores (at most 41).")
            if alias in seen:
                raise PageProblem(f"alias {alias!r} is used twice.")
            seen.add(alias)
            out.append(entry)
            continue
        if not isinstance(entry, dict) or set(entry) - {"pipeline_id", "alias"}:
            raise PageProblem(
                'Each source is {"pipeline_id": <id>, "alias": "<name>"}, '
                '{"computed": "<name>", "alias": "<name>", "params": {...}} or '
                '{"indicators": {"registry_id": <id>}, "alias": "<name>", "scopes": [...]}, and nothing else.'
            )
        pipeline_id, alias = entry.get("pipeline_id"), entry.get("alias")
        if not isinstance(pipeline_id, int) or isinstance(pipeline_id, bool):
            raise PageProblem("pipeline_id must be the id of a pipeline saved in this project.")
        if not isinstance(alias, str) or not _ALIAS.match(alias):
            raise PageProblem("alias starts with a letter and is letters, digits and underscores (at most 41).")
        if alias in seen:
            raise PageProblem(f"alias {alias!r} is used twice.")
        if find_pipeline(user, project, pipeline_id=pipeline_id) is None:
            raise PageProblem(f"Pipeline {pipeline_id} is not saved in this project.")
        seen.add(alias)
        out.append({"pipeline_id": pipeline_id, "alias": alias})
    return out


def clean_config(config) -> dict:
    if config is None:
        return {"showFilters": False, "showSummaryCards": False}
    if not isinstance(config, dict):
        raise PageProblem("config is an object.")
    unknown = sorted(set(config) - PAGE_CONFIG_FLAGS)
    if unknown or not all(isinstance(v, bool) for v in config.values()):
        raise PageProblem(
            f"config takes only true/false for {sorted(PAGE_CONFIG_FLAGS)}; not {unknown or 'non-booleans'}."
        )
    return dict(config)


def _check_render_code(render_code) -> str:
    from connect_labs.workflow.render_code_lint import render_code_problem

    if not isinstance(render_code, str):
        raise PageProblem("render_code is the JSX text of a function WorkflowUI({...}).")
    try:
        size = len(render_code.encode("utf-8"))
    except UnicodeEncodeError:
        raise PageProblem("render_code is not valid text.") from None
    if size > MAX_RENDER_CODE_BYTES:
        raise PageProblem("render_code is too large.")
    problem = render_code_problem(render_code)
    if problem:
        raise PageProblem(problem)
    try:
        parse_screen_block(render_code)
    except BlockError as exc:
        raise PageProblem(f"The labs-screen block at the top of the code isn't right: {exc.message}.") from exc
    return render_code


def _check_app(project: HQProject, app_id) -> str:
    """The CommCare app a page's screen uses: one of this project's, with a released build. "" is none."""
    if app_id == "":
        return ""
    if not isinstance(app_id, str) or not _APP_ID.match(app_id):
        raise PageProblem("commcare_app_id is the app's id: the long code in its address on CommCare HQ.")
    if project.hq_host != hq_host():
        raise PageProblem(f"This project is on {project.hq_host}, which labs can't use a custom screen with.")
    try:
        builds.released(hq_base_url(), project.domain, app_id)
    except HQError as exc:
        if exc.code == NO_RELEASED_BUILD:
            raise PageProblem(f"The project {project.domain} has no app {app_id} with a released build.") from exc
        raise PageProblem(str(exc)) from exc
    return app_id


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40] or "page"


def create_page(
    user,
    project: HQProject,
    *,
    name,
    description="",
    render_code=None,
    pipeline_sources=None,
    config=None,
    commcare_app_id=None,
):
    """Make a page over this project for a member. Always the page kind: sandboxed, no runs, and read-only but for
    a custom screen's forms. ``commcare_app_id``: the app such a screen uses."""
    name = (name or "").strip() if isinstance(name, str) else ""
    if not name or len(name) > 200:
        raise PageProblem("A page needs a name (at most 200 characters).")
    sources, flags = clean_sources(user, project, pipeline_sources), clean_config(config)
    code = _check_render_code(render_code) if render_code is not None else None
    app = _check_app(project, commcare_app_id) if commcare_app_id is not None else ""
    dao = workflow_dao(user, project)
    try:
        with transaction.atomic():
            definition = dao.create_definition(
                name,
                str(description or "")[:2000],
                kind="page",
                page={"slug": _slug(name)},
                statuses=[],
                config=flags,
                pipeline_sources=sources,
                opportunity_ids=[],
            )
            uses = {"commcare_app_id": app} if app else {}
            dao.update_definition(definition.id, {**definition.data, "created_by": user.pk, **uses})
            if code is not None:
                dao.save_render_code(definition.id, code)
            return definition
    finally:
        dao.close()


#: What `update_page` can change.
PAGE_FIELDS = frozenset({"name", "description", "render_code", "pipeline_sources", "config", "commcare_app_id"})


def update_page(user, project: HQProject, workflow_id: int, **changes):
    """Change a page's name, description, pipeline sources, flags, CommCare app or render code. ``None`` leaves a
    field alone; an empty ``commcare_app_id`` takes the app away.

    Serialised per page and re-read under the lock, so two people changing different fields of one page both
    land. ``config`` is merged onto what the page has, not substituted for it.
    """
    from django.db import connection

    unknown = sorted(set(changes) - PAGE_FIELDS)
    if unknown:
        raise PageProblem(f"Cannot change {unknown}.")
    if load_page(user, project, workflow_id) is None:
        raise PageNotFound("No such page in this project.")
    # Validate everything before touching anything.
    name = None
    if changes.get("name") is not None:
        name = changes["name"].strip() if isinstance(changes["name"], str) else ""
        if not name or len(name) > 200:
            raise PageProblem("A page needs a name (at most 200 characters).")
    sources = (
        clean_sources(user, project, changes["pipeline_sources"])
        if changes.get("pipeline_sources") is not None
        else None
    )
    flags = clean_config(changes["config"]) if changes.get("config") is not None else None
    code = _check_render_code(changes["render_code"]) if changes.get("render_code") is not None else None
    app = _check_app(project, changes["commcare_app_id"]) if changes.get("commcare_app_id") is not None else None
    dao = workflow_dao(user, project)
    try:
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_xact_lock(%s, %s)", [74_002, int(workflow_id)])
            definition = dao.get_definition(int(workflow_id))
            if definition is None:
                raise PageNotFound("No such page in this project.")
            data = dict(definition.data)
            if data.get("system"):
                raise PageProblem(
                    "The project overview is kept up to date by labs. Make a page of your own to change it."
                )
            if name is not None:
                data["name"] = name
            if changes.get("description") is not None:
                data["description"] = str(changes["description"])[:2000]
            if sources is not None:
                data["pipeline_sources"] = sources
            if flags is not None:
                data["config"] = {**(data.get("config") or {}), **flags}
            if app is not None:
                data["commcare_app_id"] = app
            dao.update_definition(definition.id, data)
            if code is not None:
                from connect_labs.workflow.render_code_versions import author_of

                dao.save_render_code(definition.id, code, author=author_of(user), source="page")
    finally:
        dao.close()
    return int(workflow_id)


def delete_page(user, project: HQProject, workflow_id: int, *, is_admin: bool) -> None:
    """Delete a page: its author or a project admin. A backup of its definition and code is kept first."""
    loaded = load_page(user, project, workflow_id)
    if loaded is None:
        raise PageNotFound("No such page in this project.")
    definition, _ = loaded
    author = (definition.data or {}).get("created_by")
    if not is_admin and author != user.pk:
        raise PermissionError("Only the page's author or a project admin can delete it.")
    dao = workflow_dao(user, project)
    try:
        dao.delete_definition(definition.id)
    finally:
        dao.close()


# -- saved runs: a page's data, frozen --------------------------------------------------------------------

#: What one saved run may weigh. A project's rows are labs' own, so this is a guard against a page over a huge pipeline
#: filling the database with copies, not a download limit.
MAX_SNAPSHOT_BYTES = 12_000_000


class RunNotFound(PageNotFound):
    """No such saved run of this page in this project."""


def _run_summary(run) -> dict:
    snapshot = run.snapshot or {}
    pipelines = snapshot.get("pipelines") or {}
    return {
        "id": run.id,
        "name": run.name,
        "status": run.status,
        "period_start": run.period_start,
        "period_end": run.period_end,
        "captured_at": snapshot.get("captured_at"),
        "completed_at": run.completed_at,
        "rows": {alias: len((entry or {}).get("rows") or []) for alias, entry in pipelines.items()},
    }


def _snapshot_of(dao, run) -> dict:
    """The page's data as the engine's snapshot builder freezes it for ``run``. Refuses to freeze a page whose
    data did not load, or one that is too large."""
    from connect_labs.workflow.snapshot_runtime import SnapshotBuildError, build_snapshot_for_run

    try:
        payload = build_snapshot_for_run(dao, run)["payload"]
    except computed.ComputedWarming as exc:
        raise PageProblem(f"{exc.message} Save the run again in a few minutes.") from exc
    except SnapshotBuildError as exc:
        if exc.code == "too_large":
            raise PageProblem(
                "This page's data is too large to save as a run. Narrow its pipelines (one app, form or case type)."
            ) from exc
        raise PageProblem(exc.message) from exc
    data = payload.get("pipelines") or {}
    if not data:
        raise PageProblem("This page reads no pipelines, so there is nothing to save.")
    for alias, entry in data.items():
        errors = [
            m.get("error") for m in ((entry.get("metadata") or {}).get("per_opp") or {}).values() if m.get("error")
        ]
        if errors:
            raise PageProblem(f"The {alias!r} pipeline did not load ({errors[0]}), so the run was not saved.")
    if len(json.dumps(payload, default=str)) > MAX_SNAPSHOT_BYTES:
        raise PageProblem(
            "This page's data is too large to save as a run. Narrow its pipelines (one app, form or case type)."
        )
    return payload


def save_run(user, project: HQProject, workflow_id: int, *, period_start=None, period_end=None, name="") -> dict:
    """Freeze the page's data now as a saved run (the engine's run record, completed), for a verified member.

    The same ``pipelines.<alias>.rows`` the page draws live are what the run keeps, so the page's own render code
    draws a saved run unchanged. The period is the span the run is about (default: today).
    """
    if load_page(user, project, workflow_id) is None:
        raise PageNotFound("No such page in this project.")
    today = date.today().isoformat()
    for label, value in (("period_start", period_start), ("period_end", period_end)):
        if value is not None:
            try:
                date.fromisoformat(str(value))
            except ValueError:
                raise PageProblem(f"{label} is a date like 2026-11-30.") from None
    dao = workflow_dao(user, project)
    try:
        run = dao.create_run(
            int(workflow_id),
            opportunity_id=hq_scope_id(project.pk),
            period_start=str(period_start or today),
            period_end=str(period_end or today),
            initial_state={"created_by": user.pk},
        )
        if name:
            run = dao.rename_run(run.id, str(name)[:200], run) or run
        try:
            snapshot = _snapshot_of(dao, run)
        except Exception:
            dao.delete_run(run.id, delete_linked=False)  # nothing was frozen: do not leave an empty run behind
            raise
        snapshot["captured_at"] = datetime.now(timezone.utc).isoformat()
        snapshot["period"] = {"start": period_start or today, "end": period_end or today}
        done = dao.complete_run(run.id, snapshot, run)
        if done is None:
            raise PageProblem("The run could not be completed.")
        return _run_summary(done)
    finally:
        dao.close()


def list_runs(user, project: HQProject, workflow_id: int) -> list[dict]:
    """A page's saved runs, newest first, without their data."""
    if load_page(user, project, workflow_id) is None:
        raise PageNotFound("No such page in this project.")
    dao = workflow_dao(user, project)
    try:
        runs = [r for r in dao.list_runs(int(workflow_id)) if r.definition_id == int(workflow_id)]
    finally:
        dao.close()
    return sorted((_run_summary(r) for r in runs), key=lambda r: r["id"], reverse=True)


def get_run(user, project: HQProject, workflow_id: int, run_id: int):
    """One saved run (record, snapshot included) of this page, or ``RunNotFound``."""
    if load_page(user, project, workflow_id) is None:
        raise PageNotFound("No such page in this project.")
    dao = workflow_dao(user, project)
    try:
        run = dao.get_run(int(run_id))
    finally:
        dao.close()
    if run is None or run.definition_id != int(workflow_id):
        raise RunNotFound("No such saved run of this page.")
    return run


def delete_run(user, project: HQProject, workflow_id: int, run_id: int, *, is_admin: bool) -> None:
    """Delete a saved run: its author or a project admin."""
    run = get_run(user, project, workflow_id, run_id)
    author = ((run.data or {}).get("state") or {}).get("created_by")
    if not is_admin and author != user.pk:
        raise PermissionError("Only the run's author or a project admin can delete it.")
    dao = workflow_dao(user, project)
    try:
        dao.delete_run(int(run_id), delete_linked=False)
    finally:
        dao.close()
