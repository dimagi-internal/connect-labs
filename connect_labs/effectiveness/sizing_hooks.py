"""Where a scenario's listed inputs, baseline method and stated range meet a sizing: the hooks ``sizing.market_of``
calls.

``prepare`` turns one model's run into the run those inputs ask for: their model values beneath the ones typed in
(``i.<model>.<input>`` still wins), the delivery-confidence factor on the effect dial (the one place it is applied, for
every model), the per-place adjuster (later children by Richmond's rule, the baseline method's CHC and MBW figures) and
KC's risk by place on the method's source (``risk_source``). ``spread_rows`` puts on each place its result under every
published source Labs holds (``source_spread``), the one-line bracket a page shows beside the headline
(``source_bracket``: "9.9x using the UN estimate (IGME 2024). Other published estimates give 4.8x to 9.3x.") and the
location inputs the place ran at, each with its source, release and method (``baseline_inputs``: what a frozen
scenario keeps). ``finish`` adds the inputs used and the ±X% band on every result (``ranges``).

The listed inputs themselves are ``choices``; the figures behind a baseline method are ``sources``.
"""

from __future__ import annotations

from connect_labs.effectiveness import choices, engine, labs_inputs, place_risk, provenance, ranges, result, sources

#: Above this many places, a place's spread is worked out at its country's figures rather than its own (a territory
#: grain can hold hundreds of places, and the spread is a reading aid, not a result).
EXACT_SPREAD_PLACES = 400
#: What a bracket adds after saying which published INPUT figures disagree (``disagreement``).
CHECK_SENTENCE = "Check before quoting."
#: The input ``sources.disagree`` compares (a set's first), named as a reader says it, with its unit.
DISAGREE_INPUTS = {
    "deaths": ("under-five diarrhoea deaths", "per 100,000"),
    "nmr": ("newborn deaths", "per 1,000 live births"),
}


def _kc_hook(base: dict):
    def risk_source(place):
        local = (place.get("measures") or {}).get("nmr")
        country = (place.get("measures") or {}).get("nmr_country")
        got = sources.kc_risk(base, place["iso3"], place_name=place.get("name"), local_nmr=local)
        if got is None:
            return None
        return {
            "factor": got["factor"],
            "country_factor": got["country_factor"],
            "area": bool(got.get("area")),
            "reference": got["reference"],
            "reference_how": got["reference_how"],
            "source": got["family"],
            "families": got["families"],
            "release": got["release"],
            "year": got.get("projected_to") or got["year"],
            "method": sources.method(base),
            "how": got["how"],
            "citation": got.get("citation"),
            "fallback": got["fallback"],
            "raw_measure": local,
            "raw_country": country,
        }

    return risk_source


def national_figures() -> dict:
    """Labs' newest national coverage figures by country (``baseline.labs_national``), read once per data version."""
    from connect_labs.effectiveness import baseline

    return baseline.labs_national()


def prepare(scenario, model: str, run: dict) -> dict:
    """``run`` (``sizing``'s keyword set for ``market.size``) with the scenario's chosen inputs on it."""
    return prepare_values(scenario.values(), scenario.baseline.trust / 100, model, run)


def prepare_values(chosen: dict, trust: float, model: str, run: dict) -> dict:
    """``prepare`` from a scenario's values (``Scenario.values()``, or a baseline method alone) and its trust (0-1):
    what ``sizing.country_market`` uses, so a country row is built exactly as a market's place is."""
    base = choices.baseline(chosen)
    out = dict(run)
    out["overrides"] = {**choices.model_overrides(chosen, model), **(run.get("overrides") or {})}
    factor = choices.effect_factor(chosen)
    if factor != 1.0:
        out["dials"] = {**run["dials"], "effect": run["dials"]["effect"] * factor}
    record: dict = {}
    ran_on: dict = {}
    inner = choices.place_adjuster(chosen, model, out["overrides"])
    labs = labs_inputs.reads(model) and labs_inputs.on(base)
    held = national_figures() if labs else {}
    local_on = bool(run.get("place_risk", True))

    def adjust(place, inputs, _inner=inner):
        notes: list = []
        if labs:
            # the country's coverage inputs on Labs' newest national figure (``labs_inputs``), beneath the baseline
            # method's moves and the person's own inputs; a territory's own survey figure is kept
            spec = (engine.country(model, place["iso3"]) or {}).get("inputs") or {}
            inputs, notes = labs_inputs.apply(
                model,
                inputs,
                held.get(place["iso3"]),
                spec,
                engine.place_input_sources(model, place["iso3"]) or {},
                local=set(place.get("inputs") or {}) if local_on else set(),
                trust=trust,
                iso3=place["iso3"],
                rule=labs_inputs.rule_of(base),
            )
            if local_on and place.get("inputs_candidates"):
                # a region's own survey inputs by the same rule, among its survey's and its modelled figures
                inputs, local_notes = labs_inputs.place_rule(
                    model, inputs, place["inputs_candidates"], spec, labs_inputs.rule_of(base), trust
                )
                notes = [*notes, *local_notes]
        ran = ran_on[(place["iso3"], place["name"])] = sources.ran_on(model, notes)
        # record each place's inputs before and after, for the spread and the inputs a freeze keeps
        got, more = _inner(place, inputs, ran) if _inner else (inputs, [])
        record[(place["iso3"], place["name"])] = (dict(inputs), dict(got))
        return got, [*more, *notes]

    out["adjust"] = adjust
    if model == "kc" and not sources.moves_nothing(base):
        out["risk_source"] = _kc_hook(base)
    out["_record"] = record
    out["_trust"] = trust
    out["_baseline"] = base
    out["_ran_on"] = ran_on
    return out


def _x_and_d(model: str, inputs: dict) -> tuple[float, float]:
    from connect_labs.effectiveness import market

    o = engine.run(model, inputs)
    return result.OUTPUTS[model](o)[0], market.UNITS[model].deaths_per_100k(o)


def _alt_inputs(
    model: str,
    iso3: str,
    before: dict,
    fig: dict,
    values: dict | None = None,
    area_values: bool = False,
    ran: dict | None = None,
) -> dict:
    """A place's inputs with one family's figures for the model's set (levelled by the country's ratio, or as they
    are when ``area_values``: the figure is the place's own), CHC's ``rota_gain`` worked out again for that family's
    year."""
    own = sources._own(model, iso3, ran)
    alt = dict(before)
    for k, v in (values or fig["values"]).items():
        alt[k] = v if area_values else (before[k] * v / own[k] if own.get(k) and k in before else v)
    if model == "chc":
        alt["rota_gain"] = sources.rota_for(
            {"family": fig.get("family") or fig["source"], "year": fig["year"]}, iso3, ran
        )[0]
    return alt


def _area_alt(model: str, r: dict, fig: dict) -> dict | None:
    """IHME's own figure for the place a sizing row is (a state or province GBD splits out), standing in for the
    country figure ``fig`` with the same source, release and flags; None where IHME holds none for it."""
    if fig.get("source") != "gbd":
        return None
    area = sources._area_figure(
        "gbd", model, r["iso3"], {"unit": sources.gbd_unit(r["iso3"], r["name"]), "name": r["name"]}
    )
    if not area:
        return None
    return {
        **fig,
        **{k: area[k] for k in ("values", "release", "citation", "interval", "year") if k in area},
        "area": True,
    }


def _kc_risk_at(r: dict, fig: dict, trust: float, post_ref: float) -> float:
    """KC's risk at a place on one family's newborn mortality, with that family's own reference."""
    from connect_labs.effectiveness import market

    note = next((n for n in r.get("input_notes") or [] if n.get("kind") == "source"), None)
    local = note["raw_measure"] if note else r["measure"]
    country = note["raw_country"] if note else r["measure_country"]
    own = sources._figure("igme", "kc", r["iso3"])
    factor = fig["values"]["nmr"] / own["values"]["nmr"] if own else 1.0
    ref = sources.kc_reference(fig["source"], r["iso3"])[0]
    believed = market._pull(local * factor, (country * factor) if country else ref, trust)
    return place_risk.at("kc", post_ref, believed, ref)


def _using(r: dict, base: dict) -> str:
    if sources.moves_nothing(base):
        return "the UN estimate (IGME 2024)"
    if sources.method(base) == "newest":
        used = next((n for n in r.get("input_notes") or [] if n.get("kind") == "source"), None)
        if used is None or used.get("source") == "igme":
            return "the UN estimate (IGME 2024)"
        return f"{used['release']}, the most recent estimate here"
    fell = [n for n in r.get("input_notes") or [] if n.get("kind") == "source" and n.get("fallback")]
    if fell:
        return (
            "the UN estimate (IGME 2024), as "
            + sources.families()[sources.sources_of(base)[0]]["short"]
            + (" holds no figure here")
        )
    return sources.phrase(base)


def _mult(x: float) -> str:
    return f"{x:.1f}x"


def disagreement(spread: list[dict], figs: list[dict]) -> dict | None:
    """What ``sources.disagree`` found, in words: the published INPUT figures it compared (the latest of each family,
    WHO GHE's shown-only one included), quoted lowest first, and the result under each of them. None where they agree.

    ``sentence`` says what disagrees ("Published estimates of under-five diarrhoea deaths differ by more than 2x
    (IHME GBD 2023 69.9, UN IGME / CA CODE 2024 134.2, WHO GHE 2021 142.5 per 100,000)."); ``result`` the multiple
    across those same estimates, each end named by its source ("the result moves from 5.0x (one release)
    to 9.0x (another) across them", each named as it is published). The input estimates are what is
    more than 2x apart, never the results, which the rest of the model damps."""
    if not sources.disagree(figs):
        return None
    latest = [f for f in figs if not f.get("superseded")]
    key = next(iter(latest[0]["values"]))
    what, unit = DISAGREE_INPUTS.get(key, (key, ""))
    quoted = sorted(
        ({"source": f["source"], "release": f["release"], "value": next(iter(f["values"].values()))} for f in latest),
        key=lambda q: q["value"],
    )
    listed = ", ".join(f"{q['release']} {q['value']:.1f}" for q in quoted)
    out = {
        "input": key,
        "what": what,
        "unit": unit,
        "figures": quoted,
        "ratio": quoted[-1]["value"] / quoted[0]["value"],
        "sentence": f"Published estimates of {what} differ by more than {sources.DISAGREE:g}x ({listed}"
        + (f" {unit}" if unit else "")
        + ").",
        "low": None,
        "high": None,
        "result": "",
    }
    used = {f["source"] for f in latest}
    got = [s for s in spread if s.get("multiple") is not None and s["source"] in used]
    if got:
        # each end named by its source, so a reader sees which estimate gives the lower figure
        lo, hi = min(got, key=lambda s: s["multiple"]), max(got, key=lambda s: s["multiple"])
        out["low"], out["high"] = lo["multiple"], hi["multiple"]
        out["result"] = (
            f"the result moves from {_mult(out['low'])} ({lo['release']}) to {_mult(out['high'])} ({hi['release']})"
            " across them"
        )
    return out


def _bracket(r: dict, spread: list[dict], base: dict, figs: list[dict]) -> dict:
    used = set()
    note = next((n for n in r.get("input_notes") or [] if n.get("kind") == "source"), None)
    if sources.method(base) in ("newest", "latest", "projected"):
        used = {note["source"]} if note else {"igme"}
        if sources.method(base) == "projected" and sources.year_of(base):
            used = set()  # a carried figure is no published one: every published one is "other"
    others = [
        s["multiple"] for s in spread if s["multiple"] is not None and not s["superseded"] and s["source"] not in used
    ]
    out = {
        "multiple": r["multiple"],
        "using": _using(r, base),
        "low": min(others) if others else None,
        "high": max(others) if others else None,
        "disagree": sources.disagree(figs),
        "disagreement": disagreement(spread, figs),
    }
    text = f"{_mult(r['multiple'])} using {out['using']}."
    if len(others) == 1:
        text += f" Another published estimate gives {_mult(others[0])}."
    elif others:
        text += f" Other published estimates give {_mult(out['low'])} to {_mult(out['high'])}."
    if out["disagreement"]:
        text += f" {out['disagreement']['sentence']} {CHECK_SENTENCE}"
    out["text"] = text
    return out


def spread_rows(model: str, sized: dict, run: dict) -> None:
    """Call straight after the main sizing (a later sizing at another trust overwrites the record).

    Put ``source_spread`` and ``source_bracket`` on each place row Labs holds other published figures for (the row's
    multiple and deaths averted under each source's figures, all else as the scenario has it), and
    ``baseline_inputs`` on every row."""
    record = run.get("_record") or {}
    user = run.get("overrides") or {}
    base = run.get("_baseline") or {}
    ran_on = run.get("_ran_on") or {}
    trust = run.get("_trust", 1.0)
    exact = len(sized["rows"]) <= EXACT_SPREAD_PLACES
    cache: dict = {}
    for r in sized["rows"]:
        own = {**engine.defaults(model), **((engine.country(model, r["iso3"]) or {}).get("inputs") or {})}
        ran = ran_on.get((r["iso3"], r["name"])) or {}
        if model != "kc":
            own = sources._own(model, r["iso3"], ran)
        before, after = record.get((r["iso3"], r["name"]), (own, own))
        r["baseline_inputs"] = baseline_inputs(model, r, after, user, base)
        figs = sources.spread(model, r["iso3"], ran)
        if not figs or r["multiple"] is None:
            continue
        if model == "kc" and r.get("risk_basis") != "place":
            continue
        if not exact:
            before, after = own, own
        # worked out once for the places of a country that ran on the same figures
        key = None if exact else (r["iso3"], tuple(sorted((k, n["value"]) for k, n in ran.items())))
        if key in cache:
            ratios = cache[key]
        else:
            ratios = []
            if model == "kc":
                post_ref = {**engine.defaults("kc"), **after, **user}["post_ref"]
                now = _x_and_d(model, {**after, **user, "post_ref": r["risk"]})
                for f in figs:
                    risk = _kc_risk_at(r, f, trust, post_ref)
                    x, d = _x_and_d(model, {**after, **user, "post_ref": risk})
                    ratios.append((f, x / now[0] if now[0] else None, d / now[1] if now[1] else None, None, risk))
            else:
                now = _x_and_d(model, {**after, **user})
                for f in figs:
                    # a state or province IHME publishes its own figure for is valued at that figure, as choosing
                    # IHME values it (``sources.resolve``), not at the country's figure levelled by the place
                    area = _area_alt(model, r, f) if exact else None
                    if area:
                        f = area
                    x, d = _x_and_d(
                        model,
                        {
                            **_alt_inputs(model, r["iso3"], before, f, area_values=bool(area), ran=ran),
                            **user,
                        },
                    )
                    band = None
                    if f.get("interval") and len(f["values"]) == 1:
                        k = next(iter(f["values"]))
                        if k in f["interval"]:
                            lo, hi = (
                                _x_and_d(
                                    model,
                                    {
                                        **_alt_inputs(
                                            model,
                                            r["iso3"],
                                            before,
                                            f,
                                            {k: v},
                                            area_values=bool(area),
                                            ran=ran,
                                        ),
                                        **user,
                                    },
                                )[0]
                                for v in f["interval"][k]
                            )
                            band = (lo / now[0], hi / now[0]) if now[0] else None
                    ratios.append((f, x / now[0] if now[0] else None, d / now[1] if now[1] else None, band, None))
            if key:
                cache[key] = ratios
        r["source_spread"] = [
            {
                "source": f["source"],
                "short": f["short"],
                "release": f.get("release"),
                "year": f.get("year"),
                "input": next(iter(f["values"])),
                "value": next(iter(f["values"].values())),
                "values": f["values"],
                "citation": f.get("citation"),
                "superseded": f["superseded"],
                "shown_only": f["shown_only"],
                "multiple": r["multiple"] * rx if rx is not None else None,
                "multiple_low": r["multiple"] * band[0] if band else None,
                "multiple_high": r["multiple"] * band[1] if band else None,
                "deaths_averted": r["deaths_averted"] * rd if (rd is not None and r["deaths_averted"]) else None,
                "risk": risk,
                "exact": exact,
            }
            for f, rx, rd, band, risk in ratios
        ]
        r["source_bracket"] = _bracket(r, r["source_spread"], base, figs)


def baseline_inputs(model: str, r: dict, after: dict, user: dict, base: dict) -> list[dict]:
    """Every location input a place ran at: ``{"key", "value", "source", "release", "method", "how"}`` (the review's
    section 4.8 shape, ``baseline.Value.as_dict`` in spirit), so a frozen scenario can show and reproduce them."""
    notes = {n["input"]: n for n in r.get("input_notes") or [] if n.get("kind") == "source"}
    labs = {n["input"]: n for n in r.get("input_notes") or [] if n.get("kind") == "labs_input"}
    places = {n["input"]: n for n in r.get("input_notes") or [] if n.get("kind") == "labs_place"}
    meth = sources.method(base)
    spec = engine.spec(model)
    version = spec.get("version")
    country = (engine.country(model, r["iso3"]) or {}).get("inputs") or {}
    keys = [i["key"] for i in spec["inputs"] if i["block"] == "location"]
    # a place below the country (its name is not its country's)
    territory = bool(r.get("country")) and r.get("name") != r.get("country")
    local = set(r.get("local_inputs") or [])
    if model == "kc":
        keys = ["post_ref"]
    out = []
    for k in keys:
        if model == "kc":
            n = notes.get("nmr")
            scaled = r.get("risk_basis") == "place"
            out.append(
                {
                    "key": "post_ref",
                    "value": r.get("risk"),
                    "source": (n["source"] if n else "igme") if scaled else "model",
                    "release": (n["release"] if n else "UN IGME 2024") if scaled else f"connect-cea-models {version}",
                    "method": meth if scaled else "model",
                    "how": (
                        (
                            f"13% x place newborn mortality {r.get('measure') or 0:.1f} / reference "
                            f"{(n or {}).get('reference', place_risk.reference('kc', r.get('iso3'))):.1f}"
                            + (f"; {n['how']}" if n else "")
                        )
                        if scaled
                        else "the model's 13% (risk by place off)"
                    ),
                }
            )
            continue
        v = {**engine.defaults(model), **after, **user}.get(k)
        if k in user:
            row = {"source": "scenario", "release": None, "method": "set", "how": "set in this scenario"}
        elif k in notes:
            n = notes[k]
            # a mortality input moved by the baseline method: the method is its rule (``provenance.METHODS``)
            row = {
                "source": n["source"],
                "release": n["release"],
                "method": n["method"],
                "how": n["how"],
                "rule": n["method"],
                "rule_ref": provenance.method_ref(n["method"]),
                "assumptions": [],
            }
        elif k in labs and not labs[k]["fallback"]:
            n = labs[k]
            row = {
                "source": "labs_fallback" if n.get("labs_fallback") else "labs_national",
                "release": n["release"],
                "method": "labs_fallback" if n.get("labs_fallback") else "labs_newest",
                "how": n["how"],
                "year": n.get("year"),
                "basis": n.get("basis") or "survey",
                # which rule (and its version) picked it, from which candidates, what each other rule would give, and
                # the registered assumptions applied (``provenance``)
                **(
                    {
                        "rule": n["rule"],
                        "rule_version": n.get("rule_version"),
                        "candidates": n.get("candidates") or [],
                        "alternatives": n.get("alternatives") or {},
                    }
                    if n.get("rule")
                    else {}
                ),
                "assumptions": n.get("assumptions") or [],
                **({"se": n["se"]} if n.get("se") is not None else {}),
            }
        elif k in (r.get("local_inputs") or []) and k in places:
            n = places[k]
            row = {
                "source": "labs",
                "release": n.get("release"),
                "method": "place",
                "how": f"Labs' own figures for the place: {n['how']}",
                "year": n.get("year"),
                "rule": n["rule"],
                "rule_version": n.get("rule_version"),
                "candidates": n.get("candidates") or [],
                "alternatives": n.get("alternatives") or {},
                "assumptions": n.get("assumptions") or [],
            }
        elif k in (r.get("local_inputs") or []):
            own = (r.get("local_how") or {}).get(k) or {}
            row = {
                "source": "labs",
                "release": own.get("source"),
                "method": "place",
                "how": (
                    f"Labs' own figure for {own.get('measured_at') or 'the place'}: {own['how']} ({own.get('source')})"
                    if own.get("how")
                    else "Labs' own figure for the place (baseline layer), levelled to the country"
                ),
                "assumptions": own.get("assumptions") or [],
            }
        elif k in country:
            row = {
                "source": "model",
                "release": f"connect-cea-models {version}",
                "method": "latest",
                "how": labs[k]["how"] if k in labs else "the model's own country figure",
                "assumptions": ["spec_figure"],
            }
        else:
            row = {
                "source": "model",
                "release": f"connect-cea-models {version}",
                "method": "default",
                "how": "the model's default (no country figure)",
                "assumptions": ["spec_figure"],
            }
        # a region (or district) on a figure of its country's, not one of its own, says so
        if territory and k not in local and row["source"] not in ("scenario", "labs"):
            row = {**row, "assumptions": [*(row.get("assumptions") or []), "country_figure"]}
        out.append({"key": k, "value": v, **row})
    return out


def finish(scenario, payload: dict) -> dict:
    """The answer with the chosen inputs used, the baseline method's fallbacks and the stated range on every result."""
    chosen = scenario.values()
    base = choices.baseline(chosen)
    for m in payload["models"]:
        fell_back = sorted(
            {
                r["country"]
                for r in m["rows"]
                for n in r.get("input_notes") or []
                if n.get("fallback") and n["kind"] == "source"
            }
        )
        no_tfr = sum(
            1 for r in m["rows"] for n in r.get("input_notes") or [] if n["kind"] == "later" and n["fallback"]
        )
        m["applied"] = {
            "baseline": sources.label(base),
            "baseline_method": sources.method(base),
            "baseline_sources": list(sources.sources_of(base)),
            "baseline_fallback_countries": fell_back,
            "later_fallback_places": no_tfr,
            "effect_factor": choices.effect_factor(chosen),
            "chosen_inputs": choices.model_overrides(chosen, m["model"]),
            "range_shape": ranges.shape(m["model"]),
        }
    payload["choices"] = choices.describe(chosen, list(scenario.models), scenario.baseline.place_risk)
    from connect_labs.effectiveness import describe  # the scenario in the CEA's own terms, with the places it found

    payload["description"] = describe.describe(scenario, payload)
    return ranges.attach(payload, choices.range_pct(chosen))


def country_rows(model: str, base: dict, overrides: dict | None = None) -> list[dict]:
    """Each country the model publishes figures for, as Market size builds a place (``sizing.country_market``): its
    result under the baseline method ``base`` (``multiple``, with how each moved input was made), its result under
    every published source Labs holds (``source_spread``) and the bracket line (``source_bracket``). Best first."""
    from connect_labs.effectiveness import sizing

    return sizing.country_market(model, base, overrides)


def _brief(got: dict) -> dict:
    return {
        "source": got["family"],
        "release": got["release"],
        "how": got["how"],
        "fallback": got["fallback"],
        "reference": got.get("reference"),
    }


def _spread_entry(f: dict) -> dict:
    return {
        "source": f["source"],
        "short": f["short"],
        "release": f["release"],
        "year": f["year"],
        "input": next(iter(f["values"])),
        "value": next(iter(f["values"].values())),
        "values": f["values"],
        "superseded": f["superseded"],
        "shown_only": f["shown_only"],
        "citation": f["citation"],
        "exact": True,
    }
