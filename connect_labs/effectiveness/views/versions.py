"""Model versions over HTTP: the page that lists live and the drafts, and compares saved scenarios under a draft;
and freezing a saved scenario as submitted to a funder.

``GET versions/`` lists the versions. ``?draft=<name>`` re-runs the viewer's own saved scenarios (``&group=<id>``: a
group's) under live and under the draft, and shows what the draft changes in the specs and which headline numbers move
and by how much: what is read before a draft is promoted (by vendoring its ref as live; see ``effectiveness_vendor``).
``?format=json`` is the same answer for an agent. ``POST scenarios/<id>/freeze/`` (``{note, link}``) freezes a
scenario, ``DELETE`` unfreezes it. The rules are ``effectiveness.versions`` and ``effectiveness.frozen``.
"""

from __future__ import annotations

from django.http import JsonResponse
from django.shortcuts import render
from django.utils.decorators import method_decorator
from django.views import View

from connect_labs.effectiveness import engine, frozen, saved, scenario_groups, versions
from connect_labs.effectiveness.views.groups import _body, _fail, show
from connect_labs.effectiveness.views.scenario_page import ScenarioPageGate
from connect_labs.labs.chrome import NOT_USED, page_chrome

CONTEXT_NOT_USED = method_decorator(page_chrome(labs_context=NOT_USED), name="dispatch")


def records_for(user, group: str | None):
    """The saved scenarios to compare: a group's that the viewer may see, else the viewer's own."""
    if group:
        return scenario_groups.members(user, scenario_groups.get(user, int(group)))
    if not saved.signed_in(user):
        return []
    return list(saved.SavedScenario.objects.filter(owner=user).order_by("name"))


def laid_out(data: dict) -> list[dict]:
    """Each scenario's moves as text a person reads, headline results first."""
    out = []
    for s in data["scenarios"]:
        out.append(
            {
                **s,
                "shown": [
                    {
                        **m,
                        "live_text": show(m["unit"], m["live"]),
                        "draft_text": show(m["unit"], m["draft"]),
                        "change_text": "" if m["change_pct"] is None else f"{m['change_pct']:+.1f}%",
                    }
                    for m in s["moves"]
                ],
            }
        )
    return out


@CONTEXT_NOT_USED
class VersionsView(ScenarioPageGate, View):
    def get(self, request):
        draft = request.GET.get("draft") or ""
        group = request.GET.get("group") or None
        as_json = request.GET.get("format") == "json"
        data, error = None, None
        if draft:
            try:
                data = versions.compare_scenarios(records_for(request.user, group), draft)
            except engine.UnknownVersion as exc:
                error = exc.message
            except saved.SavedError as exc:
                error = exc.message
            except ValueError:
                error = "A group is given by its number."
        if as_json:
            if error:
                return JsonResponse({"error": error}, status=400)
            return JsonResponse({"versions": versions.listing(), **({"compare": data} if data else {})})
        return render(
            request,
            "effectiveness/versions.html",
            {
                "versions": versions.listing(),
                "draft": draft,
                "group": group,
                "data": data,
                "rows": laid_out(data) if data else [],
                "error": error,
            },
        )


class ScenarioFreezeView(ScenarioPageGate, View):
    def post(self, request, pk):
        try:
            body = _body(request)
            record = frozen.freeze(request.user, pk, note=body.get("note", ""), link=body.get("link", ""))
        except saved.SavedError as exc:
            return _fail(exc)
        return JsonResponse(saved.as_dict(record, request.user))

    def delete(self, request, pk):
        try:
            record = frozen.unfreeze(request.user, pk)
        except saved.SavedError as exc:
            return _fail(exc)
        return JsonResponse(saved.as_dict(record, request.user))
