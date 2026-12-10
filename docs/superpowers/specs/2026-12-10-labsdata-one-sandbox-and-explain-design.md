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
- Semantic runtime: `evaluate` / `evaluate_with_cases` run their statements through a new
  `engine.run_statements(...)` that takes the grants Layer 1 needs (each opportunity's raw slot,
  plus the slots of extra-field and lookup pipelines). Two differences from a Data query, both
  forced by what the runtime does and both stated in code:
  - `search_path` is `public` (the compiler and query builder emit bare `labs_raw_visit_cache`);
    the role's grants, not the path, are the boundary there, as they are for a reader login.
  - `evaluate_with_cases` and `materialize_visits` create TEMPORARY tables. A temp table is
    allowed for the reader (Postgres grants TEMP to PUBLIC); whether `transaction_read_only`
    permits it is checked against the real server before relying on it. `materialize_visits`
    hands a table name to later calls on the same connection, so it stays on the app connection
    under `SET LOCAL ROLE` + grants inside the caller's transaction (it is the history rebuild,
    run by the worker over registries already validated).
  - Timeout: the space limit does not apply (there is no space); the runtime gets its own cap,
    `limits.SEMANTIC_STATEMENT_TIMEOUT_MS`, set above the slowest measured week (66 s, 2026-10-04).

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
