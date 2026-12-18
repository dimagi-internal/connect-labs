"""The cost-effectiveness explorer's model view: run a Connect model, change its inputs, test sensitivity.

``ModelExplorerView`` draws the page; ``ModelRunView`` is the JSON the page calls on every change. Both are
thin: the arithmetic is ``engine`` and ``explore``, the same code the delivered ranking uses, so a number
here is a number there. The link is a scenario link (``explore.link_state`` / ``explore.link``: ``models``,
``i.<model>.<input>`` and the chosen inputs, baseline method and range keys), so a scenario opens here under its own
chosen inputs and any state of the explorer is a link someone can send.
"""

from __future__ import annotations

from django.contrib.auth.mixins import LoginRequiredMixin
from django.http import JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.views import View

from connect_labs.effectiveness import (
    choices,
    engine,
    evidence,
    explore,
    groups,
    investigations,
    ranges,
    scenario_bar,
    sheet_drift,
    valuation,
)
from connect_labs.effectiveness.versions import ModelVersionMixin
from connect_labs.effectiveness.views import results
from connect_labs.labs.chrome import NOT_USED, page_chrome

CONTEXT_NOT_USED = method_decorator(page_chrome(labs_context=NOT_USED), name="dispatch")
DEFAULT_MODEL = "chc"


def link(model: str, overrides: dict | None = None, calls: dict | None = None) -> str:
    """The Models page for ``model`` at ``overrides`` under ``calls`` (``explore.link_query``): every link to it
    (the opportunity page, the agent tool) is written here."""
    from urllib.parse import urlencode

    from django.urls import reverse

    return f"{reverse('cea:models')}?{urlencode(explore.link_query(model, overrides, calls))}"


def _request_state(request) -> tuple[str, dict, dict]:
    return explore.link_state(request.GET)


def _included(request) -> list[str] | None:
    """``?s=a,b`` switches sensitivity on for those inputs only; no ``s`` means the model's default set."""
    if "s" not in request.GET:
        return None
    return [k for k in request.GET["s"].split(",") if k]


def _floats(raw: str) -> list[float]:
    try:
        return [float(x) for x in raw.split(",") if x.strip()]
    except ValueError:
        raise explore.ExploreError("A grid's values are comma-separated numbers.") from None


@CONTEXT_NOT_USED
class ModelExplorerView(LoginRequiredMixin, ModelVersionMixin, View):
    def get(self, request):
        model, raw, calls = _request_state(request)
        error = None
        if model not in engine.MODELS:
            try:
                investigations.refuse_run(model)
                error = f"Unknown model {model!r}; showing {DEFAULT_MODEL}."
            except investigations.LinkedModelError as exc:
                error = exc.message
            model = DEFAULT_MODEL
        # each country under the link's data source, with its result under every source beside it
        places = results.with_sources(model, results.country_places(model, choices.baseline(calls)))
        try:
            overrides = explore.clean_overrides(model, raw)
            overrides = results.swap_source_inputs(model, overrides, places, request.GET.get("swap"))
            run = explore.run(model, overrides, calls)
        except explore.ExploreError as exc:
            overrides, error = {}, exc.message
            run = explore.run(model, None, calls)
        meta = explore.models()
        data = {
            "model": model,
            "models": {k: {**meta[k], "key": k} for k in engine.MODELS},
            "error": error,
            "inputs": explore.inputs(model, named=True),
            "blocks": groups.blocks(),
            "overrides": overrides,
            "run": run,
            # the published model at the same model and version, for "published" beside a changed figure
            "published": explore.run(model, None, explore.link_state({"models": model})[2])["headline"],
            "sensitivity": explore.sensitivity(model, overrides, _included(request), calls),
            "scenario_note": scenario_bar.NOTE,
            "scenarios": explore.scenarios(model),
            # each country under the link's data source, as Results by country and Rank countries show it
            "places": places,
            "source": results.source_choice(calls, model),
            "rank_url": reverse("cea:rank"),
            "bar": valuation.bar(),
            "spec": {
                "version": engine.spec(model).get("version"),
                **engine.source(),
                "drift": sheet_drift.drift_note(),
                "evidence_status": evidence.status(model),
            },
            "model_version": engine.describe(),
            "model_versions": engine.versions(),
            "run_url": request.path + "api/run/",
            # the chosen inputs the link sets (the run is under them), and the stated range rule at that range
            "choices": choices.describe(calls, [model]),
            # the link keys of those calls, which the page carries into every link it writes
            "chosen_params": choices.to_params(calls),
            "range": {
                **ranges.describe(choices.range_pct(calls), [model]),
                "factors": ranges.factors(choices.range_pct(calls), ranges.shape(model)),
            },
        }
        # Other organisations' published figures, listed beside Labs' models and never run (investigations.py).
        linked = investigations.linked_models()
        return render(request, "effectiveness/models.html", {"data": data, "linked": linked})


@CONTEXT_NOT_USED
class ModelRunView(LoginRequiredMixin, ModelVersionMixin, View):
    """``?model=chc&i_ors=0.4&s=ors,cost`` -> the run and its sensitivity over the inputs named in ``s``.

    ``&grid_x=cost&grid_xs=1.4,1.8&grid_y=ors&grid_ys=0.3,0.5`` adds a two-input grid.
    """

    def get(self, request):
        model, raw, calls = _request_state(request)
        try:
            investigations.refuse_run(model)
        except investigations.LinkedModelError as exc:
            return JsonResponse({"error": exc.message}, status=400)
        try:
            overrides = explore.clean_overrides(model, raw)
            out = {
                "run": explore.run(model, overrides, calls),
                "sensitivity": explore.sensitivity(model, overrides, _included(request), calls),
            }
            if request.GET.get("grid_x"):
                out["grid"] = explore.grid(
                    model,
                    request.GET["grid_x"],
                    _floats(request.GET.get("grid_xs", "")),
                    request.GET.get("grid_y", ""),
                    _floats(request.GET.get("grid_ys", "")),
                    overrides,
                    calls,
                )
        except explore.ExploreError as exc:
            return JsonResponse({"error": exc.message}, status=400)
        return JsonResponse(out)
