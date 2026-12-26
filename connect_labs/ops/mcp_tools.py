"""The ``ops_*`` MCP tools: bounded, read-only reads for diagnosing labs (``connect_labs/ops``).

* ``ops_audit_events``  -- the audit trail in a window: events, or counts grouped by
  minute/hour/source/username/path/... ("who caused this request", "load or deploy churn").
* ``ops_db_connections`` -- who holds the shared RDS's connections (``db_connection_holders``).
* ``ops_query_stats``   -- ``pg_stat_statements`` for labs' database, heaviest first.
* ``ops_cache_stats``   -- Redis's counters, the visit-cache tables' sizes, and one
  opportunity's raw visit-cache slots.
* ``ops_db_storage``    -- where the disk went: every database's size on the shared RDS, then
  labs' largest tables (heap/index/toast, live/dead tuples, last vacuum).
* ``ops_store_copies``  -- whether a CommCare project slot's copied contents equal the store's.
* ``ops_user_lookup``   -- a labs username's address (or an address's username), for the
  fix notice to the people an incident hit.
* ``ops_ai_review_tally`` -- the AI-review tally on a labs-only audit-creation job.
* ``ops_warehouse_status`` -- the warehouse's nightly jobs: last reconcile of visits and works,
  last transforms, what is due, whether anything failed or is stale, and any admin-boundary
  layer with a newer release than Labs holds.
* ``ops_explain_data_query`` -- the plan (EXPLAIN, no ANALYZE: nothing executes) of a Data
  query, as ``labs_data_reader`` with ``data_query``'s own grants: why one timed out.

Every tool: Labs Admin tier, read-only at the database, bounded, audited, rate-limited
(``access.py``). None returns an IP address, a user agent, a phone number, or a credential.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from django.conf import settings
from django.db import OperationalError
from django.db.models import Count, Max, Min, Q, Sum
from django.db.models.functions import TruncHour, TruncMinute
from django.utils import timezone
from django.utils.dateparse import parse_datetime

# The plan summary is labsdata's own (``labsdata/explain.py``): data_explain reads the same.
from connect_labs.labsdata.explain import summarise_plan as _summarise_plan
from connect_labs.mcp.tool_registry import MCPToolError, register
from connect_labs.utils.dimagi_user import is_dimagi_email
from connect_labs.utils.request_telemetry import normalize_sql

from .access import read_only, record_ops_read, require_ops, safe_metadata

# ---------------------------------------------------------------------------
# ops_audit_events
# ---------------------------------------------------------------------------

#: Longest window a listing may cover, and a grouped count.
LIST_WINDOW = timedelta(hours=24)
GROUP_WINDOW = timedelta(days=7)
DEFAULT_WINDOW = timedelta(hours=1)
LIST_LIMIT_MAX = 1000
LIST_LIMIT_DEFAULT = 200

#: What a grouped count may be grouped by, and the column each one is.
GROUP_DIMENSIONS = {
    "minute": "minute",
    "hour": "hour",
    "source": "source",
    "username": "username",
    "path": "path",
    "status_code": "status_code",
    "action": "action",
    "resource_type": "resource_type",
    "outcome": "outcome",
    "opportunity_id": "opportunity_id",
}

#: The columns an event carries back. Deliberately NOT here: ``ip_address``, ``user_agent``
#: (personal, and nothing a diagnosis needs) and ``user_email`` (``ops_user_lookup`` resolves
#: a username when a person must be written to).
EVENT_FIELDS = (
    "occurred_at",
    "source",
    "action",
    "outcome",
    "status_code",
    "username",
    "path",
    "query_string",
    "resource_type",
    "resource_id",
    "record_count",
    "opportunity_id",
    "program_id",
    "request_id",
    "labs_only",
    "metadata",
)


def _when(value, name: str) -> datetime | None:
    """An ISO-8601 timestamp as an aware datetime. A naive one is read as UTC (and said so)."""
    if value in (None, ""):
        return None
    parsed = parse_datetime(str(value).strip().replace(" ", "T", 1))
    if parsed is None:
        raise MCPToolError("INVALID_SCHEMA", f"{name} must be an ISO-8601 timestamp, e.g. 2026-11-29T14:05:00Z.")
    if timezone.is_naive(parsed):
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


def _window(start, end, cap: timedelta) -> tuple[datetime, datetime]:
    end_at = _when(end, "end") or timezone.now()
    start_at = _when(start, "start") or (end_at - DEFAULT_WINDOW)
    if start_at >= end_at:
        raise MCPToolError("INVALID_SCHEMA", "start must be before end.")
    if end_at - start_at > cap:
        raise MCPToolError(
            "INVALID_SCHEMA",
            f"That window is {end_at - start_at}; this read covers at most {cap}. Narrow it, or group "
            "by hour (grouped counts may cover 7 days).",
        )
    return start_at, end_at


def _iso(value) -> str | None:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z") if value else None


def _event_row(event: dict) -> dict:
    row = {k: event.get(k) for k in EVENT_FIELDS}
    row["occurred_at"] = _iso(row["occurred_at"])
    row["metadata"] = safe_metadata(row.get("metadata") or {})
    return row


@register(
    name="ops_audit_events",
    description=(
        "Labs Admin (Dimagi staff) only. Read the labs audit trail in a time window: who did what, "
        "from where (source web/mcp/celery/system/script), on which path, with what status and how many "
        "records. Without group_by it lists events oldest first (window <= 24h, limit <= 1000). With "
        "group_by (any of minute, hour, source, username, path, status_code, action, resource_type, "
        "outcome, opportunity_id) it counts events and sums record_count per group (window <= 7 days). "
        "Filters: request_id, username, path_contains, query_string_contains, source, exclude_sources, "
        "action, resource_type, outcome, opportunity_id, status_code_min. Times are ISO-8601; a time "
        "with no zone is UTC. Default window: the hour before end (default now). An MCP tool's events "
        "carry path 'mcp:<tool>'. Never returns IP addresses, user agents, emails or credentials."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "start": {"type": "string", "description": "Window start, ISO-8601 (UTC if no zone)."},
            "end": {"type": "string", "description": "Window end, ISO-8601 (default now)."},
            "request_id": {"type": "string"},
            "username": {"type": "string"},
            "path_contains": {"type": "string"},
            "query_string_contains": {"type": "string"},
            "source": {"type": "string", "enum": ["web", "mcp", "celery", "script", "system"]},
            "exclude_sources": {
                "type": "array",
                "items": {"type": "string", "enum": ["web", "mcp", "celery", "script", "system"]},
            },
            "action": {"type": "string"},
            "resource_type": {"type": "string"},
            "outcome": {"type": "string", "enum": ["success", "failure"]},
            "opportunity_id": {"type": "integer"},
            "status_code_min": {"type": "integer", "minimum": 100, "maximum": 599},
            "group_by": {"type": "array", "items": {"type": "string", "enum": sorted(GROUP_DIMENSIONS)}},
            "limit": {"type": "integer", "minimum": 1, "maximum": LIST_LIMIT_MAX, "default": LIST_LIMIT_DEFAULT},
        },
        "additionalProperties": False,
    },
)
def ops_audit_events(
    user,
    start=None,
    end=None,
    request_id=None,
    username=None,
    path_contains=None,
    query_string_contains=None,
    source=None,
    exclude_sources=None,
    action=None,
    resource_type=None,
    outcome=None,
    opportunity_id=None,
    status_code_min=None,
    group_by=None,
    limit=LIST_LIMIT_DEFAULT,
) -> dict[str, Any]:
    from connect_labs.audit_trail.models import AuditEvent

    require_ops(user)
    group_by = list(dict.fromkeys(group_by or []))
    unknown = [g for g in group_by if g not in GROUP_DIMENSIONS]
    if unknown:
        raise MCPToolError("INVALID_SCHEMA", f"Cannot group by {unknown}; choose from {sorted(GROUP_DIMENSIONS)}.")
    if "minute" in group_by and "hour" in group_by:
        raise MCPToolError("INVALID_SCHEMA", "Group by minute or by hour, not both.")
    start_at, end_at = _window(start, end, GROUP_WINDOW if group_by else LIST_WINDOW)
    limit = max(1, min(int(limit or LIST_LIMIT_DEFAULT), LIST_LIMIT_MAX))

    qs = AuditEvent.objects.filter(occurred_at__gte=start_at, occurred_at__lt=end_at)
    asked: dict[str, Any] = {"start": _iso(start_at), "end": _iso(end_at)}
    exact = {
        "request_id": request_id,
        "username": username,
        "source": source,
        "action": action,
        "resource_type": resource_type,
        "outcome": outcome,
        "opportunity_id": opportunity_id,
    }
    for field, value in exact.items():
        if value not in (None, ""):
            qs = qs.filter(**{field: value})
            asked[field] = value
    if path_contains:
        qs = qs.filter(path__contains=path_contains)
        asked["path_contains"] = path_contains
    if query_string_contains:
        qs = qs.filter(query_string__contains=query_string_contains)
        asked["query_string_contains"] = query_string_contains
    if exclude_sources:
        qs = qs.exclude(source__in=list(exclude_sources))
        asked["exclude_sources"] = list(exclude_sources)
    if status_code_min is not None:
        qs = qs.filter(status_code__gte=int(status_code_min))
        asked["status_code_min"] = int(status_code_min)

    if group_by:
        asked["group_by"] = group_by
        if "minute" in group_by:
            qs = qs.annotate(minute=TruncMinute("occurred_at", tzinfo=UTC))
        if "hour" in group_by:
            qs = qs.annotate(hour=TruncHour("occurred_at", tzinfo=UTC))
        columns = [GROUP_DIMENSIONS[g] for g in group_by]
        time_cols = [c for c in columns if c in ("minute", "hour")]
        grouped = qs.values(*columns).annotate(events=Count("id"), records=Sum("record_count"))
        grouped = grouped.order_by(*time_cols, "-events") if time_cols else grouped.order_by("-events")
        with read_only():
            rows = list(grouped[: limit + 1])
        truncated = len(rows) > limit
        rows = rows[:limit]
        for row in rows:
            for col in time_cols:
                row[col] = _iso(row[col])
        record_ops_read("ops_audit_events", record_count=len(rows), asked=asked)
        return {
            "window": {"start": _iso(start_at), "end": _iso(end_at)},
            "group_by": group_by,
            "groups": rows,
            "truncated": truncated,
        }

    with read_only():
        events = list(qs.order_by("occurred_at").values(*EVENT_FIELDS)[: limit + 1])
    truncated = len(events) > limit
    events = events[:limit]
    record_ops_read("ops_audit_events", record_count=len(events), asked=asked)
    return {
        "window": {"start": _iso(start_at), "end": _iso(end_at)},
        "events": [_event_row(e) for e in events],
        "truncated": truncated,
    }


# ---------------------------------------------------------------------------
# ops_db_connections
# ---------------------------------------------------------------------------


@register(
    name="ops_db_connections",
    description=(
        "Labs Admin (Dimagi staff) only. Who holds the connections on the shared labs Postgres "
        "(connect-labs, canopy-web and ace-web all use it): per database, connections by state, how many "
        "distinct client addresses hold them (counts only, never the addresses), the oldest backend and "
        "longest time in state, and the most common last statement on idle connections with every "
        "literal stripped. Read this FIRST on labs-jj-rds-connections-high: DatabaseConnections counts "
        "every app on the instance."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "top": {"type": "integer", "minimum": 1, "maximum": 20, "default": 5},
        },
        "additionalProperties": False,
    },
)
def ops_db_connections(user, top=5) -> dict[str, Any]:
    from connect_labs.multidb.management.commands.db_connection_holders import read_holders

    require_ops(user)
    top = max(1, min(int(top or 5), 20))
    with read_only():
        holders = read_holders(top=top)
    holders["databases"] = {
        name: {**db, "idle_last_statements": [{"n": n, "shape": shape} for n, shape in db["idle_last_statements"]]}
        for name, db in holders["databases"].items()
    }
    record_ops_read("ops_db_connections", record_count=holders["total"], asked={"top": top})
    return holders


# ---------------------------------------------------------------------------
# ops_query_stats
# ---------------------------------------------------------------------------

#: What ``order_by`` may be, and the column (never caller text) it sorts on.
QUERY_ORDER = {
    "total_exec_time": "total_exec_time",
    "mean_exec_time": "mean_exec_time",
    "max_exec_time": "max_exec_time",
    "calls": "calls",
    "rows": "rows",
    "shared_blks_read": "shared_blks_read",
}
QUERY_TEXT_CHARS = 600

STATEMENTS_SQL = """
    SELECT queryid::text, calls, total_exec_time, mean_exec_time, max_exec_time, rows,
           shared_blks_hit, shared_blks_read, query
    FROM pg_stat_statements
    WHERE dbid = (SELECT oid FROM pg_database WHERE datname = current_database())
      AND calls >= %s
      AND (%s = '' OR query ILIKE '%%' || %s || '%%')
    ORDER BY {order} DESC
    LIMIT %s
"""


@register(
    name="ops_query_stats",
    description=(
        "Labs Admin (Dimagi staff) only. pg_stat_statements for labs' own database: the heaviest "
        "statements since the stats were last reset, ordered by total_exec_time (default), "
        "mean_exec_time, max_exec_time, calls, rows or shared_blks_read. Statement text is "
        "Postgres's normalised form with every remaining literal stripped. CUMULATIVE and evicting "
        "(see info.dealloc): it names suspects, it cannot place one in a time window -- for that, "
        "db_slowest_fp in request telemetry. query_contains filters on the statement text "
        "(e.g. a table name)."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "order_by": {"type": "string", "enum": sorted(QUERY_ORDER), "default": "total_exec_time"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 20},
            "min_calls": {"type": "integer", "minimum": 1, "default": 1},
            "query_contains": {"type": "string", "maxLength": 100},
        },
        "additionalProperties": False,
    },
)
def ops_query_stats(user, order_by="total_exec_time", limit=20, min_calls=1, query_contains=None) -> dict[str, Any]:
    require_ops(user)
    order = QUERY_ORDER.get(order_by or "total_exec_time")
    if order is None:
        raise MCPToolError("INVALID_SCHEMA", f"order_by must be one of {sorted(QUERY_ORDER)}.")
    limit = max(1, min(int(limit or 20), 50))
    min_calls = max(1, int(min_calls or 1))
    needle = (query_contains or "").strip()[:100]
    try:
        with read_only() as cur:
            cur.execute("SELECT 1 FROM pg_extension WHERE extname = 'pg_stat_statements'")
            if cur.fetchone() is None:
                raise MCPToolError("NOT_FOUND", "pg_stat_statements is not installed in this database.")
            cur.execute(STATEMENTS_SQL.format(order=order), [min_calls, needle, needle, limit])
            rows = cur.fetchall()
            info = {}
            cur.execute("SELECT to_regclass('pg_stat_statements_info') IS NOT NULL")
            if cur.fetchone()[0]:
                cur.execute("SELECT dealloc, stats_reset FROM pg_stat_statements_info")
                got = cur.fetchone()
                if got:
                    info = {"dealloc": got[0], "stats_reset": _iso(got[1])}
            cur.execute("SHOW pg_stat_statements.max")
            info["max"] = int(cur.fetchone()[0])
    except OperationalError as e:
        if "shared_preload_libraries" in str(e):
            raise MCPToolError("NOT_FOUND", "pg_stat_statements is installed but not loaded on this server.") from e
        raise
    statements = [
        {
            "queryid": qid,
            "calls": calls,
            "total_exec_ms": round(total or 0, 1),
            "mean_exec_ms": round(mean or 0, 2),
            "max_exec_ms": round(mx or 0, 1),
            "rows": nrows,
            "shared_blks_hit": hit,
            "shared_blks_read": read,
            "query": normalize_sql(query or "")[:QUERY_TEXT_CHARS],
        }
        for qid, calls, total, mean, mx, nrows, hit, read, query in rows
    ]
    record_ops_read(
        "ops_query_stats",
        record_count=len(statements),
        asked={"order_by": order, "limit": limit, "min_calls": min_calls, "query_contains": needle},
    )
    return {"order_by": order, "statements": statements, "info": info}


# ---------------------------------------------------------------------------
# ops_cache_stats
# ---------------------------------------------------------------------------

#: The Redis INFO fields worth reading on an incident. Key NAMES and values are never read.
REDIS_FIELDS = (
    "redis_version",
    "uptime_in_seconds",
    "connected_clients",
    "blocked_clients",
    "used_memory",
    "used_memory_peak",
    "maxmemory",
    "maxmemory_policy",
    "mem_fragmentation_ratio",
    "total_commands_processed",
    "instantaneous_ops_per_sec",
    "keyspace_hits",
    "keyspace_misses",
    "evicted_keys",
    "expired_keys",
    "rejected_connections",
)

#: The visit-cache tables whose size an ops read reports (estimates from pg_class: no scan).
CACHE_TABLES = (
    "labs_raw_visit_cache",
    "labs_computed_visit_cache",
    "labs_computed_entity_cache",
    "labs_computed_flw_cache",
    "labs_raw_slot_state",
    "labs_stage_state",
)


def _redis_stats() -> dict[str, Any]:
    try:
        from django_redis import get_redis_connection

        info = get_redis_connection("default").info()
    except Exception as e:  # noqa: BLE001 -- not Redis (tests), or unreachable: say so, don't fail the read
        return {"available": False, "reason": type(e).__name__}
    out: dict[str, Any] = {"available": True}
    out.update({k: info.get(k) for k in REDIS_FIELDS if k in info})
    hits, misses = info.get("keyspace_hits") or 0, info.get("keyspace_misses") or 0
    out["hit_rate"] = round(hits / (hits + misses), 4) if (hits + misses) else None
    out["keyspace"] = {
        db: {"keys": v.get("keys"), "expires": v.get("expires")}
        for db, v in info.items()
        if str(db).startswith("db") and isinstance(v, dict)
    }
    return out


def _raw_slots(opportunity_id: int) -> list[dict[str, Any]]:
    """What each raw visit-cache slot of one opportunity holds. Counts every cached row it has."""
    from connect_labs.labs.analysis.backends.sql.models import RawVisitCache

    slots = (
        RawVisitCache.objects.filter(opportunity_id=opportunity_id)
        .values("pipeline_id")
        .annotate(
            rows=Count("id"),
            sentinel_rows=Count("id", filter=Q(visit_count__lt=0)),
            min_visit_count=Min("visit_count"),
            max_visit_count=Max("visit_count"),
            first_created=Min("created_at"),
            last_created=Max("created_at"),
            expires_at=Max("expires_at"),
        )
        .order_by("pipeline_id")
    )
    return [{**s, **{k: _iso(s[k]) for k in ("first_created", "last_created", "expires_at")}} for s in slots]


@register(
    name="ops_cache_stats",
    description=(
        "Labs Admin (Dimagi staff) only. Cache health: Redis's counters (memory, clients, hits/misses, "
        "evictions, key counts per db -- never key names or values), the estimated size of each "
        "visit-cache table, and, with opportunity_id, that opportunity's raw visit-cache slots: per "
        "pipeline_id the rows held, min/max visit_count (negative = an unfinished streaming write), "
        "when the slot was written and expires, plus its incremental slot state. N full-size slots for "
        "one opportunity, or sentinel rows that never clear, are the tells. If counting the slots runs out "
        "of time, raw_slots is null and raw_slots_unavailable says so; the rest is still answered."
    ),
    input_schema={
        "type": "object",
        "properties": {"opportunity_id": {"type": "integer"}},
        "additionalProperties": False,
    },
)
def ops_cache_stats(user, opportunity_id=None) -> dict[str, Any]:
    from connect_labs.labs.analysis.backends.sql.models import RawSlotState

    require_ops(user)
    result: dict[str, Any] = {"redis": _redis_stats()}
    with read_only() as cur:
        cur.execute(
            "SELECT c.relname, c.reltuples::bigint, pg_total_relation_size(c.oid) FROM pg_class c "
            "WHERE c.relkind IN ('r', 'p') AND c.relname = ANY(%s) ORDER BY c.relname",
            [list(CACHE_TABLES)],
        )
        result["tables"] = [
            {"table": name, "estimated_rows": max(int(rows), 0), "total_bytes": int(size)}
            for name, rows, size in cur.fetchall()
        ]
        if opportunity_id is not None:
            states = RawSlotState.objects.filter(opportunity_id=int(opportunity_id)).values(
                "slot_id", "generation", "changed_through", "updated_at"
            )
            result["opportunity"] = {
                "opportunity_id": int(opportunity_id),
                "slot_states": [
                    {**s, "changed_through": _iso(s["changed_through"]), "updated_at": _iso(s["updated_at"])}
                    for s in states
                ],
            }
    if opportunity_id is not None:
        # On its own, and last: counting a big opportunity's rows can run out of time, and
        # that must not cost the caller everything already read.
        try:
            with read_only():
                result["opportunity"]["raw_slots"] = _raw_slots(int(opportunity_id))
        except MCPToolError:
            result["opportunity"]["raw_slots"] = None
            result["opportunity"]["raw_slots_unavailable"] = (
                "Counting this opportunity's cached rows took too long and was stopped. "
                "Everything else here is complete; slot_states says what each slot last stored."
            )
    record_ops_read("ops_cache_stats", asked={"opportunity_id": opportunity_id})
    return result


# ---------------------------------------------------------------------------
# ops_warehouse_status
# ---------------------------------------------------------------------------

#: A nightly job older than this is reported stale.
WAREHOUSE_STALE_HOURS = 26
#: Failure and refusal lists are cut to this many entries (the full count is kept).
WAREHOUSE_LIST_MAX = 20


def _trim(value: dict) -> dict:
    out = dict(value or {})
    for key in ("failed", "refused", "no_access"):
        items = list(out.get(key) or [])
        out[f"{key}_count"] = len(items)
        out[key] = items[:WAREHOUSE_LIST_MAX]
    return out


@register(
    name="ops_warehouse_status",
    description=(
        "Labs Admin (Dimagi staff) only. The warehouse's nightly jobs (connect_labs/warehouse): the last "
        "visit reconcile (added/updated/deleted, refused, failed, no_access = opportunities the poller "
        "cannot see), the last works reconcile, each transform's last build (ok, seconds, error), how many "
        "opportunities are due tonight or never reconciled, and `problems`: anything failed, refused or "
        "older than 26 hours. Empty `problems` means the warehouse is healthy."
    ),
    input_schema={"type": "object", "properties": {}, "additionalProperties": False},
)
def ops_warehouse_status(user) -> dict[str, Any]:
    from connect_labs.labs.admin_boundaries import releases
    from connect_labs.pulse import ingest
    from connect_labs.pulse.models import PulseCursor, PulseScalar
    from connect_labs.warehouse import reconcile, transforms

    require_ops(user)
    scalars = {
        row.key: row.value
        for row in PulseScalar.objects.filter(
            key__in=[reconcile.STATUS_KEY, reconcile.WORKS_STATUS_KEY, transforms.STATUS_KEY, releases.STATUS_KEY]
        )
    }
    visits = _trim(scalars.get(reconcile.STATUS_KEY))
    works = _trim(scalars.get(reconcile.WORKS_STATUS_KEY))
    visits.pop("changed_opportunities", None)
    built = scalars.get(transforms.STATUS_KEY) or {}
    now = timezone.now()
    stale_before = now - timedelta(hours=WAREHOUSE_STALE_HOURS)
    problems: list[str] = []

    def _old(stamp) -> bool:
        when = parse_datetime(stamp) if isinstance(stamp, str) else None
        return when is None or when < stale_before

    for label, summary in (("visit reconcile", visits), ("works reconcile", works)):
        if not summary:
            problems.append(f"{label}: never run")
            continue
        if _old(summary.get("at")):
            problems.append(f"{label}: last run {summary.get('at')}")
        if summary.get("failed_count"):
            problems.append(f"{label}: {summary['failed_count']} failed")
        if summary.get("refused_count"):
            problems.append(f"{label}: {summary['refused_count']} refused")
    transforms_out = {}
    for name in sorted(transforms.REGISTRY):
        entry = built.get(name) or {}
        transforms_out[name] = {k: entry.get(k) for k in ("ok", "started_at", "seconds", "error", "result")}
        if not entry:
            problems.append(f"transform {name}: never built")
        elif not entry.get("ok"):
            problems.append(f"transform {name}: {entry.get('error')}")
        elif _old(entry.get("started_at")):
            problems.append(f"transform {name}: last built {entry.get('started_at')}")
    never = {
        endpoint: PulseCursor.objects.filter(endpoint=endpoint, reconciled_at__isnull=True)
        .exclude(opportunity_id__in=reconcile._test_opportunities())
        .count()
        for endpoint in (ingest.VISITS_ENDPOINT, ingest.WORKS_ENDPOINT)
    }
    boundaries = scalars.get(releases.STATUS_KEY) or {}
    newer = [*(boundaries.get("grid3") or []), *(boundaries.get("hdx") or [])]
    for item in newer:
        if item.get("newer"):
            problems.append(
                f"boundaries: {item['dataset']} has a newer release {item['newer']} (loaded {item.get('loaded')})"
            )
    result = {
        "problems": problems,
        "boundary_releases": boundaries,
        "visit_reconcile": visits,
        "works_reconcile": works,
        "transforms": transforms_out,
        "due_tonight": {
            "visits": reconcile.due_cursors(now).count(),
            "works": reconcile.due_works_cursors(now).count(),
        },
        "never_reconciled": {"visits": never[ingest.VISITS_ENDPOINT], "works": never[ingest.WORKS_ENDPOINT]},
    }
    record_ops_read("ops_warehouse_status", asked={})
    return result


# ---------------------------------------------------------------------------
# ops_db_storage
# ---------------------------------------------------------------------------

STORAGE_TOP_MAX = 50

#: Every database on the instance, sized only where this login may connect (an unreadable one
#: is listed with a null size rather than failing the whole read).
DATABASE_SIZES_SQL = """
    SELECT datname,
           CASE WHEN has_database_privilege(datname, 'CONNECT') THEN pg_database_size(datname) END
    FROM pg_database
    WHERE datallowconn AND NOT datistemplate
    ORDER BY 2 DESC NULLS LAST, datname
"""

#: Labs' own largest relations, heap / index / toast split, with the vacuum state that tells
#: bloat (many dead tuples, no recent autovacuum) from growth (live tuples).
TOP_RELATIONS_SQL = """
    SELECT c.relname,
           n.nspname,
           pg_total_relation_size(c.oid),
           pg_relation_size(c.oid),
           pg_indexes_size(c.oid),
           COALESCE(pg_total_relation_size(NULLIF(c.reltoastrelid, 0)), 0),
           GREATEST(c.reltuples, 0)::bigint,
           s.n_live_tup,
           s.n_dead_tup,
           s.last_autovacuum,
           s.last_vacuum
    FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
    LEFT JOIN pg_stat_user_tables s ON s.relid = c.oid
    WHERE c.relkind IN ('r', 'p', 'm')
      AND n.nspname NOT IN ('pg_catalog', 'information_schema')
      AND n.nspname NOT LIKE 'pg_toast%%'
    ORDER BY pg_total_relation_size(c.oid) DESC
    LIMIT %s
"""


@register(
    name="ops_db_storage",
    description=(
        "Labs Admin (Dimagi staff) only. Where the disk went on the shared labs Postgres "
        "(connect-labs, canopy-web and ace-web all use it): every database's size, then labs' own "
        "largest tables with heap / index / toast bytes, live and dead tuples and the last vacuum. "
        "Sizes and names only, never row content. Read this FIRST on labs-jj-rds-free-storage-low: "
        "FreeStorageSpace is instance-wide and cannot say which app or table grew. Dead tuples far "
        "above live ones with no recent autovacuum is bloat; live tuples is growth."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "top": {"type": "integer", "minimum": 1, "maximum": STORAGE_TOP_MAX, "default": 15},
        },
        "additionalProperties": False,
    },
)
def ops_db_storage(user, top=15) -> dict[str, Any]:
    require_ops(user)
    top = max(1, min(int(top or 15), STORAGE_TOP_MAX))
    with read_only() as cur:
        cur.execute("SELECT current_database()")
        current = cur.fetchone()[0]
        cur.execute(DATABASE_SIZES_SQL)
        databases = [
            {"database": name, "total_bytes": int(size) if size is not None else None, "current": name == current}
            for name, size in cur.fetchall()
        ]
        cur.execute(TOP_RELATIONS_SQL, [top])
        tables = [
            {
                "table": relname,
                "schema": schema,
                "total_bytes": int(total),
                "heap_bytes": int(heap),
                "index_bytes": int(index),
                "toast_bytes": int(toast),
                "estimated_rows": int(est),
                "live_tuples": live,
                "dead_tuples": dead,
                "last_autovacuum": _iso(last_auto),
                "last_vacuum": _iso(last_manual),
            }
            for relname, schema, total, heap, index, toast, est, live, dead, last_auto, last_manual in cur.fetchall()
        ]
    sized = [d["total_bytes"] for d in databases if d["total_bytes"] is not None]
    result = {
        "database": current,
        "databases": databases,
        "instance_bytes_readable": sum(sized),
        "unreadable_databases": [d["database"] for d in databases if d["total_bytes"] is None],
        "tables": tables,
    }
    record_ops_read("ops_db_storage", record_count=len(tables), asked={"top": top})
    return result


# ---------------------------------------------------------------------------
# ops_store_copies
# ---------------------------------------------------------------------------

COPIES_LIMIT_MAX = 50_000


@register(
    name="ops_store_copies",
    description=(
        "Labs Admin (Dimagi staff) only. Whether the form or case contents copied into one CommCare project's "
        "visit-cache slot equal the project's stored rows, a batch at a time. Counts only, never content: equal, "
        "differ, awaiting_catch_up (the store changed since the slot last caught up), without_copy (the slot holds "
        "no contents) and not_in_store. Pipelines read contents from the store, so a copy is dead weight once "
        "differ is 0. opportunity_id is the project's negative scope id and slot_id its slot, both listed by "
        "ops_cache_stats. Pass next_after back as after to carry on. Only projects kept in labs' own database."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "opportunity_id": {"type": "integer", "maximum": -1_000_000_000},
            "slot_id": {"type": "integer"},
            "after": {"type": "string", "maxLength": 255, "default": ""},
            "limit": {"type": "integer", "minimum": 1, "maximum": COPIES_LIMIT_MAX, "default": 20_000},
        },
        "required": ["opportunity_id", "slot_id"],
        "additionalProperties": False,
    },
)
def ops_store_copies(user, opportunity_id, slot_id, after="", limit=20_000) -> dict[str, Any]:
    from connect_labs.hqdata.pipeline_feed import compare_copies

    require_ops(user)
    with read_only() as cur:
        result = compare_copies(
            cur, int(opportunity_id), int(slot_id), after=after, limit=min(int(limit), COPIES_LIMIT_MAX)
        )
    record_ops_read(
        "ops_store_copies",
        record_count=result["rows"],
        asked={"opportunity_id": opportunity_id, "slot_id": slot_id, "limit": limit},
    )
    return result


# ---------------------------------------------------------------------------
# ops_user_lookup
# ---------------------------------------------------------------------------

LOOKUP_MAX = 50


@register(
    name="ops_user_lookup",
    description=(
        "Labs Admin (Dimagi staff) only. Resolve labs accounts by username and/or email (up to 50 in "
        "all): username, email, name, whether active, when they joined and last signed in, and whether "
        "the address is Dimagi's or a labs agent account. For writing to the people an incident hit: "
        "resolve the usernames in the evidence (audit rows, job records) here; never guess an address "
        "from a username. Nothing else about the account (no phone number, no tokens)."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "usernames": {"type": "array", "items": {"type": "string"}, "maxItems": LOOKUP_MAX},
            "emails": {"type": "array", "items": {"type": "string"}, "maxItems": LOOKUP_MAX},
        },
        "additionalProperties": False,
    },
)
def ops_user_lookup(user, usernames=None, emails=None) -> dict[str, Any]:
    from connect_labs.users.models import User

    require_ops(user)
    names = [str(u).strip() for u in (usernames or []) if str(u).strip()]
    addresses = [str(e).strip().lower() for e in (emails or []) if str(e).strip()]
    if not names and not addresses:
        raise MCPToolError("INVALID_SCHEMA", "Give usernames, emails, or both.")
    if len(names) + len(addresses) > LOOKUP_MAX:
        raise MCPToolError("INVALID_SCHEMA", f"Look up at most {LOOKUP_MAX} accounts at a time.")
    agent_emails = {e.lower() for e in getattr(settings, "LABS_AGENT_ACCOUNT_EMAILS", [])}
    match = Q(username__in=names)
    for address in addresses:
        match |= Q(email__iexact=address)
    with read_only():
        found = list(
            User.objects.filter(match)
            .order_by("username")
            .values("username", "email", "name", "is_active", "date_joined", "last_login")[: LOOKUP_MAX * 2]
        )
    for row in found:
        email = (row.get("email") or "").lower()
        row["date_joined"] = _iso(row["date_joined"])
        row["last_login"] = _iso(row["last_login"])
        row["is_dimagi"] = is_dimagi_email(email)
        row["is_agent_account"] = email in agent_emails
    found_names = {r["username"] for r in found}
    found_emails = {(r.get("email") or "").lower() for r in found}
    record_ops_read(
        "ops_user_lookup",
        record_count=len(found),
        resource_id=",".join(names + addresses)[:100],
        asked={"usernames": names, "emails": addresses},
    )
    return {
        "users": found,
        "not_found": {
            "usernames": [n for n in names if n not in found_names],
            "emails": [e for e in addresses if e not in found_emails],
        },
    }


# ---------------------------------------------------------------------------
# ops_ai_review_tally
# ---------------------------------------------------------------------------

#: The AI-review summary's keys (``audit.tasks._run_ai_review_on_sessions``): ids and counts.
AI_REVIEW_FIELDS = (
    "agent_id",
    "agent_name",
    "sessions_processed",
    "total_reviewed",
    "total_passed",
    "total_failed",
    "total_errors",
    "total_skipped",
    "cancelled",
    "error_kinds",
    "skip_reasons",
    "elapsed_seconds",
)


@register(
    name="ops_ai_review_tally",
    description=(
        "Labs Admin (Dimagi staff) only. The AI-review tally an audit-creation job wrote on its own record "
        "(result.ai_review: agent_id, totals reviewed/passed/failed/errors/skipped, error_kinds, "
        "skip_reasons, elapsed_seconds) -- the skip breakdown labs-jj-ai-review-empty-audit points at, "
        "without the logs. For jobs on labs-only (synthetic) opportunities, whose records labs keeps "
        "locally; find the job id with ops_audit_events (resource_type 'AuditCreationJob', action "
        "'create'). A real opportunity's job lives on Connect: open it on the audit page."
    ),
    input_schema={
        "type": "object",
        "properties": {"job_id": {"type": "integer"}},
        "required": ["job_id"],
        "additionalProperties": False,
    },
)
def ops_ai_review_tally(user, job_id) -> dict[str, Any]:
    from connect_labs.labs.synthetic.models import LabsLocalRecord

    require_ops(user)
    with read_only():
        job = (
            LabsLocalRecord.objects.filter(id=int(job_id), type="AuditCreationJob")
            .values("id", "opportunity_id", "username", "created_at", "updated_at", "data")
            .first()
        )
    if job is None:
        raise MCPToolError(
            "NOT_FOUND",
            f"No labs-only audit-creation job {job_id}. A real opportunity's job is on Connect: open it on "
            "the audit page.",
        )
    data = job.get("data") or {}
    result = data.get("result") or {}
    review = result.get("ai_review")
    tally = None
    if isinstance(review, dict):
        tally = {k: review.get(k) for k in AI_REVIEW_FIELDS if k in review}
        if "error" in review:
            tally["error"] = safe_metadata(str(review["error"]))
    record_ops_read("ops_ai_review_tally", resource_id=job["id"], asked={"job_id": int(job_id)})
    return {
        "job_id": job["id"],
        "opportunity_id": job["opportunity_id"],
        "username": job["username"],
        "status": data.get("status"),
        "created_at": _iso(job["created_at"]),
        "updated_at": _iso(job["updated_at"]),
        "ai_review": tally,
    }


# ---------------------------------------------------------------------------
# ops_explain_data_query
# ---------------------------------------------------------------------------

#: How many opportunities one explain may name (a workflow over a program is ~12).
EXPLAIN_MAX_OPPS = 50
#: How long the SQL may be.
EXPLAIN_SQL_CHARS = 20_000
#: The table every Data query reads, and whose reads the summary lists.
CACHE_TABLE = "labs_raw_visit_cache"


def _cache_statistics(opportunity_ids: list[int]) -> dict[str, Any]:
    """The planner's statistics for the visit cache: how stale, and whether it has heard
    of these opportunities (one missing from the statistics is estimated at ~1 row)."""
    out: dict[str, Any] = {}
    with read_only() as cur:
        cur.execute(
            "SELECT c.reltuples::bigint, s.n_live_tup, s.n_mod_since_analyze, s.last_analyze, "
            "s.last_autoanalyze FROM pg_class c LEFT JOIN pg_stat_user_tables s ON s.relid = c.oid "
            "WHERE c.oid = to_regclass(%s)",
            [f"public.{CACHE_TABLE}"],
        )
        row = cur.fetchone()
        if row:
            out.update(
                reltuples=row[0],
                n_live_tup=row[1],
                n_mod_since_analyze=row[2],
                last_analyze=_iso(row[3]),
                last_autoanalyze=_iso(row[4]),
            )
        cur.execute(
            "SELECT n_distinct, most_common_vals::text FROM pg_stats "
            "WHERE schemaname = 'public' AND tablename = %s AND attname = 'opportunity_id'",
            [CACHE_TABLE],
        )
        row = cur.fetchone()
    # None for every opportunity: the column has no statistics at all (never analysed).
    common = None
    if row:
        common = {int(v) for v in (row[1] or "{}").strip("{}").split(",") if v.strip().lstrip("-").isdigit()}
    out["opportunity_id_n_distinct"] = row[0] if row else None
    out["among_most_common_opportunities"] = {
        str(o): (None if common is None else o in common) for o in opportunity_ids
    }
    return out


@register(
    name="ops_explain_data_query",
    description=(
        "Labs Admin (Dimagi staff) only. The query plan (EXPLAIN, FORMAT JSON, no ANALYZE) of a Data query "
        "(data_query) over the given opportunities: the exact statement data_query would run -- labs' "
        "`visits` relation, the same validator, run as labs_data_reader with the same row-level grants and "
        "timeout. Without ANALYZE the statement is planned and never executed: no row is read or returned, "
        "only the plan with the planner's estimates. Returns the plan, a summary (total cost, estimated "
        "rows, every read of labs_raw_visit_cache, any sequential scan of it, any read of it on the inner "
        "side of a nested loop) and the cache's planner statistics. For a data_query that timed out: a bad "
        "plan shows here; a good plan means the time goes in reading rows (e.g. form_json detoast), which "
        "no plan shows. The opportunities need not be ones you hold. The audit row keeps the SQL's sha256 "
        "(as data_query's does), never the SQL."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "opportunity_ids": {
                "type": "array",
                "items": {"type": "integer"},
                "minItems": 1,
                "maxItems": EXPLAIN_MAX_OPPS,
            },
            "sql": {"type": "string", "minLength": 1, "maxLength": EXPLAIN_SQL_CHARS},
            "max_rows": {"type": "integer", "minimum": 1},
            "include_plan": {"type": "boolean", "default": True},
        },
        "required": ["opportunity_ids", "sql"],
        "additionalProperties": False,
    },
)
def ops_explain_data_query(user, opportunity_ids, sql, max_rows=None, include_plan=True) -> dict[str, Any]:
    import hashlib

    from connect_labs.labsdata import engine
    from connect_labs.labsdata.scope import Opportunity

    require_ops(user)
    try:
        ids = sorted({int(o) for o in opportunity_ids or []})
    except (TypeError, ValueError) as e:
        raise MCPToolError("INVALID_SCHEMA", "opportunity_ids must be integers.") from e
    if not ids or len(ids) > EXPLAIN_MAX_OPPS:
        raise MCPToolError("INVALID_SCHEMA", f"Give 1 to {EXPLAIN_MAX_OPPS} opportunity_ids.")
    text = (sql or "").strip()
    if not text or len(text) > EXPLAIN_SQL_CHARS:
        raise MCPToolError("INVALID_SCHEMA", f"sql must be 1 to {EXPLAIN_SQL_CHARS} characters.")
    # Names and LLOs only label rows; they do not change the plan, and nothing is read here.
    opps = [Opportunity(id=i, name="", llo="") for i in ids]
    try:
        plan = engine.explain_query(opps, text, max_rows=max_rows)
    except engine.QueryError as e:
        raise MCPToolError("INVALID_SCHEMA", e.message, e.as_dict()) from e
    try:
        statistics = _cache_statistics(ids)
    except (OperationalError, MCPToolError):
        statistics = {"error": "the cache's statistics could not be read"}
    record_ops_read(
        "ops_explain_data_query",
        asked={
            "opportunity_ids": ids,
            # Of the SQL as given, exactly as data_query hashes it, so the two audit rows match.
            "sql_sha256": hashlib.sha256((sql or "").encode("utf-8")).hexdigest(),
            "sql_length": len(sql or ""),
        },
    )
    out: dict[str, Any] = {
        "opportunity_ids": ids,
        "summary": _summarise_plan(plan),
        "cache_statistics": statistics,
        "analyze": False,
    }
    if include_plan:
        out["plan"] = plan
    return out


# ---------------------------------------------------------------------------
# ops_area_usage
# ---------------------------------------------------------------------------


@register(
    name="ops_area_usage",
    description=(
        "Labs Admin (Dimagi staff) only. One week's usage of labs per product area "
        "(.canopy/product-areas.yaml): requests, actions, distinct people, errors with their "
        "exception/class names or status codes, p95 milliseconds, and Umami page views when "
        "labs can read Umami. `by_actor` splits the first four into people using labs themselves "
        "and agents or other software; `definitions` says what each number counts; `complete` is "
        "false when part of the week was not recorded. "
        "Counts only: no user, organisation, opportunity, query string or "
        "free text. `week` is the Monday the week starts on (UTC), default the last complete "
        "week. `unmapped` shows the path prefixes and tools no area claims. The same document "
        "as GET /api/analytics/area-usage?week=YYYY-MM-DD."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "week": {
                "type": "string",
                "description": "The Monday the week starts on, YYYY-MM-DD (UTC). Default: the last complete week.",
            }
        },
        "additionalProperties": False,
    },
)
def ops_area_usage(user, week: str | None = None) -> dict[str, Any]:
    from . import area_usage

    require_ops(user)
    try:
        monday = area_usage.parse_week(week)
    except ValueError as e:
        raise MCPToolError("INVALID_ARGUMENT", str(e)) from e
    result = area_usage.weekly_usage(monday)
    record_ops_read("ops_area_usage", asked={"week": monday.isoformat()})
    return result
