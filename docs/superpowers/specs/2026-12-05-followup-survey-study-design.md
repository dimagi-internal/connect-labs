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

| Group | Frame | Draw | Answers |
|---|---|---|---|
| `treated` | children whose first screening referred them for treatment | census up to `treated_census_max` (500), else SRS of `treated_n` | did they get treatment, recover, and were they satisfied, compared with what the programme recorded |
| `screened_not_treated` | screened children with no treatment indicated | SRS of `not_treated_n` (200), allocated across workers in proportion to screenings | did the visit happen, and was a child missed |
| `intervention_area` | buildings in the intervention ward | existing rooftop sampler (size-banded systematic PPS of clusters, then pins) | what the programme reached, with no record bias |
| `comparison_area` | buildings in a bordering ward matched on density | the same sampler, density-matched to the intervention arm | the counterfactual |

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
