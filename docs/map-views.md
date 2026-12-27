# Map views

A **map view** is a saved, named map of layers at `/labs/maps/<slug>/` (all of them at
`/labs/maps/`), drawn read-only on labs' one area picker (`static/labs/area_picker.js`). It
is not a separate map component. Each layer can be switched on and off, has its own legend,
is marked **Real** or **Simulated**, and says where its figures come from. Requested by the
owner, 2026-12-20, so that one map can carry a country's need, applicants and campaign
targeting together. Code: `connect_labs/map_views/`.

## The model

`MapView`: `slug`, `title`, `description`, `country` (ISO alpha-3), `layers` (JSON),
`visibility` (`signed_in`: anyone signed in to labs; `private`: its owner and Dimagi staff),
`owner`, `updated_by`.

Anyone signed in may create one. Only its owner and Dimagi staff
(`utils.dimagi_user.is_dimagi_staff`) may change it.

## Layers

Every layer has these fields:

- `id`: lower-case. It is also the key in `?layers=`.
- `kind`
- `title`
- `provenance`: `real` or `simulated`. Required, and shown as a badge.
- `source`: the citation line.
- `note`
- `visible`: whether the layer is on when the page opens.
- `internal`
- Optionally `opacity`, `line` (outline width) and `line_colour`.

There are four kinds. Nothing in any of them is specific to one country.

| kind                     | what it draws                                                                                                                                                                         | its data                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                             |
| ------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `areas`                  | admin areas, by `category` (`style: categorical`, `categories: [{key, label, colour, note}]`) or by numeric `value` (`style: choropleth`, `scale: {label, palette, format, breaks?}`) | inline. Each area is exactly as `solicitation_area_search` returns it, plus `label`, `tip` and `cite` (that value's citation; `source` on an area is its boundary source)                                                                                                                                                                                                                                                                                                                                            |
| `targeting`              | the current targeting submissions (`docs/targeting-submissions.md`) of named organisations for one `programme`, real or `synthetic`, each area painted its grade's colour             | read live. `orgs: [{org, label}]`: the label ("Baidoa partner") is shown wherever the layer names the organisation, so a map that leaves labs need not name partners                                                                                                                                                                                                                                                                                                                                                 |
| `respondent_area_counts` | how many organisations that answered a call (`solicitation`) say they work in each area                                                                                               | inline `areas` with a `count` each (counted by an agent from the answers, when most respondents gave no structured areas), else counted live from the respondents' current targeting and `OrgServiceAreas`                                                                                                                                                                                                                                                                                                           |
| `microplan_work_areas`   | the work areas of microplans (`program_id`, `plan_ids`), coloured covered / partly / not reached                                                                                      | read live through the microplans data access, as the reader. `coverage` maps a work-area id (or `plan:wa`) to `covered` / `partly` / `not_reached`, or to a share from 0 to 1 (0.8 or more is covered). Without it, the work area's own `coverage` property is used. `plan_ids` may be empty until the plans exist. `coverage_by_day` (`YYYY-MM-DD` -> that same mapping as it stood at the end of that day) adds a day picker, so one map shows a campaign filling in; an area a day leaves out has no coverage yet |

Choropleth bands come from `breaks` when given. Otherwise they are quantiles of the values,
up to 5 bands, from one of the sequential palettes `orange`, `blue`, `purple` or `green`.
The legend counts the areas in each band.

**Figures from the indicator store.** A choropleth may name an `indicator` (a code from
`indicators_list`) instead of giving each area a `value`, and a column may name one instead of being
filled from `facts` (`{indicator: "malaria_incidence", format: "integer"}`; its label defaults to the
indicator's). Each time the layer is drawn, listed or shown as a call's need, the figures come from
labs' indicator store (`labs/indicators`), so loading a new release changes the map and nobody copies
numbers (`map_views/stored.py`).

- The source line is built from the stored rows; a `source` on the layer is added after it.
- An area with no stored figure is grey, counted as "No data" in the legend, left off the ranked list
  and named under the layer. It is never zero.
- A figure is read for the area's own boundary, and for a first-level region also from the
  geoBoundaries region of the same name, where most indicators are held. A figure for a wider place
  is never used for a smaller one.
- Values typed on a layer that names an indicator are not kept. Other layers are unchanged.

**Ranked lists.** A choropleth with `ranked: true` is also written out beside the map, highest value
first: rank, place, value, then up to six further `columns` filled from each area's `facts`, with the
layer's `reasons` (why this figure, why this source) above and its source below. It is how a map of
need states its ranking and its grounds. A call can show one to the organisations it asks where they
could work (`docs/targeting-submissions.md`, "Asking for a call").

An area's outline is resolved once, when the layer is saved (`service_areas.normalise`, one
area at a time, so a region and a district inside it can sit in the same layer).

## Who sees what

- **Internal layers are filtered per reader at render time**, on the page and in
  `map_view_get`. They are never filtered at save time.
- **`respondent_area_counts` is always internal.** It is drawn only for someone who may read
  the call's responses: the call's managers, or a directory round's readers
  (`layers.may_read_responses`).
- **It shows counts, never names.** A names-by-area list appears only with
  `names_list: true`, only for those readers, and is collapsed by default.
- **Any other layer marked `internal` is Dimagi staff only.**
- **A reader who may not see a layer does not get it at all.** The page says how many layers
  were left out, and `map_view_get` returns `{id, kind, title, withheld: true}` for each one.
- **A targeting layer shows only organisations whose grades the reader may read**
  (`targeting.may_read`).
- **The page is `no-store`.** It is drawn per reader.

## The page

- **`?layers=fms,need`** chooses which layers are on, and the address follows the
  checkboxes (`static/labs/map_view.js`). A deck can link to exactly one state of the map.
- **`?at=lat,lng,zoom`** opens the map at a place (`?at=3.1144,43.6485,15`), and moving the map
  writes it. Use it to link to a town's microplan work areas, which are too small to see when
  the whole country is framed.
- **`?day=YYYY-MM-DD`** shows a microplans layer with `coverage_by_day` as it stood that day (a day with
  no record shows the last one before it). Without it, the last day.
- **`?present=1`** (or `?print=1`) hides labs' chrome, the page's own text and every layer that is off, leaving the
  title, the map and the layer panel, for a screenshot.
- **Hovering an area shows its name and tip.**

The picker draws the layers: `AreaPicker.create({layers: [...]})` on a read-only map gives
each layer its own source and fill, line and point layers, and returns
`setLayerVisible(id, on)`. `labs/tests/test_one_area_picker.py` lists the page among the
pages that show areas on the picker.

## API

The MCP atoms are:

- **`map_view_set`** creates or changes a view. By default `layers` replaces the whole list.
  With `merge: true`, each given layer replaces the one with its id and new ids are appended.
  `remove_layers` drops ids.
- **`map_view_get`** returns a view's layers as stored, with their outlines only with
  `geometry: true`. `summary: true` gives sizes in place of long lists; `layer` reads one layer.
- **`map_view_list`**

Each returns the page `url` (and `print_url`).
