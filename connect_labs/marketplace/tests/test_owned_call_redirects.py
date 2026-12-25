"""The basic owner pages of an owned call are retired: each sends the call's managers to its Review tab.

Applicants keep their pages: the public call page, responding, and their own
response. All names invented.
"""

import pytest
from canopy_sdk.testing.built_once import built_once
from django.urls import reverse
from django.utils import timezone

from connect_labs.solicitations.tests.factories import grant, make_call, make_org, make_response, make_user

pytestmark = pytest.mark.django_db


def _login(client, user):
    client.force_login(user)
    session = client.session
    session["labs_oauth"] = {
        "access_token": "test-token",
        "expires_at": timezone.now().timestamp() + 3600,
        "organization_data": {},
    }
    session.save()
    return client


@built_once
def world():
    owner_org = make_org("redirect-owner", name="Redirect Owner")
    owner = make_user("redirect-owner-user")
    grant(owner, owner_org)
    firm = make_org("redirect-firm", name="Redirect Firm")
    applicant = make_user("redirect-applicant")
    grant(applicant, firm)
    call = make_call(owner_org, title="A call with a review tab")
    response = make_response(call, applicant, llo_entity=firm, org_name="Redirect Firm")
    return {
        "owner": owner,
        "staff": make_user("redirect-support", staff=True),
        "applicant": applicant,
        "outsider": make_user("redirect-outsider"),
        "call": call,
        "response": response,
    }


def _table(world):
    """(old address, where a manager lands): the redirect table the PR describes."""
    cid, rid = world["call"].public_id, world["response"].pk
    tab = reverse("solicitations:review_tab", args=[cid])
    page = reverse("solicitations:review_response", args=[cid, rid])
    form = reverse("solicitations:review_response_form", args=[cid, rid])
    return [
        (reverse("solicitations:public_detail", args=[cid]), tab),
        (reverse("solicitations:responses_list", args=[cid]), tab),
        (reverse("solicitations:response_detail", args=[rid]), page),
        (reverse("solicitations:review", args=[rid]), form),
        (reverse("solicitations:review", args=[rid]) + "?from=7&stance=agrees", form + "?from=7&stance=agrees"),
    ]


@pytest.mark.parametrize("who", ["owner", "staff"])
def test_every_basic_owner_page_sends_a_manager_to_the_review_tab(client, world, who):
    _login(client, world[who])
    for old, new in _table(world):
        resp = client.get(old)
        assert resp.status_code == 302, old
        assert resp["Location"] == new, old


def test_the_review_tab_pages_render_for_a_manager(client, world):
    _login(client, world["owner"])
    for _, new in _table(world):
        assert client.get(new, follow=True).status_code == 200, new


def test_the_response_page_is_the_round_reading(client, world):
    _login(client, world["owner"])
    page = client.get(world["response"].review_page_path)
    assert page.templates[0].name == "solicitations/round_response.html"
    body = page.content.decode()
    assert "Redirect Firm" in body and world["response"].review_form_path in body
    assert reverse("solicitations:award", args=[world["response"].pk]) in body
    # Previous/next and back stay inside the call's Review tab.
    assert reverse("solicitations:review_step", args=[world["call"].public_id, "human-review"]) in body


def test_the_review_form_is_the_round_form(client, world):
    _login(client, world["owner"])
    page = client.get(world["response"].review_form_path)
    assert page.templates[0].name == "solicitations/round_review_form.html"


def test_managers_can_still_see_the_public_page(client, world):
    _login(client, world["owner"])
    url = reverse("solicitations:public_detail", args=[world["call"].public_id])
    assert client.get(url, {"view": "public"}).status_code == 200


class TestApplicantsKeepTheirPages:
    def test_the_public_call_page(self, client, world):
        url = reverse("solicitations:public_detail", args=[world["call"].public_id])
        assert client.get(url).status_code == 200
        for who in ("applicant", "outsider"):
            assert _login(client, world[who]).get(url).status_code == 200

    def test_responding(self, client, world):
        url = reverse("solicitations:respond", args=[world["call"].public_id])
        assert _login(client, world["outsider"]).get(url).status_code == 200

    def test_their_own_response(self, client, world):
        resp = _login(client, world["applicant"]).get(
            reverse("solicitations:response_detail", args=[world["response"].pk])
        )
        assert resp.status_code == 200
        assert resp.templates[0].name == "solicitations/response_detail.html"
        assert "Redirect Firm" in resp.content.decode()

    @pytest.mark.parametrize("who", ["applicant", "outsider"])
    def test_the_review_tab_pages_do_not_exist_for_them(self, client, world, who):
        _login(client, world[who])
        for _, new in _table(world):
            assert client.get(new).status_code == 404, new

    def test_a_manager_who_submitted_the_response_reads_it_as_theirs(self, client, world):
        own = make_response(world["call"], world["owner"], org_name="Owner's own")
        resp = _login(client, world["owner"]).get(reverse("solicitations:response_detail", args=[own.pk]))
        assert resp.status_code == 200 and resp.templates[0].name == "solicitations/response_detail.html"


def test_the_comparative_review_stream_is_gone(client, world):
    import json

    _login(client, world["owner"])
    resp = client.post(
        reverse("ai:ai_stream"),
        json.dumps({"agent": "solicitation_review", "prompt": "x", "solicitation_id": world["call"].public_id}),
        content_type="application/json",
    )
    assert resp.status_code == 400
