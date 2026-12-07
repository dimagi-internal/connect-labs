"""
OCS Sessions fetcher for the analysis pipeline.

Fetches sessions from Open Chat Studio and normalizes them to the same dict
shape as Connect CSV visits, so FieldComputation path extraction works
identically.

Session data is placed under form_json["session"] so pipeline field paths
follow the pattern "session.participant.identifier", "session.status", etc.
"""

import logging
from datetime import datetime

from django.http import HttpRequest

from connect_labs.labs.analysis.config import DataSourceConfig

logger = logging.getLogger(__name__)


class OCSHeadlessError(Exception):
    """Raised when an ocs_sessions pipeline is run without a web request."""

    pass


def ocs_api_key_for(data_source_dict: dict, *, mcp_caller=None) -> str:
    """The team key an ocs_sessions pipeline reads with ("" = read as a person).

    An explicit ``api_key`` in the schema wins (the old route for a non-default
    team). Under an MCP call the server's keys are never used: the pipeline reads
    as the caller, with their own OCS token (ocs_tokens.current_mcp_caller). A
    schema that names ``ocs_team`` reads with that team's key from
    settings.OCS_TEAM_API_KEYS, which is deploy configuration, so no key is ever
    written into a schema or a template; a team with no key configured is an
    error rather than a silent read of the default team (which would return no
    sessions and look like a bot nobody has talked to). Otherwise the default
    team's settings.OCS_API_KEY.
    """
    from django.conf import settings

    if data_source_dict.get("api_key"):
        return data_source_dict["api_key"]
    if mcp_caller is not None:
        return ""
    team = data_source_dict.get("ocs_team") or ""
    if team:
        key = (getattr(settings, "OCS_TEAM_API_KEYS", None) or {}).get(team, "")
        if not key:
            raise ValueError(
                f"No Open Chat Studio key is configured for team '{team}'. "
                "Add one to the OCS_TEAM_API_KEYS setting (a JSON object of team slug to key)."
            )
        return key
    return getattr(settings, "OCS_API_KEY", "") or ""


def normalize_ocs_session_to_visit_dict(session: dict, index: int) -> dict:
    """
    Normalize an OCS session dict to look like a Connect visit dict.

    Session data is stored under form_json["session"] so FieldComputation
    paths like "session.participant.identifier" work via the existing dot-
    notation extractor — the same mechanism CCHQ uses with "form.*" paths.

    username is set to participant.identifier (the Connect ID / phone number)
    so grouping_key: "username" works consistently across all pipeline types.
    """
    participant = session.get("participant") or {}
    identifier = participant.get("identifier", "") or participant.get("remote_id", "")

    created_at = session.get("created_at", "")
    visit_date = None
    if created_at:
        try:
            visit_date = datetime.fromisoformat(created_at.replace("Z", "+00:00")).date().isoformat()
        except (ValueError, AttributeError):
            visit_date = created_at[:10] if len(created_at) >= 10 else None

    return {
        "id": session.get("id", index),
        "opportunity_id": 0,
        "username": identifier,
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
        # Entire session nested under "session" key — paths start with "session."
        "form_json": {"session": session},
        "completed_work": "",
        "status_modified_date": None,
        "review_status": "",
        "review_created_on": None,
        "justification": "",
        "date_created": created_at,
        "completed_work_id": None,
        "images": [],
    }


def fetch_ocs_sessions_as_visit_dicts(
    request: HttpRequest | None,
    data_source: DataSourceConfig,
) -> list[dict]:
    """
    Fetch all OCS sessions for the configured experiment and return them as
    normalized visit dicts.

    Args:
        request: HttpRequest with ocs_oauth in session, or None for headless
            callers. Raises OCSHeadlessError when None — OCS sessions require
            an OCS OAuth token from the user's web session.
        data_source: DataSourceConfig with type="ocs_sessions" and experiment_id.

    Returns:
        List of visit-shaped dicts ready for SQL backend processing.

    Raises:
        OCSHeadlessError: If request is None.
        ValueError: If experiment_id is not configured or OCS token is missing.
    """
    if not data_source.experiment_id:
        raise ValueError("ocs_sessions data source requires experiment_id to be set in the pipeline schema.")

    from django.conf import settings

    from connect_labs.labs.integrations.ocs.api_client import OCSAPIError, OCSDataAccess

    experiment_id = data_source.experiment_id

    # Prefer api_key (X-API-KEY) when available — it gives team-scoped access
    # regardless of which OCS account the viewer is logged into. Fall back to
    # the user's OAuth Bearer token when no api_key is configured.
    #
    # data_source.api_key is resolved in data_access.py: an explicit per-schema
    # key wins (for a non-default OCS team), otherwise settings.OCS_API_KEY.
    #
    # This used to fall back to settings.OCS_PIPELINE_API_KEY, a setting that
    # was READ HERE AND DEFINED NOWHERE — not in config/settings, not in
    # .env.tpl, not in the task definitions. getattr(..., "") therefore returned
    # "" every time, so the fallback never fell back. That is half of why the
    # only key that ever reached this function was one hardcoded into a workflow
    # template: of the two configuration routes, one had no definition (this
    # one) and the other, OCS_API_KEY, had no reader and was never wired into
    # ECS. Inlining the credential was the only path that worked.
    api_key = data_source.api_key

    if api_key or data_source.bearer_token:
        import httpx

        base_url = getattr(settings, "OCS_URL", "https://www.openchatstudio.com").rstrip("/")
        # A person's own token (an MCP caller) reads only what they can see in OCS;
        # a key reads its team's sessions.
        headers = {"X-API-KEY": api_key} if api_key else {"Authorization": f"Bearer {data_source.bearer_token}"}
        http_client = httpx.Client(headers=headers, timeout=30.0)
        close_client = http_client.close
    else:
        if request is None:
            raise OCSHeadlessError(
                "Pipeline data_source.type is 'ocs_sessions' with no api_key configured. "
                "This requires an OCS OAuth token from the user's web session, but the call "
                "is running in a headless context. Either set api_key in the pipeline schema "
                "or run the preview from the web UI."
            )
        client = OCSDataAccess(request=request)
        if not client.check_token_valid():
            raise ValueError(
                "OCS OAuth not configured or expired. " "Please authorize OCS access at /labs/ocs/initiate/"
            )
        base_url = client.base_url
        http_client = client.http_client
        close_client = client.close

    logger.info(f"[OCS Fetcher] Fetching all sessions for experiment {experiment_id}...")

    # Paginate through all sessions — list_sessions only returns one page.
    all_sessions = []
    url = f"{base_url}/api/sessions/"
    params = {
        "experiment": experiment_id,
        "ordering": "created_at",
        "page_size": 100,
    }

    page = 0
    while url:
        page += 1
        try:
            response = http_client.get(url, params=params if page == 1 else None)
            response.raise_for_status()
            data = response.json()
        except Exception as e:
            raise OCSAPIError(f"Failed to fetch OCS sessions (page {page}): {e}") from e

        if isinstance(data, dict):
            results = data.get("results", [])
            url = data.get("next")
        else:
            results = data
            url = None

        all_sessions.extend(results)
        logger.debug(f"[OCS Fetcher] Page {page}: {len(results)} sessions (total: {len(all_sessions)})")

    try:
        if data_source.session_detail:
            for session in all_sessions:
                _add_session_detail(http_client, base_url, session)
    finally:
        close_client()
    logger.info(f"[OCS Fetcher] Fetched {len(all_sessions)} sessions for experiment {experiment_id}")

    return [normalize_ocs_session_to_visit_dict(s, i) for i, s in enumerate(all_sessions)]


def _add_session_detail(http_client, base_url: str, session: dict) -> None:
    """Add what only a session's detail carries: its participant data and message count.

    The list endpoint omits both (OCS ExperimentSessionSerializer drops messages,
    usage and participant_data unless include_messages). participant_data is OCS's
    snapshot as of the session's latest trace, so each session keeps the answers it
    collected even when the same participant answers again in a later session. The
    messages themselves are not kept: they are counted, and the answers a report
    needs are the ones the bot saved.
    """
    from connect_labs.labs.integrations.ocs.api_client import OCSAPIError

    session_id = session.get("id")
    if not session_id:
        return
    url = f"{base_url}/api/sessions/{session_id}/"
    try:
        response = http_client.get(url)
        response.raise_for_status()
        detail = response.json()
    except Exception as e:
        raise OCSAPIError(f"Failed to fetch OCS session detail for {session_id}: {e}") from e
    session["participant_data"] = detail.get("participant_data") or {}
    session["message_count"] = len(detail.get("messages") or [])
