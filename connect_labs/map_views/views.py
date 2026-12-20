"""The map view page: `/labs/maps/<slug>/`, a saved layered map drawn read-only on the shared AreaPicker.

`?layers=a,b` chooses which layers start switched on (so a deck can link to one state);
`?present=1` (or `?print=1`) hides labs' chrome and the page's own text for a screenshot.
"""

from __future__ import annotations

from django.conf import settings
from django.contrib.auth.mixins import LoginRequiredMixin
from django.http import Http404
from django.views.generic import TemplateView

from connect_labs.labs.presentation import is_present_mode
from connect_labs.solicitations import service_areas
from connect_labs.solicitations.access import caller_for

from . import layers as layers_mod
from . import service
from .models import MapView

#: What the picker draws of each layer; the rest is the panel's.
_MAP_KEYS = ("id", "visible", "opacity", "line", "line_colour", "areas", "points")


class _SignedIn(LoginRequiredMixin):
    login_url = "/labs/login/"


def _print_mode(request) -> bool:
    return is_present_mode(request) or str(request.GET.get("print", "")).lower() in ("1", "true", "yes", "on")


class MapViewListView(_SignedIn, TemplateView):
    template_name = "map_views/list.html"

    def get_context_data(self, **kwargs):
        return super().get_context_data(views=service.visible_to(self.request.user), **kwargs)


class MapViewPage(_SignedIn, TemplateView):
    template_name = "map_views/map_view.html"

    def get_context_data(self, slug, **kwargs):
        try:
            view = service.get(self.request.user, slug)
        except MapView.DoesNotExist:
            raise Http404("No such map view")
        raw = self.request.GET.get("layers")
        shown = None if raw is None else {s.strip() for s in raw.split(",") if s.strip()}
        drawn = layers_mod.render(view, caller_for(self.request), self.request.user, shown_ids=shown)
        picker = {
            "id": "mapview",
            "script_id": "sap-config-mapview",
            "token": settings.MAPBOX_TOKEN or "",
            "initial": [],
            "limits": [],
            "level_labels": service_areas.level_labels(),
            "empty_text": "",
            "layers": [{k: layer.get(k) for k in _MAP_KEYS if layer.get(k) is not None} for layer in drawn["layers"]],
        }
        panel = [{k: v for k, v in layer.items() if k not in ("areas", "points")} for layer in drawn["layers"]]
        return super().get_context_data(
            view=view,
            panel=panel,
            withheld=drawn["withheld"],
            picker=picker,
            present_mode=_print_mode(self.request),
            may_edit=service.may_edit(self.request.user, view),
            **kwargs,
        )

    def render_to_response(self, context, **kwargs):
        response = super().render_to_response(context, **kwargs)
        # Internal layers are drawn per reader: never cache a reader's page for another.
        response["Cache-Control"] = "private, no-store"
        response["X-Robots-Tag"] = "noindex, nofollow"
        return response
