# IHME Local Burden of Disease estimates on Labs' boundaries — INTERNAL TESTING ONLY

**Licence: internal testing only.** Owner decision, Jon (Jonathan Jackson), 19 Dec 2026, on the "Unify CEA" thread:
*"we do have a way to download from IHME that we've already been doing, continue doing that we are only using it for
internal testing."* The files are IHME's, downloaded from GHDx signed in as ACE's IHME account (ace@dimagi-ai.com, the
account the GBD 2023 extracts in `../ihme_gbd2023/` were pulled with) under IHME's Free-of-Charge Non-commercial User
Agreement. That agreement does not let us give others the ability to download IHME data or build a similar dataset
without IHME's written permission. So, in Labs:

- every row carries `License.IHME_INTERNAL` (`labs/indicators/models.py`, in `NON_COMMERCIAL` and `INTERNAL_ONLY`);
- the rows are kept out of the indicator export's source list and the published snapshot (`export.py`,
  `snapshot.py`); the indicator explorer cannot select them (they have their own `lbd_*` codes, not targetable);
- nothing presents them as cleared for external use. A CEA figure a scenario chose them for (survey rule "most
  confident" or "blend") names the release with "internal testing only".

Source line IHME asks for: *Source: Institute for Health Metrics and Evaluation. Used with permission. All rights
reserved.*

## What is here

`lbd_on_geoboundaries.csv.gz`: one row per place, indicator and year. Columns: `iso3, admin_level, shape_id
(geoBoundaries shapeID), shape_name, indicator, year, value, lower, upper, cells, weight`. 36,004 rows, 52 African
countries, geoBoundaries ADM0 (311), ADM1 (4,337) and ADM2 (31,390) as built on 2 Nov 2026. Labs loads the rows whose
place it owns (`labs/indicators/sources/ihme_lbd.py`, stage `ihme_lbd`).

| indicator in the file | Labs code | release (GHDx record) | year | unit |
|---|---|---|---|---|
| `nmr`, `imr`, `u5mr` | `lbd_nmr`, `lbd_imr`, `lbd_u5mr` | LMIC Neonatal, Infant and Under-5 Mortality 2000-2017 (DOI 10.6069/9ABZ-XG84) | 2017 | per 1,000 live births |
| `ors_coverage` | `lbd_ors_coverage` | LMIC Oral Rehydration Therapy Coverage 2000-2017 (DOI 10.6069/MDRR-2A80) | 2017 | % of children under 5 with diarrhoea given ORS |
| `u5_diarrhoea_mortality` | `lbd_u5_diarrhoea_mortality` | Global Under-5 Diarrhea Incidence, Prevalence and Mortality 2000-2019 (DOI 10.6069/GZ76-SE92); Nigeria: Africa 2000-2015 (DOI 10.6069/RF7K-QQ39) | 2019 (Nigeria 2015) | deaths per 100,000 children under 5 a year |
| `exclusive_breastfeeding` | `lbd_exclusive_breastfeeding` | Africa Exclusive Breastfeeding Prevalence 2000-2017 (DOI 10.6069/KD0H-1M75) | 2017 | % of infants under 6 months |

## How it was made

1. Downloaded on 19 Dec 2026 from `https://ghdx.healthdata.org/sites/default/files/record-attached-files/<file>.zip`,
   signed in to GHDx as ACE's IHME account (IHME's Azure B2C sign-in; credentials `IHME_GBD_EMAIL` /
   `IHME_GBD_PASSWORD` in ACE's vault). Rasters: `Q_{NEONATAL,INFANT,UNDER5}_{MEAN,LOWER,UPPER}` and
   `D_{NEONATAL,INFANT,UNDER5}_MEAN` (LMIC U5M), `ORS_PERCENT_{MEAN,LOWER,UPPER}` (LMIC ORT),
   `MORT_RT_{MEAN,LOWER,UPPER}` and `MORT_CT_MEAN` (Africa diarrhoea), `PREV_{MEAN,LOWER,UPPER}` (Africa EBF); plus
   IHME's own ADM1 tables to check against. The IHME GBD MCP serves GBD, not LBD, so GHDx was the route.
2. geoBoundaries gbOpen ADM0-2 (CC BY 4.0, the simplified geometry) for every African country Labs covers.
3. `scripts/lbd_aggregate.py ras gb out.csv`: for each place, the population-weighted mean of the surface's cells
   whose centre is inside it (all cells it touches, for a place too small to hold a centre), at the latest year.
   Weights from LBD's own layers, as `malaria_atlas.py` does with MAP: births = under-five deaths / probability of
   death (mortality, breastfeeding and ORS), children = diarrhoea deaths / death rate (diarrhoea). Lower and upper are
   the same weighted mean of the lower and upper surfaces: cell intervals are not independent, so the place's interval
   is conservative (wide).

## Diarrhoea deaths: the 2019 release, and why Nigeria keeps 2015 (19 Dec 2026)

The Global 2000-2019 diarrhoea release has no data files on GHDx itself: its info sheet links IHME's cloud share
(`https://cloud.ihme.washington.edu/s/RaFCk3p7qyNNSPT`, public), which holds the rasters and IHME's admin CSVs. Used:
`5 - Mortality [GeoTIFF]/1 - Under 5/IHME_GLOBAL_DIARRHEA_2000_2019_MORT_RT_A1_S3_{MEAN,LOWER,UPPER}_Y2020M08D31.TIF`
(both sexes, band 20 = 2019, a rate per child a year). It has no count layer, so places are weighted by births (LBD's
2017 under-five deaths over probability of death). Checked against IHME's own 2019 table for Benin's ten departments:
4.9% above IHME's on average (Zou 103.5 here, 104.1 IHME; Plateau 141.6 against 113.7, the outlier).

**Defect in IHME's files:** for Nigeria, Pakistan and the Philippines the 2019 release's mortality, incidence and
prevalence files carry identical values (Nigeria 2019: 0.0270 in all three, against 0.0013 for Benin's mortality),
and Nigeria's mortality raster carries the same prevalence-scale values (about 0.035 per cell near Kano). So Nigeria
keeps the Africa 2000-2015 layer (2015), which matches IHME's own Nigerian state table (Kano 357 per 100,000 here,
355 IHME). The LMIC 2000-2017 release's share (`https://cloud.ihme.washington.edu/s/fGpEZwJetEJjdxG`) is the same
estimates two years shorter.

**Newer releases checked** (GHDx "Local and small area estimation" catalogue, 40 records, 19 Dec 2026): newborn, infant
and under-five mortality and ORS end in 2017 (plus a Senegal, Mali and Sierra Leone ORS release to 2018). Global
exclusive breastfeeding 2000-2019 is listed, but its record offers only codebooks to ACE's account and its info sheet
links no data share, so Labs still holds the Africa 2000-2017 breastfeeding release.

## Checked against IHME's own tables (Nigeria, 2017; 2015 for diarrhoea)

IHME publishes its own ADM1 aggregates (on its boundaries, not ours). On Nigeria's states:

- neonatal mortality: Kano 50.49 here, 50.49 IHME; Kwara 28.69, 28.73;
- diarrhoea deaths (Africa 2015 release): Kano 357 per 100,000 here, 355 IHME;
- exclusive breastfeeding: Kano 7.67%, 7.68%;
- ORS: 1.7 points below IHME's on average over 35 states (at most 5.5; Kano 32.7% against 35.7%), inside the interval
  (Kano 15-54%). ORS's count layer is rounded to whole children; weighting by it ran 2.2 points low, by births 1.7.
  The rest of the difference is unexplained: read ORS here as IHME's figure less about two points.

## What Labs does with them

They are a second, modelled candidate beside the one survey Labs holds per place (`effectiveness.labs_inputs.choose`;
`baseline` recipes): ORS and exclusive breastfeeding at country and region level. "Newest" (the default) is the
newest SURVEY and never takes them, so no default figure moved; "most confident" and "blend" may. The mortality and
diarrhoea-death figures are loaded and held but no model input reads them yet.
