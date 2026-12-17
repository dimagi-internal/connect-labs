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
