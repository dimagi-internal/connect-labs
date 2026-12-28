"""
CommCare HQ API Client.

Provides access to CommCare Case API v2 for fetching case data.
"""

import logging
import time
from collections.abc import Callable, Iterator
from urllib.parse import urlparse

import httpx
from django.conf import settings
from django.http import HttpRequest
from django.utils import timezone

logger = logging.getLogger(__name__)

# HQ's form list sorts newest-first unless told otherwise
# (XFormInstanceResource: .order_by('-received_on')) and pages by offset. On a
# live domain every form submitted mid-walk then lands at offset 0 and pushes the
# last form of page k onto page k+1, so a long walk sees duplicates. Those aborted
# whole 45k-form cache writes on the unique visit_id key, and every view re-walked
# HQ (#1958). Ascending order appends new submissions at the end instead. HQ carries
# the param into meta.next, and `order_by` replaces the default sort; it does not
# add to it.
FORM_LIST_ORDER_BY = "received_on"


#: Extra tries of one page of a case download after an HQ server error or a network error, and the
#: pause before each. One HQ 500 on any of ~200 pages used to fail a whole download (MBW, 4 Dec 2026).
CASE_PAGE_RETRY_SECONDS = (2, 10)


def _pause(seconds: float) -> None:
    time.sleep(seconds)


def _latest_sighting(cases: list[dict]) -> list[dict]:
    """One case per id: the LAST copy seen (the newer version), at the place it was first seen.

    HQ's case cursor pages by ``indexed_on``. A case updated during the walk is re-indexed and comes
    round again on a later page, and one repeated id made the raw cache refuse the whole set
    (DuplicateSourceVisitsError: MBW pipeline 26666, 1 repeat in 197,816 cases, 4 Dec 2026).
    """
    latest: dict = {}
    order: list = []
    unkeyed = []
    for case in cases:
        key = case.get("case_id")
        if key is None:
            unkeyed.append(case)
            continue
        if key not in latest:
            order.append(key)
        latest[key] = case
    if len(order) + len(unkeyed) < len(cases):
        logger.warning(
            f"[cases] {len(cases) - len(order) - len(unkeyed)} case(s) returned again on a later page "
            "(updated during the download); kept the newer copy"
        )
    return [latest[k] for k in order] + unkeyed


def _first_sighting(forms: list[dict], seen: set) -> list[dict]:
    """Drop forms already yielded earlier in this walk; record the rest as seen.

    The ascending order above stops the common duplicate. This is the safety net
    for anything it misses: a repeated form costs one skipped row, not an aborted
    cache write.
    """
    fresh = []
    for form in forms:
        form_id = form.get("id")
        if form_id is not None:
            if form_id in seen:
                continue
            seen.add(form_id)
        fresh.append(form)
    if len(fresh) < len(forms):
        logger.warning(f"[forms] Skipped {len(forms) - len(fresh)} form(s) already returned on an earlier page")
    return fresh


class CCHQAuthError(Exception):
    """
    CommCare HQ rejected the request with an auth-related status (401/403)
    that survived a token-refresh-and-retry attempt.

    This is *distinct* from a generic HTTP error: callers should treat it
    as a signal that the user needs to re-authorize CommCare access, not
    swallow it as "no data available". Surfacing this in the UI is the
    whole reason it exists — V1/V2 used to silently return 0 forms when
    CCHQ rejected the call, leaving users to wonder why their dashboards
    were empty.
    """

    def __init__(self, message: str, *, status_code: int | None = None, domain: str | None = None):
        if CCHQ_REAUTH_MARK not in message:
            message = f"{message.rstrip()} {CCHQ_REAUTH_MARK} access."
        super().__init__(message)
        self.status_code = status_code
        self.domain = domain


class CCHQPlanError(Exception):
    """
    CommCare HQ refused a project space because its CommCare subscription does not include the API.

    HQ answers this with a 401, like a dead login, and checks it before it looks at the login. It is
    deliberately not a :class:`CCHQAuthError`: nobody can fix it by signing in again, or by being added
    to the project space, so it must not send anyone to "Authorize CommCare HQ".
    """

    def __init__(self, domain: str):
        super().__init__(plan_refusal_text(domain))
        self.domain = domain


# HQ's own words for it (corehq/apps/api/resources/__init__.py, HqBaseResource.dispatch).
HQ_PLAN_REFUSAL = "subscription does not have access"


def plan_refusal_text(domain: str) -> str:
    return (
        f"CommCare HQ refused project space {domain!r} because its CommCare subscription does not include API "
        f"access. Signing in again will not help: the project space's subscription has to be changed on CommCare HQ."
    )


def _hq_reason(response: httpx.Response) -> str:
    """Why HQ says it refused: the ``error`` of its JSON answer, or "" when it gave none."""
    try:
        said = response.json().get("error")
    except (ValueError, AttributeError):
        return ""
    return said[:200] if isinstance(said, str) else ""


class CCHQHeadlessError(Exception):
    """
    Raised when CCHQ access is attempted from a headless / non-web context
    (no Django ``request``).

    CommCare HQ access in labs is gated by a per-user OAuth token kept in
    ``request.session["commcare_oauth"]``. The MCP server, management
    commands, and other request-less callers do not have a session to
    read from, so any pipeline whose data source is ``cchq_forms`` cannot
    run via those entry points today.

    Surfacing this as a typed exception (instead of a NoneType crash) lets
    callers — notably the ``pipeline_preview`` MCP tool — translate it into
    a clean, actionable error: "this pipeline uses cchq_forms; preview it
    from the web UI, or convert it to a connect_csv data source".
    """


# Every CCHQHeadlessError message carries this phrase. A pipeline run flattens the
# exception into ``metadata.error`` text, so the background visit-cache warm only ever
# sees the string; this is how it tells "the viewer has no CommCare HQ login" (they
# can fix it) from a real failure. tests/test_cchq_headless_marker.py (beside this file) pins it.
CCHQ_HEADLESS_MARK = "no cchq_access_token was provided"

# Every CCHQAuthError carries this phrase (its constructor adds it): HQ refused a login the
# viewer DOES have -- revoked, expired past refresh, or not honoured for this project space.
# Like the headless mark, the visit-cache warm sees only the flattened text, and a fill
# that failed on it will fail the same way on every Retry until the viewer reconnects.
CCHQ_REAUTH_MARK = "User needs to re-authorize CommCare"

# The local expiry check's wording (check_token_valid failing in the fetchers and the client).
CCHQ_EXPIRED_MARK = "CommCare OAuth not configured or expired"


def naive_utc_text(stamp: str) -> str:
    """An HQ timestamp as the naive UTC text HQ accepts back as ``indexed_on_start``.

    HQ writes ``...Z`` and rejects ``...Z`` and ``...+00:00`` in a query; only a time with no zone is
    accepted. Every stamp HQ sends is UTC, so dropping the marker loses nothing.
    """
    text = str(stamp).strip()
    if text.endswith("Z"):
        return text[:-1]
    if text.endswith("+00:00"):
        return text[: -len("+00:00")]
    return text


class CommCareDataAccess:
    """
    Fetch cases from CommCare Case API v2 using the user's CommCare OAuth token.

    On the web path the token chain lives in the user's ``UserCCHQToken`` row,
    shared with headless callers. ``request.session["commcare_oauth"]`` holds a
    mirror of that row and records that the user connected CommCare in this
    browser session. See _current_oauth() and _refresh_token().

    Constructed with ``request=None`` and no ``cchq_access_token`` only as a
    placeholder — every call that touches CCHQ will then raise
    :class:`CCHQHeadlessError` because there is no OAuth token to
    authenticate with. This shape lets headless callers (MCP, management
    commands) instantiate the client and surface a clean error rather than
    crashing with ``'NoneType' object has no attribute 'session'``.

    Headless callers that DO have a durable token — obtained via
    ``connect_labs.labs.integrations.commcare.cchq_tokens.get_valid_cchq_access_token(user)``,
    which is backed by a DB-persisted, auto-refreshing ``UserCCHQToken`` row
    rather than a browser session — can pass it as ``cchq_access_token`` to
    run fully unattended (e.g. a scheduled celery task). This token is used
    as-is for the lifetime of this client; if it expires mid-use the caller
    should catch the resulting 401 and re-fetch a fresh token by calling
    ``get_valid_cchq_access_token(user)`` again, rather than expecting this
    class to refresh a token it didn't mint itself.
    """

    def __init__(
        self,
        request: HttpRequest | None,
        domain: str,
        *,
        cchq_access_token: str | Callable[[], str | None] | None = None,
    ):
        """
        Initialize CommCare data access.

        Args:
            request: HttpRequest with commcare_oauth in session, or ``None``
                for headless callers. When ``None`` and ``cchq_access_token``
                is also not provided, CCHQ-touching methods will raise
                :class:`CCHQHeadlessError` so callers can handle it cleanly.
            domain: CommCare domain to query
            cchq_access_token: a pre-fetched, already-valid CommCare HQ OAuth
                access token for headless use (see class docstring). Mutually
                exclusive in practice with ``request`` — when both happen to
                be given, this explicit token wins.
        """
        self.request = request
        self.domain = domain
        # A provider is asked for the token now, and again when HQ rejects the one it gave
        # (_refresh_token): HQ tokens last 15 minutes, and a long walk outlives one.
        self._token_provider = cchq_access_token if callable(cchq_access_token) else None
        if self._token_provider is not None:
            cchq_access_token = self._ask_token_provider()
        self._headless_access_token = cchq_access_token is not None

        if cchq_access_token is not None:
            # Headless mode with a durable, pre-fetched token: no session to read
            # expires_at from, and none needed — the caller is responsible for
            # having refreshed it (get_valid_cchq_access_token does this).
            self.commcare_oauth = {"access_token": cchq_access_token}
            self.access_token = cchq_access_token
        elif request is not None:
            self.commcare_oauth = self._current_oauth()
            self.access_token = self.commcare_oauth.get("access_token")
        else:
            # Get CommCare OAuth token from session. In headless mode (request=None,
            # no cchq_access_token) there is no session, so we record an empty config
            # and let downstream methods raise CCHQHeadlessError. This is preferable
            # to crashing here because some callers (e.g. fetchers that probe with
            # verify_hq_access) want to instantiate the client and *then* check.
            self.commcare_oauth = {}
            self.access_token = None

        self.base_url = getattr(settings, "COMMCARE_HQ_URL", "https://www.commcarehq.org")

        if not self.access_token and request is not None:
            logger.warning("No CommCare OAuth token found in session")

    #: How ``access_token`` is presented: an OAuth token, or "username:key" for a CommCare API key.
    auth_scheme = "Bearer"

    @property
    def authorization(self) -> str:
        """The Authorization header for a CommCare request."""
        return f"{self.auth_scheme} {self.access_token}"

    def check_token_valid(self) -> bool:
        """
        Check if CommCare OAuth token is configured and not expired.

        If the token is expired, attempts automatic refresh using the stored
        refresh token before returning False.

        IMPORTANT — this is a *local* check. It only verifies that the
        access_token exists and `expires_at` is in the future. It does NOT
        prove CommCare HQ will accept the token. For the loud version that
        actually pings CCHQ, use verify_hq_access().

        Returns:
            True if token is valid (or was successfully refreshed), False otherwise

        Raises:
            CCHQHeadlessError: If this client was constructed without a request
                AND without a headless ``cchq_access_token``. CCHQ data
                sources require either a web session OAuth token or a
                pre-fetched durable token — there is no other fallback, so
                failing fast with a typed error beats returning False (which
                callers tend to translate into a misleading "no data" empty
                result).
        """
        if self.request is None and not self._headless_access_token:
            raise CCHQHeadlessError(
                "CommCare HQ access requires a web session OAuth token, "
                "but this call is running in a headless context (no request) "
                "and no cchq_access_token was provided. Pipelines that use the "
                "cchq_forms/cchq_cases data sources can only be executed from "
                "the web UI, or headlessly by passing a token obtained via "
                "get_valid_cchq_access_token(user). To exercise the pipeline "
                "from MCP / scripts without either, switch the data source "
                "to connect_csv, or run the preview from the web."
            )
        if not self.access_token:
            return False

        if self._headless_access_token:
            # Freshness is the caller's responsibility (get_valid_cchq_access_token
            # refreshes before handing us the token) — there's no session to read
            # an expires_at from, and nothing useful to refresh here if it's stale;
            # a stale token will simply 401 on the next real request.
            return True

        # Check expiration
        expires_at = self.commcare_oauth.get("expires_at", 0)
        if timezone.now().timestamp() >= expires_at:
            logger.info("CommCare OAuth token expired, attempting refresh...")
            if self._refresh_token():
                logger.info("Successfully refreshed CommCare OAuth token")
                return True
            logger.warning(f"CommCare OAuth token expired at {expires_at} and refresh failed")
            return False

        return True

    def verify_token_alive(self) -> bool:
        """Is the CommCare OAuth token itself valid (independent of any domain)?

        Pings ``/api/v0.5/identity/`` — a domain-less endpoint that just
        requires an authenticated user (any authenticated user). Returns
        True iff CCHQ accepts the token at all.

        This is the right check for "user needs to re-authorize CommCare HQ"
        — distinct from "user is authorized but lacks access to a specific
        domain", which is what verify_hq_access() answers.

        Returns:
            True if the token is alive; False on 401/403 (token dead) or
            network/transport error.
        """
        if not self.access_token:
            return False
        if not self.check_token_valid():
            return False

        url = f"{self.base_url}/api/v0.5/identity/"
        try:
            response = self._probe(url)
        except httpx.RequestError as e:
            logger.warning(f"[CCHQ verify_token_alive] network error: {e}")
            return False

        if response.status_code in (401, 403):
            logger.warning(
                f"[CCHQ verify_token_alive] token rejected ({response.status_code}). "
                f"User needs to re-authorize CommCare HQ."
            )
            return False
        if response.status_code >= 400:
            logger.warning(f"[CCHQ verify_token_alive] unexpected {response.status_code}: {response.text[:200]}")
            return False
        return True

    #: What HQ said when verify_hq_access() was last refused: its status, and its reason if it gave one.
    refused_status: int | None = None
    refused_reason: str = ""

    @property
    def plan_refused(self) -> bool:
        """Was that refusal about the project space's subscription, not about this login?"""
        return HQ_PLAN_REFUSAL in self.refused_reason

    def hq_access_error(self) -> Exception:
        """The error to raise after verify_hq_access() returned False, carrying HQ's stated reason."""
        if self.plan_refused:
            return CCHQPlanError(self.domain)
        said = f" (HTTP {self.refused_status})" if self.refused_status else ""
        said += f", saying: {self.refused_reason!r}" if self.refused_reason else ""
        return CCHQAuthError(
            f"CommCare HQ rejected the access probe for domain {self.domain!r}{said}. "
            f"{CCHQ_REAUTH_MARK} access at /labs/commcare/initiate/.",
            status_code=self.refused_status,
            domain=self.domain,
        )

    def verify_hq_access(self) -> bool:
        """Verify the token has access to forms in self.domain.

        Pings ``/a/{domain}/api/form/v1/?limit=1`` — the SAME endpoint the
        actual pipeline (fetch_forms) uses. Earlier we pinged
        application/v1, but that requires app-builder permissions some LLO
        accounts don't have, producing a false-negative loop where the gate
        kept saying "no HQ access" even though pipelines would work fine.

        This method answers a domain-specific question — "can this token
        read forms in this domain". For a token-alive check independent of
        domain, see verify_token_alive().

        Returns:
            True if the token can fetch forms for this domain right now;
            False on 401/403/404 (auth/permission/missing/wrong-domain) or
            any other non-success response. Logs at WARNING level when it
            returns False so callers can surface the cause to users;
            ``hq_access_error()`` then says what HQ gave as the reason.
        """
        self.refused_status, self.refused_reason = None, ""
        if not self.access_token:
            logger.warning("[CCHQ verify_hq_access] no access_token in session")
            return False
        if not self.check_token_valid():
            return False

        url = f"{self.base_url}/a/{self.domain}/api/form/v1/?limit=1"
        try:
            response = self._probe(url)
        except httpx.RequestError as e:
            logger.warning(f"[CCHQ verify_hq_access] network error pinging {self.domain}: {e}")
            return False

        if response.status_code >= 400:
            self.refused_status, self.refused_reason = response.status_code, _hq_reason(response)
        if self.plan_refused:
            logger.warning(f"[CCHQ verify_hq_access] {plan_refusal_text(self.domain)}")
            return False
        if response.status_code in (401, 403):
            logger.warning(
                f"[CCHQ verify_hq_access] token rejected for domain {self.domain!r} "
                f"({response.status_code}) at form/v1; HQ said: {self.refused_reason or 'nothing more'}. "
                f"A 401 is usually a dead token (check verify_token_alive), a 403 an account that is not in the "
                f"project space or lacks form-read permission."
            )
            return False
        if response.status_code == 404:
            logger.warning(f"[CCHQ verify_hq_access] domain {self.domain!r} not found (404)")
            return False
        if response.status_code >= 400:
            logger.warning(
                f"[CCHQ verify_hq_access] unexpected {response.status_code} for {self.domain}: "
                f"{response.text[:200]}"
            )
            return False
        return True

    def _probe(self, url: str) -> httpx.Response:
        """GET a CCHQ probe endpoint. On a 401, refresh once and retry.

        A 401 on a token whose timestamp still looks valid usually means another
        holder of the chain refreshed it, which revokes the old pair at once.
        A refresh either picks up that holder's new token from UserCCHQToken or
        redeems a fresh one.
        """
        response = httpx.get(url, headers={"Authorization": self.authorization}, timeout=15.0)
        if response.status_code == 401 and self._refresh_token():
            response = httpx.get(url, headers={"Authorization": self.authorization}, timeout=15.0)
        return response

    def _token_owner(self):
        """The signed-in user whose UserCCHQToken row backs this request, or None."""
        user = getattr(self.request, "user", None)
        # `is not True`, not falsiness: a MagicMock user has a truthy is_authenticated.
        if user is None or getattr(user, "is_authenticated", False) is not True:
            return None
        return user

    def _current_oauth(self) -> dict:
        """The newer of the session's token and the user's UserCCHQToken row.

        Anything that refreshes the chain writes the row: scheduled tasks,
        mopup, MCP, and other requests (including SSE streams, whose session
        write can be lost or overwritten, see _mirror_into_session). A session
        copy older than the row is usually already revoked, so the row wins
        when it is newer.

        With no ``commcare_oauth`` in the session, the user has not connected
        CommCare in this browser session. The web path
        then reports "not connected" even if a row exists for schedules.
        """
        session_oauth = self.request.session.get("commcare_oauth") or {}
        user = self._token_owner()
        if not session_oauth or user is None:
            return session_oauth

        from connect_labs.labs.integrations.commcare.cchq_tokens import token_to_session_oauth
        from connect_labs.labs.models import UserCCHQToken

        try:
            token = UserCCHQToken.objects.filter(user=user).first()
        except Exception:
            logger.warning("Could not read UserCCHQToken; using the session's CommCare token", exc_info=True)
            return session_oauth
        if token is None:
            return session_oauth

        db_oauth = token_to_session_oauth(token)
        if db_oauth["expires_at"] <= session_oauth.get("expires_at", 0):
            return session_oauth
        if db_oauth["access_token"] != session_oauth.get("access_token"):
            self._mirror_into_session(db_oauth, persist=False)
        return db_oauth

    def _ask_token_provider(self) -> str | None:
        """The provider's current token; one that fails reads as no login."""
        try:
            return self._token_provider()
        except Exception:  # noqa: BLE001 -- the caller reports a missing login, not this
            logger.warning("could not get a current CommCare HQ token", exc_info=True)
            return None

    def _refresh_token(self) -> bool:
        """
        Refresh the CommCare OAuth token. Stores it in UserCCHQToken and mirrors it into the session.

        The refresh goes through cchq_tokens.refresh_cchq_token(), the same
        path headless callers use. That path holds the per-user redis lock and
        re-reads the row once it has the lock. A caller that waited behind a
        concurrent refresh (another request, or a scheduled task) then picks
        up the winner's token from the DB. It does not redeem the
        refresh_token the winner just rotated out, and it does not read its
        own request's session, which never saw the winner's write.

        Returns:
            True if refresh succeeded (or a concurrent caller already
            refreshed while we waited for the lock), False otherwise
        """
        if self._token_provider is not None:
            fresh = self._ask_token_provider()
            if not fresh or fresh == self.access_token:
                return False  # nothing newer than the token HQ just rejected
            self.access_token = fresh
            self.commcare_oauth = {"access_token": fresh}
            return True

        if self.request is None:
            logger.debug("No request context for CommCare OAuth refresh")
            return False

        user = self._token_owner()
        if user is None:
            # No UserCCHQToken row to share (anonymous request, or a
            # hand-built request such as the CLI's): the session is the only copy.
            return self._exchange_refresh_token(self.commcare_oauth.get("refresh_token"))

        from connect_labs.labs.integrations.commcare.cchq_tokens import (
            CCHQTokenError,
            refresh_cchq_token,
            token_to_session_oauth,
        )

        try:
            token = refresh_cchq_token(
                user,
                stale_access_token=self.access_token,
                session_oauth=self.request.session.get("commcare_oauth"),
            )
        except CCHQTokenError as e:
            logger.warning(f"CommCare token refresh failed for {user.username}: {e}")
            return False
        except Exception as e:
            logger.warning(f"CommCare token refresh error for {user.username}: {e}")
            return False

        self._adopt(token_to_session_oauth(token))
        return True

    def _exchange_refresh_token(self, refresh_token: str | None) -> bool:
        """Session-only refresh-token exchange, for requests with no UserCCHQToken owner.

        Signed-in users go through _refresh_token() -> refresh_cchq_token().
        """
        if not refresh_token:
            logger.debug("No refresh token available for CommCare OAuth")
            return False

        client_id = getattr(settings, "COMMCARE_OAUTH_CLIENT_ID", "")
        client_secret = getattr(settings, "COMMCARE_OAUTH_CLIENT_SECRET", "")
        if not client_id or not client_secret:
            logger.warning("CommCare OAuth client credentials not configured for token refresh")
            return False

        try:
            response = httpx.post(
                f"{self.base_url}/oauth/token/",
                data={
                    "grant_type": "refresh_token",
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "refresh_token": refresh_token,
                },
                timeout=30.0,
            )

            if response.status_code != 200:
                logger.warning(f"CommCare token refresh failed: {response.status_code} - {response.text}")
                return False

            token_data = response.json()
            self._adopt(
                {
                    "access_token": token_data["access_token"],
                    "refresh_token": token_data.get("refresh_token", refresh_token),
                    "expires_at": timezone.now().timestamp() + token_data.get("expires_in", 3600),
                    "token_type": token_data.get("token_type", "Bearer"),
                }
            )
            return True
        except Exception as e:
            logger.warning(f"CommCare token refresh error: {e}")
            return False

    def _adopt(self, oauth: dict) -> None:
        """Make a freshly refreshed token this client's and write it through to the session."""
        self.access_token = oauth["access_token"]
        self.commcare_oauth = oauth
        self._mirror_into_session(oauth, persist=True)

    def _mirror_into_session(self, oauth: dict, *, persist: bool) -> None:
        """Copy a token into ``request.session["commcare_oauth"]``. With ``persist``, save it now.

        Pipeline fetches refresh inside SSE views (BaseSSEStreamView returns a
        StreamingHttpResponse). SessionMiddleware saves the session when the
        view returns the response, before the generator runs, so an in-memory
        write made during the stream never reaches the session store. The next
        request would then load a pair CCHQ has already revoked.

        So after a refresh we write the key straight to the store. We load a
        fresh copy and change only ``commcare_oauth``. Saving this request's
        in-memory session instead would write back stale values for keys that
        other requests changed meanwhile, such as a refreshed ``labs_oauth``.
        """
        session = self.request.session
        session["commcare_oauth"] = oauth
        if hasattr(session, "modified"):
            session.modified = True

        session_key = getattr(session, "session_key", None)
        if not persist or not session_key:
            return
        try:
            store = session.__class__(session_key=session_key)
            store["commcare_oauth"] = oauth
            # A session_key the store no longer has loads as a new empty session
            # with no key. Saving that would create an orphan row, so skip it.
            if store.session_key == session_key:
                store.save()
        except Exception:
            logger.warning("Could not write the refreshed CommCare token to the session store", exc_info=True)

    def _validate_pagination_url(self, url: str) -> bool:
        """Check that a pagination URL points to the expected CommCare HQ domain."""
        parsed = urlparse(url)
        expected = urlparse(self.base_url)
        if parsed.netloc and parsed.netloc != expected.netloc:
            logger.warning(f"Unexpected domain in pagination URL: {parsed.netloc} (expected {expected.netloc})")
            return False
        return True

    def fetch_cases(
        self,
        case_type: str,
        limit: int = 1000,
        additional_params: dict | None = None,
        raise_on_http_error: bool = False,
    ) -> list[dict]:
        """
        Fetch cases from CommCare Case API v2 with pagination.

        Args:
            case_type: Case type to fetch (e.g., 'deliver-unit')
            limit: Maximum cases per page (default 1000)
            additional_params: Optional additional query parameters
            raise_on_http_error: If True, a non-auth HTTP/network error on any
                page re-raises instead of silently returning whatever was
                accumulated so far. Defaults to False to preserve existing
                behavior for callers that already tolerate partial results
                (e.g. the campaign tool's worker roster) — set True for
                callers where a silent partial/empty result would be mistaken
                for "this genuinely has no cases" (e.g. analysis pipelines).

        Returns:
            List of case dictionaries from CommCare API

        Raises:
            ValueError: If OAuth token is not configured or expired
            CCHQAuthError: If CommCare HQ rejects the request with 401/403
                that survives a token-refresh-and-retry attempt
            httpx.HTTPError: If API request fails for any other reason AND
                raise_on_http_error is True
        """
        if not self.check_token_valid():
            raise ValueError(
                "CommCare OAuth not configured or expired. "
                "Please authorize CommCare access at /labs/commcare/initiate/"
            )

        endpoint = f"{self.base_url}/a/{self.domain}/api/case/v2/"

        headers = {
            "Authorization": self.authorization,
            "Content-Type": "application/json",
        }

        params = {"case_type": case_type, "limit": limit}
        if additional_params:
            params.update(additional_params)

        all_cases = []
        next_url = endpoint

        logger.info(f"Fetching {case_type} cases from CommCare: {endpoint}")

        # Paginate through results
        page = 0
        retried_after_refresh = False
        try:
            while next_url:
                page += 1
                logger.info(f"Fetching page {page} from {next_url}")

                response = self._get_case_page(next_url, params if next_url == endpoint else None, headers, page)

                # Auth-error retry-once-after-refresh path — mirrors fetch_forms.
                # Some CCHQ tokens come back from refresh with reduced scope or
                # get de-authorized for a domain mid-session. Catch 401/403
                # specifically, attempt a refresh once, retry. If the retry
                # still fails, raise CCHQAuthError so the caller surfaces
                # "Authorize CommCare HQ" instead of pretending the result was
                # simply empty (the exact bug CCHQAuthError exists to prevent —
                # see its docstring — that fetch_forms already guards against
                # but this case-fetch path had been missing).
                if response.status_code in (401, 403):
                    if not retried_after_refresh:
                        retried_after_refresh = True
                        logger.warning(
                            f"CCHQ case fetch got {response.status_code} on page {page}; "
                            f"attempting token refresh + single retry"
                        )
                        if self._refresh_token():
                            headers = {
                                "Authorization": self.authorization,
                                "Content-Type": "application/json",
                            }
                            page -= 1  # retry same page
                            continue
                    raise CCHQAuthError(
                        f"CommCare HQ rejected case fetch with HTTP {response.status_code} "
                        f"for domain {self.domain!r} after token refresh+retry. "
                        f"User needs to re-authorize CommCare access.",
                        status_code=response.status_code,
                        domain=self.domain,
                    )

                response.raise_for_status()

                data = response.json()
                cases = data.get("cases", [])
                all_cases.extend(cases)

                logger.info(f"Retrieved {len(cases)} cases (total so far: {len(all_cases)})")

                next_url = data.get("next")
                if next_url and not self._validate_pagination_url(next_url):
                    break
                params = None  # Don't send params for next page URLs
        except CCHQAuthError:
            # Re-raise — auth errors must surface, not be swallowed.
            raise
        except httpx.HTTPStatusError as e:
            logger.error(
                f"HTTP {e.response.status_code} fetching {case_type} cases from CommCare " f"(page {page}): {e}"
            )
            if raise_on_http_error:
                raise
            return _latest_sighting(all_cases)
        except httpx.RequestError as e:
            logger.error(f"Request error fetching {case_type} cases from CommCare (page {page}): {e}")
            if raise_on_http_error:
                raise
            return _latest_sighting(all_cases)

        logger.info(f"Fetched total of {len(all_cases)} {case_type} cases from CommCare")
        return _latest_sighting(all_cases)

    def _get_case_page(self, url: str, params: dict | None, headers: dict, page: int) -> httpx.Response:
        """GET one page of a case download, trying again after an HQ server error (5xx) or a network
        error (CASE_PAGE_RETRY_SECONDS). The last failure is returned or raised as it came."""
        for pause in (*CASE_PAGE_RETRY_SECONDS, None):
            try:
                response = httpx.get(url, params=params, headers=headers, timeout=60.0)
            except httpx.RequestError as exc:
                if pause is None:
                    raise
                logger.warning(f"CCHQ case fetch page {page}: {exc!r}; trying again in {pause}s")
                _pause(pause)
                continue
            if response.status_code < 500 or pause is None:
                return response
            logger.warning(f"CCHQ case fetch page {page}: HTTP {response.status_code}; trying again in {pause}s")
            _pause(pause)
        raise AssertionError("unreachable")  # pragma: no cover

    def fetch_cases_by_ids(self, case_ids: list[str], batch_size: int = 100) -> list[dict]:
        """
        Fetch multiple cases by their IDs in batches using comma-separated IDs.

        Uses GET /api/case/v2/{id1},{id2},.../ to fetch many cases per request.
        Batch size is limited to ~100 to stay within URL length limits.

        Args:
            case_ids: List of case IDs to fetch
            batch_size: Number of cases per request (default 100)

        Returns:
            List of case dictionaries

        Raises:
            ValueError: If OAuth token is not configured or expired
        """
        if not self.check_token_valid():
            raise ValueError(
                "CommCare OAuth not configured or expired. "
                "Please authorize CommCare access at /labs/commcare/initiate/"
            )

        if not case_ids:
            return []

        headers = {
            "Authorization": self.authorization,
            "Content-Type": "application/json",
        }

        all_cases = []
        total = len(case_ids)

        for i in range(0, total, batch_size):
            batch = case_ids[i : i + batch_size]
            batch_num = i // batch_size + 1
            total_batches = (total + batch_size - 1) // batch_size
            logger.info(f"Bulk-fetching case batch {batch_num}/{total_batches} " f"({len(batch)} cases) from CommCare")

            ids_param = ",".join(batch)
            url = f"{self.base_url}/a/{self.domain}/api/case/v2/{ids_param}/"

            try:
                # Follow pagination within this batch
                while url:
                    response = httpx.get(url, headers=headers, timeout=60.0)
                    response.raise_for_status()
                    data = response.json()

                    if isinstance(data, dict):
                        cases = data.get("cases", [])
                        all_cases.extend(cases)
                        url = data.get("next")  # follow pagination
                        if url and not self._validate_pagination_url(url):
                            url = None
                    elif isinstance(data, list):
                        all_cases.extend(data)
                        url = None
                    else:
                        url = None
            except httpx.HTTPStatusError as e:
                if e.response.status_code == 404:
                    logger.warning(f"Batch {batch_num}: some cases not found")
                else:
                    logger.error(f"Bulk fetch batch {batch_num} failed: {e}")
            except httpx.TimeoutException:
                logger.warning(f"Timeout on bulk fetch batch {batch_num}")

        logger.info(f"Fetched {len(all_cases)}/{total} cases from CommCare")
        return all_cases

    def fetch_forms(
        self,
        xmlns: str | None = None,
        app_id: str | None = None,
        limit: int = 2500,
        received_on_start: str | None = None,
        received_on_end: str | None = None,
        raise_on_http_error: bool = False,
    ) -> list[dict]:
        """Fetch form submissions from CCHQ Form API v1.

        Uses /a/{domain}/api/form/v1/ with optional xmlns filter.
        Paginates via meta.next URLs.

        Args:
            raise_on_http_error: If True, a non-auth HTTP/network error on any
                page re-raises instead of silently returning whatever was
                accumulated so far. Defaults to False to preserve existing
                behavior for callers that already tolerate a partial result —
                set True for callers where a silent partial/truncated result
                would be mistaken for "this is the complete dataset" (e.g.
                analysis pipelines; mirrors fetch_cases's own flag of the same
                name, added for the identical reason).
        """
        if not self.check_token_valid():
            raise ValueError(
                "CommCare OAuth not configured or expired. "
                "Please authorize CommCare access at /labs/commcare/initiate/"
            )

        endpoint = f"{self.base_url}/a/{self.domain}/api/form/v1/"
        params = {"limit": limit, "order_by": FORM_LIST_ORDER_BY}
        if xmlns:
            params["xmlns"] = xmlns
        if app_id:
            params["app_id"] = app_id
        if received_on_start:
            params["received_on_start"] = received_on_start
        if received_on_end:
            params["received_on_end"] = received_on_end

        headers = {"Authorization": self.authorization}

        all_forms = []
        seen_ids: set = set()
        next_url = endpoint
        page = 0
        retried_after_refresh = False
        try:
            while next_url:
                page += 1
                logger.info(f"Fetching forms page {page} from {next_url}")

                response = httpx.get(
                    next_url,
                    params=params if next_url == endpoint else None,
                    headers=headers,
                    timeout=60.0,
                )

                # Auth-error retry-once-after-refresh path. Some CCHQ
                # tokens come back from refresh with reduced scope or get
                # de-authorized for a domain mid-session. Catch 401/403
                # specifically, attempt a refresh once, retry. If the
                # retry still fails, raise CCHQAuthError so the caller
                # surfaces "Authorize CommCare HQ" instead of pretending
                # the result was simply empty.
                if response.status_code in (401, 403):
                    if not retried_after_refresh:
                        retried_after_refresh = True
                        logger.warning(
                            f"CCHQ form fetch got {response.status_code} on page {page}; "
                            f"attempting token refresh + single retry"
                        )
                        if self._refresh_token():
                            headers = {"Authorization": self.authorization}
                            page -= 1  # retry same page
                            continue
                    raise CCHQAuthError(
                        f"CommCare HQ rejected form fetch with HTTP {response.status_code} "
                        f"for domain {self.domain!r} after token refresh+retry. "
                        f"User needs to re-authorize CommCare access.",
                        status_code=response.status_code,
                        domain=self.domain,
                    )

                response.raise_for_status()
                data = response.json()
                forms = _first_sighting(data.get("objects", []), seen_ids)
                all_forms.extend(forms)

                logger.info(f"Retrieved {len(forms)} forms (total so far: {len(all_forms)})")

                next_url = data.get("meta", {}).get("next")
                if next_url and not next_url.startswith("http"):
                    if next_url.startswith("?"):
                        # Query-params-only relative URL — prepend full endpoint path
                        next_url = f"{endpoint}{next_url}"
                    else:
                        # Path-based relative URL (e.g., /a/domain/api/...)
                        next_url = f"{self.base_url}{next_url}"
                if next_url and not self._validate_pagination_url(next_url):
                    break
        except CCHQAuthError:
            # Re-raise — auth errors must surface, not be swallowed.
            raise
        except httpx.HTTPStatusError as e:
            logger.error(f"HTTP {e.response.status_code} fetching forms from CommCare (page {page}): {e}")
            if raise_on_http_error:
                raise
            return all_forms
        except httpx.RequestError as e:
            logger.error(f"Request error fetching forms from CommCare (page {page}): {e}")
            if raise_on_http_error:
                raise
            return all_forms

        logger.info(f"Fetched total of {len(all_forms)} forms from CommCare")
        return all_forms

    def iter_forms(
        self,
        xmlns: str | None = None,
        app_id: str | None = None,
        limit: int = 2500,
        received_on_start: str | None = None,
        received_on_end: str | None = None,
        raise_on_http_error: bool = False,
    ) -> Iterator[dict]:
        """Yield forms one page at a time without holding the full result set.

        Same pagination contract as `fetch_forms` but yields each form so
        downstream consumers can chunk-process without loading every form
        into memory. Critical for opps with many CCHQ forms — fetch_forms'
        list-accumulation OOM'd Fargate workers at ~26k MBW registrations
        (~7KB each → ~180MB JSON + ~3x Python overhead + ORM materialization
        ≈ 1GB peak).

        Auth-error retry semantics match fetch_forms: 401/403 triggers one
        token-refresh-and-retry of the same page; persistent failure raises
        CCHQAuthError. By default, a network/HTTP error on a later page logs
        and stops the iteration silently — the caller sees fewer forms but no
        exception, indistinguishable from "that was everything." Pass
        raise_on_http_error=True (mirrors fetch_cases's flag of the same
        name) when a silently truncated result would be mistaken for a
        complete one — e.g. an eager analysis-pipeline load, where nothing
        downstream can otherwise tell "page 4 of 10 failed" from "there were
        only 3 pages."
        """
        if not self.check_token_valid():
            raise ValueError(
                "CommCare OAuth not configured or expired. "
                "Please authorize CommCare access at /labs/commcare/initiate/"
            )

        endpoint = f"{self.base_url}/a/{self.domain}/api/form/v1/"
        params = {"limit": limit, "order_by": FORM_LIST_ORDER_BY}
        if xmlns:
            params["xmlns"] = xmlns
        if app_id:
            params["app_id"] = app_id
        if received_on_start:
            params["received_on_start"] = received_on_start
        if received_on_end:
            params["received_on_end"] = received_on_end

        headers = {"Authorization": self.authorization}

        seen_ids: set = set()
        next_url = endpoint
        page = 0
        retried_after_refresh = False
        total_yielded = 0
        try:
            while next_url:
                page += 1
                logger.info(f"[iter_forms] Fetching page {page} from {next_url}")

                response = httpx.get(
                    next_url,
                    params=params if next_url == endpoint else None,
                    headers=headers,
                    timeout=60.0,
                )

                if response.status_code in (401, 403):
                    if not retried_after_refresh:
                        retried_after_refresh = True
                        logger.warning(
                            f"[iter_forms] Got {response.status_code} on page {page}; "
                            f"attempting token refresh + single retry"
                        )
                        if self._refresh_token():
                            headers = {"Authorization": self.authorization}
                            page -= 1
                            continue
                    raise CCHQAuthError(
                        f"CommCare HQ rejected form fetch with HTTP {response.status_code} "
                        f"for domain {self.domain!r} after token refresh+retry. "
                        f"User needs to re-authorize CommCare access.",
                        status_code=response.status_code,
                        domain=self.domain,
                    )

                response.raise_for_status()
                retried_after_refresh = False  # one retry a page: a long walk outlives several tokens
                data = response.json()
                # Capture next_url before yielding so we can drop the parsed
                # response. Without this the parsed JSON of the previous page
                # stays alive across yields, defeating the streaming win.
                meta = data.get("meta", {})
                next_url = meta.get("next")
                forms = _first_sighting(data.get("objects", []), seen_ids)
                data = None  # free the parsed dict

                for form in forms:
                    total_yielded += 1
                    yield form

                logger.info(f"[iter_forms] Yielded page {page} (total so far: {total_yielded})")

                if next_url and not next_url.startswith("http"):
                    if next_url.startswith("?"):
                        next_url = f"{endpoint}{next_url}"
                    else:
                        next_url = f"{self.base_url}{next_url}"
                if next_url and not self._validate_pagination_url(next_url):
                    break
        except CCHQAuthError:
            raise
        except httpx.HTTPStatusError as e:
            logger.error(f"[iter_forms] HTTP {e.response.status_code} on page {page}: {e}")
            if raise_on_http_error:
                raise
            return
        except httpx.RequestError as e:
            logger.error(f"[iter_forms] Request error on page {page}: {e}")
            if raise_on_http_error:
                raise
            return

        logger.info(f"[iter_forms] Done — yielded {total_yielded} forms total from CommCare")

    # -- Incremental reads (hqdata sync) ---------------------------------------
    #
    # Unlike fetch_forms / fetch_cases above, these never swallow a failed page:
    # a sync that stops half way and reports success would advance its watermark
    # past rows it never saw. Every error propagates; the sync keeps its old
    # watermark and the next run resumes from it.

    # HQ's documented maximum page sizes (docs/api/list-forms.rst, cases-v2.rst in
    # dimagi/commcare-hq). fetch_forms asks for 2500 against a 1000 cap.
    FORM_PAGE_LIMIT = 1000
    CASE_PAGE_LIMIT = 5000

    def _get_page(self, url: str, params: dict | None) -> dict:
        """GET one API page as JSON. 401/403 earns one token refresh, then CCHQAuthError."""
        if not self.check_token_valid():
            raise ValueError(
                "CommCare OAuth not configured or expired. "
                "Please authorize CommCare access at /labs/commcare/initiate/"
            )
        for attempt in (1, 2):
            response = httpx.get(url, params=params, headers={"Authorization": self.authorization}, timeout=120.0)
            if response.status_code in (401, 403):
                if attempt == 1 and self._refresh_token():
                    continue
                raise CCHQAuthError(
                    f"CommCare HQ rejected the request with HTTP {response.status_code} "
                    f"for domain {self.domain!r} after token refresh+retry.",
                    status_code=response.status_code,
                    domain=self.domain,
                )
            response.raise_for_status()
            return response.json()
        raise AssertionError("unreachable")  # pragma: no cover

    def _absolute(self, endpoint: str, next_url: str) -> str:
        if next_url.startswith("http"):
            return next_url
        if next_url.startswith("?"):
            return f"{endpoint}{next_url}"
        return f"{self.base_url}{next_url}"

    def iter_forms_since(
        self,
        indexed_on_start: str | None = None,
        *,
        xmlns: str | None = None,
        app_id: str | None = None,
        include_archived: bool = True,
    ) -> Iterator[dict]:
        """Yield forms HQ has indexed at or after ``indexed_on_start`` (all of them when None).

        The way commcare-export pages forms (its ``date_indexed`` mode): ask for a page
        ordered by ``indexed_on``, then ask again starting at the LAST row's
        ``indexed_on``. Offset paging over a deep result set gets slower with every page
        and shifts under a live domain; re-anchoring does neither. The boundary rows come
        back once more, so callers must upsert (the sync does). A whole page that shares
        one ``indexed_on`` (a bulk re-index) cannot move the anchor, so within it the walk
        pages by offset until the anchor moves.

        Archived forms are included by default: archiving re-indexes a form, which is the
        only way a delta learns that it happened.
        """
        endpoint = f"{self.base_url}/a/{self.domain}/api/form/v1/"
        base: dict = {"limit": self.FORM_PAGE_LIMIT, "order_by": "indexed_on"}
        if xmlns:
            base["xmlns"] = xmlns
        if app_id:
            base["app_id"] = app_id
        if include_archived:
            base["include_archived"] = "true"

        anchor, offset = indexed_on_start, 0
        while True:
            params = dict(base)
            if anchor:
                params["indexed_on_start"] = anchor
            if offset:
                params["offset"] = offset
            objects = self._get_page(endpoint, params).get("objects", [])
            yield from objects
            if len(objects) < self.FORM_PAGE_LIMIT:
                return
            last = objects[-1].get("indexed_on")
            if not last:
                raise ValueError(
                    f"HQ returned a form with no indexed_on for {self.domain!r}; the walk cannot continue safely"
                )
            # HQ answers "2026-10-30T02:54:50.525767Z" but rejects that same text as indexed_on_start
            # ("Unknown date format", HTTP 400, read live 2026-11-16): it takes a naive UTC time.
            last = naive_utc_text(last)
            if last == anchor:
                offset += len(objects)
            else:
                anchor, offset = last, 0

    def iter_cases_since(
        self,
        indexed_on_start: str | None = None,
        *,
        case_type: str | None = None,
    ) -> Iterator[dict]:
        """Yield cases HQ has indexed since ``indexed_on_start`` (all of them when None).

        Uses the Case API v2 cursor ("next" link), oldest to newest by ``indexed_on``.
        A case updated mid-walk reappears near the end, so callers must upsert.
        Open and closed cases both come back: closing a case is an update the delta
        has to see.
        """
        endpoint = f"{self.base_url}/a/{self.domain}/api/case/v2/"
        params: dict = {"limit": self.CASE_PAGE_LIMIT}
        if indexed_on_start:
            # ``.gt``, never ``.gte``: HQ's cursor carries its own place as ``indexed_on.gte`` and, reading the cursor
            # back, takes the FIRST value of that key (corehq/apps/hqcase/api/get_list.py: ``params.pop(INDEXED_AFTER)
            # [0]``). A ``.gte`` filter of ours comes first, so every page after the first asked Elasticsearch to
            # search after a date string where it keeps a number, and HQ answered 500 at any page size: echis-niger's
            # cases stopped at 2026-06-14 18:00 for five months. Callers start a little before what they have, so
            # "after" loses nothing.
            params["indexed_on.gt"] = indexed_on_start
        if case_type:
            params["case_type"] = case_type

        url, page_params = endpoint, params
        while url:
            data, url, page_params = self._case_page(url, page_params)
            next_url = data.get("next")
            yield from data.get("cases", [])
            data = None
            url = self._absolute(endpoint, next_url) if next_url else None
            if url and not self._validate_pagination_url(url):
                raise CCHQAuthError(
                    f"HQ pagination left the configured host: {urlparse(url).netloc}",
                    domain=self.domain,
                )
            page_params = None

    #: The page sizes a case page HQ fails on (5xx) is asked for again at, smallest last.
    CASE_RETRY_LIMITS = (1000, 200, 40)

    def _case_page(self, url: str, params: dict | None) -> tuple[dict, str, dict | None]:
        """One Case API page, asked for again smaller when HQ answers it with a server error.

        For a page HQ cannot build in time at full size. (It is not what stopped echis-niger's cases in 2026: that
        failed at every size, and was the ``indexed_on.gte`` filter colliding with HQ's own cursor, see
        ``iter_cases_since``.) The place in the walk is HQ's ``cursor``, the page's own query string in base64, so
        its ``limit`` is rewritten in there. Returns the page and the url/params it was read with.
        """
        for limit in (None, *self.CASE_RETRY_LIMITS):
            if limit is not None:
                url, params = _with_case_limit(url, params, limit)
            try:
                return self._get_page(url, params), url, params
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code < 500 or limit == self.CASE_RETRY_LIMITS[-1]:
                    raise
                logger.warning(
                    "HQ answered a case page of %s with %s; asking again for a smaller page",
                    self.domain,
                    exc.response.status_code,
                )
        raise AssertionError("unreachable")  # pragma: no cover

    def get_form_xmlns(self, app_id: str, form_name: str = "Register Mother") -> str | None:
        """Look up a form's xmlns from the Application Structure API.

        Calls GET /a/{domain}/api/application/v1/{app_id}/ and walks
        modules[] -> forms[] matching by the form's multilingual name dict.

        Args:
            app_id: CommCare application ID
            form_name: Human-readable form name to search for (matched against
                       the values of each form's ``name`` dict, e.g. ``{"en": "Register Mother"}``)

        Returns:
            The xmlns string for the matching form, or None if not found.
        """
        if not self.check_token_valid():
            logger.warning("Cannot look up form xmlns: OAuth token invalid")
            return None

        url = f"{self.base_url}/a/{self.domain}/api/application/v1/{app_id}/"
        headers = {"Authorization": self.authorization}

        try:
            response = httpx.get(url, headers=headers, timeout=30.0)
            response.raise_for_status()
        except httpx.HTTPStatusError as e:
            logger.warning(f"Application Structure API error for app {app_id}: {e.response.status_code}")
            return None
        except httpx.RequestError as e:
            # Timeouts and failed connections alike: the caller falls back to
            # discovering the xmlns, as it does for an error status.
            logger.warning(f"Could not fetch application structure for app {app_id}: {e}")
            return None

        app_data = response.json()

        for module in app_data.get("modules", []):
            for form in module.get("forms", []):
                name_dict = form.get("name", {})
                # name_dict is multilingual, e.g. {"en": "Register Mother"}
                if isinstance(name_dict, dict):
                    if form_name in name_dict.values():
                        xmlns = form.get("xmlns")
                        if xmlns:
                            logger.info(f"Discovered xmlns for '{form_name}': {xmlns}")
                            return xmlns
                elif isinstance(name_dict, str) and name_dict == form_name:
                    xmlns = form.get("xmlns")
                    if xmlns:
                        logger.info(f"Discovered xmlns for '{form_name}': {xmlns}")
                        return xmlns

        logger.warning(f"Form '{form_name}' not found in app {app_id}")
        return None

    def list_applications(self) -> list[dict]:
        """List all applications in the domain via Application API v1.

        Returns list of app summary dicts (each has 'id', 'name', etc.).
        Paginates through results using meta.next.
        """
        if not self.check_token_valid():
            logger.warning("Cannot list applications: OAuth token invalid")
            return []

        endpoint = f"{self.base_url}/a/{self.domain}/api/application/v1/"
        headers = {"Authorization": self.authorization}
        params = {"limit": 100}

        all_apps = []
        next_url = endpoint
        page = 0
        while next_url:
            page += 1
            logger.info(f"Fetching applications page {page} from {next_url}")

            try:
                response = httpx.get(
                    next_url,
                    params=params if next_url == endpoint else None,
                    headers=headers,
                    timeout=30.0,
                )
                response.raise_for_status()
            except httpx.HTTPStatusError as e:
                logger.warning(f"Application API error: {e.response.status_code}")
                break
            except httpx.TimeoutException:
                logger.warning("Timeout fetching applications list")
                break

            data = response.json()
            apps = data.get("objects", [])
            all_apps.extend(apps)

            logger.info(f"Retrieved {len(apps)} applications (total so far: {len(all_apps)})")

            next_url = data.get("meta", {}).get("next")
            if next_url and not next_url.startswith("http"):
                if next_url.startswith("?"):
                    next_url = f"{endpoint}{next_url}"
                else:
                    next_url = f"{self.base_url}{next_url}"
            if next_url and not self._validate_pagination_url(next_url):
                break

        logger.info(f"Listed {len(all_apps)} applications in domain {self.domain}")
        return all_apps

    def discover_form_xmlns(self, form_name: str) -> str | None:
        """Search all apps in the domain for a form by name, return its xmlns.

        Useful when the form is in a different app than the deliver app.
        Calls list_applications(), then get_form_xmlns() for each app until found.
        """
        apps = self.list_applications()
        for app in apps:
            app_id = app.get("id")
            if app_id:
                xmlns = self.get_form_xmlns(app_id, form_name)
                if xmlns:
                    logger.info(f"Discovered xmlns for '{form_name}' in app {app_id}")
                    return xmlns
        logger.warning(f"Form '{form_name}' not found in any of {len(apps)} apps in domain {self.domain}")
        return None

    def fetch_case_by_id(self, case_id: str) -> dict | None:
        """
        Fetch a single case by ID.

        Args:
            case_id: CommCare case ID

        Returns:
            Case dictionary or None if not found
        """
        if not self.check_token_valid():
            raise ValueError("CommCare OAuth not configured or expired.")

        endpoint = f"{self.base_url}/a/{self.domain}/api/case/v2/{case_id}/"

        headers = {
            "Authorization": self.authorization,
            "Content-Type": "application/json",
        }

        try:
            response = httpx.get(endpoint, headers=headers, timeout=30.0)
            response.raise_for_status()
            return response.json()
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 404:
                return None
            raise


def is_cchq_oauth_active(request: HttpRequest) -> bool:
    """Is the user's stored CommCare HQ OAuth session usable right now?

    Thin wrapper around ``CommCareDataAccess.check_token_valid()`` (domain-less
    -- this only asks "is the token itself alive", not "does it have access to
    a specific domain"). Every CCHQ "connected"/"authorized" badge or gate
    should call this instead of re-checking ``commcare_oauth``'s ``expires_at``
    directly: several call sites (the main Labs overview badge, the coverage
    map pages, the MBW monitoring dashboard) used to each duplicate that raw,
    no-refresh timestamp check, reporting a merely time-expired (but
    perfectly refreshable) token as disconnected and forcing a needless
    re-authorize click — exactly the same shape of bug already fixed for
    ``workflow_auth_status_api``, just left standing everywhere else.
    """
    return CommCareDataAccess(request, "").check_token_valid()


def _with_case_limit(url: str, params: dict | None, limit: int) -> tuple[str, dict | None]:
    """``url``/``params`` of a Case API page asking for ``limit`` cases: in ``params`` for the first page, inside the
    base64 ``cursor`` of the url for a later one."""
    import base64
    from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

    if params is not None:
        return url, {**params, "limit": limit}
    parts = urlsplit(url)
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    cursor = query.get("cursor")
    if not cursor:
        query["limit"] = str(limit)
    else:
        inner = parse_qsl(base64.b64decode(cursor + "=" * (-len(cursor) % 4)).decode(), keep_blank_values=True)
        inner = [(k, str(limit) if k == "limit" else v) for k, v in inner]
        if not any(k == "limit" for k, _ in inner):
            inner.insert(0, ("limit", str(limit)))
        query["cursor"] = base64.b64encode(urlencode(inner).encode()).decode()
    return urlunsplit(parts._replace(query=urlencode(query))), None
