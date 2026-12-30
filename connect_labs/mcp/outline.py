"""A short form of a large tool answer: what is there and how big, for a caller that then asks for one part.

A tool may offer it itself (``summary`` on map_view_get and labs_config_get). For every tool that only reads, the
server does it when the answer is longer than the agent that asked can receive (``cut``), and the tool's
``answer_path`` argument (``tool_registry.ANSWER_PATH_PARAM``) reads one part (``part_at``)."""

from __future__ import annotations

import json
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

#: A part whose JSON is at most this long is given as it is.
KEEP_CHARS = 1_000
#: The part sizes tried in turn until the outline fits, so only the largest parts go when that is enough.
KEEP_STEPS = (16_000, 10_000, 5_000, KEEP_CHARS, 200, 50)
#: An object with more keys than this is counted, not listed.
MAX_KEYS = 60
#: The longest answer sent to an agent (``server._reads_as_agent``). Claude Code, which canopy's agents run on too,
#: refuses an MCP answer over 25,000 tokens by default (the agent gets the name of a saved file instead). JSON full
#: of ids and numbers runs at about 2.5 characters a token, and the text block repeats the answer as JSON inside
#: JSON, whose extra escapes add up to a fifth.
AGENT_ANSWER_CHARS = 50_000
#: ``answer_path`` for the whole answer however long it is.
WHOLE = "*"
#: The longest ``answer_path`` that is looked up.
MAX_PATH_CHARS = 1_000
#: A cut answer keeps this many of its ``notes``, each to this length: they say what the answer cannot be used for.
KEEP_NOTES, NOTE_CHARS = 5, 2_000

_most: ContextVar[int | None] = ContextVar("mcp_answer_most", default=None)


@contextmanager
def at_most(limit: int | None):
    """Tell the tool that runs inside how long an answer its caller can receive; None when any length will do."""
    token = _most.set(limit)
    try:
        yield
    finally:
        _most.reset(token)


def most() -> int | None:
    """The longest answer (``size``) this call's caller can receive, for a tool that can page or shorten its own
    answer better than an outline does. None for a script, a View, or a call that names an ``answer_path``."""
    return _most.get()


class _Omitted(dict):
    """The ``{omitted, items, chars}`` put in place of a part; its type tells it from stored data with those keys."""


def size(value: Any) -> int:
    """How long ``value`` is as an answer, in characters."""
    return len(json.dumps(value, default=str))


def outline(value: Any, keep: int = KEEP_CHARS) -> Any:
    """``value`` with each large list, text or many-keyed object replaced by ``{omitted, items, chars}``.

    An object keeps its keys, so the caller can see what to ask for."""
    chars = size(value)
    if chars <= keep:
        return value
    if isinstance(value, dict) and len(value) <= MAX_KEYS:
        return {k: outline(v, keep) for k, v in value.items()}
    return _omitted(value, chars)


def _omitted(value: Any, chars: int) -> Any:
    kind = {dict: "object", list: "list", tuple: "list", str: "text"}.get(type(value))
    return _Omitted(omitted=kind, items=len(value), chars=chars) if kind else value


def notes_of(answer: dict) -> dict:
    """``{"notes": …}`` with the answer's own notes, shortened to fit beside a cut answer or one part; else ``{}``."""
    notes = answer.get("notes")
    if not isinstance(notes, list) or not notes:
        return {}
    return {"notes": [str(n)[:NOTE_CHARS] for n in notes[:KEEP_NOTES]]}


def cut(answer: dict, tool: str, limit: int, within: str = "") -> dict:
    """``answer`` as it is when it fits ``limit`` characters, else its outline and how to read each part.

    ``within``: the ``answer_path`` this answer is already the part at (its ``value``)."""
    chars = size(answer)
    if chars <= limit:
        return answer
    notes = notes_of(answer)
    room = limit - 2_000 - size(notes)  # for what is said beside the outline
    example = ""
    for keep in KEEP_STEPS:
        short = {k: outline(v, keep) for k, v in answer.items()}
        if size(short) <= room:
            break
    else:
        short = {k: _omitted(v, size(v)) if size(v) > 50 else v for k, v in answer.items()}
        if size(short) > room:
            whole = _omitted(answer, chars)
            short = {"answer": whole}
            example = _first_omitted(whole)  # "answer" is not a key of the answer itself
    if not example:
        example = _first_omitted(short["value"], within) if within and "value" in short else _first_omitted(short)
    if notes:
        short["notes"] = notes["notes"]
    return {
        "answer_cut": {
            "chars": chars,
            "limit": limit,
            "how": (
                f"This answer is {chars:,} characters, more than you can receive at once, so each large part is "
                "shown only as {omitted, items, chars}. Do not work from this as if it were the whole answer. "
                f"To read a part, call {tool} again with the same arguments and `answer_path`: the keys from the "
                f"top of the whole answer joined by dots, and start:end for some of a list, object or text, e.g. "
                f"'{example}'. Each call runs the tool again, so give a query an ORDER BY before reading its rows in "
                f'parts. `answer_path: "{WHOLE}"` sends it whole (your client then saves it to a file).'
            ),
        },
        **short,
    }


def _first_omitted(short: Any, path: str = "") -> str:
    """The path of the first part left out of ``short``, with a slice that is likely to fit."""
    if not isinstance(short, dict):
        return ""
    if isinstance(short, _Omitted):
        fits = max(1, short["items"] * 30_000 // short["chars"])
        some = f"0:{min(short['items'], fits)}"
        return f"{path}.{some}" if path else some
    for key, value in short.items():
        found = _first_omitted(value, f"{path}.{key}" if path else str(key))
        if found:
            return found
    return ""


def part_at(value: Any, path: str) -> Any:
    """The part of ``value`` at dotted ``path``: object keys, list positions, and ``start:end`` for some of a list,
    an object or a text. Raises ``MCPToolError`` (NOT_FOUND) naming what is there."""
    from .tool_registry import MCPToolError

    if len(path) > MAX_PATH_CHARS:
        raise MCPToolError("NOT_FOUND", f"answer_path is over {MAX_PATH_CHARS} characters.")
    return _at(value, path.split("."), path)


def _at(value: Any, steps: list[str], path: str) -> Any:
    from .tool_registry import MCPToolError

    if not steps:
        return value
    missing = None
    # A key may hold dots itself: try the shortest run of steps that is a key, then longer ones.
    for n in range(1, len(steps) + 1):
        step = ".".join(steps[:n])
        if _has(value, step):
            try:
                return _at(_take(value, step), steps[n:], path)
            except MCPToolError as e:
                missing = missing or e
    raise missing or MCPToolError("NOT_FOUND", f"Nothing at {path}: no '{steps[0]}'. There: {_what_is_in(value)}.")


def _slice(step: str) -> slice | None:
    start, colon, end = step.partition(":")
    if not colon or not all(p == "" or p.isdecimal() for p in (start, end)):
        return None
    return slice(int(start) if start else None, int(end) if end else None)


def _has(value: Any, step: str) -> bool:
    if isinstance(value, dict) and step in value:
        return True
    if isinstance(value, dict | list | str) and _slice(step) is not None:
        return True
    return isinstance(value, list) and step.isdecimal() and int(step) < len(value)


def _take(value: Any, step: str) -> Any:
    if isinstance(value, dict):
        return value[step] if step in value else dict(list(value.items())[_slice(step)])
    some = _slice(step)
    return value[some] if some is not None else value[int(step)]


def _what_is_in(value: Any) -> str:
    if isinstance(value, dict):
        return ", ".join(sorted(map(str, value))[:MAX_KEYS]) or "no keys"
    if isinstance(value, list | str):
        return f"a {'list' if isinstance(value, list) else 'text'} of {len(value)}"
    return "no keys"
