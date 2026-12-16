"""Single-flight for the cross-opportunity session sweep (#3686).

On 2026-12-16 one auditor loaded /audit/api/31800/bulk-data/ several times at
once. The session was unresolvable for them, and the miss memo only lands when a
sweep finishes, so each concurrent request ran its own ~495-probe sweep against
production Connect (1,482 probes, then 404). These tests pin that a request
arriving while a sweep for the same (session, caller) is running waits for that
sweep's answer instead of starting another, and that the guard fails open.
"""

from unittest.mock import MagicMock, patch

import pytest
from django.core.cache import cache

from connect_labs.audit import data_access as da_module
from connect_labs.audit.data_access import (
    _session_miss_cache_key,
    _session_opp_cache_key,
    _session_sweep_lock_key,
)


class FakeSession:
    def __init__(self, id, opportunity_id):
        self.id = id
        self.opportunity_id = opportunity_id
        self.data = {"opportunity_id": opportunity_id}
        self.storage_opportunity_id = opportunity_id


@pytest.fixture(autouse=True)
def _clear_cache():
    cache.clear()
    yield
    cache.clear()


def _data_access(main_client, opportunity_id=1973, access_token="fake"):
    with patch("connect_labs.workflow.data_access.LabsRecordAPIClient") as MockAPI:
        MockAPI.return_value = main_client
        from connect_labs.audit.data_access import AuditDataAccess

        return AuditDataAccess(access_token=access_token, opportunity_id=opportunity_id)


def _leader_finishes(on_first_sleep):
    """A time.sleep stand-in: the first poll is when the running sweep completes."""
    calls = []

    def _sleep(_seconds):
        if not calls:
            on_first_sleep()
        calls.append(_seconds)

    return _sleep, calls


class TestSweepSingleFlight:
    def test_waiter_takes_the_leaders_hit_with_one_fetch_and_no_sweep(self):
        found = FakeSession(id=31800, opportunity_id=1976)
        main_client = MagicMock()
        main_client.get_record_by_id.side_effect = lambda sid, **kw: (
            found if kw.get("opportunity_id") == 1976 else None
        )
        da = _data_access(main_client)
        da.search_opportunities = MagicMock(return_value=[{"id": n} for n in range(2000, 2495)])

        lock_key = _session_sweep_lock_key(31800, "fake")
        cache.add(lock_key, True, 600)

        def leader_done():
            cache.set(_session_opp_cache_key(31800), 1976, 600)
            cache.delete(lock_key)

        sleep, polls = _leader_finishes(leader_done)
        with patch.object(da_module.time, "sleep", side_effect=sleep):
            session = da.get_audit_session(31800)

        assert session is found
        assert polls, "the request should have waited for the running sweep"
        da.search_opportunities.assert_not_called()
        scopes = [c.kwargs.get("opportunity_id") for c in main_client.get_record_by_id.call_args_list]
        # Ambient scope, then the leader's answer: no fan-out.
        assert scopes == [None, 1976]

    def test_waiter_takes_the_leaders_miss_without_sweeping(self):
        main_client = MagicMock()
        main_client.get_record_by_id.return_value = None
        da = _data_access(main_client)
        da.search_opportunities = MagicMock(return_value=[{"id": n} for n in range(2000, 2495)])

        lock_key = _session_sweep_lock_key(31800, "fake")
        cache.add(lock_key, True, 600)

        def leader_done():
            cache.set(_session_miss_cache_key(31800, "fake"), True, 300)
            cache.delete(lock_key)

        sleep, _polls = _leader_finishes(leader_done)
        with patch.object(da_module.time, "sleep", side_effect=sleep):
            assert da.get_audit_session(31800) is None

        da.search_opportunities.assert_not_called()
        assert main_client.get_record_by_id.call_count == 1  # the ambient scope only

    def test_another_callers_sweep_does_not_hold_this_one(self):
        """The lock is per caller, like the miss memo: a colleague's sweep says nothing about yours."""
        found = FakeSession(id=31800, opportunity_id=1976)
        main_client = MagicMock()
        main_client.get_record_by_id.side_effect = lambda sid, **kw: (
            found if kw.get("opportunity_id") == 1976 else None
        )
        da = _data_access(main_client, access_token="mine")
        da.search_opportunities = MagicMock(return_value=[{"id": 1976}])

        cache.add(_session_sweep_lock_key(31800, "someone-else"), True, 600)

        with patch.object(da_module.time, "sleep") as sleep:
            assert da.get_audit_session(31800) is found
        sleep.assert_not_called()

    def test_a_leader_that_never_answers_does_not_cost_the_answer(self):
        """Fail open: when the wait runs out, the request sweeps itself, as before the guard."""
        found = FakeSession(id=31800, opportunity_id=1976)
        main_client = MagicMock()
        main_client.get_record_by_id.side_effect = lambda sid, **kw: (
            found if kw.get("opportunity_id") == 1976 else None
        )
        da = _data_access(main_client)
        da.search_opportunities = MagicMock(return_value=[{"id": 1976}])

        lock_key = _session_sweep_lock_key(31800, "fake")
        cache.add(lock_key, True, 600)

        with patch.object(da_module, "_SESSION_SWEEP_WAIT_SECONDS", 0):
            assert da.get_audit_session(31800) is found

        da.search_opportunities.assert_called_once()
        # The stuck leader's lock is not ours to release.
        assert cache.get(lock_key)

    def test_lock_is_released_after_a_sweep(self):
        main_client = MagicMock()
        main_client.get_record_by_id.return_value = None
        da = _data_access(main_client)
        da.search_opportunities = MagicMock(return_value=[{"id": 1976}])

        assert da.get_audit_session(31800) is None
        assert cache.get(_session_sweep_lock_key(31800, "fake")) is None

    def test_lock_is_released_when_the_sweep_raises(self):
        main_client = MagicMock()
        main_client.get_record_by_id.return_value = None
        da = _data_access(main_client)
        da.search_opportunities = MagicMock(side_effect=RuntimeError("connect down"))

        assert da.get_audit_session(31800) is None
        assert cache.get(_session_sweep_lock_key(31800, "fake")) is None
