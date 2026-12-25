"""The app's media (images, audio, video, menu icons) through labs: `media.py` and `api.MediaView`.

What matters: a ``jr://`` path resolves only through the build the worker runs, to HQ's public
multimedia store on the same HQ server, with no credential; the type is labs' choice; big files
and other servers are refused; the browser can cache and revalidate without another HQ call.
"""

import pytest
from canopy_sdk.testing.built_once import built_once
from django.urls import reverse

from connect_labs.connect_web import media, service

from . import fakes

pytestmark = pytest.mark.django_db

OPP = fakes.OPP_UUID
NET = "jr://file/commcare/image/data/question1/net_hung_up.png"


@built_once
def acting(client, staff, pool_worker):
    client.force_login(staff)
    service.check_out(staff, pool_worker)
    return client


def get(client, path, kind="learn", **headers):
    url = reverse("connect_web:api_media", args=[OPP, kind])
    return client.get(url, {"path": path} if path is not None else {}, headers=headers)


def test_an_image_comes_from_the_workers_build_with_no_credential(acting, servers):
    response = get(acting, NET)
    assert response.status_code == 200, response.content
    assert (
        response.content == fakes.MEDIA_FILES[("CommCareImage", "7d14a64f451e74d2e41f2a367a5f27fd", "net_hung_up.png")]
    )
    assert response["Content-Type"] == "image/png"
    assert response["Cache-Control"] == f"private, max-age={media.BROWSER_MAX_AGE}"
    assert response["ETag"] == '"7d14a64f451e74d2e41f2a367a5f27fd"'
    assert response["X-Content-Type-Options"] == "nosniff"
    assert "sandbox" in response["Content-Security-Policy"]
    suite = [r for r in servers.requests if r.url.path.endswith("/media_suite.xml")]
    assert [r.url.path for r in suite] == [
        f"/a/nets-learn/apps/download/{fakes.BUILD_IDS['learnapp123']}/media_suite.xml"
    ]
    files = [r for r in servers.requests if r.url.path.startswith("/hq/multimedia/file/")]
    assert len(files) == 1 and "authorization" not in files[0].headers  # (the fake asserts it too)


def test_the_build_media_map_is_cached_and_a_revalidation_costs_no_hq_call(acting, servers):
    assert get(acting, NET).status_code == 200
    assert get(acting, "jr://file/commcare/image/module_icon.png").status_code == 200
    assert servers.media_suites_served == 1
    served = servers.media_files_served
    again = get(acting, NET, **{"If-None-Match": '"7d14a64f451e74d2e41f2a367a5f27fd"'})
    assert again.status_code == 304
    assert again.content == b""
    assert servers.media_files_served == served


def test_types_come_from_labs_not_hq(acting):
    audio = get(acting, "jr://file/commcare/audio/welcome.mp3")
    assert audio.status_code == 200 and audio["Content-Type"] == "audio/mpeg"
    svg = get(acting, "jr://file/commcare/image/logo.svg")
    # An SVG is served, but sandboxed and never sniffed: it can't run as a page on labs' origin.
    assert svg["Content-Type"] == "image/svg+xml"
    assert "sandbox" in svg["Content-Security-Policy"] and "default-src 'none'" in svg["Content-Security-Policy"]


def test_a_range_request_gets_part_of_the_file(acting):
    response = get(acting, "jr://file/commcare/audio/welcome.mp3", Range="bytes=0-9")
    assert response.status_code == 206
    assert response.content == b"ID3aaaaaaa"
    assert response["Content-Range"] == "bytes 0-9/100"


@pytest.mark.parametrize(
    "path",
    [
        None,
        "",
        "https://evil.example/x.png",
        "jr://file/../../etc/passwd",
        "jr://file/commcare/../../x.png",
        "jr://instance/casedb",
        "jr://file/commcare/image/x.png?a=b",
    ],
)
def test_anything_but_an_app_media_path_is_refused(acting, servers, path):
    response = get(acting, path)
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "INVALID_INPUT"
    assert not any(r.url.path.startswith("/hq/multimedia/") for r in servers.requests)


def test_a_path_not_in_the_build_or_on_another_server_is_a_404(acting, servers):
    assert get(acting, "jr://file/commcare/image/nope.png").status_code == 404
    # The map names a file on another server: never fetched.
    assert get(acting, "jr://file/commcare/image/elsewhere.png").status_code == 404
    assert not any(r.url.host == "evil.example" for r in servers.requests)


def test_an_oversized_media_list_is_not_read_into_memory(acting, servers, monkeypatch):
    monkeypatch.setattr(media, "MAX_SUITE_BYTES", 100)
    assert get(acting, NET).status_code == 404
    assert not any(r.url.path.startswith("/hq/multimedia/") for r in servers.requests)


def test_a_file_over_the_limit_is_refused(acting, settings):
    settings.CONNECT_WEB_MEDIA_PROXY_MAX_BYTES = 50
    response = get(acting, "jr://file/commcare/audio/welcome.mp3")
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "TOO_LARGE"


def test_deliver_media_needs_a_claim_like_the_rest_of_deliver(acting, servers):
    response = get(acting, NET, kind="deliver")
    assert response.status_code == 409
    assert not any(r.url.path.startswith("/hq/multimedia/") for r in servers.requests)


def test_without_a_checked_out_worker_nothing_is_served(client, staff, servers):
    client.force_login(staff)
    response = get(client, NET)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "NO_WORKER"


def test_the_player_is_told_where_media_lives(acting):
    response = acting.get(reverse("connect_web:form_entry", args=[OPP, "learn"]))
    assert response.status_code == 200
    config = response.context["player_config"]
    assert config["api"]["media"] == reverse("connect_web:api_media", args=[OPP, "learn"])


def test_parse_media_suite_keeps_only_this_hq_and_refuses_a_dtd():
    mapping = media.parse_media_suite(fakes.media_suite().encode(), "www.commcarehq.org")
    assert mapping[NET] == ("CommCareImage", "7d14a64f451e74d2e41f2a367a5f27fd", "net_hung_up.png")
    assert "jr://file/commcare/image/elsewhere.png" not in mapping
    assert media.parse_media_suite(fakes.media_suite().encode(), "eu.commcarehq.org") == {}
    evil = b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "b">]><suite/>'
    assert media.parse_media_suite(evil, "www.commcarehq.org") == {}
    assert media.parse_media_suite(b"not xml", "www.commcarehq.org") == {}


@pytest.mark.parametrize(
    "header,size,expected",
    [
        ("bytes=0-9", 100, (0, 9)),
        ("bytes=90-", 100, (90, 99)),
        ("bytes=-10", 100, (90, 99)),
        ("bytes=0-1000", 100, (0, 99)),
        ("bytes=100-", 100, None),
        ("bytes=5-1", 100, None),
        ("bytes=0-1,5-6", 100, None),
        ("items=0-1", 100, None),
        (None, 100, None),
    ],
)
def test_byte_range(header, size, expected):
    assert media.byte_range(header, size) == expected


def test_a_small_file_is_kept_so_the_next_worker_waits_on_no_hq_call(acting, servers):
    first = get(acting, NET)
    served = servers.media_files_served
    again = get(acting, NET)
    assert again.status_code == 200 and again.content == first.content
    assert servers.media_files_served == served


def test_a_file_past_the_cache_limit_is_fetched_each_time(acting, servers, monkeypatch):
    monkeypatch.setattr(media, "CACHE_MAX_BYTES", 1)
    get(acting, NET)
    served = servers.media_files_served
    assert get(acting, NET).status_code == 200
    assert servers.media_files_served == served + 1
