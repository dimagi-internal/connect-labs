from django.urls import path
from django.views.generic import RedirectView

from connect_labs.audit import setup_views, views

app_name = "audit"

urlpatterns = [
    # Experiment-based audit routes (ExperimentRecord implementation)
    path("", views.ExperimentAuditListView.as_view(), name="session_list"),
    path("create/", views.ExperimentAuditCreateView.as_view(), name="creation_wizard"),
    # session_detail redirects to bulk_assessment (single view removed)
    path("<int:pk>/", RedirectView.as_view(pattern_name="audit:bulk_assessment"), name="session_detail"),
    path("<int:pk>/bulk/", views.ExperimentBulkAssessmentView.as_view(), name="bulk_assessment"),
    # API endpoints
    path(
        "api/opportunity/<int:opp_id>/image-questions/",
        views.OpportunityImageTypesAPIView.as_view(),
        name="opportunity_image_questions",
    ),
    path(
        "api/opportunity/<int:opp_id>/field-questions/",
        views.OpportunityFieldQuestionsAPIView.as_view(),
        name="opportunity_field_questions",
    ),
    path(
        "api/opportunity/<int:opp_id>/deliver-unit-types/",
        views.OpportunityDeliverUnitTypesAPIView.as_view(),
        name="opportunity_deliver_unit_types",
    ),
    path(
        "api/opportunity/<int:opp_id>/sessions-summary/",
        views.OpportunityAuditSessionsSummaryAPIView.as_view(),
        name="opportunity_sessions_summary",
    ),
    path(
        "api/program/<int:program_id>/sessions-summary/",
        views.ProgramAuditSessionsSummaryAPIView.as_view(),
        name="program_sessions_summary",
    ),
    path(
        "api/scope-context/",
        views.AuditScopeContextAPIView.as_view(),
        name="scope_context",
    ),
    path(
        "api/opportunities/search/",
        views.ExperimentOpportunitySearchAPIView.as_view(),
        name="program_search",
    ),
    path("api/audit/create/", views.ExperimentAuditCreateAPIView.as_view(), name="create_session"),
    path("api/setups/", setup_views.setups_api, name="setups"),
    path("api/audit/create-async/", views.ExperimentAuditCreateAsyncAPIView.as_view(), name="create_session_async"),
    path("api/audit/preview/", views.ExperimentAuditPreviewAPIView.as_view(), name="preview_audit"),
    path("api/audit/progress/", views.ExperimentAuditProgressAPIView.as_view(), name="audit_progress"),
    # Async creation progress endpoints
    path(
        "api/audit/jobs/",
        views.AuditCreationJobsAPIView.as_view(),
        name="audit_jobs_list",
    ),
    path(
        "api/audit/jobs/<int:job_id>/retry/",
        views.AuditCreationJobRetryAPIView.as_view(),
        name="audit_job_retry",
    ),
    path(
        "api/audit/jobs/<int:job_id>/cancel/",
        views.AuditCreationJobCancelAPIView.as_view(),
        name="audit_job_cancel",
    ),
    path(
        "api/audit/task/<str:task_id>/status/",
        views.AuditCreationStatusAPIView.as_view(),
        name="audit_task_status",
    ),
    path(
        "api/audit/task/<str:task_id>/stream/",
        views.AuditCreationProgressStreamView.as_view(),
        name="audit_task_stream",
    ),
    path(
        "api/audit/task/<str:task_id>/cancel/",
        views.AuditCreationTaskCancelAPIView.as_view(),
        name="audit_task_cancel",
    ),
    # API endpoints for session interaction during auditing (bulk assessment)
    path(
        "api/<int:session_id>/save/",
        views.ExperimentSaveAuditView.as_view(),
        name="audit_save",
    ),
    path(
        "api/<int:session_id>/delete/",
        views.ExperimentAuditDeleteView.as_view(),
        name="audit_delete",
    ),
    path(
        "api/<int:session_id>/complete/",
        views.ExperimentAuditCompleteView.as_view(),
        name="audit_complete",
    ),
    path(
        "api/<int:session_id>/uncomplete/",
        views.ExperimentAuditUncompleteView.as_view(),
        name="audit_uncomplete",
    ),
    path(
        "api/<int:session_id>/apply-results/",
        views.ExperimentApplyAssessmentResultsView.as_view(),
        name="apply_assessment_results",
    ),
    path(
        "api/<int:session_id>/bulk-data/",
        views.ExperimentBulkAssessmentDataView.as_view(),
        name="bulk_assessment_data",
    ),
    path(
        "api/<int:session_id>/bulk-data/export/",
        views.ExperimentBulkAssessmentExportCSVView.as_view(),
        name="bulk_assessment_export_csv",
    ),
    path(
        "api/<int:session_id>/visit-clusters/<str:group_id>/export.csv",
        views.VisitClusterExportCSVView.as_view(),
        name="visit_cluster_export_csv",
    ),
    path(
        "image/<int:opp_id>/<str:blob_id>/",
        views.ExperimentAuditImageConnectView.as_view(),
        name="audit_image_connect",
    ),
    # Photo fetched from CommCare HQ with the reviewer's own HQ sign-in
    # (audits created with image_source "commcare_hq"). Under /audit/image/ so
    # the same redirect/telemetry exemptions as the Connect proxy apply.
    path(
        "image/hq/<int:opp_id>/<str:xform_id>/<path:name>/",
        views.ExperimentAuditImageHQView.as_view(),
        name="audit_image_hq",
    ),
    # Workflow integration endpoints
    path(
        "api/workflow/<int:workflow_run_id>/sessions/",
        views.WorkflowSessionsAPIView.as_view(),
        name="workflow_sessions",
    ),
    # AI Review endpoints
    # List available agents (no session required)
    path(
        "api/ai-agents/",
        views.AIAgentsListAPIView.as_view(),
        name="ai_agents_list",
    ),
    # Session-specific AI review (run agents on assessments)
    path(
        "api/<int:session_id>/ai-review/",
        views.AIReviewAPIView.as_view(),
        name="ai_review",
    ),
    # Visit detail from production
    path("visits/<int:visit_id>/", views.VisitDetailFromProductionView.as_view(), name="visit_detail_from_production"),
]
