"""
Paginated JSON export API client for Connect.

Wraps the `/export/...` v2 endpoints (Accept: application/json; version=2.0).
Handles keyset pagination by following `next` URLs until null.

Usage:
    with ExportAPIClient(base_url, access_token) as client:
        # Stream pages (memory-efficient)
        for page in client.paginate("/export/opportunity/42/user_visits/"):
            process(page)  # page is list[dict]

        # Or materialize everything
        rows = client.fetch_all("/export/opportunity/42/user_data/")
"""

import logging
import re
import sys
import time

import httpx

from connect_labs.utils import request_telemetry

logger = logging.getLogger(__name__)

_OPP_ID_RE = re.compile(r"/opportunity/(\d+)/")


def _export_caller() -> str:
    """``module:function`` of the code that asked for this export: the first
    frame outside this module. With the request path (or Celery task name) the
    audit context already records, it says what triggered a pull from Connect --
    a visit-cache fill, a worker-name lookup, a sampler -- without each of the
    many call sites having to name itself."""
    frame = sys._getframe(1)
    while frame is not None and frame.f_globals.get("__name__") == __name__:
        frame = frame.f_back
    if frame is None:
        return ""
    return f"{frame.f_globals.get('__name__', '?')}:{frame.f_code.co_name}"[:200]


def _record_export_audit(
    endpoint: str,
    row_count: int,
    error: str | None,
    terminated_early: bool = False,
    *,
    cost: dict | None = None,
) -> None:
    """Audit one bulk PHI fetch (visit/user exports). Best-effort, lazy import
    so this module stays importable outside a configured Django context.

    ``terminated_early`` marks a read the caller deliberately cut short (see
    ``paginate(partial_ok=True)``). That is a *successful* partial export, not
    a failure — but the compliance record still needs to show the read stopped
    short of the full dataset, so it is kept in metadata.

    A **successful, complete export that returned zero rows is not recorded**.
    It read no PHI, so it is not an access event, and recording it costs more
    than it is worth: the pulse tail poller re-asks every due cursor every 15s
    (`poll_visit_tail`, #1174) and almost always gets nothing back, so these
    empty reads were **949,775 of its 962,808 export events — 98.6%** over the
    week of 2026-08-11, and about **79% of every row in the audit trail**. That
    buries the human activity the §164.308(a)(1)(ii)(D) review exists to
    surface, under machine polls that touched no data.

    Deliberately NOT skipped, because each of these is a real access event or a
    real signal, whatever the row count:
      - any export that errored (``error``) — an *attempted* read of PHI,
      - any export cut short (``terminated_early``) — the caller saw some of a
        larger dataset, and the record has to say the read was partial,
      - any export that returned rows.

    ``cost`` is what the pull cost and who asked for it, for usage analytics:
    ``caller`` (see ``_export_caller``), ``duration_ms``, ``pages`` (one HTTP
    round trip each), ``bytes`` (response bodies as received), and ``params``
    (the NAMES of the query parameters sent, e.g. a delta fetch's cursor --
    never their values). All opaque, none of it data content.
    """
    if not error and not terminated_early and not row_count:
        return

    try:
        from connect_labs.audit_trail import service
        from connect_labs.audit_trail.models import Action, Outcome

        opp_match = _OPP_ID_RE.search(endpoint)
        resource_type = endpoint.split("?")[0].rstrip("/").rsplit("/", 1)[-1] or "export"
        metadata = {"endpoint": endpoint.split("?")[0][:200], **(cost or {})}
        if error:
            metadata["error"] = error
        if terminated_early:
            metadata["terminated"] = "early"
        service.record(
            Action.EXPORT,
            resource_type=resource_type,
            record_count=row_count,
            opportunity_id=int(opp_match.group(1)) if opp_match else None,
            outcome=Outcome.FAILURE if error else Outcome.SUCCESS,
            metadata=metadata,
        )
    except Exception:  # pragma: no cover - audit must never break exports
        logger.exception("Export audit recording failed (non-fatal)")


VERSION_HEADER = "application/json; version=2.0"
DEFAULT_TIMEOUT = 60.0
# Server defaults to 1000, max 5000. 2500 trades ~2.5x fewer round-trips for
# proportionally larger response payloads and longer per-page latency — still
# well under the 180s timeout used by the streaming backend, and frequent
# enough to keep SSE progress events flowing.
DEFAULT_PAGE_SIZE = 2500


def _status_error_message(status_code: int, url: str) -> str:
    """Turn an HTTP status from the export API into something diagnosable.

    Connect answers "not authorized" and "not found" with the SAME 404, because
    `_get_opportunity_or_404` filters by org membership and raises NotFound on a
    miss. Reporting that as a bare "returned 404" sends the reader hunting for a
    wrong URL when the actual cause is almost always membership — which is
    exactly what happened in #1193, where a 404 on a URL that demonstrably
    exists cost an investigation.

    #1285 fixed this same misreading in the pulse, audit and workflow clients;
    this is the export client, which it did not cover.
    """
    if status_code == 404:
        return (
            f"Export API returned 404 for {url}. NOTE: Connect returns 404 for BOTH "
            "'this does not exist' AND 'you may not read this' — the permission check "
            "filters by org/program membership and raises NotFound on a miss. Before "
            "assuming a bad URL, confirm the token's user has membership in the "
            "owning organization or program."
        )
    if status_code in (401, 403):
        return (
            f"Export API returned {status_code} for {url} — the token is missing, "
            "expired, or lacks the 'export' scope."
        )
    return f"Export API returned {status_code} for {url}"


class ExportAPIError(Exception):
    """Raised when the export API returns an error or pagination fails.

    ``status_code`` is the HTTP status Connect answered with, or None when it gave none.
    """

    def __init__(self, *args, status_code: int | None = None):
        super().__init__(*args)
        self.status_code = status_code


class OpportunityNotServedError(ExportAPIError):
    """A labs-only (synthetic) opportunity labs is not serving, so there is nowhere to read it.

    An `ExportAPIError` so every caller that already handles a failed export handles this.
    Labs' own answer, not a failure: log it at `export_failure_level`, never at ERROR, which
    Sentry and canopy both count as a defect.
    """


def export_failure_level(exc: BaseException) -> int:
    """The level to log a failed export read at: WARNING when labs itself refused it, else ERROR."""
    return logging.WARNING if isinstance(exc, OpportunityNotServedError) else logging.ERROR


class ExportAPIClient:
    """Client for the v2 paginated JSON `/export/...` endpoints."""

    def __init__(
        self,
        base_url: str,
        access_token: str,
        timeout: float = DEFAULT_TIMEOUT,
    ):
        self.base_url = base_url.rstrip("/")
        self.access_token = access_token
        # Response bytes this client has downloaded, for the export audit's cost.
        self.bytes_received = 0
        # follow_redirects=True works around a production bug in dimagi/commcare-connect
        # where gunicorn strips X-Forwarded-Proto (no --forwarded-allow-ips flag), causing
        # `request.scheme` to be 'http' in pagination's get_next_link(). The server then
        # emits `next` URLs with http:// scheme, and the reverse proxy 301-redirects them
        # back to https://. Following redirects here makes pagination robust regardless.
        self.http_client = httpx.Client(
            headers={
                "Authorization": f"Bearer {access_token}",
                "Accept": VERSION_HEADER,
                "Accept-Encoding": "gzip, deflate",
            },
            timeout=timeout,
            follow_redirects=True,
            # Count these against the in-flight request. Without the hooks a
            # paginated export -- one call per page -- reported `outbound_calls: 0`
            # and its whole wait landed in `self_ms`, which reads as "our own
            # Python" and is exactly backwards. Only api_client.py opted in
            # before; a fan-out through this client could never trip the
            # `outbound_fanout` reason.
            event_hooks=request_telemetry.httpx_event_hooks(),
        )

    def close(self):
        if self.http_client is not None:
            self.http_client.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()

    def _resolve_url(self, endpoint: str) -> str:
        """Accept either an absolute path (`/export/...`) or a bare endpoint."""
        if endpoint.startswith("http://") or endpoint.startswith("https://"):
            return endpoint
        if not endpoint.startswith("/"):
            endpoint = "/" + endpoint
        return f"{self.base_url}{endpoint}"

    def paginate(self, endpoint: str, params: dict | None = None, *, partial_ok: bool = False):
        """Audited wrapper around :meth:`_paginate`.

        Counts rows as pages stream through and records one EXPORT audit
        event when the generator finishes, errors, or is abandoned — this is
        the bulk-PHI choke point (visit form JSON, FLW identities).

        Args:
            partial_ok: Declare that this caller may stop consuming before the
                stream is exhausted — it is *sampling*, not exporting the whole
                dataset. Abandoning a generator makes Python throw
                ``GeneratorExit`` into it at the ``yield``, which is
                indistinguishable from a request being torn down mid-download
                (client closed the tab, gateway timed out). Only the caller
                knows which of the two it is, so only the caller can say:

                - ``partial_ok=True``  → early stop is a *successful* partial
                  export, tagged ``metadata["terminated"] == "early"``.
                - ``partial_ok=False`` (default) → an unrequested teardown, and
                  still recorded as a failure.
        """
        rows = pages = 0
        error: str | None = None
        terminated_early = False
        # Read here, at the generator's first step, while the consumer that
        # asked is still on the stack (a ``finally`` run on garbage collection
        # would see an arbitrary one).
        caller = _export_caller()
        started = time.monotonic()
        bytes_before = self.bytes_received
        try:
            for page in self._paginate(endpoint, params=params):
                rows += len(page)
                pages += 1
                yield page
        except GeneratorExit:
            # Consumer stopped early (`break`/`return`) *or* the request died
            # mid-stream. Python cannot tell these apart — `partial_ok` is the
            # caller's declaration of which one this is.
            if partial_ok:
                terminated_early = True
            else:
                error = "GeneratorExit"
            raise
        except BaseException as exc:
            error = type(exc).__name__
            raise
        finally:
            _record_export_audit(
                endpoint,
                rows,
                error,
                terminated_early=terminated_early,
                cost={
                    "caller": caller,
                    "duration_ms": round((time.monotonic() - started) * 1000),
                    "pages": pages,
                    # Counted per client, so two streams interleaved on ONE client
                    # would share a figure; every caller in labs streams one at a time.
                    "bytes": self.bytes_received - bytes_before,
                    "params": sorted(params)[:20] if params else [],
                },
            )

    def _paginate(self, endpoint: str, params: dict | None = None):
        """
        Yield each page's `results` list until the server's `next` is null.

        Args:
            endpoint: Path like `/export/opportunity/42/user_visits/` or full URL.
            params: Initial query parameters (e.g., `{"images": "true"}`). Only
                used for the first request — subsequent requests follow the
                `next` URL verbatim, which already contains all preserved params.

        Yields:
            list[dict]: One list of records per page.

        Raises:
            ExportAPIError: On HTTP error, invalid JSON, or missing `results` key.
        """
        url: str | None = self._resolve_url(endpoint)
        # Inject default page_size only on the first request. The server preserves
        # it in `next` URLs, so subsequent pages keep the same size automatically.
        request_params = dict(params) if params else {}
        request_params.setdefault("page_size", DEFAULT_PAGE_SIZE)

        while url is not None:
            try:
                response = self.http_client.get(url, params=request_params)
                # Bytes on the wire (gzip as sent), not the decoded body; a response
                # built in memory (a test transport) downloaded nothing, so its body.
                self.bytes_received += response.num_bytes_downloaded or len(response.content)
                response.raise_for_status()
            except httpx.HTTPStatusError as e:
                status_code = e.response.status_code
                raise ExportAPIError(_status_error_message(status_code, url), status_code=status_code) from e
            except httpx.HTTPError as e:
                raise ExportAPIError(f"Export API request failed for {url}: {e}") from e

            try:
                payload = response.json()
            except ValueError as e:
                raise ExportAPIError(f"Export API returned invalid JSON for {url}: {e}") from e

            if "results" not in payload:
                raise ExportAPIError(f"Export API response missing 'results' key for {url}: {payload!r}")

            yield payload["results"]

            # Server's `next` already includes preserved params; don't re-pass ours.
            url = payload.get("next")
            # Prod builds `next` URLs as http:// behind its proxy; following
            # them verbatim costs a 301 redirect on every page (doubling
            # round-trips on a 40-page visit crawl). Upgrade the scheme here.
            if url and url.startswith("http://"):
                url = "https://" + url[len("http://") :]
            request_params = None

    def fetch_all(self, endpoint: str, params: dict | None = None) -> list[dict]:
        """Materialize every page into a single list. Convenience for small responses."""
        rows: list[dict] = []
        for page in self.paginate(endpoint, params=params):
            rows.extend(page)
        return rows
