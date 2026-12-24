"""Files a form is answered with: which an upload question takes, and what is stored.

The limits and types are the ones HQ and Web Apps have (``couchforms.const``, Formplayer's
``MediaValidator``). On top of them a file's content has to look like what its name says, and HQ is told
the type its name says, never the one the browser claims.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

#: The largest file, in bytes: what Web Apps takes.
MAX_FILE = 4_000_000
#: Most files with one submission, as in Formplayer.
MAX_FILES = 50
#: Everything one request may carry in files.
MAX_TOTAL = 40_000_000

#: What each kind of upload question takes, as HQ has it (``VALID_ATTACHMENT_FILE_EXTENSION_MAP``).
EXTENSIONS = {
    "image/*": ("jpg", "jpeg", "png"),
    "audio/*": ("3ga", "mp3", "wav", "amr", "qcp", "ogg"),
    "video/*": ("3gpp", "3gp", "3gp2", "3g2", "mp4", "mpg4", "mpeg4", "m4v", "mpg", "mpeg"),
    "application/*,text/*": ("docx", "msg", "pdf", "xlsx", "html", "rtf", "txt"),
}
SIGNATURE = (*EXTENSIONS["image/*"], "pdf")

_IMAGE = ("jpg", "jpeg", "png")
_BOXES = (b"ftyp", b"moov", b"mdat", b"free", b"skip", b"wide")
_OFFICE = "application/vnd.openxmlformats-officedocument."
_TYPES = {
    "jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "pdf": "application/pdf",
    "3ga": "audio/3gpp", "mp3": "audio/mpeg", "wav": "audio/wav", "amr": "audio/amr", "qcp": "audio/qcelp",
    "ogg": "audio/ogg", "3gpp": "video/3gpp", "3gp": "video/3gpp", "3gp2": "video/3gpp2", "3g2": "video/3gpp2",
    "mp4": "video/mp4", "mpg4": "video/mp4", "mpeg4": "video/mp4", "m4v": "video/mp4", "mpg": "video/mpeg",
    "mpeg": "video/mpeg", "docx": _OFFICE + "wordprocessingml.document", "xlsx": _OFFICE + "spreadsheetml.sheet",
    "msg": "application/vnd.ms-outlook", "rtf": "application/rtf", "txt": "text/plain",
    # HQ shows an attachment in its own pages' origin: a page someone uploads is shown as text, never run.
    "html": "text/plain",
}  # fmt: skip


@dataclass(eq=False)
class File:
    """One file of a request. `body` is whatever the `Source` stores."""

    name: str
    size: int
    head: bytes  # its first 1,024 bytes
    body: Any = None

    @property
    def extension(self) -> str:
        return self.name.rpartition(".")[2].lower() if "." in self.name else ""

    @property
    def content_type(self) -> str:
        return _TYPES[self.extension]


def accepted(media: str, signature: bool = False) -> tuple[str, ...]:
    """The extensions an upload question takes, by its ``mediatype``."""
    if signature and media.startswith("image/"):
        return SIGNATURE
    if media in EXTENSIONS:
        return EXTENSIONS[media]
    wanted = [m.strip().split("/")[0] for m in media.split(",") if m.strip()]
    found = [e for key, exts in EXTENSIONS.items() for e in exts if not wanted or key.split("/")[0] in wanted]
    return tuple(dict.fromkeys(found))


def _looks_like(ext: str, head: bytes) -> bool:
    if ext in _IMAGE:
        return head.startswith((b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n"))
    if ext == "pdf":
        return b"%PDF-" in head
    if ext in ("docx", "xlsx"):
        return head.startswith(b"PK\x03\x04")
    if ext == "msg":
        return head.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1")
    if ext == "rtf":
        return head.lstrip().startswith(b"{\\rt")
    if ext in ("txt", "html"):
        return b"\0" not in head or head.startswith((b"\xff\xfe", b"\xfe\xff"))
    # sound and video: phones give the same recording many names, so any known container will do
    return (
        head[4:8] in _BOXES
        or head.startswith((b"ID3", b"RIFF", b"OggS", b"#!AMR", b"\x00\x00\x01\xba", b"\x00\x00\x01\xb3"))
        or head[:1] == b"\xff"
        and len(head) > 1
        and head[1] & 0xE0 == 0xE0
    )


def check(file: File, extensions: tuple[str, ...]) -> None:
    """Raises ValueError, saying what is wrong, for a file the question doesn't take."""
    ext = file.extension
    if ext not in extensions:
        raise ValueError(f"This file isn't of a type this question takes ({', '.join(extensions)}).")
    if file.size == 0:
        raise ValueError("This file is empty.")
    if file.size > MAX_FILE:
        raise ValueError("This file is larger than 4 MB.")
    if not _looks_like(ext, file.head):
        raise ValueError(f"This file's content isn't {ext}.")


def stored_name(file: File) -> str:
    """The name a file is stored under and the form refers to: a new id, as Formplayer gives it."""
    return f"{uuid.uuid4()}.{file.extension}"
