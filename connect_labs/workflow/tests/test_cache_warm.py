"""One background fill of a cold cache: the slot, and the visit-cache task that runs in it."""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from django.core.cache import cache

from connect_labs.workflow import cache_warm, visit_cache
from connect_labs.workflow.cache_warm import WarmSlot
from connect_labs.workflow.visit_cache import visit_warm_slot, warm_visit_cache_in_background


@pytest.fixture(autouse=True)
def _clear_cache():
    cache.clear()
    yield
    cache.clear()


class TestSlot:
    def test_only_the_first_reader_claims_it(self):
        slot = WarmSlot("k")
        assert slot.claim()
        assert slot.claim() is None
        assert WarmSlot("other").claim()

    def test_an_old_fill_cannot_release_a_newer_ones_claim(self):
        """A task queued so long its claim lapsed, then a second reader queued another."""
        late = WarmSlot("k")
        late.claim()
        cache.delete("k")
        newer = WarmSlot("k")
        newer_token = newer.claim()
        assert late.superseded() is True
        late.report("stale stage")
        late.finish("stale failure")
        assert newer.state()["token"] == newer_token and newer.state()["message"] is None
        assert newer.outcome() is None

    def test_a_task_whose_claim_lapsed_with_no_successor_still_runs(self):
        late = WarmSlot("k")
        late.claim()
        cache.delete("k")
        assert late.superseded() is False
        with late.running():
            assert late.state()["running"] is True
        assert late.state() is None

    def test_a_claim_that_could_not_be_queued_does_not_stand(self):
        slot = WarmSlot("k")

        def broker_down(token):
            raise ConnectionError("no broker")

        with pytest.raises(ConnectionError):
            slot.queue_once(broker_down)
        assert slot.state() is None
        assert "no broker" in slot.take_outcome()["error"]

    def test_queue_once_queues_once_and_hands_over_the_token(self):
        tokens = []
        WarmSlot("k").queue_once(tokens.append)
        WarmSlot("k").queue_once(tokens.append)
        assert len(tokens) == 1 and WarmSlot("k").state()["token"] == tokens[0]

    def test_a_claim_from_before_this_format_reads_as_a_fill_under_way(self):
        cache.set("k", "warming", 60)
        assert WarmSlot("k").state() == {"message": None, "started_at": None}

    def test_running_releases_the_claim_and_leaves_the_outcome(self):
        slot = WarmSlot("k")
        slot.claim()
        with slot.running():
            assert slot.state()["running"] is True
        assert slot.state() is None
        assert slot.outcome() == {"error": None}
        assert slot.claim()

    def test_a_reported_failure_is_left_for_the_reader(self):
        slot = WarmSlot("k")
        with slot.running() as outcome:
            outcome["error"] = "no export"
        assert slot.take_outcome() == {"error": "no export"}

    def test_an_exception_is_reported_and_still_raised(self):
        slot = WarmSlot("k")
        with pytest.raises(ValueError):
            with slot.running():
                raise ValueError("boom")
        assert slot.outcome() == {"error": "boom"} and slot.state() is None

    def test_a_started_claim_lapses_without_a_heartbeat(self):
        """A task killed by a deploy must not strand its readers: the claim is short
        once started, and only the heartbeat keeps it."""
        slot = WarmSlot("k")
        with patch.object(cache, "set", wraps=cache.set) as written:
            with slot.running():
                assert written.call_args_list[0].args[2] == cache_warm.RUNNING_SECONDS
        assert cache_warm.RUNNING_SECONDS < cache_warm.QUEUED_SECONDS

    def test_the_heartbeat_keeps_a_long_walk_claimed(self, monkeypatch):
        monkeypatch.setattr(cache_warm, "HEARTBEAT_SECONDS", 0.01)
        slot = WarmSlot("k")
        import time

        # On the module, not the proxy: django's cache is per-thread, and this is a thread.
        spy = MagicMock(wraps=cache)
        monkeypatch.setattr(cache_warm, "cache", spy)
        with slot.running():
            slot.report("downloading")
            time.sleep(0.1)
            assert slot.state()["message"] == "downloading", "a beat must not undo a reported stage"
        assert spy.touch.call_count > 2, "the walk has nothing to tick from; the thread must"
        assert slot.state() is None, "a beat after the release must not take the claim back"

    def _die_running(self, key="k"):
        """A fill claims, starts, then its process dies: no finish, and its claim lapses.
        Returns whether the claim was granted."""
        slot = WarmSlot(key)
        if slot.claim() is None:
            return False
        with patch.object(slot, "finish"):
            with slot.running():
                pass
        cache.delete(key)
        return True

    def test_a_fill_that_died_part_way_is_retried_then_reported(self):
        """Seen live 8 Dec 2026: a load that died part way began again from the start, with no
        error, and the reader waited on it a second time. Now it is retried MAX_LOST_RUNS times,
        then the reader hears why instead of waiting on another start."""
        assert self._die_running()
        for _ in range(cache_warm.MAX_LOST_RUNS):
            assert self._die_running(), "a death or two (a deploy) is retried"
        slot = WarmSlot("k")
        assert slot.claim() is None
        assert slot.state() is None, "no claim may stand for a fill that is not coming"
        outcome = slot.take_outcome()
        assert outcome["code"] == "fill_lost" and "stopped" in outcome["error"]
        assert WarmSlot("k").claim() is None, "refused for the rest of the window"
        cache.delete("k:lost")
        assert WarmSlot("k").claim() is not None, "tried again once the window passes"

    def test_a_fill_that_finishes_clears_the_count(self):
        assert self._die_running() and self._die_running()
        slot = WarmSlot("k")
        slot.claim()
        with slot.running():
            pass
        assert cache.get("k:lost") is None and cache.get("k:live") is None
        for _ in range(cache_warm.MAX_LOST_RUNS + 1):
            assert self._die_running()

    def test_a_claim_that_lapsed_in_the_queue_is_not_a_lost_fill(self):
        """A busy queue lets a claim lapse before its task starts; that is not a death."""
        for _ in range(cache_warm.MAX_LOST_RUNS + 2):
            assert WarmSlot("k").claim() is not None
            cache.delete("k")
        assert cache.get("k:lost") is None

    def test_a_superseded_fill_leaves_the_newer_ones_mark(self):
        late = WarmSlot("k")
        late.claim()
        cache.delete("k")
        newer = WarmSlot("k")
        newer.claim()
        with newer.running():
            late.finish("stale")
            assert cache.get("k:live")["token"] == newer.token

    def test_taking_a_failure_spends_it(self):
        slot = WarmSlot("k")
        slot.finish("no export")
        assert slot.take_outcome() == {"error": "no export"}
        assert slot.take_outcome() is None


class TestVisitWarm:
    def _run(self, *, report=None, raises=None, only=None, definition=None):
        wda = MagicMock()
        wda.get_definition.return_value = definition or SimpleNamespace(opportunity_ids=[523, 524], data={})
        ensure = MagicMock(return_value=report or {"failed": [], "opportunities": []}, side_effect=raises)
        with (
            patch("connect_labs.workflow.data_access.WorkflowDataAccess", return_value=wda),
            patch.object(visit_cache, "ensure_visit_cache", ensure),
        ):
            out = warm_visit_cache_in_background(
                "tok", definition_id=5, owner_opportunity_id=523, scope={"opportunity_id": 523}, only=only
            )
        wda.close.assert_called_once()
        return out, ensure

    def test_it_fills_the_workflows_cache_and_says_it_finished(self):
        _out, ensure = self._run()
        assert ensure.call_args.args[1] == 5
        assert ensure.call_args.kwargs["opportunity_id"] == 523
        assert "start_at" not in ensure.call_args.kwargs
        assert visit_warm_slot(5).outcome() == {"error": None}
        assert visit_warm_slot(5).state() is None

    def test_one_opportunity_is_a_window_of_one(self):
        _out, ensure = self._run(only=524)
        assert ensure.call_args.kwargs["start_at"] == 1 and ensure.call_args.kwargs["limit"] == 1
        assert visit_warm_slot(5, 524).outcome() == {"error": None}
        assert visit_warm_slot(5).outcome() is None, "one worker's fill is not the whole report's"

    def test_an_opportunity_removed_while_queued_downloads_nothing(self):
        """No window would mean every opportunity the workflow spans."""
        out, ensure = self._run(only=999)
        assert ensure.call_count == 0
        assert "999" in out["error"]
        assert "999" in visit_warm_slot(5, 999).outcome()["error"]

    def test_a_task_a_newer_fill_replaced_does_nothing(self):
        slot = visit_warm_slot(5)
        slot.claim()
        ensure = MagicMock()
        with patch.object(visit_cache, "ensure_visit_cache", ensure):
            out = warm_visit_cache_in_background(
                "tok", definition_id=5, owner_opportunity_id=523, scope={"opportunity_id": 523}, claim="older"
            )
        assert out == {"superseded": True} and ensure.call_count == 0
        assert slot.state() is not None

    def test_a_failed_opportunity_is_named_for_the_reader(self):
        report = {"failed": [523], "opportunities": [{"opportunity_id": 523, "error": "pipeline 9: no export"}]}
        out, _ensure = self._run(report=report)
        assert out == {"failed": [523]}
        assert visit_warm_slot(5).outcome() == {"error": "pipeline 9: no export"}

    HEADLESS = {
        "failed": [765],
        "opportunities": [
            {
                "opportunity_id": 765,
                "error": "pipeline 26665: ... and no cchq_access_token was provided.",
                "slots": [
                    {"pipeline_id": 26664, "rows": 3},
                    {"pipeline_id": 26665, "error": "pipeline 26665 failed: ... no cchq_access_token was provided."},
                ],
            }
        ],
    }

    def test_a_viewer_with_no_hq_login_is_told_to_reconnect(self):
        """Run 29804, 2026-11-23: an expired HQ login failed every fill, and nobody was told why."""
        out, ensure = self._run(report=self.HEADLESS)
        assert ensure.call_args.kwargs["cchq_access_token"] is None
        assert out == {"failed": [765]}
        assert visit_warm_slot(5).outcome()["code"] == "cchq_reconnect"

    def test_a_viewer_who_has_an_hq_login_is_not_told_to_reconnect(self):
        """With a token in hand the same failure is a real one; reconnecting would not fix it."""
        wda = MagicMock()
        ensure = MagicMock(return_value=self.HEADLESS)
        users = MagicMock()
        users.objects.filter.return_value.first.return_value = SimpleNamespace(pk=7)
        with (
            patch("connect_labs.workflow.data_access.WorkflowDataAccess", return_value=wda),
            patch.object(visit_cache, "ensure_visit_cache", ensure),
            patch("django.contrib.auth.get_user_model", return_value=users),
            patch("connect_labs.labs.integrations.commcare.cchq_tokens.cchq_token_or_none", return_value="hq-tok"),
        ):
            warm_visit_cache_in_background(
                "tok", definition_id=5, owner_opportunity_id=523, scope={"opportunity_id": 523}, user_id=7
            )
        # A provider, asked again by each HQ pipeline (visit_cache.current_cchq_token).
        assert visit_cache.current_cchq_token(ensure.call_args.kwargs["cchq_access_token"]) == "hq-tok"
        assert "code" not in visit_warm_slot(5).outcome()

    @staticmethod
    def _failing_with(error: str) -> dict:
        return {
            "failed": [765],
            "opportunities": [
                {
                    "opportunity_id": 765,
                    "error": f"pipeline 28694: {error}",
                    "slots": [{"pipeline_id": 28694, "error": f"pipeline 28694 failed: {error}"}],
                }
            ],
        }

    def _run_with_hq_token(self, report):
        ensure = MagicMock(return_value=report)
        users = MagicMock()
        users.objects.filter.return_value.first.return_value = SimpleNamespace(pk=7)
        with (
            patch("connect_labs.workflow.data_access.WorkflowDataAccess", return_value=MagicMock()),
            patch.object(visit_cache, "ensure_visit_cache", ensure),
            patch("django.contrib.auth.get_user_model", return_value=users),
            patch("connect_labs.labs.integrations.commcare.cchq_tokens.cchq_token_or_none", return_value="hq-tok"),
        ):
            warm_visit_cache_in_background(
                "tok", definition_id=5, owner_opportunity_id=523, scope={"opportunity_id": 523}, user_id=7
            )
        return visit_warm_slot(5).outcome()

    def test_a_login_hq_refused_is_told_to_reconnect(self):
        """Run 29804, 2026-11-24: the viewer HAD a token, HQ refused it, and every Retry
        was another fill of up to 17 minutes ending in "could not be loaded"."""
        from connect_labs.labs.integrations.commcare.api_client import CCHQAuthError

        refused = str(
            CCHQAuthError(
                "Analysis pipeline failed: CommCare HQ rejected the access probe for domain "
                "'ccc-mbw-production'. User needs to re-authorize CommCare access at /labs/commcare/initiate/.",
                domain="ccc-mbw-production",
            )
        )
        assert self._run_with_hq_token(self._failing_with(refused))["code"] == "cchq_reconnect"

    def test_a_login_that_expired_is_told_to_reconnect(self):
        expired = (
            "CommCare OAuth not configured or expired. Please authorize CommCare access at /labs/commcare/initiate/"
        )
        assert self._run_with_hq_token(self._failing_with(expired))["code"] == "cchq_reconnect"

    def test_an_hq_outage_is_not_a_login_problem(self):
        """HQ's own 500 mid-walk (seen 2026-11-22..24) is a real failure: reconnecting would not fix it."""
        outage = "Server error '500 Internal Server Error' for url 'https://www.commcarehq.org/a/x/api/case/v2'"
        assert "code" not in self._run_with_hq_token(self._failing_with(outage))

    def test_a_crash_reaches_the_reader_and_never_the_worker(self):
        out, _ensure = self._run(raises=RuntimeError("Connect export timed out"))
        assert out == {"error": "Connect export timed out"}
        assert visit_warm_slot(5).outcome() == {"error": "Connect export timed out"}
        assert visit_warm_slot(5).state() is None

    def test_a_reader_polling_mid_fill_sees_the_current_stage(self):
        seen = []

        def walk(*args, on_stage, **kwargs):
            on_stage("Loading visit data: downloading visits.")
            seen.append(visit_warm_slot(5).state()["message"])
            return {"failed": [], "opportunities": []}

        wda = MagicMock()
        with (
            patch("connect_labs.workflow.data_access.WorkflowDataAccess", return_value=wda),
            patch.object(visit_cache, "ensure_visit_cache", walk),
        ):
            warm_visit_cache_in_background(
                "tok", definition_id=5, owner_opportunity_id=523, scope={"opportunity_id": 523}
            )
        assert seen == ["Loading visit data: downloading visits."]
