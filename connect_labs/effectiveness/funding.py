"""One budget shared by several programmes: which countries to fund, in what order, and what it buys.

``budget.plan`` spends a budget on one programme's places, through ``market.plan``. Here the programmes compete for the
same dollars, so every country and programme pair is one place in ONE such plan: the rows of every programme are put
together and handed to ``budget.people_for`` and ``market.plan``, the same two calls Market size's budget makes. So
the order (best multiple first, each up to the people that can be reached there), the most-countries rule (the
countries the best plan leans on most) and the totals are Market size's, and for one programme a budget here buys
exactly what the same budget buys on Market size. The rows are ``market.size``'s (people already capped by the reach
dial), so the cost, the multiple and the deaths of a line are the ones Market size shows.

What this page adds is only what Market size has no limit for: a lowest multiple (``floor``), countries left out
by hand (``exclude``), and a smallest amount for a country in dollars (``min_country``, all its programmes together),
which drops the countries under it and makes the plan again.

Deaths averted add up across programmes. Where a country has more than one, some may be counted under both: the page
says so.

Pure: no Django, no database.
"""

from __future__ import annotations

from dataclasses import dataclass

from connect_labs.effectiveness import budget as one_budget
from connect_labs.effectiveness import market
from connect_labs.effectiveness.scenario import PlanLimits

#: The budgets the page shows beside the one asked for, in dollars a year.
STEPS = (10e6, 25e6, 50e6, 100e6, 250e6, 500e6, 1e9)


@dataclass(frozen=True)
class Limits:
    """What may be funded. ``floor``: the lowest multiple. ``min_country``: the smallest amount worth giving a country,
    all its programmes together. ``max_countries``: the most countries (Market size's rule, ``market.plan``).
    ``exclude``: countries left out, by ISO3."""

    floor: float = 0.0
    min_country: float = 0.0
    max_countries: int | None = None
    exclude: frozenset[str] = frozenset()


def _rows(sized: list[dict], limits: Limits) -> list[dict]:
    """Every programme's rows as one list of places for ``market.plan``: a row's key carries its programme, so a
    country with two programmes is two places, and the rows ``floor`` and ``exclude`` leave out are gone."""
    return [
        {**r, "key": f"{m['model']}:{r['key']}", "model": m["model"], "place_key": r["key"]}
        for m in sized
        for r in m["rows"]
        if r["units"]
        and r["multiple"] is not None
        and r["multiple"] >= limits.floor
        and r["iso3"] not in limits.exclude
    ]


def _lines(rows: list[dict], budget: float, max_countries: int | None) -> list[dict]:
    """``budget.plan``'s places for ``budget`` dollars over ``rows``, each as a line: the place's own key, its
    country's ISO3, its programme and whether it is funded in full."""
    if not rows:
        return []
    limits = PlanLimits(max_countries=max_countries)
    people, _, _ = one_budget.people_for(rows, budget, limits)
    of = {r["key"]: r for r in rows}
    out = []
    for p in market.plan(rows, people, limits)["places"]:
        r = of[p["key"]]
        out.append(
            {
                **p,
                "key": r["place_key"],
                "iso3": r["iso3"],
                "model": r["model"],
                "full": p["reached"] >= r["units"] * 0.9999,
            }
        )
    return out


def plan(sized: list[dict], budget: float, limits: Limits | None = None) -> dict:
    """The lines ``budget`` dollars a year funds, the totals and what was left unspent.

    ``sized`` is ``market.size``'s answer per programme. A country whose total comes to less than ``min_country`` is
    left out and the plan made again, until none does; leaving out only ever grows, so this ends."""
    limits = limits or Limits()
    rows = _rows(sized, limits)
    dropped: set[str] = set()
    while True:
        lines = _lines([r for r in rows if r["iso3"] not in dropped], budget, limits.max_countries)
        by_iso: dict[str, float] = {}
        for p in lines:
            by_iso[p["iso3"]] = by_iso.get(p["iso3"], 0.0) + p["cost"]
        small = {iso for iso, usd in by_iso.items() if usd < limits.min_country * 0.9999}
        if not small:
            break
        dropped |= small
    totals = market._totals(lines)
    return {
        "budget": float(budget),
        "lines": lines,
        "totals": totals,
        "unspent": max(0.0, float(budget) - totals["cost"]),
        "left_out_small": sorted(dropped),
    }


def steps(sized: list[dict], budget: float, limits: Limits | None = None) -> list[dict]:
    """What other budgets buy under the same limits, this one among them, up to the most that can be spent."""
    most = plan(sized, float("inf"), limits)["totals"]["cost"]
    if not most:
        return []
    mine = min(float(budget), most)
    return [
        {"budget": b, "mine": b == mine, "most": b == most, "totals": plan(sized, b, limits)["totals"]}
        for b in sorted({b for b in STEPS if b < most} | {mine, most})
    ]
