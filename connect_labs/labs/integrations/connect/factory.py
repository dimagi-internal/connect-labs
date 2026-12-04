"""Factory that picks between real Connect export client and synthetic fixture client.

Call this from every location that today instantiates `ExportAPIClient(...)`
directly. For real opps it returns an unchanged `ExportAPIClient`. For opps
registered in the `synthetic` app it returns a `SyntheticExportClient` that
serves fixture JSON from Google Drive.
"""

from __future__ import annotations

from django.conf import settings

from connect_labs.labs.integrations.connect.export_client import ExportAPIClient, OpportunityNotServedError

# Module-level cache for the DriveClient + FixtureStore singletons.
_drive_client = None
_fixture_store = None


def _build_drive_client():
    from connect_labs.labs.synthetic.gdrive import DriveClient

    return DriveClient()


def _get_fixture_store():
    # Note: in multi-threaded gthread workers two threads can race the
    # `_fixture_store is None` check and construct duplicate singletons.
    # Worst case is two redundant service-account auth refreshes, never
    # incorrect data. Same rationale as registry.get_synthetic_opp().
    global _drive_client, _fixture_store
    if _fixture_store is None:
        from connect_labs.labs.synthetic.fixture_store import FixtureStore
        from connect_labs.labs.synthetic.registry import get_synthetic_opp

        def folder_lookup(opp_id: int) -> str | None:
            row = get_synthetic_opp(opp_id)
            return row.gdrive_folder_id if row else None

        if _drive_client is None:
            _drive_client = _build_drive_client()
        _fixture_store = FixtureStore(drive=_drive_client, folder_lookup=folder_lookup)
    return _fixture_store


def reset_fixture_store_singleton() -> None:
    """For tests and for the reload UI — reset the cached store/client."""
    global _drive_client, _fixture_store
    _drive_client = None
    _fixture_store = None


def not_served_reason(opportunity_id: int) -> str | None:
    """Why this opportunity's export cannot be read anywhere, or None if it can be.

    Ids from LABS_ONLY_OPP_ID_FLOOR up exist only in labs. One whose row is disabled or gone
    has no fixtures here and never had an opportunity on production Connect, so asking
    production sends it the viewer's token for an id that can only answer 404 or 401.
    """
    from connect_labs.labs.synthetic.models import LABS_ONLY_OPP_ID_FLOOR
    from connect_labs.labs.synthetic.registry import get_synthetic_opp

    if int(opportunity_id) < LABS_ONLY_OPP_ID_FLOOR or get_synthetic_opp(int(opportunity_id)):
        return None
    return (
        f"Opportunity {opportunity_id} is a synthetic (labs-only) opportunity that is turned off "
        "or no longer registered in labs, so it has no data to read."
    )


def get_export_client(
    opportunity_id: int,
    access_token: str,
    timeout: float = 60.0,
):
    """Return an ExportAPIClient, or a synthetic client for a registered synthetic opp.

    Priority:
    1. Global GDrive-backed synthetic opportunity (admin-configured)
    2. Real Connect export client, for an id production could hold

    Raises OpportunityNotServedError for a labs-only id labs is not serving.
    """
    from connect_labs.labs.synthetic.client import SyntheticExportClient
    from connect_labs.labs.synthetic.registry import get_synthetic_opp

    synthetic = get_synthetic_opp(opportunity_id)
    if synthetic:
        return SyntheticExportClient(opp_id=opportunity_id, fixture_store=_get_fixture_store())

    refused = not_served_reason(opportunity_id)
    if refused:
        raise OpportunityNotServedError(refused)

    return ExportAPIClient(
        base_url=settings.CONNECT_PRODUCTION_URL,
        access_token=access_token,
        timeout=timeout,
    )
