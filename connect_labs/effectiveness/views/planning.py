"""Four reading pages on the models' own figures: Rank countries, What matters most, Compare programs, Deploy funding.

The first three show the same figures as Results by country (``results.country_places``, ``explore``). Deploy funding
shares one budget between the programmes (``funding``) over the people Market size counts (``sizing.market_of``).
They share one template and one script (``static/effectiveness/planner.js``), which draws the page named in its data.
"""

from __future__ import annotations

import logging

from django.conf import settings
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db import DatabaseError
from django.http import JsonResponse
from django.middleware.csrf import get_token
from django.shortcuts import render
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.views import View

from connect_labs.effectiveness import engine, explore, funding, market, people, result, sizing, sources, valuation
from connect_labs.effectiveness.scenario import EVERYWHERE, Scenario, number
from connect_labs.effectiveness.versions import ModelVersionMixin
from connect_labs.effectiveness.views import results
from connect_labs.labs.chrome import NOT_USED, page_chrome

logger = logging.getLogger(__name__)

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


def _page(request, active: str, title: str, lede: str, data: dict, **extra):
    return render(
        request,
        "effectiveness/planner.html",
        {"active": active, "title": title, "lede": lede, "data": data, **extra},
    )


#: Which of ``people.counts_sources()``'s sentences says where a model's count of people comes from.
COUNT_WORDS = {"chc": "people", "mbw": "births", "kc": "lbw"}


def people_counts(model: str, isos: list[str]) -> dict[str, dict]:
    """Each named country's whole eligible population for the model (``market.UNITS``: children under 5, births, or
    low-birthweight births), by ISO3: Market size's count at 100% reach, before any share reached is assumed.
    ``isos`` are the countries ranked, named so a country outside Africa (a scenario's default) is counted too.
    ``partial`` when some of the country's regions have no count, so the figure is a floor. Empty when the counts
    cannot be read: the ranking still shows, its people column n/a."""
    if not isos:
        return {}
    asked = {"models": model, "indicator": EVERYWHERE, "iso": ",".join(sorted(set(isos)))}
    question, everywhere = people.question_for(Scenario.from_params(asked))
    try:
        found = people.people_by_place(question, "country", everywhere=everywhere)
    except DatabaseError:
        logger.exception("Rank countries: no people counts for %s", model)
        return {}
    return {
        p["iso3"]: {"people": p["units"], "people_partial": p["partial"]}
        for p in people.for_model(found, model).values()
        if p["units"] is not None
    }


def count_basis(model: str) -> dict:
    """What the people column counts for the model, and where the count comes from, in Market size's words."""
    said = people.counts_sources()
    return {"noun": market.UNITS[model].noun, "short": said["short"], "how": said[COUNT_WORDS[model]]}


def per_counted_person(model: str) -> float:
    """What turns Market size's price (``market.UNITS``: a person a year) into the price a country row quotes
    (``result.OUTPUTS``: the person the model counts once, a child per campaign for CHC). 1 for KC and MBW; for CHC
    one over the campaigns a year. Neither price depends on the place, so one ratio, at the model's own inputs, holds
    for every region."""
    o = engine.run(model)
    return result.OUTPUTS[model](o)[1] / market.UNITS[model].annual_cost(o)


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
    # the price in the country rows' unit, so "Cost for" means the same at either grain
    per = per_counted_person(model)
    out = [
        {
            "iso3": r["iso3"],
            "key": r["key"],
            "name": r["name"] + ", " + r["country"],
            "x": r["multiple"],
            "price": r["cost_per_person"] * per,
            # the region's whole eligible population (100%, before any share reached)
            "people": r.get("units_all"),
            "people_partial": bool(r.get("partial")),
            **results.by_source(r.get("source_spread")),
        }
        for r in rows
        if r.get("modelled") and r.get("multiple") is not None
    ]
    out.sort(key=lambda r: -r["x"])
    return out


@CONTEXT_NOT_USED
class RankView(LoginRequiredMixin, ModelVersionMixin, View):
    def get(self, request):
        model = _model(request)
        places = results.with_sources(model, results.country_places(model, sources.from_params(request.GET)))
        regions = request.GET.get("grain") == "territory"
        if not regions:
            counts = people_counts(model, [p["iso3"] for p in places])
            places = [{**p, **counts.get(p["iso3"], {"people": None, "people_partial": False})} for p in places]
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
            # Save and open scenarios here: the same saved scenarios Market size keeps (``effectiveness.saved``)
            "scenarios_url": reverse("cea:scenarios"),
            "csrf": get_token(request),
            # the map above the list: the outlines Market size draws (countries, or states and provinces)
            "shapes_url": reverse("cea:workspace_shapes"),
            # the people column: what it counts and where the count comes from
            "counts": count_basis(model),
        }
        token = getattr(settings, "MAPBOX_TOKEN", "") or ""
        lede = "Every country in order, for one programme."
        return _page(request, "rank", "Rank countries", lede, data, mapbox_token=token)


@CONTEXT_NOT_USED
class MattersView(LoginRequiredMixin, ModelVersionMixin, View):
    def get(self, request):
        model = _model(request)
        data = {
            **_common(request, "matters"),
            "model": model,
            "inputs": explore.inputs(model),
            # each country's inputs under the data source the link picks, its result under every source beside it
            "places": results.with_sources(model, results.country_places(model, sources.from_params(request.GET))),
            "source": results.source_choice(request.GET),
            "run_url": reverse("cea:models_run"),
        }
        lede = "Each input moved to its low and high case, one at a time. The longest bars matter most."
        return _page(request, "matters", "What matters most", lede, data)


@CONTEXT_NOT_USED
class CompareProgramsView(LoginRequiredMixin, ModelVersionMixin, View):
    def get(self, request):
        keep = ("iso3", "name", "x", "price", "deaths_per_100k", "by_source", "lowest")
        base = sources.from_params(request.GET)
        data = {
            **_common(request, "compare"),
            "typical": {m: explore.run(m)["headline"] for m in engine.MODELS},
            # each programme at each country under the data source the link picks, with every source's result beside
            "by_model": {
                m: [
                    {k: p[k] for k in keep if k in p} for p in results.with_sources(m, results.country_places(m, base))
                ]
                for m in engine.MODELS
            },
            "source": results.source_choice(request.GET),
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
            "source": results.source_choice(request.GET),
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
    asked.update(sources.from_params(params))  # the data source the link picks
    sized = sizing.market_of(Scenario.from_params(asked))["models"]
    # each country's result under every source, by programme, for the plan's rows to show beside its own
    spread = {m: results.every_source(m) for m in named}
    return {
        "by_source": spread,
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
