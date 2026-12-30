"""Workflows that would bring a selection's programme indicators.

``sem_*`` exists only when a graded workflow is the selection (``semantic_relations``). Someone
who chooses opportunities or programmes therefore gets raw visits, even where a report already
defines the programme's indicators over the same opportunities. This finds those reports, so the
Data page can offer one and an assistant can use or name one.

Read as the caller, like everything else here: a workflow is found only where their own token can
list it, and offered only once it resolves for them (every opportunity it reads is held) with its
indicators served. ``is_semantic_report`` alone is not enough: a graded workflow whose registry
cannot be bound here would be offered and then bring nothing.
"""

from __future__ import annotations

import hashlib
import logging

from connect_labs.labs.access.scopes import Caller

from . import scope

logger = logging.getLogger(__name__)

#: The most workflows offered, and the most resolved to find them (each reads its pipelines).
MAX_OFFERED = 3
MAX_RESOLVED = 6
#: How long one person's offer for one selection is reused. Names and ids only: choosing the
#: workflow resolves it again as the person.
CACHE_SECONDS = 600


def find(caller: Caller, selection) -> list[dict]:
    """Workflows whose indicators cover the most of ``selection``'s opportunities, closest fit
    first; [] when a workflow is already chosen. Never raises: an offer is a pointer, and must
    not cost the person their answer."""
    if selection.workflow or not selection.opportunities:
        return []
    key = _cache_key(caller, selection)
    try:
        from django.core.cache import cache

        found = cache.get(key) if key else None
        if found is None:
            found, complete = _find(caller, selection)
            # A scope Connect would not list may answer next time: do not remember its absence.
            if key and complete:
                cache.set(key, found, CACHE_SECONDS)
        return found
    except Exception:  # noqa: BLE001 -- see above
        logger.warning("labsdata: indicator offer failed", exc_info=True)
        return []


def _cache_key(caller: Caller, selection) -> str | None:
    user_id = getattr(caller.user, "pk", None)
    if user_id is None:
        return None
    programs = sorted(int(p["id"]) for p in selection.programs)
    digest = hashlib.sha256(repr((sorted(selection.ids), programs)).encode()).hexdigest()[:32]
    # 2: offers carry their definitions.
    return f"labsdata:indicator-offer:2:{user_id}:{digest}"


def _scopes(selection) -> list[dict]:
    """Where a report over these opportunities can live: their programmes first (a programme
    report is owned by the programme, so listing the opportunities alone never finds it)."""
    programs = [int(p["id"]) for p in selection.programs]
    programs += [o.program_id for o in selection.opportunities if o.program_id is not None]
    return [{"program_id": p} for p in dict.fromkeys(programs)] + [
        {"opportunity_id": o.id} for o in selection.opportunities
    ]


def _definitions(record, reads: set) -> str:
    """What decides a report's numbers: its registry, the pipelines it reads and the opportunities.
    Two reports with the same three answer every indicator alike, whatever they are called."""
    from connect_labs.semantic.workflow_binding import registry_binding

    registry = {k: v for k, v in registry_binding(record).items() if k in ("source", "registry_id", "name")}
    sources = [s for s in record.pipeline_sources or [] if isinstance(s, dict)]
    pipelines = sorted((str(s.get("alias")), str(s.get("pipeline_id"))) for s in sources)
    return repr((sorted(registry.items()), pipelines, sorted(reads, key=str)))


def brings(ref: dict, name: str, *, semantic, relations, sources) -> dict:
    """What one workflow brings, by name: its indicators, the pipelines it reads (``indicators``: the
    ones they are built from) and the registry that defines them. Ids and titles only."""
    relation = {r.pipeline_id: r for r in relations or ()}
    built_from = {p["alias"] for p in getattr(semantic, "built_from", None) or ()}
    pipelines = []
    for s in sources or ():
        if not isinstance(s, dict) or s.get("pipeline_id") is None:
            continue
        rel = relation.get(int(s["pipeline_id"]))
        pipelines.append(
            {
                "alias": s.get("alias"),
                "pipeline_id": int(s["pipeline_id"]),
                **({"name": rel.pipeline_name, "relation": rel.name} if rel is not None else {}),
                **({"home_scope": s["home_scope"]} if s.get("home_scope") else {}),
                "indicators": s.get("alias") in built_from,
            }
        )
    registry = getattr(semantic, "registry", None) or {}
    return {
        "name": name,
        "workflow": ref,
        "registry_id": registry.get("registry_id"),
        "indicators": [
            {"indicator": m.get("indicator"), "title": m.get("title")}
            for m in (semantic.catalog() if semantic else [])
        ],
        "pipelines": pipelines,
    }


def selected(selection) -> dict:
    """``brings`` of the workflow a selection already reads."""
    w = selection.workflow
    return brings(
        {"id": w["id"], **(w.get("scope") or {})},
        w.get("name") or f"Workflow {w['id']}",
        semantic=selection.semantic,
        relations=selection.relations,
        sources=[{"alias": r.alias, "pipeline_id": r.pipeline_id} for r in selection.relations],
    )


def _find(caller: Caller, selection) -> tuple[list[dict], bool]:
    from connect_labs.workflow.run_grading import is_semantic_report

    from .pipelines import workflow_selection
    from .service import list_workflows

    chosen = set(selection.ids)
    records, _searched, _left, unreadable = list_workflows(caller, _scopes(selection))
    candidates = []
    for record, owner in records:
        if not is_semantic_report(record):
            continue
        reads = {int(o) for o in record.opportunity_ids or []} or {owner.get("opportunity_id")}
        covers = chosen & reads
        if covers:
            candidates.append(
                (-len(covers), len(reads - chosen), record.id, _definitions(record, reads), record, owner)
            )
    # Of equally good fits the longest-standing first: later ones are mostly copies and trials of it.
    candidates.sort(key=lambda c: c[:3])

    offers: list[dict] = []
    offered: set[str] = set()
    tried = 0
    for _covers, _extra, _id, definitions, record, owner in candidates:
        if len(offers) == MAX_OFFERED or tried == MAX_RESOLVED:
            break
        if definitions in offered:
            continue  # the same numbers under another name: a choice that means nothing
        tried += 1
        try:
            resolved = workflow_selection(caller, record.id, **owner)
        except scope.ScopeError:
            continue  # it reads an opportunity they do not hold: choosing it would be refused
        if resolved.semantic is None:
            continue
        reads = {o.id for o in resolved.opportunities}
        covers = chosen & reads
        # Only the best cover: beside a programme report, one opportunity's own report is noise.
        if not covers or (offers and len(covers) < len(offers[0]["covers"])):
            continue
        offered.add(definitions)
        offers.append(
            {
                "id": record.id,
                "name": record.name or f"Workflow {record.id}",
                "scope": owner,
                "covers": sorted(covers),
                "chosen": len(chosen),
                "also_reads": len(reads - chosen),
                "indicators": len(resolved.semantic.catalog()),
                "definitions": brings(
                    {"id": record.id, **owner},
                    record.name or f"Workflow {record.id}",
                    semantic=resolved.semantic,
                    relations=resolved.relations,
                    sources=record.pipeline_sources,
                ),
            }
        )
    return offers, not unreadable


def as_argument(offer: dict) -> dict:
    """An offer as the ``workflow`` argument of the data tools."""
    return {"id": offer["id"], **offer["scope"]}


def for_agent(offers: list[dict]) -> list[dict]:
    """Offers as the data tools report them."""
    return [
        {
            "name": o["name"],
            "workflow": as_argument(o),
            "indicators": o["indicators"],
            # Reads nothing outside the selection, so it can be used as it is (``access``).
            "in_access": not o["also_reads"],
            "covers": f"{len(o['covers'])} of the {o['chosen']} opportunities chosen",
            **({"also_reads": f"{o['also_reads']} opportunities not chosen"} if o["also_reads"] else {}),
        }
        for o in offers
    ]


#: What an agent does with ``for_agent``'s list.
AGENT_NOTE = (
    "The programme's indicators are already defined for these opportunities, in `indicator_workflows`, but this "
    "selection does not include them. For anything they define, do not rebuild it from form_json: call "
    "data_describe and data_query with that `workflow` instead of the opportunities (in a data space, beside "
    "space_id), and read sem_indicators. Where `in_access` is true do that now, without asking: it reads only "
    "opportunities already selected. Name the workflow in your answer, and say so if it covers only some of them. "
    "Where `in_access` is false it also reads opportunities not chosen (`also_reads`): if you are held to a page's "
    "selection, do not pass it, and tell the person the workflow's name and that choosing it on the Data page "
    "(Use a workflow…) brings the programme's own indicators; otherwise pass it and filter on opportunity_id."
)
