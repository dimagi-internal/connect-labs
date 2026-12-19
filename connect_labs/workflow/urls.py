from django.urls import include, path

from connect_labs.labs.synthetic import manager_flow_views

from . import action_views, connect_links, public_run_views, public_share_views, supply_views, views, workflow_sources

app_name = "workflow"

urlpatterns = [
    # A worker's Tasks in Connect, through a Labs address a workflow page may open
    # (connect_links.py; protocol.ts WORKFLOW_NAVIGATE_PREFIXES).
    path("connect/worker-tasks/", connect_links.connect_worker_tasks, name="connect_worker_tasks"),
    path("connect/opportunity-page/", connect_links.connect_opportunity_page, name="connect_opportunity_page"),
    # Opportunity summary (all objects for current opportunity)
    path("summary/", views.OpportunitySummaryView.as_view(), name="summary"),
    # Pipeline list
    path("pipelines/", views.PipelineListView.as_view(), name="pipeline_list"),
    # Pipeline editor (standalone)
    path("pipeline/<int:definition_id>/edit/", views.PipelineEditView.as_view(), name="pipeline_edit"),
    # List all workflow definitions
    path("", views.WorkflowListView.as_view(), name="list"),
    # Create workflow from template
    path("create/", views.create_workflow_from_template_view, name="create_from_template"),
    # API endpoint - List available templates
    path("api/templates/", views.WorkflowTemplateListAPIView.as_view(), name="api_templates"),
    # Legacy: Create example workflow (redirects to create_from_template)
    path("create-example/", views.create_example_workflow, name="create_example"),
    # View workflow definition details (JSON view)
    path("<int:definition_id>/", views.WorkflowDefinitionView.as_view(), name="detail"),
    # Run/execute a workflow (main UI) - also handles edit mode via ?edit=true
    path("<int:definition_id>/run/", views.WorkflowRunView.as_view(), name="run"),
    # View specific workflow run
    path("run/<int:run_id>/", views.WorkflowRunDetailView.as_view(), name="run_detail"),
    # API endpoints - Workers
    path("api/workers/", views.get_workers_api, name="api_workers"),
    # Render-support: list FLWs for opportunities, enriched with audit/task history
    path("api/opportunity-flws/", views.OpportunityFLWListAPIView.as_view(), name="api_opportunity_flws"),
    # Framework: per-template OAuth dependency check (drives the "Authorize X"
    # gate in the workflow runner before any template-specific render fires).
    path("api/auth-status/", views.workflow_auth_status_api, name="api_auth_status"),
    # API endpoints - Workflow runs
    path("api/run/<int:run_id>/state/", views.update_state_api, name="api_update_state"),
    path(
        "api/run/<int:run_id>/reconcile-generation/", views.reconcile_generation_api, name="api_reconcile_generation"
    ),
    path("api/run/<int:run_id>/worker-result/", views.save_worker_result_api, name="api_save_worker_result"),
    # Single terminal-transition verb. Atomic: build snapshot via the template's
    # `build_snapshot` hook (or the snapshot_inputs fallback), then flip status to
    # completed in one LabsRecord write. See WORKFLOW_REFERENCE.md §"Saved-runs templates".
    path("api/run/<int:run_id>/complete/", views.complete_run_api, name="api_complete_run"),
    # Read-only snapshot inspection (debug/admin). Render code reads
    # `instance.snapshot` from props via the `useRunView` helper, not this URL.
    path("api/run/<int:run_id>/snapshot/", views.get_snapshot_api, name="api_get_snapshot"),
    # What completing the run WOULD store, built now and not persisted. A live run
    # renders from this so it shares one payload shape with a saved one.
    path("api/run/<int:run_id>/snapshot/preview/", views.preview_snapshot_api, name="api_preview_snapshot"),
    # Completed runs of a definition with a projection of each saved snapshot:
    # the series behind a dashboard's trend, one point per saved run.
    path("api/<int:definition_id>/runs/history/", views.run_history_api, name="api_run_history"),
    # Explicit run creation — replaces the implicit auto-create that fired on every
    # visit to /workflow/<def>/run/ with no run_id.
    path("api/<int:definition_id>/run/start/", views.start_run_api, name="api_start_run"),
    path("api/run/<int:run_id>/", views.get_run_api, name="api_get_run"),
    # Public links to a saved run (public_share_views.py), and the page behind one, which
    # needs no login (public_run_views.py).
    path("api/run/<int:run_id>/public-shares/", public_share_views.public_shares_api, name="api_public_shares"),
    path(
        "api/public-shares/<int:share_id>/end/", public_share_views.end_public_share_api, name="api_end_public_share"
    ),
    path("shared/<str:token>/", public_run_views.PublicRunView.as_view(), name="public_run"),
    # A workflow's declared actions (workflow/actions.py): preview, then run with the
    # preview's confirm token -- the same two steps as the MCP's workflow_run_action.
    path(
        "api/run/<int:run_id>/actions/<slug:key>/preview/",
        action_views.action_preview_api,
        name="api_action_preview",
    ),
    path("api/run/<int:run_id>/actions/<slug:key>/run/", action_views.action_run_api, name="api_action_run"),
    # A page's declared actions: the same two steps, within the page's scope (a page
    # has no run; actions.PageScope).
    path(
        "api/<int:definition_id>/page-actions/<slug:key>/preview/",
        action_views.page_action_preview_api,
        name="api_page_action_preview",
    ),
    path(
        "api/<int:definition_id>/page-actions/<slug:key>/run/",
        action_views.page_action_run_api,
        name="api_page_action_run",
    ),
    path(
        "api/actions/executions/<int:execution_id>/",
        action_views.action_execution_api,
        name="api_action_execution",
    ),
    # API endpoints - Chat history
    path("api/<int:definition_id>/chat/history/", views.get_chat_history_api, name="api_chat_history"),
    path("api/<int:definition_id>/chat/message/", views.add_chat_message_api, name="api_chat_message"),
    path("api/<int:definition_id>/chat/clear/", views.clear_chat_history_api, name="api_chat_clear"),
    # API endpoints - Render code
    path("api/<int:definition_id>/render-code/", views.save_render_code_api, name="api_save_render_code"),
    path(
        "api/<int:definition_id>/render-code/versions/",
        views.render_code_versions_api,
        name="api_render_code_versions",
    ),
    path(
        "api/<int:definition_id>/render-code/rollback/",
        views.rollback_render_code_api,
        name="api_render_code_rollback",
    ),
    path("api/<int:definition_id>/sync-template/", views.sync_template_render_code_api, name="api_sync_template"),
    # API endpoints - OCS integration
    path("api/ocs/status/", views.ocs_status_api, name="api_ocs_status"),
    path("api/ocs/bots/", views.ocs_bots_api, name="api_ocs_bots"),
    # API endpoints - Pipeline data
    path("api/<int:definition_id>/pipeline-data/", views.get_pipeline_data_api, name="api_pipeline_data"),
    path("api/<int:definition_id>/pipeline-rows/", views.pipeline_rows_api, name="api_pipeline_rows"),
    # One case's case states (semantic/case_states.py): whether a case panel offers
    # "Coach about this baby".
    path("api/<int:definition_id>/case-states/", views.case_states_api, name="api_case_states"),
    # actions.queryPipelineRows: filter/search/order/page one alias IN SQL -- the read
    # path for a `load: "on_demand"` source the run page does not stream.
    path("api/<int:definition_id>/pipeline-query/", views.pipeline_query_api, name="api_pipeline_query"),
    # Supply sources (supply_sources.py): the `supply` prop, and actions.querySupply.
    path("api/<int:definition_id>/supply-data/", supply_views.supply_data_api, name="api_supply_data"),
    path("api/<int:definition_id>/supply-query/", supply_views.supply_query_api, name="api_supply_query"),
    # Other workflows' runs, read as the viewer (workflow_sources.py): the `workflows` prop
    # and actions.queryWorkflow.
    path("api/<int:definition_id>/workflow-data/", workflow_sources.workflow_data_api, name="api_workflow_data"),
    path("api/<int:definition_id>/workflow-query/", workflow_sources.workflow_query_api, name="api_workflow_query"),
    # The same answer with the fetch's own progress in front of it. Progress used
    # to ride the bulk pipeline-data stream, so a page that opted out of the ~30 MB
    # payload lost the percentage too; this carries one without the other.
    path(
        "api/<int:definition_id>/pipeline-rows/stream/",
        views.PipelineRowsStreamView.as_view(),
        name="api_pipeline_rows_stream",
    ),
    path(
        "api/<int:definition_id>/semantic/",
        views.semantic_indicators_api,
        name="api_semantic_indicators",
    ),
    path(
        # NOT under /semantic/: the render's own guard (test_kmc_programme_metrics_action)
        # forbids that substring so the page can never fetch NUMBERS from the
        # semantic endpoint. Definitions carry no numbers.
        "api/<int:definition_id>/indicator-definitions/",
        views.semantic_explain_api,
        name="api_indicator_definitions",
    ),
    path(
        "api/<int:definition_id>/pipeline-data/stream/",
        views.PipelineDataStreamView.as_view(),
        name="api_pipeline_data_stream",
    ),
    path(
        "api/<int:definition_id>/pipeline-sources/add/", views.add_pipeline_source_api, name="api_add_pipeline_source"
    ),
    path(
        "api/<int:definition_id>/pipeline-sources/remove/",
        views.remove_pipeline_source_api,
        name="api_remove_pipeline_source",
    ),
    path("api/available-pipelines/", views.list_available_pipelines_api, name="api_available_pipelines"),
    # API endpoints - Pipeline editor
    path("api/pipeline/<int:definition_id>/", views.get_pipeline_definition_api, name="api_pipeline_definition"),
    path("api/pipeline/<int:definition_id>/schema/", views.update_pipeline_schema_api, name="api_pipeline_schema"),
    path("api/pipeline/<int:definition_id>/preview/", views.execute_pipeline_preview_api, name="api_pipeline_preview"),
    path("api/pipeline/<int:definition_id>/sql/", views.get_pipeline_sql_preview_api, name="api_pipeline_sql"),
    path(
        "api/pipeline/<int:definition_id>/chat/history/",
        views.get_pipeline_chat_history_api,
        name="api_pipeline_chat_history",
    ),
    path(
        "api/pipeline/<int:definition_id>/chat/clear/",
        views.clear_pipeline_chat_history_api,
        name="api_pipeline_chat_clear",
    ),
    # API endpoints - Workflow Sharing
    path("api/<int:definition_id>/share/", views.share_workflow_api, name="api_share"),
    path("api/<int:definition_id>/unshare/", views.unshare_workflow_api, name="api_unshare"),
    path("api/<int:definition_id>/copy/", views.copy_workflow_api, name="api_copy"),
    path("api/shared/", views.list_shared_workflows_api, name="api_list_shared"),
    # API endpoints - Pipeline Sharing
    path("api/pipeline/<int:definition_id>/share/", views.share_pipeline_api, name="api_pipeline_share"),
    path("api/pipeline/<int:definition_id>/unshare/", views.unshare_pipeline_api, name="api_pipeline_unshare"),
    path("api/pipeline/<int:definition_id>/copy/", views.copy_pipeline_api, name="api_pipeline_copy"),
    path("api/pipeline/shared/", views.list_shared_pipelines_api, name="api_pipeline_list_shared"),
    # API endpoints - Workflow management
    path("api/<int:definition_id>/delete/", views.delete_workflow_api, name="api_delete"),
    path("api/<int:definition_id>/rename/", views.rename_workflow_api, name="api_rename"),
    path(
        "api/<int:definition_id>/opportunity-ids/",
        views.UpdateOpportunityIdsView.as_view(),
        name="api_update_opportunity_ids",
    ),
    path("api/<int:definition_id>/agent/", views.UpdateAgentConfigView.as_view(), name="api_update_agent_config"),
    path(
        "api/<int:definition_id>/audit-batch-config/",
        views.UpdateAuditBatchConfigView.as_view(),
        name="api_update_audit_batch_config",
    ),
    # API endpoints - Pipeline management
    path("api/pipeline/<int:definition_id>/delete/", views.delete_pipeline_api, name="api_pipeline_delete"),
    # API endpoints - Workflow Jobs
    path("api/run/<int:run_id>/job/start/", views.start_job_api, name="api_start_job"),
    # Generic "run a workflow in default (no-UI) mode" — dispatches to the
    # template's run_default hook (idempotent where the hook makes it so).
    path("api/<int:definition_id>/run-default/", views.run_default_api, name="api_run_default"),
    # Schedule management (create/update, delete, enable/disable a recurring default-run).
    path("api/<int:definition_id>/schedule/", views.schedule_upsert_api, name="api_schedule_upsert"),
    path("api/schedule/<int:schedule_id>/delete/", views.schedule_delete_api, name="api_schedule_delete"),
    path("api/schedule/<int:schedule_id>/toggle/", views.schedule_toggle_api, name="api_schedule_toggle"),
    path("api/job/<str:task_id>/status/", views.JobStatusStreamView.as_view(), name="api_job_status"),
    # Poll-first JSON status (default transport; the SSE stream above is opt-in).
    path("api/job/<str:task_id>/status.json", views.JobStatusAPIView.as_view(), name="api_job_status_json"),
    path("api/job/<str:task_id>/cancel/", views.cancel_job_api, name="api_cancel_job"),
    path("api/run/<int:run_id>/delete/", views.delete_run_api, name="api_delete_run"),
    path("api/run/<int:run_id>/rename/", views.rename_run_api, name="api_rename_run"),
    path("api/open-tasks/", views.open_tasks_api, name="api_open_tasks"),
    # Every task per worker, across every run. open-tasks/ answers a narrower question
    # (does this worker have an OPEN one?) and cannot show history or a closed task's
    # verdict, which is what the KMC coaching dashboards need.
    path("api/worker-tasks/", views.worker_tasks_api, name="api_worker_tasks"),
    # The coaching bot's OWN status per worker, read from OCS participant data. Distinct
    # from worker-tasks/, which is the reviewer's side of the same conversation.
    path("api/chatbot-status/", views.chatbot_status_api, name="api_chatbot_status"),
    path("api/prev-categories/", views.prev_categories_api, name="api_prev_categories"),
    path("api/open-run-state/", views.open_run_state_api, name="api_open_run_state"),
    path("api/run-category-history/", views.run_category_history_api, name="api_run_category_history"),
    path(
        "api/flw-audit-report-history/",
        views.flw_audit_report_history_api,
        name="api_flw_audit_report_history",
    ),
    path(
        "api/flw-daily-indicator-history/",
        views.flw_daily_indicator_history_api,
        name="api_flw_daily_indicator_history",
    ),
    path(
        "api/flw-daily-summary-history/",
        views.flw_daily_summary_history_api,
        name="api_flw_daily_summary_history",
    ),
    # Image proxy and visit images API
    path("api/image/<int:opp_id>/<str:blob_id>/", views.WorkflowImageProxyView.as_view(), name="api_image_proxy"),
    path("api/<int:opp_id>/visit-images/", views.visit_images_api, name="api_visit_images"),
    # Flags scoped to a workflow run — implemented in connect_labs/flags
    path("api/run/<int:workflow_run_id>/flags/", include("connect_labs.flags.urls")),
    # Synthetic manager-flow demo helpers — create a pass-clean audit in one shot,
    # then attach a believable OCS coaching conversation onto a task.
    # See connect_labs/labs/synthetic/manager_flow_views.py.
    path(
        "api/run/<int:run_id>/manager-audit/",
        manager_flow_views.manager_audit_create_api,
        name="api_manager_audit",
    ),
    path(
        "api/run/<int:run_id>/manager-coaching/",
        manager_flow_views.manager_coaching_attach_api,
        name="api_manager_coaching",
    ),
]
