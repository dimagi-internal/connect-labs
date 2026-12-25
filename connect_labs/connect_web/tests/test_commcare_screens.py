"""The form page's CommCare screens (templates/connect_web/connect-default/form_entry.html): what the page
hands the player for CommCare's home screen, and nothing it shouldn't."""

import re

import pytest
from canopy_sdk.testing.built_once import built_once
from django.urls import reverse
from django.utils import timezone

from connect_labs.connect_web import cache as lcache
from connect_labs.connect_web import service

from . import fakes

OPP = fakes.OPP_UUID


@built_once
def acting(client, staff, pool_worker):
    client.force_login(staff)
    service.check_out(staff, pool_worker)
    return client


def _home(body: str) -> dict:
    tag = re.search(r'<div id="cw-cc-home"[^>]*>', body)
    assert tag, "the page carries the home screen's job card"
    return dict(re.findall(r'data-([a-z-]+)="([^"]*)"', tag.group(0)))


def _open(acting, monkeypatch, kind, **overrides):
    opp = fakes.opportunity(**overrides)
    monkeypatch.setattr(service, "get_opportunity", lambda s, oid: opp)
    response = acting.get(reverse("connect_web:form_entry", args=[OPP, kind]))
    assert response.status_code == 200
    return response.content.decode()


def test_the_home_screen_gets_the_job_card(acting, monkeypatch, pool_worker):
    home = _home(_open(acting, monkeypatch, "learn"))
    assert home["name"] == "Malaria nets"
    # StandardHomeActivityUIController: the card shows the short description and the end date.
    assert home["description"] == "Nets"
    assert home["end-date"] == "2026-12-31"
    assert home["user"] == pool_worker.display_name
    # A learn app's card has no daily visits row.
    assert home["visits-row"] == "" and home["daily-max"] == "" and home["visits-today"] == ""


CLAIMED = {"max_payments": 20, "date_claimed": "2026-11-05"}
RUNNING = {"end_date": "2099-12-31"}


def _deliveries(*dates):
    return {
        "max_payments": 20,
        "deliveries": [{"id": n, "status": "pending", "visit_date": d} for n, d in enumerate(dates)],
    }


def test_a_deliver_app_card_counts_todays_visits_from_the_progress_labs_holds(
    acting, monkeypatch, staff, pool_worker, servers
):
    """The opportunity page read delivery progress a moment ago: the card's "Daily Visits" uses it."""
    session = service.check_out(staff, pool_worker)  # the session the page acts in
    today = timezone.localdate().isoformat()
    lcache.remember(session, lcache.delivery_name(OPP), _deliveries(today, today, "2020-01-01"), lcache.DELIVERY_TTL)
    servers.requests.clear()
    home = _home(_open(acting, monkeypatch, "deliver", claim=CLAIMED, **RUNNING))
    assert home["visits-row"] == "1"
    assert home["daily-max"] == "5" and home["visits-today"] == "2"
    # Read from what labs holds: the page made no delivery progress call to Connect.
    assert not [r for r in servers.connect_calls() if "delivery_progress" in r.url.path]


def test_without_held_progress_the_page_does_not_wait_on_connect(acting, monkeypatch, servers):
    """Nothing cached: the count is left to the player (read after the screen is up), never fetched
    before the page is sent."""
    servers.requests.clear()
    home = _home(_open(acting, monkeypatch, "deliver", claim=CLAIMED, **RUNNING))
    assert home["visits-row"] == "1" and home["daily-max"] == "5" and home["visits-today"] == ""
    assert not [r for r in servers.connect_calls() if "delivery_progress" in r.url.path]


def test_no_daily_maximum_still_has_the_row(acting, monkeypatch):
    """No daily limit: Android shows "Visits Completed Today" (the player draws it from max 0)."""
    home = _home(_open(acting, monkeypatch, "deliver", claim=CLAIMED, daily_max_visits_per_user=None, **RUNNING))
    assert home["visits-row"] == "1" and home["daily-max"] == "0"


@pytest.mark.parametrize("overrides", [{"end_date": "2020-01-31"}, {"is_active": False, **RUNNING}])
def test_a_finished_job_has_no_visits_row(acting, monkeypatch, overrides):
    """ConnectJobRecord.isFinished (inactive, or no days left) hides the row."""
    home = _home(_open(acting, monkeypatch, "deliver", claim=CLAIMED, **overrides))
    assert home["visits-row"] == "" and home["daily-max"] == "" and home["visits-today"] == ""


def test_the_job_card_is_escaped_and_tells_nothing_about_the_app(acting, monkeypatch):
    body = _open(acting, monkeypatch, "learn", name='Nets "<b>" & co')
    assert 'data-name="Nets &quot;&lt;b&gt;&quot; &amp; co"' in body
    for secret in ("nets-learn", "learnapp123", "commcarehq.org"):
        assert secret not in body
