# IHME Development Assistance for Health (DAH) by recipient country

For the Connect Country Prioritization (2027) sheet (requested by Matt Theis, 2026-12-10). Downloaded from GHDx with
ACE's IHME account (ace@dimagi-ai.com) on 2026-12-10. The IHME GBD MCP does not serve DAH.

**Use `dah_by_country_2019_2023.csv`.** It comes from the newest release, *Development Assistance for Health Database
1990-2026, September 2026* (published 2026-09-24), in thousands of constant 2023 US$.

`dah_by_country_2018_2022_release2024.csv` is the same extract from the release named in the request, *Development
Assistance for Health Database 1990-2023* (published 2024-05-13), in thousands of constant 2022 US$. That release has
country-level recipients only to 2022, so its latest five years are 2018-2022. Keep it for traceability. Do not mix it
with the 2026 file: the 2026 release attributes far more money to named countries (2021 unallocated DAH: 16.1 bn in
the 2024 release, 1.3 bn in the 2026 release), so the same country-year is about 39% higher there.

No release has country-level estimates for 2024-2026. The September 2026 file has 2024-2025 rows only for
"unallocated/unspecified", and its user guide says country-level recipient data are not available after 2023.

## Columns

One row per country per year, 63 countries (the ISO3 list in `../ihme_gbd2023`) x 5 years.

- `iso3`, `recipient_country`, `year`
- `dah_total`: all DAH to the country
- `dah_rmnch` = `dah_rmh` + `dah_nch`
- `dah_rmh` and its program areas: `_fp` family planning, `_mh` maternal health, `_other`, `_hss_other`, `_hss_hrh`
  human resources, `_hss_me` monitoring and evaluation
- `dah_nch` (newborn and child health) and its program areas: `_cnn` nutrition, `_cnv` vaccines, `_other`,
  `_hss_other`, `_hss_hrh`, `_hss_me`
- `dah_from_gates`, `dah_from_usa`, `dah_from_other` (by source of funds; they sum to `dah_total`)
- `source_rows`, `preliminary_rows`: rows summed, and how many IHME marks preliminary

`manifest.json` lists the database code behind every column, the filters, file checksums and the licence question.

## Gaps

- Seychelles: no rows in any year (none in the database after 2013). Values are blank: missing, not zero.
- Mauritius 2019: no rows in either release. Values are blank. Read as no tracked DAH that year.

## Licence

IHME's data are free for non-commercial use. Dimagi is a for-profit B Corp, so internal strategy use is a question to
settle with IHME (as it is for `../ihme_gbd2023`). See `manifest.json`.

Rebuild: `python build_extract.py <IHME_DAH_DATABASE_*.CSV> <yy> <first year> <last year> <out.csv>`.
