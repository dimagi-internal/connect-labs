# GiveWell worm burden, January 2022

`worm_burden.csv`: every "Worm burden adjustment" figure in GiveWell's cost-effectiveness workbook linked from
[SCI Foundation: Support for Deworming and Worm Burden Mapping (January 2022)](https://www.givewell.org/research/grants/sci-foundation-deworming-and-mapping-January-2022)
(Google Sheet `1jPdaecfcva53zDe5DTbqrkBk47PoGUiKbqk-gfzmt6w`, exported as xlsx; the same file connect-cea-models keeps in
`data/raw/givewell/`, SHA-256 `8ccf35f4a2a3adbe70d535ce309383a533844b54b722c7692c47832dc20f3768`). One row per area
figure: the tab (Deworm the World, END Fund, SCI Foundation, Sightsavers), its cell, the area as GiveWell names it, the
country, and the figure (the area's worm burden as a share of the Kenya trial's).

A country's figure is the mean of its areas (Nigeria's states, Cameroon's regions; Zanzibar kept apart from mainland
Tanzania, as the published CHC model keeps it), which is how connect-cea-models reads the same workbook
(`models/chc/model-page/make_country_data.py`, `worm_by_country`). Read by `effectiveness.labs_inputs.worm_table`.

Licence: CC BY-NC-SA 3.0 US (GiveWell). Labs keeps it for its own analysis; it is not republished.
