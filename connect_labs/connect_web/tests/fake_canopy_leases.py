"""A stand-in for canopy-web's site lease API (``POST /api/sites/capability-leases``) in tests.

It answers the four ops the way canopy's ``apps/capabilities/site_leases.py`` does: ``list`` (slots
with ``name``/``phone``/``reservation``/``lease``/``mine``, and the live reservations), ``acquire``
(refused 409 naming the holder or the reservation, 403 for a reservation the person is not a holder
of; never queued), ``heartbeat`` and ``release`` (404 ``not_found`` for a lease labs never took).
Installed in place of `canopy_lease._post`, so the signing is tested separately.
"""

from __future__ import annotations

import itertools

SITE = "connect-labs"


class FakeCanopyLeases:
    def __init__(self, slots: dict[str, dict]):
        #: slot → {"name", "phone"}
        self.slots = {k: dict(v) for k, v in slots.items()}
        #: lease_id → {"slot", "holder", "status", "site", "reservation", "person", "held_by"}
        self.leases: dict[str, dict] = {}
        #: name → {"slots", "holders", "reason", "expires_at"}
        self.reservations: dict[str, dict] = {}
        self.calls: list[dict] = []
        self.down = False
        self._ids = itertools.count(1)

    # -- test controls ---------------------------------------------------------------------

    def device(self, slot: str, holder: str = "ACE device session", who: str = "ace@dimagi-ai.com") -> str:
        """A device session takes `slot` (a lease with no site)."""
        return self._lease(slot, holder, site=None, held_by=f"{holder} ({who})")

    def reserve(
        self, name: str, slots, *, holders=(), reason: str = "", expires_at: str = "2026-12-24T12:00:00+00:00"
    ):
        self.reservations[name] = {
            "slots": list(slots),
            "holders": list(holders),
            "reason": reason,
            "expires_at": expires_at,
        }

    def idle_out(self, lease_id: str) -> None:
        """canopy releases a lease nobody heartbeated for 15 minutes."""
        self.leases[lease_id]["status"] = "released"

    def live(self, slot: str) -> dict | None:
        return next((x for x in self.leases.values() if x["slot"] == slot and x["status"] == "ready"), None)

    def ops(self, op: str) -> list[dict]:
        return [c for c in self.calls if c["op"] == op]

    # -- the API -------------------------------------------------------------------------------

    def __call__(self, claims: dict):
        self.calls.append(dict(claims))
        if self.down:
            import httpx

            raise httpx.ConnectError("canopy is down")
        op = claims["op"]
        return getattr(self, f"_{op}")(claims)

    def _lease(self, slot, holder, *, site, held_by, reservation="", person="") -> str:
        lease_id = f"00000000-0000-0000-0000-{next(self._ids):012d}"
        self.leases[lease_id] = {
            "slot": slot,
            "holder": holder,
            "status": "ready",
            "site": site,
            "reservation": reservation,
            "person": person,
            "held_by": held_by,
        }
        return lease_id

    def _view(self, lease_id: str) -> dict:
        lease = self.leases[lease_id]
        return {
            "lease_id": lease_id,
            "slot": lease["slot"],
            "status": lease["status"],
            "ready": lease["status"] == "ready",
            "holder": lease["holder"],
            "held_by": lease["held_by"],
            "reservation": lease["reservation"] or None,
            "site": lease["site"],
            "expires_at": "2026-12-05T16:00:00+00:00",
            "idle_release_s": 900,
            "reason": "",
        }

    def _reservation_of(self, slot: str) -> str | None:
        return next((n for n, r in self.reservations.items() if slot in r["slots"]), None)

    def _list(self, claims):
        slots = []
        for slot, row in self.slots.items():
            live = self.live(slot)
            slots.append(
                {
                    "slot": slot,
                    "name": row.get("name", ""),
                    "phone": row.get("phone", ""),
                    "reservation": self._reservation_of(slot),
                    "lease": self._view(self._id_of(live)) if live else None,
                    "mine": bool(live and live["site"] == SITE),
                }
            )
        reservations = [
            {
                "name": n,
                "slots": r["slots"],
                "reason": r["reason"],
                "holders": r["holders"],
                "expires_at": r["expires_at"],
            }
            for n, r in self.reservations.items()
        ]
        return 200, {
            "agent": claims["agent"],
            "capability": claims["capability"],
            "slots": slots,
            "reservations": reservations,
        }

    def _id_of(self, lease: dict) -> str:
        return next(k for k, v in self.leases.items() if v is lease)

    def _acquire(self, claims):
        slot, holder = claims.get("slot"), claims.get("holder")
        if slot not in self.slots or not holder:
            return 400, {"code": "malformed", "detail": "an acquire names the slot and the holder"}
        live = self.live(slot)
        if live is not None:
            return 409, {"code": "refused", "detail": f"{slot} is held by {live['held_by']}; try another slot"}
        reserved = self._reservation_of(slot)
        if reserved is not None:
            if claims.get("reservation") != reserved:
                r = self.reservations[reserved]
                return 409, {
                    "code": "refused",
                    "detail": f"slot {slot} is held for reservation '{reserved}' ({r['reason']}), until "
                    f"{r['expires_at']}; acquire with \"reservation\": \"{reserved}\" if you are one of its holders",
                }
            if claims.get("person") not in self.reservations[reserved]["holders"]:
                return 403, {"code": "refused", "detail": f"you are not a holder of reservation '{reserved}'"}
        lease_id = self._lease(
            slot,
            holder,
            site=SITE,
            held_by=f"{holder} (site {SITE})",
            reservation=claims.get("reservation") or "",
            person=claims.get("person") or "",
        )
        return 200, {"lease": self._view(lease_id)}

    def _own(self, claims):
        lease_id = claims.get("lease_id")
        lease = self.leases.get(lease_id)
        if lease is None or lease["site"] != SITE:
            return None
        return lease_id

    def _heartbeat(self, claims):
        lease_id = self._own(claims)
        if lease_id is None:
            return 404, {"code": "not_found", "detail": f"{SITE} holds no lease {claims.get('lease_id')!r}"}
        return 200, {"lease": self._view(lease_id)}

    def _release(self, claims):
        lease_id = self._own(claims)
        if lease_id is None:
            return 404, {"code": "not_found", "detail": f"{SITE} holds no lease {claims.get('lease_id')!r}"}
        self.leases[lease_id]["status"] = "released"
        return 200, {"lease": self._view(lease_id)}
