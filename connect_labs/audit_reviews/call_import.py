"""Draft what was said on an LLO call from its Gemini notes (a Google Doc).

Decided with the program team (2026-12-01):

- Staff paste the link to the call's "Notes by Gemini" Doc on the call and share the Doc with Labs'
  Drive service account (Viewer). Nothing reads anyone's Calendar or Drive.
- Labs keeps ONLY the link (``CallNote.notes_doc_url``). An import reads the Doc, asks the model to
  draft, for each point on the call, whether it was discussed and what was said, and answers those
  drafts to the page. The Doc's text and the drafts are not stored: staff accept a draft into a point
  (an ordinary ``update_item``) or leave it.

The service account is the one Labs already uses for Drive (``LABS_SYNTHETIC_GDRIVE_SA_KEY``), with a
read-only token. Only a Google Doc named on the call is read, and only drafts tied to the call's own
points (plus short topic names not on the agenda) are returned, never the Doc's text.
"""

from __future__ import annotations

import json
import logging
import re

from django.conf import settings

from connect_labs.audit_reviews.models import CallNote, CallNoteItem
from connect_labs.audit_reviews.service import Refused

logger = logging.getLogger(__name__)

DOC_URL = re.compile(r"^https://docs\.google\.com/document/(?:u/\d+/)?d/([A-Za-z0-9_-]{20,100})(?:[/?#].*)?$")
GOOGLE_DOC = "application/vnd.google-apps.document"
#: The most of a Doc read and sent to the model (a long call's notes are a few thousand words).
MAX_DOC_CHARS = 60_000
MAX_DRAFT_CHARS = 1_500
MAX_OTHER_TOPICS = 10
MODEL = getattr(settings, "AUDIT_REVIEWS_NOTES_MODEL", "claude-sonnet-4-6")
DRAFT_STATUSES = {CallNoteItem.DISCUSSED, CallNoteItem.NOT_COVERED}


def doc_id(url: str) -> str | None:
    m = DOC_URL.match((url or "").strip())
    return m.group(1) if m else None


def clean_doc_url(value) -> str:
    """The link as kept on a call: a Google Doc's address, or empty."""
    if value in (None, ""):
        return ""
    if not isinstance(value, str) or len(value) > 500 or doc_id(value) is None:
        raise Refused("Paste the link to the Google Doc with the call's Gemini notes (docs.google.com/document/...).")
    return value.strip()


def _credentials():
    from connect_labs.labs.synthetic.gdrive import READONLY_SCOPES, _load_credentials

    try:
        return _load_credentials(READONLY_SCOPES)
    except Exception:  # noqa: BLE001 -- a broken key reads as "not set up"
        logger.warning("audit_reviews: the Drive service account key could not be read", exc_info=True)
        return None


def reader_email() -> str | None:
    """The address staff share a Doc with so Labs can read it (None when Drive is not set up here)."""
    creds = _credentials()
    return getattr(creds, "service_account_email", None) if creds is not None else None


def _status_of(exc) -> int | None:
    cause = exc.__cause__
    response = getattr(cause, "response", None)
    return getattr(response, "status_code", None)


def read_doc(url: str) -> tuple[str, str]:
    """(name, text) of the Google Doc at ``url``, read as Labs' service account. Refused with what to do
    when it cannot be read."""
    from connect_labs.labs.synthetic.gdrive import DriveAPIError, DriveClient

    fid = doc_id(url)
    if fid is None:
        raise Refused("The call's notes link is not a Google Doc.")
    creds = _credentials()
    if creds is None:
        raise Refused("Reading Google Docs is not set up on this Labs.")
    share = f"Share the Doc with {getattr(creds, 'service_account_email', 'Labs')} (Viewer) and try again."
    client = DriveClient(credentials=creds, timeout=30.0)
    try:
        meta = client.get_metadata(fid)
        if meta.get("mimeType") != GOOGLE_DOC:
            raise Refused("That link is not a Google Doc.")
        text = client.export_file(fid, "text/plain").decode("utf-8", errors="replace")
    except DriveAPIError as e:
        if _status_of(e) in (403, 404):
            raise Refused(f"Labs cannot open that Doc. {share}")
        logger.warning("audit_reviews: reading Gemini notes failed", exc_info=True)
        raise Refused("Google Drive did not answer. Try again in a moment.")
    return str(meta.get("name") or ""), text.lstrip("﻿")[:MAX_DOC_CHARS]


def _agenda(note: CallNote) -> list[dict]:
    out = []
    for i in note.items.all():
        s = i.snapshot or {}
        what = i.point or s.get("text") or s.get("label") or i.metric or ""
        if i.kind == CallNoteItem.KIND_REVIEW and not i.point:
            what = "; ".join(
                f"{r.get('label')}: {r.get('value')} {r.get('unit') or ''} ({r.get('state')})"
                for r in s.get("metrics") or []
                if not r.get("detail")
            )
        if i.kind == CallNoteItem.KIND_METRIC and s.get("value") is not None:
            what = f"{what} (figure: {s.get('value')} {s.get('unit') or ''}, {s.get('state') or s.get('band') or ''})"
        out.append({"id": i.pk, "about": i.entity_name or "the LLO in general", "point": str(what)[:600]})
    return out


TOOL = {
    "name": "record_call_outcomes",
    "description": "Record, for each agenda point, whether the call's notes show it was discussed and what was said.",
    "input_schema": {
        "type": "object",
        "properties": {
            "points": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "integer", "description": "The agenda point's id."},
                        "status": {"type": "string", "enum": ["discussed", "not_covered"]},
                        "outcome": {
                            "type": "string",
                            "description": "What was said or agreed about this point, in one to three plain "
                            "sentences. Empty when not covered.",
                        },
                    },
                    "required": ["id", "status", "outcome"],
                },
            },
            "other_topics": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Short names (a few words each) of topics discussed that match no agenda point.",
            },
        },
        "required": ["points", "other_topics"],
    },
}

INSTRUCTIONS = """You help Dimagi staff record a call they held with an LLO (a local partner organisation \
that employs frontline workers, FLWs) about performance issues in a Kangaroo Care program.

You get the call's agenda (points staff meant to raise, each with an id and who it is about) and the \
meeting notes Google Gemini took. For EVERY agenda point, say whether the notes show it was discussed, \
and if so what was said or agreed, in one to three plain sentences. Only use what the notes say: do not \
guess, and say "not_covered" when the notes do not mention the point. Name people only as the notes do. \
Then list short names of other topics discussed that match no agenda point. Record the result with the \
record_call_outcomes tool."""


def _ask_model(agenda: list[dict], doc_name: str, text: str) -> dict:
    from connect_labs.ai import claude

    client = claude.client()
    response = client.messages.create(
        model=MODEL,
        max_tokens=4000,
        system=INSTRUCTIONS,
        tools=[TOOL],
        tool_choice={"type": "tool", "name": TOOL["name"]},
        messages=[
            {
                "role": "user",
                "content": "Agenda (JSON):\n"
                + json.dumps(agenda, ensure_ascii=False)
                + f"\n\nGemini notes ({doc_name or 'untitled'}):\n<notes>\n{text}\n</notes>",
            }
        ],
    )
    for block in response.content:
        if getattr(block, "type", None) == "tool_use":
            return block.input if isinstance(block.input, dict) else {}
    return {}


def draft_outcomes(note: CallNote) -> dict:
    """{"doc_name", "points": {<point id>: {status, outcome}}, "other_topics": [...]}: drafts from the
    call's Gemini notes, for staff to accept or leave. Stores nothing."""
    if note.status != CallNote.STATUS_PLANNED:
        raise Refused("This call is marked held. Import the notes before marking it held.")
    if not note.notes_doc_url:
        raise Refused("Add the link to the call's Gemini notes first.")
    agenda = _agenda(note)
    if not agenda:
        raise Refused("The call has no points to match the notes to.")
    name, text = read_doc(note.notes_doc_url)
    if not text.strip():
        raise Refused("That Doc is empty.")
    try:
        raw = _ask_model(agenda, name, text)
    except Exception:  # noqa: BLE001 -- the model's failure is the page's "try again"
        logger.warning("audit_reviews: drafting call outcomes failed", exc_info=True)
        raise Refused("Could not draft from the notes just now. Try again in a moment.")
    known = {a["id"] for a in agenda}
    points: dict[int, dict] = {}
    for p in raw.get("points") or []:
        if not isinstance(p, dict):
            continue
        pid = p.get("id")
        if isinstance(pid, bool) or not isinstance(pid, int) or pid not in known:
            continue
        status = p.get("status") if p.get("status") in DRAFT_STATUSES else CallNoteItem.NOT_COVERED
        outcome = str(p.get("outcome") or "").strip()[:MAX_DRAFT_CHARS]
        points[pid] = {"status": status, "outcome": outcome if status == CallNoteItem.DISCUSSED else ""}
    others = [str(t).strip()[:120] for t in raw.get("other_topics") or [] if str(t).strip()][:MAX_OTHER_TOPICS]
    return {"doc_name": name[:200], "points": points, "other_topics": others}
