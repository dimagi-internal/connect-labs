# Custom screens over a CommCare project

A custom screen is a page with its own design that reads a worker's cases and saves real CommCare forms.
Labs can run these. The parts are built so that CommCare HQ's own version can reuse them.

## Architecture

```
screen code, in a sandboxed frame       may ask only for what its first lines name
        |  a fixed list of requests
labs page around the frame              asks the person before a save
        |
labs' server routes                     fill in the worker, hold the screen to its list
        |
workspace_core                          reads cases, runs the form's rules, builds the form
        |  one interface: Source
HQClient                                HQ's web APIs, as the signed-in worker
        |
CommCare HQ
```

| Part                 | Where                                                              | Does                                                                                  |
| -------------------- | ------------------------------------------------------------------ | ------------------------------------------------------------------------------------- |
| The package          | `connect_labs/workspace_core/`                                     | The rules, with no Django, HQ or labs imports. `__init__.py` lists the modules        |
| `Source`             | `workspace_core/source.py`                                         | Everything the package asks of HQ. A host implements it once                          |
| `HQClient`           | `commcare_screens/client.py`                                       | Labs' `Source`: HQ over HTTP. It is given the server, project, app and token          |
| The operations       | `commcare_screens/operations.py`                                   | What a screen can ask for, and how a request is read and answered                     |
| Who and which app    | `connect_web/direct.py`, `api.py`                                  | The worker, their opportunity and its deliver app, at `…/deliver/direct/<operation>/` |
| Sandbox and versions | `components/workflow/sandbox/`, `workflow/render_code_versions.py` | Shared with every labs page. Custom screens add no second copy                        |
| Example              | `workflow/templates/outreach_day.py`, `outreach_day_render.js`     | Lists outreach days, and saves a day, its people and their photos as one form         |

### A read

1. The screen asks for its cases.
2. The server reads the screen's list from the code labs keeps, never from the browser.
3. `Source` gets the cases from HQ as the worker. HQ decides which cases are theirs.

### A save

1. The screen sends answers by question id, not a form or a case.
2. Labs asks the person whether this page may save. A yes lasts two minutes.
3. The package runs the released form's own logic over the answers: required, limits, conditions, calculations.
4. A wrong answer comes back with the form's own message, and nothing is sent.
5. Otherwise the finished form goes to HQ's form receiver. That is the only way a screen writes.

## What a screen names

The code starts with a block:

```js
/* labs-screen
{
  "forms": {"record": "http://openrosa.org/formdesigner/form-features-outreach"},
  "case_types": ["outreach_day", "outreach_person"],
  "reads": ["restore"]
}
*/
```

It is part of the code, so it is versioned and rolled back with it. Anything it doesn't name is refused.
`workspace_core/screen.py` has every field, saved queries included.

The `project` route says whether the worker's project has each thing named, and why not. A screen shows that
reason. It never switches to another way of reading, because the three return different cases.

## Running the example

Outreach day needs, in the opportunity's CommCare project:

1. A lookup table `clinic` with the fields `id`, `name`, `district`, `beds`, open to every worker:
   `workflow/templates/outreach_day_app/clinic.csv`.
2. In the deliver app, the form `record_outreach_day.xml` from the same folder, uploaded as it is into a menu whose
   case type is `outreach_day`. Give it no case actions in HQ: it writes its own cases. Its address (xmlns) must stay the same.
3. A released build.

Then create the page in labs from the `outreach_day` template, pick a worker in Connect Web who has claimed the
opportunity, and open `/labs/p/opportunity/<id>/outreach-day/`.

## Which way to read

| Read with         | When                                                                       |
| ----------------- | -------------------------------------------------------------------------- |
| **Restore**       | The default. Complete, the worker's own cases, and shows a save at once    |
| **Remote search** | About 10,000 cases or more, or finding one case by name                    |
| **Saved query**   | Joins and totals over many cases, where the project has a project database |

10,000 is where a first restore would take about 7 seconds. That is worked out from measurements at 60, 3,308
and 5,340 cases, not measured. A saved query answers in about 0.3 s and shows a save at once, but HQ does not limit it to
the worker's cases, and it needs [setting up](CASE_READS.md#setting-up-a-project-database). Numbers and method:
[CASE_READS.md](CASE_READS.md).

## What this does not protect against

- **A worker calling HQ directly.** They have an HQ login. HQ's form receiver does not run a form's rules, remote
  search covers the whole project, and a saved query takes any owner it is given. Labs limits the screen, not
  the person.
- **A saved query that ignores the worker.** Labs always sends the worker's id, but can't tell whether the query
  uses it. Test each query with two workers before a screen names it.
- **What the screen shows leaving the frame.** The sandbox stops a screen acting as the viewer. Its author could
  still copy out what it displays.
- **A save HQ never confirmed.** The person is told it may already be saved. Sending it again makes a second
  form, because each save has a new id.

## Forms it refuses

A form the package can't run exactly is refused with the reason, never run partly. Labs also refuses a form that
asks a web address, or reads stock levels. `direct/forms` lists a project's forms and what each one lacks.

## For the CommCare HQ team

**Reuse**

- **`workspace_core`, as it is.** Write an HQ `Source`. It can call HQ's own code instead of its web APIs, but must
  keep the same answers: the signed-in user's cases, and writes only through form processing.
- **Its tests.** They compare the package with commcare-core, on recorded results, so they need no Java
  ([how they were made](../connect_labs/workspace_core/tests/oracle/README.md)). Run them against any change.
- **The screen block and its checks** (`screen.py`).
- **The save rules above**, above all that a screen sends answers and never builds a form.

**Write your own**

- The sandbox, the version history and the routes. Labs' are tied to labs' pages and sign-in.
- Keeping a large caseload between requests (`caseload.py`). It exists because labs reads HQ over the network.

**What HQ's APIs lack**

| Missing                                            | What it costs today                                                 |
| -------------------------------------------------- | ------------------------------------------------------------------- |
| A saved query limited to the signed-in user by HQ  | Only the screen is limited, not the person                          |
| Saying which case types have no ProjectDB table    | One missing from the data dictionary is left out without a warning  |
| Totals without a `case_id` column                  | A saved query without one answers "not found", with no reason       |
| Asking for one version of a saved query            | A query can change under a screen that was checked with the old one |
| "There were more" and a total in search results    | 500 of 1,560 rows looks the same as 500 of 500                      |
| A worker's own cases by type or filter             | The only complete answer is the whole restore                       |
| The form's own rules run on what the receiver gets | A direct call can save what the form would refuse                   |

## Where the code comes from

The form engine and its tests come from Dimagi's CommCare HQ code, under the licence in `workspace_core/LICENSE`.
The package's home is this repository, and other hosts copy it from here.
