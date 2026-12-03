"""The player is warm before the worker's first tap: a checkout and an opportunity page queue a warm
(`service.schedule_player_warm`) that resolves the opportunity list, the app target and the
pre-start restore (`formplayer.warm_player`), so the first navigation calls neither Connect nor HQ
nor a restore.
"""

import json

import pytest
from django.urls import reverse

from connect_labs.connect_web import formplayer, service, tasks

from . import fakes

pytestmark = pytest.mark.django_db

OPP = fakes.OPP_UUID
CLAIM = {"max_payments": 20, "date_claimed": "2026-11-05"}
UNTOUCHED = {"total_modules": 2, "completed_modules": 0}


def _check_out(staff, pool_worker, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        return service.check_out(staff, pool_worker)


def _open_page(client, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        return client.get(reverse("connect_web:opportunity", args=[OPP]))


# -- scheduling -----------------------------------------------------------------------------------


def test_a_new_checkout_queues_one_warm_for_the_worker(
    staff, pool_worker, player_warms, django_capture_on_commit_callbacks
):
    session = _check_out(staff, pool_worker, django_capture_on_commit_callbacks)
    assert player_warms == [(session.pk, None)]

    _check_out(staff, pool_worker, django_capture_on_commit_callbacks)  # the worker already held: no new checkout
    service.release(session)
    _check_out(staff, pool_worker, django_capture_on_commit_callbacks)  # a new checkout within the window
    assert len(player_warms) == 1


def test_the_opportunity_page_queues_a_warm_for_its_app_once_per_window(
    client, staff, pool_worker, servers, player_warms, django_capture_on_commit_callbacks
):
    session = _check_out(staff, pool_worker, django_capture_on_commit_callbacks)
    client.force_login(staff)
    player_warms.clear()

    assert _open_page(client, django_capture_on_commit_callbacks).status_code == 200
    assert player_warms == [(session.pk, OPP)]
    _open_page(client, django_capture_on_commit_callbacks)
    assert len(player_warms) == 1

    # Once claimed, the page's app is the deliver app: a warm of its own.
    servers.opportunities = [fakes.opportunity(claim=CLAIM)]
    service.lcache.bump(session)
    _open_page(client, django_capture_on_commit_callbacks)
    assert player_warms == [(session.pk, OPP), (session.pk, OPP)]


def test_an_untouched_invite_page_queues_nothing(
    client, staff, pool_worker, servers, player_warms, django_capture_on_commit_callbacks
):
    servers.opportunities = [fakes.opportunity(learn_progress=UNTOUCHED)]
    _check_out(staff, pool_worker, django_capture_on_commit_callbacks)
    client.force_login(staff)
    player_warms.clear()

    _open_page(client, django_capture_on_commit_callbacks)
    assert player_warms == []


def test_a_broker_outage_never_fails_the_checkout(staff, pool_worker, monkeypatch, django_capture_on_commit_callbacks):
    def down(*args):
        raise ConnectionError("broker down")

    monkeypatch.setattr(tasks.warm_player_task, "delay", down)
    session = _check_out(staff, pool_worker, django_capture_on_commit_callbacks)
    assert session.is_open


# -- the warm -------------------------------------------------------------------------------------


def test_the_warm_resolves_the_target_and_syncs_a_claimed_opportunity(client, staff, pool_worker, servers):
    servers.opportunities = [fakes.opportunity(claim=CLAIM)]
    session = service.check_out(staff, pool_worker)

    assert tasks.warm_player_task(session.pk) == 1
    syncs = servers.formplayer.body_for("sync-db")
    assert [b["app_id"] for b in syncs] == [fakes.BUILD_IDS["deliverapp456"]]

    # The worker's first tap: no Connect call, no HQ call, no second restore.
    client.force_login(staff)
    before = len(servers.requests) - len(servers.formplayer.requests)
    response = client.post(
        reverse("connect_web:api_navigate", args=[OPP, "deliver"]),
        data=json.dumps({"selections": [], "start": True}),
        content_type="application/json",
    )
    assert response.status_code == 200
    assert len(servers.requests) - len(servers.formplayer.requests) == before
    assert [e for e, _ in servers.formplayer.bodies] == ["sync-db", "navigate_menu_start"]


def test_the_warm_opens_learn_once_learning_has_started(staff, pool_worker, servers):
    session = service.check_out(staff, pool_worker)

    assert tasks.warm_player_task(session.pk, OPP) == 1
    assert [b["app_id"] for b in servers.formplayer.body_for("sync-db")] == [fakes.BUILD_IDS["learnapp123"]]


def test_the_warm_skips_an_untouched_invite(staff, pool_worker, servers):
    servers.opportunities = [fakes.opportunity(learn_progress=UNTOUCHED)]
    session = service.check_out(staff, pool_worker)

    assert tasks.warm_player_task(session.pk) == 0
    assert servers.formplayer.bodies == []
    assert not [r for r in servers.requests if r.url.host == "www.commcarehq.org"]


def test_the_warm_is_capped(staff, pool_worker, servers):
    servers.opportunities = [
        fakes.opportunity(id=n, opportunity_id=f"{OPP[:-2]}{n:02d}", claim=CLAIM)
        for n in range(1, formplayer.MAX_WARM_OPPORTUNITIES + 3)
    ]
    session = service.check_out(staff, pool_worker)

    assert tasks.warm_player_task(session.pk) == formplayer.MAX_WARM_OPPORTUNITIES


def test_the_warm_does_nothing_for_an_ended_session(staff, pool_worker, servers):
    session = service.check_out(staff, pool_worker)
    service.release(session)

    assert tasks.warm_player_task(session.pk) == 0
    assert servers.requests == []


def test_the_warm_swallows_connect_hq_and_engine_errors(staff, pool_worker, servers, monkeypatch):
    session = service.check_out(staff, pool_worker)

    servers.profile_status = 500  # HQ can't say which build is released
    assert tasks.warm_player_task(session.pk) == 0

    servers.profile_status = 200
    servers.formplayer.responses["sync-db"] = (500, {"status": "error", "exception": "restore failed"})
    assert tasks.warm_player_task(session.pk) == 1  # the target is ready; the restore is the tap's

    servers.force_status["/api/opportunity/"] = 502
    service.lcache.bump(session)
    assert tasks.warm_player_task(session.pk) == 0
