"""
Connect LabsRecord API Client.

Hybrid client. Real Connect opportunities flow over HTTP to production's
``/export/labs_record/`` endpoint. Labs-only synthetic opportunities (opp_ids
>= 10_000 registered in the SyntheticOpportunity table with ``labs_only=True``)
flow into the local ``LabsLocalRecord`` table via the
``labs.synthetic.local_records_backend`` module. The dispatch is invisible to
callers: every method returns the same ``LocalLabsRecord`` wrapper either way.
"""

import functools
import inspect
import logging
import time

import httpx
from django.conf import settings

from connect_labs.audit_trail import service as _audit_service
from connect_labs.audit_trail.models import Action as _AuditAction
from connect_labs.audit_trail.models import Outcome as _AuditOutcome
from connect_labs.labs.models import LocalLabsRecord
from connect_labs.labs.synthetic import local_records_backend as _local_backend
from connect_labs.labs.synthetic.local_records_backend import is_hq_project_scope as _is_hq_project_scope
from connect_labs.labs.synthetic.local_records_backend import is_personal_page_scope as _is_personal_page_scope
from connect_labs.utils import request_telemetry
from connect_labs.workflow.run_codec import RUN_RECORD_TYPE, decode_snapshot, encode_record_data, encode_snapshot
from connect_labs.workflow.run_snapshot_store import (
    EXTERNALIZE_MIN_BYTES,
    REF_KEY,
    SNAPSHOT_KEY,
    SNAPSHOT_RECORD_TYPE,
    SUMMARY_KEY,
    LazyRunData,
    build_summary,
    digest,
    stored_body,
    stored_form,
)

logger = logging.getLogger(__name__)


_BODY_TRUNCATION = 2000

# A read that Connect answers with one of these is asked once more, after a short pause. Not when the first answer
# was slow in coming: asking again then doubles the wait and the load on a server that is already struggling.
_RETRY_STATUSES = frozenset({500, 502, 503, 504})
_RETRY_PAUSE_SECONDS = 0.5
_RETRY_IF_ANSWERED_WITHIN_SECONDS = 10.0

# "No snapshot to prime the returned run record with" (None is a legal snapshot).
_UNSET = object()


def _audited(action):
    """Record an audit event for a client method call (HIPAA access logging).

    Wraps both the production-HTTP and local-synthetic dispatch paths in one
    seam. Events are best-effort — a broken audit pipeline never blocks the
    data operation itself.
    """

    def decorator(fn):
        sig = inspect.signature(fn)

        @functools.wraps(fn)
        def wrapper(self, *args, **kwargs):
            def emit(
                result=None,
                outcome=_AuditOutcome.SUCCESS,
                error: str | None = None,
                upstream_status: int | None = None,
                upstream_error: str | None = None,
            ):
                try:
                    try:
                        bound = sig.bind(self, *args, **kwargs)
                        params = bound.arguments
                    except TypeError:
                        params = {}
                    record_ids = params.get("record_ids")
                    if isinstance(result, list):
                        count = len(result)
                    elif record_ids:
                        count = len(record_ids)
                    elif fn.__name__ == "get_record_by_id":
                        count = 1 if result is not None else 0
                    else:
                        count = None
                    resource_id = params.get("record_id")
                    if resource_id is None and result is not None and not isinstance(result, list):
                        resource_id = getattr(result, "id", None)
                    metadata = {"method": fn.__name__}
                    if params.get("experiment"):
                        metadata["experiment"] = str(params["experiment"])
                    if record_ids:
                        metadata["record_ids"] = list(record_ids)[:100]
                    if error:
                        metadata["error"] = error
                    # The upstream HTTP status and the httpx failure class, never
                    # the response body: this stream is the HIPAA audit trail and
                    # a Connect error body can quote record content.
                    if upstream_status is not None:
                        metadata["upstream_status"] = upstream_status
                    if upstream_error:
                        metadata["upstream_error"] = upstream_error
                    program_id = params.get("program_id") or self.program_id
                    _audit_service.record(
                        action,
                        resource_type=params.get("type") or "labs_record",
                        resource_id=resource_id,
                        record_count=count,
                        opportunity_id=self.opportunity_id,
                        program_id=program_id,
                        organization_id=self.organization_id if isinstance(self.organization_id, int) else None,
                        labs_only=self._is_labs_only(),
                        outcome=outcome,
                        metadata=metadata,
                    )
                except Exception:  # pragma: no cover - audit must never break data access
                    logger.exception("Audit recording failed for %s (non-fatal)", fn.__name__)

            try:
                result = fn(self, *args, **kwargs)
            except Exception as exc:
                emit(
                    outcome=_AuditOutcome.FAILURE,
                    error=type(exc).__name__,
                    upstream_status=getattr(exc, "status_code", None),
                    upstream_error=getattr(exc, "upstream_error", None),
                )
                raise
            emit(result=result)
            return result

        return wrapper

    return decorator


def _needs_child(data) -> bool:
    """Whether a run's (encoded) data carries a snapshot big enough to externalize."""
    if not isinstance(data, dict) or data.get(SNAPSHOT_KEY) is None:
        return False
    if isinstance(data.get(REF_KEY), dict):
        return True
    return len(stored_body(encode_snapshot(data[SNAPSHOT_KEY]))) >= EXTERNALIZE_MIN_BYTES


class LabsAPIError(Exception):
    """Exception raised for Labs API errors.

    For HTTP errors with a response, ``status_code`` and ``body`` carry the
    upstream detail so MCP clients can debug the failure without server log
    access. For pure network errors, both are ``None``.
    """

    def __init__(
        self,
        message: str,
        status_code: int | None = None,
        body: str | None = None,
        upstream_error: str | None = None,
    ):
        super().__init__(message)
        self.status_code = status_code
        self.body = body[:_BODY_TRUNCATION] if body is not None else None
        # httpx class that actually failed (ReadTimeout, ConnectError,
        # HTTPStatusError...). Without it a timeout and a 502 are the same
        # string downstream, which is what made 2177 recorded failures
        # untriageable in the 2026-08-11 telemetry review.
        self.upstream_error = upstream_error


def _wrap_http_error(message: str, exc: httpx.HTTPError) -> LabsAPIError:
    response = getattr(exc, "response", None)
    status_code = response.status_code if response is not None else None
    body = response.text if response is not None else None
    return LabsAPIError(
        message,
        status_code=status_code,
        body=body,
        upstream_error=type(exc).__name__,
    )


def _connect_organization_id(organization_id, *, other_scope: bool) -> int | None:
    """The organisation's number on Connect, or None for one Connect does not have.

    A labs-only organisation's id is its slug (``labs.context._merge_labs_only_opps``), so picking one puts text
    here. Its records are found by opportunity or programme; with neither, a request without the organisation
    would ask Connect for something else, so it is refused.
    """
    if organization_id is None:
        return None
    try:
        return int(organization_id)
    except ValueError:
        if other_scope:
            return None
        raise LabsAPIError(
            f"The organisation '{organization_id}' exists only in Labs. Pick one of its programs or opportunities.",
            status_code=400,
        ) from None


class LabsRecordAPIClient:
    """API client for production LabsRecord endpoints.

    This client makes HTTP calls to production's data_export API endpoints
    and returns LocalLabsRecord instances. No local database storage.
    """

    def __init__(
        self,
        access_token: str,
        opportunity_id: int | None = None,
        organization_id: int | None = None,
        program_id: int | None = None,
    ):
        """Initialize API client.

        Args:
            access_token: OAuth Bearer token for production API
            opportunity_id: Optional opportunity ID for scoped API requests
            organization_id: Optional organization ID for scoped API requests
            program_id: Optional program ID for scoped API requests

        Note: At least one of opportunity_id, organization_id, or program_id should be provided.
        """
        self.access_token = access_token
        # Coerce scope ids to int: callers (MCP args, URL params) may pass them as
        # strings, and downstream int comparisons (e.g. is_labs_only_program_id's
        # `program_id < LABS_ONLY_OPP_ID_FLOOR`) raise TypeError on a str.
        self.opportunity_id = int(opportunity_id) if opportunity_id is not None else None
        self.organization_id = _connect_organization_id(
            organization_id, other_scope=opportunity_id is not None or program_id is not None
        )
        self.program_id = int(program_id) if program_id is not None else None
        self.base_url = settings.CONNECT_PRODUCTION_URL.rstrip("/")
        self.http_client = httpx.Client(
            headers={"Authorization": f"Bearer {self.access_token}"},
            timeout=120.0,
            # Count every call against the in-flight request so a fan-out shows up
            # as one telemetry line instead of thousands of httpx INFO lines. This
            # is the client that issued ~139 sequential calls per page open in the
            # 2026-07-29 incident. No-op outside a request (Celery, shell).
            event_hooks=request_telemetry.httpx_event_hooks(),
        )

    def close(self):
        """Close HTTP client."""
        if self.http_client:
            self.http_client.close()

    def _get(self, url: str, params: dict) -> httpx.Response:
        """GET, asked a second time when Connect fails briefly. For reads only: a write may have been applied.

        The caller handles the last answer, so a failure that lasts is raised and logged as an error as usual.
        """
        started = time.monotonic()
        response = self.http_client.get(url, params=params)
        if response.status_code in _RETRY_STATUSES and time.monotonic() - started < _RETRY_IF_ANSWERED_WITHIN_SECONDS:
            logger.warning("Connect answered %s to a record read; asking once more", response.status_code)
            time.sleep(_RETRY_PAUSE_SECONDS)
            response = self.http_client.get(url, params=params)
        return response

    def _effective_opportunity_id(self, opportunity_id: int | None = None) -> int | None:
        """Resolve the opportunity_id used for dispatch — caller arg wins, then client init."""
        return opportunity_id if opportunity_id is not None else self.opportunity_id

    #: Set by ``BaseDataAccess`` on a personal page's client for someone who may open the page
    #: but not change it (workflow/personal_pages.py): every write is refused with this reason.
    read_only_reason: str | None = None

    def _refuse_if_read_only(self) -> None:
        if self.read_only_reason:
            raise LabsAPIError(self.read_only_reason, status_code=403)

    def _is_labs_only(self, opportunity_id: int | None = None) -> bool:
        effective = self._effective_opportunity_id(opportunity_id)
        if (
            _local_backend.is_labs_only_opportunity_id(effective)
            or _is_hq_project_scope(effective)
            or _is_personal_page_scope(effective)
        ):
            return True
        # Program-scoped requests with no opportunity selected (e.g. the Workflows
        # list for a synthetic program) must also dispatch to the local backend —
        # otherwise they fall through to production Connect and 404.
        return _local_backend.is_labs_only_program_id(self.program_id)

    def __enter__(self):
        """Context manager entry."""
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        """Context manager exit - close client."""
        self.close()

    @_audited(_AuditAction.LIST)
    def get_records(
        self,
        experiment: str | None = None,
        type: str | None = None,
        username: str | None = None,
        organization_id: str | None = None,
        program_id: int | None = None,
        labs_record_id: int | None = None,
        model_class: type[LocalLabsRecord] | None = None,
        public: bool | None = None,
        opportunity_id: int | None = None,
        **data_filters,
    ) -> list[LocalLabsRecord]:
        """Fetch records from production API.

        Args:
            experiment: Optional experiment name filter (e.g., 'audit', 'tasks', 'solicitations')
            type: Optional record type filter (e.g., 'AuditSession', 'Task')
            username: Filter by username
            organization_id: Filter by organization slug/ID
            program_id: Filter by program ID
            labs_record_id: Filter by parent record ID
            model_class: Optional proxy model class to instantiate (e.g., AuditSessionRecord)
            public: Filter by public flag (True = public records queryable without scope)
            opportunity_id: Override the client's opportunity scope for this one call.
                Lets a caller sweep several opportunity scopes on a SINGLE client --
                one connection pool, HTTP keep-alive, one TLS handshake -- instead of
                constructing a client per opportunity. Mirrors the override
                ``get_record_by_id`` already takes, for the same reason.
            **data_filters: Additional filters for JSON data fields

        Returns:
            List of LocalLabsRecord instances (or proxy model instances if model_class provided)

        Raises:
            LabsAPIError: If API request fails
        """
        if self._is_labs_only(opportunity_id):
            return self._attach_snapshot_loaders(
                _local_backend.get_records(
                    opportunity_id=self._effective_opportunity_id(opportunity_id),
                    experiment=experiment,
                    type=type,
                    username=username,
                    program_id=program_id or self.program_id,
                    organization_id=organization_id if isinstance(organization_id, int) else self.organization_id,
                    labs_record_id=labs_record_id,
                    model_class=model_class,
                    public=public,
                    **data_filters,
                )
            )
        try:
            # Build query parameters
            params = {}

            # Add optional filters
            if experiment:
                params["experiment"] = experiment
            if type:
                params["type"] = type

            # Add username filter if provided
            if username:
                params["username"] = username

            # Handle public filter:
            # When public=True, we DON'T add scope params and DON'T send public param
            # The server automatically filters for public records when no scope is provided
            # When public=False or None, we use scope params as normal
            skip_scope = public is True

            # Add scope filters from client initialization or method parameters
            # NOTE: organization_id must be an integer ID, not a slug
            # labs_context now provides integer IDs extracted from OAuth data
            # Skip scope params when requesting public records
            if not skip_scope:
                if organization_id and isinstance(organization_id, int):
                    params["organization_id"] = organization_id
                elif self.organization_id and isinstance(self.organization_id, int):
                    params["organization_id"] = self.organization_id
                # An EXPLICIT opportunity_id is a deliberate re-scope of this one
                # call, so it replaces the client's ambient program scope rather
                # than stacking on it. The production API AND-filters every scope
                # param it is given, so sending both returns an opportunity-owned
                # record as "not found" -- the same trap BaseDataAccess.__init__
                # documents for the session-context case.
                if opportunity_id is None:
                    if program_id:
                        params["program_id"] = program_id
                    elif self.program_id:
                        params["program_id"] = self.program_id
                effective_opportunity_id = self._effective_opportunity_id(opportunity_id)
                if effective_opportunity_id:
                    params["opportunity_id"] = effective_opportunity_id
            if labs_record_id:
                params["labs_record_id"] = labs_record_id

            # Add data filters (for JSON field queries)
            for key, value in data_filters.items():
                params[f"data__{key}"] = value

            # Make API request to new endpoint (no opportunity_id in URL)
            url = f"{self.base_url}/export/labs_record/"
            logger.debug(f"GET {url} with params: {params}")

            response = self._get(url, params)
            response.raise_for_status()

            # Deserialize to LocalLabsRecord instances (or proxy model if specified)
            records_data = response.json()
            record_class = model_class if model_class else LocalLabsRecord
            return self._attach_snapshot_loaders([record_class(item) for item in records_data])

        except httpx.HTTPError as e:
            if isinstance(e, httpx.HTTPStatusError) and e.response.status_code == 404:
                # An answer, as in get_record_by_id: this scope is not there, or not this person's to read.
                logger.info("No records served for this scope")
            else:
                logger.error(f"Failed to fetch records: {e}", exc_info=True)
            raise _wrap_http_error(f"Failed to fetch records from production API: {e}", e) from e

    @_audited(_AuditAction.READ)
    def get_record_by_id(
        self,
        record_id: int,
        experiment: str | None = None,
        type: str | None = None,
        model_class: type[LocalLabsRecord] | None = None,
        opportunity_id: int | None = None,
        organization_id: int | None = None,
        program_id: int | None = None,
    ) -> LocalLabsRecord | None:
        """Get a single record by ID.

        `organization_id` / `program_id` override the client's scope for this one
        call, exactly as `opportunity_id` does: the override is the ONLY scope sent.
        That is what lets a workflow owned by an opportunity read a record owned by
        its ORGANIZATION -- reads are an exact scope match, not hierarchical, so
        without it a registry shared across an org could be listed but never bound.

        Uses server-side id filtering for O(1) lookup instead of fetching
        all records and scanning.

        Args:
            record_id: Record ID
            experiment: Optional experiment name filter (optimization hint)
            type: Optional record type filter (optimization hint)
            model_class: Optional proxy model class to instantiate
            opportunity_id: Override the client's opportunity scope for this one
                call. Lets a caller sweep several opportunity scopes on a SINGLE
                client — one connection pool, HTTP keep-alive, one TLS handshake
                — instead of constructing a client (and paying a fresh TLS
                handshake) per opportunity. See AuditDataAccess.get_audit_session.

        Returns:
            LocalLabsRecord instance (or proxy model) or None if not found
        """
        effective_opportunity_id = self._effective_opportunity_id(opportunity_id)
        # An org/program override names a record in real Connect: those scopes are
        # integers there, and labs-only (synthetic) records are addressed by opportunity.
        home_override = opportunity_id is None and (organization_id is not None or program_id is not None)

        # ...EXCEPT a labs-only PROGRAM, which exists only in the labs DB. Connect's
        # labs_record export has never heard of it, so sending it there 404s: a
        # registry created in a synthetic program listed fine (the list read goes
        # local) but could not be bound by {registry_id, program_id} (#2072).
        if (
            home_override
            and program_id is not None
            and organization_id is None
            and _local_backend.is_labs_only_program_id(program_id)
        ):
            return self._attach_snapshot_loader(
                _local_backend.get_record_by_id(
                    record_id=record_id,
                    program_id=int(program_id),
                    experiment=experiment,
                    type=type,
                    model_class=model_class,
                )
            )

        if not home_override and self._is_labs_only(opportunity_id):
            return self._attach_snapshot_loader(
                _local_backend.get_record_by_id(
                    record_id=record_id,
                    opportunity_id=effective_opportunity_id,
                    experiment=experiment,
                    type=type,
                    model_class=model_class,
                    # With no opportunity, the programme is the only scope: without it
                    # the lookup was by global id across every labs-only tenant.
                    within_program=self.program_id if effective_opportunity_id is None else None,
                )
            )
        try:
            url = f"{self.base_url}/export/labs_record/"
            params = {"id": record_id}
            if experiment:
                params["experiment"] = experiment
            if type:
                params["type"] = type

            # Include scope params so the API can authorize access to non-public records.
            # When an explicit opportunity_id override is given it is the ONLY scope sent:
            # the server's GET handler picks the first scope param it finds (opportunity,
            # then program, then org) and filters on it literally, so leaking this client's
            # program/org scope alongside an overridden opportunity would silently query
            # the wrong scope.
            if opportunity_id is not None:
                params["opportunity_id"] = effective_opportunity_id
            elif program_id is not None:
                params["program_id"] = int(program_id)
            elif organization_id is not None:
                params["organization_id"] = int(organization_id)
            else:
                if self.organization_id and isinstance(self.organization_id, int):
                    params["organization_id"] = self.organization_id
                if self.program_id:
                    params["program_id"] = self.program_id
                if self.opportunity_id:
                    params["opportunity_id"] = self.opportunity_id

            response = self._get(url, params)
            response.raise_for_status()

            records_data = response.json()
            if records_data:
                record_class = model_class if model_class else LocalLabsRecord
                return self._attach_snapshot_loader(record_class(records_data[0]))
            return None

        except httpx.HTTPError as e:
            if isinstance(e, httpx.HTTPStatusError) and e.response.status_code == 404:
                # An answer, not a fault: readers look in a scope and fall back to another,
                # and the raise below tells a caller that minds.
                logger.info(f"Record {record_id} not found in this scope")
            else:
                logger.error(f"Failed to fetch record {record_id}: {e}", exc_info=True)
            raise _wrap_http_error(f"Failed to fetch record {record_id}: {e}", e) from e

    @_audited(_AuditAction.READ)
    def get_public_record_by_id(
        self,
        record_id: int,
        experiment: str | None = None,
        type: str | None = None,
        model_class: type[LocalLabsRecord] | None = None,
    ) -> LocalLabsRecord | None:
        """A PUBLIC record, read from production Connect with no scope at all.

        This is what "shared" has to mean for something referenced across scopes: a
        record its owner marked public, readable by anyone signed in, whatever their
        memberships -- while writes still need the owner's scope. It always goes to
        production, even from a labs-only (synthetic) client: public records are
        production's, and routing by the client's own scope would look in the local
        store and find nothing.

        With no scope the server answers public records only, so asking by id cannot
        leak a private one. If the by-id form returns nothing, it falls back to the
        public listing filtered by id -- the read `copy_workflow` already relies on.
        """
        from connect_labs.hqdata.scope import is_hq_scope

        if is_hq_scope(self.opportunity_id):
            return None  # a CommCare project holds no public records, and has no Connect token to ask with
        url = f"{self.base_url}/export/labs_record/"
        base = {k: v for k, v in (("experiment", experiment), ("type", type)) if v}
        record_class = model_class if model_class else LocalLabsRecord
        try:
            try:
                response = self.http_client.get(url, params={"id": record_id, **base})
                response.raise_for_status()
                hit = next((r for r in response.json() or [] if r.get("id") == record_id), None)
            except httpx.HTTPStatusError:
                hit = None
            if hit is None:
                response = self._get(url, base)
                response.raise_for_status()
                hit = next((r for r in response.json() or [] if r.get("id") == record_id), None)
            return self._attach_snapshot_loader(record_class(hit)) if hit else None
        except httpx.HTTPError as e:
            logger.error(f"Failed to fetch public record {record_id}: {e}", exc_info=True)
            raise _wrap_http_error(f"Failed to fetch public record {record_id}: {e}", e) from e

    @_audited(_AuditAction.CREATE)
    def create_record(
        self,
        experiment: str,
        type: str,
        data: dict,
        username: str | None = None,
        program_id: int | None = None,
        labs_record_id: int | None = None,
        public: bool = False,
    ) -> LocalLabsRecord:
        """Create a new record in production.

        Args:
            experiment: Experiment name
            type: Record type
            data: JSON data to store
            username: Username to associate record with
            program_id: Program ID
            labs_record_id: Parent record ID
            public: Whether record is publicly queryable without scope

        Returns:
            Created LocalLabsRecord instance

        Raises:
            LabsAPIError: If API request fails
        """
        if type == RUN_RECORD_TYPE:
            data = stored_form(data)
        # Storage format for a workflow run's snapshot (no-op for other types).
        data = encode_record_data(type, data)
        record = self._create_record_raw(
            experiment=experiment,
            type=type,
            data=data,
            username=username,
            program_id=program_id,
            labs_record_id=labs_record_id,
            public=public,
        )
        if type == RUN_RECORD_TYPE and _needs_child(data):
            # A run created WITH a large snapshot (seeders, the mbw adapter, direct
            # client writers -- the DAO creates runs in_progress, without one). It
            # was just written inline, so a failure from here on leaves a complete
            # legacy-shaped run rather than one missing its snapshot; the update
            # moves the snapshot into a child and re-writes the run with the ref.
            return self.update_record(
                record.id,
                experiment=experiment,
                type=type,
                data=data,
                current_record=record,
                _child_absent=True,
            )
        return self._attach_snapshot_loader(record)

    def _create_record_raw(
        self,
        *,
        experiment: str,
        type: str,
        data: dict,
        username: str | None,
        program_id: int | None,
        labs_record_id: int | None,
        public: bool,
    ) -> LocalLabsRecord:
        self._refuse_if_read_only()
        if self._is_labs_only():
            return _local_backend.create_record(
                opportunity_id=self.opportunity_id,
                experiment=experiment,
                type=type,
                data=data,
                username=username,
                program_id=program_id or self.program_id,
                organization_id=self.organization_id if isinstance(self.organization_id, int) else None,
                labs_record_id=labs_record_id,
                public=public,
            )
        payload = {
            "experiment": experiment,
            "type": type,
            "data": data,
            "public": public,
        }

        if username:
            payload["username"] = username
        if program_id:
            payload["program_id"] = program_id
        elif self.program_id:
            payload["program_id"] = self.program_id
        # Only include organization_id if it's an integer ID, not a slug
        if self.organization_id and isinstance(self.organization_id, int):
            payload["organization_id"] = self.organization_id
        if self.opportunity_id:
            payload["opportunity_id"] = self.opportunity_id
        if labs_record_id:
            payload["labs_record_id"] = labs_record_id

        try:
            url = f"{self.base_url}/export/labs_record/"
            logger.debug(f"POST {url} payload: {payload}")

            response = self.http_client.post(url, json=[payload])
            if response.status_code >= 400:
                logger.error(f"API error response ({response.status_code}): {response.text[:1000]}")
            response.raise_for_status()

            result = response.json()
            if not result:
                raise LabsAPIError("API returned empty response after create")

            return LocalLabsRecord(result[0])

        except httpx.HTTPError as e:
            logger.error(f"Failed to create record: {e}", exc_info=True)
            raise _wrap_http_error(f"Failed to create record in production API: {e}", e) from e

    @_audited(_AuditAction.UPDATE)
    def update_record(
        self,
        record_id: int,
        experiment: str,
        type: str,
        data: dict,
        username: str | None = None,
        program_id: int | None = None,
        labs_record_id: int | None = None,
        public: bool | None = None,
        current_record: LocalLabsRecord | None = None,
        _child_absent: bool = False,
    ) -> LocalLabsRecord:
        """Update an existing record in production (upsert).

        Args:
            record_id: ID of record to update
            experiment: Experiment name (required to fetch current record)
            type: Record type (required to fetch current record)
            data: New JSON data
            username: Updated username
            program_id: Updated program ID
            labs_record_id: Updated parent record ID
            public: Whether record is publicly queryable without scope (for sharing)
            current_record: Optional pre-fetched record (avoids redundant API call)

        Returns:
            Updated LocalLabsRecord instance

        Raises:
            LabsAPIError: If API request fails
        """
        self._refuse_if_read_only()
        if current_record is not None and current_record.id != record_id:
            logger.warning(
                f"current_record.id ({current_record.id}) != record_id ({record_id}); "
                f"ignoring current_record and fetching fresh"
            )
            current_record = None
        primed = _UNSET
        if type == RUN_RECORD_TYPE:
            # A large snapshot moves to (or stays in) its child record; see
            # workflow/run_snapshot_store.py.
            data, primed, current_record = self._prepare_run_write(
                record_id, experiment, data, current_record, child_absent=_child_absent
            )
        # Storage format for a workflow run's snapshot (no-op for other types).
        data = encode_record_data(type, data)
        if self._is_labs_only():
            record = _local_backend.update_record(
                record_id=record_id,
                opportunity_id=self.opportunity_id,
                experiment=experiment,
                type=type,
                data=data,
                username=username,
                program_id=program_id or self.program_id,
                organization_id=self.organization_id if isinstance(self.organization_id, int) else None,
                labs_record_id=labs_record_id,
                public=public,
                scope_program_id=self.program_id,
            )
            return self._finish_run_record(record, primed)
        # Use provided record or fetch current to read metadata
        current = current_record or self.get_record_by_id(record_id, experiment=experiment, type=type)
        if not current:
            raise LabsAPIError(f"Record {record_id} not found")

        payload = {
            "id": record_id,
            "experiment": current.experiment,
            "type": current.type,
            "data": data,
        }

        if username is not None:
            payload["username"] = username
        elif current.username:
            payload["username"] = current.username

        # Add scope identifiers from current record or client initialization
        if program_id is not None:
            payload["program_id"] = program_id
        elif current.program_id:
            payload["program_id"] = current.program_id
        elif self.program_id:
            payload["program_id"] = self.program_id

        # Only include organization_id if it's an integer ID, not a slug
        if current.organization_id and isinstance(current.organization_id, int):
            payload["organization_id"] = current.organization_id
        elif self.organization_id and isinstance(self.organization_id, int):
            payload["organization_id"] = self.organization_id

        if current.opportunity_id:
            payload["opportunity_id"] = current.opportunity_id
        elif self.opportunity_id:
            payload["opportunity_id"] = self.opportunity_id

        if labs_record_id is not None:
            payload["labs_record_id"] = labs_record_id
        elif current.labs_record_id:
            payload["labs_record_id"] = current.labs_record_id

        # Set public flag for sharing/unsharing (ACL control)
        if public is not None:
            payload["public"] = public

        try:
            url = f"{self.base_url}/export/labs_record/"
            logger.info(f"POST {url} (update)")

            response = self.http_client.post(url, json=[payload])
            response.raise_for_status()

            result = response.json()
            if not result:
                raise LabsAPIError("API returned empty response after update")

            return self._finish_run_record(LocalLabsRecord(result[0]), primed)

        except httpx.HTTPError as e:
            logger.error(f"Failed to update record: {e}", exc_info=True)
            raise _wrap_http_error(f"Failed to update record in production API: {e}", e) from e

    # ─── A run's snapshot in a child record (workflow/run_snapshot_store.py) ──

    def _attach_snapshot_loaders(self, records: list[LocalLabsRecord]) -> list[LocalLabsRecord]:
        for record in records:
            self._attach_snapshot_loader(record)
        return records

    def _attach_snapshot_loader(self, record: LocalLabsRecord | None) -> LocalLabsRecord | None:
        """Read boundary: a run whose snapshot is in a child gets a `LazyRunData`.

        Nothing is fetched here. The loader fetches the child by id the first time
        the snapshot itself is asked for -- so a listing of runs costs no child
        reads, and a run page costs exactly one.
        """
        if record is None or record.type != RUN_RECORD_TYPE:
            return record
        data = record.data
        if (
            isinstance(data, dict)
            and not isinstance(data, LazyRunData)
            and SNAPSHOT_KEY not in data
            and isinstance(data.get(REF_KEY), dict)
        ):
            record.data = LazyRunData(data, self._snapshot_loader(record))
        return record

    def _snapshot_loader(self, record: LocalLabsRecord):
        child_id = record.data[REF_KEY].get("record_id")
        run_id, experiment = record.id, record.experiment
        scope = (record.opportunity_id, record.program_id, record.organization_id)

        def load():
            # Readers routinely close the DAO before touching the runs it listed
            # (run_history_api does), so the loader cannot assume this client is
            # still open; a closed one is replaced by a same-scoped one for the read.
            client = self
            if self.http_client.is_closed:
                client = LabsRecordAPIClient(
                    self.access_token,
                    opportunity_id=self.opportunity_id,
                    organization_id=self.organization_id,
                    program_id=self.program_id,
                )
            try:
                child = client._get_snapshot_child(child_id, experiment, scope)
            finally:
                if client is not self:
                    client.close()
            if child is None:
                logger.error("Run %s points at snapshot record %s, which was not found", run_id, child_id)
                return None
            return decode_snapshot((child.data or {}).get(SNAPSHOT_KEY))

        return load

    def _get_snapshot_child(self, child_id, experiment: str, scope: tuple) -> LocalLabsRecord | None:
        """The child, read in its RUN's scope -- which is not necessarily this
        client's: a program-scoped DAO lists opportunity-owned runs."""
        opportunity_id, program_id, organization_id = scope
        kwargs: dict = {}
        if opportunity_id:
            kwargs["opportunity_id"] = opportunity_id
        elif program_id:
            kwargs["program_id"] = program_id
        elif isinstance(organization_id, int):
            kwargs["organization_id"] = organization_id
        return self.get_record_by_id(child_id, experiment=experiment, type=SNAPSHOT_RECORD_TYPE, **kwargs)

    def _prepare_run_write(self, run_id: int, experiment: str, data, scope_record, *, child_absent: bool = False):
        """Write boundary for a workflow run. Returns `(data, primed, scope_record)`.

        * no snapshot in `data` -> written as given (a `snapshot_ref` rides along,
          so a rename of an externalized run never touches its child);
        * a snapshot under `EXTERNALIZE_MIN_BYTES` and no existing ref -> inline,
          exactly as before;
        * otherwise -> the child is created or updated (skipped when the content
          hash equals the ref's: rename_run / update_run_state re-write the whole
          `data`), and the run is written with `snapshot_ref` + `snapshot_summary`
          in place of `snapshot`.

        `primed` is the decoded snapshot, so the returned record needs no fetch.
        """
        data = stored_form(data)
        if not isinstance(data, dict) or data.get(SNAPSHOT_KEY) is None:
            return data, _UNSET, scope_record
        snapshot = data[SNAPSHOT_KEY]
        ref = data.get(REF_KEY) if isinstance(data.get(REF_KEY), dict) else None
        encoded = encode_snapshot(snapshot)
        body = stored_body(encoded)
        if ref is None and len(body) < EXTERNALIZE_MIN_BYTES:
            return data, _UNSET, scope_record
        sha = digest(body)
        child_id = ref.get("record_id") if ref else None
        unchanged = bool(child_id) and ref.get("sha256") == sha
        if not unchanged:
            if scope_record is None:
                scope_record = self.get_record_by_id(run_id, experiment=experiment, type=RUN_RECORD_TYPE)
                if scope_record is None:
                    raise LabsAPIError(f"Record {run_id} not found")
            try:
                if child_id is None and not child_absent:
                    # A retry after a child write whose run write then failed: reuse it.
                    child_id = self._find_snapshot_child(run_id, experiment, scope_record)
                child_id = self._write_snapshot_child(child_id, run_id, experiment, encoded, scope_record).id
            except Exception:  # noqa: BLE001 -- a save must never fail because the child could not be written
                # Store the snapshot INLINE, exactly as before this module existed:
                # the run is complete and correct, only its listing stays heavy. An
                # earlier child, if any, is left for the run's delete to cascade.
                logger.warning("run %s: snapshot child write failed; storing inline", run_id, exc_info=True)
                inline = {k: v for k, v in data.items() if k not in (REF_KEY, SUMMARY_KEY)}
                return inline, _UNSET, scope_record
        decoded = decode_snapshot(snapshot)
        summary = data.get(SUMMARY_KEY)
        if not (unchanged and isinstance(summary, dict)):
            summary = build_summary(decoded)
        out = {k: v for k, v in data.items() if k != SNAPSHOT_KEY}
        out[REF_KEY] = {"record_id": child_id, "bytes": len(body), "sha256": sha}
        out[SUMMARY_KEY] = summary
        return out, decoded, scope_record

    def _finish_run_record(self, record: LocalLabsRecord, primed) -> LocalLabsRecord:
        if primed is not _UNSET and record.type == RUN_RECORD_TYPE and isinstance(record.data, dict):
            record.data = {**stored_form(record.data), SNAPSHOT_KEY: primed}
            return record
        return self._attach_snapshot_loader(record)

    def _find_snapshot_child(self, run_id: int, experiment: str, scope_record) -> int | None:
        kwargs = {"opportunity_id": scope_record.opportunity_id} if scope_record.opportunity_id else {}
        children = self.get_records(experiment=experiment, type=SNAPSHOT_RECORD_TYPE, labs_record_id=run_id, **kwargs)
        return min((c.id for c in children if c.labs_record_id == run_id), default=None)

    def _write_snapshot_child(self, child_id, run_id: int, experiment: str, encoded, scope_record):
        data = {SNAPSHOT_KEY: encoded}
        if child_id is None:
            return self.create_child_record(
                parent=scope_record, experiment=experiment, type=SNAPSHOT_RECORD_TYPE, data=data
            )
        # The update needs the child's scope, which is its run's: hand it over rather
        # than letting update_record GET the child -- that would download the very
        # snapshot being replaced.
        current = LocalLabsRecord(
            {
                "id": child_id,
                "experiment": experiment,
                "type": SNAPSHOT_RECORD_TYPE,
                "data": {},
                "username": scope_record.username,
                "opportunity_id": scope_record.opportunity_id,
                "organization_id": scope_record.organization_id,
                "program_id": scope_record.program_id,
                "labs_record_id": run_id,
            }
        )
        return self.update_record(
            child_id,
            experiment=experiment,
            type=SNAPSHOT_RECORD_TYPE,
            data=data,
            labs_record_id=run_id,
            current_record=current,
        )

    @_audited(_AuditAction.CREATE)
    def create_child_record(
        self, parent: LocalLabsRecord, experiment: str, type: str, data: dict, public: bool = False
    ) -> LocalLabsRecord:
        """Create a record whose parent is `parent` and whose SCOPE is the parent's.

        `create_record` stamps THIS client's scope, which is not always the parent's
        (a program-scoped DAO writes opportunity-owned runs). A child in another scope
        would be unreadable from where its parent is read.
        """
        self._refuse_if_read_only()
        opportunity_id = parent.opportunity_id or self.opportunity_id
        program_id = parent.program_id or self.program_id
        organization_id = parent.organization_id if isinstance(parent.organization_id, int) else self.organization_id
        if self._is_labs_only(opportunity_id) or (
            opportunity_id is None and _local_backend.is_labs_only_program_id(program_id)
        ):
            return _local_backend.create_record(
                opportunity_id=opportunity_id,
                experiment=experiment,
                type=type,
                data=data,
                username=parent.username,
                program_id=program_id,
                organization_id=organization_id if isinstance(organization_id, int) else None,
                labs_record_id=parent.id,
                public=public,
            )
        payload = {"experiment": experiment, "type": type, "data": data, "public": public, "labs_record_id": parent.id}
        if parent.username:
            payload["username"] = parent.username
        if program_id:
            payload["program_id"] = program_id
        if organization_id and isinstance(organization_id, int):
            payload["organization_id"] = organization_id
        if opportunity_id:
            payload["opportunity_id"] = opportunity_id
        try:
            response = self.http_client.post(f"{self.base_url}/export/labs_record/", json=[payload])
            if response.status_code >= 400:
                logger.error(f"API error response ({response.status_code}): {response.text[:1000]}")
            response.raise_for_status()
            result = response.json()
            if not result:
                raise LabsAPIError("API returned empty response after create")
            return LocalLabsRecord(result[0])
        except httpx.HTTPError as e:
            logger.error(f"Failed to create child record: {e}", exc_info=True)
            raise _wrap_http_error(f"Failed to create child record in production API: {e}", e) from e

    def delete_record(self, record_id: int) -> None:
        """Delete a single record.

        Args:
            record_id: ID of record to delete

        Raises:
            LabsAPIError: If API request fails
        """
        self.delete_records([record_id])

    @_audited(_AuditAction.DELETE)
    def delete_records(self, record_ids: list[int]) -> None:
        """Delete multiple records.

        Args:
            record_ids: List of record IDs to delete

        Raises:
            LabsAPIError: If API request fails
        """
        if not record_ids:
            return
        self._refuse_if_read_only()

        if self._is_labs_only():
            # Scope the delete to this client's own labs-only opp/program so a
            # client scoped to one tenant can't delete another tenant's records
            # by id (the local backend has no membership check behind it).
            _local_backend.delete_records(
                record_ids=record_ids,
                opportunity_id=self.opportunity_id,
                program_id=self.program_id,
            )
            return

        try:
            payload = [{"id": record_id} for record_id in record_ids]

            url = f"{self.base_url}/export/labs_record/"
            logger.info(f"DELETE {url} with {len(record_ids)} record(s)")

            response = self.http_client.request("DELETE", url, json=payload)
            response.raise_for_status()

        except httpx.HTTPError as e:
            logger.error(f"Failed to delete records: {e}", exc_info=True)
            raise _wrap_http_error(f"Failed to delete records in production API: {e}", e) from e
