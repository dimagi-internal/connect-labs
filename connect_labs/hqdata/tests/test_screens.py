"""Custom screens for a person signed in with CommCare HQ: who they are to HQ, and what decides it."""

import json
from datetime import timedelta
from types import SimpleNamespace
from unittest import mock
from urllib.parse import parse_qs, urlparse

import pytest
from canopy_sdk.testing.built_once import built_once
from django.db import connection
from django.test import Client
from django.utils import timezone

from connect_labs.commcare_screens import http as hq_http
from connect_labs.commcare_screens import operations
from connect_labs.commcare_screens.tests import outreach as outreach_app
from connect_labs.commcare_screens.tests.contract import SourceContract
from connect_labs.commcare_screens.tests.stub_hq import CLOSE_ANSWERS, CLOSE_FORM, FOLLOW_UP_FORM, StubHQ
from connect_labs.hqdata import screens
from connect_labs.hqdata.models import HQIdentity, HQProjectMember, HQScreenPermission
from connect_labs.hqdata.tests.conftest import make_hq_user, make_pipeline
from connect_labs.hqdata.tests.test_web_views import add_project
from connect_labs.hqdata.tests.test_workflow_pages import workflow_data
from connect_labs.hqdata.workflows import PageProblem, create_page, load_page, save_run, update_page
from connect_labs.labs.integrations.commcare import cchq_tokens
from connect_labs.labs.models import UserCCHQToken
from connect_labs.workspace_core import caseload
from connect_labs.workspace_core import direct as core

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("encryption_key")]

APP, BUILD = "app0123456789", "build0123456789"
USES = {"forms": {"close": CLOSE_FORM}, "case_types": ["hearing_followup"], "reads": ["restore", "search"]}
CODE = f"/* labs-screen\n{json.dumps(USES)}\n*/\nfunction WorkflowUI() {{ return null; }}"


def member(name, project=None):
    """Someone signed in to labs with CommCare, in the project."""
    client = Client()
    user = make_hq_user(client, username=name, domains=("demo", "other"))
    if project:
        HQProjectMember.objects.create(project=project, user=user, verified_at=timezone.now())
    return SimpleNamespace(client=client, user=user, name=name)


@pytest.fixture
def hq(monkeypatch):
    stub = StubHQ("demo", APP, BUILD)
    monkeypatch.setattr(hq_http, "TRANSPORT", stub.transport())
    for kept in ("_SUITES", "_CONTRACTS"):  # the same build number holds another app in other tests
        monkeypatch.setattr(core, kept, {})
    return stub


@built_once
def ana():
    return member("ana")


@built_once
def project(ana):
    return add_project(ana.user)


@pytest.fixture
def page(hq, ana, project):
    return create_page(ana.user, project, name="Screen", render_code=CODE, commcare_app_id=APP)


def allow(hq, person, project, **changes):
    account = hq.people.get(person.name) or hq.person(person.name)
    token = hq.token(account, screens.scope_for(project))
    return HQScreenPermission.objects.create(
        user=person.user,
        project=project,
        hq_username=person.name,
        access_token=token,
        refresh_token=f"refresh-of-{person.name}",
        expires_at=timezone.now() + timedelta(minutes=15),
        **changes,
    )


def ask(person, project, page, operation, client=None, **body):
    return (client or person.client).post(
        f"/commcare/projects/{project.pk}/workflows/{page.id}/screen/{operation}/",
        body,
        content_type="application/json",
    )


def code_of(response, status):
    assert response.status_code == status, response.content
    return response.json()["error"]["code"]


# -- the same contracts as a Connect worker's -----------------------------------------------------------


@pytest.fixture
def world(hq, ana, project, page):
    ben = member("ben", project)
    people = {"ana": ana, "ben": ben}
    for person in people.values():
        allow(hq, person, project)

    def source(account):
        user = people[account.username].user
        return screens.caller(user, project, *load_page(user, project, page.id)).source

    return SimpleNamespace(hq=hq, ana=hq.people["ana"], ben=hq.people["ben"], open=source)


class TestPersonOnAProject(SourceContract):
    pass


@pytest.fixture
def outreach(hq, ana, project):
    hq.files, hq.lookups = outreach_app.FILES, outreach_app.LOOKUPS
    page = create_page(
        ana.user, project, name="Outreach day", render_code=outreach_app.RENDER_CODE, commcare_app_id=APP
    )
    allow(hq, ana, project)
    return SimpleNamespace(
        ask=lambda operation, **body: ask(ana, project, page, operation, **body),
        sent=lambda: [body for _person, _build, body in hq.saved],
    )


class TestOutreachDayOnAProject(outreach_app.OutreachDay):
    pass


# -- what decides the user, project, app and build ------------------------------------------------------


@pytest.mark.parametrize("operation", sorted(operations.OPERATIONS))
def test_nothing_in_a_request_changes_who_or_what_it_is_for(hq, ana, project, page, operation):
    ben = member("ben", project)
    allow(hq, ana, project)
    allow(hq, ben, project)
    hq.people["ana"].cases[:] = [("a-1", "hearing_followup", "Ana's")]
    hq.people["ben"].cases[:] = [("b-1", "hearing_followup", "Ben's")]
    hq.requests.clear()
    wanted = {
        "form": CLOSE_FORM,
        "case_id": "a-1",
        "case_type": "hearing_followup",
        "answers": CLOSE_ANSWERS,
        **{name: "ben" for name in ("user", "username", "user_id", "as", "restoreAs", "owner_id")},
        **{name: "other" for name in ("domain", "project", "project_id", "hq_base", "app_id", "commcare_app_id")},
        **{name: "another" for name in ("build_id", "opportunity_id", "workflow_id", "definition_id", "screen")},
    }
    response = ana.client.post(
        f"/commcare/projects/{project.pk}/workflows/{page.id}/screen/{operation}/?as=ben&domain=other&app_id=x",
        wanted,
        content_type="application/json",
        headers={"X-Labs-Sandbox-For": "999", "X-Connect-Web-Checkout": "x"},
    )
    assert response.status_code in (200, 400), response.content
    # StubHQ fails a request to another project, app or build itself.
    sent = [r.headers["Authorization"] for r in hq.requests if "Authorization" in r.headers]
    mine = HQScreenPermission.objects.get(user=ana.user).access_token
    assert set(sent) <= {f"Bearer {mine}"}
    assert "Ben's" not in response.content.decode() and {p.username for p, _b, _x in hq.saved} <= {"ana"}
    if operation == "submit":
        assert response.json()["submitted"] is True and len(hq.saved) == 1


def test_a_screen_is_held_to_what_its_saved_code_names(hq, ana, project, page):
    allow(hq, ana, project)
    hq.requests.clear()
    for operation, body in (
        ("contract", {"form": FOLLOW_UP_FORM}),
        ("check", {"form": FOLLOW_UP_FORM, "answers": {}}),
        ("submit", {"form": FOLLOW_UP_FORM, "answers": {}}),
        ("cases", {"case_types": ["baby"]}),
        ("search", {"case_type": "baby"}),
    ):
        assert code_of(ask(ana, project, page, operation, **body), 400) == "NOT_DECLARED"
    assert code_of(ask(ana, project, page, "query", query="everyone"), 400) == "QUERY_NOT_ALLOWED"
    assert hq.requests == [] and hq.saved == []


def test_a_page_that_says_nothing_or_no_app_reaches_nothing(hq, ana, project):
    allow(hq, ana, project)
    plain = create_page(ana.user, project, name="Plain", render_code="function WorkflowUI() { return null; }")
    no_app = create_page(ana.user, project, name="No app", render_code=CODE)
    hq.requests.clear()
    assert code_of(ask(ana, project, plain, "cases"), 400) == "NOT_DECLARED"
    assert code_of(ask(ana, project, no_app, "cases"), 400) == "NO_APP"
    assert hq.requests == []


def test_who_may_not_use_the_project_or_page_gets_nothing(hq, ana, project, page):
    allow(hq, ana, project)
    other = add_project(ana.user, "other")
    stranger = member("stranger")
    hq.requests.clear()
    assert code_of(ask(stranger, project, page, "cases"), 404) == "NOT_FOUND"
    assert code_of(ask(ana, other, page, "cases"), 404) == "NOT_FOUND"  # another project's page
    assert code_of(ask(ana, project, page, "nothing"), 404) == "NOT_FOUND"
    assert code_of(ask(ana, project, page, "cases", client=Client()), 401) == "SIGNED_OUT"
    HQProjectMember.objects.filter(user=ana.user).update(verified_at=timezone.now() - timedelta(days=2))
    assert code_of(ask(ana, project, page, "cases"), 404) == "NOT_FOUND"
    assert hq.requests == []


def test_only_a_post_from_the_page_itself_that_is_not_too_large(hq, ana, project, page):
    url = f"/commcare/projects/{project.pk}/workflows/{page.id}/screen/cases/"
    assert ana.client.get(url).status_code == 405
    strict = Client(enforce_csrf_checks=True)
    strict.force_login(ana.user)
    assert code_of(ask(ana, project, page, "cases", client=strict), 403) == "CSRF_FAILED"
    huge = ana.client.post(url, b"x" * (operations.MAX_BODY + 1), content_type="application/json")
    assert code_of(huge, 413) == "TOO_LARGE"


def test_each_read_of_cases_and_each_save_is_in_the_audit_trail(hq, ana, project, page):
    allow(hq, ana, project)
    hq.people["ana"].cases[:] = [("a-1", "hearing_followup", "Ana's")]
    with mock.patch("connect_labs.hqdata.web.screen_views.project_event") as event:
        ask(ana, project, page, "project")
        ask(ana, project, page, "cases")
        ask(ana, project, page, "submit", form=CLOSE_FORM, answers=CLOSE_ANSWERS, case_id="a-1")
        ask(ana, project, page, "submit", form=CLOSE_FORM, answers={}, case_id="a-1")  # refused by the form
    got = [(c.args, c.kwargs["user"], c.kwargs["metadata"]) for c in event.call_args_list]
    assert got == [
        (("read", project.pk), ana.user, {"workflow_id": page.id, "operation": "cases"}),
        (("create", project.pk), ana.user, {"workflow_id": page.id, "operation": "submit"}),
    ]


# -- the page and its address ---------------------------------------------------------------------------


def test_only_the_live_page_of_a_screen_is_told_where_to_ask(hq, ana, project, page):
    base = f"/commcare/projects/{project.pk}/workflows"

    def url_of(address):
        return workflow_data(ana.client.get(address))["scope"]["commcare_url"]

    assert url_of(f"{base}/{page.id}/") == f"{base}/{page.id}/screen/"
    update_page(
        ana.user, project, page.id, pipeline_sources=[{"pipeline_id": make_pipeline(project).id, "alias": "workers"}]
    )
    run = save_run(ana.user, project, page.id)
    assert url_of(f"{base}/{page.id}/?run={run['id']}") is None
    plain = create_page(ana.user, project, name="Plain", render_code="function WorkflowUI() { return null; }")
    assert url_of(f"{base}/{plain.id}/") is None


def test_an_embedded_page_reaches_no_screen():
    from connect_labs.embed.kinds import get_kind

    path = "/commcare/projects/3/workflows/7/screen/cases/"
    project_page = SimpleNamespace(resource_id="7", entry={"project_id": 3}, state={})
    for kind in ("workflow", "commcare_workflow"):
        assert get_kind(kind).allowed(project_page, "POST", path) is False
        assert get_kind(kind).writes("POST", path.replace("cases", "submit")) is True  # refused by the middleware


def test_a_pages_app_must_be_one_of_the_projects_with_a_released_build(hq, ana, project, page):
    for wrong in ("../other", "nosuchapp1", 7):
        with pytest.raises(PageProblem):
            update_page(ana.user, project, page.id, commcare_app_id=wrong)
    with pytest.raises(PageProblem, match="labs-screen"):
        update_page(ana.user, project, page.id, render_code='/* labs-screen {"form": {}} */ function WorkflowUI() {}')
    assert load_page(ana.user, project, page.id)[0].data["commcare_app_id"] == APP
    update_page(ana.user, project, page.id, commcare_app_id="")
    allow(hq, ana, project)
    assert code_of(ask(ana, project, page, "cases"), 400) == "NO_APP"


# -- the person's permission ----------------------------------------------------------------------------


def test_without_permission_the_person_is_asked_and_hq_is_not(hq, ana, project, page):
    hq.requests.clear()
    refused = ask(ana, project, page, "cases")
    assert code_of(refused, 409) == "COMMCARE_PERMISSION_NEEDED"
    where = f"/commcare/projects/{project.pk}/workflows/{page.id}/allow/"
    assert refused.json()["error"]["action"]["url"] == where
    held = allow(hq, ana, project)
    HQIdentity.objects.filter(user=ana.user).update(hq_username="ana-the-second")  # they changed CommCare account
    assert code_of(ask(ana, project, page, "cases"), 409) == "COMMCARE_PERMISSION_NEEDED"
    HQIdentity.objects.filter(user=ana.user).update(hq_username="ana")
    held.project = add_project(ana.user, "other")  # permission for another project is no permission for this one
    held.save()
    assert code_of(ask(ana, project, page, "cases"), 409) == "COMMCARE_PERMISSION_NEEDED"
    assert hq.requests == []


IDENTITY = {"username": "ana", "email": "", "name": "", "domains": ["demo"]}


def go(person, project, page):
    """Sent to HQ: what HQ is asked for."""
    with mock.patch("connect_labs.hqdata.web.permission_views.sync_identity"):
        sent = person.client.get(f"/commcare/projects/{project.pk}/workflows/{page.id}/allow/")
    assert sent.status_code == 302, sent.content
    return {k: v[0] for k, v in parse_qs(urlparse(sent["Location"]).query).items()}


def back(person, asked, *, token=None, identity=IDENTITY, client=None, **params):
    """HQ sends the browser back. Returns the response and the tokens labs ended at HQ."""
    answer = mock.Mock(status_code=200)
    answer.json.return_value = {"access_token": "new", "refresh_token": "new-r", "expires_in": 900, **(token or {})}
    with (
        mock.patch("httpx.Client.post", return_value=answer) as posted,
        mock.patch("connect_labs.hqdata.web.permission_views.fetch_identity", return_value=identity),
        mock.patch.object(cchq_tokens, "revoke_token", return_value=True) as ended,
    ):
        response = (client or person.client).get(
            "/commcare/login/callback/", {"code": "c", "state": asked["state"], **params}
        )
    return response, [c.args[0] for c in ended.call_args_list], posted


def test_permission_is_asked_for_apart_from_the_sign_in(hq, ana, project, page):
    before = UserCCHQToken.objects.filter(user=ana.user).values().get()
    asked = go(ana, project, page)
    assert asked["scope"] == "access_apis sync mobile_access domain:demo"
    assert asked["code_challenge_method"] == "S256" and asked["redirect_uri"].endswith("/commcare/login/callback/")
    response, ended, posted = back(ana, asked)
    assert response["Location"] == f"/commcare/projects/{project.pk}/workflows/{page.id}/" and ended == []
    assert posted.call_args.kwargs["data"]["code_verifier"]
    held = HQScreenPermission.objects.get(user=ana.user, project=project)
    assert (held.access_token, held.refresh_token, held.hq_username) == ("new", "new-r", "ana")
    with connection.cursor() as cursor:
        cursor.execute("select access_token, refresh_token from hqdata_hqscreenpermission")
        assert all(value.startswith("fernet1:") for value in cursor.fetchone())
    assert UserCCHQToken.objects.filter(user=ana.user).values().get() == before
    # The answer counts once.
    assert back(ana, asked)[0].status_code == 400


@pytest.mark.parametrize(
    "answer",
    [
        {"identity": {**IDENTITY, "username": "ben"}},
        {"identity": {**IDENTITY, "domains": ["other"]}},
        {"token": {"scope": "access_apis"}},
    ],
)
def test_a_sign_in_that_is_not_theirs_for_this_project_is_ended_not_kept(hq, ana, project, page, answer):
    response, ended, _ = back(ana, go(ana, project, page), **answer)
    assert response.status_code == 403 and ended == ["new-r"]
    assert not HQScreenPermission.objects.exists()


def test_a_no_or_another_person_in_the_browser_keeps_nothing(hq, ana, project, page):
    response, _, posted = back(ana, go(ana, project, page), error="access_denied")
    assert response.status_code == 403 and not posted.called
    ben, asked = member("ben", project), go(ana, project, page)
    ana.client.force_login(ana.user)
    session = ben.client.session
    session["hq_screen_permission"] = ana.client.session["hq_screen_permission"]
    session.save()
    response, _, posted = back(ben, asked)
    assert response.status_code == 403 and not posted.called
    assert not HQScreenPermission.objects.exists()


def test_only_a_member_and_only_for_a_screen_can_permission_be_asked_for(hq, ana, project, page):
    plain = create_page(ana.user, project, name="Plain", render_code="function WorkflowUI() { return null; }")
    base = f"/commcare/projects/{project.pk}/workflows"
    with mock.patch("connect_labs.hqdata.web.permission_views.sync_identity"):
        assert ana.client.get(f"{base}/{plain.id}/allow/").status_code == 404
        assert member("stranger").client.get(f"{base}/{page.id}/allow/").status_code == 404


def expire(permission):
    HQScreenPermission.objects.filter(pk=permission.pk).update(expires_at=timezone.now())


def test_an_old_sign_in_is_renewed_once_and_kept(hq, ana, project, page):
    held = allow(hq, ana, project)
    fresh = hq.token(hq.people["ana"], screens.scope_for(project))
    expire(held)
    with mock.patch.object(
        cchq_tokens,
        "exchange_refresh_token",
        return_value={"access_token": fresh, "refresh_token": "next", "expires_in": 900},
    ) as renewed:
        assert ask(ana, project, page, "cases").status_code == 200
        assert ask(ana, project, page, "cases").status_code == 200
    assert [c.args[0] for c in renewed.call_args_list] == ["refresh-of-ana"]
    held.refresh_from_db()
    assert (held.access_token, held.refresh_token) == (fresh, "next")


def test_one_hq_will_not_renew_is_asked_for_again_and_an_outage_is_not(hq, ana, project, page):
    held = allow(hq, ana, project)
    expire(held)
    with mock.patch.object(cchq_tokens, "exchange_refresh_token", side_effect=cchq_tokens.CCHQTokenError("secret")):
        failed = ask(ana, project, page, "cases")
    assert failed.status_code == 502 and failed.json()["error"]["retryable"] and b"secret" not in failed.content
    assert HQScreenPermission.objects.filter(pk=held.pk).exists()
    with mock.patch.object(cchq_tokens, "exchange_refresh_token", side_effect=cchq_tokens.CCHQReLoginRequired):
        assert code_of(ask(ana, project, page, "cases"), 409) == "COMMCARE_PERMISSION_NEEDED"
    assert not HQScreenPermission.objects.filter(pk=held.pk).exists()


def test_disconnecting_commcare_ends_every_permission(hq, ana, project, page):
    allow(hq, ana, project)
    ben = member("ben", project)
    allow(hq, ben, project)
    with mock.patch.object(cchq_tokens, "revoke_token", return_value=True) as ended:
        assert cchq_tokens.forget_cchq_token(ana.user) is True
    assert {c.args[0] for c in ended.call_args_list} == {"hq-refresh", "refresh-of-ana"}
    assert [p.user for p in HQScreenPermission.objects.all()] == [ben.user]


def test_giving_permission_again_reads_nothing_kept_under_the_last_one(hq, ana, project, page, monkeypatch):
    monkeypatch.setattr(caseload, "SYNC_ABOVE", 1)
    allow(hq, ana, project)
    hq.people["ana"].cases[:] = [("a-1", "hearing_followup", "The first account's")]
    assert b"The first account's" in ask(ana, project, page, "cases").content
    second = hq.person("ana-2")
    HQIdentity.objects.filter(user=ana.user).update(hq_username="ana-2")
    with mock.patch.object(cchq_tokens, "revoke_token", return_value=True):
        screens.grant(
            ana.user,
            project,
            "ana-2",
            {"access_token": hq.token(second, "sync"), "refresh_token": "r", "expires_in": 9e2},
        )
    assert ask(ana, project, page, "cases").json() == {"cases": []}


def test_an_account_without_mobile_access_is_told_what_to_ask_for(hq, ana, project, page):
    hq.person("ana", mobile_access=False)
    allow(hq, ana, project)
    refused = ask(ana, project, page, "cases")
    assert code_of(refused, 502) == "NOT_ALLOWED_BY_HQ" and "Mobile App Access" in refused.json()["error"]["message"]
