from django.urls import path

from connect_labs.microplans import partner_review_views, simple_views, views
from connect_labs.microplans.coverage import page as reached_page
from connect_labs.microplans.rooftop import views as rooftop_views

app_name = "microplans"

urlpatterns = [
    path("", views.MicroplansHubView.as_view(), name="hub"),
    # Simple Microplan: saved test plans made in the browser, outside any program
    # (a workspace program's own are under program/<id>/simple/ below).
    # Buildings reached: the share of a facility's buildings the recorded households got near, per cycle.
    path("buildings-reached/", reached_page.BuildingsReachedPage.as_view(), name="buildings_reached"),
    path("buildings-reached/load/", reached_page.BuildingsReachedLoad.as_view(), name="buildings_reached_load"),
    path(
        "buildings-reached/population/",
        reached_page.BuildingsReachedPopulation.as_view(),
        name="buildings_reached_population",
    ),
    path(
        "buildings-reached/commcare/",
        reached_page.BuildingsReachedCommCare.as_view(),
        name="buildings_reached_commcare",
    ),
    path(
        "buildings-reached/commcare/facilities/",
        reached_page.BuildingsReachedFacilities.as_view(),
        name="buildings_reached_facilities",
    ),
    path("buildings-reached/upload/", reached_page.BuildingsReachedUpload.as_view(), name="buildings_reached_upload"),
    path(
        "buildings-reached/template.csv",
        reached_page.BuildingsReachedTemplate.as_view(),
        name="buildings_reached_template",
    ),
    path("buildings-reached/run/", reached_page.BuildingsReachedRun.as_view(), name="buildings_reached_run"),
    # CHC RoofTop WA Picker: survey work areas picked from every round of one LLO.
    path("rooftop/", rooftop_views.RooftopPageView.as_view(), name="rooftop"),
    path("rooftop/start/", rooftop_views.RooftopStartView.as_view(), name="rooftop_start"),
    path("rooftop/upload/", rooftop_views.RooftopUploadView.as_view(), name="rooftop_upload"),
    path("rooftop/<str:task_id>/status/", rooftop_views.RooftopStatusView.as_view(), name="rooftop_status"),
    path("rooftop/<str:task_id>/result/", rooftop_views.RooftopResultView.as_view(), name="rooftop_result"),
    path("rooftop/<str:task_id>/export/", rooftop_views.RooftopExportView.as_view(), name="rooftop_export"),
    path("simple/", simple_views.SimpleMicroplanListView.as_view(), name="simple_list"),
    path("simple/<int:plan_id>/", simple_views.SimpleMicroplanEditorView.as_view(), name="simple_editor"),
    path("simple/<int:plan_id>/api/", simple_views.SimpleMicroplanAPIView.as_view(), name="simple_api"),
    path("simple/<int:plan_id>/delete/", simple_views.SimpleMicroplanDeleteView.as_view(), name="simple_delete"),
    path("<int:opp_id>/preview_frame/", views.PreviewFrameView.as_view(), name="preview_frame"),
    path("<int:opp_id>/preview_coverage/", views.PreviewCoverageView.as_view(), name="preview_coverage"),
    path("<int:opp_id>/preview_footprints/", views.PreviewFootprintsView.as_view(), name="preview_footprints"),
    path("<int:opp_id>/preview_area_stats/", views.PreviewAreaStatsView.as_view(), name="preview_area_stats"),
    # Poll a queued preview/generation task (frame / coverage / footprints).
    path("preview_status/<str:task_id>/", views.PreviewStatusView.as_view(), name="preview_status"),
    path(
        "<int:opp_id>/preview_service_delivery/",
        views.PreviewServiceDeliveryView.as_view(),
        name="preview_service_delivery",
    ),
    path(
        "<int:opp_id>/service_delivery_pipelines/",
        views.ServiceDeliveryPipelinesView.as_view(),
        name="service_delivery_pipelines",
    ),
    path("<int:opp_id>/derive_boundary/", views.DeriveBoundaryView.as_view(), name="derive_boundary"),
    path("<int:opp_id>/arm_comparability/", views.ArmComparabilityView.as_view(), name="arm_comparability"),
    # Surrounding-ward control finder: rank same-level neighbours of the selected
    # boundary by settlement-density distribution match (enqueue + poll).
    path(
        "<int:opp_id>/compare_surrounding/",
        views.CompareSurroundingView.as_view(),
        name="compare_surrounding",
    ),
    path(
        "compare_surrounding_status/<str:task_id>/",
        views.CompareSurroundingStatusView.as_view(),
        name="compare_surrounding_status",
    ),
    path("<int:opp_id>/boundaries/areas/", views.AdminAreasView.as_view(), name="admin_areas"),
    path("<int:opp_id>/boundaries/geometry/", views.AdminAreaGeometryView.as_view(), name="admin_area_geometry"),
    path(
        "<int:opp_id>/boundaries/population_by_name/",
        views.PopulationByNameView.as_view(),
        name="population_by_name",
    ),
    path("boundaries/countries/", views.CountriesView.as_view(), name="countries"),
    path("boundaries/viewport/", views.BoundaryViewportView.as_view(), name="boundary_viewport"),
    path("boundaries/levels/", views.BoundaryLevelsView.as_view(), name="boundary_levels"),
    path("boundaries/areas/", views.BoundaryAreasView.as_view(), name="boundary_areas"),
    path("boundaries/geometry/", views.BoundaryGeometryView.as_view(), name="boundary_geometry"),
    path("boundaries/places/", views.BoundaryPlacesView.as_view(), name="boundary_places"),
    path("boundaries/tree/", views.BoundaryTreeView.as_view(), name="boundary_tree"),
    path("boundaries/match/", views.BoundaryMatchView.as_view(), name="boundary_match"),
    # Program layer: a program owns a portfolio of candidate plans + plan groups.
    path("program/<int:program_id>/", views.ProgramWorkspaceView.as_view(), name="program_workspace"),
    path("program/<int:program_id>/plans.json", views.ProgramPlansAPIView.as_view(), name="program_plans"),
    # Workspace programs (labs.workspaces): the Program Managers' page -- linked
    # Connect programs and the teams they derive.
    path(
        "program/<int:program_id>/workspace/",
        views.ProgramWorkspaceSettingsView.as_view(),
        name="program_workspace_settings",
    ),
    path(
        "program/<int:program_id>/workspace/stop-testing/",
        views.ProgramWorkspaceStopTestingView.as_view(),
        name="program_workspace_stop_testing",
    ),
    # Simple Microplan in a workspace program: the same views as the global
    # simple/ routes, with the workspace's roles (team visibility, PM-only delete).
    path(
        "program/<int:program_id>/simple/", simple_views.SimpleMicroplanListView.as_view(), name="program_simple_list"
    ),
    path(
        "program/<int:program_id>/simple/<int:plan_id>/",
        simple_views.SimpleMicroplanEditorView.as_view(),
        name="program_simple_editor",
    ),
    path(
        "program/<int:program_id>/simple/<int:plan_id>/api/",
        simple_views.SimpleMicroplanAPIView.as_view(),
        name="program_simple_api",
    ),
    path(
        "program/<int:program_id>/simple/<int:plan_id>/delete/",
        simple_views.SimpleMicroplanDeleteView.as_view(),
        name="program_simple_delete",
    ),
    path("program/<int:program_id>/compare/", views.ProgramComparePageView.as_view(), name="program_compare_page"),
    # Plan-quality metric glossary — definitions of every column shown on the
    # compare page. Program-scope-agnostic; one page covers the whole vocabulary.
    path("glossary/", views.MetricGlossaryView.as_view(), name="metric_glossary"),
    path(
        "program/<int:program_id>/plan/compare/",
        views.ProgramComparePlansView.as_view(),
        name="program_plan_compare",
    ),
    path("program/<int:program_id>/new/", views.ProgramSetupView.as_view(), name="program_create_plan_page"),
    path(
        "program/<int:program_id>/plan/create/",
        views.ProgramCreatePlanView.as_view(),
        name="program_create_plan",
    ),
    # Bulk-create: paste a ward list, resolve against admin_boundaries,
    # preview matched + unresolved rows, confirm, then materialize one plan per ward
    # in one server call.
    path(
        "program/<int:program_id>/bulk_create/",
        views.ProgramBulkCreatePlanPageView.as_view(),
        name="program_bulk_create_page",
    ),
    path(
        "program/<int:program_id>/plan/bulk_create/",
        views.ProgramBulkCreatePlansView.as_view(),
        name="program_bulk_create",
    ),
    # Poll a queued bulk-create batch (incremental per-ward results).
    path(
        "bulk_create_status/<str:task_id>/",
        views.ProgramBulkCreateStatusView.as_view(),
        name="bulk_create_status",
    ),
    path("program/<int:program_id>/plan/<int:plan_id>/", views.ProgramPlanView.as_view(), name="program_plan"),
    path(
        "program/<int:program_id>/plan/<int:plan_id>/edit/",
        views.ProgramPlanEditView.as_view(),
        name="program_plan_edit",
    ),
    path(
        "program/<int:program_id>/plan/<int:plan_id>/area_targets/",
        views.ProgramPlanAreaTargetsView.as_view(),
        name="program_plan_area_targets",
    ),
    path(
        "program/<int:program_id>/plan/<int:plan_id>/work_areas.csv",
        views.ProgramPlanCSVView.as_view(),
        name="program_plan_csv",
    ),
    path(
        "program/<int:program_id>/plan/<int:plan_id>/footprints/",
        views.ProgramPlanFootprintsView.as_view(),
        name="program_plan_footprints",
    ),
    path(
        "program/<int:program_id>/plan/<int:plan_id>/footprints/refresh/",
        views.ProgramPlanFootprintsRefreshView.as_view(),
        name="program_plan_footprints_refresh",
    ),
    path(
        "program/<int:program_id>/plan/<int:plan_id>/transition/",
        views.ProgramPlanTransitionView.as_view(),
        name="program_plan_transition",
    ),
    path(
        "program/<int:program_id>/plan/<int:plan_id>/regroup/",
        views.ProgramPlanRegroupView.as_view(),
        name="program_plan_regroup",
    ),
    # Follow-up survey study: create/regenerate (Celery), and the two downloads -- the
    # firm's blinded list and the owner's key.
    path(
        "program/<int:program_id>/followup/generate/",
        views.ProgramFollowupGenerateView.as_view(),
        name="program_followup_generate",
    ),
    path(
        "program/<int:program_id>/plan/<int:plan_id>/followup/monitor/",
        views.ProgramFollowupMonitorView.as_view(),
        name="program_followup_monitor",
    ),
    # The final dataset and its codebook.
    path(
        "program/<int:program_id>/plan/<int:plan_id>/followup/final/<str:which>.csv",
        views.ProgramFollowupFinalDownloadView.as_view(),
        name="program_followup_final_download",
    ),
    # Fieldwork actions on a follow-up study (issue, assign, draw and assign back checks).
    path(
        "program/<int:program_id>/plan/<int:plan_id>/followup/action/<str:step>/",
        views.ProgramFollowupActionView.as_view(),
        name="program_followup_action",
    ),
    # The same content as JSON, for the followup_monitor workflow page.
    path(
        "program/<int:program_id>/plan/<int:plan_id>/followup/monitor/data/",
        views.ProgramFollowupMonitorDataView.as_view(),
        name="program_followup_monitor_data",
    ),
    # A recurring study's monthly batch / back-check draw: the blinded list and the Connect import.
    path(
        "program/<int:program_id>/plan/<int:plan_id>/followup/<str:kind>/<int:number>/<str:which>.csv",
        views.ProgramFollowupBatchDownloadView.as_view(),
        name="program_followup_batch_download",
    ),
    path(
        "program/<int:program_id>/plan/<int:plan_id>/followup/<str:which>.csv",
        views.ProgramFollowupDownloadView.as_view(),
        name="program_followup_download",
    ),
    path(
        "program/<int:program_id>/plan/<int:plan_id>/regenerate/",
        views.ProgramPlanRegenerateView.as_view(),
        name="program_plan_regenerate",
    ),
    path(
        "program/<int:program_id>/plan/<int:plan_id>/reassign/",
        views.ProgramPlanReassignView.as_view(),
        name="program_plan_reassign",
    ),
    path(
        "program/<int:program_id>/plan/<int:plan_id>/delete/",
        views.ProgramPlanDeleteView.as_view(),
        name="program_plan_delete",
    ),
    path(
        "program/<int:program_id>/group/<int:group_id>/delete/",
        views.ProgramGroupDeleteView.as_view(),
        name="program_group_delete",
    ),
    path(
        "program/<int:program_id>/plan/<int:plan_id>/review/",
        views.ProgramReviewView.as_view(),
        name="program_review",
    ),
    # The partner's review of a plan: its private link (no login), the planner's preview of
    # it, and the plan page's "Partner review" and "Can this be walked?" panels.
    path("r/<str:token>/", partner_review_views.PlanReviewLinkPage.as_view(), name="plan_review_link"),
    path(
        "program/<int:program_id>/plan/<int:plan_id>/partner-preview/",
        partner_review_views.PlanReviewPreview.as_view(),
        name="program_plan_partner_preview",
    ),
    path(
        "program/<int:program_id>/plan/<int:plan_id>/partner-review/",
        partner_review_views.PlanPartnerReviewView.as_view(),
        name="program_plan_partner_review",
    ),
    path(
        "program/<int:program_id>/plan/<int:plan_id>/feasibility/",
        partner_review_views.PlanFeasibilityView.as_view(),
        name="program_plan_feasibility",
    ),
    path(
        "program/<int:program_id>/groups/create/",
        views.ProgramGroupsAPIView.as_view(),
        name="program_group_create",
    ),
    path(
        "program/<int:program_id>/group/<int:group_id>/",
        views.ProgramGroupUpdateView.as_view(),
        name="program_group_update",
    ),
    path(
        "program/<int:program_id>/group/<int:group_id>/share/",
        views.ProgramGroupShareView.as_view(),
        name="program_group_share",
    ),
    path(
        "program/<int:program_id>/group/<int:group_id>/manage/",
        views.ProgramGroupPageView.as_view(),
        name="program_group_page",
    ),
    path(
        "program/<int:program_id>/group/<int:group_id>/map/",
        views.ProgramGroupMapView.as_view(),
        name="program_group_map",
    ),
    path(
        "program/<int:program_id>/group/<int:group_id>/generate/",
        views.ProgramGroupGenerateView.as_view(),
        name="program_group_generate",
    ),
    # Map-based "Add wards from map": full-page boundary-picker surface + its
    # bulk create-into-study endpoint (one boundary-only plan per selected boundary).
    path(
        "program/<int:program_id>/group/<int:group_id>/add-from-map/",
        views.ProgramGroupAddFromMapView.as_view(),
        name="program_group_add_from_map",
    ),
    path(
        "program/<int:program_id>/group/<int:group_id>/bulk_create_from_boundaries/",
        views.ProgramGroupBulkCreateFromBoundariesView.as_view(),
        name="program_group_bulk_create_from_boundaries",
    ),
]
