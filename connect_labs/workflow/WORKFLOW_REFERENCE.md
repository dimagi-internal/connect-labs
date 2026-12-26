# Workflow Engine Reference

This is the single source of truth for building workflow templates in Connect Labs. It is consumed by Claude Code (via the workflow-templates skill), the in-product AI agent (loaded at module init), and developers reading documentation. A workflow template is a self-contained Python file that declares a data pipeline schema, a workflow definition, and a React render function. The pipeline engine extracts, transforms, and aggregates data from CommCare form submissions. The render code receives that data as props and displays it using React with Tailwind CSS.

---

## 1. Template Anatomy

Each template is a single `.py` file in `connect_labs/workflow/templates/`. Files are auto-discovered by `__init__.py` via `pkgutil.iter_modules` -- any module in that directory that exports a `TEMPLATE` dict will be registered. Modules starting with `_` or named `base` are skipped.

### Required Exports

| Export        | Type   | Description                                              |
| ------------- | ------ | -------------------------------------------------------- |
| `DEFINITION`  | `dict` | Workflow definition: name, description, statuses, config |
| `RENDER_CODE` | `str`  | JSX string defining the `WorkflowUI` function component  |
| `TEMPLATE`    | `dict` | Registry entry that bundles everything together          |

### Optional Exports

| Export             | Type         | Description                                                     |
| ------------------ | ------------ | --------------------------------------------------------------- |
| `PIPELINE_SCHEMA`  | `dict`       | Single pipeline schema (simple templates)                       |
| `PIPELINE_SCHEMAS` | `list[dict]` | Multiple pipeline schemas with aliases (multi-source templates) |

The `TEMPLATE` dict itself also accepts these optional keys:

| Key          | Type         | Default | Description                                                                                                |
| ------------ | ------------ | ------- | ---------------------------------------------------------------------------------------------------------- |
| `multi_opp`  | `bool`       | `False` | Opt in to multi-opportunity support. See [§8 Multi-opportunity workflows](#8-multi-opportunity-workflows). |
| `companions` | `list[dict]` | `[]`    | Templates created alongside this one and cross-linked by config. See [Companions](#companions) below.      |

### Companions

A feature can be two workflows. The KMC programme report drills programme → LLO →
opportunity → worker, and a worker row opens the **KMC Worker Review** — a second
workflow, linked by configuration: the report's `config.flw_review` names the review
workflow and its long-lived run, the review's `config.source_workflow_id` names the
report. Creating the report from its template used to give you half the feature; the
review, its run and both config patches were a four-call runbook the "Create" button
could not follow, so a hand-created report had worker rows that were not links.

`companions` moves that runbook into the registry. Each entry is created right after
the primary — same ownership scope, same `opportunity_ids` — and the two are
cross-linked before `create_workflow_from_template` returns. The MCP tool and the
web view both go through that function, so one "Create" gives the whole feature.

```python
TEMPLATE = {
    "key": "kmc_programme_metrics",
    ...
    "companions": [
        {
            "template_key": "kmc_flw_review",        # a registered template
            "config_key": "flw_review",              # primary.config[key] = {"workflow_id", "run_id"?}
            "share_pipelines": True,                 # reuse the primary's pipeline records (one cache)
            "mint_run": True,                        # create one long-lived run; its id joins the link
            "back_reference": "source_workflow_id",  # companion.config[key] = the primary's id
        }
    ],
}
```

**Where a template appears in the picker** is not a `TEMPLATE` key. The Create
Workflow modal sections templates by what they produce, from one map,
`TEMPLATE_GROUP_OF` in `workflow/templates/__init__.py` (groups and their order in
`TEMPLATE_GROUPS`; the map's order is the order within a group). Every registered
template must be placed there — a test fails otherwise. A companion keeps its own
row, since it is designed to stand alone as well; its row says which template also
creates it, and the primary's row says what it brings.

Rules:

- **Validated before anything is created.** An unknown or deprecated companion
  template, an unknown key, or a cycle (A → B → A) raises `ValueError` up front, so a
  failure cannot leave a primary with no link and a companion with no owner.
- **`share_pipelines`** hands the companion the primary's `pipeline_sources` verbatim
  and creates none of its own — the companion's `pipeline_schemas` are ignored on
  this path (they still serve a stand-alone create).
- **`mint_run`** creates a run owned by the same opportunity / program as the
  workflows, dated today, and puts its id in the link. Use it for drill views the
  primary opens with `?run_id=`; leave it off for companions that mint their own runs.
- **`list_templates()`** exposes `companions` and `companion_of` (lists of template
  keys) so a creation surface can say "also creates X" on the primary and "with X" on
  the companion; the workflows page does both.
- The MCP `workflow_create_from_template` result carries `companions`, keyed by
  `config_key`, e.g. `{"flw_review": {"workflow_id": 5618, "run_id": 5620}}`.

### Minimal Example (Single Pipeline)

```python
"""My Workflow Template."""

PIPELINE_SCHEMA = {
    "name": "Worker Metrics",
    "description": "Aggregated metrics per worker",
    "version": 1,
    "grouping_key": "username",
    "terminal_stage": "aggregated",
    "fields": [
        {
            "name": "visit_count",
            "path": "form.meta.instanceID",
            "aggregation": "count",
            "description": "Total form submissions",
        },
        {
            "name": "last_visit_date",
            "path": "form.meta.timeEnd",
            "aggregation": "last",
            "description": "Most recent submission date",
        },
    ],
    "histograms": [],
    "filters": {},
}

DEFINITION = {
    "name": "My Workflow",
    "description": "Review worker performance",
    "version": 1,
    "templateType": "my_workflow",
    "statuses": [
        {"id": "pending", "label": "Pending", "color": "gray"},
        {"id": "confirmed", "label": "Confirmed", "color": "green"},
    ],
    "config": {
        "showSummaryCards": True,
        "showFilters": True,
    },
    "pipeline_sources": [],  # Populated at creation time
}

RENDER_CODE = """function WorkflowUI({ definition, instance, workers, pipelines, links, actions, onUpdateState }) {
    var workerStates = instance.state?.worker_states || {};

    return (
        <div className="space-y-4">
            <h1 className="text-2xl font-bold">{definition.name}</h1>
            <p className="text-gray-600">{definition.description}</p>
            <div className="text-sm text-gray-500">{workers.length} workers</div>
        </div>
    );
}"""

TEMPLATE = {
    "key": "my_workflow",
    "name": "My Workflow",
    "description": "Review worker performance",
    "icon": "fa-clipboard-check",
    "color": "green",
    "definition": DEFINITION,
    "render_code": RENDER_CODE,
    "pipeline_schema": PIPELINE_SCHEMA,
}
```

### Multi-Pipeline Example

Use `PIPELINE_SCHEMAS` (plural) when your template needs data from multiple sources. Each schema gets an `alias` used to access it in render code as `pipelines.<alias>`.

```python
PIPELINE_SCHEMAS = [
    {
        "alias": "visits",
        "name": "Visit Data",
        "description": "Per-visit data from Connect CSV",
        "schema": {
            "data_source": {"type": "connect_csv"},
            "grouping_key": "username",
            "terminal_stage": "visit_level",
            "linking_field": "beneficiary_case_id",
            "fields": [
                {"name": "beneficiary_case_id", "path": "form.case.@case_id", "aggregation": "first"},
                {"name": "weight", "path": "form.weight", "aggregation": "first", "transform": "float"},
            ],
        },
    },
    {
        "alias": "registrations",
        "name": "Registration Forms",
        "description": "Registration data from CommCare HQ",
        "schema": {
            "data_source": {
                "type": "cchq_forms",
                "form_name": "Register Mother",
                "app_id_source": "opportunity",
            },
            "grouping_key": "case_id",
            "terminal_stage": "visit_level",
            "fields": [
                {"name": "mother_name", "path": "form.mother_name", "aggregation": "first"},
            ],
        },
    },
]

TEMPLATE = {
    "key": "my_multi_pipeline",
    "name": "Multi-Source Workflow",
    "description": "Uses multiple data sources",
    "icon": "fa-chart-line",
    "color": "blue",
    "definition": DEFINITION,
    "render_code": RENDER_CODE,
    "pipeline_schemas": PIPELINE_SCHEMAS,  # Note: plural key
}
```

---

## 2. Pipeline Schema Deep-Dive

A pipeline schema defines how raw form submission data is extracted, transformed, and aggregated. When using `PIPELINE_SCHEMAS` (multi-source), each entry wraps a schema with metadata:

```python
{
    "alias": "visits",                    # Key for accessing data: pipelines.visits
    "name": "Display Name",              # Human-readable name
    "description": "What this provides", # Shown in pipeline editor UI
    "schema": { ... }                    # The actual schema (documented below)
}
```

### Full Schema Structure

```python
{
    "data_source": {
        "type": "connect_csv",            # or "cchq_forms", "ocs_sessions", "connect_export", "cchq_cases", "gdrive", "labs_audits"
        "form_name": "Register Mother",   # cchq_forms only: form name for xmlns lookup
        "app_id_source": "opportunity",   # cchq_forms only: derive app_id from opportunity
        "app_id": "",                     # cchq_forms only: explicit app ID
        "gs_app_id": "",                  # cchq_forms only: Gold Standard supervisor app ID
    },
    "grouping_key": "username",           # "username", "entity_id", "case_id", or "deliver_unit_id"
    "terminal_stage": "visit_level",      # "visit_level" or "aggregated"
    "linking_field": "beneficiary_case_id",  # Optional: links visits to a logical entity
    "fields": [ ... ],                    # Field definitions (see below)
    "histograms": [ ... ],               # Optional histogram computations
    "filters": {},                        # Optional global filters, e.g. {"status": ["approved"]}
}
```

### Schema Fields Reference

#### `data_source`

| Property        | Values               | Description                                                                                                                                                                                                                    |
| --------------- | -------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `type`          | `"connect_csv"`      | Fetch from Connect production paginated JSON export (default). Token name predates the v2 migration; most templates use this.                                                                                                  |
| `type`          | `"cchq_forms"`       | Fetch from CommCare HQ Form API. Requires `form_name` or `app_id`.                                                                                                                                                             |
| `form_name`     | string               | (cchq_forms only) Human-readable form name, e.g., `"Register Mother"`. Used for xmlns discovery.                                                                                                                               |
| `app_id_source` | `"opportunity"`      | (cchq_forms only) Derive the CommCare app ID from opportunity metadata.                                                                                                                                                        |
| `app_id`        | string               | (cchq_forms only) Explicit CommCare application ID.                                                                                                                                                                            |
| `gs_app_id`     | string               | (cchq_forms only) Explicit Gold Standard supervisor app ID.                                                                                                                                                                    |
| `type`          | `"gdrive"`           | Read CSV / Google Sheet / JSON files from Google Drive. See [Google Drive sources](#google-drive-sources).                                                                                                                     |
| `type`          | `"labs_audits"`      | Labs image-audit results: one row per audited visit. See [Labs audit results](#labs-audit-results-labs_audits).                                                                                                                |
| `type`          | `"ocs_sessions"`     | Open Chat Studio sessions of one chatbot: one row per session. See [Open Chat Studio sessions](#open-chat-studio-sessions-ocs_sessions).                                                                                       |
| `type`          | `"ocs_participants"` | Open Chat Studio participant data of one chatbot, read as the person who authorized it: one row per participant. Program pipelines only. See [Open Chat Studio participants](#open-chat-studio-participants-ocs_participants). |

#### Open Chat Studio sessions (`ocs_sessions`)

`"type": "ocs_sessions"` reads every session of one OCS chatbot (`experiment_id`: the bot's public
id). Each session is one row; the session is under `form_json["session"]`, so paths read
`session.status`, `session.participant.identifier`, `session.state.<key>`, `session.tags`, and the
row's `username` is the participant's identifier (`grouping_key: "username"` works).

| Key              | Meaning                                                                                                                                                                                                                                                                                                                                                                     |
| ---------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `experiment_id`  | The chatbot's public id (required).                                                                                                                                                                                                                                                                                                                                         |
| `ocs_team`       | The OCS team that owns the bot, when it is not the team of the server's `OCS_API_KEY`. Its key comes from the `OCS_TEAM_API_KEYS` setting (a JSON object of team slug to key, deploy configuration); a team with no key configured is an error, not a read of the default team. Never put a key in a schema: schemas are readable records and this repository is public.    |
| `session_detail` | `true` also reads each session's detail (`GET /api/sessions/<id>/`, one request per session), which the list leaves out: `session.participant_data.<key>` (OCS's snapshot as of the session's latest trace, so a later session does not overwrite an earlier one's) and `session.message_count`. Use it when a bot saves what it collects with the `update-user-data` tool. |

Under an MCP call the pipeline reads as the caller, with their own OCS token, never with a server key.
The one exception is a legacy schema that names an explicit `api_key` (to reach a non-default OCS
instance): that key is used for every read, MCP calls included, and the caller's token is not asked
for. Don't add `api_key` to a new schema. `session_detail` is part of the cache key, so turning it on
never serves rows cached from a list-only read.
Template: `flw_nps_survey` (the FLW feedback survey bots).

#### Open Chat Studio participants (`ocs_participants`)

`{"type": "ocs_participants", "experiment_id": "<the bot's public id>"}` reads the participant data
one chatbot keeps (what a bot saves with `update-user-data`) from `GET /api/participants?chatbot=`.
Each participant is one row, shaped like a row of OCS's Participants export read from Drive:
`form_json.row` is `{"identifier": ..., "data.<key>": ...}` and the row's `username` is the
identifier, so a report written for that export reads it unchanged. OCS keeps only each
participant's LATEST data, so a later survey round overwrites an earlier one.

- **Whose login.** It reads with the Open Chat Studio login of the Dimagi staff member who saved the
  pipeline (`UserOCSToken`, connected at `/labs/ocs/initiate/`, refreshed on the server), named by a
  server-signed `authorization` stamp bound to the chatbot, the program and the pipeline id, like a
  Drive source's. Saving needs Dimagi staff with a connected login; a re-save that keeps the chatbot
  keeps the stamp. No key is stored anywhere.
- **Program pipelines only.** The source is read once for the program, cached under the program's key,
  and every read, cached or not, needs a valid stamp and a reader in the organization that manages the
  program.
- **When it stops.** If that person leaves the bot's OCS team or disconnects OCS, reads fail with a
  message naming who must reconnect; anyone allowed can re-authorize by saving with their own login.

#### Labs audit results (`labs_audits`)

`"type": "labs_audits"` reads the opportunity's image-audit sessions (AuditSession records,
experiment `audit`) through the audit app's data access, as the pipeline's user -- the same token
every other source of the pipeline reads with. A labs-only (synthetic) opportunity is read from the
local records backend, like every other LabsRecord. It takes no other `data_source` keys.

It yields **one row per audited visit**: every visit with at least one image that has an
assessment in any audit session of the opportunity. The row's `visit_id` is the Connect visit id,
the same value the visits pipeline's rows carry, so a semantic registry joins it with a lookup
`{on: visit_id, key: visit_id}` (see `user_docs/semantic-layer.md`, "Photo review results").
Base columns: `visit_id`, `username` (the worker who **made the visit** -- who took the photos --
as the session stored it on the visit's images; not the auditor, not the session's first worker),
`visit_date` (the visit's local date), `opportunity_id`. Under `audit.` (declare the fields you
need, with `transform: "int"` for the counts so SQL reads numbers):

| Path                     | Meaning                                                                        |
| ------------------------ | ------------------------------------------------------------------------------ |
| `audit.n_pass`           | images a human passed                                                          |
| `audit.n_fail`           | images a human failed                                                          |
| `audit.n_duplicate_fake` | images a human flagged duplicate / fake (legacy `duplicate`, `fake` fold in)   |
| `audit.n_pending`        | images with no human decision yet                                              |
| `audit.n_decided`        | `n_pass + n_fail + n_duplicate_fake` -- the approval-rate denominator          |
| `audit.n_images`         | every assessed image of the visit (`n_decided + n_pending`)                    |
| `audit.question_ids`     | the visit's photo question ids, comma-joined (to restrict by photo type later) |
| `audit.xform_id`         | the visit's CommCare form id, to match a CommCare-form pipeline's rows         |
| `audit.session_ids`      | the audit sessions that assessed the visit, comma-joined                       |

Rules (`connect_labs/audit/audited_visit_rows.py`):

- **Human results only.** An image's verdict is its `result`; `ai_result` is never read.
- **One verdict per image** (`visit_id`, `blob_id`). Audited in several sessions, the most recent
  session's human **decision** wins: a completed session outranks an in-progress one, then the later
  `completed_at`, then the newer session. A session where the image is still pending never
  overrides an earlier decision.
- **Every session counts**, in any status: a decision taken in an in-progress session counts;
  undecided images are `n_pending`.
- Approval rate = `n_pass / n_decided` (duplicate/fake counts against it, pending is excluded) --
  the Photo Audit Report's definition.
- **No audits yet is a valid, empty result.** An opportunity none of whose visits has been reviewed yields
  zero rows -- the normal initial state -- and that empty result is cached (for the usual one hour, then
  rebuilt) like any other, so saved weeks and history rebuilds read it as "no photo reviews", not as a
  missing cache. The next fetch that finds audits replaces it.

```python
{
    "data_source": {"type": "labs_audits"},
    "grouping_key": "username",
    "terminal_stage": "visit_level",
    "fields": [
        {"name": "n_pass", "path": "audit.n_pass", "transform": "int", "aggregation": "sum"},
        {"name": "n_fail", "path": "audit.n_fail", "transform": "int", "aggregation": "sum"},
        {"name": "n_duplicate_fake", "path": "audit.n_duplicate_fake", "transform": "int", "aggregation": "sum"},
        {"name": "n_pending", "path": "audit.n_pending", "transform": "int", "aggregation": "sum"},
        {"name": "n_decided", "path": "audit.n_decided", "transform": "int", "aggregation": "sum"},
        {"name": "question_ids", "path": "audit.question_ids", "aggregation": "first"},
    ],
}
```

The rows are cached like any non-visit source (its own raw-cache slot, the usual TTL, one hour
in production): a reviewer's change shows after the cache expires or on a forced refresh.

#### Google Drive sources

`"type": "gdrive"` reads tabular files from Drive with the server's service account — the way to
feed a workflow with outputs produced outside labs (an offline analysis pipeline, a tracker sheet).
Each row becomes one visit-shaped row; its cells are under `row.*` and the file it came from under
`file.*` (`file.name`, `file.id`, `file.modified`), so field paths read `"row.quality_score"`.

```python
"data_source": {
    "type": "gdrive",
    "folder_id": "11Xa7HWLWoxHFAhuAfKYNsBObhq1nA7U6",   # OR "file_id": "<one file>"
    "file_pattern": "answers_scored_*.csv",              # folder only: fnmatch over file names
    "username_column": "participant_id",                 # optional: becomes `username` (grouping_key)
    "date_column": "session_date",                       # optional: becomes `visit_date`
    "null_values": ["", "NA"],                           # optional: cells read as null (default [""])
    "columns": ["participant_id", "session_date", "quality_score"],  # optional: keep only these cells
}
```

- **Files:** CSV/TSV, a Google Sheet (first sheet, exported as CSV), or JSON (an array of objects,
  or an object holding one under `rows`/`data`). A folder's matching files are concatenated in name
  order; ≤ 100 files, ≤ 50 MB per file, ≤ 500,000 rows. CSV cells arrive as strings — use a
  `transform` (`int`, `float`) for numbers.
- **Keeping only some columns (`columns`):** a wide export where the pipelines read a handful of
  columns can list them; each row's `row.*` then holds exactly those cells (in that order) and
  every other cell is dropped as the file is read, so the cached copy is a fraction of the size.
  `file.*` is kept regardless. Omit `columns` to keep every column (the default, unchanged).
  Every `row.<col>` path the schema reads — field `path`/`paths`, `filter_path`/`filter_paths`,
  `conditional_paths`, `pre_aggregate_by`, histogram paths, `linking_field`, and path-shaped keys in
  `group_by`/`groupings`/`filters` — plus `username_column` and `date_column` must be listed, or
  the save (and any read) is refused with an error naming each missing column and what reads it,
  e.g. `data_source.columns does not list 1 column(s) the schema reads: 'qid' (read by fields[2].path 'row.qid')`.
  A listed column a file does not have reads null on that file's rows (and is logged), so one
  list can cover files with slightly different headers. `columns` is not part of the
  authorization stamp — it only narrows what is kept from the stamped target — so
  narrowing an authorized source needs no re-stamp.
- **Where the data must live:** only files and folders under a workflow-data root
  (`LABS_WORKFLOW_GDRIVE_ROOT_IDS`) can be read. Copy data a workflow should see into that tree;
  a source pointing anywhere else is refused when it is saved and again on every read (it is
  checked by walking the item's Drive parents, so moving a file out of the tree cuts it off). With
  no root configured, Drive sources are off.
- **Sharing:** the root is shared with the labs service account
  (`connect-labs-sa@connect-labs.iam.gserviceaccount.com`); anything copied under it is readable.
  Drive is read with a read-only token.
- **Authorization:** only Dimagi staff can point a pipeline at Drive. Setting or changing the
  target (`file_id`/`folder_id`/`file_pattern`) through `pipeline_update_schema` or the pipeline
  editor needs staff and stamps `data_source.authorization`, bound to that opportunity, that
  pipeline and that exact target (a stamp copied into another pipeline does not verify).
  `pipeline_create` stamps a new pipeline's source as it creates it. Re-saving an unchanged target
  keeps its stamp, so anyone may edit the fields of an authorized pipeline. A target stored some
  other way (e.g. a template sync) stays unstamped until a staff member passes
  `authorize_drive_source: true` to `pipeline_update_schema`. Never write `authorization` by hand.
- **Who can read it:** every read, fresh or cached, needs a valid stamp for the opportunity AND a
  caller (the Connect token the pipeline runs with) who is a member of that opportunity. Members
  can read every column of every matching file, including files added to the folder later, so
  point the source at a folder that holds only what that opportunity may see.
- **Scope limits:** an opportunity-stamped source is authorized per opportunity, so a multi-opp
  fan-out reads Drive only for the opportunity it was authorized for. For data that covers a whole
  program, stamp the source for the program instead (next section).
- **Freshness:** rows are cached for the pipeline's TTL (1 hour); a forced refresh re-reads Drive.
- **Several pipelines, one read:** pipelines on the same opportunity whose sources agree on
  `file_id`/`folder_id`, `file_pattern`, `null_values`, `username_column`, `date_column` and
  `columns` (as a set: order does not matter; omitted is its own value) share ONE raw copy of the
  rows; pipelines that list different columns each keep their own copy. The first to build reads
  Drive; the others build from that copy without touching Drive. So split a big folder into
  several small summary pipelines (an entity pipeline per question, per state, ...) rather than
  one pipeline that ships every row. Sharing the
  rows does not share the right to read them: each pipeline's own stamp and the caller's
  membership are checked on every read, before the shared copy is touched. A forced refresh on
  any of them re-reads Drive into the shared copy (once per page load, not once per pipeline).

##### Program-scoped Drive sources

For Drive files that cover a whole program — one interview export across every cohort, say — own
the pipeline **in the program** instead of in one of its opportunities. Its source is then stamped
for the program (`data_source.authorization.program_id`, signed; an opportunity stamp can never
pass for a program one or the reverse), and three things change:

- **Who can read it: the program's managing organization, only.** Every read — fresh, cached,
  shared raw copy, on-demand query, snapshot — needs a valid program stamp AND a caller who is a
  member of the organization that OWNS the program. Membership in one of the program's
  opportunities does **not** count: those are partner network organizations, and they must not see
  other cohorts' raw rows. Labs learns the owner from the caller's own Connect org tree
  (`/export/opp_org_program_list/`): its `programs` list holds only programs whose owning
  organization the caller belongs to, each naming that organization's slug, and both are checked.
  When the tree cannot be read the source is not read (fail closed).
- **Read once, not per opportunity.** In a program workflow that spans N opportunities, a program
  Drive pipeline is fetched and aggregated ONCE for the program, not once per opportunity — so an
  entity-stage `GROUP BY linking_field` or a visit-level pipeline is not multiplied N times. Its
  raw rows and computed caches live under the program's own cache key (a negative
  pseudo-opportunity id, `-program_id`), shared by every pipeline on the same Drive target, as
  above. This holds on page load (the stream), in `get_pipeline_data`, in run-completion snapshots
  and in `queryPipelineRows`.
- **Rows carry `opportunity_id: null`.** They belong to the program, not to one of its
  opportunities. `pipelines[alias].metadata` adds `program_id` and `read_once_for_program: true`,
  and `per_opp` has one entry keyed `"program:<id>"`. Split rows by cohort with a column of the
  file itself, not with `opportunity_id`.

How to build one through the labs MCP (Dimagi staff, the target under the workflow-data root):

```text
pipeline_create(program_id=121, name="Interview answers", schema={... "data_source": {"type": "gdrive", ...}})
pipeline_preview(program_id=121, pipeline_id=<id>)                 # read once for the program
pipeline_update_schema(program_id=121, pipeline_id=<id>, schema=..., expected_version=N)
workflow_create(program_id=121, name="Interviews dashboard")       # program-owned; opportunity_ids may stay []
workflow_add_pipeline_source(program_id=121, workflow_id=<wf>, pipeline_id=<id>, alias="answers",
                             load="on_demand")                     # home_scope {program_id: 121} is set for you
```

Render code then reads an on-demand program source with `actions.queryPipelineRows('answers', {...})`
and **no** `opportunity_id` — the page's program scope is enough. A program Drive pipeline may only
JOIN other program-scoped pipelines (their caches share the program's key).

#### `grouping_key`

How visits are grouped before aggregation. Determines the primary key of output rows.

| Value               | Description                                 |
| ------------------- | ------------------------------------------- |
| `"username"`        | Group by FLW username. Most common.         |
| `"entity_id"`       | Group by Connect entity ID.                 |
| `"case_id"`         | Group by CommCare case ID (for cchq_forms). |
| `"deliver_unit_id"` | Group by delivery unit.                     |

#### `terminal_stage`

Controls what the pipeline outputs and how custom fields are structured in the row.

| Value           | Output                                                                                                                                                                                                                                    | Row shape                                                             |
| --------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------- |
| `"visit_level"` | One row per visit. Custom fields in row's `computed` dict (flattened to top-level in JSON).                                                                                                                                               | `{ username, visit_date, entity_id, weight, height, ... }`            |
| `"aggregated"`  | One row per FLW (`GROUP BY username`). Custom fields in row's `custom_fields` dict (flattened to top-level in JSON). Standard counters: total_visits, approved/pending/rejected/flagged, first/last_visit_date.                           | `{ username, total_visits, approved_visits, avg_weight, ... }`        |
| `"entity"`      | One row per entity (`GROUP BY linking_field`). Custom fields in row's `custom_fields` dict (flattened to top-level in JSON). Standard counters: total_visits, first/last_visit_date, plus a representative `username` (first per entity). | `{ entity_id, entity_name, username, total_visits, child_name, ... }` |

**Important:** In the JSON response sent to the frontend, `computed` (visit_level) and `custom_fields` (aggregated, entity) are **flattened** into the top-level row object. So in render code, you access fields directly as `row.weight`, `row.visit_count`, etc. — not as `row.computed.weight` or `row.custom_fields.visit_count`.

**Entity stage** is for analyses whose unit of interest is a tracked thing — a beneficiary case, a child, a household — rather than the worker who served them. The pipeline groups raw visits by `linking_field` and applies the same aggregation vocabulary (`first/last/sum/avg/count/...`) used at FLW stage. The status/flagged counters are dropped because they're visit-level facts; templates that need approved-counts at entity level declare them as custom `FieldComputation`s with `filter_path/filter_value`.

#### `linking_field`

Identifies the column used by the entity stage (and as a hint for visit-level dashboards). Resolution:

1. If the value matches a base column on `labs_raw_visit_cache` (`entity_id`, `username`, `deliver_unit_id`, etc.) — that column is used directly.
2. Otherwise the value must match the `name` of a `FieldComputation` declared in `fields`. The pipeline takes that field's `paths` and builds the GROUP BY expression from the JSONB extraction.

Required when `terminal_stage = "entity"`. Default is `"entity_id"`.

Example: In KMC tracking, each visit has a `beneficiary_case_id` that identifies the child. Setting `"linking_field": "beneficiary_case_id"` along with a corresponding `FieldComputation` named `beneficiary_case_id` allows the entity stage to emit one row per child:

```python
PIPELINE_SCHEMAS = [{
    "alias": "children",
    "name": "Children with KMC follow-up",
    "schema": {
        "data_source": {"type": "connect_csv"},
        "grouping_key": "username",                       # bookkeeping; entity stage uses linking_field
        "terminal_stage": "entity",
        "linking_field": "beneficiary_case_id",
        "fields": [
            {
                "name": "beneficiary_case_id",
                "paths": ["form.case.@case_id", "form.kmc_beneficiary_case_id"],
                "aggregation": "first",
            },
            # Demographics — picked from the earliest visit (first by visit_date, then visit_id)
            {"name": "child_name",   "path": "form.grp_kmc_beneficiary.child_name",   "aggregation": "first"},
            {"name": "mother_name",  "path": "form.grp_beneficiary_details.mother_name", "aggregation": "first"},
            {"name": "child_dob",    "path": "form.grp_beneficiary_details.child_dob",   "aggregation": "first"},
            # Most recent values — picked from the latest visit
            {"name": "current_weight", "path": "form.weight", "aggregation": "last"},
            {"name": "kmc_status",     "path": "form.kmc_status", "aggregation": "last"},
        ],
    },
}]
```

Output rows shape:

```json
{
  "entity_id": "case-uuid-123",
  "entity_name": "...",
  "username": "alice",
  "total_visits": 4,
  "first_visit_date": "2026-03-01",
  "last_visit_date": "2026-04-10",
  "child_name": "Asha",
  "mother_name": "Priya",
  "child_dob": "2026-02-15",
  "current_weight": "3.2",
  "kmc_status": "ongoing"
}
```

**`first` / `last` semantics at entity stage.** For each entity group, pick the value from the visit with the earliest (`first`) or latest (`last`) `visit_date`. Ties on `visit_date` are broken by `visit_id` (ASC for `first`, DESC for `last`) — so demographics from the registration visit and current values from the most recent visit are deterministic.

#### `group_by` and `groupings` — composite keys and several summaries in one pipeline

`linking_field` groups by ONE value, and a pipeline produces ONE grouping. A summary
dashboard usually needs more: totals by questionnaire, by question, by state, by worker
type, and answer types by question × state. Before these keys existed that took one
pipeline per summary (and one per state, for the per-state breakdown), each a separate
pass over the same rows. Two entity-stage keys replace them:

- **`group_by: [...]`** — a composite key: one row per distinct combination of the listed
  fields. `group_by: ["state"]` is exactly `linking_field: "state"`.
- **`groupings: {name: {...}}`** — several named groupings computed from the same rows in
  ONE request. Each takes:
  - `group_by` (required): its key fields;
  - `filters` (optional): restricts the rows THIS grouping aggregates — same keys as the
    pipeline's entity-stage `filters` (a declared field, or `status` / `flagged` /
    `date_from` / `date_to`), applied on top of the pipeline's own `filters`;
  - `fields` (optional): which of the pipeline's `fields` / `histograms` it computes
    (default: all). The pipeline's `fields` are the shared aggregation vocabulary.

Declare one or the other, not both. `terminal_stage` may be omitted (these keys imply
`"entity"`); any other stage is refused. A key is a declared field (resolved like
`linking_field`, from its `path` / `paths` / `conditional_paths`, before any transform) or a
base column such as `username` or `status`.

```python
"schema": {
    "data_source": {"type": "gdrive", "folder_id": "...", "file_pattern": "typology_classifications_*.csv"},
    "fields": [
        {"name": "topic", "path": "row.topic", "aggregation": "first"},
        {"name": "qid", "path": "row.qid", "aggregation": "first"},
        {"name": "state", "path": "row.state", "aggregation": "first"},
        {"name": "flw_type", "path": "row.flw_type", "aggregation": "first"},
        {"name": "typology_id", "path": "row.typology_id", "aggregation": "first"},
        {"name": "typology_name", "path": "row.typology_name", "aggregation": "first"},
        {"name": "basis", "path": "row.classification_basis", "aggregation": "first"},
        {"name": "n", "path": "row.qid", "aggregation": "count"},
        {"name": "clean", "path": "row.qid", "aggregation": "count",
         "filter_path": "row.classification_basis", "filter_value": "answered_clean"},
        {"name": "interviews", "path": "row.session_id", "aggregation": "count_distinct"},
    ],
    "groupings": {
        "by_topic":    {"group_by": ["topic"]},
        "by_question": {"group_by": ["qid"]},
        "by_state":    {"group_by": ["state"]},
        "by_flw_type": {"group_by": ["flw_type"]},
        "types":       {"group_by": ["qid", "typology_id", "state"],
                        "filters": {"basis": ["answered_clean"]},
                        "fields": ["n", "typology_name"]},
    },
}
```

**Output rows.** Every grouping's rows arrive in ONE list, `props.pipelines[alias].rows`,
in declaration order, each tagged with the grouping it belongs to:

```json
{"grouping": "by_state", "entity_id": "by_state:Kebbi", "state": "Kebbi",
 "total_visits": 51234, "username": "...", "first_visit_date": "...", "last_visit_date": "...",
 "n": 51234, "clean": 40012, "interviews": 812, "topic": "...", "qid": "...", ...}
{"grouping": "types", "entity_id": "types:4.12|T1|Kebbi",
 "qid": "4.12", "typology_id": "T1", "state": "Kebbi", "total_visits": 37, "n": 37, "typology_name": "Workload"}
```

- `grouping` — the grouping's name; split with
  `rows.filter(r => r.grouping === "by_state")`. A field may not be named `grouping`.
- each key field is its own column holding the group's value (not that field's
  aggregate), so `r.state` is the state the row is about. A missing value groups as `null`.
- `entity_id` — a stable row key: `<grouping>:<key values joined by |>` (null reads as
  empty). A top-level composite `group_by` has no `grouping` column and an `entity_id`
  without the prefix (`4.12|T1|Kebbi`); a single key gives exactly the `linking_field` id.
- the standard entity columns (`total_visits`, a representative `username`, `entity_name`,
  `first_visit_date` / `last_visit_date`) as on any entity row, plus the grouping's fields.
  A grouping restricted by `fields` carries only those.

On-demand sources read the same rows with `actions.queryPipelineRows(alias, {filters:
{grouping: "types", state: "Kebbi"}})` — `grouping` and every key are queryable.

**One pass.** The JSON fields every grouping needs are extracted ONCE into a temporary table
(keys, values, each field's filter and each grouping's filter as typed columns); each
grouping is then a plain `GROUP BY` over it. `pipeline_preview` reports `metadata.rows_per_grouping`
(the sample is cut across groupings); `pipeline_sql` returns the whole script as
`sql.grouped_aggregation_sql`. Results are cached like any entity result (Drive caches follow
the files' fingerprints; a program-scoped Drive source is read once for the program).

**Not supported in a grouping:** `mode_share` / `dup_share` (they are per-FLW) and
`pre_aggregate_by` — leave such fields out of the grouping's `fields`. Saving a schema whose
keys, fields or filter keys name nothing declared is refused, as are grouping names that are
not lower case.

### Field Definition Reference

```python
{
    "name": "field_name",             # REQUIRED. Name used in output rows.
    "path": "form.xpath.to.value",    # Dot-notated JSON path into form submission.
    "paths": ["form.path1", "form.path2"],  # Alternative: fallback paths (tried in order).
    "aggregation": "first",           # REQUIRED. How values are combined.
    "transform": "float",             # Optional. Value transformation before aggregation.
    "filter_path": "form.field",      # Optional. Only include rows where this path...
    "filter_value": "yes",            # ...equals this value.
    "description": "Human label",     # Optional. Documentation only.
    "default": null,                  # Optional. Default value if extraction yields null.
}
```

**`path` vs `paths`:** Use `path` (singular) when the field is always at the same JSON path. Use `paths` (plural) when the same data might be at different paths in different form versions. The engine tries each path in order and uses the first non-null value (COALESCE behavior).

```python
# Single path
{"name": "weight", "path": "form.anthropometric.child_weight", "aggregation": "first"}

# Multiple fallback paths
{
    "name": "weight",
    "paths": [
        "form.anthropometric.child_weight_visit",   # Visit form
        "form.child_details.birth_weight_reg.child_weight_reg",  # Registration form
    ],
    "aggregation": "first",
}
```

### Aggregation Types

| Aggregation      | Description                                | Output type   |
| ---------------- | ------------------------------------------ | ------------- |
| `first`          | First non-null value (chronological order) | same as input |
| `last`           | Last non-null value (chronological order)  | same as input |
| `count`          | Count of non-null values                   | int           |
| `count_unique`   | Count of distinct non-null values          | int           |
| `count_distinct` | Alias for `count_unique`                   | int           |
| `sum`            | Sum of numeric values                      | float         |
| `avg`            | Average of numeric values                  | float         |
| `min`            | Minimum value                              | same as input |
| `max`            | Maximum value                              | same as input |
| `list`           | Collect all values into a list             | list          |
| `median`         | Interpolated 50th percentile               | float         |
| `mode`           | Most frequent non-null value               | same as input |
| `mode_share`     | Share (0..1) of rows equal to the mode     | float         |
| `dup_share`      | Share (0..1) of rows whose value repeats   | float         |

> **FLW-grouping only:** `mode_share` and `dup_share` are compiled as correlated
> subqueries scoped to `(opportunity_id, username)`, so they work at FLW
> (`username`) grouping but are rejected at entity stage. Same restriction applies
> to `pre_aggregate_by`.

### Transform Types

Transforms are applied to raw extracted values **before** aggregation.

| Transform            | Description                                                                                 |
| -------------------- | ------------------------------------------------------------------------------------------- |
| `"float"`            | Parse to float. Returns `None` if not a valid number.                                       |
| `"int"`              | Parse to int (via float). Returns `None` if not valid.                                      |
| `"kg_to_g"`          | Multiply by 1000 (kilogram to gram conversion). Validates numeric first.                    |
| `"date"`             | Date parsing. Handled by the pipeline date processing.                                      |
| `"string"`           | Convert to string.                                                                          |
| `"person_name_key"`  | A keyed hash of a person's name (lower case, letters and spaces only). Same name, same key. |
| `"person_phone_key"` | A keyed hash of a phone number (last nine digits). Same number, same key.                   |
| _(omit)_             | No transform; raw string value is used.                                                     |

> **Matching people without their details:** use the two `person_*_key` transforms when a page must tell
> that two forms are about the same person. The hash is made in SQL, so the name or number is never
> returned. `linking_field` and `group_by` read the raw value before any transform, so do not point
> them at the same path.

### Conditional Field Extraction (`filter_path` / `filter_value`)

Only count or aggregate rows where a specific field matches a value. Useful for computing conditional metrics.

```python
# Count visits where danger signs were positive
{
    "name": "danger_positive_count",
    "path": "form.danger_signs_checklist.danger_sign_positive",
    "aggregation": "count",
    "filter_path": "form.danger_signs_checklist.danger_sign_positive",
    "filter_value": "yes",
}

# Count distinct cases where child is not alive
{
    "name": "deaths",
    "paths": ["form.kmc_beneficiary_case_id", "form.case.@case_id"],
    "aggregation": "count_distinct",
    "filter_path": "form.child_alive",
    "filter_value": "no",
}

# The first T2 typology name per question (first / last / list honour the filter too)
{"name": "t2_name", "path": "row.typology_name", "aggregation": "first",
 "filter_path": "row.typology_id", "filter_value": "T2"}
```

`filter_path` / `filter_value` restrict ONE field's aggregate. To restrict every row a pipeline
aggregates, use the schema's `filters` (below) — at `terminal_stage: "entity"` they are applied
before the GROUP BY, e.g. `"filters": {"state": ["Kebbi"], "basis": ["answered_clean"]}` where
`state` and `basis` are declared fields.

Field names must be lower case (`[a-z_][a-z0-9_]*`): they become SQL column aliases, and Postgres
folds upper case away, so a field named `T0` used to read back null. Saving one is refused.

### Histogram Computations

Histograms bin numeric values into ranges and produce count fields for each bin plus summary statistics.

```python
{
    "name": "muac_distribution",
    "path": "form.case.update.soliciter_muac_cm",
    "paths": ["form.case.update.soliciter_muac_cm", "form.subcase_0.case.update.soliciter_muac"],
    "lower_bound": 9.5,
    "upper_bound": 21.5,
    "num_bins": 12,
    "bin_name_prefix": "muac",
    "transform": null,
    "description": "MUAC measurement distribution",
    "include_out_of_range": true,  # Count values outside bounds in first/last bin
}
```

Produces fields like `muac_9_5_10_5_visits`, `muac_10_5_11_5_visits`, etc.

---

## 3. Discovering Field Paths

Field paths map form questions to their JSON submission structure. Getting these right is critical -- wrong paths produce empty data.

### MCP Server (Claude Code)

The CommCare MCP server provides tools to discover exact JSON paths:

1. **Get opportunity apps:**

   ```
   get_opportunity_apps(opportunity_id=874) -> { cc_domain, learn_app_id, deliver_app_id }
   ```

2. **Get app structure:**

   ```
   get_app_structure(domain, app_id) -> modules, forms, xmlns
   ```

3. **Get form JSON paths (key tool):**
   ```
   get_form_json_paths(xmlns, domain, app_id) -> [
       { json_path: "form.weight", type: "Int", label: "Weight (grams)" },
       { json_path: "form.child_info.birth_weight", type: "Decimal", label: "Birth Weight" },
       ...
   ]
   ```

Use `json_path` values directly in pipeline schema field definitions.

### Manual Path Construction

CommCare form questions map to JSON paths following these rules:

- Top-level question `weight` becomes `form.weight`
- Question inside group `anthropometric` becomes `form.anthropometric.weight`
- Nested groups: `form.group1.group2.question_id`
- Case properties: `form.case.update.property_name`
- Case ID: `form.case.@case_id`

### Common Meta Paths

| Path                          | Description                            |
| ----------------------------- | -------------------------------------- |
| `form.meta.timeEnd`           | Submission timestamp                   |
| `form.meta.instanceID`        | Unique form submission ID              |
| `form.meta.location.#text`    | GPS coordinates (lat lon alt accuracy) |
| `form.meta.appVersion`        | CommCare app version string            |
| `form.meta.app_build_version` | App build version number               |
| `form.case.@case_id`          | CommCare case ID                       |
| `form.case.update.*`          | Case property updates                  |
| `form.@name`                  | Form name                              |
| `metadata.location`           | Alternative GPS location path          |

---

## 4. Render Code Contract

The render code is a JSX string that defines a React function component. It is transpiled at runtime by Babel standalone and evaluated in the browser.

### Function Signature

```javascript
function WorkflowUI({ definition, instance, workers, pipelines, links, actions, onUpdateState })
```

### Constraints

- The function **must** be named `WorkflowUI` (not a variable assignment)
- Use `var` for all variable declarations (`const` and `let` work in modern browsers but `var` is the safest choice for Babel standalone + eval)
- No imports -- only `React` is available as a global
- CDN libraries available via `window`: Chart.js 4.4.0 (`window.Chart`), chartjs-adapter-date-fns 3.0.0, Leaflet 1.9.4 (`window.L`), Mapbox GL 3.13.0 (`window.mapboxgl`)
- **Shared map components** for drawing CommCare / microplan data on a Mapbox map: `window.ConnectMap` (boundaries, points, survey pins), `window.PlanLayers` (the canonical microplan plan layers — work areas, PSU hulls, sample pins, footprints), and `window.MicroplansMapPanel` (the docked Layers toggle panel). **Use these instead of hand-rolling layer paint or toggles** — they are the same definitions the plan editor uses, so a render draws a plan identically. See [§4a Shared map components](#4a-shared-map-components-connectmap--planlayers).
- **Shared report library — style every report with it.** `window.LabsReport` is the house look of the indicator reports (white `rounded-xl` cards, indigo accents, tabular numbers): page chrome, headline tiles, scorecards, charts, benchmarks, and scenario inputs. **Start a new render from these components, not from hand-written Tailwind** — a report built from them looks like every other report and picks up improvements on deploy. See [§4c Shared report library](#4c-shared-report-library-windowlabsreport).
- **Shared runner UI primitives** for panels reused across templates: `window.LabsAudit` (the per-FLW "Audit results by field worker" breakdown). **Call these instead of re-inlining the markup** — they're static, tested components editable in the repo (`connect_labs/static/js/`), so every consumer stays identical. See [§4b Shared runner UI primitives](#4b-shared-runner-ui-primitives-windowlabsaudit).
- Tailwind CSS classes are available for styling — **but only classes the deployed stylesheet contains.** render_code lives in the database, so Tailwind never scans it; a class nothing on disk uses is purged and fails silently (a transparent bar, a zero-height wrapper, text left near-black), and it applies to sizing and layout utilities as much as colours (#1294). `tailwind/safelist-generated.txt` guarantees the colour palette and spacing scale, and every render_code write returns a warning naming any class the built stylesheet lacks (`workflow/render_code_lint.py`) — read it. For a size that must hold, use an inline `style={{...}}`, which no purge can remove.
- **A successful render_code write is not a compile check.** The server only rejects empty or oversized code (`_validate_render_code`); Babel compiles it in the browser, so a syntax error shows up as a blank "Render error" page, not as a failed write. Load the page after every write. A classic: a JSX comment `{/* ... */}` placed directly inside a ternary's parenthesised branch, before the single root element, parses as an object literal — comments are only legal in JSX children position.
- All React hooks are accessed via `React.useState`, `React.useEffect`, `React.useMemo`, `React.useRef`, `React.useCallback`

### Saving render code: versions, history, rollback

Every save of a workflow's or a page's render code is a **version** (`workflow/render_code_versions.py`): an immutable `workflow_render_code_version` record with its number, author, time, note (why), source (which path saved it) and sha256, beside the `workflow_render_code` record the runner reads. Nothing is overwritten; a workflow saved before history existed records its live code as a `baseline` version on its first save.

- **Every save names the version it was based on** (`expected_version`): the run page's editor, `workflow_update_render_code`, `workflow_patch_render_code`, `personal_page_update`. A save based on an older version is refused (`VERSION_CONFLICT`, HTTP 409), never written over someone else's change. Re-read, apply your change again.
- **Say why** with `note`: it is kept in the history.
- **History:** `workflow_render_code_history` (`number` for one version's code), `personal_page_history`, or `GET /labs/workflow/api/<id>/render-code/versions/[?number=N]`.
- **Rollback** makes an earlier version live as a NEW version that copies it (`restores_version` says which), so a rollback can itself be rolled back: `workflow_rollback_render_code`, `personal_page_rollback`, or `POST /labs/workflow/api/<id>/render-code/rollback/ {to_version, expected_version, note}`. It passes the same write-time check as a save.
- A workflow that FOLLOWS a template renders the template, so its stored copy is neither saved nor rolled back here: edit and publish the template (§12, which has its own versions).

### Props Reference

| Prop            | Type                             | Description                                                                          |
| --------------- | -------------------------------- | ------------------------------------------------------------------------------------ |
| `definition`    | `WorkflowDefinition`             | Workflow config: `name`, `description`, `statuses[]`, `config`, `pipeline_sources[]` |
| `instance`      | `WorkflowInstance`               | Current run: `id`, `definition_id`, `opportunity_id`, `status`, `state`              |
| `workers`       | `WorkerData[]`                   | Workers: `username`, `name`, `visit_count`, `last_active`, `phone_number`            |
| `pipelines`     | `Record<string, PipelineResult>` | Pipeline data keyed by alias                                                         |
| `links`         | `LinkHelpers`                    | URL builders: `links.auditUrl(params)`, `links.taskUrl(params)`                      |
| `actions`       | `ActionHandlers`                 | Action methods (see Section 5)                                                       |
| `onUpdateState` | `(newState) => Promise<void>`    | Merge-save instance state                                                            |

### 4a. Shared map components (ConnectMap & PlanLayers)

The render runtime loads two shared Mapbox-GL modules on `window`. They exist so a
workflow render draws CommCare / microplan data **the same way the rest of the app
does** — don't re-implement layer paint by hand; call these.

> How to discover what's available: this section is the canonical list. It's served
> verbatim by the `workflow_authoring_guide` MCP tool, so any AI authoring a template
> sees it alongside the rest of the contract. When a new shared component is added to
> the runtime (`templates/workflow/run.html`), it is documented here.

**`window.ConnectMap`** — generic CommCare map helpers (`static/maps/connect_map.js`):

| Method                                        | Purpose                                    |
| --------------------------------------------- | ------------------------------------------ |
| `createMap(el, opts)`                         | init a Mapbox map (`{center,zoom,style}`)  |
| `isAvailable(map)`                            | `false` if the map could not start (below) |
| `bounds(geojson)` / `fit(map, geojson, pad)`  | compute / fit viewport                     |
| `boundary(map, id, fc, opts)`                 | admin-boundary fill+line(+label) layers    |
| `points(map, id, fc, opts)`                   | dense point layer (e.g. delivery visits)   |
| `pins(map, id, fc, opts)`                     | survey pins coloured by a boolean property |
| `setSource(map, id, fc)` / `remove(map, ids)` | upsert source / tear down                  |

**When the browser will not start WebGL, `createMap` does not throw.** Browsers
sometimes refuse a WebGL context (after a GPU reset, with too many maps open, on a
blocklisted driver), and Mapbox GL then throws `Failed to initialize WebGL.` from its
constructor -- which, uncaught, takes down the whole render, every table and chart
with it. `createMap` catches that one failure, draws a small panel in `el` reading
_"Map unavailable — this browser couldn't start WebGL. Reload the page to try
again."_, and returns an inert stand-in map: every method (`on`, `addControl`,
`getSource(id).setData`, `getCanvas().style`, `setPaintProperty`, `remove`, ...) is a
no-op, `'load'` never fires, and the `ConnectMap` and `PlanLayers` drawers do nothing
with it. So the usual `createMap` → `map.on('load', ...)` code needs no guard and the
rest of the page draws -- **as long as that rest is not drawn inside the map's
`'load'` callback**, which never runs on the stand-in. Draw tables, charts and counts
outside `map.on('load', ...)`; keep only map layers in it. Check
`ConnectMap.isAvailable(map)` when you have something better to show instead (e.g. a
table of the same points). Any other error
from the constructor (a bad container, a bad option) still throws. **Use
`createMap` rather than `new mapboxgl.Map(...)`** -- a direct constructor call gets
none of this.

**`window.PlanLayers`** — the canonical **microplan plan layers** (`static/maps/plan_layers.js`).
These are the exact paint/source definitions the plan editor uses, so a render shows a
plan identically. Each drawer is idempotent (upsert source, add layers if absent) and
returns its layer ids; interactivity is the caller's job.

| Method                  | Draws                                    | Data shape (`opts.data` = FeatureCollection)                   |
| ----------------------- | ---------------------------------------- | -------------------------------------------------------------- |
| `workAreas(map, opts)`  | territory polygons (`wa-fill`/`wa-line`) | Polygon features w/ `{id, status, fill, outline}`              |
| `hulls(map, opts)`      | PSU / cluster hulls, two-arm             | Polygon features w/ `{arm: 'intervention'\|'comparison'}`      |
| `pins(map, opts)`       | sampled household pins                   | Point features w/ `{arm, sample_type: 'primary'\|'alternate'}` |
| `footprints(map, opts)` | building footprints                      | Polygon (fill) or Point (centroid dot) features                |
| `remove(map, ids)`      | tear down                                | —                                                              |

Common `opts`: `data` (FeatureCollection), `src` (source id), and overrides like
`armProp` / `colors` / `typeProp` so the same paint can run over differently-tagged data.
`footprints` additionally takes `armProp` (arm-colour instead of amber) and
`splitByType: true` (encode `typeProp`, default `sample_type`: **primary → solid fill,
alternate → dashed outline** — the polygon analogue of the pins' solid/hollow split),
plus `fillId` / `altLineId` / `dotsId` to namespace its layers.

**`window.MicroplansMapPanel`** — the docked **Layers panel** the plan editor uses
(`static/microplans/map_panel.js`): `create({ map, mount, tabs })` → `registerLayer({ id,
label, color, badge, meta, onToggle })`. Reuse it instead of hand-rolling layer toggles so
the selector chrome matches the plan UI. Pass `tabs: ['layers']` to drop the Inspect tab
when there's nothing to inspect. Each layer's `onToggle(on, handle)` drives your draw;
`handle.setMeta(text)` updates the row (e.g. a lazy-loaded count); `setEnabled(true, false)`
sets a default-on layer without firing the callback.

**Drawing a saved plan** (work areas + arm wards) from its JSON — fetch the plan API
(`/microplans/program/<program_id>/plan/<plan_id>/`, which returns `work_areas`,
`input_areas`, `psu_hulls`, `sampling_stats`) and hand each piece to `PlanLayers`:

```javascript
var map = window.ConnectMap.createMap(el, { center: [lng, lat], zoom: 10 });
fetch('/microplans/program/' + programId + '/plan/' + planId + '/')
  .then(function (r) {
    return r.json();
  })
  .then(function (plan) {
    // arm-coloured study wards from the plan's input_areas
    var wards = {
      type: 'FeatureCollection',
      features: (plan.input_areas || []).map(function (a) {
        return {
          type: 'Feature',
          geometry: a.geometry,
          properties: { arm: a.arm || 'intervention' },
        };
      }),
    };
    window.PlanLayers.hulls(map, { data: wards });
    // the sampled work-area footprints
    var was = {
      type: 'FeatureCollection',
      features: (plan.work_areas || []).map(function (w) {
        return {
          type: 'Feature',
          geometry: w.geometry,
          properties: {
            id: w.id,
            status: 'ACTIVE',
            fill: '#6366f1',
            outline: '#4338ca',
          },
        };
      }),
    };
    window.PlanLayers.workAreas(map, { data: was });
  });
```

### 4b. Shared runner UI primitives (window.LabsAudit)

Some panels are rendered **identically in more than one template** (and sometimes
in the `pages` cards surface too). Those live as **static, versioned,
unit-tested JS primitives** loaded on the runner page, and render code **calls**
them instead of re-inlining the markup. This is the same pattern as the shared
map components above — a small "runner UI kit" on `window.*`.

**These primitives ARE editable — you just edit the component source file in the
repo (in Claude Code, like everything else), and it ships on the next deploy.**
They are static (not live-editable via the MCP `update_render_code` path) on
purpose: that's what keeps every consumer byte-identical. **Do not copy a
primitive's markup back into a template's `render_code`** — extend the primitive
so all surfaces move together. When should something become a primitive? When it
is (a) rendered identically in 2+ places, (b) stable, and (c) worth a unit test.
One-off template layout stays in `render_code`.

**`window.LabsAudit`** — the **per-FLW audit breakdown** ("Audit results by field
worker": each field worker's MUAC + Other audit lines with pass/fail/pending/AI
counts, deep-linking to the bulk review screen). Source:
`connect_labs/static/js/labs_audit_breakdown.js` (tests:
`labs_audit_breakdown.test.js`). Consumed by `weekly_dual_track_audit` (the
opp-level run), `program_audit_creator` (each per-opp row expands to it), and the
`flw_audit_breakdown` pages card.

```javascript
// Render the breakdown (returns a React element; it self-manages collapse):
window.LabsAudit.renderFlwBreakdown(React, {
  sessions,            // array from the /audit/api/workflow/<run_id>/sessions/ endpoint
  oppNames,            // optional { "<opp_id>": "Display name" }
  workflowRunId,       // for the bulk-review deep links
  loading,             // optional: show a spinner instead of "no sessions"
  title,               // optional: null hides the "Audit results by field worker" header
});

// Lazy-fetch a run's sessions across one or more opps (merged, de-duped):
window.LabsAudit.fetchSessions(workflowRunId, [oppId1, oppId2]).then(function (sessions) { ... });
```

### 4c. Shared report library (window.LabsReport)

The component library behind the KMC and generic indicator reports, published on
`window.LabsReport` by the runner (source: `components/workflow/report/`, contract
tests: `report.test.js`). Any render — template-following, forked, or written live
through MCP — can call it. Same rules as §4b: components take plain data and
callbacks and never fetch; a shipped prop is never renamed (a breaking change is a
new name); `VERSION` rises with every addition, so a render can check
`R.VERSION >= n` before using something newer than the deployed bundle.

**If your render needs a look the library lacks, add it to the library** (with a
test) rather than styling it inline — that is how the styles stay reusable.

```javascript
var R = window.LabsReport;
```

| Need                                                                | Use                                                                                                   |
| ------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------- |
| Page top: title, "as of", badges, actions                           | `R.ReportHeader`, `R.Pill`, `R.Button`                                                                |
| Sections                                                            | `R.Card` (`padded={false}` for tables), `R.SectionTitle`, `R.Tabs`                                    |
| Status / empty / error / loading                                    | `R.Notice` (`tone`: info, warn, error, muted; `onRetry`), `R.Loading`                                 |
| Headline indicator tiles (banded cells)                             | `R.HeadlineTiles`                                                                                     |
| Headline tiles for formatted or modelled figures (ranges, currency) | `R.StatTiles` (VERSION 4)                                                                             |
| Banded table cells, legend, sorting                                 | `R.ScoreCell`, `R.ScorecardLegend`, `R.useTableSort`                                                  |
| Trends and activity                                                 | `R.TrendCard`, `R.WeeklyActivityCard`                                                                 |
| Peer / organisation comparison                                      | `R.PeerCard`, `R.RankedBars`, `R.MiniRankBars`                                                        |
| Formatting and bands                                                | `R.fmtValue`, `R.nCount`, `R.dateLbl`, `R.BAND_CLS`, `R.BAND_TEXT`, `R.bandColour`                    |
| Assumption inputs the reader changes                                | `R.Field` (label + control + source hint), `R.NumberField`, `R.RangeField`, `R.Segmented` (VERSION 4) |
| A modelled low–high range against threshold lines                   | `R.RangeStrip`, `R.stripPos`, `R.rangeText` (VERSION 4)                                               |

`NumberField` / `RangeField` hand back the raw string typed, so a half-typed value
survives a render; parse it in the page. Pass `edited` to mark a value that differs
from its sourced default. Worked example of the scenario pieces: the KMC
cost-effectiveness explorer (workflow 6627 on the synthetic KMC set).

### Pipeline Data Access

Pipeline data is keyed by alias. Each pipeline result has `rows` (array) and `metadata` (object).

```javascript
// Access visit-level pipeline
var visitData = pipelines?.visits?.rows || [];
// Each row (visit_level): { username, visit_date, entity_id, weight, height, ... }

// Access aggregated pipeline
var metrics = pipelines?.metrics?.rows || [];
// Each row (aggregated): { username, total_visits, approved_visits, avg_weight, ... }

// Check metadata
var rowCount = pipelines?.visits?.metadata?.row_count || 0;
var fromCache = pipelines?.visits?.metadata?.from_cache;
var pipelineName = pipelines?.visits?.metadata?.pipeline_name;
```

**Custom fields are flattened into the top-level row object.** Access them directly:

```javascript
// Correct -- fields are at top level
var weight = row.weight;
var caseId = row.beneficiary_case_id;

// Wrong -- these nested paths do not exist in frontend JSON
var weight = row.computed.weight; // NO
var count = row.custom_fields.count; // NO
```

### On-demand pipeline sources and `actions.queryPipelineRows`

By default every pipeline source is streamed to the page on load: all its rows, for every
opportunity, into `pipelines[alias].rows`. For a pipeline too big for that — workflow 23765's
answers pipeline was 173k rows of free text, a 27 s load and ~435 MB of browser heap, to read one
question's answers at a time — mark the source **on demand**:

```text
workflow_add_pipeline_source(workflow_id=..., opportunity_id=..., pipeline_id=..., alias="answers",
                             load="on_demand")          # load="eager" switches it back
```

The source entry then carries `"load": "on_demand"` (re-pointing an alias without `load` keeps
it; `workflow_get` reports each source's `load`). The page no longer runs or ships it:
`pipelines.answers` is `{rows: [], metadata: {on_demand: true, ...}}`. (If an eager pipeline JOINs
it, it still runs to fill that join's cache, but its rows are still withheld.)

Render code asks for the rows it needs, filtered and paged **in SQL** on the server:

```javascript
var res = await actions.queryPipelineRows('answers', {
  filters: { qid: '4.12', state: ['Kebbi', 'Kano'] }, // value or any-of list; null = missing
  search: { text: 'drugs', fields: ['answer'] }, // case-insensitive substring; a bare
  // string searches every declared field
  order_by: ['-visit_date', 'state'], // '-' = descending
  limit: 50, // 1-500, default 100
  offset: 0,
  opportunity_id: 1251, // which opportunity, for a multi-opp workflow (else optional)
  onStatus: function (msg) {
    setStatus(msg);
  }, // progress while a cold cache warms
});
// res = { rows: [...same row shape as pipelines[alias].rows...], total: 133, limit: 50, offset: 0 }
```

- **Fields:** filters, search and order_by may name the pipeline's declared fields and the stage's
  base columns (visit: `id`, `username`, `visit_date`, `status`, `flagged`, `entity_id`,
  `entity_name`, ...; entity: `entity_id`, `username`, `total_visits`, `first_visit_date`, ...;
  aggregated: `username`, `total_visits`, `approved_visits`, ...). Anything else is refused with a
  400 naming the valid fields. JSON-field values compare as text (`3` matches a stored `3`,
  `true` a stored boolean); ordering a JSON field orders by its JSON value (numbers numerically).
- **Works on any terminal stage** (visit, entity, aggregated) — it reads that stage's cache.
- **Access:** the same gates as the page stream: signed in, the workflow readable in your scope and
  spanning the opportunity, the alias one of its sources, and for a Drive pipeline its own stamp
  plus your membership (for a program-scoped Drive pipeline: membership of the program's managing
  organization, and no `opportunity_id` is needed — see
  [Program-scoped Drive sources](#program-scoped-drive-sources)).
- **A cold cache** is filled the normal way (the pipeline runs as it would on page load), but in
  a background task so it cannot hit the 60 s request timeout. The endpoint answers 202
  `warming`, and the action polls until the rows are ready (up to `timeoutMs`, default 10 min),
  then resolves. It rejects with an `Error` on any failure (bad field, no access, the build
  failed).
- **Endpoint:** `POST /labs/workflow/api/<workflow_id>/pipeline-query/?opportunity_id=<scope>`
  with body `{alias, filters?, search?, order_by?, limit?, offset?, opportunity_id?}` →
  `{status: "ready", rows, total, limit, offset}` | 202 `{status: "warming"}` |
  `{status: "error", error}`.

Typical shape: a few small entity-stage summary pipelines (streamed — the overview) plus the big
visit-level pipeline on demand, read a question at a time when the user opens one.

### Built-in Row Fields

Visit-level rows always include: `username`, `visit_date`, `entity_id`, `entity_name`.

Aggregated rows always include: `username`, `total_visits`, `approved_visits`, `pending_visits`, `rejected_visits`, `flagged_visits`, `first_visit_date`, `last_visit_date`.

All custom fields from your schema are flattened in alongside these.

### State Management

Instance state persists across page loads. `onUpdateState` performs a merge (not a replace).

State is server-side and nothing resets it. A click that writes state (a per-worker review status, a task created from the page) is still there on the next load, and most templates offer no way back — so a scripted walkthrough or demo that performs such a click consumes its own precondition. Reset it out of band before each take: POST `{"state": {...}}` to `/labs/workflow/api/run/<run_id>/state/` (`update_state_api`). That endpoint also MERGES top-level keys, so write each key back to its starting value rather than omitting it; it answers 409 once the run is completed. Labs keeps the CSRF token in the session (`CSRF_USE_SESSIONS`), so there is no `csrftoken` cookie — send the page's `csrfmiddlewaretoken` as `X-CSRFToken`.

```javascript
// Save state (merges with existing state)
await onUpdateState({
  worker_states: {
    ...workerStates,
    [username]: { status: 'reviewed', notes: 'Looks good' },
  },
});

// Read state
var workerStates = instance.state?.worker_states || {};
var periodStart = instance.state?.period_start;
```

### Link Helpers

```javascript
// Generate audit creation URL
var auditLink = links.auditUrl({ username: worker.username, count: 5 });
var auditLink = links.auditUrl({
  usernames: 'user1,user2',
  count: 10,
  audit_type: 'random',
  start_date: '2026-01-01',
  end_date: '2026-03-01',
  title: 'Weekly Review',
  tag: 'performance',
  auto_create: true,
});

// Generate task creation URL
var taskLink = links.taskUrl({
  username: worker.username,
  title: 'Follow up on missed visits',
  description: 'Worker has 3 missed visits this week',
  priority: 'high',
});
```

---

## 5. Actions API

All action methods are available on the `actions` prop. They make API calls to the Labs backend.

### Task Management

```javascript
// Create a task programmatically
var result = await actions.createTask({
  username: 'worker123', // Required
  title: 'Follow up needed', // Required
  description: '...', // Optional
  priority: 'medium', // Optional: "low" | "medium" | "high"
  flw_name: 'Worker Name', // Optional: display name
});
// Returns: { success: boolean, task_id?: number, error?: string }

// Open task creation form in new tab
actions.openTaskCreator({
  username: 'worker123',
  title: 'Follow up needed',
  description: '...',
  priority: 'high',
  workflow_instance_id: instance.id,
});
// Returns: void (opens new browser tab)

// Open several labs pages at once, each in a new tab, from ONE click
// (a demo launcher's "Open all"). At most 12; any link a page may not open
// refuses the whole set. Browsers allow one pop-up per click unless the person
// allows pop-ups for labs: say so beside the button.
actions.openTabs(['/labs/marketplace/', '/labs/pulse/v/nightmap/']);

// Get task details
var task = await actions.getTaskDetail(taskId);
// Returns: task object or { success: false, error: string }

// Update a task
var updated = await actions.updateTask(taskId, {
  status: 'completed',
  notes: 'Done',
});
// Returns: updated task object or { success: false, error: string }
```

### Audit Creation

```javascript
// Create an audit asynchronously (returns task_id for progress tracking)
var result = await actions.createAudit({
  opportunities: [{ id: 874, name: 'My Opportunity' }],
  criteria: { count: 5, audit_type: 'random' },
  visit_ids: [1, 2, 3], // Optional: pre-selected visit IDs
  flw_visit_ids: { user1: [1, 2] }, // Optional: per-FLW visit IDs
  template_overrides: { start_date: '...' }, // Optional: override template values
  workflow_run_id: instance.id, // Optional: link to workflow run
  ai_agent_id: 'agent_name', // Optional: run AI review after creation
});
// Returns: { success: boolean, task_id?: string, error?: string }

// Poll audit status
var status = await actions.getAuditStatus(taskId);
// Returns: { status, message?, current_stage?, total_stages?, stage_name?,
//            processed?, total?, result?, error? }

// Stream audit progress (poll-first — see §11). Holds no connection by default;
// the SSE stream is the opt-in low-latency transport.
var cleanup = actions.streamAuditProgress(
  taskId,
  function onProgress(data) {
    // data: { status, message?, current_stage?, total_stages?, stage_name?, processed?, total? }
  },
  function onComplete(result) {
    // result: { success?, template_id?, sessions?, total_visits?, total_images?, error? }
  },
  function onError(error) {
    // error: string
  },
);
// Returns: cleanup function. Call cleanup() to stop polling / close the stream.

// Cancel a running audit
var result = await actions.cancelAudit(taskId);
// Returns: { success: boolean, error?: string }
```

### Job Management

Jobs are long-running backend computations (e.g., a programme audit rollup).
**Before wiring live progress, read [§11 Long-running job progress](#11-long-running-job-progress).**
`streamJobProgress` is now poll-first (holds no connection); the SSE stream is opt-in.

```javascript
// Start a job
var result = await actions.startJob(instance.id, {
  job_type: 'audit_par_rollup',
  params: {/* job-specific parameters */},
  records: [/* optional data records */],
});
// Returns: { success: boolean, task_id?: string, error?: string }

// Stream job progress (poll-first — see §11). The SSE stream is opt-in.
var cleanup = actions.streamJobProgress(
  taskId,
  function onProgress(data) {
    // data: { status, current_stage?, total_stages?, stage_name?, processed?, total?, message? }
  },
  function onItemResult(item) {
    // item: individual result row for real-time updates
  },
  function onComplete(results) {
    // results: full computation results
  },
  function onError(error) {
    // error: string
  },
  function onCancelled() {
    // Job was cancelled
  },
);
// Returns: cleanup function

// Cancel a running job
var result = await actions.cancelJob(taskId, instance.id);
// Returns: { success: boolean, error?: string }

// Delete a workflow run and all its results
var result = await actions.deleteRun(instance.id);
// Returns: { success: boolean, error?: string }
```

### OCS (Open Chat Studio) Integration

```javascript
// Check if OCS is connected
var status = await actions.checkOCSStatus();
// Returns: { connected: boolean, login_url?: string, error?: string }

// List available OCS bots
var bots = await actions.listOCSBots();
// Returns: { success: boolean, bots?: [{ id, name, version? }], needs_oauth?: boolean, error?: string }

// Create a task and initiate OCS session in one call
var result = await actions.createTaskWithOCS({
  username: 'worker123',
  title: 'AI Outreach',
  ocs: {
    experiment: 'bot_experiment_id',
    prompt_text: 'Hello, this is a follow-up...',
  },
});
// Returns: { success, task_id?, error?, ocs?: { success, message?, error? } }

// Initiate OCS session on existing task
var result = await actions.initiateOCSSession(taskId, {
  identifier: 'worker123',
  experiment: 'bot_experiment_id',
  prompt_text: '...',
  platform: 'connect_labs', // Optional, default
  start_new_session: true, // Optional, default true
});
// Returns: { success: boolean, message?: string, error?: string }
```

### MBW-Specific Actions

```javascript
// Save a worker assessment result
var result = await actions.saveWorkerResult(instance.id, {
  username: 'worker123',
  result: 'eligible_for_renewal', // or "probation" | "suspended" | null
  notes: 'Good performance',
});
// Returns: { success, worker_results?, progress?: { percentage, assessed, total }, error? }

// Complete the workflow run
var result = await actions.completeRun(instance.id, {
  overall_result: 'completed',
  notes: 'All workers reviewed',
});
// Returns: { success, status?, overall_result?, error? }
```

### AI Transcript Actions

```javascript
// Get AI conversation transcript for a task
var transcript = await actions.getAITranscript(taskId, sessionId, refresh);
// Returns: transcript object

// List AI sessions for a task
var sessions = await actions.getAISessions(taskId);
// Returns: sessions list

// Save AI transcript data
var result = await actions.saveAITranscript(taskId, data);
// Returns: result object
```

---

## 6. Common UI Patterns

Reusable code snippets for common workflow UI elements. All examples use `var` declarations and access React via the global.

### KPI Summary Cards

```javascript
var stats = React.useMemo(
  function () {
    var total = workers.length;
    var reviewed = workers.filter(function (w) {
      return workerStates[w.username]?.status !== 'pending';
    }).length;
    return { total: total, reviewed: reviewed };
  },
  [workers, workerStates],
);

return (
  <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
    <div className="bg-white p-4 rounded-lg shadow-sm">
      <div className="text-3xl font-bold text-gray-900">{stats.total}</div>
      <div className="text-gray-600">Total Workers</div>
    </div>
    <div className="bg-green-50 p-4 rounded-lg shadow-sm border border-green-200">
      <div className="text-3xl font-bold text-green-700">{stats.reviewed}</div>
      <div className="text-gray-600">Reviewed</div>
    </div>
  </div>
);
```

### Status Badge Color Map

```javascript
var colorMap = {
  gray: 'bg-gray-100 text-gray-800',
  green: 'bg-green-100 text-green-800',
  yellow: 'bg-yellow-100 text-yellow-800',
  blue: 'bg-blue-100 text-blue-800',
  red: 'bg-red-100 text-red-800',
  purple: 'bg-purple-100 text-purple-800',
  orange: 'bg-orange-100 text-orange-800',
  pink: 'bg-pink-100 text-pink-800',
};

var getStatusColor = function (statusId) {
  var status = definition.statuses.find(function (s) {
    return s.id === statusId;
  });
  return colorMap[status?.color] || colorMap.gray;
};
```

### How report data loads

**A read answers from the cache, or it says a fill is under way. It never fills.** A cold read queues one Celery task and answers 202; the reader asks again until it has the data. The design is `docs/superpowers/specs/2026-11-03-one-loading-path-design.md`, and `workflow/cache_warm.py` has the protocol.

Render code needs none of this. The runner loads a page's pipelines into the `pipelines` prop, and in the sandbox `fetch` just takes as long as the fill takes, with the host's progress strip above the frame. To read rows yourself, `fetch` `pipeline-rows/`, or use `actions.queryPipelineRows` for an on-demand source. `pipeline-data/stream/` and `pipeline-rows/stream/` keep working for renders that already open them (`window.WORKFLOW_API_ENDPOINTS.streamPipelineData`). They relay the same read as events, so don't write new code against them.

### Chart.js (window.Chart)

```javascript
var chartRef = React.useRef(null);
var chartInstance = React.useRef(null);

React.useEffect(
  function () {
    if (!chartRef.current || !window.Chart) return;
    if (chartInstance.current) chartInstance.current.destroy();

    chartInstance.current = new window.Chart(chartRef.current, {
      type: 'line',
      data: {
        labels: dates,
        datasets: [
          {
            data: values,
            label: 'Weight (g)',
            borderColor: '#3b82f6',
            tension: 0.1,
          },
        ],
      },
      options: { responsive: true, maintainAspectRatio: false },
    });
    return function () {
      if (chartInstance.current) chartInstance.current.destroy();
    };
  },
  [dates, values],
);

// In JSX:
// <div style={{height: '300px'}}><canvas ref={chartRef}></canvas></div>
```

### Leaflet Map (window.L)

```javascript
var mapRef = React.useRef(null);
var mapInstance = React.useRef(null);

React.useEffect(
  function () {
    if (!mapRef.current || !window.L || mapInstance.current) return;
    mapInstance.current = window.L.map(mapRef.current).setView([lat, lng], 13);
    window.L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {
      attribution: '&copy; OpenStreetMap',
    }).addTo(mapInstance.current);
    window.L.marker([lat, lng]).addTo(mapInstance.current);
    return function () {
      if (mapInstance.current) {
        mapInstance.current.remove();
        mapInstance.current = null;
      }
    };
  },
  [lat, lng],
);

// In JSX:
// <div ref={mapRef} style={{height: '300px', width: '100%'}}></div>
```

### Sortable Table with Filters

```javascript
var _sortBy = React.useState('name');
var sortBy = _sortBy[0];
var setSortBy = _sortBy[1];
var _filterStatus = React.useState('all');
var filterStatus = _filterStatus[0];
var setFilterStatus = _filterStatus[1];

var displayWorkers = React.useMemo(
  function () {
    var filtered = workers;
    if (filterStatus !== 'all') {
      filtered = workers.filter(function (w) {
        return (workerStates[w.username]?.status || 'pending') === filterStatus;
      });
    }
    return filtered.slice().sort(function (a, b) {
      if (sortBy === 'name')
        return (a.name || a.username).localeCompare(b.name || b.username);
      if (sortBy === 'visits') return b.visit_count - a.visit_count;
      return 0;
    });
  },
  [workers, workerStates, filterStatus, sortBy],
);
```

### Destructuring State Hook (var-compatible)

Since `const [x, setX] = React.useState(...)` requires `const`, use this pattern:

```javascript
var _state = React.useState(initialValue);
var myValue = _state[0];
var setMyValue = _state[1];
```

---

## 7. Building from External Specs

Process for turning an indicator document or monitoring framework into a workflow template.

### Step 1: Analyze the Source Document

Identify:

- **Indicators** -- what data points are tracked (counts, rates, averages)
- **Grouping** -- per-worker, per-beneficiary, per-facility
- **Time dimension** -- single snapshot vs. longitudinal tracking
- **Visualization needs** -- tables, charts, maps, KPI cards

### Step 2: Map Indicators to CommCare Form Fields

- Use MCP `get_form_json_paths` (Claude Code) or manually inspect CommCare HQ
- Each indicator typically maps to one pipeline field with an aggregation
- Example: "% of visits with danger signs" requires a `count` field with `filter_path`/`filter_value` and a total `count` field

### Step 3: Choose terminal_stage

| Need                                             | terminal_stage                          | Example                                                        |
| ------------------------------------------------ | --------------------------------------- | -------------------------------------------------------------- |
| Per-visit detail (timelines, individual records) | `visit_level`                           | KMC child timeline                                             |
| Per-worker summaries (scorecards, rankings)      | `aggregated`                            | Performance review                                             |
| Both                                             | Use two pipelines with different stages | KMC FLW flags (aggregated metrics + visit-level weight series) |

### Step 4: Write PIPELINE_SCHEMAS

Map each indicator to a field with the correct path, aggregation, and transform. Use `linking_field` when grouping visits by beneficiary/case.

### Step 5: Design RENDER_CODE

Match visualization to indicator type:

- Counts/rates -> KPI cards
- Per-worker metrics -> sortable tables
- Time series -> Chart.js line/bar charts
- Geographic data -> Leaflet maps
- Per-entity longitudinal data -> drill-down views (list -> detail)

### Step 6: Validate

- Test with `?edit=true` URL parameter to see the pipeline editor
- Check browser console for Babel transpilation errors
- Verify pipeline data rows are non-empty

### Common Indicator-to-Field Mappings

| Indicator Type             | Pipeline Field Pattern                                                                                                                            |
| -------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------- |
| Count of visits            | `{ "name": "visit_count", "path": "form.meta.instanceID", "aggregation": "count" }`                                                               |
| Last visit date            | `{ "name": "last_visit", "path": "form.meta.timeEnd", "aggregation": "last" }`                                                                    |
| Average numeric            | `{ "name": "avg_weight", "path": "form.weight", "aggregation": "avg", "transform": "float" }`                                                     |
| Yes/No rate numerator      | `{ "name": "yes_count", "path": "form.field", "aggregation": "count", "filter_path": "form.field", "filter_value": "yes" }`                       |
| Unique entities            | `{ "name": "unique_cases", "path": "form.case.@case_id", "aggregation": "count_unique" }`                                                         |
| Weight in grams (from kg)  | `{ "name": "weight_g", "path": "form.weight_kg", "aggregation": "last", "transform": "kg_to_g" }`                                                 |
| GPS location               | `{ "name": "gps", "path": "form.meta.location.#text", "aggregation": "first" }`                                                                   |
| Distinct cases with filter | `{ "name": "deaths", "paths": ["form.case.@case_id"], "aggregation": "count_distinct", "filter_path": "form.child_alive", "filter_value": "no" }` |

---

## Validation Checklist

Before deploying a new template:

- [ ] Template `key` is unique (check existing templates in `__init__.py`)
- [ ] All field `path`/`paths` values verified via MCP or manual CommCare inspection
- [ ] `terminal_stage` matches your data access pattern (visit_level for per-visit, aggregated for per-group)
- [ ] `linking_field` set if doing visit_level with entity grouping by a computed field
- [ ] `data_source.type` is correct: `connect_csv` for Connect data, `cchq_forms` for HQ forms, `gdrive` for Drive files (saved by Dimagi staff)
- [ ] `RENDER_CODE` uses `var` declarations (not `const`/`let`) for maximum compatibility
- [ ] `RENDER_CODE` function is named `WorkflowUI` (not a variable assignment)
- [ ] `RENDER_CODE` accesses custom fields at row top-level (e.g., `row.weight`, not `row.computed.weight`)
- [ ] React hooks accessed via `React.useState`, `React.useEffect`, etc. (no imports)
- [ ] `TEMPLATE` dict has all required keys: `key`, `name`, `description`, `icon`, `color`, `definition`, `render_code`
- [ ] Pipeline schema linked via `pipeline_schema` (single) or `pipeline_schemas` (plural, with aliases)
- [ ] Test with `?edit=true` -- pipeline data is non-empty
- [ ] Check browser console for Babel transpilation errors

---

## 8. Multi-opportunity workflows

By default, every workflow run is scoped to a single opportunity. Templates can opt in to **multi-opportunity** execution, where one workflow merges data from several opportunities and presents opportunity-tagged rows to its render code.

### When to use

Use multi-opp for workflows that need a cross-opportunity view — e.g. a program-wide performance review, a shared worker roster, a network-manager dashboard across 2-5 opps. Single-opp remains the default for anything where the render code assumes data comes from one opportunity.

### Enabling a template

Set `multi_opp: True` on the `TEMPLATE` dict:

```python
TEMPLATE = {
    "key": "my_template",
    "name": "My Template",
    "multi_opp": True,        # <-- opt in
    "definition": DEFINITION,
    "render_code": RENDER_CODE,
    "pipeline_schema": PIPELINE_SCHEMA,
}
```

The registry surfaces this flag via `list_templates()`; the flag is also persisted into `definition.data.config.multi_opp` when a workflow is created, so the runtime can gate UI and API behaviour on it.

### What changes at create time

For a `multi_opp` template, the workflow list page shows a **Multi-opp** badge on the template card, and clicking it opens an opportunity multi-select. The submitted `opportunity_ids` are validated server-side against the user's `user_opportunities` and stored on the definition as `data.opportunity_ids`. The workflow's "primary opp" (the opp whose context was active when the user hit Create) remains the record owner for permission/scoping purposes — it is independent of `opportunity_ids` and may or may not be a member.

### What changes at runtime

Both the non-SSE path (`WorkflowDataAccess.get_pipeline_data`) and the SSE streamer (`PipelineDataStreamView`) iterate `definition.opportunity_ids or [primary_opp_id]`. For each pipeline source, they execute the pipeline once per opp, tag each returned row with `opportunity_id`, and concatenate. `get_workers` is called per-opp and the returned dicts are likewise tagged. Per-opp failures are isolated and recorded in metadata rather than aborting the whole stream.

### Render-code contract

Render code for a multi-opp template receives the same props as a single-opp template, with these additions:

- `instance.opportunity_ids: number[]` — full opp set for this run.
- `instance.opportunity_id: number` — primary opp (unchanged semantics).
- `workers[i].opportunity_id: number` — each worker is tagged with its source opp.
- `pipelines[alias].rows[i].opportunity_id: number` — each row is tagged.
- `pipelines[alias].metadata.opportunity_ids: number[]` — list of opps that contributed.
- `pipelines[alias].metadata.per_opp: { [opp_id_as_string: string]: { row_count, from_cache, error? } }` — per-opp metadata. **Keys are strings.** Python's `json.dumps` coerces integer dict keys to strings, so the shape the browser sees uses strings. Access via `metadata.per_opp[String(oppId)]`.

The engine does not deduplicate rows across opps. Single-opp templates receive `opportunity_ids = [primary]` and every row tagged with the same opp, so no code changes are required — legacy behaviour is preserved.

### Editing the opp set

Multi-opp workflow run pages show an "Opportunities: N selected [Edit]" control. Editing posts to `POST /labs/workflow/api/<definition_id>/opportunity-ids/` (view: `UpdateOpportunityIdsView`). The endpoint validates each submitted ID against `user_opportunities`, rejects empty lists, rejects updates against non-multi-opp workflows, and updates `definition.data.opportunity_ids`. The page reloads after save so pipeline data re-streams against the new opp set. The primary opp cannot be changed through this endpoint.

### Following a program's opportunities

A written-down `opportunity_ids` goes stale the moment a program adds an opportunity (a revisit round, a new partner). Set `opportunity_source: {"program_id": <id>}` on the definition (`workflow_update_definition`, optionally with `exclude_opportunity_ids: [...]`) and the list is resolved on every definition read from the **viewer's own** organisation tree: every opportunity under that program they can access, ascending. Nothing reads beyond what the viewer may see, and a new opportunity appears the next time the report is opened. The resolution happens in `WorkflowDataAccess.get_definition` / `list_definitions` (`workflow/program_opportunities.py`), so every reader of `opportunity_ids` gets it for free. The resolved list is also stored, and is what stands when the tree cannot be read. While a source is set, the opp-set editor and `workflow_update_opportunity_ids` refuse to write a list; set the source to `null` to go back to a fixed one. Render code that maps opportunity ids to labels (pairs, LLO names) still has to handle ids it has not seen.

### Reference implementation

`connect_labs/workflow/templates/performance_review.py` is the canonical multi-opp template. Its table includes an **Opp** column rendering `worker.opportunity_id`. See also `docs/superpowers/specs/2026-04-17-multi-opp-workflows-design.md` for the design notes that led to the current contract.

### Troubleshooting: "the workflow shows 0 rows and no error anywhere"

This exact symptom — every pipeline reports `row_count: 0`, `metadata.error` is empty, and the page just shows an empty-state message instead of an error banner — has three distinct root causes discovered while building a program-owned report (Ward Progress Tracker, 2026-07). Check them in this order; each produces an _identical_ symptom, so don't stop at the first plausible-sounding one without confirming.

1. **A reused pipeline is owned by an opportunity other than the one the runtime picked as its scope fallback.** Pipeline records are individually opportunity-owned regardless of which opportunity/program owns the _workflow_ referencing them (see [§2 `data_source`](#schema-fields-reference) — nothing about pipeline ownership is per-program). A program-owned workflow's live-render code path scopes its shared `PipelineDataAccess` to a single opportunity (`definition.opportunity_ids[0]`), then reuses it to look up every pipeline source's _definition_. If the pipeline you reused (the normal, recommended way to build a program-owned report — don't duplicate pipelines per opp) happens to be owned by a _different_ spanned opportunity, that lookup 404s — uniformly, for every opp, even the one that legitimately owns the pipeline. Fixed generally via `_resolve_pipeline_definition` (`connect_labs/workflow/views.py`), which retries the lookup across every opp in `opportunity_ids` before giving up. If you see "Pipeline `<id>` not found" in the SSE stream for every opportunity at once (not per-opp variation), this is almost certainly it — check that the fix is deployed before looking further.
2. **CommCare HQ OAuth expired or was denied, and the fetcher swallowed the failure instead of raising.** `CommCareDataAccess.fetch_cases`/`fetch_forms` normally retry once after a 401/403 (token refresh) and raise `CCHQAuthError` if that still fails — but any fetcher that _doesn't_ follow this pattern, or any non-auth HTTP/network error mid-pagination, can silently return a partial or empty list that looks like a legitimate result. If you're adding a new `cchq_*` fetcher, mirror `fetch_forms`'s retry-then-raise pattern exactly, and consider whether callers need `raise_on_http_error`-style strictness (default should tolerate partial results _only_ if there's a caller that already handles that gracefully — most report pipelines should NOT tolerate it, since a silent partial result is indistinguishable from "this domain genuinely has zero records").
3. **The SSE mixin silently drops error events — this is the one most likely to make (1) and (2) invisible even after they're fixed.** `AnalysisPipelineSSEMixin.stream_pipeline_events` (`connect_labs/labs/analysis/sse_streaming.py`) only recognizes `EVENT_STATUS`/`EVENT_DOWNLOAD`/`EVENT_RESULT`. When `AnalysisPipeline.stream_analysis`'s own top-level `except Exception` catches something and yields `(EVENT_ERROR, {...})`, that event matches none of the mixin's branches and is silently discarded — `self._pipeline_result` stays `None` (reported by every caller as `row_count: 0`), and `self._pipeline_from_cache` can even end up `True` as a pure side effect of an earlier, unrelated status message containing the word "cache". **If you've confirmed a real exception is being raised inside `stream_analysis` (e.g. by temporarily adding a `print`/log statement right where the exception is caught) but it never reaches the browser, this is why.** The fix is an opt-in `raise_on_error=True` flag on `stream_pipeline_events` (default `False` — five other Labs features share this mixin and have never handled a raised exception from it, so changing the default would be an unreviewed behavior change for all of them). `workflow/views.py`'s multi-opp per-opp execution loop passes `raise_on_error=True`; if you're calling this mixin from a new call site and want real errors instead of silent empty results, do the same — but verify your own call site already wraps the `yield from mixin.stream_pipeline_events(...)` call in a `try/except` first, since raising will now propagate there.

**Fastest way to tell these apart without deploying anything:** open `/labs/workflow/api/<definition_id>/pipeline-data/stream/?<opportunity_id=X|program_id=X>&refresh=1` directly in a browser tab (bypasses the frontend UI — the `refresh=1` query param queues a forced fill on the worker, skipping the pipeline cache, which is otherwise a 1-hour-TTL `PIPELINE_CACHE_TTL_HOURS` cache that would keep serving a stale prior result and make it look like nothing changed after a fix deploys). Read the raw SSE text directly — every `"message"` line is what the fill says it is doing, the fill's own log lines are in `/ecs/labs-jj-worker`, and the final `"complete": true` payload's `metadata.per_opp[oppId]` is where **multi-opp errors actually live** (not `metadata.error`/`metadata.auth_error` directly — those are the single-opp/whole-stream-level shape). A render-code error banner that only checks `waMeta.error`/`waMeta.auth_error` will miss a real per-opp error entirely for a multi-opp workflow — check `metadata.per_opp[oppId].error` too (see the `per_opp` shape documented in [§8 Render-code contract](#render-code-contract) above).

## 9. Saved-runs templates

Some templates produce a periodic review whose value depends on what was true _at the moment the user finished it_ — a weekly performance review, a cohort QA pass, an audit batch. Reopening the run later should show the same workers and decisions even if the live data has shifted. The saved-runs framework provides this with two states (`in_progress | completed`), a `view` helper that abstracts snapshot-vs-live reads, and a single completion verb.

Other templates are action-shaped — their value lives in the artifacts they produce (audit sessions, tasks, OCS conversations), each persisted in its own model. They opt out of saved runs and never "complete" at the run level.

### Lifecycle

```
   Start Run                     view.complete()
       │                                │
       ▼                                ▼
  ┌───────────┐                  ┌───────────┐
  │in_progress│ ───────────────▶ │ completed │
  └───────────┘                  └───────────┘
       │                                │
       │ delete                         │ Re-run = new in_progress run
       ▼                                ▼
     (gone)                       (completed run preserved as history)
```

- **`in_progress`** — mutable. State writes go to `run.data.state`. No snapshot exists.
- **`completed`** — immutable. The completion call builds the snapshot, persists it, flips status, and stamps `completed_at` in a single LabsRecord write. The render reads from `instance.snapshot` via `view.X`; live pipelines/workers are not consulted.

There is no `failed` state. If snapshot assembly raises, the run stays `in_progress` and the user can retry. There is no `abandoned` state either — abandoned runs are indistinguishable from in-progress, so the only terminal transition is the user explicitly marking complete.

### Opting in

Run-shaped templates declare:

```python
TEMPLATE = {
    "key": "performance_review",
    "supports_saved_runs": True,           # opts in to the lifecycle
    "snapshot_inputs": {                   # optional, see below
        "pipelines": ["visits"],
        "workers": True,
        "state_keys": ["worker_states", "notes"],
    },
    "snapshot_schema": SNAPSHOT_SCHEMA,    # optional, documents the shape
    ...
}
```

Action-shaped templates omit `supports_saved_runs` (or set it `False`). They never get the completion endpoint wired up, never appear with a "Mark Run Complete" button, and the run-picker shows them differently.

### Declaring the snapshot

**Default path: `snapshot_inputs` (the manifest).** Declares what the framework's default hook captures — listed pipelines, the worker list, listed state keys. Anything not listed is not captured. Render code recomputes derived values (summary cards, sorts, filters) at render time from this captured data.

```python
"snapshot_inputs": {
    "pipelines":  ["visits", "registrations"],   # alias allow-list (None = all, [] = none)
    "workers":    True,                          # default True
    "state_keys": ["worker_states", "notes"],    # state allow-list (None = all of state)
}
```

If a declared pipeline alias isn't present at completion (because the workflow definition's pipeline_sources changed), the framework logs a warning and skips it. Almost every saved-runs template should land here — it requires no Python and produces a snapshot whose shape mirrors what `view.X` exposes while in_progress, so render code is identical in both modes.

> **The workflow instance owns its manifest.** The template's `snapshot_inputs` is only the _starting value_: `create_workflow_from_template` stamps it onto the new definition (`data["snapshot_inputs"]`), and completion resolves the contract from the definition first (`resolve_snapshot_contract`), falling back to the template registry only for legacy instances and `build_snapshot`-hook templates. That means the snapshot captures what the workflow _is doing now_ — edit the instance manifest (via `workflow_update_definition`'s `snapshot_inputs` key) when a workflow grows new pipelines or state keys, instead of editing the repo template. Editing the repo template's manifest does **not** retroactively change already-stamped instances. A bespoke (non-template) workflow can opt into the whole saved-runs lifecycle just by setting `snapshot_inputs` on its definition. Pass `snapshot_inputs: null` to a `workflow_update_definition` patch to revert an instance to template-registry resolution.

> **Alias must match the created source.** The aliases you list in `snapshot_inputs.pipelines` (and read as `view.pipelines.<alias>` in render code) must equal the alias of the pipeline source `create_workflow_from_template` actually creates. For a single-pipeline template that source alias defaults to `"data"` — declare `"pipeline_alias": "<alias>"` on the `TEMPLATE` dict to override it. A mismatch is silent: live KPI cells render as dashes AND the completion snapshot filters down to an empty pipelines dict (see #464).

> **Period-scoped pipelines (`period_scoped: true`).** A saved run carries a `period_start`/`period_end`. By default an aggregated pipeline ignores them — its snapshot freezes the **all-time** per-FLW aggregate, so a recurring review's Week 1 and Week 2 snapshots render **identical** numbers (ace#764). Set `"period_scoped": true` on the **pipeline schema** of a recurring/periodic template so completion re-aggregates that pipeline to the run's half-open `[period_start, period_end)` visit-date window instead. The window is applied at read time over the pipeline's existing cache — no download, no recompute, nothing written back; the window is excluded from the cache hash, so one cache serves every period. Only the AGGREGATED (FLW) terminal stage is supported today. If the pipeline's raw-visit cache has been evicted, completion fails with the same "reload the dashboard" `PipelineCacheMiss` as the all-time read rather than freezing a wrong/empty slice. `llo_weekly_review` opts in; `performance_review` could too once validated.

**Render contract: `snapshot_schema` (recommended companion).** Documents the keys render code expects to read off `instance.snapshot`. The framework can use this to drive completion-confirm copy ("save 12 workers, 8 review decisions"), and bumping `version` is how a template evolves its captured shape.

```python
SNAPSHOT_SCHEMA = {
    "version": 1,
    "keys": {
        "workers":             "FLW list at completion",
        "state.worker_states": "Per-FLW review decisions",
        "opportunity_ids":     "Opportunities the run covered",
    },
}
```

#### Escape hatch: `build_snapshot` hook

Use only when the snapshot needs a shape the manifest can't produce. Real reasons to reach for it:

1. **Compactness.** Raw pipelines are large and the dashboard only needs aggregates. A hook can roll rows into a compact summary instead of capturing them verbatim.
2. **Server-side context.** Something the hook has access to that the FE doesn't — a database lookup, a server-only timestamp, a roll-up across multiple opportunities.
3. **Shape divergence.** The captured snapshot needs to differ structurally from the inputs (rename keys, reorganize) for reasons other than (1) and (2).

If you don't need any of those, use `snapshot_inputs` instead — it's strictly simpler.

```python
def build_snapshot(*, pipelines, state, opportunity_id, workers, opportunity_ids, **_):
    """Hook signature. Returns whatever shape your render code expects under
    instance.snapshot. The hook owns the entire shape; snapshot_inputs is
    ignored when a hook is present. Must accept **_ for forward compatibility."""
    return {
        "schema_version": 1,
        "workers": workers,
        "state":   {"worker_states": state.get("worker_states", {})},
        # … computed aggregates that don't fit the manifest path …
    }
```

The hook runs server-side at completion, in the same request that flips status — if it raises, the run stays `in_progress` and the user can retry.

### Reading run data: the `view` helper

Render code never reads `instance.snapshot` directly, never branches on `instance.status`, and never reads bare `workers`/`pipelines`/`state` props. It uses `view`:

```jsx
function WorkflowUI({
  definition,
  instance,
  links,
  actions,
  onUpdateState,
  view,
}) {
  const workers = view.workers; // live or snapshot, same shape
  const workerStates = view.state.worker_states ?? {};
  const isCompleted = view.isCompleted; // true when status == 'completed'
  const asOf = view.asOf; // completed_at, or null while in_progress

  // Mutations are no-ops once completed (and the BE rejects with 409 anyway):
  const handleChange = (username, status) => {
    if (isCompleted) return;
    onUpdateState({
      worker_states: { ...workerStates, [username]: { status } },
    });
  };

  // Mark run complete from a button:
  const handleComplete = () =>
    view.complete({
      confirm: 'Mark this run complete? Decisions are read-only after.',
    });
}
```

The contract: `view.workers`, `view.pipelines`, and `view.state` work identically whether the run is in_progress (live data) or completed (snapshot data). The template's `snapshot_inputs` (or hook) is what makes the round-trip safe — the snapshot's shape must match what `view` reads.

### Public links to a saved run

Dimagi staff who hold a run's ACL, and have access to every opportunity its snapshot holds, can make a public link with **Share** on the run's row on the workflow list (`workflow/public_share_views.py`, `templates/workflow/_public_run_share.html`). Making a link copies the render code, the definition without its `actions` and `agent` config, and the decoded snapshot into a `PublicRunShare` row in the labs DB (`workflow/public_shares.py`), because a visitor has no Connect token to read with.

The page at `/labs/workflow/shared/<token>/` (`workflow/public_run_views.py`) draws that copy in the ordinary sandbox frame, mounted without workflow handlers (`components/workflow/sandbox/publicRun.tsx`), so the render's `fetch`, run writes and actions simply fail. **A render that needs anything beyond its snapshot shows its own empty state there**: boundaries from `/microplans/boundaries/`, images, `supply_sources`, `workflow_sources`. Nothing is stripped from the copy.

Expiry is checked on every read. An hourly task (`sweep_public_run_shares`) then sets `payload` to NULL; ending a link, or a person deleting the run or workflow, does so at once. Routine replacement through `delete_run` (`hand_down`, `history_rebuild`) leaves a link showing its frozen copy until it expires. Spec: `docs/superpowers/specs/2026-11-02-public-run-share-links-design.md`.

### Marking a run completed

`view.complete({ confirm? })`:

1. Optionally shows the `confirm` dialog (skip the call on cancel).
2. POSTs to `apiEndpoints.completeRun`. The endpoint:
   - Refuses with **409** if the run is already completed.
   - Resolves the snapshot contract via `resolve_snapshot_contract` — the definition's own `snapshot_inputs` first, then the template registry (hook templates, legacy instances, name-match recovery). Refuses with **400** when nothing resolves.
   - Reads pipeline data **from the processed cache only**, scoped to the aliases the contract captures (`WorkflowDataAccess.get_cached_pipeline_data`). Completion **never executes a pipeline**: the snapshot's job is to freeze what the user was looking at, and a conclude-time re-execution both captured the wrong data and turned the button into a multi-minute batch job (102k visits ≈ 18 minutes + an OOM-killed worker). An empty `pipelines: []` manifest skips the read entirely; a cache miss refuses with **409** ("reload the run page, then conclude").
   - Calls `build_snapshot_for_contract(...)` to produce the snapshot, and self-heals the definition (stamps a name-recovered `templateType` and/or the template's manifest as the instance manifest) when it had to fall back to the registry. Refuses with **400** (`SnapshotTooLargeError`) if the snapshot would exceed the 5 MB hard cap.
   - Atomically flips status to `completed`, stamps `completed_at`, persists the snapshot.
3. On 200 → reloads the page; the runner re-mounts in completed mode and reads from the snapshot.
4. On error → surfaces a `window.alert`; run stays `in_progress`.

Server-side write protection: while a run is `completed`, `update_state_api`, `save_worker_result_api`, and any other mutation endpoint return **409**. State is genuinely immutable, not just defensively read-only on the FE.

### Re-running

There is no "edit a completed run" path. The pattern is **re-run = new in_progress run**. The run picker's `Start Run` button creates a fresh run; the completed one stays in the history list. This matches what users actually want when they say "compare to last week."

### Deleting one run

Runs are historical records, so deleting one is for a run that should never have existed: a mistaken step of a simulation, a run started with no opportunity, a duplicate. It is not how to tidy history (that is `workflow_prune_history`, below) and not how to correct a figure (re-run instead).

- **In the browser:** **Delete** on the run's row of the workflow list, behind a confirm. It needs the same access as editing the workflow: the run is read and deleted with your own Connect token, so a run outside your access is "not found".
- **Through MCP:** `workflow_run_delete(run_id, opportunity_id | program_id, [workflow_id], [delete_linked])`. Exactly one scope, the one the run is filed under; `workflow_id` is an optional guard (a run of another workflow is refused). A run that does not exist, is outside your access, or is filed under another scope is refused with `NOT_FOUND`, and nothing is deleted. Returns `{run_id, workflow_id, deleted: {run, audit_sessions, public_links_ended}, job_cancelled}`. The counterpart of `commcare_workflow_run_delete` for CommCare-project pages.

Both take the same path (`workflow/run_delete.py`): a running background job is stopped, the run is deleted (its externalized snapshot record goes with it by cascade), and its public links end. The workflow, its render code and its other runs are untouched. As with `workflow_delete`, the run's audit sessions are kept unless `delete_linked=true`; the browser control deletes them ("this run and all its results").

**A run something links to is kept.** A deck, a report or a simulation outside Labs that links to saved runs says so with `workflow_run_keep(run_ids, used_by, url, opportunity_id | program_id)`. It is stored on the run as `kept_for`. Until it is released (`release=true`), `workflow_run_delete` and `workflow_delete` refuse with `CONFLICT` and name what uses it, a history prune or rebuild leaves the run where it is, and the browser asks before deleting. Labs cannot see such links by itself: on 2026-12-23 three runs a published deck linked to were tidied away, and the links kept answering 200. A run's page now answers **404** when the run is gone or belongs to another workflow.

### Rebuilding history

A periodic report's trend draws one point per saved run, so a report created last week has one point and no line. `workflow/history_rebuild.py` writes the runs that report **would** have if it had been running on its cadence all along: one completed run per period, each computed as of that period's end, all graded against the definitions in force **now**.

Reach it through the MCP tools `workflow_rebuild_history` (writes) and `workflow_history_eligibility` (reads only). Both are generic — they resolve the definition's own snapshot contract, so any eligible workflow gets this without a line of template code.

Three properties are worth knowing before using it:

- **Rebuilt points can move, by design.** A saved run used to be evidence of what we said that week. A rebuilt one is what we would say _today_ about that week — later-syncing visits and current credibility judgements included. That is what you want while indicator definitions are still being settled (edit the registry, rebuild, and the whole series restates), and not what you want once they are settled. So rebuilding is an explicit operation a person invokes; nothing triggers it on a read.
- **Only periodic builders are eligible.** A builder that ignores `period_end` returns the same payload for every date, which renders as a flat line across real dates — indistinguishable from a programme that did not move, with no error anywhere. Eligibility is therefore a declaration, `PERIODIC_BUILDERS` in `snapshot_builders.py`, kept beside the builders and proved by `tests/test_periodic_builders.py` rather than asserted.
- **It only replaces its own output.** Every run it writes is stamped `state.generated_by = "history_rebuild"`, and only stamped runs are deleted. A run someone created and named by hand survives a rebuild of the same period. The new run is also built and completed _before_ the old one is deleted, so a failed build leaves the existing history intact — a transient duplicate costs nothing, because the trend keys its points by as-of date.

Cost is the real constraint: an as-of date invalidates the whole evaluation chain, so nothing amortises across points and each period is a full pass (order 10s on a cohort of ~9,000 cases). A year of weekly history is minutes. The pipeline cache must already be warm; a cold cache stops at the first period rather than failing every one identically. `dry_run: true` reports the period count and the plan without writing.

### Action-shaped templates (opt-out)

`audit_with_ai_review`, `bulk_image_audit`, `ocs_outreach`, `sam_followup`, and most `kmc_*` dashboards are action-shaped — their artifacts persist in their own models (audit sessions, tasks, child records). They don't declare `supports_saved_runs`. The runner doesn't show a complete button; the run picker labels them as working sessions rather than reviews.

`kmc_programme_metrics` is the exception among the KMC templates: it is a periodic report and does declare saved runs, via the `semantic_snapshot` builder. Its drill pages (`kmc_flw_review`, the case view) stay action-shaped and read the report run's snapshot through `&source_run=`, so the whole drill inherits one run's as-of rather than each page freezing its own.

### Size budget

Snapshots live inside `LabsRecord.data` JSON. The framework warns at 1 MB per snapshot and **rejects at 5 MB** (`SnapshotTooLargeError` → 400 from the complete endpoint; the run stays in*progress). Don't capture raw pipeline rows from large opps at all — have the render compute the derived per-row table it displays and freeze that into a state key in the same `onUpdateState` write that precedes `view.complete()` (see `mbw_auditing_v5`'s `concluded*\*` keys). The verbatim-capture failure mode is real: a 102k-visit opp produced a 112 MB snapshot and OOM-killed a web worker.

### Reference implementation

`connect_labs/workflow/templates/performance_review.py` is the canonical run-shaped template, and exemplifies the manifest path:

- `supports_saved_runs: True`.
- `snapshot_inputs` declaring `{pipelines: [], workers: True, state_keys: ["worker_states"]}` — captures workers + decisions, no pipelines.
- `SNAPSHOT_SCHEMA` documenting the shape for future readers.
- No `build_snapshot` hook — the render's summary cards (`Total / Reviewed / Pending / Confirmed`) are computed in JSX via `React.useMemo` from `view.workers` + `view.state.worker_states`, so they work identically in_progress and completed.
- Render code reads `view.workers`, `view.state.worker_states`, calls `view.complete(...)` from a "Mark Run Complete" button, and surfaces a completed banner with `view.asOf` when `view.isCompleted`.

## 10. Flags + actions catalog

A workflow template that produces a per-FLW report can declare a static
catalog of **Flags** (findings the report computes from data) and
**Actions** (operations the manager can initiate per row). The catalog
lives on `DEFINITION` so the contract is auditable from outside the
render code; the render code is still in charge of computing flag
presence and wiring up action handlers.

### Flag = finding, not judgment

A `Flag` is a record persisted to the labs `Flag` LabsRecord. It carries:

```
flw_id, workflow_run_id, opportunity_id, flag_key, flag_label,
evidence (dict of metric values), source ('auto' | 'manual'),
flagged_at, flagged_by
```

Multiple flags can exist for the same `(run, flw)` — one record per
`flag_key`. Flags are not "decisions" — they don't approve or reject
anything. They just say "this metric crossed this threshold." The Flag
schema deliberately does **not** carry `audit_session_ids` or
`task_ids`; audits and tasks created in response are queried separately
by their own `workflow_run_id` linkage.

### Declaring the catalog

```python
DEFINITION = {
    # ...
    "flags": [
        {"key": "sam_low",     "label": "SAM rate suspiciously low", "auto": True},
        {"key": "gender_skew", "label": "Gender split outside 40-60%", "auto": True},
    ],
    "actions": [
        {"key": "create_audit", "label": "Create Audit"},
        {"key": "send_task",    "label": "Send Task"},
    ],
}
```

The catalog is documentation; the framework does not enforce the listed
keys. Render code is free to add flag keys via `view.ensureAutoFlags`
that aren't in the catalog (you'll just be auditing on the honor
system).

### Auto-applying flags on mount

Render code computes flag presence per row and calls
`view.ensureAutoFlags(computed)` from a `React.useEffect`. The framework
dedups by `(workflow_run_id, flw_id, flag_key)` — calling it repeatedly
is safe.

```js
React.useEffect(
  function () {
    if (!view.ensureAutoFlags || view.isCompleted || !rows.length) return;
    var computed = [];
    rows.forEach(function (r) {
      if (samLow(r))
        computed.push({
          flw_id: r.username,
          flag_key: 'sam_low',
          flag_label: 'SAM low',
          evidence: { sam_pct: samPct(r) },
        });
      if (genderSkew(r))
        computed.push({
          flw_id: r.username,
          flag_key: 'gender_skew',
          flag_label: 'Gender skew',
          evidence: { female_pct: genderPct(r) },
        });
    });
    if (computed.length) view.ensureAutoFlags(computed);
  },
  [rows.length],
);
```

### Rendering the Flag column

```js
React.createElement(
  'td',
  null,
  (function () {
    var rowFlags = view.flagsFor(r.username); // returns array (possibly empty)
    if (!rowFlags.length) return '—';
    return rowFlags.map(function (f) {
      return pill(f.flag_label, 'amber');
    });
  })(),
);
```

### Per-row Action menus

Actions are **always** available, regardless of flag status. When a row
carries a relevant flag, the action's menu surfaces a flag-context-aware
quick action that pre-fills the audit filter or coaching prompt.

```js
React.createElement(MenuButton, {
  label: 'Create Audit',
  items: [
    {
      label: 'Audit 5 recent visits',
      onClick: function () {
        createAudit(r, { count: 5 });
      },
    },
    hasLowMUACFlag
      ? {
          label: 'Audit low-MUAC visits',
          highlight: true,
          onClick: function () {
            createAudit(r, { filter: 'low_muac' });
          },
        }
      : null,
  ].filter(Boolean),
});
```

### Reference implementation

`connect_labs/workflow/templates/chc_nutrition_analysis.py` is the
canonical flags+actions template:

- `DEFINITION["flags"]` declares `sam_low`, `mam_low`, `gender_skew`.
- `DEFINITION["actions"]` declares `create_audit`, `send_task`.
- A render-local `FLAG_CATALOG` constant pairs each declared flag key
  with its `predicate(row)` and `evidence(row)` functions.
- The `React.useEffect` on `rows.length` computes flag presence per row
  and POSTs missing ones via `view.ensureAutoFlags`.
- Per-row `MenuButton` widgets render Create Audit / Send Task with
  flag-context-aware quick actions.

`connect_labs/workflow/templates/program_admin_report.py` is the
cross-opp rollup. Its `build_snapshot` reads flags + audits + tasks
independently per run (via `FlagsDataAccess.get_flags_for_run`,
`AuditDataAccess.get_sessions_by_workflow_run`, and
`TaskDataAccess.get_tasks_for_run`) and groups them into `flw_rows` for
the render layer.

## 11. Long-running job progress

Any workflow that kicks off a long backend job (audit creation, a program-level
fan-out, an analysis pass) needs to show a live progress bar. There is **one
sanctioned way** to do this. It is not the obvious one, and getting it wrong
costs real rework — a prior build spent a long session rediscovering the two
traps below.

### The one pattern

1. **The job persists progress to run state as it works.** Each tick writes
   `{status, processed, total, message}` into the run's `state.active_job` (job
   level) and/or `state.generation[<row_key>]` (per-row). Throttle the write to
   ~1.5s with `connect_labs.utils.throttle.throttled` — ticks fire hundreds of
   times but each persist is a rate-limited LabsRecord write.
2. **The render reads that persisted state.** The runner already refetches run
   state periodically and repaints from it, so persisted `generation` rows show
   their bars with no extra wiring. This — not a live event — is what actually
   paints per-row bars.
3. **For the job-level bar, poll the JSON status endpoint.** `streamJobProgress`
   / `streamAuditProgress` are **poll-first**: they hit a JSON status endpoint on
   an interval (`.../status.json` for jobs, `.../status/` for audits) via the
   shared `streamTaskProgress` client. No connection is held.

### Why not just stream it over SSE? (the two traps)

The web tier runs `gunicorn -k uvicorn.workers.UvicornWorker -w WEB_CONCURRENCY`
(default **3** workers). Django serves an SSE endpoint as a **sync generator that
holds a worker thread for the stream's entire lifetime** — and `BaseSSEStreamView`
spawns a **second** heartbeat producer thread per stream. So:

- **Trap 1 — concurrent streams starve the tier.** A handful of held streams
  (several users each running a job, or one page opening a stream per row)
  exhaust the small thread budget and the whole worker set wedges. This is a
  real multi-user ceiling, not a per-page cosmetic. **Polling holds nothing** —
  each poll is a fast Redis read that returns immediately, so N users scale fine.
- **Trap 2 — SSE `item_result` events don't reliably paint rows.** Per-row bars
  are painted by the periodic run-state refetch (step 2), not by the event
  stream. Emitting `item_result` alone leaves rows stuck at "running" with no
  bar. Persist to `generation`.

SSE is kept as an **opt-in** transport (`transport: 'sse'` on `streamTaskProgress`)
for the rare case where sub-second push latency matters and concurrency is known
to be low. Default to polling.

### Fanning out per-row progress from an in-process child job

When a parent job runs a child **eagerly in-process** (`child.apply(...)`) and
wants the child's fine-grained progress forwarded up to a parent-owned row, you
**cannot** pass a `progress_callback` closure through `.apply(kwargs=...)` —
Celery serializes the kwargs and chokes on a function (this silently produces
zero results). Use the in-process relay registry instead:

```python
from connect_labs.utils.progress_relays import register_relay, pop_relay

register_relay(run_id, lambda msg, processed=0, total=0: ...)  # BEFORE .apply()
try:
    child.apply(kwargs={...})          # child looks up the relay by run_id
finally:
    pop_relay(run_id)                  # always clean up
```

The child resolves its relay with `get_relay(workflow_run_id)`. This only works
because parent and child share a process (the eager case); across a real worker
boundary `get_relay` returns `None`, a safe no-op.

### Reusable primitives

| Primitive                                                    | Where                                         | Use                                                                                                                      |
| ------------------------------------------------------------ | --------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------ |
| `throttled(fn, interval=1.5)`                                | `connect_labs/utils/throttle.py`              | Rate-limit the run-state persist (or any chatty side effect); `force=True` for the terminal write.                       |
| `register_relay` / `get_relay` / `pop_relay`                 | `connect_labs/utils/progress_relays.py`       | Forward child-job progress up without a Celery-serialized closure.                                                       |
| `build_task_progress(state, info)`                           | `connect_labs/labs/analysis/sse_streaming.py` | The single Celery-meta → UI-progress translation. Every SSE + poll endpoint goes through it — never re-derive the shape. |
| `streamTaskProgress({transport, statusUrl, streamUrl}, cbs)` | `connect_labs/static/js/task-progress.ts`     | Poll-first (default) or SSE progress client; `onItemResult` / `onCancelled` optional.                                    |
| `JobStatusAPIView`                                           | `connect_labs/workflow/views.py`              | JSON poll endpoint for a workflow job (`api/job/<task_id>/status.json`).                                                 |

## 12. Scheduling (recurring default runs)

Any workflow whose template supports a **default run** (`TEMPLATE["supports_default_run"] = True` + a callable `run_default` hook — see §"Default run") can be scheduled to run itself on a recurring cadence with no user logged in.

- **Model:** `connect_labs.labs.models.WorkflowSchedule` — one row per `(definition_id, scope, owner)`. Scope is `opportunity_id` XOR `program_id` (from `labs_context`). Cadences: `daily`, `weekdays` (Mon–Fri), `weekly` (+`day_of_week`), `monthly` (+`day_of_month` 1–28), each at a chosen `hour` (UTC). Next-fire math lives in the pure helper `connect_labs.workflow.schedules.compute_next_run`.
- **Identity / auth:** a schedule stores only its **owner**, never a token. At fire time the run mints a fresh Connect access token from the owner's persisted `UserConnectToken` via `connect_labs.labs.connect_tokens.get_valid_access_token(owner)`. If auth is permanently dead — any `ConnectTokenError` (no stored `UserConnectToken`, expired with no refresh token, or a dead refresh token / `ConnectReLoginRequired`) — the schedule is auto-disabled and marked `auth_expired` ("Needs re-login" in the UI). Transient network errors leave it enabled to retry next cadence.
- **Execution:** a single seeded `PeriodicTask` (django-celery-beat, every 15 min) runs `connect_labs.workflow.tasks.run_due_workflow_schedules`. For each enabled, due row it **claims** the row by advancing `next_run_at` to the next window **before** dispatch, via an optimistic conditional update (`.filter(pk=..., next_run_at=<current>).update(next_run_at=<next>)`), and only dispatches `run_scheduled_workflow.delay(schedule_id)` if the claim won (matched 1 row). This gives **at-most-once-per-window** dispatch even if a prior beat crashed after enqueueing or two ticks overlap — the loser's update matches 0 rows and skips. (Missing a run on a worker crash is acceptable; double-firing a non-idempotent hook is not.) `run_scheduled_workflow` then resolves the token, loads the definition, and calls `run_default_for_definition`; `run_default` hooks are additionally expected to be idempotent per window, but the claim is the primary guard against double-creation.
- **UIs:** enable/edit a schedule per-row from the **workflow list screen** (owner-scoped, self-service); manage/disable/delete **all** schedules from **Labs Admin → Scheduled Workflows** (`labs_admin:schedules`, Dimagi-gated, acts on any owner's schedule).

---

## 12. Reports that stay in step (followed templates, fan-out, warm-on-read)

When many workflows are meant to be **the same report over different scopes** — one KMC Opportunity Report per opportunity, say — every per-instance copy is something to keep in step. These mechanisms make an instance own as little as possible.

### Following the deployed template (`render_source`)

`render_source: {"template": "<key>"}` on a definition makes the page render the **deployed** template's code instead of its stored copy (`connect_labs/workflow/render_source.py`). A deploy reaches every following instance at once, and there is nothing to sync. Edits to a following instance's stored render are **refused (409)**, not silently ignored. Setting `render_source` to `null` forks: the template's current code becomes the stored copy. Only a null/absent `render_source` drifts from the repo, so check it before reaching for `workflow_sync_from_deployed_template` or `workflow_patch_render_code`. The only allowed value is the workflow's **own** template (`config.templateType`).

### Following a template WORKFLOW (`render_source: {workflow: ...}`) -- the no-deploy path

`render_source: {"workflow": <template workflow id>, "opportunity_id" | "program_id": <its scope>}` follows a **template workflow**: a workflow whose render code, config defaults and `snapshot_inputs` live as data in **LabsRecords** in the template's home scope (a program or an opportunity; logic in `connect_labs/workflow/template_workflows.py`). Three record types in experiment `workflow`: the template's own `workflow_definition` IS the template (`data.template_workflow`: template type, seed, the published pointer with a copy of that version's config/snapshot spec, the draft record id, the listed followers); `workflow_template_draft` (one editable draft, child of the definition, never public); `workflow_template_version` (one immutable record per publish, child of the definition, public exactly when the template is). Prefer it to `{"template": <key>}` for any report you expect to iterate on: a change is an edit and a publish, not a PR and a deploy.

- **Draft and published.** Edits go to the template's single draft (`workflow_template_update_draft`, optimistic on `draft_revision`). `workflow_template_publish` writes an immutable `workflow_template_version` record; followers render the published one on their next load. `workflow_template_rollback` publishes a COPY of an older version (`restores_version`), so history only grows.
- **Preview.** `?template_draft=1` on a follower's run page renders it with the draft -- render, config and snapshot spec -- for people with **write access to the template's scope** only -- the draft record is read in scope and is never public (`template_workflows.preview_drafts`, wrapped around `WorkflowRunView.get_context_data`); the page shows a draft banner. Everyone else, and every other request (the semantic/snapshot APIs the page calls), sees the published version. `workflow_template_preview` returns each follower's `draft_preview_url` and a diff.
- **Inheritance.** `WorkflowDataAccess.get_definition` / `list_definitions` return the follower's **effective** definition: the template's published `config` and `snapshot_inputs` (top-level keys) underneath the follower's own, which win. The raw record is `record.own_data`. Precedence for config: follower > template workflow > code template (`with_inherited_config_flags`, keyed on `templateType`).
- **Writes never bake inherited values in.** `WorkflowDataAccess.update_definition` (and the other definition writes in `data_access.py`) pass `strip_inherited` first: a follower key **equal** to the published template value is dropped. So a read-modify-write of the effective definition is safe, and `workflow_follow_template` reports which keys became inherited (`now_inherited`) and which are real overrides. Consequence: an override equal to the template value is not an override; it follows the template from the next write.
- **Permissions are the LabsRecord ACL -- there is no template-specific permission (#2236).** OWNERSHIP: write access to the home scope (a program: members of its managing organization; an opportunity: members of its organization, supervising organization or program organizations -- Connect's `data_export` checks scoped reads and writes with the same test) means edit the draft, preview, publish, roll back and change sharing. Every write goes out under the caller's own token, so Connect enforces it again. USE: anyone who can READ the template may follow it -- in its home scope, or from any program or opportunity once an owner shares it (`workflow_template_set_sharing public=true`, the same LabsRecord `public` flag `share_workflow` sets, applied to the definition and every version). A follower page reads the template in its home scope and falls back to the public record, the pattern of the registry fix in #2219 (#2216): a viewer who is not a member of the template's scope still renders a shared template. `template_scope` only places it in the template picker; it grants nothing. A follower must have the same `config.templateType`. A labs-only (synthetic) scope has no membership check, as for every other record there.
- **Followers list.** `data.template_workflow.followers` on the template is written by `workflow_follow_template` when the caller can write the template's scope; a follower outside it still follows (its `render_source` is the follow), it is just not listed. Previews report against the listed followers.
- **Data, but only the classes the page has.** The run page loads the compiled `tailwind.css`, so a template render can use only Tailwind classes that some deployed code already uses. A class that appears nowhere in the repo does nothing until a deploy carries it.
- **Code templates are seeds.** `workflow_template_create` seeds from a code template (`template_key`) or an existing workflow (`from_workflow`) and publishes v1. After that the code template's render plays no part for followers; its `templateType` still selects the Python-side contract (snapshot builder, hand-down, `supports_saved_runs`). The template's own definition record carries `is_template`, `template_scope`, `templateType` and the `template_workflow` metadata, and follows itself, so opening it shows the published render. `workflow_template_create` keeps the seed workflow's own scope unless you name another program or opportunity.
- **Edits to a follower's stored render are refused** (`RenderFollowsTemplateWorkflow`, 409 on the web save, `CONFLICT` on the MCP), as for a code-template follower. `workflow_follow_template` with `follow: false` forks: the published render becomes the stored copy and inherited values are written into the follower's own record, so the page does not change. Setting `render_source` to the `{workflow}` form through `workflow_update_definition` is refused -- use `workflow_follow_template`, which checks the template is readable and lists the follower.

### The way back: promoting a template workflow's fixes to the code template

A template workflow is a fork of its code template the moment it is seeded. Fixes published to it reach **its followers only**: every new programme is seeded from the code template in this repo, starts without them, and the same defects are found again (a Spark demo loop published 21 page fixes to three template workflows; a reseed for #2251 lost all of them, and the next loop re-found five of the same classes). So when a template's fixes are generic, promote them:

```bash
python tools/promote_template_workflow.py --template <id> --program <home program>   # or --opportunity <id>
```

It calls `workflow_template_export` (read-only; anyone who can read the template) for the published render beside **version 1 -- the verbatim seed** -- and runs `git merge-file <repo render> <seed> <published>`: whatever the code template gained after the seed is kept, only the template's changes are applied, and a clash is left as conflict markers. It prints every version note between the two, which is the PR body's changelog. `--version N` exports an earlier version, `--draft` the draft (editors), `--dry-run` reports without writing, `--from-json` merges a saved tool result (`include_code=true`) with no network. Two templates that share one render (the programme and opportunity reports share `indicator_report_render.js`) are merged one after the other; check the result for two helpers of the same name (the `kmc_render.test.mjs` duplicate-declaration check fails on it).

Then **read the diff, don't ship it whole.** Port what is generic; drop what fits one programme (a hard-coded noun, a guess from a flag's wording -- give the registry a key instead, as `display.visit_flags[].fields`/`description` replaced one); drop what a later version reverted (the export is net, but read the notes). A fixer working on data can only reuse Tailwind classes already deployed and cannot touch the shared library, so it often copies a library component into the render; when promoting, consider fixing the library instead.

The generic indicator renders are held to `connect_labs/workflow/templates/__tests__/indicator_render_guards.test.js`: mounted on a fixture snapshot, they must pass WCAG AA text contrast, show no table column that is the same on every row (indicator columns exempt), state the rule behind every Watch / Off-target colour they show, and never shade a chart gap across a visit -- the classes the demo judges kept re-finding. A promoted fix that breaks one fails `npm test`.

**The engine boundary.** A render reads only what the snapshot builder and the labs APIs provide. Layout, order, charts, labels and which config keys a render reads are template data. A new figure (e.g. a daily count `semantic_snapshot` does not compute yet) is an ENGINE change: code, PR, deploy. Ship the engine change first, then use the new field from the template's draft.

### Config resolved from the template on read

`templates.with_inherited_config_flags` fills in, at read time, every config key the template declares that the instance lacks. So a key added to a template later (`noPipelineStream`, `renderWhileLoading`, `warm_cache_on_read`) reaches instances created before it, with no migration. **Limit:** a key the instance already carries keeps the instance's value. That is deliberate (a per-instance override must survive), so changing the **value** of an existing key in the template does not reach existing instances; patch them with `workflow_update_definition`.

### Fan-out: one report per cohort member (`benchmarks_create_opp_reports`)

Creates one instance of a template (default `kmc_opp_report`) in each opportunity of a benchmark cohort that lacks one. It is idempotent, so re-running it after adding an opportunity to the cohort creates only the new one. Every instance:

- follows the deployed template (`render_source`);
- references the **source** report's pipeline records via `home_scope` rather than copying them — one pipeline read, one cache;
- binds the source report's **registry record**, so an indicator edit (`semantic_registry_update`) reaches all of them with no deploy.

Pass `source_workflow_id` (+ its scope) to get that sharing; without it each instance makes its own pipelines and registry, and the result says `shared: false`. A new instance has no run, and the page needs one: `workflow_create_run` per instance.

### Warm-on-read (`warm_cache_on_read`)

A report that fetches its figures from the semantic endpoint and never streams its pipelines (`noPipelineStream`) would otherwise depend on someone else filling the visit cache, which is held for 90 minutes. With `config.warm_cache_on_read: true`, the semantic endpoint (`api/<id>/semantic/`) and the live snapshot preview (`api/run/<id>/snapshot/preview/`) have any of the workflow's opportunities with no live cached visits filled, using the same `ensure_visit_cache` as the `workflow_ensure_visit_cache` MCP tool, so an in-progress run of a report that streams no pipelines never tells its reader to open some other page first. It is opt-in, so a multi-opportunity report never queues a download of every opportunity by accident. `kmc_opp_report` sets it.

**The fill never runs in the request** (`workflow/cache_warm.py`). A cold read queues a Celery task and answers 202 `{status: "warming", message, progress, elapsed_seconds, retry_after_ms}` at once; a second viewer joins the same fill. **Render code does nothing:** in the sandbox every `fetch` passes through the host, which asks again until the answer is final (`components/workflow/warming.ts`) and shows the viewer the stage and elapsed time above the frame (`WarmingStrip`). To the render, the read just takes as long as the fill takes, then answers 200 or fails. The fill keeps going if the viewer leaves. A task killed by a deploy loses its claim within minutes and the next poll queues another. A fill that finishes with the data still missing ends the wait: the preview answers 502 naming the failure and its Retry tries again; the semantic endpoint answers with its `cold_cache` / `partial_cache` flags. A partial cache answers at once with its flag and fills behind it. `actions.queryPipelineRows` uses the same protocol for an on-demand source.

### Handing a saved run down (`hands_down_to_opportunity_reports` / `receives_hand_down`)

A programme report's saved run already graded every opportunity in it. When a run of a template with `hands_down_to_opportunity_reports` completes (web save, `workflow_save_snapshot`, or a finished history rebuild), a Celery task running as the saver cuts each opportunity's slice out of the snapshot and writes it as a **completed run** of that opportunity's report: any workflow whose template sets `receives_hand_down` and that names the programme report as its source (`config.source_workflow_id`, or a benchmark cohort containing its opportunity whose `source_workflow_id` is the programme report). The network manager reads only runs of their own report and never needs access to the programme report. See `connect_labs/workflow/hand_down.py`.

- A slice carries **nothing** of any other opportunity: rows, cases, series, credibility facts and the programme's pooled figures are removed, not hidden (`test_hand_down.py` pins it, including that every key the builder emits is either sliced or known safe).
- Idempotent per week: the same source run is written once; a newer save of the week replaces an older hand-down (new run completed before the old is deleted); a run the opportunity report saved itself is never touched.
- A run saved before the unified KMC indicator set (#2004) is skipped, not translated.
- Backfill with the `workflow_hand_down` MCP tool: no `run_id` walks the whole history in the background (one run per week, latest completion), a `run_id` hands one run down synchronously and returns the report.

### What still needs a person

- A **new opportunity** in the programme: add it to the cohort (`benchmarks_cohort_add_opportunities`), then re-run `benchmarks_create_opp_reports`.
- A **changed config value** in the template: patch existing instances (see the limit above).
- Benchmarks: see `connect_labs/benchmarks/README.md`. Publication follows the source report automatically once the cohort's `source_workflow_id` and `auto_publish_on_completion` are set.

### Optional: a photo audit per worker (`photo_audit`)

The generic indicator renders (`indicator_report_render.js` for the programme and opportunity reports, `indicator_worker_review_render.js`) draw an **Audit photos** button per worker when, and only when, the workflow's own `config` carries `photo_audit` with a non-empty `image_paths`. No template sets a default, so every other instance stays off and fetches nothing extra. Each page reads its **own** config: set the key on the programme report, the opportunity report and the worker review separately (instance config wins over a template's, see "Config resolved from the template on read").

```json
"photo_audit": {
  "image_paths": ["group/question_a", "group/question_b"],
  "recent_days": 30,
  "window_options": [30, 60, 90, 180],
  "title": "Photo audit",
  "image_source": "connect"
}
```

- `image_paths` (required): question paths inside the form, `/`-separated, as the audit matches them exactly (`audit/analysis_config.py`); a leading `/` or `form/` is stripped.
- `recent_days` (default 30) is the window selected first; `window_options` (default `[30, 60, 90, 180]`) are the choices offered. `title` (default `Photo audit`) prefixes the audit title.
- `image_source` (optional; `"connect"` default | `"commcare_hq"`): where the review screen reads the photos from. `"connect"` proxies Connect's export image endpoint, as every audit always did. `"commcare_hq"` reads each photo from CommCare HQ with the **reviewer's own** HQ sign-in (`/audit/image/hq/...`); a reviewer who has not connected CommCare HQ in Labs sees a "Connect CommCare HQ" prompt instead of the photo. Use it for an opportunity whose photos Connect does not hold as usable files. Any other value draws no button (a config mistake is not quietly audited from the wrong place). A non-default source is sent as `criteria.image_source` and appended to the tag (`...-<username>@commcare_hq`); the server also folds it into the resume key, so asking again with a different source makes a new audit rather than returning the old one.

A click calls `actions.createAudit` for that one worker in that one opportunity: `granularity: "per_flw"`, `selected_flw_user_ids: [<username from the worker key>]`, `audit_type: "date_range"` from (last visit - days + 1) to the worker's own last visit (`byFLW[].lastVisit`; else their newest case's, else the run's as-of date, else today), both inclusive; `image_audits: [{image_path, reviewers: []}]`, so a visit with ANY one of the photos is included, only those photos are kept, and no AI reviewer runs; `criteria.tag` = `photo-audit:<hash of the sorted paths>-<the worker's username>` (plus `@<image_source>` when it is not `connect`); and `workflow_run_id` (the run). The page then follows the creation task (`actions.streamAuditProgress`) and says what it made: the number of photos, or that no visit in the window had any of them (the button is offered again). A reviewer passes or fails each photo in the audit review screen, under Audits for the opportunity (`/audit/?opportunity_id=<id>`).

Asking again returns the audit already made, rather than a second, only within the **same run**: `run_audit_creation`'s resume key is the run plus (opportunity, tag, start, end) (`audit/run_checkpoints.py`). The programme report, the opportunity report, the worker review and each weekly run are different runs, so the same worker and window asked for from two of them makes two audits. Changing `image_paths` changes the tag, so it makes a new audit even in the same run.

### Optional: worker filters (registry `display.worker_filters`, not config)

A checkbox over the worker table of `indicator_report_render.js` that keeps only the workers carrying a per-worker flag (for example a test group) is declared in the bound **registry**, not in the workflow config. It sits next to every other label and column the report takes from the display contract. Every report bound to the registry gets it, and a saved run keeps the filters it was built with: `display.worker_filters: [{indicator, label, default?}]` (`semantic/display.py`; the flag indicator and how to keep it off the scorecard are described in `user_docs/semantic-layer.md`, "Worker filters"). Only the worker table's rows, count and action buttons follow the filter. Tiles, trends and organisation/opportunity rows do not.

---

## 13. Semantic registries (indicator definitions as data)

Use this section when a report's figures are **indicators**: a numerator over a denominator, graded against bands and a minimum denominator, at several levels (programme / LLO / opportunity / worker / month). Don't compute them in render code. Put the definitions in a **semantic registry** and let the engine compile them to SQL. The page then only displays and grades what comes back, and an indicator edit reaches every report bound to the registry without a deploy. The full user-facing guide is `user_docs/semantic-layer.md`; engine internals are in `connect_labs/semantic/`.

### The registry is general; KMC is one example

A registry is three documents. `properties_doc` holds the MODEL, the constants, the per-entity aggregates and the properties. `indicators_doc` holds the measures, suppression rules, `defaults` and `series`. `deployment` holds optional facts: `llo_map`, credibility `settings`, `app_asks`, `asks_as`. The model says what the engine counts:

```yaml
entity: {
    name: beneficiary,
    plural: beneficiaries,
    key: entity_id,
    cohort_date: first_visit,
    worker: last_visit, # optional: alphabetical (default) | first_visit | last_visit
  }
visit_columns: # derived per-visit columns added to Layer 1
  - { name: is_approved, word_match: { column: status, word: approved } }
  - { name: is_flagged, sql: 'COALESCE(flagged, FALSE)' }
  # window kinds: the case's previous visit (the value, or the GPS distance from it)
  - name: prev_date
    previous:
      { column: visit_date, partition_by: [entity_id], order_by: visit_date }
  - name: metres_moved
    distance_from_previous:
      { lat: lat, lon: lon, partition_by: [entity_id], order_by: visit_date }
  # 1 / 0: any OTHER visit of the group within 20 m, before or after (a lookup takes near_other too)
  - name: near_another
    near_other:
      {
        lat: lat,
        lon: lon,
        within_m: 20,
        differs: entity_id,
        partition_by: [username, visit_date],
      }
pipelines:
  entity: visits # + extra_fields: {<column>: <pipeline alias>} -- same forms, another pipeline's paths
  lookups: # another SOURCE's own rows (CommCare HQ forms), joined per opportunity on a key
    reg:
      pipeline: registrations
      on: entity_id
      key: case_id
      fields: { eligible: eligible_flag }
      pick: latest
# weight_series: {...}               # optional per-entity reading series (KMC's weights); needs value_column
```

Two examples ship: `registry/visit_quality` (per beneficiary, generic Connect visit columns, series Q, no LLOs) and `registry/kmc` (per baby, weight series, LLOs, one family `KMC` with slug ids such as `mortality`). Copy the closer one. `indicators_doc.series` declares the family; in a registry declaring one, every indicator belongs to it whatever its id looks like. With several, an indicator names its family by `meta.series` or an id prefix.

### Tools

| Step                                | Tool                                                                                                                                                                                                                                                               |
| ----------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Start a registry                    | `semantic_registry_create` (`seed_from: 'visit_quality'` or `'kmc'`, or pass documents). Needs its home scope: one of `organization_id` / `program_id` / `opportunity_id`. A create with none is refused.                                                          |
| Check before saving                 | `semantic_registry_validate`. It compiles at every scope the registry can have, and allow-lists every SQL fragment: no subqueries, no other tables, no comments, constants numeric.                                                                                |
| Add, replace or remove an indicator | `semantic_registry_update` with `upsert_measures` / `upsert_properties` / `upsert_aggregates` (by `name`; `insert_after` places new ones), `remove`, and `expected_version`. Validated against the merged registry. Send whole documents only for a rewrite.       |
| Change one indicator's display keys | `semantic_registry_set_indicator_meta`. The smallest edit there is: one meta key, nothing else resent.                                                                                                                                                             |
| Read the exact logic                | `semantic_registry_explain`. Pass indicator IDs; with none, you get the index.                                                                                                                                                                                     |
| Delete a registry                   | `semantic_registry_delete` with `registry_id` and the one home scope it lives in. Needs write access to that scope. Refused while any workflow's `registry_source` binds it (the refusal names them); the check covers every scope you hold plus shared workflows. |
| Bind a report                       | `workflow_update_definition` patch `registry_source: {registry_id: N}`, or `workflow_create_from_template(..., registry_source=...)`. Omitting it seeds a private copy.                                                                                            |

Registry writes only succeed from the record's **home scope** (the organisation, programme or opportunity it was created in). A shared record can be read and bound from anywhere.

### Render contract

```
GET /labs/workflow/api/<workflow_id>/semantic/?scopes=opportunity,flw[&series=<family>]
    [&as_of=YYYY-MM-DD] [&flw=<opportunity_id>::<username>] [&catalog_only=1] [&registry_id=<candidate>]
→ { rows: [{scope, opportunity_id?, username?, llo?, cohort_month?, case_id?, n_cases,
            <measure>, <measure>_numerator, <measure>_denominator, <measure>_suppressed?, anyrec_<input>?}],
    measures: <catalog: titles, units, directions, bands, min_denominator, inputs…>,
    deployment, cold_cache, partial_cache, opportunities_missing,
    lookups_missing: {<lookup>: [opportunity ids whose lookup pipeline has no cached rows]}, … }
```

- **Grade in the page, from `measures`**: minimum denominator, bands, n/a from `anyrec_*` and `inputs`, and not-credible from `_suppressed`. The SQL returns counts only. (Better: save runs with the `semantic_snapshot` builder, which grades server-side, and render the stored payload -- as every KMC report now does.)
- Show `cold_cache` / `partial_cache`. A cold cache reads as zeros, not as "no data".
- `scopes=case` returns one row per entity. Use it for drill-downs and for checking numbers.
- `registry_id=` evaluates a candidate registry without binding it.
- The definitions popup reads `/labs/workflow/api/<workflow_id>/indicator-definitions/` (`?format=json|md|sql`).
- Saved runs: `snapshot_inputs: {builder: semantic_snapshot, series, scopes, case_index: {pipeline, fields, date_fields}, credibility, …}` (see §9 and `kmc_programme_metrics.py`).
- Two per-worker blocks a registry measure cannot express are computed by the same builder from a visit-level pipeline, each opt-in on the spec: `dq_flags` (`semantic/dq_flags.py`, stored as `snapshot.dqFlags`) and `visit_locations` (`semantic/visit_locations.py`, stored as `snapshot.visitLocations`: how often a visit was recorded away from the baby's usual place and beside another household, the busiest 100 m spot, quick switches between households). List the block's pipeline in `snapshot_inputs.pipelines` too, or it has no rows. Neither is handed down to opportunity reports.

### Don'ts

- Don't hand-write Layer 1 SQL. It is generated from the pipeline named in `pipelines.entity`, and that's where form paths and their fallbacks live.
- Don't copy indicator logic into render code. That's the two-copies drift the semantic layer exists to end.
- Don't create a report from a template without `registry_source` when a registry for that indicator family already exists.

---

## 14. Workflow actions, and sharing a run with an agent

Two separate things. Neither one depends on the other.

### Workflow actions (`config.actions`)

An action is something a workflow lets you **do**, such as "Initiate AI coach". You define it once, and every entry point runs the same code (`connect_labs/workflow/actions.py`):

- **A button on the report.** Render code calls `actions.runAction(key, {workers: [{key}]})`. The runner previews the action in its own dialog and runs it only when the person confirms. `view.workflowActions` lists the declared actions so a render can draw their buttons (`indicator_report_render.js` does).
- **The labs MCP.** An agent calls `workflow_run_action`. That agent can be a person's own, signed in with a PAT, or canopy acting as the visitor on a page that shares its run.
- **A coaching send is a click, never the agent's call.** A `start_ocs_outreach` preview, as the agent gets it from `workflow_run_action`, carries no `confirm` (`sent_by: "click"`, and `next` says where the person clicks). `workflow_run_action` is an MCP Apps tool (SEP-1865; `_meta.ui.resourceUri = ui://labs/workflow-action-preview`, `connect_labs/mcp/ui/`): a host such as canopy renders its result as a View that previews again AS THE VIEWER through the app-only `workflow_action_preview_view` -- each worker's picture inline as a `data:` PNG, and that viewer's own token -- and commits through `workflow_run_action` on the viewer's click (Send to the worker; Send to me (QA test) with `deliver_to`, staff only; Not yet). The run page's button is the other way to send. **Through canopy every action type is sent this way** (a follow-up task files in the person's name too): the agent's preview carries no `confirm`, the View shows the action's own button and gets the token, and the commit runs only on canopy's `Canopy-View` for the View's call. Only on a person's own connection (their PAT or OAuth sign-in) do other action types keep the agent's two-call flow (preview, the person's yes in chat, commit).

```python
"config": {
    "actions": [
        {
            "key": "initiate_ai_coach",       # the workflow's name for it
            "type": "start_ocs_outreach",     # which framework action it is (actions.ACTION_TYPES)
            "label": "Initiate AI coach",     # what its button says
            "defaults": {"bot": "<OCS bot id>", "prompt": "..."},
        }
    ]
}
```

- **Types are framework code, not render code.**
  - `create_task` makes one follow-up task per worker, attached to the run.
  - `start_ocs_outreach` makes that task plus an Open Chat Studio conversation. On synthetic opportunities it attaches a sample coaching conversation instead, and no message is sent. Two optional arguments:
    - `workers[].indicators` — the indicator keys (e.g. `["SF_P1", "SF_P3"]`, worst first) that worker is coached on. Stored on the new task as `task.data["coaching_indicators"]`, the denominator `/labs/workflow/api/chatbot-status/` reads for coaching progress.
    - `deliver_to` — a QA redirect: a ConnectID username that receives the conversation instead of the worker. The task is still the worker's; the OCS `session_data` (and the task's AI-session record) carry `qa_recipient` and `on_behalf_of`. On a synthetic opportunity it makes a **real** OCS call, so staff can QA the actual bot from a synthetic report. Dimagi staff only (`utils/dimagi_user.is_dimagi_user`; anyone else gets `forbidden`), one worker per run (several redirected workers would share one OCS participant), never a declaration default (`declaration_problems` refuses it), and part of the confirmed arguments, so the preview states it per worker (`sending_to`) and the token is bound to it.
  - **On an indicator report, each worker is briefed from the run's grading** (`workflow/coach_briefing.py`, reading `workflow/run_grading.py` -- the same cells `workflow_run_indicators` returns). A worker item with no `prompt` of its own gets a `BRIEFING (system text ...)` block naming the programme (the registry's `display.title`, else the workflow's name), the worker, and their red then yellow indicators in registry order (`meta.flw_applicable` not false only), each as `<label> [<ID>] — <numerator> of <denominator> (<pct>%), band <red|yellow>`; the action's own `prompt` is appended under `Programme team's note:`. That shape is a contract with the coaching bot (ACE `lib/coach-briefing.ts` `renderBriefing`). The topics become the item's `indicators` unless given. **An item that gives `indicators` chooses its topics**: the briefing covers exactly those indicators (`coach_briefing.chosen_topics`), whatever their band -- so a person can focus a conversation on one metric, or add an on-target one such as a verification figure -- red then yellow then the rest, in registry order; a chosen indicator the worker has no figure for is dropped, and the item's `indicators` become what was kept. A worker none of whose chosen indicators has a figure is skipped (`none of the chosen metrics has a figure`). A band that is not red or yellow reads `band green`, or `band none` when the cell has no band. A worker with nothing red or yellow is left out and listed in the preview's `skipped` with the reason; if nobody is left, the preview has no `confirm`. The preview's `arguments` carry the composed briefings, so committing them never re-grades. On synthetic data the preview names the DECLARED bot and says (`synthetic_note`) that no message is sent; `qa_redirect: true` tells a page it may offer `deliver_to` (Dimagi staff, one worker). **A registry can say what the coach may discuss** with `meta.coach` on its indicators (`coach_briefing.coach_plan`, served in `cMeasures`; see `user_docs/semantic-layer.md`): then only `topic` indicators are topics, in their `coach.order`, each raised when it or one of its `part_of` figures is red or yellow (or chosen) on at least `min_n` cases, its parts listed under it as `   - part of this topic: ...`; every other figure the worker has goes into a `Context (do not discuss -- background only ...)` section the coach may use but never raises (chosen `indicators` cannot make one a topic), dropped first when the briefing is too long; and a worker with no topic is skipped (`nothing to discuss`) even with text of their own. A SAVED run is briefed with today's `coach` settings, and a figure its frozen catalog left unbanded is banded by today's thresholds for the briefing only (`actions._with_live_coaching`). **Open Connect tasks as a topic**: an action that declares `open_tasks_topic: {name_contains, label?, order?}` in its `defaults` (e.g. `{name_contains: "relearn", label: "Open relearn tasks", order: 3}`) has each worker's open Connect tasks of that kind (no `completed_at`, status not completed) read from Connect's assigned_tasks export as the briefing is written -- not from the report's pipeline cache -- and raised as one topic `Open relearn tasks [OPEN_CONNECT_TASKS] — GPS Relearn (assigned ..., due ...), not completed, band red`, placed by `order` among the coach topics. A worker with one is always briefed, the topic is never dropped to fit, it is not an indicator (not in the item's `indicators`, not charted), and if Connect cannot be read the preview is refused rather than sent without it. The report render offers the coaching button only to workers with something red or yellow.
  - **A briefing is never sent to the worker** (`tasks/ai_sessions.py`). OCS's `trigger_bot` `prompt_text` is written up by a generic LLM call outside the bot's pipeline, so a briefed conversation instead sends OCS `message_text` -- a fixed opening, verbatim: `Hello <first name>! This is a short, friendly check-in about how your work has been going. Is now a good time to talk for a few minutes?` (plain `Hello!` when the `Worker:` line looks like a username or code) -- and puts the briefing in `session_data.coach_briefing`, which the coaching bot reads as `{session_state.coach_briefing}`. The preview shows that line per worker as `opening`. Any non-briefing `prompt` keeps the `prompt_text` path.
  - **`include_image: true` (default false; a workflow's `defaults` may set it) attaches a picture of each briefed worker's own figures; `picture` says what it shows** -- see "Coaching charts" below. The session state gains `coach_image_url` -- `LABS_PUBLIC_URL` + `/labs/coach-image/<signed token>/` -- and `coach_image_caption`, one sentence naming the topics (no numbers, no peer names). The link names the frozen chart the preview showed (a `CoachChart` row) and expires after 7 days; the PNG (landscape: 1200 x 800, a case summary 1200 x 900; Connect's theme) is drawn from it on each fetch. Open Chat Studio fetches it with `Authorization: Bearer <PAT>` where the PAT has the `coach-images` scope (mint one at `/labs/mcp/tokens/`, "Coaching pictures only"); any other token is refused, and the MCP server and export API refuse a `coach-images` token. A signed-in Labs user may also open the link in a browser (to see the picture before sending, e.g. in the canopy panel beside a run): the link carries the worker's `opportunity_id`, and the view opens it only for a live Labs sign-in that clears the same opportunity-access check the MCP tools use. A request with a Bearer header is always judged as the token's; a link with no `opportunity_id` opens for the token only. Only a briefing gets a picture -- a worker whose `prompt` is free text gets none -- and the preview shows it per worker as `image: {url, caption, chart}`.
  - `start_playbook` opens a conversation with each worker in their Connect app (labs Messaging over PersonalID, `connect_labs/messaging/`) under one of the program's messaging playbooks: `playbook` (usually a declaration default), `program_id` (default: the run's) and `context` (the facts a flow fills in, e.g. `{item, days_left}`). The preview shows each worker's exact `opening` (and `held_until` in quiet hours), or `left_out` with the reason (eligibility, caps, consent, STOP); if nobody can be messaged there is no `confirm`. The person's confirm is recorded as the thread's approval (`approval.via = workflow_action:<execution id>`), and a retry never opens a second thread. A playbook approved `per_send` takes one worker at a time; nothing is sent while `MESSAGING_ENABLED` or the program's own messaging switch is off (the preview says so, `messaging_off` / `program_off`).
  - `create_audit` makes an AI image audit for each worker from a **saved audit setup** (`setup`: an id from `/audit/api/setups/`, made once with the audit creation wizard's "Save as setup"; `connect_labs/audit/setups.py`). It creates one session per opportunity (an item's `opportunities`, all of them the workflow's; by default the worker's own), as the person, linked to the run, by running `run_audit_creation` inside the action's task. The preview names the setup and says what each worker's audit covers. `dry_run: true` shows the preview with a "Test mode: nothing will be created" note, records what would be made, and creates nothing. A retry never makes a second audit. The audit-reviews page (workflow 30017) is the first user.
  - `create_connect_task` assigns a task in **Connect itself** (relearn or OCS, not a Labs task) to each worker, as the person, through Connect's task create API (`POST /export/opportunity/<id>/assigned_tasks/create/`, CI-1060; `workflow/connect_tasks.py`). Name the type by `task_type_name` (its name in Connect) or `task_type_id` (its uuid): the preview reads the opportunity's active task types, names the one it found and binds the confirm to its id; an unknown, inactive or ambiguous type leaves `needs: ["task_type"]` and no confirm. The due date is fixed at preview: `due_date`, else today + `due_in_days` (default 7). Connect allows it only to a program manager of the opportunity, with a Labs sign-in that carries Connect's `write` scope (a token from before that scope was added: sign out and in once). A type already assigned to the worker counts as done; a retry never assigns twice. Example declaration: `{"key": "relearn_document_photo", "type": "create_connect_task", "label": "Relearn: Document Photo", "defaults": {"task_type_name": "Document Photo Relearn", "due_in_days": 7}}`.
  - `send_push_notification` sends a one-way push notification to each worker's **Connect app**, the one Connect's Send Message page sends, as the person, through `POST /api/opportunities/<uuid>/workers/message/` (commcare-connect #1897; `workflow/connect_messages.py`). The caller gives `message` (at most 1,000 characters) and an optional `message_title` (100; blank reads "Notification from Connect"); every worker gets the same text and the preview shows it exactly. Connect names an opportunity by UUID only, so the declaration must carry `defaults.opportunity_uuids` (`{"<opportunity id>": "<uuid>"}`); a caller cannot change it, and a worker on an opportunity it does not list is refused. The person must be an admin of an organization that manages the opportunity in Connect, with a Labs sign-in that carries Connect's `write` scope. A result's `sent` means Connect queued it, not that the phone showed it. When Connect gives no clear answer the result carries `maybe_sent` and a retry does not send again. It files no Labs task, and synthetic opportunities are never sent anything.
  - A type is an `ActionType` in `ACTION_TYPES`: its argument schema plus an `execute(ctx)` that does ONE worker and writes what to record into `ctx.record`. A declaration's `type` is resolved by looking it up there, both to describe the action (`declared_actions`) and to run it (`execute`). To add a type, add one entry; nothing else dispatches on it.
  - A config entry with no known `type` is not offered. §10's catalog entries document render-code buttons; they are not actions.
- **Checked when it is saved.** `workflow_update_definition` refuses a `config.actions` with an unknown type, a duplicate or non-slug key, or `defaults` that don't fit the type's schema (`actions.declaration_problems`). A test holds every template's declaration to the same rule.
- **Preview, then commit.** Running an action takes two calls.
  - The **preview** returns exactly what would happen: the workers, the bot and the text. It also returns a single-use `confirm` token, bound to the person, the run, the action and those arguments.
  - The **commit** must carry that token. Change anything in between and it is refused.
  - `needs` lists what the preview is waiting for: `bot` (choose from `bot_choices`) or `connect_ocs` (the person connects OCS at `connect_url`).
- **It runs in the background, as the person.** Execution is the `execute_workflow_action` celery task. It uses the person's stored Connect token (`UserConnectToken`) and OCS token (`UserOCSToken`, saved when they connect OCS). No browser is needed.
  - Each task is filed in its **worker's** opportunity, which matters on program reports that span several.
  - `WorkflowActionExecution` records who ran the action, through which entry point (`page`, `mcp` or `canopy`), for which workers, and the outcome per worker.
- **On a page** (a workflow with no runs, [§16](#16-pages-the-scope-prop-and-settings)) the same two steps run within the page's scope (`actions.PageScope`) at `api/<definition_id>/page-actions/<key>/preview/` and `.../run/`, from the page's buttons only (the MCP's `workflow_run_action` stays run-bound). The execution records `page_scope` (e.g. `program:25`) and no `run_id`.
- **Off by default, and never inherited from a template that says nothing.** Set it per workflow with `workflow_update_definition`.

### Coaching charts (`workflow/coach_charts/`)

The picture a coaching conversation sends is a CHART: an agent (or a person) decides **what** it shows; Labs supplies **every number** and draws it in **Connect's style**. Owner requirements, 2026-10-09.

- **Web-native specs.** A chart is a Vega-Lite spec plus Labs' named datasets. Today Labs renders it server-side to PNG (`coach_charts/render.py`, `vl-convert-python`, exact-pinned) for Open Chat Studio and the phone; later the same spec and resolved data can render live in a phone webview. Sizes are CSS pixels for a phone: 540 wide, drawn at 2x, so the PNG is 1080 px (a chat bubble shows ~930 px). The smallest themed text is 20 CSS px (40 px in the PNG); a chart taller than 2400 px or over 1 MB is refused.
- **One theme, forced.** `coach_charts/theme.py` holds Connect's design tokens -- Work Sans, brand deep purple titles, the brand band colours (sunset / marigold / green-600), border-light tracks, `rounded-lg` radii -- each with its source in `dimagi/commcare-connect` recorded beside it. `render.themed` drops a spec's own `config`, `background`, `padding`, `autosize` and `datasets` and installs `THEME` as the whole config, so no chart can restyle itself. Nothing loads from outside: `allowed_base_urls` is empty. Work Sans ships in `coach_charts/fonts/` (SIL OFL).
- **A style library.** Named types in `coach_charts/types.py`, each a function from params to a spec that reads only Labs' named datasets:
  - `topic_bars` -- today's card: per topic the label (wrapped to three lines), the figure in bold (`31 of 73 · 42%`) and a bar of numerator over denominator in the band's colour. The default, and what every link signed before charts existed still draws (`coach_image.render_png`).
  - `peer_comparison` -- per topic, the worker's bar (`You`, in the band's colour, or indigo when unbanded) beside one grey bar per anonymous peer, each value at its bar's end. Params: `topics` (at most 4), `max_peers` (default 6, at most 12).
  - `trend` -- per topic, the worker's line over the saved runs (one point per week, ending with this run); with `peers: true`, one thin grey line per anonymous peer, labelled at its last point. End labels are placed by Labs (`types.end_labels`): peers ending within half a line share one label (`Peer A, B`; `3 peers` for more), labels are spread at least a line apart and kept inside the plot, and the worker's `You` stays bold indigo. Params: `topics` (at most 3), `weeks` (2-26, default 8), `peers`, `max_peers`.
  - **custom** -- for when no type fits: the agent's own Vega-Lite `spec`, reading Labs' datasets by name (`{"data": {"name": "peers"}}`), drawn in the same forced theme (`coach_charts/custom.py`). Params: `topics`, `weeks`, `peers` (peer lines in `history`), `max_peers`. A single or layered view is fitted to the phone's width, axes included; a wider concat is redrawn at a smaller scale down to 1.6x, then refused.
- **Every value comes from Labs** (`coach_charts/datasets.py`). The datasets are resolved from the run's grading as the viewer reads it, and from the workflow's completed runs in the same scope (`load_history`, cached per viewer on the history version):
  - `worker_topics` -- the worker's own figures, one row per topic (`i, key, label, label_lines, unit, band, value, n, numerator, denominator, pct, figure_text, who: "You"`);
  - `peers` -- the same topics for other workers on the run (`i, key, label, unit, who, value, n, band`);
  - `history` -- week by week (`week, t, i, key, label, unit, who, value, n`).
    A custom spec is sanitized: any other `data` (`values`, `url`, generators), top-level `datasets`, constant positions (`datum`), literal text marks or text/tooltip `value`s, `calculate`s that read no field, `params`, image marks, links, font settings, `config`, colour `scheme`s and colours outside the palette are STRIPPED and listed in the chart's `notes`; a spec reading none of Labs' datasets, over 20 KB, or nested deeper than 24 is refused. Topics must be per-worker indicators of the run (`flw_applicable` not false).
- **Peers are anonymous, per user.** A peer is `Peer A`, `Peer B`, ... -- lettered in a keyed-hash order of (run, worker key), so stable for a run and revealing nothing -- and nothing else of theirs (name, username, organisation, key) enters a dataset. Only workers in the grading the viewer can read are peers; no team average is computed. Every string a chart carries (its spec's titles and its caption) is checked against the other workers' names and usernames (`chart.identity_terms`): a chart that names one is refused (`peer_identity`).
- **A chart is frozen** (`coach_charts/chart.py`, `build_chart`): `{v, type, params, spec, datasets, caption, alt, notes}` -- the spec plus the resolved data, drawable anywhere, read from the run once. The caption and alt text are Labs' own words (e.g. "A bar chart of Ibrahim's figures beside 2 other riders (unnamed: Peer A, Peer B, ...) for: ..."), never the request's. `chart.png` draws it, cached by content id. _(How an action asks for one: next stage.)_

### Case coaching: case states (`semantic/case_states.py`, `workflow/case_briefing.py`)

A coaching conversation can be about ONE CASE (in KMC, one baby) instead of a worker's indicators. Owner's loop, 2026-10-09: a worker gets about one case conversation a week, about one case and one case state; it runs per opportunity; Labs is deterministic (which case is in which state, the facts, the pictures) and the canopy agent on the opportunity's workflow plans (which worker gets which case this week, and why); the person approves the send.

- **A case state is registry data, not Python.** It is a Layer-2 `bool` property of the entity, named `case_state_*`, computed **as of the run's report date** (the `visits` CTE already drops later visits), with a `case_state:` block saying what it is for coaching (validated by `case_states.case_state_problems`; full grammar in `user_docs/semantic-layer.md` § Case states):
  - `tone` (`celebrate | check | concern | urgent`) and `priority` (lower = more urgent; unique) -- a case in several states is coached on its most urgent;
  - `date` (the column dating its evidence), `evidence` (columns the agent is shown), `facts` (a template filled from the case row -- `{column|filter}`, filters `int 1dp abs signed date day days grams`; a list of `{when, text}` picks the first whose `when` column is truthy);
  - `picture` -- one of the generic picture types below, with its own keys;
  - `coach: {approach, next_steps, limits}` -- how a coach should talk about it, the step to agree, and what the data cannot tell. **Required for a send**: a state without the property's `means` or any of the three is refused at preview.
    The registry also declares `case_about` (the "About this case" line, a template or choice list) and `case_series` (what a visit line and a picture read per visit: `{name, column, label, format: grams|hours|number|text, line, missing, unit}`). The `kmc` registry declares four states -- `case_state_danger_unreferred` (10, urgent), `case_state_weight_check` (20, check; the registry's own `pct_impossible_weight_changes` rule, the 800-5,000 g gate and the same weight three weighings running -- a series with any is a weight check and nothing else), `case_state_faltering` (30, concern) and `case_state_thriving` (40, celebrate) -- exclusive by their SQL, and one `count_case_state_*` indicator each (`flw_applicable`, category "Case coaching"). Their coach text was seeded from ACE `lib/coach-briefing.ts`. Nothing in Python knows a KMC state.
- **Saved runs carry them.** A template whose `SNAPSHOT_INPUTS.case_index` has `case_states: true` (`kmc_programme_metrics`, so `kmc_opp_report` and the programme report) stores every case state property and what its facts and picture read in each case row, and the catalog (label, means, tone, priority, date, evidence, facts, picture, coach) as `snapshot.caseStateCatalog`. **Labs keeps no coaching history of its own** (owner, 2026-10-09): the agent reads earlier weeks' case indexes (`workflow_history_runs` with snapshots) and each case send's task, which records `case_coaching: {case_id, case_name, case_state, coached_on, qa_test}` beside `coaching_indicators: [case_state]` (`workflow_action_status` lists a run's sends).
- **Finding cases: MCP `workflow_run_cases(run_id, scope, opportunity_ids?, case_state?, worker_keys?, detail?, per_worker=5)`**, the case-level sibling of `workflow_run_indicators`. Without `worker_keys` it answers a SUMMARY (`detail: summary`): per opportunity the case-state counts and its most urgent workers (3 each across several opportunities, all of them for one), each with their counts and ONE most urgent case (entity id, name, case_state, date, facts). `worker_keys` (or `detail: cases`) gives the full per-worker case lists (most urgent cases, facts, evidence values, date) and the catalog with its coach text. `opportunity_ids` narrows the read to some of the run's OWN opportunities -- a drill-down inside the page's scope (the page hold checks only `run_id` and the scope keys), never a second scope: an id outside the run is refused (`PERMISSION_DENIED`, `outside_run`). Only what is asked is evaluated: the drilled opportunities, or the opportunities of the workers named. A completed run that stored a case index answers from it (`source: stored`); otherwise the cases are evaluated as of the run (`live`): the opportunities not yet kept in ONE pass (`snapshot_builders.case_rows_of`), each opportunity's list then kept per person for 15 minutes (`case_briefing.RUN_CASES_SECONDS`, keyed by the definition's version and the report date -- an edited registry or pipeline is seen when that lapses); one worker's cases come from their whole opportunity's evaluation, as the preview reads a case, so a repeat read, a drill-down after the programme read and the case preview that follows (`CaseSource.case`) evaluate nothing. An opportunity with no case is not kept (its raw visits may be cold). Two reads of the same opportunities at once evaluate them once. The answer's `timing` says where the seconds went (`resolve`, `evaluate`, `roster`, `total`). Visits are read as the caller, through the same access checks as the other run readers; through canopy it runs only on synthetic opportunities (case-level rows never go back through canopy on real data, the explorer's rule).
- **The send** is `start_ocs_outreach` with a worker item `case: {id, case_state?, earlier?}` -- no `prompt`. Labs reads the case's row as of the run, checks it is that worker's case and that it is in the state asked for (omitted: its most urgent), writes the case briefing below from the registry and draws the state's picture. `earlier: {date, label, agreed}` -- worked out by the caller, never looked up by Labs -- adds the follow-up line. Everything else is the action's: the preview, the confirm token (bound to the briefing and the frozen chart; the commit re-reads nothing), the fixed opening message, the click-to-send rule, `deliver_to` for Dimagi staff. On a synthetic opportunity the canopy card offers only Send to me (QA test).

  The briefing is a contract with the coach bot (ACE `lib/coach-briefing.ts` `renderCaseBriefing`), byte for byte:

  ```
  BRIEFING (system text — do not show to the worker)
  Programme: <registry display.title, else the workflow's name>
  Worker: <worker display name, or username>
  Case: <case display name (registry display.entity.label_field)>
  About this case: <the registry's case_about, filled>
  Topic: <case state label> [<case state property name>]
  What it means: <the property's means>
  How to talk about it: <case_state.coach.approach>
  The step to agree: <case_state.coach.next_steps>
  What it does not tell you: <case_state.coach.limits>
  What the data shows: <the case state's facts, filled from the case>
  Earlier coaching on this case: <d Mon yyyy> — <label>; agreed: <step | none>   (only when given)
  Visits, oldest first:
  - <d Mon yyyy>: <each case_series line, joined by "; ">
  Follow your conversation steps from the opening.
  ```

  A value the case does not hold is written `not recorded` (or the series' own `missing` words).

- **On the KMC Worker Review's case panel**, "Coach about this baby" appears when the workflow declares a `start_ocs_outreach` action and the case is in a case state today (`api/<id>/case-states/?rows_opportunity_id=&case_id=` answers `{case_state, label, facts, case_states, username}`). It calls `actions.runAction(key, {workers: [{key, case: {id, case_state}}]}, {qaOnly: true})`: the dialog shows the picture, the facts, the opening and the briefing, and offers ONLY "Send to me (QA test)" -- `deliver_to` is the viewer's own PersonalID username, remembered in this browser. `runAction`'s third argument `{qaOnly}` does the same for any render.
- **Audit reviews: MCP `workflow_run_reviews(run_id, scope, review_ids?, status?)`**, read-only, for an audit-review workflow (one with `config.audit_source_workflow_id`, e.g. the KC Audit Review Portal; `audit_reviews/`). Each review: `id`, `subject` `{level: program | llo | opportunity | flw, entity, key, label, opportunity_ids}` (for an FLW `key` is the worker key `<opportunity_id>::<username>` that `workflow_run_cases` and `workflow_run_action` take, with `username` and `worker_keys`), `status`, `opened_at` / `closed_at`, `metrics` (the indicators that triggered it: band and change when it opened, the followed report's `source_run_id`, and `latest`) and `record` (actions and comments: author, at, text). Dimagi staff only (the audit reviews API's rule). Only reviews about the run's own opportunities; a `review_ids` value outside the run is refused (`outside_run`), and so is a review about an opportunity the visitor cannot access (`no_opportunity_access`, checked with `workers/access.accessible_opportunity_ids`) -- a refusal, never a shorter list. It reads the world as the page last built it (`service.world(auto_apply=False)`: never records a decision, never creates the `AuditSource`) and audit-logs one `list` event per opportunity, as `data_query` does. In `workflow:read`. The review page also shares the open review with the agent (`drilled.review_id`, `worker_key`, ...).
- **The case's name** is the registry's `case_name` (KMC: "Baby Amina · mother Hauwa Musa", from the visits' `child_name` / `mother_name`), else its label field ("Beneficiary 694"): in the briefing's `Case:` line, on the picture and in `workflow_run_cases`.
- **The pictures** are generic Labs-authored types (`coach_charts/case_types.py`), filled from the case row and its visits by `coach_charts/case_chart.py` as the state's `picture` says. The KMC states are all `case_summary` (`coach_charts/case_summary.py`): the state as title, the case's name, a banner of facts (sex, age, birth weight and gestation, who gives KMC) and a 2x2 grid of registry-chosen panels, in the registry's order -- weight against the healthy-growth band, skin-to-skin against its target (a registry constant), feeds in 24 h against their minimum, the visit timeline to the run date (the next visit's due window, and the late stretch after it), a checklist, what to do, the signs recorded, milestones -- 1200 x 900 px (Design D: no cards, hairlines between panels, one blue for every chart). Each panel's header carries a status pill worked out from its own config (a band: behind when the rate is under its low; a floor or target: below it; visits: past the due window), the only red or green in the picture; `status: {bad, good}` words it. What does not fit is left out, never drawn smaller. The single-chart types remain: `series_vs_reference` (a series above a shaded reference band, a star at the latest reading, an optional badge), `series_highlight_step` (one step between two readings ringed and labelled, dashed into and out of, with an optional checklist), `series_with_bars` (a series against the band with a second series as bars) and `sign_card` (a card of what was recorded and when -- titled and explained per label by the state's `sign_text` -- why it matters and what to do). Frozen and stored like every coaching chart; the caption is generic and carries no numbers; a picture naming another worker is refused.
- **The case card** (`coach_charts/case_card.py`): beside every `case_summary` picture the preview freezes a CARD -- the same case as a Connect `card-html` message, one self-contained `index.html` (no script, no network, fluid 280-480 px, height from content) for a phone: the state's title and tone, the case's name and banner, the registry's panels top to bottom (series as inline SVG with the reference band, floor and ringed step; visits with the next due window; signs with why each matters; lists), and WHO TO CALL. The contact is the registry's top-level `case_call` (`[{column, label}]`, first column holding a number wins -- KMC: `mother_phone`, NULL until a visits pipeline carries a `mother_phone` field), else the action's `supervisor_contact` (`{label, number}`, usually a workflow action default), else none. A card cannot dial (`tel:` does nothing inside card-html), so the card shows the number and the session gets the link: `chart_attachment` adds `card_url` (`/labs/coach-card/<token>/`, the picture's own signed link and access, served with a `sandbox` CSP) and `card_call` (a Markdown `tel:` line), and the session state gains `coach_card_url` / `coach_card_call` beside `coach_image_url`. The ACE Coach's status node attaches the card's `index.html` in place of the PNG once Open Chat Studio can mark a reply `format: card-html`.
- **Bot.** A workflow names its coach in `config.actions[].defaults.bot` (the KMC case coach is an OCS experiment's public id); Labs never sets it.

### Sharing a run with the embedded agent (`config.agent.share`)

`{"agent": {"share": true}}` puts the canopy SDK's agent panel on the run page (`workflow/agent_sharing.py`). It is off by default and set per workflow.

- **What the agent is handed** is the selection, not the rows: the run, the scope it is filed under and the worker keys (`<opportunity_id>::<username>`).
- **When the report drills** into an organisation, opportunity or worker, render code calls `view.shareSelection({visible_ids, drilled})`, and the agent follows. That call is a no-op on a page that does not share.
- **The agent reads the run as the visitor.** `workflow_run_context` gives the indicators with their thresholds and the workflow's actions. `workflow_run_indicators(band="red")` gives the graded cells; bands come from the server's grading, `semantic/snapshot.py:band_of`. `workflow_indicator_explain` explains the bound registry.
- **The agent acts** through the same `workflow_run_action` as everyone else.
- **Canopy calls** to the `workflow_*` run tools are refused on a workflow that does not share. A person's own agent is not affected.

**Which agent, and what to tell it** (`{"agent": {"share": true, "agent": "labsdata", "brief": "..."}}`; set in the run page's **Agent** box or with `workflow_update_definition`):

- **`agent`** is the slug of an agent Labs Admin › Canopy agents shows (chosen there from the agents canopy lists for labs), so different workflows can offer different agents. Absent, it is labs' default agent; the legacy values `"site"` (the default agent) and `"data"` (the agent for data work) still read. An agent canopy declares handles sensitive data, or that labs lets work with sensitive data, runs only on sensitive-data runners, and its token carries the run's reads, the raw data behind it and edits to the workflow and its pipelines confirmed in chat, which stay in Labs (`workflow:read`, `data:read`, `workflow:edit`; page key `labs:workflow:run:data`), and never `workflow:act`. A workflow that chose such an agent, or one not available now, takes no `workflow_run_action` from any embedded agent; its own buttons still work. A choice that is not available (not shown by labs, not listed or not ready in canopy, or not cleared for this workflow's sensitive data) offers no agent rather than another, and the Agent box says why (`canopy_panel.availability`).
- **`brief`** (up to 4,000 characters) is the author's note to the agent: what the workflow is for, what correct looks like, what to check first, known quirks of the form. `data_workflow_context` returns it as `workflow.brief`, read as the visitor; the agent is told to treat it as the author's claim to test.
- **Over production data** the panel still appears only for an agent labs has cleared and canopy vouches for on each call (`docs/canopy-agent-panel.md`).

## 15. Supply sources (supply chain data, beside pipelines)

A workflow can read the supply chain's own figures — stock in workers' hands, the stores, orders, tenders — as **supply sources**, declared next to `pipeline_sources` (`connect_labs/workflow/supply_sources.py`):

```json
"supply_sources": [
  {"alias": "stock",  "source": "worker_stock",     "item": "rutf"},
  {"alias": "stores", "source": "network_stock",    "item": "rutf"},
  {"alias": "worker", "source": "worker_stock_get", "item": "rutf", "load": "on_demand"}
]
```

- **`source`** is one of the supply chain's READ operations, listed in `supply_sources.SOURCES` (worker stock, worker stock day by day, a worker's timeline, network stock, network tree, the flow, distributions, orders, shipments, tenders, suppliers, checks). A workflow never writes supply data through a source; supply writes become workflow actions (§14).
- **`item`** is a commodity slug or SKU, resolved per programme (ids differ between programmes). **`params`** are fixed settings the source accepts (`window_days` for the stock sources: how many recent days a pace is averaged over). Leave it out to show the pace every supply page shows -- a field worker's last 14 days, a store's last 90 (`resupply.window_for`) -- so a worker never has one run-out date here and another on the Stock page.
- **Scope** follows the workflow exactly as pipelines do: every opportunity in `opportunity_ids` (or the primary), across programmes if the list spans them. Each opportunity is resolved to its programme from the viewer's org data, and every call runs **as the viewer** through `SupplyDataAccess` — the same access rule as the supply pages. A source scoped to the opportunity (worker stock) runs once per opportunity; one scoped to the programme (stores, orders) runs once per programme, so a store is never counted twice.

**Render code** receives `supply.<alias>` (and `view.supply.<alias>`, which a completed run reads from its snapshot):

- `rows` — tagged with `opportunity_id` (a programme-wide row keeps its own, or `null` for a store) and `program_id`.
- `rollup` — computed on the server: counts summed, rates recomputed (worker stock: `workers`, `by_unit[unit].{on_hand, issued, dispensed, unapproved, estimated, unapproved_share}`, `runway` counts by band, `never_counted`, `no_answer_visits`).
- `metadata.per_opp[String(oppId)]` — `{row_count, program_id}` or `{error}`; one opportunity failing never blanks the rest.

`load: "on_demand"` sources are not loaded with the page; ask for them with `actions.querySupply(alias, {args, opportunity_id, as_of})`, e.g. `actions.querySupply('worker', {args: {supply_point_id: 7}, opportunity_id: 10113})`. `args` are the source's per-call arguments (`supply_point_id` for `worker_stock_get`); anything else is refused.

**Saved runs** freeze the aliases `snapshot_inputs.supply` names, loaded as of the run's `period_end`, under `snapshot.supply`. (A completion over the MCP has no viewer request and freezes no supply.)

**Editing without a deploy:** `workflow_update_definition` takes `supply_sources` (checked against `SOURCES`) and `snapshot_inputs.supply`.

**Reference template:** `supply_stock_review` — stock in field workers' hands across the workflow's opportunities: headline, runway (soonest out first), does it add up, a worker's day-by-day history on demand, and the stores behind them.

**The forecast source:** `stock_forecast` (programme-scoped, one row: the whole forecast, over the workflow's opportunities in that programme) joins the children in treatment, read from the visits by the dispensing rule's `cases` block, to the stock at every worker and store, and lays need forward week by week: committed to open cases, plus new children projected from each worker's last three weeks of enrolment. `params` takes `course_size` (the course to assume when neither the visits nor the commodity give one), `horizon_weeks` and `scenario`; `args` takes `scenario` and `horizon_weeks` per call, so a page's scenario control is `actions.querySupply('forecast', {args: {scenario: 1.2}})`. Every assumption comes back under `basis` with where it came from. Without a `cases` block the forecast is each worker's own pace. Template: `supply_stock_forecast`. Design: `docs/superpowers/specs/2026-10-09-supply-stock-forecast-design.md`.

### Showing a workflow inside the supply pages

A programme's supply navigation can carry a workflow as a tab (`supply_chain/workflow_views/`):
`supply_chain_view_pin` with `{workflow_definition_id, label, replaces?, opportunity_id?}`
either stands in for a built-in tab (`replaces: "supply_chain:workers"`) or adds one.
The tab opens `/supply/views/<slug>/`: the same runner, inside the supply header, on the
workflow's newest open run (one is started for today if there is none), read as the viewer.
The page links to the workflow's editor and, when the pin replaced a tab, to that tab's own
page. A pin is a pointer: editing the workflow changes the tab. `supply_chain_view_unpin`
restores the built-in tab. The supply header's date (`?as_of=`) reaches the workflow on its
supply endpoints, so every source that can read a past day reads that one; the run itself,
and anything the workflow reads besides supply sources, stays live. A stock source's past
day means what had happened by then (dated by when each thing occurred), the same meaning
the Stock, Workers, Network and flow tabs give it (`supply_chain/history/as_of.py`).

## 16. Pages, the scope prop, and settings

A **page** is a workflow definition whose data says `"kind": "page"` (`workflow/page_mode.py`). It is drawn by the same runner, with the same render contract, in **page mode**: no run is created or read, `instance` is a blank in-memory one (`id: 0`, `state: {}`), and the run-only endpoints (`updateState`, `completeRun`, `renameRun`, `getSnapshot`, `saveWorkerResult`, actions) are `null`. `onUpdateState` keeps state in the browser only. A page is the way to build a screen that is not a built-in one -- an organisation's landing page, a programme's home, a supply tab. Start one from the `page_blank` template.

**Where a page is reached.** `/labs/p/org/<slug>/<page.slug>/`, `/labs/p/programme/<id>/<page.slug>/`, `/labs/p/opportunity/<id>/<page.slug>/` (`workflow/page_views.py`). With no page slug, the scope's **home**: the `labs` settings namespace's `home.fill` (`{"workflow": <id>, "program_id" | "opportunity_id" | "organization_id": <owner>}`). The scope in the address is checked before anything is read. `/labs/overview/?organization_id=<slug>` -- an organisation coming in -- lands on that organisation's home when one is set. A page can also fill a Supply tab (the `supply` namespace's `tabs.<key>.fill`); the tab then renders it with no run.

**A scope's pages, and its home, without the MCP.** `/labs/p/<org|programme|opportunity>/<key>/pages/` (`workflow/page_manager.py`, `page_views.PagesView`) lists the scope's pages -- for an organisation, the ones it owns and the ones its programs own -- with which one is home. Whoever may change the scope (Settings' write rule, `scope_config.service.write_refusal`, Dimagi staff included) gets **New page** (title + address, made from `page_blank`, kept in the scope or, for an organisation, one of its programs; opens in edit mode) and **Make home** (writes `home` through `service.update`, attributed and undoable, `via: "pages"`). A page shows its editors **Pages** and **Make this the home page** beside Settings, and Settings' `labs` section picks the home from the same list (the JSON stays, under "Advanced"). `pages` is a reserved page slug (`page_manager.RESERVED_SLUGS`; `workflow_update_definition` refuses it).

**Who owns a page's record.** Like any workflow: an opportunity, a programme, or (pages only) a real Connect organisation (`workflow_create_from_template(template_key="page_blank", organization_id=<id>)`). A labs-only organisation has no Connect id to own records with, so its home is a page owned by one of its programmes; the page still renders with the organisation as its `scope`.

**Props every render gets, page or workflow:**

- `scope` -- the organisation / programme / opportunity in view, with names (`{type, key, organization, program, opportunity, user, programs, opportunities, settings_url, commcare_url}`); an organisation's `programs` and a programme's `opportunities` each carry `page_url`, `supply_url` / `workflows_url`. Built from the viewer's own access.
- `config` -- the resolved Settings (`scope_config/`) for each namespace the definition lists in `config_reads`, e.g. `"config_reads": ["supply"]` gives `config.supply.tabs`.
- `workflows` -- other workflows' runs, from `workflow_sources` (below).

**`workflow_sources`** (`workflow/workflow_sources.py`) -- another workflow's runs, read as the viewer through that workflow's own access:

```json
"workflow_sources": [
  {"alias": "review", "workflow": 8481, "read": "latest_run", "opportunity_id": 10113},
  {"alias": "report", "workflow": 8301, "read": "saved_runs", "program_id": 10112}
]
```

`read` is `latest_run`, `saved_runs` (completed, newest first) or `summary`. Each run carries `url` and, when completed, its `snapshot_summary` -- never the snapshot. An unreadable source arrives as `{error}` under its alias. `actions.queryWorkflow(alias)` reads one on demand. An undeclared alias is refused.

**A page's code runs in a sandbox** (`workflow/sandbox.py`, `components/workflow/sandbox/`; spec `docs/superpowers/specs/2026-10-12-page-sandbox-design.md`). On every route that draws a page -- its address, its workflow URL, edit mode, `?present=1`, a supply tab -- the render code runs in an `<iframe sandbox="allow-scripts">` with an opaque origin and an enforced CSP: it has no labs cookies, cannot see the labs page around it, and cannot reach labs or any other host except through a short list of requests the labs page answers, as the viewer. It is compiled exactly as on the run page (`components/workflow/renderCode.tsx`), with the same props and the same globals (`window.LabsReport`, Chart.js, Leaflet, Mapbox GL, `ConnectMap`, Tailwind and Font Awesome classes). The browser blocks HTML form submission in this frame (no `allow-forms`): save from a button's `onClick`, never a `<form onSubmit>`.

**A page can do everything a workflow can, except what needs a run** (Jonathan, 2026-10-12: "pages should be completely definable like workflows are"). One capability set and one code path ([§17](#17-workflows-in-the-sandbox)), gated only by "has runs or not":

- Everything a workflow's render reads: `pipeline_sources` (loaded and streamed as on a workflow: `pipelines`, `workers`, `actions.queryPipelineRows`), `supply`, `workflows`, `scope`, `config`, `definition`, `instance` (blank: a page has no run).
- Everything a workflow's code may ask labs for, through the same route table and the same questions: tasks, audits, coaching, visit images, admin boundaries for `ConnectMap`, Leaflet tiles, links to audits, tasks and workflows, downloads, the clipboard, `view.confirm`, `view.shareSelection` (the canopy panel, when the page shares with the agent).
- `onUpdateState` keeps state in the frame (a page has no run to write it to).

- **Declared actions** (`config.actions`, [§14](#14-workflow-actions-and-sharing-a-run-with-an-agent)): `actions.runAction(key, {workers})` opens labs' own preview-and-confirm dialog, exactly as on a run page. A page's action acts within the page's SCOPE instead of a run: the workers it may name are those of the opportunities the page covers (its `opportunity_ids` and the ones under its owner the viewer can see), the confirm token is bound to the page and scope, and the tasks it files belong to no run. What is read from a run's grading -- a coaching briefing, `include_image`, `picture`, a `case` conversation -- is refused on a page ("needs a run"); a coaching action sends its declared `prompt`.

What only a run has, so a page cannot: `updateState` to a run, `view.complete`, a background job (it writes its results to a run), and every endpoint under `/labs/workflow/api/run/<id>/` that writes. Each refuses with "needs a run, and a page has none".

**Residual risk, the same for both:** data handed to the frame can leave it (WebRTC), so a page's author can see what the page shows its viewers -- its pipelines and workers included. What the sandbox removes is the author acting AS the viewer.

`LABS_PAGE_SANDBOX=false` is an emergency switch back to the old, unsandboxed render; there is no per-page opt-out.

**What "safe" means.** The sandbox above, plus what holds for every workflow: a crash is contained by the error boundary, and all data comes through endpoints keyed by the definition that read only what it declares, as the viewer.

**Authoring** is the workflow-author loop: `workflow_create_from_template(template_key="page_blank", program_id=…)`, then `workflow_get` / `workflow_update_render_code` / `workflow_update_definition` (to declare `workflow_sources`, `supply_sources`, `config_reads`, `page.slug`). `workflow_list(kind="page")` lists pages. Making a page a template workflow gives it draft / preview / publish / rollback, and pages that follow it update on publish.

## 17. Workflows in the sandbox

A workflow's render code can run in the same sandboxed frame as a page's ([§16](#16-pages-the-scope-prop-and-settings); spec `docs/superpowers/specs/2026-10-12-page-sandbox-design.md`, "Phase 2"): an opaque origin with no labs session, so the code cannot mint a token, call an endpoint as the viewer, or read anything the labs page around it does not hand it. **Every workflow runs in it** (`LABS_WORKFLOW_SANDBOX`, default `all`). The two switches back say which workflows still do:

- under `opt_in`, a workflow whose definition says `config.sandbox: true` -- every new instance of a template whose `TEMPLATE["sandboxed"]` is set, since its `DEFINITION` carries the key;
- a workflow that **follows** such a template (`render_source: {"template": key}`); the checked templates are listed in `SANDBOX_CHECKED` (`workflow/templates/__init__.py`);
- any workflow opened with `?sandbox=1` on its address (it can only turn the sandbox on);
- under `all` (the default), every workflow, with no exceptions: what a live workflow needs, the frame gives it through the labs page. There is no per-workflow opt-out (`config.sandbox: false` means nothing: an author must not be able to take a workflow out of the frame); `LABS_WORKFLOW_SANDBOX=off` is the emergency switch, for all of them.

**What render code gets is what it gets on the run page**: `definition`, `instance` (the run, snapshot and all), `workers`, `pipelines`, `supply`, `workflows`, `scope`, `config`, `links`, `actions`, `onUpdateState` and `view`, plus the same globals (`window.LabsReport`, `ConnectMap`, `PlanLayers`, `MicroplansMapPanel`, `LabsAudit`, Chart.js, Leaflet with OpenStreetMap / CARTO tiles, Mapbox GL, `WORKFLOW_API_ENDPOINTS`, `#user-opportunities` cut to this workflow's opportunities). What changes is that **everything that used the viewer's session goes through the labs page**, which decides:

- **`fetch` to a labs path** is a request the labs page makes as the viewer only if it matches a route in `components/workflow/sandbox/routes.ts` -- the whole of what workflow code can make labs do. Reads pass; a read naming an opportunity, program or this workflow's pipelines must name one this workflow covers. **A read of another workflow's runs** (a run by id, its snapshot, a history, indicator definitions, the opportunity-wide category and run-state readers, a rollup's watched sources) needs that workflow DECLARED on the definition: in `workflow_sources`, as a companion's `config.source_workflow_id` / `source_definition_id` / `report_definition_id`, in `config.watched_sources` / `per_opp_instances`, or listed in `config.read_workflows: [ids]` (`workflow/declared_reads.py`). Anything else answers 403 `undeclared_workflow`; the labs page stamps each request with `X-Labs-Sandbox-For: <definition id>` so the server can tell. Writes to this run's own record (state, flags, worker results, its name, a compute-only job) pass. Writes that reach past the run -- tasks, audits, a coaching conversation with a worker, a job that creates records, completing or deleting the run, the state of a run of a workflow it declares, attaching or detaching one of its own pipelines (asked every time, naming the pipeline) -- make labs ask the person first, in its own words ("This workflow wants to create tasks, as you."); a yes holds for that kind of write for two minutes. Anything else is refused, and the labs page logs `[sandbox] refused fetch: ...` in its console. A read follows labs' own redirects; a write never does.
- **CommCare forms and cases**: `POST` to `scope.commcare_url` + `<operation>/`, in an opportunity as the worker the viewer is using in Connect Web, on a CommCare project's page as the viewer ([`docs/CUSTOM_SCREENS.md`](../../docs/CUSTOM_SCREENS.md)). It is null anywhere else. The render code must start with a `/* labs-screen {...} */` block naming the forms, case types and saved queries it uses (`workspace_core/screen.py`); a save refuses a block that isn't right.
- **`actions.*`** work as before: they are the same implementations, going out through that `fetch`. `actions.runAction` opens labs' own preview-and-confirm dialog; the action endpoints are not reachable any other way. `view.complete({confirm})` makes labs ask (your text is shown under its own) and then reloads. `onUpdateState` writes this run's state.
- **Images** from labs (visit photos: `/labs/workflow/api/image/...`, `/audit/image/...`) are fetched by the labs page and shown as `blob:` URLs, so `<img src="/labs/workflow/api/image/...">` keeps working.
- **Leaving the page**: `<a href>` and `window.open` are links labs checks (labs pages, workflows, audits, tasks, the "Authorize" sign-in starts; never an API address). `actions.navigate(url, {newTab})` and `actions.reload()` say it plainly and work on the run page too; older code that sets `window.location` (`location.href = ...`, `location.assign/replace`, `location.reload()`, `top.location...`) is compiled, in the frame only, into the same request (`components/workflow/sandbox/rewrite.ts`), and reading `window.location` reads the labs page's address. Without a click just before, labs asks, showing where the link leads.
- **Questions and messages**: `view.confirm(text)` (async). A `window.confirm(...)` inside an `async` function, an event handler (`onClick={...}`, an `onClick:` prop, `addEventListener`), or a named function used only as a handler or called only as a statement from one (`function attach() { if (!confirm(...)) return; ... }` with `onClick={attach}`) is compiled to the same question and waited for; anywhere else (its result is read, it is a `useEffect` or `forEach` callback) it cannot be waited for, so it answers No and labs says so. `alert(text)` shows as a labs notice.
- `history.pushState` / `replaceState` change the labs page's query and hash (same path), and `location.search` reads the page's query. `document.cookie` is empty, `EventSource` is read by the labs page for an address the route table allows as a read and does not reconnect when it ends, a `FormData` body is sent url-encoded (no files), `localStorage` / `sessionStorage` are kept by the labs page for this workflow only (a reload keeps them; what the run page stored outside the sandbox is not carried over), `navigator.clipboard.writeText` and `<a download href="blob:...">` go through labs (on a click).

**Checking a workflow before switching it on**: open its run with `?sandbox=1` and compare it with the run without; watch the console for `[sandbox] refused`. Then set `config.sandbox: true` (`workflow_update_definition`).

**What it does not protect.** Data handed to the frame can still leave it (a WebRTC connection is a channel no CSP closes), so a workflow's author can see what the workflow shows its viewers -- as they could before. What the sandbox removes is the author acting AS the viewer.
