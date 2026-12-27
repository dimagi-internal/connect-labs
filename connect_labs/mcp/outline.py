"""A short form of a large tool answer: what is there and how big, for a caller that then asks for one part."""

from __future__ import annotations

import json
from typing import Any

#: A part whose JSON is at most this long is given as it is.
KEEP_CHARS = 1_000
#: An object with more keys than this is counted, not listed.
MAX_KEYS = 60


def outline(value: Any) -> Any:
    """``value`` with each large list, text or many-keyed object replaced by ``{omitted, items, chars}``.

    An object keeps its keys, so the caller can see what to ask for."""
    chars = len(json.dumps(value, default=str))
    if chars <= KEEP_CHARS:
        return value
    if isinstance(value, dict) and len(value) <= MAX_KEYS:
        return {k: outline(v) for k, v in value.items()}
    kind = {dict: "object", list: "list", str: "text"}.get(type(value), type(value).__name__)
    return {"omitted": kind, "items": len(value), "chars": chars}
