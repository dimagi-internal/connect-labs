"""A fund can name opportunities its viewer cannot read on Connect.

Funds are public, and Connect answers 404 for an opportunity outside the viewer's
organizations. The page used to log that as an error and count the opportunity as zero.
"""

import json
import logging
from unittest.mock import MagicMock, patch

import httpx
import pytest

from connect_labs.funder_dashboard.data_access import FunderDashboardDataAccess
from connect_labs.funder_dashboard.views import FundPipelineDataView
from connect_labs.labs.integrations.connect.export_client import ExportAPIClient, ExportAPIError

LOGGER = "connect_labs.funder_dashboard.data_access"


def _export_client(handler):
    client = ExportAPIClient("https://connect.example", "tok")
    client.http_client = httpx.Client(transport=httpx.MockTransport(handler))
    return client


@pytest.fixture
def data_access():
    with patch("connect_labs.funder_dashboard.data_access.LabsRecordAPIClient"):
        yield FunderDashboardDataAccess(program_id="1", access_token="tok")


@pytest.fixture
def connect():
    """Answer each export request from a handler, through the real export client."""
    with (
        patch("connect_labs.labs.integrations.connect.factory.get_export_client") as factory,
        patch("connect_labs.labs.integrations.connect.export_client._record_export_audit"),
    ):

        def answer_with(handler):
            factory.side_effect = lambda **kwargs: _export_client(handler)

        yield answer_with


@pytest.mark.parametrize("status, level", [(404, logging.WARNING), (500, logging.ERROR), (401, logging.ERROR)])
def test_only_a_404_is_logged_below_error(data_access, connect, caplog, status, level):
    connect(lambda request: httpx.Response(status))

    with caplog.at_level(logging.DEBUG, logger=LOGGER), pytest.raises(ExportAPIError) as raised:
        data_access.fetch_user_visits(879)

    assert raised.value.status_code == status
    assert [r.levelno for r in caplog.records if r.name == LOGGER] == [level]


def test_the_page_names_what_it_could_not_read(data_access, connect):
    def handler(request):
        if "/879/" in request.url.path:
            return httpx.Response(404)
        if "/880/" in request.url.path and "completed_works" in request.url.path:
            return httpx.Response(500)
        return httpx.Response(200, json={"results": [{"status": "approved"}], "next": None})

    connect(handler)
    fund = MagicMock(
        allocations=[
            {"opportunity_id": 879, "opportunity_name": "No access"},
            {"opportunity_id": 880, "opportunity_name": "Payments broken"},
            {"opportunity_id": 881, "opportunity_name": "Readable"},
        ]
    )
    data_access.get_fund_by_id = MagicMock(return_value=fund)
    view = FundPipelineDataView()
    view.kwargs = {"pk": 1}
    request = MagicMock(session={"labs_oauth": {"access_token": "tok"}})

    with patch("connect_labs.funder_dashboard.views._get_data_access", return_value=data_access):
        events = [json.loads(e.removeprefix("data: ")) for e in view.stream_data(request)]

    data = events[-1]["data"]
    assert data["unavailable"] == [
        {
            "opp_name": "No access",
            "reason": "you do not have access to it on Connect, or it does not exist",
        },
        {"opp_name": "Payments broken", "reason": "its data could not be loaded"},
    ]
    assert [v["opp_id"] for v in data["visits"]] == [880, 881]
    assert [p["opp_id"] for p in data["payments"]] == [881]
    assert not any("Got 0 visits" in e["message"] for e in events)
