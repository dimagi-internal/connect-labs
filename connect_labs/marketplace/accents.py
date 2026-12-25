"""Take the accents off text, fast enough for every answer of a whole round.

A round page reads every applicant's open answers without their accents. Testing
each character in Python made that the page's largest cost (2.6 million steps a
load for 500 applicants). `str.translate` does the same work in C, and a table
that fills itself asks `unicodedata` about each character once per process.
"""

from __future__ import annotations

import unicodedata


class _DropCombining(dict):
    """Code point -> itself, or None (dropped) for a combining mark; filled as characters are met."""

    def __missing__(self, code: int):
        self[code] = kept = None if unicodedata.combining(chr(code)) else code
        return kept


_TABLE = _DropCombining()


def strip_accents(text: str, form: str = "NFKD") -> str:
    """`text` decomposed (`form`), without its combining marks."""
    if text.isascii():
        return text  # nothing to decompose, nothing to drop
    return unicodedata.normalize(form, text).translate(_TABLE)
