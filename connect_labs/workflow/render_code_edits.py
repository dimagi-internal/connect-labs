"""Find-and-replace edits to render code, so a small change need not send the whole file."""

from __future__ import annotations


def apply_edits(code: str, edits) -> str:
    """``code`` after ``edits`` (``[{"old", "new"}]``), applied in order: each ``old`` must match exactly once
    in the code the edits before it left. Raises ``ValueError`` naming the edit that cannot be applied."""
    for i, edit in enumerate(edits):
        old, new = edit.get("old"), edit.get("new")
        if not isinstance(old, str) or not isinstance(new, str) or not old:
            raise ValueError(f"edit {i}: needs non-empty 'old' and a 'new' string")
        hits = code.count(old)
        if hits != 1:
            raise ValueError(f"edit {i}: 'old' must match exactly once in the current code, matched {hits} times")
        code = code.replace(old, new)
    return code
