# Reading a worker's cases from CommCare HQ

"The worker" here is whoever the screen acts as: a Connect worker, or a person signed in with CommCare HQ
([who the user is](CUSTOM_SCREENS.md#who-the-user-is)). Everything below is the same for both.

How labs reads cases for a custom screen, why, and what CommCare HQ's APIs do not offer. The code is
`connect_labs/workspace_core/caseload.py` and `search.py`, and `HQClient` in
`connect_labs/commcare_screens/client.py`, which makes the requests.

## How it works

```
screen  ->  labs' routes  ->  HQClient  ->  HQ's restore API, as the user
                                  |
                      the caseload, encrypted, 30 minutes
```

1. The first request downloads the worker's whole restore. HQ decides which cases are theirs.
2. If it holds 1,000 cases or more, labs keeps it, encrypted.
3. Each later request asks HQ what changed since, applies it, then asks HQ to confirm the case ids with
   its own hash (the `state` parameter). HQ answers 412 when they are not the worker's current cases.
4. On a 412 labs downloads the whole restore again. An unconfirmed copy is never used.

A smaller caseload is downloaded whole every time, because that is as quick as step 3's two requests.

## Measured

24 December 2026, on a CommCare HQ test server (4 vCPU, 32 GB) with demo data, over HTTPS from another
AWS machine, one request at a time. Medians of 3 to 7. About 44 ms of each is network.

|                                             | 60 cases     | 3,308 cases  | 5,340 cases               |
| ------------------------------------------- | ------------ | ------------ | ------------------------- |
| Whole restore                               | 0.33 s       | 2.6 s        | 4.0 s                     |
| What changed since the last one             | 0.29 s       | 0.33 s       | 0.40 s                    |
| **Changes, applied and confirmed (step 3)** | not used     | not measured | **0.75 s**                |
| Filter or count, once in memory             | < 1 ms       | < 1 ms       | < 1 ms                    |
| Remote search, one filter                   | 0.22 s       | not measured | 0.31 s, 500 of 1,560 rows |
| Saved query: a filtered list                | not measured | not measured | 0.32 s, 156 rows          |
| Saved query: more than 500 match            | not measured | not measured | 0.32 s, 500 of 1,560 rows |
| Saved query: a count by group               | not measured | not measured | 0.31 s                    |
| Saved query: people joined to households    | not measured | not measured | 0.32 s, 277 rows          |
| Submit a form                               | 0.35 s       | not measured | 0.26 s                    |

- **A whole restore takes about 0.7 ms a case.** At 10,000 cases that would be about 7 s. This is worked
  out from the three sizes, not measured.
- **A save shows at once in a restore**, whole or changes only (5 of 5), **and in a saved query** (5 of 5, on the
  first request after the save). **Remote search showed it after 11 to 15 seconds** (7 of 7).
- **A saved query takes about 0.3 s whatever it does here.** The tables are small (5,266, 327 and 134 rows), so this
  says nothing about a project with millions of cases. A filtered list gave the same 156 cases as the restore.
- **Remote search through labs takes longer than the table says:** one request for each owner id. With two, 0.45 to
  0.58 s.
- After a save, a new child case and a closed case, the kept copy was the same as a fresh restore.

## The other ways to read cases

| HQ API                                                                | Use it for                                                           | Limits that matter                                                                                                                                                             |
| --------------------------------------------------------------------- | -------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Remote search, `phone/search/<app_id>/`                               | Caseloads too large to restore                                       | At most 500 rows, and **the answer does not say when there were more**. No count. Open cases only. Trails a save by seconds. Covers the whole project, not the worker's cases. |
| Saved ProjectDB query, the same address with `x_commcare_endpoint_id` | Joins and totals over many cases                                     | At most 500 rows and 5 seconds. Needs a project database, which HQ marks as in testing. **Not limited to the caller's cases** (below).                                         |
| Case API v2, `api/case/v2/`                                           | Back-office screens, for people allowed to edit data and use the API | Not limited to a worker's cases. Never a fallback for a worker.                                                                                                                |

Labs offers the first two to a [custom screen](CUSTOM_SCREENS.md) (`search.py`). No screen uses them yet:

- **Remote search:** the route `direct/search`. The answer is `{cases, more}`.
- **Saved queries:** the route `direct/query`. The answer is `{rows, more}`.

A screen names what it uses in a block at the top of its own code (`screen.py`), so the list is versioned and
rolled back with the code. `direct/project` says whether the worker's project has each thing, with the reason
where it doesn't.

The rules they keep:

- **500 rows or more means "more than can be shown"** (`more`), never the full list or a count. Not "exactly
  500": HQ's limit is 1,500 in projects with its `INCREASED_MAX_SEARCH_RESULTS` flag.
- **No silent switch between APIs.** They return different cases, so a screen says which it needs, and gets a
  plain refusal where the project doesn't have it.
- **The screen never sends the owner, the query's id or SQL.** Labs' server fills in the signed-in worker, and
  each version of a screen lists the saved queries it may call.
- **The worker's cases are theirs and their groups'.** Labs reads the ids that can own them from the start of
  the worker's restore, stopping before the cases, and keeps them 10 minutes. HQ takes one owner per search, so
  labs asks once for each, and refuses a worker with more than 10. HQ still prepares the whole restore first, so
  the first search of a very large caseload waits for that.
- **A saved query must have a column named `case_id`**, totals included (`status AS case_id`). Without it HQ answers
  with a "not found" page.
- **A case that belongs to someone else is left out**, even when a restore would send it because one of the
  worker's own cases is linked to it.
- **What was searched for is sent in the request's body**, not its address, which servers log.

### What those rules do not protect against

A worker can call HQ directly with their own login. HQ runs a saved query without looking at who is asking, and
takes every parameter, an owner id included, from the request. Tried on the test server: a worker who sent another
owner's id got that owner's 50 cases. Remote search is open across the project in the same
way. Labs' rules limit what a **screen** can do. They do not limit what a person with an HQ login can read.

Labs also can't tell whether a saved query uses the worker's id it is given. HQ ignores a parameter the query doesn't
have, so a mistake there returns everyone's cases. Whoever adds a query to a screen has to check that, with two workers.

## Setting up a project database

HQ marks this as in testing, so ask the HQ team first. The server needs its database set up
(commcare-cloud, `project_db`), and the project needs case search turned on and two feature flags: `project_db` and
`case_search_endpoints`.

**A case type gets a table only if it is in the project's data dictionary**, and a property gets a column only if it is
listed there. HQ says nothing about what it leaves out: on the test server the load finished without a warning, and
5,266 cases were missing until their type was added. So before using a saved query:

1. Add every case type and property the query reads to the data dictionary.
2. Load the existing cases: `manage_project_db <project> --sync --populate`. New saves go in by themselves. 5,993 cases
   in 14 types took 13 s.
3. Compare the query's count with the worker's restore.

## What CommCare HQ would need to add

| Missing                                                                  | Why it matters                                                                                      |
| ------------------------------------------------------------------------ | --------------------------------------------------------------------------------------------------- |
| A saved query that can use the signed-in user's id and groups, set by HQ | Without it a saved query can't be limited to the caller's own cases                                 |
| Saying which case types and properties have no table or column           | A query, or a load, can miss cases and look complete                                                |
| Totals without a `case_id` column                                        | A query without one answers "not found", with no reason                                             |
| Asking for one version of a saved query                                  | HQ runs the current version, so a query can change under a screen that was checked with the old one |
| "There were more" and a total in search results                          | 500 of 1,560 rows looks the same as 500 of 500                                                      |
| Reading a worker's own cases by type or filter                           | The only complete answer today is the whole restore                                                 |
