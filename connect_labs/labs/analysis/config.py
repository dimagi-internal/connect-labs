"""
Configuration classes for declarative analysis setup.

Supports complex JSON path extraction like:
    form_json -> 'form' -> 'additional_case_info' ->> 'childs_age_in_month'

Becomes:
    FieldComputation(
        name="child_age_months",
        path="form.additional_case_info.childs_age_in_month",
        aggregation="first"  # or "avg", "sum", etc.
    )
"""

import hashlib
import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Literal, get_args

logger = logging.getLogger(__name__)

AggregationType = Literal[
    "sum",
    "avg",
    "count",
    "min",
    "max",
    "list",
    "first",
    "last",
    "count_unique",
    "count_distinct",
    "median",
    "mode",
    "mode_share",
    "dup_share",
]

# Single source of truth for valid aggregation names — derived from the
# Literal so adding a new aggregation in one place stays in sync.
VALID_AGGREGATIONS = frozenset(get_args(AggregationType))


# Comparison operations available on FieldComputation.filter_path/filter_value.
# - `eq`: exact equality (default; preserves prior behaviour).
# - `contains_word`: filter_path's value is treated as a whitespace-separated
#   token list; matches if filter_value is one of the tokens. Mirrors V1
#   logic like `if "ebf" in bf_status.split()` for multi-select form fields.
FilterOp = Literal["eq", "contains_word"]

VALID_FILTER_OPS = frozenset(get_args(FilterOp))


# Base columns on labs_raw_visit_cache that ship with every visit. A FieldComputation
# whose `name` collides with one of these silently shadows the base column in the
# extraction query — the result is the JSONB-extracted value (typically a string)
# instead of the typed base column. That breaks downstream consumers that assume
# the typed shape (e.g. VisitRow.to_dict() calling .isoformat() on visit_date).
# AnalysisPipelineConfig.__post_init__ raises on collision rather than letting the
# silent override happen — the fix is to namespace the custom field (e.g. rename
# `visit_date` → `form_visit_date` if it extracts a different value than the base).
#
# There used to be three of these lists — this one, `_BASE_VISIT_COLUMNS` for
# window-reference validation, and the literal SELECT in
# `build_visit_extraction_query` — and all three disagreed. `review_status` was
# in this one but not the window list; `visit_datetime` was in the window list
# and is not a column at all; and the SELECT emitted ten names that matched
# neither. So a window field could legally partition by a column that does not
# exist and illegally partition by one that does, while `flag_reason`,
# `date_created` and `review_status` were stored on every row and reachable from
# nowhere (#1198). One definition now feeds all three.
RAW_VISIT_BASE_COLUMNS = frozenset(
    {
        "visit_id",
        "username",
        "deliver_unit",
        "deliver_unit_id",
        "entity_id",
        "entity_name",
        "visit_date",
        "status",
        "reason",
        "location",
        "flagged",
        "flag_reason",
        "form_json",
        "completed_work",
        "status_modified_date",
        "review_status",
        "review_created_on",
        "justification",
        "date_created",
        "completed_work_id",
        "images",
        "user_id",
        "user_visit_id",
    }
)

# The JSONB subset of RAW_VISIT_BASE_COLUMNS. A field or filter naming one of
# these has to read its LOGICAL value rather than its serialization, because
# `::text` on a JSONB column is wrong in both directions: `{}` renders as the
# two-character string `'{}'`, which is not empty, so a `count` counted every
# unflagged visit; and a JSON string renders WITH its quotes, so a
# `filter_value` a schema author wrote could never match. Both were silent --
# the numbers were plausible and `fields_all_null` is NULL-only, so it saw
# neither (dimagi-internal/ace#2431). `_jsonb_base_column_text_sql` is the
# expression; this is the set it applies to.
#
# Kept as a literal and checked against the model by test rather than derived by
# import, matching RAW_VISIT_BASE_COLUMNS above: `test_visit_base_columns`
# asserts this is exactly the JSONField subset, so a new JSONB base column
# cannot be added without landing here too.
RAW_VISIT_JSONB_BASE_COLUMNS = frozenset(
    {
        "flag_reason",
        "form_json",
        "completed_work",
        "images",
    }
)

# The base columns `build_visit_extraction_query` puts in its SELECT, in order.
# A visit-level pipeline can only render what this emits, so a column that is on
# the model but missing here is stored-and-unreachable — which is exactly what
# #1198 reported for the last three entries.
#
# Not simply "every column": the cache bookkeeping (`expires_at`, `pipeline_id`,
# …) is not visit data, and `form_json`/`images` are added conditionally further
# down because they are large and only some configs need them.
VISIT_SELECT_COLUMNS = (
    "visit_id",
    "username",
    "visit_date",
    "status",
    "flagged",
    "location",
    "deliver_unit",
    "deliver_unit_id",
    "entity_id",
    "entity_name",
    "flag_reason",
    "date_created",
    "review_status",
)

# Of those, the ones `VisitRow` has no attribute for. They ride in `computed`
# instead, which is what makes them survive the `ComputedVisitCache` round-trip
# (that table denormalizes only eight base columns, and its `computed_fields`
# JSONB is the only part that carries anything else) — so they cost no
# migration.
VISIT_PASSTHROUGH_COLUMNS = ("flag_reason", "date_created", "review_status")


class CacheStage(Enum):
    """
    Pipeline stages for analysis caching.

    Determines which stage is the "terminal" output for a given analysis:
    - VISIT_LEVEL: VisitAnalysisResult is the final output (one row per visit)
    - AGGREGATED: FLWAnalysisResult is the final output (one row per FLW, GROUP BY username)
    - ENTITY: EntityAnalysisResult is the final output (one row per entity, GROUP BY linking_field)

    ENTITY is for analyses whose unit of interest is a tracked thing — a beneficiary case,
    a child, a household — rather than the worker who served them. The pipeline groups raw
    visits by `AnalysisPipelineConfig.linking_field` (which must be set when terminal_stage
    is ENTITY) and applies the same field/histogram aggregation vocabulary used at FLW stage.
    """

    VISIT_LEVEL = "visit_level"
    AGGREGATED = "aggregated"
    ENTITY = "entity"


# The data source whose rows are the Connect `user_visits` export. The token name
# predates the v2 JSON migration (see DataSourceConfig.type).
USER_VISITS_SOURCE = "connect_csv"

# The raw-cache slot (`RawVisitCache.pipeline_id`) shared by EVERY reader of an
# opportunity's user_visits export (#1921). Pipeline ids are positive record ids, so
# a negative constant cannot collide with one, and it is not None, which stays the
# slot of configless non-visits callers.
USER_VISITS_RAW_SLOT = -1

# The same export kept up to date in place by its change feed (`connect_visits_feed`,
# backends/sql/connect_feed.py): its own slot per opportunity, so the shared slot above
# and every reader of it are untouched. The hashed gdrive / hq_store slots fill
# [-(2**31 - 2), -2], so this is the one id below that range that fits the signed
# 32-bit `RawVisitCache.pipeline_id`.
CONNECT_FEED_SOURCE = "connect_visits_feed"
CONNECT_FEED_RAW_SLOT = -(2**31 - 1)


_FIELD_NAME_RE = re.compile(r"[a-z_][a-z0-9_]*")


def field_name_problem(name) -> str | None:
    """Why a pipeline field name cannot be saved, or None when it can.

    Field names become unquoted SQL column aliases (`... as <name>`), which Postgres
    folds to lower case: a field named `T0` came back keyed `t0`, so reading `T0`
    gave null on every row with no error anywhere. Refused at save instead.
    """
    if not isinstance(name, str) or not name:
        return "every field needs a name"
    if not _FIELD_NAME_RE.fullmatch(name):
        hint = f" (use {name.lower()!r})" if _FIELD_NAME_RE.fullmatch(name.lower()) else ""
        return (
            f"field name {name!r} must be lower-case letters, digits and underscores, starting with a "
            f"letter or underscore{hint}: names are SQL column aliases, and Postgres folds upper case "
            "away, so the field would read back null"
        )
    return None


# The DataSourceConfig fields that decide which rows a Google Drive read produces:
# the target (one file, or a folder plus a name pattern), the cells read as null, and
# the columns lifted into each row's username / visit_date
# (gdrive_fetcher.normalize_row_to_visit_dict). Two gdrive sources that agree on all
# of these store identical raw rows, so they share one raw-cache slot. The
# `authorization` stamp is deliberately NOT part of the key: it says who may read the
# rows, not what they are, and it is re-verified per pipeline on every read.
GDRIVE_RAW_SLOT_FIELDS = ("file_id", "folder_id", "file_pattern", "null_values", "username_column", "date_column")
# `columns` (which cells each row keeps) decides the raw rows too, but it joins the
# key only when it is SET, so every source without it keeps the slot its rows were
# stored under. Order-insensitive: the same set of columns stores the same rows.

# Shared gdrive slots live in [-(2**31 - 2), -2]: negative so they cannot meet a
# pipeline record id, below -1 so they cannot meet USER_VISITS_RAW_SLOT, and inside
# the signed 32-bit range of `RawVisitCache.pipeline_id`.
_GDRIVE_SLOT_SPAN = 2**31 - 3


def gdrive_raw_slot(data_source) -> int:
    """The shared raw-cache slot for a Google Drive source's read target.

    A content hash, not Python's per-process salted ``hash``, so every worker and
    every deploy agrees on it. Rows are also scoped by the cache's own
    ``opportunity_id`` column, so the slot only has to tell apart the Drive targets
    read within ONE opportunity -- or, for a program-scoped source, within one
    program, whose rows live under ``gdrive_fetcher.program_cache_scope``.
    """
    key = {}
    for name in GDRIVE_RAW_SLOT_FIELDS:
        value = getattr(data_source, name, None)
        if name == "null_values":
            # The fetcher reads these as a set: order and repeats change nothing.
            value = sorted({str(v) for v in (value if value is not None else [""])})
        else:
            value = value or ""
        key[name] = value
    columns = gdrive_columns(data_source)
    if columns is not None:
        key["columns"] = sorted(columns)
    digest = hashlib.blake2b(json.dumps(key, sort_keys=True).encode(), digest_size=8).digest()
    return -2 - (int.from_bytes(digest, "big") % _GDRIVE_SLOT_SPAN)


#: What decides which stored rows an ``hq_store`` source reads. Two sources that agree on these read the same rows.
HQ_STORE_RAW_SLOT_FIELDS = ("project_id", "store_kind", "app_id", "xmlns", "case_type")


def hq_store_raw_slot(data_source) -> int:
    """The shared raw-cache slot for a CommCare project source's read target (see ``raw_cache_slot``).

    Rows are scoped by the project's own cache ``opportunity_id`` (``hqdata.scope.hq_scope_id``), so
    the slot only tells apart the read targets within one project.
    """
    key = {name: getattr(data_source, name, None) or "" for name in HQ_STORE_RAW_SLOT_FIELDS}
    digest = hashlib.blake2b(json.dumps(key, sort_keys=True).encode(), digest_size=8).digest()
    return -2 - (int.from_bytes(digest, "big") % _GDRIVE_SLOT_SPAN)


def gdrive_columns(data_source) -> list[str] | None:
    """The columns a Drive source keeps in each row, de-duplicated in the order
    given; None when it keeps every column (``columns`` omitted)."""
    columns = getattr(data_source, "columns", None)
    if columns is None:
        return None
    return list(dict.fromkeys(columns))


_COLUMNS_SHAPE = (
    'data_source.columns must be a non-empty list of column names, e.g. ["session_id", "state"]; '
    "omit it to keep every column"
)
_COLUMNS_NOT_GDRIVE = "data_source.columns is only valid for type='gdrive'"

ROW_PATH_PREFIX = "row."


def _row_column(path) -> str | None:
    """The Drive column a path reads (``row.<col>[.<nested>]`` -> ``<col>``), else None."""
    if isinstance(path, str) and path.startswith(ROW_PATH_PREFIX) and len(path) > len(ROW_PATH_PREFIX):
        return path[len(ROW_PATH_PREFIX) :].split(".", 1)[0]
    return None


def _get(obj, name):
    return obj.get(name) if isinstance(obj, dict) else getattr(obj, name, None)


def _strings(value):
    """Every string in a nested structure of dicts (keys too), lists and dataclasses."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for k, v in value.items():
            yield from _strings(k)
            yield from _strings(v)
    elif isinstance(value, (list, tuple, set)):
        for v in value:
            yield from _strings(v)
    elif hasattr(value, "__dataclass_fields__"):
        yield from _strings({k: getattr(value, k) for k in value.__dataclass_fields__})


def _computation_paths(where: str, item):
    """(where, path) for every path one field or histogram reads -- schema dict or object."""
    for key in ("path", "filter_path", "pre_aggregate_by"):
        yield f"{where}.{key}", _get(item, key)
    for key in ("paths", "filter_paths"):
        for path in _get(item, key) or []:
            yield f"{where}.{key}", path
    for i, entry in enumerate(_get(item, "conditional_paths") or []):
        if isinstance(entry, dict):
            yield f"{where}.conditional_paths[{i}].when_path", entry.get("when_path")
            for path in entry.get("paths") or []:
                yield f"{where}.conditional_paths[{i}].paths", path


def _schema_paths(fields, histograms, linking_field, group_by, groupings, filters, extracted_filters):
    """(where, path) for every path a pipeline reads: its fields and histograms, its
    linking_field, and any path-shaped string in its group_by / groupings / filters."""
    for i, f in enumerate(fields or []):
        yield from _computation_paths(f"fields[{i}]", f)
    for i, h in enumerate(histograms or []):
        yield from _computation_paths(f"histograms[{i}]", h)
    yield "linking_field", linking_field
    for where, value in (
        ("group_by", group_by),
        ("groupings", groupings),
        ("filters", filters),
        ("extracted_filters", extracted_filters),
    ):
        for text in _strings(value):
            yield where, text


def gdrive_column_problems(data_source, paths) -> list[str]:
    """Why a Drive source's ``columns`` cannot serve the schema reading it: every
    ``row.<col>`` path the schema reads, and its username_column / date_column, must
    name a listed column, or that path would read null on every row. [] when
    ``columns`` is omitted (every column is kept)."""
    columns = gdrive_columns(data_source)
    if columns is None:
        return []
    listed = set(columns)
    missing: dict[str, list[str]] = {}
    for where, path in paths:
        column = _row_column(path)
        if column is not None and column not in listed:
            missing.setdefault(column, []).append(f"{where} {path!r}")
    for name in ("username_column", "date_column"):
        column = getattr(data_source, name, "") or ""
        if column and column not in listed:
            missing.setdefault(column, []).append(f"data_source.{name}")
    if not missing:
        return []
    detail = "; ".join(f"{col!r} (read by {', '.join(sorted(set(uses)))})" for col, uses in sorted(missing.items()))
    return [
        f"data_source.columns does not list {len(missing)} column(s) the schema reads: {detail}. "
        "Add them to columns, or omit columns to keep every column -- an unlisted column would "
        "read null on every row"
    ]


def schema_gdrive_column_problems(schema) -> list[str]:
    """``gdrive_column_problems`` for a pipeline schema dict, checked at save time.

    Also reports a malformed ``columns``, or one on a non-gdrive source, so the
    save is refused with it. Any other malformation of the source is left to the
    validators that own it."""
    if not isinstance(schema, dict):
        return []
    source = schema.get("data_source") or {}
    if not isinstance(source, dict) or source.get("columns") is None:
        return []
    if source.get("type") != "gdrive":
        return [_COLUMNS_NOT_GDRIVE]
    columns = source["columns"]
    if not isinstance(columns, list) or not columns or not all(isinstance(c, str) and c for c in columns):
        return [_COLUMNS_SHAPE]
    try:
        data_source = DataSourceConfig(
            **{k: v for k, v in source.items() if k in DataSourceConfig.__dataclass_fields__ and k != "authorization"}
        )
    except (TypeError, ValueError):
        return []  # not a columns problem; refused with its own message elsewhere
    try:
        group_by, groupings = groupings_from_schema(schema)
    except ValueError:
        group_by, groupings = [], []  # reported by schema_grouping_problems
    return gdrive_column_problems(
        data_source,
        _schema_paths(
            schema.get("fields"),
            schema.get("histograms"),
            schema.get("linking_field"),
            group_by,
            groupings,
            schema.get("filters"),
            schema.get("extracted_filters"),
        ),
    )


def raw_cache_slot(pipeline_id: int | None, source_type: str = USER_VISITS_SOURCE, data_source=None) -> int | None:
    """The `RawVisitCache.pipeline_id` a raw read or write for this source lands in.

    A CommCare project's stored rows are the same story again: every pipeline over one project's forms
    (narrowed the same way) reads the same rows, so they share one slot (``hq_store_raw_slot``), kept
    up to date in place (``backends.sql.incremental``) rather than copied once per pipeline.

    The raw cache is keyed by (opportunity, pipeline) because of #116: pipelines on
    DIFFERENT sources (visits, CommCare registrations, Connect work areas) wrote over
    one another. That reason does not reach two pipelines on the SAME source. Every
    visits pipeline walks the identical `/user_visits/` export, so keying those per
    pipeline stored one identical copy per pipeline and made each new pipeline pay a
    full walk into a cold slot -- five ~55k-row copies of opp 2154 inside three hours,
    which pinned a web task and OOM-killed a worker (#1921).

    So the user_visits export has one slot per opportunity, and every other source
    keeps its per-pipeline slot. Reads and writes must both resolve through here, or
    an extraction would scope to a slot nothing writes.

    Google Drive is the same story one level down. Several summary pipelines over
    ONE Drive folder each read and stored the whole folder (workflow 23765: ~115 MB
    of CSVs, 173k rows, once per pipeline). A gdrive source whose `data_source` is
    given gets the slot its read target hashes to (`gdrive_raw_slot`), shared by
    every pipeline on the opportunity with the same target. Sharing the ROWS does
    not share the permission to read them: every read of a gdrive pipeline passes
    `check_gdrive_access` with that pipeline's OWN stamp before it touches any slot
    (`AnalysisPipeline._check_drive_access`). A caller that knows only the source
    type (no `data_source`) gets the per-pipeline slot, as before.
    """
    if source_type == USER_VISITS_SOURCE:
        return USER_VISITS_RAW_SLOT
    if source_type == CONNECT_FEED_SOURCE:
        return CONNECT_FEED_RAW_SLOT
    if source_type == "gdrive" and data_source is not None:
        return gdrive_raw_slot(data_source)
    if source_type == "hq_store" and data_source is not None:
        return hq_store_raw_slot(data_source)
    return pipeline_id


#: Every pipeline data_source.type. "labs_audits" is Labs' own image-audit results.
DATA_SOURCE_TYPES = (
    "connect_csv",
    "cchq_forms",
    "ocs_sessions",
    "connect_export",
    "cchq_cases",
    "gdrive",
    "labs_audits",
    "hq_store",
    "connect_visits_feed",
    "ocs_participants",
)

# DataSourceConfig keys that belong to one particular source type.
_SOURCE_SPECIFIC_KEYS = (
    "form_name",
    "app_id",
    "app_id_source",
    "gs_app_id",
    "experiment_id",
    "ocs_team",
    "session_detail",
    "endpoint",
    "case_type",
    "form_lookback_days",
    "domain",
    "file_id",
    "folder_id",
    "file_pattern",
    "username_column",
    "date_column",
    "columns",
    "authorization",
    "project_id",
    "xmlns",
    "store_kind",
    "incremental",
)


@dataclass
class DataSourceConfig:
    """
    Configuration for where a pipeline fetches its raw data.

    Attributes:
        type: Data source type. "connect_csv" fetches from the Connect production
              paginated JSON export (the literal token name predates the v2 migration
              and is retained for stable identifiers across pipeline templates).
              "cchq_forms" fetches from CommCare HQ Form API.
              "ocs_sessions" fetches from Open Chat Studio sessions API.
              "connect_export" fetches from a Connect production export endpoint
              (e.g. audit_reports, audit_report_entries, assigned_tasks).
              "cchq_cases" fetches from CommCare HQ Case API v2 (e.g. work-area cases).
              "gdrive" reads tabular files (CSV, Google Sheet, JSON array) from Google
              Drive with the server's service account. See backends/sql/gdrive_fetcher.py.
              "labs_audits" reads Labs' own image-audit results (AuditSession
              LabsRecords) for the opportunity: one row per audited visit with its
              human photo-review counts (n_pass, n_fail, n_duplicate_fake,
              n_pending, n_decided) under form_json["audit"]. Takes no other
              data_source keys. See backends/sql/labs_audits_fetcher.py and
              connect_labs/audit/audited_visit_rows.py.
              "hq_store" reads the forms or cases a CommCare PROJECT keeps in labs
              (connect_labs/hqdata): ``project_id`` and ``store_kind`` ("forms" or "cases"),
              narrowed by ``app_id`` / ``xmlns`` (forms) or ``case_type`` (cases). The
              rows are exactly what the ``cchq_forms`` / ``cchq_cases`` sources produce
              (paths start ``form.`` / ``case.``), so one schema works against either.
              Every read, cached or not, is gated on the caller being a verified member
              of the project (``hqdata.access``).
              "ocs_participants" reads one Open Chat Studio chatbot's participant data
              (``experiment_id`` = the bot's public id) with the OCS login of the Dimagi
              staff member who saved the pipeline, named by a server-signed stamp. Program
              pipelines only; read once for the program. Each row has the shape of an OCS
              Participants-export row read from Drive. See backends/sql/ocs_participants.py.
        form_name: (cchq_forms only) Form name for xmlns discovery,
                   e.g., "Register Mother", "Gold Standard Visit Checklist"
        app_id: (cchq_forms only) Explicit CommCare app ID.
        app_id_source: (cchq_forms only) "opportunity" = derive from opportunity metadata.
        gs_app_id: (cchq_forms only) Explicit GS supervisor app ID.
        experiment_id: (ocs_sessions and ocs_participants) OCS experiment (chatbot) UUID.
        api_key: (ocs_sessions only) OCS API key for bulk reads. When set the
            fetcher uses X-API-KEY auth instead of the user's OAuth Bearer token,
            so session data is accessible regardless of which OCS team the viewer
            belongs to. Store only in pipeline schemas that are already
            access-controlled via the LabsRecord permission model.
        ocs_team: (ocs_sessions only) The slug of the OCS team that owns the
            experiment, when it is not the team settings.OCS_API_KEY belongs to.
            The key is looked up in settings.OCS_TEAM_API_KEYS (deploy
            configuration), so a schema names the team and never holds a key.
        session_detail: (ocs_sessions only) Also read each session's detail
            (GET /api/sessions/<id>/), which the list endpoint leaves out, and put
            its participant data at session.participant_data and its message
            count at session.message_count. Needed when a bot keeps its answers
            in participant data (the update-user-data tool) rather than session
            state. One extra request per session.
        endpoint: (connect_export only) The export endpoint path segment,
            e.g. "audit_reports", "audit_report_entries", "assigned_tasks".
        case_type: (cchq_cases only) CommCare HQ case type to fetch via the
            Case API v2, e.g. "work-area". Each case becomes one visit dict
            with the raw case nested under form_json["case"], so field paths
            follow "case.properties.<prop>" / "case.owner_id".
        form_lookback_days: (cchq_forms only) When > 0, only fetch forms whose
            received_on is within the last N days (via the Form API's
            received_on_start filter). 0 (default) fetches all history. Use a
            rolling window to keep the fetch light for reports that only need
            recent forms — the full-history fetch does not scale to multi-opp
            reports.
        domain: (cchq_forms and cchq_cases only) Explicit CommCare HQ domain,
            overriding the domain normally derived from the owning
            opportunity's metadata (cc_domain). For pulling from a CommCare
            domain that isn't (yet) linked to any Connect opportunity — e.g.
            an unreleased app version under test. Requires the user's
            CommCare OAuth session to have access to this domain. For
            cchq_forms, app_id must also be set explicitly when domain is set
            (app_id_source="opportunity" has no opportunity-linked app to
            resolve against a domain the opportunity doesn't own).
        file_id: (gdrive only) One Drive file to read. Give this OR folder_id.
        folder_id: (gdrive only) A Drive folder; every file in it whose name matches
            file_pattern is read and the rows are concatenated.
        file_pattern: (gdrive only) fnmatch pattern over file names in folder_id,
            e.g. "answers_scored_*.csv". Defaults to every readable file.
        username_column: (gdrive only) Column whose value becomes the row's
            username, so grouping_key "username" works. Optional.
        date_column: (gdrive only) Column whose value becomes visit_date. Optional.
        null_values: (gdrive only) Cell values read as null. Defaults to [""].
        columns: (gdrive only) The columns kept in each row's ``form_json.row``;
            every other cell is dropped as the file is read (``file`` metadata
            stays). None (omitted) keeps every column. Every ``row.<col>`` path
            the schema reads, and username_column / date_column, must be listed
            (``gdrive_column_problems``). A listed column a file lacks reads null.
            Not part of the authorization stamp: it only narrows what is kept from
            the stamped target, never what is read.
        authorization: (gdrive and ocs_participants) Stamped by the server when a
            Dimagi staff member saves the source; the fetcher refuses a source without
            a valid one. Never written by hand.
    """

    type: str = "connect_csv"
    form_name: str = ""
    app_id: str = ""
    app_id_source: str = ""
    gs_app_id: str = ""
    experiment_id: str = ""
    api_key: str = ""
    ocs_team: str = ""
    session_detail: bool = False
    endpoint: str = ""
    case_type: str = ""
    form_lookback_days: int = 0
    domain: str = ""
    file_id: str = ""
    folder_id: str = ""
    file_pattern: str = ""
    username_column: str = ""
    date_column: str = ""
    null_values: list = field(default_factory=lambda: [""])
    columns: list | None = None
    authorization: dict = field(default_factory=dict)
    # (hq_store only) The CommCare project (hqdata.HQProject id), whether to read its
    # "forms" or "cases", and the form namespace to narrow forms to (app_id and case_type
    # above narrow by app and by case type).
    project_id: int = 0
    store_kind: str = ""
    xmlns: str = ""
    # (cchq_forms / cchq_cases only) Keep the pipeline's slot up to date with what HQ changed
    # (backends/sql/cchq_feed.py) instead of downloading it whole every hour.
    incremental: bool = False
    # (ocs_sessions only) A specific person's OCS OAuth access token, read as a
    # Bearer instead of a team key: set for an MCP caller (ocs_tokens.current_mcp_caller)
    # so they read only sessions they can see in OCS. Never stored, never hashed.
    bearer_token: str = field(default="", repr=False)

    def __post_init__(self):
        if self.type not in DATA_SOURCE_TYPES:
            raise ValueError(f"Invalid data source type: {self.type}")
        if self.type == "hq_store":
            if not isinstance(self.project_id, int) or self.project_id <= 0:
                raise ValueError("an hq_store data_source needs project_id: the CommCare project to read")
            if self.store_kind not in ("forms", "cases"):
                raise ValueError("an hq_store data_source needs store_kind 'forms' or 'cases'")
            if self.store_kind == "forms" and self.case_type:
                raise ValueError("data_source.case_type narrows cases; an hq_store of forms takes app_id / xmlns")
            if self.store_kind == "cases" and (self.app_id or self.xmlns):
                raise ValueError("data_source.app_id / xmlns narrow forms; an hq_store of cases takes case_type")
            allowed = {"type", "project_id", "store_kind", "app_id", "xmlns", "case_type", "null_values"}
            stray = [
                n
                for n in _SOURCE_SPECIFIC_KEYS
                if n not in allowed and getattr(self, n) not in ("", 0, None, [""], {})
            ]
            if stray:
                raise ValueError(f"an hq_store data_source takes no other keys; remove {', '.join(sorted(stray))}")
        elif self.project_id or self.store_kind or self.xmlns:
            raise ValueError("data_source.project_id / store_kind / xmlns are only valid for type='hq_store'")
        if self.type == "labs_audits":
            # Reads the opportunity's own audit sessions and nothing else: a stray
            # source key (an endpoint, a form name, a domain) would otherwise be
            # ignored silently and suggest a filter that is not applied.
            stray = [name for name in _SOURCE_SPECIFIC_KEYS if getattr(self, name) not in ("", 0, None, [""], {})]
            if stray:
                raise ValueError(f"a labs_audits data_source takes no other keys; remove {', '.join(sorted(stray))}")
        if self.type != "ocs_sessions" and (self.ocs_team or self.session_detail):
            raise ValueError("data_source.ocs_team / session_detail are only valid for type='ocs_sessions'")
        if self.ocs_team and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", self.ocs_team):
            raise ValueError(f"data_source.ocs_team must be an OCS team slug; got {self.ocs_team!r}")
        if not isinstance(self.session_detail, bool):
            raise ValueError("data_source.session_detail must be true or false")
        # One path SEGMENT (audit_reports, assigned_tasks, ...). The fetcher builds
        # f".../export/opportunity/{opp}/{endpoint}/" and httpx collapses "..", so a
        # segment carrying "/" or ".." would read another opportunity's export.
        if self.endpoint and not re.fullmatch(r"[a-z][a-z0-9_]*", self.endpoint):
            raise ValueError(
                f"data_source.endpoint must be a single export name like 'audit_reports'; got {self.endpoint!r}"
            )
        if self.type == "ocs_participants":
            if not re.fullmatch(
                r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}",
                self.experiment_id or "",
            ):
                raise ValueError(
                    "an ocs_participants data_source needs experiment_id: the chatbot's public id (a UUID)"
                )
            if not isinstance(self.authorization, dict):
                raise ValueError("data_source.authorization is stamped by the server; do not set it by hand")
            if self.api_key or self.bearer_token:
                raise ValueError("an ocs_participants data_source reads with a stamped login; it takes no key")
            allowed = {"experiment_id", "authorization", "username_column", "null_values"}
            stray = [
                n
                for n in _SOURCE_SPECIFIC_KEYS
                if n not in allowed and getattr(self, n) not in ("", 0, None, [""], {}, False)
            ]
            if stray:
                raise ValueError(
                    f"an ocs_participants data_source takes experiment_id only; remove {', '.join(sorted(stray))}"
                )
        if self.type == "gdrive":
            if bool(self.file_id) == bool(self.folder_id):
                raise ValueError("a gdrive data_source needs exactly one of file_id or folder_id")
            for name in ("file_id", "folder_id"):
                value = getattr(self, name)
                if value and not re.fullmatch(r"[A-Za-z0-9_-]+", value):
                    raise ValueError(f"data_source.{name} must be a Drive id; got {value!r}")
            if self.file_pattern and not self.folder_id:
                raise ValueError("data_source.file_pattern only applies with folder_id")
            if not isinstance(self.null_values, list) or not all(isinstance(v, str) for v in self.null_values):
                raise ValueError('data_source.null_values must be a list of strings, e.g. ["", "NA"]')
            if not isinstance(self.authorization, dict):
                raise ValueError("data_source.authorization is stamped by the server; do not set it by hand")
            if self.columns is not None and (
                not isinstance(self.columns, list)
                or not self.columns
                or not all(isinstance(c, str) and c for c in self.columns)
            ):
                raise ValueError(_COLUMNS_SHAPE)
        elif self.file_id or self.folder_id:
            raise ValueError("data_source.file_id / folder_id are only valid for type='gdrive'")
        elif self.columns is not None:
            raise ValueError(_COLUMNS_NOT_GDRIVE)
        if not isinstance(self.incremental, bool):
            raise ValueError("data_source.incremental must be true or false")
        if self.incremental and self.type not in ("cchq_forms", "cchq_cases"):
            raise ValueError("data_source.incremental is only valid for type='cchq_forms' or 'cchq_cases'")
        if self.incremental and self.form_lookback_days:
            raise ValueError("data_source.incremental keeps every form; it cannot be combined with form_lookback_days")
        if self.domain and self.type not in ("cchq_forms", "cchq_cases"):
            raise ValueError("data_source.domain is only valid for type='cchq_forms' or 'cchq_cases'")
        if self.domain and self.type == "cchq_forms" and not self.app_id:
            raise ValueError(
                "data_source.domain requires an explicit app_id for cchq_forms -- there is "
                "no opportunity-linked app to resolve against a domain the "
                "opportunity doesn't own."
            )


@dataclass
class FieldComputation:
    """
    Configuration for extracting and aggregating a field from UserVisit data.

    Supports three extraction modes:
    1. Path-based: Extract from form_json using dot notation (e.g., "form.case.update.field")
    2. Multi-path: Try multiple paths in order until a value is found
    3. Custom extractor: A function that receives the full visit dict and returns a value

    Examples:
        # Simple path extraction
        FieldComputation(
            name="buildings_visited",
            path="form.building_count",
            aggregation="sum",
            default=0
        )

        # Multiple fallback paths (for different form structures)
        FieldComputation(
            name="muac_cm",
            path="form.case.update.soliciter_muac_cm",
            paths=[
                "form.case.update.soliciter_muac_cm",   # opp 814
                "form.subcase_0.case.update.soliciter_muac",  # opp 822
            ],
            aggregation="avg"
        )

        # Path with transform
        FieldComputation(
            name="avg_accuracy",
            path="metadata.location",
            aggregation="avg",
            transform=lambda loc: float(loc.split()[3]) if loc and len(loc.split()) > 3 else None
        )

        # Custom extractor (receives full visit dict)
        FieldComputation(
            name="images_with_questions",
            extractor=extract_images_with_question_ids,  # fn(visit_dict) -> Any
            aggregation="first",
        )
    """

    name: str
    path: str = ""
    aggregation: AggregationType = "first"
    default: Any = None
    transform: Callable[[Any], Any] | None = None
    description: str = ""
    paths: list[str] | None = None
    # Paths that apply only on rows where another path has a given value -- for a
    # field whose correct source depends on WHICH FORM the row is. Each entry is
    # `{"when_path": ..., "when_value": <str or list of str>, "paths": [...]}`; on a
    # row where `when_path` matches, that entry's paths are tried first, and if they
    # yield nothing (or no entry matches) the ordinary `paths` apply.
    #
    # A "first present" list cannot do this when every candidate path is present
    # on every form and means different things on each. The KMC baby's case id is
    # that case: `form.case.@case_id` is the baby on one registration design and
    # the mother on the other, and `subcase_0` the reverse -- so a registration
    # and its visits land on different ids under any single ordering.
    conditional_paths: list[dict] | None = None
    extractor: Callable[[dict], Any] | None = None  # Custom extractor receives full visit dict
    filter_path: str = ""  # Optional: path for FILTER (WHERE ...) clause
    # Optional: list of paths to try via COALESCE (mirrors `paths` for the value
    # extraction). Use this when the field already coalesces multiple paths AND
    # the filter must apply to the SAME coalesced value. Mutually exclusive with
    # filter_path. Required for v1 fidelity on MBW's EBF metric, where v1 reads
    # a coalesced bf_status and checks `if "ebf" in bf_status.split()` against
    # that exact value, not against any one path.
    filter_paths: list[str] | None = None
    filter_value: str = ""  # Optional: value to compare against in filter
    # Filter comparison kind. "eq" is exact equality; "contains_word" treats the
    # filter_path's value as a whitespace-separated token list and matches if
    # filter_value is one of the tokens. Used for multi-select form fields like
    # MBW's bf_status, where v1 logic is `if "ebf" in bf_status.split()`.
    filter_op: str = "eq"
    # Two-pass aggregation. When set, the field is computed as a nested
    # aggregation: rows are first grouped by `pre_aggregate_by` (an inner
    # JSON path, typically `mother_case_id` or another secondary key) and
    # collapsed using `pre_aggregation`; the resulting per-pre-group values
    # are then grouped by the pipeline's outer grouping_key and aggregated
    # using `aggregation`.
    #
    # Concrete example — parity concentration per FLW:
    #   pre_aggregate_by = "form.parents.parent.case.@case_id"  # mother
    #   pre_aggregation = "first"                                # per-mother first parity
    #   aggregation     = "mode_share"                           # per-FLW concentration
    # ⇒ SQL groups visits by (FLW, mother), takes one parity per mother,
    # then computes mode_share of the per-mother parities per FLW.
    #
    # Mirrors v1's chained-loop quality computations without needing a full
    # multi-stage pipeline cache refactor. Empty values mean single-pass
    # aggregation as before.
    pre_aggregate_by: str = ""
    pre_aggregation: str = "first"
    # When set to "last_username", the pre_group is attributed to a single
    # outer group (the FLW whose visit was the LAST one for that pre_group key),
    # rather than appearing under every FLW that visited it. Mirrors v1's
    # `mother_to_username[mid] = row.username` last-write-wins assignment in
    # `build_followup_from_pipeline.Step 2`.
    #
    # Concrete: for fraud-detection metrics like phone_dup_share, a mother
    # visited by FLWs A and B is counted only under whichever FLW visited her
    # LAST. Without this, a "shared" mother with a duplicated phone inflates
    # both A and B's dup_share — making the metric noisier as a fraud signal
    # and disagreeing with v1.
    #
    # Empty (default): per-visit attribution (each pre_group counted under
    # every outer group that visited it).
    pre_aggregate_attribute_to: str = ""

    def __post_init__(self):
        """Validate configuration."""
        if not self.name:
            raise ValueError("Field name is required")
        if not self.path and not self.paths and not self.extractor and not self.conditional_paths:
            raise ValueError("Field requires path, paths, conditional_paths, or extractor")
        for i, entry in enumerate(self.conditional_paths or []):
            where = f"FieldComputation {self.name!r}: conditional_paths[{i}]"
            if not isinstance(entry, dict):
                raise ValueError(f"{where} must be a dict")
            if not entry.get("when_path"):
                raise ValueError(f"{where} needs a when_path")
            if entry.get("when_value") in (None, "", []):
                raise ValueError(f"{where} needs a when_value (a string or a list of strings)")
            entry_paths = entry.get("paths")
            if not isinstance(entry_paths, list) or not entry_paths:
                raise ValueError(f"{where} needs a non-empty list of paths")
        if self.aggregation not in VALID_AGGREGATIONS:
            raise ValueError(f"Invalid aggregation type: {self.aggregation}")
        if self.pre_aggregate_by and self.pre_aggregation not in VALID_AGGREGATIONS:
            raise ValueError(f"Invalid pre_aggregation type: {self.pre_aggregation}")
        if self.pre_aggregate_attribute_to and self.pre_aggregate_attribute_to != "last_username":
            raise ValueError(
                f"pre_aggregate_attribute_to: {self.pre_aggregate_attribute_to!r} is not a valid value. "
                "Valid: '' or 'last_username'."
            )
        if self.pre_aggregate_attribute_to and not self.pre_aggregate_by:
            raise ValueError(
                f"FieldComputation {self.name!r}: pre_aggregate_attribute_to requires pre_aggregate_by to be set."
            )
        if self.filter_op not in VALID_FILTER_OPS:
            raise ValueError(f"Invalid filter_op: {self.filter_op}. Valid: {sorted(VALID_FILTER_OPS)}")
        if self.filter_paths and self.filter_path:
            raise ValueError(f"FieldComputation {self.name!r}: filter_paths and filter_path are mutually exclusive")

    def get_paths(self) -> list[str]:
        """Get list of paths to try (paths if set, otherwise [path])."""
        if self.paths:
            return self.paths
        return [self.path] if self.path else []

    def conditional_entries(self) -> list[tuple[str, list[str], list[str]]]:
        """`conditional_paths` normalised to `(when_path, when_values, paths)`."""
        out = []
        for entry in self.conditional_paths or []:
            values = entry["when_value"]
            values = values if isinstance(values, list) else [values]
            out.append((entry["when_path"], [str(v) for v in values], list(entry["paths"])))
        return out

    @property
    def uses_extractor(self) -> bool:
        """Check if this field uses a custom extractor."""
        return self.extractor is not None


@dataclass
class HistogramComputation:
    """
    Configuration for creating a histogram/sparkline from numeric values.

    Bins values from a numeric field and produces:
    - Individual bin counts as separate fields (e.g., muac_9_5_10_5_visits)
    - A sparkline string showing the distribution
    - Summary statistics (mean, std, etc.)

    Supports multiple fallback paths for handling different form structures.

    Example:
        HistogramComputation(
            name="muac_distribution",
            path="form.case.update.soliciter_muac_cm",
            paths=[
                "form.case.update.soliciter_muac_cm",  # opp 814
                "form.subcase_0.case.update.soliciter_muac",  # opp 822
            ],
            lower_bound=9.5,
            upper_bound=21.5,
            num_bins=12,
            bin_name_prefix="muac",
        )

        Produces fields like:
        - muac_9_5_10_5_visits: 5
        - muac_10_5_11_5_visits: 12
        - ... etc for each bin
    """

    name: str
    path: str
    lower_bound: float
    upper_bound: float
    num_bins: int
    bin_name_prefix: str = ""
    transform: Callable[[Any], Any] | None = None
    description: str = ""
    include_out_of_range: bool = True  # Count values outside bounds in first/last bin
    paths: list[str] | None = None  # Optional list of fallback paths to try in order

    def __post_init__(self):
        """Validate configuration."""
        if not self.name:
            raise ValueError("Histogram name is required")
        if not self.path and not self.paths:
            raise ValueError("Field path or paths is required")
        if self.lower_bound >= self.upper_bound:
            raise ValueError("lower_bound must be less than upper_bound")
        if self.num_bins < 1:
            raise ValueError("num_bins must be at least 1")

    def get_paths(self) -> list[str]:
        """Get list of paths to try (paths if set, otherwise [path])."""
        if self.paths:
            return self.paths
        return [self.path] if self.path else []

    @property
    def bin_width(self) -> float:
        """Calculate the width of each bin."""
        return (self.upper_bound - self.lower_bound) / self.num_bins

    def get_bin_edges(self) -> list[float]:
        """Get the edges of all bins."""
        width = self.bin_width
        return [self.lower_bound + i * width for i in range(self.num_bins + 1)]

    def get_bin_names(self) -> list[str]:
        """Generate field names for each bin."""
        edges = self.get_bin_edges()
        prefix = self.bin_name_prefix or self.name
        names = []
        for i in range(self.num_bins):
            low = edges[i]
            high = edges[i + 1]
            # Format as prefix_X_Y_visits (replacing . with _)
            low_str = str(low).replace(".", "_")
            high_str = str(high).replace(".", "_")
            names.append(f"{prefix}_{low_str}_{high_str}_visits")
        return names

    def value_to_bin_index(self, value: float) -> int | None:
        """
        Get the bin index for a value.

        Returns None if value is out of range and include_out_of_range is False.
        """
        if value < self.lower_bound:
            return 0 if self.include_out_of_range else None
        if value >= self.upper_bound:
            return self.num_bins - 1 if self.include_out_of_range else None

        # Calculate bin index
        index = int((value - self.lower_bound) / self.bin_width)
        # Handle edge case where value == upper_bound exactly
        return min(index, self.num_bins - 1)


# Base columns on labs_raw_visit_cache available without extraction. Used for
# WindowFieldComputation reference validation — partition_by/order_by can name
# either a base column (visit_date, visit_id, username, etc.) or an extracted
# field declared in fields[].
#
# Aliased rather than restated: this list drifting from RAW_VISIT_BASE_COLUMNS is
# the defect #1198 is about. `visit_datetime`, which used to be here, is not a
# column on the model — `mbw_auditing_v5` orders by it and resolves through
# `field_names` instead, which is why nothing ever noticed.
_BASE_VISIT_COLUMNS = RAW_VISIT_BASE_COLUMNS


# Window operations supported by WindowFieldComputation.
# - `lag_haversine`: haversine distance in meters between this row's GPS and
#   the previous row's GPS in the same partition. Requires lat_field and
#   lon_field to name extracted/base columns containing the latitude and
#   longitude as floats. Returns NULL on the first row of each partition or
#   when either coordinate is NULL (sparse-GPS-friendly).
WindowOperation = Literal["lag_haversine"]

VALID_WINDOW_OPERATIONS = frozenset(get_args(WindowOperation))


@dataclass
class WindowFieldComputation:
    """Per-row window-function field evaluated AFTER per-row extraction.

    Each WindowFieldComputation produces one extra column per visit row, computed
    via a SQL window function over the extraction subquery. The operation accesses
    other already-extracted fields by name and applies a partition/order spec.

    Use case: GPS distance between consecutive visits to the same mother. The
    visits are in `labs_raw_visit_cache`; the extracted lat/lon columns are
    declared in fields[]; this WindowFieldComputation says "for each visit,
    compute haversine to the prev visit in the same mother_case_id partition,
    ordered by visit_datetime."

    Attributes:
        name: Output column name (e.g., "distance_from_prev_case_visit_m").
        operation: Which window op to apply. Currently only "lag_haversine".
        partition_by: Name of an extracted field or base column to partition over.
            For per-mother revisit distance: "mother_case_id". For per-FLW-day
            travel chain: would need a tuple — not supported in this primitive.
        order_by: Name of an extracted field or base column to order within
            each partition. Typically "visit_datetime".
        lat_field: (lag_haversine only) Name of the latitude field.
        lon_field: (lag_haversine only) Name of the longitude field.
        description: Optional human-readable description for docs/UI.
    """

    name: str
    operation: WindowOperation = "lag_haversine"
    partition_by: str = ""
    order_by: str = ""
    lat_field: str = ""
    lon_field: str = ""
    description: str = ""

    def __post_init__(self):
        if not self.name:
            raise ValueError("WindowFieldComputation name is required")
        if self.operation not in VALID_WINDOW_OPERATIONS:
            raise ValueError(
                f"WindowFieldComputation {self.name!r}: unknown operation {self.operation!r}. "
                f"Valid: {sorted(VALID_WINDOW_OPERATIONS)}"
            )
        if self.operation == "lag_haversine":
            if not self.lat_field or not self.lon_field:
                raise ValueError(
                    f"WindowFieldComputation {self.name!r}: lag_haversine requires lat_field and lon_field"
                )
            if not self.partition_by:
                raise ValueError(f"WindowFieldComputation {self.name!r}: lag_haversine requires partition_by")
            if not self.order_by:
                raise ValueError(f"WindowFieldComputation {self.name!r}: lag_haversine requires order_by")


@dataclass
class JoinConfig:
    """
    Cross-pipeline JOIN spec.

    Pulls fields from another pipeline's already-cached visit-level rows
    (`labs_computed_visit_cache` filtered by that pipeline's `config_hash`)
    into THIS pipeline's row scope. Joined fields become accessible via the
    existing JSONB-path extraction under `joined.<from_alias>.<field>`, so
    aggregations, filters, and pre_aggregate_by all work without any new
    field kind.

    Concrete use case — visits ⋈ registrations:
        JoinConfig(
            from_alias="registrations",
            local_key="form.parents.parent.case.@case_id",
            remote_key_field="mother_case_id",
            fields=[
                {"name": "phone_number", "from": "phone_number"},
                {"name": "age_recorded", "from": "age_recorded"},
                {"name": "eligible_full_intervention_bonus",
                 "from": "eligible_full_intervention_bonus"},
            ],
        )
    Then a visits-pipeline FieldComputation can target
    `joined.registrations.phone_number` and aggregate it normally.

    Attributes:
        from_alias: Logical alias of the joined pipeline. The schema parser
            resolves this to a concrete `config_hash` by looking up the
            sibling pipeline in the same workflow definition.
        local_key: JSONB path on THIS pipeline's `form_json` whose value is
            the join key (e.g., the mother's `@case_id` on a visit form).
        remote_key_field: Field NAME inside the joined pipeline's
            `computed_fields` JSON whose value matches `local_key`.
        fields: List of `{"name": <output>, "from": <remote field name>}`
            dicts. The output name is used both as the alias inside
            `joined.<from_alias>.<name>` and is what aggregations reference.
        resolved_config_hash: Populated by the orchestration layer after
            schema parsing; the SQL builder reads it. Empty until resolved.
    """

    from_alias: str
    local_key: str
    remote_key_field: str
    fields: list[dict] = field(default_factory=list)
    resolved_config_hash: str = ""

    def __post_init__(self):
        if not self.from_alias:
            raise ValueError("JoinConfig.from_alias is required")
        if not self.local_key:
            raise ValueError(f"JoinConfig({self.from_alias!r}): local_key is required")
        if not self.remote_key_field:
            raise ValueError(f"JoinConfig({self.from_alias!r}): remote_key_field is required")
        if not self.fields:
            raise ValueError(f"JoinConfig({self.from_alias!r}): fields[] is required")
        for i, f in enumerate(self.fields):
            if not isinstance(f, dict) or "name" not in f or "from" not in f:
                raise ValueError(
                    f"JoinConfig({self.from_alias!r}).fields[{i}] must be a dict with 'name' and 'from' keys"
                )


# Keys a grouping's (or a pipeline's) entity-stage `filters` may name besides a
# declared field: the base columns `_entity_stage_filters_where` handles.
GROUPING_BASE_FILTER_KEYS = frozenset({"status", "flagged", "date_from", "date_to"})

# Aggregations an entity-stage grouping cannot run: both are correlated subqueries
# scoped to one FLW (`username`), which a grouping's rows are not.
GROUPING_UNSUPPORTED_AGGREGATIONS = frozenset({"mode_share", "dup_share"})

# Output columns every grouped row already carries; a group key of one of these
# names would collide with it.
_GROUPED_ROW_RESERVED_NAMES = frozenset(
    {"grouping", "total_visits", "first_visit_date", "last_visit_date", "date_range_days", "opportunity_id"}
)

# Every grouped row carries this column naming its grouping (named groupings only).
GROUPING_COLUMN = "grouping"


@dataclass
class GroupingSpec:
    """One summary an entity-stage pipeline produces: rows grouped by `group_by`.

    `name` tags each output row (`row.grouping`); it is "" for the single unnamed
    grouping a top-level `group_by` declares, whose rows carry no tag. `filters`
    restricts the rows THIS grouping aggregates (same keys as the pipeline's own
    entity-stage `filters`, applied on top of them). `fields` restricts which of the
    pipeline's fields / histograms it computes; None means all of them.
    """

    name: str
    group_by: list[str]
    filters: dict[str, Any] = field(default_factory=dict)
    fields: list[str] | None = None


def _grouping_spec_from_dict(name: str, raw, where: str) -> GroupingSpec:
    if not isinstance(raw, dict):
        raise ValueError(f"{where} must be an object like {{'group_by': ['field']}}")
    unknown = set(raw) - {"group_by", "filters", "fields"}
    if unknown:
        raise ValueError(f"{where}: unknown keys {sorted(unknown)} (allowed: group_by, filters, fields)")
    group_by = raw.get("group_by")
    if isinstance(group_by, str):
        group_by = [group_by]
    filters = raw.get("filters") or {}
    if not isinstance(filters, dict):
        raise ValueError(f"{where}.filters must be an object of {{field: value | [values]}}")
    fields = raw.get("fields")
    if fields is not None and (not isinstance(fields, list) or not all(isinstance(f, str) for f in fields)):
        raise ValueError(f"{where}.fields must be a list of field names")
    return GroupingSpec(name=name, group_by=list(group_by or []), filters=dict(filters), fields=fields)


def groupings_from_schema(schema: dict) -> tuple[list[str], list[GroupingSpec]]:
    """`(group_by, groupings)` as a pipeline schema declares them; both empty when it
    declares neither. Raises ValueError on a malformed shape -- references to fields
    are checked separately (`grouping_problems`), against the declared fields."""
    group_by = schema.get("group_by")
    raw_groupings = schema.get("groupings")
    if group_by is None and raw_groupings is None:
        return [], []
    if group_by is not None and raw_groupings is not None:
        raise ValueError(
            "declare either group_by (one grouping) or groupings (several named ones), not both; "
            "give each named grouping its own group_by"
        )
    if group_by is not None:
        if isinstance(group_by, str):
            group_by = [group_by]
        if not isinstance(group_by, list) or not group_by or not all(isinstance(k, str) for k in group_by):
            raise ValueError("group_by must be a non-empty list of field names")
        return list(group_by), []
    if not isinstance(raw_groupings, dict) or not raw_groupings:
        raise ValueError("groupings must be a non-empty object of {name: {group_by: [...], filters?, fields?}}")
    specs = [_grouping_spec_from_dict(name, raw, f"groupings.{name}") for name, raw in raw_groupings.items()]
    return [], specs


def grouping_problems(
    group_by: list[str],
    groupings: list[GroupingSpec],
    fields: dict[str, dict],
    histogram_names: set[str] | frozenset = frozenset(),
) -> list[str]:
    """Why these groupings cannot run, or [] when they can.

    `fields` maps each declared field name to ``{"aggregation", "has_paths",
    "pre_aggregate_by"}`` -- built from FieldComputations by the config, and from the
    raw schema dicts by the MCP save-time check, so both refuse the same things.
    """
    specs = list(groupings) or ([GroupingSpec(name="", group_by=list(group_by))] if group_by else [])
    problems: list[str] = []
    seen_names: set[str] = set()
    if groupings and GROUPING_COLUMN in fields:
        problems.append(
            f"a field named {GROUPING_COLUMN!r} collides with the column every named grouping's rows carry; "
            "rename the field"
        )
    for spec in specs:
        where = f"groupings.{spec.name}" if spec.name else "group_by"
        if spec.name:
            problem = field_name_problem(spec.name)
            if problem:
                problems.append(f"{where}: grouping {problem.replace('field name', 'name', 1)}")
            if spec.name in seen_names:
                problems.append(f"{where}: duplicate grouping name")
            seen_names.add(spec.name)
        keys = spec.group_by
        if not keys:
            problems.append(f"{where}: group_by needs at least one field")
        if len(set(keys)) != len(keys):
            problems.append(f"{where}: group_by repeats a field")
        for key in keys:
            if key in RAW_VISIT_BASE_COLUMNS:
                if key in RAW_VISIT_JSONB_BASE_COLUMNS:
                    problems.append(f"{where}: cannot group by the JSON column {key!r}")
                elif key == "entity_id" and (spec.name or len(keys) > 1):
                    problems.append(
                        f"{where}: 'entity_id' is the row key of a grouped row, so it can only be the sole key "
                        "of an unnamed group_by; declare a field reading it (e.g. "
                        "{'name': 'case_id', 'path': 'entity_id'}) and group by that"
                    )
                continue
            info = fields.get(key)
            if info is None:
                problems.append(
                    f"{where}: unknown group_by field {key!r}; declare it in fields or use a base column "
                    f"({sorted(RAW_VISIT_BASE_COLUMNS - RAW_VISIT_JSONB_BASE_COLUMNS)})"
                )
            elif not info.get("has_paths"):
                problems.append(f"{where}: group_by field {key!r} has no path or paths to group by")
            if key in _GROUPED_ROW_RESERVED_NAMES:
                problems.append(f"{where}: {key!r} is a column every grouped row already has; rename the field")
        computed = spec.fields if spec.fields is not None else list(fields) + sorted(histogram_names)
        for name in spec.fields or []:
            if name not in fields and name not in histogram_names:
                problems.append(f"{where}.fields: unknown field {name!r}")
        for name in computed:
            info = fields.get(name)
            if info is None or name in keys:
                continue
            if info.get("aggregation") in GROUPING_UNSUPPORTED_AGGREGATIONS:
                problems.append(
                    f"{where}: field {name!r} uses {info['aggregation']!r}, which only works per FLW; "
                    "leave it out of this grouping's fields"
                )
            if info.get("pre_aggregate_by"):
                problems.append(
                    f"{where}: field {name!r} uses pre_aggregate_by, which is not supported at entity stage; "
                    "leave it out of this grouping's fields"
                )
        for key in spec.filters:
            if key not in GROUPING_BASE_FILTER_KEYS and key not in fields:
                problems.append(
                    f"{where}.filters: unknown key {key!r}; use a declared field or one of "
                    f"{sorted(GROUPING_BASE_FILTER_KEYS)}"
                )
    return problems


def schema_grouping_problems(schema: dict) -> list[str]:
    """`grouping_problems` for a raw pipeline schema dict (the MCP / UI save check)."""
    try:
        group_by, groupings = groupings_from_schema(schema)
    except ValueError as e:
        return [str(e)]
    if not group_by and not groupings:
        return []
    stage = schema.get("terminal_stage")
    if stage not in (None, "entity"):
        return [f"group_by / groupings need terminal_stage 'entity' (got {stage!r})"]
    fields = {}
    for f in schema.get("fields") or []:
        if isinstance(f, dict) and isinstance(f.get("name"), str):
            fields[f["name"]] = {
                "aggregation": f.get("aggregation", "first"),
                "has_paths": bool(f.get("path") or f.get("paths") or f.get("conditional_paths")),
                "pre_aggregate_by": f.get("pre_aggregate_by", ""),
            }
    hist_names = {h.get("name") for h in schema.get("histograms") or [] if isinstance(h, dict)}
    return grouping_problems(group_by, groupings, fields, hist_names)


@dataclass
class AnalysisPipelineConfig:
    """
    Unified configuration for analysis computation and pipeline behavior.

    Combines:
    - What fields to extract and how to aggregate them
    - How to group visits
    - Pipeline metadata for caching (experiment name, terminal stage)

    Attributes:
        grouping_key: Field to group by (e.g., "username", "user_id", "deliver_unit_id")
        fields: List of FieldComputations to apply
        histograms: List of HistogramComputations to apply
        filters: Optional dict of filters to apply to visits
        date_field: Field name for date filtering (default: "visit_date")
        experiment: Name of the experiment/project (e.g., "chc_nutrition", "coverage")
        terminal_stage: Which stage is the final output for LabsRecord caching
        linking_field: Field to use for linking visits to entities (children, beneficiaries).
                      Default "entity_id" uses the base field from Connect.
                      Can be set to a computed field name (e.g., "beneficiary_case_id")
                      for cases where entity_id doesn't correctly identify unique entities.
                      Required when terminal_stage=CacheStage.ENTITY — its path expression
                      becomes the GROUP BY column for entity-stage aggregation.

    Example:
        config = AnalysisPipelineConfig(
            grouping_key="username",
            fields=[
                FieldComputation(
                    name="total_muac_measurements",
                    path="form.case.update.soliciter_muac_cm",
                    aggregation="count"
                ),
            ],
            histograms=[
                HistogramComputation(
                    name="muac_distribution",
                    path="form.case.update.soliciter_muac_cm",
                    lower_bound=9.5,
                    upper_bound=21.5,
                    num_bins=12,
                    bin_name_prefix="muac",
                )
            ],
            filters={"status": ["approved"]},
            experiment="chc_nutrition",
            terminal_stage=CacheStage.AGGREGATED,
        )
    """

    grouping_key: str
    fields: list[FieldComputation] = field(default_factory=list)
    histograms: list[HistogramComputation] = field(default_factory=list)
    filters: dict[str, Any] = field(default_factory=dict)
    date_field: str = "visit_date"

    # Optional half-open visit-date window [date_from, date_to) applied at
    # QUERY time. Like `filters`, this is deliberately EXCLUDED from the config
    # hash (see get_config_hash) so a single cache serves every window — the
    # bound is just a WHERE clause on the cached visits. Empty string = no
    # bound on that side. Used by saved-runs snapshots that must reflect the
    # run's period instead of the all-time aggregate (ace#764). Dates are ISO
    # strings (YYYY-MM-DD or full ISO datetime; only the date part is used).
    date_from: str = ""
    date_to: str = ""

    # Pipeline metadata (optional, backwards compatible with defaults)
    experiment: str = ""
    terminal_stage: CacheStage = CacheStage.AGGREGATED

    # Entity linking configuration
    linking_field: str = "entity_id"

    # Data source configuration
    data_source: DataSourceConfig = field(default_factory=DataSourceConfig)

    # Window-function fields evaluated AFTER per-row extraction. Each
    # WindowFieldComputation references already-extracted fields by name and
    # produces one extra value per visit (e.g., distance from previous visit
    # to the same mother). Backwards-compatible: empty list means no window
    # processing, identical to today's behaviour.
    window_fields: list["WindowFieldComputation"] = field(default_factory=list)

    # Cross-pipeline JOINs. Each JoinConfig pulls fields from another pipeline's
    # already-cached visit-level rows (labs_computed_visit_cache filtered by
    # that pipeline's config_hash) into THIS pipeline's row scope. Joined
    # fields become accessible to aggregations via JSONB paths under
    # `joined.<from_alias>.<field>` — no new field kind, just the existing
    # path-based extraction working over a virtually-extended form_json.
    #
    # Concrete use case: visits ⋈ registrations on mother_case_id ↔ case_id
    # to pull phone, age, eligible_full_intervention_bonus, etc., per visit
    # so aggregations can compute phone_dup_pct, age_concentration, etc.
    # per FLW (with pre_aggregate_by mother_case_id for v1 fidelity).
    joins: list["JoinConfig"] = field(default_factory=list)

    # Post-extraction filters: list of {"field": <name>, "op": "is_not_null"}.
    # Applied AFTER extraction (so they can reference extracted columns) and
    # BEFORE window functions (so the LAG/etc. only sees passing rows).
    # Required for v1 fidelity on metrics like avg_case_distance_km, where v1
    # filters visits to GPS-valid BEFORE pairing consecutive visits — without
    # this filter, v3's LAG would land on non-GPS rows and produce NULL
    # distances where v1 successfully pairs the next-valid visit.
    extracted_filters: list[dict] = field(default_factory=list)

    # Pipeline-id discriminator for the raw-visit cache. Multiple pipelines
    # for the same opportunity (e.g. connect_csv visits + cchq_forms
    # registrations + cchq_forms gs_forms in the MBW V2 workflow) need
    # isolated raw caches — without this, each pipeline's `store_raw_visits`
    # used to wholesale DELETE+INSERT for the opp and clobber the previous
    # pipeline's rows. See incident on opp 765 (issue #116). The SQL backend
    # uses this to scope every raw-cache read and write of a NON-visits
    # source. Pipelines reading the user_visits export share one slot per
    # opportunity instead (#1921) -- see `raw_slot_id`.
    # Optional: legacy callers without a workflow definition id (one-off
    # tests, ad-hoc analyses) can leave it None — the cache then behaves
    # as it did before #116, namely shared across all such callers for
    # the same opp.
    pipeline_id: int | None = None

    # Set by `utils.resolve_join_hashes` on a pipeline another pipeline JOINs.
    # A JOIN reads its target's per-visit rows (labs_computed_visit_cache), so an
    # ENTITY-stage target must still materialise them; every other entity pipeline
    # aggregates straight from the raw slot and skips that copy (see
    # SQLBackend._process_entity_level). Runtime-only: not part of the config hash.
    feeds_joins: bool = False

    # Entity stage only. `group_by` groups by several keys at once (a composite
    # key; `linking_field` is the one-key case and is used when this is empty).
    # `groupings` computes several named groupings from the same rows in one
    # extraction pass, each row tagged with its grouping's name. At most one of the
    # two is set. Both empty (the default) = the linking_field aggregation, unchanged.
    group_by: list[str] = field(default_factory=list)
    groupings: list[GroupingSpec] = field(default_factory=list)

    def __post_init__(self):
        """Validate configuration."""
        if not self.grouping_key:
            raise ValueError("Grouping key is required")
        if self.terminal_stage == CacheStage.ENTITY and not self.linking_field:
            raise ValueError("linking_field is required when terminal_stage is ENTITY")
        if self.group_by or self.groupings:
            if self.terminal_stage != CacheStage.ENTITY:
                raise ValueError("group_by / groupings need terminal_stage 'entity'")
            if self.group_by and self.groupings:
                raise ValueError("declare either group_by or groupings, not both")
            problems = grouping_problems(
                self.group_by,
                self.groupings,
                {
                    f.name: {
                        "aggregation": f.aggregation,
                        "has_paths": bool(f.get_paths() or f.conditional_paths),
                        "pre_aggregate_by": f.pre_aggregate_by,
                    }
                    for f in self.fields
                },
                {h.name for h in self.histograms},
            )
            if problems:
                raise ValueError("; ".join(problems))

        # Warn on FieldComputation names that collide with raw_visit_cache base columns.
        # See RAW_VISIT_BASE_COLUMNS for why this matters — silent shadowing causes
        # downstream type-shape bugs (most notably VisitRow.to_dict crashing on a
        # string `visit_date` because it expects a date with `.isoformat()`). This is
        # a warning rather than a hard error because several existing pipelines
        # (KMC, RUTF, MBW custom-analyses) have pre-existing collisions and would
        # break if we raised. Audit and rename them, then promote to a hard raise.
        collisions = sorted({f.name for f in self.fields} & RAW_VISIT_BASE_COLUMNS)
        if collisions:
            logger.warning(
                "FieldComputation name(s) %s collide with base columns on "
                "labs_raw_visit_cache (experiment=%r). Custom fields silently shadow "
                "the typed base column with their JSONB-extracted (typically string) "
                "value, breaking downstream consumers that assume the base shape "
                "(e.g. VisitRow.to_dict). Rename to namespace the custom field "
                "(e.g. `visit_date` -> `form_visit_date`).",
                collisions,
                self.experiment or "<unnamed>",
            )

        # Note: Empty fields/histograms is valid for basic caching scenarios

        # Validate window fields reference existing extracted fields by name.
        # We do this in __post_init__ rather than at template-load time so the
        # error is raised against the constructed config (close to the failure).
        field_names = {f.name for f in self.fields}
        for wf in self.window_fields:
            for ref_name, ref_value in (
                ("partition_by", wf.partition_by),
                ("order_by", wf.order_by),
                ("lat_field", wf.lat_field),
                ("lon_field", wf.lon_field),
            ):
                if ref_value and ref_value not in field_names and ref_value not in _BASE_VISIT_COLUMNS:
                    raise ValueError(
                        f"WindowFieldComputation {wf.name!r} references "
                        f"{ref_name}={ref_value!r}, but no extracted field or base column has that name."
                    )

        # A Drive source that keeps only some columns must keep every column this
        # pipeline reads: refused here (every read builds a config) rather than
        # serving nulls. Saves check the schema dict the same way first.
        if getattr(self.data_source, "type", None) == "gdrive":
            problems = gdrive_column_problems(
                self.data_source,
                _schema_paths(
                    self.fields,
                    self.histograms,
                    self.linking_field,
                    self.group_by,
                    self.groupings,
                    self.filters,
                    self.extracted_filters,
                ),
            )
            if problems:
                raise ValueError("; ".join(problems))

    @property
    def raw_slot_id(self) -> int | None:
        """The raw-cache slot this pipeline's rows live in. See `raw_cache_slot`.

        Use this -- never `pipeline_id` -- to scope a `labs_raw_visit_cache` read.
        `pipeline_id` still keys the computed caches, which really are per pipeline.
        """
        return raw_cache_slot(self.pipeline_id, self.data_source.type, self.data_source)

    def effective_groupings(self) -> list[GroupingSpec]:
        """The groupings this pipeline's entity stage computes in one pass: its named
        `groupings`, else one unnamed grouping for a composite `group_by`, else []
        (the plain `linking_field` aggregation)."""
        if self.groupings:
            return list(self.groupings)
        if self.group_by:
            return [GroupingSpec(name="", group_by=list(self.group_by))]
        return []

    def add_field(self, field_comp: FieldComputation) -> None:
        """Add a field computation to the config."""
        self.fields.append(field_comp)

    def add_histogram(self, hist_comp: HistogramComputation) -> None:
        """Add a histogram computation to the config."""
        self.histograms.append(hist_comp)

    def get_field(self, name: str) -> FieldComputation | None:
        """Get a field computation by name."""
        for field_comp in self.fields:
            if field_comp.name == name:
                return field_comp
        return None

    def get_histogram(self, name: str) -> HistogramComputation | None:
        """Get a histogram computation by name."""
        for hist_comp in self.histograms:
            if hist_comp.name == name:
                return hist_comp
        return None


# Backwards compatibility alias
AnalysisConfig = AnalysisPipelineConfig
