"""One lock per test worker: Connect Web takes canopy-web's ``test-worker`` lease on every checkout.

ACE's Connect test workers are the same PersonalID accounts a device session signs in as, and a
device session checks them out through canopy-web's capability pool (agent ``ace``, capability
``test-worker``, slots ``worker-1`` … ``worker-10``). Two locks on one account let a person in
Connect Web and an emulator sign each other out. So every Connect Web checkout -- a person at the
picker or an agent through ``connect_web_checkout`` -- takes the SAME canopy lease on the worker's
slot, heartbeats it while the checkout is in use, and releases it when the checkout ends
(`service.check_out`, `service.touch`, `service._end`).

The wire is canopy's site lease API: ``POST {CANOPY_BASE_URL}/api/sites/capability-leases``, the
body a compact JWS (``Content-Type: application/jwt``) signed with labs' host-site key -- the key
labs already signs contact updates with (``labs.canopy.host_settings()``): ``typ``
``canopy-capability-lease+jwt``, ``iss`` = labs' host-site name, ``aud`` = that URL, 60 seconds, a
single-use ``jti``, ``canopy_workspace`` when known, and ``op`` (``list`` | ``acquire`` |
``heartbeat`` | ``release``), ``agent``, ``capability``.

A worker's slot is found by phone (canopy's slot ``phone`` is the worker's PersonalID number),
falling back to the slot's ``name`` == the worker's display name; a worker with no slot takes no
lease. ``list`` is cached for `LIST_TTL` seconds.

**Canopy is never a reason a demo can't start.** Off (`enabled` false: no signing key, no canopy
URL, or ``CONNECT_WEB_CANOPY_POOL`` empty) Connect Web behaves exactly as before. Unreachable, a 5xx,
a missing route (canopy not deployed yet) or a refusal of labs ITSELF (a bad signature, the site
not allowed on the pool) is `CanopyUnavailable`: logged, and the checkout goes ahead without a
lease (the next use tries again). Only canopy saying the SLOT is someone else's -- an acquire's 409,
or its 403 for a reservation this person may not act for -- refuses (`CanopyRefused`, its ``detail`` naming the
holder or the reservation). The signed request and the key never reach a log or an error.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any

import httpx
from django.conf import settings

from . import cache as lcache
from . import http

logger = logging.getLogger(__name__)

PATH = "/api/sites/capability-leases"
TYP = "canopy-capability-lease+jwt"
#: The request's lifetime; canopy accepts at most 60 s.
LIFETIME = 60
#: How long a ``list`` answer is reused (the picker, slot lookups).
LIST_TTL = 30
#: After canopy could not be reached, how long nothing more is sent to it (a page never waits on
#: a dead canopy once per worker).
DOWN_TTL = 30
#: One call's whole time budget: a person is waiting at a page.
BUDGET_SECONDS = 5.0
HOLDER_MAX = 120

_LIST_KEY = f"{lcache.PREFIX}:canopy:list"
_DOWN_KEY = f"{lcache.PREFIX}:canopy:down"


class CanopyError(Exception):
    pass


class CanopyUnavailable(CanopyError):
    """Canopy could not answer for the pool: proceed without a lease (logged)."""


class CanopyRefused(CanopyError):
    """Canopy said no for this slot (409, or a reservation's 403). ``detail`` names who holds it."""

    def __init__(self, status: int, code: str, detail: str):
        super().__init__(detail)
        self.status, self.code, self.detail = status, code, detail


class LeaseGone(CanopyError):
    """Canopy holds no such lease for labs (404 not_found): it was released or never existed."""


@dataclass(frozen=True)
class Lease:
    lease_id: str
    slot: str
    ready: bool
    status: str
    held_by: str = ""
    reservation: str = ""

    @classmethod
    def of(cls, body: dict) -> Lease:
        lease = body.get("lease") if isinstance(body, dict) else None
        if not isinstance(lease, dict) or not lease.get("lease_id"):
            raise CanopyUnavailable("canopy's lease answer has no lease")
        return cls(
            lease_id=str(lease["lease_id"]),
            slot=str(lease.get("slot") or ""),
            ready=bool(lease.get("ready")),
            status=str(lease.get("status") or ""),
            held_by=str(lease.get("held_by") or ""),
            reservation=str(lease.get("reservation") or ""),
        )


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


def pool() -> tuple[str, str] | None:
    """``(agent, capability)`` from ``CONNECT_WEB_CANOPY_POOL`` (``ace/test-worker``), or None when off."""
    raw = (getattr(settings, "CONNECT_WEB_CANOPY_POOL", "") or "").strip()
    agent, _, capability = raw.partition("/")
    if not agent.strip() or not capability.strip():
        return None
    return agent.strip(), capability.strip()


def _host() -> dict:
    from connect_labs.labs.canopy import host_settings

    return host_settings()


def enabled() -> bool:
    """Connect Web takes canopy leases: a pool is named and labs can sign for its canopy."""
    if pool() is None:
        return False
    try:
        host = _host()
    except Exception:  # noqa: BLE001 — labs' canopy settings unreadable: behave as before
        logger.warning("connect_web canopy: host settings unreadable; leases off", exc_info=True)
        return False
    return bool(host.get("SIGNING_KEY") and host.get("CANOPY_BASE_URL") and host.get("APP_NAME"))


def url(host: dict | None = None) -> str:
    from canopy_sdk.contract import normalize_url

    return normalize_url((host or _host())["CANOPY_BASE_URL"]) + PATH


# ---------------------------------------------------------------------------
# The wire
# ---------------------------------------------------------------------------


def sign(claims: dict, host: dict | None = None, *, now: float | None = None) -> str:
    """The signed request: labs' host-site key, exactly as its contact updates are signed."""
    from canopy_sdk import contract
    from canopy_sdk.jose import new_jti
    from canopy_sdk.jose import sign as jws_sign
    from canopy_sdk.keys import load_private_key, public_jwk

    host = host or _host()
    key = load_private_key(host["SIGNING_KEY"], what="the site signing key")
    issued = int(time.time() if now is None else now)
    body = {"iss": host["APP_NAME"], "aud": url(host), "iat": issued, "exp": issued + LIFETIME, "jti": new_jti()}
    workspace = contract.parse_workspace_claim(host.get("WORKSPACE") or None)
    if workspace:
        body[contract.WORKSPACE_CLAIM] = workspace
    body.update(claims)
    return jws_sign(body, key, headers={"kid": public_jwk(key)["kid"], "typ": TYP})


def _post(claims: dict) -> tuple[int, Any]:
    """Send one signed request; ``(status, json body or None)``. Raises httpx errors."""
    host = _host()
    token = sign(claims, host)
    response = http.shared_client("canopy").post(
        url(host),
        content=token.encode("ascii"),
        headers={"Content-Type": "application/jwt", "Accept": "application/json"},
        timeout=http.attempt_timeout(BUDGET_SECONDS, BUDGET_SECONDS),
    )
    return response.status_code, http.json_or_none(response)


def _slot_refusal(op: str, status: int, code: str, detail: str) -> bool:
    """canopy refusing the SLOT (someone holds it, or a reservation this person can't act for) --
    as opposed to refusing labs itself (no grant, a tenant mix-up), which must never block."""
    if op != "acquire" or code != "refused":
        return False
    return status == 409 or (status == 403 and "reservation" in detail)


def call(op: str, *, through_outage: bool = False, **claims) -> dict:
    """One ``op`` on the configured pool. Raises `CanopyRefused`, `LeaseGone` or `CanopyUnavailable`.

    For `DOWN_TTL` seconds after canopy could not be reached nothing is sent, except with
    `through_outage` (a release: a lease left live would refuse the worker's next checkout)."""
    which = pool()
    if which is None:
        raise CanopyUnavailable("no canopy pool configured")
    if not through_outage and lcache._get(_DOWN_KEY) is not lcache._MISS:
        raise CanopyUnavailable("canopy was unreachable a moment ago")
    agent, capability = which
    try:
        status, body = _post({"op": op, "agent": agent, "capability": capability, **claims})
    except httpx.HTTPError as exc:
        _down(f"{op}: {type(exc).__name__}")
        raise CanopyUnavailable(f"canopy could not be reached ({type(exc).__name__})") from None
    except Exception as exc:  # noqa: BLE001 — a bad key or setting: never block a checkout on it
        logger.warning("connect_web canopy %s: could not sign the request (%s)", op, type(exc).__name__)
        raise CanopyUnavailable("labs could not sign a canopy request") from None
    if 200 <= status < 300 and isinstance(body, dict):
        return body
    code = str(body.get("code") or "") if isinstance(body, dict) else ""
    detail = str(body.get("detail") or "") if isinstance(body, dict) else ""
    if status == 404 and code == "not_found":
        raise LeaseGone(detail or "canopy holds no such lease")
    if _slot_refusal(op, status, code, detail):
        raise CanopyRefused(status, code, detail or f"canopy refused the {op} (HTTP {status})")
    # 5xx, a route canopy doesn't have yet (404 without a code), or labs itself refused.
    if status >= 500 or (status == 404 and not code):
        _down(f"{op}: HTTP {status}")
    else:
        logger.warning("connect_web canopy %s: HTTP %s %s %s", op, status, code, detail[:200])
    raise CanopyUnavailable(f"canopy answered HTTP {status}{' ' + code if code else ''}")


def _down(why: str) -> None:
    logger.warning("connect_web canopy unavailable (%s); going on without leases for %ss", why, DOWN_TTL)
    lcache._set(_DOWN_KEY, 1, DOWN_TTL)


# ---------------------------------------------------------------------------
# The pool listing and a worker's slot
# ---------------------------------------------------------------------------


def listing(*, fresh: bool = False) -> dict | None:
    """canopy's ``list`` for the pool (cached `LIST_TTL` s), or None when off or unavailable."""
    if not enabled():
        return None
    if not fresh:
        cached = lcache._get(_LIST_KEY)
        if cached is not lcache._MISS:
            return cached or None
    try:
        body = call("list")
    except CanopyError as exc:
        logger.info("connect_web canopy list: %s", exc)
        return None
    lcache._set(_LIST_KEY, body, LIST_TTL)
    return body


def forget_listing() -> None:
    lcache._delete(_LIST_KEY)


def slot_row(worker, body: dict | None) -> dict | None:
    """The listing's row for `worker`: by phone, else by name; None when the pool has no such slot."""
    if not body:
        return None
    rows = [r for r in body.get("slots") or [] if isinstance(r, dict)]
    phone = (getattr(worker, "phone_number", "") or "").strip()
    for row in rows:
        if phone and (row.get("phone") or "").strip() == phone:
            return row
    name = (getattr(worker, "display_name", "") or "").strip().casefold()
    for row in rows:
        if name and (row.get("name") or "").strip().casefold() == name:
            return row
    return None


def slot_for(worker) -> str:
    row = slot_row(worker, listing())
    return str(row["slot"]) if row and row.get("slot") else ""


def worker_view(worker, body: dict | None) -> dict | None:
    """What the picker and ``connect_web_workers`` show of a worker's slot, or None when not mapped.

    ``{slot, held_by, held_elsewhere, reservation: {name, reason, expires_at, holders} | None}``;
    ``held_elsewhere`` is a live canopy lease that is not labs' own (a device session, say).
    """
    row = slot_row(worker, body)
    if row is None:
        return None
    lease = row.get("lease") if isinstance(row.get("lease"), dict) else None
    held_elsewhere = bool(lease and not row.get("mine"))
    reservation = None
    if row.get("reservation"):
        found = next(
            (r for r in body.get("reservations") or [] if isinstance(r, dict) and r.get("name") == row["reservation"]),
            {},
        )
        reservation = {
            "name": row["reservation"],
            "reason": found.get("reason") or "",
            "expires_at": found.get("expires_at"),
            "holders": list(found.get("holders") or []),
        }
    return {
        "slot": row.get("slot"),
        "held_by": (lease.get("held_by") or lease.get("holder") or "") if held_elsewhere else "",
        "held_elsewhere": held_elsewhere,
        "reservation": reservation,
    }


# ---------------------------------------------------------------------------
# Leases
# ---------------------------------------------------------------------------


def holder_label(user_name: str, agent_holder: str = "") -> str:
    """Who holds the lease, in words (≤120): ``"<holder> (<labs user>) in connect-web"`` for an
    agent's handled checkout, ``"<person> in connect-web"`` for a person's."""
    tail = " in connect-web"
    user_name = (user_name or "someone").strip()
    agent_holder = (agent_holder or "").strip()
    if agent_holder:
        suffix = f" ({user_name}){tail}"
        room = HOLDER_MAX - len(suffix)
        if room < 8:  # an absurd user name: keep the agent's words
            return (agent_holder[: HOLDER_MAX - len(tail)] + tail)[:HOLDER_MAX]
        return agent_holder[:room].rstrip() + suffix
    return user_name[: HOLDER_MAX - len(tail)].rstrip() + tail


def acquire(slot: str, holder: str, *, person: str = "", reservation: str = "") -> Lease:
    claims: dict[str, Any] = {"slot": slot, "holder": holder[:HOLDER_MAX]}
    if person:
        claims["person"] = person[:254]
    if reservation:
        claims["reservation"] = reservation[:60]
    lease = Lease.of(call("acquire", **claims))
    forget_listing()
    return lease


def heartbeat(lease_id: str) -> Lease:
    return Lease.of(call("heartbeat", lease_id=lease_id))


def release(lease_id: str, *, reason: str = "") -> None:
    """Best effort: a lease canopy no longer holds, or a canopy outage, is logged, never raised
    (canopy releases an idle lease on its own after 15 minutes)."""
    if not lease_id or not enabled():
        return
    claims: dict[str, Any] = {"lease_id": lease_id}
    if reason:
        claims["reason"] = reason[:200]
    try:
        call("release", through_outage=True, **claims)
    except LeaseGone:
        pass
    except CanopyError as exc:
        logger.warning("connect_web canopy: could not release lease %s (%s)", lease_id, exc)
    forget_listing()
