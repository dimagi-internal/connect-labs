"""A fake connect-id messaging API (the worker side) and a fake message server's key endpoint.

Behaves as connect-id ``messaging/views.py`` does for the calls a phone makes, with the worker's
bearer token (one `FakeServers` issued):

* ``retrieve_notifications`` returns the notifications not yet acknowledged, a MESSAGING one
  flattened with its message (``SyncedMessageSerializer``), plus every channel;
* ``retrieve_messages`` returns the server's messages still PENDING;
* ``update_notification_received`` / ``update_received`` / ``update_consent`` / ``send_message``;
* ``messages/<id>/attachments/<id>/`` serves the encrypted blob.

The key server (``KEYS``) answers ``POST /key/`` (form ``channel_id``) with the channel's key for
the channel's own worker's token, like labs' ``personalid_views.key``.
"""

from __future__ import annotations

import base64
import json
import uuid
from urllib.parse import parse_qs

import httpx

from connect_labs.messaging import crypto

KEYS = "https://keys.test"
KEY_URL = f"{KEYS}/key/"


class FakeMessaging:
    def __init__(self, servers):
        self.servers = servers
        self.channels: dict[str, dict] = {}
        self.keys: dict[str, str] = {}
        #: Messages to the worker: {message_id: {..., "status": "PENDING"|"DELIVERED"}}
        self.to_worker: dict[str, dict] = {}
        #: Notifications: [{notification_id, notification_type, received, data}]
        self.notifications: list[dict] = []
        #: What the worker sent (what the message server's delivery_url got): [{channel, content, message_id}]
        self.delivered_to_server: list[dict] = []
        #: The message server's consent_url calls: [(channel_id, consent)]
        self.consent_calls: list[tuple[str, bool]] = []
        self.receipts: list[str] = []
        self.attachments: dict[tuple[str, str], bytes] = {}
        self.keys_served = 0
        self.key_status = 200
        self.consent_status = 200

    # -- setting up ------------------------------------------------------------------------
    def add_channel(self, name="Bednet Program", consent=True, key_url=KEY_URL) -> str:
        channel_id = str(uuid.uuid4())
        self.channels[channel_id] = {
            "channel_id": channel_id,
            "channel_source": name,
            "key_url": key_url,
            "consent": consent,
        }
        self.keys[channel_id] = crypto.new_key()
        return channel_id

    def add_message(
        self,
        channel_id: str,
        text: str,
        *,
        attachments: list[tuple[str, str, bytes]] = (),
        notify=True,
        message_format: str = "attachment",
    ):
        """A message from the server to the worker, encrypted with the channel's key."""
        key = self.keys[channel_id]
        message_id = str(uuid.uuid4())
        item = {
            "message_id": message_id,
            "channel": channel_id,
            "channel_name": self.channels[channel_id]["channel_source"],
            **crypto.encrypt_text(key, text),
            "timestamp": f"2026-11-28T10:{len(self.to_worker):02d}:00Z",
            "status": "PENDING",
            "action": "ccc_message",
            "notification_type": "MESSAGING",
        }
        if attachments:
            listed = []
            for name, content_type, content in attachments:
                attachment_id = str(uuid.uuid4())
                blob = crypto.encrypt_attachment(key, content)
                self.attachments[(message_id, attachment_id)] = blob
                listed.append({"id": attachment_id, "name": name, "type": content_type, "size": len(blob)})
            item.update(
                {
                    "version": 2,
                    "rich_text": crypto.encrypt_text(key, text) if text else "",
                    "format": message_format,
                    "attachments": listed,
                }
            )
        self.to_worker[message_id] = item
        if notify:
            self.notifications.append(
                {
                    "notification_id": str(uuid.uuid4()),
                    "notification_type": "MESSAGING",
                    "received": False,
                    "message": message_id,
                }
            )
        return message_id

    def add_notification(self, title: str, body: str, **data) -> str:
        notification_id = str(uuid.uuid4())
        self.notifications.append(
            {
                "notification_id": notification_id,
                "notification_type": "CONNECT",
                "received": False,
                "data": {"title": title, "body": body, **data},
            }
        )
        return notification_id

    def texts_from_worker(self, channel_id: str) -> list[str]:
        key = self.keys[channel_id]
        return [crypto.decrypt_text(key, m["content"]) for m in self.delivered_to_server if m["channel"] == channel_id]

    # -- connect-id ------------------------------------------------------------------------
    def _token_ok(self, request) -> bool:
        return self.servers._bearer_ok(request)

    def handle(self, request: httpx.Request, path: str) -> httpx.Response:
        if not self._token_ok(request):
            return httpx.Response(401, json={"detail": "Authentication credentials were not provided."})
        channels = list(self.channels.values())
        if path == "/messaging/retrieve_notifications/" and request.method == "GET":
            out = []
            for n in self.notifications:
                if n["received"]:
                    continue
                rep = {"notification_id": n["notification_id"], "notification_type": n["notification_type"]}
                rep["timestamp"] = "2026-11-28T09:00:00Z"
                if n["notification_type"] == "MESSAGING":
                    msg = dict(self.to_worker[n["message"]])
                    msg.pop("status", None)
                    rep.update(msg)
                else:
                    rep.update(n["data"])
                out.append(rep)
            return httpx.Response(200, json={"notifications": out, "channels": channels})
        if path == "/messaging/retrieve_messages/" and request.method == "GET":
            pending = []
            for m in self.to_worker.values():
                if m["status"] == "PENDING":
                    legacy = {k: m[k] for k in ("message_id", "channel", "ciphertext", "tag", "nonce", "timestamp")}
                    pending.append(legacy)
            return httpx.Response(200, json={"channels": channels, "messages": pending})
        body = json.loads(request.content or b"{}")
        if path == "/messaging/update_notification_received/":
            ids = set(body.get("notifications") or [])
            if not ids:
                return httpx.Response(400, json={})
            hit = [n for n in self.notifications if n["notification_id"] in ids]
            for n in hit:
                n["received"] = True
            return httpx.Response(200 if hit else 404, json={})
        if path == "/messaging/update_received/":
            ids = set(body.get("messages") or [])
            own = [m for mid, m in self.to_worker.items() if mid in ids]
            if not own:
                return httpx.Response(404, json={})
            for m in own:
                if m["status"] == "PENDING":
                    m["status"] = "DELIVERED"
                    self.receipts.append(m["message_id"])
            return httpx.Response(200, json={})
        if path == "/messaging/update_consent/":
            channel = self.channels.get(str(body.get("channel")))
            if channel is None or body.get("consent") is None:
                return httpx.Response(404, json={})
            channel["consent"] = bool(body["consent"])
            self.consent_calls.append((channel["channel_id"], channel["consent"]))
            if self.consent_status != 200:
                return httpx.Response(self.consent_status, json={"error": "Failed to update consent for channel."})
            return httpx.Response(200, json={})
        if path == "/messaging/send_message/":
            channel = self.channels.get(str(body.get("channel")))
            content = body.get("content") or {}
            if not body.get("message_id") or any(not content.get(k) for k in ("ciphertext", "tag", "nonce")):
                return httpx.Response(400, json={"errors": ["invalid message content"]})
            if channel is None:
                return httpx.Response(400, json={"errors": ["invalid channel_id"]})
            if not any(m["message_id"] == body["message_id"] for m in self.delivered_to_server):
                self.delivered_to_server.append(
                    {"channel": channel["channel_id"], "content": content, "message_id": body["message_id"]}
                )
            return httpx.Response(201, json={"message_id": [body["message_id"]]})
        if path.startswith("/messaging/messages/"):
            parts = path.strip("/").split("/")  # messaging/messages/<m>/attachments/<a>
            blob = self.attachments.get((parts[2], parts[4])) if len(parts) == 5 else None
            if blob is None:
                return httpx.Response(404, json={})
            return httpx.Response(200, content=blob, headers={"Content-Type": "application/octet-stream"})
        return httpx.Response(404)

    # -- the message server's key endpoint -------------------------------------------------
    def key(self, request: httpx.Request) -> httpx.Response:
        if request.url.path != "/key/" or request.method != "POST":
            return httpx.Response(404)
        if not self._token_ok(request):
            return httpx.Response(401, json={"error": "PersonalID did not accept this token"})
        if self.key_status != 200:
            return httpx.Response(self.key_status, json={"error": "nope"})
        channel_id = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}.get("channel_id")
        if channel_id not in self.keys:
            return httpx.Response(404, json={"error": "unknown channel"})
        self.keys_served += 1
        return httpx.Response(200, json={"key": self.keys[channel_id]})


def raw_key(key: str) -> bytes:
    return base64.b64decode(key)
