"""The ``sem_*`` relations read from the rows a workflow's pipelines already stored.

Working the indicators out from ``visits`` opens every form again: about ten seconds over 60,000
visits. The workflow's own pipelines hold most of the same values already, one row per entity
(KMC's ``children``) or per visit (``visits``), and a query over those takes about a second. So a
query naming a ``sem_*`` relation reads the stored rows when it can, and the visits when it cannot.

**Never on trust.** A pipeline field and a registry value of the same name are two definitions, and
nothing makes them agree. So before any stored value is used, a background check (``check``) works
out every per-entity value BOTH ways over the data as it stands and keeps the ones equal for every
single entity. Everything above that level -- properties, indicators, grains, suppression -- is the
same compiled SQL either way, so equal inputs give the same answer.

The record of a check is keyed on exactly what it compared: the registry, each pipeline's whole
definition, and which copy of the visits and of each pipeline's rows was there. When any of them
moves, the record no longer applies and queries read the visits until the next check. A value that
depends on the report date is never taken from stored rows, and an ``as_of`` before the last visit
reads the visits, because the stored rows were built from all of them.

What a query needs is read from its SQL (``needs``). A column it names and is not given makes the
statement fail, and ``service.query`` then reads every field. One it reads without naming (a star, a
position) or a row it counts would only change the answer, so whatever ``needs`` cannot follow with
certainty needs everything.
"""

from __future__ import annotations

import copy
import dataclasses
import datetime as dt
import functools
import hashlib
import json
import logging
import re
from dataclasses import dataclass, field, replace
from typing import Any

from django.core.cache import cache
from django.db.models import Count, Max, Min
from django.utils import timezone

from . import engine, pipelines, semantic_relations

logger = logging.getLogger(__name__)

#: Part of every record's key: raise it when what is compared, or how, changes.
CHECK_VERSION = 4
CHECK_TIMEOUT_MS = 180_000
#: A record outlives the longest a pipeline's rows are held (a working day).
RECORD_SECONDS = 26 * 3600
#: A check that could not run is not tried again for this long.
FAILED_SECONDS = 30 * 60
CHECKING_SECONDS = 10 * 60

_RECORD = "labsdata:stored-indicators:{}"
_CHECKING = "labsdata:stored-indicators:checking:{}"

#: The entity's worker, among the per-entity values compared.
USERNAME = "@username"

_ENTITY, _VISIT = "stored_entity", "stored_visit"
_RAW = "stored_fields"

#: Postgres type OID -> the type a stored JSON value is read back as.
_TYPE_NAMES = {
    20: "bigint",
    21: "bigint",
    23: "integer",
    700: "double precision",
    701: "double precision",
    1700: "numeric",
    1082: "date",
    1114: "timestamp",
    1184: "timestamptz",
    16: "boolean",
    25: "text",
    1043: "text",
    705: "text",
}
_NUMBERS = frozenset({"bigint", "integer", "double precision", "numeric"})

#: Columns a stored visit row carries beside its fields.
_VISIT_BASE = ("visit_id", "username", "visit_date", "status", "deliver_unit", "entity_id", "entity_name")


# --- the registry's per-entity values, and what each reads -----------------------------------


@functools.lru_cache(maxsize=4096)
def _columns(fragment: str) -> frozenset[str]:
    from connect_labs.semantic.compiler import fragment_columns

    # A registry constant (:WMIN) is a literal by the time it runs; here any literal will do.
    return frozenset(fragment_columns(re.sub(r"(?<!:):[A-Za-z][A-Za-z0-9_]*", "0", fragment)))


def _words(sql: str) -> set[str]:
    return set(re.findall(r"\b([a-z_][a-z0-9_]*)\b", sql or ""))


@dataclass
class Sources:
    """The stored rows a registry's values could come from, and what each registry value reads."""

    sem: semantic_relations.SemanticRelations
    model: Any
    #: One row per entity, keyed as the registry keys it; one row per visit, carrying the key.
    entity: pipelines.PipelineRelation | None
    visit: pipelines.PipelineRelation | None

    @property
    def relations(self) -> list[pipelines.PipelineRelation]:
        return [r for r in (self.entity, self.visit) if r is not None]

    @property
    def series(self) -> dict | None:
        return self.sem.props_doc.get("weight_series") or None

    @property
    def entity_home(self) -> tuple[str, int] | None:
        return self.entity.home if self.entity else None

    @functools.cached_property
    def aggregates(self) -> dict[str, str]:
        return {a["name"]: a["sql"] for a in self.sem.props_doc.get("aggregates") or []}

    @functools.cached_property
    def derived(self) -> dict[str, str]:
        return {d["name"]: d["sql"] for d in (self.series or {}).get("derived") or []}

    @functools.cached_property
    def leaves(self) -> list[str]:
        """Every per-entity value the registry reads from the visits, by name."""
        return [USERNAME, *self.aggregates, *self.derived]

    @functools.cached_property
    def visit_columns(self) -> dict[str, Any]:
        return {c.name: c for c in self.model.visit_columns}

    @functools.cached_property
    def lookup_columns(self) -> set[str]:
        """The visit columns drawn from another pipeline's own rows."""
        near = {lookup.near_other.name for lookup in self.model.lookups if lookup.near_other}
        return near.union(*(lookup.fields for lookup in self.model.lookups))

    @functools.cached_property
    def pipeline_fields(self) -> set[str]:
        """What the extraction itself makes, before the registry's visit columns are added."""
        fields = getattr(self.sem.pipeline_config, "fields", None) or []
        return {f.name for f in fields} | set(self.sem.extra_fields or {}) | set(_VISIT_BASE)

    def fields_of(self, columns, _seen: frozenset = frozenset()) -> set[str] | None:
        """The pipeline fields (and base columns) behind some visit columns; None when one is
        worked out across visits, or joined from another pipeline's rows."""
        from connect_labs.semantic.layer1 import _reads
        from connect_labs.semantic.model import WINDOW_KINDS

        out: set[str] = set()
        for name in columns:
            if name in self.lookup_columns:
                return None
            col = self.visit_columns.get(name)
            if col is None or name in _seen:
                out.add(name)
                continue
            if col.kind in WINDOW_KINDS:
                return None
            below = self.fields_of(_reads(col), _seen | {name})
            if below is None:
                return None
            # A visit column reads the pipeline's own field, even one another visit column hides.
            out |= below | (_reads(col) & self.pipeline_fields)
        return out

    def columns_behind(self, columns) -> set[str]:
        """The registry's visit columns among ``columns``, and those they read in turn."""
        from connect_labs.semantic.layer1 import _reads

        out: set[str] = set()
        todo = set(columns)
        while todo:
            col = self.visit_columns.get(todo.pop())
            if col is not None and col.name not in out:
                out.add(col.name)
                todo |= _reads(col)
        return out

    def series_columns(self) -> set[str]:
        """The visit columns a weight series reads: its value, its rule, and its seed reading."""
        from connect_labs.semantic.compiler import _SQL_WORDS

        ws = self.series or {}
        seed = ws.get("seed_reading") or {}
        columns = {self.model.value_column, seed.get("day"), seed.get("value")}
        columns |= _words((seed.get("exclude") or "").lower()) - _SQL_WORDS
        columns |= _columns(ws["valid"]) if ws.get("valid") else set()
        return {c for c in columns if c}

    def on_a_visit(self, added=frozenset()) -> set[str]:
        """What a stored visit row carries, with ``added`` as if the pipeline had them too."""
        if self.visit is None:
            return set()
        return set(self.visit.field_names) | set(_VISIT_BASE) | set(added)

    def visit_fields_missing(self, leaf: str) -> set[str] | None:
        """The pipeline fields a stored visit row lacks to work ``leaf`` out; None when no field
        could make it possible."""
        sql = self.aggregates.get(leaf) or self.derived.get(leaf) or ""
        if self.visit is None or _reads_as_of(sql):
            return None
        if leaf == USERNAME:
            return set()
        if leaf in self.derived:
            if (self.series or {}).get("plausibility"):
                return None
            held = self.on_a_visit() | set(self.entity.field_names if self.entity else ())
            needed = self.fields_of(self.series_columns())
        else:
            held = self.on_a_visit()
            needed = self.fields_of(_columns(sql))
        return None if needed is None else needed - held


def _reads_as_of(sql: str) -> bool:
    return bool(re.search(r"(?<!:):as_of\b", sql or ""))


def sources(sem, relations) -> Sources | None:
    """The stored rows that could feed ``sem``'s registry, or None when there are none."""
    from connect_labs.semantic import legacy
    from connect_labs.semantic.model import resolve_model

    if sem is None or not relations or legacy.predates_model(sem.props_doc):
        return None
    model = resolve_model(sem.props_doc)
    # Rows stored per visit are kept unfiltered: the pipeline's filter is applied when they are read,
    # and nothing here applies it.
    if _filtered_when_read(sem.pipeline_config):
        return None
    entity = next((r for r in relations if r.stage == "entity" and r.alias == model.entity_pipeline), None)
    if entity is not None and getattr(sem.pipeline_config, "linking_field", None) != model.key:
        entity = None
    keyed = [
        r
        for r in relations
        if r.stage == "visit_level" and (model.key in r.field_names or model.key in ("entity_id", "username"))
    ]
    # The one the registry itself reads fields from, before any other.
    named = {model.entity_pipeline, *model.extra_fields.values()}
    keyed.sort(key=lambda r: r.alias not in named)
    visit = keyed[0] if keyed else None
    return Sources(sem, model, entity, visit) if entity or visit else None


def _filtered_when_read(config) -> bool:
    from connect_labs.labs.analysis.config import CacheStage

    return bool(getattr(config, "filters", None)) and config.terminal_stage != CacheStage.ENTITY


# --- the stored rows as Layer 1 and the entity rows ------------------------------------------


def _json(alias: str, name: str, as_text: bool) -> str:
    return f"{alias}.{_RAW} {'->>' if as_text else '->'} '{name}'"


def _typed(alias: str, name: str, kind: str) -> str:
    """A stored JSON field read back as ``kind``."""
    text = f"({_json(alias, name, True)})"
    if kind == "text":
        return text
    if kind in _NUMBERS:
        through = "::numeric" if kind in ("bigint", "integer") else ""
        return f"CASE WHEN jsonb_typeof({_json(alias, name, False)}) = 'number' THEN {text}{through}::{kind} END"
    if kind == "boolean":
        return f"CASE WHEN jsonb_typeof({_json(alias, name, False)}) = 'boolean' THEN {text}::boolean END"
    return f"NULLIF({text}, '')::{kind}"


def _constants(sem, as_of: str) -> dict:
    return {**(sem.props_doc.get("constants") or {}), "as_of": as_of}


@dataclass(frozen=True)
class Value:
    """One way of reading a per-entity value from stored rows."""

    #: "entity": an expression over the entity row; "visit": an aggregate over its visits;
    #: "series": worked out by the registry's own series, over the stored visits.
    source: str
    sql: str = ""


def candidates(src: Sources, layer1_types: dict[str, str], leaf_types: dict[str, str]) -> dict[str, list[Value]]:
    """The ways each per-entity value might be read from stored rows, cheapest first. Only
    guesses: ``check`` keeps the ones that match."""
    from connect_labs.semantic.compiler import _subst_constants, _worker_sql

    constants = _constants(src.sem, "CURRENT_DATE")
    out: dict[str, list[Value]] = {}
    for leaf in src.leaves:
        kind = leaf_types.get(leaf)
        if kind is None:
            continue
        raw = src.aggregates.get(leaf) or src.derived.get(leaf) or ""
        if _reads_as_of(raw):
            continue
        found: list[Value] = []
        on_visits = src.visit_fields_missing(leaf) == set()
        if leaf in src.derived:
            if on_visits:
                found.append(Value("series"))
        elif leaf == USERNAME:
            if src.entity:
                found.append(Value("entity", "e.username"))
            if on_visits:
                found.append(Value("visit", _worker_sql(src.model)))
        else:
            sql = " ".join(_subst_constants(raw, constants).split())
            if src.entity:
                found += [Value("entity", s) for s in _from_entity_row(src, sql, kind, layer1_types)]
            if on_visits and _typeable(src, _columns(raw), layer1_types):
                found.append(Value("visit", sql))
        if found:
            out[leaf] = found
    return out


def _typeable(src: Sources, columns, layer1_types: dict[str, str]) -> bool:
    fields = src.fields_of(columns) or set()
    return all(f in _VISIT_BASE or layer1_types.get(f) for f in fields)


_COUNT_WHERE = re.compile(r"COUNT\(\*\) FILTER \(WHERE (.*)\)\Z", re.IGNORECASE)


def _from_entity_row(src: Sources, sql: str, kind: str, layer1_types: dict[str, str]) -> list[str]:
    """An aggregate over visits as the entity pipeline might already hold it."""
    from connect_labs.semantic.compiler import qualify_columns

    plain = sql.upper()
    if plain == "COUNT(*)":
        return ["e.total_visits"]
    if plain == "MIN(VISIT_DATE)":
        return ["e.first_visit_date"]
    if plain == "MAX(VISIT_DATE)":
        return ["e.last_visit_date"]
    columns = _columns(sql)
    ordered_only = "ARRAY_AGG(" in plain and not plain.startswith("(ARRAY_AGG(VISIT_DATE")
    if "visit_date" in columns and not ordered_only:
        return []
    if ordered_only:
        columns -= {"visit_date", "visit_id"}
    fields = src.fields_of(columns)
    if fields is None or len(fields) != 1:
        return []
    name = next(iter(fields))
    if name == "entity_name":
        return ["e.entity_name"]
    if name not in src.entity.field_names:
        return []
    if not plain.startswith("COUNT("):
        return [_typed("e", name, kind)]
    out = [f"COALESCE({_typed('e', name, 'bigint')}, 0)"]
    where = _COUNT_WHERE.match(sql)
    column = next(iter(columns)) if len(columns) == 1 else ""
    if where and layer1_types.get(column) == "text":
        # The field may be kept as the list of its answers: count the ones the rule matches.
        rule = re.sub(rf"\bel\.{re.escape(column)}\b", "el.answer", qualify_columns(where[1], "el", {column}))
        held = _json("e", name, False)
        out.append(
            f"CASE WHEN jsonb_typeof({held}) = 'array' THEN "
            f"(SELECT COUNT(*) FROM jsonb_array_elements_text({held}) AS el(answer) WHERE {rule}) ELSE 0 END"
        )
    return out


def visits_body(src: Sources, layer1_types: dict[str, str], wanted: set[str] | None = None) -> str:
    """Layer 1's ``visits`` from the stored visit rows: ``wanted`` columns (None: every one they
    can give), typed as the extraction types them, with the registry's own visit columns. A
    field only the entity row carries (a registration weight, for a series' seed) rides along."""
    from connect_labs.semantic.layer1 import visit_columns_sql

    key = src.model.key
    held = src.on_a_visit()
    if wanted is None:
        columns = [c for c in src.model.visit_columns if (f := src.fields_of([c.name])) is not None and f <= held]
        fields = (held | (src.series_columns() if src.series else set())) - set(_VISIT_BASE)
    else:
        columns = _with_inputs(src, wanted)
        fields = {f for c in wanted for f in (src.fields_of([c]) or set())} - set(_VISIT_BASE)
    if key not in _VISIT_BASE:
        fields.add(key)
    entity_fields = set(src.entity.field_names) if src.entity else set()
    terms, joined = [], False
    for f in sorted(fields):
        kind = layer1_types.get(f) or ("text" if f == key else None)
        if kind is None:
            continue
        if f in src.visit.field_names:
            terms.append(f"{_typed('s', f, kind)} AS {f}")
        elif f in entity_fields:
            terms.append(f"{_typed('e', f, kind)} AS {f}")
            joined = True
    made = {t.rsplit(" AS ", 1)[1] for t in terms} | set(_VISIT_BASE)
    columns = [c for c in columns if (src.fields_of([c.name]) or {""}) <= made]
    key_sql = f"s.{key}" if key in _VISIT_BASE else _json("s", key, True)
    # One key, not two: given both, Postgres may match on the opportunity alone and then compare every
    # visit with every entity of it, which takes minutes on a large opportunity.
    join = (
        f"\n  LEFT JOIN {_ENTITY} e ON e.opportunity_id || '|' || e.entity_id = s.opportunity_id || '|' || ({key_sql})"
    )
    base = ", ".join(f"s.{c}" for c in _VISIT_BASE)
    return f"""SELECT x.*{visit_columns_sql(columns)}
FROM (
  SELECT s.opportunity_id, {', '.join([base, *terms])}
  FROM {_VISIT} s{join if joined else ''}
  WHERE s.visit_date IS NOT NULL
) x"""


def _with_inputs(src: Sources, wanted: set[str]) -> list:
    """The registry's visit columns among ``wanted``, in the registry's order."""
    return [c for c in src.model.visit_columns if c.name in wanted]


def entity_body(src: Sources, values: list[tuple[str, Value, str]]) -> str:
    """The entity rows (``visit_agg``): each ``(name, value, type)`` read as it says. One row per
    entity row, or per entity seen on a stored visit when there is no entity pipeline."""
    rid, key = src.model.row_id, src.model.key
    from_visits = [(n, v) for n, v, _k in values if v.source == "visit"]
    read = {n: f"v.{n}" if v.source == "visit" else v.sql for n, v, _k in values}
    cols = "".join(f",\n  ({read[n]})::{kind} AS {n}" for n, _v, kind in values)
    grouped = ""
    if from_visits or src.entity is None:
        aggs = "".join(f",\n    {v.sql} AS {n}" for n, v in from_visits)
        grouped = f"""(
    SELECT opportunity_id, {key} AS entity_key{aggs}
    FROM visits
    WHERE {key} IS NOT NULL
    GROUP BY opportunity_id, {key}
  ) v"""
    if src.entity is None:
        return (
            f"SELECT v.opportunity_id || '|' || v.entity_key AS {rid}, v.opportunity_id AS opportunity_id{cols}\n"
            f"FROM {grouped}"
        )
    join = (
        f"\n  LEFT JOIN {grouped} ON v.opportunity_id || '|' || v.entity_key = e.opportunity_id || '|' || e.entity_id"
    )
    return (
        f"SELECT e.opportunity_id || '|' || e.entity_id AS {rid}, e.opportunity_id AS opportunity_id{cols}\n"
        f"FROM {_ENTITY} e{join if grouped else ''}\nWHERE e.entity_id IS NOT NULL"
    )


def rows_cte(src: Sources, opps, now) -> tuple[str, list]:
    """The stored rows themselves, comma-led, for a WITH that has ``engine.visits_cte``."""
    sql, params = "", []
    for rel, name in ((src.entity, _ENTITY), (src.visit, _VISIT)):
        if rel is not None:
            part, part_params = engine.pipeline_cte(rel, name, [], opps, now, name=name, raw=_RAW)
            sql += "," + part
            params += part_params
    return sql, params


# --- which copy of the data is there ---------------------------------------------------------


@dataclass(frozen=True)
class State:
    """Which copies of the visits and of the pipelines' rows are being served now."""

    key: str
    #: The opportunities with visits whose pipeline rows are not current: relation -> ids.
    behind: dict
    last_visit: dt.date | None
    #: relation name -> when the oldest of its rows was built.
    built_at: dict


def _served(model, opp_ids, **where) -> dict[int, dict]:
    """The one generation served per opportunity (the largest ``visit_count``)."""
    out: dict[int, dict] = {}
    rows = (
        model.objects.filter(opportunity_id__in=opp_ids, visit_count__gt=0, **where)
        .values("opportunity_id", "visit_count")
        .annotate(n=Count("id"), last=Max("created_at"), first=Min("created_at"))
        .order_by("visit_count")
    )
    for r in rows:
        out[r["opportunity_id"]] = r
    return out


#: Set while a pipeline is read, not part of what its values mean.
_NOT_DEFINITION = frozenset({"api_key", "bearer_token", "authorization", "resolved_config_hash", "feeds_joins"})


def _definition(value):
    """A pipeline's configuration, whole, as plain data. ``get_config_hash`` leaves out what does not
    change a pipeline's own stored rows (its row filter), and the visits' answer depends on that too."""
    from connect_labs.labs.analysis.utils import function_identity

    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        names = [f.name for f in dataclasses.fields(value) if f.name not in _NOT_DEFINITION]
        return {n: _definition(getattr(value, n)) for n in names}
    if isinstance(value, dict):
        return {str(k): _definition(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_definition(v) for v in value]
    return function_identity(value) if callable(value) else value


def state(src: Sources, opps, now=None) -> State:
    from connect_labs.labs.analysis.backends.sql.models import RawVisitCache
    from connect_labs.labs.analysis.config import USER_VISITS_RAW_SLOT

    now = now or timezone.now()
    ids = sorted(int(o.id) for o in opps)
    visits = _served(RawVisitCache, ids, pipeline_id=USER_VISITS_RAW_SLOT)
    last = (
        RawVisitCache.objects.filter(opportunity_id__in=ids, pipeline_id=USER_VISITS_RAW_SLOT, visit_count__gt=0)
        .aggregate(d=Max("visit_date"))
        .get("d")
    )
    copies: dict[str, list] = {"visits": _copies(visits)}
    behind, built_at = {}, {}
    for rel in src.relations:
        rows = _served(
            pipelines._cache_model(rel.stage),
            ids,
            pipeline_id=rel.pipeline_id,
            config_hash=rel.config_hash,
            expires_at__gt=now,
        )
        missing = sorted(set(visits) - set(rows))
        if missing:
            behind[rel.name] = missing
        if rows:
            built_at[rel.name] = min(r["first"] for r in rows.values()).isoformat()
        copies[f"{rel.pipeline_id}:{rel.config_hash}"] = _copies(rows)
    read = [_definition(src.sem.pipeline_config), _definition(src.sem.extra_fields or {})]  # lookups' too
    parts = json.dumps(
        [CHECK_VERSION, ids, copies, src.sem.props_doc, read],
        sort_keys=True,
        default=str,
    )
    return State(hashlib.sha256(parts.encode()).hexdigest(), behind, last, built_at)


def _copies(served: dict[int, dict]) -> list:
    return [[o, r["visit_count"], r["n"], r["last"].isoformat()] for o, r in sorted(served.items())]


# --- the check -------------------------------------------------------------------------------


def check(src: Sources, opps) -> dict:
    """Work every per-entity value out both ways and keep the stored ones equal for every entity.
    Runs as the Data reader, over the same grants as a query. About as long as one live query."""
    from connect_labs.semantic.compiler import _build_ctes, _series_ctes, _subst_constants
    from connect_labs.semantic.layer1 import build_visit_sql

    sem, rid = src.sem, src.model.row_id
    now = timezone.now()
    # Today by the app's clock, as ``decide`` reads it: the database's own can be on another day.
    today = semantic_relations.as_of_sql(now.date())
    head, params = engine.visits_cte(opps)
    rows_sql, rows_params = rows_cte(src, opps, now)
    raw_cte = ",\nlabs_raw_visit_cache AS NOT MATERIALIZED (SELECT * FROM public.labs_raw_visit_cache)"
    head, params = f"WITH {head}{rows_sql}{raw_cte}", params + rows_params

    visit_sql = build_visit_sql(
        sem.pipeline_config, [o.id for o in opps], extra_fields=dict(sem.extra_fields or {}), props_doc=sem.props_doc
    )
    chain, _compiled = _build_ctes(sem.props_doc, sem.indicators_doc, visit_sql, today, sem.llo_map or None)
    names = {leaf: f"c{i}" for i, leaf in enumerate(src.leaves)}
    read = {
        leaf: "v.username" if leaf == USERNAME else f"{'w' if leaf in src.derived else 'v'}.{leaf}"
        for leaf in src.leaves
    }
    official = (
        f"{chain}\nSELECT v.{rid} AS entity_row, {', '.join(f'{read[x]} AS {n}' for x, n in names.items())}\n"
        f"FROM visit_agg v" + (f" LEFT JOIN weight_agg w USING ({rid})" if src.series else "")
    )

    def C(sql: str) -> str:
        return _subst_constants(sql, _constants(sem, today))

    def work(cursor) -> dict:
        def run(sql: str):
            sql = semantic_relations._HAVERSINE.sub("public.haversine_meters(", sql)
            # Every parameter is in ``head``; the rest is labs' own text, its % doubled.
            cursor.execute(head + sql.replace("%", "%%"), params)
            return cursor

        def types(sql: str) -> dict[str, str]:
            return {d[0]: _TYPE_NAMES[d[1]] for d in run(sql).description if d[1] in _TYPE_NAMES}

        engine.plan_for_fresh_rows(cursor)
        layer1 = types(f"\nSELECT * FROM (\n{visit_sql}\n) AS layer1 LIMIT 0")
        by_name = types(f"\nSELECT * FROM (\n{official}\n) AS official LIMIT 0")
        leaf_types = {leaf: by_name[n] for leaf, n in names.items() if n in by_name}
        ways = candidates(src, layer1, leaf_types)
        values, compared = [], []
        for leaf, found in ways.items():
            for i, value in enumerate(found):
                if value.source == "series":
                    compared.append((leaf, i, f"w.{leaf}"))
                else:
                    alias = f"{names[leaf]}_{i}"
                    values.append((alias, value, leaf_types[leaf]))
                    compared.append((leaf, i, f"a.{alias}"))
        if not compared:
            return {"values": {}, "layer1": layer1, "types": leaf_types, "entities": 0, "differs": []}
        with_series = any(v.source == "series" for found in ways.values() for v in found)
        visits = f"visits AS (\n{visits_body(src, layer1)}\n)," if src.visit else ""
        stored = (
            f"WITH {visits}{_series_ctes(src.series, C, src.model) if with_series else ''}\n"
            f"visit_agg AS (\n{entity_body(src, values)}\n)\n"
            f"SELECT a.{rid} AS entity_row, {', '.join(f'{sql} AS {names[x]}_{i}' for x, i, sql in compared)}\n"
            "FROM visit_agg a" + (f" LEFT JOIN weight_agg w ON w.{rid} = a.{rid}" if with_series else "")
        )
        tests = ", ".join(
            f"COUNT(*) FILTER (WHERE o.{names[leaf]} IS DISTINCT FROM s.{names[leaf]}_{i})"
            for leaf, i, _sql in compared
        )
        run(
            f",\nofficial AS MATERIALIZED (\n{official}\n),\nstored AS MATERIALIZED (\n{stored}\n)\n"
            "SELECT COUNT(*), COUNT(*) FILTER (WHERE o.entity_row IS NULL OR s.entity_row IS NULL), "
            f"{tests}\nFROM official o FULL JOIN stored s ON s.entity_row = o.entity_row"
        )
        entities, unmatched, *different = cursor.fetchone()
        kept: dict[str, int] = {}
        apart: dict[str, int] = {}
        if not unmatched:
            for (leaf, i, _sql), n in zip(compared, different):
                if not n:
                    kept.setdefault(leaf, i)
                apart[leaf] = min(n, apart.get(leaf, n))
        return {
            "values": kept,
            "layer1": layer1,
            "types": leaf_types,
            "entities": entities,
            "unmatched": unmatched,
            # Stored under a name that looks the same, and not the same value.
            "differs": sorted(leaf for leaf in ways if leaf not in kept),
            # For how many entities, at best.
            "apart": {leaf: n for leaf, n in apart.items() if n},
        }

    grants = engine.visit_grants(opps) + engine.pipeline_grants(opps, src.relations)
    return engine.run_sandboxed(work, grants, CHECK_TIMEOUT_MS)


def run_check(selection) -> dict:
    """Check ``selection`` and keep the record (``tasks.check_stored_indicators``). A report."""
    src = sources(getattr(selection, "semantic", None), selection.relations)
    if src is None:
        return {"skipped": "nothing_stored"}
    before = state(src, selection.opportunities)
    if before.behind:
        cache.delete(_CHECKING.format(before.key))
        return {"skipped": "not_built"}
    if cache.get(_RECORD.format(before.key)) is not None:
        return {"skipped": "checked"}
    try:
        record = {**check(src, selection.opportunities), "checked_at": timezone.now().isoformat()}
        ttl = RECORD_SECONDS
    except Exception as e:  # noqa: BLE001 -- queries go on reading the visits
        logger.warning("labsdata: stored indicators could not be checked", exc_info=True)
        record, ttl = {"failed": type(e).__name__, "values": {}}, FAILED_SECONDS
    # Rows replaced while it ran were compared half and half: only a check of one copy counts.
    if state(src, selection.opportunities).key == before.key:
        cache.set(_RECORD.format(before.key), record, ttl)
    cache.delete(_CHECKING.format(before.key))
    report = {k: record.get(k) for k in ("entities", "unmatched", "differs", "failed") if record.get(k)}
    logger.info("labsdata: stored indicators checked: %s values kept, %s", len(record["values"]), report)
    return {"kept": len(record["values"]), **report}


def request_check(src: Sources, st: State, user, space) -> bool:
    """Queue the check of this copy of the data, once. Never fails the read that asks."""
    from . import loads, tasks

    if not getattr(user, "pk", None) or st.behind:
        return False
    key = _CHECKING.format(st.key)
    if not cache.add(key, 1, CHECKING_SECONDS):
        return True
    try:
        tasks.check_stored_indicators.delay(user.pk, loads._reference(space))
        return True
    except Exception:  # noqa: BLE001 -- the visits answer meanwhile
        logger.warning("labsdata: could not queue the check of stored indicators", exc_info=True)
        cache.delete(key)
        return False


# --- what a query needs ----------------------------------------------------------------------


@dataclass(frozen=True)
class Needs:
    """Which measures and entity columns a query reads. None: every one."""

    measures: frozenset | None = frozenset()
    columns: frozenset | None = frozenset()


def needs(sql: str, sem) -> Needs:
    """What ``sql`` reads of ``sem``'s relations. Anything not plainly narrower is everything: a
    query given too little may run and answer wrongly."""
    import sqlglot
    from sqlglot import exp

    entity, indicators = sem.names
    everything = Needs(None, None)
    try:
        tree = sqlglot.parse_one(sql, read="postgres")
    except Exception:  # noqa: BLE001
        return everything
    if any((c.alias or "").lower() in sem.names for c in tree.find_all(exp.CTE)):
        return everything
    if any(str(j.args.get("method") or "").upper() == "NATURAL" for j in tree.find_all(exp.Join)):
        return everything
    if not _followed(tree, sem):
        return everything
    measures: frozenset | None = frozenset()
    columns: frozenset | None = frozenset()
    names = frozenset(i.name.lower() for i in tree.find_all(exp.Identifier))
    for table in tree.find_all(exp.Table):
        name = table.name.lower()
        if name not in (entity.lower(), indicators):
            continue
        select = table.find_ancestor(exp.Select)
        if name == indicators:
            where = select.args.get("where") if select is not None else None
            only = _only(where.this, (table.alias or name).lower(), sem) if where is not None else None
            measures = None if only is None or measures is None else measures | only
        elif _whole_row(tree, select, (table.alias or name).lower(), name):
            columns = None
        elif columns is not None:
            columns = names
    return Needs(measures, columns)


def _followed(tree, sem) -> bool:
    """Whether every read of ``sem``'s relations is by a name this module can match to them."""
    from sqlglot import exp

    if not isinstance(tree, exp.Query):
        return False
    named = {n.lower() for n in sem.names}
    known = {c["name"].lower() for c in semantic_relations.entity_columns(sem)}
    entities = {sem.entity.lower()}
    for i in tree.find_all(exp.Identifier):
        if i.name.lower() in named and not isinstance(i.parent, exp.Table) and i.arg_key != "table":
            return False  # neither a relation nor a column's qualifier: ``TABLE sem_baby``
    for alias in tree.find_all(exp.TableAlias):
        if isinstance(alias.this, exp.Identifier) and alias.this.quoted:
            return False  # "I" and i are two relations
    for sub in tree.find_all(exp.Subquery):
        if sub.alias and not isinstance(sub.this, exp.Select | exp.SetOperation):
            return False  # (a JOIN b) x: x.* is their columns
    for table in tree.find_all(exp.Table):
        if table.name.lower() in named:
            if table.args.get("alias") and table.args["alias"].columns:
                return False  # b(id, x): columns by position
            if table.name.lower() == sem.entity.lower():
                entities.add((table.alias or table.name).lower())
    # b.to_jsonb is to_jsonb(b): the whole row.
    return not any(
        c.table.lower() in entities and not isinstance(c.this, exp.Star) and c.name.lower() not in known
        for c in tree.find_all(exp.Column)
    )


def _whole_row(tree, select, alias: str, name: str) -> bool:
    """Whether a statement may read every column of the entity relation ``alias``."""
    from sqlglot import exp

    if select is None or any(isinstance(e, exp.Star) for e in select.expressions):
        return True
    for column in tree.find_all(exp.Column):
        if isinstance(column.this, exp.Star) and column.table.lower() in (alias, name):
            return True
        if not column.table and column.name.lower() in (alias, name):  # the row as one value
            return True
    return any(not isinstance(star.parent, exp.Column | exp.Count | exp.Select) for star in tree.find_all(exp.Star))


def _only(where, alias: str, sem) -> frozenset | None:
    """The measures a WHERE leaves of ``sem_indicators``; None when it does not say."""
    from sqlglot import exp

    if isinstance(where, exp.Paren):
        return _only(where.this, alias, sem)
    if isinstance(where, exp.And):
        left, right = _only(where.left, alias, sem), _only(where.right, alias, sem)
        return right if left is None else left if right is None else left & right
    if isinstance(where, exp.Or):
        left, right = _only(where.left, alias, sem), _only(where.right, alias, sem)
        return None if left is None or right is None else left | right

    def named(node) -> str | None:
        if isinstance(node, exp.Column) and node.table.lower() in ("", alias):
            return {"indicator": "indicator", "measure": "id", "title": "title"}.get(node.name.lower())
        return None

    def matching(what: str, test) -> frozenset:
        return frozenset(m["id"] for m in sem.catalog() if test(str(m.get(what) or "")))

    if isinstance(where, exp.EQ):
        for column, value in ((where.left, where.right), (where.right, where.left)):
            what = named(column)
            if what and isinstance(value, exp.Literal) and value.is_string:
                return matching(what, lambda have, want=value.this: have == want)
    if isinstance(where, exp.In) and where.expressions and named(where.this):
        if all(isinstance(e, exp.Literal) and e.is_string for e in where.expressions):
            wanted = {e.this for e in where.expressions}
            return matching(named(where.this), lambda have: have in wanted)
    if isinstance(where, exp.Like | exp.ILike) and named(where.this):
        pattern = where.expression
        if isinstance(pattern, exp.Literal) and pattern.is_string and "\\" not in pattern.this:
            # Case is ignored either way: too many measures is safe, too few is not.
            parts = "".join({"%": ".*", "_": "."}.get(ch, re.escape(ch)) for ch in pattern.this)
            rule = re.compile(parts, re.IGNORECASE | re.DOTALL)
            return matching(named(where.this), lambda have: bool(rule.fullmatch(have)))
    return None


@dataclass
class Cut:
    """The registry's documents cut to what a query reads, and the entity values that needs."""

    leaves: set[str]
    properties: set[str]
    measures: set[str]
    anchors: set[str]
    #: Set when the query needs something stored rows never serve.
    unsupported: str | None = None


def cut(src: Sources, need: Needs) -> Cut:
    from connect_labs.semantic.compiler import _CUBE_REF, _MEASURE_REF, anchor_month_column, month_anchors

    sem = src.sem
    by_name = {m["name"]: m for m in sem.indicators_doc.get("measures") or []}
    props = {p["name"]: p["sql"] for p in sem.props_doc.get("properties") or []}
    anchors = {anchor_month_column(n): (n, sql) for n, sql in month_anchors(sem.props_doc).items()}
    out = Cut(leaves={USERNAME}, properties=set(), measures=set(), anchors=set())

    asked = {m["id"] for m in sem.catalog()} if need.measures is None else set(need.measures)
    todo = [n for m in asked for n in (m, f"{m}_numerator", f"{m}_denominator") if n in by_name]
    columns = set(_words(src.model.cohort_date))
    while todo:
        name = todo.pop()
        if name in out.measures or name not in by_name:
            continue
        out.measures.add(name)
        m = by_name[name]
        if m.get("grain"):
            out.unsupported = "worker_day"
        for text in [m.get("sql") or "", *(f["sql"] for f in m.get("filters") or [])]:
            columns |= set(_CUBE_REF.findall(text))
            todo += _MEASURE_REF.findall(text)
    if need.columns is None:
        columns |= set(props) | set(anchors) | set(src.aggregates) | set(src.derived)
    else:
        columns |= need.columns
    plausible = {d.get("name") for d in ((src.series or {}).get("plausibility") or {}).get("derived") or []}
    seen: set[str] = set()
    while columns:
        name = columns.pop()
        if name in seen:
            continue
        seen.add(name)
        if name in props:
            out.properties.add(name)
            columns |= _words(props[name])
        elif name in anchors:
            out.anchors.add(anchors[name][0])
            columns |= _words(anchors[name][1])
        elif name in src.aggregates or name in src.derived:
            out.leaves.add(name)
        elif name in plausible:
            out.unsupported = "plausibility"
    return out


# --- a query's plan --------------------------------------------------------------------------


@dataclass
class Plan:
    """A query's ``sem_*`` relations over stored rows: what ``engine.compose_query`` writes."""

    src: Sources
    cut: Cut
    record: dict
    key: str
    opps: list = field(default_factory=list)
    #: Its rows may have been built seconds ago (``engine.plan_for_fresh_rows``).
    fresh_rows = True

    @property
    def used(self) -> Sources:
        """Only the pipelines this query reads."""
        visit = self.src.entity is None or any(v.source != "entity" for v in self.chosen.values())
        return self.src if visit else replace(self.src, visit=None)

    @functools.cached_property
    def chosen(self) -> dict[str, Value]:
        """How each entity value the query needs is read."""
        ways = candidates(self.src, self.record["layer1"], self.record["types"])
        return {leaf: ways[leaf][self.record["values"][leaf]] for leaf in sorted(self.cut.leaves)}

    def rows_cte(self, opps, now) -> tuple[str, list]:
        return rows_cte(self.used, opps, now)

    def semantic_ctes(self, opportunity_ids: list[int], as_of: str) -> str:
        from connect_labs.semantic.compiler import StoredRows

        src, types, chosen = self.used, self.record["types"], self.chosen
        rows = [
            ("username" if leaf == USERNAME else leaf, v, types[leaf])
            for leaf, v in chosen.items()
            if v.source != "series"
        ]
        visits = None
        if src.visit is not None:
            wanted: set[str] = set()
            for leaf, v in chosen.items():
                if v.source == "visit" and leaf != USERNAME:
                    wanted |= _columns(self.src.aggregates[leaf])
                elif v.source == "series":
                    wanted |= self.src.series_columns()
            visits = visits_body(src, self.record["layer1"], wanted)
        return semantic_relations.ctes(
            pruned(self.src, self.cut),
            opportunity_ids,
            as_of=as_of,
            stored=StoredRows(visits=visits, visit_agg=entity_body(src, rows)),
        )

    def still_current(self) -> bool:
        """Whether the copies it was made for are still the ones served."""
        return state(self.src, self.opps).key == self.key


@dataclass
class FromVisits:
    """A query's ``sem_*`` relations worked out from the visits, extracting only the form fields it
    needs: the registry's own definitions over fewer columns, so there is nothing to check. Most
    of the time over the visits goes on unpacking fields, and a query rarely needs a tenth."""

    #: The semantic binding cut to the query: its documents, and its pipelines' fields.
    sem: Any
    #: Read as any query over the visits is (``engine.plan_for_fresh_rows`` is for stored rows).
    fresh_rows = False

    def rows_cte(self, opps, now) -> tuple[str, list]:
        return "", []

    def semantic_ctes(self, opportunity_ids: list[int], as_of: str) -> str:
        return semantic_relations.ctes(self.sem, opportunity_ids, as_of=as_of)


def from_visits(sem, sql: str) -> FromVisits | None:
    """``sql``'s semantic relations over only the fields it needs, or None when it needs them all or
    the registry reads across visits or other pipelines (then nothing is left out)."""
    from connect_labs.semantic import legacy
    from connect_labs.semantic.model import resolve_model

    if legacy.predates_model(sem.props_doc) or not hasattr(sem.pipeline_config, "fields"):
        return None
    model = resolve_model(sem.props_doc)
    if model.lookups or model.worker_follows_visits or sem.pipeline_config.histograms:
        return None
    src = Sources(sem, model, None, None)
    need = needs(sql, sem)
    wanted = cut(src, need)
    if wanted.unsupported or (need.measures is None and need.columns is None):
        return None
    columns = {model.key}
    for leaf in wanted.leaves & set(src.aggregates):
        columns |= _columns(src.aggregates[leaf])
    if any(leaf in src.derived for leaf in wanted.leaves):
        columns |= src.series_columns()
    fields, named = src.fields_of(columns), src.columns_behind(columns)
    if fields is None:
        return None
    # A pipeline can filter its rows on one of its own fields, and the extraction ignores a filter
    # on a field it does not have (``query_builder._field_filter_predicates``).
    fields |= set(sem.pipeline_config.filters or {})
    small = pruned(src, wanted)
    doc = {**small.props_doc}
    if "visit_columns" in doc:
        doc["visit_columns"] = [c for c in doc["visit_columns"] if c.get("name") in named]
    config = replace(sem.pipeline_config, fields=[f for f in sem.pipeline_config.fields if f.name in fields])
    extra = {k: v for k, v in (sem.extra_fields or {}).items() if k in fields}
    return FromVisits(replace(small, props_doc=doc, pipeline_config=config, extra_fields=extra))


#: More fields than this to add is a rewrite of the pipeline, not a suggestion.
MOST_FIELDS = 5

#: The parts of a properties document the compiler reads. The rest is presentation.
_KEPT_SECTIONS = ("version", "entity", "visit_columns", "pipelines", "constants", "tables")


def pruned(src: Sources, needed: Cut):
    """``sem`` with its documents cut to ``needed``."""
    props, inds = src.sem.props_doc, src.sem.indicators_doc
    doc = {k: copy.deepcopy(props[k]) for k in _KEPT_SECTIONS if k in props}
    anchors = {n: s for n, s in (doc["entity"].get("month_anchors") or {}).items() if n in needed.anchors}
    doc["entity"].pop("month_anchors", None)
    if anchors:
        doc["entity"]["month_anchors"] = anchors
    doc["aggregates"] = [a for a in props.get("aggregates") or [] if a["name"] in needed.leaves]
    doc["properties"] = [
        {k: v for k, v in p.items() if k != "case_state"}
        for p in props.get("properties") or []
        if p["name"] in needed.properties
    ]
    derived = [d for d in (src.series or {}).get("derived") or [] if d["name"] in needed.leaves]
    if derived:
        doc["weight_series"] = {k: v for k, v in src.series.items() if k != "plausibility"} | {"derived": derived}
    measures = [m for m in inds.get("measures") or [] if m["name"] in needed.measures]
    return replace(
        src.sem,
        props_doc=doc,
        indicators_doc={**{k: v for k, v in inds.items() if k not in ("series", "display")}, "measures": measures},
        _catalog=[m for m in src.sem.catalog() if m["id"] in needed.measures],
    )


@dataclass(frozen=True)
class Decision:
    """How a query's ``sem_*`` relations are read, and why."""

    plan: Plan | None
    #: stored, or why not: unavailable, not_built, checking, failed, as_of, not_stored, differs,
    #: unsupported, did_not_run.
    reason: str
    state: State | None = None
    src: Sources | None = None
    #: The per-entity values the stored rows cannot give (``not_stored``).
    missing: tuple = ()
    #: Those the rows do hold, with another value than the registry's (``differs``; ``_apart``).
    apart: tuple = ()


def _apart(record: dict, wanted: dict[str, int]) -> tuple:
    """The ``wanted`` values stored under the registry's name that are not its value, the most
    wanted first: ``({"name", "entities", "of"}, ...)``."""
    held = record.get("apart") or {}
    names = sorted((leaf for leaf in wanted if leaf in held), key=lambda leaf: (-wanted[leaf], leaf))
    return tuple({"name": n, "entities": held[n], "of": record["entities"]} for n in names)


def decide(selection, sql: str, as_of=None, *, on_unchecked=None) -> Decision:
    """Whether ``sql``'s semantic relations can be read from stored rows now. ``on_unchecked`` is
    called with ``(sources, state)`` when this copy of the data has not been checked."""
    src = sources(getattr(selection, "semantic", None), getattr(selection, "relations", None))
    if src is None:
        return Decision(None, "unavailable")
    st = state(src, selection.opportunities)
    if st.behind:
        return Decision(None, "not_built", st, src)
    record = cache.get(_RECORD.format(st.key))
    if record is None:
        if on_unchecked:
            on_unchecked(src, st)
        return Decision(None, "checking", st, src)
    if record.get("failed"):
        return Decision(None, "failed", st, src)
    graded = dt.date.fromisoformat(str(as_of)[:10]) if as_of else timezone.now().date()
    if st.last_visit and graded < st.last_visit:
        return Decision(None, "as_of", st, src)
    wanted = cut(src, needs(sql, src.sem))
    if wanted.unsupported:
        return Decision(None, "unsupported", st, src)
    missing = tuple(sorted(wanted.leaves - set(record["values"])))
    if missing:
        apart = _apart(record, {leaf: 1 for leaf in missing})
        return Decision(None, "differs" if apart else "not_stored", st, src, missing, apart)
    return Decision(Plan(src, wanted, record, st.key, list(selection.opportunities)), "stored", st, src)


# --- which indicators are covered, and what would cover more ---------------------------------


def coverage(src: Sources, record: dict) -> dict:
    """Which indicators stored rows answer, and the pipeline fields that would let them answer
    more: ``{"stored": [...], "live": [...], "suggestion": {...} | None}`` (indicator ids). And
    ``differs``: the values that keep the most indicators from being read from the rows."""
    held = set(record.get("values") or {})
    stored, live, gains, blocks = [], [], {}, {}
    for m in src.sem.catalog():
        wanted = cut(src, Needs(frozenset({m["id"]}), frozenset()))
        short = wanted.leaves - held
        if not short and not wanted.unsupported:
            stored.append(m["indicator"])
            continue
        live.append(m["indicator"])
        for leaf in short:
            blocks[leaf] = blocks.get(leaf, 0) + 1
        if not wanted.unsupported and suggestion(src, short):
            gains[m["indicator"]] = short
    apart = list(_apart(record, blocks))[:MOST_FIELDS]
    return {"stored": stored, "live": live, "suggestion": _best(src, gains), "differs": apart}


def _best(src: Sources, gains: dict[str, set[str]]) -> dict | None:
    """The one change worth making: the most indicators for each field added. Every indicator
    at once would ask a pipeline's owner for a long list to gain the last few."""
    best = None
    for short in gains.values():
        more = suggestion(src, short)
        fields = set(more["add_fields"])
        gained = [i for i, s in gains.items() if set(suggestion(src, s)["add_fields"]) <= fields]
        rank = (len(gained) / len(fields), len(gained))
        if best is None or rank > best[0]:
            best = rank, {**more, "indicators": gained}
    return best[1] if best else None


def suggestion(src: Sources, missing) -> dict | None:
    """The fields that, copied from the entity pipeline into the visit-level one, would let stored
    rows give every ``missing`` value; None when that cannot be done, or not by these people."""
    if src.visit is None or not src.visit.home or not missing:
        return None
    offered, fields = addable(src), set()
    for leaf in missing:
        lacking = src.visit_fields_missing(leaf)
        # Nothing lacking means it was compared and differs: a field would not change that.
        if not lacking or not lacking <= offered:
            return None
        fields |= lacking
    if len(fields) > MOST_FIELDS:
        return None
    return {
        "pipeline": {"id": src.visit.pipeline_id, "name": src.visit.pipeline_name},
        "add_fields": sorted(fields),
        "copy_from": entity_pipeline(src),
    }


def addable(src: Sources) -> set[str]:
    """The entity pipeline's fields that SQL works out, so a visit-level pipeline can hold them."""
    from connect_labs.labs.analysis.backends.sql.query_builder import field_value_sql

    config = src.sem.pipeline_config
    return {f.name for f in getattr(config, "fields", None) or [] if field_value_sql(config, f.name) is not None}


def suggestible(src: Sources) -> set[str]:
    """Every field some ``suggestion`` could name: one that, copied across, gives an indicator's value."""
    offered = addable(src)
    lacking = [src.visit_fields_missing(leaf) or set() for leaf in src.leaves]
    return set().union(*(fields for fields in lacking if fields <= offered))


def entity_pipeline(src: Sources) -> dict | None:
    entry = next((p for p in src.sem.built_from if p.get("alias") == src.model.entity_pipeline), None)
    return {"id": entry.get("pipeline_id"), "name": entry.get("name"), "alias": entry.get("alias")} if entry else None


def overview(selection, *, on_unchecked=None) -> dict | None:
    """For ``data_describe`` and the page: whether the indicators can be read from stored rows
    now, which ones, and what would add more. None when the workflow stores nothing they read."""
    src = sources(getattr(selection, "semantic", None), getattr(selection, "relations", None))
    if src is None:
        return None
    st = state(src, selection.opportunities)
    pipes = [{"id": r.pipeline_id, "name": r.pipeline_name, "relation": r.name} for r in src.relations]
    base = {"pipelines": pipes, "indicators": len(src.sem.catalog())}
    if st.behind:
        return {**base, "state": "not_built"}
    record = cache.get(_RECORD.format(st.key))
    if record is None:
        if on_unchecked:
            on_unchecked(src, st)
        return {**base, "state": "checking"}
    if record.get("failed"):
        return {**base, "state": "failed"}
    return {**base, "state": "ready", "checked_at": record.get("checked_at"), **coverage(src, record)}
