"""Connect Web messaging (messaging.py, inbox.py, the connect_web_messages_* tools).

Against the fake connect-id messaging API and a fake message server's key endpoint
(`fake_messaging`), plus labs' OWN key endpoint (`personalid_views.key`) for the case that matters
live: labs' backend asking labs for a channel key with the worker's PersonalID token.
"""

from __future__ import annotations

import base64
import json

import httpx
import pytest
from canopy_sdk.testing.built_once import built_once
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from django.db import connection
from django.test import Client
from django.urls import reverse

from connect_labs.connect_web import mcp_tools as tools
from connect_labs.connect_web import messaging, service
from connect_labs.connect_web.errors import ConnectWebError, GuardRefused, InvalidInput
from connect_labs.connect_web.models import ChannelMessage, MessageChannel, PoolWorker, WorkerNotification
from connect_labs.mcp.tool_registry import MCPToolError, get_tool
from connect_labs.messaging import crypto

from . import fakes

pytestmark = pytest.mark.django_db


@built_once
def session(staff, pool_worker):
    return service.check_out(staff, pool_worker)


@pytest.fixture
def fake(servers):
    return servers.messaging


def _messaging_calls(servers):
    return [r for r in servers.requests if r.url.path.startswith("/messaging/") or r.url.host == "keys.test"]


# -- the cipher: a known-answer vector and the Android app's framing ------------------------


def test_aes_256_gcm_known_answer_vector():
    """NIST GCM spec (McGrew & Viega) Test Case 14: AES-256, zero key, zero IV, one zero block."""
    key = base64.b64encode(bytes(32)).decode()
    sealed = {
        "ciphertext": base64.b64encode(bytes.fromhex("cea7403d4d606b6e074ec5d3baf39d18")).decode(),
        "tag": base64.b64encode(bytes.fromhex("d0d1c8a799996bf0265b98b5d48ab919")).decode(),
        "nonce": base64.b64encode(bytes(12)).decode(),
    }
    assert messaging._text_of(key, {"content": sealed}) == "\x00" * 16
    sealed["tag"] = base64.b64encode(bytes(16)).decode()
    assert messaging._text_of(key, {"content": sealed}) is None  # a tampered tag never decrypts


def test_the_android_apps_framing_round_trips():
    """commcare-core EncryptionUtils: base64(len(nonce) | nonce | ciphertext | tag), AES/GCM/NoPadding.

    ConnectMessagingMessageRecord.encrypt splits that into the {ciphertext, nonce, tag} PersonalID
    carries; what we send must be what the phone would build, and the other way round.
    """
    key = crypto.new_key()
    raw = base64.b64decode(key)
    # What the phone sends: EncryptionUtils.encrypt, then split.
    nonce = bytes(range(12))
    sealed = AESGCM(raw).encrypt(nonce, b"Habari, nimefika", None)
    framed = bytes([len(nonce)]) + nonce + sealed
    n = framed[0]
    from_phone = {
        "nonce": base64.b64encode(framed[1 : 1 + n]).decode(),
        "ciphertext": base64.b64encode(framed[1 + n : -16]).decode(),
        "tag": base64.b64encode(framed[-16:]).decode(),
    }
    assert messaging._text_of(key, {"content": from_phone}) == "Habari, nimefika"
    # What we send, re-framed as the phone's decrypt does it.
    ours = crypto.encrypt_text(key, "Asante")
    nonce_b, ct, tag = (base64.b64decode(ours[k]) for k in ("nonce", "ciphertext", "tag"))
    framed = bytes([len(nonce_b)]) + nonce_b + ct + tag
    assert AESGCM(raw).decrypt(framed[1 : 1 + framed[0]], framed[1 + framed[0] :], None) == b"Asante"


# -- syncing ---------------------------------------------------------------------------------


def test_a_sync_stores_channels_messages_and_notifications_then_acknowledges(session, fake):
    channel_id = fake.add_channel("Bednet Program")
    message_id = fake.add_message(channel_id, "Welcome to the program!")
    fake.add_notification("Payment received", "You were paid 6 USD", action="ccc_payment", opportunity_id="77")

    assert messaging.sync(session) is True

    channel = MessageChannel.objects.get(pool_worker=session.pool_worker, channel_id=channel_id)
    assert channel.name == "Bednet Program" and channel.consent
    assert channel.key == fake.keys[channel_id]  # fetched once from the channel's key_url
    assert fake.keys_served == 1
    stored = ChannelMessage.objects.get(channel=channel)
    assert stored.message_id == message_id and stored.direction == "in" and stored.acknowledged
    note = WorkerNotification.objects.get(pool_worker=session.pool_worker)
    assert (note.title, note.body, note.data["action"]) == ("Payment received", "You were paid 6 USD", "ccc_payment")
    # The phone's acknowledgements: notifications received, and the delivery receipt for the message.
    assert all(n["received"] for n in fake.notifications)
    assert fake.receipts == [message_id]


def test_nothing_is_stored_in_the_clear(session, fake):
    channel_id = fake.add_channel()
    fake.add_message(channel_id, "secret-plaintext-marker")
    messaging.sync(session)
    with connection.cursor() as cursor:
        cursor.execute("SELECT sealed FROM connect_web_channelmessage")
        sealed = [row[0] for row in cursor.fetchall()]
        cursor.execute("SELECT key FROM connect_web_messagechannel")
        keys = [row[0] for row in cursor.fetchall()]
    assert sealed and all("secret-plaintext-marker" not in s and "ciphertext" not in s for s in sealed)
    assert keys and fake.keys[channel_id] not in keys  # the channel key is encrypted at rest


def test_a_second_sync_inside_the_window_makes_no_call(session, fake, servers):
    fake.add_channel()
    assert messaging.sync(session) is True
    servers.requests.clear()
    assert messaging.sync(session) is False
    assert _messaging_calls(servers) == []
    assert messaging.sync(session, force=True) is True
    paths = [r.url.path for r in _messaging_calls(servers)]
    assert paths == ["/messaging/retrieve_notifications/", "/messaging/retrieve_messages/"]  # no key fetched again


def test_polls_read_the_database_between_syncs(session, fake, servers):
    channel_id = fake.add_channel()
    fake.add_message(channel_id, "One")
    first = messaging.poll(session)
    calls = len(_messaging_calls(servers))
    for _ in range(3):
        again = messaging.poll(session)
    assert len(_messaging_calls(servers)) == calls
    assert again["channels"] == first["channels"]
    assert again["unread"] == {"messages": 1, "notifications": 0}


def test_a_message_whose_notification_was_already_acknowledged_still_arrives(session, fake):
    """retrieve_messages carries what a phone acknowledged but never confirmed."""
    channel_id = fake.add_channel()
    fake.add_message(channel_id, "Sent while the phone was on", notify=False)
    messaging.sync(session)
    convo = messaging.conversation(session, channel_id)
    assert [m["text"] for m in convo["messages"]] == ["Sent while the phone was on"]


def test_a_sync_after_a_refused_token_signs_in_again_once(session, fake, servers):
    fake.add_channel()
    service.ensure_signed_in(session)
    servers.valid_access_tokens.clear()  # PersonalID forgot the token
    assert messaging.sync(session) is True
    assert len(servers.calls("/o/token/")) == 2


def test_a_sync_failure_never_fails_the_poll(session, fake, servers):
    channel_id = fake.add_channel()
    fake.add_message(channel_id, "Kept")
    messaging.sync(session)
    servers.force_status["/messaging/retrieve_notifications/"] = 503
    from django.core.cache import cache

    cache.clear()  # past the throttle
    out = messaging.poll(session)
    assert "sync_error" in out
    assert out["channels"][0]["last_message"]["preview"] == "Kept"


# -- reading -----------------------------------------------------------------------------------


def test_channels_list_unread_and_the_last_message_and_reading_marks_read(session, fake):
    quiet = fake.add_channel("Quiet program")
    busy = fake.add_channel("Busy program")
    fake.add_message(busy, "First")
    fake.add_message(busy, "Second, the latest one")
    messaging.sync(session)

    rows = messaging.list_channels(session)
    assert [r["name"] for r in rows] == ["Busy program", "Quiet program"]
    assert rows[0]["unread"] == 2 and rows[0]["last_message"]["preview"] == "Second, the latest one"
    assert rows[1]["last_message"] is None

    convo = messaging.conversation(session, busy)
    assert [m["text"] for m in convo["messages"]] == ["First", "Second, the latest one"]
    assert messaging.unread_counts(session)["messages"] == 0
    assert messaging.list_channels(session)[0]["unread"] == 0
    assert quiet


def test_a_channel_without_consent_gets_no_key_until_it_is_turned_on(session, fake):
    channel_id = fake.add_channel("Needs consent", consent=False)
    fake.add_message(channel_id, "Hello there")
    messaging.sync(session)
    assert fake.keys_served == 0
    convo = messaging.conversation(session, channel_id)
    assert convo["channel"]["consent"] is False and convo["channel"]["readable"] is False
    assert convo["messages"][0]["unreadable"] is True and convo["messages"][0]["text"] is None

    with pytest.raises(GuardRefused):
        messaging.send(session, channel_id, "Can I reply?")

    out = messaging.set_consent(session, channel_id, True)
    assert out["consent"] is True and out["readable"] is True
    assert fake.consent_calls == [(channel_id, True)] and fake.keys_served == 1
    assert messaging.conversation(session, channel_id)["messages"][0]["text"] == "Hello there"


def test_consent_is_kept_when_connect_id_could_not_tell_the_server(session, fake):
    channel_id = fake.add_channel(consent=True)
    messaging.sync(session)
    fake.consent_status = 500
    assert messaging.set_consent(session, channel_id, False)["consent"] is False
    assert MessageChannel.objects.get(channel_id=channel_id).consent is False


def test_a_key_server_that_refuses_is_reported_and_not_hammered(session, fake, servers):
    fake.key_status = 403
    channel_id = fake.add_channel()
    fake.add_message(channel_id, "Locked")
    messaging.sync(session)
    channel = MessageChannel.objects.get(channel_id=channel_id)
    assert channel.key == "" and "403" in channel.key_error
    servers.requests.clear()
    convo = messaging.conversation(session, channel_id)  # inside KEY_RETRY_SECONDS: no new key call
    assert not [r for r in servers.requests if r.url.host == "keys.test"]
    assert convo["channel"]["readable"] is False and convo["channel"]["key_problem"]


def test_only_an_https_key_url_is_called(session, fake, servers):
    fake.add_channel(key_url="http://keys.test/key/")
    messaging.sync(session)
    assert not [r for r in servers.requests if r.url.host == "keys.test"]
    assert "https" in MessageChannel.objects.get().key_error


def test_another_workers_channel_is_not_found(session, fake, other_staff):
    channel_id = fake.add_channel()
    messaging.sync(session)
    other = PoolWorker.objects.create(phone_number="+74260000002", display_name="Other", backup_code="1")
    theirs = service.check_out(other_staff, other)
    with pytest.raises(ConnectWebError) as err:
        messaging.conversation(theirs, channel_id)
    assert err.value.error_code == messaging.NO_CHANNEL


def test_notifications_deep_link_to_the_opportunity_tab(session, fake):
    fake.add_notification("Paid", "6 USD", action="ccc_payment", opportunity_uuid=fakes.OPP_UUID)
    fake.add_notification("Learning", "Module done", action="ccc_learn_progress", opportunity_id="77")
    fake.add_notification("New opportunities", "", action="ccc_opportunity_list")
    fake.add_notification("Hi", "Plain")
    messaging.sync(session)
    links = {n["title"]: n["link"] for n in messaging.list_notifications(session, mark_read=True)}
    assert links["Paid"] == f"/connect-web/opportunities/{fakes.OPP_UUID}/?tab=payments"
    assert links["Learning"] == "/connect-web/opportunities/77/?tab=learn"
    assert links["New opportunities"] == "/connect-web/opportunities/"
    assert links["Hi"] is None
    assert messaging.unread_counts(session)["notifications"] == 0


# -- sending -----------------------------------------------------------------------------------


def test_send_encrypts_with_the_channel_key_and_a_retry_is_not_sent_twice(session, fake):
    channel_id = fake.add_channel()
    messaging.sync(session)
    message_id = "0f5c2c39-0f2a-4d1d-9c55-8f0a5c3f1a11"
    out = messaging.send(session, channel_id, "  I reached house 4  ", message_id=message_id)
    assert out["status"] == "sent" and out["text"] == "I reached house 4" and out["direction"] == "out"
    assert fake.texts_from_worker(channel_id) == ["I reached house 4"]
    again = messaging.send(session, channel_id, "I reached house 4", message_id=message_id)
    assert again["message_id"] == message_id and len(fake.delivered_to_server) == 1
    assert [m["text"] for m in messaging.conversation(session, channel_id)["messages"]] == ["I reached house 4"]


def test_send_refuses_empty_and_too_long_text(session, fake):
    channel_id = fake.add_channel()
    messaging.sync(session)
    with pytest.raises(InvalidInput):
        messaging.send(session, channel_id, "   ")
    with pytest.raises(InvalidInput):
        messaging.send(session, channel_id, "x" * (messaging.MAX_TEXT + 1))
    assert fake.delivered_to_server == []


def test_a_failed_send_is_kept_as_failed_and_can_be_retried(session, fake, servers):
    channel_id = fake.add_channel()
    messaging.sync(session)
    servers.force_status["/messaging/send_message/"] = 500
    with pytest.raises(ConnectWebError):
        messaging.send(session, channel_id, "Try me", message_id="5d8f8a8e-1111-4c1c-8a8a-000000000001")
    assert ChannelMessage.objects.get(direction="out").status == "failed"
    del servers.force_status["/messaging/send_message/"]
    out = messaging.send(session, channel_id, "Try me", message_id="5d8f8a8e-1111-4c1c-8a8a-000000000001")
    assert out["status"] == "sent" and ChannelMessage.objects.filter(direction="out").count() == 1


# -- attachments -------------------------------------------------------------------------------


def test_an_attachment_is_fetched_decrypted_and_capped(session, fake, monkeypatch):
    channel_id = fake.add_channel()
    picture = b"\x89PNG\r\n\x1a\n" + b"p" * 500
    message_id = fake.add_message(channel_id, "", attachments=[("photo.png", "image/png", picture)])
    messaging.sync(session)
    msg = messaging.conversation(session, channel_id)["messages"][0]
    assert msg["text"] == "" and msg["attachments"][0]["name"] == "photo.png"
    content, meta = messaging.attachment(session, channel_id, message_id, msg["attachments"][0]["id"])
    assert content == picture and meta["type"] == "image/png"

    monkeypatch.setattr(messaging, "MAX_ATTACHMENT_BYTES", 100)
    with pytest.raises(InvalidInput):
        messaging.attachment(session, channel_id, message_id, msg["attachments"][0]["id"])


def _attachment_fetches(servers):
    return [r for r in servers.requests if "/attachments/" in r.url.path]


def test_an_attachment_is_fetched_once_and_cached_only_as_ciphertext(session, fake, servers):
    from connect_labs.connect_web import cache as lcache

    channel_id = fake.add_channel()
    picture = b"\x89PNG\r\n\x1a\n" + b"p" * 500
    message_id = fake.add_message(channel_id, "", attachments=[("photo.png", "image/png", picture)])
    messaging.sync(session)
    attachment_id = messaging.conversation(session, channel_id)["messages"][0]["attachments"][0]["id"]

    first, _ = messaging.attachment(session, channel_id, message_id, attachment_id)
    second, _ = messaging.attachment(session, channel_id, message_id, attachment_id)
    assert first == second == picture
    assert len(_attachment_fetches(servers)) == 1
    stored = lcache.get_attachment(session.pool_worker_id, message_id, attachment_id)
    assert stored == fake.attachments[(message_id, attachment_id)] and picture not in stored


def test_an_attachment_is_served_when_the_cache_is_down(session, fake, monkeypatch):
    from connect_labs.connect_web import cache as lcache

    class Down:
        def __getattr__(self, name):
            raise ConnectionError("cache down")

    channel_id = fake.add_channel()
    message_id = fake.add_message(channel_id, "", attachments=[("photo.png", "image/png", b"pic")])
    messaging.sync(session)
    attachment_id = messaging.conversation(session, channel_id)["messages"][0]["attachments"][0]["id"]
    monkeypatch.setattr(lcache, "django_cache", Down())
    assert messaging.attachment(session, channel_id, message_id, attachment_id)[0] == b"pic"


# -- cards (connect-id format: card-html) --------------------------------------------------------

CARD = b"<!doctype html><html><body style='margin:0'><h1>Paid: 6 USD</h1><script>alert(1)</script></body></html>"


def _card_message(fake, caption="Here is where your payments stand."):
    channel_id = fake.add_channel()
    message_id = fake.add_message(
        channel_id, caption, attachments=[("index.html", "text/html", CARD)], message_format="card-html"
    )
    return channel_id, message_id


def test_a_card_message_names_its_page_and_its_caption_is_the_text(session, fake):
    channel_id, _ = _card_message(fake)
    messaging.sync(session)
    msg = messaging.conversation(session, channel_id)["messages"][0]
    assert msg["format"] == "card-html" and msg["text"] == "Here is where your payments stand."
    assert msg["card"] == {"attachment_id": msg["attachments"][0]["id"]}
    last = messaging.list_channels(session)[0]["last_message"]
    assert last["kind"] == "card" and last["preview"] == "Here is where your payments stand."


def test_a_card_without_a_caption_previews_as_a_card(session, fake):
    channel_id, _ = _card_message(fake, caption="")
    messaging.sync(session)
    assert messaging.conversation(session, channel_id)["messages"][0]["text"] == ""
    assert messaging.list_channels(session)[0]["last_message"]["preview"] == "Card"


def test_only_a_card_messages_index_html_is_its_page(session, fake):
    channel_id = fake.add_channel()
    fake.add_message(channel_id, "A file", attachments=[("index.html", "text/html", CARD)])  # format: attachment
    fake.add_message(
        channel_id, "No page", attachments=[("other.html", "text/html", CARD)], message_format="card-html"
    )
    fake.add_message(channel_id, "Plain")
    messaging.sync(session)
    messages = messaging.conversation(session, channel_id)["messages"]
    assert [m["card"] for m in messages] == [None, None, None]
    assert messages[-1]["format"] == "" and messaging.list_channels(session)[0]["last_message"]["kind"] == "text"


def test_a_cards_page_is_served_sandboxed_with_only_the_height_script(browser, session, fake):
    from connect_labs.connect_web import inbox

    channel_id, message_id = _card_message(fake)
    messaging.sync(session)
    card_id = messaging.conversation(session, channel_id)["messages"][0]["card"]["attachment_id"]
    response = browser.get(reverse("connect_web:api_attachment", args=[channel_id, message_id, card_id]))
    assert response.status_code == 200 and response["Content-Type"] == "text/html; charset=utf-8"
    assert response.content.startswith(CARD) and inbox.CARD_HEIGHT_SCRIPT.encode() in response.content
    policy = response["Content-Security-Policy"]
    assert policy.startswith("sandbox allow-scripts;") and "allow-same-origin" not in policy
    assert "default-src 'none'" in policy and "frame-ancestors 'self'" in policy
    # The card's own <script> never runs: only the height script, by its hash.
    digest = base64.b64encode(__import__("hashlib").sha256(inbox.CARD_HEIGHT_SCRIPT.encode()).digest()).decode()
    assert f"script-src 'sha256-{digest}';" in policy and "unsafe-inline' " not in policy.split("style-src")[0]
    assert response["X-Frame-Options"] == "SAMEORIGIN" and response["X-Content-Type-Options"] == "nosniff"
    assert "Content-Security-Policy-Report-Only" not in response


def test_an_html_file_that_is_not_a_card_still_downloads(browser, session, fake):
    channel_id = fake.add_channel()
    message_id = fake.add_message(channel_id, "A file", attachments=[("index.html", "text/html", CARD)])
    messaging.sync(session)
    att = messaging.conversation(session, channel_id)["messages"][0]["attachments"][0]
    response = browser.get(reverse("connect_web:api_attachment", args=[channel_id, message_id, att["id"]]))
    assert response["Content-Type"] == "application/octet-stream"
    assert response["Content-Disposition"].startswith("attachment")


def test_a_poll_queues_the_card_warm_at_most_once_per_window(session, fake, card_warms):
    messaging.poll(session)
    messaging.poll(session)
    assert card_warms == [(session.pk,)]


def test_the_card_warm_fetches_uncached_card_pages_only(session, fake, servers):
    from connect_labs.connect_web import cache as lcache
    from connect_labs.connect_web import tasks

    channel_id, first = _card_message(fake)
    second = fake.add_message(
        channel_id, "", attachments=[("index.html", "text/html", CARD)], message_format="card-html"
    )
    fake.add_message(channel_id, "A file", attachments=[("photo.png", "image/png", b"pic")])
    messaging.sync(session)
    cards = {
        m["message_id"]: m["card"]["attachment_id"]
        for m in messaging.conversation(session, channel_id)["messages"]
        if m["card"]
    }
    messaging.attachment(session, channel_id, first, cards[first])
    servers.requests.clear()

    assert tasks.warm_cards_task(session.pk) == 1
    assert [r.url.path.split("/")[3] for r in _attachment_fetches(servers)] == [second]
    assert (
        lcache.get_attachment(session.pool_worker_id, second, cards[second])
        == fake.attachments[(second, cards[second])]
    )
    assert tasks.warm_cards_task(session.pk) == 0
    servers.requests.clear()
    messaging.attachment(session, channel_id, second, cards[second])
    assert _attachment_fetches(servers) == []


def test_the_card_warm_caps_how_many_pages_it_fetches(session, fake, servers, monkeypatch):
    monkeypatch.setattr(messaging, "WARM_CARDS", 2)
    channel_id = fake.add_channel()
    for _ in range(3):
        fake.add_message(channel_id, "", attachments=[("index.html", "text/html", CARD)], message_format="card-html")
    messaging.sync(session)
    assert messaging.warm_cards(session) == 2


def test_the_card_warm_skips_a_gone_page_and_does_nothing_for_an_ended_session(session, fake, servers):
    from connect_labs.connect_web import tasks

    channel_id, gone = _card_message(fake)
    fake.add_message(channel_id, "", attachments=[("index.html", "text/html", CARD)], message_format="card-html")
    messaging.sync(session)
    for key in [k for k in fake.attachments if k[0] == gone]:
        del fake.attachments[key]
    assert messaging.warm_cards(session) == 1

    service.release(session)
    servers.requests.clear()
    assert tasks.warm_cards_task(session.pk) == 0
    assert _attachment_fetches(servers) == []


# -- labs' own key endpoint, as a message server Connect Web is a client of --------------------


def test_labs_own_key_endpoint_serves_its_key_to_labs_acting_with_the_workers_token(
    session, fake, servers, settings, monkeypatch
):
    """Labs is itself a message server; Connect Web asks it for a key exactly as the phone does."""
    from connect_labs.messaging.models import Address, TransportKind
    from connect_labs.workers.models import ConnectWorker

    settings.MESSAGING_ENABLED = True
    worker = ConnectWorker.objects.create(username=fakes.USERNAME, name="Pool One")
    address = Address.objects.create(
        worker=worker,
        transport=TransportKind.PERSONALID,
        channel_id="7a7d9f3e-2b1c-4b9a-9e0e-0d1c2b3a4f5e",
        channel_source="labs-program-501",
        channel_name="Bednet Program",
        program_id=501,
        key=crypto.new_key(),
    )

    def userinfo(request: httpx.Request) -> httpx.Response:
        if servers._bearer_ok(request):
            return httpx.Response(200, json={"sub": fakes.USERNAME.lower()})
        return httpx.Response(401)

    monkeypatch.setattr("connect_labs.messaging.transport.personalid.HTTP_TRANSPORT", httpx.MockTransport(userinfo))
    django_client = Client()

    def labs(request: httpx.Request) -> httpx.Response:
        response = django_client.post(
            request.url.path,
            data=request.content,
            content_type=request.headers["Content-Type"],
            HTTP_AUTHORIZATION=request.headers["Authorization"],
        )
        return httpx.Response(response.status_code, content=response.content)

    servers.extra_hosts["https://labs.test"] = labs
    fake.channels[address.channel_id] = {
        "channel_id": address.channel_id,
        "channel_source": "Bednet Program",
        "key_url": "https://labs.test/messaging/personalid/key/",
        "consent": True,
    }
    fake.keys[address.channel_id] = address.key
    fake.add_message(address.channel_id, "From labs itself")
    messaging.sync(session)
    assert MessageChannel.objects.get(channel_id=address.channel_id).key == address.key
    assert messaging.conversation(session, address.channel_id)["messages"][0]["text"] == "From labs itself"
    address.refresh_from_db()
    assert address.key_served_at is not None


# -- the pages and the JSON API ------------------------------------------------------------------


@built_once
def browser(client, staff):
    client.force_login(staff)
    return client


def test_the_api_needs_a_checked_out_worker(browser):
    response = browser.get(reverse("connect_web:api_messages"))
    assert response.status_code == 409 and response.json()["error"]["code"] == "NO_WORKER"


def test_the_inbox_api_end_to_end_without_a_token_or_key_in_any_response(browser, session, fake, servers):
    channel_id = fake.add_channel("Bednet Program")
    fake.add_message(channel_id, "Hello from the program")
    fake.add_notification("Paid", "6 USD", action="ccc_payment", opportunity_id="77")

    poll = browser.get(reverse("connect_web:api_messages"))
    assert poll.status_code == 200 and poll["Cache-Control"] == "no-store"
    body = poll.json()
    assert body["unread"] == {"messages": 1, "notifications": 1}
    assert body["channels"][0]["last_message"]["preview"] == "Hello from the program"

    convo = browser.get(reverse("connect_web:api_conversation", args=[channel_id])).json()
    assert convo["messages"][0]["text"] == "Hello from the program"

    sent = browser.post(
        reverse("connect_web:api_send", args=[channel_id]),
        data=json.dumps({"text": "Thanks!"}),
        content_type="application/json",
    )
    assert sent.status_code == 200 and sent.json()["message"]["status"] == "sent"
    assert fake.texts_from_worker(channel_id) == ["Thanks!"]

    off = browser.post(
        reverse("connect_web:api_consent", args=[channel_id]),
        data=json.dumps({"consent": False}),
        content_type="application/json",
    )
    assert off.json()["channel"]["consent"] is False

    notes = browser.get(reverse("connect_web:api_notifications")).json()
    assert notes["notifications"][0]["link"] == "/connect-web/opportunities/77/?tab=payments"
    assert notes["unread"]["notifications"] == 0

    missing = browser.get(reverse("connect_web:api_conversation", args=["not-a-channel"]))
    assert missing.status_code == 404

    everything = json.dumps([body, convo, sent.json(), off.json(), notes])
    for secret in ("pid-access", fake.keys[channel_id], "ciphertext", "key_url", "keys.test"):
        assert secret not in everything, secret


def test_a_post_needs_the_csrf_token(staff, session, fake):
    channel_id = fake.add_channel()
    client = Client(enforce_csrf_checks=True)
    client.force_login(staff)
    response = client.post(
        reverse("connect_web:api_send", args=[channel_id]), data='{"text": "x"}', content_type="application/json"
    )
    assert response.status_code == 403 and response.json()["error"]["code"] == "CSRF_FAILED"


def test_an_attachment_is_served_safely(browser, session, fake):
    channel_id = fake.add_channel()
    message_id = fake.add_message(
        channel_id,
        "Two files",
        attachments=[("photo.png", "image/png", b"\x89PNGdata"), ("page.html", "text/html", b"<script>x</script>")],
    )
    messaging.sync(session)
    atts = messaging.conversation(session, channel_id)["messages"][0]["attachments"]
    image = browser.get(reverse("connect_web:api_attachment", args=[channel_id, message_id, atts[0]["id"]]))
    assert image.status_code == 200 and image["Content-Type"] == "image/png" and image.content == b"\x89PNGdata"
    assert image["X-Content-Type-Options"] == "nosniff" and "sandbox" in image["Content-Security-Policy"]
    html = browser.get(reverse("connect_web:api_attachment", args=[channel_id, message_id, atts[1]["id"]]))
    assert html["Content-Type"] == "application/octet-stream" and html["Content-Disposition"].startswith("attachment")
    gone = browser.get(reverse("connect_web:api_attachment", args=[channel_id, message_id, "nope"]))
    assert gone.status_code == 404


def test_the_inbox_pages_render_with_their_config(browser, session):
    page = browser.get(reverse("connect_web:inbox"))
    assert page.status_code == 200
    html = page.content.decode()
    assert 'id="cw-inbox-config"' in html and "connect-web-inbox-bundle.js" in html
    assert "connect-web-badge-bundle.js" not in html  # the Inbox drives the badge itself
    # The Inbox draws the Android screens' own toolbars (Channels, Notifications): no bell there.
    assert 'data-testid="cw-inbox-link"' not in html
    channel = browser.get(reverse("connect_web:inbox_channel", args=["abc"]))
    assert '"channelId": "abc"' in channel.content.decode()


def test_every_page_with_a_worker_has_the_badge(browser, session):
    html = browser.get(reverse("connect_web:opportunities")).content.decode()
    assert "connect-web-badge-bundle.js" in html and "data-cw-inbox-badge" in html


def test_the_inbox_page_without_a_worker_goes_to_the_picker(browser):
    response = browser.get(reverse("connect_web:inbox"))
    assert response.status_code == 302 and response["Location"] == reverse("connect_web:workers")


def test_the_routes_the_client_builds_match():
    """static/connect_web/inbox/client.ts fixes INBOX_ROUTE and MESSAGES_API and builds the rest."""
    from pathlib import Path

    source = (Path(__file__).parents[2] / "static/connect_web/inbox/client.ts").read_text()
    base = reverse("connect_web:api_messages")
    assert f"export const MESSAGES_API = '{base}';" in source
    assert f"export const INBOX_ROUTE = '{reverse('connect_web:inbox')}';" in source
    assert reverse("connect_web:api_notifications") == f"{base}notifications/"
    assert reverse("connect_web:api_send", args=["c1"]) == f"{base}c1/send/"
    assert reverse("connect_web:api_consent", args=["c1"]) == f"{base}c1/consent/"
    assert reverse("connect_web:api_attachment", args=["c1", "m1", "a1"]) == f"{base}c1/m1/attachments/a1/"
    assert reverse("connect_web:inbox_channel", args=["c1"]) == f"{reverse('connect_web:inbox')}c1/"


# -- the MCP tools -------------------------------------------------------------------------------


TOOLS = {
    "connect_web_messages_channels": False,
    "connect_web_messages_read": False,
    "connect_web_messages_send": True,
    "connect_web_messages_consent": True,
}


def test_the_messaging_tools_are_registered_and_not_for_restricted_callers():
    from connect_labs.mcp import token_scopes
    from connect_labs.mcp import tools as _all  # noqa: F401

    for name, writes in TOOLS.items():
        spec = get_tool(name)
        assert spec is not None and spec.is_write == writes, name
    assert not set(TOOLS) & set(token_scopes.RESTRICTED_TOOLS)


@pytest.mark.parametrize("name", list(TOOLS))
def test_the_messaging_tools_refuse_someone_connect_web_is_not_open_to(name, outsider):
    args = {
        "connect_web_messages_read": {"channel": "x"},
        "connect_web_messages_send": {"channel": "x", "text": "hi"},
        "connect_web_messages_consent": {"channel": "x", "consent": True},
    }.get(name, {})
    with pytest.raises(MCPToolError) as err:
        get_tool(name).handler(user=outsider, **args)
    assert err.value.code == "PERMISSION_DENIED"


def test_the_messaging_tools_drive_a_conversation(staff, session, fake):
    channel_id = fake.add_channel("Bednet Program", consent=False)
    fake.add_message(channel_id, "Please confirm your visit")

    channels = tools.connect_web_messages_channels(staff)
    assert channels["channels"][0]["consent"] is False and channels["unread"]["messages"] == 1
    tools.connect_web_messages_consent(staff, "bednet program", True)  # by name
    read = tools.connect_web_messages_read(staff, channel_id)
    assert read["messages"][0]["text"] == "Please confirm your visit"
    sent = tools.connect_web_messages_send(staff, channel_id, "Confirmed")
    assert sent["message"]["status"] == "sent" and fake.texts_from_worker(channel_id) == ["Confirmed"]
    with pytest.raises(MCPToolError) as err:
        tools.connect_web_messages_read(staff, "no such channel")
    assert err.value.code == "NOT_FOUND"
    for result in (channels, read, sent):
        assert fake.keys[channel_id] not in json.dumps(result) and "pid-access" not in json.dumps(result)


# -- a poll never waits on connect-id once labs holds the worker's messages --------------------


def test_the_first_poll_syncs_in_the_request(session, fake, background_syncs):
    channel_id = fake.add_channel()
    fake.add_message(channel_id, "Hello")
    out = messaging.poll(session)
    assert out["syncing"] is False and background_syncs == []
    assert out["channels"][0]["last_message"]["preview"] == "Hello"


def test_a_later_poll_answers_from_labs_and_syncs_in_the_background(session, fake, monkeypatch):
    from django.core.cache import cache

    from connect_labs.connect_web import tasks

    channel_id = fake.add_channel()
    fake.add_message(channel_id, "Stored")
    messaging.poll(session)
    queued = []
    monkeypatch.setattr(tasks.sync_messages_task, "delay", lambda *args: queued.append(args))
    fake.add_message(channel_id, "New on connect-id")
    cache.clear()  # past the throttle
    out = messaging.poll(session)
    assert out["syncing"] is True and queued == [(session.pk,)]
    assert out["channels"][0]["last_message"]["preview"] == "Stored"
    tasks.sync_messages_task(*queued[0])
    assert messaging.poll(session)["channels"][0]["last_message"]["preview"] == "New on connect-id"


def test_a_background_sync_is_throttled_like_an_inline_one(session, fake, background_syncs):
    fake.add_message(fake.add_channel(), "Hello")
    messaging.poll(session)
    first = messaging.poll(session)
    second = messaging.poll(session)
    assert first["syncing"] is False and second["syncing"] is False
    assert background_syncs == []


def test_a_recovered_background_sync_clears_its_error(session, fake, servers):
    from django.core.cache import cache

    fake.add_message(fake.add_channel(), "Kept")
    messaging.sync(session)
    servers.force_status["/messaging/retrieve_notifications/"] = 503
    cache.clear()
    assert "sync_error" in messaging.poll(session)
    del servers.force_status["/messaging/retrieve_notifications/"]
    cache.delete(messaging._sync_key(session.pool_worker_id))
    assert "sync_error" not in messaging.poll(session)


def test_a_reply_shows_on_the_next_poll_while_the_worker_waits_for_it(session, fake, monkeypatch):
    from django.core.cache import cache

    from connect_labs.connect_web import tasks

    channel_id = fake.add_channel()
    fake.add_message(channel_id, "Earlier")
    messaging.poll(session)
    monkeypatch.setattr(tasks.sync_messages_task, "delay", lambda *args: None)  # the queue is slow
    messaging.poll(session)  # holds the usual throttle
    fake.add_message(channel_id, "The reply")
    messaging.refresh_for_reply(session)
    texts = [m["text"] for m in messaging.conversation(session, channel_id)["messages"]]
    assert texts[-1] == "The reply"
    fake.add_message(channel_id, "Too soon")
    messaging.refresh_for_reply(session)
    texts = [m["text"] for m in messaging.conversation(session, channel_id)["messages"]]
    assert texts[-1] == "The reply"
    cache.delete(f"{messaging._sync_key(session.pool_worker_id)}:awaiting")
    messaging.refresh_for_reply(session)
    texts = [m["text"] for m in messaging.conversation(session, channel_id)["messages"]]
    assert texts[-1] == "Too soon"


def test_a_channel_named_in_the_address_goes_to_its_own(browser, session):
    from connect_labs.connect_web.models import MessageChannel

    MessageChannel.objects.create(pool_worker=session.pool_worker, channel_id="ch-42", name="NTD Campaign Coach")
    response = browser.get(reverse("connect_web:inbox_channel", args=["ntd campaign coach"]))
    assert response.status_code == 302
    assert response["Location"] == reverse("connect_web:inbox_channel", args=["ch-42"])
    # Its own id, or one this worker has not got, is drawn as before.
    assert browser.get(reverse("connect_web:inbox_channel", args=["ch-42"])).status_code == 200
    assert browser.get(reverse("connect_web:inbox_channel", args=["abc"])).status_code == 200
