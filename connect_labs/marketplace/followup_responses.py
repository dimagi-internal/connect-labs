"""Answers to a round's follow-up forms, sent only to those who already applied.

A follow-up adds to what an applicant told us. It is never a submission: no
total, organisation count, country count or goal counts it as an applicant, and
a follow-up that matches nobody is listed as not linked rather than dropped.

Where the forms are is the round's `followup_forms`, a list of:

    key               a short name of the form's own ("chc", "locations")
    label             what the page calls it ("CHC"); the key if not given
    spreadsheet_id    the Google Sheet its responses land in
    tab               the tab of that sheet
    program           the program the form is about ("CHC"), shown beside it
    program_question  instead of `program`: the header of the column that says
                      which program a row is about, when one form serves them all
    area_questions    the ids of its questions that say where they would work and
                      what need or data guided that; their answers are read with
                      the applicant's own answer to "how did you choose your areas"
                      (`area_choice`, `goals`)
    links             a person's decisions on rows nothing could link for certain (a
                      misspelt name, another email): {organisation name as written on
                      the follow-up: "<form slug>:<row>" of the application it belongs
                      to}. They outrank the matching below. `set_link` adds or removes
                      one; a list of forms that leaves them out keeps them
    questions         [{id, text}] as last read, written by the import

The daily directory import (`importer._import_rounds`) reads every round's forms
after the round's own submissions, so a follow-up links to the submission it
belongs to: by a person's decision (`links`), then by the email the applicant's
own submission was sent from, then by any other email it gave, then by a directory
contact of the applicant's organisation, then by organisation name. It links to
the applicant's LATEST submission, the one the round page shows, so the page and
the goals read the same follow-ups. Reviews read them too: the AI review's prompt
and `marketplace_round_responses` carry them beside the application (`answers_for`).
"""

from __future__ import annotations

import re

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models.fields.json import KeyTextTransform
from django.utils.text import slugify

from connect_labs.marketplace import responses as sheet_responses
from connect_labs.marketplace.matching import normalise

FORM_KEYS = {
    "key",
    "label",
    "spreadsheet_id",
    "tab",
    "program",
    "program_question",
    "area_questions",
    "links",
    "questions",
}
_LINK_TARGET = re.compile(r"^[^:\s]*:\d+$")
_KEY = re.compile(r"^[a-z0-9][a-z0-9_-]{0,59}$")
# Any column that asks for an email: the column detector wants a header that
# starts with it, and these forms ask for a "Primary contact email".
_EMAIL_HEADER = re.compile(r"e-?mail|courriel", re.I)


def normalise_forms(raw, previous: list[dict] | None = None) -> list[dict]:
    """The round's follow-up forms as stored. Refuses what could never be read.

    A form keeps the questions an earlier import read for it, so changing a
    label does not blank the page until the next import. It keeps its `links`
    too when they are left out, since they are people's decisions; {} clears them.
    """
    if raw in (None, ""):
        return []
    if not isinstance(raw, list):
        raise ValidationError("followup_forms must be a list of forms.")
    read_before = {f.get("key"): f.get("questions") or [] for f in previous or []}
    linked_before = {f.get("key"): f.get("links") for f in previous or []}
    out, seen = [], set()
    for item in raw:
        if not isinstance(item, dict):
            raise ValidationError("Each follow-up form must be an object.")
        unknown = sorted(set(item) - FORM_KEYS)
        if unknown:
            raise ValidationError(f"Unknown follow-up form keys: {', '.join(unknown)}")
        key = str(item.get("key") or "").strip().lower()
        if not _KEY.match(key):
            raise ValidationError(f"Follow-up form key {key!r}: use lower-case letters, digits, - and _.")
        if key in seen:
            raise ValidationError(f"Follow-up form key {key!r} is given twice.")
        seen.add(key)
        sid, tab = str(item.get("spreadsheet_id") or "").strip(), str(item.get("tab") or "").strip()
        if not sid or not tab:
            raise ValidationError(f"Follow-up form {key!r} needs a spreadsheet_id and a tab.")
        area = item.get("area_questions") or []
        if not isinstance(area, list):
            raise ValidationError(f"Follow-up form {key!r}: area_questions must be a list of question ids.")
        form = {
            "key": key,
            "label": str(item.get("label") or key.upper()).strip(),
            "spreadsheet_id": sid,
            "tab": tab,
            "questions": read_before.get(key, []),
        }
        for name in ("program", "program_question"):
            value = str(item.get(name) or "").strip()
            if value:
                form[name] = value
        if area:
            form["area_questions"] = [str(q).strip() for q in area if str(q).strip()]
        links = _normalise_links(key, item["links"] if "links" in item else linked_before.get(key))
        if links:
            form["links"] = links
        out.append(form)
    return out


def _normalise_links(key: str, raw) -> dict[str, str]:
    if raw in (None, ""):
        return {}
    if not isinstance(raw, dict):
        raise ValidationError(f"Follow-up form {key!r}: links must be an object.")
    out: dict[str, str] = {}
    seen: set[str] = set()
    for name, target in raw.items():
        name, target = str(name).strip(), str(target or "").strip()
        folded = normalise(name)
        if not folded:
            raise ValidationError(f"Follow-up form {key!r}: a link needs the organisation name on the follow-up.")
        if folded in seen:
            raise ValidationError(f"Follow-up form {key!r}: {name!r} is linked twice.")
        if not _LINK_TARGET.match(target):
            raise ValidationError(
                f"Follow-up form {key!r}: link {name!r} to an application as '<form slug>:<row>', not {target!r}."
            )
        seen.add(folded)
        out[name] = target
    return out


def _emails(text: str) -> list[str]:
    return [m.group(0).lower() for m in sheet_responses._EMAIL.finditer(text or "")]


class _Applicants:
    """The round's submissions, indexed the ways a follow-up can name them."""

    def __init__(self, round_):
        from connect_labs.marketplace.models import OrgContact

        # Matching reads names, emails and rows, never the answers whole: by far the largest column.
        # Every answer to an email question is read, as a follow-up's are: a form asks for the
        # account's address and the contact person's, and a follow-up may give either.
        asked = [q["id"] for q in round_.questions or [] if _EMAIL_HEADER.search(q.get("text") or "")]
        given = {f"_email_{i}": KeyTextTransform(qid, "responses") for i, qid in enumerate(asked)}
        rows = list(
            round_.responses.select_related("llo_entity")
            .defer("responses")
            .annotate(**given)
            .order_by("-submission_date", "source_row")
        )
        # The round page's ordering: an organisation's first row here is the one it shows.
        self.lead: dict = {}
        for r in rows:
            if r.llo_entity_id and r.llo_entity_id not in self.lead:
                self.lead[r.llo_entity_id] = r
        self.by_row = {f"{r.source_form}:{r.source_row}": self.representative(r) for r in rows}
        self.by_email: dict = {}
        self.by_other_email: dict = {}
        self.by_name: dict = {}
        for r in rows:
            rep = self.representative(r)
            for email in _emails(r.submitted_by_email):
                self._put(self.by_email, email, rep)
            for email in {e for name in given for e in _emails(getattr(r, name))}:
                self._put(self.by_other_email, email, rep)
            for name in (r.org_name, r.llo_entity.name if r.llo_entity_id else ""):
                key = normalise(name or "")
                if key:
                    self._put(self.by_name, key, rep)
        self.contacts = {
            c.email.lower(): c.org_id
            for c in OrgContact.objects.filter(org_id__in=list(self.lead)).only("email", "org_id")
            if c.email
        }

    @staticmethod
    def _put(index: dict, key: str, response) -> None:
        # A key that names two different applicants names neither.
        if key in index and index[key] is not response:
            index[key] = None
        else:
            index[key] = response

    def representative(self, response):
        return self.lead.get(response.llo_entity_id, response) if response.llo_entity_id else response

    def match(self, org_name: str, emails: list[str], links: dict[str, str] | None = None):
        """(response, state, basis); response is None when nothing matched.

        `links` is a person's decisions: normalised name -> "<form slug>:<row>".
        """
        from connect_labs.solicitations.local_models import SolicitationFollowup as F

        decided = self.by_row.get((links or {}).get(normalise(org_name or ""), ""))
        if decided is not None:
            return decided, F.MATCH_ORG, "a person, as the same organisation"
        for email in emails:
            if self.by_email.get(email):
                return self.by_email[email], F.MATCH_EMAIL, "the same email as their application"
        for email in emails:
            if self.by_other_email.get(email):
                return self.by_other_email[email], F.MATCH_EMAIL, "an email given in their application"
        for email in emails:
            org_id = self.contacts.get(email)
            if org_id in self.lead:
                return self.lead[org_id], F.MATCH_EMAIL, "a directory contact of their organisation"
        key = normalise(org_name or "")
        if key and self.by_name.get(key):
            return self.by_name[key], F.MATCH_ORG, "the same organisation name as their application"
        return None, F.MATCH_UNMATCHED, ""


def _question_id(questions, header: str) -> str:
    wanted = header.strip().lower()
    for q in questions:
        if q.text.strip().lower() == wanted:
            return q.id
    for q in questions:
        if q.text.strip().lower().startswith(wanted):
            return q.id
    return ""


def ingest(round_, rows_by_key: dict[str, list[list[str]]]) -> dict:
    """Upsert the follow-ups of the forms that were read; a form not read is left alone.

    Rows gone from a form that was read are removed, and so is every follow-up
    of a form the round no longer names.

    The sheets were read from `round_` as it was loaded, which may be minutes
    old: the round's forms are read again under a lock, and only those still
    named, at the same sheet and tab, are applied. An owner's change made while
    the sheets were read is kept, and a form it changed is read at the next import.
    """
    from connect_labs.solicitations.local_models import SolicitationFollowup

    read_from = {f["key"]: _source(f) for f in round_.followup_forms or []}
    applicants = _Applicants(round_)
    stats = {"followups": 0, "linked": 0, "not_linked": 0, "problems": []}
    with transaction.atomic():
        current = type(round_).objects.select_for_update().only("pk", "followup_forms").get(pk=round_.pk)
        forms = {f["key"]: f for f in current.followup_forms or []}
        for key, rows in rows_by_key.items():
            form = forms.get(key)
            if form is None:
                continue
            if _source(form) != read_from.get(key):
                stats["problems"].append(f"{key}: changed during the import; it is read at the next one")
                continue
            questions, submissions = sheet_responses.parse_submissions(rows)
            form["questions"] = [{"id": q.id, "text": q.text} for q in questions]
            program_qid = _question_id(questions, form["program_question"]) if form.get("program_question") else ""
            if form.get("program_question") and not program_qid:
                stats["problems"].append(f"{key}: no column {form['program_question']!r}")
            missing = sorted(set(form.get("area_questions", [])) - {q.id for q in questions})
            if missing:
                stats["problems"].append(f"{key}: area_questions not on the form: {', '.join(missing)}")
            links = {normalise(name): target for name, target in (form.get("links") or {}).items()}
            for name, target in (form.get("links") or {}).items():
                if target not in applicants.by_row:
                    stats["problems"].append(f"{key}: {name!r} is linked to {target}, which is not an application")
            email_qids = [q.id for q in questions if _EMAIL_HEADER.search(q.text)]
            kept = []
            for sub in submissions:
                emails = list(dict.fromkeys(sub.emails + [e for q in email_qids for e in _emails(sub.answers.get(q))]))
                response, state, basis = applicants.match(sub.org_name, emails, links)
                program = sub.answers.get(program_qid, "") if program_qid else form.get("program", "")
                SolicitationFollowup.objects.update_or_create(
                    solicitation=round_,
                    form_key=key,
                    source_row=sub.source_row,
                    defaults={
                        "response": response,
                        "program": (program or "")[:200],
                        "submitted_at": sub.submitted_at,
                        "org_name": (sub.org_name or "")[:300],
                        "email": ", ".join(emails)[:500],
                        "answers": sub.answers,
                        "match_state": state,
                        "match_basis": basis,
                    },
                )
                kept.append(sub.source_row)
                stats["followups"] += 1
                stats["linked" if response else "not_linked"] += 1
            SolicitationFollowup.objects.filter(solicitation=round_, form_key=key).exclude(
                source_row__in=kept
            ).delete()
        SolicitationFollowup.objects.filter(solicitation=round_).exclude(form_key__in=list(forms)).delete()
        current.followup_forms = list(forms.values())
        current.save(update_fields=["followup_forms"])
        round_.followup_forms = current.followup_forms
    return stats


def relink(round_, response_ids) -> dict:
    """Match again the follow-ups held by these submissions, after their organisations changed.

    They hang on an organisation's latest submission, so two organisations told
    apart may each hold the other's. Uses the import's own matching, so the next
    import agrees. Returns {"moved", "not_linked"}.
    """
    return _match_again(round_, round_.followups.filter(response_id__in=response_ids).defer("answers"))


def set_link(round_, form_key: str, org_name: str, response_id: int | None) -> list:
    """Record a person's decision on one form's follow-ups from `org_name`, and apply it now.

    `response_id` is the application they belong to; None takes the decision
    back, so they are matched as if nobody had decided. Every other decision
    is left as it is. Returns the follow-ups it covers: more than one when
    the same name answered the form more than once.
    """
    wanted = normalise(org_name or "")
    with transaction.atomic():
        current = type(round_).objects.select_for_update().only("pk", "followup_forms").get(pk=round_.pk)
        forms = current.followup_forms or []
        form = next((f for f in forms if f["key"] == form_key), None)
        if form is None:
            raise ValidationError(
                f"No form {form_key!r} on this round; it has: {', '.join(f['key'] for f in forms) or 'none'}."
            )
        rows = [
            f
            for f in round_.followups.filter(form_key=form_key).defer("answers")
            if wanted and normalise(f.org_name) == wanted
        ]
        if not rows:
            raise ValidationError(f"No follow-up on form {form_key!r} is from {org_name!r}.")
        links = {name: target for name, target in (form.get("links") or {}).items() if normalise(name) != wanted}
        if response_id is not None:
            application = round_.responses.defer("responses").filter(pk=response_id).first()
            if application is None:
                raise ValidationError(f"Application {response_id} is not one of this round's.")
            links[rows[0].org_name.strip()] = f"{application.source_form}:{application.source_row}"
        form["links"] = _normalise_links(form_key, links)
        current.save(update_fields=["followup_forms"])
        round_.followup_forms = current.followup_forms
        _match_again(round_, rows)
    return rows


def _match_again(round_, followups) -> dict:
    links = {
        key: {normalise(name): target for name, target in (form.get("links") or {}).items()}
        for key, form in _forms(round_).items()
    }
    applicants = _Applicants(round_)
    stats = {"moved": 0, "not_linked": 0}
    for f in followups:
        response, state, basis = applicants.match(f.org_name, _emails(f.email), links.get(f.form_key))
        same = (response and response.pk) == f.response_id
        if same and basis == f.match_basis:
            continue
        f.response, f.match_state, f.match_basis = response, state, basis
        f.save(update_fields=["response", "match_state", "match_basis"])
        if not same:
            stats["moved" if response else "not_linked"] += 1
    return stats


def _source(form: dict) -> tuple:
    return (form.get("spreadsheet_id"), form.get("tab"))


# --- reading ---------------------------------------------------------------


def _forms(round_) -> dict:
    return {f["key"]: f for f in round_.followup_forms or []}


def _label(followup, forms: dict) -> str:
    form = forms.get(followup.form_key, {})
    return followup.program or form.get("label") or followup.form_key


def _filter_key(label: str) -> str:
    """What the page's filter calls a follow-up it received: its label, as a link can carry it."""
    return slugify(label) or "form"


def attach(round_, applicants: list[dict]) -> None:
    """Give each applicant `followups`: [{label, key, date}], from any of its organisation's submissions."""
    forms = _forms(round_)
    by_response: dict = {}
    by_org: dict = {}
    # Only the form, the date and whose it is: neither row's answers.
    linked = round_.followups.exclude(response=None).select_related("response")
    for f in linked.defer("answers", "response__responses"):
        label = _label(f, forms)
        item = {"label": label, "key": _filter_key(label), "date": f.submitted_at}
        by_response.setdefault(f.response_id, []).append(item)
        if f.response.llo_entity_id:
            by_org.setdefault(f.response.llo_entity_id, []).append(item)
    for a in applicants:
        org = a.get("org")
        a["followups"] = by_org.get(org.pk, []) if org else by_response.get(a["response"].pk, [])


def form_counts(applicants: list[dict]) -> list[dict]:
    """[{key, label, count}]: how many applicants answered each follow-up, most answered first.

    An applicant that answered one form twice counts once under it; one that answered two is under both.
    """
    labels: dict[str, str] = {}
    counts: dict[str, int] = {}
    for a in applicants:
        for key in {f["key"] for f in a.get("followups") or []}:
            counts[key] = counts.get(key, 0) + 1
        for f in a.get("followups") or []:
            labels.setdefault(f["key"], f["label"])
    return [
        {"key": key, "label": labels[key], "count": counts[key]}
        for key in sorted(counts, key=lambda k: (-counts[k], labels[k].lower()))
    ]


def filter_rows(applicants: list[dict], form: str = "") -> list[dict]:
    """The applicants that answered this follow-up ("none": that answered none). Any other value filters nothing."""
    if form == "none":
        return [a for a in applicants if not a.get("followups")]
    if form and form in {c["key"] for c in form_counts(applicants)}:
        return [a for a in applicants if any(f["key"] == form for f in a.get("followups") or [])]
    return applicants


def by_applicant(round_, applicants: list[dict]) -> list[tuple[dict, list]]:
    """Each applicant with its follow-ups, newest first, from any of its organisation's submissions.

    Only from forms the round still names: a removed form's rows stay until the next import.
    """
    by_response: dict = {}
    by_org: dict = {}
    named = round_.followups.filter(form_key__in=list(_forms(round_)))
    for f in named.exclude(response=None).select_related("response").defer("response__responses"):
        if f.response.llo_entity_id:
            by_org.setdefault(f.response.llo_entity_id, []).append(f)
        else:
            by_response.setdefault(f.response_id, []).append(f)
    out = []
    for a in applicants:
        org = a.get("org")
        rows = by_org.get(org.pk, []) if org else by_response.get(a["response"].pk, [])
        # One with no date is taken as the oldest.
        dated = [f for f in rows if f.submitted_at]
        out.append(
            (a, sorted(dated, key=lambda f: f.submitted_at, reverse=True) + [f for f in rows if not f.submitted_at])
        )
    return out


def not_linked(round_) -> list[dict]:
    """The follow-ups that matched no applicant, for a person to look at."""
    forms = _forms(round_)
    return [
        {"org_name": f.org_name or "(organization name not given)", "label": _label(f, forms), "date": f.submitted_at}
        for f in round_.followups.filter(response=None).defer("answers")
    ]


def blocks_for(response) -> list[dict]:
    """The follow-ups of the response's applicant, as answer blocks for its page.

    An applicant's follow-ups may hang off another of its submissions to the
    round, so this reads the organisation's, not only this row's. Contact
    details and the timestamp column are left out: the date is shown instead.
    """
    from connect_labs.solicitations.answers import answer_blocks
    from connect_labs.solicitations.local_models import SolicitationFollowup

    round_ = response.solicitation
    if not round_.followup_forms:
        return []
    if response.llo_entity_id:
        rows = SolicitationFollowup.objects.filter(solicitation=round_, response__llo_entity_id=response.llo_entity_id)
    else:
        rows = SolicitationFollowup.objects.filter(response=response)
    forms = _forms(round_)
    out = []
    for f in rows:
        questions = forms.get(f.form_key, {}).get("questions") or []
        personal = sheet_responses.personal_question_ids(questions)
        shown = [q for q in questions[1:] if q["id"] not in personal]
        out.append(
            {
                "label": _label(f, forms),
                "date": f.submitted_at,
                "basis": f.match_basis,
                "blocks": answer_blocks(shown, f.answers, answered_only=True),
            }
        )
    return out


def readable_questions(round_, include_contacts: bool = False) -> dict[str, list[dict]]:
    """{form key: its questions}, without the timestamp, and without contact details unless asked for."""
    out = {}
    for key, form in _forms(round_).items():
        questions = form.get("questions") or []
        personal = set() if include_contacts else sheet_responses.personal_question_ids(questions)
        out[key] = [q for q in questions[1:] if q["id"] not in personal]
    return out


def _asked_for(round_, shown: dict[str, list[dict]], question_ids) -> dict[str, list[dict]]:
    """Of the ``shown`` questions, those that ``question_ids`` ask for.

    An id names the question on whichever form asks it. The round's questions about areas
    (`area_choice_questions`) bring the follow-up questions the round says add to them (`area_questions`).
    """
    wanted = set(question_ids)
    about_areas = wanted & set((round_.goals or {}).get("area_choice_questions") or [])
    out = {}
    for key, form in _forms(round_).items():
        ids = wanted | set(form.get("area_questions") or []) if about_areas else wanted
        if questions := [q for q in shown[key] if q["id"] in ids]:
            out[key] = questions
    return out


def answers_for(round_, responses, include_contacts: bool = False, question_ids=None) -> dict[int, list[dict]]:
    """{response pk: [{form, program, submitted_at, answers: [{question, answer}]}]}, for whoever reviews.

    Every submission of an organisation carries its follow-ups, as its page does.
    Only answered questions, and no contact details unless asked for. With ``question_ids``, only
    those questions' answers (`_asked_for`), and no follow-up that holds none of them.
    """
    from connect_labs.solicitations.answers import answer_text
    from connect_labs.solicitations.local_models import SolicitationFollowup

    forms = _forms(round_)
    if not forms:
        return {}
    by_response: dict = {}
    by_org: dict = {}
    shown = readable_questions(round_, include_contacts)
    if question_ids is not None:
        shown = _asked_for(round_, shown, question_ids)
        if not shown:
            return {}
    rows = SolicitationFollowup.objects.filter(solicitation=round_).exclude(response=None).select_related("response")
    for f in rows:
        answers = [
            {"question": q["text"], "answer": text}
            for q in shown.get(f.form_key, [])
            if (text := answer_text(f.answers.get(q["id"])).strip())
        ]
        if question_ids is not None and not answers:
            continue
        item = {
            "form": f.form_key,
            "program": _label(f, forms),
            "submitted_at": f.submitted_at.isoformat() if f.submitted_at else None,
            "answers": answers,
        }
        if f.response.llo_entity_id:
            by_org.setdefault(f.response.llo_entity_id, []).append(item)
        else:
            by_response.setdefault(f.response_id, []).append(item)
    out = {}
    for r in responses:
        found = by_org.get(r.llo_entity_id) if r.llo_entity_id else by_response.get(r.pk)
        if found:
            out[r.pk] = found
    return out


def area_extras(round_) -> dict:
    """{response pk: [(label, text)]}: follow-up answers about where and why, per applicant.

    Keyed to the applicant's latest submission (the one the round page and the
    goals read), whichever of its submissions a follow-up was linked to.
    """
    from connect_labs.solicitations.answers import answer_text

    forms = _forms(round_)
    asking = {k: f["area_questions"] for k, f in forms.items() if f.get("area_questions")}
    if not asking:
        return {}
    applicants = _Applicants(round_)
    out: dict = {}
    rows = round_.followups.exclude(response=None).filter(form_key__in=list(asking)).select_related("response")
    for f in rows.defer("response__responses").order_by("submitted_at", "form_key", "source_row"):
        texts = [answer_text(f.answers.get(q)).strip() for q in asking[f.form_key]]
        text = "\n".join(t for t in texts if t)
        if text:
            rep = applicants.representative(f.response)
            out.setdefault(rep.pk, []).append((f"Follow-up, {_label(f, forms)}", text))
    return out
