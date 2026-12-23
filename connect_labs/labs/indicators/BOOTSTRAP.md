# Bootstrapping the targeting dataset

Everything needed to recreate this from an empty database — on a new machine, a
different user account, or the deployed environment.

There are two paths, and the fast one is almost always right.

**Restore a snapshot (~2 minutes).** A 45 MB ZIP in Drive holds every boundary
and every indicator value. Restoring it produces a database identical to the one
it was exported from — same counts, same values, same answers — without a single
API call.

**Rebuild from source (30-45 minutes).** Re-fetches everything from the public
APIs. Needed to _make_ a snapshot, or to pick up newly published data. Not
needed to stand up an environment.

Prefer the snapshot. Rebuilding is not just slower: WorldPop enforces an
undocumented daily quota per client, so a second environment re-fetching what a
first already has can exhaust it for both.

---

## Prerequisites, either path

Assumes the repo is checked out and Postgres/PostGIS is running (`inv up`).

### The three things a worktree lacks

`make` targets handle these, but they are worth knowing because each fails in a
way that does not name its real cause:

| missing                                             | symptom                                           |
| --------------------------------------------------- | ------------------------------------------------- |
| the venv (it lives in the main checkout)            | `pytest: command not found`                       |
| `.env` (untracked, so absent — or stale, see below) | `ImproperlyConfigured`, or a silently missing var |
| `GDAL_LIBRARY_PATH` / `GEOS_LIBRARY_PATH` on macOS  | "Set the GDAL_LIBRARY_PATH environment variable"  |

`make manage` and `make test` resolve all three. Use them rather than calling
`python manage.py` directly.

### A worktree's `.env` is a copy, not a link

`make manage` links `.env` from the main checkout **only if the worktree has
none** (`if [ ! -e .env ]`). Tools that create worktrees — emdash does — seed a
real copy, so the link never happens and the two files drift silently: a
variable added to the main checkout is simply absent here, and the app degrades
without saying why.

So check the `.env` you are actually running against, not the one you edited:

```bash
grep MAPBOX_TOKEN .env || grep MAPBOX_TOKEN "$(dirname "$(git rev-parse --git-common-dir)")/.env" >> .env
```

Django reads `.env` once at startup, so **restart `runserver`** afterwards; the
autoreloader watches Python files and will not pick the change up on its own.

### `.env` needs a Mapbox token

The map renders nothing without it, and the failure is quiet — the page loads,
the table works, the map is an empty box saying `MAPBOX_TOKEN is not
configured`. That message is the symptom of the `.env` drift above at least as
often as of a genuinely missing token.

It is a public `pk.` token, and it lives in three places. In the deployed
environment it is an ECS **secret**, not a task-definition environment variable,
which is the copy to trust:

```bash
aws --profile labs secretsmanager get-secret-value \
  --secret-id labs-jj-mapbox-token --query SecretString --output text
```

`op read "op://Employee/Connect Labs .env/MAPBOX_TOKEN"` reaches the same token,
but only from an account with the `Employee` vault — an agent service account
has its own vaults and will fail with "isn't a vault in this account".

### Front-end bundles

`connect_labs/static/bundles/` is gitignored, so a fresh checkout has no
Tailwind and every labs page renders as unstyled HTML:

```bash
npm ci
inv build-js
```

### Migrations

```bash
make manage CMD="migrate indicators"
```

---

## Fast path: restore a snapshot

```bash
make manage CMD="indicators_import --from-manifest"
make manage CMD="indicators_status"
```

`--from-manifest` reads the Drive file id pinned in
[`fixtures/snapshot.json`](fixtures/snapshot.json).

It needs `LABS_SYNTHETIC_GDRIVE_SA_KEY` — the same service-account key the
synthetic fixtures use. On the deployed environment it is already in the task
definition. Locally it is not in `.env` by default; it lives in Secrets Manager,
so fetch it with the `labs` AWS profile:

```bash
echo "LABS_SYNTHETIC_GDRIVE_SA_KEY=$(aws secretsmanager get-secret-value \
  --profile labs --secret-id labs-jj-synthetic-gdrive-sa-key \
  --query SecretString --output text)" >> .env
```

`.env` is gitignored. If you would rather not keep a service-account key on
disk, pass it for the one command instead:

```bash
LABS_SYNTHETIC_GDRIVE_SA_KEY="$(aws secretsmanager get-secret-value --profile labs \
  --secret-id labs-jj-synthetic-gdrive-sa-key --query SecretString --output text)" \
  make manage CMD="indicators_import --from-manifest"
```

With no credentials at all, restore from a file someone hands you:

```bash
make manage CMD="indicators_import --path targeting-snapshot-20260828-1440.zip"
```

Import is idempotent and upserts on natural keys, so it is safe to re-run, safe
to interrupt, and safe against a database whose primary keys differ from the
exporter's. Re-running an updated snapshot over an older one corrects the values
in place.

### Publishing a new snapshot

After a load that adds or corrects data:

```bash
make manage CMD="indicators_export --to-drive 1cXbkUDjoE539aG3BOMtIh67r2ROde9sn"
```

That folder is `targeting-snapshots`, under the same Drive parent the synthetic
fixtures use (`LABS_SYNTHETIC_GDRIVE_PARENT_FOLDER_ID`). The Drive filename is
always `targeting-snapshot-<date>-<hhmm>.zip` regardless of the local `--out`
path. It carries the time as well as the date because a same-day republish —
which is what correcting a load looks like — would otherwise put two files in
the folder under one name.

Then pin the returned file id, `created_at` and counts in
`fixtures/snapshot.json` **in the same commit**, so the pointer and the data
cannot drift apart. Trash the superseded file rather than leaving two in the
folder — the pinned id is authoritative, but a stale sibling is an invitation to
restore the wrong one.

### What a snapshot is

| member           | holds                                                      |
| ---------------- | ---------------------------------------------------------- |
| `manifest.json`  | counts, licences, SHA-256 per member, coordinate precision |
| `values.csv`     | every indicator value with its full provenance — 0.9 MB    |
| `boundaries.csv` | boundary attributes, indexed into the geometry             |
| `geometry.bin`   | the polygons as concatenated WKB — the other 44 MB         |

Checksums are verified on import; a corrupt or tampered member is refused rather
than half-loaded, and a snapshot from a future schema is refused rather than
silently misread.

Two deliberate properties worth knowing:

- **Coordinates are quantized to 6 decimal places** (~11 cm at the equator,
  against source boundaries digitised nearer 100 m). This halves the file, and
  is the only lossy step — declared in the manifest as `coordinate_precision`.
  A boundary that quantization would render _invalid_ is exported unquantized
  instead, so compression can never cost correctness. Five real ones need this
  (Sudan, Comoros, Benin's Littoral and their parents), at a cost of 0.1 MB.
- **Licences travel on every row.** The manifest lists them and sets
  `contains_non_commercial`. Everything currently in play (geoBoundaries and
  World Bank CC BY 4.0, WorldPop CC BY 4.0, DHS and HAPI open API, IGME
  CC BY 3.0 IGO) permits redistribution. Check that flag before sharing a
  snapshot outside Dimagi.

---

## Slow path: rebuild from source

### The data

One command, correct order, idempotent:

```bash
make manage CMD="indicators_bootstrap --skip-worldpop"
```

**~25–40 minutes**, mostly geoBoundaries downloads. `--skip-worldpop` is
recommended for a first run: WorldPop takes hours and has an undocumented daily
quota (see below). Everything except `pop_u1` comes from elsewhere, and births
fall back to the fertility method, so the surface is fully usable without it.

Then, when you want the last piece — ideally on a fresh day:

```bash
make manage CMD="load_indicators --stage population --source worldpop --missing-only"
make manage CMD="load_indicators --stage births"
```

WorldPop runs at ADM1 by default, which is the layer every method can use. Where
a method resolves at **ADM2**, though, a district with no population of its own
contributes no births — and population is a count, so unlike a rate it can never
be inherited from the province above. The only way to fill it is to fetch it:

```bash
make manage CMD="load_indicators --stage population --source worldpop --missing-only --levels 2"
```

That is 1,518 more boundaries against the daily quota, so it is opt-in and will
take several days of quota to finish. Do it after ADM1 is complete, not instead:
`--levels 1,2` runs shallowest first for that reason. Re-run the `births` and
`child_health` stages afterwards or none of it reaches the surface.

### Check it

```bash
make manage CMD="indicators_status"
```

Reports boundaries, indicators, per-method country coverage, and — for anything
missing — the stage that produces it. A healthy dataset ends with
`Dataset looks complete.`

Expected on a full load:

```
ADM0 54   ADM1 778   ADM2 1518
~32,000 values across 47 indicators
national_igme 54/55 · subnational_igme 25/55 · subnational_relevelled 41/55
21/21 targetable indicators have data
```

### Countries beyond Africa (India, Pakistan)

`africa.BEYOND_AFRICA` countries are never in a default run; load them by name,
in this order. `indicators_bootstrap --iso IND,PAK` would run `births` before the
raster population stages, and their states are too large for WorldPop's hosted
service, so births would come out empty on the first pass.

```bash
make manage CMD="load_africa_boundaries --iso IND,PAK"
make manage CMD="link_admin_parents --iso IND,PAK"
for s in mortality calibrate fertility; do make manage CMD="load_indicators --iso IND,PAK --stage $s"; done
make manage CMD="load_indicators --iso IND,PAK --stage population --source hapi"
make manage CMD="load_indicators --iso IND,PAK --stage population_raster --levels 1"
make manage CMD="load_indicators --iso IND,PAK --stage population_agesex --levels 1"
for s in births lbw child_health national_survey unicef; do make manage CMD="load_indicators --iso IND,PAK --stage $s"; done
```

India: 36 states and union territories; Pakistan: 7 units. Pakistan has no
national UNICEF-WHO low-birthweight estimate and carries Southern Asia's.

## Run it

```bash
make manage CMD="runserver 8899"
```

Then <http://127.0.0.1:8899/labs/targeting/>. **No login is needed locally** —
the views skip the auth check when `DEBUG` is on, because the page carries only
public open data and the Connect OAuth round trip is unusable on a laptop with
an expired CLI token.

---

## Deployed (labs.connect.dimagi.com)

### What differs from local

- **The page is login-gated.** `OpenLocallyMixin` only relaxes under `DEBUG`.
- **`MAPBOX_TOKEN` must be in the ECS task definition**, not `.env`. Environment
  variables are wiped on deploy unless pinned in `deploy/task-definitions/*.json`.
- **Static bundles are built in the Docker image**, so no `inv build-js` step.

### Deploy, then load

Deploy only from `main` — the workflow refuses any other ref:

```bash
gh workflow run deploy-labs.yml --repo dimagi-internal/connect-labs \
  --ref main --field run_migrations=true
```

Then load the data **inside the running container**, not locally against the
prod database. Restore the snapshot — two minutes, no API calls, and it cannot
spend the WorldPop quota that local development also draws on:

```bash
aws ecs execute-command --profile labs --cluster labs-jj-cluster \
  --task <task-id> --container web --interactive \
  --command "python manage.py indicators_import --from-manifest"
```

`LABS_SYNTHETIC_GDRIVE_SA_KEY` is already in the task definition for the
synthetic fixtures, so no new secret is needed. Only if there is no published
snapshot:

```bash
  --command "python manage.py indicators_bootstrap --skip-worldpop"
```

### Two things that will bite

**Do not deploy while a load is running.** A schema change lands under a process
still holding the old model classes, and its next INSERT fails on a column it
does not know about. That killed a six-hour WorldPop run here. Column defaults
now make it survivable (migration `0007`), but the ordering is still: deploy,
_then_ load.

**The deploy hard-cuts over with no stability wait.** A "successful" workflow
run is not a healthy service, and a long-running MCP or ingest request during
the cutover dies with a `ReadTimeout`.

---

## Where the data comes from

Nothing needs credentials. All are public APIs.

| source                | supplies                                             | notes                               |
| --------------------- | ---------------------------------------------------- | ----------------------------------- |
| geoBoundaries         | ADM0/1/2 boundaries                                  | CC BY 4.0                           |
| DHS Program           | mortality, fertility, and 18 child-health indicators | open API, no key                    |
| UN IGME (UNICEF SDMX) | national series + subnational small-area model       | open                                |
| HDX HAPI              | population by admin unit                             | base64 app identifier, not a secret |
| WorldPop              | age–sex population, the only source of `pop_u1`      | **daily quota**                     |
| World Bank            | national fertility fallback                          | CC BY 4.0                           |

**IHME GBD** figures are not loaded as indicators here; the CEA models read the GBD 2023 extracts in
`connect_labs/effectiveness/data/sources/ihme_gbd2023/` (pulled through IHME's GBD MCP).

### WorldPop's daily quota

Undocumented, and the failure is confusing: requests slow to a crawl, then
return `429 "Your application is sending too many requests per day"` and
everything fails until it resets. **Repeated restarts are what exhaust it** —
each restart re-submits work. The loader now treats a 429 as terminal rather
than retrying, keeps whatever was written, and tells you to resume with
`--missing-only`. Restart a WorldPop ingest sparingly.

---

## Stage order, and why

`indicators_bootstrap` encodes this. It matters because a wrong order produces a
dataset that looks loaded but is quietly short.

Run order and what each stage needs (generated from `stages.py`, which both `load_indicators` and `indicators_bootstrap`
read, so this table cannot disagree with what a rebuild runs):

<!-- stages:start (rendered by stages.markdown_table; tests/test_stages.py checks it) -->

| #   | stage                       | needs                            | what and why                                                                                                                                                                                           |
| --- | --------------------------- | -------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| 1   | `mortality`                 | -                                | DHS surveys, the IGME national series, and IGME's subnational model                                                                                                                                    |
| 2   | `calibrate`                 | mortality                        | re-levels the surveys to the IGME series, so it needs both                                                                                                                                             |
| 3   | `fertility`                 | -                                | DHS TFR plus the World Bank national fallback                                                                                                                                                          |
| 4   | `population` (heavy)        | -                                | HAPI first (minutes), then WorldPop (hours, quota-limited)                                                                                                                                             |
| 5   | `conflict`                  | population                       | UCDP reported conflict deaths per territory, and the rate on population                                                                                                                                |
| 6   | `births`                    | population, mortality, fertility | the UN's national births, then ours derived from population and mortality, and the audit between them                                                                                                  |
| 7   | `lbw`                       | births                           | UNICEF-WHO low birthweight and DHS place of delivery; the low-birthweight count needs births                                                                                                           |
| 8   | `child_health`              | population, births               | diarrhoea, nutrition, immunisation, WASH and the gaps they imply (a gap needs a population)                                                                                                            |
| 9   | `national_survey`           | -                                | the survey's own country figure for every survey indicator the policy admits it for                                                                                                                    |
| 10  | `poverty`                   | -                                | World Bank GSAP poverty by region, joined to boundaries by name                                                                                                                                        |
| 11  | `malaria` (heavy)           | -                                | MAP's modelled surfaces aggregated onto our boundaries                                                                                                                                                 |
| 12  | `population_raster` (heavy) | -                                | population summed from WorldPop's own grid, for the units its service refuses                                                                                                                          |
| 13  | `population_agesex` (heavy) | population_raster                | age bands summed from WorldPop's grids                                                                                                                                                                 |
| 14  | `accessibility` (heavy)     | population_raster                | walking time to healthcare, weighted by where people are                                                                                                                                               |
| 15  | `settlement` (heavy)        | population_raster                | rural and urban by DEGURBA, counted over people                                                                                                                                                        |
| 16  | `unicef`                    | -                                | UNICEF's subnational SDMX warehouse: WASH and neonatal mortality where DHS never went                                                                                                                  |
| 17  | `cea_sources`               | -                                | UNICEF's national DHS, MICS and survey figures, vitamin A (admin), WUENIC rotavirus and IGME / CA CODE diarrhoea deaths: every source behind a CEA model's country inputs                              |
| 18  | `deworming`                 | -                                | WHO ESPEN worm surveys placed by coordinates and school-age treatment by state; WHO's national pre-school deworming as reported: the CHC model's worm burden and deworming below and beside the survey |
| 19  | `ihme_lbd`                  | -                                | IHME Local Burden of Disease mortality, ORS, diarrhoea deaths and breastfeeding, aggregated on our boundaries from the vendored file (internal testing only)                                           |
| 20  | `acute_malnutrition`        | -                                | FSNAU's expected acute malnutrition cases in Somalia by district and region, from the vendored table                                                                                                   |
| 21  | `rainfall` (heavy)          | -                                | CHIRPS rainfall seasonality (120 files to one climatology)                                                                                                                                             |

<!-- stages:end -->

Before stage 1, the boundaries: `load_africa_boundaries` (geoBoundaries ADM0/1, plus ADM2 where IGME models that deep) and
`link_admin_parents` (each unit's parent, which geoBoundaries omits).

Re-running any stage is safe: values upsert on
`(indicator, boundary, year, source)`, so a re-run repairs rather than
duplicates. `--from-stage <name>` resumes partway.

### Parent links are derived, not downloaded

geoBoundaries publishes each admin level as a standalone layer with no pointer
upward, so `AdminBoundary.parent_boundary_id` arrives empty and `ancestors()`
falls back to "the country with this ISO" — skipping ADM1 entirely.

That is quietly expensive. Inheritance is meant to reach the _nearest_ ancestor
holding a value, so a district without its own survey figure should read its
province's; instead it reaches past the province to the national number. Worse,
anything held only at ADM1 cannot reach ADM2 **at all**, because there is no
ADM0 row to inherit from — which is why household counts were empty below the
region level until the links existed.

`indicators_bootstrap` runs this straight after the boundary load. Run it by hand
after loading boundaries any other way:

```bash
make manage CMD="link_admin_parents"
```

Containment comes from the geometry: a unit's representative point is matched
against the level above, falling back to the largest area of overlap where
borders were digitised from different vintages. Idempotent — it only fills links
that are missing, unless you pass `--relink`. Across Africa it links 2,289 of
2,296 units, 2 of them by overlap.

---

## Recreating on a second machine

With a published snapshot — the normal case:

```bash
grep MAPBOX_TOKEN .env || echo "MAPBOX_TOKEN=$(op read 'op://Employee/Connect Labs .env/MAPBOX_TOKEN')" >> .env
npm ci && inv build-js
make manage CMD="migrate"
make manage CMD="indicators_import --from-manifest"
make manage CMD="indicators_status"
make manage CMD="runserver 8899"
```

A few minutes, nearly all of it `npm ci`.

Without one, substitute the rebuild and add half an hour:

```bash
make manage CMD="indicators_bootstrap --skip-worldpop"
```
