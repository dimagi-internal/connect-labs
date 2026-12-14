"""The Market size page and its API: the cost of reaching everyone in chosen places, and where it is worth it.

The choices are a ``Scenario`` (``effectiveness.scenario``) and the answer is ``effectiveness.sizing``. The page
draws it as a map (outlines from ``cea:workspace_shapes``) with the numbers beside it; it took in the Workspace page,
whose address now opens this one.
"""

from __future__ import annotations

import csv

from django.conf import settings
from django.http import HttpResponse, JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.views import View

from connect_labs.effectiveness import bycountry, delivery, explore, place_set, sizing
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
    """The page: choose places and models, change inputs, read the market on a map and in tables. The numbers come
    from the API below."""

    def get(self, request):
        scenario, loaded, error = scenario_or_default(request)
        data = {**page_data(request, scenario, loaded, error), "shapes_url": reverse("cea:workspace_shapes")}
        panel = agent_panel(request, "labs-cea://market", "cea_market_size", {"scenario": request.GET.get("scenario")})
        return render(
            request,
            "effectiveness/market.html",
            {"data": data, "mapbox_token": getattr(settings, "MAPBOX_TOKEN", "") or "", "canopy_panel": panel},
        )


class MarketSizeDataView(ScenarioPageGate, View):
    """``?models=chc,kc&indicator=u5mr&threshold=80&iso=NGA,NER&chc_reach=50&i.chc.cost=2`` -> each model's market,
    and the same answer one row per country with its footnotes (``by_country``)."""

    def get(self, request):
        try:
            payload = sizing.market_of(Scenario.from_params(request.GET))
        except explore.ExploreError as exc:
            return JsonResponse({"error": exc.message}, status=400)
        return JsonResponse({**payload, "by_country": bycountry.of_scenario(payload)})


class RegionsView(ScenarioPageGate, View):
    """``?iso=NGA`` -> the regions of a country a scenario may be narrowed to (``place_set.country_regions``): what the
    area picker offers once a country is chosen."""

    def get(self, request):
        iso = (request.GET.get("iso") or "").strip().upper()
        if len(iso) != 3 or not place_set.in_scope(iso):
            return JsonResponse({"error": "Name a country Labs covers by its ISO3 code, such as NGA."}, status=400)
        return JsonResponse({"iso3": iso, "regions": place_set.country_regions(iso)})


def write_csv(rows: list[list], filename: str) -> HttpResponse:
    """A spreadsheet of ``rows`` as a download."""
    response = HttpResponse(content_type="text/csv")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    csv.writer(response).writerows(rows)
    return response


def link_of(params: dict) -> str:
    return "&".join(f"{k}={v}" for k, v in params.items())


class MarketByCountryCsvView(ScenarioPageGate, View):
    """The scenario one row per country, a column group per programme, footnotes at the end: the table Market size and
    the Workspace show under "By country"."""

    def get(self, request):
        try:
            payload = sizing.market_of(Scenario.from_params(request.GET))
        except explore.ExploreError as exc:
            return HttpResponse(exc.message, status=400, content_type="text/plain")
        table = bycountry.of_scenario(payload)
        title = "By country: " + " + ".join(c["programme"] for c in table["columns"])
        name = "by-country-" + "-".join(m["model"] for m in payload["models"]) + ".csv"
        return write_csv(bycountry.csv_rows(table, title, link_of(payload["link"])), name)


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
                "baseline inputs (source, release)",
                "multiple under other published estimates",
                *delivery.csv_head(),
            ]
        )
        by_key = {r["key"]: r for r in m["rows"]}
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
                    *_baseline_cells(by_key.get(p["key"]) or {}),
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
                "",
                "",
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
        out.writerow(["inputs chosen", "; ".join(payload["choices"]["used"]) or "the models as published"])
        b = payload["choices"]["baseline"]
        out.writerow(
            [
                "baseline",
                b["label"],
                "method " + b["method"],
                "sources " + ",".join(b["sources"]),
                f"year {b['baseline_year']}" if b["baseline_year"] else "",
            ]
        )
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


def _baseline_cells(row: dict) -> list[str]:
    """A plan place's moved baseline inputs with their source and release, and its range under other published
    estimates (``sizing_hooks.spread_rows``)."""
    moved = "; ".join(
        f"{n['input']} {n['value']:.4g} ({n['release']})"
        for n in row.get("input_notes") or []
        if n.get("kind") == "source" and not n.get("derived")
    )
    b = row.get("source_bracket") or {}
    other = f"{b['low']:.1f}x to {b['high']:.1f}x" if b.get("low") is not None else ""
    return [moved, other]
