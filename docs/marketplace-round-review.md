# Marketplace rounds: intake, criteria and review

How an EOI/RFP round's submissions get into labs, how its evaluation criteria
are versioned, and how people and AI review the submissions. Current state as of
2026-10-19; every claim cites the file it comes from. Ownership and access in
general (who may read a call, a response, a review) is
`docs/superpowers/specs/2026-10-15-solicitations-owned-by-organisations-design.md`
and, authoritatively, `connect_labs/solicitations/access.py`.

## Data model

All in `connect_labs/solicitations/local_models.py`, in the labs database (not
prod LabsRecords).

**`Solicitation`**: one round or call. Note that it represents one *form*, not
one announcement: an announcement that ran two forms is two rows.
- `source` tells three kinds apart. `directory` is a marketplace EOI round
  imported from the LLO Directory sheet. `labs` is a call created in labs (web
  form, MCP, agents). `labs_record` is reserved for calls carried over from prod
  LabsRecords, and none were. `Solicitation.objects.directory_rounds()` /
  `.calls()` split them. The marketplace pages read directory rounds only.
- `owner_org` (a `LabsOrg`). `marketplace.eoi.upsert_rounds` sets Dimagi
  as the owner of every directory round, which is what lets Dimagi's members
  read and review its responses.
- Criteria: `evaluation_criteria` (the current list, each
  `{id, name, weight, scoring_guide, rationale}`, weights are percentages),
  `rubric_version` (`v1`, `v2`, ...), and `criteria_basis` (how the criteria were
  arrived at and what was dropped). A round's Google Form went out without
  criteria, so they are written after its submissions are read.
- `summary_url`: the round's written summary (usually a shortlist Google Doc).
  The round links to it and does not copy it.
- Google Forms intake (directory rounds): `form_url`, `response_spreadsheet_id`,
  `response_tab` (default `Form Responses 1`), `column_map`, `sa_access_state`
  (`unknown` / `ok` / `denied` / `missing`) with `sa_access_checked_at`, and
  `last_ingested_at` (`was_ingested` is "responses were ever read").
  `past_calls.py` never hands a page the form address, sheet, tab or column map.

**`SolicitationResponse`**: one submission. `responses` holds the whole row
verbatim, keyed by question id (from the sheet header, via
`marketplace/responses.build_questions`). `llo_entity` is a real FK to the
matched `LabsOrg`, with `match_state` (`unmatched`, `email`, `name`, `human`,
`separated`, `not_an_llo`) and `match_basis`. `source_row` and `source_url` point back at the
sheet row. The pair (`solicitation`, `source_row`) is unique, so a re-import
updates the same row and does not duplicate it.

**`RubricVersion`** (PR #2606): one row per criteria version of a round,
current version included: `version`, `criteria`, `basis`, `created_by`,
`created_at`, unique per (`solicitation`, `version`). The round itself carries
only the current criteria.

**`SolicitationReview`**: one reviewer's scoring of one response.
- `kind`: `ai` or `human`. At most one *standing* review per
  (`response`, `reviewer`, `kind`), so an AI pass run under a person's account
  never replaces that person's own review.
- `based_on` + `stance`: a person can start from another review and record
  `agrees`, `amended` (copied and edited), `adds` (stores only the additions,
  read as the original plus them) or `disagrees`. The source review is never
  changed.
- `criteria_scores` (criterion id → 1–10), `criteria_notes` (criterion id →
  reason), `strengths`, `concerns`, `ask_next`.
- `outcome`, a key from `solicitations/vocabulary.py` `OUTCOMES`: `pick`
  (Recommended), `backup` (Recommended backup), `waitlist`, `pass` (Not
  recommended). The shortlist is `pick` and `backup`. Labs-run calls also keep
  `recommendation` and the award flow; a directory round is decided outside labs.
- `flags`: keys from `vocabulary.FLAGS` (`unsupported`, `inconsistent`,
  `templated`, `padded`, `incomplete`, `out-of-scope`, `capacity`, `cost`,
  `early-start`, `safety`). Legacy free-text flags are mapped by
  `LEGACY_FLAGS`, and unknown flags are refused.
- `claims`: the review's statements, each citing the response text it rests on
  (`solicitations/evidence.py`). Quotes are checked against the named answer
  when the review is saved, so an AI review cannot cite words the applicant did not write.
- `provenance`: model, skill, sources, and `rubric_version` (the criteria
  version the scores were given on, also exposed as the `rubric_version`
  property).
- `score`: 1–100, computed by `weighted_score(criteria_scores,
  evaluation_criteria)` whenever criteria scores exist (unscored criteria drop
  out with their weight); otherwise the score the reviewer gave.
- `superseded_at`: set when a re-score on newer criteria took its place. The
  default manager `objects` is `CurrentReviews` (standing reviews only, and
  related managers like `response.reviews` use it too). `all_versions` reads history.

## Google Forms intake (directory rounds only)

Code: `marketplace/directory.py` (parsing), `marketplace/eoi.py`
(upsert, access check, ingest), `marketplace/importer.py` (`run_import`, the one
implementation), `marketplace/management/commands/marketplace_import.py` (its terminal
face) and the `marketplace_import` tool in `mcp/tools/marketplace.py`.

- The master sheet is the LLO Directory (`directory.DIRECTORY_ID`). Its
  `EOI/RFP` tab (`directory.ROUNDS_TAB`) has one row per form.
- `marketplace_import --eoi` reads the directory (orgs, contacts, mapping), then
  `eoi.upsert_rounds` (create/update a `Solicitation` per row, never deletes),
  then `eoi.check_access` (a real read of every round's response sheet), then
  `eoi.ingest_round` for each readable round. `--check-access` alone runs the
  upsert and the access check without ingesting. Ingest re-derives the round's
  `questions` from the header, matches each submission to a `LabsOrg` (exact
  contact email, exact normalised name, an earlier round's matched email, or a
  human verdict from the `EOI Response Mapping` tab; `marketplace/matching.py`),
  and stamps `last_ingested_at`. It then reads each form's **public page** (the
  `Form Link`, as a respondent sees it; `marketplace/form_structure.py`) to give
  the questions their choices, grids, sections, help text and required flags.
  No form is shared with labs: the Forms API would need edit rights, which a
  read does not justify. A form whose page can't be read (closed, sign-in only,
  or a layout change) is named in the import output, and its questions stay
  text boxes. Answers are then stored in their question's terms
  (`solicitations/answers.py`): a checkboxes answer is its list of choices,
  split by matching the options because the sheet joins them with ", ". Every
  page that shows an answer (the response, the review form, an organisation's
  history) reads it through `answer_blocks`: choices with the picked ones
  ticked, a grid as one table, under the form's section headings.
- Each round's response sheet is a separate file and must be shared explicitly
  with `connect-labs-sa@connect-labs.iam.gserviceaccount.com` (`eoi._SA_EMAIL`).
  Viewer access is enough. An unreadable sheet is recorded as `denied` (or `missing`
  when no link is recorded), and the rounds list renders **"not ingested"** for
  any `sa_access_state` other than `ok` (`templates/marketplace/rounds.html`),
  never "no applicants".
- Write-back: labs writes only three columns on the `EOI/RFP` tab, and only
  when their headers are present: `Labs Access` (the verified state),
  `Labs Access Checked` (timestamp) and `Next Step` (derived by
  `eoi.next_step_for`). Rows are keyed on the parsed row number, and columns
  are found by header text, never by position.
- Schedule: Celery beat `pulse-partner-directory` at 04:20 daily
  (`config/settings/base.py`) runs `pulse.tasks.import_partner_directory`,
  which calls `marketplace_import` with `eoi=True`.
- On demand: the `marketplace_import` MCP tool (`eoi`, `dry_run`, `open_only`, `rounds`; never prunes). `open_only` / `rounds` re-read only those rounds' response sheets (the rounds tab, the directory tabs and the matching are always redone), which is what to use when running it often while a round is open; the daily beat does every round. It returns
  `organisations`, `contacts`, `attributions`, `skipped`, `findings`, and under `rounds`
  `per_round: [{slug, submissions, matched, unmatched}]`, `access_problems` and `totals`;
  `unmatched` is the number still awaiting a verdict, and `awaiting_verdict` lists them (`response_id`, `form`, `source_row`, `org_name`, `submitted_at`, `country`, `website`; no contact details, read those with `marketplace_round_responses` at that row). Contacts, dates, attributions and verdicts whose organisation name differs from the Organizations tab only by case, accents or spacing are joined anyway (the sheet is never rewritten) and listed under `names_aligned`, so the owner can tidy the spelling. Error codes also include `UNKNOWN_ROUND`. Errors carry a stable code:
  `DIRECTORY_UNREADABLE`, `DIRECTORY_EMPTY`, `IMPORT_IN_PROGRESS` (a lock; a dry run takes none)
  and `PERMISSION_DENIED`. A caller restricted to no-user-visit data does not get it.
- The service-account key comes from `LABS_SYNTHETIC_GDRIVE_SA_KEY`.

**Labs-sourced calls have no in-labs Forms importer.** `check_access` and
`ingest_round` iterate directory rounds only. A call created in labs that
collects answers on a Google Form gets them into labs through an external agent
calling the `create_response` MCP tool (as the call's manager, entered on the
firm's behalf).

### Runbook: adding a new EOI round

1. Add a row to the `EOI/RFP` tab. The parser requires these headers (matched
   by text, ignoring case, spacing and a bracketed note; `directory.ROUND_COLUMNS`):
   `Slug`, `Program / Initiative Name`, `Announcement Type`, `Status`,
   `Published Date`, `Application Deadline`, `Selection Decision Date`,
   `Program Start Date`, `Program End Date`, `Target Countries / Regions`,
   `Announcement Link`, `Form Link`, `Response Sheet Link`, `Response Tab`,
   `Column Map`, `Notes`, `Connect Programme`.
   - `Slug` is required and unique. A row with no slug, or a duplicate slug, is
     skipped and reported. A slug already used by a labs call is skipped as a
     collision.
   - `Announcement Type` starting `rfp` → RFP, otherwise EOI. `Status`
     starting `publish` → active, otherwise closed.
   - Dates accept `12 March 2026`, `March 12 2026`, `12 Mar 2026` or
     `2026-03-12`. Text like "Rolling" becomes no date.
   - `Response Sheet Link`: the response spreadsheet's URL, from which the ID is
     extracted. `Response Tab`: blank means `Form Responses 1`.
   - `Column Map`: optional JSON `{field: "exact header text"}` for the fields
     auto-detection gets wrong. The fields are `org_name`, `email`, `contact_name`,
     `country` and `website` (`responses.DETECTORS`). Invalid JSON falls back to
     auto-detection, with a warning.
   - `Connect Programme`: Connect's `delivery_type` for the round, canonicalised
     by `marketplace/programs.canonical`.
   - `Round` (optional column): one row is one *form*. Rows that put the same
     value in `Round` are the forms of ONE round, published at
     `/labs/marketplace/rounds/<Round>/` — e.g. an English and a French form
     for one call. Each row keeps its own `Slug`, `Form Link`, `Response Sheet
     Link`, `Response Tab` and `Column Map`; the round-level columns (`Status`,
     dates, `Connect Programme`, `Notes`) come from the group's first row, and
     a later row that disagrees is reported. The round's title is the rows'
     shared name prefix ("Community Health RFI 2026 — English" / "— French" →
     "Community Health RFI 2026", forms "English" and "French"). Each submission
     records its form (`SolicitationResponse.source_form`, the row's `Slug`),
     and a human verdict on the `EOI Response Mapping` tab names the form's
     `Slug` in its `Round Slug` column. Blank `Round` = the row is a round of
     its own under its `Slug`, as before. A `Round` value that is itself a form
     of another round is refused.
   - Grouping rows that were already imported as rounds of their own folds
     them in: their submissions move to the new round and the old rounds are
     deleted. A form-round that already has criteria, a summary or scored
     versions is not merged by machine — the import reports it and leaves it.
2. Share the response sheet with
   `connect-labs-sa@connect-labs.iam.gserviceaccount.com` (Viewer).
3. Wait for the 04:20 beat run, or run it now: call the `marketplace_import` MCP tool
   (Dimagi members and platform support; `eoi` defaults to true; it runs as a job and
   returns the per-round counts, or a `job_id` to poll with `job_status`). From a shell,
   `make manage CMD="marketplace_import --check-access"` verifies access and
   `make manage CMD="marketplace_import --eoi"` ingests. No GitHub dispatch is needed.
4. Read the result. In the command output, a readable round prints
   `<slug>: N submissions, M matched, K unmatched`. On the sheet, `Labs Access`
   should read `OK — readable` and `Next Step` should be empty. Each form's row gets
   its own verdict; the round ingests every readable form even while another is
   unreadable. Unmatched submissions
   wait for a person's verdict on the `EOI Response Mapping` tab (`/labs/marketplace/unmatched/`).
5. Set the criteria (below) before reviewing.

### One name, two organisations

Matching is by name and email, so two organisations with one name in two countries
can land on one record. Labs never splits them from an answer: the form asks where an
applicant works, not where it is based. Where a caller does know the home country (a
supplier's), a namesake known to be based elsewhere gets its own record,
"<name> (<country>)" (`identity._slot_for`).

Suspected cases are listed on `/labs/marketplace/unmatched/` and, a run later, on the
`Labs Findings` tab (`quality.same_name_two_countries`). To separate a pair, a Dimagi
member or platform support:

1. Calls `marketplace_org_separate` with `org_slug`, the other organisation's
   `response_ids`, its `country` and `why`. It is a dry run by default.
2. Reads what would move and the `check` list, then calls again with `dry_run: false`.
3. Works through `check`: usually a row for the new organisation on the Organizations
   tab, under the exact name it was given, and its contacts filed under that name.

The answers are marked `separated` (`marketplace/separate.py`), and later imports leave
them there unless the `EOI Response Mapping` tab says otherwise. `supply_chain_org_merge`
undoes it.

## Criteria versions

- `marketplace_round_criteria_set` → `SolicitationsDataAccess.set_round_criteria`
  (`solicitations/data_access.py`) replaces `evaluation_criteria` and
  `criteria_basis`, sets `rubric_version` to `v{max(current, every version ever
  recorded) + 1}` (a deleted version's number is never reused), and writes a
  `RubricVersion` row. Only someone who may read the round's responses may set
  it (`access.can_set_round_criteria`). Its optional `outcome_rules` (how scores
  become outcomes: slots, conditions, overrides) is kept on that version's
  `RubricVersion.outcome_rules`. Versions written before the field carry their
  rules at the end of the basis under an "Outcome rules:" line;
  `queries.outcome_rules_of(basis, outcome_rules)` reads either into
  `(basis, rules)`, so every version shows them in the same place.
- **AI Observations** (`marketplace_round_observations_set` →
  `set_round_observations`) are the assistant's notes on what stands out in one
  version's AI scores, usually against the version before it: each is a
  candidate revision. They live on the version's record (`observations`,
  `observations_compared_with`, `observations_by`, `observations_at`); writing
  again replaces them, empty text clears them. Same permission as the criteria.
- A review is linked to a version by `provenance.rubric_version`, which is
  stamped with the round's current version whenever criteria scores are saved
  and the caller did not name one.
- An AI re-score on new criteria **supersedes**: in `create_review`, an
  existing AI review by the same caller whose `rubric_version` differs from the
  incoming one gets `superseded_at` set, and a new review is created. A re-run
  on the same version replaces that review in place. Human reviews are never
  superseded this way.
- `archive_round_version` (`marketplace_round_version_archive`) restores an
  earlier version's criteria and its AI reviews (kept outside labs) as
  superseded history. It never targets the current version.
- `delete_round_version` (`marketplace_round_version_delete`) deletes an earlier
  version and every review scored on it (AI and people's, standing or
  superseded). It never deletes the current version.
- Version history and the comparison are computed live and never stored:
  `marketplace/queries.version_history` (versions with AI/person review counts),
  `queries.scores_at(round, version)`, and `queries.compare_at(round, earlier,
  later)` (whose recommendation moved, the mean shift, per-criterion weight,
  mean and shortlist gap).

## UI routes

- `/labs/marketplace/rounds/` lists the rounds, with "not ingested" shown where
  the sheet could not be read.
- `/labs/marketplace/rounds/<slug>/` is the round's **Overview** tab
  (`views.round_detail`). Its owner sees the responses. **Start reviewing**
  (**Next to check** once people have reviewed) opens the next response.
- `/labs/marketplace/rounds/<slug>/export/` (POST, `views.round_applications_export`,
  404 to anyone who cannot read the round's responses) is **Export to Excel** on
  "Who applied" (`applications_export.py`): the applicants on screen under the
  page's filters and search. One row per *submission*, so the ones the page folds
  into "submitted 3 times" are there, marked in the **Duplicate** column; every
  answer and contact detail; a sheet per follow-up form. Follow-ups linked to no
  applicant are in an unfiltered export only. Each export is in the audit trail.
- `/labs/marketplace/rounds/<slug>/review/<step>/` is the round's **Review** tab
  (`views.round_review`; 404 to anyone who cannot read the round's responses),
  one URL per step; a bare `/review/` redirects to the step with something
  still to do (`review_steps.default_step`). The steps, in order (see § The
  Review tab, below):
  - `criteria`: the shown version's criteria with their scoring guides and
    reasons, how they were chosen (the version's basis), its **Outcome rules**
    on their own, **Revise the criteria** (asks the assistant, with the person's
    words appended: `views.REVISE_ASK`), and every version, deletable with its
    reviews (`rounds/<slug>/versions/<v>/delete/`).
  - `ai-review`: every applicant against every criterion, read from the **AI's
    reviews alone** (`review_status(kind="ai")`). One line above the table: how
    many are scored on the shown version, the version picker, **Read the summary
    report** (the link set at `rounds/<slug>/summary/`, or by the run) and **Run the
    AI review** (asks the assistant: `views.AI_REVIEW_ASK`).
  - `ai-analysis`: also the AI's reviews alone. **AI Observations** on the
    shown version come first, with **Ask for AI Observations** (asks the
    assistant: `views.OBSERVE_ASK`; it proposes them for the person to confirm)
    and, on the current version, **Discuss and act on these** (`views.DISCUSS_ASK`):
    acting on the observations is a conversation in the panel that ends in a new
    criteria version to confirm, then a run on it. The page only shows what was saved.
    "What changed from version A to B" opens against the version before the shown one; `?compare=vM` picks
    another, `?compare=none` turns it off. Then **By criterion** (spread,
    shortlist mean, everyone else, shortlist lead), open.
  - `human-review`: how many applicants a person has checked, how people
    responded to the AI (agreed, added to it, copied and edited, disagreed;
    `queries.human_review_rows`), how often a person landed on the AI's outcome
    (**Same outcome as the AI**: of the people's reviews with an outcome, how
    many match the AI review they started from, else the applicant's AI review;
    an "agrees" or "adds" review without its own outcome reads as the AI's), and
    each applicant's AI recommendation beside the people's.
  `?version=vN` reads an earlier criteria version on any step. The Review tab's
  header is the title, the tabs and the step bar only: the round's figures and
  countries are Overview's (`_round_header.html`), so Review reads as a working view.
- `/labs/marketplace/rounds/<slug>/scores/` is the old Scores page. It
  redirects (301) to `review/ai-review/`, or to `review/ai-analysis/` when the
  query asks for a comparison, keeping the query string.
- `/solicitations/response/<pk>/` is a response with its reviews. For a directory round
  it renders `solicitations/round_response.html`, with every claim linked to the
  passage it cites.
- `/solicitations/response/<pk>/review/` is the reviewer's form. On another person's
  or the AI's review, the response page offers **I agree** (`?from=<id>&stance=agrees`),
  **Add to it** (`stance=adds`), **Copy and edit as mine** (no stance, which saves
  as `amended`) and **I disagree** (`stance=disagrees`). The AI's per-criterion
  suggestions stay hidden until the reviewer has scored that criterion.

## Owned calls get the same Review tab

There is one review experience. A call made in labs and owned by an
organisation (`source` other than `directory`) opens the same four steps at
`/solicitations/<id>/review/<step>/` (a bare `/solicitations/<id>/review/` opens
the step with something to do; `/solicitations/<id>/review-summary/` links its
summary report). The same view builds them (`marketplace/views.review_page`,
reached through `views.call_review`), with the same templates: every link the
templates follow comes from `views._review_urls`, so a directory round's pages
stay under `/labs/marketplace/rounds/<slug>/` and an owned call's under its call.

- **Who sees it**: `access.can_open_review` -- for an owned call, `can_manage`
  (members of the owning organisation, and platform support). Everyone else,
  signed in or not, gets a 404 on every step and on the summary link, as for a call
  that does not exist. The marketplace's round URLs and `marketplace_rounds_list`
  still read directory rounds only, so an owned call never appears there.
  Tests: `marketplace/tests/test_owned_call_review.py`.
- **The basic owner pages are retired** (owner decision, 2026-12-09): a manager of an
  owned call who opens one is sent (302) to its place in the Review tab.

  | Old address | A manager lands on |
  |---|---|
  | `/solicitations/<id>/` (the call page) | `/solicitations/<id>/review/` (`?view=public` still shows the applicants' page) |
  | `/solicitations/<id>/responses/` | `/solicitations/<id>/review/` |
  | `/solicitations/response/<rid>/` | `/solicitations/<id>/review/response/<rid>/` |
  | `/solicitations/response/<rid>/review/` (query kept) | `/solicitations/<id>/review/response/<rid>/review/` |
  | the "AI Comparative Review" stream (`ai_stream` agent `solicitation_review`) | removed; the AI Review step's Labs AI review |

  The response page is the round's reading (`round_response.html`: answers beside
  the reviews, I agree / Add to it / Copy and edit / I disagree, previous/next, and
  Award); the form is the round's (`round_review_form.html`). Applicants keep the
  public call page, responding, and their own response (`response_detail.html`); a
  manager who submitted a response reads it as theirs. Applicants are named, as on a
  round: the blind numbering went with the basic pages. Tests:
  `marketplace/tests/test_owned_call_redirects.py`.
- Drafts are never counted.
- **Criteria** are the call's own (set on the call, never versioned), so every
  standing AI review counts as on the current criteria. The Criteria step links to
  the call's edit page.
- **The Labs AI review** (`solicitations/ai_review.py`): the model staff
  chose at Labs Admin › AI calls (`connect_labs/ai/calls.py`), sent no contact questions,
  scores each submitted response on every criterion (1-10 with a reason) and gives an
  outcome, strengths, concerns, flags and what to ask next, saved through
  `create_review(kind="ai")` with `provenance = {model, skill: "labs-ai-review"}`.
  Once per response: one with an AI review is skipped unless `replace` (an earlier
  AI review by someone else is then kept as history). `demonstration` marks reviews
  of synthetic responses as demonstrations where `access.can_demonstrate` allows.
  Run it with the MCP tool `solicitation_ai_review_run` (`solicitation_id` or `slug`,
  `response_ids`, `demonstration`, `replace`; a background job, poll `job_status`),
  or the AI Review step's **Run the AI review** button (`/solicitations/<id>/review-run/`,
  Celery `solicitations.tasks.run_ai_review`, as the person who pressed it, with
  `demonstration` on). Managers only; NOT_FOUND / 404 to anyone else. Tests:
  `marketplace/tests/test_labs_ai_review.py`. A directory round's button still asks
  the assistant, whose calibrated, evidence-cited run writes through
  `marketplace_reviews_write`.
- The review tools take an owned call's `slug` (returned by `get_solicitation`, with
  its `review_url`) for its managers only, and say NOT_FOUND to anyone else:
  `marketplace_round_responses`, `marketplace_round_scores`, `marketplace_round_versions`,
  `marketplace_round_summary_set` and `marketplace_reviews_write`.
- **Human review** shows each response's AI outcome and score with **Agree** and
  **Override**, which open the response's review form started from the AI's review
  (`?from=<ai review>&stance=agrees|disagrees`) and save the person's own review
  (`kind: human`, `based_on` the AI's); the AI's review is unchanged. Overriding
  needs a reason: the form, and `create_review` for an owned call, refuse a
  `disagrees` review with no notes, concerns or claims.

## The Review tab, and how to change it

The tab is built to be iterated on. Its steps are declared once, in
`connect_labs/marketplace/review_steps.py` (`STEPS`): each has a URL key, a
label, a template partial under `templates/marketplace/review/`, a one-line
status read from the page context (shown in the step bar), a hint, whose
reviews its scores read (`reviews="ai"` or the round's usual reading), and an
optional `extra` that adds figures only that step draws.

- **Change a step's content**: edit its partial. Figures it needs come from the
  context `views.round_review` builds (or its `extra`), never computed in the
  template.
- **Add, rename, reorder or drop a step**: change `STEPS` and its partial.
  The URL, the step bar, the statuses and the bare `/review/` redirect follow.
  Update `default_step` if the new step changes which one a round opens on.
- **Ask the assistant from a step**: a button with `data-canopy-ask` and
  `data-ask="<words>"` (optionally `data-ask-input="<text box id>"` to append
  what the person typed) is wired by `static/marketplace/round_review.js`. Keep
  the words in `views.py` so a test can pin them.
- **Tests**: `marketplace/tests/test_review_tabs.py` renders every step for the
  owner and refuses everyone else, checks each status line and where a bare
  `/review/` lands, and that AI Review / AI Analysis read the AI's reviews while
  the header matches Overview. The shared round fixtures live in
  `tests/round_fixtures.py`, loaded by `tests/conftest.py`.

### Credible from two scores on the follow-up forms

A round whose goals set `credible_scores` (`marketplace/credibility.py`) stops
reading "credible" from the AI review's recommendation. Every applicant that
answered a follow-up form gets two scores, 1 to 5: **Capability** (can it run the
work now) and **Quality** (how good its plan is), each the weighted mean of its
rubric parts. The AI reads the application and the follow-ups and gives every part
1-5, a reason and the applicant's own words (a quote it did not find in the
answers is dropped), or no score when nothing the applicant was asked bears on it
(a follow-up question it was never sent); that part drops out with its weight.
Credible is both scores at or above their pass marks, decided when read, so a pass
mark changes with no re-score; a change to a part or weight marks the scores stale.
Applicants with no follow-up form are not scored and are never credible. Scores are
`CredibilityScore` rows (a re-score keeps the old one as history).

Such a round's Review tab is **Credible → AI Analysis → Human Review**
(`review_steps.steps_for`): there is no AI Review step, and the AI's criteria head
AI Analysis (`/review/criteria/` and `/review/ai-review/` redirect there). It shows
the current criteria version alone: no earlier version, comparison or version list,
and `?version=` / `?compare=` are ignored. AI Observations written against an earlier
version are withheld until some are written on their own, and while a re-score is
unfinished the page says how many scores are still on earlier criteria. Earlier versions stay stored and readable
through `marketplace_round_versions` and `marketplace_round_scores`. The
Credible step is a short header (counts and the score button), the rubric folded
away, the applicants (filters on the server: credible, short on, counts for a
program, country, search, sort; open a row for every part), an Excel export of the
rows as filtered (`/review/credible/export/`, audited), and last the **distinctive
properties**: the rubric's list and up to three per applicant the AI found, each
with the words that show it, never scored, with how many of each group are credible
against everyone scored. The round's table of applicants gets a **Credibility** column
(both scores) and filter chips (credible, not credible, not scored yet, no follow-up),
and its Excel export the same three columns. Every goal that counts credible (the credible row and the
per-program counts) reads the two scores.

AI Observations, outcome rules as their own field and the agreement figure are
built (§ Criteria versions, § UI routes). An agent writes the first two through
proposals the person confirms (`mcp/tools/review_batch.py`), the same way as
criteria and reviews.

## Who reads reviews

`access.can_read_reviews` = `can_manage` (owner org member or platform
support, for labs calls) or `can_read_round_responses` (Dimagi members or
platform support, for directory rounds). The reviewed organisation and the
respondent cannot read reviews: `get_reviews_for_response` returns `[]` for
them, and the award email (`data_access._notify_awarded`) carries no review
content. `can_review` additionally refuses a reviewer's own side.

### Demonstration reviews and awards (the one own-side exception)

An agent that exercises a call end to end with one identity (ACE's `labs_e2e`
run: the same account manages the call, belongs to the invented winning
organisation, and entered that organisation's answer) is always on the
winner's side, so `can_review` / `can_award` refuse it. `access.can_demonstrate`
is the narrow exception, used only when the caller asks for it
(`create_review demonstration=true`, `award_response demonstration=true`) and
only when ALL hold:

- the response is `synthetic`: the call's owner entered it on the firm's behalf
  and marked it invented at creation (`create_response synthetic=true`, allowed
  only on an unlisted call; it has no respondent user and is never changed);
- the call is unlisted (`is_public` false) and not a directory round;
- the caller manages the call (owner or platform support).

Otherwise it is refused -- it never falls back to a real award. The review is
stored with `demonstration=true`; the award with `demonstration_award=true`, no
awardee email and no fund allocation. A synthetic response can be awarded only
as a demonstration, and a real response is never one.

## MCP tools

Marketplace (`connect_labs/mcp/tools/marketplace.py`):
- `marketplace_orgs_get`: directory organisations by slug, with their delivery
  and application history; contacts only with `include_contacts`.
- `marketplace_org_separate`: move answers to another organisation of the same name (dry run by default).
- `marketplace_rounds_list`: rounds with counts; `slug` for one round with its questions' ids and texts
  (a list gives only `question_count`) and its import warnings, `include_applicants` for who answered it.
  The long parts come only when `include` names them (`description`, `goals`, `question_details`,
  `followup_questions`; one follow-up form's questions with `followup_form`);
  `not_included` gives the length of each one left out. For an agent, a round still too long for one answer
  keeps every question id and has its texts cut (`question_texts_cut_at`, `question_texts_note`).
- `marketplace_round_responses`: every submission to a round, with its matched org (owner only).
  An agent gets as many of the page's submissions as fit one answer, and `page_shortened` says so:
  the next `offset` is always `next_offset`. A script, or `answer_path: "*"`, gets the whole page.
  Criteria that take over a quarter of the answer lose their long texts on such a page (`round.not_included`).
  `question_ids` gives only those answers, on the application and on any follow-up that asks them
  (`[]` for none); a question in the goals' `area_choice_questions` brings the forms' `area_questions`.
  `summary` gives counts alone: submissions per day, country and form, organisations by the day they
  first applied, and with `question_ids` how many gave each answer (`marketplace/answer_counts.py`:
  bounded, and a typed answer is listed only when 3 or more submissions gave it).
  `intake` (`marketplace/intake.py`) says per form what the last import found in its sheet, whether
  the Google Form still takes answers, and warns when answers cannot be arriving. The round page
  shows the same warnings, and `marketplace_import` returns them as `intake_warnings`.
- `marketplace_round_scores`: the Review tab's figures; `version`, `compare_with`,
  `reviews` (`lead` or `ai`: the AI's reviews alone, as AI Review and AI Analysis
  read them); also the shown version's `outcome_rules` and `ai_observations`.
- `marketplace_round_versions`: every criteria version with its review counts,
  `outcome_rules` (and `basis_text` without them) and AI Observations.
- `marketplace_round_version_archive`: put an earlier version and its AI reviews into history.
- `marketplace_round_version_delete`: delete an earlier version and every review on it.
- `marketplace_round_summary_set`: set or clear `summary_url` (https only).
- `marketplace_round_goals_set`: set or clear the round's goals (applicants wanted from
  each country by a date, shown first: each organisation once, in the country it is based in (`home_country.py`),
  as the round's table of applicants shows; targets, the credible
  score or the review outcomes that count as credible, the programs it asked applicants
  to rank and which it funds, per-program and per-country targets (a program's count takes
  credible applicants who ranked it within its `top_choices`, default 1st only, are based in
  one of its priority countries and did not fail the Screen), open questions, and
  `profile`: "who is applying" shares such as legally registered, shown ungraded), which the round page grades red/amber/green
  (`marketplace/goals.py` defines every key). `marketplace_rounds_list` returns them with `include: ["goals"]`.
- `marketplace_round_goals_set` with `screen`: turns on **the Screen** (`marketplace/screen.py`),
  a pass/fail that sits apart from the AI's quality scores. Every applicant must pass three
  checks: a real organisation (registered, registering, under a fiscal sponsor, with a website, or
  already delivering on Connect, whether or not it is matched to the directory: matching only groups
  an organisation's submissions), answers of its own (8+ words on
  `min_answers` of the open questions named, not blank, copied or repeated), and the right type
  (not a business, facility or government body; ticking only descriptions such as women-led
  names no type, so a person decides). When the data cannot decide, "a person
  decides". An organisation that applied twice is screened on its best submission. The round
  table gets a Screen column and filter, a Screen goal row lists who did not pass and why, and
  each country row of the country goal splits its applicants pass / person / fail while the
  target still counts every applicant.
- `marketplace_round_goals_set` with `tool_choice`: a row on how applicants came to the
  digital tools they use, for their own reasons or an outside requirement
  (`marketplace/tool_choice.py` defines its keys). It reads the **follow-up forms'** answers,
  so its question ids are theirs, English and French ids listed together; a new follow-up
  form asking the same questions is read with no change here. Each organisation counts once
  per question, with its latest answer. It is evidence, never graded (the pill says
  "Partial"), and one tool's users are set beside everyone else only once both groups reach
  `compare.from` (30 by default).
- `marketplace_round_goals_set` with `credible_scores`: credible from Capability and
  Quality on the follow-up forms (§ Credible from two scores). `marketplace_round_credibility_run`
  scores the applicants (a background job; skips those scored on the rubric as it stands
  unless `replace`); `marketplace_round_credibility` reads the scores, with the Credible
  step's filters, each part's reason and quote (`parts`), and the distinctive properties.
- `marketplace_round_screen_decide`: pass or fail one submission's Screen by hand, with a reason
  (`ScreenDecision`; also a form on the Screen goal row). It outranks the checks; `clear`
  removes it.
- `marketplace_round_followups_set`: name where the round's follow-up forms are (forms
  sent only to those who already applied: sheet, tab, the program each is about or the
  column that says so, and the questions about where and why). The daily import reads
  them after the round's submissions and links each response to an applicant by any email its application gave,
  then directory contact, then organisation name, unless a person linked the row to its
  application in the form's `links` (for a misspelt name) (`SolicitationFollowup`,
  `marketplace/followup_responses.py`). They show on the applicant's submission page and
  in the round table's "Follow-up received" column, the "Full applications" card counts
  the organisations with at least one linked (each once), and they are never counted as
  submissions, organisations or countries; one that links to nobody is listed on the
  round page as not linked. Reviews read them: `marketplace_round_responses` returns each
  applicant's under `followups`, and the Labs AI review's prompt includes them. Their answers about where and why are read with the
  round's own by the area-choice labelling below.
- Which follow-up form each applicant was **sent** (the CHP RFI only, `marketplace/followup.py`)
  is the team's own record: the tab "Form recommendations (English & French)" of the English
  form's response sheet. Every import of the round reads it, keeps it on
  `Solicitation.followup_sent`, and shows it as "Follow-up form sent" and "Date sent". Rows
  are matched by timestamp with email or name, never by position; a row that matches nobody
  is listed under the table. To correct one, change the sheet. That round's table ends with
  "Follow-up received" and "Language" (the language of the form the applicant filled in) in
  place of "Delivery on Connect". The round page's follow-up filter is by the follow-up forms
  an applicant answered (`followup_responses.filter_rows`), on any round that has them.
- `marketplace_round_followup_link`: say which application one follow-up belongs to, or take
  that back. It changes only that entry of the form's `links` and links the follow-up at once.
- `marketplace_round_area_choice_classify`: queue the AI labelling of the answers to
  "how did you choose the areas you work in" (`goals.area_choice_questions`) as
  `data` / `need` / `other`, each with a one-line reason, kept per submission
  (`AreaChoiceLabel`). Only new or changed answers are read; an EOI import queues it
  by itself, and `manage.py marketplace_area_choice <slug>` runs it from a shell. The
  round page grades the share labelled `data` against `area_choice_target`
  (`marketplace/area_choice.py`).
- `marketplace_round_criteria_set`: replace the criteria and bump `rubric_version`;
  `outcome_rules` is kept on the new version.
- `marketplace_round_observations_set`: write or clear the AI Observations on one
  version (`version`, `observations`, `compared_with`).

Reviews (`mcp/tools/reviews.py`):
- `list_reviews` / `get_review`: the standing reviews of a response, or one review by id.
- `create_review`: create or update the caller's review (`kind`, `based_on`, `stance`,
  `criteria_scores`, `outcome`, `flags`, `claims`, `provenance`). Requires
  `public_record_acknowledged=true`.
- `update_review` / `delete_review`: the reviewer's own review (or platform support).

Solicitations (`mcp/tools/solicitations.py`):
- `list_solicitations` / `get_solicitation`: calls the caller owns, plus listed calls.
- `create_solicitation` / `update_solicitation` / `delete_solicitation`: labs calls, owner only.
- `list_responses` / `get_response`: responses, for the owner or the respondent.
- `create_response`: respond, or (as the call's manager) enter a response on a firm's behalf
  (`synthetic=true` marks an entered response invented, on an unlisted call only).
- `award_response`: award a labs call's response; never a directory round. `demonstration=true`
  for a synthetic response (see above).
