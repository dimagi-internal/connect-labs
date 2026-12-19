"""Inputs and sources, and Guide: two reading pages.

Inputs and sources is built from what Labs runs, never typed by hand: a programme's inputs with each one's value,
source and history (``explore.inputs``), and the death-rate source families Labs can choose between
(``sources.families``). Guide is ``effectiveness.guide``.
"""

from __future__ import annotations

from django.contrib.auth.mixins import LoginRequiredMixin
from django.shortcuts import render
from django.views import View

from connect_labs.effectiveness import engine, explore, groups, guide, labs_inputs, provenance, sources
from connect_labs.effectiveness.versions import ModelVersionMixin
from connect_labs.effectiveness.views import results


def _families() -> list[dict]:
    return [
        {"label": f["label"], "release": f["release"], "what": f["what"], "beside": bool(f.get("shown_only"))}
        for f in sources.families().values()
    ]


def _page(model: str, place: str) -> dict:
    """One programme's inputs, with each country's own figures and their sources, for the page to list and filter."""
    meta = explore.models()
    return {
        "model": model,
        "models": {k: {"label": meta[k]["label"], "sheet": meta[k]["sheet"]} for k in engine.MODELS},
        "version": engine.spec(model).get("version"),
        "model_version": "" if engine.describe()["live"] else engine.describe()["name"],
        "inputs": explore.inputs(model),
        "blocks": groups.blocks(),
        "place": place,
        "places": [
            {k: p[k] for k in ("iso3", "name", "inputs", "input_sources")} for p in results.country_places(model)
        ],
    }


class SourcesView(LoginRequiredMixin, ModelVersionMixin, View):
    def get(self, request):
        model = request.GET.get("model")
        if model not in engine.MODELS:
            model = results.DEFAULT_MODEL
        data = _page(model, request.GET.get("place", ""))
        return render(
            request,
            "effectiveness/sources.html",
            {
                "families": _families(),
                "data": data,
                "newer_by": labs_inputs.NEWER_BY,
                "inputs_key": labs_inputs.KEY,
                # every selection rule and assumption Labs can apply to a value, with its version (``provenance``)
                "registry": provenance.describe(),
            },
        )


class GuideView(LoginRequiredMixin, View):
    def get(self, request):
        return render(
            request,
            "effectiveness/guide.html",
            {"steps": guide.STEPS, "concepts": guide.CONCEPTS, "words": guide.WORDS},
        )
