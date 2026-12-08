"""
CCHQ Form API fetcher for the analysis pipeline.

Fetches forms from CommCare HQ and normalizes them to the same dict shape
as Connect CSV visits, so FieldComputation path extraction works identically.
"""

import logging
from datetime import datetime, timedelta

from django.http import HttpRequest

from connect_labs.labs.analysis.config import DataSourceConfig
from connect_labs.labs.analysis.data_access import fetch_opportunity_metadata
from connect_labs.labs.integrations.commcare.api_client import CommCareDataAccess

logger = logging.getLogger(__name__)


def _received_on_start(data_source: DataSourceConfig) -> str | None:
    """ISO date N days ago for the Form API received_on filter, or None.

    When data_source.form_lookback_days > 0 we only pull recent forms, so the
    fetch stays light on multi-opp reports that only need recent weeks. 0
    (default) means no filter — fetch all history.
    """
    days = getattr(data_source, "form_lookback_days", 0) or 0
    if days <= 0:
        return None
    return (datetime.utcnow() - timedelta(days=days)).date().isoformat()


def normalize_cchq_form_to_visit_dict(form: dict, index: int) -> dict:
    """
    Normalize a CCHQ form dict to look like a Connect visit dict.

    The key insight: FieldComputation uses paths like "form.field_name"
    which work on both Connect's form_json and CCHQ's form data because
    we put the CCHQ form data under the "form_json" key.
    """
    form_data = form.get("form", {})
    meta = form_data.get("meta", {}) if isinstance(form_data, dict) else {}
    username = meta.get("username", "") or meta.get("userID", "")

    received_on = form.get("received_on", "")
    visit_date = None
    if received_on:
        try:
            visit_date = datetime.fromisoformat(received_on.replace("Z", "+00:00")).date().isoformat()
        except (ValueError, AttributeError):
            visit_date = received_on[:10] if len(received_on) >= 10 else None

    return {
        "id": form.get("id", index),
        "opportunity_id": 0,
        "username": username,
        "visit_date": visit_date,
        "status": "approved",
        "entity_id": "",
        "entity_name": "",
        "deliver_unit": "",
        "deliver_unit_id": None,
        "location": "",
        "flagged": False,
        "flag_reason": "",
        "reason": "",
        "form_json": form,  # Entire CCHQ form -- paths start with "form."
        "completed_work": "",
        "status_modified_date": None,
        "review_status": "",
        "review_created_on": None,
        "justification": "",
        "date_created": received_on,
        "completed_work_id": None,
        "images": [],
    }


def resolve_cchq_form_target(
    request: HttpRequest | None,
    data_source: DataSourceConfig,
    access_token: str,
    opportunity_id: int,
    *,
    cchq_access_token: str | None = None,
):
    """The client and the target ``{"domain", "xmlns", "app_id"}`` the whole fetch reads, resolved exactly as
    ``fetch_cchq_forms_as_visit_dicts`` resolves them (domain override or the opportunity's domain and app,
    then the form namespace by gs_app_id, app_id, then every app). Target None when no namespace is found
    (the whole fetch then returns no forms). For the change feed (``cchq_feed``)."""
    if request is None and cchq_access_token is None:
        from connect_labs.labs.integrations.commcare.api_client import CCHQHeadlessError

        raise CCHQHeadlessError(
            "Pipeline data_source.type is 'cchq_forms', which requires a CommCare HQ OAuth token from the "
            "user's web session or a cchq_access_token for a headless caller."
        )
    if data_source.domain:
        cc_domain = data_source.domain
        app_id = data_source.app_id
    else:
        metadata = fetch_opportunity_metadata(access_token, opportunity_id)
        cc_domain = metadata.get("cc_domain")
        if not cc_domain:
            raise ValueError(f"No cc_domain found for opportunity {opportunity_id}")
        app_id = data_source.app_id
        if not app_id and data_source.app_id_source == "opportunity":
            app_id = metadata.get("cc_app_id", "")

    client = CommCareDataAccess(request, cc_domain, cchq_access_token=cchq_access_token)
    if not client.check_token_valid():
        raise ValueError(
            "CommCare OAuth not configured or expired. Please authorize CommCare access at /labs/commcare/initiate/"
        )
    if not client.verify_hq_access():
        from connect_labs.labs.integrations.commcare.api_client import CCHQAuthError

        raise CCHQAuthError(
            f"CommCare HQ rejected the access probe for domain {cc_domain!r}. "
            f"User needs to re-authorize CommCare access at /labs/commcare/initiate/.",
            domain=cc_domain,
        )

    form_name = data_source.form_name
    xmlns = None
    fetch_app_id = None
    if data_source.gs_app_id:
        xmlns = client.get_form_xmlns(data_source.gs_app_id, form_name)
        if xmlns:
            fetch_app_id = data_source.gs_app_id
    if not xmlns and app_id:
        xmlns = client.get_form_xmlns(app_id, form_name)
        if xmlns:
            fetch_app_id = app_id
    if not xmlns:
        xmlns = client.discover_form_xmlns(form_name)
    if not xmlns:
        logger.warning(f"[CCHQ Fetcher] Could not discover xmlns for '{form_name}'")
        return client, None
    return client, {"domain": cc_domain, "xmlns": xmlns, "app_id": fetch_app_id or ""}


def fetch_cchq_forms_as_visit_dicts(
    request: HttpRequest | None,
    data_source: DataSourceConfig,
    access_token: str,
    opportunity_id: int,
    *,
    cchq_access_token: str | None = None,
) -> list[dict]:
    """
    Fetch CCHQ forms and return them as normalized visit dicts.

    Args:
        request: HttpRequest with commcare_oauth in session, or ``None`` for
            headless callers that instead pass ``cchq_access_token``.
        data_source: DataSourceConfig with type="cchq_forms"
        access_token: Connect OAuth token (for opportunity metadata)
        opportunity_id: Opportunity ID (for metadata lookup)
        cchq_access_token: pre-fetched CommCare HQ OAuth access token for
            headless callers (e.g. a scheduled celery task), obtained via
            ``get_valid_cchq_access_token(user)``. Required when ``request``
            is ``None``.

    Returns:
        List of visit-shaped dicts ready for SQL backend processing

    Raises:
        CCHQHeadlessError: If both ``request`` and ``cchq_access_token`` are
            ``None``. Surfaced before the (potentially slow) metadata fetch
            so the failure is fast and the message is direct.
    """
    if request is None and cchq_access_token is None:
        # Import here to avoid a top-level cycle.
        from connect_labs.labs.integrations.commcare.api_client import CCHQHeadlessError

        raise CCHQHeadlessError(
            "Pipeline data_source.type is 'cchq_forms', which requires a "
            "CommCare HQ OAuth token from the user's web session. This call "
            "is running in a headless context (no request) and no "
            "cchq_access_token was provided. Run the preview from the web "
            "UI, pass a token from get_valid_cchq_access_token(user), or "
            "convert the pipeline to a connect_csv data source."
        )

    if data_source.domain:
        # Explicit domain override -- pull from a CommCare domain the
        # opportunity doesn't own (e.g. an unreleased app version under
        # test). app_id is required in this mode (enforced in
        # DataSourceConfig.__post_init__); there's no opportunity-linked
        # app to resolve against a domain the opportunity doesn't own, so
        # skip the metadata fetch entirely.
        cc_domain = data_source.domain
        app_id = data_source.app_id
    else:
        metadata = fetch_opportunity_metadata(access_token, opportunity_id)
        cc_domain = metadata.get("cc_domain")
        if not cc_domain:
            raise ValueError(f"No cc_domain found for opportunity {opportunity_id}")

        app_id = data_source.app_id
        if not app_id and data_source.app_id_source == "opportunity":
            app_id = metadata.get("cc_app_id", "")

    client = CommCareDataAccess(request, cc_domain, cchq_access_token=cchq_access_token)
    if not client.check_token_valid():
        raise ValueError(
            "CommCare OAuth not configured or expired. " "Please authorize CommCare access at /labs/commcare/initiate/"
        )

    # Early access probe — fail loudly before doing the slow xmlns walks
    # and the long form pagination. The local check_token_valid() above is
    # a timestamp check; verify_hq_access() actually pings CCHQ. If our
    # token has been silently de-authorized for this domain, we want the
    # caller to see "Authorize CommCare HQ" instead of "0 forms found".
    if not client.verify_hq_access():
        from connect_labs.labs.integrations.commcare.api_client import CCHQAuthError

        raise CCHQAuthError(
            f"CommCare HQ rejected the access probe for domain {cc_domain!r}. "
            f"The OAuth token's local timestamp may say it's valid, but CCHQ "
            f"is not honoring it for this domain. User needs to re-authorize "
            f"CommCare access at /labs/commcare/initiate/.",
            domain=cc_domain,
        )

    form_name = data_source.form_name
    xmlns = None

    fetch_app_id = None

    # Strategy 1: Try gs_app_id first (for GS forms in separate supervisor app)
    if data_source.gs_app_id:
        xmlns = client.get_form_xmlns(data_source.gs_app_id, form_name)
        if xmlns:
            fetch_app_id = data_source.gs_app_id
            logger.info(f"[CCHQ Fetcher] Found xmlns via gs_app_id: {xmlns}")

    # Strategy 2: Try the main app_id
    if not xmlns and app_id:
        xmlns = client.get_form_xmlns(app_id, form_name)
        if xmlns:
            fetch_app_id = app_id
            logger.info(f"[CCHQ Fetcher] Found xmlns via app_id: {xmlns}")

    # Strategy 3: Search all apps
    if not xmlns:
        xmlns = client.discover_form_xmlns(form_name)
        if xmlns:
            logger.info(f"[CCHQ Fetcher] Discovered xmlns via search: {xmlns}")

    if not xmlns:
        logger.warning(f"[CCHQ Fetcher] Could not discover xmlns for '{form_name}', returning empty")
        return []

    # raise_on_http_error=True: a silent partial result here is indistinguishable
    # from "that was the complete form history" to every downstream consumer
    # (the pipeline cache, the render code) -- mirrors fetch_cases's own flag,
    # added for the identical reason on the cases side: a transient page
    # failure on a cold-cache walk was silently cached as a short-but-complete
    # dataset, with no signal anywhere that it was truncated.
    forms = client.fetch_forms(
        xmlns=xmlns,
        app_id=fetch_app_id,
        received_on_start=_received_on_start(data_source),
        raise_on_http_error=True,
    )
    logger.info(f"[CCHQ Fetcher] Fetched {len(forms)} '{form_name}' forms from {cc_domain}")

    visit_dicts = [normalize_cchq_form_to_visit_dict(form, i) for i, form in enumerate(forms)]
    return visit_dicts


def iter_cchq_forms_as_visit_dicts(
    request: HttpRequest | None,
    data_source: DataSourceConfig,
    access_token: str,
    opportunity_id: int,
    *,
    cchq_access_token: str | None = None,
):
    """Streaming variant of `fetch_cchq_forms_as_visit_dicts` — yields one
    visit_dict per form without loading the whole list into memory.

    Same auth + xmlns-discovery contract as `fetch_cchq_forms_as_visit_dicts`
    (including the ``cchq_access_token`` headless path); the only difference
    is the body is a generator delegating to `client.iter_forms`. Use this
    when downstream callers can chunk-process so the cchq fetch + storage
    path stays bounded in memory regardless of form count. The non-streaming
    variant OOM'd Fargate workers at ~26k MBW registrations (~7KB each →
    ~180MB JSON, then ORM bulk_create on top).
    """
    if request is None and cchq_access_token is None:
        from connect_labs.labs.integrations.commcare.api_client import CCHQHeadlessError

        raise CCHQHeadlessError(
            "Pipeline data_source.type is 'cchq_forms', which requires a "
            "CommCare HQ OAuth token from the user's web session. This call "
            "is running in a headless context (no request) and no "
            "cchq_access_token was provided. Run the preview from the web "
            "UI, pass a token from get_valid_cchq_access_token(user), or "
            "convert the pipeline to a connect_csv data source."
        )

    if data_source.domain:
        cc_domain = data_source.domain
        app_id = data_source.app_id
    else:
        metadata = fetch_opportunity_metadata(access_token, opportunity_id)
        cc_domain = metadata.get("cc_domain")
        if not cc_domain:
            raise ValueError(f"No cc_domain found for opportunity {opportunity_id}")

        app_id = data_source.app_id
        if not app_id and data_source.app_id_source == "opportunity":
            app_id = metadata.get("cc_app_id", "")

    client = CommCareDataAccess(request, cc_domain, cchq_access_token=cchq_access_token)
    if not client.check_token_valid():
        raise ValueError(
            "CommCare OAuth not configured or expired. Please authorize CommCare access at /labs/commcare/initiate/"
        )

    if not client.verify_hq_access():
        from connect_labs.labs.integrations.commcare.api_client import CCHQAuthError

        raise CCHQAuthError(
            f"CommCare HQ rejected the access probe for domain {cc_domain!r}. "
            f"User needs to re-authorize CommCare access at /labs/commcare/initiate/.",
            domain=cc_domain,
        )

    form_name = data_source.form_name
    xmlns = None
    fetch_app_id = None

    if data_source.gs_app_id:
        xmlns = client.get_form_xmlns(data_source.gs_app_id, form_name)
        if xmlns:
            fetch_app_id = data_source.gs_app_id
    if not xmlns and app_id:
        xmlns = client.get_form_xmlns(app_id, form_name)
        if xmlns:
            fetch_app_id = app_id
    if not xmlns:
        xmlns = client.discover_form_xmlns(form_name)

    if not xmlns:
        logger.warning(f"[CCHQ Fetcher] Could not discover xmlns for '{form_name}'")
        return

    logger.info(f"[CCHQ Fetcher] Streaming '{form_name}' forms from {cc_domain}")
    # raise_on_http_error=True -- see the matching comment in
    # fetch_cchq_forms_as_visit_dicts above. This is the variant actually used
    # by the eager multi-pipeline workflow load (pipeline.py's cchq_forms
    # branch), which already passes raise_on_error=True into
    # stream_pipeline_events specifically so a real failure surfaces instead
    # of a fake empty/partial success -- but that only works if the fetch
    # itself raises rather than swallowing the error first.
    for i, form in enumerate(
        client.iter_forms(
            xmlns=xmlns,
            app_id=fetch_app_id,
            received_on_start=_received_on_start(data_source),
            raise_on_http_error=True,
        )
    ):
        yield normalize_cchq_form_to_visit_dict(form, i)
