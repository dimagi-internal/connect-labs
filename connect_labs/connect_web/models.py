"""Connect Web's own records: the pool of test workers, who has which one checked out, and the
Formplayer form sessions labs opened.

Secrets (backup code, PIN, PersonalID password, every token) live only in `EncryptedTextField`s on
`PoolWorker` and never appear in a repr, a str, an admin form or a log line. They are the
*worker's* (the phone's), not a checkout's, so they survive a release and the next checkout signs
in with the saved password instead of a full recovery. Read the token caches only through
`service`, which is the one place that decides when a cached token is still good.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone

from connect_labs.utils.encrypted_fields import EncryptedTextField


class PoolWorker(models.Model):
    """A Connect test worker labs users can act as: a +7426 demo number with a known backup code."""

    phone_number = models.CharField(max_length=32, unique=True, help_text="E.164, a +7426 demo number.")
    display_name = models.CharField(max_length=255)
    backup_code = EncryptedTextField(help_text="PersonalID backup code (encrypted).")
    pin = EncryptedTextField(blank=True, default="", help_text="Device PIN (encrypted; stored, not used yet).")
    personalid_username = models.CharField(
        max_length=150,
        blank=True,
        default="",
        db_index=True,
        help_text="Learned at first sign-in. The same key as workers.ConnectWorker.username.",
    )
    device_id = models.UUIDField(
        default=uuid.uuid4, unique=True, editable=False, help_text="Stable cc_device_id labs signs in with."
    )
    active = models.BooleanField(default=True)
    #: Set when PersonalID rejected the backup code: sign-in stops until an admin saves a new one,
    #: so a wrong code is never tried again into a lockout.
    sign_in_blocked_reason = models.CharField(max_length=255, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    # The worker's sign-in, kept across checkouts (see the module docstring). Only `service`
    # reads and writes these.
    personalid_password = EncryptedTextField(blank=True, default="")
    access_token = EncryptedTextField(blank=True, default="")
    access_token_expires_at = models.DateTimeField(null=True, blank=True)
    #: JSON ``{"<hq host>/<domain>": {"token": ..., "expires_at": "<iso>"}}``, encrypted as a whole.
    #: Written only under ``select_for_update`` with a re-read (`service.hq_token`), so two domains'
    #: tokens fetched at once never overwrite each other.
    hq_tokens = EncryptedTextField(blank=True, default="")

    class Meta:
        ordering = ["display_name", "pk"]

    def __str__(self):
        return self.display_name

    def __repr__(self):
        return f"<PoolWorker {self.pk}: {self.display_name}>"

    @property
    def connect_worker(self):
        """Labs' record of this worker (`workers.ConnectWorker`), once both know the PersonalID username."""
        if not self.personalid_username:
            return None
        from connect_labs.workers.models import ConnectWorker

        return ConnectWorker.objects.filter(username__iexact=self.personalid_username).first()

    def active_session(self) -> WorkerSession | None:
        return self.sessions.filter(ended_at__isnull=True).select_related("user").first()

    # The HQ token cache, as a dict. Only `service` should call these.
    def get_hq_tokens(self) -> dict[str, dict]:
        if not self.hq_tokens:
            return {}
        try:
            value = json.loads(self.hq_tokens)
        except ValueError:
            return {}
        return value if isinstance(value, dict) else {}

    def set_hq_token(self, key: str, token: str, expires_at: datetime) -> None:
        tokens = self.get_hq_tokens()
        tokens[key] = {"token": token, "expires_at": expires_at.isoformat()}
        self.hq_tokens = json.dumps(tokens)

    def clear_tokens(self) -> None:
        self.access_token = ""
        self.access_token_expires_at = None
        self.hq_tokens = ""


class WorkerSession(models.Model):
    """One labs user acting as one pool worker. At most one open session per worker.

    A session is either the user's **default** checkout (``handle`` null: the pages, and an MCP
    caller that passes no handle) -- at most one open per user -- or a **handled** checkout an
    agent asked for with a ``holder`` label (``connect_web_checkout(holder=...)``): it gets a
    ``handle`` the caller passes to every later tool, so several agent sessions acting as the same
    labs user each hold their own worker instead of sharing (and silently switching) one slot
    (ace#3631). A user may hold any number of handled checkouts; a worker is still held by one.
    """

    pool_worker = models.ForeignKey(PoolWorker, on_delete=models.CASCADE, related_name="sessions")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="connect_web_sessions")
    #: The checkout handle a holder passes back (``checkout``); null for the default checkout.
    handle = models.UUIDField(null=True, blank=True, db_index=True)
    #: Who the handled checkout is for, as its caller named it (e.g. "ace edesia-demo reset"); shown
    #: to everyone who looks at the pool. Empty for the default checkout.
    holder = models.CharField(max_length=120, blank=True, default="")
    #: canopy-web's ``test-worker`` lease this checkout holds on the worker's slot (canopy_lease.py):
    #: one lock with device sessions. Empty when canopy is off, the worker has no slot, or canopy
    #: was unreachable at checkout (the next use tries again).
    canopy_lease_id = models.CharField(max_length=64, blank=True, default="")
    canopy_slot = models.CharField(max_length=40, blank=True, default="")
    #: The canopy reservation the checkout acts for (``connect_web_checkout(reservation=...)``).
    canopy_reservation = models.CharField(max_length=60, blank=True, default="")
    started_at = models.DateTimeField(default=timezone.now)
    last_used_at = models.DateTimeField(default=timezone.now)
    ended_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-started_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["pool_worker"],
                condition=Q(ended_at__isnull=True),
                name="connect_web_one_open_session_per_worker",
            ),
            models.UniqueConstraint(
                fields=["user"],
                condition=Q(ended_at__isnull=True, handle__isnull=True),
                name="connect_web_one_open_default_session_per_user",
            ),
            models.UniqueConstraint(
                fields=["handle"],
                condition=Q(ended_at__isnull=True, handle__isnull=False),
                name="connect_web_one_open_session_per_handle",
            ),
        ]

    def __str__(self):
        return f"{self.user} as {self.pool_worker}"

    def __repr__(self):
        state = "open" if self.ended_at is None else "ended"
        return f"<WorkerSession {self.pk}: user={self.user_id} worker={self.pool_worker_id} {state}>"

    @property
    def is_open(self) -> bool:
        return self.ended_at is None

    @property
    def is_default(self) -> bool:
        """The user's default checkout (the pages'), not an agent's handled one."""
        return self.handle is None


class FormSession(models.Model):
    """A Formplayer form session labs opened for one checkout, opportunity and app kind.

    An answer, repeat, language change or submit names a form session id; it is accepted only if
    a navigation in the same checkout opened it for the same opportunity and kind
    (`api._EngineView.form_session`). Kept in the database — not the Django session, which every
    request re-saves (a second tab could write back a stale copy), and not the cache, whose
    outage must never stop a form.
    """

    worker_session = models.ForeignKey(WorkerSession, on_delete=models.CASCADE, related_name="form_sessions")
    session_id = models.CharField(max_length=64)
    opportunity_id = models.CharField(max_length=64)
    app_kind = models.CharField(max_length=16)
    created_at = models.DateTimeField(default=timezone.now)
    #: The form's question tree as Formplayer last sent it, JSON (encrypted: it holds answers).
    #: Kept only for a form driven without a browser (the MCP tools, `engine.py`): a submit sends
    #: every answer, and the browser player holds the tree itself. Dropped with the row.
    last_tree = EncryptedTextField(blank=True, default="")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["worker_session", "session_id"], name="connect_web_one_form_session_row")
        ]

    def __repr__(self):
        return f"<FormSession {self.pk}: worker_session={self.worker_session_id} {self.app_kind}>"

    def get_tree(self) -> list | None:
        if not self.last_tree:
            return None
        try:
            value = json.loads(self.last_tree)
        except ValueError:
            return None
        return value if isinstance(value, list) else None


class JourneyCheck(models.Model):
    """One run of the worker journey check (`journey.py`): sign in, list, open the player, answer.

    The scheduled check (`tasks.journey_check`) records every run; the worker picker shows staff
    the latest. ``steps`` is ``[{step, ok, ms, detail}]`` -- plain text built by labs, never a
    token or a response body.
    """

    OK, FAILED, SKIPPED = "ok", "failed", "skipped"
    STATUSES = [(OK, "OK"), (FAILED, "Failed"), (SKIPPED, "Skipped")]

    started_at = models.DateTimeField(default=timezone.now, db_index=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=16, choices=STATUSES)
    trigger = models.CharField(max_length=32, default="schedule", help_text="schedule, command or manual")
    worker_name = models.CharField(max_length=255, blank=True, default="")
    submitted = models.BooleanField(default=False, help_text="The run submitted a form (canary only)")
    failed_step = models.CharField(max_length=64, blank=True, default="")
    summary = models.CharField(max_length=500, blank=True, default="")
    steps = models.JSONField(default=list)

    class Meta:
        ordering = ["-started_at"]

    def __repr__(self):
        return f"<JourneyCheck {self.pk}: {self.status}>"

    @property
    def ok(self) -> bool:
        return self.status == self.OK


# ---------------------------------------------------------------------------
# PersonalID messaging: what the worker's phone keeps locally (see `messaging.py`)
# ---------------------------------------------------------------------------


class MessageChannel(models.Model):
    """A PersonalID messaging channel of a pool worker, as connect-id lists it, plus its key.

    The key is the channel's AES-256 key, fetched from the channel's own message server
    (``key_url``) with the worker's PersonalID token, exactly as the phone fetches it. It is kept
    encrypted at rest and never leaves the server.
    """

    pool_worker = models.ForeignKey(PoolWorker, on_delete=models.CASCADE, related_name="message_channels")
    channel_id = models.CharField(max_length=64)
    name = models.CharField(max_length=255, blank=True, default="")
    key_url = models.URLField(max_length=500, blank=True, default="")
    consent = models.BooleanField(default=False)
    key = EncryptedTextField(blank=True, default="")
    key_fetched_at = models.DateTimeField(null=True, blank=True)
    #: Why the last key fetch failed (a status and a code, never a body); cleared on success.
    key_error = models.CharField(max_length=255, blank=True, default="")
    last_message_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["pool_worker", "channel_id"], name="connect_web_one_channel_row")
        ]

    def __repr__(self):
        return f"<MessageChannel {self.pk}: worker={self.pool_worker_id} {self.channel_id}>"


class ChannelMessage(models.Model):
    """One message on a channel, in either direction, kept as the channel's ciphertext.

    ``sealed`` is the end-to-end encrypted payload exactly as PersonalID relayed it (``content``,
    and ``rich_text`` for a rich message), encrypted again at rest: labs never stores message text
    in the clear. It is decrypted with the channel's key only to answer a read.
    """

    IN, OUT = "in", "out"
    DIRECTIONS = [(IN, "To the worker"), (OUT, "From the worker")]
    RECEIVED, SENDING, SENT, FAILED = "received", "sending", "sent", "failed"
    STATUSES = [(RECEIVED, "Received"), (SENDING, "Sending"), (SENT, "Sent"), (FAILED, "Failed")]

    channel = models.ForeignKey(MessageChannel, on_delete=models.CASCADE, related_name="messages")
    message_id = models.CharField(max_length=64)
    direction = models.CharField(max_length=3, choices=DIRECTIONS)
    timestamp = models.DateTimeField(default=timezone.now, db_index=True)
    sealed = EncryptedTextField(blank=True, default="")
    #: ``[{id, name, type, size}]`` as connect-id lists a rich message's attachments.
    attachments = models.JSONField(default=list, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=16, choices=STATUSES)
    error = models.CharField(max_length=255, blank=True, default="")
    read_at = models.DateTimeField(null=True, blank=True)
    #: connect-id was told the message arrived (``update_received``).
    acknowledged = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["timestamp", "pk"]
        constraints = [models.UniqueConstraint(fields=["channel", "message_id"], name="connect_web_one_message_row")]

    def __repr__(self):
        return f"<ChannelMessage {self.pk}: {self.direction} {self.status}>"

    def get_sealed(self) -> dict:
        try:
            value = json.loads(self.sealed or "{}")
        except ValueError:
            return {}
        return value if isinstance(value, dict) else {}


class WorkerNotification(models.Model):
    """A PersonalID notification that is not a message (payment, learn or delivery progress, ...)."""

    pool_worker = models.ForeignKey(PoolWorker, on_delete=models.CASCADE, related_name="notifications")
    notification_id = models.CharField(max_length=64)
    notification_type = models.CharField(max_length=32, blank=True, default="")
    title = models.CharField(max_length=500, blank=True, default="")
    body = models.TextField(blank=True, default="")
    #: The notification's data fields (``action``, ``opportunity_id``, ``payment_id``, ...).
    data = models.JSONField(default=dict, blank=True)
    timestamp = models.DateTimeField(default=timezone.now, db_index=True)
    read_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-timestamp", "-pk"]
        constraints = [
            models.UniqueConstraint(fields=["pool_worker", "notification_id"], name="connect_web_one_notification_row")
        ]

    def __repr__(self):
        return f"<WorkerNotification {self.pk}: {self.notification_type}>"
