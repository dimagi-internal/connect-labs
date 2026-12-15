"""Changes and feedback: each model's published version and whether Labs matches its live Sheet, then every point
raised on the models, what was decided and which version it is in (``effectiveness.feedback_log``).

``?model=<Model>`` and ``?done=<Done?>`` filter the list, by the values the log itself uses.
"""

from __future__ import annotations

from django.contrib.auth.mixins import LoginRequiredMixin
from django.shortcuts import render
from django.views import View

from connect_labs.effectiveness import describe, engine, explore, feedback_log, history, sheet_drift


def versions() -> list[dict]:
    """One row per model: its name, the version Labs runs, its live Sheet, and the last daily check of that Sheet."""
    meta = explore.models()
    last = sheet_drift.status() or {}
    drifted = set(last.get("drifted") or [])
    return [
        {
            "label": meta[m]["label"],
            "version": str(engine.spec(m).get("version") or "").lstrip("vV"),
            "sheet": meta[m]["sheet"],
            "checked": bool(last),
            "in_step": m not in drifted,
            "checked_at": (last.get("checked_at") or "")[:10],
        }
        for m in engine.MODELS
    ]


def input_changes() -> list[dict]:
    """Every release that changed an input, newest first, with each value in the model's own format."""
    meta = explore.models()
    out = []
    for m in engine.MODELS:
        for r in history.by_version(m):
            for c in r["changes"]:
                c["was"] = None if c["from"] is None else describe.fmt(c["from"], c["format"])
                c["now"] = describe.fmt(c["to"], c["format"])
            out.append({**r, "model": m, "model_label": meta[m]["label"]})
    return sorted(out, key=lambda r: r["date"], reverse=True)


def _choices(rows: list[dict], key: str) -> list[str]:
    seen = []
    for r in rows:
        if r[key] and r[key] not in seen:
            seen.append(r[key])
    return seen


class ChangesView(LoginRequiredMixin, View):
    def get(self, request):
        log = feedback_log.read()
        rows = log.get("rows", [])
        model, done = request.GET.get("model", ""), request.GET.get("done", "")
        shown = [r for r in rows if (not model or r["model"] == model) and (not done or r["done"] == done)]
        return render(
            request,
            "effectiveness/changes.html",
            {
                "versions": versions(),
                "input_changes": input_changes(),
                "log": log,
                "rows": shown,
                "total": len(rows),
                "models": _choices(rows, "model"),
                "statuses": _choices(rows, "done"),
                "model": model,
                "done": done,
            },
        )
