"""The types a form's nodes have, and how a value goes into a node of each: as commcare-core does it.

A value reaches a node in one of two ways:

* `read`: from text (the form's starting values, ``setvalue``, a person's answer). The text must be one
  of the type's, or it is refused;
* `computed`: from an expression (``calculate``). commcare-core stores what the expression gave: a
  number as a number, true as ``1``, and text as it is, whatever the node's type.

Both give ``(text, value)``: what the submission says, and what the form's own logic sees there.
"""

from __future__ import annotations

import math
import re
from datetime import datetime, tzinfo
from typing import Any

from . import xpath
from . import xpath_lib as lib

_KINDS = {
    "string": "xsd:string", "int": "xsd:int", "integer": "xsd:int", "long": "xsd:long", "decimal": "xsd:decimal",
    "double": "xsd:decimal", "float": "xsd:decimal", "date": "xsd:date", "dateTime": "xsd:dateTime",
    "time": "xsd:time", "boolean": "xsd:boolean", "geopoint": "geopoint", "barcode": "barcode", "binary": "binary",
    "listItem": "select1", "select1": "select1", "listItems": "select", "select": "select",
}  # fmt: skip
#: Types commcare-core keeps as plain text. An answer still has to look like one.
_TEXT_FORMS = {
    "gYear": (r"-?\d{4,}", "a year (YYYY)"),
    "gYearMonth": (r"-?\d{4,}-(0[1-9]|1[0-2])", "a month (YYYY-MM)"),
    "gMonth": (r"--(0[1-9]|1[0-2])", "a month (--MM)"),
    "gMonthDay": (r"--(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])", "a day of a month (--MM-DD)"),
    "gDay": (r"---(0[1-9]|[12]\d|3[01])", "a day (---DD)"),
    "hexBinary": (r"([0-9a-fA-F]{2})*", "hexadecimal text"),
    "base64Binary": (r"(?:[A-Za-z0-9+/]\s?){0,}={0,2}", "base64 text"),
    "anyURI": (r"\S+", "a web address"),
}
KINDS = {"", *_KINDS.values(), *_TEXT_FORMS}

WHOLE_RE = re.compile(r"[+-]?[0-9]+")
NUMBER_RE = re.compile(r"[+-]?([0-9]+\.?[0-9]*|\.[0-9]+)([eE][+-]?[0-9]+)?")
CLOCK_RE = re.compile(r"([01]?\d|2[0-3]):[0-5]\d(:[0-5]\d(\.\d{1,3})?)?", re.ASCII)


def kind(bind_type: str | None) -> str | None:
    """A bind's type (``xsd:int``, ``int``, ``geopoint``) as the name used here; None if it isn't one."""
    name = (bind_type or "").rpartition(":")[2]
    return "" if not name else _KINDS.get(name) or (name if name in _TEXT_FORMS else None)


def _whole(text: str, bits: int) -> int:
    if not WHOLE_RE.fullmatch(text):
        raise ValueError("A whole number is needed.")
    n = int(text)
    if not -(2**bits) <= n < 2**bits:
        raise ValueError("This number is too large.")
    return n


def instant(d: datetime) -> str:
    return f"{lib.iso_day(d)}T{lib.iso_clock(d)}{lib.zone_suffix(d)}"


def read(text: str, kind: str, tz: tzinfo) -> tuple[str, Any]:
    """`text` in a node of `kind`. Raises ValueError, saying what is needed, when it isn't one."""
    if text == "":
        return "", None
    if kind == "xsd:int":
        n = _whole(text, 31)
        return str(n), float(n)
    if kind == "xsd:long":
        n = _whole(text, 63)
        return str(n), float(n)
    if kind == "xsd:decimal":
        x = float(text) if NUMBER_RE.fullmatch(text) else math.inf
        if math.isinf(x):
            raise ValueError("A number is needed.")
        return lib.java_double(x), x
    if kind == "xsd:date":
        d = None if "T" in text or ":" in text else lib.parse_datetime(text, tz)
        if d is None:
            raise ValueError("A date is needed (YYYY-MM-DD).")
        return lib.iso_day(d), lib.midnight(d)
    if kind == "xsd:dateTime":
        d = lib.parse_datetime(text, tz)
        if d is None:
            raise ValueError("A date and time is needed (YYYY-MM-DDTHH:MM).")
        return instant(d), d
    if kind == "xsd:time":
        if not CLOCK_RE.fullmatch(text):
            raise ValueError("A time is needed (HH:MM).")
        clock = lib.iso_clock(lib.parse_time(text, tz))
        return clock, clock
    if kind == "xsd:boolean":
        if text not in ("true", "false", "1", "0"):
            raise ValueError("Yes or no (true or false) is needed.")
        yes = text in ("true", "1")
        return "1" if yes else "0", yes
    if kind == "geopoint":
        try:
            point = lib.format_geopoint(lib.parse_geopoint(text))
        except ValueError:
            raise ValueError("A place is needed (latitude longitude).") from None
        return point, point
    if kind == "select":
        text = " ".join(text.split())
    return text, text


def read_answer(text: str, kind: str, tz: tzinfo) -> tuple[str, Any]:
    """`read`, for a person's answer: stricter where commcare-core would take something no Web Apps
    question gives, and exact about the moment a date and time names."""
    if kind == "xsd:date" and len(text) not in (0, 10):
        raise ValueError("A date is needed (YYYY-MM-DD).")
    if kind == "xsd:dateTime" and text:
        try:
            d = datetime.fromisoformat(text) if len(text) > 10 else None
        except ValueError:
            d = None
        if d is None:
            raise ValueError("A date and time is needed (YYYY-MM-DDTHH:MM).")
        d = lib.to_millis(d.replace(tzinfo=tz) if d.tzinfo is None else d.astimezone(tz))
        return instant(d), d
    if kind == "geopoint" and text:
        if not 2 <= len(text.split()) <= 4 or not all(NUMBER_RE.fullmatch(p) for p in text.split()):
            raise ValueError("A place is needed (latitude longitude).")
        lat, lng, *_ = map(float, text.split())
        if not (-90 <= lat <= 90 and -180 <= lng <= 180):
            raise ValueError("This place isn't on the map (latitude -90 to 90, longitude -180 to 180).")
    if kind in _TEXT_FORMS and text:
        pattern, needed = _TEXT_FORMS[kind]
        if not re.fullmatch(pattern, text, re.ASCII):
            raise ValueError(f"This answer has to be {needed}.")
    return read(text, kind, tz)


def computed(value: Any, kind: str) -> tuple[str, Any]:
    """What an expression gave, in a node of `kind` (``Recalculate.wrapData``)."""
    value = xpath.unpack(value)
    if value == "" and isinstance(value, str) or isinstance(value, float) and math.isnan(value):
        return "", None
    if isinstance(value, lib.Json) or not isinstance(value, (bool, float, str, datetime)):
        raise xpath.EvalError("The form's logic gives a value a question can't hold.")
    if kind == "xsd:boolean":
        yes = xpath.to_bool(value)
        return "1" if yes else "0", yes
    if isinstance(value, bool):
        return ("1", "1") if value else ("0", "0")
    if isinstance(value, float):
        whole = max(-(2**63), min(2**63 - 1, int(max(-1e19, min(1e19, value)))))
        if kind == "xsd:int":
            n = lib.java_int(value)
            return str(n), float(n)
        if kind == "xsd:long" or abs(value - whole) < 1e-9:
            return str(whole), float(whole)
        return lib.java_double(value), value
    if isinstance(value, datetime):
        if kind == "xsd:dateTime":
            return instant(value), value
        if kind == "xsd:time":
            return lib.iso_clock(value), lib.iso_clock(value)
        return lib.iso_day(value), lib.midnight(value)
    return value, value
