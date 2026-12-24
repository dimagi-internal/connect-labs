"""Structured errors for Connect Web, and the plain-language text a person is shown for each.

Every external failure becomes a `ServiceError` carrying the service it came from, the HTTP
status and the response's `error_code` (connect-id and Connect both put one in their error
bodies; an OAuth token endpoint's `error`, e.g. ``invalid_grant``, is used the same way). An
error never carries a response body, a token or a password: its message is built only from
the status and the code, so it is safe to log and to show.
"""

from __future__ import annotations


class ConnectWebError(Exception):
    """Anything Connect Web refuses or fails to do. `user_message` is what a person reads."""

    default_message = "Something went wrong. Please try again."

    def __init__(self, message: str = "", *, error_code: str = ""):
        self.error_code = error_code
        super().__init__(message or self.default_message)

    @property
    def user_message(self) -> str:
        return PLAIN_LANGUAGE.get(self.error_code) or str(self)


class NotConfigured(ConnectWebError):
    """A setting Connect Web needs (a client id) is empty."""


class WorkerUnavailable(ConnectWebError):
    """The pool worker is checked out by someone else, inactive, or blocked from signing in."""


class CheckoutLost(WorkerUnavailable):
    """An agent's checkout handle no longer holds its worker (released, taken over), or is unknown.

    ``error_code`` is ``CHECKOUT_LOST`` (it ended; the message names who holds the worker now) or
    ``CHECKOUT_UNKNOWN`` (not a handle of this labs user). Nothing was done as the worker.
    """


class GuardRefused(ConnectWebError):
    """Our own rule refused the action before anything was sent (e.g. claim before learning)."""


class ServiceError(ConnectWebError):
    """An HTTP call to PersonalID, Connect or CommCare HQ failed."""

    service = "service"

    def __init__(self, message: str = "", *, status: int | None = None, error_code: str = "", **extra):
        self.status = status
        self.extra = {k: v for k, v in extra.items() if k in SAFE_EXTRA}
        if not message:
            parts = [f"{self.service} request failed"]
            if status is not None:
                parts.append(f"(HTTP {status})")
            if error_code:
                parts.append(f": {error_code}")
            message = " ".join(parts)
        super().__init__(message, error_code=error_code)

    @property
    def user_message(self) -> str:
        if self.error_code in PLAIN_LANGUAGE:
            return PLAIN_LANGUAGE[self.error_code]
        if self.status is None:
            return f"Couldn't reach {self.service}. Check your connection and try again."
        if self.status >= 500:
            return f"{self.service} had a problem (HTTP {self.status}). Please try again in a moment."
        if self.status in (401, 403):
            return f"{self.service} didn't accept this worker's sign-in (HTTP {self.status})."
        code = f", {self.error_code}" if self.error_code else ""
        return f"{self.service} refused the request (HTTP {self.status}{code})."


class PersonalIDError(ServiceError):
    service = "PersonalID"


class IncorrectBackupCode(PersonalIDError):
    """connect-id answered 200 with `attempts_left` and no username: the backup code is wrong.

    Never retried: connect-id locks the account after a few wrong codes (MAX_BACKUP_CODE_ATTEMPTS).
    """

    def __init__(self, attempts_left=None):
        super().__init__(
            "PersonalID rejected the backup code",
            status=200,
            error_code=INCORRECT_BACKUP_CODE,
            attempts_left=attempts_left,
        )
        self.attempts_left = attempts_left


class MessageServerError(ServiceError):
    """A channel's message server (its ``key_url``: labs, Open Chat Studio, Connect) refused or failed."""

    service = "The channel's message server"


class ConnectAPIError(ServiceError):
    service = "Connect"


class HQUserNotCreated(ConnectAPIError):
    """Connect answered FAILED_USER_CREATE: HQ refused to create the worker's mobile user.

    Raised by `service.start_learning` (the learn app's domain) and `service.claim` (the deliver
    app's domain). Not retryable: it fails the same way until the project space is fixed on HQ.
    """

    def __init__(self, *, status: int | None, domain: str, action: str):
        super().__init__(status=status, error_code=FAILED_USER_CREATE)
        self.domain = domain or "(unknown)"
        self.action = action

    @property
    def user_message(self) -> str:
        outcome = "so this opportunity can't be claimed" if self.action == "claim" else "so learning can't start"
        return (
            f"CommCare HQ refused to create this worker's mobile user in the project space {self.domain}, "
            f"{outcome}. Trying again won't help until it's fixed on HQ: ask the opportunity's admin to check "
            "that (1) the project space has the COMMCARE_CONNECT feature flag, and (2) the API key Connect "
            f"uses for this opportunity belongs to an HQ web user who can edit mobile workers in {self.domain}. "
            "The phone app would fail the same way."
        )


class HQError(ServiceError):
    service = "CommCare HQ"


class FormplayerError(ServiceError):
    """A Formplayer call failed, or Formplayer answered with an exception.

    `detail` is Formplayer's own exception text (an app or engine message, e.g. an XPath error).
    It never contains a token: Formplayer does not echo request headers. It is cut short and
    shown to the person, because it is usually the only clue to what is wrong with the app.
    """

    service = "The form engine"
    max_detail = 300

    def __init__(self, message: str = "", *, status: int | None = None, error_code: str = "", detail: str = ""):
        self.detail = (detail or "").strip()[: self.max_detail]
        super().__init__(message, status=status, error_code=error_code)

    @property
    def user_message(self) -> str:
        if self.error_code == ENGINE_ERROR and self.detail:
            return f"The form engine reported a problem: {self.detail}"
        if self.error_code == ENGINE_STARTING:
            return str(self)
        if self.error_code in PLAIN_LANGUAGE:
            return PLAIN_LANGUAGE[self.error_code]
        if self.status is None:
            return "Couldn't reach the form engine. Check your connection and try again."
        if self.status >= 500 or self.status < 300:
            return f"The form engine had a problem (HTTP {self.status}). Please try again in a moment."
        return f"The form engine refused the request (HTTP {self.status})."


class FormSessionExpired(FormplayerError):
    """Formplayer no longer has the form session (submitted already, or cleaned up)."""

    def __init__(self):
        super().__init__("The form session has expired", status=None, error_code=SESSION_EXPIRED)


class InvalidInput(ConnectWebError):
    """The browser sent something the form engine API does not accept."""

    def __init__(self, message: str = "", *, error_code: str = ""):
        super().__init__(message, error_code=error_code or INVALID_INPUT)

    @property
    def user_message(self) -> str:
        return PLAIN_LANGUAGE.get(self.error_code) or str(self)


#: Our own code for connect-id's "200 with attempts_left" answer.
INCORRECT_BACKUP_CODE = "INCORRECT_BACKUP_CODE"
#: Our own code for a form CommCare HQ never confirmed: it may have been saved.
SAVE_NOT_CONFIRMED = "SAVE_NOT_CONFIRMED"
#: Our own code for a form CommCare HQ never confirmed: it may have been saved.
SAVE_NOT_CONFIRMED = "SAVE_NOT_CONFIRMED"
#: Our own code for a claim refused by the learn-complete guard.
LEARNING_INCOMPLETE = "LEARNING_INCOMPLETE"
#: Our own code for a failed start_learn_app (Connect answers a bare 500 when the access has no invite).
START_LEARN_FAILED = "START_LEARN_FAILED"
#: Connect's code when HQ refused to create the worker's mobile user (start_learn_app, claim).
FAILED_USER_CREATE = "FAILED_USER_CREATE"
#: Our own code when another request has been signing the worker in for too long.
SIGN_IN_BUSY = "SIGN_IN_BUSY"

#: The form engine (formplayer.py).
ENGINE_NOT_CONFIGURED = "ENGINE_NOT_CONFIGURED"
ENGINE_AUTH_FAILED = "ENGINE_AUTH_FAILED"
ENGINE_BUSY = "ENGINE_BUSY"
ENGINE_ERROR = "ENGINE_ERROR"
#: It was asleep and has been woken (engine_power.py). The request never reached it: send it again.
ENGINE_STARTING = "ENGINE_STARTING"
SESSION_EXPIRED = "SESSION_EXPIRED"
SESSION_UNKNOWN = "SESSION_UNKNOWN"
NO_RELEASED_BUILD = "NO_RELEASED_BUILD"
INVALID_INPUT = "INVALID_INPUT"

#: Extra fields an error may carry: none of them is secret.
SAFE_EXTRA = {"attempts_left", "retry_after_seconds"}

PLAIN_LANGUAGE = {
    SAVE_NOT_CONFIRMED: (
        "CommCare HQ didn't confirm this, so it may already be saved. Look for it before you send it again."
    ),
    # PersonalID (connect-id users/const.py ErrorCodes)
    INCORRECT_BACKUP_CODE: (
        "PersonalID didn't accept this worker's backup code. Sign-in is paused for this worker so the "
        "account isn't locked; an admin needs to check the backup code saved for them."
    ),
    "LOCKED_ACCOUNT": "This worker's PersonalID account is locked. It needs to be unlocked before anyone can sign in.",
    "PHONE_NOT_VALIDATED": "PersonalID hasn't validated this worker's phone number (pool numbers must start +7426).",
    "NO_RECOVERY_PIN_SET": "This worker has no backup code set in PersonalID, so they can't be signed in here.",
    "UNSUPPORTED_COUNTRY": "PersonalID doesn't support this worker's phone number's country.",
    "RATE_LIMITED": "PersonalID is rate-limiting sign-ins. Wait a few minutes and try again.",
    "TOKEN_EXPIRED": "The PersonalID sign-in session expired. Please try again.",
    "INVALID_TOKEN": "The PersonalID sign-in session wasn't recognised. Please try again.",
    "LOGIN_FROM_DIFFERENT_DEVICE": (
        "This worker was last signed in on a phone. Connect Web signs them in again here, which signs the phone out."
    ),
    "invalid_grant": "PersonalID didn't accept this worker's saved password; they'll be signed in again.",
    "invalid_client": "PersonalID didn't recognise Connect Web's client id (CONNECT_WEB_PERSONALID_CLIENT_ID).",
    # Connect (commcare_connect/utils/error_codes.py)
    "OPPORTUNITY_FULL": "This opportunity is full: there's no budget left for another worker to claim it.",
    "OPPORTUNITY_ENDED": "This opportunity has ended, so it can't be claimed.",
    "NO_OPPORTUNITY_ACCESS": "This worker hasn't been invited to this opportunity.",
    FAILED_USER_CREATE: (
        "CommCare HQ refused to create this worker's mobile user. Trying again won't help until it's fixed on "
        "HQ: ask the opportunity's admin to check the project space has the COMMCARE_CONNECT feature flag and "
        "that Connect's API key for it belongs to an HQ web user who can edit mobile workers."
    ),
    SIGN_IN_BUSY: "Signing this worker in to PersonalID is taking longer than usual. Try again in a moment.",
    "INVALID_FLAG": "Connect didn't accept the payment confirmation.",
    START_LEARN_FAILED: (
        "Connect couldn't start learning for this worker. The usual cause is that the worker has no "
        "invite to this opportunity — check the opportunity's invites in Connect."
    ),
    LEARNING_INCOMPLETE: (
        "This worker can't claim yet: every learn module must be complete and an assessment passed first."
    ),
    "NOT_CLAIMED": "Claim the opportunity before delivering.",
    # The form engine
    ENGINE_NOT_CONFIGURED: (
        "The form engine isn't configured on this labs server yet, so forms can't be filled in here."
    ),
    ENGINE_AUTH_FAILED: (
        "The form engine didn't accept labs' request (check CONNECT_WEB_FORMPLAYER_KEY matches the engine's key)."
    ),
    ENGINE_BUSY: "The form engine is busy with another request for this worker. Try again in a moment.",
    SESSION_EXPIRED: "This form session has expired. Start the form again.",
    SESSION_UNKNOWN: "This form session isn't one labs opened for this worker. Start the form again.",
    NO_RELEASED_BUILD: "CommCare HQ has no released build of this app, so it can't be run yet.",
    # Messaging (connect-id messaging/const.py ErrorCodes, and messaging.py's own)
    "NO_USER_CONSENT": "This channel is turned off. Turn it on to send messages.",
    "CHANNEL_DOES_NOT_EXIST": "PersonalID doesn't know this channel any more.",
    "NO_CHANNEL": "This worker has no such messaging channel.",
    "NO_CONSENT": "Turn this channel on before sending.",
    "NO_CHANNEL_KEY": (
        "Labs couldn't get this channel's key from its message server, so its messages can't be read or sent yet."
    ),
    "ATTACHMENT_GONE": "This attachment is no longer available.",
    "ATTACHMENT_TOO_LARGE": "That attachment is too large to show here.",
}


def user_message(exc: Exception) -> str:
    """Plain-language text for any exception a view catches."""
    if isinstance(exc, ConnectWebError):
        return exc.user_message
    return ConnectWebError.default_message
