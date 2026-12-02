"""A CommCare project's stored rows as a change feed for a pipeline's raw slot (``incremental``).

The slot holds one row per form (or case) the project has, written straight from the store's table by
one SQL statement per chunk: nothing passes through Python, so there is no ceiling on how many rows a
pipeline reads. It does not hold their contents: the store is in the same database, and queries over
the slot take ``form_json`` from there (``StoreFeed.rows_sql``), in the shape ``pipeline_source`` gives it.
The slot is for which rows the source has and when each last changed.

What changed is read from ``change_seq`` (``models.ChangeNumber``), the transaction that last wrote
a row, in ``(change_seq, id)`` order from where the slot's cursor stopped. Writes to a project's
rows take turns (``Store.write_lock``), so a batch still being written will commit with a number
above everything already committed, and the cursor never passes a row that commits later. Rows
from before change numbers existed read as 0 and come first.

A row the source no longer offers (deleted or archived) is deleted from the slot. A row whose content is
unchanged (by its ``content_hash``) is left alone, so the overlap a delta sync re-reads costs nothing
downstream.
"""

from __future__ import annotations

import logging

from django.db import connection, transaction

from connect_labs.hqdata.scope import hq_scope_id
from connect_labs.labs.analysis.backends.sql.incremental import (
    MAINTAINED_EXPIRY,
    MAINTAINED_LABEL,
    check_deadline,
    next_stamp,
)
from connect_labs.labs.analysis.backends.sql.models import RawVisitCache

logger = logging.getLogger(__name__)

#: Source rows per chunk: one transaction, one INSERT ... SELECT.
CHUNK = 50_000

_RAW_FIELDS = RawVisitCache._meta.concrete_fields
_RAW_COLUMNS = (
    "opportunity_id, pipeline_id, visit_count, expires_at, created_at, visit_id, username, deliver_unit, "
    "deliver_unit_id, entity_id, entity_name, visit_date, status, reason, location, flagged, flag_reason, "
    "form_json, completed_work, status_modified_date, review_status, review_created_on, justification, "
    "date_created, completed_work_id, images, images_fetched, user_id, user_visit_id, content_hash, changed_at"
)


def _iso(column: str) -> str:
    """A timestamp as Python's ``isoformat`` writes it in UTC with ``Z`` (``pipeline_source._iso``)."""
    return (
        f"CASE WHEN {column} IS NULL THEN '' ELSE to_char({column} AT TIME ZONE 'UTC', "
        "'YYYY-MM-DD\"T\"HH24:MI:SS') || CASE WHEN date_part('microseconds', "
        f"{column})::bigint %% 1000000 = 0 THEN '' ELSE to_char({column} AT TIME ZONE 'UTC', '.US') END || 'Z' END"
    )


#: A case's contents, in the shape ``pipeline_source.case_as_hq_dict`` gives them.
_CASE_JSON = (
    "jsonb_build_object('case', jsonb_build_object("
    "'case_id', s.case_id, 'case_type', s.case_type, 'case_name', s.case_name, "
    "'external_id', s.external_id, 'owner_id', s.owner_id, "
    f"'date_opened', {_iso('s.date_opened')}, 'last_modified', {_iso('s.last_modified')}, "
    f"'date_modified', {_iso('s.last_modified')}, "
    f"'server_last_modified', {_iso('s.server_last_modified')}, 'indexed_on', {_iso('s.indexed_on')}, "
    "'closed', s.closed, 'properties', s.properties, 'indices', s.indices))"
)

#: Per store kind: the table, the id the slot keys on, which rows the source reads at all (its app / form / case
#: type: what the slot is keyed by, so it never changes for a row), which of those it offers now (not deleted or
#: archived), its contents as a pipeline reads them (``form_json``), and the SELECT list producing a raw row
#: (what the ``cchq_forms`` / ``cchq_cases`` normalisers build).
_KINDS = {
    "forms": {
        "table": "labs_commcare_form",
        "id": "form_id",
        "narrowed": "(%(app)s = '' OR s.app_id = %(app)s) AND (%(xmlns)s = '' OR s.xmlns = %(xmlns)s)",
        "offered": "s.deleted_at IS NULL AND NOT s.archived",
        "json": "s.form_json",
        "select": (
            "s.form_id, "
            "COALESCE(NULLIF(s.form_json #>> '{form,meta,username}', ''), s.form_json #>> '{form,meta,userID}', ''), "
            "'', NULL, '', '', (s.received_on AT TIME ZONE 'UTC')::date, 'approved', '', '', false, '{}'::jsonb, "
            "'{}'::jsonb, '{}'::jsonb, NULL, '', NULL, '', s.received_on, NULL, '[]'::jsonb, false, '', ''"
        ),
    },
    "cases": {
        "table": "labs_commcare_case",
        "id": "case_id",
        "narrowed": "(%(case_type)s = '' OR s.case_type = %(case_type)s)",
        "offered": "s.deleted_at IS NULL",
        "json": _CASE_JSON,
        "select": (
            "s.case_id, '', '', NULL, s.case_id, s.case_name, "
            "(COALESCE(s.last_modified, s.date_opened) AT TIME ZONE 'UTC')::date, 'approved', '', '', false, "
            "'{}'::jsonb, "
            "'{}'::jsonb, '{}'::jsonb, NULL, '', NULL, '', s.date_opened, NULL, '[]'::jsonb, false, '', ''"
        ),
    },
}

_SPAN = (
    "s.project_id = %(project)s "
    "AND (COALESCE(s.change_seq, 0), s.id) > (%(lo_seq)s, %(lo_id)s) "
    "AND (COALESCE(s.change_seq, 0), s.id) <= (%(up_seq)s, %(up_id)s)"
)

#: Columns a re-written row may have changed. A row with none changed is not touched, so it neither
#: moves ``changed_at`` nor counts as an update.
_CHANGES = ("username", "entity_id", "entity_name", "visit_date", "date_created")


def _hash(contents: str) -> str:
    """A fingerprint of a jsonb expression. (sha256, not md5: a customer's server may run in FIPS mode.)"""
    return f"encode(sha256(convert_to(({contents})::text, 'UTF8')), 'hex')"


class StoreFeed:
    """The change feed of an ``hq_store`` source (``data_source.type == "hq_store"``)."""

    def __init__(self, data_source):
        self.data_source = data_source
        self.kind = _KINDS[data_source.store_kind]

    def rows_sql(self, slot_id: int) -> str:
        """The slot's rows with ``form_json`` read from the store, as a SELECT with the raw table's columns.

        For a statement run WITHOUT parameters (what the query builder writes). The contents come through a
        LATERAL subquery fenced by ``OFFSET 0`` so each row's are read, or built, once however many fields a
        query takes from them, and not at all by one that takes none. A row the store has since purged reads as
        empty until the next catch-up.
        """
        columns = ", ".join("c.form_json" if f.column == "form_json" else f"r.{f.column}" for f in _RAW_FIELDS)
        # ``|| '{}'`` makes an in-memory copy: a bare column reference would be fetched again for every field.
        contents = self.kind["json"].replace("%%", "%") + " || '{}'::jsonb"
        return (
            f"SELECT {columns} FROM labs_raw_visit_cache r "
            f"LEFT JOIN {self.kind['table']} s "
            f"ON s.project_id = {int(self.data_source.project_id)} AND s.{self.kind['id']} = r.visit_id "
            f"CROSS JOIN LATERAL (SELECT COALESCE({contents}, '{{}}'::jsonb) AS form_json OFFSET 0) c "
            f"WHERE r.opportunity_id = {hq_scope_id(self.data_source.project_id)} "
            f"AND r.pipeline_id = {int(slot_id)} AND r.visit_count > 0"
        )

    def _params(self) -> dict:
        ds = self.data_source
        return {
            "project": ds.project_id,
            "app": ds.app_id or "",
            "xmlns": ds.xmlns or "",
            "case_type": ds.case_type or "",
        }

    def _upper(self, cursor, params: dict, size: int):
        """The (change_seq, id) of the ``size``-th row after the cursor, or the last one, or None."""
        table = self.kind["table"]
        where = (
            "s.project_id = %(project)s AND (COALESCE(s.change_seq, 0), s.id) > (%(lo_seq)s, %(lo_id)s) "
            f"AND {self.kind['narrowed']}"
        )
        cursor.execute(
            f"SELECT COALESCE(s.change_seq, 0), s.id FROM {table} s WHERE {where} "
            f"ORDER BY COALESCE(s.change_seq, 0), s.id OFFSET {size - 1} LIMIT 1",
            params,
        )
        row = cursor.fetchone()
        if row is None:
            cursor.execute(
                f"SELECT COALESCE(s.change_seq, 0), s.id FROM {table} s WHERE {where} "
                "ORDER BY COALESCE(s.change_seq, 0) DESC, s.id DESC LIMIT 1",
                params,
            )
            row = cursor.fetchone()
        return row

    def remaining(self, cursor: dict) -> int:
        """How many of the source's rows come after ``cursor`` (a slot's ``source_cursor``): what a catch-up reads."""
        params = {**self._params(), "lo_seq": (cursor or {}).get("seq", -1), "lo_id": (cursor or {}).get("id", 0)}
        with connection.cursor() as db:
            db.execute(
                f"SELECT count(*) FROM {self.kind['table']} s WHERE s.project_id = %(project)s "
                f"AND (COALESCE(s.change_seq, 0), s.id) > (%(lo_seq)s, %(lo_id)s) AND {self.kind['narrowed']}",
                params,
            )
            return db.fetchone()[0]

    def catch_up(self, opportunity_id: int, slot_id: int, state, report=None, deadline=None) -> int:
        """Write what changed in the store since ``state``'s cursor into the slot. Returns the source rows read."""
        kind, table = self.kind, self.kind["table"]
        params = {**self._params(), "opp": opportunity_id, "slot": slot_id, "label": MAINTAINED_LABEL}
        params["expiry"] = MAINTAINED_EXPIRY
        position = state.source_cursor or {}
        params["lo_seq"], params["lo_id"] = position.get("seq", -1), position.get("id", 0)
        remaining = self.remaining(position)

        update_set = ", ".join(f"{c} = EXCLUDED.{c}" for c in (*_CHANGES, "form_json", "content_hash", "changed_at"))
        differs = " OR ".join(f"r.{c} IS DISTINCT FROM EXCLUDED.{c}" for c in _CHANGES)
        # A row written before fingerprints holds the contents themselves: take its fingerprint from them.
        differs += f" OR COALESCE(r.content_hash, {_hash('r.form_json')}) IS DISTINCT FROM EXCLUDED.content_hash"
        insert = (
            f"INSERT INTO labs_raw_visit_cache AS r ({_RAW_COLUMNS}) "
            f"SELECT %(opp)s, %(slot)s, %(label)s, %(expiry)s, now(), {kind['select']}, "
            f"{_hash(kind['json'])}, %(stamp)s "
            f"FROM {table} s WHERE {_SPAN} AND {kind['narrowed']} AND {kind['offered']} "
            "ON CONFLICT (opportunity_id, pipeline_id, visit_count, visit_id) "
            f"DO UPDATE SET {update_set} WHERE {differs} "
            "RETURNING (xmax = 0)"
        )
        remove = (
            f"DELETE FROM labs_raw_visit_cache r USING {table} s "
            "WHERE r.opportunity_id = %(opp)s AND r.pipeline_id = %(slot)s AND r.visit_count = %(label)s "
            f"AND r.visit_id = s.{kind['id']} AND {_SPAN} AND {kind['narrowed']} AND NOT ({kind['offered']}) "
            "RETURNING 1"
        )

        read = 0
        while True:
            with connection.cursor() as cursor:
                upper = self._upper(cursor, params, CHUNK)
            if upper is None:
                break
            params["up_seq"], params["up_id"] = upper
            params["stamp"] = stamp = next_stamp(state.changed_through)
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute(insert, params)
                written = [row[0] for row in cursor.fetchall()]
                cursor.execute(remove, params)
                removed = cursor.rowcount
                cursor.execute(f"SELECT count(*) FROM {table} s WHERE {_SPAN} AND {kind['narrowed']}", params)
                read += cursor.fetchone()[0]
                changed = bool(written) or removed > 0
                if (written and not all(written)) or removed > 0:
                    state.generation += 1
                if changed:
                    state.changed_through = stamp
                state.source_cursor = {"seq": upper[0], "id": upper[1]}
                state.save(update_fields=["source_cursor", "changed_through", "generation", "updated_at"])
            params["lo_seq"], params["lo_id"] = upper
            check_deadline(deadline)
            if report:
                report(
                    f"Reading the project's stored rows: {min(read, remaining):,} of {remaining:,}",
                    stage_name="raw",
                    processed=min(read, remaining),
                    total=remaining,
                )
        if read:
            logger.info(
                "[hq feed] project %s slot %s: read %s changed rows", self.data_source.project_id, slot_id, read
            )
        return read


def compare_copies(cursor, scope_id: int, slot_id: int, *, after: str = "", limit: int = 20_000) -> dict:
    """Counts saying whether a slot's copied contents equal the store's, over ``limit`` rows after ``after``.

    What decides that the copies can go: ``differ`` must be 0. A row the store changed since the slot last
    caught up is ``awaiting_catch_up`` instead, not a difference. Returns counts and the id to carry on from.
    """
    from connect_labs.hqdata.scope import project_id_from_scope
    from connect_labs.labs.analysis.backends.sql.models import RawSlotState

    state = RawSlotState.objects.filter(opportunity_id=scope_id, slot_id=slot_id).first()
    params = {
        "scope": scope_id,
        "slot": slot_id,
        "project": project_id_from_scope(scope_id),
        "after": after,
        "limit": limit,
        "seq": ((state.source_cursor if state else None) or {}).get("seq", -1),
    }
    out = {"rows": 0, "without_copy": 0, "equal": 0, "differ": 0, "awaiting_catch_up": 0, "not_in_store": 0}
    joins = " ".join(
        f"LEFT JOIN LATERAL (SELECT {k['json']} AS contents, COALESCE(s.change_seq, 0) AS seq FROM {k['table']} s "
        f"WHERE s.project_id = %(project)s AND s.{k['id']} = r.visit_id) {name} ON true"
        for name, k in _KINDS.items()
    )
    cursor.execute(
        "SELECT verdict, count(*), max(visit_id) FROM (SELECT r.visit_id, CASE "
        "WHEN r.form_json = '{}'::jsonb THEN 'without_copy' "
        "WHEN forms.seq IS NULL AND cases.seq IS NULL THEN 'not_in_store' "
        "WHEN r.form_json IN (forms.contents, cases.contents) THEN 'equal' "
        "WHEN COALESCE(forms.seq, cases.seq) > %(seq)s THEN 'awaiting_catch_up' ELSE 'differ' END AS verdict "
        "FROM (SELECT visit_id, form_json FROM labs_raw_visit_cache WHERE opportunity_id = %(scope)s "
        "AND pipeline_id = %(slot)s AND visit_count = 1 AND visit_id > %(after)s "
        f"ORDER BY visit_id LIMIT %(limit)s) r {joins}) v GROUP BY verdict",
        params,
    )
    last = ""
    for verdict, count, highest in cursor.fetchall():
        out[verdict] = count
        out["rows"] += count
        last = max(last, highest)
    out["next_after"] = last if out["rows"] == limit else None
    return out
