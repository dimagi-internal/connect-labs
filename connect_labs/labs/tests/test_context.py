"""
Tests for labs context management.
"""

from unittest.mock import patch

import pytest
from django.test import RequestFactory

from connect_labs.labs.context import (
    LabsContextMiddleware,
    add_context_to_url,
    extract_context_from_url,
    get_context_url_params,
    try_auto_select_context,
    validate_context_access,
)
from connect_labs.users.models import User


@pytest.mark.django_db
class TestContextExtraction:
    """Test context extraction from URLs and sessions."""

    def test_extract_context_from_url(self):
        """Test extracting context parameters from URL."""
        factory = RequestFactory()
        request = factory.get("/tasks/?opportunity_id=123&program_id=456")

        context = extract_context_from_url(request)

        assert context["opportunity_id"] == 123
        assert context["program_id"] == 456

    def test_extract_context_from_url_with_org_slug(self):
        """Test extracting organization as string slug."""
        factory = RequestFactory()
        request = factory.get("/solicitations/?organization_id=dimagi")

        context = extract_context_from_url(request)

        assert context["organization_id"] == "dimagi"

    def test_add_context_to_url(self):
        """Test adding context parameters to a URL."""
        url = "/tasks/"
        context = {"opportunity_id": 123, "program_id": 456}

        result = add_context_to_url(url, context)

        assert "opportunity_id=123" in result
        assert "program_id=456" in result

    def test_get_context_url_params(self):
        """Test getting context as query string."""
        context = {"opportunity_id": 123, "program_id": 456}

        result = get_context_url_params(context)

        assert "opportunity_id=123" in result
        assert "program_id=456" in result


@pytest.mark.django_db
class TestContextValidation:
    """Test context access validation."""

    def test_validate_context_access_with_valid_opportunity(self):
        """Test validation succeeds with valid opportunity."""
        factory = RequestFactory()
        request = factory.get("/")

        # Create Django User and set up session with org data
        user = User.objects.create(username="testuser", email="test@example.com")
        request.user = user
        request.session = {
            "labs_oauth": {"organization_data": {"opportunities": [{"id": 123, "name": "Test Opportunity"}]}}
        }

        context = {"opportunity_id": 123}
        validated = validate_context_access(request, context)

        assert validated["opportunity_id"] == 123
        assert "opportunity" in validated
        assert validated["opportunity"]["name"] == "Test Opportunity"

    def test_validate_context_access_with_invalid_opportunity(self):
        """Test validation fails with invalid opportunity."""
        factory = RequestFactory()
        request = factory.get("/")

        user = User.objects.create(username="testuser2", email="test2@example.com")
        request.user = user
        request.session = {
            "labs_oauth": {"organization_data": {"opportunities": [{"id": 123, "name": "Test Opportunity"}]}}
        }

        context = {"opportunity_id": 999}
        validated = validate_context_access(request, context)

        # Unknown opportunity IDs are passed through for API-level validation
        # (handles managed opps not in cached OAuth data)
        assert validated["opportunity_id"] == 999
        assert "opportunity" not in validated

    def test_validate_context_access_passes_through_with_empty_org_data(self):
        """opportunity_id / program_id pass through even when cached OAuth org_data is empty.

        A session whose ``organization_data`` came back empty (e.g. the Connect
        org-list API flaked at login, stored as ``{}`` — see oauth_views.py) must
        still be able to apply an opportunity/program context from a deep link.
        Returning ``{}`` here would make LabsContextMiddleware treat the param as
        "no access" and strip it from the URL, defeating opportunity-scoped deep
        links (e.g. headless walkthrough renders). Downstream LabsRecord API calls
        enforce real access, so passthrough is safe.
        """
        factory = RequestFactory()
        request = factory.get("/")

        user = User.objects.create(username="testuser_empty", email="empty@example.com")
        request.user = user
        # organization_data stored empty — the API-failed-at-login case.
        request.session = {"labs_oauth": {"organization_data": {}}}

        context = {"opportunity_id": 2018, "program_id": 77}
        validated = validate_context_access(request, context)

        assert validated["opportunity_id"] == 2018
        assert validated["program_id"] == 77
        # No org/opportunity objects to resolve without cached data — IDs only.
        assert "opportunity" not in validated
        assert "program" not in validated


@pytest.mark.django_db
class TestAutoSelection:
    """Test auto-selection logic."""

    def test_auto_select_single_opportunity(self):
        """Test auto-selects when user has exactly one opportunity."""
        factory = RequestFactory()
        request = factory.get("/")

        org_data = {
            "opportunities": [{"id": 123, "name": "Only Opportunity"}],
            "programs": [],
            "organizations": [],
        }
        user = User.objects.create(username="testuser3", email="test3@example.com")
        request.user = user
        request.session = {"labs_oauth": {"organization_data": org_data}}

        result = try_auto_select_context(request)

        assert result is not None
        assert result["opportunity_id"] == 123

    def test_no_auto_select_multiple_opportunities(self):
        """Test doesn't auto-select when user has multiple opportunities."""
        factory = RequestFactory()
        request = factory.get("/")

        org_data = {
            "opportunities": [{"id": 123, "name": "Opportunity 1"}, {"id": 456, "name": "Opportunity 2"}],
            "programs": [],
            "organizations": [],
        }
        user = User.objects.create(username="testuser4", email="test4@example.com")
        request.user = user
        request.session = {"labs_oauth": {"organization_data": org_data}}

        result = try_auto_select_context(request)

        assert result is None

    def test_auto_select_single_program(self):
        """Test auto-selects program when user has exactly one program and no opportunities."""
        factory = RequestFactory()
        request = factory.get("/")

        org_data = {
            "opportunities": [],
            "programs": [{"id": 789, "name": "Only Program"}],
            "organizations": [],
        }
        user = User.objects.create(username="testuser5", email="test5@example.com")
        request.user = user
        request.session = {"labs_oauth": {"organization_data": org_data}}

        result = try_auto_select_context(request)

        assert result is not None
        assert result["program_id"] == 789


@pytest.mark.django_db
class TestContextRedirect:
    """The session->URL context redirect, and the sub-resources it must skip.

    These pin a COST, not just a behaviour: the property that regressed is
    "how many HTTP requests does one image tile take", and a test that only
    asserted the final context would have stayed green through the doubling.
    """

    def _request(self, path, user):
        factory = RequestFactory()
        request = factory.get(path)
        request.user = user
        request.session = {"labs_context": {"opportunity_id": 1488}}
        return request

    def _user(self, db):
        return User.objects.create_user(username="ctx-redirect", password="x")

    def test_page_path_still_redirects_to_carry_context(self, db):
        """A navigable page keeps the redirect — that is what makes its URL shareable."""
        request = self._request("/audit/16722/bulk/", self._user(db))
        response = LabsContextMiddleware(lambda r: None).process_request(request)

        assert response is not None, "a page under /audit/ must still be decorated"
        assert response.status_code == 302
        assert "opportunity_id=1488" in response["Location"]

    def test_image_subresource_is_not_redirected(self, db):
        """An image tile is fetched, never shared, and already names its opportunity.

        Redirecting it doubles the request count of the highest-volume endpoint
        on the site: 1,888 redirects to serve 1,839 images over three hours of
        real traffic (2026-08-25). One request in, one request out.
        """
        request = self._request("/audit/image/1488/7d2e7121-b191-46c8-bf55-231e75f83a0f/", self._user(db))
        response = LabsContextMiddleware(lambda r: None).process_request(request)

        assert response is None, "image tiles must be served, not redirected"

    def test_skipping_the_redirect_still_applies_session_context(self, db):
        """The context still lands — only the round trip is dropped.

        This is the half that makes the exemption safe, and the half a
        "does it redirect?" test cannot see.
        """
        request = self._request("/audit/image/1488/7d2e7121-b191-46c8-bf55-231e75f83a0f/", self._user(db))
        LabsContextMiddleware(lambda r: None).process_request(request)

        assert getattr(request, "labs_context", None) is not None

    def test_cross_scope_usage_pages_are_not_decorated(self, db):
        """Labs Usage looks across every scope and names its own in the path; a
        ``?opportunity_id=`` it then ignored made its URL claim a scope it was
        not showing."""
        user = self._user(db)
        for path in ("/labs/admin/usage/", "/labs/admin/usage/org/acme/"):
            request = self._request(path, user)
            assert LabsContextMiddleware(lambda r: None).process_request(request) is None, path

    def test_the_rest_of_labs_admin_still_carries_context(self, db):
        request = self._request("/labs/admin/records/", self._user(db))
        response = LabsContextMiddleware(lambda r: None).process_request(request)

        assert response is not None and "opportunity_id=1488" in response["Location"]


class TestTheSandboxShellHasNoContext:
    """A sandboxed frame can navigate itself to the shell with any query: that must not
    move the viewer's labs context (workflow/sandbox.py)."""

    def test_the_shell_and_static_files_never_save_a_context(self, db):
        user = User.objects.create_user(username="ctx-shell", password="x")
        for path in ("/labs/sandbox/render/?opportunity_id=99", "/static/x.js?opportunity_id=99"):
            request = RequestFactory().get(path)
            request.user = user
            request.session = {"labs_context": {"opportunity_id": 1488}}
            with patch("connect_labs.labs.context.validate_context_access") as validate:
                response = LabsContextMiddleware(lambda r: None).process_request(request)
            assert response is None and request.labs_context == {}
            assert request.session["labs_context"] == {"opportunity_id": 1488}
            validate.assert_not_called()


class TestSupplyContext:
    """Supply is scoped by programme alone; its links and its context must say which.

    The bug: any page naming only an opportunity replaced the session's context
    whole, so it held no programme, and a pinned supply tab clicked next looked
    for its workflow in no programme and 404'd.
    """

    PROGRAM, OPP = 4401, 4402

    def _request(self, path, user, session_context=None):
        request = RequestFactory().get(path)
        request.user = user
        request.session = {
            "labs_oauth": {
                "organization_data": {
                    "programs": [{"id": self.PROGRAM, "name": "P"}],
                    "opportunities": [{"id": self.OPP, "name": "O", "program": self.PROGRAM}],
                }
            },
            "labs_context": session_context or {},
        }
        return request

    def _user(self, db):
        return User.objects.create_user(username="ctx-supply", password="x")

    def test_a_supply_url_naming_only_an_opportunity_reads_that_opportunitys_programme(self, db):
        request = self._request(f"/supply/views/stock-review/?opportunity_id={self.OPP}", self._user(db))

        assert LabsContextMiddleware(lambda r: None).process_request(request) is None
        assert request.labs_context["program_id"] == self.PROGRAM
        assert request.labs_context["opportunity_id"] == self.OPP

    def test_the_programme_comes_from_pulse_when_the_opportunity_is_not_cached(self, db):
        from connect_labs.pulse.models import PulseOpportunity

        PulseOpportunity.objects.create(opportunity_id=4499, program_id=self.PROGRAM)
        request = self._request("/supply/stock/?opportunity_id=4499", self._user(db))

        LabsContextMiddleware(lambda r: None).process_request(request)

        assert request.labs_context["program_id"] == self.PROGRAM

    def test_an_opportunity_page_outside_supply_gains_no_programme(self, db):
        """The LabsRecord API AND-filters every scope it is given: a programme added to an
        opportunity page's context would hide that opportunity's own records."""
        request = self._request(f"/labs/workflow/?opportunity_id={self.OPP}", self._user(db))

        LabsContextMiddleware(lambda r: None).process_request(request)

        assert "program_id" not in request.labs_context

    def test_a_bare_supply_url_redirects_to_carry_the_sessions_context(self, db):
        request = self._request(
            "/supply/views/stock-review/", self._user(db), session_context={"program_id": self.PROGRAM}
        )

        response = LabsContextMiddleware(lambda r: None).process_request(request)

        assert response.status_code == 302 and f"program_id={self.PROGRAM}" in response["Location"]

    def test_supplys_operation_endpoint_is_not_redirected(self, db):
        request = self._request("/supply/api/stock_on_hand/", self._user(db), {"program_id": self.PROGRAM})

        assert LabsContextMiddleware(lambda r: None).process_request(request) is None
        assert request.labs_context["program_id"] == self.PROGRAM


@pytest.mark.django_db
class TestStaleOrgTreeIsRefetchedBeforeDenying:
    """A context miss re-asks Connect once before the answer stands.

    The session keeps the org tree it fetched at login, and nothing refreshed it
    while it was merely stale -- so a membership granted after login, or a login
    whose org call flaked and stored ``{}``, left every scoped deep link failing
    until the person signed out and back in. Found live 2026-11-19.
    """

    FRESH = {"opportunities": [{"id": 10034, "name": "Jakusko Chlorine Dispenser (Synthetic)"}]}

    def _request(self, username, org_data=None, token="tok"):
        request = RequestFactory().get("/labs/workflow/4874/run/")
        request.user = User.objects.create(username=username, email=f"{username}@dimagi.com")
        request.session = {"labs_oauth": {"access_token": token, "organization_data": org_data or {}}}
        return request

    def test_a_denied_scope_is_retried_against_a_freshly_fetched_tree(self):
        request = self._request("stale_user")

        with (
            patch(
                "connect_labs.labs.synthetic.access.labs_only_scope_denied_reason",
                return_value="not yours",
            ),
            patch(
                "connect_labs.labs.integrations.connect.oauth.fetch_user_organization_data",
                return_value=self.FRESH,
            ) as fetch,
        ):
            validated = validate_context_access(request, {"opportunity_id": 10034})

        assert fetch.call_count == 1
        # The refusal came from a tree that predated the access; the fresh one has it.
        assert validated["opportunity_id"] == 10034
        assert validated["opportunity"]["name"].startswith("Jakusko")

    def test_a_scope_that_resolves_never_costs_a_fetch(self):
        request = self._request("fresh_user", org_data=self.FRESH)

        with patch("connect_labs.labs.integrations.connect.oauth.fetch_user_organization_data") as fetch:
            validated = validate_context_access(request, {"opportunity_id": 10034})

        assert fetch.call_count == 0
        assert validated["opportunity_id"] == 10034

    def test_passthrough_ids_do_not_trigger_a_fetch(self):
        """A real opp absent from the cache already works; it must not re-ask Connect."""
        request = self._request("passthrough_user")

        with patch("connect_labs.labs.integrations.connect.oauth.fetch_user_organization_data") as fetch:
            validated = validate_context_access(request, {"opportunity_id": 2384})

        assert fetch.call_count == 0
        assert validated["opportunity_id"] == 2384

    def test_connect_being_unreachable_leaves_the_original_answer(self):
        request = self._request("unreachable_user")

        with (
            patch(
                "connect_labs.labs.synthetic.access.labs_only_scope_denied_reason",
                return_value="not yours",
            ),
            patch(
                "connect_labs.labs.integrations.connect.oauth.fetch_user_organization_data",
                side_effect=OSError("connect is down"),
            ),
        ):
            validated = validate_context_access(request, {"opportunity_id": 10034})

        assert "opportunity_id" not in validated

    def test_the_refetch_happens_at_most_once_per_request(self):
        request = self._request("once_user")

        with (
            patch(
                "connect_labs.labs.synthetic.access.labs_only_scope_denied_reason",
                return_value="not yours",
            ),
            patch(
                "connect_labs.labs.integrations.connect.oauth.fetch_user_organization_data",
                return_value={},
            ) as fetch,
        ):
            validate_context_access(request, {"opportunity_id": 10034})
            validate_context_access(request, {"opportunity_id": 10034})

        assert fetch.call_count == 1


@pytest.mark.django_db
class TestARefusedLinkIsRemembered:
    """The page a refused deep link lands on must be able to name what was asked for."""

    def test_the_middleware_remembers_then_forgets_the_refused_scope(self):
        from connect_labs.labs.context import denied_context

        request = RequestFactory().get("/labs/workflow/4874/run/?opportunity_id=10034")
        request.user = User.objects.create(username="refused_user", email="refused@dimagi.com")
        request.session = {"labs_oauth": {"organization_data": {}}}

        with patch("connect_labs.labs.context.validate_context_access", return_value={}):
            LabsContextMiddleware(lambda r: None).process_request(request)
        assert denied_context(request) == {"opportunity_id": 10034}

        # Said on the page the link was for, and on no other.
        path, request.path = request.path, "/labs/workflow/99/run/"
        assert denied_context(request) == {}
        request.path = path

        # Anything that validates clears it, so it never describes an older failure.
        with patch("connect_labs.labs.context.validate_context_access", return_value={"opportunity_id": 2384}):
            LabsContextMiddleware(lambda r: None).process_request(request)
        assert denied_context(request) == {}
