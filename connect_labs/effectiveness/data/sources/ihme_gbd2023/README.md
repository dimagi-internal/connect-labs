# IHME GBD 2023 extracts for the CEA models

Pulled through the IHME GBD 2023 MCP (`https://gbdmcp.healthdata.org/mcp`, ACE's IHME account,
ace@dimagi-ai.com), starting 2026-12-02.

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
- Plus India and Pakistan (added 2026-12-02, Community Health RFI 2026 priority countries).
- Plus 16 countries for the Connect Country Prioritization (2027) sheet (added 2026-12-09): Algeria (DZA), Cabo Verde (CPV),
  Djibouti (DJI), Egypt (EGY), Libya (LBY), Mauritius (MUS), Morocco (MAR), Seychelles (SYC), Tunisia (TUN), Afghanistan
  (AFG), Nepal (NPL), Haiti (HTI), Bangladesh (BGD), Yemen (YEM), Myanmar (MMR), Papua New Guinea (PNG). That makes 63
  countries in every country file, with one exception: `mbw/non_exclusive_breastfeeding_exposure_2023.csv` has 57, because GBD
  publishes no 2023 rows of that slice for Ethiopia, Kenya, Nigeria, South Africa, India or Pakistan. Its latest year for
  them is 2022, in `mbw/non_exclusive_breastfeeding_exposure_2022.csv` (all 63).
- Files added on 2026-12-09 also carry an `iso3` column as the last column. Older files are joined on `location_name` /
  `location_id`.
- Numbers are copied from the tool's CSV output (unrounded there) to 3-4 significant decimals.

## Added for the 2027 prioritization sheet (2026-12-09)

New files, all 63 countries:

- `shared/u5mr_2023.csv`: national under-five mortality (5q0) per 1,000 live births, with 95% UI.
- `shared/population_2023.csv`: total population, all ages.
- `kc/lbw_share_2022.csv` and `kc/lbw_share_2020.csv`: share of live births under 2,500 g. `kc/preterm_share_2022.csv`:
  share of live births under 37 weeks. GBD publishes no single low birth weight or preterm prevalence, and nothing for 2023.
  It publishes 58 gestation x birthweight cells (shares of births, by sex, 2022 at the latest). The `*_share_*` figures are
  our sum of the cells under 2,500 g (30 cells) or under 37 weeks (38 cells), with the sexes weighted by GBD live births.
  They have no interval. The cells themselves are in `kc/lbwsg_bands_lt2500g_{2022,2020}.csv` and
  `kc/lbwsg_bands_lt37wk_2022.csv`. See `kc/manifest.json`.
- `kc/lbw_sev_2023.csv`, `kc/lbw_sev_2020.csv`, `kc/short_gestation_sev_2023.csv`, `kc/lbwsg_sev_2023.csv`: GBD
  summary exposure values. These are 0-1 risk indices, not prevalences.
- `mbw/non_exclusive_breastfeeding_exposure_2022.csv`: see above.

What the service did not provide (each is recorded in the folder's `manifest.json`):

- Exclusive breastfeeding as the DHS/MICS indicator: GBD publishes no exclusive category and no breastfeeding covariate
  (`mbw/manifest.json`).
- ORS coverage and vitamin A supplementation coverage: neither is a covariate the tool serves (`chc/manifest.json`).
- Low birth weight and preterm for 2023: not published. 2022 is the latest year.
