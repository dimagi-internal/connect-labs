"""The form page's CommCare screens (templates/connect_web/connect-default/form_entry.html): what the page
hands the player for CommCare's home screen, and nothing it shouldn't."""

import re

import pytest
from django.urls import reverse

from connect_labs.connect_web import service

from . import fakes

OPP = fakes.OPP_UUID


@pytest.fixture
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
    assert home["daily-max"] == "" and home["visits-today"] == ""


def test_a_deliver_app_card_has_the_daily_maximum(acting, monkeypatch):
    body = _open(
        acting,
        monkeypatch,
        "deliver",
        claim={"max_payments": 20, "date_claimed": "2026-11-05"},
        visits_today=2,
    )
    home = _home(body)
    assert home["daily-max"] == "5" and home["visits-today"] == "2"


def test_the_job_card_is_escaped_and_tells_nothing_about_the_app(acting, monkeypatch):
    body = _open(acting, monkeypatch, "learn", name='Nets "<b>" & co')
    assert 'data-name="Nets &quot;&lt;b&gt;&quot; &amp; co"' in body
    for secret in ("nets-learn", "learnapp123", "commcarehq.org"):
        assert secret not in body
