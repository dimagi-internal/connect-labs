"""A workflow's semantic registry as relations beside ``visits``: the governed measures, by name.

In a data space whose workflow is graded by a semantic registry (a ``semantic_snapshot``
report, the workflows ``workflow_run_indicators`` reads), a query may name:

- ``sem_<entity>`` (``sem_baby``): one row per entity, every Layer 2 property a column;
- ``sem_indicators``: every Layer 3 indicator at every grain, one row per (grain row,
  indicator), with its value, numerator and denominator.

So SQL can ``JOIN sem_baby`` and ``WHERE indicator = 'C09'`` instead of rebuilding a
program's definitions from ``form_json`` -- which is what agents did, 4,128 queries to 21
explains in a week, because nothing let a query name the semantic layer.

**The SQL is the runtime's own.** Layer 1 is ``layer1.build_visit_sql``, Layer 2
``compiler.compile_props_sql`` (what ``runtime.evaluate_with_cases`` materialises for a saved
run) and Layer 3 ``compiler._rollup_select`` over it: the chain a run grades, so the number a
query reads is the number the run reports (``tests/test_semantic_relations.py`` pins one both
ways). One thing can differ: where a definition takes the latest (or first) visit's value and an
entity has several visits on that day, a query always takes them in visit-id order
(``_settle_ties``), and a run takes whichever Postgres meets first.

**The sandbox is the query's own.** These are CTEs of the one statement ``engine`` runs, so
they read as ``labs_data_reader`` under the same row-level grants, read-only, time-boxed,
rolled back and audited. They are offered only when every pipeline they read lives in the
Connect visits slot -- the slot ``visits`` already reads under the same grants -- so they add
no reach; a registry reading anything else is listed with why, and not offered.
"""

from __future__ import annotations

import datetime as dt
import logging
import re
from dataclasses import dataclass, field
from typing import Any

from django.utils import timezone

logger = logging.getLogger(__name__)

#: Every semantic relation's name starts with this.
PREFIX = "sem_"
#: The Layer 3 relation.
INDICATORS = "sem_indicators"

#: The grains ``sem_indicators`` carries, in order (``llo`` only with a deployment llo_map).
#: The run's scopes: ``worker`` is a person across opportunities, ``flw`` a person on one.
GRAINS = ("programme", "llo", "opportunity", "flw", "worker", "month")

#: Columns of ``sem_indicators``, with what each means (data_describe returns these).
INDICATOR_COLUMNS: list[tuple[str, str, str]] = [
    (
        "grain",
        "text",
        "The row's grain: programme, llo, opportunity, flw (a worker on one opportunity), "
        "worker (a person across opportunities) or month (the entity's cohort month)",
    ),
    ("llo", "text", "The LLO, on llo rows"),
    ("opportunity_id", "integer", "The opportunity, on opportunity and flw rows"),
    ("username", "text", "The worker, on flw and worker rows"),
    ("cohort_month", "date", "The cohort month, on month rows"),
    ("n_cases", "integer", "Entities in the row"),
    (
        "indicator",
        "text",
        "The indicator's id (`semantic.indicators` lists them): select one with WHERE indicator = '...'",
    ),
    ("measure", "text", "The registry measure that computes it"),
    ("title", "text", "The indicator's title"),
    ("unit", "text", "Its unit; a '%' indicator's value is a fraction (0.253)"),
    ("value", "numeric", "The indicator's value, as workflow_run_indicators reports it"),
    ("numerator", "numeric", "What the value counts"),
    ("denominator", "numeric", "What it is out of (the run's `n`)"),
    ("suppressed", "boolean", "The registry's credibility rule suppresses it for this row (null: no rule)"),
]

#: Matches the window column function Layer 1 may call, so it is schema-qualified: the
#: sandbox's search_path is empty and resolves nothing unqualified.
_HAVERSINE = re.compile(r"(?<![\w.])haversine_meters\s*\(")


#: "The latest visit's value", with nothing said about two visits on one day.
_BY_DATE = re.compile(
    r"\bORDER\s+BY\s+visit_date(\s+ASC|\s+DESC)?(\s+NULLS\s+(?:FIRST|LAST))?(?=\s*\))", re.IGNORECASE
)


def _settle_ties(sql: str) -> str:
    """``sql`` with two visits on one day put in visit-id order, as a pipeline's ``first`` and
    ``last`` are (``query_builder``). Left open, Postgres takes whichever row it meets first, so
    one figure could change with the other columns a query happens to read."""
    return _BY_DATE.sub(lambda m: f"{m[0]}, visit_id{m[1] or ''}", sql)


class NotOffered(Exception):
    """The workflow is graded by a registry, but its relations cannot be offered here: why."""


@dataclass
class SemanticRelations:
    """A workflow's registry, bound to the pipelines it reads -- everything needed to write
    ``sem_*`` CTEs over any opportunities, with no further read."""

    registry: dict
    props_doc: dict
    indicators_doc: dict
    llo_map: dict
    settings: dict
    pipeline_config: Any
    extra_fields: dict | None
    entity: str
    entity_label: str
    row_id: str
    #: The workflow's pipelines the registry reads (``_built_from``).
    built_from: list[dict] = field(default_factory=list)
    _catalog: list[dict] | None = field(default=None, repr=False)

    def __post_init__(self):
        aggregates = self.props_doc.get("aggregates")
        if aggregates:
            settled = [{**a, "sql": _settle_ties(a["sql"])} for a in aggregates]
            self.props_doc = {**self.props_doc, "aggregates": settled}

    @property
    def names(self) -> tuple[str, str]:
        return (self.entity, INDICATORS)

    @property
    def grains(self) -> list[str]:
        return [g for g in GRAINS if g != "llo" or self.llo_map]

    def catalog(self) -> list[dict]:
        """Each indicator: id, measure, title, unit (``runtime.measure_catalog``)."""
        if self._catalog is None:
            from connect_labs.semantic.runtime import measure_catalog

            self._catalog = [m for m in measure_catalog(self.indicators_doc) if m.get("indicator")]
        return self._catalog


def relation_name(entity: str) -> str:
    cleaned = re.sub(r"[^a-z0-9_]+", "_", (entity or "").lower()).strip("_") or "entity"
    name = f"{PREFIX}{cleaned}"
    return f"{name}_cases" if name == INDICATORS else name


def _missing_pipeline(alias: str, configs: dict[str, tuple[dict, Any]]) -> str:
    """Why the registry's entity pipeline ``alias`` is not usable: absent, or present but unreadable.

    The two need different fixes (add the pipeline to the workflow under that alias, versus
    get access to it), so the message says which, and what the workflow does have."""
    if alias in configs:
        why = configs[alias][0].get("error") or "this person cannot read it"
        return f"the workflow's entity pipeline {alias!r} cannot be read: {why}"
    have = ", ".join(repr(a) for a in sorted(configs)) or "none"
    return (
        f"the workflow has no pipeline with the alias {alias!r}, which the registry reads its "
        f"entities from (the workflow's pipeline aliases: {have})"
    )


def _built_from(model, configs: dict[str, tuple[dict, Any]], used: set[str]) -> list[dict]:
    """Which pipelines the registry's figures come from, and what each gives: the entity
    pipeline every row, any other only the columns named."""
    columns: dict[str, list[str]] = {}
    for column, alias in model.extra_fields.items():
        columns.setdefault(alias, []).append(column)
    for lookup in model.lookups:
        columns.setdefault(lookup.pipeline, []).extend(lookup.fields or {})
    out = []
    for alias in [model.entity_pipeline, *sorted(set(columns) - {model.entity_pipeline})]:
        if alias not in used:
            continue
        entry = configs[alias][0]
        gives = (
            f"every visit of each {model.entity_name}, and every column not named under another pipeline"
            if alias == model.entity_pipeline
            else sorted(set(columns[alias]))
        )
        out.append(
            {"alias": alias, "pipeline_id": entry.get("pipeline_id"), "name": entry.get("name"), "gives": gives}
        )
    return out


def bind(
    definition,
    token: str | None,
    owner: dict,
    configs: dict[str, tuple[dict, Any]],
    *,
    registry: dict | None = None,
) -> SemanticRelations | None:
    """The workflow's registry bound to its pipelines, or None when it is not graded by one.

    ``registry`` is a data space's own choice of registry (a ``registry_source``:
    ``{registry_id, public | <home scope key>}``), bound to this workflow's pipelines in place
    of the one the workflow grades from -- so a space can query a registry (a working copy,
    say) its workflow is not bound to. The registry still names its pipelines by alias and
    the workflow still says which pipelines those are; every check below applies unchanged.

    ``configs`` is alias -> (entry, config) for the pipelines ``workflow_selection`` already
    read as the person (``read_pipeline``), so nothing is read twice and nothing they could
    not read is used. Mirrors ``snapshot_builders._resolve_semantic`` -- the registry the
    run grades from, in the owner's scope. Raises ``NotOffered`` with the reason when the
    workflow names a registry whose relations cannot be served here.
    """
    from connect_labs.labs.analysis.config import USER_VISITS_RAW_SLOT
    from connect_labs.semantic.model import resolve_model
    from connect_labs.semantic.workflow_binding import registry_binding, resolve_registry_for
    from connect_labs.workflow.data_access import SemanticRegistryDataAccess
    from connect_labs.workflow.run_grading import is_semantic_report

    if registry:
        # The space names the registry: whether the workflow is an indicator report is moot.
        from types import SimpleNamespace

        definition = SimpleNamespace(id=getattr(definition, "id", None), registry_source=dict(registry))
    elif not is_semantic_report(definition):
        if getattr(definition, "registry_source", None):
            raise NotOffered(
                "the workflow names a registry (registry_source) but is not set up as an indicator report: "
                "its snapshot_inputs need the builder semantic_snapshot, or its template type one that has it"
            )
        return None
    try:
        props_doc, indicators_doc, llo_map, settings, _deployment, _source = resolve_registry_for(
            definition,
            registry_access_factory=lambda: SemanticRegistryDataAccess(access_token=token, **owner),
        )
    except Exception as e:  # noqa: BLE001 -- a pointer we cannot serve, never a failed space
        logger.info("labsdata: registry for workflow %s unreadable", getattr(definition, "id", None), exc_info=True)
        raise NotOffered(f"its registry could not be read: {str(e)[:200]}") from e

    model = resolve_model(props_doc, indicators_doc)

    def usable(alias: str, role: str):
        entry, config = configs.get(alias, ({}, None))
        if config is None:
            return None
        if not entry.get("visits_source") or getattr(config, "raw_slot_id", None) != USER_VISITS_RAW_SLOT:
            raise NotOffered(
                f"its {role} pipeline {alias!r} is computed from another source (not Connect visits), "
                "whose access rules are its own"
            )
        if getattr(config, "joins", None):
            raise NotOffered(f"its {role} pipeline {alias!r} joins another pipeline's stored output")
        return config

    if not model.entity_pipeline:
        raise NotOffered("the registry names no entity pipeline (properties_doc.pipelines.entity)")
    entity_config = usable(model.entity_pipeline, "entity")
    if entity_config is None:
        raise NotOffered(_missing_pipeline(model.entity_pipeline, configs))
    extra: dict[str, Any] = {}
    for column, alias in model.extra_fields.items():
        config = usable(alias, "extra-field")
        if config is not None:
            extra[column] = config
    lookups = {}
    for lookup in model.lookups:
        config = usable(lookup.pipeline, "lookup")
        if config is not None:
            lookups[lookup.name] = config
    if lookups:
        from connect_labs.semantic.layer1 import LOOKUPS_KEY

        extra[LOOKUPS_KEY] = lookups
    used = {model.entity_pipeline}
    used |= {alias for column, alias in model.extra_fields.items() if column in extra}
    used |= {lookup.pipeline for lookup in model.lookups if lookup.name in lookups}
    binding = registry_binding(definition)
    return SemanticRelations(
        registry={k: v for k, v in binding.items() if k != "note"},
        props_doc=props_doc,
        indicators_doc=indicators_doc,
        llo_map=llo_map or {},
        settings=settings or {},
        pipeline_config=entity_config,
        extra_fields=extra or None,
        entity=relation_name(model.entity_name),
        entity_label=model.entity_name,
        row_id=model.row_id,
        built_from=_built_from(model, configs, used),
    )


def named_in(sql: str, sem: SemanticRelations | None) -> bool:
    """Whether ``sql`` names a semantic relation (only then are their CTEs written)."""
    if sem is None:
        return False
    return any(re.search(rf"(?<![\w.]){re.escape(n)}(?!\w)", sql or "", re.IGNORECASE) for n in sem.names)


def as_of_sql(as_of: str | dt.date | None) -> str:
    """The as-of date as SQL, a validated ``DATE 'YYYY-MM-DD'`` literal. None is today by the app's clock, never
    the database's: the visits, the stored rows and the check that compares them must mean the same day."""
    if as_of in (None, ""):
        as_of = timezone.now().date()
    try:
        day = as_of if isinstance(as_of, dt.date) else dt.date.fromisoformat(str(as_of)[:10])
    except ValueError as e:
        raise ValueError(f"as_of must be a date, YYYY-MM-DD (got {as_of!r})") from e
    return f"DATE '{day.isoformat()}'"


def _lit(value: Any) -> str:
    if value is None:
        return "NULL::text"
    return "'" + str(value).replace("'", "''") + "'"


def ctes(sem: SemanticRelations, opportunity_ids: list[int], *, as_of: str, stored=None) -> str:
    """The semantic relations as comma-led CTEs for ``engine.compose_query``'s WITH.

    No parameters: every literal is written by labs (validated ids, a validated date,
    escaped registry text), never taken from the query. ``stored`` (``compiler.StoredRows``)
    replaces Layer 1 and the entity aggregation with rows a pipeline stored.
    """
    from connect_labs.semantic.compiler import _rollup_select, compile_props_sql
    from connect_labs.semantic.layer1 import build_visit_sql

    opps = [int(o) for o in opportunity_ids]
    visit_sql = (
        ""
        if stored is not None
        else build_visit_sql(
            sem.pipeline_config, opps, extra_fields=dict(sem.extra_fields or {}), props_doc=sem.props_doc
        )
    )
    props_sql, compiled = compile_props_sql(
        sem.props_doc, sem.indicators_doc, visit_sql, as_of=as_of, llo_map=sem.llo_map or None, stored=stored
    )
    rollup = _rollup_select(
        sem.indicators_doc, compiled, sem.grains, sem.settings or None, sem.llo_map or None, source="semantic_props"
    )
    props_sql = _HAVERSINE.sub("public.haversine_meters(", props_sql)
    measures = set(compiled)
    supp = {f"{m['name']}_suppressed" for m in sem.indicators_doc.get("measures") or []} if sem.settings else set()
    rows = []
    for m in sem.catalog():
        mid = m["id"]
        value = f"(r.{mid})::numeric" + (" / 100" if m.get("unit") == "%" else "")
        num = f"(r.{mid}_numerator)::numeric" if f"{mid}_numerator" in measures else "NULL::numeric"
        den = f"(r.{mid}_denominator)::numeric" if f"{mid}_denominator" in measures else "NULL::numeric"
        sup = f"r.{mid}_suppressed" if f"{mid}_suppressed" in supp and _has_rule(sem, m) else "NULL::boolean"
        rows.append(
            f"({_lit(m['indicator'])}, {_lit(mid)}, {_lit(m.get('title'))}, {_lit(m.get('unit'))}, "
            f"{value}, {num}, {den}, {sup})"
        )
    llo = "r.llo" if sem.llo_map else "NULL::text"
    # A registry with no indicators still yields a typed, empty relation.
    empty = "(NULL::text, NULL::text, NULL::text, NULL::text, " + "NULL::numeric, " * 3 + "NULL::boolean)"
    values = ",\n        ".join(rows) or empty
    return f""",
labs_raw_visit_cache AS NOT MATERIALIZED (SELECT * FROM public.labs_raw_visit_cache),
semantic_props AS MATERIALIZED (
{props_sql}
),
{sem.entity} AS (SELECT * FROM semantic_props),
semantic_rollup AS MATERIALIZED (
{rollup}
),
{INDICATORS} AS (
    SELECT r.scope AS grain, {llo} AS llo, r.opportunity_id, r.username, r.cohort_month, r.n_cases,
           m.indicator, m.measure, m.title, m.unit, m.value, m.numerator, m.denominator, m.suppressed
    FROM semantic_rollup r
    CROSS JOIN LATERAL (VALUES
        {values}
    ) AS m (indicator, measure, title, unit, value, numerator, denominator, suppressed)
    WHERE m.indicator IS NOT NULL
)"""


def _has_rule(sem: SemanticRelations, measure: dict) -> bool:
    """Whether a suppression column was compiled for this indicator (``_suppression_columns``)."""
    for rule in sem.indicators_doc.get("suppression") or []:
        if rule.get("indicator") == measure.get("indicator") and sem.settings.get(rule.get("setting")) is not None:
            return True
    return False


def entity_columns(sem: SemanticRelations) -> list[dict]:
    """``sem_<entity>``'s columns, each with what it means where the registry says."""
    from connect_labs.semantic.compiler import case_row_columns, grain_columns

    means = {}
    for p in sem.props_doc.get("properties") or []:
        means[p.get("name")] = p.get("means") or p.get("title")
    for a in sem.props_doc.get("aggregates") or []:
        means.setdefault(a.get("name"), a.get("means") or a.get("title"))
    cols = [{"name": sem.row_id, "means": f"The {sem.entity_label}: '<opportunity_id>|<{sem.entity_label} key>'"}]
    names = sorted(case_row_columns(sem.props_doc) - {sem.row_id})
    names += (["llo"] if sem.llo_map else []) + grain_columns(sem.indicators_doc, sem.llo_map or None)
    for n in names:
        entry = {"name": n}
        if means.get(n):
            entry["means"] = means[n]
        cols.append(entry)
    return cols


def indicator_index(sem: SemanticRelations) -> list[dict]:
    """Every indicator, with its definition -- what data_describe lists."""
    from connect_labs.semantic.explain import english

    out = []
    for m in sem.catalog():
        try:
            definition = (english(sem.indicators_doc, sem.props_doc, m["id"]) or {}).get("definition")
        except Exception:  # noqa: BLE001 -- a definition we cannot render is left out, not fatal
            definition = None
        out.append(
            {
                "indicator": m["indicator"],
                "measure": m["id"],
                "title": m.get("title"),
                "unit": m.get("unit"),
                **({"plain": m["plain"]} if m.get("plain") else {}),
                **({"definition": definition} if definition else {}),
            }
        )
    return out


def describe(sem: SemanticRelations) -> dict:
    """The semantic relations as data_describe returns them."""
    return {
        "registry": sem.registry,
        "built_from": {
            "pipelines": sem.built_from,
            "note": (
                "The workflow's pipelines these figures are built from, by alias. A query reads the rows those "
                "pipelines already stored where labs has checked that they give the same value for every "
                f"{sem.entity_label} (about a second), and works the figures out from `visits` otherwise; "
                "the numbers are the same either way, so a p_ relation with no current rows does not affect them. "
                "`stored_rows` says which indicators are read which way, and the result's `origin` what a query "
                "read. semantic_registry_explain gives one indicator's whole chain."
            ),
        },
        "graded_as_of": "today, or data_query's `as_of` (a saved run's period end reproduces that run)",
        "relations": {
            sem.entity: {
                "grain": f"one row per {sem.entity_label}, with every property the indicator definitions work out",
                "columns": entity_columns(sem),
            },
            INDICATORS: {
                "grain": "one row per indicator and grain; grains: " + ", ".join(sem.grains),
                "columns": [{"name": n, "type": t, "means": d} for n, t, d in INDICATOR_COLUMNS],
            },
        },
        "indicators": indicator_index(sem),
        "note": (
            "Name the indicators you want (WHERE indicator IN (...)) and the columns of the entity relation, not *: "
            "a query that needs a value the pipelines do not store works the whole space out from the visits. "
            "Bands (red/yellow/insufficient/not credible/not in app) come only from workflow_run_indicators."
        ),
    }
