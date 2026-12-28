"""Value one delivery end to end: where it happened, the baseline there, the model, its cost.

``evaluate()`` takes an opportunity's areas (``places``), its observed people and
cost (Pulse), and runs the model's own formulas (``engine``) once per area with
that area's baseline (``baseline``). It returns every step, so a page can show
the whole chain and a reader can check any number against its source:

    where      each area, its share of approved visits
    baseline   each location input per area: value, level, source, how
    model      every other input, from the model's spec (value, type, where from)
    per area   the model's multiple, price and deaths averted per 100,000 there
    combined   visit-weighted model multiple and deaths per 100,000
    observed   people reached, total cost, cost per person (and invoice pooling)
    result     multiple at actual cost, deaths averted, cost per death, the bar

Re-pricing is ``reprice`` below: every model here runs with GiveWell's leveraging adjustment at 1, so
benefit per person is fixed by the place and cost per person scales the multiple exactly.
"""

from __future__ import annotations

from connect_labs.effectiveness import engine

#: How each model's spec rows give the three figures a delivery is valued by.
#: Price and deaths are per person the opportunity counts once: a child per
#: campaign (CHC, at the model's default of two campaigns a year), a baby (KC),
#: a mother and baby pair (MBW). These match planning/model_results.js upstream.
OUTPUTS = {
    "chc": lambda o: (o["full_x"], o["full_cost"] / o["campaigns"], o["bundle_d"] / o["campaigns"]),
    "kc": lambda o: (o["x"], o["cost"], o["deaths"]),
    "mbw": lambda o: (o["x"], o["cost"], o["post_adj"] + o["neo_adj"]),
}

#: Rows a reader most needs to follow the chain, per model, in order.
CHAIN = {
    "chc": [
        "deaths",
        "ors",
        "ors_d",
        "vas",
        "va_d",
        "bundle_d",
        "full_cost",
        "full_units",
        "lev",
        "full_x",
    ],
    "kc": ["babies", "deaths", "units", "cost", "lev", "x"],
    "mbw": ["pairs", "post_d", "neo_d", "post_adj", "neo_adj", "units", "cost", "lev", "x"],
}


def scale_multiple(model_x: float, model_price: float, cost_per_person: float, effect: float = 1.0) -> float:
    """The multiple of the benchmark at another cost per person and effect, from the model's at its own price.

    Every model here runs with GiveWell's leveraging adjustment at 1, so benefit per person is fixed by the place and
    the multiple scales exactly with price (and with the share of the model's effect you believe). The one statement
    of that: ``reprice`` (a delivery) and ``market.size`` (a market) both call it."""
    return model_x * effect * model_price / cost_per_person


def reprice(
    model_x: float,
    model_price: float,
    deaths_per_100k: float,
    reached: float,
    total_usd: float,
    bar_x: float,
    *,
    effect: float = 1.0,
    reach_share: float = 1.0,
    extra_per_person: float = 0.0,
    at_model_price: bool = False,
) -> dict | None:
    """What a delivery achieved, from the model's result at its place and what was actually spent.

    The one place this arithmetic lives: ``evaluate`` calls it, the Implementation what-if calls it, and
    so does anything that reports a delivered opportunity. Every model here runs with GiveWell's
    leveraging adjustment at 1, so benefit per person is fixed by the place and the multiple scales
    exactly with price:

        multiple at actual cost = model multiple x model price / cost per person

    The keywords are the what-if: ``effect`` scales the model's effect on deaths (1 = as modelled),
    ``reach_share`` the people counted, ``extra_per_person`` adds cost bought outside the programme, and
    ``at_model_price`` values the people at the model's own price. Defaults are the delivery as observed.
    Returns None when nobody is counted.
    """
    people = reached * reach_share
    if people <= 0:
        return None
    cost = model_price * people if at_model_price else total_usd + extra_per_person * people
    cost_per_person = cost / people
    x = scale_multiple(model_x, model_price, cost_per_person, effect)
    deaths = people * deaths_per_100k / 100_000 * effect
    return {
        "reached": people,
        "cost_used": cost,
        "cost_per_person": cost_per_person,
        "x": x,
        "deaths_averted": deaths,
        "cost_per_death": (cost / deaths) if deaths else None,
        "clears_bar": x >= bar_x,
    }


def model_country_result(model: str, iso3: str) -> dict | None:
    """The model at a country's own figures: (x, price, deaths per 100k), or None outside the models' countries.

    Kangaroo Care's risk follows the default place-risk rule (``place_risk``): the published model's own figure where
    it sets the country (Uganda), otherwise 4 x the country's newborn mortality (UN IGME, the models' own figure). A
    country with no newborn mortality keeps the model's one figure."""
    if model != "kc" and engine.country(model, iso3) is None:
        return None
    inputs = (engine.country(model, iso3) or {}).get("inputs") or {}
    if model == "kc":
        inputs = {**inputs, **_kc_country_risk(iso3)}
    o = engine.run(model, inputs)
    x, price, d = OUTPUTS[model](o)
    return {"x": x, "price": price, "deaths_per_100k": d}


def _kc_country_risk(iso3: str) -> dict:
    """KC's risk input at a whole country under the default rule, or {} where the country has no newborn mortality."""
    from connect_labs.effectiveness import place_risk, sources

    risk = place_risk.PLACE_RISK["kc"]
    nmr = (sources._figure("igme", "kc", iso3) or {}).get("values", {}).get(risk.measure)
    value = place_risk.scaled("kc", engine.defaults("kc")[risk.input], nmr, iso3)
    return {risk.input: value} if value is not None else {}


def _row_labels(model: str) -> dict:
    return {r["key"]: r for r in engine.spec(model)["rows"]}


def evaluate(
    model: str,
    iso3: str,
    areas: list[dict],
    reached: int,
    total_usd: float,
    bar_x: float,
    *,
    detail: bool = False,
    values: dict | None = None,
    own_inputs: dict | None = None,
) -> dict:
    """Value one delivery.

    ``areas``: ``[{"name", "level", "share", "inputs": {key: baseline.Value}, "tfr"?}]``;
    an empty list values it at the country's figures. Shares must sum to 1.

    ``values`` are a scenario's listed inputs, baseline method and range (``Scenario.values()``) and ``own_inputs`` the
    model's inputs typed in for this programme (``Scenario.inputs_for``), as Market size and the Workspace take them;
    none is the models as published. They act per area exactly as on a market's place (``market.size``): the area's
    own figures, moved per place by the baseline method and later children by Richmond's rule
    (``choices.place_adjuster``), beneath the listed inputs' model values and then the ones typed in
    (``choices.model_overrides``, ``own_inputs``); Kangaroo Care's risk then scaled to the place (``sources.kc_risk``);
    the effect by delivery confidence (``choices.effect_factor``).
    So a delivered opportunity and a planned one are valued the same way. Each area's ``notes`` say what moved.
    """
    from connect_labs.effectiveness import choices

    values = values or {}
    on_top = {**choices.model_overrides(values, model), **(own_inputs or {})}
    # no Labs figures here: a delivery's areas run on the published model's country inputs (``describe.LEAVES_OUT``)
    adjust = choices.place_adjuster(values, model, on_top)
    factor = choices.effect_factor(values)
    kc = risk = None
    if model == "kc":
        from connect_labs.effectiveness import place_risk, sources

        base, risk = choices.baseline(values), place_risk.PLACE_RISK["kc"]
        if not sources.moves_nothing(base):
            kc = True  # worked out per area below: a state GBD estimates takes its own newborn mortality
    per_area = []
    for a in areas:
        overrides = {k: v.value for k, v in a["inputs"].items()}
        notes = []
        if adjust is not None:
            place = {
                "iso3": iso3,
                # the state or province the area is in, so a state GBD estimates takes its own figures (sources)
                "name": a.get("adm1") or a.get("name"),
                "measures": {"tfr": a["tfr"]} if a.get("tfr") else {},
            }
            overrides, notes = adjust(place, overrides)
        overrides = {**overrides, **on_top}
        if kc is not None and risk.input in a["inputs"]:
            # the place's newborn mortality on the chosen family, over that family's own reference (rule 3); the
            # area's own NMR is what its post_ref was scaled from (place_risk: default x NMR / reference)
            ref = place_risk.reference(model, iso3)  # what the area's post_ref was scaled with (baseline)
            local_nmr = a["inputs"][risk.input].value * ref / engine.defaults(model)[risk.input]
            got = sources.kc_risk(base, iso3, place_name=a.get("adm1") or a.get("name"), local_nmr=local_nmr)
            if got is not None:
                # the area's risk re-read on the family's newborn mortality, against that family's own reference
                overrides[risk.input] = place_risk.at(
                    model, overrides[risk.input], got["factor"] * ref, got["reference"]
                )
                notes.append({"kind": "source", "input": risk.input, "value": overrides[risk.input], "how": got["how"],
                              "source": got["family"], "reference": got["reference"],
                              "area": bool(got.get("area"))})  # fmt: skip
        o = engine.run(model, overrides)
        x, price, d = OUTPUTS[model](o)
        x, d = x * factor, d * factor
        entry = {
            "name": a["name"],
            "level": a["level"],
            "share": a["share"],
            "visits": a.get("visits"),
            "model_x": x,
            "price": price,
            "deaths_per_100k": d,
            "inputs": {k: v.as_dict() for k, v in a["inputs"].items()},
            "notes": notes,
        }
        if detail:
            labels = _row_labels(model)
            entry["chain"] = [
                {"key": k, "label": labels[k]["label"], "step": labels[k]["step"], "value": o[k]}
                for k in CHAIN[model]
                if k in o and k in labels
            ]
        per_area.append(entry)

    model_x = sum(e["share"] * e["model_x"] for e in per_area)
    price = per_area[0]["price"] if per_area else None
    deaths_per_100k = sum(e["share"] * e["deaths_per_100k"] for e in per_area)
    country = model_country_result(model, iso3)

    out = {
        "model": model,
        "areas": per_area,
        "model_x": model_x,
        "model_cost_per_person": price,
        "model_deaths_per_100k": deaths_per_100k,
        "country_model_x": country["x"] if country else None,
        "cost_per_person": (total_usd / reached) if reached else None,
        "x": None,
        "deaths_averted": None,
        "cost_per_death": None,
        "clears_bar": None,
    }
    if reached and total_usd > 0 and per_area:
        r = reprice(model_x, price, deaths_per_100k, reached, total_usd, bar_x)
        out["x"] = r["x"]
        out["deaths_averted"] = r["deaths_averted"]
        out["cost_per_death"] = r["cost_per_death"]
        out["clears_bar"] = r["clears_bar"]
    if detail:
        loc = set(engine.location_keys(model))
        out["other_inputs"] = [
            {
                "key": i["key"],
                "label": i["label"],
                "value": i["value"],
                "unit": i["unit"],
                "block": i["block"],
                "type": i["type"],
                "where": i.get("where"),
            }
            for i in engine.spec(model)["inputs"]
            if i["key"] not in loc
        ]
        out["location_labels"] = {i["key"]: i["label"] for i in engine.spec(model)["inputs"] if i["key"] in loc}
        out["spec"] = {"version": engine.spec(model).get("version"), **engine.source()}
    return out
