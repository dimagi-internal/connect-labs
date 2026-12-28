"""Filling a cold cache for a SQL filter must not read the opportunity's visits back into Python.

The audit filter and the deliver-unit-type lookup query Postgres. On a cold cache they filled it with
``fetch_raw_visits``, which ends by building every visit with its form data; the result was thrown
away. On a 154k-visit opportunity that got the Celery worker process killed (SIGKILL) three times in
December 2026, each time taking a person's audit with it.
"""

from unittest.mock import patch

import pytest

from connect_labs.labs.analysis.backends.sql.backend import SQLBackend
from connect_labs.labs.analysis.backends.sql.tests.test_raw_cache_concurrent_writers import (
    OPP,
    TOTAL,
    _counting_client,
    _export,
    _records,
)


@pytest.fixture
def no_read_back():
    with patch.object(SQLBackend, "_load_from_cache", side_effect=AssertionError("read every visit back")):
        yield


@pytest.mark.django_db
def test_a_cold_audit_filter_fills_the_cache_and_answers_without_reading_it_back(no_read_back):
    client = _counting_client([_records(TOTAL)])
    with _export(client):
        ids = SQLBackend().filter_visits_for_audit(OPP, "t", expected_visit_count=None)

    assert client.paginate.call_count == 1
    assert len(ids) == TOTAL


@pytest.mark.django_db
def test_a_cold_deliver_unit_type_lookup_does_not_read_it_back(no_read_back):
    client = _counting_client([_records(TOTAL)])
    with _export(client):
        types = SQLBackend().get_deliver_unit_types_for_opportunity(OPP, "t", expected_visit_count=None)

    assert client.paginate.call_count == 1
    assert isinstance(types, list)
