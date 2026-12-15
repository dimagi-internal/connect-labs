"""The effectiveness pages' views: CEA models, Implementations, Market size and the workspace."""

from connect_labs.effectiveness.views.about import GuideView, SourcesView
from connect_labs.effectiveness.views.changes import ChangesView
from connect_labs.effectiveness.views.countries import CountryView
from connect_labs.effectiveness.views.groups import (
    GroupBaselineView,
    GroupByCountryCsvView,
    GroupByCountryView,
    GroupListView,
    GroupView,
)
from connect_labs.effectiveness.views.implementation import (
    ImplementationDataView,
    ImplementationOppView,
    ImplementationView,
)
from connect_labs.effectiveness.views.investigations import InvestigationsView
from connect_labs.effectiveness.views.market import (
    MarketByCountryCsvView,
    MarketPlanCsvView,
    MarketSizeDataView,
    MarketSizeView,
    RegionsView,
)
from connect_labs.effectiveness.views.models import ModelExplorerView, ModelRunView
from connect_labs.effectiveness.views.planning import (
    CompareProgramsView,
    FundingDataView,
    FundingView,
    MattersView,
    RankView,
)
from connect_labs.effectiveness.views.results import ResultsView
from connect_labs.effectiveness.views.scenario_bar import ScenarioBarView
from connect_labs.effectiveness.views.scenarios import ScenarioDetailView, ScenarioListView
from connect_labs.effectiveness.views.versions import ScenarioFreezeView, VersionsView
from connect_labs.effectiveness.views.workspace import WorkspaceShapesView, WorkspaceView

__all__ = [
    "ChangesView",
    "CompareProgramsView",
    "CountryView",
    "FundingDataView",
    "FundingView",
    "GroupBaselineView",
    "GroupByCountryCsvView",
    "GroupByCountryView",
    "GroupListView",
    "GroupView",
    "GuideView",
    "ImplementationDataView",
    "ImplementationOppView",
    "ImplementationView",
    "InvestigationsView",
    "MarketByCountryCsvView",
    "MarketPlanCsvView",
    "MarketSizeDataView",
    "MarketSizeView",
    "MattersView",
    "ModelExplorerView",
    "ModelRunView",
    "RankView",
    "ResultsView",
    "RegionsView",
    "ScenarioBarView",
    "ScenarioDetailView",
    "ScenarioFreezeView",
    "ScenarioListView",
    "SourcesView",
    "WorkspaceShapesView",
    "VersionsView",
    "WorkspaceView",
]
