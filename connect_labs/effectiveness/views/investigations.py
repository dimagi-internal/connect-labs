"""The CEA investigation tracker page: what we are investigating, in tiers, with each model's range.

Public, like the marketplace's calls for partners (``solicitations.views.PublicSolicitationListView``): there is
no ``LoginRequiredMixin``, so anyone with the link can read it, and the labs session middleware leaves an
anonymous request alone. What a public reader sees is only what the registry says is public (the intervention,
our status, the external link, the published figure, Labs' live range). Owners' names show to signed-in
people only, and links into the other CEA pages (which need a login) say so.
"""

from __future__ import annotations

from django.shortcuts import render
from django.utils.decorators import method_decorator
from django.views import View

from connect_labs.effectiveness import investigations
from connect_labs.labs.chrome import NOT_USED, page_chrome


@method_decorator(page_chrome(labs_context=NOT_USED), name="dispatch")
class InvestigationsView(View):
    def get(self, request):
        signed_in = bool(getattr(request, "user", None) and request.user.is_authenticated)
        data = investigations.tracker(public=not signed_in)
        return render(request, "effectiveness/investigations.html", {"data": data, "signed_in": signed_in})
