# Labs data: the Data page, its tools and its agents

`connect_labs/labsdata/`, at `/labs/data/`. A person asks questions of the Connect visit data they hold, in
SQL or in plain words, and can check every answer against the visits behind it. This page says how the parts
fit and why; the code says how each works. For users: [`user_docs/data-spaces.md`](../user_docs/data-spaces.md).

## One query

Every read is one validated SELECT (`validator.py`, `engine.py`), read-only and time-boxed with an empty
`search_path`. On AWS it runs on a Postgres login of its own, `labs_data_reader`, which row-level security
confines to the rows granted to that one statement (`reader_login.py`). What it can name:

| Relation | One row per |
|---|---|
| `visits` | visit, with every raw column and the full `form_json` |
| `p_<alias>` | row of one of the workflow's pipelines |
| `sem_<entity>`, `sem_indicators` | entity (whatever the program follows); indicator and grain |
| `t_<name>` | row of a table a space keeps (`kept.py`) |

`service.py` is the door for the page and the `data_*` MCP tools alike. Each result says where it came from
(`origin.py`) and leaves an audit event that holds a hash of the SQL, never the SQL.

## Data spaces: what a query may read

**Every read is over a space**, and only `spaces.py` makes one. `generate` makes an unsaved one from a
selection, resolved as the caller for that call (the plain Data page, a personal saved query). `open` opens a
saved one: the caller must hold every program and opportunity in it now, or it is `not_found`; then the space's
`audience`, which can only narrow that. Nothing is stored as a grant. `tests/test_spaces_gate.py` fails if a
view or tool takes a `space_id` without the gate, or anything else resolves ids.

What a space gives is its `access` (`access.py`): its opportunities, and every workflow that reads only those.
`data_describe` returns it, and the page's agent is held to it (`page_holds.py`). Changing a space's sources,
audience or managers is a manager's own click: no tool and no page action does it. Rules, routes, saved
conversations and page actions: [canopy-agent-panel.md](canopy-agent-panel.md) § Data spaces on the Data page.

Queries are saved, never their rows (`models.SavedQuery`). A saved table holds rows, and never outlives the
data it was built from.

## Where an indicator's number comes from

`sem_*` compiles the workflow's semantic registry, the same definitions its report uses
(`semantic_relations.py`). The values it starts from are read the quickest way that is known to be right:

1. **The pipelines' stored rows**, when a background check has worked out every value the query needs both
   ways and found them equal for every single entity (`stored_indicators.py`).
2. **The visits, with only the fields the query needs.**
3. **The visits, with every field.**

Over 60,000 visits the first takes about a second; the second one to five, by how many form fields the
indicators named read; the third longer still. `data_explain` (**Estimate** on the page) counts those fields and
says so before the query runs (`explain.IndicatorReads`; its constants are measured, so time them again after
changing how the indicators are worked out).

Things that are easy to get wrong:

- **A pipeline field and an indicator's value of the same name are two definitions.** The usual difference is
  time: a pipeline takes the *first value present*, the registry the value at the *earliest visit*. One entity
  that differs keeps the query on the visits. The fix is in the workflow's pipeline, which belongs to its
  owners: the page suggests fields, and only their confirmed click adds one (`pipeline_fields.py`).
- **The report hides small numbers; the Data page does not.** Below an indicator's `min_denominator` the report
  shows `n<20` where `sem_indicators` still gives the value, beside the denominator that says it is small. A
  percentage is a fraction there (`0.8`, unit `%`).
- **Two visits on one day.** A query takes them in visit-id order, so it always answers the same. A saved run
  takes whichever Postgres meets first, so the two can differ for an entity with two visits on its latest day.
- **A stored row is only as current as its pipeline's config hash** (`labs/analysis/utils.get_config_hash`).
  Anything that changes a stored value must be in it, or an edit keeps serving the old rows.
- **When unsure, read more.** A query given too few fields can run and answer wrongly, so whatever
  `stored_indicators.needs` cannot follow reads everything.

## The two agents

| | `labsdata` | `labsdata-nozdr` |
|---|---|---|
| Shown on the page as | Data agent | Data agent (synthetic) |
| For | production visits | generated synthetic data, and testing |
| Runs on | only sensitive-data runners, under an AI account with zero data retention | any runner |
| Conversations | sealed to the people in them | readable, so a test can check which tools it called |
| Rows it can see | those its page shows, once labs has ticked "Sensitive data" and canopy's signed statement clears that call | synthetic ones; for production, the structure of the forms and never a row |
| Offered when | the Data page is opened | every opportunity chosen is generated data, and `labsdata` is not available or `?assistant=synthetic` asks for it |
| Its instructions live in | its own repository, `labsdata` | canopy, as a **copy** of `labsdata`'s skill made by hand, which has to be copied again when that changes |

The page is not what keeps production rows from `labsdata-nozdr`: every `data_*` call is held to the caller's
own clearance (`service.agent_sees_sensitive_rows`, `mcp/server.py:policy_denial`), and it has none. Which
agents labs shows, and the sensitive-data rules in full: [canopy-agent-panel.md](canopy-agent-panel.md).

**What both are taught about the data is in `guidance.py`**, which `data_describe` returns. Change it there and
both agents, and anyone on the labs MCP, have it on their next question.

## De-identified exports

A saved space's dictionary (`dictionary.py`) keys every field by form path and deliver unit. A scan a person
starts stores paths, counts and kinds, never values. A field leaves only once a manager has reviewed it, and
case fields are held to what they are computed from (`lineage.py`). An export (`exports.py`) refuses a field the
dictionary does not know, applies the `labs/deid` transforms, checks its own output, and can be downloaded for 7
days once a manager other than the requester signs it off. Design:
[2026-10-26-deidentified-exports-design.md](superpowers/specs/2026-10-26-deidentified-exports-design.md).

## On the screen

`static/labsdata/data.js` is the page: the selection, the canvas and running a query. It puts the `data_*.js`
files beside it together (`page`, near its end), each one area of the page; the page actions, which return no
rows, are in `data_actions.js`. A saved query's chart is drawn
by `static/labsdata/result_chart.js`, which the results card shares (`mcp/ui/__init__.py` inlines it): change a
chart in one place.

## Checking a change

`tools/data_chat_eval` (its README says how): `fast` times the page's queries and compares their answers, and the
chat scenarios ask the synthetic agent real questions and grade the answers.

## Design notes

[The agent](superpowers/specs/2026-10-22-labsdata-agent-design.md),
[how labs asks canopy which agents it allows](superpowers/specs/2026-10-22-canopy-site-agents-api-design.md),
[data spaces](superpowers/specs/2026-10-24-data-spaces-design.md),
[indicator tables](superpowers/specs/2026-12-10-semantic-relations-design.md),
[saved tables and held pipelines](superpowers/specs/2026-12-10-kept-tables-and-held-pipelines.md).
