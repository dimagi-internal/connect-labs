"""The per-worker briefing a coaching conversation starts from.

When "Start coaching" (a ``start_ocs_outreach`` action) runs on an indicator report,
each worker's conversation is opened with THEIR facts, read from the run's own
grading (``run_grading.py``) -- the same cells the report colours -- rather than the
action's one generic prompt. The text is a contract with the coaching bot, which
parses it (ACE builds that bot; the format is ACE's ``lib/coach-briefing.ts``
``renderBriefing``), so its shape is fixed:

    BRIEFING (system text — do not show to the worker)
    Programme: <registry display title, or the workflow's name>
    Worker: <worker display name, or username>
    Topics, most important first:
    1. <indicator label> [<INDICATOR_ID>] — <numerator> of <denominator> (<pct>%), band red
    2. ...
    Follow your conversation steps from the opening.

Topics are the worker's red indicators, then yellow ones, each in the registry's own
order -- only indicators the registry says make sense per worker
(``meta.flw_applicable`` not false). A worker with none has nothing to be coached on
and is skipped rather than sent a conversation about nothing.

Pure functions: no I/O, so the composition is tested on its own.
"""

from __future__ import annotations

import re
from typing import Any

HEADER = "BRIEFING (system text — do not show to the worker)"
FOOTER = "Follow your conversation steps from the opening."
NOTE_HEADER = "Programme team's note:"

#: How every briefing starts -- Labs' own (``render_briefing``) and ACE's ``renderBriefing``.
BRIEFING_PREFIX = "BRIEFING (system text"

#: The first message a briefed worker receives, sent VERBATIM (OCS ``message_text``).
#: The briefing never reaches the worker: it goes into the session's state
#: (``coach_briefing``), where the coaching bot's own prompt reads it. OCS sends a
#: ``prompt_text`` through a generic "write a reminder" LLM call outside the bot's
#: pipeline, which is how a raw briefing once reached a worker (OCS session
#: f931d8ea-4972-415f-a4a7-9c63f046c3b6, 2026-10-07).
OPENING = (
    "{hello} This is a short, friendly check-in about how your work has been going. "
    "Is now a good time to talk for a few minutes?"
)

#: The bands a coach raises, most urgent first.
COACHABLE_BANDS = ("red", "yellow")

#: Why a worker is left out of a coaching run, said to the person confirming it.
SKIP_NOTHING_OFF_TARGET = "nothing off target"
SKIP_NOT_GRADED = "not graded on this run"
SKIP_NONE_CHOSEN = "none of the chosen metrics has a figure"


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and v == v


def _order(measures: list[dict]) -> dict[str, tuple]:
    """Each indicator's place in the registry: its declared ``order``, else its position."""
    out = {}
    for pos, m in enumerate(measures):
        ind = m.get("indicator") or m.get("id")
        if ind and ind not in out:
            order = m.get("order")
            out[ind] = (float(order) if _is_num(order) else float(pos), pos)
    return out


def coachable_topics(payload: dict, cells: dict) -> list[dict]:
    """A worker's topics from their graded ``cells`` (``byFLW[].ind``): red, then
    yellow, each in registry order, ``flw_applicable`` indicators only."""
    measures = [m for m in payload.get("cMeasures") or [] if m.get("indicator") or m.get("id")]
    by_id = {(m.get("indicator") or m.get("id")): m for m in measures}
    order = _order(measures)
    topics = []
    for ind, cell in (cells or {}).items():
        meta = by_id.get(ind)
        if meta is None or meta.get("flw_applicable") is False:
            continue
        band = (cell or {}).get("band")
        if band not in COACHABLE_BANDS:
            continue
        topics.append(_topic(ind, meta, cell))
    topics.sort(key=lambda t: (COACHABLE_BANDS.index(t["band"]), order.get(t["key"], (float("inf"), 0))))
    return topics


def chosen_topics(payload: dict, cells: dict, keys) -> list[dict]:
    """The topics a person CHOSE for a worker: the indicators in ``keys`` (the
    "Audit bot conversation" picker's ticked metrics), whatever their band -- so a PM can
    point the coach at one metric, or at an on-target verification figure -- and only
    those. ``flw_applicable`` indicators the worker has a figure for; red, then yellow,
    then the rest, each in registry order. A key the run does not grade is ignored."""
    wanted = {str(k) for k in keys or [] if k}
    measures = [m for m in payload.get("cMeasures") or [] if m.get("indicator") or m.get("id")]
    by_id = {(m.get("indicator") or m.get("id")): m for m in measures}
    order = _order(measures)
    topics = []
    for ind, cell in (cells or {}).items():
        meta = by_id.get(ind)
        if ind not in wanted or meta is None or meta.get("flw_applicable") is False or not cell:
            continue
        if not (_is_num(cell.get("value")) or _is_num(cell.get("numerator"))):
            continue
        topic = _topic(ind, meta, cell)
        topic["band"] = topic.get("band") or "none"
        topics.append(topic)

    def rank(t):
        b = t["band"]
        return COACHABLE_BANDS.index(b) if b in COACHABLE_BANDS else len(COACHABLE_BANDS)

    topics.sort(key=lambda t: (rank(t), order.get(t["key"], (float("inf"), 0))))
    return topics


def _topic(ind: str, meta: dict, cell: dict) -> dict:
    unit = meta.get("unit") or ""
    value, n = cell.get("value"), cell.get("n")
    topic: dict[str, Any] = {
        "key": ind,
        "label": meta.get("label") or meta.get("title") or ind,
        "band": cell.get("band"),
        "unit": unit,
    }
    if _is_num(cell.get("numerator")) and _is_num(cell.get("denominator")):
        # A cell that carries its own counts: use them as they are.
        topic["numerator"], topic["denominator"] = int(round(cell["numerator"])), int(round(cell["denominator"]))
        if cell["denominator"]:
            topic["pct"] = 100.0 * cell["numerator"] / cell["denominator"]
    elif unit == "%" and _is_num(value) and _is_num(n) and n:
        # A rate cell is a FRACTION over `n` cases (semantic/snapshot.py:grade).
        topic["numerator"], topic["denominator"] = int(round(value * n)), int(n)
        topic["pct"] = 100.0 * value
    elif _is_num(value):
        topic["value"] = value
    return topic


def topic_figure(t: dict) -> str:
    """A topic's figure as the briefing words it: ``5 of 12 (42%)``, ``1.5 visits``."""
    if "numerator" in t:
        fig = f"{t['numerator']} of {t['denominator']}"
        return fig + (f" ({round(t['pct'])}%)" if "pct" in t else "")
    if "value" in t:
        v = t["value"]
        shown = str(int(round(v))) if abs(v - round(v)) < 1e-9 else f"{v:.1f}"
        unit = t.get("unit") or ""
        return shown + ("" if unit in ("", "n") else unit if unit == "%" else f" {unit}")
    if t.get("figure"):
        # A topic read back from a briefing (``topics_from_briefing``) keeps its words.
        return t["figure"]
    return "figure not given"


def render_briefing(*, programme: str, worker: str, topics: list[dict], note: str | None = None) -> str:
    """The briefing text, in the shape the coaching bot parses."""
    lines = [HEADER, f"Programme: {programme}", f"Worker: {worker}", "Topics, most important first:"]
    for i, t in enumerate(topics, 1):
        lines.append(f"{i}. {t['label']} [{t['key']}] — {topic_figure(t)}, band {t['band']}")
    lines.append(FOOTER)
    if note and note.strip():
        lines += [NOTE_HEADER, note.strip()]
    return "\n".join(lines)


def fit_briefing(*, programme: str, worker: str, topics: list[dict], note: str | None, limit: int) -> tuple[str, list]:
    """``render_briefing`` within ``limit`` characters, dropping the least important
    topics first (never the first). Returns the text and the topics it kept."""
    kept = list(topics)
    text = render_briefing(programme=programme, worker=worker, topics=kept, note=note)
    while len(text) > limit and len(kept) > 1:
        kept.pop()
        text = render_briefing(programme=programme, worker=worker, topics=kept, note=note)
    return text, kept


def is_briefing(text: str | None) -> bool:
    """Whether a conversation's prompt is a coaching briefing (rather than free
    instructions for some other bot, which keep OCS's ``prompt_text`` path)."""
    return bool(text) and text.lstrip().startswith(BRIEFING_PREFIX)


def _briefing_worker(text: str) -> str:
    for line in text.splitlines():
        if line.startswith("Worker:"):
            return line[len("Worker:") :].strip()
    return ""


#: A stand-in for a name ("Worker 7", "FLW 12"): a role and a number, never a person's name.
_PLACEHOLDER_NAME = re.compile(
    r"^(worker|flw|chw|chv|cha|user|agent|staff|member|enumerator|volunteer)\s*#?\d+$", re.I
)


def first_name(worker: str | None) -> str:
    """What to call a worker: the first word of their name, or "" when the name is a
    username or code (one word with a digit or an underscore) or a stand-in for a name
    ("Worker 7": synthetic and unnamed workers), rather than a person's."""
    worker = (worker or "").strip()
    looks_like_code = bool(worker) and " " not in worker and bool(re.search(r"[\d_]", worker))
    if not worker or looks_like_code or _PLACEHOLDER_NAME.match(worker):
        return ""
    return worker.split()[0]


def opening_message(briefing: str) -> str:
    """The fixed first message for a briefed worker: greeted by first name, or with
    no name when the ``Worker:`` line is a username or code (``first_name``)."""
    first = first_name(_briefing_worker(briefing))
    hello = f"Hello {first}!" if first else "Hello!"
    return OPENING.format(hello=hello)


def briefing_worker(briefing: str) -> str:
    """The ``Worker:`` line of a briefing: the name the briefing calls the worker."""
    return _briefing_worker(briefing)


#: How the confirm dialog names each band to the supervisor reading it.
BAND_WORDS = {"red": "off target", "yellow": "on watch", "green": "on target", "none": "not banded"}

_TOPIC_LINE = re.compile(
    r"^\d+\.\s+(?P<label>.*?)\s+\[(?P<key>[^\]]+)\]\s+—\s+(?P<figure>.*),\s+band\s+(?P<band>\S+)\s*$"
)
_COUNT_FIGURE = re.compile(r"^(?P<num>\d+) of (?P<den>\d+)(?: \((?P<pct>\d+)%\))?$")
_TOPICS_HEADER = "Topics, most important first:"


def topics_from_briefing(briefing: str) -> list[dict]:
    """The topics a briefing names, read back from its text, in the shape
    ``coachable_topics`` gives them (``key``, ``label``, ``band``, and ``numerator`` /
    ``denominator`` / ``pct`` when the figure is a count, else ``figure``).

    The briefing text is what the coach receives, after ``fit_briefing`` dropped what
    did not fit, so reading the topics from it is how anything shown beside the
    conversation (``coach_image.py``) is guaranteed to cover exactly those topics.
    Only the topic section is read: a programme note cannot add one."""
    topics, inside = [], False
    for line in (briefing or "").splitlines():
        line = line.strip()
        if line == _TOPICS_HEADER:
            inside = True
            continue
        if not inside:
            continue
        if line == FOOTER or line == NOTE_HEADER:
            break
        m = _TOPIC_LINE.match(line)
        if not m:
            continue
        topic: dict[str, Any] = {"key": m["key"], "label": m["label"], "band": m["band"]}
        count = _COUNT_FIGURE.match(m["figure"].strip())
        if count:
            topic["numerator"], topic["denominator"] = int(count["num"]), int(count["den"])
            if count["pct"] is not None:
                topic["pct"] = float(count["pct"])
        else:
            topic["figure"] = m["figure"].strip()
        topics.append(topic)
    return topics


def briefing_summary(briefing: str) -> dict:
    """A briefing as the person confirming it reads it: one line per topic, in plain
    words (no indicator ids, no band codes, no instructions to the bot), plus the
    programme team's note. Display only -- the text sent to the bot is unchanged."""
    topics, note, in_note = [], [], False
    for line in briefing.splitlines():
        if in_note:
            note.append(line)
            continue
        if line.strip() == NOTE_HEADER:
            in_note = True
            continue
        m = _TOPIC_LINE.match(line.strip())
        if m:
            band = m["band"]
            topics.append(
                {"label": m["label"], "figure": m["figure"], "band": band, "status": BAND_WORDS.get(band, band)}
            )
    out: dict[str, Any] = {"topics": topics}
    if "\n".join(note).strip():
        out["note"] = "\n".join(note).strip()
    return out


def programme_name(payload: dict, definition) -> str:
    """What the briefing calls the programme: the registry's display title, else the
    workflow's own name."""
    title = (payload.get("display") or {}).get("title")
    if isinstance(title, str) and title.strip():
        return title.strip()
    return (getattr(definition, "name", None) or "").strip() or "this programme"
