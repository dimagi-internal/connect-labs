# Audit reviews

Follow-up tickets ("reviews") for the program, LLOs, opportunities and workers that a
weekly indicator report (today: KC Pulse, workflow 27270) shows as yellow or red. Dimagi
staff only.

The page is a workflow (KC Audit reviews, workflow 30017) whose render code asks this app
for everything it shows. The rules run here, not in the browser. The page's source is in
[`page/`](page/README.md), with how to build, check and publish it.

## How it works

1. **Sync** (`service.sync`, on every page load, as the viewer): every completed run of the
   followed report not seen before is frozen as a `SourceRun` (only the 28-day series the
   rules read). Runs the report no longer has are dropped, so a history rebuild is followed.
2. **Recompute** (`service.recompute`): every stored run is replayed through the rules
   (`engine.py`) with every stored `Decision`. The result replaces the `Review` rows and
   the `AuditWorld` payload the page reads. Past weeks are recomputed when the rules change.
   Only staff decisions and `TeamEvent`s (actions, comments) are kept as made.
3. **Decide** (`service.record_decisions`, `service.record_event`): validated against the
   current world (only pending proposals can be confirmed or set aside; "Closed – improved"
   only when ready; "Closed – other" needs a note), then recomputed.

## Setting up a workflow

Everything is on the workflow definition's `config` (no deploy needed):

| Key                            | Meaning                                                                                                                                                                                                   |
| ------------------------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `audit_source_workflow_id`     | The report followed. Must also be in `read_workflows`.                                                                                                                                                    |
| `audit_source_program_id`      | Program that owns the report, if not this opportunity (KC Pulse 30534: program 46).                                                                                                                       |
| `audit_go_live_run_id`         | First source run that can open reviews; earlier runs are history. None: a preview.                                                                                                                        |
| `audit_mode`                   | `test` while trying it out.                                                                                                                                                                               |
| `audit_setup`                  | Registry set-up: `pool`, `parents`, `supporting`, `known`, `registry`.                                                                                                                                    |
| `audit_program_name`           | Shown on the page.                                                                                                                                                                                        |
| `audit_decisions_run_id`       | A run whose state holds decisions saved by the old browser-only page; imported once.                                                                                                                      |
| `audit_moved_from_workflow_id` | The audit workflow this one replaces (moving scope, e.g. opportunity 1487 to program 46, means a copy). Opened the first time, the copy takes over its reviews, decisions, call notes and settings, once. |

## API (through the sandbox bridge, `components/workflow/sandbox/routes.ts`)

- `GET  /labs/audit-reviews/api/<workflow>/world/?opportunity_id=<opp>` (or `?program_id=<program>` for a program-owned workflow)
- `GET  /labs/audit-reviews/api/<workflow>/open-reviews/?program_id=<program>`: the reviews open now, by entity (`{"reviews": {<entity>: {id, type, name}}}`), for a page that declares this workflow in `read_workflows` (KC Pulse's "Review #N" links). Read-only: never syncs, opens or moves anything.
- `POST /labs/audit-reviews/api/<workflow>/decisions/` `{"decisions": [{"kind": "open"|"close"|"dismiss", "entity", "status"?, "note"?}]}`
- `POST /labs/audit-reviews/api/<workflow>/events/` `{"review_key", "id", "type": "action"|"comment", "payload"}`
  An action's `payload.attachments` names uploaded documents by id. For `"action": "escalate"` the
  server sets `payload.escalation` (`to`, `to_name`, `to_type`: the review entity's parent) itself;
  the recompute shows it on the parent's open review as an `escalated_in` event.
- `POST /labs/audit-reviews/api/<workflow>/files/?opportunity_id=<opp>&name=<file name>` the body is the
  file (at most 4 MB, the sandbox bridge's limit; documents only, `service.ATTACHMENT_TYPES`) →
  `{"attachment": {id, name, size, type}}`. Stored in Labs' private file store (`Attachment`).
- `GET  /labs/audit-reviews/api/<workflow>/files/<id>/?opportunity_id=<opp>` that document, always as a download.
- `GET  /labs/audit-reviews/api/<workflow>/definitions/?opportunity_id=<opp>&indicators=<ids>` the followed
  report's indicator definitions, looked up in its own program (`audit_source_program_id`).
- `GET  /labs/audit-reviews/api/<workflow>/calls/?opportunity_id=<opp>` → `{"calls": [...], "llos": [{key, name}]}`
- `POST /labs/audit-reviews/api/<workflow>/calls/?opportunity_id=<opp>` `{"op", "id"?, ...}` → `{"call", "calls"}`:
  - `save`: make a call (`llo`, `call_date`, `title`, `attendees`, `notes`) or change one (`id`, `version`).
  - `add_item`: `item: {item_id, kind: "event"|"metric"|"point", review?, event_id?, metric?, run_id?, point?}`.
  - `update_item` (`item: {id, point?, status?, outcome?, position?}`), `remove_item` (`item: {id}`).
  - `held` (`call_date`?, `version`): records Share feedback · Call with LLO on every review with a
    discussed point, then marks the call held; also answers `recorded` and `world`.
  - `carry` (`items`, `to` or `new_call_date`): copies points not discussed to another call with the same LLO.
  - `import_notes`: reads the call's Gemini notes (`notes_doc_url`, set with `save`) and answers
    `{"drafts": {doc_name, points: {<point id>: {status, outcome}}, other_topics}}`. Stores nothing.

## For an agent (`agent_view.py`)

The MCP tool `workflow_run_reviews` (`mcp/tools/workflow_run.py`) reads the reviews of an audit workflow's run, read-only, as the visitor: who each is about (an FLW's worker key `<opportunity_id>::<username>`), the metrics that triggered it, its status and the actions and comments on it. `agent_view.py` shapes the world for it. The page shares the open review with its agent (`view.shareSelection`: `drilled.review_id`, `worker_key`), so the agent knows "this worker" without a call.

## LLO call notes (`calls.py`)

Staff notes for a call with an LLO (`CallNote`), internal to Dimagi; any number of calls per LLO. A
point (`CallNoteItem`) comes from a review, either a team comment or action or one metric's figures in
one week, with a copy of what it showed, or is typed on the call. A review's points go to its own LLO's
calls (an FLW's or opportunity's LLO is its `entityInfo` parent); a program review's to any LLO's.
Marking a call held records a Share feedback · Call with LLO action (`call_llo`, with `fields.call_date`
and `payload.call`) on each review with a discussed point, and a held call takes no more points.

## Tests

- `tests/test_engine_parity.py`: `engine.py` gives the same world as the browser engine it
  replaced (`tests/parity/engine_reference.js`, verbatim) on generated data. Rebuild the
  cases with `node connect_labs/audit_reviews/tests/parity/make_cases.js` only if the
  reference changes. When the rules change on purpose, change `engine.py` and add tests.
- `tests/test_service.py`: sync, import, recompute and the write rules.
- `tests/test_api.py`: who may call the API.

### Gemini notes (`call_import.py`)

Staff paste the link to the call's "Notes by Gemini" Google Doc on the call and share the Doc (Viewer)
with Labs' Drive service account (`LABS_SYNTHETIC_GDRIVE_SA_KEY`; the address is `drive_reader` in
`GET calls/`). Labs keeps only the link. Importing reads the Doc with a read-only token, asks the model
(`claude-sonnet-4-6`, setting `AUDIT_REVIEWS_NOTES_MODEL`) for each point's status and what was said,
and answers those drafts to the page; staff accept a draft with an ordinary `update_item`. Neither the
Doc's text nor the drafts are stored, and only drafts for the call's own points are returned.
