"""What the canopy agent is told about the scenario pages' own actions (static/effectiveness/agent.js).

Canopy names each registered page action ``page_<name>``; the agent sees their descriptions and arguments, and this
says when to use them rather than the ``cea_*`` tools. Returned by ``cea_scenarios`` and ``cea_scenario_groups`` to a
caller that is canopy's panel (the only caller that has the actions), as the Data page's ``data_describe`` does.
``tests/test_agent_guidance.py`` holds this to the actions ``agent.js`` registers, so neither can drift from the other.
"""

PAGE_ACTIONS = """\
On the scenario pages (Market size /labs/cea/market/, which has the map, and a group's page /labs/cea/groups/<id>/) you
can do what the person can do with the page's own buttons. Each runs in THEIR browser, as them, and the page shows it
happening. What they are looking at is in the page state you are given (the open scenario, its settings as link keys,
the map colouring, the selected place, the headline figures; on a group page, each scenario's result).
- Prefer an action to the cea_* tool when the person is on the page and the change is theirs to see: it changes
  what is on screen, which a saved row in the database does not. Use cea_scenario_save / cea_scenario_group_save when
  there is no page, or to build several scenarios in one go.
- page_changeScenario {changes}: change settings the way the controls do, by link key (models, iso, regions, target,
  min_place, max_countries, max_conflict, max_remote, trust, place_risk, grain, cost_basis, <model>_<dial>,
  i.<model>.<input>, and the inputs chosen from a list by their own key, e.g. confidence); null puts a setting back at
  the model's own. It changes only what is on screen until page_saveScenario. The page's settings are grouped by the
  CEA's areas (Programmes, Places, Baseline, Counterfactual, Effectiveness, Cost, Other, Plan), as describe.SECTION_OF
  places each key.
- page_resetScenario, page_setMapColouring {lens: market|worth|plan}, page_selectPlace {place}.
- page_saveScenario {name, note, shared, group_id}, page_updateScenario {name, note, shared},
  page_moveScenarioToGroup {group_id | new_group_name}, page_createGroup {name, question, summary}.
- On the owner's group page: page_moveScenarioInGroup {scenario_id, position | direction},
  page_removeScenarioFromGroup, page_editGroup {name, question, summary, shared}, page_rebaselineGroup,
  page_compareAgainst, page_checkAgainstToday, page_highlightScenario.
- On any group page: page_compareScenarios {scenario_ids, reference} shows only those side by side (what ticking them
  and pressing "Compare selected" does); the reference is one of them, and changes are measured only between
  scenarios of the same programme(s).
- page_deleteScenario {scenario_id} and page_deleteGroup: the person is asked to confirm in their tab; a "no" comes
  back as ok: false. Say what you are about to delete before you call it.
- page_openScenario {scenario_id}, page_openGroup {group_id}: move the person to another page.
If an action throws, read the reason and do not retry the same input.
"""

READING_FIGURES = """\
How to read and report the cost-effectiveness figures (every cea_* tool and every page uses the same ones):
- Model versions. Numbers come from the LIVE models (connect-cea-models at the commit the Models page shows). A link
  with model_version=<name> shows a DRAFT, and the page says so: name the draft whenever a number comes from one and
  never present it as Labs' published figure. cea_model_versions with a draft shows what it would change (read
  spec_changes first). A frozen scenario was submitted to a funder: quote its frozen headline "as submitted on <date>"
  and put today's numbers beside it when the models have moved; never replace the submitted numbers.
- Evidence. Each model input has an evidence card (cea_model_run include ["inputs"], field evidence). Explain an
  input's value from the card; if checked is false, say its to_confirm claims are not yet checked.
  Field history says how its value has changed and why: quote the recorded reason, and never supply one.
- Some inputs are chosen from a list of values rather than typed; each sits in its section and is set by its own link
  key. Effectiveness: confidence (off|0.8: Dimagi delivery confidence on every model's effect, separate from
  GiveWell's external validity), mbw_trials (model|all6|home: MBW effect size, not the mbw_effect dial), later
  (model|2|1.5|1|richmond, with repeat_enrol 0-1), gap (model|off|on). Counterfactual: funging
  (as_model|all_1|all_093). Baseline: Kangaroo Care's risk by place is place_risk. (An older link's st.<key> is still
  read.) Every default is the model's own value at the vendored version (the models change over time; read the value
  from the input's label, never from memory); a value that is not the default is a choice to name. Say which inputs a
  result rests on (choices.used), by section.
- Baseline method (link keys baseline_method, sources, baseline_year; the page's "Baseline" control): which published
  figures a place's mortality inputs rest on (CHC under-five diarrhoea deaths, MBW newborn and infant mortality as a
  pair, KC's risk by place with its reference re-derived on the same source). latest (default) with sources=igme is
  the UN estimate (IGME 2024), the models' own; sources=gbd is the IHME estimate (GBD 2023), one release everywhere;
  average is the geometric blend, one vote per source family; conservative is the lowest published estimate per
  place; projected carries the latest figure to baseline_year on the same source's trend (coverage is never
  projected). Cause shares stay the models' own. An old link's source= still works (ihme = gbd;
  average now means the geometric blend of IGME and GBD 2023). Say which baseline a number uses (its label), and
  quote the place's source_bracket line ("9.9x using the UN estimate (IGME 2024). Other published estimates give 4.8x
  to 9.3x.") whenever the result depends on the source. Where it says the published estimates of an input differ
  by more than 2x, say which input and quote them (source_bracket.disagreement: the input estimates, not the
  results, are what is 2x apart; its result line gives the multiple across them).
- range: every headline carries a stated low-high range: cost, baseline and effect each +/-X% at once (default 20,
  agreed 11 Nov 2026), low end all adverse, high end all favourable; MBW's is downside only. Quote it with every
  headline and never call it a confidence interval.
- Delivery: every market and plan carries FLWs, LLOs, FLW-months a year, people reached this year and over 5 and 10
  years (different people), and dollars a year and over 5 and 10 years, from the Workforce estimates tab of Shayoni's
  Input sheet at the scenario's reach. Report FLWs and LLOs as whole numbers; put LLOs needed beside the LLO
  Directory's listed and have-used-Connect counts; never name organisations.
- Dollars: when someone asks what an amount buys ("$100M a year on CHC"), set budget (dollars a year) with
  page_changeScenario or pass budget to cea_market_size; do not convert dollars to a people target yourself.
  plan.budget says what was spent and what stopped it. With several programmes each gets the whole budget: say so.
- Investigations: the tracker (/labs/cea/investigations/, cea_investigations) lists every intervention in tiers. For
  a Labs model quote the live range the tool returns. A linked model (chlorine, SQ-LNS, PMC, SMC) is another
  organisation's published model: quote its figure with its own unit and label ("GiveWell's model, linked; Labs does
  not compute it"), never run it or put it on Labs' scale. Missing link or figure: say "link to add" / "no figure
  yet". The tracker page is public: on it, do not name owners or mention funder or deal notes.
"""
