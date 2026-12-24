"""Hand-outs: what each store gave each field worker, what the worker said arrived, and whether it adds up.

The last step before a visit, and the only one with two people in it. A hand-out is recorded one product at a time
(`Distribution`), but a worker is handed one bag, so everything one store gave out on one day is shown as one
hand-out: a row per worker, a column per product.

Pure functions over what the operations return, so the page sees what an API or MCP caller sees.
"""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal

ZERO = Decimal(0)


def _dec(value):
    if isinstance(value, dict):
        value = value.get("amount")
    return Decimal(str(value)) if value not in (None, "") else None


def _product(run, line) -> str:
    """One key per product: the trade item where the line names one, else the kind of product."""
    return str(line["item_id"]) if line.get("item_id") else run["commodity_slug"]


def _cell(line) -> dict:
    given, received = _dec(line.get("quantity_given")), _dec(line.get("quantity_received"))
    if given is None:
        state = "planned"
    elif received is None:
        state = "waiting" if given > 0 else "none"
    else:
        state = "same" if received == given else "differs"
    return {
        "planned": _dec(line["quantity"]),
        "given": given,
        "received": received,
        "unit": line["quantity_unit"],
        "state": state,
        "received_on": line.get("received_on"),
        "received_by": line.get("received_by"),
    }


def _merge(a, b) -> dict:
    """Two lines of one product to one worker on one day, as one figure."""

    def add(x, y):
        return None if x is None and y is None else (x or ZERO) + (y or ZERO)

    waiting = {a["state"], b["state"]} & {"planned", "waiting"}
    merged = {**b, **{k: add(a[k], b[k]) for k in ("planned", "given", "received")}}
    merged["state"] = (
        ("planned" if "planned" in waiting else "waiting")
        if waiting
        else ("same" if merged["given"] == merged["received"] else "differs")
    )
    return merged


def bags(runs, points, names, partner_of=None) -> list[dict]:
    """One entry per store and day, newest first: who got what, and what each of them said arrived."""
    grouped = defaultdict(list)
    for run in runs:
        grouped[(run["distributed_on"], run["supply_point_id"])].append(run)
    found = []
    for (day, store), group in grouped.items():
        cells: dict = defaultdict(dict)
        products = []
        for run in group:
            for line in run["lines"]:
                product = _product(run, line)
                if product not in products:
                    products.append(product)
                cell, mine = _cell(line), cells[line["to_supply_point_id"]]
                mine[product] = _merge(mine[product], cell) if product in mine else cell
        products.sort(key=lambda p: names.get(p, p).lower())
        rows = []
        for point, by_product in cells.items():
            states = {c["state"] for c in by_product.values()}
            rows.append(
                {
                    "id": point,
                    "name": (points.get(point) or {}).get("name") or f"place {point}",
                    "cells": [by_product.get(p) for p in products],
                    "signed": not states & {"planned", "waiting"},
                    "differs": "differs" in states,
                }
            )
        # Whoever got something other than what was given, then whoever has not said yet, then by name.
        rows.sort(key=lambda r: (not r["differs"], r["signed"], r["name"].lower()))
        found.append(
            {
                "day": day,
                "store_id": store,
                "store": (points.get(store) or {}).get("name", ""),
                "partner": (partner_of or {}).get(store) or "",
                "products": [names.get(p, p) for p in products],
                "rows": rows,
                "people": len(rows),
                "signed": sum(1 for r in rows if r["signed"]),
                "differs": sum(1 for r in rows if r["differs"]),
            }
        )
    found.sort(key=lambda b: (b["day"] or "", b["store"]), reverse=True)
    return found


def totals(runs, stock_by_product, names) -> list[dict]:
    """One row per product: handed out, confirmed, used at visits, returned to the store, left, and last counted.

    `stock_by_product` maps a product to its worker stock rows (`worker_stock`), which carry the use and the counts.
    A product with no such rows (nothing reads its use) shows what was handed out and confirmed, and no more.
    """
    lines = defaultdict(list)
    for run in runs:
        for line in run["lines"]:
            lines[_product(run, line)].append(_cell(line))
    rows = []
    for product, cells in lines.items():
        given = [c for c in cells if c["given"]]
        said = [c for c in given if c["received"] is not None]
        stock = stock_by_product.get(product) or []
        counted = [r for r in stock if r.get("reported") is not None]
        used = sum((_dec(r.get("dispensed")) or ZERO for r in stock), ZERO)
        returned = sum((_dec(r.get("returned")) or ZERO for r in stock), ZERO)
        held = [_dec(r.get("on_hand")) for r in stock]
        variances = [_dec(r.get("variance_reported_minus_ledger")) or ZERO for r in counted]
        rows.append(
            {
                "product": names.get(product, product),
                "unit": cells[0]["unit"],
                "given": sum((c["given"] for c in given), ZERO),
                "handovers": len(given),
                "signed": len(said),
                "signed_percent": round(100 * len(said) / len(given)) if given else None,
                "missing": sum((c["given"] - c["received"] for c in said), ZERO),
                "differs": sum(1 for c in said if c["given"] != c["received"]),
                "used": used if used else None,
                "returned": returned,
                "left": sum((h for h in held if h is not None), ZERO) if used else None,
                "people": len(stock),
                "counted": len(counted),
                "count_off": sum(variances, ZERO),
                "count_differs": sum(1 for v in variances if v),
            }
        )
    rows.sort(key=lambda r: r["product"].lower())
    return rows
