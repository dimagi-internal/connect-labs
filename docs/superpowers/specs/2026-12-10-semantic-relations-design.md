# The semantic layer as relations a Data query can read

Date: 2026-12-10. Status: building (session B of the labs data-path review).

## Why

Over seven days agents made 4,128 `data_query` calls, 21 `semantic_registry_explain` and 28
`workflow_run_indicators`. The guidance says "governed measures first", but a query could not
name a governed measure: the semantic layer ran only through its own tools, and
`semantic_registry_explain` returned a compiled statement whose Layer 1 was a placeholder, which
`data_query` cannot run. So every analysis rebuilt KMC's properties from `form_json`, at 20k
characters, with its own definitions. This builds what `2026-10-22-labsdata-agent-design.md`
planned and never built: a structured semantic query path beside raw SQL.

## What

In a data space whose workflow is graded by a semantic registry (a `semantic_snapshot`
report -- the workflows `workflow_run_indicators` reads), the query may name two more relations:

- **`sem_<entity>`** (`sem_baby` for KMC): one row per entity, every Layer 2 property as a column,
  plus `opportunity_id`, `username`, `llo` and the entity key (`baby_id` = `<opp>|<case id>`).
  `JOIN sem_baby ON ...` replaces re-deriving a property from form fields.
- **`sem_indicators`**: every Layer 3 indicator at every grain, long form:
  `grain` (programme, llo, opportunity, flw, worker, month), `llo`, `opportunity_id`,
  `username`, `cohort_month`, `n_cases`, `indicator`, `measure`, `title`, `unit`, `value`,
  `numerator`, `denominator`, `suppressed`. Select an indicator by name:
  `WHERE indicator = 'C09' AND grain = 'opportunity'`.

Both are graded **as of today**, or as of `data_query`'s `as_of` (a date: a saved run's period
end reproduces that run).

## How: one chain, the run's own

The relations are CTEs of the same statement `data_query` already runs, so they inherit its whole
sandbox: `labs_data_reader` (or its login), RLS over the granted `(opportunity, slot)` pairs,
read-only, the space's timeout, empty `search_path`, rolled back, audited with a hash of the SQL.
Nothing is stored.

The SQL is the runtime's own, not a copy:

1. **Binding**: `semantic_relations.bind` mirrors `snapshot_builders._resolve_semantic`.
   `resolve_registry_for` reads the workflow's bound registry (record or on-disk). The entity
   pipeline, the extra-field pipelines and the lookup pipelines are the configs
   `workflow_selection` already read as the person (`read_pipeline`), so nothing is read twice.
2. **Layer 1**: `layer1.build_visit_sql` over the space's opportunities, as `evaluate` builds it.
3. **Layer 2**: `compiler.compile_props_sql`, the statement `runtime.evaluate_with_cases`
   materialises for a saved run, here a `MATERIALIZED` CTE (`semantic_props`).
4. **Layer 3**: `compiler._rollup_select(source="semantic_props")`, the same GROUPING SETS
   select the run grades, unpivoted into long form. `value` is reported the way
   `workflow_run_indicators` reports a cell: a `%` indicator as a fraction.

Two adaptations make generated SQL run in the sandbox, and both are mechanical:

- Layer 1 names `labs_raw_visit_cache` unqualified, and the sandbox's `search_path` is empty.
  The statement defines `labs_raw_visit_cache AS NOT MATERIALIZED (SELECT * FROM
  public.labs_raw_visit_cache)`. The CTE shadows the name for every nested read. Because it is
  inlined, the extraction's predicates still reach the index, and RLS still applies to the real
  table underneath.
- `haversine_meters` (a window visit column) is qualified as `public.haversine_meters`.

**No new grant surface.** The relations are offered only when every pipeline they read lives
in the Connect visits slot (`raw_slot_id == USER_VISITS_RAW_SLOT`), the slot `visits` already
reads under the same grants, and has no `joins`. A registry that reads another source (a
CommCare HQ lookup, say) is listed with that reason and not offered, as `pipelines.py` treats
such pipelines. An agent that is not cleared for sensitive rows gets them withheld exactly as
for any other relation, because the result goes through `service.query`.

## One governed number

`labsdata/tests/test_semantic_relations.py` runs the KMC registry over real raw-cache rows
twice: through `runtime.evaluate(scopes=...)` (what a run grades) and through
`engine.run_query` over `sem_indicators` as the reader role. It asserts that the indicators
agree at programme, opportunity and flw grain, and that `sem_baby` holds the same cases as
`evaluate_with_cases`.

## Explain becomes runnable

`semantic_registry_explain` keeps its compiled chain for reading, and adds `in_data_query`:
the `sem_indicators` SELECT for each indicator at the asked scope, which runs as-is in
`data_query` in a space graded by the registry, and the `sem_<entity>` relation that holds
every property the chain names.

## Guidance

- `data_describe` lists `semantic` (the relations, their columns with each property's `means`,
  every indicator with its definition) beside `relations`.
- `SQL_NOTES` and `ANSWERING_RULES` rule 2 say to start from them.
- The labsdata agent's `answer-data` skill matches.

## Not in this change

- **Bands.** `band` (red/yellow/insufficient/not credible/not in app) is graded in Python from
  `bands`, `min_denominator`, credibility and app availability, so it stays with
  `workflow_run_indicators`. `sem_indicators` gives the value, its numerator, denominator and
  `suppressed`, and the guidance says to quote a band only from the run.
- **Spaces without a workflow.** A space of bare opportunities that a registry covers
  (`related_registries`) has no pipeline to build Layer 1 from: the registry names pipelines
  by alias, and only a workflow maps an alias to a pipeline. `data_describe` says to choose a
  workflow graded by that registry.

## Reading the workflow's stored rows (2026-12-31)

Recomputing Layer 1 on every query cost about ten seconds on a KMC-sized space, for values the
workflow's pipelines had mostly stored already. `labsdata/stored_indicators.py` reads those rows
when it can prove they are the same.

- **Checked, not assumed.** A pipeline field and a registry aggregate can share a name and differ. A
  background task works out every per-entity value both ways and keeps only those equal for every entity
  (`IS NOT DISTINCT FROM`, with no entity on one side only). The record belongs to one registry, one set of
  pipeline definitions and one copy of the visits and rows; any of them moving discards it.
- **Otherwise the visits, with only the fields the query needs** (`FromVisits`). Most of a live query's time goes
  on unpacking form fields, and a query rarely needs a tenth of them. The registry's documents and the pipeline's
  field list are cut to what the query reads; the definitions are the registry's own, so nothing is checked at run
  time (`test_the_visits_answer_the_same_from_only_the_fields_a_query_needs` compares every indicator and column).
  Fields the pipeline filters on are always kept. A registry with window columns in play, lookups, or a worker-day
  measure reads every field.
- **Two visits on one day** are put in visit-id order (`_settle_ties`), as a pipeline's `first` and `last` are. A
  registry's `ORDER BY visit_date DESC` alone lets Postgres pick either, and a figure would then change by a case
  with the other columns a query reads. The program report's own SQL is not changed by this.
- **All or nothing per query.** Every value a query needs is verified, or the whole query reads the visits.
  A statement that fails over stored rows runs again over the visits. An `as_of` before the latest visit
  reads the visits, since stored rows include later ones.
- **Said on every result.** `origin` names what was read, as of when, and why (`labsdata/origin.py`).
- **Suggested, never done.** When at most five fields, copied from the entity pipeline to the visit-level one,
  would cover more indicators, the page offers it. Only the person's confirmed click adds them
  (`labsdata/pipeline_fields.py`); no agent tool or page action reaches it.
- **Always from the visits:** `worker_day` measures, a plausibility walk, and any value that reads `:as_of`
  inside an aggregate.
