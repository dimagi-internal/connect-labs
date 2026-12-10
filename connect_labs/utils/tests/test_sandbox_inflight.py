"""The per-user cap on sandboxed render code's requests in flight (#2769)."""

from types import SimpleNamespace

import pytest
from django.core.cache import cache
from django.http import HttpResponse
from django.test import RequestFactory, override_settings

from connect_labs.utils.sandbox_inflight import KEY_PREFIX, SandboxInFlightLimitMiddleware

pytestmark = pytest.mark.django_db(databases=[])


@pytest.fixture(autouse=True)
def _clear_cache():
    cache.clear()
    yield
    cache.clear()


def _user(pk=7):
    return SimpleNamespace(pk=pk, is_authenticated=True)


def _request(user=None, sandbox=True):
    kwargs = {"HTTP_X_LABS_SANDBOX_FOR": "31353"} if sandbox else {}
    req = RequestFactory().get("/labs/workflow/api/run/29800/", **kwargs)
    req.user = user if user is not None else _user()
    return req


def _nested(depth, user, results, sandbox=True):
    """``depth`` requests from ``user`` in flight at once: each view starts the next."""

    def view(request):
        if len(results) < depth - 1:
            results.append(middleware(_request(user, sandbox)).status_code)
        return HttpResponse("ok")

    middleware = SandboxInFlightLimitMiddleware(view)
    return middleware


@override_settings(LABS_SANDBOX_USER_IN_FLIGHT=3)
def test_refuses_beyond_the_cap_while_others_are_in_flight():
    results = []
    middleware = _nested(5, _user(), results)
    outer = middleware(_request()).status_code
    # Requests 1-3 are in flight together; the 4th is refused. Inner results land first.
    assert outer == 200
    assert results == [429, 200, 200]
    assert cache.get(f"{KEY_PREFIX}:7") == 0  # every slot given back


@override_settings(LABS_SANDBOX_USER_IN_FLIGHT=3)
def test_refusal_is_a_429_with_retry_after():
    cache.set(f"{KEY_PREFIX}:7", 3, 300)
    response = SandboxInFlightLimitMiddleware(lambda r: HttpResponse("ok"))(_request())
    assert response.status_code == 429
    assert response["Retry-After"] == "2"
    assert cache.get(f"{KEY_PREFIX}:7") == 3  # the refused request took nothing


@override_settings(LABS_SANDBOX_USER_IN_FLIGHT=3)
def test_sequential_requests_never_trip_it():
    middleware = SandboxInFlightLimitMiddleware(lambda r: HttpResponse("ok"))
    assert [middleware(_request()).status_code for _ in range(10)] == [200] * 10


@override_settings(LABS_SANDBOX_USER_IN_FLIGHT=3)
def test_counts_per_user():
    cache.set(f"{KEY_PREFIX}:7", 3, 300)
    response = SandboxInFlightLimitMiddleware(lambda r: HttpResponse("ok"))(_request(_user(pk=8)))
    assert response.status_code == 200


@override_settings(LABS_SANDBOX_USER_IN_FLIGHT=3)
def test_requests_without_the_sandbox_header_are_not_counted():
    cache.set(f"{KEY_PREFIX}:7", 3, 300)
    response = SandboxInFlightLimitMiddleware(lambda r: HttpResponse("ok"))(_request(sandbox=False))
    assert response.status_code == 200
    assert cache.get(f"{KEY_PREFIX}:7") == 3


@override_settings(LABS_SANDBOX_USER_IN_FLIGHT=3)
def test_anonymous_requests_pass_uncounted():
    anon = SimpleNamespace(pk=None, is_authenticated=False)
    response = SandboxInFlightLimitMiddleware(lambda r: HttpResponse("ok"))(_request(anon))
    assert response.status_code == 200


@override_settings(LABS_SANDBOX_USER_IN_FLIGHT=0)
def test_zero_turns_it_off():
    cache.set(f"{KEY_PREFIX}:7", 99, 300)
    response = SandboxInFlightLimitMiddleware(lambda r: HttpResponse("ok"))(_request())
    assert response.status_code == 200


@override_settings(LABS_SANDBOX_USER_IN_FLIGHT=3)
def test_view_error_still_gives_the_slot_back():
    def boom(request):
        raise RuntimeError("view failed")

    with pytest.raises(RuntimeError):
        SandboxInFlightLimitMiddleware(boom)(_request())
    assert cache.get(f"{KEY_PREFIX}:7") == 0


@override_settings(LABS_SANDBOX_USER_IN_FLIGHT=3)
def test_cache_failure_fails_open(monkeypatch):
    def broken(*a, **k):
        raise ConnectionError("redis down")

    monkeypatch.setattr(cache, "add", broken)
    response = SandboxInFlightLimitMiddleware(lambda r: HttpResponse("ok"))(_request())
    assert response.status_code == 200


def test_default_equals_one_frames_budget():
    """A single frame (RATE.workflow.inFlight) must never reach the per-user cap."""
    import re
    from pathlib import Path

    from django.conf import settings

    protocol = Path(settings.BASE_DIR) / "components/workflow/sandbox/protocol.ts"
    frame_budget = int(re.search(r"workflow:\s*\{[^}]*inFlight:\s*(\d+)", protocol.read_text()).group(1))
    assert settings.LABS_SANDBOX_USER_IN_FLIGHT >= frame_budget


def test_installed_after_auth():
    from django.conf import settings

    mw = list(settings.MIDDLEWARE)
    assert mw.index("connect_labs.utils.sandbox_inflight.SandboxInFlightLimitMiddleware") > mw.index(
        "django.contrib.auth.middleware.AuthenticationMiddleware"
    )
