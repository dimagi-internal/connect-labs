"""Build a run's snapshot: ONE function behind completion and preview, web and MCP.

The build step -- resolve the definition and its contract, work out the opportunity
scope, read the cached pipelines, gather workers, hand everything to the contract's
builder -- existed twice: once in `views.complete_run_api` and once in the MCP tool
`workflow_save_snapshot`, the second annotated "mirrors the canonical run-completion
endpoint". Mirrors drift. When the MCP path gained `program_id` and `access_token`
in its builder context, the web path did not; when the web path gained `run_id`,
the MCP path did not.

It now exists once, and it is also what a LIVE run renders from. The dashboard
render used to carry its own JavaScript implementation of grading, pooling and the
monthly trend for in-progress runs, with the Python builder used only for saved
ones -- and every saved-run defect the KMC dashboard has had was those two copies
disagreeing about a shape. `preview` builds the payload without persisting it, so a
live run fetches exactly what completing it would store and the render is a view
over one shape.
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)


class SnapshotBuildError(Exception):
    """A snapshot could not be built.

    `code` is stable so each caller can map it onto its own error shape (an HTTP
    status, an MCP error class); `message` is reportable as-is. `contract` rides
    along for the contract-resolution codes so a caller can say WHICH template or
    manifest was at fault, and `missing` for `not_staged`.

    codes: no_definition_id, definition_not_found, no_contract, unknown_template,
           template_not_saved_runs, no_opportunity, cache_miss, pipeline_not_readable,
           not_staged, too_large, non_dict
    """

    def __init__(self, code: str, message: str, *, contract: dict | None = None, missing: list | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.contract = contract
        self.missing = missing


def contract_error_message(contract: dict) -> str:
    """The reportable reason a definition has no usable completion contract."""
    if contract.get("error") == "unknown_template":
        return f"Unknown template: {contract.get('template_key')}"
    if contract.get("error") == "template_not_saved_runs":
        return (
            f"Template {contract.get('template_key')!r} does not declare supports_saved_runs=True; "
            "this template's runs cannot be marked complete. To opt this workflow in anyway, set "
            "snapshot_inputs on its definition."
        )
    return (
        "Workflow has no snapshot_inputs manifest, no template_type, and its name does not match "
        "a known template; cannot resolve a completion contract. Set snapshot_inputs on the "
        "workflow definition (e.g. via the workflow_update_definition MCP tool) to declare what "
        "the snapshot should capture -- or set config.templateType to the key of the template "
        "this workflow was built from."
    )


def _keeps_run_state_only(contract: dict, definition) -> bool:
    """Whether completing a run of this workflow reads nothing per opportunity: a manifest (no hook, no
    builder) that says it captures no workers and no supply, and has no pipeline to capture."""
    inputs = contract.get("snapshot_inputs")
    if contract["source"] == "template_hook" or not isinstance(inputs, dict):
        return False
    no_pipelines = inputs.get("pipelines") == [] or (
        inputs.get("pipelines") is None and not getattr(definition, "pipeline_sources", None)
    )
    return (
        no_pipelines and inputs.get("workers", True) is False and not (inputs.get("builder") or inputs.get("supply"))
    )


def build_snapshot_for_run(
    data_access,
    run,
    *,
    requested_opportunity_id: int | None = None,
    request=None,
    program_id: int | None = None,
    memo: dict | None = None,
) -> dict[str, Any]:
    """Build -- and do NOT persist -- the snapshot that completing `run` would store.

    Returns ``{"payload", "contract", "definition", "opportunity_id", "opportunity_ids"}``.
    Raises `SnapshotBuildError` with a stable code for every way this can fail.

    Pipelines come from the processed cache the runner page populated -- never
    re-executed here. A snapshot freezes what was reviewed; re-running pipelines in
    this request both captured the wrong data and turned the button into a
    multi-minute batch job (102k visits, an OOM-killed worker). Only the aliases the
    contract captures are read; hook contracts get all of them.
    """
    from connect_labs.workflow.data_access import PipelineCacheMiss, PipelineNotReadable, in_project_scope
    from connect_labs.workflow.templates import (
        SnapshotStateNotStagedError,
        SnapshotTooLargeError,
        build_snapshot_for_contract,
        resolve_snapshot_contract,
        resolve_snapshot_opp_scope,
    )

    definition_id = run.data.get("definition_id")
    if not definition_id:
        raise SnapshotBuildError("no_definition_id", f"run {run.id} has no definition_id")

    # `memo` is one batch's shared reads (history_rebuild): everything here that does
    # not depend on the run's period is loaded once per batch instead of once per
    # period. None -- every other caller -- reads fresh, exactly as before.
    def _once(key, load):
        if memo is None:
            return load()
        if key not in memo:
            memo[key] = load()
        return memo[key]

    definition = _once(("definition", definition_id), lambda: data_access.get_definition(definition_id))
    if definition is None:
        raise SnapshotBuildError("definition_not_found", f"workflow definition {definition_id} not found")

    contract = resolve_snapshot_contract(definition)
    if (
        not contract["ok"]
        and in_project_scope(data_access)
        and contract["error"] in ("no_contract", "unknown_template")
    ):
        # A page over a CommCare project has no registered template (the overview names one that is not in
        # the registry): by default it freezes every pipeline it reads and nothing else (no workers, no run
        # state). A page that declares `snapshot_inputs` keeps its own.
        contract = {
            "ok": True,
            "source": "definition",
            "template_key": None,
            "snapshot_inputs": {"pipelines": None, "workers": False, "state_keys": []},
            "recovered_template_key": False,
        }
    if not contract["ok"]:
        raise SnapshotBuildError(contract["error"], contract_error_message(contract), contract=contract)

    # A program-owned multi-opp definition has neither a run-level nor a
    # definition-level opportunity_id -- its opps are in opportunity_ids -- so
    # resolving only the singular fields made such a run impossible to conclude
    # (#1182).
    opportunity_id, effective_opp_ids = resolve_snapshot_opp_scope(run, definition, requested_opportunity_id)
    # A programme's own run may name no opportunity at all: it completes when its workflow reads none.
    state_only = not opportunity_id and _keeps_run_state_only(contract, definition)
    if not opportunity_id and not state_only:
        raise SnapshotBuildError(
            "no_opportunity",
            f"run {run.id} has no opportunity: neither the run, the definition, nor its "
            "opportunity_ids name one, so there is nothing to snapshot against. Set opportunity_ids on the "
            "workflow definition or, if the run keeps only its own state, declare that with "
            'snapshot_inputs {"pipelines": [], "workers": false}',
            contract=contract,
        )

    contract_inputs = contract.get("snapshot_inputs")
    aliases = None if contract["source"] == "template_hook" else (contract_inputs or {}).get("pipelines")
    if aliases == [] or state_only:
        pipelines: dict = {}
    else:
        try:
            pipeline_kwargs = dict(
                aliases=aliases,
                # Period-scope opted-in pipelines to the run's window so each saved
                # run freezes its own period, not the all-time aggregate (ace#764).
                period_start=run.period_start,
                period_end=run.period_end,
            )
            if memo is not None:
                pipeline_kwargs["memo"] = memo
            pipelines = data_access.get_cached_pipeline_data(definition_id, opportunity_id, **pipeline_kwargs)
        except PipelineCacheMiss as e:
            raise SnapshotBuildError(
                "cache_miss",
                f"no cached data for pipeline {e.pipeline_name or e.alias!r} (opp {e.opportunity_id}); "
                "load the workflow's pipeline data first (open the run page, or run the pipelines), "
                "then retry",
                contract=contract,
            ) from e
        except PipelineNotReadable as e:
            raise SnapshotBuildError("pipeline_not_readable", str(e), contract=contract) from e

    workers: list[dict] = []
    # A CommCare project has no Connect workers: its scope id is not an opportunity.
    for oid in [] if in_project_scope(data_access) else effective_opp_ids:
        try:
            for w in _once(("workers", oid), lambda oid=oid: list(data_access.get_workers(oid) or [])):
                workers.append({**w, "opportunity_id": oid})
        except Exception:  # noqa: BLE001 -- an opp the user cannot enumerate must not block the rest
            logger.exception("Failed to load workers for opp %s", oid)

    # Supply sources the manifest names (`snapshot_inputs.supply`: aliases), loaded as the
    # viewer AS OF the run's period end so a saved week freezes that week's stock. Needs the
    # web request (the viewer's access): an MCP completion has none and freezes no supply.
    supply_aliases = (contract_inputs or {}).get("supply") or []
    supply = {}
    if supply_aliases and request is not None:
        from connect_labs.workflow import supply_sources

        supply = supply_sources.load(
            request, definition, opportunity_ids=effective_opp_ids, as_of=run.period_end, aliases=supply_aliases
        )
    elif supply_aliases:
        logger.warning("run %s: snapshot_inputs.supply needs a web request; no supply frozen", run.id)

    try:
        payload = build_snapshot_for_contract(
            contract,
            pipelines=pipelines,
            supply=supply,
            state=run.data.get("state", {}),
            opportunity_id=opportunity_id,
            workers=workers,
            opportunity_ids=effective_opp_ids,
            # The full context contract, on BOTH paths. A builder that constructs
            # its own data access needs `access_token` and `program_id` where there
            # is no `request` (MCP), and `request` where there is (web); a gate hook
            # may read the run's audit sessions by `run_id`. Templates that use none
            # of these absorb them via **_.
            definition_id=definition_id,
            request=request,
            access_token=getattr(data_access, "access_token", None),
            program_id=program_id,
            run_id=run.id,
            # The run's own window. A builder that evaluates AS OF a date reads
            # `period_end`; without it a weekly run saved on Tuesday computed
            # "as of Tuesday" and called it last week's figures.
            period_start=run.period_start,
            period_end=run.period_end,
            # A batch's shared reads (semantic_snapshot reuses the registry and the
            # evaluation inputs). Builders that take no memo absorb it via **_.
            **({"memo": memo} if memo is not None else {}),
        )
    except SnapshotStateNotStagedError as e:
        # The run stays in_progress, which is the whole point: an empty snapshot
        # on a completed run is unrecoverable, an un-completed run is not.
        raise SnapshotBuildError("not_staged", str(e), contract=contract, missing=list(e.missing)) from e
    except SnapshotTooLargeError as e:
        raise SnapshotBuildError("too_large", str(e), contract=contract) from e
    if not isinstance(payload, dict):
        raise SnapshotBuildError("non_dict", "snapshot builder returned non-dict", contract=contract)

    return {
        "payload": payload,
        "contract": contract,
        "definition": definition,
        "opportunity_id": opportunity_id,
        "opportunity_ids": effective_opp_ids,
    }


def cache_state(opportunity_ids) -> dict[str, Any]:
    """Whether the visit cache behind a build was cold or partial.

    Two lies the numbers cannot tell you about themselves. COLD: every count is
    zero, which reads as a programme with no babies. PARTIAL is worse and was
    silent -- the total is a real number computed over only the opportunities
    that happen to be cached, entirely credible and understated. A live preview
    carries this beside the payload so the render can say so.
    """
    from django.utils import timezone as dj_timezone

    from connect_labs.labs.analysis.backends.sql.models import RawVisitCache
    from connect_labs.labs.analysis.config import CONNECT_FEED_RAW_SLOT, USER_VISITS_RAW_SLOT

    requested = [int(o) for o in (opportunity_ids or [])]
    now = dj_timezone.now()
    # The VISITS slot only. An opportunity also caches its other sources' rows --
    # CommCare HQ registration or checklist forms, each in its own slot -- and
    # counting those read an opportunity whose visits were cold as cached.
    #
    # One EXISTS per opportunity, never a fetch of the matching rows. The question is
    # "is there at least one", and the rows are every cached visit: reading them was
    # ~228k rows a call (152k for MBW alone), run on every poll of a live preview while
    # its fill wrote to the same table, and it paged labs-jj-alb-latency-high (#3523).
    present = {
        o
        for o in set(requested)
        if RawVisitCache.objects.filter(
            opportunity_id=o,
            # The shared slot, or the change feed's own (connect_visits_feed), whose rows never expire.
            pipeline_id__in=[USER_VISITS_RAW_SLOT, CONNECT_FEED_RAW_SLOT],
            visit_count__gt=0,
            expires_at__gt=now,
        ).exists()
    }
    with_data = [o for o in requested if o in present]
    missing = [o for o in requested if o not in present]
    cold = bool(requested) and not with_data  # a run over no opportunity has no visits to miss
    partial = bool(with_data) and bool(missing)
    if cold:
        hint = (
            "No cached visits for these opportunities, so every metric is zero rather than "
            "genuinely zero. Reload the run page to load the data, then try again."
        )
    elif partial:
        hint = (
            f"Computed from {len(with_data)} of {len(requested)} opportunities: "
            f"{', '.join(str(o) for o in missing)} {'has' if len(missing) == 1 else 'have'} no cached "
            "visits, so these totals are understated. Reload the run page to load the rest."
        )
    else:
        hint = ""
    return {
        "cold_cache": cold,
        "partial_cache": partial,
        "opportunities_with_data": with_data,
        "opportunities_missing": missing,
        "cold_cache_hint": hint,
    }


def project_state(state: dict | None, keys: list[str]) -> dict[str, Any]:
    """Pick dotted paths out of a saved snapshot's state.

    The run-history API returns MANY runs' snapshots at once, and a KMC snapshot is
    megabytes (its case index alone). A trend needs a few hundred bytes of each --
    the graded programme cells and the as-of date -- so the caller names what it
    wants and nothing else travels. Missing paths come back as None rather than
    being dropped, so the shape is the same for every run.
    """
    out: dict[str, Any] = {}
    for key in keys:
        cur: Any = state or {}
        for part in key.split("."):
            cur = cur.get(part) if isinstance(cur, dict) else None
            if cur is None:
                break
        out[key] = cur
    return out
