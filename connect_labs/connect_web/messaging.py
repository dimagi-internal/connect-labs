"""PersonalID messaging and notifications for Connect Web: labs' backend is the worker's phone.

The Android app is a *client* of PersonalID messaging, and so is this. It works with ANY message
server (labs itself, Open Chat Studio, Connect): connect-id lists the worker's channels, each with
the ``key_url`` of the server that owns it; the channel's AES-256-GCM key is fetched from that URL
with the worker's PersonalID token; messages are decrypted and encrypted here. **The browser never
sees a token, a channel key or a ciphertext** — only text labs decrypted for the checked-out worker.

The calls, checked against connect-id ``messaging/views.py`` and the Android app
(``PushNotificationApiHelper.kt``, ``ApiPersonalId.java``), all with the worker's bearer token:

* ``GET /messaging/retrieve_notifications/`` → ``{notifications[], channels[]}``. A ``MESSAGING``
  notification carries its message (``message_id, channel, ciphertext, tag, nonce, timestamp``,
  plus ``rich_text``/``attachments``/``expires_at`` for a rich one); any other is a Connect
  notification (``title, body, action, opportunity_id, ...``). connect-id returns only what has
  not been acknowledged, so — like the phone — labs keeps what it was given
  (`models.MessageChannel`, `ChannelMessage`, `WorkerNotification`) and then acknowledges it with
  ``POST /messaging/update_notification_received/ {notifications: [ids]}``.
* ``GET /messaging/retrieve_messages/`` → ``{channels[], messages[]}``: messages still PENDING
  (e.g. a phone acknowledged the notification but never confirmed the message). Merged the same way.
* ``POST /messaging/update_received/ {messages: [ids]}``: the delivery receipt the message server
  hears on its ``callback_url``.
* ``POST /messaging/update_consent/ {channel, consent}``.
* ``POST /messaging/send_message/ {channel, content{ciphertext,nonce,tag}, timestamp, message_id}``
  (connect-id forwards it to the server's ``delivery_url``).
* ``GET /messaging/messages/<message>/attachments/<attachment>/``: ``nonce + ciphertext + tag``.
* ``POST <key_url>`` form ``channel_id`` → ``{key}`` (the message server checks the token with
  PersonalID's userinfo, so a key is served only to the channel's own worker).

**Storage.** Messages are stored as the ciphertext PersonalID relayed, encrypted again at rest
(`EncryptedTextField`); the channel key is stored encrypted at rest on the channel row; nothing is
put in Redis but a sync throttle. Plaintext exists only in the response to a read. Nothing here
logs a message's text, a key or a token.

**Polling, not push.** The web has no FCM; the Inbox polls `poll`. A sync with connect-id runs at
most once every `SYNC_MIN_SECONDS` per worker (`cache.add` throttle); polls in between read the
database. A failed sync never fails a read: the stored inbox is returned with the error.
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import uuid as uuid_lib
from collections.abc import Callable
from datetime import timezone as dt_timezone
from typing import Any, TypeVar
from urllib.parse import urlsplit

import httpx
from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Count, Q
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.views.decorators.debug import sensitive_variables

from connect_labs.messaging import crypto

from . import cache as lcache
from . import http, service
from .errors import ConnectWebError, GuardRefused, InvalidInput, MessageServerError, PersonalIDError, ServiceError
from .models import ChannelMessage, MessageChannel, WorkerNotification, WorkerSession

logger = logging.getLogger(__name__)

T = TypeVar("T")

#: A sync with connect-id runs at most this often per worker; polls in between read the database.
SYNC_MIN_SECONDS = 10
#: A failed key fetch is not tried again for this long (each one is a call to the message server).
KEY_RETRY_SECONDS = 60
#: The longest text a worker may send (the Android app's limit for a message).
MAX_TEXT = 4000
#: An attachment is at most 2.5 MiB (connect-id ``MAX_ATTACHMENT_BYTES``) plus nonce and tag.
MAX_ATTACHMENT_BYTES = 2_621_440 + crypto.NONCE_BYTES + crypto.TAG_BYTES
#: How many messages a conversation read returns (the newest).
CONVERSATION_LIMIT = 200
#: The most card pages one `warm_cards` run fetches, and how many recent messages it looks through.
WARM_CARDS = 20
WARM_SCAN = 200
#: How much of the last message a channel row shows.
PREVIEW_CHARS = 120
MESSAGING = "MESSAGING"
#: A card (connect-id ``format: card-html``): a small web page the app shows inline in the
#: conversation. Its entry is the attachment named ``index.html``; the text is its caption.
CARD_HTML = "card-html"
CARD_ENTRY = "index.html"

#: Connect's notification actions (Android ``ConnectConstants.CCC_DEST_*``) → the opportunity tab.
ACTION_TABS = {
    "ccc_opportunity_summary_page": "about",
    "ccc_generic_opportunity": "about",
    "ccc_learn_progress": "learn",
    "ccc_delivery_progress": "deliver",
    "ccc_payment": "payments",
    "ccc_payment_info_confirmation": "payments",
}
#: Fields of a notification that are its envelope, not its data.
_ENVELOPE = {"notification_id", "notification_type", "timestamp", "title", "body"}

NO_CHANNEL = "NO_CHANNEL"
NO_CONSENT = "NO_CONSENT"
NO_CHANNEL_KEY = "NO_CHANNEL_KEY"
EMPTY_MESSAGE = "EMPTY_MESSAGE"
MESSAGE_TOO_LONG = "MESSAGE_TOO_LONG"
ATTACHMENT_TOO_LARGE = "ATTACHMENT_TOO_LARGE"
ATTACHMENT_GONE = "ATTACHMENT_GONE"


def _base() -> str:
    return settings.PERSONALID_SERVER_URL.rstrip("/")


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _as_worker(session: WorkerSession, call: Callable[[str], T]) -> T:
    """Run a call with the worker's PersonalID token; on a 401, sign in again and retry once."""
    token = service.ensure_signed_in(session)
    try:
        return call(token)
    except ServiceError as exc:
        if exc.status != 401:
            raise
    service._drop_access_token(session, token)
    return call(service.ensure_signed_in(session))


def _when(value) -> Any:
    parsed = parse_datetime(str(value)) if value else None
    if parsed is None:
        return timezone.now()
    if timezone.is_naive(parsed):
        parsed = timezone.make_aware(parsed, dt_timezone.utc)
    return parsed


# ---------------------------------------------------------------------------
# Syncing with connect-id
# ---------------------------------------------------------------------------


def _sync_key(worker_pk: int) -> str:
    return f"{lcache.PREFIX}:msgsync:{worker_pk}"


def sync(session: WorkerSession, *, force: bool = False) -> bool:
    """Fetch what connect-id has for the worker, store it, acknowledge it. False when throttled.

    Raises a `ConnectWebError` if connect-id could not be read; what was stored stays stored.
    """
    worker = session.pool_worker
    got = lcache.add(_sync_key(worker.pk), 1, SYNC_MIN_SECONDS)
    if got is False and not force:
        return False

    def read(path: str) -> Callable[[str], dict]:
        def call(token: str) -> dict:
            response = http.request(
                "GET", f"{_base()}{path}", PersonalIDError, log_name="messaging.retrieve", headers=_bearer(token)
            )
            body = http.json_or_none(response)
            return body if isinstance(body, dict) else {}

        return call

    notes = _as_worker(session, read("/messaging/retrieve_notifications/"))
    pending = _as_worker(session, read("/messaging/retrieve_messages/"))

    channels = [c for c in (notes.get("channels") or []) + (pending.get("channels") or []) if isinstance(c, dict)]
    messages, notifications = [], []
    for item in notes.get("notifications") or []:
        if not isinstance(item, dict):
            continue
        if item.get("notification_type") == MESSAGING or (item.get("message_id") and item.get("ciphertext")):
            messages.append(item)
        else:
            notifications.append(item)
    messages += [m for m in pending.get("messages") or [] if isinstance(m, dict)]

    by_channel = _store_channels(worker, channels)
    new_inbound = _store_messages(worker, by_channel, messages)
    _store_notifications(worker, notifications)
    logger.info(
        "connect_web messaging: synced worker %s: %d channels, %d new messages, %d notifications",
        worker.pk,
        len(by_channel),
        len(new_inbound),
        len(notifications),
    )

    seen = [
        str(n["notification_id"])
        for n in notes.get("notifications") or []
        if isinstance(n, dict) and n.get("notification_id")
    ]
    _acknowledge(session, seen)
    _confirm_received(session, worker)
    _fetch_missing_keys(session)
    return True


def _store_channels(worker, channels: list[dict]) -> dict[str, MessageChannel]:
    existing = {c.channel_id: c for c in MessageChannel.objects.filter(pool_worker=worker)}
    for item in channels:
        channel_id = str(item.get("channel_id") or "").strip()[:64]
        if not channel_id:
            continue
        fields = {
            "name": str(item.get("channel_source") or item.get("channel_name") or "")[:255],
            "key_url": str(item.get("key_url") or "")[:500],
            "consent": bool(item.get("consent")),
        }
        row = existing.get(channel_id)
        if row is None:
            row, _ = MessageChannel.objects.get_or_create(pool_worker=worker, channel_id=channel_id, defaults=fields)
            existing[channel_id] = row
        elif any(getattr(row, k) != v for k, v in fields.items()):
            for k, v in fields.items():
                setattr(row, k, v)
            row.save(update_fields=[*fields, "updated_at"])
    return existing


def _sealed_of(item: dict) -> dict:
    sealed = {"content": {k: item.get(k) for k in ("ciphertext", "tag", "nonce")}}
    if "rich_text" in item:
        sealed["rich_text"] = item.get("rich_text")
    if item.get("format"):
        sealed["format"] = str(item["format"])[:50]
    return sealed


def _store_messages(worker, by_channel: dict[str, MessageChannel], messages: list[dict]) -> list[str]:
    """Store messages not seen before; returns their ids."""
    new = []
    for item in messages:
        message_id = str(item.get("message_id") or "").strip()[:64]
        channel_id = str(item.get("channel") or "").strip()[:64]
        if not (message_id and channel_id):
            continue
        channel = by_channel.get(channel_id)
        if channel is None:
            channel, _ = MessageChannel.objects.get_or_create(
                pool_worker=worker,
                channel_id=channel_id,
                defaults={"name": str(item.get("channel_name") or "")[:255]},
            )
            by_channel[channel_id] = channel
        attachments = [
            {
                "id": str(a.get("id") or "")[:64],
                "name": str(a.get("name") or "")[:255],
                "type": str(a.get("type") or "application/octet-stream")[:255],
                "size": int(a.get("size") or 0) if str(a.get("size") or "0").isdigit() else 0,
            }
            for a in item.get("attachments") or []
            if isinstance(a, dict) and a.get("id")
        ]
        timestamp = _when(item.get("timestamp"))
        try:
            with transaction.atomic():
                ChannelMessage.objects.create(
                    channel=channel,
                    message_id=message_id,
                    direction=ChannelMessage.IN,
                    timestamp=timestamp,
                    sealed=json.dumps(_sealed_of(item)),
                    attachments=attachments,
                    expires_at=parse_datetime(str(item["expires_at"])) if item.get("expires_at") else None,
                    status=ChannelMessage.RECEIVED,
                )
        except IntegrityError:
            continue  # already stored (two syncs at once, or retrieve_messages repeating a notification)
        new.append(message_id)
        if channel.last_message_at is None or timestamp > channel.last_message_at:
            channel.last_message_at = timestamp
            MessageChannel.objects.filter(pk=channel.pk).update(last_message_at=timestamp)
    return new


def _store_notifications(worker, notifications: list[dict]) -> None:
    for item in notifications:
        notification_id = str(item.get("notification_id") or "").strip()[:64]
        if not notification_id:
            continue
        data = {k: v for k, v in item.items() if k not in _ENVELOPE and isinstance(v, str | int | float | bool)}
        WorkerNotification.objects.get_or_create(
            pool_worker=worker,
            notification_id=notification_id,
            defaults={
                "notification_type": str(item.get("notification_type") or "")[:32],
                "title": str(item.get("title") or "")[:500],
                "body": str(item.get("body") or "")[:5000],
                "data": data,
                "timestamp": _when(item.get("timestamp")),
            },
        )


def _post_json(session: WorkerSession, path: str, payload: dict, log_name: str) -> httpx.Response:
    return _as_worker(
        session,
        lambda token: http.request(
            "POST", f"{_base()}{path}", PersonalIDError, log_name=log_name, json=payload, headers=_bearer(token)
        ),
    )


def _acknowledge(session: WorkerSession, notification_ids: list[str]) -> None:
    """Tell connect-id the notifications arrived (best effort: unacknowledged ones come again)."""
    if not notification_ids:
        return
    try:
        _post_json(
            session,
            "/messaging/update_notification_received/",
            {"notifications": notification_ids},
            "messaging.ack_notifications",
        )
    except ServiceError as exc:
        if exc.status != 404:  # 404: nothing left to mark (another client did)
            logger.info("connect_web messaging: acknowledging notifications failed: %s", exc)


def _confirm_received(session: WorkerSession, worker) -> None:
    """The delivery receipt for inbound messages not yet confirmed (best effort, retried next sync)."""
    ids = list(
        ChannelMessage.objects.filter(
            channel__pool_worker=worker, direction=ChannelMessage.IN, acknowledged=False
        ).values_list("message_id", flat=True)[:200]
    )
    if not ids:
        return
    try:
        _post_json(session, "/messaging/update_received/", {"messages": ids}, "messaging.update_received")
    except ServiceError as exc:
        if exc.status != 404:
            logger.info("connect_web messaging: confirming receipt failed: %s", exc)
            return
    ChannelMessage.objects.filter(channel__pool_worker=worker, message_id__in=ids).update(acknowledged=True)


# ---------------------------------------------------------------------------
# Channel keys
# ---------------------------------------------------------------------------


def _check_key_url(url: str) -> str:
    parts = urlsplit(url or "")
    if parts.scheme != "https" or not parts.hostname:
        raise MessageServerError("The channel's key server address isn't an https URL", error_code=NO_CHANNEL_KEY)
    return url


@sensitive_variables("token", "body", "response", "key")
def _request_key(url: str, channel_id: str, token: str) -> str:
    response = http.request(
        "POST",
        url,
        MessageServerError,
        log_name="messaging.key",
        data={"channel_id": channel_id},
        headers=_bearer(token),
    )
    body = http.json_or_none(response)
    key = body.get("key") if isinstance(body, dict) else None
    try:
        if not isinstance(key, str) or len(base64.b64decode(key, validate=True)) != crypto.KEY_BYTES:
            raise ValueError
    except (ValueError, binascii.Error):
        raise MessageServerError(
            "The message server sent no usable channel key", status=response.status_code
        ) from None
    return key


def channel_key(session: WorkerSession, channel: MessageChannel, *, force: bool = False) -> str | None:
    """The channel's key: the stored one, else fetched from its message server. None if it can't be had."""
    if channel.key and not force:
        return channel.key
    retry_key = f"{lcache.PREFIX}:msgkey:{channel.pk}"
    if not force and lcache.add(retry_key, 1, KEY_RETRY_SECONDS) is False:
        return None
    try:
        url = _check_key_url(channel.key_url)
        key = _as_worker(session, lambda token: _request_key(url, channel.channel_id, token))
    except ConnectWebError as exc:
        reason = str(exc)[:255]
        MessageChannel.objects.filter(pk=channel.pk).update(key_error=reason, updated_at=timezone.now())
        channel.key_error = reason
        logger.info("connect_web messaging: no key for channel %s: %s", channel.pk, exc)
        return None
    lcache.delete(retry_key)
    channel.key, channel.key_fetched_at, channel.key_error = key, timezone.now(), ""
    channel.save(update_fields=["key", "key_fetched_at", "key_error", "updated_at"])
    return key


def _fetch_missing_keys(session: WorkerSession) -> None:
    for channel in MessageChannel.objects.filter(pool_worker=session.pool_worker, consent=True, key="")[:5]:
        channel_key(session, channel)


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------


@sensitive_variables("key", "sealed")
def _text_of(key: str | None, sealed: dict) -> str | None:
    """The message's text, or None if it can't be read (no key yet, or it doesn't decrypt)."""
    if not key:
        return None
    rich = sealed.get("rich_text")
    try:
        if isinstance(rich, dict):
            return crypto.decrypt_text(key, rich)
        if rich == "":
            return ""  # attachments only
        return crypto.decrypt_text(key, sealed.get("content") or {})
    except crypto.DecryptionError:
        return None


def _card_entry(message: ChannelMessage, sealed: dict | None = None) -> dict | None:
    """A card message's page (its ``index.html`` attachment), or None if the message isn't a card."""
    sealed = message.get_sealed() if sealed is None else sealed
    if sealed.get("format") != CARD_HTML:
        return None
    return next(
        (a for a in message.attachments or [] if str(a.get("name") or "").lower() == CARD_ENTRY and a.get("id")),
        None,
    )


def _message_out(channel: MessageChannel, message: ChannelMessage) -> dict[str, Any]:
    sealed = message.get_sealed()
    text = _text_of(channel.key, sealed)
    expired = bool(message.expires_at and message.expires_at <= timezone.now())
    entry = _card_entry(message, sealed)
    return {
        "message_id": message.message_id,
        "direction": message.direction,
        "text": text,
        "unreadable": text is None,
        "timestamp": message.timestamp.isoformat(),
        "status": message.status,
        "error": message.error,
        "expired": expired,
        "format": str(sealed.get("format") or ""),
        # The card's page, shown inline by the Inbox from the attachment endpoint (sandboxed).
        "card": {"attachment_id": entry["id"]} if entry else None,
        "attachments": [dict(a) for a in message.attachments or []],
    }


def _channel_out(channel: MessageChannel, unread: int, last: ChannelMessage | None) -> dict[str, Any]:
    last_out = None
    if last is not None:
        sealed = last.get_sealed()
        text = _text_of(channel.key, sealed)
        card = _card_entry(last, sealed) is not None
        if text is None:
            preview = "Encrypted message"
        elif not text and card:
            preview = "Card"
        elif not text and last.attachments:
            preview = "Attachment"
        else:
            preview = " ".join(text.split())[:PREVIEW_CHARS]
        last_out = {
            "preview": preview,
            "timestamp": last.timestamp.isoformat(),
            "direction": last.direction,
            "kind": "card" if card else "attachment" if last.attachments else "text",
        }
    return {
        "channel_id": channel.channel_id,
        "name": channel.name or "Messages",
        "consent": channel.consent,
        "readable": bool(channel.key),
        "key_problem": channel.key_error or None,
        "unread": unread,
        "last_message": last_out,
    }


def _channels(worker) -> list[MessageChannel]:
    return list(
        MessageChannel.objects.filter(pool_worker=worker).annotate(
            unread_count=Count(
                "messages", filter=Q(messages__direction=ChannelMessage.IN, messages__read_at__isnull=True)
            )
        )
    )


def list_channels(session: WorkerSession) -> list[dict[str, Any]]:
    """The worker's channels, newest conversation first: name, consent, unread, last message."""
    rows = []
    for channel in _channels(session.pool_worker):
        last = channel.messages.order_by("-timestamp", "-pk").first()
        rows.append((channel, _channel_out(channel, channel.unread_count, last)))
    rows.sort(key=lambda r: (r[1]["last_message"] or {}).get("timestamp") or "", reverse=True)
    return [out for _channel, out in rows]


def unread_counts(session: WorkerSession) -> dict[str, int]:
    worker = session.pool_worker
    return {
        "messages": ChannelMessage.objects.filter(
            channel__pool_worker=worker, direction=ChannelMessage.IN, read_at__isnull=True
        ).count(),
        "notifications": WorkerNotification.objects.filter(pool_worker=worker, read_at__isnull=True).count(),
    }


def get_channel(session: WorkerSession, channel: str) -> MessageChannel:
    """The worker's channel by id, or by name (case-insensitive). Refuses anyone else's."""
    worker = session.pool_worker
    value = (channel or "").strip()
    found = MessageChannel.objects.filter(pool_worker=worker, channel_id=value).first()
    if found is None and value:
        named = list(MessageChannel.objects.filter(pool_worker=worker, name__iexact=value)[:2])
        found = named[0] if len(named) == 1 else None
    if found is None:
        raise ConnectWebError("This worker has no such messaging channel.", error_code=NO_CHANNEL)
    return found


def conversation(session: WorkerSession, channel_id: str, *, mark_read: bool = True) -> dict[str, Any]:
    """One channel's messages (the newest `CONVERSATION_LIMIT`, oldest first), decrypted here."""
    channel = get_channel(session, channel_id)
    if channel.consent and not channel.key:
        channel_key(session, channel)
    messages = list(channel.messages.order_by("-timestamp", "-pk")[:CONVERSATION_LIMIT])[::-1]
    if mark_read:
        ChannelMessage.objects.filter(channel=channel, direction=ChannelMessage.IN, read_at__isnull=True).update(
            read_at=timezone.now()
        )
    return {
        "channel": _channel_out(channel, 0 if mark_read else sum(m.read_at is None for m in messages), None),
        "messages": [_message_out(channel, m) for m in messages],
    }


def notification_link(data: dict) -> str | None:
    """Where a notification leads in Connect Web: the opportunity's tab, or the opportunity list."""
    from django.urls import reverse

    action = str(data.get("action") or "")
    opportunity = str(data.get("opportunity_uuid") or data.get("opportunity_id") or "").strip()
    tab = ACTION_TABS.get(action)
    if tab and opportunity:
        return f"{reverse('connect_web:opportunity', args=[opportunity])}?tab={tab}"
    if action == "ccc_opportunity_list" or (action.startswith("ccc_") and action != "ccc_message"):
        return reverse("connect_web:opportunities")
    return None


def list_notifications(session: WorkerSession, *, mark_read: bool = False, limit: int = 100) -> list[dict]:
    worker = session.pool_worker
    rows = list(WorkerNotification.objects.filter(pool_worker=worker)[:limit])
    out = [
        {
            "notification_id": n.notification_id,
            "title": n.title or "Connect",
            "body": n.body,
            "timestamp": n.timestamp.isoformat(),
            "unread": n.read_at is None,
            "action": n.data.get("action") or "",
            "link": notification_link(n.data),
        }
        for n in rows
    ]
    if mark_read:
        WorkerNotification.objects.filter(pool_worker=worker, read_at__isnull=True).update(read_at=timezone.now())
    return out


#: How often a conversation awaiting a reply may sync (in the request): a reply should show in seconds.
AWAITING_SYNC_SECONDS = 2


def refresh_for_reply(session: WorkerSession) -> None:
    """While the worker waits for a reply, sync in the request at most every `AWAITING_SYNC_SECONDS`
    (the usual throttle would hold a reply back up to `SYNC_MIN_SECONDS`, plus the background queue)."""
    if lcache.add(f"{_sync_key(session.pool_worker_id)}:awaiting", 1, AWAITING_SYNC_SECONDS) is False:
        return
    sync(session, force=True)


def refresh(session: WorkerSession) -> bool:
    """Bring the worker's messages up to date for a page that is about to answer from the database.

    While labs holds nothing for the worker yet, the sync runs here (there is nothing else to show).
    After that it runs in the background (`schedule_sync`), so a slow connect-id never holds the
    page: the page answers with what labs holds and polls again shortly. True when a background sync
    was queued. Raises like `sync` only for the inline case.
    """
    if not MessageChannel.objects.filter(pool_worker=session.pool_worker).exists():
        sync(session)
        return False
    return schedule_sync(session)


def schedule_sync(session: WorkerSession) -> bool:
    """Queue `sync` for the session (Celery), under the same throttle as `sync` itself.

    A throttled call, or a cache or broker outage, queues nothing. True when a task was queued.
    """
    if lcache.add(_sync_key(session.pool_worker_id), 1, SYNC_MIN_SECONDS) is False:
        return False
    try:
        from .tasks import sync_messages_task

        sync_messages_task.delay(session.pk)
    except Exception:  # noqa: BLE001 — a broker outage must never fail a worker's poll
        logger.warning("connect_web messaging: could not queue a sync", exc_info=True)
        return False
    return True


def poll(session: WorkerSession) -> dict[str, Any]:
    """The Inbox's poll: the channels and unread counts from the database, kept fresh by `refresh`."""
    sync_error = None
    syncing = False
    try:
        syncing = refresh(session)
    except ConnectWebError as exc:
        logger.info("connect_web messaging: sync failed: %s", exc)
        sync_error = exc
    out: dict[str, Any] = {"unread": unread_counts(session), "channels": list_channels(session), "syncing": syncing}
    schedule_card_warm(session)
    failed = sync_error.user_message if sync_error is not None else lcache.sync_failed(session.pool_worker)
    if failed:
        out["sync_error"] = failed
    return out


# ---------------------------------------------------------------------------
# Acting
# ---------------------------------------------------------------------------


def set_consent(session: WorkerSession, channel_id: str, consent: bool) -> dict[str, Any]:
    """Give or withdraw consent for a channel, as the phone's channel settings do."""
    channel = get_channel(session, channel_id)
    try:
        _post_json(
            session,
            "/messaging/update_consent/",
            {"channel": channel.channel_id, "consent": bool(consent)},
            "messaging.consent",
        )
    except PersonalIDError as exc:
        # connect-id saves the consent before telling the message server; a 500 means only that
        # the server wasn't told. Anything else: nothing changed.
        if exc.status != 500:
            raise
        logger.info("connect_web messaging: consent saved but the message server wasn't told: %s", exc)
    channel.consent = bool(consent)
    channel.save(update_fields=["consent", "updated_at"])
    if channel.consent and not channel.key:
        channel_key(session, channel, force=True)
    return _channel_out(channel, 0, channel.messages.order_by("-timestamp", "-pk").first())


@sensitive_variables("text", "key", "content")
def send(session: WorkerSession, channel_id: str, text: str, *, message_id: str | None = None) -> dict[str, Any]:
    """Encrypt `text` with the channel's key and send it through PersonalID, as the phone does.

    `message_id` (a uuid the browser made) makes a retry safe: the same id is never sent twice.
    """
    text = (text or "").strip()
    if not text:
        raise InvalidInput("Write a message first.", error_code=EMPTY_MESSAGE)
    if len(text) > MAX_TEXT:
        raise InvalidInput(f"A message can be at most {MAX_TEXT} characters.", error_code=MESSAGE_TOO_LONG)
    if message_id:
        try:
            message_id = str(uuid_lib.UUID(str(message_id)))
        except ValueError:
            raise InvalidInput("That message id isn't a uuid.") from None
    else:
        message_id = str(uuid_lib.uuid4())

    channel = get_channel(session, channel_id)
    if not channel.consent:
        raise GuardRefused("Turn this channel on before sending.", error_code=NO_CONSENT)
    existing = ChannelMessage.objects.filter(channel=channel, message_id=message_id).first()
    if existing is not None and (existing.direction != ChannelMessage.OUT or existing.status == ChannelMessage.SENT):
        return _message_out(channel, existing)
    key = channel_key(session, channel, force=True) if not channel.key else channel.key
    if not key:
        raise ConnectWebError(
            "Labs couldn't get this channel's key from its message server, so the message can't be encrypted.",
            error_code=NO_CHANNEL_KEY,
        )
    content = crypto.encrypt_text(key, text)
    now = timezone.now()
    if existing is None:
        try:
            with transaction.atomic():
                existing = ChannelMessage.objects.create(
                    channel=channel,
                    message_id=message_id,
                    direction=ChannelMessage.OUT,
                    timestamp=now,
                    sealed=json.dumps({"content": content}),
                    status=ChannelMessage.SENDING,
                )
        except IntegrityError:
            existing = ChannelMessage.objects.get(channel=channel, message_id=message_id)
            return _message_out(channel, existing)
    else:
        existing.sealed, existing.status, existing.error = json.dumps({"content": content}), ChannelMessage.SENDING, ""
        existing.save(update_fields=["sealed", "status", "error"])
    payload = {
        "channel": channel.channel_id,
        "content": content,
        "timestamp": existing.timestamp.isoformat(),
        "message_id": message_id,
    }
    try:
        # connect-id answers a resend of the worker's own message id with 201 (it is not stored twice).
        _post_json(session, "/messaging/send_message/", payload, "messaging.send")
    except ConnectWebError as exc:
        existing.status, existing.error = ChannelMessage.FAILED, exc.user_message[:255]
        existing.save(update_fields=["status", "error"])
        raise
    existing.status, existing.error = ChannelMessage.SENT, ""
    existing.save(update_fields=["status", "error"])
    MessageChannel.objects.filter(pk=channel.pk).update(last_message_at=existing.timestamp)
    logger.info("connect_web messaging: worker %s sent a message on channel %s", channel.pool_worker_id, channel.pk)
    return _message_out(channel, existing)


def attachment(session: WorkerSession, channel_id: str, message_id: str, attachment_id: str) -> tuple[bytes, dict]:
    """One attachment, decrypted: ``(bytes, {name, type, card})``. Size-capped; only the worker's own.

    ``card`` is True for a card message's page (`_card_entry`), which the Inbox shows inline.
    """
    channel = get_channel(session, channel_id)
    message = ChannelMessage.objects.filter(channel=channel, message_id=message_id).first()
    meta = next((a for a in (message.attachments if message else []) if a.get("id") == attachment_id), None)
    if message is None or meta is None:
        raise ConnectWebError("No such attachment.", error_code=ATTACHMENT_GONE)
    if int(meta.get("size") or 0) > MAX_ATTACHMENT_BYTES:
        raise InvalidInput("That attachment is too large to show here.", error_code=ATTACHMENT_TOO_LARGE)
    key = channel_key(session, channel)
    if not key:
        raise ConnectWebError("Labs doesn't have this channel's key yet.", error_code=NO_CHANNEL_KEY)
    try:
        message_uuid, attachment_uuid = uuid_lib.UUID(message_id), uuid_lib.UUID(attachment_id)
    except ValueError:
        raise ConnectWebError("No such attachment.", error_code=ATTACHMENT_GONE) from None
    blob = _attachment_blob(session, message_uuid, attachment_uuid)
    try:
        content = crypto.decrypt_attachment(key, blob)
    except crypto.DecryptionError:
        raise ConnectWebError("This attachment couldn't be decrypted.", error_code="ATTACHMENT_UNREADABLE") from None
    entry = _card_entry(message)
    return content, {
        "name": meta.get("name") or "attachment",
        "type": meta.get("type") or "",
        "card": bool(entry and entry.get("id") == attachment_id),
    }


def _attachment_blob(session: WorkerSession, message_uuid: uuid_lib.UUID, attachment_uuid: uuid_lib.UUID) -> bytes:
    """An attachment's ciphertext: from the cache, else from PersonalID (and then cached).

    Only the ciphertext is cached, still sealed with the channel key. Attachments are immutable.
    """
    worker = session.pool_worker_id
    message_id, attachment_id = str(message_uuid), str(attachment_uuid)
    blob = lcache.get_attachment(worker, message_id, attachment_id)
    if blob is None:
        url = f"{_base()}/messaging/messages/{message_id}/attachments/{attachment_id}/"
        blob = _as_worker(session, lambda token: _fetch_capped(url, token))
        lcache.set_attachment(worker, message_id, attachment_id, blob)
    return blob


def _recent_cards(worker) -> list[tuple[str, str]]:
    """``(message_id, attachment_id)`` of the worker's most recent card pages, newest first."""
    out = []
    recent = (
        ChannelMessage.objects.filter(channel__pool_worker=worker, channel__consent=True, direction=ChannelMessage.IN)
        .exclude(attachments=[])
        .order_by("-timestamp", "-pk")[:WARM_SCAN]
    )
    for message in recent:
        entry = _card_entry(message)
        if entry and int(entry.get("size") or 0) <= MAX_ATTACHMENT_BYTES:
            out.append((message.message_id, str(entry["id"])))
            if len(out) == WARM_CARDS:
                break
    return out


def warm_cards(session: WorkerSession) -> int:
    """Fetch the ciphertext of the worker's recent card pages that aren't cached yet. Returns how many.

    An optimisation: an attachment that is gone or too large is skipped; any other failure (an
    ended session, a refused sign-in, PersonalID unreachable) stops the run. Nothing is decrypted.
    """
    warmed = 0
    for message_id, attachment_id in _recent_cards(session.pool_worker_id):
        try:
            message_uuid, attachment_uuid = uuid_lib.UUID(message_id), uuid_lib.UUID(attachment_id)
        except ValueError:
            continue
        if lcache.has_attachment(session.pool_worker_id, str(message_uuid), str(attachment_uuid)):
            continue
        try:
            _attachment_blob(session, message_uuid, attachment_uuid)
        except ConnectWebError as exc:
            if exc.error_code in (ATTACHMENT_GONE, ATTACHMENT_TOO_LARGE) or getattr(exc, "status", None) == 404:
                continue  # this one can't be fetched; the rest still can
            logger.info("connect_web messaging: card warm stopped for worker %s: %s", session.pool_worker_id, exc)
            break
        warmed += 1
    return warmed


def schedule_card_warm(session: WorkerSession) -> bool:
    """Queue `warm_cards` for the session (Celery), at most once per `cache.ATTACHMENT_WARM_TTL` per worker.

    A cache or broker outage only skips the warm. True when a task was queued.
    """
    if not lcache.claim_attachment_warm(session.pool_worker_id):
        return False
    try:
        from .tasks import warm_cards_task

        warm_cards_task.delay(session.pk)
    except Exception:  # noqa: BLE001 — a broker outage must never fail a worker's poll
        logger.warning("connect_web messaging: could not queue warm_cards", exc_info=True)
        return False
    return True


@sensitive_variables("token")
def _fetch_capped(url: str, token: str) -> bytes:
    """GET `url`, refusing a body over `MAX_ATTACHMENT_BYTES` without reading the rest of it."""
    try:
        with http.client().stream(
            "GET", url, headers=_bearer(token), timeout=http.attempt_timeout(http.DEFAULT_BUDGET_SECONDS)
        ) as response:
            if not response.is_success:
                response.read()
                if response.status_code == 410:
                    raise PersonalIDError("This attachment has expired.", status=410, error_code=ATTACHMENT_GONE)
                http.raise_for(response, PersonalIDError)
            declared = response.headers.get("content-length")
            if declared and declared.isdigit() and int(declared) > MAX_ATTACHMENT_BYTES:
                raise InvalidInput("That attachment is too large to show here.", error_code=ATTACHMENT_TOO_LARGE)
            chunks, total = [], 0
            for chunk in response.iter_bytes():
                total += len(chunk)
                if total > MAX_ATTACHMENT_BYTES:
                    raise InvalidInput("That attachment is too large to show here.", error_code=ATTACHMENT_TOO_LARGE)
                chunks.append(chunk)
            return b"".join(chunks)
    except httpx.HTTPError as exc:
        raise PersonalIDError(f"PersonalID could not be reached ({type(exc).__name__})") from None
