"""CommCare HQ forms and cases as change feeds (``incremental``): ``data_source.incremental`` on a
``cchq_forms`` or ``cchq_cases`` source.

A plain ``cchq_forms`` / ``cchq_cases`` pipeline keeps a slot that expires every hour
(``PIPELINE_CACHE_TTL_HOURS``), and the next reader after that downloads every form or case again. Every
row of that new copy carries a new ``changed_at``, so a live preview keyed on the cached data
(``preview_build.data_fingerprint``) is rebuilt every hour whether or not anything changed in HQ. For
MBW's report (opp 765: pipeline 26666 read 197,816 visit cases on 4 Dec 2026, api_client.py) that is a
7-15 minute rebuild every hour, measured live on 7 Dec 2026.

With ``incremental: true`` the pipeline keeps its own slot (``raw_cache_slot``: still the pipeline id,
under the opportunity, so the semantic layer's extraction and lookups read it unchanged) and catches it
up instead of replacing it:

* **delta**: every form or case HQ has indexed since the watermark, less ``OVERLAP`` (HQ indexes
  asynchronously; hqdata.sync uses the same). Editing, closing or archiving re-indexes a row, so an
  edit reaches the delta. Rows whose contents did not change are left alone (``MaintainedSlotFeed``).
* **full check**: every ``FULL_CHECK_HOURS``, the whole source again, which removes what HQ no longer
  returns (a deleted form, a purged case: HQ announces neither) and re-resolves the domain, app and form
  namespace. A changed target starts the slot over.

Each row is normalised by the same function the whole fetch uses (``normalize_cchq_form_to_visit_dict``,
``normalize_cchq_case_to_visit_dict``), so the fields a pipeline reads are the ones it read before.
Differences from the whole fetch, all deliberate: a form archived in HQ is removed (the whole fetch never
asked for archived forms); when a walk sees one form twice it keeps the later copy (the whole fetch kept
the first); a row HQ sends with no id is skipped and logged (the whole fetch keyed it by its list index).
``form_lookback_days`` is refused with ``incremental`` (config.py): a window that moves every day is not
a feed.

Reads: a slot caught up in the last ``MIN_GAP_MINUTES`` is served without asking HQ. With no CommCare
access a filled slot is served for ``HELD_WITHOUT_ACCESS_HOURS`` (as long as the whole fetch kept its copy),
then ``CCHQHeadlessError``, as before. Known limits: a row deleted in HQ stays until the next full check;
the full check runs inside the read under the slot lock, as the Connect feed's does, and starts over if it
stops part way (it is the same read the whole fetch made every hour); a first catch-up commits page by
page, so a reader of the raw slot during it sees part of the rows. Switching ``incremental`` off drops the
slot (``incremental.drop_switched_off_feed``).
"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from connect_labs.labs.analysis.backends.sql.connect_feed import MaintainedSlotFeed, _due
from connect_labs.labs.analysis.backends.sql.incremental import MAINTAINED_LABEL, check_deadline, next_stamp
from connect_labs.labs.analysis.backends.sql.models import RawVisitCache

logger = logging.getLogger(__name__)

#: How far before the watermark a delta starts (hqdata/sync.py OVERLAP, for the same reason).
OVERLAP = timedelta(minutes=10)
FULL_CHECK_HOURS = 24
#: A slot caught up this recently is served as it is, without asking HQ again (readers come in bursts).
MIN_GAP_MINUTES = 5
#: With no CommCare access, a filled slot is served for as long as the whole fetch kept its copy
#: (``PIPELINE_CACHE_TTL_HOURS``); after that the read fails as the whole fetch did (``CCHQHeadlessError``).
HELD_WITHOUT_ACCESS_HOURS = 1
#: Rows written per transaction.
PAGE = 1000
#: Keys HQ rewrites when it re-indexes a row without changing it. Left out of the content hash, so a
#: re-index alone is not a change; the stored row keeps the value it was written with.
_VOLATILE = ("indexed_on",)


def _stable(value: dict) -> dict:
    return {k: v for k, v in value.items() if k not in _VOLATILE} if isinstance(value, dict) else value


class _CchqFeed(MaintainedSlotFeed):
    needs_token = True
    #: Built with the reader's CommCare access too (``incremental.feed_for``): ``{"request", "token"}``.
    needs_cchq = True

    def __init__(self, data_source, access_token: str | None = None, cchq: dict | None = None):
        self.data_source = data_source
        self.access_token = access_token
        cchq = cchq or {}
        self.request = cchq.get("request")
        self.cchq_token = cchq.get("token")

    # -- to be given by each kind --------------------------------------------------------------

    def _resolve(self, opportunity_id: int) -> tuple[object, dict | None]:
        """A client and the target (``{"domain", ...}``) the whole fetch would read; target None: nothing to read."""
        raise NotImplementedError

    def _client(self, target: dict):
        from connect_labs.labs.integrations.commcare.api_client import CommCareDataAccess

        return CommCareDataAccess(self.request, target["domain"], cchq_access_token=self.cchq_token)

    def _iter(self, client, target: dict, since: str | None):
        raise NotImplementedError

    def _normalise(self, obj: dict, opportunity_id: int) -> dict:
        raise NotImplementedError

    def _row_id(self, obj: dict):
        raise NotImplementedError

    def _archived(self, obj: dict) -> bool:
        return False

    def _hash(self, visit: dict) -> str:
        stable = dict(visit)
        form_json = stable.get("form_json")
        if isinstance(form_json, dict):
            if isinstance(form_json.get("case"), dict):
                stable["form_json"] = {**form_json, "case": _stable(form_json["case"])}
            else:
                stable["form_json"] = _stable(form_json)
        return hashlib.sha256(json.dumps(stable, sort_keys=True, default=str).encode()).hexdigest()

    # -- catch_up ------------------------------------------------------------------------------

    def catch_up(self, opportunity_id: int, slot_id: int, state, report=None, deadline=None) -> int:
        """Bring the slot up to date with HQ: the delta, then the full check when it is due. Returns the rows read."""
        cursor = dict(state.source_cursor or {})
        now = timezone.now()
        source = self._source_identity()
        if cursor.get("source") not in (None, source):
            # The pipeline now reads another source (forms to cases, another form): nothing held is its.
            logger.info("[cchq feed] opp %s slot %s: source changed, starting over", opportunity_id, slot_id)
            self._empty(opportunity_id, slot_id, state)
            cursor = {}
        elif cursor.get("full_checked_at") and self._foreign_rows(opportunity_id, slot_id):
            # A whole fetch replaced the slot after the feed had filled it (one still finishing at the
            # switch): its rows would be read beside the feed's, so start over.
            logger.info("[cchq feed] opp %s slot %s: whole-fetch rows found, starting over", opportunity_id, slot_id)
            self._empty(opportunity_id, slot_id, state)
            cursor = {}
        cursor["source"] = source
        full_due = _due(cursor.get("full_checked_at"), timedelta(hours=FULL_CHECK_HOURS), now)
        if self.request is None and not self.cchq_token:
            # Headless with no CommCare token: what the whole fetch did, serve a recent copy, else refuse.
            if cursor.get("full_checked_at") and not _due(
                cursor.get("caught_up_at"), timedelta(hours=HELD_WITHOUT_ACCESS_HOURS), now
            ):
                logger.warning(
                    "[cchq feed] opp %s slot %s: no CommCare access, slot served as it is", opportunity_id, slot_id
                )
                return 0
            from connect_labs.labs.integrations.commcare.api_client import CCHQHeadlessError

            raise CCHQHeadlessError(
                "This pipeline reads CommCare HQ and no cchq_access_token was provided to bring it up to date. "
                "Authorize CommCare in the web app, then run it there."
            )
        if (
            cursor.get("full_checked_at")
            and not full_due
            and not _due(cursor.get("caught_up_at"), timedelta(minutes=MIN_GAP_MINUTES), now)
        ):
            return 0

        def say(message: str):
            if report:
                report(message, stage_name="raw")

        held = cursor.get("target")
        if held and not full_due:
            target, client = held, self._client(held)
        else:
            client, target = self._resolve(opportunity_id)
            if target is None:
                # The whole fetch returns no rows here, so the slot holds none either.
                logger.warning(
                    "[cchq feed] opp %s slot %s: nothing to read in HQ, slot emptied", opportunity_id, slot_id
                )
                self._empty(opportunity_id, slot_id, state)
                stamp = now.isoformat()
                self._write(
                    opportunity_id,
                    slot_id,
                    state,
                    [],
                    {"source": source, "full_checked_at": stamp, "caught_up_at": stamp},
                )
                return 0
            if held != target and (held or cursor.get("full_checked_at")):
                # Another domain, app or form: the rows held are not this source's any more.
                logger.info(
                    "[cchq feed] opp %s slot %s: target moved %s -> %s, starting over",
                    opportunity_id,
                    slot_id,
                    held,
                    target,
                )
                self._empty(opportunity_id, slot_id, state)
                cursor = {"source": source}
            cursor["target"] = target

        read = 0
        if not cursor.get("full_checked_at"):
            # The first whole read, resumed from its watermark if it stopped part way. Rows a whole fetch
            # wrote into this slot (before the switch, or one still finishing) go first: they would be read
            # beside the feed's own.
            self._drop_foreign(opportunity_id, slot_id, state)
            read += self._walk(
                client, opportunity_id, slot_id, state, cursor, self._since(cursor), None, say, deadline
            )
            if self._replaced_meanwhile(opportunity_id, slot_id, state):
                return read
            cursor["full_checked_at"] = cursor["caught_up_at"] = now.isoformat()
            self._write(opportunity_id, slot_id, state, [], dict(cursor))
            logger.info("[cchq feed] opp %s slot %s: first catch-up read %s rows", opportunity_id, slot_id, read)
            return read

        read += self._walk(client, opportunity_id, slot_id, state, cursor, self._since(cursor), None, say, deadline)
        if full_due:
            seen: set[str] = set()
            read += self._walk(client, opportunity_id, slot_id, state, cursor, None, seen, say, deadline)
            cursor["full_checked_at"] = now.isoformat()
            removed = self._remove_missing(opportunity_id, slot_id, state, seen, dict(cursor))
            logger.info("[cchq feed] opp %s slot %s: full check removed %s rows", opportunity_id, slot_id, removed)
        # Saved even when nothing changed: `updated_at` is when the slot was last caught up
        # (preview_build.feed_needs_refresh reads it).
        if self._replaced_meanwhile(opportunity_id, slot_id, state):
            return read
        cursor["caught_up_at"] = now.isoformat()
        self._write(opportunity_id, slot_id, state, [], dict(cursor))
        return read

    def _source_identity(self) -> str:
        """What this pipeline reads, as configured: a change to any of it makes the held rows another source's."""
        ds = self.data_source
        keys = ("type", "domain", "form_name", "app_id", "app_id_source", "xmlns", "case_type")
        given = {k: getattr(ds, k, None) for k in keys}
        return hashlib.sha256(json.dumps(given, sort_keys=True, default=str).encode()).hexdigest()[:16]

    @staticmethod
    def _foreign_rows(opportunity_id: int, slot_id: int) -> bool:
        return (
            RawVisitCache.objects.filter(opportunity_id=opportunity_id, pipeline_id=slot_id)
            .exclude(visit_count=MAINTAINED_LABEL)
            .exists()
        )

    def _replaced_meanwhile(self, opportunity_id: int, slot_id: int, state) -> bool:
        """A whole fetch that finished during this walk (it does not take the slot lock) left its rows here and
        reset the cursor in the database, which saving ours would undo: empty the slot instead, so the next
        read starts over. True when it did."""
        if not self._foreign_rows(opportunity_id, slot_id):
            return False
        logger.info(
            "[cchq feed] opp %s slot %s: a whole fetch landed during the walk, starting over", opportunity_id, slot_id
        )
        self._empty(opportunity_id, slot_id, state)
        return True

    @staticmethod
    def _since(cursor: dict) -> str | None:
        from connect_labs.hqdata.backends.hq_api import _hq_timestamp
        from connect_labs.hqdata.records import parse_ts

        mark = parse_ts(cursor.get("watermark"))
        return _hq_timestamp(mark - OVERLAP) if mark else None

    def _walk(self, client, opportunity_id, slot_id, state, cursor, since, seen, say, deadline) -> int:
        """Read HQ from ``since`` (everything when None) in pages: archived rows removed, the rest upserted,
        the watermark saved with each page so a stopped walk resumes after the last page written."""
        from connect_labs.hqdata.records import parse_ts

        read = skipped = 0
        page: list[dict] = []

        def flush():
            nonlocal page, skipped
            live, gone, mark = [], [], parse_ts(cursor.get("watermark"))
            for obj in page:
                stamp = parse_ts(obj.get("indexed_on"))
                if stamp and (mark is None or stamp > mark):
                    mark = stamp
                row_id = self._row_id(obj)
                if row_id in (None, ""):
                    skipped += 1
                    continue
                if self._archived(obj):
                    gone.append(str(row_id))
                    continue
                live.append(self._normalise(obj, opportunity_id))
                if seen is not None:
                    seen.add(str(row_id))
            # One row per id, the later copy (a row re-indexed mid-walk comes back): `_write` keys by id.
            live = list({str(v.get("id")): v for v in live}.values())
            if mark is not None:
                cursor["watermark"] = mark.isoformat()
            if gone:
                self._delete(opportunity_id, slot_id, state, gone)
            self._write(opportunity_id, slot_id, state, live, dict(cursor))
            page = []

        for obj in self._iter(client, cursor["target"], since):
            page.append(obj)
            read += 1
            if len(page) >= PAGE:
                flush()
                say(f"Loading changes from CommCare HQ: {read:,} read")
                check_deadline(deadline)
        if page:
            flush()
        if skipped:
            logger.warning(
                "[cchq feed] opp %s slot %s: skipped %s rows HQ sent with no id", opportunity_id, slot_id, skipped
            )
        return read

    def _delete(self, opportunity_id: int, slot_id: int, state, ids: list[str]) -> int:
        with transaction.atomic():
            removed, _ = RawVisitCache.objects.filter(
                opportunity_id=opportunity_id, pipeline_id=slot_id, visit_count=MAINTAINED_LABEL, visit_id__in=ids
            ).delete()
            if removed:
                state.generation += 1
                state.changed_through = next_stamp(state.changed_through)
                state.save(update_fields=["changed_through", "generation", "updated_at"])
        return removed

    def _empty(self, opportunity_id: int, slot_id: int, state) -> None:
        with transaction.atomic():
            removed, _ = RawVisitCache.objects.filter(opportunity_id=opportunity_id, pipeline_id=slot_id).delete()
            if removed:
                state.generation += 1
                state.changed_through = next_stamp(state.changed_through)
            state.source_cursor = {}
            state.save(update_fields=["source_cursor", "changed_through", "generation", "updated_at"])

    def _drop_foreign(self, opportunity_id: int, slot_id: int, state) -> int:
        with transaction.atomic():
            removed, _ = (
                RawVisitCache.objects.filter(opportunity_id=opportunity_id, pipeline_id=slot_id)
                .exclude(visit_count=MAINTAINED_LABEL)
                .delete()
            )
            if removed:
                state.generation += 1
                state.changed_through = next_stamp(state.changed_through)
                state.save(update_fields=["changed_through", "generation", "updated_at"])
        return removed


class CchqFormsFeed(_CchqFeed):
    """``cchq_forms`` with ``incremental``: one form namespace (and app) of the opportunity's HQ domain."""

    def _resolve(self, opportunity_id):
        from connect_labs.labs.analysis.backends.sql.cchq_fetcher import resolve_cchq_form_target

        return resolve_cchq_form_target(
            self.request, self.data_source, self.access_token, opportunity_id, cchq_access_token=self.cchq_token
        )

    def _iter(self, client, target, since):
        return client.iter_forms_since(
            since, xmlns=target["xmlns"], app_id=target.get("app_id") or None, include_archived=True
        )

    def _row_id(self, obj):
        return obj.get("id")

    def _archived(self, obj):
        return bool(obj.get("archived"))

    def _normalise(self, obj, opportunity_id):
        from connect_labs.labs.analysis.backends.sql.cchq_fetcher import normalize_cchq_form_to_visit_dict

        return normalize_cchq_form_to_visit_dict(obj, 0)


class CchqCasesFeed(_CchqFeed):
    """``cchq_cases`` with ``incremental``: one case type of the opportunity's HQ domain, open and closed."""

    def _resolve(self, opportunity_id):
        from connect_labs.labs.analysis.backends.sql.cchq_cases_fetcher import resolve_cchq_case_target

        return resolve_cchq_case_target(
            self.request, self.data_source, self.access_token, opportunity_id, cchq_access_token=self.cchq_token
        )

    def _iter(self, client, target, since):
        return client.iter_cases_since(since, case_type=target["case_type"])

    def _row_id(self, obj):
        return obj.get("case_id")

    def _normalise(self, obj, opportunity_id):
        from connect_labs.labs.analysis.backends.sql.cchq_cases_fetcher import normalize_cchq_case_to_visit_dict

        return normalize_cchq_case_to_visit_dict(obj, opportunity_id, 0)
