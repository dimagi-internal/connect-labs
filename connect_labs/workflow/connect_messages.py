"""Push notifications to workers' Connect app, sent through Connect's own API.

A Labs conversation (``connect_labs/messaging``) or an Open Chat Studio one is
different: this is the one-way notification Connect's "Send Message" page sends.

Checked against commcare-connect (``opportunity/api/views/automation.py``
``WorkerMessageView``, #1897):

* ``POST /api/opportunities/<uuid>/workers/message/`` (JSON ``{usernames, title,
  body}``, scope ``write``): 202 with the usernames once the message is QUEUED (it is
  sent in the background, so 202 is not proof it was delivered); 400 ``{usernames,
  error}``, with nothing sent, when a username is not a worker who accepted the
  opportunity; 404 unless the caller is an admin of an organization with admin access
  to the opportunity; 403 for a token without ``write``. A blank title reads
  "Notification from Connect". The opportunity is named by its UUID only.
"""

from __future__ import annotations

import logging

import httpx

from connect_labs.workflow.connect_tasks import TIMEOUT, _base, _headers

logger = logging.getLogger(__name__)


class ConnectMessageError(Exception):
    """Connect refused or failed to take a message. ``public_message`` is safe to show.

    ``maybe_sent`` is True when Labs cannot tell whether Connect took it (no answer, or
    a server error after the request went out): sending again could reach the worker twice.
    """

    def __init__(self, public_message: str, *, http_status: int | None = None, maybe_sent: bool = False):
        self.public_message = public_message
        # Not named ``status_code``: actions._plain_error replaces a 404's own reason with a generic line.
        self.http_status = http_status
        self.maybe_sent = maybe_sent
        super().__init__(public_message)


MAYBE_SENT = (
    "Connect did not confirm the notification, so it may have been sent. Check with the worker before resending."
)


def _refusal(response: httpx.Response) -> str:
    if response.status_code in (401, 403):
        return (
            "Connect refused: this Labs sign-in cannot send notifications in Connect. "
            "Sign out of Labs and sign in again, then retry."
        )
    if response.status_code == 404:
        return "Only an admin of an organization that manages this opportunity in Connect can send notifications."
    try:
        body = response.json()
    except ValueError:
        body = None
    if isinstance(body, dict):
        if isinstance(body.get("error"), str) and body["error"].strip():
            return f"Connect sent nothing: {body['error'].strip()}"[:300]
        for value in body.values():
            first = value[0] if isinstance(value, list) and value else value
            if isinstance(first, str) and first.strip():
                return f"Connect sent nothing: {first.strip()}"[:300]
    return f"Connect did not accept the notification (HTTP {response.status_code})."


def send_push_notification(
    access_token: str, opportunity_uuid: str, *, usernames: list[str], title: str, body: str
) -> None:
    """Queue one notification to these workers, as the person whose token it is."""
    url = f"{_base()}/api/opportunities/{opportunity_uuid}/workers/message/"
    try:
        response = httpx.post(
            url,
            headers=_headers(access_token, "application/json"),
            json={"usernames": usernames, "title": title, "body": body},
            timeout=TIMEOUT,
        )
    except (httpx.ConnectError, httpx.ConnectTimeout) as e:
        # The request never went out, so nothing can have been sent.
        raise ConnectMessageError("Connect could not be reached, so nothing was sent.") from e
    except httpx.HTTPError as e:
        raise ConnectMessageError(MAYBE_SENT, maybe_sent=True) from e
    if response.status_code == 202:
        return
    if response.status_code >= 500:
        raise ConnectMessageError(MAYBE_SENT, http_status=response.status_code, maybe_sent=True)
    raise ConnectMessageError(_refusal(response), http_status=response.status_code)
