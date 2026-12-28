# Indicators and effectiveness

Three layers, each reading only the ones below it. `connect_labs/effectiveness/tests/test_component_boundaries.py`
enforces the direction.

| Layer | Package | What it is |
|---|---|---|
| **Baseline** | `labs/indicators`, `labs/admin_boundaries` | What the indicators say about a place: burden, coverage, population, with sources, methods and filters. A first-class system others build on. Knows nothing about models, costs or Pulse. |
| **Pulse** | `pulse` | What Connect delivered, and what it cost. Does not know about the models. |
| **Effectiveness** | `effectiveness` | The cost-effectiveness models run on the baseline, applied to what Pulse delivered (Implementations) and to places not yet served (Market size). The only layer that reads the other two. |

## The effectiveness app

```
effectiveness/
  engine.py valuation.py result.py groups.py explore.py sheets_check.py market.py   pure: no Django, no database
  scenario.py                                                                        pure: the scenario, what someone is working on (below)
  baseline.py places.py                                                              bind the models to places (read the baseline, Pulse)
  people.py                                                                          people per country in the baseline's selected places
  sizing.py                                                                          a scenario's market: people x models x dials, the one payload
  shapes.py                                                                          country outlines for the workspace map
  interventions.py                                                                   sizing presets, priced from the models
  implementation/                                                                    delivered opportunities, valued (below)
  views/ urls.py                                                                     the pages, mounted at /labs/cea/
  data/                                                                              the vendored model specs (CHC, MBW, KC)
  management/commands/effectiveness_check_sheets, effectiveness_vendor
templates/effectiveness/                                                             the pages: models, implementation, implementation_opp, market, workspace, tabs
static/effectiveness/                                                                ui.js (DOM builder, number formats), the shared scenario parts, and one script per page
```

### The scenario

The pages are views of one object, a `Scenario` (`effectiveness/scenario.py`): the **places** (an indicator over a
threshold in some countries; `indicator=all` is everywhere with data) at a **grain** (a `country`, or a `territory`: a state or
province), the **programmes** (models), a **target** (how many people to reach), three **dials** (`extra` dollars a person a
year, which may be below zero when delivery is cheaper; `effect` as % of the model's; `reach` as the most of a place's cases
that can be reached; link key `<model>_<dial>`), any model **assumptions** (`i.<model>.<input>`) and the **bar**. It is read
from a link and written back to one, and only what differs from the default is written, so the default scenario is the bare
page. A dial starts at its model's own value (`scenario.DIAL_DEFAULTS`): Kangaroo Care enrols small babies at home through
visits and starts at reaching half of a place's cases (owner, 17 Nov 2026); the others start at all of them. The dials are the
Implementations dials (`implementation/pageview.py` reads them from the scenario), and `result.scale_multiple` is the one statement of how cost and effect
move a multiple, used by `result.reprice` (a delivery) and `market.size` (a market).

`sizing.market_of(scenario)` is the answer Market size and the workspace both draw (`cea:market_data`); `people.question_for`
turns the scenario's places into the baseline's own question. In the browser the same parts are shared:
`scenario.js` (state, link, fetch), `dials.js` (the controls), `marketview.js` (tiles, programme lines, country table) and
`areamap.js` (a country choropleth that knows nothing of models). `tests/scenario_contract.json` is the one definition of
the link, tested from Python (`test_scenario.py`) and from the page's script (`scenario.test.js`).

### Where to work: risk by place, reach, and the plan

**Why the places differ.** A model's multiple is its deaths averted per dollar over the benchmark. For Kangaroo Care, deaths
averted per small baby is `post_ref x effect x validity`, so the multiple is proportional to `post_ref`: the 28-day death
risk of an enrolled small baby without the programme. The published model holds that at one number (13%, "not scaled by
place", SM, 30 Oct 2026), so every country came back at $60 and 10.3x and the model could not say where it is worth more.
KC 1.0's own scenarios said it varies: 18% "like Nigeria", 15.2% "like Liberia", 9.6% "like Uganda", which are 4.62, 4.62 and
4.51 times each country's national neonatal mortality (39.0, 32.9, 21.3 per 1,000). So **the agreed rule (owner decision,
2026-12-09), on by default and switchable off (`place_risk=0`)**: where the published model sets a country,
its own figure is the country's risk; everywhere else the risk is 4 times the place's neonatal mortality (per 1,000, so
`0.13 x NMR / 32.5`, `place_risk.PLACE_RISK`). A place inside a country the model sets is that figure x its neonatal
mortality / the country's, on the same source (`place_risk.reference`, `sources.kc_reference`), so the country stays at the
model's figure on any source. KC 1.1 (Dec 2026) took the names Nigeria and Liberia off its 18% and 15.2%
cases, so those two follow the 4 x rule (owner decision, 2026-12-15: 15.6% and 13.2% on the UN figures) and the model
sets Uganda only. `test_market` pins both parts of the rule. Nothing else about the model changes,
and a risk you set yourself is moved as the model's 13% would be, not replaced by the place's. (Until 9 Dec 2026 Labs
scaled every place from 28.4 per 1,000, its own calibration on the three scenarios, about 4.6 times NMR: 14% above the rule.) **Implementations value delivered
KC the same way** (owner decision, 2026-12-02): `Baselines.for_area` returns the area's scaled `post_ref`, so each opportunity
is valued at the newborn mortality of the places its visits fell in, or of its country when it has no placed visits, and the
model's flat 13% only where Labs holds no newborn mortality at all.

**One rule, one national figure (Dec 2026).** The rule is written once, `place_risk.at`; Results, Rank, Compare, Market
size, Implementation and the MCP tools all call it, and `test_one_kc_rule` fails if a module works it out inline again.
A country's newborn mortality is read through one accessor, `place_risk.national_nmr`: the published model's UN IGME
figure (the vendored spec) wins over the Labs indicators database. The spec is what the model runs at, what Uganda's own
risk is read against and what a reader can check upstream; the database can hold a fresher year of the same series, but a
fresher figure is the data source picker's job (`newest`, `projected`), named, not something one page picks up silently.
So a country's Kangaroo Care multiple is the same on Rank countries and Market size. A country the database holds no
newborn mortality for still has none on Market size (the switch moves figures, it never adds or drops a country).

**Implementations under the scenario's inputs** (owner, 2026-12-02). The ranking, its page, `cea_opportunities` and each
opportunity's page take every input Market size takes, section by section, in the link or the tool's
arguments. They act per area of a delivery exactly as on a market's place (`result.evaluate`: `choices.place_adjuster`
moves a place's mortality inputs to the chosen baseline method keeping the area's pattern, `sources.kc_risk` puts
Kangaroo Care's risk on that method's newborn mortality and reference, `choices.effect_factor` and `model_overrides`
apply the listed inputs). No settings is the default baseline method (below). Every answer carries `choices` (what
was used), and an opportunity's page lists its multiple on each published source Labs holds for its country
(`by_source`).

**One scenario, every page** (owner, 2026-12-03). Implementations reads the same `Scenario` as Market size and the
Workspace (`implementation.scenario_of`: `Scenario.from_params`, every programme unless the link names some; a saved
one opens with `?scenario=<id>`), and mounts the same controls (`scenario.js`, the rail `rail.js` with `dials.js`
and `choices.js`, `scenarios.js`). What each page shows is declared once, `describe.LEAVES_OUT`: the rail
(`describe.rail(page)`), the description (`describe.describe(sc, page=...)`) and the dials a page sends
(`scenario_page.page_data(..., page=...)`) all read it. A market sizes what COULD be reached (`dial.reach`, the most of
a place's cases); a delivery counts what WAS (`dial.counted`, the share of its people believed), so each page has
its own dial and neither shares a key with a different meaning. The ranking takes the scenario (`build.ranking`,
`cached_ranking`, keyed by what changes a valuation: the listed inputs, the baseline method, the inputs typed in), and
`result.evaluate` applies a delivery's inputs in Market size's order: the area's own figures, moved per place by the
baseline method and later children by Richmond's rule, under the listed inputs' model values and then the ones typed
in. The dials and the page's own view (`price`,
`rank` and the filters; `implementation/pageview.py`) re-price each row after; the opportunity page a row opens
(`opportunity_detail(opp, scenario, params)`), the CSV and JSON, and `cea_opportunities` (which takes the same
`dials`, `overrides`, `bar`, `range_pct`, `effectiveness`, `counterfactual` and baseline method as the other tools,
through `_per_model_params` and `_input_params`) all go through the same code, so a figure is the same wherever it is read. The page script is
`implview.js` (draws the server's view) beside `implementation.js` (the wiring), as `marketview.js` beside `market.js`.
Every chart row, scatter point, map point and table row opens its opportunity under the same link.

**GBD's own state figures** (2026-12-03). `data/sources/ihme_gbd2023/subnational/` holds GBD 2023's estimates for the
states and provinces it models in the CEA countries (Nigeria, Kenya, Ethiopia, South Africa, India, Pakistan; 144 units,
every extract the country files have). When a scenario's baseline method takes GBD (`sources=gbd`, or a blend or the
conservative method that includes it), a place that is one of those units, or a district inside one
(`places.adm1_names`), is put on GBD's own figure for it (`sources.gbd_unit`, `resolve(area=...)`): diarrhoea deaths for
CHC, newborn and infant mortality as a pair for MBW, newborn mortality for Kangaroo Care's risk (over GBD's own
reference). The UN estimate's figure for the same area is the place's resolved value, so a blend averages the two state
figures. Every other place keeps the country rule (its pattern, levelled to the chosen national figure), and each note
says which (`area`).

**The default is the most recent estimate** (owner, 2026-12-03). With no baseline setting the method is `newest`
(`sources.DEFAULT_METHOD`, on `igme,gbd`): for each place, the most recent estimate held for it. For a country that is
the UN estimate (IGME 2024, newer than GBD 2023), so the models' own figures stand and nothing moves; for a state or
province GBD estimates it is GBD 2023's own figure, where the UN estimate's is IGME's small-area series of 2021
(`IGME_AREA_YEAR`). `?baseline_method=latest` (the "UN estimate (IGME 2024)" choice) is the models as published
everywhere (`sources.moves_nothing`); a link naming only `sources` still means `latest` on those sources.

**Every country input from Labs' own data** (owner, Jon, 18 Dec 2026: "The CEA system in labs should be applying the
models to the best data inputs and dials we are [using]"; "There should be no data the model has that labs doesn't also
have ... If we lack that source in labs, go get it"). The specs carry each country's place inputs as connect-cea-models
last vendored them; Labs holds every source behind them itself, and by default (`inputs_from`, the Baseline section's
"Inputs" choice, `labs_inputs.py`) every country input runs at Labs' figure, with its source and year, on every surface
(Results by country, Rank, Compare, Market size, Deploy funding, the country register, the `cea_*` tools; all through
`sizing_hooks.prepare_values`). `inputs_from=model` ("The published model's figures") runs the specs' own and
reproduces the published, GiveWell-comparable results exactly. The baseline method starts from the same figures: its UN
estimate is Labs' own, and another source replaces the figure the country actually ran at, so choosing GBD 2023 gives
GBD's figure (Kangaroo Care's reference stays on the published newborn mortality). The rules are on the CEA Sources
page, "How Labs picks each input" (`/labs/cea/sources/#how-labs-picks`), linked from every country page.

| Model input | What Labs reads (loader) | Rule |
|---|---|---|
| CHC `ors` | `ors_coverage`: DHS Program national (`dhs.py`) and UNICEF's DHS, MICS and national surveys (`unicef_national.py`, `cea_sources` stage) | the survey rule across them (default newest; below); % to share |
| CHC `vas` | `vitamin_a_coverage` (DHS); with no survey, `vitamin_a_two_dose` (UNICEF, admin data) | as the model: admin only where no survey |
| CHC `dw_cov` | `deworming_coverage` (DHS); with no survey, `deworming_presac_admin` (WHO PCT databank, programme-reported, `who_pct.py`, `deworming` stage) | the survey rule; with no survey, the programme figure (as vitamin A) if it is ten years old or less and under 100% (at 100% the programme counted more treatments than children); with neither, Labs' fallback: the model's stated median, 46% |
| CHC `deaths` | `u5_diarrhoea_mortality`: UN IGME / CA CODE deaths over UN WPP under-fives (`igme_cod.py`) | newest year held (2024); the baseline method still moves it to GBD etc. |
| CHC `mort659` | Labs' UN IGME `u5mr` and `imr` (same year) | `1 - (1 - (U5MR - IMR)/(1000 - IMR))^(1/4)` |
| CHC `rota_gain` | `rotavirus_vaccination` (WUENIC) | today's coverage if the vaccine came in after the death rate's year, else 0 |
| CHC `worm` | GiveWell's worm burden table, January 2022 (`data/sources/givewell_worm_2022`), a country's areas averaged; below the country, `sth_prevalence` (WHO ESPEN survey sites, `espen.py`) | with none, Labs' fallback: the model's stated median, 9.3%; a region or district is the country's figure x its STH prevalence / the country's |
| MBW `nmr`, `imr` | Labs' UN IGME national series | the newest year held, the pair from one year |
| MBW `ebf` | `exclusive_breastfeeding`: DHS and UNICEF's surveys | the survey rule across them (default newest) |

A survey is dated by the year its fieldwork began on both sources (UNICEF dates it by its end or middle), so the same DHS
from both ties and the DHS Program's own figure is kept. Newest wins: the spec's figure stands only where Labs holds no
figure, or where the spec's survey is at least two years newer than Labs' newest, and the row says so (`input_notes` of
kind `labs_input`, `baseline_inputs`; the register's `read_from` is `labs`, `labs_fallback` or, there, `input_sources`).
Left on the spec: CHC `scaling` and `rota_on` (switches, not country figures). A territory with its own figure keeps it;
one without takes its country's Labs figure. An input that ran on Labs' figure is judged on it for the "fallback"
footnote (a Labs median is still a fallback). Implementations still value a delivery at its areas' own figures, else the
spec's (`Baselines.for_area`), so the Implementations rail does not offer the choice.

**Every value explains itself: rules, assumptions and the record** (owner, Jon, 19 Dec 2026: "we are going to have
an evolving set of algorithms and different approaches and different sources ... a system that can be extremely clear
about its assumptions and options in each and every case"). Three parts:

1. **A registry** (`effectiveness/provenance.py`). *Rules* (`RULES`) pick one figure among the candidates Labs holds
   (`newest`, `confident`, `blend`); each is a registered function with a key, a version, a label and a description.
   *Baseline methods* (`METHODS`: `newest`, `latest`, `average`, `conservative`, `projected`) are the second family
   of rules, for the mortality inputs; computed in `sources`, registered here so a death rate names its method and
   version (`method_ref`) as a coverage input names its rule.
   *Assumptions* (`ASSUMPTIONS`) are the named steps that change or qualify a value: `spec_figure`,
   `same_survey_dating`, `survey_counted_once`, `admin_fallback`, `median_fallback`, `modelled_candidate`,
   `trust_pull`, `area_survey`, `area_pattern_scaling`, `levelled_to_country`, `country_figure`, each with where it
   is made in the code. Adding a rule is `provenance.register_rule(Rule(...))`: the Baseline choice, the `cea_*`
   tools' `input_rule`, the Sources page and every value's alternatives list it from there. Bump a rule's or an
   assumption's `version` when what it computes changes.
2. **One record per value** (`provenance.record`), the same wherever a value is shown (the country page's input
   rows as `provenance`, `cea_country_inputs`, Market size's `baseline_inputs` and `input_notes`): `value`,
   `source`, `year`, `rule` (key, version, label), `candidates` (each with its value, year, standard error, kind,
   whether it was used and its weight), `assumptions` (registered keys; an unregistered key is refused) and
   `alternatives` (what each other registered rule gives from the same candidates). The country page prints the rule
   line ("Rule: Newest survey (v1). Figures held: ... Other rules would give: ...") and the assumptions by name.
3. **First-class columns on every stored figure** (`IndicatorValue.estimate_kind`, `sample_size`,
   `interval_level`; migration `0023`). What a rule weighs (is it a survey, a model or a programme's report; how many
   respondents; how wide an interval is) was in free-form `extra`; it is now a column, set on every upsert from the
   loader's row, else its `extra`, else its source's kind (`models.KIND_OF_SOURCE`, `kind_of`). The migration
   backfills `sample_size` and `interval_level` only for rows that carry them, so a deploy never rewrites the whole
   table; `estimate_kind` fills as each stage reloads, and readers fall back to the source's kind meanwhile.

What is not stored: the value a scenario ran at, with its rule and candidates. It is computed per request from the
scenario's settings (its rule, baseline method, trust), so it is recorded in the answer, not in a table; a saved or
frozen scenario keeps the settings that reproduce it.

**Choosing among surveys: the survey rule** (`input_rule`, the Baseline section's "Survey rule"; Jon, 18 Dec 2026:
"there will not be one rule of 'newest' but a variety of rules that includes the latest data we have access to,
confidence, blending"). Labs holds every national survey of a survey input (the DHS Program's own and UNICEF's DHS,
MICS and national surveys; UNICEF's copy of a DHS the DHS Program publishes is the same survey and counts once), and
`labs_inputs.choose` picks among them by one of three rules:

* `newest` (the default): the newest survey, the DHS Program's at a tie.
* `confident`: of the surveys within 5 years of the newest (`CONFIDENT_WITHIN`), the one with the smallest standard
  error: its published 95% interval, else its sample size with a design effect of 2 (`DESIGN_EFFECT`); the newest
  where none says how sure it is. A tight survey from a decade earlier is precise about a different time, so it is
  never considered.
* `blend`: the surveys whose fieldwork began within 3 years of the newest (`BLEND_WITHIN`), weighted by the inverse
  of their variance, or equally when one does not say how sure it is.

Every candidate shares the input's definition (one indicator, one DHS / UNICEF measure), so only the period and the
uncertainty decide. **Why newest is the default:** a programme starts from today's coverage, and coverage moves
fast (Benin's ORS fell from 22.2% in the 2017-18 DHS to 14.8% in the 2021-22 MICS), so averaging in an older survey
mostly drags the figure toward the past, and a confidence-only rule would let a large old survey outvote a newer
one. Newest also keeps today's figures, so nothing moves until someone chooses otherwise. The other two are one choice
away on every surface (Results, Rank, Compare, Market size, the country register, the `cea_*` tools); the default is
Jon's to change. Each value's note records the rule (`rule`), every candidate with its standard error, whether it was
used and its weight (`candidates`), and the figure's own standard error (`se`); the trust dial still pulls the chosen
figure toward the published model's. `inputs_from=model` ignores the rule and reproduces the published model exactly.
Mortality keeps its own choice, the baseline method.

**A second, modelled figure for each place: IHME's Local Burden of Disease, internal testing only** (`ihme_lbd`
stage; owner decision, Jon, 19 Dec 2026: "we are only using it for internal testing"). IHME's 5 km estimates of
newborn, infant and under-five mortality, ORS coverage (2017), under-five diarrhoea deaths (2015) and exclusive
breastfeeding (2017), downloaded from GHDx as ACE's IHME account and aggregated on Labs' geoBoundaries places outside
Labs (population-weighted, IHME's 95% interval kept; `data/sources/ihme_lbd/README.md`), stored under their own
`lbd_*` codes with `License.IHME_INTERNAL`: never exported, never in the snapshot, never presented as cleared for
external use. ORS and breastfeeding are candidates beside the survey at country and region level
(`labs_inputs.MODELLED`, `baseline` recipes, `labs_inputs.place_rule`): `newest` is the newest SURVEY and never takes
them, so no default figure moved; `confident` and `blend` may, a region's figure then pulled toward its country's by
the trust dial as any of its own figures is. A region with no survey figure of its own keeps its country's figure
under every rule. The mortality and diarrhoea-death figures are held but no model input reads them yet.

**Worms below the country** (`deworming` stage). WHO ESPEN's STH survey sites, placed on Labs' boundaries by their
coordinates and pooled over each country's last ten years (`sth_prevalence`, with a 95% interval that treats each site
as a cluster; a place needs 3 sites and 150 children), give each region and district its worm pattern; CHC's `worm`
there is the country's figure x the place's prevalence / the country's (`baseline.RECIPES`), the models' own recipe
for a subnational place, as for the death rates. ESPEN's school-age treatment coverage by state
(`sth_mda_coverage_sac`) is loaded as context, not as `dw_cov`: ESPEN's pre-school rows count only the NTD
programme's own treatment, and under-fives are dewormed in child health weeks (Nigeria and Benin report zero
pre-school children treated every year since 2022 where DHS finds a third or more dewormed). Licence: ESPEN's tables
are free for non-commercial use, never redistributed (`License.ESPEN_NC`); WHO's PCT databank is for public health
use (`License.WHO_DATA`).

**Sources looked for and not loaded** (18 Dec 2026). IHME's Local Burden of Disease estimates (under-five and
newborn mortality, diarrhoea, ORS, breastfeeding by district) need an IHME account to download, and IHME's
non-commercial agreement forbids letting others download them or building a similar dataset without written
permission. The DHS Program's modelled 5 km surfaces publish no ORS, breastfeeding, vitamin A, deworming or mortality
surface (vaccination, facility delivery and antenatal care only), and Labs already holds those by region from the
same surveys. MICS publishes regional tables only inside its PDF reports (the data warehouse carries MICS nationally;
the microdata need per-survey registration). WHO's sub-national immunisation coverage is not published as data
(only counts of districts by coverage band).

**A delivery type set by hand.** Connect's programme delivery type picks the model. One recorded wrongly (a Child
Health Campaign under a "non-managed" legacy programme) is never valued, so a person records the right type with
`manage.py pulse_set_service <opp> <type> --note "<evidence>"` (`PulseServiceOverride`); it wins over Connect's on every
refresh. Seeded: 263, Solina's August 2024 Child Health Campaign.

**A country set by hand.** An opportunity's country is the modal country of its visits' GPS. One whose app recorded no
location has none, so it is left out of every country figure, this ranking included. A person who knows where it ran records
it with `manage.py pulse_set_country <opp> <alpha-2> --note "<evidence>"` (`PulseCountryOverride`). GPS always wins: the
override applies only to an opportunity none of whose visits has a country. Its row then says `country_basis: set by hand`, and
it is valued at its country's figures.

**Territories.** Neonatal mortality is held nationally for every African country and below the country for about 24
(`Baselines.newborn_mortality`): the territory's own figure, else the country's scaled by how the territory's under-five
mortality compares (the models' own recipe for a subnational place), else the country's. At the `territory` grain every state
or province is a place, so where small babies are likelier to die shows within a country. **Every model** takes its
territory's own place inputs where Labs holds them, by the same recipes Implementations value a delivery with
(`Baselines.for_area`: surveyed ORS, vitamin A and deworming coverage; the country's diarrhoea and child death rates, and
newborn and infant death rates, scaled by the territory's mortality); an input with nothing local keeps the model's country
figure. MBW subtracts the newborn rate from the infant rate, so a territory's two are made as a pair from one source: the
newborn rate, plus the country's deaths after the first month moved by the territory's under-five less newborn mortality
(IGME publishes no infant mortality below the country). The newborn rate is the area's IGME figure levelled as Kangaroo Care's is (see Levelling below), so the
two models take one newborn rate for an area and a country's areas average to its current figure; where a country cannot be
levelled, the area's figure over the country's for the same year stands (`baseline._levelled_newborn`). A country named in a scenario lists its regions below the threshold
too (`below_threshold` on each model), marked and in no total or plan. A region its country's survey has no figure for is counted too when the places are everywhere with data (`people.size_unsurveyed`): at the country grain its people join the country's, at the territory grain it is a row marked `sized_at: unsurveyed_region`, at its country's figures where Labs has none of its own. With a threshold it cannot be judged, so it stays out, and the page says which countries' totals are too low (`selection.without_survey`). A country takes the model's own figures, not a roll-up of its territories. `place_risk=0` switches all of it off.

**Believing the figures.** A territory's figure is only as good as the survey or estimate behind it (a remote area's survey
can under-report; the UN estimate for Zimbabwe's neonatal mortality is 33.7 with a range of about 22 to 50, and earlier
releases put it near 24). So `trust` (0 to 100, link key `trust`) pulls every local figure toward what is known one level up:
a territory toward its country's, a country toward the model's. A figure more than twice, or under half, its country's is
marked in the table (`far_from_country`), with the figure, its country's and its source in the tooltip. Every plan also carries
`check`: the same places valued at half trust, set beside the best plan for those figures. Near 100% the plan does not depend
on the figures being right; low, it leans on them, and the page says so.

The IGME loaders (national and subnational) keep the published 90% bounds (`ci_low`/`ci_high`, `extra.interval_level`), and
where a place has them they are carried through (`mortality.py`, `reliability.py`):

* A territory's own figure is used as it stands, however wide its interval. It is not pulled toward its country's: IGME's
  subnational figures come from a model that has already smoothed them, and pulling them again made a country's regions
  look alike (until December 2026 KC did this and MBW did not, so the two models used different newborn rates for one
  region). The interval shows as a range instead, so read a ranking of regions with it.
* Each row has a 90% range for its multiple (`multiple_low`/`multiple_high`) from the elasticity the model measures at the
  place (one extra model run), and the plan's `reliability` redraws every place's mortality within its interval (400 draws,
  a part shared by a country's territories, a part its own), rebuilds the plan each time, and reports the deaths averted
  at the 5th and 95th percentile, how much of the shown plan a typical redraw's own best plan contains (`overlap`), and per
  place the share of redraws it is chosen in (`p_in_plan`). No interval, no range: places without one are left as they
  were, and `reliability` is `null` when no place has any.
* **Levelling.** IGME's subnational estimates are benchmarked to the national estimate of their own release, which is later
  revised (Zimbabwe's current national series says 33.7 while its provinces' last model averages about 23). So a country's
  territories are scaled by `national / births-weighted mean` (`Baselines.level_factor`), which makes a territory-grain plan
  add up to the same country as the country grain. It needs every admin-1 unit of the country, each with its own figure and
  births (never a partial selection, never a country levelled on part of its territories), the row says "levelled to the
  country's current IGME figure (x1.05)" and a factor beyond 1.5 either way is said to be a large adjustment. The published
  figure is kept as `risk_raw`. Production has no bounds until the mortality loaders are re-run (`load_indicators --stage
  mortality`).

**Delivery cost by place.** The models price a person at one figure everywhere (Child Health Campaign $1.84 a child, Kangaroo
Care $60 a baby), and real delivery does not: the delivered Child Health Campaign opportunities in Nigeria cost near $0.80 a
child, and Kangaroo Care's three programmes $29 (Uganda), $42 (Nigeria) and $70 (Kenya) a baby, on a few hundred to five
thousand babies each. `observed.py` aggregates them by model and country from the Implementations ranking (spend over people
reached, pooled costs counted once). `cost_basis=observed` (the checkbox "Price from delivered programmes", MCP `cost_basis`)
moves a country's price toward the observed one by how much delivery stands behind it (one opportunity counts a third, ten
over 80%) and every row says both prices; the default stays the model's figure, because a small early programme's cost per
person is not its cost at a million. Wage-scaling the model's price by country was rejected: it is contradicted by these
actuals.

**The plan.** Give a target (`target=1000000`) and `market.plan` fills the places with the highest multiple first, each up to
the most that can be reached there (the `reach` dial), until the target is met, then reports the people, cost, deaths
averted, cost per death averted and the spend-weighted multiple of the whole, how far short the places fall if they cannot
give it, and what spreading the same people evenly would have averted instead. The limits (`scenario.PlanLimits`, one object so a new one is not a new argument through every layer) make it something a team can
run. **Ceilings** are declared once in `scenario.CAPS` (a `Cap`: link key, the baseline indicator, the words, the column): today
`max_conflict` (reported conflict deaths, UCDP, per 100,000 people a year; `ucdp.py`) and `max_remote` (the share of a place's
people beyond two hours' walk of care, MAP's travel-time surface x population). The plan, the link, the page's controls and
columns and the agent tool all read that list, so a new ceiling is one `Cap` and its baseline figure. A ceiling leaves out a
place above it, never changes a multiple, keeps a place Labs has no figure for (nothing says it is over), and the plan reports,
per ceiling, the value and how many places it left out. The other two: `min_place` leaves out any place that can give fewer people (and
counts them); and `max_countries` keeps to the countries the
best plan leans on most (the best plan is made, its countries ranked by the deaths they avert, and it is made again within
the first N); `countries_needed` says how many countries it takes to reach the target at all. The plan adds up by country, and
downloads as a CSV (`/labs/cea/market/plan.csv`, same link keys). A place with no model figures is never chosen.
`sizing.overall` is the headline the pages show across the programmes chosen.

On real data the best 1M-case Kangaroo Care plan is spread over 145 territories in 26 countries, but ten countries reach the
same million at 97% of its deaths averted: concentrating costs little, which is what the limits are for.

### Delivery outputs and a dollar target

Every market, row, plan, planned place and plan country carries `delivery` (`effectiveness/delivery.py`): treatments a
year, FLWs (CHC: working in a round) and FLWs across all rounds, LLOs, FLW-months a year, different people reached over 5
and 10 years, and dollars a year and over 5 and 10 years (a year's spend times the years). The rules are rows 31 to 40 of
the "Workforce estimates" tab of Shayoni's "Input sheet - workforce estimates and Country data"; its assumptions, each
with the Sheet's own label and cell, and the Sheet's own Nigeria results are vendored into
`effectiveness/data/workforce.json` by `effectiveness_vendor --from <connect-cea-models>` (`workforce_vendor.py`, which
refuses to vendor if a result formula is no longer the one Labs implements). Two differences, said on the page: people
reached are the market's own at the scenario's reach (the Sheet uses a flat 50% share), and CHC's treatments a year are
the scenario's `campaigns` input. FLWs and LLOs are rounded up per place and the places added, as connect-cea-models'
`market.js` totals are. Where the LLO Directory lists LLOs in a plan's country (`planning/llo_counts.json`, counts only),
the country says how many are listed and how many have used Connect beside how many are needed.

`budget=<dollars a year>` (`effectiveness/budget.py`) is the plan asked in dollars: the same order, ceilings and limits
as a people `target`, filled until the spend reaches the budget (`plan.budget`: spent, unspent, and what stopped it:
`budget`, `target` when a people target came first, or `capacity`). With several programmes each gets the budget.
"Spend $100M a year on CHC across Africa" is `cea_market_size(indicator="all", model="chc", budget=100000000)`.

### Scenario groups

A scenario is one answer; a **group** (`models.ScenarioGroup`, rules in `scenario_groups.py`) is the question the answers
belong to. It has a `question` (what we are trying to think about), a living `summary` (what the scenarios showed, what was
decided, what is open: written to be read cold by whoever continues) and its scenarios in order (`SavedScenario.group`,
`position`). A scenario can also say which one it was `derived_from`, so the group reads as a trail of single changes.

* **Navigate.** A saved scenario opened on Market size shows a header above its numbers: its group, "scenario
  2 of 6" with the ones either side, its note, what it sets (only what differs from the model as published), and a link to compare
  them. `groups/` lists the groups; `groups/<id>/` is the comparison page.
* **Compare.** `compare.py` (pure) sets the scenarios side by side: what each sets, what each gave (`compare.RESULTS`: deaths
  averted with its redraw range, cost, cost per death, the multiple, people, places, countries, steadiness, the people resting on
  a regional rate or on births far from the UN's), the change against a reference (the first, or `?ref=<id>`), the best of
  each result, and what differs in words from the scenario it was derived from. The headlines are computed by the sizing the pages
  use and cached under the data version and release, so a compare after a data load or a deploy recomputes.
* **Pick it up again.** Each scenario's headline is stored when the group is *re-baselined* (`groups/<id>/baseline/`, the
  page's button, `cea_scenario_groups rebaseline`, or `manage.py cea_group_report <group> --rebaseline`); a later compare shows
  every figure that has moved since, with what it was. The scenario notes say why each exists; the group summary is where
  decisions and open questions live, and it is the first thing to read.
* **Agents.** `cea_scenario_groups` lists groups and returns one with its comparison (far smaller than `cea_market_size` for
  the same scenarios), `cea_scenario_group_save` makes or updates a group (question, summary, `scenario_ids` in order),
  `cea_scenario_save` takes `group` and `derived_from`, and `cea_scenario_delete` deletes a scenario or a group (a group's
  scenarios are kept).
* **By country across these scenarios.** The group page's table (`groups/<id>/by-country/`, CSV at
  `groups/<id>/by-country.csv`; `scenario_groups.by_country`, shaped by `bycountry.of_group`): one row per country, a column
  group per scenario and programme headed with the programme and the scenario's short name, the best column per country,
  totals per scenario with the part that clears the bar, and numbered footnotes (below). A country a scenario does not size
  shows no figures there, with a note saying why. Each scenario is sized once for both this and the comparison (cached
  together).
* **Managing them on the pages.** The owner of a group can move a scenario earlier or later, remove it from the group, or
  delete it from the group page, and delete the group. On Market size, a saved scenario of yours has a Group selector
  (move into a group, a new one, or out) and a Delete button. Over HTTP a scenario's `PATCH` takes `group` (an id, or null
  to take it out; left out, it stays), and `DELETE` removes it.

### One row per country, footnotes, and the input register
* **`bycountry.py`** reshapes a sizing one row per country: `of_scenario` (a column group per programme; Market size and the
  Workspace show it under "By country" whenever a scenario has more than one programme, with "By place and programme" a
  click away; CSV at `market/by-country.csv?<scenario>`) and `of_group` (above). A country sized as territories adds them
  up, its multiple blended by spend; no number is worked out anew.
* **`footnotes.py`** is the one vocabulary (`KINDS`): below the bar, not valued (no model inputs), sized at country level,
  regional low-birthweight rate, published input estimates differ by more than 2x (naming the input and quoting each
  estimate, then the result across them: `sizing_hooks.disagreement`), births far from the UN's,
  partial counts, KC's single risk figure, far from its country's figure, a model input that is a fallback (median, admin
  data, a survey ten or more years old, an older survey because the newer one is not published), the baseline source or
  fertility figure missing, the scenario's inputs applied, not in a scenario, a scenario that cannot run, whole market not the plan. Each
  distinct note is numbered once per table and listed in full under it; a figure carries only its markers. Usage terms are
  not notes. A chosen input every column group shares (a group's common baseline method) is said once in the table's
  `caption` (`bycountry.shared_choices`), not as a note on each column. The page opens compact (per column group the
  multiple and deaths averted; people and cost stay in the CSV) when there are more than three column groups, keeps
  the reader's choice in the address (`?bc=compact|full`), and scrolls in its own box with the header row and the
  country column pinned.
* **`register.py`** is a country's input register: for each programme, every model input with the model's value, the value
  the scenario ran at, source, year, basis (`register.BASES`) and whether Labs changed it (and how), then the counts and where
  they come from. Where each place input came from is read from the specs' `input_sources` when they carry it, else from
  their free-text `notes`. Page `countries/<ISO3>/` (with a scenario's link, `?scenario=<id>`, or `?group=<id>` for every
  scenario of a group), linked from each country in the tables; `?format=json` and the `cea_country_inputs` tool return it.

### Speed

A scenario's answer is a few hundred milliseconds once `people.people_by_place` has resolved its places; that step (every
region, every measure) takes about seven seconds for all of Africa by country and is cached per release of the data and
code. `effectiveness/warm.py` makes it ahead of time for what each page opens on (Africa at each grain) and for what saved
scenarios ask; `tasks.warm_people` runs every ten minutes, so a deploy, a data load or a lapsed entry is repaired within
ten minutes and costs a few cache reads when nothing is missing. The places are kept 24 hours (`PEOPLE_TTL_SECONDS`),
longer than an answer, since a new release or load changes their key anyway. A group's "check against today's data" is
six such answers, so it is as fast as the cache is warm. `changeScenario` (the agent) waits for the new figures
(`scn.settled`) so it reports what the person now sees.

### The canopy agent on these pages

The group page and Market size carry the canopy panel (when an agent is ticked under Labs Admin › Canopy
agents). It can do what a person can, and it does it **in the person's own tab, through the same functions the buttons
call**, so there is one way to do each thing:

| Layer | File | What it holds |
| --- | --- | --- |
| Server rules | `saved.py`, `scenario_groups.py` | save, update, move into or out of a group, delete, arrange, re-baseline |
| Browser calls | `static/effectiveness/api.js` (`EffApi`) | one request per rule, one delete question, `reordered` |
| The page's operations | `scenarios.js` (`EffScenarios.current`), `group.js` (`EffGroup`), `scenario.js` (`scn.apply`), `workspace.js` (`EffPage`) | what each button does |
| The agent's actions | `agent.js` | thin: check the page, call the operation, say what happened |

`scn.apply` changes a scenario in the link's own words (the keys `params()` writes, the ones `cea_scenario_save` takes), so a
saved scenario, a pasted link and the agent all say it one way; `scenario.test.js` round-trips the contract link through it.
Page-action specs use canopy's `parameters` key (not `input_schema`, which canopy ignores). A delete always asks the person
in their tab first. The actions: `changeScenario`, `resetScenario`, `setMapColouring`, `selectPlace`,
`saveScenario`, `updateScenario`, `moveScenarioToGroup`, `createGroup`, `deleteScenario`, `moveScenarioInGroup`,
`removeScenarioFromGroup`, `editGroup`, `rebaselineGroup`, `deleteGroup`, and the moves `openScenario`, `openGroup`,
`compareAgainst`, `checkAgainstToday`, `highlightScenario`. Add an operation to the page first, then a thin action over it.

What the person is looking at reaches the agent as **page state** (`widget.provideContext`, pulled when a conversation opens, and
`widget.setPageState`, pushed on every change), not through an action. How to use the actions is
`effectiveness/agent_guidance.py`, returned by `cea_scenarios` / `cea_scenario_groups` to a canopy caller as the Data page's
`data_describe` does for its own; `test_agent_guidance.py` holds it to the actions `agent.js` registers.

### Saved scenarios

A person keeps a scenario under a name (`models.SavedScenario`, rules in `saved.py`, HTTP in `views/scenarios.py`, the
panel in `scenarios.js`, shared by Market size and the workspace). What is stored is the scenario's canonical link, never
the numbers, so opening one reads it with today's models; `saved_against` (the vendored model commit and each programme's
spec version) is how a scenario says "the models have moved since this was saved" (`models_changed`).

* Private until its owner shares it (the panel's Share / Make private button, or `PATCH` `{shared}`); a shared one is read and
  copied by every signed-in user, replaced, renamed (`PATCH` `{name}`) or deleted only by its owner. Someone else's private scenario is "not found", the same answer as one that does not exist.
* A name is per person. Saving a name you already have is refused (409) unless `overwrite`, and the panel asks first.
* Open one with `?scenario=<id>` on either page (any other key in the link then changes it); the address bar becomes the plain
  link at once. One that cannot be opened (not yours, or an input of a model that has gone) opens the default and says why.
* An agent has the same: `cea_scenarios` (list, or one by `id`, `run: true` to size it now) and `cea_scenario_save`
  (full tokens only, like the other tools that write; not in the restricted sets).

One evaluator, reached every way, so a number is the same wherever it appears. `engine` runs a model's own formulas
from its spec; `valuation` is GiveWell's value of a death, the benchmark and the bar, read from the specs; `result`
turns a run into a multiple and holds the one re-pricing formula (`reprice`); `explore` adds sensitivity;
`groups` places each input among the four that decide an answer; `market` sizes a market.

`implementation/` is split along its seams, each module one concern: `catalog` (which model values which delivery),
`reach` and `pooling` (what Pulse knows: people, places, where a cost-only opportunity's spend goes), `delivery`
(valuing one delivery), `totals` (roll-ups), `build` (the ranking), `pageview` (the page's own view, price, ranking and filters, and the scenario's dials on each row, pure), `page` (the view under a scenario),
`page` (the page's view of the ranking) and `detail` (one opportunity end to end).

The baseline is read through its public modules: `labs/indicators/query.py` turns a query string into a `Question` that
selects places, `access.py` is the page gate, `measures.py` and `bases.py` describe the indicators. Effectiveness never
imports the baseline's views. `people.py` is the one seam from a selection to people per country, shared by the Market
size page and the `cea_market_size` tool.

The boundary test keeps the layers apart, the core pure, and says which modules may read the baseline (`baseline.py`,
`places.py`, `interventions.py`, `people.py`, `views/market.py`).

## The pages

One menu on every page, in three groups (owner, 2026-12-15): **By program** (Results by country, CEA models, Rank
countries, What matters most), **Planning** (Compare programs, Market size, Deploy funding) and **Evidence** (Inputs and sources, Country data, Changes and feedback, Implementations, Investigation
tracker), with Guide, Model versions and Scenario groups beside them. The programme, the country and a draft version
follow the reader between Results by country, CEA models (programme only) and Inputs and sources. The site menu lists
the same pages in the same order; it and the page itself call Country data by its shared name, Health indicators.
`/labs/cea/` opens Results by country.

| Page | URL | What it does |
|---|---|---|
| **Results by country** | `/labs/cea/results/` | One programme's answer for one place (a country, the model's typical inputs, or one of the model's own cases), the inputs that move it most with where each comes from, the highest price that still clears the bar, every input and the full working. The programme's switches (what a visit includes, how it is delivered) are always at the top, as named choices (`explore.options`). A data source can be picked (`results.country_places`); CEA models then opens on the same one. Any input can be changed; the change is kept in the link. |
| **Rank countries** | `/labs/cea/rank/` | Every country for one programme, best first, under the data source picked (`sources.choices`), with the most each could cost and still clear the bar and twice the bar, and its lowest result across every published source Labs holds for it (`planning.every_source`), so the countries that clear the bar whatever the source are counted. |
| **What matters most** | `/labs/cea/matters/` | Each input at its low and high case, one at a time, at a country or the typical values. |
| **Compare programs** | `/labs/cea/compare/` | The programmes side by side in one country, with Market size's people, yearly cost and deaths averted. |
| **Deploy funding** | `/labs/cea/funding/` | One yearly budget shared by the programmes (`funding.py`): each country and programme pair is a place in ONE Market size budget plan (`budget.people_for` + `market.plan`), so it is funded best multiple first, up to a share of its people, and "most countries" keeps the countries the best plan leans on most, as on Market size. For one programme the plan is Market size's for the same budget (a parity test holds it). The page adds a lowest multiple, countries left out by hand and a smallest amount per country in dollars. Market size's own budget gives each programme the whole amount; this page shares it. |
| **Inputs and sources** | `/labs/cea/sources/` | One programme's inputs in the same groups as CEA models, at a country or the typical values, with filters (changed, country figures, our assumptions, old surveys, evidence not yet checked), a search and the Source and history panel; then **How Labs picks each input** (`#how-labs-picks`: newest survey across DHS and MICS, the two-years-newer rule, mortality via the data-source picker, labelled fallbacks, the published model's figures), linked from every country page's inputs table. |
| **Health indicators** | `/labs/indicators/` | The baseline's explorer: map, tiles and table of an indicator over places. |
| **CEA models** | `/labs/cea/models/` | Pick a model and change any input in one table, grouped as baseline, counterfactual, effectiveness, cost, then other assumptions. Each input has a switch for whether it is in the sensitivity; the page shows the spread of everything switched on together, and each group's. |
| **Implementations** | `/labs/cea/implementation/` | Every delivered opportunity, priced at what it cost, with a server-side what-if, filters and a By programme table; each opportunity has a page that links to CEA models set to it. |
| **Market size** | `/labs/cea/market/` | People in chosen places (default: everywhere with data) times each chosen model's cost per person per year, with the part where the model clears the bar, around a map: lenses (Market, Worth it, Plan) paint the places and a click opens a place's card. It took in the Workspace page (11 Dec 2026); `/labs/cea/workspace/` opens it, at territories when the link names no grain or saved scenario. |

Cost data and Donor reports are Pulse pages under Network. Malaria PMC was retired on 13 Nov 2026.

## Agent tools

An agent computes what the page shows, from the same code, and gets the page's link back:

- `cea_model_run`: a model at inputs you set, with the sensitivity (inputs switched on, grouped), scenarios, places.
- `cea_investigations`: the investigation tracker (below), with each Labs model's range worked out now and linked
  models' published figures, read-only.
- `cea_scenarios`, `cea_scenario_save`: save, list and open scenarios (above).
- `cea_market_size` with `model` takes the scenario's options too: `grain`, `target` (returns the `plan`), `min_place`, `max_countries`, `trust`, `dials`, `place_risk`. `models` + `by_country` returns the by-country table with its footnotes; so do `cea_scenario_groups(id, by_country=true)` for a group and `cea_scenarios(id, run=true, by_country=true)`.
- `cea_country_inputs(iso3, scenario_id | group_id | params)`: a country's input register (above).
- `cea_opportunities`: any selection of delivered opportunities with its roll-up (full tokens only).
- Costs paid outside Connect (from Intacct) reach every figure as reconstructed invoices: see [COSTS_LEDGER.md](COSTS_LEDGER.md).
- `cea_market_size`: Market size. With `model` it is the page's answer (the model's own price, run at each country's
  figures, with the part that clears the bar); without it, a unit cost you set.
- `indicators_*`: the baseline's own tools (list, select, methodology, admin_levels, compare_criteria, research).

## The investigation tracker and linked models

`/labs/cea/investigations/` lists every intervention the CEA team is investigating, in tiers: above the bar (Dimagi's
models, which Labs computes), pipeline, exploratory, linked external models, and not modelling for now. It renders
`effectiveness/data/investigations.json` (loader `effectiveness/investigations.py`); edit that file to change it,
citing the team note each entry rests on. A Labs model's range is never typed there: it is the model at its current
inputs and the low and high across the spec's own scenarios, worked out on every request.

A **linked** model is another organisation's published model we use instead of building our own (chlorine, PMC, SMC,
SQ-LNS). Labs holds its link, how the link was checked, and the publisher's own figure quoted with its units. It has
no formulas, so it cannot be run (`investigations.refuse_run`; the Models page and its API say why), and wherever it
shows it carries the label "GiveWell's model, linked; Labs does not compute it". The Models page lists the linked
models that have a published figure under the explorer.

The page is **public**, like the marketplace's calls for partners: the view has no login requirement. Owners and
internal notes (funder and deal context) show to signed-in people only.

## Applying the models to delivered opportunities

`effectiveness/implementation/` has no arithmetic of its own: it reads Pulse's data (approved works, costs) and hands
the rest to the core.

| Step | Where | Shared with |
|---|---|---|
| Where the visits were | `places.py`, on the shared placement core (`labs/admin_boundaries/placement.py`) | Pulse maps, the coverage check |
| The place's baseline | `baseline.py`, most local figure first, each with its source | the models page's country and place inputs |
| The model at that place | `result.evaluate`, which runs `engine` | the models page |
| Re-pricing at what it cost | `result.reprice`, the one formula | `evaluate`, and the what-if |
| A programme, partner or country | `implementation.totals.rollup` | the tiles, the programme table, the JSON, `cea_opportunities` |
| Test the answer's sensitivity | `explore.delivery_overrides`: the place inputs and a cost input chosen so the model's price equals the observed cost | the models page gives the opportunity's own multiple (tested to 1e-6) |

## Where the models come from, and how they stay current

The three models are Google Sheets their owner edits by hand; each is built from a builder in `connect-cea-models`, which
exports a `spec.json` Labs vendors. Labs reads no Sheet at run time.

1. **Check** (`manage.py effectiveness_check_sheets`): compares what each live Sheet's Model tab *computes*, cell by cell, with
   what the vendored spec computes, and names every difference. Exits 1 on drift. It checks results, not formulas or notes.
2. **Refresh** (`manage.py effectiveness_vendor --from <connect-cea-models checkout>`): copies the specs, records the commit
   and re-derives the per-country summary. The vendored commit and version show on every models page.
3. When the check reports drift, someone with the repo runs the refresh and opens a PR; the tests pin the Sheets' headline
   numbers, so a model change is seen in review.

A daily task (`tasks.check_model_sheets`, 06:12 UTC) runs the same check inside Labs, where the service account already is. On drift it logs an
ERROR (Sentry) naming the first few cells that moved, and the models page shows a one-line note until the specs are refreshed; a Sheet it cannot read fails the task.

**Automatic re-vendor.** ACE runs `scripts/cea_models_sync.sh` daily (a canopy schedule on ACE's runner, with ACE's own
GitHub access, because `connect-cea-models` is private and this repository holds no secret that can read it). It
fetches `connect-cea-models` main, runs the refresh, and when a spec, an evidence card, an input's history or the workforce file changed it
opens or updates one PR (`ace/cea-models-sync`) with auto-merge armed; CI runs the effectiveness tests, including the
one that proves Labs reproduces every spec's own results. After the merge ACE deploys Labs and checks the live version.
The drift check above is its other half: drift says the live Sheet differs from what Labs runs; the re-vendor brings
what is in `connect-cea-models` into Labs. A Sheet edit reaches Labs once it is in that repo.

### When a new model version arrives

The models change over time on purpose (MBW 1.1, Dec 2026, moved later children from 2.0 to 1.5 and the diarrhoea
effect from 16% to 12.6%, and every MBW multiple by about 40%). Labs is built so that a new version goes live without
anyone editing Labs, as long as Labs reproduces it:

- **The sync PR says what changed.** `effectiveness/model_changes.py` lists each model's version, every input whose
  value, type or source moved, and the headline multiples that move (median and biggest), for a person to check
  against the release.
- **Tests compare Labs with the vendored model, never with typed figures.** A test that checks a multiple runs the
  vendored model with the inputs under test (`x_at`), and one that checks a model value reads it from the spec
  (`engine.defaults`). A figure worked out on one version goes in a comment, labelled with that version. So CI fails
  only when Labs computes something the model does not, which is worth a person's time.
- **A stance's default is the model's own, whatever the version.** Its option sets nothing, and its label reads the
  value from the spec being shown ("The model's own (12.6%)"). The other options are fixed alternatives with their value
  in the label; one the model has since adopted says "the model now uses this" instead of an effect
  (`stances.Option.same_as_model`). *Enforced:* `test_every_default_is_the_vendored_models_own_and_says_its_value`.
- **Per-place rules use the model's own formula.** Richmond's rule for later children is the MBW spec's own formula,
  worked out with each place's fertility (`stances.later_richmond`); if a version changes the formula, change it here.

If the sync's CI fails, read the failing test's name: it says what Labs gets wrong. Fix Labs, not the test, unless the
test types a figure from one version (then make it read the vendored model, as above).

**Evidence cards.** The refresh also copies `connect-cea-models/evidence/{chc,mbw,kc,common}.json` into
`effectiveness/data/evidence/` (`effectiveness.evidence`). Every model input shows its card on the models page (in its
"Source and history" panel, `inputpanel.js`), in `cea_model_run` with `include: ["inputs"]` (`evidence`) and in the scenario pages' input metadata: what the
research found, why the model needs it, whether it holds everywhere and why, its sources, and the claims on it nobody has
checked yet (`to_confirm`), shown as **Not yet checked**.

**Input history.** The refresh also copies `connect-cea-models/history/<model>.json` into `effectiveness/data/history/`
(`effectiveness.history`): each change of an input's value, and each input added later, with its version, date, one-line
reason and its sources (text and link). The same panel shows the latest change and folds the earlier ones; *Changes and feedback* lists them
by version; `cea_model_run` with `include: ["inputs"]` returns them (`history`). The record is written in
`connect-cea-models` (`tools/input_history.py`), where the spec check fails until a changed value has a reason and a
source. If a value reaches Labs without one, Labs says so ("No reason recorded yet") and does not block the refresh.

### Live and draft model versions

*Live* is what `effectiveness/data/` holds and what every page serves. A *draft* is the models from another
`connect-cea-models` ref, kept beside live for review:

    manage.py effectiveness_vendor --draft mbw-30nov --from ../connect-cea-models --ref <branch or commit>
    manage.py effectiveness_vendor --draft mbw-30nov --remove

It lands in `effectiveness/data/drafts/<name>/` (specs, evidence, its own `SOURCE.json`) and is committed like live. Every
page and API that runs a model takes `?model_version=<name>` (the cea_ tools take `model_version`), and a page reading a
draft says so in a banner under the tabs. `/labs/cea/versions/?draft=<name>` (tool `cea_model_versions`) re-runs every
saved scenario of yours (or a group's, `&group=<id>`, linked from the group page) under live and under the draft, and lists
what the draft changes in the specs and which headline numbers move and by how much. A group cannot be re-baselined under
a draft. **Promoting a draft** is vendoring its ref as live (`effectiveness_vendor --from <checkout> --ref <ref>`) and
removing the draft, in one PR; there is no button.

### Frozen scenarios

A saved scenario that went to a funder can be **frozen** (`POST /labs/cea/scenarios/<id>/freeze/` with `{note, link}`, or
tool `cea_scenario_freeze`): it keeps the headline it gave then, under the live models, with the model version and commit,
in `saved_against.frozen` (no migration). The page that opens it shows the numbers as submitted, and when the models have
moved since, today's beside them with what moved. Its link cannot be replaced until it is unfrozen; its name, note,
sharing and group can change.

## Rebuilding it

The effectiveness layer keeps no numbers of its own except saved scenarios (a link and a name, `models.SavedScenario`). Every
figure on a page is computed from three things, and a rebuild is restoring them:

1. **The baseline** (`labs/indicators`): boundaries and indicator values. Restore a snapshot (`BOOTSTRAP.md`, about two
   minutes) or rebuild from source with `indicators_bootstrap`, which runs every stage in `labs/indicators/stages.py` in order
   (`--skip-heavy` for a refresh that leaves out the hours-long raster and quota-limited stages). That module is the one list
   of stages, what each needs and why; `load_indicators`, the bootstrap command and the table in `BOOTSTRAP.md` all read it,
   and `tests/test_stages.py` fails if a stage, a source or the table is added without the rest.
   What the sizing reads from it is `baseline.MEASURES_READ`, checked by `test_baseline_reads.py`: each must be registered and
   policy-governed, and none may be read unlisted.
2. **The models** (`effectiveness/data/*.json`, vendored from `connect-cea-models`): `effectiveness_vendor`.
3. **The code's own assumptions**, each named where it is made: `market.PLACE_RISK` (Kangaroo Care's risk scaling),
   `scenario.PlanLimits` (the plan's limits), `mortality` and `reliability` (how mortality's uncertainty is used).

Nothing else needs restoring. Computed answers are cached under `response_cache.data_version()`: a fingerprint of the data
(which `load_indicators` and the bootstrap start afresh on every run) **and of the release** (`settings.APP_RELEASE`, the
commit a deploy rolled out), so neither a reload nor a deploy can leave an answer made by older data or older code. The
people cache key (`market:people:vN`) also carries a version, kept only as a manual lever for a shape change that must not
wait for a deploy.

**The Models page reads a scenario link** (owner, 2026-12-04). `explore.link_state` reads the scenario pages' spelling
(`models=<model>`, the first one named; `i.<model>.<input>`; the listed inputs', baseline method's and range's keys)
and still opens the old `model=`/`i_<input>`; `explore.link_query` writes it, the one place a link to the page is built
(`views.models.link` makes it a URL for the opportunity page and `cea_model_run`; `models.js` and Market size's place
detail write the same keys, the latter carrying the scenario's `value_keys`). The explorer runs under the link's
values (`explore.inputs_under`: the listed inputs' model values beneath the ones typed in, and delivery confidence on the
headline, its sensitivity and its grid), so a scenario, an opportunity or an agent's answer opens there as it is.

**The scenario, by section** (owner, 2026-12-04). A scenario's inputs are organised by the CEA's sections, everywhere:
the model (`Scenario`), every page's settings, every description, the agent tools and this glossary. The sections,
in order (`describe.SECTION_ORDER`), and what each holds:

- **Programmes** (`Scenario.models`).
- **Places** (`Scenario.places`, `Places`): `indicator`, `threshold`, `iso`, `regions`, `grain`; `extras` are the
  baseline's own place keys a link carries.
- **Baseline** (`Scenario.baseline`, `Baseline`): the baseline method (`baseline_method`, `sources`, `baseline_year`:
  which published figures a place's mortality inputs rest on), Kangaroo Care's risk by place (`place_risk`) and how
  far to believe a place's own figures (`trust`).
- **Counterfactual** (`Scenario.counterfactual`): funging.
- **Effectiveness** (`Scenario.effectiveness`): delivery confidence, MBW effect size, later children with its
  repeat-enrolment share, the breastfeeding gap; and each programme's effect dial.
- **Cost** (`Scenario.cost`): how a person is priced (`cost_basis`); each programme's extra-cost dial and a market's
  `reach` or a delivery's `counted` dial.
- **Other** (`Scenario.other`): the bar and the ±% of the stated range (neither changes a figure).
- **Plan** (`Scenario.plan`): `target`, `budget`, `min_place`, `max_countries`, the ceilings.

Per programme, two kinds of input sit in a section each: the **dials** (`Scenario.dials`, `<model>_<dial>`; each
names its section in `scenario.DIALS`) and the model's own **inputs** typed in (`Scenario.inputs`, `i.<model>.<input>`;
each in the section the Models page lists it under, `groups.group_of`). Some inputs are set by choosing one of a
listed set of values instead of typing a number (`choices.CHOICES`: each names its section, its values, who raised
and who decided it); "home-based trials, 12.6%" is a value of an Effectiveness input, no different in kind from
typing 12.6%. Each has its own link key (`confidence=0.8`; an older link's `st.confidence` is still read).
`Scenario.values()` gathers the listed inputs, the baseline method and the range from their sections for the
functions in `choices` and `sources`; a page's state carries them as `values` (`value_keys` in its data), apart from
`extras`. `describe.SECTION_OF` gives every setting's section, most of it read from where the setting is declared.

Implementations adds the page's own **view** (`price`: actual or the model's; `rank`; the filters), never part of the
scenario. "Baseline" alone is the section; the place figures are `baseline.py`'s; the choice among published sources
is always "baseline method".

## Left to do

- Saved scenarios: rename and share/unshare without re-saving, versions, and a way to attach one to a proposal.
- Reachability as more than a ceiling (a travel time to the nearest facility by territory, road access); today the places differ by their own mortality and coverage
  figures (and optionally observed delivery cost), not by how hard they are to reach (conflict is a ceiling a plan can be held to, not yet a travel time).
- Give the
  workspace a Need lens, a Delivered layer, and region-level shapes (the models hold country figures, so a region's number
  would be an allocation of its country's).
- Price measles, vitamin A, nets and water from a model if the team builds one.

## See also

- `docs/ON_DEMAND_COMPUTE.md`: how to run an expensive external model (a simulation) from Labs. The malaria PMC explorer was the one consumer; it is retired and kept at the tag `archive/pmc-emod`.
