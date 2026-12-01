"""A dollar target: spend a budget a year on a programme, and what it buys.

"Spend $100M a year on CHC across Africa: where, and what does it buy?" is the people plan (``market.plan``) asked in
dollars. The places are filled in the people plan's order (the highest multiple first), each up to the most that
can be reached there, under the same limits (``PlanLimits``: smallest place, ceilings, most countries), until the
spend reaches the budget. So a budget plan is the people plan for the number of people the budget buys, and that is how
it is made: the people that budget buys are found, and ``market.plan`` is asked for them. Nothing about the ordering,
the limits or the totals is computed twice.

With a people ``target`` as well, the plan stops at whichever comes first: the people or the dollars.

Pure: no Django, no database.
"""

from __future__ import annotations

from connect_labs.effectiveness import market, reliability
from connect_labs.effectiveness.scenario import PlanLimits

#: How close the spend has to come to the budget, in dollars, when the people have to be searched for (a country
#: limit can change which countries the plan keeps as the people change).
TOLERANCE_USD = 1.0


def people_for(rows: list[dict], budget: float, limits: PlanLimits | None) -> tuple[float, float, float]:
    """The people ``budget`` buys under the people plan's rules, the most the places can take, and what that costs.

    Returns ``(people, capacity, capacity_cost)``. Walks the plan's own order of places (a plan for every place there
    is gives it), so with no country limit the spend at those people is the budget exactly; with one, the people are
    then searched for so the spend comes within ``TOLERANCE_USD`` of it.
    """
    everything = market.plan(rows, float("inf"), limits) if rows else None
    if not everything or not everything["capacity"]:
        return 0.0, 0.0, 0.0
    capacity, full_cost = everything["capacity"], everything["totals"]["cost"]
    if full_cost <= budget:
        return capacity, capacity, full_cost
    people, left = 0.0, float(budget)
    for p in everything["places"]:
        if p["cost"] <= left:
            people += p["reached"]
            left -= p["cost"]
        else:
            people += p["reached"] * left / p["cost"] if p["cost"] else 0.0
            break
    if limits and limits.max_countries:
        spent = market.plan(rows, people, limits)["totals"]["cost"]
        if abs(spent - budget) > TOLERANCE_USD:
            lo, hi = 0.0, capacity
            for _ in range(200):
                mid = (lo + hi) / 2
                if market.plan(rows, mid, limits)["totals"]["cost"] <= budget:
                    lo = mid
                else:
                    hi = mid
                if hi - lo < 1e-6 * max(1.0, hi):
                    break
            people = lo
    return people, capacity, full_cost


def plan(rows: list[dict], budget: float, limits: PlanLimits | None = None, target: float | None = None) -> dict:
    """The best plan for ``budget`` dollars a year (and no more than ``target`` people, when one is given): the people
    plan for the people it buys, with what was spent and which bound stopped it under ``budget``."""
    people, capacity, capacity_cost = people_for(rows, budget, limits)
    binds = "budget" if people < capacity else "capacity"
    if target is not None and target < people:
        people, binds = target, "target"
    out = market.plan(rows, people, limits) if people > 0 else market.plan(rows, 0.0, limits)
    out["reliability"] = reliability.assess([r for r in rows if not r.get("left_out_by")], people) if people else None
    spent = out["totals"]["cost"]
    out["budget"] = {
        "usd": float(budget),
        "spent": spent,
        "unspent": max(0.0, float(budget) - spent),
        # what stopped the plan: the budget, a people target that came first, or the places running out
        "binds": binds,
        "people": people,
        "capacity_usd": capacity_cost,
    }
    # The plan is for the people the budget buys: it is feasible when the budget could be spent (or the target met).
    out["feasible"] = binds != "capacity"
    return out


def apply(sized: dict, budget: float | None, target: float | None, limits: PlanLimits | None) -> dict:
    """One model's ``market.size`` result with its plan made for ``budget`` (when one is set). Returns ``sized``."""
    if budget:
        sized["plan"] = plan(sized["rows"], budget, limits, target)
    return sized
