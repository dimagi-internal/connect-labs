"""A live run's preview, built on a worker and kept until its data changes.

The live (unsaved) run of a big report built its figures inside the web request on
every open: 342 s for MBW's Solina report with a warm cache, on a web task with one
vCPU that also serves everyone else, and the answer was kept for 120 s (1 Dec 2026).
The same build on a worker took about 50 s (history_rebuild, job 6840d808).

A report that opts in with `config.preview_on_worker` gets the other half of the
one-loading-path protocol (cache_warm.py) for its build as well as its fill:

    the endpoint  answers from a kept result when the data it was built from is still
                  the data in the cache; otherwise claims the build slot, queues
                  `build_preview_snapshot`, and answers 202 "building"
    the task      builds with the viewer's Connect token and no request (the path
                  history_rebuild and the MCP already use), and keeps the answer in
                  `PreviewResult`
    the client    asks again until the answer stops being 202 (the sandbox host does
                  this for every GET a render makes: sandbox/host.ts waitOutWarming)

Every other report is unchanged: without the flag the endpoint builds in the request,
exactly as before.

What the worker build cannot see, and the web build could: the viewer's session.
Two things read it. Opportunity names come from the viewer's Connect org data
(snapshot_builders.opportunity_labels); the endpoint captures them at queue time and
the task adds them to the payload's labels if the builder left them out. Supply
sources (`snapshot_inputs.supply`) need the request; a report that declares supply is
refused the worker path, so it keeps building in the request.

Shared answers (`config.preview_shared`, with `preview_on_worker`): one kept answer per run,
scope and data for every viewer, instead of one per viewer. Each viewer used to pay the
whole build (5-8 min for MBW's Solina report, 7 Dec 2026) and only their own earlier answer
could be shown while a new one built. A shared answer is kept without the two things the
build reads as the person who triggered it, and they are added for each reader when it is
served (`personalise`): the worker list (Connect's export with the reader's own token) and
opportunity names (the reader's org data). Everything else the build reads is shared by
opportunity already: the visit cache, the feed slot, CommCare HQ slots, stage caches. A
reader whose definition stamp could not be read in full keeps a per-viewer answer.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import logging
import time
import uuid
from contextlib import contextmanager
from datetime import timedelta
from typing import Any

from django.core.cache import cache
from django.db.models import Max
from django.utils import timezone

logger = logging.getLogger(__name__)

# How long a kept answer may be served at most. The key already changes when the data
# does; this only bounds how long an unused row lingers.
RESULT_HOURS = 24
FINGERPRINT_SECONDS = 30
#: How long the registry's and pipelines' contents are remembered for `definition_stamp`: an edit to
#: one of them reaches a kept answer within this long (the old in-request preview kept its answer 120 s).
DEFINITION_SECONDS = 60
# A report whose visits come through the change feed is brought up to date in the background
# once its feed was last caught up longer ago than this: as fresh as the hourly expiry of the
# shared visits slot, without anyone waiting on a download.
FRESH_MINUTES = 60
BUILD_MESSAGE = "Building the report's figures in the background."


def on_worker(definition) -> bool:
    """Whether this report builds its live preview on a worker (`config.preview_on_worker`).

    Resolved like `warm_cache_on_read`, and refused for a report whose snapshot reads
    supply sources: those load as the viewer and need the web request."""
    from connect_labs.workflow.templates import with_inherited_config_flags

    data = with_inherited_config_flags(
        getattr(definition, "data", None) or {}, getattr(definition, "template_type", None)
    )
    if not bool((data.get("config") or {}).get("preview_on_worker")):
        return False
    inputs = data.get("snapshot_inputs") or {}
    if isinstance(inputs, dict) and inputs.get("supply"):
        return False
    return True


def shared(definition) -> bool:
    """Whether this report's kept answer is shared by its viewers (`config.preview_shared`).

    Only on the worker path: the request-side build reads supply and names as the viewer
    and keeps its answer under the viewer's own key."""
    from connect_labs.workflow.templates import with_inherited_config_flags

    if not on_worker(definition):
        return False
    data = with_inherited_config_flags(
        getattr(definition, "data", None) or {}, getattr(definition, "template_type", None)
    )
    return bool((data.get("config") or {}).get("preview_shared"))


def _fingerprint_memo_key(ids, slots) -> str:
    key = "preview_fingerprint:" + ",".join(str(i) for i in ids)
    if slots is not None:
        key += ":slots:" + ",".join(str(s) for s in slots)
    return key


def _slot_list(slots) -> list[int] | None:
    return None if slots is None else sorted({int(s) for s in slots})


def data_fingerprint(opportunity_ids, slots=None) -> str:
    """What cached data a build over these opportunities would read, in 16 hex chars.

    Each raw slot read (Connect visits and each CommCare HQ source): its row-count label and
    when a row in it was last written. Every write to the raw cache stamps `changed_at`
    (cache.py store_raw_visits, store_raw_visits_batch, and the in-place feeds of
    incremental.py), so a re-download or a maintained update is a new fingerprint, and an
    expired slot drops out. A kept answer is therefore served exactly while the data it was
    built from is the data in the cache.

    `slots` (from `stamp_slots_and_whether_complete`) narrows it to the raw slots this report's
    build reads. Without them it is every slot of the opportunities: then a write by ANOTHER
    report on the same opportunity (MBW opp 765: the live report's hourly CommCare refetch) moved
    every report's key, and each kept answer went stale within the hour (read in code, 7 Dec 2026).

    Remembered for FINGERPRINT_SECONDS: a page polls every few seconds. With `slots` it is a
    few index lookups; without, an aggregate over every row of the opportunity's slots.
    """
    from django.core.cache import cache

    from connect_labs.labs.analysis.backends.sql.models import RawSlotState, RawVisitCache

    ids = sorted({int(o) for o in opportunity_ids or []})
    slots = _slot_list(slots)
    memo_key = _fingerprint_memo_key(ids, slots)
    try:
        known = cache.get(memo_key)
    except Exception:  # noqa: BLE001 -- the cache is an optimisation here
        known = None
    if known:
        return known
    # A feed's slot (incremental.py) also moves its state with every removal, which leaves no row.
    states = RawSlotState.objects.filter(opportunity_id__in=ids)
    if slots is not None:
        states = states.filter(slot_id__in=slots)
    kept = [
        [s["opportunity_id"], s["slot_id"], str(s["changed_through"]), s["generation"]]
        for s in states.values("opportunity_id", "slot_id", "changed_through", "generation").order_by(
            "opportunity_id", "slot_id"
        )
    ]
    if slots is not None:
        # Two index lookups per slot, never an aggregate over its rows. The GROUP BY this replaces read
        # every row of the opportunity's slots (~400k wide rows on MBW opp 765) and, per Labs'
        # pg_stat_statements on 9 Dec 2026, took 18 s on average and up to 109 s, on a page's poll.
        #  * the slot's highest row label, from the unique index (opportunity, pipeline, visit_count, id);
        #  * its newest stamped row, from raw_visit_slot_changed (opportunity, pipeline, changed_at, id),
        #    whose expiry stands for the slot's (a write gives all its rows one expiry, and every later
        #    write's rows are newer): an expired slot drops out, as before.
        # Every write stamps `changed_at`, a whole write labels all its rows with its count, and a
        # writer's unfinished rows carry a negative label below every finished one, so these say what
        # the aggregate said whenever a change lands.
        now = timezone.now()
        parts = []
        for opportunity_id in ids:
            for slot_id in slots:
                slot_rows = RawVisitCache.objects.filter(opportunity_id=opportunity_id, pipeline_id=slot_id)
                newest = (
                    slot_rows.filter(changed_at__isnull=False)
                    .order_by("-changed_at")
                    .values_list("changed_at", "expires_at")
                    .first()
                )
                if newest is None or newest[1] <= now:
                    continue
                label = slot_rows.order_by("-visit_count").values_list("visit_count", flat=True).first()
                parts.append([opportunity_id, slot_id, label, str(newest[0])])
    else:
        # Every slot of the opportunities (a builder whose reads are not all through its sources): which
        # slots exist is only known from the rows.
        rows = (
            RawVisitCache.objects.filter(opportunity_id__in=ids, expires_at__gt=timezone.now())
            .values("opportunity_id", "pipeline_id")
            .annotate(n=Max("visit_count"), changed=Max("changed_at"))
            .order_by("opportunity_id", "pipeline_id")
        )
        parts = [[r["opportunity_id"], r["pipeline_id"], r["n"], str(r["changed"])] for r in rows]
    covered = [ids] if slots is None else [ids, slots]
    found = hashlib.sha256(json.dumps([*covered, parts, kept], default=str).encode()).hexdigest()[:16]
    try:
        cache.set(memo_key, found, FINGERPRINT_SECONDS)
    except Exception:  # noqa: BLE001
        pass
    return found


def _digest(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()[:16]


#: The snapshot builders whose every raw read goes through the definition's own pipeline sources
#: (Layer 1 and registry lookups name a source alias; semantic/layer1.py), so the raw slots those
#: sources map to are all the raw data a build reads. A template hook may read anything: whole-opp.
SLOT_SCOPED_BUILDERS = ("semantic_snapshot",)

#: Source types whose rows sit under the opportunity itself, in the slot `raw_cache_slot` gives.
#: A Google Drive or CommCare-project source sits under another scope id (program, project):
#: a definition with one keeps the whole-opportunity fingerprint.
_OPPORTUNITY_SCOPED_TYPES = (
    "connect_csv",
    "connect_visits_feed",
    "cchq_forms",
    "cchq_cases",
    "ocs_sessions",
    "connect_export",
    "labs_audits",
)


def _slot_of(pipeline_id: int, record_data) -> int | None:
    """The raw slot a pipeline record's rows sit in under its opportunity, or None if unsure."""
    from connect_labs.labs.analysis.config import raw_cache_slot

    schema = (record_data or {}).get("schema") if isinstance(record_data, dict) else None
    source = (schema or {}).get("data_source") if isinstance(schema, dict) else None
    kind = (source or {}).get("type") if isinstance(source, dict) else None
    if kind not in _OPPORTUNITY_SCOPED_TYPES:
        return None
    return raw_cache_slot(int(pipeline_id), kind)


def _slot_scoped(definition) -> bool:
    data = getattr(definition, "data", None) or {}
    inputs = data.get("snapshot_inputs") if isinstance(data, dict) else None
    return isinstance(inputs, dict) and inputs.get("builder") in SLOT_SCOPED_BUILDERS


def _source_versions(request, definition, slots: dict | None = None) -> dict:
    """The contents of the registry and each pipeline this workflow's figures are computed from.

    With `slots`, also the raw slot each pipeline's rows sit in (`_slot_of`), by pipeline id."""
    from connect_labs.workflow.data_access import PipelineDataAccess, SemanticRegistryDataAccess

    out: dict[str, str | None] = {}
    sources = list(getattr(definition, "pipeline_sources", None) or [])
    if sources:
        pipes = PipelineDataAccess(request=request).use_sources(sources)
        try:
            for source in sources:
                pid = int(source["pipeline_id"])
                record = pipes.get_definition(pid)
                out[f"pipeline:{pid}"] = _digest(record.data) if record is not None else None
                if slots is not None:
                    slots[pid] = _slot_of(pid, record.data) if record is not None else None
        finally:
            if hasattr(pipes, "close"):
                pipes.close()
    binding = dict(getattr(definition, "registry_source", None) or {})
    if binding.get("registry_id"):
        home = {k: v for k, v in binding.items() if k not in ("registry_id", "source", "name")}
        registries = SemanticRegistryDataAccess(request=request)
        try:
            record = registries.get_registry(int(binding["registry_id"]), **home)
            out[f"registry:{binding['registry_id']}"] = _digest(record.data) if record is not None else None
        finally:
            if hasattr(registries, "close"):
                registries.close()
    return out


def _reader_memo(memo_key: str, request) -> str:
    return f"{memo_key}:reader:{getattr(getattr(request, 'user', None), 'pk', None)}"


def definition_stamp(request, definition) -> str:
    """What a build of this workflow would compute FROM, in 16 hex chars: the workflow definition
    (its pipeline list, registry binding and config) and the contents of that registry and those
    pipelines. Part of a kept answer's key, so an answer is never served for a definition it was not
    built from (found live on 4 Dec 2026: re-pointing a copy's `visits` pipeline kept serving the
    answer built from the old one).

    The definition is read on every request already, so an edit to it changes the stamp at once;
    the registry's and pipelines' contents are remembered for DEFINITION_SECONDS. If they cannot be
    read, the stamp falls back to the definition alone (logged), so a failed read never fails a page.
    """
    return stamp_and_whether_complete(request, definition)[0]


def stamp_and_whether_complete(request, definition) -> tuple[str, bool]:
    """`definition_stamp`, and whether it covers the registry and pipelines (False when their read
    failed and the stamp is the definition alone). A shared answer is kept only under a complete one:
    a reader who cannot read a source must not split everyone's key."""
    stamp, _slots, complete = stamp_slots_and_whether_complete(request, definition)
    return stamp, complete


def _memo_value(value) -> tuple[str, list[int] | None, list[int] | None] | None:
    if isinstance(value, dict) and value.get("stamp"):
        slots, feeds = value.get("slots"), value.get("feed_slots")
        return (
            value["stamp"],
            None if slots is None else [int(x) for x in slots],
            None if feeds is None else [int(x) for x in feeds],
        )
    return None


def stamp_slots_and_whether_complete(request, definition) -> tuple[str, list[int] | None, bool]:
    """`stamp_sources` without the feed slots."""
    stamp, slots, _feeds, complete = stamp_sources(request, definition)
    return stamp, slots, complete


def stamp_sources(request, definition) -> tuple[str, list[int] | None, list[int] | None, bool]:
    """`stamp_and_whether_complete`, plus the raw slots this report's build reads (`data_fingerprint`'s
    `slots`), read from the same pipeline records as the stamp so the two always agree. None means
    the whole opportunity: a builder whose reads are not all through its pipeline sources, a source
    kept under another scope (Drive, a CommCare project), or a record this reader could not read."""
    from django.core.cache import cache

    base = _digest(getattr(definition, "data", None) or {})
    # Its own key, not `preview_definition:`: a process still on the code before slots (a rolling
    # deploy) reads that key's value as a plain stamp, and must never be handed this one's dict.
    memo_key = f"preview_definition_slots:{getattr(definition, 'id', '')}:{base}"
    try:
        known = _memo_value(cache.get(memo_key))
    except Exception:  # noqa: BLE001 -- the cache is an optimisation here
        known = None
    if known:
        return known[0], known[1], known[2], True
    try:
        mine = _memo_value(cache.get(_reader_memo(memo_key, request)))
    except Exception:  # noqa: BLE001
        mine = None
    if mine:
        return mine[0], mine[1], mine[2], False
    by_pipeline: dict = {}
    try:
        versions = _source_versions(request, definition, slots=by_pipeline)
    except Exception:  # noqa: BLE001 -- see the docstring
        logger.warning(
            "preview: could not read the sources of definition %s", getattr(definition, "id", None), exc_info=True
        )
        return base, None, None, False
    stamp = _digest([base, versions])
    slots = None
    if _slot_scoped(definition) and by_pipeline and all(v is not None for v in by_pipeline.values()):
        slots = sorted({int(v) for v in by_pipeline.values()})
    # The raw slots of this report's own pipelines that are known, whatever its builder: what
    # `feed_needs_refresh` checks (a feed slot of another report would never be caught up by this fill).
    feed_slots = sorted({int(v) for v in by_pipeline.values() if v is not None})
    value = {"stamp": stamp, "slots": slots, "feed_slots": feed_slots}
    if any(v is None for v in versions.values()):
        # A source this reader cannot see (or one deleted): their stamp, remembered for them only.
        try:
            cache.set(
                _reader_memo(memo_key, request),
                {"stamp": stamp, "slots": None, "feed_slots": feed_slots},
                DEFINITION_SECONDS,
            )
        except Exception:  # noqa: BLE001
            pass
        return stamp, None, feed_slots, False
    try:
        cache.set(memo_key, value, DEFINITION_SECONDS)
    except Exception:  # noqa: BLE001
        pass
    return stamp, slots, feed_slots, True


def forget_fingerprint(opportunity_ids, slots=None) -> None:
    """Drop the memoised fingerprint, so the next read sees a write at once."""
    from django.core.cache import cache

    ids = sorted({int(o) for o in opportunity_ids or []})
    try:
        cache.delete(_fingerprint_memo_key(ids, _slot_list(slots)))
    except Exception:  # noqa: BLE001
        pass


def load(key: str) -> dict | None:
    """The kept answer under `key`, or None."""
    from connect_labs.workflow.models import PreviewResult

    row = PreviewResult.objects.filter(key=key, expires_at__gt=timezone.now()).only("body_gz").first()
    if row is None:
        return None
    try:
        return json.loads(gzip.decompress(bytes(row.body_gz)))
    except Exception:  # noqa: BLE001 -- an unreadable row is only a rebuild
        logger.warning("unreadable preview result %s", key, exc_info=True)
        return None


def load_latest(*, run_id: int, user_id: int | None, prefix: str) -> dict | None:
    """This viewer's newest kept answer for the run under `prefix` (the same run state, any data):
    what a reader is shown while the answer for the current data is built."""
    from connect_labs.workflow.models import PreviewResult

    row = (
        PreviewResult.objects.filter(
            run_id=int(run_id), user_id=user_id, key__startswith=prefix, expires_at__gt=timezone.now()
        )
        .order_by("-created_at")
        .only("body_gz")
        .first()
    )
    if row is None:
        return None
    try:
        return json.loads(gzip.decompress(bytes(row.body_gz)))
    except Exception:  # noqa: BLE001
        return None


def feed_needs_refresh(opportunity_ids, slots=None) -> bool:
    """Whether any of these opportunities has a change-feed slot last caught up more than FRESH_MINUTES ago.
    False when none has a feed slot: a report on the shared hourly slot refreshes by its expiry.

    The Connect visits feed's slot, and with `slots` (the raw slots this report reads) each of those kept
    by a feed too: a CommCare HQ feed (``cchq_feed``) never expires either, so this is what brings it up to
    date. Only this report's own slots: a stale slot of another report would ask for a refresh this
    report's fill never makes, on every read."""
    from connect_labs.labs.analysis.backends.sql.models import RawSlotState
    from connect_labs.labs.analysis.config import CONNECT_FEED_RAW_SLOT

    ids = [int(o) for o in opportunity_ids or []]
    slot_ids = {CONNECT_FEED_RAW_SLOT, *(int(s) for s in (slots or []))}
    stamps = list(
        RawSlotState.objects.filter(opportunity_id__in=ids, slot_id__in=slot_ids).values_list("updated_at", flat=True)
    )
    if not stamps:
        return False
    return min(stamps) < timezone.now() - timedelta(minutes=FRESH_MINUTES)


def store(
    key: str,
    *,
    run_id: int,
    user_id: int | None,
    body: dict,
    build_seconds: float = 0.0,
    shared_prefix: str | None = None,
) -> int:
    """Keep `body` under `key`, and drop this viewer's older answers for the run; for a shared answer
    (`shared_prefix`, stored with no user), the other shared answers under that prefix only (the run in
    this scope, any run state).

    Returns the stored (compressed) size in bytes."""
    from connect_labs.workflow.models import PreviewResult

    blob = gzip.compress(json.dumps(body, default=str).encode(), compresslevel=6)
    now = timezone.now()
    PreviewResult.objects.update_or_create(
        key=key,
        defaults={
            "run_id": int(run_id),
            "user_id": user_id,
            "body_gz": blob,
            "size_bytes": len(blob),
            "build_seconds": float(build_seconds),
            "expires_at": now + timedelta(hours=RESULT_HOURS),
        },
    )
    if shared_prefix is not None:
        PreviewResult.objects.filter(run_id=int(run_id), user_id__isnull=True, key__startswith=shared_prefix).exclude(
            key=key
        ).delete()
    else:
        PreviewResult.objects.filter(run_id=int(run_id), user_id=user_id).exclude(key=key).delete()
    PreviewResult.objects.filter(expires_at__lte=now).delete()
    return len(blob)


def _add_labels(payload: Any, labels: dict[str, str] | None) -> None:
    """Fill opportunity names the worker build could not read (no session), never
    overriding a name the builder did set."""
    if not labels or not isinstance(payload, dict):
        return
    state = payload.get("state") if isinstance(payload.get("state"), dict) else None
    snap = (state or {}).get("snapshot") if state else None
    for holder in (payload, snap):
        if isinstance(holder, dict) and isinstance(holder.get("opportunity_labels"), dict):
            for oid, name in labels.items():
                holder["opportunity_labels"].setdefault(str(oid), name)


def _fresh_token(user_id: int | None) -> str | None:
    """The viewer's stored Connect token, refreshed if it has expired; None to fall back
    to the session token the endpoint passed (a queued task may start minutes later)."""
    if not user_id:
        return None
    try:
        from django.contrib.auth import get_user_model

        from connect_labs.labs.connect_tokens import get_valid_access_token

        return get_valid_access_token(get_user_model().objects.get(pk=user_id))
    except Exception:  # noqa: BLE001 -- no stored token: use the session's
        logger.info("no stored Connect token for user %s; using the session token", user_id)
        return None


def personalise(body: dict, *, workers: list[dict] | None, labels: dict[str, str] | None) -> dict:
    """A shared answer as one reader sees it: the worker list (when the build captured one,
    `reader_workers`) replaced by the reader's own, and opportunity names the payload lacks filled from
    the reader's org data.
    The kept body itself is not changed."""
    snapshot = body.get("snapshot") if isinstance(body.get("snapshot"), dict) else None
    if snapshot is None:
        return body
    snapshot = dict(snapshot)
    if body.get("reader_workers") and workers is not None:
        snapshot["workers"] = list(workers)
    if isinstance(snapshot.get("opportunity_labels"), dict):
        snapshot["opportunity_labels"] = dict(snapshot["opportunity_labels"])
    state = snapshot.get("state")
    if isinstance(state, dict) and isinstance(state.get("snapshot"), dict):
        inner = dict(state["snapshot"])
        if isinstance(inner.get("opportunity_labels"), dict):
            inner["opportunity_labels"] = dict(inner["opportunity_labels"])
        snapshot["state"] = {**state, "snapshot": inner}
    _add_labels(snapshot, labels)
    return {**body, "snapshot": snapshot}


# A build that finds its cache missing or incomplete: the fill behind it is what makes it whole.
FILL_CODES = ("cache_miss", "cold_cache", "partial_cache")


def build_and_keep(access_token: str, *, heal: dict | None = None, **kwargs) -> dict:
    """The task's body (`_build_once`), and, when the build found its cache missing and `heal` is
    given, the fill it needs, queued now with the same build to follow it (`then_build`).

    Before this, a failed build only left `cache_miss` on its slot for the reader's next poll to act
    on, and the fill it queued did not build either: each step waited for someone to be looking.
    With nobody on the page the report stood still. Live, workflow 31300 (MBW, opp 765), 9 Dec 2026:
    a build missed `flw_limits` at 15:53:31, nobody opened the run until 17:46, and nothing ran in
    between (CloudWatch). `heal` is `{definition_id, owner_opportunity_id, scope, user_id}`, given by
    the endpoint only where it may fill on read. The build queued after the fill carries no `heal`,
    so a cache the fill cannot make whole costs one fill, never a loop."""
    done = _build_once(access_token, can_fill=bool(heal), **kwargs)
    if heal and done.get("code") in FILL_CODES:
        try:
            queued = fill_then_build(_fresh_token(heal.get("user_id")) or access_token, heal, kwargs)
        except Exception:  # noqa: BLE001 -- the reader's next poll still fills, as before
            logger.warning("could not queue the fill after run %s's build", kwargs.get("run_id"), exc_info=True)
            queued = False
        done = {**done, "fill_queued": queued}
    return done


def fill_then_build(access_token: str, heal: dict, build: dict) -> bool:
    """Queue the workflow's visit-cache fill with `build` (build_and_keep's kwargs) to follow it.
    False when a fill is already under way: that one's reader carries on from it, as before."""
    from connect_labs.workflow.tasks import warm_visit_cache
    from connect_labs.workflow.visit_cache import visit_warm_slot

    slot = visit_warm_slot(int(heal["definition_id"]))
    if slot.state():
        return False
    # `needed`: the build cannot be made without this fill, so its failure is the build's (`keep_fill_failure`).
    then_build = {**{k: v for k, v in build.items() if k != "claim"}, "needed": True}
    slot.queue_once(
        lambda claim: warm_visit_cache.delay(
            access_token,
            definition_id=int(heal["definition_id"]),
            owner_opportunity_id=int(heal["owner_opportunity_id"]),
            scope=heal["scope"],
            user_id=heal.get("user_id"),
            claim=claim,
            then_build=then_build,
        )
    )
    return True


def build_after_fill(access_token: str, build: dict) -> bool:
    """After a fill that ended cleanly, queue `build` unless an answer over the data now in the cache
    is already kept (a feed catch-up that brought nothing new). Never with `heal`: see build_and_keep."""
    from connect_labs.workflow.cache_warm import WarmSlot
    from connect_labs.workflow.tasks import build_preview_snapshot

    build = {k: v for k, v in build.items() if k not in ("claim", "heal", "needed")}
    prefix = build.get("answer_prefix")
    if prefix is not None:
        ids = build.get("opportunity_ids") or []
        forget_fingerprint(ids, build.get("slots"))
        if load(prefix + data_fingerprint(ids, build.get("slots"))) is not None:
            return False
    slot = WarmSlot(build["build_key"])
    slot.queue_once(
        lambda claim: build_preview_snapshot.delay(access_token, **{**build, "claim": claim}),
        run_id=build.get("run_id"),
        after_fill=True,
    )
    return True


#: How long a build that failed is not started again just because someone looks. Its data is the same, so
#: it would fail the same way, and one build may hold a worker for 14 minutes.
FAILURE_SECONDS = 30 * 60


#: Said for a build, or the fill it needs, whose process was killed each time (`WarmSlot.claim` refuses it then).
KILLED = (
    "The report could not be built: the Labs worker building it was restarted or ran out of memory, "
    "more than once in the last hour."
)
#: What Connect or CommCare HQ answers somebody whose sign-in ended, or who may not read the thing asked for.
_REFUSED_STATUSES = (401, 403, 404)


def belongs_to_viewer(exc: BaseException | None) -> bool:
    """Whether a build failed for who it ran as (an ended sign-in, no access), so another viewer's may work.

    An exception may say so itself with `refused_viewer`: one made from the text of another has no cause left
    to read it from. A `PermissionError` with an errno is the machine's, over a file, not a person's."""
    from connect_labs.labs.connect_tokens import ConnectReLoginRequired
    from connect_labs.labs.integrations.commcare.api_client import CCHQAuthError
    from connect_labs.labs.integrations.commcare.cchq_tokens import CCHQReLoginRequired

    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        if isinstance(exc, (ConnectReLoginRequired, CCHQReLoginRequired, CCHQAuthError)):
            return True
        if getattr(exc, "refused_viewer", False) or (isinstance(exc, PermissionError) and exc.errno is None):
            return True
        status = getattr(exc, "status_code", None) or getattr(getattr(exc, "response", None), "status_code", None)
        if status in _REFUSED_STATUSES:
            return True
        exc = exc.__cause__ or (None if exc.__suppress_context__ else exc.__context__)
    return False


def _failure_key(build_key: str, user_id: int | None = None) -> str:
    return f"{build_key}:failed" if user_id is None else f"{build_key}:failed:{user_id}"


def keep_failure(
    build_key: str,
    result_key: str,
    *,
    error: str,
    code: str,
    status: int = 502,
    user_id: int | None = None,
    replace: bool = True,
) -> dict:
    """Keep a failed build (or the fill it needed) for every later reader of the same data.

    `WarmSlot.take_outcome` hands an outcome to one reader and forgets it, so each look after that one
    queued the same doomed build again. This is kept beside the slot, under the `result_key` the build
    was for: new data or an edited run has another key and builds at once. `id` is what a reader's
    "Try again" names (`spend_failure`). The worker keeps it as it fails, so it is there however late the
    first reader looks, and before the slot is free for another build.

    `user_id`: the failure is this viewer's own (`belongs_to_viewer`), kept for nobody else. `replace` False:
    of two polls that find the same failure at once, the second answers with the first's."""
    now = timezone.now()
    until = now + timedelta(seconds=FAILURE_SECONDS)
    failure = {
        "id": uuid.uuid4().hex[:12],
        "result_key": result_key,
        "user_id": user_id,
        "code": code,
        "status": status,
        "reason": error[:700],
        "error": (
            f"{error[:700]} (Failed at {now:%H:%M} UTC. Opening the report does not start it again before "
            f"{until:%H:%M} UTC: press Try again to start it now.)"
        ),
    }
    key = _failure_key(build_key, user_id)
    if not replace and not cache.add(key, failure, FAILURE_SECONDS):
        there = cache.get(key)
        if isinstance(there, dict) and there.get("result_key") == result_key:
            return there
    cache.set(key, failure, FAILURE_SECONDS)
    return failure


def failure_for(build_key: str, result_key: str, *, user_id: int | None) -> dict | None:
    """The kept failure of the build for `result_key` that this viewer may be told: everybody's, or their own."""
    for key in (_failure_key(build_key), _failure_key(build_key, user_id)):
        failure = cache.get(key)
        if isinstance(failure, dict) and failure.get("result_key") == result_key:
            return failure
    return None


def spend_failure(build_key: str, failure: dict) -> bool:
    """Forget a kept failure, because a person asked to build again. True for the first to ask: a second one,
    however late, must not forget the failure of the build the first one started."""
    if not cache.add(f"{build_key}:spent:{failure['id']}", True, FAILURE_SECONDS):
        return False
    cache.delete(_failure_key(build_key, failure.get("user_id")))
    return True


def keep_fill_failure(build: dict, *, error: str, code: str | None, user_id: int | None) -> str:
    """Keep the failure of a fill that `build` (build_and_keep's kwargs) needed, for the data as it is now:
    the fill may have changed some of it before failing. Returns the build key it is kept under."""
    ids, slots = build.get("opportunity_ids") or [], build.get("slots")
    forget_fingerprint(ids, slots)
    keep_failure(
        build["build_key"],
        build["answer_prefix"] + data_fingerprint(ids, slots),
        error=fill_error(error, code),
        code="warm_failed",
        user_id=user_id,
    )
    return build["build_key"]


def fill_error(error: str, code: str | None) -> str:
    return KILLED if code == "fill_lost" else f"The report's data could not be loaded: {error}"


@contextmanager
def _keeping_its_failure(slot, outcome: dict, *, build_key: str, user_id: int | None, can_fill: bool):
    """Inside `WarmSlot.running`, so before it gives the slot up: keep the build's failure, unless a fill is
    what it needs next (`can_fill`) or the cache was simply empty, which is found before any work."""

    def keep(error: str, *, own: bool, code: str = "build_failed", status: int = 502) -> None:
        if outcome.get("result_key") and not slot.superseded():
            whose = user_id if own else None
            keep_failure(build_key, outcome["result_key"], error=error, code=code, status=status, user_id=whose)
            outcome["kept"] = True

    from connect_labs.workflow.cache_warm import failure_words

    try:
        yield
    except Exception as exc:
        keep(f"The report could not be built: {failure_words(exc)}", own=belongs_to_viewer(exc))
        raise
    error, code = outcome.get("error"), outcome.get("code")
    if not error:
        return
    if code not in FILL_CODES:
        keep(f"The report could not be built: {error}", own=bool(outcome.get("own")))
    elif outcome.get("after_fill"):
        # A cache still incomplete after its own fill is not one more fill away from whole.
        keep(f"The report's data was loaded and is still not complete: {error}", own=False, code="warm_failed")
    elif not can_fill and code != "cache_miss":
        keep(error, own=False, code=code, status=409)


def _build_once(
    access_token: str,
    *,
    run_id: int,
    scope: dict,
    build_key: str,
    result_key: str,
    user_id: int | None,
    claim: str | None,
    labels: dict[str, str] | None = None,
    answer_prefix: str | None = None,
    opportunity_ids: list[int] | None = None,
    shared_prefix: str | None = None,
    slots: list[int] | None = None,
    can_fill: bool = False,
) -> dict:
    """The task's body: build the run's preview with no request, and keep it.

    The outcome left on the build slot is what the endpoint answers the next poll with:
    `{"error": None, "stored": True}` after a kept answer, `{"code": "cache_miss"}` when
    the cache behind the build is missing (the endpoint then fills it), or an error. A failure is
    kept here, as it happens (`_keeping_its_failure`), and the outcome then says `kept`.

    With `shared_prefix` the answer is kept for every viewer of the run (no user, no names: those are
    added per reader by `personalise`); `user_id` is then only whose stored token builds it."""
    from connect_labs.workflow.cache_warm import WarmSlot, failure_words
    from connect_labs.workflow.data_access import WorkflowDataAccess
    from connect_labs.workflow.snapshot_runtime import SnapshotBuildError, build_snapshot_for_run, cache_state

    slot = WarmSlot(build_key, token=claim)
    if slot.superseded():
        return {"status": "superseded"}
    program_id = scope.get("program_id")
    opportunity_id = None if program_id else scope.get("opportunity_id")
    access_token = _fresh_token(user_id) or access_token
    data_access = WorkflowDataAccess(access_token=access_token, opportunity_id=opportunity_id, program_id=program_id)
    started = time.monotonic()
    try:
        with (
            slot.running() as outcome,
            _keeping_its_failure(slot, outcome, build_key=build_key, user_id=user_id, can_fill=can_fill),
        ):
            slot.report(BUILD_MESSAGE)
            if answer_prefix is not None:
                # The data this build reads is the data in the cache NOW, not when the reader asked:
                # a fill that finished moments ago left the reader's remembered fingerprint behind,
                # and an answer kept under it would never be found (live test, copy 31107, 4 Dec 2026).
                # The same slots the reader's key was taken over (`slots`), so the two keys agree.
                forget_fingerprint(opportunity_ids or [], slots)
                result_key = answer_prefix + data_fingerprint(opportunity_ids or [], slots)
            # What this build was for, so a failure is kept for this data only (`keep_failure`).
            outcome["result_key"] = result_key
            outcome["after_fill"] = bool((slot.state() or {}).get("after_fill"))
            run = data_access.get_run(run_id)
            if run is None:
                outcome["error"] = f"run {run_id} not found"
                outcome["own"] = True  # Connect says the same of a run this person may not read
                return {"status": "failed", "error": outcome["error"]}
            try:
                built = build_snapshot_for_run(data_access, run, program_id=program_id)
            except SnapshotBuildError as e:
                outcome["error"] = failure_words(e)
                outcome["code"] = e.code
                outcome["own"] = e.code == "definition_not_found" or belongs_to_viewer(e)
                return {"status": "failed", "code": e.code, "error": outcome["error"]}
            cache_report = cache_state(built["opportunity_ids"])
            if cache_report.get("cold_cache") or cache_report.get("partial_cache"):
                # Not kept: a partial answer is about to be made whole by the fill behind it.
                outcome["error"] = cache_report.get("cold_cache_hint") or "the cache is not complete"
                outcome["code"] = "cold_cache" if cache_report.get("cold_cache") else "partial_cache"
                return {"status": "failed", "code": outcome["code"]}
            payload = built["payload"]
            if shared_prefix is None:
                _add_labels(payload, labels)
            reader_workers = False
            if shared_prefix is not None and isinstance(payload, dict) and "workers" in payload:
                # Read with the builder's token: each reader gets their own (`personalise`). A list the
                # builder leaves empty on purpose (the semantic reports') stays empty and costs no call.
                reader_workers = bool(payload["workers"])
                payload["workers"] = []
            body = {
                "source": "preview",
                "snapshot": payload,
                "opportunity_id": built["opportunity_id"],
                "opportunity_ids": built["opportunity_ids"],
                "cache": cache_report,
            }
            if reader_workers:
                body["reader_workers"] = True
            seconds = time.monotonic() - started
            size = store(
                result_key,
                run_id=run_id,
                user_id=None if shared_prefix is not None else user_id,
                body=body,
                build_seconds=seconds,
                shared_prefix=shared_prefix,
            )
            outcome["stored"] = True
            outcome["build_seconds"] = round(seconds, 1)
            logger.info("preview run %s built on worker in %.1fs, kept %d bytes", run_id, seconds, size)
            return {"status": "stored", "build_seconds": round(seconds, 1), "size_bytes": size}
    finally:
        data_access.close()
