"""The page that clones a real opportunity into a synthetic one (views.CloneRealOppView)."""

from unittest import mock

import pytest
from django.urls import reverse

from connect_labs.mcp.tool_registry import MCPToolError

ORG_DATA = "connect_labs.labs.context.get_org_data"
CLONE = "connect_labs.mcp.tools.synthetic.clone_opp_from_page"
STATUS = "connect_labs.mcp.tools.synthetic.job_status_from_page"
OPPS = {"opportunities": [{"id": 2230, "name": "RUTF Deliver", "visit_count": 900}, {"id": 10096, "name": "A clone"}]}


@pytest.fixture
def signed_in(client, django_user_model):
    user = django_user_model.objects.create_user(username="jo", password="x", email="jo@dimagi.com")
    client.force_login(user)
    return user


@pytest.mark.django_db
def test_the_page_lists_real_opportunities_only(client, signed_in):
    with mock.patch(ORG_DATA, return_value=OPPS):
        body = client.get(reverse("labs:synthetic:clone")).content.decode()
    assert 'value="2230"' in body and "RUTF Deliver" in body
    # A labs-only opportunity is already synthetic: there is nothing real to measure.
    assert 'value="10096"' not in body
    # Each row carries what the search box matches on: its name and its number.
    assert 'data-search="rutf deliver 2230"' in body


@pytest.mark.django_db
def test_starting_a_clone_runs_the_tools_job_as_the_signed_in_person(client, signed_in):
    with mock.patch(ORG_DATA, return_value=OPPS), mock.patch(CLONE, return_value={"task_id": "t-1"}) as clone:
        response = client.post(
            reverse("labs:synthetic:clone"), {"opportunity": ["2230"], "program_name": "RUTF, synthetic"}
        )
    assert response.status_code == 302
    assert response["Location"] == reverse("labs:synthetic:clone_status", args=["t-1"])
    (user,), kwargs = clone.call_args
    assert user.pk == signed_in.pk
    # The timelines box was not ticked, so it was not posted: a faster clone. Access is
    # checked against the session's org data, not a fresh production fetch (#3481).
    assert kwargs == {
        "session_opp_ids": {2230, 10096},
        "source_opportunity_ids": [2230],
        "program_name": "RUTF, synthetic",
        "case_timelines": False,
        "template": None,
    }


@pytest.mark.django_db
def test_a_template_needs_no_opportunity_ticked(client, signed_in):
    with mock.patch(ORG_DATA, return_value=OPPS), mock.patch(CLONE, return_value={"task_id": "t-2"}) as clone:
        page = client.get(reverse("labs:synthetic:clone")).content.decode()
        response = client.post(reverse("labs:synthetic:clone"), {"template": "kmc"})
    assert '<option value="kmc">' in page
    assert response.status_code == 302
    _, kwargs = clone.call_args
    assert kwargs["template"] == "kmc" and kwargs["source_opportunity_ids"] is None


@pytest.mark.django_db
def test_a_refusal_is_shown_on_the_form(client, signed_in):
    refused = MCPToolError("PERMISSION_DENIED", "You do not have access to opportunity 2230.")
    with mock.patch(ORG_DATA, return_value=OPPS), mock.patch(CLONE, side_effect=refused):
        response = client.post(reverse("labs:synthetic:clone"), {"opportunity": ["2230"], "case_timelines": "on"})
    assert response.status_code == 400
    assert "You do not have access to opportunity 2230." in response.content.decode()


@pytest.mark.django_db
def test_nothing_chosen_is_refused_without_starting_anything(client, signed_in):
    with mock.patch(ORG_DATA, return_value=OPPS), mock.patch(CLONE) as clone:
        response = client.post(reverse("labs:synthetic:clone"), {})
    assert response.status_code == 400
    clone.assert_not_called()


@pytest.mark.django_db
def test_the_status_page_shows_the_new_opportunity_and_hides_others_jobs(client, signed_in):
    done = {
        "state": "SUCCESS",
        "status": "Done",
        "result": {
            "program_id": 10701,
            "program_name": "RUTF, synthetic",
            "clones": [{"source_opportunity_id": 2230, "opportunity_id": 10120}],
        },
    }
    with mock.patch(STATUS, return_value=done):
        body = client.get(reverse("labs:synthetic:clone_status", args=["t-1"])).content.decode()
    assert "#10120" in body and "a copy of #2230" in body
    with mock.patch(STATUS, side_effect=MCPToolError("NOT_FOUND", "no")):
        assert client.get(reverse("labs:synthetic:clone_status", args=["t-2"])).status_code == 404


MANY = {
    "opportunities": [
        {"id": 2230, "name": "RUTF Deliver", "visit_count": 900},
        {"id": 2231, "name": "KMC Deliver", "visit_count": 50},
        {"id": 2232, "name": "MBW Deliver", "visit_count": 70},
    ]
}


def _row(body, opp_id):
    """The <label> row for one opportunity, from its opening tag to its checkbox."""
    start = body.index('data-search="', body.index(f'value="{opp_id}"') - 600)
    return body[body.rfind("<label", 0, start) : body.index(f'value="{opp_id}"')]


@pytest.mark.django_db
def test_a_link_that_names_an_opportunity_shows_only_that_one_ticked(client, signed_in):
    with mock.patch(ORG_DATA, return_value=MANY):
        body = client.get(reverse("labs:synthetic:clone") + "?opportunity=2230").content.decode()
    assert 'value="2230" class="mt-0.5 shrink-0 sm:mt-0" checked' in body
    # The others are on the page, but out of view until "Show all".
    assert "data-unfocused" in _row(body, 2231) and " hidden" in _row(body, 2231)
    assert "data-unfocused" not in _row(body, 2230)
    assert 'data-testid="clone-show-all"' in body and "Show all 3 opportunities" in body


@pytest.mark.django_db
def test_without_a_named_opportunity_the_whole_list_shows_and_there_is_no_show_all(client, signed_in):
    with mock.patch(ORG_DATA, return_value=MANY):
        body = client.get(reverse("labs:synthetic:clone")).content.decode()
    assert all("data-unfocused" not in _row(body, opp_id) for opp_id in (2230, 2231, 2232))
    assert 'data-testid="clone-show-all"' not in body


@pytest.mark.django_db
def test_a_link_can_name_several_opportunities(client, signed_in):
    with mock.patch(ORG_DATA, return_value=MANY):
        body = client.get(reverse("labs:synthetic:clone") + "?opportunity=2230&opportunity=2232").content.decode()
    assert "data-unfocused" not in _row(body, 2230) and "data-unfocused" not in _row(body, 2232)
    assert "data-unfocused" in _row(body, 2231)


@pytest.mark.django_db
def test_a_named_opportunity_the_account_cannot_see_is_called_out(client, signed_in):
    with mock.patch(ORG_DATA, return_value=MANY):
        body = client.get(reverse("labs:synthetic:clone") + "?opportunity=9999").content.decode()
    assert 'data-testid="clone-chosen-missing"' in body and "#9999" in body


@pytest.mark.django_db
def test_a_started_clone_does_not_rebuild_the_picker(client, signed_in):
    """On success the person goes straight to the status page; the list is not rebuilt.

    The session's org data is read once, to authorize the clone (#3481) -- never a second time
    for a picker nobody sees."""
    with mock.patch(ORG_DATA, return_value=MANY) as org, mock.patch(CLONE, return_value={"task_id": "t-9"}):
        response = client.post(reverse("labs:synthetic:clone"), {"opportunity": ["2230"]})
    assert response.status_code == 302
    assert org.call_count == 1


@pytest.mark.django_db
def test_the_start_button_shows_it_is_working(client, signed_in):
    with mock.patch(ORG_DATA, return_value=MANY):
        body = client.get(reverse("labs:synthetic:clone")).content.decode()
    assert 'data-testid="clone-start-spinner"' in body
    assert "Starting the clone…" in body  # set on submit, with the button disabled


@pytest.mark.django_db
def test_a_named_opportunity_the_account_cannot_see_leaves_the_full_list_in_view(client, signed_in):
    with mock.patch(ORG_DATA, return_value=MANY):
        body = client.get(reverse("labs:synthetic:clone") + "?opportunity=9999").content.decode()
    assert 'data-testid="clone-chosen-missing"' in body
    assert all("data-unfocused" not in _row(body, opp_id) for opp_id in (2230, 2231, 2232))
    assert 'data-testid="clone-show-all"' not in body


@pytest.mark.django_db
def test_the_spinner_is_hidden_on_a_wrapper_font_awesome_cannot_override(client, signed_in):
    with mock.patch(ORG_DATA, return_value=MANY):
        body = client.get(reverse("labs:synthetic:clone")).content.decode()
    assert '<span class="mr-2 hidden" aria-hidden="true" data-testid="clone-start-spinner">' in body
