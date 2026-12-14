"""The map outlines Market size draws, and the old Workspace address (now Market size, which took in its map)."""

from __future__ import annotations

from django.http import JsonResponse
from django.shortcuts import redirect
from django.urls import reverse
from django.views import View

from connect_labs.effectiveness import shapes
from connect_labs.effectiveness.views.scenario_page import ScenarioPageGate


class WorkspaceView(View):
    """The old Workspace address: it opens Market size, which now has the map. The Workspace started at the territory
    grain, so a link that names neither a grain nor a saved scenario keeps that start."""

    def get(self, request):
        params = request.GET.copy()
        if "grain" not in params and "scenario" not in params:
            params["grain"] = "territory"
        return redirect(reverse("cea:market") + "?" + params.urlencode())


class WorkspaceShapesView(ScenarioPageGate, View):
    """Outlines of the countries or, with ``?grain=territory``, of their states and provinces: the same for every
    scenario."""

    def get(self, request):
        grain = "territory" if request.GET.get("grain") == "territory" else "country"
        return JsonResponse(shapes.outlines(grain), json_dumps_params={"separators": (",", ":")})
