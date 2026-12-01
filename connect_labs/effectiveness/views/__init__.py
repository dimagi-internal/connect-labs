"""The effectiveness pages' views: CEA models, Implementations, Market size and the workspace."""

from connect_labs.effectiveness.views.groups import GroupBaselineView, GroupListView, GroupView
from connect_labs.effectiveness.views.implementation import (
    ImplementationDataView,
    ImplementationOppView,
    ImplementationView,
)
from connect_labs.effectiveness.views.investigations import InvestigationsView
from connect_labs.effectiveness.views.market import MarketPlanCsvView, MarketSizeDataView, MarketSizeView
from connect_labs.effectiveness.views.models import ModelExplorerView, ModelRunView
from connect_labs.effectiveness.views.scenarios import ScenarioDetailView, ScenarioListView
from connect_labs.effectiveness.views.versions import ScenarioFreezeView, VersionsView
from connect_labs.effectiveness.views.workspace import WorkspaceShapesView, WorkspaceView

__all__ = [
    "GroupBaselineView",
    "GroupListView",
    "GroupView",
    "ImplementationDataView",
    "ImplementationOppView",
    "ImplementationView",
    "InvestigationsView",
    "MarketPlanCsvView",
    "MarketSizeDataView",
    "MarketSizeView",
    "ModelExplorerView",
    "ModelRunView",
    "ScenarioDetailView",
    "ScenarioFreezeView",
    "ScenarioListView",
    "WorkspaceShapesView",
    "VersionsView",
    "WorkspaceView",
]
