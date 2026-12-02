# IHME GBD 2023 extracts for the CEA models

Pulled through the IHME GBD 2023 MCP (`https://gbdmcp.healthdata.org/mcp`, ACE's IHME account,
ace@dimagi-ai.com), starting 2026-12-02. Licence: IHME's free tier is non-commercial; Dimagi is in
licence discussions with IHME (Jon, 2026-12-01). Do not publish these figures outside Dimagi until
that is settled.

Citation: Institute for Health Metrics and Evaluation (IHME). Global Burden of Disease Study 2023.

## Layout

- `shared/` — measures more than one model uses (newborn mortality, infant mortality, live births).
- `kc/`, `mbw/`, `chc/` — measures one model uses.
- `<folder>/manifest.json` — one entry per file in that folder: the MCP tool, its exact arguments, the GBD measure, year,
  units, which model input it informs, and the date pulled.

## File conventions

- One CSV per measure and year (or year range): `<measure>_<year>.csv`.
- Columns: `location_name,location_id,year,<value columns>`. Values are GBD's published means; where
  GBD publishes a 95% uncertainty interval it is kept as `<col>_lower` / `<col>_upper`.
- Combined sexes (`both`) is GBD's own both-sexes estimate, not an average of male and female.
- The 45 sub-Saharan countries the CEA specs cover (spec `places`), by GBD name.
- Numbers are copied from the tool's CSV output (unrounded there) to 3-4 significant decimals.
