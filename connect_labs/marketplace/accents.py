"""Taking the accents off answers, so an English and a French form compare alike.

One place because every applicant's long answers go through it each time a round
page opens, so its cost grows with the round: testing each character in Python
was seconds of CPU on the largest one (2026-12-25).
"""

from __future__ import annotations

import unicodedata
from itertools import filterfalse


def strip_accents(text: str, form: str = "NFD") -> str:
    """`text` with its combining marks removed, after decomposing it by `form`."""
    # ASCII has nothing to decompose and no marks: most answers stop here.
    if text.isascii():
        return text
    return "".join(filterfalse(unicodedata.combining, unicodedata.normalize(form, text)))
