"""A scenario's market: the one place a ``Scenario`` becomes the answer Market size and the workspace show.

``people`` says who lives in the scenario's places and how risky each is, ``market`` prices them at each model's cost,
tests them against the bar and, with a target, plans the reach, ``scenario`` carries every choice. This composes them
so the Market size page, the workspace page, an agent's tool and anything else that answers the same question get the
same payload, and no page owns arithmetic.
"""

from __future__ import annotations

from connect_labs.effectiveness import (
    budget,
    delivery,
    explore,
    market,
    observed,
    people,
    place_set,
    sizing_hooks,
    valuation,
)
from connect_labs.effectiveness.scenario import KNOB_DEFAULT, Scenario

#: A country row (``country_market``) counts this many people, so its ``deaths_averted`` is per 100,000.
PER = 100_000


def observed_costs() -> dict:
    """What delivered opportunities cost per person, by model and country (``observed.from_rows``), from the ranking
    the Implementations page shows. Empty where Pulse has nothing, so a scenario asking for it degrades to the
    model's own.
    """
    from connect_labs.effectiveness import implementation

    try:
        return observed.from_rows(implementation.cached_ranking()["rows"])
    except (
        Exception
    ):  # noqa: BLE001 a missing delivery table must not break a sizing; the answer then says nothing observed
        return {}


def _size(model: str, trust: float, run: dict) -> dict:
    return market.size(
        model,
        run["places"],
        run["overrides"],
        run["bar"],
        run["dials"],
        place_risk=run["place_risk"],
        target=run["target"],
        trust=trust,
        limits=run["limits"],
        observed=run.get("observed"),
        adjust=run.get("adjust"),
        risk_source=run.get("risk_source"),
    )


def _below_threshold(scenario: Scenario, model: str, below: dict, run: dict) -> list[dict]:
    """The regions a threshold left out (``people.below_threshold``), valued as the others are and marked. They are
    not in the model's rows, totals or plan."""
    if not below:
        return []
    ask = sizing_hooks.prepare(scenario, model, {**run, "places": people.for_model({"places": below}, model)})
    out = _size(model, scenario.baseline.trust / 100, {**ask, "target": None})
    sizing_hooks.spread_rows(model, out, ask)
    return [{**r, "below_threshold": True, "chosen_on": below[r["key"]].get("chosen_on")} for r in out["rows"]]


def overall(sized: list[dict]) -> dict:
    """The programmes chosen, taken together: what they cost, the deaths they avert and the multiple of the whole.

    A programme with a plan counts at its plan (what is actually to be reached), one without at everything it can
    reach. The page shows these as its headline so it adds nothing up itself."""
    parts = []
    for m in sized:
        t = m["plan"]["totals"] if m.get("plan") else None
        parts.append(
            {
                "cost": t["cost"] if t else m["totals"]["market_usd"],
                "deaths": t["deaths_averted"] if t else m["totals"]["deaths_averted"],
                "multiple": t["multiple"] if t else m["totals"]["multiple"],
                "people": t["people"] if t else m["totals"]["units"],
            }
        )
    cost = sum(p["cost"] for p in parts)
    deaths = sum(p["deaths"] for p in parts)
    weighted = [p for p in parts if p["multiple"] is not None and p["cost"]]
    paid = sum(p["cost"] for p in weighted)
    return {
        "planned": any(m.get("plan") for m in sized),
        "feasible": all(m["plan"]["feasible"] for m in sized if m.get("plan")),
        "cost": cost,
        "deaths_averted": deaths,
        "cost_per_death": (cost / deaths) if deaths else None,
        "multiple": (sum(p["cost"] * p["multiple"] for p in weighted) / paid) if paid else None,
        "people": sum(p["people"] for p in parts),
        "places": sum(m["totals"]["places"] for m in sized),
        "clearing_places": sum(m["totals"]["clearing_countries"] for m in sized),
        "is_floor": any(m["totals"]["is_floor"] for m in sized),
    }


def country_market(model: str, base: dict | None = None, overrides: dict | None = None) -> list[dict]:
    """The one per-country table: each country the model publishes figures for, built as Market size builds a place
    (``market.size`` with the same hooks, ``sizing_hooks.prepare_values`` and ``spread_rows``), at the country's
    published figures under the baseline method ``base`` (``sources.from_params``; the models' own when empty) and the
    caller's ``overrides``. Results by country, Rank countries, Compare, the every-source line and ``cea_model_run``'s
    places are views over these rows, so a country's multiple is the same on each of them and on Market size.

    Kangaroo Care's countries are those the published models hold newborn mortality for (``place_risk.national_nmr``),
    at the agreed risk rule. Each row counts ``PER`` people at full reach, so ``deaths_averted`` is per 100,000; and
    carries ``inputs_run`` (the inputs the model ran at). Best multiple first."""
    from connect_labs.effectiveness import engine, place_risk, sources

    places = {}
    for iso3, p in (engine.spec(sources._spec_model(model)).get("places") or {}).items():
        name = p.get("name") or iso3
        if model == "kc":
            nmr = place_risk.national_nmr(iso3)
            if not nmr:
                continue
            places[iso3] = {"name": name, "iso3": iso3, "units": PER, "measures": {"nmr": nmr, "nmr_country": nmr}}
        elif p.get("inputs"):
            places[iso3] = {"name": name, "iso3": iso3, "units": PER}
    run = dict(
        places=places,
        overrides=dict(overrides or {}),
        bar=valuation.bar(),
        dials={**KNOB_DEFAULT, "reach": 100},
        place_risk=True,
        target=None,
        limits=None,
    )
    run = sizing_hooks.prepare_values(dict(base or {}), 1.0, model, run)
    out = _size(model, 1.0, run)
    sizing_hooks.spread_rows(model, out, run)
    record = run["_record"]
    for r in out["rows"]:
        after = record.get((r["iso3"], r["name"]), ({}, {}))[1]
        r["inputs_run"] = {**after, **run["overrides"], **({"post_ref": r["risk"]} if model == "kc" else {})}
    out["rows"].sort(key=lambda r: -(r["multiple"] or 0))
    return out["rows"]


def market_of(scenario: Scenario) -> dict:
    """Each chosen model's market in the scenario's places, with how the places were chosen.

    Raises ``explore.ExploreError`` when the inputs divide by zero in a model or take a price to zero, so a caller has
    one error to say.
    """
    question, everywhere = people.question_for(scenario)
    bar = scenario.resolved_bar(valuation.bar())
    found = people.people_by_place(question, scenario.places.grain, everywhere=everywhere)
    below = people.below_threshold(question, scenario.places.grain, scenario.places.countries, found, everywhere)
    observed_prices = observed_costs() if scenario.cost.basis == "observed" else {}
    sized = []
    for k in scenario.models:
        try:
            run = dict(
                places=people.for_model(found, k),
                overrides=scenario.inputs_for(k),
                bar=bar,
                dials=scenario.dials_for(k),
                place_risk=scenario.baseline.place_risk,
                target=scenario.plan.target,
                limits=scenario.plan.limits(),
                observed=observed_prices.get(k),
            )
            left_out = _below_threshold(scenario, k, below, run)
            run = sizing_hooks.prepare(scenario, k, run)  # the scenario's chosen inputs, source policy and confidence
            out = budget.apply(
                _size(k, scenario.baseline.trust / 100, run), scenario.plan.budget, scenario.plan.target, run["limits"]
            )
            sizing_hooks.spread_rows(k, out, run)
            # A plan made at the figures as they are, and how it holds up if they are only half to be believed.
            if (
                out.get("plan")
                and scenario.baseline.trust >= 100
                and (out["place_risk"]["scaled"] or out["place_risk"]["local_inputs"])
            ):
                less = _size(k, market.CHECK_TRUST, {**run, "target": out["plan"]["target"]})  # a budget's people
                out["plan"]["check"] = market.plan_check(out["plan"], less["rows"], less.get("plan"))
        except ZeroDivisionError:
            raise explore.ExploreError(f"Those inputs divide by zero in the {k} model.") from None
        out = delivery.attach(out, k, scenario.inputs_for(k))  # FLWs, LLOs, people and dollars over years
        if left_out:
            out["below_threshold"] = left_out
        sized.append({**out, "overrides": scenario.inputs_for(k), "dials": scenario.dials_for(k)})
    return sizing_hooks.finish(
        scenario,
        {
            "models": sized,
            "overall": {**overall(sized), "delivery": delivery.overall(sized)},
            "budget": scenario.plan.budget,
            "bar": bar,
            "target": scenario.plan.target,
            "trust": scenario.baseline.trust,
            "grain": scenario.places.grain,
            "selection": {
                **people.with_requested(
                    people.describe(question, found, everywhere), scenario.places.countries, question.iso_codes
                ),
                # the places asked for (``places`` is how many were sized), named the one way every page and the agent
                # say them (``place_set``)
                "places_asked": place_set.places_summary(scenario),
            },
            "link": scenario.to_params(),
        },
    )
