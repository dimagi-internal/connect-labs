"""``scenario-bar/?page=<tab>&<the page's link>`` -> what the scenario bar says (``effectiveness.scenario_bar``).

The tab strip (``tabs.html``) asks on load and again whenever a page rewrites its own link, so the bar follows the
person's changes without the page reloading.
"""

from __future__ import annotations

from django.contrib.auth.mixins import LoginRequiredMixin
from django.http import JsonResponse
from django.utils.decorators import method_decorator
from django.views import View

from connect_labs.effectiveness import scenario_bar
from connect_labs.labs.chrome import NOT_USED, page_chrome


@method_decorator(page_chrome(labs_context=NOT_USED), name="dispatch")
class ScenarioBarView(LoginRequiredMixin, View):
    def get(self, request):
        params = dict(request.GET.items())
        page = params.pop("page", "")
        return JsonResponse(scenario_bar.bar(params, page))
