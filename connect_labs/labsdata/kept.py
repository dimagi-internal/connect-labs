"""Saved dataspace tables: a query's result stored in a data space, that later queries read as a relation.

The design: docs/superpowers/specs/2026-12-10-kept-tables-and-held-pipelines.md. In short:

* **Saving** (``request_save``) checks the name (``t_<name>``), the SQL (validated over the
  space as it would run, refusing a table that would read itself through others) and the
  per-space count cap, records the definition through ``spaces`` and queues a build. A person
  saves (the page's Save dialog); an agent proposes, never saves.
* **Building** (``run_build``, on the worker) opens the space again AS THE PERSON who asked --
  their own Connect token, both of ``spaces.open``'s rules checked now -- and runs the SQL
  through the ordinary engine path (reader login, row-level security, the space's timeout),
  then writes the rows on the app's connection. The rows a table had stay readable until a
  build replaces them; a failed build says why and keeps them, marked so.
* **Reading** (``relations``) is the engine's ``KeptRelation``: only a saved space's own
  tables, only in a query over that space, and the database shows a table's rows only to a
  statement granted every opportunity it was built from (migration labsdata 0012).
* **Expiry** (``source_expiry`` / ``purge_expired`` / ``rebuild_expired``): a table's rows never
  outlive the source data they were built from. A build stamps ``expires_at`` with the earliest
  expiry of the visit cache, the ``p_*`` rows and the tables it read; past it the rows are not
  readable, the next purge deletes them (the definition stays), and the next time someone opens
  the space they are rebuilt as that person. Labs keeps no rows longer than the caches it copied
  them from; permanent storage is a later, deliberate decision.
* **Freshness** (``snapshot`` / ``stale_reasons``): what a table was built from is stamped on
  it -- each opportunity's visit generation, each pipeline relation's configuration and
  generation, each saved dataspace table's ``built_at`` -- and a query over a table whose sources have
  moved on says so in its notes. Never a silent stale answer.

Nothing here logs SQL text or values: the audit trail gets ids, counts and a hash.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import re
import time

from django.db import connection, transaction
from django.db.models import Max, Min, Q
from django.utils import timezone

from connect_labs.audit_trail.models import Action, Outcome
from connect_labs.audit_trail.service import record
from connect_labs.labs.access import scopes
from connect_labs.labs.access.scopes import Caller

from . import engine, limits, scope, spaces
from .models import KeptTable

logger = logging.getLogger(__name__)

RESOURCE_TYPE = "labsdata_kept_table"
#: A saved dataspace table's name: ``t_`` and at most 40 lower-case letters, digits and _. Never ``visits``
#: or ``p_*`` (the space's other relations), and needs no quoting.
NAME = re.compile(r"t_[a-z0-9_]{1,40}")
#: A build still marked building after this died with its worker; asking again restarts it.
BUILD_STUCK = dt.timedelta(minutes=30)
#: Rows written per INSERT.
WRITE_BATCH = 1000
#: A table rebuilt this recently is not rebuilt again automatically when it is already expired
#: (its sources were themselves at their end when it ran): no rebuild loop on every open.
AUTO_REBUILD_GAP = dt.timedelta(minutes=10)


class KeptError(Exception):
    """A table that cannot be saved or built as asked, said in labs' own words."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message

    def as_dict(self) -> dict:
        return {"error": self.code, "message": self.message}


def name_problem(name) -> str | None:
    if not isinstance(name, str) or not NAME.fullmatch(name):
        return (
            "A saved dataspace table's name is t_ followed by lower-case letters, digits and _ "
            "(at most 40), for example t_kmc_gps."
        )
    return None


def named_relations(sql: str) -> set[str]:
    """The relation names ``sql`` reads (its own CTEs excluded). Empty when it cannot parse:
    the validator then refuses it anyway."""
    import sqlglot
    from sqlglot import exp

    try:
        tree = sqlglot.parse_one(sql or "", read="postgres")
    except Exception:  # noqa: BLE001 -- the validator says what is wrong with it
        return set()
    ctes = {c.alias_or_name.lower() for c in tree.find_all(exp.CTE)}
    return {t.name.lower() for t in tree.find_all(exp.Table) if t.name and t.name.lower() not in ctes}


# --- reading -------------------------------------------------------------------------------


def _outside(opened: spaces.OpenSpace, item: KeptTable) -> list[int]:
    """The opportunities ``item`` was built over that its space no longer reads."""
    return sorted({int(o) for o in item.opportunity_ids} - {int(o) for o in opened.space.opportunity_ids})


def readable(opened: spaces.OpenSpace, item: KeptTable) -> bool:
    """Rows a query over the space may read now. The database hides a table built over an
    opportunity the space gave up, which would read as an empty table, not a refused one."""
    return item.has_rows and not _outside(opened, item)


def relations(opened: spaces.OpenSpace, *, exclude: str | None = None) -> list[engine.KeptRelation]:
    """The space's saved dataspace tables that can be read, as relations its queries may name."""
    return [
        engine.KeptRelation(
            name=t.name,
            table_id=t.pk,
            columns=tuple((c[0], c[1]) for c in t.columns),
            opportunity_ids=tuple(int(o) for o in t.opportunity_ids),
        )
        for t in spaces.kept_tables(opened)
        if readable(opened, t) and t.name != exclude
    ]


# --- freshness -----------------------------------------------------------------------------


def _visit_generations(opp_ids) -> dict[str, dict]:
    """What ``visits`` serves per opportunity now: its generation (``visit_count``) and when it
    was loaded (``cached_at``). Bookkeeping only, read as labs (as ``fields.cache_status``)."""
    from connect_labs.labs.analysis.backends.sql.models import RawVisitCache
    from connect_labs.labs.analysis.config import USER_VISITS_RAW_SLOT

    ids = sorted({int(o) for o in opp_ids})
    gens = dict(
        RawVisitCache.objects.filter(opportunity_id__in=ids, pipeline_id=USER_VISITS_RAW_SLOT, visit_count__gt=0)
        .values_list("opportunity_id")
        .annotate(v=Max("visit_count"))
    )
    out = {}
    for oid, gen in gens.items():
        at = (
            RawVisitCache.objects.filter(opportunity_id=oid, pipeline_id=USER_VISITS_RAW_SLOT, visit_count=gen)
            .aggregate(at=Max("created_at"))
            .get("at")
        )
        out[str(oid)] = {"visit_count": gen, "cached_at": at.isoformat() if at else None}
    return out


def _pipeline_generations(rel, opp_ids) -> dict[str, int]:
    """The generation a pipeline relation serves per opportunity now (its current rows)."""
    from .pipelines import _cache_model

    rows = (
        _cache_model(rel.stage)
        .objects.filter(
            pipeline_id=rel.pipeline_id,
            config_hash=rel.config_hash,
            opportunity_id__in=list(opp_ids),
            expires_at__gt=timezone.now(),
        )
        .values_list("opportunity_id")
        .annotate(v=Max("visit_count"))
    )
    return {str(oid): v for oid, v in rows}


def snapshot(opened: spaces.OpenSpace, sql: str, upstream: list[KeptTable]) -> dict:
    """What a build over ``opened`` reads, stamped: taken BEFORE it runs, so a source that moves
    during the build is seen as moved afterwards (a rebuild too many, never a stale table called
    fresh)."""
    selection = opened.selection
    names = named_relations(sql)
    ids = selection.ids
    return {
        "visits": _visit_generations(ids),
        "pipelines": {
            rel.name: {
                "pipeline_id": rel.pipeline_id,
                "config_hash": rel.config_hash,
                "generations": _pipeline_generations(rel, ids),
            }
            for rel in selection.relations
            if rel.name in names
        },
        "tables": {t.name: t.built_at.isoformat() if t.built_at else None for t in upstream},
        "sql_sha256": _sha256(sql),
    }


def _sha256(sql: str) -> str:
    return hashlib.sha256(sql.encode("utf-8")).hexdigest()


def source_expiry(opened: spaces.OpenSpace, sql: str, upstream: list[KeptTable]) -> dt.datetime:
    """The earliest expiry of the source data a build over ``opened`` reads: each opportunity's
    served visit cache, each ``p_*`` relation ``sql`` names (its current rows) and each saved dataspace table
    it reads. The table's rows expire then too. With no source found, the visit cache's own
    lifetime from now."""
    from connect_labs.labs.analysis.backends.sql.cache import DEFAULT_TTL_HOURS
    from connect_labs.labs.analysis.backends.sql.models import RawVisitCache
    from connect_labs.labs.analysis.config import USER_VISITS_RAW_SLOT

    from .pipelines import _cache_model

    now = timezone.now()
    ids = sorted({int(o) for o in opened.selection.ids})
    found: list[dt.datetime] = []
    served = Q()
    for oid, gen in _visit_generations(ids).items():
        served |= Q(opportunity_id=int(oid), visit_count=gen["visit_count"])
    if served:
        at = (
            RawVisitCache.objects.filter(served, pipeline_id=USER_VISITS_RAW_SLOT)
            .aggregate(at=Min("expires_at"))
            .get("at")
        )
        if at:
            found.append(at)
    names = named_relations(sql)
    for rel in opened.selection.relations:
        if rel.name not in names:
            continue
        at = (
            _cache_model(rel.stage)
            .objects.filter(
                pipeline_id=rel.pipeline_id,
                config_hash=rel.config_hash,
                opportunity_id__in=ids,
                expires_at__gt=now,
            )
            .aggregate(at=Min("expires_at"))
            .get("at")
        )
        if at:
            found.append(at)
    found.extend(t.expires_at for t in upstream if t.expires_at)
    return min(found) if found else now + dt.timedelta(hours=DEFAULT_TTL_HOURS)


def purge_expired(space_id: int | None = None) -> list[int]:
    """Delete the rows of every table (of ``space_id``, or all) past its expiry; keep the
    definition, marked ``expired`` when it was ready. The ids purged. A table being written by a
    build right now is skipped (the build sets a new expiry)."""
    now = timezone.now()
    candidates = KeptTable.objects.filter(built_at__isnull=False).filter(
        Q(expires_at__isnull=True) | Q(expires_at__lte=now)
    )
    candidates = candidates.filter(Q(size_bytes__gt=0) | Q(row_count__gt=0) | Q(status=KeptTable.READY))
    if space_id is not None:
        candidates = candidates.filter(space_id=space_id)
    purged = []
    for pk in list(candidates.values_list("pk", flat=True)):
        with transaction.atomic():
            t = KeptTable.objects.select_for_update(skip_locked=True).filter(pk=pk).first()
            if t is None or t.built_at is None or t.has_rows:
                continue
            with connection.cursor() as c:
                c.execute("DELETE FROM public.labsdata_kept_row WHERE table_id = %s", [pk])
            t.row_count, t.size_bytes = 0, 0
            if t.status == KeptTable.READY:
                t.status = KeptTable.EXPIRED
            t.save(update_fields=["row_count", "size_bytes", "status", "updated_at"])
            purged.append(pk)
    if purged:
        logger.info("kept: purged the rows of %s expired table(s): %s", len(purged), purged)
    return purged


def rebuild_expired(opened: spaces.OpenSpace, user) -> list[int]:
    """Someone opened the space: delete its expired rows, and queue a rebuild, as ``user``, of
    each expired table whose upstream tables are readable. The tables reading it follow its
    build (``_rebuild_dependents``). Failed tables still wait for a person. The ids queued."""
    if not opened.saved or getattr(user, "pk", None) is None or not getattr(user, "is_active", False):
        return []
    purge_expired(opened.id)
    tables = list(spaces.kept_tables(opened))
    not_readable = {t.name for t in tables if not t.has_rows}
    recent = timezone.now() - AUTO_REBUILD_GAP
    queued = []
    for t in tables:
        if not t.expired or t.status not in (KeptTable.READY, KeptTable.EXPIRED):
            continue
        if t.built_at and t.built_at > recent:
            continue
        if any(name in not_readable for name in t.reads or []):
            continue
        request_rebuild(opened, user, t)
        queued.append(t.pk)
    return queued


def stale_reasons(opened: spaces.OpenSpace, item: KeptTable, *, _seen=None, _visits=None) -> list[str]:
    """Why ``item``'s rows are older than its sources now, in plain words; [] when they are not.

    Visits no longer loaded are not "stale": there is nothing newer to compare with, and the
    table is the copy as of ``built_at``."""
    if not item.has_rows:
        return []
    _seen = set() if _seen is None else _seen
    if item.pk in _seen:
        return []
    _seen.add(item.pk)
    sources = item.sources or {}
    reasons: list[str] = []
    if item.status == KeptTable.FAILED:
        reasons.append(f"its last rebuild failed ({item.error or 'see the space page'}), so it holds older rows")
    if sources.get("sql_sha256", _sha256(item.sql)) != _sha256(item.sql):
        reasons.append("its definition was changed since, and these rows are the old one's")
    outside = _outside(opened, item)
    if outside:
        reasons.append(f"it was built over opportunities {outside}, which this space no longer reads")
    added = sorted({int(o) for o in opened.space.opportunity_ids} - {int(o) for o in item.opportunity_ids})
    if added:
        reasons.append(f"this space also reads opportunities {added} now, which it does not cover")
    recorded = sources.get("visits") or {}
    now = _visits if _visits is not None else _visit_generations([int(o) for o in recorded])
    moved = sorted(
        int(oid)
        for oid, was in recorded.items()
        if oid in now
        and (now[oid]["visit_count"], now[oid]["cached_at"]) != (was.get("visit_count"), was.get("cached_at"))
    )
    if moved:
        reasons.append(f"the visits of opportunities {moved} were reloaded since it was built")
    current = {rel.name: rel for rel in opened.selection.relations}
    for name, was in (sources.get("pipelines") or {}).items():
        rel = current.get(name)
        if rel is None:
            reasons.append(f"it read {name}, which this space's workflow no longer has")
            continue
        if rel.config_hash != was.get("config_hash"):
            reasons.append(f"the pipeline behind {name} has changed since")
            continue
        gens = _pipeline_generations(rel, [int(o) for o in was.get("generations") or {}])
        newer = sorted(int(o) for o, g in gens.items() if g != (was.get("generations") or {}).get(o))
        if newer:
            reasons.append(f"{name} was rebuilt from newer visits on opportunities {newer}")
    tables = {t.name: t for t in spaces.kept_tables(opened)}
    for name, built in (sources.get("tables") or {}).items():
        upstream = tables.get(name)
        if upstream is None:
            reasons.append(f"it read {name}, which has since been deleted")
        elif upstream.built_at and built and upstream.built_at.isoformat() != built:
            reasons.append(f"{name}, which it reads, was rebuilt since")
        elif stale_reasons(opened, upstream, _seen=_seen):
            reasons.append(f"{name}, which it reads, is itself stale")
    return reasons


def describe(opened: spaces.OpenSpace) -> list[dict]:
    """Every saved dataspace table of the space for a person or an agent: definition, columns, freshness,
    status. Never a row."""
    return [as_dict(opened, t) for t in spaces.kept_tables(opened)]


def as_dict(opened: spaces.OpenSpace, t: KeptTable, *, sql: bool = True) -> dict:
    reasons = stale_reasons(opened, t)
    out = {
        "id": t.pk,
        "name": t.name,
        "status": t.status,
        "error": t.error or None,
        "columns": [{"name": c[0], "type": c[1]} for c in t.columns],
        "row_count": t.row_count,
        "size_mb": round(t.size_bytes / (1024 * 1024), 2),
        "built_at": t.built_at.isoformat() if t.built_at else None,
        # When its rows stop being readable: the earliest expiry of the data it was built from.
        "expires_at": t.expires_at.isoformat() if t.expires_at else None,
        "expired": t.expired,
        "built_by": getattr(t.built_by, "username", None),
        "saved_by": getattr(t.saved_by, "username", None),
        "reads": list(t.reads or []),
        "source_opportunity_ids": list(t.opportunity_ids),
        "stale": bool(reasons),
        "stale_reasons": reasons,
        "can_change": spaces.may_change_kept_table(opened, t),
    }
    if sql:
        out["sql"] = t.sql
    return out


def query_notes(opened: spaces.OpenSpace, sql: str) -> dict | None:
    """For a query over ``opened``: the saved dataspace tables it read, each as of when, and a STALE note
    for any whose sources have moved on -- else None."""
    names = named_relations(sql)
    read = [t for t in spaces.kept_tables(opened) if t.name in names and t.has_rows]
    if not read:
        return None
    tables, stale = {}, {}
    for t in read:
        reasons = stale_reasons(opened, t)
        tables[t.name] = {"built_at": t.built_at.isoformat(), "row_count": t.row_count, "stale": bool(reasons)}
        if reasons:
            stale[t.name] = reasons
    note = None
    if stale:
        note = (
            "STALE: "
            + "; ".join(f"{name} ({', '.join(r)})" for name, r in stale.items())
            + ". This result is as of when those tables were built, not of the data now. Rebuild them (the space "
            "page's Rebuild, or data_table with rebuild: true) and run the query again before calling it current."
        )
    return {"tables": tables, "stale": stale, "note": note}


# --- saving and building --------------------------------------------------------------------


def _cycle(opened: spaces.OpenSpace, name: str, reads: list[str]) -> bool:
    """Whether ``name`` reading ``reads`` would read itself, through any chain of tables."""
    graph = {t.name: set(t.reads or []) for t in spaces.kept_tables(opened)}
    graph[name] = set(reads)
    todo, seen = list(reads), set()
    while todo:
        n = todo.pop()
        if n == name:
            return True
        if n in seen:
            continue
        seen.add(n)
        todo.extend(graph.get(n, ()))
    return False


def request_save(opened: spaces.OpenSpace, user, name, sql) -> KeptTable:
    """Keep ``sql`` in the space as the table ``name`` and queue its build, as ``user`` (a
    person: the page's Save dialog). ``KeptError`` for a name, SQL or cap it refuses."""
    from . import service

    if not opened.saved:
        raise KeptError(
            "not_a_space", "Saved dataspace tables live in a data space: save the selection as a space first."
        )
    problem = name_problem(name)
    if problem:
        raise KeptError("bad_name", problem)
    sql = (sql or "").strip()
    if not sql:
        raise KeptError("bad_sql", "Give the SQL to keep.")
    if len(sql) > limits.MAX_SQL_CHARS:
        raise KeptError("bad_sql", f"SQL is limited to {limits.MAX_SQL_CHARS:,} characters.")
    existing = spaces.kept_tables(opened)
    if not existing.filter(name=name).exists() and existing.count() >= limits.MAX_SPACE_TABLES:
        raise KeptError(
            "space_full", f"A space keeps at most {limits.MAX_SPACE_TABLES} tables. Delete one you no longer need."
        )
    table_names = {t.name for t in existing}
    reads = sorted(named_relations(sql) & (table_names - {name}))
    if name in named_relations(sql) or _cycle(opened, name, reads):
        raise KeptError(
            "reads_itself", f"{name} would read itself (directly or through other saved dataspace tables)."
        )
    try:
        service.validate_selected(sql, opened, exclude_kept=name)
    except engine.QueryError as e:
        raise KeptError(e.code, e.message) from e
    with transaction.atomic():
        item = spaces.save_kept_table(opened, user, name, sql, reads)
        _enqueue(item.pk)
    return item


def request_rebuild(opened: spaces.OpenSpace, user, item: KeptTable) -> KeptTable:
    """Queue a build of ``item`` as ``user`` (any member). Asking while one is queued or
    running recently does nothing."""
    fresh = item.requested_at and item.requested_at > timezone.now() - BUILD_STUCK
    if item.status in (KeptTable.QUEUED, KeptTable.BUILDING) and fresh:
        return item
    with transaction.atomic():
        item = spaces.request_kept_rebuild(opened, user, item)
        _enqueue(item.pk)
    return item


def _enqueue(table_id: int) -> None:
    from .tasks import build_kept_table

    transaction.on_commit(lambda: build_kept_table.delay(table_id))


def _fail(item: KeptTable, code: str, message: str, *, user=None, opp_ids=()) -> None:
    """Mark the build ``item`` was claimed for as failed. One asked for since is left queued:
    this failure is not its answer."""
    KeptTable.objects.filter(pk=item.pk, requested_at=item.requested_at).update(
        status=KeptTable.FAILED, error=message[:300]
    )
    record(
        Action.CREATE,
        resource_type=RESOURCE_TYPE,
        resource_id=item.pk,
        opportunity_id=(list(opp_ids) or [None])[0],
        outcome=Outcome.FAILURE,
        metadata={"table_id": item.pk, "error": code},
        user=user,
    )


def run_build(table_id: int) -> dict | None:
    """The worker's half: claim the queued build, open the space as the person who asked, run
    the SQL, replace the rows. Whatever stops it is recorded on the table, never left as
    building; only a worker that died leaves that (``BUILD_STUCK``)."""
    with transaction.atomic():
        item = KeptTable.objects.select_for_update().filter(pk=table_id).first()
        if item is None or item.status != KeptTable.QUEUED:
            return None
        item.status = KeptTable.BUILDING
        item.save(update_fields=["status"])
    try:
        return _build(item)
    except Exception as e:
        _fail(item, "error", f"the build stopped on an error in labs ({type(e).__name__}). Rebuild it to try again.")
        raise


def _build(item: KeptTable) -> dict | None:
    table_id, user = item.pk, item.requested_by
    if user is None or not getattr(user, "is_active", False):
        _fail(item, "no_person", "Nobody to build it as: whoever asked has left. Rebuild it yourself.")
        return None
    caller = Caller(user=user, access_token=scopes._token_for(user))
    try:
        opened = spaces.open(caller, item.space_id)
    except (spaces.SpaceNotFound, spaces.SpaceChanged, scope.ScopeError) as e:
        message = getattr(e, "message", "") or "the space could not be opened"
        _fail(item, "cannot_open", f"{user.username} could not open the space to build it: {message}"[:300])
        return None
    opps = opened.selection.opportunities
    upstream_items = [t for t in spaces.kept_tables(opened) if t.name in set(item.reads or [])]
    not_ready = sorted(set(item.reads or []) - {t.name for t in upstream_items if readable(opened, t)})
    if not_ready:
        message = f"it reads {', '.join(not_ready)}, which has no rows it can read yet."
        _fail(item, "upstream_not_ready", message, user=user)
        return None
    upstream = [k for k in relations(opened, exclude=item.name) if k.name in set(item.reads or [])]
    sources = snapshot(opened, item.sql, upstream_items)
    expires_at = source_expiry(opened, item.sql, upstream_items)
    started = time.monotonic()
    try:
        result = engine.run_query(
            opps,
            item.sql,
            relations=opened.selection.relations,
            kept=upstream,
            statement_timeout_ms=opened.statement_timeout_ms,
            build_cap=limits.MAX_TABLE_ROWS,
        )
    except engine.QueryError as e:
        _fail(item, e.code, f"the query failed: {e.message}", user=user, opp_ids=[o.id for o in opps])
        return None
    if result.truncated:
        _fail(
            item,
            "too_many_rows",
            f"it returns more than {limits.MAX_TABLE_ROWS:,} rows, the most a saved dataspace table holds: "
            "aggregate or filter.",
            user=user,
            opp_ids=[o.id for o in opps],
        )
        return None
    problem = _columns_problem(result.columns)
    if problem:
        _fail(item, "bad_columns", problem, user=user)
        return None
    encoded = [json.dumps(row, default=str) for row in result.rows]
    size = sum(len(r) for r in encoded)
    problem = _size_problem(opened, item, result.row_count, size)
    if problem:
        _fail(item, "too_big", problem, user=user, opp_ids=[o.id for o in opps])
        return None
    elapsed_ms = int((time.monotonic() - started) * 1000)
    with transaction.atomic():
        current = KeptTable.objects.select_for_update().filter(pk=table_id).first()
        if current is None:  # deleted while it built
            return None
        _write_rows(table_id, encoded)
        current.columns = [[c, t] for c, t in zip(result.columns, result.column_types)]
        current.opportunity_ids = sorted(o.id for o in opps)
        current.sources = sources
        current.built_at = timezone.now()
        current.expires_at = expires_at
        current.built_by = user
        current.row_count = result.row_count
        current.size_bytes = size
        current.build_ms = elapsed_ms
        current.error = ""
        asked_again = current.requested_at and item.requested_at and current.requested_at > item.requested_at
        current.status = KeptTable.QUEUED if asked_again else KeptTable.READY
        current.save()
        if asked_again:
            _enqueue(table_id)
        _rebuild_dependents(opened, user, current)
    meta = {
        "space_id": opened.id,
        "table_id": table_id,
        "sql_sha256": _sha256(item.sql),
        "sql_length": len(item.sql),
        "row_count": result.row_count,
    }
    for o in opps:
        record(
            Action.CREATE,
            resource_type=RESOURCE_TYPE,
            resource_id=table_id,
            opportunity_id=o.id,
            record_count=result.row_count,
            metadata=meta,
            user=user,
        )
    return {"table_id": table_id, "row_count": result.row_count, "size_bytes": size}


def _columns_problem(columns: list[str]) -> str | None:
    if not columns:
        return "the query returns no columns."
    seen = set()
    for c in columns:
        if c in seen:
            return f"two columns are both called {c!r}: give each column its own name (AS ...)."
        seen.add(c)
    return None


def _size_problem(opened: spaces.OpenSpace, item: KeptTable, rows: int, size: int) -> str | None:
    if size > limits.MAX_TABLE_BYTES:
        return (
            f"its rows take {size / 1048576:.0f} MB, more than the {limits.MAX_TABLE_BYTES // 1048576} MB a kept "
            "table holds: select fewer or narrower columns, or aggregate."
        )
    others = spaces.kept_tables(opened).exclude(pk=item.pk)
    space_rows = sum(t.row_count for t in others) + rows
    space_size = sum(t.size_bytes for t in others) + size
    if space_rows > limits.MAX_SPACE_ROWS:
        return (
            f"the space's tables would hold {space_rows:,} rows, more than the {limits.MAX_SPACE_ROWS:,} a space "
            "keeps: delete a table you no longer need, or aggregate."
        )
    if space_size > limits.MAX_SPACE_BYTES:
        return (
            f"the space's tables would take {space_size / 1048576:.0f} MB, more than the "
            f"{limits.MAX_SPACE_BYTES // 1048576} MB a space keeps: delete a table you no longer need."
        )
    return None


def _write_rows(table_id: int, encoded: list[str]) -> None:
    """Replace a table's rows, inside the caller's transaction (as labs, not the reader)."""
    from psycopg2.extras import execute_values

    with connection.cursor() as c:
        c.execute("DELETE FROM public.labsdata_kept_row WHERE table_id = %s", [table_id])
        for start in range(0, len(encoded), WRITE_BATCH):
            batch = [(table_id, start + i, row) for i, row in enumerate(encoded[start : start + WRITE_BATCH])]
            execute_values(
                c.cursor,
                "INSERT INTO public.labsdata_kept_row (table_id, ord, data) VALUES %s",
                batch,
                template="(%s, %s, %s::jsonb)",
            )


def _rebuild_dependents(opened: spaces.OpenSpace, user, built: KeptTable) -> None:
    """Queue the tables that read ``built`` (they are now older than it), as the same person."""
    for t in spaces.kept_tables(opened):
        if built.name not in (t.reads or []):
            continue
        if (t.has_rows and t.status == KeptTable.READY) or (t.expired and t.status == KeptTable.EXPIRED):
            spaces.request_kept_rebuild(opened, user, t)
            _enqueue(t.pk)
