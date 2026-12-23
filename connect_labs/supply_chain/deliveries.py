"""Every delivery of a program on one page: supplier to store, then store to each partner's store.

A buyer who supplies several local partners from one store had the journey in pieces: the supplier's dispatch on the
shipment, what was counted in on the order, and each partner's delivery as a row under Distribution. Nobody could
see, in one place, who has their goods, who is waiting and what arrived short, nor look at a photo of any of it.

Pure over the dicts the operations return: the view fetches, this arranges, and the tests hand it dicts.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

IMAGE_PREFIX = "image/"


def _dec(value) -> Decimal:
    return Decimal(str(value)) if value not in (None, "") else Decimal(0)


def _day(value) -> date | None:
    if not value:
        return None
    return value if isinstance(value, date) else date.fromisoformat(str(value)[:10])


def is_photo(document) -> bool:
    """A picture labs holds itself. A linked picture is never drawn: that would send each reader to another site."""
    return bool(document.get("is_stored")) and (document.get("content_type") or "").startswith(IMAGE_PREFIX)


def photos_by(documents, link) -> dict[int, list[dict]]:
    """{record id: its photos, oldest first} for one kind of link ("shipment", "receipt", "consignment")."""
    found: dict[int, list[dict]] = {}
    for document in sorted(documents, key=lambda d: d["id"]):
        target = (document.get("links") or {}).get(f"{link}_id")
        if target is not None and is_photo(document):
            found.setdefault(target, []).append(document)
    return found


def _late(expected, arrived, today) -> int:
    """Whole days past the expected day, on arrival or so far. 0 when nobody gave a day."""
    due = _day(expected)
    if due is None:
        return 0
    return max(((_day(arrived) or today) - due).days, 0)


def supplier_legs(shipments, receipts, contracts, points, items, documents, today) -> list[dict]:
    """One row per supplier shipment: what it carried, when it came, and what was accepted and refused."""
    on_shipment, on_receipt = photos_by(documents, "shipment"), photos_by(documents, "receipt")
    by_shipment: dict[int, list[dict]] = {}
    for receipt in receipts:
        if receipt.get("shipment_id"):
            by_shipment.setdefault(receipt["shipment_id"], []).append(receipt)
    legs = []
    for s in sorted(shipments, key=lambda s: (s.get("dispatched_on") or "9999", s["id"])):
        got = by_shipment.get(s["id"], [])
        contract = contracts.get(s["contract_id"]) or {}
        arrived = min((r["received_on"] for r in got if r.get("received_on")), default=None)
        refused = [line for r in got for line in r["lines"] if _dec(line.get("quantity_rejected")) > 0]
        to = next((r["supply_point_id"] for r in got), None)
        legs.append(
            {
                "id": s["id"],
                "reference": s.get("reference") or "",
                "supplier": contract.get("supplier_name") or "",
                "to": (points.get(to) or {}).get("name", ""),
                "carrier": s.get("carrier") or "",
                "sent_on": s.get("dispatched_on"),
                "expected_on": s.get("expected_on"),
                "arrived_on": arrived,
                "arrived": bool(arrived) or s.get("status") == "delivered",
                "lost": s.get("status") == "lost",
                "days_late": _late(s.get("expected_on"), arrived, today) if s.get("dispatched_on") else 0,
                "lines": [
                    {
                        "product": (items.get(line.get("item_id")) or {}).get("name", ""),
                        "quantity": line["quantity"],
                        "unit": line["quantity_unit"],
                    }
                    for line in s.get("lines") or []
                ],
                "refused": [
                    {
                        "quantity": line["quantity_rejected"],
                        "unit": line["quantity_unit"],
                        "reason": line.get("rejection_reason") or "",
                    }
                    for line in refused
                ],
                "photos": on_shipment.get(s["id"], []) + [p for r in got for p in on_receipt.get(r["id"], [])],
            }
        )
    return legs


def partner_legs(consignments, points, partner_of, items, documents, today) -> list[dict]:
    """One card per trip to a partner's store.

    Two products on one truck are two consignments (one per product), but one trip to the person waiting for it, so
    consignments that left together, the same way, for the same place are one card. They stay apart when they arrived
    on different days: that is a split delivery, and the reader needs to see it.
    """
    photos = photos_by(documents, "consignment")
    trips: dict[tuple, dict] = {}
    for c in sorted(consignments, key=lambda c: (c["dispatched_on"], c["id"])):
        key = (
            c["from_supply_point_id"],
            c["to_supply_point_id"],
            c["dispatched_on"],
            c.get("carrier") or "",
            c.get("expected_on"),
            c.get("received_on"),
        )
        trip = trips.setdefault(
            key,
            {
                # Where a photo of the trip is attached: its first consignment.
                "id": c["id"],
                "partner": partner_of.get(c["to_supply_point_id"]) or "",
                "from": (points.get(c["from_supply_point_id"]) or {}).get("name", ""),
                "to": (points.get(c["to_supply_point_id"]) or {}).get("name", ""),
                "carrier": c.get("carrier") or "",
                "sent_on": c["dispatched_on"],
                "expected_on": c.get("expected_on"),
                "arrived_on": c.get("received_on"),
                "arrived": c["status"] == "received",
                "days_late": _late(c.get("expected_on"), c.get("received_on"), today),
                "lines": [],
                "short": False,
                "signed_by": [],
                "photos": [],
            },
        )
        received = c.get("quantity_received")
        short = _dec(c["quantity"]) - _dec(received) if received is not None else Decimal(0)
        trip["lines"].append(
            {
                "product": (items.get(c.get("item_id")) or {}).get("name") or c["commodity_slug"],
                "quantity": c["quantity"],
                "unit": c["quantity_unit"],
                "received": received,
                "short": short if short > 0 else None,
                "reason": c.get("shortfall_reason") or "",
            }
        )
        trip["short"] = trip["short"] or short > 0
        signer = c.get("received_by") or ""
        if signer and signer not in trip["signed_by"]:
            trip["signed_by"].append(signer)
        trip["photos"].extend(photos.get(c["id"], []))
    return list(trips.values())


def roll_up(supplier, partner) -> dict:
    """The counts at the top of the page."""
    legs = supplier + partner
    return {
        "arrived": sum(1 for leg in legs if leg["arrived"]),
        "on_the_way": sum(1 for leg in legs if not leg["arrived"] and not leg.get("lost")),
        "late": sum(1 for leg in legs if leg["days_late"] and not leg.get("lost")),
        "short": sum(1 for leg in legs if leg.get("short") or leg.get("refused")),
        "photos": sum(len(leg["photos"]) for leg in legs),
    }
