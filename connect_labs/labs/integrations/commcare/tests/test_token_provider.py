"""A headless CommCare HQ client given a token PROVIDER outlives the token it started with.

HQ access tokens last 15 minutes and a walk of a large project's forms can cross that line.
"""

from unittest.mock import patch

import httpx
import pytest

from connect_labs.labs.integrations.commcare.api_client import CCHQAuthError, CCHQHeadlessError, CommCareDataAccess

LAST_PAGE = 3


def _hq(valid):
    """HQ with three pages of forms, refusing any token but the one in `valid` for that page."""
    asked = []

    def get(url, params=None, headers=None, timeout=None, **kwargs):
        page = int(url.partition("offset=")[2] or 1)
        token = headers["Authorization"].removeprefix("Bearer ")
        asked.append((page, token))
        request = httpx.Request("GET", url)
        if token != valid[page]:
            return httpx.Response(401, request=request)
        body = {
            "meta": {"next": f"?offset={page + 1}" if page < LAST_PAGE else None},
            "objects": [{"id": f"form-{page}"}],
        }
        return httpx.Response(200, json=body, request=request)

    return get, asked


def _walk(client, get):
    with patch("connect_labs.labs.integrations.commcare.api_client.httpx.get", get):
        return [f["id"] for f in client.iter_forms(xmlns="x", raise_on_http_error=True)]


def test_tokens_that_expire_mid_walk_are_replaced_and_no_form_is_lost():
    tokens = iter(["old", "new", "newer"])
    client = CommCareDataAccess(None, "dom", cchq_access_token=lambda: next(tokens))
    get, asked = _hq({1: "old", 2: "new", 3: "newer"})

    assert _walk(client, get) == ["form-1", "form-2", "form-3"]
    assert asked == [(1, "old"), (2, "old"), (2, "new"), (3, "new"), (3, "newer")]


def test_a_provider_with_nothing_newer_is_an_auth_error():
    client = CommCareDataAccess(None, "dom", cchq_access_token=lambda: "old")
    get, asked = _hq({1: "old", 2: "new"})

    with pytest.raises(CCHQAuthError):
        _walk(client, get)
    assert asked == [(1, "old"), (2, "old")]


def test_a_plain_token_is_still_used_as_it_is():
    client = CommCareDataAccess(None, "dom", cchq_access_token="old")
    get, _asked = _hq({1: "old", 2: "new"})

    with pytest.raises(CCHQAuthError):
        _walk(client, get)


def _raises():
    raise RuntimeError("redis away")


@pytest.mark.parametrize("provider", [lambda: None, _raises], ids=["no login", "it failed"])
def test_a_provider_with_no_token_reads_as_no_login(provider):
    with pytest.raises(CCHQHeadlessError):
        CommCareDataAccess(None, "dom", cchq_access_token=provider).check_token_valid()


def test_the_access_probe_renews_a_login_that_expired_before_it():
    """The daily FLW reports probe HQ after a visit download that can outlast the login they started with."""
    client = CommCareDataAccess(None, "dom", cchq_access_token=iter(["old", "new"]).__next__)
    get, asked = _hq({1: "new"})

    with patch("connect_labs.labs.integrations.commcare.api_client.httpx.get", get):
        assert client.verify_hq_access() is True
    assert asked == [(1, "old"), (1, "new")]
