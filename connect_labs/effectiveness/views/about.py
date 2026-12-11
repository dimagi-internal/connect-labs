"""Sources and Guide: the two reading pages under "About the numbers".

Sources is built from what Labs runs, never typed by hand: the death-rate source families Labs can choose between
(``sources.families``) and, model by model, every input with its value and the source its Sheet gives
(``explore.inputs``). Guide is ``effectiveness.guide``.
"""

from __future__ import annotations

from django.contrib.auth.mixins import LoginRequiredMixin
from django.shortcuts import render
from django.views import View

from connect_labs.effectiveness import describe, engine, explore, guide, sources


def _families() -> list[dict]:
    return [
        {"label": f["label"], "release": f["release"], "what": f["what"], "beside": bool(f.get("shown_only"))}
        for f in sources.families().values()
    ]


def _models() -> list[dict]:
    meta = explore.models()
    out = []
    for m in engine.MODELS:
        rows = [
            {
                "label": i["label"],
                "value": describe.fmt(i["value"], i.get("format")),
                "where": i.get("where") or "",
            }
            for i in explore.inputs(m)
        ]
        out.append({"label": meta[m]["label"], "sheet": meta[m]["sheet"], "inputs": rows})
    return out


class SourcesView(LoginRequiredMixin, View):
    def get(self, request):
        return render(request, "effectiveness/sources.html", {"families": _families(), "models": _models()})


class GuideView(LoginRequiredMixin, View):
    def get(self, request):
        return render(
            request,
            "effectiveness/guide.html",
            {"steps": guide.STEPS, "concepts": guide.CONCEPTS, "words": guide.WORDS},
        )
