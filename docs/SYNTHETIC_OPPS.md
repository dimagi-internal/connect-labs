# Synthetic Opportunities — Operator Guide

Labs can serve fake `/export/opportunity/<id>/...` data for opportunities
registered as "synthetic". Use this for demos, grant prototyping, and
visualization iteration before real FLW data is collected.

## How it works (one paragraph)

Every call that would otherwise hit Connect's export API goes through
`get_export_client(opp_id, access_token)`. If the opp is registered in
`/labs/synthetic/`, the factory returns a `SyntheticExportClient` that reads
fixture JSON from the opp's Google Drive folder. `LabsRecord` reads and writes
(audit reviews, workflow definitions, runs, tasks, flags) for a **labs-only** opp
(id ≥ 10,000, `labs_only=True`) never reach prod: `LabsRecordAPIClient` hands them
to `labs/synthetic/local_records_backend.py`, which stores them in the labs
database with no HTTP and no permission check. Every opp the generator makes is
labs-only. The exception is a synthetic registration on a **real** opp id (below
10,000): its exports come from Drive, but its `LabsRecord` writes still go to prod.

## One-time setup

1. Obtain the `LABS_SYNTHETIC_GDRIVE_SA_KEY` env var value (service account JSON
   from 1Password item `connect-labs GCP service account key (connect-labs-sa)`).
   Confirm it is set in the target environment.
2. Obtain a Drive folder to host synthetic opps ("labs-synthetic parent") and
   share it with the service account email as **Editor**.
3. Set `LABS_SYNTHETIC_GDRIVE_PARENT_FOLDER_ID` env var to that folder's ID.

## Creating a synthetic opp

Synthetic data is never a real case: no real answer, id, name or date reaches it,
though a case's numeric series (weighings and the like) are a real case's, replayed
(see below). A synthetic opp is made in two steps: **profile** a
real opportunity into a saved statistical profile, then **generate** a synthetic
data set from that profile into a labs-only opp. Real rows are read only while
profiling, on the server; they never land in a folder a synthetic opp serves.

### Start here: one call

`synthetic_clone_opp(source_opportunity_ids=[...])` clones one or more real
opportunities in one background job. It profiles each one on the server and
generates a labs-only clone with case timelines (the default). The clones are
filed under a new program and made visible in your labs lists. It returns a
`task_id`; follow it with `synthetic_job_status(task_id)`, which says in plain
words where the job is ("Step 1 of 2: measuring the real opportunities") and
returns the new opportunity ids when it is done. You need access to each source
opportunity. The generic `job_status(job_id=<task_id>)` and `job_cancel` follow and
stop a synthetic job too, so one status tool covers every background job.

The new program keeps what it was built from as its **definition** (the program's
`synthetic` settings, in the labs DB), so it can be **regenerated** later: measured
afresh and rebuilt in place, every opportunity keeping its id. Pass `template="kmc"`
(a reviewed starting point in `labs/synthetic/cohorts/`) or `definition_yaml` to build
a program with more than a plain clone: curation, invented names, demo photo cases.

`synthetic_programme_regenerate(program_id)` regenerates a program from its definition,
as the caller; the *Regenerate* button on `/labs/synthetic/` is the same job. Anyone who
can use the program can follow a regeneration with `synthetic_job_status`. See
`docs/synthetic-kmc-clone-runbook.md` for where definitions, measurements and templates
live.

These two are the cloning tools on the safe MCP address (`/mcp/no_user_visit/`). The
step-by-step tools below stay on the full address.

### Transplant: same programme, new app, new place

**Asked to "simulate programme X in country Y", or to show a programme that already runs
in another app or another place? This is the path.** Do not hand-write a manifest, and do
not copy an existing clone: a clone keeps its source's app and its source's map. A
transplant MEASURES the real programme and generates NEW data into a different (mutated)
app, in named target places, at a declared size. The tool is the same one call,
`synthetic_clone_opp`, with a `transplant` block in `definition_yaml`; it runs on the
no-user-visit address (below, "Which token").

```yaml
program_name: Somalia CHC campaign (simulated)
org_name: Labs Synthetic
case_timelines: false            # required: a real case belongs to its own app and place
opportunity_ids: [2364, 2365]    # the real opportunities to MEASURE (you need access to each)
transplant:
  # The app the clones fill: an HQ app (read with your CommCare HQ login in labs) ...
  target_app: {domain: connect-ace-prod, app_id: 2426ff0cf1d4428cbab1a803845dbe03, version: 3}
  # ... or {opportunity_id: N} for a Connect opportunity's deliver app. If labs cannot read
  # the HQ app as you, pass its JSON (HQ's application API response) as target_app_json.
  field_map:                     # every change to a MEASURED question, declared with a reason
    - from: form.vaccines.old_slot          # a question the target app renamed
      to: form.vaccines.new_slot
      note: "why the target app changed it (cite the schedule or decision)"
    - from: form.referral_next_steps        # same question, options renamed or merged
      options: {refer_to_nutrition_centre: refer_to_otp}
      note: "the target programme's referral option for this"
    - from: form.vaccination_card_available # declared shares replace the measured ones
      weights: {"yes": 0.35, "no": 0.65}
      note: "a cited figure, or 'assumption'"
  authored:                      # a NEW question nobody measured: figures someone chose, cited
    form.new_question: {distribution: {distribution: categorical, values: {"a": 0.7, "b": 0.3}}, note: "source or 'assumption'"}
  undeclared_option_changes: error   # or trim: drop options the target app no longer offers
  person_names: {child: [form.child_name], sex: [form.child_gender]}
  clones:                        # one per partner, each in its own places
    - name: IDIL — Buur Hakaba + Diinsoor      # "(simulated)" is added to every name
      source_opportunity_id: 2364              # whose measurements (default: the first id)
      person_names_locale: so
      areas:
        - admin_area: {country: SOM, level: 2, name: Buur Hakaba}   # or a solicitation_area_search row
        - admin_area: {country: SOM, level: 2, name: Diinsoor}
      size: {beneficiaries: 5000, workers: 84, start_date: 2027-01-10, days: 7, max_visits_per_worker_day: 10}
    - name: SAMA — Baydhaba
      areas:
        - targeting: {org: <org slug>, programme: chc}   # that submission's "works here" areas
      size: {beneficiaries: 5000, workers: 84, start_date: 2027-01-10, days: 7, max_visits_per_worker_day: 10}
    - name: JVDC — Kahda + Daynile
      areas:
        - microplan: {program_id: 10264, plan_id: 7}    # one area per worker group (else per work area)
        - {name: Daynile, geometry: {type: Polygon, coordinates: [...]}}
```

What happens to each measured question, matched to the target app by path:

| Measured question | In the clone | Counted as |
|---|---|---|
| Same path, same options | the measured distribution | measured |
| Options the target app dropped, undeclared | refused (lists them), or trimmed with `trim` | measured (options trimmed) |
| In `field_map` with `options` / a new path | measured shares, options and path renamed | measured, remapped |
| In `field_map` with `weights` | the declared shares | re-weighted by declaration |
| Not in the target app | dropped | dropped |
| New in the target app, in `authored` | the authored distribution | authored |
| New in the target app, not authored | **left blank**, never invented | left blank |

The places and the size are choices, not measurements: each worker is assigned to one
area (declared `workers` per area, else an even spread) and keeps its households inside
it; the visits per worker-week follow from `beneficiaries`, `workers` and `days`; no
worker makes more than `max_visits_per_worker_day` visits in a day (a visit over the cap
moves to the nearest day with room). A size the cap cannot carry is refused, naming the
workers it needs. Worker personas, timing and answer distributions stay measured;
case timelines, demo photo cases, seeded anomalies and the source's GPS are not carried.
`size.days` is whole weeks.

With a microplan whose work areas are grouped, each group is one worker's area and that
worker walks its work areas one by one, nearest next, seeing as many children in each as
the plan expects (`plan_walk.py`). A worker who runs out of visits leaves the last areas
short, so coverage against the plan varies by area; the record's `plan_walk` counts the
areas reached in full, in part and not at all. The programme's settings keep that count per
clone, and `coverage_inside_areas` is measured against the plan's own work areas (expect 1.0).

Every target reference is read **when you queue the job, as you**: the HQ app with your
CommCare HQ login in labs, a Connect opportunity's app with your Connect login, a
targeting submission and a microplan through their own access checks. The job works only
from what was read.

**Provenance on every clone.** Each clone's name carries "(simulated)"; its opportunity
description says, in one line, what was measured from which real opportunity and when,
which app and places it was changed to, and how many fields were measured, remapped,
re-weighted, authored or left blank. The whole record (every path by category, each
area's source and workers, the day load, a coverage check of every visit's GPS against
its worker's area, and a fidelity summary of the measured fields) is written beside the
fixtures as `transplant_provenance.json`, and a summary per clone is kept on the
programme's `synthetic` settings (`last_generation.transplant`; `labs_config_get`) and in
the job's result (`synthetic_job_status`). So a deck can say "answer distributions
measured from N real Nigerian CHC opportunities; app and places changed", and point at
the record. `synthetic_programme_regenerate` re-measures and rebuilds every clone in place.

Not modelled yet, said so: the day plan does not follow a microplan's order of work areas
(workers are spread over them); each visit fills every measured question of the app's
forms together, as a profiled clone always has (not one visit per form); GPS altitude and
accuracy are the generator's defaults.

**The target form's own rules hold in every visit** (`labs/synthetic/form_logic.py`). Answers
are drawn one by one, so after the draw each visit is run through the form's conditions and
calculations: an answer the form would not have asked for is removed, a required one it would
have asked for is drawn, a computed value is computed, and a child's age in months, date of
birth and age in days agree. What cannot be run without the real phone (another case, GPS
distance, photo links) stays as drawn and is named under `form_logic` in the report.

#### Campaign steps: ordinary trouble, training, a second pass, stock-outs, pay

One round of visits is not a whole campaign. A clone may declare `steps`, each optional
(`labs/synthetic/campaign_steps.py`):

```yaml
      steps:
        field_events:             # what goes wrong in the first round, and what the supervisor does
          rain: [2027-01-08]      # nobody goes out; that day's visits, and those after it, move later
          sick: [{worker: flw_003, from: 2027-01-09, to: 2027-01-11, covered_by: flw_005, cover_visits_per_day: 4}]
          late_sync: [{worker: flw_002, from: 2027-01-07, to: 2027-01-08, synced: 2027-01-10}]
          corner_cutter: [{worker: flw_004, from: 2027-01-07, share: 0.6, found_on: 2027-01-10, back_on: 2027-01-12}]
          last_day: 2027-01-15    # the round stops here: visits pushed past it are not made
          note: assumption
        training:                 # every worker finishes these and passes before the first visit
          modules: [{name: Danger signs, minutes: 40}, {name: Giving the treatment, minutes: 60}]
          passing_score: 80
          first_try_pass_share: 0.85
          ends_days_before: 3
          days: 2
          note: assumption        # where the figures come from: a source, or "assumption"
        second_pass:              # back to the work areas that are short of the plan
          {start_date: 2027-01-20, days: 3, max_visits_per_worker_day: 10, found_share: 0.8, note: assumption}
        stock_outs: {}            # a worker with none left stops until the next handout
        payments: {amount_per_visit: "1.50", currency: USD, pay_dates: [2027-01-20, 2027-02-01], confirmed_share: 0.95, note: assumption}
```

To add, change or remove them on an opportunity that is **already generated**, without
measuring anything again: `synthetic_campaign_steps(opportunity_id, steps, dry_run=True)`.
Each call replaces what the last one did, the same steps always give the same visits, and
`{}` puts the visits back as generated. The steps are saved on the programme's definition,
so a regeneration applies them again. Training and pay are read on
`/labs/workers/training-and-pay/?program_id=N` (or `?opportunity_id=N`).

- `field_events` come first, so the other steps follow from them. A rained-off or sick day's
  visits are made on that worker's next day of work (never on a weekday nobody works), and
  their later days move with it. `late_sync` changes when a visit arrived, not when it was made.
- A `corner_cutter`'s made-up visits share one spot and arrive minutes apart. Each carries
  Connect's own `location` flag, is rejected on `found_on`, is not paid, and does not count as
  a child reached, so a second pass goes back for them. Without `back_on` the worker makes no more visits.
- Moved or handed-over visits keep their ids, so stock already read from them keeps its old day
  and worker: the reply says `stock_to_read_again` when it does.
- To try steps without touching an opportunity, copy it with
  `synthetic_clone_to_labs_only(..., own_data=true)`. A plain clone shares the source's files,
  and steps are refused while two opportunities do.
- `second_pass` needs a microplan area: "short" means fewer children seen in a work area
  than the plan expects. Each worker returns only to the groups they worked in. Its visits
  copy the answers of a visit the same worker made, moved to the new day, for a new child,
  with no photos. It must start after the first round ends.
- A stock-out in the first round comes before the second pass, so workers also go back for the
  children it cost.
- `stock_outs` reads the supply chain: the handouts to each worker, and the dispensing rule
  for what one visit uses. It is skipped on a first build, which has no stock yet; apply it
  in place once stock has been handed out. It takes the removed visits' use back out of the
  stock ledger. If you restore those visits later, their use is NOT booked again (the visit
  reader lists them as `reinstated_after_reversal`), so settle the handouts before applying it.
- `payments` pays approved visits at one declared rate, and not those over the payment limit,
  as in Connect. A clone has no payment unit.

The code: `labs/synthetic/transplant.py` (the mapping, pure), `transplant_resolve.py` (the
reads, as the person), `transplant_build.py` (the job's step 2).

#### Sources an agent cannot read: the person starts it, on the page

An agent (ACE, a fleet agent) usually cannot read the real opportunities it is asked to
measure. **Never ask the person for a labs token to run the clone.** Instead:

1. Save the definition on a labs-only programme without running it:
   `synthetic_programme_definition_set(program_id, definition_yaml, target_app_json?)`.
   It validates the definition and, for a transplant, keeps a copy of the target app
   (`target_app_json`) so the run does not depend on the person's HQ access.
2. Send the person ONE link, `/labs/synthetic/`, and say which programme's **Regenerate**
   button to press and what it generates. The button runs under their signed-in session
   (`regenerate_programme_from_page`, sources authorized from the session's org data,
   connect-labs#3481); the job keeps running after they leave the page.

(A first build from a repo template, `cohorts/<name>.yaml`, is the clone page
`/labs/synthetic/clone/`, `clone_opp_from_page`, also as the person.) A temporary
token is for reads only, never for starting a clone.

#### Which token

Profiling reads the real opportunities' visits **on the server, with your Connect login
in labs**: what labs checks is that you can access each source opportunity, not the
level of the MCP token you called with. The profile is aggregate statistics, nothing
generated is real, and the clone job's response carries ids, counts and the provenance
summary. So **the no-user-visit token (or the `/mcp/no_user_visit/` address) is enough**
for the whole transplant: `synthetic_clone_opp`, `synthetic_programme_regenerate`,
`synthetic_job_status` and `synthetic_fidelity_vs_source` are on it
(`mcp/token_scopes.py`, `SYNTHETIC_TOOLS`), and the generated clones are then readable on
it too (`GENERATED_ONLY_TOOLS`). Do not ask for a full-access token to profile or to read
an app's structure (`get_opportunity_apps` is on the no-user-visit address).

The step-by-step tools (`synthetic_profile_opp`, `synthetic_clone_profile`,
`synthetic_generate_*`, `synthetic_fidelity_report`) stay full-access on purpose: they
take server paths and Drive folders a caller names (`synthetic_fidelity_report` reads a
bundle at any path), which the one-call flow never exposes. Decided 2026-12-21: no
widening; the one-call flow covers everything they do for a transplant.

### Where the work runs, and limits

**All synthetic work runs on the background worker, never in the web request.** That
covers profiling, generation, cloning and fidelity scoring. A generation tool called
over MCP still returns its result as before: it queues a job and waits for it, up to
8 minutes. Pass `wait=false` to get a `task_id` at once.

**Limits:**
- On labs each job runs on a Fargate task of its own (`labs/synthetic/ecs_runner.py`,
  on the shared standalone runner `labs/ecs_tasks.py` that long-running MCP tools with
  `job_runner="standalone"` also use), which a deploy does not stop; at most `SYNTHETIC_ECS_MAX_TASKS` (6) run at once and
  the rest wait on the queue. Off ECS (locally), at most `SYNTHETIC_JOB_SLOTS` (2) run
  on the worker at once.
- Every job gets the same machine, 8 vCPU / 32 GB (`SYNTHETIC_ECS_CPU` /
  `SYNTHETIC_ECS_MEMORY`), whatever its size: a smaller one for a small job saved cents
  and risked running out of memory. It is billed per second (about $0.47 an hour) and
  stops when the job ends.
- A job stops after `SYNTHETIC_ECS_MAX_RUNTIME_SECONDS` (6 hours) and is marked failed.
  Every ten minutes the `reap-synthetic-job-tasks` beat stops any machine that outlives
  that limit, and marks failed any job whose machine stopped without recording a result
  (out of memory, an image that would not pull, stopped by hand). Both raise an alarm
  (`labs-jj-synthetic-job-overran`, `labs-jj-synthetic-job-machine-died`).
- There is no per-person cap on how many jobs or opportunities someone profiles.
- An identical request returns the job already running.

### The flow, step by step: profile on the server, then generate

Both steps are `connect_labs` MCP tools, so they run inside labs with your own
Connect access.

1. **Profile.** `synthetic_profile_opp(source_opportunity_id, out_dir="gdrive:")`
   (or `synthetic_profile_opps_bulk` / `synthetic_clone_profile` for several opps)
   queues a job that reads the opportunity's exports with your token and writes a
   profile bundle (`manifest.yaml`, the app structure and the scrubbed opportunity
   detail) to Drive. It returns a `task_id`; poll `synthetic_profile_status(task_id)`
   until it reports the `bundle_dir`. Only you can poll your own job. Profiling a
   large opportunity takes several minutes.
2. **Generate.** `synthetic_generate_opp(bundle_dir, program_id)` (or
   `synthetic_generate_opps_bulk` / `synthetic_clone_generate`) generates the
   fixtures from the profile, uploads them to a new
   `opp-<id>-<timestamp>-generated` folder, and registers a labs-only opp that you
   own. It makes no production calls.

What a profile holds: per-field distributions (including the real minimum,
maximum and spread, which is expected), FLW personas, timing, and, with
`case_timelines=true`, a pool of **modelled cases** so a clone follows cases over
time the way the source does. Every worker keeps its number of cases and their
lengths. Every case is drawn from models fitted to the real cases: its numbers
(weighings, birth weight, ages, counters), its visit days, and its answers
(outcomes, danger signs, referrals), each conditioned on the case's own growth, so a
slow grower dies as often as in the source. What reports read off the numbers is
modelled too: each worker's rounding (to every unit the source rounds to), data-entry
slips, copies a form saves under a second name, a first reading copied from a
registration value, which visits record a field (whole patterns at least 5 cases
share), and a scale's heavy-tailed error. Outcomes follow the growth series that best
separates how the source's cases end, and a case ends on one whole combination of
outcome answers that at least 5 real cases share. What the pool never holds:

- A real case: the real cases are used only to fit the models, at profile time.
- A real case's numbers. A baby's weighings single it out to anyone holding the real
  data. For one day (2026-10-15) each case's numbers were a real case's; profiles
  saved then carry no `numbers: modelled` mark, so data generated from one never
  counts as generated. Re-profile them.
- A number that names someone: a numeric field named like an identifier (phone, id,
  gps...) or whose values are mostly long digit runs is not profiled at all.
- A categorical answer seen in fewer than 5 cases is never modelled, nor is a field
  recorded in fewer than 5 cases.
- Start dates are smoothed, and a sampled case that lands on a real one is redrawn.

The code is `labs/synthetic/generator/fixtures/case_model.py`. `mirror=true` is the
old name for the same switch. Profiles saved before 2026-10 in mirror mode held each
real case lightly perturbed; data generated from one never counts as generated, so
re-profile them. A select whose answers
are free text or identifiers (more than 50 distinct values, or values shaped like
ids) is treated as free text and none of its values are copied.

`synthetic_generate_from_manifest` generates from a manifest you write by hand, for
an opp that has no real source at all.

### Old dump folders

Labs used to offer a "Dump real data from Connect" button that copied an
opportunity's raw exports (form answers, GPS, worker identities) to Drive as a
profiling input. It was removed in #3122: profiling runs on the server
(`synthetic_profile_opp`) and keeps only aggregates, so nothing copies real rows
out of the boundary any more.

Folders it made (`opp-<id>-<timestamp>`, no `-generated` suffix) may still exist.
They hold real data: never point a synthetic opp at one, never share one, and
delete them when found. An opp that points at one (or at any folder you name
yourself, through `/labs/synthetic/`, `synthetic_register`,
`synthetic_create_labs_only` or `synthetic_repoint_by_source`) is **never
"generated"**, whatever its label says. `manage.py synthetic_profile_dump` can
still profile an existing one.

### Provenance: which opps hold generated data

"Labs-only" and "synthetic" say where data is served from, not whether it is real.
`SyntheticOpportunity.generated_folder_id` records the folder the generator wrote
for an opp, and an opp counts as generated only while it is labs-only, enabled
and still serving that exact folder (`labs/synthetic/provenance.py`). Only
generation code sets it: the generate tools, the env ensurer and the demo seeders.
Pointing an opp at any other folder un-marks it automatically, and a clone
(`synthetic_clone_to_labs_only`) is generated only when its source is.

Opps generated before provenance existed, or generated on a laptop
(`synthetic_generate_opps --no-register`) and then repointed, are unmarked. Run
`python manage.py synthetic_mark_generated` to list them and `--apply` to mark
those whose Drive folder has the generator's `-generated` name.

### The organisation a labs-only opp belongs to

A labs-only opp is filed under a `LabsOrg` registry row (`SyntheticOpportunity.labs_org`)
on its first save, and that row's slug is the organisation's key in the org picker,
Settings (`/labs/settings/organization/<key>/`) and page addresses
(`/labs/p/org/<key>/`). `org_name` is only the label it started from: renaming it does
not move the opp. Filing follows `labs/synthetic/org_tree.assign_labs_org`: the
programme's organisation if the opp shares a `program_id` with one already filed;
else the one its creator already used for that organisation name; else a new one,
administered by its creator (`marketplace.OrgMembership`). Two people who both call
their organisation "Labs Synthetic" get two organisations.

Its administrators and Dimagi staff change its Settings layer; seeing one of its opps
does not. Organisations that existed before this (the `labs-synthetic-<name>` buckets)
kept their keys (migration `synthetic/0010`); a bucket one person made is theirs, one
several people filled has no administrator until staff add one.

What makes a row a labs-only organisation is `LabsOrg.labs_only`, set only by this
filing and by the migrations -- not the `labs-synthetic-` prefix and not the org tree.
The prefix is reserved: `org_upsert` refuses it, self-registration steers clear of it,
and a Connect organisation that calls itself "Labs Synthetic ..." holds nothing by it.
Only Dimagi staff (the Django staff bit) change or merge a labs-only row, and only an
admin membership granted *for* the organisation counts (`OrgMembership.granted_for_org_id`);
one a merge carried across does not. An opp with no organisation gets a key of its own
(`labs-synthetic-unfiled-<opp id>`), never its name's.

After a deploy that runs these migrations:

    python manage.py labs_only_orgs_backfill   # files opps the old code made mid-deploy; idempotent
    python manage.py labs_only_orgs_report     # read-only: each labs-only org, its admins, opps, domains

### Human names: workers and cases

A generated opp reads like a real one when its workers and cases have names.
Both come from the manifest given to `synthetic_generate_from_manifest`:

```yaml
flw_personas:
  - id: cbf_a07                 # the Connect username: identity, never shown when a name exists
    display_name: Amina Okafor  # served as user_data.json `name`
    archetype: steady
    # ...
beneficiary_cohorts:
  - id: main
    size: 40
    entity_names: [Grace Mwangi, Joseph Otieno, ...]   # each visit's `entity_name`
    # ...
```

- `display_name` lands in the opp's `user_data` export as `name`. The indicator
  reports and the audit views resolve worker names from that export
  (`fetch_flw_names`), so the worker tables show "Amina Okafor", not `cbf_a07`.
- `entity_names` names entity N with the Nth name (past the end the list repeats
  with a " (2)" suffix). It is written to every visit's `entity_name`, the field
  Connect itself carries a case's name in. Without it a case is "Beneficiary N".
  For one name per case across visits, use a `longitudinal` cohort or a
  `form_flow` (below): an i.i.d. cohort mints a new entity per visit.
- A report shows the case name once its registry says so:
  `display: {entity: {label_field: entity_name}}`
  (`user_docs/semantic-layer.md`, "How a report reads it").

### One visit per form: `form_flow`

Without it, a de-novo manifest makes a stream of visits that each fill every
question of every form in the app, all filed under the opportunity's first
deliver unit, each with a new `entity_id`. A multi-form app cannot be shown that
way (#2620). Add a `form_flow` and each of the cohort's `size` beneficiaries is
registered once and keeps one `entity_id`. Every later form it gets is its own
visit, carrying that form's `form.@name`, `form.@xmlns` and `xmlns`, and that
form's questions only:

```yaml
form_flow:
  registration_weeks: 4            # registrations fall in the first 4 weeks (default: whole timeline)
  forms:
    - name: Household Registration # the form's name in the app; `xmlns:` picks it out instead
      role: registration           # opens a beneficiary, once each
    - name: Adult Enrolment
      deliver_unit: adult_enrolled # paid: id, slug or name, or {id, slug, name}
      delay_days: {min: 0, max: 3} # after the forms it follows (default 7-21)
    - name: ID Confirmation
      after: [Adult Enrolment]     # default for a follow-up: the registration form
      deliver_unit: 7318
      when: {form.has_id: "yes"}   # only beneficiaries whose answers so far say so
      share: 0.9                   # ...and only this share of them (default 1)
    - name: Follow-up Contact      # no deliver_unit: unpaid
      after: [ID Confirmation]
      count: 2                     # visits per beneficiary, interval_days apart (default 7-14)
      answers:
        - path: form.phone_obtained
          value: handed_over_today
          share: 0.65              # of eligible beneficiaries, drawn once each
          when: {form.has_working_phone: "no"}
          at_most_once: true       # the default
          otherwise: not_yet       # the answer everywhere it does not fire
    - name: Phone Stock Count
      role: survey                 # about no beneficiary: per_week per worker
      per_week: 1
```

- A form's questions come from the app structure. A form also records its
  `fields:` (paths) and its own `field_distributions:`; with no app structure
  (a labs-only opp), those are all it records. The cohort's
  `field_distributions` fill a form only at that form's paths.
- A paid form's visit carries `deliver_unit_id` and the Connect `<deliver>`
  block (`@id` = the unit's slug, `name`, `entity_id`, `entity_name`) where the
  app puts it. A slug or name is looked up in the opportunity's
  `deliver_units`, and a paid form whose unit is not there is refused. Give
  `{id: ...}` when the opportunity detail lists no units: Connect's export
  does not include them.
- An unpaid form's visit carries no deliver unit and makes no completed work.
  Real Connect makes no visit at all for a form without a `<deliver>` block,
  so leave out of `forms` any unpaid form that a report should not see.
- `when` and an answer's `when` read the beneficiary's latest answer at each
  path from its visits so far (and from this visit's own answers, for an
  answer). Where an answer does not fire and has no `otherwise`, the field
  keeps its own draw, or is left blank if that draw is `value`.
- Workers work the days the timeline's cadence gives them. The volume comes from
  `size` and the forms, not from `visit_cadence_per_week_per_flw`. A visit
  the timeline ends before is not made.
- `form_flow` cannot be combined with a `mirror`/`modelled` pool (a replay
  already carries each real visit's form). A `synthetic` longitudinal
  trajectory threads through the forms that record its fields.

## Updating fixtures

Edit the JSON files in Drive, then either:

- click **"Reload fixtures"** on that opp's row in `/labs/synthetic/`, or
- call the **`synthetic_reload_fixtures(opportunity_id)`** MCP tool.

Either one clears everything derived from the fixtures. Re-registering the opp
(`synthetic_register`, `synthetic_repoint_by_source`) and regenerating
(`synthetic_generate_from_manifest`) do this for you.

### Why a reload is needed at all

Four independently-keyed caches sit between the Drive folder and a rendered
dashboard, and **none of them is keyed on fixture content** — so replacing file
bytes at a stable folder id is invisible to all of them:

| Cache | Key |
| --- | --- |
| Registry — is this opp synthetic, which folder | `opportunity_id` |
| FixtureStore — parsed fixture JSON | `(opp_id, folder_id, endpoint_key)` |
| RawVisitCache | `(opportunity_id, pipeline_id)` |
| Computed visit / FLW / entity rows | `(opportunity_id, config_hash, …)` |

Two consequences worth knowing before you go hunting:

- **Minting a fresh pipeline does not escape the computed caches.** They key on
  `config_hash`, so two pipelines with identical schemas share rows — a new
  pipeline reads the old one's results.
- **`pipeline_preview` reporting `"from_cache": false` does not mean a dashboard
  will show fresh data.** It reads a different layer.

Before this was wired up, the only reliable way to make a regeneration visible
was an undocumented three-part incantation — new folder id *and* new pipeline
*and* changed schema content — and every intermediate state rendered cleanly
while serving superseded numbers (#1034). A confident, wrong dashboard is the
failure mode this section exists to prevent.

## Limitations

- Images: generated visits carry `synth-<corpus>-…` blob ids, which
  `labs/synthetic/image_server.py` serves from a stock-image Drive folder (check it
  with `synthetic_image_server_status`). Any other image id on a synthetic opp is
  fetched from prod and will usually 404.
- Pagination, `last_id` cursors, and `?images=true`-style filters are ignored —
  fixtures are returned whole in one page.
- A synthetic registration on a real opp id (below 10,000) does not intercept
  writes: a review on it lands in prod. Use a labs-only opp for anything you will
  write to.
