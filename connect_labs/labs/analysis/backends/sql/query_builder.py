"""
SQL query builder for translating AnalysisPipelineConfig to SQL.

Translates field computations to PostgreSQL queries that:
1. Extract values from JSONB form_json
2. Apply transforms using SQL CASE statements
3. Aggregate using GROUP BY
4. Compute histograms
"""

import logging
import re
from dataclasses import dataclass

from django.db import connection

from connect_labs.labs.analysis.config import (
    RAW_VISIT_BASE_COLUMNS,
    RAW_VISIT_JSONB_BASE_COLUMNS,
    VISIT_SELECT_COLUMNS,
    AnalysisPipelineConfig,
    FieldComputation,
    GroupingSpec,
    HistogramComputation,
    JoinConfig,
)
from connect_labs.labs.analysis.utils import parse_list_match

logger = logging.getLogger(__name__)


# --- SQL-injection safety helpers -------------------------------------------
# This builder assembles SQL as f-strings from an AnalysisPipelineConfig that is
# derived verbatim from a user-supplied pipeline schema (field name/path/
# filter_value) and from entity/date/status query filters. Every user-derived
# value must pass through one of these before it reaches the query text.
#
# _sql_str: for values interpolated inside a single-quoted string literal
#   ('...'). Doubling the single quote is the standard escape under
#   standard_conforming_strings (PostgreSQL/Django default). Behavior-preserving
#   for quote-free values, and it also fixes latent breakage on legitimate values
#   that contain an apostrophe.
# _sql_ident: for values interpolated as an unquoted SQL identifier (a column
#   alias, `... as <name>`). Any value that isn't already a bare identifier would
#   have produced invalid SQL before this change, so validating here rejects only
#   already-broken or injected names — never a currently-working pipeline.


def _sql_str(value) -> str:
    return str(value).replace("'", "''")


_SQL_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*")


def _sql_ident(name) -> str:
    text = str(name)
    if not _SQL_IDENT_RE.fullmatch(text):
        raise ValueError(f"Unsafe SQL identifier (must be a bare column name): {name!r}")
    return text


def _pipeline_scope_where(opportunity_id: int, pipeline_id: int | None, *, alias: str = "") -> str:
    """SQL WHERE-fragment scoping a labs_raw_visit_cache read to one pipeline's slot.

    All extraction queries must include this — without filtering by
    pipeline_id we'd read another pipeline's rows for the same
    opportunity (#116). Pass `alias=""` for unqualified column refs in
    the outer query, or the alias name (e.g. "sub") for qualified refs
    inside correlated subqueries.

    Pass the RAW SLOT (`config.raw_slot_id`), not `config.pipeline_id`: a
    pipeline on the user_visits export reads the slot it shares with every
    other visits pipeline on the opportunity (#1921).

    pipeline_id=None matches the legacy/ad-hoc-caller slot (rows written
    by callers without a workflow definition id, where the column is
    NULL). The check is `IS NULL` rather than `= NULL` because SQL.
    """
    prefix = f"{alias}." if alias else ""
    # visit_count > 0 excludes an in-progress streaming generation (the
    # store_raw_visits_start sentinel writes rows under a NEGATIVE visit_count
    # until finalize flips them). The ORM readers have always excluded those
    # (get_raw_visits_queryset: visit_count__gt=0); this SQL path did not, so a
    # stream that never finalized -- a killed session, a timed-out request --
    # left a complete second copy of the opp's visits that every extraction
    # read alongside the real one. Downstream that is a duplicate visit_id in
    # ComputedVisitCache's batch, which the unique constraint rejects and the
    # store reports as "Concurrent write ... another run is in flight" -- on
    # every request, for every workflow on that opportunity, for the sentinel
    # rows' whole TTL. Seen live on opp 10019 / pipeline 5109 (2026-09-10):
    # 11,619 rows under visit_count=-70363748 next to 11,619 finalized ones.
    if pipeline_id is None:
        return (
            f"{prefix}opportunity_id = {opportunity_id} AND {prefix}pipeline_id IS NULL "
            f"AND {prefix}visit_count > 0"
        )
    return (
        f"{prefix}opportunity_id = {opportunity_id} AND {prefix}pipeline_id = {pipeline_id} "
        f"AND {prefix}visit_count > 0"
    )


def _date_window_where(config: AnalysisPipelineConfig, *, alias: str = "") -> str:
    """SQL WHERE-fragment restricting visits to config's half-open [date_from,
    date_to) window, or "" when neither bound is set.

    Returns a leading-" AND " fragment so callers can append it directly to an
    existing WHERE clause. The window is half-open — `>= date_from AND <
    date_to` — so back-to-back periods (week N ending == week N+1 starting) do
    not double-count the boundary day.

    SAFETY: both bounds are parsed through `date.fromisoformat`, so only a
    validated literal `YYYY-MM-DD` is ever interpolated into SQL. A malformed
    or empty bound contributes no predicate (fails open to "no bound on that
    side"). The bounds originate server-side from a run's period, never from
    user free-text, but this keeps the builder injection-proof regardless.
    """
    from datetime import date as _date

    def _parse(s: str):
        if not s or not isinstance(s, str):
            return None
        try:
            return _date.fromisoformat(s[:10])
        except ValueError:
            return None

    lo = _parse(getattr(config, "date_from", ""))
    hi = _parse(getattr(config, "date_to", ""))
    prefix = f"{alias}." if alias else ""
    parts = []
    if lo is not None:
        parts.append(f"{prefix}visit_date >= '{lo.isoformat()}'")
    if hi is not None:
        parts.append(f"{prefix}visit_date < '{hi.isoformat()}'")
    return (" AND " + " AND ".join(parts)) if parts else ""


def _jsonb_path_to_sql(path: str, column: str = "form_json") -> str:
    """
    Convert a dot-notation path to PostgreSQL JSONB extraction.

    Example: "form.case.update.muac_cm" -> "form_json->'form'->'case'->'update'->>'muac_cm"

    A segment `name[key=value]` picks an item out of a list by a key's value (see
    `utils.parse_list_match`); such a path compiles to one jsonpath query instead.
    Every other path compiles exactly as before.
    """
    parts = path.split(".")
    if not parts:
        return "NULL"
    if any(parse_list_match(p) for p in parts):
        return _jsonpath_to_sql(parts, column)

    sql_parts = [column]
    for i, part in enumerate(parts):
        if i == len(parts) - 1:
            sql_parts.append(f"->>'{_sql_str(part)}'")
        else:
            sql_parts.append(f"->'{_sql_str(part)}'")

    return "".join(sql_parts)


def _jsonpath_key(name: str) -> str:
    """A key as a quoted jsonpath member: backslash and double quote escaped."""
    return '"' + name.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _jsonpath_query(column: str, path: str) -> str:
    """jsonb_path_query_first over a strict jsonpath, errors silenced (see below)."""
    return f"jsonb_path_query_first({column}, '{_sql_str(path)}', '{{}}', true)"


def _jsonpath_to_sql(parts: list[str], column: str) -> str:
    """A path with `name[key=value]` segments as jsonpath queries, read as text.

    `user_data.claim_limits[payment_unit=994].max_visits` ->
    jsonb_path_query_first(
        jsonb_path_query_first(form_json,
            'strict $."user_data"."claim_limits"[*] ? (@."payment_unit" == 994 || @."payment_unit" == "994")',
            '{}', true),
        'strict $."max_visits"', '{}', true)
    #>> '{}'

    The ITEM is selected first and the rest of the path is read from it, so the
    first matching item is the one read, as `extract_json_path` does: one query over
    the whole path would return the first COMPLETE result, skipping a matching item
    that lacks the later field and reading a later one.

    A numeric value matches a JSON number or the same digits as a string, as
    `utils.list_item_matches` does; any other value matches a string. The value and
    key are restricted by `utils.LIST_MATCH_SEGMENT` to letters, digits, `_` and `-`,
    and every literal still goes through _sql_str. `#>> '{}'` returns a scalar as
    text and an object as its JSON text, the same as `->>` does for a key.

    STRICT, with errors silenced (the `true`): lax mode wraps a non-list in a list,
    unwraps a list under a key and compares inside a list-valued key, so it would
    read a value where `extract_json_path` walks only dicts and lists and returns
    None. Strict raises on any such shape mismatch, and silent turns that into NULL
    -- the same answer the Python side gives.
    """
    at = next((i for i, part in enumerate(parts) if parse_list_match(part)), None)
    if at is None:
        path = "strict $" + "".join("." + _jsonpath_key(part) for part in parts)
        return f"{_jsonpath_query(column, path)} #>> '{{}}'"
    name, key, value = parse_list_match(parts[at])
    member = "@." + _jsonpath_key(key)
    if re.fullmatch(r"-?[0-9]+", value):
        cond = f'{member} == {int(value)} || {member} == "{value}"'
    else:
        cond = f'{member} == "{value}"'
    prefix = "".join("." + _jsonpath_key(part) for part in parts[:at])
    item = _jsonpath_query(column, f"strict ${prefix}.{_jsonpath_key(name)}[*] ? ({cond})")
    rest = parts[at + 1 :]
    if not rest:
        return f"{item} #>> '{{}}'"
    return _jsonpath_to_sql(rest, item)


def _build_join_subquery(joins: list[JoinConfig], opportunity_id: int, pipeline_id: int | None) -> str:
    """Build a parenthesized subquery that mirrors labs_raw_visit_cache, with
    each join's fields injected into form_json under `joined.<from_alias>.<field>`.

    Designed to be substituted everywhere `labs_raw_visit_cache` appears in a
    query, including correlated subqueries that reference column-qualified names
    like `labs_raw_visit_cache.opportunity_id` and `sub.username`. The returned
    string is a parenthesized SELECT that the caller MUST alias.

    Each join LEFT JOINs labs_computed_visit_cache filtered by the joined
    pipeline's `resolved_config_hash`, pre-aggregated by remote_key_field via
    DISTINCT ON to prevent row blow-up if multiple cache rows share the same
    join key (e.g., a mother with two registration forms — we keep the latest).

    pipeline_id scopes the inner read of labs_raw_visit_cache so JOIN-extension
    only sees rows from THIS pipeline's slot. Without it, multiple pipelines
    sharing an opportunity would commingle visits in the joined source.
    """
    join_clauses = []
    join_obj_kvs = []  # for outer jsonb_build_object building `joined`

    for j in joins:
        if not j.resolved_config_hash:
            raise ValueError(
                f"JoinConfig from_alias={j.from_alias!r}: resolved_config_hash not set; "
                "the orchestration layer must populate it before SQL build."
            )

        cache_alias = f"_jcache_{_sql_ident(j.from_alias)}"

        # Per-row joined object keyed by output names — built from the
        # pre-aggregated subquery's pre-sliced JSONB column.
        kv_pairs = [
            f"'{_sql_str(jf['name'])}', {cache_alias}.computed_fields_json->'{_sql_str(jf['name'])}'"
            for jf in j.fields
        ]
        per_alias_object = f"COALESCE(jsonb_build_object({', '.join(kv_pairs)}), '{{}}'::jsonb)"
        join_obj_kvs.append(f"'{_sql_str(j.from_alias)}', {per_alias_object}")

        # Local key extraction (JSONB path on the visit's form_json).
        local_key_sql = _jsonb_path_to_sql(j.local_key, "rv.form_json")

        # Pre-aggregate the joined cache by remote_key_field; pick the latest
        # per key so multiple cache rows for the same key don't multiply visit rows.
        # Build a sliced JSONB object containing only the requested fields.
        remote_kv_pairs = [f"'{_sql_str(jf['name'])}', computed_fields->'{_sql_str(jf['from'])}'" for jf in j.fields]
        remote_obj = f"jsonb_build_object({', '.join(remote_kv_pairs)})"

        _remote_key = _sql_str(j.remote_key_field)
        join_clauses.append(f"""LEFT JOIN (
                SELECT DISTINCT ON (computed_fields->>'{_remote_key}')
                    computed_fields->>'{_remote_key}' AS join_key,
                    {remote_obj} AS computed_fields_json
                FROM labs_computed_visit_cache
                WHERE opportunity_id = {opportunity_id}
                  AND config_hash = '{_sql_str(j.resolved_config_hash)}'
                  AND computed_fields->>'{_remote_key}' IS NOT NULL
                ORDER BY
                    computed_fields->>'{_remote_key}',
                    visit_date DESC NULLS LAST,
                    visit_id DESC
            ) {cache_alias}
                ON {cache_alias}.join_key = {local_key_sql}""")

    joined_object = f"jsonb_build_object({', '.join(join_obj_kvs)})"
    join_clauses_sql = "\n            ".join(join_clauses)

    # SELECT the same columns as labs_raw_visit_cache so callers see no
    # difference except form_json now contains a `joined` key. We list every
    # column explicitly because `rv.*` would collide with our replaced
    # form_json. Order matches the model definition.
    return f"""(
            SELECT
                rv.opportunity_id,
                rv.pipeline_id,
                rv.visit_count,
                rv.expires_at,
                rv.created_at,
                rv.visit_id,
                rv.username,
                rv.deliver_unit,
                rv.deliver_unit_id,
                rv.entity_id,
                rv.entity_name,
                rv.visit_date,
                rv.status,
                rv.reason,
                rv.location,
                rv.flagged,
                rv.flag_reason,
                jsonb_set(
                    COALESCE(rv.form_json, '{{}}'::jsonb),
                    '{{joined}}',
                    {joined_object},
                    true
                ) AS form_json,
                rv.completed_work,
                rv.status_modified_date,
                rv.review_status,
                rv.review_created_on,
                rv.justification,
                rv.date_created,
                rv.completed_work_id,
                rv.images
            FROM labs_raw_visit_cache rv
            {join_clauses_sql}
            WHERE {_pipeline_scope_where(opportunity_id, pipeline_id, alias="rv")}
        )"""


_JOINED_VISITS_CTE = "_visits_with_joins"


def _visit_source_sql(config: AnalysisPipelineConfig, opportunity_id: int) -> str:
    """Return the FROM-source token for visit reads inside aggregation queries.

    No joins → the literal table name `labs_raw_visit_cache`.
    With joins → the CTE alias `_visits_with_joins` (the CTE itself is
    emitted by `build_flw_aggregation_query` so it materializes once).

    The CTE indirection matters at scale: without it, every inner
    correlated subquery (per FLW × per field) re-executes the
    LEFT JOIN to `labs_computed_visit_cache`, blowing query time
    from seconds to tens of minutes. With CTE materialization the
    JOIN runs once and is hash-probed by the inner aggregations.

    Caller still aliases this token like `FROM {source} AS labs_raw_visit_cache`
    or `FROM {source} sub`; both work whether the source is a real table
    name or a CTE alias.
    """
    if not config.joins:
        return "labs_raw_visit_cache"
    return _JOINED_VISITS_CTE


def _visit_source_cte_body(config: AnalysisPipelineConfig, opportunity_id: int) -> str | None:
    """Return the CTE body for the join-extended visit source, or None.

    Used by `build_flw_aggregation_query` (and other top-level builders) to
    emit a `WITH _visits_with_joins AS MATERIALIZED (...)` prologue when
    joins are configured. None when there are no joins.

    The raw slot from `config.raw_slot_id` scopes the inner read of
    labs_raw_visit_cache so the JOIN-extended view only includes rows
    from this pipeline's slot.
    """
    if not config.joins:
        return None
    # `_build_join_subquery` wraps its SELECT in parens so it can be used as
    # a `FROM (subquery)` token. CTE bodies don't take outer parens — strip them.
    body = _build_join_subquery(config.joins, opportunity_id, config.raw_slot_id).strip()
    if body.startswith("(") and body.endswith(")"):
        body = body[1:-1].strip()
    return body


def _visit_passthrough_select(column: str) -> str:
    """SELECT expression for one base visit column.

    Two of the columns #1198 added are not plain scalars: `flag_reason` is JSONB
    and `date_created` a timestamp. Both end up in `computed_fields`, a JSONField
    written straight from the cursor row, so a `datetime` there would fail to
    serialize. Casting `date_created` to ISO text at the SELECT keeps the whole
    path JSON-clean and hands render code the string it wanted anyway.
    """
    if column == "date_created":
        return "to_char(date_created AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SSOF:00') AS date_created"
    return column


def _jsonb_base_column_text_sql(column: str) -> str:
    """Text of a JSONB base column's LOGICAL value, NULL when it holds nothing.

    `NULLIF(col::text, '')` — what a base column compiled to before — is wrong
    on a JSONB column in both directions, and silently:

    * `{}` serializes to the two-character string `'{}'`, which is not empty, so
      `COUNT` counted every visit whose `flag_reason` was the empty default.
      Measured on labs opp 10065: a `count` over `flag_reason` returned each
      worker's `total_visits` (235 / 315 / 260) where the truth was 17 / 9 / 11.
    * a JSON string serializes WITH its quotes, so
      `TRIM(col) = 'response_pattern_outlier'` could never match a row holding
      `"response_pattern_outlier"`.

    `#>> '{}'` extracts the value at the empty path: for a scalar the unquoted
    value, for an object or array the canonical serialization, and for JSON
    `null` a SQL NULL. Emptiness is then the union of what a form path has
    always reported as absent — SQL NULL, JSON null, an empty text value —
    plus `{}` and `[]`, which is how "nothing here" is actually stored in these
    columns.

    Where emptiness stops is a decision, not an accident: a zero-length object
    or array is ABSENT, while `0`, `false` and `""`-inside-a-container are
    values and stay PRESENT. Treating a zero-valued scalar as an absence would
    be the same class of silent wrongness pointing the other way.

    The emptiness test is jsonb equality against the two literals rather than
    `jsonb_typeof(...) = 'array' AND jsonb_array_length(...) = 0`, which would
    be a worse bug than the one being fixed: `jsonb_array_length` RAISES on a
    non-array, and Postgres does not guarantee that the `AND` guarding it is
    evaluated first — the planner may reorder. Equality is total over jsonb and
    cannot raise on any input, so there is no ordering to get right.

    See dimagi-internal/ace#2431.
    """
    return f"NULLIF(CASE WHEN {column} IN ('{{}}'::jsonb, '[]'::jsonb) THEN NULL ELSE {column} #>> '{{}}' END, '')"


def _base_column_text_sql(column: str) -> str:
    """Text of a base column on labs_raw_visit_cache, JSONB-aware.

    Non-JSONB columns keep the exact `NULLIF(col::text, '')` they have always
    emitted — this is the shared expression behind every dashboard field, so
    only the JSONB subset changes shape.
    """
    if column in RAW_VISIT_JSONB_BASE_COLUMNS:
        return _jsonb_base_column_text_sql(column)
    return f"NULLIF({column}::text, '')"


def _filter_path_to_sql(path: str, column: str = "form_json") -> str:
    """Value SQL for a singular `filter_path`.

    The plural `filter_paths` form resolves through `_paths_to_coalesce_sql`,
    which has special-cased base columns since #1198. The singular form did not:
    it compiled every name against form_json, so `filter_path: "status"`
    compared `form_json->>'status'` — always NULL — and zeroed every row instead
    of filtering them. `_entity_stage_filters_where`'s docstring already
    described that defect; ace#2431 hit it through `flag_reason`, where it read
    as "the filter matches nothing" on every row.

    A path that is not a base column emits exactly what it did before.
    """
    if column == "form_json" and path in RAW_VISIT_BASE_COLUMNS:
        return _base_column_text_sql(path)
    return _jsonb_path_to_sql(path, column)


def _paths_to_coalesce_sql(paths: list[str], column: str = "form_json") -> str:
    """Convert multiple paths to a COALESCE expression.

    Wraps each path in NULLIF(..., '') so empty strings are treated as NULL
    and COALESCE falls through to the next path.

    A path naming a base column on labs_raw_visit_cache is emitted as the bare
    column rather than a form_json lookup — the same resolution `linking_field`
    has always had (`_resolve_linking_field_outer_expr`). Without it a `field` could
    name `flag_reason` and silently extract NULL, since every path was compiled
    to `form_json->'...'` unconditionally (#1198). Only applies to the default
    form_json column, so join-scoped lookups are unaffected.

    A base column that is JSONB gets `_jsonb_base_column_text_sql` rather than a
    `::text` cast (ace#2431); every other path is unchanged.
    """
    if not paths:
        return "NULL"

    sql_paths = []
    for p in paths:
        if column == "form_json" and p in RAW_VISIT_BASE_COLUMNS:
            sql_paths.append(_base_column_text_sql(p))
        else:
            sql_paths.append(f"NULLIF({_jsonb_path_to_sql(p, column)}, '')")
    return f"COALESCE({', '.join(sql_paths)})"


_BASE_FILTER_KEYS = frozenset({"entity_id", "status", "flagged", "date_from", "date_to"})


def _field_filter_predicates(config: AnalysisPipelineConfig, filters: dict | None = None) -> list[str]:
    """WHERE predicates for `config.filters` keys that name a declared field
    rather than one of the base-column keys handled directly by
    `_visit_filter_predicates`/`_entity_stage_filters_where`.

    Those two functions used to silently drop any filter key outside their
    small whitelist -- a pipeline schema filtering on `{"ward": ["Gwiwa"]}`
    (a real FieldComputation extracted from a JSON path, not a base column)
    compiled to a WHERE clause that never mentioned `ward` at all, and the
    query still ran and returned rows (just unfiltered by ward), or zero rows
    once combined with other conditions -- either way indistinguishable from
    "no matching data," which it wasn't. Build the predicate from the exact
    same extraction SQL a SELECT of that field would use (`_field_value_sql`),
    so filtering on a field restricts rows the way reading that field's value
    would lead you to expect.

    A key matching no declared field is left for the caller to ignore, same
    as before this existed -- this only fixes the case where the key WAS a
    real field and its filter was being silently no-op'd.
    """
    predicates: list[str] = []
    for key, value in (config.filters if filters is None else filters).items():
        if key in _BASE_FILTER_KEYS:
            continue
        field_comp = config.get_field(key)
        if field_comp is None:
            continue
        value_sql = _field_value_sql(field_comp)
        values = value if isinstance(value, list) else [value]
        value_list = ", ".join(f"'{_sql_str(v)}'" for v in values)
        predicates.append(f"{value_sql} IN ({value_list})")
    return predicates


def _visit_filter_predicates(config: AnalysisPipelineConfig) -> list[str]:
    """The row filters a schema's `filters` declares: every predicate in a visit
    extraction's WHERE except its pipeline scope.

    Separate from the scope on purpose. Semantic Layer 1 re-scopes the extraction
    to a SET of opportunities and used to do it by cutting the WHERE at the scope
    predicate and writing its own -- which dropped every row filter after it. A
    pipeline declaring Neal's rule 0 (`status: [approved, over_limit]`) filtered its
    own rows and none of the metrics built from them. Exposed through
    `generate_sql_preview` so Layer 1 can re-apply exactly these.
    """
    predicates: list[str] = []
    if "entity_id" in config.filters:
        predicates.append(f"entity_id = '{_sql_str(config.filters['entity_id'])}'")
    if "status" in config.filters:
        statuses = config.filters["status"]
        if not isinstance(statuses, list):
            statuses = [statuses]
        status_list = ", ".join([f"'{_sql_str(s)}'" for s in statuses])
        predicates.append(f"status IN ({status_list})")
    if "flagged" in config.filters:
        flagged = config.filters["flagged"]
        # Emit a literal boolean, never the raw value, so a string filter can't inject.
        flagged_sql = "true" if flagged in (True, 1, "true", "True", "1") else "false"
        predicates.append(f"flagged = {flagged_sql}")
    if "date_from" in config.filters:
        predicates.append(f"visit_date >= '{_sql_str(config.filters['date_from'])}'")
    if "date_to" in config.filters:
        predicates.append(f"visit_date <= '{_sql_str(config.filters['date_to'])}'")
    predicates.extend(_field_filter_predicates(config))
    return predicates


def _field_value_sql(field: FieldComputation, column: str = "form_json") -> str:
    """The SQL for a field's raw value: its `paths`, preceded by any `conditional_paths`.

    Every extraction site builds a field's value through here, so a conditional
    path is honoured everywhere the field is read -- not only at the one site
    someone remembered. A matching condition's paths win; if they yield nothing,
    or no condition matches, the ordinary paths apply:

        COALESCE(CASE WHEN <when> THEN COALESCE(<its paths>) ... END, COALESCE(<paths>))

    The condition's value is read the way any path is (`_paths_to_coalesce_sql`),
    so a `when_path` may name a base column as well as a form_json path.
    """
    default = _paths_to_coalesce_sql(field.get_paths(), column)
    entries = field.conditional_entries()
    if not entries:
        return default
    whens = []
    for when_path, values, paths in entries:
        subject = _paths_to_coalesce_sql([when_path], column)
        in_list = ", ".join(f"'{_sql_str(v)}'" for v in values)
        whens.append(f"WHEN {subject} IN ({in_list}) THEN {_paths_to_coalesce_sql(paths, column)}")
    return f"COALESCE(CASE {' '.join(whens)} END, {default})"


def _get_transform_pattern(field: FieldComputation | HistogramComputation) -> str | None:
    """Identify the transform pattern from the field."""
    if field.transform is None:
        return None

    import inspect

    try:
        source = inspect.getsource(field.transform)
    except (OSError, TypeError):
        source = ""

    name = field.name.lower()

    # GPS-string parsing — packed "lat lon altitude accuracy" → individual float
    # columns. Two distinct patterns matching the lambdas in the transform
    # registry: split()[0] for latitude, split()[1] for longitude.
    if "split()[0]" in source and "float(" in source:
        return "gps_lat"
    if "split()[1]" in source and "float(" in source:
        return "gps_lon"

    if "yes" in source and "true" in source:
        return "yes_no_to_1"

    if "_is_valid_muac" in source:
        # Check specific patterns FIRST before generic ones
        # Order matters: check SAM/MAM before generic float conversion
        # Note: MAM uses "11.5 <=" not ">= 11.5" (Python chained comparison)
        if "< 11.5" in source and "11.5 <=" not in source:
            return "muac_sam"
        elif ("11.5 <=" in source or ">= 11.5" in source) and "< 12.5" in source:
            return "muac_mam"
        elif "float(x)" in source:
            return "is_valid_muac_to_float"
        else:
            return "is_valid_muac_to_1"

    # Numeric conversions with validation
    if "_is_valid_weight" in source or ("isdigit()" in source and "replace" in source):
        if "int(x)" in source:
            return "validated_int"
        elif "float(x)" in source:
            return "validated_float"

    # Integerize a decimal string. These MUST be checked before `simple_float`
    # below, because their source contains `float(x)` and would otherwise be
    # misclassified as a float cast (the #958 bug: `transform: "int"` silently
    # emitted ::FLOAT). `int(...)` truncates; `round(...)` rounds to nearest.
    if "int(float(x))" in source and "if x else None" in source:
        return "int_trunc"
    if "round(float(x))" in source and "if x else None" in source:
        return "round_int"

    # Simple numeric conversions
    if "float(x)" in source and "if x else None" in source:
        return "simple_float"

    if "int(x)" in source and "if x else None" in source:
        return "simple_int"

    if "male" in source.lower():
        if "female" in name or "'female'" in source.lower():
            return "gender_female"
        else:
            return "gender_male"

    if "strip()" in source or "and str(x)" in source:
        return "non_empty_to_1"

    return None


def _transform_to_sql(field: FieldComputation | HistogramComputation, value_expr: str) -> str:
    """Convert a field's transform to SQL CASE statement."""
    if field.transform is None:
        return value_expr

    from connect_labs.labs.analysis.person_keys import person_key_sql

    person_key = person_key_sql(field.transform, value_expr)
    if person_key is not None:
        return person_key

    transform_src = _get_transform_pattern(field)

    if transform_src == "yes_no_to_1":
        return f"""CASE WHEN LOWER({value_expr}) IN ('yes', '1', 'true') THEN 1 ELSE NULL END"""

    elif transform_src == "is_valid_muac_to_1":
        return f"""CASE WHEN {value_expr} ~ '^-?[0-9]*\\.?[0-9]+$' THEN 1 ELSE NULL END"""

    elif transform_src == "is_valid_muac_to_float":
        return f"""CASE WHEN {value_expr} ~ '^-?[0-9]*\\.?[0-9]+$' THEN ({value_expr})::FLOAT ELSE NULL END"""

    elif transform_src == "muac_sam":
        return (
            f"""CASE WHEN {value_expr} ~ '^-?[0-9]*\\.?[0-9]+$' """
            f"""AND ({value_expr})::FLOAT < 11.5 THEN 1 ELSE NULL END"""
        )

    elif transform_src == "muac_mam":
        return (
            f"""CASE WHEN {value_expr} ~ '^-?[0-9]*\\.?[0-9]+$' """
            f"""AND ({value_expr})::FLOAT >= 11.5 AND ({value_expr})::FLOAT < 12.5 THEN 1 ELSE NULL END"""
        )

    elif transform_src == "validated_int":
        # int(x) with validation (checks isdigit/numeric)
        return f"""CASE WHEN {value_expr} ~ '^-?[0-9]+$' THEN ({value_expr})::INTEGER ELSE NULL END"""

    elif transform_src == "validated_float":
        # float(x) with validation (checks isdigit/numeric)
        return f"""CASE WHEN {value_expr} ~ '^-?[0-9]*\\.?[0-9]+$' THEN ({value_expr})::FLOAT ELSE NULL END"""

    elif transform_src == "simple_float":
        # Simple float(x) if x else None - tries conversion, NULL on error
        return f"""CASE WHEN {value_expr} ~ '^-?[0-9]*\\.?[0-9]+$' THEN ({value_expr})::FLOAT ELSE NULL END"""

    elif transform_src == "simple_int":
        # Simple int(x) if x else None - tries conversion, NULL on error
        return f"""CASE WHEN {value_expr} ~ '^-?[0-9]+$' THEN ({value_expr})::INTEGER ELSE NULL END"""

    elif transform_src == "int_trunc":
        # int(float(x)) — integerize a DECIMAL string by truncation toward zero
        # (matches Python int()). Accepts decimals; simple_int's integer-only
        # regex would reject "2.897" and yield NULL.
        return (
            f"""CASE WHEN {value_expr} ~ '^-?[0-9]*\\.?[0-9]+$' """
            f"""THEN TRUNC(({value_expr})::NUMERIC)::INTEGER ELSE NULL END"""
        )

    elif transform_src == "round_int":
        # round(float(x)) — integerize a decimal string by rounding to nearest.
        return (
            f"""CASE WHEN {value_expr} ~ '^-?[0-9]*\\.?[0-9]+$' """
            f"""THEN ROUND(({value_expr})::NUMERIC)::INTEGER ELSE NULL END"""
        )

    elif transform_src == "gender_male":
        return f"""CASE WHEN LOWER({value_expr}) IN ('male', 'm', 'boy', 'male_child') THEN 1 ELSE NULL END"""

    elif transform_src == "gender_female":
        return f"""CASE WHEN LOWER({value_expr}) IN ('female', 'f', 'girl', 'female_child') THEN 1 ELSE NULL END"""

    elif transform_src == "non_empty_to_1":
        return f"""CASE WHEN {value_expr} IS NOT NULL AND TRIM({value_expr}) != '' THEN 1 ELSE NULL END"""

    elif transform_src == "gps_lat":
        # Packed "lat lon alt acc" → first whitespace-separated float.
        # Uses regexp_split_to_array to match v1's `.split()` behaviour
        # (any whitespace, ignores empty results from runs of whitespace).
        # split_part(' ') would mis-handle "1.0  2.0" (double-space) by
        # returning '' for the second part. The regex requires decimal-
        # convertible numerics — accepts -1.234, .5, 5, 5.0; rejects empty
        # strings and JSON-serialized dicts (when GPS is missing).
        return (
            f"CASE WHEN {value_expr} IS NOT NULL AND TRIM({value_expr}) != '' "
            f"AND (regexp_split_to_array(TRIM({value_expr}), '\\s+'))[1] ~ '^-?[0-9]*\\.?[0-9]+$' "
            f"THEN ((regexp_split_to_array(TRIM({value_expr}), '\\s+'))[1])::FLOAT ELSE NULL END"
        )

    elif transform_src == "gps_lon":
        # Same as gps_lat but second token.
        return (
            f"CASE WHEN {value_expr} IS NOT NULL AND TRIM({value_expr}) != '' "
            f"AND (regexp_split_to_array(TRIM({value_expr}), '\\s+'))[2] ~ '^-?[0-9]*\\.?[0-9]+$' "
            f"THEN ((regexp_split_to_array(TRIM({value_expr}), '\\s+'))[2])::FLOAT ELSE NULL END"
        )

    else:
        logger.warning(f"Unknown transform for field {field.name}, using passthrough")
        return value_expr


def _aggregation_to_sql(
    agg: str,
    value_expr: str,
    field_name: str,
    filter_path: str = "",
    filter_value: str = "",
    filter_op: str = "eq",
    filter_paths: list[str] | None = None,
    inner_source: str = "labs_raw_visit_cache",
    group_column_outer_expr: str = "labs_raw_visit_cache.username",
    pipeline_id: int | None = None,
    predicate_sql: str | None = None,
) -> str:
    """Convert aggregation type to SQL aggregate function.

    `predicate_sql`, when given, IS the per-field FILTER predicate, in place of the
    one built from filter_path / filter_value -- the grouped aggregation evaluates
    each field's predicate once per row in its extraction pass and hands the column
    name in here.

    Args:
        agg: Aggregation type (count, sum, avg, first, last, list, count_distinct, etc.)
        value_expr: SQL expression for the value being aggregated
        filter_path: Optional dot-notation path for a FILTER (WHERE ...) clause
        filter_value: Optional value to compare against in the filter clause
        filter_op: How to compare filter_path against filter_value. "eq" for
            exact equality (default), "contains_word" for whitespace-tokenized
            membership (mirrors V1 logic like `"ebf" in bf_status.split()`).

    Notes on `first` / `last`:
        Both use ARRAY_AGG with explicit ORDER BY (visit_date ASC|DESC, visit_id ASC|DESC).
        This is a true aggregate over the GROUP — no correlated subquery — which means
        it works for any GROUP BY expression (FLW's `username`, entity's JSONB-extracted
        linking_field, etc.) without needing to resolve outer-vs-inner column qualification.
        The previous correlated-subquery implementation broke at entity stage because
        Postgres rejected ungrouped `form_json` references when the linking_field was a
        JSONB path expression. Tiebreaker is visit_id ASC for `first`, DESC for `last`,
        consistent at every stage.

    Notes on `mode_share` / `pre_aggregate_by`:
        Both still use correlated subqueries scoped to (opportunity_id, username), so
        they only work at FLW (`username`) grouping, NOT entity-stage. Widening them
        is straightforward — replace the WHERE clause with a parameterized outer
        grouping key — but unblocking that wasn't needed for the MBW v3 work that
        introduced them. Tracked as a known gap.
    """
    # NOTE: main refactored first/last from correlated subqueries to
    # ARRAY_AGG with explicit ORDER BY — no subquery, no outer-vs-inner
    # column qualification needed. The outer query's WHERE already
    # filters by pipeline_id so the aggregate stays in this pipeline's
    # slot. group_column_outer_expr / pipeline_id parameters are still
    # accepted for forward-compat with any future agg type that adds a
    # correlated subquery (mode_share / pre_aggregate_by per docstring).
    # When that happens, build the sub-pipe scope here:
    #   sub_pipe = "AND sub.pipeline_id IS NULL" if pipeline_id is None
    #              else f"AND sub.pipeline_id = {pipeline_id}"
    if predicate_sql is not None:
        predicate = predicate_sql
    else:
        predicate = _per_field_filter_predicate(field_name, filter_path, filter_paths, filter_value, filter_op)
    # first / last / list carry their own FILTER (the non-null guard), so the
    # per-field predicate is folded INTO it rather than appended below -- Postgres
    # allows one FILTER per aggregate. These three used to return before the
    # per-field filter was applied at all, so `first(typology_name)` filtered on
    # typology_id = 'T2' read the group's first name whatever its typology.
    non_null = f"{value_expr} IS NOT NULL" + (f" AND {predicate}" if predicate else "")
    if agg == "count":
        base = f"COUNT({value_expr})"
    elif agg == "sum":
        base = f"SUM({value_expr})"
    elif agg == "avg":
        base = f"AVG({value_expr})"
    elif agg == "first":
        return (
            f"(ARRAY_AGG({value_expr} ORDER BY visit_date ASC NULLS LAST, visit_id ASC) "
            f"FILTER (WHERE {non_null}))[1]"
        )
    elif agg == "count_distinct" or agg == "count_unique":
        base = f"COUNT(DISTINCT {value_expr})"
    elif agg == "last":
        return (
            f"(ARRAY_AGG({value_expr} ORDER BY visit_date DESC NULLS LAST, visit_id DESC) "
            f"FILTER (WHERE {non_null}))[1]"
        )
    elif agg == "list":
        # Aggregate as array, will be converted to Python list
        return f"ARRAY_AGG({value_expr}) FILTER (WHERE {non_null})"
    elif agg == "min":
        base = f"MIN({value_expr})"
    elif agg == "max":
        base = f"MAX({value_expr})"
    elif agg == "median":
        # Postgres interpolated median; ignores NULLs implicitly.
        base = f"PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY {value_expr})"
    elif agg == "mode":
        # MODE() returns the most frequent non-null value; ties resolved by Postgres.
        base = f"MODE() WITHIN GROUP (ORDER BY {value_expr})"
    elif agg == "mode_share":
        # Share (0..1) of non-null rows whose value equals the mode.
        # Used for fraud-concentration: 1.0 means every value is identical.
        #
        # Implementation: correlated subquery rather than
        #   COUNT(*) FILTER (WHERE v = MODE() WITHIN GROUP (ORDER BY v))
        # because Postgres rejects aggregate functions inside FILTER clauses
        # ("aggregate functions are not allowed in FILTER"). Instead we group
        # the same FLW's rows by value, then take the max group-count over
        # the total non-null count.
        #
        # pipeline_id is injected as a SQL constant (not correlated to outer)
        # to avoid pollution of the outer GROUP BY. Adding pipeline_id to the
        # correlated WHERE clause would force callers to include it in their
        # GROUP BY — breaks tests that build minimal queries around just this
        # SQL fragment, and changes the contract of every existing extraction.
        #
        # Mirrors the first/last subquery pattern; like those, the per-field
        # FILTER (path/value) clause isn't supported on this aggregation —
        # early return below.
        sub_pipeline_scope = _pipeline_scope_where(0, pipeline_id, alias="sub")
        # Strip the leading opp clause (which we already correlate against
        # the outer row) — keep just the pipeline_id portion.
        sub_pipeline_clause = sub_pipeline_scope.split(" AND ", 1)[1]
        return f"""(
            SELECT MAX(c)::float / NULLIF(SUM(c), 0)
            FROM (
                SELECT COUNT(*) AS c
                FROM {inner_source} sub
                WHERE sub.opportunity_id = labs_raw_visit_cache.opportunity_id
                  AND {sub_pipeline_clause}
                  AND sub.username = labs_raw_visit_cache.username
                  AND {value_expr} IS NOT NULL
                GROUP BY {value_expr}
            ) freq
        )"""
    elif agg == "dup_share":
        # Share (0..1) of non-null rows whose value is part of a duplicate group
        # (i.e., the value appears more than once in the FLW's data). Mirrors
        # v1's _compute_value_concentration.pct_duplicate logic:
        #     duplicate_count = sum(c for c in counter.values() if c > 1)
        #     pct_duplicate = duplicate_count / total
        #
        # Used alongside mode_share for fraud detection: high dup_share means
        # the FLW reports lots of repeating values, even if no single value
        # dominates. Same correlated-subquery shape as mode_share.
        sub_pipeline_scope = _pipeline_scope_where(0, pipeline_id, alias="sub")
        sub_pipeline_clause = sub_pipeline_scope.split(" AND ", 1)[1]
        return f"""(
            SELECT COALESCE(SUM(c) FILTER (WHERE c > 1), 0)::float / NULLIF(SUM(c), 0)
            FROM (
                SELECT COUNT(*) AS c
                FROM {inner_source} sub
                WHERE sub.opportunity_id = labs_raw_visit_cache.opportunity_id
                  AND {sub_pipeline_clause}
                  AND sub.username = labs_raw_visit_cache.username
                  AND {value_expr} IS NOT NULL
                GROUP BY {value_expr}
            ) freq
        )"""
    else:
        # Fail loudly on unknown aggregations rather than silently substituting
        # MIN(). Prior behaviour made typos produce wrong data without warning.
        raise ValueError(
            f"Unknown aggregation {agg!r} on field {field_name!r}. "
            "Valid: count, sum, avg, min, max, first, last, count_distinct, "
            "count_unique, list, median, mode, mode_share, dup_share."
        )

    if predicate:
        base = f"{base} FILTER (WHERE {predicate})"

    return base


def _per_field_filter_predicate(
    field_name: str,
    filter_path: str = "",
    filter_paths: list[str] | None = None,
    filter_value: str = "",
    filter_op: str = "eq",
) -> str | None:
    """The per-field FILTER predicate (filter_path / filter_value), or None when unset.

    The filter source is either a single path (filter_path) or a list coalesced via
    NULLIF (filter_paths) — the latter mirrors the field's `paths` semantics so a
    multi-path field can filter on the SAME coalesced value, required for v1 fidelity
    on metrics like EBF where the field coalesces 5 form paths and the check applies
    to whichever one matched.

    filter_op switches the comparison shape: "eq" (default) is exact equality;
    "contains_word" treats the value as a whitespace-tokenized list and matches when
    filter_value is one of the tokens.
    """
    if not ((filter_path or filter_paths) and filter_value):
        return None
    if filter_paths:
        filter_sql = _paths_to_coalesce_sql(filter_paths)
    else:
        filter_sql = _filter_path_to_sql(filter_path)
    # TRIM the extracted value before comparison — production form data often has
    # trailing whitespace (e.g., MBW form_name = "ANC Visit " with a trailing space).
    # v1 always strips before comparing; without TRIM here, v3 would fail to match
    # and miss rows entirely. contains_word does its own tokenization
    # (string_to_array) which naturally handles whitespace; TRIM is unnecessary there.
    if filter_op == "eq":
        return f"TRIM({filter_sql}) = '{_sql_str(filter_value)}'"
    if filter_op == "contains_word":
        return f"'{_sql_str(filter_value)}' = ANY(string_to_array(COALESCE({filter_sql}, ''), ' '))"
    raise ValueError(f"Unknown filter_op {filter_op!r} on field {field_name!r}. Valid: 'eq', 'contains_word'.")


def _build_histogram_fields(hist: HistogramComputation, opportunity_id: int) -> list[tuple[str, str]]:
    """
    Build SQL expressions for histogram bin counts.

    Returns list of (field_name, sql_expression) tuples.
    """
    paths = hist.paths if hist.paths else [hist.path]
    value_expr = _paths_to_coalesce_sql(paths)

    # Apply transform to get float value
    float_expr = _transform_to_sql(hist, value_expr)
    return _histogram_fields_from_expr(hist, float_expr)


def _histogram_fields_from_expr(hist: HistogramComputation, float_expr: str) -> list[tuple[str, str]]:
    """`_build_histogram_fields` over an already-built value expression."""
    # Calculate bin width
    bin_width = (hist.upper_bound - hist.lower_bound) / hist.num_bins

    fields = []

    # Generate a field for each bin
    for i in range(hist.num_bins):
        bin_lower = hist.lower_bound + (i * bin_width)
        bin_upper = bin_lower + bin_width

        # Bin name like "muac_9_5_10_5_visits"
        lower_str = str(bin_lower).replace(".", "_")
        upper_str = str(bin_upper).replace(".", "_")
        bin_name = f"{hist.bin_name_prefix}_{lower_str}_{upper_str}_visits"

        # SQL: count values in this bin range
        # Note: include_out_of_range means values below lower_bound go to first bin,
        # values above upper_bound go to last bin
        if i == 0 and hist.include_out_of_range:
            # First bin: include values below lower_bound
            bin_sql = f"""COUNT(*) FILTER (WHERE {float_expr} < {bin_upper})"""
        elif i == hist.num_bins - 1 and hist.include_out_of_range:
            # Last bin: include values >= upper_bound
            bin_sql = f"""COUNT(*) FILTER (WHERE {float_expr} >= {bin_lower})"""
        elif i == hist.num_bins - 1:
            # Last bin includes upper bound (but not beyond)
            bin_sql = f"""COUNT(*) FILTER (WHERE {float_expr} >= {bin_lower} AND {float_expr} <= {bin_upper})"""
        else:
            bin_sql = f"""COUNT(*) FILTER (WHERE {float_expr} >= {bin_lower} AND {float_expr} < {bin_upper})"""

        fields.append((bin_name, bin_sql))

    # Add summary statistics (round mean to 2 decimal places for parity with Python)
    fields.append((f"{hist.name}_mean", f"ROUND(AVG({float_expr})::numeric, 2)"))
    fields.append((f"{hist.name}_count", f"COUNT({float_expr})"))

    return fields


def _inner_agg_expr(agg: str, value_expr: str) -> str:
    """SQL fragment for the inner (pre_aggregation) collapse step.

    Used inside `_pre_aggregated_field_sql`. Produces a single value per
    pre_aggregate_by group. Unlike _aggregation_to_sql which emits
    correlated subqueries against labs_raw_visit_cache for first/last,
    this stays in the same scope as the inner GROUP BY, so it uses
    ARRAY_AGG ordering or simple aggregates.
    """
    if agg == "first":
        return f"(ARRAY_AGG({value_expr} ORDER BY visit_id ASC) FILTER (WHERE {value_expr} IS NOT NULL))[1]"
    if agg == "last":
        return f"(ARRAY_AGG({value_expr} ORDER BY visit_id DESC) FILTER (WHERE {value_expr} IS NOT NULL))[1]"
    if agg == "count":
        return f"COUNT({value_expr})"
    if agg in ("count_unique", "count_distinct"):
        return f"COUNT(DISTINCT {value_expr})"
    if agg == "sum":
        return f"SUM({value_expr})"
    if agg == "avg":
        return f"AVG({value_expr})"
    if agg == "min":
        return f"MIN({value_expr})"
    if agg == "max":
        return f"MAX({value_expr})"
    if agg == "median":
        return f"PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY {value_expr})"
    if agg == "mode":
        return f"MODE() WITHIN GROUP (ORDER BY {value_expr})"
    raise ValueError(f"pre_aggregation {agg!r} not supported as inner step (mode_share/list invalid here)")


def _pre_aggregated_field_sql_via_per_mother_cte(field: FieldComputation) -> str:
    """SQL for an attribute_to=last_username field, reading from `_per_mother_<path>` CTE.

    The CTE pre-collapses visits to one row per (pre_group, owner_username)
    with the field's per-mother value already computed. Per-FLW outer
    aggregations just slice the CTE by `owner_username = outer.username`
    — no per-row re-collapse, ~270-row scan instead of 86k-visit rescans.

    Field aggregation maps to the same outer shape as before: mode_share /
    dup_share count value frequencies; everything else uses _outer_agg_over_v.
    """
    cte = _per_mother_cte_name(field.pre_aggregate_by)
    column = f"{_sql_ident(field.name)}_per_mother"
    if field.aggregation == "mode_share":
        return f"""(
            SELECT MAX(c)::float / NULLIF(SUM(c), 0)
            FROM (
                SELECT COUNT(*) AS c
                FROM {cte}
                WHERE owner_username = labs_raw_visit_cache.username
                  AND {column} IS NOT NULL
                GROUP BY {column}
            ) freq
        )"""
    if field.aggregation == "dup_share":
        return f"""(
            SELECT COALESCE(SUM(c) FILTER (WHERE c > 1), 0)::float / NULLIF(SUM(c), 0)
            FROM (
                SELECT COUNT(*) AS c
                FROM {cte}
                WHERE owner_username = labs_raw_visit_cache.username
                  AND {column} IS NOT NULL
                GROUP BY {column}
            ) freq
        )"""
    outer_expr = _outer_agg_over_v(field.aggregation).replace("v", column)
    return f"""(
        SELECT {outer_expr}
        FROM {cte}
        WHERE owner_username = labs_raw_visit_cache.username
          AND {column} IS NOT NULL
    )"""


def _pre_aggregated_field_sql(
    field: FieldComputation,
    inner_source: str = "labs_raw_visit_cache",
    pipeline_id: int | None = None,
) -> str:
    """SQL for a field with `pre_aggregate_by` set.

    Two-pass aggregation: inner GROUP BY pre_aggregate_by collapses with
    `pre_aggregation`; outer reads the per-pre-group `v` column and
    aggregates with `aggregation`. Filter (path/value/op) on the outer
    isn't supported in this path — use a wrapping `WHERE v ...` clause
    on the inner subquery if you need pre-filtering.

    Mirrors the correlated-subquery pattern of first/last: the inner
    select scopes to (sub.opportunity_id, sub.username) of the outer row.

    `aggregation == "mode_share"` is the only case that requires an extra
    nesting level (group by value, take max-count / sum-count). All other
    aggregations are SELECT-list expressions over the per-group `v` column.
    """
    # Fast path for attributed fields: read from the shared per-pre_group
    # CTE built by `_build_per_mother_cte`. The CTE pre-collapses visits →
    # mothers ONCE for all attributed fields sharing this pre_aggregate_by;
    # per-FLW aggregations here just slice it by owner_username (~270 rows
    # per FLW vs the previous shape's full-CTE rescan per field per FLW).
    # 99 FLWs × 7 fields = 693 rescans → 693 small slices, ~50× speedup.
    if field.pre_aggregate_attribute_to == "last_username":
        return _pre_aggregated_field_sql_via_per_mother_cte(field)

    value_expr = _field_value_sql(field)
    transformed_expr = _transform_to_sql(field, value_expr)
    pre_path_sql = _jsonb_path_to_sql(field.pre_aggregate_by)
    inner_collapse = _inner_agg_expr(field.pre_aggregation, transformed_expr)

    # Build the inner-subquery WHERE clause. Always restrict to the outer
    # row's opportunity_id via correlated reference, plus pre_aggregate_by
    # IS NOT NULL. The username correlation depends on attribute_to mode:
    #
    # - default ("" attribute_to): scope inner rows to outer FLW's visits,
    #   so the pre_group is counted once per FLW that visited it.
    #
    # - "last_username": drop the per-visit username scope; instead require
    #   the outer FLW to be the LAST-visit FLW for the pre_group. Mirrors
    #   v1's winner-takes-all mother→FLW attribution. Each pre_group then
    #   appears under exactly one outer FLW — the right semantics for
    #   fraud-detection metrics where double-counting shared mothers
    #   inflates the signal.
    #
    # If the field declares a filter, apply the SAME filter to the inner
    # subquery — without this, pre_aggregation collapses ALL rows per
    # pre-group, including ones the outer filter would have excluded. v1
    # fidelity requires the filter applied at row level (e.g., MBW's
    # parity_concentration only looks at ANC visits; collapsing across
    # non-ANC visits would pick the wrong "last parity per mother").
    # pipeline_id is injected as a SQL constant (via _pipeline_scope_where)
    # rather than correlated against the outer row. Correlation would force
    # the outer query to add pipeline_id to its GROUP BY, which breaks
    # callers that build minimal queries around this SQL fragment. Constant
    # injection achieves the same isolation (sibling pipelines on the same
    # opp don't commingle) without the GROUP BY contract change.
    sub_pipeline_scope = _pipeline_scope_where(0, pipeline_id, alias="sub")
    sub_pipeline_clause = sub_pipeline_scope.split(" AND ", 1)[1]
    inner_where_clauses = [
        "sub.opportunity_id = labs_raw_visit_cache.opportunity_id",
        sub_pipeline_clause,
        f"{pre_path_sql} IS NOT NULL",
    ]
    if field.pre_aggregate_attribute_to == "last_username":
        # Filter handled below via JOIN to the owner-attribution CTE; no
        # username-correlation predicate goes in inner_where here. The
        # earlier per-row correlated-subquery shape was correct semantically
        # but timed out at production scale (>14 min on opp 765). The CTE
        # version computes mother→owner ONCE per opp; the field-level inner
        # subquery just hash-joins to it.
        pass
    else:
        inner_where_clauses.append("sub.username = labs_raw_visit_cache.username")
    if (field.filter_path or field.filter_paths) and field.filter_value:
        if field.filter_paths:
            inner_filter_sql = _paths_to_coalesce_sql(field.filter_paths)
        else:
            inner_filter_sql = _filter_path_to_sql(field.filter_path)
        if field.filter_op == "eq":
            inner_where_clauses.append(f"TRIM({inner_filter_sql}) = '{_sql_str(field.filter_value)}'")
        elif field.filter_op == "contains_word":
            inner_where_clauses.append(
                f"'{_sql_str(field.filter_value)}' = ANY(string_to_array(COALESCE({inner_filter_sql}, ''), ' '))"
            )

    inner_where = " AND ".join(inner_where_clauses)

    # Inner subquery FROM clause: JOIN to the owner-attribution CTE when
    # attribute_to=last_username so each pre_group is filtered to the
    # outer FLW that "owns" it (last-visit FLW). Otherwise plain FROM.
    if field.pre_aggregate_attribute_to == "last_username":
        cte_alias = _owner_cte_name(field.pre_aggregate_by)
        sub_pre_path = _jsonb_path_to_sql(field.pre_aggregate_by, "sub.form_json")
        from_clause = (
            f"{inner_source} sub "
            f"INNER JOIN {cte_alias} "
            f"ON {cte_alias}.pre_group_key = {sub_pre_path} "
            f"AND {cte_alias}.owner_username = labs_raw_visit_cache.username"
        )
    else:
        from_clause = f"{inner_source} sub"

    inner_subquery = f"""SELECT {pre_path_sql} AS pre_group, {inner_collapse} AS v
            FROM {from_clause}
            WHERE {inner_where}
            GROUP BY {pre_path_sql}"""

    if field.aggregation == "mode_share":
        # mode_share needs a second GROUP BY (by value) over the per-group
        # rows, then max-count / sum-count. Add one more nesting level.
        return f"""(
            SELECT MAX(c)::float / NULLIF(SUM(c), 0)
            FROM (
                SELECT COUNT(*) AS c
                FROM (
                    {inner_subquery}
                ) per_group
                WHERE per_group.v IS NOT NULL
                GROUP BY per_group.v
            ) freq
        )"""

    if field.aggregation == "dup_share":
        # Same shape as mode_share but takes "values appearing >1 time" / total
        # rather than "max group / total".
        return f"""(
            SELECT COALESCE(SUM(c) FILTER (WHERE c > 1), 0)::float / NULLIF(SUM(c), 0)
            FROM (
                SELECT COUNT(*) AS c
                FROM (
                    {inner_subquery}
                ) per_group
                WHERE per_group.v IS NOT NULL
                GROUP BY per_group.v
            ) freq
        )"""

    outer_expr = _outer_agg_over_v(field.aggregation)
    return f"""(
        SELECT {outer_expr}
        FROM (
            {inner_subquery}
        ) per_group
    )"""


def _outer_agg_over_v(agg: str) -> str:
    """SQL fragment for the outer (aggregation) step that operates on
    the column `v` produced by the inner subquery (one row per pre-group).
    Returns a complete SELECT-list expression.

    `mode_share` is handled by a dedicated branch in `_pre_aggregated_field_sql`
    because it needs an extra GROUP BY level — don't call this for it.
    """
    if agg == "count":
        return "COUNT(v)"
    if agg in ("count_unique", "count_distinct"):
        return "COUNT(DISTINCT v)"
    if agg == "sum":
        return "SUM(v::float)"
    if agg == "avg":
        return "AVG(v::float)"
    if agg == "min":
        return "MIN(v)"
    if agg == "max":
        return "MAX(v)"
    if agg == "median":
        return "PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY v::float)"
    if agg == "mode":
        return "MODE() WITHIN GROUP (ORDER BY v)"
    raise ValueError(f"aggregation {agg!r} not supported as outer step over pre-aggregated values")


def _owner_cte_name(pre_aggregate_by: str) -> str:
    """Sanitize a JSONB path into a deterministic CTE alias.

    `form.parents.parent.case.@case_id` → `_owners_form_parents_parent_case_case_id`.
    Used to deduplicate the per-opp owner-attribution CTE: every field that
    declares the same `pre_aggregate_by` + `attribute_to=last_username` shares
    one CTE so the per-mother last-visit lookup runs ONCE, not once per field
    per outer row.
    """
    sanitized = pre_aggregate_by.replace(".", "_").replace("@", "")
    # Strip anything that isn't identifier-safe so a quote/space/semicolon in
    # pre_aggregate_by can't break out of this interpolated CTE alias. Legit JSONB
    # paths only contain letters/digits/underscore after the replacements above,
    # so this is a no-op for real input.
    sanitized = re.sub(r"[^A-Za-z0-9_]", "", sanitized)
    return f"_owners_{sanitized}"


def _build_owner_attribution_cte(pre_aggregate_by: str, opportunity_id: int, pipeline_id: int | None) -> str:
    """SQL CTE body that maps each pre_aggregate_by key to its last-visit username.

    Replaces the per-row correlated subquery that timed out at production
    scale (14+ minutes on opp 765 with 99 FLWs × 26k mothers × 4 attributed
    fields). The CTE runs once per opportunity, and the per-field
    aggregation joins to it on the pre_group key — Postgres can hash-join
    the JSONB-extracted key once instead of correlated-scanning per row.

    Reads from the literal `labs_raw_visit_cache` (NOT the join-extended
    source) because owner attribution uses base columns only — joined
    fields are irrelevant to "which FLW visited this mother last".

    pipeline_id scopes the read so multi-pipeline opps don't attribute a
    mother to a worker who only visited her on a different pipeline.
    """
    pre_path_sql = _jsonb_path_to_sql(pre_aggregate_by)
    return f"""SELECT DISTINCT ON ({pre_path_sql})
        {pre_path_sql} AS pre_group_key,
        username AS owner_username
    FROM labs_raw_visit_cache
    WHERE {_pipeline_scope_where(opportunity_id, pipeline_id)}
      AND {pre_path_sql} IS NOT NULL
    ORDER BY {pre_path_sql}, visit_date DESC NULLS LAST, visit_id DESC"""


def _collect_owner_ctes(config: AnalysisPipelineConfig, opportunity_id: int) -> dict[str, str]:
    """Return {cte_alias: cte_body} for every distinct pre_aggregate_by path
    referenced by a field with attribute_to=last_username. Empty dict if none."""
    seen: dict[str, str] = {}
    for f in config.fields:
        if f.pre_aggregate_attribute_to == "last_username" and f.pre_aggregate_by:
            alias = _owner_cte_name(f.pre_aggregate_by)
            if alias not in seen:
                seen[alias] = _build_owner_attribution_cte(f.pre_aggregate_by, opportunity_id, config.raw_slot_id)
    return seen


def _per_mother_cte_name(pre_aggregate_by: str) -> str:
    """CTE alias for the per-pre_group collapse. One per distinct pre_aggregate_by."""
    sanitized = pre_aggregate_by.replace(".", "_").replace("@", "")
    sanitized = re.sub(r"[^A-Za-z0-9_]", "", sanitized)
    return f"_per_mother_{sanitized}"


def _build_per_mother_cte(
    pre_aggregate_by: str,
    fields: list[FieldComputation],
    visit_source: str,
    pipeline_id: int | None,
) -> str:
    """Per-pre_group collapse CTE — one row per (pre_group_key, owner_username).

    Replaces the previous shape where each attributed field ran its own
    correlated subquery, doing the per-mother visit→value collapse 7 times
    (once per attributed field × per FLW = 99 × 7 = 693 evaluations of
    "scan visits, JOIN owners, GROUP BY mother"). The new shape collapses
    visits → mothers ONCE, emitting one column per attributed field. The
    outer per-FLW aggregations then read tiny per-FLW slices (~270 rows)
    instead of rescanning the full 86k-visit CTE.

    Each field column inside the CTE applies that field's own
    `pre_aggregation` and per-field FILTER (e.g. parity filters
    form_name='ANC Visit'; phone has no filter). Fields that share
    pre_aggregate_by share this CTE.

    Owner-username is selected directly so the outer aggregation joins
    on it (FLW = mother's owner) instead of running a separate JOIN per
    inner subquery.
    """
    pre_path_sub = _jsonb_path_to_sql(pre_aggregate_by, "sub.form_json")
    cte_alias_owners = _owner_cte_name(pre_aggregate_by)

    select_parts = [
        f"{pre_path_sub} AS pre_group_key",
        f"{cte_alias_owners}.owner_username AS owner_username",
    ]
    for f in fields:
        value_expr = _field_value_sql(f, column="sub.form_json")
        transformed_expr = _transform_to_sql(f, value_expr)
        # Apply the field's per-row filter, if any, inside the inner collapse.
        # Mirrors what `_pre_aggregated_field_sql` did pre-refactor.
        filter_clause = ""
        if (f.filter_path or f.filter_paths) and f.filter_value:
            if f.filter_paths:
                filter_sql = _paths_to_coalesce_sql(f.filter_paths, column="sub.form_json")
            else:
                filter_sql = _filter_path_to_sql(f.filter_path, "sub.form_json")
            if f.filter_op == "eq":
                filter_clause = (
                    f" FILTER (WHERE TRIM({filter_sql}) = '{_sql_str(f.filter_value)}'"
                    f" AND {transformed_expr} IS NOT NULL)"
                )
            elif f.filter_op == "contains_word":
                filter_clause = (
                    f" FILTER (WHERE '{_sql_str(f.filter_value)}' = ANY("
                    f"string_to_array(COALESCE({filter_sql}, ''), ' ')) "
                    f"AND {transformed_expr} IS NOT NULL)"
                )
        else:
            filter_clause = f" FILTER (WHERE {transformed_expr} IS NOT NULL)"

        # Per-field collapse: pre_aggregation determines ARRAY_AGG ordering or
        # plain aggregation. Mirrors `_inner_agg_expr` exactly so semantics
        # match the previous correlated-subquery path.
        agg = f.pre_aggregation
        if agg == "first":
            collapse = f"(ARRAY_AGG({transformed_expr} ORDER BY sub.visit_id ASC){filter_clause})[1]"
        elif agg == "last":
            collapse = f"(ARRAY_AGG({transformed_expr} ORDER BY sub.visit_id DESC){filter_clause})[1]"
        elif agg == "count":
            collapse = f"COUNT({transformed_expr}){filter_clause}"
        elif agg in ("count_unique", "count_distinct"):
            # DISTINCT inside aggregation can't combine with FILTER cleanly —
            # rare in practice; fall back to the un-filtered form. If a caller
            # hits this with a real filter, raise rather than silently drop.
            if filter_clause and "FILTER" in filter_clause and (f.filter_path or f.filter_paths):
                raise ValueError(
                    f"pre_aggregation={agg!r} with a per-row filter is not supported in the "
                    f"per-mother CTE — combine the filter into a separate field or drop the filter."
                )
            collapse = f"COUNT(DISTINCT {transformed_expr})"
        elif agg == "sum":
            collapse = f"SUM({transformed_expr}){filter_clause}"
        elif agg == "avg":
            collapse = f"AVG({transformed_expr}){filter_clause}"
        elif agg == "min":
            collapse = f"MIN({transformed_expr}){filter_clause}"
        elif agg == "max":
            collapse = f"MAX({transformed_expr}){filter_clause}"
        elif agg == "median":
            collapse = f"PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY {transformed_expr}){filter_clause}"
        elif agg == "mode":
            collapse = f"MODE() WITHIN GROUP (ORDER BY {transformed_expr}){filter_clause}"
        else:
            raise ValueError(f"pre_aggregation {agg!r} not supported in per-mother CTE")

        # _sql_ident on the user/MCP-supplied field name — matches the guard
        # used on the outer aggregation select; keeps this alias from becoming a
        # SQL-injection sink if the outer validation path ever changes.
        select_parts.append(f"{collapse} AS {_sql_ident(f.name)}_per_mother")

    select_clause = ",\n        ".join(select_parts)

    # Source scope: when visit_source is the JOIN-extended CTE
    # (`_visits_with_joins`), it already filtered by opp+pipeline and we'd
    # re-filter unnecessarily here. When it's the literal labs_raw_visit_cache
    # (no joins case), we MUST filter — otherwise sibling pipelines on the
    # same opp commingle. The owner CTE itself is opp+pipeline-scoped, so the
    # INNER JOIN provides one layer of safety; we add explicit scope as the
    # belt-and-suspenders second layer for the raw-table case.
    sub_pipeline_scope = _pipeline_scope_where(0, pipeline_id, alias="sub")
    sub_pipeline_clause = sub_pipeline_scope.split(" AND ", 1)[1]
    return f"""SELECT
        {select_clause}
    FROM {visit_source} sub
    INNER JOIN {cte_alias_owners} ON {cte_alias_owners}.pre_group_key = {pre_path_sub}
    WHERE {sub_pipeline_clause}
      AND {pre_path_sub} IS NOT NULL
    GROUP BY {pre_path_sub}, {cte_alias_owners}.owner_username"""


def _collect_per_mother_ctes(config: AnalysisPipelineConfig, opportunity_id: int, visit_source: str) -> dict[str, str]:
    """Return {cte_alias: cte_body} for the per-pre_group collapse CTEs.

    Groups attributed fields by their `pre_aggregate_by` path. Each group
    becomes one CTE that pre-collapses visits → pre_groups, with a column
    per field. The outer query then reads small per-FLW slices instead of
    re-doing the collapse per field per FLW.
    """
    by_path: dict[str, list[FieldComputation]] = {}
    for f in config.fields:
        if f.pre_aggregate_attribute_to == "last_username" and f.pre_aggregate_by:
            by_path.setdefault(f.pre_aggregate_by, []).append(f)
    out: dict[str, str] = {}
    for path, fields in by_path.items():
        alias = _per_mother_cte_name(path)
        out[alias] = _build_per_mother_cte(path, fields, visit_source, config.raw_slot_id)
    return out


def _build_cte_prologue(
    config: AnalysisPipelineConfig,
    opportunity_id: int,
    include_owners: bool,
) -> str:
    """Build the leading `WITH ...` clause for top-level builders.

    First, for a source whose contents are kept elsewhere in the database (a CommCare
    project), a CTE that stands in for `labs_raw_visit_cache` itself
    (`incremental.source_rows_cte`); everything after it reads that.

    Then two kinds of CTE may stack:
      1. `_visits_with_joins` — JOIN-extended visit source, materialized
         once so per-row JSON path extraction below hash-probes one
         instance instead of re-running the LEFT JOIN to the joined
         pipeline's computed cache. MATERIALIZED is required: without it
         Postgres' default CTE inlining defeats the optimization at scale
         (>14 minutes on opp 765 with 99 FLWs × 4 attributed fields).
      2. `_owners_<path>` — one per distinct `pre_aggregate_by` used with
         `attribute_to=last_username`. Maps pre_group key (e.g.,
         mother_case_id) → owner username (last-visit FLW), so the inner
         per-field aggregations hash-join instead of running a per-row
         correlated subquery. Only emitted when `include_owners=True`
         (FLW-stage builder) — visit-extraction and entity-stage paths
         don't run pre_aggregate_by today, so they pass `False`.

    Returns "" when no CTE is needed.
    """
    from connect_labs.labs.analysis.backends.sql.incremental import source_rows_cte

    cte_parts: list[str] = [cte] if (cte := source_rows_cte(config)) else []
    visits_cte_body = _visit_source_cte_body(config, opportunity_id)
    if visits_cte_body is not None:
        cte_parts.append(f"{_JOINED_VISITS_CTE} AS MATERIALIZED (\n{visits_cte_body}\n)")
    if include_owners:
        for alias, body in _collect_owner_ctes(config, opportunity_id).items():
            cte_parts.append(f"{alias} AS MATERIALIZED (\n{body}\n)")
        # Per-pre_group collapse CTEs come AFTER the owner + visits CTEs they
        # reference. One per distinct pre_aggregate_by used by an attributed
        # field. Each is a one-pass GROUP BY that emits one column per
        # attributed field sharing this pre_group — replacing what used to
        # be 693 separate correlated subqueries on opp 765 (99 FLWs × 7
        # fields) with one materialized table the outer query slices cheaply.
        visit_source = _visit_source_sql(config, opportunity_id)
        for alias, body in _collect_per_mother_ctes(config, opportunity_id, visit_source).items():
            cte_parts.append(f"{alias} AS MATERIALIZED (\n{body}\n)")
    return ("WITH " + ",\n".join(cte_parts) + "\n") if cte_parts else ""


def sql_in_list(values) -> str:
    """``'a', 'b'`` for an ``IN (...)`` of text values (never empty: callers skip an empty set)."""
    return ", ".join(f"'{_sql_str(v)}'" for v in values)


def build_flw_aggregation_query(
    config: AnalysisPipelineConfig,
    opportunity_id: int,
    *,
    only_usernames=None,
) -> str:
    """
    Build SQL query to aggregate raw visits to FLW level.

    ``only_usernames`` computes just those workers' rows: what a slot kept up to date in place
    recomputes after some of their visits changed (``incremental``).
    """
    # The RAW slot, not the pipeline id: every read below is of labs_raw_visit_cache (#1921).
    pipeline_id = config.raw_slot_id
    select_parts = [
        "username",
        "COUNT(*) as total_visits",
        "COUNT(*) FILTER (WHERE status = 'approved') as approved_visits",
        "COUNT(*) FILTER (WHERE status = 'pending') as pending_visits",
        "COUNT(*) FILTER (WHERE status = 'rejected') as rejected_visits",
        "COUNT(*) FILTER (WHERE flagged = true) as flagged_visits",
        # Use _base_ prefix to avoid conflicts with custom config fields of the same name
        "MIN(visit_date) as _base_first_visit_date",
        "MAX(visit_date) as _base_last_visit_date",
        "COUNT(DISTINCT visit_date) as _base_days_active",
    ]

    # If joins are configured, both the outer FROM and the correlated inner
    # subqueries must read from the same join-extended source — otherwise inner
    # aggregations (mode_share, dup_share, pre_aggregate_by) would not see the
    # `joined.<alias>.<field>` paths. Resolve once and pass through.
    visit_source = _visit_source_sql(config, opportunity_id)

    # Add custom fields from config. first/last go through _aggregation_to_sql which
    # uses ARRAY_AGG ORDER BY visit_date+visit_id — same shape entity stage uses.
    for field in config.fields:
        # Two-pass aggregation gets its own dedicated builder — it produces a
        # correlated subquery scoped to the outer (opportunity_id, username).
        # Single-pass field handling continues below for the typical case.
        if field.pre_aggregate_by:
            pre_agg_sql = _pre_aggregated_field_sql(field, inner_source=visit_source, pipeline_id=pipeline_id)
            select_parts.append(f"{pre_agg_sql} as {_sql_ident(field.name)}")
            continue

        value_expr = _field_value_sql(field)
        transformed_expr = _transform_to_sql(field, value_expr)

        if field.aggregation == "list":
            # Same SQL as _aggregation_to_sql("list"), which also honours the
            # per-field filter_path / filter_value.
            agg_expr = _aggregation_to_sql(
                "list",
                transformed_expr,
                field.name,
                filter_path=field.filter_path,
                filter_paths=field.filter_paths,
                filter_value=field.filter_value,
                filter_op=field.filter_op,
            )
            select_parts.append(f"{agg_expr} as {_sql_ident(field.name)}")
        else:
            agg_expr = _aggregation_to_sql(
                field.aggregation,
                transformed_expr,
                field.name,
                filter_path=field.filter_path,
                filter_paths=field.filter_paths,
                filter_value=field.filter_value,
                filter_op=field.filter_op,
                inner_source=visit_source,
                pipeline_id=pipeline_id,
            )
            select_parts.append(f"{agg_expr} as {_sql_ident(field.name)}")

    # Add histogram fields
    for hist in config.histograms:
        hist_fields = _build_histogram_fields(hist, opportunity_id)
        for field_name, field_sql in hist_fields:
            select_parts.append(f"{field_sql} as {_sql_ident(field_name)}")

    select_clause = ",\n    ".join(select_parts)
    # Period scoping (ace#764): append the run's half-open visit-date window
    # when set. Default (no window) leaves the WHERE clause byte-identical.
    where_clause = _pipeline_scope_where(opportunity_id, pipeline_id) + _date_window_where(config)
    if only_usernames is not None:
        where_clause += f" AND username IN ({sql_in_list(only_usernames)})"

    with_clause = _build_cte_prologue(config, opportunity_id, include_owners=True)

    # Note: opportunity_id must appear in GROUP BY even though the WHERE clause
    # restricts it to a single value. The `first`/`last` aggregations use a
    # correlated subquery that references labs_raw_visit_cache.opportunity_id
    # from the outer query, and Postgres requires every correlated column to
    # be either grouped or aggregated — it doesn't infer constancy from the
    # WHERE filter. Grouping by opportunity_id is free here (it's constant
    # within the filter) but makes the subquery legal.
    query = f"""
        {with_clause}SELECT
            {select_clause}
        FROM {visit_source} AS labs_raw_visit_cache
        WHERE {where_clause}
        GROUP BY username, opportunity_id
        ORDER BY username
    """

    return query


def _resolve_linking_field_outer_expr(config: AnalysisPipelineConfig) -> str:
    """Build the SQL expression for the linking_field, used as the GROUP BY column.

    Resolution order:
    1. If linking_field is the name of a base column on labs_raw_visit_cache, use
       that column directly.
    2. Otherwise, look up linking_field as the name of a FieldComputation in
       config.fields and build its value the way every other extraction does
       (`_field_value_sql`): its paths, base columns allowed alongside form_json
       paths, preceded by any `conditional_paths`.
    3. If neither matches, raise.

    Why a field and not a base column: on real KMC data the baby is a case id whose
    path depends on the FORM, and Connect's `entity_id` is not the baby (#1224).
    Why the SAME value builder: this expression and the field's own column must
    agree. The linking field used to compile its paths separately and ignored
    `conditional_paths`, so a design-B registration grouped under the mother while
    its field -- and every indicator keyed on it -- said the baby.

    The expression is unqualified -- bare column references (`form_json`, `username`)
    resolve to the implicit FROM table at SQL evaluation time. This is the same
    convention `build_flw_aggregation_query` uses.
    """
    name = config.linking_field
    if name in RAW_VISIT_BASE_COLUMNS:
        return name

    # Look for a FieldComputation named the same as linking_field
    field_comp = config.get_field(name)
    if field_comp is None:
        raise ValueError(
            f"linking_field {name!r} is not a base column on labs_raw_visit_cache and "
            f"no FieldComputation with that name was found in config.fields. "
            f"Either use a base column name ({sorted(RAW_VISIT_BASE_COLUMNS)}) or declare "
            f"the linking field as a FieldComputation."
        )

    paths = field_comp.paths if field_comp.paths else [field_comp.path]
    if not paths or not any(paths):
        raise ValueError(
            f"linking_field FieldComputation {name!r} has no path or paths set; " f"cannot use as GROUP BY column."
        )
    return _field_value_sql(field_comp)


def _entity_stage_filters_where(config: AnalysisPipelineConfig) -> list[str]:
    """Extra WHERE predicates for entity-stage aggregation, sourced from `config.filters`.

    `build_entity_aggregation_query` previously scoped its read of
    `labs_raw_visit_cache` to just `_pipeline_scope_where` (opportunity + pipeline
    slot) and ignored `config.filters` entirely. FLW-stage aggregation exposes
    status as unconditional standard counters (total/approved/pending/rejected/
    flagged visits), so a status restriction there is just "read the right
    counter column" -- but entity-stage groups by an arbitrary `linking_field`
    and has no equivalent breakout, so a pipeline needing e.g. "approved visits
    only" had no way to restrict the row set before GROUP BY.

    Per-field `filter_path`/`filter_value` (see `_aggregation_to_sql`) is a
    per-field FILTER clause, not a row restriction, so it cannot fill this gap
    either. It also used to resolve every name through `_jsonb_path_to_sql`
    against `form_json` -- so `filter_path="status"` looked up a nonexistent
    `form_json->>'status'` and zeroed every row rather than filtering them.
    That half is fixed (`_filter_path_to_sql`, ace#2431); the row-restriction
    gap this function closes is not affected either way.

    This mirrors the status/flagged/date_from/date_to handling already proven
    correct in `build_visit_extraction_query` (same filter keys, same SQL
    shape) so entity-stage pipelines can rely on the identical `filters` dict
    convention. Only fires when a schema's `filters` sets one of these keys --
    every entity-stage template as of this change leaves `filters={}`, so the
    emitted query is byte-identical to before for all of them.
    """
    return _entity_filter_predicates(config, config.filters)


def _entity_filter_predicates(config: AnalysisPipelineConfig, filters: dict) -> list[str]:
    """`_entity_stage_filters_where` for an arbitrary `filters` dict -- a grouping's own
    filters, resolved against the pipeline's declared fields."""
    predicates: list[str] = []

    if "status" in filters:
        statuses = filters["status"]
        if not isinstance(statuses, list):
            statuses = [statuses]
        status_list = ", ".join(f"'{_sql_str(s)}'" for s in statuses)
        predicates.append(f"status IN ({status_list})")

    if "flagged" in filters:
        flagged = filters["flagged"]
        flagged_sql = "true" if flagged in (True, 1, "true", "True", "1") else "false"
        predicates.append(f"flagged = {flagged_sql}")

    if "date_from" in filters:
        predicates.append(f"visit_date >= '{_sql_str(filters['date_from'])}'")

    if "date_to" in filters:
        predicates.append(f"visit_date <= '{_sql_str(filters['date_to'])}'")

    predicates.extend(_field_filter_predicates(config, filters))

    return predicates


def build_entity_aggregation_query(
    config: AnalysisPipelineConfig,
    opportunity_id: int,
    *,
    only_entity_ids=None,
) -> str:
    """
    Build SQL query to aggregate raw visits to entity level.

    Mirrors `build_flw_aggregation_query` but groups by `config.linking_field`
    instead of username. Standard counters are total_visits + first/last_visit_date;
    the FLW status counters (approved/pending/rejected/flagged) are dropped because
    an entity is not approved-vs-rejected — its visits are. Templates that need
    those at entity level declare them as FieldComputations.

    Two pieces survive from the FLW shape:
    - A representative `username` column (first(username) per entity) — useful for
      "all entities served by this FLW" queries.
    - An `entity_name` column (first(entity_name) per entity) — denormalized from
      the base raw-visit column.

    `only_entity_ids` computes just those entities (their ids as the cache stores them, so
    `""` is the entity with no key): see `build_flw_aggregation_query`'s `only_usernames`.
    """
    if not config.linking_field:
        raise ValueError("config.linking_field must be set for entity-stage aggregation")

    # The RAW slot, not the pipeline id: every read below is of labs_raw_visit_cache (#1921).
    pipeline_id = config.raw_slot_id
    group_expr = _resolve_linking_field_outer_expr(config)

    # entity_id is the same expression as the GROUP BY — the row key.
    # `first` and `last` use ARRAY_AGG ORDER BY visit_date+visit_id internally,
    # so they work over any group expression — no need to special-case the
    # linking_field shape. pipeline_id is threaded through for forward-compat
    # with any future agg type that adds a correlated subquery.
    rep_username = _aggregation_to_sql("first", "username", "username", pipeline_id=pipeline_id)
    rep_entity_name = _aggregation_to_sql("first", "entity_name", "entity_name", pipeline_id=pipeline_id)

    select_parts = [
        f"({group_expr}) as entity_id",
        f"{rep_username} as username",
        f"{rep_entity_name} as entity_name",
        "COUNT(*) as total_visits",
        # Use _base_ prefix to avoid conflicts with custom config fields of the same name
        "MIN(visit_date) as _base_first_visit_date",
        "MAX(visit_date) as _base_last_visit_date",
    ]

    # Add custom fields from config. All aggregations (including first/last) go through
    # _aggregation_to_sql; first/last use ARRAY_AGG ORDER BY visit_date, visit_id so the
    # group column doesn't matter — works for any GROUP BY expression.
    #
    # Note: pre_aggregate_by and the mode_share aggregation aren't supported at entity
    # stage yet — both rely on a correlated subquery scoped to (opportunity_id, username)
    # and would need parameterization to work with linking-field grouping.
    for field in config.fields:
        if field.pre_aggregate_by:
            raise ValueError(
                f"pre_aggregate_by isn't supported at entity stage (field {field.name!r}). "
                "Track at the FLW-stage two-pass primitive — extend if needed."
            )

        value_expr = _field_value_sql(field)
        transformed_expr = _transform_to_sql(field, value_expr)

        if field.aggregation == "list":
            # Same SQL as _aggregation_to_sql("list"), which also honours the
            # per-field filter_path / filter_value.
            agg_expr = _aggregation_to_sql(
                "list",
                transformed_expr,
                field.name,
                filter_path=field.filter_path,
                filter_paths=field.filter_paths,
                filter_value=field.filter_value,
                filter_op=field.filter_op,
            )
            select_parts.append(f"{agg_expr} as {_sql_ident(field.name)}")
        else:
            agg_expr = _aggregation_to_sql(
                field.aggregation,
                transformed_expr,
                field.name,
                filter_path=field.filter_path,
                filter_paths=field.filter_paths,
                filter_value=field.filter_value,
                filter_op=field.filter_op,
                pipeline_id=pipeline_id,
            )
            select_parts.append(f"{agg_expr} as {_sql_ident(field.name)}")

    # Add histogram fields (same code as FLW — doesn't reference username)
    for hist in config.histograms:
        hist_fields = _build_histogram_fields(hist, opportunity_id)
        for field_name, field_sql in hist_fields:
            select_parts.append(f"{field_sql} as {_sql_ident(field_name)}")

    select_clause = ",\n    ".join(select_parts)
    where_clause = " AND ".join(
        [_pipeline_scope_where(opportunity_id, pipeline_id)] + _entity_stage_filters_where(config)
    )
    if only_entity_ids is not None:
        where_clause += f" AND {entity_key_in_sql(group_expr, only_entity_ids)}"

    visit_source = _visit_source_sql(config, opportunity_id)
    # Entity-stage doesn't currently use pre_aggregate_by/attribute_to, so the
    # owner-attribution CTEs aren't needed here (include_owners=False). The
    # joined-visits CTE is still emitted when joins are configured.
    with_clause = _build_cte_prologue(config, opportunity_id, include_owners=False)

    # GROUP BY the linking-field expression and opportunity_id (same reasoning as FLW —
    # opportunity_id is used by correlated subqueries and must be grouped or aggregated).
    query = f"""
        {with_clause}SELECT
            {select_clause}
        FROM {visit_source} AS labs_raw_visit_cache
        WHERE {where_clause}
        GROUP BY ({group_expr}), opportunity_id
        ORDER BY entity_id
    """

    return query


def entity_key_in_sql(group_expr: str, entity_ids) -> str:
    """A predicate true for the rows whose entity key is one of ``entity_ids``, matched the way the entity
    cache stores the key: as text, with a missing key stored as ``""``."""
    ids = [str(i) for i in entity_ids]
    terms = [f"({group_expr})::text IN ({sql_in_list(ids)})"] if ids else ["FALSE"]
    if "" in ids:
        terms.append(f"({group_expr}) IS NULL")
    return "(" + " OR ".join(terms) + ")"


def entity_key_sql(config: AnalysisPipelineConfig) -> str:
    """The SQL expression, over a raw-cache row, of the key an entity-stage config groups by."""
    return _resolve_linking_field_outer_expr(config)


def execute_entity_aggregation(
    config: AnalysisPipelineConfig,
    opportunity_id: int,
    *,
    only_entity_ids=None,
) -> list[dict]:
    """Execute entity aggregation query and return results as list of dicts."""
    query = build_entity_aggregation_query(config, opportunity_id, only_entity_ids=only_entity_ids)

    logger.info(f"[SQL] Executing entity aggregation query for opp {opportunity_id}")
    logger.debug(f"[SQL] Query:\n{query}")

    with connection.cursor() as cursor:
        cursor.execute(query)
        columns = [col[0] for col in cursor.description]
        rows = cursor.fetchall()

    results = []
    for row in rows:
        row_dict = {col: val for col, val in zip(columns, row)}
        results.append(row_dict)

    logger.info(f"[SQL] Aggregated {len(results)} entities")
    return results


# -----------------------------------------------------------------------------
# Grouped entity aggregation: composite keys and several named groupings
# -----------------------------------------------------------------------------
#
# One pipeline, several summaries of the same rows (`AnalysisPipelineConfig.groupings`,
# or one composite `group_by`). The expensive part of an entity aggregation is not the
# GROUP BY but the per-row JSON extraction feeding it: every field's value, every
# per-field filter and every filter key is a `form_json -> ... ->> ...` walk. Run as
# separate pipelines (workflow 23891: nine over one 173,488-row Drive source), that
# walk is repeated per pipeline. Here it runs ONCE: the extraction pass writes every
# key, value and predicate any grouping needs into a temp table, and each grouping is
# then a plain GROUP BY over those typed columns.
#
# Why a temp table and not one UNION ALL: groupings have different keys and fields,
# so a UNION would need NULL placeholders typed to match each aggregate, and an
# untyped NULL branch resolves to text and then fails against a numeric one. Separate
# SELECTs over one table return each grouping with exactly the column types the
# single-grouping entity query returns -- which is what lets a grouping's rows equal
# the same grouping run as its own pipeline.

GROUPED_ROWS_TABLE = "_labs_grouped_rows"


@dataclass
class GroupedQuery:
    spec: GroupingSpec
    fields: list
    histograms: list
    sql: str


@dataclass
class GroupedAggregationPlan:
    """The statements of one grouped aggregation: extract once, group N times, drop."""

    table: str
    extract_sql: str
    queries: list[GroupedQuery]
    drop_sql: str

    def script(self) -> str:
        """The whole plan as one readable SQL script (for pipeline_sql)."""
        parts = [_format_sql(self.extract_sql) + ";"]
        for q in self.queries:
            label = q.spec.name or "group_by"
            parts.append(f"-- grouping: {label} ({', '.join(q.spec.group_by)})\n" + _format_sql(q.sql) + ";")
        parts.append(self.drop_sql + ";")
        return "\n\n".join(parts)


def _group_key_expr(config: AnalysisPipelineConfig, name: str) -> str:
    """A group key's per-row value -- resolved exactly as `linking_field` is
    (`_resolve_linking_field_outer_expr`), so `group_by: [x]` groups like
    `linking_field: x`: a base column is used bare, a field through `_field_value_sql`."""
    if name in RAW_VISIT_BASE_COLUMNS:
        return name
    field_comp = config.get_field(name)
    if field_comp is None:
        raise ValueError(f"group_by field {name!r} is neither a base column nor a declared field")
    return _field_value_sql(field_comp)


def grouping_members(config: AnalysisPipelineConfig, spec: GroupingSpec) -> tuple[list, list]:
    """The (fields, histograms) a grouping aggregates: its `fields` restriction (all
    when None), minus its own keys, whose column is the key value itself."""
    wanted = None if spec.fields is None else set(spec.fields)
    fields = [f for f in config.fields if f.name not in spec.group_by and (wanted is None or f.name in wanted)]
    hists = [h for h in config.histograms if wanted is None or h.name in wanted]
    return fields, hists


def build_grouped_aggregation_plan(
    config: AnalysisPipelineConfig,
    opportunity_id: int,
    table: str = GROUPED_ROWS_TABLE,
) -> GroupedAggregationPlan:
    """The statements that compute every grouping of `config` in one extraction pass.

    The pipeline's own entity-stage `filters` scope the extraction (as they scope
    `build_entity_aggregation_query`); a grouping's `filters` become one boolean
    column, applied by that grouping's GROUP BY only.
    """
    groupings = config.effective_groupings()
    if not groupings:
        raise ValueError("config declares no group_by / groupings")
    table = _sql_ident(table)
    pipeline_id = config.raw_slot_id

    members = [(spec, *grouping_members(config, spec)) for spec in groupings]
    key_names = list(dict.fromkeys(k for spec in groupings for k in spec.group_by))
    value_fields = list({f.name: f for _, fields, _ in members for f in fields}.values())
    hists = list({h.name: h for _, _, hs in members for h in hs}.values())

    for f in value_fields:
        if f.pre_aggregate_by:
            raise ValueError(f"pre_aggregate_by isn't supported at entity stage (field {f.name!r})")
        if f.aggregation in ("mode_share", "dup_share"):
            raise ValueError(f"{f.aggregation} isn't supported in a grouping (field {f.name!r})")

    select = ["visit_id", "visit_date", "username", "entity_name"]
    for key in key_names:
        select.append(f"({_group_key_expr(config, key)}) AS {_sql_ident('_k_' + key)}")
    for f in value_fields:
        select.append(f"{_transform_to_sql(f, _field_value_sql(f))} AS {_sql_ident('_v_' + f.name)}")
        predicate = _per_field_filter_predicate(f.name, f.filter_path, f.filter_paths, f.filter_value, f.filter_op)
        if predicate:
            select.append(f"({predicate}) AS {_sql_ident('_p_' + f.name)}")
    for h in hists:
        paths = h.paths if h.paths else [h.path]
        select.append(f"{_transform_to_sql(h, _paths_to_coalesce_sql(paths))} AS {_sql_ident('_h_' + h.name)}")
    for i, spec in enumerate(groupings):
        predicates = _entity_filter_predicates(config, spec.filters)
        if predicates:
            joined = " AND ".join(f"({p})" for p in predicates)
            select.append(f"COALESCE({joined}, false) AS _f_{i}")

    where_clause = " AND ".join(
        [_pipeline_scope_where(opportunity_id, pipeline_id)] + _entity_stage_filters_where(config)
    )
    visit_source = _visit_source_sql(config, opportunity_id)
    with_clause = _build_cte_prologue(config, opportunity_id, include_owners=False)
    select_clause = ",\n    ".join(select)
    extract_sql = f"""
        CREATE TEMP TABLE {table} ON COMMIT DROP AS
        {with_clause}SELECT
            {select_clause}
        FROM {visit_source} AS labs_raw_visit_cache
        WHERE {where_clause}
    """

    queries = []
    for i, (spec, fields, spec_hists) in enumerate(members):
        keys = [_sql_ident("_k_" + k) for k in spec.group_by]
        parts = list(keys) + [
            f"{_aggregation_to_sql('first', 'username', 'username')} as username",
            f"{_aggregation_to_sql('first', 'entity_name', 'entity_name')} as entity_name",
            "COUNT(*) as total_visits",
            "MIN(visit_date) as _base_first_visit_date",
            "MAX(visit_date) as _base_last_visit_date",
        ]
        for f in fields:
            has_predicate = bool(
                _per_field_filter_predicate(f.name, f.filter_path, f.filter_paths, f.filter_value, f.filter_op)
            )
            agg = _aggregation_to_sql(
                f.aggregation,
                _sql_ident("_v_" + f.name),
                f.name,
                predicate_sql=_sql_ident("_p_" + f.name) if has_predicate else "",
            )
            parts.append(f"{agg} as {_sql_ident(f.name)}")
        for h in spec_hists:
            for name, sql in _histogram_fields_from_expr(h, _sql_ident("_h_" + h.name)):
                parts.append(f"{sql} as {_sql_ident(name)}")
        where = f"\n        WHERE _f_{i}" if _entity_filter_predicates(config, spec.filters) else ""
        group = ", ".join(keys)
        select_list = ",\n    ".join(parts)
        sql = f"""
        SELECT
            {select_list}
        FROM {table}{where}
        GROUP BY {group}
        ORDER BY {group}
    """
        queries.append(GroupedQuery(spec=spec, fields=fields, histograms=spec_hists, sql=sql))

    return GroupedAggregationPlan(
        table=table, extract_sql=extract_sql, queries=queries, drop_sql=f"DROP TABLE IF EXISTS {table}"
    )


def execute_grouped_aggregation(
    config: AnalysisPipelineConfig,
    opportunity_id: int,
) -> list[tuple[GroupedQuery, list[dict]]]:
    """Run every grouping of `config` (one extraction pass); `[(query, rows)]` in
    declaration order. Rows are dicts keyed like the SELECT (`_k_<key>` for keys)."""
    import uuid

    from django.db import transaction

    plan = build_grouped_aggregation_plan(
        config, opportunity_id, table=f"{GROUPED_ROWS_TABLE}_{uuid.uuid4().hex[:12]}"
    )
    out = []
    logger.info(f"[SQL] Grouped aggregation for opp {opportunity_id}: {len(plan.queries)} grouping(s), one extraction")
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(plan.extract_sql)
        try:
            for q in plan.queries:
                cursor.execute(q.sql)
                columns = [col[0] for col in cursor.description]
                out.append((q, [dict(zip(columns, row)) for row in cursor.fetchall()]))
        finally:
            cursor.execute(plan.drop_sql)
    return out


def execute_flw_aggregation(
    config: AnalysisPipelineConfig,
    opportunity_id: int,
    *,
    only_usernames=None,
) -> list[dict]:
    """Execute FLW aggregation query and return results as list of dicts."""
    query = build_flw_aggregation_query(config, opportunity_id, only_usernames=only_usernames)

    logger.info(f"[SQL] Executing FLW aggregation query for opp {opportunity_id}")
    logger.debug(f"[SQL] Query:\n{query}")

    with connection.cursor() as cursor:
        cursor.execute(query)
        columns = [col[0] for col in cursor.description]
        rows = cursor.fetchall()

    results = []
    for row in rows:
        row_dict = {}
        for col, val in zip(columns, row):
            # Convert arrays to Python lists
            if isinstance(val, list):
                row_dict[col] = val
            else:
                row_dict[col] = val
        results.append(row_dict)

    logger.info(f"[SQL] Aggregated {len(results)} FLWs")
    return results


# -----------------------------------------------------------------------------
# Visit-level extraction (no aggregation)
# -----------------------------------------------------------------------------


def _visit_select_parts(config: AnalysisPipelineConfig, only_fields=None) -> tuple[list[str], list[str]]:
    """The SELECT list of a visit extraction: the base visit columns, then one term
    per field (`only_fields` narrows it to those names), and the computed names.

    One builder for the single-opportunity extraction and the multi-opportunity one
    the semantic layer reads, so the two cannot disagree about a field.
    """
    # Base visit fields. Shared with the window-reference and shadow-collision
    # checks so a column can't be validatable-but-unselectable, or the reverse
    # (#1198). `flag_reason` is JSONB and `date_created` a timestamp; both are
    # cast in `_visit_passthrough_select` so they survive a JSON round-trip.
    select_parts = [_visit_passthrough_select(c) for c in VISIT_SELECT_COLUMNS]

    # Check if any field needs full visit context (form_json, images)
    needs_full_context = False
    for field in _selected_fields(config, only_fields):
        if field.extractor and callable(field.extractor):
            needs_full_context = True
            break
        if field.transform and callable(field.transform):
            import inspect

            sig = inspect.signature(field.transform)
            params = list(sig.parameters.keys())
            if "visit_data" in params or len(params) == 0:
                needs_full_context = True
                break

    # Include form_json and images if needed
    if needs_full_context:
        select_parts.extend(["form_json", "images"])

    # Track computed field names for JSON building
    computed_field_names = []

    # Add computed fields from config (no aggregation, just extraction + transform)
    for field in _selected_fields(config, only_fields):
        # Handle extractor fields — need post-processing with full visit context
        if field.extractor and callable(field.extractor):
            select_parts.append(f"NULL as {_sql_ident(field.name)}")
            computed_field_names.append(field.name)
            continue

        # Skip fields that will be computed from full visit context (special markers like __images__)
        if field.transform and callable(field.transform):
            import inspect

            sig = inspect.signature(field.transform)
            params = list(sig.parameters.keys())
            if "visit_data" in params or len(params) == 0:
                # This field will be computed in post-processing with full visit context
                # Don't try to extract from form_json, just add a NULL placeholder
                select_parts.append(f"NULL as {_sql_ident(field.name)}")
                computed_field_names.append(field.name)
                continue

        value_expr = _field_value_sql(field)
        transformed_expr = _transform_to_sql(field, value_expr)
        select_parts.append(f"{transformed_expr} as {_sql_ident(field.name)}")
        computed_field_names.append(field.name)

    return select_parts, computed_field_names


#: One read of a form field: a quoted literal (skipped, so text that looks like a read is left alone),
#: or `form_json`, the sections walked through, and the key read.
_FORM_READ_RE = re.compile(r"'(?:[^']|'')*'|\bform_json((?:->'(?:[^']|'')*')+)->>")
_FORM_SECTION_RE = re.compile(r"->'(?:[^']|'')*'")


def _share_form_sections(select_clause: str) -> tuple[str, dict[str, str]]:
    """`select_clause` reading each form section it uses more than once from a column of its own.

    `form_json->'form'->'case'->>'x'` copies the whole of `form`, then the whole of `case`, for every
    field read. With a section taken out once, each field costs one key lookup. Returns the clause and
    `{section path: column}`; the same operators run on the same values, so nothing read changes.
    """
    uses: dict[str, int] = {}
    for m in _FORM_READ_RE.finditer(select_clause):
        if m.group(1):
            uses[m.group(1)] = uses.get(m.group(1), 0) + 1
    shared = {path: f"labs_form_section_{i}" for i, path in enumerate(p for p, n in uses.items() if n > 1)}

    def read(m):
        column = shared.get(m.group(1))
        return f"{column}->>" if column else m.group(0)

    return _FORM_READ_RE.sub(read, select_clause), shared


def _raw_visit_source(select_clause: str, where_sql: str) -> tuple[str, str, str]:
    """The SELECT list, FROM-source and WHERE of a visit read that opens each form ONCE per row.

    `form_json` is ~8 KB per visit and stored out of line (TOAST), and Postgres
    fetches an out-of-line value again for EVERY reference in a SELECT list. A
    pipeline with eight fields fetched each row's JSON eight times. Measured on
    prod (3,000 visits of opp 2155, seven rounds): 8 references took 266 ms and
    105,552 buffer hits; the same SELECT over a once-read value took 140 ms and
    11,287 hits.

    The fence is the subquery's `OFFSET 0`: it stops the planner from flattening
    the subquery, which would inline `form_json || '{}'` back into every
    reference. The concat yields an in-memory copy of the same object, so the
    outer SELECT reads that copy. The scope and filters go inside the subquery,
    so the index scan is unchanged.

    A second fenced subquery does the same for the sections of a form
    (`_share_form_sections`). Over 12,000 visits the 36 indicators of a registry
    with 265 field reads took 0.7 s without it and 0.33 s with it.

    Returns (select, source, where) for
    `SELECT {select} FROM {source} AS labs_raw_visit_cache WHERE {where}`.
    A SELECT that names `form_json` at most once gains nothing and would pay a
    fetch it may never have needed, so it keeps the plain table.
    """
    if select_clause.count("form_json") < 2:
        return select_clause, "labs_raw_visit_cache", where_sql
    from connect_labs.labs.analysis.backends.sql.models import RawVisitCache

    columns = [f.column for f in RawVisitCache._meta.concrete_fields if f.column != "form_json"]
    source = (
        f"(SELECT {', '.join(columns)}, form_json || '{{}}'::jsonb AS form_json "
        f"FROM labs_raw_visit_cache WHERE {where_sql} OFFSET 0)"
    )
    select_clause, sections = _share_form_sections(select_clause)
    if sections:
        taken = ", ".join(f"form_json{path} AS {column}" for path, column in sections.items())
        source = f"(SELECT {', '.join(columns)}, form_json, {taken} FROM {source} AS opened OFFSET 0)"
    return select_clause, source, "TRUE"


def _selected_fields(config: AnalysisPipelineConfig, only_fields) -> list:
    if only_fields is None:
        return list(config.fields)
    wanted = set(only_fields)
    return [f for f in config.fields if f.name in wanted]


def build_visit_extraction_query(
    config: AnalysisPipelineConfig,
    opportunity_id: int,
    *,
    extra_where=(),
) -> str:
    """
    Build SQL query to extract computed fields for each visit (no aggregation).

    Returns one row per visit with base fields + computed fields from config.
    `extra_where` adds predicates over the raw row (`incremental` reads one range of
    changed rows at a time).
    """
    select_parts, computed_field_names = _visit_select_parts(config)

    select_clause = ",\n    ".join(select_parts)

    # Build WHERE clause with filters. Pipeline-id scope is required so we
    # don't read another pipeline's rows for the same opp (#116).
    where_clauses = [
        _pipeline_scope_where(opportunity_id, config.raw_slot_id),
        *_visit_filter_predicates(config),
        *extra_where,
    ]
    where_clause = " AND ".join(where_clauses)

    # If joins are configured, swap in the join-extended source for both the
    # plain extraction path and the window-wrapped path below. Visit-level
    # extraction has no per-row correlated subqueries, so the joined-visits
    # CTE here is mostly for symmetry with the FLW builder; the perf benefit
    # is small but the structure stays uniform.
    visit_source = _visit_source_sql(config, opportunity_id)
    with_clause = _build_cte_prologue(config, opportunity_id, include_owners=False)
    if visit_source == "labs_raw_visit_cache":
        # A joined source already reads form_json once, inside its MATERIALIZED CTE.
        select_clause, visit_source, where_clause = _raw_visit_source(select_clause, where_clause)

    # If no window fields, emit the simple flat extraction query.
    if not config.window_fields:
        query = f"""
            {with_clause}SELECT
                {select_clause}
            FROM {visit_source} AS labs_raw_visit_cache
            WHERE {where_clause}
            ORDER BY visit_id
        """
        return query, computed_field_names

    # Window-field path: wrap the extraction in a subquery so window functions
    # can reference both base columns and extracted/computed columns by name.
    # Each WindowFieldComputation appends a SELECT-list expression in the outer
    # query, plus its column name to the computed_field_names tally.
    window_select_parts: list[str] = []
    for wf in config.window_fields:
        window_select_parts.append(_window_field_to_sql(wf))
        computed_field_names.append(wf.name)

    window_select_clause = ",\n        ".join(window_select_parts)

    # Post-extraction filters apply AFTER extraction and BEFORE window
    # functions, so e.g. a `latitude IS NOT NULL` filter excludes GPS-less
    # rows from the LAG window's view. Translate each filter into a SQL
    # predicate on the extracted column.
    extracted_filter_clause = ""
    if config.extracted_filters:
        predicates = []
        for f in config.extracted_filters:
            field_name = f.get("field")
            op = f.get("op", "is_not_null")
            if not field_name:
                continue
            if op == "is_not_null":
                predicates.append(f"{_sql_ident(field_name)} IS NOT NULL")
            elif op == "is_null":
                predicates.append(f"{_sql_ident(field_name)} IS NULL")
            else:
                raise ValueError(f"Unknown extracted_filter op {op!r} for field {field_name!r}")
        if predicates:
            extracted_filter_clause = "WHERE " + " AND ".join(predicates)

    query = f"""
        {with_clause}SELECT
            base.*,
            {window_select_clause}
        FROM (
            SELECT * FROM (
                SELECT
                    {select_clause}
                FROM {visit_source} AS labs_raw_visit_cache
                WHERE {where_clause}
            ) extracted
            {extracted_filter_clause}
        ) base
        ORDER BY visit_id
    """
    return query, computed_field_names


def build_multi_opportunity_visit_extraction(
    config: AnalysisPipelineConfig,
    opportunity_ids,
    *,
    only_fields=None,
    extra_select=(),
    extra_predicates=(),
) -> str:
    """One row per visit across SEVERAL opportunities -- the semantic layer's Layer 1.

    The engine builds this itself, from the same SELECT list as
    `build_visit_extraction_query`, so the scope, the pipeline's row filters and the
    in-progress-download guard are the engine's, in one place. The semantic layer
    used to take the single-opportunity SQL as TEXT, cut its WHERE at the scope and
    write its own, and every cut lost something the engine had put there: the
    pipeline's status filter, then the `visit_count > 0` guard (#1684), then the
    raw-cache slot, which read every other source cached for the opportunity -- HQ
    forms, OCS sessions -- as visits. Three bugs of one shape; building the query
    here ends the shape.

    Each visit is kept once: the freshest finalized copy (latest `expires_at`),
    since a slot can hold a stale generation beside the current one.

    `only_fields` narrows the field list (a lookup reads just the fields it names);
    `extra_select` adds `<expr> as <name>` terms over the same rows (another
    pipeline's field on the same forms -- see `field_value_sql`).
    `extra_predicates` are caller conditions on base columns, applied in the scan so
    a one-worker read costs one worker. A pipeline's `joins` read the computed cache
    of ONE opportunity and are refused; its `window_fields` belong to the pipeline's
    own output and are not computed here (a registry declares its own).
    """
    if config.joins:
        raise ValueError(
            "a pipeline with joins cannot feed a multi-opportunity extraction: its join reads "
            "one opportunity's computed cache"
        )
    opps = [int(o) for o in opportunity_ids]
    if not opps:
        raise ValueError("build_multi_opportunity_visit_extraction needs at least one opportunity")

    select_parts, _ = _visit_select_parts(config, only_fields)
    select_clause = ",\n    ".join(["opportunity_id", "pipeline_id", *select_parts, *extra_select])
    slot = config.raw_slot_id
    slot_sql = "pipeline_id IS NULL" if slot is None else f"pipeline_id = {int(slot)}"
    where = [
        f"opportunity_id IN ({','.join(str(o) for o in opps)})",
        slot_sql,
        "visit_count > 0",
        *_visit_filter_predicates(config),
        *extra_predicates,
    ]
    select_clause, source, where_sql = _raw_visit_source(select_clause, " AND ".join(where))
    with_clause = _build_cte_prologue(config, opps[0], include_owners=False)
    return f"""{with_clause}SELECT DISTINCT ON (opportunity_id, visit_id)
    {select_clause}
FROM {source} AS labs_raw_visit_cache
WHERE {where_sql}
ORDER BY opportunity_id, visit_id, expires_at DESC, pipeline_id"""


def field_value_sql(config: AnalysisPipelineConfig, name: str) -> str | None:
    """The SQL one field of `config` computes over a raw-cache row, or None when the
    pipeline has no such field or computes it in Python (an extractor, or a
    transform that reads the whole visit) -- which SQL cannot read."""
    import inspect

    for field in config.fields:
        if field.name != name:
            continue
        if field.extractor and callable(field.extractor):
            return None
        if field.transform and callable(field.transform):
            params = list(inspect.signature(field.transform).parameters)
            if "visit_data" in params or not params:
                return None
        return _transform_to_sql(field, _field_value_sql(field))
    return None


def _window_field_to_sql(wf: "WindowFieldComputation") -> str:  # noqa: F821
    """Translate a WindowFieldComputation into a SELECT-list expression.

    The expression references columns from the wrapping subquery (`base.<col>`)
    and uses an inline `OVER (PARTITION BY ... ORDER BY ...)` window. Each
    operation has its own SQL pattern.

    Inline windows are simpler than a top-level `WINDOW w AS (...)` clause when
    each window field has its own partitioning; they don't require coordinating
    a unique window name across fields.
    """
    if wf.operation == "lag_haversine":
        # Every identifier below is user/MCP-supplied via the pipeline schema
        # (window_fields[].name/partition_by/order_by/lat_field/lon_field reach
        # here through pipeline_update_schema / pipeline_preview). Force each
        # through _sql_ident so a crafted name like
        # ``d, (SELECT ... ) AS leak`` can't break out of the SELECT alias —
        # the same guard every other alias/column in this builder uses. The
        # config layer validates the four references against declared fields,
        # but wf.name is otherwise unchecked; this closes it at the sink.
        part_by = _sql_ident(wf.partition_by)
        order_by = _sql_ident(wf.order_by)
        lat_field = _sql_ident(wf.lat_field)
        lon_field = _sql_ident(wf.lon_field)
        name = _sql_ident(wf.name)
        window_spec = f"PARTITION BY base.{part_by} ORDER BY base.{order_by}"
        return (
            f"haversine_meters("
            f"LAG(base.{lat_field}::float) OVER ({window_spec}), "
            f"LAG(base.{lon_field}::float) OVER ({window_spec}), "
            f"base.{lat_field}::float, "
            f"base.{lon_field}::float"
            f") AS {name}"
        )
    raise ValueError(f"Unknown window operation {wf.operation!r} in field {wf.name!r}")


def execute_visit_extraction(
    config: AnalysisPipelineConfig,
    opportunity_id: int,
    *,
    extra_where=(),
) -> tuple[list[dict], list[str]]:
    """
    Execute visit extraction query and return results.

    Returns:
        Tuple of (visit_dicts, computed_field_names):
        - visit_dicts: List of dicts with base fields + computed fields
        - computed_field_names: List of field names that are computed (for VisitRow.computed)
    """
    query, computed_field_names = build_visit_extraction_query(config, opportunity_id, extra_where=extra_where)

    logger.info(f"[SQL] Executing visit extraction query for opp {opportunity_id}")
    logger.debug(f"[SQL] Query:\n{query}")

    with connection.cursor() as cursor:
        cursor.execute(query)
        columns = [col[0] for col in cursor.description]
        rows = cursor.fetchall()

    results = []
    for row in rows:
        row_dict = {}
        for col, val in zip(columns, row):
            row_dict[col] = val
        results.append(row_dict)

    logger.info(f"[SQL] Extracted {len(results)} visits with {len(computed_field_names)} computed fields")
    return results, computed_field_names


# -----------------------------------------------------------------------------
# SQL Preview (for debugging/testing)
# -----------------------------------------------------------------------------


def generate_sql_preview(
    config: AnalysisPipelineConfig,
    opportunity_id: int,
) -> dict:
    """
    Generate SQL query strings without executing them.

    This is useful for debugging and testing queries in external tools like psql.

    Args:
        config: Pipeline configuration
        opportunity_id: Opportunity ID to use in WHERE clause

    Returns:
        Dictionary containing:
        - visit_extraction_sql: SQL for extracting visit-level data
        - flw_aggregation_sql: SQL for aggregating to FLW level (if terminal_stage is AGGREGATED)
        - field_expressions: Dict mapping field names to their SQL extraction expressions
        - histogram_expressions: Dict mapping histogram names to their bin SQL expressions
        - terminal_stage: Which query represents the final output
    """
    from connect_labs.labs.analysis.config import CacheStage
    from connect_labs.labs.analysis.person_keys import hide_salt

    result = {
        "terminal_stage": config.terminal_stage.value,
        "field_expressions": {},
        "histogram_expressions": {},
        # The extraction's row filters, apart from its scope -- for a caller that
        # re-scopes the extraction (semantic Layer 1) and must keep them.
        "visit_filter_predicates": _visit_filter_predicates(config),
    }

    # Generate field extraction expressions
    for field in config.fields:
        value_expr = _field_value_sql(field)
        transformed_expr = _transform_to_sql(field, value_expr)
        result["field_expressions"][field.name] = {
            "paths": field.get_paths(),
            "conditional_paths": field.conditional_paths or [],
            "extraction_sql": value_expr,
            "transformed_sql": transformed_expr,
            "aggregation": field.aggregation,
        }

    # Generate histogram expressions
    for hist in config.histograms:
        paths = hist.paths if hist.paths else [hist.path]
        value_expr = _paths_to_coalesce_sql(paths)
        transformed_expr = _transform_to_sql(hist, value_expr)

        bin_expressions = {}
        bin_width = (hist.upper_bound - hist.lower_bound) / hist.num_bins

        for i in range(hist.num_bins):
            bin_lower = hist.lower_bound + (i * bin_width)
            bin_upper = bin_lower + bin_width
            lower_str = str(bin_lower).replace(".", "_")
            upper_str = str(bin_upper).replace(".", "_")
            bin_name = f"{hist.bin_name_prefix}_{lower_str}_{upper_str}_visits"

            if i == 0 and hist.include_out_of_range:
                bin_sql = f"COUNT(*) FILTER (WHERE {transformed_expr} < {bin_upper})"
            elif i == hist.num_bins - 1 and hist.include_out_of_range:
                bin_sql = f"COUNT(*) FILTER (WHERE {transformed_expr} >= {bin_lower})"
            elif i == hist.num_bins - 1:
                bin_sql = (
                    f"COUNT(*) FILTER (WHERE {transformed_expr} >= {bin_lower} AND {transformed_expr} <= {bin_upper})"
                )
            else:
                bin_sql = (
                    f"COUNT(*) FILTER (WHERE {transformed_expr} >= {bin_lower} AND {transformed_expr} < {bin_upper})"
                )

            bin_expressions[bin_name] = bin_sql

        result["histogram_expressions"][hist.name] = {
            "paths": paths,
            "extraction_sql": value_expr,
            "transformed_sql": transformed_expr,
            "bins": bin_expressions,
        }

    # Generate visit extraction query
    visit_query, computed_fields = build_visit_extraction_query(config, opportunity_id)
    result["visit_extraction_sql"] = _format_sql(visit_query)
    result["computed_fields"] = computed_fields

    # Generate FLW aggregation query if applicable
    if config.terminal_stage == CacheStage.AGGREGATED:
        flw_query = build_flw_aggregation_query(config, opportunity_id)
        result["flw_aggregation_sql"] = _format_sql(flw_query)
    else:
        result["flw_aggregation_sql"] = None

    # Composite / multiple groupings: the extraction pass and each grouping's
    # GROUP BY, as one script. Only present when the pipeline declares them, so
    # every other pipeline's preview keeps its keys.
    if config.effective_groupings():
        plan = build_grouped_aggregation_plan(config, opportunity_id)
        result["grouped_aggregation_sql"] = plan.script()
        result["groupings"] = [
            {
                "name": q.spec.name,
                "group_by": q.spec.group_by,
                "filters": q.spec.filters,
                "fields": [f.name for f in q.fields],
            }
            for q in plan.queries
        ]

    # This text is shown to people and agents; the salt behind person keys is not theirs to see.
    return hide_salt(result)


def _format_sql(sql: str) -> str:
    """Format SQL for readability."""
    # Remove excess whitespace but keep structure
    lines = sql.strip().split("\n")
    formatted_lines = []
    for line in lines:
        stripped = line.strip()
        if stripped:
            formatted_lines.append(stripped)
    return "\n".join(formatted_lines)
