from datetime import timedelta
from unittest import mock

import pytest
from canopy_sdk.testing.built_once import built_once
from django.utils import timezone

from connect_labs.hqdata import purge
from connect_labs.hqdata.access import create_project
from connect_labs.hqdata.models import HQForm, HQProject, HQProjectKey, HQProjectMember, HQSource, HQSyncRun
from connect_labs.hqdata.pipelines import find_pipeline, list_pipelines
from connect_labs.hqdata.tests.conftest import add_key, make_hq_user, make_pipeline
from connect_labs.users.tests.factories import UserFactory

pytestmark = pytest.mark.django_db
HOST = "www.commcarehq.org"


def add_project(user, domain="demo", *, key=True, **kwargs):
    project = create_project(user, domain, hq_host=HOST, can_read_domain=lambda: True)
    for kind in (HQSource.KIND_FORMS, HQSource.KIND_CASES):
        HQSource.objects.get_or_create(project=project, kind=kind)
    if key and not HQProjectKey.objects.filter(project=project).exists():
        add_key(project, by=user)
    if kwargs:
        HQProject.objects.filter(pk=project.pk).update(**kwargs)
        project.refresh_from_db()
    return project


def post(client, project, action, **fields):
    return client.post(f"/commcare/projects/{project.pk}/act/", {"action": action, **fields})


# -- the door ---------------------------------------------------------------


def test_anonymous_goes_to_the_login_page_and_comes_back(client):
    resp = client.get("/commcare/projects/3/")
    assert resp.status_code == 302 and resp["Location"] == "/commcare/login/?next=/commcare/projects/3/"
    assert client.get("/commcare/login/").status_code == 200


def test_a_connect_person_without_commcare_is_asked_not_sent_to_commcare(client, settings):
    settings.COMMCARE_OAUTH_CLIENT_ID = "client"
    connect_user = UserFactory()
    client.force_login(connect_user)
    resp = client.get("/commcare/projects/7/workflows/")
    assert resp.status_code == 403
    assert 'href="/labs/commcare/initiate/?next=%2Fcommcare%2Fprojects%2F7%2Fworkflows%2F"' in resp.content.decode()
    # A form post cannot be come back to, so that goes to the list of projects.
    assert '?next=%2Fcommcare%2F"' in client.post("/commcare/projects/new/").content.decode()
    # Connecting brings them back to the page they asked for.
    client.get("/labs/commcare/initiate/", {"next": "/commcare/projects/7/"})
    assert client.session["commcare_oauth_next"] == "/commcare/projects/7/"


@built_once
def disconnected_admin(client):
    """A Connect person who added a project long ago and has since disconnected CommCare."""
    user = UserFactory()
    project = add_project(user, storage_mode="persistent")
    HQProjectMember.objects.filter(project=project).update(verified_at=timezone.now() - timedelta(days=30))
    client.force_login(user)
    return project


def test_an_admin_manages_their_project_without_a_commcare_connection(client, disconnected_admin):
    project = disconnected_admin
    home = client.get("/commcare/")
    assert home.status_code == 200 and f"/commcare/projects/{project.pk}/" in home.content.decode()
    assert client.get(f"/commcare/projects/{project.pk}/").status_code == 200
    with mock.patch("connect_labs.hqdata.purge._begin"):
        post(client, project, "delete_data", confirm_domain="demo")
    project.refresh_from_db()
    assert project.is_purging and not project.is_persistent


def test_that_admin_reaches_no_commcare_data_and_cannot_send_it_elsewhere(client, disconnected_admin):
    project = disconnected_admin
    for page in ("workflows/", "pipelines/", "workflows/1/", "workflows/1/pipeline-data/", "pipelines/1/"):
        assert client.get(f"/commcare/projects/{project.pk}/{page}").status_code == 403, page
    with mock.patch("connect_labs.hqdata.web.views.switch_store") as switch:
        post(client, project, "use_database")
    post(client, project, "save_database", host="db.example.org", dbname="d", username="u", password="p")
    from connect_labs.hqdata.models import HQExternalDatabase

    assert not switch.called and not HQExternalDatabase.objects.exists()


def test_a_plain_member_or_a_stranger_without_a_connection_is_asked_to_connect(client, disconnected_admin):
    project = disconnected_admin
    member = UserFactory()
    HQProjectMember.objects.create(
        project=project, user=member, role="member", verified_at=timezone.now() - timedelta(days=2)
    )
    for person in (member, UserFactory()):
        client.force_login(person)
        for pk in (project.pk, 987654):  # the same answer whether or not the project exists
            assert b"hq-connect-first" in client.get(f"/commcare/projects/{pk}/").content
        assert f"/commcare/projects/{project.pk}/" not in client.get("/commcare/").content.decode()
        post(client, project, "delete_data", confirm_domain="demo")
    project.refresh_from_db()
    assert not project.is_purging


def test_a_commcare_session_whose_token_is_gone_is_signed_out(client):
    user = make_hq_user(client)
    user.cchq_token.delete()
    resp = client.get("/commcare/")
    assert resp.status_code == 302 and resp["Location"].startswith("/commcare/login/")
    assert "_auth_user_id" not in client.session


def test_a_connect_person_with_commcare_connected_uses_the_same_pages(client):
    user = UserFactory()
    from connect_labs.labs.models import UserCCHQToken

    UserCCHQToken.objects.create(
        user=user, access_token="a", refresh_token="r", expires_at=timezone.now() + timedelta(hours=1)
    )
    client.force_login(user)
    with mock.patch(
        "connect_labs.hqdata.identity.fetch_identity",
        return_value={"username": "ann@example.org", "email": "ann@example.org", "name": "Ann", "domains": ["demo"]},
    ):
        resp = client.get("/commcare/")
    assert resp.status_code == 200 and b"demo" in resp.content


# -- projects ---------------------------------------------------------------


def test_home_lists_my_projects_and_offers_every_other_domain_commcare_lists_for_me(client):
    user = make_hq_user(client, domains=("demo", "other", "third"))
    add_project(user, "demo")
    stranger = UserFactory()
    add_project(stranger, "other")  # registered by someone else: I am not a member
    body = client.get("/commcare/").content.decode()
    assert "/commcare/projects/" in body and ">demo<" in body
    assert '<option value="third">' in body and '<option value="demo">' not in body
    # One a colleague already added is offered too: adding it joins it (a second person must be able to
    # reach a project the first registered).
    assert '<option value="other">' in body


def test_joining_a_project_a_colleague_added_makes_me_a_plain_member_after_commcare_proves_my_access(client):
    user = make_hq_user(client, domains=("other",))
    stranger = UserFactory()
    project = add_project(stranger, "other")
    with mock.patch("connect_labs.hqdata.projects.CommCareDataAccess") as access:
        access.return_value.verify_hq_access.return_value = False
        refused = client.post("/commcare/projects/new/", {"domain": "other"})
    assert not HQProjectMember.objects.filter(project=project, user=user).exists()  # CommCare said no
    assert refused["Location"] == "/commcare/"
    with mock.patch("connect_labs.hqdata.projects.CommCareDataAccess") as access:
        access.return_value.verify_hq_access.return_value = True
        resp = client.post("/commcare/projects/new/", {"domain": "other"})
    assert resp["Location"] == f"/commcare/projects/{project.pk}/"
    assert HQProjectMember.objects.get(project=project, user=user).role == HQProjectMember.ROLE_MEMBER
    project.refresh_from_db()
    assert project.sync_owner == stranger  # joining takes nothing over


def test_adding_a_project_needs_commcare_to_list_it_and_to_let_me_read_it(client):
    user = make_hq_user(client, domains=("demo",))
    with mock.patch("connect_labs.hqdata.projects.CommCareDataAccess") as access:
        access.return_value.verify_hq_access.return_value = True
        resp = client.post("/commcare/projects/new/", {"domain": "demo"})
    project = HQProject.objects.get(domain="demo")
    assert resp["Location"] == f"/commcare/projects/{project.pk}/"
    assert project.sync_owner == user
    assert set(project.sources.values_list("kind", flat=True)) == {"forms", "cases"}
    assert HQProjectMember.objects.get(project=project, user=user).role == "admin"
    access.assert_called_once_with(None, "demo", cchq_access_token="hq-access")


def test_a_domain_commcare_does_not_list_for_me_is_never_even_tried(client):
    make_hq_user(client, domains=("demo",))
    with mock.patch("connect_labs.hqdata.projects.CommCareDataAccess") as access:
        client.post("/commcare/projects/new/", {"domain": "someone-elses"})
    assert not HQProject.objects.exists() and not access.called


def test_commcare_refusing_to_let_me_read_the_forms_creates_nothing(client):
    make_hq_user(client, domains=("demo",))
    with mock.patch("connect_labs.hqdata.projects.CommCareDataAccess") as access:
        access.return_value.verify_hq_access.return_value = False
        resp = client.post("/commcare/projects/new/", {"domain": "demo"}, follow=True)
    assert not HQProject.objects.exists() and b"Edit Data" in resp.content


@pytest.mark.parametrize("domain", ["", "../x", "A B", "a" * 64, "demo/../x"])
def test_a_malformed_domain_is_refused_before_anything_else(client, domain):
    make_hq_user(client, domains=(domain,) if domain else ())
    with mock.patch("connect_labs.hqdata.projects.CommCareDataAccess") as access:
        client.post("/commcare/projects/new/", {"domain": domain})
    assert not HQProject.objects.exists() and not access.called


def test_the_project_page_shows_what_is_stored_and_how_it_is_going(client):
    user = make_hq_user(client)
    project = add_project(user)
    HQProject.objects.filter(pk=project.pk).update(form_count=1234567, case_count=89, counted_at=timezone.now())
    HQSyncRun.objects.create(source=project.sources.first(), mode="full", status="error", error="HQ went away")
    body = client.get(f"/commcare/projects/{project.pk}/").content.decode()
    assert "1,234,567" in body and ">89<" in body and "HQ went away" in body and "Delete the whole project" in body


def test_a_project_i_am_not_in_is_not_found_whether_or_not_it_exists(client):
    make_hq_user(client)
    other = add_project(UserFactory(), "secret")
    assert client.get(f"/commcare/projects/{other.pk}/").status_code == 404
    assert client.get("/commcare/projects/99999/").status_code == 404
    assert post(client, other, "sync_now").status_code == 404
    assert post(client, other, "delete_project", confirm_domain="secret").status_code == 404
    assert HQProject.objects.filter(pk=other.pk).exists()


def test_an_expired_membership_is_not_found_either(client):
    user = make_hq_user(client)
    project = add_project(user)
    HQProjectMember.objects.filter(project=project).update(verified_at=timezone.now() - timedelta(days=2))
    # sync_identity restamps only domains CommCare still lists for me, and it lists none:
    from connect_labs.hqdata.models import HQIdentity

    HQIdentity.objects.filter(user=user).update(domains=[], refreshed_at=timezone.now())
    assert client.get(f"/commcare/projects/{project.pk}/").status_code == 404


# -- actions ----------------------------------------------------------------


def test_any_member_can_sync_but_only_an_admin_can_change_storage(client, queued):
    admin = UserFactory()
    project = add_project(admin)
    member = make_hq_user(client, username="m@example.org")
    HQProjectMember.objects.create(project=project, user=member, role="member")

    post(client, project, "sync_now")
    queued.assert_called_once_with(project, user=member, mode=None, actor="page")

    post(client, project, "set_storage", storage_mode="persistent")
    project.refresh_from_db()
    assert project.storage_mode == "live" and project.sync_owner == admin
    assert HQProjectMember.objects.get(project=project, user=member).role == "member"
    for action in ("delete_data", "full_resync", "add_source", "toggle_source", "delete_project"):
        post(client, project, action, confirm_domain="demo", kind="cases")
    project.refresh_from_db()
    assert project.status == "active" and not project.is_purging and HQProject.objects.filter(pk=project.pk).exists()
    assert queued.call_count == 1


def test_an_admin_turning_the_schedule_on_runs_it_and_syncs_straight_away(client, queued):
    user = make_hq_user(client)
    project = add_project(user)
    HQProject.objects.filter(pk=project.pk).update(sync_owner=None, status="paused")
    HQSource.objects.filter(project=project).delete()
    post(client, project, "set_storage", storage_mode="persistent")
    project.refresh_from_db()
    assert project.is_persistent and project.sync_owner == user and project.status == "active"
    assert project.sources.count() == 2 and queued.call_count == 1
    post(client, project, "set_storage", storage_mode="live")
    project.refresh_from_db()
    assert not project.is_persistent and queued.call_count == 1


def test_a_project_with_no_key_says_so_and_queues_nothing(client):
    user = make_hq_user(client)
    project = add_project(user, key=False)
    with mock.patch("connect_labs.mcp.jobs.submit") as submit:
        post(client, project, "sync_now")
    body = client.get(f"/commcare/projects/{project.pk}/").content.decode()
    assert not submit.called and "Add a CommCare API key to this project first" in body
    assert "Sync now" not in body and "/account/api_keys/" in body


def test_a_full_re_read_asks_for_a_reconcile(client, queued):
    user = make_hq_user(client)
    project = add_project(user)
    post(client, project, "full_resync")
    queued.assert_called_once_with(project, user=user, mode=HQSyncRun.MODE_RECONCILE, actor="page")


def test_adding_a_source_narrows_it_and_a_duplicate_is_refused(client):
    user = make_hq_user(client)
    project = add_project(user)
    post(client, project, "add_source", kind="cases", case_type="child", app_id="ignored")
    source = project.sources.get(case_type="child")
    assert source.app_id == "" and source.kind == "cases"
    post(client, project, "add_source", kind="cases", case_type="child")
    assert project.sources.filter(case_type="child").count() == 1
    post(client, project, "add_source", kind="forms", app_id="app1", xmlns="http://x/1")
    assert project.sources.filter(kind="forms", app_id="app1", xmlns="http://x/1").exists()
    post(client, project, "add_source", kind="nonsense")
    assert project.sources.count() == 4


def test_turning_a_source_off_is_scoped_to_this_project(client):
    user = make_hq_user(client)
    project = add_project(user)
    elsewhere = add_project(UserFactory(), "other")
    foreign = elsewhere.sources.first()
    assert post(client, project, "toggle_source", source_id=foreign.pk).status_code == 404
    foreign.refresh_from_db()
    assert foreign.enabled
    mine = project.sources.first()
    post(client, project, "toggle_source", source_id=mine.pk)
    mine.refresh_from_db()
    assert not mine.enabled


def test_deleting_a_project_needs_its_name_and_removes_its_data_and_only_its_data(
    client, django_capture_on_commit_callbacks
):
    user = make_hq_user(client)
    project = add_project(user)
    other = add_project(UserFactory(), "other")
    HQForm.objects.create(project_id=project.pk, form_id="f1")
    HQForm.objects.create(project_id=other.pk, form_id="f2")

    post(client, project, "delete_project", confirm_domain="nope")
    assert HQProject.objects.filter(pk=project.pk).exists() and HQForm.objects.filter(project_id=project.pk).exists()

    with mock.patch("connect_labs.hqdata.tasks.purge_project_data.delay", side_effect=purge.run) as queued_purge:
        with django_capture_on_commit_callbacks(execute=True):
            resp = post(client, project, "delete_project", confirm_domain="DEMO")
    assert resp["Location"] == "/commcare/" and queued_purge.call_count == 1
    assert not HQProject.objects.filter(pk=project.pk).exists()
    assert not HQForm.objects.filter(project_id=project.pk).exists()
    assert HQForm.objects.filter(project_id=other.pk).exists()


def test_actions_are_post_only(client):
    user = make_hq_user(client)
    project = add_project(user)
    assert client.get(f"/commcare/projects/{project.pk}/act/").status_code == 405
    assert client.get("/commcare/projects/new/").status_code == 405


# -- pipelines --------------------------------------------------------------

SCHEMA = (
    '{"grouping_key": "username", "terminal_stage": "aggregated", '
    '"fields": [{"name": "forms", "path": "form.meta.username", "aggregation": "count"}]}'
)


def store_a_form(project, form_id, username):
    HQForm.objects.create(
        project_id=project.pk,
        form_id=form_id,
        xmlns="http://x/1",
        form_json={"id": form_id, "received_on": "2026-11-01T10:00:00Z", "form": {"meta": {"username": username}}},
    )


def test_saving_a_pipeline_and_running_it_shows_the_rows(client):
    user = make_hq_user(client)
    project = add_project(user)
    store_a_form(project, "f1", "ann")
    store_a_form(project, "f2", "ann")
    resp = client.post(
        f"/commcare/projects/{project.pk}/pipelines/", {"name": "per worker", "store_kind": "forms", "schema": SCHEMA}
    )
    pipeline = find_pipeline(user, project, name="per worker")
    assert resp["Location"] == f"/commcare/projects/{project.pk}/pipelines/{pipeline.id}/"
    assert pipeline.data["created_by"] == user.pk

    resp = client.post(
        f"/commcare/projects/{project.pk}/pipelines/{pipeline.id}/",
        {"action": "run", "name": "per worker", "store_kind": "forms", "schema": SCHEMA},
    )
    body = resp.content.decode()
    assert resp.status_code == 200 and "1 row" in body and "ann" in body and '<th class="p-2">forms</th>' in body


@pytest.mark.parametrize(
    "schema,message",
    [
        ("{not json", "not valid JSON"),
        ("[1, 2]", "must be a JSON object"),
        ('{"fields": []}', "list of fields"),
        ('{"fields": [{"name": "n", "path": "form.x", "aggregation": "count"}], "joins": [{"a": 1}]}', "join"),
    ],
)
def test_a_schema_that_cannot_run_is_refused_with_the_reason(client, schema, message):
    user = make_hq_user(client)
    project = add_project(user)
    resp = client.post(
        f"/commcare/projects/{project.pk}/pipelines/",
        {"name": "bad", "store_kind": "forms", "schema": schema},
        follow=True,
    )
    assert not list_pipelines(user, project) and message in resp.content.decode()


def test_a_duplicate_name_is_refused(client):
    user = make_hq_user(client)
    project = add_project(user)
    for _ in range(2):
        client.post(
            f"/commcare/projects/{project.pk}/pipelines/", {"name": "p", "store_kind": "forms", "schema": SCHEMA}
        )
    assert len(list_pipelines(user, project)) == 1


def test_pipelines_of_a_project_i_am_not_in_do_not_exist_for_me(client):
    make_hq_user(client)
    other = add_project(UserFactory(), "secret")
    pipeline = make_pipeline(other, name="p")
    assert client.get(f"/commcare/projects/{other.pk}/pipelines/").status_code == 404
    assert (
        client.post(
            f"/commcare/projects/{other.pk}/pipelines/", {"name": "x", "store_kind": "forms", "schema": SCHEMA}
        ).status_code
        == 404
    )
    assert client.get(f"/commcare/projects/{other.pk}/pipelines/{pipeline.id}/").status_code == 404
    assert client.post(f"/commcare/projects/{other.pk}/pipelines/{pipeline.id}/", {"action": "run"}).status_code == 404
    # and a pipeline id from one project does not open under another I do belong to
    mine = add_project(HQProject.objects.get(pk=other.pk).members.first().user, "mine")
    assert mine is not None


def test_a_pipeline_id_from_another_project_does_not_open_under_mine(client):
    user = make_hq_user(client)
    mine = add_project(user)
    other = add_project(UserFactory(), "secret")
    pipeline = make_pipeline(other, name="p")
    assert client.get(f"/commcare/projects/{mine.pk}/pipelines/{pipeline.id}/").status_code == 404


def test_only_its_author_or_an_admin_can_delete_a_pipeline(client):
    admin = UserFactory()
    project = add_project(admin)
    author = make_hq_user(client, username="a@example.org")
    HQProjectMember.objects.create(project=project, user=author, role="member")
    other_members_pipeline = make_pipeline(project, name="theirs", created_by=admin)
    mine = make_pipeline(project, name="mine", created_by=author)

    client.post(f"/commcare/projects/{project.pk}/pipelines/{other_members_pipeline.id}/", {"action": "delete"})
    assert find_pipeline(author, project, pipeline_id=other_members_pipeline.id) is not None
    client.post(f"/commcare/projects/{project.pk}/pipelines/{mine.id}/", {"action": "delete"})
    assert find_pipeline(author, project, pipeline_id=mine.id) is None


def test_a_project_i_have_not_joined_says_what_to_do_and_says_it_the_same_whether_or_not_it_exists(client):
    make_hq_user(client, domains=("demo",))
    stranger = UserFactory()
    theirs = add_project(stranger, "theirs")
    for path in (
        f"/commcare/projects/{theirs.pk}/",
        "/commcare/projects/999999/",
        f"/commcare/projects/{theirs.pk}/workflows/1/",
    ):
        resp = client.get(path)
        assert resp.status_code == 404, path
        body = resp.content.decode()
        assert "isn't one of your projects" in body and 'href="/commcare/"' in body, path
        assert "theirs" not in body  # nothing about the project leaks


# -- the layout ---------------------------------------------------------------


def test_a_person_with_a_connect_login_gets_the_standard_labs_layout_and_a_commcare_only_person_the_bare_one(client):
    from connect_labs.labs.models import UserConnectToken

    both = UserFactory()
    UserConnectToken.objects.create(
        user=both, access_token="c", refresh_token="r", expires_at=timezone.now() + timedelta(hours=1)
    )
    from connect_labs.labs.models import UserCCHQToken

    UserCCHQToken.objects.create(
        user=both, access_token="a", refresh_token="r", expires_at=timezone.now() + timedelta(hours=1)
    )
    client.force_login(both)
    with mock.patch(
        "connect_labs.hqdata.identity.fetch_identity",
        return_value={"username": "ann@example.org", "email": "", "name": "Ann", "domains": []},
    ):
        body = client.get("/commcare/").content.decode()
    assert 'id="labs-sidenav"' in body and 'data-testid="commcare-breadcrumb"' in body  # the standard chrome
    # CommCare is not a standing sidebar item: it appears there only while you are on a CommCare page.
    assert 'href="/commcare/"' in body.split('id="labs-sidenav"')[1].split("<main")[0]

    from django.test import Client

    only = Client()
    make_hq_user(only)
    bare = only.get("/commcare/").content.decode()
    assert 'id="labs-sidenav"' not in bare and 'data-testid="commcare-breadcrumb"' not in bare


def test_commcare_is_in_the_sidebar_only_on_commcare_pages_and_on_the_overview_as_a_card(client):
    from connect_labs.labs.models import UserCCHQToken, UserConnectToken

    user = UserFactory()
    for model in (UserConnectToken, UserCCHQToken):
        model.objects.create(
            user=user, access_token="t", refresh_token="r", expires_at=timezone.now() + timedelta(hours=1)
        )
    client.force_login(user)
    session = client.session
    session["labs_oauth"] = {"access_token": "t", "expires_at": (timezone.now() + timedelta(hours=1)).timestamp()}
    session.save()
    overview = client.get("/labs/overview/").content.decode()
    rail = overview.split('id="labs-sidenav"')[1].split("<main")[0]
    assert 'href="/commcare/"' not in rail  # not a standing item in the main menu
    assert 'href="/commcare/"' in overview.split("<main")[1]  # reached from the Labs overview instead
