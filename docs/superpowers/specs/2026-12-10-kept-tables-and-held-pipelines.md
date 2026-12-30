# Kept tables, and pipeline relations that last a working day

2026-12-10. Recommendations 1 and 3 of Hal's review of the labs data path, prompted by Lilianna
Bagnoli's FLW GPS-anomaly analysis: 15 KMC opportunities, data space 26, `p_kmc_base` (pipeline
31568, workflow 31569).

## What went wrong

A data space stored no tables. Each step of the analysis (base, then household key, then checkable,
then baby home, then runs, then metrics) was a saved query that repeated every earlier step, so the
SQL passed 20k characters and ran into 20s timeouts. The `p_*` relations it started from expired an
hour after their pipeline ran, and a refill rebuilt only a few opportunities per 25-second
`data_describe` call.

## 1. Kept tables

A space member keeps a validated query as a **named table** in the space. Later queries in that
space read it as a relation, so each step becomes a short query over the one before it.

**Name.** `t_` followed by lower-case letters, digits and `_` (at most 40 characters), for example
`t_kmc_gps`. The prefix cannot collide with `visits`, `p_*`, or a CTE a person would write.

**What is stored** (`KeptTable`, one row per table, unique per space and name):
- the definition: name, SQL, and who saved it;
- the columns and their types, taken from the build's result;
- `opportunity_ids`: the space's opportunities when the table was built, which are its sources;
- `sources`, the freshness the table was built from:
  - per opportunity, the visit cache it read (`visit_count` and `cached_at`, the generation `visits` serves);
  - per `p_*` relation it names, the `config_hash` and the served generation per opportunity;
  - per kept table it names, that table's `built_at`;
- `built_at`, `built_by`, `row_count`, `size_bytes`, `status`, and a short error.

Rows go in `labsdata_kept_row (table_id, ord, data jsonb[])`, one shared table created by
migration. A DB-level `ON DELETE CASCADE` removes them with their table. Rows are positional JSON
arrays: column names are stored once on the table, not on every row.

**Who can read it.** The read follows the same path as `p_*`:
1. Only through `spaces.open`. A kept table becomes a relation only in a query over its own open
   space (`service.query` passes the space's tables to the engine), so the space's data rule and
   audience come first.
2. Only under the same grants as its sources, enforced by Postgres. `labsdata_kept_row` has row-level
   security for `labs_data_reader`. A row is visible only when its table is in
   `labsdata_kept_readable()`, a SECURITY DEFINER function that returns a table only when both hold:
   - the statement wrote a kept-table grant for it (`labsdata_kept_grant`, the same token scheme as
     `labsdata_scope_grant`);
   - the statement holds the raw-visit grant `(opportunity_id, -1)` of every one of the table's
     source opportunities.

   So even a query that slipped past the validator can read a kept table only in a statement that
   was granted every opportunity the table was built from.

   The kept grant could not be folded into `labsdata_scope_grant`'s `(opportunity_id, pipeline_id)`
   pairs, because raw-cache slots already use the whole negative `int4` range.
3. Archiving a space deletes its tables, and deleting a space cascades to them. A member deletes a
   table they saved; a manager deletes any table.

**Building.** Builds always run on the worker (`tasks.build_kept_table`). A build can use up to the
space's 120s limit, longer than a web request should be held open. The worker re-opens the space as
the person who asked for the build (their stored Connect token, `spaces.open`, both rules checked
now) and runs the SQL through the ordinary engine path: reader login, RLS, the space's statement
timeout. It then writes the rows on the app connection. The table keeps its previous rows until a
new build succeeds. A build that fails says why and keeps the last good rows, marked as such.

A table may read `visits`, the space's `p_*` relations and its other kept tables. Saving refuses a
table that would read itself, directly or through other tables.

**Caps** (`limits.py`, stated in the tool description, `data_describe` and the page):
- per table: 100,000 rows and 50 MB of stored JSON;
- per space: 25 tables, 500,000 rows and 250 MB.

A result past a cap fails the build with the number and the advice to aggregate or filter. A table
is never cut off silently.

**Freshness: never a silent stale answer** (the same principle as #3597).
- A query that names a kept table gets a `STALE:` note, and `stale_tables` in the result, when any
  of these holds:
  - an opportunity's loaded visits are a newer generation than the one the table was built from;
  - a `p_*` relation it read has a new `config_hash` or a newer generation;
  - a table it read was rebuilt after it, or is itself stale;
  - its last build failed.
- `data_describe` lists every kept table with its columns, freshness, row count, caps and any
  stale reasons.
- ~~When the visits are no longer loaded, a table is not called stale. It is the copy as of
  `built_at`, and the result says so.~~ Superseded the same day (Jonathan, 2026-12-10): see
  "Expiry" below.

**Expiry: a table never outlives its source data** (decided by Jonathan, 2026-12-10, superseding
the "copy as of built_at" rule above). Labs keeps no rows longer than the caches they were copied
from. Permanent storage may come later as a deliberate choice; for now the data is too dynamic.
In the UI these are called **Saved Dataspace Tables**; the code keeps the `KeptTable` name.
- A build stamps `expires_at`: the earliest expiry of the served visit cache of every opportunity,
  of the current rows of each `p_*` relation it names, and of each table it reads (`kept.source_expiry`).
  That is about an hour, since the visit cache lives an hour. While someone works in the space, upkeep
  reloads the visits and rebuilds the table, so it keeps going. When nobody does, it lapses with the
  cache.
- Past `expires_at` the rows are not a relation, and a query naming the table is refused with
  `table_expired`. Every beat (10 min) `kept.purge_expired` deletes the rows and keeps the
  definition (status `expired`). Tables built before this rule have no expiry and count as expired.
- Opening the space (`data_describe`, `data_query`, the page's table list) runs
  `kept.rebuild_expired` as the person opening it. It purges the space's expired rows, then queues a
  rebuild of each expired table whose upstream tables are readable. The tables reading it follow its
  build. Failed tables still wait for a person. A table built within the last 10 minutes from sources
  already at their end is not rebuilt again, so a space can't loop.

**Rebuilding.**
- *On demand:* the page's Rebuild button queues a build as the person asking. (As built, agents
  get no rebuild: `data:read` tools stay read-only, and the background covers the need.)
- *In the background:* the space-upkeep task (below) rebuilds stale tables in dependency order, as
  the person holding the space. That person must still be able to open the space; if they
  cannot, upkeep stops and any member can rebuild a table as themselves. Only the topmost stale
  table is queued; the tables reading it follow its build. A failed table waits for a person.

**Agents.**
- `data_table(space_id, table)` reads a table's definition, freshness and status, never its
  rows (rows come from `data_query`).
- Saving goes through the page's Save dialog, as saved queries do:
  `page_proposeSave {kind: "table", name, sql}` fills it and a person clicks Save. No tool saves a
  table directly, because a table persists data and a person should agree to that.

## 3. Pipeline relations last a working day

**Decision: hold the computed cache, not a kept-table copy.** The brief recommended turning a
`p_*` relation into a kept table owned by the space's workflow. I am holding the pipeline's own
stored output for longer instead, and sharing the upkeep task with kept tables. Why:

- **One source of truth.** `p_*` is meant to be exactly the rows the workflow's dashboard draws
  (`pipelines.py`). A kept copy is a second copy that can drift from the dashboard. Holding the
  cache keeps them the same rows, and the dashboard gets the longer life too.
- **Size.** A visit-level pipeline over a programme (`p_kmc_base`: one row per visit across 15
  opportunities) is the largest relation a space has. Copying it would spend the per-space caps
  meant for analysts' own tables, and rewrite every row on every refresh.
- **The primitive exists.** `SQLCacheManager.hold_computed_caches` already pushes out the expiry of
  live computed rows, only forward and never resurrecting stale ones, for the history rebuild. The
  computed rows are already protected by RLS per `(opportunity, pipeline)`.
- **Uniform where it matters.** Freshness reporting and background refresh are shared. One
  `space_upkeep` task holds and refreshes a space's pipelines and then rebuilds its stale kept
  tables, and stale notes have the same shape in both cases.

**How.** (As built in PR 3. Two changes from the first draft, marked *changed*.)
- *Changed:* any read of a saved space (`data_query`, `data_describe`, the page), not only of `p_*`,
  marks the space as held, because kept tables and visits benefit too:
  `DataSpace.held_until = now + 12h`, and `held_by` is the reader. The write happens only when the
  stored mark is more than an hour old.
- `space_upkeep`, run by celery beat every 10 minutes, handles each space still held:
  1. *Changed:* loads each opportunity's visits as every labs page does, as `held_by`: a cache hit
     while current, a refresh once the hour is up. The raw generation is NOT held for 12 hours,
     because that would freeze the day's data, and outside a workflow run labs has no cheap live
     visit count to tell when visits moved. A refresh that wrote a new generation means the visits
     moved, and that is the trigger for step 3.
  2. Holds every current `p_*` row until `held_until`.
  3. Rebuilds pipeline output (`pipelines.refill`, as `held_by`) within a per-run budget of 4
     minutes: first what the last run left, then opportunities whose visits moved, then those with
     no rows. What is left is carried to the next run. Rows of an opportunity whose visits moved
     but were not rebuilt are not held, so they expire and the query says INCOMPLETE rather than
     serving an answer from older visits.
  4. Rebuilds stale kept tables in dependency order.
- `data_describe(load_missing)` waits about 25 seconds for a worker job that loads the missing visits
  and rebuilds the empty pipelines (`labsdata/loads.py`, since 2026-12-30). What is left is reported
  as `pending` and carries on (`refresh_queued`), on a saved space or not; another call joins it.
- Not built: a per-query `STALE` note for a `p_*` row built from older visits. Comparing the
  computed rows' `visit_count` to the visits' generation is wrong for pipelines that read another
  source (CommCare HQ), so upkeep relies on step 3 not holding such rows instead.

## Security invariants kept

- **Reader role and RLS:** reads run as `labs_data_reader` under RLS, both for kept rows (the new
  policy) and for the caches (unchanged).
- **Sensitive rows:** a kept table is production data whenever its sources are. `data_query` over
  it follows `agent_sees_sensitive_rows`, like any query. `data_table` never returns rows.
- **Audit:** every build is audit-logged per source opportunity, with `table_id`, `space_id` and a
  hash of the SQL, never the SQL text or any values. Queries are logged as before.
- **Space membership:** tables are listed, saved, rebuilt and deleted only through `spaces.open`.
  Background builds re-open the space as a person.

## PRs
1. This note, plus storage, RLS, the engine relation, the build, freshness notes and deletion on archive.
2. The page UI (Keep as table, the list, Rebuild, Delete), `data_table`, `page_proposeSave {kind: table}`, and guidance.
3. `space_upkeep` (held pipelines, raw holds, background rebuilds), beat, `load_missing` queueing, and guidance.
4. The labsdata agent's `answer-data` skill.
