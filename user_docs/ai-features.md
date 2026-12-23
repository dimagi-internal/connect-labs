# AI Features

Connect Labs uses AI in several places to help program managers, administrators and applicants review, draft and understand things faster.

---

## Where AI Appears

```mermaid
flowchart LR
    AI[Claude AI] --> A[Audit Image\nReviewer]
    AI --> S[Solicitation\nCriteria Generator]
    AI --> C[Application\nCoach]
    AI --> R[Labs AI\nResponse Review]
```

### Changing a Workflow or Pipeline

Report pages have an assistant panel on the right, and you can also use Claude through the [Connect MCP](connect-mcp.md). Describe what you want in plain English:

- _"Add a column showing the average weight from the last 3 visits"_
- _"Change the status labels from Active/Inactive to Enrolled/Graduated"_
- _"Remove the RUTF field from the table — it's not relevant for this program"_

See [Reports with Claude](reports-with-claude.md). The workflow and pipeline editors themselves no longer have a chat box.

---

### Audit Image Reviewer

In the Audit module, you can trigger an AI pre-screen before doing a manual image review. The AI checks each image for:

- **Image quality** — blur, poor lighting, or incomplete framing
- **Measurement validity** — scale or MUAC readings that are outside expected ranges
- **Required elements** — whether the required items are clearly visible in the photo

The AI flags images it thinks need attention, but you always make the final Pass/Fail decision. See [Audit & QA Review](audit.md) for the full workflow.

---

### Solicitation Criteria Generator

When creating a solicitation (RFP or EOI), you can paste in a program description or upload a document and ask the AI to suggest:

- A structured set of evaluation criteria
- Recommended scoring weights for each criterion
- Sample questions for the response template

Review and edit these suggestions before saving. The AI drafts criteria for your organisation's call — other organisations running their own calls through the public directory go through the same process when they create theirs. See [Solicitations](solicitations.md) for the full process.

---

### Application Coach

When filling out a response to a solicitation, the **AI Application Coach** is available on the response form to help applicants strengthen their submissions. It can:

- Review draft answers and suggest improvements
- Flag sections that may be incomplete or unclear
- Offer guidance on how to address specific evaluation criteria

For survey-firm solicitations specifically, the coach also pushes applicants to back up claims with **verifiable evidence** — real numbers, named prior projects, and back-check rates — rather than general assertions. This helps reviewers assess submissions fairly and consistently.

The coach is available whether you are responding to your own organisation's call or to a call posted by another organisation in the public directory. It works the same way in both cases.

See [Solicitations](solicitations.md) for the full process.

---

### Labs AI Response Review

When you reach the AI Review step on a call you manage, clicking **Run the AI review** triggers the Labs AI review. The model reads every submitted response and scores it against each of the call's criteria on a scale of 1–10, providing:

- A score and written reason for each criterion
- An overall recommendation
- Identified strengths and concerns
- Flags for anything that warrants closer attention
- Suggested questions to ask the applicant

Each result is saved as an AI review attached to that response. If a response already has an AI review, it is left as-is unless you tick **redo reviewed** before running the review.

You can see the AI's scores and reasoning alongside your own when you open a response in the Review tab. As with all AI-assisted scoring, the AI's view is one input — you make the final decision.

---

## Survey-Firm Selection Safeguards

When running a survey procurement (an RF Survey solicitation), Connect Labs applies a set of built-in fairness controls to help you run a defensible, unbiased process.

### Locked Rubric

Before you publish the call, you review the AI-drafted weighted criteria and **lock the rubric**. Once the call is published:

- The criteria and scoring weights are fixed for every applicant.
- No changes can be made while the call is open.
- A **"Rubric locked before publishing"** badge appears on the call and on the responses list, giving applicants and your team confidence that the rules didn't change mid-process.

### Anti-Anchoring on AI Scores

For each scoring criterion, the AI provides a suggested score — but that suggestion is **hidden until after you record your own score** for that criterion. Once you submit your score, the AI's score is revealed so you can compare. This prevents the AI from anchoring your judgment before you've formed your own view.

### Staged-Contract Award

Rather than awarding the full survey contract immediately, you can issue a small **verification contract** first. This lets you confirm that the firm performs as expected on the ground before committing to the full scope. A verification contract can later be upgraded to the full engagement. Staged contracting is how the platform handles performance risk: start small, verify, then scale.

When an award is made, the winning organisation is notified by email. The award page shows clearly whether that email was sent successfully.

!!! info "Award to a Connect opportunity"
    Connecting the awarded contract to a live Connect opportunity is not yet available. The award page notes this as a planned next step.

See [Solicitations](solicitations.md) for the step-by-step procurement workflow.

---

## Reviewing Responses as a Call Manager

When you open a call you manage, all reviewing happens in the **Review tab**. This is true whether the call was posted by your organisation or by another. The older, simpler owner review pages are no longer used — opening any old link to them (the responses list, a response, or the review form) will take you to the matching place in the Review tab automatically.

Inside the Review tab, each response is shown in the marketplace style: the applicant's answers appear beside every review action, and you can move between applicants with previous/next buttons. For each response you can:

- **I agree** — endorse a reviewer's comment
- **Add to it** — add your own note alongside an existing comment
- **Copy and edit** — start from an existing comment and change it
- **I disagree** — record a different view
- **Award** — move to the award step when you are ready

The top of each response shows the applicant's name, where they would work, and an unverified-organisation warning if applicable. Applicants are identified by name on manager review pages, the same way they appear on marketplace rounds.

Applicants still have access to the public call page, the respond page, and their own submitted response. As a manager you can view the public-facing version of your call at any time by adding `?view=public` to the URL — the Review tab's Overview tab links there directly.

---

## What the AI Can and Can't Do

| Can do                                      | Can't do                                    |
| ------------------------------------------- | ------------------------------------------- |
| Pre-screen audit images                     | Submit CommCare forms                       |
| Suggest solicitation criteria               | Change CommCare HQ settings                 |
| Coach applicants on response quality        | Access individual patient health records    |
| Score and review solicitation responses     | Submit responses on behalf of organizations |
| Write a fund report from its totals         | Make changes in the main CommCare platform  |

---

## Data Privacy

Labs reaches Claude in two ways, and an administrator chooses which one each feature uses:

- **Directly, on Labs' own Anthropic account.** This is the default for the audit photos Claude checks and for importing the notes of a call with a partner. They are handled under Dimagi's Zero Data Retention (ZDR) agreement with Anthropic, so the AI provider does not store them after processing.
- **Through Canopy**, Dimagi's agent platform, on its Claude subscriptions. This is the default for everything else on this page: suggested criteria, feedback on a draft application, AI reviews of applications, and fund reports. The ZDR agreement does not cover these.

Questions that ask for contact details, and their answers, are left out of what the AI reads when it reviews an application or gives feedback on a draft.

!!! info "Stricter data handling"
    If you work with programmes that have stricter requirements, connect Claude to Labs through the restricted address, `https://labs.connect.dimagi.com/mcp/no_user_visit/`. It lets Claude read and edit how your programme is built, but never shows it a real beneficiary's visit. See [What "No User Visit Data" Means](connect-mcp.md#what-no-user-visit-data-means). An administrator can also lock an account to that level permanently, so it holds whatever address or token is used.

---

## Common Questions

**The AI made a change I don't like. Can I undo it?**
Yes. Ask the AI to put it back, or restore an earlier version from the workflow's version history.

**Can the AI see patient data?**
The features on this page are not sent patient records. For audit image review, photos are sent to the AI under ZDR terms — see [Data Privacy](#data-privacy).

**Which AI is being used?**
Claude, made by Anthropic. An administrator can choose a different model for a feature.

**Why does the AI reply appear word by word instead of all at once?**
AI responses now stream in as they are written, so you see the answer building in real time rather than waiting for the full reply to arrive. This is normal — you do not need to wait for the response to finish before you start reading.

**Can the Application Coach see responses submitted by other organisations?**
No. Applications are private. Each organisation can see only the responses submitted to its own calls, and applicants can see only their own submission. The coach works only within the form you are filling in — it has no access to anyone else's responses.

**Can a response be AI-reviewed more than once?**
Only if you explicitly tick **redo reviewed** before running the AI review again. Otherwise the existing AI review is kept and the response is skipped.
