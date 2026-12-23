"""Formplayer asleep: who wakes it, who leaves it asleep, and what a person is told (`engine_power`)."""

from datetime import timedelta

import httpx
import pytest
from canopy_sdk.ondemand import OnDemandError
from celery.exceptions import Retry
from django.utils import timezone

from connect_labs.connect_web import api, engine_power, formplayer, journey, service, tasks
from connect_labs.connect_web.errors import ENGINE_STARTING, FormplayerError
from connect_labs.connect_web.models import JourneyCheck

from . import fakes
from .test_formplayer import _fp


class Waker:
    """Formplayer's waker, asleep until woken; `broken` makes every call to it fail."""

    def __init__(self, ready=False, usual_s=70):
        self.ready, self.usual_s, self.broken, self.calls = ready, usual_s, False, []

    def _answer(self, *call):
        self.calls.append(call)
        if self.broken:
            raise OnDemandError("no answer")
        return {"state": "awake" if self.ready else "starting", "ready": self.ready, "usual_s": self.usual_s}

    def wake(self, by):
        return self._answer("wake")

    def status(self):
        return self._answer("status")

    def hold(self, by, minutes):
        return self._answer("hold")

    def release(self, by):
        return self._answer("release")

    def wait_until_ready(self, timeout):
        self.ready = True
        return self._answer("wait")


@pytest.fixture
def waker(monkeypatch):
    fake = Waker()
    monkeypatch.setattr(engine_power, "_waker", lambda: fake)
    return fake


@pytest.fixture
def unreachable(servers, monkeypatch):
    """Formplayer's address has nothing behind it, as when its service runs no task."""

    def refuse(request):
        raise httpx.ConnectError("Name or service not known", request=request)

    monkeypatch.setattr(servers.formplayer, "handle", refuse)


def _failure():
    with pytest.raises(FormplayerError) as caught:
        formplayer.navigate(_fp(), [])
    return caught.value


def test_a_call_that_finds_it_asleep_wakes_it_and_says_how_long(waker, unreachable):
    exc = _failure()
    assert exc.error_code == ENGINE_STARTING and waker.calls == [("wake",)]
    assert exc.user_message == "Forms are starting. This usually takes about a minute."
    assert api._status_for(exc) == (503, True)


def test_running_but_unreachable_is_still_a_failure(waker, unreachable):
    waker.ready = True
    assert _failure().error_code != ENGINE_STARTING


def test_a_waker_that_does_not_answer_is_a_failure_not_a_promise(waker, unreachable):
    waker.broken = True
    assert _failure().error_code != ENGINE_STARTING


def test_a_request_that_was_sent_is_never_sent_twice(waker, servers, monkeypatch):
    def cut_off(request):
        raise httpx.ReadError("closed", request=request)

    monkeypatch.setattr(servers.formplayer, "handle", cut_off)
    assert _failure().error_code != ENGINE_STARTING and waker.calls == []


def test_without_a_waker_nothing_changes(unreachable, settings):
    settings.CONNECT_WEB_FORMPLAYER_WAKER = ""
    assert _failure().error_code == "" and engine_power.is_awake()


@pytest.mark.parametrize("seconds, said", [(5, "about a minute"), (70, "about a minute"), (150, "about 2 minutes")])
def test_the_wait_in_words(seconds, said):
    assert engine_power.about(seconds) == said


def test_keeping_the_cache_warm_never_wakes_it(waker, servers, monkeypatch):
    freed = []
    monkeypatch.setattr("connect_labs.connect_web.cache.unclaim_warm", lambda *a: freed.append(a))
    assert tasks.warm_seen_apps() == 0
    assert tasks.warm_app_task(fakes.HQ, "nets-learn", "b1") == "asleep"
    assert freed  # so the build is asked for again once it is awake
    assert servers.formplayer.requests == [] and ("wake",) not in waker.calls


@pytest.mark.django_db
def test_a_checkout_wakes_it_and_comes_back_to_warm_the_worker(waker, unreachable, staff, pool_worker):
    session = service.check_out(staff, pool_worker)
    with pytest.raises(Retry):
        tasks.warm_player_task.apply(args=[session.pk], throw=True)
    assert ("wake",) in waker.calls


@pytest.mark.django_db
@pytest.mark.parametrize(
    "hours, status, ready, runs",
    [
        (6, "ok", False, False),
        (6, "ok", True, True),  # already awake: every six hours, as always
        (24, "ok", False, True),  # once a day it is woken, which proves that it wakes
        (6, "skipped", False, True),
    ],
)
def test_the_journey_check_wakes_it_once_a_day(waker, monkeypatch, hours, status, ready, runs):
    JourneyCheck.objects.create(status=status, started_at=timezone.now() - timedelta(hours=hours))
    waker.ready = ready
    monkeypatch.setattr(journey, "run", lambda: journey.JourneyResult(status="ok"))
    assert tasks.journey_check() == ("ok" if runs else "asleep")
    assert (("hold",) in waker.calls) is runs and (("release",) in waker.calls) is runs
