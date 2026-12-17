"""Results by country: one programme in one country, the answer first and then what it rests on.

A reading page beside CEA models (the full explorer, unchanged). Pick a programme and a country (or the model's
typical inputs, or one of its own cases); the page shows the published model's answer there, the inputs that
move it most with where each comes from, and the whole working. Any input can be changed in place: the page then
shows the scenario beside the published figure. Every number is the same engine's (``explore``), through the same
run endpoint as CEA models (``cea:models_run``), so the two pages cannot disagree.
"""

from __future__ import annotations

from collections.abc import Mapping

from django.contrib.auth.mixins import LoginRequiredMixin
from django.shortcuts import render
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.views import View

from connect_labs.effectiveness import choices, engine, explore, groups, place_risk, result, sources, valuation
from connect_labs.effectiveness.versions import ModelVersionMixin
from connect_labs.labs.chrome import NOT_USED, page_chrome

DEFAULT_MODEL = "chc"

#: How many inputs "What this rests on" shows: the ones that move the answer most, by the model's own sensitivity.
TOP_INPUTS = 8

#: What "deaths averted per 100,000" counts (``result.OUTPUTS``). A CHC child is counted once a campaign, and
#: the working below the answer gives the deaths for the whole year, so the period is always said.
DEATHS_LABEL = {
    "chc": "Deaths averted per 100,000 children, each campaign",
    "kc": "Deaths averted per 100,000 small babies",
    "mbw": "Deaths averted per 100,000 mother and baby pairs",
}

#: Said wherever a changed figure shows: a scenario is a what-if, not a published result.
SCENARIO_NOTE = "Your numbers are for exploring only. Check them before you share any figure from them."


def kc_places(base: Mapping[str, str] | None = None) -> list[dict]:
    """Kangaroo Care at each country: the model holds no country figures of its own, so a country is the model with
    its baseline risk set by the agreed rule (``place_risk``): the published model's own figure where it sets the
    country (Uganda), otherwise 4 times the country's newborn mortality. The countries are the
    ones MBW publishes newborn mortality for, as on Market size (``sizing_hooks.country_rows``). Under a baseline
    method (``base``, ``sources.from_params``) the newborn mortality is the method's (``sources.kc_risk``), as
    Market size moves it."""
    risk = place_risk.PLACE_RISK["kc"]
    default = engine.defaults("kc")[risk.input]
    own_figures = place_risk.MODEL_SETS.get("kc", {})
    out = []
    for iso3, p in (engine.spec(sources._spec_model("kc")).get("places") or {}).items():
        fig = sources._figure("igme", "kc", iso3)
        nmr = (fig or {}).get("values", {}).get(risk.measure)
        if not nmr:
            continue
        value = place_risk.scaled("kc", default, nmr, iso3)
        name = p.get("name") or iso3
        got = sources.kc_risk(base, iso3) if base and iso3 not in own_figures else None
        if iso3 in own_figures:
            how = f"The published model's own figure for {name} (one of its own cases)"
        elif got:
            value = default * nmr * got["factor"] / got["reference"]
            moved = nmr * got["factor"]
            how = f"{place_risk.KC_RISK_MULTIPLE:g} x newborn mortality {moved:.1f} per 1,000 ({got['how']})"
        else:
            how = f"{place_risk.KC_RISK_MULTIPLE:g} x newborn mortality {nmr:.1f} per 1,000 ({fig.get('release')})"
        head = explore.run("kc", {risk.input: value})["headline"]
        out.append(
            {
                "iso3": iso3,
                "name": name,
                "inputs": {risk.input: value},
                "input_sources": {risk.input: {"value": value, "source": how}},
                "x": head["multiple"],
                "price": head["price_per_person"],
                "deaths_per_100k": head["deaths_per_100k"],
            }
        )
    out.sort(key=lambda r: -r["x"])
    return out


def country_places(model: str, base: Mapping[str, str] | None = None) -> list[dict]:
    """The model at each country, best multiple first, under the baseline method ``base`` (``sources.from_params``;
    the models' own figures when it is empty). A country's death rates are the method's, as Market size and a
    scenario put them (``choices.place_adjuster``), and its sources say so."""
    if model == "kc":
        return kc_places(base)
    places = explore.places(model)
    adjust = choices.place_adjuster(base, model) if base and not sources.moves_nothing(base) else None
    if adjust is None:
        return places
    out = []
    for p in places:
        moved, notes = adjust({"iso3": p["iso3"], "name": p["name"]}, {**engine.defaults(model), **p["inputs"]})
        used = [n for n in notes if n.get("kind") == "source" and n["input"] in moved]
        if not used:
            out.append(p)
            continue
        inputs = {**p["inputs"], **{n["input"]: moved[n["input"]] for n in used}}
        x, price, deaths = result.OUTPUTS[model](engine.run(model, inputs))
        from_ = dict(p["input_sources"])
        for n in used:
            from_[n["input"]] = {
                "value": moved[n["input"]],
                "source": n.get("how") or n.get("release") or "",
                "year": n.get("year"),
                "basis": "modelled",
            }
        out.append({**p, "inputs": inputs, "input_sources": from_, "x": x, "price": price, "deaths_per_100k": deaths})
    out.sort(key=lambda r: -r["x"])
    return out


def moved_inputs(model: str) -> list[str]:
    """The model inputs a data source moves at a country: its death rates, and KC's risk by place."""
    return ["post_ref"] if model == "kc" else sources.inputs_for(model)


def swap_source_inputs(model: str, overrides: dict, places: list[dict], iso3: str) -> dict:
    """``overrides`` with the inputs a data source moves (``moved_inputs``) set to country ``iso3``'s under the
    page's source (``places``, from ``country_places``), where the link set them. CEA models asks for this when the
    reader changes source on numbers that were a country's, so the open calculation moves with the country list
    and is not left on the old source's death rates. A reader's own value is never matched, so it stays."""
    place = next((p for p in places if p["iso3"] == (iso3 or "").upper()), None)
    if place is None:
        return overrides
    got = place["inputs"]
    return {**overrides, **{k: got[k] for k in moved_inputs(model) if k in overrides and k in got}}


def source_choice(params, model: str | None = None) -> dict:
    """The Data source control a page shows: the options (``sources.choices``), the one the link picks, and its
    link keys, so the page can carry them into every link it writes."""
    base = sources.from_params(params)
    options, key = sources.choices(), sources._choice_key(base)
    if all(o["key"] != key for o in options):
        # A link with a setting the list does not offer (a projection to 2030): offered too, so the list says it.
        options = [*options, {"key": key, "label": sources.label(base), "params": sources.to_params(base)}]
    return {
        "options": options,
        "key": key,
        "params": sources.to_params(base),
        "label": sources.label(base),
        # every link key a data source sets, so a page can clear the old choice's before it writes a new one
        "keys": [sources.METHOD_KEY, sources.SOURCES_KEY, sources.YEAR_KEY],
        "moves": moved_inputs(model) if model else [],
    }


@method_decorator(page_chrome(labs_context=NOT_USED), name="dispatch")
class ResultsView(LoginRequiredMixin, ModelVersionMixin, View):
    def get(self, request):
        model = request.GET.get("model") or DEFAULT_MODEL
        if model not in engine.MODELS:
            model = DEFAULT_MODEL
        meta = explore.models()
        sensitivity = explore.sensitivity(model, {}, None, None)
        top = [r["key"] for r in sorted(sensitivity["rows"], key=lambda r: -(r.get("swing") or 0)) if r.get("swing")][
            :TOP_INPUTS
        ]
        data = {
            "model": model,
            "models": {k: {**meta[k], "key": k} for k in engine.MODELS},
            "inputs": explore.inputs(model, named=True),
            "blocks": groups.blocks(),
            "top": top,
            "sensitivity": sensitivity,
            "deaths_label": DEATHS_LABEL[model],
            "published": explore.run(model, None, None),
            "scenarios": explore.scenarios(model),
            "places": country_places(model, sources.from_params(request.GET)),
            # the Data source control: the countries above are under the one the link picks
            "source": source_choice(request.GET),
            "bar": valuation.bar(),
            "version": engine.spec(model).get("version"),
            "model_version": "" if engine.describe()["live"] else engine.describe()["name"],
            "place": request.GET.get("place", ""),
            "run_url": reverse("cea:models_run"),
            "explorer_url": reverse("cea:models"),
            "scenario_note": SCENARIO_NOTE,
        }
        return render(request, "effectiveness/results.html", {"data": data})
