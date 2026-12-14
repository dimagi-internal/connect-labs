# One SQL sandbox and validator for every query surface; cost before running

2026-12-10. Recommendations 4 and 5 of Hal's review of the labs data path (the GPS-anomaly
analysis over 15 KMC opportunities in data space 26). Session C of three; A adds kept tables,
B adds `sem_*` relations.

## What is wrong today

- **Three validators.** `labsdata/sql_validator.py` (Scout's, unchanged) + `labsdata/validator.py`
  (the relation allow-list) for Data queries; `labs/admin/sql_validator.py` (a keyword blacklist,
  then a sqlglot walk) for the admin "WHERE clause" tool; and the fragment grammar in
  `semantic/compiler.py` for registry SQL. Each has its own idea of which functions are safe.
- **Four function allowlists**: `ALLOWED_ANALYTICS_FUNCTIONS` (Scout's snake_case names),
  `compiler.ALLOWED_FUNCTIONS`, `LAYER2_FUNCTIONS` and `ROW_FUNCTIONS` (sqlglot class names). A
  function added to one (trig, #3590) is still refused by the others, and nothing says that the
  compiler's lists may only ever narrow the Data list.
- **Two execution paths without the sandbox.** The semantic runtime runs registry SQL (editable
  data since the grammar landed) on the plain app connection: the app role, no statement timeout,
  no row-level grants. The admin WHERE tool runs on the app connection too.
- **No cost before running.** `engine.explain_query` exists but only as the staff-only
  `ops_explain_data_query`. An agent learns a query is too slow by waiting 20-120 s for the timeout.

## Design

### One validator, narrowing layers on top

`labsdata/sql_validator.py` stays the one parser-level validator (kept a copy of Scout's so a fix
diffs in). Everything else is a *narrowing layer*:

- `labsdata/validator.ExplorerValidator` -- relation allow-list (already a subclass).
- Admin WHERE: the clause is parsed by the same validator as `SELECT * FROM visits WHERE <clause>`
  (so it gets the shared function allowlist, cast types, catalog rule, single statement), then the
  narrowing rules it has today: only the listed columns, no subquery. The keyword blacklist goes:
  a parsed tree is a better check than a regex and it refused legitimate text (`'... updated'`).
- Semantic fragments: the grammar stays (it is a different shape: an expression, not a statement,
  with lexical rules because fragments are spliced as text), but its function lists are *derived*
  from the shared allowlist (below), never written separately.

### One function allowlist

`labsdata/sql_functions.py` holds the one list, as the snake_case names `SQLValidator` checks.
The compiler's lists are declared as subsets *by those names* and mapped to sqlglot class names
mechanically; a test asserts every compiler function is in the shared list, so the compiler can
narrow but never widen. Admin WHERE uses the shared list directly.

### One sandbox

Every path that runs analyst or agent SQL runs through `engine`'s execution: the
`labs_data_reader` role (or its login), row-level grants for exactly the `(opportunity, slot)`
pairs it was authorised for, read-only, a statement timeout, an empty or fixed `search_path`, and
rollback.

- Data query / explorer_query / validate / explain: already.
- Admin WHERE: `build_safe_query` becomes `engine.run_where(...)` over `visits` with the
  opportunity's grant. Same result columns.
- Semantic runtime (built in PR 3): `evaluate` / `evaluate_with_cases` run through
  `engine.run_sandboxed(work, grants, timeout_ms, search_path=, readonly=, local=)`, the one
  entry `_execute_typed` now also goes through. The grants are each opportunity's raw slot plus
  every lookup pipeline's slot (`runtime._sandbox_grants`). Differences from a Data query, all
  forced by what the runtime does and all stated in code:
  - `search_path` is `public` (the compiler and query builder emit bare `labs_raw_visit_cache`);
    the role's grants, not the path, are the boundary there, as they are for a reader login.
  - TEMPORARY tables: Postgres refuses any CREATE in a read-only transaction (checked on 17.5),
    so `evaluate_with_cases` runs read-write (`readonly=False`, on the reader login too). The
    role holds no write privilege on a real table; the temp table dies with the rollback.
  - `materialize_visits` keeps its table across calls on one connection (the history rebuild),
    so it is made as the reader under `SET LOCAL ROLE` on the app connection, the grants are
    deleted and the role reset before the block ends, and the table is owned by the reader.
    Later evaluations over it run `local=True` (same connection, as the reader, no grants).
    This is the one place the `SET ROLE` path runs where the reader login is required: its SQL
    is the compiled registry, never free text.
  - Not granted yet, so run on the app role, time-boxed and rolled back, and logged: a source
    kept outside the caches (a CommCare project's stored rows, `incremental.source_rows_cte`),
    a pipeline with joins, and a Layer 1 a caller hands in as SQL (tests' fixture tables).
  - A caller that passes its own non-default `connection` keeps running there.
  - Timeout: no space, so `limits.SEMANTIC_STATEMENT_TIMEOUT_MS` (300 s), above the slowest
    measured week (66 s, 2026-10-04).

Behaviour check: run the full suite, and for each surface diff what it accepted before and after
on its existing tests (the validator tests are the corpus).

### `data_explain`

An in-space MCP tool and a page button ("Estimate"), through the same door as `data_query`
(`spaces.from_request`, page holds, `engine.compose_query` -- so every relation a selection adds,
including A's kept tables and B's `sem_*`, is covered because it is composed the same way). It
plans the statement (`EXPLAIN`, no ANALYZE: nothing is executed) and returns:

- `relations`: what the SQL names (`visits`, `p_*`, ...) and the labs tables the plan reads;
- `plan`: total cost, estimated rows, any sequential scan of a cache, any cache read on the inner
  side of a nested loop (the 2026-12-02 shape);
- `estimate`: visits in scope (from the cache's own counts), how many times the query unpacks
  `form_json`, a rough seconds figure from the measured unpack cost (`query_advice`'s table), the
  space's time limit, and a verdict: `fits`, `close` or `over`;
- `hints`: `query_advice.advise` on this SQL, whenever the verdict is not `fits`.

The plan cannot see detoast time, which is where Data queries spend it; that is why the estimate
counts form unpacks rather than trusting planner cost. It is a heuristic and says so.

Sensitive rows: an agent not cleared for production rows (`agent_sees_sensitive_rows`) gets the
verdict, relations, shape warnings and hints, but no counts, estimated rows or raw plan -- the same
"structure only" rule as `data_describe`. Audit: one row per call with the SQL's sha256 and
length, never the SQL. `ops_explain_data_query` keeps working, sharing the plan summary.

Guidance: `SQL_NOTES` and the labsdata repo's `answer-data` skill say: explain before running
anything over many opportunities or reading `form_json` more than a few times; if the verdict is
`over`, rewrite per the hints before running.

## PRs

1. This note + `data_explain` (tool, page button, guidance).
2. One function allowlist + admin WHERE through the shared validator and the engine.
3. Semantic runtime through the sandbox.
