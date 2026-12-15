"""One budget shared by several programmes: which countries to fund, in what order, and what it buys.

``budget.plan`` spends a whole budget on one programme. Here the programmes compete for the same dollars: every
country and programme pair is a line, the lines are funded best multiple first, each up to the people that can be
reached there, until the money is spent. The rows are ``market.size``'s (people already capped by the reach dial), so
the cost, the multiple and the deaths of a line are the ones Market size shows.

Deaths averted add up across programmes. Where a country has more than one, some may be counted under both: the page
says so.

Pure: no Django, no database.
"""

from __future__ import annotations

from dataclasses import dataclass

from connect_labs.effectiveness import market

#: The budgets the page shows beside the one asked for, in dollars a year.
STEPS = (10e6, 25e6, 50e6, 100e6, 250e6, 500e6, 1e9)


@dataclass(frozen=True)
class Limits:
    """What may be funded. ``floor``: the lowest multiple. ``min_country``: the smallest amount worth giving a country,
    all its programmes together. ``max_countries``: the most countries. ``exclude``: countries left out, by ISO3."""

    floor: float = 0.0
    min_country: float = 0.0
    max_countries: int | None = None
    exclude: frozenset[str] = frozenset()


def _fill(rows: list[dict], budget: float, limits: Limits, dropped: set[str]) -> list[dict]:
    left, lines, used = float(budget), [], set()
    for r in rows:
        if left <= 0.005:
            break
        iso = r["iso3"]
        if iso in dropped or (limits.max_countries and iso not in used and len(used) >= limits.max_countries):
            continue
        reached = min(r["units"], left / r["cost_per_person"])
        part = market._part(r, reached)
        lines.append({**part, "iso3": iso, "model": r["model"], "full": reached >= r["units"] * 0.9999})
        left -= part["cost"]
        used.add(iso)
    return lines


def plan(sized: list[dict], budget: float, limits: Limits | None = None) -> dict:
    """The lines ``budget`` dollars a year funds, the totals and what was left unspent.

    ``sized`` is ``market.size``'s answer per programme. A country whose total comes to less than ``min_country`` is
    left out and the plan made again, until none does; leaving out only ever grows, so this ends."""
    limits = limits or Limits()
    rows = [
        {**r, "model": m["model"]}
        for m in sized
        for r in m["rows"]
        if r["units"]
        and r["multiple"] is not None
        and r["multiple"] >= limits.floor
        and r["iso3"] not in limits.exclude
    ]
    rows.sort(key=lambda r: (-r["multiple"], r["name"], r["model"]))
    dropped: set[str] = set()
    while True:
        lines = _fill(rows, budget, limits, dropped)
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
