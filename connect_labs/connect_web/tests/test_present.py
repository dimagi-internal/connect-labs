"""Present mode (present.py): Connect Web inside a phone frame for a laptop or projector."""

from __future__ import annotations

import pytest
from canopy_sdk.testing.built_once import built_once
from django.urls import reverse

from connect_labs.connect_web import present, service

pytestmark = pytest.mark.django_db


@built_once
def browser(client, staff, pool_worker):
    client.force_login(staff)
    service.check_out(staff, pool_worker)
    return client


def test_off_by_default_the_page_is_the_page(browser):
    response = browser.get(reverse("connect_web:inbox"))
    assert response.status_code == 200 and "cw-inbox-config" in response.content.decode()
    assert response["X-Frame-Options"] == "DENY"


def test_present_1_shows_the_phone_and_is_sticky_until_present_0(browser):
    inbox = reverse("connect_web:inbox")
    shell = browser.get(inbox + "?present=1&tab=activity")
    html = shell.content.decode()
    assert 'data-testid="cw-present-phone"' in html and "cw-inbox-config" not in html
    assert f'src="{inbox}?tab=activity&amp;cw_frame=1"' in html
    assert shell["Cache-Control"] == "no-store"
    # Sticky: another page, no parameter, is still shown in the phone.
    again = browser.get(reverse("connect_web:inbox_channel", args=["abc"]))
    assert 'data-testid="cw-present-phone"' in again.content.decode()
    # Off again.
    off = browser.get(inbox + "?present=0")
    assert "cw-inbox-config" in off.content.decode() and browser.session.get(present.SESSION_KEY) is None


@pytest.mark.parametrize("framed", [{"HTTP_SEC_FETCH_DEST": "iframe"}, {"QUERY_STRING": "cw_frame=1"}])
def test_the_phones_screen_is_the_ordinary_page_framable_by_labs_only(browser, framed):
    browser.get(reverse("connect_web:inbox") + "?present=1")
    response = browser.get(reverse("connect_web:inbox"), **framed)
    assert response.status_code == 200 and "cw-inbox-config" in response.content.decode()
    assert response["X-Frame-Options"] == "SAMEORIGIN"
    assert "frame-ancestors 'self'" in response.get("Content-Security-Policy-Report-Only", "") + response.get(
        "Content-Security-Policy", ""
    )


def test_present_mode_moves_the_worker_switch_off_the_phone(browser):
    inbox = reverse("connect_web:inbox")
    assert 'data-testid="cw-switch-worker"' in browser.get(inbox).content.decode()
    shell = browser.get(inbox + "?present=1").content.decode()
    assert 'data-testid="cw-present-switch-worker"' in shell and reverse("connect_web:workers") in shell
    framed = browser.get(inbox, HTTP_SEC_FETCH_DEST="iframe").content.decode()
    assert 'data-testid="cw-switch-worker"' not in framed
    assert 'data-testid="cw-webtools"' not in framed


def test_present_mode_shows_the_app_name_instead_of_the_pool_worker(browser):
    inbox = reverse("connect_web:inbox")
    plain = browser.get(inbox).content.decode()
    assert 'data-testid="cw-worker-name"' in plain
    browser.get(inbox + "?present=1")
    framed = browser.get(inbox, HTTP_SEC_FETCH_DEST="iframe").content.decode()
    # The phone shows only the app (the Inbox draws its own toolbar), never the pool worker.
    assert 'data-testid="cw-worker-name"' not in framed


def test_a_framed_page_is_not_framable_when_present_mode_is_off(browser):
    response = browser.get(reverse("connect_web:inbox"), HTTP_SEC_FETCH_DEST="iframe")
    assert response["X-Frame-Options"] == "DENY"


def test_every_page_route_is_presentable_and_no_api_route_is():
    from django.urls import resolve

    pages = [
        reverse("connect_web:home"),
        reverse("connect_web:workers"),
        reverse("connect_web:opportunities"),
        reverse("connect_web:opportunity", args=["7"]),
        reverse("connect_web:form_entry", args=["7", "learn"]),
        reverse("connect_web:inbox"),
        reverse("connect_web:inbox_channel", args=["c"]),
    ]
    for path in pages:
        assert getattr(resolve(path).func, "connect_web_presentable", False), path
    for path in (reverse("connect_web:api_messages"), reverse("connect_web:api_attachment", args=["c", "m", "a"])):
        assert not getattr(resolve(path).func, "connect_web_presentable", False), path


def test_a_signed_out_visitor_is_not_shown_the_phone(client):
    response = client.get(reverse("connect_web:inbox") + "?present=1")
    assert 'data-testid="cw-present-phone"' not in response.content.decode()


def test_frame_src_and_clean_path_drop_the_present_parameters(rf):
    request = rf.get("/connect-web/inbox/?present=1&tab=activity&cw_frame=1")
    assert present.frame_src(request) == "/connect-web/inbox/?tab=activity&cw_frame=1"
    assert present.clean_path(request) == "/connect-web/inbox/?tab=activity"
    assert present.clean_path(rf.get("/connect-web/?present=1")) == "/connect-web/"
