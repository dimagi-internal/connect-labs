# Audit & QA Review

The Audit module lets program managers and supervisors review field worker (FLW) visit images for quality assurance. You can sample visits from CommCare, assess images against program standards, and optionally use AI to pre-screen before human review.

---

## How It Works

```mermaid
flowchart LR
    A[Select FLWs\nand date range] --> B[Labs extracts\nvisit images]
    B --> C{AI pre-screen?\nOptional}
    C -->|Yes| D[AI flags\nsuspect images]
    C -->|No| E[Human review\nbulk assessment]
    D --> E
    E --> F[Pass / Fail /\nDuplicate/Fake\nper image]
    F --> G[Session complete\nwith overall result]
```

---

## Browsing the Audit List

The main Audit list (the page you land on when you click **Audit** in the top menu) is designed to stay fast even when you have a large number of sessions:

- **Page 1 always loads fresh.** When you first open the list, or refresh it, you see the very latest sessions — including any that were just completed or deleted.
- **Paging and filtering reuse a recent snapshot.** When you move to page 2, page 3, or change a filter, Labs reuses the list it already fetched within the last minute rather than re-downloading everything from scratch. This makes paging much faster and prevents large lists from causing performance problems.

If you have just created or completed a session and it does not appear when filtering or paging, return to page 1 to pick up the latest data.

---

## Creating an Audit Session

Navigate to **Audit** in the top menu, then click **Create Audit Session**.

**Step 1 — Choose your scope:**

- Select the **opportunity** from the search table — the table shows the opportunity name, its **Program**, and other details so you can confirm you are selecting the right one
- Set a **date range** for visits to review
- Set how many visits to sample — either a fixed number or a percentage of total visits

**Step 2 — Preview and confirm:**

- Labs shows how many visits match your criteria before you commit, including a list of matched field workers shown by their **real display names** (not internal ID codes)
- Adjust filters if needed, then click **Create**

!!! warning "Creating a second session on the same run"
    If a run already has an audit session and you click **Create** again — for example, after reverting and adjusting parameters — Labs will ask you to confirm: *"This run already has 1 audit session. Create another one anyway?"* This prevents accidentally ending up with a duplicate session you did not intend to create.

**Step 3 — Sampling and filters:**

After setting your date range and sample size, two additional filter sections appear below the sampling configuration:

- **Deliver Unit Type** — a checkbox list of the form names used to submit visits. Tick one or more to include only visits submitted with those forms. Leave all unticked to include all forms.
- **Visit Type** — a checkbox list of visit statuses (for example, Pending, Approved, Rejected, Over Limit). Tick one or more to include only visits with those statuses. Leave all unticked to include all statuses.

Both filters are applied when you click **Update Preview**, so you can see exactly how many visits match before you proceed.

**Step 5 — Audit Field Configuration:**

This step appears once you have selected your opportunities. It has two sections:

- **Select the image types to audit** — an auto-detected picker lists the image question types available for the selected opportunity. Each image type is shown by its full question path (for example, `household_visit/child_screening/muac_photo`) so you can confirm exactly which form field you are including. Select one or more types to include in this session.
- **AI reviewer per image type** — when you tick an image type, an AI reviewer dropdown appears directly beneath it. You can select a different reviewer for each image type, or leave the dropdown blank to skip AI review for that type. Each reviewer only appears for the image types it is designed for. This replaces the previous single-reviewer dropdown — each photo type now runs only the reviewer you choose for it.
- **Reviewer settings** — some reviewers require one extra setting, which appears immediately under the reviewer dropdown when that reviewer is selected:
    - **Scale Image Validation** asks you to choose a **Manual Scale Value** field — a dropdown of your opportunity's form fields that tells the reviewer which recorded weight to compare against the scale photo.
    - **MUAC Reading Match** asks you to choose a **Manual MUAC Value** field — a dropdown of your opportunity's form fields that tells the reviewer which recorded MUAC measurement (in cm) to compare against the tape photo.
    - **MUAC OverZoom** requires no extra settings.
    If a reviewer needs a setting and you leave it blank, the wizard will stop you before creating the session.
- **Image De-duplication** — a checkbox option that runs a duplication check across all images in the session. When enabled, Labs compares images submitted by the same field worker on the same day and flags any that appear to be duplicates of each other. Each field worker's photos are checked as a separate batch (up to 40 photos per field worker per day), so in a multi-worker audit every field worker's photos are reliably checked — not just those who happened to be processed first. Flagged images receive a **Duplicate** tag on their image tile. In the bulk assessment view, images are automatically sorted so that suspected duplicates appear together in groups, making it easier to compare them side by side and confirm or reject each flag. Leave this option unticked if you do not need de-duplication checking for the session.
- **Context fields** (collapsed by default) — optionally associate any supporting form fields (such as a recorded measurement value) with an image type so that human reviewers can see the relevant data alongside each photo. These associations have no effect on AI review.
- **Photo source** — set in the audit's criteria as `image_source`: `connect` (the default) shows photos through Connect; `commcare_hq` reads them from CommCare HQ with your own CommCare HQ sign-in, for opportunities where Connect holds no usable photo files. If you have not connected CommCare HQ in Labs, each tile says so and offers a **Connect CommCare HQ** button. Results are still recorded per photo, so nothing else about the review changes. An audit created from a different photo source is always a new audit.
- **Exclude already-audited images** — a checkbox option that controls whether photos previously judged in a completed audit session are included in this new session. Leave it **unchecked** (the default) to include all matching images as normal. **Check it** and the new session will skip any photo that has already received a verdict in an earlier completed audit — so reviewers only assess images that have never been audited before. The number of images skipped is recorded in the creation log.
- **Visit Clustering** — an optional filter available in the Weekly Dual-Track Image Audit workflow, shown alongside the existing Audit Window and Sampling rate settings. When enabled, it groups consecutive visits by the same field worker that are close together in time and/or GPS location. This is useful for spotting likely duplicate or re-photographed measurements. Visit Clustering never changes which images are included in the audit — it only adds a **N Visit Clusters** button next to each row in the session. Clicking that button expands a panel below the audit tile showing, on a single row, the cluster summary, a text list of image IDs in that cluster (for example, `[1667955, 1667962, ...]`), and a **Download CSV** link for each cluster. The exported CSV includes the **Visit ID** (the number shown on the bulk assessment page, such as #1677989) for each image — Beneficiary Name is not included. When the bulk assessment page opens, any image whose visit fell into a visit cluster has **Duplicate/Fake** pre-selected automatically, saving you a step. This pre-tagging never overrides an image that has already been reviewed by a human or AI — only images with no verdict yet are pre-tagged. If both Visit Clustering checkboxes are left unticked, nothing changes from the standard workflow.

**Pass Threshold:**

Also on the metadata step of the wizard, you can set a **Pass Threshold** using a slider. The slider ranges from **75% to 100%** and defaults to **100%**.

The threshold controls how the overall audit result is calculated when a reviewer completes the session:

- If the percentage of assessments that passed meets or exceeds the threshold, the audit is marked **Pass**.
- If it falls below the threshold, the audit is marked **Fail**.

The pass percentage is calculated by dividing the number of images marked Pass by the FLW's **total image count** for the session — not just the images assessed so far. This means the percentage shown in the FLW Summary table accurately reflects progress against the full sample at all times.

At the default of 100%, any single failed assessment will fail the entire audit — the same behaviour as before this option was introduced. Lowering the threshold allows a small number of failures without failing the whole audit.

The configured threshold is shown as small italic text — *Pass Threshold : x%* — underneath the FLW Summary table on the review page, so reviewers can see the standard that applies to the session they are working in.

**Save as setup:**

The last step of the audit creation wizard includes a **Save as setup** panel. Saving a setup records how to audit — not which workers or the current preview, but the auditing rules themselves:

- How many visits to include per worker (the last N visits, or a number of recent days)
- Which image types to audit and which AI checker to run on each
- Any context fields shown beside images during review
- The pass threshold

Once saved, a setup can be reused at any time to quickly create a new audit for any field worker, without repeating the full wizard. Saved setups are used by the [AI image audit workflow action](#ai-image-audit-from-an-audit-review) described below.

!!! tip "Quick-create links"
    If you regularly audit the same image types, you can pre-select them by adding `?image_paths=<full/path1>,<full/path2>` to the audit-creation URL. The picker will open with those types already selected, saving setup time.

**Choosing AI assistance (within Step 5):**

Once you select an image type, an **AI Review Agent** dropdown appears beneath it. Select an agent for that image type if you want AI assistance, or leave it blank to skip AI review for that type. Because each image type has its own dropdown, you can — for example — run **MUAC OverZoom** on MUAC photos and **Scale Image Validation** on weight photos in the same session, with no risk of the wrong reviewer running on the wrong photo type.

When an agent is selected, you will also see per-verdict **"Auto-tag results before I review"** checkboxes — one for each possible verdict the agent can produce. These work the same way as in the review queue:

- **Ticked** — the AI pre-tags matching images with that result before you open the review queue.
- **Unticked** — the AI still badges every image with its classification, but leaves the Pass/Fail decision to you.

The default is **flag-only** (all checkboxes unticked), so nothing is pre-tagged unless you opt in.

!!! tip "Not sure whether to pre-tag?"
    Start with the default flag-only setting. Review a session to see how well the AI's classifications match your program standards, then enable pre-tagging for the verdicts you consistently agree with.

!!! tip "Large audits"
    Creating a session with many visits runs in the background. You'll see a progress indicator — come back in a few minutes for large samples. If you cancel while the session is still being built, the background job will stop before creating the session, so no partial or orphaned session is left behind.

---

## Reviewing an Audit Session

### Notes

While reviewing an open (not yet completed) session, a **Notes** field is available beneath the image assessment area. This is a free-text box where you can record observations about the session, for example details of a specific image concern or context for a failed assessment.

Notes are saved automatically as you work (autosave), when you click **Save Progress**, and when you complete the audit. Once a session is marked complete it becomes read-only, so the notes cannot be changed after that point.

!!! note "Available in reports"
    The notes text for each completed audit can be read by the **Completed image audits (duplicates & MUAC misreadings)** report. This means the report can automatically build the completed-audit log — including duplicates, MUAC misreadings, and auditor notes — without anyone having to copy the information into a spreadsheet by hand. The report also has its own **Flagged to LLO** tick box on each row, which is where you record that a field worker's case has been escalated to the LLO.

---

## AI Image Audit from an Audit Review

On the Kangaroo Care audit review page, you can trigger an AI-assisted image audit directly from a field worker's review record — without going through the full audit creation wizard.

### How it works

Each metric in the Kangaroo Care audit settings can have one **saved audit setup** assigned to it. A program manager configures this in **Settings** by picking the saved setup that should apply to that metric.

Once a setup is assigned, reviewers can use it from within a review:

1. Open the review for a field worker.
2. Click **Record action → Investigate → AI image audit**.
3. A confirmation dialog appears in Labs, showing:
    - The name of the saved setup that will be used
    - What will be audited (the visit scope, image types, and AI checkers defined in that setup)
4. Confirm to create the audit. Labs creates the session for that field worker using the saved setup's rules.

After the audit is created, an **Open audit** link appears in the review's timeline so you can go straight to the session.

!!! note "Test mode"
    While the review page is in test mode, the confirmation dialog shows exactly what would be created but does not actually create anything. This lets you verify the setup is correct before going live.

---

## KC Pulse Integration

KC Pulse runs weekly and saves a new run for each week. Audit reviews in Labs connect to those runs, and the following behaviour keeps your work safe across the KC Pulse lifecycle.

### Decisions are preserved through history rebuilds

KC Pulse occasionally rebuilds its entire history, which replaces every existing run with a new one. When that happens, all decisions you have already recorded are carried over to the rebuilt runs automatically — nothing is lost. The following all transfer to the new runs:

- Opened reviews, closures, and **Not this week** decisions
- Actions and comments recorded on a review
- The configured go-live week

!!! note "Closures apply only to the review they were made on"
    A closure is scoped to the specific review it was recorded on. It does not carry forward to a later review of the same field worker created in a future week.

### Reviews update as soon as KC Pulse saves a run

As soon as KC Pulse saves a run for a new week, the reviews page in Labs reflects it. You no longer need to open the page to trigger an update, and there is no waiting period while the new data is read in.

---

## Connecting Audit Results to CommCare Reports

When Labs exports photo-audit results to a data feed, each audited visit now includes the **CommCare form ID** for that visit. This means any report or dashboard built on CommCare form rows — such as the MBW Visit Verification dashboard — can match a photo-review outcome (pass or fail) directly to the form it belongs to, without needing to join on any other field.

No extra setup is needed on your end. If your reporting team has already built a dashboard against the audit feed, they can now include the form ID column to link audit results alongside the rest of the form data.

---

## Demoing Audit Without Real Data

To show someone the audit review — the photo queue, pass and fail, completing a session, the follow-up tasks that come out of it — without putting a real beneficiary's record on screen, run it against a **synthetic opportunity**.

A synthetic opportunity is a fake, labs-only dataset. Its visits, photos and workers are generated rather than copied, so nothing in it belongs to anyone, and audit sessions over it behave like live ones. Pick it from the opportunity list and audit it as normal.

!!! tip "Check there are photos before you demo"
    A photo is only generated for a visit that recorded the measurement it would be a photo of, so an opportunity whose visits do not carry that reading comes out with an empty photo queue. Nothing fails and nothing warns you — the photos are simply not there. Open a session and look before you put it in front of an audience.

See [Synthetic Data](synthetic-data.md) for what they are and how to make one.

---

## Guided Audit Workflows

In addition to the standard audit creation page, Labs includes purpose-built guided workflows for common audit patterns. These workflows walk through the same steps as the standard page but pre-configure certain options and add extra filtering tools suited to specific program needs.

### Weekly Dual-Track Image Audit

This workflow is available to programs that run parallel audit tracks across multiple opportunities. It covers opportunity selection, sampling, field configuration, and metadata in the same order as the standard wizard, and adds **Visit Clustering** (see Step 5 above) to help spot duplicate or re-photographed measurements.

**Configuring tracks in the workflow:**

Instead of tracks being set up in advance, you can now configure them directly in the workflow's own UI:

- For each opportunity, tick checkboxes to select which CommCare image fields belong to that track — the same image-type picker used in the standard wizard.
- Each track is labelled **Track A** and **Track B** by default. You can rename these to whatever is meaningful for your program — for example, **MUAC** and **Other** — and the labels will carry through to the session and any exported CSVs.
- **Per-path AI classifiers** — in the **Opportunities & image types** tile, each image path now has its own set of AI classifier checkboxes: **Hyperzoom**, **MUAC Mismatch**, and **KMC Scale Comparison**. Tick the classifiers you want to run on each path. Checkboxes that do not apply to a given image type are greyed out automatically, so there is no risk of running the wrong check on the wrong photo type. Any image path you have not changed keeps behaving exactly as before — existing configurations are unaffected.
- The **MUAC OverZoom** AI reviewer automatically follows whichever track contains an image path with "muac" in the name, regardless of how you have named the tracks or which track that path ends up in. You do not need to manually reassign it if you reorganise your tracks.
- The **MUAC Reading Match** AI reviewer is also available for MUAC tape photos in this workflow. It compares each photo against the manually-entered MUAC value (in cm) using the same ML vision service used for KMC scale readings. You can run both **MUAC OverZoom** and **MUAC Reading Match** on the same image type in the same session — each check produces its own distinct badge on the image tile ("Hyperzoomed" or "MUAC Mismatch (strict tolerance)"), so it is clear at a glance which check flagged an image. The manually-entered MUAC reading is shown on the tile the same way the KMC scale reading already is.

**Visit Clustering and Duplicate Detection:**

The Visit Clustering tile includes an additional option: **Send groupings to the Duplicate Detection API**. When you turn this on, each cluster of visits already identified as close together in time and/or location is checked against an image-similarity service. Images that are confirmed as near-duplicates are:

- Flagged in the AI summary for the session.
- Pre-tagged **Duplicate/Fake** in the bulk assessment view, if no one has reviewed that photo yet. A verdict already set by a human or AI reviewer is never overwritten.

The duplicate detection check runs separately for each field worker — each worker's photos are assessed as their own batch rather than combined with everyone else's. This means the per-day photo limit applies per field worker, so on a busy day with multiple workers in the audit, every worker's photos are checked rather than only those who happened to be processed first.

The raw response from the duplicate-detection API is saved against each visit cluster, so there is a full record of why images were or were not flagged — useful if you later need to investigate why a particular image was not caught.

Leave this option unticked if you only want the standard time-and-location grouping without the additional image-similarity check.

**Stopping a run in progress:**

While audit creation or AI review is running, a **Stop** button appears on the run screen. Clicking it halts the remaining work immediately. Any sessions that have already been created and any images that have already been reviewed are kept — only the work that had not yet started is cancelled. This is useful if you realise you have selected a sample that is larger than intended and want to stop before it completes.

**Resuming an interrupted run:**

Workflow runs can be interrupted mid-way — most often during AI review, which is where the bulk of processing time is spent. When you resume an interrupted run, Labs picks up exactly where it left off:

- **All audits are created.** A run that covers multiple audits (such as both tracks in a dual-track session, or a second audit on a Muac Picture Audit run) now creates every audit the run asked for. Previously, only the first audit was really made; the rest reported success but produced nothing.
- **Partially-reviewed sessions are completed.** If a session was created but its AI review was cut short, resuming picks up image-by-image from where the review stopped, rather than skipping that session as already done.
- **Already-finished work is not repeated.** When a multi-opportunity run is resumed, opportunities that were fully completed are skipped. Only the work that was not yet finished is picked back up.
- **A run cannot be resumed while it is still running.** If a run is already active, Labs will refuse a second resume attempt. This prevents duplicate audit sessions from being created by two overlapping jobs.
- **Settings are preserved on resume.** If you started a run manually with specific settings — such as a custom pass threshold, visit status filters, FLW cap, or sampling rate — those settings are kept when the run is resumed. They are not silently replaced by the workflow's saved defaults.

!!! tip "If a run appears stuck"
    Check whether it is still actively running before attempting to resume. If the run screen shows no progress after several minutes and no **Stop** button is visible, it is safe to resume.

**Viewing clustering parameters for a saved run:**

When you reopen a run that used Visit Clustering, the run screen now shows the exact time-gap and distance-grouping values that were used when that run was created. This reflects the settings that were actually applied, rather than the current template defaults, so you have an accurate record of how visits were grouped.

!!! note "Program-owned runs"
    Program-owned instances of this workflow — those that span multiple opportunities under one program — work end-to-end. Earlier issues that caused a generic error or a "Failed to update state" error when clicking **Create Audits** have been resolved.

### Muac Picture Audit

The **Muac Picture Audit** workflow is a full audit-creation tool scoped to the CHC PRE-RCT opportunities in program 176. It covers the same ground as the standard audit creation page — opportunity selection, granularity, criteria, FLW preview and selection, field configuration, and metadata — with two differences from the standard workflow:

- **Date and day-of-week filter** — in the criteria step you can combine a date range with a specific day of the week. For example, you can target *every Friday in January 2026* rather than selecting a plain date range. This is useful when your program collects MUAC measurements on a fixed schedule.
- **MUAC images only** — the workflow restricts image type selection to MUAC image types. No other photo types appear, matching the focused purpose of this audit.

All other steps — AI reviewer selection, pass threshold, exclude already-audited images, and so on — work the same way as described in the sections above.

#### FLW Image Audit Table

Program 176 (CHC PRE-RCT Nigeria) also has a dedicated **FLW Image Audit Table** that gives supervisors a quick overview of image quality across the workforce over the past 14 days.

**Reading the grid:**

- The table shows one row per field worker and one dot per day.
- A day's dot turns **red** when either of the following is true for that worker on that day:
    - Any single AI classifier flagged 3 or more of that day's images, or
    - More than 3 images were marked fail, duplicate, or fake in total.
- Days with no issues show a neutral dot.

**Drilling down by classifier:**

Clicking to expand a row breaks each red day down by the specific classifier that fired:

- **MUAC Mismatch** — the MUAC Reading Match reviewer found the tape photo inconsistent with the recorded value.
- **Hyperzoomed** — the MUAC OverZoom reviewer found the photo taken too close to read reliably.
- **Potential Duplicate** — the duplicate detection check identified the image as a near-duplicate of another submission.

The expanded view also shows the raw fail count and duplicate/fake count for the day alongside the per-classifier breakdown. Every cell in the expanded view links directly to that field worker's images for that day, so you can open the relevant bulk assessment view without having to search for it manually.

!!! note "Earlier sessions"
    Before this update, the table could show that images failed but displayed *"per-classifier AI split unavailable"* instead of naming the specific classifier. Sessions created from this point forward will always show the full per-classifier breakdown.

---

## Reviewing Images

Once a session is created, open it to start the bulk assessment.

The bulk assessment page header identifies the field worker being reviewed. For a **combined session** — a bulk image audit covering every field worker at once — the header shows **"All FLWs (N)"**, where N is the total number of field workers included, so it is clear the review spans the full group. For a session scoped to an individual field worker, the header shows that person's real display name as **FLW Name : `<name>`**.

=== "Standard Review"

    Images are shown one at a time alongside the related visit data — FLW name, visit date, and patient name.

    Each image tile also shows the **entity ID** for the visit — for example, the specific child a home visit was recorded for. This appears below the question tag on the tile, marked with a child icon. The same information is shown next to the question tag when you open an image in the full-screen lightbox view. The entity ID is displayed in full (it wraps to a second line rather than being cut off with "..."), so you always see the complete identifier.

    !!! tip "Older audit sessions"
        Entity IDs are shown for all sessions, including those created before this feature was introduced. The page fetches any missing IDs automatically the first time you open an older session.

    Each image has three assessment options:

    - **Pass** and **Fail** appear side by side as before.
    - **Duplicate/Fake** appears as a full-width button below Pass and Fail (shown in orange with an exclamation icon). Use this when an image appears to be a duplicate submission or a fabricated photo rather than a genuine field visit. The image card border, corner badge, and lightbox all use the same orange treatment when this option is selected.

    If a photo was already given a verdict in an earlier completed audit session, it shows an **Audited** badge on the image tile — for example, **Audited: Passed**, **Audited: Failed**, or **Audited: Dup·Fake**. Hover over the badge to see the date of the earlier audit. This badge only reflects *other* completed audits, not the current session. You can still assess the image normally — the badge is informational only.

    Add optional notes to any image, then move to the next. Your progress saves automatically.

    The **#** link on each image tile opens the original visit record directly in Connect. This link is correct for all sessions, including those created previously.

=== "AI-Assisted Review"

    Before you start, click **Run AI Review** to have AI pre-screen all images in the session. AI review processes multiple images at the same time, so a session of around 30 images typically completes in about 2 minutes.

    The AI reviewer assigned to each image type during session creation runs only on images of that type. If you assigned different reviewers to different photo types, each photo is assessed only by the reviewer you chose for it.

    | Agent | When it appears | What it does |
    | --- | --- | --- |
    | **Scale Image Validation** | A weight-related image type is selected and this agent is chosen for it | Compares scale photos against the reading entered by the FLW and flags mismatches |
    | **MUAC OverZoom** | A MUAC image type is selected and this agent is chosen for it | Classifies photos for excessive zoom and flags images the agent identifies as hyperzoomed |

    If no agent is selected for an image type, that type's photos are not pre-screened by AI — the workflow behaves exactly as standard review for those images.

    AI results appear alongside each image as suggestions — you make the final Pass/Fail/Duplicate/Fake call. Images flagged by the AI are highlighted so you can prioritize reviewing them first.

    Each image tile also shows the **entity ID** for the visit — for example, the specific child a home visit was recorded for. This appears below the question tag on the tile, marked with a child icon. The same information is shown next to the question tag when you open an image in the full-screen lightbox view. The entity ID is displayed in full (it wraps to a second line rather than being cut off with "..."), so you always see the complete identifier.

    !!! tip "Older audit sessions"
        Entity IDs are shown for all sessions, including those created before this feature was introduced. The page fetches any missing IDs automatically the first time you open an older session.

    If a photo was already given a verdict in an earlier completed audit session, it shows an **Audited** badge on the image tile — for example, **Audited: Passed**, **Audited: Failed**, or **Audited: Dup·Fake**. Hover over the badge to see the date of the earlier audit. This badge only reflects *other* completed audits, not the current session. You can still assess the image normally — the badge is informational only.

    The **#** link on each image tile opens the original visit record directly in Connect. This link is correct for all sessions, including those created previously.

    ### Choosing how the AI applies its verdicts

    Next to each AI Review Agent dropdown (in Step 5 of the wizard), each possible AI verdict has a checkbox — for example, "Automatically pre-tag photos flagged as hyperzoomed as Fail" or "Automatically pre-tag readings that match the scale as Pass". You can tick any combination of these:

    - **Ticked** — the AI pre-tags matching images with that result before you open the review queue.
    - **Unticked** — the AI still badges every image with its classification, but leaves the Pass/Fail decision to you.

    The default is **flag-only** (all checkboxes untinted), so nothing is pre-tagged unless you opt in. This means the AI's assessments are always visible, but automated pre-tagging only happens when you have explicitly chosen it.

    Regardless of your checkbox settings, you can always bulk-apply any verdict with one click — for example, **Fail all Hyperzoomed (N)** — directly from the review queue.

    !!! tip "Not sure whether to pre-tag?"
    Start with the default flag-only setting. Review a session to see how well the AI's classifications match your program standards, then enable pre-tagging for the verdicts you consistently agree with.

    **AI classification labels** appear at the bottom of each image tile (below the **Add Note** field) once the AI has reviewed the photo. The label shows the agent name and its classification for that image:

    | Agent | Possible label |
    | --- | --- |
    | **MUAC OverZoom** | "MUAC OverZoom: Hyperzoomed: confidence 0.XXX" or "MUAC OverZoom: Not Hyperzoomed" |
    | **Scale Image Validation** | "Scale Validation: Passed" or "Scale Validation: Failed" |

    The confidence score shown in the MUAC OverZoom hyperzoomed label (for example, **Hyperzoomed: confidence 0.823**) is the AI's measure of how certain it was about that classification. A score closer to 1.0 means higher confidence. Use this to help decide whether to accept or override the AI's suggestion — a low confidence score may warrant a closer look at the image.

    If the AI encountered a problem reviewing a specific image, the label turns red and shows the error message. Images that have not yet been reviewed by the AI show no label.

    These labels let you see at a glance what the AI classified every image as — not just the ones that were flagged — without relying solely on any pre-tag badge.

    !!! tip "MUAC OverZoom pre-tagging"
    When the MUAC OverZoom agent is used and the pre-tag checkbox for hyperzoomed images is ticked, images it identifies as hyperzoomed arrive in your review queue already marked **Fail** with a red **Hyperzoomed** badge showing the confidence score. If the checkbox is unticked, those images are still badged with the AI classification label but appear as normal pending photos for your human review. In both cases, you can confirm each result or override it if you disagree.

### Bulk actions

At the top of the bulk assessment page, several bulk action buttons let you apply results to multiple images at once:

| Button | What it does |
| --- | --- |
| **Pass All Pending** | Marks every image that has not yet been assessed as Pass |
| **Fail All Pending** | Marks every image that has not yet been assessed as Fail |
| **Mark All Duplicate/Fake** | Marks **every currently-visible image** as Duplicate/Fake, including images that already have a Pass or Fail result |
| **Clear All Assessments** | Removes all results from every image in the current view |

!!! warning "Mark All Duplicate/Fake overrides existing results"
    Unlike the Pass/Fail pending buttons, **Mark All Duplicate/Fake** replaces any existing assessment on an image. Use it when you have determined that an entire batch of images from a session is invalid.

**Keyboard shortcuts** (work in both review modes):

| Key | Action         |
| --- | -------------- |
| `P` | Mark Pass      |
| `F` | Mark Fail      |
| `→` | Next image     |
| `←` | Previous image |

### Filtering images in the review queue

The **Status filter** at the top of the bulk assessment page lets you narrow the images shown to a particular result. The available options are:

| Filter | What it shows |
| --- | --- |
| **All** | Every image in the session |
| **Pending** | Images that have not yet been assessed |
| **Pass** | Images marked Pass |
| **Fail** | Images marked Fail |
| **Duplicate/Fake** | Images marked Duplicate/Fake |

### FLW Summary table

The FLW Summary table on the review page shows a row for each field worker in the session. The columns include:

- **% Passed** — the number of images marked Pass divided by the FLW's **total image count** for the session. This gives an accurate picture of overall performance even before all images have been reviewed.
- **Duplicate/Fake** — the count of images marked Duplicate/Fake for that FLW. This column was previously labelled "Incomplete."

The Pass Threshold in effect is shown as small italic text — *Pass Threshold : x%* — beneath the table.

### Completing a Review

When you click **Complete Review**, Labs saves the audit and calculates the overall result. If the same audit session was open in two browser tabs and both tabs submit **Complete Review**, only the first submission is accepted. The second tab will show the message:

> **"This audit has already been saved. Refresh the page to see the updated audit."**

If you see this message, simply refresh the page to view the saved audit result. No action or re-submission is needed.

### Exporting the Image List

On the Bulk Assessment page, click **Export CSV** to download a spreadsheet of every image in the session. The file includes:

| Column | What it contains |
| --- | --- |
| **Filename** | The name of the image file |
| **Visit date** | The date the visit took place |
| **Visit number** | The visit identifier |
| **Form link** | A direct link to view the full form submission in CommCareHQ |

This is useful when you want to share the image list with colleagues, track review progress in a spreadsheet, or look up the original form submission without searching CommCareHQ manually.

### If an image does not load

The review screen loads images in a controlled stream — a handful at a time — rather than all at once. This prevents request overloads on large sessions and means most photos appear reliably without any action on your part.

If a photo still has trouble loading, the screen retries it automatically a few times. If it cannot load after those retries, the tile shows a clear **"Image failed to load"** message with a **Retry** button. Click **Retry** to attempt loading that photo again — a single click is usually enough to recover from a temporary connection hiccup.

Once a photo has loaded, your browser keeps it cached, so scrolling through the grid or resizing your window will not cause it to reload.

!!! tip "Persistent failures"
    If a photo continues to fail after retrying, check your internet connection and try refreshing the page. If the problem affects many images, contact your program administrator.

---

## Tracking Audit Creation Progress

When you create an audit session that includes an AI reviewer, the work happens in the background. The progress indicator now reflects what is actually happening in real time:

- **The progress bar fills gradually** as the AI works through images. It only turns green and shows as complete when every image has been reviewed — it no longer jumps to full as soon as the AI step begins.
- **The audit list shows a live image count** — for example, "Reviewed 45/136 images (12 passed, 3 failed)" — that updates every couple of seconds while reviewing is in progress.
- **The counter next to the bar** shows the image count during the AI-review step (for example, "45/136") rather than a stage number.

This means you can check the audit list at any point and see exactly how far along the AI review is before you open the session.

!!! tip "Large audits"
    For sessions with many images, the live count gives you a reliable sense of how much longer to wait. You do not need to keep the page open — the job continues in the background and the count will be up to date when you return.

### Program Audit Creator progress

When you run the **Program Audit Creator** to generate audits across multiple opportunities at once, each opportunity row in the list shows its own live progress. Here is what you will see:

- **Activity starts immediately.** As soon as an opportunity's job begins, its row updates straight away — showing "Creating audits · preparing…", then "fetching visits", then "extracting images". There is no silent waiting period at the start.
- **Two clearly labelled steps.** Each row moves through two named steps rather than a generic stage counter:
    - **Step 1 of 2 · Creating audits** — shows live detail such as how many field worker sessions have been created so far.
    - **Step 2 of 2 · AI review** — shows how many images have been reviewed out of the total (for example, "45/136 images reviewed").
- **No top-level progress bar.** The previous bar at the top of the page that stayed empty throughout the run and then jumped to complete has been removed. Each opportunity row has its own bar that fills in real time, and the page header continues to show how many opportunities have finished overall.

You do not need to keep the page open — jobs run in the background and each row's count will be current when you return.

---

## Session Results

After reviewing all images, click **Complete Session** to record the overall result.

The session list shows:

- Number of images reviewed
- Pass rate for the session
- Session status (In Progress / Complete)
- Link to any tasks created from this session

The overall **Pass** or **Fail** result is determined by the Pass Threshold you set when creating the session. If the percentage of images marked Pass meets or exceeds the threshold, the session is marked Pass; otherwise it is marked Fail. The threshold in effect is shown as small italic text — *Pass Threshold : x%* — beneath the FLW Summary table on the review page.

!!! tip "Creating follow-up tasks"
    After completing a session, click **Create Task** next to any flagged visit to open a follow-up task pre-filled with the worker's details. See [Task Management](task-management.md) for how tasks work.

---

## Deleting Audit Sessions

You can delete multiple audit sessions at once directly from the sessions list.

1. On the **Audit** sessions list page, tick the checkbox next to each session you want to delete.
2. A **Delete Selected (N)** button appears next to the Filter button, where **N** is the number of sessions you have checked.
3. Click **Delete Selected (N)**. A loading spinner appears on the button while the deletion is in progress.
4. Once complete, a notification appears confirming success or describing any errors, and the list refreshes automatically.

!!! warning "Only in-progress sessions can be deleted"
    If any of the sessions you have selected has a status other than **In Progress**, the delete will be blocked and an error message will explain which sessions cannot be removed. Deselect any completed or otherwise finished sessions and try again.

!!! note "No per-row delete button"
    The individual delete button that previously appeared on each session row has been removed. Bulk select-and-delete is now the only way to delete sessions.

---

## Common Questions

**Why are some visits missing?**
Visits only appear if they have images attached to the question types you selected. If a FLW didn't upload a photo for that question, their visits won't be included.

**Can I pause and come back?**
Yes — your progress saves automatically. Open the session anytime to continue where you left off.

**What does the AI check for?**
The AI looks at image quality (blur, brightness, framing), whether the measurement shown is within expected ranges, and whether required items are visible. It does not access patient health records — only the images themselves.

**What is the MUAC OverZoom agent?**
When a MUAC image type is selected, you can choose the **MUAC OverZoom** agent from the AI reviewer dropdown that appears beneath that image type. It automatically identifies photos taken with excessive zoom and badges them with its classification. If you have ticked the pre-tag checkbox for hyperzoomed images, those images are also pre-tagged **Fail** with a red **Hyperzoomed** badge before your review begins. If the checkbox is unticked, the badge still shows the AI's classification but no Pass/Fail is applied automatically.

**Can I review the same set of visits twice?**
Yes — create a new session with the same filters. Each session is independent.
