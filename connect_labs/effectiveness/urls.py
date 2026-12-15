"""The cost-effectiveness explorer, mounted at /labs/cea/.

One explorer, tabs on every page (``templates/effectiveness/tabs.html``):

* Health indicators: the baseline explorer, ``/labs/indicators/``.
* ``results/``: one programme's answer for one place, with the inputs it rests on. The landing page.
* ``models/``: run any Connect model, change its inputs, see its chain and its sensitivity
  (``effectiveness.explore``).
* ``rank/``, ``matters/``, ``compare/``, ``funding/``: every country in order for a programme, which inputs move
  its answer, the programmes side by side, and one budget shared between them (``views.planning``).
* ``implementation/``: what delivered opportunities achieved, priced at what they cost
  (``effectiveness.implementation``).
* ``market/``: what it would cost to reach everyone in chosen places, on a map, and where the models say it is worth
  it (``scenarios.market``).
* ``scenarios/``: save, list and delete scenarios (``effectiveness.saved``); ``?scenario=<id>`` opens one on a page.
* ``investigations/``: the investigation tracker, every intervention in tiers with its range
  (``effectiveness.investigations``). Public: readable without signing in.
* ``versions/``: live and draft model versions; ``?draft=<name>`` re-runs saved scenarios under both
  (``effectiveness.versions``).
* ``countries/<ISO3>/``: one country's input register under a scenario (``?scenario=<id>``, a scenario's link, or
  ``?group=<id>`` for each scenario of a group): every model input, where it came from and what Labs did to it
  (``effectiveness.register``).
* ``workspace/``: the old Workspace address; opens Market size, which took in its map. ``workspace/shapes/`` serves
  the map's outlines.
* ``scenario-bar/``: what the scenario bar above every model page says for that page's link
  (``effectiveness.scenario_bar``).
* ``changes/``: Changes and feedback, each model's published version and every point raised on the models, read live
  from the CEA Feedback log (``effectiveness.feedback_log``).
* ``sources/`` and ``guide/``: where every number comes from, built from what Labs runs, and how to read the pages
  (``views.about``, ``effectiveness.guide``).

The old addresses of these pages redirect here (see ``pulse/urls.py`` and ``labs/indicators/urls.py``).
"""

from django.urls import path
from django.views.generic import RedirectView

from connect_labs.effectiveness import views

app_name = "cea"

urlpatterns = [
    path("", RedirectView.as_view(pattern_name="cea:results", query_string=True, permanent=False), name="index"),
    path("models/", views.ModelExplorerView.as_view(), name="models"),
    path("models/api/run/", views.ModelRunView.as_view(), name="models_run"),
    path("results/", views.ResultsView.as_view(), name="results"),
    path("rank/", views.RankView.as_view(), name="rank"),
    path("matters/", views.MattersView.as_view(), name="matters"),
    path("compare/", views.CompareProgramsView.as_view(), name="compare"),
    path("funding/", views.FundingView.as_view(), name="funding"),
    path("funding/api/", views.FundingDataView.as_view(), name="funding_data"),
    path("implementation/", views.ImplementationView.as_view(), name="implementation"),
    path("implementation/api/view/", views.ImplementationDataView.as_view(), name="implementation_view"),
    path("implementation/opp/<int:opp_id>/", views.ImplementationOppView.as_view(), name="implementation_opp"),
    path("market/", views.MarketSizeView.as_view(), name="market"),
    path("market/api/", views.MarketSizeDataView.as_view(), name="market_data"),
    path("market/plan.csv", views.MarketPlanCsvView.as_view(), name="market_plan_csv"),
    path("market/regions/", views.RegionsView.as_view(), name="regions"),
    path("market/by-country.csv", views.MarketByCountryCsvView.as_view(), name="market_by_country_csv"),
    path("countries/<str:iso3>/", views.CountryView.as_view(), name="country"),
    path("workspace/", views.WorkspaceView.as_view(), name="workspace"),
    path("workspace/shapes/", views.WorkspaceShapesView.as_view(), name="workspace_shapes"),
    path("investigations/", views.InvestigationsView.as_view(), name="investigations"),
    path("groups/", views.GroupListView.as_view(), name="groups"),
    path("groups/<int:pk>/", views.GroupView.as_view(), name="group"),
    path("groups/<int:pk>/baseline/", views.GroupBaselineView.as_view(), name="group_baseline"),
    path("groups/<int:pk>/by-country/", views.GroupByCountryView.as_view(), name="group_by_country"),
    path("groups/<int:pk>/by-country.csv", views.GroupByCountryCsvView.as_view(), name="group_by_country_csv"),
    path("scenarios/", views.ScenarioListView.as_view(), name="scenarios"),
    path("scenarios/<int:pk>/", views.ScenarioDetailView.as_view(), name="scenario"),
    path("scenarios/<int:pk>/freeze/", views.ScenarioFreezeView.as_view(), name="scenario_freeze"),
    path("versions/", views.VersionsView.as_view(), name="versions"),
    path("scenario-bar/", views.ScenarioBarView.as_view(), name="scenario_bar"),
    path("changes/", views.ChangesView.as_view(), name="changes"),
    path("sources/", views.SourcesView.as_view(), name="sources"),
    path("guide/", views.GuideView.as_view(), name="guide"),
    # Malaria PMC was retired on 13 Nov 2026: a saved link lands on Market size.
    path("targeting/", RedirectView.as_view(pattern_name="cea:market", permanent=False)),
    path("targeting/pmc/", RedirectView.as_view(pattern_name="cea:market", permanent=False)),
]
