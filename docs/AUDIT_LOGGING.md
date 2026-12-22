# Audit Logging (HIPAA-bar)

Labs is not formally a HIPAA-covered system, but it displays health-program
data and we hold it to the HIPAA bar. This document is both the technical
reference for the `audit_trail` app and the written policy that
§164.308(a)(1)(ii)(D) (information system activity review) expects.

## What gets logged

Every event carries the ASTM E2147 / NIST SP 800-66 field set: **who** (user
FK + username/email snapshot), **what** (action + resource type + opaque
resource id + row count), **when** (UTC), **where from** (IP, user agent,
request id, path), **scope** (opportunity/program/organization ids), and
**outcome** (success/failure + HTTP status).

| Event | Trigger point |
| --- | --- |
| `list` / `read` / `create` / `update` / `delete` | The five `LabsRecordAPIClient` methods — covers every LabsRecord touch, production HTTP and labs-only synthetic alike (synthetic tagged `labs_only=true`) |
| `export` | `ExportAPIClient.paginate` — the bulk PHI path (visit form JSON, worker identities); one event per crawl, counting rows actually **transferred** (not the size of the dataset available — a partial read counts only what it received). A caller that samples rather than exports everything passes `partial_ok=True`, and its early stop is recorded as a **success** tagged `metadata.terminated = "early"`; an undeclared mid-stream teardown (client disconnect, timeout) stays a failure. See below. |
| `read` / `list` / `create` / `update` / `access_denied` on `commcare_project` | CommCare project use (`hqdata/audit.py`): a pipeline or MCP read of a project's stored rows, registering a project, changing where it is kept, a sync that newly fails, and any refused attempt. Opaque project id, a `kind` (`pipeline`, `forms`, `cases`, `sync`, `storage`, `page`) and a row count only; never a domain's data. |
| `page_view` | Every authenticated HTML page render (middleware; htmx partials excluded) — makes a user's session fully reconstructable, including pages that touch no data. Hidden by default on the dashboard |
| `submit` | A signed-in person's POST/PUT/PATCH/DELETE that no data choke point above recorded (middleware) — the writes of apps with their own tables (supply chain, CEA, maps, marketplace, messaging …), which otherwise left only page views. Carries the method and `duration_ms`; a 4xx is a `failure`. A 403 stays `access_denied` only |
| `error` | A signed-in person's request that ended in a 5xx (middleware). Carries `error_class`, the exception's **class name** (never its message), the method and `duration_ms` |
| `login` / `logout` / `login_failed` | Django auth signals (OAuth callback calls `auth.login`) |
| `access_denied` | Any 403 response (middleware) — repeated 403s against one scope are the classic snooping signature |
| `review` | The "Mark reviewed" action on the dashboard — reviews are themselves audit events |
| `canary` | Every 30 min from Celery beat — proves the pipeline is alive |

`page_view`, `submit` and `error` also carry `metadata.duration_ms`, the request's server
time: what per-area p95 latency is read from.

**Weekly usage per product area.** `GET /api/analytics/area-usage?week=YYYY-MM-DD` and the
`ops_area_usage` MCP tool (`connect_labs/ops/area_usage.py`) roll this table and `MCPAuditLog`
(plus Umami page views) up per area of `.canopy/product-areas.yaml`, for canopy. Counts only:
no user, organisation, opportunity, query string or free text leaves it. Labs Admin only.
`by_actor` splits it into people and agents: a tool call is always an agent's; a web request is an
agent's when its account is in `LABS_AGENT_ACCOUNT_EMAILS` or its user agent names software, a
person's when it comes from any other browser, and otherwise only in the total. What each number
counts is `DEFINITIONS` there: raise a metric's `version` whenever its counting changes. `complete`
is false for a week that some log did not cover from its start.

labs sends canopy the same numbers itself (`connect_labs/ops/canopy_report.py`): Mondays at
05:25 UTC the worker posts the manifest and the last four complete weeks to canopy's product API.
Each request is signed with the key labs already signs with as a canopy site
(`CANOPY_SIGNING_KEY`), through `canopy_sdk.products`. Sending a week again replaces all of it, so a
failed week goes with the next run, and a week whose Umami page views cannot be read is not sent
(`ViewsUnavailable`; the worker needs `UMAMI_ADMIN_PASSWORD` for this). Where labs is not configured as a canopy site the job skips.
Labs Admin › Reports to canopy (`/labs/admin/canopy-reports/`) shows when labs last sent, what
canopy holds and why it refused, and sends chosen complete weeks after showing their counts; for
operators, `manage.py send_area_usage [--week YYYY-MM-DD | --since YYYY-MM-DD] [--dry-run]` does the
same. Every item sent, by any of the three, is a `submit` event on `canopy_report` (the week or
`manifest`, and canopy's status and code); a send asked for on the page is also a `create` event on
`canopy_report_run`, by whoever asked. Deliberately there is no MCP tool that sends.

MCP tool calls are additionally logged to `MCPAuditLog` (tool-level); their
data touches flow through the same client choke points and land here too,
attributed via the PAT user with `source="mcp"`.

**`MCPAuditLog` is kept indefinitely** (decided 2026-11-19, #3123): nothing
prunes it. It is the only per-tool record of what an agent asked labs to do
(write arguments in full), and HIPAA keeps audit records for six years.
Revisit only if its size becomes a cost problem, and then archive rather than
delete.

**Session reconstruction.** Every event carries the request's `path` and its
`query_string` — with **free-text parameter values redacted**
(`service.FREE_TEXT_PARAMS`: `q`, `search`, `notes`, ... — a search box may
contain typed PHI content, whereas `?username=`/`?entity_id=`/`?status=` are
identifiers and are kept verbatim). Filter the dashboard by username with
"Include page views" checked to replay a user's exact click-path — full URLs
interleaved with what each page actually read, exported, or changed. The
Umami tracker is stricter than this (see "Analytics store classification"):
it stores route templates, so no identifier reaches analytics.

**Partial exports are not failures.** Several callers *sample* the visit
stream rather than export it — the audit-creation wizard's question-discovery
endpoints read a couple of hundred rows, stop as soon as the field set goes
stable, and abandon the page generator. Python signals that abandonment with
`GeneratorExit`, which is byte-for-byte what a genuine mid-download teardown
raises, so intent has to come from the caller: `paginate(partial_ok=True)`
means "stopping early is expected here," and the event is recorded as a
success carrying `metadata.terminated = "early"` plus the row count actually
transferred. Without the flag the same teardown is still a failure. The flag
forgives *only* the intentional stop: a sampler that hits a real error
(HTTP 5xx, bad JSON) is recorded as a failure like any other export.

Read the distinction the boring way: a `failure` on an `export` means a bulk
read did not complete for a reason nobody asked for. A read that stopped
because the caller had what it came for does not appear there — which is what
makes the failure column worth alarming on.

**Never log PHI content.** Events carry opaque identifiers only — no names,
form answers, or free text. This applies to `metadata` too. The audit log
itself is PHI-adjacent (it reveals who was served where), so it gets the same
protection as data: Dimagi-staff-only UI, read-only admin.

## Storage architecture

1. **Hot — Postgres `labs_audit_event`.** Append-only at the DB level: a
   `pgtrigger.Protect` trigger rejects UPDATE/DELETE. Serves the dashboard
   and "who touched X" queries.
2. **Warm — CloudWatch.** Each event is also emitted as a pure-JSON line on
   the `connect_labs.audit_trail.stream` logger → container stdout →
   `/ecs/labs-jj-web` / `/ecs/labs-jj-worker`. Independent copy (survives DB
   write failures) and the substrate for metric-filter alarms.
3. **Cold — S3 archive, 6-year retention.** Nightly Celery task
   (`archive_audit_events`) writes the previous UTC day as
   `audit-events/YYYY/MM/DD.jsonl.gz` plus a `.sha256` digest to the
   `AUDIT_TRAIL_ARCHIVE_BUCKET` bucket, which has **Object Lock (compliance
   mode, 6 years)** — nobody, including root, can delete or rewrite an
   archived day before 2032+. The digest is the batch tamper-evidence seal
   (we deliberately skip per-row hash chains — the Object-Locked digest gives
   equivalent evidence without serializing writes).

Retention: hot rows are pruneable after `AUDIT_TRAIL_HOT_RETENTION_DAYS`
(default 400) **only** for days whose archive object is verified present in
S3 (`prune_archived_events`, dry-run by default, uses `pgtrigger.ignore` —
the single sanctioned bypass of the append-only trigger).

## Review process (the part auditors actually ask about)

- **Cadence:** monthly, or after any security-relevant incident.
- **Reviewer:** a labs admin (Dimagi staff) — currently Jonathan Jackson.
- **Where:** `/labs/audit-trail/` — anomaly cards surface the exception
  reports: failed-login bursts, access-denied counts, data-op failures,
  export volume vs. 7-day baseline, off-hours activity (00–06 UTC), canary
  freshness, most-active users.
- **What to do:** scan the cards; drill into anything red/amber via filters;
  then click **Mark reviewed** with a note ("all clear" or findings). That
  records a `review` event — the review trail is itself append-only evidence
  the process runs.
- **Escalation:** a suspicious pattern (unexplained export spike, repeated
  `access_denied` from one user, off-hours bulk reads) goes to the labs owner
  and, if real-data exposure is possible, to Dimagi security.
- **Pipeline health is verified, not assumed:** the canary task alarms (ERROR
  log → Sentry) if no canary landed for 2 hours.

## Analytics store classification

The self-hosted Umami analytics DB holds **no program or worker data**: the
signed-in labs user (staff, via `identify`), page **route templates**, and
feature-event names with resource types. Rules that keep it that way:

- The tracker runs every URL through a `beforeSend` hook
  (`labsAnalyticsBeforeSend`, `static/js/labs-analytics.js`) that stores the
  Django URL pattern the page matched (`analytics_route` in
  `web/context_processors.py`, e.g. `/labs/p/user/{username}/{page}/`)
  instead of the path, falls back to templating ids, tokens and the segment
  after an entity prefix (`users/`, `worker/`, `kyc/`, ...) as `{id}` after a
  client-side navigation, drops the **whole query string** and the page
  title, and keeps only the origin of an off-site referrer. Frontline-worker
  usernames, record ids and `?username=` never leave the browser.
- Server-side events carry `resource_type` + `labs_only` only.

Consequently, viewing analytics is viewing usage metadata, not PHI content —
but the store still gets audit-log-grade protection: first-party only, Umami
admin login (Secrets Manager) plus the Dimagi-admin-gated
`/labs/admin/analytics/` page. Staff reach the full Umami UI via the SSO
bridge (`/labs/admin/analytics/umami/`) — labs mints the admin JWT into
same-origin localStorage, so access rides labs OAuth, and both the summary
page and the bridge record `read` audit events on open.

## Kept MCP results classification

`mcp_kept_result` (`KeptResult`, `connect_labs/mcp/kept_results.py`) holds **PHI
content**: a `data_query` result there is production visit rows, `form_json`
included. It is the one place labs keeps a copy of what an MCP tool returned, so:

| | |
| --- | --- |
| **What** | the rows a tool returned (`data_query`, `workflow_run_indicators`), (a public result with no PHI would be kept longer: `PUBLIC_KINDS`, none today) |
| **When it is written** | `data_query` rows only for a caller that can read them back by the `labs-result://` link: canopy (a delegated call, whose card and agent page through it), or a client that asks (`keep_result: true`); any other client (Claude Code, ACE) gets its rows inline and nothing is kept. `workflow_run_indicators` (a run's indicator table) the same way. |
| **Size** | at most `KEPT_RESULT_MAX_BYTES` (5 MB) of JSON per result; a bigger one is refused with "ask for fewer rows" |
| **Who reads it** | its owner, or a labs user who could run the same query (`may_read`); every read, and every refused read, is a `read` audit event (`resource_type = labs_result`, `source = mcp`, the MCP request id and path); a refused one still names the opportunities and programme the result was for, read without its rows |
| **Retention** | 24 hours for rows (30 days for a public result, none today), then the hourly sweep deletes it. **RDS automated snapshots and point-in-time recovery retain a deleted row for the backup retention window beyond those 24 hours**: a restore can bring one back |

## Operational notes

- `record()` and the middleware flush are best-effort by contract — a broken
  audit pipeline never blocks a user-facing action. DB insert failures still
  emit the CloudWatch JSON line.
- The middleware flushes **after** the view's `ATOMIC_REQUESTS` transaction,
  so events survive rolled-back requests and carry the final status code.
- Celery tasks get `source="celery"` context automatically (task_prerun
  signal), attributed to whoever enqueued them: `before_task_publish` stamps
  the acting user's id and username onto the message (`labs_actor_*` headers,
  never the email — Redis is not a place to persist personal data) and
  `task_prerun` reads them back. Beat- and script-published tasks have no
  publisher and stay unattributed; a task that knows better can still wrap
  work in `audit_context(user=...)`.
- The same context feeds **Sentry attribution**
  (`connect_labs/utils/sentry.py`, wired as `before_send`). Sentry's Django
  integration only attaches `request.user` under `send_default_pii=True`,
  which also ships cookies, bodies and client IPs — not acceptable this close
  to PHI — so labs attaches just the identity, from this contextvar. One
  definition of "who is acting" for both sinks: they cannot disagree.
  **User id only — no username, email or IP.** Sentry keys its Users count
  and per-user filtering off the id alone. Go from an id to a person via the
  labs admin, or pivot on `labs.request_id` into the audit trail — which
  holds the full record for the same action. Errors also carry `labs.source`
  / `labs.request_id` / `labs.path` tags (the route template for web
  requests, `mcp:<tool>` or the task path otherwise — never a concrete path),
  and `labs.opportunity_id` / `labs.program_id` where scoped, so a Sentry
  issue and the audit rows for the same action share a correlation id.
- **Sentry gets the shape of a failure, never its content.**
  `include_local_variables=False` (frame locals are the visit/form being
  processed), and `before_send` / `before_send_transaction` /
  `before_breadcrumb` strip query strings (request, URLs in messages,
  breadcrumbs, spans), request data and cookies, all headers but
  User-Agent/Content-Type/Content-Length/Accept/Host, Celery task args, and
  payload-named `extra` keys. Scrubbing fails closed: an event the scrubber
  cannot process is dropped. Tests: `connect_labs/utils/tests/test_sentry.py`.
- **canopy gets a count of each kind of error, and less than Sentry does**
  (`connect_labs/ops/error_reports.py`, on `canopy_sdk.errors`): the
  exception's class, where in the code (file, function, line), how often and
  when, the release, the product area and this context's `request_id`. Never a
  message, a path, a user, frame variables or a request. canopy refuses any
  other field, and gives a new problem to the agent responsible for labs. Every
  ERROR log line counts, caught or not, in web requests, tasks and MCP calls, so
  log an expected refusal below ERROR. Off switch: `CANOPY_REPORT_ERRORS=false`.
  `manage.py canopy_test_error` proves the connection.
- Settings: `AUDIT_TRAIL_ARCHIVE_BUCKET` (unset ⇒ archive task no-ops),
  `AUDIT_TRAIL_HOT_RETENTION_DAYS` (default 400).
- Hygiene: never put identifiers in logged URLs or exception messages; Sentry
  receives INFO-level breadcrumbs, so app log lines must stay PHI-free too.
