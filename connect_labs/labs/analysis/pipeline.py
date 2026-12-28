"""
Analysis pipeline - the single entry point for all analysis data access.

Usage Patterns:
--------------

Raw data access (replaces api_cache.py):
    pipeline = AnalysisPipeline(request)
    visits = pipeline.fetch_raw_visits(opportunity_id=814)
    visits_slim = pipeline.fetch_raw_visits(opportunity_id=814, skip_form_json=True)

Web Views (SSE Streaming):
    # Use stream_analysis() - it's fast when cached, shows progress when not
    pipeline = AnalysisPipeline(request)
    for event_type, data in pipeline.stream_analysis(config):
        if event_type == EVENT_STATUS:
            yield sse_event(data["message"])
        elif event_type == EVENT_RESULT:
            return data

Non-Web Contexts (Synchronous):
    # Use stream_analysis_ignore_events() for tests, scripts, enrichment
    pipeline = AnalysisPipeline(request)
    result = pipeline.stream_analysis_ignore_events(config)

Note: stream_analysis() is ALWAYS fast when data is cached (typically <1s),
      so web views don't need to check cache existence beforehand.

Uses PostgreSQL table caching with SQL computation (SQLBackend).
"""

import logging
import time
from collections.abc import Generator
from datetime import datetime
from typing import Any

import sentry_sdk
from django.conf import settings
from django.http import HttpRequest
from django.utils import timezone

from connect_labs.labs.analysis.backends.sql.incremental import (
    drop_switched_off_feed,
    maintains_in_place,
    switched_off_feed_holds,
)
from connect_labs.labs.analysis.config import USER_VISITS_SOURCE, AnalysisPipelineConfig, CacheStage
from connect_labs.labs.analysis.models import EntityAnalysisResult, FLWAnalysisResult, VisitAnalysisResult

logger = logging.getLogger(__name__)

# Event type constants
EVENT_STATUS = "status"
EVENT_DOWNLOAD = "download"
EVENT_RESULT = "result"
EVENT_ERROR = "error"

#: The table holding each stage's finished rows, as CacheConcurrencyError names it.
STAGE_CACHE_TABLES = {
    CacheStage.VISIT_LEVEL: "labs_computed_visit_cache",
    CacheStage.ENTITY: "labs_computed_entity_cache",
    CacheStage.AGGREGATED: "labs_computed_flw_cache",
}


class AnalysisPipelineError(RuntimeError):
    """A run that ended in EVENT_ERROR. The run has already logged what went wrong, at the
    level it deserves, so a caller that only turns this into an answer must not log it as
    an error again: every cause would then be reported twice, the second time as this."""


# A reader that loses the race to fill a gdrive raw slot waits this long for the
# winner's rows before reading Drive itself (bounded, failing open into a read, like
# backend.FORCED_REFRESH_PEER_WAIT_SECONDS). The measured worst case is ~4 minutes:
# a 173k-row folder's 2m08s fetch plus 1m45s store.
GDRIVE_PEER_WAIT_SECONDS = 360
GDRIVE_PEER_POLL_SECONDS = 2


def get_backend():
    """Get the SQL backend instance (lazy import to avoid AppRegistryNotReady)."""
    from connect_labs.labs.analysis.backends.sql.backend import SQLBackend

    return SQLBackend()


class AnalysisPipeline:
    """
    Single entry point for all analysis data access.

    Facade that hides backend implementation details from callers.
    Use this instead of importing from api_cache.py or backends directly.
    """

    def __init__(
        self,
        request: HttpRequest | None = None,
        *,
        access_token: str | None = None,
        cchq_access_token: str | None = None,
        local_only_user=None,
    ):
        """
        Initialize pipeline with request context or explicit access_token.

        Args:
            request: HttpRequest with labs_oauth and labs_context (web path)
            access_token: OAuth token for Connect APIs (MCP/non-request path).
                          Mutually exclusive with deriving the token from request.
            cchq_access_token: CommCare HQ OAuth token for cchq_forms/cchq_cases
                          data sources (MCP/celery/non-request path), obtained via
                          get_valid_cchq_access_token(user). Mutually exclusive
                          with deriving the token from the request's session.

        local_only_user: a person reading a CommCare project's own data (``hq_store``)
            with no Connect token at all. The pipeline then reads nothing from Connect and
            refuses any other data source; the project gate is checked against this person.

        Either ``request`` (with a valid labs_oauth session) or ``access_token``
        must be provided, unless ``local_only_user`` is.  When both are given, ``access_token`` takes precedence.
        Same precedence for ``cchq_access_token`` vs. the request's session.
        """
        self.request = request
        self.backend = get_backend()
        # The labs backend, kept so `_select_backend` can swap `self.backend` per config and back.
        self._base_backend = self.backend
        self.backend_name = "sql"

        # Resolve access token: explicit kwarg wins, otherwise extract from session
        if access_token is None and request is not None:
            access_token = request.session.get("labs_oauth", {}).get("access_token")

        self.local_only_user = local_only_user
        if not access_token and local_only_user is None:
            raise ValueError(
                "AnalysisPipeline requires either a request with labs_oauth session or access_token kwarg"
            )

        self.access_token = access_token

        # CCHQ OAuth token (for cchq_forms/cchq_cases data sources): only headless
        # callers pass one (e.g. a scheduled celery task using a durable,
        # DB-persisted UserCCHQToken via get_valid_cchq_access_token). The web path
        # leaves it None so the fetchers' CommCareDataAccess reads the token from
        # the request and can refresh it. Copying the session's access_token here
        # used to put CommCareDataAccess in headless mode, which never refreshes:
        # 15 minutes after an authorize, every live pull failed the access probe.
        self.cchq_access_token = cchq_access_token
        # A headless caller sets this once it has looked for the person's CommCare HQ login. A run
        # that then has none is theirs to fix (connect HQ), not a caller that forgot the token.
        self.cchq_login_checked = False
        self.labs_context = getattr(request, "labs_context", {}) if request is not None else {}

    @property
    def opportunity_id(self) -> int | None:
        """Get opportunity ID from labs context."""
        return self.labs_context.get("opportunity_id")

    @property
    def visit_count(self) -> int:
        """Get expected visit count from labs context.

        NOTE: this is the count of the opportunity in the REQUEST's context — the
        workflow's primary opp. Use :meth:`expected_visits_for` when acting on a
        specific opportunity; a multi-opp workflow runs against many.
        """
        opportunity = self.labs_context.get("opportunity", {})
        return opportunity.get("visit_count", 0)

    def expected_visits_for(self, opp_id: int) -> int:
        """Expected visit count for ``opp_id``, or 0 when it cannot be known.

        A multi-opp workflow executes this pipeline against every opportunity in
        its set, but ``visit_count`` only ever describes the primary one. Applying
        the primary's count to a different opportunity is not a harmless
        approximation — it is used to validate cached results, so every opp
        SMALLER than the primary fails ``visit_count >= expected`` forever and
        re-downloads its entire dataset on every page view.

        Measured on an 11-opp KMC workflow (primary = 2,491 visits): the 4 opps at
        or above that count hit cache 8/8; the 7 below it missed 14/14; the page
        spent ~49s almost entirely re-fetching. It also produced the tell-tale
        "Fetching visits: 11,604 / 2,491 rows (465%)" progress line.

        0 means "unknown" — callers fall back to the TTL for staleness, exactly as
        they already do for cchq / ocs / filtered configs.
        """
        return self.visit_count if opp_id == self.opportunity_id else 0

    def force_refresh_since(self) -> datetime:
        """When this request first forced a raw read -- the floor a forced read's reuse is measured from.

        Kept on the REQUEST, not the pipeline, because the runner's stream builds a
        fresh ``AnalysisPipeline`` per pipeline while forwarding ?refresh=1 to all of
        them. Every one of them must measure from the same moment, or each would
        find its predecessors' walks "too old" and repeat them (#1926). A caller
        with no request gets the floor for this pipeline instance.
        """
        holder = self.request if self.request is not None else self
        since = getattr(holder, "_labs_force_refresh_since", None)
        if since is None:
            since = timezone.now()
            holder._labs_force_refresh_since = since
        return since

    @property
    def cache_tolerance_pct(self) -> int:
        """Cache tolerance percentage. Accept cache if it has >= N% of expected visits.

        Reads from ?tolerance= query param first, then PIPELINE_CACHE_TOLERANCE_PCT
        setting (default 100 for production).
        """
        if self.request is not None and hasattr(self.request, "GET"):
            param = self.request.GET.get("tolerance")
            if param is not None:
                try:
                    val = int(param)
                    if 1 <= val <= 100:
                        return val
                except (ValueError, TypeError):
                    pass
        return getattr(settings, "PIPELINE_CACHE_TOLERANCE_PCT", 100)

    # -------------------------------------------------------------------------
    # Raw Data Access (replaces api_cache.py)
    # -------------------------------------------------------------------------

    #: The largest opportunity a page may read whole just to label the visits it shows.
    DISPLAY_FETCH_MAX_VISITS = 20_000

    def visits_for_display(self, opportunity_id: int, visit_ids: set[int], skip_form_json: bool = False) -> list[dict]:
        """These visits, from the stored copy even when it is out of date. For labelling visits a page already holds.

        ``fetch_raw_visits`` serves a copy only while it is unexpired and reaches Connect's visit count, so on a
        busy opportunity an audit page of 11 photos waited for, or did, a re-read of 154,000 visits, and timed out.
        With no copy stored, a small opportunity is still read; a large one (or one of unknown size) gets no
        labels this time rather than a page that never opens. ``?refresh=1`` still fetches.
        """
        if self.request is None or self.request.GET.get("refresh") != "1":
            stored = self.backend.stored_visits_by_id(opportunity_id, visit_ids, skip_form_json)
            if stored is not None:
                return stored
            if not 0 < (self.expected_visits_for(opportunity_id) or 0) <= self.DISPLAY_FETCH_MAX_VISITS:
                logger.info("[Display] opp %s has no stored visits and is too large to read here", opportunity_id)
                return []
        return self.fetch_raw_visits(
            opportunity_id=opportunity_id, filter_visit_ids=visit_ids, skip_form_json=skip_form_json
        )

    def fetch_raw_visits(
        self,
        opportunity_id: int | None = None,
        skip_form_json: bool = False,
        filter_visit_ids: set[int] | None = None,
        force_refresh: bool = False,
        include_images: bool = False,
    ) -> list[dict]:
        """
        Fetch raw visit data. Backend handles caching internally.

        Args:
            opportunity_id: Opportunity ID (defaults to labs_context)
            skip_form_json: If True, exclude form_json (slim mode for audit selection)
            filter_visit_ids: If provided, only return visits with these IDs
            force_refresh: If True, bypass cache and fetch fresh data

        Returns:
            List of visit dicts

        Examples:
            # Full visits with form_json
            visits = pipeline.fetch_raw_visits()

            # Slim mode (no form_json) for audit selection
            visits = pipeline.fetch_raw_visits(skip_form_json=True)

            # Specific visits with form_json for audit extraction
            visits = pipeline.fetch_raw_visits(filter_visit_ids={1, 2, 3})
        """
        opp_id = opportunity_id or self.opportunity_id
        if not opp_id:
            raise ValueError("No opportunity_id provided and none in labs_context")

        # Check URL param for force refresh
        if self.request is not None and self.request.GET.get("refresh") == "1":
            force_refresh = True
        accept_low_count = self.request is not None and self.request.GET.get("accept_low_count") == "1"

        result = self.backend.fetch_raw_visits(
            opportunity_id=opp_id,
            access_token=self.access_token,
            expected_visit_count=self.expected_visits_for(opp_id),
            force_refresh=force_refresh,
            skip_form_json=skip_form_json,
            filter_visit_ids=filter_visit_ids,
            include_images=include_images,
            user=getattr(self.request, "user", None),
            accept_low_count=accept_low_count,
            force_refresh_since=self.force_refresh_since() if force_refresh else None,
        )
        self._raw_fetch_anomaly = getattr(self.backend, "last_raw_fetch_anomaly", None)
        return result

    def has_valid_raw_cache(self, opportunity_id: int | None = None) -> bool:
        """Check if valid raw cache exists for the opportunity."""
        opp_id = opportunity_id or self.opportunity_id
        if not opp_id:
            return False
        return self.backend.has_valid_raw_cache(
            opp_id, self.expected_visits_for(opp_id), tolerance_pct=self.cache_tolerance_pct
        )

    def has_valid_processed_cache(self, config: AnalysisPipelineConfig, opportunity_id: int | None = None) -> bool:
        """
        Check if valid processed/computed cache exists for the config.

        This is the correct check for views that want to decide whether to
        trigger SSE loading vs render from cache. Unlike has_valid_raw_cache(),
        this checks the appropriate processed cache level based on config.terminal_stage.

        Args:
            config: Analysis configuration (determines which cache level to check)
            opportunity_id: Opportunity ID (defaults to labs_context)

        Returns:
            True if processed cache exists and is valid, False otherwise
        """
        opp_id = opportunity_id or self.opportunity_id
        if not opp_id:
            return False

        tolerance = self.cache_tolerance_pct
        terminal_stage = config.terminal_stage
        if terminal_stage == CacheStage.AGGREGATED:
            return (
                self.backend.get_cached_flw_result(opp_id, config, self.visit_count, tolerance_pct=tolerance)
                is not None
            )
        elif terminal_stage == CacheStage.ENTITY:
            return (
                self.backend.get_cached_entity_result(opp_id, config, self.visit_count, tolerance_pct=tolerance)
                is not None
            )
        else:
            return (
                self.backend.get_cached_visit_result(opp_id, config, self.visit_count, tolerance_pct=tolerance)
                is not None
            )

    def filter_visits_for_audit(
        self,
        opportunity_id: int | None = None,
        usernames: list[str] | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        last_n_per_user: int | None = None,
        last_n_total: int | None = None,
        sample_percentage: int = 100,
        deliver_unit_types: list[str] | None = None,
        visit_statuses: list[str] | None = None,
        days_of_week: list[int] | None = None,
        return_visit_data: bool = False,
    ) -> list[int] | tuple[list[int], list[dict]]:
        """
        Filter visits based on audit criteria.

        Delegates to SQL backend which uses database queries with indexes
        and window functions for optimal performance.

        Args:
            opportunity_id: Opportunity ID (defaults to labs_context)
            usernames: Filter to specific FLW usernames (None = all)
            start_date: Filter visits on or after this date (ISO format)
            end_date: Filter visits on or before this date (ISO format)
            last_n_per_user: Take only last N visits per user
            last_n_total: Take only last N visits total
            sample_percentage: Random sample percentage (1-100)
            deliver_unit_types: Filter to specific deliver unit type(s), derived from
                form.@name (None = all) — Connect never exposes a deliver-unit name,
                only the numeric FK id, so the form's own display name is used instead.
            visit_statuses: Filter to specific visit status(es) (None = all)
            days_of_week: Restrict to visits on these ISO weekdays (1=Monday..7=Sunday);
                None/empty = all days. Only meaningful alongside a date_range filter.
            return_visit_data: If True, also return filtered visit dicts (slim, no form_json)

        Returns:
            List of visit IDs, or (visit_ids, visit_dicts) if return_visit_data=True
        """
        opp_id = opportunity_id or self.opportunity_id
        if not opp_id:
            return ([], []) if return_visit_data else []

        return self.backend.filter_visits_for_audit(
            opportunity_id=opp_id,
            access_token=self.access_token,
            expected_visit_count=self.expected_visits_for(opp_id),
            usernames=usernames,
            start_date=start_date,
            end_date=end_date,
            last_n_per_user=last_n_per_user,
            last_n_total=last_n_total,
            sample_percentage=sample_percentage,
            deliver_unit_types=deliver_unit_types,
            visit_statuses=visit_statuses,
            days_of_week=days_of_week,
            return_visit_data=return_visit_data,
        )

    def get_deliver_unit_types_for_opportunity(self, opportunity_id: int | None = None) -> list[str]:
        """
        Get distinct deliver unit types (form.@name) seen in an opportunity's cached raw visits.

        Args:
            opportunity_id: Opportunity ID (defaults to labs_context)

        Returns:
            List of deliver unit type names.
        """
        opp_id = opportunity_id or self.opportunity_id
        if not opp_id:
            return []

        return self.backend.get_deliver_unit_types_for_opportunity(
            opportunity_id=opp_id,
            access_token=self.access_token,
            expected_visit_count=self.expected_visits_for(opp_id),
        )

    # -------------------------------------------------------------------------
    # Analysis
    # -------------------------------------------------------------------------

    def stream_analysis_ignore_events(
        self,
        config: AnalysisPipelineConfig,
        opportunity_id: int | None = None,
        force_refresh: bool = False,
    ) -> FLWAnalysisResult | VisitAnalysisResult | EntityAnalysisResult:
        """
        Run analysis synchronously, ignoring progress events.

        Convenience wrapper around stream_analysis() for non-web contexts
        (tests, scripts, enrichment) that don't need progress updates.

        For web views, use stream_analysis() directly to provide real-time
        progress feedback via SSE.

        Args:
            config: Analysis configuration
            opportunity_id: Opportunity ID (defaults to labs_context)
            force_refresh: Bypass the processed-result cache. A `request=None`
                (headless) pipeline has no `?refresh=1` query string to derive
                this from, so a caller that genuinely needs a guaranteed-fresh
                read (e.g. one whose `expected_count` validation is otherwise
                too lenient to catch a stale cache row) must pass this
                explicitly.

        Returns:
            FLWAnalysisResult or VisitAnalysisResult based on config.terminal_stage
        """
        for event_type, data in self.stream_analysis(config, opportunity_id, force_refresh=force_refresh):
            if event_type == EVENT_RESULT:
                return data
            elif event_type == EVENT_ERROR:
                raise AnalysisPipelineError(
                    f"Analysis pipeline failed: {data.get('message', 'Unknown error')}"
                ) from data.get("exception")

        raise RuntimeError("Analysis pipeline completed without returning a result")

    @staticmethod
    def data_scope(config: AnalysisPipelineConfig, opp_id: int | None) -> int | None:
        """The cache `opportunity_id` this config's rows live under.

        ``opp_id`` for every source except a PROGRAM-scoped Google Drive source,
        whose rows belong to the program and are read once for it, under
        ``gdrive_fetcher.program_cache_scope`` -- whichever opportunity (if any) the
        caller asked for. An Open Chat Studio participants source is always a
        program's and lands there too. Idempotent, so a caller that already mapped is safe.
        """
        if config.data_source.type == "hq_store":
            from connect_labs.hqdata.scope import hq_scope_id

            return hq_scope_id(config.data_source.project_id)
        if config.data_source.type not in ("gdrive", "ocs_participants"):
            return opp_id
        from connect_labs.labs.analysis.backends.sql.gdrive_fetcher import drive_cache_scope

        return drive_cache_scope(config.data_source, opp_id)

    def _check_drive_access(self, config: AnalysisPipelineConfig, opp_id: int | None) -> None:
        """Gate EVERY read of a gdrive pipeline, cached or fresh (see gdrive_fetcher).

        Drive never checks who is asking, so a cache hit must be gated exactly like
        a fetch: a valid stamp for this opportunity and a caller who belongs to it --
        or, for a program-scoped source, a caller in the program's owning organization.
        """
        if config.data_source.type == "hq_store":
            from connect_labs.hqdata.pipeline_source import check_project_access

            check_project_access(config.data_source, self.local_only_user or getattr(self.request, "user", None))
            return
        if self.local_only_user is not None:
            # A person with no Connect token reads CommCare projects and nothing else; a
            # schema naming any other source is refused before it can ask Connect for anything.
            raise PermissionError("This sign-in can read CommCare projects only.")
        if config.data_source.type == "gdrive":
            from connect_labs.labs.analysis.backends.sql.gdrive_fetcher import check_gdrive_access

            check_gdrive_access(
                config.data_source,
                opp_id,
                request=self.request,
                access_token=self.access_token,
                pipeline_id=config.pipeline_id,
            )
        elif config.data_source.type == "ocs_participants":
            # Read with the authorizer's OCS login, so the gate is what limits who sees it.
            from connect_labs.labs.analysis.backends.sql.ocs_participants import check_ocs_participants_access

            check_ocs_participants_access(
                config.data_source,
                request=self.request,
                access_token=self.access_token,
                pipeline_id=config.pipeline_id,
            )

    def _cached_result_still_serves(self, config: AnalysisPipelineConfig, opp_id: int) -> bool:
        """Whether a cached terminal-stage result found for ``config`` may be served.

        - A Google Drive result must have been built from the files as they are NOW
          (``gdrive_freshness``): its cache outlives the clock, so the files decide.
        - An entity-stage pipeline another pipeline JOINs must also still have its
          per-visit rows, which the JOIN reads (``_process_entity_level`` writes them
          only for such pipelines, so one cached before it became a JOIN target has none).
        """
        from connect_labs.labs.analysis.backends.sql.cache import SQLCacheManager
        from connect_labs.labs.analysis.backends.sql.gdrive_freshness import computed_cache_is_current

        if config.data_source.type == "gdrive" and not computed_cache_is_current(opp_id, config):
            logger.info(
                f"[Pipeline/{self.backend_name}] Drive files changed since pipeline {config.pipeline_id}'s "
                f"cached result for {opp_id} was built -- rebuilding"
            )
            return False
        if (
            config.terminal_stage == CacheStage.ENTITY
            and config.feeds_joins
            and not SQLCacheManager(opp_id, config).has_valid_computed_visit_cache(0)
        ):
            return False
        return True

    def _expected_count_for_cache(self, config: AnalysisPipelineConfig, opp_id: int) -> int:
        """The visit count a cached result is validated against, 0 meaning trust its TTL.

        - Only the visits export has a row per visit. Every other source's rows are
          something else (work areas, forms, cases, audits), so the visit count says
          nothing about them, and comparing it would call a full cache cold forever.
        - A filtered config reuses the cache rather than re-downloading on a filter
          change; `expires_at` handles staleness.
        """
        counts_visits = config.data_source.type == USER_VISITS_SOURCE
        return self.expected_visits_for(opp_id) if counts_visits and not config.filters else 0

    @staticmethod
    def _never_served_from_cache(config: AnalysisPipelineConfig) -> bool:
        """Read as a particular person (an MCP caller's own OCS token): never from the
        cache, which the data source is not part of the key of and which a web dashboard
        may have filled under the server's team key -- every bot's sessions. Fetching
        fresh is what makes "what you can see in OCS" hold."""
        return config.data_source.type == "ocs_sessions" and bool(config.data_source.bearer_token)

    def read_cached(self, config: AnalysisPipelineConfig, opportunity_id: int | None = None):
        """The result this read may be served from, or None when it is cold. Never fills.

        `stream_analysis` is this plus a fill, and uses the same rule, so a read and the
        fill behind it cannot disagree about what counts as cold.
        """
        opp_id = self.data_scope(config, opportunity_id or self.opportunity_id)
        if not opp_id:
            return None
        self._check_drive_access(config, opp_id)
        self._select_backend(config)
        if self._never_served_from_cache(config):
            return None
        if switched_off_feed_holds(config, opp_id):
            # `incremental` was switched off: what is cached is the feed's, kept for ever. Cold, so the fill
            # behind this read drops the slot and fetches whole (drop_switched_off_feed).
            return None
        expected = self._expected_count_for_cache(config, opp_id)
        tolerance = self.cache_tolerance_pct
        if config.terminal_stage == CacheStage.AGGREGATED:
            result = self.backend.get_cached_flw_result(opp_id, config, expected, tolerance_pct=tolerance)
        elif config.terminal_stage == CacheStage.ENTITY:
            result = self.backend.get_cached_entity_result(opp_id, config, expected, tolerance_pct=tolerance)
        else:
            result = self.backend.get_cached_visit_result(opp_id, config, expected, tolerance_pct=tolerance)
        if result and not self._cached_result_still_serves(config, opp_id):
            return None
        return result or None

    def _record_gdrive_result(self, config: AnalysisPipelineConfig, opp_id: int) -> None:
        """Record which Drive files ``config``'s just-built result came from (no-op for
        every other source). See ``gdrive_freshness``."""
        if config.data_source.type != "gdrive":
            return
        from connect_labs.labs.analysis.backends.sql.gdrive_freshness import record_computed_fingerprint

        record_computed_fingerprint(opp_id, config, getattr(self, "_gdrive_raw_fp", None))

    def _fetch_labs_audits(self, config: AnalysisPipelineConfig, opp_id: int) -> list[dict]:
        """A labs_audits source's rows: the opportunity's audit results, read as this
        pipeline's user (its access token -- the same identity every other source of
        the pipeline reads with). See backends/sql/labs_audits_fetcher.py."""
        from connect_labs.labs.analysis.backends.sql.labs_audits_fetcher import fetch_labs_audits_as_visit_dicts

        return fetch_labs_audits_as_visit_dicts(
            request=self.request,
            data_source=config.data_source,
            access_token=self.access_token,
            opportunity_id=opp_id,
        )

    def _select_backend(self, config: AnalysisPipelineConfig) -> None:
        """Point ``self.backend`` at wherever this config's cache operations belong.

        Labs' own backend, except for a CommCare project that keeps its data in a customer's
        database: its staged rows and computed results must not land in labs either, so its
        backend runs every call against that database (``hqdata.redirect``)."""
        self.backend = self._base_backend
        if config.data_source.type == "hq_store":
            from connect_labs.hqdata.pipeline_source import cache_backend_for

            self.backend = cache_backend_for(config.data_source, self._base_backend)

    @staticmethod
    def _empty_result(config: AnalysisPipelineConfig, opp_id: int):
        """The terminal stage's result with no rows (a maintained stage with nothing in it)."""
        metadata = {"total_visits": 0, "from_sql_cache": True}
        if config.terminal_stage == CacheStage.AGGREGATED:
            return FLWAnalysisResult(opportunity_id=opp_id, rows=[], metadata=metadata)
        if config.terminal_stage == CacheStage.ENTITY:
            return EntityAnalysisResult(opportunity_id=opp_id, rows=[], metadata=metadata)
        return VisitAnalysisResult(
            opportunity_id=opp_id,
            rows=[],
            metadata=metadata,
            field_metadata=[{"name": f.name, "description": f.description} for f in config.fields],
        )

    def _fill_gdrive_raw(self, config: AnalysisPipelineConfig, opp_id: int, force_refresh: bool):
        """Make the gdrive source's SHARED raw slot hold its rows; yield progress events.

        Pipelines with the same Drive read target share one raw slot
        (``analysis.config.raw_cache_slot``), so a pipeline whose processed cache is cold
        first looks for rows a sibling already read, and only reads Drive when there
        are none. Afterwards ``self._gdrive_raw_count`` holds the number of rows in
        the slot, ``self._gdrive_raw_fp`` the fingerprint of the files they came from,
        and the caller processes with ``skip_raw_store=True``.

        - Not forced: a live copy in the slot is reused while the files it was read
          from are still the files in Drive (``gdrive_freshness``: one listing, not a
          clock). Changed files -- or a copy with no recorded fingerprint -- re-read.
        - Forced (?refresh=1): Drive is read again, unless the slot was already
          refilled since this request first forced a read -- the same floor the
          visits export uses (#1926), so one forced page load over N summary
          pipelines reads the folder once, not N times. The refill replaces the
          shared slot, so every sibling's next cold build reads the new rows.
        - Only one reader per slot at a time reads Drive (``claim_raw_rebuild``); a
          reader that loses the race reuses the winner's copy when there is one.

        Callers MUST have run ``_check_drive_access`` for THIS pipeline first: a
        slot another pipeline filled is no permission to read it.
        """
        from connect_labs.labs.analysis.backends.sql import gdrive_freshness as freshness
        from connect_labs.labs.analysis.backends.sql.cache import SQLCacheManager
        from connect_labs.labs.analysis.backends.sql.gdrive_fetcher import fetch_gdrive_rows_with_fingerprint
        from connect_labs.labs.analysis.backends.sql.single_flight import claim_raw_rebuild

        cache_manager = SQLCacheManager(opp_id, config)
        slot = cache_manager.raw_slot_id

        def _reusable() -> int:
            if force_refresh:
                if not cache_manager.slot_fetched_since(self.force_refresh_since()):
                    return 0
                return cache_manager.get_raw_visit_count()
            count = cache_manager.get_raw_visit_count()
            if not count:
                return 0
            live = freshness.live_fingerprint(config.data_source)
            if live is not None and freshness.recorded_raw_fingerprint(opp_id, slot) != live:
                logger.info(f"[Pipeline/{self.backend_name}] Drive files changed since slot {slot} was read")
                return 0
            return count

        count = _reusable()
        if count:
            yield (EVENT_STATUS, {"message": f"Reusing {count:,} rows already read from Google Drive..."})
            self._gdrive_raw_count = count
            self._gdrive_raw_fp = freshness.recorded_raw_fingerprint(opp_id, slot)
            return

        started = time.monotonic()
        while True:
            waited = time.monotonic() - started
            with claim_raw_rebuild(opp_id, slot) as is_leader:
                if not is_leader and waited < GDRIVE_PEER_WAIT_SECONDS:
                    # Another reader is filling this slot. Its rows are reused only
                    # once they pass the same test as any other copy -- a stale slot
                    # it is about to replace is never served.
                    count = _reusable()
                    if count:
                        yield (EVENT_STATUS, {"message": f"Reusing {count:,} rows another reader just loaded..."})
                        self._gdrive_raw_count = count
                        self._gdrive_raw_fp = freshness.recorded_raw_fingerprint(opp_id, slot)
                        return
                else:
                    if not is_leader:
                        logger.warning(
                            f"[Pipeline/{self.backend_name}] waited {waited:.0f}s for a peer's Drive read of "
                            f"slot {slot} that never landed -- reading it here"
                        )
                    yield (EVENT_STATUS, {"message": "Reading files from Google Drive..."})
                    visit_dicts, fingerprint = fetch_gdrive_rows_with_fingerprint(
                        config.data_source, opp_id, self.request, self.access_token, config.pipeline_id
                    )
                    cache_manager.store_raw_visits(visit_dicts, len(visit_dicts))
                    freshness.record_raw_fingerprint(opp_id, slot, fingerprint)
                    freshness.remember_live_fingerprint(config.data_source, fingerprint)
                    self._gdrive_raw_count = len(visit_dicts)
                    self._gdrive_raw_fp = fingerprint
                    del visit_dicts
                    return
            yield (
                EVENT_STATUS,
                {"message": f"Another reader is loading these Drive files -- waiting ({int(waited)}s)..."},
            )
            time.sleep(GDRIVE_PEER_POLL_SECONDS)

    def get_cached_result_only(
        self,
        config: AnalysisPipelineConfig,
        opportunity_id: int | None = None,
        username: str | None = None,
        limit: int | None = None,
    ) -> FLWAnalysisResult | VisitAnalysisResult | EntityAnalysisResult | None:
        """Read the processed cache for (opportunity, config) without executing.

        Never downloads or recomputes anything — this is the read path for
        run-completion snapshots, which must capture the data the user was
        already looking at, not trigger a fresh multi-minute rebuild inside
        a web request. Visit-count drift is deliberately ignored (expected
        count 0 passes the count check unconditionally, same trick the
        cchq/ocs/filtered paths use); the cache TTL still applies.

        ``username`` and ``limit`` read only that worker's rows, and at most that many
        (``narrow_cached_rows``, which says when they do not apply).

        Returns the cached result for the config's terminal stage, or None
        when nothing usable is cached.
        """
        opp_id = self.data_scope(config, opportunity_id or self.opportunity_id)
        if not opp_id:
            return None
        self._check_drive_access(config, opp_id)
        self._select_backend(config)
        if switched_off_feed_holds(config, opp_id):
            return None  # see read_cached
        terminal_stage = config.terminal_stage
        if terminal_stage == CacheStage.AGGREGATED:
            return self.backend.get_cached_flw_result(opp_id, config, 0, username=username, limit=limit)
        if terminal_stage == CacheStage.ENTITY:
            return self.backend.get_cached_entity_result(opp_id, config, 0, username=username, limit=limit)
        return self.backend.get_cached_visit_result(opp_id, config, 0, username=username, limit=limit)

    def get_period_scoped_result_only(
        self,
        config: AnalysisPipelineConfig,
        opportunity_id: int | None = None,
    ) -> FLWAnalysisResult | None:
        """Read a period-scoped FLW result from the existing raw-visit cache.

        Like `get_cached_result_only`, this never downloads or recomputes from
        source — it re-aggregates the already-cached visits with the window in
        `config.date_from`/`date_to` applied (ace#764). Only the AGGREGATED
        (FLW) terminal stage is supported; other stages return None (the caller
        falls back to the all-time cache read). Returns None on a cache miss.
        """
        opp_id = self.data_scope(config, opportunity_id or self.opportunity_id)
        if not opp_id:
            return None
        if config.terminal_stage != CacheStage.AGGREGATED:
            return None
        self._check_drive_access(config, opp_id)
        self._select_backend(config)
        return self.backend.get_period_scoped_flw_result(opp_id, config)

    def _consume_raw_visits_stream(
        self,
        opp_id: int,
        force_refresh: bool = False,
        tolerance_pct: int = 100,
        pipeline_id: int | None = None,
        accept_low_count: bool = False,
    ) -> Generator[tuple[str, Any]]:
        """
        Consume stream_raw_visits events and yield SSE pipeline events.

        Translates backend events (cached/progress/complete) into
        pipeline events (EVENT_STATUS/EVENT_DOWNLOAD). After iteration,
        self._visit_count and self._raw_data_already_stored are set, and
        self._raw_fetch_anomaly reflects backend.last_raw_fetch_anomaly
        (None unless the backend rejected a suspiciously-small fetch and
        fell back to serving the previous cache — see
        SQLBackend.stream_raw_visits).

        ``self._visit_count`` is an INT, not a list of rows. The backend's
        "cached" and "complete" events carry a row count — see
        SQLBackend.stream_raw_visits for why the rows themselves were never
        needed here. The rows live in Postgres and the extraction step reads
        them from there; this path only ever took ``len()``. See #1575.

        Usage:
            yield from self._consume_raw_visits_stream(opp_id, ...)
            visit_count = self._visit_count
            raw_data_already_stored = self._raw_data_already_stored
        """
        self._visit_count = None
        self._raw_data_already_stored = False
        self._raw_fetch_anomaly = None

        for event in self.backend.stream_raw_visits(
            opportunity_id=opp_id,
            access_token=self.access_token,
            expected_visit_count=self.expected_visits_for(opp_id),
            force_refresh=force_refresh,
            tolerance_pct=tolerance_pct,
            pipeline_id=pipeline_id,
            user=getattr(self.request, "user", None),
            accept_low_count=accept_low_count,
            force_refresh_since=self.force_refresh_since() if force_refresh else None,
        ):
            event_type = event[0]
            if event_type == "cached":
                self._visit_count = event[1]
                self._raw_data_already_stored = True
                logger.info(f"[Pipeline/{self.backend_name}] Raw data CACHE HIT: {self._visit_count} visits")
                yield (EVENT_STATUS, {"message": f"Using cached raw data ({self._visit_count} visits)..."})
            elif event_type == "progress":
                _, rows_so_far, expected_count = event
                yield (EVENT_DOWNLOAD, {"rows": rows_so_far, "total": expected_count})
            elif event_type == "waiting":
                message = f"Another refresh of opportunity {opp_id} is downloading -- waiting for it ({event[1]}s)..."
                yield (EVENT_STATUS, {"message": message})
            elif event_type == "complete":
                self._visit_count = event[1]
                self._raw_data_already_stored = True
                logger.info(f"[Pipeline/{self.backend_name}] Downloaded and stored {self._visit_count} visits")
                yield (EVENT_STATUS, {"message": f"Downloaded {self._visit_count} visits"})

        self._raw_fetch_anomaly = getattr(self.backend, "last_raw_fetch_anomaly", None)

        if self._visit_count is None:
            raise RuntimeError("No data received from API")

    def stream_analysis(
        self,
        config: AnalysisPipelineConfig,
        opportunity_id: int | None = None,
        force_refresh: bool = False,
    ) -> Generator[tuple[str, Any]]:
        """
        Stream analysis pipeline with progress events.

        Thin wrapper around `_stream_analysis_inner` that attaches
        `self._raw_fetch_anomaly` (set during raw-visit fetching — see
        `_consume_raw_visits_stream`) onto the final result's `.metadata`
        dict, regardless of which internal branch of `_stream_analysis_inner`
        produced it. Kept as a wrapper rather than threading the attachment
        into every yield site inside `_stream_analysis_inner`, several of
        which return a result independently (cache-hit, filtered, force
        -refresh, default paths).

        Yields:
            Tuples of (event_type, event_data):
            - ("status", {"message": "..."}) - progress updates
            - ("download", {"rows": N, "total": M}) - download progress
            - ("result", FLWAnalysisResult|VisitAnalysisResult) - final result
            - ("error", {"message": "..."}) - error (terminates stream)

        Args:
            config: Analysis configuration
            opportunity_id: Opportunity ID (defaults to labs_context)
            force_refresh: See `stream_analysis_ignore_events`'s docstring.
        """
        for event_type, payload in self._stream_analysis_inner(config, opportunity_id, force_refresh=force_refresh):
            if event_type == EVENT_RESULT and getattr(self, "_raw_fetch_anomaly", None):
                payload.metadata["raw_fetch_anomaly"] = self._raw_fetch_anomaly
            yield (event_type, payload)

    def _stream_analysis_inner(
        self,
        config: AnalysisPipelineConfig,
        opportunity_id: int | None = None,
        force_refresh: bool = False,
    ) -> Generator[tuple[str, Any]]:
        """Implementation behind `stream_analysis` — see that method for the
        public contract. Split out only so the wrapper above can attach
        `_raw_fetch_anomaly` to every result path in one place.
        """
        # A program-scoped Drive source reads (and caches) once for its program,
        # whatever opportunity it was asked for -- see `data_scope`.
        opp_id = self.data_scope(config, opportunity_id or self.opportunity_id)
        if not opp_id:
            yield (EVENT_ERROR, {"message": "No opportunity_id provided"})
            return

        force_refresh = force_refresh or (self.request is not None and self.request.GET.get("refresh") == "1")
        accept_low_count = self.request is not None and self.request.GET.get("accept_low_count") == "1"
        terminal_stage = config.terminal_stage

        def _stage_name(stage: CacheStage) -> str:
            return {
                CacheStage.AGGREGATED: "FLW",
                CacheStage.ENTITY: "entity",
                CacheStage.VISIT_LEVEL: "visit",
            }.get(stage, "visit")

        def _get_cached_for_stage(expected_count: int):
            """Cache lookup dispatched by terminal_stage."""
            if terminal_stage == CacheStage.AGGREGATED:
                return self.backend.get_cached_flw_result(opp_id, config, expected_count, tolerance_pct=tolerance)
            elif terminal_stage == CacheStage.ENTITY:
                return self.backend.get_cached_entity_result(opp_id, config, expected_count, tolerance_pct=tolerance)
            else:
                return self.backend.get_cached_visit_result(opp_id, config, expected_count, tolerance_pct=tolerance)

        try:
            self._check_drive_access(config, opp_id)
            self._select_backend(config)

            # Check cache first
            stage_name = _stage_name(terminal_stage)
            logger.info(
                f"[Pipeline/{self.backend_name}] Checking {stage_name}-level cache for opp {opp_id} "
                f"(expected visits: {self.expected_visits_for(opp_id)})"
            )

            # CRITICAL FIX: Detect if we have filters - we'll need to handle specially
            has_filters = bool(config.filters)
            # Caching the UNFILTERED rows and filtering on read only works where the
            # cached rows ARE the visits. An entity row is already an aggregate over
            # every visit of its group, so nothing can filter it afterwards: the
            # entity reader ignored `filters`, and a pipeline filtered to one state
            # served every state's totals (qid 4.12: 557 rows where Kebbi +
            # answered_clean is 133). Entity stage therefore aggregates WITH its
            # filters (build_entity_aggregation_query applies them) and caches
            # under a hash that includes them (get_config_hash).
            filters_apply_at_read = has_filters and terminal_stage != CacheStage.ENTITY
            if has_filters:
                logger.info(f"[Pipeline/{self.backend_name}] Config has filters: {list(config.filters.keys())}")

            yield (EVENT_STATUS, {"message": f"Checking {stage_name}-level cache..."})

            tolerance = self.cache_tolerance_pct
            expected_count = self._expected_count_for_cache(config, opp_id)
            if maintains_in_place(config):
                # A source with a change feed is never fetched whole: its slot and stages are brought up
                # to date with what changed (incremental), and the result is then read from the stage.
                # Stages below entity cache every row and filter on read, so they are kept unfiltered.
                kept = config
                if filters_apply_at_read:
                    from copy import deepcopy

                    kept = deepcopy(config)
                    kept.filters = {}
                yield (EVENT_STATUS, {"message": "Bringing the pipeline up to date with its data..."})
                self.backend.maintain_in_place(
                    kept,
                    opp_id,
                    reset=force_refresh,
                    access_token=self.access_token,
                    # A CommCare HQ feed reads HQ as the whole fetch does: the session's token, else this one.
                    cchq={"request": self.request, "token": self.cchq_access_token},
                )
                yield (EVENT_RESULT, _get_cached_for_stage(0) or self._empty_result(config, opp_id))
                return
            if drop_switched_off_feed(config, opp_id):
                force_refresh = True
            if self._never_served_from_cache(config):
                force_refresh = True
            if not force_refresh:
                cached_result = _get_cached_for_stage(expected_count)
                if cached_result and not self._cached_result_still_serves(config, opp_id):
                    yield (EVENT_STATUS, {"message": "Source changed since this was cached; rebuilding..."})
                    cached_result = None

                if cached_result:
                    yield (EVENT_STATUS, {"message": f"{stage_name.capitalize()}-level cache HIT!"})
                    logger.info(
                        f"[Pipeline/{self.backend_name}] CACHE HIT ({stage_name}-level) for opp {opp_id}: "
                        f"{len(cached_result.rows)} rows"
                    )
                    yield (EVENT_RESULT, cached_result)
                    return
                else:
                    logger.info(f"[Pipeline/{self.backend_name}] CACHE MISS ({stage_name}-level) for opp {opp_id}")

                    # CRITICAL FIX: If config has filters on cache miss, we must cache UNFILTERED data first
                    # Filters should only be applied when reading from cache, never when writing to cache
                    # This ensures the cache contains the full dataset and can serve all filtered queries
                    if filters_apply_at_read:
                        from copy import deepcopy

                        logger.info(
                            f"[Pipeline/{self.backend_name}] Filtered config detected on cache miss - "
                            f"will cache full unfiltered dataset first"
                        )
                        yield (EVENT_STATUS, {"message": "Building cache with full dataset..."})

                        # Create unfiltered version for caching
                        unfiltered_config = deepcopy(config)
                        unfiltered_config.filters = {}

                        # Download, process, and cache with unfiltered config
                        yield (EVENT_STATUS, {"message": "Connecting to Connect API..."})
                        logger.info(f"[Pipeline/{self.backend_name}] Downloading visit data for opp {opp_id}...")

                        if unfiltered_config.data_source.type == "cchq_forms":
                            from connect_labs.labs.analysis.backends.sql.cchq_fetcher import (
                                fetch_cchq_forms_as_visit_dicts,
                            )

                            yield (
                                EVENT_STATUS,
                                {
                                    "message": (
                                        f"Fetching '{unfiltered_config.data_source.form_name}'" " from CommCare HQ..."
                                    )
                                },
                            )
                            visit_dicts = fetch_cchq_forms_as_visit_dicts(
                                request=self.request,
                                data_source=unfiltered_config.data_source,
                                access_token=self.access_token,
                                opportunity_id=opp_id,
                                cchq_access_token=self.cchq_access_token,
                            )
                            visit_count = None
                            raw_data_already_stored = False
                        elif unfiltered_config.data_source.type == "ocs_sessions":
                            from connect_labs.labs.analysis.backends.sql.ocs_fetcher import (
                                fetch_ocs_sessions_as_visit_dicts,
                            )

                            ocs_exp = unfiltered_config.data_source.experiment_id
                            yield (
                                EVENT_STATUS,
                                {"message": f"Fetching OCS sessions for experiment {ocs_exp}..."},
                            )
                            visit_dicts = fetch_ocs_sessions_as_visit_dicts(
                                request=self.request,
                                data_source=unfiltered_config.data_source,
                            )
                            visit_count = None
                            raw_data_already_stored = False
                        elif unfiltered_config.data_source.type == "ocs_participants":
                            from connect_labs.labs.analysis.backends.sql.ocs_participants import (
                                fetch_ocs_participants_as_visit_dicts,
                            )

                            yield (EVENT_STATUS, {"message": "Fetching Open Chat Studio participant data..."})
                            visit_dicts = fetch_ocs_participants_as_visit_dicts(
                                unfiltered_config.data_source, pipeline_id=unfiltered_config.pipeline_id
                            )
                            visit_count = None
                            raw_data_already_stored = False
                        elif unfiltered_config.data_source.type == "gdrive":
                            yield from self._fill_gdrive_raw(unfiltered_config, opp_id, force_refresh)
                            visit_dicts = None
                            visit_count = self._gdrive_raw_count
                            raw_data_already_stored = True
                        elif unfiltered_config.data_source.type == "connect_export":
                            from connect_labs.labs.analysis.backends.sql.connect_export_fetcher import (
                                fetch_connect_export_as_visit_dicts,
                            )

                            ep = unfiltered_config.data_source.endpoint
                            yield (
                                EVENT_STATUS,
                                {"message": f"Fetching Connect export '{ep}' for opp {opp_id}..."},
                            )
                            visit_dicts = fetch_connect_export_as_visit_dicts(
                                request=self.request,
                                data_source=unfiltered_config.data_source,
                                access_token=self.access_token,
                                opportunity_id=opp_id,
                            )
                            visit_count = None
                            raw_data_already_stored = False
                        elif unfiltered_config.data_source.type == "labs_audits":
                            yield (EVENT_STATUS, {"message": f"Reading Labs audit results for opp {opp_id}..."})
                            visit_dicts = self._fetch_labs_audits(unfiltered_config, opp_id)
                            visit_count = None
                            raw_data_already_stored = False
                        elif unfiltered_config.data_source.type == "cchq_cases":
                            from connect_labs.labs.analysis.backends.sql.cchq_cases_fetcher import (
                                fetch_cchq_cases_as_visit_dicts,
                            )

                            ct = unfiltered_config.data_source.case_type
                            yield (
                                EVENT_STATUS,
                                {"message": f"Fetching '{ct}' cases from CommCare HQ..."},
                            )
                            visit_dicts = fetch_cchq_cases_as_visit_dicts(
                                request=self.request,
                                data_source=unfiltered_config.data_source,
                                access_token=self.access_token,
                                opportunity_id=opp_id,
                                cchq_access_token=self.cchq_access_token,
                            )
                            visit_count = None
                            raw_data_already_stored = False
                        else:
                            yield from self._consume_raw_visits_stream(
                                opp_id,
                                force_refresh=force_refresh,
                                tolerance_pct=tolerance,
                                pipeline_id=unfiltered_config.pipeline_id,
                                accept_low_count=accept_low_count,
                            )
                            visit_dicts = None
                            visit_count = self._visit_count
                            raw_data_already_stored = self._raw_data_already_stored

                        if visit_dicts is None and visit_count is None:
                            raise RuntimeError("No data received from API")
                        n_visits = visit_count if visit_count is not None else len(visit_dicts)

                        # Process and cache with UNFILTERED config (critical!)
                        yield (EVENT_STATUS, {"message": f"Processing {n_visits} visits..."})
                        logger.info(
                            f"[Pipeline/{self.backend_name}] Processing {n_visits} visits " "with unfiltered config"
                        )

                        unfiltered_result = self.backend.process_and_cache(
                            self.request,
                            unfiltered_config,
                            opp_id,
                            visit_dicts,
                            skip_raw_store=raw_data_already_stored,
                            visit_count=visit_count,
                        )
                        del visit_dicts
                        self._record_gdrive_result(unfiltered_config, opp_id)

                        # Now read from cache with ORIGINAL FILTERED config
                        logger.info(f"[Pipeline/{self.backend_name}] Reading cached data with filters applied")
                        yield (EVENT_STATUS, {"message": "Applying filters..."})

                        # expected_count=0: we just wrote this cache, skip count validation
                        filtered_result = _get_cached_for_stage(0)
                        if filtered_result is None and n_visits == 0:
                            # An opportunity with no visits leaves no cache rows to read back, and no filter
                            # changes that: the answer is the empty result just computed.
                            filtered_result = unfiltered_result

                        if filtered_result:
                            yield (EVENT_STATUS, {"message": "Complete!"})
                            logger.info(
                                f"[Pipeline/{self.backend_name}] Complete: {len(filtered_result.rows)} rows (filtered)"
                            )
                            yield (EVENT_RESULT, filtered_result)
                            return
                        else:
                            raise RuntimeError("Failed to read filtered data from cache after caching full dataset")
            else:
                logger.info(f"[Pipeline/{self.backend_name}] Force refresh requested, skipping cache")

                # CRITICAL FIX: If force refresh with filters, must cache unfiltered first
                if filters_apply_at_read:
                    from copy import deepcopy

                    logger.info(
                        f"[Pipeline/{self.backend_name}] Force refresh with filters - "
                        f"will cache full unfiltered dataset first"
                    )
                    yield (EVENT_STATUS, {"message": "Force refresh: caching full dataset..."})

                    # Create unfiltered version
                    unfiltered_config = deepcopy(config)
                    unfiltered_config.filters = {}

                    # Download and process with unfiltered config
                    yield (EVENT_STATUS, {"message": "Connecting to Connect API..."})
                    logger.info(f"[Pipeline/{self.backend_name}] Downloading visit data for opp {opp_id}...")

                    if unfiltered_config.data_source.type == "cchq_forms":
                        from connect_labs.labs.analysis.backends.sql.cchq_fetcher import (
                            fetch_cchq_forms_as_visit_dicts,
                        )

                        yield (
                            EVENT_STATUS,
                            {"message": f"Fetching '{unfiltered_config.data_source.form_name}' from CommCare HQ..."},
                        )
                        visit_dicts = fetch_cchq_forms_as_visit_dicts(
                            request=self.request,
                            data_source=unfiltered_config.data_source,
                            access_token=self.access_token,
                            opportunity_id=opp_id,
                            cchq_access_token=self.cchq_access_token,
                        )
                        visit_count = None
                        raw_data_already_stored = False
                    elif unfiltered_config.data_source.type == "ocs_sessions":
                        from connect_labs.labs.analysis.backends.sql.ocs_fetcher import (
                            fetch_ocs_sessions_as_visit_dicts,
                        )

                        ocs_exp = unfiltered_config.data_source.experiment_id
                        yield (
                            EVENT_STATUS,
                            {"message": f"Fetching OCS sessions for experiment {ocs_exp}..."},
                        )
                        visit_dicts = fetch_ocs_sessions_as_visit_dicts(
                            request=self.request,
                            data_source=unfiltered_config.data_source,
                        )
                        visit_count = None
                        raw_data_already_stored = False
                    elif unfiltered_config.data_source.type == "ocs_participants":
                        from connect_labs.labs.analysis.backends.sql.ocs_participants import (
                            fetch_ocs_participants_as_visit_dicts,
                        )

                        yield (EVENT_STATUS, {"message": "Fetching Open Chat Studio participant data..."})
                        visit_dicts = fetch_ocs_participants_as_visit_dicts(
                            unfiltered_config.data_source, pipeline_id=unfiltered_config.pipeline_id
                        )
                        visit_count = None
                        raw_data_already_stored = False
                    elif unfiltered_config.data_source.type == "gdrive":
                        yield from self._fill_gdrive_raw(unfiltered_config, opp_id, True)
                        visit_dicts = None
                        visit_count = self._gdrive_raw_count
                        raw_data_already_stored = True
                    elif unfiltered_config.data_source.type == "connect_export":
                        from connect_labs.labs.analysis.backends.sql.connect_export_fetcher import (
                            fetch_connect_export_as_visit_dicts,
                        )

                        ep = unfiltered_config.data_source.endpoint
                        yield (
                            EVENT_STATUS,
                            {"message": f"Fetching Connect export '{ep}' for opp {opp_id}..."},
                        )
                        visit_dicts = fetch_connect_export_as_visit_dicts(
                            request=self.request,
                            data_source=unfiltered_config.data_source,
                            access_token=self.access_token,
                            opportunity_id=opp_id,
                        )
                        visit_count = None
                        raw_data_already_stored = False
                    elif unfiltered_config.data_source.type == "labs_audits":
                        yield (EVENT_STATUS, {"message": f"Reading Labs audit results for opp {opp_id}..."})
                        visit_dicts = self._fetch_labs_audits(unfiltered_config, opp_id)
                        visit_count = None
                        raw_data_already_stored = False
                    elif unfiltered_config.data_source.type == "cchq_cases":
                        from connect_labs.labs.analysis.backends.sql.cchq_cases_fetcher import (
                            fetch_cchq_cases_as_visit_dicts,
                        )

                        ct = unfiltered_config.data_source.case_type
                        yield (
                            EVENT_STATUS,
                            {"message": f"Fetching '{ct}' cases from CommCare HQ..."},
                        )
                        visit_dicts = fetch_cchq_cases_as_visit_dicts(
                            request=self.request,
                            data_source=unfiltered_config.data_source,
                            access_token=self.access_token,
                            opportunity_id=opp_id,
                            cchq_access_token=self.cchq_access_token,
                        )
                        visit_count = None
                        raw_data_already_stored = False
                    else:
                        yield from self._consume_raw_visits_stream(
                            opp_id,
                            force_refresh=True,
                            pipeline_id=unfiltered_config.pipeline_id,
                            accept_low_count=accept_low_count,
                        )
                        visit_dicts = None
                        visit_count = self._visit_count
                        raw_data_already_stored = self._raw_data_already_stored

                    if visit_dicts is None and visit_count is None:
                        raise RuntimeError("No data received from API")
                    n_visits = visit_count if visit_count is not None else len(visit_dicts)

                    # Process and cache with UNFILTERED config
                    yield (EVENT_STATUS, {"message": f"Processing {n_visits} visits..."})
                    logger.info(f"[Pipeline/{self.backend_name}] Processing {n_visits} visits with unfiltered config")

                    unfiltered_result = self.backend.process_and_cache(
                        self.request,
                        unfiltered_config,
                        opp_id,
                        visit_dicts,
                        skip_raw_store=raw_data_already_stored,
                        visit_count=visit_count,
                    )
                    del visit_dicts
                    self._record_gdrive_result(unfiltered_config, opp_id)

                    # Read back with filters
                    logger.info(f"[Pipeline/{self.backend_name}] Reading cached data with filters applied")
                    yield (EVENT_STATUS, {"message": "Applying filters..."})

                    # expected_count=0: we just wrote this cache, skip count validation
                    filtered_result = _get_cached_for_stage(0)
                    if filtered_result is None and n_visits == 0:
                        # An opportunity with no visits leaves no cache rows to read back, and no filter
                        # changes that: the answer is the empty result just computed.
                        filtered_result = unfiltered_result

                    if filtered_result:
                        yield (EVENT_STATUS, {"message": "Complete!"})
                        logger.info(
                            f"[Pipeline/{self.backend_name}] Complete: {len(filtered_result.rows)} rows (filtered)"
                        )
                        yield (EVENT_RESULT, filtered_result)
                        return
                    else:
                        raise RuntimeError("Failed to read filtered data from cache after force refresh")

            # CCHQ data source: stream forms in chunks so memory stays bounded
            # regardless of total form count. Earlier path materialized the full
            # form list before processing — OOM'd Fargate workers at ~26k MBW
            # registrations (~7KB each → ~180MB JSON, then ORM materialization
            # on top, peaked ~1GB).
            if config.data_source.type == "cchq_forms":
                from connect_labs.labs.analysis.backends.sql.cache import SQLCacheManager
                from connect_labs.labs.analysis.backends.sql.cchq_fetcher import iter_cchq_forms_as_visit_dicts

                yield (EVENT_STATUS, {"message": f"Fetching '{config.data_source.form_name}' from CommCare HQ..."})

                # Two-phase write: store_raw_visits_start tags rows with a
                # sentinel visit_count so they're invisible to readers, batch
                # inserts each chunk, finalize promotes them with the real
                # count. Same pattern the connect-side stream uses; reusing it
                # keeps cache state consistent.
                cache_manager = SQLCacheManager(opp_id, config)
                cache_manager.store_raw_visits_start(visit_count=0)
                # 2500 matches `iter_forms` page size — each CCHQ page becomes
                # exactly one bulk_create, no buffering across page boundaries.
                # Peak chunk memory: ~75MB (2500 forms × ~7KB × 4x ORM overhead),
                # well under Fargate's 1-2GB. Mirrors Connect's DEFAULT_PAGE_SIZE
                # so both pipelines round-trip the same number of times.
                CCHQ_CHUNK_SIZE = 2500
                total_stored = 0
                buffer: list[dict] = []
                try:
                    for visit_dict in iter_cchq_forms_as_visit_dicts(
                        request=self.request,
                        data_source=config.data_source,
                        access_token=self.access_token,
                        opportunity_id=opp_id,
                        cchq_access_token=self.cchq_access_token,
                    ):
                        buffer.append(visit_dict)
                        if len(buffer) >= CCHQ_CHUNK_SIZE:
                            cache_manager.store_raw_visits_batch(buffer)
                            total_stored += len(buffer)
                            yield (EVENT_DOWNLOAD, {"rows": total_stored, "total": None})
                            buffer.clear()
                    if buffer:
                        cache_manager.store_raw_visits_batch(buffer)
                        total_stored += len(buffer)
                        buffer.clear()
                    cache_manager.store_raw_visits_finalize(actual_count=total_stored)
                except Exception:
                    cache_manager.store_raw_visits_abort()
                    raise

                if total_stored == 0:
                    yield (EVENT_STATUS, {"message": "No forms found"})
                    yield (EVENT_RESULT, VisitAnalysisResult(opportunity_id=opp_id, rows=[], metadata={}))
                    return

                yield (EVENT_STATUS, {"message": f"Processing {total_stored} forms..."})
                # Raw cache is populated; process_and_cache only needs the
                # count for length checks (skip_raw_store=True), no need to
                # hand it the full list anymore.
                result = self.backend.process_and_cache(
                    self.request,
                    config,
                    opp_id,
                    visit_dicts=None,
                    visit_count=total_stored,
                    skip_raw_store=True,
                )
                yield (EVENT_STATUS, {"message": "Complete!"})
                yield (EVENT_RESULT, result)
                return

            # OCS sessions data source — fetch all sessions and process in one pass.
            # Sessions are O(hundreds), not O(tens of thousands), so no streaming needed.
            if config.data_source.type == "ocs_sessions":
                from connect_labs.labs.analysis.backends.sql.ocs_fetcher import fetch_ocs_sessions_as_visit_dicts

                yield (
                    EVENT_STATUS,
                    {"message": f"Fetching OCS sessions for experiment {config.data_source.experiment_id}..."},
                )
                visit_dicts = fetch_ocs_sessions_as_visit_dicts(
                    request=self.request,
                    data_source=config.data_source,
                )
                # Zero sessions is an answer: it goes through process_and_cache so the
                # empty result is recorded for cache-only readers (EMPTY_IS_AN_ANSWER_SOURCES).
                if not visit_dicts:
                    yield (EVENT_STATUS, {"message": "No sessions found"})
                else:
                    yield (EVENT_STATUS, {"message": f"Processing {len(visit_dicts)} sessions..."})
                result = self.backend.process_and_cache(
                    self.request,
                    config,
                    opp_id,
                    visit_dicts,
                    skip_raw_store=False,
                )
                yield (EVENT_STATUS, {"message": "Complete!"})
                yield (EVENT_RESULT, result)
                return

            # Open Chat Studio participant data, read as the person the stamp names.
            # One row per participant (hundreds), so one pass, like ocs_sessions.
            if config.data_source.type == "ocs_participants":
                from connect_labs.labs.analysis.backends.sql.ocs_participants import (
                    fetch_ocs_participants_as_visit_dicts,
                )

                yield (EVENT_STATUS, {"message": "Fetching Open Chat Studio participant data..."})
                visit_dicts = fetch_ocs_participants_as_visit_dicts(config.data_source, pipeline_id=config.pipeline_id)
                if not visit_dicts:
                    yield (EVENT_STATUS, {"message": "No participants found"})
                else:
                    yield (EVENT_STATUS, {"message": f"Processing {len(visit_dicts)} participants..."})
                result = self.backend.process_and_cache(
                    self.request,
                    config,
                    opp_id,
                    visit_dicts,
                    skip_raw_store=False,
                )
                yield (EVENT_STATUS, {"message": "Complete!"})
                yield (EVENT_RESULT, result)
                return

            # Google Drive data source — fill (or reuse) the shared raw slot for this
            # read target, then process from it in one pass.
            if config.data_source.type == "gdrive":
                yield from self._fill_gdrive_raw(config, opp_id, force_refresh)
                n_rows = self._gdrive_raw_count
                if not n_rows:
                    yield (EVENT_STATUS, {"message": "No rows found"})
                    yield (EVENT_RESULT, VisitAnalysisResult(opportunity_id=opp_id, rows=[], metadata={}))
                    return

                yield (EVENT_STATUS, {"message": f"Processing {n_rows:,} rows..."})
                result = self.backend.process_and_cache(
                    self.request,
                    config,
                    opp_id,
                    visit_dicts=None,
                    visit_count=n_rows,
                    skip_raw_store=True,
                )
                self._record_gdrive_result(config, opp_id)
                yield (EVENT_STATUS, {"message": "Complete!"})
                yield (EVENT_RESULT, result)
                return

            # Connect export data source — fetch all records and process in one pass.
            # Audit/task records are O(hundreds), similar to OCS sessions.
            if config.data_source.type == "connect_export":
                from connect_labs.labs.analysis.backends.sql.connect_export_fetcher import (
                    fetch_connect_export_as_visit_dicts,
                )

                ep = config.data_source.endpoint
                yield (EVENT_STATUS, {"message": f"Fetching Connect export '{ep}' for opp {opp_id}..."})
                visit_dicts = fetch_connect_export_as_visit_dicts(
                    request=self.request,
                    data_source=config.data_source,
                    access_token=self.access_token,
                    opportunity_id=opp_id,
                )
                # Zero records is an answer (an opportunity with no assigned tasks): it goes
                # through process_and_cache so the empty result is recorded for cache-only
                # readers. Returning it unstored left a report's fill unable to ever
                # finish (connect-labs#2810, EMPTY_IS_AN_ANSWER_SOURCES).
                if not visit_dicts:
                    yield (EVENT_STATUS, {"message": f"No {ep} found"})
                else:
                    yield (EVENT_STATUS, {"message": f"Processing {len(visit_dicts)} {ep} records..."})
                result = self.backend.process_and_cache(
                    self.request,
                    config,
                    opp_id,
                    visit_dicts,
                    skip_raw_store=False,
                )
                yield (EVENT_STATUS, {"message": "Complete!"})
                yield (EVENT_RESULT, result)
                return

            # Labs image-audit results -- one row per audited visit, read from the
            # opportunity's AuditSession records and processed in one pass. Audited
            # visits are a sample (hundreds to low thousands), so no streaming.
            if config.data_source.type == "labs_audits":
                yield (EVENT_STATUS, {"message": f"Reading Labs audit results for opp {opp_id}..."})
                visit_dicts = self._fetch_labs_audits(config, opp_id)
                # No reviewed audits yet is this source's normal initial state: it still
                # goes through process_and_cache so a (valid, empty) cache is recorded
                # for the cache-only readers, rather than returning an unstored result.
                if not visit_dicts:
                    yield (EVENT_STATUS, {"message": "No audited visits found"})
                else:
                    yield (EVENT_STATUS, {"message": f"Processing {len(visit_dicts)} audited visits..."})
                result = self.backend.process_and_cache(
                    self.request,
                    config,
                    opp_id,
                    visit_dicts,
                    skip_raw_store=False,
                )
                yield (EVENT_STATUS, {"message": "Complete!"})
                yield (EVENT_RESULT, result)
                return

            # CCHQ cases data source — fetch all cases (Case API v2) and process
            # in one pass. Work-area cases are O(thousands), like connect_export
            # records, so no streaming is needed.
            if config.data_source.type == "cchq_cases":
                from connect_labs.labs.analysis.backends.sql.cchq_cases_fetcher import fetch_cchq_cases_as_visit_dicts

                ct = config.data_source.case_type
                yield (EVENT_STATUS, {"message": f"Fetching '{ct}' cases from CommCare HQ..."})
                visit_dicts = fetch_cchq_cases_as_visit_dicts(
                    request=self.request,
                    data_source=config.data_source,
                    access_token=self.access_token,
                    opportunity_id=opp_id,
                    cchq_access_token=self.cchq_access_token,
                )
                # Zero cases is an answer: it goes through process_and_cache so the empty
                # result is recorded for cache-only readers (EMPTY_IS_AN_ANSWER_SOURCES).
                if not visit_dicts:
                    yield (EVENT_STATUS, {"message": f"No '{ct}' cases found"})
                else:
                    yield (EVENT_STATUS, {"message": f"Processing {len(visit_dicts)} cases..."})
                result = self.backend.process_and_cache(
                    self.request,
                    config,
                    opp_id,
                    visit_dicts,
                    skip_raw_store=False,
                )
                yield (EVENT_STATUS, {"message": "Complete!"})
                yield (EVENT_RESULT, result)
                return

            # Stream raw data fetch with progress (unfiltered path)
            yield (EVENT_STATUS, {"message": "Connecting to Connect API..."})
            logger.info(f"[Pipeline/{self.backend_name}] Downloading visit data for opp {opp_id}...")

            yield from self._consume_raw_visits_stream(
                opp_id,
                force_refresh=force_refresh,
                tolerance_pct=tolerance,
                pipeline_id=config.pipeline_id,
                accept_low_count=accept_low_count,
            )
            visit_dicts = None
            visit_count = self._visit_count
            raw_data_already_stored = self._raw_data_already_stored

            # Process with backend.
            # The status message tells the user what's coming because
            # process_and_cache is a single blocking call — once we enter it,
            # the SSE stream stays silent until aggregation finishes. The
            # AGGREGATED stage in particular runs two SQL phases (visit-field
            # extraction ~30s, then per-FLW aggregation that can take 5-10 min
            # on large opps with JOIN+attribution-heavy fields). Without this
            # framing, users on minute 5 of "Processing visits..." rightly
            # wonder if it's hung.
            stage_name = _stage_name(terminal_stage)
            if visit_dicts is None and visit_count is None:
                raise RuntimeError("No data received from API")
            n = visit_count if visit_count is not None else len(visit_dicts)
            if terminal_stage == CacheStage.AGGREGATED:
                msg = (
                    f"Aggregating {n:,} visits to per-{stage_name} summaries — "
                    f"step 1/2 extracts fields (~30s), step 2/2 runs the "
                    f"per-FLW aggregation (5-10 min on large opps with "
                    f"JOIN-heavy schemas)..."
                )
            else:
                msg = f"Processing {n:,} visits to {stage_name}-level results..."
            yield (EVENT_STATUS, {"message": msg})
            logger.info(f"[Pipeline/{self.backend_name}] Processing {n} visits ({stage_name})")

            result = self.backend.process_and_cache(
                self.request,
                config,
                opp_id,
                visit_dicts,
                skip_raw_store=raw_data_already_stored,
                visit_count=visit_count,
            )
            del visit_dicts

            yield (EVENT_STATUS, {"message": "Complete!"})
            logger.info(f"[Pipeline/{self.backend_name}] Complete: {len(result.rows)} rows")

            yield (EVENT_RESULT, result)

        except Exception as e:
            from connect_labs.labs.analysis.backends.sql.cache import CacheConcurrencyError
            from connect_labs.labs.analysis.backends.sql.gdrive_fetcher import GDriveSourceError
            from connect_labs.labs.integrations.commcare.api_client import CCHQ_EXPIRED_MARK, CCHQHeadlessError
            from connect_labs.labs.integrations.connect.export_client import OpportunityNotServedError

            if (
                type(e) is CacheConcurrencyError
                and e.table == STAGE_CACHE_TABLES.get(terminal_stage)
                and not force_refresh
            ):
                # Another run wrote this same result first. The unique key only refuses us once that
                # run has committed all its rows, so they are the answer: serve them. This run began
                # with a cache miss, so rows found now are new; a forced refresh began without looking,
                # and could be handed the old rows it was asked to replace.
                peer_result = _get_cached_for_stage(0)
                if peer_result is not None:
                    logger.warning(f"[Pipeline/{self.backend_name}] Serving the result a parallel run stored: {e}")
                    yield (EVENT_STATUS, {"message": "Complete!"})
                    yield (EVENT_RESULT, peer_result)
                    return

            if (
                isinstance(e, GDriveSourceError | OpportunityNotServedError)
                or CCHQ_EXPIRED_MARK in str(e)
                or (self.cchq_login_checked and isinstance(e, CCHQHeadlessError))
            ):
                # Unauthorized / unshared / unparseable Drive input, a synthetic opportunity
                # labs is not serving, or a viewer who has not connected CommCare HQ (or whose
                # sign-in ran out): the user's to fix, reported to them -- not an engine
                # failure for Sentry.
                logger.warning(f"[Pipeline/{self.backend_name}] {e}")
            else:
                logger.error(f"[Pipeline/{self.backend_name}] Error: {e}", exc_info=True)
                sentry_sdk.capture_exception(e)
            yield (EVENT_ERROR, {"message": str(e), "exception": e})
