"""Version history for a workflow's (or page's) render code.

**Why.** A workflow's render code lives in one ``workflow_render_code`` LabsRecord that every
save used to overwrite in place. A bad save (an agent's patch, a template sync, a typo in
the editor) destroyed the only copy of what was there before, and the web editor reset the
version counter to 1 on every save, so the MCP tools' optimistic-concurrency check was
comparing against a number that meant nothing. Template workflows already had append-only
versions (``template_workflows.py``); ordinary workflows and pages had none.

**Shape.** Two record types in experiment ``workflow``, both in the workflow's own scope:

* ``workflow_render_code`` -- the HEAD, as before: what the runner reads. Its ``version`` is
  the number of the version it holds, and it carries that version's ``sha256``.
* ``workflow_render_code_version`` -- one immutable record per save: ``definition_id``,
  ``number``, ``component_code``, ``sha256``, ``bytes``, ``author``, ``created_at``,
  ``note`` (why), ``source`` (which path wrote it) and ``restores_version`` (a rollback).

A save appends the version first and then moves the head, so a failure part way leaves the
history ahead of the head, never a head with no history. A workflow saved before history
existed gets its current code recorded as a ``baseline`` version on its first save, so the
code that was live is never lost to the first edit after this change.

**Concurrency.** ``expected_version`` is checked against the head before anything is
written; a stale save is refused (``RenderCodeVersionConflict``), never silently applied.
LabsRecords have no row lock, so two saves in the same instant can both pass the check:
both are kept in the history, and the later one is the head. That is the same guarantee
template publishing gives.

**Rollback** is a new version that copies an old one (``restores_version`` says which);
history only grows.

Version records carry no ``labs_record_id`` parent, so deleting a workflow does not cascade
into them: a deleted workflow's history stays as a second backup beside
``DeletedWorkflowBackup``.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime

VERSION_TYPE = "workflow_render_code_version"

#: Where a version came from. Free text is accepted; these are the ones labs writes.
SOURCES = (
    "web",  # the run page's editor (save_render_code_api)
    "mcp:workflow_update_render_code",
    "mcp:workflow_patch_render_code",
    "mcp:workflow_create",
    "rollback",
    "template_sync",
    "baseline",  # the code that was live when history began
    "page",  # personal pages and HQ project pages
    "seed",  # synthetic data, template instantiation, clones
)

#: The longest note kept.
MAX_NOTE = 500


class RenderCodeVersionConflict(Exception):
    """The head is not at the version the caller read: re-read and retry."""

    def __init__(self, current: int, expected: int):
        self.current = current
        self.expected = expected
        super().__init__(f"render_code is at version {current}, not {expected}; re-read and retry")


class RenderCodeVersionNotFound(LookupError):
    pass


def sha256_of(code: str) -> str:
    return hashlib.sha256((code or "").encode("utf-8")).hexdigest()


def now_iso() -> str:
    return datetime.now(UTC).isoformat()


def clean_note(note) -> str:
    return str(note or "").strip()[:MAX_NOTE]


def version_data(
    *,
    definition_id: int,
    number: int,
    code: str,
    author: str | None,
    note: str = "",
    source: str = "",
    restores_version: int | None = None,
    created_at: str | None = None,
) -> dict:
    """The data of one version record."""
    return {
        "definition_id": definition_id,
        "number": int(number),
        "component_code": code,
        "sha256": sha256_of(code),
        "bytes": len((code or "").encode("utf-8")),
        "author": author or "",
        "created_at": created_at or now_iso(),
        "note": clean_note(note),
        "source": str(source or "")[:80],
        "restores_version": restores_version,
    }


def describe(record, *, with_code: bool = False) -> dict:
    """A version record as the APIs return it (code only when asked for)."""
    d = dict(getattr(record, "data", None) or {})
    out = {
        "number": int(d.get("number") or 0),
        "sha256": d.get("sha256") or sha256_of(d.get("component_code") or ""),
        "bytes": d.get("bytes"),
        "author": d.get("author") or "",
        "created_at": d.get("created_at") or "",
        "note": d.get("note") or "",
        "source": d.get("source") or "",
        "restores_version": d.get("restores_version"),
        "record_id": getattr(record, "id", None),
    }
    if with_code:
        out["component_code"] = d.get("component_code") or ""
    return out


def next_number(head_version: int | None, history_numbers) -> int:
    """One past the highest number anywhere: the head's or the history's.

    Both, because the web editor used to reset the head to 1 on every save, so a head's
    number alone can be behind versions already recorded.
    """
    return max([int(head_version or 0), *(int(n or 0) for n in history_numbers)] or [0]) + 1


def author_of(user) -> str:
    """A user's name for the history: username, else ''. Never raises."""
    if user is None:
        return ""
    try:
        return str(getattr(user, "username", "") or "")
    except Exception:  # noqa: BLE001 -- an author is a label, never a reason a save fails
        return ""
