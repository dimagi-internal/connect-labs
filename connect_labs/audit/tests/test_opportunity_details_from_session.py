"""get_opportunity_details answers from the session's org tree before calling Connect.

The live /export/opp_org_program_list/ call returns the user's whole org tree.
For a program manager it took 14.7s on average on 2026-12-18. Every bulk-data
load made that call only to show the opportunity's name, and enough of them
paged labs-jj-alb-latency-high. The session already holds the same tree from
OAuth login.
"""

from unittest.mock import MagicMock, patch

from connect_labs.audit.data_access import AuditDataAccess


def _data_access(request):
    da = AuditDataAccess.__new__(AuditDataAccess)
    da.request = request
    da.production_url = "https://connect.example"
    da.http_client = MagicMock()
    return da


def test_session_hit_makes_no_connect_call():
    da = _data_access(request=object())
    tree = {"opportunities": [{"id": 7, "name": "Other"}, {"id": 874, "name": "KMC round 3"}]}
    with patch("connect_labs.labs.context.get_org_data", return_value=tree):
        assert da.get_opportunity_details(874) == {"id": 874, "name": "KMC round 3"}
    da.http_client.get.assert_not_called()


def test_session_miss_falls_back_to_connect():
    da = _data_access(request=object())
    response = MagicMock()
    response.json.return_value = {"opportunities": [{"id": 2510, "name": "Created after login"}]}
    da.http_client.get.return_value = response
    with patch("connect_labs.labs.context.get_org_data", return_value={"opportunities": []}):
        assert da.get_opportunity_details(2510) == {"id": 2510, "name": "Created after login"}
    da.http_client.get.assert_called_once_with("https://connect.example/export/opp_org_program_list/")


def test_no_request_goes_straight_to_connect():
    da = _data_access(request=None)
    response = MagicMock()
    response.json.return_value = {"opportunities": [{"id": 1, "name": "Batch"}]}
    da.http_client.get.return_value = response
    with patch("connect_labs.labs.context.get_org_data") as get_org_data:
        assert da.get_opportunity_details(1) == {"id": 1, "name": "Batch"}
    get_org_data.assert_not_called()


def test_a_broken_session_read_still_answers_from_connect():
    da = _data_access(request=object())
    response = MagicMock()
    response.json.return_value = {"opportunities": [{"id": 3, "name": "Live"}]}
    da.http_client.get.return_value = response
    with patch("connect_labs.labs.context.get_org_data", side_effect=RuntimeError("session store down")):
        assert da.get_opportunity_details(3) == {"id": 3, "name": "Live"}
