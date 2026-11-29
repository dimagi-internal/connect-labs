"""Formplayer's screens, rendered compactly for an agent (the MCP tools) and the journey check.

The browser player reads Formplayer's raw JSON in TypeScript (``static/connect_web/state.ts``
`screenFromNavigation`, ``tree.ts``); this is the minimal port of the same reading:

* a navigation answers a **menu** (``type: "commands"``), a **case list** (``type: "entities"``),
  a case search (``type: "query"``, not supported on the web yet), or a **form** (``session_id``
  and ``tree``);
* in a form tree, irrelevant questions are simply absent; ``datatype`` and ``control`` pick the
  widget (`widget_for`, the player's ``widgetFor``); select answers are 1-based choice numbers,
  multi-select a list of them.

Every rendering is plain data: no HTML, no token, no HQ username, domain or build id.
"""

from __future__ import annotations

import re
from typing import Any

from . import geo

# javarosa org.javarosa.core.model.Constants
CONTROL_IMAGE_CHOOSE = 10
CONTROL_AUDIO_CAPTURE = 12
CONTROL_VIDEO_CAPTURE = 13
CONTROL_DOCUMENT_UPLOAD = 14

#: What the web can't capture yet (the player shows these as such).
UNSUPPORTED_WIDGETS = ("signature", "audio", "video", "document", "unsupported")

#: How each widget's answer is written, for an agent.
ANSWER_HINTS = {
    "text": "text",
    "phone": "digits, as text",
    "int": "a whole number",
    "longint": "a whole number",
    "decimal": "a number",
    "date": '"YYYY-MM-DD"',
    "time": '"HH:MM"',
    "datetime": '"YYYY-MM-DDTHH:MM:SS+HH:MM"',
    "select": "a choice number (1-based) or its label",
    "dropdown": "a choice number (1-based) or its label",
    "combobox": "a choice number (1-based) or its label",
    "multiselect": "a list of choice numbers (1-based) or labels",
    "geo": "[latitude, longitude, altitude, accuracy]",
    "image": "not through MCP (photo upload)",
}

_MAX_TEXT = 500
#: A question's label is the form's content -- a learn module's whole lesson can be one label, and an
#: assessment asks about all of it -- so it is cut only far beyond what a screen shows.
_MAX_LABEL = 4000


def _text(value: Any, limit: int = _MAX_TEXT) -> str:
    text = "" if value is None else str(value)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _styles(node: dict) -> list[str]:
    raw = (node.get("style") or {}).get("raw") if isinstance(node.get("style"), dict) else None
    return str(raw).split() if raw else []


def _truthy(value) -> bool:
    return value is True or value == "true"


def _falsy(value) -> bool:
    return value is False or value == "false"


def widget_for(q: dict) -> str:
    """Which input a question gets (``tree.ts`` widgetFor)."""
    datatype = q.get("datatype")
    styles = _styles(q)
    if datatype == "info":
        return "label"
    if datatype in ("str", "barcode"):
        return "phone" if "numeric" in styles else "text"
    if datatype in ("int", "longint", "date", "time", "datetime", "geo", "multiselect"):
        return datatype
    if datatype == "float":
        return "decimal"
    if datatype == "select":
        if "combobox" in styles:
            return "combobox"
        if "minimal" in styles:
            return "dropdown"
        return "combobox" if len(q.get("choices") or []) > 30 else "select"
    if datatype == "binary":
        control = q.get("control")
        if control == CONTROL_IMAGE_CHOOSE:
            return "signature" if "signature" in styles else "image"
        return {
            CONTROL_AUDIO_CAPTURE: "audio",
            CONTROL_VIDEO_CAPTURE: "video",
            CONTROL_DOCUMENT_UPLOAD: "document",
        }.get(control, "unsupported")
    return "unsupported"


def is_required(q: dict) -> bool:
    return q.get("required") in (1, True)


def is_empty(answer: Any) -> bool:
    return answer is None or answer == "" or (isinstance(answer, list) and not answer)


# ---------------------------------------------------------------------------
# Form trees
# ---------------------------------------------------------------------------


def questions(tree: list | None) -> list[dict]:
    """Every question node in document order (groups and repeat instances walked into)."""
    out: list[dict] = []

    def walk(nodes):
        for node in nodes or []:
            if not isinstance(node, dict):
                continue
            if node.get("type") == "question":
                out.append(node)
            walk(node.get("children"))

    walk(tree)
    return out


def find(tree: list | None, ix: str) -> dict | None:
    for q in questions(tree):
        if q.get("ix") == ix:
            return q
    return None


def _choices(q: dict) -> list[dict] | None:
    choices = q.get("choices")
    if not isinstance(choices, list):
        return None
    return [{"value": i + 1, "label": _text(c, 200)} for i, c in enumerate(choices)]


def _render_question(q: dict, group: str) -> dict:
    widget = widget_for(q)
    out: dict[str, Any] = {
        "ix": q.get("ix"),
        "label": _text(q.get("caption_markdown") or q.get("caption"), _MAX_LABEL),
        "type": widget,
        "required": is_required(q),
    }
    if widget != "label":
        out["answer"] = q.get("answer")
        out["answer_format"] = ANSWER_HINTS.get(widget, "can't be answered on the web yet")
    if group:
        out["group"] = group
    choices = _choices(q)
    if choices is not None:
        out["choices"] = choices
    for key in ("hint", "help"):
        if q.get(key):
            out[key] = _text(q[key], 300)
    if widget in UNSUPPORTED_WIDGETS:
        out["unsupported"] = True
    return out


def render_tree(tree: list | None) -> tuple[list[dict], list[dict]]:
    """``(questions, repeats)``: each question with its ix, label, type, choices, required and answer;
    each repeat's "add another" (ix + label) and removable instances."""
    rendered: list[dict] = []
    repeats: list[dict] = []

    def walk(nodes, group: str):
        for node in nodes or []:
            if not isinstance(node, dict):
                continue
            kind = node.get("type")
            if kind == "question":
                rendered.append(_render_question(node, group))
            elif kind == "sub-group":
                caption = _text(node.get("caption"), 200)
                if _truthy(node.get("repeatable")) and _falsy(node.get("exists")):
                    repeats.append(
                        {"ix": node.get("ix"), "action": "add", "label": _text(node.get("add-choice") or "Add")}
                    )
                    continue
                if _truthy(node.get("repeatable")) and node.get("delete"):
                    repeats.append({"ix": node.get("ix"), "action": "delete", "label": caption})
                walk(node.get("children"), " / ".join(p for p in (group, caption) if p))
            elif node.get("children"):
                walk(node.get("children"), group)

    walk(tree, "")
    return rendered, repeats


def render_form(result: dict, *, errors: dict[str, str] | None = None) -> dict:
    """A form screen: its session id, title and questions (with any errors by ix)."""
    tree = result.get("tree") if isinstance(result.get("tree"), list) else []
    rendered, repeats = render_tree(tree)
    errors = dict(errors or {})
    for q in rendered:
        if q["ix"] in errors:
            q["error"] = errors[q["ix"]]
    missing = [q["ix"] for q in rendered if q["required"] and q["type"] != "label" and is_empty(q.get("answer"))]
    screen: dict[str, Any] = {
        "screen": "form",
        "session_id": result.get("session_id"),
        "title": _text(result.get("title") or "", 200),
        "breadcrumbs": [_text(b, 120) for b in (result.get("breadcrumbs") or [])],
        "questions": rendered,
        "required_unanswered": missing,
    }
    if repeats:
        screen["repeats"] = repeats
    if any(q.get("unsupported") and q["required"] for q in rendered):
        screen["note"] = "A required question here can't be captured on the web yet, so this form can't be submitted."
    return screen


# ---------------------------------------------------------------------------
# Navigation screens
# ---------------------------------------------------------------------------


def _notice(result: dict) -> str | None:
    notification = result.get("notification") if isinstance(result.get("notification"), dict) else {}
    message = notification.get("message")
    return _text(message, 300) if message else None


#: Vertices of a boundary's outer ring an agent is shown (the shape, not every survey point).
OUTLINE_VERTICES = 24


def _round(p) -> list[float]:
    return [round(p[0], 6), round(p[1], 6)]


def _row_geo(data: list, fields: dict) -> dict:
    """A case row's ``location`` [lat, lon] and ``boundary`` (center, outline, vertex count), if any."""
    out: dict[str, Any] = {}

    def cell(i):
        return data[i] if i is not None and i < len(data) else None

    point = geo.parse_point(cell(fields["location"]))
    if point:
        out["location"] = _round(point)
    polygons = geo.parse_boundary(cell(fields["boundary"]))
    if polygons:
        outer = polygons[0][0]
        boundary = {
            "center": _round(geo.ring_center(outer)),
            "vertices": len(outer) - 1,
            "outline": [_round(p) for p in geo.simplify(outer, OUTLINE_VERTICES)],
        }
        if len(polygons) > 1:
            boundary["polygons"] = len(polygons)
        if color := geo.parse_color(cell(fields["color"])):
            boundary["color"] = color
        out["boundary"] = boundary
    return out


def render_navigation(result: Any, requested: list[str]) -> dict:
    """A navigation result as an agent reads it. ``path`` is what to pass back to select next."""
    result = result if isinstance(result, dict) else {}
    path = [str(s) for s in result["selections"]] if isinstance(result.get("selections"), list) else list(requested)
    title = result.get("title") or ((result.get("breadcrumbs") or [""])[-1] if result.get("breadcrumbs") else "")
    if isinstance(result.get("session_id"), str) and isinstance(result.get("tree"), list):
        return {**render_form(result), "path": path}
    base: dict[str, Any] = {"path": path, "title": _text(title, 200)}
    if result.get("breadcrumbs"):
        base["breadcrumbs"] = [_text(b, 120) for b in result["breadcrumbs"]]
    if notice := _notice(result):
        base["notice"] = notice
    if result.get("type") == "commands":
        items = []
        for i, command in enumerate(result.get("commands") or []):
            item = {"select": str(command.get("index", i)), "label": _text(command.get("displayText"), 200)}
            if command.get("badgeText"):
                item["badge"] = _text(command["badgeText"], 40)
            items.append(item)
        return {"screen": "menu", **base, "items": items}
    if result.get("type") == "entities":
        headers = list(result.get("headers") or [])
        fields = geo.map_fields(result)
        # An empty header is a hidden column; a boundary or colour column is shown as `boundary`.
        shown = [i for i, h in enumerate(headers) if h and i not in (fields["boundary"], fields["color"])]
        rows = []
        for entity in result.get("entities") or []:
            data = entity.get("data") or []
            row = {
                "select": entity.get("id"),
                "values": {headers[i]: _text(data[i] if i < len(data) else "", 200) for i in shown},
            }
            row.update(_row_geo(data, fields))
            rows.append(row)
        screen = {
            "screen": "case_list",
            **base,
            "columns": [headers[i] for i in shown],
            "rows": rows,
            "actions": [
                {"select": f"action {i}", "label": _text(a.get("text") or "New", 200)}
                for i, a in enumerate(result.get("actions") or [])
            ],
            "page": int(result.get("currentPage") or 0),
            "page_count": int(result.get("pageCount") or 0),
        }
        if fields["location"] is not None or fields["boundary"] is not None:
            # The player shows this list on a map (List / Map toggle): say which columns it reads.
            screen["map"] = {
                name: headers[i] if i < len(headers) and headers[i] else f"column {i}"
                for name, i in (("location", fields["location"]), ("boundary", fields["boundary"]))
                if i is not None
            }
        if not rows and result.get("noItemsText"):
            screen["empty"] = _text(result["noItemsText"], 200)
        if result.get("isMultiSelect"):
            screen["note"] = "Choosing several cases at once isn't supported on the web yet; pick one."
        return screen
    if result.get("type") == "query":
        return {
            "screen": "unsupported",
            **base,
            "note": "This step searches for cases on the server, which Connect Web doesn't support yet.",
        }
    return {"screen": "unknown", **base, "note": "The form engine sent a screen Connect Web can't show."}


# ---------------------------------------------------------------------------
# Answers and submissions
# ---------------------------------------------------------------------------


def coerce_answer(q: dict | None, value: Any) -> Any:
    """An agent's answer as Formplayer takes it: a select's label becomes its 1-based number.

    Without the question (an unknown ix), the value is passed through for Formplayer to judge.
    """
    if q is None:
        return value
    widget = widget_for(q)
    choices = [str(c) for c in (q.get("choices") or [])]

    def ordinal(item):
        if isinstance(item, bool):
            return item
        if isinstance(item, int):
            return item
        if isinstance(item, str):
            text = item.strip()
            if re.fullmatch(r"\d{1,4}", text):
                return int(text)
            for i, label in enumerate(choices):
                if label.strip().lower() == text.lower():
                    return i + 1
        return item

    if widget in ("select", "dropdown", "combobox"):
        return ordinal(value) if value is not None else None
    if widget == "multiselect":
        if value is None:
            return None
        items = value if isinstance(value, list) else [value]
        return [ordinal(i) for i in items]
    return value


def render_submit(result: dict, tree: list | None) -> dict:
    """A ``submit-all`` result: success with HQ's message, or the errors by question."""
    status = result.get("status")
    if status == "success":
        return {
            "submitted": True,
            "message": _text(result.get("submitResponseMessage") or "Submitted."),
            "next": "Connect hears about the form from HQ within a minute or so; read "
            "connect_web_opportunity to see its progress move.",
        }
    out: dict[str, Any] = {"submitted": False, "status": status}
    if status == "validation-error":
        errors = {}
        for ix, error in (result.get("errors") or {}).items():
            q = find(tree, ix)
            kind = (error or {}).get("type") if isinstance(error, dict) else None
            errors[ix] = {
                "label": _text((q or {}).get("caption"), 200),
                "error": (
                    "An answer is required."
                    if kind == "required"
                    else _text((error or {}).get("reason") or "This answer is outside the allowed range.", 300)
                ),
            }
        out["errors"] = errors
        out["message"] = "Some answers need attention before this form can be submitted."
    else:
        out["message"] = _notice(result) or "CommCare HQ didn't accept the form; nothing was saved. Try again."
    return out
