"""`@csrf_exempt` endpoints a labs page fetches also refuse another site's Origin.

They have no CSRF token check, so without `require_same_origin` a page elsewhere
could make a signed-in person's browser write through them. A request with no
Origin at all (a server-side client) and a request from labs' own origin still
reach the view.
"""

import json
from unittest.mock import MagicMock, patch

import pytest
from django.test import RequestFactory
from django.urls import reverse

FOREIGN = "https://elsewhere.example"
OWN = "http://testserver"


@pytest.fixture
def signed_in(client, django_user_model):
    user = django_user_model.objects.create_user(username="origin-check", password="x")
    client.force_login(user)
    return client


@pytest.mark.django_db
class TestAIStream:
    def _post(self, client, **headers):
        return client.post(reverse("ai:ai_stream"), data="not json", content_type="application/json", **headers)

    def test_a_foreign_origin_is_refused(self, signed_in):
        assert self._post(signed_in, HTTP_ORIGIN=FOREIGN).status_code == 403

    def test_labs_own_origin_reaches_the_view(self, signed_in):
        # The view itself answers: the body is not JSON.
        assert self._post(signed_in, HTTP_ORIGIN=OWN).status_code == 400

    def test_no_origin_reaches_the_view(self, signed_in):
        assert self._post(signed_in).status_code == 400


@pytest.mark.django_db
class TestSupplyOperationDispatch:
    def _post(self, client, **headers):
        with patch("connect_labs.supply_chain.api_views.call_operation") as called:
            response = client.post(
                reverse("supply_chain:api_operation", args=["no_such_operation"]),
                data="{}",
                content_type="application/json",
                **headers,
            )
        assert not called.called
        return response

    def test_a_foreign_origin_is_refused(self, signed_in):
        assert self._post(signed_in, HTTP_ORIGIN=FOREIGN).status_code == 403

    def test_labs_own_origin_reaches_the_view(self, signed_in):
        # The view itself answers: there is no such operation.
        assert self._post(signed_in, HTTP_ORIGIN=OWN).status_code == 404

    def test_no_origin_reaches_the_view(self, signed_in):
        assert self._post(signed_in).status_code == 404


@patch("connect_labs.funder_dashboard.api_views.FunderDashboardDataAccess")
class TestFunderFunds:
    def _request(self, method, path, origin=None):
        headers = {"HTTP_ORIGIN": origin} if origin else {}
        request = getattr(RequestFactory(), method)(
            path, data=json.dumps({"name": "F"}), content_type="application/json", **headers
        )
        request.user = MagicMock(is_authenticated=True)
        request.labs_context = {"organization_id": 1}
        request.session = {}
        return request

    def _fund(self, MockDA):
        fund = MagicMock(id=1, data={"name": "F"})
        MockDA.return_value.create_fund.return_value = fund
        MockDA.return_value.update_fund.return_value = fund

    def test_create_from_a_foreign_origin_is_refused(self, MockDA):
        from connect_labs.funder_dashboard.api_views import api_funds_list

        self._fund(MockDA)
        response = api_funds_list(self._request("post", "/funder/api/funds/", FOREIGN))
        assert response.status_code == 403
        assert not MockDA.return_value.create_fund.called

    def test_update_from_a_foreign_origin_is_refused(self, MockDA):
        from connect_labs.funder_dashboard.api_views import api_fund_detail

        self._fund(MockDA)
        response = api_fund_detail(self._request("put", "/funder/api/funds/1/", FOREIGN), pk=1)
        assert response.status_code == 403
        assert not MockDA.return_value.update_fund.called

    def test_create_from_labs_own_origin_and_with_no_origin_still_works(self, MockDA):
        from connect_labs.funder_dashboard.api_views import api_funds_list

        self._fund(MockDA)
        assert api_funds_list(self._request("post", "/funder/api/funds/", OWN)).status_code == 201
        assert api_funds_list(self._request("post", "/funder/api/funds/")).status_code == 201
