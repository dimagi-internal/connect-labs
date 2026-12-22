"""Quotes side by side: what each supplier would cost delivered, how long it takes, and which one won.

The comparison grid is where quotes are worked on: every column, every gap to chase. This is the same
ranking laid out to be read, one card per quote and one block per product, for whoever decides or asks
later why a supplier was chosen. It ranks nothing itself: order and totals are `tender_compare`'s.

Pure over the dicts the operations return, so the tests hand it dicts.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation

from connect_labs.supply_chain.values import quantity_phrase

TOTAL = "landed_total_for_tender_quantity"


def _amount(figure) -> Decimal | None:
    """The dollars in a comparison figure, or None when the comparison could not work it out."""
    if not isinstance(figure, dict) or figure.get("currency") != "USD":
        return None
    return _number(figure.get("amount"))


def _number(value) -> Decimal | None:
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError):
        return None


def freight_words(quote) -> str:
    basis = quote.get("freight_basis")
    if basis == "included":
        return "Included"
    amount = _number(quote.get("freight_amount")) if quote.get("freight_amount") not in (None, "") else None
    if amount is not None:
        return f"{quote.get('as_quoted_currency') or 'USD'} {amount:,.2f} on top"
    return "Not included" if basis == "excluded" else "Not stated"


def product_block(comparison, quotes, awards) -> dict:
    """One product: {"name", "cards", "award"}; `cards` in the comparison's own order, unranked quotes last."""
    by_id = {q["id"]: q for q in quotes}
    award = awards[0] if awards else None
    chosen = {a.get("quote_id") for a in awards}
    ranked = comparison.get("comparable") or []
    ranked_ids = {row["quote_id"] for row in ranked}
    rows = ranked + [row for row in comparison.get("all_rows") or [] if row["quote_id"] not in ranked_ids]
    totals = {row["quote_id"]: _amount((row.get("figures") or {}).get(TOTAL)) for row in rows}
    known = [t for q, t in totals.items() if t is not None and q in ranked_ids]
    lowest = min(known) if known else None
    highest = max((t for t in totals.values() if t is not None), default=None)
    cards = []
    for row in rows:
        quote = by_id.get(row["quote_id"], {})
        total = totals[row["quote_id"]]
        over = total - lowest if total is not None and lowest is not None else None
        moq = quote.get("moq")
        cards.append(
            {
                "quote_id": row["quote_id"],
                "supplier": row.get("supplier_name") or "Supplier",
                "awarded": row["quote_id"] in chosen,
                "price": row.get("as_quoted") or "",
                "freight": freight_words(quote),
                "lead_time_days": quote.get("lead_time_days"),
                "moq": quantity_phrase(moq, quote.get("moq_unit") or "") if moq not in (None, "") else "",
                "payment_terms": quote.get("payment_terms") or "",
                "total": total,
                "lowest": total is not None and row["quote_id"] in ranked_ids and total == lowest,
                "above_lowest": over if over and over > 0 else None,
                "bar": int(100 * total / highest) if total is not None and highest else 0,
            }
        )
    quantity = next((row.get("quantity_quoted") for row in rows if row.get("quantity_quoted")), "")
    return {
        "name": comparison.get("commodity_name") or "",
        "quantity": quantity,
        "cards": cards,
        "award": award,
        "chosen": next((c for c in cards if c["awarded"]), None),
    }
