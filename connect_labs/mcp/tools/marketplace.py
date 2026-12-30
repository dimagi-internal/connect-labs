"""marketplace_* — the organisation directory and the rounds it answers.

These exist so an agent looking at a marketplace page can read the rows behind
it. The page declares only a SELECTION (slugs plus the tool that resolves them),
and the agent calls in here for the substance — so one place decides what a row
says, and the copy on the screen cannot go stale between render and use.

A round's submissions are not "anyone may read it": who answered a round and
what they said are what organisations told the round's owner, so only its
members and platform support read them (``access.can_read_round_responses``).
That covers ``marketplace_round_responses``, ``include_applicants`` on
``marketplace_rounds_list`` and the ``applied_programs`` an org row carries.

Read-only for the directory, with two exceptions. Writing to it is the LLO Directory sheet's
job, and a tool that wrote rows here would be a second source of truth for rows a human
maintains. ``marketplace_import`` writes nothing of its own: it runs the importer that
copies the sheet into labs, so a person or agent who has just edited the sheet does not
have to wait for the daily beat or find an engineer. ``marketplace_org_separate`` moves
answers to another organisation when one name turned out to be two, which a sheet joined
by name cannot say.

**These return contact details — real people's names, addresses and phone
numbers.** That is deliberate: drafting an outreach email per organisation is
what the directory is for, and every labs user can already read the same fields
on ``/labs/marketplace/org/<slug>/``. Two consequences worth holding onto:

* They land in an agent transcript that persists. Nothing here should grow a
  field the org page does not already show.
* ``contacts`` is opt-in per call (``include_contacts``), so the common
  "what is in this round" question does not drag PII through a transcript that
  had no use for it.
"""

from __future__ import annotations

import logging
from typing import Any

from connect_labs.labs.models import LabsOrg
from connect_labs.marketplace import programs, queries
from connect_labs.marketplace.responses import personal_question_ids

from .. import outline
from ..tool_registry import MCPToolError, register

logger = logging.getLogger(__name__)

#: One page of the directory. The whole network is a few hundred rows, so this is
#: a guard against an accidental full dump into a transcript rather than a real
#: paging scheme.
MAX_ORGS = 100


def _contact(contact) -> dict[str, Any]:
    return {
        "name": contact.full_name,
        "role": contact.role_title,
        "email": contact.email,
        "is_main_poc": contact.is_main_poc,
    }


def _org(org, *, delivered_by_name, readable, include_contacts: bool) -> dict[str, Any]:
    profile = getattr(org, "marketplace_profile", None)
    out = {
        "slug": org.slug,
        "name": org.name,
        "short_name": org.short_name or "",
        "country": org.country or "",
        # What they have DELIVERED on Connect, and what they have asked to
        # deliver. The gap between the two is the thing a person scanning this
        # page is looking for, so an agent should see it the same way.
        "delivered_programs": sorted(p["label"] for p in programs.chips(delivered_by_name.get(org.name, ()))),
        "applied_programs": sorted(p["label"] for p in programs.chips(queries.applied_programs_of(org, readable))),
    }
    if profile is not None:
        out.update(
            {
                "countries": list(profile.countries or []),
                "regions": list(profile.regions or []),
                "website": profile.website or "",
                "year_established": profile.year_established,
                "team_size": profile.team_size,
                "has_used_connect": profile.has_used_connect,
                "joined_at": profile.joined_at.isoformat() if profile.joined_at else None,
                # The basis travels with the date because they are not
                # equivalent: some are an exact submission date and some a
                # cohort's publication date shared by everyone in it.
                "joined_basis": profile.joined_basis or "",
                "notes": profile.notes or "",
            }
        )
    if include_contacts:
        out["contacts"] = [_contact(c) for c in org.contacts.all()]
    return out


@register(
    name="marketplace_orgs_get",
    description=(
        "Read organisations from the labs marketplace directory (the LLO "
        "Directory), by slug. This is the tool the marketplace network page "
        "names as its `backing_tool`: when a page has declared "
        "`labs-marketplace://orgs` with a list of visible_ids, pass those same "
        "slugs here to read the rows the person is looking at. Returns each "
        "org's profile, the programs it has delivered on Connect and the ones "
        "it applied to, and — only when `include_contacts` is true — its named "
        "contacts with email addresses, for drafting outreach. Pass "
        "`include_contacts` only when you are actually going to write to them: "
        "the addresses are real people's and they persist in this transcript. "
        "Read-only; the directory is maintained in the source sheet and "
        "imported by `marketplace_import`."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "slugs": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "Org slugs to read, normally the `visible_ids` from the page's "
                    f"declared state. At most {MAX_ORGS} per call."
                ),
            },
            "include_contacts": {
                "type": "boolean",
                "description": (
                    "Include each org's named contacts (name, role, email). Defaults "
                    "to false — ask for them only when the task is to contact people."
                ),
            },
        },
        "required": ["slugs"],
        "additionalProperties": False,
    },
)
def marketplace_orgs_get(user, slugs: list[str], include_contacts: bool = False) -> dict[str, Any]:
    if not slugs:
        raise MCPToolError("INVALID_ARGUMENT", "Pass at least one org slug.")
    if len(slugs) > MAX_ORGS:
        raise MCPToolError(
            "INVALID_ARGUMENT",
            f"{len(slugs)} slugs is more than this tool returns at once ({MAX_ORGS}). "
            "Narrow the page's filters, or ask for the slugs you actually need.",
        )

    wanted = [str(s).strip() for s in slugs if str(s).strip()]
    rows = LabsOrg.objects.filter(slug__in=wanted).select_related("marketplace_profile").prefetch_related("contacts")
    by_slug = {org.slug: org for org in rows}
    from connect_labs.solicitations import access

    delivered_by_name = queries.delivered_programs_by_org_name()
    readable = access.readable_round_ids(user)

    # Slugs that matched nothing are reported rather than dropped: a page and the
    # directory can disagree after an import, and an agent silently drafting
    # nine emails when it was asked for ten is the bad failure here.
    found = [
        _org(by_slug[s], delivered_by_name=delivered_by_name, readable=readable, include_contacts=include_contacts)
        for s in wanted
        if s in by_slug
    ]
    missing = [s for s in wanted if s not in by_slug]
    return {"organizations": found, "count": len(found), "not_found": missing}


#: What `marketplace_rounds_list` leaves out of a round until `include` names it.
ROUND_PARTS = ("description", "goals", "question_details", "followup_questions", "scope_of_work")
#: Tried in turn when a round's question texts are too long for one answer. Text that is not in Latin letters
#: takes up to six characters a letter, so a big round may have room for its ids alone.
TEXT_CHARS = (300, 200, 120, 60, 40, 25, 12, 0)
#: A shorter text says little: whatever is less useful is left out before a text is cut below this.
USEFUL_TEXT_CHARS = 60
#: A scope of work longer than this makes way for the questions when a round is too long for one answer.
SCOPE_CHARS = 5_000


@register(
    name="marketplace_rounds_list",
    description=(
        "List the EOI and RFP rounds in the labs marketplace — what each is for, "
        "when it opened and closed, when it was last imported, and how many "
        "organisations answered. Pass `slug` for one round with its own `questions` "
        "as {id, text} (a list gives only the `question_count`) and one short row per "
        "follow-up form; a form's questions come with `followup_form` (one form) or "
        "`include: ['followup_questions']` (all of them). It also gives, for those who may read its answers, the `warnings` "
        "about answers not arriving. CHANGED 30 December 2026: a round's long parts "
        "come only when `include` names them; `not_included` gives the length in "
        "characters of each one left out, and one that is not there and not in "
        "`not_included` does not exist. Where even the texts are too long for one "
        "answer they are shortened to `question_texts_cut_at` characters, and "
        "`question_texts_note` says how to read them whole; the ids never are. Pass `include_applicants` to get the "
        "organisations that answered it with what became of each (whether they "
        "went on to deliver). This is how 'draft something for each org in THIS "
        "EOI' resolves the round the person is looking at: the round page "
        "declares `labs-marketplace://rounds/<slug>`. Read-only."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "slug": {
                "type": "string",
                "description": "One round, by slug. Omit to list them all.",
            },
            "open_only": {
                "type": "boolean",
                "description": "Only rounds still open for submissions.",
            },
            "include_applicants": {
                "type": "boolean",
                "description": (
                    "Include the organisations that answered each round, with the "
                    "outcome for each. Requires `slug` — it is a lot of rows "
                    "otherwise, and no question needs every applicant of every round."
                ),
            },
            "include": {
                "type": "array",
                "items": {"type": "string", "enum": list(ROUND_PARTS)},
                "description": (
                    "Long parts to give in full; requires `slug`. `description`: the round's description. "
                    "`goals`: what it set out to achieve. `question_details`: each of its `questions` with its "
                    "type, options, help, section, grid and the forms that ask it. `scope_of_work`: given "
                    "anyway unless the round is too long for one answer. `followup_questions`: every follow-up "
                    "form's questions; where all are too long for one answer the round's own are left out."
                ),
            },
            "followup_form": {
                "type": "string",
                "description": "Give the questions of the follow-up form with this `key`; requires `slug`.",
            },
        },
        "additionalProperties": False,
    },
)
def marketplace_rounds_list(
    user,
    slug: str = None,
    open_only: bool = False,
    include_applicants: bool = False,
    include: list[str] | None = None,
    followup_form: str | None = None,
) -> dict[str, Any]:
    named = set(include or [])
    if unknown := sorted(named - set(ROUND_PARTS)):
        raise MCPToolError("INVALID_ARGUMENT", f"`include` takes {', '.join(ROUND_PARTS)}; not {', '.join(unknown)}.")
    if (named or followup_form) and not slug:
        which = "include" if named else "followup_form"
        raise MCPToolError("INVALID_ARGUMENT", f"`{which}` needs a `slug`: it gives one round's long parts.")
    if include_applicants and not slug:
        raise MCPToolError(
            "INVALID_ARGUMENT",
            "include_applicants needs a `slug`: every applicant of every round is "
            "more rows than any question wants.",
        )

    # `open_rounds()` rather than a status filter: a round's stored status is
    # typed by hand and goes stale the day its deadline passes, so the dates
    # decide. Reusing the page's own helper keeps the two from disagreeing.
    rounds = queries.open_rounds() if open_only else queries.rounds_with_counts()
    if slug:
        rounds = rounds.filter(slug=slug)
    from connect_labs.marketplace import intake
    from connect_labs.solicitations import access

    rounds = rounds.select_related("owner_org")
    if include_applicants:
        round_ = rounds.first()
        if round_ is not None and not access.can_read_round_responses(user, round_):
            raise MCPToolError(
                "PERMISSION_DENIED",
                f"Only members of the organisation that ran {slug!r} "
                f"({round_.owner_name or 'its owner'}) may see who applied to it.",
            )

    out = []
    first_service = queries.first_service_by_org_name() if include_applicants else {}
    for round_ in rounds:
        followup_forms, followups_left_out = _followup_rows(round_, "followup_questions" in named, followup_form)
        row = {
            "slug": round_.slug,
            "title": round_.title,
            "type": round_.get_solicitation_type_display(),
            "status": round_.status,
            "published_on": round_.published_on.isoformat() if round_.published_on else None,
            "application_deadline": (round_.application_deadline.isoformat() if round_.application_deadline else None),
            "decision_on": round_.decision_on.isoformat() if round_.decision_on else None,
            "scope_of_work": round_.scope_of_work or "",
            "contact_email": round_.contact_email or "",
            "target_countries": round_.target_countries or "",
            "priority_countries": round_.priority_countries or [],
            # Where follow-ups come from (`marketplace_round_followups_set`), without the
            # sheet's address; a form's questions only when asked for.
            "followup_forms": followup_forms,
            # `applications` counts submissions; `organisations` counts
            # applicants, counting each unattributed submission separately
            # because assuming two of them are the same org is the judgement
            # being deferred. `unresolved` says how many await that verdict.
            "applications": round_.applications,
            "organisations": round_.organisations,
            "unresolved": round_.unresolved,
            "question_count": len(round_.questions or []),
            "last_ingested_at": round_.last_ingested_at.isoformat() if round_.last_ingested_at else None,
        }
        # What the round set out to achieve is `goals` (`marketplace_round_goals_set`); {} when none.
        long_parts = {"description": round_.description or "", "goals": round_.goals or {}}
        # An empty part is given: it says there is none.
        row.update({part: value for part, value in long_parts.items() if part in named or not value})
        left_out = {part: outline.size(value) for part, value in long_parts.items() if part not in row}
        questions = list(round_.questions or [])
        if questions and "question_details" not in named:
            left_out["question_details"] = outline.size(questions)
            questions = [{"id": q["id"], "text": q.get("text") or ""} for q in questions]
        if followups_left_out:
            left_out["followup_questions"] = outline.size(followups_left_out)
        if left_out:
            row["not_included"] = left_out
        if slug:
            row["questions"] = questions
            # The round's page shows these to the same people.
            if access.can_read_round_responses(user, round_):
                row["warnings"] = intake.report(round_)["warnings"]
        if include_applicants:
            row["applicants"] = [
                {
                    "slug": a["org"].slug if a["org"] else None,
                    "name": a["name"],
                    "country": a["country"] or "",
                    # after / before / never / unresolved — what became of them,
                    # not merely that they applied.
                    "outcome": a["outcome"],
                    "submissions": a["submissions"],
                }
                for a in queries.round_applicants(round_, first_service)
            ]
        out.append(row)

    if slug and not out:
        raise MCPToolError("NOT_FOUND", f"No marketplace round with slug {slug!r}.")
    if slug and "question_details" not in named:
        out = [_with_texts_that_fit(out[0], keep_scope="scope_of_work" in named)]
    return {"rounds": out, "count": len(out)}


def _followup_rows(round_, every: bool, only: str | None) -> tuple[list[dict], list]:
    """One row per follow-up form, with its questions if ``every`` or its key is ``only``, and the rest."""
    forms = round_.followup_forms or []
    if only and only not in {f.get("key") for f in forms}:
        has = ", ".join(str(f.get("key")) for f in forms) or "none"
        raise MCPToolError("INVALID_ARGUMENT", f"No follow-up form {only!r} on this round; it has: {has}.")
    rows, left_out = [], []
    for form in forms:
        questions = [{**q, "text": q.get("text") or ""} for q in form.get("questions") or []]
        row = {k: v for k, v in form.items() if k not in {"spreadsheet_id", "tab", "links", "questions"}}
        row["question_count"] = len(questions)
        if every or form.get("key") == only:
            row["questions"] = questions
        else:
            left_out += questions
        rows.append(row)
    return rows, left_out


def _with_texts_that_fit(row: dict, keep_scope: bool) -> dict:
    """``row`` with every question id, and its texts shortened only as far as its caller needs; or as it is when
    that is no help."""
    whole, limit = row, outline.most()
    room = limit and limit - 100  # for what is around the row
    if not limit or outline.size(row) <= room:
        return row
    if outline.size(row["scope_of_work"]) > SCOPE_CHARS and not keep_scope:
        row = _left_out(row, "scope_of_work")
        if outline.size(row) <= room:
            return row
    # Everything less useful goes before a text is cut to where it says little.
    least = row if keep_scope or "scope_of_work" not in row else _left_out(row, "scope_of_work")
    if any("questions" in f for f in row["followup_forms"]):  # asked for by name, so the round's own make way
        fewest = _left_out(least, "questions")
    else:
        forms = [{k: f[k] for k in ("key", "label", "question_count") if k in f} for f in row["followup_forms"]]
        fewest = {**least, "followup_forms": forms}
    for candidate, lengths in (
        (row, [n for n in TEXT_CHARS if n >= USEFUL_TEXT_CHARS]),
        (least, [USEFUL_TEXT_CHARS]),
        (fewest, TEXT_CHARS),
    ):
        for longest in lengths:
            shorter = _with_texts_cut(candidate, longest)
            if outline.size(shorter) <= room:
                return shorter
    return whole


def _left_out(row: dict, part: str) -> dict:
    """``row`` without ``part``, named in `not_included`."""
    rest = {k: v for k, v in row.items() if k != part}
    return {**rest, "not_included": {**row.get("not_included", {}), part: outline.size(row[part])}}


def _with_texts_cut(row: dict, longest: int) -> dict:
    """``row`` with every question text at most ``longest`` characters, and a note that says so."""

    def short(questions):
        texts = [q["text"] for q in questions]
        cut = [t if len(t) <= longest else t[: longest - 1] + "…" if longest else "" for t in texts]
        return [{**q, "text": t} for q, t in zip(questions, cut, strict=True)]

    row = {
        **row,
        "question_texts_cut_at": longest,
        "question_texts_note": (
            f"The id of every question asked for is here; the texts are cut at {longest} characters to fit one "
            'answer. For whole texts, call again with `answer_path`, e.g. "rounds.0.questions.0:50", or for a '
            "follow-up form name it in `followup_form`."
        ),
        "followup_forms": [
            {**f, "questions": short(f["questions"])} if "questions" in f else f for f in row["followup_forms"]
        ],
    }
    return {**row, "questions": short(row["questions"])} if "questions" in row else row


#: The most submissions one call returns. The Community Health RFI 2026 has
#: 333, so a round can outgrow one call: page with `offset` until `next_offset`
#: is null. An agent gets fewer when they are too long for one answer (`_page_that_fits`).
MAX_RESPONSES = 200
#: Kept free on a page for its counts and `page_shortened`.
PAGE_NOTE_CHARS = 700


@register(
    name="marketplace_round_responses",
    description=(
        "Read every submission to one marketplace EOI/RFP round: each applicant's "
        "answers to every question, in the form's order, with the directory "
        "organisation it was matched to (slug, or null when unmatched). Use it to "
        "summarise a round, compare applicants and recommend a shortlist; pair it "
        "with `marketplace_orgs_get` on the matched slugs for each organisation's "
        "history (what it applied to before, what it delivered). Only the round's "
        "owner (Dimagi) and platform support may read it. An owned call's `slug` "
        "(get_solicitation) works too, for the call's managers only: its submitted "
        "responses, in the same shape, for its AI review. The contact person's "
        "name, email, phone and signature are left out unless `include_contacts` "
        "is true — ask for them only when you are going to write to them. A call returns "
        "at most 200 submissions; when `next_offset` is not null, call again with "
        "`offset` set to it until it is null — `truncated` alone never means the "
        "read is complete. CHANGED 30 December 2026: a page too long for you to receive "
        "holds fewer submissions than `limit`, whole, and `page_shortened` says how many: "
        "always take the next `offset` from `next_offset`, never by adding `limit`. Criteria "
        "too long to leave room for submissions lose their long texts, and "
        "`round.not_included` says how to read them. "
        "An applicant that answered a follow-up form carries `followups`: [{form, "
        "program, submitted_at, answers: [{question, answer}]}]. Read them with its "
        "application; a review's evidence quotes only the application, so cite a follow-up "
        "as {source: 'labs', detail}. To count or chart answers, pass `summary`: one short "
        "answer with the totals per day, country and form, the organisations new to the round "
        "each day, and no submissions; add `question_ids` to count those questions' answers "
        "(choices, rankings, how they heard of it). To read some questions only, pass "
        "`question_ids` without `summary`. `intake` says, per form, how many answers its "
        "sheet held at the last import beside labs' own, the newest of each, and whether the "
        "form still takes answers; read its `warnings` before calling a quiet spell a lull. "
        "Read-only."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "slug": {"type": "string", "description": "The round's slug, from `marketplace_rounds_list`."},
            "offset": {
                "type": "integer",
                "minimum": 0,
                "description": "Submissions to skip; use the previous page's `next_offset`.",
            },
            "limit": {
                "type": "integer",
                "minimum": 1,
                "maximum": 200,
                "description": "The most submissions to return in this page (default and maximum 200).",
            },
            "include_contacts": {
                "type": "boolean",
                "description": "Include each submission's contact name, emails, phone and signature line.",
            },
            "question_ids": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "Only these questions' answers (ids as `answers` and `marketplace_rounds_list` with `slug` "
                    "give them; a follow-up form's with its `followup_form`), on the application and on "
                    "any follow-up that asks them; [] for none, which leaves each submission's organisation, "
                    "date and country. With `summary`: count these questions' answers, at most 30, on the "
                    "application only."
                ),
            },
            "summary": {
                "type": "boolean",
                "description": (
                    "Counts only, no submissions: per day, country and form; `new_organisations_by_day`, each "
                    "organisation on the day it first applied to this round (a submission matched to none counts "
                    "as its own, as in `marketplace_rounds_list`); and with `question_ids`, `answers`: per "
                    "question, how many `answered` and the count of each value. Each choice of a "
                    "several-choice answer counts; a ranking is one question per ranked item, its values the "
                    "ranks. A typed answer is listed only when 3 or more submissions gave it. `not_listed` "
                    "counts the rest."
                ),
            },
        },
        "required": ["slug"],
        "additionalProperties": False,
    },
)
def marketplace_round_responses(
    user,
    slug: str,
    include_contacts: bool = False,
    offset: int = 0,
    limit: int = MAX_RESPONSES,
    question_ids: list[str] | None = None,
    summary: bool = False,
) -> dict[str, Any]:
    from connect_labs.marketplace import answer_counts, followup_responses, intake
    from connect_labs.solicitations import access

    round_ = _reviewable(user, slug)
    if not access.can_open_review(user, round_):
        raise MCPToolError(
            "PERMISSION_DENIED",
            f"Only members of the organisation that ran {slug!r} "
            f"({round_.owner_name or 'its owner'}) may read its responses.",
        )

    questions = list(round_.questions or [])
    personal = set() if include_contacts else personal_question_ids(questions, round_.column_map)
    shown = [q for q in questions if q["id"] not in personal]
    withheld = len(questions) - len(shown)
    if question_ids is not None:
        known = {q["id"] for q in shown}
        if not summary:
            on_followups = followup_responses.readable_questions(round_, include_contacts)
            known |= {q["id"] for form in on_followups.values() for q in form}
        refused = sorted(set(question_ids) - known)
        if refused:
            raise MCPToolError(
                "INVALID_ARGUMENT",
                f"No such question{' on the application' if summary else ''}, or one withheld without "
                f"`include_contacts`: {', '.join(refused)}.",
            )
        shown = [q for q in shown if q["id"] in question_ids]

    # An owned call holds respondents' unsent drafts: never read by anyone but the respondent.
    rows = (
        round_.responses.exclude(status="draft")
        .select_related("llo_entity")
        .order_by("source_form", "source_row", "pk")
    )
    if summary:
        counted = [] if question_ids is None else shown
        if len(counted) > answer_counts.MAX_QUESTIONS:
            raise MCPToolError(
                "INVALID_ARGUMENT",
                f"`summary` counts at most {answer_counts.MAX_QUESTIONS} questions a call; "
                f"`question_ids` names {len(counted)}. Ask for them in several calls.",
            )
        return {
            "round": {"slug": round_.slug, "title": round_.title},
            **_response_counts(rows),
            **({"answers": answer_counts.count_answers(rows, counted)} if question_ids is not None else {}),
            "intake": intake.report(round_),
        }
    total = rows.count()
    offset = max(int(offset or 0), 0)
    limit = min(max(int(limit or MAX_RESPONSES), 1), MAX_RESPONSES)
    # A round with several forms holds each form's questions; a submission
    # answers only its own form's, so only those are listed against it.
    multi_form = len(round_.directory_forms) > 1
    out = []
    page = list(rows[offset : offset + limit])
    followups = followup_responses.answers_for(
        round_, page, include_contacts=include_contacts, question_ids=question_ids
    )
    for response in page:
        answers = response.responses or {}
        row = {
            # What `create_review` and `list_reviews` take.
            "response_id": response.pk,
            "source_row": response.source_row,
            # Which of the round's forms (its Slug on the directory sheet).
            "form": response.source_form,
            "org_name": response.org_name,
            # The directory organisation, only where the import was certain;
            # an unmatched submission says so rather than borrowing a near name.
            "org_slug": response.llo_entity.slug if response.llo_entity_id else None,
            "match_state": response.match_state,
            "submitted_at": response.submission_date.isoformat() if response.submission_date else None,
            "country": response.country_as_submitted,
            "website": response.website_as_submitted,
            # `question_id` is what a review's evidence cites (`create_review` claims).
            "answers": [
                {"question_id": q["id"], "question": q["text"], "answer": answers.get(q["id"], "")}
                for q in shown
                if not multi_form or q["id"] in answers
            ],
        }
        if include_contacts:
            row["contact"] = {"name": response.submitted_by_name, "emails": response.submitted_by_email}
        if response.pk in followups:
            row["followups"] = followups[response.pk]
        out.append(row)

    answer = {
        "round": {
            "slug": round_.slug,
            "title": round_.title,
            "type": round_.get_solicitation_type_display(),
            "owner": round_.owner_name,
            "application_deadline": (round_.application_deadline.isoformat() if round_.application_deadline else None),
            "target_countries": round_.target_countries or "",
            "announcement_url": round_.announcement_url or "",
            "last_ingested_at": round_.last_ingested_at.isoformat() if round_.last_ingested_at else None,
            "evaluation_criteria": round_.evaluation_criteria or [],
            "rubric_version": round_.rubric_version or "",
            "criteria_basis": round_.criteria_basis or "",
            "summary_url": round_.summary_url or "",
            "priority_countries": round_.priority_countries or [],
            "questions_withheld": withheld,
        },
        "intake": intake.report(round_),
    }
    fits = _page_that_fits(answer, out)
    # Not `len(fits) < len(out)`: a page of one submission is kept even when it is too long.
    too_long = outline.most() and outline.size([answer, out]) > outline.most() - PAGE_NOTE_CHARS
    if too_long and (slim := _without_long_criteria(answer["round"])):
        answer["round"] = slim
        fits = _page_that_fits(answer, out)
    if len(fits) < len(out):
        answer["page_shortened"] = (
            f"{len(fits)} of the {len(out)} submissions asked for: more is too long for one answer. Go on at "
            "`next_offset`. For more on a page, name fewer questions in `question_ids` ([] for none); to count "
            'answers, use `summary`; to save whole pages to files, pass `answer_path: "*"`.'
        )
    end = offset + len(fits)
    return {
        **answer,
        "responses": fits,
        "count": len(fits),
        "total": total,
        "offset": offset,
        # Where the next page starts; null once the last submission is out.
        "next_offset": end if end < total else None,
        "truncated": end < total,
    }


def _without_long_criteria(round_: dict) -> dict | None:
    """``round_`` without the texts of its criteria, when they take over a quarter of the answer; else None."""
    quarter = outline.most() // 4
    parts = {part: outline.size(round_[part]) for part in ("evaluation_criteria", "criteria_basis")}
    if sum(parts.values()) <= quarter:
        return None
    slim = {k: v for k, v in round_.items() if k not in parts}
    # Their ids, names and weights, unless those are too many; never an empty list, which says there are none.
    short = [
        {k: v for k, v in c.items() if outline.size(v) <= 200} if isinstance(c, dict) else c
        for c in round_["evaluation_criteria"]
    ]
    if outline.size(short) <= quarter:
        slim["evaluation_criteria"] = short
    how = (
        "Too long to give beside the submissions, with their lengths in characters. To read them, call again with "
        '`answer_path`: "round.evaluation_criteria.0:5" (then 5:10, and so on), "round.criteria_basis".'
    )
    return {**slim, "not_included": {**parts, "how": how}}


def _page_that_fits(answer: dict, rows: list[dict]) -> list[dict]:
    """The first of ``rows`` its caller can receive beside ``answer``: all for a script, always at least one."""
    limit = outline.most()
    if not limit:
        return rows
    room = limit - outline.size(answer) - PAGE_NOTE_CHARS
    for n, row in enumerate(rows):
        room -= outline.size(row) + 2
        if room < 0:
            return rows[: max(n, 1)]
    return rows


def _response_counts(rows) -> dict[str, Any]:
    """How many submissions, per day, country and form. One that names several countries counts in each.

    And how many organisations, each on the day of its first dated submission. One nobody could match counts
    as its own organisation, as `queries.rounds_with_counts` counts them.
    """
    from collections import Counter

    from connect_labs.marketplace.countries import parse_cell

    days: Counter = Counter()
    forms: Counter = Counter()
    countries: Counter = Counter()
    by_country_and_day: dict[str, Counter] = {}
    first_day: dict = {}
    total = 0
    values = rows.values_list("pk", "llo_entity_id", "submission_date", "source_form", "country_as_submitted")
    for pk, org_id, submitted, form, country in values:
        total += 1
        day = submitted.date().isoformat() if submitted else "undated"
        applicant = ("org", org_id) if org_id else ("submission", pk)
        # Any date sorts before "undated".
        first_day[applicant] = min(day, first_day.get(applicant, day))
        days[day] += 1
        forms[form] += 1
        for name in parse_cell(country or "")[0] or ["not recognised"]:
            countries[name] += 1
            by_country_and_day.setdefault(name, Counter())[day] += 1
    return {
        "total": total,
        "organisations": len(first_day),
        "by_day": dict(sorted(days.items())),
        "new_organisations_by_day": dict(sorted(Counter(first_day.values()).items())),
        "by_form": dict(sorted(forms.items())),
        "by_country": dict(countries.most_common()),
        "by_country_and_day": {name: dict(sorted(c.items())) for name, c in sorted(by_country_and_day.items())},
    }


def _reviewable(user, slug: str):
    """A directory round by slug, or an owned call its caller manages; NOT_FOUND otherwise.

    An owned call goes through the same review tools as a round (one review
    experience), but its responses are confidential to its managers: to anyone
    else it is NOT_FOUND, exactly as a slug that names nothing, so these tools
    never confirm that someone else's call exists. A directory round keeps its
    PERMISSION_DENIED for a non-member, as before.
    """
    from connect_labs.solicitations import access
    from connect_labs.solicitations.local_models import Solicitation

    round_ = Solicitation.objects.select_related("owner_org").filter(slug=slug).first() if slug else None
    if round_ is not None and not access.is_directory_round(round_) and not access.can_open_review(user, round_):
        round_ = None
    if round_ is None:
        raise MCPToolError("NOT_FOUND", f"No marketplace round with slug {slug!r}.")
    return round_


def _round_or_refuse(user, slug: str):
    from connect_labs.solicitations import access

    round_ = _reviewable(user, slug)
    if not access.can_open_review(user, round_):
        raise MCPToolError(
            "PERMISSION_DENIED",
            f"Only members of the organisation that ran {slug!r} ({round_.owner_name or 'its owner'}) may read it.",
        )
    return round_


def _applicant_row(a) -> dict:
    return {
        "response_id": a["response"].pk,
        "org_slug": a["org"].slug if a["org"] else None,
        "name": a["name"],
        "country": a["country"] or "",
        "outcome": a["review"]["outcome"],
        "score": a["review"]["score"],
        "criteria_scores": a["review"]["criteria_scores"],
        "flags": a["review"]["flags"],
        "checked_by_person": a["review"]["by_person"],
        "has_ai": a["review"]["has_ai"],
        "rubric_version": a["review"]["rubric_version"],
    }


@register(
    name="marketplace_round_scores",
    description=(
        "How one marketplace EOI/RFP round scored: every applicant against every evaluation "
        "criterion, plus summary figures per criterion (how many scored, mean, median, the "
        "spread over 1-10, and the mean for the shortlist (recommended + backup) against "
        "everyone else; a small gap means the criterion did not decide the shortlist). Each "
        "applicant carries its lead review: a person's when one exists, else the AI's. "
        "`version` reads an earlier criteria version (its criteria and the reviews scored on "
        "it; `marketplace_round_versions` lists them); `compare_with` adds what changed between "
        "the two versions: whose recommendation moved, the mean score shift, and each "
        "criterion's weight, mean and shortlist gap in both. `reviews: \"ai\"` reads the AI's reviews "
        "alone, as the Review tab's AI Review and AI Analysis steps do: use it to judge the criteria "
        "(e.g. before writing AI Observations). Also returns the shown version's outcome rules and "
        "AI Observations. The same figures as the round's Review tab in labs. Also takes an owned "
        "call's `slug` (get_solicitation), for the call's managers only: its Review tab is the same. "
        "Only the round's owner may read it. Read-only."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "slug": {"type": "string", "description": "The round's slug, from `marketplace_rounds_list`."},
            "version": {"type": "string", "description": "A criteria version, e.g. v1. Default: current."},
            "compare_with": {"type": "string", "description": "Another version to compare with, e.g. v1."},
            "reviews": {
                "type": "string",
                "enum": ["lead", "ai"],
                "description": (
                    "Whose reviews to read: lead (default: a person's, else the AI's) or ai (the AI's alone)."
                ),
            },
        },
        "required": ["slug"],
        "additionalProperties": False,
    },
)
def marketplace_round_scores(
    user, slug: str, version: str = "", compare_with: str = "", reviews: str = "lead"
) -> dict[str, Any]:
    from connect_labs.marketplace import queries
    from connect_labs.solicitations import vocabulary

    round_ = _round_or_refuse(user, slug)
    names = sorted(round_.rubric_versions.values_list("version", flat=True), key=queries.version_number)
    for asked in (version, compare_with):
        if asked and asked not in names:
            raise MCPToolError("NOT_FOUND", f"{slug} has no criteria version {asked!r}; it has {names}.")
    shown = version or round_.rubric_version
    first_service = queries.first_service_by_org_name()
    kind = "ai" if reviews == "ai" else None
    applicants, reviewed, summary, criteria = queries.scores_at(round_, shown, first_service, kind)
    record = next((v for v in queries.version_history(round_) if v["version"] == shown), None)
    out = {
        "round": {
            "slug": round_.slug,
            "title": round_.title,
            "rubric_version": round_.rubric_version or "",
            "summary_url": round_.summary_url or "",
            "priority_countries": round_.priority_countries or [],
        },
        "version": shown,
        "versions": names,
        "reviews": "ai" if kind else "lead",
        "evaluation_criteria": criteria,
        "outcome_rules": record["outcome_rules"] if record else queries.outcome_rules_of(round_.criteria_basis)[1],
        "ai_observations": (
            {
                "text": record["observations"],
                "compared_with": record["observations_compared_with"],
                "by": record["observations_by"],
                "at": record["observations_at"].isoformat() if record["observations_at"] else None,
            }
            if record and record["observations"]
            else None
        ),
        # What each outcome and flag key means, as the page shows it.
        "vocabulary": {"outcomes": vocabulary.OUTCOMES, "flags": vocabulary.FLAGS},
        "criteria": summary["criteria"],
        "total": {"mean": summary["total_mean"], "median": summary["total_median"]},
        "outcomes": summary["outcomes"],
        "flags": dict(summary["flags"]),
        "rubric_versions": dict(summary["versions"]),
        "reviewed": {"people": reviewed["people"], "ai_only": reviewed["ai_only"], "none": reviewed["none"]},
        "applicants": [_applicant_row(a) for a in applicants],
    }
    if compare_with and compare_with != shown:
        first, second = sorted([compare_with, shown], key=names.index)
        comparison = queries.compare_at(round_, first, second, first_service, kind)
        out["comparison"] = {
            **comparison,
            "moved": [
                {
                    "response_id": m["applicant"]["response"].pk,
                    "name": m["applicant"]["name"],
                    "from": m["from_key"],
                    "to": m["to_key"],
                    "score_from": m["score_from"],
                    "score_to": m["score_to"],
                }
                for m in comparison["moved"]
            ],
        }
    return out


@register(
    name="marketplace_round_versions",
    description=(
        "Every criteria version of one marketplace round, oldest first: its criteria, basis, who "
        "wrote it and when, whether it is current, and how many AI and people's reviews were "
        "scored on it. A round keeps every version: rewriting the criteria adds one, and an AI "
        "re-score on new criteria keeps the earlier AI review as history. Owner only. Read-only."
    ),
    input_schema={
        "type": "object",
        "properties": {"slug": {"type": "string", "description": "The round's slug."}},
        "required": ["slug"],
        "additionalProperties": False,
    },
)
def marketplace_round_versions(user, slug: str) -> dict[str, Any]:
    from connect_labs.marketplace import queries

    round_ = _round_or_refuse(user, slug)
    return {
        "slug": round_.slug,
        "current": round_.rubric_version or "",
        "versions": [
            {
                **v,
                "created_at": v["created_at"].isoformat() if v["created_at"] else None,
                "observations_at": v["observations_at"].isoformat() if v["observations_at"] else None,
            }
            for v in queries.version_history(round_)
        ],
    }


@register(
    name="marketplace_round_version_archive",
    description=(
        "Put an earlier criteria version, and the AI reviews scored on it, back into a round's "
        "history: for history kept outside labs, e.g. a round whose criteria were replaced before "
        "labs kept versions. `criteria` ({id, name, weight, scoring_guide, rationale}) is needed "
        "the first time a version is archived; send reviews in batches. Each review is "
        "{response_id, criteria_scores, outcome, claims, flags, ask_next, notes, provenance, "
        "review_date} as `create_review` takes it; it is stored as a superseded AI review scored "
        "on that version's weights. Never the current version. Owner only. Get approval first."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "slug": {"type": "string"},
            "version": {"type": "string", "description": "The earlier version, e.g. v1."},
            "criteria": {"type": "array", "items": {"type": "object"}},
            "basis": {"type": "string"},
            "reviews": {"type": "array", "items": {"type": "object"}},
        },
        "required": ["slug", "version", "reviews"],
        "additionalProperties": False,
    },
    is_write=True,
)
def marketplace_round_version_archive(
    user, slug: str, version: str, reviews: list, criteria: list | None = None, basis: str = ""
) -> dict[str, Any]:
    from django.core.exceptions import PermissionDenied, ValidationError

    from connect_labs.solicitations.data_access import SolicitationsDataAccess
    from connect_labs.solicitations.local_models import Solicitation

    try:
        return SolicitationsDataAccess(user=user).archive_round_version(slug, version, reviews, criteria, basis)
    except Solicitation.DoesNotExist as e:
        raise MCPToolError("NOT_FOUND", str(e)) from e
    except PermissionDenied as e:
        raise MCPToolError("PERMISSION_DENIED", str(e)) from e
    except ValidationError as e:
        raise MCPToolError("BAD_REQUEST", "; ".join(e.messages)) from e


@register(
    name="marketplace_round_version_delete",
    description=(
        "Delete an earlier criteria version of a round and EVERY review scored on it (AI and "
        "people's, standing or superseded). It cannot be undone and never touches the current "
        "version. Returns how many reviews went, and how many of those were people's. Owner only. "
        "Get the requester's approval first, naming the counts from `marketplace_round_versions`."
    ),
    input_schema={
        "type": "object",
        "properties": {"slug": {"type": "string"}, "version": {"type": "string"}},
        "required": ["slug", "version"],
        "additionalProperties": False,
    },
    is_write=True,
)
def marketplace_round_version_delete(user, slug: str, version: str) -> dict[str, Any]:
    from django.core.exceptions import PermissionDenied, ValidationError

    from connect_labs.solicitations.data_access import SolicitationsDataAccess
    from connect_labs.solicitations.local_models import RubricVersion, Solicitation

    try:
        return SolicitationsDataAccess(user=user).delete_round_version(slug, version)
    except (Solicitation.DoesNotExist, RubricVersion.DoesNotExist) as e:
        raise MCPToolError("NOT_FOUND", str(e)) from e
    except PermissionDenied as e:
        raise MCPToolError("PERMISSION_DENIED", str(e)) from e
    except ValidationError as e:
        raise MCPToolError("BAD_REQUEST", "; ".join(e.messages)) from e


@register(
    name="marketplace_round_summary_set",
    description=(
        "Link one marketplace EOI/RFP round to its written summary (the shortlist report, usually a "
        "Google Doc), or clear the link with an empty url. The round page and its Scores page show "
        "the link to the round's owners. An https URL only. Only members of the organisation that "
        "ran the round may set it. Get the requester's approval first."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "slug": {"type": "string", "description": "The round's slug, from `marketplace_rounds_list`."},
            "url": {"type": "string", "description": "The summary's https URL; empty to clear."},
        },
        "required": ["slug", "url"],
        "additionalProperties": False,
    },
    is_write=True,
)
def marketplace_round_summary_set(user, slug: str, url: str) -> dict[str, Any]:
    from django.core.exceptions import PermissionDenied, ValidationError

    from connect_labs.solicitations.data_access import SolicitationsDataAccess
    from connect_labs.solicitations.local_models import Solicitation

    try:
        round_ = SolicitationsDataAccess(user=user).set_round_summary(slug, url)
    except Solicitation.DoesNotExist as e:
        raise MCPToolError("NOT_FOUND", str(e)) from e
    except PermissionDenied as e:
        raise MCPToolError("PERMISSION_DENIED", str(e)) from e
    except ValidationError as e:
        raise MCPToolError("BAD_REQUEST", "; ".join(e.messages)) from e
    return {"slug": round_.slug, "summary_url": round_.summary_url}


@register(
    name="marketplace_round_priorities_set",
    description=(
        "Set the priority countries of one marketplace EOI/RFP round: the countries its funders put "
        "first, in priority order. The round page lists them ahead of the other countries and splits "
        "its submissions-over-time chart into priority and other, and the AI review should weigh "
        'geography against them. Names are resolved to ISO 3166 ("DRC" works); an empty list clears '
        "them. Only members of the organisation that ran the round may set them. Get the requester's "
        "approval first."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "slug": {"type": "string", "description": "The round's slug."},
            "countries": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["slug", "countries"],
        "additionalProperties": False,
    },
    is_write=True,
)
def marketplace_round_priorities_set(user, slug: str, countries: list) -> dict[str, Any]:
    from django.core.exceptions import PermissionDenied, ValidationError

    from connect_labs.solicitations.data_access import SolicitationsDataAccess
    from connect_labs.solicitations.local_models import Solicitation

    try:
        round_ = SolicitationsDataAccess(user=user).set_round_priority_countries(slug, countries)
    except Solicitation.DoesNotExist as e:
        raise MCPToolError("NOT_FOUND", str(e)) from e
    except PermissionDenied as e:
        raise MCPToolError("PERMISSION_DENIED", str(e)) from e
    except ValidationError as e:
        raise MCPToolError("BAD_REQUEST", "; ".join(e.messages)) from e
    return {"slug": round_.slug, "priority_countries": round_.priority_countries}


@register(
    name="marketplace_round_goals_set",
    description=(
        "Set the goals of one marketplace EOI/RFP round: what it set out to achieve, which the round "
        "page grades red/amber/green. Replaces the round's goals whole; an empty object clears them. "
        "Keys (all optional): country_submissions ({target, by: 'YYYY-MM-DD', targets: {country: n} for a "
        "country's own target, countries: defaults to the round's priority countries} -- applicants wanted "
        "from each country by a date, each organisation once, shown first), submissions, "
        "credible (applicants rated credible), "
        "credible_score (the review score 1-100 that counts as credible, default 50), "
        "credible_outcomes (instead of a score: the review outcomes that count as credible, e.g. ['pick', 'backup']), "
        "credible_scores (instead of the review: {capability: {pass, parts}, quality: {pass, parts}, properties} -- "
        "two 1-5 scores the AI reads from the application and follow-up forms; credible is both at or above their "
        "pass marks, and only applicants that answered a follow-up are scored. Each part is {id, name, weight, "
        "strong: what a 5 looks like, followup: asked only on follow-ups}; each score's weights add up to 100. "
        "properties: [{key, label, means}] distinctive properties noted, never scored. Score with "
        "`marketplace_round_credibility_run`), "
        "amber_from (percent of a target "
        "that turns red to amber, default 60), programs ([{key, label, questions, countries?, top_choices?}] -- "
        "questions: the ids of the "
        "'which programs would you deliver' ranking question, one per form; countries: the program's own "
        "priority countries, used for it in place of the round's; top_choices: how far down its ranking an "
        "applicant may put the program and still count in per_program, default 1), focus (program keys the "
        "round funds), per_program (credible applicants wanted per focus program: ranked it within top_choices, "
        "based in one of its priority countries, and not failed by the Screen), country_cap "
        "(at most this many from one country), starts (when the funded programs would start, e.g. "
        "'Q1 2027'), area_choice_questions (ids of 'how did you choose your "
        "areas', one per form), area_choice_target (percent of those answering whose answer cites "
        "data, labelled by `marketplace_round_area_choice_classify`), open_questions "
        "([{question, inputs}] -- what the form cannot answer), tool_choice (how applicants came to the "
        "digital tools they use, from the follow-up forms, shown ungraded: {question: the row's question, "
        "reasons: {questions, options: [{label, kind: 'own' or 'outside', answers}]}, "
        "tools: {questions, options: [{label, answers}]}, figures: [{label, questions, answers}], "
        "compare: {tool: the label of one of `tools`, from: 30}} -- these question ids are the follow-up "
        "forms', under `followup_forms` in `marketplace_rounds_list`), profile ([{label, questions, answers}], "
        "at most 8 -- 'who is applying' shares shown ungraded, e.g. {label: 'legally registered', "
        "questions: [en id, fr id], answers: ['Yes', 'Oui']}: the share of organisations whose answer "
        "starts with one of `answers`, ignoring case and accents, of those who answered), "
        "screen ({answers: [[en id, fr id], ...] the open questions read, registration: [en id, fr id], "
        "org_type: [en id, fr id], min_words: 8, min_answers: 3} -- turns on the Screen: each applicant "
        "passes, fails, or waits for a person on three checks (a real organisation, answers of its own, "
        "the right type); each country row then splits its applicants by it, while the country target "
        "still counts them all; decide the uncertain ones with `marketplace_round_screen_decide`). "
        "Question ids come from `marketplace_rounds_list` with `slug`. Only members of the "
        "organisation that ran the round may set them. Get the requester's approval first."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "slug": {"type": "string", "description": "The round's slug."},
            "goals": {"type": "object", "description": "The round's goals; {} to clear them."},
        },
        "required": ["slug", "goals"],
        "additionalProperties": False,
    },
    is_write=True,
)
def marketplace_round_goals_set(user, slug: str, goals: dict) -> dict[str, Any]:
    from django.core.exceptions import PermissionDenied, ValidationError

    from connect_labs.solicitations.data_access import SolicitationsDataAccess
    from connect_labs.solicitations.local_models import Solicitation

    try:
        round_ = SolicitationsDataAccess(user=user).set_round_goals(slug, goals)
    except Solicitation.DoesNotExist as e:
        raise MCPToolError("NOT_FOUND", str(e)) from e
    except PermissionDenied as e:
        raise MCPToolError("PERMISSION_DENIED", str(e)) from e
    except ValidationError as e:
        raise MCPToolError("BAD_REQUEST", "; ".join(e.messages)) from e
    return {"slug": round_.slug, "goals": round_.goals}


@register(
    name="marketplace_round_screen_decide",
    description=(
        "Pass or fail one applicant's Screen on a marketplace round that uses it (goals.screen): a "
        "person's decision, which outranks the checks, most often for an applicant the checks left to a "
        "person. `response_id` is the submission's id (`marketplace_round_responses`); `why` is "
        "required and shown on the round page with who decided. result 'clear' removes this submission's "
        "decision only: the checks count again once none of the organisation's submissions has one (the "
        "latest decision on any of them counts). Only those who review the round may decide. Get the requester's "
        "approval first."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "response_id": {"type": "integer", "description": "The submission's id."},
            "result": {"type": "string", "enum": ["pass", "fail", "clear"]},
            "why": {"type": "string", "description": "Why; required unless clearing."},
        },
        "required": ["response_id", "result"],
        "additionalProperties": False,
    },
    is_write=True,
)
def marketplace_round_screen_decide(user, response_id: int, result: str, why: str = "") -> dict[str, Any]:
    from django.core.exceptions import PermissionDenied

    from connect_labs.solicitations.data_access import SolicitationsDataAccess
    from connect_labs.solicitations.local_models import SolicitationResponse

    try:
        decision = SolicitationsDataAccess(user=user).decide_screen(response_id, result, why)
    except SolicitationResponse.DoesNotExist as e:
        raise MCPToolError("NOT_FOUND", str(e)) from e
    except PermissionDenied as e:
        raise MCPToolError("PERMISSION_DENIED", str(e)) from e
    except ValueError as e:
        raise MCPToolError("BAD_REQUEST", str(e)) from e
    if decision is None:
        return {"response_id": response_id, "result": "cleared"}
    return {"response_id": response_id, "result": decision.result, "why": decision.why}


@register(
    name="marketplace_round_followups_set",
    description=(
        "Name where one marketplace round's follow-up forms are: forms sent only to those who "
        "already applied. Their answers are shown on each applicant's submission page and in the "
        "round table, and never count as submissions, organisations or countries. Each is linked "
        "to an applicant by email, then by organisation; one that matches nobody is listed on the "
        "round page as not linked. Replaces the round's list whole; [] clears it. To link one "
        "follow-up, use `marketplace_round_followup_link` instead. Each form: "
        "{key, label, spreadsheet_id, tab, program (the program it is about) or program_question "
        "(the header of the column saying which program a row is about), area_questions (ids of "
        "its questions about where they would work and what need or data guided that; read with "
        "the round's 'how did you choose your areas' answers by the area-choice goal), links (a "
        "person's decisions on rows the import left not linked, such as a misspelt name: "
        "{organisation name as written on the follow-up: '<form>:<source_row>' of its application, "
        "both from `marketplace_round_responses`}; they outrank the matching; a form that leaves "
        "`links` out keeps the ones it has, {} clears them)}. Read at the "
        "next import (`marketplace_import` with `rounds`), after which `marketplace_rounds_list` "
        "with `slug` shows each form's question ids. The directory's service account needs read "
        "access to the sheet. Only members of the organisation that ran the round may set them. "
        "Get the requester's approval first."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "slug": {"type": "string", "description": "The round's slug."},
            "forms": {
                "type": "array",
                "items": {"type": "object"},
                "description": "The follow-up forms; [] to clear.",
            },
        },
        "required": ["slug", "forms"],
        "additionalProperties": False,
    },
    is_write=True,
)
def marketplace_round_followups_set(user, slug: str, forms: list) -> dict[str, Any]:
    from django.core.exceptions import PermissionDenied, ValidationError

    from connect_labs.solicitations.data_access import SolicitationsDataAccess
    from connect_labs.solicitations.local_models import Solicitation

    try:
        round_ = SolicitationsDataAccess(user=user).set_round_followup_forms(slug, forms)
    except Solicitation.DoesNotExist as e:
        raise MCPToolError("NOT_FOUND", str(e)) from e
    except PermissionDenied as e:
        raise MCPToolError("PERMISSION_DENIED", str(e)) from e
    except ValidationError as e:
        raise MCPToolError("BAD_REQUEST", "; ".join(e.messages)) from e
    return {"slug": round_.slug, "followup_forms": round_.followup_forms}


@register(
    name="marketplace_round_followup_link",
    description=(
        "Say which application one follow-up of a marketplace round belongs to, when the import "
        "could not tell (the round page lists those as not linked). Changes only that decision, "
        "takes effect at once, outranks the matching and is kept by later imports. `response_id` "
        "null takes the decision back. It covers every follow-up on that form giving that "
        "organisation name, so check `followups` in the result. Only members of the organisation "
        "that ran the round. Get the requester's approval first."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "slug": {"type": "string", "description": "The round's slug."},
            "form": {
                "type": "string",
                "description": "The follow-up form's `key`, from `marketplace_rounds_list` with `slug`.",
            },
            "org_name": {"type": "string", "description": "The organisation name as written on the follow-up."},
            "response_id": {
                "type": ["integer", "null"],
                "description": "The application it belongs to; null to take the decision back.",
            },
        },
        "required": ["slug", "form", "org_name", "response_id"],
        "additionalProperties": False,
    },
    is_write=True,
)
def marketplace_round_followup_link(user, slug: str, form: str, org_name: str, response_id: int | None) -> dict:
    from django.core.exceptions import PermissionDenied, ValidationError

    from connect_labs.solicitations.data_access import SolicitationsDataAccess
    from connect_labs.solicitations.local_models import Solicitation

    try:
        round_, rows = SolicitationsDataAccess(user=user).link_round_followup(slug, form, org_name, response_id)
    except Solicitation.DoesNotExist as e:
        raise MCPToolError("NOT_FOUND", str(e)) from e
    except PermissionDenied as e:
        raise MCPToolError("PERMISSION_DENIED", str(e)) from e
    except ValidationError as e:
        raise MCPToolError("BAD_REQUEST", "; ".join(e.messages)) from e
    return {
        "slug": round_.slug,
        "form": form,
        "followups": [
            {
                "org_name": f.org_name,
                "source_row": f.source_row,
                "submitted_at": f.submitted_at.isoformat() if f.submitted_at else None,
                "response_id": f.response_id,
                "basis": f.match_basis,
            }
            for f in rows
        ],
        "links_on_form": len(next(x for x in round_.followup_forms if x["key"] == form).get("links") or {}),
    }


@register(
    name="marketplace_round_area_choice_classify",
    description=(
        "Start the AI labelling of one marketplace round's answers to 'how did you choose the areas "
        "you work in' (the question ids in the round's goals, `area_choice_questions`). Each answer "
        "is filed as data (cites surveys, health or population data, assessments), need (names a "
        "need, no evidence) or other (where they already are, access, donor's choice, not stated), "
        "with a one-line reason; the round page grades the share labelled data against the goal "
        "`area_choice_target`. Reads only answers that are new or changed since they were "
        "labelled, in the background; a new EOI import queues it by itself. Returns how many are "
        "waiting. Only members of the organisation that ran the round may start it."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "slug": {"type": "string", "description": "The round's slug, from `marketplace_rounds_list`."},
        },
        "required": ["slug"],
        "additionalProperties": False,
    },
    is_write=True,
)
def marketplace_round_area_choice_classify(user, slug: str) -> dict[str, Any]:
    from django.core.exceptions import PermissionDenied, ValidationError

    from connect_labs.solicitations.data_access import SolicitationsDataAccess
    from connect_labs.solicitations.local_models import Solicitation

    try:
        return SolicitationsDataAccess(user=user).classify_round_area_choices(slug)
    except Solicitation.DoesNotExist as e:
        raise MCPToolError("NOT_FOUND", str(e)) from e
    except PermissionDenied as e:
        raise MCPToolError("PERMISSION_DENIED", str(e)) from e
    except ValidationError as e:
        raise MCPToolError("BAD_REQUEST", "; ".join(e.messages)) from e


@register(
    name="marketplace_round_criteria_set",
    description=(
        "Set (replace) the evaluation criteria for one marketplace EOI/RFP round. A round's form "
        "went out without published criteria, so they are written after reading its submissions. "
        "Each criterion is {id, name, weight, scoring_guide, rationale}: `id` a short snake_case "
        "slug, `weight` a percentage (all weights sum to 100), `scoring_guide` the anchors for a "
        "1-10 score, `rationale` why it separates this pool of applicants. `basis` says how the "
        "criteria were derived and what was considered and dropped. Every replacement bumps "
        "`rubric_version`; reviews keep the version they scored against. Only members of the "
        "organisation that ran the round may set them. Get the requester's approval first."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "slug": {"type": "string", "description": "The round's slug, from `marketplace_rounds_list`."},
            "criteria": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string"},
                        "name": {"type": "string"},
                        "weight": {"type": "number"},
                        "scoring_guide": {"type": "string"},
                        "rationale": {"type": "string"},
                    },
                    "required": ["id", "name", "weight"],
                },
            },
            "basis": {"type": "string", "description": "How the criteria were arrived at."},
            "outcome_rules": {
                "type": "string",
                "description": (
                    "How scores become outcomes (Recommended, Recommended backup, Waitlist, Not recommended): "
                    "slots, conditions and overrides. Kept on the new version and shown on the Review tab's "
                    "Criteria step under Outcome rules. Leave it out of `basis`."
                ),
            },
        },
        "required": ["slug", "criteria"],
        "additionalProperties": False,
    },
    is_write=True,
)
def marketplace_round_criteria_set(
    user, slug: str, criteria: list, basis: str = "", outcome_rules: str = ""
) -> dict[str, Any]:
    from django.core.exceptions import PermissionDenied, ValidationError

    from connect_labs.solicitations.data_access import SolicitationsDataAccess
    from connect_labs.solicitations.local_models import Solicitation

    try:
        round_ = SolicitationsDataAccess(user=user).set_round_criteria(slug, criteria, basis, outcome_rules)
    except Solicitation.DoesNotExist as e:
        raise MCPToolError("NOT_FOUND", str(e)) from e
    except PermissionDenied as e:
        raise MCPToolError("PERMISSION_DENIED", str(e)) from e
    except ValidationError as e:
        raise MCPToolError("BAD_REQUEST", "; ".join(e.messages)) from e
    return {
        "slug": round_.slug,
        "rubric_version": round_.rubric_version,
        "evaluation_criteria": round_.evaluation_criteria,
        "criteria_basis": round_.criteria_basis,
        "outcome_rules": (outcome_rules or "").strip(),
    }


@register(
    name="marketplace_round_observations_set",
    description=(
        "Write the AI Observations on one criteria version of a marketplace EOI/RFP round: what stands "
        "out in the AI scores given on that version, usually read against the version before it "
        "(`compared_with`). Say what the figures show (a criterion that did not separate applicants, "
        "scores that track answer length, recommendations that moved and why, an outcome rule that "
        "placed nobody), each with the change to the criteria it suggests. Plain text; one observation "
        "per paragraph. Shown on the Review tab's AI Analysis step. Writing again replaces them; an "
        "empty text clears them. Only members of the organisation that ran the round may write them. "
        "Get the requester's approval first."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "slug": {"type": "string", "description": "The round's slug."},
            "version": {"type": "string", "description": "The criteria version the observations are on, e.g. v4."},
            "observations": {"type": "string", "description": "The observations; empty to clear."},
            "compared_with": {
                "type": "string",
                "description": "The version the scores were read against, e.g. v3. Omit for a first version.",
            },
        },
        "required": ["slug", "version", "observations"],
        "additionalProperties": False,
    },
    is_write=True,
)
def marketplace_round_observations_set(
    user, slug: str, version: str, observations: str, compared_with: str = ""
) -> dict[str, Any]:
    from django.core.exceptions import PermissionDenied, ValidationError

    from connect_labs.solicitations.data_access import SolicitationsDataAccess
    from connect_labs.solicitations.local_models import RubricVersion, Solicitation

    try:
        record = SolicitationsDataAccess(user=user).set_round_observations(slug, version, observations, compared_with)
    except (Solicitation.DoesNotExist, RubricVersion.DoesNotExist) as e:
        raise MCPToolError("NOT_FOUND", str(e)) from e
    except PermissionDenied as e:
        raise MCPToolError("PERMISSION_DENIED", str(e)) from e
    except ValidationError as e:
        raise MCPToolError("BAD_REQUEST", "; ".join(e.messages)) from e
    return {
        "slug": slug,
        "version": record.version,
        "observations": record.observations,
        "compared_with": record.observations_compared_with,
        "written_at": record.observations_at.isoformat() if record.observations_at else None,
    }


def _may_import(user) -> bool:
    """Dimagi members and platform operators: the people who maintain the directory.

    The import is global -- one sheet, one registry -- so it is not scoped to a round or
    an org the way the rest of this module is. It reads a sheet Dimagi owns and writes
    labs' copy of it, which is what "a member of the organisation that ran every round"
    already means.
    """
    from connect_labs.solicitations import access
    from connect_labs.supply_chain.runner import dimagi_org

    caller = access.caller_for(user)
    return bool(caller.is_operator or caller.is_member(dimagi_org()))


@register(
    name="marketplace_import",
    description=(
        "Copy the LLO Directory sheet into labs now: organisations, contacts, join dates, "
        "Connect-slug attributions and, with `eoi` (the default), the EOI/RFP rounds and every "
        "submission to them, matched to organisations. Run it after adding organisations to the "
        "directory sheet so they exist on labs and the round's unresolved count drops; the same "
        "import also runs daily. It never deletes anything (there is no prune here) and never "
        "changes a sheet row you maintain; it only refreshes the findings tab and the access "
        "columns on the rounds tab. Returns the counts, what it skipped, the data-quality "
        "findings and, per round, how many submissions matched an organisation and who still "
        "awaits one (`awaiting_verdict`: name, form, sheet row, submitted_at, country, website). "
        "Contacts, dates, attributions and verdicts whose organisation name differs from the "
        "Organizations tab only by case, accents or spacing are joined anyway, and listed under "
        "`names_aligned`. `dry_run` reads and reports without writing. Takes minutes, so it runs "
        "as a job: the result comes back here if it finishes quickly, otherwise poll `job_status`. "
        "Only Dimagi members and platform support may run it."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "eoi": {
                "type": "boolean",
                "default": True,
                "description": "Also import the EOI/RFP rounds and their submissions. Default true.",
            },
            "dry_run": {
                "type": "boolean",
                "default": False,
                "description": "Read the sheet and report what would be imported; write nothing.",
            },
            "open_only": {
                "type": "boolean",
                "default": False,
                "description": (
                    "Re-read only the rounds still taking applications (a round no longer open does not "
                    "change). Several times faster than the full import; the daily run still does them all."
                ),
            },
            "rounds": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Re-read only these round slugs (overrides `open_only`). An unknown slug is refused.",
            },
        },
        "additionalProperties": False,
    },
    is_write=True,
    long_running=True,
)
def marketplace_import(
    user, eoi: bool = True, dry_run: bool = False, open_only: bool = False, rounds: list[str] | None = None
) -> dict[str, Any]:
    from connect_labs.marketplace.importer import ImportFailed, run_import

    if not _may_import(user):
        raise MCPToolError(
            "PERMISSION_DENIED", "Only Dimagi members and platform support may run the marketplace import."
        )
    try:
        return run_import(eoi_rounds=eoi, dry_run=dry_run, open_only=open_only, rounds=rounds)
    except ImportFailed as e:
        raise MCPToolError(e.code, str(e)) from e


@register(
    name="marketplace_org_separate",
    description=(
        "Separate two organisations that share a name and were stored as one (the opposite of "
        "`supply_chain_org_merge`): move the answers in `response_ids` from `org_slug` to the other "
        "organisation. Give `country`, where the other one is based, to create it as "
        "'<name> (<country>)', or `to_slug` when it is already on file. Reviews, Screen decisions and "
        "labels move with each answer; follow-ups are matched again. The next import keeps the result. "
        "All or nothing, recorded with who and `why`. `dry_run` (the default) reports exactly what would "
        "happen and changes nothing; read its `check` list, get the requester's approval, then call "
        "again with dry_run false. Suspected cases are listed at /labs/marketplace/unmatched/; answers "
        "are `response_id` in `marketplace_round_responses`. An answer left unmatched because two "
        "organisations share its name can be placed the same way. Refused for an answer the sheet's EOI "
        "Response Mapping tab placed, an awarded one, and while an import runs. Only Dimagi members and "
        "platform support, for calls they review; `move_members` (also move the members who sent only "
        "those answers) is platform support only."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "org_slug": {"type": "string", "description": "The organisation the answers are with now."},
            "response_ids": {"type": "array", "items": {"type": "integer"}, "minItems": 1},
            "why": {"type": "string", "description": "How you know they are two organisations."},
            "country": {"type": "string", "description": "Where the other one is based: a name or ISO code."},
            "to_slug": {"type": "string", "description": "The other organisation, when it is on file."},
            "move_members": {"type": "boolean", "default": False},
            "dry_run": {"type": "boolean", "default": True},
        },
        "required": ["org_slug", "response_ids", "why"],
        "additionalProperties": False,
    },
    is_write=True,
)
def marketplace_org_separate(
    user,
    org_slug: str,
    response_ids: list[int],
    why: str,
    country: str = "",
    to_slug: str = "",
    move_members: bool = False,
    dry_run: bool = True,
) -> dict[str, Any]:
    from django.core.exceptions import PermissionDenied

    from connect_labs.marketplace.separate import separate

    slugs = [s for s in (org_slug, to_slug) if s]
    found = {o.slug: o for o in LabsOrg.objects.filter(slug__in=slugs).select_related("marketplace_profile")}
    missing = [s for s in slugs if s not in found]
    if missing:
        raise MCPToolError("NOT_FOUND", f"No organisation with slug {', '.join(map(repr, missing))}.")
    try:
        return separate(
            user,
            found[org_slug],
            response_ids,
            why=why,
            country=country,
            to=found.get(to_slug),
            move_members=move_members,
            dry_run=dry_run,
        )
    except PermissionDenied as e:
        raise MCPToolError("PERMISSION_DENIED", str(e)) from e
    except ValueError as e:
        raise MCPToolError("BAD_REQUEST", str(e)) from e


@register(
    name="marketplace_round_credibility_run",
    description=(
        "Score a marketplace round's follow-up applicants on Capability and Quality (1-5 each), on a round whose "
        "goals set `credible_scores`: labs' model reads each applicant's application and follow-up forms and "
        "gives every rubric part 1-5 with a reason and the applicant's own words, or no score when nothing it "
        "was asked bears on the part, and notes distinctive properties. Credible is both scores at or above their "
        "pass marks; applicants with no follow-up form are not scored. The same run as the Credible step's "
        "button. An applicant already scored on the rubric as it stands is skipped unless `replace`; one scored "
        "on an earlier rubric is scored again. `response_ids` limits it to those submissions; `limit` to the "
        "first N to score. Only those who review the round may run it. Get the requester's approval first: it "
        "makes one model call per applicant. Runs as a background job: poll `job_status`."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "slug": {"type": "string", "description": "The round's slug."},
            "response_ids": {"type": "array", "items": {"type": "integer"}},
            "replace": {"type": "boolean", "default": False},
            "limit": {"type": "integer", "minimum": 1},
        },
        "required": ["slug"],
        "additionalProperties": False,
    },
    is_write=True,
    long_running=True,
)
def marketplace_round_credibility_run(
    user, slug: str, response_ids: list | None = None, replace: bool = False, limit: int | None = None
) -> dict[str, Any]:
    from django.core.exceptions import PermissionDenied

    from connect_labs.marketplace import credibility
    from connect_labs.solicitations import access
    from connect_labs.solicitations.local_models import Solicitation

    round_ = Solicitation.objects.filter(slug=slug).first()
    if round_ is None or not access.can_read_round_responses(user, round_):
        raise MCPToolError("NOT_FOUND", f"No round {slug!r} that you can read.")
    try:
        return credibility.run(user, round_, response_ids=response_ids, replace=replace, limit=limit)
    except PermissionDenied as e:
        raise MCPToolError("PERMISSION_DENIED", str(e)) from e
    except ValueError as e:
        raise MCPToolError("BAD_REQUEST", str(e)) from e


@register(
    name="marketplace_round_credibility",
    description=(
        "Read a marketplace round's Capability and Quality scores (a round whose goals set `credible_scores`): "
        "per applicant with a follow-up form, both scores, credible yes/no and what it is short on, and with "
        "`parts` each rubric part's score, reason and the applicant's own words; plus the counts and the "
        "distinctive properties with how many of each are credible. Filters as the Credible step's: credible "
        "('yes', 'no', 'waiting'), short ('capability', 'quality'), program (a focus program key), country, q "
        "(name contains). Only those who may read the round's responses."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "slug": {"type": "string"},
            "credible": {"type": "string", "enum": ["", "yes", "no", "waiting"]},
            "short": {"type": "string", "enum": ["", "capability", "quality"]},
            "program": {"type": "string"},
            "country": {"type": "string"},
            "q": {"type": "string"},
            "parts": {"type": "boolean", "default": False, "description": "Include each part's score, why and quote."},
        },
        "required": ["slug"],
        "additionalProperties": False,
    },
)
def marketplace_round_credibility(user, slug: str, parts: bool = False, **filters) -> dict[str, Any]:
    from connect_labs.marketplace import credibility, goals, queries, screen
    from connect_labs.solicitations import access
    from connect_labs.solicitations.local_models import Solicitation

    round_ = Solicitation.objects.filter(slug=slug).first()
    if round_ is None or not access.can_read_round_responses(user, round_):
        raise MCPToolError("NOT_FOUND", f"No round {slug!r} that you can read.")
    rubric = credibility.rubric_of(round_)
    if not rubric:
        raise MCPToolError("BAD_REQUEST", "This round does not set credible_scores in its goals.")
    applicants = queries.round_applicants(round_, queries.first_service_by_org_name())
    credibility.attach(round_, applicants, rubric)
    if (round_.goals or {}).get("screen"):
        screen.attach(round_, applicants)
    for a in applicants:
        a["counts_for"] = goals.programs_counted(round_, a)
    rows = credibility.table(applicants, credibility.filters_from(filters), lambda a: a["counts_for"])
    distinctive = credibility.properties(applicants, rubric)

    def one(a):
        c = a["credibility"]
        out = {
            "response_id": a["response"].pk,
            "organization": a.get("name"),
            "org_slug": a["org"].slug if a.get("org") else None,
            "country": a.get("home_country"),
            "followups": sorted({f["label"] for f in a.get("followups") or []}),
            "counts_for": a["counts_for"],
            "scored": c["scored"],
            "credible": c["credible"],
            "short_on": c["short_on"],
            "capability": c["capability"],
            "quality": c["quality"],
            "stale": c["stale"],
            "properties": [p["label"] for p in c["properties"]],
        }
        if parts:
            out["parts"] = [{k: p[k] for k in ("score", "id", "name", "value", "why", "quote")} for p in c["parts"]]
        return out

    return {
        "slug": round_.slug,
        "credible_rule": credibility.rule(rubric),
        "summary": credibility.summary(applicants),
        "applicants": [one(a) for a in rows],
        "distinctive": {
            "scored": distinctive["scored"],
            "base_rate": distinctive["base_rate"],
            "properties": [
                {
                    "label": g["label"],
                    "found": g["found"],
                    "count": g["count"],
                    "credible": g["credible"],
                    "rate": g["rate"],
                }
                for g in distinctive["rows"]
            ],
        },
    }
