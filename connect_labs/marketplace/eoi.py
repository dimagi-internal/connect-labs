"""Importing EOI/RFP rounds and their submissions.

A round's responses live in a separate spreadsheet that has to be shared with
the labs service account explicitly, per file. That is deliberate — access is a
decision, not a consequence of where a file sits — and it means a new round is
unreadable by default.

The failure mode that matters is therefore **an import that succeeds while
skipping a sheet it could not open**: the round then shows zero applicants and
looks merely unpopular. So an unreadable sheet is recorded as such on the round,
the directory renders "not ingested" rather than "no applicants", and nothing
pretends a silent zero is a finding.
"""

from __future__ import annotations

from django.db import transaction
from django.utils import timezone

from connect_labs.marketplace import intake
from connect_labs.marketplace import responses as response_reader
from connect_labs.marketplace.matching import match_submission, names_agree, normalise
from connect_labs.solicitations.answers import typed_answers
from connect_labs.solicitations.local_models import (
    ACCESS_DENIED,
    ACCESS_MISSING,
    ACCESS_OK,
    ACCESS_UNKNOWN,
    Solicitation,
    SolicitationResponse,
)

DATE_FIELDS = ("published_on", "application_deadline", "decision_on", "expected_start_date", "expected_end_date")


def _date(raw):
    """A directory date cell, or None. The tab holds "Rolling", "Ongoing",
    "ASAP" and "Open ended" as often as it holds a date."""
    from connect_labs.marketplace.responses import parse_timestamp

    value = (raw or "").strip()
    if not value:
        return None
    for fmt in ("%d %B %Y", "%B %d %Y", "%d %b %Y", "%Y-%m-%d"):
        try:
            import datetime as dt

            return dt.datetime.strptime(value.replace(",", ""), fmt).date()
        except ValueError:
            continue
    stamp = parse_timestamp(value)
    return stamp.date() if stamp else None


def upsert_rounds(rounds) -> dict:
    """Create or update a Solicitation per round row. Never deletes.

    Every round is owned by Dimagi.

    A row whose slug already belongs to a call that is not a directory round
    (made or imported for an owner) is skipped and listed in
    `stats["collisions"]`: the slug is unique across both, and the import must
    neither stop on it nor touch that call.
    """
    from connect_labs.supply_chain.runner import dimagi_org

    stats = {"rounds": 0, "collisions": []}
    # Dimagi ran every round in the directory (product owner, 2026-10-15), so it
    # owns them: that is what lets its members read the responses.
    owner = dimagi_org()
    taken = set(Solicitation.objects.calls().filter(slug__in=[r.slug for r in rounds]).values_list("slug", flat=True))
    existing_forms = dict(
        Solicitation.objects.directory_rounds().filter(slug__in=[r.slug for r in rounds]).values_list("slug", "forms")
    )
    stats["folded"], stats["fold_refused"] = [], []
    for row in rounds:
        if row.slug in taken:
            stats["collisions"].append(row.slug)
            continue
        defaults = {
            "title": row.title,
            "solicitation_type": row.solicitation_type,
            "status": row.status,
            "target_countries": row.target_countries,
            "announcement_url": row.announcement_url[:1000],
            "form_url": row.form_url[:1000],
            "response_spreadsheet_id": row.response_spreadsheet_id,
            "response_tab": row.response_tab,
            "column_map": row.column_map,
            "forms": _forms_json(row, existing_forms.get(row.slug)),
            "notes": row.notes,
            "delivery_type": row.delivery_type,
            "owner_org": owner,
        }
        for name in DATE_FIELDS:
            defaults[name] = _date(getattr(row, name))
        round_, _ = Solicitation.objects.directory_rounds().update_or_create(slug=row.slug, defaults=defaults)
        stats["rounds"] += 1
        _fold_forms_imported_as_rounds(round_, row, stats)
    return stats


def _forms_json(row, previous) -> list[dict]:
    """The round's forms as stored, keeping each one's last verified access
    state and what its last read found — those are labs' findings, not the
    sheet's, and a re-import of the sheet must not wipe them. A form that now
    points at another sheet or tab has not been read yet."""
    before = {f.get("key"): f for f in (previous or [])}
    source = ("response_spreadsheet_id", "response_tab")
    forms = getattr(row, "forms", None) or []
    out = []
    for form in forms:
        data = form.as_json()
        old = before.get(form.key) or {}
        data["sa_access_state"] = old.get("sa_access_state") or ACCESS_UNKNOWN
        if old.get("intake") and all(old.get(k) == data.get(k) for k in source):
            data["intake"] = old["intake"]
        out.append(data)
    return out


def _fold_forms_imported_as_rounds(round_, row, stats) -> None:
    """A form that was imported as a round of its own before it was grouped.

    Grouping two rows under one Round is the sheet saying they are one call,
    so the earlier one-form round has to stop being listed as a call of its
    own. Its submissions move across, keyed by its slug, which is also the key
    its human verdicts on the EOI Response Mapping tab already use. A round
    that carries reviewing work of its own — criteria, a summary, scored
    versions — is not merged by a machine; it is reported and left alone.
    """
    for form in getattr(row, "forms", None) or []:
        if form.key == round_.slug:
            continue
        old = Solicitation.objects.directory_rounds().filter(slug=form.key).first()
        if old is None:
            continue
        if old.evaluation_criteria or old.summary_url or old.rubric_versions.exists():
            stats["fold_refused"].append(form.key)
            continue
        with transaction.atomic():
            old.responses.filter(source_row__isnull=False).update(solicitation=round_, source_form=form.key)
            if old.responses.exists():
                stats["fold_refused"].append(form.key)
                transaction.set_rollback(True)
                continue
            old.delete()
        stats["folded"].append(form.key)


ACCESS_LABELS = {
    ACCESS_OK: "OK — readable",
    ACCESS_DENIED: "NO ACCESS — share the response sheet with the labs service account",
    ACCESS_MISSING: "NO SHEET — add a Response Sheet Link",
}


def check_access(read_tab, *, write_back_to=None, spreadsheet_id=None, only=None) -> list[dict]:
    """Attempt a real read of every round's response sheet, and record the result.

    Verification, not a claim. The column this writes back to the sheet is only
    worth having if it reports what was actually true at the moment it was
    checked, which means the thing that checks it has to be the thing that
    writes it — a hand-maintained "yes, access granted" box goes stale the
    moment a sheet is moved or re-owned, and fails in the worst direction.

    Labs writes exactly two cells per round and nothing else in the workbook.

    ``only`` limits the check to those round slugs (an import of the open rounds does
    not need to re-read twenty closed ones); None checks every round.
    """
    results = []
    for round_ in Solicitation.objects.directory_rounds():
        if only is not None and round_.slug not in only:
            continue
        forms = [dict(f) for f in round_.directory_forms]
        for form in forms:
            sheet = form.get("response_spreadsheet_id")
            if not sheet:
                state, detail = ACCESS_MISSING, "no response sheet recorded"
            else:
                try:
                    read_tab(sheet, form.get("response_tab") or "Form Responses 1")
                    state, detail = ACCESS_OK, "readable"
                except Exception as exc:  # noqa: BLE001 — the message is the useful part
                    state, detail = ACCESS_DENIED, str(exc)[:200]
            form["sa_access_state"] = state
            results.append(
                {"slug": round_.slug, "form": form["key"], "state": state, "detail": detail, "source_row": None}
            )
        # The round's own state is its worst form's: one unreadable form is
        # still something a person has to do, even while the others ingest.
        states = {f["sa_access_state"] for f in forms}
        round_.sa_access_state = next((s for s in (ACCESS_MISSING, ACCESS_DENIED) if s in states), ACCESS_OK)
        round_.sa_access_checked_at = timezone.now()
        fields = ["sa_access_state", "sa_access_checked_at"]
        if round_.forms:
            round_.forms = forms
            fields.append("forms")
        round_.save(update_fields=fields)

    if write_back_to and spreadsheet_id:
        _write_access_columns(results, write_back_to, spreadsheet_id)
    return results


def next_step_for(round_, form: dict | None = None) -> str:
    """The one action outstanding on this round, as a person would say it.

    A status column tells you what is true; it does not tell you what to do
    about it, and the two are not the same sentence. Somebody reading this tab
    should be able to work down it without cross-referencing three other
    columns to work out whose turn it is.

    Derived, never typed: a hand-written to-do goes stale the moment the thing
    it describes is done, and then reads as work outstanding forever.
    """
    state = form.get("sa_access_state") if form else round_.sa_access_state
    if state == ACCESS_MISSING:
        return "YOU: add the Response Sheet Link — the form has no responses sheet recorded"
    if state == ACCESS_DENIED:
        return f"YOU: share the response sheet with {_SA_EMAIL} (Viewer is enough)"
    if not round_.delivery_type:
        return "YOU: set the Connect Programme — see the EOI/RFP tab notes for the allowed values"
    if not round_.last_ingested_at:
        return "LABS: readable and tagged — will ingest on the next run"
    return ""


# The identity that has to be able to read each response sheet. Named here
# rather than in the message so it cannot drift between the two places the
# sheet and the docs say it.
_SA_EMAIL = "connect-labs-sa@connect-labs.iam.gserviceaccount.com"


def _write_access_columns(results, rounds, spreadsheet_id) -> None:
    """Put the verified state in the three columns labs owns on the rounds tab.

    Keyed on the row each round was parsed from, so a reordered sheet cannot
    write a verdict against the wrong round, and on the column each owned
    header was found in, so an inserted or moved column cannot either. A round
    whose row is unknown, or a header that is absent, is skipped rather than
    guessed at -- every other column on that tab belongs to people.
    """
    from connect_labs.marketplace import directory

    # Each form is its own row on the tab, so each gets its own verdict.
    by_form = {}
    for r in rounds:
        for form in getattr(r, "forms", None) or []:
            if form.source_row:
                by_form[(r.slug, form.key)] = form
        if not getattr(r, "forms", None) and r.source_row:
            by_form[(r.slug, r.slug)] = r
    stamp = timezone.now().strftime("%Y-%m-%d %H:%M UTC")
    saved = {r.slug: r for r in Solicitation.objects.directory_rounds()}
    updates = []
    for result in results:
        parsed = by_form.get((result["slug"], result.get("form", result["slug"])))
        if parsed is None:
            continue
        row, owned = parsed.source_row, parsed.owned_columns
        values = {
            directory.LABS_ACCESS: ACCESS_LABELS.get(result["state"], result["state"]),
            directory.LABS_ACCESS_CHECKED: stamp,
        }
        round_ = saved.get(result["slug"])
        if round_ is not None:
            values[directory.NEXT_STEP] = next_step_for(round_, {"sa_access_state": result["state"]})
        for header, value in values.items():
            letter = owned.get(header)
            if letter:
                updates.append((f"'{directory.ROUNDS_TAB}'!{letter}{row}", [[value]]))
    directory.update_cells(spreadsheet_id, updates)


# An answer this long, or on more than one line, is written prose: the round's
# read-only form shows that question as a small text area, not a one-line box.
LONG_ANSWER_CHARS = 80


def _long_answer_ids(submissions) -> set[str]:
    """The questions any submission answered at length."""
    long_ids = set()
    for sub in submissions:
        for qid, answer in (sub.answers or {}).items():
            text = str(answer or "")
            if len(text) > LONG_ANSWER_CHARS or "\n" in text.strip():
                long_ids.add(qid)
    return long_ids


def apply_form_structure(round_: Solicitation, fetch=None, accepting: dict | None = None) -> dict:
    """Give the round's questions their Google Forms' structure (`form_structure`).

    Each form is read from its public link. Returns ``{form key: questions
    matched}``, or the reason a form could not be read, so the import can say
    which rounds still show text boxes and why. ``accepting`` is filled with
    ``{form key: whether it takes answers}`` for the forms that said. Does not save.
    """
    from connect_labs.marketplace import form_structure

    fetch = fetch or form_structure.fetch
    multi = len(round_.directory_forms) > 1
    result = {}
    accepting = {} if accepting is None else accepting
    for entry in round_.directory_forms:
        try:
            form = fetch(entry.get("form_url", ""))
        except Exception as exc:  # noqa: BLE001 -- one unreadable form must not stop the import
            if isinstance(exc, form_structure.FormClosed):
                accepting[entry["key"]] = False
            result[entry["key"]] = f"form not read: {exc}"
            continue
        accepting[entry["key"]] = True
        result[entry["key"]] = form_structure.annotate(round_.questions or [], form, entry["key"] if multi else None)
    return result


def _keeps_its_organisation(stored, sub, state: str) -> bool:
    """Whether this answer stays with the organisation it already has, whatever it matched now.

    * A person told its organisation apart from one of the same name
      (`marketplace.separate`). Only a verdict on the sheet outranks that.
    * It gives its organisation's exact name, and that name stopped matching
      because another organisation was filed under it since. A name that is
      ambiguous today does not undo what was certain before.

    Neither holds when the row now carries another applicant's name: a sheet
    row that was sorted or deleted is somebody else's answer.
    """
    if stored is None or stored.llo_entity is None:
        return False
    if stored.match_state == SolicitationResponse.MATCH_SEPARATED:
        verdicts = (SolicitationResponse.MATCH_HUMAN, SolicitationResponse.MATCH_NOT_LLO)
        return state not in verdicts and names_agree(sub.org_name, stored.org_name)
    return (
        state == SolicitationResponse.MATCH_UNMATCHED
        and stored.match_state == SolicitationResponse.MATCH_NAME
        and sub.org_name.strip().lower() == stored.llo_entity.name.strip().lower()
    )


def ingest_round(round_: Solicitation, rows, human_verdicts=None, read_form=None, tabs=None) -> dict:
    """Store one round's submissions, matched to organisations where certain.

    ``rows`` is a response sheet, or ``{form key: response sheet}`` for a round
    that runs several forms; a bare sheet is the round's first form.
    Each form's public page gives the questions their choices, grids and
    sections (`apply_form_structure`; ``read_form`` replaces the page fetch).
    ``tabs`` is ``{form key: its spreadsheet's tab names}``, for `intake`.
    """
    from connect_labs.labs.models import LabsOrg
    from connect_labs.marketplace.models import OrgContact

    forms = {f["key"]: f for f in round_.directory_forms}
    sheets = rows if isinstance(rows, dict) else {next(iter(forms)): rows}
    questions, submissions = [], []
    # Which forms asked each question, so a round with an English and a French
    # form can show one form's questions at a time (`past_calls.form_questions`).
    asked_on: dict[str, list[str]] = {}
    for key, sheet_rows in sheets.items():
        form = forms.get(key, {})
        form_questions, form_submissions = response_reader.parse_submissions(
            sheet_rows, form.get("column_map") or None
        )
        for q in form_questions:
            if q.id not in asked_on:
                asked_on[q.id] = []
                questions.append(q)
            asked_on[q.id].append(key)
        for sub in form_submissions:
            sub.form_key = key
            sub.spreadsheet_id = form.get("response_spreadsheet_id", "")
        submissions.extend(form_submissions)

    by_email = {c.email.lower(): c.org for c in OrgContact.objects.select_related("org")}
    by_name = {}
    for org in LabsOrg.objects.real():
        key = normalise(org.name)
        # A normalised collision between two real organisations must not resolve
        # to either of them, so drop both rather than pick one.
        by_name[key] = None if key in by_name else org

    # Emails from submissions already matched in OTHER rounds. This round's own
    # rows are left out, so a match can never be its own evidence on re-import.
    # An inbox that has applied for two different organisations resolves to
    # neither, and a directory contact always wins.
    by_earlier_email: dict = {}
    for emails, org in (
        SolicitationResponse.objects.directory_rounds()
        .exclude(llo_entity=None)
        .exclude(solicitation=round_)
        .select_related("llo_entity")
        .values_list("submitted_by_email", "llo_entity")
    ):
        for email in (e.strip().lower() for e in (emails or "").split(",")):
            if "@" not in email or email in by_email:
                continue
            by_earlier_email[email] = None if by_earlier_email.get(email, org) != org else org
    orgs_by_id = LabsOrg.objects.in_bulk({v for v in by_earlier_email.values() if v})
    by_earlier_email = {e: orgs_by_id[v] for e, v in by_earlier_email.items() if v in orgs_by_id}

    # The mapping tab names an organisation; the relation needs the row. Resolve
    # once here so the matcher only ever deals in objects, as it does for the
    # email and name indexes. A name that resolves to nothing is dropped rather
    # than guessed at -- the same rule the rest of the matcher follows.
    resolved_verdicts = {}
    for key, (name, verdict, why) in (human_verdicts or {}).items():
        # The first filed, when two share the name: always the same one.
        org = LabsOrg.objects.real().filter(name=name).order_by("pk").first() if name else None
        if name and org is None:
            continue
        resolved_verdicts[key] = (org, verdict, why)

    stats = {"submissions": 0, "matched": 0, "unmatched": 0, "dismissed": 0}
    with transaction.atomic():
        long_answers = _long_answer_ids(submissions)
        round_.questions = [
            {"id": q.id, "text": q.text, "column": q.column, "forms": asked_on[q.id], "long": q.id in long_answers}
            for q in questions
        ]
        accepting: dict = {}
        stats["structure"] = apply_form_structure(round_, read_form, accepting)
        # The round before its applications, as `credibility._save` and `separate` lock them: taken last,
        # an import and a credible scoring each held what the other wanted next, and Postgres ended one.
        # `no_key`: a new row that only points at the round need not wait for the import. Taken after the
        # forms' pages are fetched, so nobody waits on Google.
        Solicitation.objects.select_for_update(no_key=True).only("pk").get(pk=round_.pk)
        stored = {
            (r.source_form, r.source_row): r for r in round_.responses.select_related("llo_entity").defer("responses")
        }

        for sub in submissions:
            # The key a human verdict is filed under: the form's own Slug,
            # which for a one-form round is the round's.
            sub.round_slug = sub.form_key
            org, state, basis = match_submission(
                sub,
                by_email=by_email,
                by_name={k: v for k, v in by_name.items() if v},
                human=resolved_verdicts,
                by_earlier_email=by_earlier_email,
            )
            before = stored.get((sub.form_key, sub.source_row))
            if _keeps_its_organisation(before, sub, state):
                org, state, basis = before.llo_entity, before.match_state, before.match_basis
            SolicitationResponse.objects.update_or_create(
                solicitation=round_,
                source_form=sub.form_key,
                source_row=sub.source_row,
                defaults={
                    "llo_entity": org,
                    "llo_entity_name": sub.org_name[:300],
                    "org_name": sub.org_name[:300],
                    # Stored as the form asked: a checkboxes answer is its list of
                    # choices, as the respond form saves one (`solicitations.answers`).
                    "responses": typed_answers(round_.questions, sub.answers),
                    "submitted_by_name": sub.contact_name[:200],
                    "submitted_by_email": ", ".join(sub.emails)[:500],
                    "submission_date": sub.submitted_at,
                    "country_as_submitted": sub.country[:300],
                    "website_as_submitted": sub.website[:500],
                    "source_url": (
                        f"https://docs.google.com/spreadsheets/d/{sub.spreadsheet_id}"
                        f"/edit#gid=0&range=A{sub.source_row}"
                        if sub.spreadsheet_id
                        else ""
                    ),
                    "match_state": state,
                    "match_basis": basis,
                },
            )
            stats["submissions"] += 1
            if state == SolicitationResponse.MATCH_NOT_LLO:
                # Decided, not outstanding: it leaves the review queue.
                stats["dismissed"] += 1
            elif org is not None:
                stats["matched"] += 1
            else:
                stats["unmatched"] += 1

        round_.last_ingested_at = timezone.now()
        round_.forms = [
            (
                intake.record(
                    form,
                    [s for s in submissions if s.form_key == form["key"]],
                    accepting=accepting.get(form["key"]),
                    tabs=(tabs or {}).get(form["key"], []),
                )
                if form["key"] in sheets
                else form
            )
            for form in round_.directory_forms
        ]
        round_.save(update_fields=["questions", "last_ingested_at", "forms"])
    return stats
