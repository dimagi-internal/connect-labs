"""Ensure a workflow's visit data is cached -- explicitly, one opportunity at a time.

A workflow's numbers come from two caches with DIFFERENT lifetimes:

  raw      `labs_raw_visit_cache`: one shared copy of the user_visits export per
           opportunity, plus one per pipeline for other sources (#1921). Semantic
           Layer 1 -- every indicator -- reads it directly.
  computed the visit / entity / FLW caches a pipeline answers from, built FROM raw.

Both expire (an hour in production) and a cleanup job deletes what has expired.
The computed cache can outlive the raw rows it was built from, and a pipeline
serves from it without touching raw. So "run the pipelines" -- the only warm-up
there was, whether by opening the run page or previewing a pipeline -- could
succeed in seconds while the raw rows the indicators need were already gone. The
figures then came back partial, or zero, with nothing failing: measured on
2026-09-11, 9 of 12 KMC opportunities had no raw rows while every pipeline
reported healthy, and a report read 1,681 cases for a cohort of 8,823.

This makes the state explicit and deterministic. For each opportunity in the
workflow's scope, for each pipeline it reads:

  raw       fetched through the backend's own path -- a cache hit if valid, a delta
            top-up if only new visits are missing, a full rebuild if expired -- then
            HELD for a bounded window.
  computed  the pipeline is run (recomputing from fresh raw only if its cache is
            gone), then held for the same window.

The hold is BOUNDED on purpose. Expiry is load-bearing: the periodic full re-read
is the only thing that picks up a visit's status changing on review (see
`_try_delta_refresh`). Holding long enough to finish a job is safe; holding
indefinitely would freeze statuses, so `hold_minutes` is capped (a hold may run up to
half of it, at most `cache.HOLD_SLACK_MAX`, past it, so that repeating it writes nothing).

Rolling, like the history rebuild: `limit` opportunities per call, a cursor back,
and one progress ping per opportunity. A cold 12-opportunity cohort is minutes of
download, which is not one request.
"""

from __future__ import annotations

import functools
import logging
from collections.abc import Callable
from datetime import timedelta
from typing import Any

from connect_labs.workflow.cache_warm import WarmSlot
from connect_labs.workflow.preview_build import belongs_to_viewer, keep_fill_failure

logger = logging.getLogger(__name__)

DEFAULT_HOLD_MINUTES = 90
MAX_HOLD_MINUTES = 180


class VisitCacheError(Exception):
    """The cache could not be ensured, with a stable code.

    codes: no_owner, no_definition, no_pipelines, no_opportunities, bad_hold, bad_limit
    """

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def workflow_pipeline_ids(definition) -> list[int]:
    """Every pipeline a workflow reads. Non-visits sources each have their own raw slot
    (#116); visits pipelines share the opportunity's one user_visits slot (#1921)."""
    out = []
    for source in (
        getattr(definition, "pipeline_sources", None) or (definition.data or {}).get("pipeline_sources") or []
    ):
        pid = source.get("pipeline_id") if isinstance(source, dict) else None
        if pid is not None and int(pid) not in out:
            out.append(int(pid))
    return out


def workflow_opportunity_ids(definition, owner_opportunity_id: int | None) -> list[int]:
    """The opportunities a workflow spans: its `opportunity_ids`, else its owner."""
    ids = getattr(definition, "opportunity_ids", None) or (definition.data or {}).get("opportunity_ids") or []
    ids = [int(o) for o in ids]
    if not ids and owner_opportunity_id is not None:
        ids = [int(owner_opportunity_id)]
    return ids


def warm_images(access_token: str | None, opportunity_id: int, hold_minutes: int) -> dict:
    """Fill the IMAGE slot for one opportunity, and hold it.

    Photos live in the opportunity's shared user_visits slot, but only once it
    has been filled WITH images; a pipeline's walk fills it without them, so
    warming a workflow's pipelines leaves every case's photos cold and the first
    click on each opportunity pays a full download with images. This warms that
    slot, with images, on request.
    """
    from connect_labs.labs.analysis.backends.sql.cache import SQLCacheManager
    from connect_labs.labs.analysis.pipeline import AnalysisPipeline

    analysis = AnalysisPipeline(access_token=access_token)
    rows = analysis.backend.fetch_raw_visits(
        opportunity_id=opportunity_id,
        access_token=access_token,
        expected_visit_count=analysis.expected_visits_for(opportunity_id),
        include_images=True,
        skip_form_json=True,
    )
    manager = SQLCacheManager(opportunity_id)
    manager.extend_raw_cache_ttl(hold_minutes)
    return {"visits": len(rows or []), "held_minutes": hold_minutes}


CCHQToken = str | Callable[[], str | None] | None


def current_cchq_token(token: CCHQToken) -> str | None:
    """The CommCare HQ token to use NOW: a provider is asked again, a string is used as is.

    A fill can outlive an HQ access token. Opp 765 (MBW) downloads its Connect visits for
    ~10 minutes before the first HQ pipeline runs; a token read once at the start had
    expired by then and HQ refused every HQ pipeline after it ("rejected the access
    probe"), while a second pass minutes later, with visits cached, worked. Headless HQ
    clients never refresh (api_client: no request), so the caller passes a provider and
    each HQ pipeline asks it for a current token (get_valid_cchq_access_token refreshes
    an expired one from the stored refresh_token).
    """
    if callable(token):
        try:
            return token()
        except Exception:  # noqa: BLE001 -- a failed refresh reads as no login, as cchq_token_or_none does
            logger.warning("could not get a current CommCare HQ token for the fill", exc_info=True)
            return None
    return token


def _default_slot(
    access_token: str | None, owner_scope: dict[str, Any], sources=None, *, cchq_access_token: CCHQToken = None
):
    """The production wiring: a cache manager, a raw fetch and a pipeline run per slot.

    `cchq_access_token` lets a headless caller (a schedule, an MCP tool) fetch the
    workflow's CommCare HQ pipelines (cchq_forms / cchq_cases); without it those slots
    fail with CCHQHeadlessError outside a browser session. It may be a provider
    (`current_cchq_token`): each pipeline run then asks it for a current token.
    """
    from connect_labs.labs.analysis.backends.sql.cache import SQLCacheManager
    from connect_labs.labs.analysis.pipeline import AnalysisPipeline
    from connect_labs.workflow.data_access import PipelineDataAccess

    analysis = AnalysisPipeline(access_token=access_token, cchq_access_token=current_cchq_token(cchq_access_token))
    configs: dict[int, Any] = {}

    def pipeline_config(pipeline_id: int):
        # A manager built without a config counts and holds the shared user_visits raw
        # slot (cache.py, #1921). For a pipeline on another source -- cchq_forms,
        # cchq_cases -- that is the WRONG slot: the held-cache check then sees Connect
        # rows and calls a missing CommCare HQ slot "held" (so a sync that carries the
        # HQ token is skipped), and the hold extends Connect rows while the HQ rows,
        # which registry lookups read, expire mid-rebuild. Resolving the pipeline's own
        # config gives each pipeline its own slot. Any failure keeps the old slot.
        if pipeline_id not in configs:
            configs[pipeline_id] = None
            pda = PipelineDataAccess(access_token=access_token, **owner_scope)
            pda.use_sources(sources)
            try:
                definition = pda.get_definition(pipeline_id)
                if definition is not None and definition.schema:
                    configs[pipeline_id] = pda._schema_to_config(definition.schema, pipeline_id)
            except Exception:  # noqa: BLE001 -- best effort; the old shared slot still works for visits
                logger.warning("could not resolve pipeline %s's cache slot; using the visits slot", pipeline_id)
            finally:
                pda.close()
        return configs[pipeline_id]

    def manager(opp: int, pipeline_id: int):
        config = pipeline_config(pipeline_id)
        mgr = SQLCacheManager(opp, config, pipeline_id=pipeline_id)
        # False when the pipeline's own slot could not be resolved: the manager then
        # reads the shared visits slot, which a sync can use but a "still held?" check
        # must not trust (extend_if_held).
        mgr.slot_resolved = config is not None
        return mgr

    raw_counts: dict[int, int] = {}

    def fetch_raw(opp: int, pipeline_id: int) -> int:
        # The backend's own path decides hit / delta / full rebuild; the return is
        # the slim visit list (storage is always full -- skip_form_json only trims
        # what comes back), so this costs a count, not 11,000 form payloads.
        #
        # Once per opportunity, however many pipelines the workflow reads:
        # fetch_raw_visits ignores `pipeline_id` when choosing the slot, so every call
        # re-reads the same export. A count here still materialises every row: on
        # 2026-11-03 opp 765 loaded 146,400 visits six times in one warm, 13-20s each
        # on a 1-vCPU task, five of them for pipelines that do not read that export.
        # That was the back half of a CPU page (#2810).
        if opp not in raw_counts:
            rows = analysis.backend.fetch_raw_visits(
                opportunity_id=opp,
                access_token=access_token,
                expected_visit_count=analysis.expected_visits_for(opp),
                pipeline_id=pipeline_id,
                skip_form_json=True,
            )
            raw_counts[opp] = len(rows or [])
        return raw_counts[opp]

    def run_pipeline(opp: int, pipeline_id: int) -> dict:
        # Pipelines are owned by the workflow's owner, so the definition is read in
        # THAT scope while the data runs for `opp` -- the same shape a multi-opp
        # workflow's own read has.
        # A referenced pipeline is read where it lives (its source's home_scope).
        # A provider goes through as it is: the HQ client asks it when the pipeline runs,
        # and again when a token expires partway through a long walk.
        pda = PipelineDataAccess(access_token=access_token, cchq_access_token=cchq_access_token, **owner_scope)
        pda.use_sources(sources)
        try:
            return pda.execute_pipeline(pipeline_id, opp)
        finally:
            pda.close()

    return manager, fetch_raw, run_pipeline


def _is_feed(mgr) -> bool:
    """Whether the pipeline's slot is kept up to date in place (a change feed), whose rows never expire."""
    from connect_labs.labs.analysis.backends.sql.incremental import maintains_in_place

    config = getattr(mgr, "config", None)
    try:
        return config is not None and maintains_in_place(config)
    except Exception:  # noqa: BLE001 -- an unresolvable config is read as the whole-fetch slot
        return False


def _feed_only(managers) -> bool:
    """True when some pipeline reads Connect visits through the feed and none reads the shared slot: a
    pipeline whose config could not be resolved counts as reading it (that is the slot it falls back to)."""
    from connect_labs.labs.analysis.config import CONNECT_FEED_SOURCE, USER_VISITS_SOURCE

    managers = list(managers)
    # Connect visits through their feed: a CommCare HQ feed alone says nothing about the visits slot.
    if not any(
        getattr(getattr(getattr(m, "config", None), "data_source", None), "type", None) == CONNECT_FEED_SOURCE
        for m in managers
    ):
        return False
    for m in managers:
        config = getattr(m, "config", None)
        if config is None or getattr(m, "slot_resolved", True) is False:
            return False
        if config.data_source.type == USER_VISITS_SOURCE:
            return False
    return True


class PipelineRunFailed(RuntimeError):
    """A pipeline's run ended in an error, which `execute_pipeline` returns as text. `refused_viewer`: it was
    who it ran as that was refused, so another person's run may work (`belongs_to_viewer` reads it)."""

    def __init__(self, message: str, *, refused_viewer: bool = False):
        super().__init__(message)
        self.refused_viewer = refused_viewer


def _raise_if_failed(pipeline_id: int, result: dict) -> None:
    metadata = result.get("metadata") or {}
    if metadata.get("error"):
        raise PipelineRunFailed(
            f"pipeline {pipeline_id} failed: {metadata['error']}",
            refused_viewer=bool(metadata.get("refused_viewer")),
        )


def ensure_visit_cache(
    data_access,
    definition_id: int,
    *,
    opportunity_id: int | None = None,
    program_id: int | None = None,
    start_at: int = 0,
    limit: int | None = None,
    hold_minutes: int = DEFAULT_HOLD_MINUTES,
    include_images: bool = False,
    progress: Callable | None = None,
    slot_factory: Callable | None = None,
    cchq_access_token: CCHQToken = None,
    on_stage: Callable[[str], None] | None = None,
) -> dict:
    """Make every (opportunity, pipeline) slot a workflow reads valid, and hold it.

    Returns `{opportunities: [...], done, next_start_at, hold_until}`. One entry per
    opportunity, naming what happened on each slot. A failure on one opportunity is
    reported, not raised, so one bad export cannot cost the other eleven -- and the
    report says which, so the caller knows exactly what is still missing.

    `on_stage` hears each step in words a viewer can read, finer than `progress`'s
    one tick per opportunity.
    """
    from django.utils import timezone

    def stage(message: str) -> None:
        if on_stage is not None:
            try:
                on_stage(message)
            except Exception:  # noqa: BLE001 -- telemetry must never fail the work
                logger.debug("on_stage callback raised; continuing", exc_info=True)

    if (opportunity_id is None) == (program_id is None):
        raise VisitCacheError("no_owner", "provide exactly one of opportunity_id / program_id")
    if not 1 <= int(hold_minutes) <= MAX_HOLD_MINUTES:
        raise VisitCacheError(
            "bad_hold",
            f"hold_minutes must be 1-{MAX_HOLD_MINUTES}: long enough to finish a job, never so long it "
            "freezes visit statuses (expiry is what re-reads them)",
        )
    if limit is not None and limit < 1:
        raise VisitCacheError("bad_limit", f"limit must be a positive number of opportunities; got {limit}")

    definition = data_access.get_definition(definition_id)
    if definition is None:
        raise VisitCacheError("no_definition", f"workflow definition {definition_id} not found")
    pipeline_ids = workflow_pipeline_ids(definition)
    if not pipeline_ids:
        raise VisitCacheError(
            "no_pipelines", f"workflow {definition_id} reads no pipelines, so there is nothing to cache"
        )
    opps = workflow_opportunity_ids(definition, opportunity_id)
    if not opps:
        raise VisitCacheError("no_opportunities", f"workflow {definition_id} spans no opportunities")

    owner_scope = {"program_id": program_id} if program_id is not None else {"opportunity_id": opportunity_id}
    factory = slot_factory or functools.partial(_default_slot, cchq_access_token=cchq_access_token)
    manager, fetch_raw, run_pipeline = factory(
        getattr(data_access, "access_token", None),
        owner_scope,
        getattr(definition, "pipeline_sources", None) or (definition.data or {}).get("pipeline_sources"),
    )

    batch = opps[start_at:] if limit is None else opps[start_at : start_at + limit]
    next_start = start_at + len(batch)
    report: dict = {
        "definition_id": definition_id,
        "pipelines": pipeline_ids,
        "total_opportunities": len(opps),
        "hold_minutes": int(hold_minutes),
        "hold_until": (timezone.now() + timedelta(minutes=int(hold_minutes))).isoformat(),
        "opportunities": [],
        "done": next_start >= len(opps),
        "next_start_at": None if next_start >= len(opps) else next_start,
    }

    for index, opp in enumerate(batch, start=1):
        if progress is not None:
            try:
                progress(index, len(batch), f"caching visits for opportunity {opp}")
            except Exception:  # noqa: BLE001 -- telemetry must never fail the work
                logger.debug("progress callback raised; continuing", exc_info=True)
        entry: dict = {"opportunity_id": opp, "slots": [], "ok": True, "error": None}
        if include_images:
            # The photo slot is separate from every pipeline slot; a case's photos
            # are only fast once it is warm.
            try:
                entry["images"] = warm_images(getattr(data_access, "access_token", None), opp, int(hold_minutes))
            except Exception as e:  # noqa: BLE001 -- one opportunity must not cost the rest
                logger.warning("image cache for opp %s failed", opp, exc_info=True)
                entry["images"] = {"error": str(e)}
                entry["ok"] = False
                entry["error"] = entry["error"] or f"images: {e}"
        where = f"opportunity {index} of {len(batch)}, " if len(batch) > 1 else ""
        # A workflow whose Connect visits come only through a change feed (`connect_visits_feed`) reads
        # nothing from the shared visits slot, so the whole download into it is skipped. Its feed pipeline
        # catches its own slot up when it runs below. Any other workflow fetches exactly as before.
        managers: dict = {}
        for pid in pipeline_ids:
            try:
                managers[pid] = manager(opp, pid)
            except Exception:  # noqa: BLE001 -- the loop below builds it again and reports the failure
                managers[pid] = None
        feed_only = None not in managers.values() and _feed_only(managers.values())
        for pipeline_index, pid in enumerate(pipeline_ids, start=1):
            slot: dict = {"pipeline_id": pid}
            try:
                mgr = managers[pid] if managers[pid] is not None else manager(opp, pid)
                if feed_only:
                    stage(
                        f"Loading visit data: {where}bringing data set {pipeline_index} of "
                        f"{len(pipeline_ids)} up to date."
                    )
                    result = run_pipeline(opp, pid) or {}
                    _raise_if_failed(pid, result)
                    slot["raw"] = "maintained" if _is_feed(mgr) else "filled by run"
                    slot["computed"] = "held" if (result.get("metadata") or {}).get("from_cache") else "recomputed"
                    slot["rows"] = len(result.get("rows") or [])
                    if not _is_feed(mgr):
                        mgr.extend_raw_cache_ttl(int(hold_minutes))
                    mgr.hold_computed_caches(int(hold_minutes))
                    entry["slots"].append(slot)
                    continue
                # Whole copies only (rows == label, cache.py whole_raw_visit_count): a
                # slot short of its label is neither "held" nor worth holding. The fetch
                # below rebuilds one, because has_valid_raw_cache refuses it.
                before = mgr.whole_raw_visit_count()
                stage(f"Loading visit data: {where}downloading visits.")
                slot["raw_visits"] = fetch_raw(opp, pid)
                after = mgr.whole_raw_visit_count()
                if not after and mgr.get_raw_visit_count():
                    raise RuntimeError(
                        f"raw cache for opportunity {opp} holds fewer visits than it claims; not holding it"
                    )
                slot["raw"] = "held" if before and before == after else "refreshed"
                mgr.extend_raw_cache_ttl(int(hold_minutes))
                # A slot on another source (CommCare HQ) is filled by the pipeline run
                # itself, not by the visits fetch above, so the hold just taken found
                # nothing to extend; hold it again once the run has filled it.
                filled_by_run = not after
                stage(f"Loading visit data: {where}preparing data set {pipeline_index} of {len(pipeline_ids)}.")
                result = run_pipeline(opp, pid) or {}
                _raise_if_failed(pid, result)
                slot["computed"] = "held" if (result.get("metadata") or {}).get("from_cache") else "recomputed"
                slot["rows"] = len(result.get("rows") or [])
                if filled_by_run:
                    mgr.extend_raw_cache_ttl(int(hold_minutes))
                mgr.hold_computed_caches(int(hold_minutes))
            except Exception as e:  # noqa: BLE001 -- one opportunity must not cost the rest
                logger.warning("visit cache for opp %s pipeline %s failed", opp, pid, exc_info=True)
                slot["error"] = str(e)
                if belongs_to_viewer(e):
                    slot["refused_viewer"] = True  # another person's fill may work
                entry["ok"] = False
                entry["error"] = entry["error"] or f"pipeline {pid}: {e}"
            entry["slots"].append(slot)
        report["opportunities"].append(entry)

    report["failed"] = [e["opportunity_id"] for e in report["opportunities"] if not e["ok"]]
    return report


def visit_warm_slot(definition_id: int, only: int | None = None, token: str | None = None) -> WarmSlot:
    """The one background fill of a workflow's visit cache, or of ONE of its opportunities."""
    return WarmSlot(f"visit_cache:warm:{int(definition_id)}:{int(only) if only is not None else 'all'}", token=token)


def _failed_for_want_of_cchq_login(report: dict, *, had_token: bool) -> bool:
    """Did any pipeline in this warm fail because the viewer's CommCare HQ login is not usable?

    Two ways: the fill ran with no token at all (the headless mark, only meaningful when
    it really had none), or HQ refused the token it had, or it had expired (the re-auth
    and expiry marks). Either way the next fill fails identically until they reconnect.
    """
    from connect_labs.labs.integrations.commcare.api_client import (
        CCHQ_EXPIRED_MARK,
        CCHQ_HEADLESS_MARK,
        CCHQ_REAUTH_MARK,
    )

    marks = (CCHQ_REAUTH_MARK, CCHQ_EXPIRED_MARK) + (() if had_token else (CCHQ_HEADLESS_MARK,))
    return any(
        mark in (slot.get("error") or "")
        for entry in report.get("opportunities") or []
        for slot in entry.get("slots") or []
        for mark in marks
    )


def warm_visit_cache_in_background(
    access_token: str | None,
    *,
    definition_id: int,
    owner_opportunity_id: int,
    scope: dict,
    only: int | None = None,
    user_id: int | None = None,
    claim: str | None = None,
    then_build: dict | None = None,
) -> dict:
    """Fill a workflow's visit cache for whoever is waiting on it. Celery-side.

    `then_build`: a live run's preview build (preview_build.py) to queue once this fill ends
    cleanly, so the report is rebuilt over the new data whether or not anyone is still polling.

    Runs as the viewer who first found it cold. Every viewer's own gates ran in the
    request that polls, before any answer: this fills a cache and returns nothing to
    anyone. It carries the viewer's CommCare HQ token too, which the request could not
    afford to use: a workflow's HQ pipelines are real walks, and here they cost no one.
    """
    from connect_labs.labs.integrations.commcare.cchq_tokens import cchq_token_or_none
    from connect_labs.workflow.data_access import WorkflowDataAccess

    slot = visit_warm_slot(definition_id, only, claim)
    if slot.superseded():
        return {"superseded": True}
    with slot.running() as outcome:
        data_access = None
        try:
            cchq_token = None
            if user_id is not None:
                from django.contrib.auth import get_user_model

                user = get_user_model().objects.filter(pk=user_id).first()
                cchq_token = cchq_token_or_none(user) if user is not None else None
            data_access = WorkflowDataAccess(access_token=access_token, **scope)
            window = {}
            if only is not None:
                # ensure_visit_cache walks the workflow's opportunities in order; a
                # window of one starting at `only` warms exactly that opportunity.
                definition = data_access.get_definition(definition_id)
                order = [int(o) for o in workflow_opportunity_ids(definition, int(owner_opportunity_id))]
                if int(only) not in order:
                    # The workflow changed while this waited its turn. Falling through
                    # with no window would download every opportunity it spans.
                    raise VisitCacheError("no_opportunities", f"opportunity {only} is not in this workflow")
                window = {"start_at": order.index(int(only)), "limit": 1}
            report = ensure_visit_cache(
                data_access,
                definition_id,
                opportunity_id=int(owner_opportunity_id),
                # A provider, so each HQ pipeline gets a token current when it runs, not
                # one read before a ~10 minute Connect download (current_cchq_token).
                # A refresh that fails falls back to the first token, so HQ refuses it with the
                # re-auth mark and the reader is told to reconnect, as before this provider.
                cchq_access_token=(lambda: cchq_token_or_none(user) or cchq_token) if cchq_token is not None else None,
                on_stage=slot.report,
                **window,
            )
            failed = report.get("failed") or []
            if failed:
                # Not necessarily the reader's problem: a CommCare pipeline can fail
                # while the visits the report reads landed. The reader's next build
                # decides; this is what it says if that build still finds nothing.
                logger.warning("warm left opportunities uncached for workflow %s: %s", definition_id, failed)
                first = next((e["error"] for e in report["opportunities"] if e.get("error")), None)
                outcome["error"] = first or f"opportunities {failed} could not be loaded"
                if _failed_for_want_of_cchq_login(report, had_token=cchq_token is not None):
                    # The viewer has no live CommCare HQ login, and this workflow reads HQ.
                    # Every fill will fail the same way until they reconnect, so say THAT
                    # (preview_snapshot_api answers `cchq_reconnect`), not "could not be
                    # loaded": on 2026-11-23 three people pressed Retry on run 29804 for an
                    # hour, each press a fresh fill that died on the same missing token.
                    # On 2026-11-24 it was a token HQ REJECTED ("rejected the access probe"):
                    # five more "could not be loaded" answers, each Retry a fill of up to 17
                    # minutes that died on the same refusal.
                    outcome["code"] = "cchq_reconnect"
                    outcome["user_id"] = user_id
                elif any(s.get("refused_viewer") for e in report["opportunities"] for s in e.get("slots") or []):
                    outcome["user_id"] = user_id
            if then_build and not failed:
                from connect_labs.workflow.preview_build import build_after_fill

                try:
                    # Inside the claim, so a poll sees this fill, then the build, never neither.
                    build_after_fill(access_token, then_build)
                except Exception:  # noqa: BLE001 -- the reader's next poll still builds, as before
                    logger.warning(
                        "could not queue the build after the fill of workflow %s", definition_id, exc_info=True
                    )
            return {"failed": failed}
        except Exception as exc:  # noqa: BLE001 -- the reader is polling; it must hear what happened
            logger.warning("visit cache warm failed for workflow %s", definition_id, exc_info=True)
            outcome["error"] = str(exc) or type(exc).__name__
            if belongs_to_viewer(exc):
                outcome["user_id"] = user_id
            return {"error": outcome["error"]}
        finally:
            # A lost sign-in is not kept: once they have reconnected, the next look has to load.
            if outcome["error"] and (then_build or {}).get("needed") and outcome.get("code") != "cchq_reconnect":
                try:
                    outcome["kept"] = keep_fill_failure(
                        then_build, error=outcome["error"], code=None, user_id=outcome.get("user_id")
                    )
                except Exception:  # noqa: BLE001 -- the reader's next poll keeps it, from the outcome
                    logger.warning("could not keep the failed fill of workflow %s", definition_id, exc_info=True)
            if data_access is not None:
                data_access.close()


def extend_if_held(
    data_access,
    definition_id: int,
    *,
    opportunity_id: int | None = None,
    program_id: int | None = None,
    hold_minutes: int = DEFAULT_HOLD_MINUTES,
    slot_factory: Callable | None = None,
) -> dict | None:
    """Extend every slot's hold WITHOUT syncing, when every slot is still held.

    A history rebuild walks dozens of periods in batches, and every batch must read
    the SAME cache: one sync per run, not one per batch. `ensure_visit_cache` syncs
    each (opportunity, pipeline) slot through the backend and re-runs its pipeline --
    right for the first batch, pure waste (and a moving target) for every later one.
    This is the later batches' check: count each slot's unexpired raw rows (a database
    read, no fetch, no Connect call) and, if every slot still has them, extend the raw
    and computed holds and return a report. Any slot that has lapsed returns None, and
    the caller syncs exactly as before -- so a hold that expires mid-run can never let
    a batch grade a partial cohort.
    """
    from django.utils import timezone

    if (opportunity_id is None) == (program_id is None):
        return None
    definition = data_access.get_definition(definition_id)
    if definition is None:
        return None
    pipeline_ids = workflow_pipeline_ids(definition)
    opps = workflow_opportunity_ids(definition, opportunity_id)
    if not pipeline_ids or not opps:
        return None
    owner_scope = {"program_id": program_id} if program_id is not None else {"opportunity_id": opportunity_id}
    manager, _fetch_raw, _run_pipeline = (slot_factory or _default_slot)(
        getattr(data_access, "access_token", None),
        owner_scope,
        getattr(definition, "pipeline_sources", None) or (definition.data or {}).get("pipeline_sources"),
    )
    try:
        managers = []
        for opp in opps:
            for pid in pipeline_ids:
                mgr = manager(opp, pid)
                # A slot that could not be resolved to the pipeline's own source is not
                # known to be held (its count would be the shared visits slot's): sync.
                # Nor is a slot short of its own label (cache.py whole_raw_visit_count).
                if not getattr(mgr, "slot_resolved", True) or not mgr.whole_raw_visit_count():
                    return None
                managers.append(mgr)
        for mgr in managers:
            mgr.extend_raw_cache_ttl(int(hold_minutes))
            mgr.hold_computed_caches(int(hold_minutes))
    except Exception:  # noqa: BLE001 -- this only ever SKIPS work; any doubt means sync as before
        logger.warning("held-cache check for workflow %s failed; syncing instead", definition_id, exc_info=True)
        return None
    return {
        "definition_id": definition_id,
        "held": True,
        "slots": len(managers),
        "hold_minutes": int(hold_minutes),
        "hold_until": (timezone.now() + timedelta(minutes=int(hold_minutes))).isoformat(),
        "failed": [],
    }
