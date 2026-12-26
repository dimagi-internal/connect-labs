# Solicitations

The Solicitations module manages requests for proposals (RFPs) and expressions of interest (EOIs). An organisation posts a call for partners, other organisations respond, and the organisation that posted it reviews and scores the responses and makes an award. Any organisation can run its own calls, the same way any organisation can run a programme in Supply.

---

## Where Solicitations Live, and Who Sees What

Every call belongs to an **organisation** — the one that posted it. That organisation's members manage the call and are the only people (apart from Dimagi platform support) who can read the responses to it.

| Page | Address | Who can open it |
| ---- | ------- | --------------- |
| **Calls for partners** | `/solicitations/` | Anyone, signed in or not. Every call — open and past — listed as cards or as a table (use the **Cards \| Table** switch, at the right of the filter row, to switch; your filters are kept when you switch). The table shows Call, Status, Date, Program and Where columns; signed-in people also see Applicants and Organizations counts and a **This round on the marketplace** link. Visitors who are not signed in never see how many organisations applied. The same keyword search and organisation, type, and program filters apply in both views. Open marketplace EOIs appear on this list too — see below. |
| **A past call** | `/solicitations/past/<name>/` | Anyone. One of the calls Dimagi ran on the Connect marketplace before calls were posted here (see **Past calls** below). |
| **A call** | `/solicitations/<number>/` | Anyone, for a listed call. Shows who posted it, the deadline, what it asks and how responses are scored. Long calls have a key-facts strip and an **On this page** index. |
| **An organisation's calls** | `/solicitations/o/<organisation>/` | Anyone. The organisation's open calls and its past ones (Dimagi's page also lists the past marketplace calls). The marketplace page for an organisation links here when it has listed calls. |
| **Manage calls** | `/solicitations/o/<organisation>/manage/` | Members of that organisation, and platform support. Every call the organisation owns, including drafts and unlisted calls, with how many responses each has, and a **New call** button. |
| **Responses, scoring and award** | from the Manage page | Members of the owning organisation, and platform support. |
| **Review tab (AI, then people)** | `/solicitations/<id>/review/` — linked from the responses page | Members of the owning organisation, and platform support only. To anyone else, every page under this address is "not found". This is the single review view for all calls — the older basic owner pages are no longer used. |
| **Your response** | linked from the call | The person who submitted it. |

**Solicitations** is in the left-hand menu for everyone — it appears as **Marketplace** in the far-left rail, with no separate Solicitations megaphone icon. The menu items you see depend on whether you are signed in:

- **Visitor (not signed in):** Programs, Calls for partners, Supplier marketplace.
- **Signed-in person:** the full menu, which no longer includes a separate "Expressions of interest" item.

**Manage calls** (`/solicitations/manage/`) lists the organisations you can manage calls for; if there is only one, it takes you straight there. If there are none, it explains how to get access: you are a member of an organisation either through CommCare Connect (when the organisation is registered in labs) or because someone who manages it in labs added you. Seeing an organisation's programme in the context selector does not make you a member of it.

A call that is **not listed** does not appear in the directory or on the organisation's page; only the organisation that owns it, platform support, and people who already responded to it can open it. A **draft** is visible only to the organisation that owns it. A response that is not yours looks exactly like one that does not exist ("not found").

**The demo organisation.** `solicitations_seed_demo` makes an invented organisation, "Kestrel Community Health (demo)", with three open calls for showing the module to others. Its calls are **not listed**, so nobody finds and answers them by accident, but anyone you send a link to can open them, at the call's own address or the demo organisation's page (`/solicitations/o/<demo organisation>/`). Every one carries a **Demo call — invented organisation** banner.

**Past calls.** The calls for partners Dimagi ran on the Connect marketplace (the expressions of interest and requests for proposal recorded in the LLO Directory) are listed under **Past calls** at the bottom of `/solicitations/`, grouped by the year they ran, and on Dimagi's organisation page. Dimagi owns every one of these past rounds — CHC, KMC, Readers, malaria, RUTF, chlorine, and any new round added to the LLO Directory's EOI/RFP tab. Each card shows the program it was for, with the program's picture, the countries it covered and when it was published. The existing keyword search and the organisation and type filters all cover past calls, and there is a dedicated **program** filter for them. A past call's page shows its type, program, countries, and its published, deadline and decision dates, along with a **Read the announcement** button that opens the original public announcement. They are an archive: nobody can respond to, edit, review or award one here, and nothing about who applied is shown. If you are signed in you also see how many organisations applied, and a link to the call's page on the marketplace (which lists the applicants, behind the labs login). The marketplace's page for a finished call links back here with **Public call page** — that is the link to send to someone outside labs.

**Open marketplace EOIs on the open list.** When the Connect marketplace has a live EOI — one that is currently accepting expressions of interest — it appears as the first card on the open list at `/solicitations/`. It shows an **Open** chip and its deadline, and links to its own page where you can read the announcement. The open count at the top of the page and any empty-state message include it. All four filters (keyword search, organisation, type, and program) apply to it in the same way they apply to calls created inside Solicitations. Once the round closes, the card moves to **Past calls** as before.

**The Marketplace landing page is now public.** A visitor who is not signed in can open the Marketplace home page and see the programs, what each has delivered, which are live, what is open, and financial information (paid out, still funded, startup and supplies — displayed at the owner's discretion). The applicant counts, the "who delivers / who has applied" links, and the network link are shown only to signed-in people.

**Program pictures.** Every program has its own picture on its call cards. Rounds with no specific program, or that span multiple programs (such as matching grants or learning partner calls), show a picture in the same style as the program pictures — a field worker with a tablet and a second person, joined by a dotted line of organisations — rather than a bare colour bar.

**On a round's marketplace page**, the section previously labelled "The form" is now labelled **Response Form**.

**Who belongs to the Dimagi organisation.** Anyone with a `@dimagi.com`, `@dimagi-ai.com`, or `@dimagi-associate.com` address is automatically a member of the Dimagi organisation in Solicitations. This means Dimagi associates can manage Dimagi's calls and, because Dimagi owns all past EOI/RFP rounds, can access responses to those rounds through the same Manage calls page that any organisation member uses. Associates are also treated as Dimagi staff everywhere else in labs — they can open synthetic (labs-only) programs and opportunities, pick them in the program picker, and change who may see a synthetic opportunity, exactly as `@dimagi.com` and `@dimagi-ai.com` staff can. Being a member of the Dimagi organisation in Solicitations does not grant access to admin pages, Settings, or any other staff-only area — those remain unchanged.

**Status shown on every call:**

| Status | Meaning |
| ------ | ------- |
| **Open** | Taking responses: published, and the deadline (if there is one) has not passed. A call stays open until the end of its deadline day. |
| **Closed — deadline passed** | Published, but the deadline has passed. No new responses can be submitted, and drafts can no longer be sent. |
| **Closed** | Closed by the organisation that posted it. |
| **Awarded** | A response has been awarded. |
| **Draft** | Not published yet. |

---

## Process Overview

```mermaid
flowchart TD
    A[Program team\ncreates solicitation] --> B[Program team locks\nrubric before publishing]
    B --> C[Solicitation published\nto public list]
    C --> D[Organizations\nsubmit responses]
    D --> E[Reviewers score\neach response blind]
    E --> F[Program team\nselects winner]
    F --> G[Verification contract\nawarded first]
    G --> H[Full award issued\nand fund allocated]
```

---

## For Program Managers (Creating & Managing)

### Creating a Solicitation

Click **Marketplace** in the left-hand menu, then **Manage your calls**, pick your organisation, and click **New call**. The form asks which organisation the call is **from**: you can choose any organisation you are a member of. Only that organisation's members (and platform support) will see the responses.

Fill in:

| Field               | Description                                                                          |
| ------------------- | ------------------------------------------------------------------------------------ |
| Title               | Name of the solicitation (e.g., "Expression of Interest: OCS Implementation – Niger 2026") |
| Type                | Expression of Interest or Request for Proposals                                      |
| Description         | Full context: program background and what you're looking for                         |
| Scope of Work       | What the implementing organization must do                                           |
| Budget              | Maximum funding available                                                            |
| Deadline            | When responses are due                                                               |
| Evaluation criteria | What you'll score responses on                                                       |
| Response template   | Questions responding organizations must answer                                       |
| Status              | Draft (not yet public) or Published                                                  |

After you save a new solicitation, Labs takes you directly to that solicitation's responses page so you can monitor for incoming submissions right away.

**Scores visible on the responses list.** Each applicant's score is shown directly on the responses list, alongside the applicant's name — you no longer need to open the Actions column to see it.

**Programme tag:**
Every solicitation now carries a programme tag drawn from Connect's standard programme names (for example, Kangaroo Mother Care, Child Health Campaign, Readers Distribution, Malaria). This tag appears on the marketplace home page, the solicitation page, and the organization page. When creating a solicitation, select the programme it belongs to so organizations can find it through the programme filters and so it is clearly distinguished from other rounds — for example, "CHC 2024 — Northern Nigeria" and "CHC 2025 — East & Southern Africa" appear as separate, clearly labelled rounds rather than both showing as "CHC".

**AI-assisted criteria generation:**
Click **Generate Criteria** and paste in text describing your program requirements, or upload a PDF. The AI will suggest a structured set of evaluation criteria and scoring weights. Review and adjust the suggestions before saving.

**Adding context to response questions:**
When building your response template, each question has an optional **Framing** field where you can write one or two sentences explaining why you're asking that question. This framing appears above the question prompt on the public solicitation page, displayed in muted italic text, so respondents understand the intent behind the question — not just what you're asking. Framing is optional; questions without it display exactly as before.

**Grid questions and rankings:**
Choose **Grid (one choice per row)** as a question's type to ask several things against the same set of answers, for example "Which of these programmes would you want to deliver?" with a row per programme and columns **1st choice**, **2nd choice**, **3rd choice**. Type the rows and the columns one per line. Respondents see a table and pick one answer in each row.

Tick **One choice per column** to make the grid a ranking: each column can then be picked in only one row, so a respondent can name just one 1st choice, one 2nd and one 3rd. Picking "1st choice" in a second row clears it from the first, the same as a Google Form's "Limit to one response per column". Without this option, nothing stops a respondent marking every row as "1st choice".

Marking a ranking **Required** means the respondent must use every column — one row for each rank — before they can submit. They can still save a draft with the ranking partially filled in.

The question input box in the template editor automatically expands to fit longer question text, so lengthy questions are always fully visible as you type.

The published solicitation shows the number of questions in the response template. This count is phrased correctly for any number — for example, "1 question" or "3 questions".

!!! info "Validation errors on the creation form"
    Labs now checks that all fields are in the correct format when a solicitation is saved. If something is wrong — for example, a deadline that isn't a valid date, an evaluation criterion missing a name, or a response question that references something that no longer exists — you will see an inline error message on the relevant field. Correct the flagged fields and save again. These checks prevent incomplete or misformatted solicitations from being stored silently.

### Locking the Rubric Before Publishing

For survey-firm procurements and any solicitation where a defensible, consistent scoring process matters, Labs lets you lock the evaluation rubric before the call goes public.

**How it works:**

1. Build and review your evaluation criteria — either manually or using **Generate Criteria**
2. Click **Lock Rubric** once you are satisfied with the criteria and their weights
3. Publish the solicitation

Once locked, the criteria and their weights are fixed for the entire period the call is open. No reviewer or program manager can modify them while the solicitation is published. This ensures every applicant is scored against exactly the same standard.

A **Rubric locked before publishing** badge is displayed on the solicitation page and on the responses list, so reviewers and program managers can see at a glance that the scoring framework was set before any applications came in.

!!! warning "Locking is permanent while the solicitation is open"
    You cannot unlock or edit the rubric after locking without first returning the solicitation to Draft status. If you need to revise the criteria, set the solicitation back to Draft, make your changes, lock again, and republish. Do not republish until you are confident the criteria are final — applicants who submitted under the previous criteria will have answered questions calibrated to the original rubric.

### Creating a Solicitation from a Micro-Plan

If your solicitation is tied to specific geographic areas already defined in Labs, you can start directly from a micro-plan or plan group rather than writing the solicitation from scratch.

**From a plan group:**
Go to the plan group's management page and click **Create solicitation**. The solicitation form opens pre-filled with a title and scope of work drawn from the region, and with all plans in the group already attached as coverage areas. The pre-filled title does not repeat the place name — if the group and region share a name, it appears only once.

**From a single plan:**
Go to the plan's review page and click **Create solicitation**. The form opens pre-filled in the same way, with that one plan attached as a coverage area.

In both cases, the coverage areas are shown on a map on the creation form, with the actual ward boundaries drawn for each attached plan. You can edit any pre-filled field before publishing. Once you save the solicitation, Labs takes you directly to that solicitation's responses page. The attached plans become a fixed snapshot — later edits to the underlying micro-plans will not change what is shown on the published solicitation.

The coverage areas are displayed on the public solicitation page — both as a map showing the ward boundaries and as a list — so applicants can see exactly which areas are on the table. The ward count is shown at a readable size alongside the map.

!!! info "Plans are captured as a snapshot"
    Because coverage areas are fixed at the time the solicitation is created, any changes you make to a micro-plan after that point will not be reflected in the solicitation. If your plans change significantly before the deadline, you will need to update the solicitation's coverage areas manually or create a new solicitation.

### Choosing Where the Work Happens

A call that is not started from a micro-plan has a **Where the work happens** section on its form, with two choices:

- **Anywhere** (the default): respondents are asked **Where do you work now?** and add every place they work today. A submitted answer is also kept as the organisation's own "Where we work", and an organisation that has already said starts from what it said before.
- **Only inside areas I choose**: pick one or more areas on the map, such as a state or a few districts. Respondents can then pick only areas inside them.

### Saying Where You Work

Labs first asks **Which countries do you work in?** Type one country, or several together, such as *Nigeria, Uganda*. You can also type part of a country, such as *western Uganda*, and choose the region from the results. Each country you add becomes a button that shows how far you have got, such as *Nigeria · 2 places* or *Uganda · needs detail*. Click a button to add places in that country, in a list or on the map beside it. **Next** takes you to the next country that needs detail.

If you work everywhere in a country, tick **We work across all of** that country. If you leave a country without any places, Labs asks about it once when you send the form. You can still continue, and your answer is kept as the country with no places given.

When a call covers only certain areas, Labs skips the first question and opens the country the call covers.

### Adding Places on the Map

Wherever Labs asks for places, there are four ways to add them. They work together, so a place added one way shows up in the others:

- **Search for a place.** Type the name of a region, district or ward. Each result shows where it is, such as *Nigeria › Borno*. Common other names work too: *MMC* finds Maiduguri, and *West Nile* adds each of its districts.
- **Tick places in a list.** The list shows the country's regions. Tick a whole region, or click **Show districts** and tick the ones you want. Unticking one district of a ticked region keeps the others.
- **Click the map.** **Pick by** sets the size of area a click picks. Click again to drop it. Only levels the country has are offered.
- **Paste a list.** Click **Paste a list instead** (or **Or paste a list**), paste the places as you have them, and click **Find these places**. Check what Labs found, then click **Add ticked places**. Nothing is added before that. A name that several places share, or that is close to a place's name, is left for you to choose. Text that did not match a place is shown back to you. Labs looks in the country you have open first, then in the others you have added.

The places you have added, in every country, are listed under the map, where you can remove any of them. You can save up to 200.

### Seeing Who Works Where

Dimagi staff can open **Who works where** from **Manage calls**. Choose a place to see how many organisations say they work there now, and which ones. Each organisation counts once. One that picked a whole region counts for every district in it, and the list says so.

Organisations that answered with a country and no places in it are shown as a separate number. Tick the box to include them. The list says what each organisation told Labs, such as *All of Uganda* or *Uganda (no places given)*, and it says the same when you search for a whole country. The page also says how many organisations listed in that country have not told Labs where they work, with a link to ask them.

### Asking Many Organisations Where They Work

Platform support can ask many directory organisations at once to mark where they work, without them needing a login. Open **Manage calls**, then **Ask organisations where they work** (also at `/solicitations/area-links/`).

1. Narrow the list by name, country, the EOI round they applied to, or **Only those that haven't said where they work**, then tick the organisations you want.
2. Choose how many days each link lasts (up to 90; the default is 30).
3. Then either:
   - **Make links**: one private link per organisation, shown once on the page to copy and send yourself.
   - **Make links as CSV**: the same, as a spreadsheet with each organisation's link and its contacts' email addresses.
   - **Email their contacts**: opens a draft in the outbox addressed to the contacts the directory holds for each organisation. Check it and send it from there. Each person gets their own link, made only when you send, and the copy labs keeps never contains it. Organisations with no contact email are listed but left out.

Each link opens a map where the organisation picks the countries, regions, districts or wards it works in and saves. What they save appears on the organisation's marketplace page under **Where it works**. You can see and revoke any organisation's links from its **Where we work** page.

### Reading the Coverage Map Legend

Wherever a coverage map appears — on the solicitation page, the response submission form, and the responses review pages — a small legend is displayed on the map showing how areas are colour-coded:

| Colour | Meaning       |
| ------ | ------------- |
| Green  | Intervention area |
| Blue   | Comparison area   |

This applies to all coverage maps across the solicitations module.

### Reviewing Responses

Once the deadline passes, open your organisation's **Manage calls** page and click the response count next to the call (or click **Responses** on the call's own page, which only you and your colleagues see).

The page header shows the solicitation's current state. Once a winner has been awarded, the header updates to show **Awarded** so you can see at a glance that the process is complete.

The responses table pins the **Organization** column to the left edge, so firm names remain visible even when you scroll the table horizontally to see all columns.

For each response:

1. Click **Score** on its row. The scoring page shows the answers and selected coverage areas, but not who sent them
2. Read the answers to each question
3. Review the applicant's selected coverage areas — these are shown on the responses list and on the scoring page
4. Score the submission
5. Score each criterion from 1–10 and add notes — every criterion in the rubric has a score field, including criteria that are not tied to a specific application question (such as Independence or Timeline)
6. Set your recommendation: Approve / Reject / Needs Revision

Multiple reviewers can score independently. Each reviewer has one review per response: scoring the same response again updates your earlier review rather than adding a second one. You cannot score or award a response submitted by your own organisation.

Once a review is saved, the full criterion-by-criterion breakdown is shown on the saved review: each criterion's name, its weight, and the score given out of 10. This replaces the previous single overall number, giving you and other reviewers a clear record of how each dimension was scored.

The responses list shows a **Status** column and a **Recommendation** column for each submission. For an awarded response, **Awarded** appears only in the Status column — the Recommendation column shows your reviewer recommendation as normal, without repeating "Awarded". Where a response has not yet been scored, the Score cell shows a neutral dash (—); the Recommendation column shows the **Pending review** indicator for that submission.

The **Actions** column (containing the Award control) is pinned to the right edge of the responses table. This means it stays visible and reachable even when the table is wide, without needing to scroll horizontally. The Score cell is no longer clipped by the pinned Actions column.

#### Blind Scoring

Scoring is always blind. The responses list shows each submission only as **Response #[number]**, and its **Score** link opens the scoring page, which shows no name, email or organisation. Reviewers judge the content of the application, not who submitted it.

The responding organisation's name is revealed at the award step, so you can confirm you are awarding the response you meant to. Where it is active, the **Rubric locked before publishing** badge on the responses list also confirms that scoring conditions were set before any applications were received.

#### Demonstration Reviews and Awards

Labs supports a **demonstration award**: a review and award of an invented, owner-entered response on an unlisted call, carried out by a member of the call's own organisation. This exists so that end-to-end testing of a call can run to completion without needing a separate responding organisation.

A demonstration award is clearly labelled as one on the award page. It sends no email and allocates no funds. It has no effect on real procurement records.

Demonstration responses can only be created by the call's owner, only on unlisted calls, and only at the time the response is submitted — they cannot be converted to or from a real response later.

!!! warning "Demonstration awards are not real awards"
    Nothing about a demonstration review or award reflects a genuine procurement decision. If you see a **Demonstration award** label on the award page, you are looking at test data, not a live process. Real responses — submitted by outside organisations — are never affected by this feature, and the normal rule still applies: you cannot review or award a response from your own organisation in a real procurement.

#### Reading Round Responses with ACE

Dimagi's members (including associates) and platform support can ask ACE to summarise the submissions to any past EOI/RFP round and recommend a shortlist. ACE reads each applicant's answers and the directory organisation it matched, then returns a structured summary.

!!! info "Contact details are not included by default"
    ACE leaves out the contact person's name, email, phone number and signature unless you explicitly ask for them. If you need that information for a specific applicant, ask ACE to include it in your follow-up question.

Everyone outside Dimagi's organisation and platform support is refused access to round responses through ACE.

### Awarding a Response

When the team agrees on a winner:

1. On the responses list, click **Award** on the winning response's row
2. The award page names the organisation (for the first time) and shows its best review score, so you can confirm you are awarding the intended response
3. Enter the award budget, if any. It is shown in the call's own currency (for example, "500,000 NGN"); a call with no currency set shows the number alone
4. Click **Award**. If the call is linked to a fund, the award is allocated from it

A response can be awarded once, with one exception: a **verification** award can be upgraded once to the **full** engagement (see Staged-Contract Award below), which allocates the new budget you enter and emails the organisation again. Any other second award is refused with a message saying it was already awarded, so the fund is never allocated twice for the same award and the organisation is never emailed twice. Once awarded, a response's status can no longer be changed (for example back to rejected).

**Is the organisation told?** When outbound email is switched on for labs, Labs emails the award to the labs account of the person who submitted the response (for a response entered on a firm's behalf, to the address entered with it). It never mails the contact address typed on the form, which is there for you to read. The award page says plainly which happened: "We emailed … to tell them", or "No email was sent — let them know yourself" (for example when email is off, or there is no address to send to). Labs never claims an organisation was notified when it was not.

**Unverified organisation.** A response made under a typed name ("An organisation not listed here") rather than as an organisation registered in labs is marked **Unverified organisation** on the response and award pages: nobody has confirmed the person belongs to it. A response submitted by a member of your own organisation counts as your own side whatever name it was submitted under, so you cannot score or award it.

#### Staged-Contract Award

For survey-firm procurements, Labs supports a staged award process. Rather than committing the full contract value immediately, you can first issue a small **verification contract** to confirm the selected firm's performance on the ground, then scale to the full survey award once you are satisfied.

This is the recommended approach for managing conflict-of-interest risk in independent survey procurement: start with a limited engagement, verify the firm performs as expected, then proceed with the full scope.

To use staged contracting:

1. At the award step, choose **Verification contract** instead of the full award
2. Set the verification contract amount and scope
3. After the verification period, return to the solicitation and issue the **Full award** to the same firm

!!! info "Setting up the live Connect opportunity after award"
    Formally standing up the awarded survey firm's opportunity on the Connect marketplace is a next step that is not yet built into Labs. After completing the award, follow your programme's standard process for setting up the Connect opportunity.

!!! info "Coverage area assignments after award"
    In the current version, the coverage areas selected by an applicant are captured for your review alongside the rest of their response. Formal area assignment to the awarded organization is handled outside Labs as part of your normal award process.

### Audit Trail

Labs keeps a complete, tamper-evident record of activity across all program data — including solicitations, responses, and awards. Every time a record is viewed, edited, or deleted, a visit export is run, a login succeeds or fails, or access is denied, the event is logged automatically with who performed it, what they did, when, where they connected from, and whether the action succeeded.

Labs administrators can review this log on the **Audit Trail** page, linked from **Labs Admin**. The page includes:

- **Anomaly cards** that surface patterns worth investigating — for example, a burst of failed login attempts, an unusual spike in bulk data exports, or activity at unexpected hours
- **Filters** to narrow the log by user, action type, date range, or outcome
- A **Mark reviewed** button on each anomaly that records the fact that a compliance review was carried out, creating a clear audit record of your oversight work

!!! info "Who can access the Audit Trail"
    The Audit Trail page is available to Labs administrators only. If you need to review a specific event and do not have administrator access, contact your Labs administrator.

---

## For Implementing Organizations (Submitting)

### Finding Solicitations

Open calls are listed at **Solicitations** (`/solicitations/`) — you do not need to sign in to read them. Each card names the organisation that posted the call; click the name to see all of that organisation's calls. Use the search box, or filter by organisation or by type (Expression of Interest or Request for Proposal). Calls whose deadline has passed move to **Recently closed**.

**Filtering by programme:**
The marketplace now offers two programme-based filters to help you find relevant opportunities:

| Filter | What it shows |
| ------ | ------------- |
| **Has delivered** | Solicitations from programs your organization has completed delivery work on |
| **Has applied for** | Solicitations from programs your organization has applied for, whether or not you were selected |

Both filters use Connect's standard programme names — Kangaroo Mother Care, Child Health Campaign, Readers Distribution, Malaria, and so on — the same names you see everywhere else in Connect. The two filters are kept separate because an organization that has applied for a programme but never delivered it is often exactly who a new round is looking for.

Every solicitation displays its programme tag on the marketplace home page, the solicitation page, and the organization page. Round titles include enough detail to tell similar rounds apart — for example, "CHC 2024 — Northern Nigeria" and "CHC 2025 — East & Southern Africa" appear as distinct entries.

Where a solicitation was created from micro-plans, the specific geographic areas on offer are shown on a map with ward boundaries drawn, as well as in a list, on the solicitation page. The map includes a legend showing intervention areas in green and comparison areas in blue.

Solicitations created for finished study programs clearly state their purpose — recruiting an independent survey firm to measure the program's outcomes — and display the number of coverage wards at a readable size.

Where the rubric was locked before the call was published, a **Rubric locked before publishing** badge is shown on the solicitation page. This means the evaluation criteria were fixed before any applications came in and will not change during the open period.

### Submitting a Response

1. Open a solicitation and read the full description and scope of work. To respond you need to sign in to labs: the call's **Sign in to respond** button takes you to the labs sign-in and back
2. Before filling in your answers, review the **Evaluation Criteria** panel shown above the application questions. This panel lists each criterion the program team will use to score responses, including the criterion name, its weight in the overall score, and any scoring guidance provided. Use this to understand what reviewers are looking for before you write your answers
3. Click **Respond**, then choose the organisation you are responding for. You can pick any organisation you are a member of, or choose **An organisation not listed here** and give its name and contact email. The organisation that posted the call sees this name and contact
4. Answer each question in the response template — where present, read the italicised framing above each question to understand what the program team is looking for. Each answer box sizes to fit your content as you type, so your full response is always visible without scrolling inside the box
5. If the solicitation includes coverage areas, select the areas you can cover by clicking the ward boundaries directly on the map, or by checking the boxes in the checklist alongside it — both controls are kept in sync, so selecting an area in one automatically updates the other. Selected areas are highlighted on the map so you can clearly see which plans you have chosen. You must select at least one plan to submit
6. If you use the **AI Application Coach** for feedback on your draft answers, the coach will prompt you to support your claims with verifiable evidence — for example, real numbers, named prior projects, back-check rates, or other concrete details. Suggestions are presented with clear headings so you can scan the structured advice at a glance. Responses backed by specific evidence score more strongly against the evaluation rubric
7. Review your answers, then click **Submit response**. The note beside the button says what happens next: your response goes to the organisation that posted the call, who review every response and contact you about the outcome

**Drafts.** Click **Save draft** to finish later. You have one draft per call: saving again updates it, and the call's page offers **Continue your draft** when you come back. A draft is visible only to you, and it is not sent until you submit it.

**Deadlines.** A call takes responses until the end of its deadline day. After that, the call shows **Closed — deadline passed**, the response form is replaced by a message saying the call has closed, and an unsent draft can no longer be submitted.

After you submit, the call's page shows a **Response submitted** confirmation, and you can open **View your response** to see what you sent and its status (Submitted, Under review, Awarded or Not selected). You cannot edit a response after submitting it, and a call takes one response from each person: once yours is submitted, you cannot send another. If email is switched on for labs, you also get an email at your labs account's address confirming your submission (never at the contact address you typed), and the call's contact address is told a new response arrived.

!!! info "Selecting coverage areas"
    Each plan is offered as a whole unit. Clicking any part of a plan's boundary on the map selects the whole plan, and so does ticking it in the checklist.

---

## Common Questions

**Can I see other organizations' responses?**
No — applicants cannot see each other's responses. Program managers see all responses.

**What happens to my response if I'm not selected?**
Your response remains in Labs for the program team's reference. It is not shared publicly.

**Can I submit responses to multiple solicitations?**
Yes — each solicitation is independent.

**What is a "fund" in the context of an award?**
Funds are optional tracking records in Labs that let program teams monitor disbursements after an award is made. They are not required to complete an award.

**How do I remove a solicitation from the public listing?**
Edit the solicitation and uncheck the **Publicly Listed** checkbox. Saving the form immediately removes it from the public marketplace.

**I'm seeing inline errors on fields I didn't change when editing an existing solicitation — why?**
A small number of older solicitations were saved before Labs began enforcing field validation. When you open one of these records for editing, any fields that were stored in the wrong format will be flagged immediately so they can be corrected. Update the highlighted fields to the expected format and save. If you are unsure what a field requires, refer to the table in [Creating a Solicitation](#creating-a-solicitation) or contact your Labs administrator.
