"""The CEA Feedback log, read live for the Changes and feedback page.

The log is a Google Sheet the CEA team keeps (tab ``Feedback log``, one row per point raised on a model). Its address
is ``settings.CEA_FEEDBACK_LOG_SHEET``; Labs reads it as the labs service account, read-only, which needs Viewer on
the Sheet. Only ``SHOWN`` columns reach the page (owner, 2026-12-09): who raised a point, the Sheet's current wording
and the team's working notes on a change stay in the Sheet, which is shared with the people who work on it. The
page links there for the full row.

Read at most every ``TTL_SECONDS``; a Sheet that cannot be read is said on the page, never an empty list.
"""

from __future__ import annotations

from collections.abc import Callable
from urllib.parse import quote

from django.conf import settings
from django.core.cache import cache

TAB = "Feedback log"
CACHE_KEY = "effectiveness:feedback-log"
TTL_SECONDS = 10 * 60

#: The log's columns the page shows, by their header in the Sheet, and the key each is shown under.
SHOWN = {
    "ID": "id",
    "Model": "model",
    "Category": "category",
    "Type of change": "kind",
    "Feedback": "feedback",
    "Approved?": "approved",
    "Done?": "done",
    "Planned for version": "version",
}


def sheet_id() -> str:
    return (getattr(settings, "CEA_FEEDBACK_LOG_SHEET", "") or "").strip()


def sheet_url() -> str:
    sid = sheet_id()
    return f"https://docs.google.com/spreadsheets/d/{sid}/edit" if sid else ""


def _read_tab(spreadsheet_id: str) -> list[list]:
    """The tab's cells as shown in the Sheet, as the labs service account, read-only."""
    import httpx
    from google.auth.transport.requests import Request

    from connect_labs.labs.synthetic.gdrive import READONLY_SCOPES, _load_credentials

    creds = _load_credentials(READONLY_SCOPES)
    if creds is None:
        raise RuntimeError("Labs has no Google account to read the Sheet with.")
    if not creds.valid:
        creds.refresh(Request())
    url = f"https://sheets.googleapis.com/v4/spreadsheets/{spreadsheet_id}/values/{quote(TAB + '!A1:Z1000', safe='')}"
    got = httpx.get(url, headers={"Authorization": f"Bearer {creds.token}"}, timeout=30)
    got.raise_for_status()
    return got.json().get("values", [])


def rows_from(cells: list[list]) -> list[dict]:
    """The shown columns of every row with an ID, found by header so a column moved in the Sheet still reads."""
    if not cells:
        return []
    head = [str(h).strip() for h in cells[0]]
    at = {key: head.index(name) for name, key in SHOWN.items() if name in head}
    if "id" not in at:
        return []
    out = []
    for raw in cells[1:]:
        row = {key: (str(raw[i]).strip() if i < len(raw) else "") for key, i in at.items()}
        if row["id"]:
            out.append({key: row.get(key, "") for key in SHOWN.values()})
    return out


def read(fetch: Callable[[str], list[list]] | None = None) -> dict:
    """``{"rows", "url"}``, or ``{"error", "url"}`` when the log is not set up or cannot be read."""
    sid = sheet_id()
    if not sid:
        return {"error": "The Feedback log is not connected to Labs yet.", "url": ""}
    if fetch is None:
        got = cache.get(CACHE_KEY)
        if got is not None:
            return got
    try:
        got = {"rows": rows_from((fetch or _read_tab)(sid)), "url": sheet_url()}
    except Exception:  # any failure to read is said on the page, the same way
        return {"error": "Labs could not read the Feedback log just now.", "url": sheet_url()}
    if fetch is None:
        cache.set(CACHE_KEY, got, TTL_SECONDS)
    return got
