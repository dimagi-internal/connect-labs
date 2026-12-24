# How a custom screen reads cases

A [custom screen](CUSTOM_SCREENS.md) shows its user the cases CommCare HQ gives them. This page says how labs gets them, how long
it takes, and how to choose. "Restore" is what CommCare sends to a phone when a person syncs: their cases, lookup tables and own details.

## Which way to read

| Read with         | Use it for                                              | Know that                                                                                         |
| ----------------- | ------------------------------------------------------- | ------------------------------------------------------------------------------------------------- |
| **Restore**       | Almost everything. The default                          | Complete, only the user's cases, and shows a save at once                                         |
| **Remote search** | About 10,000 cases or more, or finding one case by name | At most 500 cases. Shows a save after 11 to 15 seconds. Needs case search turned on               |
| **Saved query**   | Joins and totals over many cases                        | At most 500 rows. Needs HQ's [project database](#hqs-project-database-optional), still in testing |

## How a restore is read

1. Labs downloads the user's restore. HQ decides which cases are theirs.
2. If it has 1,000 cases or more, labs keeps it, encrypted, for 30 minutes.
3. On each later request labs asks HQ what changed, applies that, and asks HQ to confirm that the case ids are right.
4. If HQ doesn't confirm, labs downloads everything again. It never uses an unconfirmed copy.

A smaller restore is downloaded each time, which is as quick. The code is
[`caseload.py`](../connect_labs/workspace_core/caseload.py) and [`search.py`](../connect_labs/workspace_core/search.py).

## How long it takes

Measured on 24 December 2026 with demo data, on a test server running CommCare HQ's code (4 processors, 32 GB), one request at a
time. Not measured on www.commcarehq.org. Medians of 3 to 7 tries; about 0.04 s of each is the network.

|                           | 60 cases     | 3,308 cases  | 5,340 cases |
| ------------------------- | ------------ | ------------ | ----------- |
| Whole restore             | 0.33 s       | 2.6 s        | 4.0 s       |
| Later requests (step 3)   | not used     | not measured | 0.75 s      |
| Remote search, one filter | 0.22 s       | not measured | 0.31 s      |
| Saved query               | not measured | not measured | 0.32 s      |
| Saving a form             | 0.35 s       | not measured | 0.26 s      |

- **A whole restore takes about 0.7 ms a case.** So 10,000 cases would take about 7 s. That is worked out, not measured.
- **Remote search asks once for each owner.** A user who shares cases with one group has two, and waits 0.45 to 0.58 s.
- **The saved query tables were small** (5,266 rows at most). This says nothing about a project with millions of cases.

## HQ's project database (optional)

ProjectDB is HQ's copy of a project's cases in ordinary database tables, which saved queries read. HQ marks it as in testing, no
screen uses it, and nothing above needs it. Ask the HQ team before relying on it.

- **HQ doesn't limit a saved query to the user's cases.** Labs sends the user's ids, but a query that ignores them returns everybody's.
- **Set up:** HQ's server needs the database (`project_db` in commcare-cloud). The project needs case search and the feature flags
  `project_db` and `case_search_endpoints`.
- **Load:** first add every case type and property to the project's data dictionary, because HQ silently leaves out what isn't there. Then
  run `manage_project_db <project> --sync --populate` on HQ, and compare a count with a restore.

What HQ's APIs lack for all three ways is in one list:
[For the CommCare HQ team](CUSTOM_SCREENS.md#for-the-commcare-hq-team).
