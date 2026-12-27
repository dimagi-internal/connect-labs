"""A link to a saved run that lost its opportunity, or names one the viewer may not use.

It opens the run where the run is filed (labs-only runs, whose scope labs can look up), or
says plainly what it needs. It never lands on a list or a picker without a word."""

from __future__ import annotations

from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse

from connect_labs.labs.synthetic.models import LabsLocalRecord, SyntheticOpportunity

pytestmark = pytest.mark.django_db

OPP, OTHER, DEFINITION = 10_501, 10_502, 77
URL = f"/labs/workflow/{DEFINITION}/run/"


@pytest.fixture(autouse=True)
def labs(settings):
    """The labs context middleware (the test settings leave it out), and a Connect that has no such workflow."""
    settings.MIDDLEWARE = [*settings.MIDDLEWARE, "connect_labs.labs.context.LabsContextMiddleware"]
    with (
        patch("connect_labs.workflow.views.WorkflowDataAccess") as access,
        # Labs asks Connect again before it refuses a scope; the answer is the same here.
        patch("connect_labs.labs.context._refetch_org_data_after_miss", return_value=None),
    ):
        access.return_value.get_definition.return_value = None
        yield


def _login(client, allowed, opportunities=()):
    user = get_user_model().objects.create(username="viewer", email="viewer@example.org", view_synthetic_opps=False)
    for opp in (OPP, OTHER):
        SyntheticOpportunity.objects.create(
            opportunity_id=opp, labs_only=True, allowed_domains=["@example.org" if opp in allowed else "@other.org"]
        )
    client.force_login(user)
    session = client.session
    session["labs_oauth"] = {
        "access_token": "t",
        "expires_at": 9_999_999_999,
        "organization_data": {"opportunities": [{"id": o, "name": str(o)} for o in opportunities]},
    }
    session.save()


def _run(**scope):
    return LabsLocalRecord.objects.create(
        experiment="workflow", type="workflow_run", data={"definition_id": DEFINITION}, **scope
    )


def _landing(client, query):
    """Where the link ends up, stopping before the page that reads the workflow."""
    response = client.get(f"{URL}?{query}")
    for _ in range(5):
        if response.status_code != 302:
            break
        assert urlsplit(response["Location"]).path == URL, "sent somewhere other than the run page"
        response = client.get(response["Location"])
    return response


def _opened_under(response):
    return parse_qs(response.wsgi_request.GET.urlencode()).get("opportunity_id")


def test_a_run_link_without_its_opportunity_opens_the_runs_own(client):
    _login(client, allowed=[OPP, OTHER])
    run = _run(opportunity_id=OPP)
    session = client.session
    session["labs_context"] = {"opportunity_id": OTHER}  # the one they last looked at
    session.save()
    response = _landing(client, f"run_id={run.pk}")
    assert _opened_under(response) == [str(OPP)]


def test_a_run_the_viewer_may_not_scope_to_is_not_opened(client):
    _login(client, allowed=[OTHER], opportunities=(OTHER, 900))
    run = _run(opportunity_id=OPP)
    session = client.session
    session["labs_context"] = {"opportunity_id": OTHER}
    session.save()
    response = _landing(client, f"run_id={run.pk}")
    page = response.content.decode()
    assert _opened_under(response) == [str(OTHER)]
    assert str(OPP) not in page  # nor is the viewer told where it is filed
    assert "Ask whoever sent it for the full link" in page


@pytest.mark.parametrize("query", [f"opportunity_id={OPP}&run_id=5", f"opportunity_id={OPP}"])
@pytest.mark.parametrize("opportunities", [(), (900,), (900, 901)])
def test_a_link_to_a_refused_opportunity_names_it(client, query, opportunities):
    _login(client, allowed=[], opportunities=opportunities)
    response = _landing(client, query)
    page = " ".join(response.content.decode().split())
    assert response.status_code == 200
    assert f'<span class="font-mono">{OPP}</span>' in page and "Ask whoever shared it" in page


def test_a_workflow_address_with_nothing_refused_still_goes_to_the_list(client):
    _login(client, allowed=[], opportunities=(900, 901))
    response = client.get(URL)
    assert response.status_code == 302 and urlsplit(response["Location"]).path == reverse("labs:workflow:list")
