# Custom screens: reference

For people writing a screen, or changing the code behind it. Start with [Custom screens for CommCare apps](CUSTOM_SCREENS.md).

## A complete small screen

It lists the user's outreach days and records one. It uses the example app from
[Make a screen](CUSTOM_SCREENS.md#make-a-screen).

```jsx
/* labs-screen
{
  "forms": {"record": "http://openrosa.org/formdesigner/form-features-outreach"},
  "case_types": ["outreach_day"],
  "reads": ["restore"]
}
*/
const FORM = "http://openrosa.org/formdesigner/form-features-outreach";

function WorkflowUI({ scope }) {
  const [days, setDays] = React.useState([]);
  const [problem, setProblem] = React.useState(null);

  const ask = async (operation, body) => {
    const response = await fetch(`${scope.commcare_url}${operation}/`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(body || {}),
    });
    const answer = await response.json();
    if (!response.ok) throw answer.error;
    return answer;
  };
  const read = async () => setDays((await ask("cases")).cases);
  React.useEffect(() => {
    read().catch(setProblem);
  }, []);

  const save = async () => {
    setProblem(null);
    try {
      const saved = await ask("submit", {
        form: FORM,
        answers: {
          clinic: "c1",
          day: "2026-12-01",
          person: [{ name: "Demo child", age: 11, vaccines: ["hpv"] }],
        },
      });
      if (saved.submitted) await read();
      else
        setProblem({
          message: Object.values(saved.errors || {})[0] || saved.message,
        });
    } catch (error) {
      setProblem(error);
    }
  };

  return (
    <div>
      <button onClick={save}>Record a day</button>
      {problem && (
        <p>
          {problem.message}{" "}
          {problem.action && (
            <a href={problem.action.url}>{problem.action.label}</a>
          )}
        </p>
      )}
      <ul>
        {days.map((day) => (
          <li key={day.case_id}>{day.case_name}</li>
        ))}
      </ul>
    </div>
  );
}
```

`problem.action` is how the user gives permission the first time: always show it as a link. The full example is
[`outreach_day_render.js`](../connect_labs/workflow/templates/outreach_day_render.js).

## What a screen can ask

Each is a `POST` to `scope.commcare_url` + `<operation>/`, with a JSON body. An error is
`{error: {code, message, action?}}`. `scope.commcare_url` is null in a saved run and where a page is embedded in another site.

| Operation       | Gives                                                                  |
| --------------- | ---------------------------------------------------------------------- |
| `project`       | Whether the user's project has everything the block names, and why not |
| `cases`, `case` | The user's open cases; one case with its parents and children          |
| `forms`         | The forms the block names, and whether each can be used                |
| `contract`      | One form's questions, choices and case changes                         |
| `check`         | What the form makes of the answers so far. Saves nothing               |
| `submit`        | Checks the answers and saves the form, with any photos                 |
| `form-search`   | A search the form's own design starts with                             |
| `search`        | HQ's remote search, for the user's own cases                           |
| `query`         | A saved query the block names                                          |

The exact request and answer of each are in [`operations.py`](../connect_labs/commcare_screens/operations.py).

## The block

| Field        | Holds                                                                                  |
| ------------ | -------------------------------------------------------------------------------------- |
| `forms`      | Short names of your own, each with a form's xmlns                                      |
| `case_types` | The case types it reads                                                                |
| `reads`      | `restore` (the default), `search`, or both                                             |
| `queries`    | Saved queries, if any. Fields: [`screen.py`](../connect_labs/workspace_core/screen.py) |

It is part of the code, so it changes and rolls back with it. Labs reads it from the version it keeps, never from the browser. A
block with a mistake is an error: no part of it is skipped.

## Permission on a CommCare project

Labs' ordinary CommCare sign-in can't read a restore or save a form. **Continue to CommCare HQ** asks for a second one, for that person
and that project only, kept encrypted. A **scope** is one thing HQ is asked to allow:

| Scope              | Why                                                                   |
| ------------------ | --------------------------------------------------------------------- |
| `sync`             | What HQ asks for on restore, search and saving a form                 |
| `mobile_access`    | HQ's name for its successor. HQ doesn't ask for it anywhere yet       |
| `access_apis`      | So labs can check that the account is the one the person uses in labs |
| `domain:<project>` | HQ refuses the sign-in on any other project                           |

- Without **Mobile App Access**, HQ answers 403 and the screen says so. App Editor, Read Only, Field Implementer and Billing Admin
  don't have it. A project admin can add it to a role.
- Labs' daily check that a person may read the project's forms uses HQ's form API. That needs **Edit Data**, and a plan with API access.
- HQ can turn a project's mobile addresses off. It then answers 503.
- Remote search needs case search turned on in the project. Nothing else needs turning on.
- A project's stored API key is never used for a screen.

## The two kinds of user

The same screen code runs for both. Only what says who the user is differs.

|                    | Person on a CommCare project                                                           | Connect test worker                                                                    |
| ------------------ | -------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------- |
| Where              | `/commcare/projects/<id>/workflows/<page>/`                                            | A page in a Connect opportunity                                                        |
| The user           | The viewer, by their own CommCare HQ account                                           | The test worker the viewer has checked out in Connect Web                              |
| May use it if      | HQ lets them read the project's forms, checked daily                                   | The worker has claimed the opportunity                                                 |
| The app            | The page's saved `commcare_app_id`, which must be in that project                      | The opportunity's deliver app                                                          |
| Signed in to HQ by | Their own permission for that project                                                  | The worker's own token                                                                 |
| Code               | [`hqdata/screens.py`](../connect_labs/hqdata/screens.py), `hqdata/web/screen_views.py` | [`connect_web/direct.py`](../connect_labs/connect_web/direct.py), `connect_web/api.py` |

**Outreach day for a Connect test worker:** put the form in the opportunity's deliver app and the lookup table in its CommCare project.
Make the page in labs from the `outreach_day` template. In Connect Web, pick a worker who has claimed the opportunity, then
open `/labs/p/opportunity/<id>/outreach-day/`.

## Search and saved queries

No screen uses either yet. The rules labs keeps:

- **The screen never sends an owner, a query's id or SQL.** Labs fills in the signed-in user.
- **Only the user's own cases, and their groups', come back.** HQ's remote search covers the whole project, so labs asks once for each
  owner and leaves out everything else. It refuses a user with more than 10 owner ids.
- **500 rows or more is reported as `more: true`**, never as the full list or a count.
- **One way of reading never stands in for another.** They return different cases, so a screen says which it uses, and is refused where
  the project doesn't have it.
- **A saved query needs a column named `case_id`.**
- **Labs can't tell whether a saved query uses the user id it is sent.** One that doesn't returns everybody's cases. Test each with two
  users before a screen names it.
- **What was searched for goes in the request's body**, not its address, which servers log.

## Where the code is

| Part               | Where                                                                               | Does                                                                                      |
| ------------------ | ----------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------- |
| The rules          | `connect_labs/workspace_core/`                                                      | Reads cases, runs forms. `__init__.py` lists its modules                                  |
| `Source`           | `workspace_core/source.py`                                                          | Everything the rules ask of HQ                                                            |
| `HQClient`         | `commcare_screens/client.py`                                                        | Labs' `Source`, over HQ's web APIs                                                        |
| The operations     | `commcare_screens/operations.py`                                                    | What a screen can ask, the same for both kinds of user                                    |
| Frame and versions | `components/workflow/sandbox/`, `workflow/render_code_versions.py`                  | Shared with every labs page                                                               |
| The example        | `workflow/templates/outreach_day.py`, `outreach_day_render.js`, `outreach_day_app/` | The page, its form and its lookup table                                                   |
| Tests              | `workspace_core/tests/`; `commcare_screens/tests/contract.py` and `outreach.py`     | The rules against commcare-core; both kinds of user against `stub_hq.py`, the stand-in HQ |

To run the rules' tests, from a checkout with labs' Python packages installed:

```bash
pytest connect_labs/workspace_core
```
