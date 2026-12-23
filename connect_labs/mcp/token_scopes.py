"""What a restricted MCP caller may reach: "no user visit data".

A caller is restricted when it comes in on the ``/mcp/no_user_visit/`` endpoint, or
holds a restricted credential (a ``no-uservisit-data`` Personal Access Token, or an
OAuth sign-in with the ``mcp:no-uservisit-data`` scope). Either is enough; the rule
is the same.

The rule: a restricted caller never sees REAL user visit data -- no visit rows or
per-visit values, raw or computed by a pipeline, a workflow run, a snapshot or a
report. Opportunity-level counts and dates, and contact details of people who
submitted as an organisation, are on the allowed side of that line. It may profile
real opportunities server-side (a profile is aggregate statistics) and generate
synthetic data from a profile, because generated data is never real.

"No user visit data" is about what a caller SEES, not whether it may change things.
A restricted caller may edit workflow and indicator definitions and trigger
server-side computation over visits (saved runs, snapshots, history rebuilds, cache
warms, hand-downs, benchmark publications), provided the tool's RESPONSE carries no
visit-derived values. The visits are read on the server; what they compute stays
there. Each tool's own permission checks (membership, home scope, organisation
access) still apply -- the scope only decides what is reachable.

The endpoint and the credential are two ways to ask for the SAME thing and resolve to
the same tool set: ``server.restricted_call`` is true for either, and
``server.allowed_tools`` then answers ``RESTRICTED_TOOLS`` whichever made it true. A
test pins that the two list identical tools.

Four sets, all deny-by-default -- a tool added to the catalogue reaches no
restricted caller until someone adds it here on purpose:

* ``NO_USERVISIT_DATA_TOOLS`` -- reachable outright: definitions, directories,
  targeting, and the synthetic profile-and-generate flow.
* ``GENERATED_ONLY_TOOLS`` -- tools that read visit data, reachable only when every
  opportunity the call reads holds GENERATED data (``connect_labs.mcp.visit_access``,
  on ``connect_labs.labs.synthetic.provenance``).
* ``DEFINITION_WRITE_TOOLS`` -- writes reachable outright: tools that author a
  workflow (create, clone, its definition, opportunity list, render code, pipelines,
  template workflows) or a semantic registry, or start server-side computation, and
  whose response is ids, versions, code, diffs, statuses, dates and opportunity-level
  counts only. Authoring a workflow is not reading its data: render code runs over
  visits in the browser of whoever OPENS the workflow, with that person's access, and
  the restricted author sees none of it. A tool whose response carries a snapshot
  payload, indicator values, rows, or per-worker or per-case data never belongs here
  (``workflow_preview_snapshot``, ``workflow_preview_as_of`` and
  ``workflow_history_runs`` stay generated-only). Destructive tools that are not
  definition edits (``workflow_delete``, ``pipeline_delete`` ...) are not in it.
* ``USERVISIT_DATA_TOOLS`` -- read tools that return visit data. None of them may be
  reachable outright; a test pins it, and that the write set is disjoint from it.

A residual risk the response line does not cover, recorded so nobody mistakes the
write set for "cannot learn anything about visits in any way":

* Error text. ``workflow_ensure_visit_cache`` and ``workflow_rebuild_history`` report a
  failing pipeline or snapshot build by its exception message, and
  ``workflow_hand_down`` its per-opportunity errors. Those are configuration and
  infrastructure messages, but a pipeline's error (a failed cast, say) could quote a
  value it choked on.
* Render code a restricted caller writes runs for full-access viewers, and the page
  sandbox lets it write its own run's and workflow's records without asking
  (``workflow/sandbox_routes.py``, the ``own`` routes). No restricted tool returns run
  state, run names or flags. The one such record a restricted tool DOES return is the
  definition's ``config.audit_batch`` (free-text track names, per-opp settings), so
  ``workflow_get`` withholds it from a restricted caller. Adding a restricted tool that
  returns another ``own``-writable field reopens this.
"""

from __future__ import annotations

FULL = "full"
NO_USERVISIT_DATA = "no-uservisit-data"
#: Reaches ``COMMCARE_TOOLS`` and nothing else: the CommCare projects a person belongs to
#: (``connect_labs/hqdata``). It is the only kind of token a CommCare-only person (no Connect
#: login) can hold, and it is deliberately not a way to widen what a Connect person can reach.
COMMCARE = "commcare"
#: Not an MCP scope at all: a token an Open Chat Studio team holds to fetch the
#: coaching pictures a coaching session links to (``workflow/coach_image.py``). It
#: reaches that one view and nothing else -- the MCP server refuses it outright
#: (``NOT_MCP_SCOPES``), and so do the shared PAT verifier and the export API, which
#: accept only ``FULL``.
COACH_IMAGES = "coach-images"

SCOPE_CHOICES = [
    (FULL, "Full access"),
    (NO_USERVISIT_DATA, "No user visit data"),
    (COMMCARE, "CommCare projects only"),
    (COACH_IMAGES, "Coaching pictures only"),
]

#: What each access level can do, in the words every page uses: the tokens page and both
#: approval pages (``consent.py``).
ACCESS_TEXT = {
    FULL: "Everything you can do in labs, including reading visit data and making changes.",
    NO_USERVISIT_DATA: (
        "Never sees real user visit data (raw, or from pipelines, workflow runs and reports); those tools "
        "work only on synthetic opportunities whose data was generated. It can read workflow definitions, "
        "pipeline and indicator definitions, app structure, solicitations, the org directory and targeting; "
        "create and edit workflows (definitions, render code, pipelines, template workflows) and indicator "
        "definitions, and trigger saved-run generation; and profile real "
        "opportunities and generate synthetic data from the profile. Same reach as the /mcp/no_user_visit/ address."
    ),
    COMMCARE: (
        "Reads and works with the CommCare projects you belong to: their forms and cases as stored in labs "
        "or in your own database, their sync, and pipelines over them. Nothing from Connect."
    ),
    COACH_IMAGES: "Lets an Open Chat Studio team fetch coaching pictures. Nothing else.",
}

#: Token scopes the MCP server must refuse rather than map to a tool set. A scope it
#: does not know at all still fails closed to the restricted tool set; these are known
#: and reach no tool.
NOT_MCP_SCOPES = frozenset({COACH_IMAGES})

#: The scope string stamped on a resolved PAT, which is what the tool gate reads.
TOKEN_SCOPE_STRINGS = {
    FULL: "connect_labs:user",
    NO_USERVISIT_DATA: "connect_labs:no-uservisit-data",
    COMMCARE: "connect_labs:commcare",
}

#: The scope string that confines a caller to ``COMMCARE_TOOLS``.
COMMCARE_SCOPE_STRING = TOKEN_SCOPE_STRINGS[COMMCARE]


def is_commcare(scopes) -> bool:
    """True when these scope strings confine the caller to the CommCare tools."""
    return COMMCARE_SCOPE_STRING in set(scopes or [])


#: Every tool a CommCare-scoped token may call. Deny-by-default like the sets below: a tool added to
#: the catalogue reaches no such caller until it is named here, and a test pins that every ``commcare_*``
#: tool is named, that every name here is registered, and that none reads Connect data.
COMMCARE_TOOLS: frozenset[str] = frozenset(
    {
        "commcare_project_list",
        "commcare_project_get",
        "commcare_project_create",
        "commcare_project_sync",
        "commcare_project_set_storage",
        "commcare_forms",
        "commcare_cases",
        "commcare_pipeline_list",
        "commcare_pipeline_save",
        "commcare_pipeline_run",
        "commcare_pipeline_delete",
        "commcare_workflow_list",
        "commcare_workflow_get",
        "commcare_workflow_create",
        "commcare_workflow_update",
        "commcare_workflow_delete",
        "commcare_workflow_data",
        "commcare_workflow_authoring_guide",
        "commcare_campaign_coverage_page",
        "commcare_workflow_run_save",
        "commcare_workflow_run_list",
        "commcare_workflow_run_get",
        "commcare_workflow_run_delete",
        "commcare_registry_list",
        "commcare_registry_get",
        "commcare_registry_validate",
        "commcare_registry_create",
        "commcare_registry_update",
        "commcare_registry_delete",
        "commcare_indicators",
    }
)

#: The OAuth scope an MCP sign-in through the restricted endpoint asks for.
OAUTH_NO_USERVISIT_SCOPE = "mcp:no-uservisit-data"

#: Scope strings that make a caller restricted, whichever way it authenticated.
RESTRICTED_SCOPE_STRINGS = frozenset({TOKEN_SCOPE_STRINGS[NO_USERVISIT_DATA], OAUTH_NO_USERVISIT_SCOPE})

#: The endpoint marker ``config/asgi.py`` puts on a request to ``/mcp/no_user_visit/``.
NO_USER_VISIT_ENDPOINT = "no_user_visit"

NO_USERVISIT_DATA_TOOLS: frozenset[str] = frozenset(
    {
        # Runs SQL over a zero-row relation; returns column names or a validation error.
        "explorer_validate",
        "data_validate",
        # Workflow and pipeline definitions and the pipelines' SQL: no visit rows.
        "data_workflow_context",
        # A data space artifact's code and its queries' SQL (through spaces.open): no rows.
        "data_artifact",
        # A data space saved query's SQL, selection and display (through spaces.open): no rows.
        "data_saved_query",
        # A data space kept table's SQL, columns, counts and freshness (through spaces.open):
        # no rows. Reading its rows is data_query, which this endpoint does not offer.
        "data_table",
        # A data space's dictionary (paths, kinds, settings) and its exports' status and
        # checks (counts and column names): structure only, through spaces.open.
        "data_dictionary",
        "data_exports",
        # Workflow definitions: config, statuses, render code, pipeline wiring.
        "workflow_list",
        "workflow_get",
        # A workflow's render_code version history: code, authors, notes. No visit data.
        "workflow_render_code_history",
        "personal_page_history",
        "workflow_authoring_guide",
        # Personal pages: addresses, share lists, definition and render code. They read no data.
        "personal_page_list",
        "personal_page_get",
        "workflow_history_eligibility",
        "list_templates",
        # Template workflows: their render code, config and snapshot spec, version
        # diffs, and a preview LINK (the preview itself renders in the viewer's browser).
        "workflow_template_list",
        "workflow_template_get",
        "workflow_template_export",
        "workflow_template_preview",
        # CommCare app structure (modules, forms, questions), never submissions.
        "get_opportunity_apps",
        # The Learn app's text (labels, quiz choices): app content, never submissions.
        "learn_content",
        # Pipeline schemas and indicator registries: the definitions, not the rows.
        "pipeline_list",
        "pipeline_get",
        "semantic_registry_list",
        "semantic_registry_get",
        "semantic_registry_validate",
        "semantic_registry_explain",
        # Who can see what.
        "labs_context",
        # Settings: ids, labels and switches a scope has set up (scope_config/).
        "labs_config_namespaces",
        "labs_config_get",
        "labs_config_history",
        # Solicitations, responses, reviews and funds.
        "list_solicitations",
        "get_solicitation",
        # Admin boundary names and levels: public geography, no visits.
        "solicitation_area_search",
        "list_responses",
        "get_response",
        "list_reviews",
        "get_review",
        "list_funds",
        "get_fund",
        # The organisation directory and EOI rounds. Contacts are people who
        # submitted as an organisation; a round's applicant outcome is dated
        # from the org's first visit (a date, not a visit).
        "marketplace_orgs_get",
        "marketplace_rounds_list",
        # An organisation's answers to a round (owner-gated in the tool).
        "marketplace_round_responses",
        # Its Capability and Quality scores, read from those answers (owner-gated likewise).
        "marketplace_round_credibility",
        # Targeting: population and burden data, not visits.
        "indicators_list",
        "indicators_select",
        "indicators_methodology",
        "cea_market_size",
        "indicators_admin_levels",
        "indicators_research",
        "indicators_compare_criteria",
        # The cost-effectiveness explorer: arithmetic on vendored public models, nothing visit-specific.
        "cea_model_run",
        # The CEA investigation tracker: a vendored registry and the same model arithmetic, nothing visit-specific.
        "cea_investigations",
        # Microplans. A plan handed off from WA Revisit carries per-ward
        # figures computed from visits (children per building) -- aggregates,
        # not visits, which is on the allowed side of the line.
        "microplans_list_plans",
        "microplans_plan_work_areas",
        # The same plan's walking figures, and the links/comments of its partner's review.
        "microplans_feasibility",
        "microplans_review_links",
        "microplans_coverage_param_schema",
        # Cohort definitions, synthetic env templates.
        "benchmarks_cohort_list",
        "synthetic_env_list",
        "synthetic_env_get",
    }
)


#: The synthetic flow: profile a real opp server-side, keep the profile, generate a
#: synthetic set from it. A profile is aggregate statistics (distributions, real
#: min/max) by design; generation writes only generated data, which the generator
#: marks as such. Reaching these needs no check on the target opp.
SYNTHETIC_TOOLS: frozenset[str] = frozenset(
    {
        # The starting point and its status: clone an opportunity in one call. The
        # step-by-step profile/generate tools stay on the full address for the people
        # who build with them; a restricted caller gets the one flow that is enough.
        "synthetic_clone_opp",
        # The same job, rebuilding a programme in place from its stored definition.
        "synthetic_programme_regenerate",
        "synthetic_job_status",
        # Training, a second pass, stock-outs and pay on a generated opportunity: labs-only
        # targets the caller may write, and the answer is counts.
        "synthetic_campaign_steps",
        "synthetic_profile_status",
        # Score a clone against its source (aggregate statistics only).
        "synthetic_fidelity_vs_source",
        # Demo environments (fresh=true is refused: visit_access.synthetic_denied_reason).
        "synthetic_env_ensure",
        "synthetic_set_my_visibility",
        "synthetic_local_records_count",
        # Compiles a pipeline to SQL text; executes nothing.
        "pipeline_sql",
    }
)

#: Tools that read visit data or change an opp's registry row, reachable only when
#: every opportunity the call reads holds generated data. Each has a resolver in
#: ``connect_labs.mcp.visit_access.RESOLVERS``; a test pins that they match.
GENERATED_ONLY_TOOLS: frozenset[str] = frozenset(
    {
        "pipeline_preview",
        "explorer_describe",
        "explorer_query",
        "data_describe",
        "data_query",
        "data_explain",
        "data_visits",
        "synthetic_local_record_dump",
        "synthetic_reload_fixtures",
        "synthetic_disable",
        "synthetic_set_allowed_domains",
        "task_create_synthetic",
        "workflow_run_context",
        "workflow_run_indicators",
        "workflow_indicator_explain",
        "workflow_run_cases",
        "workflow_run_reviews",
        "workflow_action_status",
        "workflow_preview_snapshot",
        "workflow_history_runs",
        "workflow_preview_as_of",
    }
)

#: Read tools that return visit data (real, unless the opp is generated). None may
#: be reachable outright.
USERVISIT_DATA_TOOLS: frozenset[str] = frozenset(
    {
        "pipeline_preview",
        "workflow_run_context",
        "workflow_run_indicators",
        "workflow_indicator_explain",
        "workflow_run_cases",
        "workflow_run_reviews",
        "workflow_action_status",
        "workflow_history_runs",
        "workflow_preview_as_of",
        "workflow_preview_snapshot",
        "explorer_describe",
        "explorer_query",
        "data_describe",
        "data_query",
        "data_explain",
        "data_visits",
        "get_sample_ids",
        # A page's workflow sources: their runs' snapshot summaries can carry indicator
        # values computed from visits. Deliberately NOT in RESTRICTED_TOOLS.
        "page_context",
        "synthetic_local_record_dump",
        # A Connect Worker's profile: per-worker visit statuses, reviews and work units.
        "worker_get",
        # Reads a bundle at any server path it is given.
        "synthetic_fidelity_report",
    }
)

#: Writes a restricted caller reaches outright. Every response here is ids, versions,
#: statuses, dates and opportunity-level counts; see the module docstring for the rule
#: and its residuals. Each entry's return value was read before it was added.
DEFINITION_WRITE_TOOLS: frozenset[str] = frozenset(
    {
        # Indicator registries: the definitions (returns id/name/version/counts).
        "semantic_registry_create",
        "semantic_registry_update",
        "semantic_registry_set_indicator_meta",
        # Workflow definitions and opportunity list (returns versions;
        # update_opportunity_ids also the ids it set, each checked against the
        # caller's own opportunities). The generated-only resolvers read the
        # definition's opportunity_ids live, so pointing a workflow at a real
        # opportunity makes its visit readers refuse, not leak.
        "workflow_update_definition",
        "workflow_update_opportunity_ids",
        # Authoring a workflow (returns ids, versions, names, pipeline wiring, and
        # for render/template edits the code's own version and diff). Render code
        # runs in the viewer's browser with the viewer's access; the author sees no
        # visit. Template sync parses the .py with ast, never executes it.
        "workflow_create",
        "workflow_create_from_template",
        "workflow_clone",
        "workflow_update_render_code",
        "workflow_patch_render_code",
        "workflow_rollback_render_code",
        "workflow_add_pipeline_source",
        "workflow_remove_pipeline_source",
        "workflow_sync_from_deployed_template",
        "workflow_sync_from_template_file",
        # Personal pages (returns the page's address, share list and name): no data of its own.
        "personal_page_create",
        "personal_page_update",
        "personal_page_rollback",
        "personal_page_share",
        "personal_page_delete",
        "pipeline_create",
        "pipeline_update_schema",
        # Template workflows: draft, publish, roll back, follow (returns the
        # template's description, versions and render diffs).
        "workflow_template_create",
        "workflow_template_update_draft",
        "workflow_template_publish",
        "workflow_template_rollback",
        "workflow_follow_template",
        "workflow_set_template_flag",
        # Runs and snapshots, computed and stored server-side. create_run returns the
        # run's id and period; save_snapshot the run id, name, captured_at and
        # opportunity ids -- the snapshot itself is never returned
        # (workflow_preview_snapshot is the reader, and stays generated-only).
        "workflow_create_run",
        "workflow_save_snapshot",
        # Per opportunity and pipeline: raw visit COUNT, computed row COUNT, held or
        # refreshed, hold-until, error.
        "workflow_ensure_visit_cache",
        # Per period: run id, action, error. dry_run writes nothing.
        "workflow_rebuild_history",
        # Run ids, periods, statuses of the runs it deleted (or would delete).
        "workflow_prune_history",
        # Created / replaced / unchanged / failed counts, and per-report errors.
        "workflow_hand_down",
        # Publication id, cohort id, as-of date, value count, withheld indicator ids.
        "benchmarks_publish",
        # Settings (scope_config/): the resolved value, provenance and layers --
        # tab fills, labels, switches and workflow ids, never visits.
        "labs_config_set",
        "labs_config_undo",
    }
)

#: Following a long-running tool's job (``connect_labs/mcp/jobs.py``). Reachable
#: outright: they return only the caller's OWN jobs, and a restricted caller only the
#: jobs a restricted call started -- whose execution was held to every rule above. A
#: job a full-access call started is invisible to a restricted one, whoever owns it.
JOB_TOOLS: frozenset[str] = frozenset({"job_status", "job_cancel"})

#: Everything a restricted caller can list. The generated-only tools are listed and
#: then checked per call, on the opportunities that call reads.
RESTRICTED_TOOLS: frozenset[str] = (
    NO_USERVISIT_DATA_TOOLS | SYNTHETIC_TOOLS | GENERATED_ONLY_TOOLS | DEFINITION_WRITE_TOOLS | JOB_TOOLS
)


def is_restricted(scopes) -> bool:
    """True when any of these scope strings makes the caller restricted."""
    return bool(RESTRICTED_SCOPE_STRINGS & set(scopes or []))
