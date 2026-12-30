"""Whether a round's answers are still reaching labs, and if not, why.

``last_ingested_at`` says an import ran. It says nothing about whether answers can still
arrive: a Google Form that was closed early, a form whose answers now go to another tab, an
unreadable sheet and a quiet week all leave the same page behind, with a fresh date on it.

So each import records, on each of the round's forms, what it found (`record`): how many
answers the sheet held, the newest one, whether the form's public page still takes answers,
and any newer response tab in the same spreadsheet. `report` puts that beside what labs holds
and says in words what does not fit.
"""

from __future__ import annotations

import datetime as dt
import re

from django.db.models import Count, Max
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from connect_labs.solicitations.local_models import ACCESS_OK, Solicitation

#: An open round is read four times a day (`config.settings.base`, "marketplace-open-rounds"
#: and the daily import), at most eight hours apart.
STALE_AFTER = dt.timedelta(hours=24)

# What Google names the tab a form writes to. Linking the form again makes a new one with the
# next number, and the old tab stays, readable and silent.
_RESPONSE_TAB = re.compile(r"^(?:form[ _]responses|réponses au formulaire) (\d+)$", re.I)


def newer_response_tabs(configured: str, titles: list[str]) -> list[str]:
    """The tabs a form may be writing to instead of ``configured``."""
    current = _RESPONSE_TAB.match((configured or "Form Responses 1").strip())
    if current is None:
        return []
    return [t for t in titles if (m := _RESPONSE_TAB.match(t.strip())) and int(m[1]) > int(current[1])]


def record(form: dict, submissions, *, accepting: bool | None, tabs: list[str]) -> dict:
    """``form`` with what this read of its sheet found."""
    newest = max((s.submitted_at for s in submissions if s.submitted_at), default=None)
    return {
        **form,
        "intake": {
            "read_at": timezone.now().isoformat(),
            "sheet_answers": len(submissions),
            "newest_in_sheet": newest.isoformat() if newest else None,
            "accepting": accepting,
            "newer_tabs": newer_response_tabs(form.get("response_tab") or "", tabs),
        },
    }


def is_open(round_: Solicitation) -> bool:
    from connect_labs.marketplace import queries

    return queries.open_rounds().filter(pk=round_.pk).exists()


def report(round_: Solicitation) -> dict:
    """``{"forms": [...], "warnings": [...]}``: what the last read of each form found, beside labs."""
    held = {
        r["source_form"]: r
        for r in round_.responses.filter(source_row__isnull=False)
        .order_by()
        .values("source_form")
        .annotate(n=Count("pk"), newest=Max("submission_date"))
    }
    still_open = is_open(round_)
    forms, warnings = [], []
    for form in round_.directory_forms:
        key, seen = form["key"], form.get("intake") or {}
        mine = held.get(key, {})
        in_labs, newest = mine.get("n", 0), mine.get("newest")
        forms.append(
            {
                "form": key,
                "in_labs": in_labs,
                "newest_in_labs": newest.isoformat() if newest else None,
                "in_sheet": seen.get("sheet_answers"),
                "newest_in_sheet": seen.get("newest_in_sheet"),
                # True, False, or null when the form's page could not say.
                "accepting_answers": seen.get("accepting"),
                "read_at": seen.get("read_at"),
            }
        )
        if still_open and seen.get("accepting") is False:
            until = f" until {round_.application_deadline:%-d %B %Y}" if round_.application_deadline else ""
            warnings.append(
                f"{key}: its Google Form no longer takes answers, but the round is open{until}. "
                f"Newest answer: {f'{newest:%-d %B %Y}' if newest else 'none'}."
            )
        if seen and seen["sheet_answers"] != in_labs:
            warnings.append(
                f"{key}: its sheet held {seen['sheet_answers']} answers when last read, labs has {in_labs}."
            )
        for tab in seen.get("newer_tabs") or []:
            warnings.append(
                f"{key}: its spreadsheet also has the tab {tab!r}, which labs does not read. "
                "Newer answers may be going there."
            )
        if form.get("sa_access_state") != ACCESS_OK and form.get("sa_access_state"):
            warnings.append(f"{key}: its sheet could not be read at the last import.")
        read_at = parse_datetime(seen["read_at"]) if seen else None
        if still_open and read_at and timezone.now() - read_at > STALE_AFTER:
            warnings.append(f"{key}: its sheet was last read on {read_at:%-d %B %Y}, though the round is open.")
    return {"forms": forms, "warnings": warnings}
