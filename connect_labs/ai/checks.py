"""Try each AI call as it is set up now, for Labs Admin › AI calls and a scheduled task.

Each asks a small question of the same kind (text, structured, image, stream) through `calls`, with
the same route, model and limits, and checks the answer. Every input is invented here.
"""

from __future__ import annotations

import struct
import time
import zlib
from concurrent.futures import ThreadPoolExecutor

from django.db import connection
from pydantic import BaseModel, Field

from connect_labs.ai import calls


class Verdict(BaseModel):
    score: int = Field(ge=1, le=10)
    reason: str = Field(description="At most 15 words.")


def red_square(side: int = 64) -> bytes:
    """A plain red PNG."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    rows = (b"\x00" + b"\xff\x00\x00" * side) * side
    header = struct.pack(">IIBBBBB", side, side, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")


def _text(use, via):
    said = calls.run(use, "What is 17 + 25? Reply with the number only.", via=via)
    return "42" in said, said


def _structured(use, via):
    prompt = "Score this invented proposal for clarity: 'We will train 40 workers in 3 months.'"
    said = calls.run(use, prompt, output=Verdict, instructions="You score proposals from 1 to 10.", via=via)
    return bool(said.reason), f"{said.score}: {said.reason}"


def _image(use, via):
    said = calls.run(use, "What colour is this square? One word.", image=red_square(), via=via)
    return "red" in said.lower(), said


def _stream(use, via):
    began, first, pieces = time.monotonic(), None, []
    for piece in calls.stream(use, "Count from 1 to 20 in words, separated by commas.", via=via):
        first = first or time.monotonic() - began
        pieces.append(piece)
    return "twenty" in "".join(pieces).lower(), f"{len(pieces)} pieces, the first after {first or 0:.2f}s"


KINDS = {"text": _text, "structured": _structured, "image": _image, "stream": _stream}


def check(use: str, via: str = "") -> dict:
    """Try `use` (by `via`, or as it is set up); a failure is an answer, not an exception."""
    via = via or calls.choice(use)
    began = time.monotonic()
    try:
        passed, said = KINDS[calls.USES[use].kind](use, via)
    except Exception as exc:  # noqa: BLE001
        passed, said = False, f"{type(exc).__name__}: {exc}"
    return {
        "use": use,
        "via": via,
        "passed": passed,
        "said": said[:300],
        "seconds": round(time.monotonic() - began, 2),
    }


def check_all() -> list[dict]:
    """Every use, three at a time."""
    with ThreadPoolExecutor(3) as pool:
        return list(pool.map(_check_and_close, calls.USES))


def _check_and_close(use: str) -> dict:
    try:
        return check(use)
    finally:
        connection.close()  # a pool thread's own, which nothing else would close
