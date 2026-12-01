"""The Market size page and its API: the cost of reaching everyone in chosen places, and where it is worth it.

The choices are a ``Scenario`` (``effectiveness.scenario``) and the answer is ``effectiveness.sizing``; the page
and the workspace page draw the same payload.
"""

from __future__ import annotations

import csv

from django.http import HttpResponse, JsonResponse
from django.shortcuts import render
from django.utils.decorators import method_decorator
from django.views import View

from connect_labs.effectiveness import delivery, explore, sizing
from connect_labs.effectiveness.scenario import Scenario
from connect_labs.effectiveness.views.scenario_page import (
    ScenarioPageGate,
    agent_panel,
    page_data,
    scenario_or_default,
)
from connect_labs.labs.chrome import NOT_USED, page_chrome

CONTEXT_NOT_USED = method_decorator(page_chrome(labs_context=NOT_USED), name="dispatch")


def _band(row: dict, what: str, digits: int) -> list:
    """A result's stated range (``ranges``) as two cells."""
    b = (row.get("range") or {}).get(what)
    return [round(b["low"], digits), round(b["high"], digits)] if b else ["", ""]


@CONTEXT_NOT_USED
class MarketSizeView(ScenarioPageGate, View):
    """The page: choose places and models, change inputs, read the market. The numbers come from the API below."""

    def get(self, request):
        scenario, loaded, error = scenario_or_default(request)
        panel = agent_panel(request, "labs-cea://market", "cea_market_size", {"scenario": request.GET.get("scenario")})
        return render(
            request,
            "effectiveness/market.html",
            {"data": page_data(request, scenario, loaded, error), "canopy_panel": panel},
        )


class MarketSizeDataView(ScenarioPageGate, View):
    """``?models=chc,kc&indicator=u5mr&threshold=80&iso=NGA,NER&chc_reach=50&i.chc.cost=2`` -> each model's market."""

    def get(self, request):
        try:
            return JsonResponse(sizing.market_of(Scenario.from_params(request.GET)))
        except explore.ExploreError as exc:
            return JsonResponse({"error": exc.message}, status=400)


class MarketPlanCsvView(ScenarioPageGate, View):
    """The plan as a spreadsheet: ``?models=kc&target=1000000&grain=territory...`` -> one row per place, then the
    totals."""

    def get(self, request):
        try:
            scenario = Scenario.from_params(request.GET)
            payload = sizing.market_of(scenario)
        except explore.ExploreError as exc:
            return HttpResponse(exc.message, status=400, content_type="text/plain")
        planned = [m for m in payload["models"] if m.get("plan")]
        if not planned:
            return HttpResponse(
                "Give a target (target=<people>) or a budget (budget=<dollars a year>) to get a plan.",
                status=400,
                content_type="text/plain",
            )
        m, plan = planned[0], planned[0]["plan"]
        response = HttpResponse(content_type="text/csv")
        response["Content-Disposition"] = (
            f'attachment; filename="plan-{m["model"]}-'
            + (f'usd{int(plan["budget"]["usd"])}' if plan.get("budget") else f'{int(plan["target"])}')
            + '.csv"'
        )
        out = csv.writer(response)
        out.writerow(
            [
                "rank",
                "place",
                "country",
                f"{m['noun']} reached",
                "share of its cases",
                "cost a year (USD)",
                "deaths averted a year",
                "multiple of benchmark",
                "baseline risk",
                "multiple range low",
                "multiple range high",
                "deaths averted range low",
                "deaths averted range high",
                *delivery.csv_head(),
            ]
        )
        for i, p in enumerate(plan["places"], 1):
            out.writerow(
                [
                    i,
                    p["name"],
                    p["country"],
                    round(p["reached"]),
                    round(p["share_of_cases"] or 0, 3),
                    round(p["cost"]),
                    round(p["deaths_averted"], 1),
                    round(p["multiple"], 2),
                    round(p["risk"], 4) if p["risk"] is not None else "",
                    *_band(p, "multiple", 2),
                    *_band(p, "deaths_averted", 1),
                    *delivery.csv_cells(p.get("delivery")),
                ]
            )
        t = plan["totals"]
        out.writerow([])
        out.writerow(
            [
                "total",
                f"{t['places']} places",
                f"{t['countries']} countries",
                round(t["people"]),
                "",
                round(t["cost"]),
                round(t["deaths_averted"], 1),
                round(t["multiple"], 2) if t["multiple"] else "",
                "",
                *_band(t, "multiple", 2),
                *_band(t, "deaths_averted", 1),
                *delivery.csv_cells(plan.get("delivery")),
            ]
        )
        out.writerow(
            [
                "cost per death averted (USD)",
                round(t["cost_per_death"]) if t["cost_per_death"] else "",
                "range",
                *_band(t, "cost_per_death", 0),
            ]
        )
        out.writerow(["range rule", payload["range"]["rule"], *payload["range"]["why"].values()])
        out.writerow(["stances", "; ".join(payload["stances"]["used"]) or "the models as published"])
        out.writerow(["target", round(plan["target"]), "shortfall", round(plan["shortfall"])])
        if plan.get("budget"):
            b = plan["budget"]
            out.writerow(
                ["budget a year (USD)", round(b["usd"]), "spent", round(b["spent"]), "stopped by", b["binds"]]
            )
        out.writerow([])
        out.writerow(["scenario link", "&".join(f"{k}={v}" for k, v in payload["link"].items())])
        out.writerow(
            [
                "note",
                "Modelled, not measured. Kangaroo Care's baseline risk is scaled to local newborn mortality by Labs "
                "when place_risk is on.",
            ]
        )
        out.writerow(
            [
                "workforce",
                f"{delivery.NOTE} Source: {delivery.source()['sheet_title'].strip()}, tab "
                f"{delivery.source()['tab']} (snapshot {delivery.source()['snapshot_taken'][:10]}).",
            ]
        )
        return response
