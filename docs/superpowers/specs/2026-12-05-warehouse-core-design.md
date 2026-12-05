# Warehouse: one synced core, transforms on top

**Status:** phases 1–3 built (2026-12-05). Owner direction: Jonathan Jackson, on the #3399 thread:

> Workflows should stay separate, because that's identified/acl. Everything else globally should be built off one core maintained set that also provides the proper transforms. This should be powerful, flexible and well structured and probably eventually we move this back to prod and do incremental sync. So build the core that would be this synced global warehouse and then the transforms on top. Leave identified/opp level acl things (workflows and micro planning) as is.

## Why

Labs kept several copies of Connect's data, each fed and maintained on its own: Pulse's visit rows, the night map's grid, a visit cache for workflows, and direct export reads in several features (#3498). Copies that are *maintained* rather than *derived* drift apart. The grid held 248,569 services with no visit behind them, because the old fold added visits to cells and then deleted the rows. "Where we work" then needed a re-read of Connect to reconcile a copy against its source (#3422, #3486), which was the wrong kind of fix.

## Shape

```
Connect export API ──sync──▶ CORE (synced tables)  ──transforms──▶ derived tables ──▶ pages, APIs, agents
                              orgs, programs,                    grid, where-we-work,
                              opportunities, visits, works       rollups, summaries, CEA, …
```

### The core (`connect_labs/warehouse/core.py`)

Today the core is Pulse's mirror (`PulseOrganization`, `PulseProgram`, `PulseOpportunity`, `PulseEvent`, `PulseWork`), kept current by `pulse/ingest.py`: a 5-minute cheap tier for orgs, programs and opportunities; a per-opportunity visit cursor with a minute tail and a nightly catch-up walk; and a works cursor.

Rules:
1. **Only the core is synced from Connect.** Everything else is a transform.
2. **The core is complete.** Visit rows are kept indefinitely (`PULSE_EVENT_RETENTION_DAYS=0`). A transform that rebuilds from visits refuses otherwise (`core.require_complete_visits`).
3. **Connect's identifiers, Connect's shape**, so a production incremental sync can replace the ingest without any transform changing.
4. **Transforms read the core through `warehouse.core` accessors**, not by reaching into ingest internals.

### Transforms (`connect_labs/warehouse/transforms.py`)

- A transform is a declared function: `@transform(name, reads=[...], order=N)`.
- It builds its output wholly from the core: it can always be dropped and rebuilt, and is never patched from its own previous output.
- `run_all()` runs nightly on beat (`warehouse-transforms`, 03:20 UTC), in order. One failure doesn't stop the rest.
- Each result (`ok`, `result`, `seconds`, `reads`, or the error) is recorded under `PulseScalar` `warehouse_transforms`.
- `manage.py warehouse_transforms [name…] [--status|--list]` runs or inspects them.

## Out of scope: stays as is

These read Connect as the person, under that person's permissions:
- **workflows and their visit caches** (`labs/analysis`: `RawVisitCache`, per opportunity, per token);
- **microplanning and Mopup**;
- **audit**;
- **per-user worker views** (`workers/`);
- **the labs context** (`labs/context.py`).

## Phases

1. **(this PR)** The `warehouse` package: core accessors and rules, the transforms registry and runner, recorded status. Two transforms:
   - **`grid`:** the night map's cells, rebuilt from every visit row in one transaction. This replaces the fold that let cells outlive their visits. The pre-warehouse grid is kept once under `grid_before_warehouse`.
   - **`where_we_work`.**
2. **(built) The core matches Connect: `warehouse/reconcile.py`.** The tail and the history walk only ever added visits, with `ignore_conflicts`, so two kinds of change never reached the core:
   - a visit's review (`status`, `flagged`, `flag_type`, `review_status`), which comes after it is first stored as pending and never moves its id;
   - a visit Connect deletes, which the workflow cache drops (`connect_feed._remove_missing`) but the core kept.

   A reconcile walks each opportunity's export forward by id. Each page settles its own id range: it adds what the core lacks, updates changed review fields and deletes core rows in that range the page doesn't return. So it is resumable by page (`PulseCursor.reconcile_from_id`) and never holds the whole id set. After the last page, rows above it are deleted only up to the highest id held when the walk started, so rows the tail added meanwhile are safe. A page that would delete more than half of its range, or an empty export against held visits, stops that opportunity, with the refusal recorded. Beat `warehouse-reconcile` runs at 21:30 UTC for two hours, oldest-reconciled first, so the 03:20 transforms rebuild from a reconciled core. Run it by hand with `manage.py warehouse_reconcile [--opp N] [--max-seconds S] [--status]`. Works (`PulseWork`) are not reconciled yet.
3. **(built) The other global derived data.** Each candidate was checked for what it reads and whether it keeps a copy:
   - **Display rollups (`PulseRollup`) were a maintained copy, and drifted.** `rebuild_rollups` upserted the (hour, opportunity, status) rows it saw and never removed any, so a reviewed or deleted visit left its old count behind. In prod on 2026-12-05, 2,397 rollup rows held 4,085 visits that no visit backs, and 1,563 more were off by a net 2,610. Now:
     - `rebuild_rollups(since)` deletes and recomputes every hour from `since` in one SQL transaction;
     - a nightly `rollups` transform (order 5) rebuilds the whole table;
     - the tail still rebuilds its recent window between nights.
   - **The rest already compute from the core, with short caches and no maintained copy:**
     - the warmed Pulse summaries (60 s);
     - the network page's aggregate (`marketplace.queries`, 30 min);
     - CEA implementation reach and totals (`effectiveness/implementation/*`, 60 s);
     - marketplace queries;
     - cost figures (`pulse/costs.py`, which also reads the ledger imports `PulseCostEntry` and `PulseReconstructedInvoice`; these are inputs entered outside Connect, not derived data).

     They are *views* of the core: a cache can go stale for its TTL but can't drift from the core, so they stay as they are. `warehouse/core.py` lists them.
   - **Left for later:** derived columns stored on core rows by the hourly `poll_slow_maintenance` (an opportunity's modal country, `is_test`, `service_slug`). These are recomputed from the core every hour, so they don't accumulate drift; moving them into transforms would change their cadence, not their correctness.

4. **Global readers that call Connect directly move to the core**, where they don't need a person's permissions. Candidates to check one by one: the funder dashboard (`funder_dashboard/data_access.py`), the admin usage pages, supply-chain visit sources.
5. **Production.** Move the core's sync into Connect production as an incremental sync of the same tables, by the same identifiers, and keep the transforms in Labs or move them with it. Because transforms only read through `warehouse.core`, they don't change.

## What changes on screen in phase 1

The night map draws the same visits as before, minus 248,569 services that no visit row backs (counts kept from before 2026-08, when Labs pruned visit rows). Those counts are kept in `grid_before_warehouse` if they are ever needed. "Where we work" is unchanged; it already read only visits (#3494, #3499).
