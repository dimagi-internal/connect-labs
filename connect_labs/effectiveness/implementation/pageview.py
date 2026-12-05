"""Implementations' own view of the ranking, beside the scenario: how each delivery is priced, what ranks it, which
are shown, and the scenario's dials on each row.

The scenario (every input, section by section) is ``effectiveness.scenario.Scenario``, read from the link exactly as
Market size reads it. What this module reads from the link is the page's own view:
``price`` (``actual`` | ``model``), ``rank`` and the filters (``country``, ``active``, ``modelled``, ``min_spend``,
``q``). Pure functions over ranking rows: the page draws what they return and does no arithmetic of its own, so a
figure on the page is the figure in the JSON, the CSV and the agent tool. ``result.reprice`` is the formula.
"""

from __future__ import annotations

from connect_labs.effectiveness.implementation.catalog import (
    STATUS_COST_POOLED,
    STATUS_MODELLED,
    STATUS_NO_COUNTRY,
    STATUS_NO_MODEL,
    STATUS_NOTHING_DELIVERED,
)
from connect_labs.effectiveness.result import reprice
from connect_labs.effectiveness.scenario import Scenario, number

#: How a delivery's people are priced: what was paid (plus the extra-cost dial), or the model's own price there.
PRICES = ("actual", "model")
RANK_KEYS = ("x", "deaths_averted", "cost_per_death", "total_usd")
#: The page's own link keys, beside the scenario's.
VIEW_KEYS = ("price", "rank", "country", "active", "modelled", "min_spend", "q")


def view_from(params) -> dict:
    """The page's view as the link sets it. ``basis`` is the old name of ``price``."""
    price = params.get("price") or params.get("basis")
    rank = params.get("rank")
    return {
        "price": price if price in PRICES else "actual",
        "rank": rank if rank in RANK_KEYS else "x",
        "country": (params.get("country") or "").strip(),
        "active": params.get("active") in ("1", "true"),
        "modelled": params.get("modelled") in ("1", "true"),
        "min_spend": number(params.get("min_spend"), 0.0),
        "q": (params.get("q") or "").strip().lower(),
    }


def reprice_row(row: dict, dials: dict, price: str, bar: float) -> dict:
    """One row (a copy) under a model's dials (``Scenario.dials_for``: effect, extra cost, people counted), priced
    as ``price`` says, read against ``bar``."""
    r = dict(row)
    if r["status"] == STATUS_MODELLED and r["x"] is not None:
        r["clears_bar"] = r["x"] >= bar
    if r["status"] == STATUS_MODELLED and r["model_x"] is not None and r["reached"] and r["total_usd"] > 0:
        got = reprice(
            r["model_x"],
            r["model_cost_per_person"],
            r["model_deaths_per_100k"],
            r["reached"],
            r["total_usd"],
            bar,
            effect=dials["effect"] / 100,
            reach_share=dials["counted"] / 100,
            extra_per_person=dials["extra"],
            at_model_price=price == "model",
        )
        if got:
            r.update(got)
    return r


def reprice_rows(rows: list[dict], scenario: Scenario, price: str, bar: float) -> list[dict]:
    """Every row re-priced under the scenario's dials for its model (copies; the ranking's rows are not touched)."""
    return [reprice_row(r, scenario.dials_for(r["model"]) if r.get("model") else {}, price, bar) for r in rows]


def passes(row: dict, view: dict, models) -> bool:
    """Whether a row is shown: its programme is one of the scenario's (``models``) and the view's filters let it."""
    if view["active"] and not row["active"]:
        return False
    if view["modelled"] and row["status"] != STATUS_MODELLED:
        return False
    if view["country"] and row["country_name"] != view["country"]:
        return False
    if view["min_spend"] and row["total_usd"] < view["min_spend"]:
        return False
    if row.get("model") and row["model"] not in models:
        return False
    if view["q"]:
        hay = f"{row['name']} {row['org_slug']} {row['country_name']} {row['service_name']}".lower()
        if view["q"] not in hay:
            return False
    return True


#: The order of the rows that are not ranked: nothing delivered, then no country, no model, cost pooled into another.
REST_ORDER = (STATUS_NOTHING_DELIVERED, STATUS_NO_COUNTRY, STATUS_NO_MODEL, STATUS_COST_POOLED)


def rank_rows(rows: list[dict], key: str) -> list[dict]:
    """Modelled rows first, ranked by ``key`` (lowest cost per death first, otherwise highest first; equal ones by
    spend, most first), then the rest by ``REST_ORDER`` and spend: the one place the Implementations rows are
    ordered and ranked."""
    sign = 1 if key == "cost_per_death" else -1
    modelled = sorted(
        (r for r in rows if r["status"] == STATUS_MODELLED),
        key=lambda r: (sign * (r[key] or 0), -r["total_usd"]),
    )
    for i, r in enumerate(modelled, 1):
        r["rank"] = i
    rest = sorted(
        (r for r in rows if r["status"] != STATUS_MODELLED),
        key=lambda r: (
            REST_ORDER.index(r["status"]) if r["status"] in REST_ORDER else len(REST_ORDER),
            -r["total_usd"],
        ),
    )
    for r in rest:
        r["rank"] = None
    return modelled + rest
