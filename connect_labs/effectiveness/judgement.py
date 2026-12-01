"""Where a scenario's stances, source policy and stated range meet a sizing: the two hooks ``sizing.market_of`` calls.

``prepare`` turns one model's run into the run the stances ask for: their input settings beneath the person's own
(``i.<model>.<input>`` still wins), the delivery-confidence factor on the effect dial (the one place it is applied, for
every model), and the per-place adjuster (later children by Richmond's rule, the source policy). ``finish`` adds to the
answer what a reader needs to read it: the stances used, each place's source spread, and the ±X% band on every result
(``ranges``).

The stances themselves are ``stances``; the figures behind a source policy are ``sources``.
"""

from __future__ import annotations

from connect_labs.effectiveness import engine, ranges, result, sources, stances

#: Above this many places, a place's spread is worked out at its country's figures rather than its own (a territory
#: grain can hold hundreds of places, and the spread is a reading aid, not a result).
EXACT_SPREAD_PLACES = 400


def prepare(scenario, model: str, run: dict) -> dict:
    """``run`` (``sizing``'s keyword set for ``market.size``) with the scenario's stances on it."""
    st = scenario.stances
    out = dict(run)
    out["overrides"] = {**stances.model_overrides(st, model), **(run.get("overrides") or {})}
    factor = stances.effect_factor(st)
    if factor != 1.0:
        out["dials"] = {**run["dials"], "effect": run["dials"]["effect"] * factor}
    record: dict = {}
    adjust = stances.place_adjuster(st, model)
    if sources.inputs_for(model):
        # record each place's inputs before and after, for the spread
        inner = adjust

        def adjust(place, inputs, _inner=inner):
            got, notes = _inner(place, inputs) if _inner else (inputs, [])
            record[(place["iso3"], place["name"])] = (dict(inputs), dict(got))
            return got, notes

    out["adjust"] = adjust
    out["_record"] = record
    return out


def _x_and_d(model: str, inputs: dict) -> tuple[float, float]:
    from connect_labs.effectiveness import market

    o = engine.run(model, inputs)
    return result.OUTPUTS[model](o)[0], market.UNITS[model].deaths_per_100k(o)


def spread_rows(model: str, sized: dict, run: dict) -> None:
    """Call straight after the main sizing (a later sizing at another trust overwrites the record).

    Put ``source_spread`` on each place row the registry holds other figures for: the row's multiple and deaths
    averted under each source, all else as the scenario has it."""
    record = run.get("_record") or {}
    user = run.get("overrides") or {}
    exact = len(sized["rows"]) <= EXACT_SPREAD_PLACES
    cache: dict = {}
    for r in sized["rows"]:
        own = {**engine.defaults(model), **((engine.country(model, r["iso3"]) or {}).get("inputs") or {})}
        figs = sources.spread(model, r["iso3"], own)
        if not figs or r["multiple"] is None:
            continue
        before, after = record.get((r["iso3"], r["name"]), (own, own)) if exact else (own, own)
        key = None if exact else r["iso3"]
        if key in cache:
            ratios = cache[key]
        else:
            now = _x_and_d(model, {**after, **user})
            ratios = []
            for f in figs:
                country = own[f["input"]]
                alt = {**before, f["input"]: before[f["input"]] * f["value"] / country if country else f["value"]}
                x, d = _x_and_d(model, {**alt, **user})
                ratios.append((f, x / now[0] if now[0] else None, d / now[1] if now[1] else None))
            if key:
                cache[key] = ratios
        r["source_spread"] = [
            {
                "source": f["source"],
                "short": f["short"],
                "release": f.get("release"),
                "input": f["input"],
                "value": f["value"],
                "citation": f.get("citation"),
                "multiple": r["multiple"] * rx if rx is not None else None,
                "deaths_averted": r["deaths_averted"] * rd if (rd is not None and r["deaths_averted"]) else None,
                "exact": exact,
            }
            for f, rx, rd in ratios
        ]


def finish(scenario, payload: dict) -> dict:
    """The answer with the stances used, the source policy's fallbacks and the stated range on every result."""
    st = scenario.stances
    for m in payload["models"]:
        fell_back = sorted(
            {
                r["country"]
                for r in m["rows"]
                for n in r.get("stance_notes") or []
                if n.get("fallback") and n["kind"] == "source"
            }
        )
        no_tfr = sum(
            1 for r in m["rows"] for n in r.get("stance_notes") or [] if n["kind"] == "later" and n["fallback"]
        )
        m["judgement"] = {
            "source_policy": stances.source_policy(st),
            "source_fallback_countries": fell_back,
            "later_fallback_places": no_tfr,
            "effect_factor": stances.effect_factor(st),
            "stance_inputs": stances.model_overrides(st, m["model"]),
            "range_shape": ranges.shape(m["model"]),
        }
    payload["stances"] = stances.describe(st, list(scenario.models), scenario.place_risk)
    return ranges.attach(payload, stances.range_pct(st))
