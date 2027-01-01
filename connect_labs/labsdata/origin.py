"""Where a result came from: ``origin`` on every query, for the person and the agent alike.

A number without its source cannot be judged: was it the visits, the workflow's stored pipeline
rows or a saved table, and as of when? Bookkeeping only (names, times, ids), never a value.
"""

from __future__ import annotations

from . import stored_indicators as stored

#: Why a query's indicators were read as they were (``stored_indicators.Decision.reason``).
_WHY = {
    "stored": (
        "Read from the rows the workflow's pipelines already stored. Labs also worked out every value it needed "
        "from the visits, and they matched for every {one}."
    ),
    "unavailable": "This workflow's pipelines store nothing the indicators can read, so they come from the visits.",
    "not_built": (
        "The workflow's pipelines are not built for every opportunity, so the indicators come from the visits."
    ),
    "checking": "Labs is checking the pipelines' rows against the visits. Until it finishes, the visits are used.",
    "failed": "The pipelines' rows could not be checked against the visits, so the visits are used.",
    "as_of": (
        "The date asked for is before the latest visit. The pipelines' rows include later ones, "
        "so the visits are used."
    ),
    "unsupported": "Part of this query is only ever worked out from the visits.",
    "did_not_run": "Something went wrong in Labs reading the pipelines' rows, so this comes from the visits.",
    "differs": (
        "The workflow's pipelines record some values differently from the indicators' definitions ({apart}), "
        "so this comes from the visits."
    ),
    "not_stored": "The workflow's pipelines do not hold everything this query needs, so it comes from the visits.",
}


def of(selection, named, reads: list[dict], decision: stored.Decision | None, tables: dict | None = None) -> dict:
    """``{"read": [...], "indicators": {...}}``: each thing the query read, once, with when it
    was loaded or built (the oldest part), and how its indicators were worked out."""
    named = set(named)
    semantic = getattr(selection, "semantic", None)
    governed = [n for n in (semantic.names if semantic is not None else ()) if n in named]
    from_rows = decision is not None and decision.plan is not None
    pipes = {r.name: r for r in getattr(selection, "relations", None) or []}
    used: dict[str, list[str]] = {n: [n] for n in pipes if n in named}
    if from_rows:
        for rel in decision.plan.used.relations:
            used.setdefault(rel.name, []).extend(governed)
    out: list[dict] = []
    if "visits" in named or (governed and not from_rows):
        loaded = [r["read_at"] for r in reads if r.get("read_at")]
        out.append(
            {
                "kind": "visits",
                "name": "Connect visits",
                "for": (["visits"] if "visits" in named else []) + ([] if from_rows else governed),
                "as_of": min(loaded) if loaded else None,
            }
        )
    if used:
        built = built_at(list(pipes[n] for n in used), selection.opportunities)
        for name, relations in used.items():
            rel = pipes[name]
            out.append(
                {
                    "kind": "pipeline",
                    "name": rel.pipeline_name or rel.alias or name,
                    "pipeline_id": rel.pipeline_id,
                    "for": relations,
                    "as_of": built.get(name),
                }
            )
    for name, t in (tables or {}).items():
        out.append({"kind": "table", "name": name, "for": [name], "as_of": t.get("built_at"), "stale": t.get("stale")})
    origin: dict = {"read": out}
    if governed and decision is not None:
        why = _WHY[decision.reason].format(one=semantic.entity_label, apart=_apart(decision))
        origin["indicators"] = {"from": "pipelines" if from_rows else "visits", "reason": decision.reason, "why": why}
        fields = _would_help(decision)
        if fields:
            origin["indicators"]["suggestion"] = fields
    return origin


def _apart(decision: stored.Decision) -> str:
    """ "reg_date for 12 of 340, birth_weight_g for 3 of 340", the first three."""
    return ", ".join(f"{d['name']} for {d['entities']:,} of {d['of']:,}" for d in decision.apart[:3])


def built_at(relations, opps) -> dict[str, str]:
    from django.utils import timezone

    from . import pipelines

    out, ids, now = {}, [o.id for o in opps], timezone.now()
    for rel in relations:
        rows = stored._served(
            pipelines._cache_model(rel.stage),
            ids,
            pipeline_id=rel.pipeline_id,
            config_hash=rel.config_hash,
            expires_at__gt=now,
        )
        if rows:
            out[rel.name] = min(r["first"] for r in rows.values()).isoformat()
    return out


def _would_help(decision: stored.Decision) -> dict | None:
    """The pipeline fields that would let this same query read stored rows, when some would."""
    src = decision.src
    if decision.reason != "not_stored" or src is None:
        return None
    return stored.suggestion(src, decision.missing)
