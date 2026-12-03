"""The Inbox's JSON API (``static/connect_web/inbox``): the worker's messages and notifications.

Every endpoint acts as the labs user's checked-out worker (`api._JSONView`: signed in, allowed,
CSRF on POST, errors as ``{"error": {code, message, retryable}}``) and goes through `messaging`,
which holds the tokens and channel keys server-side. The browser names a channel by its id only.

    GET  api/messages/                                      poll: sync (throttled), channels, unread;
                                                            queues the card warm (`messaging.schedule_card_warm`)
    GET  api/messages/notifications/                        the activity list (marks it read)
    GET  api/messages/<channel>/                            a conversation (marks it read); ?awaiting=1 while the
                                                            worker waits for a reply: syncs in the request (2 s)
    POST api/messages/<channel>/send/      {text, message_id?}
    POST api/messages/<channel>/consent/   {consent}
    GET  api/messages/<channel>/<message>/attachments/<id>/ one attachment, decrypted

A card message's page (``format: card-html``, its ``index.html``) is served as a sandboxed page the
Inbox frames inline (`card_response`); every other attachment that isn't a picture, audio or video
downloads, never rendered on labs' origin.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging

from django.http import HttpResponse, JsonResponse

from . import cache as lcache
from . import messaging
from .api import _JSONView, error_response
from .errors import ConnectWebError, InvalidInput

logger = logging.getLogger(__name__)

#: A send or consent body is small.
MAX_BODY = 32 * 1024
#: Attachment types a browser may show inline; anything else downloads (never rendered on labs' origin).
INLINE_TYPES = ("image/png", "image/jpeg", "image/gif", "image/webp", "audio/", "video/")

#: The one script a card page may run: it tells the Inbox how tall the card is (the frame has an
#: opaque origin, so the Inbox can't measure it). It reads no data and posts only a number. The
#: card's own scripts never run: the policy allows this script by its hash and nothing else.
CARD_HEIGHT_SCRIPT = (
    "(function(){var last=-1;function send(){var d=document.documentElement;"
    "var h=Math.ceil(Math.max(d.getBoundingClientRect().height,document.body?document.body.scrollHeight:0));"
    "if(h!==last){last=h;parent.postMessage({type:'cw-card-height',height:h},'*');}}"
    "send();addEventListener('load',send);"
    "if(window.ResizeObserver){new ResizeObserver(send).observe(document.documentElement);}})();"
)
CARD_HEIGHT_SCRIPT_HASH = base64.b64encode(hashlib.sha256(CARD_HEIGHT_SCRIPT.encode()).digest()).decode()
#: A card is shown as the Connect app shows it: a sandboxed page with no network, no navigation, no
#: forms, no same-origin access. Only labs' own pages may frame it.
CARD_CSP = (
    "sandbox allow-scripts; default-src 'none'; "
    f"script-src 'sha256-{CARD_HEIGHT_SCRIPT_HASH}'; "
    "style-src 'unsafe-inline'; img-src data:; font-src data:; media-src data:; "
    "base-uri 'none'; form-action 'none'; frame-ancestors 'self'"
)


def card_response(content: bytes) -> HttpResponse:
    """A card's page, as the Inbox frames it (see `CARD_CSP`)."""
    body = content + f"\n<script>{CARD_HEIGHT_SCRIPT}</script>\n".encode()
    response = HttpResponse(body, content_type="text/html; charset=utf-8")
    response["Content-Disposition"] = 'inline; filename="index.html"'
    response["Content-Security-Policy"] = CARD_CSP
    response["X-Content-Type-Options"] = "nosniff"
    response["X-Frame-Options"] = "SAMEORIGIN"
    response["Referrer-Policy"] = "no-referrer"
    response["Cache-Control"] = "private, max-age=3600"
    response.csp_exempt = True  # carries its own, stricter, enforced policy
    return response


class _InboxView(_JSONView):
    def dispatch(self, request, *args, **kwargs):
        response = super().dispatch(request, *args, **kwargs)
        response.setdefault("Cache-Control", "no-store")
        return response

    def refuse_early(self, request):
        if request.method == "POST" and int(request.headers.get("content-length") or 0) > MAX_BODY:
            return error_response("TOO_LARGE", "That request is too large.", 413)
        return None

    @staticmethod
    def body(request) -> dict:
        try:
            data = json.loads(request.body or b"{}")
        except ValueError:
            raise InvalidInput("Labs couldn't read that request.") from None
        if not isinstance(data, dict):
            raise InvalidInput("Labs couldn't read that request.")
        return data

    @staticmethod
    def not_found(exc: ConnectWebError):
        return error_response(exc.error_code, exc.user_message, 404)


class PollView(_InboxView):
    http_method_names = ["get"]

    def get(self, request):
        return JsonResponse(messaging.poll(self.worker_session))


class NotificationsView(_InboxView):
    http_method_names = ["get"]

    def get(self, request):
        items = messaging.list_notifications(self.worker_session, mark_read=request.GET.get("read") != "0")
        return JsonResponse({"notifications": items, "unread": messaging.unread_counts(self.worker_session)})


class ConversationView(_InboxView):
    http_method_names = ["get"]

    def get(self, request, channel_id):
        sync_error = None
        syncing = False
        try:
            if request.GET.get("awaiting") == "1":
                messaging.refresh_for_reply(self.worker_session)
            else:
                syncing = messaging.refresh(self.worker_session)
        except ConnectWebError as exc:
            sync_error = exc.user_message
        try:
            out = messaging.conversation(self.worker_session, channel_id)
        except ConnectWebError as exc:
            if exc.error_code == messaging.NO_CHANNEL:
                return self.not_found(exc)
            raise
        out["unread"] = messaging.unread_counts(self.worker_session)
        out["syncing"] = syncing
        sync_error = sync_error or lcache.sync_failed(self.worker_session.pool_worker)
        if sync_error:
            out["sync_error"] = sync_error
        return JsonResponse(out)


class SendView(_InboxView):
    http_method_names = ["post"]

    def post(self, request, channel_id):
        data = self.body(request)
        text = data.get("text")
        if not isinstance(text, str):
            raise InvalidInput("Write a message first.", error_code=messaging.EMPTY_MESSAGE)
        try:
            message = messaging.send(self.worker_session, channel_id, text, message_id=data.get("message_id") or None)
        except ConnectWebError as exc:
            if exc.error_code == messaging.NO_CHANNEL:
                return self.not_found(exc)
            raise
        return JsonResponse({"message": message})


class ConsentView(_InboxView):
    http_method_names = ["post"]

    def post(self, request, channel_id):
        consent = self.body(request).get("consent")
        if not isinstance(consent, bool):
            raise InvalidInput("Say whether the channel is on (consent: true or false).")
        try:
            channel = messaging.set_consent(self.worker_session, channel_id, consent)
        except ConnectWebError as exc:
            if exc.error_code == messaging.NO_CHANNEL:
                return self.not_found(exc)
            raise
        return JsonResponse({"channel": channel})


class AttachmentView(_InboxView):
    http_method_names = ["get"]

    def get(self, request, channel_id, message_id, attachment_id):
        try:
            content, meta = messaging.attachment(self.worker_session, channel_id, message_id, attachment_id)
        except ConnectWebError as exc:
            if exc.error_code in (messaging.NO_CHANNEL, messaging.ATTACHMENT_GONE):
                return self.not_found(exc)
            raise
        if meta.get("card"):
            return card_response(content)
        kind = (meta["type"] or "").lower()
        inline = kind.startswith(INLINE_TYPES)
        response = HttpResponse(content, content_type=kind if inline else "application/octet-stream")
        name = "".join(c for c in meta["name"] if c.isalnum() or c in "._- ")[:100] or "attachment"
        response["Content-Disposition"] = f'{"inline" if inline else "attachment"}; filename="{name}"'
        response["X-Content-Type-Options"] = "nosniff"
        response["Content-Security-Policy"] = "default-src 'none'; sandbox"
        response["Cache-Control"] = "private, max-age=3600"
        return response
