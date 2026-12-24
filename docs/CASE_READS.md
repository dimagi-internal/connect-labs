# Reading a worker's cases from CommCare HQ

How labs reads cases for a custom screen, why, and what CommCare HQ's APIs do not offer. The code is
`connect_labs/workspace_core/caseload.py` (standard library only) and `LabsSource` in
`connect_labs/connect_web/direct.py`, which makes the requests.

## How it works

```
screen  ->  labs' routes  ->  LabsSource  ->  HQ's restore API, as the worker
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

|                                             | 60 cases | 3,308 cases  | 5,340 cases               |
| ------------------------------------------- | -------- | ------------ | ------------------------- |
| Whole restore                               | 0.33 s   | 2.6 s        | 4.0 s                     |
| What changed since the last one             | 0.29 s   | 0.33 s       | 0.40 s                    |
| **Changes, applied and confirmed (step 3)** | not used | not measured | **0.75 s**                |
| Filter or count, once in memory             | < 1 ms   | < 1 ms       | < 1 ms                    |
| Remote search, one filter                   | 0.22 s   | not measured | 0.31 s, 500 of 1,560 rows |
| Submit a form                               | 0.35 s   | not measured | 0.26 s                    |

- **A whole restore takes about 0.7 ms a case.** At 10,000 cases that would be about 7 s. This is worked
  out from the three sizes, not measured.
- **A save shows at once in a restore**, whole or changes only (5 of 5). **Remote search showed it after 11
  to 15 seconds** (5 of 5).
- After a save, a new child case and a closed case, the kept copy was the same as a fresh restore.

## The other ways to read cases

| HQ API                                                                | Use it for                                                           | Limits that matter                                                                                                                                                             |
| --------------------------------------------------------------------- | -------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Remote search, `phone/search/<app_id>/`                               | Caseloads too large to restore                                       | At most 500 rows, and **the answer does not say when there were more**. No count. Open cases only. Trails a save by seconds. Covers the whole project, not the worker's cases. |
| Saved ProjectDB query, the same address with `x_commcare_endpoint_id` | Joins and totals over many cases                                     | At most 500 rows and 5 seconds. Needs a project database, which HQ marks as in testing. **Not limited to the caller's cases** (below).                                         |
| Case API v2, `api/case/v2/`                                           | Back-office screens, for people allowed to edit data and use the API | Not limited to a worker's cases. Never a fallback for a worker.                                                                                                                |

Labs uses neither remote search nor saved queries yet. A screen that does must follow these rules:

- **Exactly 500 rows means "more than can be shown"**, never the full list or a count.
- **No silent switch between APIs.** They return different cases, so a screen says which it needs, and gets a
  plain refusal where the project doesn't have it.
- **The screen never sends the owner, the query's id or SQL.** Labs' server fills in the signed-in worker, and
  each version of a screen lists the saved queries it may call.

### What those rules do not protect against

A worker can call HQ directly with their own login. HQ runs a saved query without looking at who is asking, and
takes every parameter, an owner id included, from the request. Remote search is open across the project in the same
way. Labs' rules limit what a **screen** can do. They do not limit what a person with an HQ login can read.

## What CommCare HQ would need to add

| Missing                                                                  | Why it matters                                                                                      |
| ------------------------------------------------------------------------ | --------------------------------------------------------------------------------------------------- |
| A saved query that can use the signed-in user's id and groups, set by HQ | Without it a saved query can't be limited to the caller's own cases                                 |
| Asking for one version of a saved query                                  | HQ runs the current version, so a query can change under a screen that was checked with the old one |
| "There were more" and a total in search results                          | 500 of 1,560 rows looks the same as 500 of 500                                                      |
| Reading a worker's own cases by type or filter                           | The only complete answer today is the whole restore                                                 |
