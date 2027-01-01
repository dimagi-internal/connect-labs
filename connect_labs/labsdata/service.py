"""Labs data's operations, shared by the MCP tools, the page and the labsdata agent.

``describe`` tells a person or an agent what they can query and how to answer
from it; ``query`` runs SQL; ``visits`` reads whole visits down to their form
JSON; ``workflow_context`` explains how a workflow turns those visits into what
it shows. Each reads over a DATA SPACE and nothing else (``spaces.OpenSpace``:
saved and opened, or generated for the call from a selection -- ``spaces.from_request``),
so the sources were resolved as the caller by ``spaces`` before anything here runs, and
no surface can pass ids that skipped the access check. Every read is written to the audit
trail with the opportunities it read (and, for SQL, a hash of the statement).

**Who sees production rows.** A person (the page, their own MCP sign-in) sees everything
they hold. An agent calling through canopy as a visitor (``for_agent``) sees production
rows -- labs' sensitive data -- only when labs has cleared it for sensitive data
(``labs/canopy_panel.py``:
``call_sensitive_data_clearance`` -- an agent declared to handle sensitive data, on
sensitive-data runners, vouched for
by canopy in this call's verified ``Canopy-Execution`` statement). Otherwise it gets
structure, validation and synthetic data, and hands SQL to the page, where the person
runs it.
"""

from __future__ import annotations

import hashlib
import logging
import re
import time
from dataclasses import replace

from connect_labs.audit_trail.models import Action, Outcome
from connect_labs.audit_trail.service import record
from connect_labs.labs.access.scopes import Caller
from connect_labs.labs.synthetic.provenance import all_generated

from . import (
    access,
    engine,
    fields,
    guidance,
    indicator_offer,
    limits,
    loads,
    origin,
    pipelines,
    query_advice,
    scope,
    semantic_relations,
    spaces,
    stored_indicators,
)
from .spaces import OpenSpace
from .validator import DEFAULT_MAX_ROWS, HARD_MAX_ROWS

logger = logging.getLogger(__name__)

RESOURCE_TYPE = "explorer_query"
VISITS_RESOURCE_TYPE = "labsdata_visits"
#: A query that read the semantic relations (``sem_*``): recorded beside its explorer_query.
SEMANTIC_RESOURCE_TYPE = "labsdata_semantic"


def _held(space) -> OpenSpace:
    """The space a read runs over -- refusing anything else, so ids that never went
    through ``spaces`` (generate / open) cannot reach the engine."""
    if not isinstance(space, OpenSpace):
        raise TypeError("labsdata reads take a data space (spaces.from_request / generate / open), not ids")
    return space


#: The most scopes (opportunities and programs) searched for workflows in one call.
MAX_WORKFLOW_SCOPES = 12


def list_workflows(caller: Caller, owners: list[dict]) -> tuple[list[tuple], list[dict], list[dict], list[dict]]:
    """Workflow definitions readable, as the caller, in ``owners`` (programme and opportunity scopes).

    Returns ``(records, searched, not_searched, unreadable)``; each record comes with the scope
    it was found in -- the scope it is then read in, so a workflow is only ever opened where the
    caller's own token can reach it. Pages (workflows with no runs) are left out: they have no
    pipelines to query.
    """
    from connect_labs.workflow.data_access import WorkflowDataAccess
    from connect_labs.workflow.page_mode import is_page

    token = _token(caller)
    found, seen, unreadable = [], set(), []
    for owner in owners[:MAX_WORKFLOW_SCOPES]:
        access = WorkflowDataAccess(access_token=token, **owner)
        try:
            records = access.list_definitions()
        except Exception:  # noqa: BLE001 -- one scope Connect will not list must not cost the rest
            logger.info("labsdata: could not list workflows in %s", owner, exc_info=True)
            unreadable.append(owner)
            continue
        finally:
            access.close()
        for r in records:
            if r.id in seen or is_page(r):
                continue
            seen.add(r.id)
            found.append((r, owner))
    return found, owners[:MAX_WORKFLOW_SCOPES], owners[MAX_WORKFLOW_SCOPES:], unreadable


def workflows(caller: Caller, space: OpenSpace) -> dict:
    """Workflows readable, as the caller, in a space's programs and opportunities (``list_workflows``)."""
    selection = _held(space).selection
    owners = [{"program_id": p["id"]} for p in selection.programs] + [
        {"opportunity_id": o.id} for o in selection.opportunities
    ]
    records, searched, not_searched, unreadable = list_workflows(caller, owners)
    found = [
        {
            "id": r.id,
            "name": r.name,
            "scope": owner,
            "opportunities": len(r.opportunity_ids or []) or 1,
            "pipelines": len([s for s in r.pipeline_sources or [] if isinstance(s, dict)]),
        }
        for r, owner in records
    ]
    return {
        "workflows": sorted(found, key=lambda w: (w["name"] or "").lower()),
        "scopes_searched": searched,
        "scopes_not_searched": not_searched,
        "scopes_unreadable": unreadable,
    }


def indicator_workflows(caller: Caller, space: OpenSpace) -> dict:
    """Workflows that would bring this selection's programme indicators (``indicator_offer``)."""
    return {"workflows": indicator_offer.find(caller, _held(space).selection)}


def _token(caller: Caller) -> str | None:
    if caller.access_token:
        return caller.access_token
    if caller.request is not None:
        oauth = getattr(caller.request, "session", {}).get("labs_oauth") or {}
        if oauth.get("access_token"):
            return oauth["access_token"]
    if caller.user is not None:
        from connect_labs.labs.connect_tokens import get_valid_access_token

        try:
            return get_valid_access_token(caller.user)
        except Exception:  # noqa: BLE001
            return None
    return None


def missing_visits(opps: list[scope.Opportunity]) -> list[int]:
    """The opportunities with no visits cached, or not all of them."""
    return [
        s["opportunity_id"] for s in fields.cache_status(opps) if not s["cached_visits"] or not s.get("complete", True)
    ]


def warm(caller: Caller, opps: list[scope.Opportunity], *, budget_seconds: float, on_done) -> None:
    """Load the visits of ``opps``, as the caller, giving ``on_done`` one entry per opportunity.
    Starts none once ``budget_seconds`` is spent. Reports, never raises for an opportunity. One
    opportunity can take minutes, so this runs in a worker, never in a request (``loads``)."""
    from connect_labs.labs.analysis.pipeline import AnalysisPipeline

    if not opps:
        return
    started = time.monotonic()
    token = _token(caller)
    if not token:
        for o in opps:
            on_done({"opportunity_id": o.id, "error": "no Connect token to load with"})
        return
    analysis = AnalysisPipeline(access_token=token)
    for index, o in enumerate(opps):
        if index and time.monotonic() - started > budget_seconds:
            return
        oid = o.id
        try:
            rows = analysis.backend.fetch_raw_visits(
                opportunity_id=oid,
                access_token=token,
                expected_visit_count=analysis.expected_visits_for(oid),
                skip_form_json=True,
                user=caller.user,
            )
            entry = {"opportunity_id": oid, "loaded_visits": len(rows or [])}
        except Exception as e:  # noqa: BLE001 -- one opportunity must not cost the rest
            logger.warning("explorer warm failed for opp %s", oid, exc_info=True)
            entry = {"opportunity_id": oid, "error": str(e)[:200]}
        on_done(entry)


def registries(caller: Caller) -> dict:
    """Semantic registries the person can read, to choose one for a workflow source.

    Each with the ``registry`` ref a space stores (``spaces._registry_ref``): a shared one as
    ``public`` (readable by anyone signed in), else by id, read in the workflow's scope. A
    list only: choosing one is checked when the space is generated (it must bind)."""
    token = _token(caller)
    if not token:
        return {"registries": []}
    from connect_labs.workflow.data_access import SemanticRegistryDataAccess

    access = SemanticRegistryDataAccess(access_token=token)
    try:
        records = access.list_registries(include_shared=True)
    finally:
        access.close()
    out = [
        {
            "id": r.id,
            "name": r.name,
            "description": (r.description or "")[:200],
            "is_shared": bool(r.is_shared),
            "registry": {"registry_id": r.id, "name": r.name, **({"public": True} if r.is_shared else {})},
        }
        for r in records
    ]
    return {"registries": sorted(out, key=lambda r: (r["name"] or "").lower())}


#: Opportunities of a workflow whose own pipelines are listed to add (one Connect call each).
PIPELINE_LIST_OPPORTUNITIES = 25


def addable_pipelines(caller: Caller, workflow: dict) -> dict:
    """Pipelines the person can read, to add to a workflow source under an alias (Update sources).

    Shared pipelines, then those of the workflow's own opportunities -- each read as the person,
    with the ``home_scope`` a space stores to read it where it lives. A list only: adding one is
    checked when the space is generated (it must be readable and computed from visits)."""
    from connect_labs.workflow.data_access import PipelineDataAccess

    definition, token, owner, opp_ids, held = spaces.workflow_held(caller, workflow, limit=PIPELINE_LIST_OPPORTUNITIES)
    own = {
        int(s["pipeline_id"])
        for s in getattr(definition, "pipeline_sources", None) or []
        if isinstance(s, dict) and s.get("pipeline_id") is not None
    }
    found: dict[int, dict] = {}

    def add(record, home: dict, where: str):
        if record.id in found:
            return
        found[record.id] = {
            "id": record.id,
            "name": record.name or f"Pipeline {record.id}",
            "description": (record.description or "")[:200],
            "where": where,
            "in_workflow": record.id in own,
            "pipeline": {"pipeline_id": record.id, "name": record.name or "", "home_scope": home},
        }

    access = PipelineDataAccess(access_token=token, **owner)
    try:
        for r in access.list_shared_pipelines():
            add(r, {"public": True}, "shared")
        for o in held:
            try:
                for r in access.list_definitions(opportunity_id=o.id):
                    add(r, {"opportunity_id": o.id}, o.name)
            except Exception:  # noqa: BLE001 -- one opportunity must not cost the list
                logger.info("labsdata: pipelines of opp %s not listed", o.id, exc_info=True)
    finally:
        access.close()
    return {
        "pipelines": sorted(found.values(), key=lambda p: (p["name"] or "").lower()),
        "opportunities_not_listed": max(0, len(opp_ids) - PIPELINE_LIST_OPPORTUNITIES),
    }


def related_registries(caller: Caller, opps: list[scope.Opportunity]) -> list[dict]:
    """Semantic registries whose deployment names one of these opportunities."""
    token = _token(caller)
    if not token:
        return []
    from connect_labs.workflow.data_access import SemanticRegistryDataAccess

    ids = {str(o.id) for o in opps}
    out = []
    try:
        access = SemanticRegistryDataAccess(access_token=token)
        try:
            for r in access.list_registries(include_shared=True):
                llo_map = (r.deployment or {}).get("llo_map") or {}
                covered = sorted(int(k) for k in llo_map if k in ids)
                if covered:
                    out.append({"registry_id": r.id, "name": r.name, "covers_opportunities": covered})
        finally:
            access.close()
    except Exception:  # noqa: BLE001 -- the registry list is a pointer, not the answer
        logger.info("explorer: registry lookup failed", exc_info=True)
    return out


class SensitiveDataRefused(Exception):
    """An agent asked for production rows (sensitive data) it is not cleared for. It may write
    SQL; the person runs it."""

    code = "sensitive_data_stays_in_labs"
    message = (
        "Production visit data is sensitive: it reaches an agent only when Labs has cleared it for sensitive "
        "data, and this one is not. "
        "Validate the SQL with data_validate, try it on a synthetic opportunity, then show it to the person: "
        "on the Data page with page_showQuery (it runs there, as them), elsewhere as SQL to run at /labs/data/."
    )


def agent_sees_sensitive_rows(for_agent: bool, opps) -> bool:
    """Whether this call may return production rows: always for a person; for an agent only when
    cleared for sensitive data."""
    if not for_agent or all_generated([o.id for o in opps]):
        return True
    from connect_labs.labs import canopy_panel

    return canopy_panel.call_sensitive_data_clearance().granted


#: What an agent receives from one call, at most. A visit's form_json alone can run to
#: tens of kilobytes; past these the result is cut (and says so) rather than flooding
#: the model's context. A person on the page gets the result whole.
AGENT_CELL_CHARS = 4000
AGENT_RESULT_CHARS = 200_000


def shape_for_agent(result: dict) -> dict:
    """Cap long cells and the whole result, with notes written for the model (Scout's rule)."""
    import json

    rows, cut_cells, size = [], 0, 0
    for row in result.get("rows") or []:
        shaped = []
        for cell in row:
            text = (
                cell
                if isinstance(cell, str)
                else json.dumps(cell, default=str) if isinstance(cell, dict | list) else None
            )
            if text is not None and len(text) > AGENT_CELL_CHARS:
                cell = text[:AGENT_CELL_CHARS] + f"... [cut: {len(text)} chars]"
                cut_cells += 1
            shaped.append(cell)
        size += len(json.dumps(shaped, default=str))
        if size > AGENT_RESULT_CHARS:
            break
        rows.append(shaped)
    notes = list(result.get("notes") or [])
    if result.get("truncated"):
        notes.append(
            "These rows hit the row cap: do not present them as complete. To answer from all of the data, "
            "aggregate further (GROUP BY, COUNT, percentiles) or filter, then query again. If the person "
            f"needs every row, give them `open_on_page`: the Data page runs it for them (up to {HARD_MAX_ROWS} "
            "rows, raise max rows there) and downloads it as CSV; the rows never pass through you."
        )
    if len(rows) < len(result.get("rows") or []):
        notes.append(
            f"Only the first {len(rows)} of {result['row_count']} rows fit in your context. Select fewer "
            "columns (form_json is large) or aggregate."
        )
    if cut_cells:
        notes.append(
            f"{cut_cells} long cell(s) were cut at {AGENT_CELL_CHARS} characters. Read whole visits, form JSON "
            "and all, with data_visits; or select the specific fields with form_json #>> '{form,...}'."
        )
    return {**result, "rows": rows, "rows_returned": len(rows), "notes": notes}


#: Field-index keys computed from real answers. An agent gets structure only.
_DATA_DERIVED_FIELD_KEYS = ("values", "filled_pct", "distinct_in_sample")


def _structure_only(field: dict) -> dict:
    return {k: v for k, v in field.items() if k not in _DATA_DERIVED_FIELD_KEYS}


def describe(
    caller: Caller,
    space: OpenSpace,
    *,
    field_search: str | None = None,
    load_missing: bool = False,
    load_wait_seconds: float | None = None,
    include_registries: bool = True,
    for_agent: bool = False,
    include_fields: bool = True,
) -> dict:
    """What can be queried, and how to answer from it.

    ``for_agent`` (a canopy call): STRUCTURE only -- form paths, types, the SQL that
    reads each, the registries -- with no answer values, fill rates or row counts,
    unless every opportunity is synthetic or labs has cleared the agent for sensitive data.
    The person on the page gets everything.
    """
    selection = _held(space).selection
    opps = selection.opportunities
    _rebuild_expired(caller, space)
    withheld = not agent_sees_sensitive_rows(for_agent, opps)
    # Within a time budget: the rest is pending and carries on in the worker (``loads``).
    loaded, rebuilt = (
        loads.load_missing(caller, _held(space), wait_seconds=load_wait_seconds)
        if load_missing and not withheld
        else ([], None)
    )
    if not withheld:
        # ``visits.flw_name``: the workers' names, fetched as the caller when missing or stale.
        from . import worker_names

        worker_names.refresh(_token(caller), [o.id for o in opps])
    _mark_held(caller, space)
    described = fields.describe_fields(opps) if include_fields else {"fields": [], "sampled_visits": None}
    if withheld:
        # First, so that everything after it works on the structure alone.
        described = {**described, "fields": [_structure_only(f) for f in described["fields"]]}
    described = fields.search_fields(described, field_search)
    status = fields.cache_status(opps)
    registries = related_registries(caller, opps) if include_registries else []
    offers = indicator_offer.find(caller, selection) if include_registries and not space.through else []
    if withheld:
        status = [
            {"opportunity_id": s["opportunity_id"], "opportunity_name": s["opportunity_name"], "llo": s["llo"]}
            for s in status
        ]
    return {
        **selection.as_dict(),
        "opportunities": status,
        "sensitive_data_visible_to_you": not withheld,
        "loaded": loaded,
        **({"pipelines_rebuilt": rebuilt} if rebuilt else {}),
        "relations": {
            "visits": {
                "grain": "one row per Connect visit",
                "columns": [{"name": n, "type": t, "means": m} for n, t, m in engine.VISIT_COLUMNS],
            },
            **_pipeline_relations(selection, withheld),
        },
        "fields": described["fields"],
        "sampled_visits": None if withheld else described["sampled_visits"],
        "field_search": field_search,
        "registries": registries,
        # What this space gives, chosen or not: the same object the page's agent is held to.
        **({"access": access.of(caller, space).as_dict()} if include_registries else {}),
        **_semantic_entry(selection, registries, offers, _ask_for_check(caller, space)),
        "answering_rules": guidance.AGENT_RULES if withheld else guidance.ANSWERING_RULES,
        "verifying_a_workflow": guidance.VERIFYING_A_WORKFLOW,
        "sql_notes": guidance.SQL_NOTES,
        "max_rows": {"default": DEFAULT_MAX_ROWS, "max": HARD_MAX_ROWS},
    }


def _semantic_entry(selection, registries: list[dict], offers: list[dict] = (), on_unchecked=None) -> dict:
    """``semantic``: the governed measures as relations (``semantic_relations.describe``), or --
    when a registry covers these opportunities but the space has none -- how to get them.
    Structure and definitions only: no values."""
    sem = getattr(selection, "semantic", None)
    if sem is not None:
        try:
            rows = stored_indicators.overview(selection, on_unchecked=on_unchecked)
        except Exception:  # noqa: BLE001 -- a pointer, never a failed describe
            logger.warning("labsdata: could not say which indicators are stored", exc_info=True)
            rows = None
        return {"semantic": {**semantic_relations.describe(sem), **({"stored_rows": rows} if rows else {})}}
    not_offered = getattr(selection, "not_offered", None) or []
    why = next((n["reason"] for n in not_offered if n.get("semantic_registry")), None)
    if why:
        return {"semantic": {"relations": {}, "note": why}}
    if offers:
        return {
            "semantic": {
                "relations": {},
                "indicator_workflows": indicator_offer.for_agent(offers),
                "note": indicator_offer.AGENT_NOTE,
            }
        }
    if registries:
        return {
            "semantic": {
                "relations": {},
                "note": (
                    "A semantic registry covers these opportunities (`registries`), but its sem_* relations "
                    "need a workflow graded by it: the registry names its pipelines by alias, and only a "
                    "workflow says which pipelines those are. Choose that workflow as the space's source "
                    "(data_describe / data_query `workflow`) to query its indicators and properties by name."
                ),
            }
        }
    return {}


def _pipeline_relations(selection, withheld: bool) -> dict:
    """Each pipeline relation: its grain, its columns (names and types, read from what is
    stored), and -- for a person -- how many current rows each opportunity has."""
    from .pipelines import STAGES

    if not selection.relations:
        return {}
    columns = engine.pipeline_fields(selection.opportunities, selection.relations)
    status = {} if withheld else engine.pipeline_status(selection.opportunities, selection.relations)
    built = {} if withheld else origin.built_at(selection.relations, selection.opportunities)
    out = {}
    for rel in selection.relations:
        entry = {
            "grain": STAGES[rel.stage]["grain"],
            "pipeline": {"id": rel.pipeline_id, "alias": rel.alias, "name": rel.pipeline_name},
            "columns": [{"name": n, "type": t} for n, t in rel.base_columns]
            + [{"name": n, "type": t, "pipeline_field": True} for n, t in columns.get(rel.name, [])],
        }
        if not withheld:
            counts = status.get(rel.name, {})
            entry["rows_by_opportunity"] = counts
            entry["built_at"] = built.get(rel.name)
            entry["stale_opportunities"] = sorted(o for o, n in counts.items() if not n)
        out[rel.name] = entry
    if not withheld:
        # Never a silent 0: say why each one has no rows, and how to rebuild them.
        stale = {name: e["stale_opportunities"] for name, e in out.items() if e.get("stale_opportunities")}
        reasons = pipelines.stale_reasons(stale, selection.relations)
        for name, by_opp in reasons.items():
            out[name]["why_no_rows"] = {str(oid): r for oid, r in by_opp.items()}
            states = sorted({r["state"] for r in by_opp.values()})
            out[name]["note"] = (
                f"No current rows on {len(by_opp)} of {len(out[name]['rows_by_opportunity'])} opportunities "
                f"({', '.join(states)}): queries over {name} leave them out. {pipelines.REBUILD}"
            )
    return out


def _stale_relations_read(sql: str, selection) -> dict | None:
    """The pipeline relations ``sql`` names that have no current rows on some opportunity
    of the space, and a note saying so -- else None. Such an opportunity is not an error:
    the relation's ``expires_at`` filter leaves it out, so the answer silently covers fewer
    opportunities than the space holds (a wrong answer, not a failure)."""
    named = [
        rel
        for rel in (getattr(selection, "relations", None) or [])
        if re.search(rf"(?<![\w.]){re.escape(rel.name)}(?!\w)", sql or "", re.IGNORECASE)
    ]
    if not named:
        return None
    status = engine.pipeline_status(selection.opportunities, named)
    stale = {name: sorted(o for o, n in counts.items() if not n) for name, counts in status.items()}
    stale = {name: opps for name, opps in stale.items() if opps}
    if not stale:
        return None
    reasons = pipelines.stale_reasons(stale, named)
    total = len(selection.opportunities)
    parts = []
    for name, opps in stale.items():
        states = sorted({r["state"] for r in reasons.get(name, {}).values()}) or ["no current rows"]
        parts.append(
            f"{name} has no current rows on {len(opps)} of {total} opportunities {opps} ({', '.join(states)})"
        )
    note = (
        "INCOMPLETE: "
        + "; ".join(parts)
        + ". Those opportunities are left out of this result, so it is not an answer for the whole space. "
        + pipelines.REBUILD
    )
    return {"stale": stale, "note": note}


#: The opportunities ``_visits_missing_note`` lists; ``reads`` has them all.
_MISSING_LISTED = 10


def _reads_visits(named) -> bool:
    return any(n == "visits" or n.startswith("sem_") for n in named)


def _visits_missing_note(reads: list[dict], named) -> str | None:
    """What to say when a query reads visits that are not all stored, else None: the SQL ran, so
    without this an opportunity whose copy was cleared reads as one with no visits."""
    if not _reads_visits(named):
        return None
    missing = [r for r in reads if r["state"] != "loaded"]
    if not missing:
        return None
    words = {
        "not_loaded": "not loaded",
        "reloading": "being reloaded now",
        "partial": "stored only in part",
    }
    each = "; ".join(
        f"{r['opportunity_id']} {words[r['state']]} "
        + (f"(last loaded {r['last_read_at']})" if r["last_read_at"] else "(no recent load on record)")
        for r in missing[:_MISSING_LISTED]
    )
    if len(missing) > _MISSING_LISTED:
        each += f"; and {len(missing) - _MISSING_LISTED} more (`reads` has each)"
    return (
        f"INCOMPLETE: the visits of {len(missing)} of {len(reads)} opportunities are not all stored in Labs: {each}. "
        "This result leaves them out, so a zero or a missing row is not a finding: do not compute or write anything "
        "from it. To load them, call data_describe with load_missing: true (it reads them from Connect as you), "
        "then run this query again."
    )


def _mark_held(caller: Caller, space: OpenSpace) -> None:
    """A read of a saved space: keep it ready for the working day, as this person
    (``spaces.mark_held``, ``upkeep``). Never fails the read."""
    if not getattr(space, "saved", False):
        return
    user = caller.user or getattr(getattr(caller, "request", None), "user", None)
    try:
        spaces.mark_held(space, user)
    except Exception:  # noqa: BLE001 -- bookkeeping; the answer matters more
        logger.warning("could not mark space %s held", space.id, exc_info=True)


def _rebuild_expired(caller: Caller, space: OpenSpace) -> None:
    """Opening a saved space: its saved tables whose rows outlived their source data are
    rebuilt, as this person (``kept.rebuild_expired``). Never fails the read."""
    if not getattr(space, "saved", False):
        return
    from . import kept

    user = caller.user or getattr(getattr(caller, "request", None), "user", None)
    try:
        kept.rebuild_expired(space, user)
    except Exception:  # noqa: BLE001 -- bookkeeping; the answer matters more
        logger.warning("could not rebuild the expired tables of space %s", space.id, exc_info=True)


def stale_pipeline_opportunities(selection) -> list[int]:
    """The opportunities where a pipeline of ``selection`` has no current stored output."""
    if not selection.relations:
        return []
    status = engine.pipeline_status(selection.opportunities, selection.relations)
    return sorted({oid for counts in status.values() for oid, n in counts.items() if not n})


def _kept(space: OpenSpace, *, exclude: str | None = None) -> list:
    """The space's saved dataspace tables as relations (``kept.relations``); none for a generated space."""
    from . import kept

    # A saved table covers the whole space, and its freshness is judged on the space's own sources. A call
    # read through a workflow is judged on that workflow's opportunities (whose rows an agent may see).
    return kept.relations(space, exclude=exclude) if space.saved and not space.through else []


def _refuse_unbuilt_tables(sql: str, space: OpenSpace) -> None:
    """A query naming one of the space's saved dataspace tables that has no rows yet gets told so, not
    "table not allowed"."""
    if not space.saved:
        return
    from . import kept

    names = kept.named_relations(sql)
    if space.through and names:
        raise engine.QueryError(
            "table_not_with_workflow",
            f"{', '.join(sorted(names))}: the space's saved dataspace tables cannot be read together with a workflow "
            "that is not the space's own source. Query them in separate calls (without `workflow` for the tables).",
        )
    named = [t for t in spaces.kept_tables(space) if t.name in names and not t.has_rows]
    expired = sorted(t.name for t in named if t.expired)
    waiting = sorted(t.name for t in named if not t.expired)
    if expired:
        raise engine.QueryError(
            "table_expired",
            f"{', '.join(expired)} expired with the source data it was built from (a saved dataspace table never "
            "outlives its sources), and is being rebuilt now. Query it again once data_table says it is ready.",
        )
    narrowed = sorted(
        t.name for t in spaces.kept_tables(space) if t.name in names and t.has_rows and not kept.readable(space, t)
    )
    if narrowed:
        raise engine.QueryError(
            "table_not_ready",
            f"{', '.join(narrowed)} was built over opportunities this space no longer reads. Rebuild it (the space "
            "page's Rebuild, or data_table with rebuild: true), then query it once it is ready.",
        )
    if waiting:
        raise engine.QueryError(
            "table_not_ready",
            f"{', '.join(waiting)} has no rows yet (its first build is queued, running or failed: data_table says "
            "which). Query it once it is ready.",
        )


def validate_selected(
    sql: str, space: OpenSpace, *, exclude_kept: str | None = None, as_of: str | None = None
) -> dict:
    """``validate`` over a space: a workflow's pipelines and the space's saved dataspace tables are tables
    too (``exclude_kept``: all but the one being saved, which may not read itself)."""
    selection = _held(space).selection
    _refuse_unbuilt_tables(sql, space)
    return engine.validate_query(
        sql,
        relations=selection.relations,
        field_opps=selection.opportunities,
        semantic=getattr(selection, "semantic", None),
        as_of=as_of,
        kept=_kept(space, exclude=exclude_kept),
    )


def validate(sql: str) -> dict:
    """Check SQL end to end over zero rows. Touches no data, so it needs no scope.

    Over ``visits`` only; a query naming a workflow's pipelines is checked by running
    it with that workflow chosen."""
    return engine.validate_query(sql)


#: The families of relation names labs gives out (governed measures, a workflow's pipelines,
#: saved tables): all an audit row says of a relation that was refused.
_RELATION_FAMILIES = ("sem_", "p_", "t_")


def _cost_signal(sql: str, selection, kept=()) -> dict:
    """What a slow or refused Data query needs to be explained from the audit trail, where the
    SQL is only a hash: how often it unpacks each form, which relations it read, whether the
    governed measures were there to read, and what kind of relation it named that was not.

    Never text from the SQL: a relation is named only when labs offered it, and a refused one
    is recorded as its family (``sem_*`` / ``p_*`` / ``t_*``, else ``other``), because the rest
    of that name is whatever the caller typed."""
    from . import explain as explaining

    semantic = getattr(selection, "semantic", None)
    offered = {
        "visits",
        *(r.name for r in selection.relations or []),
        *(semantic.names if semantic is not None else ()),
        *(k.name for k in kept),
    }
    named = explaining.relations_named(sql)
    refused = {
        next((f"{f}*" for f in _RELATION_FAMILIES if n.startswith(f)), "other") for n in named if n not in offered
    }
    if semantic is not None:
        availability = "offered"
    elif any(n.get("semantic_registry") for n in getattr(selection, "not_offered", None) or []):
        availability = "not_offered"
    else:
        availability = "none"
    return {
        "form_unpacks": explaining.form_unpacks(sql),
        "relations": [n for n in named if n in offered],
        "semantic": availability,
        **({"refused_relations": sorted(refused)} if refused else {}),
    }


def query(
    caller: Caller,
    space: OpenSpace,
    sql: str,
    max_rows: int | None = None,
    *,
    for_agent: bool = False,
    shaped: bool = True,
    as_of: str | None = None,
) -> dict:
    """Run SQL. ``for_agent`` (a canopy call) gets production rows only when cleared
    (``agent_sees_sensitive_rows``), and its result is shaped for a model's context --
    unless ``shaped`` is False: the caller keeps the whole result and shapes what it
    hands the model itself (the MCP tool, which keeps the rows as a result to read back).
    ``as_of`` (YYYY-MM-DD) is the date the semantic relations (``sem_*``) are graded as of;
    None is today."""
    selection = _held(space).selection
    opps = selection.opportunities
    _rebuild_expired(caller, space)
    if not agent_sees_sensitive_rows(for_agent, opps):
        # Still tell the agent whether its SQL would run: that is what it needs to hand
        # the query to the person, and it reads no data.
        validate_selected(sql, space, as_of=as_of)
        raise SensitiveDataRefused()
    kept_tables = _kept(space)
    meta = _audit_meta(space, sql or "", kept_tables)
    # Before the query and again after it, so neither a load that ends nor a copy cleared while it runs is
    # reported as read by it.
    reads = fields.reads(opps)
    result, decision, read_semantic = _run_audited(
        caller, space, sql, max_rows=max_rows, as_of=as_of, kept_tables=kept_tables, meta=meta
    )
    if _reads_visits(meta["relations"]):
        reads = fields.reads_during(reads, fields.reads(opps))
    _mark_held(caller, space)
    freshness = fields.cached_at(opps)
    out = {
        **result.as_dict(),
        **selection.as_dict(),
        # When each opportunity's visits were loaded from Connect: how fresh the answer is.
        "opportunities": [{"id": o.id, "name": o.name, "llo": o.llo, "cached_at": freshness.get(o.id)} for o in opps],
        # Whether each one's visits were there to read (``_visits_missing_note``).
        "reads": reads,
        # The SQL laid out to read (the card's SQL tab); `sql_executed` stays as it ran.
        "sql_formatted": format_sql(result.sql_executed),
        "drill": drillable(sql),
        "open_on_page": open_on_page_url(space, sql, max_rows=max_rows),
        **({"space_id": space.id} if space.saved else {}),
        **({"semantic_as_of": as_of or "today"} if read_semantic else {}),
    }
    out.update(_what_it_read(space, sql, reads, meta["relations"], decision))
    notes = [*out.get("notes", []), *_slow_notes(space, sql, result.elapsed_ms)]
    if notes:
        out["notes"] = notes
    return shape_for_agent(out) if (for_agent and shaped) else out


def _audit_meta(space: OpenSpace, text: str, kept_tables) -> dict:
    """What the audit trail says of a query. Never the SQL itself: the audit log carries no PHI
    content (docs/AUDIT_LOGGING.md), and a query can hold a name or an answer as a literal. The
    hash still ties an event to a query the caller can produce."""
    selection = space.selection
    return {
        "opportunity_ids": [o.id for o in selection.opportunities],
        "sql_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "sql_length": len(text),
        **({"workflow_id": selection.workflow["id"]} if selection.workflow else {}),
        **({"program_ids": [p["id"] for p in selection.programs]} if selection.programs else {}),
        **({"space_id": space.id} if space.saved else {}),
        # The limit the statement ran under (the space's, clamped; else the default).
        "statement_timeout_ms": space.statement_timeout_ms,
        **_cost_signal(text, selection, kept_tables),
    }


def _run_audited(caller: Caller, space: OpenSpace, sql: str, *, max_rows, as_of, kept_tables, meta: dict):
    """Run ``sql`` and write its audit events, whatever came of it: ``(result, how its indicators
    were read, whether it read any)``."""
    selection = space.selection
    opps = selection.opportunities
    semantic = getattr(selection, "semantic", None)
    decision = _indicators_from(caller, space, sql or "", as_of)
    started = time.monotonic()

    def run(**stored):
        return engine.run_query(
            opps,
            sql,
            max_rows=max_rows,
            relations=selection.relations,
            statement_timeout_ms=space.statement_timeout_ms,
            # as_of grades only the semantic relations, so it travels with them.
            **({"semantic": semantic, "as_of": as_of} if semantic is not None else {}),
            kept=kept_tables,
            **stored,
        )

    try:
        _refuse_unbuilt_tables(sql, space)
        result, decision = _run_indicators(run, decision, semantic, sql or "")
    except Exception as e:
        _record_failure(caller, opps, {**meta, "elapsed_ms": int((time.monotonic() - started) * 1000)}, e)
        if isinstance(e, engine.QueryError) and e.code == "timeout":
            hints = query_advice.advise(sql, opportunity_count=len(opps))
            if hints:
                raise engine.QueryError(e.code, f"{e.message} Why it is slow: {' '.join(hints)}", hints) from e
        raise
    meta = {
        **meta,
        "elapsed_ms": result.elapsed_ms,
        **({"indicators_from": decision.reason} if decision is not None else {}),
    }
    for o in opps:
        record(
            Action.LIST,
            resource_type=RESOURCE_TYPE,
            opportunity_id=o.id,
            record_count=result.row_count,
            metadata=meta,
            user=caller.user,
        )
    read_semantic = bool(semantic_relations.named_in(result.sql_executed, semantic))
    if read_semantic:
        # One event per query that read the governed measures, so their use is countable
        # (ops_audit_events group_by resource_type) beside the explorer_query events.
        record(
            Action.LIST,
            resource_type=SEMANTIC_RESOURCE_TYPE,
            opportunity_id=opps[0].id,
            record_count=result.row_count,
            metadata={**meta, "relations": [n for n in semantic.names if n in result.sql_executed]},
            user=caller.user,
        )
    return result, decision, read_semantic


def _what_it_read(space: OpenSpace, sql: str, reads, relations: list[str], decision) -> dict:
    """How whole and how current the answer is, for the result: where it came from, what was
    stale or missing, and the notes that say so, the most serious first."""
    out, notes = {}, []
    missing_note = _visits_missing_note(reads, relations)
    if missing_note:
        notes.append(missing_note)
    # A saved dataspace table is the answer as of its build: say which, and say STALE when its sources
    # have moved on since (never a silent stale answer, as for the pipelines below).
    if space.saved and not space.through:
        from . import kept

        kept_note = kept.query_notes(space, sql)
        if kept_note:
            out["kept_tables"] = kept_note["tables"]
            if kept_note["note"]:
                out["stale_tables"] = kept_note["stale"]
                notes.append(kept_note["note"])
    # A pipeline relation keeps only current rows (an hour after the pipeline ran), so an
    # opportunity whose rows expired simply drops out: never let that pass as a whole answer.
    stale_note = _stale_relations_read(sql, space.selection)
    if stale_note:
        out["stale_pipelines"] = stale_note["stale"]
        notes.append(stale_note["note"])
    out["origin"] = origin.of(space.selection, relations, reads, decision, out.get("kept_tables"))
    return {**out, **({"notes": notes} if notes else {})}


def _slow_notes(space: OpenSpace, sql: str, elapsed_ms: int) -> list[str]:
    """A query that used more than half its limit is one more field away from timing out:
    say why now, while it still runs (query_advice reads the SQL, never the data)."""
    if elapsed_ms * 2 < space.statement_timeout_ms:
        return []
    slow = query_advice.advise(sql, opportunity_count=len(space.selection.opportunities))
    if not slow:
        return []
    return [
        f"This query took {elapsed_ms / 1000:.1f}s of its {space.statement_timeout_ms // 1000}s "
        "limit. Rewrite it before building on it:",
        *slow,
    ]


def _record_failure(caller: Caller, opps, meta: dict, error: Exception) -> None:
    """The audit event of a query that gave no result. Any error, not only a refusal: the statement
    may have read visits before it broke. The error's code, never its text, which can hold a value."""
    record(
        Action.LIST,
        resource_type=RESOURCE_TYPE,
        opportunity_id=opps[0].id,
        outcome=Outcome.FAILURE,
        metadata={**meta, "error": error.code if isinstance(error, engine.QueryError) else "internal"},
        user=caller.user,
    )


def _indicators_from(caller: Caller, space: OpenSpace, sql: str, as_of) -> stored_indicators.Decision | None:
    """How ``sql``'s semantic relations will be read (``stored_indicators.decide``); None when it
    names none. Asks for the check of data that has not been checked. Never fails the query."""
    selection = space.selection
    if not semantic_relations.named_in(sql, getattr(selection, "semantic", None)):
        return None
    try:
        return stored_indicators.decide(selection, sql, as_of, on_unchecked=_ask_for_check(caller, space))
    except Exception:  # noqa: BLE001 -- the visits answer
        logger.warning("labsdata: could not decide how to read the indicators", exc_info=True)
        return stored_indicators.Decision(None, "failed")


def _ask_for_check(caller: Caller, space: OpenSpace):
    user = caller.user or getattr(getattr(caller, "request", None), "user", None)
    return lambda src, st: stored_indicators.request_check(src, st, user, space)


#: The next way reads more: it would take longer still, or need the same connection.
_NOT_WORTH_ANOTHER_WAY = frozenset({"timeout", "busy"})


def _from_stored_rows(run, decision):
    """``(result, decision)`` read from the pipelines' stored rows, or ``(None, decision)`` to read
    the visits: no plan, the statement did not run, or the rows were replaced while it did."""
    if decision is None or decision.plan is None:
        return None, decision
    try:
        result = run(stored=decision.plan)
        if decision.plan.still_current():
            return result, decision
        return None, replace(decision, plan=None, reason="checking")
    except engine.QueryError as e:
        if e.code in _NOT_WORTH_ANOTHER_WAY:
            raise
        # The visits decide whether the SQL is wrong: its error is the one to report.
        logger.info("labsdata: a query over stored indicators did not run (%s)", e.code)
        return None, replace(decision, plan=None, reason="did_not_run")


def _run_indicators(run, decision, semantic, sql: str):
    """``(result, decision)`` by the quickest way that is right: the pipelines' stored rows, else the
    visits with only the fields the query needs, else the visits with every field."""
    result, decision = _from_stored_rows(run, decision)
    if result is None and decision is not None:
        try:
            only = stored_indicators.from_visits(semantic, sql)
            result = run(stored=only) if only is not None else None
        except engine.QueryError as e:
            if e.code in _NOT_WORTH_ANOTHER_WAY:
                raise
            logger.info("labsdata: a query over only its own fields did not run (%s)", e.code)
        except Exception:  # noqa: BLE001 -- every field answers
            logger.warning("labsdata: could not cut a query's fields to what it needs", exc_info=True)
    if result is None:
        result = run()
    if decision is not None and decision.reason == "did_not_run":
        # The SQL was right, so what labs wrote over the stored rows was not.
        logger.warning("labsdata: a query over stored indicators did not run, and over the visits it did")
    return result, decision


def add_pipeline_fields(caller: Caller, space: OpenSpace, pipeline_id: int, names: list[str]) -> dict:
    from . import pipeline_fields

    return pipeline_fields.add(caller, _held(space), _token(caller), pipeline_id, names)


def _visits_in_scope(opps) -> int:
    """How many visits ``visits`` holds for ``opps``: each opportunity's served generation's
    own count (its ``visit_count`` label, as ``engine.visits_cte`` picks it). No row is read."""
    from django.db.models import Max

    from connect_labs.labs.analysis.backends.sql.models import RawVisitCache
    from connect_labs.labs.analysis.config import USER_VISITS_RAW_SLOT

    rows = (
        RawVisitCache.objects.filter(
            opportunity_id__in=[o.id for o in opps], pipeline_id=USER_VISITS_RAW_SLOT, visit_count__gt=0
        )
        .values("opportunity_id")
        .annotate(n=Max("visit_count"))
    )
    return sum(r["n"] for r in rows)


def _indicator_reads(opps, sql: str, semantic, stored):
    """What labs reads for the ``sem_*`` relations ``sql`` names (``explain.IndicatorReads``), worked
    out the way ``stored`` says (``_run_indicators``); None when it names none."""
    from . import explain as explaining

    if not semantic_relations.named_in(sql, semantic):
        return None
    if isinstance(stored, stored_indicators.Plan):
        return explaining.IndicatorReads()
    sem = stored.sem if stored is not None else semantic
    today = semantic_relations.as_of_sql(None)
    return explaining.IndicatorReads.of(semantic_relations.ctes(sem, [o.id for o in opps], as_of=today))


def explain(
    caller: Caller,
    space: OpenSpace,
    sql: str,
    max_rows: int | None = None,
    *,
    for_agent: bool = False,
) -> dict:
    """What ``query`` would read and whether it fits the space's time limit, without running
    it (``explain``): the statement ``query`` would run, planned with EXPLAIN (no ANALYZE) as
    the reader, over the same grants. An agent not cleared for production rows gets the
    verdict and the plan's shape, never counts (``explain.structure_only``)."""
    from . import explain as explaining

    selection = _held(space).selection
    opps = selection.opportunities
    text = sql or ""
    meta = {
        "opportunity_ids": [o.id for o in opps],
        "sql_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "sql_length": len(text),
        "explain": True,
        **({"workflow_id": selection.workflow["id"]} if selection.workflow else {}),
        **({"space_id": space.id} if space.saved else {}),
    }

    semantic = getattr(selection, "semantic", None)
    planned = {}

    def estimate(**stored):
        plan = engine.explain_query(
            opps,
            sql,
            max_rows=max_rows,
            relations=selection.relations,
            statement_timeout_ms=space.statement_timeout_ms,
            # The sem_* relations plan like any other (data_query's own statement).
            **({"semantic": semantic} if semantic is not None else {}),
            kept=_kept(space),
            **stored,
        )
        # The way that planned last is the way the query would run.
        planned["stored"] = stored.get("stored")
        return plan

    try:
        plan, _decision = _run_indicators(estimate, _indicators_from(caller, space, text, None), semantic, text)
    except Exception as e:
        _record_failure(caller, opps, meta, e)
        raise
    record(Action.LIST, resource_type=RESOURCE_TYPE, opportunity_id=opps[0].id, metadata=meta, user=caller.user)
    out = explaining.explain(
        sql,
        plan,
        visits_in_scope=_visits_in_scope(opps),
        statement_timeout_ms=space.statement_timeout_ms,
        opportunity_count=len(opps),
        indicators=_indicator_reads(opps, text, semantic, planned["stored"]),
    )
    if not agent_sees_sensitive_rows(for_agent, opps):
        out = explaining.structure_only(out)
    return {
        **out,
        "opportunity_ids": [o.id for o in opps],
        "analyze": False,
        **({"space_id": space.id} if space.saved else {}),
    }


def drillable(sql: str) -> dict:
    """Which result columns can be clicked through to the rows behind them, or why none can."""
    from . import drill

    try:
        kinds = drill.shape(sql).kinds
        return {"columns": [kind is not None for kind in kinds], "kinds": kinds}
    except drill.NotDrillable as e:
        return {"columns": [], "reason": str(e)}


def drill_into(caller: Caller, space: OpenSpace, sql: str, row: list, column: int) -> dict:
    """The SQL selecting the rows behind one cell of ``sql``'s result, and how many there are.

    The SQL is written from the query alone (``drill.py``); the count is a query of its
    own, scoped, checked and audit-logged like any other. For a cell that counts rows
    (``COUNT(*)``, ``COUNT(*) FILTER``, ``SUM(CASE WHEN .. THEN 1)``) the count should
    equal the cell, and ``matches`` says whether it does.
    """
    from . import drill

    _held(space)
    try:
        found = drill.drill(sql, list(row or []), int(column))
    except drill.NotDrillable as e:
        raise engine.QueryError("not_drillable", str(e)) from e
    counted = query(caller, space, f"SELECT COUNT(*) AS rows_behind FROM (\n{found.sql}\n) AS behind", max_rows=1)
    rows_behind = counted["rows"][0][0] if counted["rows"] else 0
    cell = row[int(column)]
    matches = None
    if found.kind == drill.COUNTING and isinstance(cell, int | float) and not isinstance(cell, bool):
        matches = int(cell) == rows_behind
    return {
        "sql": found.sql,
        "kind": found.kind,
        "description": found.description,
        "rows_behind": rows_behind,
        "matches": matches,
    }


def format_sql(sql: str) -> str:
    """``sql`` laid out to read (sqlglot's pretty printer, Postgres dialect), or as it is
    when it cannot be parsed. For showing only: what runs is always ``sql`` itself."""
    import sqlglot

    text = sql or ""
    if not text.strip():
        return text
    try:
        out = sqlglot.transpile(text, read="postgres", write="postgres", pretty=True)
    except Exception:  # noqa: BLE001 -- a layout failure must never fail the query
        return text
    return out[0] if len(out) == 1 and out[0].strip() else text


def open_on_page_url(space: OpenSpace, sql: str = "", *, max_rows: int | None = None) -> str:
    """The Data page on this space, this SQL in the editor and its row cap set: everything
    it takes to run the same query again (the page runs it only when the link asks,
    ``&run=1``, and the person is signed in: ``views.DataView``). A saved space opens on
    its own page (``/labs/data/space/<id>/``) -- a 404 to anyone who may not open it; a
    generated one on the selection it was made from, which the page generates again. One read through
    a workflow opens on that workflow: the space's own page does not have its relations."""
    from urllib.parse import urlencode

    from django.conf import settings
    from django.urls import reverse

    params = {}
    base = (getattr(settings, "LABS_PUBLIC_URL", "") or "").rstrip("/")
    if _held(space).saved and not space.through:
        path = reverse("labsdata:space", args=[int(space.id)])
    else:
        path = reverse("labsdata:index")
        asked = space.requested
        workflow = space.through or asked.get("workflow")
        if workflow:
            owner = workflow.get("opportunity_id") or workflow.get("program_id")
            kind = "opp" if workflow.get("opportunity_id") else "program"
            params["workflow"] = f"{int(workflow['id'])}:{kind}:{int(owner)}"
        if asked.get("program_ids"):
            params["programs"] = ",".join(str(int(p)) for p in asked["program_ids"])
        if asked.get("opportunity_ids"):
            params["opps"] = ",".join(str(int(o)) for o in asked["opportunity_ids"])
    if sql:
        params["sql"] = sql
    if max_rows is not None:
        params["max_rows"] = str(max(1, min(int(max_rows), HARD_MAX_ROWS)))
    return f"{base}{path}?{urlencode(params)}" if params else f"{base}{path}"


def visits(caller: Caller, space: OpenSpace, visit_ids, *, for_agent: bool = False) -> dict:
    """Whole visits by id -- every column and the full form_json -- from a space's opportunities."""
    opps = _held(space).selection.opportunities
    if not agent_sees_sensitive_rows(for_agent, opps):
        raise SensitiveDataRefused()
    found = engine.fetch_visits(opps, visit_ids)
    missing = sorted({str(v) for v in visit_ids} - {str(r["visit_id"]) for r in found})
    by_opp: dict[int, int] = {}
    for r in found:
        by_opp[r["opportunity_id"]] = by_opp.get(r["opportunity_id"], 0) + 1
    for oid, count in by_opp.items():
        record(
            Action.READ,
            resource_type=VISITS_RESOURCE_TYPE,
            opportunity_id=oid,
            record_count=count,
            metadata={"visits": count},
            user=caller.user,
        )
    return {
        "visits": found,
        "not_found": missing,
        "notes": (
            [
                "Not found means not in these opportunities' cached visits: check the visit_id and the "
                "opportunity, or whether the cache is fresh (data_describe shows cached_at)."
            ]
            if missing
            else []
        ),
    }


def question_labels(caller: Caller, space: OpenSpace, opportunity_id, xmlns) -> dict:
    """The form's own words for a visit of one of the space's opportunities -- the same
    opportunities ``visits`` reads, and no others. App text only, never a submission."""
    from .question_labels import read

    held = {o.id for o in _held(space).selection.opportunities}
    if isinstance(opportunity_id, bool) or not isinstance(opportunity_id, int) or opportunity_id not in held:
        raise scope.ScopeError("not_held", "That opportunity is not in what you are reading.")
    return read(caller.user, opportunity_id, str(xmlns or ""))


# --- artifacts (models.SpaceArtifact): render code and the named queries it reads ---------
# Drawn only in the workflow sandbox's frame. The Data page (the host) runs the queries
# here, as the person opening the artifact, and hands the frame their rows as the render's
# `pipelines` -- the frame asks for nothing else, and nothing is kept.

#: The most named queries one artifact reads.
ARTIFACT_MAX_QUERIES = 8
#: A query's name: how render code reads its rows (``pipelines.<name>.rows``).
_QUERY_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
#: A query is ``{name, sql, max_rows}``. It may also name sources, but only the space's own
#: (``spaces.held_to``): an artifact reads its space and nothing else.
_QUERY_KEYS = frozenset({"name", "sql", "max_rows"})
_SOURCE_KEYS = ("space_id", "opportunity_ids", "program_ids", "workflow")


class ArtifactError(Exception):
    """An artifact that cannot be kept or drawn as given: said as itself (a shape, never data)."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


def artifact_code(code) -> str:
    """The artifact's JSX, checked as a workflow's render_code is when it is written."""
    from connect_labs.workflow.render_code_lint import render_code_problem

    problem = render_code_problem(code)
    if problem:
        raise ArtifactError("bad_code", problem.replace("render_code", "The artifact's code"))
    return code


def _artifact_query(space: OpenSpace, q) -> dict:
    """One named query's shape, and that it names no source but the space's own."""
    if not isinstance(q, dict):
        raise ArtifactError("bad_queries", "Each query is an object: {name, sql, max_rows}.")
    unknown = set(q) - _QUERY_KEYS - set(_SOURCE_KEYS)
    if unknown:
        raise ArtifactError("bad_queries", f"A query is {{name, sql, max_rows}}; it cannot carry {sorted(unknown)}.")
    # The same refusal a call naming a saved space and another selection gets.
    spaces.held_to(space, **{k: q.get(k) for k in _SOURCE_KEYS})
    name, sql = q.get("name"), q.get("sql")
    if not isinstance(name, str) or not _QUERY_NAME.match(name):
        raise ArtifactError(
            "bad_queries",
            "A query's name is how the code reads it (pipelines.<name>): letters, digits and _, "
            "not starting with a digit, at most 64.",
        )
    if not isinstance(sql, str) or not sql.strip() or len(sql) > limits.MAX_SQL_CHARS:
        raise ArtifactError(
            "bad_queries", f"Query {name} needs one SELECT (at most {limits.MAX_SQL_CHARS:,} characters)."
        )
    try:
        max_rows = max(1, min(int(q.get("max_rows") or DEFAULT_MAX_ROWS), HARD_MAX_ROWS))
    except (TypeError, ValueError):
        max_rows = DEFAULT_MAX_ROWS
    return {"name": name, "sql": sql, "max_rows": max_rows}


def _artifact_shape(space: OpenSpace, queries) -> list[dict]:
    _held(space)
    if not isinstance(queries, list) or not queries:
        raise ArtifactError("bad_queries", "An artifact reads at least one named query: [{name, sql, max_rows}].")
    if len(queries) > ARTIFACT_MAX_QUERIES:
        raise ArtifactError("bad_queries", f"An artifact reads at most {ARTIFACT_MAX_QUERIES} named queries.")
    out = [_artifact_query(space, q) for q in queries]
    names = [q["name"] for q in out]
    if len(set(names)) != len(names):
        raise ArtifactError("bad_queries", "Each query needs its own name.")
    return out


def artifact_queries(space: OpenSpace, queries) -> list[dict]:
    """An artifact's named queries, each checked against the space exactly as a run over it
    would be -- any source it names must be the space's own (``outside_space``), and its SQL
    is validated over the space's relations (``validate_selected``: the validator, then
    Postgres resolving every column, over zero rows) -- as they are kept:
    ``[{name, sql, max_rows}]``. ``engine.QueryError`` names the query that failed."""
    checked = _artifact_shape(space, queries)
    for q in checked:
        try:
            validate_selected(q["sql"], space)
        except engine.QueryError as e:
            raise engine.QueryError(e.code, f"Query {q['name']}: {e.message}") from e
    return checked


def run_artifact(caller: Caller, space: OpenSpace, queries) -> dict:
    """Run an artifact's named queries over the space, as the caller (the person opening it),
    for the host to hand the frame: ``{name: {columns, column_types, rows, row_count,
    truncated, row_cap}}``. Each is checked again first, as at its save (a source outside the
    space refuses the whole artifact), then run through ``query`` -- scoped to the space,
    validated, audited. A query whose SQL fails carries ``error`` and the others still run.
    Nothing is kept."""
    out = {}
    for q in _artifact_shape(space, queries):
        try:
            result = query(caller, space, q["sql"], q["max_rows"])
        except engine.QueryError as e:
            out[q["name"]] = {
                "columns": [],
                "rows": [],
                "row_count": 0,
                "error": {"code": e.code, "message": e.message},
            }
            continue
        out[q["name"]] = {
            k: result.get(k) for k in ("columns", "column_types", "rows", "row_count", "truncated", "row_cap")
        }
    return out
