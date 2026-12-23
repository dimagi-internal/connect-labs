"""
URL routing for Labs Explorer
"""

from django.urls import include, path

from connect_labs.labs.analytics_views import AnalyticsDashboardView, UmamiSSOView

from . import (
    access_cache_views,
    ai_calls_views,
    canopy_report_views,
    canopy_views,
    claude_key_views,
    personalid_messaging_views,
    registry_views,
    usage_views,
    views,
)

app_name = "labs_admin"

urlpatterns = [
    # Admin Landing Page
    path("", views.AdminIndexView.as_view(), name="index"),
    # Usage analytics (self-hosted Umami surfaced behind labs OAuth)
    path("analytics/", AnalyticsDashboardView.as_view(), name="analytics_dashboard"),
    path("analytics/umami/", UmamiSSOView.as_view(), name="umami_sso"),
    # Usage by organisation / programme / opportunity / user, from the audit trail
    path("usage/", usage_views.UsageView.as_view(), name="usage"),
    path("usage/<str:kind>/<str:key>/", usage_views.UsageView.as_view(), name="usage_scope"),
    # Labs Record
    path("records/", views.RecordListView.as_view(), name="list"),
    path("records/<int:pk>/edit/", views.RecordEditView.as_view(), name="edit"),
    path("records/download/", views.DownloadRecordsView.as_view(), name="download"),
    path("records/upload/", views.UploadRecordsView.as_view(), name="upload"),
    path("records/delete/", views.DeleteRecordsView.as_view(), name="delete"),
    # Opportunity Tracker
    path("opportunity-tracker/", views.OpportunityTrackerView.as_view(), name="opportunity_tracker"),
    # Visit Inspector
    path("visit-inspector/", views.VisitInspectorView.as_view(), name="visit_inspector"),
    path("visit-inspector/stream/", views.VisitInspectorStreamView.as_view(), name="visit_inspector_stream"),
    path("visit-inspector/query/", views.VisitInspectorQueryView.as_view(), name="visit_inspector_query"),
    path("visit-inspector/view/<int:visit_id>/", views.VisitViewView.as_view(), name="view_visit"),
    path("visit-inspector/download/<int:visit_id>/", views.DownloadVisitView.as_view(), name="download_visit"),
    # Cache Manager
    path("cache/", views.CacheManagerView.as_view(), name="cache_manager"),
    path("cache/delete/", views.CacheDeleteView.as_view(), name="cache_delete"),
    path("cache/stats/", views.CacheStatsAPIView.as_view(), name="cache_stats"),
    # Access cache: make labs ask Connect again what one person may access
    path("access-cache/", access_cache_views.AccessCacheView.as_view(), name="access_cache"),
    # Task Manager
    path("tasks/", views.TaskManagerView.as_view(), name="task_manager"),
    path("tasks/kill/", views.TaskKillView.as_view(), name="task_kill"),
    path("tasks/status/<str:task_id>/", views.TaskStatusAPIView.as_view(), name="task_status"),
    # App Downloader
    path("app-downloader/", views.AppDownloaderView.as_view(), name="app_downloader"),
    path("app-downloader/download/<int:opp_id>/<str:app_type>/", views.DownloadAppView.as_view(), name="download_app"),
    path("app-downloader/bulk-download/", views.BulkDownloadAppsView.as_view(), name="bulk_download_apps"),
    # Semantic Registries
    path("semantic-registries/", registry_views.SemanticRegistryListView.as_view(), name="semantic_registries"),
    path(
        "semantic-registries/<int:registry_id>/",
        registry_views.SemanticRegistryDetailView.as_view(),
        name="semantic_registry_detail",
    ),
    path(
        "semantic-registries/<int:registry_id>/delete/",
        registry_views.SemanticRegistryDeleteView.as_view(),
        name="semantic_registry_delete",
    ),
    # Scheduled Workflows
    path("canopy-agents/", canopy_views.CanopyAgentsView.as_view(), name="canopy_agents"),
    # What labs tells canopy about which of its areas are used: status, what canopy holds, send now
    path("canopy-reports/", canopy_report_views.CanopyReportsView.as_view(), name="canopy_reports"),
    path("canopy-reports/held/", canopy_report_views.HeldView.as_view(), name="canopy_reports_held"),
    path("canopy-reports/preview/", canopy_report_views.PreviewView.as_view(), name="canopy_reports_preview"),
    path("canopy-reports/last/", canopy_report_views.LastRunView.as_view(), name="canopy_reports_last"),
    # PersonalID messaging: the client id and secret connect-id issued labs
    path(
        "personalid-messaging/",
        personalid_messaging_views.PersonalIDMessagingView.as_view(),
        name="personalid_messaging",
    ),
    # The Claude API key every AI feature uses
    path("ai-calls/", ai_calls_views.AICallsView.as_view(), name="ai_calls"),
    path("claude-key/", claude_key_views.ClaudeKeyView.as_view(), name="claude_key"),
    path("schedules/", views.ScheduleListView.as_view(), name="schedules"),
    path("schedules/<int:schedule_id>/toggle/", views.ScheduleToggleView.as_view(), name="schedule_toggle"),
    path("schedules/<int:schedule_id>/delete/", views.ScheduleDeleteView.as_view(), name="schedule_delete"),
    # Admin Boundaries
    path("boundaries/", include("connect_labs.labs.admin_boundaries.urls")),
]
