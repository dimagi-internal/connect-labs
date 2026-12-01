"""Which published figure a place's model input rests on: a scenario's source policy, and the spread across sources.

The models set some inputs per country from one source (CHC's under-five diarrhoea deaths: UN IGME / CA CODE 2024).
Other bodies publish the same measure and disagree, sometimes by half: DRC's is 157.7 per 100,000 from UN IGME and
44.9 from IHME GBD 2023, which takes CHC there from 9.9x to 4.8x GiveWell's benchmark; Nigeria goes the other way
(30 Nov 2026 notes). ``data/alt_sources.json`` holds the other figures Labs has, each with its source, release, year
and citation, and only ones with a named source.

A scenario's ``source=`` policy picks which one a place uses (``POLICIES``): the models' own (the default, nothing
moves), GiveWell's own figure where GiveWell has published one, the latest IHME GBD release Labs holds, or the average
of every figure held. Where a policy has no figure for a place, the place keeps the model's and says so
(``fallback``). A territory's figure is moved by its country's ratio (alternative over the model's), since the
alternatives are national.

``spread`` gives a place's result under each source it has, so "the choice of source alone halves DRC" is on the page.
Pure: no Django.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

DATA = Path(__file__).with_name("data") / "alt_sources.json"
DEFAULT = "default"
POLICIES = ("default", "givewell", "ihme", "average")


@lru_cache(maxsize=1)
def registry() -> dict:
    with DATA.open(encoding="utf-8") as f:
        return json.load(f)


def labels() -> dict:
    return registry()["sources"]


def policy_choices() -> list[dict]:
    """The policies a scenario can pick, in the order a page shows them."""
    s = labels()
    return [{"key": k, "label": s[k]["label"], "short": s[k]["short"]} for k in POLICIES]


def inputs_for(model: str) -> list[str]:
    """The model's inputs Labs holds other sources for."""
    return [k.split(".", 1)[1] for k in registry()["inputs"] if k.split(".", 1)[0] == model]


def figures(model: str, key: str, iso3: str) -> list[dict]:
    """The alternative figures held for one input in one country (never the model's own)."""
    entry = registry()["inputs"].get(f"{model}.{key}") or {}
    return list((entry.get("figures") or {}).get((iso3 or "").upper(), []))


def _latest(figs: list[dict], source: str) -> dict | None:
    mine = [f for f in figs if f["source"] == source]
    return max(mine, key=lambda f: f["year"]) if mine else None


def pick(policy: str, model: str, key: str, iso3: str, model_value: float) -> dict:
    """The figure a policy gives one input in one country: ``{"value", "source", "citation", "fallback"}``.

    ``model_value`` is the model's own figure for the country (the default). ``fallback`` is True when the policy
    asked for a figure Labs does not hold there, so the model's stands."""
    own = {"value": model_value, "source": DEFAULT, "citation": None, "fallback": False}
    if policy in (None, DEFAULT):
        return own
    figs = figures(model, key, iso3)
    if policy == "average":
        held = [f for f in figs if f["source"] in ("givewell", "ihme", "who_ghe")]
        values = sorted({round(model_value, 6), *[round(f["value"], 6) for f in held]})
        if not held:
            return {**own, "fallback": True}
        return {
            "value": sum(values) / len(values),
            "source": "average",
            "citation": "average of "
            + ", ".join([f"the model's {model_value:g}"] + [f"{f['release']} {f['value']:g}" for f in held])
            + " (a figure held twice counts once)",
            "fallback": False,
        }
    got = _latest(figs, policy)
    if got is None:
        return {**own, "fallback": True}
    return {
        "value": got["value"],
        "source": policy,
        "citation": got["citation"],
        "release": got["release"],
        "fallback": False,
    }


def apply(policy: str, model: str, iso3: str, inputs: dict, model_inputs: dict) -> tuple[dict, list[dict]]:
    """``inputs`` (a place's, as the model will run them) with the policy's figures in place, and what was used.

    ``model_inputs`` are the model's own country figures (the spec's place, or its defaults): an alternative is
    national, so a place's own figure is moved by the country's ratio of the two."""
    used = []
    if policy in (None, DEFAULT):
        return inputs, used
    out = dict(inputs)
    for key in inputs_for(model):
        country = model_inputs.get(key)
        if country is None or key not in out:
            continue
        got = pick(policy, model, key, iso3, country)
        if not got["fallback"] and country:
            out[key] = out[key] * got["value"] / country
        used.append({"input": key, **got})
    return out, used


def spread(model: str, iso3: str, model_inputs: dict) -> list[dict]:
    """Every figure held for a country's place inputs, the model's first: ``[{"source", "short", "input", "value",
    "release", "citation"}]``. Empty when Labs holds no alternative there."""
    out = []
    s = labels()
    for key in inputs_for(model):
        figs = figures(model, key, iso3)
        if not figs or model_inputs.get(key) is None:
            continue
        out.append(
            {
                "source": DEFAULT,
                "short": s[DEFAULT]["short"],
                "input": key,
                "value": model_inputs[key],
                "release": registry()["inputs"][f"{model}.{key}"]["default_source"],
                "citation": None,
            }
        )
        for f in sorted(figs, key=lambda f: (f["source"], -f["year"])):
            out.append({**f, "short": s[f["source"]]["short"], "input": key})
    return out
