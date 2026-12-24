"""The parts of CommCare's XPath functions that aren't about paths: Java's regular expressions, dates and
other calendars, points and polygons, JSON, checksums, short ids and encryption.

Each follows commcare-core's own code (``org.commcare.modern.util``, ``org.javarosa.core``,
``org.commcare.util``). ``tests/fixtures/xpath_core.json`` holds what commcare-core gave for a set of
calls to every function; ``tests/test_xpath.py`` checks this module against it.

Nothing here imports Django or HQ. A `FunctionError` is a call commcare-core refuses too.
"""

from __future__ import annotations

import base64
import binascii
import functools
import json
import math
import os
import re
import sys
import unicodedata
from datetime import datetime, timedelta, tzinfo
from decimal import Decimal
from pathlib import Path


class FunctionError(ValueError):
    """The call fails in commcare-core as well."""


class UnsupportedPattern(ValueError):
    """A regular expression this module can't carry over to Python's engine exactly."""


# ---------------------------------------------------------------------------
# Numbers as Java prints and casts them
# ---------------------------------------------------------------------------

INT_MAX, INT_MIN = 2**31 - 1, -(2**31)


def java_double(x: float) -> str:
    """``Double.toString``: ``1.5``, ``1.0E21``, ``1.0E-4``."""
    if math.isnan(x):
        return "NaN"
    if math.isinf(x):
        return "Infinity" if x > 0 else "-Infinity"
    if x == 0:
        return "-0.0" if math.copysign(1, x) < 0 else "0.0"
    sign, digits, exponent = Decimal(repr(x)).as_tuple()
    digits = "".join(map(str, digits)).rstrip("0") or "0"
    exponent += len(Decimal(repr(x)).as_tuple().digits) - len(digits)
    point = len(digits) + exponent  # digits before the decimal point
    if 1e-3 <= abs(x) < 1e7:
        if point <= 0:
            out = "0." + "0" * -point + digits
        elif point >= len(digits):
            out = digits + "0" * (point - len(digits)) + ".0"
        else:
            out = digits[:point] + "." + digits[point:]
    else:
        out = f"{digits[0]}.{digits[1:] or '0'}E{point - 1}"
    return ("-" if sign else "") + out


def java_int(x: float) -> int:
    """``Double.intValue``: NaN is 0, and a value out of range is the nearest end of it."""
    if math.isnan(x):
        return 0
    if x >= INT_MAX:
        return INT_MAX
    if x <= INT_MIN:
        return INT_MIN
    return int(x)


def split_on_spaces(text: str) -> list[str]:
    if text == "":
        return []
    parts = re.split(" +", text)
    while parts and parts[-1] == "":
        parts.pop()
    return parts


# ---------------------------------------------------------------------------
# Dates (DateUtils). A "Date" is an aware datetime in the session's time zone, in milliseconds.
# ---------------------------------------------------------------------------

MONTHS = ("January February March April May June July August September October November December").split()
DAYS = "Sunday Monday Tuesday Wednesday Thursday Friday Saturday".split()
EPOCH_ORDINAL = datetime(1970, 1, 1).toordinal()


def midnight(d: datetime) -> datetime:
    return d.replace(hour=0, minute=0, second=0, microsecond=0)


def to_millis(d: datetime) -> datetime:
    return d.replace(microsecond=d.microsecond // 1000 * 1000)


def days_since_epoch(d: datetime) -> int:
    return d.toordinal() - EPOCH_ORDINAL


def fractional_days(d: datetime) -> float:
    return days_since_epoch(d) + (d - midnight(d)) / timedelta(days=1)


def date_from_days(days: int, tz: tzinfo) -> datetime:
    try:
        d = datetime.fromordinal(EPOCH_ORDINAL + days)
    except (ValueError, OverflowError):
        raise FunctionError("The date is out of range.") from None
    return d.replace(tzinfo=tz)


def _java_split(text: str, sep: str) -> list[str]:
    parts = text.split(sep)
    while len(parts) > 1 and parts[-1] == "":
        parts.pop()
    return parts


def _parse_int(text: str) -> int | None:
    return int(text) if re.fullmatch(r"[+-]?\d+", text) else None


def _parse_day(text: str) -> tuple[int, int, int] | None:
    pieces = [_parse_int(p) for p in _java_split(text, "-")]
    if len(pieces) != 3 or None in pieces:
        return None
    try:
        datetime(*pieces)
    except ValueError:
        return None
    return tuple(pieces)


def _parse_clock(text: str, day: tuple[int, int, int], tz: tzinfo):
    """``(hour, minute, second, ms)`` in `tz`. With an offset the clock is converted; the day isn't
    (commcare-core keeps the day as written)."""
    if not text:
        return None
    offset = None
    if text[-1] == "Z":
        text, offset = text[:-1], 0
    elif "+" in text or "-" in text:
        sign = 1
        pieces = _java_split(text, "+")
        if len(pieces) == 1:
            pieces, sign = _java_split(text, "-"), -1
        if len(pieces) < 2:
            return None
        text, zone = pieces[0], _java_split(pieces[1], ":")
        hours, minutes = _parse_int(zone[0]), _parse_int(zone[1]) if len(zone) > 1 else 0
        if hours is None or minutes is None:
            return None
        offset = sign * (hours * 60 + minutes)
    pieces = _java_split(text, ":")
    if len(pieces) not in (2, 3):
        return None
    hour, minute, second, ms = _parse_int(pieces[0]), _parse_int(pieces[1]), 0, 0
    if hour is None or minute is None:
        return None
    if len(pieces) == 3:
        m = re.match(r"[\d.]*", pieces[2])
        try:
            seconds = float(m.group())
        except ValueError:
            return None
        second = int(seconds)
        ms = int(1000.0 * (seconds - second))
    if not (0 <= hour <= 23 and 0 <= minute <= 59 and 0 <= second <= 59):
        return None
    if offset is None:
        return hour, minute, second, ms
    from datetime import timezone

    try:
        utc = datetime(*day, hour, minute, second, ms * 1000, tzinfo=timezone.utc) - timedelta(minutes=offset)
        here = utc.astimezone(tz)
    except (ValueError, OverflowError):
        return None
    return here.hour, here.minute, here.second, here.microsecond // 1000


def parse_datetime(text: str, tz: tzinfo) -> datetime | None:
    """``DateUtils.parseDateTime``: ``Y-M-D``, or that and ``T`` and a time."""
    day_text, has_time, clock_text = text.partition("T")
    day = _parse_day(day_text)
    if day is None:
        return None
    clock = (0, 0, 0, 0)
    if has_time:
        clock = _parse_clock(clock_text, day, tz)
        if clock is None:
            return None
    return datetime(*day, *clock[:3], clock[3] * 1000, tzinfo=tz)


def parse_time(text: str, tz: tzinfo) -> datetime | None:
    clock = _parse_clock(text, (1970, 1, 1), tz)
    return None if clock is None else datetime(1970, 1, 1, *clock[:3], clock[3] * 1000, tzinfo=tz)


def iso_day(d: datetime) -> str:
    return f"{d.year}-{d.month:02d}-{d.day:02d}"


def iso_clock(d: datetime) -> str:
    return f"{d.hour:02d}:{d.minute:02d}:{d.second:02d}.{d.microsecond // 1000:03d}"


def zone_suffix(d: datetime) -> str:
    minutes = int(d.utcoffset().total_seconds() // 60)
    if minutes == 0:
        return "Z"
    hours, rest = divmod(abs(minutes), 60)
    return ("+" if minutes > 0 else "-") + f"{hours:02d}" + (f":{rest:02d}" if rest else "")


def _zone_escape(d: datetime) -> str:
    """``%Z`` (DateUtils.getOffsetInStandardFormat), which drops the sign of an offset under an hour."""
    minutes = int(d.utcoffset().total_seconds() / 60)
    hours, rest = divmod(abs(minutes), 60)
    out = "Z" if hours == 0 else ("+" if minutes > 0 else "-") + f"{hours:02d}"
    return out + (f":{rest:02d}" if rest else "")


def format_date(d: datetime, fmt: str) -> str:
    return _format(fmt, d.year, d.month, d.day, d, (d.toordinal() % 7), MONTHS, [m[:3] for m in MONTHS])


def _format(fmt, year, month, day, clock, weekday, months, short_months) -> str:
    out, i = [], 0
    while i < len(fmt):
        c = fmt[i]
        i += 1
        if c != "%":
            out.append(c)
            continue
        if i >= len(fmt):
            raise FunctionError("The date format ends with %.")
        c = fmt[i]
        i += 1
        if c in "Aaw" and weekday is None:
            raise FunctionError("This calendar has no day of the week.")
        if c == "%":
            out.append("%")
        elif c == "Y":
            out.append(f"{year:04d}")
        elif c == "y":
            out.append(f"{year:04d}"[2:])
        elif c == "m":
            out.append(f"{month:02d}")
        elif c == "n":
            out.append(str(month))
        elif c == "B":
            out.append(months[month - 1])
        elif c == "b":
            out.append(short_months[month - 1])
        elif c == "d":
            out.append(f"{day:02d}")
        elif c == "e":
            out.append(str(day))
        elif c == "H":
            out.append(f"{clock.hour if clock else 0:02d}")
        elif c == "h":
            out.append(str(clock.hour if clock else 0))
        elif c == "M":
            out.append(f"{clock.minute if clock else 0:02d}")
        elif c == "S":
            out.append(f"{clock.second if clock else 0:02d}")
        elif c == "3":
            out.append(f"{clock.microsecond // 1000 if clock else 0:03d}")
        elif c == "A":
            out.append(DAYS[weekday])
        elif c == "a":
            out.append(DAYS[weekday][:3])
        elif c == "w":
            out.append(str(weekday))
        elif c == "Z":
            out.append(_zone_escape(clock) if clock else "Z")
        else:
            raise FunctionError(f"The date format has an escape CommCare doesn't know: %{c}.")
    return "".join(out)


# -- other calendars --------------------------------------------------------

ETHIOPIAN_MONTHS = (
    "Mäskäräm T’ïk’ïmt Hïdar Tahsas T’ïr Yäkatit Mägabit Miyaziya Gïnbot Säne Hämle Nähäse P’agume"
).split()
NEPALI_MONTHS = "Baishakh Jestha Ashadh Shrawan Bhadra Ashwin Kartik Mangsir Poush Magh Falgun Chaitra".split()
#: Days in each month of the Nepali years 1970 to 2090, as the number over 29.
NEPALI_YEARS = (
    "223222101011 223231101011 232321110011 132321110102 223122101011 223312101011 232321110012 "
    "232322010102 223222101011 223321101011 232321110012 222322011011 223222101011 223321101011 "
    "232321110012 222322011011 223222101011 232321101011 232321110012 222322101011 223222101011 "
    "232321101011 232321110102 222322101011 223222101011 232321110011 232321110102 223222101011 "
    "223222101011 232321110012 132321110102 223222101011 223321101011 232321110012 132321110102 "
    "223222101011 223321101011 232321110012 222322011002 223222101011 223321101011 232321110012 "
    "222322011011 223222101011 223321101011 232321110012 222322011011 223222101011 232321101011 "
    "232321110102 222322101011 223222101011 232321110011 232321110102 222322101011 223222101011 "
    "232321110012 132321110102 223222101011 223231101011 232321110012 132321110102 223222101011 "
    "223321101011 232321110012 132322011002 223222101011 223321101011 232321110012 222322011011 "
    "223222101011 223321101011 232321110012 222322011011 223222101011 232321101011 232321110012 "
    "222322101011 223222101011 232321110011 232321110102 222322101011 223222101011 232321110011 "
    "232321110102 223222101011 223231101011 232321110012 132321110102 223222101011 223321101011 "
    "232321110012 132322010102 223222101011 223321101011 232321110012 222322011002 223222101011 "
    "223321101011 232321110012 222322011011 223222101011 232321101011 232321110012 222322101011 "
    "223222101011 232321110011 232321110102 222322101011 223222101011 232321110011 232321110102 "
    "223222101011 223222101011 232321110012 132321110102 223222101011 223322101011 232321110012 "
    "132321110102 223222101011 "
).split()
NEPALI_FIRST_YEAR = 1970


def _nepali_days(year: int) -> list[int]:
    return [29 + int(c) for c in NEPALI_YEARS[year - NEPALI_FIRST_YEAR]]


#: 1 January 1970 is 17 Poush 2026 in the Nepali calendar; days are counted from 1 Baishakh 1970.
NEPALI_EPOCH = sum(sum(_nepali_days(y)) for y in range(NEPALI_FIRST_YEAR, 2026)) + sum(_nepali_days(2026)[:8]) + 16


def format_date_for_calendar(d: datetime, calendar, fmt: str | None) -> str:
    fmt = "%e %B %Y" if fmt is None else fmt
    if calendar == "ethiopian":
        days = d.toordinal() + 1721425 - 1723856
        cycles, r = divmod(days, 1461)
        n = r % 365 + 365 * (r // 1460)
        year, month, day = 4 * cycles + r // 365 - r // 1460, n // 30 + 1, n % 30 + 1
        return _format(fmt, year, month, day, None, None, ETHIOPIAN_MONTHS, ETHIOPIAN_MONTHS)
    if calendar == "nepali":
        left = NEPALI_EPOCH + days_since_epoch(d)
        if left >= 0:
            for year in range(NEPALI_FIRST_YEAR, NEPALI_FIRST_YEAR + len(NEPALI_YEARS)):
                for month, length in enumerate(_nepali_days(year), start=1):
                    if left < length:
                        return _format(fmt, year, month, left + 1, None, None, NEPALI_MONTHS, NEPALI_MONTHS)
                    left -= length
        raise FunctionError("The date is outside the Nepali calendar CommCare holds.")
    raise FunctionError(f"CommCare has no calendar {calendar!r}.")


# ---------------------------------------------------------------------------
# Regular expressions: Java's, run by Python
# ---------------------------------------------------------------------------

_LINE = "\n\r\u0085\u2028\u2029"
_MAX = sys.maxunicode
_POSIX = {
    "Lower": "a-z", "Upper": "A-Z", "ASCII": "\0-\x7f", "Alpha": "A-Za-z", "Digit": "0-9", "Alnum": "A-Za-z0-9",
    "Punct": "!-/:-@[-`{-~", "Graph": "!-~", "Print": " -~", "Blank": "  \t\t", "Cntrl": "\0-\x1f\x7f-\x7f",
    "XDigit": "0-9A-Fa-f", "Space": "\t-\r  ",
}  # fmt: skip
#: The other names Java has for some of its binary properties.
_ALSO = {"WHITESPACE": "WHITE_SPACE", "HEXDIGIT": "HEX_DIGIT", "JOINCONTROL": "JOIN_CONTROL",
         "NONCHARACTERCODEPOINT": "NONCHARACTER_CODE_POINT"}  # fmt: skip
#: How many ways a lookbehind may be written out, one for each width it can have.
_MAX_WIDTHS = 500


def _normal(ranges) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    for lo, hi in sorted(ranges):
        if out and lo <= out[-1][1] + 1:
            out[-1] = (out[-1][0], max(hi, out[-1][1]))
        else:
            out.append((lo, hi))
    return out


def _negate(ranges) -> list[tuple[int, int]]:
    out, at = [], 0
    for lo, hi in _normal(ranges):
        if lo > at:
            out.append((at, lo - 1))
        at = hi + 1
    if at <= _MAX:
        out.append((at, _MAX))
    return out


def _intersect(a, b):
    return _negate(_negate(a) + _negate(b))


def _spans(text: str) -> list[tuple[int, int]]:
    return [(ord(m[0]), ord(m[-1])) for m in re.findall(r".-.|(?s:.)", text, re.S)]


@functools.cache
def _java() -> dict[str, dict[str, str]]:
    """The characters of Java's own scripts, blocks, categories and classes, as Java wrote them."""
    return json.loads((Path(__file__).parent / "java_unicode.json").read_text())


@functools.cache
def _chars(section: str, name: str) -> list[tuple[int, int]]:
    text = _java()[section][name]
    if text.startswith("="):  # the same characters as another
        return _chars(*text[1:].split("/", 1))
    return [(int(a, 16), int(b or a, 16)) for a, _, b in (p.partition("-") for p in text.split())]


@functools.cache
def _plain_names(section: str) -> dict[str, str]:
    return {re.sub(r"[ _\-]", "", name).upper(): name for name in _java()[section]}


def _named(section: str, name: str) -> list[tuple[int, int]] | None:
    found = _plain_names(section).get(re.sub(r"[ _\-]", "", name).upper())
    return None if found is None else _chars(section, found)


def _script(name: str) -> list[tuple[int, int]] | None:
    short = "short script names"
    return _chars("scripts", name.upper()) if name.upper() in _java()["scripts"] else (
        _chars(short, name.upper()) if name.upper() in _java()[short] else None)  # fmt: skip


def _category(name: str) -> list[tuple[int, int]] | None:
    all_ = _java()["categories"]
    if name in all_:
        return _chars("categories", name)
    if name == "LC":
        return _normal(_chars("categories", "Lu") + _chars("categories", "Ll") + _chars("categories", "Lt"))
    if name in ("LD", "L1", "all"):
        return {
            "LD": lambda: _chars("methods", "LetterOrDigit"),
            "L1": lambda: [(0, 0xFF)],
            "all": lambda: [(0, _MAX)],
        }[name]()
    parts = [_chars("categories", c) for c in all_ if len(name) == 1 and c[0] == name]
    return _normal(x for p in parts for x in p) if parts else None


def _property(name: str, flags: frozenset = frozenset()) -> list[tuple[int, int]]:
    """The characters of ``\\p{name}``. Under ``(?i)``, a class of small letters or of capitals takes both."""
    found = None
    unicode = "U" in flags
    if "i" in flags:
        if name in ("Lower", "Upper") and not unicode:
            return _spans(_POSIX["Alpha"])
        if name in ("Lu", "Ll", "Lt"):
            return _category("LC")
        if name in ("Lower", "Upper", "javaLowerCase", "javaUpperCase", "javaTitleCase") or (
                name[:2] == "Is" and name[2:].upper() in ("LOWERCASE", "UPPERCASE", "TITLECASE")):  # fmt: skip
            return _normal(
                [*_chars("binary", "LOWERCASE"), *_chars("binary", "UPPERCASE"), *_chars("binary", "TITLECASE")]
            )
    key, eq, value = name.partition("=")
    if eq:
        key = key.lower()
        if key in ("script", "sc"):
            found = _script(value)
        elif key in ("block", "blk"):
            found = _named("blocks", value)
        elif key in ("general_category", "gc"):
            found = _category(value)
    elif name.startswith("In"):
        found = _named("blocks", name[2:])
    elif name.startswith("Is"):
        prop = _ALSO.get(name[2:].upper(), name[2:].upper())
        found = _chars("binary", prop) if prop in _java()["binary"] else _category(name[2:]) or _script(name[2:])
    elif name.startswith("java"):
        found = _chars("methods", name[4:]) if name[4:] in _java()["methods"] else None
    elif name in _POSIX:
        found = _chars("unicode", name) if unicode else _spans(_POSIX[name])
    else:
        found = _category(name)
    if found is None:
        raise FunctionError(f"There is no character family {name!r}.")
    return found


_SHORT = {
    "d": [(48, 57)], "w": _spans("0-9A-Z_a-z"), "s": _spans("\t-\r  "), "v": _spans("\n-\r\x85\x85\u2028-\u2029"),
    "h": _spans("  \t\t\xa0\xa0\u1680\u1680\u180e\u180e\u2000-\u200a\u202f\u202f\u205f\u205f\u3000\u3000"),
}  # fmt: skip
_CONTROL = {"t": 9, "n": 10, "r": 13, "f": 12, "a": 7, "e": 27}


def _set(ranges) -> str:
    if not ranges:
        return "(?!)"
    return (
        "[" + "".join(re.escape(chr(lo)) + ("" if lo == hi else "-" + re.escape(chr(hi))) for lo, hi in ranges) + "]"
    )


@functools.cache
def _cases() -> dict[int, list[int]]:
    """The characters ``(?iu)`` takes as one: those with the same small letter for their capital."""
    out: dict[int, list[int]] = {}
    for c in range(_MAX + 1):
        up = chr(c).upper()
        low = (up if len(up) == 1 else chr(c)).lower()
        out.setdefault(ord(low[0]) if len(low) == 1 or low == "i\u0307" else c, []).append(c)
    return {c: same for same in out.values() if len(same) > 1 for c in same}


def _any_case(ranges, flags: frozenset) -> list[tuple[int, int]]:
    """`ranges` and, under ``(?i)``, the same letters in the other case: A to Z only, unless ``(?u)``."""
    if "i" not in flags:
        return ranges
    if "u" in flags:
        if len(ranges) == 1 and ranges[0] == (0xDF, 0xDF):
            return ranges  # Java's own exception: ß has no capital, though ẞ has a small letter
        return _normal([*ranges, *((x, x) for c, same in _cases().items() if _holds(ranges, c) for x in same)])
    small = _intersect(ranges, [(97, 122)])
    large = _intersect(ranges, [(65, 90)])
    return _normal([*ranges, *((a - 32, b - 32) for a, b in small), *((a + 32, b + 32) for a, b in large)])


def _holds(ranges, c: int) -> bool:
    return any(lo <= c <= hi for lo, hi in ranges)


@functools.cache
def _boundary(unicode: bool, negate: bool) -> str:
    """``\\b``: Java counts every letter and digit as part of a word, and a mark on one."""
    if unicode:
        word = _set(_chars("unicode", "w"))
        before, after = f"(?<={word})", f"(?={word})"
    else:
        base = _chars("methods", "LetterOrDigit")
        word, base, mark = _set(_normal([*base, (95, 95)])), _set(base), _set(_chars("categories", "Mn"))
        marked = "|".join(f"(?<={base}{mark * n})" for n in range(4))
        before = f"(?:(?<={word})|" + "|".join(f"(?<={base}{mark * n})" for n in range(1, 5)) + ")"
        after = f"(?:(?={word})|(?={mark})(?:{marked}))"
    both, neither = f"{before}{after}", f"(?!{before})(?!{after})"
    return f"(?:{both}|{neither})" if negate else f"(?!{both}|{neither})"


class _JavaPattern:
    """Rewrites one Java pattern as a Python one that matches the same text, or refuses it.

    Each part is a list of ways to write it. There is one, except inside a lookbehind: Python wants a
    fixed width there, so a part of varying width is written once for each width."""

    def __init__(self, pattern: str):
        self.p, self.i = pattern, 0
        self.groups = 0
        self.behind = self.depth = 0  # how many lookbehinds we are in, and groups inside the innermost
        self.unset: set[int] = set()  # groups inside a lookbehind, which aren't kept

    def translate(self) -> str:
        out = "|".join(self.alternatives(frozenset()))
        if self.i < len(self.p):
            raise FunctionError("Unmatched closing ')'.")
        return out

    def peek(self, n=1) -> str:
        return self.p[self.i : self.i + n]

    def take(self, n=1) -> str:
        out = self.p[self.i : self.i + n]
        if len(out) < n:
            raise FunctionError("The pattern ends too soon.")
        self.i += n
        return out

    def skip(self, flags: frozenset) -> None:
        """Under ``(?x)``: spaces, and a comment from # to the end of its line."""
        while "x" in flags and (c := self.peek()):
            if c in " \t\n\x0b\f\r":
                self.i += 1
            elif c == "#":
                ends = "\n" if "d" in flags else _LINE
                while self.peek() and self.peek() not in ends:
                    self.i += 1
            else:
                break

    @staticmethod
    def _each(parts: list[list[str]]) -> list[str]:
        """Every way to write a row of parts."""
        out = [""]
        for ways in parts:
            if len(out) * len(ways) > _MAX_WIDTHS:
                raise UnsupportedPattern("a lookbehind of too many widths")
            out = [a + b for a in out for b in ways]
        return out

    def alternatives(self, flags: frozenset) -> list[str]:
        """Up to the closing ``)`` or the end, one for each side of a ``|``. ``(?i)`` in the middle holds from
        there to the end of the group, over the ``|`` as well: each part is written for the flags it is under."""
        out: list[str] = []
        parts: list[list[str]] = []
        while True:
            self.skip(flags)
            if self.i >= len(self.p) or self.peek() == ")":
                break
            if self.peek() == "|":
                self.i += 1
                out += self._each(parts)
                parts = []
                continue
            m = re.compile(r"\(\?([a-zA-Z]*)(?:-([a-zA-Z]+))?\)").match(self.p, self.i)
            if m and (m.group(1) or m.group(2)):
                self.i = m.end()
                flags = self._flags(flags, m.group(1), m.group(2))
                continue
            parts.append(self.quantified(self.atom(flags), flags, first=not parts))
        return out + self._each(parts)

    @staticmethod
    def char(c: str, flags: frozenset) -> str:
        """One character, in either case under ``(?i)``."""
        ways = _any_case([(ord(c), ord(c))], flags)
        return re.escape(c) if ways == [(ord(c), ord(c))] else _set(ways)

    @staticmethod
    def _flags(flags: frozenset, on: str | None, off: str | None) -> frozenset:
        for f in (on or "") + (off or ""):
            if f not in "imsduxU":
                raise FunctionError("Unknown inline modifier.")
        out = (flags | set(on or "") | ({"u"} if "U" in (on or "") else set())) - set(off or "")
        return frozenset(out - {"u"} if "U" in (off or "") else out)

    def quantified(self, ways: list[str], flags: frozenset, first: bool = False) -> list[str]:
        """The part just written, as often as what follows says. `first`: it starts its alternative."""
        self.skip(flags)
        m = re.compile(r"(?:[*+?]|\{(\d+)(,?)(\d*)\})").match(self.p, self.i)
        if not m:
            if self.peek() == "{":
                raise FunctionError("A repetition count isn't valid.")
            return ways
        self.i = m.end()
        times = m.group()
        self.skip(flags)
        if (kind := self.peek()) and kind in "?+":
            self.i += 1
        else:
            kind = ""
        self.skip(flags)
        if self.peek() and self.peek() in "*+?":
            raise FunctionError("Dangling quantifier.")
        if m.group(1) is None:
            low, high = {"*": (0, None), "+": (1, None), "?": (0, 1)}[times]
        else:
            low = int(m.group(1))
            high = low if not m.group(2) else int(m.group(3)) if m.group(3) else None
            if high is not None and high < low:
                raise FunctionError("Illegal repetition range.")
        if not self.behind:
            return [w + times + kind for w in ways]
        if times != "?" and len(ways) > 1:
            raise FunctionError(
                "A lookbehind needs an obvious maximum length."
            )  # Java's own rule, for any repeated choice
        if high is None:
            if ways[0].startswith("(?:"):
                raise FunctionError("A lookbehind needs an obvious maximum length.")
            if not first or self.behind > 1 or self.depth:
                raise UnsupportedPattern("a lookbehind of any width")
            high = low  # what comes before the last of them makes no difference
        if kind == "+" and low != high:
            raise UnsupportedPattern("a possessive quantifier in a lookbehind")
        out: list[str] = []
        for n in range(low, high + 1):
            out += self._each([ways] * n)
            if len(out) > _MAX_WIDTHS:
                raise UnsupportedPattern("a lookbehind of too many widths")
        return list(dict.fromkeys(out))

    def atom(self, flags: frozenset) -> list[str]:
        c = self.take()
        if c == "(":
            return self.group(flags)
        if c == "[":
            return [_set(self.char_class(flags))]
        if c == "\\":
            return self.escape(flags)
        unix = "d" in flags
        if c == ".":
            return ["(?s:.)" if "s" in flags else r"[^\n]" if unix else f"[^{_LINE}]"]
        if c == "^":
            if "m" not in flags:
                return [r"\A"]
            return [r"(?:\A|(?<=\n)(?!\Z))" if unix else
                    r"(?:\A|(?<=[\n\u0085\u2028\u2029])(?!\Z)|(?<=\r)(?!\n|\Z))"]  # fmt: skip
        if c == "$":
            if "m" not in flags:
                return [self.at_end(flags)]
            return [r"(?:(?=\n)|\Z)" if unix else r"(?:(?<!\r)(?=\n)|(?=[\r\u0085\u2028\u2029])|\Z)"]
        if c in "*+?":
            raise FunctionError("Dangling quantifier.")
        if c == "{":
            raise FunctionError("Illegal repetition.")
        return [self.char(c, flags)]

    @staticmethod
    def at_end(flags: frozenset) -> str:
        return r"(?=\n?\Z)" if "d" in flags else r"(?=(?:\r\n|(?<!\r)\n|[\r\u0085\u2028\u2029])?\Z)"

    def group(self, flags: frozenset) -> list[str]:
        self.skip(flags)
        number, look, name = 0, "", ""
        inner = flags
        if self.peek() == "?":
            m = re.compile(
                r"\?(?:(?P<look>[:>=!]|<[=!])|<(?P<name>[A-Za-z][A-Za-z0-9]*)>"
                r"|(?P<on>[a-zA-Z]*)(?:-(?P<off>[a-zA-Z]+))?:)"
            ).match(self.p, self.i)
            if not m:
                raise FunctionError("Unknown group.")
            self.i = m.end()
            look, name = m.group("look") or "", m.group("name") or ""
            if not look and not name:
                inner = self._flags(flags, m.group("on"), m.group("off"))
                look = ":"
        if not look:
            self.groups += 1
            number = self.groups
        behind = look in ("<=", "<!")
        first, depth = self.groups, self.depth
        self.behind, self.depth = self.behind + behind, 0 if behind else depth + 1
        ways = self.alternatives(inner)
        self.behind, self.depth = self.behind - behind, depth
        if self.peek() != ")":
            raise FunctionError("Unclosed group.")
        self.i += 1
        if behind:
            ways = list(dict.fromkeys(ways))
            found = (
                "(?:" + "|".join(f"(?<={w})" for w in ways) + ")"
                if look == "<="
                else "".join(f"(?<!{w})" for w in ways)
            )
            if self.behind:
                return [found]
            # Java numbers the groups in there too: as many that never match keep the later numbers right.
            return [found + "(?:(?!)" + "()" * (self.groups - first) + ")?" if self.groups > first else found]
        if number and self.behind:
            self.unset.add(number)
            return [f"(?:{w})" for w in ways]
        if self.behind and look == ":":
            return [f"(?:{w})" for w in ways]
        head = f"(?P<{name}>" if name else "(" if number else f"(?{look}"
        return [head + "|".join(ways) + ")"]

    def escape(self, flags: frozenset) -> list[str]:
        c = self.peek()
        if c == "Q":
            end = self.p.find("\\E", self.i)
            text = self.p[self.i + 1 : end if end != -1 else len(self.p)]
            self.i = end + 2 if end != -1 else len(self.p)
            if len(text) > 1 and re.compile(r"[*+?{]").match(self.p, self.i):  # it repeats the last character
                return self._each([["".join(self.char(x, flags) for x in text[:-1])],
                                   self.quantified([self.char(text[-1], flags)], flags)])  # fmt: skip
            return ["".join(self.char(x, flags) for x in text)]
        if c == "E":
            self.i += 1
            return [""]
        if c and c in "123456789":
            digits = self.take()
            while self.peek().isdigit() and int(digits + self.peek()) <= self.groups:
                digits += self.take()
            if int(digits) > self.groups:
                return ["(?!)"]  # Java: a group that doesn't exist never matches
            if int(digits) in self.unset:
                raise UnsupportedPattern("a reference to a group in a lookbehind")
            return [self.again(f"\\{digits}", flags)]
        if c and c in "bB":
            self.i += 1
            if c == "b" and self.peek() == "{":
                raise UnsupportedPattern(r"\b{g}")
            return [_boundary("U" in flags, c == "B")]
        special = {"A": r"\A", "G": r"\A", "z": r"\Z", "Z": self.at_end(flags)}
        if c in special and c:
            self.i += 1
            return [special[c]]
        if c == "R":
            self.i += 1
            return ["\r\n", r"[\n-\r\u0085\u2028\u2029]"] if self.behind else [r"(?>\r\n|[\n-\r\u0085\u2028\u2029])"]
        if c == "k":
            m = re.compile(r"k<([A-Za-z][A-Za-z0-9]*)>").match(self.p, self.i)
            if not m:
                raise FunctionError("Unknown group name.")
            self.i = m.end()
            return [self.again(f"(?P={m.group(1)})", flags)]
        got = self.char_escape(flags)
        return [self.char(chr(got), flags) if isinstance(got, int) else _set(got)]

    @staticmethod
    def again(group: str, flags: frozenset) -> str:
        """What a group matched, once more."""
        return f"(?{'' if 'i' not in flags else 'iu' if 'u' in flags else 'ia'}:{group})"

    def char_escape(self, flags: frozenset) -> int | list[tuple[int, int]]:
        """An escape that stands for a character, or for a set of them. ``self.i`` is after the ``\\``."""
        c = self.take()
        if c.lower() in _SHORT:
            found = (
                _chars("unicode", c.lower()) if "U" in flags and c.lower() in _java()["unicode"] else _SHORT[c.lower()]
            )
            return found if c.islower() else _negate(found)
        if c in "pP":
            name = self.take()
            if name == "{":
                end = self.p.find("}", self.i)
                if end == -1:
                    raise FunctionError("Unclosed character family.")
                name, self.i = self.p[self.i : end], end + 1
            found = _property(name, flags)
            return _negate(found) if c == "P" else found
        if c in _CONTROL:
            return _CONTROL[c]
        if c == "c":
            return ord(self.take()) ^ 64
        if c == "0":
            m = re.compile(r"[0-3][0-7]{2}|[0-7]{1,2}").match(self.p, self.i)
            if not m:
                raise FunctionError("Illegal octal escape.")
            self.i = m.end()
            return int(m.group(), 8)
        if c in "xu":
            m = re.compile(
                r"\{([0-9a-fA-F]+)\}"
                if c == "x" and self.peek() == "{"
                else r"([0-9a-fA-F]{%d})" % (2 if c == "x" else 4)
            ).match(self.p, self.i)
            if not m or int(m.group(1), 16) > _MAX:
                raise FunctionError("Illegal hexadecimal escape.")
            self.i = m.end()
            return int(m.group(1), 16)
        if c == "N":
            m = re.compile(r"\{([^}]*)\}").match(self.p, self.i)
            try:
                found = ord(unicodedata.lookup(m.group(1)))
            except (AttributeError, KeyError):
                raise FunctionError("Unknown character name.") from None
            self.i = m.end()
            return found
        if c.isascii() and c.isalpha():
            if c == "X":
                raise UnsupportedPattern(r"\X")
            raise FunctionError("Illegal escape.")
        return ord(c)

    def char_class(self, flags: frozenset) -> list[tuple[int, int]]:
        """``[...]`` after its ``[``: ranges, escapes, nested classes (a union) and ``&&``."""
        self.skip(flags)
        negate = self.peek() == "^"
        if negate:
            self.i += 1
        result, now, first = None, [], True
        while True:
            self.skip(flags)
            c = self.take()
            if c == "]" and not (first and result is None):
                break
            first = False
            if c == "[":
                now += self.char_class(flags)
                continue
            if c == "&" and self.peek() == "&":
                while self.peek() == "&":
                    self.i += 1
                result = now if result is None else (_intersect(result, now) if now else result)
                now = []
                continue
            if c == "\\" and self.peek() == "Q":
                end = self.p.find("\\E", self.i)
                end = len(self.p) if end == -1 else end
                now += _any_case([(ord(x), ord(x)) for x in self.p[self.i + 1 : end]], flags)
                self.i = end + 2
                continue
            lo = self.char_escape(flags) if c == "\\" else ord(c)
            if isinstance(lo, list):
                now += lo
                continue
            hi = lo
            self.skip(flags)
            if self.peek() == "-":
                at, self.i = self.i, self.i + 1
                self.skip(flags)
                if self.peek() in ("]", "[", ""):
                    self.i = at
                else:
                    c = self.take()
                    hi = self.char_escape(flags) if c == "\\" else ord(c)
                    if isinstance(hi, list) or hi < lo:
                        raise FunctionError("Illegal character range.")
            now += _any_case([(lo, hi)], flags)
        if result is None:
            result = now
        elif now:
            result = _intersect(result, now)
        return _negate(result) if negate else _normal(result)


@functools.lru_cache(maxsize=2048)
def java_regex(pattern: str) -> re.Pattern:
    """A Java pattern as a Python one. `FunctionError` for a pattern Java refuses too,
    `UnsupportedPattern` for one only Java can run."""
    text = _JavaPattern(pattern).translate()
    try:
        return re.compile(text, re.ASCII)
    except re.error as exc:
        if "look-behind" in str(exc):
            raise UnsupportedPattern("a lookbehind of varying width") from None
        raise FunctionError(f"The regular expression {pattern!r} isn't valid.") from None


# ---------------------------------------------------------------------------
# Points and polygons (GeoPointUtils, PolygonUtils, org.gavaghan.geodesy on WGS84)
# ---------------------------------------------------------------------------

EARTH_RADIUS = 6371009.0
_A, _F = 6378137.0, 1.0 / 298.257223563
_B = (1.0 - _F) * _A


def parse_geopoint(text: str) -> list[float]:
    """``GeoPointData``: two to four numbers; altitude and accuracy are cut to two decimals."""
    parts = split_on_spaces(text)
    if len(parts) < 2:
        raise FunctionError("Fewer than two coordinates provided")
    if len(parts) > 4:
        raise FunctionError("More than four coordinates provided")
    try:
        values = [float(p) for p in parts]
    except ValueError:
        raise FunctionError("A location needs numbers only.") from None
    values += [0.0] * (4 - len(values))
    return values[:2] + [math.floor(v * 100) / 100 for v in values[2:]]


def format_geopoint(values: list[float]) -> str:
    return " ".join(java_double(v) for v in values)


def distance(a: str, b: str) -> float:
    lat1, lng1, lat2, lng2 = map(math.radians, parse_geopoint(a)[:2] + parse_geopoint(b)[:2])

    def hav(x):
        half = math.sin(x * 0.5)
        return half * half

    x = hav(lat1 - lat2) + hav(lng1 - lng2) * math.cos(lat1) * math.cos(lat2)
    return EARTH_RADIUS * (2 * math.asin(math.sqrt(x)))


def _check_point(lat: float, lng: float) -> tuple[float, float]:
    if not (-90 <= lat <= 90 and -180 <= lng <= 180):
        raise FunctionError("Invalid coordinates")
    return lat, lng


def parse_polygon(text: str) -> list[tuple[float, float]]:
    parts = _java_split(text, " ")
    if len(parts) % 2:
        raise FunctionError("A polygon needs pairs of coordinates.")
    try:
        numbers = [float(p) for p in parts]
    except ValueError:
        raise FunctionError("A polygon needs numbers only.") from None
    points = [_check_point(*numbers[i : i + 2]) for i in range(0, len(numbers), 2)]
    if len(points) > 2 and points[0] != points[-1]:
        points.append(points[0])
    if len(points) < 4:
        raise FunctionError("Polygon must have at least three distinct vertices.")
    return points


def _curve(start, end) -> tuple[float, float]:
    """Vincenty's inverse formula: ``(distance in metres, azimuth in degrees)``."""
    phi1, lambda1, phi2, lambda2 = map(math.radians, (*start, *end))
    ratio = (_A * _A - _B * _B) / (_B * _B)
    omega = lambda2 - lambda1
    u1, u2 = math.atan((1 - _F) * math.tan(phi1)), math.atan((1 - _F) * math.tan(phi2))
    sin1, cos1, sin2, cos2 = math.sin(u1), math.cos(u1), math.sin(u2), math.cos(u2)
    lam, big_a, sigma, delta, converged = omega, 0.0, 0.0, 0.0, False
    sin_lam = cos_lam = 0.0
    for i in range(20):
        before = lam
        sin_lam, cos_lam = math.sin(lam), math.cos(lam)
        sin2_sigma = (cos2 * sin_lam) ** 2 + (cos1 * sin2 - sin1 * cos2 * cos_lam) ** 2
        sin_sigma = math.sqrt(sin2_sigma)
        cos_sigma = sin1 * sin2 + cos1 * cos2 * cos_lam
        sigma = math.atan2(sin_sigma, cos_sigma)
        sin_alpha = 0.0 if sin2_sigma == 0 else cos1 * cos2 * sin_lam / sin_sigma
        cos2_alpha = math.cos(math.asin(sin_alpha)) ** 2
        cos_2m = 0.0 if cos2_alpha == 0 else cos_sigma - 2 * sin1 * sin2 / cos2_alpha
        uu = cos2_alpha * ratio
        big_a = 1 + uu / 16384 * (4096 + uu * (-768 + uu * (320 - 175 * uu)))
        big_b = uu / 1024 * (256 + uu * (-128 + uu * (74 - 47 * uu)))
        delta = (
            big_b
            * sin_sigma
            * (
                cos_2m
                + big_b
                / 4
                * (
                    cos_sigma * (-1 + 2 * cos_2m**2)
                    - big_b / 6 * cos_2m * (-3 + 4 * sin2_sigma) * (-3 + 4 * cos_2m**2)
                )
            )
        )
        c = _F / 16 * cos2_alpha * (4 + _F * (4 - 3 * cos2_alpha))
        lam = omega + (1 - c) * _F * sin_alpha * (
            sigma + c * sin_sigma * (cos_2m + c * cos_sigma * (-1 + 2 * cos_2m**2))
        )
        if i > 1 and (lam == before or abs((lam - before) / lam) < 1e-13):
            converged = True
            break
    metres = _B * big_a * (sigma - delta)
    if not converged:
        return metres, 180.0 if phi1 > phi2 else 0.0 if phi1 < phi2 else math.nan
    azimuth = math.degrees(math.atan2(cos2 * sin_lam, cos1 * sin2 - sin1 * cos2 * cos_lam))
    return metres, azimuth + 360 if azimuth < 0 else azimuth


def _travel(start, azimuth: float, metres: float) -> tuple[float, float]:
    """Vincenty's direct formula: where `metres` along `azimuth` from `start` ends."""
    phi1, alpha1 = math.radians(start[0]), math.radians(azimuth)
    cos_alpha1, sin_alpha1 = math.cos(alpha1), math.sin(alpha1)
    tan_u1 = (1 - _F) * math.tan(phi1)
    cos1 = 1 / math.sqrt(1 + tan_u1 * tan_u1)
    sin1 = tan_u1 * cos1
    sigma1 = math.atan2(tan_u1, cos_alpha1)
    sin_alpha = cos1 * sin_alpha1
    cos2_alpha = 1 - sin_alpha * sin_alpha
    uu = cos2_alpha * (_A * _A - _B * _B) / (_B * _B)
    big_a = 1 + uu / 16384 * (4096 + uu * (-768 + uu * (320 - 175 * uu)))
    big_b = uu / 1024 * (256 + uu * (-128 + uu * (74 - 47 * uu)))
    base = metres / (_B * big_a)
    sigma, before = base, 0.0
    for _ in range(100):
        cos_2m = math.cos(2 * sigma1 + sigma)
        sin_sigma, cos_sigma = math.sin(sigma), math.cos(sigma)
        delta = (
            big_b
            * sin_sigma
            * (
                cos_2m
                + big_b
                / 4
                * (
                    cos_sigma * (-1 + 2 * cos_2m**2)
                    - big_b / 6 * cos_2m * (-3 + 4 * sin_sigma**2) * (-3 + 4 * cos_2m**2)
                )
            )
        )
        before, sigma = sigma, base + delta
        if abs(sigma - before) < 1e-13:
            break
    cos_2m = math.cos(2 * sigma1 + sigma)
    sin_sigma, cos_sigma = math.sin(sigma), math.cos(sigma)
    phi2 = math.atan2(
        sin1 * cos_sigma + cos1 * sin_sigma * cos_alpha1,
        (1 - _F) * math.sqrt(sin_alpha**2 + (sin1 * sin_sigma - cos1 * cos_sigma * cos_alpha1) ** 2),
    )
    lam = math.atan2(sin_sigma * sin_alpha1, cos1 * cos_sigma - sin1 * sin_sigma * cos_alpha1)
    c = _F / 16 * cos2_alpha * (4 + _F * (4 - 3 * cos2_alpha))
    east = lam - (1 - c) * _F * sin_alpha * (sigma + c * sin_sigma * (cos_2m + c * cos_sigma * (-1 + 2 * cos_2m**2)))
    return math.degrees(phi2), math.degrees(math.radians(start[1]) + east)


def closest_point_on_polygon(point: str, polygon: str) -> str:
    corners = parse_polygon(polygon)
    p = _check_point(*parse_geopoint(point)[:2])
    best, closest = math.inf, None
    for i, a in enumerate(corners):
        b = corners[(i + 1) % len(corners)]
        at = a
        if a != b:
            length, azimuth = _curve(a, b)
            away, towards = _curve(a, p)
            along = away * math.cos(math.radians(towards - azimuth))
            if along > 0 or math.isnan(along):
                at = b if along >= length else _travel(a, azimuth, along)
        metres, _ = _curve(p, at)
        if metres < best:
            best, closest = metres, at
    if closest is None:
        raise FunctionError("The polygon has no closest point.")
    return f"{java_double(closest[0])} {java_double(closest[1])}"


def is_point_inside_polygon(point: str, polygon: str) -> bool:
    corners = parse_polygon(polygon)
    lat, lng = _check_point(*parse_geopoint(point)[:2])
    crossings = 0
    for i, (lat_a, lng_a) in enumerate(corners):
        lat_b, lng_b = corners[(i + 1) % len(corners)]
        if (lat, lng) in ((lat_a, lng_a), (lat_b, lng_b)):
            return True
        if (lat_a > lat) != (lat_b > lat) and lng < (lng_b - lng_a) * (lat - lat_a) / (lat_b - lat_a + 1e-10) + lng_a:
            crossings += 1
    return crossings % 2 == 1


# ---------------------------------------------------------------------------
# JSON (org.json, as json-property and json-object use it)
# ---------------------------------------------------------------------------


class Json(str):
    """What ``json-object()`` and ``json-array()`` return: a value only ``json-stringify()`` can print."""


def json_quote(text: str) -> str:
    out, before = ['"'], ""
    short = {"\b": "\\b", "\t": "\\t", "\n": "\\n", "\f": "\\f", "\r": "\\r", '"': '\\"', "\\": "\\\\"}
    for c in text:
        if c in short:
            out.append(short[c])
        elif c == "/" and before == "<":
            out.append("\\/")
        elif c < " " or "\x80" <= c < "\xa0" or "\u2000" <= c < "\u2100":
            out.append(f"\\u{ord(c):04x}")
        else:
            out.append(c)
        before = c
    return "".join(out) + '"'


def json_number(x: float) -> str:
    if math.isnan(x) or math.isinf(x):
        return "null"
    if x == int(x) and abs(x) <= 2**53:
        return str(int(x))
    text = java_double(x)
    return text.rstrip("0").rstrip(".") if "." in text and "E" not in text else text


def json_property(text: str, name: str) -> str:
    """The property's value when it's a string, else ``""`` (also for text that isn't an object)."""
    try:
        value = _LenientJson(text).object().get(name)
    except (FunctionError, IndexError, RecursionError):
        return ""
    return value if isinstance(value, str) else ""


class _LenientJson:
    """``org.json.JSONTokener``: it accepts unquoted and single-quoted text, ``;`` and a last comma."""

    def __init__(self, text: str):
        self.s, self.i = text, 0

    def next(self) -> str:
        """The next character that isn't blank, or ``""`` at the end."""
        while self.i < len(self.s) and self.s[self.i] <= " ":
            self.i += 1
        c = self.s[self.i : self.i + 1]
        self.i += 1
        return c

    def object(self) -> dict:
        if self.next() != "{":
            raise FunctionError("not an object")
        out: dict = {}
        while True:
            c = self.next()
            if c == "":
                raise FunctionError("unfinished")
            if c == "}":
                return out
            self.i -= 1
            key = self.value()
            key = key if isinstance(key, str) else str(key)
            if self.next() != ":":
                raise FunctionError("no ':'")
            value = self.value()
            if key in out:
                raise FunctionError("duplicate key")
            out[key] = value
            c = self.next()
            if c == "}":
                return out
            if not c or c not in ",;":
                raise FunctionError("no ','")
            if self.next() == "}":
                return out
            self.i -= 1

    def array(self) -> list:
        self.i += 1
        out: list = []
        if self.next() == "]":
            return out
        self.i -= 1
        while True:
            if self.next() == ",":
                self.i -= 1
                out.append(None)
            else:
                self.i -= 1
                out.append(self.value())
            c = self.next()
            if c == "]":
                return out
            if c != ",":
                raise FunctionError("no ','")
            if self.next() == "]":
                return out
            self.i -= 1

    def value(self):
        c = self.next()
        if c and c in "\"'":
            return self.string(c)
        self.i -= 1
        if c == "{":
            return self.object()
        if c == "[":
            return self.array()
        start = self.i
        while self.i < len(self.s) and self.s[self.i] >= " " and self.s[self.i] not in ',:]}/\\"[{;=#':
            self.i += 1
        text = self.s[start : self.i].strip()
        if not text:
            raise FunctionError("missing value")
        if text.lower() in ("true", "false", "null"):
            return {"true": True, "false": False, "null": None}[text.lower()]
        if re.fullmatch(r"-?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?", text):
            return float(text)
        return text

    def string(self, quote: str) -> str:
        out = []
        while True:
            c = self.s[self.i]
            self.i += 1
            if c in "\n\r\0":
                raise FunctionError("unfinished text")
            if c == quote:
                return "".join(out)
            if c == "\\":
                c = self.s[self.i]
                self.i += 1
                if c == "u":
                    m = re.compile(r"[0-9a-fA-F]{4}").match(self.s, self.i)
                    if not m:
                        raise FunctionError("bad escape")
                    c, self.i = chr(int(m.group(), 16)), m.end()
                elif c in "btnfr":
                    c = {"b": "\b", "t": "\t", "n": "\n", "f": "\f", "r": "\r"}[c]
                elif c not in "\"'\\/":
                    raise FunctionError("bad escape")
            out.append(c)


# ---------------------------------------------------------------------------
# Checksums, short ids, encryption
# ---------------------------------------------------------------------------

_VERHOEFF_OP = ("0123456789 1234067895 2340178956 3401289567 4012395678 "
                "5987604321 6598710432 7659821043 8765932104 9876543210").split()  # fmt: skip
_VERHOEFF_P = "0123456789 1576283094 5803796142 8916043527 9453126870 4286573901 2793806415 7046913258".split()


def checksum(algorithm: str, text: str) -> str:
    if algorithm != "verhoeff":
        raise FunctionError(f"CommCare has no checksum {algorithm!r}.")
    check = 0
    for i, c in enumerate(reversed(text), start=1):
        if not c.isdigit():
            raise FunctionError(f"checksum() takes digits, not {c!r}.")
        check = int(_VERHOEFF_OP[check][int(_VERHOEFF_P[i % 8][int(c)])])
    return "0432156789"[check]


def compress_id(number: int, growth: str, lead: str, body: str, body_digits: int) -> str:
    if not growth or not lead:
        raise FunctionError("id-compress() needs growth and lead symbols.")
    if set(growth) & set(lead):
        raise FunctionError("id-compress() needs growth and lead symbols that differ.")
    if number < 0 or body_digits < 0 or (body_digits and not body):
        raise FunctionError("id-compress() can't encode that.")
    size = len(body) ** body_digits * len(lead)
    extra = 0
    if number >= size:
        if len(growth) < 2:
            raise FunctionError("id-compress() can't encode that.")
        extra = int(math.floor(math.log(number // size) / math.log(len(growth)))) + 1
    symbols = [growth] * extra + [lead] + [body] * body_digits
    out = []
    for s in reversed(symbols):
        number, digit = divmod(number, len(s))
        out.append(s[digit])
    if number:
        raise FunctionError("id-compress() can't encode that.")
    return "".join(reversed(out))


def _aes(algorithm: str, key: str):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    if algorithm != "AES":
        raise FunctionError(f"CommCare has no encryption {algorithm!r}.")
    raw = _unbase64(key)
    if len(raw) != 32:
        raise FunctionError("An encryption key must be 256 bits long.")
    return AESGCM(raw)


def _unbase64(text: str) -> bytes:
    try:
        return base64.b64decode(re.sub(r"\s", "", text), validate=True)
    except (binascii.Error, ValueError):
        raise FunctionError("That isn't base 64.") from None


def encrypt_string(message: str, key: str, algorithm: str) -> str:
    cipher, iv = _aes(algorithm, key), os.urandom(12)
    return base64.b64encode(bytes([len(iv)]) + iv + cipher.encrypt(iv, message.encode(), None)).decode()


def decrypt_string(message: str, key: str, algorithm: str) -> str:
    from cryptography.exceptions import InvalidTag

    cipher, raw = _aes(algorithm, key), _unbase64(message)
    size = raw[0] if raw else 0
    try:
        return cipher.decrypt(raw[1 : 1 + size], raw[1 + size :], None).decode("utf-8", "replace")
    except (InvalidTag, ValueError):
        raise FunctionError("That message can't be decrypted with this key.") from None
