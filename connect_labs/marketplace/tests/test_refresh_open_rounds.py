"""The extra daily reads of rounds still taking applications."""

from unittest import mock

import pytest

from connect_labs.marketplace import tasks
from connect_labs.marketplace.importer import ImportFailed


def _open(exists: bool):
    return mock.patch(
        "connect_labs.marketplace.queries.open_rounds",
        return_value=mock.Mock(exists=mock.Mock(return_value=exists)),
    )


def test_it_reads_only_the_open_rounds():
    with (
        _open(True),
        mock.patch(
            "connect_labs.marketplace.importer.run_import",
            return_value={
                "rounds": {"selected": ["call-2026"], "intake_warnings": [{"slug": "call-2026", "warning": "w"}]}
            },
        ) as run,
    ):
        assert tasks.refresh_open_rounds() == {
            "rounds": ["call-2026"],
            "warnings": [{"slug": "call-2026", "warning": "w"}],
        }
    run.assert_called_once_with(eoi_rounds=True, open_only=True)


def test_with_no_open_round_it_reads_nothing():
    with _open(False), mock.patch("connect_labs.marketplace.importer.run_import") as run:
        assert tasks.refresh_open_rounds() == {"skipped": "no open rounds"}
    run.assert_not_called()


def test_an_import_already_running_is_skipped_not_failed():
    busy = ImportFailed("IMPORT_IN_PROGRESS", "another import is running")
    with _open(True), mock.patch("connect_labs.marketplace.importer.run_import", side_effect=busy):
        assert tasks.refresh_open_rounds() == {"skipped": "another import is running"}


def test_any_other_failure_is_raised():
    broken = ImportFailed("DIRECTORY_UNREADABLE", "cannot read the sheet")
    with _open(True), mock.patch("connect_labs.marketplace.importer.run_import", side_effect=broken):
        with pytest.raises(ImportFailed):
            tasks.refresh_open_rounds()
