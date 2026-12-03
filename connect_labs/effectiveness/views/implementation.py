"""The Implementations pages: every delivered opportunity valued with the models, and one opportunity in full.

Total cost and people reached come from Pulse; the arithmetic is ``effectiveness.implementation`` and the models.
"""

from __future__ import annotations

from django.contrib.auth.mixins import LoginRequiredMixin
from django.shortcuts import render
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.views import View

from connect_labs.labs.chrome import NOT_USED, page_chrome

CONTEXT_NOT_USED = method_decorator(page_chrome(labs_context=NOT_USED), name="dispatch")


def _scenario(request):
    """The scenario an Implementations link describes, as Market size and the Workspace read one (``?scenario=<id>``
    opens a saved one, any other key changes it), every programme unless it names some; and the link's keys with the
    saved scenario's under them, for the page's own view (``pageview.view_from``). ``(scenario, loaded, error,
    params)``; a link that cannot be run is the models as published and says why (``error``)."""
    from connect_labs.effectiveness import implementation
    from connect_labs.effectiveness.views.scenario_page import scenario_or_default

    scenario, loaded, error = scenario_or_default(request, default_models=",".join(implementation.models()["models"]))
    params = {**scenario.to_params(), **dict(request.GET.items())}
    return scenario, loaded, error, params


@CONTEXT_NOT_USED
class ImplementationOppView(LoginRequiredMixin, View):
    """One opportunity's cost-effectiveness, end to end (``implementation.opportunity_detail``), under the same
    settings as the Implementations page that opened it (its link). ``?format=json`` returns the same structure."""

    def get(self, request, opp_id):
        from django.http import Http404, JsonResponse

        from connect_labs.effectiveness import implementation

        scenario, _loaded, error, params = _scenario(request)
        detail = implementation.opportunity_detail(opp_id, scenario, params)
        if detail is None:
            raise Http404("No such opportunity")
        detail["error"] = error
        if request.GET.get("format") == "json":
            return JsonResponse(detail, json_dumps_params={"default": str})
        return render(request, "effectiveness/implementation_opp.html", {"d": detail})


@CONTEXT_NOT_USED
class ImplementationDataView(LoginRequiredMixin, View):
    """The Implementations page's view as JSON (``implementation.view``): the scenario and the page's own view keys in
    the query string, the ranked, re-priced, filtered and rolled-up rows back."""

    def get(self, request):
        from django.http import JsonResponse

        from connect_labs.effectiveness import implementation

        scenario, _loaded, error, params = _scenario(request)
        if error:
            return JsonResponse({"error": error}, status=400)
        return JsonResponse(implementation.view(scenario, params))


@CONTEXT_NOT_USED
class ImplementationView(LoginRequiredMixin, View):
    """Every opportunity ranked against Connect's cost-effectiveness models, under a scenario set with the same
    controls as Market size and the Workspace. ``?format=json`` and ``?format=csv`` return the rows the page draws
    (the view under the same link)."""

    CSV_COLS = [
        "rank",
        "id",
        "name",
        "org_slug",
        "service_name",
        "model_label",
        "status_text",
        "country_name",
        "country_basis",
        "lat",
        "lon",
        "total_usd",
        "fixed_usd",
        "reached",
        "reach_basis",
        "works_per_person",
        "cost_per_person",
        "model_cost_per_person",
        "model_x",
        "x",
        "clears_bar",
        "deaths_averted",
        "cost_per_death",
        "active",
        "end_date",
    ]

    def get(self, request):
        import csv

        from django.conf import settings
        from django.http import HttpResponse, JsonResponse

        from connect_labs.effectiveness import implementation

        scenario, loaded, error, params = _scenario(request)
        data = implementation.cached_ranking(scenario)
        shown = implementation.view(scenario, params, data)
        fmt = request.GET.get("format")
        if fmt == "json":
            return JsonResponse({**data, **shown})
        if fmt == "csv":
            response = HttpResponse(content_type="text/csv")
            response["Content-Disposition"] = 'attachment; filename="connect-cea-ranking.csv"'
            writer = csv.writer(response)
            writer.writerow(self.CSV_COLS)
            for r in shown["rows"]:
                writer.writerow(["" if r.get(c) is None else r.get(c) for c in self.CSV_COLS])
            return response
        # The page draws a view the server worked out and asks for a new one when anything changes; the base
        # ranking's rows are not sent twice.
        page = {k: v for k, v in data.items() if k != "rows"}
        page["countries"] = sorted({r["country_name"] for r in data["rows"]})
        page["view"] = shown
        page.update(scenario_data(request, scenario, loaded, error, data))
        return render(
            request,
            "effectiveness/implementation.html",
            {"data": data, "page": page, "mapbox_token": getattr(settings, "MAPBOX_TOKEN", "") or ""},
        )


def scenario_data(request, scenario, loaded, error, data) -> dict:
    """What the shared scenario controls need (``scenario_page.page_data``, as on Market size and the Workspace) for
    Implementations (``describe.IMPLEMENTATION``: its rail and description leave out what a delivery does not use),
    with where its view and its opportunities' pages are."""
    from connect_labs.effectiveness import describe
    from connect_labs.effectiveness.views.scenario_page import page_data

    out = page_data(request, scenario, loaded, error, page=describe.IMPLEMENTATION)
    out["bar"] = data["bar_x"]
    out["api_url"] = reverse("cea:implementation_view")
    # an opportunity's page, with 0 standing in for its id
    out["opp_url"] = reverse("cea:implementation_opp", args=[0])
    # the models' metadata: the ranking's (price, unit) and the scenario controls' (inputs, noun) together
    out["models"] = {k: {**out["models"].get(k, {}), **v} for k, v in data["models"].items()}
    return out
