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

from connect_labs.effectiveness import (
    choices,
    engine,
    explore,
    groups,
    place_risk,
    result,
    sizing_hooks,
    sources,
    valuation,
)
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


#: How a page names a source beside a place's figure: short, as a reader says it.
SOURCE_NAMES = {"igme": "UN", "gbd": "IHME", "givewell": "GiveWell"}


def by_source(spread: list[dict] | None) -> dict:
    """``{"by_source": [{"short", "x", "year"}], "lowest"}`` from a row's ``source_spread``: a figure another release
    supersedes, or one shown beside only (``shown_only``), is left out; empty when nothing is left."""
    got = [
        {"short": SOURCE_NAMES.get(f["source"], f["short"]), "x": f["multiple"], "year": f.get("year")}
        for f in spread or []
        if f.get("multiple") is not None and not f.get("superseded") and not f.get("shown_only")
    ]
    return {"by_source": got, "lowest": min(g["x"] for g in got)} if got else {}


def every_source(model: str) -> dict[str, dict]:
    """Each country's result under every published source Labs holds for it (``sizing_hooks.country_rows``), by ISO3:
    ``{"by_source": [{"short", "x", "year"}], "lowest"}``, the lowest of them. A figure another release supersedes, or
    one shown beside only (``shown_only``), is left out. A country with one source has that one; with none, no entry.
    Every page that shows a country's figure shows these beside it, so no one reads one source's figure alone.
    """
    out = {}
    for r in sizing_hooks.country_rows(model, {}):
        if got := by_source(r.get("source_spread")):
            out[r["iso3"]] = got
    return out


#: The sources disagree enough to check before quoting when the lowest is more than this share below the highest (or
#: when one clears the bar and another does not). The pages' script (``EffUI.sourceFacts``) uses the same rule.
DISAGREE = 0.2


def source_summary(got: dict | None, bar: float) -> dict | None:
    """One country's ``by_source`` (``every_source``) as a page says it under its figure: ``text`` ("UN 2024 12.0x ·
    IHME 2023 13.0x · Lowest 12.0x", made-up figures), ``warn`` (why to check before quoting, or ""), ``lowest`` and
    ``ihme`` (whether an IHME figure is among them, which stays inside Dimagi). None when Labs holds no published
    figure."""
    each = (got or {}).get("by_source") or []
    if not each:
        return None
    lo, hi = min(s["x"] for s in each), max(s["x"] for s in each)
    text = " · ".join(f"{s['short']}{' ' + str(s['year']) if s.get('year') else ''} {s['x']:.1f}x" for s in each)
    text += f" · Lowest {lo:.1f}x" if len(each) > 1 else " (no other published estimate)"
    below = 1 - lo / hi if hi > 0 else 0
    if lo < bar <= hi:
        warn = f"The sources disagree on whether it clears the {bar:.1f}x bar. Check before quoting."
    elif below > DISAGREE:
        warn = f"The lowest is {round(below * 100)}% below the highest. Check before quoting."
    else:
        warn = ""
    return {"text": text, "warn": warn, "lowest": lo, "ihme": any(s["short"] == "IHME" for s in each)}


def with_sources(model: str, places: list[dict]) -> list[dict]:
    """``places`` (``country_places``) with each country's result under every source beside it (``every_source``)."""
    spread = every_source(model)
    return [{**p, **spread.get(p["iso3"], {})} for p in places]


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
            # each country under the data source the link picks, with its result under every source beside it
            "places": with_sources(model, country_places(model, sources.from_params(request.GET))),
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
