"""
Tests for security fixes: SSRF prevention, open redirect protection,
and authentication requirements.
"""

from unittest.mock import MagicMock, patch

import pytest
from django.test import RequestFactory

from connect_labs.solicitations.views import _fetch_url_content, validate_url_safe
from connect_labs.users.models import User


class TestSSRFProtection:
    """Test that _fetch_url_content blocks requests to internal/private addresses."""

    BLOCKED_URLS = [
        "http://169.254.169.254/latest/meta-data/",
        "http://localhost:8080/admin",
        "http://127.0.0.1/secret",
        "http://10.0.0.1/internal",
        "http://172.16.0.1/private",
        "http://192.168.1.1/router",
        "http://[::1]/ipv6-loopback",
    ]

    BLOCKED_MESSAGE = "[Blocked: URL points to internal/private address]"

    @pytest.mark.parametrize("url", BLOCKED_URLS)
    def test_validate_url_safe_blocks_internal(self, url):
        """validate_url_safe returns a blocked message for internal addresses."""
        result = validate_url_safe(url)
        assert result == self.BLOCKED_MESSAGE

    @pytest.mark.parametrize(
        "url",
        [
            "http://169.254.169.254/latest/meta-data/",
            "http://localhost:8080/admin",
            "http://127.0.0.1/secret",
            "http://10.0.0.1/internal",
        ],
    )
    def test_fetch_url_content_blocks_internal(self, url):
        """_fetch_url_content returns blocked message without making HTTP requests."""
        with patch("connect_labs.solicitations.views.validate_url_safe", wraps=validate_url_safe):
            result = _fetch_url_content(url)
        assert result == self.BLOCKED_MESSAGE

    def test_fetch_url_content_allows_public_url(self):
        """A valid public URL is fetched (the one hop is stubbed)."""
        get = MagicMock(return_value=(200, {"Content-Type": "text/html"}, b"<html><body>Hello world</body></html>"))
        with patch("connect_labs.solicitations.views.validate_url_safe", return_value=None):
            result = _fetch_url_content("https://example.com/page", get=get)

        get.assert_called_once_with("https://example.com/page")
        assert "Hello world" in result

    def test_fetch_url_content_revalidates_redirect_target(self):
        """A public URL that redirects to an internal address must be blocked:
        the redirect target is re-validated, not blindly followed (SSRF via
        redirect bypass)."""
        get = MagicMock(return_value=(302, {"Location": "http://169.254.169.254/latest/meta-data/"}, b""))
        public = [(2, 1, 6, "", ("93.184.216.34", 443))]
        with patch("socket.getaddrinfo", return_value=public):
            result = _fetch_url_content("https://example.com/page", get=get)

        assert result == self.BLOCKED_MESSAGE
        get.assert_called_once()

    @pytest.mark.parametrize("address", ["100.64.0.1", "100.127.255.254"])
    def test_validate_url_safe_blocks_carrier_grade_nat(self, address):
        """100.64.0.0/10 is neither private nor public; it is not somewhere labs fetches."""
        with patch("socket.getaddrinfo", return_value=[(2, 1, 6, "", (address, 80))]):
            assert validate_url_safe("https://cgnat.example.com/") == self.BLOCKED_MESSAGE
        assert validate_url_safe(f"http://{address}/") == self.BLOCKED_MESSAGE

    def test_the_fetch_connects_to_the_address_that_was_checked(self):
        """The name is resolved ONCE; the connection goes to that address with the name
        kept for Host and TLS, so a second (rebound) answer is never used."""
        from connect_labs.solicitations.views import _pinned_get

        answers = iter(
            [
                [(2, 1, 6, "", ("93.184.216.34", 443))],
                [(2, 1, 6, "", ("169.254.169.254", 443))],  # the rebinding answer
            ]
        )
        response = MagicMock(status=200, headers={"Content-Type": "text/html"})
        response.read.return_value = b"<p>ok</p>"
        with (
            patch("socket.getaddrinfo", side_effect=lambda *a, **k: next(answers)),
            patch("urllib3.HTTPSConnectionPool") as pool_cls,
        ):
            pool_cls.return_value.urlopen.return_value = response
            status, _headers, body = _pinned_get("https://rebind.example.com/page?q=1")

        assert (status, body) == (200, b"<p>ok</p>")
        args, kwargs = pool_cls.call_args
        assert args[0] == "93.184.216.34"
        assert kwargs["server_hostname"] == kwargs["assert_hostname"] == "rebind.example.com"
        _, open_kwargs = pool_cls.return_value.urlopen.call_args
        assert open_kwargs["headers"]["Host"] == "rebind.example.com"
        assert open_kwargs["redirect"] is False

    def test_validate_url_safe_allows_public(self):
        """A public hostname resolving to a public IP should return None (safe)."""
        # Mock DNS resolution to return a public IP
        fake_addrinfo = [(2, 1, 6, "", ("93.184.216.34", 80))]
        with patch("socket.getaddrinfo", return_value=fake_addrinfo):
            result = validate_url_safe("https://example.com/page")
        assert result is None

    def test_validate_url_safe_blocks_dns_rebinding(self):
        """A hostname that resolves to a private IP should be blocked (DNS rebinding)."""
        fake_addrinfo = [(2, 1, 6, "", ("10.0.0.5", 80))]
        with patch("socket.getaddrinfo", return_value=fake_addrinfo):
            result = validate_url_safe("https://evil-rebind.example.com/")
        assert result == self.BLOCKED_MESSAGE


@pytest.mark.django_db
class TestOpenRedirectProtection:
    """Test that the OAuth callback does not redirect to external URLs."""

    def test_callback_blocks_external_redirect(self):
        """When oauth_next contains an external URL, redirect should go to /labs/overview/."""
        factory = RequestFactory()
        request = factory.get("/labs/callback/", {"state": "test-state", "code": "test-code"})

        # Set up session data
        request.session = {
            "oauth_state": "test-state",
            "oauth_code_verifier": "test-verifier",
            "oauth_next": "https://evil.example.com/steal",
        }

        # Mock the token exchange and introspection to succeed
        mock_token_response = MagicMock()
        mock_token_response.json.return_value = {
            "access_token": "fake-token",
            "refresh_token": "fake-refresh",
            "expires_in": 3600,
        }
        mock_token_response.raise_for_status = MagicMock()

        mock_profile = {
            "id": 1,
            "username": "testuser",
            "email": "test@example.com",
            "first_name": "Test",
            "last_name": "User",
        }

        with (
            patch("httpx.post", return_value=mock_token_response),
            patch(
                "connect_labs.labs.integrations.connect.oauth_views.introspect_token",
                return_value=mock_profile,
            ),
            patch(
                "connect_labs.labs.integrations.connect.oauth_views.fetch_user_organization_data",
                return_value={"organizations": [], "programs": [], "opportunities": [], "user": {}},
            ),
            patch("connect_labs.labs.integrations.connect.oauth_views.login"),
            patch("connect_labs.labs.integrations.connect.oauth_views.messages"),
        ):
            from connect_labs.labs.integrations.connect.oauth_views import labs_oauth_callback

            response = labs_oauth_callback(request)

        # Should redirect to safe default, not the evil URL
        assert response.status_code == 302
        assert response.url != "https://evil.example.com/steal"
        assert response.url == "/labs/overview/"

    def test_callback_allows_internal_redirect(self):
        """When oauth_next contains a safe internal path, it should be used."""
        factory = RequestFactory()
        request = factory.get("/labs/callback/", {"state": "test-state", "code": "test-code"})

        request.session = {
            "oauth_state": "test-state",
            "oauth_code_verifier": "test-verifier",
            "oauth_next": "/audit/",
        }

        mock_token_response = MagicMock()
        mock_token_response.json.return_value = {
            "access_token": "fake-token",
            "refresh_token": "fake-refresh",
            "expires_in": 3600,
        }
        mock_token_response.raise_for_status = MagicMock()

        mock_profile = {
            "id": 1,
            "username": "testuser_internal",
            "email": "test@example.com",
            "first_name": "Test",
            "last_name": "User",
        }

        with (
            patch("httpx.post", return_value=mock_token_response),
            patch(
                "connect_labs.labs.integrations.connect.oauth_views.introspect_token",
                return_value=mock_profile,
            ),
            patch(
                "connect_labs.labs.integrations.connect.oauth_views.fetch_user_organization_data",
                return_value={"organizations": [], "programs": [], "opportunities": [], "user": {}},
            ),
            patch("connect_labs.labs.integrations.connect.oauth_views.login"),
            patch("connect_labs.labs.integrations.connect.oauth_views.messages"),
        ):
            from connect_labs.labs.integrations.connect.oauth_views import labs_oauth_callback

            response = labs_oauth_callback(request)

        assert response.status_code == 302
        assert response.url == "/audit/"


@pytest.mark.django_db
class TestClearContextAuth:
    """Test that the clear_context view requires authentication."""

    def test_unauthenticated_post_redirects_to_login(self, client):
        """An unauthenticated POST to clear-context should redirect to login."""
        response = client.post("/labs/clear-context/")
        assert response.status_code == 302
        assert "/labs/login/" in response.url

    def test_authenticated_post_succeeds(self, client):
        """An authenticated POST to clear-context should not return 302 to login."""
        User.objects.create_user(username="authuser", password="testpass123")
        client.login(username="authuser", password="testpass123")

        # Need a session with labs context for clear_context to process
        session = client.session
        session["labs_context"] = {"opportunity_id": 123}
        session.save()

        response = client.post("/labs/clear-context/")
        # Should redirect back to referrer or overview, not to login
        assert response.status_code == 302
        assert "/labs/login/" not in response.url
