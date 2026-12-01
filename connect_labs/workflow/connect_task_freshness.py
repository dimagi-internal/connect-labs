"""Show a Connect task a workflow action just created, on the next read, not an hour later.

A ``create_connect_task`` action assigns tasks in Connect. A render reads them back
through a pipeline over Connect's ``assigned_tasks`` export (``actions.queryPipelineRows``),
which is answered only from the pipeline cache (``pipeline_query.cached_queryset``), so the
new task stayed out of the report until that cache expired (``PIPELINE_CACHE_TTL_HOURS``).

After an execution creates at least one task, this drops, for each opportunity a task was
created in, the cache of every pipeline of the action's workflow whose source is that
export. The next query finds it cold, answers 202 "warming", and the render client polls
(``pollWhileWarming``) while a fill fetches the export again.

Scoped on purpose, so it can never wipe a big visits cache:
* only pipelines whose ``data_source`` is ``connect_export`` with endpoint ``assigned_tasks``;
* only rows keyed to that pipeline's own id, in that opportunity (a ``connect_export``
  source keeps a per-pipeline raw slot, never the shared user_visits slot);
* the finished-fill outcome of that pipeline is dropped too: left in place, the next cold
  read would take it as "a fill ran and stored nothing" and answer zero rows.
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

ASSIGNED_TASKS_ENDPOINT = "assigned_tasks"


def opportunities_with_new_tasks(execution) -> set[int]:
    """The opportunities this execution created a Connect task in (``connect_task_id`` recorded)."""
    from connect_labs.workflow.agent_sharing import split_worker_key

    opps: set[int] = set()
    for key, result in (execution.results or {}).items():
        if (result or {}).get("status") == "ok" and (result or {}).get("connect_task_id"):
            opp, _ = split_worker_key(key)
            if opp:
                opps.add(int(opp))
    return opps


def is_assigned_tasks_source(config) -> bool:
    source = getattr(config, "data_source", None)
    return (
        getattr(source, "type", None) == "connect_export"
        and getattr(source, "endpoint", None) == ASSIGNED_TASKS_ENDPOINT
    )


def assigned_tasks_pipelines(execution, connect_token: str) -> list:
    """``[(pipeline_id, config)]`` of the execution's workflow that read the assigned_tasks export.

    Read as the person, in the scope the action ran in, the way the pipeline-query view
    resolves a source (``views._resolve_pipeline_rows_pipeline``).
    """
    from connect_labs.workflow.data_access import PipelineDataAccess, WorkflowDataAccess

    scope = (
        {"opportunity_id": execution.opportunity_id}
        if execution.opportunity_id
        else {"program_id": execution.program_id}
    )
    with WorkflowDataAccess(user=execution.user, access_token=connect_token, **scope) as wda:
        definition = wda.get_definition(execution.definition_id)
    if not definition:
        return []
    sources = [s for s in (definition.pipeline_sources or []) if s.get("pipeline_id")]
    if not sources:
        return []
    found = []
    with PipelineDataAccess(user=execution.user, access_token=connect_token, **scope) as pda:
        pda.use_sources(definition.pipeline_sources)
        for source in sources:
            pipeline_id = int(source["pipeline_id"])
            pdef = pda.get_definition(pipeline_id)
            if not pdef or not pdef.schema:
                continue
            config = pda._schema_to_config(pdef.schema, pipeline_id)
            if is_assigned_tasks_source(config):
                found.append((pipeline_id, config))
    return found


def expire_pipeline_cache(opportunity_id: int, pipeline_id: int, config) -> dict:
    """Drop one assigned_tasks pipeline's cached rows in one opportunity. Refuses any other source."""
    from django.core.cache import cache

    from connect_labs.labs.analysis.backends.sql.cache import SQLCacheManager
    from connect_labs.labs.analysis.backends.sql.models import (
        ComputedEntityCache,
        ComputedFLWCache,
        ComputedVisitCache,
        RawVisitCache,
        StageState,
    )
    from connect_labs.labs.analysis.config import USER_VISITS_RAW_SLOT, raw_cache_slot
    from connect_labs.labs.analysis.utils import get_config_hash
    from connect_labs.workflow.pipeline_reads import pipeline_rows_slot

    if not is_assigned_tasks_source(config):
        raise ValueError("only an assigned_tasks pipeline's cache is expired here")
    pipeline_id = int(pipeline_id)
    slot = raw_cache_slot(pipeline_id, config.data_source.type, config.data_source)
    if slot is None or slot == USER_VISITS_RAW_SLOT or slot != pipeline_id:
        raise ValueError(f"pipeline {pipeline_id} does not own its raw slot ({slot}); not expiring")

    scoped = {"opportunity_id": opportunity_id, "pipeline_id": pipeline_id}
    deleted = {
        "raw": RawVisitCache.objects.filter(**scoped).delete()[0],
        "computed_visit": ComputedVisitCache.objects.filter(**scoped).delete()[0],
        "computed_flw": ComputedFLWCache.objects.filter(**scoped).delete()[0],
        "computed_entity": ComputedEntityCache.objects.filter(**scoped).delete()[0],
    }
    StageState.objects.filter(**scoped).delete()
    # An empty assigned_tasks result is recorded as a marker (EMPTY_IS_AN_ANSWER_SOURCES).
    SQLCacheManager._clear_empty_marker_for(opportunity_id, get_config_hash(config))
    # A fill's outcome lives 10 minutes; taken by the next cold read it means "no rows".
    cache.delete(pipeline_rows_slot(config, opportunity_id).outcome_key)
    logger.info("[connect-task-freshness] opp %s pipeline %s expired: %s", opportunity_id, pipeline_id, deleted)
    return deleted


def refresh_after_new_tasks(execution, connect_token: str) -> list[tuple[int, int]]:
    """Expire the assigned_tasks caches a ``create_connect_task`` execution made stale.

    Returns ``[(opportunity_id, pipeline_id)]`` expired. Never raises: the tasks are made
    whatever happens here, and the cache still expires on its own clock.
    """
    try:
        opps = opportunities_with_new_tasks(execution)
        if not opps:
            return []
        expired = []
        for pipeline_id, config in assigned_tasks_pipelines(execution, connect_token):
            for opp in sorted(opps):
                expire_pipeline_cache(opp, pipeline_id, config)
                expired.append((opp, pipeline_id))
        return expired
    except Exception:  # noqa: BLE001 -- a stale report for an hour is the worst case
        logger.warning("[connect-task-freshness] execution %s: could not expire caches", execution.pk, exc_info=True)
        return []
