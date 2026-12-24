# Custom screens over a CommCare project

A custom screen is a page with its own design that reads a person's cases and saves real CommCare forms.
It works on any CommCare project, through CommCare HQ's ordinary web APIs. The parts are built so that CommCare HQ's own
version can reuse them.

## Architecture

```
screen code, in a sandboxed frame       may ask only for what its first lines name
        |
labs routes                             one set of operations, two callers:
        |                                 - a Connect worker, in an opportunity
        |                                 - a person signed in with CommCare HQ, on a project
        |                               the caller says who the user is and which app
HQ client                               HQ's web APIs, as that user
        |
HQ's APIs                               restore, form receiver, app files; search where a screen names it
```

Between the labs routes and the HQ client sits `workspace_core`: it reads the cases, runs the form's rules and builds the
form. It has no Django, HQ or labs imports, and asks for everything through one interface, `Source`.

### Who the user is

|                    | Connect worker                                         | Person on a CommCare project                                            |
| ------------------ | ------------------------------------------------------ | ----------------------------------------------------------------------- |
| Where              | `/connect-web/api/opportunities/<id>/deliver/direct/…` | `/commcare/projects/<id>/workflows/<page>/screen/…`                     |
| The user           | The worker the viewer has checked out in Connect Web   | The viewer, by their own CommCare HQ account                            |
| May use it if      | The worker has claimed the opportunity                 | HQ lists the project for them, checked daily (`access.may_use_project`) |
| The app            | The opportunity's deliver app                          | The page's saved `commcare_app_id`, which must be in that project       |
| Signed in to HQ by | The worker's own token (`service.hq_token`)            | Their own permission for that project (`HQScreenPermission`)            |
| Code               | `connect_web/direct.py`, `api.py`                      | `hqdata/screens.py`, `web/screen_views.py`, `web/permission_views.py`   |

The build is always the app's released one. The browser and the screen can't choose the user, project, app or
build. A screen doesn't know which caller it has: it calls `scope.commcare_url`, and the same code runs on both.

### Where the code is

| Part                      | Where                                                              | Does                                                                           |
| ------------------------- | ------------------------------------------------------------------ | ------------------------------------------------------------------------------ |
| The package               | `connect_labs/workspace_core/`                                     | The rules. `__init__.py` lists the modules                                     |
| `Source`                  | `workspace_core/source.py`                                         | Everything the package asks of HQ. A host implements it once                   |
| `HQClient`                | `commcare_screens/client.py`                                       | Labs' `Source`. It is given the server, project, app, build, token and a cache |
| The operations            | `commcare_screens/operations.py`                                   | What a screen can ask for, and how a request is read and answered              |
| Sandbox and versions      | `components/workflow/sandbox/`, `workflow/render_code_versions.py` | Shared with every labs page. Custom screens add no second copy                 |
| Example                   | `workflow/templates/outreach_day.py`, `outreach_day_render.js`     | Lists outreach days; saves a day, its people and their photos as one form      |
| Tests every caller passes | `commcare_screens/tests/contract.py`, `outreach.py`                | Against `stub_hq.py`, a CommCare HQ as strict as HQ's own code                 |

### A read

1. The screen asks for its cases.
2. The server reads the screen's list from the code labs keeps, never from the browser.
3. `Source` gets the cases from HQ as the user. HQ decides which cases are theirs.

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

The `project` route says whether the user's project has each thing named, and why not. A screen shows that
reason. It never switches to another way of reading, because the three return different cases.

## On a CommCare project

### Permission

Labs' ordinary CommCare sign-in can't read a restore or save a form, and it stays that way. The first time someone opens
a screen in a project, it shows **Continue to CommCare HQ**. HQ asks them, and labs keeps the answer for that person and
that project only, encrypted. Disconnecting CommCare in labs ends it at HQ too.

| Scope asked for    | Why                                                                     |
| ------------------ | ----------------------------------------------------------------------- |
| `sync`             | What HQ asks for on restore, search, claim and the form receiver        |
| `mobile_access`    | HQ's name for its successor. HQ declares it but asks for it nowhere yet |
| `access_apis`      | So labs can check that the account is the one the person uses in labs   |
| `domain:<project>` | HQ refuses the token on any other project                               |

HQ does not limit which scopes an OAuth application may ask for, so labs' existing one is enough. The project's stored API
key is never used for a screen.

### What the person needs in HQ

- A role with **Mobile App Access**. Project admins have it. HQ's ready-made web roles (App Editor, Read Only, Field
  Implementer, Billing Admin) don't, and a project admin can add it to a role. Without it HQ answers 403, and the screen says so.
- A project whose mobile addresses are on. HQ can turn them off for a project, and then answers 503.
- For search, case search turned on in the project. Restore, saving and app files need nothing turned on.

### What a web user's restore holds

HQ gives web users a restore like a mobile worker's, but it is often nearly empty:

- **Cases:** open cases owned by their own account, or by the case-sharing groups of locations they are assigned to. Cases
  made by mobile workers belong to those workers, so they are not there.
- **Lookup tables:** the ones open to everyone, not rows given to particular workers.
- **Also:** their user data, locations and reports.

A screen gives a person exactly what the CommCare app gives them: their restore, and the searches the app's own design
has. Someone who should see a team's cases gets them the CommCare way, through locations and case sharing, not through a
wider read in labs.

## Running the example

Outreach day needs, in the CommCare project:

1. A lookup table `clinic` with the fields `id`, `name`, `district`, `beds`, open to everyone:
   `workflow/templates/outreach_day_app/clinic.csv`.
2. In the app, the form `record_outreach_day.xml` from the same folder, uploaded as it is into a menu whose
   case type is `outreach_day`. Give it no case actions in HQ: it writes its own cases. Its address (xmlns) must stay the same.
3. A released build.

Then, on either caller:

- **CommCare project:** with the MCP tool `commcare_workflow_create`, make a page whose `render_code` is
  `outreach_day_render.js` as it is and whose `commcare_app_id` is the app's id. Open the address it returns.
- **Connect opportunity:** the form goes in the deliver app. Create the page in labs from the `outreach_day` template,
  pick a worker in Connect Web who has claimed the opportunity, and open `/labs/p/opportunity/<id>/outreach-day/`.

## Which way to read

| Read with         | When                                                                       |
| ----------------- | -------------------------------------------------------------------------- |
| **Restore**       | The default. Complete, the user's own cases, and shows a save at once      |
| **Remote search** | About 10,000 cases or more, or finding one case by name                    |
| **Saved query**   | Joins and totals over many cases, where the project has a project database |

10,000 is where a first restore would take about 7 seconds. That is worked out from measurements at 60, 3,308
and 5,340 cases, not measured. A saved query answers in about 0.3 s and shows a save at once, but HQ does not limit it to
the worker's cases, and it needs [setting up](CASE_READS.md#setting-up-a-project-database). Numbers and method:
[CASE_READS.md](CASE_READS.md).

## What this does not protect against

- **A person calling HQ directly.** They have an HQ login. HQ's form receiver does not run a form's rules, remote
  search covers the whole project, and a saved query takes any owner it is given. Labs limits the screen, not
  the person.
- **A saved query that ignores the worker.** Labs always sends the worker's id, but can't tell whether the query
  uses it. Test each query with two workers before a screen names it.
- **Who writes the screen.** On a CommCare project any member can change a page. It then acts as whoever opens it,
  within its block, once they allow the save.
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
