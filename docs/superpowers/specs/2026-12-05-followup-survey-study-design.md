# Follow-up survey study: a blinded household survey drawn from a programme's own records

Status: design, with the sampling core shipped (`connect_labs/microplans/followup/frame.py`).
Asked for by Jon Jackson (email, 2026-12-04): a solicitation that recruits a survey firm to go back to
households of an RUTF programme and ask about screening, treatment, recovery and satisfaction. The
survey questions are out of scope here; the sample, the blinding, the solicitation and the monitoring
are in scope.

## Why a new study type

The rooftop study (`mode: "sampling"`) draws every household from building footprints. That suits a
programme that aimed at universal coverage. The RUTF community-based identification programme
didn't: it screened children until it found enough to treat (Sophie Feintuch, 2026-12-04). So the
treated children are a known list, not an area sample. A follow-up study samples partly from the
programme's own visit records and partly from areas.

## The four groups

| Group                  | Frame                                                      | Draw                                                                               | Answers                                                                                             |
| ---------------------- | ---------------------------------------------------------- | ---------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------- |
| `treated`              | children whose first screening referred them for treatment | census up to `treated_census_max` (500), else SRS of `treated_n`                   | did they get treatment, recover, and were they satisfied, compared with what the programme recorded |
| `screened_not_treated` | screened children with no treatment indicated              | SRS of `not_treated_n` (200), allocated across workers in proportion to screenings | did the visit happen, and was a child missed                                                        |
| `intervention_area`    | buildings in the intervention ward                         | existing rooftop sampler (size-banded systematic PPS of clusters, then pins)       | what the programme reached, with no record bias                                                     |
| `comparison_area`      | buildings in a bordering ward matched on density           | the same sampler, density-matched to the intervention arm                          | the counterfactual                                                                                  |

Every row carries a design weight (population over sample), so each group can be weighted back.
Groups 3 and 4 are comparable by construction (the sampler's matched two-arm draw). Groups 1 and 2
are compared with what the programme recorded.

## Blinding

The firm receives one shuffled list of `{id, lat, lon}` with neutral ids (`HH-0001`). Rooftop pins
are building points too, so all four groups look the same: a point to visit. The key (`id →
group, weight, source case or cluster, worker`) stays with the study owner and is never part of a
solicitation, work-area CSV or anything else the firm sees. Today's solicitation snapshot carries
`arms`, so a follow-up study's snapshot must leave them out (tested).

## Data source

The screening outcome comes from the visit form: for the RUTF CBI app, `form.anthropometric_appetite
.muac_measurement.muac_qualifies` (`yes` = referred). The path is configurable per study, since
other programmes record it elsewhere. Points come from the visit's GPS (`location`). Synthetic clone
10243 of opportunity 2230 (2026-12-05) has 7,191 screened children, all with GPS: 435 referred and
6,756 not.

## Build plan

1. **Sampling core** (this PR): `followup/frame.py` (screening records, list draw, area pins, blind,
   summary) and its tests.
2. **Study mode in microplans**: `mode: "followup"` on a plan, with input areas tagged
   `intervention` / `comparison` and the source opportunity plus outcome path in the plan's data.
   Generating it reads the opportunity's visits (`AnalysisPipeline.backend.fetch_raw_visits`), runs
   the area sampler for the two wards and the list draw, and stores work areas per household
   (with `group` kept off shared properties, like `arm` today), plus the key on the plan.
   The setup page gets a third mode next to Coverage and Sampling. The plan page gets the per-group
   counts and two downloads: the firm's blinded list and the owner's key. There's also an MCP tool
   to create and generate one.
3. **Solicitation**: the snapshot of a follow-up plan names the wards and the household count only,
   never groups or arms.
4. **End to end on the synthetic clone**: create the study on 10243 with the intervention ward and a
   bordering ward, generate, open a solicitation, seed responses, award, simulate the survey visits,
   and read them back in a monitoring view broken down by group (the key joins the firm's
   submissions to groups).
5. **DDD walkthrough videos** of the setup, the solicitation and the monitoring view.

## Continuous monitoring (recurring study, 2026-12-05)

Asked for by Jon Jackson after the sample-size research: run the study continuously, with a real
Connect app. Code: `followup/recurring.py` (pure), `followup/connect_visits.py`, `followup/service.py`.

- **Quarters and batches.** `followup.recurring` on a plan. Each quarter draws a fresh frame
  (`study.generate_quarter`): treated 105 and screened-not-treated 60 by SRS, rooftops 32 clusters
  of 8 a ward, minus the list cases surveyed in the last `exclude_quarters` (2) quarters and any
  rooftop on a cell surveyed then. It is issued as three monthly batches: list groups split
  household by household, rooftop groups split by cluster (about a third of each ward's clusters a
  month). Batch 1 is issued at once; `microplans_followup_issue_batch` issues the next, and after
  the third draws the next quarter. Weights are the quarter's design weights; the rolling estimate
  is a ratio estimator over the last three batches.
- **Ids and work areas.** `HH-` ids run on across batches and quarters. Each household's Connect
  work area is one cell of a fixed 0.0001° grid, so no two work areas in the opportunity overlap
  (Connect refuses an overlap above `WORK_AREA_MAX_OVERLAP_RATIO`, 5% of the smaller); a second
  household in a cell takes the nearest free one. Connect now accepts work areas added to an
  opportunity that has some, so each batch is its own CSV.
- **Back checks.** `microplans_followup_draw_backchecks`: a random 10% (at least one) of each
  issued batch's completed visits (reached = yes), topped up on later draws. New
  `BC-` ids and their own grid for the back-check opportunity. The key (BC id → household id,
  original enumerator, batch) stays labs-side; the team's files carry an id and a point only.
  **Who goes** (2026-12-24): the back-checkers are the survey organisation's own people, and never the
  enumerator who did the interview. Labs draws; the organisation has no say in which. It gets the draw
  as a list naming, beside each back check, the one person it must not send and the last day
  (`organisation.csv`), and assigns in Connect. **When and how many** (from the
  J-PAL and IPA back-check guidance): a draw every three days or sooner from the interviews already
  finished, three field days to do it, so a re-visit follows its interview within about a week; 20% of
  completed interviews by default (`share` changes it), and every enumerator checked at least once in
  any seven days. The organisation is asked to name one or two people who only do back checks; Labs
  warns, and does not refuse, when somebody who also interviews is used.
  Labs suggests who could go, refuses a suggestion that needs the original enumerator, can read the
  organisation's assignment from Connect and take back a wrong one (`check_backcheck_assignment`), and
  does not count a back check the original enumerator made anyway: the next draw replaces it.
- **Acting on what the checks say** (2026-12-24, `followup/team.py`). A flag used to change nothing.
  Three steps follow IPA's back-check action plan
  (data.poverty-action.org/data-quality/backchecks.html), each a button on the monitor and an action
  of `microplans_followup_action`, kept on the study with its date and reason (`recurring.team_log`):
  - `watch_enumerator`: later draws back-check half of all their interviews. Those extra ones are
    marked `why: watched` and kept out of the share the random draw is held to.
  - `take_off_enumerator`: every household of theirs that nobody has visited, on their phone or in a
    week still locked, is dealt to other people on their next field days with room under the daily
    cap, and moved in Connect. Somebody new may take them.
  - `redo_interviews`: their interviews that no back check confirmed go out again as new work areas
    (`HH-0001R`; Connect counts the first one as visited, and the survey app's list filters on the
    `HH-` prefix). The first interview is kept. The redone one replaces it in the dataset
    (`redone`, `first_enumerator`), one that cannot be redone gets the outcome `doubtful` and no
    weight, and the analysis shows its estimates beside what they were as first recorded.
- **What a back check asks** (2026-12-24). First, whether anybody came and interviewed the family
  (`interviewed`), then how many children under five live there (`children_under5`, a fact that cannot
  be guessed from the group), then the programme questions. One family who says nobody came means go
  back with the enumerator. Two mean stop and redo when the phone agrees (over a fifth of the
  interviews under 10 minutes, or over a fifth of the points away from the house), or when denials are
  more than honest enumerators would meet (under a 1% chance at an assumed 5% a family); otherwise a
  supervisor asks those families again. An honest enumerator with enough back checks will meet two. Facts and programme answers are scored apart, and a question that
  families of undoubted enumerators also answer differently is named as one to look at again.
  `missed_share` also re-visits some of the households where the enumerator found nobody.
- **Simulated fieldwork** (`followup/simulate.py`). Every household has one true story; an honest
  interview, a back check and a redone interview each hear it, with slips, and an invented one never
  does. The rates and their sources are in `simulate.RATES`. `events` adds rain, illness, a phone
  that syncs late and who cuts corners. A visit already made never changes, whatever is decided later.
- **Monitor.** Reads the survey and back-check Connect opportunities (`followup.connect`, set with
  `microplans_followup_set_connect`) as the viewer, joining `form.household_id` (else the work-area
  slug) to the key; labs-recorded (simulated) visits otherwise. Shows the rolling-quarter groups,
  a monthly LQAS flag per list group (rule from the binomial for that month's n, 80% vs 50%;
  "too few" when either risk is above 15%), and back-check agreement by enumerator on the stable
  questions (flag above 10% disagreement, shown with the number of answers it rests on and a next step).
