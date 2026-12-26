# Workflow Engine

The Workflow Engine lets program managers view configurable dashboards that pull live data directly from CommCare. Each workflow displays field worker performance metrics and supports drill-down into individual records, status tracking, and filtering.

---

## How Data Flows

```mermaid
flowchart LR
    CC[CommCare\nForm Submissions] -->|Pipeline extracts\nand aggregates| P[Pipeline]
    P --> W[Workflow Dashboard]
    W -->|Interactive\nview| PM[Program Manager]
    PM -->|Status updates\nand notes| W
```

**Pipelines** define what data to pull from CommCare and how to aggregate it — counts, sums, most recent values, percentages, and more. **Workflows** define what to display and how users interact with it.

---

## What a pipeline is

A **pipeline** is a saved recipe that turns raw submissions into a tidy table of rows a report can read. It makes three choices:

1. **Where the data comes from** — Connect visits (the usual case), CommCare HQ forms or cases, a Connect export (work areas, user data), or a Google Drive sheet.
2. **Which answers to pull out** — each field is a name plus a path into the submitted form (`form.grp_beneficiary_details.child_dob`), optionally cleaned up (to a number, a date) or filtered.
3. **What one row means** — one row per visit, per worker, or per case (a child, a household). When a row is a worker or a case, each field also says how to collapse many visits into one value: `first`, `last`, `sum`, `avg`, `count`.

The result is stored. The dashboard doesn't dig through form JSON — it reads these flat rows. They are cached for about an hour and rebuilt when the workflow's page loads.

**A pipeline holds no meaning.** It says *"read the baby's weight from the follow-up form."* Whether a baby counts as "adequately monitored" is an indicator definition — see [The Semantic Layer](semantic-layer.md). Meaning goes in the definitions, data goes in the pipeline.

### Where to edit one

The pipeline list is at `/labs/workflow/pipelines/`, showing the pipelines of the opportunity or programme currently selected in your Labs context. A single pipeline opens at `/labs/workflow/pipeline/<id>/edit/?opportunity_id=<its opportunity>`.

The editor can preview a change against real data before you save it. You can also make changes by talking to Claude; see [Reports with Claude](reports-with-claude.md).

!!! warning "A pipeline often feeds more than one report"
    On KMC, for example, the Programme Report and the Worker Review read the same pipelines. Changing or
    removing a column changes every report that reads it. Ask *"What else uses this pipeline?"* first.

### Editing a pipeline, or querying its rows?

The pipeline editor and the [Data page](data-spaces.md) are two views of the same thing. The editor shows a pipeline's **definition**, and lets you change it. The Data page shows its **output**, and changes nothing — see [Data Space vs pipeline tables](data-spaces.md#data-space-vs-pipeline-tables) for the full comparison.

### Photo-audit results alongside CommCare form rows

A report built on CommCare form rows — such as the MBW Visit Verification dashboard — can now display photo-review outcomes next to each form. The Labs photo-audit feed includes the **CommCare form ID** (`audit.xform_id`) for each audited visit, which lets a report match a pass or fail result to the exact form it belongs to.

In practice this means a dashboard can show, for each submitted form, whether the associated photos passed or failed review — without any manual cross-referencing.

### CommCare project data in a Connect workflow

A Connect workflow can include a CommCare project as one of its data sources alongside Drive and Connect sources. When a workflow spans several opportunities, Labs reads that CommCare project source **once** for the whole workflow rather than once per opportunity. This prevents counts and totals from being multiplied by the number of opportunities — without this behaviour, every figure drawn from the CommCare project would be that many times too large.

If you notice that totals from a CommCare project source look unexpectedly inflated in an older workflow, contact Dimagi support — the pipeline may need to be re-saved to pick up the corrected behaviour.

### Indicators on CommCare project pages

CommCare project pages use the same semantic layer as Connect reports — the same indicator registries, definitions, and measure catalogue. This means you can add named indicators to a project page in the same way you would add them to any other workflow.

A registry saved in the project can be added to any page as an **indicator source**. That source sits alongside the pipelines the registry names. The page then receives one row per scope key (for example, one row per worker or area), together with the full catalogue of indicator titles, units, and bands. When you save a run, those indicator values are frozen with it — the saved run captures the indicators as they were at that moment, not just the raw pipeline rows.

If you want to check what an indicator registry produces before adding it to a page, the registry can be evaluated directly against the project's own pipelines on the spot.

### Campaign coverage page

The Campaign coverage page draws its figures from two pipelines saved in the project:

- **Campaign distribution records** — one row per distribution form submitted
- **Campaign plan** — one row per plan form submitted

The engine keeps both pipelines up to date with each sync. After the first build, a refresh reads only the new forms rather than reprocessing everything, so syncs stay fast as the project grows.

!!! note "Previous extraction table removed"
    An earlier version of campaign coverage used a separate extraction table with a watermark to track progress. That watermark ordered records by `synced_at`, which could cause a batch that committed slightly later to be skipped. The pipeline-based approach does not have this gap — coverage figures now reflect all submitted forms reliably.

---

## Finding Your Workflows

Click **Workflows** in the top navigation. You'll see a list of all workflows configured for your program.

Each row shows:

- Workflow name and type
- Last run time and data freshness
- Current status
- A schedule badge (for example, **⏱ Weekly**) if the workflow is running on an automatic schedule

Click any workflow to open its dashboard.

On the Workflows list, **pages** (see [Pages](#pages)) appear alongside regular workflows but show an **Open page** button instead of **Start run**. Pages do not appear in the workflow run list.

### Navigating on a phone

On a phone, the purple menu rail that normally runs down the left side of the screen is hidden to give your workflow content the full width of the screen. A **menu button** (☰) in the top-left corner of the header opens the same navigation as a drawer that slides over the page. To close the drawer, tap anywhere outside it, press its close button, or press **Escape**. On a tablet, laptop, or desktop, the layout is unchanged.

### The PERIOD column

The **PERIOD** column in the workflow list shows the date window that was actually audited for each run. Once a run has fired and audited data, this reflects the real window that was processed — which may differ from the date range that was set when the run was first created (for example, when you used the generic **Create Run** button).

When the audited window differs from the original creation-time range, the column shows an **ⓘ info icon** next to the date. Hovering over or tapping the icon shows the original creation-time range for reference. If the two windows are the same, no icon appears.

This means the PERIOD column is the authoritative record of what was actually covered by a run, not just what was intended when it was set up.

### Data freshness on scheduled reports

Scheduled reports can display when their data was actually last synced — and every reader sees the same figure regardless of which device they are on or when they last refreshed their browser.

Previously, the only freshness signal a report could show came from the reader's own browser, so it described when *that browser* last pulled data rather than when the underlying data was refreshed. On a report like the Ward Progress Tracker, this meant a reader on a second device — or one who simply had not refreshed in a while — might see "18h 36m ago" even though the data had in fact been refreshed at 04:21 that morning.

Scheduled reports that display a "last synced" or "last refreshed" time now draw that figure from the schedule itself, so it reflects the real sync time and is consistent across all readers.

### How a report loads its data

When you open a report, data loads the same way every time — there is one consistent loading experience regardless of how the data is cached.

If the data is already cached, the report appears straight away. If it is not — a **cold open** — you will see a single progress strip showing:

- The current loading stage
- A download count where one is available
- How long the load has been running
- A note that you can leave the page — loading continues in the background without you

You do not need to stay on the page while data loads. If you navigate away and come back, the report will be ready if loading has finished, or will show the same progress strip if it has not. A cold open still takes as long as the download itself; the progress strip just makes that visible.

#### Live preview refreshes

When a live report preview is loading visit data for the first time — or refreshing it — the page stays responsive while it waits. Progress checks run in the background without blocking you or slowing Labs for other users. If you already have figures on screen when a refresh starts, they remain visible and are marked **refreshing** until the new data is ready. Nothing changes in what the report ultimately shows.

### Run failure reasons

If a scheduled or unattended run fails, the run now records the reason for the failure alongside the failed status. Previously, a failure was logged with no error message, making it impossible to diagnose the problem without accessing production logs. You can now see what went wrong directly on the run record, which makes it easier to decide whether to retry, adjust settings, or contact support.

### Deep-linking to a specific workflow card

If someone shares a direct link to a specific workflow card — for example, a URL ending in `#workflow-5110` — the page will smoothly scroll to that card and briefly highlight it so you can spot it immediately, even on a long list. This works the same way in both the program view and the opportunity view.

### Sharing a saved run with someone outside Labs

A saved workflow run can be shared with anyone — including people who have no Labs account — using a **public link**.

On the workflow list, each saved run row has three buttons: **Open**, **Share**, and **Delete**. In-progress runs do not have a **Share** button — you can only share a run once it has been saved.

To create a public link, click **Share** on the run's row. You will be asked to:

1. Choose how long the link should stay active: **1, 7, 30, or 90 days**, or a specific date up to one year away.
2. Confirm that you understand what the link exposes (see the warning below).
3. Copy the generated link.

Once a link exists, the button label changes to **Shared** to indicate that the run has at least one active link. Clicking **Shared** opens the same panel, where you can see all active links together with a view count for each. You can end any link at any time by deleting it from that list. When a link ends — whether you delete it or it expires — Labs deletes the stored copy of that run.

Anyone who has the link can open the report in their browser with no sign-in. The report shows the run exactly as it was saved; it does not refresh or update.

!!! warning "Understand what a public link exposes before sharing"
    - **Everything saved in the run is visible**, including worker names, locations, and any underlying data the report does not visually display on screen.
    - The link works for anyone who has it — there is no further access check.
    - **Admin boundary shapes on a map, photos, and action buttons** (such as coaching or task creation) do not work on a public link view.
    - When the link expires or is deleted, the run copy is removed from Labs permanently.

    Share public links only when you are confident that all people who might receive the URL are permitted to see the data it contains.

### Program-level vs. opportunity-level workflows

Workflows in Connect Labs are owned by either a **program** or a specific **opportunity**:

- **Program-owned workflows** are scoped directly to the program — they have no owning opportunity at all. They appear in the program view only, cover the program as a whole — for example, the Program Audit Creator and Program Audit Report — and do not appear under any individual opportunity. All operations on these workflows (opening them, creating a run, viewing a run page) work entirely within the program context; no opportunity is needed. When you open a program-owned workflow, it verifies your access at the program level and loads its pipeline data across all the opportunities the workflow spans — you do not need to select an individual opportunity first.
- **Opportunity-owned workflows** appear under their specific opportunity only. They will not appear in the program-level workflow list.

This means each workflow appears in exactly one place. If you cannot find a workflow you expect to see, check whether you are viewing the program level or the relevant opportunity level.

!!! note "The opp: badge is not shown in the program view"
    When you are browsing the program-level workflow list, opportunity identifiers are not displayed next to workflow names. Only workflows that are explicitly owned by the program appear there, so the badge carries no useful information at that level and is hidden to keep the list uncluttered.

!!! note "Creating a run from the program view"
    Clicking **Create Run** on a program-owned workflow works the same as creating a run from any other context. Because these workflows are genuinely scoped to the program rather than to any opportunity, Create Run resolves correctly from the program view with no extra steps required.

    If you have recently opened a per-opportunity run in another tab (for example, by clicking an "open run ↗" link"), that should no longer affect Create Run on program-owned workflows. The program view keeps the program context in place, so Create Run on a program-owned workflow will always create the run under the program — not under whichever opportunity you last visited. If you do see a "Workflow not found" error, try refreshing the program workflow list page and clicking Create Run again.

!!! note "Opening a program report link after visiting another opportunity"
    If you follow a direct link to a program report — or click a worker drill-through link inside a program report — the report now opens correctly even if your session was last looking at a different opportunity. Previously, this could show a "Workflow definition … not found under opportunity …" error. The link now detects that the workflow belongs to the program and loads it under the program context automatically, with no manual steps required.

!!! note "Drilling into worker visits from a program-level report"
    When you open a worker's case in the worker review from a programme report created at program level, their visits now load correctly. Previously, this could show a "pipeline not found" error; this has been fixed and visit data loads as expected.

!!! note "Program-owned reports loading their data"
    Program-owned workflows — such as the CHC Work Area Tracker — load all of their pipeline data correctly when you open them. Previously, if a pipeline's data had not yet been cached, the report could show a "workflow not found" error and display no rows at all. This is now fixed: the report fetches its data under the program context and shows rows as expected.

### Workflows for CommCare projects (no Connect login required)

If you access Labs through CommCare rather than through a Connect account, you can now open a workflow directly over your CommCare project. No Connect login is needed.

On your project's page, click **Open workflows**, then **Open the project overview**. This opens a dashboard showing a summary of the forms your project has stored:

- Total number of forms submitted
- Total number of workers who have submitted forms
- A per-worker breakdown showing each worker's form count and the date and time of their latest submission

Only people who are members of that CommCare project can open the project overview.

#### Saving a run with a period window

When you save a run of a CommCare project page, you can now associate it with a specific date window — for example, "week 45" or "October 2024". Pipelines that are set up to support period scoping and that produce one row per worker will be re-aggregated to cover only the submissions that fall within that run's start and end dates. This means a saved run for week 45 holds week 45's figures, not the project's all-time totals.

Pipelines that are not period-scoped, or that produce one row per form submission rather than per worker, are frozen whole as before — the period window does not affect them.

!!! note "Early access"
    The project overview is the first workflow available over a CommCare project. The ability to create your own runs, save snapshots, and build custom dashboards over a project will come later.

!!! warning "If you saved a CommCare project page or pipeline before this note appeared"
    A recent update changed how pages store their pipeline connections. Any page or pipeline saved over a CommCare project before this change was released will need to be **saved again** to continue working correctly. Open the page or pipeline in the editor and save it — no other changes are needed. Pages and pipelines created after this point are not affected.

### Embedded workflows

Certain workflows and pages can be shown inside another system's interface — for example, inside Connect — without the person needing to sign in to Labs separately. The embedded view displays exactly the same report the person would see if they opened Labs directly, but without the Labs menus or navigation chrome.

What you see is determined entirely by your own account — the embedding system cannot show you data you would not normally be able to access.

!!! note "Read-only"
    Embedded views are read-only. You cannot start a run, save changes, or trigger any action from within an embedded view. To perform those actions, open the workflow directly in Labs.

!!! note "Sign-in requirement"
    You must have signed in to Labs at least once before an embedded view will load for you. If you see a sign-in prompt inside an embedded view, open Labs in your browser, sign in, and then return to the embedding system.

!!! note "For administrators"
    Embedding is not enabled by default for any workflow. A Dimagi superuser must register the embedding system and explicitly list the workflows or pages it is permitted to show, before any embedded view will work. If a workflow you expect to see embedded is not appearing, contact Dimagi support.

### Protected (sandboxed) workflows

Every page and workflow in Labs now runs inside a **protected frame** (sandbox) by default. A workflow's own content cannot act on your behalf without Labs asking you first.

When a workflow wants to do something beyond displaying its own data — such as creating tasks or audits, starting a coaching conversation with a worker, or launching a background job that creates records — Labs shows you a prompt in its own words before anything happens. The prompt appears in an amber box with **Cancel** focused, so dismissing it is the default action. Confirming once covers that type of action for the next two minutes, so you will not be asked repeatedly during a single session.

Pages and workflows should otherwise look and behave exactly as they did before.

!!! note "Details shown in confirmation prompts"
    - **Coaching conversations:** The prompt names the bot, identifies the worker who will receive the message, and quotes the opening message. A workflow can only start a conversation with the task's own worker — it cannot message a different worker on your behalf.
    - **Background jobs:** The prompt names the job before it runs.
    - **Rate limiting:** If a page keeps asking repeatedly, Labs slows it down. After you say no, Labs will not ask again for a few seconds, and it will ask at most 20 times per minute regardless.

Previously, you could preview the sandboxed version of any page or workflow by adding `?sandbox=1` to its address in your browser. That preview option still works, but the sandbox is now active everywhere — you do not need the parameter to get the protected behaviour.

Specifically, the sandbox means a workflow cannot do any of the following without Labs first prompting you:

- Create tasks or audits
- Start a coaching conversation with a worker
- Start a background job that creates records
- Complete or delete a run
- Attach or detach one of its own pipelines
- Mark runs it is watching in a control room

On each workflow's listing you will see a line indicating whether it is built to support the protected frame. If it is, a **View it sandboxed** link lets you try the protected version by opening it with `?sandbox=1`.

If you are asked to confirm an action you did not expect, that is the protection working as intended — check what the workflow is about to do before clicking yes.

#### Scrolling and layout in the sandbox

When you open a workflow or page in the sandbox, it looks and scrolls exactly like the normal (non-sandboxed) version:

- The page grows to match the length of its content — there is no second scrollbar inside the report.
- The page scrolls as a whole, so the browser's own scrollbar is the only one you use.
- Dialogs open where you are looking, toasts appear at the bottom of the window, and tooltips appear beneath whatever you hover.
- **Jump to** buttons and fields that receive focus scroll the page to bring themselves into view.

One deliberate difference from the normal page: a header row set to stay fixed at the top of the report sticks just below the Labs header, where it remains visible as you scroll. On the normal page, that same sticky header can slide underneath the Labs header and become hidden.

#### Dialogs in the sandbox

When you open a dialog inside a sandboxed workflow or page — such as a detail panel, an image viewer, a confirmation box, or any other modal — it now covers the entire window, including the Labs header and side menu, exactly as it does on a regular run page:

- The dimmed background extends over the Labs header and navigation, so they are no longer left bright behind an open dialog.
- The dialog is centred in the full window and can use its full height, so a tall dialog opened near the top of a page will no longer have its title and close button cut off above the report area.

Closing the dialog returns the page to its normal state. Nothing changes when no dialog is open.

#### Saved filters in the sandbox

Dashboards that remember your filter choices — for example, the Ward Progress Tracker's ward and period filters, the KMC audit dashboard's filters, or a status filter that is kept across a CommCare sign-in — continue to remember those choices after a page reload when the sandbox is switched on. The behaviour matches what you already experience without the sandbox.

!!! note "All live workflows are fully compatible with the sandbox"
    Every workflow that exists on Labs today works correctly in the protected frame. Authorization buttons (such as **Authorize CommCare** or **Authorize OCS**) bring you back to the workflow after you sign in. Any confirmation question a workflow presents is shown in Labs' own dialog and properly waited for before continuing. No workflow requires an exemption from the sandbox.

#### Reading another workflow's runs in the protected frame

A protected workflow can read the saved runs of another workflow only if its settings explicitly declare that relationship — for example, the way a worker review names the program report it belongs to, or the way a page lists the workflows it displays.

If a protected workflow tries to read runs from a workflow it has not declared, it will show the message **"This workflow or page does not declare that workflow"** rather than loading any data.

For most reports this makes no visible difference. One case where it does matter: the MBW auditing reports, when running in the protected frame, will no longer carry categories and notes across from a *different* workflow's runs unless that other workflow is listed in the report's settings. Categories and notes from a report's own runs continue to carry over as before.

If you notice a report no longer showing categories or notes that you expect from another workflow, the report's settings may need to be updated to declare that workflow. Contact your program administrator or support if you are unsure.

#### The assistant panel on a run page

Each workflow run page has an assistant panel that can answer questions about the data shown on that page and suggest edits to the workflow or its pipelines. The assistant's access is limited to the run and workflow that the page is currently displaying:

- Asked about a **different run**, the assistant will decline and direct you to the Data page to find that run.
- Any **edits it proposes** can only affect the workflow shown on that page and its associated pipelines — it cannot modify other workflows.

This scope applies to the assistant built into the run page panel. If you use the Labs assistant with your own personal token, that access is unchanged.

### Maps on workflow dashboards

Some dashboards include a map panel. If your browser cannot start the map — which Chrome can do occasionally after a graphics reset or when too many maps are open at once — only the map is affected. In its place the page shows a small panel reading:

> Map unavailable — this browser couldn't start WebGL. Reload the page to try again.

All other tables, charts, and panels on the dashboard continue to draw as usual. Reloading the page tries the map again.

### The Canopy agent (Data agent / ace)

The Canopy agent — also called the **Data agent** or **ace** — can answer questions about the data on a Labs page and help you take actions such as creating follow-up tasks or starting coaching conversations. It acts with **your own access**, held to the current page by a short-lived grant, and can only do things that you explicitly trigger.

#### What the agent can see

The agent's view is limited to the page you are currently on:

- It can read the page's own workflow, the pipelines that workflow uses, and any indicator registries that cover the page's opportunities.
- It may propose edits only to those same workflows and pipelines. Any new pipeline or registry it proposes is created in the same place as the page's workflow — it is never created somewhere else or shared with other workflows.
- It cannot read data from a different workflow's runs unless that workflow is already declared in the current page's settings.

#### How the Data page works with the agent

When the agent opens one of your saved queries for you on the Data page, it opens that query in its own tab on the canvas. The page's active selection — and therefore what the agent may read — only changes when **you** change it yourself. The agent cannot silently switch which query or dataset you are looking at.

#### How workflow actions work

When the agent prepares a workflow action — such as creating a follow-up task or starting a coaching conversation with a worker — it presents a card in the chat showing what it intends to do. The card has its own button (for example, **Create follow-up task**). **The action only runs when you click that button yourself.** The agent cannot confirm or carry out the action on your behalf after you say yes in chat.

The Labs run page's own buttons (for example, the coaching send button or audit edit controls) work the same way — they run on your click, not the agent's.

!!! note "If you use your own Labs token or sign-in"
    If you access the agent using your own personal Labs token or sign-in rather than through a Canopy page, the flow is unchanged: you preview the action, say yes, and the agent acts.

!!! note "Action buttons inside Canopy"
    Action buttons on agent cards (coaching Send, audit edit Confirm/Decline, and the follow-up task button) call Labs through Canopy and require Canopy to confirm that it is your card making the call. If a button inside a Canopy-embedded page does not respond, this confirmation may not yet be in place for that button type — the Labs run page's own buttons are unaffected. Contact support if you consistently cannot complete an action from a card.

---

## Reading a Workflow Dashboard

A typical workflow dashboard shows a **table of field workers** with performance columns:

| Column type | What it shows                                |
| ----------- | -------------------------------------------- |
| Count       | Number of visits or activities in the period |
| Status      | Current enrollment or case status            |
| Last value  | Most recent recorded measurement             |
| Percentage  | Proportion of cases meeting a threshold      |

**Filtering and sorting:**

- Use the **date range picker** to focus on a specific period
- Click column headers to sort ascending or descending
- Use the **search box** to find a specific worker by name

**Drilling into a worker:**

Click any row to see that worker's detailed record — individual visit data, timeline of activities, and linked cases.

---

## Flags and Actions

### Flags column

Many per-opportunity reports include a **Flags** column. Flags are findings the system raises automatically based on the metrics — they represent concerns surfaced from the data, not judgments that a manager records manually.

When you open a report, the system reads the data and applies all relevant flags immediately on page load. There is nothing to click to trigger this — flags are already present by the time the dashboard is visible. A row with no concerns shows an em-dash (—).

Each active concern appears as a coloured pill in the Flags cell. The pill displays only the label text — there are no icons inside the pill. A row can carry more than one flag at the same time. Flag pills never break mid-phrase — the FLAGS column widens to fit the full label of whichever flags are active on that row.

**Flagged rows are lightly tinted** so that workers with active flags stand out in the table at a glance, rather than being visually indistinguishable from unflagged rows.

### Actions column

Every row has an **Actions** column. What the Actions cell shows depends on whether an audit or task has already been created for that worker in the current run, and whether the run is still in progress or has been saved as completed.

**When no audit or task exists yet**, the cell shows two menu buttons: **Create Audit ▾** and **Create Task ▾**.

The dropdown menus display each option as an outlined button so every option is clearly clickable. The open menu has a coloured border and header band matching its trigger button — blue for **Create Audit**, purple for **Create Task** — so the menu is visually connected to the button that opened it.

**Menu positioning:** When a row is near the bottom of the screen, the Create Audit and Create Task dropdown menus open upward instead of downward, so the options are always fully visible and never hidden below the edge of the screen.

**Create Audit menu** always contains exactly two options:

- **New Audit** — opens a blank audit record for that worker
- **Audit Last 7 days** — opens an audit pre-scoped to the most recent seven days of that worker's visits

**Create Task menu** contains:

- **New Task** — opens a blank task record for that worker
- **Coach on Flag implications** — only appears when the row carries at least one flag; opens a coaching task whose prompt is composed from the specific flag labels active on that row, so the coaching prompt stays relevant whether the FLW tripped SAM-low, MAM-low, gender-skew, or any combination of those flags

**When an audit or task has already been created**, the create menus are replaced by plain links:

- **View Audit** — appears in place of the Create Audit menu when an audit already exists for that worker in this run; clicking it opens that audit record directly
- **View Task** — appears in place of the Create Task menu when a task already exists for that worker in this run; clicking it opens that task record directly

**On a completed (saved) run**, rows that have no existing audit or task show greyed-out, non-interactive Create Audit and Create Task buttons. A saved run is a historical record — no new work can be started from it. Rows that already produced an audit or task still show working **View Audit / View Task** links so you can always navigate back to those records.

This means the Actions cell always reflects the current state of the row: rows with no prior action offer the create menus (on an in-progress run) or greyed-out buttons (on a completed run), and rows where action has already been taken show direct links to those records. This applies whether you are viewing the current week's run or replaying a historical run.

---

## Workflow Statuses

Many workflows include a status column that tracks where a case is in a program process:

```mermaid
stateDiagram-v2
    [*] --> Active
    Active --> "Review Needed": Flag raised
    "Review Needed" --> "Action Taken": Intervention done
    "Action Taken" --> Closed: Case resolved
    Active --> Closed: Graduated
```

Program managers can update a case's status directly from the workflow view. Status changes are stored in Connect Labs and visible to all team members with access to the program.

---

## Creating a Run

When you click **Create Run** on a workflow, the button darkens immediately to confirm your click has been registered, then shows a spinner labelled **"Creating run..."** until the new run opens. This means you will always get a visible response the instant you press the button — there is no silent pause before anything happens.

While the button is in its "Creating run..." state, pressing it again has no effect, so you cannot accidentally create two runs by clicking twice.

Once the run opens, the runner reports its progress step by step as work actually happens: **"Loading workflow configuration..."**, then **"Checking data sources..."**, then **"Checking CommCare HQ access..."**, rather than sitting on a static **"Connecting to pipeline stream..."** message throughout. Nothing about how runs are created or how pipelines load has changed — only what you are shown while you wait.

---

## Renaming a Run

By default, every run is labelled with a generic identifier such as **Run #5110**. You can replace this with a meaningful name — for example, **Week 30 Audit** — so that runs are easier to identify in lists and on individual run pages such as the Muac Picture Audit.

To rename a run:

1. Open the run you want to rename.
2. Click the **Rename** action (available in the run's action menu or alongside the run title).
3. Type the new name and confirm.

The custom name replaces the generic label everywhere the run appears: the workflow list page and any template that displays individual runs. Renaming is allowed regardless of whether the run is in progress or has already been completed.

!!! note "Renaming does not affect the run's data or status"
    Giving a run a custom name is purely a display change. The underlying data, audit records, and status of the run are not affected.

---

## Opening a Workflow Run from a Link

If someone shares a direct link to a workflow run, the system will open it automatically — you do not need to select the opportunity from a context picker first. The run page reads the opportunity from the link and goes straight to the dashboard.

If a link was copy-pasted with extra text accidentally appended to it (for example, `?opportunity_id=1251 stacked bar chart`), the system will still recover the correct opportunity and clean up the address bar so everything works normally from that point on.

If the opportunity genuinely cannot be determined from the link, you will see a message explaining exactly what the system could not read, so it is clear the link itself is the problem rather than your access or context settings.

If the workflow belongs to an opportunity you are not a member of, you will see a message telling you exactly that — for example, *"This workflow belongs to opportunity 1251, which isn't one of your opportunities. Ask whoever shared it to give you access, then reopen the link."* This is different from a broken link: the link is valid, but you need to be added to that opportunity before you can open it. Contact whoever shared the link and ask them to give you access.

If the workflow cannot be loaded at all — for example, because your account has no opportunities listed or you are not a member of the organisation that owns the workflow — you will see a clear message such as: *"This workflow couldn't be loaded for opportunity 1251. You may not have access to that opportunity, or the workflow may have been removed. Ask whoever shared the link to confirm you have access to its opportunity."* If you see this, contact whoever shared the link and ask them to confirm your access. You will not see a raw technical error or an internal web address.

If you open a workflow run page without a specific run selected — for example, by following a partial link — you will be taken straight to the **workflow list** with that workflow's card highlighted. From there you can select an existing run or create a new one. There is no separate "pick a run" landing screen.

---

## Concluding a Run

When you are ready to save a run as complete, click **Conclude** on the workflow run. The system freezes exactly the dashboard you were looking at — the data already on your screen — and saves it as a locked historical record. Conclude never refetches or recomputes data behind your back, so on large opportunities it completes in seconds rather than waiting for a server-side rebuild.

!!! note "Make sure the dashboard has finished loading before you conclude"
    Because Conclude saves what is on screen, the dashboard must be fully loaded before you click the button. If the page is still loading data when you click Conclude, you will see a message asking you to reload the run page, let the dashboard finish loading, and then conclude again. This ensures the snapshot captures a complete picture rather than a partial one.

When a run is concluded, the snapshot captures what **that workflow** is currently set up to track at the time you click Conclude. This means:

- If your team has added new data pipelines or tracking fields to the workflow since it was first created, those additions will be included in the snapshot — as long as the workflow's manifest has been updated to reflect them.
- Workflows that were built from scratch rather than from a starter template can also use the conclude-and-save flow in the same way.

**For recurring periodic reviews** (such as the LLO Weekly FLW Review), each concluded run saves only the figures for its own period. Week 1's snapshot shows Week 1 visits, Week 2's snapshot shows Week 2 visits, and so on. This means you can open any past weekly run and see exactly what that week looked like, and week-over-week comparisons reflect genuine change rather than the same all-time totals repeated across every run.

!!! note "Keeping snapshots current after workflow changes"
    If your program administrator adds new pipelines or columns to a workflow, those changes will appear in future concluded runs automatically once the workflow's manifest is updated. Runs that were already concluded before the change are unaffected — they remain exactly as they were saved.

!!! note "If Conclude fails with a template error"
    In rare cases — most commonly seen on MBW Auditing workflows — Conclude may show an error such as *"Failed to complete run: Workflow has no template_type; cannot resolve completion handler."* This happens when the workflow's internal definition is missing its template link.

    The system now recovers from this automatically: if the workflow's name matches a known template, Conclude will succeed and the workflow will repair itself in the process. If the name does not match any known template, the error message will tell you exactly what needs to be corrected. In that case, contact your program administrator or post in **#connect-labs** with the workflow name and run number so the link can be restored.

!!! note "If Conclude fails with a snapshot size error"
    On very large opportunities, Conclude may show an error indicating the snapshot is too large to save. This is a safeguard to protect system stability. Contact your program administrator or post in **#connect-labs** with the workflow name and run number so the snapshot scope can be reviewed and adjusted.

---

## Deleting a Run or Workflow

When you delete a run — or delete an entire workflow — with the **delete linked data** option selected, the system removes all audit sessions that were created as part of that run. For workflows that span **multiple opportunities**, this cleanup covers every opportunity the run includes, not just the primary one. No audit sessions are left behind regardless of how many opportunities the workflow covers.

!!! note "Deletion is permanent"
    Deleting a run or workflow with linked data cannot be undone. If you are unsure, contact your program administrator before proceeding.

---

## Resuming an Audit Run

Audit runs — such as the Weekly Dual-Track Image Audit and the Muac Picture Audit — can be interrupted mid-way through, most commonly when a system deployment restarts the background workers while AI review is in progress. You can resume an interrupted run to pick up exactly where it left off.

### What resume does

When you resume a run, the system:

- **Completes any audits that were started but not finished.** If an audit was created and AI review began but did not finish, resume picks up image-by-image from where it stopped rather than skipping or restarting those audits.
- **Skips work that is already fully done.** Opportunities and audits that were completed before the interruption are not redone.
- **Creates any audits that were never started.** Previously, if a run asked for more than one audit — for example, the two tracks of a Weekly Dual-Track Image Audit, or a second audit on a Muac Picture Audit run — only the first was actually created. Resume (and new runs) now ensure every audit the run is configured to produce is created.

### Settings are preserved on resume

When you resume a run that was started with custom settings — pass threshold, visit statuses, FLW cap, sampling — those settings are carried forward automatically. The run does not revert to the workflow's saved defaults partway through.

### Resume is blocked while a run is still active

If a run is still processing, the resume option is unavailable. This prevents two copies of the same batch running at the same time and producing duplicate audit sessions. Wait for the current batch to finish (or fail) before resuming.

!!! note "Audits shown in the run list reflect the full set now being created"
    Because all requested audits are now created — not just the first — you may see more audit entries on a run than you did before for workflows that produce multiple audits per run. This is expected and correct behaviour.

### How quickly an interrupted run recovers

When a system deployment restarts background workers, any audit batch that was running at that moment is killed. The run page will reflect this promptly — it no longer shows a run as still in progress for up to 45 minutes after a deploy has already ended it.

The system can now detect almost immediately that a deploy killed a particular batch, because each job records which server process is running it. Once that process is gone, the system knows the job is dead rather than merely slow, and picks it up at the next check — roughly **ten minutes** after the interruption rather than up to an hour.

A run that is simply slow — still actively processing inside a live server process — is still given the full waiting period before being considered stuck. Only deploy-killed runs benefit from the faster recovery.

In practice this means that if a run is interrupted during a routine deployment, you can expect it to resume automatically within about ten minutes. If a run does not recover on its own, use the manual **Resume** option as described below.

---

## Scheduling a Workflow to Run Automatically

Any workflow that supports a one-click default run can be put on a recurring schedule so it runs itself automatically — no one has to log in and click "run" each week.

### Setting up a schedule

On the workflow list screen, workflows that support scheduling show a **Schedule** button. Click it to configure:

- **Cadence** — choose from **Daily**, **Weekdays (Mon–Fri)**, **Weekly** (pick a day of the week), or **Monthly** (pick a day from 1–28)
- **Hour** — the time of day the workflow should run

Once saved, the workflow card shows a badge such as **⏱ Weekly** so you can see at a glance that it is scheduled. You can edit or remove the schedule from the same **Schedule** button at any time.

Scheduled runs use the same default run the workflow already supports, so nothing new needs to be configured on the workflow itself.

### How the data window is chosen for each cadence

For **Weekly Dual-Track Audits**, the cadence you choose affects which visits the scheduled run covers:

| Cadence | Data window used |
|---|---|
| **Daily** | Yesterday only — each run audits the previous day's visits, so no day is audited twice |
| **Weekdays (Mon–Fri)** | Yesterday only — same rolling-window behaviour as Daily |
| **Weekly** | The standard week window the workflow is configured for — unchanged |
| **Monthly** | The standard month window the workflow is configured for — unchanged |

!!! note "Why Daily and Weekdays use a rolling yesterday window"
    Before this change, scheduling a Weekly Dual-Track Audit to run daily caused the same fixed week to be re-audited on every fire, creating duplicate work. Daily and Weekdays cadences now automatically shift the window forward each day so each scheduled run covers only new visits.

### Visit-clustering settings are honoured by scheduled runs

If your Weekly Dual-Track Audit workflow has pinned visit-clustering settings — time-gap window, GPS distance threshold, or duplicate detection — those settings are now applied automatically whenever a scheduled run fires. Previously, scheduled runs ignored these settings entirely and only picked up whatever state was left over from the last manual run.

No action is needed to enable this: if the settings are pinned on the workflow, they will be used. If you have not pinned any clustering settings, the workflow's defaults continue to apply as before.

### Managing all schedules (Labs Admin)

A dedicated **Scheduled Workflows** page in **Labs Admin** lists every schedule across all users. For each entry you can see:

| Column | What it shows |
|---|---|
| Workflow | The workflow being scheduled |
| Owner | Who set the schedule up |
| Cadence | How often it runs |
| Next run | When it will run next |
| Last run status | Whether the most recent scheduled run succeeded |

From this page, administrators can **Disable** or **Delete** any schedule with a single click.

If a schedule can no longer run because the owner's login has expired, it shows **"Needs re-login"** and pauses itself automatically instead of failing silently. The owner will need to log back in, after which the schedule can be re-enabled.

---

## Creating a Workflow from a Template

You can create new workflows from ready-made templates rather than building them from scratch. The template picker is available from the program's own Workflows page (the URL includes `?program_id=…`) via the **Create Workflow** button. Using the program-level page means you can create whole-program reports — such as the KMC Programme Metrics report — without having to start from an individual opportunity.

### Choosing a template

Clicking **Create Workflow** opens the **Choose a template** modal. The modal is designed to fit a standard desktop screen without scrolling. Templates are presented one per row, grouped by what they produce:

| Group | Examples |
|---|---|
| Programme reports | KMC Programme Metrics, Photo Audit Report, Indicator Programme Report, RUTF CIFF Program KPIs |
| Automatic reports | Scheduled summary reports |
| Worker reviews | KMC Worker Review, Indicator Worker Review |
| Audits | Weekly Dual-Track Image Audit, Muac Picture Audit |
| Beneficiary tracking | Beneficiary-level dashboards |
| Outreach & demos | Outreach and demonstration reports |
| Visit verification | MBW Visit Verification |
| Opportunity reports | Indicator Opportunity Report |

A **filter box** at the top of the modal lets you type to narrow the list. Each row shows the template's full name — names are never cut short — alongside a coloured icon and a short description on the line below. If a template is always created together with another template, both rows say so, so you know what you will get before you confirm.

### Selecting opportunities with the multi-opportunity picker

When a template asks you to choose which opportunities to include, the picker offers several ways to build your selection quickly.

**Typing a name** filters the list to matching opportunities. When a name filter is active, two extra controls appear:

- **Select all shown** — ticks every opportunity currently visible in the filtered list
- **Clear shown** — unticks every opportunity currently visible in the filtered list

A count of how many opportunities are currently selected is shown at all times so you can confirm your selection before proceeding.

**Pasting a list of IDs** is the fastest way to select a specific set of opportunities across programmes. Click into the picker's search box and paste a comma-separated list of opportunity IDs — for example:

> 523, 524, 675, 874, 938, 1234, 1236, 1487, 1488, 1739, 1790, 2166

The picker immediately switches to ID mode: it lists exactly those opportunities in the order you pasted them and ticks them all. If any ID in your list cannot be found — because it does not exist or you do not have access to it — those IDs are named in an amber notice at the top of the list rather than silently dropped, so you can check whether something is missing before saving.

Typing a single number works as a plain name filter as before; the picker only switches to ID mode when it detects a comma-separated list.

### Templates that create linked workflows together

Some templates produce more than one workflow in a single action. The **KMC Programme Metrics** template is the main example: selecting it creates both the **KMC Programme Metrics** report and the **KMC Worker Review** page at the same time, over the same set of opportunities, with a run ready on each and the two pages already linked to each other. Worker rows on the programme metrics report open directly into the worker review — no manual linking step is needed.

The **Indicator Programme Report** template works the same way: selecting it creates both the **Indicator Programme Report** and the **Indicator Worker Review** together, already linked, so that clicking a worker row on the programme report opens directly into their individual review.

!!! note "The opportunity picker spans all programmes you can access"
    When you create a workflow from the programme-level Workflows page, the opportunity picker shows **every opportunity you have access to**, not only those belonging to the current programme. The current programme's own opportunities appear at the top of the list and are pre-ticked, so the default selection is correct for most reports. If your KMC report needs to span opportunities from several programmes — which is common for whole-programme KMC metrics — you can tick the additional opportunities from the same picker without navigating away.

---

## Creating and Customizing Workflows

This section is for program administrators and technical staff who want to build or adapt a workflow for their program. End users who just want to read a workflow dashboard don't need to read this section.

### When Workflows Are the Right Tool

Use a workflow for nearly all program dashboards and reporting tasks:

- One row per FLW with performance indicators
- Visit completion rates and status by period
- Case status summaries and flags
- GPS anomaly or audit flags surfaced in a sortable table
- Reports that trigger an audit or task with a single click

Workflows are also more powerful than Superset because they can call other Labs APIs — creating audits, tasks, or conversations directly from a button on the dashboard.

Design workflows to be simple and action-oriented. A good workflow has a clear rule for what "done" looks like for each row. If you are building something that requires an LLO to follow a complex 10-step process with judgment at each step, reconsider the design — ideally those steps map to separate workflows with obvious success criteria at each stage.

---

## Built-in Workflow Templates

### Program Admin Report

The **Program Admin Report** template gives program administrators a cross-opportunity compliance rollup — flags, audits, and tasks aggregated across all opportunities the admin is watching.

**While the run is live**, the report does not fill in automatically on page load. Instead, click the **Refresh data** button to pull the latest flags, audits, and tasks from all watched opportunities into the report on demand. You can refresh as many times as you like during the run. Each refresh overwrites the previous live snapshot with the most current data.

**Concluding the run** freezes exactly what is on screen at that moment — the same conclude-and-save flow used by all other workflow templates. Once concluded, the run is a locked historical record and the Refresh data button is no longer active.

### Verified Monitoring dashboard

The **Verified Monitoring** dashboard contrasts what the program self-reported with what an independent survey verified. It is organized into four panels:

**Trend panel**

The Trend panel shows the self-reported and independently-verified coverage lines over time. The right edge of the chart labels each line directly with its service-delivery, intervention, and control values, so you can read the current figures without needing to cross-reference a legend.

**Map panel**

Survey pins on the map use two distinct visual styles to distinguish visit types:

- **Solid dots** — primary (first-choice) households
- **Hollow rings** — substitute households where the surveyor visited an alternate instead of the originally selected household

Substitute pins are intentionally lighter so they do not dominate the map, but remain legible when you need to identify them.

**Scorecard panel**

When a surveyor has been selected for review, their row is marked with a high-contrast **REVIEW** badge so they are immediately identifiable in the scorecard table.

**Back-check panel**

The back-check panel shows results from an independent re-survey conducted to validate a flagged surveyor's work. The GPS-location section is labelled **"% within 25 m · cells = distance"** so it is clear that the percentage shown is the share of visits whose GPS coordinates fall within 25 metres of the original recorded location, and that each cell in the table represents a distance measurement — not an error or a missing value.

The GPS drill-down also shows a count chip summarising the full picture at a glance — for example, *"12 flagged · 34 ok · 46 total"* — alongside a full-census caption so you always know how many visits the percentage is based on.

Back-check data reflects real discordance across identity, location, and outcome dimensions. When a surveyor is flagged, the re-survey results will show genuine disagreement in all three areas if the evidence supports it, giving you a complete and consistent picture of where the back-check found problems.

### LLO Weekly FLW Review dashboard

The **LLO Weekly FLW Review** template provides a weekly per-FLW KPI scorecard for LLO programs. Each row shows a field worker's key performance indicators for the current week.

### Photo Audit Report

The **Photo Audit Report** shows the photo verification success rate from the bulk image audits your team runs — that is, the percentage of audited photos that passed review. Create it from **Workflows → Create Workflow → "Photo Audit Report"** (listed under *Programme reports*).

#### Choosing what the report covers

The report follows the top-right context selector:

- **Select a program** — the report shows the program-wide success rate (all its opportunities pooled together) plus a per-opportunity breakdown table. A dropdown lets you drill into any single opportunity from that same view.
- **Select a single opportunity** — the report shows data for that opportunity only.

Because the report is tied to your access permissions rather than to a fixed program or opportunity, the same report can be reused across any program or opportunity you have access to.

#### Key metrics

The report surfaces two headline figures:

- **Overall success rate** — the percentage of audited photos that passed.
- **Photos not yet reviewed** — the count of photos that have been submitted but not yet reviewed. These are kept out of the success rate calculation entirely.

**How the success rate is calculated:** pass ÷ (pass + fail + duplicate/fake). Photos marked as duplicate or fake count as failures. Unreviewed photos are excluded from both the numerator and denominator.

#### Per-opportunity breakdown table

When viewing at program level, a table lists each opportunity with:

- **Auditor(s)** — who carried out the audit for that opportunity
- Underlying counts: **pass**, **fail**, **duplicate/fake**, **reviewed**, **not reviewed**, and **audits**

#### Filters

All filters are chosen from the values already present in your data — there is no free-text typing required:

- **Auditors** multi-select
- **Audits** multi-select
- **Date range**

Your filter selections are saved on the report, so they persist between sessions.

### RUTF CIFF Program KPIs

The **RUTF CIFF Program KPIs** template creates a single dashboard for tracking a CIFF-funded RUTF (ready-to-use therapeutic food) programme's M&E indicator framework against its funder-agreed targets. Create it from **Workflows → Create Workflow → "RUTF CIFF Program KPIs"** (listed under *Programme reports*).

This template is intended for use on opportunity **2230 (RUTF - NG - CBI - P1 - Sept 26)**.

#### What the dashboard shows

The dashboard brings together the programme's key indicators in one place, each displayed alongside its stated target:

- **Screening & enrollment** — SAM and MAM screening counts and enrollment figures.
- **Treatment outcomes** — recovery rates, exit rates, and the 3-month relapse rate.
- **Caregiver counseling engagement** — counts and rates for caregiver counseling sessions.
- **Referral counts** — the number of beneficiaries referred onward.

Indicators that the CommCare app captures automatically are pulled live from the data. A small number of indicators that the app does not currently collect — including immunization linkage, LLO contracts, MOUs, and field worker anomaly and suspension counts — appear as **manual-entry fields** on the same dashboard, so the programme team can fill them in directly without needing a separate tracking sheet.

### Indicator Programme Report

The **Indicator Programme Report** gives any programme the same report cascade that KMC uses — a programme-level headline report, a per-worker review, and a per-opportunity report with benchmarks — without any custom page-building required. Create it from **Workflows → Create Workflow → "Indicator Programme Report"** (listed under *Programme reports*).

Selecting this template creates two workflows at once:

- **Indicator Programme Report** — the programme-wide view described below.
- **Indicator Worker Review** — created automatically and already linked, so worker rows on the programme report open directly into the worker's individual page.

#### What the programme report shows

The report is built from your programme's indicator definitions (its semantic registry), which determine which figures appear as headlines, what their targets are, what a "case" is called in your programme (for example, baby, community, or beneficiary), and what columns appear in the case table. This means the same template produces a report that looks and reads correctly for your programme's context — you do not need to configure it by hand.

The programme report includes:

- **Headline figures** with their targets and the change since the last saved week.
- **Scorecard by organisation**, grouped by indicator category.
- **Workers table**, with two peer-group filters — "started the same month" and "similar caseload" — so you can compare workers fairly.
- **Activity by week** — a breakdown of activity over time.
- **Trends across saved reports** — how figures have moved across the weeks for which a report has been saved.
- **Definitions tab** — a plain-English explanation of every number on the report.

#### Opportunity names in the report

Opportunities in the programme report — including the opportunity table, the breadcrumb and title when you drill into a partner, and facilitator rows — display their real names rather than their internal ID numbers. For example, you will see **"[Synthetic] Spark facilitator - Partner A"** instead of **"Opportunity 10082"**.

If your programme uses custom labels for its opportunities, those labels appear automatically throughout the report wherever an opportunity name is shown.

#### Drilling down

The report supports a full drill-down cascade:

1. Click an **organisation** to narrow to that organisation's workers and data. The header count updates to reflect only that organisation's cases, visits, communities, facilitators, and opportunity count — not the whole programme's totals.
2. Click an **opportunity** to narrow further to that opportunity. The header updates again to reflect only that opportunity's data.
3. Click a **worker** to open the **Indicator Worker Review** for that individual.

#### Saving a weekly run

When you save a week on the Indicator Programme Report, the report uses your programme's own indicator definitions to record the snapshot. If you see an error when trying to save, check that your programme has its indicator definitions set up — a report that has not yet been linked to any indicator definitions cannot save a weekly snapshot.

#### Small-cell suppression

Cells that contain too few cases to report reliably are suppressed and show a minimum-cases label — for example, **n<20** — rather than a number. The threshold shown always reflects your programme's own minimum, not a default or an unrelated programme's setting.

#### Indicator Worker Review

The **Indicator Worker Review** (created automatically alongside the programme report) shows one worker's indicators compared to their peers, their full caseload, and each case's visits. Where the programme's indicator definitions include a reading series (for example, weight), a chart of that series is shown for each case at a readable size. Where visits carry photos, those photos are shown alongside the visit record.

#### Indicator Opportunity Report

The **Indicator Opportunity Report** template creates a standalone report for a single opportunity, intended for use by that opportunity's network manager. It includes the same indicator view as the programme report but scoped to one opportunity, and the opportunity's real name appears in the report title and in facilitator rows rather than its ID number or a plain partner label. For example, you will see **"[Synthetic] Spark facilitator - Partner A"** instead of **"Partner A · opportunity 10082"**. This applies to all weeks shown in the report, including weeks that were saved before this change was made.

Where a facilitator row would otherwise repeat the partner name because the opportunity's name already contains it — for example, showing "… Partner A · Partner A" — the duplicate is suppressed so the name appears only once.

The report also includes a **Benchmarks tab** that shows how that opportunity compares to others. Each time the programme report saves a weekly run, the opportunity report receives the same data automatically — no separate run is needed.

Create it from **Workflows → Create Workflow → "Indicator Opportunity Report"** (listed under *Opportunity reports*).

!!! note "The KMC reports are unchanged"
    The Indicator report templates are a new set of templates for programmes that do not already have a custom report cascade. The existing KMC Programme Metrics, KMC Worker Review, and related reports are unaffected and continue to work exactly as before.

#### Trend charts on program-level reports

The trend chart on a program-level indicator report shows how a given indicator has changed across saved runs over time. When a report has a large number of saved runs — for example, 55 weekly snapshots — the chart previously drew a date label and a value label for every single point, causing them to overprint one another into an unreadable solid band.

The chart now keeps the display legible regardless of how many runs exist:

- Date labels are shown for at most 8 evenly spaced points, always including the first and last run.
- Value labels are shown only for the first run, the last run, the highest value, the lowest value, and the first run that fell below the target threshold.
- Every point still has a tooltip, so you can hover over any point to see its exact figure and date.

#### Band legend and Attention column appear only when targets are set

If no indicator in the report's registry has performance bands, nothing can be **Off target** or on **Watch**, so the "Off target / Watch / Uncoloured" legend and the **Attention** column (which counts those) are hidden. The moment any one indicator has a band defined, both the legend and the column return as before.

#### Readable labels for stored field codes

Case and visit fields can now display human-readable labels in place of the raw codes that CommCare stores internally. For example, a visit-outcome field that stores `met`, `not_home`, and `left` can instead show **Met her**, **Not at home**, and **Left the programme** in the Indicator Worker Review's visit list and in the case tables of the Indicator Programme, Opportunity, and Worker reports.

These labels are set up by your program administrator in the report's registry. If a stored code has no label defined, the raw code continues to show as before. If a field has no labels configured at all, nothing changes.

### Indicator definition popup

In KMC reports (program, opportunity, and worker review) and the generic indicator reports, you can click an indicator's name to open a popup with its full definition. The popup has been restyled to make it easier to read:

- The indicator's **title** appears at the top, with its ID shown once as a small tag beneath it — it is no longer repeated twice.
- The **title and close button** stay fixed at the top of the popup, and the **sort and download links** stay fixed at the bottom, so these controls are always visible while the definition text scrolls between them.
- **Out of / Counts / Shown** appears in a clean box with dividers. Each term has its own entry with its meaning shown on the line below, rather than everything running together.
- **Thresholds** are displayed as small chips rather than inline text.
- The **underlying query** sits below a divider and wraps onto multiple lines, so long queries are no longer cut off at the right edge of the popup.

!!! note "Indicator definition popup on program-level reports"
    If another browser tab had moved your session to a different opportunity or scope, clicking an indicator name on a program-level report could previously show "Could not read the definition: Workflow not found". The popup now correctly resolves the indicator's definition at program scope regardless of where your other tabs are, so this error should no longer appear. If it does, try refreshing the report page.

#### "Ask an agent" launcher

The **Ask an agent** launcher appears only on workflows that are running over generated synthetic data, or on workflows whose author has selected an agent that has been cleared for use with real data.

Each workflow can now offer its own chosen agent rather than always offering the site-wide default. A workflow's **Agent** box on its run page lists the agents that Labs is currently showing, each with its description. An agent that is not available on that particular workflow is greyed out with a reason shown alongside it.

### KMC Opportunity Report

The **KMC Opportunity Report** gives a single delivery opportunity a three-part view of its own performance and how it compares with its peers.

#### What the report shows

**1. Opportunity scorecard**
The same indicator columns as the KMC Programme Metrics report, calculated for this opportunity alone. This is a quick summary of where the opportunity stands overall.

**2. Field worker breakdown**
One row per field worker, one column per indicator, colour-banded so you can see at a glance which workers are on track and which need attention. Because an opportunity owns its own workers' data, real field worker names appear here — not anonymous identifiers.

**3. Peer benchmarking**
Anonymous bars showing each indicator's distribution across other opportunities in the same benchmarking cohort, with this opportunity's own value marked. No partner's name is ever shown against another partner's figure.

!!! note "Nothing changes until a cohort exists"
    The peer benchmarking section only populates once a cohort has been created and figures have been published to it. Until then, the peer section displays an explanatory message and the rest of the report works normally. If you see that message, it means your opportunity has not yet been added to a cohort — contact your programme administrator.

#### Withheld indicators

Where the programme's own records indicate that a particular indicator is not credibly collected for this opportunity, the report withholds that indicator's band rather than showing a potentially misleading figure. Withheld indicators are named in a footnote at the bottom of the page, so a blank column reads as *deliberately withheld* rather than *data missing*. This matches the behaviour of the KMC Programme Metrics report.

#### Peer cohort benchmarking for individual workers

When you drill into a worker from the programme report, each of that worker's indicators is now shown in context alongside comparable workers — not just as a raw number. The comparison panel expands directly under the worker's row in the table, so you can read how they compare without losing sight of their own figures.

A dropdown lets you choose what "comparable" means:

- **In the same opportunity** — the colleagues they actually work alongside day to day
- **Who started the same month** — everyone in the programme who joined during the same intake period, regardless of which opportunity they belong to
- **Carrying a similar caseload** — workers anywhere in the programme who have a comparable number of active cases

A second dropdown controls how each indicator's peer distribution is displayed:

- **One dot per worker** — shows every individual peer as a dot, with this worker's own value marked. Use this when you want to see exactly where specific individuals sit relative to each other.
- **How many workers sit in each band** — groups peers into bands and shows a count for each band, with taller bars for bands that contain more workers. Use this when you want a sense of how many people are performing at roughly the same level. Each bar is given enough height to show real differences in size, so the shape of the distribution is readable at a glance rather than every band appearing the same height. **Value labels along the bottom of the chart mark every third band edge plus the top of the range**, so you can see not only how many workers sit in a band but what scores that band actually covers.

Neither view substitutes for the other. With a large peer group, individual dots can overlap into an unreadable cluster, making the banded count more useful; with a small peer group, the counts can obscure who the individuals are, making the dots more useful.

For each indicator, this worker's own value is marked and their position in the peer group is shown as an **exact rank** — for example, **"2nd of 24"**. Workers who share the same figure share the same place, and the next worker takes the place after the tie (so two joint-seconds are followed by a fourth, not a third). Where an indicator has a clearly better end, first place is the better end: for indicators where a higher value is better, the largest value ranks first; for indicators where a lower value is better, the smallest value ranks first. Indicators whose target is a middle value — where being at either extreme is worse — have no single better end, so they are described as **"4th highest of 24"**, indicating the ordering without implying it is a league table. The count shown may be lower than the total cohort size because it reflects only those peers who actually scored that indicator; a footnote on the page explains this.

The rank column is always visible on screen — it stays pinned to the left of the peer panel as you scroll the workers table sideways, so the full row of indicator, value, distribution, and rank is always readable without needing to scroll back.

The three cohort views are designed to give you different perspectives: a worker can look strong compared with their own team but below average compared with peers who started at the same time, and that disagreement is itself a meaningful finding.

!!! note "Reading the rank figure"
    "2nd of 24" means this worker's value placed them second among the 24 peers who recorded a result for that indicator. For indicators where a **lower** value is better — such as implausible weights — first place goes to the worker with the lowest figure, so ranking near the top is the favourable end.

Where a comparison would not be meaningful, the report says so clearly rather than showing a potentially misleading figure:

- A cohort with fewer than 8 workers shows **"too few to rank against"** instead of a position.
- A worker with no dated case cannot be placed in a start-month cohort and is told so.
- Reports that were saved before this feature was introduced carry no cohort information; those reports display an explanatory message rather than an empty panel that could be mistaken for "this worker has no peers".

#### Sorting columns on the KMC reports

Every column on the KMC Programme Report, the KMC Opportunity Report, and the KMC Worker Review can be sorted. Click the **↕** arrow beside any column name to sort that column:

- **▼** sorts highest first
- **▲** sorts lowest first

This applies to all column types — worker name, organisation, opportunity, case, date, Attention, and indicator columns. Cells that are blank or withheld (for example, cells showing **n<20**) always appear at the bottom of the sorted list regardless of sort direction.

On the programme report's worker table, sorting ranks **all** workers across the full dataset before the "first 25" display cut is applied. This means the top 25 you see after sorting are the true top 25 for that indicator across the whole programme, not just the top 25 among the busiest workers.

### MBW Visit Verification template

The **MBW Visit Verification** template creates a single-table dashboard for opportunity 765. Each row represents one visit and shows whether GPS location, QR code scan, mother's signature, ANC card capture, and the mother-questions check each came back **Pass**, **Fail**, or **NA**, along with the visit's overall verification outcome and the field worker's pass rate on that mother's earlier visits. Only field workers flagged with the `visit_verification` property in CommCare appear as rows in the table.

The dashboard has three tabs:

- **Dashboard** — the main visit-by-visit table described above.
- **Verification Summary** — aggregated pass rates and a stacked bar chart showing how verification outcomes break down across field workers or visits.
- **Definitions** — a reference tab that documents exactly how every column and metric in the dashboard is calculated. This includes which visits are included (the field worker must be flagged for verification and the visit's form must contain the verification questions), what each of the 15 table columns means, the exact logic behind each Pass / Fail / NA / Not available / ERROR outcome for GPS, QR code, signature, mother questions, and ANC card checks, what counts as an "attempted" verification method, the colour legend, and how the three Verification Summary percentages and the stacked bar chart are computed. For each column or metric, the Definitions tab also shows the exact pipeline field name(s) and the underlying CommCare form path(s) — such as `form.where_is_the_visit_being_conducted` — that are used to calculate it, displayed below the plain-English description. Columns that are computed inside the dashboard itself rather than read from a raw form field — such as **Visit #**, **Previous verification pass rate**, and **Final verification method(s)** — are clearly labelled as client-side calculated rather than implying a raw CommCare value. If you are unsure what a result means or where the data comes from, the Definitions tab is the first place to check.

#### Failed Verification Analysis tab

The **Failed Verification Analysis** tab includes a **Mother question fail rate** chart that shows which form questions are most frequently failed during verification checks. Question names on the chart are short, readable labels — for example, **"Baby's father's name"** — chosen for readability rather than taken directly from the form.

To see the exact wording of a question as it appears on the field worker's form, hover over the question name on the left-hand axis of the chart. A tooltip appears showing the full question text from the form. This is useful when the short label is ambiguous or when you need to locate the question in the form for follow-up.

### Verification Summary tab

The **Verification Summary** tab shows an overview of visit verification statuses for the current run.

#### Visits Over Time chart

The **Visits Over Time** chart displays a weekly bar chart of visits broken down by outcome — **Passed**, **Pending Audit**, and **Failed** — stacked with Passed at the bottom. Each bar represents one calendar week, so you can see at a glance whether pass rates are trending up, down, or holding steady over the reporting period, rather than only seeing the current snapshot totals.

### GPS Map tab

The **GPS Map** tab on the MBW Visit Verification dashboard plots every registration point and visit point on an interactive map. Each point now displays a faint shaded ring around it, sized to the GPS accuracy that the device reported at the moment it captured that reading. A larger ring means the phone was less certain of its exact position when it recorded that location.

Hovering over any point shows its accuracy in meters alongside the existing details — worker name, visit date, and verification outcome.

!!! note "Accuracy rings are informational only"
    The size of the ring has no effect on whether a visit passed or failed verification, and does not change any totals or filters elsewhere on the dashboard. It is purely a visual aid to help you judge how precise a given GPS reading was at the time it was taken.

### GPS Map and UAT Comparison: location filters

Dashboards that include a **GPS Map** tab or a **UAT Comparison** tab now have controls for filtering visits by the location type the field worker recorded on the form — **Home**, **Health facility**, or **Other**.

#### GPS Map tab

Hovering over any visit point on the map now shows the location type the field worker selected for that visit, alongside the other visit details already displayed.

A **Hide visits not at mother's home** checkbox sits above the map. It is **off by default**, so the map shows all visit points exactly as before. Ticking it removes non-home visit points from the map — health facility and other visits disappear — while keeping each mother's registration point and all home visits in view. This makes it easier to focus on the pattern of home visits without other location types cluttering the map.

### UAT Comparison tab

The **UAT Comparison** tab lets you compare data between your UAT and production environments side by side. Both environments have real verification data — if the verification block on this tab reads zero, that almost certainly means the page did not finish loading rather than that data is missing. Try refreshing the page; if the figure remains zero, contact support.

The dashboard now loads only production data. The separate test/pilot domain and the toggle to switch between them have been removed, as production has carried real verification data for some time and the test domain is no longer in use. This roughly halves the number of data pipelines the dashboard streams on each load, making it faster and more reliable.

Visit history on this tab is limited to the **last 90 days** (a rolling window). The "how does this compare to before the pilot" comparison will show a shorter history for any field worker whose pre-pilot data is older than 90 days — the tab notes this when it applies.

### MUAC/Age Plausibility Report

The **MUAC/Age Plausibility** report is available for CHC programmes (currently built for Program 217, CHC - NG - RCT). It shows what share of approved MUAC readings are implausible for the child's age, broken down by LLO, ward, and field worker (FLW). Every percentage shows its numerator and denominator so you always know the basis for each figure.

The report refreshes on a schedule (daily is recommended) rather than on page load.

#### "Too high" and "below −2SD" thresholds now use WHO 2007 values by exact month of age

A reading is flagged as **too high** when it exceeds WHO's +3 standard deviations for the child's completed month of age and sex — a threshold that about 1 healthy child in 750 exceeds. Previously, a single fixed ceiling applied to all children within a broad age band, which could hold the oldest children in that band to as little as +2 SD. **Below −2SD** is now calculated the same way, using the WHO value for the child's exact month.

6–11 month olds are now included in the check. Previously they had only a provisional 20 cm ceiling.

Because WHO's +3 SD values are typically 0.5–1.5 cm higher than the old fixed ceilings, **you can expect to see fewer readings flagged as "too high"** after this change.

#### Colour coding

Colours are driven by the same one-sided 95% statistical test used by the audit indicators, so a field worker with only a handful of readings is not flagged red simply by chance. Units with fewer than 20 readings are shown in grey. A fixed-percentage colour scheme is also available as a toggle if you prefer a simpler threshold view. The page always states which colour scheme is active.

#### Filters and drill-down

- Filter by week range, LLO, ward, or age band.
- Switch between the age-banded ceiling and a flat 9–20 cm ceiling.
- Click an LLO to drill down to its wards; click a ward to drill down to its FLWs.
- A weekly trend chart shows whether a problem is a one-off batch or a recurring pattern.

#### MUAC index column

A new **MUAC index** column shows how many of Neal's six MUAC distribution checks each row passes — for example, **5/6**. These checks assess whether a worker's recorded MUAC values form one smooth, plausible distribution (a single hump). They come from the MUAC Index feature report.

- Click the **▸** on any row to expand it and see the 1 cm histogram alongside which specific checks failed.
- The **Lowest MUAC index** sort option puts the rows with the weakest scores first, making it easy to identify workers whose MUAC measurements warrant closer review.
- Because the checks are designed for a single field worker's readings, any row that pools data across multiple workers — such as an LLO or ward row — is labelled as **pooled** rather than showing an index score.

#### Every column and tile explains itself

Hover over any column title or tile label marked **ⓘ** to see a one- or two-sentence definition. The **"How readings are classified"** section at the bottom of the report now shows WHO's too-high and below-−2SD reference values for each age band, so you can see exactly which thresholds were applied.

### R2 Revisit Analysis

The **R2 Revisit Analysis** report — the CHC study's second-revisit planning table — has three tabs: **Table**, **Map**, and **Download CSV**.

#### Table tab

The planning table lists work areas and their R2 selection status for the organisation and ward you choose. Two additional columns appear for each ward:

- **EVC per building** — the ward's total expected visit count divided by its total number of buildings in the original opportunity.
- **Expected visits (R2 work areas)** — the sum of each R2 work area's expected visit count, calculated as its building count multiplied by the ward's EVC per building, rounded to the nearest whole number.

### IPTsc School Delivery Dashboard

The **IPTsc School Delivery Dashboard** includes an **Authenticity** tab and a **Duplicates** tab for identifying possible duplicate child registrations.

#### Duplicate checks on the Authenticity tab

Three checks run automatically against the registrations in the dashboard:

| Check | What is matched | Raises a flag on the field worker? |
|---|---|---|
| Same name, same school | Name only | No — shown for information only, because common names make this check loose |
| Same name, same age, same school | Name and age | Yes |
| Same name, same age, same caregiver phone, same school | Name, age, and caregiver phone | Yes |

Each check shows a count of flagged registrations, with the number of **unique** suspected children in brackets — for example, **6 (3 unique)**. Children who are missing a matched attribute (age, or caregiver phone for the third check) are not compared on that check. Caregiver phone numbers are matched with or without the +234 country prefix.

Clicking any check on the Authenticity tab takes you straight to that check's review in the Duplicates tab.

#### The Duplicates tab

Select which check to review using the picker at the top of the tab. Each suspected child appears as one row. Every registration that matches that child is shown side by side, with:

- The consent photo (click to open full size)
- Name, school, age and sex, and caregiver phone
- Who registered the child and when
- An **Open visit in Connect** link to the registration visit
- The child's visit timeline

Rows where more than one field worker submitted a matching registration are clearly marked.

### Supply Stock Review

The **Supply Stock Review** is a ready-made workflow template for monitoring field worker stock. You can enable it for the opportunities you choose without any software deployment. It reads supply data using the same access rules as the Supply pages, and can span several opportunities — or several programmes — the same way a programme-level report does. The Supply Stock page links to it directly once it is set up.

The dashboard is organised into the following views:

**Headline figures**
A summary of what is currently with field workers, expressed in sachets and in children's courses; how much has been given out (with the share that sits on visits not yet approved broken out separately); and the daily rate at which stock is going out.

**Runway**
One bar per worker, sorted so the worker who will run out soonest appears first. Each bar shows the worker's projected run-out date based on their own pace over the **last 14 days**, their most recent count against the ledger, and a short label confirming the window used — for example, "last 14 days" or "last 9 days" for a worker who started recently. A worker who has nothing left and has given nothing out in the last 14 days is shown as stocked out rather than as unknown.

**Does it add up?**
A reconciliation table showing, for each worker: stock issued, stock given out, what the ledger says they hold, what they actually counted, the gap between the ledger and the count, visits that did not record a stock figure, and the share of transactions sitting on unapproved visits.

**A worker's history**
Click any worker to open a day-by-day view of their stock movements and counts. The pace shown here — days to stock-out and sachets per day — is based on the **last 14 days** and is labelled accordingly, for example "5 sachets a day · last 14 days".

**The stores behind them**
Stock held in the stores that supply the workers, shown in sachets with cartons alongside. Store pace figures use the **last 90 days**, because store demand arrives in larger, less frequent collections such as monthly distributions. Their labels read "last 90 days".

!!! note "One pace figure per worker, everywhere"
    Every page in the Supply Stock Review — the Runway view, the Workers list, and an individual worker's page — now uses the same 14-day window to calculate a field worker's pace. Previously, the Stock review used 14 days while the Workers list and a worker's page used up to 90, so the same worker could show different "days left" figures depending on which tab you were on. The figures are now consistent across all views.

#### Viewing past dates in the Supply Stock Review

When you pick a past date using the **View as of** control in the supply header, the Stock review and all related pages — Stock, Movements, Workers, individual worker, Network, and "Where it went" — show the stock as it actually stood on that day. This includes visits that were made on or before the chosen date, even if they were synced to the system afterwards. The **stores** section also reflects the chosen day, so the stock held in stores and the stock held by workers are consistent with each other at that point in time.

A yellow banner at the top of the page tells you what kind of past data you are seeing:

| Page type | Banner wording |
|---|---|
| Stock pages (Stock, Movements, Workers, worker, Network, "Where it went") | "Stock is what had happened by that day; places are as they are today." |
| Record pages (Tenders, Orders, Overview) | "Records as they stood that evening." |

#### Workflows pinned to supply tabs

A programme's supply pages can show a workflow as one of their tabs. A workflow tab can either stand in for a built-in tab — the first such tab replaces the **Workers** tab with the **Stock review** — or be added alongside the existing tabs as something new.

When you open a workflow tab inside the supply pages, the supply header and tab bar remain visible and the workflow's current review loads in place. Each person sees it with their own access level, exactly as they would if they opened the workflow directly.

A workflow shown as a supply tab — such as the **Stock review** — follows the supply pages' **"as of" date**. Pick a past day using the date control in the supply header and the workflow's supply figures update to show that day: the stock held by workers, the stores, and each worker's history all reflect the date you selected. The header shows the chosen date, just as it does on every other supply tab, and switching to another tab keeps the date in place. The workflow's own saved review, and anything it reads other than supply figures, continues to show today's data.

Three links appear on the page:

| Link | What it does |
|---|---|
| **Edit workflow** | Opens the workflow's editor. Because the tab only points at the workflow, any change you make there shows up immediately in the tab. |
| **Open as a workflow** | Opens the workflow on its own full page, outside the supply pages. |
| **Classic … view** | Opens the original built-in page that this tab replaced. The built-in page still exists and is accessible this way. |

!!! note "Pinning a workflow to a supply tab is an admin task"
    Setting up which workflow appears on which tab is done through programme configuration. If you need a workflow added to or removed from a supply tab, contact your programme administrator.

---

## FLW Daily Indicator Report (CHC PRE-RCT Nigeria)

The **FLW Daily Indicator Report** is a daily early-warning view for Program 176 (CHC PRE-RCT Nigeria). It sits alongside the existing weekly audit report and is designed to surface data-quality concerns the next day rather than waiting up to two weeks for the weekly cycle to confirm a problem.

### What it shows

Each day, ten indicators are computed automatically for every FLW. The summary view presents a **14-day table** — one row per FLW, one column per day — where each cell contains a single "investigate today?" flag. At a glance you can see which workers have had concerns on which days without reading through raw numbers.

The ten indicators are:

| Indicator | What it checks |
|---|---|
| **Form volume vs. work-area building count** | Whether the number of forms submitted is plausible given the number of buildings in the FLW's assigned area |
| **Oversized households** | Whether any households recorded an unusually high number of members |
| **Rushed back-to-back visits** | Whether consecutive visits were completed too quickly to have been conducted properly |
| **Vaccine-response rate** | Whether the proportion of positive vaccine responses is within an expected range |
| **GPS camping** | Whether the FLW's GPS coordinates cluster in one spot across multiple visits, suggesting they did not travel to households |
| **Implausible travel speed** | Whether the distance between consecutive GPS points implies movement faster than is physically possible |
| **Duplicate household phone numbers** | Whether the same phone number appears across multiple households |
| **Duplicate child names** | Whether the same child name appears multiple times in a way that suggests copied entries |
| **Straight-lining on yes/no questions** | Whether a FLW answered two specific yes/no questions identically across every visit on a given day |
| **MUAC value repetition** | Whether the same MUAC measurement was recorded across multiple children in a pattern unlikely to occur naturally |

### Drilling into a day

Clicking any row in the 14-day summary table expands it to show the full detail view for that FLW. For every indicator and every day in the window you can see the actual value recorded and the threshold it is compared against, so it is immediately clear which indicator or combination of indicators triggered the flag.

---

## Per-Opportunity Audit Workflows

For programs that run audits across multiple opportunities, each opportunity gets its **own** audit workflow. The organisation responsible for that opportunity reviews their field workers' audits within that workflow and marks the run complete when the review is finished.

### How audit runs are generated

The week's audit workflows across all of a program's opportunities are generated by the **Program Audit Creator** — a dedicated workflow described in the next section. Your program administrator triggers generation from there, and the system handles every opportunity in one action.

### Viewing audit runs for an opportunity

The audit page for an opportunity shows a **single card listing every audit run**. Click any run in the list to expand it in place — the full per-field-worker breakdown appears directly beneath that run without navigating away from the page. The breakdown shows each FLW's MUAC and Other audit counts, image counts, pass/fail/pending results, and AI-flagged counts, and each FLW row links through to their individual audit detail.

Click the same run again to collapse it. You can expand one run at a time to review its detail, then expand a different run to compare, all within the same card.

If a run never completed or encountered an error during generation, the create controls still appear so that your program administrator can run it again.

### Viewing an already-created audit run

When you click through from the Program Audit Creator into a per-opportunity audit run that has already had its audits created, the audit creation controls (date-window picker, sampling rates, and Create button) are replaced by a short read-only summary — for example, **"Audits created — view only · window · N sessions"**. This makes it immediately clear that the run is already under way and that no further setup is needed.

If a run never completed or encountered an error during generation, the create controls still appear so that your program administrator can run it again.

### Marking a run complete

Each per-opportunity audit workflow has a **Mark Run Complete** button. This button is **disabled** until every audit in that run is finished. While audits remain open, the button shows a count such as **"3 of 7 audits still open"** so it is always clear how much work remains.

Once all audits are done the button becomes active. Clicking it locks the run as a completed historical record in the same way as concluding any other workflow run.

!!! note "You cannot mark a run complete while audits are still open"
    The gate is enforced automatically — there is no way to bypass it. If the button is still disabled, check which rows still have open audits and resolve them before trying again.

---

## Program Audit Creator

The **CHC PRE-RCT — Program Audit Creator** workflow lets you generate audits across all opportunities in the program in a single step. When you open the Generate screen, you will see an audit window date range followed by a **Filters** section, and then the **Generate** button.

### Generate screen filters

The Filters section contains three optional controls. Leaving any filter empty includes everything — the behaviour is identical to how the workflow worked before these filters were added.

**Pass Threshold**

A slider ranging from 75% to 100% (default: 100%). This sets the minimum percentage of assessments that must pass for an audit to be marked "Pass" overall. Lowering the threshold means more audits will qualify as passing; keeping it at 100% requires every assessment to pass.

**Deliver Unit Type**

A set of checkboxes populated automatically from the visits recorded across the selected opportunities. Check one or more types to include only visits of those types in the generated audits. If no boxes are checked, all deliver unit types are included.

**Visit Type**

Checkboxes for the visit's payment status. The available options are:

| Option | What it includes |
|---|---|
| Pending | Visits awaiting approval |
| Approved | Visits that have been approved for payment |
| Rejected | Visits that have been rejected |
| Over Limit | Visits that exceed the payment cap |
| Duplicate | Visits flagged as duplicates |
| Trial | Trial or test visits |

Check one or more options to restrict the audits to visits with those statuses. If no boxes are checked, all visit types are included.

These three filters work together: only visits that match every checked filter are included when audits are generated. Using the same filter settings across a weekly run ensures all four opportunities are audited consistently with a single Generate click.

### Run list — audit window display

On the workflow run list page, each Program Audit Creator run shows its audit window (for example, **2026-06-22 – 2026-06-28**) beneath the run number, once a window has been set for that run. This makes it easy to identify which week a run covers without opening it.

### What it does

When a program administrator opens the Program Audit Creator for a given week, clicking **"Generate audit runs for all N opportunities"** (where N is the number of opportunities configured for your program) fires the program run. The system immediately dispatches an audit-creation job for every opportunity at the same time — all opportunities generate concurrently rather than one after another.

### Marking the program week complete

The Program Audit Creator's run can only be **marked complete once every organisation has finished their audits**. The completion button remains disabled until all per-opportunity runs across the program have been marked complete. This ensures the program-level record accurately reflects that all work is done before the week is closed out.

While organisations are still working, the creator's run shows how many per-opportunity runs are still open, so it is always clear what remains.

### Audit Program Report

The **Audit Program Report** is a read-only cross-opportunity view. It rolls up every opportunity's audit workflow for the week into one place so program administrators can see the full picture without opening each workflow separately. For each opportunity it shows:

- Overall completion status (how many audits are done vs. still open)
- Pass, fail, and pending counts for each audit track

Clicking into any opportunity's row drills down to the individual audit sessions for that opportunity, with direct links to open each session.

!!! note "The Audit Program Report is a viewer only"
    Generation of the week's audit runs happens in the Program Audit Creator, not here. Use the Audit Program Report to monitor progress and navigate to individual sessions; use the Program Audit Creator to kick off and track the generation step.

---

## Bulk Image Audits

### Session labels

When a bulk image audit covers every field worker together, the run screen labels it **"All FLWs (N)"** — where N is the number of field workers included — so it is immediately clear the review spans the whole group. Sessions scoped to a single field worker continue to show that individual's name.

### Previously-audited image badges

When reviewing images in the bulk image audit grid, any photo that was already given a verdict in an earlier **completed** audit shows an **Audited** badge displaying that prior verdict — for example, **Audited: Passed**, **Audited: Failed**, or **Audited: Dup·Fake**. Hovering over the badge shows the date of the earlier audit.

This lets reviewers see at a glance that a decision already exists for a photo before assigning a new one. A photo never shows a badge from the audit currently being reviewed — the badge only ever reflects *other* completed audits.

---

## Weekly Dual-Track Image Audit

The Weekly Dual-Track Image Audit workflow reviews photos submitted by field workers using two independent tracks: AI classifiers that examine each image, and visit clustering that groups visits by time and location to spot suspicious patterns. Both tracks feed into the AI summary and bulk assessment tools.

### Opportunities & image types tile — choosing AI classifiers per path

The **Opportunities & image types** tile lets you choose, for each image path, which AI classifiers should review it. The three available classifiers are:

| Classifier | What it checks |
|---|---|
| **Hyperzoom** | Whether the photo appears to have been taken with abnormal digital zoom, which can indicate a photo was not taken in the field |
| **MUAC Mismatch** | Whether the MUAC tape reading visible in the image is inconsistent with the value recorded in the form |
| **KMC Scale Comparison** | Whether the scale used in a KMC (Kangaroo Mother Care) weight check matches expected equipment |

Each image path shows a row of checkboxes — one per classifier. Tick the classifiers you want applied to that path. Checkboxes that do not apply to a given image type are greyed out and cannot be selected, so you will only ever see relevant options for each path.

!!! note "Existing configurations are unaffected"
    Any image path you have not explicitly changed keeps behaving exactly as it did before this option was introduced. You do not need to review or re-save existing setups unless you want to change which classifiers run.

---

## Taking Actions from a Report

Some reports can offer **action buttons** — for example, **"Initiate AI coach"** or **"Create follow-up task"** — that let you act on the data you are looking at without leaving the page. The same actions can also be run by an AI assistant. Both features are off by default and must be switched on for each report individually.

### Running an action from a button

Clicking an action button opens a confirmation screen before anything happens. The confirmation shows:

- Exactly which workers the action will reach
- What the coaching bot will be told
- Which bot will be used (you can choose if more than one is available)

Nothing is sent until you press **Confirm**. Once you confirm, the page shows each worker's result as it completes, so you can see in real time which actions succeeded.

### Running an action from an AI assistant

An AI assistant — either the agent panel on the report itself or your own assistant connected to Connect Labs — can run the same actions. The assistant must show you the same confirmation preview before acting, and it acts as you, using your access and permissions. It cannot bypass the confirmation step.

### The agent panel on a report

When the agent panel is switched on for a report, an AI assistant appears alongside the report. The assistant:

- Sees what you are currently looking at on the report
- Follows you as you drill into an organisation or an individual worker
- Can read the report's indicators, what "red" means for each one, and how each is calculated

This means you can give the assistant instructions like **"start AI coaching for everyone with a red metric"** and it will identify the right workers from the live report data and walk you through the confirmation before sending anything.

### What an AI assistant can see in Open Chat Studio

When an AI assistant reads Open Chat Studio chat sessions through Connect Labs, it sees only what your own OCS account can see — not every bot's sessions across the whole team. This means the assistant's view of conversations is scoped to your connection, the same as if you logged into OCS directly.

If you have not yet connected your OCS account, the assistant will prompt you to do so at **Settings → Open Chat Studio** (or follow the link it provides). Web dashboards are unaffected by this change — they continue to work as before.

!!! note "These features are off unless switched on for your report"
    Action buttons and the agent panel are not available on every report. If you do not see an action button or an agent panel on a report you work with, the feature has not yet been enabled for that report. Contact your program administrator if you believe it should be turned on.

---

## Coaching Workers from a Run Page

When you ask the canopy agent to coach a field worker from a Labs run page, the agent can show a **coaching card** directly in the chat. The card displays:

- The worker's name
- The topics the coach will raise
- The first message the worker will receive
- A picture of the worker's figures

### Connecting Open Chat Studio before the card loads

Every coaching send — including test sends — runs on your own Open Chat Studio (OCS) connection. Because of this, the card checks your OCS connection before showing anything else. If you are not yet connected, the card shows only:

> **Connect Open Chat Studio first**

with a **Connect Open Chat Studio** button and an **I've connected — continue** link that rechecks the connection. The rest of the card appears once your connection is confirmed.

### Sending from the card

The card has one primary action and a quiet secondary link:

| Action | What it does |
|---|---|
| **Send to \<worker\>** | Sends the coaching message to the field worker |
| **Send a test to me instead** | Switches the card to test mode — enter your PersonalID username, then click **Send test** to preview and send in one step (Dimagi staff only) |

Leaving the card without clicking **Send to \<worker\>** simply means you are not ready yet — there is no separate "Not yet" button.

!!! note "You decide when coaching is sent — the agent never sends it automatically"
    Sending a coaching message is always your action, triggered by clicking **Send to \<worker\>** on the card. The agent will show you the briefing and tell you where to click — either **Send to \<worker\>** on the card in canopy, or **Start coaching** on the Labs run page itself — but it will never send on your behalf. If you prefer to act from the run page rather than the chat, the **Start coaching** button there works exactly as it always has.

!!! note "If a test send can't go through"
    If **Send test** cannot complete, the card now tells you why underneath the button instead of leaving the button stuck on "Sending…" indefinitely. The most common reason is that your Labs account is not connected to Open Chat Studio. In that case the card shows "Connect Open Chat Studio in Labs first, then Send test again" with a **Connect it** link. Follow that link, connect your account, then return to the card and try **Send test** again.

!!! note "If Open Chat Studio refuses a coaching send"
    When Open Chat Studio refuses to start a coaching conversation, the run now records the specific reason that Open Chat Studio returned, rather than a generic refusal message. The card and the agent will show you that reason directly — for example: "Open Chat Studio refused the request: Failed to create channel: Participant not found in CommCare Connect". This makes it much easier to understand what went wrong and whether you need to take action (such as checking that the worker is registered in CommCare Connect) or contact support.

### Choosing what the worker's picture shows

When preparing coaching — either through the canopy agent card or via **Start coaching** on the run page — you can now choose what chart the worker receives in their picture. The options are:

| Picture option | What the worker sees |
|---|---|
| **Their own figures** | The worker's results for the topics being coached — the same chart style as today |
| **Peer comparison** | How the worker's figures compare with others on the same run; other workers appear only as "Peer A", "Peer B", and so on — never by name |
| **Week by week** | The worker's figures broken down week by week, so they can see how their performance has changed over time |
| **Custom chart** | A chart of your own design |

Every number in the picture comes from Labs, and every picture is drawn in Connect's style regardless of which option you choose.

The picture shown on the card is exactly what the worker will receive — it is not recalculated or regraded after you approve it. What you see is what they get.

!!! note "Worker names must not appear in coaching notes"
    A coaching note that names another worker will be refused. Workers must only ever see peers anonymously. If your note includes another worker's name, remove it and try again.

### How the worker's figures picture looks

The **"Your figures"** picture a worker receives as part of a coaching message is now drawn as a proper chart in Connect's own style. Each topic is shown with its label, its figure, and a bar. The bars are coloured to match Connect's standard status colours:

| Bar colour | Meaning |
|---|---|
| Red | Off target |
| Amber | On watch |
| Green | On target |

The chart uses Connect's typography and deep-purple title styling, so it looks consistent with the rest of the Connect experience rather than a plain data table.

This is the first stage of coaching pictures that can be shaped further — for example, to add anonymous peer comparisons or a trend line. Those capabilities will arrive in later updates.

### Case coaching — talking to a worker about one baby

In addition to coaching on indicator scores, the agent can now coach a field worker about a **specific baby**. Labs reviews each baby's recent visits and identifies one of four stories that best describes their situation. Every figure in the coaching comes from that baby's own visits.

#### The four stories

| Story | What it means |
|---|---|
| **Danger sign recorded — not referred** | A danger sign was recorded for the baby but the baby was not referred for follow-up care |
| **Weighing to check** | A recorded weight is hard to believe and should be verified |
| **Weight has stalled** | The baby's weight has stopped growing while skin-to-skin time is also falling |
| **Growing well** | The baby is growing healthily — an opportunity to recognise the worker's good practice |

Each baby gets one story, and Labs only surfaces babies whose story happened recently — within 30 days of the baby's latest visit.

#### Case coaching pictures

Each story has its own picture designed to be read on a phone. The picture type is determined by the case state recorded in the registry for that baby:

| Story | Picture |
|---|---|
| **Growing well** | The baby's weight line climbing above the healthy-growth band, with a "Great work!" badge |
| **Weighing to check** | The doubtful weighing circled on the growth line, with a four-step weighing checklist |
| **Weight has stalled** | A flat growth line, with skin-to-skin hours per visit shown as bars |
| **Danger sign** | A card listing the signs recorded, "Not referred", and what to do next |

!!! note "Sending case coaching on synthetic KMC opportunities"
    On synthetic KMC opportunities used for testing, the coaching card offers only **Send to me (QA test)** — messages cannot be sent to real workers from these opportunities.

#### How the briefing is built

When the agent prepares a case coaching conversation, the briefing it shows you comes directly from the **case state** recorded in the registry for that baby. Each case state carries its own coaching guidance, which appears in the briefing immediately after the topic name:

- **What it means** — a plain-language description of the baby's situation
- **How to talk about it** — suggested language and tone for the conversation
- **The step to agree** — the specific action the worker and coach should agree on
- **What it does not tell you** — important caveats to keep in mind

This means the briefing reflects whatever guidance has been configured for that case state in the registry, rather than fixed text. If the guidance for a state is updated in the registry, future briefings will pick up the change automatically.

The picture the worker receives is drawn using the picture type that the case state names — so different states can produce different picture styles without any further configuration in Labs.

#### How the agent suggests a case coaching conversation

For each worker on an opportunity, Labs lists — per story — the babies that are currently eligible. The canopy agent panel uses this list to suggest one conversation per worker. You review the suggestion and approve it before anything is sent.

!!! note "Saved run weeks record eligible cases"
    Each saved week of the KMC Opportunity Report records which babies were eligible for which story. This means the agent can see what earlier weeks offered, so suggestions take previous opportunities into account.

#### Starting a test case coaching conversation from the worker review

The KMC Worker Review's case panel includes a **Coach about this baby** button. This lets you start a test coaching conversation about one specific baby directly from the baby's case panel, without going through the canopy agent.

The button appears when two things are true:

- The workflow has a coaching action set up.
- The baby's case is in a recognised case state in the registry.

Clicking the button opens the coaching dialog, which shows:

- The picture the coach will send
- The baby's story with its supporting facts
- The first message the worker would receive
- The exact briefing

**Test sends only.** The only option available from this button is **Send to me (QA test)** — the conversation goes to your own phone. There is no option to send to the worker from this button. Labs remembers your PersonalID username in your browser, so after your first test send, subsequent sends need just one click.

---

## Pipeline Data Sources

Pipelines can pull data from CommCare form submissions or from external files such as Google Drive exports. The two source types work differently and have different access rules.

### Supply data as a pipeline source

Workflows can now use **supply data** as a first-class data source, alongside CommCare form submissions and Drive files. This means stock views — covering what field workers hold, what the stores contain, orders, tenders, and more — can be built into workflows and updated per programme or opportunity without a software deployment.

Supply pipelines read data with the same access rules as the Supply pages elsewhere in Connect Labs. A workflow reading supply data across several opportunities (or even across programmes) works the same way programme-level reports already do — it spans the opportunities you configure it for and shows only what you have permission to see.

The Supply Stock page links directly to any supply workflow that has been set up for your programme or opportunity.

### Google Drive pipelines scoped to a whole program

A pipeline can be configured to read a Google Drive file that covers an **entire program** rather than one opportunity. The Connect Interviews dashboard — whose interview exports span every cohort — is the first dashboard to use this.

**How access works**

Only staff in the organisation that **manages the program** can see data from a program-scoped Drive pipeline. Staff whose organisation runs one of the program's opportunities (partner network organisations) cannot. This means one cohort's partner never sees another cohort's raw interview answers, even though the underlying file contains data for all cohorts.

**How data is read**

The Drive file is read **once for the whole program**. Before this change, a program dashboard spanning many opportunities would have counted every row in the file once per opportunity — potentially inflating every figure by the number of opportunities. With a program-scoped pipeline the file is processed a single time, so counts and aggregations are correct regardless of how many opportunities the program contains.

**How caching works**

Once a Drive file has been read, Connect Labs keeps the processed data in cache and reuses it until the underlying file in Drive changes — or for up to a week, whichever comes first. Previously, the cache expired every hour regardless of whether the file had changed, so the first person to open the dashboard after an idle hour would wait for a full rebuild. On the interview-classification dashboard that rebuild took around 16 minutes. Now, a cold load only happens when it needs to — when the file genuinely has new content — and subsequent opens are fast for everyone.

**Limiting which columns are read**

A Google Drive pipeline can now declare a list of the specific columns it actually uses. When a column list is present, Connect Labs keeps only those cells from each row and discards the rest before caching. This means a wide export file where the dashboard only reads a handful of columns loads and caches a fraction of the data compared to reading the whole file.

- **If you omit the column list**, every column in the file is kept — exactly as before. Existing pipelines are unaffected.
- **If a column list is present but a field in the pipeline tries to read a column that is not on the list**, the pipeline cannot be saved. The error message names every missing column and the field that tries to read it, so you know exactly what to add to the list (or correct in the pipeline). This prevents dashboards from silently showing empty values because a column was accidentally left off the list.

If you are setting up or editing a Google Drive pipeline and you want to use this feature, ask your program administrator or the person who configured the pipeline to add the relevant column names to the pipeline's data source settings.

**Setting one up**

Program-scoped Drive pipelines are built through the labs MCP. The steps are:

1. Create the pipeline at the **program** level (not under an individual opportunity).
2. Preview the pipeline to confirm the data looks correct.
3. Create a program-owned dashboard and attach the pipeline.
4. Enable **load on demand** if you want the data to refresh only when a user opens the dashboard, rather than on a fixed schedule.

!!! note "Program-scoped Drive pipelines are separate from opportunity-level Drive pipelines"
    If your program already has Drive pipelines attached to individual opportunities, those are unaffected. A program-scoped pipeline is a distinct configuration that sits at the program level and is subject to the managing-organisation access restriction described above.

### Multiple summaries from a single pipeline

A summary pipeline can now produce several different breakdowns in one pass rather than requiring a separate pipeline for each breakdown. For example, instead of one pipeline for totals by questionnaire, another for totals by question, another for totals by state, and so on, a single pipeline can declare all of those as named **groupings** and compute them all together from one read of the data.

Each grouping can also break down by several fields at once — for example, question × answer type × state — without needing a separate pipeline per combination.

When a dashboard reads a pipeline that uses this feature, it receives all the summaries together as a single list of rows. Each row identifies which grouping it belongs to, so the dashboard can separate them and display each breakdown in the right place.

**What this means in practice:**

- Dashboards that previously required many pipelines to cover different breakdowns can now be powered by far fewer.
- Figures are computed consistently because all breakdowns come from the same single read of the underlying data.
- Existing pipelines are unaffected — this is an optional capability available to new and updated pipeline configurations.

---

## Pages

A **page** is a screen built with the same workflow tools as a regular workflow, but it has no runs. Instead of collecting data over a date range and producing a run to review, a page simply displays what an organisation, program, or opportunity holds — with links into each — and can show the latest run of any workflow you are able to open.

Pages are useful for landing screens and summary views that you want to keep permanently visible without starting a new run each time.

### How pages are different from workflows

| | Regular workflow | Page |
|---|---|---|
| Has runs | Yes | No |
| Workflows list button | **Start run** | **Open page** |
| Built with workflow tools | Yes | Yes |
| Can show pipeline data and worker details | Yes | Yes |
| Can open visit photos and draw maps | Yes | Yes |
| Can create tasks or audits (with confirmation) | Yes | Yes |
| Can start AI coaching conversations (with confirmation) | Yes | Yes |
| Can save run state or complete a run | Yes | No |

Pages can now be built with the full set of workflow tools. They can show pipeline data and worker details, open visit photos, draw maps with admin boundaries and map tiles, and create tasks or audits — with Labs asking for confirmation first, the same way a protected workflow does. The only things a page cannot do are those that require a run: saving run state, completing a run, running a declared action, or running a background job.

### Context picker on a page

When you open a page, the context picker in the header identifies what you are looking at:

- An **organisation's page** shows **Org: \<name\>** in the header.
- A **program's page** shows the program name.
- An **opportunity's page** shows the opportunity name.

This replaces the yellow **Select Context** button that previously appeared when no context had been chosen. You no longer need to select a context manually — opening the page sets it automatically.

### Access to workflows shown on a page

A page can display the latest run of other workflows. You will only see a workflow's run on a page if you have access to open that workflow directly — the same check that applies when you open it from the Workflows list. This applies to all workflows, including synthetic (labs-only) ones.

### Actions on a page

A page can have buttons that trigger actions — the same types of actions a report can trigger — scoped to the organisation, program, or opportunity the page belongs to:

- **Create follow-up tasks** for workers
- **Start an AI coaching conversation** with workers

When you click one of these buttons, Labs opens its confirmation dialog showing you exactly which workers are affected and what will be sent. Nothing happens until you confirm. This is the same "nothing happens until you confirm" protection that applies to protected workflows.

!!! note "Coaching from a page vs. coaching from a report"
    When coaching is triggered from a page, the message sent is the one the page itself declares. Briefings, pictures, and case conversations — which are drawn from a report's saved figures — are only available from reports, not from pages.

### How pages handle runs and links

A few behaviours are worth knowing when you share or follow page links:

- **Run numbers in a page's address are ignored.** If a page address includes a run number (for example, because someone copied it from a workflow run), the page simply opens as normal — pages have no runs, so the number has no effect.
- **A workflow's run page only shows runs for that workflow.** Runs from other workflows are never mixed in.
- **Relative links inside a page open where they point.** Previously these could be refused; they now work as expected.
- **Pages draw correctly under all allowed addresses.** If Labs is opened under an alternative allowed address (for example, a local development address), pages render properly rather than showing a blank frame.

### Building a page

Pages are built with the standard workflow tools. To create one, start from the **Page** template in the workflow builder, or use the **New page** button on the Pages list. Once published, the page appears in the Workflows list with an **Open page** button in place of **Start run**.

!!! note "Pages cannot be started as runs"
    A page cannot be started as a run — this applies to pages created from the blank page template as well as any other page template. If you need to collect data over a date range and review it, use a regular workflow instead.

### Managing pages for a scope

An organisation, program, or opportunity can have **several pages**. The **Pages list** at `/labs/p/<org|programme|opportunity>/<key>/pages/` shows every page belonging to that scope — for an organisation, this includes its own pages and those of its programs. For each page you can see where it lives and which one is currently set as the home page.

Anyone who can use the scope can view the Pages list.

#### Creating a new page

If you can change Settings for the scope, a **New page** button appears on the Pages list. Clicking it asks for a title and an address, then opens the new page in the editor. You can also mark it as the home page at the same time.

#### Choosing the home page

Anyone who can change Settings for the scope can click **Make home** next to any page on the Pages list to set that page as the home. You can also choose the home page from **Settings → Labs**, which now shows a list of the scope's pages to pick from rather than requiring you to type a workflow id. The JSON editor is still available under **Advanced: edit as JSON** for cases where you need it.

When you are editing a page, **Pages** and **Make this the home page** links appear next to the Settings link so you can manage the scope's pages without leaving the editor. If a scope has no home page set, those links point to the Pages list so you can set one.

### Editing a page

The **Edit page** link appears for anyone who can change Settings for the organisation, program, or opportunity that owns the page. If you can view a page but do not have Settings access for its scope, the link is not shown — and Labs will refuse any attempt to save edits even if you navigate directly to the editor's address.

### Addresses for pages

Each level of Labs has its own address for its page:

| Level | Address |
|---|---|
| Organisation | `/labs/p/org/<organisation>/` |
| Program | `/labs/p/programme/<id>/` |
| Opportunity | `/labs/p/opportunity/<id>/` |

!!! note "Old page links"
    The previous page addresses at `/labs/p/<name>/` no longer exist. If you follow an old link, Labs will take you to the new page at the correct address when your organisation, program, or opportunity has one. If no matching page is found, you will see a message explaining that pages have moved rather than an error. Update any bookmarks or shared links to use the new addresses shown in the table above.

### Setting an organisation's home page

An organisation can have one page designated as its **home page**. When someone picks that organisation in Labs — or follows a link to `/labs/overview/?organization_id=<organisation>` — they land on the home page instead of the default overview.

To set the home page, go to the organisation's **Settings** and choose the page you want visitors to land on from the list of the organisation's pages. You must have access to the program or opportunity behind the page in order to set it as the home page, and visitors will only be taken to the home page if they have that same access.

!!! note "Only pages can be set as the home page"
    Settings will only accept a page as the home page — you cannot set a regular workflow (one with runs) as the home. If you try to select a regular workflow, Settings will refuse it. If an address that was previously saved as a home is not a page, opening it will show a "this home is not a page" message rather than drawing anything. Pages created from the "Page" starter before pages were formally labelled as pages still count as pages and continue to work as homes.

### Pages in the Supply tab

A page can also be set to fill a **Supply tab**. When configured this way, the page opens inside the Supply header without starting a run. This lets you show stock summaries, links to supply workflows, or other supply-related content directly from the Supply tab.

The Supply tab opens only for people who have access to the program or opportunity it is linked to. Setting up a Supply tab also requires access to that program or opportunity. A program can hide or rename a Supply tab that its organisation added — use the **Hide** button in Settings to do this.
