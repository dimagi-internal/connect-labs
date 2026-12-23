# Targeting submissions

Where an organisation says it could run a programme, area by area, how sure it is, and how
that changed over time. Requested by the owner, 2026-12-20. Code: `connect_labs/solicitations/targeting*.py`.

## What existed before

There was no first-class targeting model. Labs held:

- `OrgServiceAreas`: one flat list of admin areas per organisation ("where we work"),
  **replaced wholesale** on every save, with no programme, no grade and no history (only the
  geography link's own `GeographyLinkSave` log kept a one-line summary per save).
- `SolicitationResponse.service_areas`: a flat list per response, copied into `OrgServiceAreas`
  when the call had no area limits.
- The EOI's free-text "where do you work" and "how did you choose" answers, apart from both
  (`area_choice_classify` labels the latter data / need / other).

So "one EOI answer, then a refined round, per programme, with graded areas" could not be
represented: a second answer erased the first, and "unsafe" could not be said at all.

## The model

**`TargetingSubmission`**: one statement by one organisation about one programme.

| field                              |                                                                                                     |
| ---------------------------------- | --------------------------------------------------------------------------------------------------- |
| `org`                              | the `LabsOrg`                                                                                       |
| `programme`                        | a key from the vocabulary (`chc`, `mbw`, `kc`, ...); `""` = no programme in particular              |
| `source`                           | `eoi_response`, `followup_form`, `call_response`, `conversation`, `geography_link`, `service_areas` |
| `solicitation`, `response`, `link` | what it answers / came through (optional)                                                           |
| `submitted_by_name`, `entered_by`  | who said it; who typed it in when that is someone else (Dimagi staff after a call)                  |
| `submitted_at`, `created_at`       | when it was said; when labs recorded it                                                             |
| `supersedes`                       | the submission this one replaced as current (one-to-one)                                            |
| `note`, `synthetic`                | free text; invented for a simulation                                                                |

**`TargetingArea`**: one area of a submission: the stored area (descriptor + simplified outline,
as `service_areas.normalise` stores any area, any level), `grade`, `note`, `evidence` (a small
dict: population, access, workforce...), `carried` (copied forward, not said again).

### Rules

1. **Never overwritten.** A new submission for (org, programme) supersedes the current one; the
   old one stays. The **current view** is the newest submission nothing supersedes.
2. **Real and synthetic chains are separate**, so a simulation never supersedes what an
   organisation really said, and synthetic submissions never feed service areas.
3. **A submission is whole.** `carry_forward` copies the areas the new one does not mention,
   marked `carried`, so "Dinsoor is now not confident" need not restate twenty districts.
4. **Nested areas keep their own grades** ("Bay: not confident; Baidoa in it: confident").
5. **Grades come from a vocabulary**, best first, each with `works_here`. Defaults:
   working (works_here), confident, could_expand, not_confident ("Willing, not confident"),
   no_access, unsafe. An
   organisation running calls may replace it in labs Settings (`targeting.vocabulary`,
   organisation layer); `working` always stays. Programmes default to CHC, MBW, Kangaroo Care.
6. **Who:** an organisation's members, platform support and Dimagi staff read and write; anyone
   holding a usable _targeting_ geography link writes through it. Grades can be sensitive
   ("unsafe"), so reads are not public.

## Service areas become a derived view

`OrgServiceAreas.areas` is rebuilt after every real submission: the union of the current
submissions of **every** programme, keeping the areas whose grade `works_here`. The plain writes
(`org_service_areas_set`, the org areas page, a plain org link, a response's "where do you work
now") are themselves submissions for programme `""`, every area `working`. So every existing
reader (directory, response form, who-works-where, `org_service_areas_get`) is unchanged, and
every change is now history. Migration `0037` turns each existing `OrgServiceAreas` row into a
first submission (programme `""`, all `working`, dated `updated_at`); the areas themselves are
not touched.

One behaviour changes, on purpose: an area a programme submission grades `working` stays in the
service areas even if the plain list drops it, until that programme's next submission says otherwise.

## API

MCP atoms: `targeting_vocabulary`, `targeting_submit`, `targeting_history`, `targeting_current`
(by org, or every respondent of a call; `geometry: true` for a map or microplan),
`targeting_compare` (added / removed / regraded better or worse).
`geography_link_issue` gains `targeting: true` and `programme`.

## The map

A targeting link (`/solicitations/g/<token>/`, no login) asks which programme, then shows the
shared area picker with a grade list beside it: a grade per picked area (a native select, usable
on a phone), "set all to", an optional note per area, and, against the current submission,
"same as last time" / "changed: was X on <date>" / "new since last time" / "not in this answer".
Below, the history of submissions with what changed in each. As each area is graded, the map paints it
that grade's colour.

**One picker everywhere.** Every page where labs picks or shows areas uses the shared `AreaPicker`
(`static/labs/area_picker.js`, `templates/labs/_area_picker.html`): an organisation's areas, a
call's limits, the geography link, responses and round pages, microplans' add-wards-from-map
(folded in by #3780) and the targeting link and map. `labs/tests/test_one_area_picker.py` keeps it
that way. The plan editor (`microplans/review.js`) is the one host of the boundary layer that does
not have the finder yet.

## The targeting map

`/solicitations/targeting/map/?orgs=a,b` (or `?solicitation=<id>` for a call's respondents), with
`programme`, `synthetic=1` and a grade filter. Signed in; only organisations whose grades the reader
may see. Every current submission's areas are shown on the read-only shared picker, each painted its
grade's colour. Below the map are each organisation's areas, notes and what changed since its previous
submission. `targeting_current` returns its `map_url`.

A targeting layer on a saved map view (`docs/map-views.md`) draws the same current submissions beside other layers, with a display label per organisation.

## Asking for a call

Where an organisation can work is an input to choosing it, so a call can ask before it decides:

1. `targeting_call_need_map_set` gives the call a need map: a ranked layer of a saved map view
   (`docs/map-views.md`), never an internal one or one on a private map.
2. `geography_link_issue(targeting, answers_solicitation_id, synthetic?)` issues each invited
   organisation its link. The page shades the map by need and gives each picked place's need. It says
   the shade is a guide: need does not have to change an answer. When the need map covers one country the
   page is about that country: a search box, one large map and "Your places" beside it, with the list and
   the paste box closed underneath. Otherwise it asks which countries first.
   What is saved is a submission for that call (`TargetingSubmission.solicitation`).
3. `/solicitations/<id>/area-answers/` shows every answer together: places in order of need, a column
   per organisation, a grade in each cell, how many could work there, and a map shaded by that count (1, 2, 3 or more)
   or by need. An organisation counts with every grade but `no_access` and `unsafe`: willing but not
   confident is still 1. Places where none could work are named in one line under the table, never shown as 0. For the call's managers and Dimagi staff. `?synthetic=1` reads
   simulated answers (also shown when there are no real ones). `targeting_call_answers` returns the table.
4. `/solicitations/<id>/area-answers/form/` (`?org=<slug>`) opens the page an organisation fills in,
   signed in and without its private link; nothing there can be saved.

## Next

- Feed `targeting_current(geometry=true)` straight into `microplans_bulk_create_plans`.
- Turn an EOI's free-text area answer into a first `eoi_response` submission (AI-drafted, marked).
