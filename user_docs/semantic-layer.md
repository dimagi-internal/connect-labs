# The Semantic Layer

The semantic layer is where Labs keeps the **definitions** behind a report's indicators: what a baby has to be to count, what an indicator counts, when a figure is too thin to show, and what counts as good or bad. Those definitions are stored as data in a **registry**. Labs turns the registry into SQL and runs it against the visit data every time a report loads.

This page is the detailed companion to [Reports with Claude](reports-with-claude.md). It covers:

- [how the layer works](#how-it-works), end to end
- [what a registry contains](#what-a-registry-contains)
- [how to read the SQL it generates](#reading-the-generated-sql), and [how to debug a number](#debugging-a-number)
- [converting an existing report](#converting-an-existing-report) to the semantic approach
- [how to manage registries](#managing-registries-across-programmes) across several opportunities and programmes

!!! info "Who this is for"
    Anyone who owns indicator definitions or needs to explain a number: M&E leads, programme analysts, and whoever
    answers "why does this say 38%?". You don't need to write SQL. The sections on SQL show you what to look for,
    and Claude can do the reading.

!!! note "KMC is one registry, not the shape of the engine"
    The KMC reports were the first on the semantic layer, and the engine used to assume KMC data: a baby, a weight
    series, organisations (LLOs). It no longer does. What a registry counts (its **entity**), the extra columns it
    adds to each visit, which pipelines feed it and whether it has a reading series are all declared in the registry
    itself — see [The model](#the-model). A second, non-KMC registry, `visit_quality`, ships alongside KMC as a worked
    example.

---

## Why it exists

Before the semantic layer, each KMC report worked out its indicators in JavaScript inside the page. That caused three problems:

- **Definitions couldn't be read or reviewed as data.** They were buried in page code.
- **Copies drifted.** The live page and the saved weekly run each had their own copy of the logic, so they could disagree about the same number.
- **Every change to a definition needed a code deploy.**

The semantic layer replaced that with **one** set of definitions, stored as a record and run by **one** engine. The live report, saved weekly runs, the Opportunity Report and the Worker Review drill all read the same definitions. Change a definition, and all of them change on the next load. Before the switch, the engine's results were checked against the old JavaScript report on every indicator at every level: 5,698 checks, with no differences.

---

## How it works

A number on a report is built in three layers, and a fourth set of facts about the deployment decides when to show it.

```mermaid
graph TD
    CACHE[Visit cache<br/>submitted forms from Connect] --> L1
    L1[Layer 1: visit extraction<br/>one row per visit, named columns<br/><i>built from the report's pipeline</i>] --> L2
    L2[Layer 2: properties<br/>one row per baby: eligible? died?<br/>weight gain computable?] --> L3
    L3[Layer 3: indicators<br/>numerator, denominator, value<br/>grouped by programme / LLO / opportunity / worker / month] --> G
    D[Deployment facts<br/>which LLO each opportunity belongs to,<br/>which questions each app asks,<br/>which LLOs record credibly] --> G
    G[Grading<br/>minimum denominator, colour bands,<br/>n/a, not credible] --> R[Report page / saved run]
```

| Layer | What it is | Where it lives | How you change it |
| --- | --- | --- | --- |
| **1. Visit extraction** | Which form answers are read, and from where, with every fallback path. One row per visit. | The report's **pipeline** (the `children` pipeline, plus `visits` for weights). | Change the pipeline. Claude uses `pipeline_update_schema`. |
| **2. Properties** | Facts about each baby, worked out from all of that baby's visits: *started*, *eligible*, *died*, *weight gain computable*… | The registry's **properties** document. | Edit the registry. |
| **3. Indicators** | Each indicator as three measures: a numerator, a denominator, and the value (numerator ÷ denominator). Also its title, colour bands, minimum denominator and direction. | The registry's **indicators** document. | Edit the registry. |
| **Deployment facts** | Which LLO each opportunity belongs to, which questions each opportunity's app actually asks, and which LLOs record deaths or completion credibly. | The registry's **deployment** document. | Edit the registry. |

**Layer 1 is never written by hand.** It is generated from the pipeline's own field definitions. That is deliberate: when the semantic layer was first built, a hand-written version quietly kept only 3 of the 10 ways a danger sign can be recorded, and three indicators came out wrong. The pipeline already knew all ten.

### What happens when a report loads

- **KMC Programme Report.** A saved (completed) run shows the numbers stored with it and runs nothing. A live run asks the server to build what the snapshot *would* contain right now. The server reads the cached visit data, generates Layer 1 from the pipeline, compiles the registry into one SQL statement, runs it, then grades the results.
- **KMC Opportunity Report.** Calls the semantic endpoint (`/labs/workflow/api/<id>/semantic/`) directly and grades the rows in the page.
- **KMC Worker Review.** Reads the Programme Report run's figures, and asks the semantic endpoint for one row per baby for the worker being reviewed.

**Nothing about the results is cached.** Every live load recomputes every indicator at every level from the visit cache, which takes tens of seconds for a large programme. Only the raw visit data is cached, for about 90 minutes. If it's missing, the report says so (see [Debugging a number](#debugging-a-number)).

### Saved runs use the same definitions

A saved weekly run is graded by the same engine, cut off at the run's end date. It stores the definitions it was graded with, so a later change to a threshold can't silently re-colour an old run. To restate past weeks under new definitions, **rebuild history** explicitly (see [Reports with Claude](reports-with-claude.md#rebuild-the-trend-after-a-definition-change)).

---

## What a registry contains

A registry is one record with three documents. These excerpts come from the KMC registry, trimmed.

### The model

The top of the properties document says what one row is and where the visit rows come from:

```yaml
entity:
  name: baby                 # one row per baby; the row key is baby_id
  plural: babies             # used in explanations
  key: baby_case_id          # the visit column that identifies a baby within an opportunity
  cohort_date: 'COALESCE(reg_date, first_visit::timestamp)'   # which month a baby belongs to
  worker: last_visit         # which worker a baby counts for (see below); default alphabetical
visit_columns:               # extra columns added to every visit row
  - name: child_alive_no
    word_match: { column: death_visits, word: 'no' }   # the answer contains the word "no"
  - name: ebf_recorded
    sql: 'ebf_visits IS NOT NULL'
  - name: form_name
    column: form_names                                 # a plain rename
pipelines:
  entity: children           # the report's pipeline the visit rows are built from
  extra_fields: { weight_g: visits }   # a column taken from another of the report's pipelines
```

**Which worker an entity counts for.** One entity is often visited by more than one worker, say a mother handed from one FLW to another. It is still one row, so at the worker scopes (`flw`, `flw_month`, `case`) it counts for exactly one of them. `entity.worker` chooses which:

| `entity.worker` | The entity counts for | Use it when |
| --- | --- | --- |
| `alphabetical` (default) | the visitor whose username sorts first | never by choice. It keeps older registries' numbers unchanged, but nothing about a name says the case is theirs |
| `first_visit` | the worker of its first visit | the worker who found or registered it owns it |
| `last_visit` | the worker of its latest visit, as of the report date | the worker who has it now owns it (MBW's audit) |

Ties on the visit date break on the visit id. With `first_visit` or `last_visit`, a one-worker read (`flw=`) returns exactly the entities that worker owns, each with all of its visits, including other workers' visits. Those are the same rows the `flw` scope gives that worker across the whole cohort.

This decides whose entity it is, not whose visits they are. A measure that should credit each VISIT to the worker who made it, such as minutes per visit, is not an entity measure.

and the indicators document can set defaults:

```yaml
defaults: { min_denominator: 20 }   # the floor for an indicator that sets none of its own
series: [KMC]                       # the indicator family (or families)
```

`visit_quality` answers the same questions differently: one row per **beneficiary** keyed by `entity_id`,
cohorted on the first visit, visit columns built from `status` and `flagged`, one `visits` pipeline, no weight
series and no organisations.

#### Data from another source: lookups

`extra_fields` only works when both pipelines read the **same forms**: it evaluates the other pipeline's
field paths against the entity pipeline's own visit rows. A pipeline on a **different source** (CommCare HQ
registration forms, or a supervisor app's checklist) has rows of its own, so its fields are **joined** onto each
visit instead, with a lookup:

```yaml
pipelines:
  entity: visits
  lookups:
    registration:                  # a name for the lookup
      pipeline: registrations      # the report's pipeline to read (an HQ form pipeline here)
      "on": mother_case_id         # the visit column to match...
      key: mother_case_id          # ...against this field of the lookup pipeline (or `username`)
      fields: { eligible_at_reg: eligible_full_intervention_bonus }   # new column: its field
      pick: latest                 # several rows per key: latest | earliest | max | min | count
    gs:
      pipeline: gs_forms
      "on": username               # one Gold Standard score per worker
      key: username
      fields: { gs_score: gs_score }
      pick: max                    # compares numbers, so "100" beats "90"; non-numbers are ignored
```

Keep the quotes on `"on"`: YAML reads a bare `on` as *true*.

Each lookup matches within one opportunity. A visit with no matching row keeps its place, with NULLs, and a
lookup never duplicates a visit. `latest` and `earliest` go by the row's date (for an HQ form, when HQ
received it). The lookup's fields must be ones its pipeline computes in SQL. A field its pipeline builds in
Python (an `extractor`) is refused by name, so give the pipeline plain path fields for what the registry needs.

If a lookup's pipeline has no data loaded for an opportunity, every visit there reads NULL. The semantic
endpoint says so in `lookups_missing: {<lookup>: [opportunity ids]}`, beside `opportunities_missing`.

#### Photo review results (`labs_audits`)

Labs' own image audits can feed a registry. A pipeline with `"data_source": {"type": "labs_audits"}`
has one row per **audited visit** of the opportunity, carrying that visit's human photo-review counts --
`n_pass`, `n_fail`, `n_duplicate_fake`, `n_pending` and `n_decided` (pass + fail + duplicate/fake) -- read
at `audit.<name>` (declare them with `transform: "int"`). Only a reviewer's decision counts, never the AI
reviewer's; an image reviewed in several audits counts once, with its latest decision. See
`connect_labs/workflow/WORKFLOW_REFERENCE.md`, section "Labs audit results (`labs_audits`)",
for the exact rules. An opportunity with no reviewed audits yet yields an empty, valid result: its photo
approval rate is simply blank until the first review is done.

Its rows join on the visit itself:

```yaml
pipelines:
  entity: visits
  lookups:
    photo_audit:
      pipeline: photo_audits       # the report's labs_audits pipeline
      "on": visit_id
      key: visit_id
      pick: latest                 # one row per visit, so any pick gives the same value
      fields: { photos_pass: n_pass, photos_decided: n_decided }
aggregates:
  - { name: photos_pass_n, sql: 'COALESCE(SUM(photos_pass), 0)' }       # an unaudited visit adds 0
  - { name: photos_decided_n, sql: 'COALESCE(SUM(photos_decided), 0)' }
```

and the rate is a ratio of sums, never an average of per-row rates:

```yaml
measures:
  - { name: photo_approval_rate, type: number, sql: '100.0 * {photos_passed} / NULLIF({photos_decided}, 0)' }
  - { name: photos_passed, type: sum, sql: '{CUBE}.photos_pass_n' }
  - { name: photos_decided, type: sum, sql: '{CUBE}.photos_decided_n' }
```

**Who a worker's figure credits.** At the worker scope a measure groups the registry's ENTITY rows by the
entity's worker. In a registry whose entity is the visit (`entity: {key: visit_id}`) that worker is the
one who made the visit and took the photos. In a registry whose entity is a mother or a child, it is the
entity's worker (`entity.worker`) -- with `last_visit`, a photo another worker took on an earlier visit to
the same mother counts for whoever visited her last. The programme and opportunity figures are the same
either way. To credit the worker who took each photo in a mother or child registry, use worker-day
`sum` measures and a ratio of them -- see "Measures over worker-days (`grain: worker_day`)" below, which
has the photo approval example.

#### The previous visit: window columns

Some rules compare a visit with the **previous visit to the same case**, such as the distance moved or the
days since. Two visit-column kinds do that:

```yaml
visit_columns:
  - name: prev_visit_date
    previous: { column: visit_date, partition_by: [mother_case_id], order_by: visit_date }
  - name: metres_from_prev
    distance_from_previous: { lat: latitude, lon: longitude,
                              partition_by: [mother_case_id], order_by: visit_date }
  - name: far_from_prev
    sql: 'metres_from_prev > 1000'      # a row-level column may read a window or lookup column
```

- `previous` gives the value of `column` on the case's previous visit. With `skip_null: true` it takes the
  previous visit that *has* a value.
- `distance_from_previous` gives metres from the case's previous visit with a GPS reading. Visits without a
  reading are skipped, as the pipelines' `lag_haversine` does.

A third kind asks whether **any other** visit in the group was close by, whichever came first:

```yaml
  - name: near_another_mother
    near_other: { lat: latitude, lon: longitude, within_m: 20, differs: mother_case_id,
                  partition_by: [username, visit_date] }
```

- `near_other` is 1 when another visit in the group, with a different `differs` value, was within `within_m`
  metres (at most 1,000). It is 0 when none was, and empty when the visit has no reading.

A lookup can ask the same of its own rows, such as homes registered close together:

```yaml
lookups:
  reg:
    pipeline: registrations
    "on": mother_case_id
    key: mother_case_id
    fields: { home_lat: reg_lat, home_lon: reg_lon, reg_place: place }
    near_other: { name: near_home_since, lat: home_lat, lon: home_lon, within_m: 20, where: { reg_place: home } }
```

This gives a date: when the first other row nearby was received. Compare it with `:as_of` in a property, so a
report for an earlier week leaves out later registrations. `where` is optional.

All of them are always partitioned by opportunity as well (a case id can repeat across opportunities), and ties
on `order_by` break by visit id. The previous visit can be another worker's, so a report for one worker still
reads every visit to that worker's cases.

#### Fields a pipeline may not carry yet: `optional`, and `labels` columns

```yaml
visit_columns:
  - name: referred_no
    optional: true                                   # NULL until the pipeline carries referral_answer
    word_match: { column: referral_answer, word: 'no' }
  - name: danger_signs
    optional: true
    labels:                                          # the labels of every field that holds its word
      - { column: ds_pus, word: 'yes', label: 'pus in the eyes, skin or belly button' }
      - { column: dsl_fever, word: 'ok', label: 'fever' }
```

- `optional: true` makes a column read `NULL` (typed by its kind) while the report's pipeline does not yet
  produce a field it reads, so a registry can use new fields before the live pipeline record is updated.
  Add the fields to the pipeline first all the same: until then the column, and everything built on it, is empty.
- A `case_series` column must be one of these visit columns (never a raw pipeline field), so `optional` guards it.
- `labels` gives a comma-separated list of the labels whose field contains the word (whole word, any case), or
  `NULL` when none does. A label is plain words; one that could carry SQL is refused.

Registries saved before these sections existed (the live KMC records) have none of them. For those, and only
those, Labs supplies KMC's values; a registry that declares `entity:` as a mapping gets nothing it didn't declare.

### Properties (Layer 2)

```yaml
constants:
  MATURITY_OUTCOME_DAYS: 28   # a baby counts toward outcomes 28 days after their first visit
  STARTED_MIN_VISITS: 2       # "started" means two or more follow-up visits
aggregates:              # one value per baby, over all their visits
  - name: death_visits
    label: 'Visits recording death'
    sql: 'COUNT(*) FILTER (WHERE child_alive_no)'
weight_series:           # optional: how the day-by-day weight series is cleaned
  value_column: weight_g
  day_collapse: 'AVG(weight_g)'
  valid: 'weight_g BETWEEN :WMIN AND :WMAX'
  derived:
    - name: win_n        # weighings in the first 21 days of the series
      sql: 'COUNT(*) FILTER (WHERE NOT is_seed AND series_day <= :SERIES_WINDOW_DAYS)'
properties:              # yes/no or numeric facts about each baby
  - name: eligible_28d
    label: 'Followed 28+ days'
    type: bool
    sql: 'started AND first_visit IS NOT NULL AND days_since_first_visit >= :MATURITY_OUTCOME_DAYS'
```

- **Constants** are named numbers. Writing `:MATURITY_OUTCOME_DAYS` anywhere means 28, and changing the constant changes every rule that uses it.
- **Aggregates** summarise a baby's visits: how many there were, the first visit date, how many recorded a death.
- **The weight series** (optional — a registry without one has no series steps at all) turns raw readings into one clean value per day, then works out things like "was there an impossible jump between weighings?" and "how fast did the baby gain over the first 21 days?"
- **Properties** are built from the above and from each other. Labs works out the order: `eligible_28d` needs `started`, so `started` is computed first.

The weight series' steps carry the previous reading and its day (`prev_w`, `prev_day`) and the one before
(`prev2_w`, `prev2_day`), so a derived column can ask about three readings running.

#### Is each weight believable? `weight_series.plausibility`

Optional. It scores every weight with two checks (KMC's "% Plausible Weights"):

1. **Within age bounds:** the WHO weight-for-age z-score is between `z_min` and `z_max`, at the corrected age
   when the baby was born early. When there is no WHO value for the age (a negative corrected age, or over
   365 days), this check does not apply.
2. **A believable change:** the weight sits inside a band around the **last weight that passed**, not just the
   previous one, so one wrong entry fails once instead of twice. The band is `ref x (1 - drop) - leeway_g` to
   `ref + gain_g_per_kg_day x ref in kg x days + leeway_g`, with `drop_young` up to `young_max_days` of age and
   `drop_old` after. It does not apply to an enrolment (seed) weight on its own, or when nothing passed before.

A weight passes when no check that applies fails.

```yaml
weight_series:
  plausibility:
    sex: "CASE WHEN child_sex ~* '^m' THEN 1 WHEN child_sex ~* '^f' THEN 2 END"   # 1 male, 2 female
    birth_date: 'child_dob'
    age_offset_days: 'CASE WHEN gestational_age_wks < 37 THEN (40 - gestational_age_wks) * 7 ELSE 0 END'
    z_min: -6
    z_max: 5
    seed: true      # also score the seed reading (the enrolment weight)
    derived:        # one value per baby, over its scored weights
      - name: pw_n
        sql: 'COUNT(*) FILTER (WHERE scored)'
      - name: pw_pass_n
        sql: 'COUNT(*) FILTER (WHERE passes)'
```

- `sex`, `birth_date` and `age_offset_days` are worked out from the baby's aggregates. A weight is **scored**
  only when the baby has a birth date and a sex.
- The `derived` columns can read `day`, `w`, `is_seed`, `scored`, `age_days`, `corrected_age_days`, `check1`,
  `check2`, `passes`, `ref_w` and `ref_day`. A check that does not apply is NULL.
- Every weight counts, including ones outside the series' `valid` range: those are what this is for. Same-day
  weights are averaged, as in the series. The seed reading's `exclude` rule is not applied either.
- Defaults: `young_max_days` 14, `drop_young` 0.15, `drop_old` 0.10, `leeway_g` 50, `gain_g_per_kg_day` 50.
- The WHO values ship with Labs (`semantic/who_wfa.py`, the WHO expanded tables, days 0 to 365).
- A registry without the block compiles exactly as before.

**A growth window from a date.** Add `anchor_date` (an entity date, e.g. `reg_form_date`) and the `derived`
columns can also read `anchor_day` and `w_visit`, the day's average of VISIT weights only (NULL on a day with only
the enrolment weight). KMC's growth window, "plausible visit weights from enrolment through day 42", is then
`passes AND NOT is_seed AND day BETWEEN anchor_day AND anchor_day + 42`. Without `anchor_date` neither column
exists and nothing changes.

#### Lookup tables: `tables` and `interpolate`

A registry can keep a small table as data and a property can read a value off it, so the table can be edited without
rewriting SQL. KMC's velocity conversion table (metric 3) is one:

```yaml
tables:
  velocity_conversion:
    bands:                                  # columns: half-open ranges on the band value
      - { name: '<1000', below: 1000 }
      - { name: '1000-1499', from: 1000, below: 1500 }
      - { name: '2000+', from: 2000 }
    rows:                                   # out = the row's value; one cell per band
      - { out: -4, values: [12.3, 1.6, -3.3] }
      - { out: -3, values: [12.4, 4.4, -2.8] }
properties:
  - name: adj_velocity
    interpolate: { table: velocity_conversion, band_by: start_weight_g, x: velocity, round: 1 }
```

- The band is the column whose range holds `band_by`. In that column, consecutive rows with the same value are one
  point at the average of their `out`; between points the value is interpolated on a straight line; outside the
  first or last point it is that end point's value. `round` rounds half away from zero, in exact decimals.
- NULL when `band_by` or `x` is NULL.
- The property's `sql` is written for you from the table when the registry is saved (or validated), and validation
  refuses a property whose `sql` no longer matches its table, so an edited table can never leave a stale formula.
- Bands must touch end to end, `out` must rise down the table, and each column must not fall.

### Case states

A **case state** is something about one case, as of the report date, that a coach can talk to the worker about
(KMC: "danger sign recorded, no referral", "a weighing that is hard to believe", "weight has stalled", "growing
well"). It is an ordinary `bool` property named `case_state_*` with a `case_state:` block; Labs knows nothing
else about it. `workflow/WORKFLOW_REFERENCE.md` § Case coaching says how a run and a coaching send use it.

```yaml
case_about:            # the "About this case" line; a template, or a list of {when, text} choices
  - { when: birth_weight_g, text: 'Birth weight {birth_weight_g|grams} g; registered {reg_date|day}; ...' }
  - { text: 'Birth weight not recorded; registered {reg_date|day}; ...' }
case_name:             # what the case is called (briefing, picture, case lists); else its label field
  - { when: [child_name, mother_name], text: 'Baby {child_name} · mother {mother_name}' }
  - { when: mother_name, text: 'Baby of {mother_name}' }
case_series:           # what each visit line (and each picture) reads per visit
  - { name: weight, column: visit_weight_g, label: Weight, format: grams, unit: g,
      line: 'weight {value} g', missing: 'weight not recorded',
      seed: true }     # the weight series' seed reading fills its day (registration weight)
  - { name: timeliness, column: visit_timeliness, label: Timing, format: text,
      brief: false }   # drawn on a picture, left out of the briefing's visit lines
properties:
  - name: case_state_danger_unreferred
    label: 'Danger sign recorded, no referral'
    means: 'At a recent visit the worker recorded a danger sign ... and the baby was not referred.'
    type: bool
    sql: 'weight_series_believable AND COALESCE(unreferred_danger_date::date >= (:as_of)::date - :STATE_RECENT_DAYS, FALSE)'
    case_state:
      tone: urgent                 # celebrate | check | concern | urgent
      priority: 10                 # lower is more urgent; a case in several states is coached on its most urgent
      date: unreferred_danger_date # the column dating the evidence
      evidence: [unreferred_danger_date, unreferred_danger_signs]
      facts: 'On {unreferred_danger_date|day} the visit recorded {unreferred_danger_signs}, and the baby was not referred.'
      picture:
        type: case_summary         # a title, the case's name, a banner of facts, up to 4 panels (2x2)
        title: 'Danger sign, not referred'
        banner: ['{child_sex}', '{age_days|int} days', 'KMC: {kmc_providers|list}']
        panels:
          - { kind: signs, title: 'Danger signs', signs: unreferred_danger_signs, date: unreferred_danger_date }
          - { kind: list, title: 'What to do', tone: sunset, items: ['See the baby today', ...] }
          - { kind: visits, timeliness: timeliness, on_time: 'On-time', danger: danger_check, danger_yes: 'yes',
              due_from: next_visit_start, due_to: next_visit_end, overdue_days: next_visit_overdue_days }
          - { kind: series, series: feeds, title: 'Feeds in 24 h', floor: { value: 12, label: 'min' } }
      coach:
        approach: '...how a coach should talk about it...'
        next_steps: '...the step to agree...'
        limits: '...what the data does not tell...'
```

- **Templates** fill `{column}` from the case row, with an optional filter: `int`, `1dp`, `abs`, `signed`,
  `grams` (`1,350`), `date` (`17 May`), `day` (`17 May 2026`), `days`, `words` (`Direct_breastfeed` ->
  `Direct breastfeed`), `list` (`mother father` -> `mother & father`). A missing value reads `not recorded`.
  A list of `{when, text}` picks the first whose `when` column -- or every column of a `when` list -- is set
  (the last may omit `when`). A banner chip, a panel line and `case_name` are left out, never "not recorded",
  when a column they name is unset.
- **Pictures** are generic types, each with its own keys: `case_summary` (the EMR-style summary, its panels
  `series`, `bars`, `visits`, `list`, `signs`, `facts` -- `case_states.PANEL_KINDS`), and the single-chart
  `series_vs_reference`, `series_highlight_step`, `series_with_bars`, `sign_card`. They read `case_series` and the
  row; no picture is programme code. A case summary is drawn 600 x 450 (4:3); the rest 600 x 400 (3:2).
  A case summary's panels are drawn in the order listed (top row first), each with a **status pill**
  worked out from its own config: a `reference` band -- behind when the measured rate is under its `low`
  ("Behind · 4.8 g/kg/day"); a `floor` -- below target when the last reading is under it; `visits` -- overdue
  when the run date is past the due window ("23 days overdue"), else "On schedule". `status: {bad, good}`
  rewords it (`{rate}`, `{unit}`, `{days}` are filled). A `floor.value` may name one of the registry's
  `constants` (`floor: { value: S2S_TARGET_HOURS, label: 'target' }`). `bars` panels are drawn as lines.
- **Optional visit columns** read NULL until the pipeline carries their field; `null_as: text|numeric|date|boolean`
  says what type that NULL is (default numeric), so a text column compared with `''` still compiles.
- **Validation** refuses a case state that is not `bool`, a key that is not a `case_state` key, a column a template
  or `evidence` names that the case row does not have, an unknown filter or picture type, a duplicate priority, and
  a `coach` without all three of `approach`, `next_steps`, `limits` -- the coach is briefed with them.
- **Make the states exclusive in their SQL** where a case should be in one at most (KMC: danger and the growth states
  require a believable weight series; faltering and thriving also require no danger). Use `(:as_of)::date` for
  "recent": the report date, never today.
- **Count them** with a `count` indicator per state (`numerator` filtered on `{CUBE}.case_state_*`), so a report
  shows how many cases each worker has in each.
- **Saved runs**: a template whose `SNAPSHOT_INPUTS.case_index` sets `case_states: true` stores every case state
  and the columns its facts and picture read in each case row, and the catalog as `snapshot.caseStateCatalog`.

### Indicators (Layer 3)

Every indicator is three measures:

```yaml
  - name: lost_by_day_28                  # the value
    title: Loss to follow-up by day 28
    type: number
    sql: '100.0 * {lost_by_day_28_numerator} / NULLIF({lost_by_day_28_denominator}, 0)'
    meta: { indicator: lost_by_day_28, direction: lower, bands: [10, 25],
            unit: '%', flw_applicable: true }
  - name: lost_by_day_28_numerator        # what's counted
    type: count
    filters: [{ sql: 'NOT {CUBE}.outcome_known' }, { sql: '{CUBE}.eligible_28d' }]
  - name: lost_by_day_28_denominator      # what it's out of
    type: count
    filters: [{ sql: '{CUBE}.eligible_28d' }]
```

Read it as: *of started babies followed for 28 days or more, the percentage whose outcome is unknown.*

- `{CUBE}.eligible_28d` means "the baby's `eligible_28d` property". `{lost_by_day_28_numerator}` means "the numerator measure above".
- The notation is borrowed from [Cube](https://cube.dev), so other tools can read the same file, but nothing runs Cube. Labs compiles it itself.
- An indicator's ID is a plain name and its measure's name. A registry declares its **family** in `series:` (KMC's is `KMC`, `visit_quality`'s is `Q`), and every indicator belongs to it. A registry with several families says which each indicator is in, with `meta.series` or an ID prefix naming the family, and a report can ask for one family at a time.

!!! note "KMC's indicators are working definitions"
    KMC has one set of 24 indicators. It used to have two, the workbook's (C01–C31) and the demo compute spec's
    (N01–N15), which disagreed on when a baby counts as started and how growth is judged. Neal Lesh wrote both; the
    compute spec was his later attempt to make them make sense, so its rules now apply everywhere: started means two
    or more follow-up visits, outcomes wait 28 days and growth 42, growth is judged against the baby's birthweight
    band, and a figure needs 20 babies behind it. The workbook indicators the spec never covered were kept and moved
    onto the same rules; each says so in its note. Expect these to keep changing. Reports saved before the change
    show only the indicators whose definition did not change.

The `meta` block controls how the figure is shown:

| Key | What it does |
| --- | --- |
| `indicator`, `title`, `plain`, `unit` | The ID, the name, the plain-English explanation in the definition popup, and the unit |
| `direction` | `higher` or `lower` is better; `mid2` means both too low and too high are bad (as with mortality); `none` means no colour |
| `bands` | Colour cutoffs. `[60, 40]` with `higher` means green at 60 or more, red below 40, amber between. `mid2` takes two pairs, inner and outer. |
| `min_denominator` | The fewest entities (babies, on KMC) needed to show a figure. Below it the cell shows `n<20`, or whatever the minimum is. Indicators without one use the registry's `defaults.min_denominator` (20 on KMC, 5 on `visit_quality`). |
| `inputs` | The questions the indicator needs. If an opportunity's app never asks one, the figure is **n/a**, not 0. |
| `scope_note`, `prominence`, `category`, `benchmarkable`, `flw_applicable` | Captions, placement on the page, grouping, whether it can be benchmarked across opportunities, whether it makes sense per worker |
| `coach` | What a coaching conversation may discuss about this indicator. `{role: topic, order: 1}` makes it a topic (raised when red or yellow, in `order`); `{part_of: <topic id>}` discusses it as part of that topic; `{role: omit}` keeps it from the coach entirely; `min_n` is the fewest cases or visits before it is raised. Once any indicator has `coach`, every other one is background: the coach is told it under "Context (do not discuss)" and never raises it, and a worker with no topic left gets no check-in. With no `coach` anywhere, the coach raises whatever is red or yellow. |

The indicators document also has **suppression rules**. For example, `mortality` at LLO level depends on whether that LLO records deaths credibly.

#### Measures over worker-days (`grain: worker_day`)

A measure normally aggregates the registry's entity rows. With `grain: worker_day` it aggregates the visits
instead, one row per worker per calendar day, credited to the worker who **made** each visit. Its `sql` names one
visit column, and it takes no filters (put the condition in the visit column):

| `type` | A day's value | A level's value (worker, opportunity, LLO, programme) |
| --- | --- | --- |
| `number` | median of the column over that day's visits | median of the day values |
| `count` | how many of that day's visits have a value | total of the day values |
| `sum` | total of the column over that day's visits | total of the day values |

Each level is computed once; at a scope without one (month, case) the measure is empty.

A `count` or `sum` is a total, so a `type: number` measure may divide one by another. The division happens at
each scope's own level, so it is a ratio of totals everywhere: the worker's photos for a worker, the programme's
for the programme. A `number` (median) worker-day measure can't be used in another measure, because a ratio of
medians isn't a figure of anything.

This is how a figure follows the visit's worker in a registry whose entity is something else. A mother credited to
her latest visitor (`entity.worker: last_visit`) puts every entity-grain figure on that worker, including photos
another worker took on an earlier visit. A worker-day sum doesn't move them.

Two things to know:

- **Only visits with the entity key count.** A visit without one (no `mother_case_id`, say) is in no entity row,
  so it's in no worker-day either. On MBW every visit has a mother.
- **A worker gets a row only if they are some entity's worker.** A worker whose every mother was later visited by
  someone else has no worker row, for this measure as for every other. Their visits still count in the
  opportunity, LLO and programme figures.

The indicator's `min_denominator` is checked against its `_denominator` measure, as always. For a worker-day sum
that is the summed column (photos, below), not a number of entities.

##### Example: photo approval per worker

Labs' own photo reviews come from a `labs_audits` pipeline (one row per audited visit, joined on `visit_id`; see
`connect_labs/workflow/WORKFLOW_REFERENCE.md`, section "Labs audit results", added in #2800).
In a mother registry:

```yaml
# properties
visit_columns:
  - { name: photos_passed_v, sql: 'COALESCE(photos_pass, 0)' }       # an unaudited visit adds 0
  - { name: photos_decided_v, sql: 'COALESCE(photos_decided, 0)' }
pipelines:
  entity: visits
  lookups:
    photo_audit:
      pipeline: photo_audits       # the report's labs_audits pipeline
      "on": visit_id
      key: visit_id
      pick: latest
      fields: { photos_pass: n_pass, photos_decided: n_decided }

# indicators
measures:
  - name: photo_approval
    title: Photo approval rate
    type: number
    sql: '100.0 * {photo_approval_numerator} / NULLIF({photo_approval_denominator}, 0)'
    meta: { indicator: photo_approval, label: Photo approval rate, category: Photo quality,
            unit: '%', direction: higher, flw_applicable: true }
  - { name: photo_approval_numerator, type: sum, grain: worker_day, sql: photos_passed_v }
  - { name: photo_approval_denominator, type: sum, grain: worker_day, sql: photos_decided_v }
```

Read it as: *of the photos a worker took that a reviewer decided, the percentage that passed* (duplicate or fake
counts against; undecided photos are left out).

### Deployment facts

```yaml
llo_map:  { 524: PIPN, 1236: EHA, 10042: BERI }        # opportunity → organisation
settings:
  mortality_recording_credible: { PIPN: true, EHA: true, NAMA: false, GHI: false }
app_asks:                                               # does this opportunity's app ask…
  523: { weights: true, self_referral_visits: false, days_discharge_to_reg: false }
asks_as: { ever_danger_sign: danger_visits, referred: referral_visits }
```

These are facts the data itself can't tell you. That's why they live in the registry, and why [adding an opportunity means editing it](#recommendations) (recommendation 4).

#### Targets: indicators graded against a plan

Some indicators compare what happened with what an organisation committed to, for example "% enrollment on target". The commitment is a plan, not something the cases can tell you, so it's a deployment fact too:

```yaml
targets:
  enrollment:
    unit: registered babies
    source: revised monthly enrollment targets
    llos:
      EHA:  { monthly: { '2026-07': 192, '2026-08': 192, '2027-04': 0 } }
      PIPN: { monthly: { '2026-07': 1108, '2026-08': 1107 } }
```

An indicator names the plan in `meta.target_plan` (not `meta.target`, which is the headline target a report draws). Its own `sql` is the count being compared:

```yaml
- name: enrol_on_target_28d
  sql: '{registered_cases_28d_numerator}'
  meta: { indicator: enrol_on_target_28d, unit: '%', direction: mid2, bands: [[100, 120], [80, 150]],
          min_denominator: 10, window: last_28_days, target_plan: { table: enrollment, window_days: 28 } }
```

When a run is saved, each organisation's figure is its count over its target for the window, which is the `window_days` days ending on the run's date. Each organisation's total is spread evenly over every day from its first to its last month with a target above 0. The programme figure adds up only the organisations that have a target. The % is rounded to a whole number before it is coloured. Below `min_denominator` (a target under 10) there's no figure. Opportunities and workers have no cells, because targets are set per organisation. The saved run also keeps the targets it was graded against (`targets` in the snapshot), so a report can show them.

### How a report reads it (display)

The generic indicator reports — **Indicator Programme Report**, its **Indicator Worker Review** and the **Indicator Opportunity Report** ([Shared Report Templates](shared-report-templates.md)) — have no page code of their own for a programme. Everything a reader sees about the programme comes from the registry. So a new programme gets the whole programme → organisation → opportunity → worker → case drill by writing a registry, not a page.

On each indicator's `meta`:

| Key | What it does | If you leave it out |
|---|---|---|
| `headline` | `true`, or a position (`1`, `2`, …), puts the indicator in the headline tiles; `false` keeps it out of the default five without changing how the others are picked | The first five indicators with `prominence: Top` (or the first five, if none has a prominence) |
| `target` | The goal, in the same units as `bands` (`70` for 70%). Printed under the tile and drawn as the dashed line on its trend | The green edge of `bands` for `higher`/`lower` indicators; no target otherwise |
| `label` | A short name for tiles and column headers | The indicator's `title` |
| `plain` | One plain-English sentence, shown in the definitions panel and column tooltips | None |
| `order` | Sort position inside its category | Registry order |
| `scorecard` | `true`/`false`: whether it is a column in the organisation and worker tables. Each indicator's own value applies to it alone: `false` on one indicator leaves the others on their default | Every `prominence: Top` indicator (or all of them, if none has a prominence) |
| `credibility` | The name of a `settings` table in the deployment facts. The headline figure is pooled over the organisations that table marks credible, and the others' cells are marked | No credibility gate |

And one `display:` block at the top of the indicators document:

```yaml
display:
  title: Kangaroo Mother Care programme            # report heading
  entity: { name: baby, plural: babies,            # what a case is called
            label_field: entity_name,              # the case-index field holding a case's name
            done_property: discharged }            # a bool property: the case's work is finished
  worker: { name: facilitator, plural: facilitators }
  organisation: { name: partner, plural: partners }
  categories: [Scale, Case mix, Follow-up]         # category order in tables
  headline_count: 5                                # tiles, when defaulted
  case_fields:                                     # columns of the case table
    - { field: reg_date, label: Registered, format: date }      # date | count | number | text
    - { field: last_weight_g, label: Latest weight, format: count, unit: g }
  reading: { column: weight_g, label: Weight, unit: g }        # charted per case in the worker review
  visit_fields:                                    # extra columns of one case's visit list
    - { field: weight_g, label: Weight, format: count, unit: g }
    - { field: visit_outcome, label: Outcome,                  # values: stored code -> what a reader sees
        values: { met: Met her, not_home: Not at home, left: Left the programme } }
  visit_flags:                                     # review flags marked on each visit
    - { column: repeat_counts_flag, label: Repeat count }       # flagged when yes / true / 1
    - { column: risk_level, label: High risk, value: high }     # or when it equals `value`
  targets_note: 'Targets from the 2026 workplan.'
  worker_filters:                                  # checkboxes over the worker table
    - { indicator: in_group, label: Reviewed group only, default: false }
```

**Worker filters.** `worker_filters` puts one checkbox per entry beside the worker table's own controls (the "compare with" select). Ticked, it hides every worker whose value for `indicator` (an indicator id, or the name of its measure) at the worker level is not above 0; a worker with no value is hidden too. Ticked filters combine: a worker must pass all of them. Only the worker table's rows, its count and its action buttons follow the filter. The headline tiles, the trends and the organisation and opportunity rows still count everyone. `label` is the checkbox's text (at most 80 characters) and `default: true` starts it ticked. A registry may declare up to five. Saving refuses an entry whose `indicator` is not an indicator of the registry, or that has no `label`. A run keeps the filters it was built with, like the rest of the display.

The indicator behind a filter is usually a per-worker flag that should not be a column. A worker's value is computed like any indicator's, so a flag is the count of the worker's cases that carry a property. To mark workers from a list kept outside the visits, add a lookup on `username` (see [lookups](#data-from-another-source-lookups)) so every visit carries the worker's flag, and a bool property over that column. Then keep the flag off the tiles and the scorecard with `headline: false` and `scorecard: false`. Each applies to that indicator alone, so the registry's other indicators keep their defaults. Do not give the flag a `prominence`, because in a registry where no indicator has one, that would take every other indicator off the default tiles and columns. Set `min_denominator: 1` too, or a worker with fewer cases than the registry's floor would have no value and would be hidden:

```yaml
  - name: in_group
    title: In the reviewed group
    type: number
    sql: '{in_group_numerator}'
    meta: { indicator: in_group, category: Reach, unit: n, direction: none,
            flw_applicable: true, min_denominator: 1, headline: false, scorecard: false }
  - name: in_group_numerator
    type: count
    filters: [{ sql: '{CUBE}.in_reviewed_group' }]   # a bool property
  - name: in_group_denominator
    type: count
```

The flag still appears in the "Indicators and their definitions" list, so give it a `title` and `plain` sentence a reader will understand. List it after the registry's scale indicator. The table's size column is the first `count`-kind indicator in registry order, so a flag listed first would take its place.

**Value labels.** Any `case_fields` or `visit_fields` entry can carry `values`, a map from a value as it is STORED (a form's choice code, such as `not_home`) to the label a reader sees ("Not at home"). The case table, the worker review's visit list and its "… at every visit" header chip all print the label. A value the map does not name prints as stored, so a map can cover only the codes that need words. Keys and labels are strings: quote a numeric code (`'1': Yes`). A map holds at most 100 entries of at most 120 characters each, and saving refuses anything else. The map changes only what is printed: `visit_flags` and the "same as the previous visit" marks still compare the stored value. A saved run keeps the display it was frozen with, so a new map shows on the live report and on runs saved after the change.

`entity.label_field` is how a case is NAMED rather than identified. It names a field of the case index (a column of the entity pipeline): the case table's first column and the worker review's case heading show its value, falling back to the case id when a case has none. Connect carries each visit's case name in `entity_name`, which every pipeline row already has, so `label_field: entity_name` works on any programme with no pipeline change; a form field works too (declare it in the entity pipeline, e.g. `{name: child_name, path: form.child_name}`, and name that). The builder adds the field to the case index it derives, and a run keeps the labels it was built with. It is a label, never a key: selecting a case and reading its visits still go by `entity_id`.

`entity.done_property` says when a case's work is FINISHED, so the reports stop asking for visits it will never get. It names a Layer-2 property of `type: bool` in the properties document -- e.g. `{name: step7_done, type: bool, sql: 'step7_done_date IS NOT NULL'}` for a community that has completed its final step, or a baby discharged -- and saving refuses a name that is not a bool property. Without it, a programme whose cases end by design reads as neglected the moment they end: a facilitator whose communities all finished shows 100% meeting regularity next to a red "no visit for over 14 days" date. With it:

- the red Last-visit rule skips a finished case: a worker, opportunity or organisation whose cases are ALL finished shows its last visit in grey marked "finished" (and the legend says what that means), while one with any case still under way is judged as before, on its latest visit;
- the case lists tag each finished case "finished";
- the worker review draws no open gap ("still open, no visit since") after a finished case's last visit -- the gaps between its visits are still shown.

The builder adds the property to the case index it derives and fills it from the same graded rows as the indicators, as of the run's date. A case is finished only when the property is true; unknown is open. A run keeps the display it was built with, so runs saved before the key was declared read as they did.

**Worker names.** A worker is shown by their display name, not their Connect username. Each saved run resolves the names once per opportunity from Connect's worker list (`user_data`; a labs-only synthetic opportunity is served its manifest personas' `display_name`) and stores them as `byFLW[].name`; selection, review links and audits keep using the username. A worker with no name shows the username, as before. The names stay on the opportunity's own rows: an opportunity report is handed only its own workers, and benchmarks publish no worker-level figures.

`visit_flags` is how an indicator that counts flagged visits (a repeat-count rate, a location-review rate) shows the reader WHICH visits: the worker review names the flags each visit carries, tints those rows, and counts them in the list's heading. It is separate from Connect's own review flag, which gets a "Review flag" column only when some visit carries it. `visit_fields` and `visit_flags` name columns of the visit pipeline; a column the pipeline lacks reads as blank.

Every key is optional. Without the block: the entity noun is the model's `entity.name` / `entity.plural`, workers are "workers", organisations "organisations", categories appear in the order the indicators first use them, the case table shows first visit, last visit and visit count, and the worker review charts the registry's `weight_series` value column if it has one (nothing otherwise).

The **organisation level** is the deployment facts' `llo_map`. A registry without one shows opportunities where organisations would be.

**Opportunity names.** A report names each opportunity by its own name: a synthetic (labs-only) opportunity's registered label, or a real one's name in Connect. The names are captured when a run is built, so a saved week keeps them; an opportunity report is handed only its own. To call an opportunity something else in the report, add `opportunity_labels: { 10082: Partner A site }` to the deployment facts. Nothing is invented: an opportunity with no name reads "Opportunity 10082". A `case_fields` entry must name a column the case index carries: `entity_id`, `username`, `opportunity_id`, `first_visit_date`, `last_visit_date`, `total_visits`, plus any field of the entity pipeline.

The on-disk `visit_quality` registry declares none of this and renders on the defaults. The on-disk `kmc` registry declares the five headline tiles the KMC report shows, their targets, and `credibility: mortality_recording_credible` on mortality.

The resolved block is saved with every run (`display` in the snapshot), next to the thresholds, so a saved report keeps reading the way it did when it was saved.

### Validation

Labs checks every registry before saving it:

- every reference resolves;
- **every piece of SQL** (indicators, properties, aggregates, series rules, visit columns, the cohort date) uses only allow-listed functions, with no subqueries, no references to other tables, and no comments;
- constants are numbers, and every name is a plain identifier (a `word_match` word is letters, digits and `_` only);
- nothing is circular;
- the whole registry compiles at **every** level it can have (programme, opportunity, worker, month, each level by month, single entity — and the LLO levels when it has an `llo_map`; a registry without one simply has no LLO level).

- the display keys above have the right types: a headline position is used once, a percentage target is between 0 and 100, a `case_fields` entry names a column and a known format, a `credibility` table exists in the deployment facts, and each `worker_filters` entry names an indicator of the registry and has a label.

Validation doesn't run the SQL, so **it catches a broken definition, not a wrong number.**

### Editing a saved registry

You don't have to resend a whole document to change part of it. `semantic_registry_update` takes the items you're changing, by `name`:

- `upsert_measures`, `upsert_properties` and `upsert_aggregates` replace an item with the same name where it stands, or add a new one. A new one goes at the end, or after the item named in `insert_after`, so a new indicator can sit beside related ones in the scorecard.
- `remove` deletes items by name, e.g. `{measures: ["old_rate", "old_rate_numerator", "old_rate_denominator"]}`.
- `expected_version` refuses the edit if someone else has changed the registry since you read it, and names the current version.

Adding one indicator with its numerator and denominator is a payload of about 1 KB. Validation still runs on the whole registry after your edit, and a rejected edit saves nothing.

### Deleting a registry

`semantic_registry_delete` removes a registry for good. Name the registry and the home it was created in (one of `organization_id`, `program_id` or `opportunity_id`). You need the same access you need to edit it: membership of that home. A shared registry you can read from somewhere else can't be deleted from there.

It refuses while any report is bound to the registry, and names those reports by workflow id. Rebind them or delete them first, because a report whose registry is gone fails on its next load. The check looks at every organisation, programme and opportunity you belong to, plus shared reports. A report in a home you don't belong to is invisible to you, so it can't be counted.

Every registry has a home. `semantic_registry_create` refuses a create that names none, because Connect can't return a record with no home to anyone, so it could never be read, edited or deleted.

---

## Reading the generated SQL

You rarely need the SQL, but it's the final answer to "what exactly does this count?". Here's how to get it and read it.

### Getting it

| You want | Ask Claude for | What it uses |
| --- | --- | --- |
| One indicator's full logic, in words and SQL | *"Explain lost_by_day_28 on this report, including the SQL."* | `semantic_registry_explain` |
| A list of every indicator with one-line definitions | *"List every indicator in this report's registry."* | `semantic_registry_explain` with no indicators |
| The indicator definitions as a download | Open `/labs/workflow/api/<id>/indicator-definitions/?indicators=lost_by_day_28&format=sql` (or `format=md`) | The report's definitions endpoint |
| Layer 1: how the answers are read from forms | *"Show me the SQL for the children pipeline."* | `pipeline_sql` |

For one indicator, `semantic_registry_explain` returns:

- a plain-English description;
- the numerator and denominator, compiled;
- **every property it depends on, in the order they're computed, with the constants filled in**;
- the aggregates and weight-series values it touches;
- the full compiled statement.

In that statement, Layer 1 appears as a placeholder named `pipeline_visit_rows`. The real Layer 1 comes from `pipeline_sql`.

### Reading it

The compiled statement is one long query built from named steps (*CTEs*). Here's the shape, trimmed from the real output for `lost_by_day_28` and `mortality` at opportunity level:

```sql
WITH visits_all AS (
    SELECT * FROM pipeline_visit_rows          -- Layer 1: one row per visit, from the pipeline
),
visits AS (SELECT * FROM visits_all
    WHERE visit_date < ((CURRENT_DATE)::date + 1)::timestamp)  -- the "as of" cut; a saved run uses its end date

-- ── The weight series ────────────────────────────────────────────────
weight_readings AS ( ... valid readings, 250–8000 g, plus the enrolment weight as a seed ... ),
weight_days     AS ( ... one weight per baby per day ... ),
weight_seq      AS ( ... each day next to the previous one (LAG), days since first visit ... ),
weight_agg      AS (SELECT baby_id,
    COUNT(*) FILTER (WHERE NOT is_seed) AS n_weight_days,
    COUNT(*) FILTER (WHERE NOT is_seed AND series_day <= 21) AS win_n,
    ... FROM weight_seq GROUP BY baby_id),

-- ── One row per baby: aggregates over their visits ──────────────────
visit_agg AS (SELECT opportunity_id || '|' || baby_case_id AS baby_id,
    COUNT(*) AS num_visits, MIN(visit_date) AS first_visit,
    COUNT(*) FILTER (WHERE child_alive_no) AS death_visits, ...
    FROM visits GROUP BY opportunity_id, baby_case_id),
base_m AS (SELECT v.*, w.*,
    CASE v.opportunity_id WHEN 523 THEN 'NAMA' WHEN 524 THEN 'PIPN' ... END AS llo   -- from llo_map
    FROM visit_agg v LEFT JOIN weight_agg w USING (baby_id)),

-- ── Layer 2: properties, one step per dependency level ──────────────
props_0 AS (SELECT base_m.*, (death_visits > 0) AS died, ... FROM base_m),
props_1 AS (SELECT props_0.*,
    (started AND first_visit IS NOT NULL AND days_since_first_visit >= 28) AS eligible_28d, ...
    FROM props_0),
props_2 AS (...), props_3 AS (...),
props AS (SELECT * FROM props_3)

-- ── Layer 3: indicators, grouped by the chosen level ────────────────
SELECT props.opportunity_id, COUNT(*) AS n_cases,
    100.0 * (COUNT(*) FILTER (WHERE NOT props.outcome_known AND props.eligible_28d))
          / NULLIF(COUNT(*) FILTER (WHERE props.eligible_28d), 0) AS lost_by_day_28,
    COUNT(*) FILTER (WHERE ...) AS lost_by_day_28_numerator,
    COUNT(*) FILTER (WHERE ...) AS lost_by_day_28_denominator,
    BOOL_OR(props.llo IS NULL OR props.llo NOT IN ('PIPN', 'EHA')) AS mortality_suppressed,
    MAX(CASE WHEN COALESCE(props.n_weights, 0) > 0 THEN 1 ELSE 0 END) AS anyrec_weights
FROM props GROUP BY props.opportunity_id
```

How to read it, top to bottom:

1. **`visits`**: every visit up to the "as of" date. If a number differs from a saved run, check the date first.
2. **`weight_*`**: the cleaned weight series, one row per baby. The constants (250, 8000, 21) are filled in, so you can see exactly which readings were dropped.
3. **`visit_agg` / `base_m`**: one row per baby, keyed by *opportunity + case*, because the same case ID appears in more than one opportunity. This is also where the baby gets its LLO from `llo_map`. An opportunity missing from `llo_map` gets no LLO.
4. **`props_0`, `props_1`, …**: each property is a column, `(<its rule>) AS <its name>`. Each step can use the columns from the steps before it.
5. **The final `SELECT`**: each indicator is a `COUNT(*) FILTER (WHERE …)` over the babies. The `GROUP BY` is the level: `opportunity_id` here, `llo` for organisations, `(opportunity_id, username)` for workers, nothing at all for the whole programme. A multi-level report asks for several levels at once (`GROUPING SETS`) and labels each row with its level.

!!! note "What's *not* in the SQL"
    The SQL produces counts. It doesn't apply the minimum denominator, the colour bands, n/a for questions an app
    never asks, or "not credible" greying. Those are applied **afterwards**, when the results are graded. The
    `anyrec_*` columns (did anyone record this input?) and `*_suppressed` columns are what grading reads.
    So a figure that's hidden or greyed on screen can still have a perfectly good value in the SQL output.

---

## Debugging a number

Work down this list. Most problems are caught by the first three steps.

1. **Is the data loaded?** The semantic endpoint reports `cold_cache` (nothing loaded, so everything is 0) and `partial_cache` / `opportunities_missing` (some opportunities loaded, so totals are too low). A partial cache once gave 608 babies instead of 8,718 without any error. Ask Claude: *"Is this report's visit cache complete?"*
2. **Which definitions is the report using?** `workflow_get` shows the bound registry: a record ID, or the built-in file if the report isn't bound. Every saved run also records which registry graded it. A common mistake is editing one registry while the report reads another.
3. **Is it the same date?** Live numbers are "as of today". A saved run's are as of its end date. To compare with a saved run, recompute as of that date (`workflow_preview_as_of`, or `as_of=YYYY-MM-DD` on the semantic endpoint).
4. **Read the definition.** Ask Claude to *explain* the indicator: every property in its chain and every constant.
5. **Look at the rows behind it.** The semantic endpoint can return **one row per entity**, meaning per baby on KMC or per beneficiary on `visit_quality` (`scopes=case`, narrowed to one worker with `flw=<opportunity>::<username>`). Each row shows whether that entity is in the denominator (1/0) and the numerator. Pick three and check them by hand against the rule. This is usually where the answer is.
6. **Check the inputs.** An **n/a** means the opportunity's `app_asks` says its app doesn't ask a question the indicator needs. If that's wrong, the fix is in `deployment.app_asks`, not the indicator. (A stale `app_asks` entry once hid two organisations' within-3-days figure, at 72% and 95%.)
7. **Check Layer 1.** If a property looks wrong for every entity, the form answer may not be reaching it. Ask for `pipeline_sql` and check that the question's form paths, **including the fallbacks**, are all there. Missing fallback paths are the most common cause of an indicator that is plausibly but consistently low.
8. **Try a fix before saving it.** A candidate registry can be evaluated against real data without binding it: the semantic endpoint takes `registry_id=<candidate>`. Save a copy with the change, compare, then apply the change to the real one.

Known ways numbers have gone wrong before, so you can recognise them:

| Symptom | Cause |
| --- | --- |
| Some indicators consistently low compared with the old report | Layer 1 missing some of a question's form paths |
| Entities counted twice | Duplicate cached copies of visits, or an entity keyed by its ID alone rather than opportunity + ID (the engine always keys on both) |
| Everything green | Colour bands written as fractions (0.6) for a percentage value (60) |
| An organisation's figure missing at LLO level | Its opportunity isn't in `llo_map` |
| n/a where the app does ask the question | Stale `app_asks` |
| Registry saved but the report didn't change | The report is bound to a different registry, or you're looking at a saved run |

---

## Converting an existing report

### What "converting" means

A report is on the semantic layer when:

1. it is **bound to a registry record**: its definition has `registry_source: {registry_id: N}`;
2. its numbers come from the engine, either the semantic endpoint (`/api/<id>/semantic/`) or a saved run graded by the `semantic_snapshot` builder;
3. its page has no indicator logic of its own. It only displays and grades what comes back.

### Step 1: describe the data (the model)

Every registry starts by saying what it counts. Answer these questions in the registry's [model](#the-model):

| Question | Where it goes |
| --- | --- |
| What is one row, and which visit column identifies it? | `entity: {name, plural, key}` |
| Which month does a row belong to? | `entity.cohort_date` (defaults to a `first_visit` aggregate) |
| Which worker does a row count for, when several visited it? | `entity.worker`: `first_visit`, `last_visit`, or the default `alphabetical` |
| Which extra per-visit columns do the rules need? | `visit_columns` (`word_match`, `sql`, `column`, or a window: `previous`, `distance_from_previous`) |
| Which of the report's pipelines feed it? | `pipelines: {entity, extra_fields}`, plus `lookups` for a pipeline on another source (CommCare HQ forms, Labs photo-review results) |
| Is there a per-entity reading series (weights, MUAC…)? | `weight_series` with its `value_column`, or leave it out |
| Are there organisations? | `llo_map` in the deployment facts, or leave it out |
| What is the minimum denominator? | `defaults.min_denominator` in the indicators document |

Start by copying the registry closest to your data. Copy `visit_quality` for anything counted per beneficiary from ordinary Connect visit columns. Copy `kmc` for a per-baby programme with a weight series. The engine doesn't care what the entity is called, what the indicator IDs start with, or whether there's a series. Explanations use your entity's own noun.

### Step 2: convert the report

These steps are the same for any programme:

1. **Pipelines.** The report needs the pipeline named in `pipelines.entity`, with one row per visit and the fields your rules read. If you have a series, it also needs the pipelines named in `pipelines.extra_fields`. Check with `pipeline_preview` that every column comes back filled in.
2. **Registry.** If a registry for this indicator family already exists, bind to it (see [Managing registries](#managing-registries-across-programmes)). Otherwise create one with `semantic_registry_create` in the home it belongs to (`organization_id`, `program_id` or `opportunity_id`; one is required): `seed_from: kmc` or `seed_from: visit_quality` to start from an example, or supply your own documents. Validation runs on every save.
3. **Bind.** `workflow_update_definition` with `registry_source: {registry_id: N}`. Or create the report from a template with `registry_source` set, so it binds to that registry instead of seeding a copy of its own.
4. **Page.** The page fetches `/api/<id>/semantic/?scopes=opportunity,flw` (add `&series=<family>` if the registry has several) and grades the rows. The KMC Opportunity Report is a working example. The definitions popup reads `/api/<id>/indicator-definitions/`. For a registry-driven page with no code of your own, use the generic `indicator_programme_report` / `indicator_opp_report` templates (see [Shared Report Templates](shared-report-templates.md)).
5. **Saved runs.** For a weekly trend, set `snapshot_inputs` to `{builder: semantic_snapshot, series, scopes, case_index, credibility, …}`. `case_index.date_fields` names the fields that date a case; the default is KMC's `reg_date` and `first_visit_date`, so set it for other data. Copy the rest from the KMC Programme Report. Then [rebuild history](reports-with-claude.md#rebuild-the-trend-after-a-definition-change).
6. **Prove it.** Before switching anyone over, compare the new numbers with the old report on the same date, at every level, for every indicator. That's how KMC was converted, and the comparison found seven real defects, each invisible on its own. Keep the old report until it matches.

!!! note "Registries saved before the model existed"
    The live KMC records were saved before the model sections existed. For those registries, and only those, Labs
    supplies KMC's values. A new registry must declare its model. Nothing is quietly assumed to be KMC.

### Worked example: how KMC was converted

In order, from the project history:

1. **Wrote the definitions as data.** Every indicator was copied out of the page's JavaScript into the registry files, and the compiler was built alongside.
2. **Compared on a small fixture**, then on **live data at every level**. The first live comparison surfaced seven defects:
    - constants that had been guessed;
    - a hand-written Layer 1 that dropped form paths;
    - babies keyed by case alone;
    - duplicate cache rows;
    - the wrong anchor day for the growth window;
    - missing input gates;
    - the "as of" cut.

    After fixing them: 5,698 checks, no differences.
3. **Moved deployment facts out of page code into the registry** (`llo_map`, credibility, `app_asks`).
4. **Deleted the page's own indicator engine**, so there was only one copy.
5. **Made the registry a record** that can be edited without a deploy, bound the reports to it, and made saved runs use the same engine through a declared builder instead of custom code.

---

## Managing registries across programmes

### What's in place today

The live KMC reports (Programme Report, Opportunity Report, Worker Review) all read one shared record: **"KMC indicators (live, Dimagi-KMC)"**. Its `deployment` document covers 24 opportunities across six organisations. That's the right structure. The recommendations below keep it that way as more opportunities, programmes and reports are added.

Some facts about registry records that shape the recommendations:

- **A record belongs to one home: an organisation, a programme or an opportunity.** Only someone working from that home can edit it. A *shared* record can be read and bound from anywhere by anyone signed in.
- **There is no version history.** An edit overwrites the record; the version number only counts edits. Nothing copies a live record back to the repository.
- **The repository's registry files are only a starting point.** New records are seeded from them, and an administrator can refresh a record from them. A report that isn't bound to a record reads the files directly.
- **Creating a report from a KMC template seeds a new, separate registry** unless you pass `registry_source`. This is the easiest way to end up with drifting copies.

### Recommendations

**1. One registry per indicator family, bound by every report that uses it.**
All KMC reports, for every programme and opportunity (live reports, benchmark reports, synthetic copies), should bind the one KMC record. Create a second record only when the *definitions* genuinely differ, for example a funder who defines mortality differently. Name it for that difference, not for the programme. Differences in which opportunities exist, or in which apps ask what, belong in `deployment`, not in a new registry.

**2. Always pass `registry_source` when creating a report.**
With `workflow_create_from_template`, pass `registry_source: {registry_id: <the family's record>}`. For "the same report somewhere else", use a **linked** clone, which keeps the binding. Afterwards, check that `workflow_get` shows `registry.source: record` with the expected ID. Periodically list registries and remove seeded copies that nothing binds to.

**3. Put the record's home where the definition owners are.**
Only people working from the home scope can edit, and anyone with access there can. So choose the home deliberately: the organisation or programme whose M&E team owns the definitions. The `deployment` document includes judgements about which organisations record deaths credibly. Share the record publicly only if it's genuinely fine for any Labs user to read those judgements. Otherwise keep it shared within the owning organisation.

**4. Make "add the opportunity to the registry" part of onboarding.**
Adding an opportunity to a KMC programme needs two entries in `deployment`:

- `llo_map` (opportunity → organisation). Without it, the opportunity's babies have no organisation: they're missing from LLO views and treated as not credible for mortality.
- `app_asks` (which questions its app asks). Without it, the input checks fail *open*: an indicator shows 0% where it should say n/a.

Neither mistake produces an error. Put both on the opportunity launch checklist, and check the new opportunity's column on the Opportunity Report before telling anyone it's live.

**5. Keep a history, because the record doesn't.**
Pick one of these and stick to it:

- *Repository first (recommended once definitions are settled):* change `connect_labs/semantic/registry/kmc/*.yml` in a pull request, review it, then refresh the live record from the files. Git gives you history, review and blame.
- *Record first (fine while iterating):* edit the live record through Claude, then copy the change into the repository files within the same week so the files don't drift.

Either way, **note every definition change** (what, why, who, which version number) where the programme team will see it, for example the programme's shared tracker.

**6. Decide when history is restated.**
After a definition change, the weekly trend mixes old and new definitions until you rebuild it. While definitions are still being settled, rebuild after each change. Once figures have gone to a funder, freeze: don't rebuild past reported periods. Say which periods were rebuilt, and why, in the change note.

**7. Test a change before it goes live.**
Save the candidate as a separate (unshared) registry and evaluate it against real data with the semantic endpoint's `registry_id=` option, or ask Claude to recalculate one past week with it. Compare with the current figures. Only then apply it to the shared record.

### Moving pre-existing reports onto the shared registry

For KMC reports created before the shared record existed, or created from a template without `registry_source`:

1. **Inventory.** For each KMC report, `workflow_get` and note its `registry` (record ID, or file if it isn't bound).
2. **Compare before switching.** For a report on a different record, check the difference between that record and the shared one: definitions *and* `deployment`. If the definitions differ on purpose, keep the record and document why. If they differ by accident, the shared record wins.
3. **Merge deployment facts.** Add any opportunities the report covers to the shared record's `llo_map` and `app_asks`.
4. **Rebind** with `workflow_update_definition` → `registry_source: {registry_id: <shared>}`, then compare a week's numbers against the report's last saved run (`workflow_preview_as_of`).
5. **Decide about history** (recommendation 6): rebuild, or leave past runs as they were published.
6. **Delete the orphaned copy** once nothing binds to it, so nobody edits the wrong one later.

---

## See also

- [Reports with Claude](reports-with-claude.md): the task-by-task guide to changing reports
- [Workflow Engine](workflow-engine.md): what each report shows
- [Benchmarks](benchmarks.md): anonymous peer comparisons computed from these definitions
- [Shared Report Templates](shared-report-templates.md): many per-opportunity reports sharing one page, one set of pipelines and one registry
- [Cross-Programme Reports](cross-program-rollups.md): one report over opportunities in different Connect programmes
- [Weekly Trends and Saved Runs](weekly-trends-and-snapshots.md): how saved runs make a trend, and rebuilding history
- `connect_labs/semantic/PARITY.md` in the repository: how parity with the old report was proven
