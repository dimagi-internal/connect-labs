"""Explore a Connect model: set its inputs, read its chain, test how sensitive it is.

This is the cost-effectiveness explorer's engine. It is a thin layer over ``engine`` (the models' own
formulas) and ``valuation``: it adds no arithmetic of its own, so what the explorer shows is exactly
what the delivered ranking and any scenario compute for the same inputs.

A model's inputs come with the metadata its builders wrote in the spec: a label, what it means, where
to find it, the range seen in the countries, and a low and a high case. Those drive the explorer's form
and its sensitivity (``sensitivity``): the low and high case of each input that has them, one at a
time, against the multiple the model gives. ``grid`` varies two inputs together; ``scenarios`` and
``places`` run the cases the spec already holds.

Pure functions: nothing here touches the database.
"""

from __future__ import annotations

import json
import math
import re

from connect_labs.effectiveness import choices, engine, evidence, groups, history, result, valuation

#: Blocks a person sets for a place and a programme; the rest are the model's published and fixed values.
EDITABLE_BLOCKS = ("location", "program", "judgement call")


class ExploreError(ValueError):
    """A request the explorer cannot run, in words a person can act on.

    ``message`` is the only text a caller shows: it is written here, never an exception's own text.
    """

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def models() -> dict[str, dict]:
    """Each model's label, unit, variant and live Sheet, from the vendored summary."""
    with valuation.SUMMARY.open(encoding="utf-8") as f:
        return json.load(f)["models"]


def _spec_inputs(model: str) -> list[dict]:
    if model not in engine.MODELS:
        raise ExploreError(f"Unknown model {model!r}. The models are: {', '.join(engine.MODELS)}.")
    return engine.spec(model)["inputs"]


def _number(value):
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


#: A switch's label ends with what its codes mean, as the Sheet writes it: "Deworming included (1 = yes, 0 = no)".
_CODE = re.compile(r"(\d+)=([^()=]+)")


def options(i: dict) -> tuple[list[dict] | None, str]:
    """A switch's choices, ``[{"value", "text"}]`` in the order its label gives them, and its label without the
    codes: "Deworming included" with Yes (1) and No (0), "Delivery model" with Door to door (1) and Free pickup
    (2). ``(None, label)`` for any other input, and for a switch whose label does not say its codes."""
    if i.get("unit") != "switch":
        return None, i["label"]
    return _coded(i["label"])


def _coded(label: str) -> tuple[list[dict] | None, str]:
    """The codes a label ends with, ``[{"value", "text"}]``, and the label without them; ``(None, label)``
    when it ends with none."""
    tail = label.rstrip()
    start = tail.rfind("(")
    if start < 0 or not tail.endswith(")"):
        return None, label
    parts = [part.replace(" ", "") for part in tail[start + 1 : -1].split(",")]
    found = [_CODE.fullmatch(part) for part in parts]
    if len(found) < 2 or not all(found):
        return None, label
    choices_ = []
    for f, part in zip(found, tail[start + 1 : -1].split(",")):
        text = part.split("=", 1)[1].strip()
        choices_.append({"value": float(f.group(1)), "text": text[:1].upper() + text[1:]})
    return choices_, tail[:start].rstrip()


def _chain_row(r: dict, value) -> dict:
    """One row of the working. A row whose label says its codes ("Vitamin A included (1 = yes, 0 = no)") is
    labelled without them and carries the code's word as ``text`` ("Yes")."""
    codes, label = _coded(r["label"])
    out = {"key": r["key"], "label": label, "step": r["step"], "value": value, "format": r.get("format")}
    named = [c["text"] for c in codes or [] if c["value"] == value]
    if named:
        out["text"] = named[0]
    else:
        out["label"] = r["label"]
    return out


def inputs(model: str, named: bool = False) -> list[dict]:
    """Every input with the metadata the form needs, in the order the spec lists them. With ``named``, for a page
    that offers a switch's choices as a list, a switch's label is given without its codes and its choices as
    ``options`` (``options``); otherwise every label is the spec's own, codes included, so a page that prints
    the number still says what it means."""
    out = []
    for i in _spec_inputs(model):
        coded, label = options(i) if named else (None, i["label"])
        out.append(
            {
                "key": i["key"],
                "label": label,
                "options": coded,
                "unit": i["unit"],
                "block": i["block"],
                "type": i.get("type"),
                "value": i["value"],
                "low": _number(i.get("low")),
                "high": _number(i.get("high")),
                "meaning": i.get("meaning"),
                "where": i.get("where"),
                "range": i.get("range"),
                "format": i.get("format"),
                "group": groups.group_of(model, i["key"]),
                "editable": i["block"] in EDITABLE_BLOCKS,
                # Why the input has this value, from connect-cea-models' evidence cards (``effectiveness.evidence``).
                "evidence": evidence.card(model, i["key"]),
                # How its value has changed, and why (``effectiveness.history``).
                "history": history.of_input(model, i),
            }
        )
    return out


def clean_overrides(model: str, raw: dict | None) -> dict[str, float]:
    """Keep only valid input keys with finite numbers; say which were refused."""
    keys = {i["key"] for i in _spec_inputs(model)}
    out: dict[str, float] = {}
    bad = []
    for k, v in (raw or {}).items():
        n = _number(v)
        if k not in keys or n is None:
            bad.append(k)
        else:
            out[k] = n
    if bad:
        raise ExploreError(f"Not an input of {model}, or not a number: {', '.join(sorted(bad))}.")
    return out


def inputs_under(model: str, overrides: dict, values: dict | None) -> dict:
    """The inputs a model runs at under a scenario's ``values`` (``Scenario.values()``): the listed inputs' model
    values (``choices.model_overrides``) beneath the ones typed in (``overrides``), as Market size and
    Implementations apply them."""
    return {**choices.model_overrides(values or {}, model), **overrides}


def _headline(model: str, overrides: dict, values: dict | None = None) -> tuple[float, float, float]:
    """(multiple of the benchmark, price per person, deaths per 100,000) at these inputs, under ``values`` (a
    scenario's chosen inputs, ``choices.from_params``): their model inputs beneath ``overrides`` and the delivery
    confidence on the effect (``choices.effect_factor``)."""
    try:
        x, price, deaths = result.OUTPUTS[model](engine.run(model, inputs_under(model, overrides, values)))
    except ZeroDivisionError:
        raise ExploreError(
            "Those inputs divide by zero somewhere in the model: check for a zero or a blank."
        ) from None
    f = choices.effect_factor(values or {})
    return x * f, price, deaths * f


def run(model: str, overrides: dict | None = None, values: dict | None = None) -> dict:
    """The model at its own inputs with ``overrides`` applied, under ``values`` (``Scenario.values()``: the listed
    inputs, baseline method and range; none is the models as published): the headline and every row of the chain."""
    overrides = clean_overrides(model, overrides)
    try:
        rows = engine.run(model, inputs_under(model, overrides, values))
    except ZeroDivisionError:
        raise ExploreError(
            "Those inputs divide by zero somewhere in the model: check for a zero or a blank."
        ) from None
    x, price, deaths = _headline(model, overrides, values)
    chain = [
        _chain_row(r, rows[r["key"]]) for r in engine.spec(model)["rows"] if not r.get("text") and r["key"] in rows
    ]
    bar = valuation.bar()
    return {
        "model": model,
        "overrides": overrides,
        "headline": {
            "multiple": x,
            "price_per_person": price,
            "deaths_per_100k": deaths,
            "bar": bar,
            "clears_bar": x >= bar,
        },
        "chain": chain,
    }


def default_included(model: str) -> list[str]:
    """The inputs sensitivity covers until the caller chooses: every input the spec gives a low and a high case."""
    return [i["key"] for i in inputs(model) if i["low"] is not None and i["high"] is not None]


def sensitivity(
    model: str, overrides: dict | None = None, include: list[str] | None = None, values: dict | None = None
) -> dict:
    """What moves the multiple, for the inputs the caller has switched on.

    ``rows`` has one entry per input that has a low and a high case, whether or not it is included; an included
    one carries the multiple at each case (each moved alone, the rest where they are). ``combined`` moves every
    included input to its worse case together, and to its better case together, so the spread of the whole set
    is visible and not only each input's own. ``groups`` gives the same per group (baseline, counterfactual,
    effectiveness, cost, other). Which case is worse is read per input from the model, so an input whose "low"
    case helps is still counted on the right side.
    """
    overrides = clean_overrides(model, overrides)
    ranged = {i["key"]: i for i in inputs(model) if i["low"] is not None and i["high"] is not None}
    chosen = default_included(model) if include is None else [k for k in include if k in ranged]
    base = _headline(model, overrides, values)[0]
    rows, worst, best = [], {}, {}
    for key, i in ranged.items():
        row = {
            "key": key,
            "label": i["label"],
            "unit": i["unit"],
            "format": i["format"],
            "group": i["group"],
            "low": i["low"],
            "high": i["high"],
            "included": key in chosen,
            "multiple_at_low": None,
            "multiple_at_high": None,
            "swing": None,
        }
        if key in chosen:
            x_low = _headline(model, {**overrides, key: i["low"]}, values)[0]
            x_high = _headline(model, {**overrides, key: i["high"]}, values)[0]
            row.update(multiple_at_low=x_low, multiple_at_high=x_high, swing=abs(x_high - x_low))
            worst[key], best[key] = (i["low"], i["high"]) if x_low <= x_high else (i["high"], i["low"])
        rows.append(row)

    def spread(keys):
        if not keys:
            return None
        return {
            "worst": _headline(model, {**overrides, **{k: worst[k] for k in keys}}, values)[0],
            "best": _headline(model, {**overrides, **{k: best[k] for k in keys}}, values)[0],
            "n": len(keys),
        }

    by_group = {}
    for g in groups.ORDER:
        in_group = [k for k in chosen if ranged[k]["group"] == g]
        if in_group:
            by_group[g] = spread(in_group)
    return {"base": base, "rows": rows, "combined": spread(chosen), "groups": by_group}


def grid(
    model: str,
    x_key: str,
    xs: list[float],
    y_key: str,
    ys: list[float],
    overrides: dict | None = None,
    values: dict | None = None,
) -> dict:
    """The multiple across two inputs: rows are ``y_key`` values, columns are ``x_key`` values."""
    overrides = clean_overrides(model, overrides)
    keys = {i["key"] for i in _spec_inputs(model)}
    if x_key not in keys or y_key not in keys or x_key == y_key:
        raise ExploreError("Pick two different inputs of the model for the grid.")
    xs = [clean_overrides(model, {x_key: v})[x_key] for v in xs]
    ys = [clean_overrides(model, {y_key: v})[y_key] for v in ys]
    if len(xs) * len(ys) > 400:
        raise ExploreError("A grid is at most 400 cells.")
    cells = [[_headline(model, {**overrides, x_key: x, y_key: y}, values)[0] for x in xs] for y in ys]
    return {"x_key": x_key, "xs": xs, "y_key": y_key, "ys": ys, "multiples": cells}


def delivery_overrides(model: str, place_inputs: dict, cost_per_person: float | None) -> dict[str, float]:
    """Inputs that put one delivered opportunity into the model, so its answer can be explored.

    ``place_inputs`` are the opportunity's place inputs as the baseline resolved them (location inputs
    only are kept); ``cost_per_person`` is what it actually cost per person reached. The model's price per
    person is its cost input plus fixed extras (a deworming tablet, say), so the cost input is shifted by
    the difference, which makes the model's price equal the observed one. The explorer then gives the same
    multiple ``result.evaluate`` gives for that opportunity at that place, because both are the model's
    result re-priced (``result.reprice``).
    """
    location = set(engine.location_keys(model))
    overrides = clean_overrides(model, {k: v for k, v in (place_inputs or {}).items() if k in location})
    if cost_per_person and cost_per_person > 0:
        price_now = _headline(model, overrides)[1]
        shifted = engine.defaults(model)["cost"] + (cost_per_person - price_now)
        if shifted > 0:
            overrides["cost"] = shifted
    return overrides


def scenarios(model: str) -> list[dict]:
    """The scenarios the model's builders wrote, each run: their name, what they set, and the result."""
    out = []
    for s in engine.spec(model).get("scenarios") or []:
        x, price, deaths = _headline(model, clean_overrides(model, s["sets"]))
        out.append(
            {"name": s["name"], "sets": s["sets"], "multiple": x, "price_per_person": price, "deaths_per_100k": deaths}
        )
    return out


def places(model: str) -> list[dict]:
    """The model at each country's own figures, where the spec holds them, best multiple first."""
    out = []
    for iso3, p in (engine.spec(model).get("places") or {}).items():
        r = result.model_country_result(model, iso3)
        if r:
            out.append(
                {
                    "iso3": iso3,
                    "name": p.get("name") or iso3,
                    "inputs": p.get("inputs") or {},
                    "input_sources": engine.place_input_sources(model, iso3),
                    **r,
                }
            )
    out.sort(key=lambda r: -r["x"])
    return out


# ---------------------------------------------------------------------------------------------------- the link


def link_state(params) -> tuple[str, dict, dict]:
    """What a Models link asks for: ``(model, the person's own inputs as given, values)``, read in the scenario
    pages' spelling (``models=<model>``, ``i.<model>.<input>``, the chosen inputs, baseline method and range keys;
    ``choices.from_params``) so a scenario's link opens here as it is. The explorer runs one model: the first one
    named. The old spelling (``model=<model>``, ``i_<input>``) still opens. The model is not checked here (the page
    says what it does with an unknown one)."""
    named = [m for m in str(params.get("models") or "").split(",") if m.strip()]
    model = (named[0].strip() if named else None) or params.get("model") or "chc"
    raw = {k[2:]: v for k, v in params.items() if k.startswith("i_")}
    prefix = f"i.{model}."
    raw.update({k[len(prefix) :]: v for k, v in params.items() if k.startswith(prefix)})
    return model, raw, choices.from_params(params)


def link_query(model: str, overrides: dict | None = None, values: dict | None = None) -> dict:
    """The Models page's link keys for ``model`` at ``overrides`` under ``values``, in the scenario pages'
    spelling (``link_state`` reads them back): the one place they are written. ``views.models.link`` makes it a
    URL; the page writes its own address the same way (static/effectiveness/models.js)."""
    query = {
        "models": model,
        **{f"i.{model}.{k}": v for k, v in (overrides or {}).items()},
        **choices.to_params(values or {}),
    }
    if engine.version() != engine.LIVE:
        query["model_version"] = engine.version()
    return query
