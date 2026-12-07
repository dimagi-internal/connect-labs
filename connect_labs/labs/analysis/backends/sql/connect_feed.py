"""Connect's visits export as a change feed (``incremental``): source type ``connect_visits_feed``.

The plain ``connect_csv`` source keeps one shared slot per opportunity that expires every hour, and the
next reader after that downloads every visit again, because that re-read is the only thing that picks up
a visit whose status changed (backend ``_try_delta_refresh``). For a big opportunity that is minutes of
download every hour: MBW's opportunity 765, 152k visits, about ten minutes (1 Dec 2026).

A pipeline whose source type is ``connect_visits_feed`` reads the same export into its own slot
(``config.CONNECT_FEED_RAW_SLOT``) and keeps it, catching it up instead of replacing it:

* **forward**: every visit after the cursor (``last_id``, ``cursor_order=forward``). The export pages
  by integer id only and has no modified-since filter (commcare-connect ``data_export``), so this
  is how new visits arrive. The first catch-up of a slot is the one whole download.
* **recent window**: the newest visits again, newest first (``cursor_order=reverse``), until one was
  created more than ``WINDOW_DAYS`` ago. A visit's status changes after it is reviewed, which never
  moves the id; on opp 765 every one of the 1,780 status changes in the week to 3 Dec 2026 was on a
  visit under 30 days old (Labs Data page, 4 Dec). Rows whose contents did not change are left alone.
* **full check**: every ``FULL_CHECK_HOURS``, the whole export again, which also catches the rare old
  change (1,524 of 151,968 visits on opp 765 changed status more than 60 days after creation, mostly
  long ago) and deletes rows Connect no longer returns.

Every row written is stamped with ``changed_at`` and its ``content_hash``, and the cursor and stamps are
saved with the rows (``RawSlotState.source_cursor``), so the stages above carry only what changed and
a stopped catch-up resumes where it stopped. Images are not fetched: image readers keep the shared slot.
"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timedelta

from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from connect_labs.labs.analysis.backends.sql.incremental import (
    MAINTAINED_EXPIRY,
    MAINTAINED_LABEL,
    check_deadline,
    next_stamp,
)
from connect_labs.labs.analysis.backends.sql.models import RawVisitCache

logger = logging.getLogger(__name__)

PAGE_SIZE = 5000
WINDOW_DAYS = 30
#: How often the recent window is read again; a catch-up sooner than this reads only new visits.
WINDOW_EVERY_MINUTES = 15
FULL_CHECK_HOURS = 24


class MaintainedSlotFeed:
    """What every feed that keeps its rows' contents in its own slot shares: the upsert that touches only
    rows whose contents changed (so ``changed_at``, and with it the preview fingerprint and the stages,
    move only on a real change), and the removal of rows the source no longer has. Rows are keyed by
    their visit dict's ``id``. ``cchq_feed`` is the other one."""

    def rows_sql(self, slot_id: int) -> str:
        """The slot holds the rows' contents itself, so the table is the source (``source_rows_cte``)."""
        return ""

    def _hash(self, visit: dict) -> str:
        """The row's content hash: what decides whether a row read again is a change."""
        return _content_hash(visit)

    # -- the slot --------------------------------------------------------------------------------

    def _write(self, opportunity_id: int, slot_id: int, state, visits: list[dict], cursor: dict) -> int:
        """Upsert one page by ``visit_id``: new rows in, rows whose contents changed replaced, the rest left
        alone; the cursor saved in the same transaction. Returns the rows written."""
        from connect_labs.labs.analysis.backends.sql.cache import raw_row

        hashes = {str(v.get("id")): self._hash(v) for v in visits}
        with transaction.atomic():
            held = dict(
                RawVisitCache.objects.filter(
                    opportunity_id=opportunity_id,
                    pipeline_id=slot_id,
                    visit_count=MAINTAINED_LABEL,
                    visit_id__in=list(hashes),
                ).values_list("visit_id", "content_hash")
            )
            changed = [i for i, h in hashes.items() if i in held and held[i] != h]
            fresh = [i for i in hashes if i not in held]
            written = 0
            if changed or fresh:
                stamp = next_stamp(state.changed_through)
                if changed:
                    RawVisitCache.objects.filter(
                        opportunity_id=opportunity_id,
                        pipeline_id=slot_id,
                        visit_count=MAINTAINED_LABEL,
                        visit_id__in=changed,
                    ).delete()
                    # A row's contents moved: it may have left a group it was counted in.
                    state.generation += 1
                wanted = set(changed) | set(fresh)
                rows = []
                for v in visits:
                    key = str(v.get("id"))
                    if key in wanted:
                        wanted.discard(key)  # a page repeating an id writes it once
                        row = raw_row(opportunity_id, slot_id, v, MAINTAINED_LABEL, MAINTAINED_EXPIRY, False, stamp)
                        row.content_hash = hashes[key]
                        rows.append(row)
                RawVisitCache.objects.bulk_create(rows, batch_size=1000)
                written = len(rows)
                state.changed_through = stamp
            state.source_cursor = cursor
            state.save(update_fields=["source_cursor", "changed_through", "generation", "updated_at"])
        return written

    def _remove_missing(self, opportunity_id: int, slot_id: int, state, seen: set[str], cursor: dict) -> int:
        """Delete the slot's rows Connect no longer returns (after a complete full check only)."""
        held = set(
            RawVisitCache.objects.filter(
                opportunity_id=opportunity_id, pipeline_id=slot_id, visit_count=MAINTAINED_LABEL
            ).values_list("visit_id", flat=True)
        )
        gone = sorted(held - seen)
        with transaction.atomic():
            for i in range(0, len(gone), 5000):
                RawVisitCache.objects.filter(
                    opportunity_id=opportunity_id,
                    pipeline_id=slot_id,
                    visit_count=MAINTAINED_LABEL,
                    visit_id__in=gone[i : i + 5000],
                ).delete()
            if gone:
                state.generation += 1
                state.changed_through = next_stamp(state.changed_through)
            state.source_cursor = cursor
            state.save(update_fields=["source_cursor", "changed_through", "generation", "updated_at"])
        return len(gone)



class ConnectVisitsFeed(MaintainedSlotFeed):
    """``catch_up`` for one pipeline's ``connect_visits_feed`` source (see the module docstring)."""

    needs_token = True

    def __init__(self, data_source, access_token: str | None = None):
        self.data_source = data_source
        self.access_token = access_token

    # -- the export ------------------------------------------------------------------------------

    def _pages(self, client, opportunity_id: int, params: dict, partial_ok: bool = False):
        from connect_labs.labs.analysis.backends.visit_record import record_to_visit_dict

        endpoint = f"/export/opportunity/{opportunity_id}/user_visits/"
        for page in client.paginate(endpoint, params={"page_size": PAGE_SIZE, **params}, partial_ok=partial_ok):
            yield [record_to_visit_dict(record, opportunity_id) for record in page]

    # -- catch_up ------------------------------------------------------------------------------------

    def catch_up(self, opportunity_id: int, slot_id: int, state, report=None, deadline=None) -> int:
        """Bring the slot up to date with the export: forward, then the recent window and the full check
        when they are due. Returns the export rows read."""
        from connect_labs.labs.integrations.connect.factory import get_export_client

        if not self.access_token:
            # A reader with no Connect token (the semantic layer's own catch-up) leaves the slot as it is.
            logger.warning("[connect feed] opp %s: no Connect token, slot left as it is", opportunity_id)
            return 0
        cursor = dict(state.source_cursor or {})
        now = timezone.now()
        read = 0

        def say(message: str):
            if report:
                report(message, stage_name="raw")

        with get_export_client(opportunity_id=opportunity_id, access_token=self.access_token, timeout=180.0) as client:
            # Forward: every visit after the cursor. The first catch-up of a slot is the whole export.
            # Until the first whole read has finished (no `full_checked_at` yet) every catch-up is that read,
            # resumed from wherever it stopped.
            first = not cursor.get("full_checked_at")
            params = {"cursor_order": "forward"}
            if cursor.get("last_id"):
                params["last_id"] = cursor["last_id"]
            for visits in self._pages(client, opportunity_id, params):
                if not visits:
                    continue
                read += len(visits)
                ids = [int(v["id"]) for v in visits if str(v.get("id", "")).lstrip("-").isdigit()]
                if ids:
                    cursor["last_id"] = max([*ids, int(cursor.get("last_id") or 0)])
                self._write(opportunity_id, slot_id, state, visits, dict(cursor))
                say(f"Loading new visits from Connect: {read:,} read")
                check_deadline(deadline)
            if first:
                # The whole export was just read: both checks are as fresh as they can be.
                cursor["window_checked_at"] = cursor["full_checked_at"] = now.isoformat()
                self._write(opportunity_id, slot_id, state, [], dict(cursor))
                logger.info("[connect feed] opp %s: first catch-up read %s visits", opportunity_id, read)
                return read

            if _due(cursor.get("full_checked_at"), timedelta(hours=FULL_CHECK_HOURS), now):
                read += self._full_check(client, opportunity_id, slot_id, state, cursor, now, say, deadline)
            elif _due(cursor.get("window_checked_at"), timedelta(minutes=WINDOW_EVERY_MINUTES), now):
                read += self._window(client, opportunity_id, slot_id, state, cursor, now, say, deadline)
        # Saved even when nothing changed: the state's `updated_at` is when the slot was last caught up,
        # which is what decides when a report reading it refreshes next (preview_build.feed_needs_refresh).
        cursor["caught_up_at"] = now.isoformat()
        self._write(opportunity_id, slot_id, state, [], dict(cursor))
        return read

    def _window(self, client, opportunity_id, slot_id, state, cursor, now, say, deadline) -> int:
        """The newest visits again, newest first, until one is older than WINDOW_DAYS."""
        oldest = now - timedelta(days=WINDOW_DAYS)
        read = 0
        for visits in self._pages(client, opportunity_id, {"cursor_order": "reverse"}, partial_ok=True):
            if not visits:
                continue
            read += len(visits)
            in_window = [v for v in visits if (_created(v) or now) >= oldest]
            self._write(opportunity_id, slot_id, state, in_window, dict(cursor))
            say(f"Checking recent visits for status changes: {read:,} read")
            check_deadline(deadline)
            if len(in_window) < len(visits):
                break
        cursor["window_checked_at"] = now.isoformat()
        self._write(opportunity_id, slot_id, state, [], dict(cursor))
        return read

    def _full_check(self, client, opportunity_id, slot_id, state, cursor, now, say, deadline) -> int:
        """The whole export again: changed rows replaced, rows Connect no longer returns deleted."""
        read = 0
        seen: set[str] = set()
        for visits in self._pages(client, opportunity_id, {"cursor_order": "forward"}):
            if not visits:
                continue
            read += len(visits)
            seen.update(str(v.get("id")) for v in visits)
            ids = [int(v["id"]) for v in visits if str(v.get("id", "")).lstrip("-").isdigit()]
            if ids:
                cursor["last_id"] = max([*ids, int(cursor.get("last_id") or 0)])
            self._write(opportunity_id, slot_id, state, visits, dict(cursor))
            say(f"Checking every visit against Connect: {read:,} read")
            check_deadline(deadline)
        cursor["window_checked_at"] = cursor["full_checked_at"] = now.isoformat()
        removed = self._remove_missing(opportunity_id, slot_id, state, seen, dict(cursor))
        logger.info("[connect feed] opp %s: full check read %s visits, removed %s", opportunity_id, read, removed)
        return read


def _content_hash(visit: dict) -> str:
    return hashlib.sha256(json.dumps(visit, sort_keys=True, default=str).encode()).hexdigest()


def _created(visit: dict) -> datetime | None:
    value = visit.get("date_created")
    if isinstance(value, datetime):
        return value if value.tzinfo else timezone.make_aware(value)
    parsed = parse_datetime(str(value)) if value else None
    if parsed is not None and parsed.tzinfo is None:
        parsed = timezone.make_aware(parsed)
    return parsed


def _due(stamp: str | None, every: timedelta, now) -> bool:
    if not stamp:
        return True
    when = parse_datetime(stamp)
    return when is None or now - when >= every
