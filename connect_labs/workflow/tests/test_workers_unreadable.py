"""Connect answering 404 for an opportunity's workers is its answer; any other failure is labs' to look at."""

from unittest.mock import MagicMock, patch

import pytest

from connect_labs.labs.integrations.connect.export_client import ExportAPIError
from connect_labs.workflow.data_access import WorkflowDataAccess


@pytest.mark.parametrize("status, level", [(404, "WARNING"), (500, "ERROR"), (None, "ERROR")])
def test_only_a_404_is_not_an_error(caplog, status, level):
    client = MagicMock()
    client.__enter__.return_value.fetch_all.side_effect = ExportAPIError("refused", status_code=status)
    access = WorkflowDataAccess.__new__(WorkflowDataAccess)
    access.access_token = "t"
    with patch("connect_labs.labs.integrations.connect.factory.get_export_client", return_value=client):
        assert access.get_workers(1976) == []
    assert [r.levelname for r in caplog.records if "Failed to fetch workers" in r.message] == [level]
