# Custom screens for CommCare apps

A custom screen is a web page you design for a CommCare app. People open it at an address in their browser, and use it
beside the app or in place of it. The app itself doesn't change.

- **You sign in as yourself**, with your CommCare HQ web user account. Mobile workers can't use screens yet.
- **You see the cases the app gives you**, and no others.
- **You fill in the app's own forms, by their own rules.** The form decides which answers are allowed, however the page looks.
- **It saves to CommCare HQ as you**, as an ordinary form.

**Why use one:** the page can suit the work. For example, one page and one save can record a whole clinic day with everyone who
came, where the app's standard layout asks one question or one group at a time.

**It gives nobody access they don't already have.** But a page acts as whoever opens it, so only open pages written by people you
trust ([limits](#what-it-does-not-do-or-protect-against)).

**Status:** ready to try with a test project, [not ready for a real one](#status-on-24-december-2026).

**To see custom screens working, open [Sprouts](https://labs.connect.dimagi.com/commcare-hq/a/sprouts-demo/workspace/sprouts/)**, a
newborn-screening demo with made-up data. It is the proof of concept of the same idea built inside a copy of CommCare HQ, on the Labs CommCare server.
[Its documentation](https://labs.connect.dimagi.com/commcare-hq/workspace-docs/) has the overview, the architecture and
[how to try it](https://labs.connect.dimagi.com/commcare-hq/workspace-docs/index.html#try-it), including how to get a login. The server sleeps
when nobody uses it, so the first page can take about three minutes. The page you are reading is about the version that runs
outside HQ, on Connect Labs.

## How it fits together

Screens run on Connect Labs ("labs" below), Dimagi's site for trying out new tools. Labs talks to CommCare HQ the way a phone does, so
HQ needed no changes.

```
  The screen               the page in your browser
      |
      |  "show me my cases"  /  "save these answers"
      v
  Labs                     knows who you are; checks the answers by the form's own rules;
      |                    fills in the form
      |
      |  as you
      v
  CommCare HQ              decides which cases are yours; stores the form; updates the cases
```

| Part            | What it does                                                                                            |
| --------------- | ------------------------------------------------------------------------------------------------------- |
| **The screen**  | The design of the page. It never has your sign-in, and can ask labs only for what it was set up to use. |
| **Labs**        | Asks HQ for your cases, runs the form's rules, and sends the finished form.                             |
| **CommCare HQ** | Holds the project's cases and forms, as always.                                                         |

**What labs keeps:** the page's design with every earlier version, and your permission to act as you, encrypted. For 10 minutes it keeps
your lookup tables, and a list of which owners' cases are yours. If you have 1,000 cases or more, it also keeps those cases for 30 minutes. These
copies are encrypted and used only for you. Forms are not kept.

## Status on 24 December 2026

**Ready to try with a test project. Not ready for a real one.**

| Question                                | Answer                                                                                                                                                        |
| --------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Is it live?                             | Yes, on labs, since 24 December 2026. To try this version, [make a screen](#make-a-screen) in a test project. To see a finished demo, open Sprouts (above).   |
| Who can use it?                         | Web users of a CommCare project. Not mobile workers or Connect workers yet.                                                                                   |
| Has it been used on www.commcarehq.org? | **No**, as far as we know. No person has signed in, read cases or saved a form there with a screen.                                                           |
| How was it tested?                      | By automated tests, and in a browser, against a stand-in for HQ written from HQ's own code.                                                                   |
| Do the form rules match CommCare's?     | On 60 test forms and 558 test expressions, they gave the same results as the engine behind the phone and Web Apps. A real form may use something these don't. |
| Has a person reviewed its security?     | **No.**                                                                                                                                                       |

Before a real project uses it, someone should try it on www.commcarehq.org with a test project, and a person should review its security.

## An example: Outreach day

A worker records a day at a clinic, and everyone they met, on one page. One save is one CommCare form. It opens a
case for the day and a case for each person.

![Outreach day. On the left, a list of three outreach days. On the right, recording a day: the page says HPV is for people aged 9 and over.](images/outreach-day.png)

_Demo data. The message about HPV comes from the form in the CommCare app, not from the page._

## Who the user is, and what they see

You are always yourself. A screen can't choose or change the user, the project or the app.

You see what the CommCare app would give you:

- **Your restore.** This is what CommCare sends to a phone when a person syncs: the open cases that person owns, the open cases
  shared with them, lookup tables and their own details. Closed cases aren't in it.
- **The app's own searches**, where a form is designed to start with one.

| Person                 | What they get                                                                                                                              |
| ---------------------- | ------------------------------------------------------------------------------------------------------------------------------------------ |
| A project admin        | Often an empty list at first. Cases that mobile workers made belong to those workers, and an admin has no wider view here than in the app. |
| A supervisor of a team | The team's cases, if CommCare shares them with the supervisor (below).                                                                     |
| A mobile worker        | Not supported yet. Screens were made and tested for **web users**, the accounts people sign in to HQ with.                                 |
| A Connect worker       | Not supported yet. Labs staff can open a screen as one of labs' own test workers, to try it.                                               |

**To give someone a team's cases, do it in CommCare.** This is **case sharing**: a location owns the cases, and everyone assigned to it sees them.
Turn on Case Sharing in the app's settings. Under **Users > Organization Levels**, tick **Owns Cases** for the team's level, and **View
Child Data** for the supervisor's level if it is above the team's. Then assign the people to their locations. Cases that belong to
one worker stay theirs until someone reassigns them. The form decides who owns the cases it makes: those from Outreach day belong to the person who
saved it, so a team doesn't share them.

**What a project needs:** a plan with API access. On HQ's current plans that is Pro or higher.

**What each person needs:** a web user account whose role has both of these. Project admins have both.

| Permission in HQ      | Why                                                                                                                           |
| --------------------- | ----------------------------------------------------------------------------------------------------------------------------- |
| **Mobile App Access** | HQ asks for it before it gives a restore or takes a form. HQ's other ready-made web user roles lack it.                       |
| **Edit Data**         | Labs opens a project only to people who may read its forms. It asks HQ, once a day, and HQ requires this permission for that. |

**The first time** you open a screen in a project, it shows **Continue to CommCare HQ**. HQ asks whether labs may read cases and save
forms as you, in that one project. To end this, disconnect CommCare in labs.

## What happens when you open a page

1. The screen asks labs for its cases.
2. Labs checks that the screen says it uses those cases.
3. Labs asks HQ for your restore, as you. HQ decides which cases are yours.
4. The screen shows them.

## What happens when you save

While you type, a screen can ask labs to check your answers, so a wrong one can show the form's message early. Then, when you save:

1. The screen sends your answers, and any photos, to labs.
2. Labs asks you whether this page may save. If you say no, nothing is saved. A yes also covers that page's next saves, for two minutes.
3. Labs runs all the form's rules: required questions, limits, conditions and calculations.
4. If an answer is wrong, you see the form's own message. Nothing is saved, and Outreach day keeps what you typed.
5. Otherwise labs fills in the form and sends it to HQ as you. HQ stores it and updates the cases, as for a form from a phone.
6. If HQ refuses the form, for example because your role changed, the page says so and nothing is saved.
7. **If HQ doesn't answer, the form may or may not be saved.** The page says so. Look in HQ under **Reports > Submit History**
   before you save again: a second save makes a second form.

## Make a screen

There is no button for this. An AI assistant makes the page for you, through labs' connection for assistants
([MCP](https://modelcontextprotocol.io)).

**You need:**

- A **test project** on www.commcarehq.org where you are an admin, on a plan with API access and lookup tables (Pro or higher).
- An assistant that can connect to MCP servers. The steps use [Claude Code](https://code.claude.com/docs/en/overview), which runs in a terminal and needs a paid
  account.

These steps make a copy of Outreach day. Each part has been tested by itself, but nobody has yet done them from start to finish on
www.commcarehq.org.

### 1. Get the three files

Open each link and choose **Download raw file**, the arrow at the top right of the file. Put them in one new folder.

- [`clinic.xlsx`](../connect_labs/workflow/templates/outreach_day_app/clinic.xlsx): the list of clinics.
- [`record_outreach_day.xml`](../connect_labs/workflow/templates/outreach_day_app/record_outreach_day.xml): the form.
- [`outreach_day_render.js`](../connect_labs/workflow/templates/outreach_day_render.js): the page.

### 2. Set up the project in CommCare HQ

1. Open **Data > Manage Tables**. Upload `clinic.xlsx`.
2. Under **Applications**, make a new application.
3. Add a menu of the kind **Surveys**, then a **Survey** form in it. (This form makes its own cases, so don't put it in a case list.)
4. Open the form's settings (the gear beside its name) and its **Actions** tab. Under **XForm** choose **Upload**, and upload
   `record_outreach_day.xml` as it is.
5. Click the app's name to see its versions. Choose **Make New Version**, then set that version to **Released**. A released version is called a **build**. Screens use
   the newest released build, never changes you haven't released.
6. Copy the app's id. In the address `…/apps/view/<app id>/…` it is the long code after `view/`, up to the next `/`.

### 3. Connect your assistant to labs

1. Go to <https://labs.connect.dimagi.com/commcare/> and choose **Sign in with CommCare**. HQ asks you to let labs see your account.
2. Under **Add or join a project**, add your test project.
3. Open **Access tokens** at the top of the page and make a token. With it, your assistant can
   read forms and cases, and change pages, in every CommCare project you have added to labs. Treat it like a password. You can cancel it on the same page with **Revoke**.
4. In a terminal, in the folder with your files, run this with your token in place of `<token>`:

   ```bash
   claude mcp add --transport http commcare_labs https://labs.connect.dimagi.com/mcp/ --header "Authorization: Bearer <token>"
   ```

5. Start Claude Code in that folder with `claude`, and type `/mcp`. `commcare_labs` should show as connected.

### 4. Make the page

1. Ask the assistant this, with your project's name as it is in HQ's address (`/a/<project>/`), and your app id:

   > Using the commcare_labs tools, make a workflow page called "Outreach day" in my CommCare project `<project>`, with
   > `commcare_workflow_create`. For `render_code` use the whole of `outreach_day_render.js`, unchanged. For `commcare_app_id` use `<app id>`. Then
   > read the page back, check that its code is the same as the file, and give me its address.

2. Open the address. Choose **Continue to CommCare HQ** and allow it.
3. Choose **Record a day**, fill it in and save. The day shows in the page's list, and the form in HQ under **Reports > Submit History**.

If something is missing, the page says what: for example, that the app has no released build, or that your role lacks a permission.

### 5. Let someone else use it

They need a web user account in the project with the two permissions [above](#who-the-user-is-and-what-they-see). If they aren't a project
admin, give them a role that has both. They sign in to labs, add the same project
under **Add or join a project**, and open the page's address. They see their own cases, not yours.

### Make your own

1. **Start from a form.** Build it in HQ's form builder as usual, with its rules and its case changes, and release the app. To change
   what may be saved, change the form, not the page.
2. **Ask your assistant for the page.** Say what it should show, which form it saves and which case types it shows. Tell it to read
   `commcare_workflow_authoring_guide` first: that tool holds the instructions for writing a screen.
3. **Check what the page may use.** The assistant starts the page's code with a **block**: a short list of the forms and case types it uses, and how
   it reads cases. Labs refuses anything that isn't in it. This is Outreach day's:

   ```js
   /* labs-screen
   {
     "forms": {"record": "http://openrosa.org/formdesigner/form-features-outreach"},
     "case_types": ["outreach_day", "outreach_person"],
     "reads": ["restore"]
   }
   */
   ```

   The long address is the form's **xmlns**, its unique name. Your assistant can find it in the form's file, which you can download from HQ: **Actions > XForm > Download**. For `reads`,
   `restore` is almost always right.

4. **Try it as two different people.** Each should see only their own cases.

Repeats, choices, conditions, calculations, lookup tables and photos all work in the test forms. A form can't be used if it calls a web address,
reads stock levels, or uses one of a few rare features. Labs then refuses the whole form and says why.

There is [a complete small screen](CUSTOM_SCREENS_REFERENCE.md#a-complete-small-screen) in the reference, with everything a screen can ask for.

## What it does not do or protect against

- **It trusts whoever writes the page.** Any member of the project in labs can change a page, and nobody has to approve the change. The page
  then acts as each person who opens it. It can read the cases its block names, and save once that person says yes. A dishonest author
  could also send what the page shows somewhere else, and so see cases that aren't theirs. Every version is kept, with who made it.
- **It doesn't limit what people can do outside it.** Someone with an HQ account can send a form to HQ without a screen. HQ doesn't
  check a form's rules when it receives one, so that form could hold answers the rules forbid. This is true of HQ today, with or without screens.
- **It doesn't work offline.**
- **It is slow to open for very large caseloads.** With 10,000 cases the first load would take about 7 seconds, by our estimate
  ([numbers](CASE_READS.md)).

## For the CommCare HQ team

This section is for developers. Nothing here asks HQ to change for screens to work on labs.

If HQ wants custom screens of its own, HQ's team would write HQ's own version, on HQ's existing case and form APIs. These parts are ready to
reuse, and are maintained in this repository.

**Reuse**

- **The form rules, [`workspace_core`](../connect_labs/workspace_core/__init__.py).** A Python package that runs a CommCare form without a phone or Web Apps. It imports nothing from
  Django, HQ or labs.
- **Its tests.** They compare it with [commcare-core](https://github.com/dimagi/commcare-core), the engine behind the phone and Web Apps, using
  [recorded results](../connect_labs/workspace_core/tests/oracle/README.md), so they need no Java.
- **The block**, and the check that a screen stays within it ([`screen.py`](../connect_labs/workspace_core/screen.py)).
- **One design rule:** a screen sends answers. Only the server builds a form.

**Write your own**

- **The connection to HQ.** The package asks for cases, app files and saves through one interface,
  [`Source`](../connect_labs/workspace_core/source.py). Labs' version calls HQ's web APIs. HQ's would call HQ's own code. It must give only the signed-in user's
  cases, and write only by submitting a form.
- **The page around the screen:** the sandboxed frame it runs in, the version history and the web addresses.
- Not needed: labs' code for keeping a large caseload between requests. Labs has it because it reads HQ over the network.

**What HQ's APIs lack today**

| Missing                                                           | What it means for a screen                                                             |
| ----------------------------------------------------------------- | -------------------------------------------------------------------------------------- |
| Checking a received form against its rules                        | Labs has to do it, and a form sent another way isn't checked                           |
| Asking for a user's own cases of one type                         | Labs has to download the user's whole restore                                          |
| Search results that say "there were more", or how many            | HQ sends at most 500. If 1,560 match, nothing shows that 1,060 are missing             |
| Saved queries: limiting results to the signed-in user             | Labs limits the screen, but the same person could call HQ directly and see other cases |
| Saved queries: saying which case types or properties are left out | A result can miss cases and look complete                                              |
| Saved queries: totals without a `case_id` column                  | HQ answers "not found", with no reason                                                 |
| Saved queries: asking for one version                             | Someone can change a query after a screen was checked with it                          |

A **saved query** runs on HQ's project database, which HQ marks as in testing. No screen uses one yet
([more](CASE_READS.md#hqs-project-database-optional)).

## More

- [Reference](CUSTOM_SCREENS_REFERENCE.md): writing the code, permissions in detail, where the code is.
- [How cases are read](CASE_READS.md): the numbers, and how to choose.
- Licence: `workspace_core` comes from Dimagi's CommCare HQ code, under its [BSD licence](../connect_labs/workspace_core/LICENSE).
