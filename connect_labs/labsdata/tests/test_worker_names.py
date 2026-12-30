"""``visits.flw_name``: a worker's display name beside their Connect username.

Fixture data is invented (no real visits, no names): this repo is public.
"""

from datetime import date, timedelta
from unittest import mock

import pytest
from canopy_sdk.testing.built_once import built_once
from django.db import connection
from django.utils import timezone

from connect_labs.labs.access import scopes
from connect_labs.labs.analysis.backends.sql.models import RawVisitCache
from connect_labs.labs.analysis.config import USER_VISITS_RAW_SLOT
from connect_labs.labsdata import dictionary, engine, service, spaces, worker_names
from connect_labs.labsdata.engine import run_query
from connect_labs.labsdata.models import WorkerName
from connect_labs.labsdata.scope import Opportunity

pytestmark = pytest.mark.django_db

OPP = Opportunity(id=941, name="Opp N", llo="LLO N")
OTHER = Opportunity(id=942, name="Opp M", llo="LLO M")


def _visit(opp, n, username):
    return RawVisitCache(
        opportunity_id=opp,
        pipeline_id=USER_VISITS_RAW_SLOT,
        visit_count=3,
        expires_at=timezone.now() + timedelta(hours=1),
        visit_id=f"v{opp}-{n}",
        username=username,
        visit_date=date(2026, 9, 1) + timedelta(days=n),
        status="approved",
        form_json={"form": {}},
    )


@built_once
def cache():
    RawVisitCache.objects.bulk_create(
        [_visit(OPP.id, 0, "u-alpha"), _visit(OPP.id, 1, "u-alpha"), _visit(OPP.id, 2, "u-beta")]
        + [_visit(OTHER.id, 0, "u-gamma")]
    )


def _names(opp_id, **names):
    now = timezone.now()
    WorkerName.objects.bulk_create(
        [WorkerName(opportunity_id=opp_id, username=u, name=n, fetched_at=now) for u, n in names.items()]
    )


def test_visits_carry_the_workers_name_beside_the_username(cache):
    _names(OPP.id, **{"u-alpha": "Worker Alpha"})
    result = run_query([OPP], "SELECT username, flw_name, COUNT(*) AS n FROM visits GROUP BY 1, 2 ORDER BY 1")
    assert result.rows == [["u-alpha", "Worker Alpha", 2], ["u-beta", None, 1]]
    assert "flw_name" in {c for c, _t, _m in engine.VISIT_COLUMNS}


def test_a_name_from_another_opportunity_is_never_handed_to_the_statement(cache):
    _names(OTHER.id, **{"u-gamma": "Worker Gamma", "u-beta": "Worker Beta Elsewhere"})
    assert worker_names.names_for([OPP.id]) == {}
    result = run_query([OPP], "SELECT DISTINCT flw_name FROM visits")
    assert result.rows == [[None]]


def test_the_column_order_matches_visit_columns(cache):
    result = run_query([OPP], "SELECT * FROM visits LIMIT 1")
    assert result.columns == [c for c, _t, _m in engine.VISIT_COLUMNS]


def test_refresh_fetches_stale_opportunities_as_the_caller_and_keeps_real_names_only():
    fetched = {"u-alpha": "Worker Alpha", "u-beta": "u-beta"}  # fetch_flw_names falls back to the username
    with mock.patch("connect_labs.labs.analysis.data_access.fetch_flw_names", return_value=fetched) as fetch:
        report = worker_names.refresh("tok", [OPP.id])
        assert fetch.call_args.args[:2] == ("tok", OPP.id)
        assert report == [{"opportunity_id": OPP.id, "names": 1}]
        assert worker_names.names_for([OPP.id]) == {"u-alpha": "Worker Alpha"}

        # Fresh now: a second open does not fetch again.
        assert worker_names.refresh("tok", [OPP.id]) == []
        assert fetch.call_count == 1


def test_refresh_fetches_again_once_the_copy_is_old():
    old = timezone.now() - worker_names.MAX_AGE - timedelta(minutes=1)
    WorkerName.objects.create(opportunity_id=OPP.id, username="u-alpha", name="Old Name", fetched_at=old)
    with mock.patch("connect_labs.labs.analysis.data_access.fetch_flw_names", return_value={"u-alpha": "New Name"}):
        worker_names.refresh("tok", [OPP.id])
    assert worker_names.names_for([OPP.id]) == {"u-alpha": "New Name"}


def test_refresh_never_raises_and_needs_a_token():
    assert worker_names.refresh(None, [OPP.id]) == []
    with mock.patch(
        "connect_labs.labs.analysis.data_access.fetch_flw_names", side_effect=RuntimeError("connect down")
    ):
        report = worker_names.refresh("tok", [OPP.id])
    assert report[0]["opportunity_id"] == OPP.id and "connect down" in report[0]["error"]
    assert worker_names.names_for([OPP.id]) == {}


def test_refresh_leaves_the_names_to_a_request_already_storing_them():
    # A second connection stands for the other open of the page: its transaction is still running.
    old = timezone.now() - worker_names.MAX_AGE - timedelta(minutes=1)
    WorkerName.objects.create(opportunity_id=OPP.id, username="u-alpha", name="Old Name", fetched_at=old)
    other = connection.copy()
    try:
        with mock.patch(
            "connect_labs.labs.analysis.data_access.fetch_flw_names", return_value={"u-alpha": "New Name"}
        ):
            with other.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_lock(%s, %s)", [worker_names._STORE_LOCK, OPP.id])
                report = worker_names.refresh("tok", [OPP.id])
                assert report[0]["opportunity_id"] == OPP.id and "skipped" in report[0]
                assert worker_names.names_for([OPP.id]) == {"u-alpha": "Old Name"}
                cursor.execute("SELECT pg_advisory_unlock(%s, %s)", [worker_names._STORE_LOCK, OPP.id])
            # The other request is done: the names are stored as usual.
            assert worker_names.refresh("tok", [OPP.id]) == [{"opportunity_id": OPP.id, "names": 1}]
            assert worker_names.names_for([OPP.id]) == {"u-alpha": "New Name"}
    finally:
        other.close()


def test_describe_refreshes_names_for_a_person(cache):
    with mock.patch("connect_labs.labsdata.scope.resolve", return_value=[OPP]):
        space = spaces.generate(scopes.Caller(access_token="tok"), opportunity_ids=[OPP.id])
    with mock.patch.object(worker_names, "refresh") as refresh:
        service.describe(scopes.Caller(access_token="tok"), space, include_registries=False, include_fields=False)
    refresh.assert_called_once_with("tok", [OPP.id])


def test_the_worker_sync_fills_a_gap():
    from connect_labs.workers.models import ConnectWorker, WorkerMembership

    w = ConnectWorker.objects.create(username="u-beta", name="Worker Beta")
    WorkerMembership.objects.create(worker=w, opportunity_id=OPP.id)
    _names(OPP.id, **{"u-alpha": "Worker Alpha"})
    assert worker_names.names_for([OPP.id]) == {"u-alpha": "Worker Alpha", "u-beta": "Worker Beta"}
    assert worker_names.names_for([OTHER.id]) == {}


def test_an_export_drops_the_name_unless_a_manager_allows_it():
    kind, setting, _params, _quasi = dictionary.VISIT_COLUMN_ENTRIES["flw_name"]
    assert setting == "drop"
