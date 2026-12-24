/**
 * What a sandboxed WORKFLOW's code may ask labs for, through the host.
 * Spec: docs/superpowers/specs/2026-10-12-page-sandbox-design.md, "Phase 2".
 *
 * A workflow's render code used to call `fetch('/audit/api/...')` on labs' own
 * origin, with the viewer's session. In the sandbox it has no session and no
 * network to labs at all; its `fetch` to a labs path becomes a bridge request the
 * host answers ONLY if the request matches a route below. This table is the whole
 * of what workflow code can make labs do as the viewer, so it is the thing to
 * review:
 *
 * - `read`: the endpoint only reads. The server checks the viewer's access as it
 *   always has. Routes whose path names an opportunity, a program, this workflow
 *   or this run are BOUND: the id must be one the workflow itself covers. Reads of
 *   ANOTHER workflow's runs are bound to the workflows this one DECLARES
 *   (workflow/declared_reads.py): a definition named in the path or the query here,
 *   and a run by its definition on the server, which knows the request is the
 *   frame's from the `X-Labs-Sandbox-For` header the host stamps on it.
 * - `own`: a write to this run's or this workflow's own record (its state, its
 *   flags, its name). Bound to this run / definition, no question asked: render
 *   code makes these as the person works (and some from effects).
 * - `effect`: a write that reaches past this run -- a task, an audit, a coaching
 *   message to a worker, a background job, completing or deleting the run. The
 *   host asks the person first, in its own words (never the page's), and a yes
 *   holds for that kind of write for a short while, so one click that creates a
 *   batch is one question.
 *
 * Everything else is refused: the token page, OAuth, the MCP, admin, workflow
 * definitions and render code, sharing, deleting workflows, and a workflow's
 * declared actions (those go through `actions.runAction`, which the host
 * previews and confirms itself).
 */

// The check itself is the route engine's (routeEngine.ts), which knows no URLs; this
// file is labs' allowlist for it: the routes, how each id kind binds, and the wording.
import {
  checkFetchWith,
  cleanHeaders,
  PASS_HEADERS,
  RouteError,
  type CheckedRequest,
  type Gate,
  type Route as EngineRoute,
  type RoutePolicy,
} from './routeEngine';

export { cleanHeaders, PASS_HEADERS, RouteError };
export type { CheckedRequest, Gate, RoutePolicy };

/** A labs route: see the engine's `Route` for what each field does. */
export type Route = EngineRoute<RouteContext>;

/**
 * A body a route inspects must be a JSON object, parsed by the engine; the host then
 * sends `JSON.stringify` of what it checked, never the frame's own bytes, so the
 * server reads exactly what was checked (bytes, a byte-order mark or UTF-16 would
 * otherwise be read one way by this check and another by Django).
 */
function refuseOpportunity(o: unknown): never {
  throw new RouteError(
    `fetch: that request names opportunity ${String(o).slice(0, 20)}, which this workflow does not cover`,
  );
}

/** `{"opportunities": [ids or {id}]}`: every one must be this workflow's. */
function opportunitiesInBody(
  body: Record<string, unknown>,
  ctx: RouteContext,
): void {
  const opps = body.opportunities;
  if (opps === undefined || opps === null) return;
  if (!Array.isArray(opps)) refuseOpportunity(opps);
  for (const o of opps as unknown[]) {
    const id =
      o && typeof o === 'object' ? (o as { id?: unknown }).id : (o as unknown);
    if (!ctx.opportunityIds.includes(Number(id))) refuseOpportunity(id);
  }
}

/**
 * Every opportunity an audit-shaped body (an audit create or preview, or an audit
 * job's `job_config`) can name: `opportunities`, the per-worker
 * `flw_opportunity_ids` map's values, and a single `opportunity_id` /
 * `only_opportunity_id`. Each must be this workflow's.
 */
function auditScopeInBody(
  body: Record<string, unknown>,
  ctx: RouteContext,
): void {
  opportunitiesInBody(body, ctx);
  const perFlw = body.flw_opportunity_ids;
  if (perFlw !== undefined && perFlw !== null) {
    if (typeof perFlw !== 'object' || Array.isArray(perFlw)) {
      refuseOpportunity(perFlw);
    }
    for (const o of Object.values(perFlw as object)) {
      if (!ctx.opportunityIds.includes(Number(o))) refuseOpportunity(o);
    }
  }
  for (const key of ['opportunity_id', 'only_opportunity_id']) {
    const o = body[key];
    if (o === undefined || o === null || o === '') continue;
    if (!ctx.opportunityIds.includes(Number(o))) refuseOpportunity(o);
  }
}

/** Scope a state write names in its BODY (the view reads `owning_program_id` from
 * it, where a GET would carry it in the query): bound like the query's. */
function scopeHintsInBody(
  body: Record<string, unknown>,
  ctx: RouteContext,
): void {
  for (const [param, name] of Object.entries(BODY_SCOPE_PARAMS)) {
    const v = body[param];
    if (v === undefined || v === null || v === '') continue;
    if (!bound(name, String(v), ctx)) {
      throw new RouteError(
        `fetch: that request names ${param}=${String(v).slice(0, 20)}, which this workflow does not cover`,
      );
    }
  }
}

/** `{"per_opp": {"<opp id>": ...}}` (audit batch config). */
function perOppInBody(body: Record<string, unknown>, ctx: RouteContext): void {
  const per = body.per_opp;
  if (per === undefined || per === null) return;
  if (typeof per !== 'object' || Array.isArray(per)) refuseOpportunity(per);
  for (const k of Object.keys(per as object)) {
    if (!ctx.opportunityIds.includes(Number(k))) refuseOpportunity(k);
  }
}

/** Footprints for at most a few drawn areas per request (each is a cold fetch on the
 * shared background worker). */
export const MAX_FOOTPRINT_AREAS = 5;
function fewAreas(body: Record<string, unknown>): void {
  const areas = body.areas;
  if (!Array.isArray(areas) || areas.length > MAX_FOOTPRINT_AREAS) {
    throw new RouteError(
      `fetch: building footprints for at most ${MAX_FOOTPRINT_AREAS} areas at a time`,
    );
  }
}

/** A pipeline alias, as the definition stores it: a short slug. */
const ALIAS_RE = /^[A-Za-z0-9_-]{1,64}$/;
function aliasIn(body: Record<string, unknown>): string {
  const a = body.alias;
  if (typeof a !== 'string' || !ALIAS_RE.test(a)) {
    throw new RouteError('fetch: a pipeline alias is a short name');
  }
  return a;
}

/** Attaching a pipeline to THIS workflow: one the viewer was offered (the host saw it
 * in an available-pipelines answer) or one the workflow already has. */
function attachBody(body: Record<string, unknown>, ctx: RouteContext): void {
  aliasIn(body);
  const id = Number(body.pipeline_id);
  if (!Number.isSafeInteger(id) || !(ctx.pipelineIds || []).includes(id)) {
    throw new RouteError(
      'fetch: that pipeline was not offered to this workflow',
    );
  }
  if (
    body.load !== undefined &&
    body.load !== null &&
    (typeof body.load !== 'string' || body.load.length > 32)
  ) {
    throw new RouteError('fetch: load is a short name');
  }
  for (const k of Object.keys(body)) {
    if (!['pipeline_id', 'alias', 'load'].includes(k)) {
      throw new RouteError(
        `fetch: ${k.slice(0, 40)} is not part of that change`,
      );
    }
  }
}

function detachBody(body: Record<string, unknown>): void {
  aliasIn(body);
  for (const k of Object.keys(body)) {
    if (k !== 'alias') {
      throw new RouteError(
        `fetch: ${k.slice(0, 40)} is not part of that change`,
      );
    }
  }
}

/** A job is cancelled only on THIS run. */
function thisRunInBody(body: Record<string, unknown>, ctx: RouteContext): void {
  if (
    body.run_id !== undefined &&
    body.run_id !== null &&
    Number(body.run_id) !== ctx.runId
  ) {
    throw new RouteError(
      'fetch: that request names a run this workflow does not cover',
    );
  }
}

/**
 * Background jobs that only compute into THIS run's own state (a rollup, a
 * plausibility check). Every other job type creates things past the run (audits
 * across opportunities, coaching) and is an `effect`.
 * See workflow/job_handlers/.
 */
export const COMPUTE_ONLY_JOBS = [
  'audit_par_rollup',
  'muac_plausibility_compute',
  'program_admin_rollup',
];

function jobConfigOf(body: Record<string, unknown>): Record<string, unknown> {
  return body.job_config &&
    typeof body.job_config === 'object' &&
    !Array.isArray(body.job_config)
    ? (body.job_config as Record<string, unknown>)
    : {};
}

/** A job type, as labs names it: a short slug, shown in the host's question. */
const JOB_TYPE_RE = /^[a-z0-9_]{1,64}$/;

/** The question for a job start names the job, in its own (labs') name. */
function describeJob(body: Record<string, unknown>): string {
  const t = jobConfigOf(body).job_type;
  const named = typeof t === 'string' && JOB_TYPE_RE.test(t) ? ` "${t}"` : '';
  return `start a background job${named} that creates audits or other records`;
}

/** The longest prompt the coaching question quotes. */
export const MAX_QUOTED_PROMPT = 300;

/** Starting a coaching conversation: the question says which bot, who receives it
 * and what it opens with (the server takes it only for the task's own worker). */
function describeCoaching(body: Record<string, unknown>): string {
  const clean = (v: unknown, n: number) =>
    String(v ?? '')
      .replace(/\s+/g, ' ')
      .replace(/"/g, "'")
      .trim()
      .slice(0, n);
  const prompt = clean(body.prompt_text, MAX_QUOTED_PROMPT);
  const more =
    String(body.prompt_text ?? '').trim().length > MAX_QUOTED_PROMPT
      ? '...'
      : '';
  return (
    `start an AI coaching conversation with ${clean(body.identifier, 80) || 'the worker'}` +
    ` on bot "${clean(body.experiment, 80)}", opening with: "${prompt}${more}"`
  );
}

/** A job's own scope ids are bound like any other; then its type decides the gate. */
function jobGate(
  body: Record<string, unknown>,
  ctx: RouteContext,
): Gate | null {
  const config = jobConfigOf(body);
  // Every opportunity the job can be told to act on (an audit job takes a list,
  // a per-worker map and a single one), not just `opportunity_id`.
  auditScopeInBody(config, ctx);
  // Every job handler acts on job_config.run_id: it must be THIS run (the server
  // also refuses one that is not the run in the URL).
  if (
    config.run_id !== undefined &&
    config.run_id !== null &&
    (ctx.runId === null || Number(config.run_id) !== ctx.runId)
  ) {
    throw new RouteError(
      'fetch: that job names a run this workflow does not cover',
    );
  }
  if (
    config.program_id !== undefined &&
    config.program_id !== null &&
    !ctx.programIds.includes(Number(config.program_id))
  ) {
    throw new RouteError(
      'fetch: that job names a program this workflow does not cover',
    );
  }
  const jobType = config.job_type;
  return typeof jobType === 'string' && COMPUTE_ONLY_JOBS.includes(jobType)
    ? 'own'
    : null;
}

/** What the host knows about what it is drawing: the ids a route may name. */
export interface RouteContext {
  labsOrigin: string;
  definitionId: number | null;
  /** null on a page (it has no run) and in edit mode (run 0). */
  runId: number | null;
  opportunityIds: number[];
  programIds: number[];
  /** Programs a run of ANOTHER workflow may be looked up in (`owning_program_id`):
   * this workflow's own, and the one the page's own address names (a programme
   * report's drill link to its companion review carries the report's program). */
  owningProgramIds?: number[];
  /** The organisation in view (a page's scope), by slug. */
  organizationKey: string | null;
  /** The definitions whose runs this one declares it reads (itself included):
   * `workflow_sources`, a companion's report, watched sources, `read_workflows`.
   * From the server (declared_reads.readable_definition_ids). */
  readableDefinitionIds: number[];
  /** Pipelines this workflow may name: its own `pipeline_sources`, and those an
   * available-pipelines answer offered (the host adds to it). */
  pipelineIds?: number[];
  /** Their names, as that answer gave them (for the host's question). */
  pipelineNames?: Record<string, string>;
  /** Jobs this run is running or this host started: the only ones it may cancel.
   * The host adds to it as it starts jobs. */
  jobIds: string[];
  /** Added to a write that names no scope, so it lands in THIS workflow's and not
   * in whatever the viewer's session last pointed at. */
  defaultScope: { name: 'opportunity_id' | 'program_id'; value: string } | null;
}

// CheckedRequest.sandboxFor is stamped on the request as `X-Labs-Sandbox-For`: the
// definition it is made for, so the server binds the runs it reads to the ones that
// definition declares. sandboxScope is stamped as `X-Labs-Sandbox-Scope`: where that
// definition lives (`program_id=25`), so the server reads it there whatever the
// session holds.

const ID = '(\\d+)';
const RUN = '(?<run>\\d+)';
/** ANOTHER run, written as an effect: the server binds it to a definition this
 * workflow declares (declared_reads.py). */
const XRUN = '(?<xrun>\\d+)';
/** A pipeline this workflow has or was offered (`pipelineIds`). */
const PIPE = '(?<pipe>\\d+)';
const DEF = '(?<def>\\d+)';
const OPP = '(?<opp>\\d+)';
/** Another definition whose runs are read: one this workflow declares. */
const REL = '(?<rel>\\d+)';
const PROG = '(?<prog>\\d+)';
const TOKEN = '([A-Za-z0-9_.:-]+)';
/** A job's token, bound to the jobs this run has (`ownJob`). */
const JOB = '(?<job>[A-Za-z0-9_.:-]+)';
/** The one existing record an effect acts on: named when the host asks. */
const REC = '(?<rec>\\d+)';
const RECTOKEN = '(?<rec>[A-Za-z0-9_.:-]+)';
/** A visit image's blob id, URL-encoded by render code: anything but a slash. */
const BLOB = '([^/]+)';
const GET = ['GET', 'HEAD'] as const;
const POST = ['POST'] as const;

function p(source: string): RegExp {
  return new RegExp('^' + source + '$');
}

export const ROUTES: readonly Route[] = [
  // --- Reads: workflow runs, history, indicators -------------------------------
  // A run by id: the server binds it to a definition this workflow declares
  // (declared_reads.py, from the X-Labs-Sandbox-For header the host stamps).
  { methods: GET, gate: 'read', path: p(`/labs/workflow/api/run/${ID}/`) },
  {
    methods: GET,
    gate: 'read',
    path: p(`/labs/workflow/api/run/${ID}/snapshot/(preview/)?`),
  },
  // Another workflow's history and indicators: one this workflow declares.
  {
    methods: GET,
    gate: 'read',
    path: p(`/labs/workflow/api/${REL}/runs/history/`),
  },
  {
    methods: GET,
    gate: 'read',
    path: p(`/labs/workflow/api/${REL}/(indicator-definitions|semantic)/`),
  },
  {
    methods: GET,
    gate: 'read',
    path: p(`/labs/workflow/api/run/${RUN}/flags/list/`),
  },
  // This workflow's own pipelines, rows and sources: bound to this definition.
  {
    methods: GET,
    gate: 'read',
    path: p(
      `/labs/workflow/api/${DEF}/(pipeline-rows|pipeline-rows/stream|case-states|pipeline-data|pipeline-data/stream|supply-data|workflow-data|schedule)/`,
    ),
  },
  {
    methods: POST,
    gate: 'read',
    path: p(
      `/labs/workflow/api/${DEF}/(pipeline-query|supply-query|workflow-query)/`,
    ),
  },
  { methods: GET, gate: 'read', path: p(`/labs/workflow/api/auth-status/`) },
  {
    methods: GET,
    gate: 'read',
    path: p(
      `/labs/workflow/api/(workers|open-tasks|worker-tasks|chatbot-status|prev-categories|open-run-state|run-category-history|flw-audit-report-history|flw-daily-indicator-history|flw-daily-summary-history)/`,
    ),
  },
  {
    methods: POST,
    gate: 'read',
    path: p(`/labs/workflow/api/opportunity-flws/`),
    bodyCheck: opportunitiesInBody,
  },
  {
    methods: GET,
    gate: 'read',
    path: p(`/labs/workflow/api/ocs/(status|bots)/`),
  },
  // Job progress (the poll endpoint; the stream one answers once, at the end).
  {
    methods: GET,
    gate: 'read',
    path: p(`/labs/workflow/api/job/${TOKEN}/(status/|status\\.json)`),
  },
  // Visit images: bound to this workflow's opportunities.
  {
    methods: GET,
    gate: 'read',
    path: p(`/labs/workflow/api/image/${OPP}/${BLOB}/`),
  },
  {
    methods: GET,
    gate: 'read',
    path: p(`/labs/workflow/api/${OPP}/visit-images/`),
  },
  { methods: GET, gate: 'read', path: p(`/audit/image/${OPP}/${BLOB}/`) },
  // --- Reads: audits, tasks, benchmarks, boundaries -----------------------------
  {
    methods: GET,
    gate: 'read',
    path: p(
      `/audit/api/opportunity/${OPP}/(image-questions|field-questions|deliver-unit-types|sessions-summary)/`,
    ),
  },
  {
    methods: GET,
    gate: 'read',
    path: p(`/audit/api/program/${PROG}/sessions-summary/`),
  },
  { methods: GET, gate: 'read', path: p(`/audit/api/scope-context/`) },
  // The audit wizard's opportunity picker: answered with THIS workflow's only.
  {
    methods: GET,
    gate: 'read',
    path: p(`/audit/api/opportunities/search/`),
    filterOpportunities: true,
  },
  { methods: GET, gate: 'read', path: p(`/audit/api/ai-agents/`) },
  {
    methods: GET,
    gate: 'read',
    path: p(`/audit/api/workflow/${ID}/sessions/`),
  },
  { methods: GET, gate: 'read', path: p(`/audit/api/${ID}/bulk-data/`) },
  {
    methods: POST,
    gate: 'read',
    path: p(`/audit/api/audit/preview/`),
    bodyCheck: auditScopeInBody,
  },
  {
    methods: GET,
    gate: 'read',
    path: p(`/audit/api/audit/task/${TOKEN}/(status|stream)/`),
  },
  { methods: GET, gate: 'read', path: p(`/tasks/api/${ID}/`) },
  {
    methods: GET,
    gate: 'read',
    path: p(`/tasks/${ID}/ai/(sessions|transcript)/`),
  },
  { methods: GET, gate: 'read', path: p(`/labs/benchmarks/api/${OPP}/`) },
  // Audit reviews (connect_labs/audit_reviews): this workflow's own reviews, read and written.
  {
    methods: GET,
    gate: 'read',
    path: p(
      `/labs/audit-reviews/api/${DEF}/(world|link-preview|ocs-bots|definitions|calls)/`,
    ),
  },
  // The reviews open on this workflow, or on one it declares (read_workflows):
  // KC Pulse links its rows to the audit review portal's open reviews.
  {
    methods: GET,
    gate: 'read',
    path: p(`/labs/audit-reviews/api/${REL}/open-reviews/`),
  },
  // A document attached to an action, read back as a download.
  {
    methods: GET,
    gate: 'read',
    path: p(`/labs/audit-reviews/api/${DEF}/files/${ID}/`),
  },
  {
    methods: POST,
    gate: 'own',
    path: p(
      `/labs/audit-reviews/api/${DEF}/(decisions|events|files|calls|settings|settings/preview|settings/undo)/`,
    ),
  },
  {
    methods: GET,
    gate: 'read',
    path: p(`/microplans/boundaries/(viewport|countries)/`),
  },
  {
    methods: GET,
    gate: 'read',
    path: p(
      `/microplans/${OPP}/boundaries/(areas|geometry|population_by_name)/`,
    ),
  },
  // A follow-up study's monitor, as JSON (the followup_monitor workflow's live view).
  // Bound to a program this workflow covers.
  {
    methods: GET,
    gate: 'read',
    path: p(`/microplans/program/${PROG}/plan/${ID}/followup/monitor/data/`),
  },
  // What one of the study's fieldwork actions would do (changes nothing).
  {
    methods: POST,
    gate: 'read',
    path: p(`/microplans/program/${PROG}/plan/${ID}/followup/action/preview/`),
  },
  // Building footprints for an area drawn on a map: computed on the server from
  // public data (writes nothing of the viewer's), then polled -- only a poll this
  // host started. A few areas at a time; starts are budgeted by the host.
  {
    methods: POST,
    gate: 'read',
    path: p(`/microplans/${OPP}/preview_footprints/`),
    startsJob: true,
    bodyCheck: fewAreas,
  },
  {
    methods: GET,
    gate: 'read',
    path: p(`/microplans/preview_status/${JOB}/`),
    ownJob: true,
  },

  // A custom screen over CommCare HQ (docs/CUSTOM_SCREENS.md): in an opportunity, as the
  // worker the viewer has checked out; on a CommCare project's page, as the viewer. The
  // server holds each request to what the screen's own code names: its forms, cases and
  // saved queries (workspace_core/screen.py).
  {
    methods: POST,
    gate: 'read',
    path: p(
      `/connect-web/api/opportunities/${OPP}/deliver/direct/(project|forms|contract|cases|case|search|query|form-search|check)/`,
    ),
  },
  {
    methods: POST,
    gate: 'read',
    path: p(
      `/commcare/projects/${ID}/workflows/${DEF}/screen/(project|forms|contract|cases|case|search|query|form-search|check)/`,
    ),
  },

  // The pipelines the viewer may attach (their own and shared ones: names and ids,
  // no rows), and one pipeline's definition -- only one this workflow has or was
  // just offered.
  {
    methods: GET,
    gate: 'read',
    path: p(`/labs/workflow/api/available-pipelines/`),
    remembersPipelines: true,
  },
  {
    methods: GET,
    gate: 'read',
    path: p(`/labs/workflow/api/pipeline/${PIPE}/`),
  },
  // The workflow list, as a sandboxed request gets it from the server: only the run
  // links of the workflows this one declares (views.WorkflowListView, sandboxed),
  // never the list page itself. Old dashboards find run ids there.
  { methods: GET, gate: 'read', path: p(`/labs/workflow/`) },

  // --- Own: this run's and this workflow's own records --------------------------
  {
    methods: POST,
    gate: 'own',
    path: p(`/labs/workflow/api/run/${RUN}/state/`),
    bodyCheck: scopeHintsInBody,
  },
  {
    methods: POST,
    gate: 'own',
    path: p(
      `/labs/workflow/api/run/${RUN}/(worker-result|flags|rename|reconcile-generation)/`,
    ),
  },
  {
    methods: POST,
    gate: 'own',
    path: p(`/labs/workflow/api/${DEF}/audit-batch-config/`),
    bodyCheck: perOppInBody,
  },
  {
    methods: POST,
    gate: 'own',
    path: p(`/labs/workflow/api/job/${JOB}/cancel/`),
    ownJob: true,
    bodyCheck: thisRunInBody,
  },

  // --- Effect: past this run; the host asks first --------------------------------
  // A form saved to CommCare HQ, as the worker the viewer has checked out.
  {
    methods: POST,
    gate: 'effect',
    path: p(`/connect-web/api/opportunities/${OPP}/deliver/direct/submit/`),
    label: 'save a form to CommCare HQ for the worker you are using',
  },
  // The same, as the viewer, from a CommCare project's page.
  {
    methods: POST,
    gate: 'effect',
    path: p(`/commcare/projects/${ID}/workflows/${DEF}/screen/submit/`),
    label: 'save a form to CommCare HQ',
  },
  // A follow-up study's fieldwork action (issue a batch, assign work areas, draw or
  // assign back checks): asked every time, naming the action.
  {
    methods: POST,
    gate: 'effect',
    path: p(`/microplans/program/${PROG}/plan/${ID}/followup/action/run/`),
    label: "change the follow-up study's fieldwork",
    perRecord: true,
    describe: (body) => {
      const labels: Record<string, string> = {
        issue_batch: 'issue the next batch of households',
        assign: 'assign the batch’s work areas to enumerators',
        draw_backchecks: 'draw back checks from completed interviews',
        assign_backchecks: 'assign the back checks to the back-check team',
        confirm_plan:
          'confirm the full plan and send its households to Connect',
        unlock_batch: 'unlock the next batch of households for the enumerators',
        watch_enumerator: 'back-check more of one enumerator’s interviews',
        take_off_enumerator:
          'take an enumerator off the study and give their households to others',
        redo_interviews:
          'send somebody else to redo an enumerator’s interviews',
        close_fieldwork: 'close fieldwork, making the dataset final',
      };
      return (
        labels[String(body.action)] || "change the follow-up study's fieldwork"
      );
    },
  },
  {
    methods: POST,
    gate: 'effect',
    path: p(`/labs/workflow/api/run/${RUN}/job/start/`),
    label: 'start a background job that creates audits or other records',
    bodyGate: jobGate,
    describe: describeJob,
  },
  // Another workflow's run's state (a control room marking the runs it watches):
  // asked first; the server takes it only for a run of a definition this one
  // declares (declared_reads.py). This run's own state is the `own` route above.
  {
    methods: POST,
    gate: 'effect',
    path: p(`/labs/workflow/api/run/${XRUN}/state/`),
    label: 'change the saved state of run',
    // Asked naming the run; a yes holds a while for THAT run only.
    perRecord: true,
    recordGrant: true,
    bodyCheck: scopeHintsInBody,
  },
  // This workflow's own data sources: asked every time, naming the change.
  {
    methods: POST,
    gate: 'effect',
    path: p(`/labs/workflow/api/${DEF}/pipeline-sources/add/`),
    label: 'change its own data sources',
    perRecord: true,
    bodyCheck: attachBody,
    describe: (body, ctx) => {
      const id = Number(body.pipeline_id);
      const name = (ctx.pipelineNames || {})[String(id)];
      const named = name
        ? ` "${name
            .replace(/["\s]+/g, ' ')
            .trim()
            .slice(0, 80)}"`
        : '';
      return `change its own data sources: attach pipeline #${id}${named} as "${String(body.alias)}"`;
    },
  },
  {
    methods: POST,
    gate: 'effect',
    path: p(`/labs/workflow/api/${DEF}/pipeline-sources/remove/`),
    label: 'change its own data sources',
    perRecord: true,
    bodyCheck: detachBody,
    describe: (body) =>
      `change its own data sources: detach the pipeline "${String(body.alias)}"`,
  },
  {
    methods: POST,
    gate: 'effect',
    path: p(`/labs/workflow/api/run/${RUN}/complete/`),
    label: 'complete this run (it is saved and cannot change after)',
    perRecord: true,
  },
  {
    methods: POST,
    gate: 'effect',
    path: p(`/labs/workflow/api/run/${RUN}/delete/`),
    label: 'delete this run',
    perRecord: true,
  },
  {
    methods: POST,
    gate: 'effect',
    path: p(`/labs/workflow/api/run/${RUN}/(manager-audit|manager-coaching)/`),
    label: 'add a demo audit or coaching conversation to this run',
  },
  {
    methods: POST,
    gate: 'effect',
    path: p(`/tasks/api/single-create/`),
    label: 'create tasks',
  },
  {
    methods: POST,
    gate: 'effect',
    path: p(`/tasks/api/${REC}/(update|comment)/`),
    label: 'update task',
    perRecord: true,
  },
  {
    methods: POST,
    gate: 'effect',
    path: p(`/tasks/${REC}/ai/initiate/`),
    label: 'start an AI coaching conversation with the worker on task',
    perRecord: true,
    describe: (body) => describeCoaching(body),
  },
  {
    methods: POST,
    gate: 'effect',
    path: p(`/tasks/${REC}/ai/save-transcript/`),
    label: 'save a coaching transcript to task',
    perRecord: true,
  },
  {
    methods: POST,
    gate: 'effect',
    path: p(`/audit/api/audit/(create|create-async)/`),
    label: 'create audits',
    bodyCheck: auditScopeInBody,
  },
  {
    methods: POST,
    gate: 'effect',
    path: p(`/audit/api/audit/task/${RECTOKEN}/cancel/`),
    label: 'cancel the audit being created by job',
    perRecord: true,
  },
  {
    methods: POST,
    gate: 'effect',
    path: p(`/audit/api/${REC}/delete/`),
    label: 'delete audit',
    perRecord: true,
  },
  {
    methods: POST,
    gate: 'effect',
    path: p(`/audit/api/${REC}/save/`),
    label: 'save review results to audit',
    perRecord: true,
    recordGrant: true,
  },
];

/** Never, whatever a route above says (belt and braces against a loose pattern). */
export const FETCH_DENIED = [
  '/o/',
  '/accounts/',
  '/admin/',
  '/labs/mcp/',
  '/mcp/',
  '/labs/sandbox/',
];

/** Query parameters that name a scope: when present, bound like a path id. */
const SCOPE_PARAMS = {
  opportunity_id: 'opp',
  program_id: 'prog',
  organization_id: 'org',
} as const;

/** Other query parameters bound like a path id (the history endpoints name the
 * workflow they read with `?definition_id=`). */
const BOUND_PARAMS = {
  definition_id: 'rel',
  run_id: 'run',
  // Where a view looks a record up when it is not in the session's scope: a run in
  // another program (workflow/views.py), an audit's storage opportunity
  // (audit/views.py). Scope by another name, bound like it.
  owning_program_id: 'owner',
  storage_opportunity_id: 'opp',
} as const;

/** The scope hints a write's JSON body may carry (views read them there too). */
const BODY_SCOPE_PARAMS = {
  owning_program_id: 'owner',
  storage_opportunity_id: 'opp',
} as const;

function bound(name: string, value: string, ctx: RouteContext): boolean {
  if (name === 'rec') return true; // named in the question, checked by the server
  if (name === 'job') return ctx.jobIds.includes(value);
  if (name === 'org')
    return !!ctx.organizationKey && value === ctx.organizationKey;
  const n = Number(value);
  if (!/^\d+$/.test(value) || !Number.isSafeInteger(n)) return false;
  switch (name) {
    case 'run':
      return ctx.runId !== null && ctx.runId > 0 && n === ctx.runId;
    case 'xrun':
      // Another run: the server binds it to a declared definition.
      return n > 0 && n !== ctx.runId;
    case 'pipe':
      return (ctx.pipelineIds || []).includes(n);
    case 'def':
      return ctx.definitionId !== null && n === ctx.definitionId;
    case 'rel':
      return (
        (ctx.definitionId !== null && n === ctx.definitionId) ||
        (ctx.readableDefinitionIds || []).includes(n)
      );
    case 'opp':
      return ctx.opportunityIds.includes(n);
    case 'prog':
      return ctx.programIds.includes(n);
    case 'owner':
      return (
        ctx.programIds.includes(n) || (ctx.owningProgramIds || []).includes(n)
      );
    default:
      return false;
  }
}

const NOUNS: Record<string, string> = {
  opp: 'an opportunity',
  prog: 'a program',
  owner: 'a program',
  org: 'an organization',
  run: 'a run',
  def: 'a workflow',
  rel: 'a workflow',
  xrun: 'a run',
  pipe: 'a pipeline',
  job: 'a job',
};

/** Labs' allowlist, as the route engine takes it. */
export const LABS_ROUTE_POLICY: RoutePolicy<RouteContext> = {
  routes: ROUTES,
  denied: FETCH_DENIED,
  origin: (ctx) => ctx.labsOrigin,
  bind: bound,
  queryBindings: { ...SCOPE_PARAMS, ...BOUND_PARAMS },
  scopeParams: Object.keys(SCOPE_PARAMS),
  defaultScope: (ctx) => ctx.defaultScope,
  stamp: (ctx) => ({
    sandboxFor:
      ctx.definitionId !== null && Number.isSafeInteger(ctx.definitionId)
        ? String(ctx.definitionId)
        : 'none',
    sandboxScope: ctx.defaultScope
      ? `${ctx.defaultScope.name}=${ctx.defaultScope.value}`
      : '',
  }),
  nouns: NOUNS,
  subject: 'this workflow',
  site: 'labs',
  jobRefusal: "fetch: that job is not this run's",
  // An effect names its record; another run's state names that run.
  recordGroups: ['rec', 'xrun'],
  jobGroup: 'job',
  startsJobPath: /\/job\/start\/$/,
};

/**
 * Whether a request from the frame may be made, and as what. Returns the URL to
 * use (always the parsed, absolute labs URL -- never the string the frame sent) and,
 * when the route reads its body, the body to send; or throws a RouteError saying
 * why not. (The engine's `checkFetchWith` over labs' policy.)
 */
export function checkFetch(
  url: unknown,
  method: unknown,
  ctx: RouteContext,
  body?: unknown,
): CheckedRequest {
  return checkFetchWith(LABS_ROUTE_POLICY, url, method, ctx, body);
}
