"""Four reading pages on the models' own figures: Rank countries, What matters most, Compare programs, Deploy funding.

The first three show the same figures as Results by country (``results.country_places``, ``explore``). Deploy funding
shares one budget between the programmes (``funding``) over the people Market size counts (``sizing.market_of``).
They share one template and one script (``static/effectiveness/planner.js``), which draws the page named in its data.
"""

from __future__ import annotations

from django.contrib.auth.mixins import LoginRequiredMixin
from django.http import JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.views import View

from connect_labs.effectiveness import engine, explore, funding, sizing, sizing_hooks, sources, valuation
from connect_labs.effectiveness.scenario import EVERYWHERE, Scenario, number
from connect_labs.effectiveness.versions import ModelVersionMixin
from connect_labs.effectiveness.views import results
from connect_labs.labs.chrome import NOT_USED, page_chrome

CONTEXT_NOT_USED = method_decorator(page_chrome(labs_context=NOT_USED), name="dispatch")

#: GiveWell's bar is what a programme must clear; the second cut-off is twice that, for one with room to spare.
SECOND_CUTOFF = 2.0

#: Deploy funding's starting choices: $100M a year, up to half of a country's eligible people, $1M a country at least.
FUNDING_DEFAULTS = {"budget": 100e6, "share": 50.0, "min_country": 1e6}


def _common(request, page: str) -> dict:
    meta = explore.models()
    return {
        "page": page,
        "models": {k: {"key": k, "label": meta[k]["label"], "unit": meta[k]["unit"]} for k in engine.MODELS},
        "bar": valuation.bar(),
        "place": request.GET.get("place", ""),
        "model_version": "" if engine.describe()["live"] else engine.describe()["name"],
        "results_url": reverse("cea:results"),
    }


def _model(request) -> str:
    asked = request.GET.get("model")
    return asked if asked in engine.MODELS else results.DEFAULT_MODEL


def _page(request, active: str, title: str, lede: str, data: dict):
    return render(
        request, "effectiveness/planner.html", {"active": active, "title": title, "lede": lede, "data": data}
    )


#: How Rank countries names a source beside a country's figure: short, as a reader says it.
SOURCE_NAMES = {"igme": "UN", "gbd": "IHME", "givewell": "GiveWell"}


def _by_source(spread: list[dict] | None) -> dict:
    """``{"by_source": [{"short", "x", "year"}], "lowest"}`` from a row's ``source_spread``: a figure another release
    supersedes, or one shown beside only (``shown_only``), is left out; empty when nothing is left."""
    got = [
        {"short": SOURCE_NAMES.get(f["source"], f["short"]), "x": f["multiple"], "year": f.get("year")}
        for f in spread or []
        if f.get("multiple") is not None and not f.get("superseded") and not f.get("shown_only")
    ]
    return {"by_source": got, "lowest": min(g["x"] for g in got)} if got else {}


def region_places(model: str, params) -> list[dict]:
    """Every region of the countries a Rank countries link names (``iso``), best multiple first, under its baseline
    method: each row as a country row reads (``name``, ``x``, ``price``), with its result under every source beside
    it. Empty when the link names no country, so a page never sizes all of Africa by region at once."""
    iso = ",".join(w for w in (params.get("iso") or "").upper().replace(" ", "").split(",") if w)
    if not iso:
        return []
    asked = {"models": model, "grain": "territory", "iso": iso, "indicator": EVERYWHERE}
    asked.update(sources.from_params(params))
    sized = sizing.market_of(Scenario.from_params(asked))["models"]
    rows = sized[0]["rows"] if sized else []
    out = [
        {
            "iso3": r["iso3"],
            "key": r["key"],
            "name": r["name"] + ", " + r["country"],
            "x": r["multiple"],
            "price": r["cost_per_person"],
            **_by_source(r.get("source_spread")),
        }
        for r in rows
        if r.get("modelled") and r.get("multiple") is not None
    ]
    out.sort(key=lambda r: -r["x"])
    return out


def every_source(model: str) -> dict[str, dict]:
    """Each country's result under every published source Labs holds for it (``sizing_hooks.country_rows``), by ISO3:
    ``{"by_source": [{"short", "x"}], "lowest"}``, the lowest of them. A figure another release supersedes, or one
    shown beside only (``shown_only``), is left out. A country with one source has that one; with none, no entry.
    """
    out = {}
    for r in sizing_hooks.country_rows(model, {}):
        if got := _by_source(r.get("source_spread")):
            out[r["iso3"]] = got
    return out


@CONTEXT_NOT_USED
class RankView(LoginRequiredMixin, ModelVersionMixin, View):
    def get(self, request):
        model = _model(request)
        spread = every_source(model)
        places = [
            {**p, **spread.get(p["iso3"], {})} for p in results.country_places(model, sources.from_params(request.GET))
        ]
        regions = request.GET.get("grain") == "territory"
        data = {
            **_common(request, "rank"),
            "model": model,
            "cutoffs": [valuation.bar(), valuation.bar() * SECOND_CUTOFF],
            "typical": explore.run(model)["headline"],
            "places": places,
            "source": results.source_choice(request.GET),
            # Countries / Regions: by region, each region of the countries named (``iso``), the countries to pick from
            "grain": "territory" if regions else "country",
            "iso": [w for w in (request.GET.get("iso") or "").upper().split(",") if w],
            "regions": region_places(model, request.GET) if regions else [],
            "market_url": reverse("cea:market"),
        }
        return _page(request, "rank", "Rank countries", "Every country in order, for one programme.", data)


@CONTEXT_NOT_USED
class MattersView(LoginRequiredMixin, ModelVersionMixin, View):
    def get(self, request):
        model = _model(request)
        data = {
            **_common(request, "matters"),
            "model": model,
            "inputs": explore.inputs(model),
            "places": results.country_places(model),
            "run_url": reverse("cea:models_run"),
        }
        lede = "Each input moved to its low and high case, one at a time. The longest bars matter most."
        return _page(request, "matters", "What matters most", lede, data)


@CONTEXT_NOT_USED
class CompareProgramsView(LoginRequiredMixin, ModelVersionMixin, View):
    def get(self, request):
        keep = ("iso3", "name", "x", "price", "deaths_per_100k")
        data = {
            **_common(request, "compare"),
            "typical": {m: explore.run(m)["headline"] for m in engine.MODELS},
            "by_model": {m: [{k: p[k] for k in keep} for p in results.country_places(m)] for m in engine.MODELS},
            "market_api": reverse("cea:market_data"),
        }
        return _page(request, "compare", "Compare programs", "The programmes side by side in one country.", data)


@CONTEXT_NOT_USED
class FundingView(LoginRequiredMixin, ModelVersionMixin, View):
    def get(self, request):
        data = {
            **_common(request, "funding"),
            "api": reverse("cea:funding_data"),
            "defaults": {**FUNDING_DEFAULTS, "floor": valuation.bar()},
        }
        lede = "Enter a yearly budget. The best results are funded first, across programmes and countries."
        return _page(request, "funding", "Deploy funding", lede, data)


def funding_answer(params) -> dict:
    """The plan a Deploy funding link asks for. ``models`` (all of them when blank), ``budget`` (dollars a year),
    ``share`` (% of a country's eligible people that can be reached), ``floor`` (lowest multiple), ``min_country``
    (dollars), ``max_countries``, ``exclude`` (ISO3s)."""
    named = [m for m in (params.get("models") or "").split(",") if m in engine.MODELS] or list(engine.MODELS)
    share = min(number(params.get("share"), FUNDING_DEFAULTS["share"], positive=True), 100.0)
    budget = number(params.get("budget"), FUNDING_DEFAULTS["budget"], positive=True)
    most = number(params.get("max_countries"), positive=True)
    limits = funding.Limits(
        floor=number(params.get("floor"), valuation.bar()),
        min_country=number(params.get("min_country"), FUNDING_DEFAULTS["min_country"]),
        max_countries=max(1, int(most)) if most else None,
        exclude=frozenset(w for w in (params.get("exclude") or "").upper().split(",") if w),
    )
    asked = {"models": ",".join(named), "indicator": EVERYWHERE, **{f"{m}_reach": str(share) for m in named}}
    sized = sizing.market_of(Scenario.from_params(asked))["models"]
    return {
        **funding.plan(sized, budget, limits),
        "steps": funding.steps(sized, budget, limits),
        "nouns": {m["model"]: m["noun"] for m in sized},
    }


class FundingDataView(LoginRequiredMixin, ModelVersionMixin, View):
    def get(self, request):
        try:
            return JsonResponse(funding_answer(request.GET))
        except explore.ExploreError as exc:
            return JsonResponse({"error": exc.message}, status=400)
