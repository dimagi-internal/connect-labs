"""Tool handlers for the labs MCP server.

Each submodule registers its tools with the @register decorator at import time.
Importing this package triggers all registration.
"""

from connect_labs.connect_web import mcp_tools as _connect_web_tools  # noqa: E402,F401  -- connect_web_* (worker app)
from connect_labs.hqdata import mcp_semantic_tools as _hq_semantic_tools  # noqa: E402,F401  -- commcare_registry_*
from connect_labs.hqdata import mcp_tools as _hq_tools  # noqa: E402,F401  -- registers commcare_* (CommCare projects)
from connect_labs.hqdata import mcp_workflow_tools as _hq_workflow_tools  # noqa: E402,F401  -- commcare_workflow_*
from connect_labs.map_views import mcp_tools as _map_view_tools  # noqa: E402,F401  -- map_view_set/get/list
from connect_labs.messaging import mcp_tools as _messaging_tools  # noqa: E402,F401  -- messaging_* (labs Messaging)
from connect_labs.ops import mcp_tools as _ops_tools  # noqa: E402,F401  -- ops_* (Labs Admin diagnosis reads)
from connect_labs.workers import mcp_tools as _worker_tools  # noqa: E402,F401  -- worker_get, worker_sync

from . import apps  # noqa: F401
from . import benchmarks  # noqa: F401  -- registers benchmarks_cohort_*
from . import cea  # noqa: F401  -- registers cea_model_run (the cost-effectiveness explorer, for an agent)
from . import communications  # noqa: F401  -- communications_* (drafts only; a person sends in labs)
from . import costs_ledger  # noqa: F401  -- costs_ledger_* and costs_reconstructed_invoices (pulse.ledger)
from . import coverage_check  # noqa: F401  -- registers microplans_coverage_check (buildings reached)
from . import data_loads  # noqa: F401  -- data_loads_list, data_load_run (labs/data_loads/registry.py)
from . import funds  # noqa: F401
from . import geography  # noqa: F401  -- registers org_service_areas_* and geography_link_*
from . import indicators  # noqa: F401  -- registers the indicators_* tools
from . import jobs  # noqa: F401  -- registers job_status, job_cancel (mcp/jobs.py)
from . import labs_context  # noqa: F401
from . import labsdata  # noqa: F401  -- registers data_* (and the explorer_* names scout-queries uses)
from . import marketplace  # noqa: F401  -- registers marketplace_* (orgs_get, rounds_list, round_responses)
from . import microplans  # noqa: F401  -- list/work_areas/delete_plan/delete_group/transition_plan
from . import microplans_create  # noqa: F401  -- registers microplans_bulk_create_plans/_status/coverage_param_schema
from . import microplans_review  # noqa: F401  -- registers microplans_review_link*/_links, microplans_feasibility*
from . import microplans_study  # noqa: F401  -- registers microplans_study_ensure, microplans_study_reset_round
from . import page_context  # noqa: F401  -- registers page_context (a page, for its agent panel)
from . import personal_pages  # noqa: F401  -- personal_page_* (a page one person owns and shares)
from . import pipelines  # noqa: F401
from . import program_admin_demo  # noqa: F401  -- registers program_admin_demo_seed
from . import review_batch  # noqa: F401  -- registers marketplace_reviews_write (a round's AI reviews)
from . import reviews  # noqa: F401
from . import sample_ids  # noqa: F401
from . import scope_config  # noqa: F401  -- registers labs_config_*
from . import semantic  # noqa: F401
from . import solicitations  # noqa: F401
from . import supply_chain  # noqa: F401  -- registers supply_* from the operation registry
from . import synthetic  # noqa: F401  -- registers synthetic_*, incl. synthetic_env_{list,get,ensure}
from . import synthetic_tasks  # noqa: F401  -- registers task_create_synthetic
from . import targeting  # noqa: F401  -- targeting_* (graded areas per programme, with history)
from . import templates  # noqa: F401
from . import workflow_create_run  # noqa: F401  -- registers workflow_create_run
from . import workflow_edit  # noqa: F401  -- workflow_edit_* (an agent's edit, confirmed in chat)
from . import workflow_history  # noqa: F401  -- workflow_*history / _preview_as_of / _ensure_visit_cache
from . import workflow_resume_dual_track_run  # noqa: F401  -- registers workflow_resume_dual_track_run
from . import workflow_run  # noqa: F401  -- workflow_run_*, _indicator_explain, _action_status
from . import workflow_run_default  # noqa: F401  -- registers workflow_run_default
from . import workflow_snapshots  # noqa: F401  -- registers workflow_save_snapshot
from . import workflow_template_sync  # noqa: F401
from . import workflow_templates_data  # noqa: F401  -- template workflows: draft/publish/rollback/follow
from . import workflows  # noqa: F401
from . import (  # noqa: F401  -- registers microplans_followup_create, _status, _simulate_visits, _monitor
    microplans_followup,
)
