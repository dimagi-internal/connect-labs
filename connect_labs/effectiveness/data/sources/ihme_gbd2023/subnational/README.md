# IHME GBD 2023 subnational extracts

GBD 2023's own estimates for the states and provinces it models in the CEA countries: Nigeria (37 states), Kenya (47
counties), Ethiopia (13 regions), South Africa (9 provinces), India (31 states and "Other Union Territories") and
Pakistan (7 provinces). `units.csv` lists every unit with its GBD `location_id`.

Pulled through the IHME GBD 2023 MCP (ACE's IHME account) on 2026-12-03, at Jonathan's request ("get all GBD stats at
all subnational levels we might want across the baseline indicators we care about for CHC, MBW and KC").

- Every file mirrors the country extract of the same name in `../<folder>/`: the same MCP tool and arguments, the same
  value columns (and derivations), for the units instead of countries. Columns: `country_iso3, location_name,
  location_id, year, <value columns>`.
- Units were passed by `location_id`, so names GBD shares across countries (Punjab in India and Pakistan, Niger,
  Somali, North-West) cannot be confused; every returned id was checked against `units.csv`.
- `<folder>/manifest.json`: one entry per file with the exact tool, arguments, rows and any units GBD does not publish
  (non-exclusive breastfeeding exposure: no Indian state).
- Spot checks against a fresh pull (2026-12-03): newborn and infant mortality and live births for 12 units in all six
  countries matched to the published precision; Kaduna and Kano under-five diarrhoea death rates match GBD's
  published 227.5 and 181.5 per 100,000.

How they are used: `effectiveness/sources.py` (`gbd_unit`, `_area_figure`). When a scenario's baseline method takes
GBD, a place that is one of these units (or a district inside one) is put on GBD's own figure for it, not on its
country's GBD-over-UN ratio laid on the UN estimate's state pattern. Every other place keeps the country rule.
