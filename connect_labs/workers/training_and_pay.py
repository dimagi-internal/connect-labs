"""Training and pay across an opportunity or a programme: who is trained, who has been paid, what is owed.

Read from Connect's own exports through ``get_export_client``, so a simulated opportunity's fixtures and a
real one's records are the same page. Pure below ``opportunity_rows``: the view fetches, this arranges.
"""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal

from connect_labs.pulse.normalize import decimal_or_none

from .connect_facade.shapes import as_bool, parse_ts

ENDPOINTS = ("user_data", "completed_module", "assessment", "payment")


def fetch(opportunity_id: int, access_token: str) -> dict:
    """The exports the page reads, and the opportunity's own detail."""
    from connect_labs.labs.integrations.connect.factory import get_export_client

    with get_export_client(opportunity_id=opportunity_id, access_token=access_token, timeout=60.0) as client:
        base = f"/export/opportunity/{opportunity_id}/"
        found = {name: client.fetch_all(f"{base}{name}/") for name in ENDPOINTS}
        detail = client.fetch_all(base) or [{}]
    found["currency"] = detail[0].get("currency") or ""
    return found


def _day(value):
    parsed = parse_ts(value)
    return parsed.date() if parsed else None


def opportunity_rows(data: dict) -> list[dict]:
    """One row per worker, by name."""
    modules: dict[str, set] = defaultdict(set)
    for m in data["completed_module"]:
        if m.get("module") is not None:
            modules[m.get("username")].add(str(m["module"]))
    tries: dict[str, list] = defaultdict(list)
    for a in sorted(data["assessment"], key=lambda a: str(a.get("date") or "")):
        tries[a.get("username")].append(a)
    paid: dict[str, list] = defaultdict(list)
    for p in data["payment"]:
        paid[p.get("username")].append(p)

    rows = []
    for w in data["user_data"]:
        username = w.get("username")
        attempts = tries.get(username) or []
        passed_at = next((n for n, a in enumerate(attempts, 1) if as_bool(a.get("passed"))), None)
        payments = paid.get(username) or []
        earned = decimal_or_none(w.get("payment_accrued"))
        amount = sum((decimal_or_none(p.get("amount")) or Decimal(0) for p in payments), Decimal(0))
        rows.append(
            {
                "username": username,
                "name": w.get("name") or username,
                "modules": len(modules.get(username) or ()),
                "trained_on": _day(w.get("completed_learn_date")),
                "score": max((a.get("score") or 0 for a in attempts), default=None),
                "pass_mark": attempts[-1].get("passing_score") if attempts else None,
                "tries": passed_at,
                "earned": earned,
                "paid": amount,
                "owed": max((earned or Decimal(0)) - amount, Decimal(0)),
                "last_paid": max((d for d in (_day(p.get("date_paid")) for p in payments) if d), default=None),
                "payments": len(payments),
                "confirmed": sum(1 for p in payments if as_bool(p.get("confirmed"))),
            }
        )
    return sorted(rows, key=lambda r: str(r["name"]))


def roll_up(rows: list[dict]) -> dict:
    """The counts a programme reads for one partner."""
    return {
        "workers": len(rows),
        "trained": sum(1 for r in rows if r["trained_on"]),
        "first_time": sum(1 for r in rows if r["tries"] == 1),
        "passed": sum(1 for r in rows if r["tries"]),
        "earned": sum((r["earned"] or Decimal(0) for r in rows), Decimal(0)),
        "paid": sum((r["paid"] for r in rows), Decimal(0)),
        "owed": sum((r["owed"] for r in rows), Decimal(0)),
        "payments": sum(r["payments"] for r in rows),
        "confirmed": sum(r["confirmed"] for r in rows),
        "last_paid": max((r["last_paid"] for r in rows if r["last_paid"]), default=None),
    }


def total(roll_ups: list[dict]) -> dict:
    """Partners together. Money only when they are all paid in one currency (the caller checks)."""
    keys = ("workers", "trained", "first_time", "passed", "earned", "paid", "owed", "payments", "confirmed")
    return {k: sum(r[k] for r in roll_ups) for k in keys}
