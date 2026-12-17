"""Which follow-up form each applicant to the CHP RFI should get, which was sent, and when.

Specific to ``chp-rfi-2026`` on purpose: the people running that round send every
applicant a follow-up form, one per program, and keep track of it by hand on a tab of
the English form's response sheet (``TRACKER_TAB``). That tab is the record. Labs reads
it at every import and keeps no list of its own: a copy made once goes on showing the
old answer after the sheet has moved on.

Each row of the tab is one sending. It carries the applicant's form timestamp, email and
name, the form recommended, the form sent and the date. The tab is sorted by hand, so a
row is never matched by its position: it is matched to the submission with the same
timestamp and the same email or name. A row added by hand has no timestamp (an
organisation sent a second form), and is matched as a follow-up answer is, by email, then
directory contact, then name. One that matches nobody is listed on the page.

What was read is kept on the round (``Solicitation.followup_sent``), keyed by the
submission's ``(source_form, source_row)``:

    {"rows": [{source_form, source_row, form, why, sent, sent_on, also_sent: [{label, sent_on}]}],
     "not_linked": [{name, sent, sent_on}]}

French or English follows the form the applicant filled in, not a guess from its country.
"""

from __future__ import annotations

import datetime as dt
import re

from connect_labs.marketplace import responses as sheet_responses
from connect_labs.marketplace.matching import normalise

ROUND_SLUG = "chp-rfi-2026"
#: The tab is in the response sheet of this one of the round's forms, and covers them all.
TRACKER_FORM = "chp-rfi-2026-en"
TRACKER_TAB = "Form recommendations (English & French)"

# Key -> label, in the order the filter shows them. The labels are the tab's own words.
FORMS = {
    "kc": "Kangaroo Care",
    "chc": "Child Health Campaigns",
    "chlorine": "Chlorine dispensers",
    "lead": "Lead exposure",
    "mbw": "Mother Baby Wellness",
    "povgrad": "Poverty Graduation",
    "rutf": "RUTF wasting treatment",
}
_KEYS = {label.lower(): key for key, label in FORMS.items()}

# Field -> how its column's header starts. The first three, and `sent`, have to be there.
_COLUMNS = {
    "timestamp": "timestamp",
    "email": "email address",
    "name": "organization name",
    "sent": "follow-up form sent",
    "sent_on": "date that follow-up form was sent",
    "form": "recommended follow-up form",
    "why": "why",
    "location_sent_on": "proposed location",
}
_REQUIRED = ("timestamp", "email", "name", "sent")
#: The second form some applicants were sent; its column holds only the date.
LOCATION_LABEL = "Locations and need"


def applies_to(round_slug: str) -> bool:
    return round_slug == ROUND_SLUG


def tracker_source(round_) -> tuple[str, str] | None:
    """(spreadsheet id, tab) of the round's tracker, or None where it has none."""
    if not applies_to(round_.slug):
        return None
    for form in round_.directory_forms:
        if form["key"] == TRACKER_FORM and form.get("response_spreadsheet_id"):
            return form["response_spreadsheet_id"], TRACKER_TAB
    return None


# --- reading the tab --------------------------------------------------------


def parse_date(raw: str) -> dt.date | None:
    """A date as the tab shows it, month first ("12/11/26"), or None."""
    match = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{2}|\d{4})", (raw or "").strip())
    if not match:
        return None
    month, day, year = (int(g) for g in match.groups())
    try:
        return dt.date(year + 2000 if year < 100 else year, month, day)
    except ValueError:
        return None


def parse_tracker(rows: list[list[str]]) -> tuple[list[dict], list[str]]:
    """(the tab's rows, what could not be read). Raises ValueError when a column it needs is missing."""
    header = [(h or "").strip().lower() for h in (rows[0] if rows else [])]
    at = {f: next((i for i, h in enumerate(header) if h.startswith(start)), None) for f, start in _COLUMNS.items()}
    missing = [_COLUMNS[f] for f in _REQUIRED if at[f] is None]
    if missing:
        raise ValueError(f"no column starting {', '.join(map(repr, missing))}")

    out, problems = [], []
    for number, row in enumerate(rows[1:], start=2):
        cell = {f: (row[i] or "").strip() if i is not None and len(row) > i else "" for f, i in at.items()}
        if not any(cell[f] for f in ("timestamp", "email", "name")):
            continue
        for field in ("sent", "form"):
            if cell[field] and cell[field].lower() not in _KEYS:
                problems.append(f"row {number}: {cell[field]!r} is not one of the follow-up forms")
        for field in ("sent_on", "location_sent_on"):
            if cell[field] and parse_date(cell[field]) is None:
                problems.append(f"row {number}: {cell[field]!r} is not a date")
        out.append(cell)
    return out, problems


def _iso(raw: str) -> str:
    day = parse_date(raw)
    return day.isoformat() if day else ""


def ingest(round_, rows: list[list[str]]) -> dict:
    """Keep what the tab says now, replacing what it said before."""
    from connect_labs.marketplace.followup_responses import _Applicants, _emails

    parsed, problems = parse_tracker(rows)
    by_time: dict = {}
    for r in round_.responses.all():
        stamp = sheet_responses.parse_timestamp(str((r.responses or {}).get("timestamp") or ""))
        if stamp is not None:
            by_time.setdefault(stamp, []).append(r)
    applicants = _Applicants(round_)

    def submission(cell, emails):
        stamp = sheet_responses.parse_timestamp(cell["timestamp"])
        for r in by_time.get(stamp, []) if stamp else []:
            if set(emails) & set(_emails(r.submitted_by_email)) or (
                normalise(cell["name"]) and normalise(cell["name"]) == normalise(r.org_name)
            ):
                return r
        return applicants.match(cell["name"], emails)[0]

    kept, not_linked = [], []
    for cell in parsed:
        response = submission(cell, _emails(cell["email"]))
        sent_on = _iso(cell["sent_on"])
        if response is None:
            not_linked.append({"name": cell["name"], "sent": cell["sent"], "sent_on": sent_on})
            continue
        also = []
        if cell["location_sent_on"]:
            also.append({"label": LOCATION_LABEL, "sent_on": _iso(cell["location_sent_on"])})
        kept.append(
            {
                "source_form": response.source_form,
                "source_row": response.source_row,
                "form": _KEYS.get(cell["form"].lower(), ""),
                "why": cell["why"],
                "sent": cell["sent"],
                "sent_on": sent_on,
                "also_sent": also,
            }
        )
    round_.followup_sent = {"rows": kept, "not_linked": not_linked}
    round_.save(update_fields=["followup_sent"])
    return {"rows": len(parsed), "linked": len(kept), "not_linked": len(not_linked), "problems": problems}


# --- showing it -------------------------------------------------------------


def _day(iso: str) -> dt.date | None:
    return dt.date.fromisoformat(iso) if iso else None


def _sent_of(rows: list[dict]) -> list[dict]:
    """Every form these rows say was sent, [{label, date}], first sent first and each said once."""
    sent = {}
    for row in rows:
        if row["sent"]:
            sent[(row["sent"], row["sent_on"])] = None
        for other in row["also_sent"]:
            sent[(other["label"], other["sent_on"])] = None
    return [{"label": label, "date": _day(on)} for label, on in sorted(sent, key=lambda s: (s[1] or "9999", s[0]))]


def attach(round_, applicants: list[dict]) -> None:
    """Give each applicant row ``french`` and ``followup``: the form it should get, why, and what it was sent.

    A row is one organisation, shown with its latest submission; the tab can have a row for each of its
    submissions, and for a second form, so all of the organisation's are read. The form is the latest
    submission's own where the tab has it; a different one another submission was given is in ``others``.
    """
    key_of = {
        (form, row): org_id
        for form, row, org_id in round_.responses.values_list("source_form", "source_row", "llo_entity_id")
    }
    by_key: dict[tuple, list[dict]] = {}
    by_org: dict[int, list[dict]] = {}
    for row in (round_.followup_sent or {}).get("rows", []):
        key = (row["source_form"], row["source_row"])
        by_key.setdefault(key, []).append(row)
        if key_of.get(key):
            by_org.setdefault(key_of[key], []).append(row)

    for a in applicants:
        response = a["response"]
        a["french"] = (response.source_form or "").rsplit("-", 1)[-1] == "fr"
        key = (response.source_form, response.source_row)
        rows = by_org.get(response.llo_entity_id, []) if response.llo_entity_id else by_key.get(key, [])
        if not rows:
            a["followup"] = None
            continue
        own_first = sorted(rows, key=lambda r: (r["source_form"], r["source_row"]) != key)
        lead = next((r for r in own_first if r["form"]), None)
        form = lead["form"] if lead else ""
        recommended = {r["form"] for r in rows if r["form"]}
        sent = {_KEYS[r["sent"].lower()] for r in rows if r["sent"].lower() in _KEYS}
        a["followup"] = {
            "form": form,
            "label": FORMS.get(form, ""),
            "why": lead["why"] if lead else "",
            "others": sorted(FORMS[f] for f in recommended - {form}),
            "sent": _sent_of(rows),
            # What the filter goes by: every form it was to get or was sent.
            "forms": recommended | sent,
        }


def not_linked(round_) -> list[dict]:
    """The tab's rows that matched no applicant, [{name, label, date}], for a person to look at."""
    return [
        {"name": r["name"] or "(organization name not given)", "label": r["sent"], "date": _day(r["sent_on"])}
        for r in (round_.followup_sent or {}).get("not_linked", [])
    ]


def filter_rows(applicants: list[dict], form: str = "", french: str = "") -> list[dict]:
    """The rows for one form and/or one language. An unrecognised value filters nothing."""
    rows = applicants
    if form == "none":
        rows = [a for a in rows if not a.get("followup")]
    elif form in FORMS:
        rows = [a for a in rows if a.get("followup") and form in a["followup"]["forms"]]
    if french in ("yes", "no"):
        rows = [a for a in rows if a.get("french", False) == (french == "yes")]
    return rows


def form_counts(applicants: list[dict]) -> list[dict]:
    """How many rows each form has, in the filter's order. One sent two forms is in both."""
    counts = {key: 0 for key in FORMS}
    for a in applicants:
        for key in (a.get("followup") or {}).get("forms", ()):
            counts[key] += 1
    return [{"key": key, "label": FORMS[key], "count": counts[key]} for key in FORMS]
