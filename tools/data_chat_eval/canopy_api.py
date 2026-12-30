"""Read a canopy conversation back, as ace (its canopy PAT), to know exactly what happened.

The panel shows the words; canopy's session API also says when the turn finished
(``turn_status``) and which tools the agent called with what input. ace started the
conversation (labs vouched for ace@dimagi-ai.com, the canopy user its PAT belongs to), so
the PAT may read it. A SENSITIVE conversation's words are sealed to its people and come
back as metadata only; the harness then falls back to the panel's text.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import httpx

DEFAULT_BASE = "https://canopy.dimagi.com"
ENV_FILES = (Path.home() / ".ace" / ".env", Path.home() / ".claude" / "plugins" / "data" / "ace-ace" / ".env")
#: turn_status.state values after which nothing more will arrive for the turn.
TERMINAL = {"done", "failed", "error", "cancelled", "canceled", "stopped", "timed_out"}


def ace_canopy_token() -> str | None:
    if os.environ.get("CANOPY_WEB_PAT"):
        return os.environ["CANOPY_WEB_PAT"]
    for path in ENV_FILES:
        if path.exists():
            for line in path.read_text().splitlines():
                if line.startswith("CANOPY_WEB_PAT="):
                    value = line.split("=", 1)[1].strip().strip('"').strip("'")
                    if value:
                        return value
    return None


def _waiting_grant(resp, agent: str) -> dict | None:
    waiting = resp.json() if resp.status_code == 200 else []
    return next((g for g in waiting if g.get("agent") == agent and g.get("requested")), None)


class CanopyAPI:
    def __init__(self, token: str | None = None, base: str = DEFAULT_BASE):
        token = token or ace_canopy_token()
        self.enabled = bool(token)
        self.base = base.rstrip("/")
        self._http = httpx.Client(timeout=30, headers={"Authorization": f"Bearer {token}"} if token else {})

    def me(self) -> dict | None:
        if not self.enabled:
            return None
        resp = self._http.get(f"{self.base}/api/me/")
        return resp.json() if resp.status_code == 200 else None

    def confirm_own_permission(self, agent: str) -> tuple[bool, str]:
        """Answer the panel's "may this agent act as you here?" for the login this token belongs to.

        A person confirms with a passkey; an agent's own login confirms its own through canopy's
        testing route, once an admin has allowed it. ``(True, "")`` when confirmed, ``(False,
        reason)`` when canopy refused, ``(False, "")`` when nothing is waiting."""
        try:
            resp = self._http.get(f"{self.base}/api/me/host-grants/waiting")
            grant = _waiting_grant(resp, agent)
            if grant is None:
                return False, ""
            done = self._http.post(f"{self.base}/api/me/host-grants/{grant['id']}/confirm-as-agent", json={})
            if done.status_code < 300:
                return True, ""
            # Another conversation of the same run may have confirmed it in between: then nothing waits.
            again = self._http.get(f"{self.base}/api/me/host-grants/waiting")
            if again.status_code == 200 and _waiting_grant(again, agent) is None:
                return True, ""
            return False, str(done.json().get("detail") or f"HTTP {done.status_code}")
        except (httpx.HTTPError, ValueError):
            return False, ""

    def why_not_run(self, session_id: str) -> str:
        """Why canopy ended this conversation's newest turn without running it, in its own words."""
        try:
            resp = self._http.get(f"{self.base}/api/harness/turns/", params={"limit": 30})
        except httpx.HTTPError:
            return ""
        turns = resp.json() if resp.status_code == 200 else []
        return next((t.get("result_note") or "" for t in turns if t.get("canopy_session_id") == session_id), "")

    def session(self, session_id: str) -> dict | None:
        if not self.enabled:
            return None
        try:
            resp = self._http.get(f"{self.base}/api/canopy-sessions/{session_id}", params={"full": "true"})
        except httpx.HTTPError:
            return None
        return resp.json() if resp.status_code == 200 else None


def _asked_at(session: dict, user_text: str, ordinal: int | None) -> int | None:
    """Index of the message that asked ``user_text``: by its words, or -- in a sealed
    conversation, whose words canopy does not return -- by its place among the person's
    messages (``ordinal``, 0-based)."""
    messages = session.get("messages") or []
    found = None
    for i, m in enumerate(messages):
        if m.get("role") == "user" and (m.get("plaintext") or "").strip() == user_text.strip():
            found = i
    if found is None and ordinal is not None and session.get("sensitive"):
        asked = [i for i, m in enumerate(messages) if m.get("role") == "user" and _human(m)]
        found = asked[ordinal] if ordinal < len(asked) else None
    return found


def _human(m: dict) -> bool:
    origin = ((m.get("content") or {}).get("record") or {}).get("turn_origin")
    return origin in (None, "human")


def turn_finished(session: dict, user_text: str, ordinal: int | None = None) -> bool:
    """Whether the turn that answers ``user_text`` (the latest such message) is over."""
    if _asked_at(session, user_text, ordinal) is None:
        return False  # our message has not landed yet
    status = session.get("turn_status") or {}
    return status.get("state") in TERMINAL and bool(status.get("settled", True)) and not session.get("running")


def never_ran(session: dict) -> bool:
    """Whether canopy ended the turn before anyone took it up, so no message will ever land
    (the asker is not on the agent's access list, say). Waiting longer changes nothing."""
    status = session.get("turn_status") or {}
    ended = status.get("state") in TERMINAL and bool(status.get("settled", True))
    return ended and not status.get("claimed_at") and not session.get("messages")


def turn_slice(session: dict, user_text: str, ordinal: int | None = None) -> list[dict]:
    """The messages of the turn that answers ``user_text``: everything after it."""
    messages = session.get("messages") or []
    start = _asked_at(session, user_text, ordinal)
    if start is None:
        return []
    out = []
    for m in messages[start + 1 :]:
        if m.get("role") == "user" and _human(m):
            break
        out.append(m)
    return out


def tool_calls(turn: list[dict]) -> list[dict]:
    """``[{name, short, input, is_error, result}]`` for the turn, short = the tool's own name."""
    results = {}
    for m in turn:
        if m.get("role") == "tool_result":
            content = m.get("content") or {}
            results[content.get("tool_use_id")] = (bool(content.get("is_error")), m.get("plaintext") or "")
    calls = []
    for m in turn:
        if m.get("role") != "tool_use":
            continue
        content = m.get("content") or {}
        name = content.get("name") or ""
        is_error, result = results.get(content.get("id"), (False, ""))
        call = {
            # A sealed conversation keeps the tool's name, never its input or result.
            "sealed": content.get("redacted") == "sensitive",
            "name": name,
            "short": name.rsplit("__", 1)[-1],
            "input": content.get("input"),
            "is_error": is_error,
            "result": result[:2000],
        }
        calls.append(through_gateway(call))
    return calls


#: canopy's gateway to the page's site: every turn on a labs page reaches labs through it,
#: as the person who sent -- the agent's owner included (canopy-web#2142).
GATEWAY_TOOLS = ("site_call", "site_read")
#: The site's own refusal inside a gateway call that canopy delivered (`is_error` in its body).
_SITE_ERROR = re.compile(r'"is_error"\s*:\s*true')


def through_gateway(call: dict) -> dict:
    """A ``site_call`` as the labs tool it called: ``short`` and ``input`` are the inner
    tool's (``via`` keeps ``site_call``), and the site's own refusal counts as an error.
    So every check reads a gateway call the way it reads a direct one. A sealed call keeps
    no input, so it stays ``site_call``."""
    if call["sealed"] or call["short"] != "site_call":
        return call
    given = call.get("input")
    if isinstance(given, str):
        try:
            given = json.loads(given)
        except ValueError:
            return call
    if not isinstance(given, dict) or not isinstance(given.get("tool"), str):
        return call
    inner = given["tool"].rsplit("__", 1)[-1]
    arguments = given.get("arguments")
    return {
        **call,
        "via": "site_call",
        "short": inner,
        "input": arguments if isinstance(arguments, dict) else {},
        "is_error": call["is_error"] or bool(_SITE_ERROR.search(call.get("result") or "")),
    }


def reply_text(turn: list[dict]) -> str:
    return "\n\n".join((m.get("plaintext") or "").strip() for m in turn if m.get("role") == "assistant").strip()
