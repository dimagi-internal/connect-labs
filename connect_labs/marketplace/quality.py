"""What the import could not read cleanly, and where.

The directory is maintained by hand, over years, by several people, and nobody
is fully confident in all of it. An importer that silently coerces is actively
harmful under that condition: ``"50+"`` becoming ``None`` and a contact row with
no email vanishing are both facts about the sheet, and both are invisible if the
only output is a success count.

Every finding carries a row number. "Some numbers did not parse" is not
actionable; "row 14, Org Team Size, '50+'" is.

This module reports. It never edits a person's cell, and never changes what the
import stores — a finding is an observation, not a correction.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from connect_labs.marketplace.directory import (
    CONTACTS_TAB,
    ORG_NAME,
    ORGANIZATIONS_TAB,
    RESPONSE_MAPPING_TAB,
    Columns,
)

# Columns that should hold a number, by index, with the header a person reads.
NUMBER_COLUMNS = ("Year of Establishment", "Org Team Size")

_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


@dataclass(frozen=True)
class Finding:
    kind: str
    row: int | None
    tab: str
    detail: str

    def __str__(self) -> str:
        where = f"row {self.row}" if self.row else "—"
        return f"[{self.tab}] {where}: {self.detail}"


def _fold(name: str) -> str:
    """Case, accent and whitespace folded away, for near-duplicate detection."""
    stripped = "".join(c for c in unicodedata.normalize("NFKD", name) if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", stripped).strip().lower()


def audit(org_rows, contact_rows, orgs, contacts, skipped) -> list[Finding]:
    """Everything about these tabs that a person should look at."""
    findings: list[Finding] = []

    # Header lookups, never positions. The parser has already refused a tab
    # missing a column it needs, so nothing here is required again.
    org_cols = Columns(org_rows, ORGANIZATIONS_TAB)
    contact_cols = Columns(contact_rows, CONTACTS_TAB)

    # Number columns that did not parse.
    for index, row in enumerate(org_rows[1:], start=2):
        for header in NUMBER_COLUMNS:
            raw = org_cols.get(row, header)
            if not raw:
                continue
            try:
                int(raw)
            except ValueError:
                findings.append(
                    Finding(
                        "unparsed_number",
                        index,
                        ORGANIZATIONS_TAB,
                        f"{header} reads {raw!r}, which is not a number — stored as blank",
                    )
                )

    # Organisation names that differ only incidentally.
    first_seen: dict[str, int] = {}
    for index, row in enumerate(org_rows[1:], start=2):
        name = org_cols.get(row, ORG_NAME)
        if not name:
            continue
        key = _fold(name)
        if key in first_seen:
            findings.append(
                Finding(
                    "near_duplicate_org",
                    index,
                    ORGANIZATIONS_TAB,
                    f"{name!r} differs from row {first_seen[key]} only by case, spacing or accents",
                )
            )
        else:
            first_seen[key] = index

    # Country names ISO 3166 does not recognise. The importer drops these
    # rather than guessing, so without a finding an organisation silently loses
    # a country it operates in — and the filter silently stops offering it.
    for org in orgs:
        for value in org.unresolved_countries:
            findings.append(
                Finding(
                    "unknown_country",
                    org.source_row,
                    ORGANIZATIONS_TAB,
                    f"Countries of Operation contains {value!r}, which is not a country ISO 3166 knows — "
                    "it is not stored, and this organisation is missing from that country's filter",
                )
            )

    # Organisations missing the things the directory exists to carry.
    with_contacts = {c.org_name for c in contacts}
    for org in orgs:
        if not org.countries:
            findings.append(
                Finding(
                    "missing_country",
                    org.source_row,
                    ORGANIZATIONS_TAB,
                    f"{org.name!r} has no country of operation",
                )
            )
        if org.name not in with_contacts:
            findings.append(
                Finding(
                    "org_without_contact",
                    org.source_row,
                    ORGANIZATIONS_TAB,
                    f"{org.name!r} has no contact on the {CONTACTS_TAB} tab — it cannot be written to",
                )
            )

    # Contact rows that cannot become contacts.
    for index, row in enumerate(contact_rows[1:], start=2):
        email, org_name = contact_cols.get(row, "Email Address"), contact_cols.get(row, ORG_NAME)
        if not org_name and not email:
            continue
        if not email:
            who = contact_cols.get(row, "Contact Full Name") or "a contact"
            findings.append(
                Finding(
                    "contact_without_email",
                    index,
                    CONTACTS_TAB,
                    f"{who} at {org_name!r} has no email address — not imported",
                )
            )
        elif not _EMAIL.match(email):
            findings.append(
                Finding(
                    "malformed_email",
                    index,
                    CONTACTS_TAB,
                    f"{email!r} is not a valid email address — not imported",
                )
            )

    # Whatever the parsers already refused, restated as findings.
    findings.extend(Finding("refused", None, ORGANIZATIONS_TAB, line) for line in skipped)

    return findings


def same_name_two_countries(round_ids=None) -> list[dict]:
    """Organisations that may be two of one name, for a person to decide.

    [{"org", "why", "responses"}], from the answers to `round_ids` (every round
    when None). An answer says where its applicant works, so nothing is split on
    this; it is shown when two answers have no country in common, or point to
    two homes (the only country named, or the one the contact phone dials) and
    neither names the other's.
    The directory's head office counts as an answer does, against answers
    matched on name alone. Answers a person already placed are not asked about
    again. Also shown: a record whose own country is not its head office's.
    """
    from connect_labs.labs.models import LabsOrg
    from connect_labs.marketplace import home_country
    from connect_labs.marketplace.identity import country_code
    from connect_labs.marketplace.queries import _countries_named, _home
    from connect_labs.microplans.core import iso as iso_codes
    from connect_labs.solicitations.local_models import SolicitationResponse as Response

    decided = (Response.MATCH_HUMAN, Response.MATCH_SEPARATED)
    rows = Response.objects.directory_rounds().exclude(llo_entity=None)
    if round_ids is not None:
        rows = rows.filter(solicitation_id__in=round_ids)
    by_org: dict = {}
    # The answers are by far the largest column: read (one row at a time) only for the few that need a phone.
    for r in rows.select_related("solicitation", "llo_entity__marketplace_profile").defer("responses"):
        by_org.setdefault(r.llo_entity, []).append((r, set(_countries_named(None, r))))

    def home(response) -> str:
        phones = home_country.phone_question_ids(response.solicitation.questions)
        got = _home(None, response, phones)
        return got["home_country"] if got["home_basis"] in (home_country.ONLY, home_country.PHONE) else ""

    out = []
    for org, answers in by_org.items():
        profile = getattr(org, "marketplace_profile", None)
        office = ""
        if profile is not None and profile.location_precision == "city":
            office = iso_codes.country_name(profile.country_iso3) or ""
        clash: dict = {}
        for i, (a, in_a) in enumerate(answers):
            for b, in_b in answers[i + 1 :]:
                if a.match_state in decided and b.match_state in decided:
                    continue
                if not (in_a - in_b and in_b - in_a):
                    continue
                home_a, home_b = home(a), home(b)
                two_homes = home_a and home_b and home_a not in in_b and home_b not in in_a
                if two_homes or not in_a & in_b:
                    clash[a.pk] = (a, home_a or ", ".join(sorted(in_a)))
                    clash[b.pk] = (b, home_b or ", ".join(sorted(in_b)))
            if office and a.match_state == Response.MATCH_NAME and in_a and office not in in_a:
                home_a = home(a)
                if home_a and home_a not in (profile.countries or []):
                    clash[a.pk] = (a, home_a)
        if clash:
            homes = {h for _, h in clash.values()}
            why = f"answers from {' and '.join(sorted(homes))}"
            if office and office not in homes:
                why += f"; head office in {office}"
            out.append({"org": org, "why": why, "responses": [r for r, _ in clash.values()]})

    placed = LabsOrg.objects.real().filter(marketplace_profile__location_precision="city").exclude(country="")
    for org in placed.select_related("marketplace_profile"):
        own, office = country_code(org.country), country_code(org.marketplace_profile.country_iso3)
        if own and office and own != office:
            why = f"recorded in {iso_codes.country_name(own)}; head office in {iso_codes.country_name(office)}"
            out.append({"org": org, "why": why, "responses": []})
    return sorted(out, key=lambda row: row["org"].name.lower())


def two_country_findings() -> list[Finding]:
    """`same_name_two_countries` for the findings tab. It reads what labs holds, so as of the import before."""
    return [
        Finding(
            "same_name_two_countries",
            None,
            RESPONSE_MAPPING_TAB,
            f"{row['org'].name!r} may be two organisations of one name: {row['why']}"
            + "".join(f"; {r.source_form or r.solicitation.slug}:{r.source_row}" for r in row["responses"]),
        )
        for row in same_name_two_countries()
    ]


def findings_tab_rows(findings, *, when, counts_line: str) -> list[list[str]]:
    """The findings as a sheet tab labs owns outright and rewrites each run.

    They go to the sheet because that is where the people who can fix them
    actually work. A findings list that only reaches CloudWatch is a list
    nobody who maintains the directory will ever read.
    """
    header = [
        [f"WHAT THE LABS IMPORT COULD NOT READ — rewritten every run. Last run {when}."],
        ["This tab is written by labs. Edits here are overwritten; fix the source row instead."],
        [counts_line],
        [],
        ["Tab", "Row", "Kind", "What is wrong"],
    ]
    return header + [[f.tab, str(f.row) if f.row else "", f.kind, f.detail] for f in findings]
