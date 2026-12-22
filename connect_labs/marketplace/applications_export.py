"""A round's applications as an Excel workbook: what "Who applied" shows, with everything each one said.

The round page lists one row per ORGANISATION, its latest submission, and says
"submitted 3 times" beside it (`queries.round_applicants`). The export is one row
per SUBMISSION: the ones the page folds away as duplicates are here too, marked
in the "Duplicate" column, so nothing anyone sent is lost by exporting.

It follows the page's filters and its search box (`views.round_applications_export`
picks the applicants with the same function the page does). A filter picks
organisations, so a chosen organisation brings every submission it made.

The whole application includes its contact details, which the pages fold away but
show to the same readers: only someone who may read the round's responses can
export them, and each export is in the audit trail.
"""

from __future__ import annotations

import datetime as dt
import io
import re

import openpyxl
from django.utils import timezone
from openpyxl.cell import WriteOnlyCell
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter

from connect_labs.marketplace.credibility import STATES
from connect_labs.marketplace.followup_responses import _forms, _label
from connect_labs.solicitations import past_calls
from connect_labs.solicitations.answers import answer_text

CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

# Excel refuses a cell over 32,767 characters, and openpyxl would cut it without saying so.
_CELL_LIMIT = 32_000
_CUT = " [cut here: longer than an Excel cell can hold. The full answer is in labs.]"

# As the round page's "Delivery on Connect" column words them (every round but the CHP RFI).
_DELIVERY = {
    "after": "Started after this round",
    "before": "Already delivering",
    "never": "Never activated",
    "unresolved": "Not matched to an organization",
}


def submissions_of(round_, rows: list[dict]) -> list[tuple[dict, object, bool]]:
    """(applicant, submission, is a duplicate) for every submission of these applicants, in the page's order.

    The submission the page shows comes first; the organisation's others follow it.
    """
    by_org: dict[int, list] = {}
    org_ids = [a["org"].pk for a in rows if a["org"] is not None]
    others = round_.responses.exclude(status="draft").filter(llo_entity_id__in=org_ids)
    for response in others.order_by("-submission_date", "source_row"):
        by_org.setdefault(response.llo_entity_id, []).append(response)
    out = []
    for a in rows:
        out.append((a, a["response"], False))
        if a["org"] is not None:
            out += [(a, r, True) for r in by_org.get(a["org"].pk, []) if r.pk != a["response"].pk]
    return out


def workbook(round_, rows: list[dict], *, filters: list[str], link) -> tuple[bytes, int]:
    """(the .xlsx file, how many submissions are in it).

    ``rows`` are the applicants on screen, already carrying their review, screen
    and follow-ups. ``filters`` says in words what narrowed them, empty for
    everyone. ``link`` turns a submission into its address in labs.
    """
    book = openpyxl.Workbook(write_only=True)
    submissions = submissions_of(round_, rows)
    _applications_sheet(book, round_, submissions, link)
    _followup_sheets(book, round_, submissions, include_not_linked=not filters)
    _about_sheet(book, round_, rows, submissions, filters)
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue(), len(submissions)


def _applications_sheet(book, round_, submissions, link) -> None:
    forms = {f["key"]: f.get("label") or f["key"] for f in round_.directory_forms}
    screened = any("screen" in a for a, _, _ in submissions)
    recommended = any("followup" in a for a, _, _ in submissions)
    received = any("followups" in a for a, _, _ in submissions)
    scored = any("credibility" in a for a, _, _ in submissions)

    # (heading, value of (applicant, submission, duplicate)). Screen, recommendation and delivery are
    # the organisation's, so they repeat on its duplicates: a filter in Excel then keeps them together.
    columns = [
        ("Organization", lambda a, r, dup: a["name"]),
        ("Name on the application", lambda a, r, dup: r.org_name),
        ("Duplicate", lambda a, r, dup: "Yes" if dup else "No"),
        ("Times this organization applied", lambda a, r, dup: a["submissions"]),
        ("Submitted", lambda a, r, dup: r.submission_date),
    ]
    if len(forms) > 1:
        columns.append(("Application form", lambda a, r, dup: forms.get(r.source_form, r.source_form)))
    columns += [
        ("Based in", lambda a, r, dup: a["home_country"] or a["country"]),
        ("Works in", lambda a, r, dup: ", ".join(a["countries"])),
    ]
    if screened:
        columns += [
            ("Screen", lambda a, r, dup: a["screen"]["label"]),
            ("Why (screen)", lambda a, r, dup: _screen_why(a["screen"])),
        ]
    columns += [
        ("Recommendation", lambda a, r, dup: a["review"]["label"]),
        ("Score", lambda a, r, dup: a["review"]["score"]),
        ("Reviewed by", lambda a, r, dup: _reviewed_by(a["review"])),
    ]
    if scored:
        columns += [
            ("Credibility", lambda a, r, dup: STATES[a["credibility"]["state"]]),
            ("Capability", lambda a, r, dup: a["credibility"]["capability"]),
            ("Quality", lambda a, r, dup: a["credibility"]["quality"]),
        ]
    if recommended:
        columns += [
            ("Follow-up form", lambda a, r, dup: (a["followup"] or {}).get("label", "")),
            ("Follow-up language", lambda a, r, dup: "French" if a["french"] else "English"),
            ("Follow-up form sent", lambda a, r, dup: "; ".join(s["label"] for s in _sent(a))),
            ("Date sent", lambda a, r, dup: "; ".join(s["date"].isoformat() if s["date"] else "" for s in _sent(a))),
        ]
    if received:
        columns.append(("Follow-up received", lambda a, r, dup: "; ".join(f["label"] for f in a["followups"])))
    columns += [
        ("Delivery on Connect", lambda a, r, dup: _DELIVERY.get(a["outcome"], "")),
        ("In labs", lambda a, r, dup: link(r)),
    ]

    questions = _questions(round_, [r for _, r, _ in submissions])
    sheet = _sheet(book, "Applications", [h for h, _ in columns] + [q["text"] for q in questions], freeze="B2")
    for a, r, dup in submissions:
        answers = r.responses or {}
        _append(sheet, [value(a, r, dup) for _, value in columns] + [answers.get(q["id"]) for q in questions])


def _followup_sheets(book, round_, submissions, *, include_not_linked: bool) -> None:
    """One sheet per follow-up form, a row per answer to it, for the applicants exported.

    A follow-up that matched no applicant belongs to no filter, so it is only in an export of everyone.
    """
    forms = _forms(round_)
    if not forms:
        return
    names = {r.pk: a["name"] for a, r, _ in submissions}
    by_form: dict[str, list] = {}
    for f in round_.followups.all():
        if f.response_id in names or (f.response_id is None and include_not_linked):
            by_form.setdefault(f.form_key, []).append(f)
    titles = {"applications", "about this export"}
    for key, form in forms.items():
        answered = by_form.get(key)
        if not answered:
            continue
        # The sheet's timestamp, wherever its column is, is given here as "Submitted".
        questions = [q for q in form.get("questions") or [] if q.get("text", "").strip().lower() != "timestamp"]
        headings = ["Organization", "Name on the follow-up", "Linked to an application", "Program", "Submitted"]
        title = _title(f"Follow-up {form.get('label') or key}", titles)
        sheet = _sheet(book, title, headings + [q["text"] for q in questions], freeze="B2")
        for f in answered:
            linked = f"Yes, by {f.match_basis}" if f.response_id else "No"
            fixed = [names.get(f.response_id, ""), f.org_name, linked, _label(f, forms), f.submitted_at]
            _append(sheet, fixed + [(f.answers or {}).get(q["id"]) for q in questions])


def _about_sheet(book, round_, rows, submissions, filters) -> None:
    duplicates = sum(1 for _, _, dup in submissions if dup)
    sheet = _sheet(book, "About this export", ["About this export", ""])
    sheet_rows = [
        ("Round", round_.title),
        ("Exported", timezone.now()),
        ("Filters", "; ".join(filters) or "None: every applicant"),
        ("Organizations", len(rows)),
        ("Submissions", len(submissions)),
        ("Of those, duplicates", duplicates),
        (
            "Duplicate",
            "Labs lists each organization once, with its latest submission. Its other submissions are marked "
            '"Yes" in the Duplicate column. Screen, recommendation, score and delivery are the organization\'s, '
            "so they are the same on each of its rows.",
        ),
        ("Contact details", "The applications include people's names, emails and phone numbers. Share with care."),
    ]
    for row in sheet_rows:
        _append(sheet, row)


def _questions(round_, responses) -> list[dict]:
    """Every question any of the round's forms asked, then any answer stored under an id no form lists now."""
    questions = past_calls.form_questions(round_)
    known = {q.get("id") for q in round_.questions or []}
    stray = dict.fromkeys(qid for r in responses for qid in (r.responses or {}) if qid not in known)
    return [{"id": q["id"], "text": q.get("text") or q["id"]} for q in questions] + [
        {"id": qid, "text": qid} for qid in stray
    ]


def _screen_why(result: dict) -> str:
    checks = ". ".join(f"{c['label']}: {c['why']}" for c in result["checks"])
    if result.get("decided_by_person"):
        return f"Decided by {result.get('decided_by') or 'a person'}: {result['decision_why']}. {checks}"
    return checks


def _reviewed_by(review: dict) -> str:
    if review["by_person"]:
        return f"{review['people']} {'person' if review['people'] == 1 else 'people'}"
    return "AI first pass only" if review["has_ai"] else "Not reviewed"


def _sent(applicant: dict) -> list[dict]:
    return (applicant["followup"] or {}).get("sent", [])


# --- writing ---------------------------------------------------------------


def _title(text: str, used: set[str]) -> str:
    """A sheet name Excel accepts: 31 characters, none of its reserved ones, not used twice."""
    base = re.sub(r"[\[\]:*?/\\]", " ", text).strip("' ")[:31]
    title, n = base, 2
    while title.lower() in used:
        suffix = f" ({n})"
        title, n = base[: 31 - len(suffix)] + suffix, n + 1
    used.add(title.lower())
    return title


def _sheet(book, title: str, headings: list[str], freeze: str = ""):
    sheet = book.create_sheet(title)
    # A write-only sheet takes these only before its first row.
    if freeze:
        sheet.freeze_panes = freeze
    for n in range(1, len(headings) + 1):
        sheet.column_dimensions[get_column_letter(n)].width = 28
    cells = [_cell(sheet, h) for h in headings]
    for cell in cells:
        cell.font = Font(bold=True)
    sheet.append(cells)
    return sheet


def _append(sheet, values) -> None:
    sheet.append([_cell(sheet, v) for v in values])


def _cell(sheet, value) -> WriteOnlyCell:
    if isinstance(value, dt.datetime):
        # Excel has no time zones: the time as labs' own pages show it.
        cell = WriteOnlyCell(sheet, timezone.make_naive(value) if timezone.is_aware(value) else value)
        cell.number_format = "yyyy-mm-dd hh:mm"
        return cell
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return WriteOnlyCell(sheet, value)
    text = ILLEGAL_CHARACTERS_RE.sub("", answer_text(value))
    if len(text) > _CELL_LIMIT:
        text = text[:_CELL_LIMIT] + _CUT
    cell = WriteOnlyCell(sheet, text or None)
    if text:
        # An applicant's words are never a formula, whatever they start with.
        cell.data_type = "s"
    return cell
