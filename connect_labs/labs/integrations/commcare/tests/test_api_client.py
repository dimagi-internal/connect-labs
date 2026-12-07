"""Tests for CommCareDataAccess.fetch_cases' auth-error handling.

These exist because fetch_cases silently swallowed 401/403 responses and
returned whatever cases had been accumulated so far (even an empty list) as
if the fetch had succeeded — the exact bug CCHQAuthError exists to prevent
(see its docstring: "V1/V2 used to silently return 0 forms when CCHQ
rejected the call, leaving users to wonder why their dashboards were
empty"). fetch_forms/iter_forms already had the retry-then-raise fix;
fetch_cases had been missed. Reproduced live: a program-owned Ward Progress
Tracker workflow showed 0 work areas for every opportunity, with no error
anywhere in the pipeline metadata, even immediately after re-authorizing
CommCare HQ and forcing a cache-bypassing refresh.
"""

from unittest.mock import MagicMock, patch

import httpx
import pytest
from django.utils import timezone

from connect_labs.labs.integrations.commcare.api_client import CCHQAuthError, CommCareDataAccess, is_cchq_oauth_active


def _fake_request():
    request = MagicMock()
    request.session = {"commcare_oauth": {"access_token": "initial-token"}}
    return request


def _ok_response(cases, next_url=None):
    resp = MagicMock(spec=httpx.Response)
    resp.status_code = 200
    resp.raise_for_status.return_value = None
    resp.json.return_value = {"cases": cases, "next": next_url}
    return resp


def _auth_error_response(status_code):
    resp = MagicMock(spec=httpx.Response)
    resp.status_code = status_code
    return resp


def _client():
    return CommCareDataAccess(_fake_request(), domain="connect-chc-ng-isodaf")


@pytest.fixture(autouse=True)
def _no_pauses(monkeypatch):
    """Page retries pause between tries; tests do not wait."""
    pauses = []
    monkeypatch.setattr("connect_labs.labs.integrations.commcare.api_client._pause", pauses.append)
    return pauses


def _server_error(status_code=500):
    resp = MagicMock(spec=httpx.Response)
    resp.status_code = status_code
    resp.raise_for_status.side_effect = httpx.HTTPStatusError(
        f"{status_code} error", request=MagicMock(), response=resp
    )
    return resp


class TestFetchCasesAuthHandling:
    def test_retries_once_after_401_then_succeeds(self):
        client = _client()
        responses = [_auth_error_response(401), _ok_response([{"case_id": "a"}])]

        with (
            patch("httpx.get", side_effect=responses),
            patch.object(client, "check_token_valid", return_value=True),
            patch.object(client, "_refresh_token", return_value=True) as mock_refresh,
        ):
            cases = client.fetch_cases(case_type="work-area")

        assert cases == [{"case_id": "a"}]
        mock_refresh.assert_called_once()

    def test_raises_cchqautherror_when_retry_also_fails(self):
        """The exact scenario that silently returned an empty list before this
        fix: token refresh either fails outright, or the retried request is
        STILL rejected. Either way the caller must see CCHQAuthError, never a
        quiet empty success."""
        client = _client()
        responses = [_auth_error_response(401), _auth_error_response(403)]

        with (
            patch("httpx.get", side_effect=responses),
            patch.object(client, "check_token_valid", return_value=True),
            patch.object(client, "_refresh_token", return_value=True),
        ):
            with pytest.raises(CCHQAuthError) as excinfo:
                client.fetch_cases(case_type="work-area")

        assert excinfo.value.status_code == 403
        assert excinfo.value.domain == "connect-chc-ng-isodaf"

    def test_raises_cchqautherror_when_refresh_itself_fails(self):
        client = _client()

        with (
            patch("httpx.get", return_value=_auth_error_response(401)),
            patch.object(client, "check_token_valid", return_value=True),
            patch.object(client, "_refresh_token", return_value=False) as mock_refresh,
        ):
            with pytest.raises(CCHQAuthError):
                client.fetch_cases(case_type="work-area")

        mock_refresh.assert_called_once()

    def test_does_not_retry_more_than_once(self):
        """A second consecutive 401 (even after a successful refresh) must
        raise, not loop forever or retry indefinitely."""
        client = _client()
        responses = [_auth_error_response(401), _auth_error_response(401)]

        with (
            patch("httpx.get", side_effect=responses),
            patch.object(client, "check_token_valid", return_value=True),
            patch.object(client, "_refresh_token", return_value=True) as mock_refresh,
        ):
            with pytest.raises(CCHQAuthError):
                client.fetch_cases(case_type="work-area")

        mock_refresh.assert_called_once()

    def test_non_auth_http_error_still_returns_partial_results(self):
        """Unchanged legacy behavior for non-auth failures (e.g. transient
        5xx) — only 401/403 gets the loud-failure treatment."""
        client = _client()
        first_page_ok = _ok_response([{"case_id": "a"}], next_url="https://x/next")
        second_page_error = MagicMock(spec=httpx.Response)
        second_page_error.status_code = 500
        second_page_error.raise_for_status.side_effect = httpx.HTTPStatusError(
            "500 error", request=MagicMock(), response=second_page_error
        )

        with (
            patch("httpx.get", side_effect=[first_page_ok, second_page_error, second_page_error, second_page_error]),
            patch.object(client, "check_token_valid", return_value=True),
            patch.object(client, "_validate_pagination_url", return_value=True),
        ):
            cases = client.fetch_cases(case_type="work-area")

        assert cases == [{"case_id": "a"}]

    def test_request_error_still_returns_partial_results(self):
        client = _client()

        with (
            patch("httpx.get", side_effect=httpx.ConnectError("connection refused")),
            patch.object(client, "check_token_valid", return_value=True),
        ):
            cases = client.fetch_cases(case_type="work-area")

        assert cases == []


class TestFetchCasesRaiseOnHttpError:
    """raise_on_http_error=True (used by the analysis-pipeline WA fetcher, NOT
    the campaign tool's worker roster) turns a silent partial/empty result
    into a real exception — the diagnostic needed when a non-auth HTTP error
    (not 401/403, so not caught by the auth-retry path above) is what's
    actually producing "0 work areas" with no visible error anywhere."""

    def test_non_auth_http_error_raises_when_opted_in(self):
        client = _client()
        error_response = MagicMock(spec=httpx.Response)
        error_response.status_code = 404
        error_response.raise_for_status.side_effect = httpx.HTTPStatusError(
            "404 Not Found", request=MagicMock(), response=error_response
        )

        with (
            patch("httpx.get", return_value=error_response),
            patch.object(client, "check_token_valid", return_value=True),
        ):
            with pytest.raises(httpx.HTTPStatusError):
                client.fetch_cases(case_type="work-area", raise_on_http_error=True)

    def test_request_error_raises_when_opted_in(self):
        client = _client()

        with (
            patch("httpx.get", side_effect=httpx.ConnectError("connection refused")),
            patch.object(client, "check_token_valid", return_value=True),
        ):
            with pytest.raises(httpx.ConnectError):
                client.fetch_cases(case_type="work-area", raise_on_http_error=True)

    def test_auth_error_still_raises_cchqautherror_when_opted_in(self):
        """raise_on_http_error doesn't change 401/403 handling — that path
        already raises CCHQAuthError regardless of this flag."""
        client = _client()

        with (
            patch("httpx.get", return_value=_auth_error_response(401)),
            patch.object(client, "check_token_valid", return_value=True),
            patch.object(client, "_refresh_token", return_value=False),
        ):
            with pytest.raises(CCHQAuthError):
                client.fetch_cases(case_type="work-area", raise_on_http_error=True)

    def test_success_unaffected_by_flag(self):
        client = _client()

        with (
            patch("httpx.get", return_value=_ok_response([{"case_id": "a"}])),
            patch.object(client, "check_token_valid", return_value=True),
        ):
            cases = client.fetch_cases(case_type="work-area", raise_on_http_error=True)

        assert cases == [{"case_id": "a"}]


class TestIsCchqOauthActive:
    """is_cchq_oauth_active() is the shared helper every "is CommCare HQ
    connected" badge/gate should call instead of re-implementing a raw,
    no-refresh expires_at check — see its docstring for the incident this
    fixes (a merely time-expired but refreshable token reported as
    disconnected, forcing a needless re-authorize)."""

    def test_active_when_not_expired(self):
        request = MagicMock()
        request.session = {"commcare_oauth": {"access_token": "tok", "expires_at": timezone.now().timestamp() + 3600}}
        assert is_cchq_oauth_active(request) is True

    def test_refreshes_and_reports_active_when_expired(self):
        request = MagicMock()
        request.session = {
            "commcare_oauth": {
                "access_token": "expired-tok",
                "refresh_token": "refresh-me",
                "expires_at": timezone.now().timestamp() - 10,
            }
        }
        with patch(
            "connect_labs.labs.integrations.commcare.api_client.CommCareDataAccess._refresh_token",
            return_value=True,
        ) as mock_refresh:
            assert is_cchq_oauth_active(request) is True
        mock_refresh.assert_called_once()

    def test_inactive_when_refresh_fails(self):
        request = MagicMock()
        request.session = {
            "commcare_oauth": {
                "access_token": "expired-tok",
                "refresh_token": "refresh-me",
                "expires_at": timezone.now().timestamp() - 10,
            }
        }
        with patch(
            "connect_labs.labs.integrations.commcare.api_client.CommCareDataAccess._refresh_token",
            return_value=False,
        ):
            assert is_cchq_oauth_active(request) is False

    def test_inactive_when_no_token_at_all(self):
        request = MagicMock()
        request.session = {}
        assert is_cchq_oauth_active(request) is False


def _forms_page(form_ids, next_url=None):
    resp = MagicMock(spec=httpx.Response)
    resp.status_code = 200
    resp.raise_for_status.return_value = None
    resp.json.return_value = {"objects": [{"id": fid} for fid in form_ids], "meta": {"next": next_url}}
    return resp


class TestFormPagingIsStable:
    """#1958. HQ's form list sorts newest-first by default and pages by offset, so
    a form submitted mid-walk shifts every row down one place and page k+1 opens
    with page k's last form. On a live domain that duplicate aborted whole
    45k-form cache writes (the unique key rejects a repeated visit_id) and
    re-walked HQ on every view. Ascending order makes new arrivals append instead;
    the walk also drops any id it has already yielded, as a safety net."""

    NEXT = "?limit=2&offset=2&order_by=received_on"

    @pytest.mark.parametrize("method", ["fetch_forms", "iter_forms"])
    def test_first_request_asks_hq_for_ascending_received_on(self, method):
        client = _client()
        with (
            patch("httpx.get", return_value=_forms_page(["a"])) as mock_get,
            patch.object(client, "check_token_valid", return_value=True),
        ):
            list(getattr(client, method)(xmlns="x"))

        assert mock_get.call_args_list[0].kwargs["params"]["order_by"] == "received_on"

    @pytest.mark.parametrize("method", ["fetch_forms", "iter_forms"])
    def test_a_form_repeated_across_a_page_boundary_is_yielded_once(self, method):
        """The exact shape a mid-walk submission produces: page 2 opens with the
        form that closed page 1."""
        client = _client()
        pages = [_forms_page(["a", "b"], next_url=self.NEXT), _forms_page(["b", "c"])]
        with (
            patch("httpx.get", side_effect=pages),
            patch.object(client, "check_token_valid", return_value=True),
        ):
            forms = list(getattr(client, method)(xmlns="x"))

        assert [f["id"] for f in forms] == ["a", "b", "c"]


class TestFetchFormsRaiseOnHttpError:
    """raise_on_http_error=True (used by cchq_fetcher.py for every cchq_forms
    pipeline) turns a silent partial/empty result into a real exception --
    same fix as TestFetchCasesRaiseOnHttpError above, for forms. Without it,
    a non-auth HTTP error (a transient 5xx, a timeout) on page 2+ of a
    cold-cache walk was silently cached as a short-but-complete dataset, with
    nothing anywhere -- not the cache, not the pipeline result, not the
    render code -- able to tell "page 2 failed" from "there were only 2
    pages." Reproduced live on opp 765's MBW Visit Verification dashboard:
    a first-of-the-day cold-cache load landed on far fewer passed visits
    than the day before, with no error or warning anywhere on the page."""

    NEXT = "?limit=2&offset=2&order_by=received_on"

    @pytest.mark.parametrize("method", ["fetch_forms", "iter_forms"])
    def test_non_auth_http_error_still_returns_partial_results_by_default(self, method):
        """Unchanged legacy behavior when the caller doesn't opt in."""
        client = _client()
        second_page_error = MagicMock(spec=httpx.Response)
        second_page_error.status_code = 500
        second_page_error.raise_for_status.side_effect = httpx.HTTPStatusError(
            "500 error", request=MagicMock(), response=second_page_error
        )
        pages = [_forms_page(["a"], next_url=self.NEXT), second_page_error]

        with (
            patch("httpx.get", side_effect=pages),
            patch.object(client, "check_token_valid", return_value=True),
            patch.object(client, "_validate_pagination_url", return_value=True),
        ):
            forms = list(getattr(client, method)(xmlns="x"))

        assert [f["id"] for f in forms] == ["a"]

    @pytest.mark.parametrize("method", ["fetch_forms", "iter_forms"])
    def test_non_auth_http_error_raises_when_opted_in(self, method):
        client = _client()
        second_page_error = MagicMock(spec=httpx.Response)
        second_page_error.status_code = 500
        second_page_error.raise_for_status.side_effect = httpx.HTTPStatusError(
            "500 error", request=MagicMock(), response=second_page_error
        )
        pages = [_forms_page(["a"], next_url=self.NEXT), second_page_error]

        with (
            patch("httpx.get", side_effect=pages),
            patch.object(client, "check_token_valid", return_value=True),
            patch.object(client, "_validate_pagination_url", return_value=True),
        ):
            with pytest.raises(httpx.HTTPStatusError):
                list(getattr(client, method)(xmlns="x", raise_on_http_error=True))

    @pytest.mark.parametrize("method", ["fetch_forms", "iter_forms"])
    def test_request_error_raises_when_opted_in(self, method):
        client = _client()

        with (
            patch("httpx.get", side_effect=httpx.ConnectError("connection refused")),
            patch.object(client, "check_token_valid", return_value=True),
        ):
            with pytest.raises(httpx.ConnectError):
                list(getattr(client, method)(xmlns="x", raise_on_http_error=True))


class TestCaseDownloadSurvivesHqBlips:
    """MBW pipeline 26666 (197,816 'visit' cases, about 200 pages), 4 Dec 2026: one download failed on a
    case HQ returned twice, the next on one HQ 500. Either used to fail the whole download."""

    def test_a_server_error_on_one_page_is_tried_again(self, _no_pauses):
        client = _client()
        pages = [
            _ok_response([{"case_id": "a"}], next_url="https://x/next"),
            _server_error(500),
            _ok_response([{"case_id": "b"}]),
        ]
        with (
            patch("httpx.get", side_effect=pages),
            patch.object(client, "check_token_valid", return_value=True),
            patch.object(client, "_validate_pagination_url", return_value=True),
        ):
            cases = client.fetch_cases(case_type="visit", raise_on_http_error=True)
        assert [c["case_id"] for c in cases] == ["a", "b"]
        assert _no_pauses == [2]

    def test_a_network_error_on_one_page_is_tried_again(self, _no_pauses):
        client = _client()
        with (
            patch("httpx.get", side_effect=[httpx.ReadTimeout("slow"), _ok_response([{"case_id": "a"}])]),
            patch.object(client, "check_token_valid", return_value=True),
        ):
            cases = client.fetch_cases(case_type="visit", raise_on_http_error=True)
        assert cases == [{"case_id": "a"}]

    def test_a_page_that_keeps_failing_still_fails_after_three_tries(self, _no_pauses):
        client = _client()
        with (
            patch("httpx.get", side_effect=[_server_error(502)] * 3) as get,
            patch.object(client, "check_token_valid", return_value=True),
        ):
            with pytest.raises(httpx.HTTPStatusError):
                client.fetch_cases(case_type="visit", raise_on_http_error=True)
        assert get.call_count == 3 and _no_pauses == [2, 10]

    def test_a_client_error_is_not_tried_again(self, _no_pauses):
        client = _client()
        with (
            patch("httpx.get", side_effect=[_server_error(404)]) as get,
            patch.object(client, "check_token_valid", return_value=True),
        ):
            with pytest.raises(httpx.HTTPStatusError):
                client.fetch_cases(case_type="visit", raise_on_http_error=True)
        assert get.call_count == 1 and _no_pauses == []

    def test_a_case_returned_again_on_a_later_page_is_kept_once_as_its_newer_copy(self):
        client = _client()
        pages = [
            _ok_response([{"case_id": "a", "v": 1}, {"case_id": "b"}], next_url="https://x/next"),
            _ok_response([{"case_id": "c"}, {"case_id": "a", "v": 2}]),
        ]
        with (
            patch("httpx.get", side_effect=pages),
            patch.object(client, "check_token_valid", return_value=True),
            patch.object(client, "_validate_pagination_url", return_value=True),
        ):
            cases = client.fetch_cases(case_type="visit", raise_on_http_error=True)
        assert cases == [{"case_id": "a", "v": 2}, {"case_id": "b"}, {"case_id": "c"}]
